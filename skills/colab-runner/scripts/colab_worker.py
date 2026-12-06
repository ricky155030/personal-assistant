#!/usr/bin/env python3
"""Colab Runner detached worker.

1. Strict GPU lock & anti-downgrade verification (default A100 -> L4, rejecting silent T4 downgrades)
2. Explicit input/output staging (/content/input -> /content/output)
3. Strict timeout + try/finally + SIGTERM-safe forced `colab stop` cleanup + full Python traceback capture
4. Assistant-App-only delivery via /reports/ + /api/internal/brain-event (never Telegram)
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

BASE_DIR = next(
    (p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists() or (p / ".git").exists()),
    Path(__file__).resolve().parents[3],
)
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from config import settings  # noqa: E402

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
DEFAULT_GPU_CANDIDATES = ["A100", "L4"]
DEFAULT_PROVISION_TIMEOUT_SEC = 55
DEFAULT_PROVISION_WAIT_SEC = 1800
DEFAULT_PROVISION_RETRY_INTERVAL_SEC = 15.0
DEFAULT_STOP_TIMEOUT_SEC = 45
GALLERY_LOG_MAX_CHARS = 16000
ADC_CRED_PATH = Path.home() / ".config" / "gcloud" / "application_default_credentials.json"
_KNOWN_GPU_PATTERN = re.compile(
    r"\b(?:NVIDIA\s+|Tesla\s+)?(A100|H100|L4|T4|V100|P100|K80|TPU)(?:-[A-Za-z0-9-]+)?\b",
    re.IGNORECASE,
)


class ColabWorkerInterrupted(RuntimeError):
    """Raised on SIGTERM/SIGINT so finally blocks guarantee VM shutdown."""


def resolve_colab_bin(explicit: Optional[str] = None) -> str:
    """Resolve colab CLI binary across PATH and ~/.local/bin."""
    candidates = [
        explicit,
        os.getenv("COLAB_CLI_BIN"),
        shutil.which("colab"),
        str(Path.home() / ".local" / "bin" / "colab"),
    ]
    for cand in candidates:
        if cand and Path(cand).expanduser().exists():
            return str(Path(cand).expanduser())
    raise FileNotFoundError("找不到 `colab` CLI，請先執行 `uv tool install google-colab-cli`")


def resolve_auth_flags(preferred: str = "auto") -> List[str]:
    """Choose colab authentication flags safely for headless/background execution."""
    mode = (preferred or "auto").strip().lower()
    if mode == "adc":
        return ["--auth=adc"]
    if mode == "oauth2":
        return ["--auth=oauth2"]
    if ADC_CRED_PATH.exists():
        return ["--auth=adc"]
    return []


def sanitize_slug(value: str, fallback: str = "output") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", (value or "").strip()).strip("._-")
    return cleaned or fallback


def _run_colab(
    colab_bin: str,
    auth_flags: Sequence[str],
    args: Sequence[str],
    *,
    timeout: Optional[int] = None,
    input_text: Optional[str] = None,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> subprocess.CompletedProcess:
    cmd = [colab_bin, *auth_flags, *args]
    return runner(
        cmd,
        input=input_text,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def force_stop_session(
    colab_bin: str,
    auth_flags: Sequence[str],
    session_name: str,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> Tuple[bool, str]:
    """Idempotently stop a Colab session and verify it no longer appears in `colab sessions`."""
    errors: List[str] = []
    for _ in range(2):
        try:
            proc = _run_colab(
                colab_bin,
                auth_flags,
                ["stop", "-s", session_name],
                timeout=DEFAULT_STOP_TIMEOUT_SEC,
                input_text="",
                runner=runner,
            )
            if proc.returncode == 0:
                break
            err_msg = (proc.stderr or proc.stdout or "").strip()
            if "not found" in err_msg.lower() or "no active session" in err_msg.lower():
                break
            if err_msg:
                errors.append(err_msg)
        except Exception as ex:
            errors.append(str(ex))

    # Double-check remote assignments list to confirm VM is genuinely gone
    try:
        sess_proc = _run_colab(
            colab_bin,
            auth_flags,
            ["sessions"],
            timeout=25,
            input_text="",
            runner=runner,
        )
        out = (sess_proc.stdout or "") + "\n" + (sess_proc.stderr or "")
        if f"[{session_name}]" in out:
            return False, f"session {session_name} still active after stop: {'; '.join(errors)}"
        return True, "verified_stopped"
    except Exception as ex:
        if errors:
            return False, f"{'; '.join(errors)}; verify failed: {ex}"
        return True, f"stop_sent (verify skipped: {ex})"


def detect_gpu_model(text: str) -> Optional[str]:
    """Extract canonical accelerator model (e.g. A100, L4, T4) from Colab CLI or nvidia-smi output."""
    if not text:
        return None
    for line in text.splitlines():
        if any(k in line.lower() for k in ("allocat", "gpu", "accelerator", "nvidia", "tesla", "tpu", "assigned")):
            m = _KNOWN_GPU_PATTERN.search(line)
            if m:
                return m.group(1).upper()
    m = _KNOWN_GPU_PATTERN.search(text)
    return m.group(1).upper() if m else None


def _verify_allocated_gpu(
    colab_bin: str,
    auth_flags: Sequence[str],
    session_name: str,
    requested_gpu: str,
    new_output: str,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> Optional[str]:
    """Verify the actual GPU allocated to `session_name` via CLI output, `sessions`, or `nvidia-smi`."""
    detected = detect_gpu_model(new_output)
    if detected:
        return detected
    if requested_gpu == "CPU":
        return "CPU"

    try:
        sess_proc = _run_colab(
            colab_bin,
            auth_flags,
            ["sessions"],
            timeout=20,
            input_text="",
            runner=runner,
        )
        sess_out = (sess_proc.stdout or "") + "\n" + (sess_proc.stderr or "")
        for line in sess_out.splitlines():
            if session_name in line:
                line_gpu = detect_gpu_model(line)
                if line_gpu:
                    return line_gpu
    except Exception:
        pass

    try:
        probe_proc = _run_colab(
            colab_bin,
            auth_flags,
            ["exec", "-s", session_name, "--timeout", "30"],
            input_text=(
                "import subprocess\n"
                "r = subprocess.run(['nvidia-smi', '--query-gpu=name', '--format=csv,noheader'], "
                "capture_output=True, text=True, check=False)\n"
                "print('__COLAB_GPU_PROBE__:' + (r.stdout or r.stderr or '').strip())\n"
            ),
            timeout=40,
            runner=runner,
        )
        probe_out = (probe_proc.stdout or "") + "\n" + (probe_proc.stderr or "")
        m = re.search(r"__COLAB_GPU_PROBE__:(.+)", probe_out)
        if m:
            return detect_gpu_model(m.group(1))
        return detect_gpu_model(probe_out)
    except Exception:
        return None


def provision_session_with_fallback(
    colab_bin: str,
    auth_flags: Sequence[str],
    session_name: str,
    gpu_candidates: Sequence[str],
    *,
    strict_gpu: bool = True,
    provision_timeout_sec: int = DEFAULT_PROVISION_TIMEOUT_SEC,
    provision_wait_sec: int = DEFAULT_PROVISION_WAIT_SEC,
    retry_interval_sec: float = DEFAULT_PROVISION_RETRY_INTERVAL_SEC,
    status_callback: Optional[Callable[[str, int], None]] = None,
    stats_out: Optional[Dict[str, Any]] = None,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> str:
    """Poll `colab new` across GPU candidates (default A100 -> L4) and reject silent downgrades."""
    normalized_gpus = [g.strip().upper() for g in gpu_candidates if (g or "").strip()]
    if not normalized_gpus:
        raise ValueError("未指定任何可用 GPU 規格")

    allowed_gpus = set(normalized_gpus)
    rejected_downgrades = 0
    rejected_details: List[str] = []
    if stats_out is not None:
        stats_out["rejected_downgrades"] = 0
        stats_out["rejected_details"] = rejected_details

    deadline = time.monotonic() + max(0, int(provision_wait_sec))
    last_attempts: List[str] = []
    round_num = 0

    while True:
        round_num += 1
        last_attempts = []
        for gpu in normalized_gpus:
            if status_callback is not None:
                status_callback(gpu, round_num)
            new_args = ["new", "-s", session_name]
            if gpu != "CPU":
                new_args.extend(["--gpu", gpu])

            try:
                proc = _run_colab(
                    colab_bin,
                    auth_flags,
                    new_args,
                    timeout=provision_timeout_sec,
                    input_text="",
                    runner=runner,
                )
                if proc.returncode == 0:
                    new_out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
                    actual_gpu = _verify_allocated_gpu(
                        colab_bin,
                        auth_flags,
                        session_name,
                        gpu,
                        new_out,
                        runner=runner,
                    )
                    resolved_gpu = actual_gpu or gpu
                    if strict_gpu and resolved_gpu not in allowed_gpus:
                        rejected_downgrades += 1
                        detail = (
                            f"round {round_num}: requested {gpu} (allowed={','.join(normalized_gpus)}) "
                            f"but Colab silently allocated {resolved_gpu}; force-stopped VM"
                        )
                        rejected_details.append(detail)
                        if stats_out is not None:
                            stats_out["rejected_downgrades"] = rejected_downgrades
                        last_attempts.append(f"{gpu}: silent downgrade to {resolved_gpu} rejected")
                        force_stop_session(colab_bin, auth_flags, session_name, runner=runner)
                        continue
                    return resolved_gpu
                err = (proc.stderr or proc.stdout or f"rc={proc.returncode}").strip()
                last_attempts.append(f"{gpu}: {err[-240:]}")
            except subprocess.TimeoutExpired:
                last_attempts.append(f"{gpu}: timed out after {provision_timeout_sec}s (likely 503/capacity)")
            force_stop_session(colab_bin, auth_flags, session_name, runner=runner)

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        sleep_sec = min(max(0.0, float(retry_interval_sec)), remaining)
        if sleep_sec > 0:
            time.sleep(sleep_sec)

    waited_min = round(max(0, int(provision_wait_sec)) / 60.0, 1)
    raise RuntimeError(
        f"在 {waited_min} 分鐘內輪詢 {round_num} 輪後，所有指定 Colab GPU 皆配發失敗"
        f"（已拒絕靜默降級 {rejected_downgrades} 次）: " + " | ".join(last_attempts)
    )

def build_gallery_html(
    *,
    job_id: str,
    title: str,
    gpu_used: str,
    elapsed_sec: float,
    input_files: Sequence[Tuple[str, Optional[str]]],
    output_files: Sequence[Tuple[str, str]],
    logs_tail: str,
) -> str:
    """Render a clean mobile-friendly Before/After & output comparison HTML page under /reports/."""
    input_cards: List[str] = []
    for orig_name, rel_url in input_files:
        if rel_url and Path(orig_name).suffix.lower() in IMAGE_EXTS:
            input_cards.append(
                f'<figure class="card"><figcaption>原圖 · {html.escape(orig_name)}</figcaption>'
                f'<a href="{html.escape(rel_url)}" target="_blank">'
                f'<img src="{html.escape(rel_url)}" loading="lazy" alt="{html.escape(orig_name)}"/></a></figure>'
            )

    output_cards: List[str] = []
    for out_name, out_url in output_files:
        if Path(out_name).suffix.lower() in IMAGE_EXTS:
            output_cards.append(
                f'<figure class="card"><figcaption>成品 · {html.escape(out_name)}</figcaption>'
                f'<a href="{html.escape(out_url)}" target="_blank">'
                f'<img src="{html.escape(out_url)}" loading="lazy" alt="{html.escape(out_name)}"/></a>'
                f'<div class="actions"><a class="btn" href="{html.escape(out_url)}" download>開啟 / 儲存原圖</a></div></figure>'
            )
        else:
            output_cards.append(
                f'<div class="card file-card"><div class="fname">{html.escape(out_name)}</div>'
                f'<a class="btn" href="{html.escape(out_url)}" target="_blank">檢視 / 下載檔案</a></div>'
            )

    before_section = (
        f'<section><h2>輸入原圖</h2><div class="grid">{"".join(input_cards)}</div></section>'
        if input_cards
        else ""
    )
    after_section = (
        f'<section><h2>處理結果</h2><div class="grid">{"".join(output_cards)}</div></section>'
        if output_cards
        else "<section><p>本次任務沒有產出檔案，請查看下方執行日誌。</p></section>"
    )

    return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>{html.escape(title)} · Colab 執行結果</title>
  <style>
    :root {{ color-scheme: dark; }}
    body {{
      margin: 0; padding: 18px; background: #0b1020; color: #e2e8f0;
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", sans-serif;
    }}
    header {{ margin-bottom: 18px; border-bottom: 1px solid #1e293b; padding-bottom: 12px; }}
    h1 {{ font-size: 1.25rem; margin: 0 0 6px; }}
    .meta {{ color: #94a3b8; font-size: 0.85rem; }}
    h2 {{ font-size: 1rem; color: #38bdf8; margin: 18px 0 10px; }}
    .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 14px; }}
    .card {{
      margin: 0; padding: 10px; background: #131b2e; border: 1px solid #24324d;
      border-radius: 12px; display: flex; flex-direction: column; gap: 8px;
    }}
    .card figcaption {{ font-size: 0.85rem; color: #cbd5e1; word-break: break-all; }}
    .card img {{ width: 100%; height: auto; border-radius: 8px; display: block; }}
    .actions {{ display: flex; gap: 8px; margin-top: auto; }}
    .btn {{
      display: inline-block; padding: 7px 12px; border-radius: 8px; font-size: 0.82rem;
      background: rgba(56, 189, 248, 0.16); color: #7dd3fc; text-decoration: none;
      border: 1px solid rgba(56, 189, 248, 0.35);
    }}
    pre {{
      background: #070b14; border: 1px solid #1e293b; border-radius: 10px;
      padding: 12px; overflow-x: auto; font-size: 0.78rem; color: #cbd5e1; white-space: pre-wrap;
    }}
  </style>
</head>
<body>
  <header>
    <h1>{html.escape(title)}</h1>
    <div class="meta">Job: {html.escape(job_id)} · GPU: {html.escape(gpu_used)} · 耗時: {elapsed_sec:.1f}s</div>
  </header>
  {after_section}
  {before_section}
  <section>
    <pre>{html.escape(logs_tail[-GALLERY_LOG_MAX_CHARS:] if logs_tail else "(no logs)")}</pre>
  </section>
</body>
</html>
"""


