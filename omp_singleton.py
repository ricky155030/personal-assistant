"""OMP (Oh-My-Pi) Brain Engine implementation conforming to BaseBrainEngine."""

from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from datetime import datetime, timezone, timedelta
from typing import Generator, List, Optional, Tuple

from brain_engine import BaseBrainEngine, clean_query_for_history
from config import settings
from widget_html_utils import extract_rich_blocks


_clean_query_for_history = clean_query_for_history

OMP_STREAM_IDLE_TIMEOUT_SEC = max(30.0, float(os.getenv("OMP_STREAM_IDLE_TIMEOUT_SEC", "300")))
OMP_STREAM_MAX_TOTAL_SEC = max(OMP_STREAM_IDLE_TIMEOUT_SEC, float(os.getenv("OMP_STREAM_MAX_TOTAL_SEC", "1800")))


def _finalize_reply_and_metadata(raw_reply: str, metadata: dict) -> str:
    """抽離 <widget_html> 與 <image_urls> 區塊並寫入 metadata，避免原始標籤污染 history.jsonl。"""
    clean_reply, widget_html, image_urls = extract_rich_blocks(raw_reply)
    if widget_html:
        metadata["widget_html"] = widget_html
    if image_urls:
        metadata["image_urls"] = image_urls
    return clean_reply.strip()


def _merge_thought_and_narration(thought_parts: List[str], narration_parts: List[str]) -> str:
    """合併模型原生思考鏈與工具呼叫前的過渡性旁白，供思考區與歷史 metadata 保存。"""
    segments: List[str] = []
    raw_thought = "".join(thought_parts).strip()
    if raw_thought:
        segments.append(raw_thought)
    cleaned_narrations = [p.strip() for p in narration_parts if p and p.strip()]
    if cleaned_narrations:
        segments.append("\n\n".join(cleaned_narrations))
    return "\n\n".join(segments).strip()


def _quick_replies_for(clean_reply: str, user_query: str = "", was_cancelled: bool = False) -> List[str]:
    """與 agy 同規格的候選回覆：取消/空回覆直接回空，否則 lazy 復用 agy 輕量判斷。"""
    if was_cancelled or not clean_reply:
        return []
    try:
        from agy_singleton import extract_quick_replies
        return extract_quick_replies(clean_reply, user_query=user_query) or []
    except Exception:
        return []


def _estimate_omp_turn_cost(model: str, usage: Optional[dict]) -> float:
    """依據模型定價與 Token 用量估算單輪花費 (USD)，優先復用 agy_singleton 定價表。"""
    if not usage:
        return 0.0
    try:
        from agy_singleton import _estimate_turn_cost_usd
        return _estimate_turn_cost_usd(model, usage)
    except Exception:
        inp = max(0, int(usage.get("input_tokens", 0) or 0))
        c_read = max(0, int(usage.get("cached_read_tokens", 0) or 0))
        out = max(0, int(usage.get("output_tokens", 0) or 0))
        thought = max(0, int(usage.get("thought_tokens", 0) or 0))
        return round((inp * 2.00 + c_read * 0.20 + (out + thought) * 12.00) / 1_000_000.0, 6)


def _format_metadata_thinking_level(raw_level: Optional[str], active_level: Optional[str] = None) -> str:
    """標準化寫入 metadata 的思考深度標籤（low / med / high / xhigh 等）。"""
    val = (active_level or raw_level or "med").strip().lower()
    if ":" in val:
        val = val.split(":", 1)[1].strip()
    if val == "medium":
        return "med"
    if val == "max":
        return "xhigh"
    return val or "med"



def _load_agents_md_text() -> str:
    try:
        agents_path = settings.BASE_DIR / "AGENTS.md"
        if agents_path.exists():
            return agents_path.read_text(encoding="utf-8").strip()
    except Exception:
        pass
    return ""
DEFAULT_OMP_MODELS: List[dict] = [
    {"id": "Gemini-GW-1/gemini-4-hydrogen", "label": "Gemini 4 Hydrogen (GW-1)", "thinking_levels": ["low", "med", "high"]},
    {"id": "Gemini-GW-1/gemini-4-neon", "label": "Gemini 4 Neon (GW-1)", "thinking_levels": ["low", "med", "high"]},
]

OMP_ALLOWED_MODEL_IDS = frozenset({"gemini-4-hydrogen", "gemini-4-neon"})
OMP_ALLOWED_NVIDIA_MODEL_IDS = ("z-ai/glm-5.3", "z-ai/glm-5.3-flash")


def _parse_omp_models_yml_fallback(text: str) -> dict:
    """Minimal fallback parser for ~/.omp/agent/models.yml when PyYAML is unavailable."""
    providers: dict = {}
    in_providers = False
    cur_provider: Optional[str] = None
    in_models = False
    cur_model: Optional[dict] = None
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        if indent == 0:
            in_providers = stripped == "providers:"
            cur_provider = None
            in_models = False
            cur_model = None
            continue
        if not in_providers:
            continue
        if indent == 2 and stripped.endswith(":"):
            cur_provider = stripped[:-1].strip()
            providers[cur_provider] = {"models": []}
            in_models = False
            cur_model = None
        elif cur_provider and indent == 4:
            if stripped == "models:":
                in_models = True
            else:
                in_models = False
                if ":" in stripped:
                    k, v = stripped.split(":", 1)
                    providers[cur_provider][k.strip()] = v.strip().strip("\"'")
            cur_model = None
        elif cur_provider and in_models:
            if stripped.startswith("- "):
                cur_model = {}
                providers[cur_provider]["models"].append(cur_model)
                rest = stripped[2:].strip()
                if ":" in rest:
                    k, v = rest.split(":", 1)
                    cur_model[k.strip()] = v.strip().strip("\"'")
            elif cur_model is not None and ":" in stripped and indent >= 8:
                k, v = stripped.split(":", 1)
                cur_model[k.strip()] = v.strip().strip("\"'")
    return {"providers": providers}


def _read_omp_models_yml_providers(models_yml_path: Optional[Path] = None) -> dict:
    """Read `providers` mapping from ~/.omp/agent/models.yml (or OMP_MODELS_YML)."""
    env_path = os.getenv("OMP_MODELS_YML", "").strip()
    path = models_yml_path or (Path(env_path) if env_path else (Path.home() / ".omp" / "agent" / "models.yml"))
    if not path.exists():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
        try:
            import yaml  # type: ignore

            data = yaml.safe_load(text) or {}
        except ImportError:
            data = _parse_omp_models_yml_fallback(text)
    except Exception:
        return {}
    providers = data.get("providers") if isinstance(data, dict) else None
    return providers if isinstance(providers, dict) else {}


def _load_models_from_omp_yml(models_yml_path: Optional[Path] = None) -> List[dict]:
    """Discover allowed models under `gemini-gw-*` providers from ~/.omp/agent/models.yml."""
    providers = _read_omp_models_yml_providers(models_yml_path)
    if not providers:
        return []

    models: List[dict] = []
    for provider_name, provider_cfg in providers.items():
        pname = str(provider_name or "").strip()
        if not pname.lower().startswith("gemini-gw-"):
            continue
        if not isinstance(provider_cfg, dict):
            continue
        for entry in provider_cfg.get("models") or []:
            if not isinstance(entry, dict):
                continue
            mid = str(entry.get("id") or "").strip()
            if not mid or mid.lower() not in OMP_ALLOWED_MODEL_IDS:
                continue
            label = str(entry.get("name") or "").strip() or f"{mid} ({pname})"
            models.append(
                {
                    "id": f"{pname}/{mid}",
                    "label": label,
                    "thinking_levels": ["low", "med", "high"],
                }
            )
    return models


def get_gemini_gw_endpoints(models_yml_path: Optional[Path] = None) -> List[dict]:
    """Return status endpoints for all configured `gemini-gw-*` providers."""
    providers = _read_omp_models_yml_providers(models_yml_path)
    endpoints: List[dict] = []
    for provider_name, provider_cfg in sorted(providers.items(), key=lambda kv: str(kv[0]).lower()):
        pname = str(provider_name or "").strip()
        if not pname.lower().startswith("gemini-gw-") or not isinstance(provider_cfg, dict):
            continue
        base_url = str(provider_cfg.get("baseUrl") or "").strip().rstrip("/")
        if not base_url:
            continue
        if base_url.endswith("/v1"):
            status_url = f"{base_url}/status"
        else:
            status_url = f"{base_url}/v1/status"
        short_label = pname[7:] if pname.lower().startswith("gemini-") else pname
        endpoints.append({
            "id": pname,
            "label": short_label,
            "status_url": status_url,
        })
    return endpoints


def _load_nvidia_models_from_db(models_db_path: Optional[Path] = None) -> List[dict]:
    """Discover allowed GLM models under `nvidia` provider from ~/.omp/agent/models.db."""
    env_db = os.getenv("OMP_MODELS_DB", "").strip()
    path = models_db_path or (Path(env_db) if env_db else (Path.home() / ".omp" / "agent" / "models.db"))
    if not path.exists():
        return []
    try:
        import sqlite3
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2.0)
        try:
            rows = conn.execute(
                "SELECT models FROM model_cache WHERE lower(provider_id) = 'nvidia'"
            ).fetchall()
        finally:
            conn.close()
    except Exception:
        return []

    by_id: dict[str, str] = {}
    allowed_set = {m.lower() for m in OMP_ALLOWED_NVIDIA_MODEL_IDS}
    for (raw_models,) in rows:
        try:
            items = json.loads(raw_models or "[]")
        except Exception:
            continue
        if not isinstance(items, list):
            continue
        for entry in items:
            if not isinstance(entry, dict):
                continue
            mid = str(entry.get("id") or "").strip()
            if not mid or mid.lower() not in allowed_set:
                continue
            label = str(entry.get("name") or "").strip() or mid
            if mid.lower() not in by_id:
                by_id[mid.lower()] = label

    models: List[dict] = []
    for target_mid in OMP_ALLOWED_NVIDIA_MODEL_IDS:
        label = by_id.get(target_mid.lower())
        if not label:
            continue
        models.append(
            {
                "id": f"nvidia/{target_mid}",
                "label": f"{label} (NVIDIA)",
                "thinking_levels": ["low", "med", "high"],
            }
        )
    return models


