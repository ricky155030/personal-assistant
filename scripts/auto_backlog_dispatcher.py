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
    add_refining_proposal,
    build_dispatch_prompt,
    build_nightly_draft_prompt,
    evaluate_auto_dispatch_timing,
    get_auto_dispatch_config,
    get_backlog_item,
    get_nightly_new_quota_remaining,
    get_role_profile,
    is_nightly_window,
    list_backlog_items,
    mark_backlog_dispatched,
    record_auto_dispatch_failure,
    record_auto_dispatch_success,
    select_next_auto_dispatch_item,
    select_next_pending_draft_item,
    update_auto_dispatch_config,
    update_backlog_item,
    validate_draft_proposal_context,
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



def _list_workspace_project_names() -> List[str]:
    env_root = (os.getenv("HERDR_WORKSPACE_ROOT") or "").strip()
    workspace_root = Path(env_root).expanduser() if env_root else settings.BASE_DIR.parent
    if not workspace_root.is_dir():
        return [settings.BASE_DIR.name]
    names: List[str] = []
    for child in sorted(workspace_root.iterdir(), key=lambda p: p.name.lower()):
        if child.name.startswith(".") or not child.is_dir():
            continue
        if (child / ".git").exists() or (child / "pyproject.toml").exists() or (child / "package.json").exists():
            names.append(child.name)
    return names or [settings.BASE_DIR.name]


def _parse_proposals_payload(raw_json: str) -> Optional[List[Dict[str, Any]]]:
    try:
        parsed = json.loads(raw_json)
    except Exception:
        return None
    if isinstance(parsed, dict) and isinstance(parsed.get("proposals"), list):
        return [p for p in parsed["proposals"] if isinstance(p, dict)]
    return None


def _extract_draft_proposals_from_text(raw_text: str) -> Optional[List[Dict[str, Any]]]:
    import re

    text = (raw_text or "").strip()
    if not text:
        return None
    candidates: List[str] = []
    for m in re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL | re.IGNORECASE):
        candidates.append(m.group(1))
    brace_start = text.find("{")
    brace_end = text.rfind("}")
    if brace_start != -1 and brace_end > brace_start:
        candidates.append(text[brace_start : brace_end + 1])
    for raw_json in reversed(candidates):
        parsed = _parse_proposals_payload(raw_json)
        if parsed is not None:
            return parsed
    return None


def _resolve_draft_artifact_path(output_path_str: str) -> Optional[Path]:
    raw = (output_path_str or "").strip()
    if not raw:
        return None
    candidate = Path(raw).expanduser()
    if candidate.is_absolute():
        return candidate
    if candidate.exists():
        return candidate
    return settings.BASE_DIR / candidate


def _read_draft_proposals_from_artifact_file(output_path_str: str) -> tuple[Optional[List[Dict[str, Any]]], str]:
    artifact_path = _resolve_draft_artifact_path(output_path_str)
    if artifact_path is None or not artifact_path.exists():
        return None, "artifact_missing"
    try:
        raw_text = artifact_path.read_text(encoding="utf-8")
    except Exception as ex:
        try:
            artifact_path.unlink(missing_ok=True)
        except Exception:
            pass
        return None, f"artifact_read_error:{ex}"

    try:
        artifact_path.unlink(missing_ok=True)
    except Exception:
        pass

    parsed = _parse_proposals_payload(raw_text.strip())
    if parsed is None:
        parsed = _extract_draft_proposals_from_text(raw_text)
    if parsed is None:
        return None, "artifact_invalid_json"
    return parsed, "artifact_file"


