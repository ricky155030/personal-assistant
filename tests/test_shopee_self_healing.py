"""Tests for Shopee seller pure native CDP refactor, login/OTP gate, self-healing & live matching."""

import ast
import json
import os
import re
import shutil
import subprocess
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
    ns = _load_shopee_symbols("GENERIC_WORDS", "_extract_core_keywords", "_match_live_product_row")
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


def test_image_host_priority_and_three_tier_fallback(monkeypatch, tmp_path):
    source = SHOPEE_TOOL_PATH.read_text(encoding="utf-8")
    assert "IMGUR_CLIENT_ID" in source
    assert "uguu.se" not in source
    assert "pomf2.lain.la" not in source
    assert (
        source.index("freeimage.host/api/1/upload")
        < source.index("beeimg.com/api/upload/file/json/")
        < source.index("tmpfiles.org/api/v1/upload")
    )

    import io

    ns = _load_shopee_symbols(
        "_is_valid_direct_image_url",
        "_normalize_tmpfiles_direct_url",
        "upload_image_to_public_url",
    )
    ns["io"] = io
    ns["prepare_jpeg_bytes"] = lambda p: b"fake-jpeg-bytes"

    assert ns["_normalize_tmpfiles_direct_url"]("https://tmpfiles.org/12345/item.jpg") == "https://tmpfiles.org/dl/12345/item.jpg"
    assert ns["_is_valid_direct_image_url"]("https://iili.io/ox3XmuI.jpg") is True
    assert ns["_is_valid_direct_image_url"]("https://beeimg.com/images/abc.jpg") is True
    assert ns["_is_valid_direct_image_url"]("https://tmpfiles.org/dl/12345/item.jpg") is True
    assert ns["_is_valid_direct_image_url"]("https://freeimage.host/i/not-direct") is False

    class _Resp:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

    class _FakeRequests:
        def __init__(self, behavior):
            self.behavior = behavior
            self.calls = []

        def post(self, url, **kwargs):
            self.calls.append(url)
            return self.behavior(url, kwargs)

    dummy_img = tmp_path / "sample.jpg"
    dummy_img.write_bytes(b"123")
    monkeypatch.delenv("IMGUR_CLIENT_ID", raising=False)

    # 1. Freeimage succeeds first
    req1 = _FakeRequests(
        lambda u, kw: _Resp(200, {"image": {"url": "https://iili.io/first123.jpg"}})
    )
    ns["requests"] = req1
    assert ns["upload_image_to_public_url"](str(dummy_img)) == "https://iili.io/first123.jpg"
    assert req1.calls == ["https://freeimage.host/api/1/upload"]

    # 2. Freeimage fails -> falls back to BeeIMG
    def _freeimage_down(url, kw):
        if "freeimage.host" in url:
            raise RuntimeError("freeimage timeout")
        return _Resp(200, {"files": {"url": "https://beeimg.com/images/fallback2.jpg"}})

    req2 = _FakeRequests(_freeimage_down)
    ns["requests"] = req2
    assert ns["upload_image_to_public_url"](str(dummy_img)) == "https://beeimg.com/images/fallback2.jpg"
    assert req2.calls == [
        "https://freeimage.host/api/1/upload",
        "https://beeimg.com/api/upload/file/json/",
    ]

    # 3. Freeimage returns non-direct URL & BeeIMG returns 500 -> falls back to Tmpfiles with /dl/ rewrite
    def _both_fail(url, kw):
        if "freeimage.host" in url:
            return _Resp(200, {"image": {"url": "https://freeimage.host/i/html-page"}})
        if "beeimg.com" in url:
            return _Resp(500, {})
        return _Resp(200, {"data": {"url": "https://tmpfiles.org/98765/product.jpg"}})

    req3 = _FakeRequests(_both_fail)
    ns["requests"] = req3
    assert ns["upload_image_to_public_url"](str(dummy_img)) == "https://tmpfiles.org/dl/98765/product.jpg"
    assert len(req3.calls) == 3


def test_upload_excel_timeout_recovers_via_draft_autofill_and_publish(monkeypatch, tmp_path):
    from contextlib import contextmanager

    ns = _load_shopee_symbols(
        "GENERIC_WORDS",
        "DRAFT_LIST_EXTRACT_JS",
        "_extract_core_keywords",
        "_parse_numeric_item_id",
        "_score_draft_title_match",
        "_select_draft_targets",
        "_fetch_draft_list_items",
        "upload_excel_to_shopee",
        "_get_session_url",
    )
    ns["Path"] = Path

    excel_file = tmp_path / "Shopee_Batch_Test.xlsx"
    excel_file.write_bytes(b"PK\x03\x04dummy")

    events = []

    class _FakeSession:
        def __init__(self, tid):
            self.tid = tid
            self.url = "about:blank"

        def navigate(self, url, wait_sec=0.0):
            self.url = url
            events.append(("navigate", self.tid, url))

        def wait_for_ready(self, timeout=10.0):
            return True

        def get_url(self):
            return self.url

    class _FakeClient:
        def __init__(self):
            self.counter = 0
            self.closed = []

        @contextmanager
        def session_lock(self, name, timeout=60.0):
            yield

        def create_background_target(self, url, background=True):
            self.counter += 1
            return f"tid-{self.counter}"

        @contextmanager
        def connect_target(self, tid, timeout=30.0):
            yield _FakeSession(tid)

        def close_target(self, tid):
            self.closed.append(tid)

    fake_client = _FakeClient()
    ns["ensure_chrome_assistant"] = lambda port=9223: fake_client
    ns["_is_shopee_login_url"] = lambda u: False
    ns["_is_shopee_verification_url"] = lambda u: False
    ns["normalize_condition"] = lambda raw, title="", description="": "全新"
    ns["_cdp_set_file_input"] = lambda s, p, selector="", timeout=15.0: events.append(("upload_file", p))
    ns["_cdp_wait_for_selector"] = lambda s, sel, timeout=10.0: True
    ns["_dismiss_blocking_modals"] = lambda s: 0
    ns["_cleanup_shopee_cdp_targets"] = lambda: None
    ns["_is_publish_succeeded"] = lambda s: True
    ns["_match_live_product_row"] = lambda rows, expected_title="", expected_price=None, claimed_ids=None: "9988776655"

    class _Btn:
        def count(self):
            return 1

        def scroll_into_view_if_needed(self):
            pass

        def click(self):
            events.append(("click_publish",))

    ns["_locate_publish_button"] = lambda s: _Btn()

    state = {"uploaded": False}

    def _fake_eval(session, expr, *args, await_promise=True, timeout=15.0):
        if "eds-table__body-row" in expr and "product-row" not in expr:
            state["uploaded"] = True
            return [[excel_file.name, "處理中"]]
        if "draft-product-list-table-row" in expr:
            if not state["uploaded"]:
                return []
            return [
                {
                    "title": "測試限量模型公仔",
                    "draft_url": "https://seller.shopee.tw/portal/product/unpublished/55667788",
                    "item_id": "55667788",
                }
            ]
        if "目前沒有商品" in expr:
            return False
        if "hasFilledTitle && hasPublishBtn" in expr:
            return True
        if "product-row" in expr:
            return [{"text": "測試限量模型公仔\nID: 9988776655\nNT$590"}]
        return None
    autofill_calls = []

    def _fake_autofill(session, title, category_id=None, condition=None, product_description="", price=None, stock=None):
        autofill_calls.append((title, category_id, condition))
        return {"材質": "PVC"}, []
    ns["_cdp_eval"] = _fake_eval
    ns["auto_fill_unresolved_attributes"] = _fake_autofill
    monkeypatch.setenv("SHOPEE_SHOP_ID", "123456")

    res = ns["upload_excel_to_shopee"](
        str(excel_file),
        timeout_sec=0.05,
        expected_title=["測試限量模型公仔"],
        expected_meta=[{"title": "測試限量模型公仔", "category_id": "100636", "condition": "全新", "price": 590}],
    )

    assert res["status"] == "success"
    assert res.get("recovered_from_timeout") is True
    assert res["item_id"] == "9988776655"
    assert res["live_url"] == "https://shopee.tw/product/123456/9988776655"
    assert autofill_calls == [("測試限量模型公仔", "100636", "全新")]
    assert ("navigate", "tid-2", "https://seller.shopee.tw/portal/product/list/unpublished/draft") in events
    assert ("navigate", "tid-2", "https://seller.shopee.tw/portal/product/unpublished/55667788") in events
    assert ("click_publish",) in events
    assert fake_client.closed == ["tid-1", "tid-2"]

