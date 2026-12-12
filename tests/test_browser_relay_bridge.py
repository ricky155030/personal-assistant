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
        frame_updated=True,
    )
    with patch.object(client, "ensure_chrome"), \
         patch.object(client, "_pick_target", return_value={"id": "tab_cached", "url": "https://example.com", "title": "Example"}), \
         patch.object(client, "_ensure_screencast_worker"):
        frame = client.capture_screencast_frame(tab="tab_cached")
        assert frame["ok"] is True
        assert frame["frame_b64"] == "ZmFrZV9qcGVn"
        assert frame["viewport_width"] == 1280
        assert frame["viewport_height"] == 800
        assert frame["frame_updated_at"] > 0
        assert len(frame["frame_hash"]) == 16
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


def test_overlay_collision_auto_dismisses_low_risk_and_retries(tmp_path):
    client = browser_relay.ChromeAssistantClient(port=9223, profile_dir=str(tmp_path / "p9223"))
    client.takeover_state_file = tmp_path / "takeover_9223.json"

    calls = []

    class FakeSession:
        def call_function(self, fn_declaration, *args, await_promise=True, timeout=15.0):
            payload = args[0]
            calls.append(dict(payload))
            if payload.get("op") == "click" and len([c for c in calls if c.get("op") == "click"]) == 1:
                return {
                    "ok": False,
                    "blocked": True,
                    "overlay": {
                        "blocked": True,
                        "hitTag": "div",
                        "containerTag": "div",
                        "text": "本網站使用 Cookie 以提升瀏覽體驗",
                        "buttons": [{"text": "全部接受", "x": 500, "y": 600}],
                    },
                    "x": 320,
                    "y": 420,
                }
            if payload.get("op") == "dismiss_overlay":
                return {"ok": True, "dismissed": True, "method": "click_button", "button": payload.get("button_text")}
            return {"ok": True, "x": 320, "y": 420}

        def press_key(self, key="Enter"):
            calls.append({"op": "press_key", "key": key})

    session = FakeSession()
    with patch(
        "common.stateless_llm.run_stateless_json",
        return_value={"risk": "low_risk", "action": "click_button", "button_text": "全部接受", "reason": "Cookie 通知"},
    ) as mock_llm:
        res = client._js_dom_action(session, {"op": "click", "text": "開始預約"}, tab_id="tab_1")

    assert res["ok"] is True
    assert mock_llm.call_count == 1
    assert [c["op"] for c in calls] == ["click", "dismiss_overlay", "click"]
    assert client._read_takeover_state()["active"] is False


def test_overlay_collision_high_risk_triggers_takeover_brake(tmp_path):
    client = browser_relay.ChromeAssistantClient(port=9223, profile_dir=str(tmp_path / "p9223"))
    client.takeover_state_file = tmp_path / "takeover_9223.json"

    class FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def call_function(self, fn_declaration, *args, await_promise=True, timeout=15.0):
            return {
                "ok": False,
                "blocked": True,
                "overlay": {
                    "blocked": True,
                    "hitTag": "div",
                    "containerTag": "div",
                    "text": "確認刷卡付款 NT$ 3,680 並送出訂單",
                    "buttons": [{"text": "確認結帳", "x": 480, "y": 550}],
                },
                "x": 300,
                "y": 400,
            }

        def get_url(self):
            return "https://shop.example.com/checkout"

        def get_title(self):
            return "結帳確認"

    with patch.object(client, "ensure_chrome"), \
         patch.object(client, "is_running", return_value=False), \
         patch.object(client, "_pick_target", return_value={"id": "tab_pay", "url": "https://shop.example.com/checkout"}), \
         patch.object(client, "connect_target", return_value=FakeSession()):
        batch_res = client.batch_run([{"action": "click", "text": "下一步"}], tab="tab_pay")

    assert batch_res["ok"] is False
    assert batch_res["takeover_required"] is True
    assert batch_res["takeover"]["active"] is True
    assert client._read_takeover_state()["active"] is True