def _extract_draft_proposals_from_turns_reverse(
    agent_name: str,
    pending_actions: List[Dict[str, Any]],
    history_actions: List[Dict[str, Any]],
) -> tuple[Optional[List[Dict[str, Any]]], str]:
    try:
        from scripts.herdr_coordinator import read_session_turns

        turns = read_session_turns(agent_name)
        outputs = [str(o).strip() for o in (turns.get("assistant_outputs") or []) if str(o).strip()]
        for out_text in reversed(outputs):
            parsed = _extract_draft_proposals_from_text(out_text)
            if parsed is not None:
                return parsed, "session_turns_reverse"
        latest = str(turns.get("latest_reply") or "").strip()
        if latest:
            parsed = _extract_draft_proposals_from_text(latest)
            if parsed is not None:
                return parsed, "session_latest_reply"
    except Exception:
        pass

    for act in reversed(pending_actions):
        if str(act.get("agent") or "").strip() == agent_name:
            for key in ("summary", "question", "terminal_tail"):
                val = str(act.get(key) or "").strip()
                parsed = _extract_draft_proposals_from_text(val)
                if parsed is not None:
                    return parsed, f"pending_actions.{key}"

    for h in reversed(history_actions):
        if str(h.get("agent") or "").strip() == agent_name:
            for key in ("summary", "question"):
                val = str(h.get(key) or "").strip()
                parsed = _extract_draft_proposals_from_text(val)
                if parsed is not None:
                    return parsed, f"history_actions.{key}"

    return None, "no_valid_proposals_json_in_turns"


def _notify_draft_parse_failure(
    mode: str,
    item: Optional[Dict[str, Any]],
    agent_name: str,
    reason: str,
) -> None:
    safe_mode = html.escape(mode or "unknown")
    safe_agent = html.escape(agent_name or "unknown")
    safe_reason = html.escape((reason or "parse_failed")[:240])
    if item:
        title = html.escape(str(item.get("title") or item.get("id") or "未命名提案"))
        item_id = html.escape(str(item.get("id") or ""))
        target_line = f"• <b>提案</b>：{title} (<code>{item_id}</code>)\n"
    else:
        target_line = ""
    msg = (
        f"⚠️ <b>夜間規格草擬結案解析異常（已啟動防覆寫保護）</b>\n\n"
        f"• <b>軌道</b>：<code>{safe_mode}</code>（Agent: <code>{safe_agent}</code>）\n"
        f"{target_line}"
        f"• <b>異常原因</b>：<code>{safe_reason}</code>\n\n"
        f"已嚴格保留資料庫既有內容與狀態不覆寫，請檢視紀錄或重新觸發草擬。"
    )
    _send_telegram_notice(msg)