def test_upload_excel_timeout_returns_uploaded_pending_when_draft_missing(tmp_path):
    from contextlib import contextmanager

    ns = _load_shopee_symbols(
        "GENERIC_WORDS",
        "DRAFT_LIST_EXTRACT_JS",
        "_extract_core_keywords",
        "_parse_numeric_item_id",
        "_score_draft_title_match",
        "_select_draft_targets",
        "_fetch_draft_list_items",
        "upload_excel_to_shopee",
        "_get_session_url",
    )
    ns["Path"] = Path

    excel_file = tmp_path / "Shopee_Batch_Empty.xlsx"
    excel_file.write_bytes(b"PK\x03\x04dummy")

    class _FakeSession:
        def __init__(self):
            self.url = "about:blank"

        def navigate(self, url, wait_sec=0.0):
            self.url = url

        def wait_for_ready(self, timeout=10.0):
            return True

        def get_url(self):
            return self.url

    class _FakeClient:
        def __init__(self):
            self.counter = 0
            self.closed = []

        @contextmanager
        def session_lock(self, name, timeout=60.0):
            yield

        def create_background_target(self, url, background=True):
            self.counter += 1
            return f"tid-{self.counter}"

        @contextmanager
        def connect_target(self, tid, timeout=30.0):
            yield _FakeSession()

        def close_target(self, tid):
            self.closed.append(tid)

    fake_client = _FakeClient()
    ns["ensure_chrome_assistant"] = lambda port=9223: fake_client
    ns["_is_shopee_login_url"] = lambda u: False
    ns["_is_shopee_verification_url"] = lambda u: False
    ns["normalize_condition"] = lambda raw, title="", description="": "全新"
    ns["_cdp_set_file_input"] = lambda s, p, selector="", timeout=15.0: None
    ns["_cdp_wait_for_selector"] = lambda s, sel, timeout=10.0: True
    ns["_cleanup_shopee_cdp_targets"] = lambda: None
    ns["_cdp_eval"] = lambda s, expr, *a, **kw: []

    res = ns["upload_excel_to_shopee"](str(excel_file), timeout_sec=0.05, expected_title=["不存在商品"])
    assert res["status"] == "uploaded_pending"
    assert "recovered_from_timeout" not in res
    assert fake_client.closed == ["tid-1", "tid-2"]

def test_cdp_eval_invokes_no_arg_arrow_and_function_expressions():
    ns = _load_shopee_symbols("_cdp_eval")
    calls = []

    class _FakeSess:
        def call_function(self, fn_decl, *args, await_promise=True, timeout=15.0):
            calls.append(("call_function", fn_decl, args, await_promise, timeout))
            return {"ok": True}

        def evaluate(self, expr, await_promise=True, timeout=15.0):
            calls.append(("evaluate", expr, await_promise, timeout))
            return 42

    sess = _FakeSess()
    assert ns["_cdp_eval"](sess, "() => ({ ok: true })", await_promise=False) == 42
    assert ns["_cdp_eval"](sess, "async () => 123") == 42
    assert ns["_cdp_eval"](sess, "function() { return 1; }") == 42
    assert ns["_cdp_eval"](sess, "(x) => x + 1", 5) == {"ok": True}
    assert ns["_cdp_eval"](sess, "window.location.href", await_promise=False) == 42

    assert calls[0] == ("evaluate", "(() => ({ ok: true }))()", False, 15.0)
    assert calls[1] == ("evaluate", "(async () => 123)()", True, 15.0)
    assert calls[2] == ("evaluate", "(function() { return 1; })()", True, 15.0)
    assert calls[3][0] == "call_function"
    assert calls[4] == ("evaluate", "window.location.href", False, 15.0)


def test_cdp_set_file_input_dispatches_input_and_change_events():
    ns = _load_shopee_symbols("_cdp_set_file_input", "_cdp_eval")
    ns["_cdp_wait_for_selector"] = lambda s, sel, timeout=10.0, poll=0.25: True
    sent = []
    dispatched = []

    class _FakeSess:
        def send(self, method, params=None, timeout=10.0):
            sent.append((method, params))
            if method == "DOM.getDocument":
                return {"root": {"nodeId": 1}}
            if method == "DOM.querySelector":
                return {"nodeId": 7}
            return {}

        def call_function(self, fn_decl, *args, await_promise=True, timeout=15.0):
            dispatched.append((fn_decl, args))
            return True

    ns["_cdp_set_file_input"](_FakeSess(), "/tmp/batch.xlsx", selector='input[type="file"]')
    assert ("DOM.setFileInputFiles", {"nodeId": 7, "files": ["/tmp/batch.xlsx"]}) in sent
    assert len(dispatched) == 1
    assert dispatched[0][1] == ('input[type="file"]',)  
    assert "dispatchEvent(new Event('input'" in dispatched[0][0]
    assert "dispatchEvent(new Event('change'" in dispatched[0][0]


