import os
import re
import json
import time
import asyncio
import threading
from datetime import datetime
from typing import Optional, List, Dict
import base64
import hashlib
import mimetypes
from pathlib import Path
from fastapi import FastAPI, Header, HTTPException, Depends, status, File, Form, UploadFile
from fastapi.responses import StreamingResponse, Response, FileResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from config import settings
from agent import personal_agent
from memory_manager import memory_manager
from brain_engine import brain_router
from widget_html_utils import WidgetHtmlStreamFilter, extract_rich_blocks
from fast_intent import try_fast_intent
from task_queue import task_queue
from turn_queue import shared_turn_queue
from transcribe_service import transcribe_file, warm_transcriber
from telegram_service import (
    start_telegram_bot,
    send_telegram_sync,
    format_telegram_response,
    send_formatted_telegram_reply
)
from memory_scheduler import run_memory_scheduler, sync_and_commit_memory
from task_supervisor import (
    run_task_supervisor,
    enqueue_memory_sync,
    try_inject_memory_sync,
)

# 語音朗讀專用：全面清除 Emoji 表情符號與 Markdown 標記，避免 Siri 唸出「笑臉」等雜音
EMOJI_PATTERN = re.compile(r"[\U00010000-\U0010ffff\u2600-\u27bf\u2300-\u23ff\u2b50\u200d\ufe0f]", flags=re.UNICODE)

def sanitize_for_tts(text: str) -> str:
    """全面清除所有 Emoji、Markdown 標記、連結目標與網址，確保語音朗讀純淨無雜音"""
    # Markdown 連結 [顯示文字](url) 僅保留顯示文字，避免唸出 file:// 或 https:// 路徑
    clean = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    clean = re.sub(r"(?:https?|file)://\S+", "", clean)
    clean = re.sub(r"(📍\s*)?地圖連結[：:]\s*", "", clean)
    clean = EMOJI_PATTERN.sub("", clean)
    clean = re.sub(r"[*#`_~>\[\]]", "", clean)
    clean = re.sub(r"[ \t]+", " ", clean)
    clean = re.sub(r"\s+([。，、！？.!?])", r"\1", clean).strip()
    return clean

class TTSSentenceExtractor:
    """串流切句與程式碼區塊過濾器：將 LLM 吐出的文字即時過濾程式碼並切分為朗讀句子"""
    def __init__(self):
        self.buffer = ""
        self.in_code_block = False
        self.sentence_buffer = ""
        self.delimiters = set("。！？；!?\n")

    def feed(self, delta: str) -> List[str]:
        sentences = []
        self.buffer += delta

        while True:
            if not self.in_code_block:
                idx = self.buffer.find("```")
                if idx != -1:
                    text_before = self.buffer[:idx]
                    self.buffer = self.buffer[idx + 3:]
                    self.in_code_block = True
                    sentences.extend(self._process_text(text_before))
                    continue
                else:
                    if self.buffer.endswith("`"):
                        safe_len = len(self.buffer) - (2 if self.buffer.endswith("``") else 1)
                        if safe_len > 0:
                            confirmed = self.buffer[:safe_len]
                            self.buffer = self.buffer[safe_len:]
                            sentences.extend(self._process_text(confirmed))
                    else:
                        confirmed = self.buffer
                        self.buffer = ""
                        sentences.extend(self._process_text(confirmed))
                    break
            else:
                idx = self.buffer.find("```")
                if idx != -1:
                    self.buffer = self.buffer[idx + 3:]
                    self.in_code_block = False
                    continue
                else:
                    if self.buffer.endswith("`"):
                        safe_len = len(self.buffer) - (2 if self.buffer.endswith("``") else 1)
                        self.buffer = self.buffer[safe_len:]
                    else:
                        self.buffer = ""
                    break
        return sentences

    def _process_text(self, text: str) -> List[str]:
        sentences = []
        for ch in text:
            self.sentence_buffer += ch
            if ch in self.delimiters:
                clean = sanitize_for_tts(self.sentence_buffer)
                if len(clean) >= 1 and any(c.isalnum() for c in clean):
                    sentences.append(clean)
                self.sentence_buffer = ""
            elif len(self.sentence_buffer) > 60 and ch in "，,":
                clean = sanitize_for_tts(self.sentence_buffer)
                if len(clean) >= 1 and any(c.isalnum() for c in clean):
                    sentences.append(clean)
                self.sentence_buffer = ""
        return sentences

    def flush(self) -> List[str]:
        sentences = []
        if not self.in_code_block and self.sentence_buffer:
            clean = sanitize_for_tts(self.sentence_buffer)
            if len(clean) >= 1 and any(c.isalnum() for c in clean):
                sentences.append(clean)
            self.sentence_buffer = ""
        return sentences

def extract_tts_sentences(buffer: str, in_code_block: bool = False) -> tuple[List[str], str, bool]:
    """輔助函式：自一段文字中提取完整 TTS 句子，並回傳 (句子列表, 剩餘緩衝, 是否仍在程式碼區塊)"""
    extractor = TTSSentenceExtractor()
    extractor.in_code_block = in_code_block
    sentences = extractor.feed(buffer)
    remaining = extractor.sentence_buffer if not extractor.in_code_block else ""
    return sentences, remaining, extractor.in_code_block

app = FastAPI(
    title="Mac mini Personal Assistant API",
    description="專為 Apple Watch Ultra 與 iOS 捷徑設計的個人助理後端",
    version="1.0.0"
)

# 掛載 HTML 報告目錄 (供 Tailscale 遠端檢視)
app.mount("/reports", StaticFiles(directory=str(settings.REPORTS_DIR), html=True), name="reports")

# 掛載靜態資源與 iOS SideStore 軟體源目錄
STATIC_DIR = settings.BASE_DIR / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# 允許跨來源請求 (包含 Tailscale 網域與本機)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.on_event("startup")
async def startup_event():
    """服務啟動時預熱啟動 agy 守護進程，實現零冷啟動，並啟動 Telegram 與記憶庫排程監聽"""
    try:
        from history_store import get_history_store
        get_history_store().ensure_ready()
    except Exception as ex:
        print(f"[Boot] ⚠️ history_store 初始化失敗: {ex}")
    if settings.AGENT_ENGINE == "agy":
        brain_router.start()
    def _warm_omp_resident() -> None:
        try:
            brain_router.get_engine("omp").start()
        except Exception as ex:
            print(f"[Boot] ⚠️ omp 常駐預熱失敗（將於首次使用時啟動）: {ex}")
    asyncio.create_task(asyncio.to_thread(_warm_omp_resident))
    if settings.TELEGRAM_BOT_TOKEN:
        asyncio.create_task(start_telegram_bot())
    asyncio.create_task(run_memory_scheduler())
    asyncio.create_task(run_task_supervisor())
    # 背景預熱轉錄模型（lazy 載入，首次請求不用等模型載入）
    asyncio.create_task(asyncio.to_thread(warm_transcriber))

class ChatRequest(BaseModel):
    query: str
    client: Optional[str] = "apple-watch"
    mode: Optional[str] = None # "sync" 或 "async"，未指定時 apple-watch 預設為 async，homepod 預設為 sync
    media: Optional[List[dict]] = None
    image_path: Optional[str] = None
    image_paths: Optional[List[str]] = None
    image_base64: Optional[str] = None
    files: Optional[List[dict]] = None
    level: Optional[str] = None
    tts_voice: Optional[str] = "zh-TW-HsiaoChenNeural"
    tts_rate: Optional[str] = "+0%"
    enable_tts: bool = True

class ChatResponse(BaseModel):
    reply: str
    actions: List[str]
    timestamp: str
    received_at: Optional[str] = None
    finished_at: Optional[str] = None
    latency_seconds: Optional[float] = None
    task_id: Optional[str] = None # async 模式回傳，供 GET /api/chat/result/{task_id} 輪詢


_IMAGE_EXT_BY_MIME = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/heic": ".heic",
    "image/heif": ".heif",
}


def _detect_image_mime_from_bytes(raw_bytes: bytes, fallback_mime: Optional[str] = None) -> str:
    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw_bytes.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(raw_bytes) >= 12 and raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        return "image/webp"
    norm = (fallback_mime or "").strip().lower().split(";", 1)[0]
    return norm or "image/jpeg"


def _infer_image_extension(mime_type: Optional[str] = None, fallback_path: Optional[Path] = None) -> str:
    norm_mime = (mime_type or "").strip().lower().split(";", 1)[0]
    if norm_mime in _IMAGE_EXT_BY_MIME:
        return _IMAGE_EXT_BY_MIME[norm_mime]
    if fallback_path is not None and fallback_path.suffix:
        return fallback_path.suffix.lower()
    guessed = mimetypes.guess_extension(norm_mime) if norm_mime else None
    if guessed == ".jpe":
        return ".jpg"
    return guessed or ".jpg"


def _store_hashed_image_bytes(raw_bytes: bytes, upload_dir: Path, mime_type: str = "image/jpeg") -> Path:
    digest = hashlib.sha256(raw_bytes).hexdigest()[:16]
    upload_dir.mkdir(parents=True, exist_ok=True)
    existing = sorted(upload_dir.glob(f"img_{digest}.*"))
    if existing:
        return existing[0].resolve()
    detected_mime = _detect_image_mime_from_bytes(raw_bytes, fallback_mime=mime_type)
    ext = _infer_image_extension(mime_type=detected_mime)
    target = upload_dir / f"img_{digest}{ext}"
    if not target.exists():
        target.write_bytes(raw_bytes)
    return target.resolve()

def _prepare_media_and_image_contexts(payload: ChatRequest, upload_dir: Optional[Path] = None) -> tuple[List[dict], List[str]]:
    target_dir = upload_dir or (settings.BASE_DIR / "data" / "ios_uploads")
    effective_media: List[dict] = []
    image_contexts: List[str] = []
    seen_paths: set[str] = set()

    def _register_path(img_path: Path, mime_hint: Optional[str] = None, digest_hint: Optional[str] = None) -> None:
        resolved = img_path.resolve()
        resolved_str = str(resolved)
        if resolved_str in seen_paths:
            return
        seen_paths.add(resolved_str)
        guessed_mime, _ = mimetypes.guess_type(resolved_str)
        mime_type = (mime_hint or guessed_mime or "image/jpeg").strip() or "image/jpeg"
        entry: dict = {"mime_type": mime_type, "uri": resolved_str}
        if digest_hint:
            entry["sha256"] = digest_hint
        effective_media.append(entry)
        image_contexts.append(f"🖼️ 圖片：{resolved.name}（本機路徑：{resolved_str}）")

    def _register_bytes(raw_bytes: bytes, mime_hint: Optional[str] = None) -> None:
        mime_type = _detect_image_mime_from_bytes(raw_bytes, fallback_mime=mime_hint)
        digest = hashlib.sha256(raw_bytes).hexdigest()[:16]
        saved = _store_hashed_image_bytes(raw_bytes, target_dir, mime_type=mime_type)
        _register_path(saved, mime_hint=mime_type, digest_hint=digest)
    for item in (payload.media or []):
        if not isinstance(item, dict):
            continue
        item_mime = item.get("mime_type") or item.get("mimeType")
        if item.get("uri"):
            raw_uri = str(item["uri"]).strip()
            p = Path(raw_uri.replace("file://", ""))
            if p.exists():
                _register_path(p, mime_hint=item_mime, digest_hint=item.get("sha256"))
        elif item.get("data_base64") or item.get("data"):
            b64_raw = str(item.get("data_base64") or item.get("data") or "").strip()
            if b64_raw:
                try:
                    _register_bytes(base64.b64decode(b64_raw), mime_hint=item_mime)
                except Exception as ex:
                    print(f"[media] Failed to decode media base64: {ex}")

    if payload.image_base64:
        try:
            _register_bytes(base64.b64decode(payload.image_base64), mime_hint="image/jpeg")
        except Exception as ex:
            print(f"[media] Failed to decode image_base64: {ex}")

    if payload.image_path:
        img_p = Path(payload.image_path)
        if img_p.exists():
            _register_path(img_p)

    if payload.image_paths:
        for p in payload.image_paths:
            img_p = Path(p)
            if img_p.exists():
                _register_path(img_p)

    return effective_media, image_contexts

class AppStateRequest(BaseModel):
    active: bool = True


class HistoryMarkReadRequest(BaseModel):
    max_turn_id: Optional[int] = None
    channel: str = "ios"


class UnreadNotifyRequest(BaseModel):
    title: str = "AI助理新回覆"
    message: str = ""
    force: bool = False


class PendingActionCreateRequest(BaseModel):
    agent: str
    title: str
    question: str
    options: List[str] = []
    source: str = "herdr"
    context_prompt: str = ""
    status: Optional[str] = None
    task_prompt: str = ""
    summary: str = ""
    elapsed_seconds: int = 0
    tool_count: int = 0
    tool_calls: List[str] = []
    live_preview: str = ""
    terminal_tail: str = ""
    retry_count: int = 0
    max_retries: int = 3
    pane_id: str = ""
    ephemeral: Optional[bool] = None
    cwd: str = ""
    watch_task_id: str = ""
    reject_reason: str = ""
    task_title: str = ""
    task_summary: str = ""
    session_id: str = ""
    model_name: str = ""
    thinking_level: str = ""
    context_tokens: int = 0
    question_items: List[dict] = []
    worker_role: str = ""
    origin: str = ""
    engine: str = ""
    worktree_branch: str = ""
    backlog_id: str = ""
    session_alive: Optional[bool] = None
    idle_expires_at: str = ""
    close_reason: str = ""
    closed_at: str = ""
    artifacts: List[str] = []


class WorkerSpawnRequest(BaseModel):
    cwd: str = ""
    project: str = ""
    prompt: str
    worker_role: str = "general"  # research | coding | backlog | general
    origin: str = "api"           # main_brain | backlog | ios | cli | api
    engine: Optional[str] = None  # auto | agy | omp
    label: str = ""
    name: str = ""
    task_title: str = ""
    criteria: str = ""
    max_retries: int = 3
    no_review: bool = False
    use_worktree: bool = False
    model: str = ""
    thinking: str = ""
    backlog_id: str = ""
    post_merge_cmd: str = ""
class PendingActionResolveRequest(BaseModel):
    answer: str = ""
    dismiss: bool = False
    action: Optional[str] = None
    close_pane: Optional[bool] = None

_PENDING_ACTIONS_LOCK = threading.Lock()


def _pending_actions_file():
    return settings.DATA_DIR / "pending_actions.json"


def _herdr_history_file():
    return settings.DATA_DIR / "herdr_history.json"


def _load_pending_actions() -> List[dict]:
    p = _pending_actions_file()
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_pending_actions(items: List[dict]) -> None:
    p = _pending_actions_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


def _parse_iso_datetime(raw: str) -> Optional[datetime]:
    val = (raw or "").strip()
    if not val:
        return None
    try:
        return datetime.fromisoformat(val)
    except Exception:
        return None


def _resolve_elapsed_seconds(item: dict, *, allow_now_fallback: bool = False) -> int:
    """回傳累計總耗時秒數；若為 0 但具備 created_at 與 updated_at/archived_at 則自動補算。"""
    recorded = int(item.get("elapsed_seconds") or 0)
    if recorded > 0:
        return recorded
    created_dt = _parse_iso_datetime(str(item.get("created_at") or ""))
    if not created_dt:
        return 0
    end_raw = str(item.get("archived_at") or item.get("updated_at") or "").strip()
    end_dt = _parse_iso_datetime(end_raw)
    if not end_dt and allow_now_fallback:
        end_dt = datetime.now(created_dt.tzinfo) if created_dt.tzinfo is not None else datetime.now()
    if not end_dt:
        return 0
    if (created_dt.tzinfo is None) != (end_dt.tzinfo is None):
        created_dt = created_dt.replace(tzinfo=None)
        end_dt = end_dt.replace(tzinfo=None)
    return max(0, int((end_dt - created_dt).total_seconds()))


def _load_herdr_history() -> List[dict]:
    p = _herdr_history_file()
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            return []
        for entry in data:
            if isinstance(entry, dict) and int(entry.get("elapsed_seconds") or 0) <= 0:
                entry["elapsed_seconds"] = _resolve_elapsed_seconds(entry)
        return data
    except Exception:
        return []


def _save_herdr_history(items: List[dict]) -> None:
    p = _herdr_history_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(items[:100], ensure_ascii=False, indent=2), encoding="utf-8")


def _archive_herdr_action(item: dict) -> dict:
    """將已結案的 Herdr 派工卡片歸檔至 herdr_history.json 永久留存。"""
    now_iso = datetime.now().isoformat()
    resolved_elapsed = _resolve_elapsed_seconds(item)
    archived = dict(item)
    archived["status"] = "archived"
    archived["archived_at"] = now_iso
    archived["updated_at"] = now_iso
    archived["elapsed_seconds"] = resolved_elapsed if resolved_elapsed > 0 else _resolve_elapsed_seconds(archived)
    history = _load_herdr_history()
    history = [x for x in history if x.get("id") != archived.get("id")]
    history.insert(0, archived)
    _save_herdr_history(history)
    return archived



def _find_herdr_action_by_id(action_ref: str) -> Optional[dict]:
    """依完整 act_<ts>_<6hex> 或末 6 碼短碼查詢派工項目（先查進行中清單，再查歷史歸檔）。"""
    ref = (action_ref or "").strip().lstrip("#")
    if not ref:
        return None
    ref_lower = ref.lower()
    with _PENDING_ACTIONS_LOCK:
        active_items = _load_pending_actions()
        history_items = _load_herdr_history()

    all_items = list(active_items) + list(history_items)
    for item in all_items:
        if not isinstance(item, dict):
            continue
        item_id = str(item.get("id") or "").strip()
        if item_id and item_id.lower() == ref_lower:
            out = dict(item)
            if int(out.get("elapsed_seconds") or 0) <= 0:
                out["elapsed_seconds"] = _resolve_elapsed_seconds(out)
            return out

    if len(ref_lower) >= 6:
        for item in all_items:
            if not isinstance(item, dict):
                continue
            item_id = str(item.get("id") or "").strip()
            if item_id and item_id.lower().endswith(ref_lower):
                out = dict(item)
                if int(out.get("elapsed_seconds") or 0) <= 0:
                    out["elapsed_seconds"] = _resolve_elapsed_seconds(out)
                return out
    return None


def _format_herdr_action_context(item: dict) -> str:
    """將單筆派工任務格式化為供主大腦討論的結構化背景脈絡。"""
    action_id = str(item.get("id") or "").strip()
    status = str(item.get("status") or "waiting_decision").strip()
    agent = str(item.get("agent") or "").strip()
    workspace = str(item.get("title") or "").strip()
    task_title = str(item.get("task_title") or "").strip() or _summarize_task_title(str(item.get("task_prompt") or "")) or workspace
    task_summary = str(item.get("task_summary") or "").strip()
    task_prompt = str(item.get("task_prompt") or "").strip()
    summary = str(item.get("summary") or "").strip()
    question = str(item.get("question") or "").strip()
    live_preview = str(item.get("live_preview") or "").strip()
    terminal_tail = str(item.get("terminal_tail") or "").strip()
    reject_reason = str(item.get("reject_reason") or "").strip()
    cwd = str(item.get("cwd") or "").strip()

    lines = [
        f"- 任務 ID：{action_id}",
        f"- 任務標題：{task_title}",
        f"- 目前狀態：{status}（維持原狀態，僅供討論決策）",
    ]
    if agent:
        lines.append(f"- 執行代理：@{agent}")
    if workspace:
        lines.append(f"- 專案／視窗：{workspace}")
    if cwd:
        lines.append(f"- 工作目錄：{cwd}")
    if task_summary:
        lines.append(f"- 需求摘要：{task_summary}")
    elif task_prompt:
        lines.append(f"- 原始派工需求：{task_prompt[:1200]}")
    if reject_reason:
        lines.append(f"- 最近品管打回原因：{reject_reason}")
    if summary:
        lines.append(f"- 執行結果／結案摘要：{summary[:1500]}")
    if question and question != summary:
        lines.append(f"- 待決策問題／目前動態：{question[:1000]}")
    if live_preview and live_preview not in (question, summary):
        lines.append(f"- 即時進度預覽：{live_preview[:600]}")
    if terminal_tail:
        lines.append(f"- 最近終端機輸出：\n```\n{terminal_tail[-1200:]}\n```")
    return "\n".join(lines)


