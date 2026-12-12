#!/usr/bin/env python3
"""
Antigravity (agy) 專屬真實 Chrome 瀏覽器自動化客戶端 (Chrome-Assistant Engine - Pure Native CDP)
直接透過 Python 原生 WebSocket CDP 操控 Mac mini 本機真實 Google Chrome 應用程式。

特色：
1. 純原生 CDP（零 Playwright / 零瀏覽器外掛依賴）：
   - 直接透過 HTTP `/json/*` 與 WebSocket CDP (`Target.createTarget` + `background: true`) 操控分頁。
   - 徹底解決背景巡檢時新開分頁或保活空白頁把 Chrome 視窗拉到前景的問題（100% Silent）。
2. 獨立持久化 Profile + `--use-mock-keychain`：
   - 支援預設通用實例 (`port=9223`, `Chrome-Assistant`) 與獨立背景巡檢實例 (`port=9227`, `~/.chrome-patrol-profile`)。
   - 啟動時自動帶入 `--use-mock-keychain`，免受 macOS Keychain 彈窗干擾，登入狀態與 Cookie 穩定持久化。
3. 天然抗防爬蟲盾：
   - 真實 Chrome 核心 + `--disable-blink-features=AutomationControlled` + 原生 CDP `Input.dispatchMouseEvent` 自動長按解鎖驗證盾 (PerimeterX, Cloudflare)。
"""

import sys
import os
import re
import json
import time
import shutil
import hashlib
import base64
import tempfile
import argparse
import subprocess
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path
import threading
from typing import Optional, List, Dict, Any, Union, Tuple

try:
    import fcntl
except ImportError:
    fcntl = None

try:
    import msvcrt
except ImportError:
    msvcrt = None

BASE_DIR = next(
    (p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists() or (p / ".git").exists()),
    Path(__file__).resolve().parents[2],
)
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from common.venv_guard import ensure_venv
ensure_venv()

try:
    import websocket
except ImportError:
    websocket = None


def detect_chrome_bin() -> str:
    """自動跨平台偵測本機真實 Google Chrome 執行檔路徑"""
    env_bin = os.getenv("CHROME_PATH")
    if env_bin and os.path.exists(env_bin):
        return env_bin

    if sys.platform == "darwin":
        default_mac = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        if os.path.exists(default_mac):
            return default_mac
    elif sys.platform == "win32":
        candidates = [
            Path(os.environ.get("PROGRAMFILES", "C:\\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(os.environ.get("PROGRAMFILES(X86)", "C:\\Program Files (x86)")) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        ]
        for c in candidates:
            if c.exists():
                return str(c)
        which_chrome = shutil.which("chrome") or shutil.which("chrome.exe")
        if which_chrome:
            return which_chrome
        return str(candidates[0])
    else:
        for c in ["/usr/bin/google-chrome", "/usr/bin/google-chrome-stable", "/usr/bin/chromium", "/usr/bin/chromium-browser"]:
            if os.path.exists(c):
                return c
        which_chrome = shutil.which("google-chrome") or shutil.which("chromium")
        if which_chrome:
            return which_chrome
        return "/usr/bin/google-chrome"

    return "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


def get_default_profile_dir() -> str:
    """取得跨平台專屬 Chrome-Assistant Profile 目錄"""
    env_dir = os.getenv("CHROME_ASSISTANT_PROFILE")
    if env_dir:
        return env_dir
    if sys.platform == "darwin":
        return str(Path.home() / "Library" / "Application Support" / "Google" / "Chrome-Assistant")
    elif sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))
        return str(Path(local_app) / "Google" / "Chrome-Assistant")
    else:
        return str(Path.home() / ".config" / "google-chrome-assistant")


def get_patrol_profile_dir() -> str:
    """取得背景自動巡檢專用獨立 Profile 目錄（完全隔離日常與賣家操作）"""
    env_dir = os.getenv("CHROME_PATROL_PROFILE")
    if env_dir:
        return env_dir
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))
        return str(Path(local_app) / "chrome-patrol-profile")
    return str(Path.home() / ".chrome-patrol-profile")


CHROME_BIN = detect_chrome_bin()
PROFILE_DIR = get_default_profile_dir()
PATROL_PROFILE_DIR = get_patrol_profile_dir()
CDP_PORT = int(os.getenv("CHROME_ASSISTANT_PORT", "9223"))
PATROL_CDP_PORT = int(os.getenv("CHROME_PATROL_PORT", "9227"))
CDP_URL = f"http://127.0.0.1:{CDP_PORT}"
TEMP_DIR = Path(tempfile.gettempdir())
CDP_LOCK_FILE = TEMP_DIR / "chrome_assistant_cdp.lock"
CDP_LOCK_META_FILE = TEMP_DIR / "chrome_assistant_cdp.lock.json"


class CDPSession:
    """輕量級原生 Chrome DevTools Protocol WebSocket 會話"""

    def __init__(self, ws_url: str, timeout: float = 15.0):
        self.ws_url = ws_url
        self.timeout = timeout
        self._id = 0
        self.ws = websocket.create_connection(ws_url, timeout=timeout, suppress_origin=True)

    def send(self, method: str, params: Optional[Dict[str, Any]] = None, timeout: Optional[float] = None) -> Dict[str, Any]:
        self._id += 1
        msg_id = self._id
        payload: Dict[str, Any] = {"id": msg_id, "method": method}
        if params:
            payload["params"] = params

        old_timeout = self.ws.gettimeout()
        if timeout is not None:
            self.ws.settimeout(timeout)
        try:
            self.ws.send(json.dumps(payload))
            deadline = time.perf_counter() + (timeout or self.timeout)
            while True:
                remaining = deadline - time.perf_counter()
                if remaining <= 0:
                    raise TimeoutError(f"CDP 指令超時: {method}")
                self.ws.settimeout(remaining)
                raw = self.ws.recv()
                if not raw:
                    continue
                data = json.loads(raw)
                if data.get("id") == msg_id:
                    if "error" in data:
                        err = data["error"]
                        raise RuntimeError(f"CDP {method} 錯誤: {err.get('message', err)}")
                    return data.get("result", {})
        finally:
            try:
                self.ws.settimeout(old_timeout)
            except Exception:
                pass

    def evaluate(self, expression: str, await_promise: bool = True, timeout: float = 15.0) -> Any:
        res = self.send(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": await_promise,
            },
            timeout=timeout,
        )
        if "exceptionDetails" in res:
            exc = res["exceptionDetails"]
            desc = exc.get("exception", {}).get("description") or exc.get("text") or str(exc)
            raise RuntimeError(f"JS 執行異常: {desc}")
        return res.get("result", {}).get("value")

    def call_function(self, fn_declaration: str, *args: Any, await_promise: bool = True, timeout: float = 15.0) -> Any:
        args_json = ", ".join(json.dumps(a, ensure_ascii=False) for a in args)
        expr = f"({fn_declaration})({args_json})"
        return self.evaluate(expr, await_promise=await_promise, timeout=timeout)

    def navigate(self, url: str, wait_sec: float = 1.5, timeout: float = 30.0) -> None:
        self.send("Page.enable", timeout=5.0)
        self.send("Page.navigate", {"url": url}, timeout=timeout)
        if wait_sec > 0:
            time.sleep(wait_sec)

    def wait_for_ready(self, timeout: float = 15.0, min_poll: float = 0.25) -> None:
        deadline = time.perf_counter() + timeout
        while time.perf_counter() < deadline:
            try:
                state = self.evaluate("document.readyState", await_promise=False, timeout=2.0)
                if state in ("interactive", "complete"):
                    return
            except Exception:
                pass
            time.sleep(min_poll)

    def wait_for_function(self, js_predicate: str, timeout: float = 8.0, poll: float = 0.25) -> bool:
        deadline = time.perf_counter() + timeout
        expr = f"Boolean(({js_predicate})())"
        while time.perf_counter() < deadline:
            try:
                if self.evaluate(expr, await_promise=True, timeout=2.0):
                    return True
            except Exception:
                pass
            time.sleep(poll)
        return False

    def get_url(self) -> str:
        try:
            return str(self.evaluate("window.location.href", await_promise=False, timeout=3.0) or "")
        except Exception:
            return ""

    def get_title(self) -> str:
        try:
            return str(self.evaluate("document.title", await_promise=False, timeout=3.0) or "")
        except Exception:
            return ""

    def mouse_move(self, x: float, y: float, steps: int = 8) -> None:
        for i in range(1, max(1, steps) + 1):
            nx = x * i / max(1, steps)
            ny = y * i / max(1, steps)
            self.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": nx, "y": ny})
            time.sleep(0.02)

    def mouse_click(self, x: float, y: float, button: str = "left") -> None:
        self.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
        self.send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": button, "clickCount": 1})
        time.sleep(0.05)
        self.send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": button, "clickCount": 1})

    def press_key(self, key: str = "Enter") -> None:
        key_map = {
            "Enter": ("Enter", "Enter", 13),
            "Tab": ("Tab", "Tab", 9),
            "Escape": ("Escape", "Escape", 27),
            "Backspace": ("Backspace", "Backspace", 8),
        }
        k_name, code, vk = key_map.get(key, (key, key, 0))
        self.send("Input.dispatchKeyEvent", {"type": "keyDown", "key": k_name, "code": code, "windowsVirtualKeyCode": vk})
        time.sleep(0.03)
        self.send("Input.dispatchKeyEvent", {"type": "keyUp", "key": k_name, "code": code, "windowsVirtualKeyCode": vk})

    def dispatch_relative_click(
        self,
        norm_x: float,
        norm_y: float,
        button: str = "left",
        click_count: int = 1,
        hold_ms: int = 50,
        cached_viewport: Optional[Tuple[int, int]] = None,
    ) -> Dict[str, Any]:
        """將 0.0~1.0 相對比例座標依頁面 Viewport 寬高換算像素並注入原生 CDP 滑鼠點擊/長按"""
        nx = max(0.0, min(1.0, float(norm_x)))
        ny = max(0.0, min(1.0, float(norm_y)))
        if cached_viewport and cached_viewport[0] > 0 and cached_viewport[1] > 0:
            vw, vh = int(cached_viewport[0]), int(cached_viewport[1])
        else:
            metrics = self.evaluate("() => ({ width: window.innerWidth || document.documentElement.clientWidth || 1280, height: window.innerHeight || document.documentElement.clientHeight || 900 })", await_promise=False, timeout=3.0) or {}
            vw = max(1, int(metrics.get("width") or 1280))
            vh = max(1, int(metrics.get("height") or 900))
        px = round(nx * vw, 1)
        py = round(ny * vh, 1)
        left_btn = (button or "left").lower() == "left"
        self.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": px, "y": py})
        self.send("Input.dispatchMouseEvent", {
            "type": "mousePressed",
            "x": px,
            "y": py,
            "button": button,
            "buttons": 1 if left_btn else 2,
            "clickCount": max(1, int(click_count)),
        })
        time.sleep(max(0.03, min(15.0, float(hold_ms) / 1000.0)))
        self.send("Input.dispatchMouseEvent", {
            "type": "mouseReleased",
            "x": px,
            "y": py,
            "button": button,
            "buttons": 0,
            "clickCount": max(1, int(click_count)),
        })
        return {"ok": True, "x": px, "y": py, "viewport_width": vw, "viewport_height": vh}

    def dispatch_relative_scroll(
        self,
        norm_x: float,
        norm_y: float,
        delta_x: float = 0.0,
        delta_y: float = 0.0,
        cached_viewport: Optional[Tuple[int, int]] = None,
    ) -> Dict[str, Any]:
        """將 0.0~1.0 相對座標與捲動量換算像素並注入原生 CDP 滾輪事件"""
        nx = max(0.0, min(1.0, float(norm_x)))
        ny = max(0.0, min(1.0, float(norm_y)))
        if cached_viewport and cached_viewport[0] > 0 and cached_viewport[1] > 0:
            vw, vh = int(cached_viewport[0]), int(cached_viewport[1])
        else:
            metrics = self.evaluate("() => ({ width: window.innerWidth || document.documentElement.clientWidth || 1280, height: window.innerHeight || document.documentElement.clientHeight || 900 })", await_promise=False, timeout=3.0) or {}
            vw = max(1, int(metrics.get("width") or 1280))
            vh = max(1, int(metrics.get("height") or 900))
        px = round(nx * vw, 1)
        py = round(ny * vh, 1)
        self.send("Input.dispatchMouseEvent", {
            "type": "mouseWheel",
            "x": px,
            "y": py,
            "deltaX": float(delta_x),
            "deltaY": float(delta_y),
        })
        return {"ok": True, "x": px, "y": py, "delta_x": float(delta_x), "delta_y": float(delta_y), "viewport_width": vw, "viewport_height": vh}
    def insert_text(self, text: str) -> None:
        """透過原生 CDP Input.insertText 在目前焦點元素輸入文字（支援中英文）"""
        self.send("Input.insertText", {"text": str(text)})

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:
            pass

    def __enter__(self) -> "CDPSession":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

