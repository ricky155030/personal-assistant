import json
import re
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


def _init_git_repo_with_commit(
    repo_dir: Path,
    files: dict[str, str],
    commit_message: str,
    executable_package_script: bool = True,
) -> str:
    """Create a minimal git repo with a commit containing `files` and return HEAD SHA."""
    import subprocess

    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=str(repo_dir), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test Bot"], cwd=str(repo_dir), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo_dir), check=True, capture_output=True)

    # Initial base commit so HEAD~1 exists
    readme = repo_dir / "README.md"
    readme.write_text("# Demo Repo\n", encoding="utf-8")
    if executable_package_script is not None:
        pkg = repo_dir / "package_ios.sh"
        pkg.write_text("#!/bin/bash\necho ok\n", encoding="utf-8")
        pkg.chmod(0o755 if executable_package_script else 0o644)
    subprocess.run(["git", "add", "-A"], cwd=str(repo_dir), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "chore: initial commit"], cwd=str(repo_dir), check=True, capture_output=True)

    for rel_path, content in files.items():
        target = repo_dir / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    subprocess.run(["git", "add", "-A"], cwd=str(repo_dir), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", commit_message], cwd=str(repo_dir), check=True, capture_output=True)
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=str(repo_dir),
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return sha


@pytest.mark.parametrize(
    "commit_msg,expected_bump",
    [
        ("feat(ios): add live voice waveform view", "minor"),
        ("fix(ios): resolve audio recorder crash", "patch"),
        ("refactor(ios): simplify sheet title layout", "patch"),
    ],
)
def test_run_worker_lifecycle_auto_schedules_ios_package_on_ios_code_merge(
    tmp_path,
    monkeypatch,
    commit_msg,
    expected_bump,
):
    """合流含 ios/ 程式碼異動且具可執行 package_ios.sh 時，依 commit 類型自動排程背景打包並標註 summary/event_log"""
    import main as app_main
    from worker_manager import ResidentAcpWorker, WorkerManager

    data_dir = tmp_path / "data"
    repo_dir = tmp_path / "repo"
    monkeypatch.setattr(app_main.settings, "DATA_DIR", data_dir)

    head_sha = _init_git_repo_with_commit(
        repo_dir,
        files={"ios/MacMiniAssistant/Views/WaveformView.swift": "import SwiftUI\nstruct WaveformView: View { var body: some View { EmptyView() } }\n"},
        commit_message=commit_msg,
        executable_package_script=True,
    )

    wm = WorkerManager(idle_timeout_seconds=60)
    w = ResidentAcpWorker(
        worker_id="backlog-ios-01",
        cwd=str(tmp_path / "wt"),
        orig_cwd=str(repo_dir),
        repo_cwd=str(repo_dir),
        worktree_branch="feat/ios-waveform",
        engine="omp",
        worker_role="backlog",
        origin="main_brain",
        name="iOS 功能更新",
        task_title="新增語音波形顯示元件",
        task_prompt="實作 iOS 波形元件",
        criteria="編譯通過",
        auto_review=True,
    )

    spawn_calls = []
    captured_report = {}

    def _fake_spawn_cmd(**kwargs):
        spawn_calls.append(kwargs)
        return {"success": True, "task_id": "task_ios_pkg_001", "pid": 43210}

    with patch.object(w, "start", return_value="sess-ios"), \
         patch.object(w, "run_prompt", return_value={"reply": "已完成 iOS 元件開發與本機預檢", "tool_calls": ["edit"]}), \
         patch("scripts.herdr_coordinator.collect_workspace_evidence", return_value="ios diff"), \
         patch("scripts.herdr_coordinator.review_worker_output", return_value={"verdict": "PASS", "feedback": "", "summary": "OK"}), \
         patch("scripts.herdr_coordinator.merge_and_cleanup_worktree", return_value={"success": True, "head_commit": head_sha}), \
         patch("scripts.herdr_coordinator.trigger_brain_completion_report", side_effect=lambda **kw: captured_report.update(kw) or True), \
         patch("task_manager.TaskManager.spawn_cmd", side_effect=_fake_spawn_cmd):
        wm._run_worker_lifecycle(w, "實作 iOS 波形元件")

    assert len(spawn_calls) == 1
    call = spawn_calls[0]
    assert call["cwd"] == str(repo_dir.resolve())
    assert call["cmd"].startswith(f"./package_ios.sh --bump {expected_bump} ")
    assert "新增語音波形顯示元件" in call["cmd"]
    assert call["notify"] == "ios"
    assert call["sync_memory"] is True

    assert w.status == "idle"
    assert "已自動排程 iOS 正式打包" in w.summary
    assert f"--bump {expected_bump}" in w.summary
    assert "已自動排程 iOS 正式打包" in captured_report["worker_output"]
    assert any("已自動排程 iOS 正式打包" in line for line in w.event_log)
    assert "ios_package:task_ios_pkg_001" in w.artifacts


@pytest.mark.parametrize(
    "case_name,files,commit_msg,exec_script",
    [
        (
            "pure_python",
            {"worker_manager.py": "# python change\n", "tests/test_demo.py": "def test_ok(): assert True\n"},
            "feat(worker): update python module",
            True,
        ),
        (
            "ios_release_only_files",
            {
                "ios/apps.json": '{"apps": []}\n',
                "ios/project.yml": 'MARKETING_VERSION: "1.0.1"\n',
                "ios/MacMiniAssistant/Info.plist": "<plist/>\n",
                "ios/MacMiniAssistantWidget/Info.plist": "<plist/>\n",
                "ios/MacMiniAssistantShare/Info.plist": "<plist/>\n",
            },
            "chore(ios): release v1.0.1 (Build 10)",
            True,
        ),
        (
            "non_executable_package_script",
            {"ios/MacMiniAssistant/Views/DemoView.swift": "struct DemoView {}\n"},
            "feat(ios): add demo view",
            False,
        ),
        (
            "missing_package_script",
            {"ios/MacMiniAssistant/Views/DemoView.swift": "struct DemoView {}\n"},
            "feat(ios): add demo view",
            None,
        ),
    ],
)
def test_run_worker_lifecycle_skips_ios_package_for_non_code_or_unusable_script(
    tmp_path,
    monkeypatch,
    case_name,
    files,
    commit_msg,
    exec_script,
):
    """純 Python、純 iOS 版本發布檔、缺少或不可執行 package_ios.sh 時絕不誤觸發打包"""
    import main as app_main
    from worker_manager import ResidentAcpWorker, WorkerManager

    monkeypatch.setattr(app_main.settings, "DATA_DIR", tmp_path / "data")
    repo_dir = tmp_path / f"repo_{case_name}"
    head_sha = _init_git_repo_with_commit(
        repo_dir,
        files=files,
        commit_message=commit_msg,
        executable_package_script=exec_script,
    )

    wm = WorkerManager(idle_timeout_seconds=60)
    w = ResidentAcpWorker(
        worker_id=f"backlog-skip-{case_name}",
        cwd=str(tmp_path / "wt"),
        orig_cwd=str(repo_dir),
        repo_cwd=str(repo_dir),
        worktree_branch=f"feat/{case_name}",
        engine="omp",
        worker_role="backlog",
        origin="main_brain",
        name=f"略過打包測試-{case_name}",
        task_title="略過打包測試",
        task_prompt="執行任務",
        criteria="通過測試",
        auto_review=True,
    )

    with patch.object(w, "start", return_value="sess-skip"), \
         patch.object(w, "run_prompt", return_value={"reply": "已完成", "tool_calls": ["edit"]}), \
         patch("scripts.herdr_coordinator.collect_workspace_evidence", return_value="diff"), \
         patch("scripts.herdr_coordinator.review_worker_output", return_value={"verdict": "PASS", "feedback": "", "summary": "OK"}), \
         patch("scripts.herdr_coordinator.merge_and_cleanup_worktree", return_value={"success": True, "head_commit": head_sha}), \
         patch("scripts.herdr_coordinator.trigger_brain_completion_report", return_value=True), \
         patch("task_manager.TaskManager.spawn_cmd") as spy_spawn:
        wm._run_worker_lifecycle(w, "執行任務")

    spy_spawn.assert_not_called()
    assert w.status == "idle"
    assert "已自動排程 iOS 正式打包" not in w.summary


@pytest.mark.parametrize("failure_mode", ["qa_rejected", "merge_conflict"])
def test_run_worker_lifecycle_does_not_schedule_ios_package_on_qa_fail_or_conflict(
    tmp_path,
    monkeypatch,
    failure_mode,
):
    """驗收未過或合流衝突時，即使 repo 含 ios/ 程式碼異動與 package_ios.sh 也絕不觸發打包"""
    import main as app_main
    from worker_manager import ResidentAcpWorker, WorkerManager

    monkeypatch.setattr(app_main.settings, "DATA_DIR", tmp_path / "data")
    repo_dir = tmp_path / f"repo_{failure_mode}"
    _init_git_repo_with_commit(
        repo_dir,
        files={"ios/MacMiniAssistant/Views/BrokenView.swift": "struct BrokenView {}\n"},
        commit_message="feat(ios): add broken view",
        executable_package_script=True,
    )

    wm = WorkerManager(idle_timeout_seconds=60)
    w = ResidentAcpWorker(
        worker_id=f"backlog-ios-fail-{failure_mode}",
        cwd=str(tmp_path / "wt"),
        orig_cwd=str(repo_dir),
        repo_cwd=str(repo_dir),
        worktree_branch="feat/ios-fail",
        engine="omp",
        worker_role="backlog",
        origin="main_brain",
        name="iOS 失敗保護測試",
        task_title="iOS 失敗保護測試",
        task_prompt="修改 iOS",
        criteria="編譯通過",
        max_retries=1,
        auto_review=True,
    )

    review_ret = (
        {"verdict": "REJECT", "feedback": "編譯失敗", "summary": "FAIL"}
        if failure_mode == "qa_rejected"
        else {"verdict": "PASS", "feedback": "", "summary": "OK"}
    )
    merge_ret = {"success": False, "conflict": True, "error": "CONFLICT in ios/"}

    with patch.object(w, "start", return_value="sess-fail"), \
         patch.object(w, "run_prompt", return_value={"reply": "嘗試完成", "tool_calls": ["edit"]}), \
         patch("scripts.herdr_coordinator.collect_workspace_evidence", return_value="diff"), \
         patch("scripts.herdr_coordinator.review_worker_output", return_value=review_ret), \
         patch("scripts.herdr_coordinator.merge_and_cleanup_worktree", return_value=merge_ret), \
         patch("scripts.herdr_coordinator.trigger_brain_completion_report", return_value=True), \
         patch("task_manager.TaskManager.spawn_cmd") as spy_spawn:
        wm._run_worker_lifecycle(w, "修改 iOS")

    spy_spawn.assert_not_called()
    pending = app_main._load_pending_actions()
    action = next(x for x in pending if x.get("agent") == w.worker_id)
    assert action["status"] == "needs_attention"


def test_run_worker_lifecycle_isolates_ios_package_spawn_failure(tmp_path, monkeypatch):
    """iOS 背景打包排程拋錯時必須做好異常隔離，不影響既有完工通知與 Backlog 自動結案"""
    import backlog_store
    import main as app_main
    from worker_manager import ResidentAcpWorker, WorkerManager

    data_dir = tmp_path / "data"
    repo_dir = tmp_path / "repo"
    db_path = tmp_path / "backlog.db"
    monkeypatch.setattr(app_main.settings, "DATA_DIR", data_dir)
    monkeypatch.setattr(backlog_store, "DEFAULT_BACKLOG_DB_PATH", db_path)

    created = backlog_store.add_backlog_item(
        title="iOS 打包異常隔離測試",
        project="personal-assistant",
        context="規格",
    )
    backlog_store.update_backlog_item(created["id"], status="ready")

    _init_git_repo_with_commit(
        repo_dir,
        files={"ios/MacMiniAssistant/Views/SafeView.swift": "struct SafeView {}\n"},
        commit_message="fix(ios): safe view tweak",
        executable_package_script=True,
    )

    wm = WorkerManager(idle_timeout_seconds=60)
    w = ResidentAcpWorker(
        worker_id="backlog-ios-iso-01",
        cwd=str(tmp_path / "wt"),
        orig_cwd=str(repo_dir),
        repo_cwd=str(repo_dir),
        worktree_branch="feat/ios-iso",
        backlog_id=created["id"],
        engine="omp",
        worker_role="backlog",
        origin="main_brain",
        name="iOS 異常隔離",
        task_title="iOS 打包異常隔離測試",
        task_prompt="修改 iOS 介面",
        criteria="編譯通過",
        auto_review=True,
    )

    reported = {}
    merge_res = {
        "success": True,
        "merged_commits": 1,
        "changed_files": ["ios/MacMiniAssistant/Views/SafeView.swift"],
    }

    with patch.object(w, "start", return_value="sess-iso"), \
         patch.object(w, "run_prompt", return_value={"reply": "已完成修改", "tool_calls": ["edit"]}), \
         patch("scripts.herdr_coordinator.collect_workspace_evidence", return_value="diff"), \
         patch("scripts.herdr_coordinator.review_worker_output", return_value={"verdict": "PASS", "feedback": "", "summary": "OK"}), \
         patch("scripts.herdr_coordinator.merge_and_cleanup_worktree", return_value=merge_res), \
         patch("scripts.herdr_coordinator.trigger_brain_completion_report", side_effect=lambda **kw: reported.update(kw) or True), \
         patch("task_manager.TaskManager.spawn_cmd", side_effect=RuntimeError("spawn_cmd unavailable")):
        wm._run_worker_lifecycle(w, "修改 iOS 介面")

    assert w.status == "idle"
    assert reported.get("is_error") is False
    updated_item = backlog_store.get_backlog_item(created["id"])
    assert updated_item is not None
    assert updated_item["status"] == "completed"
    assert any("自動排程 iOS 正式打包異常" in line for line in w.event_log)


@pytest.mark.parametrize(
    "error_path,expected_keyword",
    [
        ("start_failed", "Worker 啟動失敗：acp bootstrap failed"),
        ("run_prompt_failed", "Worker 執行錯誤：ACP connection dropped"),
        ("merge_conflict", "Worktree 自動合流衝突"),
        ("finalize_exception", "任務收尾流程異常：post-merge hook crashed"),
    ],
)
def test_worker_lifecycle_error_paths_trigger_brain_error_report(
    tmp_path,
    monkeypatch,
    error_path,
    expected_keyword,
):
    """驗證 start 失敗、run_prompt 異常、worktree 合流衝突與收尾流程異常皆統一呼叫主大腦異常回報並附帶診斷上下文"""
    import main as app_main
    from worker_manager import ResidentAcpWorker, WorkerManager

    monkeypatch.setattr(app_main.settings, "DATA_DIR", tmp_path)
    wm = WorkerManager(idle_timeout_seconds=60)

    w = ResidentAcpWorker(
        worker_id=f"w-err-{error_path}",
        cwd=str(tmp_path),
        orig_cwd=str(tmp_path),
        repo_cwd=str(tmp_path),
        worktree_branch="feat/error-report-test",
        backlog_id="b9afa113e510",
        engine="omp",
        worker_role="backlog",
        origin="main_brain",
        name=f"異常測試-{error_path}",
        task_title="異常回報驗證",
        task_prompt="實作 Worker 異常主動回報",
        criteria="通過測試",
        auto_review=True,
    )
    for i in range(1, 21):
        w._append_log(f"exec-step-{i:02d}")

    report_calls = []

    def _capture_report(**kwargs):
        report_calls.append(kwargs)
        return True

    start_mock = MagicMock(
        side_effect=RuntimeError("acp bootstrap failed") if error_path == "start_failed" else None,
        return_value="sess-err",
    )
    run_prompt_mock = MagicMock(
        side_effect=RuntimeError("ACP connection dropped") if error_path == "run_prompt_failed" else None,
        return_value={"reply": "已完成實作", "tool_calls": ["edit"]},
    )
    merge_kwargs = (
        {"side_effect": RuntimeError("post-merge hook crashed")}
        if error_path == "finalize_exception"
        else {"return_value": {"success": False, "error": "CONFLICT in worker_manager.py"}}
    )

    with patch.object(w, "start", start_mock), \
         patch.object(w, "run_prompt", run_prompt_mock), \
         patch("scripts.herdr_coordinator.collect_workspace_evidence", return_value="diff"), \
         patch("scripts.herdr_coordinator.review_worker_output", return_value={"verdict": "PASS", "feedback": "", "summary": "OK"}), \
         patch("scripts.herdr_coordinator.merge_and_cleanup_worktree", **merge_kwargs), \
         patch("scripts.herdr_coordinator.trigger_brain_completion_report", side_effect=_capture_report):
        wm._run_worker_lifecycle(w, "實作 Worker 異常主動回報")

    assert len(report_calls) == 1
    rep = report_calls[0]
    assert rep["agent"] == w.worker_id
    assert rep["display_title"] == w.name
    assert rep["task_prompt"] == w.task_prompt
    assert rep["is_error"] is True

    output = rep["worker_output"]
    assert expected_keyword in output
    assert "b9afa113e510" in output
    assert "exec-step-20" in output
    assert "exec-step-01" not in output  # 僅附帶最後約 15 行執行紀錄

    # 狀態同步與不自動重跑檢查
    pending = app_main._load_pending_actions()
    action = next(x for x in pending if x.get("agent") == w.worker_id)
    assert action["status"] == "needs_attention"

    if error_path == "start_failed":
        assert start_mock.call_count == 1
        assert run_prompt_mock.call_count == 0
        assert w.status == "closed"
        assert w.close_reason == "error"
    elif error_path == "run_prompt_failed":
        assert run_prompt_mock.call_count == 1
        assert w.status == "closed"
        assert w.close_reason == "error"
    elif error_path == "merge_conflict":
        assert "CONFLICT in worker_manager.py" in output
        assert "feat/error-report-test" in output
        assert w.status == "idle"
    elif error_path == "finalize_exception":
        assert w.status == "idle"


def test_relay_to_worker_failure_triggers_brain_error_report(tmp_path, monkeypatch):
    """驗證 relay_to_worker 續派執行失敗時關閉 Worker、同步 needs_attention 並觸發主大腦異常回報"""
    import threading
    import main as app_main
    from worker_manager import ResidentAcpWorker, WorkerManager

    monkeypatch.setattr(app_main.settings, "DATA_DIR", tmp_path)
    wm = WorkerManager(idle_timeout_seconds=60)

    w = ResidentAcpWorker(
        worker_id="w-relay-fail-1",
        cwd=str(tmp_path),
        backlog_id="b9afa113e510",
        engine="omp",
        worker_role="backlog",
        origin="main_brain",
        name="續派失敗測試",
        task_title="續派失敗測試",
        task_prompt="請接續修復測試",
    )
    w.session_id = "sess-resume-1"
    w.session_alive = False
    for i in range(1, 19):
        w._append_log(f"relay-log-{i:02d}")

    with wm._lock:
        wm._workers[w.worker_id] = w

    done_evt = threading.Event()
    report_calls = []

    def _capture_report(**kwargs):
        report_calls.append(kwargs)
        done_evt.set()
        return True

    with patch.object(w, "start", side_effect=RuntimeError("resume session broken")) as mock_start, \
         patch("scripts.herdr_coordinator.trigger_brain_completion_report", side_effect=_capture_report):
        res = wm.relay_to_worker(w.worker_id, "繼續執行方案 A")
        assert res["success"] is True
        assert done_evt.wait(timeout=3.0), "expected error report callback from relay thread"

    assert mock_start.call_count == 1
    assert w.status == "closed"
    assert w.close_reason == "error"
    assert len(report_calls) == 1
    rep = report_calls[0]
    assert rep["agent"] == w.worker_id
    assert rep["is_error"] is True
    assert "續派執行失敗：resume session broken" in rep["worker_output"]
    assert "b9afa113e510" in rep["worker_output"]
    assert "relay-log-18" in rep["worker_output"]
    assert "relay-log-01" not in rep["worker_output"]

    pending = app_main._load_pending_actions()
    action = next(x for x in pending if x.get("agent") == w.worker_id)
    assert action["status"] == "needs_attention"


def test_report_worker_error_omits_backlog_id_when_absent_and_falls_back_to_stderr(tmp_path, monkeypatch):
    """無 backlog_id 時不顯示關聯欄位；event_log 僅剩關閉紀錄時回退擷取 stderr 尾端最後 15 行"""
    import main as app_main
    from worker_manager import ResidentAcpWorker, WorkerManager

    monkeypatch.setattr(app_main.settings, "DATA_DIR", tmp_path)
    wm = WorkerManager(idle_timeout_seconds=60)

    w = ResidentAcpWorker(
        worker_id="w-stderr-fallback",
        cwd=str(tmp_path),
        engine="agy",
        name="無 backlog 測試",
        task_prompt="檢查 stderr 回退",
    )
    stderr_dir = tmp_path / "worker_logs"
    stderr_dir.mkdir(parents=True, exist_ok=True)
    stderr_file = stderr_dir / f"{w.worker_id}.stderr.log"
    stderr_file.write_text(
        "\n".join(f"stderr-line-{i:02d}" for i in range(1, 21)) + "\n",
        encoding="utf-8",
    )

    report_calls = []
    with patch.object(w, "start", side_effect=RuntimeError("exit code 1")), \
         patch("scripts.herdr_coordinator.trigger_brain_completion_report", side_effect=lambda **kw: report_calls.append(kw) or True):
        wm._run_worker_lifecycle(w, "檢查 stderr 回退")

    assert len(report_calls) == 1
    output = report_calls[0]["worker_output"]
    assert "backlog_id" not in output
    assert "stderr-line-20" in output
    assert "stderr-line-06" in output
    assert "stderr-line-01" not in output


def test_manual_close_and_idle_timeout_stay_silent_without_brain_error_report(tmp_path, monkeypatch):
    """手動關閉（close_worker）與閒置逾時（idle_timeout）自動回收維持靜默，絕不觸發異常回報"""
    import main as app_main
    from worker_manager import ResidentAcpWorker, WorkerManager

    monkeypatch.setattr(app_main.settings, "DATA_DIR", tmp_path)
    wm = WorkerManager(idle_timeout_seconds=60)

    w_idle = ResidentAcpWorker(
        worker_id="w-silent-idle",
        cwd=str(tmp_path),
        engine="agy",
        name="閒置測試",
        idle_timeout_seconds=60,
    )
    w_idle.session_alive = True
    w_idle.mark_idle()

    w_manual = ResidentAcpWorker(
        worker_id="w-silent-manual",
        cwd=str(tmp_path),
        engine="agy",
        name="手動關閉測試",
        idle_timeout_seconds=600,
    )
    w_manual.session_alive = True
    w_manual.mark_idle()

    with wm._lock:
        wm._workers[w_idle.worker_id] = w_idle
        wm._workers[w_manual.worker_id] = w_manual

    with patch("scripts.herdr_coordinator.trigger_brain_completion_report") as spy_report:
        reaped = wm.reap_idle_workers(now_ts=time.time() + 120)
        assert reaped == ["w-silent-idle"]
        assert w_idle.close_reason == "idle_timeout"
        close_res = wm.close_worker("w-silent-manual", reason="manual_close")
        assert close_res["success"] is True
        assert close_res["close_reason"] == "manual_close"
        assert w_manual.close_reason == "manual_close"

    spy_report.assert_not_called()


def test_resident_worker_tool_call_in_place_merge_and_error_summary(tmp_path, monkeypatch):
    """驗證同 toolCallId 的 tool_call 與 tool_call_update 原地單行合併、還原工具名稱並附帶 60 字內失敗摘要"""
    import main as app_main
    from worker_manager import ResidentAcpWorker

    monkeypatch.setattr(app_main.settings, "DATA_DIR", tmp_path)
    w = ResidentAcpWorker(
        worker_id="w-tool-merge-1",
        cwd=str(tmp_path),
        engine="omp",
        name="工具合併測試",
    )
    w.session_id = "sess-merge-001"
    w.session_alive = True

    class _DummyProc:
        def poll(self):
            return None

    w.proc = _DummyProc()

    def _fake_send_rpc(payload):
        req_id = payload["id"]
        w.stdout_queue.put({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": "sess-merge-001",
                "update": {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "tc-read-1",
                    "title": "read",
                    "rawInput": {"path": "worker_manager.py"},
                    "status": "in_progress",
                },
            },
        })
        w.stdout_queue.put({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": "sess-merge-001",
                "update": {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "tc-edit-2",
                    "title": "edit",
                    "rawInput": {"path": "main.py"},
                    "status": "in_progress",
                },
            },
        })
        # 模擬無 title 的 tool_call_update 完成第一個工具（應原地覆寫且不出現 ✅ tool）
        w.stdout_queue.put({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": "sess-merge-001",
                "update": {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "tc-read-1",
                    "status": "completed",
                },
            },
        })
        # 模擬第二個工具失敗並帶有超過 60 字的錯誤訊息（應原地覆寫並截斷至 <= 60 字）
        long_err = "舊片段未命中，請確認檔案行號與錨點標記是否已因前次編輯而變更且內容完全一致" * 2
        w.stdout_queue.put({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": "sess-merge-001",
                "update": {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "tc-edit-2",
                    "status": "failed",
                    "error": {"message": long_err},
                },
            },
        })
        w.stdout_queue.put({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"stopReason": "end_turn", "usage": {"totalTokens": 128}},
        })

    w._send_rpc = _fake_send_rpc
    res = w.run_prompt("執行工具測試")
    assert res["success"] is True

    lines = list(w.event_log)
    assert len(lines) == 2
    assert lines[0].endswith(" ✅ read: worker_manager.py")
    assert re.match(r"^\[\d{2}:\d{2}:\d{2}\] ✅ read: worker_manager\.py$", lines[0])
    assert not any("✅ tool" in ln or "❌ tool" in ln for ln in lines)
    assert re.match(r"^\[\d{2}:\d{2}:\d{2}\] ❌ edit: main\.py（", lines[1])
    assert lines[1].endswith("）")
    summary_part = lines[1].split("（", 1)[1][:-1]
    assert 0 < len(summary_part) <= 60


