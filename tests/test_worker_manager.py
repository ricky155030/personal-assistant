import json
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))


def test_resident_worker_lifecycle_idle_reap_and_manual_close(tmp_path, monkeypatch):
    import main as app_main
    from worker_manager import ResidentAcpWorker, WorkerManager

    monkeypatch.setattr(app_main.settings, "DATA_DIR", tmp_path)
    wm = WorkerManager(idle_timeout_seconds=60)

    w = ResidentAcpWorker(
        worker_id="w-research-1",
        cwd=str(tmp_path),
        engine="agy",
        worker_role="research",
        origin="main_brain",
        name="研究測試",
        task_title="探索架構",
        task_prompt="分析模組相依",
        idle_timeout_seconds=60,
    )
    w.session_id = "sess-abc-123"
    w.session_alive = True
    w._append_log("🔧 Read: worker_manager.py")
    w._append_log("✅ 完成分析")
    w.summary = "已完成架構分析"
    w.artifacts = ["docs/analysis.md"]
    w.mark_idle()

    with wm._lock:
        wm._workers[w.worker_id] = w

    app_main._upsert_pending_action(
        agent=w.worker_id,
        title=w.name,
        question="✅ 任務完成，Worker 長駐待命中",
        status="idle",
        task_prompt=w.task_prompt,
        task_title=w.task_title,
        summary=w.summary,
        worker_role="research",
        origin="main_brain",
        engine="agy",
        session_alive=True,
        idle_expires_at=w.idle_expires_at,
        artifacts=w.artifacts,
    )

    # 1. list_workers & get_worker_log
    listed = wm.list_workers()
    assert len(listed) == 1
    assert listed[0]["worker_role"] == "research"
    assert listed[0]["session_alive"] is True
    assert listed[0]["status"] == "idle"

    log_data = wm.get_worker_log(w.worker_id, lines=10)
    assert log_data["found"] is True
    assert "Read: worker_manager.py" in log_data["terminal"]
    assert log_data["is_live"] is True

    # 2. idle reaper triggers after deadline
    reaped = wm.reap_idle_workers(now_ts=time.time() + 120)
    assert reaped == ["w-research-1"]
    assert w.session_alive is False
    assert w.status == "closed"
    assert w.close_reason == "idle_timeout"

    # 3. archived in history with summary, artifacts, and close_reason
    pending_after = app_main._load_pending_actions()
    history_after = app_main._load_herdr_history()
    assert len(pending_after) == 0
    assert len(history_after) == 1
    assert history_after[0]["close_reason"] == "idle_timeout"
    assert history_after[0]["summary"] == "已完成架構分析"
    assert history_after[0]["artifacts"] == ["docs/analysis.md"]
    assert history_after[0]["session_alive"] is False