def test_non_native_dropdown_filters_visible_options_and_fast_fails(tmp_path):
    client = browser_relay.ChromeAssistantClient(port=9223, profile_dir=str(tmp_path / "p9223"))

    class FakeSession:
        def __init__(self, visible_opts):
            self.visible_opts = visible_opts
            self.calls = []

        def call_function(self, fn_declaration, *args, await_promise=True, timeout=15.0):
            payload = dict(args[0])
            self.calls.append(payload)
            if not payload.get("resolved_option"):
                return {
                    "ok": False,
                    "needs_semantic_select": True,
                    "visible_options": self.visible_opts,
                    "x": 200,
                    "y": 300,
                }
            if payload["resolved_option"] == "__NO_MATCH__":
                return {
                    "ok": False,
                    "error": f"找不到符合的可見下拉選項: {payload['value']}；當下可見選項: {json.dumps(self.visible_opts, ensure_ascii=False)}",
                    "visible_options": self.visible_opts,
                }
            return {"ok": True, "selected": payload["resolved_option"], "visible_options": self.visible_opts}

    # 語意匹配可視選項（僅擷取 offsetParent !== null 過濾後清單）
    s_match = FakeSession(["2 位成人", "4 位成人", "6 位成人"])
    with patch("common.stateless_llm.run_stateless", return_value="2"):
        ok_res = client._js_dom_action(s_match, {"op": "select", "selector": "#party-size", "value": "四人座"})
    assert ok_res["ok"] is True
    assert ok_res["selected"] == "4 位成人"

    # 無符合項目時立即拋錯並回傳當下可見清單，不等待 30 秒逾時
    s_miss = FakeSession(["11:30", "12:00", "18:00"])
    with patch("common.stateless_llm.run_stateless", return_value="0"):
        miss_res = client._js_dom_action(s_miss, {"op": "select", "selector": "#time-slot", "value": "21:30"})
    assert miss_res["ok"] is False
    assert "11:30" in miss_res["error"]
    assert miss_res["visible_options"] == ["11:30", "12:00", "18:00"]


