import json
import os
import time
from unittest.mock import patch

from fastapi.testclient import TestClient

import main
import task_manager as tm


def test_list_tasks_records_only_failed_tasks_and_truncates_oversized_logs(tmp_path):
    tasks_file = tmp_path / "background_tasks.json"
    logs_dir = tmp_path / "task_logs"
    logs_dir.mkdir(parents=True)

    # 1. 建立正常與失敗任務記錄
    tasks_file.write_text(
        json.dumps([
            {
                "task_id": "task_ok",
                "pid": 999991,
                "name": "OK Task",
                "status": "COMPLETED",
                "started_at": "2026-11-15 20:00:00",
                "log_file": "data/task_logs/task_ok.log",
            },
            {
                "task_id": "task_fail",
                "pid": 999992,
                "name": "Fail Task",
                "status": "HEARTBEAT_TIMEOUT",
                "started_at": "2026-11-15 20:05:00",
                "log_file": "data/task_logs/task_fail.log",
            },
        ]),
        encoding="utf-8",
    )

    # 2. 建立超大 log 檔案與過期 (>30天) log 檔案
    big_log = logs_dir / "task_fail.log"
    big_log.write_text(("log line payload 1234567890\n" * 50000), encoding="utf-8")
    old_log = logs_dir / "task_ancient.log"
    old_log.write_text("very old log\n", encoding="utf-8")
    old_mtime = time.time() - (35 * 86400)
    os.utime(old_log, (old_mtime, old_mtime))

    mgr = tm.TaskManager()
    with patch.object(tm, "TASKS_JSON_PATH", tasks_file), \
         patch.object(tm, "TASK_LOGS_DIR", logs_dir):
        mgr.list_tasks(include_finished=True)
        mgr._clean_old_logs(days=30, max_file_bytes=200 * 1024)
        failed = mgr.list_failed_tasks()
        log_res = mgr.get_task_log("task_fail", tail_lines=20)

    assert len(failed) == 1
    assert failed[0]["task_id"] == "task_fail"
    assert not old_log.exists()
    assert big_log.stat().st_size <= 600 * 1024
    assert log_res["exists"] is True
    assert log_res["tail_lines"] == 20


def test_tracked_tasks_and_log_endpoints(tmp_path):
    tasks_file = tmp_path / "background_tasks.json"
    logs_dir = tmp_path / "task_logs"
    logs_dir.mkdir(parents=True)
    tasks_file.write_text("[]", encoding="utf-8")
    (tmp_path / "failed_tasks.json").write_text(
        json.dumps([{"task_id": "task_err_1", "name": "Err 1", "status": "FAILED", "started_at": "2026-11-15 21:00:00"}]),
        encoding="utf-8",
    )
    (logs_dir / "task_err_1.log").write_text("line1\nERROR boom\n", encoding="utf-8")

    client = TestClient(main.app)
    with patch.object(tm, "TASKS_JSON_PATH", tasks_file), \
         patch.object(tm, "TASK_LOGS_DIR", logs_dir), \
         patch("main.settings.API_KEY", ""):
        resp = client.get("/api/tasks/tracked")
        assert resp.status_code == 200
        body = resp.json()
        assert body["running"] == []
        assert len(body["failed"]) == 1
        assert body["failed"][0]["task_id"] == "task_err_1"

        log_resp = client.get("/api/tasks/task_err_1/log?tail=50")
        assert log_resp.status_code == 200
        assert "ERROR boom" in log_resp.json()["content"]

        bad_resp = client.get("/api/tasks/missing_task/log")
        assert bad_resp.status_code == 404



def test_jsonl_log_parsing_and_kill_endpoint(tmp_path):
    tasks_file = tmp_path / "background_tasks.json"
    logs_dir = tmp_path / "task_logs"
    logs_dir.mkdir(parents=True)
    tasks_file.write_text(
        json.dumps([
            {
                "task_id": "task_jsonl_1",
                "pid": 999993,
                "name": "Zigbee 橋接器守護巡檢",
                "script": "scripts/zigbee_watchdog.py",
                "status": "RUNNING",
                "category": "daemon",
                "progress": 42.5,
                "last_stage": "patrol:healthy",
                "last_heartbeat_at": "2026-12-08 06:30:00",
                "started_at": "2026-12-08 06:00:00",
                "ttl_minutes": 0,
            }
        ]),
        encoding="utf-8",
    )
    (logs_dir / "task_jsonl_1.log").write_text(
        '{"ts":"2026-12-08 06:30:00","level":"INFO","stage":"patrol:healthy","msg":"ok","progress":42.5}\n'
        "plain legacy line\n",
        encoding="utf-8",
    )

    client = TestClient(main.app)
    with patch.object(tm, "TASKS_JSON_PATH", tasks_file), \
         patch.object(tm, "TASK_LOGS_DIR", logs_dir), \
         patch("main.settings.API_KEY", ""), \
         patch("task_manager.is_pid_alive", return_value=True), \
         patch.object(tm.task_manager, "_terminate_process", return_value=True):
        resp = client.get("/api/tasks/tracked")
        assert resp.status_code == 200
        running = resp.json()["running"]
        assert len(running) == 1
        assert running[0]["category"] == "daemon"
        assert running[0]["progress"] == 42.5
        assert running[0]["last_stage"] == "patrol:healthy"

        log_resp = client.get("/api/tasks/task_jsonl_1/log?tail=50")
        assert log_resp.status_code == 200
        log_data = log_resp.json()
        assert log_data["is_jsonl"] is True
        assert len(log_data["entries"]) == 2
        assert log_data["entries"][0]["stage"] == "patrol:healthy"
        assert log_data["entries"][1]["is_json"] is False
        assert log_data["entries"][1]["raw"] == "plain legacy line"

        kill_resp = client.post("/api/tasks/task_jsonl_1/kill")
        assert kill_resp.status_code == 200
        assert kill_resp.json()["success"] is True

        bad_kill = client.post("/api/tasks/..%2Fetc/kill")
        assert bad_kill.status_code in (400, 404)

