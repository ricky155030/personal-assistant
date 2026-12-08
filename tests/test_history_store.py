import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import history_store
from history_store import HistoryStore, build_fts_query, segment_cjk
from scripts import history_search


def test_segment_cjk_and_build_fts_query():
    assert "酷" in segment_cjk("酷澎價格")
    assert "models.yml" in segment_cjk("檢查 models.yml 設定")
    expr = build_fts_query("酷澎 sync-omp", role="assistant")
    assert 'reply_idx:"酷 澎"' in expr
    assert 'reply_idx:"sync-omp"' in expr
    assert build_fts_query("   ") == ""


def test_append_history_pagination_and_recent_filtering(tmp_path):
    store = HistoryStore(db_path=tmp_path / "history.db")
    id1 = store.append_turn(
        query="[來源管道: iOS 隨身語音] 開客廳燈",
        reply="已開啟客廳燈",
        actions=["fast_intent", "total: 0.2s"],
        metadata={"model": "fast", "total_sec": 0.2, "ttft_sec": 0.1},
        timestamp="2026-11-28T10:00:00",
    )
    id2 = store.append_turn(
        query="",
        reply="📋 Herdr 任務完成",
        actions=["herdr_coordinator (omp)"],
        metadata={"task_name": "Herdr", "task_status": "ok"},
        timestamp="2026-11-28T11:00:00",
    )
    id3 = store.append_turn(
        query="明天會下雨嗎",
        reply="降雨機率 20%",
        actions=["engine:omp"],
        metadata={"model": "gemini-4", "thinking_level": "low", "total_sec": 3.5, "ttft_sec": 1.1},
        images=["img1.jpg"],
        timestamp="2026-11-28T12:00:00",
    )
    assert (id1, id2, id3) == (1, 2, 3)
    assert store.count() == 3

    all_rows = store.get_history(limit=10)
    assert [r["id"] for r in all_rows] == [1, 2, 3]
    assert all_rows[0]["source"] == "ios"
    assert all_rows[1]["source"] == "background_report"
    assert all_rows[2]["images"] == ["img1.jpg"]

    # since / before pagination
    after_1 = store.get_history(limit=10, since="2026-11-28T10:00:00")
    assert [r["id"] for r in after_1] == [2, 3]
    before_3 = store.get_history(limit=10, before="2026-11-28T12:00:00")
    assert [r["id"] for r in before_3] == [1, 2]

    # get_recent_turns excluding background_report
    recent_dialog = store.get_recent_turns(limit=5, exclude_sources=("background_report", "memory_distill"))
    assert [r["id"] for r in recent_dialog] == [1, 3]


def test_fts5_search_cjk_ascii_punctuation_roles_and_around(tmp_path):
    store = HistoryStore(db_path=tmp_path / "history.db")
    store.append_turn(
        query="竹北冷氣設定幾度",
        reply="目前客廳冷氣設定 26 度。",
        timestamp="2026-11-25T09:00:00",
    )
    store.append_turn(
        query="omp models.yml 為什麼又多出節點",
        reply="因為 manager.ts 的 sync-omp 會寫回單一節點。",
        timestamp="2026-11-29T21:46:00",
    )
    store.append_turn(
        query="酷澎尿布特價嗎",
        reply="目前特價 799 元。",
        timestamp="2026-11-29T22:00:00",
    )

    # 2-char CJK search
    h1 = store.search("冷氣")
    assert len(h1) == 1 and h1[0]["id"] == 1 and h1[0]["matched_in"] == "both"

    # Punctuation & hyphenated ASCII + cross-column match (models.yml in query, sync-omp in reply)
    h2 = store.search("models.yml sync-omp")
    assert len(h2) == 1 and h2[0]["id"] == 2 and h2[0]["matched_in"] == "both"

    # Role filter
    assert len(store.search("sync-omp", role="user")) == 0
    assert len(store.search("sync-omp", role="assistant")) == 1

    # Date range filter
    assert len(store.search("冷氣", since="2026-11-28T00:00:00")) == 0
    assert len(store.search("酷澎", since="2026-11-29T00:00:00")) == 1

    # Context window (--around)
    window = store.get_around(turn_id=2, context=1)
    assert [t["id"] for t in window] == [1, 2, 3]
    edge = store.get_around(turn_id=1, context=1)
    assert [t["id"] for t in edge] == [1, 2]