def test_resident_worker_event_log_taipei_timestamp_preserve_start_and_strip_preview(tmp_path, monkeypatch):
    """驗證 _append_log 自動加註台北時間 [HH:MM:SS]、不重複疊加、tool_call_update 原地更新保留開始時間，以及外部督工進度欄剝離時間前綴"""
    from datetime import datetime, timedelta, timezone
    import main as app_main
    import worker_manager as wm_mod
    from worker_manager import ResidentAcpWorker, WorkerManager, strip_timestamp_prefix

    monkeypatch.setattr(app_main.settings, "DATA_DIR", tmp_path)
    taipei_tz = timezone(timedelta(hours=8))
    clock_box = {"now": datetime(2026, 12, 12, 9, 15, 30, tzinfo=taipei_tz)}
    monkeypatch.setattr(wm_mod, "_format_taipei_ts", lambda now=None: clock_box["now"].strftime("[%H:%M:%S]"))

    w = ResidentAcpWorker(
        worker_id="w-ts-test-1",
        cwd=str(tmp_path),
        engine="omp",
        name="時間戳測試",
    )
    w.session_id = "sess-ts-001"
    w.session_alive = True

    # 1. 一般日誌自動加註台北時間，且已含 [HH:MM:SS] 前綴時不重複疊加
    w._append_log("🚀 任務啟動")
    w._append_log("[08:00:00] 既有時間戳訊息")
    assert list(w.event_log)[0] == "[09:15:30] 🚀 任務啟動"
    assert list(w.event_log)[1] == "[08:00:00] 既有時間戳訊息"

    # 2. 工具呼叫於 09:15:30 啟動，於 09:16:05 完成時原地更新並保留 09:15:30 開始時間
    class _DummyProc:
        def poll(self):
            return None

    w.proc = _DummyProc()

    orig_append = w._append_log

    def _advancing_append(line: str) -> None:
        orig_append(line)
        if "🔧 bash: pytest -q" in line:
            clock_box["now"] = datetime(2026, 12, 12, 9, 16, 5, tzinfo=taipei_tz)
            w.stdout_queue.put({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": "sess-ts-001",
                    "update": {
                        "sessionUpdate": "tool_call_update",
                        "toolCallId": "tc-ts-1",
                        "status": "completed",
                    },
                },
            })
            w.stdout_queue.put({
                "jsonrpc": "2.0",
                "id": w._last_req_id,
                "result": {"stopReason": "end_turn", "usage": {"totalTokens": 64}},
            })

    def _fake_send_rpc(payload):
        w._last_req_id = payload["id"]
        w.stdout_queue.put({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": "sess-ts-001",
                "update": {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "tc-ts-1",
                    "title": "bash",
                    "rawInput": {"command": "pytest -q"},
                    "status": "in_progress",
                },
            },
        })

    w._append_log = _advancing_append
    w._send_rpc = _fake_send_rpc
    w.run_prompt("測試工具開始時間保留")

    assert list(w.event_log)[-1] == "[09:15:30] ✅ bash: pytest -q"
    assert strip_timestamp_prefix("[09:15:30] ✅ bash: pytest -q") == "✅ bash: pytest -q"
    assert strip_timestamp_prefix("無前綴文字") == "無前綴文字"

    # 3. 驗證 _sync_action_queue 同步外部督工卡片 live_preview 時自動剝離時間前綴，terminal_tail 保留時間戳
    captured = {}
    monkeypatch.setattr(
        app_main,
        "_upsert_pending_action",
        lambda **kwargs: captured.update(kwargs) or kwargs,
    )
    mgr = WorkerManager()
    mgr._sync_action_queue(w, status="working")
    assert captured["live_preview"] == "✅ bash: pytest -q"
    assert "[09:15:30] ✅ bash: pytest -q" in captured["terminal_tail"]

    mgr._sync_action_queue(w, status="working", live_preview="[09:16:05] 🔧 自訂進度")
    assert captured["live_preview"] == "🔧 自訂進度"

