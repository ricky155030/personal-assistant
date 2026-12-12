import json
import sys
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import main
from omp_singleton import OmpBrainEngine


def test_omp_context_breakdown_empty_session(tmp_path, monkeypatch):
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "missing_agent"))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    eng = OmpBrainEngine()
    eng._session_dir = tmp_path / "sessions"
    eng._session_id = "non-existent-sid"
    eng._worker.session_id = "non-existent-sid"
    eng._last_tokens = 0
    eng._worker.last_tokens = 0

    data = eng.get_context_breakdown()
    assert data["status"] == "ok"
    assert data["engine"] == "omp"
    assert data["session_file_found"] is False
    assert len(data["layers"]) == 4
    layer_keys = [l["key"] for l in data["layers"]]
    assert layer_keys == ["system", "tools", "messages", "tool_outputs"]
    assert data["selected_item"] is None


def test_omp_context_breakdown_parses_jsonl_and_item_detail(tmp_path, monkeypatch):
    agent_dir = tmp_path / "agent"
    sess_dir = agent_dir / "sessions" / "-Workspace-test"
    sess_dir.mkdir(parents=True, exist_ok=True)
    sid = "01a24601-test-session"
    jsonl_file = sess_dir / f"2026-12-05T12-00-00-000Z_{sid}.jsonl"

    entries = [
        {"type": "session", "id": sid, "cwd": "/tmp"},
        {
            "type": "custom",
            "customType": "date-cwd-reminder",
            "id": "cust-1",
            "data": {"reminder": "Today: 2026-12-05"},
        },
        {
            "type": "message",
            "id": "msg-u1",
            "message": {
                "role": "user",
                "content": [{"type": "text", "text": "請幫我檢查目前大腦 Context 明細"}],
            },
        },
        {
            "type": "message",
            "id": "msg-a1",
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "好的，我來讀取 session 紀錄。"},
                    {"type": "toolCall", "name": "read", "arguments": {"path": "omp_singleton.py"}},
                ],
            },
        },
        {
            "type": "message",
            "id": "msg-tr1",
            "message": {
                "role": "toolResult",
                "toolName": "read",
                "content": [{"type": "text", "text": "A" * 7000}],
            },
        },
    ]
    jsonl_file.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in entries) + "\n", encoding="utf-8")

    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(agent_dir))
    eng = OmpBrainEngine()
    eng._session_dir = sess_dir
    eng._session_id = sid
    eng._worker.session_id = sid
    eng._last_tokens = 20000
    eng._worker.last_tokens = 20000

    overview = eng.get_context_breakdown()
    assert overview["session_file_found"] is True
    assert overview["total_tokens"] == 20000
    assert sum(l["tokens"] for l in overview["layers"]) == 20000
    assert overview["selected_item"] is None

    item_ids = {it["id"]: it for it in overview["items"]}
    assert "cust-1" in item_ids
    assert "msg-u1" in item_ids
    assert "msg-a1" in item_ids
    assert "msg-a1-tc" in item_ids
    assert "msg-tr1" in item_ids
    assert item_ids["msg-tr1"]["layer"] == "tool_outputs"

    # 按需展開單則原文並驗證截斷保護 (max_preview_chars = 6000)
    detail_resp = eng.get_context_breakdown(item_id="msg-tr1")
    selected = detail_resp["selected_item"]
    assert selected is not None
    assert selected["id"] == "msg-tr1"
    assert selected["char_count"] == 7000
    assert selected["truncated"] is True
    assert len(selected["content"]) == 6000


