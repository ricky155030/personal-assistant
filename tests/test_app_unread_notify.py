import sys
from pathlib import Path
from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient

ROOT_DIR = str(Path(__file__).resolve().parent.parent)
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import main


def test_app_state_and_unread_critical_alert_lifecycle():
    from scripts.ios_notify import IOSNotifier

    with main._APP_STATE_LOCK:
        main._APP_STATE["active"] = True
        main._APP_STATE["has_unread_alert"] = False

    mock_notifier = MagicMock(spec=IOSNotifier)
    mock_notifier.send_critical.return_value = True
    mock_notifier.clear.return_value = True

    with patch("scripts.ios_notify.IOSNotifier", return_value=mock_notifier):
        # 1. 切到背景
        main._APP_STATE["active"] = False
        ok = main._notify_app_unread_reply("### 測試標題\n**重點內容** 已完成")
        assert ok is True
        mock_notifier.send_critical.assert_called_once()
        kwargs = mock_notifier.send_critical.call_args.kwargs
        assert kwargs["tag"] == main._UNREAD_ALERT_TAG
        assert kwargs["volume"] == 0.0
        assert "測試標題" in kwargs["message"]
        assert "#" not in kwargs["message"]
        assert "*" not in kwargs["message"]

        # 2. 回到前景讀取 -> 自動撤回唯一重要通知
        cleared = main._clear_app_unread_alert()
        assert cleared is True
        mock_notifier.clear.assert_called_once_with(tag=main._UNREAD_ALERT_TAG)

        # 3. 再次呼叫（已無未讀）不應重複撤回
        mock_notifier.clear.reset_mock()
        assert main._clear_app_unread_alert() is False
        mock_notifier.clear.assert_not_called()


def test_api_app_state_endpoint():
    client = TestClient(main.app)
    with patch("main.verify_token", return_value=True):
        main.app.dependency_overrides[main.verify_token] = lambda: True
        try:
            resp_bg = client.post("/api/app/state", json={"active": False})
            assert resp_bg.status_code == 200
            assert resp_bg.json()["active"] is False
            assert main._APP_STATE["active"] is False

            resp_fg = client.post("/api/app/state", json={"active": True})
            assert resp_fg.status_code == 200
            assert resp_fg.json()["active"] is True
            assert main._APP_STATE["active"] is True
        finally:
            main.app.dependency_overrides.pop(main.verify_token, None)


def test_internal_unread_notify_and_task_manager_unified_channel():
    import task_manager

    client = TestClient(main.app)
    main.app.dependency_overrides[main.verify_token] = lambda: True
    try:
        with main._APP_STATE_LOCK:
            main._APP_STATE["active"] = True
            main._APP_STATE["has_unread_alert"] = False

        # App 在前景時，背景任務通知應略過不打擾
        resp_fg = client.post("/api/internal/unread-notify", json={"title": "CI", "message": "ok"})
        assert resp_fg.status_code == 200
        assert resp_fg.json()["sent"] is False

        # App 在背景時，應發送唯一靜音重要通知
        main._APP_STATE["active"] = False
        with patch("main._notify_app_unread_reply", return_value=True) as mock_notify:
            resp_bg = client.post("/api/internal/unread-notify", json={"title": "✅ CI 監控", "message": "通過"})
            assert resp_bg.status_code == 200
            assert resp_bg.json()["sent"] is True
            mock_notify.assert_called_once_with("通過", title="✅ CI 監控")
    finally:
        main.app.dependency_overrides.pop(main.verify_token, None)

    # 預設 iOS 背景回報通道應完全不走 Telegram，統一走 iOS 通道
    with patch.object(task_manager, "_send_telegram_notification") as mock_tg, \
         patch.object(task_manager, "_send_ios_notification", return_value=True) as mock_ios:
        task_manager._dispatch_notifications("ios", "CI 測試", "task_1", 0, False, 1.5, "ok")
        mock_tg.assert_not_called()
        mock_ios.assert_called_once()


