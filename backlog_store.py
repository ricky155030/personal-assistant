"""對話待辦提案池 (Backlog Store).

提供獨立 SQLite 儲存層，管理對話中衍生之架構優化、技術債與跨專案待辦提案。
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any, Dict, List, Optional
import uuid

from config import settings

DEFAULT_BACKLOG_DB_PATH = settings.DATA_DIR / "backlog.db"
VALID_STATUSES = {"pending", "refining", "ready", "completed", "archived"}
ACTIVE_PENDING_STATUSES = ("pending", "refining", "ready")
CLOSED_STATUSES = ("completed", "archived")
ROLE_PROFILE_KEYS = ("coding", "research", "general", "reviewer")
DEFAULT_ROLE_PROFILES: Dict[str, Dict[str, str]] = {
    "coding": {"engine": "omp", "model": "Gemini-GW-LB/gemini-4-hydrogen", "thinking": "med"},
    "research": {"engine": "omp", "model": "Gemini-GW-LB/gemini-4-neon", "thinking": "med"},
    "general": {"engine": "omp", "model": "Gemini-GW-LB/gemini-4-neon", "thinking": "low"},
    "reviewer": {"engine": "omp", "model": "Gemini-GW-LB/gemini-4-neon", "thinking": "low"},
}
_LOCK = threading.Lock()


def get_default_role_profiles() -> Dict[str, Dict[str, str]]:
    return {role: dict(spec) for role, spec in DEFAULT_ROLE_PROFILES.items()}


def normalize_role_profile_key(role: Optional[str]) -> str:
    norm = str(role or "").strip().lower()
    if norm == "backlog":
        return "coding"
    if norm in ROLE_PROFILE_KEYS:
        return norm
    return "general"


def _normalize_thinking_value(raw: Any, fallback: str = "med") -> str:
    val = str(raw or "").strip().lower()
    if val == "medium":
        return "med"
    if val in {"low", "med", "high"}:
        return val
    return fallback


def _coerce_role_profiles(raw: Any) -> Dict[str, Dict[str, str]]:
    profiles = get_default_role_profiles()
    parsed: Any = raw
    if isinstance(raw, str):
        text = raw.strip()
        if text:
            try:
                parsed = json.loads(text)
            except Exception:
                parsed = {}
        else:
            parsed = {}
    if not isinstance(parsed, dict):
        return profiles
    for role in ROLE_PROFILE_KEYS:
        entry = parsed.get(role)
        if not isinstance(entry, dict):
            continue
        if "engine" in entry and entry["engine"] is not None:
            eng = str(entry["engine"]).strip().lower()
            if eng in {"", "omp", "agy"}:
                profiles[role]["engine"] = eng
        if "model" in entry and entry["model"] is not None:
            profiles[role]["model"] = str(entry["model"]).strip()
        if "thinking" in entry and entry["thinking"] is not None:
            profiles[role]["thinking"] = _normalize_thinking_value(entry["thinking"], profiles[role]["thinking"])
    return profiles
DEFAULT_AUTO_DISPATCH_CONFIG: Dict[str, Any] = {
    "enabled": False,
    "engine": "",
    "model": "",
    "role_profiles": get_default_role_profiles(),
    "min_5h_pct": 50.0,
    "min_7d_pct": 50.0,
    "idle_minutes": 30,
    "cooldown_minutes": 60,
    "max_failures": 2,
    "last_auto_finish_at": "",
    "last_user_chat_at": "",
    "active_item_id": "",
    "active_agent": "",
    "last_dispatched_at": "",
    "nightly_draft_enabled": True,
    "nightly_start_hour": 0,
    "nightly_end_hour": 7,
    "nightly_max_new_per_night": 2,
    "nightly_date": "",
    "nightly_new_count": 0,
    "nightly_track_cursor": 0,
    "active_draft_mode": "",
    "active_draft_item_id": "",
    "active_draft_agent": "",
    "active_draft_output_path": "",
    "last_draft_finish_at": "",
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    raw = (ts or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.now().astimezone().tzinfo)
        return dt
    except Exception:
        return None


def _normalize_newlines(text: Optional[str]) -> str:
    return (text or "").replace("\\r\\n", "\n").replace("\\n", "\n").strip()

def _resolve_db_path(db_path: Optional[Path | str] = None) -> Path:
    if db_path is None:
        return DEFAULT_BACKLOG_DB_PATH
    return Path(db_path)


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, col_def: str) -> None:
    cols = {str(r["name"]).lower() for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column.lower() not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_def}")


def _connect(db_path: Optional[Path | str] = None) -> sqlite3.Connection:
    path = _resolve_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS backlog_items (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            project TEXT NOT NULL DEFAULT 'general',
            context TEXT NOT NULL DEFAULT '',
            source_query TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            dispatch_task_id TEXT NOT NULL DEFAULT '',
            pinned INTEGER NOT NULL DEFAULT 0,
            auto_retry_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
    """)
    _ensure_column(conn, "backlog_items", "pinned", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "backlog_items", "auto_retry_count", "INTEGER NOT NULL DEFAULT 0")
    conn.execute("UPDATE backlog_items SET status = 'ready' WHERE LOWER(TRIM(status)) = 'dispatched'")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_backlog_status_updated ON backlog_items(status, updated_at DESC);")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_backlog_ready_queue ON backlog_items(status, pinned DESC, updated_at ASC);")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS backlog_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
    """)
    return conn


def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    keys = set(row.keys())
    return {
        "id": row["id"],
        "title": row["title"],
        "project": row["project"],
        "source_query": row["source_query"] if "source_query" in keys else "",
        "context": row["context"],
        "status": "ready" if str(row["status"] or "").strip().lower() == "dispatched" else row["status"],
        "dispatch_task_id": row["dispatch_task_id"],
        "pinned": bool(row["pinned"]) if "pinned" in keys else False,
        "auto_retry_count": int(row["auto_retry_count"] or 0) if "auto_retry_count" in keys else 0,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }

def add_backlog_item(
    title: str,
    project: str = "general",
    context: str = "",
    source_query: str = "",
    db_path: Optional[Path | str] = None,
) -> Dict[str, Any]:
    clean_title = _normalize_newlines(title)
    if not clean_title:
        raise ValueError("title cannot be empty")
    clean_project = (project or "").strip() or "general"
    clean_context = _normalize_newlines(context)
    clean_source = _normalize_newlines(source_query)
    now = _now_iso()
    item_id = uuid.uuid4().hex[:12]

    with _LOCK:
        conn = _connect(db_path)
        try:
            conn.execute(
                """
                INSERT INTO backlog_items (
                    id, title, project, context, source_query,
                    status, dispatch_task_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'pending', '', ?, ?)
                """,
                (item_id, clean_title, clean_project, clean_context, clean_source, now, now),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM backlog_items WHERE id = ?", (item_id,)).fetchone()
            return _row_to_dict(row)
        finally:
            conn.close()


def list_backlog_items(
    status: Optional[str] = None,
    limit: int = 100,
    db_path: Optional[Path | str] = None,
    sort_by: Optional[str] = None,
) -> List[Dict[str, Any]]:
    safe_limit = max(1, min(int(limit or 100), 500))
    filter_status = (status or "").strip().lower()
    sort_col = "created_at" if (sort_by or "").strip().lower() == "created_at" else "updated_at"
    with _LOCK:
        conn = _connect(db_path)
        try:
            if filter_status == "pending":
                placeholders = ", ".join("?" for _ in ACTIVE_PENDING_STATUSES)
                rows = conn.execute(
                    f"SELECT * FROM backlog_items WHERE status IN ({placeholders}) ORDER BY pinned DESC, {sort_col} DESC LIMIT ?",
                    (*ACTIVE_PENDING_STATUSES, safe_limit),
                ).fetchall()
            elif filter_status == "inbox":
                rows = conn.execute(
                    f"SELECT * FROM backlog_items WHERE status = 'pending' ORDER BY pinned DESC, {sort_col} DESC LIMIT ?",
                    (safe_limit,),
                ).fetchall()
            elif filter_status == "ready":
                rows = conn.execute(
                    f"SELECT * FROM backlog_items WHERE status = 'ready' ORDER BY pinned DESC, {sort_col} DESC LIMIT ?",
                    (safe_limit,),
                ).fetchall()
            elif filter_status == "closed":
                placeholders = ", ".join("?" for _ in CLOSED_STATUSES)
                rows = conn.execute(
                    f"SELECT * FROM backlog_items WHERE status IN ({placeholders}) ORDER BY {sort_col} DESC LIMIT ?",
                    (*CLOSED_STATUSES, safe_limit),
                ).fetchall()
            elif filter_status and filter_status != "all":
                rows = conn.execute(
                    f"SELECT * FROM backlog_items WHERE status = ? ORDER BY pinned DESC, {sort_col} DESC LIMIT ?",
                    (filter_status, safe_limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    f"SELECT * FROM backlog_items ORDER BY pinned DESC, {sort_col} DESC LIMIT ?",
                    (safe_limit,),
                ).fetchall()
            return [_row_to_dict(r) for r in rows]
        finally:
            conn.close()


def get_backlog_item(
    item_id: str,
    db_path: Optional[Path | str] = None,
) -> Optional[Dict[str, Any]]:
    with _LOCK:
        conn = _connect(db_path)
        try:
            row = conn.execute("SELECT * FROM backlog_items WHERE id = ?", (item_id,)).fetchone()
            return _row_to_dict(row) if row else None
        finally:
            conn.close()


def update_backlog_item(
    item_id: str,
    *,
    title: Optional[str] = None,
    project: Optional[str] = None,
    context: Optional[str] = None,
    status: Optional[str] = None,
    dispatch_task_id: Optional[str] = None,
    pinned: Optional[bool] = None,
    auto_retry_count: Optional[int] = None,
    db_path: Optional[Path | str] = None,
) -> Optional[Dict[str, Any]]:
    updates: List[str] = []
    params: List[Any] = []
    touch_updated_at = False

    if title is not None:
        clean_title = _normalize_newlines(title)
        if not clean_title:
            raise ValueError("title cannot be empty")
        updates.append("title = ?")
        params.append(clean_title)
        touch_updated_at = True
    if project is not None:
        updates.append("project = ?")
        params.append(project.strip() or "general")
        touch_updated_at = True
    if context is not None:
        updates.append("context = ?")
        params.append(_normalize_newlines(context))
        touch_updated_at = True
    pending_status_reset = False
    if status is not None:
        clean_status = status.strip().lower()
        if clean_status == "dispatched":
            clean_status = "ready"
        if clean_status not in VALID_STATUSES:
            raise ValueError(f"invalid status: {status}")
        updates.append("status = ?")
        params.append(clean_status)
        touch_updated_at = True
        if clean_status == "ready" and auto_retry_count is None:
            pending_status_reset = True
    if dispatch_task_id is not None:
        updates.append("dispatch_task_id = ?")
        params.append(dispatch_task_id.strip())
        touch_updated_at = True
    if pinned is not None:
        updates.append("pinned = ?")
        params.append(1 if pinned else 0)
    if auto_retry_count is not None:
        updates.append("auto_retry_count = ?")
        params.append(max(0, int(auto_retry_count)))

    with _LOCK:
        conn = _connect(db_path)
        try:
            existing = conn.execute("SELECT * FROM backlog_items WHERE id = ?", (item_id,)).fetchone()
            if not existing:
                return None
            if pending_status_reset:
                prev_status = str(existing["status"] or "").strip().lower()
                if prev_status == "dispatched":
                    prev_status = "ready"
                if prev_status != "ready":
                    updates.append("auto_retry_count = 0")
            if updates:
                if touch_updated_at:
                    updates.append("updated_at = ?")
                    params.append(_now_iso())
                params.append(item_id)
                conn.execute(f"UPDATE backlog_items SET {', '.join(updates)} WHERE id = ?", params)
                conn.commit()
            row = conn.execute("SELECT * FROM backlog_items WHERE id = ?", (item_id,)).fetchone()
            return _row_to_dict(row)
        finally:
            conn.close()

def archive_backlog_item(
    item_id: str,
    db_path: Optional[Path | str] = None,
) -> Optional[Dict[str, Any]]:
    return update_backlog_item(item_id, status="archived", db_path=db_path)


def delete_backlog_item(
    item_id: str,
    db_path: Optional[Path | str] = None,
) -> bool:
    with _LOCK:
        conn = _connect(db_path)
        try:
            cur = conn.execute("DELETE FROM backlog_items WHERE id = ?", (item_id,))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def mark_backlog_dispatched(
    item_id: str,
    task_id: str = "",
    db_path: Optional[Path | str] = None,
) -> Optional[Dict[str, Any]]:
    return update_backlog_item(
        item_id,
        status="ready",
        dispatch_task_id=task_id,
        db_path=db_path,
    )


def count_pending_backlog(db_path: Optional[Path | str] = None) -> int:
    with _LOCK:
        conn = _connect(db_path)
        try:
            placeholders = ", ".join("?" for _ in ACTIVE_PENDING_STATUSES)
            row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM backlog_items WHERE status IN ({placeholders})",
                ACTIVE_PENDING_STATUSES,
            ).fetchone()
            return int(row["cnt"]) if row else 0
        finally:
            conn.close()


def count_backlog_by_stage(db_path: Optional[Path | str] = None) -> Dict[str, int]:
    with _LOCK:
        conn = _connect(db_path)
        try:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM backlog_items GROUP BY status"
            ).fetchall()
            raw = {str(r["status"]).lower(): int(r["cnt"]) for r in rows}
            inbox_cnt = raw.get("pending", 0)
            refining_cnt = raw.get("refining", 0)
            ready_cnt = raw.get("ready", 0)
            closed_cnt = sum(raw.get(s, 0) for s in CLOSED_STATUSES)
            return {
                "inbox": inbox_cnt,
                "pending": inbox_cnt,
                "refining": refining_cnt,
                "ready": ready_cnt,
                "closed": closed_cnt,
            }
        finally:
            conn.close()


def build_worker_prompt(item: Dict[str, Any]) -> str:
    """組裝包含完整背景脈絡與定案規格的執行 Prompt，供背景子代理或自動派工器使用。"""
    item_id = (item.get("id") or "").strip()
    project = (item.get("project") or "general").strip()
    title = (item.get("title") or "").strip()
    context = (item.get("context") or "").strip()
    source_query = (item.get("source_query") or "").strip()

    id_prefix = f"[{item_id}] " if item_id else ""
    lines = [f"請執行 Backlog 提案任務（專案：`@{project}`）：{id_prefix}**{title}**"]
    if context:
        lines.append(f"\n【背景脈絡與定案規格】\n{context}")
    if source_query:
        lines.append(f"\n【原始討論觸發】\n{source_query}")
    lines.append("\n請依據專案規範與上述規格直接規劃並完成實作與驗證。")
    return "".join(lines)


def build_dispatch_prompt(item: Dict[str, Any], include_context: bool = False) -> str:
    """組裝 Backlog 派工提示詞；預設僅傳遞提案 ID 與強制路由無頭 Worker (`scripts/worker_cli.py`) 派工指令。"""
    if include_context:
        return build_worker_prompt(item)

    item_id = (item.get("id") or "").strip()
    project = (item.get("project") or "general").strip()
    title = (item.get("title") or "").strip()

    id_prefix = f"[{item_id}] " if item_id else ""
    id_hint = f"（ID: `{item_id}`）" if item_id else ""
    backlog_id_flag = f" --backlog-id {item_id}" if item_id else ""
    lookup_cmd = f"python3 scripts/backlog_cli.py get {item_id}" if item_id else "python3 scripts/backlog_cli.py list --status ready"
    safe_title = title.replace('"', "'")
    return (
        f"請執行 Backlog 提案任務（專案：`@{project}`）：{id_prefix}**{title}**\n"
        f"- 提案 ID：`{item_id or '未指定'}`\n"
        f"- 嚴禁在主對話直接修改業務程式碼或自行實作，必須立即透過無頭長駐 Worker 機制"
        f"（先執行 `{lookup_cmd}` 讀取完整定案規格與目標專案路徑，再執行 `.venv/bin/python scripts/worker_cli.py spawn --role backlog --origin main_brain{backlog_id_flag} --worktree --name \"@{project} · {safe_title[:24]}\" --task-title \"{safe_title}\" --prompt ... --criteria ...` 啟動隔離工作樹背景 Worker 派工）{id_hint}。"
    )
def extract_verify_commands_from_spec(text: str) -> List[str]:
    """從定案規格（尤其是 ## 驗收標準 (DoD) 區塊）解析可執行驗證指令清單。"""
    import re

    raw = (text or "").strip()
    if not raw:
        return []

    # 優先鎖定 ## 驗收標準 (DoD) 區塊；若無則掃描全文
    dod_match = re.search(
        r"(?im)^##+\s*驗收標準(?:\s*\(DoD\))?\s*\n([\s\S]*?)(?=^##+\s|\Z)",
        raw,
    )
    target_section = dod_match.group(1) if dod_match else raw

    allowed_prefixes = (
        "pytest",
        "uv run pytest",
        "python3 -m pytest",
        "python -m pytest",
        "./package_ios.sh",
        "./package_release.sh",
        "npm test",
        "pnpm test",
        "cargo test",
        "go test",
        "swift test",
        "ruff check",
        "mypy",
    )
    blocked_tokens = (
        "rm -rf",
        "sudo ",
        "git push",
        "git reset --hard",
        "launchctl",
        "pkill",
        "kill -9",
    )

    commands: List[str] = []
    seen: set[str] = set()
    for match in re.finditer(r"`([^`\n]+)`", target_section):
        cmd = match.group(1).strip()
        if not cmd or cmd in seen:
            continue
        lower_cmd = cmd.lower()
        if any(bad in lower_cmd for bad in blocked_tokens):
            continue
        # 允許帶環境變數前綴（如 PYTHONPATH=. uv run pytest）
        stripped_env = re.sub(r"^(?:[A-Za-z_][A-Za-z0-9_]*=[^\s]+\s+)+", "", cmd).strip()
        if any(stripped_env.lower().startswith(p) for p in allowed_prefixes):
            seen.add(cmd)
            commands.append(cmd)
    return commands