def test_spawn_worker_role_default_models_and_override_priority(tmp_path, monkeypatch):
    """驗證四大 worker_role 預設模型與思考等級分流、環境變數覆寫，以及顯式 model 最高優先權"""
    import main as app_main
    from worker_manager import WorkerManager

    monkeypatch.setattr(app_main.settings, "DATA_DIR", tmp_path)
    for key in ("WORKER_MODEL_CODING", "WORKER_MODEL_BACKLOG", "WORKER_MODEL_RESEARCH", "WORKER_MODEL_GENERAL"):
        monkeypatch.delenv(key, raising=False)

    wm = WorkerManager(idle_timeout_seconds=60)
    expected_defaults = {
        "coding": "Gemini-GW-LB/gemini-4-hydrogen:med",
        "backlog": "Gemini-GW-LB/gemini-4-hydrogen:med",
        "research": "Gemini-GW-LB/gemini-4-neon:med",
        "general": "Gemini-GW-LB/gemini-4-neon:low",
    }

    with patch.object(wm, "_run_worker_lifecycle"), \
         patch("scripts.herdr_coordinator.refine_task_requirement_for_action_queue", return_value={"task_title": "角色模型測試", "task_summary": "測試"}):
        for role, expected_model in expected_defaults.items():
            res = wm.spawn_worker(
                cwd=str(tmp_path),
                prompt=f"執行 {role} 任務",
                worker_role=role,
                engine="omp",
            )
            assert res["success"] is True
            assert res["model"] == expected_model
            worker = wm.get_worker(res["worker_id"])
            assert worker is not None
            assert worker.model == expected_model

        # 環境變數覆寫角色預設模型
        monkeypatch.setenv("WORKER_MODEL_RESEARCH", "Gemini-GW-LB/custom-research:low")
        res_env = wm.spawn_worker(
            cwd=str(tmp_path),
            prompt="環境變數覆寫測試",
            worker_role="research",
            engine="omp",
        )
        assert res_env["model"] == "Gemini-GW-LB/custom-research:low"
        assert wm.get_worker(res_env["worker_id"]).model == "Gemini-GW-LB/custom-research:low"

        # 顯式傳入 model 擁有最高優先權（高於環境變數與角色預設）
        res_explicit = wm.spawn_worker(
            cwd=str(tmp_path),
            prompt="顯式模型優先權測試",
            worker_role="general",
            engine="omp",
            model="Gemini-GW-LB/gemini-4-hydrogen:high",
        )
        assert res_explicit["model"] == "Gemini-GW-LB/gemini-4-hydrogen:high"
        assert wm.get_worker(res_explicit["worker_id"]).model == "Gemini-GW-LB/gemini-4-hydrogen:high"