def test_upload_excel_waits_for_draft_spa_hydration_and_import_record(monkeypatch, tmp_path):
    from contextlib import contextmanager

    ns = _load_shopee_symbols(
        "GENERIC_WORDS",
        "DRAFT_LIST_EXTRACT_JS",
        "_extract_core_keywords",
        "_parse_numeric_item_id",
        "_score_draft_title_match",
        "_select_draft_targets",
        "_fetch_draft_list_items",
        "upload_excel_to_shopee",
        "_get_session_url",
    )
    ns["Path"] = Path

    excel_file = tmp_path / "Shopee_Batch_Hydrate.xlsx"
    excel_file.write_bytes(b"PK\x03\x04dummy")

    class _FakeSession:
        def __init__(self, tid):
            self.tid = tid
            self.url = "about:blank"

        def navigate(self, url, wait_sec=0.0):
            self.url = url

        def wait_for_ready(self, timeout=10.0):
            return True

        def get_url(self):
            return self.url

    class _FakeClient:
        def __init__(self):
            self.counter = 0
            self.closed = []

        @contextmanager
        def session_lock(self, name, timeout=60.0):
            yield

        def create_background_target(self, url, background=True):
            self.counter += 1
            return f"tid-{self.counter}"

        @contextmanager
        def connect_target(self, tid, timeout=30.0):
            yield _FakeSession(tid)

        def close_target(self, tid):
            self.closed.append(tid)

    fake_client = _FakeClient()
    ns["ensure_chrome_assistant"] = lambda port=9223: fake_client
    ns["_is_shopee_login_url"] = lambda u: False
    ns["_is_shopee_verification_url"] = lambda u: False
    ns["normalize_condition"] = lambda raw, title="", description="": "全新"
    ns["_cdp_set_file_input"] = lambda s, p, selector="", timeout=15.0: None
    ns["_cdp_wait_for_selector"] = lambda s, sel, timeout=10.0: True
    ns["_dismiss_blocking_modals"] = lambda s: 0
    ns["_cleanup_shopee_cdp_targets"] = lambda: None
    ns["_is_publish_succeeded"] = lambda s: True
    ns["_match_live_product_row"] = lambda rows, expected_title="", expected_price=None, claimed_ids=None: "7788990011"
    ns["auto_fill_unresolved_attributes"] = lambda *a, **kw: ({}, [])

    class _Btn:
        def count(self):
            return 1

        def scroll_into_view_if_needed(self):
            pass

        def click(self):
            pass

    ns["_locate_publish_button"] = lambda s: _Btn()

    state = {"uploaded": False, "import_polls": 0, "draft_polls": 0}

    def _fake_eval(session, expr, *args, await_promise=True, timeout=15.0):
        if "eds-table__body-row" in expr and "product-row" not in expr:
            state["uploaded"] = True
            state["import_polls"] += 1
            if state["import_polls"] < 2:
                return []
            return [[excel_file.name, "1/1", "上傳成功", f"2026/12/06 {excel_file.name} 1/1 上傳成功"]]
        if "draft-product-list-table-row" in expr:
            if not state["uploaded"]:
                return []
            state["draft_polls"] += 1
            if state["draft_polls"] < 3:
                return []
            return [
                {
                    "title": "【全新現貨】經典酒瓶環保購物袋",
                    "draft_url": "https://seller.shopee.tw/portal/product/unpublished/1254373205",
                    "item_id": "1254373205",
                }
            ]
        if "目前沒有商品" in expr:
            return False
        if "hasFilledTitle && hasPublishBtn" in expr:
            return True
        if "product-row" in expr:
            return [{"text": "【全新現貨】經典酒瓶環保購物袋\n商品 ID: 7788990011\nNT$200"}]
        return None

    ns["_cdp_eval"] = _fake_eval
    monkeypatch.setenv("SHOPEE_SHOP_ID", "123456")

    res = ns["upload_excel_to_shopee"](str(excel_file), timeout_sec=5.0, expected_title=["【全新現貨】經典酒瓶環保購物袋"], expected_meta=[{"title": "【全新現貨】經典酒瓶環保購物袋", "category_id": "100093", "condition": "全新", "price": 200}])

    assert res["status"] == "success"
    assert res["record"] is not None and any("上傳成功" in col for col in res["record"])
    assert state["draft_polls"] == 3
    assert res["item_id"] == "7788990011"
    assert fake_client.closed == ["tid-1", "tid-2"]


def test_extract_core_keywords_strips_generic_prefixes_and_keeps_full_title():
    ns = _load_shopee_symbols("GENERIC_WORDS", "_extract_core_keywords")
    extract = ns["_extract_core_keywords"]

    long_title = "【全新現貨】日本正版 萬代 BANDAI 扭蛋 排球少年 孤爪研磨 壓克力立牌吊飾"
    kws = extract(long_title)
    assert "全新現貨" not in kws
    assert "日本" not in kws
    assert "正版" not in kws
    assert "萬代" not in kws
    assert "BANDAI" not in kws
    assert "扭蛋" not in kws
    assert "排球少年" in kws
    assert "孤爪研磨" in kws
    assert "壓克力立牌吊飾" in kws

    assert extract("【全新現貨】") == []
    assert extract("【二手近新】 【二手出清】 現貨") == []


def test_select_draft_targets_diff_and_fallback_behavior():
    ns = _load_shopee_symbols(
        "GENERIC_WORDS",
        "_extract_core_keywords",
        "_parse_numeric_item_id",
        "_score_draft_title_match",
        "_select_draft_targets",
    )
    select = ns["_select_draft_targets"]

    extracted = [
        {"title": "【全新現貨】舊款殘留商品A", "item_id": "1254372381"},
        {"title": "【全新現貨】最新匯入商品B", "item_id": "1254373999"},
    ]
    # 有差集時，即使舊草稿排在列表第一筆且同為【全新現貨】，也必須排除舊 ID 並鎖定新增最大 ID
    targets = select(extracted, ["【全新現貨】最新匯入商品B"], pre_existing_ids={"1254372381"})
    assert [t["item_id"] for t in targets] == ["1254373999"]

    # 差集為空（頁面延遲）時退回全域核心品名匹配，但嚴禁僅憑通用前綴【全新現貨】命中舊草稿
    fallback_miss = select(
        [{"title": "【全新現貨】舊款殘留商品A", "item_id": "1254372381"}],
        ["【全新現貨】完全不同的新商品C"],
        pre_existing_ids={"1254372381"},
    )
    assert fallback_miss == []

    fallback_hit = select(
        [{"title": "【全新現貨】舊款殘留商品A", "item_id": "1254372381"}],
        ["【全新現貨】舊款殘留商品A"],
        pre_existing_ids={"1254372381"},
    )
    assert [t["item_id"] for t in fallback_hit] == ["1254372381"]


