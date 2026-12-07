"""Zero-dependency helper for building X-Gateway-Tag PI_CODING_AGENT_DIR overlays."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import List, Optional

from config import settings


def resolve_gateway_tag_for_brain() -> str:
    raw = os.getenv("OMP_GATEWAY_TAG", "brain").replace("\r", " ").replace("\n", " ").strip()
    return (raw or "brain")[:64]


def ensure_omp_gateway_tag_agent_dir(
    tag: str,
    overlay_root: Optional[Path] = None,
    source_agent_dir: Optional[Path] = None,
) -> Optional[str]:
    """建立輕量 PI_CODING_AGENT_DIR overlay，為 Gemini-GW-* provider 注入 X-Gateway-Tag 標頭。"""
    clean_tag = (tag or "").replace("\r", " ").replace("\n", " ").strip()[:32]
    if not clean_tag:
        return None
    src_dir = (source_agent_dir or (Path.home() / ".omp" / "agent")).expanduser()
    src_models = src_dir / "models.yml"
    if not src_models.exists():
        return None
    safe_dir_name = re.sub(r"[^a-zA-Z0-9._-]+", "_", clean_tag).strip("._-") or "default"
    base_root = overlay_root or (settings.DATA_DIR / "omp_agent_overlays")
    target_dir = base_root / safe_dir_name
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        if src_dir.is_dir():
            for item in src_dir.iterdir():
                if item.name in {"models.yml", "config.yml.lock", "skill-descriptions.db.lock"}:
                    continue
                dst = target_dir / item.name
                if not dst.exists() and not dst.is_symlink():
                    try:
                        dst.symlink_to(item)
                    except OSError:
                        pass
        raw_yml = src_models.read_text(encoding="utf-8")
        out_lines: List[str] = []
        in_gw_provider = False
        injected_in_block = False
        for line in raw_yml.splitlines():
            m_prov = re.match(r"^  ([A-Za-z0-9._-]+):\s*$", line)
            if m_prov:
                in_gw_provider = m_prov.group(1).lower().startswith("gemini-gw-")
                injected_in_block = False
                out_lines.append(line)
                continue
            if in_gw_provider and not injected_in_block and re.match(r"^    baseUrl:\s*", line):
                out_lines.append(line)
                out_lines.append("    headers:")
                out_lines.append(f"      X-Gateway-Tag: {json.dumps(clean_tag)}")
                injected_in_block = True
                continue
            if in_gw_provider and injected_in_block and re.match(r"^    headers:\s*$", line):
                continue
            if in_gw_provider and injected_in_block and re.match(r"^      X-Gateway-Tag:\s*", line):
                continue
            out_lines.append(line)
        rendered = "\n".join(out_lines) + ("\n" if raw_yml.endswith("\n") else "")
        target_models = target_dir / "models.yml"
        if not target_models.exists() or target_models.read_text(encoding="utf-8") != rendered:
            target_models.write_text(rendered, encoding="utf-8")
        return str(target_dir)
    except Exception:
        return None