def test_readonly_review_default_lightweight_model_and_env_override(tmp_path, monkeypatch):
    """驗證品管審查在未設定 HERDR_REVIEW_MODEL 時預設使用 Gemini-GW-LB/gemini-4-neon:low，且支援環境變數覆寫"""
    from scripts import herdr_coordinator as hc

    monkeypatch.delenv("HERDR_REVIEW_MODEL", raising=False)
    monkeypatch.setenv("HERDR_REVIEW_ENGINE", "omp")

    captured_cmds = []

    class _FakeProc:
        returncode = 0
        stdout = '{"verdict": "PASS", "summary": "OK", "feedback": ""}'
        stderr = ""

    def _fake_subproc_run(cmd, **kwargs):
        captured_cmds.append(list(cmd))
        return _FakeProc()

    with patch.object(hc.subprocess, "run", side_effect=_fake_subproc_run):
        res_default = hc.review_worker_output(
            task_prompt="實作功能",
            criteria="通過測試",
            turn_data={"latest_reply": "已完成實作，0 failed", "tool_calls": ["edit"]},
            git_evidence="diff --git a/foo.py b/foo.py",
            cwd=str(tmp_path),
            verify_commands=[],
        )
    assert res_default["verdict"] == "PASS"
    assert len(captured_cmds) == 1
    assert "--model=Gemini-GW-LB/gemini-4-neon:low" in captured_cmds[0]

    # Gateway fallback 路徑未設定 HERDR_REVIEW_MODEL 時亦預設傳入 Gemini-GW-LB/gemini-4-neon:low（使用 autospec 驗證參數簽名）
    gateway_calls = []

    def _fake_run_stateless_json(prompt, *, images=None, tier="fast", expect="object", timeout=60, engine=None, model=None):
        gateway_calls.append({"tier": tier, "expect": expect, "timeout": timeout, "engine": engine, "model": model})
        return {"verdict": "PASS", "summary": "OK", "feedback": ""}

    with patch("common.stateless_llm.run_stateless_json", autospec=True, side_effect=_fake_run_stateless_json):
        res_gw = hc.run_stateless_readonly_review(
            task_prompt="檢查差異",
            criteria_block="符合規格",
            git_evidence="diff --git a/foo.py b/foo.py",
            use_cli=False,
        )
    assert res_gw["verdict"] == "PASS"
    assert res_gw["reviewed_by"] == "stateless_gateway_fallback"
    assert len(gateway_calls) == 1
    assert gateway_calls[0]["model"] == "Gemini-GW-LB/gemini-4-neon:low"

    # 設定 HERDR_REVIEW_MODEL 時允許覆寫
    monkeypatch.setenv("HERDR_REVIEW_MODEL", "Gemini-GW-LB/gemini-4-hydrogen:med")
    captured_cmds.clear()
    with patch.object(hc.subprocess, "run", side_effect=_fake_subproc_run):
        hc.review_worker_output(
            task_prompt="實作功能",
            criteria="通過測試",
            turn_data={"latest_reply": "已完成實作，0 failed", "tool_calls": ["edit"]},
            git_evidence="diff --git a/foo.py b/foo.py",
            cwd=str(tmp_path),
            verify_commands=[],
        )
    assert "--model=Gemini-GW-LB/gemini-4-hydrogen:med" in captured_cmds[0]


