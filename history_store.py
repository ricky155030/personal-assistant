"""SQLite (WAL + FTS5) conversation history store with CJK search and legacy JSONL auto-migration."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence


_CJK_RE = re.compile(r"([\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff])")
_TOTAL_LAT_RE = re.compile(r"total:\s*([\d.]+)s")
_TTFT_LAT_RE = re.compile(r"ttft:\s*([\d.]+)s")

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    query TEXT NOT NULL DEFAULT '',
    reply TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    thinking_level TEXT NOT NULL DEFAULT '',
    ttft_sec REAL,
    total_sec REAL,
    task_status TEXT NOT NULL DEFAULT '',
    actions_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT,
    images_json TEXT NOT NULL DEFAULT '[]',
    quick_replies_json TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_turns_timestamp ON turns(timestamp);
CREATE INDEX IF NOT EXISTS idx_turns_source ON turns(source);
CREATE INDEX IF NOT EXISTS idx_turns_total_sec ON turns(total_sec);

CREATE TABLE IF NOT EXISTS app_read_state (
    key TEXT PRIMARY KEY,
    value INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS turns_fts USING fts5(
    query_idx,
    reply_idx,
    tokenize='unicode61 remove_diacritics 2'
);
"""


def segment_cjk(text: str) -> str:
    """Insert spaces around CJK characters so SQLite unicode61 indexes every CJK char while keeping ASCII words intact."""
    if not text:
        return ""
    return _CJK_RE.sub(r" \1 ", text)


def build_fts_query(raw_query: str, role: str = "all") -> str:
    """Build an FTS5 MATCH expression with exact-phrase matching for CJK terms and safe quoting for symbols."""
    terms = [t.strip() for t in (raw_query or "").split() if t.strip()]
    if not terms:
        return ""

    col_prefix = ""
    if role == "user":
        col_prefix = "query_idx:"
    elif role == "assistant":
        col_prefix = "reply_idx:"

    parts: List[str] = []
    for term in terms:
        seg = " ".join(segment_cjk(term).split())
        if not seg:
            continue
        escaped = seg.replace('"', '""')
        parts.append(f"{col_prefix}\"{escaped}\"")
    return " AND ".join(parts)


def infer_history_source(raw_query: str, actions: Optional[Sequence[str]] = None) -> str:
    """Infer normalized channel/source from raw query prefix or actions list."""
    q = raw_query or ""
    acts = actions or []
    if q.startswith("[系統排程] ") or any(str(a).startswith("memory_distill") for a in acts):
        return "memory_distill"
    if q.startswith("[背景任務 · ") or any(
        str(a).startswith(("task_report", "task_manager", "herdr_coordinator")) for a in acts
    ):
        return "background_report"
    if "[來源管道: iOS" in q:
        return "ios"
    if "[來源管道: Apple Watch" in q:
        return "watch"
    if "[來源管道: HomePod" in q:
        return "homepod"
    return "telegram"


def _extract_metrics(
    metadata: Optional[Dict[str, Any]],
    actions: Sequence[str],
) -> tuple[str, str, Optional[float], Optional[float], str]:
    meta = metadata if isinstance(metadata, dict) else {}
    model = str(meta.get("model") or "")
    thinking_level = str(meta.get("thinking_level") or "")
    task_status = str(meta.get("task_status") or "")

    ttft_sec: Optional[float] = None
    total_sec: Optional[float] = None
    if meta.get("ttft_sec") is not None:
        try:
            ttft_sec = float(meta["ttft_sec"])
        except (TypeError, ValueError):
            pass
    if meta.get("total_sec") is not None:
        try:
            total_sec = float(meta["total_sec"])
        except (TypeError, ValueError):
            pass

    if (ttft_sec is None or total_sec is None) and actions:
        actions_str = " ".join(str(a) for a in actions)
        if total_sec is None:
            m_total = _TOTAL_LAT_RE.search(actions_str)
            if m_total:
                try:
                    total_sec = float(m_total.group(1))
                except ValueError:
                    pass
        if ttft_sec is None:
            m_ttft = _TTFT_LAT_RE.search(actions_str)
            if m_ttft:
                try:
                    ttft_sec = float(m_ttft.group(1))
                except ValueError:
                    pass

    return model, thinking_level, ttft_sec, total_sec, task_status


