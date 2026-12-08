"""
統一背景任務抽象基類與 JSONL 結構化日誌協定 (BaseBackgroundTask & JSONL Protocol)

提供所有背景常駐守護、定期輪詢、一次性派工與 CI 監控腳本之統一框架：
1. TaskCategory 任務分類枚舉（daemon / monitor / worker / ci）
2. BaseBackgroundTask(ABC) 標準生命週期鉤子（setup / run_cycle / execute / on_error / teardown）
3. 單行 JSONL 結構化日誌發射器（ts / level / stage / msg / progress / heartbeat）
4. 自動心跳寫入 data/background_tasks.json（記錄 last_heartbeat_at / last_stage / progress / category）
5. SIGTERM / SIGINT 優雅退場訊號處理與統一警報通知介面（銜接 task_manager.send_task_alert）
"""

from __future__ import annotations

import json
import os
import signal
import sys
import threading
import time
from abc import ABC, abstractmethod
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

try:
    import fcntl as _fcntl
except ImportError:
    _fcntl = None

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

try:
    from config import settings
    DEFAULT_TASKS_JSON = settings.DATA_DIR / "background_tasks.json"
    DEFAULT_LOGS_DIR = settings.DATA_DIR / "task_logs"
except Exception:
    DEFAULT_TASKS_JSON = BASE_DIR / "data" / "background_tasks.json"
    DEFAULT_LOGS_DIR = BASE_DIR / "data" / "task_logs"


class TaskCategory(str, Enum):
    """背景任務四大標準分類"""
    DAEMON = "daemon"    # 常駐守護（如 Zigbee Watchdog、HA Smart Patrol）
    MONITOR = "monitor"  # 定期輪詢（如 MOMO 庫存、酷澎比價、FB 社團監控、自動派工巡檢）
    WORKER = "worker"    # 一次性派工（如 Herdr 監工、Colab/Shopee 執行器、預約推播）
    CI = "ci"            # 建置與 CI 追蹤（如 gh run watch、安全重載守望）

    @classmethod
    def normalize(cls, value: Optional[str], default: "TaskCategory" = None) -> "TaskCategory":
        if isinstance(value, cls):
            return value
        raw = str(value or "").strip().lower()
        for item in cls:
            if item.value == raw or item.name.lower() == raw:
                return item
        return default or cls.WORKER


def infer_task_category(name: str = "", script: str = "", ttl_minutes: Optional[int] = None) -> TaskCategory:
    """依據任務名稱、腳本路徑與 TTL 自動推斷最合適的 TaskCategory"""
    combined = f"{name} {script}".lower()
    if any(k in combined for k in ("ci 監控", "gh run", "ci-watch", "idle_safe_reload", "idle-safe-reload", "build", "pytest")):
        return TaskCategory.CI
    if any(k in combined for k in ("watchdog", "patrol", "守護")):
        return TaskCategory.DAEMON
    if any(k in combined for k in ("monitor", "tracker", "dispatcher", "daily_bill_sync", "巡檢", "監控", "比價", "庫存")):
        return TaskCategory.MONITOR
    if ttl_minutes is not None and int(ttl_minutes) == 0:
        return TaskCategory.DAEMON
    return TaskCategory.WORKER