def _reconcile_active_nightly_draft(
    cfg: Dict[str, Any],
    pending_actions: List[Dict[str, Any]],
    history_actions: List[Dict[str, Any]],
    agents: List[Dict[str, Any]],
    db_path: Optional[Path | str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    draft_mode = (cfg.get("active_draft_mode") or "").strip()
    draft_item_id = (cfg.get("active_draft_item_id") or "").strip()
    draft_agent = (cfg.get("active_draft_agent") or "").strip()
    draft_output_path = (cfg.get("active_draft_output_path") or "").strip()

    completed = False
    failed_reason = ""
    for act in pending_actions:
        if str(act.get("agent") or "").strip() == draft_agent:
            st = str(act.get("status") or "").strip().lower()
            q_text = str(act.get("question") or act.get("summary") or "").strip()
            if st in {"working", "retrying"}:
                return {"state": "draft_running", "mode": draft_mode, "agent": draft_agent, "item_id": draft_item_id}
            if st == "completed":
                if q_text.startswith("⚠️"):
                    failed_reason = q_text
                else:
                    completed = True
                break

    if not completed and not failed_reason:
        for h in history_actions:
            if str(h.get("agent") or "").strip() == draft_agent:
                q_text = str(h.get("question") or h.get("summary") or "").strip()
                if q_text.startswith("⚠️"):
                    failed_reason = q_text
                else:
                    completed = True
                break

    if not completed and not failed_reason:
        for ag in agents:
            if str(ag.get("agent") or "").strip() == draft_agent:
                st = str(ag.get("agent_status") or "").strip().lower()
                if st == "working":
                    return {"state": "draft_running", "mode": draft_mode, "agent": draft_agent, "item_id": draft_item_id}

    finish_stamp = (now or datetime.now(timezone.utc).astimezone()).isoformat(timespec="seconds")
    clear_patch: Dict[str, Any] = {
        "active_draft_mode": "",
        "active_draft_item_id": "",
        "active_draft_agent": "",
        "active_draft_output_path": "",
        "last_draft_finish_at": finish_stamp,
    }
    if not completed:
        stale_artifact = _resolve_draft_artifact_path(draft_output_path)
        if stale_artifact is not None:
            try:
                stale_artifact.unlink(missing_ok=True)
            except Exception:
                pass
        update_auto_dispatch_config(clear_patch, db_path=db_path)
        return {
            "state": "draft_failed",
            "mode": draft_mode,
            "agent": draft_agent,
            "item_id": draft_item_id,
            "reason": failed_reason or "draft_agent_lost",
        }

    proposals, source_used = _read_draft_proposals_from_artifact_file(draft_output_path)
    if proposals is None:
        fallback_proposals, fallback_source = _extract_draft_proposals_from_turns_reverse(
            draft_agent,
            pending_actions,
            history_actions,
        )
        if fallback_proposals is not None:
            proposals = fallback_proposals
            source_used = fallback_source
        else:
            source_used = f"{source_used}+{fallback_source}"

    if draft_mode == "track_a" and draft_item_id:
        existing = get_backlog_item(draft_item_id, db_path=db_path)
        if not existing:
            update_auto_dispatch_config(clear_patch, db_path=db_path)
            return {
                "state": "draft_missing_item",
                "mode": draft_mode,
                "agent": draft_agent,
                "item_id": draft_item_id,
            }

        validation_error = ""
        selected_prop: Optional[Dict[str, Any]] = None
        if not proposals:
            validation_error = f"empty_or_unparseable_proposals:{source_used}"
        else:
            matched = next(
                (p for p in proposals if str(p.get("item_id") or "").strip() == draft_item_id),
                proposals[0],
            )
            prop_item_id = str(matched.get("item_id") or "").strip()
            if prop_item_id and prop_item_id != draft_item_id:
                validation_error = f"item_id_mismatch:expected={draft_item_id},got={prop_item_id}"
            else:
                prop_title = str(matched.get("title") or "").strip()
                prop_ctx = str(matched.get("context") or "").strip()
                if not prop_title:
                    validation_error = "missing_proposal_title"
                else:
                    ctx_ok, ctx_reason = validate_draft_proposal_context(prop_ctx)
                    if not ctx_ok:
                        validation_error = f"invalid_context:{ctx_reason}"
                    else:
                        selected_prop = matched

        if selected_prop is None:
            update_auto_dispatch_config(clear_patch, db_path=db_path)
            _notify_draft_parse_failure(draft_mode, existing, draft_agent, validation_error)
            return {
                "state": "draft_parse_failed",
                "mode": draft_mode,
                "agent": draft_agent,
                "item_id": draft_item_id,
                "reason": validation_error,
                "item": existing,
            }

        refined_title = str(selected_prop.get("title") or "").strip() or existing["title"]
        raw_proj = str(selected_prop.get("project") or "").strip()
        refined_proj = raw_proj if raw_proj and raw_proj.lower() != "general" else (existing.get("project") or "general")
        refined_ctx = str(selected_prop.get("context") or "").strip()
        updated_item = update_backlog_item(
            draft_item_id,
            title=refined_title,
            project=refined_proj,
            context=refined_ctx,
            status="refining",
            db_path=db_path,
        )
        update_auto_dispatch_config(clear_patch, db_path=db_path)
        return {
            "state": "draft_completed",
            "mode": draft_mode,
            "agent": draft_agent,
            "source": source_used,
            "item": updated_item,
        }

    if proposals is None:
        update_auto_dispatch_config(clear_patch, db_path=db_path)
        _notify_draft_parse_failure(draft_mode, None, draft_agent, source_used)
        return {
            "state": "draft_parse_failed",
            "mode": draft_mode,
            "agent": draft_agent,
            "reason": source_used,
        }

    remaining_quota, night_key = get_nightly_new_quota_remaining(cfg, now=now)
    used_so_far = int(cfg.get("nightly_new_count", 0)) if (cfg.get("nightly_date") or "") == night_key else 0
    created_items: List[Dict[str, Any]] = []
    skipped_invalid = 0
    for prop in proposals:
        if len(created_items) >= remaining_quota:
            break
        p_title = str(prop.get("title") or "").strip()
        p_proj = str(prop.get("project") or "general").strip() or "general"
        p_ctx = str(prop.get("context") or "").strip()
        p_src = str(prop.get("source_query") or f"夜間草擬 ({draft_mode})").strip()
        ctx_ok, _ = validate_draft_proposal_context(p_ctx)
        if not p_title or not ctx_ok:
            skipped_invalid += 1
            continue
        added = add_refining_proposal(
            title=p_title,
            project=p_proj,
            context=p_ctx,
            source_query=p_src,
            db_path=db_path,
        )
        if added is not None:
            created_items.append(added)

    clear_patch["nightly_date"] = night_key
    clear_patch["nightly_new_count"] = used_so_far + len(created_items)
    update_auto_dispatch_config(clear_patch, db_path=db_path)
    return {
        "state": "draft_completed",
        "mode": draft_mode,
        "agent": draft_agent,
        "source": source_used,
        "created_count": len(created_items),
        "skipped_invalid": skipped_invalid,
        "items": created_items,
    }
def reconcile_active_auto_dispatch(
    db_path: Optional[Path | str] = None,
    live_agents: Optional[List[Dict[str, Any]]] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    cfg = get_auto_dispatch_config(db_path=db_path)
    pending_actions = _load_json_list(settings.DATA_DIR / "pending_actions.json")
    history_actions = _load_json_list(settings.DATA_DIR / "herdr_history.json")
    agents = live_agents if live_agents is not None else _list_live_herdr_agents()

    active_draft_agent = (cfg.get("active_draft_agent") or "").strip()
    if active_draft_agent:
        return _reconcile_active_nightly_draft(
            cfg=cfg,
            pending_actions=pending_actions,
            history_actions=history_actions,
            agents=agents,
            db_path=db_path,
            now=now,
        )

    active_item_id = (cfg.get("active_item_id") or "").strip()
    active_agent = (cfg.get("active_agent") or "").strip()
    if not active_item_id:
        return {"state": "none"}

    item = get_backlog_item(active_item_id, db_path=db_path)
    if not item:
        update_auto_dispatch_config({"active_item_id": "", "active_agent": ""}, db_path=db_path)
        return {"state": "cleared_missing_item", "item_id": active_item_id}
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


def _read_brain_prefs() -> Dict[str, Any]:
    prefs_path = settings.DATA_DIR / "brain_prefs.json"
    if not prefs_path.exists():
        return {}
    try:
        data = json.loads(prefs_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def resolve_target_role_profile(cfg: Dict[str, Any], role: str = "coding") -> tuple[str, str, str]:
    """依 role_profiles 解析目標角色的 (engine, model, thinking)；未指定時跟隨主大腦偏好。"""
    prefs = _read_brain_prefs()
    profiles = cfg.get("role_profiles") if isinstance(cfg.get("role_profiles"), dict) else {}
    entry = profiles.get(role) if isinstance(profiles.get(role), dict) else {}
    has_explicit_legacy = (role == "coding") and ("engine" in cfg or "model" in cfg) and not entry
    if not entry and not has_explicit_legacy:
        try:
            entry = get_role_profile(role)
        except Exception:
            entry = {}

    raw_engine = str(entry.get("engine") if "engine" in entry else cfg.get("engine", "")).strip().lower()
    if raw_engine not in {"omp", "agy"}:
        brain_eng = str(prefs.get("active_engine") or "").strip().lower()
        eff_engine = brain_eng if brain_eng in {"omp", "agy"} else "omp"
    else:
        eff_engine = raw_engine

    raw_model = str(entry.get("model") if "model" in entry else cfg.get("model", "")).strip()
    if raw_model:
        eff_model = raw_model
    else:
        active_models = prefs.get("active_models") if isinstance(prefs.get("active_models"), dict) else {}
        eff_model = str(active_models.get(eff_engine) or "").strip()
    raw_thinking = str(entry.get("thinking") or "med").strip().lower()
    if raw_thinking == "medium":
        raw_thinking = "med"
    eff_thinking = raw_thinking if raw_thinking in {"low", "med", "high"} else "med"
    return eff_engine, eff_model, eff_thinking


def resolve_target_engine_and_model(cfg: Dict[str, Any]) -> tuple[str, str]:
    """向下相容介面：解析 coding 角色目標引擎與模型。"""
    eff_engine, eff_model, _ = resolve_target_role_profile(cfg, role="coding")
    return eff_engine, eff_model

def resolve_quota_for_target(
    qs: QuotaService,
    engine: str,
    model: str,
) -> tuple[float, float, str]:
    """依目標引擎與模型查詢對應的 5h 與 7d 剩餘額度百分比，回傳 (rem_5h, rem_7d, source)。"""
    summary = qs.get_quota_summary(force_refresh=False)
    eff_engine = (engine or "omp").strip().lower()
    eff_model = (model or "").strip()

    if eff_engine == "omp":
        provider_id = eff_model.split("/", 1)[0].strip().lower() if "/" in eff_model else ""
        if provider_id and not provider_id.startswith("gemini-gw-"):
            return 100.0, 100.0, f"omp:{provider_id}"
        gateways = summary.get("gateways")
        if not isinstance(gateways, list) or not gateways:
            try:
                gateways = qs.fetch_gateway_quotas()
            except Exception:
                gateways = []
        if isinstance(gateways, list) and gateways:
            matched_gw = None
            if provider_id:
                matched_gw = next(
                    (g for g in gateways if str(g.get("id") or "").strip().lower() == provider_id),
                    None,
                )
            if matched_gw is None:
                matched_gw = next(
                    (g for g in gateways if g.get("online") and g.get("has_usage")),
                    gateways[0],
                )
            if matched_gw and matched_gw.get("online") and matched_gw.get("has_usage"):
                r5h = matched_gw.get("rolling_5h_remaining_pct")
                r7d = matched_gw.get("weekly_remaining_pct")
                if r5h is not None and r7d is not None:
                    return float(r5h), float(r7d), f"gateway:{matched_gw.get('id')}"
            return 0.0, 0.0, f"gateway_unavailable:{provider_id or 'omp'}"

    if eff_engine == "agy":
        m_lower = eff_model.lower()
        if m_lower in {"claude", "sonnet", "opus"} or m_lower.startswith("claude-"):
            tp = summary.get("third_party") or {}
            rem_5h = float((tp.get("rolling_5h") or {}).get("remaining_pct", 0.0))
            rem_7d = float((tp.get("weekly_7d") or {}).get("remaining_pct", 0.0))
            return rem_5h, rem_7d, "agy:third_party"
        if m_lower.startswith("argon"):
            argon = summary.get("argon") or {}
            if argon:
                rem_5h = float(argon.get("remaining_pct", 0.0))
                rem_7d = float(argon.get("weekly_remaining_pct", rem_5h))
                return rem_5h, rem_7d, "agy:argon"

    g_info = summary.get("gemini", {})
    rem_5h = float((g_info.get("rolling_5h") or {}).get("remaining_pct", 0.0))
    rem_7d = float((g_info.get("weekly_7d") or {}).get("remaining_pct", 0.0))
    return rem_5h, rem_7d, "agy:gemini"


def _spawn_dispatch_for_item(
    item: Dict[str, Any],
    cwd: Path,
    engine: Optional[str] = None,
    model: Optional[str] = None,
    thinking: Optional[str] = None,
) -> Dict[str, Any]:
    from scripts.herdr_coordinator import spawn_and_dispatch

    prompt = build_dispatch_prompt(item, include_context=True)
    project_name = (item.get("project") or "general").strip() or "general"
    canonical_title = (item.get("title") or "Backlog 任務").strip()
    criteria_text = (item.get("context") or "").strip() or None
    eff_kind = (engine or "").strip().lower() or "omp"
    eff_model = (model or "").strip() or None
    eff_thinking = (thinking or "").strip().lower() or None
    return spawn_and_dispatch(
        cwd=str(cwd),
        prompt=prompt,
        label=f"auto-{item['id'][:6]}",
        kind=eff_kind,
        model=eff_model,
        thinking=eff_thinking,
        name=f"自動派工 · {project_name} · {canonical_title[:28]}",
        task_title=canonical_title,
        criteria=criteria_text,
        use_worktree=True,
        worktree_slug=f"backlog-{item['id'][:6]}",
    )
def _format_nightly_draft_labels(track: str, item_title: str = "") -> tuple[str, str]:
    """Return (name, task_title) in plain Chinese for a nightly draft track."""
    if track == "track_a":
        clean_title = " ".join((item_title or "").split()).strip() or "未命名提案"
        return (
            f"夜間草擬 · 補齊提案：{clean_title[:18]}",
            f"夜間規格草擬 · 補齊提案：{clean_title[:28]}",
        )
    track_labels = {
        "track_b": ("夜間草擬 · 系統內省巡檢", "夜間規格草擬 · 系統內省巡檢"),
        "track_c": ("夜間草擬 · 外部標竿調研", "夜間規格草擬 · 外部標竿調研"),
    }
    return track_labels.get(track, ("夜間草擬 · 規格草擬", "夜間規格草擬 · 規格草擬"))


def _spawn_nightly_draft_agent(
    track: str,
    prompt: str,
    cwd: Path,
    item_id: str = "",
    item_title: str = "",
    engine: Optional[str] = None,
    model: Optional[str] = None,
    thinking: Optional[str] = None,
) -> Dict[str, Any]:
    from scripts.herdr_coordinator import spawn_and_dispatch

    tag_suffix = item_id[:6] if item_id else track.replace("_", "-")
    name, task_title = _format_nightly_draft_labels(track, item_title=item_title)
    eff_kind = (engine or "").strip().lower() or "omp"
    eff_model = (model or "").strip() or None
    eff_thinking = (thinking or "").strip().lower() or None
    return spawn_and_dispatch(
        cwd=str(cwd),
        prompt=prompt,
        label=f"draft-{tag_suffix}",
        kind=eff_kind,
        model=eff_model,
        thinking=eff_thinking,
        name=name,
        task_title=task_title,
        auto_review=False,
        max_retries=0,
    )

def _run_nightly_draft_cycle(
    cfg: Dict[str, Any],
    db_path: Optional[Path | str],
    now: Optional[datetime],
    quota_service: Optional[QuotaService],
    draft_dispatcher_fn: Optional[Any],
    reconciled: Dict[str, Any],
) -> Dict[str, Any]:
    if not cfg.get("nightly_draft_enabled", True):
        return {"triggered": False, "reason": "no_ready_items_and_nightly_draft_disabled", "reconciled": reconciled}

    qs = quota_service or QuotaService()
    eff_engine, eff_model, eff_thinking = resolve_target_role_profile(cfg, role="coding")
    rem_5h, rem_7d, quota_source = resolve_quota_for_target(qs, eff_engine, eff_model)
    min_5h = float(cfg.get("min_5h_pct", 50.0))
    min_7d = float(cfg.get("min_7d_pct", 50.0))
    if rem_5h <= min_5h or rem_7d <= min_7d:
        return {
            "triggered": False,
            "reason": f"nightly_quota_below_threshold:5h={rem_5h}%<={min_5h}%,7d={rem_7d}%<={min_7d}%",
            "quota": {"5h": rem_5h, "7d": rem_7d, "source": quota_source, "engine": eff_engine, "model": eff_model, "thinking": eff_thinking},
            "reconciled": reconciled,
        }
    draft_timing_cfg = dict(cfg)
    last_auto = (cfg.get("last_auto_finish_at") or "").strip()
    last_draft = (cfg.get("last_draft_finish_at") or "").strip()
    if last_draft and (not last_auto or last_draft > last_auto):
        draft_timing_cfg["last_auto_finish_at"] = last_draft
    timing = evaluate_auto_dispatch_timing(draft_timing_cfg, now=now)
    if not timing.get("ready"):
        return {
            "triggered": False,
            "reason": f"nightly_{timing.get('reason', 'timing_not_ready')}",
            "timing": timing,
            "quota": {"5h": rem_5h, "7d": rem_7d},
            "reconciled": reconciled,
        }

    pending_item = select_next_pending_draft_item(db_path=db_path)
    existing_titles = [str(it.get("title") or "").strip() for it in list_backlog_items(status="all", limit=300, db_path=db_path) if str(it.get("title") or "").strip()]
    workspace_projects = _list_workspace_project_names()
    cursor = int(cfg.get("nightly_track_cursor", 0))

    draft_dir = settings.DATA_DIR / "draft_outputs"
    draft_dir.mkdir(parents=True, exist_ok=True)
    stamp_slug = (now or datetime.now(timezone.utc).astimezone()).strftime("%Y%m%dT%H%M%S")

    if pending_item is not None:
        track = "track_a"
        cwd = resolve_project_cwd(pending_item.get("project", "general")) or settings.BASE_DIR.resolve()
        target_item_id = str(pending_item.get("id") or "")
        target_item_title = str(pending_item.get("title") or "").strip()
        output_file_path = (draft_dir / f"{target_item_id or f'track_a_{stamp_slug}'}.json").resolve()
        output_file_path.unlink(missing_ok=True)
        prompt = build_nightly_draft_prompt(
            track="track_a",
            item=pending_item,
            workspace_projects=workspace_projects,
            existing_titles=existing_titles,
            output_file=str(output_file_path),
        )
    else:
        remaining_quota, _ = get_nightly_new_quota_remaining(cfg, now=now)
        if remaining_quota <= 0:
            return {
                "triggered": False,
                "reason": "nightly_new_proposal_quota_exhausted",
                "quota": {"5h": rem_5h, "7d": rem_7d},
                "reconciled": reconciled,
            }
        track = "track_b" if (cursor % 2 == 0) else "track_c"
        cwd = settings.BASE_DIR.resolve()
        target_item_id = ""
        target_item_title = ""
        output_file_path = (draft_dir / f"{track}_{stamp_slug}.json").resolve()
        output_file_path.unlink(missing_ok=True)
        prompt = build_nightly_draft_prompt(
            track=track,
            workspace_projects=workspace_projects,
            existing_titles=existing_titles,
            max_new_items=min(2, remaining_quota),
            output_file=str(output_file_path),
        )

    try:
        if draft_dispatcher_fn is not None:
            disp_res = draft_dispatcher_fn(track, prompt, cwd, pending_item)
        else:
            disp_res = _spawn_nightly_draft_agent(
                track,
                prompt,
                cwd,
                item_id=target_item_id,
                item_title=target_item_title,
                engine=eff_engine,
                model=eff_model,
                thinking=eff_thinking,
            )
    except Exception as ex:
        disp_res = {"success": False, "error": str(ex)}

    if not isinstance(disp_res, dict) or not disp_res.get("success"):
        err_msg = str((disp_res or {}).get("error") or (disp_res or {}).get("message") or "nightly_draft_spawn_failed")
        return {
            "triggered": False,
            "reason": f"nightly_draft_failed:{err_msg}",
            "track": track,
            "reconciled": reconciled,
        }

    agent_name = str(disp_res.get("agent") or "").strip()
    patch_cfg: Dict[str, Any] = {
        "active_draft_mode": track,
        "active_draft_item_id": target_item_id,
        "active_draft_agent": agent_name,
        "active_draft_output_path": str(output_file_path),
    }
    if track in {"track_b", "track_c"}:
        patch_cfg["nightly_track_cursor"] = cursor + 1
    update_auto_dispatch_config(patch_cfg, db_path=db_path)
    return {
        "triggered": True,
        "mode": "nightly_draft",
        "track": track,
        "reason": f"nightly_draft:{track}:{timing.get('reason', 'ready')}",
        "item": pending_item,
        "agent": agent_name,
        "output_file": str(output_file_path),
        "cwd": str(cwd),
        "quota": {"5h": rem_5h, "7d": rem_7d},
        "reconciled": reconciled,
    }


def run_auto_dispatch_cycle(
    db_path: Optional[Path | str] = None,
    now: Optional[datetime] = None,
    quota_service: Optional[QuotaService] = None,
    dispatcher_fn: Optional[Any] = None,
    draft_dispatcher_fn: Optional[Any] = None,
    live_agents: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    agents = live_agents if live_agents is not None else _list_live_herdr_agents()
    reconciled = reconcile_active_auto_dispatch(db_path=db_path, live_agents=agents, now=now)
    if reconciled.get("state") in {"running", "draft_running"}:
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
        return _run_nightly_draft_cycle(
            cfg=cfg,
            db_path=db_path,
            now=now,
            quota_service=quota_service,
            draft_dispatcher_fn=draft_dispatcher_fn,
            reconciled=reconciled,
        )
    qs = quota_service or QuotaService()
    eff_engine, eff_model, eff_thinking = resolve_target_role_profile(cfg, role="coding")
    rem_5h, rem_7d, quota_source = resolve_quota_for_target(qs, eff_engine, eff_model)
    min_5h = float(cfg.get("min_5h_pct", 50.0))
    min_7d = float(cfg.get("min_7d_pct", 50.0))

    if rem_5h <= min_5h or rem_7d <= min_7d:
        return {
            "triggered": False,
            "reason": f"quota_below_threshold:5h={rem_5h}%<={min_5h}%,7d={rem_7d}%<={min_7d}%",
            "quota": {"5h": rem_5h, "7d": rem_7d, "source": quota_source, "engine": eff_engine, "model": eff_model, "thinking": eff_thinking},
            "reconciled": reconciled,
        }

    timing = evaluate_auto_dispatch_timing(cfg, now=now)
    if not timing.get("ready"):
        return {
            "triggered": False,
            "reason": timing.get("reason", "timing_not_ready"),
            "timing": timing,
            "quota": {"5h": rem_5h, "7d": rem_7d, "source": quota_source, "engine": eff_engine, "model": eff_model, "thinking": eff_thinking},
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

    try:
        if dispatcher_fn is not None:
            dispatch_res = dispatcher_fn(candidate, cwd)
        else:
            dispatch_res = _spawn_dispatch_for_item(candidate, cwd, engine=eff_engine, model=eff_model, thinking=eff_thinking)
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


from common.background_task import BaseBackgroundTask, TaskCategory


class AutoBacklogDispatcherTask(BaseBackgroundTask):
    category = TaskCategory.MONITOR

    def __init__(self, interval_sec: int = 300, db_path: Optional[str] = None):
        super().__init__(
            name="auto-backlog-dispatch",
            category=TaskCategory.MONITOR,
            interval_sec=max(15, int(interval_sec or 300)),
            mirror_stdout=True,
        )
        self.db_path = db_path

    def setup(self) -> None:
        self.log_info(f"啟動零 Token 自動派工背景巡檢（間隔 {int(self.interval_sec)}s）", stage="init")

    def run_cycle(self) -> Dict[str, Any]:
        res = run_auto_dispatch_cycle(db_path=self.db_path)
        if res.get("triggered"):
            item = res.get("item") or {}
            self.log_info(
                f"已自動派工 [{item.get('project')}] {item.get('title')} -> {res.get('agent')} (reason={res.get('reason')})",
                stage="dispatched",
            )
        else:
            self.log_info(f"略過 ({res.get('reason')})", stage=f"idle:{res.get('reason', 'skip')}")
        return res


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

    task = AutoBacklogDispatcherTask(interval_sec=args.interval, db_path=args.db)
    return task.run_forever()


if __name__ == "__main__":
    raise SystemExit(main())