def test_upload_excel_avoids_old_draft_with_same_prefix_and_pairs_multi_batch(monkeypatch, tmp_path):
    from contextlib import contextmanager

    ns = _load_shopee_symbols(
        "GENERIC_WORDS",
        "DRAFT_LIST_EXTRACT_JS",
        "_extract_core_keywords",
        "_parse_numeric_item_id",
        "_score_draft_title_match",
        "_select_draft_targets",
        "_fetch_draft_list_items",
        "upload_excel_to_shopee",
        "_get_session_url",
    )
    ns["Path"] = Path

    excel_file = tmp_path / "Shopee_Batch_Multi.xlsx"
    excel_file.write_bytes(b"PK\x03\x04dummy")

    class _FakeSession:
        def __init__(self, tid):
            self.tid = tid
            self.url = "about:blank"

        def navigate(self, url, wait_sec=0.0):
            self.url = url

        def wait_for_ready(self, timeout=10.0):
            return True

        def get_url(self):
            return self.url

    class _FakeClient:
        def __init__(self):
            self.counter = 0
            self.closed = []

        @contextmanager
        def session_lock(self, name, timeout=60.0):
            yield

        def create_background_target(self, url, background=True):
            self.counter += 1
            return f"tid-{self.counter}"

        @contextmanager
        def connect_target(self, tid, timeout=30.0):
            yield _FakeSession(tid)

        def close_target(self, tid):
            self.closed.append(tid)

    fake_client = _FakeClient()
    ns["ensure_chrome_assistant"] = lambda port=9223: fake_client
    ns["_is_shopee_login_url"] = lambda u: False
    ns["_is_shopee_verification_url"] = lambda u: False
    ns["normalize_condition"] = lambda raw, title="", description="": "二手" if "二手" in title else "全新"
    ns["_cdp_set_file_input"] = lambda s, p, selector="", timeout=15.0: None
    ns["_cdp_wait_for_selector"] = lambda s, sel, timeout=10.0: True
    ns["_dismiss_blocking_modals"] = lambda s: 0
    ns["_cleanup_shopee_cdp_targets"] = lambda: None
    ns["_is_publish_succeeded"] = lambda s: True

    live_id_map = {
        "【全新現貨】超長前綴測試品牌聯名款 經典陶瓷馬克杯禮盒組": "8800001111",
        "【二手近新】Switch 薩爾達傳說 王國之淚 實體遊戲卡匣": "8800002222",
    }
    ns["_match_live_product_row"] = lambda rows, expected_title="", expected_price=None, claimed_ids=None: live_id_map.get(expected_title)

    class _Btn:
        def count(self):
            return 1

        def scroll_into_view_if_needed(self):
            pass

        def click(self):
            pass

    ns["_locate_publish_button"] = lambda s: _Btn()

    autofill_calls = []

    def _fake_autofill(session, title, category_id=None, condition=None, product_description="", price=None, stock=None):
        autofill_calls.append((title, category_id, condition, product_description, price, stock))
        return {}, []

    ns["auto_fill_unresolved_attributes"] = _fake_autofill
    state = {"uploaded": False}

    def _fake_eval(session, expr, *args, await_promise=True, timeout=15.0):
        if "eds-table__body-row" in expr and "product-row" not in expr:
            state["uploaded"] = True
            return [[excel_file.name, "2/2", "上傳成功"]]
        if "draft-product-list-table-row" in expr:
            if not state["uploaded"]:
                # 上傳前既有舊草稿（同樣是【全新現貨】開頭）
                return [
                    {
                        "title": "【全新現貨】歷史殘留舊草稿商品",
                        "draft_url": "https://seller.shopee.tw/portal/product/unpublished/1254372381",
                        "item_id": "1254372381",
                    }
                ]
            # 上傳後草稿列表（舊草稿排在最前面，且兩筆新草稿順序與 expected_title 相反）
            return [
                {
                    "title": "【全新現貨】歷史殘留舊草稿商品",
                    "draft_url": "https://seller.shopee.tw/portal/product/unpublished/1254372381",
                    "item_id": "1254372381",
                },
                {
                    "title": "【二手近新】Switch 薩爾達傳說 王國之淚 實體遊戲卡匣",
                    "draft_url": "https://seller.shopee.tw/portal/product/unpublished/1254374002",
                    "item_id": "1254374002",
                },
                {
                    "title": "【全新現貨】超長前綴測試品牌聯名款 經典陶瓷馬克杯禮盒組",
                    "draft_url": "https://seller.shopee.tw/portal/product/unpublished/1254374001",
                    "item_id": "1254374001",
                },
            ]
        if "hasFilledTitle && hasPublishBtn" in expr:
            return True
        if "product-row" in expr:
            return [{"text": "ok"}]
        return None
    ns["_cdp_eval"] = _fake_eval
    monkeypatch.setenv("SHOPEE_SHOP_ID", "123456")

    title_a = "【全新現貨】超長前綴測試品牌聯名款 經典陶瓷馬克杯禮盒組"
    title_b = "【二手近新】Switch 薩爾達傳說 王國之淚 實體遊戲卡匣"
    res = ns["upload_excel_to_shopee"](
        str(excel_file),
        timeout_sec=5.0,
        expected_title=[title_a, title_b],
        expected_meta=[
            {"title": title_a, "category_id": "100111", "condition": "全新", "description": "全新陶瓷馬克杯說明", "price": 350, "stock": 2},
            {"title": title_b, "category_id": "100742", "condition": "二手", "description": "二手Switch卡匣說明", "price": 1100, "stock": 1},
        ],
    )

    assert res["status"] == "success"
    assert len(res["products"]) == 2
    # 舊草稿 1254372381 必須被徹底排除，且兩筆商品依核心品名精準一對一配對各自的 meta
    assert [p["title"] for p in res["products"]] == [title_a, title_b]
    assert [p["item_id"] for p in res["products"]] == ["8800001111", "8800002222"]
    assert autofill_calls == [
        (title_a, "100111", "全新", "全新陶瓷馬克杯說明", 350, 2),
        (title_b, "100742", "二手", "二手Switch卡匣說明", 1100, 1),
    ]


def test_worker_keeps_user_photos_without_overwriting_slot1():
    """Verify shopee_worker only fetches cover image when item has no user photos."""
    worker_src = SHOPEE_WORKER_PATH.read_text(encoding="utf-8")
    assert "if not cur_images and it.get(\"title\"):" in worker_src
    assert "[cover_path] + [img for img in cur_images" not in worker_src