def test_api_herdr_agents_endpoint():
    import json
    import subprocess

    assert main._extract_model_from_terminal_text("模型: Gemini 3.8 Flash (High) │ 上下文: 13.3%") == "Gemini 3.8 Flash (High)"
    assert main._extract_model_from_terminal_text("> /model\n  ⎿  Model set to Gemini 3.8 Flash (Medium)") == "Gemini 3.8 Flash (Medium)"
    assert main._extract_model_from_terminal_text(" 󰵗 · 󰪣 Muse Spark 1.3 (C) · ~/Workspace/trading_system · 9.2%/1M") == "Muse Spark 1.3 (C)"

    fake_payload = {
        "result": {
            "agents": [
                {
                    "agent": "omp",
                    "agent_status": "idle",
                    "cwd": "/tmp/trading_system",
                    "pane_id": "w12:p1",
                    "focused": False,
                },
                {
                    "agent": "agy",
                    "agent_status": "busy",
                    "cwd": "/tmp/finlab_assistant",
                    "name": "finlab-gemini",
                    "pane_id": "w14:p1",
                    "focused": True,
                },
            ]
        }
    }
    fake_proc = MagicMock(returncode=0, stdout=json.dumps(fake_payload), stderr="")

    client = TestClient(main.app)
    main.app.dependency_overrides[main.verify_token] = lambda: True
    try:
        with patch.object(subprocess, "run", return_value=fake_proc), \
             patch("main._detect_herdr_agent_model", side_effect=["Muse Spark 1.3 (C)", "Gemini 3.8 Flash (High)"]):
            resp = client.get("/api/herdr/agents")
        assert resp.status_code == 200
        agents = resp.json()["agents"]
        assert len(agents) == 2
        assert agents[0]["project"] == "trading_system"
        assert agents[0]["engine"] == "omp"
        assert agents[0]["model"] == "Muse Spark 1.3 (C)"
        assert agents[0]["status"] == "idle"
        assert agents[1]["name"] == "finlab-gemini"
        assert agents[1]["model"] == "Gemini 3.8 Flash (High)"
        assert agents[1]["focused"] is True
    finally:
        main.app.dependency_overrides.pop(main.verify_token, None)


def test_pending_action_queue_lifecycle(tmp_path):
    import subprocess
    from config import settings

    orig_data_dir = settings.DATA_DIR
    settings.DATA_DIR = tmp_path
    client = TestClient(main.app)
    main.app.dependency_overrides[main.verify_token] = lambda: True
    try:
        # 1. 新增待決策項目
        resp_create = client.post("/api/actions/pending", json={
            "agent": "w13:p1",
            "title": "market-ticker · agy",
            "question": "Q1: 請選擇方案？",
            "options": ["選項 1: 同意", "選項 2: 微調"],
            "source": "herdr:w13:p1",
        })
        assert resp_create.status_code == 200
        assert resp_create.json()["count"] == 1
        action_id = resp_create.json()["action"]["id"]

        # 2. 查詢列表
        resp_list = client.get("/api/actions/pending")
        assert resp_list.status_code == 200
        assert resp_list.json()["count"] == 1
        assert resp_list.json()["actions"][0]["options"] == ["選項 1: 同意", "選項 2: 微調"]

        # 3. 回覆並透過 relay 寫回、移出佇列
        fake_proc = MagicMock(returncode=0, stdout="ok", stderr="")
        with patch.object(subprocess, "run", return_value=fake_proc) as mock_run:
            resp_resolve = client.post(f"/api/actions/pending/{action_id}/resolve", json={
                "answer": "選項 1: 同意",
                "dismiss": False,
            })
        assert resp_resolve.status_code == 200
        assert resp_resolve.json()["relayed"] is True
        assert resp_resolve.json()["count"] == 0
        mock_run.assert_called_once()
    finally:
        main.app.dependency_overrides.pop(main.verify_token, None)
        settings.DATA_DIR = orig_data_dir


