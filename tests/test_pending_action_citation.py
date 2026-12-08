from pathlib import Path
import json
import sys
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from fastapi.testclient import TestClient
import main


def test_get_pending_action_detail_by_full_and_short_id(tmp_path: Path):
    pending_file = tmp_path / "pending_actions.json"
    history_file = tmp_path / "herdr_history.json"

    active_item = {
        "id": "act_1770000001_a1b2c3",
        "agent": "worker-alpha",
        "title": "personal-assistant · #1",
        "task_title": "實作派工任務 ID 顯示",
        "task_prompt": "為督工卡片加上任務 ID 與帶入討論按鈕",
        "status": "waiting_decision",
        "question": "請確認短碼長度是否採用 6 碼？",
        "options": ["採用 6 碼", "顯示完整 ID"],
        "summary": "",
        "terminal_tail": "pytest passed",
        "created_at": "2026-12-08T09:00:00",
        "updated_at": "2026-12-08T09:05:00",
    }
    archived_item = {
        "id": "act_1769999000_deadbe",
        "agent": "worker-beta",
        "title": "market-ticker · #2",
        "task_title": "修復報價快取逾時",
        "task_prompt": "修復報價快取逾時問題",
        "status": "archived",
        "question": "",
        "summary": "已完成快取 TTL 修正與全量測試",
        "terminal_tail": "All 42 tests passed",
        "created_at": "2026-12-07T18:00:00",
        "archived_at": "2026-12-07T18:12:00",
    }

    pending_file.write_text(json.dumps([active_item], ensure_ascii=False), encoding="utf-8")
    history_file.write_text(json.dumps([archived_item], ensure_ascii=False), encoding="utf-8")

    client = TestClient(main.app)
    with patch.object(main, "_pending_actions_file", return_value=pending_file), patch.object(
        main, "_herdr_history_file", return_value=history_file
    ), patch.object(main.settings, "API_KEY", "test-secret-key"):
        headers = {"X-Agent-Key": "test-secret-key"}

        res_list = client.get("/api/actions/pending", headers=headers)
        assert res_list.status_code == 200
        assert res_list.json()["actions"][0]["id"] == "act_1770000001_a1b2c3"
        assert res_list.json()["history"][0]["id"] == "act_1769999000_deadbe"

        # 完整 ID 查詢進行中派工
        res_full = client.get("/api/actions/pending/act_1770000001_a1b2c3", headers=headers)
        assert res_full.status_code == 200
        assert res_full.json()["action"]["task_title"] == "實作派工任務 ID 顯示"

        # 末 6 碼短碼查詢進行中派工
        res_short = client.get("/api/actions/pending/a1b2c3", headers=headers)
        assert res_short.status_code == 200
        assert res_short.json()["action"]["id"] == "act_1770000001_a1b2c3"

        # 末 6 碼短碼查詢歷史歸檔派工
        res_hist_short = client.get("/api/actions/pending/deadbe", headers=headers)
        assert res_hist_short.status_code == 200
        assert res_hist_short.json()["action"]["id"] == "act_1769999000_deadbe"
        assert res_hist_short.json()["action"]["status"] == "archived"

        # 不存在的 ID 回傳 404
        res_missing = client.get("/api/actions/pending/ffffff", headers=headers)
        assert res_missing.status_code == 404


def test_inject_herdr_action_citations_and_preserve_status(tmp_path: Path):
    pending_file = tmp_path / "pending_actions.json"
    history_file = tmp_path / "herdr_history.json"

    active_item = {
        "id": "act_1770000100_99cafe",
        "agent": "worker-gamma",
        "title": "personal-assistant · #3",
        "task_title": "重構行事曆同步排程",
        "task_prompt": "重構行事曆同步排程並補測試",
        "status": "waiting_decision",
        "question": "是否保留舊版 webhook 相容層？",
        "summary": "已完成主流程重構",
        "terminal_tail": "3 passed in 0.4s",
    }
    pending_file.write_text(json.dumps([active_item], ensure_ascii=False), encoding="utf-8")
    history_file.write_text(json.dumps([], ensure_ascii=False), encoding="utf-8")

    with patch.object(main, "_pending_actions_file", return_value=pending_file), patch.object(
        main, "_herdr_history_file", return_value=history_file
    ):
        # 1. 透過 [引用派工 #<short_id>] 觸發脈絡注入
        enriched = main._inject_herdr_action_citations("[引用派工 #99cafe] 幫我分析這個取捨")
        assert "【系統自動補齊派工任務完整脈絡】" in enriched
        assert "act_1770000100_99cafe" in enriched
        assert "重構行事曆同步排程" in enriched
        assert "是否保留舊版 webhook 相容層？" in enriched
        assert "3 passed in 0.4s" in enriched

        # 2. 透過完整 act_<ts>_<6hex> 觸發脈絡注入且不重複注入
        enriched_direct = main._inject_herdr_action_citations("請看 act_1770000100_99cafe 的執行結果")
        assert "act_1770000100_99cafe" in enriched_direct
        assert main._inject_herdr_action_citations(enriched_direct) == enriched_direct

        # 3. 驗證原派工卡片狀態維持原狀（waiting_decision）
        saved_items = json.loads(pending_file.read_text(encoding="utf-8"))
        assert len(saved_items) == 1
        assert saved_items[0]["status"] == "waiting_decision"


def test_chat_endpoint_injects_herdr_action_context(tmp_path: Path):
    pending_file = tmp_path / "pending_actions.json"
    history_file = tmp_path / "herdr_history.json"
    active_item = {
        "id": "act_1770000200_12abcd",
        "agent": "worker-delta",
        "title": "personal-assistant · #4",
        "task_title": "新增語音串流重試機制",
        "task_prompt": "為 SSE 語音串流加入斷線重試",
        "status": "completed",
        "summary": "已實作指數退避重試並通過測試",
    }
    pending_file.write_text(json.dumps([active_item], ensure_ascii=False), encoding="utf-8")
    history_file.write_text(json.dumps([], ensure_ascii=False), encoding="utf-8")

    captured_queries = []

    def fake_process(query, client=None, media=None):
        captured_queries.append(query)
        return "已收到派工脈絡並開始討論", []

    client = TestClient(main.app)
    with patch.object(main, "_pending_actions_file", return_value=pending_file), patch.object(
        main, "_herdr_history_file", return_value=history_file
    ), patch.object(main.settings, "API_KEY", "test-secret-key"), patch.object(
        main.personal_agent, "process", side_effect=fake_process
    ), patch.object(main, "send_formatted_telegram_reply"):
        res = client.post(
            "/api/chat",
            json={"query": "[引用派工 #12abcd] 這個改動有沒有邊界風險？", "client": "ios-voice", "mode": "sync"},
            headers={"X-Agent-Key": "test-secret-key"},
        )
        assert res.status_code == 200
        assert len(captured_queries) == 1
        assert "act_1770000200_12abcd" in captured_queries[0]
        assert "已實作指數退避重試並通過測試" in captured_queries[0]

        # 原派工狀態仍維持 completed
        saved_items = json.loads(pending_file.read_text(encoding="utf-8"))
        assert saved_items[0]["status"] == "completed"