def _write_status(status_path: Path, payload: Dict[str, Any]) -> None:
    tmp = status_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(status_path)


def _notify_assistant_app(
    *,
    title: str,
    task_prompt: str,
    worker_output: str,
    ok: bool,
) -> bool:
    """Deliver results strictly to the Assistant App via /api/internal/brain-event (zero Telegram)."""
    port = int(getattr(settings, "PORT", 8899))
    api_key = getattr(settings, "ASSISTANT_API_KEY", "") or getattr(settings, "API_KEY", "") or os.getenv("ASSISTANT_API_KEY", "")
    url = f"http://127.0.0.1:{port}/api/internal/brain-event"
    body = {
        "event_type": "task_summary",
        "source": "colab-runner",
        "title": title,
        "task_prompt": task_prompt,
        "worker_output": worker_output,
        "task_status": "ok" if ok else "error",
        "exit_code": 0 if ok else 1,
        "log_to_chat_history": True,
        "report_to_chat": True,
        "notify_app": True,
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["X-Agent-Key"] = api_key
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30.0) as resp:
            return 200 <= resp.status < 300
    except Exception as ex:
        print(f"[colab-worker] ⚠️ /api/internal/brain-event 呼叫失敗，改用純 iOS 未讀提醒: {ex}", file=sys.stderr)
        try:
            from task_manager import send_task_alert

            send_task_alert(title=title, message=worker_output[:500], channels="ios")
        except Exception as inner_ex:
            print(f"[colab-worker] ⚠️ iOS fallback 推播失敗: {inner_ex}", file=sys.stderr)
        return False


