"""Unit tests for dynamic voice recognition vocabulary endpoints."""

from fastapi.testclient import TestClient

import main


def test_voice_vocabulary_get_and_post(tmp_path, monkeypatch):
    vocab_file = tmp_path / "voice_vocabulary.json"
    monkeypatch.setattr(main, "VOICE_VOCABULARY_PATH", vocab_file)
    monkeypatch.setattr(main.settings, "API_KEY", "")

    client = TestClient(main.app)

    # 1. Default fallback when JSON does not exist yet
    res = client.get("/api/voice/vocabulary")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert "FinLab" in body["vocabulary"]
    assert "P/C Ratio" in body["vocabulary"]

    # 2. Incremental add & remove
    res2 = client.post(
        "/api/voice/vocabulary",
        json={"add": ["CustomTerm", "FinLab"], "remove": ["Overfit"]},
    )
    assert res2.status_code == 200
    body2 = res2.json()
    assert "CustomTerm" in body2["vocabulary"]
    assert "Overfit" not in body2["vocabulary"]
    assert body2["vocabulary"].count("FinLab") == 1

    # 3. Persisted on subsequent GET
    res3 = client.get("/api/voice/vocabulary")
    assert res3.status_code == 200
    assert "CustomTerm" in res3.json()["vocabulary"]
    assert "Overfit" not in res3.json()["vocabulary"]


def test_review_voice_vocabulary_extracts_and_filters(tmp_path, monkeypatch):
    import json
    from datetime import datetime
    import performance_reviewer
    from history_store import get_history_store
    from performance_reviewer import PerformanceReviewer

    history_jsonl = tmp_path / "history.jsonl"
    vocab_file = tmp_path / "voice_vocabulary.json"
    vocab_file.write_text(
        json.dumps({"vocabulary": ["FinLab", "等一下"], "updated_at": "2026-12-05T10:00:00"}, ensure_ascii=False),
        encoding="utf-8",
    )

    monkeypatch.setattr(performance_reviewer, "VOICE_VOCABULARY_PATH", vocab_file)
    reviewer = PerformanceReviewer()
    reviewer.history_file = history_jsonl

    store = get_history_store(history_path=history_jsonl)
    now_iso = datetime.now().isoformat()

    # 1. Human voice turn with length constraint prefix and homophone typo
    store.append_turn(
        query="【回覆長度約束：標準模式】重點突出。\n\n幫我查庫朋最新訂單狀態",
        reply="已為您查詢酷澎（Coupang）最新訂單狀態。",
        source="ios",
        timestamp=now_iso,
    )
    # 2. System event that must be excluded
    store.append_turn(
        query="[背景任務 · 巡檢] 檢查系統狀態",
        reply="系統運作正常，無異常項目。",
        source="background_report",
        timestamp=now_iso,
    )
    store.append_turn(
        query="[系統排程] 每日記憶蒸餾",
        reply="已完成記憶歸檔。",
        source="memory_distill",
        timestamp=now_iso,
    )

    captured_turns = []

    def fake_extract(turns, existing_words):
        captured_turns.extend(turns)
        # Return valid new term, 1-char term, >15-char term, punctuation sentence, and case-insensitive duplicate
        return ["酷澎", "啊", "這是一個超過十五個字的超級無敵長專有名詞字串", "這是一句話。", "finlab", "酷澎"]

    monkeypatch.setattr(reviewer, "_extract_voice_vocab_candidates", fake_extract)

    added = reviewer.review_voice_vocabulary(hours=24)
    assert added == ["酷澎"]
    assert len(captured_turns) == 1
    assert captured_turns[0]["query"] == "幫我查庫朋最新訂單狀態"

    saved = json.loads(vocab_file.read_text(encoding="utf-8"))
    assert saved["vocabulary"] == ["FinLab", "等一下", "酷澎"]
    assert saved["updated_at"] != "2026-12-05T10:00:00"


def test_run_review_voice_vocab_independent_of_slow_queries(tmp_path, monkeypatch):
    import json
    from datetime import datetime
    import performance_reviewer
    import telegram_service
    from history_store import get_history_store
    from performance_reviewer import PerformanceReviewer

    history_jsonl = tmp_path / "history.jsonl"
    vocab_file = tmp_path / "voice_vocabulary.json"
    vocab_file.write_text(
        json.dumps({"vocabulary": ["FinLab"], "updated_at": ""}, ensure_ascii=False),
        encoding="utf-8",
    )

    monkeypatch.setattr(performance_reviewer, "VOICE_VOCABULARY_PATH", vocab_file)
    reviewer = PerformanceReviewer()
    reviewer.history_file = history_jsonl

    store = get_history_store(history_path=history_jsonl)
    store.append_turn(
        query="幫我看看買提的走勢",
        reply="微台指（MTX）今日走勢偏強。",
        source="watch",
        metadata={"total_sec": 1.2, "ttft_sec": 0.4},
        timestamp=datetime.now().isoformat(),
    )

    sent_messages = []
    monkeypatch.setattr(
        telegram_service,
        "send_telegram_sync",
        lambda text, parse_mode=None: sent_messages.append((text, parse_mode)) or True,
    )

    # Case 1: No slow queries, no new vocab -> silent (no Telegram notification)
    monkeypatch.setattr(reviewer, "_extract_voice_vocab_candidates", lambda turns, existing: [])
    res_silent = reviewer.run_review(hours=24, min_latency=15.0, notify_telegram=True)
    assert res_silent["status"] == "clean"
    assert res_silent["added_vocabulary"] == []
    assert sent_messages == []

    # Case 2: No slow queries, new vocab found -> still writes vocab and sends Telegram alert
    monkeypatch.setattr(reviewer, "_extract_voice_vocab_candidates", lambda turns, existing: ["MTX"])
    res_added = reviewer.run_review(hours=24, min_latency=15.0, notify_telegram=True)
    assert res_added["status"] == "clean"
    assert res_added["added_vocabulary"] == ["MTX"]
    assert len(sent_messages) == 1
    assert "語音辨識詞庫自動擴充" in sent_messages[0][0]
    assert "MTX" in sent_messages[0][0]