def test_auto_migration_from_legacy_jsonl_with_corrupt_lines(tmp_path):
    jsonl_path = tmp_path / "history.jsonl"
    db_path = tmp_path / "history.db"
    lines = [
        json.dumps({
            "timestamp": "2026-11-20T08:00:00",
            "query": "查一下帳單",
            "reply": "本月帳單正常",
            "actions": ["agy", "ttft: 2.1s", "total: 18.4s"],
        }, ensure_ascii=False),
        "{not valid json",
        "",
        json.dumps({
            "timestamp": "2026-11-20T09:00:00",
            "query": "",
            "reply": "背景巡檢正常",
            "actions": ["task_report (t1)"],
            "metadata": {"task_status": "ok", "total_sec": 1.2},
        }, ensure_ascii=False),
    ]
    jsonl_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    store = HistoryStore(db_path=db_path, legacy_jsonl_path=jsonl_path, rename_legacy=True)
    assert store.count() == 2
    assert not jsonl_path.exists()
    assert (tmp_path / "history.jsonl.migrated.bak").exists()

    # Slow query index populated from legacy actions regex
    slow = store.get_turns_since(date_prefix="2026-11-20", min_total_sec=15.0)
    assert len(slow) == 1
    assert slow[0]["total_sec"] == pytest.approx(18.4)
    assert slow[0]["ttft_sec"] == pytest.approx(2.1)

    # FTS search works immediately on migrated records
    hits = store.search("帳單")
    assert len(hits) == 1 and hits[0]["id"] == 1

    # Second migrate call is idempotent (no duplicates)
    assert store.migrate_from_jsonl(tmp_path / "history.jsonl.migrated.bak") == 0
    assert store.count() == 2