def format_jsonl_entry(
    msg: str,
    level: str = "INFO",
    stage: str = "",
    progress: Optional[float] = None,
    heartbeat: bool = False,
    ts: Optional[str] = None,
    items: Optional[List[Any]] = None,
    details: Optional[Any] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> str:
    """格式化單行 JSONL 結構化日誌字串（不含尾端換行符）"""
    stamp = ts or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    norm_level = str(level or "INFO").strip().upper()
    if norm_level not in ("DEBUG", "INFO", "WARN", "WARNING", "ERROR", "HEARTBEAT", "PROGRESS"):
        norm_level = "INFO"
    if norm_level == "WARNING":
        norm_level = "WARN"
    if heartbeat:
        norm_level = "HEARTBEAT"

    pct_val: Optional[float] = None
    if progress is not None:
        try:
            pct_val = round(max(0.0, min(100.0, float(progress))), 1)
        except (TypeError, ValueError):
            pct_val = None

    payload: Dict[str, Any] = {
        "ts": stamp,
        "level": norm_level,
        "stage": str(stage or "").strip(),
        "msg": str(msg or "").strip(),
        "progress": pct_val,
    }
    if heartbeat:
        payload["heartbeat"] = True
    if items is not None:
        if isinstance(items, (list, tuple)):
            norm_items = [x for x in items if x is not None and str(x).strip() != ""]
            if norm_items:
                payload["items"] = norm_items
        elif str(items).strip():
            payload["items"] = [items]
    if details is not None and details != "" and details != [] and details != {}:
        payload["details"] = details
    if extra and isinstance(extra, dict):
        for k, v in extra.items():
            if k not in payload:
                payload[k] = v
    return json.dumps(payload, ensure_ascii=False)


class StructuredTaskLogger:
    """統一 JSONL 日誌發射器，可獨立注入既有腳本或由 BaseBackgroundTask 持有"""

    def __init__(
        self,
        task_id: str = "",
        log_path: Optional[Path] = None,
        stream: Any = None,
        mirror_stdout: bool = True,
    ):
        self.task_id = (task_id or os.environ.get("ASSISTANT_TASK_ID", "")).strip()
        self.log_path = Path(log_path) if log_path else None
        self.stream = stream if stream is not None else sys.stdout
        self.mirror_stdout = mirror_stdout
        self._lock = threading.Lock()
        self._last_stage: str = ""
        self._last_progress: Optional[float] = None

    @property
    def last_stage(self) -> str:
        return self._last_stage

    @property
    def last_progress(self) -> Optional[float]:
        return self._last_progress

    def emit(
        self,
        msg: str,
        level: str = "INFO",
        stage: Optional[str] = None,
        progress: Optional[float] = None,
        heartbeat: bool = False,
        items: Optional[List[Any]] = None,
        details: Optional[Any] = None,
        extra: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        effective_stage = self._last_stage if stage is None else str(stage).strip()
        if effective_stage:
            self._last_stage = effective_stage
        if progress is not None:
            try:
                self._last_progress = round(max(0.0, min(100.0, float(progress))), 1)
            except (TypeError, ValueError):
                pass
        effective_progress = progress if progress is not None else self._last_progress

        line = format_jsonl_entry(
            msg=msg,
            level=level,
            stage=effective_stage,
            progress=effective_progress,
            heartbeat=heartbeat,
            items=items,
            details=details,
            extra=extra,
        )
        with self._lock:
            if self.log_path is not None:
                try:
                    self.log_path.parent.mkdir(parents=True, exist_ok=True)
                    with open(self.log_path, "a", encoding="utf-8") as fp:
                        fp.write(line + "\n")
                        fp.flush()
                except Exception:
                    pass
            if self.mirror_stdout and self.stream is not None:
                try:
                    self.stream.write(line + "\n")
                    self.stream.flush()
                except Exception:
                    pass
        return json.loads(line)

    def info(
        self,
        msg: str,
        stage: Optional[str] = None,
        progress: Optional[float] = None,
        items: Optional[List[Any]] = None,
        details: Optional[Any] = None,
        **extra: Any,
    ) -> Dict[str, Any]:
        return self.emit(msg, level="INFO", stage=stage, progress=progress, items=items, details=details, extra=extra or None)

    def warn(
        self,
        msg: str,
        stage: Optional[str] = None,
        progress: Optional[float] = None,
        items: Optional[List[Any]] = None,
        details: Optional[Any] = None,
        **extra: Any,
    ) -> Dict[str, Any]:
        return self.emit(msg, level="WARN", stage=stage, progress=progress, items=items, details=details, extra=extra or None)

    def error(
        self,
        msg: str,
        stage: Optional[str] = None,
        progress: Optional[float] = None,
        items: Optional[List[Any]] = None,
        details: Optional[Any] = None,
        **extra: Any,
    ) -> Dict[str, Any]:
        return self.emit(msg, level="ERROR", stage=stage, progress=progress, items=items, details=details, extra=extra or None)

    def progress(
        self,
        pct: float,
        stage: str,
        msg: str = "",
        items: Optional[List[Any]] = None,
        details: Optional[Any] = None,
        **extra: Any,
    ) -> Dict[str, Any]:
        display_msg = msg.strip() or f"階段進度：{stage} ({round(max(0.0, min(100.0, float(pct))), 1)}%)"
        return self.emit(display_msg, level="INFO", stage=stage, progress=pct, items=items, details=details, extra=extra or None)

    def heartbeat(self, msg: str = "心跳正常", stage: Optional[str] = None, **extra: Any) -> Dict[str, Any]:
        return self.emit(msg, level="HEARTBEAT", stage=stage, heartbeat=True, extra=extra or None)


class BaseBackgroundTask(ABC):
    """
    所有背景任務腳本的統一抽象基類。

    - 定期輪詢 / 常駐守護任務：覆寫 `run_cycle()` 並設定 `interval_sec > 0`（或由 `run_forever()` 驅動）。
    - 一次性派工 / 單次任務：覆寫 `execute()` 並呼叫 `run_once()`。
    - 日誌規範：所有新建或維護之背景任務一律透過 `BaseBackgroundTask`（`log_info` / `log_warn` / `log_error`）
      或 `StructuredTaskLogger` 輸出單行 JSONL 結構化日誌，嚴禁以裸 `print()` 輸出多行純文字；
      商品清單、掃描明細或長列表項目統一傳入 `items` 參數（長補充資訊傳入 `details`），供前端自動摺疊渲染。
    """
    category: TaskCategory = TaskCategory.WORKER

    def __init__(
        self,
        name: str,
        category: Optional[TaskCategory] = None,
        task_id: Optional[str] = None,
        interval_sec: float = 60.0,
        tasks_json_path: Optional[Path] = None,
        logs_dir: Optional[Path] = None,
        log_path: Optional[Path] = None,
        install_signals: bool = True,
        mirror_stdout: bool = True,
    ):
        self.name = name
        if category is not None:
            self.category = TaskCategory.normalize(category, default=self.category)
        else:
            self.category = TaskCategory.normalize(self.category, default=TaskCategory.WORKER)

        self.task_id = (task_id or os.environ.get("ASSISTANT_TASK_ID", "")).strip()
        self.interval_sec = max(0.0, float(interval_sec))
        self.tasks_json_path = Path(tasks_json_path) if tasks_json_path else DEFAULT_TASKS_JSON
        self.logs_dir = Path(logs_dir) if logs_dir else DEFAULT_LOGS_DIR
        self.pid = os.getpid()

        resolved_log_path: Optional[Path] = Path(log_path) if log_path else None
        if resolved_log_path is None:
            env_log = os.environ.get("ASSISTANT_TASK_LOG", "").strip()
            if env_log:
                resolved_log_path = Path(env_log)
            elif self.task_id:
                # 若目前 stdout 尚未被重定向至該檔，則雙寫至 task_logs/<task_id>.log；若已被重定向則僅寫 stdout 避免重複
                candidate = self.logs_dir / f"{self.task_id}.log"
                if not self._is_stdout_redirected_to(candidate):
                    resolved_log_path = candidate

        self.logger = StructuredTaskLogger(
            task_id=self.task_id,
            log_path=resolved_log_path,
            mirror_stdout=mirror_stdout,
        )

        self._stop_event = threading.Event()
        self._last_signal: Optional[int] = None
        self._prev_sigterm: Any = None
        self._prev_sigint: Any = None
        self._signals_installed = False

        if install_signals:
            self._install_signal_handlers()

    @staticmethod
    def _is_stdout_redirected_to(target: Path) -> bool:
        try:
            if not target.exists():
                return False
            st_out = os.fstat(sys.stdout.fileno())
            st_file = os.stat(target)
            return (st_out.st_dev, st_out.st_ino) == (st_file.st_dev, st_file.st_ino)
        except Exception:
            return False

    # ------------------------------------------------------------------
    # 訊號處理與停止控制
    # ------------------------------------------------------------------
    def _install_signal_handlers(self) -> None:
        if self._signals_installed or threading.current_thread() is not threading.main_thread():
            return
        try:
            self._prev_sigterm = signal.signal(signal.SIGTERM, self._on_signal)
            self._prev_sigint = signal.signal(signal.SIGINT, self._on_signal)
            self._signals_installed = True
        except Exception:
            pass

    def _restore_signal_handlers(self) -> None:
        if not self._signals_installed or threading.current_thread() is not threading.main_thread():
            return
        try:
            if self._prev_sigterm is not None:
                signal.signal(signal.SIGTERM, self._prev_sigterm)
            if self._prev_sigint is not None:
                signal.signal(signal.SIGINT, self._prev_sigint)
        except Exception:
            pass
        finally:
            self._signals_installed = False

    def _on_signal(self, signum: int, _frame: Any) -> None:
        self._last_signal = signum
        if not self._stop_event.is_set():
            self._stop_event.set()
            self.log_warn(f"收到終止訊號 ({signum})，準備優雅結束任務...", stage="shutdown")

    @property
    def should_stop(self) -> bool:
        return self._stop_event.is_set()

    def request_stop(self, reason: str = "") -> None:
        self._stop_event.set()
        if reason:
            self.log_info(f"收到停止請求：{reason}", stage="shutdown")

    def sleep_interruptible(self, seconds: float) -> bool:
        """可被 SIGTERM/SIGINT 中斷的等待，若中途收到停止訊號回傳 False"""
        remaining = max(0.0, float(seconds))
        if remaining <= 0:
            return not self.should_stop
        interrupted = self._stop_event.wait(timeout=remaining)
        return not interrupted

    # ------------------------------------------------------------------
    # JSONL 結構化日誌介面
    # ------------------------------------------------------------------
    def log_info(
        self,
        msg: str,
        stage: Optional[str] = None,
        progress: Optional[float] = None,
        items: Optional[List[Any]] = None,
        details: Optional[Any] = None,
        **extra: Any,
    ) -> Dict[str, Any]:
        entry = self.logger.info(msg, stage=stage, progress=progress, items=items, details=details, **extra)
        if stage is not None or progress is not None:
            self.heartbeat(stage=self.logger.last_stage, progress=self.logger.last_progress, emit_log=False)
        return entry

    def log_warn(
        self,
        msg: str,
        stage: Optional[str] = None,
        progress: Optional[float] = None,
        items: Optional[List[Any]] = None,
        details: Optional[Any] = None,
        **extra: Any,
    ) -> Dict[str, Any]:
        entry = self.logger.warn(msg, stage=stage, progress=progress, items=items, details=details, **extra)
        if stage is not None or progress is not None:
            self.heartbeat(stage=self.logger.last_stage, progress=self.logger.last_progress, emit_log=False)
        return entry

    def log_error(
        self,
        msg: str,
        stage: Optional[str] = None,
        progress: Optional[float] = None,
        items: Optional[List[Any]] = None,
        details: Optional[Any] = None,
        **extra: Any,
    ) -> Dict[str, Any]:
        entry = self.logger.error(msg, stage=stage, progress=progress, items=items, details=details, **extra)
        if stage is not None or progress is not None:
            self.heartbeat(stage=self.logger.last_stage, progress=self.logger.last_progress, emit_log=False)
        return entry
    def log_progress(self, pct: float, stage: str, msg: str = "", **extra: Any) -> Dict[str, Any]:
        entry = self.logger.progress(pct, stage=stage, msg=msg, **extra)
        self.heartbeat(stage=stage, progress=entry.get("progress"), emit_log=False)
        return entry

    # ------------------------------------------------------------------
    # 心跳與狀態同步至 data/background_tasks.json
    # ------------------------------------------------------------------
    def heartbeat(
        self,
        msg: Optional[str] = None,
        stage: Optional[str] = None,
        progress: Optional[float] = None,
        emit_log: bool = True,
    ) -> bool:
        """寫入心跳日誌並更新 data/background_tasks.json 中的進度與心跳時間戳"""
        effective_stage = stage if stage is not None else self.logger.last_stage
        effective_progress = progress if progress is not None else self.logger.last_progress
        if emit_log:
            self.logger.heartbeat(msg or "心跳正常", stage=effective_stage)

        return self._update_task_record(
            {
                "category": self.category.value,
                "last_heartbeat_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "last_stage": effective_stage,
                "progress": effective_progress,
            }
        )

    def _update_task_record(self, fields: Dict[str, Any]) -> bool:
        """安全以原子鎖更新 data/background_tasks.json 對應自身 task_id 或 PID 的紀錄"""
        if not self.tasks_json_path or not self.tasks_json_path.exists():
            return False
        lock_fp = None
        try:
            if _fcntl is not None:
                lock_path = self.tasks_json_path.with_suffix(".lock")
                lock_path.parent.mkdir(parents=True, exist_ok=True)
                lock_fp = open(lock_path, "a+", encoding="utf-8")
                _fcntl.flock(lock_fp.fileno(), _fcntl.LOCK_EX)
            raw = self.tasks_json_path.read_text(encoding="utf-8")
            if not raw.strip():
                return False
            tasks = json.loads(raw)
            if not isinstance(tasks, list):
                return False
            updated = False
            for item in tasks:
                if not isinstance(item, dict):
                    continue
                tid_match = bool(self.task_id and item.get("task_id") == self.task_id)
                pid_match = bool(item.get("pid") == self.pid and item.get("status") == "RUNNING")
                if tid_match or pid_match:
                    for k, v in fields.items():
                        if v is not None or k in ("last_stage", "category"):
                            item[k] = v
                    updated = True
                    break
            if updated:
                tmp_path = self.tasks_json_path.with_suffix(f".hb_{self.pid}.tmp")
                tmp_path.write_text(json.dumps(tasks, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp_path, self.tasks_json_path)
            return updated
        except Exception:
            return False
        finally:
            if lock_fp is not None:
                try:
                    if _fcntl is not None:
                        _fcntl.flock(lock_fp.fileno(), _fcntl.LOCK_UN)
                    lock_fp.close()
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # 統一推播警報介面（銜接 task_manager.send_task_alert）
    # ------------------------------------------------------------------
    def send_alert(self, title: str, message: str, channels: str = "ios,telegram") -> Dict[str, bool]:
        """發送跨通道任務異常或重要警報"""
        try:
            from task_manager import send_task_alert
            return send_task_alert(title=title, message=message, channels=channels)
        except Exception as e:
            self.log_warn(f"警報發送失敗：{e}", stage="alert")
            return {}

    # ------------------------------------------------------------------
    # 標準生命週期鉤子
    # ------------------------------------------------------------------
    def setup(self) -> None:
        """初始化鉤子（子類可覆寫）"""
        pass

    def run_cycle(self) -> Any:
        """定期輪詢 / 常駐守護之單輪執行邏輯（子類依任務型態覆寫）"""
        raise NotImplementedError("Subclasses using run_forever() must implement run_cycle()")

    def execute(self) -> Any:
        """一次性派工之執行邏輯（預設委派至 run_cycle()，子類可覆寫）"""
        return self.run_cycle()

    def on_error(self, exc: Exception) -> bool:
        """
        異常處理鉤子。
        回傳 True 表示異常已妥善消化、常駐迴圈可繼續下一輪；回傳 False 則中止執行。
        """
        self.log_error(f"執行發生例外：{exc}", stage="error")
        return True

    def teardown(self) -> None:
        """清理與資源釋放鉤子（保證於 finally 執行）"""
        pass

    def run_once(self) -> int:
        """執行單次任務完整生命週期：setup -> execute -> teardown"""
        exit_code = 0
        try:
            self.log_progress(0.0, stage="setup", msg=f"啟動任務：{self.name} ({self.category.value})")
            self.setup()
            if self.should_stop:
                return 0
            self.log_progress(10.0, stage="running", msg="開始執行核心任務")
            res = self.execute()
            if isinstance(res, int) and res != 0:
                exit_code = res
            else:
                self.log_progress(100.0, stage="completed", msg=f"任務完成：{self.name}")
        except Exception as exc:
            exit_code = 1
            try:
                self.on_error(exc)
            except Exception:
                pass
        finally:
            try:
                self.teardown()
            except Exception as td_err:
                self.log_warn(f"teardown 清理異常：{td_err}", stage="shutdown")
            self._restore_signal_handlers()
        return exit_code

    def run_forever(self, interval_provider: Optional[Callable[[], float]] = None) -> int:
        """執行常駐守護 / 定期輪詢迴圈：setup -> while not stop: run_cycle -> teardown"""
        exit_code = 0
        try:
            self.log_progress(0.0, stage="setup", msg=f"啟動常駐任務：{self.name} ({self.category.value})")
            self.setup()
            cycle_num = 0
            while not self.should_stop:
                cycle_num += 1
                try:
                    self.heartbeat(msg=f"第 {cycle_num} 輪巡檢心跳", stage=self.logger.last_stage or "patrol")
                    self.run_cycle()
                except Exception as exc:
                    keep_going = False
                    try:
                        keep_going = bool(self.on_error(exc))
                    except Exception:
                        keep_going = False
                    if not keep_going:
                        exit_code = 1
                        break
                if self.should_stop:
                    break
                wait_sec = interval_provider() if interval_provider is not None else self.interval_sec
                if not self.sleep_interruptible(wait_sec):
                    break
            self.log_info(f"常駐任務已安全結束：{self.name}", stage="shutdown")
        except Exception as exc:
            exit_code = 1
            try:
                self.on_error(exc)
            except Exception:
                pass
        finally:
            try:
                self.teardown()
            except Exception as td_err:
                self.log_warn(f"teardown 清理異常：{td_err}", stage="shutdown")
            self._restore_signal_handlers()
        return exit_code