def _load_curated_omp_models() -> List[dict]:
    raw = os.getenv("OMP_CURATED_MODELS", "").strip()
    if raw:
        models: List[dict] = []
        for entry in raw.split(","):
            item = entry.strip()
            if not item:
                continue
            if "|" in item:
                mid, label = item.split("|", 1)
                models.append({
                    "id": mid.strip(),
                    "label": label.strip() or mid.strip(),
                    "thinking_levels": ["low", "med", "high"],
                })
            else:
                models.append({"id": item, "label": item, "thinking_levels": ["low", "med", "high"]})
        if models:
            return models
    discovered = _load_models_from_omp_yml()
    base_models = discovered if discovered else [dict(m) for m in DEFAULT_OMP_MODELS]
    if os.getenv("OMP_MODELS_DB", "").strip() or not os.getenv("OMP_MODELS_YML", "").strip():
        seen_ids = {m["id"] for m in base_models}
        for nm in _load_nvidia_models_from_db():
            if nm["id"] not in seen_ids:
                base_models.append(nm)
                seen_ids.add(nm["id"])
    return base_models
from gateway_tag_utils import (
    ensure_omp_gateway_tag_agent_dir as _ensure_omp_gateway_tag_agent_dir,
    resolve_gateway_tag_for_brain as _resolve_gateway_tag_for_brain,
)


def _build_omp_subprocess_env(tag: Optional[str] = None, base_env: Optional[dict] = None) -> dict:
    env = dict(base_env if base_env is not None else os.environ)
    eff_tag = (tag or _resolve_gateway_tag_for_brain()).strip()[:64]
    if eff_tag:
        env["OMP_GATEWAY_TAG"] = eff_tag
        overlay_dir = _ensure_omp_gateway_tag_agent_dir(eff_tag)
        if overlay_dir:
            env["PI_CODING_AGENT_DIR"] = overlay_dir
    return env


