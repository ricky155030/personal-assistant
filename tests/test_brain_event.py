from unittest.mock import patch

import main as app_main


def test_parse_brain_review_json():
    parsed = app_main._parse_brain_review_json(
        '```json\n{"verdict": "reject", "summary": "- 缺測試", "feedback": "補測試"}\n```',
        "fallback",
    )
    assert parsed == {"verdict": "REJECT", "summary": "- 缺測試", "feedback": "補測試"}

    plain = app_main._parse_brain_review_json("純文字摘要", "fallback")
    assert plain["verdict"] == "PASS"
    assert plain["summary"] == "純文字摘要"


def test_execute_brain_event_sync_review_and_summary():
    review_req = app_main.InternalBrainEventRequest(
        event_type="herdr_review",
        source="herdr:omp_1",
        title="專案 · 測試任務",
        task_prompt="修復登入",
        worker_output="已修復並跑過測試",
    )
    with patch.object(
        app_main.brain_router,
        "send_query",
        return_value=('{"verdict": "PASS", "summary": "✅ 修復完成", "feedback": ""}', ["engine:omp"], 0.1, 0.2),
    ):
        res = app_main._execute_brain_event_sync(review_req)

    assert res["status"] == "ok"
    assert res["handled_by_brain"] is True
    assert res["verdict"] == "PASS"
    assert res["summary"] == "✅ 修復完成"

    summary_req = app_main.InternalBrainEventRequest(
        event_type="task_summary",
        source="task:task_99",
        title="CI 監控",
        worker_output="所有測試綠燈",
        task_status="ok",
        exit_code=0,
        log_to_chat_history=True,
        notify_app=True,
    )
    with patch.object(
        app_main.brain_router,
        "send_query",
        return_value=("- CI 全部綠燈通過", ["engine:omp"], 0.1, 0.2),
    ), patch.object(app_main.memory_manager, "log_interaction") as mock_log, patch.object(
        app_main, "_notify_app_unread_reply"
    ) as mock_notify:
        s_res = app_main._execute_brain_event_sync(summary_req)

    assert s_res["status"] == "ok"
    assert s_res["handled_by_brain"] is True
    mock_log.assert_called_once()
    _, std_log_kwargs = mock_log.call_args
    assert std_log_kwargs["metadata"]["task_name"] == "CI 監控"
    assert std_log_kwargs["metadata"]["task_status"] == "ok"
    mock_notify.assert_called_once()


def test_brain_router_record_history_false_skips_omp_history_logging():
    from brain_engine import BaseBrainEngine, BrainRouter

    class _DummyOmpEngine(BaseBrainEngine):
        engine_id = "omp"
        handles_own_postprocess = False

        def start(self, force_new_session: bool = False) -> None: pass
        def stop(self) -> None: pass
        def restart(self, force_new_session: bool = True) -> None: pass
        def cancel_active_turns(self, level=None) -> dict: return {}
        def compact_session(self, timeout: float = 45.0) -> dict: return {}
        def get_status(self) -> dict: return {}
        def get_available_models(self) -> list: return []

        def send_query_stream(self, query: str, media=None, level=None, model_override=None):
            yield ("text", "統整完畢")
            return {"status": "OK", "clean_reply": "統整完畢", "actions": ["engine:omp"]}

    router = BrainRouter()
    router.register_engine(_DummyOmpEngine())
    router._active_engine_id = "omp"

    with patch("brain_engine.memory_manager.log_interaction") as mock_log:
        reply, _, _, _ = router.send_query("[系統內部事件] 測試", level="low", record_history=False)

    assert reply == "統整完畢"
    mock_log.assert_not_called()
    assert app_main._infer_history_source("[系統內部事件 · 背景作業]") == "background_report"


