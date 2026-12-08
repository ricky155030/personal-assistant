import json
import os
import signal
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from common.background_task import (
    BaseBackgroundTask,
    StructuredTaskLogger,
    TaskCategory,
    format_jsonl_entry,
    infer_task_category,
)


class SampleWorkerTask(BaseBackgroundTask):
    category = TaskCategory.WORKER

    def __init__(self, *args, fail_in_execute: bool = False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fail_in_execute = fail_in_execute
        self.events = []

    def setup(self) -> None:
        self.events.append("setup")
        self.log_info("初始化完成", stage="init", progress=5.0)

    def execute(self) -> int:
        self.events.append("execute")
        self.log_progress(50.0, stage="processing", msg="處理中")
        if self.fail_in_execute:
            raise RuntimeError("boom_in_execute")
        self.log_progress(100.0, stage="done", msg="全部完成")
        return 0

    def on_error(self, exc: Exception) -> bool:
        self.events.append(f"on_error:{exc}")
        return super().on_error(exc)

    def teardown(self) -> None:
        self.events.append("teardown")
        self.log_info("資源已清理", stage="teardown")


class SampleDaemonTask(BaseBackgroundTask):
    category = TaskCategory.DAEMON

    def __init__(self, *args, max_cycles: int = 2, fail_cycle: int = -1, keep_going_on_error: bool = True, **kwargs):
        super().__init__(*args, **kwargs)
        self.max_cycles = max_cycles
        self.fail_cycle = fail_cycle
        self.keep_going_on_error = keep_going_on_error
        self.cycles_run = 0
        self.events = []

    def setup(self) -> None:
        self.events.append("setup")

    def run_cycle(self) -> None:
        self.cycles_run += 1
        self.events.append(f"cycle:{self.cycles_run}")
        self.log_info(f"執行第 {self.cycles_run} 輪", stage=f"cycle_{self.cycles_run}")
        if self.cycles_run == self.fail_cycle:
            raise ValueError("cycle_error")
        if self.cycles_run >= self.max_cycles:
            self.request_stop("達到測試上限")

    def on_error(self, exc: Exception) -> bool:
        self.events.append(f"on_error:{exc}")
        super().on_error(exc)
        return self.keep_going_on_error

    def teardown(self) -> None:
        self.events.append("teardown")


def test_task_category_normalize_and_infer():
    assert TaskCategory.normalize("daemon") == TaskCategory.DAEMON
    assert TaskCategory.normalize("MONITOR") == TaskCategory.MONITOR
    assert TaskCategory.normalize("unknown", default=TaskCategory.CI) == TaskCategory.CI

    assert infer_task_category(name="Zigbee 橋接器守護巡檢") == TaskCategory.DAEMON
    assert infer_task_category(script="scripts/momo_stock_monitor.py") == TaskCategory.MONITOR
    assert infer_task_category(name="CI 監控 personal-assistant") == TaskCategory.CI
    assert infer_task_category(name="一次性派工") == TaskCategory.WORKER
    assert infer_task_category(name="custom_loop", ttl_minutes=0) == TaskCategory.DAEMON


def test_format_jsonl_entry_and_structured_logger(tmp_path: Path):
    raw_line = format_jsonl_entry("hello", level="warning", stage="scan", progress=123.4)
    parsed = json.loads(raw_line)
    assert parsed["level"] == "WARN"
    assert parsed["stage"] == "scan"
    assert parsed["msg"] == "hello"
    assert parsed["progress"] == 100.0
    assert "ts" in parsed

    log_path = tmp_path / "task_1.log"
    logger = StructuredTaskLogger(task_id="task_1", log_path=log_path, mirror_stdout=False)
    logger.info("第一階段", stage="phase1", progress=20)
    logger.warn("警告訊息")
    logger.error("錯誤訊息", stage="phase2")
    logger.heartbeat("心跳")

    lines = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 4
    assert lines[0]["stage"] == "phase1"
    assert lines[0]["progress"] == 20.0
    assert lines[1]["stage"] == "phase1"
    assert lines[1]["level"] == "WARN"
    assert lines[2]["stage"] == "phase2"
    assert lines[2]["level"] == "ERROR"
    assert lines[3]["level"] == "HEARTBEAT"
    assert lines[3]["heartbeat"] is True



def test_format_jsonl_entry_and_parse_log_line_with_items_and_details(tmp_path: Path):
    from task_manager import _parse_log_line

    raw_line = format_jsonl_entry(
        "購物車讀取到 2 項商品",
        level="info",
        stage="cart_sync",
        items=[
            "幫寶適 一級幫紙尿褲 (L 120片) -> 現價: $1,299",
            {"title": "Apple AirPods Pro 2", "option": "USB-C", "sale_price": 6490},
            "",
            None,
        ],
        details={"logged_in": True, "source": "cart_direct"},
    )
    parsed_json = json.loads(raw_line)
    assert len(parsed_json["items"]) == 2
    assert parsed_json["details"] == {"logged_in": True, "source": "cart_direct"}

    # Empty items/details should be omitted
    clean_line = format_jsonl_entry("純訊息", items=[], details="")
    clean_obj = json.loads(clean_line)
    assert "items" not in clean_obj
    assert "details" not in clean_obj

    # _parse_log_line normalizes structured dict items into readable strings and formats details
    parsed_entry = _parse_log_line(raw_line)
    assert parsed_entry["is_json"] is True
    assert parsed_entry["items"] == [
        "幫寶適 一級幫紙尿褲 (L 120片) -> 現價: $1,299",
        "Apple AirPods Pro 2 (USB-C) -> $6,490",
    ]
    assert "\"logged_in\": true" in parsed_entry["details"]

    # Legacy plain-text line backward compatibility
    legacy_entry = _parse_log_line("2026-12-08 INFO legacy plain log line")
    assert legacy_entry["is_json"] is False
    assert "items" not in legacy_entry
    assert "details" not in legacy_entry

    # StructuredTaskLogger & BaseBackgroundTask pass through items/details
    log_path = tmp_path / "structured_items.log"
    logger = StructuredTaskLogger(task_id="t_items", log_path=log_path, mirror_stdout=False)
    logger.info("批次明細", stage="scan", items=["A", "B"], details="補充說明")
    logger.warn("警告明細", stage="scan", items=["W1"])
    logger.error("錯誤明細", stage="scan", details={"code": 500})

    task = SampleWorkerTask(
        name="明細任務",
        task_id="t_items",
        log_path=log_path,
        install_signals=False,
        mirror_stdout=False,
    )
    task.log_info("任務明細", stage="exec", items=["商品一", "商品二"], details="長段落細節")

    records = [json.loads(ln) for ln in log_path.read_text(encoding="utf-8").splitlines()]
    assert records[0]["items"] == ["A", "B"]
    assert records[0]["details"] == "補充說明"
    assert records[1]["items"] == ["W1"]
    assert records[2]["details"] == {"code": 500}
    assert records[3]["items"] == ["商品一", "商品二"]
    assert records[3]["details"] == "長段落細節"

def test_worker_lifecycle_hooks_and_jsonl_output(tmp_path: Path):
    log_path = tmp_path / "worker.log"
    tasks_json = tmp_path / "background_tasks.json"
    tasks_json.write_text(
        json.dumps([{"task_id": "t_work_1", "pid": os.getpid(), "name": "Worker", "status": "RUNNING"}]),
        encoding="utf-8",
    )

    task = SampleWorkerTask(
        name="測試工作器",
        task_id="t_work_1",
        tasks_json_path=tasks_json,
        log_path=log_path,
        install_signals=False,
        mirror_stdout=False,
    )
    rc = task.run_once()
    assert rc == 0
    assert task.events == ["setup", "execute", "teardown"]

    entries = [json.loads(l) for l in log_path.read_text(encoding="utf-8").splitlines()]
    stages = [e["stage"] for e in entries]
    assert "setup" in stages
    assert "processing" in stages
    assert "done" in stages
    assert "teardown" in stages

    saved = json.loads(tasks_json.read_text(encoding="utf-8"))[0]
    assert saved["category"] == "worker"
    assert saved["last_stage"] == "teardown"
    assert saved["progress"] == 100.0
    assert saved.get("last_heartbeat_at")


def test_worker_exception_triggers_on_error_and_teardown(tmp_path: Path):
    log_path = tmp_path / "worker_err.log"
    task = SampleWorkerTask(
        name="失敗工作器",
        task_id="t_work_err",
        log_path=log_path,
        fail_in_execute=True,
        install_signals=False,
        mirror_stdout=False,
    )
    rc = task.run_once()
    assert rc == 1
    assert task.events == ["setup", "execute", "on_error:boom_in_execute", "teardown"]

    entries = [json.loads(l) for l in log_path.read_text(encoding="utf-8").splitlines()]
    assert any(e["level"] == "ERROR" and "boom_in_execute" in e["msg"] for e in entries)


def test_daemon_run_forever_heartbeat_and_error_recovery(tmp_path: Path):
    log_path = tmp_path / "daemon.log"
    tasks_json = tmp_path / "background_tasks.json"
    tasks_json.write_text(
        json.dumps([{"task_id": "t_daemon_1", "pid": os.getpid(), "name": "Daemon", "status": "RUNNING"}]),
        encoding="utf-8",
    )

    daemon = SampleDaemonTask(
        name="守護測試",
        task_id="t_daemon_1",
        interval_sec=0.01,
        max_cycles=3,
        fail_cycle=2,
        keep_going_on_error=True,
        tasks_json_path=tasks_json,
        log_path=log_path,
        install_signals=False,
        mirror_stdout=False,
    )
    rc = daemon.run_forever()
    assert rc == 0
    assert daemon.cycles_run == 3
    assert daemon.events == ["setup", "cycle:1", "cycle:2", "on_error:cycle_error", "cycle:3", "teardown"]

    saved = json.loads(tasks_json.read_text(encoding="utf-8"))[0]
    assert saved["category"] == "daemon"
    assert saved["last_stage"] == "shutdown"
    assert saved["last_heartbeat_at"]

    entries = [json.loads(l) for l in log_path.read_text(encoding="utf-8").splitlines()]
    assert any(e["stage"] == "cycle_3" for e in entries)
    entries = [json.loads(l) for l in log_path.read_text(encoding="utf-8").splitlines()]
    hb_entries = [e for e in entries if e["level"] == "HEARTBEAT"]
    assert len(hb_entries) >= 3


def test_daemon_aborts_when_on_error_returns_false(tmp_path: Path):
    log_path = tmp_path / "daemon_abort.log"
    daemon = SampleDaemonTask(
        name="致命錯誤守護",
        task_id="t_daemon_abort",
        interval_sec=0.01,
        max_cycles=5,
        fail_cycle=1,
        keep_going_on_error=False,
        log_path=log_path,
        install_signals=False,
        mirror_stdout=False,
    )
    rc = daemon.run_forever()
    assert rc == 1
    assert daemon.cycles_run == 1
    assert daemon.events == ["setup", "cycle:1", "on_error:cycle_error", "teardown"]


def test_sigterm_and_sigint_graceful_shutdown(tmp_path: Path):
    if sys.platform == "win32":
        return

    for sig in (signal.SIGTERM, signal.SIGINT):
        log_path = tmp_path / f"sig_{sig.value}.log"
        daemon = SampleDaemonTask(
            name="訊號測試守護",
            task_id=f"t_sig_{sig.value}",
            interval_sec=5.0,
            max_cycles=10,
            log_path=log_path,
            install_signals=True,
            mirror_stdout=False,
        )

        def _send_sig():
            for _ in range(30):
                if daemon.cycles_run >= 1:
                    break
                time.sleep(0.02)
            os.kill(os.getpid(), sig)

        t = threading.Thread(target=_send_sig, daemon=True)
        t.start()
        rc = daemon.run_forever()
        t.join(timeout=2.0)

        assert rc == 0
        assert daemon.should_stop is True
        assert "teardown" in daemon.events
        entries = [json.loads(l) for l in log_path.read_text(encoding="utf-8").splitlines()]
        assert any(e["stage"] == "shutdown" for e in entries)


def test_send_alert_delegates_to_task_manager(tmp_path: Path):
    task = SampleWorkerTask(
        name="警報測試",
        task_id="t_alert",
        log_path=tmp_path / "alert.log",
        install_signals=False,
        mirror_stdout=False,
    )
    with patch("task_manager.send_task_alert", return_value={"ios": True, "telegram": True}) as mock_alert:
        res = task.send_alert("🚨 測試警報", "異常發生", channels="ios,telegram")
    assert res == {"ios": True, "telegram": True}
    mock_alert.assert_called_once_with(title="🚨 測試警報", message="異常發生", channels="ios,telegram")