def _inject_herdr_action_citations(user_query: str) -> str:
    """偵測訊息中的 [引用派工 #<id>] 或 act_<ts>_<6hex>，自動補齊完整派工脈絡給主大腦（不改變原卡片狀態）。"""
    text = user_query or ""
    if "【系統自動補齊派工任務完整脈絡】" in text:
        return text
    refs: List[str] = []
    for m in re.finditer(r"\[引用派工\s*#([A-Za-z0-9_-]+)\]", text):
        refs.append(m.group(1))
    for m in re.finditer(r"\b(act_\d+_[0-9a-fA-F]{6})\b", text):
        refs.append(m.group(1))
    if not refs:
        return text

    seen_ids: set[str] = set()
    blocks: List[str] = []
    for ref in refs:
        item = _find_herdr_action_by_id(ref)
        if not item:
            continue
        item_id = str(item.get("id") or "").strip()
        if not item_id or item_id in seen_ids:
            continue
        seen_ids.add(item_id)
        blocks.append(_format_herdr_action_context(item))

    if not blocks:
        return text
    joined = "\n\n---\n\n".join(blocks)
    return f"{text}\n\n【系統自動補齊派工任務完整脈絡】\n{joined}"


def _find_background_task_by_id(task_id: str) -> Optional[dict]:
    """依 task_id 查詢背景任務中繼資料（依序搜尋 running/tasks、failed_tasks、completed 7 天日誌索引與 raw task_logs）。"""
    safe_id = os.path.basename((task_id or "").strip().lstrip("#"))
    if not safe_id or ".." in safe_id:
        return None
    try:
        from task_manager import task_manager
    except Exception:
        return None

    try:
        for t in task_manager.list_tasks(include_finished=True):
            if str(t.get("task_id") or "").strip() == safe_id:
                return dict(t)
    except Exception:
        pass

    try:
        for ft in task_manager.list_failed_tasks(limit=200):
            if str(ft.get("task_id") or "").strip() == safe_id:
                return dict(ft)
    except Exception:
        pass

    try:
        for ct in task_manager.list_completed_tasks(days=30, limit=500):
            if str(ct.get("task_id") or "").strip() == safe_id:
                return dict(ct)
    except Exception:
        pass

    log_info = task_manager.get_task_log(safe_id, tail_lines=10)
    if log_info.get("exists"):
        return {
            "task_id": safe_id,
            "name": safe_id,
            "status": "LOG_ONLY",
            "category": "worker",
        }
    return None


def _format_background_task_context(item: dict) -> str:
    """將單筆背景任務狀態與日誌尾部關鍵摘要格式化為供主大腦討論的結構化脈絡。"""
    from task_manager import task_manager
    task_id = str(item.get("task_id") or "").strip()
    name = str(item.get("name") or task_id).strip()
    status = str(item.get("status") or "UNKNOWN").strip()
    category = str(item.get("category") or "worker").strip()
    script = str(item.get("script") or "").strip()
    started_at = str(item.get("started_at") or "").strip()
    finished_at = str(item.get("finished_at") or "").strip()
    last_stage = str(item.get("last_stage") or "").strip()
    summary = str(item.get("summary") or item.get("error_summary") or "").strip()

    lines = [
        f"- 背景任務 ID：{task_id}",
        f"- 任務名稱：{name}",
        f"- 任務分類：{category}",
        f"- 目前狀態：{status}",
    ]
    if script:
        lines.append(f"- 執行目標：{script}")
    if started_at:
        lines.append(f"- 開始時間：{started_at}")
    if finished_at:
        lines.append(f"- 結束時間：{finished_at}")
    if last_stage:
        lines.append(f"- 最後階段：{last_stage}")
    if summary:
        lines.append(f"- 執行摘要：{summary[:800]}")

    log_info = task_manager.get_task_log(task_id, tail_lines=40)
    if log_info.get("exists"):
        entries = log_info.get("entries") or []
        tail_snippets: List[str] = []
        for ent in entries:
            if not isinstance(ent, dict):
                continue
            if ent.get("heartbeat") or str(ent.get("level") or "").upper() == "HEARTBEAT":
                continue
            ts = str(ent.get("ts") or "").strip()
            lvl = str(ent.get("level") or "INFO").strip()
            stg = str(ent.get("stage") or "").strip()
            msg = str(ent.get("msg") or "").strip()
            if not msg:
                continue
            prefix = f"[{ts}] " if ts else ""
            stage_tag = f"({stg}) " if stg else ""
            tail_snippets.append(f"{prefix}[{lvl}] {stage_tag}{msg}")
        if not tail_snippets:
            raw_content = str(log_info.get("content") or "").strip()
            if raw_content:
                tail_snippets = [ln for ln in raw_content.splitlines() if ln.strip()]
        if tail_snippets:
            joined_tail = "\n".join(tail_snippets[-15:])
            lines.append(f"- 日誌尾部關鍵紀錄：\n```\n{joined_tail[-1600:]}\n```")
    return "\n".join(lines)


def _inject_background_task_citations(user_query: str) -> str:
    """偵測訊息中的 [引用任務 #<task_id>]，自動補齊 background_tasks.json 與日誌尾部摘要脈絡給主大腦。"""
    text = user_query or ""
    if "【系統自動補齊背景任務完整脈絡】" in text:
        return text
    refs: List[str] = []
    for m in re.finditer(r"\[引用任務\s*#([A-Za-z0-9_.-]+)\]", text):
        refs.append(m.group(1))
    if not refs:
        return text

    seen_ids: set[str] = set()
    blocks: List[str] = []
    for ref in refs:
        clean_ref = ref.strip()
        if not clean_ref or clean_ref in seen_ids:
            continue
        item = _find_background_task_by_id(clean_ref)
        if not item:
            continue
        seen_ids.add(clean_ref)
        blocks.append(_format_background_task_context(item))

    if not blocks:
        return text
    joined = "\n\n---\n\n".join(blocks)
    return f"{text}\n\n【系統自動補齊背景任務完整脈絡】\n{joined}"
def _compute_action_counts(items: List[dict]) -> tuple[int, int]:
    """回傳 (需主人注意的決策/完工待檢閱/待處理數, 執行中工人數)"""
    attention = 0
    working = 0
    for x in items:
        st = (x.get("status") or "waiting_decision").strip().lower()
        if st in ("working", "retrying"):
            working += 1
        elif st in ("idle", "closed"):
            # 長駐待命或已關閉不計入需注意紅點
            continue
        else:
            # waiting_decision / completed / failed / needs_attention 皆計入需主人注意
            attention += 1
    return attention, working


def _summarize_task_title(task_prompt: str, max_len: int = 60) -> str:
    """從原始交辦需求萃取精簡單行短標題供督工卡片標頭顯示（去除「為 xxx 實作」與 Backlog 模板前綴）。"""
    raw = (task_prompt or "").strip()
    if not raw:
        return ""
    first_line = ""
    for ln in raw.splitlines():
        cleaned = re.sub(r"^[#>*\-•\d.、\s]+", "", ln).strip()
        if not cleaned or cleaned.startswith("【協調指令規範】"):
            continue
        if re.match(r"^(?:請先閱讀|請先查閱|請務必閱讀|嚴格遵守).*(?:AGENTS\.md|CLAUDE\.md|DEV_WORKFLOW|規範)", cleaned, re.IGNORECASE):
            continue
        m_backlog = re.match(
            r"^請執行\s*Backlog\s*提案任務（專案：[^）]+）：\s*(?:\*\*([^\*]+)\*\*|(.+))$",
            cleaned,
        )
        if m_backlog:
            cleaned = (m_backlog.group(1) or m_backlog.group(2) or "").strip()
        cleaned = re.sub(r"^(?:任務目標|目標|需求|Task\s*Goal)[:：]\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"^(?:請)?(?:幫我)?(?:(?:為|替|針對|在)\s*[A-Za-z0-9._-]+\s*(?:專案)?(?:實作|新增|加上|加入|建立|修改|調整|優化|修復)|(?:將|把)\s*[A-Za-z0-9._-]+\s*(?:專案)?的)[:：]?\s*", "", cleaned)
        cleaned = re.sub(r"^[「『]([^」』]+)[」』].*$", r"\1", cleaned)
        cleaned = re.sub(r"^[「『]", "", cleaned)
        if cleaned:
            first_line = cleaned
            break
    if not first_line:
        return ""
    if len(first_line) > max_len:
        return first_line[: max_len - 1].rstrip() + "…"
    return first_line

def _upsert_pending_action(
    agent: str,
    title: str,
    question: str,
    options: Optional[List[str]] = None,
    source: str = "herdr",
    context_prompt: str = "",
    status: Optional[str] = None,
    task_prompt: str = "",
    summary: str = "",
    elapsed_seconds: int = 0,
    tool_count: int = 0,
    tool_calls: Optional[List[str]] = None,
    live_preview: str = "",
    terminal_tail: str = "",
    retry_count: int = 0,
    max_retries: int = 3,
    pane_id: str = "",
    ephemeral: Optional[bool] = None,
    cwd: str = "",
    watch_task_id: str = "",
    reject_reason: str = "",
    task_title: str = "",
    task_summary: str = "",
    session_id: str = "",
    model_name: str = "",
    thinking_level: str = "",
    context_tokens: int = 0,
    question_items: Optional[List[dict]] = None,
    worker_role: str = "",
    origin: str = "",
    engine: str = "",
    worktree_branch: str = "",
    backlog_id: str = "",
    session_alive: Optional[bool] = None,
    idle_expires_at: str = "",
    close_reason: str = "",
    closed_at: str = "",
    artifacts: Optional[List[str]] = None,
) -> dict:
    import uuid
    now_iso = datetime.now().isoformat()
    agent_clean = agent.strip()
    effective_status = (status or "waiting_decision").strip().lower()

    with _PENDING_ACTIONS_LOCK:
        items = _load_pending_actions()
        existing = next((x for x in items if x.get("agent") == agent_clean), None)

        round_no = int((existing or {}).get("round_no") or 1)
        rounds = list((existing or {}).get("rounds") or [])
        prev_task_prompt = (existing or {}).get("task_prompt") or ""
        clean_task_prompt = (task_prompt or "").strip()
        prior_elapsed = int((existing or {}).get("prior_elapsed_seconds") or 0)

        # 若該 Agent 先前處於 completed，且收到新一輪派工 (working + 新 task_prompt)，自動將上一輪收合進 rounds
        is_new_round = bool(
            existing
            and existing.get("status") == "completed"
            and effective_status == "working"
            and clean_task_prompt
            and clean_task_prompt != prev_task_prompt
        )
        if is_new_round:
            prev_total_elapsed = _resolve_elapsed_seconds(existing)
            prev_round_elapsed = max(0, prev_total_elapsed - prior_elapsed)
            rounds.append({
                "round_no": round_no,
                "task_prompt": prev_task_prompt,
                "summary": (existing.get("summary") or existing.get("question") or "").strip(),
                "completed_at": existing.get("updated_at") or existing.get("created_at") or now_iso,
                "tool_count": int(existing.get("tool_count") or 0),
                "elapsed_seconds": prev_round_elapsed,
            })
            round_no += 1
            prior_elapsed = prev_total_elapsed

        effective_task_prompt = clean_task_prompt or prev_task_prompt
        prompt_changed = bool(clean_task_prompt and clean_task_prompt != prev_task_prompt)
        existing_title = re.sub(r"\s+", " ", ((existing or {}).get("task_title") or "")).strip()
        clean_task_title = re.sub(r"\s+", " ", (task_title or "")).strip()
        formatted_incoming_title = (
            (clean_task_title[:60].rstrip() if len(clean_task_title) <= 60 else (clean_task_title[:59].rstrip() + "…"))
            if clean_task_title
            else ""
        )
        # Single Source of Truth / Immutability：同一任務進行中若已有既有 task_title，進度輪詢與同輪狀態更新絕不覆蓋
        if existing and not is_new_round and existing_title:
            effective_task_title = existing_title
        elif formatted_incoming_title:
            effective_task_title = formatted_incoming_title
        elif prompt_changed:
            effective_task_title = _summarize_task_title(clean_task_prompt, max_len=60)
        else:
            effective_task_title = existing_title or _summarize_task_title(effective_task_prompt, max_len=60)
        clean_task_summary = (task_summary or "").strip()
        if clean_task_summary:
            effective_task_summary = clean_task_summary
        elif is_new_round:
            effective_task_summary = ""
        else:
            effective_task_summary = ((existing or {}).get("task_summary") or "").strip()
        effective_summary = (summary or "").strip()
        if not effective_summary and effective_status == "completed":
            effective_summary = question.strip()
        elif not effective_summary and existing and effective_status != "working":
            effective_summary = (existing.get("summary") or "").strip()
        incoming_elapsed = max(0, int(elapsed_seconds or 0))
        existing_elapsed = int((existing or {}).get("elapsed_seconds") or 0)
        if incoming_elapsed > 0:
            cumulative_elapsed = max(existing_elapsed, prior_elapsed + incoming_elapsed)
        else:
            cumulative_elapsed = max(existing_elapsed, prior_elapsed)
        item = {
            "id": (existing or {}).get("id") or f"act_{int(time.time())}_{uuid.uuid4().hex[:6]}",
            "agent": agent_clean,
            "title": title.strip() or (existing or {}).get("title", agent_clean),
            "question": question.strip(),
            "options": [o.strip() for o in (options or []) if o.strip()],
            "question_items": [dict(q) for q in (question_items or []) if isinstance(q, dict)],
            "source": source,
            "context_prompt": (context_prompt or (existing or {}).get("context_prompt") or "").strip(),
            "created_at": (existing or {}).get("created_at") or now_iso,
            "updated_at": now_iso,
            "status": effective_status,
            "task_prompt": effective_task_prompt,
            "task_title": effective_task_title,
            "task_summary": effective_task_summary,
            "summary": effective_summary,
            "elapsed_seconds": cumulative_elapsed,
            "prior_elapsed_seconds": prior_elapsed,
            "tool_count": int(tool_count if tool_count > 0 else ((existing or {}).get("tool_count") or 0 if effective_status != "working" else 0)),
            "tool_calls": [str(t).strip() for t in (tool_calls or []) if str(t).strip()] or ((existing or {}).get("tool_calls") or [] if effective_status != "working" else []),
            "live_preview": (live_preview or "").strip(),
            "terminal_tail": (terminal_tail or "").strip() or ((existing or {}).get("terminal_tail") or "" if effective_status != "working" else ""),
            "retry_count": int(retry_count),
            "max_retries": int(max_retries),
            "pane_id": (pane_id or "").strip() or ((existing or {}).get("pane_id") or ""),
            "ephemeral": bool(ephemeral) if ephemeral is not None else bool((existing or {}).get("ephemeral", False)),
            "cwd": (cwd or "").strip() or ((existing or {}).get("cwd") or ""),
            "watch_task_id": (watch_task_id or "").strip() or ((existing or {}).get("watch_task_id") or ""),
            "reject_reason": (reject_reason or "").strip() if effective_status in ("retrying", "failed", "needs_attention") or (reject_reason or "").strip() else ("" if effective_status in ("completed", "working") else ((existing or {}).get("reject_reason") or "")),
            "round_no": round_no,
            "rounds": rounds,
            "session_id": (session_id or "").strip() or ((existing or {}).get("session_id") or ""),
            "model_name": (model_name or "").strip() or ((existing or {}).get("model_name") or ""),
            "thinking_level": (thinking_level or "").strip() or ((existing or {}).get("thinking_level") or ""),
            "context_tokens": int(context_tokens) if int(context_tokens or 0) > 0 else int((existing or {}).get("context_tokens") or 0),
            "worker_role": (worker_role or "").strip() or ((existing or {}).get("worker_role") or ""),
            "origin": (origin or "").strip() or ((existing or {}).get("origin") or ""),
            "engine": (engine or "").strip() or ((existing or {}).get("engine") or ""),
            "worktree_branch": (worktree_branch or "").strip() or ((existing or {}).get("worktree_branch") or ""),
            "backlog_id": (backlog_id or "").strip() or ((existing or {}).get("backlog_id") or ""),
            "session_alive": bool(session_alive) if session_alive is not None else bool((existing or {}).get("session_alive", False)),
            "idle_expires_at": (idle_expires_at or "").strip() if effective_status in ("idle", "closed") or (idle_expires_at or "").strip() else ((existing or {}).get("idle_expires_at") or ""),
            "close_reason": (close_reason or "").strip() or ((existing or {}).get("close_reason") or ""),
            "closed_at": (closed_at or "").strip() or ((existing or {}).get("closed_at") or ""),
            "artifacts": [str(a).strip() for a in (artifacts or []) if str(a).strip()] or list((existing or {}).get("artifacts") or []),
        }
        items = [x for x in items if x.get("agent") != agent_clean]
        items.insert(0, item)
        _save_pending_actions(items)
    return item


_UNREAD_ALERT_TAG = "assistant_unread_reply"
_APP_STATE_LOCK = threading.Lock()
_APP_STATE = {
    "active": True,
    "has_unread_alert": False,
    "cleared_on_boot": False,
    "updated_at": 0.0,
}


def _notify_app_unread_reply(reply_text: str, title: str = "AI助理新回覆") -> bool:
    """當 iOS App 處於背景或已斷線時，發送唯一一則靜音置頂的 Home Assistant 重要通知。"""
    try:
        from scripts.ios_notify import IOSNotifier
        preview = sanitize_for_tts(reply_text or "").strip()
        if len(preview) > 140:
            preview = preview[:139].rstrip() + "…"
        if not preview:
            preview = "助理已完成回覆，點此開啟 App 查看完整內容。"
        ok = IOSNotifier().send_critical(
            title=title,
            message=preview,
            url="macminiassistant://open",
            tag=_UNREAD_ALERT_TAG,
            volume=0.0,
        )
        if ok:
            with _APP_STATE_LOCK:
                _APP_STATE["has_unread_alert"] = True
        return ok
    except Exception as ex:
        print(f"[AppNotify] ⚠️ 發送未讀重要通知失敗: {ex}")
        return False


def _clear_app_unread_alert(force: bool = False) -> bool:
    """當主人回到 iOS App 前景讀取訊息時，自動遠端撤回既有的唯一重要通知。"""
    with _APP_STATE_LOCK:
        should_clear = force or bool(_APP_STATE.get("has_unread_alert"))
        _APP_STATE["has_unread_alert"] = False
    if not should_clear:
        return False
    try:
        from scripts.ios_notify import IOSNotifier
        return IOSNotifier().clear(tag=_UNREAD_ALERT_TAG)
    except Exception as ex:
        print(f"[AppNotify] ⚠️ 回收重要通知失敗: {ex}")
        return False

def verify_token(
    x_agent_key: Optional[str] = Header(None), 
    authorization: Optional[str] = Header(None)
):
    """安全驗證：檢查 X-Agent-Key 或 Authorization Header"""
    if not settings.API_KEY or settings.API_KEY.lower() in ("none", ""):
        return True
    
    auth_token = None
    if x_agent_key:
        auth_token = x_agent_key
    elif authorization and authorization.startswith("Bearer "):
        auth_token = authorization.split("Bearer ", 1)[1].strip()
        
    if auth_token != settings.API_KEY:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="無效的 API 密鑰 (Invalid Agent Key)"
        )
    return True

@app.get("/")
async def index():
    return {
        "status": "online",
        "service": "Mac mini Personal Assistant",
        "owner": os.getenv("ASSISTANT_OWNER", "<您的稱呼>"),
        "tailscale_domain": settings.TAILSCALE_DOMAIN,
        "docs_url": "/docs"
    }

@app.get("/health")
@app.get("/api/health")
async def health_check():
    return {
        "status": "ok",
        "time": datetime.now().isoformat(),
        "tailscale_ip": os.getenv("TAILSCALE_IP", ""),
        "tailscale_domain": settings.TAILSCALE_DOMAIN,
        "port": settings.PORT
    }