def test_autofill_wakes_sales_info_panel_and_backfills_price_stock():
    """Verify auto_fill_unresolved_attributes scrolls/activates sales panel and fills price/stock."""
    ns = _load_shopee_symbols("auto_fill_unresolved_attributes")
    eval_calls = []

    def _fake_wait(session, selector, timeout=10.0):
        return True

    def _fake_eval(session, expr, *args, await_promise=True, timeout=10.0):
        eval_calls.append((expr, args))
        if "product-sales-info" in expr:
            return 2
        return []

    ns["_cdp_wait_for_selector"] = _fake_wait
    ns["_cdp_eval"] = _fake_eval
    ns["_cdp_press_escape"] = lambda s: None
    ns["load_attribute_rules"] = lambda category_id=None: {}

    learned, unresolved = ns["auto_fill_unresolved_attributes"](
        object(),
        "測試維尼髮箍",
        category_id="101392",
        condition="全新",
        price=200,
        stock=1,
    )
    assert learned == {}
    assert unresolved == []
    sales_calls = [(e, a) for e, a in eval_calls if "product-sales-info" in e]
    assert len(sales_calls) == 1
    assert sales_calls[0][1] == (200, 1)


def test_parse_toast_field_names_variants():
    """(a) Verify .eds-toast__content regex parsing for double-quotes, CJK brackets, and variants."""
    ns = _load_shopee_symbols(
        "_TOAST_FIELD_PATTERNS",
        "_parse_toast_field_name",
        "_extract_toast_field_names",
    )
    parse = ns["_parse_toast_field_name"]
    extract = ns["_extract_toast_field_names"]

    assert parse('屬性 "限制級商品" 為必填欄位，請檢查並更新') == "限制級商品"
    assert parse("屬性「限制級商品」為必填欄位，請檢查並更新") == "限制級商品"
    assert parse("屬性『材質』為必填欄位") == "材質"
    assert parse("屬性【產地】不可為空") == "產地"
    assert parse("屬性《保存期限》請檢查") == "保存期限"
    assert parse("請填寫「品牌名稱」") == "品牌名稱"
    assert parse("上架成功") is None

    extracted = extract([
        '屬性 "限制級商品" 為必填欄位，請檢查並更新',
        "屬性「限制級商品」為必填欄位，請檢查並更新",
        "請選擇「材質」",
        "無關提示",
    ])
    assert extracted == ["限制級商品", "材質"]


def test_expand_draft_sections_and_sales_split_wait():
    """(b) Verify segmented scrolling, attribute tab/expand clicks, and split async wait for sales info."""
    ns = _load_shopee_symbols(
        "_expand_draft_sections_and_attributes",
        "auto_fill_unresolved_attributes",
    )
    eval_calls = []
    wait_calls = []

    def _fake_wait(session, selector, timeout=10.0):
        wait_calls.append(selector)
        return True

    def _fake_eval(session, expr, *args, await_promise=True, timeout=10.0):
        eval_calls.append((expr, args))
        if "scrollTo" in expr:
            return 2400
        if "eds-tabs__nav-tab" in expr and "屬性" in expr:
            return True
        if "展開全部" in expr:
            return 1
        if "eds-tabs__nav-tab" in expr and "銷售資訊" in expr:
            return True
        if "product-sales-info" in expr:
            return 2
        return []

    ns["_cdp_wait_for_selector"] = _fake_wait
    ns["_cdp_eval"] = _fake_eval
    ns["_cdp_press_escape"] = lambda s: None
    ns["load_attribute_rules"] = lambda category_id=None: {}
    ns["load_precheck_fields"] = lambda category_id=None: []

    learned, unresolved = ns["auto_fill_unresolved_attributes"](
        object(),
        "測試折疊屬性與延遲銷售資訊",
        category_id="101392",
        condition="全新",
        price=350,
        stock=2,
    )
    assert learned == {}
    assert unresolved == []
    scroll_calls = [a for e, a in eval_calls if "scrollTo" in e]
    assert scroll_calls == [(0.25,), (0.55,), (0.85,), (1.0,)]
    assert any("屬性" in e for e, _ in eval_calls)
    assert any("展開全部" in e for e, _ in eval_calls)
    assert any("銷售資訊" in e and "product-sales-info" not in e for e, _ in eval_calls)
    assert any("product-sales-info" in s for s in wait_calls)


def test_input_widget_calls_stateless_llm_and_persists_rule(tmp_path):
    """(c) Verify widget == 'input' calls stateless LLM on rule miss, verifies, and persists rule + precheck."""
    import json

    rules_file = tmp_path / "attribute_rules.json"
    rules_file.write_text(json.dumps({"_global": {"限制級商品": "否"}}), encoding="utf-8")

    ns = _load_shopee_symbols(
        "GLOBAL_ATTRIBUTE_FIELDS",
        "CONDITION_FIELD_SUBSTR",
        "is_condition_field",
        "load_attribute_rules",
        "load_precheck_fields",
        "save_attribute_rule",
        "auto_fill_unresolved_attributes",
    )
    ns["json"] = json
    ns["ATTRIBUTE_RULES_PATH"] = rules_file
    ns["_expand_draft_sections_and_attributes"] = lambda s: {"scrolled": 4, "attr_tab_clicked": True, "expanded_clicks": 0}
    ns["_cdp_wait_for_selector"] = lambda s, sel, timeout=10.0: True
    ns["_cdp_press_escape"] = lambda s: None

    llm_calls = []

    def _fake_llm(field_name, options, product_title, product_description="", widget="selector"):
        llm_calls.append((field_name, options, product_title, product_description, widget))
        return "SONY-WH1000"

    ns["ask_agy_attribute_decision"] = _fake_llm

    state = {"filled": False}

    def _fake_eval(session, expr, *args, await_promise=True, timeout=10.0):
        if "forcedLabels" in expr:
            if not state["filled"]:
                return [{"label": "型號", "widget": "input", "value": "", "error": ""}]
            return []
        if "row.querySelector(\"input[type='text']" in expr:
            state["filled"] = True
            return True
        return 0

    ns["_cdp_eval"] = _fake_eval

    learned, unresolved = ns["auto_fill_unresolved_attributes"](
        object(),
        "Sony 無線降噪耳機",
        category_id="100999",
        product_description="WH-1000XM5 二手近新",
    )
    assert learned == {"型號": "SONY-WH1000"}
    assert unresolved == []
    assert len(llm_calls) == 1
    assert llm_calls[0][0] == "型號"
    assert llm_calls[0][4] == "input"

    saved = json.loads(rules_file.read_text(encoding="utf-8"))
    assert saved["100999"]["型號"] == "SONY-WH1000"
    assert "型號" in saved["100999"]["_precheck"]