class OmpResidentWorker:
    """常駐 omp acp 進程（與 agy 同協定）：開機啟動、長連線問答、毫秒級取消。"""
    def __init__(self, model: str) -> None:
        self.model = model
        self.thinking_level: Optional[str] = None
        self.proc: Optional[subprocess.Popen] = None
        self.session_id: Optional[str] = None
        self.lock = threading.RLock()
        self._stdin_lock = threading.Lock()
        self._rpc_id_lock = threading.Lock()
        self._rpc_seq = 0
        self._active_turn_id: Optional[int] = None
        self._cancel_requested = False
        self._is_ready = False
        self.last_tokens = 0
        self.last_usage: dict = {}
        self.last_cost_usd = 0.0
        self.last_active_time = time.time()
        self.cwd = str(settings.BASE_DIR)
        self.session_state_path = settings.DATA_DIR / "omp_acp_session.json"
        self.stderr_file = None
        self.stdout_queue: queue.Queue = queue.Queue()
        self.reader_thread: Optional[threading.Thread] = None
        self._last_failed_fingerprint: Optional[str] = None
        self._last_failed_media_paths: List[str] = []

    def _next_rpc_id(self) -> int:
        with self._rpc_id_lock:
            self._rpc_seq += 1
            return self._rpc_seq

    def _send_rpc(self, payload: dict) -> None:
        with self._stdin_lock:
            if self.proc is None or self.proc.stdin is None or self.proc.poll() is not None:
                raise RuntimeError("OMP ACP stdin 不可用")
            self.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()

    def _wait_for_rpc_response(self, req_id: int, timeout: float = 30.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            remaining = max(0.1, min(1.0, deadline - time.time()))
            try:
                msg = self.stdout_queue.get(timeout=remaining)
            except queue.Empty:
                continue
            if msg is None:
                raise RuntimeError("OMP ACP 輸出意外關閉")
            if msg.get("id") == req_id and ("result" in msg or "error" in msg):
                if "error" in msg:
                    raise RuntimeError(f"OMP ACP 回應錯誤 (id={req_id}): {msg['error']}")
                return msg
        raise TimeoutError(f"等待 OMP ACP 回應逾時 id={req_id}")

    def _load_saved_session(self) -> Optional[dict]:
        try:
            if self.session_state_path.exists():
                data = json.loads(self.session_state_path.read_text(encoding="utf-8"))
                if data.get("session_id"):
                    return data
        except Exception as ex:
            print(f"[OmpResident] ⚠️ 讀取 omp_acp_session.json 失敗: {ex}")
        return None

    def _save_session_state(self) -> None:
        if not self.session_id:
            return
        try:
            self.session_state_path.parent.mkdir(parents=True, exist_ok=True)
            self.session_state_path.write_text(
                json.dumps(
                    {
                        "session_id": self.session_id,
                        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                        "last_tokens": self.last_tokens,
                        "last_model": self.model,
                        "last_thinking_level": self.thinking_level,
                        "last_usage": self.last_usage,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        except Exception as ex:
            print(f"[OmpResident] ⚠️ 儲存 omp_acp_session.json 失敗: {ex}")

    def _clear_saved_session(self) -> None:
        try:
            self.session_state_path.unlink(missing_ok=True)
        except Exception:
            pass

    @property
    def is_busy(self) -> bool:
        return self._active_turn_id is not None

    @staticmethod
    def _resolve_omp_bin() -> Optional[str]:
        return shutil.which("omp") or (
            str(Path.home() / ".local" / "bin" / "omp")
            if (Path.home() / ".local" / "bin" / "omp").exists()
            else None
        )

    def start(self, force_new_session: bool = False) -> None:
        with self.lock:
            self._start_unlocked(force_new_session=force_new_session)

    def _start_unlocked(self, force_new_session: bool = False) -> None:
        if self.proc is not None and self.proc.poll() is None:
            if self._is_ready and not force_new_session:
                return
            try:
                self.proc.terminate()
                self.proc.wait(timeout=2)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
            self.proc = None
            self._is_ready = False
        if force_new_session:
            self._clear_saved_session()
            self._agents_injected = False
        omp_bin = self._resolve_omp_bin()
        if not omp_bin:
            print("[OmpResident] ❌ 找不到 omp 執行檔，無法啟動常駐進程")
            return
        print(f"[OmpResident] 🚀 正在啟動 omp acp 常駐進程 (模型: {self.model})...")
        t0 = time.time()
        stderr_log_path = Path(self.cwd) / "data" / "omp_acp.stderr.log"
        stderr_log_path.parent.mkdir(parents=True, exist_ok=True)
        if self.stderr_file and not self.stderr_file.closed:
            try:
                self.stderr_file.close()
            except Exception:
                pass
        self.stderr_file = open(stderr_log_path, "a", encoding="utf-8")
        self.proc = subprocess.Popen(
            [omp_bin, "acp"] if not self.model else [omp_bin, "--model", self.model, "acp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.stderr_file,
            text=True,
            bufsize=1,
            cwd=self.cwd,
            env=_build_omp_subprocess_env(),
        )
        self._active_turn_id = None
        self._cancel_requested = False
        # 每次重啟建立獨立 stdout_queue，避免舊 _reader 結束時放入 None 毒害新進程的握手佇列
        proc_queue: queue.Queue = queue.Queue()
        self.stdout_queue = proc_queue

        def _reader(proc, out_q) -> None:
            try:
                for raw_line in iter(proc.stdout.readline, ""):
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except Exception:
                        continue
                    if "method" in msg and "id" in msg and "result" not in msg and "error" not in msg:
                        method = msg.get("method", "")
                        req_id = msg.get("id")
                        if method == "session/request_permission":
                            options = (msg.get("params") or {}).get("options") or []
                            option_id = "allow"
                            for opt in options:
                                if isinstance(opt, dict):
                                    oid = str(opt.get("optionId") or "")
                                    kind = str(opt.get("kind") or "")
                                    if "allow" in kind or "allow" in oid:
                                        option_id = oid or "allow"
                                        break
                            result_payload = {"outcome": {"outcome": "selected", "optionId": option_id}}
                        else:
                            result_payload = {}
                        try:
                            self._send_rpc({"jsonrpc": "2.0", "id": req_id, "result": result_payload})
                        except Exception:
                            pass
                        continue
                    out_q.put(msg)
            except Exception:
                pass
            finally:
                out_q.put(None)

        self.reader_thread = threading.Thread(
            target=_reader, args=(self.proc, proc_queue), daemon=True
        )
        self.reader_thread.start()
        try:
            init_id = self._next_rpc_id()
            self._send_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": init_id,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": 1,
                        "clientInfo": {"name": "macmini-assistant-omp", "version": "2.0"},
                    },
                }
            )
            self._wait_for_rpc_response(init_id, timeout=30.0)
            resumed = False
            saved = None if force_new_session else self._load_saved_session()
            if saved and saved.get("session_id"):
                try:
                    resume_id = self._next_rpc_id()
                    self._send_rpc(
                        {
                            "jsonrpc": "2.0",
                            "id": resume_id,
                            "method": "session/resume",
                            "params": {
                                "sessionId": saved["session_id"],
                                "cwd": self.cwd,
                                "mcpServers": [],
                            },
                        }
                    )
                    resume_resp = self._wait_for_rpc_response(resume_id, timeout=20.0)
                    self.session_id = resume_resp.get("result", {}).get("sessionId") or saved["session_id"]
                    self.last_tokens = int(saved.get("last_tokens", 0) or 0)
                    self.last_usage = dict(saved.get("last_usage", {}) or {})
                    resumed = True
                except Exception as resume_err:
                    print(f"[OmpResident] ℹ️ 無法恢復舊 Session，將建立新 Session: {resume_err}")
            if not resumed:
                new_id = self._next_rpc_id()
                self._send_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": new_id,
                        "method": "session/new",
                        "params": {"cwd": self.cwd, "mcpServers": []},
                    }
                )
                new_resp = self._wait_for_rpc_response(new_id, timeout=45.0)
                self.session_id = new_resp.get("result", {}).get("sessionId")
                self.last_tokens = 0
                self.last_usage = {}
                self.last_cost_usd = 0.0
            if not self.session_id:
                raise RuntimeError("OMP ACP 未能取得有效 sessionId")
            self.thinking_level = None
            self._is_ready = True
            self._set_model_unlocked(self.model, force=True, log_switch=False)
            elapsed = time.time() - t0
            self._save_session_state()
            print(
                f"[OmpResident] ✅ 常駐進程就緒！耗時 {elapsed:.2f}s | Session: {self.session_id[:8]} | 模型: {self.model}"
            )
        except Exception as ex:
            print(f"[OmpResident] ❌ 啟動失敗：{ex}")
            try:
                if self.proc:
                    self.proc.kill()
            except Exception:
                pass
            self.proc = None
            self._is_ready = False

    def _run_internal_prompt(self, prompt_text: str, timeout: float = 60.0) -> str:
        """透過常駐 ACP 發送內部指令並收集文字回覆（不寫入對話歷史）。"""
        if not self._is_ready or not self.session_id or self.proc is None or self.proc.poll() is not None:
            return ""
        while not self.stdout_queue.empty():
            try:
                self.stdout_queue.get_nowait()
            except queue.Empty:
                break
        req_id = self._next_rpc_id()
        self._send_rpc(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "session/prompt",
                "params": {"sessionId": self.session_id, "prompt": [{"type": "text", "text": prompt_text}]},
            }
        )
        collected: List[str] = []
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                msg = self.stdout_queue.get(timeout=1.0)
            except queue.Empty:
                continue
            if msg is None:
                break
            if msg.get("id") == req_id and ("result" in msg or "error" in msg):
                break
            if msg.get("method") == "session/update":
                params = msg.get("params", {}) or {}
                if params.get("sessionId") != self.session_id:
                    continue
                update = params.get("update", {}) or {}
                if update.get("sessionUpdate") == "agent_message_chunk":
                    delta = str((update.get("content", {}) or {}).get("text") or "")
                    if delta:
                        collected.append(delta)
        return "".join(collected).strip()

    def _set_model_unlocked(self, target_model: str, log_switch: bool = True, force: bool = False) -> bool:
        if not target_model:
            return False
        if not force and target_model == self.model and self._is_ready:
            return True
        old_model = self.model
        if (
            self.proc is not None
            and self.proc.poll() is None
            and self._is_ready
            and self.session_id
            and not self.is_busy
        ):
            switched = False
            try:
                req_id = self._next_rpc_id()
                self._send_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "method": "session/set_config_option",
                        "params": {
                            "sessionId": self.session_id,
                            "configId": "model",
                            "value": target_model,
                        },
                    }
                )
                self._wait_for_rpc_response(req_id, timeout=15.0)
                switched = True
            except Exception as cfg_ex:
                print(f"[OmpResident] ℹ️ set_config_option(model) 失敗，改用 /switch: {cfg_ex}")
            if not switched:
                try:
                    switch_out = self._run_internal_prompt(f"/switch {target_model}", timeout=60.0)
                except Exception as ex:
                    print(f"[OmpResident] ⚠️ /switch 指令發送失敗: {ex}")
                    return False
                if "Failed to switch" in switch_out or "No API key" in switch_out:
                    print(f"[OmpResident] ⚠️ 模型切換失敗，沿用 {old_model}: {switch_out[:120]}")
                    return False
            self.model = target_model
            self.thinking_level = None
            self._save_session_state()
            if log_switch:
                print(f"[OmpResident] 🔀 同 Session 模型切換: {old_model} ➔ {target_model}")
            return True
        self.model = target_model
        self.thinking_level = None
        if log_switch:
            print(f"[OmpResident] 🔀 常駐模型切換: {old_model} ➔ {target_model}")
        return self._is_ready

    @staticmethod
    def _normalize_thinking_level(level: Optional[str]) -> Optional[str]:
        if not level:
            return None
        norm = str(level).strip().lower()
        if ":" in norm:
            norm = norm.split(":", 1)[1].strip()
        mapping = {
            "off": "off",
            "none": "off",
            "minimal": "minimal",
            "low": "low",
            "med": "medium",
            "medium": "medium",
            "high": "high",
            "xhigh": "xhigh",
            "max": "xhigh",
            "auto": "auto",
        }
        return mapping.get(norm)

    def _set_thinking_level_unlocked(self, level: Optional[str], log_switch: bool = True) -> bool:
        target = self._normalize_thinking_level(level)
        if not target:
            return False
        if target == self.thinking_level and self._is_ready:
            return True
        if (
            self.proc is not None
            and self.proc.poll() is None
            and self._is_ready
            and self.session_id
            and not self.is_busy
        ):
            old_level = self.thinking_level
            try:
                req_id = self._next_rpc_id()
                self._send_rpc(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "method": "session/set_config_option",
                        "params": {
                            "sessionId": self.session_id,
                            "configId": "thinking",
                            "value": target,
                        },
                    }
                )
                self._wait_for_rpc_response(req_id, timeout=15.0)
                self.thinking_level = target
                self._save_session_state()
                if log_switch and old_level != target:
                    print(f"[OmpResident] 🧠 同 Session 思考程度切換: {old_level or 'default'} ➔ {target}")
                return True
            except Exception as ex:
                print(f"[OmpResident] ⚠️ 思考程度切換失敗 ({target}): {ex}")
                return False
        return False

    def stop(self) -> None:
        with self.lock:
            if self.proc:
                try:
                    self.proc.terminate()
                    self.proc.wait(timeout=2)
                except Exception:
                    try:
                        self.proc.kill()
                    except Exception:
                        pass
            self.proc = None
            self._is_ready = False
            self._active_turn_id = None

    def restart(self, force_new_session: bool = True) -> None:
        with self.lock:
            if self.proc:
                try:
                    self.proc.terminate()
                    self.proc.wait(timeout=2)
                except Exception:
                    try:
                        self.proc.kill()
                    except Exception:
                        pass
            self.proc = None
            self._is_ready = False
            self._active_turn_id = None
            self._start_unlocked(force_new_session=force_new_session)

    def cancel_current_turn(self) -> bool:
        if not self._is_ready or self.proc is None or self.proc.poll() is not None:
            return False
        if self._active_turn_id is None:
            return False
        try:
            self._cancel_requested = True
            self._send_rpc(
                {
                    "jsonrpc": "2.0",
                    "method": "session/cancel",
                    "params": {"sessionId": self.session_id},
                }
            )
            print(f"[OmpResident] 🛑 已發送 session/cancel (turn_id={self._active_turn_id})")
            return True
        except Exception as ex:
            print(f"[OmpResident] ⚠️ 發送 session/cancel 失敗: {ex}")
            return False

    def compact_session(self, timeout: float = 45.0) -> dict:
        """
        執行 ACP 原生 `/compact` 無損上下文壓縮：
        - 在不中斷當前 Session ID 的前提下，由 OMP 底層將歷史長對話精煉壓縮
        - 釋放 Context Window Token 空間並更新最新 Token 用量
        """
        if self.is_busy:
            return {"success": False, "error": "助理目前正在處理對話中，請稍候再執行壓縮。"}

        with self.lock:
            if not self._is_ready or not self.session_id or self.proc is None or self.proc.poll() is not None:
                self._start_unlocked(force_new_session=False)
                if not self._is_ready or not self.session_id:
                    return {"success": False, "error": "OMP ACP 大腦尚未就緒"}

            before_tokens = int(self.last_tokens or 0)
            while not self.stdout_queue.empty():
                try:
                    self.stdout_queue.get_nowait()
                except queue.Empty:
                    break

            req_id = self._next_rpc_id()
            self._active_turn_id = req_id
            t0 = time.perf_counter()
            try:
                self._send_rpc({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "method": "session/prompt",
                    "params": {
                        "sessionId": self.session_id,
                        "prompt": [{"type": "text", "text": "/compact"}],
                    },
                })
                deadline = time.time() + timeout
                resp = None
                latest_used_tokens = 0
                compact_summary_text = ""
                while time.time() < deadline:
                    remaining = max(0.1, min(1.0, deadline - time.time()))
                    try:
                        msg = self.stdout_queue.get(timeout=remaining)
                    except queue.Empty:
                        if self.proc is None or self.proc.poll() is not None:
                            raise RuntimeError("OMP ACP 進程意外中斷")
                        continue
                    if msg is None:
                        raise RuntimeError("OMP ACP 輸出意外關閉")
                    if msg.get("method") == "session/update":
                        params = msg.get("params", {}) or {}
                        if params.get("sessionId") == self.session_id:
                            update = params.get("update", {}) or {}
                            kind = str(update.get("sessionUpdate") or "")
                            if kind == "usage_update":
                                try:
                                    used = int(update.get("used") or 0)
                                    if used > 0:
                                        latest_used_tokens = used
                                except (TypeError, ValueError):
                                    pass
                            elif kind == "agent_message_chunk":
                                content = update.get("content", {}) or {}
                                delta = str(content.get("text") or "")
                                if delta:
                                    compact_summary_text += delta
                        continue
                    if msg.get("id") == req_id and ("result" in msg or "error" in msg):
                        if "error" in msg:
                            raise RuntimeError(f"OMP ACP 回應錯誤 (id={req_id}): {msg['error']}")
                        resp = msg
                        break
                if resp is None:
                    raise TimeoutError(f"等待 OMP ACP 回應逾時 id={req_id}")

                elapsed = round(time.perf_counter() - t0, 2)
                res = (resp.get("result") or {})
                raw_usage = res.get("usage") or {}

                # omp acp 執行 /compact 時不會送出 usage_update 與 result.usage，
                # 而是在 agent_message_chunk 回傳 "Compaction complete. Tokens: <before> -> <after> (saved <saved>)."
                parsed_before_tokens = 0
                parsed_after_tokens = 0
                if compact_summary_text:
                    m_compact = re.search(
                        r"Tokens:\s*([\d,]+)\s*(?:->|➔|→)\s*([\d,]+)",
                        compact_summary_text,
                    )
                    if m_compact:
                        try:
                            parsed_before_tokens = int(m_compact.group(1).replace(",", ""))
                            parsed_after_tokens = int(m_compact.group(2).replace(",", ""))
                        except ValueError:
                            parsed_before_tokens = 0
                            parsed_after_tokens = 0

                if parsed_before_tokens > 0:
                    before_tokens = parsed_before_tokens

                if raw_usage:
                    in_tok = int(raw_usage.get("inputTokens", 0) or 0)
                    out_tok = int(raw_usage.get("outputTokens", 0) or 0)
                    thought_tok = int(raw_usage.get("thoughtTokens", 0) or 0)
                    cache_tok = int(raw_usage.get("cachedReadTokens", 0) or 0)
                    total_tok = int(raw_usage.get("totalTokens", 0) or 0) or (
                        in_tok + out_tok + thought_tok + cache_tok
                    )
                    mapped_usage = {
                        "input_tokens": in_tok,
                        "output_tokens": out_tok,
                        "thought_tokens": thought_tok,
                        "cached_read_tokens": cache_tok,
                        "total_tokens": total_tok,
                    }
                    self.last_usage = mapped_usage
                    new_tokens = (
                        parsed_after_tokens
                        if parsed_after_tokens > 0
                        else (latest_used_tokens if latest_used_tokens > 0 else (total_tok or in_tok))
                    )
                    if new_tokens > 0:
                        self.last_tokens = new_tokens
                    self.last_usage["context_tokens"] = self.last_tokens
                else:
                    new_tokens = parsed_after_tokens if parsed_after_tokens > 0 else latest_used_tokens
                    if new_tokens > 0:
                        self.last_tokens = new_tokens
                        self.last_usage = {
                            "total_tokens": new_tokens,
                            "context_tokens": new_tokens,
                        }

                self._save_session_state()
                after_tokens = int(self.last_tokens or 0)
                print(
                    f"[OmpResident] 🧹 ACP 原生 /compact 壓縮完成！耗時 {elapsed}s | Tokens: {before_tokens:,} ➔ {after_tokens:,}"
                )
                result_payload = {
                    "success": True,
                    "session_id": self.session_id,
                    "before_tokens": before_tokens,
                    "after_tokens": after_tokens,
                    "elapsed_sec": elapsed,
                }
                if compact_summary_text.strip():
                    result_payload["message"] = compact_summary_text.strip()
                return result_payload
            except Exception as e:
                print(f"[OmpResident] ⚠️ 執行 /compact 失敗: {e}")
                return {"success": False, "error": str(e)}
            finally:
                self._active_turn_id = None
                self.last_active_time = time.time()

    @staticmethod
    def _compute_media_hashes(media: Optional[List[dict]] = None) -> List[str]:
        hashes: List[str] = []
        if not media:
            return hashes
        for item in media:
            if not isinstance(item, dict):
                continue
            preset = str(item.get("sha256") or "").strip()
            if preset:
                hashes.append(preset)
                continue
            uri = str(item.get("uri") or "").strip()
            if uri:
                p = Path(uri.replace("file://", ""))
                if p.exists():
                    try:
                        hashes.append(hashlib.sha256(p.read_bytes()).hexdigest()[:16])
                        continue
                    except Exception:
                        pass
                hashes.append(str(p))
                continue
            b64_data = str(item.get("data_base64") or item.get("data") or "").strip()
            if b64_data:
                hashes.append(hashlib.sha256(b64_data.encode("utf-8")).hexdigest()[:16])
        return hashes

    @staticmethod
    def _normalize_retry_query(query: str) -> str:
        lines = []
        for line in (query or "").splitlines():
            s = line.strip()
            if not s or s.startswith("🖼️ 圖片："):
                continue
            lines.append(s)
        return "\n".join(lines).strip()

    @classmethod
    def _build_request_fingerprint(cls, query: str, media: Optional[List[dict]] = None) -> str:
        norm_q = cls._normalize_retry_query(query)
        media_hashes = cls._compute_media_hashes(media)
        payload = json.dumps({"q": norm_q, "media": media_hashes}, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @staticmethod
    def _dedupe_retry_image_prompt(query: str, media: Optional[List[dict]] = None, is_retry_match: bool = False) -> str:
        text = query or "你好"
        if not is_retry_match:
            return text
        reused_paths: List[str] = []
        if media:
            for item in media:
                if isinstance(item, dict) and item.get("uri"):
                    reused_paths.append(str(Path(str(item["uri"]).replace("file://", "")).resolve()))
        kept_lines = [line for line in text.splitlines() if not line.strip().startswith("🖼️ 圖片：")]
        base_text = "\n".join(kept_lines).strip() or "你好"
        if reused_paths:
            joined = "、".join(reused_paths)
            return f"{base_text}\n\n（重試沿用前次圖片路徑，略過重複注入：{joined}）"
        return base_text

    @staticmethod
    def _build_prompt_blocks(query: str, media: Optional[List[dict]] = None) -> List[dict]:
        # 圖片改以內容雜湊本機路徑參考傳遞，由大腦按需以 read 工具讀取，不再塞入 Base64 image block
        return [{"type": "text", "text": query or "你好"}]
    def send_query_stream(
        self,
        query: str,
        media: Optional[List[dict]] = None,
        level: Optional[str] = None,
        model_override: Optional[str] = None,
    ) -> Generator[Tuple[str, str], None, dict]:
        with self.lock:
            if not self._is_ready or self.proc is None or self.proc.poll() is not None or not self.session_id:
                self._start_unlocked(force_new_session=False)
            if not self._is_ready or self.proc is None or not self.session_id:
                yield ("text", "OMP 常駐進程未就緒，請稍後重試。")
                return {"status": "ERROR", "error": "process_not_ready"}
            target_model = (model_override or "").strip() or self.model
            if target_model != self.model:
                self._set_model_unlocked(target_model, log_switch=True)
            else:
                self.model = target_model
            if level:
                self._set_thinking_level_unlocked(level, log_switch=True)
            while not self.stdout_queue.empty():
                try:
                    self.stdout_queue.get_nowait()
                except queue.Empty:
                    break
            req_id = self._next_rpc_id()
            self._active_turn_id = req_id
            self._cancel_requested = False
            # omp acp 啟動時已自動由 cwd 載入專案 AGENTS.md 至系統 <repo-rules>，不再重複注入 [USER] 訊息
            req_fingerprint = self._build_request_fingerprint(query, media)
            is_retry_match = bool(self._last_failed_fingerprint and self._last_failed_fingerprint == req_fingerprint)
            prompt_text = self._dedupe_retry_image_prompt(query, media=media, is_retry_match=is_retry_match)
            self._send_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "method": "session/prompt",
                    "params": {"sessionId": self.session_id, "prompt": self._build_prompt_blocks(prompt_text, media)},
                }
            )
        start_t = time.perf_counter()
        last_activity_t = start_t
        last_heartbeat_t = start_t
        first_token_t: Optional[float] = None
        stage_reply_parts: List[str] = []
        pre_tool_narration_parts: List[str] = []
        thought_parts: List[str] = []
        turn_usage: dict = {}
        turn_cost_usd = 0.0
        was_cancelled = False
        timed_out = False
        timeout_reason = ""
        timed_out_by_idle = False
        turn_succeeded = False
        tool_calls_count = 0
        tool_labels_by_id: dict[str, str] = {}
        idle_limit = float(OMP_STREAM_IDLE_TIMEOUT_SEC)
        max_total_limit = float(OMP_STREAM_MAX_TOTAL_SEC)

        def _demote_stage_narration() -> None:
            if stage_reply_parts:
                text = "".join(stage_reply_parts).strip()
                stage_reply_parts.clear()
                if text:
                    pre_tool_narration_parts.append(text)

        try:
            while True:
                if self._cancel_requested:
                    was_cancelled = True
                    break
                try:
                    msg = self.stdout_queue.get(timeout=1.0)
                except queue.Empty:
                    if self.proc is None or self.proc.poll() is not None:
                        break
                    now_hb = time.perf_counter()
                    idle_elapsed = now_hb - last_activity_t
                    total_elapsed = now_hb - start_t
                    if idle_elapsed >= idle_limit or total_elapsed >= max_total_limit:
                        timed_out = True
                        timed_out_by_idle = idle_elapsed >= idle_limit
                        timeout_reason = (
                            f"無活動達 {idle_elapsed:.0f}s"
                            if timed_out_by_idle
                            else f"總執行時長達 {total_elapsed:.0f}s"
                        )
                        print(
                            f"[OmpResident] ⚠️ 串流逾時 ({timeout_reason}, idle_limit={idle_limit:.0f}s, max_total={max_total_limit:.0f}s)，主動中止本輪..."
                        )
                        try:
                            self._send_rpc(
                                {
                                    "jsonrpc": "2.0",
                                    "method": "session/cancel",
                                    "params": {"sessionId": self.session_id},
                                }
                            )
                        except Exception:
                            pass
                        break
                    if now_hb - last_heartbeat_t >= 15.0:
                        last_heartbeat_t = now_hb
                        yield ("heartbeat", "")
                    continue
                if msg is None:
                    break
                if msg.get("id") == req_id and ("result" in msg or "error" in msg):
                    last_activity_t = time.perf_counter()
                    last_heartbeat_t = last_activity_t
                    if "error" in msg:
                        raise RuntimeError(f"OMP ACP prompt 錯誤: {msg['error']}")
                    result = msg.get("result", {}) or {}
                    usage = result.get("usage") or {}
                    if usage:
                        in_tok = int(usage.get("inputTokens", 0) or 0)
                        out_tok = int(usage.get("outputTokens", 0) or 0)
                        thought_tok = int(usage.get("thoughtTokens", 0) or 0)
                        cache_tok = int(usage.get("cachedReadTokens", 0) or 0)
                        total_tok = int(usage.get("totalTokens", 0) or 0) or (
                            in_tok + out_tok + thought_tok + cache_tok
                        )
                        turn_usage = {
                            "input_tokens": in_tok,
                            "output_tokens": out_tok,
                            "thought_tokens": thought_tok,
                            "cached_read_tokens": cache_tok,
                            "total_tokens": total_tok,
                        }
                    if result.get("stopReason") == "cancelled":
                        was_cancelled = True
                    break
                if msg.get("method") == "session/update":
                    params = msg.get("params", {}) or {}
                    if params.get("sessionId") != self.session_id:
                        continue
                    last_activity_t = time.perf_counter()
                    last_heartbeat_t = last_activity_t
                    update = params.get("update", {}) or {}
                    kind = str(update.get("sessionUpdate") or "")
                    if kind == "agent_message_chunk":
                        content = update.get("content", {}) or {}
                        delta = str(content.get("text") or "")
                        if delta:
                            if first_token_t is None:
                                first_token_t = time.perf_counter()
                            stage_reply_parts.append(delta)
                            yield ("text", delta)
                    elif kind in ("agent_thought_chunk", "thought_chunk", "reasoning_chunk"):
                        content = update.get("content", {}) or {}
                        delta = str(content.get("text") or "")
                        if delta:
                            thought_parts.append(delta)
                            yield ("thought", delta)
                    elif kind == "usage_update":
                        try:
                            used = int(update.get("used") or 0)
                            if used > 0:
                                self.last_tokens = used
                        except (TypeError, ValueError):
                            pass
                        cost = update.get("cost") or {}
                        try:
                            if cost.get("amount") is not None:
                                turn_cost_usd = round(float(cost["amount"]), 6)
                        except (TypeError, ValueError):
                            pass
                    elif kind == "tool_call":
                        _demote_stage_narration()
                        tool_calls_count += 1
                        call_id = str(update.get("toolCallId") or update.get("id") or "").strip()
                        label = str(
                            update.get("title")
                            or update.get("toolName")
                            or update.get("name")
                            or "工具"
                        ).strip()
                        if call_id:
                            tool_labels_by_id[call_id] = label
                        status_val = str(update.get("status") or "").lower()
                        if status_val in ("completed", "failed", "cancelled"):
                            yield ("tool_done", f"完成工具：{label[:40]}")
                        else:
                            yield ("status", f"執行工具：{label[:40]}")
                    elif kind == "tool_call_update":
                        _demote_stage_narration()
                        call_id = str(update.get("toolCallId") or update.get("id") or "").strip()
                        raw_label = str(
                            update.get("title")
                            or update.get("toolName")
                            or update.get("name")
                            or ""
                        ).strip()
                        if call_id and raw_label:
                            tool_labels_by_id[call_id] = raw_label
                        label = raw_label or (tool_labels_by_id.get(call_id) if call_id else "") or "工具"
                        status_val = str(update.get("status") or "").lower()
                        if status_val in ("completed", "failed", "cancelled"):
                            yield ("tool_done", f"完成工具：{label[:40]}")
                            if call_id:
                                tool_labels_by_id.pop(call_id, None)
                    elif "tool" in kind:
                        _demote_stage_narration()
                        raw_label = str(
                            update.get("title")
                            or update.get("toolName")
                            or update.get("name")
                            or ""
                        ).strip()
                        status_val = str(update.get("status") or "").lower()
                        if status_val in ("completed", "failed", "cancelled"):
                            yield ("tool_done", f"完成工具：{(raw_label or '工具')[:40]}")
                        elif raw_label:
                            tool_calls_count += 1
                            yield ("status", f"執行工具：{raw_label[:40]}")
        finally:
            with self.lock:
                self._active_turn_id = None
                self.last_active_time = time.time()
                if not turn_succeeded:
                    self._last_failed_fingerprint = req_fingerprint
                    self._last_failed_media_paths = [
                        str(Path(str(m.get("uri")).replace("file://", "")).resolve())
                        for m in (media or [])
                        if isinstance(m, dict) and m.get("uri")
                    ]
        total_latency = time.perf_counter() - start_t
        ttft = (first_token_t - start_t) if first_token_t else total_latency
        full_thought = _merge_thought_and_narration(thought_parts, pre_tool_narration_parts)
        if turn_usage and turn_usage.get("total_tokens"):
            self.last_tokens = int(turn_usage["total_tokens"])
        self.last_usage = dict(turn_usage) if turn_usage else {"total_tokens": self.last_tokens}
        self.last_usage["context_tokens"] = self.last_tokens
        if turn_cost_usd <= 0 and turn_usage:
            turn_cost_usd = _estimate_omp_turn_cost(self.model, turn_usage)
        if turn_cost_usd > 0 or (turn_usage and turn_usage.get("total_tokens")):
            self.last_cost_usd = turn_cost_usd
        self._save_session_state()
        level_norm = _format_metadata_thinking_level(level, self.thinking_level)
        metadata = {
            "model": self.model,
            "thinking_level": level_norm,
            "ttft_sec": round(ttft, 2),
            "total_sec": round(total_latency, 2),
            "usage": {
                "input_tokens": int(self.last_usage.get("input_tokens", 0) or 0),
                "output_tokens": int(self.last_usage.get("output_tokens", 0) or 0),
                "thought_tokens": int(self.last_usage.get("thought_tokens", 0) or 0),
                "cached_read_tokens": int(self.last_usage.get("cached_read_tokens", 0) or 0),
                "total_tokens": int(self.last_usage.get("total_tokens", 0) or 0),
            },
            "estimated_cost_usd": turn_cost_usd,
            "engine": "omp-resident",
        }
        if full_thought:
            metadata["thought"] = full_thought
        if timed_out:
            timeout_note = f"助理處理逾時（{timeout_reason}），請再試一次。"
            prefix_note = f"\n\n{timeout_note}" if stage_reply_parts else timeout_note
            stage_reply_parts.append(prefix_note)
            yield ("text", prefix_note)
            if timed_out_by_idle:
                self.restart(force_new_session=False)
        clean_reply = _finalize_reply_and_metadata("".join(stage_reply_parts).strip(), metadata)
        failed_turn = bool(
            timed_out
            or was_cancelled
            or not clean_reply
            or any(tag in clean_reply for tag in ("502", "Bad Gateway", "upstream_error", "OMP ACP prompt 錯誤"))
        )
        with self.lock:
            if failed_turn:
                self._last_failed_fingerprint = req_fingerprint
                self._last_failed_media_paths = [
                    str(Path(str(m.get("uri")).replace("file://", "")).resolve())
                    for m in (media or [])
                    if isinstance(m, dict) and m.get("uri")
                ]
            else:
                turn_succeeded = True
                self._last_failed_fingerprint = None
                self._last_failed_media_paths = []
        quick_replies = _quick_replies_for(
            clean_reply,
            user_query=query,
            was_cancelled=was_cancelled or timed_out,
        )
        if timed_out:
            return {
                "status": "TIMEOUT",
                "error": "stream_timeout",
                "clean_reply": clean_reply,
                "thought": full_thought,
                "actions": [f"engine:omp-resident ({self.model})"],
                "total_latency": total_latency,
                "time_to_first_token": ttft,
                "thinking_level": level_norm,
                "model": self.model,
                "metadata": metadata,
                "quick_replies": quick_replies,
            }
        if was_cancelled and not clean_reply:
            return {
                "status": "CANCELLED",
                "cancelled": True,
                "clean_reply": clean_reply,
                "thought": full_thought,
                "total_latency": total_latency,
                "time_to_first_token": ttft,
                "thinking_level": level_norm,
                "model": self.model,
                "metadata": metadata,
                "quick_replies": quick_replies,
            }
        return {
            "status": "OK",
            "clean_reply": clean_reply,
            "thought": full_thought,
            "actions": [f"engine:omp-resident ({self.model})"],
            "total_latency": total_latency,
            "time_to_first_token": ttft,
            "thinking_level": level_norm,
            "model": self.model,
            "metadata": metadata,
            "quick_replies": quick_replies,
        }