def test_post_merge_delivery_explicit_cmd_and_project_aware_reload(tmp_path, monkeypatch):
    """驗證合流後交付機制：顯式 post_merge_cmd 優先、非 tests/ .py 異動且具 idle_safe_reload.py 自動排程重載，以及僅改 tests/ 或無重載腳本專案不誤觸"""
    import sys
    import main as app_main
    from scripts import worker_cli
    from task_manager import TaskManager
    from worker_manager import ResidentAcpWorker, WorkerManager, worker_manager

    monkeypatch.setattr(app_main.settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(app_main.settings, "API_KEY", "")

    # 1. CLI --post-merge-cmd 與 /api/workers/spawn 透傳驗證
    sent_requests = []

    def _fake_api_request(method, path, payload=None):
        sent_requests.append((method, path, payload))
        return {"status": "ok", "worker_id": "w-cli-pm"} 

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
            "執行任務",
            "--role",
            "backlog",
            "--post-merge-cmd",
            "./service.sh restart",
        ],
    )
    worker_cli.main()
    assert sent_requests[0][2]["post_merge_cmd"] == "./service.sh restart"

    with worker_manager._lock:
        worker_manager._workers.clear()

    def _fake_lifecycle(worker, initial_prompt, batch_id=None, batch_total=None):
        worker.session_id = "sess-pm-api"
        worker.session_alive = True
        worker.mark_idle()

    client = TestClient(app_main.app)
    with patch.object(worker_manager, "_run_worker_lifecycle", side_effect=_fake_lifecycle), \
         patch("scripts.herdr_coordinator.refine_task_requirement_for_action_queue", return_value={"task_title": "測試透傳", "task_summary": "測試"}):
        resp = client.post("/api/workers/spawn", json={
            "cwd": str(tmp_path),
            "prompt": "測試透傳",
            "worker_role": "coding",
            "post_merge_cmd": "./custom_deploy.sh",
        })
        assert resp.status_code == 200
        assert resp.json()["post_merge_cmd"] == "./custom_deploy.sh"
        wid = resp.json()["worker_id"]
        w_obj = worker_manager.get_worker(wid)
        assert w_obj is not None
        assert w_obj.post_merge_cmd == "./custom_deploy.sh"
        assert w_obj.to_dict()["post_merge_cmd"] == "./custom_deploy.sh"
        client.post(f"/api/workers/{wid}/close")

    # 建立具備 scripts/idle_safe_reload.py 與可執行 package_ios.sh 的目標專案目錄
    proj_with_reload = tmp_path / "proj-assistant"
    (proj_with_reload / "scripts").mkdir(parents=True)
    (proj_with_reload / "scripts" / "idle_safe_reload.py").write_text("# reload\n", encoding="utf-8")
    pkg_sh = proj_with_reload / "package_ios.sh"
    pkg_sh.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    pkg_sh.chmod(0o755)

    spawned_calls = []
    seq = [0]

    def _fake_spawn_cmd(self, name, cmd, cwd=None, ttl_minutes=120, notify="ios", sync_memory=True, on_success_cmd=None, on_fail_cmd=None):
        seq[0] += 1
        tid = f"task_pm_{seq[0]}"
        spawned_calls.append({
            "task_id": tid,
            "name": name,
            "cmd": cmd,
            "cwd": cwd,
            "ttl_minutes": ttl_minutes,
            "notify": notify,
            "sync_memory": sync_memory,
        })
        return {"success": True, "task_id": tid, "pid": 99999}

    monkeypatch.setattr(TaskManager, "spawn_cmd", _fake_spawn_cmd)
    wm = WorkerManager(idle_timeout_seconds=60)

    def _run_merge_case(repo_dir: Path, changed_files: list[str], post_merge_cmd: str = "") -> ResidentAcpWorker:
        spawned_calls.clear()
        w = ResidentAcpWorker(
            worker_id=f"w-{repo_dir.name}-{seq[0]}",
            cwd=str(tmp_path / "wt"),
            orig_cwd=str(repo_dir),
            repo_cwd=str(repo_dir),
            worktree_branch="feat/test",
            engine="omp",
            worker_role="backlog",
            name="測試交付",
            task_title="feat(worker): test delivery",
            task_prompt="實作功能",
            criteria="通過測試",
            auto_review=True,
            post_merge_cmd=post_merge_cmd,
        )
        with patch.object(w, "start", return_value="sess-1"), \
             patch.object(w, "run_prompt", return_value={"reply": "完成實作", "tool_calls": ["edit"]}), \
             patch("scripts.herdr_coordinator.collect_workspace_evidence", return_value="diff"), \
             patch("scripts.herdr_coordinator.review_worker_output", return_value={"verdict": "PASS", "feedback": "", "summary": "OK"}), \
             patch("scripts.herdr_coordinator.merge_and_cleanup_worktree", return_value={
                 "success": True,
                 "head_commit": "1234567890ab",
                 "changed_files": changed_files,
                 "commit_message": "feat(worker): test delivery",
             }), \
             patch("scripts.herdr_coordinator.trigger_brain_completion_report", return_value=True):
            wm._run_worker_lifecycle(w, "實作功能")
        return w

    # 2. 顯式 post_merge_cmd 優先執行（覆寫自動偵測的 reload 與 ios 打包）
    w_explicit = _run_merge_case(
        proj_with_reload,
        changed_files=["worker_manager.py", "ios/App.swift"],
        post_merge_cmd="./service.sh restart",
    )
    assert len(spawned_calls) == 1
    assert spawned_calls[0]["cmd"] == "./service.sh restart"
    assert spawned_calls[0]["cwd"] == str(proj_with_reload.resolve())
    tid_explicit = spawned_calls[0]["task_id"]
    assert f"post_merge:{tid_explicit}" in w_explicit.artifacts
    assert tid_explicit in w_explicit.summary
    assert "./service.sh restart" in w_explicit.summary

    # 3. 未指定 post_merge_cmd，修改非 tests/ .py 且具 idle_safe_reload.py 時自動排程背景安全重載
    w_reload = _run_merge_case(
        proj_with_reload,
        changed_files=["worker_manager.py", "tests/test_worker_manager.py"],
    )
    assert len(spawned_calls) == 1
    assert "scripts/idle_safe_reload.py --quiet 5 --interval 2" in spawned_calls[0]["cmd"]
    assert spawned_calls[0]["cwd"] == str(proj_with_reload.resolve())
    tid_reload = spawned_calls[0]["task_id"]
    assert f"idle_safe_reload:{tid_reload}" in w_reload.artifacts
    assert tid_reload in w_reload.summary

    # 4. 僅改動 tests/*.py 時不誤觸安全重載
    w_tests_only = _run_merge_case(
        proj_with_reload,
        changed_files=["tests/test_worker_manager.py", "sub/tests/test_extra.py"],
    )
    assert spawned_calls == []
    assert not any(a.startswith("idle_safe_reload:") for a in w_tests_only.artifacts)

    # 5. 其他無 scripts/idle_safe_reload.py 的專案即使改動 .py 也不誤觸重載
    proj_other = tmp_path / "other-project"
    proj_other.mkdir(parents=True)
    w_other_proj = _run_merge_case(
        proj_other,
        changed_files=["app.py"],
    )
    assert spawned_calls == []
    assert not any(a.startswith("idle_safe_reload:") for a in w_other_proj.artifacts)

    # 6. iOS 程式碼異動維持自動排程 package_ios.sh
    w_ios = _run_merge_case(
        proj_with_reload,
        changed_files=["ios/MacMiniAssistant/ContentView.swift"],
    )
    assert len(spawned_calls) == 1
    assert "./package_ios.sh --bump minor" in spawned_calls[0]["cmd"]
    tid_ios = spawned_calls[0]["task_id"]
    assert f"ios_package:{tid_ios}" in w_ios.artifacts
    assert tid_ios in w_ios.summary


