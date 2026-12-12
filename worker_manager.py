"""Headless Resident ACP Worker Pool (worker_manager.py).

Manages resident `agy acp` and `omp acp` background workers without relying on
Herdr terminal tabs/panes. Supports:
- Fast resident sessions for coding, research, backlog, and general background tasks
- Streaming ACP events & direct JSONL session log tailing for the Workers UI
- Question detection with main-brain auto-triage or Workers drawer escalation
- Optional Git worktree isolation, QA review loop, and main-brain completion summary
- Idle timeout reaping (default 30 min) and manual close with full history preservation
"""

from __future__ import annotations

import json
import os
import queue
import re
import shlex
import shutil
import sys
import subprocess
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional

from config import settings

DEFAULT_IDLE_TIMEOUT_SECONDS = 1800  # 30 minutes
_REAPER_INTERVAL_SECONDS = 30.0
_MAX_EVENT_LOG_LINES = 300
_ERROR_REPORT_TAIL_LINES = 15
_ERROR_REPORT_MAX_OUTPUT_CHARS = 2400
_IOS_RELEASE_ONLY_FILENAMES = frozenset({"apps.json", "info.plist", "project.yml"})
_FEAT_COMMIT_RE = re.compile(r"^feat(?:\([^)]*\))?!?[:\s]|^feat$", re.IGNORECASE)
_TAIPEI_TZ = timezone(timedelta(hours=8))
_TIMESTAMP_PREFIX_RE = re.compile(r"^\[\d{2}:\d{2}:\d{2}\]\s*")


def _format_taipei_ts(now: Optional[datetime] = None) -> str:
    """Return current Asia/Taipei wall-clock time formatted as `[HH:MM:SS]`."""
    dt = now.astimezone(_TAIPEI_TZ) if now is not None else datetime.now(_TAIPEI_TZ)
    return dt.strftime("[%H:%M:%S]")


def strip_timestamp_prefix(text: str) -> str:
    """Strip leading `[HH:MM:SS] ` prefix from a log/progress line."""
    return _TIMESTAMP_PREFIX_RE.sub("", str(text or "").strip())


def _has_ios_code_changes(changed_files: List[str]) -> bool:
    """Return True if changed_files includes ios/ code or project files (excluding pure release/doc files)."""
    for raw_path in changed_files or []:
        norm = str(raw_path or "").strip().replace("\\", "/").lstrip("./")
        if not norm.startswith("ios/"):
            continue
        basename = norm.rsplit("/", 1)[-1].lower()
        if not basename or basename in _IOS_RELEASE_ONLY_FILENAMES:
            continue
        if basename.endswith(".md"):
            continue
        return True
    return False


def _has_runtime_py_changes(changed_files: List[str]) -> bool:
    """Return True if changed_files includes runtime .py files outside tests/."""
    for raw_path in changed_files or []:
        norm = str(raw_path or "").strip().replace("\\", "/").lstrip("./")
        if not norm.endswith(".py"):
            continue
        if norm.startswith("tests/") or "/tests/" in norm:
            continue
        return True
    return False


