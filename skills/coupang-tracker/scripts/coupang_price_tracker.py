#!/usr/bin/env python3
"""
酷澎 (Coupang Taiwan) 價格追蹤與比價工具 (scripts/coupang_price_tracker.py)

雙軌引擎（純原生 CDP + 獨立巡檢 Profile + --use-mock-keychain）：
1. 購物車精準直取 (Cart Engine)：
   - 直接連入 https://cart.tw.coupang.com/cart
   - 100% 避開搜尋頁的 Akamai WAF 防火牆（購物車屬會員路徑，綠燈不擋）
   - 同時解析「購物車內商品」即時售價，全程背景執行不搶前景
2. 搜尋頁面廣度巡檢 (Search Query Engine)：
   - 針對未加入購物車的品項，透過首頁預熱 + 動態 traceId 執行全網比價
"""

import os
import sys
import json
import time
import re
import argparse
import urllib.parse
import urllib.request
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple

BASE_DIR = next((p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists() or (p / ".git").exists()), Path(__file__).resolve().parents[2])
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from common.venv_guard import ensure_venv
ensure_venv()

from dotenv import load_dotenv
load_dotenv(BASE_DIR / ".env", override=True)

import importlib.util
BR_PATH = BASE_DIR / "skills" / "browser-relay" / "scripts" / "browser_relay.py"
if not BR_PATH.exists():
    BR_PATH = BASE_DIR / ".agents" / "skills" / "browser-relay" / "scripts" / "browser_relay.py"
spec = importlib.util.spec_from_file_location("browser_relay", BR_PATH)
br = importlib.util.module_from_spec(spec)
spec.loader.exec_module(br)

DATA_DIR = BASE_DIR / "data"
HISTORY_FILE = DATA_DIR / "coupang_price_history.json"


