import json
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import memory_scheduler
from memory_manager import MemoryManager


def _init_git_repo(repo_dir: Path) -> None:
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo_dir, check=True, capture_output=True)


def test_sync_skips_when_memory_dir_is_not_private_repo(tmp_path):
    mem_dir = tmp_path / "memory"
    mem_md = tmp_path / "MEMORY.md"
    mm = MemoryManager(memory_dir=mem_dir, memory_md_path=mem_md)

    with patch.object(memory_scheduler.settings, "MEMORY_DIR", mem_dir), \
         patch.object(memory_scheduler, "memory_manager", mm), \
         patch.object(memory_scheduler, "send_telegram_sync") as mock_tg:
        res = memory_scheduler.sync_and_commit_memory(silent_if_no_changes=False)

    assert res["status"] == "skipped"
    assert mem_md.exists()
    mock_tg.assert_not_called()


def test_sync_commits_inside_private_memory_repo(tmp_path):
    mem_dir = tmp_path / "memory"
    mem_md = tmp_path / "MEMORY.md"
    mm = MemoryManager(memory_dir=mem_dir, memory_md_path=mem_md)
    _init_git_repo(mem_dir)
    subprocess.run(["git", "add", "-A"], cwd=mem_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=mem_dir, check=True, capture_output=True)

    mm.add_memory_note("測試私有倉庫歸檔")

    with patch.object(memory_scheduler.settings, "MEMORY_DIR", mem_dir), \
         patch.object(memory_scheduler, "memory_manager", mm), \
         patch.object(
             memory_scheduler,
             "audit_diff_with_llm",
             return_value={"summary": "• 新增備忘", "commit_message": "docs(memory): add test note"},
         ), \
         patch.object(memory_scheduler, "send_telegram_sync") as mock_tg, \
         patch.object(memory_scheduler, "_send_app_notification", return_value=True) as mock_app:
        res = memory_scheduler.sync_and_commit_memory(silent_if_no_changes=False)

    assert res["status"] == "committed"
    assert res["pushed"] is False
    assert res["commit_hash"]
    mock_tg.assert_called_once()
    mock_app.assert_called_once()

    log_out = subprocess.run(
        ["git", "log", "-1", "--pretty=%s"],
        cwd=mem_dir,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert log_out == "docs(memory): add test note"


def test_distill_daily_conversations_extracts_and_deduplicates(tmp_path):
    import backlog_store

    mem_dir = tmp_path / "memory"
    mem_md = tmp_path / "MEMORY.md"
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    history_path = data_dir / "history.jsonl"
    demands_path = data_dir / "demands.jsonl"
    isolated_backlog_db = data_dir / "backlog.db"
    now = datetime.now()
    old = now - timedelta(hours=30)
    records = [
        {"timestamp": old.isoformat(), "query": "舊對話", "reply": "不該被讀取", "actions": []},
        {"timestamp": now.isoformat(), "query": "/sync_memory", "reply": "指令", "actions": []},
        {"timestamp": now.isoformat(), "query": "中斷", "reply": "err", "actions": ["interrupted_error"]},
        {"timestamp": now.isoformat(), "query": "以後報表請都用深色主題", "reply": "好的，之後報表都改用深色主題。", "actions": []},
    ]
    history_path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n",
        encoding="utf-8",
    )

    mm = MemoryManager(memory_dir=mem_dir, memory_md_path=mem_md)
    fake_extracted = {
        "preferences": [{"category": "報表風格", "detail": "偏好深色主題"}],
        "projects": [{"title": "私有記憶倉庫", "detail": "獨立版控", "status": "進行中"}],
        "notes": ["每晚 23:30 自動沉澱對話"],
    }

    with patch.object(memory_scheduler.settings, "HISTORY_LOG_PATH", history_path), \
         patch.object(memory_scheduler.settings, "DATA_DIR", data_dir), \
         patch.object(memory_scheduler.settings, "DEMANDS_LOG_PATH", demands_path), \
         patch.object(backlog_store, "DEFAULT_BACKLOG_DB_PATH", isolated_backlog_db), \
         patch.object(memory_scheduler, "memory_manager", mm), \
         patch.object(memory_scheduler, "extract_memories_with_llm", return_value=fake_extracted) as mock_llm, \
         patch.object(memory_scheduler, "extract_backlog_candidates_with_llm", return_value=[]), \
         patch.object(memory_scheduler, "send_telegram_sync") as mock_tg, \
         patch.object(memory_scheduler, "_send_app_notification", return_value=True) as mock_app:
        res1 = memory_scheduler.distill_daily_conversations(hours=24, notify=True)
        res2 = memory_scheduler.distill_daily_conversations(hours=24, notify=True)
    assert res1["status"] == "distilled"
    assert res1["count"] == 3
    assert len(mock_llm.call_args_list[0].args[0]) == 1
    assert mock_tg.call_count == 1
    assert mock_app.call_count == 1
    assert res2["status"] == "no_new_memories"
    assert "報表風格" in (mem_dir / "preferences.md").read_text(encoding="utf-8")
    assert "私有記憶倉庫" in (mem_dir / "projects.md").read_text(encoding="utf-8")
    assert "每晚 23:30 自動沉澱對話" in (mem_dir / "notes.md").read_text(encoding="utf-8")
    assert "報表風格" in mem_md.read_text(encoding="utf-8")