def test_worker_cli_concise_default_and_full_flag(tmp_path, monkeypatch, capsys):
    """驗證 worker_cli.py spawn/close/list 預設輸出精簡欄位並剝除 actions/history/task_prompt/terminal_tail，--full 則完整保留"""
    from scripts import worker_cli

    # 1. spawn 預設精簡輸出：保留指定欄位並從 actions 提取 worktree_branch / model_name，剝除 actions 與 history
    raw_spawn_resp = {
        "status": "ok",
        "worker_id": "backlog-abc123",
        "agent": "backlog-abc123",
        "backlog_id": "8e53790f67ec",
        "post_merge_cmd": "./scripts/idle_safe_reload.py",
        "pane_id": "",
        "cwd": str(tmp_path),
        "actions": [
            {
                "id": "act_1",
                "agent": "backlog-abc123",
                "worktree_branch": "wt/backlog-abc123",
                "model_name": "Gemini-GW-LB/gemini-4-hydrogen:high",
                "task_prompt": "超長任務提示詞",
                "terminal_tail": "大量終端輸出",
            },
            {
                "id": "act_other",
                "agent": "other-worker",
                "worktree_branch": "wt/other",
            },
        ],
        "count": 2,
        "attention_count": 1,
        "working_count": 2,
        "history": [{"id": "hist_1", "summary": "舊歷史紀錄"}],
    }
    monkeypatch.setattr(worker_cli, "_api_request", lambda method, path, payload=None: raw_spawn_resp)
    monkeypatch.setattr(
        sys,
        "argv",
        ["worker_cli.py", "spawn", "--cwd", str(tmp_path), "--prompt", "測試精簡輸出"],
    )
    worker_cli.main()
    spawn_out = json.loads(capsys.readouterr().out)
    assert spawn_out == {
        "status": "ok",
        "worker_id": "backlog-abc123",
        "agent": "backlog-abc123",
        "backlog_id": "8e53790f67ec",
        "cwd": str(tmp_path),
        "post_merge_cmd": "./scripts/idle_safe_reload.py",
        "worktree_branch": "wt/backlog-abc123",
        "model_name": "Gemini-GW-LB/gemini-4-hydrogen:high",
        "attention_count": 1,
        "working_count": 2,
    }
    assert "actions" not in spawn_out
    assert "history" not in spawn_out

    # spawn --full 完整保留原始回應
    monkeypatch.setattr(
        sys,
        "argv",
        ["worker_cli.py", "spawn", "--cwd", str(tmp_path), "--prompt", "測試完整輸出", "--full"],
    )
    worker_cli.main()
    spawn_full_out = json.loads(capsys.readouterr().out)
    assert spawn_full_out == raw_spawn_resp

    # 2. close 預設精簡輸出與 --full 完整輸出
    raw_close_resp = {
        "status": "ok",
        "closed": True,
        "worker_id": "backlog-abc123",
        "close_reason": "manual_close",
        "actions": [{"id": "act_2", "agent": "other-worker"}],
        "count": 1,
        "attention_count": 0,
        "working_count": 1,
        "history": [{"id": "hist_archived", "agent": "backlog-abc123"}],
    }
    monkeypatch.setattr(worker_cli, "_api_request", lambda method, path, payload=None: raw_close_resp)
    monkeypatch.setattr(sys, "argv", ["worker_cli.py", "close", "--id", "backlog-abc123"])
    worker_cli.main()
    close_out = json.loads(capsys.readouterr().out)
    assert close_out == {
        "status": "ok",
        "closed": True,
        "worker_id": "backlog-abc123",
        "attention_count": 0,
        "working_count": 1,
    }
    assert "actions" not in close_out
    assert "history" not in close_out

    monkeypatch.setattr(sys, "argv", ["worker_cli.py", "close", "--id", "backlog-abc123", "--full"])
    worker_cli.main()
    close_full_out = json.loads(capsys.readouterr().out)
    assert close_full_out == raw_close_resp

    # 3. list 預設僅列 working/idle/needs_attention 短摘要並截斷 live_preview <= 160 字
    long_preview = "進度說明：" + ("A" * 220)
    raw_list_resp = {
        "workers": [
            {
                "id": "w-working",
                "status": "working",
                "backlog_id": "blk-1",
                "task_title": "實作精簡輸出",
                "elapsed_seconds": 42,
                "live_preview": long_preview,
                "task_prompt": "完整提示詞內容",
                "terminal_tail": "終端尾端日誌",
                "history": [{"id": "h-1"}],
            },
            {
                "id": "w-idle",
                "status": "idle",
                "backlog_id": "",
                "name": "待命研究員",
                "elapsed_seconds": 120,
                "live_preview": "✅ 已通知主大腦統整結果",
                "task_prompt": "研究提示詞",
                "terminal_tail": "研究日誌",
            },
            {
                "id": "w-attn",
                "status": "needs_attention",
                "backlog_id": "blk-2",
                "task_title": "合流衝突需介入",
                "elapsed_seconds": 300,
                "live_preview": "⚠️ 分支合流衝突",
            },
            {
                "id": "w-closed",
                "status": "closed",
                "backlog_id": "blk-old",
                "task_title": "已關閉任務",
                "elapsed_seconds": 999,
                "live_preview": "已歸檔",
            },
            {
                "id": "w-completed",
                "status": "completed",
                "backlog_id": "blk-done",
                "task_title": "已完成任務",
                "elapsed_seconds": 500,
                "live_preview": "完成",
            },
        ],
        "agents": [],
        "count": 5,
    }
    monkeypatch.setattr(worker_cli, "_api_request", lambda method, path, payload=None: raw_list_resp)
    monkeypatch.setattr(sys, "argv", ["worker_cli.py", "list"])
    worker_cli.main()
    list_out = json.loads(capsys.readouterr().out)
    assert list_out["count"] == 3
    assert [w["worker_id"] for w in list_out["workers"]] == ["w-working", "w-idle", "w-attn"]
    first = list_out["workers"][0]
    assert set(first.keys()) == {
        "worker_id",
        "status",
        "backlog_id",
        "task_title",
        "elapsed_seconds",
        "live_preview",
    }
    assert len(first["live_preview"]) <= 160
    assert first["live_preview"].endswith("…")
    assert list_out["workers"][1]["task_title"] == "待命研究員"

    monkeypatch.setattr(sys, "argv", ["worker_cli.py", "list", "--full"])
    worker_cli.main()
    list_full_out = json.loads(capsys.readouterr().out)
    assert list_full_out == raw_list_resp


