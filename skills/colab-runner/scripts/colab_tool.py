#!/usr/bin/env python3
"""CLI tool for `colab-runner` skill (Fast Handoff into TaskManager -> Colab GPU -> Assistant App)."""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shutil
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE_DIR = next(
    (p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists() or (p / ".git").exists()),
    Path(__file__).resolve().parents[3],
)
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from colab_worker import force_stop_session, resolve_auth_flags, resolve_colab_bin, _run_colab  # noqa: E402
from config import settings  # noqa: E402
from task_manager import TaskManager  # noqa: E402

JOBS_DIR = settings.DATA_DIR / "colab_jobs"


def _parse_list_arg(values: Optional[List[str]]) -> List[str]:
    out: List[str] = []
    for raw in values or []:
        for part in re.split(r"[\s,]+", raw.strip()):
            if part:
                out.append(part)
    return out


def cmd_submit(args: argparse.Namespace) -> Dict[str, Any]:
    if args.script and args.script_stdin:
        raise ValueError("--script 與 --script-stdin 僅能擇一使用")
    if args.script:
        src_path = Path(args.script).expanduser().resolve()
        if not src_path.exists():
            raise FileNotFoundError(f"找不到腳本檔: {src_path}")
        script_code = src_path.read_text(encoding="utf-8")
    elif args.script_stdin:
        script_code = sys.stdin.read()
    else:
        raise ValueError("必須指定 --script PATH 或 --script-stdin")

    if not script_code.strip():
        raise ValueError("腳本內容不可為空")

    # Resolve & verify all input files upfront before spawning VM
    resolved_inputs: List[str] = []
    for raw_inp in args.input or []:
        inp_path = Path(raw_inp).expanduser().resolve()
        if not inp_path.exists() or not inp_path.is_file():
            raise FileNotFoundError(f"找不到輸入檔案: {inp_path}")
        resolved_inputs.append(str(inp_path))

    # Ensure colab CLI exists before queueing background task
    colab_bin = resolve_colab_bin()

    now_tag = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    short_hex = uuid.uuid4().hex[:6]
    job_id = f"colab_{now_tag}_{short_hex}"
    session_name = f"colab-{short_hex}"

    job_dir = JOBS_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    staged_script = job_dir / "job.py"
    staged_script.write_text(script_code, encoding="utf-8")

    default_gpus = os.getenv("COLAB_DEFAULT_GPUS", "A100,L4")
    gpus = [g.upper() for g in (_parse_list_arg([args.gpus] if args.gpus else [default_gpus]) or ["A100", "L4"])]
    strict_gpu = not bool(getattr(args, "allow_downgrade", False))
    pip_packages = _parse_list_arg(args.pip)
    default_timeout = int(os.getenv("COLAB_JOB_TIMEOUT_SEC", "1200") or "1200")
    timeout_sec = max(60, min(5400, int(args.timeout_sec or default_timeout)))
    default_wait = int(os.getenv("COLAB_PROVISION_WAIT_SEC", "1800") or "1800")
    raw_wait = getattr(args, "provision_wait_sec", None)
    provision_wait_sec = max(0, min(7200, int(default_wait if raw_wait is None else raw_wait)))
    title = (args.title or f"Colab 任務 ({job_id})").strip()

    job_payload = {
        "job_id": job_id,
        "title": title,
        "session_name": session_name,
        "script_path": str(staged_script),
        "inputs": resolved_inputs,
        "pip_packages": pip_packages,
        "gpus": gpus,
        "strict_gpu": strict_gpu,
        "timeout_sec": timeout_sec,
        "provision_wait_sec": provision_wait_sec,
        "auth": args.auth,
        "generate_gallery": not args.no_gallery,
        "task_prompt": args.prompt or title,
        "colab_bin": colab_bin,
    }
    job_file = job_dir / "job.json"
    job_file.write_text(json.dumps(job_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    worker_script = SCRIPT_DIR / "colab_worker.py"
    tool_script = Path(__file__).resolve()
    on_fail_cmd = f'"{sys.executable}" "{tool_script}" cleanup-session --session "{session_name}" --auth "{args.auth}"'

    tm = TaskManager()
    total_budget_min = (provision_wait_sec + timeout_sec) // 60 + 15
    spawn_res = tm.spawn(
        name=f"Colab: {title[:40]}",
        script=str(worker_script),
        args=["--job-file", str(job_file)],
        ttl_minutes=max(45, total_budget_min),
        notify=None,  # Worker delivers results directly via Assistant App brain-event (zero Telegram)
        on_fail_cmd=on_fail_cmd,
    )
    if not spawn_res.get("success"):
        raise RuntimeError(spawn_res.get("error") or "TaskManager 派工失敗")
    meta = {
        "status": "queued",
        "job_id": job_id,
        "task_id": spawn_res.get("task_id"),
        "session_name": session_name,
        "title": title,
        "gpus": gpus,
        "strict_gpu": strict_gpu,
        "provision_wait_sec": provision_wait_sec,
        "inputs": resolved_inputs,
        "job_file": str(job_file),
    }
    (job_dir / "dispatch.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def cmd_status(job_id: str) -> Dict[str, Any]:
    job_dir = JOBS_DIR / job_id
    if not job_dir.exists():
        # Also allow lookup by task_id
        if JOBS_DIR.exists():
            for cand in JOBS_DIR.iterdir():
                disp = cand / "dispatch.json"
                if disp.exists():
                    try:
                        d = json.loads(disp.read_text(encoding="utf-8"))
                        if d.get("task_id") == job_id:
                            job_dir = cand
                            break
                    except Exception:
                        pass
    status_file = job_dir / "status.json"
    if status_file.exists():
        return json.loads(status_file.read_text(encoding="utf-8"))
    disp_file = job_dir / "dispatch.json"
    if disp_file.exists():
        return json.loads(disp_file.read_text(encoding="utf-8"))
    raise FileNotFoundError(f"找不到任務: {job_id}")


def cmd_cleanup_session(session_name: Optional[str], all_jobs: bool, auth: str) -> Dict[str, Any]:
    colab_bin = resolve_colab_bin()
    auth_flags = resolve_auth_flags(auth)
    results: Dict[str, Any] = {}
    targets: List[str] = []
    if session_name:
        targets.append(session_name)
    if all_jobs:
        sess_proc = _run_colab(colab_bin, auth_flags, ["sessions"], timeout=25, input_text="")
        for line in ((sess_proc.stdout or "") + "\n" + (sess_proc.stderr or "")).splitlines():
            m = re.match(r"^\[?(colab-[A-Za-z0-9_-]+)\]?", line.strip())
            if m and m.group(1) not in targets:
                targets.append(m.group(1))
    for name in targets:
        stopped, note = force_stop_session(colab_bin, auth_flags, name)
        results[name] = {"stopped": stopped, "note": note}
    return {"cleaned": results}


def cmd_check_auth(auth: str) -> Dict[str, Any]:
    colab_bin = resolve_colab_bin()
    auth_flags = resolve_auth_flags(auth)
    whoami = _run_colab(colab_bin, auth_flags, ["whoami"], timeout=15, input_text="")
    usage = _run_colab(colab_bin, auth_flags, ["usage"], timeout=15, input_text="")
    return {
        "ok": whoami.returncode == 0 and usage.returncode == 0,
        "colab_bin": colab_bin,
        "auth_flags": auth_flags,
        "whoami": (whoami.stdout or whoami.stderr or "").strip(),
        "usage": (usage.stdout or usage.stderr or "").strip(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="colab-runner Skill CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_sub = sub.add_parser("submit", help="提交腳本至 Colab GPU 背景執行並於完畢後自動關機與回傳助理 App")
    p_sub.add_argument("--title", required=True, help="任務標題（顯示於 App 對話與產物櫃）")
    p_sub.add_argument("--prompt", default="", help="使用者原始需求說明")
    p_sub.add_argument("--script", help="本機 Python 腳本路徑")
    p_sub.add_argument("--script-stdin", action="store_true", help="從 stdin 讀取 Python 腳本內容")
    p_sub.add_argument("--input", action="append", help="需上傳至 /content/input/ 的本機檔案（可多次指定）")
    p_sub.add_argument("--pip", action="append", help="需預先於 Colab 安裝的 Python 套件（空白或逗號分隔）")
    p_sub.add_argument("--gpus", default="", help="GPU 嘗試順序（預設 A100,L4；嚴格鎖定不降級），例如 A100,L4")
    p_sub.add_argument("--allow-downgrade", action="store_true", help="允許 Colab 靜默降級至候選清單外的顯卡（預設嚴格禁止）")
    p_sub.add_argument("--timeout-sec", type=int, default=0, help="遠端腳本執行超時秒數（預設 1200）")
    p_sub.add_argument("--provision-wait-sec", type=int, default=None, help="雲端高負載配發 GPU 最大輪詢等待秒數（預設 1800 = 30 分鐘）")
    p_sub.add_argument("--auth", default="auto", choices=["auto", "oauth2", "adc"])
    p_sub.add_argument("--no-gallery", action="store_true", help="不產生 HTML 對照預覽頁")

    p_stat = sub.add_parser("status", help="查詢 Colab 任務執行狀態")
    p_stat.add_argument("job_id", help="job_id 或 task_id")

    p_clean = sub.add_parser("cleanup-session", help="強制關閉殘留 Colab session")
    p_clean.add_argument("--session", help="指定 session 名稱（例如 colab-ab12cd）")
    p_clean.add_argument("--all-jobs", action="store_true", help="關閉所有 colab-* 任務 session")
    p_clean.add_argument("--auth", default="auto", choices=["auto", "oauth2", "adc"])

    p_auth = sub.add_parser("check-auth", help="檢查 Colab CLI 認證與點數餘額")
    p_auth.add_argument("--auth", default="auto", choices=["auto", "oauth2", "adc"])

    args = parser.parse_args()
    try:
        if args.command == "submit":
            out = cmd_submit(args)
        elif args.command == "status":
            out = cmd_status(args.job_id)
        elif args.command == "cleanup-session":
            out = cmd_cleanup_session(args.session, args.all_jobs, args.auth)
        elif args.command == "check-auth":
            out = cmd_check_auth(args.auth)
        else:
            raise ValueError(f"Unsupported command: {args.command}")
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    except Exception as ex:
        print(json.dumps({"status": "error", "error": str(ex)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