def test_brain_event_default_timeout_is_10_minutes():
    import inspect
    from scripts import herdr_coordinator as hc

    req = app_main.InternalBrainEventRequest()
    assert req.timeout_sec == 600.0
    assert hc.MAIN_BRAIN_REVIEW_TIMEOUT_SECONDS == 600.0
    src = inspect.getsource(app_main.internal_brain_event)
    assert "600.0" in src and "900.0" in src


def test_execute_brain_event_sync_proactive_report_to_chat():
    req = app_main.InternalBrainEventRequest(
        event_type="task_summary",
        source="herdr:omp-worker-1",
        title="專案 · 完工彙報測試",
        task_prompt="實作主動彙報機制",
        worker_output="✅ 完成項目\n- 新增主動彙報端點\n🧪 驗證結果\n- pytest 全數通過",
        task_status="ok",
        exit_code=0,
        log_to_chat_history=True,
        report_to_chat=True,
        notify_app=False,
    )
    enqueued_clients = []
    orig_enqueue = app_main._TURN_QUEUE.enqueue_or_activate

    def _spy_enqueue(query, cancel_ev, level="high", client="unknown"):
        enqueued_clients.append(client)
        return orig_enqueue(query, cancel_ev, level=level, client=client)

    with patch.object(
        app_main._TURN_QUEUE,
        "enqueue_or_activate",
        side_effect=_spy_enqueue,
    ), patch.object(
        app_main.brain_router,
        "send_query",
        return_value=("🎉 背景派工已完成，重點如下：\n- 已接線主動彙報", ["engine:omp"], 0.1, 0.2),
    ) as mock_send, patch.object(app_main.memory_manager, "log_interaction") as mock_log, patch.object(
        app_main, "_notify_app_unread_reply"
    ) as mock_notify:
        res = app_main._execute_brain_event_sync(req)

    assert res["status"] == "ok"
    assert res["handled_by_brain"] is True
    assert enqueued_clients == ["system-event"]
    mock_send.assert_called_once()
    assert mock_send.call_args.kwargs["level"] == "med"
    assert mock_send.call_args.kwargs["record_history"] is False
    mock_log.assert_called_once()
    log_args, log_kwargs = mock_log.call_args
    assert log_args[0] == ""
    assert "背景派工已完成" in log_args[1]
    assert log_kwargs["actions"] == ["engine:omp", "proactive_chat_report (herdr:omp-worker-1)"]
    assert not any(str(a).startswith("task_report") for a in log_kwargs["actions"])
    assert app_main._infer_history_source(log_args[0], log_kwargs["actions"]) == "telegram"
    assert app_main._infer_history_source("", ["task_report (herdr:omp-worker-1)"]) == "background_report"
    assert log_kwargs["metadata"] == {"proactive_report": True}
    assert "task_name" not in log_kwargs["metadata"]
    assert "task_status" not in log_kwargs["metadata"]
    mock_notify.assert_called_once()


def test_proactive_chat_report_history_endpoint_not_background_report(tmp_path):
    from history_store import HistoryStore

    store = HistoryStore(db_path=tmp_path / "history.db")
    with patch("history_store.get_history_store", return_value=store):
        proactive_req = app_main.InternalBrainEventRequest(
            event_type="task_summary",
            source="herdr:omp-worker-proactive",
            title="專案 · 主動彙報",
            worker_output="✅ 任務完成",
            task_status="ok",
            exit_code=0,
            log_to_chat_history=True,
            report_to_chat=True,
            notify_app=False,
        )
        bg_req = app_main.InternalBrainEventRequest(
            event_type="task_summary",
            source="task:bg-1",
            title="背景巡檢",
            worker_output="巡檢正常",
            task_status="ok",
            exit_code=0,
            log_to_chat_history=True,
            report_to_chat=False,
            notify_app=False,
        )
        with patch.object(
            app_main.brain_router,
            "send_query",
            side_effect=[
                ("🎉 任務已完成，這是主動彙報。", ["engine:omp"], 0.1, 0.2),
                ("- 背景巡檢正常", ["engine:omp"], 0.1, 0.2),
            ],
        ), patch.object(app_main, "_notify_app_unread_reply"):
            app_main._execute_brain_event_sync(proactive_req)
            app_main._execute_brain_event_sync(bg_req)

        resp = app_main.chat_history(limit=10, _authorized=True)

    items = resp["history"]
    assert len(items) == 2
    proactive_item, bg_item = items[0], items[1]
    assert proactive_item["source"] != "background_report"
    assert proactive_item["source"] == "telegram"
    assert "proactive_chat_report (herdr:omp-worker-proactive)" in proactive_item["actions"]
    assert not any(str(a).startswith("task_report") for a in proactive_item["actions"])
    assert bg_item["source"] == "background_report"
    assert any(str(a).startswith("task_report") for a in bg_item["actions"])


