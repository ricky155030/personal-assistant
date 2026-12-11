"""
Mac mini Assistant 背景任務管理器 (Background Task Manager)
職責：
1. 登記與分離啟動 (Spawn) 背景長任務腳本 (Detached OS Process)
2. 輸出日誌導流至 data/task_logs/<task_id>.log，隨時支援 tail 追查
3. 支援生命週期安全閥 (TTL)，超時自動終止防範死鎖
4. 智慧巡檢與自動修剪 (Pruning)，定期清理已結束的 PID 與過期日誌，防止 json 膨脹
5. 提供 CLI 指令與 Telegram 介面隨時查詢狀態與一鍵停止 (Kill Switch)
"""

import os
import sys

# 跨平台 UTF-8 輸出防護：防止 Windows 終端預設 cp1252 編碼拋出 UnicodeEncodeError
if sys.platform == "win32":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import re
import html
import json
import time
import signal
import argparse
import tempfile
import threading
import subprocess
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Dict, Any, Optional, Union

try:
    import fcntl as _fcntl
except ImportError:
    _fcntl = None

from common.venv_guard import ensure_venv
ensure_venv()

from config import settings
from common.background_task import TaskCategory, format_jsonl_entry, infer_task_category

_VALID_TASK_CATEGORIES = tuple(c.value for c in TaskCategory)
_SPAWN_LINE_RE = re.compile(r"^任務啟動:\s*(.+?)\s*\(ID:\s*([^,]+?),\s*目標:\s*(.+?),\s*TTL:\s*(\d+)m\)\s*$")
_WRAPPER_END_RE = re.compile(r"任務結束\s*\(Exit=([^,]+),\s*耗時=([^)]+)\)")
TASKS_JSON_PATH = settings.DATA_DIR / "background_tasks.json"
TASK_LOGS_DIR = settings.DATA_DIR / "task_logs"
_TASK_JSON_LOCK = threading.Lock()
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text or "")


def _normalize_log_items(raw_items: Any) -> List[str]:
    """將結構化 items 清單正規化為可讀字串陣列，供前端穩定渲染"""
    if raw_items is None:
        return []
    if isinstance(raw_items, (list, tuple)):
        seq = raw_items
    else:
        seq = [raw_items]
    normalized: List[str] = []
    for item in seq:
        if item is None:
            continue
        if isinstance(item, str):
            s = item.strip()
            if s:
                normalized.append(s)
        elif isinstance(item, dict):
            title = str(item.get("title") or item.get("name") or item.get("label") or "").strip()
            option = str(item.get("option") or item.get("spec") or "").strip()
            price = item.get("sale_price") if item.get("sale_price") is not None else item.get("price")
            if title:
                parts = [title]
                if option:
                    parts.append(f"({option})")
                if price is not None:
                    try:
                        parts.append(f"-> ${int(price):,}")
                    except (TypeError, ValueError):
                        parts.append(f"-> {price}")
                extra_kv = [
                    f"{k}: {v}"
                    for k, v in item.items()
                    if k not in ("title", "name", "label", "option", "spec", "sale_price", "price") and v not in (None, "")
                ]
                if extra_kv:
                    parts.append(" · ".join(extra_kv))
                normalized.append(" ".join(parts))
            else:
                normalized.append(json.dumps(item, ensure_ascii=False))
        else:
            s = str(item).strip()
            if s:
                normalized.append(s)
    return normalized


def _normalize_log_details(raw_details: Any) -> Optional[str]:
    """正規化 details 欄位為可讀文字或格式化 JSON 字串"""
    if raw_details is None or raw_details == "" or raw_details == [] or raw_details == {}:
        return None
    if isinstance(raw_details, str):
        s = raw_details.strip()
        return s or None
    try:
        return json.dumps(raw_details, ensure_ascii=False, indent=2)
    except Exception:
        return str(raw_details)


def _parse_log_line(raw_line: str) -> Dict[str, Any]:
    """解析單行 JSONL 或舊版純文字日誌為統一結構字典（含 items/details 與 raw 欄位向下相容）"""
    clean = _strip_ansi(raw_line).rstrip("\r\n")
    stripped = clean.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            obj = json.loads(stripped)
            if isinstance(obj, dict) and ("msg" in obj or "level" in obj):
                ts = str(obj.get("ts") or "")
                level = str(obj.get("level") or "INFO").upper()
                stage = str(obj.get("stage") or "")
                msg = str(obj.get("msg") or "")
                progress = obj.get("progress")
                if progress is not None:
                    try:
                        progress = round(max(0.0, min(100.0, float(progress))), 1)
                    except (TypeError, ValueError):
                        progress = None
                items = _normalize_log_items(obj.get("items"))
                details = _normalize_log_details(obj.get("details"))
                parsed: Dict[str, Any] = {
                    "ts": ts,
                    "level": level,
                    "stage": stage,
                    "msg": msg,
                    "progress": progress,
                    "heartbeat": bool(obj.get("heartbeat") or level == "HEARTBEAT"),
                    "is_json": True,
                    "raw": clean,
                }
                if items:
                    parsed["items"] = items
                if details is not None:
                    parsed["details"] = details
                return parsed
        except Exception:
            pass

    low = stripped.lower()
    inferred_level = "INFO"
    if any(k in low for k in ("traceback", "error", "failed", "exception", "fatal", "critical")) or "❌" in stripped or "🚨" in stripped:
        inferred_level = "ERROR"
    elif "warn" in low or "⚠️" in stripped:
        inferred_level = "WARN"
    elif "💓" in stripped or "heartbeat" in low:
        inferred_level = "HEARTBEAT"

    return {
        "ts": "",
        "level": inferred_level,
        "stage": "",
        "msg": clean,
        "progress": None,
        "heartbeat": inferred_level == "HEARTBEAT",
        "is_json": False,
        "raw": clean,
    }


def _extract_clean_log_tail(log_path: Path, max_lines: int = 20, max_chars: int = 1200) -> str:
    """讀取任務日誌尾端，清除 ANSI 控制碼與空白雜訊（支援 JSONL 與純文字）"""
    if not log_path.exists():
        return ""
    try:
        raw = log_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""
    cleaned_lines = []
    for line in _strip_ansi(raw).splitlines():
        s = line.rstrip()
        if not s.strip():
            continue
        parsed = _parse_log_line(s)
        if parsed["is_json"] and parsed["msg"]:
            prefix = f"[{parsed['level']}] " if parsed["level"] not in ("INFO", "HEARTBEAT") else ""
            cleaned_lines.append(f"{prefix}{parsed['msg']}")
        else:
            cleaned_lines.append(s)
    tail = "\n".join(cleaned_lines[-max_lines:])
    if len(tail) > max_chars:
        tail = "...\n" + tail[-max_chars:]
    return tail
def _format_duration(seconds: float) -> str:
    secs = max(0, int(round(seconds)))
    mins, rem = divmod(secs, 60)
    hrs, mins = divmod(mins, 60)
    if hrs > 0:
        return f"{hrs}h {mins}m {rem}s"
    if mins > 0:
        return f"{mins}m {rem}s"
    return f"{rem}s"