def test_distill_and_sync_memory_commits_before_unified_notify(tmp_path):
    import backlog_store

    mem_dir = tmp_path / "memory"
    mem_md = tmp_path / "MEMORY.md"
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    history_path = data_dir / "history.jsonl"
    demands_path = data_dir / "demands.jsonl"
    isolated_backlog_db = data_dir / "backlog.db"
    mm = MemoryManager(memory_dir=mem_dir, memory_md_path=mem_md)
    _init_git_repo(mem_dir)
    subprocess.run(["git", "add", "-A"], cwd=mem_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=mem_dir, check=True, capture_output=True)

    records = [
        {"timestamp": "2026-11-27T10:00:00", "query": "記住我喜歡用深色介面", "reply": "已記錄", "actions": []},
    ]
    history_path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n",
        encoding="utf-8",
    )
    fake_extracted = {
        "preferences": [],
        "projects": [],
        "notes": ["2026-11-27 測試沉澱備忘"],
    }

    with patch.object(memory_scheduler.settings, "MEMORY_DIR", mem_dir), \
         patch.object(memory_scheduler.settings, "HISTORY_LOG_PATH", history_path), \
         patch.object(memory_scheduler.settings, "DATA_DIR", data_dir), \
         patch.object(memory_scheduler.settings, "DEMANDS_LOG_PATH", demands_path), \
         patch.object(backlog_store, "DEFAULT_BACKLOG_DB_PATH", isolated_backlog_db), \
         patch.object(memory_scheduler, "memory_manager", mm), \
         patch.object(memory_scheduler, "extract_memories_with_llm", return_value=fake_extracted), \
         patch.object(memory_scheduler, "extract_backlog_candidates_with_llm", return_value=[]), \
         patch.object(
             memory_scheduler,
             "audit_diff_with_llm",
             return_value={"summary": "• 沉澱備忘", "commit_message": "docs(memory): distill 2026-11-27"},
         ), \
         patch.object(memory_scheduler, "send_telegram_sync") as mock_tg, \
         patch.object(memory_scheduler, "_send_app_notification", return_value=True) as mock_app:
        res = memory_scheduler.distill_and_sync_memory(date_filter="2026-11-27", notify=True)

    assert res["distill"]["status"] == "distilled"
    assert res["sync"]["status"] == "committed"
    mock_tg.assert_called_once()
    mock_app.assert_called_once()
    assert res["sync"]["commit_hash"] in mock_app.call_args.kwargs["message"]


def test_infer_history_source_and_clean_query_for_memory_distill():
    import main

    assert main._infer_history_source("", ["memory_distill_notify"]) == "memory_distill"
    assert main._infer_history_source("[系統排程] 🧠 每日記憶沉澱完成", []) == "memory_distill"
    assert main._infer_history_source("", ["task_report (t1)"]) == "background_report"


