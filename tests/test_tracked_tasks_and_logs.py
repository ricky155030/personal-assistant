from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from fastapi.testclient import TestClient

import main
import task_manager as tm
from task_manager import TaskManager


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

    mgr = tm.TaskManager(tasks_json_path=tasks_file, task_logs_dir=logs_dir)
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
    mgr = tm.TaskManager(tasks_json_path=tasks_file, task_logs_dir=logs_dir)
    with patch.object(tm, "task_manager", mgr), \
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
    mgr = tm.TaskManager(tasks_json_path=tasks_file, task_logs_dir=logs_dir)
    with patch.object(tm, "task_manager", mgr), \
         patch("main.settings.API_KEY", ""), \
         patch("task_manager.is_pid_alive", return_value=True), \
         patch.object(mgr, "_terminate_process", return_value=True):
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

    mgr = tm.TaskManager(tasks_json_path=tasks_file, task_logs_dir=logs_dir)
    client = TestClient(main.app)
    with patch.object(tm, "task_manager", mgr), \
         patch("main.settings.API_KEY", ""):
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


def _fmt_ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _write_jsonl_log(path: Path, entries: list[dict], mtime_dt: datetime | None = None) -> None:
    lines = [json.dumps(e, ensure_ascii=False) for e in entries]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if mtime_dt is not None:
        ts = mtime_dt.timestamp()
        os.utime(path, (ts, ts))


