import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import main
import task_manager as tm
import sys

SCRIPTS_DIR = str((Path(__file__).resolve().parent.parent / "skills" / "browser-relay" / "scripts").resolve())
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)
import browser_relay


def test_discover_active_sessions_filters_blank_and_excludes_patrol_by_default(tmp_path):
    def fake_list_targets(self):
        if self.port == 9223:
            return [
                {"id": "t_blank", "type": "page", "url": "about:blank", "title": "Blank"},
                {"id": "t_ext", "type": "page", "url": "chrome-extension://abc/index.html", "title": "Ext"},
                {"id": "t_bg", "type": "service_worker", "url": "https://example.com/sw.js", "title": "SW"},
                {"id": "t_valid_1", "type": "page", "url": "https://inline.app/booking", "title": "Inline 訂位"},
            ]
        return [
            {"id": "t_chrome", "type": "page", "url": "chrome://newtab/", "title": "New Tab"},
            {"id": "t_patrol_1", "type": "page", "url": "https://seller.shopee.tw/portal/product/list/all", "title": "蝦皮賣家中心"},
        ]

    with patch.object(browser_relay.ChromeAssistantClient, "is_running", return_value=True), \
         patch.object(browser_relay.ChromeAssistantClient, "list_targets", fake_list_targets):
        sessions = browser_relay.ChromeAssistantClient.discover_active_sessions(include_thumbnails=False)

    assert len(sessions) == 1
    assert sessions[0]["session_id"] == "9223:t_valid_1"
    assert sessions[0]["instance"] == "interactive"


def test_takeover_and_resume_state_lifecycle(tmp_path):
    client = browser_relay.ChromeAssistantClient(port=9223, profile_dir=str(tmp_path / "prof"))
    client.takeover_state_file = tmp_path / "takeover_9223.json"

    assert client.wait_if_taken_over(poll_interval=0.01, max_wait=0.05) is False

    with patch.object(client, "is_running", return_value=False):
        paused = client.pause_for_takeover(tab="tab_abc", reason="手動驗證碼")
        assert paused["active"] is True
        assert paused["reason"] == "手動驗證碼"

        waited = client.wait_if_taken_over(poll_interval=0.01, max_wait=0.03)
        assert waited is True

        resumed = client.resume_from_takeover(stop_screencast=False)
        assert resumed["active"] is False
        assert resumed["reason"] == ""


def test_relative_coordinate_input_dispatch_math():
    class DummySession:
        def __init__(self):
            self.ws = None
            self.sent = []
            self.inserted = []
            self.keys = []
            self.eval_calls = 0

        def evaluate(self, expr, await_promise=True, timeout=10.0):
            self.eval_calls += 1
            return {"width": 1000, "height": 800}

        def send(self, method, params=None, timeout=10.0):
            self.sent.append((method, params))
            return {}

        def insert_text(self, text):
            self.inserted.append(text)

        def press_key(self, key):
            self.keys.append(key)

    dummy = DummySession()
    res = browser_relay.CDPSession.dispatch_relative_click(dummy, 0.25, 0.5, hold_ms=10)
    assert res["ok"] is True
    assert res["x"] == 250
    assert res["y"] == 400
    assert dummy.eval_calls == 1
    mouse_events = [p for m, p in dummy.sent if m == "Input.dispatchMouseEvent"]
    assert [e["type"] for e in mouse_events] == ["mouseMoved", "mousePressed", "mouseReleased"]

    # 有快取 Viewport 時不再阻塞呼叫 evaluate
    s_res = browser_relay.CDPSession.dispatch_relative_scroll(
        dummy, 0.5, 0.5, delta_x=0, delta_y=320, cached_viewport=(1440, 900)
    )
    assert s_res["ok"] is True
    assert s_res["x"] == 720
    assert s_res["y"] == 450
    assert dummy.eval_calls == 1


def test_screencast_cache_and_navigation_url_normalization(tmp_path):
    client = browser_relay.ChromeAssistantClient(port=9223, profile_dir=str(tmp_path / "prof"))
    client._update_stream_cache(
        "tab_cached",
        {
            "frame_b64": "ZmFrZV9qcGVn",
            "viewport_width": 1280,
            "viewport_height": 800,
            "url": "https://example.com",
            "title": "Example",
        },
    )
    with patch.object(client, "ensure_chrome"), \
         patch.object(client, "_pick_target", return_value={"id": "tab_cached", "url": "https://example.com", "title": "Example"}), \
         patch.object(client, "_ensure_screencast_worker"):
        frame = client.capture_screencast_frame(tab="tab_cached")
        assert frame["ok"] is True
        assert frame["frame_b64"] == "ZmFrZV9qcGVn"
        assert frame["viewport_width"] == 1280
        assert frame["viewport_height"] == 800

    assert browser_relay.ChromeAssistantClient.normalize_navigation_url("") == "https://www.google.com"
    assert browser_relay.ChromeAssistantClient.normalize_navigation_url("example.com") == "https://example.com"
    assert browser_relay.ChromeAssistantClient.normalize_navigation_url("新竹 美食 推薦") == (
        "https://www.google.com/search?q=%E6%96%B0%E7%AB%B9+%E7%BE%8E%E9%A3%9F+%E6%8E%A8%E8%96%A6"
    )


