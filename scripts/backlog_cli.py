#!/usr/bin/env python3
"""對話待辦提案池 (Backlog) CLI 輔助工具。

供主大腦於對話中快速收錄、查詢與結案技術待辦提案。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backlog_store import (
    add_backlog_item,
    archive_backlog_item,
    count_pending_backlog,
    get_backlog_item,
    list_backlog_items,
    update_backlog_item,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="對話待辦提案池 (Backlog) CLI")
    parser.add_argument("--db", default=None, help="自訂 SQLite 路徑（預設 data/backlog.db）")
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_add = subparsers.add_parser("add", help="新增 Backlog 提案")
    p_add.add_argument("--title", required=True, help="提案簡短標題")
    p_add.add_argument("--project", default="general", help="所屬專案名稱（預設 general）")
    p_add.add_argument("--context", default="", help="討論脈絡與技術方案細節")
    p_add.add_argument("--source-query", default="", help="觸發時的使用者問題摘要")

    p_list = subparsers.add_parser("list", help="列出 Backlog 提案")
    p_list.add_argument("--status", default="pending", help="狀態過濾（pending/refining/ready/completed/archived/all）")
    p_list.add_argument("--limit", type=int, default=50, help="回傳筆數上限")
    p_list.add_argument("--json", action="store_true", help="以 JSON 格式輸出")
    p_get = subparsers.add_parser("get", help="依 ID 查詢單筆 Backlog 提案完整規格")
    p_get.add_argument("item_id", help="提案 ID")
    p_get.add_argument("--json", action="store_true", help="以 JSON 格式輸出")

    p_done = subparsers.add_parser("done", help="標記提案為已完成 (completed)")
    p_done.add_argument("item_id", help="提案 ID")

    p_archive = subparsers.add_parser("archive", help="封存提案 (archived)")
    p_archive.add_argument("item_id", help="提案 ID")

    p_update = subparsers.add_parser("update", help="更新既有 Backlog 提案標題、專案或定案規格脈絡")
    p_update.add_argument("item_id", help="提案 ID")
    p_update.add_argument("--title", default=None, help="更新提案標題")
    p_update.add_argument("--project", default=None, help="更新所屬專案名稱")
    p_update.add_argument("--context", default=None, help="更新技術脈絡與定案規格")
    p_update.add_argument("--status", default=None, help="更新提案狀態（pending/refining/ready/completed/archived）")
    args = parser.parse_args()

    if args.command == "add":
        item = add_backlog_item(
            title=args.title,
            project=args.project,
            context=args.context,
            source_query=args.source_query,
            db_path=args.db,
        )
        print(json.dumps({"status": "ok", "item": item, "pending_count": count_pending_backlog(args.db)}, ensure_ascii=False))
        return 0

    if args.command == "list":
        items = list_backlog_items(status=args.status, limit=args.limit, db_path=args.db)
        if args.json:
            print(json.dumps({"status": "ok", "items": items, "pending_count": count_pending_backlog(args.db)}, ensure_ascii=False, indent=2))
        else:
            if not items:
                print(f"（無符合條件的 Backlog 提案，status={args.status}）")
            else:
                for it in items:
                    print(f"[{it['id']}] ({it['status']}) @{it['project']} — {it['title']}")
        return 0
    if args.command == "get":
        item = get_backlog_item(args.item_id, db_path=args.db)
        if not item:
            print(f"找不到提案 ID: {args.item_id}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps({"status": "ok", "item": item}, ensure_ascii=False, indent=2))
        else:
            print(f"[{item['id']}] ({item['status']}) @{item['project']} — {item['title']}")
            if item.get("context"):
                print(f"\n{item['context']}")
            if item.get("source_query"):
                print(f"\n【原始討論觸發】\n{item['source_query']}")
        return 0

    if args.command == "done":
        updated = update_backlog_item(args.item_id, status="completed", db_path=args.db)
        if not updated:
            print(f"找不到提案 ID: {args.item_id}", file=sys.stderr)
            return 1
        print(json.dumps({"status": "ok", "item": updated}, ensure_ascii=False))
        return 0

    if args.command == "archive":
        updated = archive_backlog_item(args.item_id, db_path=args.db)
        if not updated:
            print(f"找不到提案 ID: {args.item_id}", file=sys.stderr)
            return 1
        print(json.dumps({"status": "ok", "item": updated}, ensure_ascii=False))
        return 0

    if args.command == "update":
        updated = update_backlog_item(
            args.item_id,
            title=args.title,
            project=args.project,
            context=args.context,
            status=args.status,
            db_path=args.db,
        )
        if not updated:
            print(f"找不到提案 ID: {args.item_id}", file=sys.stderr)
            return 1
        print(json.dumps({"status": "ok", "item": updated}, ensure_ascii=False))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