@app.get("/api/reports")
def get_reports_list():
    """取得所有已生成之 HTML 報告清單 (依修改時間由新到舊排序)"""
    import re
    reports = []
    reports_dir = settings.REPORTS_DIR
    if not reports_dir.exists():
        return {"reports": []}
    
    for f in reports_dir.glob("*.html"):
        if f.name == "index.html":
            continue
        try:
            stat = f.stat()
            content = f.read_text(encoding="utf-8", errors="ignore")[:4096]
            match = re.search(r"<title>(.*?)</title>", content, re.IGNORECASE | re.DOTALL)
            title = match.group(1).strip() if match else f.stem
            reports.append({
                "filename": f.name,
                "title": title,
                "size_bytes": stat.st_size,
                "size_formatted": f"{stat.st_size / 1024:.1f} KB" if stat.st_size < 1024 * 1024 else f"{stat.st_size / (1024*1024):.1f} MB",
                "modified_at": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M"),
                "mtime": stat.st_mtime,
                "url": f"/reports/{f.name}",
                "full_url": settings.get_report_url(f.name)
            })
        except Exception:
            pass

    reports.sort(key=lambda x: x["mtime"], reverse=True)
    return {"reports": reports, "total": len(reports)}


@app.get("/api/artifacts")
def get_artifacts(_authorized: bool = Depends(verify_token)):
    """取得助理曾正式交付給主人的產物清單（報告與圖片網址，不含未交付伺服器檔案）"""
    from artifacts_store import list_artifacts
    items = list_artifacts()
    return {"artifacts": items, "total": len(items)}


@app.delete("/api/artifacts/{artifact_id}")
def delete_artifact(artifact_id: str, _authorized: bool = Depends(verify_token)):
    """從 App 產物清單軟移除項目（不刪除伺服器硬碟上的真實檔案）"""
    from artifacts_store import hide_artifact, list_artifacts
    ok = hide_artifact(artifact_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Artifact not found")
    items = list_artifacts()
    return {"success": True, "artifacts": items, "total": len(items)}


class BacklogCreateRequest(BaseModel):
    title: str
    project: str = "general"
    context: str = ""
    source_query: str = ""


class BacklogUpdateRequest(BaseModel):
    status: Optional[str] = None
    title: Optional[str] = None
    project: Optional[str] = None
    context: Optional[str] = None
    pinned: Optional[bool] = None


class RoleProfilePatch(BaseModel):
    engine: Optional[str] = None
    model: Optional[str] = None
    thinking: Optional[str] = None


class AutoDispatchConfigPatchRequest(BaseModel):
    enabled: Optional[bool] = None
    engine: Optional[str] = None
    model: Optional[str] = None
    role_profiles: Optional[Dict[str, RoleProfilePatch]] = None
    min_5h_pct: Optional[float] = None
    min_7d_pct: Optional[float] = None
    idle_minutes: Optional[int] = None
    cooldown_minutes: Optional[int] = None
    max_failures: Optional[int] = None
    nightly_draft_enabled: Optional[bool] = None
    nightly_start_hour: Optional[int] = None
    nightly_end_hour: Optional[int] = None
    nightly_max_new_per_night: Optional[int] = None
class BacklogPinRequest(BaseModel):
    pinned: Optional[bool] = None

@app.get("/api/backlog")
def get_backlog_items_api(
    status: Optional[str] = None,
    sort_by: Optional[str] = None,
    limit: int = 100,
    _authorized: bool = Depends(verify_token),
):
    """取得對話待辦提案池清單"""
    from backlog_store import count_backlog_by_stage, count_pending_backlog, list_backlog_items
    items = list_backlog_items(status=status, limit=limit, sort_by=sort_by)
    return {
        "status": "ok",
        "items": items,
        "pending_count": count_pending_backlog(),
        "counts": count_backlog_by_stage(),
    }


@app.post("/api/backlog")
def create_backlog_item_api(payload: BacklogCreateRequest, _authorized: bool = Depends(verify_token)):
    """新增對話待辦提案"""
    from backlog_store import add_backlog_item, count_backlog_by_stage, count_pending_backlog
    try:
        item = add_backlog_item(
            title=payload.title,
            project=payload.project,
            context=payload.context,
            source_query=payload.source_query,
        )
    except ValueError as ex:
        raise HTTPException(status_code=400, detail=str(ex))
    return {
        "status": "ok",
        "item": item,
        "pending_count": count_pending_backlog(),
        "counts": count_backlog_by_stage(),
    }


@app.get("/api/backlog/auto-dispatch")
def get_backlog_auto_dispatch_api(_authorized: bool = Depends(verify_token)):
    """取得 Backlog 自動派工排程設定與執行狀態"""
    from backlog_store import get_auto_dispatch_config
    return {
        "status": "ok",
        "config": get_auto_dispatch_config(),
    }


@app.patch("/api/backlog/auto-dispatch")
def update_backlog_auto_dispatch_api(payload: AutoDispatchConfigPatchRequest, _authorized: bool = Depends(verify_token)):
    """更新 Backlog 自動派工排程總開關與門檻參數"""
    from backlog_store import update_auto_dispatch_config
    patch = payload.model_dump(exclude_none=True)
    cfg = update_auto_dispatch_config(patch)
    return {
        "status": "ok",
        "config": cfg,
    }


@app.patch("/api/backlog/{item_id}/pin")
def toggle_backlog_item_pin_api(
    item_id: str,
    payload: Optional[BacklogPinRequest] = None,
    _authorized: bool = Depends(verify_token),
):
    """切換或設定 Backlog 提案的置頂優先 (pinned) 狀態"""
    from backlog_store import (
        count_backlog_by_stage,
        count_pending_backlog,
        get_backlog_item,
        list_backlog_items,
        update_backlog_item,
    )
    existing = get_backlog_item(item_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Backlog item not found")
    target_pinned = (not bool(existing.get("pinned"))) if (payload is None or payload.pinned is None) else bool(payload.pinned)
    updated = update_backlog_item(item_id, pinned=target_pinned)
    return {
        "status": "ok",
        "item": updated,
        "items": list_backlog_items(status="all"),
        "pending_count": count_pending_backlog(),
        "counts": count_backlog_by_stage(),
    }


@app.patch("/api/backlog/{item_id}")
def update_backlog_item_api(item_id: str, payload: BacklogUpdateRequest, _authorized: bool = Depends(verify_token)):
    """更新對話待辦提案內容、狀態或置頂優先"""
    from backlog_store import count_backlog_by_stage, count_pending_backlog, list_backlog_items, update_backlog_item
    try:
        updated = update_backlog_item(
            item_id,
            status=payload.status,
            title=payload.title,
            project=payload.project,
            context=payload.context,
            pinned=payload.pinned,
        )
    except ValueError as ex:
        raise HTTPException(status_code=400, detail=str(ex))
    if not updated:
        raise HTTPException(status_code=404, detail="Backlog item not found")
    return {
        "status": "ok",
        "item": updated,
        "items": list_backlog_items(status="all"),
        "pending_count": count_pending_backlog(),
        "counts": count_backlog_by_stage(),
    }

@app.delete("/api/backlog/{item_id}")
def delete_backlog_item_api(item_id: str, _authorized: bool = Depends(verify_token)):
    """永久刪除指定對話待辦提案"""
    from backlog_store import count_backlog_by_stage, count_pending_backlog, delete_backlog_item, list_backlog_items
    ok = delete_backlog_item(item_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Backlog item not found")
    return {
        "status": "ok",
        "items": list_backlog_items(status="all"),
        "pending_count": count_pending_backlog(),
        "counts": count_backlog_by_stage(),
    }


@app.post("/api/backlog/{item_id}/dispatch")
def dispatch_backlog_item_api(item_id: str, _authorized: bool = Depends(verify_token)):
    """記錄派工並組裝完整派工脈絡提示詞（提案維持 ready 可重派狀態直到完工）"""
    from backlog_store import build_dispatch_prompt, count_backlog_by_stage, count_pending_backlog, mark_backlog_dispatched
    updated = mark_backlog_dispatched(item_id)
    if not updated:
        raise HTTPException(status_code=404, detail="Backlog item not found")
    return {
        "status": "ok",
        "item": updated,
        "dispatch_prompt": build_dispatch_prompt(updated),
        "pending_count": count_pending_backlog(),
        "counts": count_backlog_by_stage(),
    }

@app.get("/api/performance-review")
def get_performance_review(hours: int = 24, min_latency: float = 15.0, notify: bool = False):
    """手動觸發慢問答效能審查與改進提案生成"""
    from performance_reviewer import performance_reviewer
    return performance_reviewer.run_review(hours=hours, min_latency=min_latency, notify_telegram=notify)

@app.post("/api/chat", response_model=ChatResponse)
def chat(
    payload: ChatRequest, 
    mode: Optional[str] = None, 
    _authorized: bool = Depends(verify_token)
):
    start_ts = time.perf_counter()
    received_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]

    # 解析多模態 media 圖片（內容 SHA-256 雜湊去重與本機路徑參考）
    effective_media, image_contexts = _prepare_media_and_image_contexts(payload)
    # 如果使用者有傳入 query 則進行處理；若只有圖片則預設提示
    user_query = payload.query.strip()
    if not user_query:
        if effective_media:
            user_query = f"請幫我分析這 {len(effective_media)} 張圖片。" if len(effective_media) > 1 else "請幫我分析這張圖片"
        else:
            return ChatResponse(
                reply="我沒有聽到任何內容，請再試一次。",
                actions=[],
                timestamp=datetime.now().isoformat(),
                received_at=received_at,
                finished_at=received_at,
                latency_seconds=0.0
            )
    if image_contexts:
        user_query = f"{user_query}\n\n" + "\n\n".join(image_contexts)

    user_query = _inject_herdr_action_citations(user_query)
    user_query = _inject_background_task_citations(user_query)
    client_source = payload.client or "apple-watch"
    if not str(client_source).lower().startswith(("system", "internal", "scheduler", "cron", "auto-")):    
        try:
            from backlog_store import record_user_chat_activity
            record_user_chat_activity()
        except Exception:
            pass
    # 1. 第一關：Fast-Path 極速通道（家電開關、環境溫濕度、AI 配額查詢）
    # 若有圖片附件，直接直通常駐多模態大腦；無圖片時才嘗試 Fast-Path
    if not effective_media:
        fast_reply = try_fast_intent(user_query)
        if fast_reply:
            end_ts = time.perf_counter()
            finished_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
            latency = round(end_ts - start_ts, 3)

            if client_source == "homepod":
                output_reply = sanitize_for_tts(fast_reply)
            else:
                output_reply = fast_reply

            # 推送至 Telegram (方案 1: 置底一體化 Quote)
            tg_text = format_telegram_response(
                reply=output_reply,
                user_query=user_query,
                latency=latency,
                actions=["engine: fast-path"]
            )
            send_telegram_sync(tg_text, parse_mode="HTML")

            try:
                _stripped, _widget, _image_urls = extract_rich_blocks(output_reply)
                _meta = {"engine": "fast-path"}
                if _widget:
                    _meta["widget_html"] = _widget
                if _image_urls:
                    _meta["image_urls"] = _image_urls
                memory_manager.log_interaction(
                    _clean_history_query(user_query),
                    _stripped.strip() or output_reply,
                    actions=["engine: fast-path"],
                    metadata=_meta,
                )
            except Exception as _log_e:
                print(f"[chat] fast-path history log failed: {_log_e}")

            return ChatResponse(
                reply=output_reply,
                actions=["engine: fast-path"],
                timestamp=datetime.now().isoformat(),
                received_at=received_at,
                finished_at=finished_at,
                latency_seconds=latency
            )

    # 2. 第二關：直接由設備類型 (Device Type / client) 決定同步或非同步
    # 設備分流規則：
    # - apple-watch: 穿戴設備，一律非同步 (async) <0.05s 秒退，成果推播至 Telegram
    # - homepod: 語音音箱，一律同步 (sync) 等待語音文本產生並朗讀
    # - 其他設備 (或除錯覆寫): 可透過 mode 參數指定，預設為 sync
    device_mode_map = {
        "apple-watch": "async",
        "homepod": "sync",
    }
    effective_mode = mode or payload.mode or device_mode_map.get(client_source, "sync")

    if effective_mode == "async":
        # 非同步模式 (Apple Watch 等穿戴設備)：立即以 < 0.05 秒回傳確認，手錶捷徑秒退不卡住！
        task_id = task_queue.enqueue(user_query, client_source, received_at, media=effective_media if effective_media else None)
        latency = round(time.perf_counter() - start_ts, 3)
        ack_reply = "👌 已收到，稍後在 Telegram 傳送給您。"

        print(
            f"\n┌─────────────────────────────────────────────────────────────\n"
            f"│ ⏱️  [Timing Benchmark] 非同步任務已派發 (來源: /api/chat, 裝置: {client_source})\n"
            f"│ ⚡ API 回應耗時:       {latency:.3f} 秒 (佇列待處理: {task_queue.get_queue_size()})\n"
            f"│ 💬 Prompt 內容:        \"{user_query}\"\n"
            f"│ 🤖 設備端回覆:         \"{ack_reply}\"\n"
            f"└─────────────────────────────────────────────────────────────\n",
            flush=True
        )

        return ChatResponse(
            reply=ack_reply,
            actions=["mode: async-queued", f"queue_size: {task_queue.get_queue_size()}"],
            timestamp=datetime.now().isoformat(),
            received_at=received_at,
            finished_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
            latency_seconds=latency,
            task_id=task_id
        )

    # 3. 第三關：同步模式 (例如 HomePod mini 需要等待文字產出並用語音唸給主人聽)
    existing_reports = {f.name: f.stat().st_mtime for f in settings.REPORTS_DIR.glob("*.html")}
    reply, actions = personal_agent.process(user_query, client=client_source, media=effective_media if effective_media else None)

    end_ts = time.perf_counter()
    finished_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    latency = round(end_ts - start_ts, 3)

    clean_reply = reply.replace("[TELEGRAM_FULL_REPORT]", "\n\n").strip()
    if client_source == "homepod":
        output_reply = sanitize_for_tts(clean_reply)
    else:
        output_reply = clean_reply

    new_reports = [
        f for f in settings.REPORTS_DIR.glob("*.html")
        if f.name not in existing_reports or f.stat().st_mtime > existing_reports.get(f.name, 0)
    ]
    report_link_html = ""
    if new_reports:
        latest_report = max(new_reports, key=lambda f: f.stat().st_mtime)
        report_url = settings.get_report_url(latest_report.name)
        portal_url = f"http://{settings.TAILSCALE_DOMAIN}:{settings.PORT}/reports"
        report_link_html = f"\n\n🌐 <b>線上報告已生成</b>：\n👉 <a href=\"{report_url}\">點此開啟報告</a> ｜ 📂 <a href=\"{portal_url}\">報告總覽中心</a>"

    # 推送至 Telegram (自動支援長篇分段與置底 Quote 卡片)
    send_formatted_telegram_reply(
        reply=clean_reply,
        user_query=user_query,
        latency=latency,
        actions=actions,
        report_link_html=report_link_html
    )

    print(
        f"\n┌─────────────────────────────────────────────────────────────\n"
        f"│ ⏱️  [Timing Benchmark] 同步請求完成 (來源: /api/chat, 裝置: {client_source})\n"
        f"│ 📥 收到 Prompt 時間:   {received_at}\n"
        f"│ 📤 agy 處理完畢時間:  {finished_at}\n"
        f"│ ⚡ 總處理耗時 (Latency): {latency:.2f} 秒\n"
        f"│ 💬 Prompt 內容:        \"{user_query}\"\n"
        f"│ 🤖 設備端回覆:         \"{output_reply[:60]}{'...' if len(output_reply) > 60 else ''}\"\n"
        f"│ 📱 Telegram 同步:     {len(clean_reply)} 字元 (1:1 鏡像對齊)\n"
        f"└─────────────────────────────────────────────────────────────\n",
        flush=True
    )

    return ChatResponse(
        reply=output_reply,
        actions=actions,
        timestamp=datetime.now().isoformat(),
        received_at=received_at,
        finished_at=finished_at,
        latency_seconds=latency
    )

@app.get("/api/voice-chat/tts")
async def voice_tts_endpoint(
    text: str,
    voice: str = "zh-TW-HsiaoChenNeural",
    _authorized: bool = Depends(verify_token)
):
    """即時文字轉類神經語音端點 (微軟 Edge-TTS MP3 串流)"""
    from tts_service import synthesize_to_bytes
    audio_bytes = await synthesize_to_bytes(text, voice=voice)
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="語音合成失敗或無有效文字")
    return Response(content=audio_bytes, media_type="audio/mpeg")

import threading as _threading

_ACTIVE_VOICE_CANCEL_EVENTS: set = set()
_VOICE_CANCEL_LOCK = _threading.Lock()


class CancelChatRequest(BaseModel):
    level: Optional[str] = None
    reason: Optional[str] = "user_cancelled"
    clear_queue: bool = False


_TURN_QUEUE = shared_turn_queue


def _on_stale_turn_cleanup(stale_snapshot: dict) -> None:
    try:
        partial = (stale_snapshot.get("reply") or "").strip()
        msg = f"{partial}\n\n[回覆逾時或連線中斷]" if partial else "[回覆逾時或大腦連線中斷]"
        memory_manager.log_interaction(
            stale_snapshot.get("query", ""),
            msg,
            actions=["interrupted_timeout"],
        )
    except Exception:
        pass


def _get_active_turn_snapshot() -> Optional[dict]:
    return _TURN_QUEUE.get_active_snapshot(on_stale=_on_stale_turn_cleanup)


def _get_pending_queue_snapshot() -> List[dict]:
    return _TURN_QUEUE.get_pending_snapshot()


@app.post("/api/voice-chat/cancel")
def cancel_voice_chat(
    payload: Optional[CancelChatRequest] = None,
    _authorized: bool = Depends(verify_token)
):
    """iOS 端一鍵停止/語音打斷專用端點：
    1. 預設僅觸發當前進行中 Turn 之 cancel_event，保留佇列中待執行項目（clear_queue=True 時一併清空）
    2. 對底層 agy acp 發送原生 `session/cancel`，於 6~15ms 內強制中止大腦思考與執行中工具
    """
    level = payload.level if payload else None
    clear_queue = bool(payload.clear_queue) if payload else False

    cancelled_turn_id = _TURN_QUEUE.cancel_active()
    cleared_count = _TURN_QUEUE.clear_pending_queue() if clear_queue else 0

    with _VOICE_CANCEL_LOCK:
        active_count = len(_ACTIVE_VOICE_CANCEL_EVENTS)
        if clear_queue or cancelled_turn_id is None:
            for ev in list(_ACTIVE_VOICE_CANCEL_EVENTS):
                ev.set()
    acp_res = brain_router.cancel_active_turns(level=level)
    print(f"[cancel_voice_chat] 🛑 收到取消請求 (turn={cancelled_turn_id}, cleared_queue={cleared_count}, active_streams={active_count}, acp_cancelled={acp_res})")
    return {
        "status": "cancelled",
        "cancelled_turn_id": cancelled_turn_id,
        "cleared_queue": cleared_count,
        "active_streams_signaled": active_count,
        "acp": acp_res
    }


@app.get("/api/voice-chat/queue")
def get_voice_chat_queue(_authorized: bool = Depends(verify_token)):
    """取得目前進行中任務與排隊佇列狀態"""
    return {
        "active_turn": _get_active_turn_snapshot(),
        "pending_queue": _get_pending_queue_snapshot(),
    }


@app.delete("/api/voice-chat/queue/{turn_id}")
@app.post("/api/voice-chat/queue/{turn_id}/cancel")
def delete_voice_chat_queue_item(
    turn_id: str,
    _authorized: bool = Depends(verify_token)
):
    """從排隊佇列移除尚未執行的訊息，或中斷指定進行中任務"""
    res = _TURN_QUEUE.remove_turn(turn_id)
    if res == "cancelling_active":
        acp_res = brain_router.cancel_active_turns()
        return {"status": res, "turn_id": turn_id, "acp": acp_res}
    if res == "removed_queued":
        return {"status": res, "turn_id": turn_id}
    raise HTTPException(status_code=404, detail="Turn not found in active or pending queue")


@app.delete("/api/voice-chat/queue")
def clear_voice_chat_pending_queue(_authorized: bool = Depends(verify_token)):
    """清空所有排隊中（尚未執行）的任務"""
    cleared = _TURN_QUEUE.clear_pending_queue()
    return {"status": "cleared", "cleared_count": cleared}


@app.post("/api/voice-chat/stream")
async def voice_chat_stream(
    payload: ChatRequest,
    _authorized: bool = Depends(verify_token)
):
    """iOS 隨身語音/Vibe Coding 專用 SSE 串流端點：
    同時推流文字增量 (text_delta)、工具進度 (status) 與純口語切句 (tts_sentence)。
    支援中途透過 /api/voice-chat/cancel 或斷開連線觸發 ACP 原生 `session/cancel`。
    """
    start_ts = time.perf_counter()
    user_query = payload.query.strip()
    client_source = payload.client or "ios-voice"
    if user_query and not str(client_source).lower().startswith(("system", "internal", "scheduler", "cron", "auto-")):
        try:
            from backlog_store import record_user_chat_activity
            record_user_chat_activity()
        except Exception:
            pass
    level = payload.level
    cancel_event = threading.Event()
    client_disconnected = threading.Event()
    worker_finished = threading.Event()
    with _VOICE_CANCEL_LOCK:
        _ACTIVE_VOICE_CANCEL_EVENTS.add(cancel_event)

    import uuid
    upload_dir = settings.BASE_DIR / "data" / "ios_uploads"
    effective_media, image_contexts = _prepare_media_and_image_contexts(payload, upload_dir=upload_dir)

    file_contexts: List[str] = []
    if payload.files:
        from share_file_parser import sanitize_filename
        upload_dir.mkdir(parents=True, exist_ok=True)
        for item in payload.files[:5]:
            b64_data = (item.get("data_base64") or "").strip() if isinstance(item, dict) else ""
            if not b64_data:
                continue
            try:
                raw_bytes = base64.b64decode(b64_data)
                safe_name = sanitize_filename(str(item.get("filename") or "upload.bin"), fallback="upload.bin")
                saved_file = upload_dir / f"ios_doc_{int(time.time())}_{uuid.uuid4().hex[:6]}_{safe_name}"
                saved_file.write_bytes(raw_bytes)
                # 僅傳遞本機檔案路徑給大腦（agy / omp），由大腦自行決定讀取方式，避免全文預覽或 PDF media 導致 token 暴衝或空回覆
                file_contexts.append(f"📎 檔案：{safe_name}（本機路徑：{saved_file.resolve()}）")
            except Exception as ex:
                print(f"[voice_chat_stream] Failed to decode uploaded file: {ex}")

    loop = asyncio.get_running_loop()
    event_queue: asyncio.Queue = asyncio.Queue()
    enable_tts = bool(getattr(payload, "enable_tts", True))
    tts_voice = payload.tts_voice or "zh-TW-HsiaoChenNeural"
    tts_rate = payload.tts_rate or "+0%"
    tts_queue: asyncio.Queue = asyncio.Queue()

    async def tts_worker():
        from tts_service import synthesize_to_base64
        while True:
            item = await tts_queue.get()
            if item is None:
                tts_queue.task_done()
                break
            seq, sentence = item
            if cancel_event.is_set() or client_disconnected.is_set():
                tts_queue.task_done()
                continue
            try:
                audio_b64 = await synthesize_to_base64(sentence, voice=tts_voice, rate=tts_rate)
                if audio_b64 and not cancel_event.is_set() and not client_disconnected.is_set():
                    await event_queue.put({
                        "type": "audio_chunk",
                        "seq": seq,
                        "sentence": sentence,
                        "audio_base64": audio_b64,
                        "format": "mp3"
                    })
            except Exception as ex:
                print(f"[tts_worker] Error synthesizing sentence {seq}: {ex}")
            finally:
                tts_queue.task_done()

    tts_task = asyncio.create_task(tts_worker()) if enable_tts else None

    if not user_query and not effective_media and not file_contexts:
        with _VOICE_CANCEL_LOCK:
            _ACTIVE_VOICE_CANCEL_EVENTS.discard(cancel_event)
        async def empty_gen():
            msg = "我沒有聽到任何內容，請再試一次。"
            yield f"data: {json.dumps({'type': 'tts_sentence', 'sentence': msg}, ensure_ascii=False)}\n\n"
            yield f"data: {json.dumps({'type': 'text_delta', 'delta': msg}, ensure_ascii=False)}\n\n"
            yield f"data: {json.dumps({'type': 'done', 'full_reply': msg, 'latency': 0.0, 'thinking_level': level or 'med', 'report_url': ''}, ensure_ascii=False)}\n\n"
        return StreamingResponse(
            empty_gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive"}
        )

    if not user_query and effective_media and not file_contexts:
        user_query = f"請幫我分析這 {len(effective_media)} 張圖片。" if len(effective_media) > 1 else "請幫我分析這張圖片"
    elif not user_query and file_contexts:
        user_query = f"請幫我解析這 {len(file_contexts)} 份檔案。" if len(file_contexts) > 1 else "請幫我解析這份檔案。"

    if file_contexts:
        user_query = f"{user_query}\n\n" + "\n\n".join(file_contexts)
    if image_contexts:
        user_query = f"{user_query}\n\n" + "\n\n".join(image_contexts)


    if user_query:
        user_query = _inject_herdr_action_citations(user_query)
        user_query = _inject_background_task_citations(user_query)
    existing_reports = {f.name: f.stat().st_mtime for f in settings.REPORTS_DIR.glob("*.html")}

    def stream_worker():
        actions = [f"client: {client_source}"]
        full_reply_parts = []
        stage_buffer: List[str] = []
        turn_result = {}
        has_browser_relay_web_action = False
        extractor = TTSSentenceExtractor()
        widget_filter = WidgetHtmlStreamFilter()
        sentence_seq = 0
        active_turn_id, is_active_now, queue_pos = _TURN_QUEUE.enqueue_or_activate(
            _clean_history_query(user_query),
            cancel_event,
            level=level,
            client=client_source,
        )

        def _flush_stage_to_thought(force_newline: bool = True) -> str:
            if not stage_buffer:
                return ""
            narration = "".join(stage_buffer)
            stage_buffer.clear()
            if not narration.strip():
                return ""
            thought_chunk = narration if (not force_newline or narration.endswith("\n")) else f"{narration}\n"
            _TURN_QUEUE.update_active(active_turn_id, thought_delta=thought_chunk)
            loop.call_soon_threadsafe(
                event_queue.put_nowait,
                {"type": "thought_delta", "delta": thought_chunk},
            )
            return narration.strip()

        try:
            if not is_active_now:
                loop.call_soon_threadsafe(
                    event_queue.put_nowait,
                    {"type": "queued", "turn_id": active_turn_id, "position": queue_pos},
                )
                activated = _TURN_QUEUE.wait_until_active_or_cancelled(active_turn_id, cancel_event)
                if not activated:
                    if enable_tts:
                        loop.call_soon_threadsafe(tts_queue.put_nowait, None)
                    loop.call_soon_threadsafe(
                        event_queue.put_nowait,
                        {"type": "cancelled", "turn_id": active_turn_id},
                    )
                    return

            gen = personal_agent.stream(
                user_query,
                client=client_source,
                media=effective_media if effective_media else None,
                level=level
            )
            while True:
                if cancel_event.is_set():
                    brain_router.cancel_active_turns(level=level)
                    break
                try:
                    ev_type, ev_data = next(gen)
                except StopIteration as stop_err:
                    turn_result = stop_err.value or {}
                    break

                if cancel_event.is_set():
                    brain_router.cancel_active_turns(level=level)
                    break

                if ev_type == "heartbeat":
                    _TURN_QUEUE.update_active(active_turn_id)
                elif ev_type == "tool_done":
                    _flush_stage_to_thought()
                    _TURN_QUEUE.update_active(active_turn_id)
                elif ev_type == "thought":
                    _TURN_QUEUE.update_active(active_turn_id, thought_delta=ev_data)
                    loop.call_soon_threadsafe(
                        event_queue.put_nowait,
                        {"type": "thought_delta", "delta": ev_data}
                    )
                elif ev_type in ("status", "tool_call"):
                    narration_summary = _flush_stage_to_thought()
                    status_text = ev_data
                    _TURN_QUEUE.update_active(active_turn_id, tool_status=status_text)
                    clean_status = sanitize_for_tts(status_text)
                    if _is_real_browser_relay_action(status_text):
                        has_browser_relay_web_action = True
                        b_card = _build_live_browser_card_snapshot()
                        if b_card:
                            b_card["status"] = "running"
                            loop.call_soon_threadsafe(
                                event_queue.put_nowait,
                                {"type": "browser_status", "browser": b_card}
                            )
                    actions.append(f"tool: {status_text[:30]}")
                    status_payload = {"type": "status", "text": status_text, "tts": clean_status}
                    if narration_summary:
                        status_payload["summary"] = narration_summary[:80]
                    loop.call_soon_threadsafe(
                        event_queue.put_nowait,
                        status_payload
                    )
                elif ev_type == "text":
                    if ev_data:
                        stage_buffer.append(ev_data)

            was_cancelled = cancel_event.is_set() or bool(turn_result.get("cancelled"))
            if was_cancelled:
                stage_buffer.clear()
                if enable_tts:
                    loop.call_soon_threadsafe(tts_queue.put_nowait, None)
                print(f"[voice_chat_stream] 🛑 本次語音請求已中途取消，略過後續 TTS 與 Telegram 推播: {user_query[:30]}")
                return

            # 僅將最後不再觸發工具呼叫的收尾輪次送入主對話氣泡與語音朗讀管線
            for delta in stage_buffer:
                full_reply_parts.append(delta)
                visible_delta = widget_filter.feed(delta)
                if visible_delta:
                    _TURN_QUEUE.update_active(active_turn_id, text_delta=visible_delta)
                    loop.call_soon_threadsafe(
                        event_queue.put_nowait,
                        {"type": "text_delta", "delta": visible_delta}
                    )
                    sentences = extractor.feed(visible_delta)
                    if not client_disconnected.is_set():
                        for sent in sentences:
                            seq = sentence_seq
                            sentence_seq += 1
                            loop.call_soon_threadsafe(
                                event_queue.put_nowait,
                                {"type": "tts_sentence", "sentence": sent, "seq": seq}
                            )
                            if enable_tts:
                                loop.call_soon_threadsafe(
                                    tts_queue.put_nowait,
                                    (seq, sent)
                                )
            stage_buffer.clear()

            # Flush 剩餘未結尾句子（若客戶端已離線則略過 TTS 合成，直接完成任務寫入歷史與 Telegram）
            rem_visible = widget_filter.flush()
            if rem_visible:
                _TURN_QUEUE.update_active(active_turn_id, text_delta=rem_visible)
                loop.call_soon_threadsafe(
                    event_queue.put_nowait,
                    {"type": "text_delta", "delta": rem_visible}
                )
                if not client_disconnected.is_set():
                    for sent in extractor.feed(rem_visible):
                        seq = sentence_seq
                        sentence_seq += 1
                        loop.call_soon_threadsafe(
                            event_queue.put_nowait,
                            {"type": "tts_sentence", "sentence": sent, "seq": seq}
                        )
                        if enable_tts:
                            loop.call_soon_threadsafe(
                                tts_queue.put_nowait,
                                (seq, sent)
                            )
            if not client_disconnected.is_set():
                for sent in extractor.flush():
                    seq = sentence_seq
                    sentence_seq += 1
                    loop.call_soon_threadsafe(
                        event_queue.put_nowait,
                        {"type": "tts_sentence", "sentence": sent, "seq": seq}
                    )
                    if enable_tts:
                        loop.call_soon_threadsafe(
                            tts_queue.put_nowait,
                            (seq, sent)
                        )

            # 通知 tts_queue 已送完所有句子，並等待 TTS 合成排隊完成（純文字模式 enable_tts=False 直接跳過不阻塞）
            if enable_tts:
                loop.call_soon_threadsafe(tts_queue.put_nowait, None)
                if not client_disconnected.is_set():
                    try:
                        fut = asyncio.run_coroutine_threadsafe(tts_queue.join(), loop)
                        fut.result(timeout=15.0)
                    except Exception as e:
                        print(f"[voice_chat_stream] TTS wait timeout: {e}")

            if cancel_event.is_set():
                print(f"[voice_chat_stream] 🛑 TTS 期間收到取消訊號，略過 Telegram 推播")
                return

            total_latency = round(time.perf_counter() - start_ts, 3)
            full_reply = "".join(full_reply_parts) or turn_result.get("clean_reply", "") or turn_result.get("response", "")
            stripped_reply, extracted_widget, extracted_image_urls = extract_rich_blocks(full_reply)
            clean_reply = stripped_reply.replace("[TELEGRAM_FULL_REPORT]", "\n\n").strip()
            new_reports = [
                f for f in settings.REPORTS_DIR.glob("*.html")
                if f.name not in existing_reports or f.stat().st_mtime > existing_reports.get(f.name, 0)
            ]
            report_url = ""
            report_link_html = ""
            if new_reports:
                latest_report = max(new_reports, key=lambda f: f.stat().st_mtime)
                report_url = settings.get_report_url(latest_report.name)
                portal_url = f"http://{settings.TAILSCALE_DOMAIN}:{settings.PORT}/reports"
                report_link_html = f"\n\n🌐 <b>線上報告已生成</b>：\n👉 <a href=\"{report_url}\">點此開啟報告</a> ｜ 📂 <a href=\"{portal_url}\">報告總覽中心</a>"

            quick_replies = turn_result.get("quick_replies") or []
            meta_payload = dict(turn_result.get("metadata") or {})
            if extracted_widget and not meta_payload.get("widget_html"):
                meta_payload["widget_html"] = extracted_widget
            if extracted_image_urls and not meta_payload.get("image_urls"):
                meta_payload["image_urls"] = extracted_image_urls
            if has_browser_relay_web_action:
                b_card = _build_live_browser_card_snapshot()
                if b_card:
                    b_card["status"] = "completed"
                    meta_payload["browser_session"] = b_card
                    if b_card.get("image_url"):
                        urls = list(meta_payload.get("image_urls") or [])
                        if b_card["image_url"] not in urls:
                            urls.append(b_card["image_url"])
                        meta_payload["image_urls"] = urls
            done_payload = {
                "type": "done",
                "full_reply": clean_reply,
                "latency": total_latency,
                "thinking_level": level or "med",
                "report_url": report_url,
                "quick_replies": quick_replies,
                "metadata": meta_payload or None,
                "turn_id": turn_result.get("turn_id"),
            }
            loop.call_soon_threadsafe(event_queue.put_nowait, done_payload)

            # App 語音/文字對話通道已關閉 Telegram 同步；若主人切至背景或斷線未讀，
            # 改發送唯一一則靜音置頂的 Home Assistant 重要通知，待回 App 讀取後自動撤回。
            with _APP_STATE_LOCK:
                app_in_foreground = bool(_APP_STATE.get("active", True))
            if client_disconnected.is_set() or not app_in_foreground:
                _notify_app_unread_reply(clean_reply)

        except Exception as e:
            print(f"[voice_chat_stream] Worker exception: {e}")
            partial = "".join(full_reply_parts).strip()
            try:
                err_msg = f"{partial}\n\n[大腦連線中斷：{e}]" if partial else f"[大腦連線中斷：{e}]"
                memory_manager.log_interaction(_clean_history_query(user_query), err_msg, actions=["interrupted_error"])
            except Exception:
                pass
            loop.call_soon_threadsafe(event_queue.put_nowait, {"type": "error", "error": str(e)})
        finally:
            _TURN_QUEUE.finish_active(active_turn_id)
            worker_finished.set()
            with _VOICE_CANCEL_LOCK:
                _ACTIVE_VOICE_CANCEL_EVENTS.discard(cancel_event)
            loop.call_soon_threadsafe(event_queue.put_nowait, None)

    threading.Thread(target=stream_worker, daemon=True).start()

    async def event_generator():
        try:
            while True:
                try:
                    item = await asyncio.wait_for(event_queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if item is None:
                    break
                yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
        finally:
            if not worker_finished.is_set() and not cancel_event.is_set():
                client_disconnected.set()
                print(f"[voice_chat_stream] 🔌 SSE 客戶端中斷連線（例如螢幕休眠），背景繼續完成任務並寫入歷史紀錄")
            with _VOICE_CANCEL_LOCK:
                _ACTIVE_VOICE_CANCEL_EVENTS.discard(cancel_event)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"
        }
    )