def test_pending_action_brain_self_contained_context(tmp_path):
    import threading
    from config import settings

    orig_data_dir = settings.DATA_DIR
    settings.DATA_DIR = tmp_path
    client = TestClient(main.app)
    main.app.dependency_overrides[main.verify_token] = lambda: True
    try:
        resp_create = client.post("/api/actions/pending", json={
            "agent": "brain:restaurant_booking",
            "title": "主大腦確認 · 餐廳訂位",
            "question": "請問要訂哪一間分店？",
            "options": ["竹北店", "新竹巨城店"],
            "source": "brain",
            "context_prompt": "主人稍早要求訂明天晚上 7 點 2 位大人的鼎泰豐。",
        })
        assert resp_create.status_code == 200
        action = resp_create.json()["action"]
        assert action["context_prompt"] == "主人稍早要求訂明天晚上 7 點 2 位大人的鼎泰豐。"

        dispatched = {}

        def fake_chat(req_obj, *_args, **_kwargs):
            dispatched["query"] = req_obj.query
            dispatched["client"] = req_obj.client

        class ImmediateThread:
            def __init__(self, target=None, args=(), daemon=None):
                self._target = target
                self._args = args

            def start(self):
                if self._target:
                    self._target(*self._args)

        with patch.object(main, "chat", side_effect=fake_chat), \
             patch.object(threading, "Thread", ImmediateThread):
            resp_resolve = client.post(f"/api/actions/pending/{action['id']}/resolve", json={
                "answer": "竹北店",
                "dismiss": False,
            })

        assert resp_resolve.status_code == 200
        body = resp_resolve.json()
        assert body["relayed"] is True
        assert body["dispatched_to"] == "brain"
        assert body["count"] == 0
        assert "鼎泰豐" in dispatched["query"]
        assert "請問要訂哪一間分店？" in dispatched["query"]
        assert "竹北店" in dispatched["query"]
        assert main._clean_history_query(dispatched["query"]) == "已決策（主大腦確認 · 餐廳訂位）：竹北店"
    finally:
        main.app.dependency_overrides.pop(main.verify_token, None)
        settings.DATA_DIR = orig_data_dir


def test_herdr_dispatch_hub_lifecycle_followup_and_archive(tmp_path):
    """驗證 Herdr 督工抽屜全週期：執行中進度 -> 待決策解鎖 -> 完工待檢閱 -> 同卡多輪續派 -> 結案歸檔與歷史續派。"""
    import subprocess
    from config import settings

    orig_data_dir = settings.DATA_DIR
    settings.DATA_DIR = tmp_path
    client = TestClient(main.app)
    main.app.dependency_overrides[main.verify_token] = lambda: True
    try:
        # 1. 派工啟動 (working)
        r1 = client.post("/api/actions/pending", json={
            "agent": "w13:p1",
            "title": "market-ticker · agy · w13:p1",
            "question": "🔨 工人正在執行任務...",
            "status": "working",
            "task_prompt": "實作平行抓取報價與單元測試",
            "elapsed_seconds": 35,
            "tool_count": 4,
            "tool_calls": ["read_file", "edit_file", "run_command"],
            "live_preview": "正在執行 pytest...",
            "terminal_tail": "4 passed in 0.82s",
        })
        assert r1.status_code == 200
        body1 = r1.json()
        assert body1["working_count"] == 1
        assert body1["attention_count"] == 0
        action_id = body1["action"]["id"]

        # 2. 中途卡住請示 (waiting_decision)
        r2 = client.post("/api/actions/pending", json={
            "agent": "w13:p1",
            "title": "market-ticker · agy · w13:p1",
            "question": "【背景】報價模組已完成\n是否啟用快取？",
            "options": ["選項 1：啟用", "選項 2：不啟用"],
            "status": "waiting_decision",
        })
        assert r2.status_code == 200
        body2 = r2.json()
        assert body2["action"]["id"] == action_id
        assert body2["action"]["task_prompt"] == "實作平行抓取報價與單元測試"
        assert body2["attention_count"] == 1
        assert body2["working_count"] == 0

        # 3. 主人點擊選項解鎖 -> 卡片不消失，轉回 working 狀態
        fake_proc = MagicMock(returncode=0, stdout="ok", stderr="")
        with patch.object(subprocess, "run", return_value=fake_proc):
            r_unlock = client.post(f"/api/actions/pending/{action_id}/resolve", json={
                "answer": "選項 1：啟用",
                "dismiss": False,
            })
        assert r_unlock.status_code == 200
        b_unlock = r_unlock.json()
        assert b_unlock["count"] == 1
        assert b_unlock["actions"][0]["status"] == "working"
        assert b_unlock["working_count"] == 1
        assert b_unlock["attention_count"] == 0

        # 4. 驗收通過完工 (completed)
        summary_text = "✅ 完成項目\n- 完成平行抓取與快取機制\n🧪 驗證結果\n- pytest 6 passed"
        r3 = client.post("/api/actions/pending", json={
            "agent": "w13:p1",
            "title": "market-ticker · agy · w13:p1",
            "question": summary_text,
            "summary": summary_text,
            "status": "completed",
            "elapsed_seconds": 80,
            "tool_count": 7,
        })
        assert r3.status_code == 200
        assert r3.json()["attention_count"] == 1

        # 5. 主人直接在完工卡片輸入 Follow-up 續派第 2 輪
        with patch.object(subprocess, "run", return_value=fake_proc) as mock_dispatch:
            r_followup = client.post(f"/api/actions/pending/{action_id}/resolve", json={
                "answer": "再幫我加上超時重試機制",
                "dismiss": False,
                "action": "followup",
            })
        assert r_followup.status_code == 200
        b_fu = r_followup.json()
        assert b_fu["dispatched_to"] == "herdr_followup"
        card_r2 = b_fu["actions"][0]
        assert card_r2["status"] == "working"
        assert card_r2["round_no"] == 2
        assert card_r2["task_prompt"] == "再幫我加上超時重試機制"
        assert len(card_r2["rounds"]) == 1
        assert card_r2["rounds"][0]["round_no"] == 1
        assert "完成平行抓取" in card_r2["rounds"][0]["summary"]
        assert "dispatch" in mock_dispatch.call_args[0][0]

        # 6. 第 2 輪完工後點「結案歸檔」(dismiss=True) -> 移入 history 永久保存
        client.post("/api/actions/pending", json={
            "agent": "w13:p1",
            "title": "market-ticker · agy · w13:p1",
            "question": "✅ 完成項目\n- 新增超時重試\n🧪 驗證結果\n- pytest 8 passed",
            "status": "completed",
        })
        r_arch = client.post(f"/api/actions/pending/{action_id}/resolve", json={
            "answer": "",
            "dismiss": True,
        })
        assert r_arch.status_code == 200
        b_arch = r_arch.json()
        assert b_arch["count"] == 0
        assert len(b_arch["history"]) == 1
        assert b_arch["history"][0]["id"] == action_id
        assert b_arch["history"][0]["status"] == "archived"

        # 7. 從歷史紀錄卡片直接點擊續派第 3 輪 -> 自動喚醒回目前派工清單
        with patch.object(subprocess, "run", return_value=fake_proc):
            r_revive = client.post(f"/api/actions/pending/{action_id}/resolve", json={
                "answer": "幫我補上 Prometheus metrics",
                "dismiss": False,
                "action": "followup",
            })
        assert r_revive.status_code == 200
        b_rev = r_revive.json()
        assert b_rev["count"] == 1
        assert len(b_rev["history"]) == 0
        assert b_rev["actions"][0]["round_no"] == 3
        assert len(b_rev["actions"][0]["rounds"]) == 2
    finally:
        main.app.dependency_overrides.pop(main.verify_token, None)
        settings.DATA_DIR = orig_data_dir