def test_worker_manager_resolves_role_profiles_and_backlog_alias(tmp_path: Path):
    import backlog_store as store
    import worker_manager as wm

    db_file = tmp_path / "wm_roles.db"
    store.update_auto_dispatch_config(
        {
            "role_profiles": {
                "coding": {"engine": "agy", "model": "hydrogen", "thinking": "high"},
                "research": {"engine": "omp", "model": "Gemini-GW-LB/gemini-4-neon", "thinking": "med"},
            }
        },
        db_path=db_file,
    )

    # backlog 自動別名對應至 coding 設定
    resolved_backlog = wm.resolve_worker_role_profile("backlog", db_path=db_file)
    assert resolved_backlog == {
        "role": "coding",
        "engine": "agy",
        "model": "hydrogen",
        "thinking": "high",
    }
    assert wm.resolve_agy_acp_model("hydrogen", "high") == "gemini-4-hydrogen-high"

    # 顯式覆蓋參數優先於 role_profiles
    overridden = wm.resolve_worker_role_profile(
        "coding",
        explicit_engine="omp",
        explicit_model="Gemini-GW-LB/gemini-4-neon",
        explicit_thinking="low",
        db_path=db_file,
    )
    assert overridden == {
        "role": "coding",
        "engine": "omp",
        "model": "Gemini-GW-LB/gemini-4-neon",
        "thinking": "low",
    }