def _save_and_archive_upload(file: UploadFile) -> str:
    """上傳檔存暫存＋留底最後 20 個到 data/uploads/（真實錄音調參/診斷用）"""
    import os
    import shutil
    import tempfile
    import time
    from pathlib import Path

    suffix = os.path.splitext(file.filename or "")[1] or ".m4a"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        shutil.copyfileobj(file.file, tmp)
        tmp_path = tmp.name
    uploads = Path("data/uploads")
    uploads.mkdir(parents=True, exist_ok=True)
    for old in sorted(uploads.glob("*"))[:-19]:
        old.unlink(missing_ok=True)
    shutil.copyfile(tmp_path, uploads / f"{time.strftime('%H%M%S')}{suffix}")
    return tmp_path

_BG_CHAT_TASKS: set = set()

def _dispatch_chat(query: str):
    """管線用：背景執行 /api/chat 同款流程（chat() 內部自行推 Telegram）。
    強參照 set 防 Task 被 GC。"""
    task = asyncio.create_task(
        asyncio.to_thread(chat, ChatRequest(query=query, client="apple-watch"), None, True)
    )
    _BG_CHAT_TASKS.add(task)
    task.add_done_callback(_BG_CHAT_TASKS.discard)

@app.post("/v1/audio/transcriptions")
async def transcribe(
    file: UploadFile = File(...),
    language: Optional[str] = Form("zh"),
    _authorized: bool = Depends(verify_token),
):
    """語音轉錄 (OpenAI 相容)：multipart 上傳音檔 → {"text": ...}

    m4a/wav/mp3 皆可；language 為 BCP-47 前綴，預設 zh（跳過語言偵測、走繁體後處理）。
    """
    tmp_path = _save_and_archive_upload(file)
    try:
        return await asyncio.to_thread(transcribe_file, tmp_path, language)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        import os
        os.unlink(tmp_path)

@app.post("/v1/voice-pipeline")
async def voice_pipeline(
    file: UploadFile = File(...),
    language: Optional[str] = Form("zh"),
    _authorized: bool = Depends(verify_token),
):
    """語音管線（手錶專用）：上傳音檔 → 轉錄 → **伺服器端**自動接 /api/chat 推 Telegram。

    手錶只需完成這一次上傳；之後放下手腕（app 被 watchOS 掛起）不影響送出——
    chat 與 Telegram 推送全部由本服務背景完成，不再由手錶發第二次請求。
    """
    tmp_path = _save_and_archive_upload(file)
    try:
        result = await asyncio.to_thread(transcribe_file, tmp_path, language)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        import os
        os.unlink(tmp_path)
    _dispatch_chat(result["text"])
    return {**result, "chat": "queued"}

@app.get("/api/memory")
def get_memory(module: Optional[str] = None):
    """查看當前記憶內容 (可傳入 ?module=profile|preferences|homeassistant|projects|notes 查閱特定模組)"""
    if module:
        content = memory_manager.read_module(module)
        if content is None:
            raise HTTPException(status_code=404, detail=f"模組 '{module}' 不存在於 memory/ 目錄")
        return {
            "module": module,
            "content": content,
            "path": str(settings.MEMORY_DIR / f"{module}.md")
        }
    return {
        "content": memory_manager.read_memory(),
        "path": str(settings.AGENT_MD_PATH),
        "modules_dir": str(settings.MEMORY_DIR)
    }

@app.get("/api/chat/result/{task_id}")
def chat_task_result(task_id: str, _authorized: bool = Depends(verify_token)):
    """供 iOS / Watch 客戶端輪詢非同步任務的真正回覆 (status: pending | done | error)"""
    result = task_queue.get_result(task_id)
    if result is None:
        raise HTTPException(status_code=404, detail="查無此 task_id")
    return result