def test_publish_blocked_toast_heals_and_precheck_skips_llm_next_round(monkeypatch, tmp_path):
    """(d) Verify publish blocked -> Toast field heal -> persisted precheck -> next run skips LLM."""
    import json
    from contextlib import contextmanager

    rules_file = tmp_path / "attribute_rules.json"
    rules_file.write_text(json.dumps({"_global": {"禁運品": "否"}}), encoding="utf-8")

    excel_file = tmp_path / "Shopee_Batch_Heal.xlsx"
    excel_file.write_bytes(b"PK\x03\x04dummy")

    ns = _load_shopee_symbols(
        "GLOBAL_ATTRIBUTE_FIELDS",
        "load_attribute_rules",
        "load_precheck_fields",
        "save_attribute_rule",
        "auto_fill_unresolved_attributes",
        "_TOAST_FIELD_PATTERNS",
        "_parse_toast_field_name",
        "_extract_toast_field_names",
        "_collect_toast_errors",
        "_click_edit_now_button",
        "_collect_field_errors",
        "GENERIC_WORDS",
        "DRAFT_LIST_EXTRACT_JS",
        "_extract_core_keywords",
        "_parse_numeric_item_id",
        "_score_draft_title_match",
        "_select_draft_targets",
        "_fetch_draft_list_items",
        "upload_excel_to_shopee",
        "_get_session_url",
    )
    ns["json"] = json
    ns["Path"] = Path
    ns["ATTRIBUTE_RULES_PATH"] = rules_file

    class _FakeSession:
        def __init__(self, tid):
            self.tid = tid
            self.url = "about:blank"

        def navigate(self, url, wait_sec=0.0):
            self.url = url

        def wait_for_ready(self, timeout=10.0):
            return True

        def get_url(self):
            return self.url

    class _FakeClient:
        def __init__(self):
            self.counter = 0

        @contextmanager
        def session_lock(self, name, timeout=60.0):
            yield

        def create_background_target(self, url, background=True):
            self.counter += 1
            return f"tid-{self.counter}"

        @contextmanager
        def connect_target(self, tid, timeout=30.0):
            yield _FakeSession(tid)

        def close_target(self, tid):
            pass

    class _Btn:
        def count(self):
            return 1

        def scroll_into_view_if_needed(self):
            pass

        def click(self):
            pass

    ns["ensure_chrome_assistant"] = lambda port=9223: _FakeClient()
    ns["_is_shopee_login_url"] = lambda u: False
    ns["_is_shopee_verification_url"] = lambda u: False
    ns["normalize_condition"] = lambda raw, title="", description="": "全新"
    ns["is_condition_field"] = lambda lbl: False
    ns["_cdp_set_file_input"] = lambda s, p, selector="", timeout=15.0: None
    ns["_cdp_wait_for_selector"] = lambda s, sel, timeout=10.0: True
    ns["_cdp_press_escape"] = lambda s: None
    ns["_dismiss_blocking_modals"] = lambda s: 0
    ns["_cleanup_shopee_cdp_targets"] = lambda: None
    ns["_locate_publish_button"] = lambda s: _Btn()
    ns["_screenshot_evidence"] = lambda s, tag, iid: None
    ns["_expand_draft_sections_and_attributes"] = lambda s: {"scrolled": 4, "attr_tab_clicked": True, "expanded_clicks": 1}
    def _fake_fill_radio(s, lbl, opt):
        if lbl == "限制級商品" and opt == "否":
            state["healed_restricted"] = True
            return True
        return False

    ns["_fill_radio_group_cdp"] = _fake_fill_radio
    ns["_match_live_product_row"] = lambda rows, expected_title="", expected_price=None, claimed_ids=None: "9900001234"

    llm_calls = []

    def _fake_llm(field_name, options, product_title, product_description="", widget="selector"):
        llm_calls.append(field_name)
        return "否"

    ns["ask_agy_attribute_decision"] = _fake_llm

    state = {"uploaded": False, "publish_attempts": 0, "healed_restricted": False}
    monkeypatch.setattr(ns["time"], "sleep", lambda s: None)

    def _fake_publish_succeeded(sess):
        state["publish_attempts"] += 1
        return state["healed_restricted"]

    ns["_is_publish_succeeded"] = _fake_publish_succeeded

    def _fake_eval(session, expr, *args, await_promise=True, timeout=15.0):
        if "eds-table__body-row" in expr and "product-row" not in expr:
            state["uploaded"] = True
            return [[excel_file.name, "1/1", "上傳成功"]]
        if "draft-product-list-table-row" in expr:
            if not state["uploaded"]:
                return []
            return [{
                "title": "測試皮革檯燈",
                "draft_url": "https://seller.shopee.tw/portal/product/unpublished/1254568231",
                "item_id": "1254568231",
            }]
        if "hasFilledTitle && hasPublishBtn" in expr:
            return True
        if ".eds-toast__content" in expr and "點名" not in expr and "eds-form-item" not in expr:
            return ['屬性 "限制級商品" 為必填欄位，請檢查並更新'] if not state["healed_restricted"] else []
        if "立即編輯" in expr:
            return True
        if "eds-form-item__explain" in expr and "forcedLabels" not in expr:
            return [{"label": "限制級商品", "error": "必填"}] if not state["healed_restricted"] else []
        if "forcedLabels" in expr:
            forced_labels = args[0] if args else []
            if "限制級商品" in forced_labels and not state["healed_restricted"]:
                return [{"label": "限制級商品", "widget": "radio", "value": "", "error": ""}]
            return []
        if "eds-radio" in expr:
            state["healed_restricted"] = True
            return ["是", "否"]
        if "product-row" in expr:
            return [{"text": "ok"}]
        return 0

    ns["_cdp_eval"] = _fake_eval
    monkeypatch.setenv("SHOPEE_SHOP_ID", "123456")

    res = ns["upload_excel_to_shopee"](
        str(excel_file),
        timeout_sec=2.0,
        expected_title=["測試皮革檯燈"],
        expected_meta=[{"title": "測試皮革檯燈", "category_id": "101392", "condition": "全新", "price": 500, "stock": 1}],
    )
    assert res["status"] == "success"
    assert res["products"][0]["is_published"] is True
    assert state["healed_restricted"] is True
    assert "限制級商品" in ns["load_precheck_fields"]("101392")

    # 下一輪進入同分類草稿：前置必檢直接命中「限制級商品」並從規則庫預填，免等 Toast 也免再呼叫 LLM
    llm_calls.clear()
    state["healed_restricted"] = False
    learned2, unresolved2 = ns["auto_fill_unresolved_attributes"](
        object(),
        "測試皮革檯燈二號",
        category_id="101392",
        condition="全新",
    )
    assert unresolved2 == []
    assert llm_calls == []
    assert state["healed_restricted"] is True