def test_workers_api_endpoints_spawn_log_and_close(tmp_path, monkeypatch):
    import main as app_main
    from worker_manager import worker_manager

    monkeypatch.setattr(app_main.settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(app_main.settings, "API_KEY", "")

    with worker_manager._lock:
        worker_manager._workers.clear()

    def _fake_lifecycle(worker, initial_prompt, batch_id=None, batch_total=None):
        worker.session_id = "sess-test-999"
        worker.session_alive = True
        worker._append_log("🔧 Bash: pytest")
        worker._append_log("✅ 測試通過")
        worker.summary = "已產出報告"
        worker.artifacts = ["reports/out.md"]
        worker.mark_idle()
        worker_manager._sync_action_queue(
            worker,
            status="idle",
            question_text="✅ 任務完成",
            summary=worker.summary,
        )

    client = TestClient(app_main.app)

    with patch.object(worker_manager, "_run_worker_lifecycle", side_effect=_fake_lifecycle), \
         patch("scripts.herdr_coordinator.refine_task_requirement_for_action_queue", return_value={"task_title": "探索報告", "task_summary": "整理報告"}):
        resp = client.post("/api/workers/spawn", json={
            "cwd": str(tmp_path),
            "prompt": "研究測試架構",
            "worker_role": "research",
            "origin": "main_brain",
            "engine": "agy",
        })
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"
        wid = data["worker_id"]
        assert wid

        # Wait briefly for background thread
        time.sleep(0.2)

        # GET /api/workers
        w_list = client.get("/api/workers").json()
        assert w_list["count"] >= 1
        found = next(x for x in w_list["workers"] if x["id"] == wid)
        assert found["worker_role"] == "research"
        assert found["engine"] == "agy"

        # GET /api/workers/{id}/log
        log_resp = client.get(f"/api/workers/{wid}/log?lines=50")
        assert log_resp.status_code == 200
        assert "Bash: pytest" in log_resp.json()["terminal"]

        # POST /api/workers/{id}/close
        close_resp = client.post(f"/api/workers/{wid}/close")
        assert close_resp.status_code == 200
        close_data = close_resp.json()
        assert close_data["closed"] is True
        assert close_data["close_reason"] == "manual_close"
        assert any(h.get("agent") == wid and h.get("close_reason") == "manual_close" for h in close_data["history"])

        # Default origin should be 'api' (not 'ios') when omitted
        resp_default_origin = client.post("/api/workers/spawn", json={
            "cwd": str(tmp_path),
            "prompt": "檢查預設來源標記",
        })
        assert resp_default_origin.status_code == 200
        wid2 = resp_default_origin.json()["worker_id"]
        w_list2 = client.get("/api/workers").json()["workers"]
        found2 = next(x for x in w_list2 if x["id"] == wid2)
        assert found2["origin"] == "api"
        client.post(f"/api/workers/{wid2}/close")

def test_run_worker_lifecycle_qa_merge_and_report_params(tmp_path, monkeypatch):
    """驗證 _run_worker_lifecycle 正確傳遞 git_evidence 與 trigger_brain_completion_report 參數"""
    import main as app_main
    from worker_manager import ResidentAcpWorker, WorkerManager

    monkeypatch.setattr(app_main.settings, "DATA_DIR", tmp_path)
    wm = WorkerManager(idle_timeout_seconds=60)

    w = ResidentAcpWorker(
        worker_id="backlog-test01",
        cwd=str(tmp_path),
        orig_cwd=str(tmp_path),
        repo_cwd=str(tmp_path),
        worktree_branch="feat/test-branch",
        engine="omp",
        worker_role="backlog",
        origin="main_brain",
        name="測試任務",
        task_title="測試任務",
        task_prompt="實作功能",
        criteria="通過測試",
        auto_review=True,
    )

    captured = {}

    def _fake_review(**kwargs):
        captured["review"] = kwargs
        return {"verdict": "PASS", "feedback": "", "summary": "OK"}

    def _fake_merge(**kwargs):
        captured["merge"] = kwargs
        return {"success": True, "head_commit": "abcdef123456"}

    def _fake_report(**kwargs):
        captured["report"] = kwargs
        return True

    with patch.object(w, "start", return_value="sess-1"), \
         patch.object(w, "run_prompt", return_value={"reply": "已完成全部實作與驗證", "tool_calls": ["edit"]}), \
         patch("scripts.herdr_coordinator.collect_workspace_evidence", return_value="diff evidence"), \
         patch("scripts.herdr_coordinator.review_worker_output", side_effect=_fake_review), \
         patch("scripts.herdr_coordinator.merge_and_cleanup_worktree", side_effect=_fake_merge), \
         patch("scripts.herdr_coordinator.trigger_brain_completion_report", side_effect=_fake_report):
        wm._run_worker_lifecycle(w, "實作功能")

    assert captured["review"]["git_evidence"] == "diff evidence"
    assert "workspace_evidence" not in captured["review"]
    assert captured["merge"]["branch_name"] == "feat/test-branch"
    assert captured["report"]["display_title"] == "測試任務"
    assert captured["report"]["worker_output"]
    assert w.status == "idle"
    assert "commit:abcdef1234" in w.artifacts


def test_backlog_id_propagation_across_worker_api_queue_and_cli(tmp_path, monkeypatch):
    """驗證 backlog_id 貫穿 ResidentAcpWorker、spawn_worker、/api/workers/spawn、Action Queue、worker_cli 與 dispatch_prompt"""
    import backlog_store
    import main as app_main
    from scripts import worker_cli
    from worker_manager import ResidentAcpWorker, worker_manager

    monkeypatch.setattr(app_main.settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(app_main.settings, "API_KEY", "")
    monkeypatch.setattr(backlog_store, "DEFAULT_BACKLOG_DB_PATH", tmp_path / "backlog.db")

    # 1. ResidentAcpWorker.to_dict preserves backlog_id
    direct_worker = ResidentAcpWorker(
        worker_id="w-direct-blk",
        cwd=str(tmp_path),
        backlog_id="  blk-direct-01  ",
    )
    assert direct_worker.backlog_id == "blk-direct-01"
    assert direct_worker.to_dict()["backlog_id"] == "blk-direct-01"

    # 2. /api/workers/spawn propagates backlog_id to worker, /api/workers and pending_actions
    with worker_manager._lock:
        worker_manager._workers.clear()

    def _fake_lifecycle(worker, initial_prompt, batch_id=None, batch_total=None):
        worker.session_id = "sess-blk-1"
        worker.session_alive = True
        worker.mark_idle()
        worker_manager._sync_action_queue(worker, status="idle", question_text="✅ 完成")

    client = TestClient(app_main.app)
    with patch.object(worker_manager, "_run_worker_lifecycle", side_effect=_fake_lifecycle), \
         patch("scripts.herdr_coordinator.refine_task_requirement_for_action_queue", return_value={"task_title": "串接 Backlog", "task_summary": "補上 backlog_id"}):
        resp = client.post("/api/workers/spawn", json={
            "cwd": str(tmp_path),
            "prompt": "開發 Backlog 任務",
            "worker_role": "backlog",
            "origin": "main_brain",
            "engine": "agy",
            "backlog_id": "e81919257916",
        })
        assert resp.status_code == 200
        data = resp.json()
        assert data["backlog_id"] == "e81919257916"
        wid = data["worker_id"]
        time.sleep(0.15)

        workers_list = client.get("/api/workers").json()["workers"]
        found = next(x for x in workers_list if x["id"] == wid)
        assert found["backlog_id"] == "e81919257916"

        pending = app_main._load_pending_actions()
        action = next(x for x in pending if x.get("agent") == wid)
        assert action["backlog_id"] == "e81919257916"

        client.post(f"/api/workers/{wid}/close")
        history = app_main._load_herdr_history()
        archived = next(x for x in history if x.get("agent") == wid)
        assert archived["backlog_id"] == "e81919257916"

    # 3. worker_cli.py spawn --backlog-id forwards backlog_id to /api/workers/spawn
    sent_requests = []

    def _fake_api_request(method, path, payload=None):
        sent_requests.append((method, path, payload))
        return {"status": "ok", "worker_id": "w-cli-1"}

    monkeypatch.setattr(worker_cli, "_api_request", _fake_api_request)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "worker_cli.py",
            "spawn",
            "--cwd",
            str(tmp_path),
            "--prompt",
            "執行測試",
            "--role",
            "backlog",
            "--backlog-id",
            "blk-cli-99",
        ],
    )
    worker_cli.main()
    assert len(sent_requests) == 1
    assert sent_requests[0][0] == "POST"
    assert sent_requests[0][1] == "/api/workers/spawn"
    assert sent_requests[0][2]["backlog_id"] == "blk-cli-99"

    # 4. POST /api/backlog/{item_id}/dispatch emits --backlog-id in dispatch_prompt
    created = backlog_store.add_backlog_item(
        title="自動結案測試提案",
        project="personal-assistant",
        context="規格內容",
    )
    disp_resp = client.post(f"/api/backlog/{created['id']}/dispatch")
    assert disp_resp.status_code == 200
    assert f"--backlog-id {created['id']}" in disp_resp.json()["dispatch_prompt"]


