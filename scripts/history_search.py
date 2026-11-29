#!/usr/bin/env python3
"""CLI for two-stage conversation transcript retrieval against SQLite history.db (FTS5).

Stage 1 (Summary search):
    python3 scripts/history_search.py --q "models.yml sync-omp" --days 14 --limit 8

Stage 2 (Context window expansion):
    python3 scripts/history_search.py --around 2220 --context 2
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from history_store import get_history_store  # noqa: E402


def _truncate(text: str, max_chars: int) -> str:
    s = (text or "").strip().replace("\r\n", "\n")
    if max_chars <= 0 or len(s) <= max_chars:
        return s
    return s[:max_chars].rstrip() + "…"


def _format_summary_hit(item: Dict[str, Any], max_chars: int = 280) -> str:
    tid = item.get("id")
    ts = str(item.get("timestamp") or "")[:16].replace("T", " ")
    src = item.get("source") or "-"
    matched = item.get("matched_in") or ""
    q = _truncate(str(item.get("query") or ""), max_chars)
    r = _truncate(str(item.get("reply") or ""), max_chars)
    header = f"[#{tid} | {ts} | {src}" + (f" | match:{matched}" if matched else "") + "]"
    lines = [header]
    if q:
        lines.append(f"  Q: {q}")
    if r:
        lines.append(f"  A: {r}")
    return "\n".join(lines)


def _format_full_turn(item: Dict[str, Any], focus_id: Optional[int] = None) -> str:
    tid = item.get("id")
    ts = str(item.get("timestamp") or "")[:19].replace("T", " ")
    src = item.get("source") or "-"
    model = item.get("model") or ""
    total_sec = item.get("total_sec")
    meta_parts = [f"#{tid}", ts, src]
    if model:
        meta_parts.append(model)
    if total_sec is not None:
        meta_parts.append(f"{total_sec:.1f}s")
    marker = " >>>" if (focus_id is not None and tid == focus_id) else ""
    header = f"=== [{ ' | '.join(meta_parts) }]{marker} ==="
    parts = [header]
    q = (item.get("query") or "").strip()
    r = (item.get("reply") or "").strip()
    if q:
        parts.append(f"[主人]\n{q}")
    if r:
        parts.append(f"[助理]\n{r}")
    return "\n".join(parts)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Two-stage SQLite FTS5 conversation history search (--q summary, --around context)."
    )
    p.add_argument("--q", "-q", dest="query", default="", help="Space-separated keywords (AND match, supports CJK + ASCII)")
    p.add_argument("--around", type=int, default=None, help="Expand full turns around a specific turn ID")
    p.add_argument("--context", "-C", type=int, default=2, help="Turns before/after --around ID (default: 2)")
    p.add_argument("--recent", type=int, default=None, help="Show the latest N turns")
    p.add_argument("--role", choices=["all", "user", "assistant"], default="all", help="Filter search field")
    p.add_argument("--days", type=int, default=None, help="Limit search to the past N days")
    p.add_argument("--since", default=None, help="Start ISO date/timestamp (e.g. 2026-11-01)")
    p.add_argument("--until", default=None, help="End ISO date/timestamp (e.g. 2026-11-29T23:59:59)")
    p.add_argument("--source", default=None, help="Filter by source (ios/telegram/watch/homepod/background_report/memory_distill)")
    p.add_argument("--limit", "-n", type=int, default=10, help="Max search results (default: 10)")
    p.add_argument("--max-chars", type=int, default=280, help="Max preview chars per field in summary mode (0 = unlimited)")
    p.add_argument("--stats", action="store_true", help="Print database statistics")
    p.add_argument("--json", dest="as_json", action="store_true", help="Output raw JSON")
    p.add_argument("--db", default=None, help="Override SQLite database path")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    store = get_history_store(db_path=Path(args.db)) if args.db else get_history_store()

    if args.stats:
        total = store.count()
        payload = {"db_path": str(store.db_path), "total_turns": total}
        if args.as_json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"DB: {store.db_path} ({total} turns)")
        return 0

    if args.around is not None:
        turns = store.get_around(turn_id=args.around, context=args.context)
        if args.as_json:
            print(json.dumps({"focus_id": args.around, "turns": turns}, ensure_ascii=False, indent=2))
            return 0
        if not turns:
            print(f"No turns found around #{args.around}.")
            return 0
        print("\n\n".join(_format_full_turn(t, focus_id=args.around) for t in turns))
        return 0

    if args.recent is not None:
        turns = store.get_recent_turns(limit=args.recent)
        if args.as_json:
            print(json.dumps({"turns": turns}, ensure_ascii=False, indent=2))
            return 0
        if not turns:
            print("No turns in history.")
            return 0
        print("\n\n".join(_format_summary_hit(t, max_chars=args.max_chars) for t in turns))
        return 0

    if not args.query.strip():
        print("Provide --q <keywords>, --around <id>, --recent <N>, or --stats.", file=sys.stderr)
        return 2

    since = args.since
    if args.days is not None and not since:
        since = (datetime.now() - timedelta(days=max(0, args.days))).isoformat()
    until = args.until
    if until and len(until) == 10:
        until = f"{until}T23:59:59.999999"

    hits = store.search(
        q=args.query,
        role=args.role,
        limit=args.limit,
        since=since,
        until=until,
        source=args.source,
    )
    if args.as_json:
        print(json.dumps({"query": args.query, "total": len(hits), "results": hits}, ensure_ascii=False, indent=2))
        return 0
    if not hits:
        print(f"No matches for: {args.query}")
        return 0

    print(f"Found {len(hits)} match(es) for '{args.query}' (use --around <id> --context 2 to inspect full turns):\n")
    print("\n\n".join(_format_summary_hit(h, max_chars=args.max_chars) for h in hits))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