def test_completed_tasks_7d_indexing_sorting_and_category_filter(tmp_path: Path):
    tasks_json = tmp_path / "background_tasks.json"
    logs_dir = tmp_path / "task_logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    tm = TaskManager(tasks_json_path=tasks_json, task_logs_dir=logs_dir)

    now = datetime.now()
    t_worker_start = now - timedelta(days=2, minutes=5)
    t_worker_end = now - timedelta(days=2)
    t_ci_start = now - timedelta(hours=3, minutes=2)
    t_ci_end = now - timedelta(hours=3)
    t_daemon_start = now - timedelta(days=1, hours=4)
    t_daemon_end = now - timedelta(days=1, hours=3)
    t_old_start = now - timedelta(days=10, minutes=5)
    t_old_end = now - timedelta(days=10)

    # 1. 2 天前正常完成的一次性派工 (worker)
    _write_jsonl_log(
        logs_dir / "task_20261209_100000.log",
        [
            {
                "ts": _fmt_ts(t_worker_start),
                "level": "INFO",
                "stage": "spawn",
                "msg": "任務啟動: 匯出週報統計 (ID: task_20261209_100000, 目標: scripts/export_weekly.py, TTL: 30m)",
            },
            {
                "ts": _fmt_ts(t_worker_start + timedelta(seconds=10)),
                "level": "INFO",
                "stage": "done",
                "msg": "成功匯出 128 筆週報紀錄至報表目錄",
            },
            {
                "ts": _fmt_ts(t_worker_end),
                "level": "INFO",
                "stage": "wrapper_end",
                "msg": "任務結束 (Exit=0, 耗時=5m 0s)",
            },
        ],
        mtime_dt=t_worker_end,
    )

    # 2. 3 小時前正常完成的 CI 追蹤 (ci) — 應排在最前面
    _write_jsonl_log(
        logs_dir / "task_20261211_110000.log",
        [
            {
                "ts": _fmt_ts(t_ci_start),
                "level": "INFO",
                "stage": "spawn",
                "msg": "任務啟動: CI 監控 48697220026 (ID: task_20261211_110000, 目標: gh run watch 48697220026 --exit-status, TTL: 30m)",
            },
            {
                "ts": _fmt_ts(t_ci_end - timedelta(seconds=1)),
                "level": "INFO",
                "stage": "info",
                "msg": "Run Cross-Platform Tests (48697220026) completed with 'success'",
            },
            {
                "ts": _fmt_ts(t_ci_end),
                "level": "INFO",
                "stage": "wrapper_end",
                "msg": "任務結束 (Exit=0, 耗時=2m 0s)",
            },
        ],
        mtime_dt=t_ci_end,
    )

    # 3. 1 天前正常結束的常駐守護 (daemon, wrapper_end Exit=0)
    _write_jsonl_log(
        logs_dir / "task_20261210_080000.log",
        [
            {
                "ts": _fmt_ts(t_daemon_start),
                "level": "INFO",
                "stage": "spawn",
                "msg": "任務啟動: Zigbee 橋接器守護巡檢 (ID: task_20261210_080000, 目標: scripts/zigbee_watchdog.py, TTL: 0m)",
            },
            {
                "ts": _fmt_ts(t_daemon_end - timedelta(seconds=2)),
                "level": "INFO",
                "stage": "shutdown",
                "msg": "常駐任務已安全結束：Zigbee 橋接器守護巡檢",
            },
            {
                "ts": _fmt_ts(t_daemon_end),
                "level": "INFO",
                "stage": "wrapper_end",
                "msg": "任務結束 (Exit=0, 耗時=1h 0m)",
            },
        ],
        mtime_dt=t_daemon_end,
    )

    # 4. 尚未結束的常駐任務 (ttl=0 且無 wrapper_end) — 必須排除
    _write_jsonl_log(
        logs_dir / "task_20261211_070000.log",
        [
            {
                "ts": _fmt_ts(now - timedelta(hours=5)),
                "level": "INFO",
                "stage": "spawn",
                "msg": "任務啟動: HA智慧離家巡檢守護者 (ID: task_20261211_070000, 目標: scripts/ha_smart_patrol.py, TTL: 0m)",
            },
            {
                "ts": _fmt_ts(now - timedelta(minutes=1)),
                "level": "HEARTBEAT",
                "stage": "patrol",
                "msg": "第 10 輪巡檢心跳",
                "heartbeat": True,
            },
        ],
        mtime_dt=now - timedelta(minutes=1),
    )

    # 5. 超過 7 天（10 天前）的已完成任務 — 必須排除
    _write_jsonl_log(
        logs_dir / "task_20261201_090000.log",
        [
            {
                "ts": _fmt_ts(t_old_start),
                "level": "INFO",
                "stage": "spawn",
                "msg": "任務啟動: 舊資料歸檔 (ID: task_20261201_090000, 目標: scripts/archive_old.py, TTL: 30m)",
            },
            {
                "ts": _fmt_ts(t_old_end),
                "level": "INFO",
                "stage": "wrapper_end",
                "msg": "任務結束 (Exit=0, 耗時=5m)",
            },
        ],
        mtime_dt=t_old_end,
    )

    # 6. 異常結束任務 (Exit=1) — 必須排除
    _write_jsonl_log(
        logs_dir / "task_20261211_090000.log",
        [
            {
                "ts": _fmt_ts(now - timedelta(hours=4)),
                "level": "INFO",
                "stage": "spawn",
                "msg": "任務啟動: 失敗測試腳本 (ID: task_20261211_090000, 目標: scripts/fail.py, TTL: 30m)",
            },
            {
                "ts": _fmt_ts(now - timedelta(hours=3, minutes=59)),
                "level": "ERROR",
                "stage": "wrapper_end",
                "msg": "任務結束 (Exit=1, 耗時=1m)",
            },
        ],
        mtime_dt=now - timedelta(hours=3, minutes=59),
    )

    # 7. background_tasks.json 中標記 RUNNING 的任務 — 必須排除
    _write_jsonl_log(
        logs_dir / "task_20261211_120000.log",
        [
            {
                "ts": _fmt_ts(now - timedelta(minutes=10)),
                "level": "INFO",
                "stage": "spawn",
                "msg": "任務啟動: 執行中任務 (ID: task_20261211_120000, 目標: scripts/running_job.py, TTL: 30m)",
            }
        ],
        mtime_dt=now - timedelta(minutes=1),
    )
    tasks_json.write_text(
        json.dumps(
            [
                {
                    "task_id": "task_20261211_120000",
                    "pid": os.getpid(),
                    "name": "執行中任務",
                    "script": "scripts/running_job.py",
                    "status": "RUNNING",
                    "category": "worker",
                    "started_at": _fmt_ts(now - timedelta(minutes=10)),
                    "ttl_minutes": 30,
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    all_completed = tm.list_completed_tasks(days=7)
    assert [item["task_id"] for item in all_completed] == [
        "task_20261211_110000",
        "task_20261210_080000",
        "task_20261209_100000",
    ]
    assert all_completed[0]["category"] == "ci"
    assert all_completed[0]["status"] == "COMPLETED"
    assert "48697220026" in all_completed[0]["summary"]
    assert all_completed[2]["category"] == "worker"
    assert "128 筆週報紀錄" in all_completed[2]["summary"]

    # 分類白名單過濾
    worker_only = tm.list_completed_tasks(days=7, categories=["worker"])
    assert [item["task_id"] for item in worker_only] == ["task_20261209_100000"]

    worker_and_ci = tm.list_completed_tasks(days=7, categories="worker,ci")
    assert [item["task_id"] for item in worker_and_ci] == [
        "task_20261211_110000",
        "task_20261209_100000",
    ]

    assert tm.list_completed_tasks(days=7, categories=[]) == []

    # 驗證 GET /api/tasks/tracked 端點回傳結構與分類篩選
    client = TestClient(main.app)
    with patch("task_manager.task_manager", tm), patch.object(
        main.settings, "API_KEY", "test-secret-key"
    ), patch.object(main, "_list_browser_sessions", return_value=[]):
        headers = {"X-Agent-Key": "test-secret-key"}
        res_all = client.get("/api/tasks/tracked", headers=headers)
        assert res_all.status_code == 200
        body_all = res_all.json()
        assert len(body_all["running"]) == 1
        assert body_all["running"][0]["task_id"] == "task_20261211_120000"
        assert [x["task_id"] for x in body_all["completed"]] == [
            "task_20261211_110000",
            "task_20261210_080000",
            "task_20261209_100000",
        ]

        res_filtered = client.get("/api/tasks/tracked?categories=worker", headers=headers)
        assert res_filtered.status_code == 200
        body_filtered = res_filtered.json()
        assert [x["task_id"] for x in body_filtered["completed"]] == ["task_20261209_100000"]


def test_background_task_citation_injection_and_chat_endpoint(tmp_path: Path):
    tasks_json = tmp_path / "background_tasks.json"
    logs_dir = tmp_path / "task_logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    tm = TaskManager(tasks_json_path=tasks_json, task_logs_dir=logs_dir)

    now = datetime.now()
    start_ts = _fmt_ts(now - timedelta(minutes=8))
    end_ts = _fmt_ts(now - timedelta(minutes=2))

    _write_jsonl_log(
        logs_dir / "task_20261211_140000.log",
        [
            {
                "ts": start_ts,
                "level": "INFO",
                "stage": "spawn",
                "msg": "任務啟動: 同步行事曆與待辦清單 (ID: task_20261211_140000, 目標: scripts/sync_calendar.py, TTL: 30m)",
            },
            {
                "ts": _fmt_ts(now - timedelta(minutes=5)),
                "level": "HEARTBEAT",
                "stage": "sync",
                "msg": "第 1 輪同步心跳",
                "heartbeat": True,
            },
            {
                "ts": _fmt_ts(now - timedelta(minutes=3)),
                "level": "INFO",
                "stage": "done",
                "msg": "共寫入 4 筆待辦事項，略過 1 筆重複項目",
            },
            {
                "ts": end_ts,
                "level": "INFO",
                "stage": "wrapper_end",
                "msg": "任務結束 (Exit=0, 耗時=6m 0s)",
            },
        ],
        mtime_dt=now - timedelta(minutes=2),
    )
    tasks_json.write_text("[]", encoding="utf-8")

    captured_queries: list[str] = []

    def fake_process(query, client=None, media=None):
        captured_queries.append(query)
        return "已檢查該背景任務日誌", []

    def fake_stream(query, client=None, media=None, level=None):
        captured_queries.append(query)
        yield "text", "已檢查該背景任務日誌"
        return {"response": "已檢查該背景任務日誌", "clean_reply": "已檢查該背景任務日誌"}

    client = TestClient(main.app)
    with patch("task_manager.task_manager", tm), patch.object(
        main.settings, "API_KEY", "test-secret-key"
    ), patch.object(main.personal_agent, "process", side_effect=fake_process), patch.object(
        main.personal_agent, "stream", side_effect=fake_stream
    ), patch.object(
        main, "send_formatted_telegram_reply"
    ), patch.object(
        main, "_notify_app_unread_reply", return_value=False
    ):
        raw_prompt = "[引用任務 #task_20261211_140000] 幫我確認略過的那筆原因"
        enriched = main._inject_background_task_citations(raw_prompt)
        assert "【系統自動補齊背景任務完整脈絡】" in enriched
        assert "task_20261211_140000" in enriched
        assert "同步行事曆與待辦清單" in enriched
        assert "COMPLETED" in enriched
        assert "共寫入 4 筆待辦事項，略過 1 筆重複項目" in enriched
        assert "第 1 輪同步心跳" not in enriched

        # 冪等性檢查與歷史紀錄清理檢查
        assert main._inject_background_task_citations(enriched) == enriched
        assert main._clean_history_query(enriched) == raw_prompt

        res = client.post(
            "/api/chat",
            json={"query": raw_prompt, "client": "ios-voice", "mode": "sync"},
            headers={"X-Agent-Key": "test-secret-key"},
        )
        assert res.status_code == 200
        assert len(captured_queries) == 1
        assert "【系統自動補齊背景任務完整脈絡】" in captured_queries[0]
        assert "共寫入 4 筆待辦事項" in captured_queries[0]

        # 驗證 POST /api/voice-chat/stream 正常串流輸出且不會因 existing_reports 遺失拋出 NameError
        stream_events: list[dict] = []
        with client.stream(
            "POST",
            "/api/voice-chat/stream",
            json={
                "query": raw_prompt,
                "client": "ios-voice",
                "enable_tts": False,
            },
            headers={"X-Agent-Key": "test-secret-key"},
        ) as stream_res:
            assert stream_res.status_code == 200
            for line in stream_res.iter_lines():
                if line.startswith("data: "):
                    stream_events.append(json.loads(line[6:]))

        error_events = [ev for ev in stream_events if ev.get("type") == "error"]
        assert error_events == []
        done_events = [ev for ev in stream_events if ev.get("type") == "done"]
        assert len(done_events) == 1
        assert "已檢查該背景任務日誌" in done_events[0]["full_reply"]
        assert len(captured_queries) == 2
        assert "【系統自動補齊背景任務完整脈絡】" in captured_queries[1]
