"""Tests for streaming stage_buffer routing and intermediate narration demotion."""

from __future__ import annotations

import asyncio
import io
import json
from unittest.mock import MagicMock, patch

import main as app_main
from brain_engine import BaseBrainEngine, BrainRouter
from omp_singleton import OmpBrainEngine, OmpResidentWorker


def _collect_sse_events(payload: app_main.ChatRequest, stream_gen_factory) -> list[dict]:
    async def _run() -> list[dict]:
        with patch.object(app_main.personal_agent, "stream", side_effect=stream_gen_factory), patch.object(
            app_main, "_notify_app_unread_reply"
        ):
            resp = await app_main.voice_chat_stream(payload, _authorized=True)
            events: list[dict] = []
            async for raw in resp.body_iterator:
                text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                for line in text.splitlines():
                    if line.startswith("data: "):
                        events.append(json.loads(line[6:]))
            return events

    return asyncio.run(_run())


def test_voice_stream_single_stage_without_tools_emits_text_and_tts():
    def _fake_stream(query, client="ios-voice", media=None, level=None):
        yield ("thought", "先思考一下")
        yield ("text", "你好！")
        yield ("text", "今天天氣晴朗。")
        return {"status": "OK", "clean_reply": "你好！今天天氣晴朗。", "turn_id": 101}

    events = _collect_sse_events(
        app_main.ChatRequest(query="今天天氣如何", enable_tts=False),
        _fake_stream,
    )

    thought_deltas = [e["delta"] for e in events if e.get("type") == "thought_delta"]
    text_deltas = [e["delta"] for e in events if e.get("type") == "text_delta"]
    tts_sentences = [e["sentence"] for e in events if e.get("type") == "tts_sentence"]
    done_events = [e for e in events if e.get("type") == "done"]

    assert thought_deltas == ["先思考一下"]
    assert "".join(text_deltas) == "你好！今天天氣晴朗。"
    assert tts_sentences == ["你好！", "今天天氣晴朗。"]
    assert len(done_events) == 1
    assert done_events[0]["full_reply"] == "你好！今天天氣晴朗。"
    assert done_events[0]["turn_id"] == 101


def test_voice_stream_demotes_pre_tool_narration_to_thought_and_skips_tts():
    def _fake_stream(query, client="ios-voice", media=None, level=None):
        yield ("text", "正在幫您檢視行事曆，隨即查詢。")
        yield ("status", "執行工具：google-calendar")
        yield ("tool_done", "完成工具：google-calendar")
        yield ("text", "接著比對待買清單。")
        yield ("status", "執行工具：google-sheets")
        yield ("tool_done", "完成工具：google-sheets")
        yield ("text", "今晚七點有牙醫預約，待買清單還有牛奶。")
        return {
            "status": "OK",
            "clean_reply": "今晚七點有牙醫預約，待買清單還有牛奶。",
            "turn_id": 202,
        }

    events = _collect_sse_events(
        app_main.ChatRequest(query="查今晚行程與待買", enable_tts=False),
        _fake_stream,
    )

    thought_text = "".join(e["delta"] for e in events if e.get("type") == "thought_delta")
    text_deltas = [e["delta"] for e in events if e.get("type") == "text_delta"]
    tts_sentences = [e["sentence"] for e in events if e.get("type") == "tts_sentence"]
    status_events = [e for e in events if e.get("type") == "status"]
    done_events = [e for e in events if e.get("type") == "done"]

    assert "正在幫您檢視行事曆，隨即查詢。" in thought_text
    assert "接著比對待買清單。" in thought_text
    assert "".join(text_deltas) == "今晚七點有牙醫預約，待買清單還有牛奶。"
    assert tts_sentences == ["今晚七點有牙醫預約，待買清單還有牛奶。"]
    assert status_events[0].get("summary") == "正在幫您檢視行事曆，隨即查詢。"
    assert status_events[1].get("summary") == "接著比對待買清單。"
    assert done_events[0]["full_reply"] == "今晚七點有牙醫預約，待買清單還有牛奶。"