def _coerce_auto_dispatch_config(raw: Dict[str, Any]) -> Dict[str, Any]:
    cfg = dict(DEFAULT_AUTO_DISPATCH_CONFIG)
    cfg["role_profiles"] = get_default_role_profiles()
    for bool_key in ("enabled", "nightly_draft_enabled"):
        if bool_key in raw:
            val = raw[bool_key]
            if isinstance(val, str):
                cfg[bool_key] = val.strip().lower() in {"1", "true", "yes", "on"}
            else:
                cfg[bool_key] = bool(val)
    for pct_key in ("min_5h_pct", "min_7d_pct"):
        if pct_key in raw and raw[pct_key] is not None:
            try:
                cfg[pct_key] = round(max(0.0, min(100.0, float(raw[pct_key]))), 1)
            except (TypeError, ValueError):
                pass
    if "idle_minutes" in raw and raw["idle_minutes"] is not None:
        try:
            cfg["idle_minutes"] = max(1, min(1440, int(raw["idle_minutes"])))
        except (TypeError, ValueError):
            pass
    if "cooldown_minutes" in raw and raw["cooldown_minutes"] is not None:
        try:
            cfg["cooldown_minutes"] = max(1, min(1440, int(raw["cooldown_minutes"])))
        except (TypeError, ValueError):
            pass
    if "max_failures" in raw and raw["max_failures"] is not None:
        try:
            cfg["max_failures"] = max(1, min(10, int(raw["max_failures"])))
        except (TypeError, ValueError):
            pass
    if "nightly_start_hour" in raw and raw["nightly_start_hour"] is not None:
        try:
            cfg["nightly_start_hour"] = max(0, min(23, int(raw["nightly_start_hour"])))
        except (TypeError, ValueError):
            pass
    if "nightly_end_hour" in raw and raw["nightly_end_hour"] is not None:
        try:
            cfg["nightly_end_hour"] = max(0, min(23, int(raw["nightly_end_hour"])))
        except (TypeError, ValueError):
            pass
    if "nightly_max_new_per_night" in raw and raw["nightly_max_new_per_night"] is not None:
        try:
            cfg["nightly_max_new_per_night"] = max(0, min(2, int(raw["nightly_max_new_per_night"])))
        except (TypeError, ValueError):
            pass
    if "nightly_new_count" in raw and raw["nightly_new_count"] is not None:
        try:
            cfg["nightly_new_count"] = max(0, int(raw["nightly_new_count"]))
        except (TypeError, ValueError):
            pass
    if "nightly_track_cursor" in raw and raw["nightly_track_cursor"] is not None:
        try:
            cfg["nightly_track_cursor"] = max(0, int(raw["nightly_track_cursor"]))
        except (TypeError, ValueError):
            pass
    for str_key in (
        "model",
        "last_auto_finish_at",
        "last_user_chat_at",
        "active_item_id",
        "active_agent",
        "last_dispatched_at",
        "nightly_date",
        "active_draft_mode",
        "active_draft_item_id",
        "active_draft_agent",
        "active_draft_output_path",
        "last_draft_finish_at",
    ):
        if str_key in raw and raw[str_key] is not None:
            cfg[str_key] = str(raw[str_key]).strip()
    if "engine" in raw and raw["engine"] is not None:
        eng = str(raw["engine"]).strip().lower()
        if eng in {"", "omp", "agy"}:
            cfg["engine"] = eng
    if "role_profiles" in raw and raw["role_profiles"] is not None:
        cfg["role_profiles"] = _coerce_role_profiles(raw["role_profiles"])
    else:
        # 向下相容：若尚未持久化 role_profiles，且舊版 top-level engine/model 有覆蓋值，同步映射至 coding
        if cfg["engine"]:
            cfg["role_profiles"]["coding"]["engine"] = cfg["engine"]
        if cfg["model"]:
            cfg["role_profiles"]["coding"]["model"] = cfg["model"]
    return cfg