def _clean_history_query(raw_query: str) -> str:
    """移除 iOS/Watch/HomePod 的系統前綴規範、跨大腦交接提要與展開的檔案內文，保留使用者對話文字與精簡檔案標記"""
    q = (raw_query or "").strip()
    if q.startswith("【接續先前待決策事項（來自 Action Queue）】"):
        title_match = re.search(r"^決策標題：(.+)$", q, re.MULTILINE)
        ans_match = re.search(r"^主人已選擇 / 回覆：(.+)$", q, re.MULTILINE)
        if ans_match:
            ans_text = ans_match.group(1).strip()
            if title_match and title_match.group(1).strip():
                return f"已決策（{title_match.group(1).strip()}）：{ans_text}"
            return f"已決策：{ans_text}"

    if q.startswith("【指定派工專案：") and "】" in q:
        q = q.split("】", 1)[1].lstrip()

    prefix_markers = (
        "[來源管道:",
        "[跨大腦記憶交接提要",
        "【語音輸出嚴格規範】",
        "【回覆長度約束",
        "【指定派工專案：",
    )
    if any(marker in q for marker in prefix_markers):
        parts = q.split("\n\n")
        while len(parts) > 1 and any(marker in parts[0] for marker in prefix_markers):
            parts.pop(0)
        q = "\n\n".join(parts).strip()
        if q.startswith("【指定派工專案：") and "】" in q:
            q = q.split("】", 1)[1].lstrip()

    # 若包含由上傳檔案或圖片展開的「📎 檔案：...」或「🖼️ 圖片：...」，僅保留精簡標籤
    for marker_prefix, short_icon in (("📎 檔案：", "📎"), ("🖼️ 圖片：", "🖼️")):
        if marker_prefix not in q:
            continue
        idx = q.find(f"\n\n{marker_prefix}")
        if idx != -1:
            user_part = q[:idx].strip()
            tagged_part = q[idx + 2:]
        elif q.startswith(marker_prefix):
            user_part = ""
            tagged_part = q
        else:
            user_part = q
            tagged_part = ""

        if tagged_part:
            names = re.findall(rf"{re.escape(marker_prefix)}([^\n（(]+)", tagged_part)
            cleaned_tags = [f"{short_icon} {name.strip()}" for name in names if name.strip()]
            if cleaned_tags:
                tags_block = "\n".join(cleaned_tags)
                q = f"{user_part}\n\n{tags_block}".strip() if user_part else tags_block
            else:
                q = user_part
    for marker in ("\n\n【系統自動補齊派工任務完整脈絡】", "\n\n【系統自動補齊背景任務完整脈絡】"):
        if marker in q:
            q = q.split(marker, 1)[0].strip()

    return q

def _infer_history_source(raw_query: str, actions: Optional[List[str]] = None) -> str:
    if raw_query.startswith("[系統排程] ") or any(
        str(a).startswith("memory_distill") for a in (actions or [])
    ):
        return "memory_distill"
    if raw_query.startswith(("[背景任務 · ", "[系統內部事件")) or any(
        str(a).startswith(("task_report", "task_manager", "herdr_coordinator")) for a in (actions or [])
    ):
        return "background_report"
    if "[來源管道: iOS" in raw_query:
        return "ios"
    if "[來源管道: Apple Watch" in raw_query:
        return "watch"
    if "[來源管道: HomePod" in raw_query:
        return "homepod"
    return "telegram"


@app.get("/api/history")
def chat_history(
    limit: int = 40,
    since: Optional[str] = None,
    before: Optional[str] = None,
    _authorized: bool = Depends(verify_token),
):
    """回傳統一時間軸對話紀錄（SQLite history.db，支援 since/before 增量與分頁拉取）"""
    from history_store import get_history_store

    limit = max(1, min(limit, 200))
    store = get_history_store()
    last_read_id = store.get_last_read_turn_id(channel="ios")
    unread_count = store.count_unread_turns(channel="ios")
    raw_items = store.get_history(limit=limit, since=since, before=before)
    entries = []
    for item in raw_items:
        raw_q = item.get("query", "") or ""
        clean_q = "" if raw_q.startswith(("[背景任務 · ", "[系統排程] ", "[系統內部事件")) else _clean_history_query(raw_q)
        meta_obj = item.get("metadata")
        qr_list = (meta_obj.get("quick_replies") if isinstance(meta_obj, dict) else None) or item.get("quick_replies") or []
        item_id = item.get("id")
        reply_text = item.get("reply", "") or ""
        is_unread = bool(isinstance(item_id, int) and item_id > last_read_id and bool(reply_text.strip()))
        entries.append({
            "id": item_id,
            "turn_id": item_id,
            "timestamp": item.get("timestamp", ""),
            "query": clean_q,
            "reply": reply_text,
            "is_unread": is_unread,
            "source": item.get("source") or _infer_history_source(raw_q, item.get("actions")),
            "actions": item.get("actions", []),
            "metadata": meta_obj,
            "images": item.get("images", []),
            "quick_replies": qr_list,
        })
    return {
        "history": entries,
        "last_read_turn_id": last_read_id,
        "unread_count": unread_count,
        "active_turn": _get_active_turn_snapshot(),
        "pending_queue": _get_pending_queue_snapshot(),
    }


@app.post("/api/history/mark-read")
def mark_history_read(
    payload: Optional[HistoryMarkReadRequest] = None,
    _authorized: bool = Depends(verify_token),
):
    """推進 iOS App 已讀遊標（單調遞增），使已檢視的未讀訊息不再重複提醒。"""
    from history_store import get_history_store

    store = get_history_store()
    channel = (payload.channel if payload else "ios") or "ios"
    target_id = payload.max_turn_id if payload else None
    new_cursor = store.set_last_read_turn_id(turn_id=target_id, channel=channel)
    remaining_unread = store.count_unread_turns(channel=channel)
    return {
        "status": "ok",
        "last_read_turn_id": new_cursor,
        "unread_count": remaining_unread,
    }


@app.get("/api/history/search")
def search_chat_history(
    q: str = "",
    role: str = "all",
    limit: int = 50,
    _authorized: bool = Depends(verify_token),
):
    """全文搜尋對話紀錄（SQLite FTS5，同時搜尋提問與助理回覆，由新到舊回傳）"""
    from history_store import get_history_store

    terms = [t.strip().lower() for t in (q or "").split() if t.strip()]
    if not terms:
        return {"results": [], "total": 0}

    role_norm = (role or "all").strip().lower()
    if role_norm not in ("all", "user", "assistant"):
        role_norm = "all"
    limit = max(1, min(limit, 100))

    hits = get_history_store().search(q=q, role=role_norm, limit=limit)
    results = []
    for item in hits:
        raw_q = item.get("query", "") or ""
        clean_q = "" if raw_q.startswith("[背景任務 · ") else _clean_history_query(raw_q)
        results.append({
            "timestamp": item.get("timestamp", ""),
            "query": clean_q,
            "reply": item.get("reply", "") or "",
            "matched_in": item.get("matched_in", "assistant"),
            "source": item.get("source") or _infer_history_source(raw_q, item.get("actions")),
        })

    return {"results": results, "total": len(results)}


@app.get("/api/history/images/{filename}")
def get_history_image(
    filename: str,
    _authorized: bool = Depends(verify_token),
):
    """安全讀取伺服器保存的壓縮歷史對話圖片"""
    safe_name = os.path.basename(filename)
    if not safe_name or safe_name != filename or ".." in safe_name:
        raise HTTPException(status_code=400, detail="Invalid filename")
    img_dir = (settings.DATA_DIR / "history_images").resolve()
    img_path = (img_dir / safe_name).resolve()
    if img_path.parent != img_dir or not img_path.exists():
        raise HTTPException(status_code=404, detail="Image not found")
    return FileResponse(str(img_path), media_type="image/jpeg")


def _get_browser_relay_client(port: Optional[int] = None):
    import sys
    from pathlib import Path
    scripts_dir = str((settings.BASE_DIR / "skills" / "browser-relay" / "scripts").resolve())
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import browser_relay
    if port == browser_relay.PATROL_CDP_PORT:
        return browser_relay.ChromeAssistantClient.for_patrol()
    if port:
        return browser_relay.ChromeAssistantClient(port=int(port))
    return browser_relay.ChromeAssistantClient()


def _parse_browser_session_id(session_id: Optional[str], port: Optional[int] = None, target_id: Optional[str] = None) -> tuple[int, Optional[str]]:
    eff_port = int(port) if port else 9223
    eff_target = (target_id or "").strip() or None
    raw = (session_id or "").strip()
    if raw:
        if ":" in raw:
            p_part, t_part = raw.split(":", 1)
            if p_part.isdigit():
                eff_port = int(p_part)
            if t_part.strip():
                eff_target = t_part.strip()
        elif not eff_target:
            eff_target = raw
    return eff_port, eff_target


def _is_real_browser_relay_action(status_text: str) -> bool:
    """僅在真實執行 browser-relay 網頁操作（open/click/type/select/batch/screenshot 等）時觸發氣泡卡片，排除 grep/讀檔/規格討論"""
    raw = (status_text or "").strip()
    if not raw:
        return False
    non_browser_prefixes = (
        "📖 正在讀取檔案",
        "📁 正在編輯檔案",
        "🔍 正在搜尋檔案",
        "🔍 正在檢索代碼",
        "🔍 正在搜尋網路",
        "📦 正在執行 Git",
        "⚙️ 正在啟動背景監控任務",
        "📅 正在",
        "🛒 正在",
        "💬 正在",
        "📊 正在",
        "✉️ 正在",
    )
    if raw.startswith(non_browser_prefixes):
        return False
    relay_status_markers = (
        "🌐 正在開啟餐廳訂位頁面",
        "🌐 正在開啟目標網頁",
        "📋 正在掃描網頁可互動欄位",
        "⚡ 正在流水線填寫資料",
        "🖱️ 正在點擊網頁元素",
        "⌨️ 正在輸入表單資料",
        "🌐 正在操控瀏覽器",
    )
    if any(m in raw for m in relay_status_markers):
        return True
    lower = raw.lower()
    if "browser_relay.py" in lower:
        if any(bad in lower for bad in ("grep", "rg ", "pytest", "git ", "cat ", "head ", "tail ", "sed ", "awk ")):
            return False
        web_ops = (" open ", " read ", " inspect", " click", " type ", " select", " batch", " bypass", " eval ", " screenshot", " focus", " takeover", " navigate")
        padded = f" {lower} "
        return any(op in padded for op in web_ops)
    return False


def _list_browser_sessions(include_thumbnails: bool = True) -> List[dict]:
    try:
        import sys
        scripts_dir = str((settings.BASE_DIR / "skills" / "browser-relay" / "scripts").resolve())
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import browser_relay
        sessions = browser_relay.ChromeAssistantClient.discover_active_sessions(include_thumbnails=include_thumbnails)
        return [s for s in sessions if int(s.get("port") or 9223) == 9223 and s.get("instance") != "patrol"]
    except Exception:
        return []


def _build_live_browser_card_snapshot() -> Optional[dict]:
    import tempfile
    from pathlib import Path
    status_path = Path(tempfile.gettempdir()) / "chrome_assistant_live_status.json"
    if status_path.exists():
        try:
            data = json.loads(status_path.read_text(encoding="utf-8"))
            if (
                isinstance(data, dict)
                and int(data.get("port") or 9223) == 9223
                and data.get("instance") != "patrol"
                and data.get("url")
                and str(data.get("url")).startswith(("http://", "https://"))
            ):
                return data
        except Exception:
            pass
    sessions = _list_browser_sessions(include_thumbnails=True)
    if sessions:
        first = dict(sessions[0])
        first["status"] = "active"
        return first
    return None


def _match_task_browser_session(task: dict, sessions: List[dict]) -> Optional[dict]:
    if not sessions:
        return None
    meta = task.get("metadata") if isinstance(task.get("metadata"), dict) else {}
    explicit_sid = str(task.get("browser_session_id") or meta.get("browser_session_id") or "").strip()
    explicit_tid = str(task.get("browser_tab_id") or meta.get("browser_tab_id") or "").strip()
    if explicit_sid:
        for s in sessions:
            if s.get("session_id") == explicit_sid:
                return s
    if explicit_tid:
        for s in sessions:
            if s.get("target_id") == explicit_tid:
                return s

    combined = f"{task.get('name', '')} {task.get('script', '')} {task.get('last_stage', '')}".lower()
    domain_hints = {
        "shopee": ("shopee.tw", "seller.shopee"),
        "蝦皮": ("shopee.tw", "seller.shopee"),
        "coupang": ("coupang.com",),
        "酷澎": ("coupang.com",),
        "momo": ("momoshop.com.tw",),
        "inline": ("inline.app",),
        "opentable": ("opentable.com",),
        "tixcraft": ("tixcraft.com",),
        "拓元": ("tixcraft.com",),
        "kktix": ("kktix.com", "kktix.cc"),
    }
    for kw, domains in domain_hints.items():
        if kw in combined:
            for s in sessions:
                u = str(s.get("url") or "").lower()
                if any(d in u for d in domains):
                    return s

    is_patrol_task = any(k in combined for k in ("patrol", "tracker", "monitor", "巡檢", "監控", "蝦皮", "酷澎", "momo"))
    if is_patrol_task:
        for s in sessions:
            if s.get("port") == 9227:
                return s
    if any(k in combined for k in ("browser", "relay", "訂位", "搶票", "上架")):
        return sessions[0]
    return None


class BrowserInputDispatchRequest(BaseModel):
    session_id: Optional[str] = None
    port: Optional[int] = None
    target_id: Optional[str] = None
    kind: str = "click"
    x: Optional[float] = None
    y: Optional[float] = None
    delta_x: float = 0.0
    delta_y: float = 0.0
    text: Optional[str] = None
    key: Optional[str] = None
    hold_ms: int = 50
    click_count: int = 1
    button: str = "left"


class BrowserTakeoverRequest(BaseModel):
    session_id: Optional[str] = None
    port: Optional[int] = None
    target_id: Optional[str] = None
    reason: str = "iOS 端人工接手操作"
    container_width: Optional[float] = None
    container_height: Optional[float] = None
    aspect_ratio: Optional[float] = None
class BrowserCloseSessionRequest(BaseModel):
    session_id: Optional[str] = None
    port: Optional[int] = None
    target_id: Optional[str] = None


class BrowserOpenSessionRequest(BaseModel):
    url: Optional[str] = "https://www.google.com"
    background: bool = True


class BrowserNavigateRequest(BaseModel):
    session_id: Optional[str] = None
    port: Optional[int] = None
    target_id: Optional[str] = None
    action: str
    url: Optional[str] = None


@app.get("/api/browser/sessions")
async def list_browser_sessions(
    include_thumbnails: bool = True,
    _authorized: bool = Depends(verify_token),
):
    """僅盤點互動實例 (9223) 的有效 http(s) 分頁（過濾空白頁與系統頁，完全不顯示 9227 背景巡檢實例）"""
    sessions = await asyncio.to_thread(_list_browser_sessions, include_thumbnails)
    return {
        "sessions": sessions,
        "count": len(sessions),
    }


@app.post("/api/browser/sessions/close")
async def close_browser_session(
    payload: BrowserCloseSessionRequest,
    _authorized: bool = Depends(verify_token),
):
    """直接關閉互動實例 (9223) 分頁；拒絕關閉 9227，無分頁時自動補建背景 about:blank 保活"""
    eff_port, eff_target = _parse_browser_session_id(payload.session_id, payload.port, payload.target_id)
    if eff_port != 9223:
        raise HTTPException(status_code=403, detail="僅允許關閉互動瀏覽器實例 (9223) 分頁，禁止關閉 9227 背景巡檢實例")
    if not eff_target:
        raise HTTPException(status_code=400, detail="必須提供有效的 session_id 或 target_id")
    client = _get_browser_relay_client(9223)
    try:
        return await asyncio.to_thread(client.close_session_tab, eff_target)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"關閉分頁失敗: {exc}")


@app.post("/api/browser/sessions/open")
async def open_browser_session(
    payload: Optional[BrowserOpenSessionRequest] = None,
    _authorized: bool = Depends(verify_token),
):
    """在互動實例 (9223) 開啟新瀏覽器分頁（預設開啟 Google）"""
    req = payload or BrowserOpenSessionRequest()
    client = _get_browser_relay_client(9223)
    try:
        session = await asyncio.to_thread(
            client.open_session_tab,
            url=req.url or "https://www.google.com",
            background=req.background,
        )
        return {"ok": True, "session": session}
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"開啟新分頁失敗: {exc}")


@app.post("/api/browser/navigate")
async def navigate_browser_session(
    payload: BrowserNavigateRequest,
    _authorized: bool = Depends(verify_token),
):
    """操控互動實例 (9223) 分頁導覽：back | forward | reload | goto"""
    eff_port, eff_target = _parse_browser_session_id(payload.session_id, payload.port, payload.target_id)
    if eff_port != 9223:
        raise HTTPException(status_code=403, detail="僅允許操控互動瀏覽器實例 (9223) 導覽")
    client = _get_browser_relay_client(9223)
    try:
        return await asyncio.to_thread(
            client.navigate_tab,
            action=payload.action,
            tab=eff_target,
            url=payload.url,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"網頁導覽失敗: {exc}")


@app.get("/api/browser/thumbnails/{filename}")
def get_browser_thumbnail(
    filename: str,
    _authorized: bool = Depends(verify_token),
):
    """安全讀取 browser-relay 擷取之 JPEG 60% 輕量縮圖"""
    import tempfile
    from pathlib import Path
    safe_name = os.path.basename(filename)
    if not safe_name or safe_name != filename or ".." in safe_name:
        raise HTTPException(status_code=400, detail="Invalid filename")
    thumb_dir = (Path(tempfile.gettempdir()) / "chrome_relay_thumbs").resolve()
    thumb_path = (thumb_dir / safe_name).resolve()
    if thumb_path.parent != thumb_dir or not thumb_path.exists():
        raise HTTPException(status_code=404, detail="Thumbnail not found")
    return FileResponse(str(thumb_path), media_type="image/jpeg")


@app.get("/api/browser/screencast/frame")
async def get_browser_screencast_frame(
    session_id: Optional[str] = None,
    port: Optional[int] = None,
    target_id: Optional[str] = None,
    quality: int = 60,
    max_width: int = 1024,
    max_height: int = 2400,
    _authorized: bool = Depends(verify_token),
):
    """啟動 CDP Page.startScreencast 擷取並回傳最新壓縮畫格與實際 Viewport 寬高（支援直立高解析度）"""
    eff_port, eff_target = _parse_browser_session_id(session_id, port, target_id)
    client = _get_browser_relay_client(eff_port)
    try:
        return await asyncio.to_thread(
            client.capture_screencast_frame,
            tab=eff_target,
            quality=quality,
            max_width=max_width,
            max_height=max_height,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"瀏覽器畫面擷取失敗: {exc}")
@app.post("/api/browser/screencast/stop")
async def stop_browser_screencast(
    payload: Optional[BrowserTakeoverRequest] = None,
    _authorized: bool = Depends(verify_token),
):
    """停止目標分頁的 CDP Page.startScreencast 串流"""
    eff_port, eff_target = _parse_browser_session_id(
        payload.session_id if payload else None,
        payload.port if payload else None,
        payload.target_id if payload else None,
    )
    client = _get_browser_relay_client(eff_port)
    try:
        return await asyncio.to_thread(client.stop_screencast, tab=eff_target)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"停止串流失敗: {exc}")


@app.post("/api/browser/input")
async def dispatch_browser_input(
    payload: BrowserInputDispatchRequest,
    _authorized: bool = Depends(verify_token),
):
    """接收 0.0~1.0 相對比例座標或文字/按鍵指令，換算 Viewport 像素後注入 Chrome 分頁"""
    eff_port, eff_target = _parse_browser_session_id(payload.session_id, payload.port, payload.target_id)
    client = _get_browser_relay_client(eff_port)
    try:
        return await asyncio.to_thread(
            client.inject_relative_input,
            tab=eff_target,
            kind=payload.kind,
            x=payload.x,
            y=payload.y,
            delta_x=payload.delta_x,
            delta_y=payload.delta_y,
            text=payload.text,
            key=payload.key,
            hold_ms=payload.hold_ms,
            click_count=payload.click_count,
            button=payload.button,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"操作注入失敗: {exc}")


@app.post("/api/browser/takeover")
async def pause_browser_for_takeover(
    payload: BrowserTakeoverRequest,
    _authorized: bool = Depends(verify_token),
):
    """進入人工接手模式：暫停背景自動化步驟、聚焦目標分頁並依手機容器比例套用 1024px 桌面直向 Viewport"""
    eff_port, eff_target = _parse_browser_session_id(payload.session_id, payload.port, payload.target_id)
    client = _get_browser_relay_client(eff_port)
    st = await asyncio.to_thread(
        client.pause_for_takeover,
        tab=eff_target,
        reason=payload.reason,
        container_width=payload.container_width,
        container_height=payload.container_height,
        aspect_ratio=payload.aspect_ratio,
    )
    return {"ok": True, "takeover": st}


