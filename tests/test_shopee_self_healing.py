"""Tests for Shopee seller pure native CDP refactor, login/OTP gate, self-healing & live matching."""

import ast
import os
import re
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SHOPEE_TOOL_PATH = REPO_ROOT / "skills" / "shopee-seller" / "scripts" / "shopee_tool.py"
SHOPEE_WORKER_PATH = REPO_ROOT / "skills" / "shopee-seller" / "scripts" / "shopee_worker.py"


def _load_shopee_symbols(*names):
    """Load selected functions/constants from shopee_tool.py via AST without importing heavy runtime deps."""
    source = SHOPEE_TOOL_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(SHOPEE_TOOL_PATH))
    wanted = set(names)
    nodes = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in wanted:
            nodes.append(node)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in wanted:
                    nodes.append(node)
                    break
    mod_ast = ast.Module(body=nodes, type_ignores=[])
    ast.fix_missing_locations(mod_ast)
    ns = {
        "os": os,
        "re": re,
        "sys": sys,
        "time": time,
        "urllib": urllib,
        "Optional": Optional,
        "Union": Union,
        "List": List,
        "Dict": Dict,
        "Any": Any,
    }
    exec(compile(mod_ast, str(SHOPEE_TOOL_PATH), "exec"), ns)
    return ns


class _FakeLocator:
    def __init__(self, items):
        self._items = list(items)

    def filter(self, has_text=None):
        if has_text is None:
            return self
        matched = []
        for item in self._items:
            text = item["text"]
            if hasattr(has_text, "search"):
                if has_text.search(text):
                    matched.append(item)
            elif str(has_text) in text:
                matched.append(item)
        return _FakeLocator(matched)

    def count(self):
        return len(self._items)

    @property
    def first(self):
        return _FakeLocator(self._items[:1])

    def nth(self, idx):
        return _FakeLocator([self._items[idx]])

    def inner_text(self):
        return self._items[0]["text"] if self._items else ""


class _FakePage:
    def __init__(self, buttons):
        self._buttons = buttons

    def locator(self, selector: str):
        visible_only = ":visible" in selector
        exclude_outline = ":not(.eds-button--outline)" in selector
        require_primary = "eds-button--primary" in selector or "eds-button--xl-large" in selector
        out = []
        for btn in self._buttons:
            if visible_only and not btn.get("visible", True):
                continue
            cls = btn.get("cls", "")
            if exclude_outline and "eds-button--outline" in cls:
                continue
            if require_primary and ("eds-button--primary" not in cls and "eds-button--xl-large" not in cls):
                continue
            out.append(btn)
        return _FakeLocator(out)


