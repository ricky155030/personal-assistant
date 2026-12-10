import sys
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

BASE_DIR = Path(__file__).resolve().parent.parent
BROWSER_SCRIPTS_DIR = BASE_DIR / ".agents" / "skills" / "browser-relay" / "scripts"
if str(BROWSER_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(BROWSER_SCRIPTS_DIR))

import browser_relay


def test_dispatch_relative_click_includes_buttons_and_inject_focuses_tab():
    sent_events = []

    class FakeSession:
        def send(self, method, params=None, timeout=None):
            sent_events.append((method, params or {}))
            return {}

        def dispatch_relative_click(self, *args, **kwargs):
            return browser_relay.CDPSession.dispatch_relative_click(self, *args, **kwargs)

    client = browser_relay.ChromeAssistantClient(port=9223)
    fake_session = FakeSession()

    @contextmanager
    def _fake_connect(tid, timeout=10.0):
        yield fake_session

    with patch.object(client, "ensure_chrome"), \
         patch.object(client, "_pick_target", return_value={"id": "tab-123"}), \
         patch.object(client, "activate_target") as mock_activate, \
         patch.object(client, "connect_target", side_effect=_fake_connect), \
         patch.object(client, "_get_cached_viewport", return_value=(1280, 800)):
        res = client.inject_relative_input(tab="tab-123", kind="click", x=0.5, y=0.25)

    assert res["ok"] is True
    assert res["x"] == 640.0
    assert res["y"] == 200.0
    mock_activate.assert_called_once_with("tab-123")
    assert ("Page.bringToFront", {}) in sent_events
    pressed = [p for m, p in sent_events if m == "Input.dispatchMouseEvent" and p.get("type") == "mousePressed"]
    released = [p for m, p in sent_events if m == "Input.dispatchMouseEvent" and p.get("type") == "mouseReleased"]
    assert len(pressed) == 1 and pressed[0]["buttons"] == 1
    assert len(released) == 1 and released[0]["buttons"] == 0


def test_should_use_stealth_and_ref_cache_and_fast_batch(tmp_path, monkeypatch):
    monkeypatch.setattr(browser_relay, "TEMP_DIR", tmp_path)
    client = browser_relay.ChromeAssistantClient(port=9223)

    assert client._should_use_stealth("https://example.com/admin") is False
    assert client._should_use_stealth("https://seller.shopee.tw/portal") is True
    assert client._should_use_stealth("https://seller.shopee.tw/portal", fast=True) is False
    assert client._should_use_stealth("https://example.com/admin", stealth=True) is True

    client._save_ref_map("tab-9", [
        {"ref": "e1", "suggested": "#add-btn", "text": "新增商品", "label": "", "placeholder": "", "tag": "button"},
        {"ref": "e2", "suggested": 'placeholder="商品名稱"', "text": "", "label": "商品名稱", "placeholder": "商品名稱", "tag": "input"},
    ])
    p1 = client._apply_ref_to_payload("tab-9", {"op": "click"}, "1")
    assert p1["ref"] == "e1"
    assert p1["selector"] == "#add-btn"
    assert p1["text"] == "新增商品"

    p2 = client._apply_ref_to_payload("tab-9", {"op": "fill", "value": "測試商品"}, "e2")
    assert p2["ref"] == "e2"
    assert p2["label"] == "商品名稱"
    assert p2["placeholder"] == "商品名稱"

    # batch_run in fast mode should not sleep or run captcha checks
    fake_session = MagicMock()
    fake_session.get_url.return_value = "https://example.com/admin"

    @contextmanager
    def _fake_connect(tid, timeout=30.0):
        yield fake_session

    @contextmanager
    def _fake_lock(*args, **kwargs):
        yield

    with patch.object(client, "ensure_chrome"), \
         patch.object(client, "session_lock", side_effect=_fake_lock), \
         patch.object(client, "_pick_target", return_value={"id": "tab-9", "url": "https://example.com/admin"}), \
         patch.object(client, "connect_target", side_effect=_fake_connect), \
         patch.object(client, "wait_if_taken_over"), \
         patch.object(client, "_js_dom_action", return_value={"ok": True}) as mock_dom, \
         patch.object(client, "check_and_bypass_captcha") as mock_bypass, \
         patch.object(client, "capture_jpeg_thumbnail"), \
         patch("browser_relay.time.sleep") as mock_sleep:
        out = client.batch_run([
            {"action": "fill", "ref": "e2", "value": "奶瓶"},
            {"action": "click", "ref": "e1"},
        ])

    assert out["ok"] is True
    assert out["total_steps"] == 2
    assert len(out["logs"]) == 2
    assert mock_dom.call_args_list[0][0][1]["ref"] == "e2"
    assert mock_dom.call_args_list[1][0][1]["ref"] == "e1"
    mock_bypass.assert_not_called()
    mock_sleep.assert_not_called()
