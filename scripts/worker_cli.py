#!/usr/bin/env python3
"""Headless Resident Worker CLI (scripts/worker_cli.py).

Allows the main brain or automation scripts to spawn, list, inspect logs,
relay answers, and close headless resident ACP Workers without Herdr.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from common.venv_guard import ensure_venv

ensure_venv()

from config import settings


def _api_request(method: str, path: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    port = getattr(settings, "PORT", 8899)
    url = f"http://127.0.0.1:{port}{path}"
    headers = {"Content-Type": "application/json"}
    token = str(getattr(settings, "API_KEY", "") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description="Headless Resident Workers CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_spawn = sub.add_parser("spawn", help="啟動無頭長駐 Worker 執行任務")
    p_spawn.add_argument("--cwd", default=str(BASE_DIR), help="目標專案目錄")
    p_spawn.add_argument("--prompt", "-p", required=True, help="任務指令")
    p_spawn.add_argument("--role", default="general", choices=["research", "coding", "backlog", "general"], help="Worker 角色")
    p_spawn.add_argument("--origin", default="main_brain", help="任務來源")
    p_spawn.add_argument("--engine", default="auto", choices=["auto", "agy", "omp"], help="引擎（預設跟隨主大腦）")
    p_spawn.add_argument("--name", default="", help="顯示名稱")
    p_spawn.add_argument("--task-title", default="", help="任務標題")
    p_spawn.add_argument("--criteria", default="", help="驗收標準")
    p_spawn.add_argument("--worktree", action="store_true", help="啟用 Git Worktree 隔離")
    p_spawn.add_argument("--no-review", action="store_true", help="略過自動品管審查")
    p_spawn.add_argument("--backlog-id", default="", help="關聯 Backlog 提案 ID（驗收合流後自動結案）")
    p_spawn.add_argument("--post-merge-cmd", default="", help="Worktree 合流且品管通過後於目標專案目錄背景執行的交付指令")

    sub.add_parser("list", help="列出所有活躍與待命 Workers")

    p_log = sub.add_parser("log", help="讀取 Worker 最新 JSONL / 事件日誌")
    p_log.add_argument("--id", required=True, help="Worker ID")
    p_log.add_argument("--lines", type=int, default=80, help="行數")

    p_close = sub.add_parser("close", help="手動關閉並歸檔 Worker")
    p_close.add_argument("--id", required=True, help="Worker ID")

    args = parser.parse_args()
    try:
        if args.cmd == "spawn":
            res = _api_request("POST", "/api/workers/spawn", {
                "cwd": args.cwd,
                "prompt": args.prompt,
                "worker_role": args.role,
                "origin": args.origin,
                "engine": None if args.engine == "auto" else args.engine,
                "name": args.name,
                "task_title": args.task_title,
                "criteria": args.criteria,
                "use_worktree": bool(args.worktree),
                "no_review": bool(args.no_review),
                "backlog_id": args.backlog_id,
                "post_merge_cmd": args.post_merge_cmd,
            })
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif args.cmd == "list":
            res = _api_request("GET", "/api/workers")
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif args.cmd == "log":
            res = _api_request("GET", f"/api/workers/{args.id}/log?lines={args.lines}")
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif args.cmd == "close":
            res = _api_request("POST", f"/api/workers/{args.id}/close", {})
            print(json.dumps(res, ensure_ascii=False, indent=2))
    except urllib.error.HTTPError as e:
        print(f"HTTP {e.code}: {e.read().decode('utf-8', errors='replace')}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
