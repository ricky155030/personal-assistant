"""
Mac mini Assistant 統一無狀態推論入口 (Stateless LLM / Agent Runner)

設計目標：
1. 集中管理所有背景巡檢、記憶壓縮、效能診斷、表單自動決策與降級驗收的無狀態 LLM 呼叫。
2. 嚴格隔離上下文：不載入專案 AGENTS.md / CLAUDE.md、不載入 Skills、不開啟工具或 LSP、不保存 Session。
3. 支援一鍵切換底層引擎（.env 設定 STATELESS_ENGINE=omp|agy|claude|direct）。
"""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any, List, Literal, Optional, Sequence, Union

from config import settings

SANDBOX_CWD = Path("/tmp/stateless-sandbox")
_ANSI_ESCAPE_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")


def _ensure_sandbox_dir() -> Path:
    SANDBOX_CWD.mkdir(parents=True, exist_ok=True)
    return SANDBOX_CWD


def _strip_spinner_noise(text: str) -> str:
    cleaned = _ANSI_ESCAPE_RE.sub("", text or "")
    lines = [ln for ln in cleaned.splitlines() if ln.strip() != "Working..."]
    return "\n".join(lines).strip()


def _resolve_model(engine: str, tier: Literal["fast", "smart"], model_override: Optional[str]) -> str:
    if model_override and model_override.strip():
        return model_override.strip()

    tier_env = settings.STATELESS_MODEL_SMART if tier == "smart" else settings.STATELESS_MODEL_FAST
    if tier_env and tier_env.strip():
        return tier_env.strip()

    eng = engine.lower()
    if eng == "omp":
        return "Gemini-GW-LB/gemini-4-neon" if tier == "smart" else "Gemini-GW-LB/gemini-auto"
    if eng == "agy":
        return (
            getattr(settings, "AGY_MODEL_MED", "")
            or getattr(settings, "AGY_MODEL_FAST", "")
            or "gemini-4-hydrogen-low"
        ) if tier == "smart" else (
            getattr(settings, "AGY_MODEL_FAST", "")
            or getattr(settings, "AGY_MODEL_LOW", "")
            or "gemini-4-hydrogen-low"
        )
    if eng == "claude":
        return (
            getattr(settings, "CLAUDE_MODEL_MED", "")
            or getattr(settings, "CLAUDE_MODEL", "")
        ) if tier == "smart" else (
            getattr(settings, "CLAUDE_MODEL_LOW", "")
            or getattr(settings, "CLAUDE_MODEL", "")
        )
    return getattr(settings, "LLM_MODEL", "gpt-4o-mini") or "gpt-4o-mini"


def _normalize_images(images: Optional[Sequence[Union[str, Path]]]) -> List[Path]:
    if not images:
        return []
    valid: List[Path] = []
    for img in images:
        if not img:
            continue
        p = Path(img)
        if p.exists() and p.is_file():
            valid.append(p)
    return valid


def _run_via_omp(prompt: str, image_paths: List[Path], model: str, timeout: int) -> str:
    sandbox = _ensure_sandbox_dir()
    omp_bin = getattr(settings, "OMP_BIN", "") or "omp"
    thinking = (getattr(settings, "STATELESS_THINKING", "low") or "low").strip()

    cmd: List[str] = [
        omp_bin,
        f"--model={model}",
        f"--thinking={thinking}",
        "--no-session",
        "--no-tools",
        "--no-lsp",
        "--system-prompt",
        "",
        "-p",
    ]
    for img in image_paths:
        cmd.append(f"@{img.resolve()}")
    cmd.append(prompt)

    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        cwd=str(sandbox),
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()[:300]
        raise RuntimeError(f"omp stateless exit={proc.returncode}: {err}")
    return _strip_spinner_noise(proc.stdout)


def _run_via_agy(prompt: str, image_paths: List[Path], model: str, timeout: int) -> str:
    sandbox = _ensure_sandbox_dir()
    agy_bin = getattr(settings, "AGY_BIN", "") or "agy"

    full_prompt = prompt
    if image_paths:
        img_lines = "\n".join(f"- {p.resolve()}" for p in image_paths)
        full_prompt = f"{prompt}\n\n【附圖本機路徑（如需辨識圖片內容請使用讀取工具檢視）】：\n{img_lines}"

    cmd: List[str] = [
        agy_bin,
        "--dangerously-skip-permissions",
        "--disable-slash-commands",
        "-p",
        full_prompt,
    ]
    if model:
        cmd.extend(["--model", model])

    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        cwd=str(sandbox),
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()[:300]
        raise RuntimeError(f"agy stateless exit={proc.returncode}: {err}")
    return _strip_spinner_noise(proc.stdout)