def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    try:
        actions = json.loads(row["actions_json"] or "[]")
    except Exception:
        actions = []
    try:
        metadata = json.loads(row["metadata_json"]) if row["metadata_json"] else None
    except Exception:
        metadata = None
    try:
        images = json.loads(row["images_json"] or "[]")
    except Exception:
        images = []
    try:
        quick_replies = json.loads(row["quick_replies_json"] or "[]")
    except Exception:
        quick_replies = []

    return {
        "id": row["id"],
        "timestamp": row["timestamp"],
        "query": row["query"],
        "reply": row["reply"],
        "source": row["source"],
        "model": row["model"],
        "thinking_level": row["thinking_level"],
        "ttft_sec": row["ttft_sec"],
        "total_sec": row["total_sec"],
        "task_status": row["task_status"],
        "actions": actions,
        "metadata": metadata,
        "images": images,
        "quick_replies": quick_replies,
    }


class HistoryStore:
    """Thread-safe, multi-process-safe SQLite WAL + FTS5 store for conversation history."""

    def __init__(
        self,
        db_path: Path,
        legacy_jsonl_path: Optional[Path] = None,
        rename_legacy: bool = False,
    ) -> None:
        self.db_path = Path(db_path)
        self.legacy_jsonl_path = Path(legacy_jsonl_path) if legacy_jsonl_path else None
        self._rename_legacy = rename_legacy
        self._init_lock = threading.Lock()
        self._initialized = False

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def ensure_ready(self) -> None:
        if self._initialized and self.db_path.exists():
            return
        with self._init_lock:
            if self._initialized and self.db_path.exists():
                return
            db_existed = self.db_path.exists() and self.db_path.stat().st_size > 0
            with self._connect() as conn:
                conn.executescript(_SCHEMA_SQL)
            self._initialized = True
            if (
                self.legacy_jsonl_path is not None
                and self.legacy_jsonl_path.exists()
                and self.legacy_jsonl_path.stat().st_size > 0
            ):
                if not db_existed:
                    self.migrate_from_jsonl(self.legacy_jsonl_path, rename_legacy=self._rename_legacy)
                elif self._rename_legacy:
                    self.migrate_from_jsonl(self.legacy_jsonl_path, rename_legacy=True, incremental=True)
    def migrate_from_jsonl(
        self,
        jsonl_path: Path,
        rename_legacy: bool = False,
        incremental: bool = False,
    ) -> int:
        """Import legacy history.jsonl records into SQLite in a single transaction."""
        src = Path(jsonl_path)
        if not src.exists():
            return 0
        self.ensure_ready()
        rows_turns: List[tuple] = []
        rows_fts_raw: List[tuple[str, str]] = []
        with open(src, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if not isinstance(rec, dict):
                    continue
                ts = str(rec.get("timestamp") or datetime.now().isoformat())
                q = str(rec.get("query") or "")
                r = str(rec.get("reply") or "")
                actions = rec.get("actions") or []
                if not isinstance(actions, list):
                    actions = []
                metadata = rec.get("metadata") if isinstance(rec.get("metadata"), dict) else None
                images = rec.get("images") or []
                if not isinstance(images, list):
                    images = []
                qr = (metadata.get("quick_replies") if metadata else None) or rec.get("quick_replies") or []
                if not isinstance(qr, list):
                    qr = []
                source = str(rec.get("source") or infer_history_source(q, actions))
                model, thinking_level, ttft_sec, total_sec, task_status = _extract_metrics(metadata, actions)
                rows_turns.append((
                    ts,
                    q,
                    r,
                    source,
                    model,
                    thinking_level,
                    ttft_sec,
                    total_sec,
                    task_status,
                    json.dumps(actions, ensure_ascii=False),
                    json.dumps(metadata, ensure_ascii=False) if metadata is not None else None,
                    json.dumps(images, ensure_ascii=False),
                    json.dumps(qr, ensure_ascii=False),
                ))
                rows_fts_raw.append((segment_cjk(q), segment_cjk(r)))

        if not rows_turns:
            return 0

        inserted = 0
        with self._connect() as conn:
            cur = conn.cursor()
            existing = cur.execute("SELECT COUNT(*) FROM turns").fetchone()[0]
            if existing > 0 and not incremental:
                return 0
            for turn_tuple, (q_idx, r_idx) in zip(rows_turns, rows_fts_raw):
                if incremental:
                    dup = cur.execute(
                        "SELECT 1 FROM turns WHERE timestamp = ? AND query = ? LIMIT 1",
                        (turn_tuple[0], turn_tuple[1]),
                    ).fetchone()
                    if dup:
                        continue
                cur.execute(
                    """
                    INSERT INTO turns (
                        timestamp, query, reply, source, model, thinking_level,
                        ttft_sec, total_sec, task_status,
                        actions_json, metadata_json, images_json, quick_replies_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    turn_tuple,
                )
                rowid = cur.lastrowid
                cur.execute(
                    "INSERT INTO turns_fts (rowid, query_idx, reply_idx) VALUES (?, ?, ?)",
                    (rowid, q_idx, r_idx),
                )
                inserted += 1
            conn.commit()

        if rename_legacy:
            bak = src.with_name(src.name + ".migrated.bak")
            try:
                if not bak.exists():
                    src.rename(bak)
                else:
                    ts_bak = src.with_name(f"{src.name}.migrated.{int(datetime.now().timestamp())}.bak")
                    src.rename(ts_bak)
            except Exception:
                pass

        return inserted
    def append_turn(
        self,
        query: str,
        reply: str,
        actions: Optional[Sequence[str]] = None,
        metadata: Optional[Dict[str, Any]] = None,
        images: Optional[Sequence[str]] = None,
        source: Optional[str] = None,
        timestamp: Optional[str] = None,
        quick_replies: Optional[Sequence[Any]] = None,
    ) -> int:
        self.ensure_ready()
        ts = timestamp or datetime.now().isoformat()
        q = query or ""
        r = reply or ""
        acts = list(actions or [])
        meta = metadata if isinstance(metadata, dict) else None
        imgs = list(images or [])
        qr = list(quick_replies or (meta.get("quick_replies") if meta else None) or [])
        src = source or infer_history_source(q, acts)
        model, thinking_level, ttft_sec, total_sec, task_status = _extract_metrics(meta, acts)

        with self._connect() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                INSERT INTO turns (
                    timestamp, query, reply, source, model, thinking_level,
                    ttft_sec, total_sec, task_status,
                    actions_json, metadata_json, images_json, quick_replies_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts,
                    q,
                    r,
                    src,
                    model,
                    thinking_level,
                    ttft_sec,
                    total_sec,
                    task_status,
                    json.dumps(acts, ensure_ascii=False),
                    json.dumps(meta, ensure_ascii=False) if meta is not None else None,
                    json.dumps(imgs, ensure_ascii=False),
                    json.dumps(qr, ensure_ascii=False),
                ),
            )
            rowid = int(cur.lastrowid)
            cur.execute(
                "INSERT INTO turns_fts (rowid, query_idx, reply_idx) VALUES (?, ?, ?)",
                (rowid, segment_cjk(q), segment_cjk(r)),
            )
            conn.commit()
            return rowid

    def get_history(
        self,
        limit: int = 40,
        since: Optional[str] = None,
        before: Optional[str] = None,
        source: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Return up to `limit` turns in chronological order (oldest -> newest), matching /api/history semantics."""
        self.ensure_ready()
        limit = max(1, min(int(limit), 500))
        clauses: List[str] = []
        params: List[Any] = []
        if since:
            clauses.append("timestamp > ?")
            params.append(since)
        if before:
            clauses.append("timestamp < ?")
            params.append(before)
        if source:
            clauses.append("source = ?")
            params.append(source)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM turns {where_sql} ORDER BY id DESC LIMIT ?"
        params.append(limit)

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        rows.reverse()
        return [_row_to_dict(r) for r in rows]

    def get_recent_turns(
        self,
        limit: int = 6,
        exclude_sources: Optional[Iterable[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Return latest `limit` turns in chronological order, optionally excluding background/system sources."""
        self.ensure_ready()
        limit = max(1, int(limit))
        excludes = [s for s in (exclude_sources or []) if s]
        if excludes:
            placeholders = ",".join("?" for _ in excludes)
            sql = f"SELECT * FROM turns WHERE source NOT IN ({placeholders}) ORDER BY id DESC LIMIT ?"
            params: List[Any] = [*excludes, limit]
        else:
            sql = "SELECT * FROM turns ORDER BY id DESC LIMIT ?"
            params = [limit]

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        rows.reverse()
        return [_row_to_dict(r) for r in rows]

    def get_turns_since(
        self,
        since_iso: Optional[str] = None,
        date_prefix: Optional[str] = None,
        min_total_sec: Optional[float] = None,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Query turns by time window / date prefix / minimum latency in chronological order."""
        self.ensure_ready()
        clauses: List[str] = []
        params: List[Any] = []
        if date_prefix:
            clauses.append("timestamp LIKE ?")
            params.append(f"{date_prefix}%")
        elif since_iso:
            clauses.append("timestamp >= ?")
            params.append(since_iso)
        if min_total_sec is not None:
            clauses.append("total_sec >= ?")
            params.append(float(min_total_sec))

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        if limit is not None:
            sql = f"SELECT * FROM turns {where_sql} ORDER BY id DESC LIMIT ?"
            params.append(max(1, int(limit)))
            with self._connect() as conn:
                rows = conn.execute(sql, params).fetchall()
            rows.reverse()
        else:
            sql = f"SELECT * FROM turns {where_sql} ORDER BY id ASC"
            with self._connect() as conn:
                rows = conn.execute(sql, params).fetchall()
        return [_row_to_dict(r) for r in rows]

    def search(
        self,
        q: str,
        role: str = "all",
        limit: int = 50,
        since: Optional[str] = None,
        until: Optional[str] = None,
        source: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Full-text search via FTS5, newest first."""
        self.ensure_ready()
        role_norm = (role or "all").strip().lower()
        if role_norm not in ("all", "user", "assistant"):
            role_norm = "all"
        terms = [t.strip().lower() for t in (q or "").split() if t.strip()]
        if not terms:
            return []

        fts_expr = build_fts_query(q, role=role_norm)
        if not fts_expr:
            return []

        limit = max(1, min(int(limit), 200))
        clauses = ["turns_fts MATCH ?"]
        params: List[Any] = [fts_expr]
        if since:
            clauses.append("turns.timestamp >= ?")
            params.append(since)
        if until:
            clauses.append("turns.timestamp <= ?")
            params.append(until)
        if source:
            clauses.append("turns.source = ?")
            params.append(source)

        # Fetch slightly more candidates than limit so exact substring verification (e.g. punctuation) stays accurate
        sql = f"""
            SELECT turns.*
            FROM turns_fts
            JOIN turns ON turns.id = turns_fts.rowid
            WHERE {' AND '.join(clauses)}
            ORDER BY turns.id DESC
            LIMIT ?
        """
        params.append(limit * 3)

        with self._connect() as conn:
            try:
                rows = conn.execute(sql, params).fetchall()
            except sqlite3.OperationalError:
                return []

        results: List[Dict[str, Any]] = []
        for row in rows:
            item = _row_to_dict(row)
            q_lower = (item["query"] or "").lower()
            r_lower = (item["reply"] or "").lower()
            user_match = bool(q_lower) and all(t in q_lower for t in terms)
            ast_match = bool(r_lower) and all(t in r_lower for t in terms)
            if role_norm == "user" and not user_match:
                continue
            if role_norm == "assistant" and not ast_match:
                continue
            if role_norm == "all" and not (user_match or ast_match):
                # Cross-column match (e.g. term A in query, term B in reply)
                combined = f"{q_lower}\n{r_lower}"
                if not all(t in combined for t in terms):
                    continue
                matched_in = "both"
            else:
                matched_in = "both" if (user_match and ast_match) else ("user" if user_match else "assistant")
            item["matched_in"] = matched_in
            results.append(item)
            if len(results) >= limit:
                break
        return results

    def get_around(self, turn_id: int, context: int = 2) -> List[Dict[str, Any]]:
        """Return turns around `turn_id` ([turn_id - context, turn_id + context]) ordered by id ASC."""
        self.ensure_ready()
        ctx = max(0, min(int(context), 20))
        lo = max(1, int(turn_id) - ctx)
        hi = int(turn_id) + ctx
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM turns WHERE id BETWEEN ? AND ? ORDER BY id ASC",
                (lo, hi),
            ).fetchall()
        return [_row_to_dict(r) for r in rows]

    def count(self) -> int:
        self.ensure_ready()
        with self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0])

    @staticmethod
    def _read_state_key(channel: str = "ios") -> str:
        clean = (channel or "ios").strip().lower() or "ios"
        return f"{clean}_last_read_turn_id"

    def _ensure_read_cursor_initialized(self, conn: sqlite3.Connection, key: str) -> int:
        row = conn.execute("SELECT value FROM app_read_state WHERE key = ?", (key,)).fetchone()
        if row is not None:
            return int(row["value"])
        max_row = conn.execute("SELECT COALESCE(MAX(id), 0) AS max_id FROM turns").fetchone()
        initial_val = int(max_row["max_id"]) if max_row is not None else 0
        now_iso = datetime.now().isoformat()
        conn.execute(
            "INSERT OR IGNORE INTO app_read_state (key, value, updated_at) VALUES (?, ?, ?)",
            (key, initial_val, now_iso),
        )
        row2 = conn.execute("SELECT value FROM app_read_state WHERE key = ?", (key,)).fetchone()
        return int(row2["value"]) if row2 is not None else initial_val

    def get_last_read_turn_id(self, channel: str = "ios") -> int:
        """Return the persisted monotonic read cursor for `channel`, initializing to current MAX(id) if absent."""
        self.ensure_ready()
        key = self._read_state_key(channel)
        with self._connect() as conn:
            return self._ensure_read_cursor_initialized(conn, key)

    def set_last_read_turn_id(self, turn_id: Optional[int] = None, channel: str = "ios") -> int:
        """Advance the read cursor monotonically (never moves backwards). Defaults to current MAX(id) if `turn_id` is None."""
        self.ensure_ready()
        key = self._read_state_key(channel)
        with self._connect() as conn:
            current = self._ensure_read_cursor_initialized(conn, key)
            if turn_id is None:
                max_row = conn.execute("SELECT COALESCE(MAX(id), 0) AS max_id FROM turns").fetchone()
                target = int(max_row["max_id"]) if max_row is not None else 0
            else:
                target = max(0, int(turn_id))
            new_val = max(current, target)
            if new_val > current:
                conn.execute(
                    "UPDATE app_read_state SET value = ?, updated_at = ? WHERE key = ?",
                    (new_val, datetime.now().isoformat(), key),
                )
            return new_val

    def count_unread_turns(self, channel: str = "ios") -> int:
        """Count completed turns (non-empty reply) with id > last_read_turn_id."""
        self.ensure_ready()
        key = self._read_state_key(channel)
        with self._connect() as conn:
            last_read = self._ensure_read_cursor_initialized(conn, key)
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM turns WHERE id > ? AND TRIM(reply) != ''",
                (last_read,),
            ).fetchone()
            return int(row["cnt"]) if row is not None else 0


_STORE_CACHE: Dict[Path, HistoryStore] = {}
_CACHE_LOCK = threading.Lock()


def _resolve_default_paths() -> tuple[Path, Path, Path]:
    try:
        from config import settings
        base_dir = Path(settings.BASE_DIR)
        return (
            base_dir / "data" / "history.jsonl",
            Path(settings.HISTORY_LOG_PATH),
            Path(getattr(settings, "HISTORY_DB_PATH", settings.DATA_DIR / "history.db")),
        )
    except Exception:
        base_dir = Path(__file__).resolve().parent
        return (
            base_dir / "data" / "history.jsonl",
            base_dir / "data" / "history.jsonl",
            base_dir / "data" / "history.db",
        )


def get_history_store(
    history_path: Optional[Path] = None,
    db_path: Optional[Path] = None,
) -> HistoryStore:
    """Resolve a cached HistoryStore.

    If `history_path` (or monkeypatched `settings.HISTORY_LOG_PATH`) points to a custom .jsonl path,
    its sibling .db file is used automatically so existing tests stay isolated.
    """
    default_jsonl, active_default_jsonl, default_db = _resolve_default_paths()
    active_jsonl = Path(history_path) if history_path is not None else active_default_jsonl

    if db_path is not None:
        resolved_db = Path(db_path)
        rename_legacy = False
    elif active_jsonl.resolve() == default_jsonl.resolve():
        resolved_db = default_db
        rename_legacy = True
    else:
        resolved_db = active_jsonl.with_suffix(".db")
        rename_legacy = False
    key = resolved_db.resolve()
    with _CACHE_LOCK:
        store = _STORE_CACHE.get(key)
        if store is None or store.legacy_jsonl_path != active_jsonl:
            store = HistoryStore(
                db_path=resolved_db,
                legacy_jsonl_path=active_jsonl,
                rename_legacy=rename_legacy,
            )
            _STORE_CACHE[key] = store
        return store