def test_pending_action_ephemeral_auto_close_and_respawn_followup(tmp_path):
    """驗證 ephemeral 暫時派工在結案歸檔時自動關閉 Herdr 分頁，且歷史續派時自動重開新子代理。"""
    import json
    import subprocess
    from config import settings

    orig_data_dir = settings.DATA_DIR
    settings.DATA_DIR = tmp_path
    client = TestClient(main.app)
    main.app.dependency_overrides[main.verify_token] = lambda: True
    try:
        r_create = client.post("/api/actions/pending", json={
            "agent": "demo-omp-090000",
            "title": "demo · omp · w22:p1",
            "question": "✅ 完成項目\n- 已完成",
            "status": "completed",
            "task_prompt": "新增單元測試",
            "pane_id": "w22:p1",
            "ephemeral": True,
            "cwd": str(tmp_path),
        })
        assert r_create.status_code == 200
        act = r_create.json()["action"]
        assert act["pane_id"] == "w22:p1"
        assert act["ephemeral"] is True
        assert act["cwd"] == str(tmp_path)

        # 結案歸檔應自動執行 herdr_coordinator.py close --pane w22:p1
        close_proc = MagicMock(returncode=0, stdout="closed", stderr="")
        with patch.object(subprocess, "run", return_value=close_proc) as mock_close:
            r_arch = client.post(f"/api/actions/pending/{act['id']}/resolve", json={
                "answer": "",
                "dismiss": True,
            })
        assert r_arch.status_code == 200
        body_arch = r_arch.json()
        assert body_arch["pane_closed"] is True
        assert body_arch["history"][0]["pane_closed"] is True
        close_args = mock_close.call_args[0][0]
        assert "close" in close_args and "--pane" in close_args and "w22:p1" in close_args

        # 從已關窗的歷史卡片喚醒續派 -> 自動走 spawn-dispatch 重開新視窗
        respawn_stdout = json.dumps({"success": True, "agent": "demo-omp-090500", "pane_id": "w22:p9"})
        respawn_proc = MagicMock(returncode=0, stdout=respawn_stdout, stderr="")
        with patch.object(subprocess, "run", return_value=respawn_proc) as mock_respawn:
            r_fu = client.post(f"/api/actions/pending/{act['id']}/resolve", json={
                "answer": "補上錯誤處理",
                "dismiss": False,
                "action": "followup",
            })
        assert r_fu.status_code == 200
        body_fu = r_fu.json()
        assert body_fu["dispatched_to"] == "herdr_followup_respawn"
        assert body_fu["actions"][0]["agent"] == "demo-omp-090500"
        assert body_fu["actions"][0]["pane_id"] == "w22:p9"
        assert body_fu["actions"][0]["pane_closed"] is False
        assert "spawn-dispatch" in mock_respawn.call_args[0][0]
    finally:
        main.app.dependency_overrides.pop(main.verify_token, None)
        settings.DATA_DIR = orig_data_dir


