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


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")

def _normalize_newlines(text: Optional[str]) -> str:
    return (text or "").replace("\\r\\n", "\n").replace("\\n", "\n").strip()


def _resolve_db_path(db_path: Optional[Path | str] = None) -> Path:
    if db_path is None:
        return DEFAULT_BACKLOG_DB_PATH
    return Path(db_path)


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
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_backlog_status_updated ON backlog_items(status, updated_at DESC);")
    return conn


def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"],
        "project": row["project"],
        "context": row["context"],
        "source_query": row["source_query"],
        "status": row["status"],
        "dispatch_task_id": row["dispatch_task_id"],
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
                    f"SELECT * FROM backlog_items WHERE status IN ({placeholders}) ORDER BY updated_at DESC LIMIT ?",
                    (*ACTIVE_PENDING_STATUSES, safe_limit),
                ).fetchall()
            elif filter_status == "inbox":
                rows = conn.execute(
                    "SELECT * FROM backlog_items WHERE status = 'pending' ORDER BY updated_at DESC LIMIT ?",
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
                    "SELECT * FROM backlog_items WHERE status = ? ORDER BY updated_at DESC LIMIT ?",
                    (filter_status, safe_limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM backlog_items ORDER BY updated_at DESC LIMIT ?",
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
    db_path: Optional[Path | str] = None,
) -> Optional[Dict[str, Any]]:
    updates: List[str] = []
    params: List[Any] = []

    if title is not None:
        clean_title = _normalize_newlines(title)
        if not clean_title:
            raise ValueError("title cannot be empty")
        updates.append("title = ?")
        params.append(clean_title)
    if project is not None:
        updates.append("project = ?")
        params.append(project.strip() or "general")
    if context is not None:
        updates.append("context = ?")
        params.append(_normalize_newlines(context))
    if status is not None:
        clean_status = status.strip().lower()
        if clean_status not in VALID_STATUSES:
            raise ValueError(f"invalid status: {status}")
        updates.append("status = ?")
        params.append(clean_status)
    if dispatch_task_id is not None:
        updates.append("dispatch_task_id = ?")
        params.append(dispatch_task_id.strip())

    with _LOCK:
        conn = _connect(db_path)
        try:
            existing = conn.execute("SELECT * FROM backlog_items WHERE id = ?", (item_id,)).fetchone()
            if not existing:
                return None
            if updates:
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