def send_telegram_alert(message: str) -> bool:
    """發送 Telegram 即時通知至主人手機與手錶"""
    bot_token = os.getenv("COUPANG_TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("COUPANG_TELEGRAM_CHAT_ID") or os.getenv("TELEGRAM_CHAT_ID")
    if not bot_token or not chat_id:
        print("⚠️ 未配置 TELEGRAM_BOT_TOKEN 或 TELEGRAM_CHAT_ID，略過推播", file=sys.stderr)
        return False

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": message,
        "parse_mode": "Markdown",
        "disable_web_page_preview": False
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            return resp.status == 200
    except urllib.error.HTTPError as e:
        try:
            payload.pop("parse_mode", None)
            retry_data = json.dumps(payload).encode("utf-8")
            retry_req = urllib.request.Request(url, data=retry_data, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(retry_req, timeout=10.0) as retry_resp:
                return retry_resp.status == 200
        except Exception:
            pass
        print(f"❌ Telegram 發送失敗: {e}", file=sys.stderr)
        return False
    except Exception as e:
        print(f"❌ Telegram 發送失敗: {e}", file=sys.stderr)
        return False


class CoupangPriceTracker:
    def __init__(self):
        self.client = br.ChromeAssistantClient.for_patrol()
        self.last_login_valid: bool = True
        DATA_DIR.mkdir(parents=True, exist_ok=True)

    def fetch_cart_items(self) -> List[Dict[str, Any]]:
        """向後相容介面：取得購物車商品清單"""
        items, _ = self.fetch_cart_items_with_status()
        return items

    def fetch_cart_items_with_status(self) -> Tuple[List[Dict[str, Any]], bool]:
        """
        軌道一：從已登入的購物車取得即時商品與價格，並嚴謹回傳登入驗證狀態
        - 全程透過原生 CDP background target 執行，不搶前景視窗
        - 回傳: (parsed_items, is_logged_in)
        """
        self.client.ensure_chrome(headless=False, foreground=False)
        cart_url = "https://cart.tw.coupang.com/cart"
        is_logged_in = True
        dom_items: List[Dict[str, Any]] = []
        body_text = ""

        with self.client.session_lock("coupang_tracker:cart", timeout=30.0):
            try:
                targets = self.client.list_targets()
                target_id: Optional[str] = None
                for t in targets:
                    if t.get("type") == "page" and ("cart.tw.coupang.com" in t.get("url", "") or "cart" in t.get("url", "")):
                        target_id = t.get("id")
                        break
                if not target_id:
                    target_id = self.client.create_background_target("about:blank", background=True)

                with self.client.connect_target(target_id, timeout=30.0) as session:
                    session.navigate(cart_url, wait_sec=2.0, timeout=30.0)

                    # 自動勾選「全選」核取方塊以觸發酷澎折扣與折價券計算
                    session.evaluate("""() => {
                        const cbs = Array.from(document.querySelectorAll("input[type=checkbox]"));
                        const selectAll = cbs.find(cb => {
                            const p = cb.closest("label") || cb.parentElement;
                            return p && p.innerText.includes("全選");
                        }) || cbs[cbs.length - 1];
                        if (selectAll && !selectAll.checked) {
                            selectAll.click();
                        }
                        for (const cb of cbs) {
                            if (!cb.checked) cb.click();
                        }
                    }""")
                    time.sleep(2.5)

                    dom_items = session.evaluate("""() => {
                        const items = [];
                        const itemEls = document.querySelectorAll("div[id^='item_']");
                        for (const el of itemEls) {
                            let title = "";
                            let option = "";

                            const aEl = el.querySelector("a[href*='/products/']");
                            if (aEl) {
                                const spans = Array.from(aEl.querySelectorAll("span"));
                                if (spans.length > 0) {
                                    title = spans[0].innerText.trim();
                                    for (let k = 1; k < spans.length; k++) {
                                        const st = spans[k].innerText.trim();
                                        if (st.startsWith("選項:")) {
                                            option = st.replace("選項:", "").trim();
                                            break;
                                        }
                                    }
                                } else {
                                    title = aEl.innerText.trim();
                                }
                            }

                            if (!title) {
                                const lines = el.innerText.split("\\n").map(s => s.trim()).filter(Boolean);
                                title = lines[0] || "";
                            }

                            if (!option) {
                                const optEl = Array.from(el.querySelectorAll("div, span, p")).find(n => n.innerText && n.innerText.startsWith("選項:"));
                                if (optEl) {
                                    option = optEl.innerText.replace("選項:", "").trim();
                                }
                            }

                            if (option && title.includes(option)) {
                                title = title.replace(`選項: ${option}`, "").replace(`選項:${option}`, "").replace(option, "").trim();
                            }

                            let originalPrice = null;
                            let salePrice = null;
                            const priceArea = el.querySelector("[data-component-id='price-area']");
                            if (priceArea) {
                                const lineThroughEl = priceArea.querySelector("[class*='line-through']");
                                if (lineThroughEl) {
                                    const num = parseInt(lineThroughEl.innerText.replace(/[^0-9]/g, ""), 10);
                                    if (!isNaN(num) && num > 10) originalPrice = num;
                                }

                                const priceSpans = priceArea.querySelectorAll("span[class*='text-[20px]']");
                                for (const s of priceSpans) {
                                    if (s.closest("[class*='line-through']")) continue;
                                    if (s.closest("button") || s.closest("[data-component-id='best-ccid-nudge']")) continue;
                                    const sText = s.innerText || "";
                                    if (sText.includes("折") || sText.includes("%")) continue;
                                    const num = parseInt(sText.replace(/[^0-9]/g, ""), 10);
                                    if (!isNaN(num) && num > 10) {
                                        salePrice = num;
                                        break;
                                    }
                                }

                                if (!salePrice) {
                                    const priceBlocks = priceArea.querySelectorAll("div[translate='no']");
                                    for (const pb of priceBlocks) {
                                        if (pb.closest("[class*='line-through']") || pb.querySelector("[class*='line-through']")) continue;
                                        if (pb.closest("button") || pb.closest("[data-component-id='best-ccid-nudge']")) continue;
                                        const pbText = pb.innerText || "";
                                        if (pbText.includes("折") || pbText.includes("%") || pbText.includes("/")) continue;
                                        const num = parseInt(pbText.replace(/[^0-9]/g, ""), 10);
                                        if (!isNaN(num) && num > 10) {
                                            salePrice = num;
                                            break;
                                        }
                                    }
                                }

                                if (!salePrice) {
                                    const boldSpans = priceArea.querySelectorAll("span[class*='font-bold']");
                                    for (const s of boldSpans) {
                                        if (s.closest("[class*='line-through']")) continue;
                                        if (s.closest("button") || s.closest("[data-component-id='best-ccid-nudge']")) continue;
                                        const sText = s.innerText || "";
                                        const pText = s.parentElement ? s.parentElement.innerText : "";
                                        if (sText.includes("折") || sText.includes("%") || pText.includes("折") || pText.includes("%") || pText.includes("已套用") || pText.includes("再省") || pText.includes("滿")) {
                                            continue;
                                        }
                                        const num = parseInt(sText.replace(/[^0-9]/g, ""), 10);
                                        if (!isNaN(num) && num > 10) {
                                            salePrice = num;
                                            break;
                                        }
                                    }
                                }
                            }

                            if (salePrice) {
                                items.push({
                                    source: "cart",
                                    title: title,
                                    option: option,
                                    original_price: originalPrice || salePrice,
                                    sale_price: salePrice,
                                    url: aEl ? aEl.href : "https://cart.tw.coupang.com/cart"
                                });
                            }
                        }
                        return items;
                    }""") or []

                    body_text = session.evaluate("document.body.innerText") or ""

                    auth_check = session.evaluate("""() => {
                        const title = document.title || "";
                        const url = window.location.href || "";
                        const bodyText = document.body ? (document.body.innerText || "") : "";
                        if (title.includes("Access Denied")) return { logged_in: false, reason: "Access Denied" };
                        if (url.includes("login") || url.includes("member.tw.coupang.com")) return { logged_in: false, reason: "Login page redirected" };
                        if (bodyText.includes("登錄後，您可以查看購物車中的商品") || bodyText.includes("登入後，您可以查看購物車中的商品")) {
                            return { logged_in: false, reason: "Guest cart prompt detected" };
                        }

                        const elements = Array.from(document.querySelectorAll("a, button, span, div"));
                        const hasLogin = elements.some(el => {
                            const t = (el.innerText || "").trim();
                            return t === "登入" || t === "登錄";
                        });
                        const hasUser = elements.some(el => {
                            const t = (el.innerText || "").trim();
                            return t.includes("我的酷澎") || t.includes("登出") || t.includes("會員專區") || t.includes("訂單查詢");
                        });
                        if (hasLogin && !hasUser) {
                            return { logged_in: false, reason: "Login button detected without active user session" };
                        }
                        return { logged_in: true, reason: "OK" };
                    }""") or {"logged_in": True}
                    is_logged_in = bool(auth_check.get("logged_in", True))
                    self.last_login_valid = is_logged_in
            finally:
                try:
                    self.client.cleanup_domain_targets(("cart.tw.coupang.com", "coupang.com"))
                    self.client.gc_tabs(max_tabs=8)
                except Exception as e:
                    print(f"⚠️ [酷澎購物車] 關閉分頁警告: {e}", file=sys.stderr)

        parsed_cart = []
        if dom_items:
            for item in dom_items:
                if not any(it["title"] == item["title"] and it.get("option", "") == item.get("option", "") for it in parsed_cart):
                    parsed_cart.append(item)

        if not parsed_cart and body_text:
            cart_main = body_text.split("預計訂單金額")[0] if "預計訂單金額" in body_text else body_text
            lines = [l.strip() for l in cart_main.split("\n") if l.strip()]

            for i, line in enumerate(lines):
                if line.startswith("選項:"):
                    continue

                is_item_title = False
                option = ""
                if i + 1 < len(lines) and lines[i+1].startswith("選項:"):
                    is_item_title = True
                    option = lines[i+1].replace("選項:", "").strip()
                elif i + 1 < len(lines) and lines[i+1] == "刪除" and len(line) > 3 and not any(tag in line for tag in ["全選", "酷澎", "購物車", "免費送貨", "火箭速配", "選項:"]):
                    is_item_title = True

                if is_item_title:
                    title = line
                    prices = []
                    for j in range(i + 1, min(len(lines), i + 25)):
                        if j > i + 2 and (lines[j].startswith("選項:") or (j + 1 < len(lines) and lines[j+1].startswith("選項:"))):
                            break
                        if lines[j] in ["添加火箭速配商品", "全選", "刪除選擇"]:
                            break

                        prev_line = lines[j-1] if j > 0 else ""
                        cur_line = lines[j]
                        if any(kw in prev_line for kw in ["比加入購物車時", "加入購物車後", "再省", "滿", "已套用"]):
                            continue
                        if any(kw in cur_line for kw in ["已套用", "再省", "滿", "比加入購物車", "折"]):
                            continue

                        if cur_line == "$" and j + 1 < len(lines):
                            val_str = lines[j+1].replace(",", "")
                            if val_str.isdigit() and int(val_str) > 10:
                                prices.append(int(val_str))
                        elif cur_line.startswith("$") and not cur_line.startswith("($"):
                            val_str = cur_line.replace("$", "").replace(",", "")
                            if val_str.isdigit() and int(val_str) > 10:
                                prices.append(int(val_str))

                    if prices:
                        discounted_price = min(prices)
                        original_price = max(prices)
                        if not any(it["title"] == title and it.get("option", "") == option for it in parsed_cart):
                            parsed_cart.append({
                                "source": "cart",
                                "title": title,
                                "option": option,
                                "original_price": original_price,
                                "sale_price": discounted_price,
                                "url": "https://cart.tw.coupang.com/cart"
                            })

        if not is_logged_in:
            print("⚠️ [酷澎購物車] 偵測到登入已過期或處於訪客模式，無法同步個人購物車商品。", file=sys.stderr)

        return parsed_cart, is_logged_in

    def search_products(self, query: str, wait_seconds: float = 3.0) -> List[Dict[str, Any]]:
        """軌道二：透過原生 CDP 開啟背景搜尋頁並抓取解析商品列表"""
        self.client.ensure_chrome(headless=False, foreground=False)

        trace_id = hex(int(time.time() * 1000))[2:]
        encoded_query = urllib.parse.quote(query)
        search_url = f"https://www.tw.coupang.com/search?component=&q={encoded_query}&traceId={trace_id}&channel=user"
        raw_items: List[Dict[str, str]] = []

        with self.client.session_lock("coupang_tracker:search", timeout=30.0):
            try:
                targets = self.client.list_targets()
                target_id: Optional[str] = None
                for t in targets:
                    if t.get("type") == "page" and "coupang.com" in t.get("url", "") and "cart" not in t.get("url", ""):
                        target_id = t.get("id")
                        break
                if not target_id:
                    target_id = self.client.create_background_target("about:blank", background=True)

                with self.client.connect_target(target_id, timeout=30.0) as session:
                    try:
                        session.navigate("https://www.tw.coupang.com/", wait_sec=1.0, timeout=15.0)
                    except Exception:
                        pass

                    session.send("Page.enable")
                    session.send("Page.navigate", {"url": search_url, "referrer": "https://www.tw.coupang.com/"}, timeout=30.0)
                    session.wait_for_ready(timeout=15.0)
                    time.sleep(max(0.5, wait_seconds))

                    self.client.check_and_bypass_captcha(session)

                    raw_items = session.evaluate("""() => {
                        const links = Array.from(document.querySelectorAll('a[href*="products"]'));
                        return links.map(a => {
                            const rawText = a.innerText.replace(/\\s+/g, ' ').trim();
                            return {
                                raw_text: rawText,
                                href: a.href
                            };
                        });
                    }""") or []
            finally:
                try:
                    self.client.cleanup_domain_targets(("coupang.com",))
                    self.client.gc_tabs(max_tabs=8)
                except Exception:
                    pass

        return self._parse_items(raw_items, query)

    def _parse_items(self, raw_items: List[Dict[str, str]], query: str) -> List[Dict[str, Any]]:
        parsed = []
        seen_keys = set()

        for item in raw_items:
            text = item.get("raw_text", "")
            href = item.get("href", "")
            if not text or not href:
                continue

            if "iphone" in query.lower():
                if "iphone" not in text.lower():
                    continue
            else:
                keywords = query.split()
                if not all(k.lower() in text.lower() for k in keywords if len(k) > 1):
                    continue

            if re.search(r"iPhone-?17e", href, re.IGNORECASE) or re.search(r"\b17e\b", text, re.IGNORECASE) or "17e" in text.lower():
                model_name = "Apple iPhone 17e"
            elif re.search(r"iPhone-?16e", href, re.IGNORECASE) or re.search(r"\b16e\b", text, re.IGNORECASE) or "16e" in text.lower():
                model_name = "Apple iPhone 16e"
            elif re.search(r"iPhone-?Air", href, re.IGNORECASE) or "iphone air" in text.lower():
                model_name = "Apple iPhone Air"
            else:
                model_match = re.search(r"(Apple\s+iPhone\s+(?:1[78]\s+Pro(?:\s+Max)?|17e|16e|1[78]))(?=[^a-zA-Z0-9]|$)", text, re.IGNORECASE)
                model_name = model_match.group(1) if model_match else query

            color_match = re.search(r"(冰川藍色|勃根地紅色|銀色|黑色|沙漠色|原色鈦金屬|白色鈦金屬|黑色鈦金屬|宇宙橙色|藏藍色|白色|黑色|藍色|綠色|粉色|黃色)", text)
            color = color_match.group(1) if color_match else "標準款"

            cap_match = re.search(r"(\d+\s*(?:GB|TB|kg|g))", text, re.IGNORECASE)
            capacity = cap_match.group(1).upper().replace(" ", "") if cap_match else "未標示"

            clean_text = re.sub(r"\([^)]*100g[^)]*\)", "", text)
            all_prices_str = re.findall(r"\$([0-9,]+)", clean_text)
            all_prices = [int(p.replace(",", "")) for p in all_prices_str if int(p.replace(",", "")) > 100]

            coin_match = re.search(r"\$([0-9,]+)\s*酷澎幣", text)
            coin_reward = int(coin_match.group(1).replace(",", "")) if coin_match else 0

            item_prices = [p for p in all_prices if p != coin_reward] if coin_reward else all_prices

            original_price = 0
            sale_price = 0
            if len(item_prices) >= 2:
                original_price = max(item_prices)
                sale_price = min(item_prices)
            elif len(item_prices) == 1:
                original_price = item_prices[0]
                sale_price = item_prices[0]

            if sale_price == 0:
                continue

            disc_match = re.search(r"(\d+)%", text)
            discount_percent = int(disc_match.group(1)) if disc_match else 0
            if discount_percent == 0 and original_price > sale_price:
                discount_percent = round((1.0 - (sale_price / original_price)) * 100)

            is_low_stock = "即將售完" in text or "要買要快" in text
            clean_url = href.split("&searchId=")[0].split("?searchId=")[0]

            dedup_key = f"{model_name}_{color}_{capacity}_{sale_price}"
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)

            parsed.append({
                "model": model_name,
                "color": color,
                "capacity": capacity,
                "original_price": original_price,
                "sale_price": sale_price,
                "discount_percent": discount_percent,
                "coin_reward": coin_reward,
                "is_low_stock": is_low_stock,
                "url": clean_url,
                "scraped_at": time.strftime("%Y-%m-%d %H:%M:%S")
            })

        return parsed


def main():
    tracker = CoupangPriceTracker()
    print("🛒 測試抓取購物車品項...")
    cart_items = tracker.fetch_cart_items()
    for ci in cart_items:
        print(f"  • [{ci['source']}] {ci['title']} ({ci['option']}) -> 現價: ${ci['sale_price']}")


if __name__ == "__main__":
    main()