class OmpBrainEngine(BaseBrainEngine):
    """常駐 omp acp 進程引擎（同 agy 協定），異常時自動退回按需子行程模式。"""

    engine_id = "omp"
    display_name = "Oh-My-Pi (omp)"
    supports_quota = True

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._active_proc: Optional[subprocess.Popen] = None
        self._cancel_requested = False
        self._session_dir = settings.DATA_DIR / "omp_sessions"
        self._session_state_path = settings.DATA_DIR / "omp_session.json"
        self._session_id: Optional[str] = self._load_session_id()
        self._last_tokens: int = 0
        self._last_usage: dict = {}
        self._last_model: str = _load_curated_omp_models()[0]["id"]
        self._worker = OmpResidentWorker(self._last_model)

    def _load_session_id(self) -> Optional[str]:
        try:
            if self._session_state_path.exists():
                data = json.loads(self._session_state_path.read_text(encoding="utf-8"))
                sid = str(data.get("session_id") or "").strip()
                return sid or None
        except Exception:
            pass
        return None

    def _save_session_id(self, session_id: Optional[str]) -> None:
        self._session_id = session_id
        try:
            self._session_state_path.parent.mkdir(parents=True, exist_ok=True)
            if session_id:
                self._session_state_path.write_text(
                    json.dumps({"session_id": session_id}, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            elif self._session_state_path.exists():
                self._session_state_path.unlink()
        except Exception:
            pass

    def _resolve_omp_bin(self) -> Optional[str]:
        return shutil.which("omp") or (
            str(Path.home() / ".local" / "bin" / "omp")
            if (Path.home() / ".local" / "bin" / "omp").exists()
            else None
        )

    def is_busy(self) -> bool:
        try:
            if self._worker.is_busy:
                return True
        except Exception:
            pass
        with self._lock:
            return self._active_proc is not None and self._active_proc.poll() is None

    def start(self, force_new_session: bool = False) -> None:
        self._session_dir.mkdir(parents=True, exist_ok=True)
        if force_new_session:
            self._save_session_id(None)
        try:
            self._worker.start(force_new_session=force_new_session)
        except Exception as ex:
            print(f"[OmpBrainEngine] ⚠️ 常駐進程啟動失敗，退回按需模式: {ex}")

    def stop(self) -> None:
        self.cancel_active_turns()
        try:
            self._worker.stop()
        except Exception:
            pass

    def restart(self, force_new_session: bool = True) -> None:
        self.cancel_active_turns()
        if force_new_session:
            self._save_session_id(None)
        try:
            self._worker.restart(force_new_session=force_new_session)
        except Exception as ex:
            print(f"[OmpBrainEngine] ⚠️ 常駐進程重啟失敗: {ex}")

    def cancel_active_turns(self, level: Optional[str] = None) -> dict:
        cancelled = False
        try:
            if self._worker.cancel_current_turn():
                cancelled = True
        except Exception:
            pass
        with self._lock:
            proc = self._active_proc
            self._cancel_requested = True
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                    cancelled = True
                except Exception as ex:
                    return {"cancelled": cancelled, "engine": self.engine_id, "error": str(ex)}
            return {"cancelled": cancelled, "engine": self.engine_id}

    def compact_session(self, timeout: float = 45.0) -> dict:
        res = self._worker.compact_session(timeout=timeout)
        res["engine"] = self.engine_id
        if res.get("success"):
            after_tokens = int(res.get("after_tokens", 0) or 0)
            if after_tokens > 0:
                self._last_tokens = after_tokens
            elif getattr(self._worker, "last_tokens", 0):
                self._last_tokens = int(self._worker.last_tokens)
            self._last_usage = dict(getattr(self._worker, "last_usage", {}) or {})
        return res

    def get_status(self) -> dict:
        omp_bin = self._resolve_omp_bin()
        limit = settings.CONTEXT_WINDOW_LIMIT
        worker_tokens = int(getattr(self._worker, "last_tokens", 0) or 0)
        current = int(self._last_tokens or worker_tokens or 0)
        ratio = current / limit if limit > 0 else 0.0
        resident_ready = bool(getattr(self._worker, "_is_ready", False))
        ready = bool(omp_bin)
        busy = self.is_busy()
        return {
            "engine": self.engine_id,
            "ready": ready,
            "is_ready": ready,
            "resident_ready": resident_ready,
            "busy": busy,
            "is_busy": busy,
            "session_id": self._worker.session_id or self._session_id,
            "model": self._worker.model,
            "current_tokens": current,
            "limit": limit,
            "ratio": ratio,
            "percent": round(ratio * 100, 1),
            "usage": dict(self._last_usage),
            "supports_quota": self.supports_quota,
        }

    @staticmethod
    def _estimate_tokens(text: str) -> int:
        if not text:
            return 0
        cjk_chars = sum(1 for ch in text if '一' <= ch <= '鿿')
        other_chars = len(text) - cjk_chars
        return max(1, int(round(cjk_chars * 1.5 + other_chars / 3.8)))

    def _find_session_jsonl(self, session_id: Optional[str]) -> Optional[Path]:
        if not session_id:
            return None
        candidates: List[Path] = []
        env_agent_dir = os.getenv("PI_CODING_AGENT_DIR", "").strip()
        if env_agent_dir:
            candidates.append(Path(env_agent_dir).expanduser() / "sessions")
        candidates.append(Path.home() / ".omp" / "agent" / "sessions")
        candidates.append(self._session_dir)
        seen = set()
        for root in candidates:
            try:
                resolved = root.resolve()
            except Exception:
                resolved = root
            if resolved in seen or not root.exists():
                continue
            seen.add(resolved)
            matches = sorted(
                root.rglob(f"*{session_id}*.jsonl"),
                key=lambda p: p.stat().st_mtime if p.exists() else 0,
                reverse=True,
            )
            for m in matches:
                if m.name != "changes.jsonl":
                    return m
        return None

    @staticmethod
    def _extract_entry_text(content) -> str:
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts: List[str] = []
            for block in content:
                if isinstance(block, str):
                    parts.append(block)
                elif isinstance(block, dict):
                    btype = str(block.get("type") or "")
                    if btype in ("text", "thinking"):
                        txt = str(block.get("text") or block.get("thinking") or "")
                        if txt:
                            parts.append(txt)
                    elif btype == "toolCall":
                        tname = str(block.get("name") or block.get("toolName") or "tool")
                        args = block.get("arguments")
                        args_s = args if isinstance(args, str) else json.dumps(args or {}, ensure_ascii=False)
                        parts.append(f"[toolCall:{tname}] {args_s}")
            return "\n".join(parts)
        if isinstance(content, dict):
            return json.dumps(content, ensure_ascii=False)
        return ""

    @staticmethod
    def _parse_event_timestamp(raw_ts) -> Optional[datetime]:
        if raw_ts is None:
            return None
        if isinstance(raw_ts, (int, float)):
            val = float(raw_ts)
            if val > 1e12:
                val /= 1000.0
            try:
                return datetime.fromtimestamp(val, tz=timezone.utc)
            except Exception:
                return None
        s = str(raw_ts).strip()
        if not s:
            return None
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except Exception:
            return None

    @staticmethod
    def _format_taipei_time(dt: Optional[datetime]) -> Optional[str]:
        if dt is None:
            return None
        taipei_tz = timezone(timedelta(hours=8))
        return dt.astimezone(taipei_tz).strftime("%H:%M:%S")

    @staticmethod
    def _format_duration_text(seconds: Optional[float]) -> Optional[str]:
        if seconds is None:
            return None
        sec = max(0.0, float(seconds))
        if sec < 1.0:
            return f"{int(round(sec * 1000))}ms"
        if sec < 60.0:
            return f"{sec:.1f}s"
        mins = int(sec // 60)
        rem = sec - mins * 60
        return f"{mins}m{int(round(rem)):02d}s"

    def get_context_breakdown(self, item_id: Optional[str] = None, max_items: int = 80) -> dict:
        status = self.get_status()
        session_id = status.get("session_id") or ""
        limit = int(status.get("limit") or settings.CONTEXT_WINDOW_LIMIT or 1_000_000)
        reported_total = int(status.get("current_tokens") or 0)

        layers_meta = [
            ("system", "系統提示與規範", "AGENTS.md / CLAUDE.md 與系統注入規則"),
            ("tools", "工具定義與環境", "ACP 註冊工具 Schema 與工作區狀態"),
            ("messages", "歷史對話輪次", "User 提問與 Assistant 回覆內容"),
            ("tool_outputs", "工具呼叫與輸出", "Tool Call 參數與 Tool Result 回傳資料"),
        ]
        layer_tokens = {k: 0 for k, _, _ in layers_meta}
        layer_counts = {k: 0 for k, _, _ in layers_meta}
        items: List[dict] = []
        full_texts: dict = {}

        agents_text = _load_agents_md_text()
        if agents_text:
            ag_tok = self._estimate_tokens(agents_text)
            layer_tokens["system"] += ag_tok
            layer_counts["system"] += 1
            iid = "sys-agents-md"
            full_texts[iid] = agents_text
            items.append({
                "id": iid,
                "layer": "system",
                "role": "system",
                "title": "AGENTS.md 行為準則",
                "preview": agents_text[:140].replace("\n", " "),
                "tokens": ag_tok,
                "char_count": len(agents_text),
                "timestamp_taipei": None,
                "duration_seconds": None,
                "duration_text": "常駐",
            })

        # 基準系統與工具 Schema 估算（ACP 內建系統提示與工具宣告）
        base_sys_text = "OMP ACP System Prompt & Harness Instructions"
        base_sys_tok = 2200
        layer_tokens["system"] += base_sys_tok
        layer_counts["system"] += 1
        full_texts["sys-acp-core"] = "OMP ACP 內建系統提示詞、工具使用協議與專案規範載入區塊。"
        items.append({
            "id": "sys-acp-core",
            "layer": "system",
            "role": "system",
            "title": "ACP 核心系統提示",
            "preview": "OMP ACP 內建系統提示詞、工具協議與執行環境設定",
            "tokens": base_sys_tok,
            "char_count": len(base_sys_text),
            "timestamp_taipei": None,
            "duration_seconds": None,
            "duration_text": "常駐",
        })

        base_tools_tok = 4800
        layer_tokens["tools"] += base_tools_tok
        layer_counts["tools"] += 1
        full_texts["tools-acp-schema"] = "OMP ACP 已註冊工具定義：read, bash, edit, write, grep, glob, eval, task, web_search, ctx_* 與技能清單。"
        items.append({
            "id": "tools-acp-schema",
            "layer": "tools",
            "role": "tools",
            "title": "ACP 工具 Schema 與技能索引",
            "preview": "read / bash / edit / grep / glob / eval / web_search 等工具宣告",
            "tokens": base_tools_tok,
            "char_count": 18000,
            "timestamp_taipei": None,
            "duration_seconds": None,
            "duration_text": "常駐",
        })

        jsonl_path = self._find_session_jsonl(session_id)
        turn_idx = 0
        last_event_dt: Optional[datetime] = None
        last_user_dt: Optional[datetime] = None
        last_tool_call_dt: Optional[datetime] = None
        tool_call_ts_by_id: dict = {}

        if jsonl_path and jsonl_path.exists():
            try:
                with open(jsonl_path, "r", encoding="utf-8") as fh:
                    for line_no, raw_line in enumerate(fh, start=1):
                        s = raw_line.strip()
                        if not s:
                            continue
                        try:
                            entry = json.loads(s)
                        except Exception:
                            continue
                        etype = str(entry.get("type") or "")
                        eid = str(entry.get("id") or f"line-{line_no}")
                        msg_obj = entry.get("message") if isinstance(entry.get("message"), dict) else {}
                        ev_dt = self._parse_event_timestamp(entry.get("timestamp") or msg_obj.get("timestamp"))
                        ts_taipei = self._format_taipei_time(ev_dt)

                        if etype == "custom":
                            ctype = str(entry.get("customType") or "custom")
                            if ctype == "tool_execution_start":
                                cdata = entry.get("data") if isinstance(entry.get("data"), dict) else {}
                                tc_ref = str(cdata.get("toolCallId") or "")
                                start_dt = self._parse_event_timestamp(cdata.get("startedAt")) or ev_dt
                                if tc_ref and start_dt is not None:
                                    tool_call_ts_by_id[tc_ref] = start_dt
                            elif ctype in ("date-cwd-reminder", "system-prompt-digest"):
                                raw_data = entry.get("data")
                                txt = json.dumps(raw_data, ensure_ascii=False) if not isinstance(raw_data, str) else raw_data
                                tok = self._estimate_tokens(txt)
                                layer_tokens["system"] += tok
                                layer_counts["system"] += 1
                                full_texts[eid] = txt
                                dur_sec = round(max(0.0, (ev_dt - last_event_dt).total_seconds()), 3) if (ev_dt and last_event_dt) else None
                                items.append({
                                    "id": eid,
                                    "layer": "system",
                                    "role": "system",
                                    "title": f"系統注入 ({ctype})",
                                    "preview": txt[:140].replace("\n", " "),
                                    "tokens": tok,
                                    "char_count": len(txt),
                                    "timestamp_taipei": ts_taipei,
                                    "duration_seconds": dur_sec,
                                    "duration_text": self._format_duration_text(dur_sec) or "常駐",
                                })
                        elif etype == "message":
                            msg = msg_obj if msg_obj else entry
                            role = str(msg.get("role") or "unknown")
                            content = msg.get("content")
                            if role == "toolResult":
                                txt = self._extract_entry_text(content)
                                tok = self._estimate_tokens(txt)
                                tname = str(msg.get("toolName") or "toolResult")
                                tc_ref = str(msg.get("toolCallId") or entry.get("toolCallId") or "")
                                ref_start = tool_call_ts_by_id.get(tc_ref) or last_tool_call_dt or last_event_dt
                                dur_sec = round(max(0.0, (ev_dt - ref_start).total_seconds()), 3) if (ev_dt and ref_start) else None
                                layer_tokens["tool_outputs"] += tok
                                layer_counts["tool_outputs"] += 1
                                full_texts[eid] = txt
                                items.append({
                                    "id": eid,
                                    "layer": "tool_outputs",
                                    "role": "toolResult",
                                    "title": f"工具輸出：{tname}",
                                    "preview": txt[:140].replace("\n", " "),
                                    "tokens": tok,
                                    "char_count": len(txt),
                                    "timestamp_taipei": ts_taipei,
                                    "duration_seconds": dur_sec,
                                    "duration_text": self._format_duration_text(dur_sec),
                                })
                            elif role in ("user", "assistant", "developer"):
                                turn_idx += 1
                                text_parts: List[str] = []
                                tool_call_parts: List[str] = []
                                if isinstance(content, list):
                                    for blk in content:
                                        if isinstance(blk, dict) and blk.get("type") == "toolCall":
                                            tname = str(blk.get("name") or blk.get("toolName") or "tool")
                                            args_s = json.dumps(blk.get("arguments") or {}, ensure_ascii=False)
                                            tool_call_parts.append(f"[{tname}] {args_s}")
                                            blk_tc_id = str(blk.get("id") or "")
                                            if blk_tc_id and ev_dt is not None and blk_tc_id not in tool_call_ts_by_id:
                                                tool_call_ts_by_id[blk_tc_id] = ev_dt
                                        else:
                                            t_piece = self._extract_entry_text([blk] if isinstance(blk, dict) else blk)
                                            if t_piece:
                                                text_parts.append(t_piece)
                                else:
                                    text_parts.append(self._extract_entry_text(content))

                                if role == "assistant":
                                    ref_dt = last_user_dt or last_event_dt
                                else:
                                    ref_dt = last_event_dt
                                dur_sec = round(max(0.0, (ev_dt - ref_dt).total_seconds()), 3) if (ev_dt and ref_dt) else None

                                msg_txt = "\n".join(p for p in text_parts if p).strip()
                                if msg_txt:
                                    target_layer = "system" if role == "developer" else "messages"
                                    tok = self._estimate_tokens(msg_txt)
                                    layer_tokens[target_layer] += tok
                                    layer_counts[target_layer] += 1
                                    full_texts[eid] = msg_txt
                                    role_label = {"user": "主人提問", "assistant": "助理回覆", "developer": "系統指令"}.get(role, role)
                                    items.append({
                                        "id": eid,
                                        "layer": target_layer,
                                        "role": role,
                                        "title": f"#{turn_idx} {role_label}",
                                        "preview": msg_txt[:140].replace("\n", " "),
                                        "tokens": tok,
                                        "char_count": len(msg_txt),
                                        "timestamp_taipei": ts_taipei,
                                        "duration_seconds": dur_sec,
                                        "duration_text": self._format_duration_text(dur_sec),
                                    })
                                if tool_call_parts:
                                    tc_txt = "\n".join(tool_call_parts)
                                    tc_tok = self._estimate_tokens(tc_txt)
                                    tc_id = f"{eid}-tc"
                                    tc_dur = dur_sec if not msg_txt else (0.0 if ev_dt is not None else None)
                                    layer_tokens["tool_outputs"] += tc_tok
                                    layer_counts["tool_outputs"] += 1
                                    full_texts[tc_id] = tc_txt
                                    items.append({
                                        "id": tc_id,
                                        "layer": "tool_outputs",
                                        "role": "toolCall",
                                        "title": f"#{turn_idx} 工具呼叫 ({len(tool_call_parts)} 項)",
                                        "preview": tc_txt[:140].replace("\n", " "),
                                        "tokens": tc_tok,
                                        "char_count": len(tc_txt),
                                        "timestamp_taipei": ts_taipei,
                                        "duration_seconds": tc_dur,
                                        "duration_text": self._format_duration_text(tc_dur),
                                    })
                                    if ev_dt is not None:
                                        last_tool_call_dt = ev_dt
                                if role == "user" and ev_dt is not None:
                                    last_user_dt = ev_dt

                        if ev_dt is not None:
                            last_event_dt = ev_dt
            except Exception as ex:
                print(f"[OmpBrainEngine] ⚠️ 解析 Session JSONL 失敗: {ex}")

        estimated_sum = sum(layer_tokens.values())
        # 若 Gateway 回報真實 last_tokens，按比例校正各層估算值使總和對齊實際 Context 用量
        if reported_total > 0 and estimated_sum > 0:
            scale = reported_total / float(estimated_sum)
            scaled_layers = {k: int(round(v * scale)) for k, v in layer_tokens.items()}
            diff = reported_total - sum(scaled_layers.values())
            if diff != 0:
                max_k = max(scaled_layers, key=lambda k: scaled_layers[k])
                scaled_layers[max_k] = max(0, scaled_layers[max_k] + diff)
            layer_tokens = scaled_layers
            for it in items:
                it["tokens"] = max(1, int(round(it["tokens"] * scale)))
            total_tokens = reported_total
        else:
            total_tokens = estimated_sum

        for it in items:
            item_tok = int(it.get("tokens") or 0)
            item_pct = round((item_tok / total_tokens * 100.0), 1) if total_tokens > 0 else 0.0
            it["percent"] = item_pct
            it["is_heavy"] = bool(item_pct > 10.0 or item_tok > 15000)

        layers_list = []
        for key, label, desc in layers_meta:
            tok = layer_tokens[key]
            pct = round((tok / total_tokens * 100.0), 1) if total_tokens > 0 else 0.0
            window_pct = round((tok / limit * 100.0), 2) if limit > 0 else 0.0
            layers_list.append({
                "key": key,
                "label": label,
                "description": desc,
                "tokens": tok,
                "percent": pct,
                "window_percent": window_pct,
                "item_count": layer_counts[key],
            })

        # 保留系統固定項 + 最新對話與工具條目（避免行動端過長）
        if len(items) > max_items:
            pinned = [it for it in items if it["id"] in ("sys-agents-md", "sys-acp-core", "tools-acp-schema")]
            tail = [it for it in items if it["id"] not in ("sys-agents-md", "sys-acp-core", "tools-acp-schema")][-(max_items - len(pinned)):]
            items = pinned + tail

        selected_item = None
        if item_id:
            raw_detail = full_texts.get(item_id)
            if raw_detail is not None:
                max_preview_chars = 6000
                truncated = len(raw_detail) > max_preview_chars
                selected_item = {
                    "id": item_id,
                    "content": raw_detail[:max_preview_chars],
                    "char_count": len(raw_detail),
                    "truncated": truncated,
                }

        return {
            "status": "ok",
            "engine": self.engine_id,
            "session_id": session_id,
            "model": status.get("model") or self._last_model,
            "total_tokens": total_tokens,
            "context_limit": limit,
            "usage_percent": round((total_tokens / limit * 100.0), 1) if limit > 0 else 0.0,
            "session_file_found": bool(jsonl_path and jsonl_path.exists()),
            "layers": layers_list,
            "items": items,
            "selected_item": selected_item,
        }
    def get_available_models(self) -> List[dict]:
        return _load_curated_omp_models()

    @staticmethod
    def _map_thinking_level(level: Optional[str]) -> Optional[str]:
        if not level:
            return None
        norm = level.lower().strip()
        if ":" in norm:
            norm = norm.split(":", 1)[1].strip()
        mapping = {"low": "low", "med": "medium", "medium": "medium", "high": "high"}
        return mapping.get(norm)

    def send_query_stream(
        self,
        query: str,
        media: Optional[List[dict]] = None,
        level: Optional[str] = None,
        model_override: Optional[str] = None,
    ) -> Generator[Tuple[str, str], None, dict]:
        try:
            chosen = (model_override or "").strip()
            if chosen:
                self._last_model = chosen
            gen = self._worker.send_query_stream(
                query, media=media, level=level, model_override=model_override
            )
            result = yield from gen
            self._last_tokens = int(
                ((result or {}).get("metadata") or {}).get("usage", {}).get("total_tokens")
                or self._worker.last_tokens
                or self._last_tokens
            )
            self._last_usage = dict(self._worker.last_usage or self._last_usage)
            self._last_model = self._worker.model
            return result
        except Exception as ex:
            print(f"[OmpBrainEngine] ⚠️ 常駐問答失敗，退回按需模式: {ex}")
        result = yield from self._send_query_stream_subprocess(
            query, media=media, level=level, model_override=model_override
        )
        return result

    def _send_query_stream_subprocess(
        self,
        query: str,
        media: Optional[List[dict]] = None,
        level: Optional[str] = None,
        model_override: Optional[str] = None,
    ) -> Generator[Tuple[str, str], None, dict]:
        omp_bin = self._resolve_omp_bin()
        if not omp_bin:
            msg = "找不到 omp 執行檔，請確認已安裝並加入 PATH。"
            yield ("text", msg)
            chosen_fallback = (model_override or "").strip() or self._last_model
            return {
                "status": "ERROR",
                "clean_reply": msg,
                "error": "omp_not_found",
                "thinking_level": level or "med",
                "model": chosen_fallback,
                "metadata": {
                    "model": chosen_fallback,
                    "thinking_level": level or "med",
                    "ttft_sec": 0.0,
                    "total_sec": 0.0,
                    "usage": {
                        "input_tokens": 0,
                        "output_tokens": 0,
                        "thought_tokens": 0,
                        "cached_read_tokens": 0,
                        "total_tokens": 0,
                    },
                    "estimated_cost_usd": 0.0,
                    "engine": "omp",
                },
                "quick_replies": [],
            }

        self._session_dir.mkdir(parents=True, exist_ok=True)
        chosen_model = (model_override or "").strip() or self._last_model
        self._last_model = chosen_model

        cmd = [
            omp_bin,
            "-p",
            "--mode=json",
            f"--session-dir={self._session_dir}",
            f"--cwd={settings.BASE_DIR}",
        ]
        agents_path = settings.BASE_DIR / "AGENTS.md"
        if agents_path.exists():
            cmd.append(f"--append-system-prompt={agents_path}")
        if chosen_model:
            cmd.append(f"--model={chosen_model}")
        thinking = self._map_thinking_level(level)
        if thinking:
            cmd.append(f"--thinking={thinking}")
        if self._session_id:
            cmd.append(f"--resume={self._session_id}")

        effective_prompt = query
        if media:
            missing_paths = [
                str(m.get("uri"))
                for m in media
                if m.get("uri") and str(m.get("uri")) not in (query or "")
            ]
            if missing_paths:
                effective_prompt = f"{query}\n\n（附加檔案路徑：\n" + "\n".join(missing_paths) + "）"

        start_t = time.perf_counter()
        first_token_t: Optional[float] = None
        stage_reply_parts: List[str] = []
        pre_tool_narration_parts: List[str] = []
        thought_parts: List[str] = []
        turn_usage: dict = {}
        turn_cost_usd: float = 0.0
        cancelled = False

        def _demote_stage_narration() -> None:
            if stage_reply_parts:
                text = "".join(stage_reply_parts).strip()
                stage_reply_parts.clear()
                if text:
                    pre_tool_narration_parts.append(text)

        with self._lock:
            self._cancel_requested = False
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                cwd=str(settings.BASE_DIR),
                env=_build_omp_subprocess_env(),
            )

        try:
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                if self._cancel_requested:
                    cancelled = True
                    break
                line = raw_line.strip()
                if not line or not line.startswith("{"):
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue

                ev_type = ev.get("type")
                if ev_type == "session" and ev.get("id"):
                    self._save_session_id(str(ev["id"]))
                elif ev_type == "message_update":
                    ame = ev.get("assistantMessageEvent") or {}
                    sub_type = ame.get("type")
                    delta = str(ame.get("delta") or "")
                    if sub_type == "thinking_delta" and delta:
                        thought_parts.append(delta)
                        yield ("thought", delta)
                    elif sub_type == "text_delta" and delta:
                        if first_token_t is None:
                            first_token_t = time.perf_counter()
                        stage_reply_parts.append(delta)
                        yield ("text", delta)
                elif ev_type == "tool_execution_start":
                    _demote_stage_narration()
                    tool_name = str(ev.get("toolName") or ev.get("name") or "工具")
                    yield ("status", f"執行工具：{tool_name}")
                elif ev_type == "tool_execution_end":
                    _demote_stage_narration()
                    tool_name = str(ev.get("toolName") or ev.get("name") or "工具")
                    yield ("tool_done", f"完成工具：{tool_name}")
                elif ev_type in ("turn_end", "agent_end"):
                    target_msg = ev.get("message") if ev_type == "turn_end" else None
                    if target_msg is None:
                        msgs = ev.get("messages") or []
                        if isinstance(msgs, list) and msgs:
                            target_msg = msgs[-1]
                    if isinstance(target_msg, dict):
                        usage = target_msg.get("usage") or {}
                        if isinstance(usage, dict) and usage:
                            in_tok = int(usage.get("input") or 0)
                            out_tok = int(usage.get("output") or 0)
                            thought_tok = int(usage.get("reasoningTokens") or 0)
                            cache_tok = int(usage.get("cacheRead") or 0)
                            total_tok = int(usage.get("totalTokens") or (in_tok + out_tok + thought_tok + cache_tok))
                            turn_usage = {
                                "input_tokens": in_tok,
                                "output_tokens": out_tok,
                                "thought_tokens": thought_tok,
                                "cached_read_tokens": cache_tok,
                                "total_tokens": total_tok,
                            }
                            cost_obj = usage.get("cost") or {}
                            if isinstance(cost_obj, dict) and cost_obj.get("total") is not None:
                                try:
                                    turn_cost_usd = round(float(cost_obj["total"]), 6)
                                except (TypeError, ValueError):
                                    pass
                            if total_tok > 0:
                                self._last_tokens = total_tok
                            self._last_usage = dict(turn_usage)
                            self._last_usage["context_tokens"] = self._last_tokens

            proc.wait(timeout=10)
        finally:
            with self._lock:
                if self._active_proc is proc:
                    self._active_proc = None
            if proc.poll() is None:
                proc.terminate()

        total_latency = time.perf_counter() - start_t
        ttft = (first_token_t - start_t) if first_token_t else total_latency
        full_thought = _merge_thought_and_narration(thought_parts, pre_tool_narration_parts)
        clean_reply = "".join(stage_reply_parts).strip()
        level_norm = _format_metadata_thinking_level(level)
        if turn_cost_usd <= 0 and turn_usage:
            turn_cost_usd = _estimate_omp_turn_cost(chosen_model, turn_usage)
        metadata = {
            "model": chosen_model,
            "thinking_level": level_norm,
            "ttft_sec": round(ttft, 2),
            "total_sec": round(total_latency, 2),
            "usage": {
                "input_tokens": int(turn_usage.get("input_tokens") or 0),
                "output_tokens": int(turn_usage.get("output_tokens") or 0),
                "thought_tokens": int(turn_usage.get("thought_tokens") or 0),
                "cached_read_tokens": int(turn_usage.get("cached_read_tokens") or 0),
                "total_tokens": int(turn_usage.get("total_tokens") or self._last_tokens or 0),
            },
            "estimated_cost_usd": turn_cost_usd,
            "engine": "omp",
        }
        if full_thought:
            metadata["thought"] = full_thought

        if cancelled or self._cancel_requested:
            return {
                "status": "CANCELLED",
                "cancelled": True,
                "clean_reply": clean_reply,
                "thought": full_thought,
                "total_latency": total_latency,
                "time_to_first_token": ttft,
                "thinking_level": level_norm,
                "model": chosen_model,
                "metadata": metadata,
                "quick_replies": [],
            }

        if proc.returncode not in (0, None) and not clean_reply:
            err_out = ""
            try:
                err_out = (proc.stderr.read() if proc.stderr else "").strip()
            except Exception:
                pass
            err_msg = f"OMP 執行異常 (exit={proc.returncode}): {err_out[:200]}"
            yield ("text", err_msg)
            clean_reply = err_msg

        clean_reply = _finalize_reply_and_metadata(clean_reply, metadata)
        return {
            "status": "OK",
            "clean_reply": clean_reply,
            "thought": full_thought,
            "actions": [f"engine:omp ({chosen_model})"],
            "total_latency": total_latency,
            "time_to_first_token": ttft,
            "thinking_level": level_norm,
            "model": chosen_model,
            "metadata": metadata,
            "quick_replies": _quick_replies_for(clean_reply, user_query=query, was_cancelled=False),
        }

omp_singleton = OmpBrainEngine()