def extract_remote_error_summary(stdout: str, stderr: str, returncode: int) -> str:
    """Extract concise, high-signal Python traceback or error tail from remote execution output."""
    combined = "\n".join(part for part in ((stdout or "").strip(), (stderr or "").strip()) if part).strip()
    if not combined:
        return f"遠端腳本執行失敗 (rc={returncode})"

    tb_matches = list(re.finditer(r"Traceback \(most recent call last\):", combined))
    if tb_matches:
        tb_block = combined[tb_matches[-1].start() :].strip()
        tb_block = re.sub(r"\n__COLAB_JOB_FAILED__.*$", "", tb_block, flags=re.DOTALL).strip()
        if len(tb_block) > 1200:
            tb_block = tb_block[-1200:]
        return f"遠端腳本執行失敗 (rc={returncode}):\n{tb_block}"

    marker = re.search(r"__COLAB_JOB_FAILED__\s+rc=\d+\s*\n(.+)$", combined, flags=re.DOTALL)
    tail = (marker.group(1) if marker else combined).strip()
    if len(tail) > 900:
        tail = tail[-900:]
    return f"遠端腳本執行失敗 (rc={returncode}): {tail}"


def execute_job(job_file: Path, runner: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> int:
    job = json.loads(job_file.read_text(encoding="utf-8"))
    job_id = str(job["job_id"])
    title = str(job.get("title") or job_id)
    session_name = str(job["session_name"])
    script_path = Path(job["script_path"])
    inputs = [Path(p) for p in job.get("inputs", [])]
    pip_packages = [str(p).strip() for p in job.get("pip_packages", []) if str(p).strip()]
    gpu_candidates = [str(g).strip().upper() for g in job.get("gpus", DEFAULT_GPU_CANDIDATES) if str(g).strip()]
    if not gpu_candidates:
        gpu_candidates = list(DEFAULT_GPU_CANDIDATES)
    strict_gpu = bool(job.get("strict_gpu", True))
    timeout_sec = int(job.get("timeout_sec", 1200))
    provision_wait_sec = max(0, int(job.get("provision_wait_sec", DEFAULT_PROVISION_WAIT_SEC)))
    generate_gallery = bool(job.get("generate_gallery", True))
    task_prompt = str(job.get("task_prompt") or title)

    status_path = job_file.parent / "status.json"
    started = time.monotonic()

    def _handle_signal(signum: int, _frame: Any) -> None:
        raise ColabWorkerInterrupted(f"received signal {signum}")

    prev_sigterm = signal.signal(signal.SIGTERM, _handle_signal)
    prev_sigint = signal.signal(signal.SIGINT, _handle_signal)

    colab_bin = resolve_colab_bin(job.get("colab_bin"))
    auth_flags = resolve_auth_flags(str(job.get("auth", "auto")))
    provision_stats: Dict[str, Any] = {"rejected_downgrades": 0, "rejected_details": []}
    status: Dict[str, Any] = {
        "job_id": job_id,
        "title": title,
        "session_name": session_name,
        "stage": "starting",
        "strict_gpu": strict_gpu,
        "gpu_candidates": gpu_candidates,
        "gpu_used": None,
        "rejected_downgrades": 0,
        "rejected_details": [],
        "vm_stopped": False,
        "outputs": [],
        "gallery_url": None,
        "error": None,
    }
    _write_status(status_path, status)

    provisioned = False
    logs_chunks: List[str] = []
    gpu_used = ""
    ok = False
    err_message = ""
    output_entries: List[Tuple[str, str]] = []
    input_preview_entries: List[Tuple[str, Optional[str]]] = []
    gallery_url: Optional[str] = None

    try:
        # 1. Provision VM (with 30-min high-load retry & strict GPU lock)
        status["stage"] = "provisioning"
        _write_status(status_path, status)

        def _on_provision_attempt(target_gpu: str, attempt_round: int) -> None:
            status["provisioning_target"] = target_gpu
            status["provisioning_round"] = attempt_round
            status["rejected_downgrades"] = provision_stats.get("rejected_downgrades", 0)
            status["rejected_details"] = list(provision_stats.get("rejected_details", []))
            _write_status(status_path, status)

        gpu_used = provision_session_with_fallback(
            colab_bin,
            auth_flags,
            session_name,
            gpu_candidates,
            strict_gpu=strict_gpu,
            provision_wait_sec=provision_wait_sec,
            status_callback=_on_provision_attempt,
            stats_out=provision_stats,
            runner=runner,
        )
        provisioned = True
        status["gpu_used"] = gpu_used
        status["rejected_downgrades"] = provision_stats.get("rejected_downgrades", 0)
        status["rejected_details"] = list(provision_stats.get("rejected_details", []))
        logs_chunks.append(
            f"[colab-runner] allocated GPU={gpu_used} strict_gpu={strict_gpu} "
            f"rejected_downgrades={status['rejected_downgrades']} session={session_name}"
        )

        # 2. Prepare /content/input & /content/output
        status["stage"] = "preparing_dirs"
        _write_status(status_path, status)
        prep = _run_colab(
            colab_bin,
            auth_flags,
            ["exec", "-s", session_name, "--timeout", "60"],
            input_text=(
                "import os, shutil\n"
                "shutil.rmtree('/content/input', ignore_errors=True)\n"
                "shutil.rmtree('/content/output', ignore_errors=True)\n"
                "os.makedirs('/content/input', exist_ok=True)\n"
                "os.makedirs('/content/output', exist_ok=True)\n"
                "print('DIRS_READY')\n"
            ),
            timeout=90,
            runner=runner,
        )
        if prep.returncode != 0:
            raise RuntimeError(f"初始化 /content 目錄失敗: {(prep.stderr or prep.stdout).strip()}")

        # 3. Install optional pip packages
        if pip_packages:
            status["stage"] = "installing"
            _write_status(status_path, status)
            inst = _run_colab(
                colab_bin,
                auth_flags,
                ["install", "-s", session_name, *pip_packages],
                timeout=min(360, timeout_sec),
                input_text="",
                runner=runner,
            )
            logs_chunks.append((inst.stdout or "") + "\n" + (inst.stderr or ""))
            if inst.returncode != 0:
                raise RuntimeError(f"套件安裝失敗: {(inst.stderr or inst.stdout).strip()[-600:]}")

        # 4. Upload script & input files
        status["stage"] = "uploading"
        _write_status(status_path, status)
        up_script = _run_colab(
            colab_bin,
            auth_flags,
            ["upload", "-s", session_name, str(script_path), "/content/job.py"],
            timeout=60,
            input_text="",
            runner=runner,
        )
        if up_script.returncode != 0:
            raise RuntimeError(f"上傳腳本失敗: {(up_script.stderr or up_script.stdout).strip()}")

        reports_dir = Path(settings.REPORTS_DIR)
        reports_dir.mkdir(parents=True, exist_ok=True)

        for idx, inp in enumerate(inputs):
            if not inp.exists():
                raise FileNotFoundError(f"輸入檔案不存在: {inp}")
            remote_name = inp.name
            up = _run_colab(
                colab_bin,
                auth_flags,
                ["upload", "-s", session_name, str(inp), f"/content/input/{remote_name}"],
                timeout=120,
                input_text="",
                runner=runner,
            )
            if up.returncode != 0:
                raise RuntimeError(f"上傳輸入檔 {inp.name} 失敗: {(up.stderr or up.stdout).strip()}")

            # Stage image input copy under /reports/ so Before/After HTML gallery works from iOS App
            if generate_gallery and inp.suffix.lower() in IMAGE_EXTS:
                safe_in_name = f"{job_id}_in_{idx}_{sanitize_slug(inp.name, 'input.jpg')}"
                shutil.copy2(inp, reports_dir / safe_in_name)
                input_preview_entries.append((inp.name, f"/reports/{safe_in_name}"))
            else:
                input_preview_entries.append((inp.name, None))

        # 5. Execute AI-authored job.py under strict timeout with streaming output & traceback capture
        status["stage"] = "running"
        _write_status(status_path, status)
        exec_proc = _run_colab(
            colab_bin,
            auth_flags,
            ["exec", "-s", session_name, "--timeout", str(timeout_sec)],
            input_text=(
                "import subprocess, sys\n"
                "proc = subprocess.Popen(\n"
                "    [sys.executable, '-u', '/content/job.py'],\n"
                "    stdout=subprocess.PIPE,\n"
                "    stderr=subprocess.STDOUT,\n"
                "    text=True,\n"
                "    bufsize=1,\n"
                ")\n"
                "captured = []\n"
                "assert proc.stdout is not None\n"
                "for line in proc.stdout:\n"
                "    sys.stdout.write(line)\n"
                "    sys.stdout.flush()\n"
                "    captured.append(line)\n"
                "rc = proc.wait()\n"
                "if rc != 0:\n"
                "    full_out = ''.join(captured)\n"
                "    tail = full_out[-800:] if len(full_out) > 800 else full_out\n"
                "    sys.stderr.write(f'\\n__COLAB_JOB_FAILED__ rc={rc}\\n{tail}\\n')\n"
                "    sys.stderr.flush()\n"
                "    raise SystemExit(rc)\n"
            ),
            timeout=timeout_sec + 30,
            runner=runner,
        )
        exec_stdout = exec_proc.stdout or ""
        exec_stderr = exec_proc.stderr or ""
        logs_chunks.append(exec_stdout + ("\n" + exec_stderr if exec_stderr else ""))
        if exec_proc.returncode != 0:
            raise RuntimeError(extract_remote_error_summary(exec_stdout, exec_stderr, exec_proc.returncode))

        # 6. Discover & download /content/output/*
        status["stage"] = "downloading"
        _write_status(status_path, status)
        list_proc = _run_colab(
            colab_bin,
            auth_flags,
            ["exec", "-s", session_name, "--timeout", "60"],
            input_text=(
                "import json, pathlib\n"
                "out_dir = pathlib.Path('/content/output')\n"
                "files = sorted(str(p.relative_to(out_dir)) for p in out_dir.rglob('*') if p.is_file())\n"
                "print('__COLAB_OUTPUTS__:' + json.dumps(files))\n"
            ),
            timeout=90,
            runner=runner,
        )
        list_stdout = list_proc.stdout or ""
        m = re.search(r"__COLAB_OUTPUTS__:(\[.*\])", list_stdout)
        remote_rel_files = json.loads(m.group(1)) if m else []

        for idx, rel in enumerate(remote_rel_files):
            flat_name = f"{job_id}_{idx}_{sanitize_slug(Path(rel).name, f'out_{idx}')}"
            local_out = reports_dir / flat_name
            dl = _run_colab(
                colab_bin,
                auth_flags,
                ["download", "-s", session_name, f"/content/output/{rel}", str(local_out)],
                timeout=120,
                input_text="",
                runner=runner,
            )
            if dl.returncode != 0 or not local_out.exists():
                raise RuntimeError(f"下載產物 /content/output/{rel} 失敗: {(dl.stderr or dl.stdout).strip()}")
            output_entries.append((Path(rel).name, settings.get_report_url(flat_name)))

        ok = True
    except Exception as ex:
        err_message = str(ex)
        logs_chunks.append(f"[ERROR] {err_message}")
    finally:
        signal.signal(signal.SIGTERM, prev_sigterm)
        signal.signal(signal.SIGINT, prev_sigint)

        # Triple-safe guaranteed VM shutdown
        if provisioned:
            status["stage"] = "stopping"
            _write_status(status_path, status)
        stopped, stop_note = force_stop_session(colab_bin, auth_flags, session_name, runner=runner)
        status["vm_stopped"] = stopped
        status["stop_note"] = stop_note
        status["rejected_downgrades"] = provision_stats.get("rejected_downgrades", 0)
        status["rejected_details"] = list(provision_stats.get("rejected_details", []))

        elapsed = time.monotonic() - started
        logs_text = "\n".join(c for c in logs_chunks if c).strip()
        (job_file.parent / "worker.log").write_text(logs_text, encoding="utf-8")

        if generate_gallery and (output_entries or not ok):
            gallery_filename = f"{job_id}_gallery.html"
            gallery_path = Path(settings.REPORTS_DIR) / gallery_filename
            gallery_path.parent.mkdir(parents=True, exist_ok=True)
            gallery_path.write_text(
                build_gallery_html(
                    job_id=job_id,
                    title=title,
                    gpu_used=gpu_used or "unallocated",
                    elapsed_sec=elapsed,
                    input_files=input_preview_entries,
                    output_files=[(n, f"/reports/{Path(u).name}") for n, u in output_entries],
                    logs_tail=logs_text,
                ),
                encoding="utf-8",
            )
            gallery_url = settings.get_report_url(gallery_filename)

        status["stage"] = "done" if ok else "error"
        status["elapsed_sec"] = round(elapsed, 2)
        status["outputs"] = [{"name": n, "url": u} for n, u in output_entries]
        status["gallery_url"] = gallery_url
        status["error"] = err_message or None
        _write_status(status_path, status)

        lines: List[str] = []
        if ok:
            lines.append(f"Colab ({gpu_used}) 執行完成，耗時 {elapsed:.1f} 秒，VM 已安全關閉。")
            if gallery_url:
                lines.append(f"- [開啟前後對照與結果總覽]({gallery_url})")
            for name, url in output_entries:
                lines.append(f"- [{name}]({url})")
            if not output_entries:
                lines.append("- （本次執行未產生 `/content/output/` 檔案，請檢視執行總覽頁）")
        else:
            lines.append(f"Colab 執行失敗：{err_message}（VM 清理狀態：{'已關閉' if stopped else stop_note}）")
            if gallery_url:
                lines.append(f"- [查看錯誤日誌詳情]({gallery_url})")

        _notify_assistant_app(
            title=title,
            task_prompt=task_prompt,
            worker_output="\n".join(lines),
            ok=ok,
        )

    return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Run a staged Colab job and return artifacts to Assistant App")
    parser.add_argument("--job-file", required=True, help="Path to staged job.json")
    args = parser.parse_args()
    return execute_job(Path(args.job_file).expanduser().resolve())


if __name__ == "__main__":
    raise SystemExit(main())