def test_infer_history_source_recognizes_both_task_prefixes():
    assert main._infer_history_source("", ["task_report (task:123)"]) == "background_report"
    assert main._infer_history_source("", ["task_manager (task_123)", "status=成功完成"]) == "background_report"
    assert main._infer_history_source("", ["herdr_coordinator (w16:p1)"]) == "background_report"


def test_delete_and_clear_failed_tasks_prevent_resurrection(tmp_path):
    tasks_file = tmp_path / "background_tasks.json"
    logs_dir = tmp_path / "task_logs"
    logs_dir.mkdir(parents=True)

    tasks_file.write_text(
        json.dumps([
            {
                "task_id": "task_fail_1",
                "pid": 999981,
                "name": "Fail One",
                "status": "FAILED",
                "exit_code": 1,
                "started_at": "2026-12-08 10:00:00",
                "log_file": "data/task_logs/task_fail_1.log",
            },
            {
                "task_id": "task_fail_2",
                "pid": 999982,
                "name": "Fail Two",
                "status": "TTL_EXPIRED",
                "started_at": "2026-12-08 10:05:00",
                "log_file": "data/task_logs/task_fail_2.log",
            },
        ]),
        encoding="utf-8",
    )
    # 模擬一筆已從 background_tasks.json 修剪掉、僅留存在 failed_tasks.json 的歷史失敗紀錄
    failed_file = tmp_path / "failed_tasks.json"
    failed_file.write_text(
        json.dumps([
            {
                "task_id": "task_pruned_old",
                "name": "Pruned Old Fail",
                "status": "FAILED",
                "started_at": "2026-12-01 09:00:00",
            }
        ]),
        encoding="utf-8",
    )

    mgr = tm.TaskManager()
    client = TestClient(main.app)
    with patch.object(tm, "TASKS_JSON_PATH", tasks_file), \
         patch.object(tm, "TASK_LOGS_DIR", logs_dir), \
         patch.object(tm, "task_manager", mgr), \
         patch("main.settings.API_KEY", ""):
        # 1. 首次掃描歸檔 task_fail_1 與 task_fail_2，連同既有 task_pruned_old 共 3 筆
        mgr.list_tasks(include_finished=True)
        assert len(mgr.list_failed_tasks()) == 3

        # 2. 非法 task_id 攔截
        bad_del = client.delete("/api/tasks/failed/..%2Fsecret")
        assert bad_del.status_code in (400, 404)

        # 3. 單筆刪除已修剪的歷史失敗紀錄（不應建立第三份忽略檔，且不影響 background_tasks.json）
        del_pruned = client.delete("/api/tasks/failed/task_pruned_old")
        assert del_pruned.status_code == 200
        assert del_pruned.json() == {"ok": True, "deleted": True}
        assert list(tmp_path.glob("*.json")) and len(list(tmp_path.glob("*.json"))) == 2

        # 4. 單筆刪除仍在 background_tasks.json 中的失敗任務
        del_one = client.delete("/api/tasks/failed/task_fail_1")
        assert del_one.status_code == 200
        assert del_one.json() == {"ok": True, "deleted": True}

        # 5. 不存在 ID 冪等刪除
        del_again = client.delete("/api/tasks/failed/task_fail_1")
        assert del_again.status_code == 200
        assert del_again.json() == {"ok": True, "deleted": False}

        # 6. 再次執行 list_tasks() 与直接呼叫 _record_failed_tasks()，task_fail_1 不得復活
        mgr.list_tasks(include_finished=True)
        saved_tasks = json.loads(tasks_file.read_text(encoding="utf-8"))
        t1_record = next(t for t in saved_tasks if t["task_id"] == "task_fail_1")
        assert t1_record.get("dismissed_failed") is True
        mgr._record_failed_tasks(saved_tasks)
        remaining_ids = [t["task_id"] for t in mgr.list_failed_tasks()]
        assert remaining_ids == ["task_fail_2"]

        # 7. 批次清空所有失敗紀錄
        clear_resp = client.delete("/api/tasks/failed")
        assert clear_resp.status_code == 200
        assert clear_resp.json() == {"ok": True, "deleted_count": 1}
        assert mgr.list_failed_tasks() == []

        # 8. 清空後再次輪詢 list_tasks()，task_fail_2 亦不得復活
        mgr.list_tasks(include_finished=True)
        assert mgr.list_failed_tasks() == []