def test_pure_native_cdp_no_playwright_dependency():
    """Verify shopee_tool.py and shopee_worker.py completely removed Playwright imports/calls and use browser-relay native CDP."""
    tool_src = SHOPEE_TOOL_PATH.read_text(encoding="utf-8")
    worker_src = SHOPEE_WORKER_PATH.read_text(encoding="utf-8")

    tree_tool = ast.parse(tool_src, filename=str(SHOPEE_TOOL_PATH))
    tree_worker = ast.parse(worker_src, filename=str(SHOPEE_WORKER_PATH))
    for tree in (tree_tool, tree_worker):
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all("playwright" not in alias.name.lower() for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert "playwright" not in node.module.lower()

    assert "playwright" not in worker_src.lower()
    assert "ChromeAssistantClient" in tool_src
    assert "create_background_target" in tool_src
    assert "DOM.setFileInputFiles" in tool_src
    assert "ensure_shopee_logged_in" in worker_src


def test_locate_publish_button_skips_hidden_outline_bind_buttons():
    ns = _load_shopee_symbols("_locate_publish_button", "_cdp_eval")
    locate_publish_button = ns["_locate_publish_button"]
    page = _FakePage(
        [
            {
                "text": "上架",
                "cls": "eds-button eds-button--primary eds-button--normal eds-button--xl-large",
                "visible": True,
            },
            {
                "text": "上架並綁定",
                "cls": "eds-button eds-button--primary eds-button--normal eds-button--outline upload-button",
                "visible": False,
            },
        ]
    )
    btn = locate_publish_button(page)
    assert btn is not None
    assert btn.count() == 1
    assert btn.inner_text() == "上架"


def test_locate_publish_button_supports_save_and_publish_label():
    ns = _load_shopee_symbols("_locate_publish_button", "_cdp_eval")
    locate_publish_button = ns["_locate_publish_button"]
    page = _FakePage(
        [
            {
                "text": "上架並綁定",
                "cls": "eds-button eds-button--primary eds-button--outline",
                "visible": True,
            },
            {
                "text": "儲存並上架",
                "cls": "eds-button eds-button--primary eds-button--xl-large",
                "visible": True,
            },
        ]
    )
    btn = locate_publish_button(page)
    assert btn is not None
    assert btn.inner_text() == "儲存並上架"


def test_scan_js_supports_new_attribute_container_and_filters_optional_date_pickers():
    source = SHOPEE_TOOL_PATH.read_text(encoding="utf-8")
    assert ".attribute-container .product-attribute-item" in source
    assert "const isDatePicker = !!item.querySelector('.eds-date-picker, .eds-date-picker-input');" in source
    assert "const mustCheck = hasAsterisk || isError || isCondition;" in source
    assert "if (!mustCheck) continue;" in source
    assert "if (isDatePicker && !isError) continue;" in source


def test_shopee_login_and_verification_url_detection():
    ns = _load_shopee_symbols("_is_shopee_login_url", "_is_shopee_verification_url")
    is_login = ns["_is_shopee_login_url"]
    is_verify = ns["_is_shopee_verification_url"]

    login_url = "https://" + "accounts.shopee.tw/seller/login?next=foo"
    list_url = "https://" + "seller.shopee.tw/portal/product/list?is_from_login=true"
    ivs_url = "https://" + "shopee.tw/verify/ivs?is_from_login=true"
    otp_url = "https://" + "shopee.tw/verify/otp?step=2"

    assert is_login(login_url) is True
    assert is_login(list_url) is False
    assert is_verify(ivs_url) is True
    assert is_verify(otp_url) is True
    assert is_verify(list_url) is False


def test_handle_shopee_login_waits_for_otp_and_resumes(monkeypatch):
    ns = _load_shopee_symbols(
        "_get_session_url",
        "_is_shopee_login_url",
        "_is_shopee_verification_url",
        "handle_shopee_login",
    )
    handle_login = ns["handle_shopee_login"]
    monkeypatch.setattr(ns["time"], "sleep", lambda _s: None)

    class _OtpSession:
        def __init__(self):
            self._urls = [
                "https://" + "shopee.tw/verify/ivs?step=1",
                "https://" + "shopee.tw/verify/ivs?step=1",
                "https://" + "seller.shopee.tw/portal/product-mass/import/upload",
            ]
            self._idx = 0

        def get_url(self):
            val = self._urls[min(self._idx, len(self._urls) - 1)]
            self._idx += 1
            return val

    alerts = []
    ok = handle_login(
        _OtpSession(),
        otp_wait_timeout=10.0,
        on_otp_required=lambda u: alerts.append(u),
    )
    assert ok is True
    assert len(alerts) == 1
    assert "verify/ivs" in alerts[0]


def test_handle_shopee_login_dismisses_late_language_modal_and_fills_credentials(monkeypatch):
    ns = _load_shopee_symbols(
        "_cdp_eval",
        "_cdp_press_escape",
        "_cdp_dismiss_login_modals",
        "_cdp_fill_login_credentials",
        "_get_session_url",
        "_is_shopee_login_url",
        "_is_shopee_verification_url",
        "handle_shopee_login",
    )
    handle_login = ns["handle_shopee_login"]
    monkeypatch.setattr(ns["time"], "sleep", lambda _s: None)
    monkeypatch.setenv("SHOPEE_USERNAME", "demo_seller")
    monkeypatch.setenv("SHOPEE_PASSWORD", "demo_secret_pass")

    state = {"modal_open": True, "fill_attempts": 0, "logged_in": False, "filled_creds": None}

    class _CDPLoginSession:
        def get_url(self):
            if state["logged_in"]:
                return "https://" + "seller.shopee.tw/portal/product-mass/import/upload"
            return "https://" + "accounts.shopee.tw/seller/login?next=upload"

        def press_key(self, key):
            if key == "Escape":
                state["modal_open"] = False

        def evaluate(self, expr, await_promise=True, timeout=15.0):
            if "繁體中文" in expr:
                if state["modal_open"]:
                    state["modal_open"] = False
                    return {"clicked": 1, "hasModal": False}
                return {"clicked": 0, "hasModal": False}
            if "shopee-authen-error" in expr:
                return {"errTxt": "", "hasInlineOtp": False}
            return None

        def call_function(self, fn_decl, *args, await_promise=True, timeout=15.0):
            if "userVal, passVal" in fn_decl:
                state["fill_attempts"] += 1
                if state["modal_open"]:
                    return {"ok": False, "reason": "blocked_by_modal"}
                state["filled_creds"] = args
                state["logged_in"] = True
                return {"ok": True}
            return None

    ok = handle_login(_CDPLoginSession(), timeout=5.0, otp_wait_timeout=0.0)
    assert ok is True
    assert state["fill_attempts"] == 1
    assert state["filled_creds"] == ("demo_seller", "demo_secret_pass")


def test_preflight_ensure_shopee_logged_in_intercepts_and_raises_on_failure():
    ns = _load_shopee_symbols(
        "_get_session_url",
        "_is_shopee_login_url",
        "_is_shopee_verification_url",
        "ensure_shopee_logged_in",
    )

    class _FakeSession:
        def __init__(self, url):
            self._url = url
            self.navigated = []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def navigate(self, url, wait_sec=1.5):
            self.navigated.append(url)

        def wait_for_ready(self, timeout=12.0):
            return None

        def get_url(self):
            return self._url

    class _FakeClient:
        def __init__(self, session):
            self._session = session
            self.closed = []

        def session_lock(self, owner, timeout=60.0):
            from contextlib import nullcontext
            return nullcontext()

        def create_background_target(self, url="about:blank", background=True):
            assert background is True
            return "tid-preflight-1"

        def connect_target(self, tid, timeout=25.0):
            assert tid == "tid-preflight-1"
            return self._session

        def close_target(self, tid):
            self.closed.append(tid)
            return True

    fake_sess = _FakeSession("https://" + "accounts.shopee.tw/seller/login")
    fake_client = _FakeClient(fake_sess)
    ns["ensure_chrome_assistant"] = lambda port=9223: fake_client
    ns["handle_shopee_login"] = lambda *_a, **_kw: False

    with pytest.raises(RuntimeError, match="未登入"):
        ns["ensure_shopee_logged_in"]()
    assert fake_client.closed == ["tid-preflight-1"]


def test_is_publish_succeeded_draft_exit_hard_gate():
    ns = _load_shopee_symbols("PUBLISH_SUCCESS_JS", "_cdp_eval", "_get_session_url", "_is_publish_succeeded")
    check = ns["_is_publish_succeeded"]

    class _DraftSession:
        def __init__(self, url, toast=False, has_field_error=False):
            self._url = url
            self._toast = toast
            self._has_field_error = has_field_error

        def get_url(self):
            return self._url

        def evaluate(self, expr, await_promise=False, timeout=4.0):
            if "eds-form-item__error" in expr:
                return self._has_field_error
            return self._toast

    draft_list_url = "https://" + "seller.shopee.tw/portal/product/list/unpublished/draft"
    draft_item_url = "https://" + "seller.shopee.tw/portal/product/unpublished/12345"
    live_list_url = "https://" + "seller.shopee.tw/portal/product/list/live/all"
    live_item_url = "https://" + "seller.shopee.tw/portal/product/987654321"

    # Must NOT treat /portal/product/list/unpublished/draft as published list
    assert check(_DraftSession(draft_list_url)) is False
    assert check(_DraftSession(draft_item_url)) is False
    # Toast on unpublished page with field error -> False
    assert check(_DraftSession(draft_item_url, toast=True, has_field_error=True)) is False
    # Toast on unpublished page without field error -> True
    assert check(_DraftSession(draft_item_url, toast=True, has_field_error=False)) is True
    # Redirected away from unpublished to live list or product detail -> True
    assert check(_DraftSession(live_list_url)) is True
    assert check(_DraftSession(live_item_url)) is True


def test_live_product_matching_exact_title_price_and_item_id_collision_lock():
    ns = _load_shopee_symbols("_match_live_product_row")
    match_row = ns["_match_live_product_row"]

    rows = [
        {"text": "【全新現貨】BANDAI 寶可夢 皮卡丘 景品公仔\n商品 ID: 1110001\nNT$ 350"},
        {"text": "【全新現貨】BANDAI 寶可夢 卡比獸 景品公仔\n商品 ID: 1110002\nNT$ 480"},
        {"text": "【全新現貨】BANDAI 寶可夢 卡比獸 景品公仔\n商品 ID: 1110003\nNT$ 690"},
    ]

    # Exact title + price match avoids wrong brand sibling (1110001) and wrong price (1110003)
    matched_a = match_row(
        rows,
        expected_title="【全新現貨】BANDAI 寶可夢 卡比獸 景品公仔",
        expected_price=480,
        claimed_ids=set(),
    )
    assert matched_a == "1110002"

    # Collision lock: if 1110002 is already claimed in batch, it will NOT reuse 1110002
    matched_b = match_row(
        rows,
        expected_title="【全新現貨】BANDAI 寶可夢 卡比獸 景品公仔",
        expected_price=480,
        claimed_ids={"1110002"},
    )
    assert matched_b is None


def test_async_upload_uses_zero_coupling_task_manager_sync():
    source = SHOPEE_TOOL_PATH.read_text(encoding="utf-8")
    assert 'notify="ios"' in source
    assert "sync_memory=True" in source


def test_no_placeholder_shop_id_in_live_url():
    source = SHOPEE_TOOL_PATH.read_text(encoding="utf-8")
    assert 'os.getenv("SHOPEE_SHOP_ID", "YOUR_SHOP_ID")' not in source


def test_publish_retry_uses_cdp_dismiss_blocking_modals():
    source = SHOPEE_TOOL_PATH.read_text(encoding="utf-8")
    assert "for _retry in range(2):" in source
    assert "_dismiss_blocking_modals(draft_session)" in source


def test_image_host_priority_prefers_imgur_and_uguu_over_pomf2():
    source = SHOPEE_TOOL_PATH.read_text(encoding="utf-8")
    assert "IMGUR_CLIENT_ID" in source
    assert source.index("uguu.se/upload.php") < source.index("pomf2.lain.la/upload.php")
