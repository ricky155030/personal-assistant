import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT_DIR = str(Path(__file__).resolve().parent.parent)
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import history_store
import main
from config import settings


def test_history_store_read_cursor_lifecycle(tmp_path):
    db_path = tmp_path / "history.db"
    store = history_store.HistoryStore(db_path=db_path)

    # 1. Existing turns before first cursor initialization default cursor to MAX(id)
    id1 = store.append_turn(timestamp="2026-12-04T09:00:00", query="hi 1", reply="hello 1")
    id2 = store.append_turn(timestamp="2026-12-04T09:01:00", query="hi 2", reply="hello 2")
    assert store.get_last_read_turn_id("ios") == id2
    assert store.count_unread_turns("ios") == 0

    # 2. New completed turns increment unread_count; empty reply turns are excluded
    id3 = store.append_turn(timestamp="2026-12-04T09:02:00", query="hi 3", reply="")
    assert store.count_unread_turns("ios") == 0

    id4 = store.append_turn(timestamp="2026-12-04T09:03:00", query="hi 4", reply="hello 4")
    id5 = store.append_turn(timestamp="2026-12-04T09:04:00", query="hi 5", reply="hello 5")
    assert id3 < id4 < id5
    assert store.count_unread_turns("ios") == 2

    # 3. Advancing cursor to id4 leaves 1 unread
    assert store.set_last_read_turn_id(id4, channel="ios") == id4
    assert store.count_unread_turns("ios") == 1

    # 4. Monotonic guard: setting smaller turn_id does not move cursor backwards
    assert store.set_last_read_turn_id(id1, channel="ios") == id4
    assert store.count_unread_turns("ios") == 1

    # 5. Advancing with turn_id=None jumps to MAX(id) and zeroes unread_count
    assert store.set_last_read_turn_id(None, channel="ios") == id5
    assert store.count_unread_turns("ios") == 0


def test_history_api_unread_and_mark_read(tmp_path):
    orig_data_dir = settings.DATA_DIR
    orig_db_path = settings.HISTORY_DB_PATH
    orig_log_path = settings.HISTORY_LOG_PATH
    settings.DATA_DIR = tmp_path
    settings.HISTORY_DB_PATH = tmp_path / "history.db"
    settings.HISTORY_LOG_PATH = tmp_path / "history.jsonl"
    history_store._STORE_CACHE.clear()
    main.app.dependency_overrides[main.verify_token] = lambda: True
    try:
        store = history_store.get_history_store()
        id1 = store.append_turn(timestamp="2026-12-04T10:00:00", query="q1", reply="r1")
        # Initialize cursor at id1
        assert store.get_last_read_turn_id("ios") == id1

        # Add two new unread turns
        id2 = store.append_turn(timestamp="2026-12-04T10:01:00", query="q2", reply="r2")
        id3 = store.append_turn(timestamp="2026-12-04T10:02:00", query="q3", reply="r3")

        client = TestClient(main.app)
        resp = client.get("/api/history?limit=10")
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["last_read_turn_id"] == id1
        assert payload["unread_count"] == 2
        entries = payload["history"]
        by_id = {e["id"]: e for e in entries}
        assert by_id[id1]["is_unread"] is False
        assert by_id[id2]["is_unread"] is True
        assert by_id[id3]["is_unread"] is True

        # Partial mark-read up to id2
        mark1 = client.post("/api/history/mark-read", json={"max_turn_id": id2})
        assert mark1.status_code == 200
        m1_data = mark1.json()
        assert m1_data["status"] == "ok"
        assert m1_data["last_read_turn_id"] == id2
        assert m1_data["unread_count"] == 1

        # Backward mark-read is ignored monotonically
        mark_back = client.post("/api/history/mark-read", json={"max_turn_id": id1})
        assert mark_back.status_code == 200
        assert mark_back.json()["last_read_turn_id"] == id2
        assert mark_back.json()["unread_count"] == 1

        # Full mark-read without max_turn_id
        mark_all = client.post("/api/history/mark-read", json={})
        assert mark_all.status_code == 200
        assert mark_all.json()["last_read_turn_id"] == id3
        assert mark_all.json()["unread_count"] == 0

        resp2 = client.get("/api/history?limit=10")
        assert resp2.status_code == 200
        p2 = resp2.json()
        assert p2["unread_count"] == 0
        assert all(e["is_unread"] is False for e in p2["history"])
    finally:
        main.app.dependency_overrides.pop(main.verify_token, None)
        history_store._STORE_CACHE.clear()
        settings.DATA_DIR = orig_data_dir
        settings.HISTORY_DB_PATH = orig_db_path
        settings.HISTORY_LOG_PATH = orig_log_path


def test_ios_coordinator_server_reconciliation_and_turn_cleanup_contract():
    """驗證 iOS VoiceSessionCoordinator 以伺服器為準強制對齊氣泡狀態與新回合前清理舊追蹤契約。"""
    swift_path = Path(ROOT_DIR) / "ios" / "MacMiniAssistant" / "Services" / "VoiceSessionCoordinator.swift"
    src = swift_path.read_text(encoding="utf-8")

    # 1. 回前景通知必須等待同步鎖後強制執行 syncRemoteHistory
    assert "willEnterForegroundNotification" in src
    assert "syncRemoteHistory(waitForLock: true)" in src

    # 2. 啟動新回合前必須主動清理舊遠端追蹤與殘留進行中氣泡
    assert "cleanupStaleRemoteTurnBeforeNewTurn()" in src
    assert src.count("cleanupStaleRemoteTurnBeforeNewTurn()") >= 3  # 定義 + ensureReadyForNewTurn + sendVisionRequest
    assert "func sendTextMessage() {\n        guard ensureReadyForNewTurn() else { return }" in src
    assert "private func processTranscript(_ text: String) {\n        guard ensureReadyForNewTurn() else { return }" in src

    # 3. rebuildTimelineFromServer 與 syncRemoteHistory 必須以伺服器為準收尾並清空追蹤 ID
    assert "isRemoteTurnFinishedOrSwitched" in src
    assert src.count("activeRemoteTurnId = nil") >= 5
    assert src.count("activeRemoteAssistantMessageId = nil") >= 5
    assert "messages[byTurnIdx].status = .completed" in src

    # 4. 存在未完成回合或進行中佔位氣泡時，syncRemoteHistory 與 handleStreamError 必須無視舊 since 游標全量對齊並停止脈衝音
    assert "hasUnresolvedTurn" in src
    assert "since: hasUnresolvedTurn ? nil : lastSyncedHistoryTimestamp" in src
    assert "fetchHistoryPayload(\n                limit: 10,\n                since: nil\n            )" in src
    assert "stopThinkingPulseTask()" in src

    # 5. 語音發起新回合入口 (handleDirectTranscript / handleSpeechFinished) 前亦須主動清理舊遠端追蹤
    assert src.count("cleanupStaleRemoteTurnBeforeNewTurn()") >= 5