class TakeoverRequiredError(RuntimeError):
    """偵測到不可逆高風險遮罩確認（如金流結帳/扣款/刪除資料），已暫停自動化並交還主人接手"""

    def __init__(self, message: str, takeover_state: Optional[Dict[str, Any]] = None, overlay_info: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.takeover_state = takeover_state or {}
        self.overlay_info = overlay_info or {}


_HIGH_RISK_OVERLAY_KEYWORDS = (
    "結帳", "付款", "刷卡", "扣款", "支付", "轉帳", "下單", "送出訂單", "確認訂單", "確認購買",
    "立即購買", "確認支付", "刪除", "永久刪除", "移除帳號", "註銷", "清空", "解除綁定", "授權扣款",
    "checkout", "pay now", "confirm payment", "place order", "submit order", "purchase",
    "charge", "billing", "delete account", "permanently delete", "irreversible",
)

_SAFE_DISMISS_BUTTON_KEYWORDS = (
    "關閉", "取消", "略過", "稍後", "我知道了", "知道了", "了解", "同意", "接受",
    "全部接受", "確認", "確定", "套用", "完成", "好", "繼續",
    "close", "dismiss", "skip", "later", "got it", "accept", "accept all", "agree", "apply", "ok", "done",
)


def _has_high_risk_overlay_signal(overlay_info: Dict[str, Any]) -> bool:
    text = str(overlay_info.get("text") or "").lower()
    buttons = " ".join(str(b.get("text") or "") for b in (overlay_info.get("buttons") or [])).lower()
    combined = f"{text} {buttons}"
    return any(kw.lower() in combined for kw in _HIGH_RISK_OVERLAY_KEYWORDS)


def _pick_fallback_dismiss_button(buttons: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    for kw in _SAFE_DISMISS_BUTTON_KEYWORDS:
        kw_l = kw.lower()
        for btn in buttons:
            txt = str(btn.get("text") or "").strip().lower()
            if txt and (txt == kw_l or kw_l in txt):
                return btn
    return None


def _classify_overlay_risk(overlay_info: Dict[str, Any], task_goal: str = "") -> Dict[str, Any]:
    """
    僅在座標碰撞攔截時呼叫本機輕量模型進行語意風險分級：
    - low_risk: 無害干擾（公告、Cookie、圖片裁切確認）或一般業務確認，可安全關閉/確認後繼續。
    - high_risk: 不可逆高風險（金流結帳、下單扣款、刪除資料等），必須立即暫停交還主人接手。
    """
    buttons = [b for b in (overlay_info.get("buttons") or []) if isinstance(b, dict) and str(b.get("text") or "").strip()]
    btn_texts = [str(b.get("text") or "").strip() for b in buttons]
    overlay_text = str(overlay_info.get("text") or "").strip()[:600]

    if _has_high_risk_overlay_signal(overlay_info):
        return {
            "risk": "high_risk",
            "action": "takeover",
            "button_text": "",
            "reason": "偵測到金流結帳、扣款或不可逆資料刪除確認，需主人親自接手",
        }

    prompt = (
        "你是瀏覽器自動化安全守門員。當前目標操作被頁面浮動遮罩攔截，請判讀遮罩語意風險等級。\n"
        f"【當前任務目標】：{task_goal or '執行頁面點擊或選單操作'}\n"
        f"【遮罩容器內文】：{overlay_text or '(無文字)'}\n"
        f"【遮罩可見按鈕】：{json.dumps(btn_texts, ensure_ascii=False)}\n\n"
        "分類規則：\n"
        "1. high_risk：涉及金流結帳、付款扣款、下單送出、帳號/資料永久刪除、不可逆授權等高風險確認。\n"
        "2. low_risk：Cookie 橫幅、促銷/系統公告、圖片裁切/預覽確認、一般非金流業務提示，可安全關閉或確認。\n\n"
        "請只輸出 JSON 物件（勿加 Markdown）：\n"
        "{\"risk\": \"low_risk|high_risk\", \"action\": \"click_button|escape|takeover\", \"button_text\": \"要點擊的按鈕文字(無則空字串)\", \"reason\": \"簡短原因\"}"
    )
    try:
        from common.stateless_llm import run_stateless_json
        parsed = run_stateless_json(prompt, tier="fast", expect="object", timeout=12)
        if isinstance(parsed, dict):
            risk = str(parsed.get("risk") or "").strip().lower()
            action = str(parsed.get("action") or "").strip().lower()
            button_text = str(parsed.get("button_text") or "").strip()
            reason = str(parsed.get("reason") or "").strip()
            if risk == "high_risk" or action == "takeover":
                return {
                    "risk": "high_risk",
                    "action": "takeover",
                    "button_text": "",
                    "reason": reason or "遮罩涉及高風險不可逆操作，需主人接手",
                }
            if risk == "low_risk":
                if action == "click_button" and button_text:
                    return {
                        "risk": "low_risk",
                        "action": "click_button",
                        "button_text": button_text,
                        "reason": reason or "無害遮罩，自動點擊關閉/確認",
                    }
                fallback_btn = _pick_fallback_dismiss_button(buttons)
                if fallback_btn:
                    return {
                        "risk": "low_risk",
                        "action": "click_button",
                        "button_text": str(fallback_btn.get("text") or "").strip(),
                        "reason": reason or "無害遮罩，自動點擊按鈕解除",
                    }
                return {
                    "risk": "low_risk",
                    "action": "escape",
                    "button_text": "",
                    "reason": reason or "無害遮罩，送出 Escape 解除",
                }
    except Exception:
        pass

    fallback_btn = _pick_fallback_dismiss_button(buttons)
    if fallback_btn:
        return {
            "risk": "low_risk",
            "action": "click_button",
            "button_text": str(fallback_btn.get("text") or "").strip(),
            "reason": "一般提示遮罩，自動點擊安全按鈕解除",
        }
    return {
        "risk": "low_risk",
        "action": "escape",
        "button_text": "",
        "reason": "一般提示遮罩，嘗試送出 Escape 解除",
    }


def _match_dropdown_option_semantically(target_value: str, visible_options: List[str], task_goal: str = "") -> Optional[str]:
    """針對動態下拉選單當下可見選項進行精準、子字串與輕量語意比對"""
    want = str(target_value or "").strip()
    if not want or not visible_options:
        return None
    want_l = want.lower()
    for opt in visible_options:
        if opt.strip().lower() == want_l:
            return opt
    for opt in visible_options:
        opt_l = opt.strip().lower()
        if want_l in opt_l or opt_l in want_l:
            return opt
    if len(visible_options) == 1:
        return None
    numbered = "\n".join(f"{idx + 1}. {opt}" for idx, opt in enumerate(visible_options))
    prompt = (
        "請從以下下拉選單當下可見選項中，選出與目標值語意最相符的一項。若皆不相符請回傳 0。\n"
        f"【當前任務目標】：{task_goal or '選取下拉選單項目'}\n"
        f"【欲選取目標】：{want}\n"
        f"【可見選項列表】：\n{numbered}\n\n"
        "請只回傳選項編號（單一阿拉伯數字，無符合回傳 0），勿加其他文字。"
    )
    try:
        from common.stateless_llm import run_stateless
        raw = run_stateless(prompt, tier="fast", timeout=10)
        if raw:
            m = re.search(r"\d+", raw.strip())
            if m:
                picked = int(m.group(0))
                if 1 <= picked <= len(visible_options):
                    return visible_options[picked - 1]
    except Exception:
        pass
    return None

class ChromeAssistantClient:
    """管理背景無頭/可控真實 Google Chrome 實例與原生 CDP 自動化會話"""
    _stream_lock = threading.Lock()
    _stream_cache: Dict[str, Dict[str, Any]] = {}
    _stream_workers: Dict[str, Dict[str, Any]] = {}

    def __init__(self, port: int = CDP_PORT, profile_dir: str = PROFILE_DIR):
        self.port = port
        self.cdp_url = f"http://127.0.0.1:{port}"
        self.profile_dir = profile_dir
        self.lock_file = TEMP_DIR / f"chrome_assistant_cdp_{port}.lock"
        self.lock_meta_file = TEMP_DIR / f"chrome_assistant_cdp_{port}.lock.json"
        self.takeover_state_file = TEMP_DIR / f"chrome_assistant_takeover_{port}.json"
        self.thumb_cache_dir = TEMP_DIR / "chrome_relay_thumbs"
        self.thumb_cache_dir.mkdir(parents=True, exist_ok=True)
        Path(self.profile_dir).mkdir(parents=True, exist_ok=True)
        self.live_status_file = TEMP_DIR / "chrome_assistant_live_status.json"
    @classmethod
    def for_patrol(cls) -> "ChromeAssistantClient":
        """建立背景自動巡檢專用的獨立 Chrome 實例（獨立 Port 9227 + 獨立 Profile + --use-mock-keychain）"""
        return cls(port=PATROL_CDP_PORT, profile_dir=PATROL_PROFILE_DIR)
    @staticmethod
    def is_valid_http_url(url: Optional[str]) -> bool:
        """方案 A 過濾：僅保留具實際 http(s):// 網址的分頁，排除空白頁與瀏覽器內部/擴充頁"""
        raw = (url or "").strip().lower()
        if not raw:
            return False
        return raw.startswith(("http://", "https://"))

    def _read_takeover_state(self) -> Dict[str, Any]:
        default_state: Dict[str, Any] = {
            "active": False,
            "port": self.port,
            "tab_id": None,
            "reason": "",
            "paused_at": None,
            "resumed_at": None,
        }
        if not self.takeover_state_file.exists():
            return default_state
        try:
            data = json.loads(self.takeover_state_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                merged = dict(default_state)
                merged.update(data)
                return merged
        except Exception:
            pass
        return default_state

    def _write_takeover_state(self, state: Dict[str, Any]) -> Dict[str, Any]:
        self.takeover_state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_p = self.takeover_state_file.with_suffix(f".tmp.{os.getpid()}")
        tmp_p.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_p, self.takeover_state_file)
        return state

    @staticmethod
    def compute_desktop_portrait_viewport(
        container_width: Optional[float] = None,
        container_height: Optional[float] = None,
        aspect_ratio: Optional[float] = None,
    ) -> Tuple[int, int]:
        """依手機互動容器比例換算邏輯寬度固定 1024px 的桌面直向解析度 (width=1024, height=round(1024 * h / w))"""
        target_w = 1024
        ratio: Optional[float] = None
        try:
            cw = float(container_width) if container_width is not None else 0.0
            ch = float(container_height) if container_height is not None else 0.0
            if cw > 0 and ch > 0:
                ratio = ch / cw
        except (TypeError, ValueError):
            ratio = None
        if ratio is None and aspect_ratio is not None:
            try:
                ar = float(aspect_ratio)
                if ar > 0:
                    # aspect_ratio 支援 w/h (如 0.5625) 或 h/w (如 1.78)
                    ratio = (1.0 / ar) if ar < 1.0 else ar
            except (TypeError, ValueError):
                ratio = None
        if ratio is None or ratio <= 0:
            # 預設 iPhone 常見直立比例 (~9:16)
            target_h = 1820
        else:
            target_h = int(round(target_w * ratio))
        target_h = max(768, min(2600, target_h))
        return (target_w, target_h)

    def _apply_viewport_override(self, target_id: str, width: int, height: int) -> bool:
        """透過 CDP Emulation.setDeviceMetricsOverride 設定桌面直向 Viewport (mobile=False)"""
        if not target_id or not self.is_running():
            return False
        try:
            with self.connect_target(str(target_id), timeout=6.0) as session:
                session.send(
                    "Emulation.setDeviceMetricsOverride",
                    {
                        "width": int(width),
                        "height": int(height),
                        "deviceScaleFactor": 1,
                        "mobile": False,
                    },
                    timeout=4.0,
                )
            self._update_stream_cache(
                str(target_id),
                {"viewport_width": int(width), "viewport_height": int(height)},
            )
            return True
        except Exception:
            return False

    def _clear_viewport_override(self, target_id: Optional[str]) -> bool:
        """清除 CDP Emulation.setDeviceMetricsOverride 恢復原桌面視窗比例"""
        if not target_id or not self.is_running():
            return False
        try:
            with self.connect_target(str(target_id), timeout=6.0) as session:
                session.send("Emulation.clearDeviceMetricsOverride", timeout=4.0)
            key = self._stream_key(str(target_id))
            with self._stream_lock:
                if key in self._stream_cache:
                    self._stream_cache[key].pop("viewport_width", None)
                    self._stream_cache[key].pop("viewport_height", None)
                    self._stream_cache[key]["updated_at"] = 0.0
                    self._stream_cache[key]["frame_updated_at"] = 0.0
            return True
        except Exception:
            return False

    def pause_for_takeover(
        self,
        tab: Optional[str] = None,
        reason: str = "人工接手操作",
        container_width: Optional[float] = None,
        container_height: Optional[float] = None,
        aspect_ratio: Optional[float] = None,
    ) -> Dict[str, Any]:
        """進入人工接手模式：暫停背景自動化步驟、聚焦目標分頁，並依手機比例套用 1024px 桌面直向 Viewport"""
        tid: Optional[str] = None
        target_url = ""
        target_title = ""
        target_w, target_h = self.compute_desktop_portrait_viewport(
            container_width=container_width,
            container_height=container_height,
            aspect_ratio=aspect_ratio,
        )
        if self.is_running():
            try:
                picked = self._pick_target(tab)
                tid = picked.get("id")
                target_url = str(picked.get("url") or "")
                target_title = str(picked.get("title") or "")
                if tid:
                    self.activate_target(tid)
                    self._apply_viewport_override(tid, target_w, target_h)
                    # 若已有背景 Screencast worker 以舊解析度運行，重啟以套用直立高解析度
                    key = self._stream_key(tid)
                    with self._stream_lock:
                        old_worker = self._stream_workers.pop(key, None)
                        if old_worker and old_worker.get("stop_event"):
                            old_worker["stop_event"].set()
                        if key in self._stream_cache:
                            self._stream_cache[key]["updated_at"] = 0.0
                            self._stream_cache[key]["frame_updated_at"] = 0.0
            except Exception:
                tid = None
        state = {
            "active": True,
            "port": self.port,
            "tab_id": tid,
            "target_id": tid,
            "session_id": f"{self.port}:{tid}" if tid else None,
            "url": target_url,
            "title": target_title,
            "viewport_width": target_w,
            "viewport_height": target_h,
            "reason": str(reason or "人工接手操作").strip(),
            "paused_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "resumed_at": None,
        }
        return self._write_takeover_state(state)

    def resume_from_takeover(self, stop_screencast: bool = True, tab: Optional[str] = None) -> Dict[str, Any]:
        """結束人工接手並交還控制權給助理，清除 Viewport 覆寫、停止 Screencast 並保留新分頁不關閉"""
        cur = self._read_takeover_state()
        tid = cur.get("tab_id") or (str(tab).strip() if tab else None)
        if tid and self.is_running():
            self._clear_viewport_override(str(tid))
            if stop_screencast:
                self.stop_screencast(tab=str(tid))
        state = {
            "active": False,
            "port": self.port,
            "tab_id": tid,
            "target_id": tid,
            "session_id": f"{self.port}:{tid}" if tid else None,
            "url": cur.get("url") or "",
            "title": cur.get("title") or "",
            "reason": "",
            "paused_at": cur.get("paused_at"),
            "resumed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        return self._write_takeover_state(state)

    def wait_if_taken_over(self, poll_interval: float = 0.5, max_wait: float = 300.0) -> bool:
        """若目前處於人工接手暫停狀態，阻塞等待交還控制權後再繼續"""
        deadline = time.perf_counter() + max(0.0, float(max_wait))
        waited = False
        while True:
            st = self._read_takeover_state()
            if not st.get("active"):
                return waited
            if time.perf_counter() >= deadline:
                return waited
            waited = True
            time.sleep(max(0.05, float(poll_interval)))

    def _encode_jpeg_60(self, raw_bytes: bytes, max_width: int = 1024, max_height: Optional[int] = None) -> bytes:
        """將原始 PNG/JPEG 影像壓縮為 JPEG（60% 畫質），支援直立高解析度不裁切"""
        if not raw_bytes:
            return b""
        try:
            from io import BytesIO
            from PIL import Image

            with Image.open(BytesIO(raw_bytes)) as img:
                rgb = img.convert("RGB")
                scale = 1.0
                if max_width and rgb.width > max_width:
                    scale = min(scale, max_width / float(rgb.width))
                if max_height and rgb.height > max_height:
                    scale = min(scale, max_height / float(rgb.height))
                if scale < 1.0:
                    new_w = max(1, int(round(rgb.width * scale)))
                    new_h = max(1, int(round(rgb.height * scale)))
                    rgb = rgb.resize((new_w, new_h), Image.Resampling.LANCZOS)
                out = BytesIO()
                rgb.save(out, format="JPEG", quality=60, optimize=True)
                return out.getvalue()
        except Exception:
            return raw_bytes
    def capture_jpeg_thumbnail(
        self,
        tab: Optional[str] = None,
        output_path: Optional[str] = None,
        sync_history_images: bool = False,
        history_images_dir: Optional[Path] = None,
    ) -> Dict[str, Any]:
        """擷取分頁畫面並儲存為 JPEG 60% 輕量縮圖，可同步寫入 history_images"""
        self.ensure_chrome()
        target = self._pick_target(tab)
        tid = target["id"]
        safe_tid = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in str(tid))[:40]
        out_p = Path(output_path).resolve() if output_path else (self.thumb_cache_dir / f"tab_{self.port}_{safe_tid}.jpg").resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)

        with self.connect_target(tid, timeout=20.0) as session:
            res = session.send("Page.captureScreenshot", {"format": "jpeg", "quality": 60}, timeout=15.0)
            b64_data = res.get("data", "")
            raw_decoded = base64.b64decode(b64_data) if b64_data else b""
            jpeg_bytes = self._encode_jpeg_60(raw_decoded)
            out_p.write_bytes(jpeg_bytes)
            page_url = session.get_url() or target.get("url", "")
            page_title = session.get_title() or target.get("title", "")

        history_filename: Optional[str] = None
        if sync_history_images and jpeg_bytes:
            target_hist_dir = (history_images_dir or (BASE_DIR / "data" / "history_images")).resolve()
            target_hist_dir.mkdir(parents=True, exist_ok=True)
            hist_name = f"relay_{int(time.time() * 1000)}_{self.port}_{safe_tid}.jpg"
            (target_hist_dir / hist_name).write_bytes(jpeg_bytes)
            history_filename = hist_name

        self._record_live_browser_state(
            status="active",
            port=self.port,
            target_id=str(tid),
            url=page_url,
            title=page_title,
            thumbnail_path=str(out_p),
            thumbnail_url=f"/api/browser/thumbnails/{out_p.name}",
            image_url=f"/api/history/images/{history_filename}" if history_filename else None,
        )

        return {
            "ok": True,
            "port": self.port,
            "target_id": tid,
            "url": page_url,
            "title": page_title,
            "thumbnail_path": str(out_p),
            "thumbnail_name": out_p.name,
            "history_image": history_filename,
            "image_url": f"/api/history/images/{history_filename}" if history_filename else None,
            "bytes": len(jpeg_bytes),
        }

    def _record_live_browser_state(
        self,
        status: str,
        port: int,
        target_id: str,
        url: str,
        title: str,
        thumbnail_path: Optional[str] = None,
        thumbnail_url: Optional[str] = None,
        image_url: Optional[str] = None,
    ) -> None:
        if port == PATROL_CDP_PORT:
            return
        try:
            payload = {
                "port": port,
                "target_id": target_id,
                "instance": "patrol" if port == PATROL_CDP_PORT else "interactive",
                "status": status,
                "url": url,
                "title": title,
                "thumbnail_path": thumbnail_path,
                "thumbnail_url": thumbnail_url,
                "image_url": image_url,
                "updated_at": time.time(),
                "updated_at_iso": time.strftime("%Y-%m-%dT%H:%M:%S"),
            }
            tmp_p = self.live_status_file.with_suffix(f".tmp.{os.getpid()}")
            tmp_p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp_p, self.live_status_file)
        except Exception:
            pass

    def _stream_key(self, target_id: str) -> str:
        return f"{self.port}:{target_id}"

    def _has_active_screencast(self, target_id: Optional[str]) -> bool:
        """檢查指定分頁是否已建立且仍在運作中的背景 Screencast 串流"""
        tid = str(target_id or "").strip()
        if not tid:
            return False
        key = self._stream_key(tid)
        with self._stream_lock:
            worker = self._stream_workers.get(key)
            if not worker:
                return False
            stop_evt = worker.get("stop_event")
            if stop_evt is not None and stop_evt.is_set():
                return False
            th = worker.get("thread")
            return bool(th and th.is_alive())

    def _get_cached_viewport(self, target_id: str) -> Optional[Tuple[int, int]]:
        key = self._stream_key(target_id)
        with self._stream_lock:
            entry = self._stream_cache.get(key)
            if not entry:
                return None
            vw = int(entry.get("viewport_width") or 0)
            vh = int(entry.get("viewport_height") or 0)
            if vw > 0 and vh > 0:
                return (vw, vh)
            return None

    def _update_stream_cache(
        self,
        target_id: str,
        payload: Dict[str, Any],
        *,
        frame_updated: bool = False,
    ) -> None:
        key = self._stream_key(target_id)
        now = time.time()
        with self._stream_lock:
            cur = dict(self._stream_cache.get(key) or {})
            cur.update(payload)
            cur["updated_at"] = now
            if frame_updated:
                cur["frame_updated_at"] = payload.get("frame_updated_at", now)
            self._stream_cache[key] = cur

    def _ensure_screencast_worker(
        self,
        target_id: str,
        quality: int = 60,
        max_width: int = 1024,
        max_height: int = 768,
    ) -> None:
        key = self._stream_key(target_id)
        with self._stream_lock:
            worker = self._stream_workers.get(key)
            if worker:
                worker["last_poll"] = time.time()
                th = worker.get("thread")
                if th and th.is_alive():
                    return
            stop_evt = threading.Event()
            worker_meta: Dict[str, Any] = {
                "stop_event": stop_evt,
                "last_poll": time.time(),
                "thread": None,
            }
            th = threading.Thread(
                target=self._screencast_worker_loop,
                args=(target_id, stop_evt, worker_meta, quality, max_width, max_height),
                name=f"cdp-screencast-{self.port}-{str(target_id)[:12]}",
                daemon=True,
            )
            worker_meta["thread"] = th
            self._stream_workers[key] = worker_meta
            th.start()

    def _screencast_worker_loop(
        self,
        target_id: str,
        stop_evt: threading.Event,
        worker_meta: Dict[str, Any],
        quality: int,
        max_width: int,
        max_height: int,
    ) -> None:
        key = self._stream_key(target_id)
        q = max(10, min(100, int(quality)))
        out_p = self.thumb_cache_dir / f"stream_{self.port}_{target_id}.jpg"
        last_meta_refresh = 0.0
        try:
            with self.connect_target(target_id, timeout=15.0) as session:
                if getattr(session, "ws_url", None):
                    self._update_stream_cache(target_id, {"ws_url": session.ws_url})
                session.send("Page.enable", timeout=5.0)
                session.send(
                    "Page.startScreencast",
                    {
                        "format": "jpeg",
                        "quality": q,
                        "maxWidth": int(max_width),
                        "maxHeight": int(max_height),
                        "everyNthFrame": 1,
                    },
                    timeout=8.0,
                )
                try:
                    while not stop_evt.is_set():
                        if time.time() - float(worker_meta.get("last_poll", 0)) > 12.0:
                            break
                        now = time.time()
                        if now - last_meta_refresh >= 1.5:
                            last_meta_refresh = now
                            try:
                                metrics = session.evaluate(
                                    """() => ({
                                        viewport_width: window.innerWidth || document.documentElement.clientWidth || 1280,
                                        viewport_height: window.innerHeight || document.documentElement.clientHeight || 900,
                                        url: window.location.href || '',
                                        title: document.title || ''
                                    })""",
                                    await_promise=False,
                                    timeout=2.0,
                                ) or {}
                                self._update_stream_cache(
                                    target_id,
                                    {
                                        "viewport_width": max(1, int(metrics.get("viewport_width") or 1280)),
                                        "viewport_height": max(1, int(metrics.get("viewport_height") or 900)),
                                        "url": metrics.get("url") or "",
                                        "title": metrics.get("title") or "",
                                    },
                                )
                            except Exception:
                                pass
                        session.ws.settimeout(0.35)
                        try:
                            raw = session.ws.recv()
                        except Exception:
                            continue
                        if not raw:
                            continue
                        msg = json.loads(raw)
                        if msg.get("method") == "Page.screencastFrame":
                            params = msg.get("params") or {}
                            frame_data = params.get("data") or ""
                            sid = params.get("sessionId")
                            if sid is not None:
                                try:
                                    session.send("Page.screencastFrameAck", {"sessionId": sid}, timeout=1.5)
                                except Exception:
                                    pass
                            if frame_data:
                                raw_bytes = base64.b64decode(frame_data)
                                jpeg_bytes = self._encode_jpeg_60(raw_bytes, max_width=max_width, max_height=max_height)
                                if jpeg_bytes:
                                    try:
                                        out_p.write_bytes(jpeg_bytes)
                                    except Exception:
                                        pass
                                    b64_out = base64.b64encode(jpeg_bytes).decode("ascii")
                                    frame_hash = hashlib.sha256(jpeg_bytes).hexdigest()[:16]
                                    meta_info = params.get("metadata") or {}
                                    cache_patch: Dict[str, Any] = {
                                        "frame_b64": b64_out,
                                        "frame_hash": frame_hash,
                                        "thumbnail_path": str(out_p),
                                    }
                                    if meta_info.get("deviceWidth") and meta_info.get("deviceHeight"):
                                        cache_patch["viewport_width"] = max(1, int(meta_info["deviceWidth"]))
                                        cache_patch["viewport_height"] = max(1, int(meta_info["deviceHeight"]))
                                    self._update_stream_cache(target_id, cache_patch, frame_updated=True)
                finally:
                    try:
                        session.send("Page.stopScreencast", timeout=2.0)
                    except Exception:
                        pass
        except Exception:
            pass
        finally:
            with self._stream_lock:
                if self._stream_workers.get(key) is worker_meta:
                    self._stream_workers.pop(key, None)

    def _detect_and_adopt_new_popup_target(
        self,
        source_tid: str,
        before_ids: set,
        quality: int = 60,
        max_width: int = 1024,
        max_height: int = 2400,
    ) -> Optional[Dict[str, Any]]:
        """偵測由 target=_blank 彈出之新分頁，並自動切換人工接手與 Screencast 串流焦點至該新分頁"""
        try:
            targets = self.list_targets()
        except Exception:
            return None
        new_pages = [
            t for t in targets
            if t.get("type") == "page"
            and t.get("id")
            and str(t.get("id")) != str(source_tid)
            and str(t.get("id")) not in before_ids
        ]
        if not new_pages:
            return None
        new_target = new_pages[-1]
        new_tid = str(new_target["id"])
        new_url = str(new_target.get("url") or "")
        new_title = str(new_target.get("title") or "")

        try:
            self.activate_target(new_tid)
        except Exception:
            pass

        cur_takeover = self._read_takeover_state()
        vw = int(cur_takeover.get("viewport_width") or 0)
        vh = int(cur_takeover.get("viewport_height") or 0)
        if vw <= 0 or vh <= 0:
            cached_vp = self._get_cached_viewport(source_tid)
            if cached_vp:
                vw, vh = cached_vp
        if cur_takeover.get("active") and vw > 0 and vh > 0:
            self._apply_viewport_override(new_tid, vw, vh)

        # 停止舊分頁串流 worker 並切換至新分頁串流 worker
        old_key = self._stream_key(source_tid)
        with self._stream_lock:
            old_worker = self._stream_workers.pop(old_key, None)
            if old_worker and old_worker.get("stop_event"):
                old_worker["stop_event"].set()
        self._ensure_screencast_worker(new_tid, quality=quality, max_width=max_width, max_height=max_height)

        if cur_takeover.get("active"):
            updated_takeover = dict(cur_takeover)
            updated_takeover["tab_id"] = new_tid
            updated_takeover["target_id"] = new_tid
            updated_takeover["session_id"] = f"{self.port}:{new_tid}"
            if new_url:
                updated_takeover["url"] = new_url
            if new_title:
                updated_takeover["title"] = new_title
            self._write_takeover_state(updated_takeover)

        return {
            "target_id": new_tid,
            "session_id": f"{self.port}:{new_tid}",
            "url": new_url,
            "title": new_title,
            "switched": True,
        }

    def capture_screencast_frame(
        self,
        tab: Optional[str] = None,
        format: str = "jpeg",
        quality: int = 60,
        max_width: int = 1024,
        max_height: int = 2400,
        every_nth_frame: int = 1,
        ack_frame: bool = True,
    ) -> Dict[str, Any]:
        """優先秒讀常駐 Screencast 畫格快取並維持背景串流；若接手中已切換至新彈出分頁則自動跟隨新分頁"""
        self.ensure_chrome()
        takeover_st = self._read_takeover_state()
        effective_tab = tab
        if takeover_st.get("active") and takeover_st.get("tab_id"):
            effective_tab = str(takeover_st["tab_id"])
        target = self._pick_target(effective_tab)
        tid = target["id"]
        key = self._stream_key(tid)
        self._ensure_screencast_worker(tid, quality=quality, max_width=max_width, max_height=max_height)

        now = time.time()
        with self._stream_lock:
            cached = dict(self._stream_cache.get(key) or {})

        frame_ts = float(cached.get("frame_updated_at", 0) or 0)
        if cached.get("frame_b64") and frame_ts > 0 and (now - frame_ts) <= 2.5:
            frame_hash = cached.get("frame_hash") or hashlib.sha256(
                base64.b64decode(cached["frame_b64"])
            ).hexdigest()[:16]
            return {
                "ok": True,
                "port": self.port,
                "instance": "patrol" if self.port == PATROL_CDP_PORT else "interactive",
                "target_id": tid,
                "session_id": f"{self.port}:{tid}",
                "url": cached.get("url") or target.get("url", ""),
                "title": cached.get("title") or target.get("title", ""),
                "viewport_width": max(1, int(cached.get("viewport_width") or 1280)),
                "viewport_height": max(1, int(cached.get("viewport_height") or 900)),
                "format": "jpeg",
                "quality": 60,
                "frame_b64": cached["frame_b64"],
                "frame_updated_at": frame_ts,
                "frame_hash": frame_hash,
                "thumbnail_path": cached.get("thumbnail_path"),
                "takeover": takeover_st,
            }

        # 超過 2.5 秒未收到新畫格（或尚無畫格快取）：先重啟 Screencast worker 並主動截圖補幀
        if frame_ts > 0 and (now - frame_ts) > 2.5:
            with self._stream_lock:
                old_worker = self._stream_workers.pop(key, None)
                if old_worker and old_worker.get("stop_event"):
                    old_worker["stop_event"].set()
            self._ensure_screencast_worker(tid, quality=quality, max_width=max_width, max_height=max_height)
        with self.connect_target(tid, timeout=15.0) as session:
            metrics = session.evaluate(
                """() => ({
                    viewport_width: window.innerWidth || document.documentElement.clientWidth || 1280,
                    viewport_height: window.innerHeight || document.documentElement.clientHeight || 900,
                    url: window.location.href || '',
                    title: document.title || ''
                })""",
                await_promise=False,
                timeout=3.0,
            ) or {}
            snap = session.send("Page.captureScreenshot", {"format": "jpeg", "quality": 60}, timeout=8.0)
            frame_data = snap.get("data") or ""

        out_p = self.thumb_cache_dir / f"stream_{self.port}_{tid}.jpg"
        raw_bytes = base64.b64decode(frame_data) if frame_data else b""
        jpeg_bytes = self._encode_jpeg_60(raw_bytes, max_width=max_width, max_height=max_height)
        if jpeg_bytes:
            out_p.write_bytes(jpeg_bytes)
            b64_out = base64.b64encode(jpeg_bytes).decode("ascii")
        else:
            b64_out = ""

        vw = max(1, int(metrics.get("viewport_width") or 1280))
        vh = max(1, int(metrics.get("viewport_height") or 900))
        cur_url = metrics.get("url") or target.get("url", "")
        cur_title = metrics.get("title") or target.get("title", "")
        frame_hash = hashlib.sha256(jpeg_bytes).hexdigest()[:16] if jpeg_bytes else None
        frame_ts = time.time() if b64_out else None
        if b64_out:
            self._update_stream_cache(
                tid,
                {
                    "frame_b64": b64_out,
                    "frame_hash": frame_hash,
                    "viewport_width": vw,
                    "viewport_height": vh,
                    "url": cur_url,
                    "title": cur_title,
                    "thumbnail_path": str(out_p),
                },
                frame_updated=True,
            )
            with self._stream_lock:
                frame_ts = float((self._stream_cache.get(key) or {}).get("frame_updated_at", frame_ts))

        return {
            "ok": True,
            "port": self.port,
            "instance": "patrol" if self.port == PATROL_CDP_PORT else "interactive",
            "target_id": tid,
            "session_id": f"{self.port}:{tid}",
            "url": cur_url,
            "title": cur_title,
            "viewport_width": vw,
            "viewport_height": vh,
            "format": "jpeg",
            "quality": 60,
            "frame_b64": b64_out,
            "frame_updated_at": frame_ts,
            "frame_hash": frame_hash,
            "thumbnail_path": str(out_p) if jpeg_bytes else None,
            "takeover": takeover_st,
        }

    def stop_screencast(self, tab: Optional[str] = None) -> Dict[str, Any]:
        """停止指定分頁的常駐背景 Screencast 串流執行緒與 CDP Screencast"""
        if not self.is_running():
            return {"ok": True, "stopped": False, "port": self.port}
        tid = self._pick_target(tab)["id"]
        key = self._stream_key(tid)
        with self._stream_lock:
            worker = self._stream_workers.pop(key, None)
            if worker and worker.get("stop_event"):
                worker["stop_event"].set()
        try:
            with self.connect_target(tid, timeout=6.0) as session:
                session.send("Page.stopScreencast", timeout=3.0)
        except Exception:
            pass
        return {"ok": True, "stopped": True, "port": self.port, "target_id": tid}

    def inject_relative_input(
        self,
        tab: Optional[str] = None,
        kind: str = "click",
        x: Optional[float] = None,
        y: Optional[float] = None,
        delta_x: float = 0.0,
        delta_y: float = 0.0,
        text: Optional[str] = None,
        key: Optional[str] = None,
        hold_ms: int = 50,
        click_count: int = 1,
        button: str = "left",
    ) -> Dict[str, Any]:
        """接收 0.0~1.0 相對座標（或鍵盤/文字輸入），優先複用快取 Viewport 寬高與現有 Screencast Target 零阻塞注入；點擊開啟新分頁時自動追蹤切換"""
        op = (kind or "click").strip().lower()
        fast_path_op = op in ("click", "long_press", "press", "scroll", "wheel")
        takeover_st = self._read_takeover_state()
        raw_tab = str(tab).strip() if tab is not None else ""
        if takeover_st.get("active") and takeover_st.get("tab_id"):
            raw_tab = str(takeover_st["tab_id"]).strip()
        has_active_stream = bool(raw_tab and self._has_active_screencast(raw_tab))

        if fast_path_op and has_active_stream:
            tid = raw_tab
        else:
            self.ensure_chrome()
            tid = self._pick_target(raw_tab or tab)["id"]
            if not has_active_stream:
                has_active_stream = self._has_active_screencast(tid)

        cached_vp = self._get_cached_viewport(tid)
        before_page_ids: Optional[set] = None
        if op in ("click", "long_press", "press") and takeover_st.get("active"):
            try:
                before_page_ids = {
                    str(t.get("id"))
                    for t in self.list_targets()
                    if t.get("type") == "page" and t.get("id")
                }
            except Exception:
                before_page_ids = None

        if op in ("click", "long_press", "press") and not has_active_stream:
            try:
                self.activate_target(tid)
            except Exception:
                pass
        with self.connect_target(tid, timeout=10.0) as session:
            if op in ("click", "long_press", "press"):
                if not has_active_stream:
                    try:
                        session.send("Page.bringToFront", timeout=2.0)
                    except Exception:
                        pass
                if x is None or y is None:
                    raise ValueError("點擊/長按操作必須提供相對座標 x 與 y (0.0 ~ 1.0)")
                eff_hold = 650 if op == "long_press" else hold_ms
                res = session.dispatch_relative_click(
                    float(x),
                    float(y),
                    button=button,
                    click_count=click_count,
                    hold_ms=eff_hold,
                    cached_viewport=cached_vp,
                )
                self._update_stream_cache(tid, {"viewport_width": res["viewport_width"], "viewport_height": res["viewport_height"]})
                active_tid = tid
                switched_info: Optional[Dict[str, Any]] = None
                if before_page_ids is not None:
                    for wait_step in (0.12, 0.18):
                        time.sleep(wait_step)
                        switched_info = self._detect_and_adopt_new_popup_target(
                            source_tid=tid,
                            before_ids=before_page_ids,
                            max_width=res["viewport_width"],
                            max_height=max(2400, res["viewport_height"]),
                        )
                        if switched_info and switched_info.get("target_id"):
                            active_tid = str(switched_info["target_id"])
                            break
                out: Dict[str, Any] = {
                    **res,
                    "kind": op,
                    "target_id": active_tid,
                    "session_id": f"{self.port}:{active_tid}",
                    "port": self.port,
                }
                if switched_info:
                    out["switched_tab"] = True
                    out["url"] = switched_info.get("url") or ""
                    out["title"] = switched_info.get("title") or ""
                return out
            if op in ("scroll", "wheel"):
                rx = 0.5 if x is None else float(x)
                ry = 0.5 if y is None else float(y)
                res = session.dispatch_relative_scroll(
                    rx,
                    ry,
                    delta_x=float(delta_x),
                    delta_y=float(delta_y),
                    cached_viewport=cached_vp,
                )
                self._update_stream_cache(tid, {"viewport_width": res["viewport_width"], "viewport_height": res["viewport_height"]})
                return {**res, "kind": op, "target_id": tid, "session_id": f"{self.port}:{tid}", "port": self.port}
            if op == "text":
                session.insert_text(str(text or ""))
                return {"ok": True, "kind": op, "target_id": tid, "session_id": f"{self.port}:{tid}", "port": self.port}
            if op == "key":
                session.press_key(str(key or "Enter"))
                return {"ok": True, "kind": op, "target_id": tid, "session_id": f"{self.port}:{tid}", "port": self.port}
            raise ValueError(f"不支援的輸入類型: {kind}")
    def normalize_navigation_url(raw_input: str) -> str:
        """將網址或搜尋關鍵字正規化：非網址字串自動轉為 Google 搜尋 URL"""
        text = (raw_input or "").strip()
        if not text:
            return "https://www.google.com"
        lower = text.lower()
        if lower.startswith(("http://", "https://")):
            return text
        if " " not in text and "." in text and not text.startswith(".") and not text.endswith("."):
            return f"https://{text}"
        encoded = urllib.parse.quote_plus(text)
        return f"https://www.google.com/search?q={encoded}"

    def open_session_tab(self, url: Optional[str] = None, background: bool = True) -> Dict[str, Any]:
        """開啟新瀏覽器分頁（預設開啟 Google），回傳標準 Session 物件供前端直接切入控制"""
        if self.port != CDP_PORT:
            raise PermissionError("僅允許在互動瀏覽器實例 (9223) 開啟新分頁")
        target_url = self.normalize_navigation_url(url or "https://www.google.com")
        opened = self.open_tab(target_url, auto_bypass=True, background=background, capture_thumbnail=True)
        tid = str(opened.get("tab_id") or "")
        return {
            "session_id": f"{self.port}:{tid}",
            "target_id": tid,
            "port": self.port,
            "instance": "interactive",
            "instance_label": "互動瀏覽器 (9223)",
            "title": opened.get("title") or target_url,
            "url": opened.get("url") or target_url,
            "active": True,
            "takeover_active": False,
            "thumbnail_url": opened.get("thumbnail_url"),
            "thumbnail_path": opened.get("thumbnail_path"),
        }

    def close_session_tab(self, target_id: str) -> Dict[str, Any]:
        """直接關閉指定互動分頁（僅允許 9223；若關閉後無分頁自動補建背景 about:blank 保活頁）"""
        if self.port != CDP_PORT:
            raise PermissionError("拒絕關閉背景巡檢瀏覽器實例 (9227) 分頁")
        tid = (target_id or "").strip()
        if not tid:
            raise ValueError("必須提供 target_id")
        if not self.is_running():
            return {"ok": True, "closed": False, "target_id": tid, "keepalive_created": False}

        key = self._stream_key(tid)
        with self._stream_lock:
            worker = self._stream_workers.pop(key, None)
            if worker and worker.get("stop_event"):
                worker["stop_event"].set()
            self._stream_cache.pop(key, None)

        closed = self.close_target(tid)
        keepalive_created = False
        try:
            remaining_pages = [t for t in self.list_targets() if t.get("type") == "page" and t.get("id")]
            if not remaining_pages:
                self.create_background_target("about:blank", background=True)
                keepalive_created = True
        except Exception:
            pass
        return {
            "ok": True,
            "closed": bool(closed),
            "port": self.port,
            "target_id": tid,
            "keepalive_created": keepalive_created,
        }

    def navigate_tab(self, action: str, tab: Optional[str] = None, url: Optional[str] = None) -> Dict[str, Any]:
        """操控分頁導覽：back | forward | reload | goto（非網址自動轉 Google 搜尋）"""
        if self.port != CDP_PORT:
            raise PermissionError("僅允許操控互動瀏覽器實例 (9223) 導覽")
        self.ensure_chrome()
        tid = self._pick_target(tab)["id"]
        op = (action or "").strip().lower()
        with self.connect_target(tid, timeout=15.0) as session:
            if op == "back":
                hist = session.send("Page.getNavigationHistory", timeout=5.0)
                idx = int(hist.get("currentIndex", 0))
                entries = hist.get("entries") or []
                if idx > 0 and idx - 1 < len(entries):
                    session.send("Page.navigateToHistoryEntry", {"entryId": entries[idx - 1]["id"]}, timeout=8.0)
                else:
                    session.evaluate("window.history.back()", await_promise=False, timeout=3.0)
                time.sleep(0.35)
            elif op == "forward":
                hist = session.send("Page.getNavigationHistory", timeout=5.0)
                idx = int(hist.get("currentIndex", 0))
                entries = hist.get("entries") or []
                if idx + 1 < len(entries):
                    session.send("Page.navigateToHistoryEntry", {"entryId": entries[idx + 1]["id"]}, timeout=8.0)
                else:
                    session.evaluate("window.history.forward()", await_promise=False, timeout=3.0)
                time.sleep(0.35)
            elif op == "reload":
                session.send("Page.reload", {"ignoreCache": False}, timeout=10.0)
                time.sleep(0.35)
            elif op == "goto":
                target_url = self.normalize_navigation_url(url or "")
                session.navigate(target_url, wait_sec=0.8)
                session.wait_for_ready(timeout=6.0)
            else:
                raise ValueError(f"不支援的導覽操作: {action}")

            cur_url = session.get_url()
            cur_title = session.get_title()

        with self._stream_lock:
            if self._stream_key(tid) in self._stream_cache:
                self._stream_cache[self._stream_key(tid)]["updated_at"] = 0.0
                self._stream_cache[self._stream_key(tid)]["frame_updated_at"] = 0.0
                self._stream_cache[self._stream_key(tid)]["url"] = cur_url
                self._stream_cache[self._stream_key(tid)]["title"] = cur_title
        return {
            "ok": True,
            "action": op,
            "port": self.port,
            "target_id": tid,
            "session_id": f"{self.port}:{tid}",
            "url": cur_url,
            "title": cur_title,
        }

    @classmethod
    def discover_active_sessions(
        cls,
        include_thumbnails: bool = True,
        ports: Optional[Tuple[int, ...]] = None,
    ) -> List[Dict[str, Any]]:
        """預設僅盤點互動實例 (port=9223) 的有效 http(s) 分頁，排除空白頁、系統頁與 9227 背景巡檢實例"""
        target_ports = ports if ports is not None else (CDP_PORT,)
        instances: List[Tuple[str, "ChromeAssistantClient"]] = []
        for p in target_ports:
            if int(p) == PATROL_CDP_PORT:
                instances.append(("patrol", cls.for_patrol()))
            else:
                instances.append(("interactive", cls(port=int(p), profile_dir=PROFILE_DIR)))
        sessions: List[Dict[str, Any]] = []
        for inst_name, inst_client in instances:
            if not inst_client.is_running():
                continue
            try:
                targets = inst_client.list_targets()
            except Exception:
                continue
            for idx, t in enumerate(targets):
                if t.get("type") != "page":
                    continue
                tid = t.get("id")
                url = (t.get("url") or "").strip()
                if not tid or not cls.is_valid_http_url(url):
                    continue
                title = (t.get("title") or "").strip() or url
                safe_tid = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in str(tid))[:40]
                cached_thumb = inst_client.thumb_cache_dir / f"tab_{inst_client.port}_{safe_tid}.jpg"
                thumb_url: Optional[str] = None
                if include_thumbnails:
                    if not cached_thumb.exists():
                        try:
                            inst_client.capture_jpeg_thumbnail(tab=str(tid), output_path=str(cached_thumb))
                        except Exception:
                            pass
                    if cached_thumb.exists():
                        thumb_url = f"/api/browser/thumbnails/{cached_thumb.name}"
                takeover = inst_client._read_takeover_state()
                is_taken_over = bool(takeover.get("active")) and (
                    not takeover.get("tab_id") or str(takeover.get("tab_id")) == str(tid)
                )
                sessions.append(
                    {
                        "session_id": f"{inst_client.port}:{tid}",
                        "target_id": str(tid),
                        "port": inst_client.port,
                        "instance": inst_name,
                        "instance_label": "互動瀏覽器 (9223)" if inst_name == "interactive" else "背景巡檢 (9227)",
                        "title": title,
                        "url": url,
                        "active": (idx == 0),
                        "takeover_active": is_taken_over,
                        "thumbnail_url": thumb_url,
                        "thumbnail_path": str(cached_thumb) if cached_thumb.exists() else None,
                    }
                )
        return sessions

    def is_running(self) -> bool:
        """檢查該 Port 是否已提供 CDP 服務"""
        try:
            req = urllib.request.Request(f"{self.cdp_url}/json/version")
            with urllib.request.urlopen(req, timeout=1.0) as resp:
                return resp.status == 200
        except Exception:
            return False

    def _get_browser_ws_url(self) -> str:
        with urllib.request.urlopen(f"{self.cdp_url}/json/version", timeout=3.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        ws_url = data.get("webSocketDebuggerUrl")
        if not ws_url:
            raise RuntimeError(f"無法從 {self.cdp_url}/json/version 取得 browser webSocketDebuggerUrl")
        return ws_url

    def list_targets(self) -> List[Dict[str, Any]]:
        with urllib.request.urlopen(f"{self.cdp_url}/json/list", timeout=5.0) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def connect_browser(self, timeout: float = 15.0) -> CDPSession:
        return CDPSession(self._get_browser_ws_url(), timeout=timeout)

    def connect_target(self, target_id: str, timeout: float = 15.0) -> CDPSession:
        if self._has_active_screencast(target_id):
            cached_ws_url: Optional[str] = None
            with self._stream_lock:
                entry = self._stream_cache.get(self._stream_key(target_id))
                if entry and entry.get("ws_url"):
                    cached_ws_url = str(entry["ws_url"])
            direct_ws_url = cached_ws_url or f"ws://127.0.0.1:{self.port}/devtools/page/{target_id}"
            try:
                return CDPSession(direct_ws_url, timeout=timeout)
            except Exception:
                pass
        targets = self.list_targets()
        for t in targets:
            if t.get("id") == target_id and t.get("webSocketDebuggerUrl"):
                return CDPSession(t["webSocketDebuggerUrl"], timeout=timeout)
        ws_url = f"ws://127.0.0.1:{self.port}/devtools/page/{target_id}"
        return CDPSession(ws_url, timeout=timeout)

    def hide_chrome_window_macos(self) -> None:
        """在 macOS 上將該 Port 對應的 Chrome 進程設為隱藏，避免初次拉起視窗閃現或搶走前景"""
        if sys.platform != "darwin":
            return
        try:
            out = subprocess.check_output(["lsof", "-ti", f"TCP:{self.port}", "-sTCP:LISTEN"], text=True).strip()
            pids = [p.strip() for p in out.splitlines() if p.strip().isdigit()]
            for pid in pids:
                script = (
                    f'tell application "System Events" to set visible of every process '
                    f'whose unix id is {pid} to false'
                )
                subprocess.run(["osascript", "-e", script], capture_output=True, timeout=2.0, check=False)
        except Exception:
            pass

    def bring_chrome_to_front_macos(self) -> None:
        """在 macOS 上將該 Port 對應的 Chrome 進程帶到前景（僅供手動登入或 focus 指令使用）"""
        if sys.platform != "darwin":
            return
        try:
            out = subprocess.check_output(["lsof", "-ti", f"TCP:{self.port}", "-sTCP:LISTEN"], text=True).strip()
            pids = [p.strip() for p in out.splitlines() if p.strip().isdigit()]
            for pid in pids:
                script = (
                    f'tell application "System Events" to set frontmost of every process '
                    f'whose unix id is {pid} to true'
                )
                subprocess.run(["osascript", "-e", script], capture_output=True, timeout=2.0, check=False)
        except Exception:
            pass

    def ensure_chrome(self, headless: bool = False, foreground: bool = False, timeout: float = 12.0) -> None:
        """確保 Chrome 正在運行，若未啟動則以真實 Chrome 核心 + --use-mock-keychain 背景拉起"""
        if self.is_running():
            if foreground:
                self.bring_chrome_to_front_macos()
            return

        if not os.path.exists(CHROME_BIN):
            raise FileNotFoundError(f"找不到 Google Chrome 執行檔：{CHROME_BIN}")

        chrome_args = [
            f"--user-data-dir={self.profile_dir}",
            f"--remote-debugging-port={self.port}",
            "--use-mock-keychain",
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-timer-throttling",
            "--disable-renderer-backgrounding",
            "--disable-backgrounding-occluded-windows",
            "--disable-features=Translate,AutoDeElevate",
            "--window-size=1280,900",
        ]
        if headless:
            chrome_args.append("--headless=new")

        popen_kwargs: Dict[str, Any] = {
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if sys.platform == "darwin" and not headless and not foreground and ".app/" in CHROME_BIN:
            app_bundle = CHROME_BIN.split(".app/", 1)[0] + ".app"
            cmd = ["open", "-g", "-n", "-a", app_bundle, "--args", *chrome_args]
            popen_kwargs["start_new_session"] = True
        else:
            cmd = [CHROME_BIN, *chrome_args]
            if sys.platform == "win32":
                creationflags = 0
                if hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
                    creationflags |= subprocess.CREATE_NEW_PROCESS_GROUP
                if hasattr(subprocess, "DETACHED_PROCESS"):
                    creationflags |= subprocess.DETACHED_PROCESS
                popen_kwargs["creationflags"] = creationflags
            else:
                popen_kwargs["start_new_session"] = True

        subprocess.Popen(cmd, **popen_kwargs)

        start_t = time.perf_counter()
        while time.perf_counter() - start_t < timeout:
            if self.is_running():
                if not foreground and not headless:
                    time.sleep(0.25)
                    self.hide_chrome_window_macos()
                elif foreground:
                    self.bring_chrome_to_front_macos()
                return
            time.sleep(0.3)

        raise TimeoutError(f"Chrome CDP 啟動超時 ({timeout}s)，未能於 {self.cdp_url} 回應。")

    @contextmanager
    def session_lock(self, owner: str = "browser-relay", timeout: float = 45.0):
        """跨進程輕量級 CDP 操作互斥鎖 (按 port 隔離，避免不同實例互相阻塞)"""
        self.lock_file.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.lock_file), os.O_CREAT | os.O_RDWR, 0o600)
        acquired = False
        start_t = time.perf_counter()
        try:
            while True:
                try:
                    if fcntl:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    elif msvcrt:
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    acquired = True
                    break
                except (IOError, OSError):
                    if time.perf_counter() - start_t >= timeout:
                        print(f"⚠️ [Chrome-CDP:{self.port}] 等待互斥鎖逾時 ({timeout}s)，強制繼續 ({owner})...", file=sys.stderr)
                        break
                    time.sleep(0.15)

            if acquired:
                try:
                    self.lock_meta_file.write_text(
                        json.dumps(
                            {
                                "owner": owner,
                                "pid": os.getpid(),
                                "port": self.port,
                                "acquired_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                            },
                            ensure_ascii=False,
                        ),
                        encoding="utf-8",
                    )
                except Exception:
                    pass
            yield
        finally:
            if acquired:
                try:
                    self.lock_meta_file.unlink(missing_ok=True)
                except Exception:
                    pass
                try:
                    if fcntl:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                    elif msvcrt:
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                except Exception:
                    pass
            try:
                os.close(fd)
            except Exception:
                pass

    def create_background_target(self, url: str = "about:blank", background: bool = True) -> str:
        """透過原生 CDP Target.createTarget 建立分頁（預設 background=True 完全不搶前景）"""
        with self.connect_browser(timeout=10.0) as browser_cdp:
            res = browser_cdp.send("Target.createTarget", {"url": url, "background": background})
            tid = res.get("targetId")
            if not tid:
                raise RuntimeError(f"Target.createTarget 未回傳 targetId: {res}")
            return tid

    def close_target(self, target_id: str) -> bool:
        """透過原生 CDP Target.closeTarget 精準關閉分頁（不觸發 OS 視窗激活）"""
        if not target_id:
            return False
        try:
            with self.connect_browser(timeout=5.0) as browser_cdp:
                res = browser_cdp.send("Target.closeTarget", {"targetId": target_id})
                return bool(res.get("success", True))
        except Exception:
            try:
                with urllib.request.urlopen(f"{self.cdp_url}/json/close/{target_id}", timeout=3.0):
                    return True
            except Exception:
                return False

    def activate_target(self, target_id: str) -> bool:
        """將指定分頁切至前景（僅供手動登入或 focus 指令使用）"""
        try:
            with self.connect_browser(timeout=5.0) as browser_cdp:
                browser_cdp.send("Target.activateTarget", {"targetId": target_id})
            self.bring_chrome_to_front_macos()
            return True
        except Exception:
            return False

    def create_persistent_tab(self, url: str = "about:blank", background: bool = True) -> Optional[str]:
        """建立持久化分頁，預設 background=True 走原生 CDP 不搶前景"""
        try:
            return self.create_background_target(url=url, background=background)
        except Exception:
            encoded = urllib.parse.quote(url, safe=":/?&=#")
            req = urllib.request.Request(f"{self.cdp_url}/json/new?{encoded}", method="PUT")
            try:
                with urllib.request.urlopen(req, timeout=5.0) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    return data.get("id")
            except Exception:
                return None

    def cleanup_domain_targets(self, domain_keywords: Tuple[str, ...]) -> int:
        """
        精準關閉指定域名之 page / shared_worker / iframe，
        並確保至少保留 1 個背景 `about:blank` 保活分頁（全程 background=True 不搶前景）。
        """
        if not self.is_running():
            return 0
        closed_count = 0
        try:
            targets = self.list_targets()
            remaining_pages = [
                t for t in targets
                if t.get("type") == "page"
                and not any(k in t.get("url", "") for k in domain_keywords)
            ]
            if not remaining_pages:
                self.create_background_target("about:blank", background=True)
                time.sleep(0.1)

            for t in targets:
                tid = t.get("id")
                url = t.get("url", "")
                ttype = t.get("type", "")
                if tid and ttype in ("page", "shared_worker", "iframe") and any(k in url for k in domain_keywords):
                    if self.close_target(tid):
                        closed_count += 1
        except Exception as e:
            print(f"⚠️ [Chrome-CDP:{self.port}] 清理域名分頁時發生非致命警告: {e}", file=sys.stderr)
        return closed_count

    def gc_tabs(self, max_tabs: int = 8, keep_domains: Tuple[str, ...] = ()) -> Dict[str, Any]:
        """回收多餘空白頁與超過上限的閒置殭屍分頁（全程原生 CDP 背景關閉，不搶前景）"""
        if not self.is_running():
            return {"ok": True, "closed": 0, "remaining": 0}

        closed_ids: List[str] = []
        try:
            targets = self.list_targets()
            pages = [t for t in targets if t.get("type") == "page" and t.get("id")]
            blank_pages = [p for p in pages if p.get("url", "") in ("about:blank", "chrome://newtab/")]
            content_pages = [p for p in pages if p.get("url", "") not in ("about:blank", "chrome://newtab/")]

            if len(blank_pages) > 1:
                for bp in blank_pages[1:]:
                    tid = bp["id"]
                    if self.close_target(tid):
                        closed_ids.append(tid)
                blank_pages = blank_pages[:1]

            remaining_total = len(content_pages) + len(blank_pages)
            if remaining_total > max_tabs:
                excess = remaining_total - max_tabs
                candidates = [
                    p for p in reversed(content_pages)
                    if not (keep_domains and any(k in p.get("url", "") for k in keep_domains))
                ]
                for victim in candidates[:excess]:
                    tid = victim["id"]
                    if self.close_target(tid):
                        closed_ids.append(tid)

            return {
                "ok": True,
                "closed": len(closed_ids),
                "closed_ids": closed_ids,
                "remaining": max(0, len(pages) - len(closed_ids)),
            }
        except Exception as e:
            return {"ok": False, "error": str(e), "closed": len(closed_ids)}

    def get_status(self) -> Dict[str, Any]:
        """取得目前引擎健康狀態與資訊"""
        running = self.is_running()
        version_data = {}
        if running:
            try:
                with urllib.request.urlopen(f"{self.cdp_url}/json/version", timeout=1.5) as resp:
                    version_data = json.loads(resp.read().decode())
            except Exception as e:
                version_data = {"error": str(e)}

        lock_holder = None
        if self.lock_meta_file.exists():
            try:
                lock_holder = json.loads(self.lock_meta_file.read_text(encoding="utf-8"))
            except Exception:
                pass

        return {
            "engine": "Chrome-Assistant (Pure Native CDP)",
            "running": running,
            "port": self.port,
            "cdp_url": self.cdp_url,
            "profile_dir": self.profile_dir,
            "chrome_bin": CHROME_BIN,
            "lock_holder": lock_holder,
            "version": version_data,
        }

    def _pick_target(
        self,
        tab_identifier: Optional[str] = None,
        exclude_domains: Tuple[str, ...] = ("facebook.com" + "/groups/", "seller.shopee.tw"),
    ) -> Dict[str, Any]:
        """依據索引、Target ID 或 URL/標題選擇頁面目標；若無則建立背景分頁"""
        targets = [t for t in self.list_targets() if t.get("type") == "page" and t.get("id")]
        if not targets:
            tid = self.create_background_target("about:blank", background=True)
            time.sleep(0.15)
            targets = [t for t in self.list_targets() if t.get("id") == tid]
            return targets[0] if targets else {"id": tid, "url": "about:blank", "title": ""}

        if tab_identifier is None:
            for t in targets:
                u = (t.get("url") or "").strip()
                if u not in ("about:blank", "chrome://newtab/", "") and not any(d in u for d in exclude_domains):
                    return t
            for t in targets:
                u = (t.get("url") or "").strip()
                if u not in ("about:blank", "chrome://newtab/", ""):
                    return t
            return targets[0]

        if str(tab_identifier).isdigit():
            idx = int(tab_identifier)
            if 0 <= idx < len(targets):
                return targets[idx]

        needle = str(tab_identifier).lower()
        for t in targets:
            if needle == str(t.get("id", "")).lower():
                return t
        for t in targets:
            if needle in (t.get("url") or "").lower() or needle in (t.get("title") or "").lower():
                return t

        return self._pick_target(None, exclude_domains=exclude_domains)

    def check_and_bypass_captcha(self, session: CDPSession, max_wait: float = 2.0) -> bool:
        """
        通用防爬蟲驗證盾自動自愈 (原生 CDP Input.dispatchMouseEvent 模擬長按)
        支援 PerimeterX / HUMAN Security (Press & Hold) 與 Cloudflare Turnstile。
        """
        try:
            probe = session.evaluate(
                """() => {
                    const title = document.title || '';
                    const px = document.querySelector('#px-captcha, iframe[id*="px-captcha"]');
                    let pxBox = null;
                    if (px) {
                        const r = px.getBoundingClientRect();
                        if (r.width > 0 && r.height > 0) {
                            pxBox = { x: r.x, y: r.y, width: r.width, height: r.height };
                        }
                    }
                    const cf = document.querySelector('iframe[src*="challenges.cloudflare.com"], .cf-turnstile');
                    let cfBox = null;
                    if (cf) {
                        const r = cf.getBoundingClientRect();
                        if (r.width > 0 && r.height > 0) {
                            cfBox = { x: r.x, y: r.y, width: r.width, height: r.height };
                        }
                    }
                    return {
                        isPx: Boolean(pxBox) || title.includes('Access to this page has been denied'),
                        pxBox,
                        cfBox
                    };
                }""",
                await_promise=False,
                timeout=3.0,
            ) or {}

            if probe.get("isPx"):
                print("🛡️ [Anti-Bot] 偵測到 PerimeterX 驗證盾 (Press & Hold)，正在透過原生 CDP 長按解鎖...", file=sys.stderr)
                cx, cy = 640.0, 515.0
                box = probe.get("pxBox")
                if box:
                    cx = box["x"] + box["width"] / 2.0
                    cy = box["y"] + box["height"] * 0.64

                session.mouse_move(cx, cy, steps=10)
                time.sleep(0.25)
                session.send("Input.dispatchMouseEvent", {"type": "mousePressed", "x": cx, "y": cy, "button": "left", "clickCount": 1})
                time.sleep(11.5)
                session.send("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": cx, "y": cy, "button": "left", "clickCount": 1})
                print("🛡️ [Anti-Bot] 滑鼠已釋放，等候頁面重新驗證導航...", file=sys.stderr)
                time.sleep(3.5)
                return True

            cf_box = probe.get("cfBox")
            if cf_box:
                print("🛡️ [Anti-Bot] 偵測到 Cloudflare Turnstile 驗證框，嘗試點擊核取...", file=sys.stderr)
                cx = cf_box["x"] + min(30.0, cf_box["width"] / 2.0)
                cy = cf_box["y"] + cf_box["height"] / 2.0
                session.mouse_click(cx, cy)
                time.sleep(2.0)
                return True
        except Exception as e:
            print(f"⚠️ [Anti-Bot] 驗證盾偵測檢查異常 (已略過): {e}", file=sys.stderr)
        return False

    def _js_dom_action_once(self, session: CDPSession, action_payload: Dict[str, Any]) -> Dict[str, Any]:
        """單次 DOM 動作執行：含零標籤座標碰撞偵測與動態選單可見選項解析"""
        return session.call_function(
            """(cfg) => {
                const isVisible = (el) => {
                    if (!el || el.nodeType !== 1) return false;
                    const st = window.getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                };

                const isRenderedVisible = (el) => {
                    if (!isVisible(el)) return false;
                    if (el.offsetParent !== null) return true;
                    const st = window.getComputedStyle(el);
                    return st.position === 'fixed';
                };

                const findEl = () => {
                    let refId = (cfg.ref || '').trim();
                    if (refId) {
                        const byRef = document.querySelector('[data-ag-ref="' + refId + '"]');
                        if (byRef && isVisible(byRef)) return byRef;
                    }
                    let sel = (cfg.selector || '').trim();
                    let text = cfg.text || '';
                    let label = cfg.label || '';
                    let placeholder = cfg.placeholder || '';

                    if (sel.startsWith('text=')) { text = sel.slice(5); sel = ''; }
                    else if (sel.startsWith('label=')) { label = sel.slice(6); sel = ''; }
                    else if (sel.startsWith('placeholder=')) { placeholder = sel.slice(12); sel = ''; }

                    if (label) {
                        const labels = Array.from(document.querySelectorAll('label'));
                        for (const l of labels) {
                            if ((l.innerText || '').includes(label)) {
                                if (l.htmlFor) {
                                    const target = document.getElementById(l.htmlFor);
                                    if (target && isVisible(target)) return target;
                                }
                                const nested = l.querySelector('input, select, textarea, [role="combobox"], [aria-haspopup]');
                                if (nested && isVisible(nested)) return nested;
                            }
                        }
                    }

                    if (placeholder) {
                        const inputs = Array.from(document.querySelectorAll('input, textarea'));
                        const found = inputs.find(el => isVisible(el) && (el.getAttribute('placeholder') || '').includes(placeholder));
                        if (found) return found;
                    }

                    if (text) {
                        const cands = Array.from(document.querySelectorAll('button, a, [role="button"], [role="tab"], [role="link"], label, span, div'));
                        const exact = cands.find(el => isVisible(el) && (el.innerText || '').trim() === text);
                        if (exact) return exact;
                        const fuzzy = cands.find(el => isVisible(el) && (el.innerText || '').includes(text));
                        if (fuzzy) return fuzzy;
                    }

                    if (sel) {
                        try {
                            const els = Array.from(document.querySelectorAll(sel));
                            const vis = els.find(isVisible);
                            if (vis) return vis;
                            if (els[0]) return els[0];
                        } catch (e) {}

                        if (!/[#.\[\]>:\/@]/.test(sel)) {
                            const cands = Array.from(document.querySelectorAll('button, a, [role="button"], span, div'));
                            const fuzzy = cands.find(el => isVisible(el) && (el.innerText || '').includes(sel));
                            if (fuzzy) return fuzzy;
                        }
                    }
                    return null;
                };

                const findOverlayContainer = (hitEl, targetEl) => {
                    if (!hitEl || hitEl === targetEl) return null;
                    if (targetEl.contains(hitEl) || hitEl.contains(targetEl)) return null;
                    let cur = hitEl;
                    let chosen = null;
                    while (cur && cur !== document.body && cur !== document.documentElement) {
                        if (cur.contains(targetEl)) break;
                        const st = window.getComputedStyle(cur);
                        const pos = st.position;
                        const z = parseInt(st.zIndex || '0', 10) || 0;
                        const r = cur.getBoundingClientRect();
                        const coversMuch = r.width >= window.innerWidth * 0.3 && r.height >= window.innerHeight * 0.2;
                        if (pos === 'fixed' || pos === 'sticky' || z >= 10 || coversMuch) {
                            chosen = cur;
                        }
                        cur = cur.parentElement;
                    }
                    const root = chosen || hitEl;
                    if (!root || root.contains(targetEl)) return null;
                    const extractButtons = (container) => {
                        const btns = Array.from(container.querySelectorAll('button, a[href], input[type="button"], input[type="submit"], [role="button"], [tabindex]'));
                        const out = [];
                        const seen = new Set();
                        for (const b of btns) {
                            if (!isVisible(b)) continue;
                            const t = (b.innerText || b.value || b.getAttribute('aria-label') || '').trim().replace(/\s+/g, ' ');
                            if (!t || t.length > 40 || seen.has(t)) continue;
                            seen.add(t);
                            const br = b.getBoundingClientRect();
                            out.push({ text: t, x: br.left + br.width / 2, y: br.top + br.height / 2 });
                        }
                        return out;
                    };
                    let buttons = extractButtons(root);
                    let text = (root.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 800);
                    // 若命中無文字全螢幕暗色背板，嘗試往同層高層級浮動卡片補抓內文與按鈕
                    if (!text && buttons.length === 0 && root.parentElement) {
                        const siblings = Array.from(root.parentElement.children).filter(s => s !== root && isVisible(s) && !s.contains(targetEl));
                        for (const sib of siblings) {
                            const st = window.getComputedStyle(sib);
                            const z = parseInt(st.zIndex || '0', 10) || 0;
                            if (st.position === 'fixed' || st.position === 'absolute' || z >= 10) {
                                const sibBtns = extractButtons(sib);
                                const sibText = (sib.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 800);
                                if (sibText || sibBtns.length > 0) {
                                    text = sibText;
                                    buttons = sibBtns;
                                    break;
                                }
                            }
                        }
                    }
                    return {
                        blocked: true,
                        hitTag: (hitEl.tagName || '').toLowerCase(),
                        containerTag: (root.tagName || '').toLowerCase(),
                        text,
                        buttons,
                    };
                };

                const detectCollision = (targetEl, cx, cy) => {
                    if (typeof document.elementFromPoint !== 'function') return null;
                    const hit = document.elementFromPoint(cx, cy);
                    if (!hit) return null;
                    return findOverlayContainer(hit, targetEl);
                };

                if (cfg.op === 'dismiss_overlay') {
                    const targetBtnText = (cfg.button_text || '').trim();
                    if (targetBtnText) {
                        const cands = Array.from(document.querySelectorAll('button, a[href], input[type="button"], input[type="submit"], [role="button"], [tabindex]'));
                        const exact = cands.find(b => isVisible(b) && ((b.innerText || b.value || b.getAttribute('aria-label') || '').trim() === targetBtnText));
                        const fuzzy = exact || cands.find(b => isVisible(b) && ((b.innerText || b.value || b.getAttribute('aria-label') || '').trim().includes(targetBtnText)));
                        if (fuzzy) {
                            fuzzy.click();
                            return { ok: true, dismissed: true, method: 'click_button', button: targetBtnText };
                        }
                    }
                    if (typeof cfg.bx === 'number' && typeof cfg.by === 'number' && typeof document.elementFromPoint === 'function') {
                        const byCoord = document.elementFromPoint(cfg.bx, cfg.by);
                        if (byCoord) {
                            byCoord.click();
                            return { ok: true, dismissed: true, method: 'click_coord' };
                        }
                    }
                    return { ok: false, dismissed: false };
                }

                const el = findEl();
                if (!el) return { ok: false, error: '找不到符合條件的可見元素' };

                el.scrollIntoView({ block: 'center', inline: 'center' });
                const rect = el.getBoundingClientRect();
                const cx = rect.left + rect.width / 2;
                const cy = rect.top + rect.height / 2;

                if ((cfg.op === 'click' || cfg.op === 'select') && !cfg.skip_collision) {
                    const overlay = detectCollision(el, cx, cy);
                    if (overlay) {
                        return { ok: false, blocked: true, overlay, x: cx, y: cy };
                    }
                }

                if (cfg.op === 'click') {
                    el.click();
                    return { ok: true, x: cx, y: cy };
                }

                if (cfg.op === 'fill' || cfg.op === 'type') {
                    el.focus();
                    const proto = el.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
                    const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
                    const nextVal = cfg.clear ? cfg.value : ((el.value || '') + cfg.value);
                    if (setter) setter.call(el, nextVal);
                    else el.value = nextVal;
                    el.dispatchEvent(new Event('input', { bubbles: true }));
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                    return { ok: true, x: cx, y: cy };
                }

                if (cfg.op === 'select') {
                    const isNativeSelect = (el.tagName || '').toUpperCase() === 'SELECT';
                    if (isNativeSelect) {
                        const opts = Array.from(el.options || []);
                        const matched = opts.find(o => o.value === cfg.value || (o.text || '').trim().includes(cfg.value));
                        if (!matched) {
                            const visTexts = opts.map(o => (o.text || o.value || '').trim()).filter(Boolean);
                            return { ok: false, error: '找不到下拉選項: ' + cfg.value + '（可用選項: ' + JSON.stringify(visTexts) + '）', visible_options: visTexts };
                        }
                        el.value = matched.value;
                        el.dispatchEvent(new Event('change', { bubbles: true }));
                        return { ok: true, x: cx, y: cy };
                    }

                    // 非原生下拉選單：先點擊展開，再過濾僅擷取畫面上真正可見（offsetParent !== null）的選項
                    const collectVisibleDropdownOptions = () => {
                        const optNodes = Array.from(document.querySelectorAll('[role="option"], [role="menuitem"], [role="menuitemradio"], li, option, [data-value]'));
                        const out = [];
                        const seen = new Set();
                        for (const node of optNodes) {
                            if (node === el || node.contains(el)) continue;
                            if (node.offsetParent === null) continue;
                            if (!isRenderedVisible(node)) continue;
                            const t = (node.innerText || node.textContent || '').trim().replace(/\s+/g, ' ');
                            if (!t || t.length > 80 || seen.has(t)) continue;
                            seen.add(t);
                            out.push({ node, text: t });
                        }
                        return out;
                    };

                    let visOpts = collectVisibleDropdownOptions();
                    if (visOpts.length === 0) {
                        el.click();
                        visOpts = collectVisibleDropdownOptions();
                    }

                    const visTexts = visOpts.map(o => o.text);
                    if (visOpts.length === 0) {
                        return { ok: false, error: '展開下拉選單後未偵測到任何可見選項 (offsetParent !== null)', visible_options: [] };
                    }

                    const targetChoice = (cfg.resolved_option || cfg.value || '').trim();
                    const exact = visOpts.find(o => o.text === targetChoice);
                    const fuzzy = exact || visOpts.find(o => o.text.includes(targetChoice) || targetChoice.includes(o.text));
                    if (fuzzy) {
                        fuzzy.node.click();
                        return { ok: true, x: cx, y: cy, selected: fuzzy.text, visible_options: visTexts };
                    }

                    if (cfg.resolved_option === '__NO_MATCH__') {
                        return {
                            ok: false,
                            error: '找不到符合的可見下拉選項: ' + cfg.value + '；當下可見選項: ' + JSON.stringify(visTexts),
                            visible_options: visTexts,
                        };
                    }

                    return {
                        ok: false,
                        needs_semantic_select: true,
                        visible_options: visTexts,
                        x: cx,
                        y: cy,
                    };
                }

                return { ok: false, error: '不支援的操作: ' + cfg.op };
            }""",
            action_payload,
            await_promise=False,
            timeout=8.0,
        ) or {"ok": False, "error": "無回傳"}

    def _resolve_overlay_collision(
        self,
        session: CDPSession,
        overlay_info: Dict[str, Any],
        action_payload: Dict[str, Any],
        tab_id: Optional[str] = None,
        task_goal: str = "",
    ) -> None:
        """處理座標碰撞攔截：低風險自動解除遮罩，高風險立即暫停並交還主人接手"""
        goal_desc = task_goal or str(
            action_payload.get("task_goal")
            or action_payload.get("text")
            or action_payload.get("label")
            or action_payload.get("selector")
            or action_payload.get("value")
            or action_payload.get("op")
            or "執行網頁操作"
        )
        decision = _classify_overlay_risk(overlay_info, task_goal=goal_desc)
        if decision.get("risk") == "high_risk" or decision.get("action") == "takeover":
            reason = str(decision.get("reason") or "偵測到高風險不可逆確認視窗，需主人接手")
            takeover_state = self.pause_for_takeover(tab=tab_id, reason=reason)
            raise TakeoverRequiredError(reason, takeover_state=takeover_state, overlay_info=overlay_info)

        btn_text = str(decision.get("button_text") or "").strip()
        matched_btn = None
        if btn_text:
            for b in (overlay_info.get("buttons") or []):
                bt = str(b.get("text") or "").strip()
                if bt == btn_text or btn_text in bt:
                    matched_btn = b
                    break

        if decision.get("action") == "click_button" and (btn_text or matched_btn):
            dismiss_payload: Dict[str, Any] = {
                "op": "dismiss_overlay",
                "button_text": btn_text,
            }
            if matched_btn:
                dismiss_payload["bx"] = matched_btn.get("x")
                dismiss_payload["by"] = matched_btn.get("y")
            d_res = self._js_dom_action_once(session, dismiss_payload)
            if d_res.get("ok"):
                time.sleep(0.15)
                return

        try:
            session.press_key("Escape")
            time.sleep(0.15)
        except Exception:
            pass

    def _js_dom_action(
        self,
        session: CDPSession,
        action_payload: Dict[str, Any],
        tab_id: Optional[str] = None,
        task_goal: str = "",
        max_overlay_retries: int = 2,
    ) -> Dict[str, Any]:
        """在頁面內執行語意元素定位與操作（整合零標籤遮罩自愈、風險分級煞車與動態可見選單解析）"""
        cur_payload = dict(action_payload)
        for _attempt in range(max_overlay_retries + 1):
            res = self._js_dom_action_once(session, cur_payload)
            if res.get("blocked") and isinstance(res.get("overlay"), dict):
                if _attempt >= max_overlay_retries:
                    return {"ok": False, "error": "目標元素持續被浮動遮罩阻擋，無法完成操作", "overlay": res["overlay"]}
                self._resolve_overlay_collision(
                    session,
                    res["overlay"],
                    cur_payload,
                    tab_id=tab_id,
                    task_goal=task_goal,
                )
                continue

            if res.get("needs_semantic_select"):
                vis_opts = [str(x) for x in (res.get("visible_options") or []) if str(x).strip()]
                goal_desc = task_goal or str(cur_payload.get("label") or cur_payload.get("selector") or "選取下拉選項")
                matched_opt = _match_dropdown_option_semantically(
                    str(cur_payload.get("value") or ""),
                    vis_opts,
                    task_goal=goal_desc,
                )
                retry_payload = dict(cur_payload)
                retry_payload["skip_collision"] = True
                retry_payload["resolved_option"] = matched_opt if matched_opt else "__NO_MATCH__"
                return self._js_dom_action_once(session, retry_payload)

            return res
        return {"ok": False, "error": "DOM 操作未完成"}

    def open_tab(self, url: str, auto_bypass: bool = True, background: bool = True, capture_thumbnail: bool = True) -> Dict[str, Any]:
        """在 Chrome-Assistant 中開啟新分頁並導航至 URL（預設 background=True 不搶前景）"""
        self.ensure_chrome()
        with self.session_lock("browser-relay:open", timeout=30.0):
            self.gc_tabs(max_tabs=10, keep_domains=("facebook.com", "shopee.tw"))
            tid = self.create_background_target("about:blank", background=background)
            with self.connect_target(tid, timeout=25.0) as session:
                session.navigate(url, wait_sec=1.5)
                session.wait_for_ready(timeout=10.0)
                if auto_bypass:
                    self.check_and_bypass_captcha(session)
                final_title = session.get_title()
                final_url = session.get_url()
            thumb_info: Dict[str, Any] = {}
            if capture_thumbnail:
                try:
                    thumb_info = self.capture_jpeg_thumbnail(tab=tid, sync_history_images=True)
                except Exception:
                    thumb_info = {}
            return {
                "ok": True,
                "title": final_title,
                "url": final_url,
                "tab_id": tid,
                "port": self.port,
                "session_id": f"{self.port}:{tid}",
                "thumbnail_path": thumb_info.get("thumbnail_path"),
                "thumbnail_url": f"/api/browser/thumbnails/{thumb_info['thumbnail_name']}" if thumb_info.get("thumbnail_name") else None,
                "history_image_url": thumb_info.get("image_url"),
            }
    def get_tabs(self) -> List[Dict[str, Any]]:
        """取得所有當前開啟的分頁"""
        self.ensure_chrome()
        targets = [t for t in self.list_targets() if t.get("type") == "page"]
        tabs = []
        for idx, t in enumerate(targets):
            tabs.append(
                {
                    "index": idx,
                    "target_id": t.get("id", str(idx)),
                    "title": t.get("title") or "(載入中...)",
                    "url": t.get("url", ""),
                    "active": (idx == 0),
                }
            )
        return tabs

    def read_page(
        self,
        url: Optional[str] = None,
        tab: Optional[str] = None,
        selector: Optional[str] = None,
        auto_bypass: bool = True,
    ) -> Dict[str, Any]:
        """讀取頁面結構與乾淨文字，若指定 url 則於背景分頁導航"""
        self.ensure_chrome()
        if url:
            tid = self.create_background_target("about:blank", background=True)
        else:
            tid = self._pick_target(tab)["id"]

        with self.connect_target(tid, timeout=25.0) as session:
            if url:
                session.navigate(url, wait_sec=2.0)
                session.wait_for_ready(timeout=10.0)
            if auto_bypass:
                self.check_and_bypass_captcha(session)

            if selector:
                text = session.call_function(
                    """(sel) => {
                        const el = document.querySelector(sel);
                        return el ? el.innerText.trim() : '';
                    }""",
                    selector,
                    await_promise=False,
                    timeout=8.0,
                ) or ""
            else:
                text = session.evaluate(
                    """() => {
                        const clone = document.body.cloneNode(true);
                        clone.querySelectorAll("script, style, noscript, svg, iframe, [aria-hidden='true'], [hidden]").forEach(e => e.remove());
                        return clone.innerText.trim();
                    }""",
                    await_promise=False,
                    timeout=8.0,
                ) or ""

            return {
                "title": session.get_title(),
                "url": session.get_url(),
                "length": len(text),
                "text": text,
            }

    _STEALTH_DOMAINS = ("inline.app", "opentable.", "tixcraft.com", "kktix.", "shopee.tw", "facebook.com")

    def _should_use_stealth(self, url: str = "", fast: Optional[bool] = None, stealth: Optional[bool] = None) -> bool:
        if stealth:
            return True
        if fast:
            return False
        lower_url = (url or "").lower()
        return any(dom in lower_url for dom in self._STEALTH_DOMAINS)

    def _ref_cache_file(self, target_id: str) -> Path:
        safe_tid = re.sub(r"[^A-Za-z0-9_.-]", "_", str(target_id or "default"))
        return TEMP_DIR / f"browser_relay_refs_{self.port}_{safe_tid}.json"

    def _save_ref_map(self, target_id: str, elements: List[Dict[str, Any]]) -> None:
        try:
            ref_map = {
                str(el["ref"]): {
                    "selector": el.get("suggested") or el.get("id") or "",
                    "text": el.get("text") or "",
                    "label": el.get("label") or "",
                    "placeholder": el.get("placeholder") or "",
                    "tag": el.get("tag") or "",
                }
                for el in elements
                if el.get("ref")
            }
            self._ref_cache_file(target_id).write_text(json.dumps(ref_map, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    def _apply_ref_to_payload(self, target_id: str, payload: Dict[str, Any], ref: Optional[str]) -> Dict[str, Any]:
        raw_ref = str(ref or "").strip()
        if not raw_ref:
            return payload
        norm_ref = f"e{raw_ref}" if raw_ref.isdigit() else raw_ref
        out = dict(payload)
        out["ref"] = norm_ref
        try:
            cache_path = self._ref_cache_file(target_id)
            if cache_path.exists():
                ref_map = json.loads(cache_path.read_text(encoding="utf-8"))
                meta = ref_map.get(norm_ref)
                if isinstance(meta, dict):
                    if not out.get("selector") and meta.get("selector"):
                        out["selector"] = meta["selector"]
                    if not out.get("text") and meta.get("text"):
                        out["text"] = meta["text"]
                    if not out.get("label") and meta.get("label"):
                        out["label"] = meta["label"]
                    if not out.get("placeholder") and meta.get("placeholder"):
                        out["placeholder"] = meta["placeholder"]
        except Exception:
            pass
        return out

    def inspect_page(
        self,
        tab: Optional[str] = None,
        interactive_only: bool = True,
        auto_bypass: bool = True,
    ) -> Dict[str, Any]:
        """可互動元素語意快照 (Semantic DOM Snapshot，含 ref 短編號)"""
        self.ensure_chrome()
        tid = self._pick_target(tab)["id"]
        with self.connect_target(tid, timeout=20.0) as session:
            if auto_bypass:
                self.check_and_bypass_captcha(session)

            js_code = """() => {
                const isVisible = (el) => {
                    if (!el) return false;
                    const style = window.getComputedStyle(el);
                    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
                    const rect = el.getBoundingClientRect();
                    return rect.width > 0 && rect.height > 0;
                };

                const elements = [];
                const query = 'button, a[href], input, select, textarea, [role="button"], [role="checkbox"], [role="tab"], [role="link"], [data-cy], [data-date]';
                const all = Array.from(document.querySelectorAll(query));

                let refIdx = 0;
                for (const el of all) {
                    if (!isVisible(el)) continue;
                    refIdx += 1;
                    const refId = 'e' + refIdx;
                    el.setAttribute('data-ag-ref', refId);
                    const tag = el.tagName.toLowerCase();
                    const role = el.getAttribute('role') || '';
                    const type = el.getAttribute('type') || '';
                    const id = el.id ? '#' + el.id : '';
                    const name = el.getAttribute('name') || '';
                    const placeholder = el.getAttribute('placeholder') || '';
                    const ariaLabel = el.getAttribute('aria-label') || '';
                    const dataCy = el.getAttribute('data-cy') || '';
                    const dataDate = el.getAttribute('data-date') || '';
                    const disabled = el.disabled || el.getAttribute('aria-disabled') === 'true' || el.classList.contains('disabled');

                    let labelText = '';
                    if (el.id) {
                        const l = document.querySelector('label[for="' + el.id + '"]');
                        if (l) labelText = l.innerText.trim();
                    }
                    if (!labelText && el.closest('label')) {
                        labelText = el.closest('label').innerText.trim();
                    }

                    let rawText = (el.innerText || el.value || ariaLabel || placeholder || '').trim();
                    rawText = rawText.replace(/\\s+/g, ' ').slice(0, 50);

                    let suggested = '';
                    if (dataCy) suggested = '[data-cy="' + dataCy + '"]';
                    else if (dataDate) suggested = '[data-date="' + dataDate + '"]';
                    else if (id) suggested = id;
                    else if (placeholder) suggested = 'placeholder="' + placeholder + '"';
                    else if (labelText) suggested = 'label="' + labelText + '"';
                    else if (rawText && rawText.length <= 25 && tag !== 'select') suggested = 'text="' + rawText + '"';
                    else if (name) suggested = '[name="' + name + '"]';

                    elements.push({
                        ref: refId,
                        tag, type, role, text: rawText, id, name,
                        placeholder, label: labelText, disabled, suggested
                    });
                }
                return elements;
            }"""

            items = session.evaluate(js_code, await_promise=False, timeout=10.0) or []
            self._save_ref_map(tid, items)
            return {
                "title": session.get_title(),
                "url": session.get_url(),
                "count": len(items),
                "elements": items,
            }

    def click_element(
        self,
        selector: Optional[str] = None,
        text: Optional[str] = None,
        label: Optional[str] = None,
        placeholder: Optional[str] = None,
        role: Optional[str] = None,
        name: Optional[str] = None,
        ref: Optional[str] = None,
        tab: Optional[str] = None,
        auto_bypass: Optional[bool] = None,
        wait_after: Optional[int] = None,
        fast: Optional[bool] = None,
        stealth: Optional[bool] = None,
    ) -> bool:
        self.ensure_chrome()
        with self.session_lock("browser-relay:click", timeout=30.0):
            target_info = self._pick_target(tab)
            tid = target_info["id"]
            use_stealth = self._should_use_stealth(str(target_info.get("url") or ""), fast=fast, stealth=stealth)
            eff_bypass = use_stealth if auto_bypass is None else bool(auto_bypass)
            eff_wait = (1000 if use_stealth else 50) if wait_after is None else int(wait_after)
            with self.connect_target(tid, timeout=20.0) as session:
                if eff_bypass:
                    self.check_and_bypass_captcha(session)
                payload = self._apply_ref_to_payload(
                    tid,
                    {
                        "op": "click",
                        "selector": selector,
                        "text": text or name,
                        "label": label,
                        "placeholder": placeholder,
                    },
                    ref,
                )
                res = self._js_dom_action(session, payload, tab_id=tid)
                if not res.get("ok"):
                    raise RuntimeError(res.get("error", "點擊失敗"))
                if eff_wait > 0:
                    time.sleep(eff_wait / 1000.0)
                if eff_bypass:
                    self.check_and_bypass_captcha(session)
            try:
                self.capture_jpeg_thumbnail(tab=tid, sync_history_images=True)
            except Exception:
                pass
            return True

    def type_text(
        self,
        text_to_type: str,
        selector: Optional[str] = None,
        label: Optional[str] = None,
        placeholder: Optional[str] = None,
        ref: Optional[str] = None,
        tab: Optional[str] = None,
        clear: bool = True,
        press_enter: bool = False,
        wait_after: Optional[int] = None,
        fast: Optional[bool] = None,
        stealth: Optional[bool] = None,
    ) -> bool:
        self.ensure_chrome()
        with self.session_lock("browser-relay:type", timeout=30.0):
            target_info = self._pick_target(tab)
            tid = target_info["id"]
            use_stealth = self._should_use_stealth(str(target_info.get("url") or ""), fast=fast, stealth=stealth)
            eff_wait = (500 if use_stealth else 0) if wait_after is None else int(wait_after)
            with self.connect_target(tid, timeout=20.0) as session:
                payload = self._apply_ref_to_payload(
                    tid,
                    {
                        "op": "fill" if clear else "type",
                        "value": text_to_type,
                        "clear": clear,
                        "selector": selector,
                        "label": label,
                        "placeholder": placeholder,
                    },
                    ref,
                )
                res = self._js_dom_action(session, payload)
                if not res.get("ok"):
                    raise RuntimeError(res.get("error", "填寫失敗"))
                if press_enter:
                    session.press_key("Enter")
                if eff_wait > 0:
                    time.sleep(eff_wait / 1000.0)
            try:
                self.capture_jpeg_thumbnail(tab=tid, sync_history_images=True)
            except Exception:
                pass
            return True

    def select_option(
        self,
        value: str,
        selector: Optional[str] = None,
        label: Optional[str] = None,
        ref: Optional[str] = None,
        tab: Optional[str] = None,
        wait_after: Optional[int] = None,
        fast: Optional[bool] = None,
        stealth: Optional[bool] = None,
    ) -> bool:
        self.ensure_chrome()
        with self.session_lock("browser-relay:select", timeout=30.0):
            target_info = self._pick_target(tab)
            tid = target_info["id"]
            use_stealth = self._should_use_stealth(str(target_info.get("url") or ""), fast=fast, stealth=stealth)
            eff_wait = (500 if use_stealth else 0) if wait_after is None else int(wait_after)
            with self.connect_target(tid, timeout=20.0) as session:
                payload = self._apply_ref_to_payload(
                    tid,
                    {
                        "op": "select",
                        "value": value,
                        "selector": selector,
                        "label": label,
                    },
                    ref,
                )
                res = self._js_dom_action(session, payload, tab_id=tid)
                if not res.get("ok"):
                    raise RuntimeError(res.get("error", "選取失敗"))
                if eff_wait > 0:
                    time.sleep(eff_wait / 1000.0)
            try:
                self.capture_jpeg_thumbnail(tab=tid, sync_history_images=True)
            except Exception:
                pass
            return True

    def batch_run(
        self,
        steps: List[Dict[str, Any]],
        tab: Optional[str] = None,
        stop_on_error: bool = True,
        fast: Optional[bool] = None,
        stealth: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """連鎖動作批次執行管線 (純原生 CDP 實作，預設極速無冗餘等待)"""
        self.ensure_chrome()
        with self.session_lock("browser-relay:batch", timeout=45.0):
            target_info = self._pick_target(tab)
            tid = target_info["id"]
            use_stealth = self._should_use_stealth(str(target_info.get("url") or ""), fast=fast, stealth=stealth)
            default_step_wait = 500 if use_stealth else 0
            default_click_wait = 1000 if use_stealth else 0
            with self.connect_target(tid, timeout=30.0) as session:
                executed_logs = []
                start_all = time.perf_counter()

                for idx, step in enumerate(steps, 1):
                    self.wait_if_taken_over(poll_interval=0.5, max_wait=300.0)
                    action = step.get("action", "").lower()
                    step_start = time.perf_counter()
                    log_entry = {"step": idx, "action": action, "params": step, "ok": False}

                    try:
                        if action == "goto":
                            session.navigate(step.get("url", ""), wait_sec=step.get("wait_after", 1500 if use_stealth else 400) / 1000.0)
                            if use_stealth:
                                self.check_and_bypass_captcha(session)

                        elif action == "click":
                            payload = self._apply_ref_to_payload(
                                tid,
                                {
                                    "op": "click",
                                    "selector": step.get("selector"),
                                    "text": step.get("text") or step.get("name"),
                                    "label": step.get("label"),
                                    "placeholder": step.get("placeholder"),
                                },
                                step.get("ref"),
                            )
                            res = self._js_dom_action(session, payload, tab_id=tid, task_goal=str(step.get("goal") or ""))
                            if not res.get("ok"):
                                raise RuntimeError(res.get("error", "點擊失敗"))
                            w_ms = step.get("wait_after", default_click_wait)
                            if w_ms > 0:
                                time.sleep(w_ms / 1000.0)
                            if use_stealth:
                                self.check_and_bypass_captcha(session)

                        elif action in ("type", "fill"):
                            val = str(step.get("value", step.get("text", "")))
                            payload = self._apply_ref_to_payload(
                                tid,
                                {
                                    "op": "fill",
                                    "value": val,
                                    "clear": step.get("clear", True),
                                    "selector": step.get("selector"),
                                    "label": step.get("label"),
                                    "placeholder": step.get("placeholder"),
                                },
                                step.get("ref"),
                            )
                            res = self._js_dom_action(session, payload)
                            if not res.get("ok"):
                                raise RuntimeError(res.get("error", "填寫失敗"))
                            if step.get("press_enter", False):
                                session.press_key("Enter")
                            w_ms = step.get("wait_after", default_step_wait)
                            if w_ms > 0:
                                time.sleep(w_ms / 1000.0)

                        elif action == "select":
                            payload = self._apply_ref_to_payload(
                                tid,
                                {
                                    "op": "select",
                                    "value": str(step.get("value", "")),
                                    "selector": step.get("selector"),
                                    "label": step.get("label"),
                                },
                                step.get("ref"),
                            )
                            res = self._js_dom_action(session, payload, tab_id=tid, task_goal=str(step.get("goal") or ""))
                            if not res.get("ok"):
                                raise RuntimeError(res.get("error", "選取失敗"))
                            w_ms = step.get("wait_after", default_step_wait)
                            if w_ms > 0:
                                time.sleep(w_ms / 1000.0)

                        elif action == "press":
                            session.press_key(step.get("key", "Enter"))
                            w_ms = step.get("wait_after", default_step_wait)
                            if w_ms > 0:
                                time.sleep(w_ms / 1000.0)

                        elif action == "wait":
                            ms = int(step.get("ms", step.get("time", 1000)))
                            time.sleep(ms / 1000.0)

                        elif action == "bypass":
                            self.check_and_bypass_captcha(session)

                        elif action == "eval":
                            code = step.get("code", step.get("expression", ""))
                            log_entry["eval_result"] = session.evaluate(code)

                        elif action == "screenshot":
                            out_path = step.get("output", "batch_screenshot.png")
                            self.screenshot(out_path, tab=tid)
                            log_entry["screenshot"] = out_path

                        else:
                            raise ValueError(f"未知的動作類型: {action}")

                        log_entry["ok"] = True
                        log_entry["elapsed_ms"] = round((time.perf_counter() - step_start) * 1000, 1)
                        executed_logs.append(log_entry)

                    except TakeoverRequiredError as te:
                        log_entry["ok"] = False
                        log_entry["error"] = str(te)
                        log_entry["takeover_required"] = True
                        log_entry["elapsed_ms"] = round((time.perf_counter() - step_start) * 1000, 1)
                        executed_logs.append(log_entry)
                        return {
                            "ok": False,
                            "takeover_required": True,
                            "takeover": te.takeover_state,
                            "overlay": te.overlay_info,
                            "failed_step": idx,
                            "error": str(te),
                            "total_elapsed_s": round(time.perf_counter() - start_all, 2),
                            "current_url": session.get_url(),
                            "current_title": session.get_title(),
                            "tab_id": tid,
                            "port": self.port,
                            "session_id": f"{self.port}:{tid}",
                            "logs": executed_logs,
                        }
                    except Exception as e:
                        log_entry["ok"] = False
                        log_entry["error"] = str(e)
                        log_entry["elapsed_ms"] = round((time.perf_counter() - step_start) * 1000, 1)
                        executed_logs.append(log_entry)
                        if stop_on_error:
                            return {
                                "ok": False,
                                "failed_step": idx,
                                "error": str(e),
                                "total_elapsed_s": round(time.perf_counter() - start_all, 2),
                                "current_url": session.get_url(),
                                "current_title": session.get_title(),
                                "logs": executed_logs,
                            }

                thumb_info: Dict[str, Any] = {}
                try:
                    thumb_info = self.capture_jpeg_thumbnail(tab=tid, sync_history_images=True)
                except Exception:
                    thumb_info = {}
                return {
                    "ok": True,
                    "total_steps": len(steps),
                    "total_elapsed_s": round(time.perf_counter() - start_all, 2),
                    "current_url": session.get_url(),
                    "current_title": session.get_title(),
                    "tab_id": tid,
                    "port": self.port,
                    "session_id": f"{self.port}:{tid}",
                    "thumbnail_path": thumb_info.get("thumbnail_path"),
                    "thumbnail_url": f"/api/browser/thumbnails/{thumb_info['thumbnail_name']}" if thumb_info.get("thumbnail_name") else None,
                    "history_image_url": thumb_info.get("image_url"),
                    "logs": executed_logs,
                }
    def eval_js(self, expression: str, tab: Optional[str] = None) -> Any:
        """在頁面執行 JavaScript 並回傳結果"""
        self.ensure_chrome()
        tid = self._pick_target(tab)["id"]
        with self.connect_target(tid, timeout=20.0) as session:
            return session.evaluate(expression)

    def screenshot(self, output_path: str = "screenshot.png", tab: Optional[str] = None) -> str:
        """透過原生 CDP Page.captureScreenshot 截取分頁畫面"""
        self.ensure_chrome()
        out_p = Path(output_path).resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        tid = self._pick_target(tab)["id"]
        with self.connect_target(tid, timeout=20.0) as session:
            res = session.send("Page.captureScreenshot", {"format": "png"}, timeout=15.0)
            b64_data = res.get("data", "")
            out_p.write_bytes(base64.b64decode(b64_data))
            return str(out_p)

    def close_tab(self, tab: Optional[str] = None) -> bool:
        """關閉指定分頁"""
        if not self.is_running():
            return False
        target = self._pick_target(tab)
        return self.close_target(target.get("id", ""))

    def quit_browser(self) -> bool:
        """關閉該 Port 對應的 Chrome 瀏覽器進程"""
        if not self.is_running():
            return True

        if sys.platform == "win32":
            try:
                cmd = f"netstat -ano | findstr :{self.port}"
                out = subprocess.check_output(cmd, shell=True, text=True)
                pids = set()
                for line in out.splitlines():
                    parts = line.strip().split()
                    if len(parts) >= 5 and "LISTENING" in parts:
                        pid = parts[-1]
                        if pid.isdigit() and int(pid) > 0:
                            pids.add(int(pid))
                for pid in pids:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, check=False)
                time.sleep(0.5)
                return not self.is_running()
            except Exception:
                return False

        try:
            out = subprocess.check_output(["lsof", "-ti", f"TCP:{self.port}"], text=True).strip()
            pids = [int(p) for p in out.splitlines() if p.isdigit()]
            for pid in pids:
                try:
                    os.kill(pid, 15)
                except Exception:
                    pass
            time.sleep(0.5)
            return not self.is_running()
        except Exception:
            return False


def main():
    parser = argparse.ArgumentParser(description="Antigravity 專屬真實 Chrome 原生 CDP 自動化客戶端")
    parser.add_argument("--patrol", action="store_true", help="切換至背景自動巡檢專用 Chrome 實例 (port 9227)")
    parser.add_argument("--port", type=int, default=None, help="指定 CDP Port")
    parser.add_argument("--fast", action="store_true", help="強制啟用極速模式（跳過冗餘延遲與防盾檢測）")
    parser.add_argument("--stealth", action="store_true", help="強制啟用擬真防盾模式（保留等待與防盾檢測）")
    subparsers = parser.add_subparsers(dest="command")

    subparsers.add_parser("status", help="檢查 Chrome CDP 運行狀態與連線")
    subparsers.add_parser("tabs", help="列出所有可控分頁")

    p_open = subparsers.add_parser("open", help="開啟新分頁")
    p_open.add_argument("url", help="目標網址")
    p_open.add_argument("--no-bypass", action="store_true", help="停用自動防爬盾自愈")
    p_open.add_argument("--foreground", action="store_true", help="前景開啟並激活視窗")

    p_read = subparsers.add_parser("read", help="讀取頁面結構與乾淨文字")
    p_read.add_argument("url", nargs="?", default=None, help="目標網址（可選）")
    p_read.add_argument("--tab", "-t", default=None, help="目標分頁索引、ID 或關鍵字")
    p_read.add_argument("--selector", "-s", default=None, help="限定選取的 CSS Selector")

    p_inspect = subparsers.add_parser("inspect", help="提取可互動元素快照")
    p_inspect.add_argument("--tab", "-t", default=None, help="目標分頁索引、ID 或關鍵字")
    p_inspect.add_argument("--json", action="store_true", help="以完整 JSON 格式輸出")

    p_click = subparsers.add_parser("click", help="點擊 DOM 元素")
    p_click.add_argument("selector", nargs="?", default=None, help="CSS 或語意 Selector")
    p_click.add_argument("--ref", default=None, help="inspect 產出的元素短編號（如 e1）")
    p_click.add_argument("--text", help="以可視文字模糊匹配點擊")
    p_click.add_argument("--label", help="以表單 label 文字定位")
    p_click.add_argument("--placeholder", help="以 placeholder 定位")
    p_click.add_argument("--role", help="以 ARIA role 定位")
    p_click.add_argument("--name", help="搭配 role 的可視名稱")
    p_click.add_argument("--tab", "-t", default=None, help="目標分頁索引或關鍵字")
    p_click.add_argument("--wait", type=int, default=None, help="點擊後等候毫秒數（極速模式預設 50ms）")
    p_click.add_argument("--fast", action="store_true", help="強制極速模式")
    p_click.add_argument("--stealth", action="store_true", help="強制擬真防盾模式")

    p_type = subparsers.add_parser("type", help="在輸入框填入文字")
    p_type.add_argument("text", help="欲輸入的文字")
    p_type.add_argument("--ref", default=None, help="inspect 產出的元素短編號（如 e2）")
    p_type.add_argument("--selector", "-s", default=None, help="CSS Selector")
    p_type.add_argument("--label", help="以表單 label 定位輸入框")
    p_type.add_argument("--placeholder", help="以 placeholder 定位輸入框")
    p_type.add_argument("--no-clear", action="store_true", help="不預先清空現有文字")
    p_type.add_argument("--enter", action="store_true", help="輸入完成後按下 Enter 鍵")
    p_type.add_argument("--tab", "-t", default=None, help="目標分頁索引或關鍵字")
    p_type.add_argument("--fast", action="store_true", help="強制極速模式")
    p_type.add_argument("--stealth", action="store_true", help="強制擬真防盾模式")

    p_select = subparsers.add_parser("select", help="在下拉選單選取值")
    p_select.add_argument("value", help="選取的 option value 或可視文字")
    p_select.add_argument("--ref", default=None, help="inspect 產出的元素短編號（如 e3）")
    p_select.add_argument("--selector", "-s", default=None, help="CSS Selector")
    p_select.add_argument("--label", help="以表單 label 定位下拉選單")
    p_select.add_argument("--tab", "-t", default=None, help="目標分頁索引或關鍵字")
    p_select.add_argument("--fast", action="store_true", help="強制極速模式")
    p_select.add_argument("--stealth", action="store_true", help="強制擬真防盾模式")

    p_batch = subparsers.add_parser("batch", help="連鎖動作批次執行管線")
    p_batch.add_argument("pipeline", nargs="?", default=None, help="JSON 格式的動作陣列字串")
    p_batch.add_argument("--file", "-f", default=None, help="包含 JSON 動作陣列的檔案路徑")
    p_batch.add_argument("--tab", "-t", default=None, help="目標分頁索引或關鍵字")
    p_batch.add_argument("--fast", action="store_true", help="強制極速模式")
    p_batch.add_argument("--stealth", action="store_true", help="強制擬真防盾模式")

    p_bypass = subparsers.add_parser("bypass", help="手動觸發防爬蟲驗證盾解鎖")
    p_bypass.add_argument("--tab", "-t", default=None, help="目標分頁索引或關鍵字")

    p_eval = subparsers.add_parser("eval", help="在分頁中執行 JavaScript")
    p_eval.add_argument("expression", help="JavaScript 表達式")
    p_eval.add_argument("--tab", "-t", default=None, help="目標分頁索引或關鍵字")

    p_ss = subparsers.add_parser("screenshot", help="截取分頁畫面")
    p_ss.add_argument("output", nargs="?", default="screenshot.png", help="輸出圖檔路徑")
    p_ss.add_argument("--tab", "-t", default=None, help="目標分頁索引或關鍵字")

    p_close = subparsers.add_parser("close", help="關閉指定分頁")
    p_close.add_argument("tab", nargs="?", default=None, help="目標分頁索引或關鍵字")

    p_gc = subparsers.add_parser("gc", help="回收多餘空白頁與閒置殭屍分頁")
    p_gc.add_argument("--max-tabs", type=int, default=8, help="最大保留分頁數 (預設 8)")

    p_focus = subparsers.add_parser("focus", help="將指定分頁帶到前景（便於手動登入或驗證）")
    p_focus.add_argument("--tab", default=None, help="分頁編號、ID 或關鍵字")

    subparsers.add_parser("quit", help="關閉對應 Chrome 瀏覽器進程")

    subparsers.add_parser("sessions", help="盤點雙實例 (9223/9227) 的有效 http(s) 瀏覽器 Session")

    p_takeover = subparsers.add_parser("takeover", help="進入人工接手模式並暫停背景自動化")
    p_takeover.add_argument("--tab", "-t", default=None, help="目標分頁編號、ID 或關鍵字")
    p_takeover.add_argument("--reason", default="人工接手操作", help="接手原因說明")

    subparsers.add_parser("resume", help="結束人工接手並交還控制權給助理")

    args = parser.parse_args()
    if args.patrol:
        client = ChromeAssistantClient.for_patrol()
    elif args.port:
        client = ChromeAssistantClient(port=args.port)
    else:
        client = ChromeAssistantClient()

    if args.command == "status" or not args.command:
        st = client.get_status()
        print("🌐 【Chrome-Assistant 原生 CDP 引擎狀態】")
        print(f"• 核心狀態: {'🟢 運行中 (Ready)' if st['running'] else '⚪ 待命 (呼叫時自動啟動)'}")
        print(f"• CDP 連線端點: {st['cdp_url']}")
        print(f"• 專屬 Profile 目錄: {st['profile_dir']}")
        print(f"• 金鑰隔離模式: 🟢 --use-mock-keychain (免受系統 Keychain 干擾)")
        print(f"• 依賴外掛: 🟢 零依賴 (純原生 WebSocket CDP)")
        print(json.dumps(st, ensure_ascii=False))

    elif args.command == "tabs":
        tabs = client.get_tabs()
        print(f"📑 當前共偵測到 {len(tabs)} 個可控分頁：\n")
        for i, t in enumerate(tabs, 1):
            print(f"{i}. [{t['title'][:40]}]")
            print(f"   網址: {t['url']}")
            print(f"   ID: {t['target_id']}\n")
        print(json.dumps(tabs, ensure_ascii=False))

    elif args.command == "open":
        res = client.open_tab(args.url, auto_bypass=(not args.no_bypass), background=(not args.foreground))
        if args.foreground:
            client.activate_target(res["tab_id"])
        print(f"🚀 已開啟分頁：{args.url}")
        print(f"📄 標題：{res.get('title')}")
        print(json.dumps(res, ensure_ascii=False))

    elif args.command == "read":
        res = client.read_page(url=args.url, tab=args.tab, selector=args.selector)
        print(f"📖 標題：{res.get('title')}")
        print(f"🔗 網址：{res.get('url')}")
        print(f"📄 內文長度：{res.get('length')} 字元\n")
        print("── 內文摘錄 ──")
        print(res.get("text", "")[:1000] + ("..." if len(res.get("text", "")) > 1000 else ""))

    elif args.command == "inspect":
        res = client.inspect_page(tab=args.tab)
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(f"🔍 【頁面可互動元素快照】(共 {res['count']} 個元素)")
            print(f"📄 標題：{res['title']}")
            print(f"🔗 網址：{res['url']}\n")
            for el in res["elements"]:
                dis = " (🚫 停用/額滿)" if el["disabled"] else ""
                ref_badge = f"[{el['ref']}] " if el.get("ref") else ""
                tag_badge = f"[{el['tag'].upper()}]"
                sugg = f" ➔ {el['suggested']}" if el["suggested"] else ""
                print(f"• {ref_badge}{tag_badge:<9} \"{el['text']}\"{dis}{sugg}")

    elif args.command == "click":
        ok = client.click_element(
            selector=args.selector,
            text=args.text,
            label=args.label,
            placeholder=args.placeholder,
            role=args.role,
            name=args.name,
            ref=args.ref,
            tab=args.tab,
            wait_after=args.wait,
            fast=getattr(args, "fast", False),
            stealth=getattr(args, "stealth", False),
        )
        if ok:
            target_desc = args.ref or args.text or args.label or args.selector or "元素"
            print(f"✅ 成功點擊：{target_desc}")
        else:
            print("❌ 點擊失敗")
            sys.exit(1)

    elif args.command == "type":
        ok = client.type_text(
            text_to_type=args.text,
            selector=args.selector,
            label=args.label,
            placeholder=args.placeholder,
            ref=args.ref,
            tab=args.tab,
            clear=(not args.no_clear),
            press_enter=args.enter,
            fast=getattr(args, "fast", False),
            stealth=getattr(args, "stealth", False),
        )
        if ok:
            target_desc = args.ref or args.label or args.placeholder or args.selector or "輸入框"
            print(f"✅ 成功填入「{target_desc}」➔ \"{args.text}\"")
        else:
            print("❌ 填寫失敗")
            sys.exit(1)

    elif args.command == "select":
        ok = client.select_option(
            value=args.value,
            selector=args.selector,
            label=args.label,
            ref=args.ref,
            tab=args.tab,
            fast=getattr(args, "fast", False),
            stealth=getattr(args, "stealth", False),
        )
        if ok:
            target_desc = args.ref or args.label or args.selector or "下拉選單"
            print(f"✅ 成功在「{target_desc}」選取 ➔ \"{args.value}\"")
        else:
            print("❌ 選取失敗")
            sys.exit(1)

    elif args.command == "batch":
        pipeline_json = args.pipeline
        if args.file:
            with open(args.file, "r", encoding="utf-8") as f:
                pipeline_json = f.read()

        if not pipeline_json:
            print("❌ 必須提供 pipeline JSON 字串或 --file 檔案路徑", file=sys.stderr)
            sys.exit(1)

        try:
            steps = json.loads(pipeline_json)
            if not isinstance(steps, list):
                raise ValueError("Pipeline 必須為動作物件陣列 (list of dict)")
        except Exception as e:
            print(f"❌ JSON 解析失敗: {e}", file=sys.stderr)
            sys.exit(1)

        res = client.batch_run(
            steps,
            tab=args.tab,
            fast=getattr(args, "fast", False),
            stealth=getattr(args, "stealth", False),
        )
        print("⚡ 【批次管線執行結果】")
        print(f"• 狀態: {'🟢 成功完成' if res['ok'] else '❌ 執行失敗'}")
        print(f"• 總耗時: {res['total_elapsed_s']} 秒")
        print(f"• 當前網址: {res['current_url']}")
        print(json.dumps(res, ensure_ascii=False, indent=2))
        if not res["ok"]:
            sys.exit(1)

    elif args.command == "bypass":
        client.ensure_chrome()
        tid = client._pick_target(args.tab)["id"]
        with client.connect_target(tid, timeout=20.0) as session:
            bypassed = client.check_and_bypass_captcha(session)
            if bypassed:
                print("✅ 成功觸發並完成驗證盾長按解鎖！")
            else:
                print("ℹ️ 當前頁面未偵測到已知驗證盾或已通過。")

    elif args.command == "eval":
        res = client.eval_js(args.expression, tab=args.tab)
        print("💻 執行結果：")
        print(json.dumps(res, ensure_ascii=False, indent=2))

    elif args.command == "screenshot":
        path = client.screenshot(args.output, tab=args.tab)
        print(f"📸 截圖已儲存至：{path}")

    elif args.command == "close":
        ok = client.close_tab(args.tab)
        if ok:
            print("🗑️ 已關閉分頁")
        else:
            print("❌ 關閉分頁失敗")
            sys.exit(1)

    elif args.command == "gc":
        res = client.gc_tabs(max_tabs=args.max_tabs)
        print(f"🧹 【分頁回收完成】已關閉 {res.get('closed', 0)} 個多餘/殭屍分頁，目前剩餘 {res.get('remaining', 0)} 個分頁。")
        print(json.dumps(res, ensure_ascii=False))

    elif args.command == "focus":
        client.ensure_chrome(foreground=True)
        target = client._pick_target(args.tab)
        client.activate_target(target["id"])
        print(f"🪟 已將 Chrome 帶到前景：{target.get('title')} ({target.get('url')})")

    elif args.command == "quit":
        ok = client.quit_browser()
        print(f"🛑 Chrome 已關閉：{ok}")

    elif args.command == "sessions":
        sessions = ChromeAssistantClient.discover_active_sessions(include_thumbnails=False)
        print(json.dumps(sessions, ensure_ascii=False, indent=2))

    elif args.command == "takeover":
        st = client.pause_for_takeover(tab=args.tab, reason=args.reason)
        print(json.dumps(st, ensure_ascii=False, indent=2))

    elif args.command == "resume":
        st = client.resume_from_takeover()
        print(json.dumps(st, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
