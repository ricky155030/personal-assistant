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