@app.post("/api/browser/resume")
async def resume_browser_from_takeover(
    payload: Optional[BrowserTakeoverRequest] = None,
    _authorized: bool = Depends(verify_token),
):
    """結束人工接手並交還控制權給助理，清除 Viewport 覆寫、停止 Screencast 並恢復背景腳本（保留新分頁）"""
    eff_port, eff_target = _parse_browser_session_id(
        payload.session_id if payload else None,
        payload.port if payload else None,
        payload.target_id if payload else None,
    )
    client = _get_browser_relay_client(eff_port)
    st = await asyncio.to_thread(client.resume_from_takeover, True, tab=eff_target)
    return {"ok": True, "takeover": st}

@app.post("/api/memory/sync-now")
async def trigger_memory_sync():
    """手動觸發記憶庫審查、Git 歸檔與 Telegram 推播"""
    loop = asyncio.get_running_loop()
    result = await loop.run_in_executor(None, sync_and_commit_memory, False)
    return result


class InternalMemorySyncRequest(BaseModel):
    summary: str
    source: str = "herdr-coordinator"
    report_to_user: bool = False
    task_name: Optional[str] = None
    task_status: Optional[str] = None
    exit_code: Optional[int] = None


class InternalBrainEventRequest(BaseModel):
    event_type: str = "task_summary"  # "herdr_review" | "herdr_question" | "task_summary"
    source: str = "system"
    title: str = ""
    task_prompt: str = ""
    criteria: str = ""
    worker_output: str = ""
    question: str = ""
    workspace: str = ""
    agent_name: str = ""
    context_summary: str = ""
    git_evidence: str = ""
    tool_calls: List[str] = []
    retries_used: int = 0
    max_retries: int = 3
    task_status: str = "ok"
    exit_code: Optional[int] = None
    log_to_chat_history: bool = True
    report_to_chat: bool = False
    notify_app: bool = False
    timeout_sec: float = 600.0

def _parse_brain_review_json(raw_text: str, fallback_summary: str) -> dict:
    text = (raw_text or "").strip()
    m = re.search(r"\{[\s\S]*\}", text)
    if m:
        try:
            parsed = json.loads(m.group(0))
            if isinstance(parsed, dict):
                verdict = str(parsed.get("verdict", "PASS")).strip().upper()
                if verdict not in {"PASS", "REJECT"}:
                    verdict = "PASS"
                summary = str(parsed.get("summary") or "").strip() or fallback_summary
                feedback = str(parsed.get("feedback") or "").strip()
                return {"verdict": verdict, "summary": summary, "feedback": feedback}
        except Exception:
            pass
    return {"verdict": "PASS", "summary": text[:600] or fallback_summary, "feedback": ""}



def _parse_brain_question_json(raw_text: str, fallback_question: str) -> dict:
    text = (raw_text or "").strip()
    fallback = {
        "auto_answer": "",
        "summary": "",
        "formatted_question": (fallback_question or "").strip(),
        "options": [],
        "question_items": [],
    }
    m = re.search(r"\{[\s\S]*\}", text)
    if not m:
        if text:
            fallback["formatted_question"] = text[:600]
        return fallback
    try:
        parsed = json.loads(m.group(0))
        if not isinstance(parsed, dict):
            return fallback
        auto_answer = str(parsed.get("auto_answer") or "").strip()
        summary = str(parsed.get("summary") or "").strip()
        question = str(parsed.get("question") or "").strip()
        formatted_question = str(parsed.get("formatted_question") or "").strip()
        if not formatted_question:
            if summary and question:
                formatted_question = f"【背景】{summary}\n{question}"
            else:
                formatted_question = question or summary or fallback["formatted_question"]
        raw_opts = parsed.get("options")
        options = (
            [str(o).strip()[:100] for o in raw_opts if str(o).strip()][:6]
            if isinstance(raw_opts, list)
            else []
        )
        raw_items = parsed.get("question_items")
        question_items: list[dict] = []
        if isinstance(raw_items, list):
            for idx, qi in enumerate(raw_items, 1):
                if not isinstance(qi, dict):
                    continue
                qi_title = str(qi.get("title") or qi.get("question") or "").strip()[:120]
                qi_opts = [
                    str(o).strip()[:120]
                    for o in (qi.get("options") or [])
                    if str(o).strip()
                ][:6]
                if qi_title and qi_opts:
                    qi_id = str(qi.get("id") or f"Q{idx}").strip() or f"Q{idx}"
                    question_items.append({"id": qi_id, "title": qi_title, "options": qi_opts})
        return {
            "auto_answer": auto_answer,
            "summary": summary,
            "formatted_question": formatted_question,
            "options": options,
            "question_items": question_items,
        }
    except Exception:
        return fallback

def _execute_brain_event_sync(payload: InternalBrainEventRequest) -> dict:
    """透過 _TURN_QUEUE 排隊喚醒當前活躍主大腦（brain_router），帶著完整對話上下文進行有狀態審核或背景結果統整。"""
    event_type = (payload.event_type or "task_summary").strip().lower()
    title = (payload.title or payload.source or "背景任務").strip()
    queue_label = f"[背景任務 · {title}]"
    cancel_ev = _threading.Event()
    turn_id, is_active_now, _ = _TURN_QUEUE.enqueue_or_activate(
        queue_label,
        cancel_ev,
        level="med",
        client="system-event",
    )

    try:
        if not is_active_now:
            activated = _TURN_QUEUE.wait_until_active_or_cancelled(turn_id, cancel_ev)
            if not activated:
                return {"status": "cancelled", "handled_by_brain": False, "reason": "cancelled"}

        if event_type == "herdr_review":
            criteria_text = (payload.criteria or "").strip() or "確認核心需求已完成、無未修復錯誤且有實際驗證結果。"
            tools_text = ", ".join((payload.tool_calls or [])[-12:]) or "無紀錄"
            prompt = (
                f"[系統內部事件 · Herdr 派工完工驗收（來源：{payload.source}，目前重修次數：{payload.retries_used}/{payload.max_retries}）]\n"
                "你是主對話大腦，請結合我們先前的任務脈絡與以下工人實際交付證據，進行務實品管驗收（勿呼叫任何工具，若核心需求已達成且驗證通過即判 PASS，勿吹毛求疵）：\n\n"
                f"【任務對象】{title}\n"
                f"【原始交辦需求】\n{(payload.task_prompt or '')[:1500]}\n\n"
                f"【驗收標準】\n{criteria_text[:600]}\n\n"
                f"【工人呼叫工具】{tools_text}\n\n"
                f"【工人回報內容】\n{(payload.worker_output or '')[:2200]}\n\n"
                + (f"【Git 變更證據】\n{payload.git_evidence[:1000]}\n\n" if payload.git_evidence else "")
                + "請嚴格輸出合法 JSON（不要加 markdown 圍欄），summary 必須為繁體中文精簡條列摘要（<= 280 字）：\n"
                '{"verdict": "PASS" 或 "REJECT", '
                '"summary": "✅ 完成項目\n- 重點 1（25字內）\n- 重點 2（25字內）\n🧪 驗證結果\n- 驗證結論（25字內）", '
                '"feedback": "若判 REJECT 請寫具體可執行的修改指示；若 PASS 請留空字串"}'
            )
            raw_reply, actions, _, _ = brain_router.send_query(prompt, level="med", record_history=False)
            review_res = _parse_brain_review_json(raw_reply, (payload.worker_output or "任務已完成。")[:300])
            return {
                "status": "ok",
                "handled_by_brain": True,
                "engine": brain_router.active_engine_id,
                **review_res,
            }


        if event_type == "herdr_question":
            raw_q = (payload.question or payload.worker_output or "").strip()
            ws_label = (payload.workspace or title).strip()
            agent_label = (payload.agent_name or payload.source or "").strip()
            prompt = (
                f"[系統內部事件 · Herdr 工人中途提問裁決（來源：{payload.source}）]\n"
                "你是主對話大腦督工，背景開發工人（Herdr Worker）在執行任務中途停下來等待回覆。請勿呼叫任何工具，結合我們先前的對話記憶與專案脈絡進行裁決：\n\n"
                f"【專案/工作區】{ws_label}\n"
                f"【工人識別】{agent_label}\n"
                f"【任務標題】{title}\n"
                + (f"【原始交辦需求】\n{(payload.task_prompt or '')[:1500]}\n\n" if payload.task_prompt else "")
                + (f"【執行上下文】\n{payload.context_summary[:1000]}\n\n" if payload.context_summary else "")
                + f"【工人提問內容】\n{raw_q[:2200]}\n\n"
                "【裁決邊界規範（務必嚴格遵守）】\n"
                "1. 工程問題自動代答：凡屬 API 欄位、檔案路徑、型別、前後端對接契約、檔案修改確認、執行測試/編譯/重啟，或技術實作選型等工程問題，請結合完整上下文直接於 `auto_answer` 填入具體可執行的答覆，立即解鎖工人。\n"
                "2. 主人拍板升級請示：僅當涉及產品介面偏好、業務邏輯重大取捨，或高風險不可逆決策需由主人拍板時，才將 `auto_answer` 留空字串 `\"\"`，並產出精簡繁體中文條列 `summary`、`question`、`options`、`question_items` 供 Action Queue 請示主人。\n\n"
                "請嚴格輸出合法 JSON（不要加 markdown 圍欄）：\n"
                '{"auto_answer": "若可由工程裁決直接回覆則填寫具體指令；需請示主人則留空字串", '
                '"summary": "- 進度與問題重點1（20字內）\\n- 重點2（20字內）", '
                '"question": "- 核心請示問題（80字內）", '
                '"options": ["選項 1：具體動作（25字內）", "選項 2：具體動作（25字內）"], '
                '"question_items": [{"id": "Q1", "title": "Q1: 題目標題（25字內）", "options": ["選項 1: 簡明選項（30字內）", "選項 2: 簡明選項（30字內）"]}]}'
            )
            raw_reply, _, _, _ = brain_router.send_query(prompt, level="med", record_history=False)
            q_res = _parse_brain_question_json(raw_reply, raw_q)
            return {
                "status": "ok",
                "handled_by_brain": True,
                "engine": brain_router.active_engine_id,
                **q_res,
            }
        # task_summary: 背景長任務完成後的結果判讀與統整
        is_error = (payload.task_status or "ok").strip().lower() == "error" or (payload.exit_code not in (0, None))
        report_to_chat = bool(payload.report_to_chat)
        if report_to_chat:
            prompt = (
                f"[系統內部事件 · 背景派工完工主動彙報（來源：{payload.source}）]\n"
                "你是主對話大腦，請勿呼叫任何工具。請結合我們先前的任務脈絡與以下背景派工驗收結果，"
                "以自然流暢的繁體中文結構化條列（直接向主人主動彙報重點、完成項目與驗證結果，語氣親切精煉，適合閱讀與語音聆聽，2~5 點）：\n\n"
                f"【任務名稱】{title}\n"
                f"【客觀狀態】{payload.task_status} (exit_code={payload.exit_code})\n"
                + (f"【原始交辦需求】\n{payload.task_prompt[:800]}\n\n" if payload.task_prompt else "")
                + f"【驗收與執行摘要】\n{(payload.worker_output or '任務已完成。')[:2200]}"
            )
            query_level = "med"
        else:
            prompt = (
                f"[系統內部事件 · 背景作業執行完畢回報（來源：{payload.source}）]\n"
                "請勿呼叫任何工具。請結合對話上下文與以下執行紀錄，以繁體中文精簡條列（2~4 點，<= 260 字）統整此背景作業做了什麼、最終是否成功、關鍵數據或異常原因，方便主人隨時追問：\n\n"
                f"【作業名稱】{title}\n"
                f"【客觀狀態】{payload.task_status} (exit_code={payload.exit_code})\n"
                + (f"【任務目標】{payload.task_prompt[:600]}\n" if payload.task_prompt else "")
                + f"【執行輸出與檢核摘要】\n{(payload.worker_output or '無輸出')[:2000]}"
            )
            query_level = "low"
        raw_reply, actions, _, _ = brain_router.send_query(prompt, level=query_level, record_history=False)
        summary_text = (raw_reply or payload.worker_output or f"背景作業「{title}」已結束。").strip()
        if payload.log_to_chat_history:
            try:
                history_query = "" if report_to_chat else queue_label
                if report_to_chat:
                    history_meta = {"proactive_report": True}
                else:
                    history_meta = {
                        "task_name": title,
                        "task_status": "error" if is_error else "ok",
                        "exit_code": payload.exit_code if payload.exit_code is not None else (1 if is_error else 0),
                    }
                report_action = f"proactive_chat_report ({payload.source})" if report_to_chat else f"task_report ({payload.source})"
                memory_manager.log_interaction(
                    history_query,
                    summary_text,
                    actions=list(actions or []) + [report_action],
                    metadata=history_meta,
                )
            except Exception as log_ex:
                print(f"[BrainEvent] ⚠️ 寫入 history.jsonl 失敗: {log_ex}")
        if payload.notify_app or report_to_chat:
            icon = "⚠️" if is_error else ("🎉" if report_to_chat else "📋")
            notify_title = f"{icon} {title} 完工彙報" if report_to_chat else f"{icon} {title} 結果統整"
            _notify_app_unread_reply(summary_text, title=notify_title)
        return {
            "status": "ok",
            "handled_by_brain": True,
            "engine": brain_router.active_engine_id,
            "summary": summary_text,
        }
    except Exception as ex:
        print(f"[BrainEvent] ⚠️ 主大腦處理系統事件異常: {ex}")
        return {"status": "error", "handled_by_brain": False, "reason": str(ex)}
    finally:
        _TURN_QUEUE.finish_active(turn_id)


@app.post("/api/internal/brain-event")
async def internal_brain_event(
    payload: InternalBrainEventRequest,
    _authorized: bool = Depends(verify_token),
):
    """統一背景回呼端點：透過 TurnQueue 排隊喚醒主對話大腦，進行有狀態驗收打回或背景結果統整。"""
    loop = asyncio.get_running_loop()
    timeout_val = max(5.0, min(float(payload.timeout_sec or 600.0), 900.0))
    try:
        return await asyncio.wait_for(
            loop.run_in_executor(None, _execute_brain_event_sync, payload),
            timeout=timeout_val,
        )
    except asyncio.TimeoutError:
        return {"status": "timeout", "handled_by_brain": False, "reason": "brain_event_timeout"}


@app.post("/api/internal/memory-sync")
async def internal_memory_sync(
    payload: InternalMemorySyncRequest,
    _authorized: bool = Depends(verify_token),
):
    """背景任務完工後，趁主大腦閒置時靜默注入摘要（或由大腦整理後寫入純助理回報）；忙碌則入列"""
    summary = (payload.summary or "").strip()
    if not summary:
        return {"status": "ignored", "synced": False, "reason": "empty_summary"}

    task_meta = {
        k: v
        for k, v in {
            "task_name": payload.task_name,
            "task_status": payload.task_status,
            "exit_code": payload.exit_code,
        }.items()
        if v is not None
    } or None

    loop = asyncio.get_running_loop()
    ok, reason = await loop.run_in_executor(
        None,
        try_inject_memory_sync,
        summary,
        payload.source,
        payload.report_to_user,
        task_meta,
    )
    if ok:
        return {"status": "ok", "synced": True}
    if reason in ("brain_busy", "worker_not_ready"):
        q_len = enqueue_memory_sync(
            summary,
            payload.source,
            report_to_user=payload.report_to_user,
            metadata=task_meta,
        )
        return {"status": "queued", "synced": False, "reason": reason, "queued_count": q_len}
    return {"status": "skipped", "synced": False, "reason": reason}

class SharedFileItem(BaseModel):
    filename: str
    mime_type: Optional[str] = None
    data_base64: str


class SharePayload(BaseModel):
    prompt: str = "幫我快速摘要重點"
    url: Optional[str] = None
    text: Optional[str] = None
    title: Optional[str] = None
    images_base64: Optional[List[str]] = None
    files: Optional[List[SharedFileItem]] = None


def _process_share_payload_sync(
    prompt: str,
    url: str,
    text: str,
    title: str,
    media: Optional[List[dict]] = None,
    file_contexts: Optional[List[str]] = None,
) -> None:
    """背景處理 iOS Share Extension 傳來的網址、文字、圖片或文件，完畢後寫入對話紀錄並推播 Telegram"""
    parts = []
    if title:
        parts.append(f"標題：{title}")
    if url:
        parts.append(f"網址：{url}")
    if text and text != url:
        parts.append(f"內容：{text[:2000]}")
    if media:
        parts.append(f"附帶多媒體數量：{len(media)} 個")
    if file_contexts:
        parts.append("\n\n".join(file_contexts))
    shared_block = "\n".join(parts)

    display_target = url or title or text[:120] or (f"📎 {len(file_contexts)} 份文件" if file_contexts else (f"📷 {len(media)} 張圖片" if media else ""))
    display_query = f"📤 {prompt}\n{display_target}".strip()

    full_prompt = (
        f"[來源管道: iOS 分享擴充]\n"
        f"【回覆風格】簡明扼要、重點條列，使用完整 Markdown 格式。\n\n"
        f"{prompt}\n\n{shared_block}"
    )

    share_cancel_ev = _threading.Event()
    share_turn_id, is_active_now, _ = _TURN_QUEUE.enqueue_or_activate(
        display_query, share_cancel_ev, client="ios-share"
    )
    try:
        if not is_active_now:
            activated = _TURN_QUEUE.wait_until_active_or_cancelled(share_turn_id, share_cancel_ev)
            if not activated:
                return
        clean_reply, actions, _, _ = brain_router.send_query(full_prompt, media=media)
    except Exception as ex:
        clean_reply = f"分享內容處理失敗：{ex}"
        actions = ["share_extension_error"]
    finally:
        _TURN_QUEUE.finish_active(share_turn_id)

    try:
        memory_manager.log_interaction(
            display_query,
            clean_reply,
            actions=actions or ["share_extension"],
            image_paths=[m["uri"] for m in media if m.get("uri")] if media else None,
        )
    except Exception as log_ex:
        print(f"[Share] 寫入對話紀錄失敗: {log_ex}")

    try:
        send_formatted_telegram_reply(
            f"📤 分享任務完成｜{prompt}\n\n{clean_reply}"
        )
    except Exception as tg_ex:
        print(f"[Share] Telegram 推播失敗: {tg_ex}")


@app.post("/api/share")
async def receive_ios_share(
    payload: SharePayload,
    _authorized: bool = Depends(verify_token),
):
    """接收 iOS Share Extension 傳來的連結/文字/圖片/文件與自訂 Prompt，秒級回傳並於背景處理"""
    import base64
    import time
    import uuid
    from share_file_parser import sanitize_filename

    prompt = (payload.prompt or "").strip() or "幫我快速摘要重點"
    url = (payload.url or "").strip()
    text = (payload.text or "").strip()
    title = (payload.title or "").strip()
    raw_images = [img for img in (payload.images_base64 or []) if img and img.strip()][:9]
    raw_files = [f for f in (payload.files or []) if f.data_base64 and f.data_base64.strip()][:5]

    if not (url or text or title or raw_images or raw_files):
        raise HTTPException(status_code=400, detail="分享內容不能為空")

    effective_media: List[dict] = []
    file_contexts: List[str] = []
    upload_dir = settings.BASE_DIR / "data" / "ios_uploads"

    if raw_images:
        upload_dir.mkdir(parents=True, exist_ok=True)
        for img_b64 in raw_images:
            try:
                raw_bytes = base64.b64decode(img_b64)
                saved_file = upload_dir / f"share_{int(time.time())}_{uuid.uuid4().hex[:6]}.jpg"
                saved_file.write_bytes(raw_bytes)
                effective_media.append({
                    "mime_type": "image/jpeg",
                    "uri": str(saved_file.resolve()),
                })
            except Exception as ex:
                print(f"[Share] Failed to decode shared image: {ex}")

    if raw_files:
        upload_dir.mkdir(parents=True, exist_ok=True)
        for item in raw_files:
            try:
                raw_bytes = base64.b64decode(item.data_base64)
                safe_name = sanitize_filename(item.filename, fallback="shared_doc.bin")
                saved_file = upload_dir / f"share_{int(time.time())}_{uuid.uuid4().hex[:6]}_{safe_name}"
                saved_file.write_bytes(raw_bytes)
                file_contexts.append(f"📎 檔案：{safe_name}（本機路徑：{saved_file.resolve()}）")
            except Exception as ex:
                print(f"[Share] Failed to decode shared file {item.filename}: {ex}")

    loop = asyncio.get_running_loop()
    loop.run_in_executor(
        None,
        _process_share_payload_sync,
        prompt,
        url,
        text,
        title,
        effective_media or None,
        file_contexts or None,
    )
    return {
        "status": "accepted",
        "message": "已交由 Mac mini 背景處理",
        "image_count": len(raw_images),
        "file_count": len(file_contexts),
    }