def _send_telegram_notification(message_html: str) -> bool:
    """帶外發送 Telegram HTML 通知"""
    token = getattr(settings, "TELEGRAM_BOT_TOKEN", "") or os.getenv("TELEGRAM_BOT_TOKEN", "")
    chat_id = getattr(settings, "TELEGRAM_CHAT_ID", "") or os.getenv("TELEGRAM_CHAT_ID", "")
    if not token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = json.dumps({
        "chat_id": str(chat_id),
        "text": message_html[:4000],
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            return resp.status == 200
    except Exception as e:
        print(f"[TaskManager] ⚠️ Telegram 推播失敗: {e}", file=sys.stderr)
        return False


def _send_ios_notification(title: str, message: str) -> bool:
    """透過統一未讀重要通知通道（靜音置頂 + 唯一 tag + 已讀自動回收）發送背景回報"""
    try:
        port = getattr(settings, "PORT", 8899)
        api_key = getattr(settings, "ASSISTANT_API_KEY", "") or os.getenv("ASSISTANT_API_KEY", "")
        url = f"http://127.0.0.1:{port}/api/internal/unread-notify"
        req_data = json.dumps({"title": title, "message": message}).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["X-Agent-Key"] = api_key
        req = urllib.request.Request(url, data=req_data, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            if resp.status == 200:
                return True
    except Exception:
        pass

    try:
        from scripts.ios_notify import IOSNotifier
        return IOSNotifier().send_critical(
            title=title,
            message=message,
            url="macminiassistant://open",
            tag="assistant_unread_reply",
            volume=0.0,
        )
    except Exception as e:
        print(f"[TaskManager] ℹ️ iOS 推播略過: {e}", file=sys.stderr)
        return False


def send_task_alert(title: str, message: str, channels: str = "ios,telegram") -> Dict[str, bool]:
    """供背景腳本在執行中（如等待 OTP 驗證、登入失敗）發送零耦合跨通道即時提醒。"""
    targets = {c.strip().lower() for c in (channels or "").split(",") if c.strip()}
    results: Dict[str, bool] = {}
    if "ios" in targets:
        results["ios"] = _send_ios_notification(title=title, message=message)
    if "telegram" in targets:
        results["telegram"] = _send_telegram_notification(
            f"<b>{html.escape(title)}</b>\n\n{html.escape(message)}"
        )
    return results


def _dispatch_notifications(
    notify_channels: str,
    name: str,
    task_id: str,
    returncode: Optional[int],
    timed_out: bool,
    elapsed_sec: float,
    tail_text: str,
) -> None:
    """依設定之通道列表主動推播任務結果（統一導向 iOS 唯一靜音重要通知，不再走 Telegram）"""
    channels = {c.strip().lower() for c in (notify_channels or "").split(",") if c.strip() and c.strip().lower() != "none"}
    if not channels:
        return

    dur_str = _format_duration(elapsed_sec)
    if timed_out:
        icon, status_label = "⏱️", "逾時終止 (TTL Expired)"
    elif returncode == 0:
        icon, status_label = "✅", "執行完成"
    else:
        icon, status_label = "❌", f"執行失敗 (Exit {returncode})"

    if "telegram" in channels:
        msg = (
            f"{icon} <b>背景任務{status_label}</b>\n"
            f"• 任務：<code>{html.escape(name)}</code>\n"
            f"• ID：<code>{html.escape(task_id)}</code>（耗時 {dur_str}）"
        )
        if tail_text:
            msg += f"\n\n<pre>{html.escape(tail_text[-1000:])}</pre>"
        _send_telegram_notification(msg)

    if "ios" in channels:
        short_tail = (tail_text.splitlines()[-1] if tail_text else status_label)[:140]
        _send_ios_notification(title=f"{icon} {name}", message=f"{status_label}（{dur_str}）\n{short_tail}")


_TASK_LOG_ERROR_RE = re.compile(
    r"(Traceback \(most recent call last\)|\bBUILD FAILED\b|\bAssertionError\b|\bCRITICAL\b|\bFATAL\b)",
    re.IGNORECASE,
)


def _audit_task_outcome(
    returncode: Optional[int],
    timed_out: bool,
    tail_text: str,
) -> Dict[str, Any]:
    """客觀檢核背景任務執行結果（逾時、退出碼、日誌尾端致命錯誤訊號）。"""
    if timed_out:
        return {
            "task_status": "error",
            "exit_code": -1,
            "status_str": "逾時終止",
            "audit_note": "任務超過 TTL 上限被強制終止",
        }
    if returncode not in (0, None):
        return {
            "task_status": "error",
            "exit_code": returncode,
            "status_str": f"失敗 (exit={returncode})",
            "audit_note": f"程序以非零退出碼 {returncode} 結束",
        }
    cleaned = (tail_text or "").strip()
    if cleaned and not re.search(r"(0\s+failed|0\s+error|全部通過|BUILD SUCCEEDED)", cleaned, re.IGNORECASE):
        m = _TASK_LOG_ERROR_RE.search(cleaned)
        if m:
            return {
                "task_status": "error",
                "exit_code": 1,
                "status_str": f"異常訊號 ({m.group(0)})",
                "audit_note": f"退出碼為 0 但日誌尾端偵測到未排除錯誤：{m.group(0)}",
            }
    return {
        "task_status": "ok",
        "exit_code": 0 if returncode == 0 else returncode,
        "status_str": "成功完成",
        "audit_note": "客觀檢核通過",
    }


def _sync_task_result_to_memory(
    task_id: str,
    name: str,
    returncode: Optional[int],
    timed_out: bool,
    elapsed_sec: float,
    tail_text: str,
    cmd_summary: str = "",
) -> None:
    """經客觀檢核閘門後，優先喚醒主大腦（/api/internal/brain-event）判讀統整；主大腦離線時降級本地留底。"""
    dur_str = _format_duration(elapsed_sec)
    audit = _audit_task_outcome(returncode=returncode, timed_out=timed_out, tail_text=tail_text)
    task_status = audit["task_status"]
    exit_code = audit["exit_code"]
    status_str = audit["status_str"]
    task_meta = {
        "task_name": name,
        "task_status": task_status,
        "exit_code": exit_code,
    }
    snippet = tail_text[-1200:].strip() if tail_text else "無輸出"
    fallback_summary = f"背景任務「{name}」（{task_id}）{status_str}，耗時 {dur_str}。"
    if tail_text:
        last_line = tail_text.splitlines()[-1][:220]
        fallback_summary += f" 最後輸出：{last_line}"

    port = getattr(settings, "PORT", 8899)
    api_key = getattr(settings, "ASSISTANT_API_KEY", "") or os.getenv("ASSISTANT_API_KEY", "")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["X-Agent-Key"] = api_key

    worker_output = (
        f"任務 ID：{task_id}\n"
        f"執行狀態：{status_str}（耗時 {dur_str}）\n"
        f"客觀檢核：{audit['audit_note']}\n"
        f"日誌尾端輸出：\n{snippet}"
    )

    synced_via_brain = False
    try:
        event_url = f"http://127.0.0.1:{port}/api/internal/brain-event"
        event_payload = {
            "event_type": "task_summary",
            "source": f"task:{task_id}",
            "title": name,
            "task_prompt": cmd_summary,
            "worker_output": worker_output,
            "task_status": task_status,
            "exit_code": exit_code,
            "log_to_chat_history": True,
            "notify_app": task_status == "error",
            "timeout_sec": 600.0,
        }
        req = urllib.request.Request(
            event_url,
            data=json.dumps(event_payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=610.0) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        if isinstance(body, dict) and body.get("handled_by_brain"):
            synced_via_brain = True
    except Exception as e:
        print(f"[TaskManager] ℹ️ 主大腦事件統整略過，改為本地留底: {e}", file=sys.stderr)

    if not synced_via_brain:
        try:
            from memory_manager import memory_manager
            memory_manager.log_interaction(
                "",
                fallback_summary,
                actions=[f"task_report ({task_id})", f"status={status_str}"],
                metadata=task_meta,
            )
        except Exception as e:
            print(f"[TaskManager] ⚠️ 寫入 history.jsonl 失敗: {e}", file=sys.stderr)
def _run_lifecycle_hook(
    hook_cmd: Optional[str],
    cwd: str,
    task_id: str,
    name: str,
    returncode: Optional[int],
    log_path: Path,
) -> None:
    """執行成功/失敗後續鉤子指令"""
    if not hook_cmd:
        return
    env = os.environ.copy()
    env.update({
        "TASK_ID": task_id,
        "TASK_NAME": name,
        "TASK_EXIT_CODE": "" if returncode is None else str(returncode),
        "TASK_LOG_FILE": str(log_path),
    })
    try:
        with open(log_path, "a", encoding="utf-8") as log_fp:
            log_fp.write(format_jsonl_entry(f"觸發生命週期鉤子: {hook_cmd}", level="INFO", stage="hook") + "\n")
            log_fp.flush()
            subprocess.run(hook_cmd, shell=True, cwd=cwd, env=env, stdout=log_fp, stderr=subprocess.STDOUT, timeout=300)
    except Exception as e:
        print(f"[TaskManager] ⚠️ 生命週期鉤子執行失敗: {e}", file=sys.stderr)


def _run_wrapped_task(
    task_id: str,
    name: str,
    log_file: str,
    ttl_minutes: int,
    notify: str = "",
    sync_memory: bool = False,
    cwd: Optional[str] = None,
    cmd: Optional[str] = None,
    script: Optional[str] = None,
    script_args_json: Optional[str] = None,
    on_success_cmd: Optional[str] = None,
    on_fail_cmd: Optional[str] = None,
) -> int:
    """通用背景任務監督包裹器：執行 -> 寫入單行 JSONL 日誌 -> 通知 -> 記憶同步 -> Hook"""
    log_path = Path(log_file)
    if not log_path.is_absolute():
        log_path = settings.BASE_DIR / log_path
    log_path.parent.mkdir(parents=True, exist_ok=True)
    work_dir = cwd or str(settings.BASE_DIR)

    child_env = os.environ.copy()
    child_env["ASSISTANT_TASK_ID"] = task_id
    child_env["ASSISTANT_TASK_LOG"] = str(log_path)

    start_ts = time.time()
    returncode: Optional[int] = None
    timed_out = False

    with open(log_path, "a", encoding="utf-8") as log_fp:
        log_fp.write(format_jsonl_entry(f"包裹執行器啟動: {name}", level="INFO", stage="wrapper_start", progress=0.0) + "\n")
        log_fp.flush()
        if cmd:
            proc = subprocess.Popen(
                cmd,
                shell=True,
                cwd=work_dir,
                env=child_env,
                stdout=log_fp,
                stderr=subprocess.STDOUT,
            )
        elif script:
            s_args = json.loads(script_args_json) if script_args_json else []
            proc = subprocess.Popen(
                [sys.executable, "-u", script, *s_args],
                cwd=work_dir,
                env=child_env,
                stdout=log_fp,
                stderr=subprocess.STDOUT,
            )
        else:
            log_fp.write(format_jsonl_entry("未提供 cmd 或 script。", level="ERROR", stage="wrapper_error") + "\n")
            return 2

        try:
            timeout_sec = max(1, ttl_minutes) * 60 if ttl_minutes and ttl_minutes > 0 else None
            returncode = proc.wait(timeout=timeout_sec)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            returncode = proc.returncode if proc.returncode is not None else 124
            log_fp.write(
                format_jsonl_entry(
                    f"任務超過 TTL ({ttl_minutes} 分鐘)，已強制終止",
                    level="WARN",
                    stage="ttl_expired",
                ) + "\n"
            )

        elapsed = time.time() - start_ts
        end_level = "INFO" if (not timed_out and returncode == 0) else "ERROR"
        log_fp.write(
            format_jsonl_entry(
                f"任務結束 (Exit={returncode}, 耗時={_format_duration(elapsed)})",
                level=end_level,
                stage="wrapper_end",
                progress=100.0 if (not timed_out and returncode == 0) else None,
            ) + "\n"
        )
        log_fp.flush()

    elapsed = time.time() - start_ts
    tail_text = _extract_clean_log_tail(log_path)

    _dispatch_notifications(
        notify_channels=notify,
        name=name,
        task_id=task_id,
        returncode=returncode,
        timed_out=timed_out,
        elapsed_sec=elapsed,
        tail_text=tail_text,
    )

    if sync_memory:
        cmd_desc = cmd or (f"{script} {script_args_json}" if script else "")
        _sync_task_result_to_memory(
            task_id=task_id,
            name=name,
            returncode=returncode,
            timed_out=timed_out,
            elapsed_sec=elapsed,
            tail_text=tail_text,
            cmd_summary=cmd_desc,
        )
    if not timed_out and returncode == 0:
        _run_lifecycle_hook(on_success_cmd, work_dir, task_id, name, returncode, log_path)
    else:
        _run_lifecycle_hook(on_fail_cmd, work_dir, task_id, name, returncode, log_path)

    return returncode if returncode is not None else 1
def is_pid_alive(pid: int) -> bool:
    """檢查指定 PID 是否仍在運行中 (跨平台支援 macOS / Linux / Windows)"""
    if pid <= 0:
        return False

    if sys.platform == "win32":
        try:
            import ctypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            SYNCHRONIZE = 0x00100000
            handle = ctypes.windll.kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, pid
            )
            if not handle:
                return False
            exit_code = ctypes.c_ulong()
            ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
            ctypes.windll.kernel32.CloseHandle(handle)
            STILL_ACTIVE = 259
            return exit_code.value == STILL_ACTIVE
        except Exception:
            return False

    try:
        # 若為當前進程之子進程，嘗試非阻塞檢查並回收 zombie
        try:
            wpid, _ = os.waitpid(pid, os.WNOHANG)
            if wpid == pid:
                return False
        except (ChildProcessError, OSError):
            pass

        os.kill(pid, 0)
        return True
    except OSError:
        return False

class TaskStoreError(Exception):
    """任務登記檔讀取或解析異常（避免以空清單覆寫原檔）"""


class TaskManager:
    def __init__(
        self,
        tasks_json_path: Optional[Union[Path, str]] = None,
        task_logs_dir: Optional[Union[Path, str]] = None,
    ):
        self._tasks_json_path: Optional[Path] = Path(tasks_json_path) if tasks_json_path is not None else None
        self._task_logs_dir: Optional[Path] = Path(task_logs_dir) if task_logs_dir is not None else None

    @property
    def tasks_json_path(self) -> Path:
        custom = getattr(self, "_tasks_json_path", None)
        return custom if custom is not None else TASKS_JSON_PATH

    @tasks_json_path.setter
    def tasks_json_path(self, value: Optional[Union[Path, str]]) -> None:
        self._tasks_json_path = Path(value) if value is not None else None

    @property
    def task_logs_dir(self) -> Path:
        custom = getattr(self, "_task_logs_dir", None)
        return custom if custom is not None else TASK_LOGS_DIR

    @task_logs_dir.setter
    def task_logs_dir(self, value: Optional[Union[Path, str]]) -> None:
        self._task_logs_dir = Path(value) if value is not None else None
    def _load_tasks(self) -> List[Dict[str, Any]]:
        with _TASK_JSON_LOCK:
            if not self.tasks_json_path.exists():
                return []
            try:
                with open(self.tasks_json_path, "r", encoding="utf-8") as f:
                    if _fcntl is not None:
                        _fcntl.flock(f.fileno(), _fcntl.LOCK_SH)
                    try:
                        raw = f.read()
                    finally:
                        if _fcntl is not None:
                            _fcntl.flock(f.fileno(), _fcntl.LOCK_UN)
                if not raw.strip():
                    return []
                data = json.loads(raw)
                if not isinstance(data, list):
                    raise TaskStoreError(f"tasks.json 格式非 list: {type(data).__name__}")
                return data
            except TaskStoreError:
                raise
            except Exception as e:
                print(f"[TaskManager] 讀取 tasks.json 失敗: {e}", file=sys.stderr)
                raise TaskStoreError(str(e)) from e

    def _save_tasks(self, tasks: List[Dict[str, Any]]) -> None:
        with _TASK_JSON_LOCK:
            tmp_path: Optional[Path] = None
            lock_fp = None
            try:
                self.tasks_json_path.parent.mkdir(parents=True, exist_ok=True)
                if _fcntl is not None:
                    lock_path = self.tasks_json_path.with_suffix(".lock")
                    lock_fp = open(lock_path, "a+", encoding="utf-8")
                    _fcntl.flock(lock_fp.fileno(), _fcntl.LOCK_EX)
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    dir=str(self.tasks_json_path.parent),
                    prefix=".tasks_",
                    suffix=".tmp",
                    delete=False,
                ) as tmp:
                    tmp_path = Path(tmp.name)
                    json.dump(tasks, tmp, ensure_ascii=False, indent=2)
                    tmp.flush()
                    os.fsync(tmp.fileno())
                os.replace(tmp_path, self.tasks_json_path)
                tmp_path = None
            except Exception as e:
                print(f"[TaskManager] 儲存 tasks.json 失敗: {e}", file=sys.stderr)
            finally:
                if tmp_path is not None and tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except Exception:
                        pass
                if lock_fp is not None:
                    try:
                        if _fcntl is not None:
                            _fcntl.flock(lock_fp.fileno(), _fcntl.LOCK_UN)
                        lock_fp.close()
                    except Exception:
                        pass

    def _generate_task_id(self) -> str:
        base = f"task_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        candidate = base
        idx = 1
        while (self.task_logs_dir / f"{candidate}.log").exists():
            candidate = f"{base}_{idx}"
            idx += 1
        return candidate

    def _spawn_detached(
        self,
        task_id: str,
        name: str,
        target_label: str,
        cmd: List[str],
        log_file_path: Path,
        ttl_minutes: int,
        cwd: Optional[str] = None,
        extra_fields: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        log_file_path.parent.mkdir(parents=True, exist_ok=True)
        log_fp = open(log_file_path, "a", encoding="utf-8")
        log_fp.write(
            format_jsonl_entry(
                f"任務啟動: {name} (ID: {task_id}, 目標: {target_label}, TTL: {ttl_minutes}m)",
                level="INFO",
                stage="spawn",
                progress=0.0,
            ) + "\n"
        )
        log_fp.flush()

        child_env = os.environ.copy()
        child_env["ASSISTANT_TASK_ID"] = task_id
        child_env["ASSISTANT_TASK_LOG"] = str(log_file_path)

        popen_kwargs: Dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": log_fp,
            "stderr": subprocess.STDOUT,
            "cwd": cwd or str(settings.BASE_DIR),
            "env": child_env,
        }
        if sys.platform == "win32":
            creationflags = 0
            if hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
                creationflags |= subprocess.CREATE_NEW_PROCESS_GROUP
            if hasattr(subprocess, "DETACHED_PROCESS"):
                creationflags |= subprocess.DETACHED_PROCESS
            popen_kwargs["creationflags"] = creationflags
        else:
            popen_kwargs["start_new_session"] = True

        proc = subprocess.Popen(cmd, **popen_kwargs)
        log_fp.close()

        rel_log = str(log_file_path.relative_to(settings.BASE_DIR) if log_file_path.is_relative_to(settings.BASE_DIR) else log_file_path)
        inferred_cat = infer_task_category(name=name, script=target_label, ttl_minutes=ttl_minutes).value
        record = {
            "task_id": task_id,
            "pid": proc.pid,
            "name": name,
            "script": target_label,
            "log_file": rel_log,
            "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "ttl_minutes": ttl_minutes,
            "status": "RUNNING",
            "category": inferred_cat,
        }
        if extra_fields:
            record.update(extra_fields)

        try:
            tasks = self._load_tasks()
        except TaskStoreError:
            if self.tasks_json_path.exists():
                backup = self.tasks_json_path.with_suffix(f".corrupt.{int(time.time())}.json")
                try:
                    self.tasks_json_path.replace(backup)
                except Exception:
                    pass
            tasks = []
        tasks.append(record)
        self._save_tasks(tasks)

        return {
            "success": True,
            "task_id": task_id,
            "pid": proc.pid,
            "name": name,
            "log_file": rel_log,
            "ttl_minutes": ttl_minutes,
        }

    def adopt_task(
        self,
        task_id: str,
        pid: int,
        name: str,
        script: str,
        log_file: str,
        started_at: str,
        ttl_minutes: int,
        auto_restart: bool = False,
        restart_spec: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """將已存活於 OS 中的脫鉤背景進程補登回任務名冊（不重啟進程）"""
        if not is_pid_alive(pid):
            return {"success": False, "error": f"PID {pid} 未存活，無法補登"}
        try:
            tasks = self._load_tasks()
        except TaskStoreError as e:
            return {"success": False, "error": str(e)}

        for t in tasks:
            if t.get("task_id") == task_id or t.get("pid") == pid:
                return {"success": True, "already_registered": True, "task_id": t.get("task_id")}

        record: Dict[str, Any] = {
            "task_id": task_id,
            "pid": pid,
            "name": name,
            "script": script,
            "log_file": log_file,
            "started_at": started_at,
            "ttl_minutes": ttl_minutes,
            "status": "RUNNING",
            "category": infer_task_category(name=name, script=script, ttl_minutes=ttl_minutes).value,
        }
        if auto_restart:
            record["auto_restart"] = True
        if restart_spec:
            record["restart_spec"] = restart_spec
        tasks.append(record)
        self._save_tasks(tasks)
        return {"success": True, "task_id": task_id, "pid": pid}
    def spawn(
        self,
        name: str,
        script: str,
        args: Optional[List[str]] = None,
        ttl_minutes: int = 120,
        notify: Optional[str] = None,
        sync_memory: bool = False,
        on_success_cmd: Optional[str] = None,
        on_fail_cmd: Optional[str] = None,
        auto_restart: bool = False,
        heartbeat_timeout_minutes: int = 0,
    ) -> Dict[str, Any]:
        """
        以完全脫鉤 (Detached) 方式啟動背景長任務腳本；
        若指定 notify / sync_memory / hook，將自動透過通用監督包裹器執行。
        """
        script_path = Path(script)
        if not script_path.is_absolute():
            script_path = settings.BASE_DIR / script_path

        if not script_path.exists():
            return {
                "success": False,
                "error": f"腳本檔案不存在: {script_path}"
            }

        task_id = self._generate_task_id()
        log_file_path = self.task_logs_dir / f"{task_id}.log"
        target_label = str(script_path.relative_to(settings.BASE_DIR) if script_path.is_relative_to(settings.BASE_DIR) else script_path)

        use_wrapper = bool(notify or sync_memory or on_success_cmd or on_fail_cmd)
        if not use_wrapper:
            cmd = [sys.executable, "-u", str(script_path)]
            if args:
                cmd.extend(args)
        else:
            cmd = [
                sys.executable, "-u", str(Path(__file__).resolve()), "_wrap",
                "--task-id", task_id,
                "--name", name,
                "--log-file", str(log_file_path),
                "--ttl", str(ttl_minutes),
                "--script", str(script_path),
                "--script-args-json", json.dumps(args or []),
            ]
            if notify:
                cmd.extend(["--notify", notify])
            if sync_memory:
                cmd.append("--sync-memory")
            if on_success_cmd:
                cmd.extend(["--on-success-cmd", on_success_cmd])
            if on_fail_cmd:
                cmd.extend(["--on-fail-cmd", on_fail_cmd])

        extra_fields: Dict[str, Any] = {}
        if heartbeat_timeout_minutes and heartbeat_timeout_minutes > 0:
            extra_fields["heartbeat_timeout_minutes"] = int(heartbeat_timeout_minutes)
        if auto_restart:
            extra_fields["auto_restart"] = True
            extra_fields["restart_spec"] = {
                "kind": "spawn",
                "name": name,
                "script": str(script_path),
                "args": list(args or []),
                "ttl_minutes": ttl_minutes,
                "notify": notify,
                "sync_memory": sync_memory,
                "on_success_cmd": on_success_cmd,
                "on_fail_cmd": on_fail_cmd,
                "heartbeat_timeout_minutes": heartbeat_timeout_minutes,
            }

        return self._spawn_detached(
            task_id, name, target_label, cmd, log_file_path, ttl_minutes, extra_fields=extra_fields or None
        )

    def spawn_cmd(
        self,
        name: str,
        cmd: str,
        cwd: Optional[str] = None,
        ttl_minutes: int = 120,
        notify: Optional[str] = "ios",
        sync_memory: bool = True,
        on_success_cmd: Optional[str] = None,
        on_fail_cmd: Optional[str] = None,
    ) -> Dict[str, Any]:
        """以完全脫鉤方式啟動任意 Shell / CLI 命令，並於結束時主動通知與同步記憶"""
        if not cmd or not cmd.strip():
            return {"success": False, "error": "cmd 不可為空"}

        task_id = self._generate_task_id()
        log_file_path = self.task_logs_dir / f"{task_id}.log"
        work_dir = cwd or str(settings.BASE_DIR)

        wrap_cmd = [
            sys.executable, "-u", str(Path(__file__).resolve()), "_wrap",
            "--task-id", task_id,
            "--name", name,
            "--log-file", str(log_file_path),
            "--ttl", str(ttl_minutes),
            "--cwd", work_dir,
            "--cmd", cmd,
        ]
        if notify and notify.lower() != "none":
            wrap_cmd.extend(["--notify", notify])
        if sync_memory:
            wrap_cmd.append("--sync-memory")
        if on_success_cmd:
            wrap_cmd.extend(["--on-success-cmd", on_success_cmd])
        if on_fail_cmd:
            wrap_cmd.extend(["--on-fail-cmd", on_fail_cmd])

        return self._spawn_detached(task_id, name, cmd[:180], wrap_cmd, log_file_path, ttl_minutes, cwd=work_dir)

    def list_tasks(self, include_finished: bool = False) -> List[Dict[str, Any]]:
        """
        查詢當前任務清單，並自動執行生命週期檢查與自動修剪 (Pruning)
        """
        try:
            tasks = self._load_tasks()
        except TaskStoreError:
            # 讀取失敗時絕不覆寫原檔，回傳空清單供呼叫端安全降級
            return []
        now = datetime.now()
        updated_tasks = []

        for t in tasks:
            pid = t.get("pid", 0)
            status = t.get("status", "UNKNOWN")

            if status == "RUNNING":
                alive = is_pid_alive(pid)
                if not alive:
                    t["status"] = "COMPLETED"
                    t["finished_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
                else:
                    # 檢查 TTL 是否超時（ttl_minutes <= 0 代表永久常駐不限時）
                    try:
                        ttl_val = int(t.get("ttl_minutes", 120) or 0)
                        if ttl_val > 0:
                            started = datetime.strptime(t["started_at"], "%Y-%m-%d %H:%M:%S")
                            if now - started > timedelta(minutes=ttl_val):
                                # 超時強制終止並通知
                                print(f"[TaskManager] ⚠️ 任務 {t['task_id']} (PID: {pid}) 超過 TTL ({ttl_val}m)，強制終止！")
                                self._terminate_process(pid)
                                t["status"] = "TTL_EXPIRED"
                                t["finished_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
                                _send_ios_notification(
                                    title=f"⏱️ {t.get('name', t['task_id'])}",
                                    message=f"背景任務到期已終止（{t['task_id']}），已達 TTL 上限 {ttl_val} 分鐘。",
                                )
                    except Exception as e:
                        print(f"[TaskManager] TTL 檢查異常: {e}", file=sys.stderr)

            updated_tasks.append(t)

        # 將異常 / 失敗 / 超時 / 重啟任務歸檔至 failed_tasks.json（保留最近 50 筆供 App 追蹤）
        abnormal_statuses = {"FAILED", "TTL_EXPIRED", "HEARTBEAT_TIMEOUT", "RESTARTED"}
        failed_candidates = [
            t for t in updated_tasks
            if not t.get("dismissed_failed")
            and (
                t.get("status") in abnormal_statuses
                or (t.get("exit_code") is not None and t.get("exit_code") != 0)
            )
        ]
        if failed_candidates:
            self._record_failed_tasks(failed_candidates)

        # 自動修剪 (Pruning)：
        # 1. 所有 RUNNING 任務必定保留
        # 2. 已結束的任務只保留最近 5 筆，過期刪除，防止 json 膨脹
        running_tasks = [t for t in updated_tasks if t.get("status") == "RUNNING"]
        finished_tasks = [t for t in updated_tasks if t.get("status") != "RUNNING"]
        finished_tasks.sort(key=lambda x: x.get("started_at", ""), reverse=True)
        pruned_finished = finished_tasks[:5]

        cleaned_tasks = running_tasks + pruned_finished
        self._save_tasks(cleaned_tasks)

        # 保留最近 30 天日誌，並對超過 5MB 的單一常駐日誌進行尾部截斷
        self._clean_old_logs(days=30, max_file_bytes=5 * 1024 * 1024)

        if include_finished:
            return cleaned_tasks
        return running_tasks

    def kill_task(self, target: str) -> Dict[str, Any]:
        """
        依 task_id, pid 或名稱終止指定任務
        """
        tasks = self.list_tasks(include_finished=True)
        matched = None
        target_str = str(target).strip()

        for t in tasks:
            if t.get("task_id") == target_str or str(t.get("pid")) == target_str:
                matched = t
                break
            if target_str.lower() in t.get("name", "").lower():
                matched = t
                break

        if not matched:
            return {"success": False, "error": f"找不到符合的任務：{target}"}

        pid = matched.get("pid", 0)
        task_id = matched.get("task_id")

        if matched.get("status") != "RUNNING" or not is_pid_alive(pid):
            matched["status"] = "COMPLETED"
            self._save_tasks(tasks)
            return {"success": True, "message": f"任務 {matched['name']} (PID: {pid}) 其實已經結束。"}

        success = self._terminate_process(pid)
        matched["status"] = "KILLED"
        matched["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self._save_tasks(tasks)

        # 記錄至日誌檔
        try:
            raw_log_file = matched.get("log_file", "")
            log_path = Path(raw_log_file) if Path(raw_log_file).is_absolute() else settings.BASE_DIR / raw_log_file
            if log_path.exists():
                with open(log_path, "a", encoding="utf-8") as f:
                    f.write(format_jsonl_entry(f"任務已被手動終止 (時間: {matched['finished_at']})", level="WARN", stage="killed") + "\n")
        except Exception:
            pass

        return {
            "success": success,
            "task_id": task_id,
            "pid": pid,
            "name": matched["name"],
            "message": f"已成功終止任務「{matched['name']}」（PID: {pid}）"
        }
    def kill_all(self) -> List[Dict[str, Any]]:
        """終止所有正在運行的背景任務"""
        running = self.list_tasks(include_finished=False)
        results = []
        for t in running:
            res = self.kill_task(t["task_id"])
            results.append(res)
        return results

    def get_log(self, target: str, lines: int = 25) -> Dict[str, Any]:
        """讀取指定任務的最新 Log"""
        tasks = self.list_tasks(include_finished=True)
        matched = None
        target_str = str(target).strip()

        for t in tasks:
            if t.get("task_id") == target_str or str(t.get("pid")) == target_str:
                matched = t
                break
            if target_str.lower() in t.get("name", "").lower():
                matched = t
                break

        if not matched:
            return {"success": False, "error": f"找不到任務：{target}"}

        raw_log_file = matched.get("log_file", "")
        log_path = Path(raw_log_file) if Path(raw_log_file).is_absolute() else settings.BASE_DIR / raw_log_file
        if not log_path.exists():
            return {"success": False, "error": f"日誌檔案不存在: {log_path}"}

        try:
            with open(log_path, "r", encoding="utf-8", errors="replace") as f:
                all_lines = f.readlines()
                tail_lines = all_lines[-lines:] if len(all_lines) > lines else all_lines
                return {
                    "success": True,
                    "task_id": matched["task_id"],
                    "name": matched["name"],
                    "status": matched["status"],
                    "log_content": "".join(tail_lines).strip()
                }
        except Exception as e:
            return {"success": False, "error": f"讀取日誌失敗: {e}"}

    def _terminate_process(self, pid: int) -> bool:
        """優雅關閉進程，若未退出則強制關閉 (跨平台支援 macOS / Linux / Windows)"""
        if sys.platform == "win32":
            try:
                # Windows: 先嘗試溫和 taskkill，若未結束則加上 /F (強制) 與 /T (遞迴子進程樹)
                subprocess.run(["taskkill", "/PID", str(pid)], capture_output=True, check=False)
                for _ in range(10):
                    time.sleep(0.1)
                    if not is_pid_alive(pid):
                        return True
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, check=False)
                time.sleep(0.1)
                return not is_pid_alive(pid)
            except Exception as e:
                print(f"[TaskManager] Windows 終止進程 {pid} 失敗: {e}", file=sys.stderr)
                return False

        try:
            own_pgid = os.getpgid(os.getpid())
            try:
                target_pgid = os.getpgid(pid)
            except ProcessLookupError:
                return True

            use_pg = target_pgid > 0 and target_pgid != own_pgid
            if use_pg:
                os.killpg(target_pgid, signal.SIGTERM)
            else:
                os.kill(pid, signal.SIGTERM)

            for _ in range(10):
                time.sleep(0.1)
                if not is_pid_alive(pid):
                    return True

            if use_pg:
                os.killpg(target_pgid, signal.SIGKILL)
            else:
                os.kill(pid, signal.SIGKILL)
            return True
        except ProcessLookupError:
            return True
        except Exception as e:
            print(f"[TaskManager] 終止進程 {pid} 失敗: {e}", file=sys.stderr)
            return False

    def _failed_tasks_path(self) -> Path:
        return self.tasks_json_path.parent / "failed_tasks.json"

    def _record_failed_tasks(self, items: List[dict], max_keep: int = 50):
        """將異常結束/失敗/超時/重啟任務寫入 failed_tasks.json，供 App 追蹤"""
        path = self._failed_tasks_path()
        try:
            existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
            if not isinstance(existing, list):
                existing = []
        except Exception:
            existing = []
        by_id = {str(t.get("task_id", "")): t for t in existing if isinstance(t, dict) and t.get("task_id")}
        for item in items:
            if item.get("dismissed_failed"):
                continue
            tid = str(item.get("task_id", ""))
            if not tid:
                continue
            by_id[tid] = {
                "task_id": tid,
                "name": item.get("name", tid),
                "status": item.get("status", "FAILED"),
                "category": item.get("category") or infer_task_category(name=item.get("name", ""), script=item.get("script", "")).value,
                "started_at": item.get("started_at", ""),
                "finished_at": item.get("finished_at", ""),
                "log_file": item.get("log_file", f"data/task_logs/{tid}.log"),
                "exit_code": item.get("exit_code"),
            }
        try:
            merged = sorted(by_id.values(), key=lambda x: x.get("started_at", ""), reverse=True)[:max_keep]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:
            print(f"[TaskManager] 寫入 failed_tasks.json 異常: {e}", file=sys.stderr)
    def list_failed_tasks(self, limit: int = 30) -> List[dict]:
        """回傳最近失敗/異常任務清單（不含成功任務）"""
        path = self._failed_tasks_path()
        try:
            if not path.exists():
                return []
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, list):
                return []
            return data[:max(1, limit)]
        except Exception:
            return []

    def _mark_tasks_dismissed_failed(self, task_ids: Optional[set] = None) -> None:
        """將 background_tasks.json 中指定（或全部）任務標記 dismissed_failed=True，防止下次掃描重複歸檔。"""
        try:
            tasks = self._load_tasks()
        except TaskStoreError:
            return
        changed = False
        for t in tasks:
            if not isinstance(t, dict):
                continue
            tid = str(t.get("task_id", ""))
            if task_ids is None or tid in task_ids:
                if not t.get("dismissed_failed"):
                    t["dismissed_failed"] = True
                    changed = True
        if changed:
            self._save_tasks(tasks)

    def delete_failed_task(self, task_id: str) -> bool:
        """從 failed_tasks.json 移除指定失敗紀錄，並於 background_tasks.json 標記 dismissed_failed。"""
        safe_id = os.path.basename(task_id or "").strip()
        if not safe_id or safe_id != task_id or ".." in safe_id:
            return False
        path = self._failed_tasks_path()
        deleted = False
        try:
            if path.exists():
                existing = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(existing, list):
                    filtered = [
                        t for t in existing
                        if not (isinstance(t, dict) and str(t.get("task_id", "")) == safe_id)
                    ]
                    if len(filtered) != len(existing):
                        deleted = True
                        path.write_text(json.dumps(filtered, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:
            print(f"[TaskManager] 刪除 failed_tasks.json 紀錄異常: {e}", file=sys.stderr)
        self._mark_tasks_dismissed_failed({safe_id})
        return deleted

    def clear_failed_tasks(self) -> int:
        """清空所有 failed_tasks.json 失敗紀錄，並將現有任務標記 dismissed_failed 防止復活。"""
        path = self._failed_tasks_path()
        deleted_count = 0
        known_ids: set = set()
        try:
            if path.exists():
                existing = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(existing, list):
                    deleted_count = len(existing)
                    for t in existing:
                        if isinstance(t, dict) and t.get("task_id"):
                            known_ids.add(str(t["task_id"]))
                path.write_text("[]", encoding="utf-8")
        except Exception as e:
            print(f"[TaskManager] 清空 failed_tasks.json 異常: {e}", file=sys.stderr)
        self._mark_tasks_dismissed_failed(known_ids if known_ids else None)
        return deleted_count

    def get_task_log(self, task_id: str, tail_lines: int = 200) -> Dict[str, Any]:
        """安全讀取指定任務的日誌尾部與檔案中繼資訊（支援單行 JSONL 與舊純文字相容解析）"""
        safe_id = os.path.basename(task_id or "").strip()
        if not safe_id or safe_id != task_id or ".." in safe_id:
            return {"exists": False, "error": "invalid_task_id"}
        log_path = (self.task_logs_dir / f"{safe_id}.log").resolve()
        if log_path.parent != self.task_logs_dir.resolve() or not log_path.exists():
            return {"exists": False, "error": "not_found"}
        try:
            size_bytes = log_path.stat().st_size
            raw_text = log_path.read_text(encoding="utf-8", errors="replace")
            all_lines = raw_text.splitlines()
            total_lines = len(all_lines)
            limit = max(10, min(int(tail_lines or 200), 2000))
            sliced = all_lines[-limit:]
            entries = [_parse_log_line(line) for line in sliced if line.strip()]
            return {
                "exists": True,
                "task_id": safe_id,
                "file_size_bytes": size_bytes,
                "total_lines": total_lines,
                "tail_lines": len(sliced),
                "truncated": total_lines > len(sliced),
                "is_jsonl": any(e.get("is_json") for e in entries),
                "entries": entries,
                "content": "\n".join(sliced),
            }
        except Exception as e:
            return {"exists": False, "error": str(e)}

    @staticmethod
    def _parse_timestamp(ts_str: str) -> Optional[datetime]:
        raw = (ts_str or "").strip()
        if not raw:
            return None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                return datetime.strptime(raw[:19], fmt)
            except ValueError:
                continue
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00")).replace(tzinfo=None)
        except Exception:
            return None

    @staticmethod
    def _infer_started_from_task_id(task_id: str) -> str:
        m = re.match(r"^task_(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})(?:_\d+)?$", task_id or "")
        if not m:
            return ""
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)} {m.group(4)}:{m.group(5)}:{m.group(6)}"

    def _inspect_completed_log(
        self,
        log_path: Path,
        task_meta: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """從單一任務日誌萃取已完成任務中繼資料與執行摘要；若為失敗/中止/未正常完成則回傳 None。"""
        task_id = log_path.stem
        meta = task_meta or {}
        meta_status = str(meta.get("status") or "").strip().upper()
        if meta_status in {"RUNNING", "FAILED", "TTL_EXPIRED", "HEARTBEAT_TIMEOUT", "RESTARTED", "KILLED"}:
            return None
        if meta.get("exit_code") not in (None, 0):
            return None

        try:
            st = log_path.stat()
            file_size = st.st_size
            with open(log_path, "rb") as fp:
                if file_size <= 96 * 1024:
                    raw_text = fp.read().decode("utf-8", errors="replace")
                    lines = raw_text.splitlines()
                else:
                    head_bytes = fp.read(32 * 1024)
                    fp.seek(max(0, file_size - 64 * 1024))
                    tail_bytes = fp.read()
                    nl_idx = tail_bytes.find(b"\n")
                    if nl_idx != -1:
                        tail_bytes = tail_bytes[nl_idx + 1:]
                    head_lines = head_bytes.decode("utf-8", errors="replace").splitlines()
                    tail_lines = tail_bytes.decode("utf-8", errors="replace").splitlines()
                    lines = head_lines + tail_lines
        except Exception:
            return None

        name = str(meta.get("name") or "").strip()
        script = str(meta.get("script") or "").strip()
        ttl_minutes: Optional[int] = None
        if meta.get("ttl_minutes") is not None:
            try:
                ttl_minutes = int(meta["ttl_minutes"])
            except (TypeError, ValueError):
                ttl_minutes = None

        started_at = str(meta.get("started_at") or "").strip()
        finished_at = str(meta.get("finished_at") or "").strip()
        first_ts = ""
        last_ts = ""
        has_clean_exit = meta_status == "COMPLETED"
        has_failure = False
        duration_text = ""
        summary_candidates: List[str] = []
        tail_plain_lines: List[str] = []

        noise_prefixes = (
            "任務啟動:",
            "包裹執行器啟動:",
            "任務結束 (",
            "啟動常駐任務：",
            "啟動任務：",
            "開始執行核心任務",
            "觸發生命週期鉤子:",
            "守護 【",
            "開始守護 【",
            "idle-watch start:",
        )

        for raw_line in lines:
            s = raw_line.strip()
            if not s:
                continue
            parsed = _parse_log_line(s)
            ts = parsed.get("ts") or ""
            level = parsed.get("level") or "INFO"
            stage = parsed.get("stage") or ""
            msg = (parsed.get("msg") or "").strip()

            if ts:
                if not first_ts:
                    first_ts = ts
                last_ts = ts

            if msg:
                tail_plain_lines.append(msg)

            if stage == "spawn" or msg.startswith("任務啟動:"):
                m_spawn = _SPAWN_LINE_RE.match(msg)
                if m_spawn:
                    if not name:
                        name = m_spawn.group(1).strip()
                    if not script:
                        script = m_spawn.group(3).strip()
                    if ttl_minutes is None:
                        ttl_minutes = int(m_spawn.group(4))
                if ts and not started_at:
                    started_at = ts
                continue

            if stage == "wrapper_start" or msg.startswith("包裹執行器啟動:"):
                if not name and ":" in msg:
                    name = msg.split(":", 1)[1].strip()
                if ts and not started_at:
                    started_at = ts
                continue

            if stage == "wrapper_end" or "任務結束 (" in msg:
                m_end = _WRAPPER_END_RE.search(msg)
                if m_end:
                    exit_raw = m_end.group(1).strip()
                    duration_text = m_end.group(2).strip()
                    if exit_raw == "0" and level != "ERROR":
                        has_clean_exit = True
                        if ts and not finished_at:
                            finished_at = ts
                    else:
                        has_failure = True
                elif level == "ERROR":
                    has_failure = True
                continue

            if stage in ("killed", "ttl_expired", "wrapper_error") or "任務已被手動終止" in msg or "超過 TTL" in msg:
                has_failure = True
                continue

            if stage in ("completed", "shutdown") and level != "ERROR":
                has_clean_exit = True
                if ts and not finished_at:
                    finished_at = ts

            if "守護結束: completed" in msg:
                has_clean_exit = True
                if ts and not finished_at:
                    finished_at = ts

            if level == "HEARTBEAT" or parsed.get("heartbeat"):
                continue
            if not msg or any(msg.startswith(p) for p in noise_prefixes):
                continue
            if re.match(r"^\[?\d{2}:\d{2}:\d{2}\]?\s*idle-watch:\s*(busy:|idle$)", msg):
                continue
            if re.match(r"^第\s*\d+\s*輪巡檢心跳$", msg):
                continue
            summary_candidates.append(msg)

        if has_failure:
            return None

        tail_check_text = "\n".join(tail_plain_lines[-15:])
        audit = _audit_task_outcome(returncode=0, timed_out=False, tail_text=tail_check_text)
        if audit["task_status"] != "ok":
            return None

        if ttl_minutes == 0 and not has_clean_exit:
            return None

        if not started_at:
            started_at = first_ts or self._infer_started_from_task_id(task_id)
        if not finished_at:
            finished_at = last_ts or datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
        if not started_at:
            started_at = finished_at

        raw_cat = str(meta.get("category") or "").strip().lower()
        if raw_cat in _VALID_TASK_CATEGORIES:
            category = raw_cat
        else:
            category = infer_task_category(name=name, script=script, ttl_minutes=ttl_minutes).value

        summary = ""
        for cand in reversed(summary_candidates):
            clean_cand = re.sub(r"\s+", " ", cand).strip()
            if clean_cand:
                summary = clean_cand
                break
        if not summary:
            summary = f"執行完成（耗時 {duration_text}）" if duration_text else "執行完成"
        if len(summary) > 180:
            summary = summary[:177] + "..."

        return {
            "task_id": task_id,
            "name": name or task_id,
            "script": script,
            "status": "COMPLETED",
            "category": category,
            "started_at": started_at,
            "finished_at": finished_at,
            "ttl_minutes": ttl_minutes if ttl_minutes is not None else 0,
            "exit_code": 0,
            "summary": summary,
        }

    def list_completed_tasks(
        self,
        days: int = 7,
        categories: Optional[Union[str, List[str], set, tuple]] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        """從 task_logs 索引最近 N 天內正常結束的背景任務，支援四大分類白名單過濾與結束時間倒序排列。"""
        allowed_cats: Optional[set] = None
        if categories is not None:
            if isinstance(categories, str):
                raw_tokens = [c.strip().lower() for c in categories.split(",") if c.strip()]
            else:
                raw_tokens = [str(c).strip().lower() for c in categories if str(c).strip()]
            allowed_cats = {c for c in raw_tokens if c in _VALID_TASK_CATEGORIES}
            if not allowed_cats:
                return []

        if not self.task_logs_dir.exists():
            return []

        try:
            tracked_tasks = self._load_tasks()
        except TaskStoreError:
            tracked_tasks = []

        meta_by_id: Dict[str, Dict[str, Any]] = {}
        running_ids: set = set()
        failed_ids: set = set()
        for t in tracked_tasks:
            if not isinstance(t, dict):
                continue
            tid = str(t.get("task_id") or "").strip()
            if not tid:
                continue
            meta_by_id[tid] = t
            st = str(t.get("status") or "").strip().upper()
            if st == "RUNNING":
                running_ids.add(tid)
            elif st in {"FAILED", "TTL_EXPIRED", "HEARTBEAT_TIMEOUT", "RESTARTED", "KILLED"} or t.get("exit_code") not in (None, 0):
                failed_ids.add(tid)

        for ft in self.list_failed_tasks(limit=200):
            if isinstance(ft, dict) and ft.get("task_id"):
                failed_ids.add(str(ft["task_id"]).strip())

        window_days = max(1, int(days or 7))
        cutoff = datetime.now() - timedelta(days=window_days)
        mtime_floor = (cutoff - timedelta(days=1)).timestamp()

        completed: List[Dict[str, Any]] = []
        for log_file in self.task_logs_dir.glob("task_*.log"):
            tid = log_file.stem
            if tid in running_ids or tid in failed_ids:
                continue
            try:
                if log_file.stat().st_mtime < mtime_floor:
                    continue
            except OSError:
                continue

            item = self._inspect_completed_log(log_file, task_meta=meta_by_id.get(tid))
            if not item:
                continue

            fin_dt = self._parse_timestamp(item.get("finished_at", ""))
            if fin_dt is None or fin_dt < cutoff:
                continue

            if allowed_cats is not None and item.get("category") not in allowed_cats:
                continue

            completed.append(item)

        completed.sort(
            key=lambda x: (
                x.get("finished_at", ""),
                x.get("started_at", ""),
                x.get("task_id", ""),
            ),
            reverse=True,
        )
        safe_limit = max(1, min(int(limit or 100), 500))
        return completed[:safe_limit]

    def _clean_old_logs(self, days: int = 30, max_file_bytes: int = 5 * 1024 * 1024):
        """清除超過 N 天的舊任務日誌，並將超過單檔上限的日誌截斷保留最新尾部"""
        try:
            cutoff = datetime.now() - timedelta(days=days)
            keep_tail_bytes = max(512 * 1024, max_file_bytes // 2)
            for f in self.task_logs_dir.glob("task_*.log"):
                st = f.stat()
                if st.st_mtime < cutoff.timestamp():
                    f.unlink(missing_ok=True)
                    continue
                if max_file_bytes > 0 and st.st_size > max_file_bytes:
                    with open(f, "rb") as rf:
                        rf.seek(max(0, st.st_size - keep_tail_bytes))
                        tail_bytes = rf.read()
                    nl_idx = tail_bytes.find(b"\n")
                    if nl_idx != -1:
                        tail_bytes = tail_bytes[nl_idx + 1:]
                    f.write_bytes(b"[... log truncated to preserve disk space ...]\n" + tail_bytes)
        except Exception as e:
            print(f"[TaskManager] 清理舊日誌異常: {e}", file=sys.stderr)

task_manager = TaskManager()

def main():
    parser = argparse.ArgumentParser(description="Mac mini Assistant 背景任務管理器")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # spawn
    sp_spawn = subparsers.add_parser("spawn", help="啟動獨立背景 Python 腳本任務")
    sp_spawn.add_argument("--name", required=True, help="任務名稱")
    sp_spawn.add_argument("--script", required=True, help="腳本路徑")
    sp_spawn.add_argument("--ttl", type=int, default=120, help="生命週期 (分鐘，預設 120；設 0 代表永久常駐不限時)")
    sp_spawn.add_argument("--heartbeat-timeout", type=int, default=0, help="Log 靜默超時分鐘數 (預設 0 不檢查；常駐任務建議設 30)")
    sp_spawn.add_argument("--notify", default=None, help="完成通知通道 (例如 telegram 或 telegram,ios)")
    sp_spawn.add_argument("--sync-memory", action="store_true", help="完成時寫入 history.jsonl 並靜默同步主大腦")
    sp_spawn.add_argument("--on-success-cmd", default=None, help="成功時執行的鉤子指令")
    sp_spawn.add_argument("--on-fail-cmd", default=None, help="失敗/逾時時執行的鉤子指令")
    sp_spawn.add_argument("--auto-restart", action="store_true", help="異常退出時由中控自動重啟")
    sp_spawn.add_argument("--args", nargs=argparse.REMAINDER, default=[], help="傳入腳本之參數 (請置於指令最後)")

    # spawn-cmd
    sp_cmd = subparsers.add_parser("spawn-cmd", help="啟動任意 Shell/CLI 背景任務（自動通知與同步記憶）")
    sp_cmd.add_argument("--name", required=True, help="任務名稱")
    sp_cmd.add_argument("--cmd", required=True, help="要執行的 Shell/CLI 指令")
    sp_cmd.add_argument("--cwd", default=None, help="執行目錄 (預設專案根目錄)")
    sp_cmd.add_argument("--ttl", type=int, default=120, help="生命週期 (分鐘，預設 120)")
    sp_cmd.add_argument("--notify", default="ios", help="完成通知通道 (預設 ios，設 none 關閉)")
    sp_cmd.add_argument("--no-sync-memory", action="store_true", help="停用完成後記憶同步")
    sp_cmd.add_argument("--on-success-cmd", default=None, help="成功時執行的鉤子指令")
    sp_cmd.add_argument("--on-fail-cmd", default=None, help="失敗/逾時時執行的鉤子指令")

    # _wrap (internal supervisor wrapper)
    sp_wrap = subparsers.add_parser("_wrap", help=argparse.SUPPRESS)
    sp_wrap.add_argument("--task-id", required=True)
    sp_wrap.add_argument("--name", required=True)
    sp_wrap.add_argument("--log-file", required=True)
    sp_wrap.add_argument("--ttl", type=int, default=120)
    sp_wrap.add_argument("--notify", default="")
    sp_wrap.add_argument("--sync-memory", action="store_true")
    sp_wrap.add_argument("--cwd", default=None)
    sp_wrap.add_argument("--cmd", default=None)
    sp_wrap.add_argument("--script", default=None)
    sp_wrap.add_argument("--script-args-json", default=None)
    sp_wrap.add_argument("--on-success-cmd", default=None)
    sp_wrap.add_argument("--on-fail-cmd", default=None)

    # list
    sp_list = subparsers.add_parser("list", help="列出背景任務")
    sp_list.add_argument("--all", action="store_true", help="包含已結束之任務")

    # kill
    sp_kill = subparsers.add_parser("kill", help="終止指定任務")
    sp_kill.add_argument("target", help="task_id, pid 或任務名稱")

    # kill-all
    subparsers.add_parser("kill-all", help="終止所有正在運行的任務")

    # log
    sp_log = subparsers.add_parser("log", help="查看任務最新日誌")
    sp_log.add_argument("target", help="task_id, pid 或任務名稱")
    sp_log.add_argument("--lines", type=int, default=25, help="讀取行數 (預設 25)")

    args = parser.parse_args()

    if args.command == "spawn":
        res = task_manager.spawn(
            name=args.name,
            script=args.script,
            args=args.args,
            ttl_minutes=args.ttl,
            notify=args.notify,
            sync_memory=args.sync_memory,
            on_success_cmd=args.on_success_cmd,
            on_fail_cmd=args.on_fail_cmd,
            auto_restart=args.auto_restart,
            heartbeat_timeout_minutes=args.heartbeat_timeout,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.command == "spawn-cmd":
        res = task_manager.spawn_cmd(
            name=args.name,
            cmd=args.cmd,
            cwd=args.cwd,
            ttl_minutes=args.ttl,
            notify=args.notify,
            sync_memory=not args.no_sync_memory,
            on_success_cmd=args.on_success_cmd,
            on_fail_cmd=args.on_fail_cmd,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.command == "_wrap":
        rc = _run_wrapped_task(
            task_id=args.task_id,
            name=args.name,
            log_file=args.log_file,
            ttl_minutes=args.ttl,
            notify=args.notify,
            sync_memory=args.sync_memory,
            cwd=args.cwd,
            cmd=args.cmd,
            script=args.script,
            script_args_json=args.script_args_json,
            on_success_cmd=args.on_success_cmd,
            on_fail_cmd=args.on_fail_cmd,
        )
        sys.exit(rc)
    elif args.command == "list":
        tasks = task_manager.list_tasks(include_finished=args.all)
        print(json.dumps(tasks, ensure_ascii=False, indent=2))
    elif args.command == "kill":
        res = task_manager.kill_task(args.target)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.command == "kill-all":
        res = task_manager.kill_all()
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.command == "log":
        res = task_manager.get_log(args.target, lines=args.lines)
        if res.get("success"):
            print(f"=== {res['name']} ({res['task_id']}, 狀態: {res['status']}) 最新日誌 ===")
            print(res["log_content"])
        else:
            print(json.dumps(res, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