def test_brain_context_endpoint_auth_and_payload():
    client = TestClient(main.app)

    mock_payload = {
        "status": "ok",
        "engine": "omp",
        "session_id": "sess-12345678",
        "model": "Gemini-GW-1/gemini-4-hydrogen",
        "total_tokens": 12500,
        "context_limit": 1000000,
        "usage_percent": 1.3,
        "session_file_found": True,
        "layers": [
            {"key": "system", "label": "系統提示與規範", "description": "desc", "tokens": 5000, "percent": 40.0, "window_percent": 0.5, "item_count": 2},
            {"key": "tools", "label": "工具定義與環境", "description": "desc", "tokens": 4500, "percent": 36.0, "window_percent": 0.45, "item_count": 1},
            {"key": "messages", "label": "歷史對話輪次", "description": "desc", "tokens": 2000, "percent": 16.0, "window_percent": 0.2, "item_count": 2},
            {"key": "tool_outputs", "label": "工具呼叫與輸出", "description": "desc", "tokens": 1000, "percent": 8.0, "window_percent": 0.1, "item_count": 1},
        ],
        "items": [],
        "selected_item": {"id": "msg-1", "content": "hello", "char_count": 5, "truncated": False},
    }

    with patch.object(main.settings, "API_KEY", "test-secret-key"), patch.object(
        main.brain_router.get_engine(), "get_context_breakdown", return_value=mock_payload
    ) as mock_fn:
        unauth = client.get("/api/brain/context")
        assert unauth.status_code == 401

        res = client.get(
            "/api/brain/context?item_id=msg-1",
            headers={"X-Agent-Key": "test-secret-key"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["total_tokens"] == 12500
        assert body["selected_item"]["id"] == "msg-1"
        mock_fn.assert_called_once_with(item_id="msg-1", max_items=80)


def test_omp_context_breakdown_timestamps_durations_and_heavy_flag(tmp_path, monkeypatch):
    agent_dir = tmp_path / "agent"
    sess_dir = agent_dir / "sessions" / "-Workspace-test"
    sess_dir.mkdir(parents=True, exist_ok=True)
    sid = "01a24602-timing-session"
    jsonl_file = sess_dir / f"2026-12-12T04-00-00-000Z_{sid}.jsonl"

    entries = [
        {"type": "session", "id": sid, "timestamp": "2026-12-12T04:00:00.000Z", "cwd": "/tmp"},
        {
            "type": "message",
            "id": "msg-u1",
            "timestamp": "2026-12-12T04:00:05.000Z",
            "message": {
                "role": "user",
                "content": [{"type": "text", "text": "開始測試計時"}],
            },
        },
        {
            "type": "message",
            "id": "msg-a1",
            "timestamp": "2026-12-12T04:00:08.500Z",
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "執行工具查詢中"},
                    {"type": "toolCall", "id": "call_t1", "name": "bash", "arguments": {"command": "echo ok"}},
                ],
            },
        },
        {
            "type": "custom",
            "customType": "tool_execution_start",
            "id": "exec-1",
            "timestamp": "2026-12-12T04:00:08.600Z",
            "data": {"toolCallId": "call_t1", "toolName": "bash", "startedAt": "2026-12-12T04:00:08.600Z"},
        },
        {
            "type": "message",
            "id": "msg-tr1",
            "timestamp": "2026-12-12T04:00:11.100Z",
            "message": {
                "role": "toolResult",
                "toolCallId": "call_t1",
                "toolName": "bash",
                "content": [{"type": "text", "text": "X" * 65000}],
            },
        },
    ]
    jsonl_file.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in entries) + "\n", encoding="utf-8")

    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(agent_dir))
    eng = OmpBrainEngine()
    eng._session_dir = sess_dir
    eng._session_id = sid
    eng._worker.session_id = sid
    eng._last_tokens = 30000
    eng._worker.last_tokens = 30000

    overview = eng.get_context_breakdown()
    items_by_id = {it["id"]: it for it in overview["items"]}

    # 系統常駐項無台北時間戳且耗時標示常駐
    sys_core = items_by_id["sys-acp-core"]
    assert sys_core["timestamp_taipei"] is None
    assert sys_core["duration_seconds"] is None
    assert sys_core["duration_text"] == "常駐"

    # UTC 04:00:05 -> 台北時間 12:00:05
    u1 = items_by_id["msg-u1"]
    assert u1["timestamp_taipei"] == "12:00:05"
    assert u1["duration_seconds"] == 5.0
    assert u1["duration_text"] == "5.0s"

    # assistant 回覆相對於 user 耗時 3.5s
    a1 = items_by_id["msg-a1"]
    assert a1["timestamp_taipei"] == "12:00:08"
    assert a1["duration_seconds"] == 3.5
    assert a1["duration_text"] == "3.5s"

    # toolResult 對齊 tool_execution_start (08.600s -> 11.100s = 2.5s) 且超大內容觸發 is_heavy
    tr1 = items_by_id["msg-tr1"]
    assert tr1["timestamp_taipei"] == "12:00:11"
    assert tr1["duration_seconds"] == 2.5
    assert tr1["duration_text"] == "2.5s"
    assert tr1["percent"] > 10.0
    assert tr1["is_heavy"] is True