def test_voice_stream_cancelled_mid_stage_does_not_flush_buffered_text():
    def _fake_stream(query, client="ios-voice", media=None, level=None):
        yield ("text", "這段尚未確認完畢的中途文字")
        return {"status": "CANCELLED", "cancelled": True, "clean_reply": ""}

    events = _collect_sse_events(
        app_main.ChatRequest(query="測試取消", enable_tts=False),
        _fake_stream,
    )

    assert [e for e in events if e.get("type") == "text_delta"] == []
    assert [e for e in events if e.get("type") == "tts_sentence"] == []
    assert [e for e in events if e.get("type") == "done"] == []


def test_omp_resident_worker_demotes_pre_tool_narration_into_thought():
    worker = OmpResidentWorker("Gemini-GW-1/gemini-4-hydrogen")
    worker._is_ready = True
    worker.session_id = "sess-narration-1"
    worker._next_rpc_id = lambda: 42
    worker._save_session_state = lambda: None
    worker._build_prompt_blocks = lambda q, media=None: [{"type": "text", "text": q}]

    class DummyProc:
        def poll(self):
            return None

    worker.proc = DummyProc()

    def fake_send_rpc(payload):
        req_id = payload["id"]
        updates = [
            {"sessionUpdate": "agent_thought_chunk", "content": {"text": "原生思考鏈"}},
            {"sessionUpdate": "agent_message_chunk", "content": {"text": "我先幫您讀取設定檔。"}},
            {"sessionUpdate": "tool_call", "toolCallId": "tc-1", "title": "read", "status": "in_progress"},
            {"sessionUpdate": "tool_call_update", "toolCallId": "tc-1", "status": "completed"},
            {"sessionUpdate": "agent_message_chunk", "content": {"text": "設定檔檢查完成，一切正常。"}},
        ]
        for upd in updates:
            worker.stdout_queue.put({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {"sessionId": "sess-narration-1", "update": upd},
            })
        worker.stdout_queue.put({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"stopReason": "end_turn", "usage": {"inputTokens": 100, "outputTokens": 50, "totalTokens": 150}},
        })

    worker._send_rpc = fake_send_rpc

    gen = worker.send_query_stream("檢查設定")
    try:
        while True:
            next(gen)
    except StopIteration as stop_ex:
        result = stop_ex.value

    assert result["clean_reply"] == "設定檔檢查完成，一切正常。"
    assert result["thought"] == "原生思考鏈\n\n我先幫您讀取設定檔。"
    assert result["metadata"]["thought"] == "原生思考鏈\n\n我先幫您讀取設定檔。"


def test_omp_subprocess_demotes_pre_tool_narration_into_thought(tmp_path):
    eng = OmpBrainEngine()
    eng._session_dir = tmp_path / "omp_sessions"
    eng._session_state_path = tmp_path / "omp_session.json"

    events = [
        {"type": "session", "id": "sess-sub-1"},
        {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "準備執行查詢指令。"}},
        {"type": "tool_execution_start", "toolName": "bash"},
        {"type": "tool_execution_end", "toolName": "bash"},
        {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "查詢結果為 42。"}},
        {"type": "agent_end", "messages": [{"usage": {"input": 10, "output": 5, "totalTokens": 15}}]},
    ]
    fake_proc = MagicMock()
    fake_proc.stdout = io.StringIO("\n".join(json.dumps(e) for e in events) + "\n")
    fake_proc.stderr = io.StringIO("")
    fake_proc.returncode = 0
    fake_proc.poll.return_value = 0
    fake_proc.wait.return_value = 0

    with patch.object(eng, "_resolve_omp_bin", return_value="/usr/local/bin/omp"), patch(
        "omp_singleton.subprocess.Popen", return_value=fake_proc
    ):
        gen = eng._send_query_stream_subprocess("查數字")
        try:
            while True:
                next(gen)
        except StopIteration as stop_ex:
            result = stop_ex.value

    assert result["clean_reply"] == "查詢結果為 42。"
    assert result["thought"] == "準備執行查詢指令。"
    assert result["metadata"]["thought"] == "準備執行查詢指令。"


