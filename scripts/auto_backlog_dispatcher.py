#!/usr/bin/env python3
"""零 Token 背景自動派工排程器 (Auto Backlog Dispatcher)。

職責：
1. 定期巡檢（預設每 300 秒，支援 --once 單次執行），完全不消耗 LLM Token。
2. 追蹤上一筆自動派工的完工或失敗熔斷狀態（達 max_failures 上限自動退回 refining 並推播 Telegram）。
3. 當總開關開啟、5h/7d 額度皆大於門檻、無進行中 Herdr 任務、且滿足完工冷卻 / 對話閒置「先到者觸發」規則時，
   依 pinned DESC, updated_at ASC 挑選最優先的 ready 提案自動開啟 Herdr 子代理執行。
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import html
import json
import os
from pathlib import Path
import signal
import sys
import time
from typing import Any, Dict, List, Optional

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from common.venv_guard import ensure_venv
ensure_venv()

from backlog_store import (
    build_dispatch_prompt,
    evaluate_auto_dispatch_timing,
    get_auto_dispatch_config,
    get_backlog_item,
    mark_backlog_dispatched,
    record_auto_dispatch_failure,
    record_auto_dispatch_success,
    select_next_auto_dispatch_item,
    update_auto_dispatch_config,
)
from config import settings
from quota_service import QuotaService


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _send_telegram_notice(message_html: str) -> bool:
    token = getattr(settings, "TELEGRAM_BOT_TOKEN", "") or os.getenv("TELEGRAM_BOT_TOKEN", "")
    chat_id = getattr(settings, "TELEGRAM_CHAT_ID", "") or os.getenv("TELEGRAM_CHAT_ID", "")
    if not token or not chat_id:
        return False
    import urllib.request

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = json.dumps({
        "chat_id": str(chat_id),
        "text": message_html[:4000],
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            return resp.status == 200
    except Exception as ex:
        print(f"[AutoBacklogDispatcher] ⚠️ Telegram 通知失敗: {ex}", file=sys.stderr)
        return False


def resolve_project_cwd(project: str) -> Optional[Path]:
    clean = (project or "").strip().lstrip("@")
    if not clean or clean in {"general", "personal-assistant", settings.BASE_DIR.name}:
        return settings.BASE_DIR.resolve()

    env_root = (os.getenv("HERDR_WORKSPACE_ROOT") or "").strip()
    workspace_root = Path(env_root).expanduser() if env_root else settings.BASE_DIR.parent
    candidate = (workspace_root / clean).resolve()
    if candidate.is_dir():
        return candidate
    return settings.BASE_DIR.resolve()


def _load_json_list(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _list_live_herdr_agents() -> List[Dict[str, Any]]:
    try:
        from scripts.herdr_coordinator import list_herdr_agents
        return list_herdr_agents() or []
    except Exception:
        return []


def has_active_herdr_work(live_agents: Optional[List[Dict[str, Any]]] = None) -> tuple[bool, str]:
    pending_file = settings.DATA_DIR / "pending_actions.json"
    for act in _load_json_list(pending_file):
        st = str(act.get("status") or "").strip().lower()
        if st in {"working", "retrying"}:
            return True, f"pending_action_busy:{act.get('agent') or act.get('id')}"

    agents = live_agents if live_agents is not None else _list_live_herdr_agents()
    for ag in agents:
        st = str(ag.get("agent_status") or "").strip().lower()
        if st == "working":
            return True, f"herdr_agent_working:{ag.get('agent')}"

    return False, "idle"


def _notify_circuit_breaker(item: Dict[str, Any], max_failures: int, reason: str) -> None:
    title = html.escape(str(item.get("title") or item.get("id") or "未命名提案"))
    project = html.escape(str(item.get("project") or "general"))
    item_id = html.escape(str(item.get("id") or ""))
    detail = html.escape((reason or "自動派工執行異常")[:240])
    msg = (
        f"🛑 <b>Backlog 自動派工失敗熔斷</b>\n\n"
        f"• <b>提案</b>：[{project}] {title} (<code>{item_id}</code>)\n"
        f"• <b>連續失敗</b>：已達上限 {max_failures} 次，狀態已自動退回 <b>討論中 (refining)</b>\n"
        f"• <b>最近原因</b>：{detail}\n\n"
        f"請檢視規格或排除環境問題後再重新標記為可派工。"
    )
    _send_telegram_notice(msg)


def reconcile_active_auto_dispatch(
    db_path: Optional[Path | str] = None,
    live_agents: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    cfg = get_auto_dispatch_config(db_path=db_path)
    active_item_id = (cfg.get("active_item_id") or "").strip()
    active_agent = (cfg.get("active_agent") or "").strip()
    if not active_item_id:
        return {"state": "none"}

    item = get_backlog_item(active_item_id, db_path=db_path)
    if not item:
        update_auto_dispatch_config({"active_item_id": "", "active_agent": ""}, db_path=db_path)
        return {"state": "cleared_missing_item", "item_id": active_item_id}

    pending_actions = _load_json_list(settings.DATA_DIR / "pending_actions.json")
    history_actions = _load_json_list(settings.DATA_DIR / "herdr_history.json")
    agents = live_agents if live_agents is not None else _list_live_herdr_agents()

    if active_agent:
        for act in pending_actions:
            if str(act.get("agent") or "").strip() == active_agent:
                st = str(act.get("status") or "").strip().lower()
                q_text = str(act.get("question") or act.get("summary") or "").strip()
                if st in {"working", "retrying"}:
                    return {"state": "running", "item_id": active_item_id, "agent": active_agent}
                if st == "completed":
                    if q_text.startswith("⚠️"):
                        failed_item = record_auto_dispatch_failure(active_item_id, db_path=db_path)
                        update_auto_dispatch_config({"active_item_id": "", "active_agent": ""}, db_path=db_path)
                        if failed_item and failed_item.get("circuit_broken"):
                            _notify_circuit_breaker(failed_item, int(cfg.get("max_failures", 2)), q_text)
                        return {"state": "failed", "item_id": active_item_id, "item": failed_item}
                    done_item = record_auto_dispatch_success(active_item_id, db_path=db_path)
                    return {"state": "completed", "item_id": active_item_id, "item": done_item}

        for h in history_actions:
            if str(h.get("agent") or "").strip() == active_agent:
                q_text = str(h.get("question") or h.get("summary") or "").strip()
                if q_text.startswith("⚠️"):
                    failed_item = record_auto_dispatch_failure(active_item_id, db_path=db_path)
                    update_auto_dispatch_config({"active_item_id": "", "active_agent": ""}, db_path=db_path)
                    if failed_item and failed_item.get("circuit_broken"):
                        _notify_circuit_breaker(failed_item, int(cfg.get("max_failures", 2)), q_text)
                    return {"state": "failed", "item_id": active_item_id, "item": failed_item}
                done_item = record_auto_dispatch_success(active_item_id, db_path=db_path)
                return {"state": "completed", "item_id": active_item_id, "item": done_item}

        for ag in agents:
            if str(ag.get("agent") or "").strip() == active_agent:
                st = str(ag.get("agent_status") or "").strip().lower()
                if st == "working":
                    return {"state": "running", "item_id": active_item_id, "agent": active_agent}

    # 若在 pending_actions、history 與活著的 Herdr Agent 都找不到，視為異常中斷並計入失敗熔斷
    failed_item = record_auto_dispatch_failure(active_item_id, db_path=db_path)
    update_auto_dispatch_config({"active_item_id": "", "active_agent": ""}, db_path=db_path)
    if failed_item and failed_item.get("circuit_broken"):
        _notify_circuit_breaker(failed_item, int(cfg.get("max_failures", 2)), "背景子代理已結束但未回報正常完工紀錄")
    return {"state": "lost_failed", "item_id": active_item_id, "item": failed_item}


def _spawn_dispatch_for_item(item: Dict[str, Any], cwd: Path) -> Dict[str, Any]:
    from scripts.herdr_coordinator import spawn_and_dispatch

    prompt = build_dispatch_prompt(item)
    project_name = (item.get("project") or "general").strip() or "general"
    canonical_title = (item.get("title") or "Backlog 任務").strip()
    return spawn_and_dispatch(
        cwd=str(cwd),
        prompt=prompt,
        label=f"auto-{item['id'][:6]}",
        kind="omp",
        name=f"自動派工 · {project_name} · {canonical_title[:28]}",
        task_title=canonical_title,
    )

def run_auto_dispatch_cycle(
    db_path: Optional[Path | str] = None,
    now: Optional[datetime] = None,
    quota_service: Optional[QuotaService] = None,
    dispatcher_fn: Optional[Any] = None,
    live_agents: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    agents = live_agents if live_agents is not None else _list_live_herdr_agents()
    reconciled = reconcile_active_auto_dispatch(db_path=db_path, live_agents=agents)
    if reconciled.get("state") == "running":
        return {
            "triggered": False,
            "reason": f"active_auto_dispatch_running:{reconciled.get('agent')}",
            "reconciled": reconciled,
        }

    cfg = get_auto_dispatch_config(db_path=db_path)
    if not cfg.get("enabled"):
        return {
            "triggered": False,
            "reason": "disabled",
            "reconciled": reconciled,
        }

    busy, busy_reason = has_active_herdr_work(live_agents=agents)
    if busy:
        return {
            "triggered": False,
            "reason": busy_reason,
            "reconciled": reconciled,
        }

    candidate = select_next_auto_dispatch_item(db_path=db_path)
    if not candidate:
        return {
            "triggered": False,
            "reason": "no_ready_items",
            "reconciled": reconciled,
        }

    qs = quota_service or QuotaService()
    summary = qs.get_quota_summary(force_refresh=False)
    g_info = summary.get("gemini", {})
    rem_5h = float((g_info.get("rolling_5h") or {}).get("remaining_pct", 0.0))
    rem_7d = float((g_info.get("weekly_7d") or {}).get("remaining_pct", 0.0))
    min_5h = float(cfg.get("min_5h_pct", 50.0))
    min_7d = float(cfg.get("min_7d_pct", 50.0))

    if rem_5h <= min_5h or rem_7d <= min_7d:
        return {
            "triggered": False,
            "reason": f"quota_below_threshold:5h={rem_5h}%<={min_5h}%,7d={rem_7d}%<={min_7d}%",
            "quota": {"5h": rem_5h, "7d": rem_7d},
            "reconciled": reconciled,
        }

    timing = evaluate_auto_dispatch_timing(cfg, now=now)
    if not timing.get("ready"):
        return {
            "triggered": False,
            "reason": timing.get("reason", "timing_not_ready"),
            "timing": timing,
            "quota": {"5h": rem_5h, "7d": rem_7d},
            "reconciled": reconciled,
        }

    cwd = resolve_project_cwd(candidate.get("project", "general"))
    if not cwd or not cwd.is_dir():
        failed = record_auto_dispatch_failure(candidate["id"], db_path=db_path)
        if failed and failed.get("circuit_broken"):
            _notify_circuit_breaker(failed, int(cfg.get("max_failures", 2)), f"找不到專案目錄：{candidate.get('project')}")
        return {
            "triggered": False,
            "reason": "project_cwd_not_found",
            "item": failed,
            "reconciled": reconciled,
        }

    dispatch_call = dispatcher_fn or _spawn_dispatch_for_item
    try:
        dispatch_res = dispatch_call(candidate, cwd)
    except Exception as ex:
        dispatch_res = {"success": False, "error": str(ex)}

    if not isinstance(dispatch_res, dict) or not dispatch_res.get("success"):
        err_msg = str((dispatch_res or {}).get("error") or (dispatch_res or {}).get("message") or "spawn_dispatch_failed")
        failed = record_auto_dispatch_failure(candidate["id"], db_path=db_path)
        if failed and failed.get("circuit_broken"):
            _notify_circuit_breaker(failed, int(cfg.get("max_failures", 2)), err_msg)
        return {
            "triggered": False,
            "reason": f"dispatch_failed:{err_msg}",
            "item": failed,
            "reconciled": reconciled,
        }

    agent_name = str(dispatch_res.get("agent") or "").strip()
    dispatched_item = mark_backlog_dispatched(candidate["id"], task_id=agent_name, db_path=db_path)
    update_auto_dispatch_config(
        {
            "active_item_id": candidate["id"],
            "active_agent": agent_name,
            "last_dispatched_at": _now_iso(),
        },
        db_path=db_path,
    )
    return {
        "triggered": True,
        "reason": timing.get("reason", "dispatched"),
        "item": dispatched_item,
        "agent": agent_name,
        "cwd": str(cwd),
        "quota": {"5h": rem_5h, "7d": rem_7d},
        "reconciled": reconciled,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="零 Token 背景自動派工排程器")
    parser.add_argument("--once", action="store_true", help="執行單次檢查後立即退出")
    parser.add_argument("--interval", type=int, default=300, help="常駐輪詢間隔秒數（預設 300 秒）")
    parser.add_argument("--db", default=None, help="自訂 backlog.db 路徑")
    args = parser.parse_args()

    if args.once:
        res = run_auto_dispatch_cycle(db_path=args.db)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    stop_flag = False

    def _handle_sig(signum, frame):
        nonlocal stop_flag
        stop_flag = True
        print(f"\n[AutoBacklogDispatcher] 收到訊號 {signum}，準備結束背景排程。", flush=True)

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    interval_sec = max(15, int(args.interval or 300))
    print(f"[AutoBacklogDispatcher] 🚀 啟動零 Token 自動派工背景巡檢（間隔 {interval_sec}s）...", flush=True)

    while not stop_flag:
        try:
            res = run_auto_dispatch_cycle(db_path=args.db)
            stamp = datetime.now().strftime("%H:%M:%S")
            if res.get("triggered"):
                item = res.get("item") or {}
                print(
                    f"[{stamp}] ✅ 已自動派工 [{item.get('project')}] {item.get('title')} -> {res.get('agent')} (reason={res.get('reason')})",
                    flush=True,
                )
            else:
                print(f"[{stamp}] ⏸️ 略過 ({res.get('reason')})", flush=True)
        except Exception as ex:
            print(f"[AutoBacklogDispatcher] ⚠️ 巡檢迴圈異常: {ex}", file=sys.stderr, flush=True)

        for _ in range(interval_sec):
            if stop_flag:
                break
            time.sleep(1)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