def get_auto_dispatch_config(db_path: Optional[Path | str] = None) -> Dict[str, Any]:
    with _LOCK:
        conn = _connect(db_path)
        try:
            rows = conn.execute("SELECT key, value FROM backlog_meta WHERE key LIKE 'auto_dispatch.%'").fetchall()
            raw: Dict[str, Any] = {}
            for r in rows:
                k = str(r["key"]).removeprefix("auto_dispatch.")
                raw[k] = r["value"]
            return _coerce_auto_dispatch_config(raw)
        finally:
            conn.close()


def update_auto_dispatch_config(
    patch: Dict[str, Any],
    db_path: Optional[Path | str] = None,
) -> Dict[str, Any]:
    with _LOCK:
        conn = _connect(db_path)
        try:
            rows = conn.execute("SELECT key, value FROM backlog_meta WHERE key LIKE 'auto_dispatch.%'").fetchall()
            current_raw: Dict[str, Any] = {
                str(r["key"]).removeprefix("auto_dispatch."): r["value"] for r in rows
            }
            merged = dict(current_raw)
            base_profiles = _coerce_role_profiles(current_raw.get("role_profiles"))
            if not current_raw.get("role_profiles"):
                if current_raw.get("engine") is not None:
                    eng0 = str(current_raw["engine"]).strip().lower()
                    if eng0 in {"", "omp", "agy"}:
                        base_profiles["coding"]["engine"] = eng0
                if current_raw.get("model") is not None:
                    base_profiles["coding"]["model"] = str(current_raw["model"]).strip()
            for k, v in (patch or {}).items():
                if k == "role_profiles" and isinstance(v, dict):
                    for role_key, role_patch in v.items():
                        norm_r = normalize_role_profile_key(role_key) if str(role_key).strip().lower() in (*ROLE_PROFILE_KEYS, "backlog") else ""
                        if norm_r and isinstance(role_patch, dict):
                            updated_entry = dict(base_profiles[norm_r])
                            updated_entry.update({pk: pv for pk, pv in role_patch.items() if pv is not None})
                            base_profiles[norm_r] = updated_entry
                    merged["role_profiles"] = base_profiles
                elif k == "engine" and v is not None:
                    eng_in = str(v).strip().lower()
                    norm_eng = eng_in if eng_in in {"", "omp", "agy"} else ""
                    base_profiles["coding"]["engine"] = norm_eng
                    merged["role_profiles"] = base_profiles
                elif k == "model" and v is not None:
                    base_profiles["coding"]["model"] = str(v).strip()
                    merged["role_profiles"] = base_profiles
                elif k in DEFAULT_AUTO_DISPATCH_CONFIG and v is not None:
                    merged[k] = v
            if "role_profiles" not in merged:
                merged["role_profiles"] = base_profiles
            coerced = _coerce_auto_dispatch_config(merged)
            coding_prof = coerced["role_profiles"]["coding"]
            coerced["engine"] = coding_prof["engine"]
            coerced["model"] = coding_prof["model"]
            for k, v in coerced.items():
                if isinstance(v, bool):
                    stored_val = "1" if v else "0"
                elif isinstance(v, (dict, list)):
                    stored_val = json.dumps(v, ensure_ascii=False)
                else:
                    stored_val = str(v)
                conn.execute(
                    "INSERT INTO backlog_meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (f"auto_dispatch.{k}", stored_val),
                )
            conn.commit()
            return coerced
        finally:
            conn.close()