def test_pending_action_reject_reason_and_abort(tmp_path):
    """驗證品管打回原因欄位持久化，以及一鍵中止派工 (action='abort') 歸檔並關窗。"""
    import json
    import subprocess
    from config import settings

    orig_data_dir = settings.DATA_DIR
    settings.DATA_DIR = tmp_path
    client = TestClient(main.app)
    main.app.dependency_overrides[main.verify_token] = lambda: True
    try:
        r1 = client.post("/api/actions/pending", json={
            "agent": "proj-omp-111111",
            "title": "proj · omp · w26:p1",
            "question": "🔁 監工品管未過，第 1/3 次打回重修中...",
            "status": "retrying",
            "task_prompt": "新增功能",
            "retry_count": 1,
            "max_retries": 3,
            "reject_reason": "缺少邊界條件單元測試",
            "pane_id": "w26:p1",
            "ephemeral": True,
            "watch_task_id": "task_20261129_111111",
        })
        assert r1.status_code == 200
        act = r1.json()["action"]
        assert act["reject_reason"] == "缺少邊界條件單元測試"
        assert act["watch_task_id"] == "task_20261129_111111"

        abort_stdout = json.dumps({"success": True, "pane_closed": True})
        abort_proc = MagicMock(returncode=0, stdout=abort_stdout, stderr="")
        with patch.object(subprocess, "run", return_value=abort_proc) as mock_abort:
            r_abort = client.post(f"/api/actions/pending/{act['id']}/resolve", json={
                "answer": "",
                "dismiss": False,
                "action": "abort",
            })
        assert r_abort.status_code == 200
        body = r_abort.json()
        assert body["dispatched_to"] == "aborted"
        assert body["pane_closed"] is True
        assert body["count"] == 0
        assert len(body["history"]) == 1
        assert body["history"][0]["aborted"] is True
        abort_cmd = mock_abort.call_args[0][0]
        assert "abort" in abort_cmd and "--watch-task-id" in abort_cmd and "--close-pane" in abort_cmd
    finally:
        main.app.dependency_overrides.pop(main.verify_token, None)
        settings.DATA_DIR = orig_data_dir