def test_distill_daily_conversations_captures_backlog_without_polluting_memory(tmp_path):
    import backlog_store

    mem_dir = tmp_path / "memory"
    mem_md = tmp_path / "MEMORY.md"
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    history_path = data_dir / "history.jsonl"
    demands_path = data_dir / "demands.jsonl"
    isolated_backlog_db = data_dir / "backlog.db"

    now = datetime.now()
    records = [
        {
            "timestamp": now.isoformat(),
            "query": "之後可以幫 history_search 加上向量混合檢索嗎？",
            "reply": "好主意，之後可以評估加入 embedding 混合檢索提升召回率。",
            "actions": [],
        }
    ]
    history_path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n",
        encoding="utf-8",
    )

    mm = MemoryManager(memory_dir=mem_dir, memory_md_path=mem_md)
    # 預先寫入一筆既有 Backlog 項目以驗證去重
    backlog_store.add_backlog_item(
        title="優化 SSE 斷線重連指數退避",
        project="personal-assistant",
        context="既有提案",
        db_path=isolated_backlog_db,
    )

    fake_memories = {"preferences": [], "projects": [], "notes": []}
    fake_candidates = [
        {
            "title": "優化 SSE 斷線重連指數退避",
            "project": "personal-assistant",
            "context": "重複標題不應再次寫入",
        },
        {
            "title": "為 history_search 導入向量混合檢索",
            "project": "personal-assistant",
            "context": "結合 FTS5 與向量檢索提升語意召回率",
        },
    ]

    with patch.object(memory_scheduler.settings, "HISTORY_LOG_PATH", history_path), \
         patch.object(memory_scheduler.settings, "DATA_DIR", data_dir), \
         patch.object(memory_scheduler.settings, "DEMANDS_LOG_PATH", demands_path), \
         patch.object(backlog_store, "DEFAULT_BACKLOG_DB_PATH", isolated_backlog_db), \
         patch.object(memory_scheduler, "memory_manager", mm), \
         patch.object(memory_scheduler, "extract_memories_with_llm", return_value=fake_memories), \
         patch.object(memory_scheduler, "extract_backlog_candidates_with_llm", return_value=fake_candidates) as mock_bl_llm, \
         patch.object(memory_scheduler, "send_telegram_sync") as mock_tg, \
         patch.object(memory_scheduler, "_send_app_notification", return_value=True) as mock_app:
        res1 = memory_scheduler.distill_daily_conversations(hours=24, notify=True)
        res2 = memory_scheduler.distill_daily_conversations(hours=24, notify=True)

    assert res1["status"] == "distilled"
    assert res1["count"] == 0
    assert res1["backlog_count"] == 1
    assert res1["backlog_added"] == ["為 history_search 導入向量混合檢索"]
    assert "優化 SSE 斷線重連指數退避" in mock_bl_llm.call_args_list[0].args[1]

    items = backlog_store.list_backlog_items(status="all", limit=100, db_path=isolated_backlog_db)
    assert len(items) == 2
    new_item = next(it for it in items if it["title"] == "為 history_search 導入向量混合檢索")
    assert new_item["source_query"] == "nightly_memory_distill"
    assert "FTS5" in new_item["context"]

    # 第二次執行應完整去重且不再寫入或重複通知
    assert res2["status"] == "no_new_memories"
    assert res2["backlog_count"] == 0
    assert mock_tg.call_count == 1
    assert mock_app.call_count == 1
    assert "為 history_search 導入向量混合檢索" in mock_tg.call_args.args[0]
    assert "為 history_search 導入向量混合檢索" in mock_app.call_args.kwargs["message"]

    # 確認沒有污染 memory/ 模組檔案或 MEMORY.md
    assert "history_search" not in (mem_dir / "projects.md").read_text(encoding="utf-8")
    assert "history_search" not in (mem_dir / "notes.md").read_text(encoding="utf-8")
    assert "history_search" not in (mem_dir / "preferences.md").read_text(encoding="utf-8")
    assert "history_search" not in mem_md.read_text(encoding="utf-8")