def test_close_session_tab_creates_keepalive_blank_and_blocks_patrol(tmp_path):
    patrol_client = browser_relay.ChromeAssistantClient(port=9227, profile_dir=str(tmp_path / "p9227"))
    try:
        patrol_client.close_session_tab("tab_p1")
        assert False, "Expected PermissionError for 9227"
    except PermissionError:
        pass

    client = browser_relay.ChromeAssistantClient(port=9223, profile_dir=str(tmp_path / "p9223"))
    created_urls = []
    with patch.object(client, "is_running", return_value=True), \
         patch.object(client, "close_target", return_value=True), \
         patch.object(client, "list_targets", return_value=[]), \
         patch.object(client, "create_background_target", side_effect=lambda url, background=True: created_urls.append(url) or "blank_1"):
        res = client.close_session_tab("tab_last")
        assert res["ok"] is True
        assert res["closed"] is True
        assert res["keepalive_created"] is True
        assert created_urls == ["about:blank"]


def test_browser_card_trigger_avoids_false_positives():
    assert main._is_real_browser_relay_action("📖 正在讀取檔案 (BrowserRelayTakeoverSheet.swift)...") is False
    assert main._is_real_browser_relay_action("🔍 正在檢索代碼 (browser_relay)...") is False
    assert main._is_real_browser_relay_action("⚙️ 正在執行系統指令...") is False
    assert main._is_real_browser_relay_action("🌐 正在開啟目標網頁並通關驗證盾...") is True
    assert main._is_real_browser_relay_action("🖱️ 正在點擊網頁元素...") is True


def test_fastapi_browser_relay_endpoints_and_tracked_task_match(tmp_path):
    tasks_file = tmp_path / "background_tasks.json"
    logs_dir = tmp_path / "task_logs"
    logs_dir.mkdir(parents=True)
    tasks_file.write_text(
        json.dumps([
            {
                "task_id": "task_inline_1",
                "pid": os.getpid(),
                "name": "Inline 餐廳自動訂位",
                "script": "skills/browser-relay/scripts/browser_relay.py",
                "status": "RUNNING",
                "category": "worker",
                "ttl_minutes": 0,
                "started_at": "2099-12-10 14:00:00",
            }
        ]),
        encoding="utf-8",
    )
    (tmp_path / "failed_tasks.json").write_text("[]", encoding="utf-8")

    fake_sessions = [
        {
            "session_id": "9223:tab_in",
            "target_id": "tab_in",
            "port": 9223,
            "instance": "interactive",
            "instance_label": "互動瀏覽器 (9223)",
            "title": "Inline 線上訂位",
            "url": "https://inline.app/booking",
            "active": True,
            "takeover_active": False,
            "thumbnail_url": None,
            "thumbnail_path": None,
        }
    ]

    client = TestClient(main.app)
    mgr = tm.TaskManager(tasks_json_path=tasks_file, task_logs_dir=logs_dir)
    with patch.object(tm, "task_manager", mgr), \
         patch("main.settings.API_KEY", ""), \
         patch("main._list_browser_sessions", return_value=fake_sessions):
        s_resp = client.get("/api/browser/sessions")
        assert s_resp.status_code == 200
        assert s_resp.json()["count"] == 1
        assert s_resp.json()["sessions"][0]["port"] == 9223

        t_resp = client.get("/api/tasks/tracked")
        assert t_resp.status_code == 200
        running = t_resp.json()["running"]
        assert len(running) == 1
        assert running[0]["browser_session"]["session_id"] == "9223:tab_in"

        bad_thumb = client.get("/api/browser/thumbnails/..%2Fsecret.jpg")
        assert bad_thumb.status_code in (400, 404)

        takeover_resp = client.post("/api/browser/takeover", json={"session_id": "9223:tab_in", "reason": "測試接手"})
        assert takeover_resp.status_code == 200
        assert takeover_resp.json()["takeover"]["active"] is True

        resume_resp = client.post("/api/browser/resume", json={"session_id": "9223:tab_in"})
        assert resume_resp.status_code == 200
        assert resume_resp.json()["takeover"]["active"] is False

        # 拒絕關閉 9227 背景巡檢實例
        forbid_close = client.post("/api/browser/sessions/close", json={"session_id": "9227:tab_patrol"})
        assert forbid_close.status_code == 403

    mock_relay = browser_relay.ChromeAssistantClient(port=9223, profile_dir=str(tmp_path / "p9223"))
    with patch("main.settings.API_KEY", ""), \
         patch("main._get_browser_relay_client", return_value=mock_relay), \
         patch.object(mock_relay, "close_session_tab", return_value={"ok": True, "closed": True, "target_id": "tab_in", "keepalive_created": True}), \
         patch.object(mock_relay, "open_session_tab", return_value={"session_id": "9223:tab_new", "target_id": "tab_new", "port": 9223, "instance": "interactive", "title": "Google", "url": "https://www.google.com"}), \
         patch.object(mock_relay, "navigate_tab", return_value={"ok": True, "action": "goto", "port": 9223, "target_id": "tab_new", "session_id": "9223:tab_new", "url": "https://www.google.com/search?q=test", "title": "test - Google 搜尋"}):
        ok_close = client.post("/api/browser/sessions/close", json={"session_id": "9223:tab_in"})
        assert ok_close.status_code == 200
        assert ok_close.json()["keepalive_created"] is True

        ok_open = client.post("/api/browser/sessions/open", json={"url": "https://www.google.com"})
        assert ok_open.status_code == 200
        assert ok_open.json()["session"]["session_id"] == "9223:tab_new"

        ok_nav = client.post("/api/browser/navigate", json={"session_id": "9223:tab_new", "action": "goto", "url": "test"})
        assert ok_nav.status_code == 200
        assert "search?q=test" in ok_nav.json()["url"]