def test_resident_acp_worker_start_creates_worker_logs_dir(tmp_path: Path, monkeypatch):
    import worker_manager as wm

    monkeypatch.setattr(wm.settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(wm, "_resolve_agy_bin", lambda: "/usr/bin/agy")

    class _FakeProc:
        def __init__(self, *args, **kwargs):
            import io

            self.stdin = io.StringIO()
            self.stdout = io.StringIO("")
            self.returncode = None

        def poll(self):
            return None

        def terminate(self):
            self.returncode = 0

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(wm.subprocess, "Popen", _FakeProc)

    worker = wm.ResidentAcpWorker(
        worker_id="test-start-logdir",
        name="Test Start LogDir",
        cwd=str(tmp_path),
        engine="agy",
    )
    sent_methods = []

    def _fake_send(payload):
        sent_methods.append(payload.get("method"))

    def _fake_wait(req_id, timeout=30.0):
        method = sent_methods[-1] if sent_methods else ""
        if method == "session/new":
            return {"id": req_id, "result": {"sessionId": "sess-logdir-ok"}}
        return {"id": req_id, "result": {}}

    monkeypatch.setattr(worker, "_send_rpc", _fake_send)
    monkeypatch.setattr(worker, "_wait_for_rpc_response", _fake_wait)

    try:
        sid = worker.start()
        assert sid == "sess-logdir-ok"
        assert (tmp_path / "worker_logs" / "test-start-logdir.stderr.log").exists()
    finally:
        worker.close(reason="test_done")
