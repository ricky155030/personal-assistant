from unittest.mock import patch

import main as app_main


def test_get_usage_returns_context_window_and_ratio():
    fake_status = {
        "current_tokens": 225000,
        "limit": 1000000,
        "percent": 22.5,
        "current_model": "gemini-4-hydrogen-medium",
    }
    with patch.object(app_main.brain_router.get_engine(), "get_status", return_value=fake_status), patch(
        "quota_service.quota_service.get_quota_summary",
        return_value={"gemini": {}, "background_tasks": {}},
    ):
        res = app_main.get_usage(refresh=False)

    assert res["status"] == "ok"
    ctx = res["context"]
    assert ctx["current_tokens"] == 225000
    assert ctx["context_window_limit"] == 1000000
    assert ctx["context_usage_ratio"] == 0.225


def test_compact_context_returns_before_and_after_percentages():
    fake_compact = {
        "success": True,
        "before_tokens": 220000,
        "after_tokens": 40000,
    }
    fake_status = {
        "current_tokens": 40000,
        "limit": 1000000,
        "percent": 4.0,
    }
    with patch.object(app_main.brain_router.get_engine(), "compact_session", return_value=fake_compact), patch.object(
        app_main.brain_router.get_engine(), "get_status", return_value=fake_status
    ):
        res = app_main.compact_context(_authorized=True)

    assert res["status"] == "ok"
    compact = res["compact"]
    assert compact["success"] is True
    assert compact["context_window_limit"] == 1000000
    assert compact["before_pct"] == 22.0
    assert compact["after_pct"] == 4.0