def test_run_worker_lifecycle_auto_closes_backlog_on_qa_pass_and_merge(tmp_path, monkeypatch):
    """驗證品管審查 PASS 且 Worktree 合流成功後，自動將對應 Backlog 標記為 completed 並寫入日誌與 summary"""
    import backlog_store
    import main as app_main
    from worker_manager import ResidentAcpWorker, WorkerManager

    db_path = tmp_path / "backlog.db"
    monkeypatch.setattr(app_main.settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(backlog_store, "DEFAULT_BACKLOG_DB_PATH", db_path)

    created = backlog_store.add_backlog_item(
        title="打通 Worker 自動結案",
        project="personal-assistant",
        context="測試規格",
    )
    backlog_store.update_backlog_item(created["id"], status="ready")

    wm = WorkerManager(idle_timeout_seconds=60)
    w = ResidentAcpWorker(
        worker_id="backlog-pass-01",
        cwd=str(tmp_path),
        orig_cwd=str(tmp_path),
        repo_cwd=str(tmp_path),
        worktree_branch="feat/backlog-pass",
        backlog_id=created["id"],
        engine="omp",
        worker_role="backlog",
        origin="main_brain",
        name="自動結案測試",
        task_title="打通 Worker 自動結案",
        task_prompt="實作自動結案",
        criteria="全量 pytest 通過",
        auto_review=True,
    )

    captured_report = {}

    def _fake_report(**kwargs):
        captured_report.update(kwargs)
        return True

    with patch.object(w, "start", return_value="sess-pass"), \
         patch.object(w, "run_prompt", return_value={"reply": "已完成實作與全量測試", "tool_calls": ["edit", "pytest"]}), \
         patch("scripts.herdr_coordinator.collect_workspace_evidence", return_value="git diff ok"), \
         patch("scripts.herdr_coordinator.review_worker_output", return_value={"verdict": "PASS", "feedback": "", "summary": "OK"}), \
         patch("scripts.herdr_coordinator.merge_and_cleanup_worktree", return_value={"success": True, "head_commit": "feedface1234"}), \
         patch("scripts.herdr_coordinator.trigger_brain_completion_report", side_effect=_fake_report):
        wm._run_worker_lifecycle(w, "實作自動結案")

    updated_item = backlog_store.get_backlog_item(created["id"])
    assert updated_item is not None
    assert updated_item["status"] == "completed"
    assert w.status == "idle"
    assert created["id"] in w.summary
    assert "自動結案" in w.summary
    assert created["id"] in captured_report["worker_output"]
    assert any(created["id"] in line and "completed" in line for line in w.event_log)
    pending = app_main._load_pending_actions()
    action = next(x for x in pending if x.get("agent") == w.worker_id)
    assert action["backlog_id"] == created["id"]
    assert created["id"] in action["summary"]


def test_run_worker_lifecycle_auto_closes_backlog_without_worktree(tmp_path, monkeypatch):
    """驗證非 Worktree 任務正常完工後，若有 backlog_id 亦會自動結案對應 Backlog"""
    import backlog_store
    import main as app_main
    from worker_manager import ResidentAcpWorker, WorkerManager

    db_path = tmp_path / "backlog.db"
    monkeypatch.setattr(app_main.settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(backlog_store, "DEFAULT_BACKLOG_DB_PATH", db_path)

    created = backlog_store.add_backlog_item(
        title="非 Worktree 任務結案",
        project="personal-assistant",
        context="調研規格",
    )
    backlog_store.update_backlog_item(created["id"], status="ready")

    wm = WorkerManager(idle_timeout_seconds=60)
    w = ResidentAcpWorker(
        worker_id="research-pass-01",
        cwd=str(tmp_path),
        orig_cwd=str(tmp_path),
        backlog_id=created["id"],
        engine="agy",
        worker_role="research",
        origin="main_brain",
        name="調研任務",
        task_title="非 Worktree 任務結案",
        task_prompt="完成調研報告",
        auto_review=False,
    )

    with patch.object(w, "start", return_value="sess-res"), \
         patch.object(w, "run_prompt", return_value={"reply": "調研報告已完成", "tool_calls": ["read"]}), \
         patch("scripts.herdr_coordinator.trigger_brain_completion_report", return_value=True):
        wm._run_worker_lifecycle(w, "完成調研報告")

    updated_item = backlog_store.get_backlog_item(created["id"])
    assert updated_item is not None
    assert updated_item["status"] == "completed"
    assert created["id"] in w.summary
    assert any(created["id"] in line for line in w.event_log)


@pytest.mark.parametrize("failure_mode", ["qa_max_retries", "merge_conflict", "run_error", "start_error"])
def test_run_worker_lifecycle_does_not_close_backlog_on_failures(tmp_path, monkeypatch, failure_mode):
    """失敗保護：驗收打回達上限、Worktree 合併衝突或執行/啟動異常時，絕不誤標 Backlog 為 completed"""
    import backlog_store
    import main as app_main
    from worker_manager import ResidentAcpWorker, WorkerManager

    db_path = tmp_path / "backlog.db"
    monkeypatch.setattr(app_main.settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(backlog_store, "DEFAULT_BACKLOG_DB_PATH", db_path)

    created = backlog_store.add_backlog_item(
        title=f"失敗保護測試-{failure_mode}",
        project="personal-assistant",
        context="測試規格",
    )
    backlog_store.update_backlog_item(created["id"], status="ready")

    wm = WorkerManager(idle_timeout_seconds=60)
    w = ResidentAcpWorker(
        worker_id=f"backlog-fail-{failure_mode}",
        cwd=str(tmp_path),
        orig_cwd=str(tmp_path),
        repo_cwd=str(tmp_path),
        worktree_branch="feat/backlog-fail",
        backlog_id=created["id"],
        engine="omp",
        worker_role="backlog",
        origin="main_brain",
        name="失敗保護測試",
        task_title="失敗保護測試",
        task_prompt="實作功能",
        criteria="全量 pytest 通過",
        max_retries=1,
        auto_review=True,
    )

    start_kwargs = {"side_effect": RuntimeError("start boom")} if failure_mode == "start_error" else {"return_value": "sess-fail"}
    prompt_kwargs = {"side_effect": RuntimeError("run boom")} if failure_mode == "run_error" else {"return_value": {"reply": "嘗試修正完成", "tool_calls": ["edit"]}}
    review_ret = {"verdict": "REJECT", "feedback": "測試未通過", "summary": "FAIL"} if failure_mode == "qa_max_retries" else {"verdict": "PASS", "feedback": "", "summary": "OK"}
    merge_ret = {"success": False, "error": "CONFLICT in worker_manager.py"}

    with patch.object(w, "start", **start_kwargs), \
         patch.object(w, "run_prompt", **prompt_kwargs), \
         patch("scripts.herdr_coordinator.collect_workspace_evidence", return_value="diff"), \
         patch("scripts.herdr_coordinator.review_worker_output", return_value=review_ret), \
         patch("scripts.herdr_coordinator.merge_and_cleanup_worktree", return_value=merge_ret), \
         patch("scripts.herdr_coordinator.trigger_brain_completion_report", return_value=True), \
         patch("backlog_store.update_backlog_item", wraps=backlog_store.update_backlog_item) as spy_update:
        wm._run_worker_lifecycle(w, "實作功能")

    spy_update.assert_not_called()
    unchanged = backlog_store.get_backlog_item(created["id"])
    assert unchanged is not None
    assert unchanged["status"] == "ready"
    pending = app_main._load_pending_actions()
    action = next(x for x in pending if x.get("agent") == w.worker_id)
    assert action["status"] == "needs_attention"