def get_role_profile(role: Optional[str], db_path: Optional[Path | str] = None) -> Dict[str, str]:
    """取得指定角色（coding / research / general / reviewer，backlog 自動對應 coding）的執行設定。"""
    norm_role = normalize_role_profile_key(role)
    cfg = get_auto_dispatch_config(db_path=db_path)
    profiles = _coerce_role_profiles(cfg.get("role_profiles"))
    return dict(profiles[norm_role])


def record_user_chat_activity(ts_iso: Optional[str] = None, db_path: Optional[Path | str] = None) -> str:
    stamp = (ts_iso or "").strip() or _now_iso()
    update_auto_dispatch_config({"last_user_chat_at": stamp}, db_path=db_path)
    return stamp


def select_next_auto_dispatch_item(db_path: Optional[Path | str] = None) -> Optional[Dict[str, Any]]:
    with _LOCK:
        conn = _connect(db_path)
        try:
            row = conn.execute(
                "SELECT * FROM backlog_items WHERE status = 'ready' ORDER BY pinned DESC, updated_at ASC LIMIT 1"
            ).fetchone()
            return _row_to_dict(row) if row else None
        finally:
            conn.close()


def record_auto_dispatch_failure(
    item_id: str,
    max_failures: Optional[int] = None,
    db_path: Optional[Path | str] = None,
) -> Optional[Dict[str, Any]]:
    cfg = get_auto_dispatch_config(db_path=db_path)
    limit = max(1, int(max_failures if max_failures is not None else cfg["max_failures"]))
    with _LOCK:
        conn = _connect(db_path)
        try:
            row = conn.execute("SELECT * FROM backlog_items WHERE id = ?", (item_id,)).fetchone()
            if not row:
                return None
            next_count = int(row["auto_retry_count"] or 0) + 1
            now = _now_iso()
            if next_count >= limit:
                conn.execute(
                    "UPDATE backlog_items SET auto_retry_count = ?, status = 'refining', updated_at = ? WHERE id = ?",
                    (next_count, now, item_id),
                )
            else:
                conn.execute(
                    "UPDATE backlog_items SET auto_retry_count = ?, status = 'ready', updated_at = ? WHERE id = ?",
                    (next_count, now, item_id),
                )
            conn.commit()
            updated = conn.execute("SELECT * FROM backlog_items WHERE id = ?", (item_id,)).fetchone()
            result = _row_to_dict(updated)
            result["circuit_broken"] = next_count >= limit
            return result
        finally:
            conn.close()