@app.get("/api/tasks/tracked")
def get_tracked_tasks(
    categories: Optional[str] = None,
    category: Optional[str] = None,
    completed_days: int = 7,
    completed_limit: int = 100,
    _authorized: bool = Depends(verify_token),
):
    """回傳進行中、近期失敗/異常及最近 7 天已完成背景任務清單（支援四大分類白名單篩選）"""
    from task_manager import task_manager
    running = task_manager.list_tasks(include_finished=False)
    failed = task_manager.list_failed_tasks(limit=30)
    raw_cats = categories if categories is not None else category
    completed = task_manager.list_completed_tasks(
        days=completed_days,
        categories=raw_cats,
        limit=completed_limit,
    )
    active_browser_sessions = _list_browser_sessions(include_thumbnails=False)
    return {
        "running": [
            {
                "task_id": t.get("task_id", ""),
                "pid": t.get("pid"),
                "name": t.get("name", ""),
                "script": t.get("script", ""),
                "status": t.get("status", "RUNNING"),
                "category": t.get("category", "worker"),
                "progress": t.get("progress"),
                "last_stage": t.get("last_stage", ""),
                "last_heartbeat_at": t.get("last_heartbeat_at", ""),
                "started_at": t.get("started_at", ""),
                "finished_at": t.get("finished_at", ""),
                "ttl_minutes": t.get("ttl_minutes", 0),
                "heartbeat_timeout_minutes": t.get("heartbeat_timeout_minutes", 0),
                "browser_session": _match_task_browser_session(t, active_browser_sessions),
            }
            for t in running
        ],
        "failed": failed,
        "completed": completed,
    }

@app.delete("/api/tasks/failed")
def clear_failed_tasks_endpoint(_authorized: bool = Depends(verify_token)):
    """清空所有近期失敗/異常背景任務紀錄並標記防復活"""
    from task_manager import task_manager
    deleted_count = task_manager.clear_failed_tasks()
    return {"ok": True, "deleted_count": deleted_count}


@app.delete("/api/tasks/failed/{task_id}")
def delete_failed_task_endpoint(
    task_id: str,
    _authorized: bool = Depends(verify_token),
):
    """單筆移除指定失敗/異常背景任務紀錄（冪等且標記 dismissed_failed）"""
    from task_manager import task_manager
    safe_id = os.path.basename(task_id or "").strip()
    if not safe_id or safe_id != task_id or ".." in safe_id:
        raise HTTPException(status_code=400, detail="invalid_task_id")
    deleted = task_manager.delete_failed_task(safe_id)
    return {"ok": True, "deleted": deleted}


@app.post("/api/tasks/{task_id}/kill")
def kill_tracked_task_endpoint(
    task_id: str,
    _authorized: bool = Depends(verify_token),
):
    """手動終止指定背景任務"""
    from task_manager import task_manager
    safe_id = os.path.basename(task_id or "").strip()
    if not safe_id or safe_id != task_id or ".." in safe_id:
        raise HTTPException(status_code=400, detail="invalid_task_id")
    res = task_manager.kill_task(safe_id)
    if not res.get("success"):
        err = str(res.get("error", "kill_failed"))
        code = 404 if "找不到" in err else 400
        raise HTTPException(status_code=code, detail=err)
    return res


@app.get("/api/tasks/{task_id}/log")
def get_task_log_endpoint(
    task_id: str,
    tail: int = 200,
    _authorized: bool = Depends(verify_token),
):
    """安全讀取指定背景任務的日誌尾部內容（支援 JSONL 結構化條目與舊純文字）"""
    from task_manager import task_manager
    res = task_manager.get_task_log(task_id, tail_lines=tail)
    if not res.get("exists"):
        err = res.get("error", "not_found")
        code = 400 if err == "invalid_task_id" else 404
        raise HTTPException(status_code=code, detail=err)
    return res

@app.get("/api/status")
@app.get("/api/usage")
@app.get("/api/quota")
def get_usage(refresh: bool = False):
    """查看 Gemini 5h / 7days 與 3P 模型的即時額度配額 (預設使用 30s 快取，傳入 ?refresh=true 強制即時重抓)"""
    from quota_service import quota_service
    stat = brain_router.get_status()
    quota_data = quota_service.get_quota_summary(force_refresh=refresh)
    brain_catalog = brain_router.get_catalog()
    return {
        "status": "ok",
        "quota": quota_data,
        "context": stat,
        "brain": brain_catalog,
        "supports_quota": brain_catalog.get("supports_quota", True),
        "background_tasks": quota_data.get("background_tasks", {}),
        "pending_backlog_count": __import__("backlog_store").count_pending_backlog(),
    }


class BrainSelectRequest(BaseModel):
    engine: str
    model: Optional[str] = None


@app.get("/api/brain/options")
def get_brain_options(_authorized: bool = Depends(verify_token)):
    """取得所有可用主腦引擎（agy / omp）、各引擎精選模型白名單與是否支援額度查詢"""
    return brain_router.get_catalog()


@app.post("/api/brain/select")
def select_brain_engine(
    payload: BrainSelectRequest,
    _authorized: bool = Depends(verify_token)
):
    """切換目前使用的主腦引擎與指定模型"""
    try:
        catalog = brain_router.select_engine(payload.engine.strip(), payload.model)
        return {"status": "ok", **catalog}
    except ValueError as ex:
        raise HTTPException(status_code=400, detail=str(ex))


@app.post("/api/quota/compact")
def compact_context(_authorized: bool = Depends(verify_token)):
    """觸發 ACP 原生 `/compact` 無損壓縮對話記憶，釋放 Context Window 空間"""
    res = brain_router.compact_session()
    stat = brain_router.get_status()
    return {
        "status": "ok" if res.get("success") else "error",
        "compact": res,
        "context": stat
    }


@app.post("/api/brain/restart")
def restart_brain_session(_authorized: bool = Depends(verify_token)):
    """強制重置目前主腦引擎並開啟全新 Session（清除舊對話上下文）"""
    brain_router.restart(force_new_session=True)
    stat = brain_router.get_status()
    return {
        "status": "ok",
        "engine": brain_router.active_engine_id,
        "context": stat,
    }

@app.get("/api/brain/context")
def get_brain_context_breakdown(
    item_id: Optional[str] = None,
    max_items: int = 80,
    _authorized: bool = Depends(verify_token),
):
    """取得目前大腦 ACP Session 的 Context 分層明細與按需展開原文片段"""
    eng = brain_router.get_engine()
    safe_limit = max(10, min(200, int(max_items or 80)))
    return eng.get_context_breakdown(item_id=item_id, max_items=safe_limit)

VOICE_VOCABULARY_PATH = Path(__file__).resolve().parent / "data" / "voice_vocabulary.json"
DEFAULT_VOICE_VOCABULARY: List[str] = [
    "等一下", "Gemini", "Mac mini", "HomePod", "Apple Watch", "Tailscale",
    "FastAPI", "SwiftUI", "Python", "main.py", "agent.py", "agy", "omp", "Herdr",
    "SideStore", "Coupang", "酷澎", "Home Assistant", "Telegram",
    "Whisper", "GitHub", "Google Calendar", "Google Sheets",
    "Xcode", "API", "Token", "Subagent", "TaskManager", "Chrome",
    "FinLab", "TAIFEX", "TX", "MTX", "TMF", "00631L", "0050",
    "VIX", "MDD", "CAGR", "Sharpe", "P/C Ratio", "Put/Call Ratio",
    "Buy Call", "Buy Put", "Sell Call", "Sell Put", "Overfit",
    "冷氣", "新風機", "待辦事項", "待買清單",
]


def _dedupe_words(words: List[str]) -> List[str]:
    seen = set()
    cleaned: List[str] = []
    for w in words:
        s = str(w).strip()
        if s and s not in seen:
            seen.add(s)
            cleaned.append(s)
    return cleaned


def _load_voice_vocabulary() -> dict:
    if VOICE_VOCABULARY_PATH.exists():
        try:
            with open(VOICE_VOCABULARY_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict) and isinstance(data.get("vocabulary"), list):
                    vocab = _dedupe_words(data["vocabulary"])
                    if vocab:
                        return {
                            "vocabulary": vocab,
                            "updated_at": data.get("updated_at", ""),
                        }
        except Exception as exc:
            print(f"[VoiceVocab] ⚠️ Failed to load voice_vocabulary.json: {exc}")
    return {"vocabulary": list(DEFAULT_VOICE_VOCABULARY), "updated_at": ""}


