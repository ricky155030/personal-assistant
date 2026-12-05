import subprocess
import urllib.error
from unittest.mock import MagicMock

import agy_singleton
import common.stateless_llm as stateless_llm


def test_extract_quick_replies_skips_llm_without_question(monkeypatch):
    mock_run = MagicMock()
    monkeypatch.setattr(stateless_llm, "run_stateless", mock_run)

    assert agy_singleton.extract_quick_replies("已完成任務，全部測試通過。") == []
    mock_run.assert_not_called()


def test_extract_quick_replies_uses_stateless_llm_semantic_options(monkeypatch):
    mock_run = MagicMock(
        return_value='```json\n{"options": ["屋馬文心店", "屋馬崇德店", "屋馬文心店", "好"]}\n```'
    )
    monkeypatch.setattr(stateless_llm, "run_stateless", mock_run)

    opts = agy_singleton.extract_quick_replies("請問您想訂哪一間分店？", user_query="幫我訂屋馬")
    assert opts == ["屋馬文心店", "屋馬崇德店"]
    mock_run.assert_called_once()
    args, kwargs = mock_run.call_args
    assert "請問您想訂哪一間分店？" in args[0]
    assert "幫我訂屋馬" in args[0]
    assert kwargs["tier"] == "fast"
    assert kwargs["json_mode"] is True
    assert kwargs["timeout"] == 15


def test_extract_quick_replies_returns_empty_when_llm_declines(monkeypatch):
    monkeypatch.setattr(stateless_llm, "run_stateless", MagicMock(return_value='{"options": []}'))

    opts = agy_singleton.extract_quick_replies("目前機制是用正則抽取的，這樣清楚嗎？")
    assert opts == []


def test_extract_quick_replies_timeout_polite_ending_returns_empty(monkeypatch):
    monkeypatch.setattr(
        stateless_llm,
        "run_stateless",
        MagicMock(side_effect=subprocess.TimeoutExpired(cmd="agy", timeout=15)),
    )

    opts = agy_singleton.extract_quick_replies("以上是設定步驟，這樣清楚嗎？")
    assert opts == []


def test_extract_quick_replies_timeout_action_prompt_returns_fallback(monkeypatch):
    monkeypatch.setattr(
        stateless_llm,
        "run_stateless",
        MagicMock(side_effect=subprocess.TimeoutExpired(cmd="agy", timeout=15)),
    )

    opts = agy_singleton.extract_quick_replies("要幫您執行嗎？")
    assert opts == ["好，請執行", "先不用"]


def test_extract_quick_replies_direct_timeout_error_returns_fallback(monkeypatch):
    monkeypatch.setattr(
        stateless_llm,
        "run_stateless",
        MagicMock(side_effect=urllib.error.URLError("timed out")),
    )

    opts = agy_singleton.extract_quick_replies("要幫您執行嗎？")
    assert opts == ["好，請執行", "先不用"]


def test_extract_quick_replies_runtime_error_returns_empty(monkeypatch):
    monkeypatch.setattr(
        stateless_llm,
        "run_stateless",
        MagicMock(side_effect=RuntimeError("omp stateless exit=1")),
    )

    opts = agy_singleton.extract_quick_replies("要幫您執行嗎？")
    assert opts == []
