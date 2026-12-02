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
import json
import time
import shutil
import base64
import tempfile
import argparse
import subprocess
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path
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
    print("請使用虛擬環境中的 Python 執行並確認已安裝 websocket-client：.venv/bin/python", file=sys.stderr)
    sys.exit(1)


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

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:
            pass

    def __enter__(self) -> "CDPSession":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()


class ChromeAssistantClient:
    def __init__(self, port: int = CDP_PORT, profile_dir: str = PROFILE_DIR):
        self.port = port
        self.cdp_url = f"http://127.0.0.1:{port}"
        self.profile_dir = profile_dir
        self.lock_file = TEMP_DIR / f"chrome_assistant_cdp_{port}.lock"
        self.lock_meta_file = TEMP_DIR / f"chrome_assistant_cdp_{port}.lock.json"
        Path(self.profile_dir).mkdir(parents=True, exist_ok=True)

    @classmethod
    def for_patrol(cls) -> "ChromeAssistantClient":
        """建立背景自動巡檢專用的獨立 Chrome 實例（獨立 Port 9227 + 獨立 Profile + --use-mock-keychain）"""
        return cls(port=PATROL_CDP_PORT, profile_dir=PATROL_PROFILE_DIR)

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

    def _js_dom_action(self, session: CDPSession, action_payload: Dict[str, Any]) -> Dict[str, Any]:
        """在頁面內執行語意元素定位與操作 (click / fill / type / select)"""
        return session.call_function(
            """(cfg) => {
                const isVisible = (el) => {
                    if (!el) return false;
                    const st = window.getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                };

                const findEl = () => {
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
                                const nested = l.querySelector('input, select, textarea');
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

                        if (!/[#.\\[\\]>:\\/@]/.test(sel)) {
                            const cands = Array.from(document.querySelectorAll('button, a, [role="button"], span, div'));
                            const fuzzy = cands.find(el => isVisible(el) && (el.innerText || '').includes(sel));
                            if (fuzzy) return fuzzy;
                        }
                    }
                    return null;
                };

                const el = findEl();
                if (!el) return { ok: false, error: '找不到符合條件的可見元素' };

                el.scrollIntoView({ block: 'center', inline: 'center' });
                const rect = el.getBoundingClientRect();
                const cx = rect.left + rect.width / 2;
                const cy = rect.top + rect.height / 2;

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
                    const opts = Array.from(el.options || []);
                    const matched = opts.find(o => o.value === cfg.value || (o.text || '').trim().includes(cfg.value));
                    if (!matched) return { ok: false, error: '找不到下拉選項: ' + cfg.value };
                    el.value = matched.value;
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                    return { ok: true, x: cx, y: cy };
                }

                return { ok: false, error: '不支援的操作: ' + cfg.op };
            }""",
            action_payload,
            await_promise=False,
            timeout=8.0,
        ) or {"ok": False, "error": "無回傳"}

    def open_tab(self, url: str, auto_bypass: bool = True, background: bool = True) -> Dict[str, Any]:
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
                return {
                    "ok": True,
                    "title": session.get_title(),
                    "url": session.get_url(),
                    "tab_id": tid,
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

    def inspect_page(
        self,
        tab: Optional[str] = None,
        interactive_only: bool = True,
        auto_bypass: bool = True,
    ) -> Dict[str, Any]:
        """可互動元素語意快照 (Semantic DOM Snapshot)"""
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

                for (const el of all) {
                    if (!isVisible(el)) continue;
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
                        tag, type, role, text: rawText, id, name,
                        placeholder, label: labelText, disabled, suggested
                    });
                }
                return elements;
            }"""

            items = session.evaluate(js_code, await_promise=False, timeout=10.0) or []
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
        tab: Optional[str] = None,
        auto_bypass: bool = True,
        wait_after: int = 1000,
    ) -> bool:
        self.ensure_chrome()
        with self.session_lock("browser-relay:click", timeout=30.0):
            tid = self._pick_target(tab)["id"]
            with self.connect_target(tid, timeout=20.0) as session:
                if auto_bypass:
                    self.check_and_bypass_captcha(session)
                res = self._js_dom_action(
                    session,
                    {
                        "op": "click",
                        "selector": selector,
                        "text": text or name,
                        "label": label,
                        "placeholder": placeholder,
                    },
                )
                if not res.get("ok"):
                    raise RuntimeError(res.get("error", "點擊失敗"))
                if wait_after > 0:
                    time.sleep(wait_after / 1000.0)
                if auto_bypass:
                    self.check_and_bypass_captcha(session)
                return True

    def type_text(
        self,
        text_to_type: str,
        selector: Optional[str] = None,
        label: Optional[str] = None,
        placeholder: Optional[str] = None,
        tab: Optional[str] = None,
        clear: bool = True,
        press_enter: bool = False,
        wait_after: int = 500,
    ) -> bool:
        self.ensure_chrome()
        with self.session_lock("browser-relay:type", timeout=30.0):
            tid = self._pick_target(tab)["id"]
            with self.connect_target(tid, timeout=20.0) as session:
                res = self._js_dom_action(
                    session,
                    {
                        "op": "fill" if clear else "type",
                        "value": text_to_type,
                        "clear": clear,
                        "selector": selector,
                        "label": label,
                        "placeholder": placeholder,
                    },
                )
                if not res.get("ok"):
                    raise RuntimeError(res.get("error", "填寫失敗"))
                if press_enter:
                    session.press_key("Enter")
                if wait_after > 0:
                    time.sleep(wait_after / 1000.0)
                return True

    def select_option(
        self,
        value: str,
        selector: Optional[str] = None,
        label: Optional[str] = None,
        tab: Optional[str] = None,
        wait_after: int = 500,
    ) -> bool:
        self.ensure_chrome()
        with self.session_lock("browser-relay:select", timeout=30.0):
            tid = self._pick_target(tab)["id"]
            with self.connect_target(tid, timeout=20.0) as session:
                res = self._js_dom_action(
                    session,
                    {
                        "op": "select",
                        "value": value,
                        "selector": selector,
                        "label": label,
                    },
                )
                if not res.get("ok"):
                    raise RuntimeError(res.get("error", "選取失敗"))
                if wait_after > 0:
                    time.sleep(wait_after / 1000.0)
                return True

    def batch_run(
        self,
        steps: List[Dict[str, Any]],
        tab: Optional[str] = None,
        stop_on_error: bool = True,
    ) -> Dict[str, Any]:
        """連鎖動作批次執行管線 (純原生 CDP 實作)"""
        self.ensure_chrome()
        with self.session_lock("browser-relay:batch", timeout=45.0):
            tid = self._pick_target(tab)["id"]
            with self.connect_target(tid, timeout=30.0) as session:
                executed_logs = []
                start_all = time.perf_counter()

                for idx, step in enumerate(steps, 1):
                    action = step.get("action", "").lower()
                    step_start = time.perf_counter()
                    log_entry = {"step": idx, "action": action, "params": step, "ok": False}

                    try:
                        if action == "goto":
                            session.navigate(step.get("url", ""), wait_sec=step.get("wait_after", 1500) / 1000.0)
                            self.check_and_bypass_captcha(session)

                        elif action == "click":
                            res = self._js_dom_action(
                                session,
                                {
                                    "op": "click",
                                    "selector": step.get("selector"),
                                    "text": step.get("text") or step.get("name"),
                                    "label": step.get("label"),
                                    "placeholder": step.get("placeholder"),
                                },
                            )
                            if not res.get("ok"):
                                raise RuntimeError(res.get("error", "點擊失敗"))
                            time.sleep(step.get("wait_after", 1000) / 1000.0)
                            self.check_and_bypass_captcha(session)

                        elif action in ("type", "fill"):
                            val = str(step.get("value", step.get("text", "")))
                            res = self._js_dom_action(
                                session,
                                {
                                    "op": "fill",
                                    "value": val,
                                    "clear": step.get("clear", True),
                                    "selector": step.get("selector"),
                                    "label": step.get("label"),
                                    "placeholder": step.get("placeholder"),
                                },
                            )
                            if not res.get("ok"):
                                raise RuntimeError(res.get("error", "填寫失敗"))
                            if step.get("press_enter", False):
                                session.press_key("Enter")
                            time.sleep(step.get("wait_after", 500) / 1000.0)

                        elif action == "select":
                            res = self._js_dom_action(
                                session,
                                {
                                    "op": "select",
                                    "value": str(step.get("value", "")),
                                    "selector": step.get("selector"),
                                    "label": step.get("label"),
                                },
                            )
                            if not res.get("ok"):
                                raise RuntimeError(res.get("error", "選取失敗"))
                            time.sleep(step.get("wait_after", 500) / 1000.0)

                        elif action == "press":
                            session.press_key(step.get("key", "Enter"))
                            time.sleep(step.get("wait_after", 500) / 1000.0)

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

                return {
                    "ok": True,
                    "total_steps": len(steps),
                    "total_elapsed_s": round(time.perf_counter() - start_all, 2),
                    "current_url": session.get_url(),
                    "current_title": session.get_title(),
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
    p_click.add_argument("--text", help="以可視文字模糊匹配點擊")
    p_click.add_argument("--label", help="以表單 label 文字定位")
    p_click.add_argument("--placeholder", help="以 placeholder 定位")
    p_click.add_argument("--role", help="以 ARIA role 定位")
    p_click.add_argument("--name", help="搭配 role 的可視名稱")
    p_click.add_argument("--tab", "-t", default=None, help="目標分頁索引或關鍵字")
    p_click.add_argument("--wait", type=int, default=1000, help="點擊後等候毫秒數")

    p_type = subparsers.add_parser("type", help="在輸入框填入文字")
    p_type.add_argument("text", help="欲輸入的文字")
    p_type.add_argument("--selector", "-s", default=None, help="CSS Selector")
    p_type.add_argument("--label", help="以表單 label 定位輸入框")
    p_type.add_argument("--placeholder", help="以 placeholder 定位輸入框")
    p_type.add_argument("--no-clear", action="store_true", help="不預先清空現有文字")
    p_type.add_argument("--enter", action="store_true", help="輸入完成後按下 Enter 鍵")
    p_type.add_argument("--tab", "-t", default=None, help="目標分頁索引或關鍵字")

    p_select = subparsers.add_parser("select", help="在下拉選單選取值")
    p_select.add_argument("value", help="選取的 option value 或可視文字")
    p_select.add_argument("--selector", "-s", default=None, help="CSS Selector")
    p_select.add_argument("--label", help="以表單 label 定位下拉選單")
    p_select.add_argument("--tab", "-t", default=None, help="目標分頁索引或關鍵字")

    p_batch = subparsers.add_parser("batch", help="連鎖動作批次執行管線")
    p_batch.add_argument("pipeline", nargs="?", default=None, help="JSON 格式的動作陣列字串")
    p_batch.add_argument("--file", "-f", default=None, help="包含 JSON 動作陣列的檔案路徑")
    p_batch.add_argument("--tab", "-t", default=None, help="目標分頁索引或關鍵字")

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
                tag_badge = f"[{el['tag'].upper()}]"
                sugg = f" ➔ 操作建議: {el['suggested']}" if el["suggested"] else ""
                print(f"• {tag_badge:<9} \"{el['text']}\"{dis}{sugg}")

    elif args.command == "click":
        ok = client.click_element(
            selector=args.selector,
            text=args.text,
            label=args.label,
            placeholder=args.placeholder,
            role=args.role,
            name=args.name,
            tab=args.tab,
            wait_after=args.wait,
        )
        if ok:
            target_desc = args.text or args.label or args.selector or "元素"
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
            tab=args.tab,
            clear=(not args.no_clear),
            press_enter=args.enter,
        )
        if ok:
            target_desc = args.label or args.placeholder or args.selector or "輸入框"
            print(f"✅ 成功填入「{target_desc}」➔ \"{args.text}\"")
        else:
            print("❌ 填寫失敗")
            sys.exit(1)

    elif args.command == "select":
        ok = client.select_option(
            value=args.value,
            selector=args.selector,
            label=args.label,
            tab=args.tab,
        )
        if ok:
            target_desc = args.label or args.selector or "下拉選單"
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

        res = client.batch_run(steps, tab=args.tab)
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


if __name__ == "__main__":
    main()