def test_brain_router_preserves_purified_reply_and_thought_in_history(tmp_path):
    class _DummyEngine(BaseBrainEngine):
        engine_id = "omp"
        display_name = "OMP"
        handles_own_postprocess = False

        def start(self, force_new_session: bool = False) -> None: ...
        def stop(self) -> None: ...
        def restart(self, force_new_session: bool = True) -> None: ...
        def cancel_active_turns(self, level=None) -> dict: return {}
        def compact_session(self, timeout: float = 45.0) -> dict: return {}
        def get_status(self) -> dict: return {}
        def get_available_models(self) -> list[dict]: return [{"id": "m1", "label": "M1"}]

        def send_query_stream(self, query, media=None, level=None, model_override=None):
            yield ("text", "過渡旁白")
            yield ("status", "執行工具：bash")
            yield ("text", "最終純淨回覆")
            return {
                "status": "OK",
                "clean_reply": "最終純淨回覆",
                "thought": "過渡旁白",
                "actions": ["engine:omp"],
                "metadata": {"model": "m1", "thought": "過渡旁白"},
            }

    router = BrainRouter(prefs_path=tmp_path / "prefs.json", history_path=tmp_path / "h.jsonl")
    router.register_engine(_DummyEngine())
    router.select_engine("omp", "m1")

    with patch("brain_engine.memory_manager.log_interaction", return_value=77) as mock_log:
        gen = router.send_query_stream("測試紀錄")
        try:
            while True:
                next(gen)
        except StopIteration as stop_ex:
            res = stop_ex.value

    assert res["clean_reply"] == "最終純淨回覆"
    assert res["turn_id"] == 77
    mock_log.assert_called_once()
    assert mock_log.call_args.args[1] == "最終純淨回覆"
    assert mock_log.call_args.kwargs["metadata"]["thought"] == "過渡旁白"


def test_brain_router_quick_replies_guard_and_empty_meta(tmp_path):
    class _NoMetaEngine(BaseBrainEngine):
        engine_id = "omp"
        display_name = "OMP"
        handles_own_postprocess = False

        def __init__(self, reply_text: str, preset_qr=None):
            self._reply_text = reply_text
            self._preset_qr = preset_qr

        def start(self, force_new_session: bool = False) -> None: ...
        def stop(self) -> None: ...
        def restart(self, force_new_session: bool = True) -> None: ...
        def cancel_active_turns(self, level=None) -> dict: return {}
        def compact_session(self, timeout: float = 45.0) -> dict: return {}
        def get_status(self) -> dict: return {}
        def get_available_models(self) -> list[dict]: return [{"id": "m1", "label": "M1"}]

        def send_query_stream(self, query, media=None, level=None, model_override=None):
            yield ("text", self._reply_text)
            res = {"status": "OK", "clean_reply": self._reply_text}
            if self._preset_qr is not None:
                res["quick_replies"] = self._preset_qr
            return res

    def _run_turn(engine: BaseBrainEngine):
        router = BrainRouter(prefs_path=tmp_path / "prefs.json", history_path=tmp_path / "h.jsonl")
        router.register_engine(engine)
        router.select_engine("omp", "m1")
        gen = router.send_query_stream("測試")
        try:
            while True:
                next(gen)
        except StopIteration as stop_ex:
            return stop_ex.value

    with patch("brain_engine.memory_manager.log_interaction", return_value=88), patch(
        "agy_singleton.extract_quick_replies", return_value=["繼續查看"]
    ) as mock_extract:
        # 1. meta 為空時仍應正常抽取 quick_replies
        res_empty_meta = _run_turn(_NoMetaEngine("要幫您繼續嗎？"))
        assert res_empty_meta["quick_replies"] == ["繼續查看"]
        assert res_empty_meta["metadata"]["quick_replies"] == ["繼續查看"]
        mock_extract.assert_called_once_with("要幫您繼續嗎？", "測試")

        # 2. clean_reply 為空時不應誤呼叫 extract_quick_replies
        mock_extract.reset_mock()
        res_empty_reply = _run_turn(_NoMetaEngine(""))
        assert "quick_replies" not in res_empty_reply
        mock_extract.assert_not_called()

        # 3. 引擎已回傳 quick_replies 時不應覆寫
        mock_extract.reset_mock()
        res_preset = _run_turn(_NoMetaEngine("完成設定", preset_qr=["引擎自帶選項"]))
        assert res_preset["quick_replies"] == ["引擎自帶選項"]
        mock_extract.assert_not_called()
