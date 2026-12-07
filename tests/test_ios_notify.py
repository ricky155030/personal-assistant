import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytest

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import scripts.ios_notify as ios_notify
from scripts.ios_notify import IOSNotifier, send_critical_alert


@pytest.mark.parametrize("mock_time", ["00:00", "03:30", "07:59", "2026-12-07T00:00:00", "2026-12-07T07:59:59"])
def test_quiet_hours_downgrades_to_standard_push(monkeypatch, mock_time):
    monkeypatch.setenv("IOS_NOTIFY_MOCK_TIME", mock_time)
    captured = {}

    notifier = IOSNotifier(hass_url="http://homeassistant.local:8123", hass_token="dummy_token", default_device="mobile_app_test")

    def fake_call(device, payload):
        captured["device"] = device
        captured["payload"] = payload
        return True

    monkeypatch.setattr(notifier, "_call_ha_notify", fake_call)
    ok = notifier.send_critical(
        title="測試通知",
        message="夜間降級為一般通知",
        url="https://example.com/post/1",
        volume=0.8,
        tag="test_tag_1",
    )

    assert ok is True
    assert captured["device"] == "mobile_app_test"
    payload = captured["payload"]
    assert payload["title"] == "測試通知"
    assert payload["message"] == "夜間降級為一般通知"

    data = payload["data"]
    assert data["url"] == "https://example.com/post/1"
    assert data["tag"] == "test_tag_1"
    assert data["push"] == {"sound": {"name": "default"}}
    assert "critical" not in data["push"]["sound"]
    assert "volume" not in data["push"]["sound"]
    assert "interruption-level" not in data["push"]


@pytest.mark.parametrize("mock_time", ["08:00", "12:30", "23:59", "2026-12-07T08:00:00", "2026-12-07T23:59:59"])
def test_daytime_keeps_critical_alert(monkeypatch, mock_time):
    monkeypatch.setenv("IOS_NOTIFY_MOCK_TIME", mock_time)
    captured = {}

    notifier = IOSNotifier(hass_url="http://homeassistant.local:8123", hass_token="dummy_token", default_device="mobile_app_test")
    monkeypatch.setattr(notifier, "_call_ha_notify", lambda d, p: captured.update({"device": d, "payload": p}) or True)

    ok = notifier.send_critical(
        title="日間重要通知",
        message="維持置頂",
        url="https://example.com/post/2",
        volume=0.5,
        tag="day_tag",
    )

    assert ok is True
    data = captured["payload"]["data"]
    assert data["push"]["sound"] == {
        "name": "default",
        "critical": 1,
        "volume": 0.5,
    }
    assert data["url"] == "https://example.com/post/2"
    assert data["tag"] == "day_tag"


@pytest.mark.parametrize("mock_time", ["00:00", "02:15", "07:59"])
def test_quiet_hours_force_critical_overrides_downgrade(monkeypatch, mock_time):
    monkeypatch.setenv("IOS_NOTIFY_MOCK_TIME", mock_time)
    captured = {}

    monkeypatch.setattr(
        ios_notify._client,
        "_call_ha_notify",
        lambda d, p: captured.update({"device": d, "payload": p}) or True,
    )

    ok = send_critical_alert(
        title="🚨 緊急安防警報",
        message="突破夜間限制",
        url="ha://dashboard/security",
        volume=0.0,
        tag="security_alert",
        force_critical=True,
    )

    assert ok is True
    data = captured["payload"]["data"]
    assert data["push"]["sound"] == {
        "name": "default",
        "critical": 1,
        "volume": 0.0,
    }
    assert data["url"] == "ha://dashboard/security"
    assert data["tag"] == "security_alert"


def test_send_live_and_clear_unaffected_during_quiet_hours(monkeypatch):
    monkeypatch.setenv("IOS_NOTIFY_MOCK_TIME", "03:00")
    calls = []
    notifier = IOSNotifier(hass_url="httphttp://homeassistant.local:8123", hass_token="dummy_token", default_device="mobile_app_test")
    monkeypatch.setattr(notifier, "_call_ha_notify", lambda d, p: calls.append((d, p)) or True)

    assert notifier.send_live(tag="live_1", title="進度", message="執行中", progress=50, progress_max=100) is True
    assert calls[-1][1]["data"]["push"]["interruption-level"] == "time-sensitive"

    assert notifier.clear(tag="live_1") is True
    assert calls[-1][1] == {"message": "clear_notification", "data": {"tag": "live_1"}}


def test_cli_critical_quiet_hours_and_force_critical(monkeypatch):
    monkeypatch.setenv("IOS_NOTIFY_MOCK_TIME", "02:30")
    captured_payloads = []

    monkeypatch.setattr(
        ios_notify._client,
        "_call_ha_notify",
        lambda d, p: captured_payloads.append(p) or True,
    )

    # 1) 預設夜間降級
    monkeypatch.setattr(
        sys,
        "argv",
        ["ios_notify.py", "critical", "--title", "夜間訊息", "--message", "內容", "--url", "https://example.com", "--tag", "t1"],
    )
    with pytest.raises(SystemExit) as exc1:
        ios_notify.main()
    assert exc1.value.code == 0
    p1 = captured_payloads[-1]
    assert p1["data"]["push"] == {"sound": {"name": "default"}}
    assert p1["data"]["url"] == "https://example.com"
    assert p1["data"]["tag"] == "t1"

    # 2) 帶 --force-critical 突破夜間限制
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "ios_notify.py",
            "critical",
            "--title",
            "夜間緊急",
            "--message",
            "警報",
            "--volume",
            "0.7",
            "--url",
            "https://example.com/alert",
            "--tag",
            "t2",
            "--force-critical",
        ],
    )
    with pytest.raises(SystemExit) as exc2:
        ios_notify.main()
    assert exc2.value.code == 0
    p2 = captured_payloads[-1]
    assert p2["data"]["push"]["sound"] == {"name": "default", "critical": 1, "volume": 0.7}
    assert p2["data"]["url"] == "https://example.com/alert"
    assert p2["data"]["tag"] == "t2"


def test_callers_pass_force_critical_true(monkeypatch):
    # 驗證 ha_smart_patrol 與 zigbee_watchdog 呼叫 send_critical_alert 時傳入 force_critical=True
    from scripts.ha_smart_patrol import HASmartPatrol
    import scripts.zigbee_watchdog as zw

    patrol_calls = []
    monkeypatch.setattr("scripts.ios_notify.send_critical_alert", lambda **kw: patrol_calls.append(kw) or True)
    monkeypatch.setattr("scripts.ha_smart_patrol.TELEGRAM_BOT_TOKEN", "dummy_tg")
    monkeypatch.setattr("scripts.ha_smart_patrol.TELEGRAM_CHAT_ID", "12345")

    class DummyResp:
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False

    with patch("urllib.request.urlopen", return_value=DummyResp()):
        patrol = HASmartPatrol()
        patrol.send_telegram_report({"lights": [], "media": [], "safety": ["離子夾"]}, has_hair_iron=True)

    assert len(patrol_calls) == 1
    assert patrol_calls[0]["force_critical"] is True

    zw_calls = []
    monkeypatch.setattr("scripts.ios_notify.send_critical_alert", lambda **kw: zw_calls.append(kw) or True)
    zw.notify_alert("🚨 Zigbee USB 接收器離線", "測試訊息", critical=True)
    assert len(zw_calls) == 1
    assert zw_calls[0]["force_critical"] is True
