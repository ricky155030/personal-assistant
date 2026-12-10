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


def test_discover_active_sessions_filters_blank_and_internal_urls(tmp_path):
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

    assert len(sessions) == 2
    assert sessions[0]["session_id"] == "9223:t_valid_1"
    assert sessions[0]["instance"] == "interactive"
    assert sessions[1]["session_id"] == "9227:t_patrol_1"
    assert sessions[1]["instance"] == "patrol"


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

        def evaluate(self, expr, await_promise=True, timeout=10.0):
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
    mouse_events = [p for m, p in dummy.sent if m == "Input.dispatchMouseEvent"]
    assert [e["type"] for e in mouse_events] == ["mouseMoved", "mousePressed", "mouseReleased"]

    s_res = browser_relay.CDPSession.dispatch_relative_scroll(dummy, 0.5, 0.5, delta_x=0, delta_y=320)
    assert s_res["ok"] is True
    assert s_res["x"] == 500
    assert s_res["y"] == 400


def test_fastapi_browser_relay_endpoints_and_tracked_task_match(tmp_path):
    tasks_file = tmp_path / "background_tasks.json"
    logs_dir = tmp_path / "task_logs"
    logs_dir.mkdir(parents=True)
    tasks_file.write_text(
        json.dumps([
            {
                "task_id": "task_shopee_1",
                "pid": os.getpid(),
                "name": "蝦皮特賣自動巡檢",
                "script": "skills/shopee-seller/scripts/shopee_patrol.py",
                "status": "RUNNING",
                "category": "monitor",
                "started_at": "2026-12-10 14:00:00",
            }
        ]),
        encoding="utf-8",
    )
    (tmp_path / "failed_tasks.json").write_text("[]", encoding="utf-8")

    fake_sessions = [
        {
            "session_id": "9227:tab_sp",
            "target_id": "tab_sp",
            "port": 9227,
            "instance": "patrol",
            "instance_label": "背景巡檢 (9227)",
            "title": "蝦皮賣家中心",
            "url": "https://seller.shopee.tw/portal/product/list/all",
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

        t_resp = client.get("/api/tasks/tracked")
        assert t_resp.status_code == 200
        running = t_resp.json()["running"]
        assert len(running) == 1
        assert running[0]["browser_session"]["session_id"] == "9227:tab_sp"

        bad_thumb = client.get("/api/browser/thumbnails/..%2Fsecret.jpg")
        assert bad_thumb.status_code in (400, 404)

        takeover_resp = client.post("/api/browser/takeover", json={"session_id": "9227:tab_sp", "reason": "測試接手"})
        assert takeover_resp.status_code == 200
        assert takeover_resp.json()["takeover"]["active"] is True

        resume_resp = client.post("/api/browser/resume", json={"session_id": "9227:tab_sp"})
        assert resume_resp.status_code == 200
        assert resume_resp.json()["takeover"]["active"] is False
