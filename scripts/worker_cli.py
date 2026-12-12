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
from typing import Any, Dict, List, Optional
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

_ACTIVE_LIST_STATUSES = frozenset({"working", "idle", "needs_attention"})
_LIVE_PREVIEW_MAX_LEN = 160


def _truncate_preview(text: Any, max_len: int = _LIVE_PREVIEW_MAX_LEN) -> str:
    clean = " ".join(str(text or "").split()).strip()
    if len(clean) <= max_len:
        return clean
    return clean[: max_len - 1].rstrip() + "…"


def _format_spawn_output(res: Dict[str, Any], full: bool = False) -> Dict[str, Any]:
    if full:
        return res
    worker_id = str(res.get("worker_id") or res.get("agent") or "").strip()
    actions = res.get("actions")
    matched_action: Dict[str, Any] = {}
    if isinstance(actions, list) and worker_id:
        for item in actions:
            if not isinstance(item, dict):
                continue
            if str(item.get("agent") or "").strip() == worker_id or str(item.get("id") or "").strip() == worker_id:
                matched_action = item
                break
    worktree_branch = str(res.get("worktree_branch") or matched_action.get("worktree_branch") or "")
    model_name = str(res.get("model_name") or res.get("model") or matched_action.get("model_name") or "")
    return {
        "status": res.get("status", "ok"),
        "worker_id": worker_id,
        "agent": str(res.get("agent") or worker_id),
        "backlog_id": str(res.get("backlog_id") or matched_action.get("backlog_id") or ""),
        "cwd": str(res.get("cwd") or matched_action.get("cwd") or ""),
        "post_merge_cmd": str(res.get("post_merge_cmd") or matched_action.get("post_merge_cmd") or ""),
        "worktree_branch": worktree_branch,
        "model_name": model_name,
        "attention_count": int(res.get("attention_count") or 0),
        "working_count": int(res.get("working_count") or 0),
    }


def _format_close_output(res: Dict[str, Any], full: bool = False) -> Dict[str, Any]:
    if full:
        return res
    return {
        "status": res.get("status", "ok"),
        "closed": bool(res.get("closed", True)),
        "worker_id": str(res.get("worker_id") or ""),
        "attention_count": int(res.get("attention_count") or 0),
        "working_count": int(res.get("working_count") or 0),
    }


def _format_list_output(res: Dict[str, Any], full: bool = False) -> Dict[str, Any]:
    if full:
        return res
    raw_items = res.get("workers") if isinstance(res.get("workers"), list) else res.get("agents")
    items: List[Dict[str, Any]] = raw_items if isinstance(raw_items, list) else []
    filtered: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        status = str(item.get("status") or "").strip().lower()
        if status not in _ACTIVE_LIST_STATUSES:
            continue
        worker_id = str(item.get("worker_id") or item.get("id") or item.get("agent") or "").strip()
        filtered.append({
            "worker_id": worker_id,
            "status": status,
            "backlog_id": str(item.get("backlog_id") or ""),
            "task_title": str(item.get("task_title") or item.get("title") or item.get("name") or ""),
            "elapsed_seconds": int(item.get("elapsed_seconds") or 0),
            "live_preview": _truncate_preview(item.get("live_preview") or ""),
        })
    return {
        "workers": filtered,
        "count": len(filtered),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Headless Resident Workers CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_spawn = sub.add_parser("spawn", help="啟動無頭長駐 Worker 執行任務")
    p_spawn.add_argument("--cwd", default=str(BASE_DIR), help="目標專案目錄")
    p_spawn.add_argument("--prompt", "-p", required=True, help="任務指令")
    p_spawn.add_argument("--role", default="general", choices=["coding", "research", "general", "reviewer", "backlog"], help="Worker 角色（預設讀取對應 role_profiles；backlog 自動對應 coding）")
    p_spawn.add_argument("--origin", default="main_brain", help="任務來源")
    p_spawn.add_argument("--engine", default="auto", choices=["auto", "agy", "omp"], help="覆蓋引擎（預設讀取角色設定）")
    p_spawn.add_argument("--model", default="", help="覆蓋模型（預設讀取角色設定）")
    p_spawn.add_argument("--thinking", default="", choices=["", "low", "med", "high"], help="覆蓋思考深度（預設讀取角色設定）")
    p_spawn.add_argument("--name", default="", help="顯示名稱")
    p_spawn.add_argument("--task-title", default="", help="任務標題")
    p_spawn.add_argument("--criteria", default="", help="驗收標準")
    p_spawn.add_argument("--worktree", action="store_true", help="啟用 Git Worktree 隔離")
    p_spawn.add_argument("--no-review", action="store_true", help="略過自動品管審查")
    p_spawn.add_argument("--backlog-id", default="", help="關聯 Backlog 提案 ID（驗收合流後自動結案）")
    p_spawn.add_argument("--post-merge-cmd", default="", help="Worktree 合流且品管通過後於目標專案目錄背景執行的交付指令")
    p_spawn.add_argument("--full", action="store_true", help="輸出後端完整原始 JSON 回應（含 actions 與 history）")
    p_list = sub.add_parser("list", help="列出所有活躍與待命 Workers")
    p_list.add_argument("--full", action="store_true", help="輸出後端完整原始 JSON 回應")

    p_log = sub.add_parser("log", help="讀取 Worker 最新 JSONL / 事件日誌")
    p_log.add_argument("--id", required=True, help="Worker ID")
    p_log.add_argument("--lines", type=int, default=80, help="行數")

    p_close = sub.add_parser("close", help="手動關閉並歸檔 Worker")
    p_close.add_argument("--id", required=True, help="Worker ID")
    p_close.add_argument("--full", action="store_true", help="輸出後端完整原始 JSON 回應（含 actions 與 history）")
    args = parser.parse_args()
    try:
        if args.cmd == "spawn":
            res = _api_request("POST", "/api/workers/spawn", {
                "cwd": args.cwd,
                "prompt": args.prompt,
                "worker_role": args.role,
                "origin": args.origin,
                "engine": None if args.engine == "auto" else args.engine,
                "model": args.model,
                "thinking": args.thinking,
                "name": args.name,
                "task_title": args.task_title,
                "criteria": args.criteria,
                "use_worktree": bool(args.worktree),
                "no_review": bool(args.no_review),
                "backlog_id": args.backlog_id,
                "post_merge_cmd": args.post_merge_cmd,
            })
            out = _format_spawn_output(res, full=bool(args.full))
            print(json.dumps(out, ensure_ascii=False, indent=2))
        elif args.cmd == "list":
            res = _api_request("GET", "/api/workers")
            out = _format_list_output(res, full=bool(args.full))
            print(json.dumps(out, ensure_ascii=False, indent=2))
        elif args.cmd == "log":
            res = _api_request("GET", f"/api/workers/{args.id}/log?lines={args.lines}")
            print(json.dumps(res, ensure_ascii=False, indent=2))
        elif args.cmd == "close":
            res = _api_request("POST", f"/api/workers/{args.id}/close", {})
            out = _format_close_output(res, full=bool(args.full))
            print(json.dumps(out, ensure_ascii=False, indent=2))
    except urllib.error.HTTPError as e:
        print(f"HTTP {e.code}: {e.read().decode('utf-8', errors='replace')}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