def _run_via_claude(prompt: str, image_paths: List[Path], model: str, timeout: int) -> str:
    sandbox = _ensure_sandbox_dir()
    claude_bin = getattr(settings, "CLAUDE_BIN", "") or "claude"

    full_prompt = prompt
    if image_paths:
        img_lines = "\n".join(f"- {p.resolve()}" for p in image_paths)
        full_prompt = f"{prompt}\n\n【附圖本機路徑（請用 Read 工具檢視圖片）】：\n{img_lines}"

    cmd: List[str] = [
        claude_bin,
        "-p",
        "--no-session-persistence",
        "--system-prompt",
        "",
    ]
    if image_paths:
        cmd.extend(["--allowedTools", "Read"])
    else:
        cmd.extend(["--tools", ""])
    if model:
        cmd.extend(["--model", model])
    cmd.append(full_prompt)

    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        cwd=str(sandbox),
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()[:300]
        raise RuntimeError(f"claude stateless exit={proc.returncode}: {err}")
    return _strip_spinner_noise(proc.stdout)
def _run_via_direct(prompt: str, image_paths: List[Path], model: str, json_mode: bool, timeout: int) -> str:
    base_url = (getattr(settings, "LLM_BASE_URL", "") or "http://127.0.0.1:8786/v1").rstrip("/")
    api_key = getattr(settings, "LLM_API_KEY", "") or "no-key"

    if image_paths:
        content: Any = [{"type": "text", "text": prompt}]
        for img in image_paths:
            mime, _ = mimetypes.guess_type(str(img))
            mime = mime or "image/jpeg"
            b64 = base64.b64encode(img.read_bytes()).decode("ascii")
            content.append({
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{b64}"},
            })
    else:
        content = prompt

    payload_obj: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": content}],
    }
    if json_mode:
        payload_obj["response_format"] = {"type": "json_object"}

    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=json.dumps(payload_obj, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = json.loads(resp.read().decode("utf-8"))

    choices = body.get("choices") or []
    if not choices:
        raise RuntimeError(f"direct LLM 回傳空 choices: {str(body)[:200]}")
    msg = choices[0].get("message") or {}
    return (msg.get("content") or "").strip()


def run_stateless(
    prompt: str,
    *,
    images: Optional[Sequence[Union[str, Path]]] = None,
    tier: Literal["fast", "smart"] = "fast",
    json_mode: bool = False,
    timeout: int = 60,
    engine: Optional[str] = None,
    model: Optional[str] = None,
) -> str:
    """
    統一無狀態 LLM / Agent 執行入口（不載入 AGENTS.md / Skills / System Prompt / Session）。
    失敗時拋出 RuntimeError 或 TimeoutExpired，由呼叫端自行決定 fallback。
    """
    chosen_engine = (engine or getattr(settings, "STATELESS_ENGINE", "agy") or "agy").strip().lower()
    chosen_model = _resolve_model(chosen_engine, tier, model)
    image_paths = _normalize_images(images)

    if chosen_engine == "omp":
        return _run_via_omp(prompt, image_paths, chosen_model, timeout)
    if chosen_engine == "agy":
        return _run_via_agy(prompt, image_paths, chosen_model, timeout)
    if chosen_engine == "claude":
        return _run_via_claude(prompt, image_paths, chosen_model, timeout)
    if chosen_engine == "direct":
        return _run_via_direct(prompt, image_paths, chosen_model, json_mode, timeout)

    raise ValueError(f"不支援的 STATELESS_ENGINE: {chosen_engine}")


def run_stateless_json(
    prompt: str,
    *,
    images: Optional[Sequence[Union[str, Path]]] = None,
    tier: Literal["fast", "smart"] = "fast",
    expect: Literal["object", "array"] = "object",
    timeout: int = 60,
    engine: Optional[str] = None,
    model: Optional[str] = None,
) -> Any:
    """執行無狀態推論並自動提取解析 JSON object 或 array。"""
    raw = run_stateless(
        prompt,
        images=images,
        tier=tier,
        json_mode=(expect == "object"),
        timeout=timeout,
        engine=engine,
        model=model,
    )
    if not raw:
        return None
    pattern = r"\[[\s\S]*\]" if expect == "array" else r"\{[\s\S]*\}"
    m = re.search(pattern, raw)
    if not m:
        return None
    return json.loads(m.group(0))
