"""對話待辦提案池 (Backlog Store).

提供獨立 SQLite 儲存層，管理對話中衍生之架構優化、技術債與跨專案待辦提案。
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import threading
from typing import Any, Dict, List, Optional
import uuid

from config import settings

DEFAULT_BACKLOG_DB_PATH = settings.DATA_DIR / "backlog.db"
VALID_STATUSES = {"pending", "refining", "ready", "dispatched", "completed", "archived"}
ACTIVE_PENDING_STATUSES = ("pending", "refining", "ready")
CLOSED_STATUSES = ("dispatched", "completed", "archived")
_LOCK = threading.Lock()

DEFAULT_AUTO_DISPATCH_CONFIG: Dict[str, Any] = {
    "enabled": False,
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
        "context": row["context"],
        "source_query": row["source_query"],
        "status": row["status"],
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
) -> List[Dict[str, Any]]:
    safe_limit = max(1, min(int(limit or 100), 500))
    filter_status = (status or "").strip().lower()
    with _LOCK:
        conn = _connect(db_path)
        try:
            if filter_status == "pending":
                placeholders = ", ".join("?" for _ in ACTIVE_PENDING_STATUSES)
                rows = conn.execute(
                    f"SELECT * FROM backlog_items WHERE status IN ({placeholders}) ORDER BY pinned DESC, updated_at DESC LIMIT ?",
                    (*ACTIVE_PENDING_STATUSES, safe_limit),
                ).fetchall()
            elif filter_status == "inbox":
                rows = conn.execute(
                    "SELECT * FROM backlog_items WHERE status = 'pending' ORDER BY pinned DESC, updated_at DESC LIMIT ?",
                    (safe_limit,),
                ).fetchall()
            elif filter_status == "ready":
                rows = conn.execute(
                    "SELECT * FROM backlog_items WHERE status = 'ready' ORDER BY pinned DESC, updated_at ASC LIMIT ?",
                    (safe_limit,),
                ).fetchall()
            elif filter_status == "closed":
                placeholders = ", ".join("?" for _ in CLOSED_STATUSES)
                rows = conn.execute(
                    f"SELECT * FROM backlog_items WHERE status IN ({placeholders}) ORDER BY updated_at DESC LIMIT ?",
                    (*CLOSED_STATUSES, safe_limit),
                ).fetchall()
            elif filter_status and filter_status != "all":
                rows = conn.execute(
                    "SELECT * FROM backlog_items WHERE status = ? ORDER BY pinned DESC, updated_at DESC LIMIT ?",
                    (filter_status, safe_limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM backlog_items ORDER BY pinned DESC, updated_at DESC LIMIT ?",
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
    if status is not None:
        clean_status = status.strip().lower()
        if clean_status not in VALID_STATUSES:
            raise ValueError(f"invalid status: {status}")
        updates.append("status = ?")
        params.append(clean_status)
        touch_updated_at = True
        if clean_status == "ready" and auto_retry_count is None:
            updates.append("auto_retry_count = 0")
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
        status="dispatched",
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


def build_dispatch_prompt(item: Dict[str, Any]) -> str:
    project = (item.get("project") or "general").strip()
    title = (item.get("title") or "").strip()
    context = (item.get("context") or "").strip()
    source_query = (item.get("source_query") or "").strip()

    lines = [f"請執行 Backlog 提案任務（專案：`@{project}`）：**{title}**"]
    if context:
        lines.append(f"\n【背景脈絡與定案規格】\n{context}")
    if source_query:
        lines.append(f"\n【原始討論觸發】\n{source_query}")
    lines.append("\n請依據專案規範與上述規格直接規劃並完成實作與驗證。")
    return "".join(lines)


def _coerce_auto_dispatch_config(raw: Dict[str, Any]) -> Dict[str, Any]:
    cfg = dict(DEFAULT_AUTO_DISPATCH_CONFIG)
    if "enabled" in raw:
        val = raw["enabled"]
        if isinstance(val, str):
            cfg["enabled"] = val.strip().lower() in {"1", "true", "yes", "on"}
        else:
            cfg["enabled"] = bool(val)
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
    for str_key in ("last_auto_finish_at", "last_user_chat_at", "active_item_id", "active_agent", "last_dispatched_at"):
        if str_key in raw and raw[str_key] is not None:
            cfg[str_key] = str(raw[str_key]).strip()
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
            for k, v in (patch or {}).items():
                if k in DEFAULT_AUTO_DISPATCH_CONFIG and v is not None:
                    merged[k] = v
            coerced = _coerce_auto_dispatch_config(merged)
            for k, v in coerced.items():
                stored_val = "1" if (k == "enabled" and v) else ("0" if k == "enabled" else str(v))
                conn.execute(
                    "INSERT INTO backlog_meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (f"auto_dispatch.{k}", stored_val),
                )
            conn.commit()
            return coerced
        finally:
            conn.close()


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

    if last_finish_dt is None:
        if last_chat_dt is None:
            return {"ready": True, "reason": "never_dispatched_and_no_recent_chat"}
        chat_elapsed_min = (current - last_chat_dt).total_seconds() / 60.0
        if chat_elapsed_min >= idle_min:
            return {"ready": True, "reason": f"idle_elapsed:{chat_elapsed_min:.1f}m>={idle_min}m"}
        return {
            "ready": False,
            "reason": f"waiting_idle:{chat_elapsed_min:.1f}m<{idle_min}m",
            "remaining_minutes": round(idle_min - chat_elapsed_min, 1),
        }

    cooldown_elapsed_min = (current - last_finish_dt).total_seconds() / 60.0
    has_chat_after_finish = last_chat_dt is not None and last_chat_dt > last_finish_dt

    if not has_chat_after_finish:
        if cooldown_elapsed_min >= cooldown_min:
            return {"ready": True, "reason": f"cooldown_elapsed:{cooldown_elapsed_min:.1f}m>={cooldown_min}m"}
        return {
            "ready": False,
            "reason": f"waiting_cooldown:{cooldown_elapsed_min:.1f}m<{cooldown_min}m",
            "remaining_minutes": round(cooldown_min - cooldown_elapsed_min, 1),
        }

    chat_elapsed_min = (current - last_chat_dt).total_seconds() / 60.0
    if cooldown_elapsed_min >= cooldown_min:
        return {"ready": True, "reason": f"cooldown_first:{cooldown_elapsed_min:.1f}m>={cooldown_min}m"}
    if chat_elapsed_min >= idle_min:
        return {"ready": True, "reason": f"idle_first:{chat_elapsed_min:.1f}m>={idle_min}m"}

    rem_cooldown = cooldown_min - cooldown_elapsed_min
    rem_idle = idle_min - chat_elapsed_min
    return {
        "ready": False,
        "reason": f"waiting_first_of_cooldown_or_idle:cooldown={cooldown_elapsed_min:.1f}/{cooldown_min}m,idle={chat_elapsed_min:.1f}/{idle_min}m",
        "remaining_minutes": round(min(rem_cooldown, rem_idle), 1),
    }