def test_history_search_cli_two_stage_flow(tmp_path, capsys):
    db_path = tmp_path / "cli.db"
    store = HistoryStore(db_path=db_path)
    now = datetime.now()
    store.append_turn("第一輪問題", "第一輪答案", timestamp=(now - timedelta(hours=2)).isoformat())
    store.append_turn("gateway 8790 怎麼砍", "用 manager.ts 移除 8790 節點", timestamp=(now - timedelta(hours=1)).isoformat())
    store.append_turn("驗證叢集健康", "3/3 綠燈", timestamp=now.isoformat())

    # Stage 1: summary search
    rc = history_search.main(["--db", str(db_path), "--q", "8790 manager.ts", "--days", "7"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "[#2" in out
    assert "manager.ts" in out

    # Stage 2: --around expansion
    rc = history_search.main(["--db", str(db_path), "--around", "2", "--context", "1"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "#1" in out and "#2" in out and ">>>" in out and "#3" in out
    assert "3/3 綠燈" in out

    # --stats --json
    rc = history_search.main(["--db", str(db_path), "--stats", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["total_turns"] == 3

    # Missing query exits 2
    rc = history_search.main(["--db", str(db_path)])
    assert rc == 2


def test_incremental_merge_leftover_jsonl_into_existing_db(tmp_path):
    jsonl_path = tmp_path / "history.jsonl"
    db_path = tmp_path / "history.db"

    # First migration
    first_rec = {"timestamp": "2026-11-29T22:00:00", "query": "第一筆", "reply": "回覆一"}
    jsonl_path.write_text(json.dumps(first_rec, ensure_ascii=False) + "\n", encoding="utf-8")
    s1 = HistoryStore(db_path=db_path, legacy_jsonl_path=jsonl_path, rename_legacy=True)
    assert s1.count() == 1
    assert (tmp_path / "history.jsonl.migrated.bak").exists()
    assert not jsonl_path.exists()

    # Simulate old process writing a duplicate + a brand-new record to history.jsonl before restart
    second_rec = {"timestamp": "2026-11-29T22:50:00", "query": "第二筆", "reply": "回覆二"}
    jsonl_path.write_text(
        json.dumps(first_rec, ensure_ascii=False) + "\n"
        + json.dumps(second_rec, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    # Fresh store instance (simulating service restart) incrementally merges new row without duplicating
    s2 = HistoryStore(db_path=db_path, legacy_jsonl_path=jsonl_path, rename_legacy=True)
    assert s2.count() == 2
    assert not jsonl_path.exists()
    assert len(list(tmp_path.glob("history.jsonl.migrated*.bak"))) == 2
    hits = s2.search("第二筆")
    assert len(hits) == 1 and hits[0]["reply"] == "回覆二"


def test_log_interaction_and_api_history_expose_turn_id(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import main as app_main
    from config import settings
    from memory_manager import MemoryManager

    db_path = tmp_path / "api_turn_id.db"
    jsonl_path = tmp_path / "api_turn_id.jsonl"
    monkeypatch.setattr(settings, "HISTORY_LOG_PATH", jsonl_path)
    monkeypatch.setattr(settings, "HISTORY_DB_PATH", db_path, raising=False)
    monkeypatch.setattr(settings, "API_KEY", "test-secret-key")
    mm = MemoryManager()
    tid1 = mm.log_interaction("[來源管道: iOS 隨身語音對話 App] 第一輪測試", "第一輪回覆", actions=["client: ios-voice"])
    tid2 = mm.log_interaction("[來源管道: iOS 隨身語音對話 App] 第二輪測試", "第二輪回覆", actions=["client: ios-voice"])
    assert isinstance(tid1, int) and tid1 == 1
    assert isinstance(tid2, int) and tid2 == 2

    client = TestClient(app_main.app)
    resp = client.get("/api/history?limit=10", headers={"X-Agent-Key": "test-secret-key"})
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["history"]) == 2
    assert data["history"][0]["id"] == 1
    assert data["history"][0]["turn_id"] == 1
    assert data["history"][1]["id"] == 2
    assert data["history"][1]["turn_id"] == 2


def test_api_history_exposes_cleaned_query_and_empty_for_proactive_reports(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import main as app_main
    from config import settings
    from memory_manager import MemoryManager

    db_path = tmp_path / "api_query_field.db"
    jsonl_path = tmp_path / "api_query_field.jsonl"
    monkeypatch.setattr(settings, "HISTORY_LOG_PATH", jsonl_path)
    monkeypatch.setattr(settings, "HISTORY_DB_PATH", db_path, raising=False)
    monkeypatch.setattr(settings, "API_KEY", "test-secret-key")
    mm = MemoryManager()
    mm.log_interaction(
        "[來源管道: iOS 隨身語音對話 App]\n\n幫我查一下今天的待辦事項",
        "今天有兩項待辦事項。",
        actions=["client: ios-voice"],
    )
    mm.log_interaction(
        "",
        "🎉 派工任務「修復歷史紀錄同步」已通過驗收。",
        actions=["proactive_chat_report (herdr)"],
        metadata={"proactive_report": True},
    )
    mm.log_interaction(
        "[系統內部事件 · 背景作業執行完畢回報（來源：herdr）]\n【作業名稱】背景巡檢",
        "背景巡檢完成，無異常。",
        actions=["task_report (herdr)"],
        metadata={"task_name": "背景巡檢", "task_status": "ok", "exit_code": 0},
    )
    mm.log_interaction(
        "[系統排程] 每日記憶沉澱",
        "已整理今日 3 筆重點。",
        actions=["memory_distill"],
    )

    client = TestClient(app_main.app)
    resp = client.get("/api/history?limit=10", headers={"X-Agent-Key": "test-secret-key"})
    assert resp.status_code == 200
    items = resp.json()["history"]
    assert len(items) == 4
    assert items[0]["query"] == "幫我查一下今天的待辦事項"
    assert items[0]["reply"] == "今天有兩項待辦事項。"
    assert items[1]["query"] == ""
    assert items[1]["reply"] == "🎉 派工任務「修復歷史紀錄同步」已通過驗收。"
    assert items[1]["metadata"] == {"proactive_report": True}
    assert items[2]["query"] == ""
    assert items[2]["source"] == "background_report"
    assert items[3]["query"] == ""
    assert items[3]["source"] == "memory_distill"