def test_execute_brain_event_sync_herdr_question_auto_answer():
    req = app_main.InternalBrainEventRequest(
        event_type="herdr_question",
        source="herdr:omp-worker-1",
        title="專案 · 修改 API 欄位",
        task_prompt="調整 /api/tasks 回傳欄位",
        question="請問欄位名稱要用 task_title 還是 title？",
        workspace="personal-assistant-prod · omp · w1:p1",
        agent_name="omp-worker-1",
        context_summary="最近工具: read, grep",
    )
    brain_json = (
        '{"auto_answer": "請統一使用 task_title 並保留 title 向下相容", '
        '"summary": "- 確認 API 欄位命名", '
        '"question": "- 欄位名稱確認", '
        '"options": [], "question_items": []}'
    )
    with patch.object(
        app_main.brain_router,
        "send_query",
        return_value=(brain_json, ["engine:omp"], 0.1, 0.2),
    ) as mock_send, patch.object(app_main.memory_manager, "log_interaction") as mock_log:
        res = app_main._execute_brain_event_sync(req)

    assert res["status"] == "ok"
    assert res["handled_by_brain"] is True
    assert res["auto_answer"] == "請統一使用 task_title 並保留 title 向下相容"
    mock_send.assert_called_once()
    assert mock_send.call_args.kwargs["level"] == "med"
    assert mock_send.call_args.kwargs["record_history"] is False
    mock_log.assert_not_called()


def test_execute_brain_event_sync_herdr_question_escalate_to_owner():
    req = app_main.InternalBrainEventRequest(
        event_type="herdr_question",
        source="herdr:omp-worker-2",
        title="iOS 卡片排版調整",
        task_prompt="調整督工卡片樣式",
        question="Q1: 卡片預設要展開還是收合？\n- 選項 1: 預設展開\n- 選項 2: 預設收合",
        workspace="personal-assistant-prod · omp · w2:p1",
        agent_name="omp-worker-2",
    )
    brain_json = (
        '{"auto_answer": "", '
        '"summary": "- 督工卡片版面細節確認", '
        '"question": "- 請確認卡片預設展開狀態", '
        '"options": ["選項 1: 預設展開", "選項 2: 預設收合"], '
        '"question_items": [{"id": "Q1", "title": "Q1: 卡片預設狀態", "options": ["選項 1: 預設展開", "選項 2: 預設收合"]}]}'
    )
    with patch.object(
        app_main.brain_router,
        "send_query",
        return_value=(brain_json, ["engine:omp"], 0.1, 0.2),
    ) as mock_send, patch.object(app_main.memory_manager, "log_interaction") as mock_log:
        res = app_main._execute_brain_event_sync(req)

    assert res["status"] == "ok"
    assert res["handled_by_brain"] is True
    assert res["auto_answer"] == ""
    assert "督工卡片版面細節確認" in res["formatted_question"]
    assert res["options"] == ["選項 1: 預設展開", "選項 2: 預設收合"]
    assert len(res["question_items"]) == 1
    assert res["question_items"][0]["id"] == "Q1"
    mock_send.assert_called_once()
    assert mock_send.call_args.kwargs["record_history"] is False
    mock_log.assert_not_called()