def _collect_merged_changed_files(repo_cwd: str, merge_res: Dict[str, Any]) -> List[str]:
    """Resolve changed files from merge_res or by inspecting the merged commit diff in repo_cwd."""
    explicit_files = merge_res.get("changed_files")
    if isinstance(explicit_files, (list, tuple, set)):
        return [str(p).strip() for p in explicit_files if str(p).strip()]

    merged_commits = merge_res.get("merged_commits")
    head_commit = str(merge_res.get("head_commit") or "").strip()
    if merged_commits == 0 and not head_commit:
        return []

    commit_ref = head_commit or "HEAD"
    try:
        if isinstance(merged_commits, int) and merged_commits > 1 and not head_commit:
            proc = subprocess.run(
                ["git", "diff", "--name-only", f"HEAD~{merged_commits}..HEAD"],
                cwd=repo_cwd,
                capture_output=True,
                text=True,
                timeout=10.0,
            )
        else:
            proc = subprocess.run(
                [
                    "git",
                    "diff-tree",
                    "--no-commit-id",
                    "--name-only",
                    "-r",
                    "--root",
                    "-m",
                    "--first-parent",
                    commit_ref,
                ],
                cwd=repo_cwd,
                capture_output=True,
                text=True,
                timeout=10.0,
            )
        if proc.returncode == 0:
            return [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    except Exception:
        pass
    return []


def _determine_ios_bump_mode(repo_cwd: str, merge_res: Dict[str, Any]) -> str:
    """Return 'minor' if merged commit message starts with feat, else 'patch'."""
    subjects: List[str] = []
    explicit_msg = str(merge_res.get("commit_message") or "").strip()
    if explicit_msg:
        subjects.append(explicit_msg.splitlines()[0].strip())

    if not subjects:
        head_commit = str(merge_res.get("head_commit") or "").strip()
        commit_ref = head_commit or "HEAD"
        merged_commits = merge_res.get("merged_commits")
        count = merged_commits if (isinstance(merged_commits, int) and merged_commits > 1 and not head_commit) else 1
        try:
            proc = subprocess.run(
                ["git", "log", f"-n{count}", "--format=%s", commit_ref],
                cwd=repo_cwd,
                capture_output=True,
                text=True,
                timeout=10.0,
            )
            if proc.returncode == 0:
                subjects = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
        except Exception:
            subjects = []

    for subj in subjects:
        if _FEAT_COMMIT_RE.match(subj):
            return "minor"
    return "patch"


def _resolve_agy_bin() -> str:
    candidate = str(getattr(settings, "AGY_BIN", "") or "").strip()
    if candidate and (Path(candidate).exists() or shutil.which(candidate)):
        return candidate
    found = shutil.which("agy")
    if found:
        return found
    for p in (
        Path.home() / ".local" / "bin" / "agy",
        Path("/usr/local/bin/agy"),
        Path("/opt/homebrew/bin/agy"),
    ):
        if p.exists():
            return str(p)
    return "agy"


def _resolve_omp_bin() -> Optional[str]:
    found = shutil.which("omp")
    if found:
        return found
    for p in (
        Path.home() / ".local" / "bin" / "omp",
        Path("/opt/homebrew/bin/omp"),
        Path("/usr/local/bin/omp"),
    ):
        if p.exists():
            return str(p)
    return None


_AGY_FAMILY_MODEL_PREFIX: Dict[str, str] = {
    "hydrogen": "gemini-4-hydrogen",
    "neon": "gemini-4-neon",
    "argon": "gemini-4-argon",
    "flash": "gemini-3.8-flash",
    "claude": "claude-sonnet-5-5",
    "sonnet": "claude-sonnet-5-5",
    "opus": "claude-opus-5-5",
}

_THINKING_TO_FULL: Dict[str, str] = {
    "low": "low",
    "med": "medium",
    "medium": "medium",
    "high": "high",
}


def normalize_worker_thinking(level: Optional[str], fallback: str = "med") -> str:
    norm = str(level or "").strip().lower()
    if ":" in norm:
        norm = norm.split(":", 1)[1].strip()
    if norm == "medium":
        return "med"
    if norm in {"low", "med", "high"}:
        return norm
    return fallback


def resolve_agy_acp_model(model: str, thinking: str) -> str:
    """將 agy 模型家族或模型 ID 結合 thinking 等級轉為 agy acp 實際模型 ID。"""
    raw = (model or "").strip()
    th_full = _THINKING_TO_FULL.get(normalize_worker_thinking(thinking, "med"), "medium")
    if not raw:
        return f"gemini-4-hydrogen-{th_full}"
    low_raw = raw.lower()
    if low_raw in _AGY_FAMILY_MODEL_PREFIX:
        return f"{_AGY_FAMILY_MODEL_PREFIX[low_raw]}-{th_full}"
    for suffix in ("-low", "-medium", "-high", "-xhigh"):
        if low_raw.endswith(suffix):
            return raw
    if low_raw.startswith(("gemini-", "claude-")):
        return f"{raw}-{th_full}"
    return raw


def _resolve_main_brain_model_for_engine(engine: str) -> str:
    try:
        from brain_engine import brain_router
        sel = (brain_router.get_selected_model(engine) or "").strip()
        if sel:
            return sel
    except Exception:
        pass
    return ""


def resolve_worker_role_profile(
    worker_role: str,
    explicit_engine: Optional[str] = None,
    explicit_model: Optional[str] = None,
    explicit_thinking: Optional[str] = None,
    db_path: Optional[Path | str] = None,
) -> Dict[str, str]:
    """解析角色對應的 {engine, model, thinking}：顯式參數優先，否則讀取 role_profiles（backlog 自動對應 coding）。"""
    from backlog_store import get_role_profile, normalize_role_profile_key
    from scripts.herdr_coordinator import resolve_worker_kind

    raw_role = (worker_role or "general").strip().lower() or "general"
    canonical_role = normalize_role_profile_key(raw_role)
    profile = get_role_profile(canonical_role, db_path=db_path)

    raw_engine = (explicit_engine or "").strip().lower()
    if raw_engine in {"omp", "agy"}:
        chosen_engine = raw_engine
    elif raw_engine in {"", "auto"}:
        prof_engine = (profile.get("engine") or "").strip().lower()
        chosen_engine = resolve_worker_kind(prof_engine if prof_engine in {"omp", "agy"} else None)
    else:
        chosen_engine = resolve_worker_kind(raw_engine)

    cleaned_explicit_model = (explicit_model or "").strip()
    env_role_model = (
        os.getenv(f"WORKER_MODEL_{raw_role.upper()}")
        or os.getenv(f"WORKER_MODEL_{canonical_role.upper()}")
        or ""
    ).strip()
    if cleaned_explicit_model:
        chosen_model = cleaned_explicit_model
    elif env_role_model:
        chosen_model = env_role_model
    else:
        prof_model = (profile.get("model") or "").strip()
        chosen_model = prof_model or _resolve_main_brain_model_for_engine(chosen_engine)
    base_thinking = normalize_worker_thinking(profile.get("thinking"), "med")
    if explicit_thinking is not None and str(explicit_thinking).strip():
        chosen_thinking = normalize_worker_thinking(explicit_thinking, base_thinking)
    else:
        chosen_thinking = base_thinking
    return {
        "role": canonical_role,
        "engine": chosen_engine,
        "model": chosen_model,
        "thinking": chosen_thinking,
    }


def resolve_worker_role_model(
    worker_role: str,
    explicit_model: Optional[str] = None,
    db_path: Optional[Path | str] = None,
) -> str:
    """向下相容介面：回傳解析後的角色模型字串。"""
    resolved = resolve_worker_role_profile(
        worker_role=worker_role,
        explicit_model=explicit_model,
        db_path=db_path,
    )
    return resolved["model"]
def _build_omp_env(cwd: Path, worker_id: str) -> Dict[str, str]:
    try:
        from omp_singleton import _build_omp_subprocess_env
        env = _build_omp_subprocess_env()
    except Exception:
        env = os.environ.copy()
    try:
        from scripts.herdr_coordinator import (
            _prepare_herdr_gateway_tag_agent_dir,
            build_herdr_gateway_tag,
        )
        tag = build_herdr_gateway_tag(cwd.name or "worker", worker_id)
        env["OMP_GATEWAY_TAG"] = tag
        overlay_dir = _prepare_herdr_gateway_tag_agent_dir(tag)
        if overlay_dir:
            env["PI_CODING_AGENT_DIR"] = overlay_dir
    except Exception:
        pass
    return env


def _extract_tool_arg_preview(update: Dict[str, Any]) -> str:
    for key in ("rawInput", "input", "args", "arguments", "parameters", "params"):
        val = update.get(key)
        if isinstance(val, str) and val.strip():
            raw_str = val.strip()
            try:
                parsed = json.loads(raw_str)
                if isinstance(parsed, dict):
                    val = parsed
                else:
                    return " ".join(raw_str.split())[:48]
            except Exception:
                return " ".join(raw_str.split())[:48]
        if isinstance(val, dict) and val:
            for field in ("path", "file_path", "filePath", "command", "cmd", "pattern", "query", "url", "name"):
                v = val.get(field)
                if v is not None and str(v).strip():
                    return " ".join(str(v).split())[:48]
    return ""


def _format_tool_call_name(update: Dict[str, Any]) -> str:
    title = str(update.get("title") or update.get("name") or update.get("toolName") or "").strip()
    if not title or title.lower() == "tool":
        kind = str(update.get("kind") or "tool").strip()
        title = kind or "tool"
    arg_preview = _extract_tool_arg_preview(update)
    if arg_preview and arg_preview not in title:
        return f"{title}: {arg_preview}"
    return title


def _extract_tool_error_summary(update: Dict[str, Any], max_len: int = 60) -> str:
    candidates: List[str] = []
    exit_code = update.get("exitCode") if "exitCode" in update else update.get("exit_code")
    if exit_code is not None and str(exit_code).strip() != "":
        candidates.append(f"exit code {exit_code}")
    for key in ("error", "message", "reason", "rawOutput", "output", "content"):
        val = update.get(key)
        if isinstance(val, str) and val.strip():
            candidates.append(val)
        elif isinstance(val, dict):
            msg = val.get("message") or val.get("text") or val.get("error") or val.get("output")
            if isinstance(msg, str) and msg.strip():
                candidates.append(msg)
        elif isinstance(val, list):
            for item in val:
                if isinstance(item, dict):
                    content_obj = item.get("content")
                    nested_txt = content_obj.get("text") if isinstance(content_obj, dict) else None
                    txt = item.get("text") or item.get("message") or nested_txt
                    if isinstance(txt, str) and txt.strip():
                        candidates.append(txt)
                        break
                elif isinstance(item, str) and item.strip():
                    candidates.append(item)
                    break
    for raw in candidates:
        cleaned = " ".join(str(raw).split()).strip()
        if cleaned:
            if len(cleaned) > max_len:
                return cleaned[: max_len - 1] + "…"
            return cleaned
    return ""


class ResidentAcpWorker:
    """Single headless resident ACP subprocess (`agy acp` or `omp acp`)."""

    def __init__(
        self,
        worker_id: str,
        cwd: str,
        engine: str = "agy",
        worker_role: str = "general",
        origin: str = "main_brain",
        name: str = "",
        task_title: str = "",
        task_summary: str = "",
        task_prompt: str = "",
        criteria: Optional[str] = None,
        max_retries: int = 3,
        auto_review: bool = True,
        model: Optional[str] = None,
        thinking: Optional[str] = None,
        idle_timeout_seconds: int = DEFAULT_IDLE_TIMEOUT_SECONDS,
        worktree_branch: str = "",
        repo_cwd: str = "",
        orig_cwd: str = "",
        backlog_id: Optional[str] = None,
        post_merge_cmd: Optional[str] = None,
    ) -> None:
        self.worker_id = worker_id
        self.cwd = str(Path(cwd).expanduser().resolve())
        self.orig_cwd = str(Path(orig_cwd or cwd).expanduser().resolve())
        self.repo_cwd = repo_cwd
        self.worktree_branch = worktree_branch
        self.backlog_id: str = (backlog_id or "").strip()
        self.post_merge_cmd: str = (post_merge_cmd or "").strip()
        self._backlog_closed: bool = False
        self.engine = engine if engine in ("agy", "omp") else "omp"
        self.worker_role = (worker_role or "general").strip().lower()
        self.origin = (origin or "main_brain").strip().lower()
        self.name = name or f"{Path(self.orig_cwd).name} · {self.engine}"
        self.task_title = task_title
        self.task_summary = task_summary
        self.task_prompt = task_prompt
        self.criteria = criteria
        self.max_retries = max_retries
        self.auto_review = auto_review
        self.model = (model or "").strip()
        self.thinking = normalize_worker_thinking(thinking, "med") if thinking is not None and str(thinking).strip() else ""
        self.idle_timeout_seconds = max(30, int(idle_timeout_seconds))
        self.proc: Optional[subprocess.Popen] = None
        self.session_id: str = ""
        self.status: str = "starting"  # starting | working | waiting_decision | retrying | idle | closed
        self.session_alive: bool = False
        self.close_reason: str = ""
        self.closed_at: str = ""
        self.idle_expires_at: str = ""
        self._idle_deadline: float = 0.0
        self.created_at: str = datetime.now().isoformat()
        self.started_ts: float = time.time()
        self.last_active_ts: float = time.time()

        self.lock = threading.RLock()
        self._stdin_lock = threading.Lock()
        self._rpc_id_lock = threading.Lock()
        self._rpc_seq = 0
        self.stdout_queue: queue.Queue = queue.Queue()
        self.reader_thread: Optional[threading.Thread] = None
        self.stderr_file = None

        self.event_log: Deque[str] = deque(maxlen=_MAX_EVENT_LOG_LINES)
        self._tool_call_names: Dict[str, str] = {}
        self._tool_log_lines: Dict[str, str] = {}
        self.tool_calls: List[str] = []
        self.artifacts: List[str] = []
        self.last_reply: str = ""
        self.summary: str = ""
        self.last_tokens: int = 0
        self.rounds: List[Dict[str, Any]] = []
        self.retry_count: int = 0
        self.reject_reason: str = ""
        self.pending_question: str = ""
        self.pending_options: List[str] = []

    def _next_rpc_id(self) -> int:
        with self._rpc_id_lock:
            self._rpc_seq += 1
            return self._rpc_seq

    def _send_rpc(self, payload: Dict[str, Any]) -> None:
        with self._stdin_lock:
            if self.proc is None or self.proc.stdin is None or self.proc.poll() is not None:
                raise RuntimeError(f"Worker [{self.worker_id}] ACP stdin 不可用")
            self.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()

    def _append_log(self, line: str) -> None:
        clean = str(line or "").strip()
        if not clean:
            return
        if not _TIMESTAMP_PREFIX_RE.match(clean):
            clean = f"{_format_taipei_ts()} {clean}"
        self.event_log.append(clean)

    def _wait_for_rpc_response(
        self,
        req_id: int,
        timeout: float = 45.0,
        on_update: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        deadline = time.time() + timeout
        while time.time() < deadline:
            remaining = max(0.05, min(1.0, deadline - time.time()))
            try:
                msg = self.stdout_queue.get(timeout=remaining)
            except queue.Empty:
                if self.proc is not None and self.proc.poll() is not None:
                    raise RuntimeError(f"Worker [{self.worker_id}] 進程已意外結束 (code={self.proc.returncode})")
                continue
            if msg is None:
                raise RuntimeError(f"Worker [{self.worker_id}] ACP 輸出串流關閉")
            if msg.get("method") == "session/update":
                params = msg.get("params") or {}
                if on_update:
                    on_update(params)
                continue
            if msg.get("id") == req_id and ("result" in msg or "error" in msg):
                if "error" in msg:
                    raise RuntimeError(f"Worker [{self.worker_id}] ACP 錯誤: {msg['error']}")
                return msg
        raise TimeoutError(f"Worker [{self.worker_id}] 等待 ACP 回應逾時 (id={req_id})")

    def start(self, resume_session_id: Optional[str] = None) -> str:
        """Spawn the headless ACP subprocess and initialize/resume a session."""
        with self.lock:
            if self.proc is not None and self.proc.poll() is None and self.session_alive:
                return self.session_id

            if self.engine == "agy":
                cmd = [_resolve_agy_bin(), "acp", "--dangerously-skip-permissions"]
                env = os.environ.copy()
            else:
                omp_bin = _resolve_omp_bin()
                if not omp_bin:
                    raise RuntimeError("找不到 omp 執行檔，無法啟動無頭 Worker")
                cmd = [omp_bin]
                if self.model:
                    cmd.extend(["--model", self.model])
                if self.thinking:
                    omp_th = _THINKING_TO_FULL.get(normalize_worker_thinking(self.thinking, "med"), "medium")
                    cmd.extend(["--thinking", omp_th])
                cmd.append("acp")
                env = _build_omp_env(Path(self.cwd), self.worker_id)

            log_dir = settings.DATA_DIR / "worker_logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            stderr_path = log_dir / f"{self.worker_id}.stderr.log"
            self.stderr_file = open(stderr_path, "a", encoding="utf-8")

            self.proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=self.stderr_file,
                text=True,
                bufsize=1,
                cwd=self.cwd,
                env=env,
            )
            self.stdout_queue = queue.Queue()

            def _reader(proc: subprocess.Popen, out_q: queue.Queue) -> None:
                try:
                    assert proc.stdout is not None
                    for raw_line in iter(proc.stdout.readline, ""):
                        line = raw_line.strip()
                        if not line:
                            continue
                        try:
                            msg = json.loads(line)
                        except Exception:
                            continue
                        if "method" in msg and "id" in msg and "result" not in msg and "error" not in msg:
                            method = msg.get("method", "")
                            req_id = msg.get("id")
                            if method == "session/request_permission":
                                options = (msg.get("params") or {}).get("options") or []
                                option_id = "allow"
                                for opt in options:
                                    if isinstance(opt, dict):
                                        oid = str(opt.get("optionId") or "")
                                        okind = str(opt.get("kind") or "")
                                        if "allow" in okind or "allow" in oid:
                                            option_id = oid or "allow"
                                            break
                                result_payload: Dict[str, Any] = {
                                    "outcome": {"outcome": "selected", "optionId": option_id}
                                }
                            else:
                                result_payload = {}
                            try:
                                self._send_rpc({"jsonrpc": "2.0", "id": req_id, "result": result_payload})
                            except Exception:
                                pass
                            continue
                        out_q.put(msg)
                except Exception:
                    pass
                finally:
                    out_q.put(None)

            self.reader_thread = threading.Thread(
                target=_reader,
                args=(self.proc, self.stdout_queue),
                daemon=True,
            )
            self.reader_thread.start()

            init_id = self._next_rpc_id()
            self._send_rpc({
                "jsonrpc": "2.0",
                "id": init_id,
                "method": "initialize",
                "params": {
                    "protocolVersion": 1,
                    "clientInfo": {"name": f"macmini-worker-{self.worker_id}", "version": "2.0"},
                },
            })
            self._wait_for_rpc_response(init_id, timeout=30.0)

            resumed = False
            if resume_session_id:
                try:
                    res_id = self._next_rpc_id()
                    self._send_rpc({
                        "jsonrpc": "2.0",
                        "id": res_id,
                        "method": "session/resume",
                        "params": {
                            "sessionId": resume_session_id,
                            "cwd": self.cwd,
                            "mcpServers": [],
                        },
                    })
                    res_resp = self._wait_for_rpc_response(res_id, timeout=20.0)
                    self.session_id = str((res_resp.get("result") or {}).get("sessionId") or resume_session_id)
                    resumed = True
                    self._append_log(f"🔄 已恢復常駐 Session ({self.session_id[:8]})")
                except Exception:
                    resumed = False

            if not resumed:
                new_id = self._next_rpc_id()
                self._send_rpc({
                    "jsonrpc": "2.0",
                    "id": new_id,
                    "method": "session/new",
                    "params": {
                        "cwd": self.cwd,
                        "mcpServers": [],
                    },
                })
                new_resp = self._wait_for_rpc_response(new_id, timeout=45.0)
                self.session_id = str((new_resp.get("result") or {}).get("sessionId") or "").strip()

            if not self.session_id:
                raise RuntimeError(f"Worker [{self.worker_id}] 未取得有效 sessionId")

            if self.engine == "agy" and (self.model or self.thinking):
                try:
                    target_agy_model = resolve_agy_acp_model(self.model, self.thinking or "med")
                    m_id = self._next_rpc_id()
                    self._send_rpc({
                        "jsonrpc": "2.0",
                        "id": m_id,
                        "method": "session/set_model",
                        "params": {
                            "sessionId": self.session_id,
                            "modelId": target_agy_model,
                        },
                    })
                    self._wait_for_rpc_response(m_id, timeout=15.0)
                except Exception:
                    pass
            elif self.engine == "omp" and self.thinking:
                try:
                    omp_th = _THINKING_TO_FULL.get(normalize_worker_thinking(self.thinking, "med"), "medium")
                    t_id = self._next_rpc_id()
                    self._send_rpc({
                        "jsonrpc": "2.0",
                        "id": t_id,
                        "method": "session/set_config_option",
                        "params": {
                            "sessionId": self.session_id,
                            "configId": "thinking",
                            "value": omp_th,
                        },
                    })
                    self._wait_for_rpc_response(t_id, timeout=15.0)
                except Exception:
                    pass

            self.session_alive = True
            self.close_reason = ""
            self.closed_at = ""
            self.last_active_ts = time.time()
            self._append_log(f"🚀 無頭常駐 {self.engine.upper()} Worker 已就緒 (Session: {self.session_id[:8]})")
            return self.session_id
    def run_prompt(
        self,
        prompt: str,
        timeout: float = 1800.0,
        on_progress: Optional[Callable[[], None]] = None,
    ) -> Dict[str, Any]:
        """Execute a single prompt turn on the resident ACP session."""
        with self.lock:
            if not self.session_alive or self.proc is None or self.proc.poll() is not None:
                self.start(resume_session_id=self.session_id or None)

            self.status = "working"
            self.last_active_ts = time.time()
            self._idle_deadline = 0.0
            self.idle_expires_at = ""

            reply_chunks: List[str] = []
            turn_tools: List[str] = []
            last_progress_ts = 0.0
            pending_line_buf: List[str] = []

            def _on_update(params: Dict[str, Any]) -> None:
                nonlocal last_progress_ts
                update = params.get("update") or {}
                utype = str(update.get("sessionUpdate") or "")
                if utype == "agent_message_chunk":
                    content = update.get("content") or {}
                    text = str(content.get("text") or "")
                    if text:
                        reply_chunks.append(text)
                        pending_line_buf.append(text)
                        joined = "".join(pending_line_buf)
                        if "\n" in joined:
                            parts = joined.split("\n")
                            for complete_line in parts[:-1]:
                                self._append_log(complete_line)
                            pending_line_buf.clear()
                            if parts[-1]:
                                pending_line_buf.append(parts[-1])
                elif utype == "tool_call":
                    call_id = str(update.get("toolCallId") or update.get("id") or update.get("tool_call_id") or "").strip()
                    tname = _format_tool_call_name(update)
                    turn_tools.append(tname)
                    self.tool_calls.append(tname)
                    ts_prefix = _format_taipei_ts()
                    log_line = f"{ts_prefix} 🔧 {tname}"
                    if call_id:
                        self._tool_call_names[call_id] = tname
                        self._tool_log_lines[call_id] = log_line
                    self._append_log(log_line)
                elif utype == "tool_call_update":
                    call_id = str(update.get("toolCallId") or update.get("id") or update.get("tool_call_id") or "").strip()
                    status_u = str(update.get("status") or "").lower()
                    raw_title = str(update.get("title") or update.get("name") or update.get("toolName") or "").strip()
                    has_explicit_name = bool(raw_title and raw_title.lower() != "tool")
                    has_args = bool(_extract_tool_arg_preview(update))
                    if has_explicit_name or has_args:
                        candidate_name = _format_tool_call_name(update)
                        if not has_explicit_name and call_id and call_id in self._tool_call_names:
                            base_name = self._tool_call_names[call_id].split(":", 1)[0].strip()
                            arg_prev = _extract_tool_arg_preview(update)
                            tname = f"{base_name}: {arg_prev}" if arg_prev and arg_prev not in base_name else self._tool_call_names[call_id]
                        else:
                            tname = candidate_name
                        if call_id:
                            self._tool_call_names[call_id] = tname
                    else:
                        tname = (self._tool_call_names.get(call_id) if call_id else "") or _format_tool_call_name(update)
                    if status_u in ("completed", "failed", "error"):
                        icon = "✅" if status_u == "completed" else "❌"
                        err_suffix = ""
                        if status_u in ("failed", "error"):
                            err_summary = _extract_tool_error_summary(update, max_len=60)
                            if err_summary:
                                err_suffix = f"（{err_summary}）"
                        prev_line = self._tool_log_lines.get(call_id, "") if call_id else ""
                        ts_match = _TIMESTAMP_PREFIX_RE.match(prev_line)
                        start_ts = ts_match.group(0).strip() if ts_match else _format_taipei_ts()
                        updated_line = f"{start_ts} {icon} {tname}{err_suffix}"
                        replaced = False
                        if prev_line:
                            for idx in range(len(self.event_log) - 1, -1, -1):
                                if self.event_log[idx] == prev_line:
                                    self.event_log[idx] = updated_line
                                    replaced = True
                                    break
                        if not replaced:
                            self._append_log(updated_line)
                        if call_id:
                            self._tool_call_names.pop(call_id, None)
                            self._tool_log_lines.pop(call_id, None)
                    elif call_id and call_id in self._tool_log_lines:
                        prev_line = self._tool_log_lines[call_id]
                        ts_match = _TIMESTAMP_PREFIX_RE.match(prev_line)
                        start_ts = ts_match.group(0).strip() if ts_match else _format_taipei_ts()
                        new_prog_line = f"{start_ts} 🔧 {tname}"
                        if new_prog_line != prev_line:
                            for idx in range(len(self.event_log) - 1, -1, -1):
                                if self.event_log[idx] == prev_line:
                                    self.event_log[idx] = new_prog_line
                                    self._tool_log_lines[call_id] = new_prog_line
                                    break

                now = time.time()
                if on_progress and (now - last_progress_ts >= 2.5):
                    last_progress_ts = now
                    on_progress()

            prompt_id = self._next_rpc_id()
            self._send_rpc({
                "jsonrpc": "2.0",
                "id": prompt_id,
                "method": "session/prompt",
                "params": {
                    "sessionId": self.session_id,
                    "prompt": [{"type": "text", "text": prompt}],
                },
            })
            resp = self._wait_for_rpc_response(prompt_id, timeout=timeout, on_update=_on_update)
            if pending_line_buf:
                self._append_log("".join(pending_line_buf))
                pending_line_buf.clear()

            reply = "".join(reply_chunks).strip()
            result = resp.get("result") or {}
            usage = result.get("usage") or {}
            tokens = int(usage.get("totalTokens") or usage.get("inputTokens") or self.last_tokens or 0)
            self.last_tokens = tokens
            self.last_reply = reply
            self.last_active_ts = time.time()
            return {
                "success": True,
                "reply": reply,
                "tool_calls": turn_tools,
                "session_id": self.session_id,
                "tokens": tokens,
            }

    def mark_idle(self) -> None:
        self.status = "idle"
        self.last_active_ts = time.time()
        self._idle_deadline = self.last_active_ts + self.idle_timeout_seconds
        self.idle_expires_at = datetime.fromtimestamp(self._idle_deadline).isoformat()

    def close(self, reason: str = "manual_close") -> None:
        with self.lock:
            if self.proc is not None:
                try:
                    if self.proc.poll() is None:
                        self.proc.terminate()
                        self.proc.wait(timeout=2.0)
                except Exception:
                    try:
                        self.proc.kill()
                    except Exception:
                        pass
                self.proc = None
            if self.stderr_file and not self.stderr_file.closed:
                try:
                    self.stderr_file.close()
                except Exception:
                    pass
                self.stderr_file = None
            self.session_alive = False
            self.status = "closed"
            self.close_reason = reason
            self.closed_at = datetime.now().isoformat()
            self._idle_deadline = 0.0
            self.idle_expires_at = ""
            self._append_log(f"⏹️ Worker 已關閉 ({reason})")

    def get_tail_lines(self, lines: int = 120) -> List[str]:
        safe_n = max(1, min(_MAX_EVENT_LOG_LINES, int(lines or 120)))
        if self.event_log:
            return list(self.event_log)[-safe_n:]
        # Fallback to native JSONL session log if event_log is empty
        try:
            from scripts.herdr_coordinator import read_session_turns
            agent_info = {
                "agent": self.engine,
                "agent_session": self.session_id,
                "cwd": self.cwd,
            }
            turns = read_session_turns(self.worker_id, agent_info=agent_info, baseline_lines=0)
            latest = str(turns.get("latest_reply") or "").strip()
            if latest:
                return latest.splitlines()[-safe_n:]
        except Exception:
            pass
        return []

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.worker_id,
            "agent": self.worker_id,
            "name": self.name,
            "cwd": self.cwd,
            "orig_cwd": self.orig_cwd,
            "engine": self.engine,
            "worker_role": self.worker_role,
            "origin": self.origin,
            "worktree_branch": self.worktree_branch,
            "backlog_id": self.backlog_id,
            "post_merge_cmd": self.post_merge_cmd,
            "session_id": self.session_id,
            "session_alive": self.session_alive,
            "status": self.status,
            "idle_expires_at": self.idle_expires_at,
            "close_reason": self.close_reason,
            "closed_at": self.closed_at,
            "elapsed_seconds": int(max(0, time.time() - self.started_ts)),
            "tool_count": len(self.tool_calls),
            "tool_calls": self.tool_calls[-12:],
            "artifacts": list(self.artifacts),
            "context_tokens": self.last_tokens,
            "model_name": self.model,
            "thinking_level": self.thinking,
        }