def record_auto_dispatch_success(
    item_id: str,
    finished_at: Optional[str] = None,
    db_path: Optional[Path | str] = None,
) -> Optional[Dict[str, Any]]:
    stamp = (finished_at or "").strip() or _now_iso()
    updated = update_backlog_item(
        item_id,
        status="completed",
        dispatch_task_id="",
        auto_retry_count=0,
        db_path=db_path,
    )
    update_auto_dispatch_config(
        {
            "last_auto_finish_at": stamp,
            "active_item_id": "",
            "active_agent": "",
        },
        db_path=db_path,
    )
    return updated


def evaluate_auto_dispatch_timing(
    cfg: Dict[str, Any],
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    current = now or datetime.now(timezone.utc).astimezone()
    if current.tzinfo is None:
        current = current.replace(tzinfo=datetime.now().astimezone().tzinfo)

    cooldown_min = max(1, int(cfg.get("cooldown_minutes", 60)))
    idle_min = max(1, int(cfg.get("idle_minutes", 30)))
    last_finish_dt = _parse_iso(cfg.get("last_auto_finish_at"))
    last_chat_dt = _parse_iso(cfg.get("last_user_chat_at"))

    chat_elapsed_min = ((current - last_chat_dt).total_seconds() / 60.0) if last_chat_dt is not None else None
    cooldown_elapsed_min = ((current - last_finish_dt).total_seconds() / 60.0) if last_finish_dt is not None else None

    idle_ok = chat_elapsed_min is None or chat_elapsed_min >= idle_min
    cooldown_ok = cooldown_elapsed_min is None or cooldown_elapsed_min >= cooldown_min

    if idle_ok and cooldown_ok:
        if last_finish_dt is None and last_chat_dt is None:
            return {"ready": True, "reason": "never_dispatched_and_no_recent_chat"}
        if last_finish_dt is None:
            return {"ready": True, "reason": f"idle_elapsed:{chat_elapsed_min:.1f}m>={idle_min}m"}
        if last_chat_dt is None:
            return {"ready": True, "reason": f"cooldown_elapsed:{cooldown_elapsed_min:.1f}m>={cooldown_min}m"}
        return {
            "ready": True,
            "reason": f"idle_and_cooldown_ready:idle={chat_elapsed_min:.1f}m>={idle_min}m,cooldown={cooldown_elapsed_min:.1f}m>={cooldown_min}m",
        }

    rem_idle = (idle_min - chat_elapsed_min) if (chat_elapsed_min is not None and chat_elapsed_min < idle_min) else 0.0
    rem_cooldown = (cooldown_min - cooldown_elapsed_min) if (cooldown_elapsed_min is not None and cooldown_elapsed_min < cooldown_min) else 0.0
    if not idle_ok and not cooldown_ok:
        return {
            "ready": False,
            "reason": f"waiting_idle_and_cooldown:idle={chat_elapsed_min:.1f}/{idle_min}m,cooldown={cooldown_elapsed_min:.1f}/{cooldown_min}m",
            "remaining_minutes": round(max(rem_idle, rem_cooldown), 1),
        }
    if not idle_ok:
        return {
            "ready": False,
            "reason": f"waiting_idle:{chat_elapsed_min:.1f}m<{idle_min}m",
            "remaining_minutes": round(rem_idle, 1),
        }
    return {
        "ready": False,
        "reason": f"waiting_cooldown:{cooldown_elapsed_min:.1f}m<{cooldown_min}m",
        "remaining_minutes": round(rem_cooldown, 1),
    }


def _normalize_dedup_tokens(text: str) -> set[str]:
    import re
    cleaned = re.sub(r"[^\w\u4e00-\u9fff]+", " ", (text or "").lower()).strip()
    tokens: set[str] = set()
    for part in cleaned.split():
        if any("\u4e00" <= ch <= "\u9fff" for ch in part):
            if len(part) <= 2:
                tokens.add(part)
            else:
                for i in range(len(part) - 1):
                    tokens.add(part[i : i + 2])
        elif len(part) >= 2:
            tokens.add(part)
    return tokens


def is_duplicate_backlog_proposal(
    title: str,
    project: str = "",
    db_path: Optional[Path | str] = None,
    threshold: float = 0.62,
) -> Optional[Dict[str, Any]]:
    """比對既有全狀態 Backlog（pending/refining/ready/completed/archived），避免重複提案。"""
    clean_title = _normalize_newlines(title)
    if not clean_title:
        return None
    norm_target = "".join(clean_title.lower().split())
    target_tokens = _normalize_dedup_tokens(clean_title)
    clean_proj = (project or "").strip().lstrip("@").lower()

    existing = list_backlog_items(status="all", limit=500, db_path=db_path)
    for it in existing:
        ex_title = _normalize_newlines(it.get("title") or "")
        norm_ex = "".join(ex_title.lower().split())
        if not norm_ex:
            continue
        if norm_target == norm_ex:
            return it
        if len(norm_target) >= 6 and (norm_target in norm_ex or norm_ex in norm_target):
            return it
        ex_tokens = _normalize_dedup_tokens(ex_title)
        if target_tokens and ex_tokens:
            union = target_tokens | ex_tokens
            jaccard = len(target_tokens & ex_tokens) / len(union)
            ex_proj = (it.get("project") or "").strip().lstrip("@").lower()
            eff_threshold = threshold if (clean_proj and ex_proj and clean_proj == ex_proj) else min(0.85, threshold + 0.13)
            if jaccard >= eff_threshold:
                return it
    return None


def add_refining_proposal(
    title: str,
    project: str = "general",
    context: str = "",
    source_query: str = "",
    db_path: Optional[Path | str] = None,
) -> Optional[Dict[str, Any]]:
    """新增夜間草擬提案並直接鎖定狀態為 refining，寫入前強制去重。"""
    if is_duplicate_backlog_proposal(title=title, project=project, db_path=db_path) is not None:
        return None
    created = add_backlog_item(
        title=title,
        project=project,
        context=context,
        source_query=source_query,
        db_path=db_path,
    )
    return update_backlog_item(created["id"], status="refining", db_path=db_path)


def select_next_pending_draft_item(db_path: Optional[Path | str] = None) -> Optional[Dict[str, Any]]:
    """挑選最優先待補齊規格的 pending 提案（pinned DESC, created_at ASC）。"""
    with _LOCK:
        conn = _connect(db_path)
        try:
            row = conn.execute(
                "SELECT * FROM backlog_items WHERE status = 'pending' ORDER BY pinned DESC, created_at ASC LIMIT 1"
            ).fetchone()
            return _row_to_dict(row) if row else None
        finally:
            conn.close()


def is_nightly_window(cfg: Dict[str, Any], now: Optional[datetime] = None) -> bool:
    """判斷當前本地時間是否落在夜間草擬時段（預設 00:00 ~ 07:00，支援跨午夜區間）。"""
    current = now or datetime.now(timezone.utc).astimezone()
    if current.tzinfo is None:
        current = current.replace(tzinfo=datetime.now().astimezone().tzinfo)
    start_h = int(cfg.get("nightly_start_hour", 0)) % 24
    end_h = int(cfg.get("nightly_end_hour", 7)) % 24
    hour = current.hour
    if start_h == end_h:
        return True
    if start_h < end_h:
        return start_h <= hour < end_h
    return hour >= start_h or hour < end_h


def get_nightly_new_quota_remaining(cfg: Dict[str, Any], now: Optional[datetime] = None) -> tuple[int, str]:
    """計算當晚（以夜間視窗起始日為 key）剩餘可新增提案上限（硬上限 2 筆）。"""
    current = now or datetime.now(timezone.utc).astimezone()
    if current.tzinfo is None:
        current = current.replace(tzinfo=datetime.now().astimezone().tzinfo)
    night_key = current.strftime("%Y-%m-%d")
    max_per_night = max(0, min(2, int(cfg.get("nightly_max_new_per_night", 2))))
    used = int(cfg.get("nightly_new_count", 0)) if (cfg.get("nightly_date") or "") == night_key else 0
    return max(0, max_per_night - used), night_key


def validate_draft_proposal_context(context: str) -> tuple[bool, str]:
    """校驗夜間草擬規格是否完整包含四要素 Markdown 標題與非空段落內容。"""
    import re

    text = _normalize_newlines(context)
    if not text:
        return False, "empty_context"

    required_sections = (
        ("目標", r"(?im)^##\s*目標(?:\s*[:：].*)?$"),
        ("已定案決策", r"(?im)^##\s*已定案決策(?:（草擬建議）|\s*\(草擬建議\))?(?:\s*[:：].*)?$"),
        ("排除範圍", r"(?im)^##\s*排除範圍(?:\s*\(Out of Scope\)|（Out of Scope）)?(?:\s*[:：].*)?$"),
        ("驗收標準", r"(?im)^##\s*驗收標準(?:\s*\(DoD\)|（DoD）)?(?:\s*[:：].*)?$"),
    )

    matches: List[tuple[str, re.Match[str]]] = []
    for label, pattern in required_sections:
        m = re.search(pattern, text)
        if not m:
            return False, f"missing_section:{label}"
        matches.append((label, m))

    ordered = sorted(matches, key=lambda pair: pair[1].start())
    for idx, (label, m) in enumerate(ordered):
        body_start = m.end()
        body_end = ordered[idx + 1][1].start() if idx + 1 < len(ordered) else len(text)
        body = text[body_start:body_end].strip()
        if not body:
            return False, f"empty_section:{label}"

    return True, "ok"


def build_nightly_draft_prompt(
    track: str,
    *,  # keyword-only
    item: Optional[Dict[str, Any]] = None,
    workspace_projects: Optional[List[str]] = None,
    existing_titles: Optional[List[str]] = None,
    max_new_items: int = 1,
    output_file: Optional[str] = None,
) -> str:
    """組裝唯讀調研與規格草擬 Prompt，強制要求寫入指定 JSON 產物檔並嚴禁修改專案程式碼或升為 ready。"""
    artifact_target = (output_file or "").strip()
    artifact_clause = (
        f"（唯一允許寫入的檔案為最終 JSON 產物檔：`{artifact_target}`）"
        if artifact_target
        else ""
    )
    read_only_guard = (
        "【最高唯讀安全邊界（嚴格遵守）】\n"
        f"1. 本任務為『夜間唯讀調研與規格草擬』，**絕對禁止**修改、建立或刪除任何專案程式碼、設定檔或執行 git commit/push{artifact_clause}。\n"
        "2. 僅允許使用唯讀檢索工具（read/grep/glob/只讀指令/網路搜尋）進行程式碼 Grounding 與外部標竿分析。\n"
        "3. 嚴禁自行將任何 Backlog 提案狀態設為 ready 或派工實作；所有產出必須駐留在 refining 等待主人審閱。\n"
    )
    dedup_block = ""
    if existing_titles:
        sample = "\n".join(f"- {t}" for t in existing_titles[:60])
        dedup_block = f"\n【既有 Backlog 清單（嚴禁提出重複或高度重疊提案）】\n{sample}\n"

    spec_template = (
        "規格內容（context）必須嚴格包含以下四要素 Markdown 結構（缺一不可，且每段皆須有實質內容）：\n"
        "## 目標\n說明要解決的問題、目標專案與相關模組路徑（附實際檔案與函式 Grounding 依據）。\n\n"
        "## 已定案決策（草擬建議）\n1. 列出建議的設計方案與 1～2 個關鍵取捨點供主人審閱拍板。\n\n"
        "## 排除範圍 (Out of Scope)\n- 明確列出不更動的檔案、模組與延後功能。\n\n"
        "## 驗收標準 (DoD)\n1. **程式與靜態驗證**：指定必跑的測試指令與編譯檢查。\n"
        "2. **實機／端點驗證**：指定真實 API 實測或驗證步驟。\n"
        "3. **乾淨交付與資安**：通過零機敏掃描，僅原子提交相關檔案。"
    )

    if artifact_target:
        output_instruction = (
            f"【強制實體 JSON 產物輸出規範（主通道）】\n"
            f"1. 完成調研後，**必須使用 `write` 工具將合法純 JSON 寫入實體檔案 `{artifact_target}`**（若父目錄不存在請先建立），"
            f"作為結案解析器唯一主資料源。\n"
            f"2. 同時在最終回覆末尾輸出相同 JSON 區塊（包裹於 ```json ... ```）作為雙重備援。\n"
            f"3. 嚴禁在最終結案時僅輸出純文字確認語而未寫入 `{artifact_target}`。\n"
        )
    else:
        output_instruction = "請於回覆末尾輸出嚴格 JSON 區塊（包裹於 ```json ... ```）：\n"

    if track == "track_a" and item is not None:
        proj = (item.get("project") or "general").strip()
        title = (item.get("title") or "").strip()
        raw_ctx = (item.get("context") or "").strip()
        src_q = (item.get("source_query") or "").strip()
        return (
            f"請執行夜間 Backlog 規格草擬任務（軌道 A：消化既有 pending 提案）：\n"
            f"- 提案 ID：`{item.get('id')}`\n"
            f"- 目前標記專案：`@{proj}`\n"
            f"- 提案標題：**{title}**\n"
            + (f"- 既有脈絡：{raw_ctx}\n" if raw_ctx else "")
            + (f"- 原始觸發：{src_q}\n" if src_q else "")
            + f"\n{read_only_guard}\n"
            + "請先唯讀檢視工作區各專案（如 `personal-assistant-prod`、`gemini-ai-gateway` 等）相關檔案與架構（Grounding），"
            + "同時判斷此提案實際歸屬的目標專案（若目前為 `general` 或歸屬不精準，請依實際程式碼路徑修正為對應專案目錄名，如 `personal-assistant` 或 `gemini-ai-gateway`），將此提案補齊為完整結構化規格。\n\n"
            + f"{output_instruction}\n"
            + f"{spec_template}\n\n"
            + 'JSON 格式（proposals 陣列每筆必含 item_id、project、title、context 四個鍵值）：\n'
            + '{"proposals": [{"item_id": "' + str(item.get("id", "")) + '", "project": "實際歸屬專案目錄名（如 personal-assistant 或 gemini-ai-gateway）", "title": "精煉後標題", "context": "完整四要素 Markdown 規格"}]}'
        )

    projects_str = ", ".join(workspace_projects or ["personal-assistant-prod"])
    cap = max(1, min(2, int(max_new_items)))
    if track == "track_b":
        return (
            f"請執行夜間 Backlog 自主巡檢草擬任務（軌道 B：全專案內省掃描）：\n"
            f"- 掃描範圍專案：{projects_str}\n"
            f"- 本次新增提案上限：最多 {cap} 筆（寧缺勿濫，若無實質工程價值可寫入空陣列 []）\n\n"
            f"{read_only_guard}{dedup_block}\n"
            "請唯讀盤點上述工作區專案的慢問答紀錄（如 data/history.db）、錯誤日誌、測試覆蓋缺口與重複樣板債，"
            "篩選出最具工程投資報酬率（ROI）的系統瓶頸或防呆重構點（嚴禁空泛建議）。\n\n"
            + f"{output_instruction}\n"
            + f"{spec_template}\n\n"
            + 'JSON 格式：\n{"proposals": [{"item_id": "", "project": "專案目錄名", "title": "具體提案標題", "source_query": "軌道 B 內省掃描依據", "context": "完整四要素 Markdown 規格"}]}'
        )

    return (
        f"請執行夜間 Backlog 外部標竿調研任務（軌道 C：開源專案截長補短）：\n"
        f"- 既有工作區專案：{projects_str}\n"
        f"- 本次新增提案上限：最多 {cap} 筆（寧缺勿濫，若無高價值差異點可寫入空陣列 []）\n\n"
        f"{read_only_guard}{dedup_block}\n"
        "請分析現有各專案核心定位與功能邊界，透過網路搜尋對標同類熱門開源專案的成熟架構、可靠性護欄或開發體驗亮點，"
        "萃取能直接補強現有專案短板的『截長補短』改進提案（須具體對應到目標專案模組）。\n\n"
        + f"{output_instruction}\n"
        + f"{spec_template}\n\n"
        + 'JSON 格式：\n{"proposals": [{"item_id": "", "project": "專案目錄名", "title": "具體提案標題", "source_query": "軌道 C 標竿對標來源", "context": "完整四要素 Markdown 規格"}]}'
    )