def test_js_dom_action_once_executes_real_js_collision_and_offset_parent():
    import shutil
    import subprocess

    node_bin = shutil.which("node") or shutil.which("bun")
    assert node_bin, "需要 node 或 bun 以驗證內嵌 JS 邏輯"

    captured = {}

    class CaptureSession:
        def call_function(self, fn_declaration, *args, await_promise=True, timeout=15.0):
            captured["fn"] = fn_declaration
            return {"ok": True}

    client = browser_relay.ChromeAssistantClient(port=9223)
    client._js_dom_action_once(CaptureSession(), {"op": "click", "selector": "#btn"})
    fn_src = captured["fn"]

    harness = f"""
const assert = require('assert');
const domAction = ({fn_src});

function makeEl(tag, opts = {{}}) {{
  const el = {{
    tagName: tag.toUpperCase(),
    nodeType: 1,
    innerText: opts.text || '',
    textContent: opts.text || '',
    value: opts.value || '',
    offsetParent: opts.offsetParent !== undefined ? opts.offsetParent : {{}},
    parentElement: opts.parent || null,
    children: [],
    _style: Object.assign({{ display: 'block', visibility: 'visible', opacity: '1', position: 'static', zIndex: 'auto' }}, opts.style || {{}}),
    _rect: opts.rect || {{ left: 100, top: 100, width: 120, height: 40 }},
    _attrs: opts.attrs || {{}},
    clicked: false,
    scrollIntoView() {{}},
    getBoundingClientRect() {{ return this._rect; }},
    getAttribute(k) {{ return this._attrs[k] || null; }},
    querySelectorAll(sel) {{ return (opts.queryMap && opts.queryMap[sel]) || []; }},
    contains(other) {{ let c = other; while (c) {{ if (c === this) return true; c = c.parentElement; }} return false; }},
    click() {{ this.clicked = true; if (opts.onClick) opts.onClick(); }},
  }};
  return el;
}}

global.window = {{
  innerWidth: 1280,
  innerHeight: 800,
  getComputedStyle(el) {{ return el._style; }},
}};

// 1. 驗證 elementFromPoint 碰撞偵測與無標籤固定定位遮罩追溯
const targetBtn = makeEl('button', {{ text: '立即預約', rect: {{ left: 200, top: 300, width: 100, height: 40 }} }});
const dismissBtn = makeEl('button', {{ text: '關閉公告', rect: {{ left: 500, top: 200, width: 80, height: 32 }} }});
const modalBox = makeEl('div', {{
  text: '系統維護公告 關閉公告',
  style: {{ position: 'fixed', zIndex: '999' }},
  rect: {{ left: 150, top: 150, width: 500, height: 300 }},
  queryMap: {{
    'button, a[href], input[type="button"], input[type="submit"], [role="button"], [tabindex]': [dismissBtn],
  }},
}});
dismissBtn.parentElement = modalBox;
const modalInner = makeEl('p', {{ text: '系統維護公告', parent: modalBox }});

global.document = {{
  body: {{}},
  documentElement: {{}},
  querySelectorAll(sel) {{
    if (sel === '#book-btn') return [targetBtn];
    return [];
  }},
  elementFromPoint(x, y) {{
    assert.strictEqual(x, 250);
    assert.strictEqual(y, 320);
    return modalInner;
  }},
}};

const blockedRes = domAction({{ op: 'click', selector: '#book-btn' }});
assert.strictEqual(blockedRes.ok, false);
assert.strictEqual(blockedRes.blocked, true);
assert.strictEqual(blockedRes.overlay.buttons[0].text, '關閉公告');

// 2. 驗證非原生下拉選單過濾 offsetParent === null 的隱藏選項
const trigger = makeEl('div', {{ text: '選擇時段', attrs: {{ role: 'combobox' }} }});
const hiddenOpt = makeEl('div', {{ text: '10:00 (已額滿隱藏)', offsetParent: null }});
const visibleOpt1 = makeEl('div', {{ text: '18:30 晚餐時段', offsetParent: {{}} }});
const visibleOpt2 = makeEl('div', {{ text: '20:00 宵夜時段', offsetParent: {{}} }});

global.document = {{
  body: {{}},
  documentElement: {{}},
  querySelectorAll(sel) {{
    if (sel === '#custom-dd') return [trigger];
    if (sel.includes('[role="option"]')) return [hiddenOpt, visibleOpt1, visibleOpt2];
    return [];
  }},
  elementFromPoint() {{ return trigger; }},
}};

const ddRes = domAction({{ op: 'select', selector: '#custom-dd', value: '午餐時段' }});
assert.strictEqual(ddRes.ok, false);
assert.strictEqual(ddRes.needs_semantic_select, true);
assert.deepStrictEqual(ddRes.visible_options, ['18:30 晚餐時段', '20:00 宵夜時段']);
"""
    proc = subprocess.run([node_bin, "-e", harness], capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, f"JS 執行驗證失敗: {proc.stderr}"


def test_inject_relative_input_skips_target_scan_and_activate_when_screencast_active(tmp_path):
    import threading

    client = browser_relay.ChromeAssistantClient(port=9223, profile_dir=str(tmp_path / "p9223"))
    tid = "tab_stream_fast_1"
    key = client._stream_key(tid)

    class AliveThread:
        def is_alive(self):
            return True

    class FakeCDPSession:
        created_urls = []
        sent_methods = []
        click_calls = []
        scroll_calls = []

        def __init__(self, ws_url, timeout=15.0):
            self.ws_url = ws_url
            self.timeout = timeout
            FakeCDPSession.created_urls.append(ws_url)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def send(self, method, params=None, timeout=None):
            FakeCDPSession.sent_methods.append((method, params))
            return {}

        def dispatch_relative_click(self, norm_x, norm_y, button="left", click_count=1, hold_ms=50, cached_viewport=None):
            FakeCDPSession.click_calls.append((norm_x, norm_y, hold_ms, cached_viewport))
            vw, vh = cached_viewport or (1280, 800)
            return {"ok": True, "x": round(norm_x * vw, 1), "y": round(norm_y * vh, 1), "viewport_width": vw, "viewport_height": vh}

        def dispatch_relative_scroll(self, norm_x, norm_y, delta_x=0.0, delta_y=0.0, cached_viewport=None):
            FakeCDPSession.scroll_calls.append((norm_x, norm_y, delta_x, delta_y, cached_viewport))
            vw, vh = cached_viewport or (1280, 800)
            return {
                "ok": True,
                "x": round(norm_x * vw, 1),
                "y": round(norm_y * vh, 1),
                "delta_x": delta_x,
                "delta_y": delta_y,
                "viewport_width": vw,
                "viewport_height": vh,
            }

    stop_evt = threading.Event()
    with client._stream_lock:
        client._stream_workers[key] = {"stop_event": stop_evt, "last_poll": 9999999999.0, "thread": AliveThread()}
    client._update_stream_cache(
        tid,
        {
            "viewport_width": 1280,
            "viewport_height": 800,
            "ws_url": f"ws://127.0.0.1:9223/devtools/page/{tid}",
        },
    )

    try:
        with patch.object(client, "ensure_chrome", side_effect=AssertionError("should skip ensure_chrome")) as mock_ensure, \
             patch.object(client, "_pick_target", side_effect=AssertionError("should skip _pick_target")) as mock_pick, \
             patch.object(client, "list_targets", side_effect=AssertionError("should skip list_targets")) as mock_list, \
             patch.object(client, "activate_target", side_effect=AssertionError("should skip activate_target")) as mock_activate, \
             patch.object(browser_relay, "CDPSession", FakeCDPSession):
            click_res = client.inject_relative_input(tab=tid, kind="click", x=0.5, y=0.25, hold_ms=50)
            long_press_res = client.inject_relative_input(tab=tid, kind="long_press", x=0.25, y=0.5)
            scroll_res = client.inject_relative_input(tab=tid, kind="scroll", x=0.5, y=0.5, delta_x=0.0, delta_y=240.0)

        assert mock_ensure.call_count == 0
        assert mock_pick.call_count == 0
        assert mock_list.call_count == 0
        assert mock_activate.call_count == 0
        assert not any(m == "Page.bringToFront" for m, _ in FakeCDPSession.sent_methods)

        assert click_res["ok"] is True
        assert click_res["x"] == 640.0 and click_res["y"] == 200.0
        assert click_res["target_id"] == tid
        assert long_press_res["ok"] is True
        assert FakeCDPSession.click_calls == [
            (0.5, 0.25, 50, (1280, 800)),
            (0.25, 0.5, 650, (1280, 800)),
        ]
        assert scroll_res["ok"] is True
        assert scroll_res["delta_y"] == 240.0
        assert FakeCDPSession.scroll_calls == [(0.5, 0.5, 0.0, 240.0, (1280, 800))]
        assert FakeCDPSession.created_urls == [f"ws://127.0.0.1:9223/devtools/page/{tid}"] * 3
    finally:
        with client._stream_lock:
            client._stream_workers.pop(key, None)
            client._stream_cache.pop(key, None)


def test_inject_relative_input_uses_pick_and_activate_without_screencast(tmp_path):
    client = browser_relay.ChromeAssistantClient(port=9223, profile_dir=str(tmp_path / "p9223"))
    tid = "tab_cold_no_stream"
    key = client._stream_key(tid)

    class FakeSession:
        def __init__(self):
            self.sent = []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def send(self, method, params=None, timeout=None):
            self.sent.append((method, params))
            return {}

        def dispatch_relative_click(self, norm_x, norm_y, button="left", click_count=1, hold_ms=50, cached_viewport=None):
            return {"ok": True, "x": 500.0, "y": 400.0, "viewport_width": 1000, "viewport_height": 800}

    fake_session = FakeSession()
    try:
        with patch.object(client, "ensure_chrome") as mock_ensure, \
             patch.object(client, "_pick_target", return_value={"id": tid}) as mock_pick, \
             patch.object(client, "activate_target", return_value=True) as mock_activate, \
             patch.object(client, "connect_target", return_value=fake_session) as mock_connect:
            res = client.inject_relative_input(tab=tid, kind="click", x=0.5, y=0.5, hold_ms=50)

        assert res["ok"] is True
        assert res["target_id"] == tid
        assert mock_ensure.call_count == 1
        assert mock_pick.call_count == 1
        assert mock_activate.call_count == 1
        mock_activate.assert_called_once_with(tid)
        assert mock_connect.call_count == 1
        assert any(m == "Page.bringToFront" for m, _ in fake_session.sent)
    finally:
        with client._stream_lock:
            client._stream_workers.pop(key, None)
            client._stream_cache.pop(key, None)


def test_takeover_desktop_portrait_viewport_override_and_resume_clear(tmp_path):
    client = browser_relay.ChromeAssistantClient(port=9223, profile_dir=str(tmp_path / "p9223"))
    client.takeover_state_file = tmp_path / "takeover_9223.json"

    sent_commands = []

    class FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def send(self, method, params=None, timeout=None):
            sent_commands.append((method, params))
            return {}

    w, h = client.compute_desktop_portrait_viewport(container_width=390, container_height=693.3)
    assert w == 1024
    assert h == 1820

    with patch.object(client, "is_running", return_value=True), \
         patch.object(client, "_pick_target", return_value={"id": "tab_vp_1", "url": "https://example.com", "title": "Example"}), \
         patch.object(client, "activate_target", return_value=True) as mock_act, \
         patch.object(client, "connect_target", return_value=FakeSession()), \
         patch.object(client, "stop_screencast") as mock_stop:
        paused = client.pause_for_takeover(
            tab="tab_vp_1",
            reason="測試直立視窗",
            container_width=390,
            container_height=693.3,
        )
        assert paused["active"] is True
        assert paused["viewport_width"] == 1024
        assert paused["viewport_height"] == 1820
        mock_act.assert_called_once_with("tab_vp_1")
        assert (
            "Emulation.setDeviceMetricsOverride",
            {"width": 1024, "height": 1820, "deviceScaleFactor": 1, "mobile": False},
        ) in sent_commands
        assert client._get_cached_viewport("tab_vp_1") == (1024, 1820)

        resumed = client.resume_from_takeover(stop_screencast=True)
        assert resumed["active"] is False
        assert resumed["tab_id"] == "tab_vp_1"
        assert ("Emulation.clearDeviceMetricsOverride", None) in sent_commands
        mock_stop.assert_called_once_with(tab="tab_vp_1")
        assert client._get_cached_viewport("tab_vp_1") is None


def test_inject_click_adopts_target_blank_popup_and_preserves_on_resume(tmp_path):
    client = browser_relay.ChromeAssistantClient(port=9223, profile_dir=str(tmp_path / "p9223"))
    client.takeover_state_file = tmp_path / "takeover_9223.json"

    with patch.object(client, "is_running", return_value=False):
        client.pause_for_takeover(tab="tab_orig", reason="人工接手", container_width=400, container_height=700)

    targets_seq = [
        [{"id": "tab_orig", "type": "page", "url": "https://shop.example.com", "title": "首頁"}],
        [
            {"id": "tab_orig", "type": "page", "url": "https://shop.example.com", "title": "首頁"},
            {"id": "tab_popup_2", "type": "page", "url": "https://shop.example.com/detail", "title": "商品詳情"},
        ],
    ]

    def fake_list_targets():
        return targets_seq.pop(0) if targets_seq else [
            {"id": "tab_orig", "type": "page", "url": "https://shop.example.com", "title": "首頁"},
            {"id": "tab_popup_2", "type": "page", "url": "https://shop.example.com/detail", "title": "商品詳情"},
        ]

    class FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def send(self, method, params=None, timeout=None):
            return {}

        def dispatch_relative_click(self, norm_x, norm_y, button="left", click_count=1, hold_ms=50, cached_viewport=None):
            return {"ok": True, "x": 512.0, "y": 350.0, "viewport_width": 1024, "viewport_height": 1792}

    closed_targets = []
    with patch.object(client, "ensure_chrome"), \
         patch.object(client, "is_running", return_value=True), \
         patch.object(client, "_pick_target", return_value={"id": "tab_orig"}), \
         patch.object(client, "list_targets", side_effect=fake_list_targets), \
         patch.object(client, "activate_target", return_value=True), \
         patch.object(client, "connect_target", return_value=FakeSession()), \
         patch.object(client, "_apply_viewport_override", return_value=True) as mock_vp, \
         patch.object(client, "_ensure_screencast_worker") as mock_stream, \
         patch.object(client, "close_target", side_effect=lambda tid: closed_targets.append(tid)):
        res = client.inject_relative_input(tab="tab_orig", kind="click", x=0.5, y=0.2)
        assert res["ok"] is True
        assert res["switched_tab"] is True
        assert res["target_id"] == "tab_popup_2"
        assert res["session_id"] == "9223:tab_popup_2"
        assert res["url"] == "https://shop.example.com/detail"
        assert res["title"] == "商品詳情"
        mock_vp.assert_called_once_with("tab_popup_2", 1024, 1792)
        mock_stream.assert_called_once()

        # 交還助理時保留新分頁不關閉
        with patch.object(client, "_clear_viewport_override", return_value=True), \
             patch.object(client, "stop_screencast"):
            resumed = client.resume_from_takeover(stop_screencast=True)
        assert resumed["active"] is False
        assert resumed["target_id"] == "tab_popup_2"
        assert closed_targets == []

    with client._stream_lock:
        client._stream_cache.pop("9223:tab_orig", None)


def test_screencast_frame_timestamp_separation_and_stale_fallback(tmp_path):
    import base64
    import threading
    import time

    client = browser_relay.ChromeAssistantClient(port=9223, profile_dir=str(tmp_path / "prof_stale"))
    tid = "tab_stale_1"
    key = client._stream_key(tid)

    # 1. 寫入初始畫格，記錄 frame_updated_at 與 frame_hash
    client._update_stream_cache(
        tid,
        {
            "frame_b64": "ZmFrZV9qcGVn",
            "frame_hash": "1111222233334444",
            "viewport_width": 1280,
            "viewport_height": 800,
            "url": "https://example.com/1",
            "title": "Page 1",
        },
        frame_updated=True,
    )
    with client._stream_lock:
        initial_frame_ts = client._stream_cache[key]["frame_updated_at"]

    # 2. 背景中繼資料刷新（frame_updated=False）不應改動 frame_updated_at 或 frame_hash
    time.sleep(0.02)
    client._update_stream_cache(
        tid,
        {
            "url": "https://example.com/2",
            "title": "Page 2",
            "viewport_width": 1280,
            "viewport_height": 800,
        },
        frame_updated=False,
    )
    with client._stream_lock:
        assert client._stream_cache[key]["frame_updated_at"] == initial_frame_ts
        assert client._stream_cache[key]["frame_hash"] == "1111222233334444"
        assert client._stream_cache[key]["updated_at"] > initial_frame_ts

    # 3. 模擬距上次實際畫格更新超過 2.5 秒：應自動重啟 Screencast worker 並觸發 Page.captureScreenshot 補幀
    stale_ts = time.time() - 3.0
    with client._stream_lock:
        client._stream_cache[key]["frame_updated_at"] = stale_ts
        old_stop = threading.Event()
        client._stream_workers[key] = {"stop_event": old_stop, "last_poll": time.time(), "thread": None}

    class FakeSnapSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def evaluate(self, expr, await_promise=False, timeout=3.0):
            return {"viewport_width": 1280, "viewport_height": 800, "url": "https://example.com/2", "title": "Page 2"}

        def send(self, method, params=None, timeout=8.0):
            assert method == "Page.captureScreenshot"
            return {"data": base64.b64encode(b"fresh_screenshot_bytes").decode("ascii")}

    try:
        with patch.object(client, "ensure_chrome"), \
             patch.object(client, "_pick_target", return_value={"id": tid, "url": "https://example.com/2", "title": "Page 2"}), \
             patch.object(client, "_ensure_screencast_worker") as mock_ensure_worker, \
             patch.object(client, "connect_target", return_value=FakeSnapSession()), \
             patch.object(client, "_encode_jpeg_60", side_effect=lambda raw, **kw: raw):
            res = client.capture_screencast_frame(tab=tid)

        assert old_stop.is_set() is True
        assert mock_ensure_worker.call_count == 2
        assert res["ok"] is True
        assert res["frame_b64"] == base64.b64encode(b"fresh_screenshot_bytes").decode("ascii")
        assert res["frame_updated_at"] > stale_ts + 2.5
        assert res["frame_hash"] != "1111222233334444"
        assert len(res["frame_hash"]) == 16
    finally:
        with client._stream_lock:
            client._stream_workers.pop(key, None)
            client._stream_cache.pop(key, None)

    # 4. 驗證 FastAPI /api/browser/screencast/frame 端點回傳 frame_updated_at 與 frame_hash
    api_client = TestClient(main.app)
    with patch("main.settings.API_KEY", ""), \
         patch("main._get_browser_relay_client", return_value=client), \
         patch.object(client, "ensure_chrome"), \
         patch.object(client, "_pick_target", return_value={"id": tid, "url": "https://example.com/2", "title": "Page 2"}), \
         patch.object(client, "_ensure_screencast_worker"):
        client._update_stream_cache(
            tid,
            {
                "frame_b64": "ZmFrZV9qcGVn",
                "frame_hash": "abcdef0123456789",
                "viewport_width": 1280,
                "viewport_height": 800,
                "url": "https://example.com/2",
                "title": "Page 2",
            },
            frame_updated=True,
        )
        try:
            resp = api_client.get("/api/browser/screencast/frame", params={"session_id": f"9223:{tid}"})
            assert resp.status_code == 200
            body = resp.json()
            assert body["frame_updated_at"] > 0
            assert body["frame_hash"] == "abcdef0123456789"
        finally:
            with client._stream_lock:
                client._stream_cache.pop(key, None)