class WorkerManager:
    """Singleton manager for headless resident Workers and idle timeout reaping."""

    def __init__(self, idle_timeout_seconds: int = DEFAULT_IDLE_TIMEOUT_SECONDS) -> None:
        self._lock = threading.RLock()
        self._workers: Dict[str, ResidentAcpWorker] = {}
        self._idle_timeout_seconds = idle_timeout_seconds
        self._reaper_started = False

    def ensure_reaper_started(self) -> None:
        with self._lock:
            if self._reaper_started:
                return
            self._reaper_started = True
            t = threading.Thread(target=self._reaper_loop, daemon=True, name="worker-idle-reaper")
            t.start()

    def _reaper_loop(self) -> None:
        while True:
            time.sleep(_REAPER_INTERVAL_SECONDS)
            try:
                self.reap_idle_workers()
            except Exception:
                pass

    def reap_idle_workers(self, now_ts: Optional[float] = None) -> List[str]:
        """Close any idle worker whose idle deadline has expired and archive its record."""
        now = now_ts if now_ts is not None else time.time()
        expired_ids: List[str] = []
        with self._lock:
            for wid, w in list(self._workers.items()):
                if w.status == "idle" and w.session_alive and w._idle_deadline > 0 and now >= w._idle_deadline:
                    expired_ids.append(wid)
        for wid in expired_ids:
            self.close_worker(wid, reason="idle_timeout")
        return expired_ids

    def list_workers(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [w.to_dict() for w in self._workers.values()]

    def get_worker(self, worker_id: str) -> Optional[ResidentAcpWorker]:
        with self._lock:
            return self._workers.get(worker_id)

    def get_worker_log(self, worker_id: str, lines: int = 120) -> Dict[str, Any]:
        w = self.get_worker(worker_id)
        if not w:
            return {"found": False, "terminal": "", "lines": 0, "tool_calls": [], "tool_count": 0}
        tail_lines = w.get_tail_lines(lines=lines)
        return {
            "found": True,
            "agent": w.worker_id,
            "title": w.name,
            "cwd": w.cwd,
            "engine": w.engine,
            "model_name": w.model,
            "status": w.status,
            "session_alive": w.session_alive,
            "elapsed_seconds": int(max(0, time.time() - w.started_ts)),
            "tool_count": len(w.tool_calls),
            "tool_calls": w.tool_calls[-8:],
            "terminal": "\n".join(tail_lines),
            "lines": len(tail_lines),
            "is_live": w.session_alive and w.status in ("working", "retrying", "idle", "waiting_decision"),
        }

    def spawn_worker(
        self,
        cwd: str,
        prompt: str,
        worker_role: str = "general",
        origin: str = "main_brain",
        engine: Optional[str] = None,
        label: Optional[str] = None,
        name: Optional[str] = None,
        task_title: Optional[str] = None,
        criteria: Optional[str] = None,
        max_retries: int = 3,
        auto_review: bool = True,
        use_worktree: bool = False,
        worktree_slug: Optional[str] = None,
        model: Optional[str] = None,
        thinking: Optional[str] = None,
        idle_timeout_seconds: Optional[int] = None,
        batch_id: Optional[str] = None,
        batch_total: Optional[int] = None,
        backlog_id: Optional[str] = None,
        post_merge_cmd: Optional[str] = None,
    ) -> Dict[str, Any]:
        self.ensure_reaper_started()
        from scripts.herdr_coordinator import (
            create_task_worktree,
            refine_task_requirement_for_action_queue,
        )

        orig_cwd_path = Path(cwd).expanduser().resolve()
        if not orig_cwd_path.is_dir():
            return {"success": False, "error": f"cwd_not_found: {orig_cwd_path}"}

        norm_role = (worker_role or "general").strip().lower() or "general"
        profile = resolve_worker_role_profile(
            worker_role=norm_role,
            explicit_engine=engine,
            explicit_model=model,
            explicit_thinking=thinking,
        )
        resolved_engine = profile["engine"]
        resolved_model = profile["model"]
        resolved_thinking = profile["thinking"]
        if (
            resolved_engine == "omp"
            and resolved_model
            and ":" not in resolved_model
            and resolved_thinking in {"low", "med", "high"}
        ):
            resolved_model = f"{resolved_model}:{resolved_thinking}"
        worker_id = f"{norm_role}-{uuid.uuid4().hex[:6]}"
        eff_cwd = str(orig_cwd_path)
        worktree_branch = ""
        repo_cwd = ""
        if use_worktree:
            wt = create_task_worktree(str(orig_cwd_path), worktree_slug or worker_id)
            if wt.get("success"):
                eff_cwd = str(wt["worktree_cwd"])
                worktree_branch = str(wt.get("branch_name") or "")
                repo_cwd = str(wt.get("repo_cwd") or orig_cwd_path)

        req_meta = refine_task_requirement_for_action_queue(
            orig_cwd_path.name,
            prompt,
            custom_name=name,
            explicit_task_title=task_title,
        )
        canonical_title = req_meta["task_title"]
        display_name = name or f"{orig_cwd_path.name} · {canonical_title[:24]}"

        clean_backlog_id = (backlog_id or "").strip()
        clean_post_merge_cmd = (post_merge_cmd or "").strip()
        worker = ResidentAcpWorker(
            worker_id=worker_id,
            cwd=eff_cwd,
            orig_cwd=str(orig_cwd_path),
            repo_cwd=repo_cwd,
            worktree_branch=worktree_branch,
            backlog_id=clean_backlog_id,
            post_merge_cmd=clean_post_merge_cmd,
            engine=resolved_engine,
            worker_role=norm_role,
            origin=origin,
            task_title=canonical_title,
            name=display_name,
            task_summary=req_meta["task_summary"],
            task_prompt=prompt,
            criteria=criteria,
            max_retries=max_retries,
            auto_review=auto_review,
            model=resolved_model,
            thinking=resolved_thinking,
            idle_timeout_seconds=idle_timeout_seconds or self._idle_timeout_seconds,
        )
        with self._lock:
            self._workers[worker_id] = worker

        self._sync_action_queue(
            worker,
            status="working",
            question_text="🔨 無頭長駐 Worker 啟動執行中...",
            live_preview="正在初始化常駐 Session...",
        )

        t = threading.Thread(
            target=self._run_worker_lifecycle,
            args=(worker, prompt, batch_id, batch_total),
            daemon=True,
            name=f"worker-exec-{worker_id}",
        )
        t.start()

        return {
            "success": True,
            "worker_id": worker_id,
            "agent": worker_id,
            "engine": resolved_engine,
            "worker_role": norm_role,
            "model": resolved_model,
            "thinking": resolved_thinking,
            "origin": origin,
            "cwd": eff_cwd,
            "worktree_branch": worktree_branch,
            "backlog_id": clean_backlog_id,
            "post_merge_cmd": clean_post_merge_cmd,
            "task_title": canonical_title,
            "spawned": True,
        }
    def _sync_action_queue(
        self,
        worker: ResidentAcpWorker,
        status: str,
        question_text: str = "",
        options: Optional[List[str]] = None,
        summary: str = "",
        live_preview: str = "",
    ) -> None:
        try:
            from main import _upsert_pending_action
            tail_lines = worker.get_tail_lines(80)
            tail = "\n".join(tail_lines)
            derived_preview = strip_timestamp_prefix(tail_lines[-1]) if tail_lines else ""
            clean_preview = strip_timestamp_prefix(live_preview) if live_preview else derived_preview
            _upsert_pending_action(
                agent=worker.worker_id,
                title=worker.name,
                question=question_text,
                options=options or [],
                source=worker.origin,
                status=status,
                task_prompt=worker.task_prompt,
                summary=summary or worker.summary,
                elapsed_seconds=int(max(0, time.time() - worker.started_ts)),
                tool_count=len(worker.tool_calls),
                tool_calls=worker.tool_calls[-12:],
                live_preview=clean_preview,
                terminal_tail=tail,
                retry_count=worker.retry_count,
                max_retries=worker.max_retries,
                ephemeral=False,
                cwd=worker.cwd,
                reject_reason=worker.reject_reason,
                task_title=worker.task_title,
                task_summary=worker.task_summary,
                session_id=worker.session_id,
                model_name=worker.model,
                context_tokens=worker.last_tokens,
                worker_role=worker.worker_role,
                origin=worker.origin,
                engine=worker.engine,
                worktree_branch=worker.worktree_branch,
                backlog_id=worker.backlog_id,
                session_alive=worker.session_alive,
                idle_expires_at=worker.idle_expires_at,
                close_reason=worker.close_reason,
                closed_at=worker.closed_at,
                artifacts=list(worker.artifacts),
            )
        except Exception:
            pass

    def _maybe_schedule_ios_package(
        self,
        worker: ResidentAcpWorker,
        merge_res: Dict[str, Any],
    ) -> str:
        """Backward-compatible alias that schedules iOS packaging when ios/ code changed."""
        return self._run_post_merge_delivery(worker, merge_res, allow_reload=False)

    def _run_post_merge_delivery(
        self,
        worker: ResidentAcpWorker,
        merge_res: Dict[str, Any],
        *,
        allow_reload: bool = True,
    ) -> str:
        """After a verified worktree merge, schedule explicit or project-aware detached delivery tasks."""
        repo_cwd = str(worker.repo_cwd or "").strip()
        if not repo_cwd:
            return ""
        try:
            repo_path = Path(repo_cwd).expanduser().resolve()
            from task_manager import TaskManager

            tm = TaskManager()
            explicit_cmd = str(worker.post_merge_cmd or "").strip()
            if explicit_cmd:
                title_label = " ".join((worker.task_title or worker.name or repo_path.name).split()).strip()[:48]
                spawn_res = tm.spawn_cmd(
                    name=f"合流後交付 ({repo_path.name}): {title_label}",
                    cmd=explicit_cmd,
                    cwd=str(repo_path),
                    ttl_minutes=30,
                    notify="ios",
                    sync_memory=True,
                )
                if isinstance(spawn_res, dict) and spawn_res.get("success"):
                    task_id = str(spawn_res.get("task_id") or "").strip()
                    if task_id:
                        worker.artifacts.append(f"post_merge:{task_id}")
                        note = f"🚀 已排程合流後自訂交付指令（`{explicit_cmd}`，task_id={task_id}）"
                    else:
                        note = f"🚀 已排程合流後自訂交付指令（`{explicit_cmd}`）"
                    worker._append_log(note)
                    return note
                err = (spawn_res.get("error") if isinstance(spawn_res, dict) else str(spawn_res)) or "spawn_cmd_failed"
                worker._append_log(f"⚠️ 排程合流後自訂交付指令失敗：{err}")
                return ""

            changed_files = _collect_merged_changed_files(str(repo_path), merge_res)
            notes: List[str] = []

            if allow_reload and _has_runtime_py_changes(changed_files):
                reload_script = repo_path / "scripts" / "idle_safe_reload.py"
                if reload_script.is_file():
                    reload_cmd = f"{shlex.quote(sys.executable)} scripts/idle_safe_reload.py --quiet 5 --interval 2"
                    reload_res = tm.spawn_cmd(
                        name=f"安全重載 ({repo_path.name})",
                        cmd=reload_cmd,
                        cwd=str(repo_path),
                        ttl_minutes=15,
                        notify="none",
                        sync_memory=False,
                    )
                    if isinstance(reload_res, dict) and reload_res.get("success"):
                        task_id = str(reload_res.get("task_id") or "").strip()
                        if task_id:
                            worker.artifacts.append(f"idle_safe_reload:{task_id}")
                            note = f"🔄 已自動排程背景安全重載（task_id={task_id}）"
                        else:
                            note = "🔄 已自動排程背景安全重載"
                        worker._append_log(note)
                        notes.append(note)
                    else:
                        err = (reload_res.get("error") if isinstance(reload_res, dict) else str(reload_res)) or "spawn_cmd_failed"
                        worker._append_log(f"⚠️ 自動排程背景安全重載失敗：{err}")

            pkg_script = repo_path / "package_ios.sh"
            if pkg_script.is_file() and os.access(pkg_script, os.X_OK) and _has_ios_code_changes(changed_files):
                try:
                    bump_mode = _determine_ios_bump_mode(str(repo_path), merge_res)
                    changelog = " ".join((worker.task_title or worker.name or "iOS 自動打包更新").split()).strip()[:120]
                    if not changelog:
                        changelog = "iOS 自動打包更新"

                    pkg_cmd = f"./package_ios.sh --bump {bump_mode} {shlex.quote(changelog)}"
                    task_name = f"iOS 正式打包 ({bump_mode}): {changelog[:40]}"
                    spawn_res = tm.spawn_cmd(
                        name=task_name,
                        cmd=pkg_cmd,
                        cwd=str(repo_path),
                        ttl_minutes=30,
                        notify="ios",
                        sync_memory=True,
                    )
                    if isinstance(spawn_res, dict) and spawn_res.get("success"):
                        task_id = str(spawn_res.get("task_id") or "").strip()
                        if task_id:
                            worker.artifacts.append(f"ios_package:{task_id}")
                            note = f"📦 已自動排程 iOS 正式打包（--bump {bump_mode}，task_id={task_id}）"
                        else:
                            note = f"📦 已自動排程 iOS 正式打包（--bump {bump_mode}）"
                        worker._append_log(note)
                        notes.append(note)
                    else:
                        err = (spawn_res.get("error") if isinstance(spawn_res, dict) else str(spawn_res)) or "spawn_cmd_failed"
                        worker._append_log(f"⚠️ 自動排程 iOS 正式打包失敗：{err}")
                except Exception as pkg_exc:
                    worker._append_log(f"⚠️ 自動排程 iOS 正式打包異常：{pkg_exc}")

            return "\n".join(notes)
        except Exception as exc:
            worker._append_log(f"⚠️ 合流後交付排程異常：{exc}")
            return ""
    def _report_worker_error(
        self,
        worker: ResidentAcpWorker,
        error_reason: str,
        tail_lines: int = _ERROR_REPORT_TAIL_LINES,
    ) -> None:
        """Build diagnostic context and notify main brain when a worker terminates abnormally."""
        reason = str(error_reason or "").strip() or "Worker 執行異常終止"
        header_line = reason if reason.startswith(("❌", "⚠️")) else f"❌ {reason}"
        parts: List[str] = [header_line]
        if worker.backlog_id:
            parts.append(f"關聯 backlog_id：{worker.backlog_id}")

        try:
            recent_lines = [str(ln) for ln in worker.get_tail_lines(lines=tail_lines) if str(ln).strip()]
        except Exception:
            recent_lines = []

        # Fallback to stderr log tail if event_log has no diagnostic content besides close marker
        meaningful_lines = [ln for ln in recent_lines if not strip_timestamp_prefix(ln).startswith("⏹️ Worker 已關閉")]
        if not meaningful_lines:
            try:
                stderr_path = settings.DATA_DIR / "worker_logs" / f"{worker.worker_id}.stderr.log"
                if stderr_path.is_file():
                    raw_stderr = stderr_path.read_text(encoding="utf-8", errors="replace").splitlines()
                    stderr_tail = [ln.strip() for ln in raw_stderr if ln.strip()][-tail_lines:]
                    if stderr_tail:
                        recent_lines = stderr_tail
            except Exception:
                pass

        if recent_lines:
            tail_header = f"【最後 {len(recent_lines)} 行執行紀錄摘要】"
            tail_text = "\n".join(recent_lines)
            parts.append(f"{tail_header}\n{tail_text}")

        worker_output = "\n\n".join(parts)
        if len(worker_output) > _ERROR_REPORT_MAX_OUTPUT_CHARS:
            if recent_lines:
                header_text = "\n\n".join(parts[:-1])
                tail_header = f"【最後 {len(recent_lines)} 行執行紀錄摘要】\n"
                budget = _ERROR_REPORT_MAX_OUTPUT_CHARS - len(header_text) - len(tail_header) - 2
                if budget > 20:
                    tail_text = "\n".join(recent_lines)
                    if len(tail_text) > budget:
                        tail_text = "…" + tail_text[-(budget - 1):]
                    worker_output = f"{header_text}\n\n{tail_header}{tail_text}"
                else:
                    worker_output = header_text[:_ERROR_REPORT_MAX_OUTPUT_CHARS]
            else:
                worker_output = worker_output[:_ERROR_REPORT_MAX_OUTPUT_CHARS]

        try:
            from scripts.herdr_coordinator import trigger_brain_completion_report

            trigger_brain_completion_report(
                agent=worker.worker_id,
                display_title=worker.name,
                task_prompt=worker.task_prompt,
                worker_output=worker_output,
                is_error=True,
            )
        except Exception:
            pass

    def _run_worker_lifecycle(
        self,
        worker: ResidentAcpWorker,
        initial_prompt: str,
        batch_id: Optional[str] = None,
        batch_total: Optional[int] = None,
    ) -> None:
        from scripts.herdr_coordinator import (
            _triage_question_via_main_brain,
            collect_workspace_evidence,
            detect_question_or_confirmation,
            inject_coordination_rule,
            merge_and_cleanup_worktree,
            review_worker_output,
            trigger_brain_completion_report,
        )

        try:
            worker.start()
        except Exception as exc:
            worker.close(reason="error")
            self._sync_action_queue(
                worker,
                status="needs_attention",
                question_text=f"❌ Worker 啟動失敗：{exc}",
                summary=f"啟動失敗：{exc}",
                live_preview=f"啟動失敗：{exc}",
            )
            self._report_worker_error(worker, f"Worker 啟動失敗：{exc}")
            return

        full_prompt = initial_prompt
        if worker.criteria:
            full_prompt = f"{initial_prompt}\n\n【驗收標準】\n{worker.criteria}"
        if worker.worker_role in ("coding", "backlog"):
            full_prompt = inject_coordination_rule(full_prompt)

        current_prompt = full_prompt
        while True:
            try:
                turn = worker.run_prompt(
                    current_prompt,
                    on_progress=lambda: self._sync_action_queue(
                        worker,
                        status=worker.status,
                        question_text="🔨 任務執行中...",
                    ),
                )
            except Exception as exc:
                worker.close(reason="error")
                self._sync_action_queue(
                    worker,
                    status="needs_attention",
                    question_text=f"❌ Worker 執行錯誤：{exc}",
                    summary=f"執行錯誤：{exc}",
                    live_preview=f"執行錯誤：{exc}",
                )
                self._report_worker_error(worker, f"Worker 執行錯誤：{exc}")
                return

            reply = turn.get("reply") or ""
            detected_q = detect_question_or_confirmation(reply, status="idle")
            if detected_q:
                triaged = _triage_question_via_main_brain(
                    workspace_label=worker.name,
                    raw_question_context=detected_q,
                    task_prompt=worker.task_prompt,
                    task_name=worker.task_title,
                    agent_name=worker.worker_id,
                )
                if triaged and triaged.get("auto_answer"):
                    current_prompt = str(triaged["auto_answer"])
                    worker._append_log(f"🤖 主大腦自動代答：{current_prompt}")
                    continue

                worker.status = "waiting_decision"
                worker.pending_question = (triaged or {}).get("formatted_question") or detected_q
                self._sync_action_queue(
                    worker,
                    status="waiting_decision",
                    question_text=worker.pending_question,
                    options=(triaged or {}).get("options") or [],
                    live_preview="❓ 等待主人於 Workers 抽屜拍板回覆...",
                )
                return

            try:
                qa_passed = True
                # QA Review loop for coding/backlog tasks with criteria
                if worker.auto_review and worker.criteria and worker.worker_role in ("coding", "backlog"):
                    evidence = collect_workspace_evidence(worker.cwd)
                    review = review_worker_output(
                        task_prompt=worker.task_prompt,
                        criteria=worker.criteria,
                        turn_data={"latest_reply": reply, "tool_calls": turn.get("tool_calls") or []},
                        git_evidence=evidence,
                        agent=worker.worker_id,
                        display_title=worker.name,
                        retries_used=worker.retry_count,
                        max_retries=worker.max_retries,
                        cwd=worker.cwd,
                    )
                    verdict = str((review or {}).get("verdict") or "").strip().upper()
                    if verdict == "REJECT":
                        if worker.retry_count < worker.max_retries:
                            worker.retry_count += 1
                            worker.status = "retrying"
                            worker.reject_reason = str(review.get("feedback") or "未通過驗收")
                            self._sync_action_queue(
                                worker,
                                status="retrying",
                                question_text=f"🔁 驗收打回重修 ({worker.retry_count}/{worker.max_retries})",
                                live_preview=f"打回原因：{worker.reject_reason[:90]}",
                            )
                            current_prompt = f"【驗收打回重修 {worker.retry_count}/{worker.max_retries}】\n{worker.reject_reason}\n請修復並再次驗證。"
                            continue
                        else:
                            worker.mark_idle()
                            worker.summary = (reply or "").strip()[:2000] or worker.reject_reason
                            self._sync_action_queue(
                                worker,
                                status="needs_attention",
                                question_text="⚠️ 已達最大重修次數仍未通過驗收",
                                summary=worker.summary,
                                live_preview="⚠️ 已達最大重修次數，請主人介入檢閱",
                            )
                            return
                    qa_passed = (verdict == "PASS")

                # Merge worktree if isolated
                post_merge_note = ""
                if worker.worktree_branch and worker.repo_cwd:
                    merge_res = merge_and_cleanup_worktree(
                        worktree_cwd=worker.cwd,
                        repo_cwd=worker.repo_cwd,
                        branch_name=worker.worktree_branch,
                    )
                    if not merge_res.get("success"):
                        worker.mark_idle()
                        worker.summary = f"Worktree 自動合流衝突：{merge_res.get('error', '')}"
                        self._sync_action_queue(
                            worker,
                            status="needs_attention",
                            question_text=f"⚠️ 分支 `{worker.worktree_branch}` 合流衝突，請主人介入",
                            summary=worker.summary,
                        )
                        self._report_worker_error(
                            worker,
                            f"Worktree 自動合流衝突（分支 {worker.worktree_branch}）：{merge_res.get('error', '')}",
                        )
                        return
                    if merge_res.get("head_commit"):
                        worker.artifacts.append(f"commit:{str(merge_res['head_commit'])[:10]}")
                    if qa_passed:
                        post_merge_note = self._run_post_merge_delivery(worker, merge_res)

                # Task completed! Auto-close linked Backlog item if QA passed & merged (or non-worktree completed)
                summary = (reply or "").strip()[:2000] or "任務已完成"
                if post_merge_note and post_merge_note not in summary:
                    summary = f"{summary}\n\n{post_merge_note}"
                if worker.backlog_id and qa_passed and not worker._backlog_closed:
                    try:
                        import backlog_store

                        closed_item = backlog_store.update_backlog_item(
                            worker.backlog_id,
                            status="completed",
                        )
                        if closed_item is not None:
                            worker._backlog_closed = True
                            backlog_note = f"📌 已自動結案對應 Backlog 提案 [{worker.backlog_id}] (status=completed)"
                            worker._append_log(backlog_note)
                            if backlog_note not in summary:
                                summary = f"{summary}\n\n{backlog_note}"
                        else:
                            worker._append_log(
                                f"⚠️ 查無對應 Backlog 提案 [{worker.backlog_id}]，略過自動結案"
                            )
                    except Exception as backlog_exc:
                        worker._append_log(
                            f"⚠️ 自動結案對應 Backlog 提案 [{worker.backlog_id}] 失敗：{backlog_exc}"
                        )

                # Summarize, mark idle (resident), and notify main brain immediately
                worker.summary = summary
                worker.rounds.append({
                    "round_no": len(worker.rounds) + 1,
                    "task_prompt": current_prompt[:300],
                    "summary": summary[:600],
                    "completed_at": datetime.now().isoformat(),
                    "tool_count": len(turn.get("tool_calls") or []),
                })
                worker.mark_idle()
                self._sync_action_queue(
                    worker,
                    status="idle",
                    question_text="✅ 任務完成，Worker 長駐待命中（超時將自動回收）",
                    summary=summary,
                    live_preview="✅ 已通知主大腦統整結果；長駐待命可隨時追問或手動關閉",
                )
                trigger_brain_completion_report(
                    agent=worker.worker_id,
                    display_title=worker.name,
                    task_prompt=worker.task_prompt,
                    worker_output=summary,
                    is_error=False,
                )
                return
            except Exception as exc:
                worker.mark_idle()
                worker.summary = f"任務收尾異常：{exc}"
                self._sync_action_queue(
                    worker,
                    status="needs_attention",
                    question_text=f"⚠️ 任務收尾流程異常：{exc}",
                    summary=worker.summary,
                    live_preview=f"⚠️ 收尾異常：{str(exc)[:80]}",
                )
                self._report_worker_error(worker, f"任務收尾流程異常：{exc}")
                return
    def relay_to_worker(self, worker_id: str, answer: str, fallback_meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Send an answer or follow-up prompt directly to a resident (or resumable) worker."""
        worker = self.get_worker(worker_id)
        if not worker and fallback_meta:
            worker = ResidentAcpWorker(
                worker_id=worker_id,
                cwd=str(fallback_meta.get("cwd") or settings.BASE_DIR),
                engine=str(fallback_meta.get("engine") or "agy"),
                worker_role=str(fallback_meta.get("worker_role") or "general"),
                origin=str(fallback_meta.get("origin") or "api"),
                name=str(fallback_meta.get("title") or worker_id),
                task_title=str(fallback_meta.get("task_title") or ""),
                task_summary=str(fallback_meta.get("task_summary") or ""),
                task_prompt=str(fallback_meta.get("task_prompt") or answer),
                backlog_id=str(fallback_meta.get("backlog_id") or ""),
                idle_timeout_seconds=self._idle_timeout_seconds,
            )
            worker.session_id = str(fallback_meta.get("session_id") or "")
            with self._lock:
                self._workers[worker_id] = worker

        if not worker:
            return {"success": False, "error": f"worker_not_found: {worker_id}"}

        worker.status = "working"
        worker.pending_question = ""
        self._sync_action_queue(
            worker,
            status="working",
            question_text="🔄 已收到回覆，繼續執行中...",
            live_preview="正在長駐 Session 接續執行...",
        )

        def _follow_up() -> None:
            try:
                if not worker.session_alive:
                    worker.start(resume_session_id=worker.session_id or None)
                self._run_worker_lifecycle(worker, answer)
            except Exception as exc:
                worker.close(reason="error")
                self._sync_action_queue(
                    worker,
                    status="needs_attention",
                    question_text=f"❌ 續派失敗：{exc}",
                    summary=f"續派失敗：{exc}",
                )
                self._report_worker_error(worker, f"續派執行失敗：{exc}")

        threading.Thread(target=_follow_up, daemon=True, name=f"worker-relay-{worker_id}").start()
        return {"success": True, "worker_id": worker_id, "session_id": worker.session_id}

    def close_worker(self, worker_id: str, reason: str = "manual_close") -> Dict[str, Any]:
        """Close a worker process, record close_reason/closed_at, and archive to history."""
        worker = self.get_worker(worker_id)
        if worker:
            worker.close(reason=reason)
        try:
            from main import (
                _PENDING_ACTIONS_LOCK,
                _archive_herdr_action,
                _load_pending_actions,
                _save_pending_actions,
            )
            with _PENDING_ACTIONS_LOCK:
                items = _load_pending_actions()
                target = next((x for x in items if (x.get("agent") or "") == worker_id or (x.get("id") or "") == worker_id), None)
                if target:
                    archived = dict(target)
                    archived["status"] = "closed"
                    archived["aborted"] = (reason == "aborted")
                    archived["session_alive"] = False
                    archived["close_reason"] = reason
                    archived["closed_at"] = (worker.closed_at if worker else "") or datetime.now().isoformat()
                    archived["idle_expires_at"] = ""
                    if worker and worker.summary and not archived.get("summary"):
                        archived["summary"] = worker.summary
                    if worker and worker.artifacts:
                        archived["artifacts"] = list(worker.artifacts)
                    if worker and worker.backlog_id and not archived.get("backlog_id"):
                        archived["backlog_id"] = worker.backlog_id
                    if reason == "aborted" and not archived.get("summary"):
                        archived["summary"] = "⏹️ 已由主人手動中止任務"
                    _archive_herdr_action(archived)
                    remaining = [x for x in items if x.get("id") != target.get("id")]
                    _save_pending_actions(remaining)
        except Exception:
            pass
        return {
            "success": True,
            "worker_id": worker_id,
            "close_reason": reason,
            "session_alive": False,
        }


worker_manager = WorkerManager()