def test_import_shopee_tool_zero_syntax_warning():
    """(e) Verify compiling shopee_tool.py produces zero SyntaxWarning or DeprecationWarning."""
    import warnings

    source = SHOPEE_TOOL_PATH.read_text(encoding="utf-8")
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", SyntaxWarning)
        warnings.simplefilter("always", DeprecationWarning)
        compile(source, str(SHOPEE_TOOL_PATH), "exec")

    syntax_warnings = [w for w in caught if issubclass(w.category, (SyntaxWarning, DeprecationWarning))]
    assert syntax_warnings == [], f"Unexpected warnings: {[str(w.message) for w in syntax_warnings]}"


def test_draft_tab_created_with_background_false_and_activated(monkeypatch, tmp_path):
    """Verify draft tab uses background=False and sends Target.activateTarget before draft edit."""
    from contextlib import contextmanager

    ns = _load_shopee_symbols(
        "GENERIC_WORDS",
        "DRAFT_LIST_EXTRACT_JS",
        "_extract_core_keywords",
        "_parse_numeric_item_id",
        "_score_draft_title_match",
        "_select_draft_targets",
        "_fetch_draft_list_items",
        "upload_excel_to_shopee",
        "_get_session_url",
    )
    ns["Path"] = Path

    excel_file = tmp_path / "Shopee_Active_Draft.xlsx"
    excel_file.write_bytes(b"PK\x03\x04dummy")

    created_targets = []
    browser_cmds = []

    class _FakeSession:
        def __init__(self, tid):
            self.tid = tid
            self.url = "about:blank"

        def navigate(self, url, wait_sec=0.0):
            self.url = url

        def wait_for_ready(self, timeout=10.0):
            return True

        def get_url(self):
            return self.url

    class _FakeBrowserCDP:
        def send(self, method, params=None, timeout=5.0):
            browser_cmds.append((method, params or {}))
            return {}

    class _FakeClient:
        def __init__(self):
            self.counter = 0
            self.closed = []

        @contextmanager
        def session_lock(self, name, timeout=60.0):
            yield

        def create_background_target(self, url, background=True):
            self.counter += 1
            tid = f"tid-{self.counter}"
            created_targets.append((tid, url, background))
            return tid

        @contextmanager
        def connect_target(self, tid, timeout=30.0):
            yield _FakeSession(tid)

        @contextmanager
        def connect_browser(self, timeout=5.0):
            yield _FakeBrowserCDP()

        def close_target(self, tid):
            self.closed.append(tid)

    fake_client = _FakeClient()
    ns["ensure_chrome_assistant"] = lambda port=9223: fake_client
    ns["_is_shopee_login_url"] = lambda u: False
    ns["_is_shopee_verification_url"] = lambda u: False
    ns["normalize_condition"] = lambda raw, title="", description="": "全新"
    ns["_cdp_set_file_input"] = lambda s, p, selector="", timeout=15.0: None
    ns["_cdp_wait_for_selector"] = lambda s, sel, timeout=10.0: True
    ns["_dismiss_blocking_modals"] = lambda s: 0
    ns["_cleanup_shopee_cdp_targets"] = lambda: None
    ns["_is_publish_succeeded"] = lambda s: True
    ns["_match_live_product_row"] = lambda rows, expected_title="", expected_price=None, claimed_ids=None: "8877665544"

    class _Btn:
        def count(self):
            return 1

        def scroll_into_view_if_needed(self):
            pass

        def click(self):
            pass

    ns["_locate_publish_button"] = lambda s: _Btn()
    ns["auto_fill_unresolved_attributes"] = lambda *a, **kw: ({}, [])

    state = {"uploaded": False}

    def _fake_eval(session, expr, *args, await_promise=True, timeout=15.0):
        if "eds-table__body-row" in expr and "product-row" not in expr:
            state["uploaded"] = True
            return [[excel_file.name, "1/1", "上傳成功"]]
        if "draft-product-list-table-row" in expr:
            if not state["uploaded"]:
                return []
            return [{
                "title": "測試前景草稿商品",
                "draft_url": "https://seller.shopee.tw/portal/product/unpublished/1254569288",
                "item_id": "1254569288",
            }]
        if "hasFilledTitle && hasPublishBtn" in expr:
            return True
        if "product-row" in expr:
            return [{"text": "測試前景草稿商品\nID: 8877665544\nNT$300"}]
        return None

    ns["_cdp_eval"] = _fake_eval
    monkeypatch.setenv("SHOPEE_SHOP_ID", "123456")

    res = ns["upload_excel_to_shopee"](str(excel_file), timeout_sec=2.0, expected_title=["測試前景草稿商品"])
    assert res["status"] == "success"
    assert ("tid-1", "about:blank", True) in created_targets
    assert ("tid-2", "about:blank", False) in created_targets
    assert ("Target.activateTarget", {"targetId": "tid-2"}) in browser_cmds