def test_herdr_projects_and_spawn_dispatch_api(tmp_path):
    """驗證 /api/herdr/projects 掃描工作區專案，以及 /api/herdr/spawn-dispatch 原子化派工端點。"""
    import json
    import subprocess
    from config import settings

    proj_a = tmp_path / "demo_alpha"
    (proj_a / ".git").mkdir(parents=True)
    (proj_a / "AGENTS.md").write_text("# Demo", encoding="utf-8")
    proj_b = tmp_path / "plain_dir"
    proj_b.mkdir()

    orig_data_dir = settings.DATA_DIR
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    client = TestClient(main.app)
    main.app.dependency_overrides[main.verify_token] = lambda: True
    try:
        with patch("main._get_herdr_workspace_root", return_value=tmp_path):
            r_proj = client.get("/api/herdr/projects")
        assert r_proj.status_code == 200
        projs = r_proj.json()["projects"]
        assert len(projs) == 1
        assert projs[0]["name"] == "demo_alpha"
        assert projs[0]["has_git"] is True
        assert projs[0]["has_agents_md"] is True

        fake_out = json.dumps({"success": True, "agent": "demo_alpha-omp-120000", "pane_id": "w30:p1"})
        fake_proc = MagicMock(returncode=0, stdout=fake_out, stderr="")
        with patch.object(subprocess, "run", return_value=fake_proc) as mock_run:
            r_spawn = client.post("/api/herdr/spawn-dispatch", json={
                "cwd": str(proj_a),
                "prompt": "補齊 API 單元測試",
                "kind": "omp",
            })
        assert r_spawn.status_code == 200
        body = r_spawn.json()
        assert body["status"] == "ok"
        assert body["agent"] == "demo_alpha-omp-120000"
        assert body["pane_id"] == "w30:p1"
        cmd = mock_run.call_args[0][0]
        assert "spawn-dispatch" in cmd and str(proj_a.resolve()) in cmd
    finally:
        main.app.dependency_overrides.pop(main.verify_token, None)
        settings.DATA_DIR = orig_data_dir


def test_herdr_agent_terminal_endpoint(tmp_path):
    """驗證 GET /api/herdr/agents/{agent}/terminal 回傳即時終端輸出、耗時與結構化工具軌跡，及查無代理回傳 404。"""
    from config import settings

    orig_data_dir = settings.DATA_DIR
    settings.DATA_DIR = tmp_path
    client = TestClient(main.app)
    main.app.dependency_overrides[main.verify_token] = lambda: True
    try:
        client.post("/api/actions/pending", json={
            "agent": "demo-omp-101010",
            "pane_id": "w12:p1",
            "title": "demo · omp · w12:p1",
            "question": "🔨 工人正在執行任務...",
            "status": "working",
            "elapsed_seconds": 42,
            "tool_count": 3,
            "tool_calls": ["read", "edit"],
            "terminal_tail": "fallback tail",
        })

        fake_agent = {
            "agent": "demo-omp-101010",
            "pane_id": "w12:p1",
            "agent_status": "working",
            "cwd": "/tmp/demo",
        }
        fake_turns = {
            "tool_calls": ["read", "edit", "bash"],
            "latest_reply": "正在跑測試",
        }
        with patch("scripts.herdr_coordinator.get_herdr_agent", return_value=fake_agent), \
             patch("scripts.herdr_coordinator.read_herdr_agent_visible", return_value="\x1b[32mRunning pytest...\x1b[0m\n3 passed in 0.12s"), \
             patch("scripts.herdr_coordinator.read_session_turns", return_value=fake_turns), \
             patch("main._detect_herdr_agent_model", return_value="Gemini-GW-LB/gemini-4-hydrogen"):
            resp = client.get("/api/herdr/agents/demo-omp-101010/terminal?lines=80")
        assert resp.status_code == 200
        body = resp.json()
        assert body["agent"] == "demo-omp-101010"
        assert body["pane_id"] == "w12:p1"
        assert body["status"] == "working"
        assert body["elapsed_seconds"] == 42
        assert body["tool_count"] == 3
        assert body["tool_calls"] == ["read", "edit", "bash"]
        assert "Running pytest..." in body["terminal"]
        assert "3 passed in 0.12s" in body["terminal"]
        assert body["is_live"] is True

        # 終端已離線時仍可從 pending_actions 回退讀取紀錄並回報 is_live=False
        with patch("scripts.herdr_coordinator.get_herdr_agent", return_value=None):
            resp_offline = client.get("/api/herdr/agents/demo-omp-101010/terminal")
        assert resp_offline.status_code == 200
        offline_body = resp_offline.json()
        assert offline_body["is_live"] is False
        assert offline_body["terminal"] == "fallback tail"
        assert offline_body["tool_calls"] == ["read", "edit"]

        # 完全不存在的 Agent 回傳 404
        with patch("scripts.herdr_coordinator.get_herdr_agent", return_value=None):
            resp_404 = client.get("/api/herdr/agents/nonexistent-agent/terminal")
        assert resp_404.status_code == 404
    finally:
        main.app.dependency_overrides.pop(main.verify_token, None)
        settings.DATA_DIR = orig_data_dir