def _save_voice_vocabulary(words: List[str]) -> dict:
    vocab = _dedupe_words(words)
    payload = {
        "vocabulary": vocab,
        "updated_at": datetime.now().isoformat(timespec="seconds"),
    }
    VOICE_VOCABULARY_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(VOICE_VOCABULARY_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    return payload


class VoiceVocabularyUpdateRequest(BaseModel):
    vocabulary: Optional[List[str]] = None
    add: Optional[List[str]] = None
    remove: Optional[List[str]] = None


@app.get("/api/voice/vocabulary")
def get_voice_vocabulary(_authorized: bool = Depends(verify_token)):
    """取得動態語音辨識熱詞詞庫（供 iOS App 啟動時同步注入 SFSpeechRecognizer.contextualStrings）"""
    data = _load_voice_vocabulary()
    return {"status": "ok", **data}


@app.post("/api/voice/vocabulary")
def update_voice_vocabulary(
    payload: VoiceVocabularyUpdateRequest,
    _authorized: bool = Depends(verify_token),
):
    """更新動態語音辨識熱詞詞庫（支援整份覆寫或增量增刪）"""
    if payload.vocabulary is not None:
        words = payload.vocabulary
    else:
        words = _load_voice_vocabulary()["vocabulary"]
        if payload.add:
            words = words + payload.add
        if payload.remove:
            rm_set = {str(w).strip() for w in payload.remove if str(w).strip()}
            words = [w for w in words if w not in rm_set]
    saved = _save_voice_vocabulary(words)
    return {"status": "ok", **saved}


@app.post("/api/app/state")
def update_app_state(req: AppStateRequest, _authorized: bool = Depends(verify_token)):
    """回報 iOS App 前景/背景狀態；回到前景讀取時自動撤回未讀的唯一重要通知。"""
    with _APP_STATE_LOCK:
        prev_active = bool(_APP_STATE.get("active", True))
        has_unread = bool(_APP_STATE.get("has_unread_alert", False))
        need_boot_clear = not bool(_APP_STATE.get("cleared_on_boot", False))
        _APP_STATE["active"] = bool(req.active)
        _APP_STATE["updated_at"] = time.time()
        should_clear = bool(req.active) and (has_unread or not prev_active or need_boot_clear)
        if req.active:
            _APP_STATE["cleared_on_boot"] = True
    if should_clear:
        threading.Thread(target=_clear_app_unread_alert, kwargs={"force": True}, daemon=True).start()
    return {"status": "ok", "active": bool(req.active), "clear_scheduled": should_clear}


@app.post("/api/internal/unread-notify")
def internal_unread_notify(req: UnreadNotifyRequest, _authorized: bool = Depends(verify_token)):
    """供背景任務（如 TaskManager）透過統一 iOS 未讀重要通知通道發送回報；若 App 在前景則略過不打擾。"""
    with _APP_STATE_LOCK:
        app_in_foreground = bool(_APP_STATE.get("active", True))
    if app_in_foreground and not req.force:
        return {"status": "skipped", "reason": "app_in_foreground", "sent": False}
    sent = _notify_app_unread_reply(req.message, title=req.title)
    return {"status": "ok" if sent else "error", "sent": sent}


def _extract_model_from_terminal_text(text: str) -> str:
    """從 herdr 終端機可視畫面或狀態列擷取目前啟用中的模型名稱。"""
    if not text:
        return ""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    for ln in reversed(lines):
        m_agy = re.search(r"模型:\s*([^│\n]+)", ln)
        if m_agy:
            return m_agy.group(1).strip()
        m_set = re.search(r"Model set to\s+([^\n]+)", ln)
        if m_set:
            return m_set.group(1).strip()
        m_omp = re.search(r"((?:Muse Spark|Claude|Gemini|GPT)[^·│\n]+)", ln)
        if m_omp and ("·" in ln or "/" in ln or "%" in ln):
            return m_omp.group(1).strip()
    return ""


def _detect_herdr_agent_model(pane_id: str, engine: str, agent_session: Optional[dict] = None) -> str:
    """偵測指定 herdr pane 目前使用中的模型名稱，優先讀終端狀態列，必要時回退查 session 日誌。"""
    import subprocess
    from pathlib import Path

    if pane_id:
        try:
            proc = subprocess.run(
                ["herdr", "agent", "read", pane_id, "--source", "visible", "--lines", "15"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=2,
            )
            if proc.returncode == 0:
                raw = json.loads(proc.stdout or "{}")
                visible_text = raw.get("result", {}).get("text") or raw.get("text") or proc.stdout or ""
                found = _extract_model_from_terminal_text(visible_text)
                if found:
                    return found
        except Exception:
            pass

    sess_val = (agent_session or {}).get("value") or ""
    if engine == "omp" and sess_val:
        try:
            p = Path(sess_val)
            if p.exists():
                tail_lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()[-40:]
                for raw_ln in reversed(tail_lines):
                    try:
                        obj = json.loads(raw_ln)
                    except Exception:
                        continue
                    if obj.get("type") == "model_change" and obj.get("modelId"):
                        return str(obj["modelId"])
                    msg = obj.get("message") or {}
                    if isinstance(msg, dict) and msg.get("model"):
                        return str(msg["model"])
        except Exception:
            pass
    return ""


@app.get("/api/workers")
def list_workers_api(_authorized: bool = Depends(verify_token)):
    """列出所有活躍與長駐待命的無頭 Workers（含角色、引擎、長駐狀態）。"""
    from worker_manager import worker_manager
    workers = worker_manager.list_workers()
    return {"workers": workers, "agents": workers, "count": len(workers)}


@app.get("/api/herdr/agents")
def list_herdr_agents(_authorized: bool = Depends(verify_token)):
    """向下相容端點：改由無頭 WorkerManager 回傳活躍 Workers 清單。"""
    from worker_manager import worker_manager
    workers = worker_manager.list_workers()
    agents = []
    for w in workers:
        cwd = str(w.get("cwd") or "")
        project = Path(cwd).name if cwd else str(w.get("name") or w.get("id") or "worker")
        agents.append({
            "id": w.get("id", ""),
            "label": project,
            "name": w.get("name", project),
            "project": project,
            "engine": w.get("engine", ""),
            "model": w.get("model_name", ""),
            "status": w.get("status", "unknown"),
            "pane_id": "",
            "cwd": cwd,
            "focused": False,
            "worker_role": w.get("worker_role", "general"),
            "session_alive": bool(w.get("session_alive", False)),
        })
    return {"agents": agents}


@app.get("/api/workers/{worker_id}/log")
@app.get("/api/herdr/agents/{agent}/terminal")
def get_worker_log_api(
    worker_id: Optional[str] = None,
    agent: Optional[str] = None,
    lines: int = 120,
    _authorized: bool = Depends(verify_token),
):
    """直接讀取無頭 Worker 的 ACP 事件緩衝與底層 JSONL Session Log 最後 N 行。"""
    from worker_manager import worker_manager

    target = (worker_id or agent or "").strip()
    if not target:
        raise HTTPException(status_code=400, detail="Worker 識別碼不可為空")

    safe_lines = max(20, min(300, int(lines or 120)))
    live_log = worker_manager.get_worker_log(target, lines=safe_lines)

    with _PENDING_ACTIONS_LOCK:
        pending_items = _load_pending_actions()
        history_items = _load_herdr_history()
    matched_action = next((x for x in pending_items if (x.get("agent") or "").strip() == target or (x.get("id") or "").strip() == target), None)
    if not matched_action:
        matched_action = next((x for x in history_items if (x.get("agent") or "").strip() == target or (x.get("id") or "").strip() == target), None)

    if not live_log.get("found") and not matched_action:
        raise HTTPException(status_code=404, detail=f"找不到 Worker：{target}")

    if live_log.get("found"):
        terminal_text = (live_log.get("terminal") or "").strip() or (matched_action or {}).get("terminal_tail", "")
        return {
            "agent": target,
            "pane_id": "",
            "title": live_log.get("title") or (matched_action or {}).get("title") or target,
            "cwd": live_log.get("cwd") or (matched_action or {}).get("cwd") or "",
            "model_name": live_log.get("model_name") or (matched_action or {}).get("model_name") or "",
            "status": live_log.get("status") or (matched_action or {}).get("status") or "unknown",
            "elapsed_seconds": live_log.get("elapsed_seconds") or _resolve_elapsed_seconds(matched_action, allow_now_fallback=True),
            "tool_count": max(int(live_log.get("tool_count") or 0), int((matched_action or {}).get("tool_count") or 0)),
            "tool_calls": live_log.get("tool_calls") or (matched_action or {}).get("tool_calls") or [],
            "terminal": terminal_text,
            "lines": len(terminal_text.splitlines()) if terminal_text else 0,
            "is_live": bool(live_log.get("is_live")),
        }

    tail_text = (matched_action.get("terminal_tail") or "").strip()
    return {
        "agent": target,
        "pane_id": "",
        "title": matched_action.get("title") or target,
        "cwd": matched_action.get("cwd") or "",
        "model_name": matched_action.get("model_name") or "",
        "status": matched_action.get("status") or "unknown",
        "elapsed_seconds": _resolve_elapsed_seconds(matched_action, allow_now_fallback=False),
        "tool_count": int(matched_action.get("tool_count") or 0),
        "tool_calls": [str(t).strip() for t in (matched_action.get("tool_calls") or []) if str(t).strip()][-8:],
        "terminal": tail_text,
        "lines": len(tail_text.splitlines()) if tail_text else 0,
        "is_live": False,
    }


class HerdrSpawnDispatchRequest(BaseModel):
    cwd: str = ""
    project: str = ""
    prompt: str
    label: str = ""
    kind: str = "omp"
    name: str = ""
    criteria: str = ""
    max_retries: int = 3
    no_review: bool = False
    backlog_id: str = ""
    post_merge_cmd: str = ""


def _get_herdr_workspace_root() -> Path:
    env_root = (os.getenv("HERDR_WORKSPACE_ROOT") or "").strip()
    if env_root:
        p = Path(env_root).expanduser()
        if p.is_dir():
            return p
    return settings.BASE_DIR.parent


@app.get("/api/herdr/projects")
def list_herdr_projects(_authorized: bool = Depends(verify_token)):
    """列出本機 Workspace 常用專案目錄，供 iOS 輸入框 @ 選單直接開啟新 OMP 子代理派工。"""
    root = _get_herdr_workspace_root()
    projects = []
    if root.is_dir():
        try:
            entries = sorted(
                (d for d in root.iterdir() if d.is_dir() and not d.name.startswith(".")),
                key=lambda d: (d.name != settings.BASE_DIR.name, -d.stat().st_mtime),
            )
            for d in entries[:30]:
                has_git = (d / ".git").exists()
                has_agents_md = (d / "AGENTS.md").exists() or (d / "agent.md").exists()
                if not (has_git or has_agents_md or (d / "pyproject.toml").exists() or (d / "package.json").exists()):
                    continue
                projects.append({
                    "name": d.name,
                    "cwd": str(d.resolve()),
                    "has_git": has_git,
                    "has_agents_md": has_agents_md,
                })
        except Exception as ex:
            return {"projects": [], "error": str(ex)}
    return {"projects": projects}


@app.post("/api/workers/spawn")
def spawn_worker_api(req: WorkerSpawnRequest, _authorized: bool = Depends(verify_token)):
    """通用無頭長駐 Worker 派工端點（支援 research / coding / backlog / general）。"""
    from worker_manager import worker_manager

    prompt_clean = (req.prompt or "").strip()
    if not prompt_clean:
        raise HTTPException(status_code=400, detail="任務指令不可為空")

    cwd_str = (req.cwd or "").strip()
    if not cwd_str and (req.project or "").strip():
        cwd_str = str(_get_herdr_workspace_root() / req.project.strip())
    if not cwd_str:
        cwd_str = str(settings.BASE_DIR)

    cwd_path = Path(cwd_str).expanduser()
    if not cwd_path.is_dir():
        raise HTTPException(status_code=400, detail=f"找不到專案目錄：{cwd_str}")

    sdata = worker_manager.spawn_worker(
        cwd=str(cwd_path.resolve()),
        prompt=prompt_clean,
        worker_role=(req.worker_role or "general").strip().lower(),
        origin=(req.origin or "api").strip().lower(),
        engine=req.engine,
        label=(req.label or "").strip() or None,
        name=(req.name or "").strip() or None,
        task_title=(req.task_title or "").strip() or None,
        criteria=(req.criteria or "").strip() or None,
        max_retries=max(0, int(req.max_retries)),
        auto_review=not req.no_review,
        use_worktree=bool(req.use_worktree),
        model=(req.model or "").strip() or None,
        thinking=(req.thinking or "").strip() or None,
        backlog_id=(req.backlog_id or "").strip() or None,
        post_merge_cmd=(req.post_merge_cmd or "").strip() or None,
    )
    if not sdata.get("success"):
        raise HTTPException(status_code=502, detail=str(sdata.get("error") or "啟動 Worker 失敗"))
    with _PENDING_ACTIONS_LOCK:
        remaining = _load_pending_actions()
        history_out = _load_herdr_history()
    attention_count, working_count = _compute_action_counts(remaining)
    return {
        "status": "ok",
        "worker_id": sdata.get("worker_id", ""),
        "agent": sdata.get("agent", ""),
        "backlog_id": sdata.get("backlog_id", ""),
        "post_merge_cmd": sdata.get("post_merge_cmd", ""),
        "pane_id": "",
        "cwd": str(cwd_path.resolve()),
        "actions": remaining,
        "count": len(remaining),
        "attention_count": attention_count,
        "working_count": working_count,
        "history": history_out,
    }


@app.post("/api/workers/{worker_id}/close")
def close_worker_api(worker_id: str, _authorized: bool = Depends(verify_token)):
    """手動關閉指定的長駐 Worker 進程並歸檔至歷史紀錄。"""
    from worker_manager import worker_manager

    target_id = (worker_id or "").strip()
    if not target_id:
        raise HTTPException(status_code=400, detail="Worker 識別碼不可為空")
    res = worker_manager.close_worker(target_id, reason="manual_close")
    with _PENDING_ACTIONS_LOCK:
        remaining = _load_pending_actions()
        history_out = _load_herdr_history()
    attention_count, working_count = _compute_action_counts(remaining)
    return {
        "status": "ok",
        "closed": True,
        "worker_id": target_id,
        "close_reason": res.get("close_reason", "manual_close"),
        "actions": remaining,
        "count": len(remaining),
        "attention_count": attention_count,
        "working_count": working_count,
        "history": history_out,
    }


@app.post("/api/herdr/spawn-dispatch")
def spawn_herdr_dispatch_api(req: HerdrSpawnDispatchRequest, _authorized: bool = Depends(verify_token)):
    """向下相容端點：改由無頭長駐 WorkerManager 啟動新 Worker 執行任務。"""
    from worker_manager import worker_manager

    prompt_clean = (req.prompt or "").strip()
    if not prompt_clean:
        raise HTTPException(status_code=400, detail="派工指令不可為空")

    cwd_str = (req.cwd or "").strip()
    if not cwd_str and (req.project or "").strip():
        cand = _get_herdr_workspace_root() / req.project.strip()
        cwd_str = str(cand)
    cwd_path = Path(cwd_str).expanduser() if cwd_str else None
    if not cwd_path or not cwd_path.is_dir():
        raise HTTPException(status_code=400, detail=f"找不到專案目錄：{cwd_str}")

    kind_val = (req.kind or "").strip().lower() or None
    sdata = worker_manager.spawn_worker(
        cwd=str(cwd_path.resolve()),
        prompt=prompt_clean,
        worker_role="coding",
        origin="ios",
        engine=kind_val,
        label=(req.label or "").strip() or None,
        name=(req.name or "").strip() or None,
        criteria=(req.criteria or "").strip() or None,
        max_retries=max(0, int(req.max_retries)),
        auto_review=not req.no_review,
        backlog_id=(req.backlog_id or "").strip() or None,
        post_merge_cmd=(req.post_merge_cmd or "").strip() or None,
    )
    if not sdata.get("success"):
        raise HTTPException(status_code=502, detail=str(sdata.get("error") or "啟動新 Worker 失敗"))

    with _PENDING_ACTIONS_LOCK:
        remaining = _load_pending_actions()
        history_out = _load_herdr_history()
    attention_count, working_count = _compute_action_counts(remaining)
    return {
        "status": "ok",
        "agent": sdata.get("agent", ""),
        "pane_id": "",
        "cwd": str(cwd_path.resolve()),
        "actions": remaining,
        "count": len(remaining),
        "attention_count": attention_count,
        "working_count": working_count,
        "history": history_out,
    }

@app.get("/api/subagents/active")
def list_active_subagents_api(_authorized: bool = Depends(verify_token)):
    """掃描並回傳目前正在工作中的 agy 子代理清單（已結束者自動排除）。"""
    from subagent_monitor import list_active_subagents

    subagents = list_active_subagents()
    return {"subagents": subagents, "count": len(subagents)}


@app.get("/api/subagents/{conv_id}/logs")
def get_subagent_logs_api(
    conv_id: str,
    tail: int = 40,
    _authorized: bool = Depends(verify_token),
):
    """取得指定 agy 子代理的最新終端機／工具執行 Log 與狀態。"""
    from subagent_monitor import get_subagent_logs

    data = get_subagent_logs(conv_id=conv_id, tail=tail)
    if data is None:
        raise HTTPException(status_code=404, detail="Subagent transcript not found")
    return data


@app.get("/api/actions/pending")
def list_pending_actions(_authorized: bool = Depends(verify_token)):
    """取得目前 Herdr 派工督工抽屜（進行中 / 待決策 / 完工待檢閱）與歷史歸檔紀錄。"""
    with _PENDING_ACTIONS_LOCK:
        items = _load_pending_actions()
        for entry in items:
            if isinstance(entry, dict) and int(entry.get("elapsed_seconds") or 0) <= 0:
                entry["elapsed_seconds"] = _resolve_elapsed_seconds(entry)
        history = _load_herdr_history()
    attention_count, working_count = _compute_action_counts(items)
    return {
        "actions": items,
        "count": len(items),
        "attention_count": attention_count,
        "working_count": working_count,
        "history": history,
    }



@app.get("/api/actions/pending/{action_id}")
def get_pending_action_detail(action_id: str, _authorized: bool = Depends(verify_token)):
    """依完整 act_<ts>_<6hex> 或末 6 碼短碼查詢單筆 Herdr 派工任務詳情。"""
    item = _find_herdr_action_by_id(action_id)
    if not item:
        raise HTTPException(status_code=404, detail="找不到該派工任務")
    return {
        "status": "ok",
        "action": item,
    }

@app.post("/api/actions/pending")
def create_pending_action(req: PendingActionCreateRequest, _authorized: bool = Depends(verify_token)):
    """新增或更新一筆 Herdr 派工進度、待決策或完工項目至 Action Queue。"""
    item = _upsert_pending_action(
        agent=req.agent,
        title=req.title,
        question=req.question,
        options=req.options,
        question_items=req.question_items,
        source=req.source,
        context_prompt=req.context_prompt,
        status=req.status,
        task_prompt=req.task_prompt,
        summary=req.summary,
        elapsed_seconds=req.elapsed_seconds,
        tool_count=req.tool_count,
        tool_calls=req.tool_calls,
        live_preview=req.live_preview,
        terminal_tail=req.terminal_tail,
        retry_count=req.retry_count,
        max_retries=req.max_retries,
        pane_id=req.pane_id,
        ephemeral=req.ephemeral,
        cwd=req.cwd,
        watch_task_id=req.watch_task_id,
        reject_reason=req.reject_reason,
        task_title=req.task_title,
        task_summary=req.task_summary,
        session_id=req.session_id,
        model_name=req.model_name,
        thinking_level=req.thinking_level,
        context_tokens=req.context_tokens,
        worker_role=req.worker_role,
        origin=req.origin,
        engine=req.engine,
        worktree_branch=req.worktree_branch,
        backlog_id=req.backlog_id,
        session_alive=req.session_alive,
        idle_expires_at=req.idle_expires_at,
        close_reason=req.close_reason,
        closed_at=req.closed_at,
        artifacts=req.artifacts,
    )
    with _PENDING_ACTIONS_LOCK:
        items = _load_pending_actions()
        for entry in items:
            if isinstance(entry, dict) and int(entry.get("elapsed_seconds") or 0) <= 0:
                entry["elapsed_seconds"] = _resolve_elapsed_seconds(entry)
        history = _load_herdr_history()
    attention_count, working_count = _compute_action_counts(items)
    return {
        "status": "ok",
        "action": item,
        "count": len(items),
        "attention_count": attention_count,
        "working_count": working_count,
        "history": history,
    }


@app.post("/api/actions/pending/{action_id}/resolve")
def resolve_pending_action(action_id: str, req: PendingActionResolveRequest, _authorized: bool = Depends(verify_token)):
    """處理主人於督工抽屜做出的決策、原視窗續派修改（Follow-up）或結案歸檔。"""
    import subprocess
    import sys

    with _PENDING_ACTIONS_LOCK:
        items = _load_pending_actions()
        history_items = _load_herdr_history()
        target = next((x for x in items if x.get("id") == action_id), None)
        from_history = False
        if not target:
            target = next((x for x in history_items if x.get("id") == action_id), None)
            from_history = target is not None
        if not target:
            raise HTTPException(status_code=404, detail="找不到該待決策或派工項目")

    relayed = False
    dispatched_to = None
    now_iso = datetime.now().isoformat()
    target_status = (target.get("status") or "waiting_decision").strip().lower()
    is_tracked_lifecycle = bool(target.get("task_prompt") or target.get("rounds") or target_status in ("working", "retrying", "completed", "idle", "archived", "closed"))
    req_action_lower = (req.action or "").strip().lower()
    if req_action_lower in ("abort", "close"):
        from worker_manager import worker_manager
        agent_val = (target.get("agent") or "").strip()
        close_reason = "aborted" if req_action_lower == "abort" else "manual_close"
        worker_manager.close_worker(agent_val or action_id, reason=close_reason)
        with _PENDING_ACTIONS_LOCK:
            remaining = _load_pending_actions()
            if any(x.get("id") == action_id for x in remaining):
                archived_target = dict(target)
                archived_target["aborted"] = (req_action_lower == "abort")
                archived_target["status"] = "closed"
                archived_target["session_alive"] = False
                archived_target["close_reason"] = close_reason
                archived_target["closed_at"] = now_iso
                archived_target["pane_closed"] = True
                if req_action_lower == "abort" and not archived_target.get("summary"):
                    archived_target["summary"] = "⏹️ 已由主人手動中止任務"
                _archive_herdr_action(archived_target)
                remaining = [x for x in remaining if x.get("id") != action_id]
                _save_pending_actions(remaining)
            history_out = _load_herdr_history()
        attention_count, working_count = _compute_action_counts(remaining)
        return {
            "status": "ok",
            "relayed": True,
            "dispatched_to": close_reason,
            "pane_closed": True,
            "actions": remaining,
            "count": len(remaining),
            "attention_count": attention_count,
            "working_count": working_count,
            "history": history_out,
        }

    if req.dismiss:
        from worker_manager import worker_manager
        if not from_history and is_tracked_lifecycle and not (target.get("source") or "").startswith("brain"):
            agent_val = (target.get("agent") or "").strip()
            worker_manager.close_worker(agent_val or action_id, reason="manual_close")

        with _PENDING_ACTIONS_LOCK:
            if from_history:
                new_hist = [x for x in _load_herdr_history() if x.get("id") != action_id]
                _save_herdr_history(new_hist)
                remaining = _load_pending_actions()
            else:
                remaining = _load_pending_actions()
                if any(x.get("id") == action_id for x in remaining):
                    if is_tracked_lifecycle and not (target.get("source") or "").startswith("brain"):
                        archived_target = dict(target)
                        archived_target["status"] = "closed"
                        archived_target["session_alive"] = False
                        archived_target["close_reason"] = archived_target.get("close_reason") or "manual_close"
                        archived_target["closed_at"] = archived_target.get("closed_at") or now_iso
                        archived_target["pane_closed"] = True
                        _archive_herdr_action(archived_target)
                    remaining = [x for x in remaining if x.get("id") != action_id]
                    _save_pending_actions(remaining)
            history_out = _load_herdr_history()
        attention_count, working_count = _compute_action_counts(remaining)
        return {
            "status": "ok",
            "relayed": False,
            "dispatched_to": "archived" if is_tracked_lifecycle else None,
            "pane_closed": True,
            "actions": remaining,
            "count": len(remaining),
            "attention_count": attention_count,
            "working_count": working_count,
            "history": history_out,
        }

    answer_text = (req.answer or "").strip()
    if not answer_text:
        raise HTTPException(status_code=400, detail="回覆內容不可為空")

    source_str = (target.get("source") or "herdr").strip().lower()
    if source_str.startswith("brain"):
        title_str = (target.get("title") or "").strip()
        ctx = (target.get("context_prompt") or "").strip()
        q = (target.get("question") or "").strip()
        combined_prompt = (
            "【接續先前待決策事項（來自 Action Queue）】\n"
            + (f"決策標題：{title_str}\n" if title_str else "")
            + (f"原始任務背景：{ctx}\n" if ctx else "")
            + (f"先前反問內容：{q}\n" if q else "")
            + f"主人已選擇 / 回覆：{answer_text}\n\n"
            + "請根據以上完整前後文直接接續完成任務並回報結果。"
        )
        threading.Thread(
            target=chat,
            args=(ChatRequest(query=combined_prompt, client="ios-app"), None, True),
            daemon=True,
        ).start()
        relayed = True
        dispatched_to = "brain"
        with _PENDING_ACTIONS_LOCK:
            remaining = [x for x in _load_pending_actions() if x.get("id") != action_id]
            _save_pending_actions(remaining)
            history_out = _load_herdr_history()
    else:
        agent_target = (target.get("agent") or "").strip()
        is_followup = (req.action == "followup") or (target_status in ("completed", "idle", "closed", "archived")) or from_history

        from worker_manager import worker_manager
        if is_followup:
            relay_res = worker_manager.relay_to_worker(agent_target or action_id, answer_text, fallback_meta=target)
            if not relay_res.get("success"):
                raise HTTPException(status_code=502, detail=str(relay_res.get("error") or "續派任務失敗"))
            relayed = True
            dispatched_to = "worker_followup"
            new_agent_target = agent_target or action_id
            new_pane_id = ""
            new_ephemeral = False

            with _PENDING_ACTIONS_LOCK:
                current_items = _load_pending_actions()
                prev_rounds = list(target.get("rounds") or [])
                prev_round_no = int(target.get("round_no") or 1)
                prev_total_elapsed = _resolve_elapsed_seconds(target)
                prev_prior_elapsed = int(target.get("prior_elapsed_seconds") or 0)
                prev_round_elapsed = max(0, prev_total_elapsed - prev_prior_elapsed)
                if target.get("task_prompt") or target.get("summary") or target.get("question"):
                    prev_rounds.append({
                        "round_no": prev_round_no,
                        "task_prompt": (target.get("task_prompt") or "").strip(),
                        "summary": (target.get("summary") or target.get("question") or "").strip(),
                        "completed_at": target.get("updated_at") or target.get("created_at") or now_iso,
                        "tool_count": int(target.get("tool_count") or 0),
                        "elapsed_seconds": prev_round_elapsed,
                    })
                updated_card = dict(target)
                updated_card["agent"] = new_agent_target
                updated_card["pane_id"] = new_pane_id
                updated_card["ephemeral"] = new_ephemeral
                updated_card["pane_closed"] = False
                updated_card["session_alive"] = True
                updated_card["close_reason"] = ""
                updated_card["closed_at"] = ""
                updated_card["status"] = "working"
                updated_card["round_no"] = prev_round_no + 1
                updated_card["rounds"] = prev_rounds
                updated_card["task_prompt"] = answer_text
                if not (updated_card.get("task_title") or "").strip():
                    updated_card["task_title"] = _summarize_task_title(answer_text)
                updated_card["task_summary"] = ""
                updated_card["summary"] = ""
                updated_card["options"] = []
                updated_card["question_items"] = []
                updated_card["live_preview"] = f"第 {prev_round_no + 1} 輪續派：{answer_text[:80]}"
                updated_card["prior_elapsed_seconds"] = prev_total_elapsed
                updated_card["elapsed_seconds"] = prev_total_elapsed
                updated_card["tool_count"] = 0
                updated_card["tool_calls"] = []
                updated_card["retry_count"] = 0
                updated_card["updated_at"] = now_iso

                remaining = [x for x in current_items if x.get("id") != action_id and x.get("agent") not in (agent_target, new_agent_target)]
                remaining.insert(0, updated_card)
                _save_pending_actions(remaining)

                if from_history:
                    new_hist = [x for x in _load_herdr_history() if x.get("id") != action_id]
                    _save_herdr_history(new_hist)
                history_out = _load_herdr_history()
        else:
            if agent_target:
                relay_res = worker_manager.relay_to_worker(agent_target, answer_text, fallback_meta=target)
                if not relay_res.get("success"):
                    raise HTTPException(status_code=502, detail=str(relay_res.get("error") or "Worker 回寫失敗"))
                relayed = True
                dispatched_to = "worker"

            with _PENDING_ACTIONS_LOCK:
                current_items = _load_pending_actions()
                if is_tracked_lifecycle:
                    remaining = []
                    for x in current_items:
                        if x.get("id") == action_id:
                            updated = dict(x)
                            updated["status"] = "working"
                            updated["options"] = []
                            updated["question"] = f"🔨 已回覆決策（{answer_text}），工人繼續執行中..."
                            updated["live_preview"] = f"已送出決策：{answer_text[:80]}"
                            updated["updated_at"] = now_iso
                            remaining.append(updated)
                        else:
                            remaining.append(x)
                else:
                    remaining = [x for x in current_items if x.get("id") != action_id]
                _save_pending_actions(remaining)
                history_out = _load_herdr_history()

    attention_count, working_count = _compute_action_counts(remaining)
    return {
        "status": "ok",
        "relayed": relayed,
        "dispatched_to": dispatched_to,
        "actions": remaining,
        "count": len(remaining),
        "attention_count": attention_count,
        "working_count": working_count,
        "history": history_out,
    }


@app.post("/api/system/safe-reload")
def trigger_safe_reload(_authorized: bool = Depends(verify_token)):
    """排程背景安全重載（等語音空檔後透過 launchd 重啟後端服務）"""
    import subprocess
    import sys
    from pathlib import Path

    cmd = [
        sys.executable,
        "task_manager.py",
        "spawn-cmd",
        "--name",
        "App手動安全重載",
        "--cmd",
        f"{sys.executable} scripts/idle_safe_reload.py --quiet 4 --interval 2 </dev/null",
        "--notify",
        "ios",
        "--ttl",
        "5",
    ]
    proc = subprocess.run(
        cmd,
        cwd=str(Path(__file__).resolve().parent),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
    )
    if proc.returncode != 0:
        raise HTTPException(status_code=500, detail=proc.stderr.strip() or "無法排程安全重載")
    task_id = ""
    try:
        task_id = json.loads(proc.stdout).get("task_id", "")
    except Exception:
        pass
    return {
        "status": "scheduled",
        "task_id": task_id,
        "message": "已排程安全重載，將於語音空檔自動重啟 Mac mini 後端。",
    }

@app.get("/api/demands")
def get_demands():
    """查看已記錄的需求日誌清單"""
    if not settings.DEMANDS_LOG_PATH.exists():
        return {"demands": []}
    
    demands = []
    with open(settings.DEMANDS_LOG_PATH, "r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                try:
                    demands.append(json.loads(line))
                except Exception:
                    pass
    return {"demands": demands}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host=settings.HOST, port=settings.PORT, reload=True)