def test_autofill_selector_waits_for_disabled_and_clicks_inner_eds_selector():
    """Verify selector autofill polls disabled state, targets inner .eds-selector, and re-verifies selected value."""
    ns = _load_shopee_symbols(
        "CONDITION_FIELD_SUBSTR",
        "auto_fill_unresolved_attributes",
        "is_condition_field",
        "normalize_condition",
        "safe_default_option",
    )

    ns["_cdp_wait_for_selector"] = lambda s, sel, timeout=10.0: True
    ns["_expand_draft_sections_and_attributes"] = lambda s: {}
    ns["load_precheck_fields"] = lambda category_id=None: []
    ns["load_attribute_rules"] = lambda category_id=None: {}
    ns["ask_agy_attribute_decision"] = lambda field_name, options, product_title, **kw: "否"
    ns["_cdp_press_escape"] = lambda s: None

    saved_rules = []
    ns["save_attribute_rule"] = lambda f, v, category_id=None, record_precheck=False: saved_rules.append((f, v, category_id))

    state = {
        "disabled_polls": 0,
        "opened": False,
        "selected_value": "請選擇",
        "open_expr": "",
    }

    def _fake_eval(session, expr, *args, await_promise=True, timeout=15.0):
        if "salesTab" in expr:
            return False
        if "expectedPrice, expectedStock" in expr:
            return 0
        if "wRow" in expr:
            return False
        if "蝦皮支援物流" in expr:
            return 0
        if "forcedLabels" in expr:
            if state["selected_value"] == "請選擇":
                return [{"label": "限制級商品", "widget": "selector", "value": "請選擇", "error": ""}]
            return []
        if "found: false, disabled: false" in expr:
            state["disabled_polls"] += 1
            return {"found": True, "disabled": state["disabled_polls"] < 2}
        if "dispatchEvent(new MouseEvent('mousedown'" in expr:
            state["open_expr"] = expr
            state["opened"] = True
            return True
        if "eds-popper" in expr and "AI 推薦選項" in expr:
            return ["是", "否"] if state["opened"] else []
        if "route-portal-product" in expr:
            return True
        return None

    def _fake_click_option(session, target_opt):
        if state["opened"] and target_opt == "否":
            state["selected_value"] = "否"
            return True
        return False

    ns["_cdp_eval"] = _fake_eval
    ns["_click_option_exact"] = _fake_click_option
    ns["_read_selector_value_cdp"] = lambda session, field_name: state["selected_value"]

    learned, unresolved = ns["auto_fill_unresolved_attributes"](
        object(),
        "測試書籍",
        category_id="100777",
        condition="全新",
    )

    assert state["disabled_polls"] == 2
    assert ".eds-selector:not(.disabled)" in state["open_expr"]
    assert state["open_expr"].index(".eds-selector:not(.disabled)") < state["open_expr"].index(".eds-select:not(.disabled)")
    assert learned == {"限制級商品": "否"}
    assert unresolved == []
    assert saved_rules == [("限制級商品", "否", "100777")]

    # 若點選後複檢仍為「請選擇」，不可判定成功亦不可固化規則
    saved_rules.clear()
    state["selected_value"] = "請選擇"
    state["opened"] = False
    ns["_click_option_exact"] = lambda session, target_opt: True

    learned_fail, unresolved_fail = ns["auto_fill_unresolved_attributes"](
        object(),
        "測試書籍二",
        category_id="100777",
        condition="全新",
    )
    assert learned_fail == {}
    assert len(unresolved_fail) == 1
    assert unresolved_fail[0]["label"] == "限制級商品"
    assert saved_rules == []


def test_embedded_js_syntax_gate():
    """AST-scan all standalone embedded JS arrow functions in shopee_tool.py for raw newlines in quotes and Node new Function compilation."""
    source = SHOPEE_TOOL_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(SHOPEE_TOOL_PATH))
    parent_map = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}

    arrow_re = re.compile(r"^(async\s+)?(\([^)]*\)|[a-zA-Z_$][\w$]*)\s*=>")
    # Match JS comments and string literals so apostrophes in comments or backtick templates don't false-positive.
    js_token_re = re.compile(
        r"//[^\n]*"
        r"|/\*[\s\S]*?\*/"
        r"|`(?:\\[\s\S]|[^`\\])*`"
        r"|\"(?:\\[\s\S]|[^\"\\])*\""
        r"|'(?:\\[\s\S]|[^'\\])*'"
    )

    js_snippets = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if isinstance(parent_map.get(node), ast.JoinedStr):
                continue
            stripped = node.value.lstrip()
            if arrow_re.match(stripped):
                js_snippets.append((node.lineno, node.value))

    assert len(js_snippets) >= 30, f"Expected >= 30 embedded JS arrow functions, found {len(js_snippets)}"

    # (a) Deterministic check: no single-quoted or double-quoted JS string may contain a raw newline.
    bad_quotes = []
    for lineno, code in js_snippets:
        for match in js_token_re.finditer(code):
            tok = match.group(0)
            if tok[0] in ("'", '"') and ("\n" in tok or "\r" in tok):
                bad_quotes.append((lineno, tok))
    assert not bad_quotes, f"Found unescaped newline inside quoted JS string: {bad_quotes}"

    # Verify OPTIONS_JS specifically preserves escaped \\n in JS source.
    assert any("!t.includes('\\n')" in code for _, code in js_snippets)

    # (b) If node is installed, validate every standalone JS snippet compiles via new Function.
    node_bin = shutil.which("node")
    if node_bin:
        payload = json.dumps([{"lineno": ln, "code": code} for ln, code in js_snippets])
        node_script = (
            "const fs = require('fs');"
            "const items = JSON.parse(fs.readFileSync(0, 'utf8'));"
            "const errs = [];"
            "for (const it of items) {"
            "  try { new Function('return (' + it.code + ')'); }"
            "  catch (e) { errs.push({ lineno: it.lineno, error: e.message }); }"
            "}"
            "if (errs.length) { console.error(JSON.stringify(errs)); process.exit(1); }"
        )
        proc = subprocess.run([node_bin, "-e", node_script], input=payload, capture_output=True, text=True, encoding="utf-8")
        assert proc.returncode == 0, f"Node.js JS syntax check failed: {proc.stderr.strip()}"


def test_options_js_exception_logs_to_stderr(capsys, monkeypatch):
    """Verify OPTIONS_JS evaluation errors are logged to sys.stderr instead of being silently swallowed."""
    ns = _load_shopee_symbols(
        "CONDITION_FIELD_SUBSTR",
        "auto_fill_unresolved_attributes",
        "is_condition_field",
        "normalize_condition",
        "safe_default_option",
    )
    monkeypatch.setattr(ns["time"], "sleep", lambda _s: None)
    ns["_cdp_wait_for_selector"] = lambda s, sel, timeout=10.0: True
    ns["_expand_draft_sections_and_attributes"] = lambda s: {}
    ns["load_precheck_fields"] = lambda category_id=None: []
    ns["load_attribute_rules"] = lambda category_id=None: {}
    ns["_cdp_press_escape"] = lambda s: None

    scan_calls = {"count": 0}

    def _fake_eval(session, expr, *args, await_promise=True, timeout=15.0):
        if "salesTab" in expr or "wRow" in expr or "route-portal-product" in expr:
            return False
        if "expectedPrice, expectedStock" in expr or "蝦皮支援物流" in expr:
            return 0
        if "forcedLabels" in expr:
            scan_calls["count"] += 1
            if scan_calls["count"] == 1:
                return [{"label": "限制級商品", "widget": "selector", "value": "請選擇", "error": ""}]
            return []
        if "found: false, disabled: false" in expr:
            return {"found": True, "disabled": False}
        if "dispatchEvent(new MouseEvent('mousedown'" in expr:
            return True
        if "eds-popper" in expr and "AI 推薦選項" in expr:
            raise RuntimeError("SyntaxError: Invalid or unexpected token")
        return None

    ns["_cdp_eval"] = _fake_eval

    learned, unresolved = ns["auto_fill_unresolved_attributes"](
        object(),
        "測試書籍",
        category_id="100777",
        condition="全新",
    )

    err = capsys.readouterr().err
    assert "[SelfHealing] 讀取【限制級商品】下拉選項異常: SyntaxError: Invalid or unexpected token" in err
    assert learned == {}
    assert len(unresolved) == 1
    assert unresolved[0]["label"] == "限制級商品"
