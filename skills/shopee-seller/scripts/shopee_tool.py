#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Shopee Seller Batch Excel Generator & Staging Tool (shopee-seller)
專為蝦皮賣家中心「批次新增商品 (Basic Template)」打造的自動化工具。

支援「分次傳送累積暫存 (Staging Cart) ➔ 一鍵打包產出單一全新 Excel 並自動清空暫存」工作流：
1. search-category : 從內建 2,088 筆台灣蝦皮官方分類中快速檢索最佳分類 ID
2. stage-add       : 將單筆或多筆商品（含多張本機圖片自動轉直連 URL）加入當前批次暫存區
3. stage-list      : 查看目前暫存區已累積的所有待上架商品
4. stage-update    : 修改暫存區內指定序號（1-based）的商品資訊（如改價格、改標題、改數量）
5. stage-remove    : 移除暫存區內指定序號（1-based）的商品
6. stage-clear     : 手動清空暫存區
7. stage-export    : 將暫存區所有商品一次打包產出為全新的 Shopee_Batch_YYYYMMDD_HHMMSS.xlsx，並自動清空暫存區！
8. generate-batch  : 單次直接產出全新批次 Excel（不經過暫存區）
9. inspect-batch   : 檢視已產出的批次 Excel 檔案內容摘要
"""

import argparse
import base64
import datetime
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional, Union
import warnings
import urllib.parse

warnings.filterwarnings("ignore")
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

SKILL_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = next((p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists() or (p / ".git").exists()), Path(__file__).resolve().parents[2])
BROWSER_RELAY_DIR = PROJECT_ROOT / ".agents" / "skills" / "browser-relay" / "scripts"
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if str(BROWSER_RELAY_DIR) not in sys.path:
    sys.path.insert(0, str(BROWSER_RELAY_DIR))

from common.venv_guard import ensure_venv
ensure_venv()

import urllib3
import requests
from PIL import Image, ImageOps

urllib3.disable_warnings()

TEMPLATE_PATH = SKILL_DIR / "resources" / "Shopee_Template.xlsx"
CATEGORIES_PATH = SKILL_DIR / "resources" / "categories.json"
STAGING_FILE = PROJECT_ROOT / "data" / "shopee_staging_queue.json"
DEFAULT_OUTPUT_DIR = Path.home() / "Desktop"

# 預設物流設定（依主人偏好：只開 7-ELEVEN、全家、萊爾富、蝦皮店到店、蝦皮店到店-隔日到貨）
DEFAULT_SHIPPING = {
    "AF": "關閉",  # 黑貓宅急便 (channel_id.30001)
    "AG": "開啟",  # 7-ELEVEN (channel_id.30005)
    "AH": "開啟",  # 全家 (channel_id.30006)
    "AI": "開啟",  # 萊爾富 (channel_id.30007)
    "AJ": "關閉",  # 宅配通 (channel_id.30012)
    "AK": "開啟",  # 蝦皮店到店 (channel_id.30015)
    "AL": "開啟",  # 蝦皮店到店 - 隔日到貨 (channel_id.30019)
}

SHIPPING_NAME_MAP = {
    "黑貓宅急便": "AF",
    "黑貓": "AF",
    "7-ELEVEN": "AG",
    "7-11": "AG",
    "711": "AG",
    "全家": "AH",
    "萊爾富": "AI",
    "宅配通": "AJ",
    "蝦皮店到店": "AK",
    "店到店": "AK",
    "蝦皮店到店 - 隔日到貨": "AL",
    "隔日到貨": "AL",
}

# 上傳模板欄位順序 (A ~ AN)
COLUMNS_ORDER = [
    "A", "B", "C", "D", "E", "F", "G", "H", "I", "J", "K", "L", "M",
    "N", "O", "P", "Q", "R", "S", "T", "U", "V", "W", "X", "Y", "Z",
    "AA", "AB", "AC", "AD", "AE", "AF", "AG", "AH", "AI", "AJ", "AK", "AL", "AM", "AN"
]

IMAGE_COLUMNS = ["S", "T", "U", "V", "W", "X", "Y", "Z", "AA"]  # 主圖 + 圖1~8 (最多9張)


def load_categories():
    if not CATEGORIES_PATH.exists():
        return []
    with open(CATEGORIES_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def load_staging_queue() -> list:
    if not STAGING_FILE.exists():
        return []
    try:
        with open(STAGING_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []


def save_staging_queue(items: list):
    STAGING_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(STAGING_FILE, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)


def search_categories(keywords, limit=15):
    cats = load_categories()
    if not keywords:
        return cats[:limit]

    scored = []
    kw_list = []
    for kw in keywords:
        for token in re.split(r"[\s,/、]+", kw.strip()):
            if token:
                kw_list.append(token.lower())

    for c in cats:
        path_lower = c["path"].lower()
        leaf_lower = path_lower.split("/")[-1]
        score = 0
        for kw in kw_list:
            if kw == leaf_lower:
                score += 50
            elif kw in leaf_lower:
                score += 25
            elif kw in path_lower:
                score += 10
            else:
                common_chars = sum(1 for ch in kw if ch in leaf_lower)
                if len(kw) >= 2 and common_chars >= 2:
                    score += common_chars * 3
        if score > 0:
            # 避坑加權：個人賣家出清優先推薦免繁瑣特殊證號之通用收藏/周邊類別
            if any(preferred in path_lower for preferred in ["動漫周邊", "扭蛋盒玩", "收藏品", "電玩遊戲", "公仔"]):
                score += 20
            # 降權：母嬰用品玩具容易強制要求 BSMI 經濟部檢驗合格證號
            if "母嬰用品" in path_lower and "玩具" in path_lower:
                score -= 20
            scored.append((score, c))

    scored.sort(key=lambda x: (-x[0], len(x[1]["path"])))
    return [item[1] for item in scored[:limit]]


def prepare_jpeg_bytes(image_path: str, max_bytes: int = 1800 * 1024) -> bytes:
    """
    將本機圖片（含 iPhone HEIC/PNG/WebP/JPG）轉為符合蝦皮規範之 RGB JPEG (< 1.8MB)。
    """
    p = Path(image_path).expanduser().resolve()
    if not p.exists():
        raise FileNotFoundError(f"找不到圖片檔案: {p}")

    ext = p.suffix.lower()
    temp_jpg = None
    try:
        if ext in (".heic", ".heif"):
            fd, temp_jpg = tempfile.mkstemp(suffix=".jpg")
            os.close(fd)
            subprocess.run(
                ["/usr/bin/sips", "-s", "format", "jpeg", str(p), "--out", temp_jpg],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            img = Image.open(temp_jpg)
        else:
            img = Image.open(p)

        img = ImageOps.exif_transpose(img)
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            bg = Image.new("RGB", img.size, (255, 255, 255))
            rgba = img.convert("RGBA")
            bg.paste(rgba, mask=rgba.split()[3])
            img = bg
        elif img.mode != "RGB":
            img = img.convert("RGB")

        max_dim = 2048
        if max(img.size) > max_dim:
            img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)

        for quality in (90, 82, 75, 65):
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=quality, optimize=True)
            data = buf.getvalue()
            if len(data) <= max_bytes:
                return data

        img.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=75, optimize=True)
        return buf.getvalue()
    finally:
        if temp_jpg and os.path.exists(temp_jpg):
            os.remove(temp_jpg)


def _is_valid_direct_image_url(url: str) -> bool:
    """驗證回傳網址為有效公開 HTTP(S) 圖片直連。"""
    s = str(url or "").strip()
    if not (s.startswith("http://") or s.startswith("https://")):
        return False
    parsed = urllib.parse.urlparse(s)
    if not parsed.netloc:
        return False
    path_lower = parsed.path.lower()
    if path_lower.endswith((".jpg", ".jpeg", ".png", ".webp", ".gif")):
        return True
    if "/dl/" in path_lower and parsed.netloc.endswith("tmpfiles.org"):
        return True
    return False


def _normalize_tmpfiles_direct_url(page_url: str) -> str:
    """將 tmpfiles.org 頁面網址轉換為 /dl/ 直連下載路徑。"""
    s = str(page_url or "").strip()
    parsed = urllib.parse.urlparse(s)
    if parsed.netloc.endswith("tmpfiles.org") and parsed.path and not parsed.path.startswith("/dl/"):
        return urllib.parse.urlunparse(parsed._replace(path=f"/dl{parsed.path}"))
    return s


def upload_image_to_public_url(image_path_or_url: str) -> str:
    """
    若傳入已經是 http/https URL 則直接回傳；
    若是本機檔案路徑，轉檔壓縮後上傳至臨時圖床取得直連 .jpg URL。
    支援多圖床自動備援容錯：Imgur (若有 IMGUR_CLIENT_ID) -> Freeimage.host -> BeeIMG -> Tmpfiles.org (/dl/)。
    """
    s = str(image_path_or_url).strip()
    if not s:
        return ""
    if s.startswith("http://") or s.startswith("https://"):
        return s

    jpg_bytes = prepare_jpeg_bytes(s)
    ua_headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"}

    # 0. 若有設定 IMGUR_CLIENT_ID，優先使用 Imgur 官方匿名上傳（CDN 最穩定）
    imgur_cid = (os.getenv("IMGUR_CLIENT_ID") or "").strip()
    if imgur_cid:
        try:
            r = requests.post(
                "https://api.imgur.com/3/image",
                headers={"Authorization": f"Client-ID {imgur_cid}", **ua_headers},
                files={"image": ("product.jpg", io.BytesIO(jpg_bytes), "image/jpeg")},
                timeout=15,
            )
            if r.status_code == 200:
                res_json = r.json()
                img_url = str((res_json.get("data") or {}).get("link") or "").strip()
                if _is_valid_direct_image_url(img_url):
                    return img_url
        except Exception as e:
            sys.stderr.write(f"[警告] Imgur 上傳失敗，嘗試備援圖床: {e}\n")

    # 1. 第一優先：Freeimage.host（回傳 iili.io 靜態直連 .jpg 網址）
    try:
        r = requests.post(
            "https://freeimage.host/api/1/upload",
            data={
                "key": "6d207e02198a847aa98d0a2a901485a5",
                "action": "upload",
                "format": "json",
            },
            files={"source": ("product.jpg", io.BytesIO(jpg_bytes), "image/jpeg")},
            headers=ua_headers,
            timeout=15,
        )
        if r.status_code == 200:
            res_json = r.json()
            img_obj = res_json.get("image") or {}
            img_url = str(img_obj.get("url") or (img_obj.get("image") or {}).get("url") or "").strip()
            if _is_valid_direct_image_url(img_url):
                return img_url
    except Exception as e:
        sys.stderr.write(f"[警告] Freeimage.host 上傳失敗，嘗試備援圖床: {e}\n")

    # 2. 第二備援：BeeIMG（免金鑰直接回傳 .jpg 網址）
    try:
        r = requests.post(
            "https://beeimg.com/api/upload/file/json/",
            files={"file": ("product.jpg", io.BytesIO(jpg_bytes), "image/jpeg")},
            headers=ua_headers,
            timeout=15,
        )
        if r.status_code == 200:
            res_json = r.json()
            files_obj = res_json.get("files") or {}
            img_url = str(files_obj.get("url") or "").strip()
            if _is_valid_direct_image_url(img_url):
                return img_url
    except Exception as e:
        sys.stderr.write(f"[警告] BeeIMG 上傳失敗，嘗試備援圖床: {e}\n")

    # 3. 第三備援：Tmpfiles.org（自動轉換為 /dl/ 直連下載路徑）
    try:
        r = requests.post(
            "https://tmpfiles.org/api/v1/upload",
            files={"file": ("product.jpg", io.BytesIO(jpg_bytes), "image/jpeg")},
            headers=ua_headers,
            timeout=15,
        )
        if r.status_code == 200:
            res_json = r.json()
            page_url = str((res_json.get("data") or {}).get("url") or "").strip()
            direct_url = _normalize_tmpfiles_direct_url(page_url)
            if _is_valid_direct_image_url(direct_url):
                return direct_url
    except Exception as e:
        sys.stderr.write(f"[警告] Tmpfiles.org 上傳失敗: {e}\n")

    raise RuntimeError(f"所有圖床上傳皆失敗 ({image_path_or_url})")

def upload_images_parallel(images: list, max_workers: int = 4) -> list:
    """
    使用 ThreadPoolExecutor 併發上傳多張圖片至圖床，保持原始順序回傳直連 URL。
    """
    if not images:
        return []

    clean_images = [str(x).strip() for x in images if str(x).strip()]
    if not clean_images:
        return []

    if all(s.startswith("http://") or s.startswith("https://") for s in clean_images):
        return clean_images

    from concurrent.futures import ThreadPoolExecutor

    results = [None] * len(clean_images)
    workers = min(max_workers, len(clean_images))
    with ThreadPoolExecutor(max_workers=workers) as executor:
        future_to_idx = {
            executor.submit(upload_image_to_public_url, img): idx
            for idx, img in enumerate(clean_images)
        }
        for future in future_to_idx:
            idx = future_to_idx[future]
            try:
                uploaded_url = future.result()
                if not uploaded_url or not (uploaded_url.startswith("http://") or uploaded_url.startswith("https://")):
                    raise RuntimeError(f"圖床回傳非有效直連網址: {uploaded_url}")
                results[idx] = uploaded_url
            except Exception as e:
                sys.stderr.write(f"[錯誤] 圖片 {clean_images[idx]} 上傳失敗: {e}\n")
                raise RuntimeError(f"商品圖片上傳至圖床失敗，中止寫入 Excel: {clean_images[idx]} (原因: {e})")
    return results


def fetch_best_cover_images(
    query: str,
    limit: int = 2,
    save_dir: Optional[str] = None,
    min_dim: int = 400
) -> List[Dict[str, Any]]:
    """
    依據商品關鍵字自動在網路上搜尋官方或高解析度乾淨圖片（白底/正方形宣傳照），
    自動下載並轉為符合蝦皮規格之標準 RGB JPEG 儲存至本地。
    """
    out_dir = Path(save_dir or (PROJECT_ROOT / "data" / "downloaded_images")).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r'[^a-zA-Z0-9_\u4e00-\u9fa5]+', '_', query).strip('_')[:25]
    search_url = f"https://www.bing.com/images/search?q={urllib.parse.quote(query)}&form=HDRSC2&first=1"
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept-Language": "zh-TW,zh;q=0.9,ja;q=0.8,en;q=0.7"
    }
    try:
        r = requests.get(search_url, headers=headers, timeout=10)
        murls = re.findall(r'murl&quot;:&quot;(https?://[^&]+)&quot;', r.text)
        if not murls:
            murls = re.findall(r'\"murl\":\"(https?://[^\"]+)\"', r.text)
    except Exception as e:
        sys.stderr.write(f"[警告] 首圖搜尋連線失敗: {e}\n")
        return []

    results = []
    seen = set()
    for u in murls[:15]:
        if u in seen:
            continue
        seen.add(u)
        try:
            resp = requests.get(u, headers={"User-Agent": "Mozilla/5.0"}, timeout=6)
            if resp.status_code == 200 and len(resp.content) > 10000:
                img = Image.open(io.BytesIO(resp.content))
                img = ImageOps.exif_transpose(img)
                w, h = img.size
                ratio = max(w, h) / min(w, h)
                if w >= min_dim and h >= min_dim and ratio <= 1.8:
                    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                        bg = Image.new("RGB", img.size, (255, 255, 255))
                        rgba = img.convert("RGBA")
                        bg.paste(rgba, mask=rgba.split()[3])
                        img = bg
                    elif img.mode != "RGB":
                        img = img.convert("RGB")

                    fname = f"cover_{slug}_{len(results)+1}.jpg"
                    fpath = out_dir / fname
                    img.save(str(fpath), format="JPEG", quality=90, optimize=True)
                    domain = urllib.parse.urlparse(u).netloc
                    results.append({
                        "path": str(fpath),
                        "source_url": u,
                        "domain": domain,
                        "width": w,
                        "height": h,
                        "ratio": round(ratio, 2)
                    })
                    if len(results) >= limit:
                        break
        except Exception:
            continue
    return results


CONDITION_NEW_VALUES = {"全新", "new", "brand new", "unused", "未使用", "未拆封", "全新未拆", "全新現貨"}
CONDITION_USED_VALUES = {"二手", "used", "secondhand", "second-hand", "中古", "出清", "近新", "近全新"}

# 商品狀況 radio 欄位名（模糊匹配）：命中即走 condition 強制分支，絕不經 LLM/規則庫臆測
CONDITION_FIELD_SUBSTR = ("商品狀況", "商品新舊", "新舊", "新旧", "狀況", "condition")

# 標題/描述中的二手語意訊號：命中任一即判定二手（9成新、展示品、僅拆封皆算二手；「未拆封」排除在外）
USED_SEMANTIC_RE = re.compile(
    r"二手|中古|出清|個人收藏|用過|使用過|近新|近全新|9成|9\.5成|95成|僅拆|已拆|(?<!未)拆封|(?<!未)拆過|展示品|盒損|微瑕|使用痕跡",
    re.IGNORECASE,
)

def normalize_condition(raw: object, title: str = "", description: str = "") -> str:
    """正規化商品新舊狀態，一律回傳『全新』或『二手』。語意優先於預設值。"""
    s = str(raw or "").strip().lower()
    if s in CONDITION_NEW_VALUES or "全新" in s:
        # 明確標全新仍需防呆：標題/描述出現二手語意時以語意為準
        hay = f"{title} {description}"
        if USED_SEMANTIC_RE.search(hay):
            return "二手"
        return "全新"
    if s in CONDITION_USED_VALUES or any(k in s for k in ("二手", "used", "中古", "出清")):
        return "二手"
    # 未指定或模糊值 → 從標題+描述語意推斷
    hay = f"{title} {description}"
    if USED_SEMANTIC_RE.search(hay):
        return "二手"
    return "全新"

def is_condition_field(field_name: str) -> bool:
    """是否為商品新舊狀態欄位（商品狀況/新舊 radio）。"""
    return any(k in str(field_name or "") for k in CONDITION_FIELD_SUBSTR)

def normalize_and_prepare_item(item: dict, upload_images: bool = True) -> dict:
    """
    正規化單筆商品結構，並可選在加入暫存時直接把本機圖片上傳為公開 URL。
    """
    norm = dict(item)
    cat_id = str(norm.get("category_id", "") or "").strip()
    if cat_id and "-" in cat_id:
        cat_id = cat_id.split("-", 1)[0].strip()
    norm["category_id"] = cat_id

    title = str(norm.get("title", "") or "").strip()
    if not title:
        raise ValueError("商品缺少必填的『title (商品名稱)』")
    if len(title) > 60:
        title = title[:60]
    norm["title"] = title

    description = str(norm.get("description", "") or "").strip()
    if not description:
        raise ValueError(f"商品『{title}』缺少必填的『description (商品描述)』")
    if len(description) > 3000:
        description = description[:3000]
    norm["description"] = description

    raw_images = norm.get("images", []) or []
    if isinstance(raw_images, str):
        raw_images = [raw_images]

    local_images = []
    for img_entry in raw_images[:9]:
        s = str(img_entry).strip()
        if s:
            local_images.append(s)

    if upload_images and local_images:
        uploaded_urls = upload_images_parallel(local_images)
    else:
        uploaded_urls = list(local_images)

    norm["local_images"] = local_images
    norm["images"] = uploaded_urls

    variations = norm.get("variations")
    if variations and isinstance(variations, list) and len(variations) > 0:
        norm_vars = []
        for var in variations:
            v_copy = dict(var)
            v_copy["price"] = int(float(v_copy.get("price", norm.get("price", 0))))
            v_copy["stock"] = int(float(v_copy.get("stock", norm.get("stock", 1))))
            if v_copy["price"] <= 0:
                raise ValueError(f"商品『{title}』規格價格必須大於 0")
            if v_copy.get("image") and upload_images:
                v_copy["image"] = upload_image_to_public_url(v_copy["image"])
            norm_vars.append(v_copy)
        norm["variations"] = norm_vars
    else:
        price = int(float(norm.get("price", 0)))
        stock = int(float(norm.get("stock", 1)))
        if price <= 0:
            raise ValueError(f"商品『{title}』價格 (price) 必須為大於 0 的整數")
        norm["price"] = price
        norm["stock"] = stock
    norm["weight"] = str(norm.get("weight", "0.5") or "0.5").strip()
    norm["condition"] = normalize_condition(norm.get("condition", ""), title=title, description=description)
    norm["staged_at"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    return norm


def format_staging_summary(queue: list) -> dict:
    cats_map = {c["id"]: c for c in load_categories()}
    items_view = []
    for i, item in enumerate(queue, start=1):
        cat_id = item.get("category_id", "")
        cat_info = cats_map.get(cat_id)
        items_view.append({
            "index": i,
            "title": item.get("title", ""),
            "category_id": cat_id,
            "category_path": cat_info["path"] if cat_info else "",
            "price": item.get("price") if not item.get("variations") else [v.get("price") for v in item["variations"]],
            "stock": item.get("stock") if not item.get("variations") else [v.get("stock") for v in item["variations"]],
            "image_count": len(item.get("images", [])),
            "images": item.get("images", []),
            "staged_at": item.get("staged_at", ""),
        })
    return {
        "staged_count": len(queue),
        "staging_file": str(STAGING_FILE),
        "items": items_view,
    }


def build_excel_rows_from_items(items: list, upload_images: bool = True) -> list:
    """
    將高階商品清單轉換為『上傳模板』的資料列字典 (List[Tuple[item, row_dict, cat_info]])。
    支援單規格與多規格商品。
    """
    excel_rows = []
    cats_map = {c["id"]: c for c in load_categories()}

    for idx, raw_item in enumerate(items, start=1):
        item = normalize_and_prepare_item(raw_item, upload_images=upload_images)
        cat_id = item["category_id"]
        title = item["title"]
        description = item["description"]

        min_qty = str(item.get("min_qty", "") or "").strip()
        parent_sku = str(item.get("parent_sku", "") or "").strip()
        dangerous = str(item.get("dangerous_goods", "No") or "No").strip()
        if dangerous not in ("Yes", "No"):
            dangerous = "No"

        weight = item.get("weight", "0.5")
        length = str(item.get("length", "") or "").strip()
        width = str(item.get("width", "") or "").strip()
        height = str(item.get("height", "") or "").strip()
        dts = str(item.get("dts", "") or "").strip()
        gtin = str(item.get("gtin", "") or "").strip()
        image_urls = item.get("images", [])

        shipping_cfg = dict(DEFAULT_SHIPPING)
        custom_shipping = item.get("shipping")
        if isinstance(custom_shipping, dict):
            for k, v in custom_shipping.items():
                col_key = SHIPPING_NAME_MAP.get(k, k)
                if col_key in shipping_cfg:
                    shipping_cfg[col_key] = "開啟" if v in (True, "開啟", "open", "on", 1, "1") else "關閉"

        base_row = {
            "A": cat_id,
            "B": title,
            "C": description,
            "D": min_qty,
            "E": parent_sku,
            "F": dangerous,
            "R": gtin,
            "AB": weight,
            "AC": length,
            "AD": width,
            "AE": height,
            "AF": shipping_cfg["AF"],
            "AG": shipping_cfg["AG"],
            "AH": shipping_cfg["AH"],
            "AI": shipping_cfg["AI"],
            "AJ": shipping_cfg["AJ"],
            "AK": shipping_cfg["AK"],
            "AL": shipping_cfg["AL"],
            "AM": dts,
        }

        for img_i, img_url in enumerate(image_urls[:9]):
            if img_i < len(IMAGE_COLUMNS) and img_url and (str(img_url).startswith("http://") or str(img_url).startswith("https://")):
                base_row[IMAGE_COLUMNS[img_i]] = img_url

        variations = item.get("variations")
        if variations and isinstance(variations, list) and len(variations) > 0:
            var_group_id = str(item.get("variation_group_id") or f"VAR_{idx:03d}")
            for v_idx, var in enumerate(variations, start=1):
                row_data = dict(base_row)
                row_data["G"] = var_group_id
                row_data["H"] = str(var.get("name1", "規格") or "規格").strip()[:14]
                row_data["I"] = str(var.get("option1", f"選項{v_idx}") or f"選項{v_idx}").strip()[:20]
                if var.get("image"):
                    row_data["J"] = str(var["image"])
                if var.get("name2"):
                    row_data["K"] = str(var.get("name2")).strip()[:14]
                    row_data["L"] = str(var.get("option2", "")).strip()[:20]
                row_data["M"] = str(var["price"])
                row_data["N"] = str(var["stock"])
                if var.get("sku"):
                    row_data["O"] = str(var["sku"]).strip()
                excel_rows.append((item, row_data, cats_map.get(cat_id)))
        else:
            row_data = dict(base_row)
            row_data["M"] = str(item["price"])
            row_data["N"] = str(item["stock"])
            if item.get("sku"):
                row_data["O"] = str(item["sku"]).strip()
            excel_rows.append((item, row_data, cats_map.get(cat_id)))

    return excel_rows


def write_rows_to_new_batch_excel(excel_rows: list, output_path: Path) -> Path:
    """
    以官方 Shopee_Template.xlsx 為母本，在『上傳模板 (xl/worksheets/sheet2.xml)』
    從第 7 列 (Row 7) 開始寫入商品資料，並輸出為全新的 .xlsx 檔案。
    """
    if not TEMPLATE_PATH.exists():
        raise FileNotFoundError(f"找不到蝦皮官方範本母檔: {TEMPLATE_PATH}")

    output_path = output_path.expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    if output_path.exists():
        stem = output_path.stem
        suffix = output_path.suffix
        ts = datetime.datetime.now().strftime("%H%M%S")
        output_path = output_path.parent / f"{stem}_{ts}{suffix}"

    with zipfile.ZipFile(TEMPLATE_PATH, "r") as zin:
        ss_raw = zin.read("xl/sharedStrings.xml").decode("utf-8")
        s2_raw = zin.read("xl/worksheets/sheet2.xml").decode("utf-8")

        ns = {"main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        ss_xml = ET.fromstring(ss_raw.encode("utf-8"))
        existing_si_count = len(ss_xml.findall(".//main:si", ns))

        new_si_xml_chunks = []
        next_si_index = existing_si_count

        def add_shared_string(val: str) -> int:
            nonlocal next_si_index
            idx = next_si_index
            next_si_index += 1
            escaped = xml_escape(val)
            if val.startswith(" ") or val.endswith(" ") or "\n" in val:
                new_si_xml_chunks.append(f'<si><t xml:space="preserve">{escaped}</t></si>')
            else:
                new_si_xml_chunks.append(f"<si><t>{escaped}</t></si>")
            return idx

        row_xml_chunks = []
        for offset, (_, row_dict, _) in enumerate(excel_rows):
            r_num = 7 + offset
            cell_chunks = []
            for col in COLUMNS_ORDER:
                val = row_dict.get(col, "")
                if val is not None and str(val) != "":
                    s_idx = add_shared_string(str(val))
                    cell_chunks.append(f'<c r="{col}{r_num}" t="s"><v>{s_idx}</v></c>')
            row_xml = f'<row customHeight="true" ht="40" r="{r_num}">{"".join(cell_chunks)}</row>'
            row_xml_chunks.append(row_xml)

        if new_si_xml_chunks:
            ss_updated = re.sub(
                r'count="\d+"\s+uniqueCount="\d+"',
                f'count="{next_si_index}" uniqueCount="{next_si_index}"',
                ss_raw,
                count=1,
            )
            ss_updated = ss_updated.replace("</sst>", "".join(new_si_xml_chunks) + "</sst>")
        else:
            ss_updated = ss_raw

        s2_updated = s2_raw.replace("</sheetData>", "".join(row_xml_chunks) + "</sheetData>", 1)

        with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                if item.filename == "xl/sharedStrings.xml":
                    zout.writestr(item, ss_updated.encode("utf-8"))
                elif item.filename == "xl/worksheets/sheet2.xml":
                    zout.writestr(item, s2_updated.encode("utf-8"))
                else:
                    zout.writestr(item, zin.read(item.filename))

    return output_path


def export_items_to_excel(items: list, output_arg: str = None, upload_images: bool = True) -> dict:
    excel_rows = build_excel_rows_from_items(items, upload_images=upload_images)
    if output_arg:
        out_path = Path(output_arg)
    else:
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = DEFAULT_OUTPUT_DIR / f"Shopee_Batch_{ts}.xlsx"

    final_path = write_rows_to_new_batch_excel(excel_rows, out_path)

    summary = []
    for idx, (orig_item, row_dict, cat_info) in enumerate(excel_rows, start=7):
        imgs = [row_dict[c] for c in IMAGE_COLUMNS if row_dict.get(c)]
        summary.append({
            "excel_row": idx,
            "category_id": row_dict.get("A", ""),
            "category_path": cat_info["path"] if cat_info else "",
            "title": row_dict.get("B", ""),
            "price": row_dict.get("M", ""),
            "stock": row_dict.get("N", ""),
            "image_count": len(imgs),
            "cover_image": row_dict.get("S", ""),
            "all_images": imgs,
            "shipping_enabled": [
                name for name, col in [
                    ("7-ELEVEN", "AG"), ("全家", "AH"), ("萊爾富", "AI"),
                    ("蝦皮店到店", "AK"), ("蝦皮店到店-隔日到貨", "AL"),
                    ("黑貓宅急便", "AF"), ("宅配通", "AJ")
                ] if row_dict.get(col) == "開啟"
            ]
        })

    return {
        "status": "success",
        "output_file": str(final_path),
        "total_rows": len(excel_rows),
        "items": summary
    }


ATTRIBUTE_RULES_PATH = SKILL_DIR / "resources" / "attribute_rules.json"

GLOBAL_ATTRIBUTE_FIELDS = {
    "限制級商品", "限制級", "禁運品", "禁運", "是否有BSMI字號", "BSMI字號", "保固期限"
}


def load_attribute_rules(category_id: Optional[str] = None) -> dict:
    """
    載入商品屬性預設值字典（支援全域與特定分類命名空間）。
    優先載入 _global 通用規則，若有指定 category_id 則以該分類專屬規則覆蓋/擴充。
    """
    raw_rules = {}
    if ATTRIBUTE_RULES_PATH.exists():
        try:
            with open(ATTRIBUTE_RULES_PATH, "r", encoding="utf-8") as f:
                raw_rules = json.load(f)
        except Exception:
            pass

    merged = {
        "限制級商品": "否",
        "禁運品": "否",
        "是否有BSMI字號": "否",
        "保固期限": "無保固"
    }

    if "_global" in raw_rules and isinstance(raw_rules["_global"], dict):
        merged.update(raw_rules["_global"])
    else:
        # 相容舊版扁平格式
        for k, v in raw_rules.items():
            if isinstance(v, str):
                merged[k] = v

    if category_id:
        cat_str = str(category_id)
        if cat_str in raw_rules and isinstance(raw_rules[cat_str], dict):
            for k, v in raw_rules[cat_str].items():
                if not k.startswith("_") and isinstance(v, str):
                    merged[k] = v

    return merged


def load_precheck_fields(category_id: Optional[str] = None) -> List[str]:
    """讀取全域與指定分類的固定前置必檢欄位清單（自愈成功後自動內化）。"""
    raw_rules = {}
    if ATTRIBUTE_RULES_PATH.exists():
        try:
            with open(ATTRIBUTE_RULES_PATH, "r", encoding="utf-8") as f:
                raw_rules = json.load(f)
        except Exception as e:
            sys.stderr.write(f"[SelfHealing] 讀取前置必檢清單失敗: {e}\n")

    fields: List[str] = []
    seen: set = set()
    scopes = [raw_rules.get("_global")]
    if category_id:
        scopes.append(raw_rules.get(str(category_id)))
    for scope in scopes:
        if isinstance(scope, dict) and isinstance(scope.get("_precheck"), list):
            for item in scope["_precheck"]:
                name = str(item or "").strip()
                if name and name not in seen:
                    seen.add(name)
                    fields.append(name)
    return fields


def save_attribute_rule(
    field_name: str,
    chosen_option: str,
    category_id: Optional[str] = None,
    record_precheck: bool = True,
):
    """
    將新學習到的屬性規則寫回 attribute_rules.json 固化技能。
    全域欄位寫入 _global，分類特定欄位寫入對應的 category_id 命名空間，徹底杜絕跨分類錯套。
    同時可將欄位名記錄至該分類（或全域）之 _precheck 固定前置必檢清單。
    """
    raw_rules = {}
    if ATTRIBUTE_RULES_PATH.exists():
        try:
            with open(ATTRIBUTE_RULES_PATH, "r", encoding="utf-8") as f:
                raw_rules = json.load(f)
        except Exception as e:
            sys.stderr.write(f"[SelfHealing] 讀取既有 attribute_rules.json 失敗: {e}\n")

    if "_global" not in raw_rules or not isinstance(raw_rules["_global"], dict):
        raw_rules["_global"] = {
            "限制級商品": "否",
            "禁運品": "否",
            "是否有BSMI字號": "否",
            "保固期限": "無保固"
        }

    is_global = any(g in field_name for g in GLOBAL_ATTRIBUTE_FIELDS)
    if is_global or not category_id:
        raw_rules["_global"][field_name] = chosen_option
    else:
        cat_str = str(category_id)
        if cat_str not in raw_rules or not isinstance(raw_rules[cat_str], dict):
            raw_rules[cat_str] = {}
        raw_rules[cat_str][field_name] = chosen_option

    if record_precheck and field_name:
        if category_id:
            cat_str = str(category_id)
            if cat_str not in raw_rules or not isinstance(raw_rules[cat_str], dict):
                raw_rules[cat_str] = {}
            precheck = raw_rules[cat_str].setdefault("_precheck", [])
            if isinstance(precheck, list) and field_name not in precheck:
                precheck.append(field_name)
        else:
            precheck = raw_rules["_global"].setdefault("_precheck", [])
            if isinstance(precheck, list) and field_name not in precheck:
                precheck.append(field_name)

    try:
        with open(ATTRIBUTE_RULES_PATH, "w", encoding="utf-8") as f:
            json.dump(raw_rules, f, ensure_ascii=False, indent=2)
        sys.stderr.write(f"[SelfHealing] 成功將【{field_name}: {chosen_option}】固化至分類 {category_id or '_global'}（前置必檢: {record_precheck}）\n")
    except Exception as e:
        sys.stderr.write(f"[SelfHealing] 儲存 attribute_rules.json 失敗: {e}\n")


def _ensure_project_sys_path() -> None:
    proj = str(PROJECT_ROOT)
    if proj not in sys.path:
        sys.path.insert(0, proj)
RISKY_OPTION_SUBSTR = ("新增選項", "自填選項", "AI 推薦", "載入中...", "請選擇")

def safe_default_option(options: list) -> str:
    """不呼叫 LLM 時的安全後備：排除會彈窗/高風險選項，偏好『其他/否/無』類通用值。"""
    cands = [o for o in options if not any(r in o for r in RISKY_OPTION_SUBSTR)]
    pool = cands or list(options)
    for prefer in ("其他", "否", "無", "一般", "通用", "不適用", "非應施檢驗", "非醫療"):
        for o in pool:
            if prefer in o:
                return o
    return pool[0] if pool else "否"

def ask_agy_attribute_decision(
    field_name: str,
    options: list,
    product_title: str,
    product_description: str = "",
    widget: str = "selector",
) -> str:
    """
    未知必填欄位 → 本機無狀態 LLM 決策。
    - selector/radio：選項編號化後回傳索引，完全避開文字模糊匹配。
    - input（文字/數字輸入框）：依商品標題與描述產出簡短合規填入值。
    任何異常一律走安全後備值，絕不回傳『新增選項』這類會彈窗的值。
    """
    if widget == "input":
        desc_snippet = (product_description or "").strip()[:300]
        prompt = (
            f"你正在協助在蝦皮賣家中心上架二手出清/個人收藏商品。\n"
            f"【商品名稱】：{product_title}\n"
            f"【商品描述】：{desc_snippet or '無'}\n"
            f"【必填輸入框欄位】：{field_name}\n\n"
            f"請根據商品資訊給出一個簡短、合規且可直接填入該欄位的單一值（例如數量填純數字、品牌/材質/規格填簡短文字；若無特定值可填「無」或「其他」）。\n"
            f"請只回傳要填入的文字本身（勿加引號、勿加說明、限 30 字以內）。"
        )
        try:
            _ensure_project_sys_path()
            from common.stateless_llm import run_stateless
            stdout_text = run_stateless(prompt, tier="fast", timeout=25)
            if stdout_text:
                val = stdout_text.strip().splitlines()[0].strip().strip('"').strip("'").strip("「」")
                if val:
                    return val[:60]
        except Exception as e:
            sys.stderr.write(f"[SelfHealing] 無狀態 LLM 輸入框決策執行失敗 ({field_name}): {e}\n")
        if any(k in field_name for k in ("數量", "件數", "入數", "頁數", "重量", "長度", "寬度", "高度", "容量", "年份")):
            return "1"
        return "無"

    clean_options = [
        str(o).strip() for o in options
        if str(o).strip() and str(o).strip() not in ["請選擇", "載入中...", "AI 推薦選項", "自填選項"]
    ]
    if not clean_options:
        return "否"

    numbered = "\n".join(f"{i+1}. {opt}" for i, opt in enumerate(clean_options))
    prompt = (
        f"你正在協助在蝦皮賣家中心上架二手出清/個人收藏商品。\n"
        f"【商品名稱】：{product_title}\n"
        f"【未知的必填欄位】：{field_name}\n"
        f"【候選選項】：\n{numbered}\n\n"
        f"以個人賣家出清且符合法規、能最快順利通過上架為原則。\n"
        f"防呆策略：優先規避高風險法規驗證盾（如選非應施檢驗器材可避開BSMI強制字號、避免醫療器材）；"
        f"偏好『其他/通用/否』類最寬鬆的選項；絕不選『新增選項』類會彈出視窗的值。\n"
        f"請只回傳你選中的選項編號（一個阿拉伯數字），不要回傳任何其他文字。"
    )

    try:
        _ensure_project_sys_path()
        from common.stateless_llm import run_stateless
        stdout_text = run_stateless(prompt, tier="fast", timeout=25)
        if stdout_text:
            raw = stdout_text.strip().replace('"', '').replace("'", "")
            m = re.search(r"\d+", raw)
            if m:
                idx = int(m.group(0)) - 1
                if 0 <= idx < len(clean_options):
                    return clean_options[idx]
            for opt in clean_options:
                if raw == opt:
                    return opt
            for opt in clean_options:
                if raw and (raw in opt or opt in raw):
                    return opt
    except Exception as e:
        sys.stderr.write(f"[SelfHealing] 無狀態 LLM 決策執行失敗: {e}\n")
    return safe_default_option(clean_options)


def _cdp_eval(session, expression: str, *args, await_promise: bool = True, timeout: float = 15.0):
    """原生 CDPSession 統一求值封裝：支援無參數表達式、無參數箭頭函式/IIFE 與帶參數函式呼叫。"""
    expr = (expression or "").strip()
    if args:
        return session.call_function(expr, *args, await_promise=await_promise, timeout=timeout)
    if re.match(r"^(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][A-Za-z0-9_$]*)\s*=>", expr) or re.match(r"^(?:async\s+)?function\b", expr):
        expr = f"({expr})()"
    return session.evaluate(expr, await_promise=await_promise, timeout=timeout)


def _cdp_press_escape(session) -> None:
    try:
        session.press_key("Escape")
    except Exception:
        pass


def _cdp_wait_for_selector(session, selector: str, timeout: float = 10.0, poll: float = 0.25) -> bool:
    js = f"() => Boolean(document.querySelector({json.dumps(selector)}))"
    return bool(session.wait_for_function(js, timeout=timeout, poll=poll))


def _cdp_set_file_input(session, file_path: str, selector: str = 'input[type="file"]', timeout: float = 15.0) -> None:
    """透過原生 CDP DOM.getDocument / DOM.querySelector / DOM.setFileInputFiles 設定檔案輸入框並派發 input/change 事件。"""
    if not _cdp_wait_for_selector(session, selector, timeout=timeout):
        raise RuntimeError(f"找不到檔案上傳節點: {selector}")
    session.send("DOM.enable", timeout=5.0)
    doc = session.send("DOM.getDocument", {"depth": -1, "pierce": True}, timeout=10.0)
    root_id = (doc.get("root") or {}).get("nodeId")
    if not root_id:
        raise RuntimeError("CDP DOM.getDocument 未回傳有效 root nodeId")
    q = session.send("DOM.querySelector", {"nodeId": root_id, "selector": selector}, timeout=8.0)
    node_id = q.get("nodeId") or 0
    if not node_id:
        raise RuntimeError(f"CDP DOM.querySelector 找不到節點: {selector}")
    session.send("DOM.setFileInputFiles", {"nodeId": node_id, "files": [str(file_path)]}, timeout=10.0)
    try:
        _cdp_eval(
            session,
            """(sel) => {
                const inp = document.querySelector(sel);
                if (!inp) return false;
                inp.dispatchEvent(new Event('input', { bubbles: true }));
                inp.dispatchEvent(new Event('change', { bubbles: true }));
                return true;
            }""",
            selector,
            await_promise=False,
            timeout=4.0,
        )
    except Exception:
        pass

def _read_selector_value_cdp(session, label_text: str) -> str:
    """原生 CDP 讀取指定表單列目前下拉選單顯示文字（支援舊版 .eds-selector 與新版 .attribute-container / .product-attribute-item-*）。"""
    try:
        return str(_cdp_eval(
            session,
            r"""(targetLabel) => {
                const containers = Array.from(document.querySelectorAll(
                    '.edit-row, .eds-form-item, .product-edit-form-item, .product-attribute-item, [class*="product-attribute-item"]'
                ));
                const norm = (s) => (s || '').replace(/\*/g, '').trim().split('\n')[0].trim();
                let row = containers.find(c => {
                    const lab = c.querySelector('label, .item-title-text, .eds-form-item__label, .edit-label, .edit-title, [class*="attribute-item-label"], [class*="label"]');
                    return lab && norm(lab.innerText) === targetLabel;
                });
                if (!row) {
                    row = containers.find(c => {
                        const lab = c.querySelector('label, .item-title-text, .eds-form-item__label, .edit-label, .edit-title, [class*="attribute-item-label"]');
                        return lab && norm(lab.innerText).includes(targetLabel);
                    });
                }
                if (!row) return '';
                const sel = row.querySelector('.eds-selector') || row.querySelector('.eds-select, [class*="selector"], [role="combobox"]');
                if (sel) {
                    const inp = sel.querySelector('input');
                    if (inp && inp.value && inp.value.trim()) return inp.value.trim();
                    return (sel.innerText || '').trim();
                }
                return '';
            }""",
            label_text,
            await_promise=False,
            timeout=6.0,
        ) or "").strip()
    except Exception:
        return ""


def _click_option_exact(draft_session, target_option: str) -> bool:
    """原生 CDP 精確文字優先、包含匹配降級的下拉選項點擊（相容新版 popover / dropdown DOM）。"""
    try:
        return bool(_cdp_eval(
            draft_session,
            """(optText) => {
                const isVisible = (el) => {
                    if (!el) return false;
                    const st = window.getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                };
                const poppers = Array.from(document.querySelectorAll(
                    '.eds-popper, .eds-select-dropdown, .eds-dropdown-menu, [class*="attribute-dropdown"], [class*="popper"]'
                )).filter(isVisible);
                const scopes = poppers.length ? poppers : [document.querySelector('.eds-popper-container') || document.body];
                const itemSel = '.eds-option, .eds-dropdown-menu-item, .eds-select-option, [role="option"], [class*="option-item"], li';
                const all = [];
                for (const sc of scopes) {
                    for (const el of Array.from(sc.querySelectorAll(itemSel))) {
                        if (isVisible(el)) all.push(el);
                    }
                }
                let target = all.find(el => (el.innerText || '').trim() === optText);
                if (!target) {
                    target = all.find(el => {
                        const t = (el.innerText || '').trim();
                        return t && t.length < 60 && (t.includes(optText) || optText.includes(t));
                    });
                }
                if (target) {
                    target.scrollIntoView({ block: 'center', inline: 'nearest' });
                    target.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
                    target.click();
                    return true;
                }
                return false;
            }""",
            target_option,
            await_promise=False,
            timeout=8.0,
        ))
    except Exception:
        return False


def _fill_radio_group_cdp(draft_session, label_text: str, target_option: str) -> bool:
    """原生 CDP 處理 radio/checkbox 型必填：按表單列 label 與選項文字精確勾選。"""
    try:
        return bool(_cdp_eval(
            draft_session,
            r"""(rowLabel, optText) => {
                const norm = (s) => (s || '').replace(/\*/g, '').trim().split('\n')[0].trim();
                const containers = Array.from(document.querySelectorAll(
                    '.edit-row, .eds-form-item, .product-edit-form-item, .product-attribute-item, [class*="product-attribute-item"]'
                ));
                let row = containers.find(c => {
                    const lab = c.querySelector('label, .item-title-text, .eds-form-item__label, .edit-label, .edit-title, [class*="attribute-item-label"]');
                    return lab && norm(lab.innerText) === rowLabel;
                });
                if (!row) {
                    row = containers.find(c => {
                        const lab = c.querySelector('label, .item-title-text, .eds-form-item__label, .edit-label, .edit-title, [class*="attribute-item-label"]');
                        return lab && norm(lab.innerText).includes(rowLabel);
                    });
                }
                if (!row) return false;
                const labels = Array.from(row.querySelectorAll('label, .eds-radio, .eds-checkbox, [role="radio"], [role="checkbox"]'));
                let target = labels.find(l => (l.innerText || '').trim() === optText);
                if (!target && optText) {
                    target = labels.find(l => (l.innerText || '').trim().includes(optText));
                }
                if (!target) return false;
                const inp = target.querySelector("input[type='radio'], input[type='checkbox']") || (target.tagName === 'INPUT' ? target : null);
                if (inp) {
                    if (!inp.checked) {
                        inp.click();
                    }
                    if (!inp.checked) {
                        inp.checked = true;
                        inp.dispatchEvent(new Event('change', { bubbles: true }));
                    }
                    return true;
                }
                target.click();
                return true;
            }""",
            label_text,
            target_option,
            await_promise=False,
            timeout=8.0,
        ))
    except Exception:
        return False


def _locate_publish_button(draft_page):
    """
    原生 CDP 定位草稿頁底部可見的主『上架』按鈕，排除隱藏的『上架並綁定』outline 按鈕。
    同時支援直接對物件呼叫 .click()（若為 _PublishButtonHandle）或測試用 fake locator。
    """
    # 若為單元測試傳入之 fake locator（具備 .locator 方法），保留相容邏輯
    if hasattr(draft_page, "locator") and not hasattr(draft_page, "evaluate"):
        exact_re = re.compile(r"^\s*(儲存並)?上架\s*$")
        primary_solid = draft_page.locator(
            "button.eds-button--xl-large:not(.eds-button--outline):visible, "
            "button.eds-button--primary:not(.eds-button--outline):visible"
        )
        exact_match = primary_solid.filter(has_text=exact_re)
        if exact_match.count() > 0:
            return exact_match.first
        broad = primary_solid.filter(has_text="上架")
        for idx in range(broad.count()):
            cand = broad.nth(idx)
            try:
                txt = (cand.inner_text() or "").strip()
                if "上架並綁定" not in txt:
                    return cand
            except Exception:
                continue
        fallback = draft_page.locator("button:visible").filter(has_text=exact_re)
        if fallback.count() > 0:
            return fallback.first
        return None

    try:
        info = _cdp_eval(
            draft_page,
            r"""() => {
                const isVisible = (el) => {
                    if (!el) return false;
                    const st = window.getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                };
                const exactRe = /^\s*(儲存並)?上架\s*$/;
                const buttons = Array.from(document.querySelectorAll('button')).filter(isVisible);
                const primarySolid = buttons.filter(b => {
                    const cls = b.className || '';
                    return (cls.includes('eds-button--xl-large') || cls.includes('eds-button--primary')) && !cls.includes('eds-button--outline');
                });
                let picked = primarySolid.find(b => exactRe.test((b.innerText || '').trim()));
                if (!picked) {
                    picked = primarySolid.find(b => {
                        const t = (b.innerText || '').trim();
                        return t.includes('上架') && !t.includes('上架並綁定');
                    });
                }
                if (!picked) {
                    picked = buttons.find(b => exactRe.test((b.innerText || '').trim()));
                }
                if (!picked) return null;
                return { text: (picked.innerText || '').trim() };
            }""",
            await_promise=False,
            timeout=6.0,
        )
        if not info:
            return None

        class _CDPPublishButton:
            def __init__(self, sess, label: str):
                self._sess = sess
                self._label = label

            def count(self) -> int:
                return 1

            def inner_text(self) -> str:
                return self._label

            def scroll_into_view_if_needed(self) -> None:
                return None

            def click(self) -> None:
                clicked = bool(_cdp_eval(
                    self._sess,
                    r"""() => {
                        const isVisible = (el) => {
                            if (!el) return false;
                            const st = window.getComputedStyle(el);
                            if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
                            const r = el.getBoundingClientRect();
                            return r.width > 0 && r.height > 0;
                        };
                        const exactRe = /^\s*(儲存並)?上架\s*$/;
                        const buttons = Array.from(document.querySelectorAll('button')).filter(isVisible);
                        const primarySolid = buttons.filter(b => {
                            const cls = b.className || '';
                            return (cls.includes('eds-button--xl-large') || cls.includes('eds-button--primary')) && !cls.includes('eds-button--outline');
                        });
                        let picked = primarySolid.find(b => exactRe.test((b.innerText || '').trim()));
                        if (!picked) {
                            picked = primarySolid.find(b => {
                                const t = (b.innerText || '').trim();
                                return t.includes('上架') && !t.includes('上架並綁定');
                            });
                        }
                        if (!picked) {
                            picked = buttons.find(b => exactRe.test((b.innerText || '').trim()));
                        }
                        if (!picked) return false;
                        picked.scrollIntoView({ block: 'center', inline: 'nearest' });
                        picked.click();
                        return true;
                    }""",
                    await_promise=False,
                    timeout=8.0,
                ))
                if not clicked:
                    raise RuntimeError("找不到可點擊的『上架』主按鈕")

        return _CDPPublishButton(draft_page, info.get("text", "上架"))
    except Exception:
        return None


PUBLISH_SUCCESS_JS = """() => {
    const nodes = Array.from(document.querySelectorAll('.eds-toast, .eds-message, .eds-notification, .product-edit__submit-bottom-tip'));
    return nodes.some(n => {
        const visible = !!(n.offsetWidth || n.offsetHeight || n.getClientRects().length);
        const t = (n.innerText || '').trim();
        return visible && /成功上架|上架成功|已成功上架|發布成功/.test(t);
    });
}"""


def _get_session_url(page_or_session) -> str:
    if hasattr(page_or_session, "get_url") and callable(page_or_session.get_url):
        return str(page_or_session.get_url() or "")
    return str(getattr(page_or_session, "url", "") or "")


def _is_publish_succeeded(draft_page) -> bool:
    """
    草稿離開硬門檻：以網址已離開 /portal/product/unpublished/ 且進入架上商品列表/詳情頁，
    或頁面無紅字欄位錯誤並出現『成功上架』可見提示判定上架成功。
    """
    try:
        current_url = _get_session_url(draft_page)
        if "/portal/product/list" in current_url and "unpublished" not in current_url:
            return True
        if "/portal/product/" in current_url and "unpublished" not in current_url:
            return True
        has_toast = bool(_cdp_eval(draft_page, PUBLISH_SUCCESS_JS, await_promise=False, timeout=4.0))
        if not has_toast:
            return False
        # 若仍在 unpublished 網址，檢查是否仍有 .eds-form-item__error 紅字錯誤
        if "/portal/product/unpublished/" in current_url:
            try:
                has_err = bool(_cdp_eval(
                    draft_page,
                    r"""() => Array.from(document.querySelectorAll('.eds-form-item__error, .product-edit-form-item-error')).some(el => (el.innerText || '').trim().length > 0)""",
                    await_promise=False,
                    timeout=3.0,
                ))
                if has_err:
                    return False
            except Exception:
                pass
        return True
    except Exception:
        return False


def _dismiss_blocking_modals(draft_page) -> int:
    """原生 CDP 關閉擋住上架的可見系統彈窗（如『請填入商品資訊』、『已綁定標準化商品』、『系統推薦優化』）。"""
    try:
        return int(_cdp_eval(
            draft_page,
            r"""() => {
                const isVisible = (el) => {
                    if (!el) return false;
                    const st = window.getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                };
                const okRe = /^\s*(確認|Confirm|確定|我知道了|下一步|完成)\s*$/;
                const btns = Array.from(document.querySelectorAll('.eds-modal button, .eds-popover button, [role="dialog"] button'))
                    .filter(b => isVisible(b) && okRe.test((b.innerText || '').trim()));
                let clicked = 0;
                for (const b of btns.slice(0, 4)) {
                    try { b.click(); clicked++; } catch (e) {}
                }
                return clicked;
            }""",
            await_promise=False,
            timeout=5.0,
        ) or 0)
    except Exception:
        return 0


def _expand_draft_sections_and_attributes(draft_page) -> dict:
    """
    進草稿頁後分段捲動掛載所有分頁，顯式點擊「屬性」分頁與「顯示更多／展開全部屬性」按鈕，
    確保折疊與延遲渲染的必填屬性（如 限制級商品）完整進入 DOM。
    """
    summary = {"scrolled": 0, "attr_tab_clicked": False, "expanded_clicks": 0}
    try:
        for ratio in (0.25, 0.55, 0.85, 1.0):
            _cdp_eval(
                draft_page,
                r"""(r) => {
                    const h = Math.max(document.body ? document.body.scrollHeight : 0, document.documentElement ? document.documentElement.scrollHeight : 0);
                    window.scrollTo({ top: Math.floor(h * r), behavior: 'instant' });
                    return h;
                }""",
                ratio,
                await_promise=False,
                timeout=4.0,
            )
            summary["scrolled"] += 1
            time.sleep(0.2)
    except Exception as e:
        sys.stderr.write(f"[SelfHealing] 分段捲動草稿頁失敗: {e}\n")

    try:
        attr_clicked = bool(_cdp_eval(
            draft_page,
            r"""() => {
                const tabs = Array.from(document.querySelectorAll('.eds-tabs__nav-tab, [role="tab"]'));
                const attrTab = tabs.find(t => /屬性/.test((t.innerText || '').trim()));
                if (attrTab) {
                    attrTab.scrollIntoView({ behavior: 'instant', block: 'center' });
                    attrTab.click();
                    return true;
                }
                const attrBox = document.querySelector('.attribute-container, [class*="product-attribute"]');
                if (attrBox) {
                    attrBox.scrollIntoView({ behavior: 'instant', block: 'center' });
                }
                return false;
            }""",
            await_promise=False,
            timeout=5.0,
        ))
        summary["attr_tab_clicked"] = attr_clicked
        if attr_clicked:
            time.sleep(0.35)
    except Exception as e:
        sys.stderr.write(f"[SelfHealing] 點擊「屬性」分頁失敗: {e}\n")

    try:
        expanded = int(_cdp_eval(
            draft_page,
            r"""() => {
                const isVisible = (el) => {
                    if (!el) return false;
                    const st = window.getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                };
                const expandRe = /顯示更多|展開全部|展開.*屬性|查看更多/;
                const candidates = Array.from(document.querySelectorAll('button, a, span, div[role="button"], .eds-button'))
                    .filter(el => isVisible(el) && expandRe.test((el.innerText || '').trim()) && (el.innerText || '').trim().length <= 24);
                let clicks = 0;
                for (const btn of candidates.slice(0, 4)) {
                    try {
                        btn.scrollIntoView({ behavior: 'instant', block: 'center' });
                        btn.click();
                        clicks++;
                    } catch (e) {}
                }
                return clicks;
            }""",
            await_promise=False,
            timeout=5.0,
        ) or 0)
        summary["expanded_clicks"] = expanded
        if expanded > 0:
            time.sleep(0.35)
    except Exception as e:
        sys.stderr.write(f"[SelfHealing] 展開折疊屬性按鈕失敗: {e}\n")

    sys.stderr.write(f"[SelfHealing] 分段捲動與屬性展開狀態: {summary}\n")
    return summary


def auto_fill_unresolved_attributes(
    draft_page,
    product_title: str,
    category_id: Optional[str] = None,
    condition: Optional[str] = None,
    product_description: str = "",
    price: Optional[Union[int, float]] = None,
    stock: Optional[int] = None,
    extra_required_fields: Optional[List[str]] = None,
) -> tuple:
    """
    純原生 CDP 自動巡檢草稿頁所有未填/報錯的必填欄位（支援新版 .attribute-container / .product-attribute-item-* 與舊版 .eds-form-item / .edit-row）。
    包含分段捲動與展開折疊屬性、拆段非同步等待喚醒「銷售資訊」並補填價格/庫存、全題型規則庫與無狀態 LLM 兜底。
    回傳 (learned_rules, unresolved_fields)：
      learned_rules: {欄位名: 選取值}（僅「驗證已選上」才會固化寫檔）
      unresolved_fields: [{label, widget, options, error}]（給 task JSON + Telegram 顯示）
    """
    learned_rules: dict = {}
    unresolved: list = []

    # 1. 確保頁面元件已完全掛載 (SPA 渲染保護)
    _cdp_wait_for_selector(
        draft_page,
        ".eds-selector, .edit-row, .attribute-container, .product-attribute-item, [class*='product-attribute-item']",
        timeout=12.0,
    )
    time.sleep(0.6)

    # 1.2 分段捲動掛載所有分頁，顯式點擊「屬性」分頁與「顯示更多／展開全部屬性」
    expand_fn = globals().get("_expand_draft_sections_and_attributes")
    if callable(expand_fn):
        expand_fn(draft_page)

    # 1.5 銷售資訊延遲載入喚醒與價格/庫存防呆補填（拆段執行：先點分頁/捲動並等待 DOM 掛載，再讀寫價格庫存）
    try:
        tab_woken = bool(_cdp_eval(
            draft_page,
            r"""() => {
                const salesTab = Array.from(document.querySelectorAll('.eds-tabs__nav-tab, [role="tab"]'))
                    .find(t => (t.innerText || '').includes('銷售資訊'));
                if (salesTab) {
                    salesTab.scrollIntoView({ behavior: 'instant', block: 'center' });
                    salesTab.click();
                }
                window.scrollBy(0, 400);
                return Boolean(salesTab);
            }""",
            await_promise=False,
            timeout=5.0,
        ))
        _cdp_wait_for_selector(
            draft_page,
            ".product-sales-info, input[placeholder*='價格'], input[placeholder*='數量']",
            timeout=3.0,
        )
        time.sleep(0.3)
        sales_updated = int(_cdp_eval(
            draft_page,
            r"""(expectedPrice, expectedStock) => {
                const salesPanel = document.querySelector('.product-sales-info');
                if (salesPanel) { salesPanel.scrollIntoView({ behavior: 'instant', block: 'center' }); }
                const panel = salesPanel || document.body;
                const rows = Array.from(panel.querySelectorAll('.edit-row, .eds-form-item, .product-edit-form-item, [class*="sales-info"]'));
                const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
                const setVal = (inp, val) => {
                    if (!inp || val === null || val === undefined || val === '') return false;
                    const cur = (inp.value || '').trim();
                    if (cur && parseFloat(cur) > 0) return false;
                    inp.focus();
                    if (setter) setter.call(inp, String(val)); else inp.value = String(val);
                    inp.dispatchEvent(new Event('input', { bubbles: true }));
                    inp.dispatchEvent(new Event('change', { bubbles: true }));
                    inp.dispatchEvent(new Event('blur', { bubbles: true }));
                    return true;
                };
                let updated = 0;
                if (expectedPrice !== null && expectedPrice !== undefined) {
                    const pRow = rows.find(r => (r.innerText || '').includes('價格') || (r.innerText || '').includes('售價'));
                    const pInp = pRow ? pRow.querySelector('input:not([type="hidden"]):not([type="checkbox"]):not([type="radio"])') : panel.querySelector('input[placeholder*="價格"], input[placeholder*="金額"]');
                    if (setVal(pInp, expectedPrice)) updated++;
                }
                const wantStock = (expectedStock !== null && expectedStock !== undefined) ? expectedStock : 1;
                const sRow = rows.find(r => (r.innerText || '').includes('商品數量') || (r.innerText || '').includes('庫存'));
                const sInp = sRow ? sRow.querySelector('input:not([type="hidden"]):not([type="checkbox"]):not([type="radio"])') : panel.querySelector('input[placeholder*="數量"], input[placeholder*="庫存"]');
                if (setVal(sInp, wantStock)) updated++;
                return updated;
            }""",
            price,
            stock,
            await_promise=False,
            timeout=6.0,
        ) or 0)
        sys.stderr.write(f"[SelfHealing] 銷售資訊喚醒完成 (tab_woken={tab_woken}, updated={sales_updated})\n")
        time.sleep(0.3)
    except Exception as e:
        sys.stderr.write(f"[SelfHealing] 銷售資訊喚醒與補填失敗: {e}\n")
    # 2. 重量防護：為空或 0 則補齊預設值，確保物流開關可正確展開
    try:
        _cdp_eval(
            draft_page,
            r"""() => {
                const rows = Array.from(document.querySelectorAll('.edit-row, .eds-form-item, .product-edit-form-item'));
                const wRow = rows.find(r => (r.innerText || '').includes('重量'));
                if (!wRow) return false;
                const inp = wRow.querySelector('input');
                if (!inp) return false;
                const val = (inp.value || '').trim();
                const num = parseFloat(val || '0');
                if (!val || isNaN(num) || num === 0) {
                    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
                    if (setter) setter.call(inp, '0.4'); else inp.value = '0.4';
                    inp.dispatchEvent(new Event('input', { bubbles: true }));
                    inp.dispatchEvent(new Event('change', { bubbles: true }));
                    return true;
                }
                return false;
            }""",
            await_promise=False,
            timeout=5.0,
        )
        time.sleep(0.3)
    except Exception as e:
        sys.stderr.write(f"[SelfHealing] 重量防護檢查失敗: {e}\n")

    # 3. 物流防護：依主人白名單開啟超商/店到店，關閉黑貓/宅配通
    try:
        _cdp_eval(
            draft_page,
            r"""() => {
                const allowed = ['7-ELEVEN', '全家', '萊爾富', '蝦皮店到店'];
                const forbidden = ['黑貓', '宅配通'];
                const rows = Array.from(document.querySelectorAll('tr')).filter(r => (r.innerText || '').includes('蝦皮支援物流'));
                let changed = 0;
                for (const r of rows) {
                    const name = ((r.innerText || '').split('\n')[0] || '').trim();
                    const sw = r.querySelector('.eds-switch');
                    if (!sw) continue;
                    const isOpen = (sw.className || '').includes('open');
                    const shouldOpen = allowed.some(a => name.includes(a)) && !forbidden.some(f => name.includes(f));
                    if ((shouldOpen && !isOpen) || (!shouldOpen && isOpen)) {
                        sw.click();
                        changed++;
                    }
                }
                return changed;
            }""",
            await_promise=False,
            timeout=6.0,
        )
        time.sleep(0.4)
    except Exception as e:
        sys.stderr.write(f"[SelfHealing] 物流白名單檢查失敗: {e}\n")

    # 4. 屬性多輪自愈巡檢（涵蓋新版 .attribute-container / .product-attribute-item-* 與舊版 .eds-form-item / .edit-row）
    precheck_fn = globals().get("load_precheck_fields")
    precheck_fields = precheck_fn(category_id=category_id) if callable(precheck_fn) else []
    toast_target_fields = [str(x).strip() for x in (extra_required_fields or []) if str(x or "").strip()]
    forced_fields: List[str] = []
    for lbl in precheck_fields + toast_target_fields:
        if lbl and lbl not in forced_fields:
            forced_fields.append(lbl)
    if forced_fields:
        sys.stderr.write(f"[SelfHealing] 本輪前置必檢/Toast點名欄位 (分類 {category_id or '_global'}): {forced_fields}\n")

    SCAN_JS = r"""(forcedLabels, toastLabels) => {
        const forcedSet = new Set(Array.isArray(forcedLabels) ? forcedLabels : []);
        const toastSet = new Set(Array.isArray(toastLabels) ? toastLabels : []);
        const matchSet = (setObj, lbl) => {
            if (!lbl || setObj.size === 0) return false;
            if (setObj.has(lbl)) return true;
            for (const f of setObj) {
                if (f && (lbl.includes(f) || f.includes(lbl))) return true;
            }
            return false;
        };
        const seenNodes = new Set();
        const rawContainers = Array.from(document.querySelectorAll(
            '.eds-form-item, .edit-row, .product-edit-form-item, .attribute-container .product-attribute-item, .attribute-container [class*="product-attribute-item"], .product-attribute-item'
        ));
        const formItems = [];
        for (const el of rawContainers) {
            if (!seenNodes.has(el)) {
                seenNodes.add(el);
                formItems.push(el);
            }
        }
        const list = [];
        for (const item of formItems) {
            const labelEl = item.querySelector(
                'label, .item-title-text, .eds-form-item__label, .edit-label, .edit-title, [class*="product-attribute-item-label"], [class*="attribute-item-label"]'
            );
            const rawLabel = labelEl ? labelEl.innerText.trim() : '';
            const hasAsterisk = rawLabel.includes('*')
                || item.classList.contains('is-required')
                || !!item.querySelector('.eds-form-item__required, .mandatory, [class*="required"]');
            const labelText = rawLabel.replace(/\*/g, '').trim().split('\n')[0].trim();
            if (!labelText) continue;
            const isCondition = /保存狀況|商品狀況|新舊/.test(labelText);
            const isForced = matchSet(forcedSet, labelText);
            const isToastTarget = matchSet(toastSet, labelText);
            const isDatePicker = !!item.querySelector('.eds-date-picker, .eds-date-picker-input');
            const selectorEl = item.querySelector('.eds-selector, .eds-select, [class*="attribute-item"] [class*="selector"], [role="combobox"]');
            const radios = item.querySelectorAll("input[type='radio'], input[type='checkbox']");
            const textInput = item.querySelector("input[type='text'], input:not([type]), textarea");
            const errEl = item.querySelector('.eds-form-item__error, .product-edit-form-item-error, .eds-form-item__explain, [class*="error"]');
            const errText = errEl ? errEl.innerText.trim().slice(0, 120) : '';
            const isError = item.classList.contains('is-error') || item.classList.contains('error') || (!!errEl && errText.length > 0);
            const mustCheck = hasAsterisk || isError || isCondition;
            if (!isForced) { if (!mustCheck) continue; }
            if (!isToastTarget) { if (isDatePicker && !isError) continue; }
            let widget = '', value = '', filled = true;
            if (selectorEl && !isDatePicker) {
                widget = 'selector';
                const innerInp = selectorEl.querySelector('input');
                value = ((innerInp && innerInp.value) ? innerInp.value : selectorEl.innerText).trim().slice(0, 60);
                filled = !(value.includes('請選擇') || value === '');
            } else if (radios.length > 0) {
                widget = 'radio';
                const checked = Array.from(radios).find(r => r.checked);
                filled = !!checked;
                value = checked ? (checked.value || '已選') : '';
            } else if (textInput) {
                widget = 'input';
                value = (textInput.value || '').slice(0, 60);
                filled = value.trim() !== '';
            } else {
                continue;
            }
            if (!filled || isError || isToastTarget) {
                if (!list.some(e => e.label === labelText)) {
                    list.push({label: labelText, widget, value, error: errText});
                }
            }
        }
        return list;
    }"""

    OPTIONS_JS = r"""() => {
        const out = [];
        const isVisible = (el) => {
            if (!el) return false;
            const st = window.getComputedStyle(el);
            if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
            const r = el.getBoundingClientRect();
            return r.width > 0 && r.height > 0;
        };
        const poppers = Array.from(document.querySelectorAll(
            '.eds-popper, .eds-select-dropdown, .eds-dropdown-menu, [class*="attribute-dropdown"], [class*="popper"]'
        )).filter(isVisible);
        const scope = poppers.length ? poppers : [document.querySelector('.eds-popper-container') || document.body];
        for (const sc of scope) {
            const roller = sc.querySelector('.eds-scrollbar__wrap, .eds-select-dropdown__wrap, [class*="scroll"]');
            if (roller) { roller.scrollTop = roller.scrollHeight; }
        }
        for (const sc of scope) {
            const els = Array.from(sc.querySelectorAll('.eds-option, .eds-dropdown-menu-item, .eds-select-option, [role="option"], [class*="option-item"]'));
            for (const el of els) {
                const t = el.innerText ? el.innerText.trim() : '';
                if (t && t.length > 0 && t.length < 40 && !t.includes('\n') && !['請選擇', '載入中...', 'AI 推薦選項', '自填選項'].includes(t)) {
                    if (!out.includes(t)) out.push(t);
                }
            }
        }
        return out;
    }"""

    for attempt in range(5):
        rules = load_attribute_rules(category_id=category_id)
        try:
            fields = _cdp_eval(
                draft_page,
                SCAN_JS,
                forced_fields,
                toast_target_fields,
                await_promise=False,
                timeout=8.0,
            ) or []
        except Exception as e:
            sys.stderr.write(f"[SelfHealing] 掃描屬性欄位失敗 (attempt={attempt + 1}): {e}\n")
            fields = []

        if not fields:
            unresolved = []
            break

        made_progress = False
        still_open = []
        for f in fields:
            field_name = f.get("label", "")
            widget = f.get("widget", "")
            if not field_name:
                continue

            # 商品新舊強制分支：語意判定優先，不查規則庫、不問 LLM、不固化
            if is_condition_field(field_name):
                want = normalize_condition(condition or "", title=product_title, description=product_description)
                sys.stderr.write(f"[Condition] 商品新舊欄位【{field_name}】強制指定➔【{want}】\n")
                if widget == "radio":
                    filled_ok = _fill_radio_group_cdp(draft_page, field_name, want)
                    time.sleep(0.4)
                    if filled_ok:
                        try:
                            recheck = _cdp_eval(draft_page, SCAN_JS, forced_fields, [], await_promise=False, timeout=6.0) or []
                            filled_ok = not any(r.get("label") == field_name for r in recheck)
                        except Exception as e:
                            sys.stderr.write(f"[Condition] 重新檢查新舊欄位【{field_name}】失敗: {e}\n")
                    if filled_ok:
                        made_progress = True
                    else:
                        still_open.append({**f, "note": f"商品新舊點選失敗（目標:{want}）"})
                    continue
                target_option = want
            else:
                target_option = rules.get(field_name)

            is_new_learning = False
            filled_ok = False

            if widget == "radio":
                if not target_option:
                    try:
                        seen = _cdp_eval(
                            draft_page,
                            r"""(rowLabel) => {
                                const norm = (s) => (s || '').replace(/\*/g, '').trim().split('\n')[0].trim();
                                const containers = Array.from(document.querySelectorAll(
                                    '.edit-row, .eds-form-item, .product-edit-form-item, .product-attribute-item, [class*="product-attribute-item"]'
                                ));
                                const row = containers.find(c => {
                                    const lab = c.querySelector('label, .item-title-text, .eds-form-item__label, .edit-label, .edit-title, [class*="attribute-item-label"]');
                                    return lab && norm(lab.innerText) === rowLabel;
                                });
                                if (!row) return [];
                                return Array.from(row.querySelectorAll('label, .eds-radio, .eds-checkbox'))
                                    .map(el => (el.innerText || '').trim())
                                    .filter(t => t && t.length < 40);
                            }""",
                            field_name,
                            await_promise=False,
                            timeout=6.0,
                        ) or []
                    except Exception as e:
                        sys.stderr.write(f"[SelfHealing] 讀取單選選項【{field_name}】失敗: {e}\n")
                        seen = []
                    if seen:
                        sys.stderr.write(f"[SelfHealing] 未知單選必填【{field_name}】(分類: {category_id})，選項: {seen}\n")
                        target_option = ask_agy_attribute_decision(field_name, seen, product_title, product_description=product_description, widget="radio")
                        is_new_learning = True
                if target_option:
                    filled_ok = _fill_radio_group_cdp(draft_page, field_name, target_option)
                    time.sleep(0.4)
                    if filled_ok:
                        try:
                            recheck = _cdp_eval(draft_page, SCAN_JS, forced_fields, [], await_promise=False, timeout=6.0) or []
                            filled_ok = not any(r.get("label") == field_name for r in recheck)
                        except Exception as e:
                            sys.stderr.write(f"[SelfHealing] 重新檢查單選欄位【{field_name}】失敗: {e}\n")
            elif widget == "input":
                if not target_option:
                    sys.stderr.write(f"[SelfHealing] 未知文字輸入必填【{field_name}】(分類: {category_id})，呼叫無狀態 LLM 決策\n")
                    target_option = ask_agy_attribute_decision(
                        field_name,
                        [],
                        product_title,
                        product_description=product_description,
                        widget="input",
                    )
                    sys.stderr.write(f"[SelfHealing] agy 輸入框決策：【{field_name}】➔【{target_option}】\n")
                    is_new_learning = True
                if target_option:
                    try:
                        filled_ok = bool(_cdp_eval(
                            draft_page,
                            r"""(rowLabel, val) => {
                                const norm = (s) => (s || '').replace(/\*/g, '').trim().split('\n')[0].trim();
                                const containers = Array.from(document.querySelectorAll(
                                    '.edit-row, .eds-form-item, .product-edit-form-item, .product-attribute-item, [class*="product-attribute-item"]'
                                ));
                                const row = containers.find(c => {
                                    const lab = c.querySelector('label, .item-title-text, .eds-form-item__label, .edit-label, .edit-title, [class*="attribute-item-label"]');
                                    return lab && norm(lab.innerText) === rowLabel;
                                });
                                if (!row) return false;
                                const inp = row.querySelector("input[type='text'], input:not([type]), textarea");
                                if (!inp) return false;
                                inp.focus();
                                const proto = inp.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
                                const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
                                if (setter) setter.call(inp, String(val)); else inp.value = String(val);
                                inp.dispatchEvent(new Event('input', { bubbles: true }));
                                inp.dispatchEvent(new Event('change', { bubbles: true }));
                                inp.dispatchEvent(new Event('blur', { bubbles: true }));
                                return (inp.value || '').trim() !== '';
                            }""",
                            field_name,
                            str(target_option),
                            await_promise=False,
                            timeout=6.0,
                        ))
                        time.sleep(0.3)
                        if filled_ok:
                            recheck = _cdp_eval(draft_page, SCAN_JS, forced_fields, [], await_promise=False, timeout=6.0) or []
                            filled_ok = not any(r.get("label") == field_name for r in recheck)
                    except Exception as e:
                        sys.stderr.write(f"[SelfHealing] 填入文字輸入框【{field_name}】失敗: {e}\n")
                if not filled_ok:
                    still_open.append({**f, "note": f"文字輸入型填入/驗證失敗（目標:{target_option or '無'}）"})
                    continue
            else:  # selector 下拉（優先精準點擊內層 .eds-selector，點擊前短輪詢等待解除 disabled）
                try:
                    sel_ready = False
                    wait_deadline = time.perf_counter() + 5.0
                    while True:
                        sel_state = _cdp_eval(
                            draft_page,
                            r"""(rowLabel) => {
                                const norm = (s) => (s || '').replace(/\*/g, '').trim().split('\n')[0].trim();
                                const containers = Array.from(document.querySelectorAll(
                                    '.edit-row, .eds-form-item, .product-edit-form-item, .product-attribute-item, [class*="product-attribute-item"]'
                                ));
                                let row = containers.find(c => {
                                    const lab = c.querySelector('label, .item-title-text, .eds-form-item__label, .edit-label, .edit-title, [class*="attribute-item-label"]');
                                    return lab && norm(lab.innerText) === rowLabel;
                                });
                                if (!row) {
                                    row = containers.find(c => {
                                        const lab = c.querySelector('label, .item-title-text, .eds-form-item__label, .edit-label, .edit-title, [class*="attribute-item-label"]');
                                        return lab && norm(lab.innerText).includes(rowLabel);
                                    });
                                }
                                if (!row) return { found: false, disabled: false };
                                const sel = row.querySelector('.eds-selector:not(.disabled)')
                                    || row.querySelector('.eds-selector')
                                    || row.querySelector('.eds-select:not(.disabled)')
                                    || row.querySelector('[class*="selector"]:not(.disabled)')
                                    || row.querySelector('.eds-select, [class*="selector"], [role="combobox"]');
                                if (!sel) return { found: false, disabled: false };
                                const inp = sel.querySelector('input');
                                const isDisabled = sel.classList.contains('disabled')
                                    || sel.getAttribute('aria-disabled') === 'true'
                                    || Boolean(inp && (inp.disabled || inp.classList.contains('disabled')));
                                return { found: true, disabled: isDisabled };
                            }""",
                            field_name,
                            await_promise=False,
                            timeout=4.0,
                        )
                        if isinstance(sel_state, dict):
                            if not sel_state.get("found"):
                                sel_ready = False
                                break
                            if not sel_state.get("disabled"):
                                sel_ready = True
                                break
                        else:
                            sel_ready = True
                            break
                        if time.perf_counter() >= wait_deadline:
                            break
                        time.sleep(0.25)

                    opened = bool(_cdp_eval(
                        draft_page,
                        r"""(rowLabel) => {
                            const norm = (s) => (s || '').replace(/\*/g, '').trim().split('\n')[0].trim();
                            const containers = Array.from(document.querySelectorAll(
                                '.edit-row, .eds-form-item, .product-edit-form-item, .product-attribute-item, [class*="product-attribute-item"]'
                            ));
                            let row = containers.find(c => {
                                const lab = c.querySelector('label, .item-title-text, .eds-form-item__label, .edit-label, .edit-title, [class*="attribute-item-label"]');
                                return lab && norm(lab.innerText) === rowLabel;
                            });
                            if (!row) {
                                row = containers.find(c => {
                                    const lab = c.querySelector('label, .item-title-text, .eds-form-item__label, .edit-label, .edit-title, [class*="attribute-item-label"]');
                                    return lab && norm(lab.innerText).includes(rowLabel);
                                });
                            }
                            if (!row) return false;
                            const sel = row.querySelector('.eds-selector:not(.disabled)')
                                || row.querySelector('.eds-selector')
                                || row.querySelector('.eds-select:not(.disabled)')
                                || row.querySelector('[class*="selector"]:not(.disabled)')
                                || row.querySelector('.eds-select, [class*="selector"], [role="combobox"]');
                            if (!sel) return false;
                            const inp = sel.querySelector('input');
                            const isDisabled = sel.classList.contains('disabled')
                                || sel.getAttribute('aria-disabled') === 'true'
                                || Boolean(inp && (inp.disabled || inp.classList.contains('disabled')));
                            if (isDisabled) return false;
                            sel.scrollIntoView({ block: 'center', inline: 'nearest' });
                            sel.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
                            sel.click();
                            return true;
                        }""",
                        field_name,
                        await_promise=False,
                        timeout=6.0,
                    ))
                    if not opened:
                        note_msg = "下拉元件仍為 disabled 鎖定狀態，已跳過" if not sel_ready else "找不到下拉元件或下拉點不開"
                        still_open.append({**f, "note": note_msg})
                        continue
                    time.sleep(0.6)
                except Exception:
                    still_open.append({**f, "note": "下拉點不開"})
                    continue
                try:
                    options = _cdp_eval(draft_page, OPTIONS_JS, await_promise=False, timeout=6.0) or []
                except Exception as e:
                    sys.stderr.write(f"[SelfHealing] 讀取【{field_name}】下拉選項異常: {e}\n")
                    options = []
                if not options:
                    time.sleep(0.8)
                    try:
                        options = _cdp_eval(draft_page, OPTIONS_JS, await_promise=False, timeout=6.0) or []
                    except Exception as e:
                        sys.stderr.write(f"[SelfHealing] 讀取【{field_name}】下拉選項異常: {e}\n")
                        options = []
                if not options:
                    still_open.append({**f, "note": "選項讀不到（可能 lazy-load），已跳過不硬點"})
                    _cdp_press_escape(draft_page)
                    continue

                valid_target = False
                if target_option:
                    for opt in options:
                        if target_option == opt:
                            valid_target = True
                            break
                    if not valid_target:
                        for opt in options:
                            if target_option in opt or opt in target_option:
                                target_option = opt
                                valid_target = True
                                break

                if (not valid_target or not target_option) and is_condition_field(field_name):
                    want = normalize_condition(condition or "", title=product_title, description=product_description)
                    for opt in options:
                        if want in opt or opt in want:
                            target_option = opt
                            valid_target = True
                            break
                    if not valid_target:
                        for opt in options:
                            if want == "二手" and ("二手" in opt or "2手" in opt or "used" in opt.lower()):
                                target_option = opt
                                valid_target = True
                                break
                            if want == "全新" and ("全新" in opt or "new" in opt.lower()):
                                target_option = opt
                                valid_target = True
                                break
                if not valid_target or not target_option:
                    if is_condition_field(field_name):
                        still_open.append({**f, "note": f"商品新舊選項對不上（目標:{target_option or '無'}，候選:{options[:6]}），需人工確認"})
                        _cdp_press_escape(draft_page)
                        continue
                    sys.stderr.write(f"[SelfHealing] 未知必填【{field_name}】(分類: {category_id})，選項: {options}\n")
                    target_option = ask_agy_attribute_decision(field_name, options, product_title)
                    sys.stderr.write(f"[SelfHealing] agy 決策：【{field_name}】➔【{target_option}】\n")
                    is_new_learning = True

                clicked = _click_option_exact(draft_page, target_option)
                time.sleep(0.5)
                if clicked:
                    cur = _read_selector_value_cdp(draft_page, field_name)
                    filled_ok = bool(cur) and ("請選擇" not in cur) and (
                        cur == target_option or target_option in cur or cur in target_option)
                    if not filled_ok:
                        sys.stderr.write(f"[SelfHealing] 驗證失敗【{field_name}】：點選後仍為『{cur}』，不固化規則\n")

            if filled_ok:
                made_progress = True
                should_persist = (
                    not is_condition_field(field_name)
                    and target_option
                    and (is_new_learning or (field_name in toast_target_fields and field_name not in precheck_fields))
                )
                if should_persist:
                    learned_rules[field_name] = target_option
                    if field_name not in precheck_fields:
                        precheck_fields.append(field_name)
                    save_attribute_rule(field_name, target_option, category_id=category_id, record_precheck=True)
            else:
                still_open.append({**f, "note": f"已嘗試仍未填（目標:{target_option or '無'}）"})

        unresolved = still_open
        if not unresolved:
            break
        if not made_progress:
            break

    try:
        _cdp_eval(
            draft_page,
            """() => {
                const hdr = document.querySelector('.route-portal-product, h2, .item-title-text');
                if (hdr) hdr.click();
                return true;
            }""",
            await_promise=False,
            timeout=3.0,
        )
        time.sleep(0.25)
    except Exception:
        pass

    return learned_rules, unresolved

def _load_browser_relay_module():
    """動態載入 browser-relay 的 ChromeAssistantClient 與 CDPSession，不依賴 Playwright。"""
    import importlib.util
    br_script = PROJECT_ROOT / "skills" / "browser-relay" / "scripts" / "browser_relay.py"
    if not br_script.exists():
        br_script = Path(__file__).resolve().parents[2] / "browser-relay" / "scripts" / "browser_relay.py"
    mod_name = "browser_relay_cdp"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, str(br_script))
    if not spec or not spec.loader:
        raise ImportError(f"無法載入 browser_relay 模組: {br_script}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


def ensure_chrome_assistant(port: int = 9223, timeout: float = 12.0):
    """確保 Chrome-Assistant 正在運行，複用 browser-relay 純原生 CDP 客戶端啟動（--use-mock-keychain + 背景無搶焦點）。"""
    br = _load_browser_relay_module()
    profile_dir = br.get_default_profile_dir() if port == 9223 else str(Path.home() / "Library" / "Application Support" / "Google" / f"Chrome-Assistant-{port}")
    client = br.ChromeAssistantClient(port=port, profile_dir=profile_dir)
    client.ensure_chrome(headless=False, foreground=False, timeout=timeout)
    return client


def _is_shopee_login_url(url: str) -> bool:
    """判斷網址是否位於蝦皮賣家登入頁。"""
    parsed_path = urllib.parse.urlparse(url or "").path
    return "/seller/login" in parsed_path or parsed_path.rstrip("/").endswith("/login")


def _is_shopee_verification_url(url: str) -> bool:
    """判斷網址是否位於蝦皮 OTP / 二階段 / 滑塊驗證頁。"""
    lowered = (url or "").lower()
    return any(tok in lowered for tok in ("/verify/", "/captcha", "two_step", "verify/ivs", "verify/otp"))


def _notify_shopee_otp_required(cur_url: str) -> None:
    """透過 TaskManager 零耦合通道發送蝦皮等待 OTP 驗證通知（同步推播 Telegram 與 iOS）。"""
    try:
        from task_manager import send_task_alert
        send_task_alert(
            title="🔐 蝦皮需要登入驗證",
            message="偵測到蝦皮簡訊 OTP 或風控滑塊驗證，請於 Chrome-Assistant 完成驗證，系統將保留背景分頁自動等待最多 3 分鐘並接續上架。",
            channels="ios,telegram",
        )
    except Exception as e:
        print(f"[handle_shopee_login] 發送 OTP 提醒失敗: {e}", file=sys.stderr)


def _cdp_dismiss_login_modals(session) -> int:
    """原生 CDP 關閉登入頁語系選擇或公告遮罩（如 #modal / [role=dialog]），必要時發送 Escape。"""
    dismissed = 0
    try:
        res = _cdp_eval(
            session,
            r"""() => {
                const isVisible = (el) => {
                    if (!el) return false;
                    const st = window.getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                };
                let clicked = 0;
                const okRe = /^\s*(繁體中文|確認|確定|我知道了|關閉|Close|OK)\s*$/i;
                const modalBtns = Array.from(document.querySelectorAll('#modal button, [role="dialog"] button, .shopee-modal button'))
                    .filter(b => isVisible(b) && okRe.test((b.innerText || '').trim()));
                for (const b of modalBtns.slice(0, 3)) {
                    try { b.click(); clicked++; } catch (e) {}
                }
                const closeBtn = document.querySelector('#modal [aria-label*="close" i], #modal [class*="close" i], [role="dialog"] [aria-label*="close" i]');
                if (closeBtn && isVisible(closeBtn)) {
                    try { closeBtn.click(); clicked++; } catch (e) {}
                }
                const hasModal = Array.from(document.querySelectorAll('#modal > *, [role="dialog"]')).some(isVisible);
                return { clicked, hasModal };
            }""",
            await_promise=False,
            timeout=5.0,
        ) or {}
        dismissed += int(res.get("clicked", 0) or 0)
        if res.get("hasModal"):
            _cdp_press_escape(session)
            time.sleep(0.25)
    except Exception:
        pass
    return dismissed


def _cdp_fill_login_credentials(session, username: str, password: str) -> dict:
    """原生 CDP 對齊新版蝦皮登入頁 DOM 填入帳號密碼並送出登入按鈕（React 受控欄位相容）。"""
    return _cdp_eval(
        session,
        r"""(userVal, passVal) => {
            const isVisible = (el) => {
                if (!el) return false;
                const st = window.getComputedStyle(el);
                if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
                const r = el.getBoundingClientRect();
                return r.width > 0 && r.height > 0;
            };
            const setNativeValue = (el, val) => {
                el.focus();
                const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
                if (setter) setter.call(el, val);
                else el.value = val;
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
                el.dispatchEvent(new Event('blur', { bubbles: true }));
            };
            const userSelectors = [
                'input[name="loginKey"]',
                'input[autocomplete="username"]',
                'input[placeholder*="電話號碼"]',
                'input[placeholder*="使用者名稱"]',
                'input[placeholder*="Email"]',
                'input[type="text"]'
            ];
            const passSelectors = [
                'input[name="password"]',
                'input[autocomplete="current-password"]',
                'input[placeholder*="密碼"]',
                'input[type="password"]'
            ];
            let uInp = null;
            for (const s of userSelectors) {
                const cand = Array.from(document.querySelectorAll(s)).find(isVisible);
                if (cand) { uInp = cand; break; }
            }
            let pInp = null;
            for (const s of passSelectors) {
                const cand = Array.from(document.querySelectorAll(s)).find(isVisible);
                if (cand) { pInp = cand; break; }
            }
            if (!uInp || !pInp) {
                return { ok: false, reason: 'missing_inputs', hasUser: !!uInp, hasPass: !!pInp };
            }
            setNativeValue(uInp, userVal);
            setNativeValue(pInp, passVal);
            const btns = Array.from(document.querySelectorAll('button, [role="button"]')).filter(isVisible);
            const loginBtn = btns.find(b => /^\s*登入\s*$/.test((b.innerText || '').trim()))
                || btns.find(b => (b.innerText || '').includes('登入') && !(b.innerText || '').includes('QR') && !(b.innerText || '').includes('簡訊'));
            if (!loginBtn) {
                return { ok: false, reason: 'missing_login_button' };
            }
            loginBtn.click();
            return { ok: true };
        }""",
        username,
        password,
        await_promise=False,
        timeout=8.0,
    ) or {"ok": False, "reason": "eval_empty"}


def handle_shopee_login(
    session,
    timeout: float = 15.0,
    otp_wait_timeout: float = 180.0,
    on_otp_required=None,
) -> bool:
    """
    原生 CDPSession 蝦皮賣家自動登入與 OTP 接續閉環：
    1. 關閉語系/公告遮罩
    2. 自動填入 .env 之 SHOPEE_USERNAME / SHOPEE_PASSWORD 並送出
    3. 若觸發簡訊 OTP 或風控驗證，通知 Telegram/iOS 並保留背景分頁等待（最長 3 分鐘），通過後自動接續
    """
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except Exception:
        pass

    def _wait_for_otp_clear(cur_url: str) -> bool:
        if otp_wait_timeout <= 0:
            return False
        print(f"[handle_shopee_login] 偵測到需人工驗證 ({cur_url})，保留背景分頁等待最多 {int(otp_wait_timeout)} 秒...")
        notifier = on_otp_required or _notify_shopee_otp_required
        try:
            notifier(cur_url)
        except Exception as notify_err:
            print(f"[handle_shopee_login] OTP 通知回呼失敗: {notify_err}", file=sys.stderr)
        otp_deadline = time.perf_counter() + otp_wait_timeout
        while time.perf_counter() < otp_deadline:
            time.sleep(2.0)
            now_url = _get_session_url(session)
            if now_url and not _is_shopee_login_url(now_url) and not _is_shopee_verification_url(now_url):
                print("[handle_shopee_login] ✅ 偵測到驗證完成，自動接續上架流程！")
                return True
        print("[handle_shopee_login] ❌ 等待 OTP 驗證逾時")
        return False

    cur_url = _get_session_url(session)
    if _is_shopee_verification_url(cur_url):
        return _wait_for_otp_clear(cur_url)

    username = (os.getenv("SHOPEE_USERNAME") or "").strip()
    password = (os.getenv("SHOPEE_PASSWORD") or "").strip()
    if not username or not password:
        print("[handle_shopee_login] 缺少 SHOPEE_USERNAME 或 SHOPEE_PASSWORD")
        return False

    try:
        _cdp_dismiss_login_modals(session)
        time.sleep(0.3)
        fill_res = _cdp_fill_login_credentials(session, username, password)
        if not fill_res.get("ok"):
            # 若因晚跳出的語系遮罩擋住，解除遮罩後重試一次
            _cdp_dismiss_login_modals(session)
            time.sleep(0.4)
            fill_res = _cdp_fill_login_credentials(session, username, password)
        if not fill_res.get("ok"):
            print(f"[handle_shopee_login] 登入表單填入/點擊失敗: {fill_res}")
            return False

        deadline = time.perf_counter() + timeout
        while time.perf_counter() < deadline:
            time.sleep(0.8)
            now_url = _get_session_url(session)
            if _is_shopee_verification_url(now_url):
                return _wait_for_otp_clear(now_url)
            if now_url and not _is_shopee_login_url(now_url):
                return True
            # 檢查頁內 OTP / 滑塊彈窗或明確帳密錯誤提示
            try:
                probe = _cdp_eval(
                    session,
                    """() => {
                        const isVisible = (el) => {
                            if (!el) return false;
                            const st = window.getComputedStyle(el);
                            if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
                            const r = el.getBoundingClientRect();
                            return r.width > 0 && r.height > 0;
                        };
                        const errEl = Array.from(document.querySelectorAll('.error-message, .shopee-authen-error, [role="alert"]')).find(isVisible);
                        const errTxt = errEl ? (errEl.innerText || '').trim() : '';
                        const bodyTxt = document.body ? (document.body.innerText || '') : '';
                        const hasInlineOtp = /驗證碼|簡訊驗證|請輸入驗證碼|滑動拼圖|安全驗證/.test(bodyTxt);
                        return { errTxt, hasInlineOtp };
                    }""",
                    await_promise=False,
                    timeout=3.0,
                ) or {}
                err_txt = probe.get("errTxt", "")
                if err_txt and any(k in err_txt for k in ("錯誤", "不正確", "error", "incorrect", "invalid")):
                    print(f"[handle_shopee_login] 登入被拒: {err_txt}")
                    return False
                if probe.get("hasInlineOtp"):
                    return _wait_for_otp_clear(_get_session_url(session))
            except Exception:
                pass
        return _wait_for_otp_clear(_get_session_url(session))
    except Exception as e:
        print(f"[handle_shopee_login] 自動登入嘗試失敗: {e}")
    return False


def ensure_shopee_logged_in(port: int = 9223, timeout: float = 15.0, otp_wait_timeout: float = 180.0, on_otp_required=None) -> dict:
    """
    前置登入探針（Pre-flight Gate）：
    在執行圖床上傳與 Excel 生成前，先透過原生 CDP 背景分頁探測蝦皮賣家中心登入狀態；
    若未登入則自動關閉遮罩並填入 .env 帳密登入，觸發 OTP 時發送 Telegram 提醒並等待接續。
    """
    client = ensure_chrome_assistant(port=port)
    with client.session_lock("shopee-preflight-login", timeout=60.0):
        tid = client.create_background_target("about:blank", background=True)
        try:
            with client.connect_target(tid, timeout=25.0) as session:
                session.navigate("https://seller.shopee.tw/portal/product-mass/import/upload", wait_sec=2.0)
                session.wait_for_ready(timeout=12.0)
                cur_url = _get_session_url(session)
                if _is_shopee_login_url(cur_url) or _is_shopee_verification_url(cur_url):
                    ok = handle_shopee_login(
                        session,
                        timeout=timeout,
                        otp_wait_timeout=otp_wait_timeout,
                        on_otp_required=on_otp_required,
                    )
                    if not ok:
                        raise RuntimeError(f"蝦皮賣家中心未登入且自動登入/OTP 驗證未完成，目前頁面: {_get_session_url(session)}")
                    session.navigate("https://seller.shopee.tw/portal/product-mass/import/upload", wait_sec=2.0)
                    session.wait_for_ready(timeout=12.0)
                    after_url = _get_session_url(session)
                    if _is_shopee_login_url(after_url) or _is_shopee_verification_url(after_url):
                        raise RuntimeError(f"蝦皮賣家登入後仍被導回登入/驗證頁: {after_url}")
                return {"ok": True, "url": _get_session_url(session)}
        finally:
            client.close_target(tid)


def _screenshot_evidence(draft_session, task_tag: str, item_id: str) -> Optional[str]:
    """原生 CDP Page.captureScreenshot 失敗存檔截圖，回傳路徑（供 task JSON + 除錯）。"""
    try:
        from pathlib import Path as _P
        log_dir = _P(__file__).resolve().parent.parent.parent.parent / "data" / "task_logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        shot = log_dir / f"{task_tag}_{item_id}.png"
        res = draft_session.send("Page.captureScreenshot", {"format": "png"}, timeout=10.0)
        b64_data = res.get("data")
        if not b64_data:
            return None
        shot.write_bytes(base64.b64decode(b64_data))
        sys.stderr.write(f"[Evidence] 失敗截圖已存: {shot}\n")
        return str(shot)
    except Exception as e:
        sys.stderr.write(f"[Evidence] 截圖失敗: {e}\n")
        return None


_TOAST_FIELD_PATTERNS = (
    re.compile(r'屬性\s*["\'「『【《]([^"\'」』】》]+)["\'」』】》]\s*(?:為必填|不可為空|尚未填寫|請檢查|格式錯誤)'),
    re.compile(r'["\'「『【《]([^"\'」』】》]+)["\'」』】》]\s*(?:為必填|不可為空|尚未填寫|請檢查|格式錯誤)'),
    re.compile(r'(?:請填寫|請選擇|請輸入|請更新|缺少必填)\s*["\'「『【《]?([^"\'」』】》，,。！!\s]+)["\'」』】》]?'),
    re.compile(r'屬性\s+([^\s"\'「『【《」』】》，,。！!]+)\s+(?:為必填|不可為空|尚未填寫)'),
)


def _parse_toast_field_name(toast_text: str) -> Optional[str]:
    """從蝦皮頂端 .eds-toast__content 提示文字抽出被點名的必填欄位名稱（支援雙引號／單引號／書名號等變體）。"""
    text = (toast_text or "").strip()
    if not text:
        return None
    for pat in _TOAST_FIELD_PATTERNS:
        m = pat.search(text)
        if m:
            name = (m.group(1) or "").strip()
            if name:
                return name
    return None


def _extract_toast_field_names(toast_texts: Union[str, List[str]]) -> List[str]:
    """從單筆或多筆 Toast 提示文字批次萃取去重後的點名欄位清單。"""
    items = [toast_texts] if isinstance(toast_texts, str) else list(toast_texts or [])
    fields: List[str] = []
    seen: set = set()
    for txt in items:
        name = _parse_toast_field_name(str(txt or ""))
        if name and name not in seen:
            seen.add(name)
            fields.append(name)
    return fields


def _collect_toast_errors(draft_session) -> dict:
    """監聽並擷取頁面頂端 .eds-toast__content 等可見 Toast 錯誤訊息與點名欄位。"""
    try:
        messages = _cdp_eval(
            draft_session,
            r"""() => {
                const isVisible = (el) => {
                    if (!el) return false;
                    const st = window.getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                };
                const nodes = Array.from(document.querySelectorAll(
                    '.eds-toast__content, .eds-toast, .eds-message__content, .eds-message, .eds-notification__content, .product-edit__submit-bottom-tip'
                ));
                const out = [];
                const seen = new Set();
                for (const n of nodes) {
                    if (!isVisible(n)) continue;
                    const t = (n.innerText || '').trim();
                    if (!t || /成功上架|上架成功|已成功上架|發布成功/.test(t)) continue;
                    if (!seen.has(t)) {
                        seen.add(t);
                        out.push(t.slice(0, 240));
                    }
                }
                return out;
            }""",
            await_promise=False,
            timeout=5.0,
        ) or []
    except Exception as e:
        sys.stderr.write(f"[SelfHealing] 擷取 Toast 訊息失敗: {e}\n")
        messages = []

    fields = _extract_toast_field_names(messages)
    if messages or fields:
        sys.stderr.write(f"[SelfHealing] 擷取 Toast 提示: {messages} -> 點名欄位: {fields}\n")
    return {"messages": messages, "fields": fields}


def _click_edit_now_button(draft_session) -> bool:
    """若頁底或提示區出現「立即編輯」按鈕則點擊捲動定位到缺漏欄位。"""
    try:
        clicked = bool(_cdp_eval(
            draft_session,
            r"""() => {
                const isVisible = (el) => {
                    if (!el) return false;
                    const st = window.getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                };
                const btns = Array.from(document.querySelectorAll('button, a, [role="button"], .eds-button'));
                const target = btns.find(b => isVisible(b) && (b.innerText || '').trim().includes('立即編輯'));
                if (!target) return false;
                target.scrollIntoView({ behavior: 'instant', block: 'center', inline: 'nearest' });
                target.click();
                return true;
            }""",
            await_promise=False,
            timeout=5.0,
        ))
        if clicked:
            sys.stderr.write("[SelfHealing] 已點擊「立即編輯」按鈕定位缺失欄位\n")
            time.sleep(0.5)
        return clicked
    except Exception as e:
        sys.stderr.write(f"[SelfHealing] 嘗試點擊「立即編輯」失敗: {e}\n")
        return False


def _collect_field_errors(draft_session) -> list:
    """原生 CDP 抓取每個欄位旁的紅字錯誤（含 .is-error / .eds-form-item__explain / Toast），Publish 被擋時知道是『哪幾個』欄位。"""
    try:
        return _cdp_eval(
            draft_session,
            r"""() => {
                const isVisible = (el) => {
                    if (!el) return false;
                    const st = window.getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                };
                const out = [];
                const seen = new Set();
                const items = Array.from(document.querySelectorAll(
                    '.eds-form-item, .edit-row, .product-edit-form-item, .product-attribute-item, [class*="product-attribute-item"], .is-error'
                ));
                for (const item of items) {
                    if (!isVisible(item)) continue;
                    const errEl = item.querySelector('.eds-form-item__error, .product-edit-form-item-error, .eds-form-item__explain, [class*="error"]');
                    const hasIsError = item.classList.contains('is-error') || item.classList.contains('error');
                    const errText = errEl ? (errEl.innerText || '').trim() : (hasIsError ? '欄位驗證未通過' : '');
                    if (!errText) continue;
                    const labelEl = item.querySelector('label, .item-title-text, .eds-form-item__label, .edit-label, .edit-title, [class*="attribute-item-label"]');
                    const label = labelEl ? labelEl.innerText.trim().replace(/\*/g, '').split('\n')[0].trim() : '(未知欄位)';
                    const key = `${label}::${errText.slice(0, 80)}`;
                    if (!seen.has(key)) {
                        seen.add(key);
                        out.push({label, error: errText.slice(0, 150)});
                    }
                }
                const tips = Array.from(document.querySelectorAll('.eds-toast__content, .product-edit__submit-bottom-tip, .eds-message'));
                for (const tip of tips) {
                    if (!isVisible(tip)) continue;
                    const txt = (tip.innerText || '').trim();
                    if (txt && !/成功上架|上架成功|已成功上架|發布成功/.test(txt)) {
                        const key = `(頁面提示)::${txt.slice(0, 80)}`;
                        if (!seen.has(key)) {
                            seen.add(key);
                            out.push({label: "(頁面提示)", error: txt.slice(0, 200)});
                        }
                    }
                }
                return out;
            }""",
            await_promise=False,
            timeout=6.0,
        ) or []
    except Exception as e:
        sys.stderr.write(f"[SelfHealing] 收集全頁紅字錯誤失敗: {e}\n")
        return []


GENERIC_WORDS = {
    '全新現貨', '二手近新', '二手出清', '現貨', '全新', '二手', '正版', '日本', '熱賣', '免運',
    '萬代', 'BANDAI', 'TAKARA', 'TOMY', 'SEGA', 'FuRyu', 'T-ARTS',
    '扭蛋', '盒玩', '公仔', '吊飾', '附蛋紙', '附蛋殼',
}

DRAFT_LIST_EXTRACT_JS = """() => {
    const items = [];
    const seen = new Set();
    const rows = Array.from(document.querySelectorAll(".draft-product-list-table-row, .eds-table__row, tr"));
    for (const r of rows) {
        const linkEl = r.querySelector("a[href*='/portal/product/unpublished/'], a[href*='unpublished']");
        const titleEl = linkEl || r.querySelector(".product-name, [class*='title'], a");
        if (linkEl && linkEl.href && !seen.has(linkEl.href)) {
            seen.add(linkEl.href);
            items.push({
                title: titleEl ? titleEl.innerText.trim() : "",
                draft_url: linkEl.href,
                item_id: linkEl.href.split("/").pop()
            });
        }
    }
    if (!items.length) {
        for (const a of Array.from(document.querySelectorAll("a[href*='/portal/product/unpublished/']"))) {
            if (a.href && !seen.has(a.href)) {
                seen.add(a.href);
                items.push({
                    title: (a.innerText || '').trim(),
                    draft_url: a.href,
                    item_id: a.href.split("/").pop()
                });
            }
        }
    }
    return items;
}"""


def _extract_core_keywords(title: str) -> List[str]:
    """剝除【...】狀態框與 GENERIC_WORDS 後萃取完整核心品名關鍵字（不限前 20 字）。"""
    raw = str(title or "").strip()
    if not raw:
        return []
    stripped = re.sub(r"【[^】]*】|\[[^\]]*\]", " ", raw)
    tokens = re.sub(r"[【】\[\]（）()_—\-\s/|,，、。！？!?:：]+", " ", stripped).split()
    generic_lower = {w.lower() for w in GENERIC_WORDS}
    out: List[str] = []
    seen: set = set()
    for tok in tokens:
        if len(tok) < 2:
            continue
        if tok in GENERIC_WORDS or tok.lower() in generic_lower:
            continue
        key = tok.lower()
        if key not in seen:
            seen.add(key)
            out.append(tok)
    return out


def _parse_numeric_item_id(item_id: Any) -> int:
    s = str(item_id or "").strip()
    m = re.search(r"(\d+)", s)
    return int(m.group(1)) if m else -1


def _score_draft_title_match(expected_title: str, draft_title: str) -> tuple:
    """計算預期標題與草稿標題的核心品名重疊分數；無核心關鍵字或零重疊回傳 (0, 0.0)。"""
    kws = _extract_core_keywords(expected_title)
    if not kws:
        return (0, 0.0)
    d_raw = str(draft_title or "").strip()
    if not d_raw:
        return (0, 0.0)
    d_stripped = re.sub(r"【[^】]*】|\[[^\]]*\]", " ", d_raw)
    d_lower = d_stripped.lower()
    hits = sum(1 for kw in kws if kw.lower() in d_lower)
    if hits <= 0:
        return (0, 0.0)
    return (hits, hits / len(kws))


def _select_draft_targets(extracted: List[dict], target_titles: List[str], pre_existing_ids: Optional[set] = None) -> List[dict]:
    """
    草稿箱目標商品定位：
    1. 優先以 pre_existing_ids 差集篩出新增草稿，依數值型 item_id 由大到小排序取前 N 筆。
    2. 對新增 N 筆以剝除通用前綴後的核心品名關鍵字進行一對一精準配對（不限前 20 字）。
    3. 僅當快照差集為空（頁面延遲）時退回全域核心品名匹配，嚴禁僅憑通用前綴命中舊草稿。
    """
    if not extracted:
        return []
    pre_ids = {str(x).strip() for x in (pre_existing_ids or set()) if str(x).strip()}
    new_items = [it for it in extracted if str(it.get("item_id", "")).strip() not in pre_ids]
    new_items_sorted = sorted(new_items, key=lambda it: _parse_numeric_item_id(it.get("item_id")), reverse=True)

    if not target_titles:
        if new_items_sorted:
            return [new_items_sorted[0]]
        return [extracted[0]] if not pre_ids else []

    batch_n = len(target_titles)
    if new_items_sorted:
        candidates = new_items_sorted[:batch_n]
        scored_pairs = []
        for t_idx, tt in enumerate(target_titles):
            for c_idx, cand in enumerate(candidates):
                hits, ratio = _score_draft_title_match(tt, cand.get("title", ""))
                if hits > 0:
                    scored_pairs.append((hits, ratio, _parse_numeric_item_id(cand.get("item_id")), -t_idx, t_idx, c_idx))
        scored_pairs.sort(reverse=True)
        assigned_t: dict = {}
        used_c: set = set()
        for _hits, _ratio, _num_id, _neg_t, t_idx, c_idx in scored_pairs:
            if t_idx not in assigned_t and c_idx not in used_c:
                assigned_t[t_idx] = candidates[c_idx]
                used_c.add(c_idx)
        rem_c = [c for idx, c in enumerate(candidates) if idx not in used_c]
        rem_iter = iter(rem_c)
        ordered: List[dict] = []
        for t_idx in range(batch_n):
            if t_idx in assigned_t:
                ordered.append(assigned_t[t_idx])
            else:
                nxt = next(rem_iter, None)
                if nxt is not None:
                    ordered.append(nxt)
        return ordered

    # 差集為空（例如草稿頁尚未刷新或預檢快照未取得）時，退回全域核心品名匹配（嚴禁僅憑通用前綴命中）
    scored_global = []
    for t_idx, tt in enumerate(target_titles):
        for e_idx, it in enumerate(extracted):
            hits, ratio = _score_draft_title_match(tt, it.get("title", ""))
            if hits > 0:
                scored_global.append((hits, ratio, _parse_numeric_item_id(it.get("item_id")), -t_idx, t_idx, e_idx))
    scored_global.sort(reverse=True)
    assigned_g: dict = {}
    used_e: set = set()
    for _hits, _ratio, _num_id, _neg_t, t_idx, e_idx in scored_global:
        if t_idx not in assigned_g and e_idx not in used_e:
            assigned_g[t_idx] = extracted[e_idx]
            used_e.add(e_idx)
    return [assigned_g[t_idx] for t_idx in range(batch_n) if t_idx in assigned_g]


def _fetch_draft_list_items(draft_session: Any, max_polls: int = 15, poll_interval: float = 0.8) -> List[dict]:
    """前往草稿箱列表並輪詢擷取商品連結與 item_id。"""
    draft_session.navigate("https://seller.shopee.tw/portal/product/list/unpublished/draft", wait_sec=1.5)
    draft_session.wait_for_ready(timeout=12.0)
    _cdp_wait_for_selector(draft_session, "a[href*='/portal/product/unpublished/']", timeout=10.0)

    extracted: List[dict] = []
    for _ in range(max_polls):
        time.sleep(poll_interval)
        extracted = _cdp_eval(
            draft_session,
            DRAFT_LIST_EXTRACT_JS,
            await_promise=False,
            timeout=6.0,
        ) or []
        if extracted:
            break
        is_empty_list = bool(_cdp_eval(
            draft_session,
            r"""() => {
                const txt = (document.body.innerText || '');
                const hasLink = Boolean(document.querySelector("a[href*='/portal/product/unpublished/']"));
                return !hasLink && /尚未刊登\s*\(0\)|無商品|找不到商品|目前沒有商品/.test(txt);
            }""",
            await_promise=False,
            timeout=3.0,
        ))
        if is_empty_list:
            break
    return extracted


def _match_live_product_row(rows: list, expected_title: str, expected_price: Optional[Union[int, float]] = None, claimed_ids: Optional[set] = None) -> Optional[str]:
    """
    架上商品清單精準反查與 item_id 防撞鎖：
    - 優先以正規化完整品名比對（或 >=75% 核心關鍵字命中 + 價格核對）
    - 排除已被同批次其他商品領用的 claimed_ids，杜絕同品牌商品撞號誤認
    """
    used = claimed_ids if claimed_ids is not None else set()
    norm_full = re.sub(r'[\s【】\[\]（）()_—\-]+', '', str(expected_title or '')).lower()
    clean_words = _extract_core_keywords(expected_title)
    expected_price_int = None
    if expected_price is not None:
        try:
            val = int(float(expected_price))
            if val > 0:
                expected_price_int = val
        except Exception:
            pass

    # 第一輪：完整品名精準命中（搭配價格防撞）
    for r in rows:
        text = str(r.get("text", "") or "")
        if "商品診斷" in text and "成效" in text:
            continue
        m = re.search(r"商品 ID[:：\s]+(\d+)", text)
        if not m:
            continue
        cand_id = m.group(1)
        if cand_id in used:
            continue
        row_norm = re.sub(r'[\s【】\[\]（）()_—\-]+', '', text).lower()
        if norm_full and norm_full in row_norm:
            if expected_price_int is not None:
                price_tokens = [int(p.replace(",", "")) for p in re.findall(r"(?:NT\$|\$)\s*([\d,]+)", text)]
                if price_tokens and expected_price_int not in price_tokens:
                    continue
            return cand_id

    # 第二輪：高覆蓋率關鍵字 + 價格雙重核對
    for r in rows:
        text = str(r.get("text", "") or "")
        if "商品診斷" in text and "成效" in text:
            continue
        m = re.search(r"商品 ID[:：\s]+(\d+)", text)
        if not m:
            continue
        cand_id = m.group(1)
        if cand_id in used:
            continue
        if not clean_words:
            continue
        hits = sum(1 for kw in clean_words[:6] if kw in text)
        need = min(len(clean_words[:6]), max(2, int((len(clean_words[:6]) * 0.75) + 0.999)))
        if hits < need:
            continue
        if expected_price_int is not None:
            price_tokens = [int(p.replace(",", "")) for p in re.findall(r"(?:NT\$|\$)\s*([\d,]+)", text)]
            if price_tokens and expected_price_int not in price_tokens:
                continue
        return cand_id
    return None


def upload_excel_to_shopee(excel_path: str, timeout_sec: int = 60, expected_title: Optional[Union[str, List[str]]] = None, expected_meta: Optional[List[dict]] = None) -> dict:
    """
    透過 Chrome-Assistant (純原生 WebSocket CDP，複用 browser-relay) 自動將批次 Excel 上傳至蝦皮賣家中心，
    並即時等待上傳狀態檢核（逾時未見失敗時自動接續前往草稿箱偵測新草稿）、草稿頁必填屬性自愈、離開草稿頁硬門檻驗證與架上商品精準反查。
    expected_meta: [{title, category_id, condition, description, price}]
    """
    excel_p = Path(excel_path).expanduser().resolve()
    if not excel_p.exists():
        raise FileNotFoundError(f"找不到要上傳的 Excel 檔案: {excel_p}")

    cdp_client = ensure_chrome_assistant(port=9223)

    target_titles: List[str] = []
    if isinstance(expected_title, list):
        target_titles = [str(t) for t in expected_title if t]
    elif expected_title:
        target_titles = [str(expected_title)]

    cat_map: dict = {}
    cond_map: dict = {}
    desc_map: dict = {}
    price_map: dict = {}
    stock_map: dict = {}
    for m in (expected_meta or []):
        try:
            t = str(m.get("title", "")).strip()
            c = str(m.get("category_id", "")).strip()
            if t and c:
                cat_map[t[:12]] = c
                cat_map[t] = c
            if t:
                _cond = normalize_condition(m.get("condition", ""), title=t, description=str(m.get("description", "") or ""))
                cond_map[t] = _cond
                cond_map[t[:12]] = _cond
                _desc = str(m.get("description", "") or "")
                if _desc:
                    desc_map[t] = _desc
                    desc_map[t[:12]] = _desc
                if m.get("price") is not None:
                    price_map[t] = m.get("price")
                    price_map[t[:12]] = m.get("price")
                if m.get("stock") is not None:
                    stock_map[t] = m.get("stock")
                    stock_map[t[:12]] = m.get("stock")
        except Exception:
            continue
    with cdp_client.session_lock("shopee-uploader", timeout=60.0):
        upload_tid = cdp_client.create_background_target("about:blank", background=True)
        draft_tid: Optional[str] = None
        pre_existing_ids: set = set()
        try:
            # 匯入前先開啟背景分頁探測既有草稿箱 item_id 快照，供匯入後差集鎖定新增商品
            try:
                draft_tid = cdp_client.create_background_target("about:blank", background=False)
                with cdp_client.connect_target(draft_tid, timeout=20.0) as pre_draft_session:
                    pre_items = _fetch_draft_list_items(pre_draft_session, max_polls=3, poll_interval=0.3)
                    pre_existing_ids = {
                        str(it.get("item_id", "")).strip()
                        for it in pre_items
                        if str(it.get("item_id", "")).strip()
                    }
            except Exception:
                pre_existing_ids = set()

            with cdp_client.connect_target(upload_tid, timeout=30.0) as upload_session:
                upload_session.navigate("https://seller.shopee.tw/portal/product-mass/import/upload", wait_sec=2.0)
                upload_session.wait_for_ready(timeout=15.0)

                cur_url = _get_session_url(upload_session)
                if _is_shopee_login_url(cur_url) or _is_shopee_verification_url(cur_url):
                    logged_in = handle_shopee_login(upload_session)
                    if not logged_in:
                        raise RuntimeError(f"蝦皮賣家中心未登入且驗證未完成（帳密錯誤、未設定或 OTP 等待逾時），目前頁面: {_get_session_url(upload_session)}")
                    upload_session.navigate("https://seller.shopee.tw/portal/product-mass/import/upload", wait_sec=2.0)
                    upload_session.wait_for_ready(timeout=15.0)
                    after_url = _get_session_url(upload_session)
                    if _is_shopee_login_url(after_url) or _is_shopee_verification_url(after_url):
                        raise RuntimeError(f"蝦皮賣家登入後仍被導回登入/驗證頁，請於 Chrome-Assistant 手動完成登入驗證: {after_url}")

                # 確保處於「上傳檔案」頁籤
                try:
                    _cdp_eval(
                        upload_session,
                        """() => {
                            const cands = Array.from(document.querySelectorAll('[role="tab"], .eds-tabs__nav-tab, button, div, span'));
                            const tab = cands.find(el => (el.innerText || '').trim() === '上傳檔案');
                            if (tab) { tab.click(); return true; }
                            return false;
                        }""",
                        await_promise=False,
                        timeout=4.0,
                    )
                    time.sleep(0.8)
                except Exception:
                    pass

                _cdp_set_file_input(upload_session, str(excel_p), selector='input[type="file"]', timeout=15.0)

                start_t = time.perf_counter()
                target_name = excel_p.name
                latest_record = None
                success = False
                failed = False
                timed_out = False

                poll_idx = 0
                while time.perf_counter() - start_t < timeout_sec:
                    time.sleep(0.6)
                    poll_idx += 1
                    try:
                        records = _cdp_eval(
                            upload_session,
                            """() => {
                                const rows = Array.from(document.querySelectorAll('table tbody tr, .eds-table__body-row, .eds-table-body tr, tr'));
                                return rows.map(r => {
                                    const cells = Array.from(r.querySelectorAll('td, .eds-table__cell')).map(c => (c.innerText || '').trim()).filter(Boolean);
                                    const rowTxt = (r.innerText || '').trim();
                                    if (rowTxt && !cells.includes(rowTxt)) cells.push(rowTxt);
                                    return cells;
                                }).filter(arr => arr.length > 0);
                            }""",
                            await_promise=False,
                            timeout=6.0,
                        ) or []
                    except Exception:
                        records = []

                    for rec in records:
                        joined = " ".join(str(c) for c in rec)
                        if target_name in joined or any(target_name in str(col) for col in rec):
                            latest_record = rec
                            if "成功" in joined or any("成功" in str(col) for col in rec):
                                success = True
                            elif "失敗" in joined or any("失敗" in str(col) for col in rec):
                                failed = True
                            break

                    if success or failed:
                        break

                    # 逾 12 秒仍未見紀錄時，主動重整上傳紀錄區塊/重新切換頁籤促發列表刷新
                    if poll_idx in (20, 45, 70):
                        try:
                            _cdp_eval(
                                upload_session,
                                """() => {
                                    const btns = Array.from(document.querySelectorAll('button, [role="button"], [class*="refresh"], [aria-label*="重整"], [aria-label*="刷新"]'));
                                    const refBtn = btns.find(b => /重整|刷新|Refresh/i.test((b.innerText || b.getAttribute('aria-label') || '').trim()));
                                    if (refBtn) { refBtn.click(); return 'refresh'; }
                                    const tabs = Array.from(document.querySelectorAll('[role="tab"], .eds-tabs__nav-tab, button, div, span'));
                                    const upTab = tabs.find(el => (el.innerText || '').trim() === '上傳檔案');
                                    if (upTab) { upTab.click(); return 'tab'; }
                                    return false;
                                }""",
                                await_promise=False,
                                timeout=4.0,
                            )
                        except Exception:
                            pass
                else:
                    timed_out = True
                    sys.stderr.write(f"[ShopeeImport] 批次匯入檢核輪詢達 {timeout_sec}s 逾時（紀錄={latest_record}），主動前往草稿箱偵測接續補填...\n")

            published_products = []
            recovered_from_timeout = False
            if success or (timed_out and not failed):
                try:
                    if not draft_tid:
                        draft_tid = cdp_client.create_background_target("about:blank", background=False)
                    with cdp_client.connect_target(draft_tid, timeout=30.0) as draft_session:
                        extracted = _fetch_draft_list_items(draft_session, max_polls=15, poll_interval=0.8)
                        targets = _select_draft_targets(extracted, target_titles, pre_existing_ids=pre_existing_ids)
                        for prod in targets:
                            product_info = dict(prod)
                            shop_id = (os.getenv("SHOPEE_SHOP_ID") or "").strip()
                            item_id = product_info["item_id"]
                            product_info["shop_id"] = shop_id or None
                            product_info["live_url"] = None
                            product_info["draft_url"] = f"https://seller.shopee.tw/portal/product/unpublished/{item_id}"
                            product_info["product_url"] = product_info["draft_url"]

                            try:
                                if draft_tid and hasattr(cdp_client, "connect_browser"):
                                    with cdp_client.connect_browser(timeout=5.0) as _b_cdp:
                                        _b_cdp.send("Target.activateTarget", {"targetId": draft_tid})
                            except Exception:
                                pass
                            try:
                                draft_session.navigate(product_info["draft_url"], wait_sec=1.5)
                                draft_session.wait_for_ready(timeout=15.0)

                                for _ in range(25):
                                    is_ready = bool(_cdp_eval(
                                        draft_session,
                                        """() => {
                                            const text = document.body.innerText || '';
                                            if (text.includes('讀取中...')) return false;
                                            const inputs = Array.from(document.querySelectorAll('input, textarea'));
                                            const hasFilledTitle = inputs.some(i => i.value && i.value.length >= 5 && (i.placeholder.includes('品牌名稱') || i.className.includes('eds-input') || i.name.includes('name')));
                                            const hasPublishBtn = Array.from(document.querySelectorAll('button')).some(b => b.innerText.trim() === '上架');
                                            return Boolean(hasFilledTitle && hasPublishBtn);
                                        }""",
                                        await_promise=False,
                                        timeout=4.0,
                                    ))
                                    if is_ready:
                                        break
                                    time.sleep(0.8)
                                else:
                                    time.sleep(2.0)

                                item_title = product_info.get("title", "")
                                cat_id = product_info.get("category_id") or cat_map.get(item_title) or cat_map.get(item_title[:12])
                                if cat_id:
                                    product_info["category_id"] = cat_id
                                item_cond = product_info.get("condition") or cond_map.get(item_title) or cond_map.get(item_title[:12])
                                item_desc = product_info.get("description", "") or desc_map.get(item_title) or desc_map.get(item_title[:12]) or ""
                                item_price = product_info.get("price")
                                if item_price is None:
                                    item_price = price_map.get(item_title) or price_map.get(item_title[:12])
                                    product_info["price"] = item_price
                                item_stock = product_info.get("stock")
                                if item_stock is None:
                                    item_stock = stock_map.get(item_title) or stock_map.get(item_title[:12])
                                    product_info["stock"] = item_stock

                                learned_rules, unresolved = auto_fill_unresolved_attributes(
                                    draft_session, item_title, category_id=cat_id, condition=item_cond, product_description=item_desc, price=item_price, stock=item_stock
                                )
                                if learned_rules:
                                    product_info["learned_rules"] = learned_rules
                                if unresolved:
                                    product_info["unresolved_fields"] = unresolved

                                time.sleep(1.2)
                                _dismiss_blocking_modals(draft_session)

                                last_toast_msgs: List[str] = []
                                last_toast_fields: List[str] = []
                                last_field_errs: list = []

                                def _run_publish_attempt(round_num: int, poll_steps: int, allow_heal: bool) -> bool:
                                    nonlocal last_toast_msgs, last_toast_fields, last_field_errs, unresolved
                                    _dismiss_blocking_modals(draft_session)
                                    btn = _locate_publish_button(draft_session)
                                    if btn is None or btn.count() == 0:
                                        return False
                                    try:
                                        btn.scroll_into_view_if_needed()
                                        btn.click()
                                    except Exception as click_err:
                                        sys.stderr.write(f"[Publish] 第 {round_num} 輪點擊上架失敗: {click_err}\n")
                                        time.sleep(1.0)
                                        return False

                                    sys.stderr.write(f"[Publish] 第 {round_num}/3 輪點擊上架，等待結果...\n")
                                    round_toast_msgs: List[str] = []
                                    round_toast_fields: List[str] = []
                                    for _ in range(poll_steps):
                                        time.sleep(0.8)
                                        _dismiss_blocking_modals(draft_session)
                                        if _is_publish_succeeded(draft_session):
                                            product_info["is_published"] = True
                                            product_info["status"] = "published"
                                            return True
                                        snap_toast = _collect_toast_errors(draft_session)
                                        for m in snap_toast.get("messages", []):
                                            if m not in round_toast_msgs:
                                                round_toast_msgs.append(m)
                                        for fn in snap_toast.get("fields", []):
                                            if fn not in round_toast_fields:
                                                round_toast_fields.append(fn)

                                    end_toast = _collect_toast_errors(draft_session)
                                    for m in end_toast.get("messages", []):
                                        if m not in round_toast_msgs:
                                            round_toast_msgs.append(m)
                                    for fn in end_toast.get("fields", []):
                                        if fn not in round_toast_fields:
                                            round_toast_fields.append(fn)

                                    last_toast_msgs = round_toast_msgs
                                    last_toast_fields = round_toast_fields
                                    last_field_errs = _collect_field_errors(draft_session)
                                    clicked_edit = _click_edit_now_button(draft_session)

                                    diag_fields: List[str] = []
                                    for fn in round_toast_fields + [
                                        str(e.get("label") or "").strip()
                                        for e in last_field_errs
                                        if e.get("label") not in ("(未知欄位)", "(頁面提示)")
                                    ]:
                                        if fn and fn not in diag_fields:
                                            diag_fields.append(fn)

                                    sys.stderr.write(
                                        f"[SelfHealing] 第 {round_num} 輪上架被擋：Toast點名={round_toast_fields}, "
                                        f"紅字欄位={len(last_field_errs)}, 立即編輯={clicked_edit}\n"
                                    )
                                    if allow_heal:
                                        round_learned, round_open = auto_fill_unresolved_attributes(
                                            draft_session,
                                            item_title,
                                            category_id=cat_id,
                                            condition=item_cond,
                                            product_description=item_desc,
                                            price=item_price,
                                            stock=item_stock,
                                            extra_required_fields=diag_fields or None,
                                        )
                                        if round_learned:
                                            learned_rules.update(round_learned)
                                            product_info["learned_rules"] = learned_rules
                                        unresolved = round_open
                                        product_info["unresolved_fields"] = round_open
                                        time.sleep(0.8)
                                    return False

                                if not _run_publish_attempt(1, poll_steps=18, allow_heal=True):
                                    for _retry in range(2):
                                        if product_info.get("is_published"):
                                            break
                                        _dismiss_blocking_modals(draft_session)
                                        if _run_publish_attempt(_retry + 2, poll_steps=15, allow_heal=(_retry == 0)):
                                            break

                                if not product_info.get("is_published"):
                                    if last_toast_msgs:
                                        product_info["toast_errors"] = last_toast_msgs
                                    if last_toast_fields:
                                        product_info["toast_fields"] = last_toast_fields
                                    if last_field_errs:
                                        product_info["field_errors"] = last_field_errs
                                        product_info["pending_reason"] = "；".join(
                                            f"【{e.get('label')}】{e.get('error')}" for e in last_field_errs[:5]
                                        )
                                        if last_toast_fields:
                                            t_labels = "、".join(f"【{fn}】" for fn in last_toast_fields[:5])
                                            product_info["pending_reason"] += f"（Toast點名：{t_labels}）"
                                        if unresolved:
                                            labels = "、".join(f"【{f.get('label')}】" for f in unresolved[:5])
                                            product_info["pending_reason"] += f"（未填欄位：{labels}）"
                                    elif last_toast_msgs:
                                        product_info["pending_reason"] = "；".join(last_toast_msgs[:3])
                                    else:
                                        err_tip = _cdp_eval(
                                            draft_session,
                                            r"""() => {
                                                const tip = document.querySelector(".product-edit__submit-bottom-tip, .eds-message");
                                                return tip ? tip.innerText.trim() : null;
                                            }""",
                                            await_promise=False,
                                            timeout=4.0,
                                        )
                                        product_info["pending_reason"] = err_tip
                                    shot = _screenshot_evidence(draft_session, excel_p.stem, str(item_id))
                                    if shot:
                                        product_info["evidence_screenshot"] = shot
                                    product_info["is_published"] = False

                                if product_info.get("is_published") and learned_rules:
                                    sys.stderr.write(f"[SelfHealing] 技能庫已自主演進！新增規則已固化至分類 {cat_id or '_global'}: {learned_rules}\n")
                            except Exception as pub_err:
                                product_info["auto_publish_error"] = str(pub_err)

                            published_products.append(product_info)

                        # 架上商品精準反查與 item_id 防撞鎖
                        claimed_live_ids: set = set()
                        for product_info in published_products:
                            if not product_info.get("is_published"):
                                continue
                            check_title = product_info.get("title", "")
                            if not check_title:
                                continue
                            expected_price = product_info.get("price") or price_map.get(check_title) or price_map.get(check_title[:12])
                            clean_words = _extract_core_keywords(check_title)
                            distinct_words = [w for w in clean_words if len(w) >= 3]
                            search_kw = distinct_words[0] if distinct_words else (clean_words[0] if clean_words else "")
                            search_urls = [
                                f"https://seller.shopee.tw/portal/product/list/live/all?operationSortBy=ctime_desc&searchKey={urllib.parse.quote(search_kw)}" if search_kw else None,
                                "https://seller.shopee.tw/portal/product/list/live/all?operationSortBy=ctime_desc"
                            ]
                            search_urls = [u for u in search_urls if u]

                            matched_live_id = None
                            for surl in search_urls:
                                if matched_live_id:
                                    break
                                for _ in range(3):
                                    time.sleep(1.0)
                                    try:
                                        draft_session.navigate(surl, wait_sec=1.2)
                                        draft_session.wait_for_ready(timeout=10.0)
                                        live_rows = _cdp_eval(
                                            draft_session,
                                            """() => {
                                                const rows = Array.from(document.querySelectorAll('tbody tr, .product-item, .eds-table__body-row, .shopee-table-row, [class*="product-row"]'));
                                                return rows.map(r => ({ text: r.innerText || '' }));
                                            }""",
                                            await_promise=False,
                                            timeout=6.0,
                                        ) or []
                                        live_id = _match_live_product_row(
                                            live_rows,
                                            expected_title=check_title,
                                            expected_price=expected_price,
                                            claimed_ids=claimed_live_ids,
                                        )
                                        if live_id:
                                            matched_live_id = live_id
                                            claimed_live_ids.add(live_id)
                                            break
                                    except Exception:
                                        pass

                            if matched_live_id:
                                product_info["item_id"] = matched_live_id
                                product_info["live_url"] = (
                                    f"https://shopee.tw/product/{shop_id}/{matched_live_id}" if shop_id
                                    else f"https://seller.shopee.tw/portal/product/{matched_live_id}"
                                )
                                product_info["is_published"] = True
                                product_info["status"] = "published"
                                product_info["pending_reason"] = None
                            else:
                                product_info["is_published"] = False
                                product_info["status"] = "draft_pending"
                                if not product_info.get("pending_reason"):
                                    product_info["pending_reason"] = "商品尚未在架上商品清單出現，可能仍在草稿審核或待手動處理"
                except Exception as e:
                    published_products.append({"error": str(e)})

            if not success and timed_out and not failed:
                valid_drafts = [p for p in published_products if isinstance(p, dict) and p.get("item_id")]
                if valid_drafts:
                    success = True
                    recovered_from_timeout = True

            res = {
                "status": "success" if success else ("failed" if failed else "uploaded_pending"),
                "file": str(excel_p),
                "record": latest_record,
                "unpublished_url": "https://seller.shopee.tw/portal/product/list/unpublished/draft",
            }
            if recovered_from_timeout:
                res["recovered_from_timeout"] = True
            res["products"] = published_products
            if published_products:
                res["product"] = published_products[0]
                first_p = published_products[0]
                if "draft_url" in first_p:
                    res["product_url"] = first_p.get("draft_url")
                    res["draft_url"] = first_p.get("draft_url")
                    res["item_id"] = first_p.get("item_id")
                    res["live_url"] = first_p.get("live_url")
        finally:
            try:
                cdp_client.close_target(upload_tid)
            except Exception:
                pass
            if draft_tid:
                try:
                    cdp_client.close_target(draft_tid)
                except Exception:
                    pass

    _cleanup_shopee_cdp_targets()
    return res


def _cleanup_shopee_cdp_targets(cdp_url: str = "http://127.0.0.1:9223") -> None:
    """關閉所有 shopee.tw 相關之 page / shared_worker / iframe，僅留空白頁保活，並執行分頁 GC"""
    try:
        from browser_relay import ChromeAssistantClient
        client = ChromeAssistantClient(port=9223)
        client.cleanup_domain_targets(("shopee.tw", "shopeemobile.com"))
        client.gc_tabs(max_tabs=8)
    except Exception:
        pass


def inspect_batch_excel(excel_path: str):
    p = Path(excel_path).expanduser().resolve()
    if not p.exists():
        raise FileNotFoundError(f"找不到檔案: {p}")

    with zipfile.ZipFile(p, "r") as z:
        ns = {"main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        ss_xml = ET.fromstring(z.read("xl/sharedStrings.xml"))
        shared_strings = [
            "".join([t.text or "" for t in si.findall(".//main:t", ns)])
            for si in ss_xml.findall(".//main:si", ns)
        ]
        ws_xml = ET.fromstring(z.read("xl/worksheets/sheet2.xml"))
        rows_out = []
        for r in ws_xml.findall(".//main:row", ns):
            r_num = int(r.attrib.get("r", "0"))
            if r_num < 7:
                continue
            vals = {}
            for c in r.findall("main:c", ns):
                col = "".join([ch for ch in c.attrib.get("r", "") if ch.isalpha()])
                t = c.attrib.get("t")
                v_el = c.find("main:v", ns)
                if v_el is not None and v_el.text is not None:
                    vals[col] = shared_strings[int(v_el.text)] if t == "s" else v_el.text
            if vals:
                rows_out.append({"row": r_num, "cells": vals})
    return rows_out


def main():
    parser = argparse.ArgumentParser(description="Shopee Seller Batch Excel & Staging Tool")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # 1. search-category
    p_cat = subparsers.add_parser("search-category", help="搜尋台灣蝦皮官方分類 ID")
    p_cat.add_argument("keywords", nargs="+", help="商品關鍵字（可多個）")
    p_cat.add_argument("--limit", type=int, default=10, help="回傳筆數上限")

    # 2. stage-add (加入待上架暫存區)
    p_sadd = subparsers.add_parser("stage-add", help="將單筆或多筆商品加入本批次暫存區（支援分多次對話累積）")
    p_sadd.add_argument("payload", help="JSON 格式的單筆商品物件或商品陣列")
    p_sadd.add_argument("--no-upload-images", action="store_true", help="暫存時不上傳本機圖片")

    # 3. stage-list (查看暫存區)
    subparsers.add_parser("stage-list", help="查看目前暫存區已累積的所有待上架商品")

    # 4. stage-update (更新暫存區指定商品)
    p_supd = subparsers.add_parser("stage-update", help="修改暫存區第 N 筆商品（1-based 序號）")
    p_supd.add_argument("index", type=int, help="要修改的商品序號 (從 1 開始)")
    p_supd.add_argument("patch", help="要更新的欄位 JSON 物件 (例如 '{\"price\": 400}')")

    # 5. stage-remove (移除暫存區指定商品)
    p_srem = subparsers.add_parser("stage-remove", help="移除暫存區第 N 筆商品（1-based 序號）")
    p_srem.add_argument("index", type=int, help="要移除的商品序號 (從 1 開始)")

    # 6. stage-clear (清空暫存區)
    subparsers.add_parser("stage-clear", help="清空目前暫存區的所有商品")

    # 7. stage-export (將暫存區一鍵打包成全新 Excel 並自動清空暫存)
    p_sexp = subparsers.add_parser("stage-export", help="將暫存區所有商品打包產出為單一全新 Excel 檔，並自動清空暫存區")
    p_sexp.add_argument("--output", "-o", help="指定輸出 .xlsx 路徑（預設 ~/Desktop/Shopee_Batch_YYYYMMDD_HHMMSS.xlsx）")
    p_sexp.add_argument("--keep", action="store_true", help="產檔後保留暫存區不清空（預設會自動清空以確保下次為新批次）")
    p_sexp.add_argument("--upload", action="store_true", help="產檔後自動透過 Chrome-Assistant 上傳至蝦皮賣家中心")

    # 8. upload-image
    p_img = subparsers.add_parser("upload-image", help="壓縮本機圖片並上傳至臨時圖床取得直連 URL")
    p_img.add_argument("images", nargs="+", help="本機圖片路徑")

    # 9. upload-batch (直接上傳現有 Excel)
    p_upb = subparsers.add_parser("upload-batch", help="將現有批次 Excel 檔案上傳至蝦皮賣家中心（需先在 Chrome-Assistant 登入）")
    p_upb.add_argument("excel_path", help="Excel 檔案路徑")
    p_upb.add_argument("--timeout", type=int, default=60, help="等待上傳檢核超時秒數 (預設 60)")

    # 10. upload-direct (一步到位：單次直接打包上傳並取得商品連結)
    p_upd = subparsers.add_parser("upload-direct", help="單次直接生成 Excel、自動上傳蝦皮賣家中心並擷取商品連結（一步到位，單對話即上傳）")
    p_upd.add_argument("payload", nargs="?", help="JSON 格式的單筆商品物件或包含 items 的陣列")
    p_upd.add_argument("--input-file", "-i", help="從 JSON 檔案讀取商品資料")
    p_upd.add_argument("--output", "-o", help="指定輸出 .xlsx 路徑")
    p_upd.add_argument("--timeout", type=int, default=60, help="等待上傳檢核超時秒數 (預設 60)")
    p_gen = subparsers.add_parser("generate-batch", help="單次直接生成全新批次的蝦皮上架 Excel 檔案")
    p_gen.add_argument("payload", nargs="?", help="JSON 格式的商品陣列或包含 items 的物件")
    p_gen.add_argument("--input-file", "-i", help="從 JSON 檔案讀取商品資料")
    p_gen.add_argument("--output", "-o", help="指定輸出 .xlsx 路徑")
    p_gen.add_argument("--no-upload-images", action="store_true", help="不上傳本機圖片")
    p_gen.add_argument("--upload", action="store_true", help="產檔後自動透過 Chrome-Assistant 上傳至蝦皮賣家中心")

    # 12. inspect-batch
    p_ins = subparsers.add_parser("inspect-batch", help="檢視產出的蝦皮批次 Excel 檔案內容")
    p_ins.add_argument("excel_path", help="Excel 檔案路徑")

    # 13. async-upload (非同步秒級委派背景上架)
    p_async = subparsers.add_parser("async-upload", help="非同步委派背景上架任務 (Fast Handoff，秒級釋放，透過 Telegram 推播完成通知)")
    p_async.add_argument("--payload", help="JSON 格式的單筆商品物件或包含 items 的陣列")
    p_async.add_argument("--payload-file", "--input-file", "-i", dest="payload_file", help="從 JSON 檔案讀取商品資料")

    # 14. task-status (查詢上架任務狀態)
    p_stat = subparsers.add_parser("task-status", help="查詢背景上架任務狀態與快取結果")
    p_stat.add_argument("task_id", help="TaskManager 任務識別碼 (task_YYYYMMDD_HHMMSS)")

    # 15. fetch-cover (自動搜尋官方/高畫質宣傳首圖)
    p_cover = subparsers.add_parser("fetch-cover", help="自動搜尋並下載官方/高畫質商品宣傳首圖")
    p_cover.add_argument("query", help="搜尋關鍵字（品牌、系列、型號、品名）")
    p_cover.add_argument("--limit", type=int, default=2, help="最多下載張數（預設 2）")
    p_cover.add_argument("--out-dir", default=str(PROJECT_ROOT / "data" / "downloaded_images"), help="圖片儲存目錄")
    p_cover.add_argument("--min-dim", type=int, default=400, help="最小寬高像素（預設 400）")

    args = parser.parse_args()

    if args.command == "search-category":
        matches = search_categories(args.keywords, limit=args.limit)
        print(json.dumps({"count": len(matches), "categories": matches}, ensure_ascii=False, indent=2))

    elif args.command == "stage-add":
        data = json.loads(args.payload)
        if isinstance(data, dict):
            new_items = data.get("items", [data])
        elif isinstance(data, list):
            new_items = data
        else:
            raise ValueError("payload 必須為 JSON 物件或陣列")

        queue = load_staging_queue()
        added = []
        for raw_item in new_items:
            prepared = normalize_and_prepare_item(raw_item, upload_images=not args.no_upload_images)
            queue.append(prepared)
            added.append(prepared["title"])

        save_staging_queue(queue)
        res = format_staging_summary(queue)
        res["status"] = "staged"
        res["just_added"] = added
        print(json.dumps(res, ensure_ascii=False, indent=2))

    elif args.command == "stage-list":
        queue = load_staging_queue()
        res = format_staging_summary(queue)
        res["status"] = "ok"
        print(json.dumps(res, ensure_ascii=False, indent=2))

    elif args.command == "stage-update":
        queue = load_staging_queue()
        idx = args.index - 1
        if idx < 0 or idx >= len(queue):
            raise IndexError(f"序號 {args.index} 超出目前暫存區範圍 (共 {len(queue)} 筆)")
        patch = json.loads(args.patch)
        merged = dict(queue[idx])
        merged.update(patch)
        queue[idx] = normalize_and_prepare_item(merged, upload_images=True)
        save_staging_queue(queue)
        res = format_staging_summary(queue)
        res["status"] = "updated"
        res["updated_index"] = args.index
        print(json.dumps(res, ensure_ascii=False, indent=2))

    elif args.command == "stage-remove":
        queue = load_staging_queue()
        idx = args.index - 1
        if idx < 0 or idx >= len(queue):
            raise IndexError(f"序號 {args.index} 超出目前暫存區範圍 (共 {len(queue)} 筆)")
        removed = queue.pop(idx)
        save_staging_queue(queue)
        res = format_staging_summary(queue)
        res["status"] = "removed"
        res["removed_title"] = removed.get("title", "")
        print(json.dumps(res, ensure_ascii=False, indent=2))

    elif args.command == "stage-clear":
        save_staging_queue([])
        print(json.dumps({"status": "cleared", "staged_count": 0}, ensure_ascii=False, indent=2))

    elif args.command == "stage-export":
        queue = load_staging_queue()
        if not queue:
            raise ValueError("目前暫存區是空的，沒有可匯出的待上架商品！請先透過 stage-add 加入商品。")
        res = export_items_to_excel(queue, output_arg=args.output, upload_images=True)
        if not args.keep:
            save_staging_queue([])
            res["staging_cleared"] = True
        else:
            res["staging_cleared"] = False

        if args.upload:
            upload_res = upload_excel_to_shopee(res["output_file"])
            res["upload_result"] = upload_res
            if "product_url" in upload_res:
                res["product_url"] = upload_res["product_url"]
                res["draft_url"] = upload_res.get("draft_url")
                res["live_url"] = upload_res.get("live_url")
                res["item_id"] = upload_res.get("item_id")

        print(json.dumps(res, ensure_ascii=False, indent=2))

    elif args.command == "upload-image":
        results = []
        for img_path in args.images:
            url = upload_image_to_public_url(img_path)
            results.append({"path": img_path, "url": url})
        print(json.dumps({"uploaded": results}, ensure_ascii=False, indent=2))

    elif args.command == "upload-batch":
        res = upload_excel_to_shopee(args.excel_path, timeout_sec=args.timeout)
        print(json.dumps(res, ensure_ascii=False, indent=2))

    elif args.command == "upload-direct":
        if args.input_file:
            with open(Path(args.input_file).expanduser(), "r", encoding="utf-8") as f:
                data = json.load(f)
        elif args.payload:
            data = json.loads(args.payload)
        else:
            raise ValueError("請提供 JSON payload 或 --input-file")

        items = data.get("items", data) if isinstance(data, dict) else data
        if isinstance(items, dict):
            items = [items]
        if not isinstance(items, list) or len(items) == 0:
            raise ValueError("商品資料 (items) 必須為非空物件或陣列")

        excel_res = export_items_to_excel(items, output_arg=args.output, upload_images=True)
        upload_res = upload_excel_to_shopee(excel_res["output_file"], timeout_sec=args.timeout)

        out = {
            "status": upload_res.get("status"),
            "is_published": upload_res.get("product", {}).get("is_published", False),
            "pending_reason": upload_res.get("product", {}).get("pending_reason"),
            "excel_file": excel_res["output_file"],
            "total_items": len(items),
            "items_summary": excel_res.get("items", []),
            "product_url": upload_res.get("product_url"),
            "draft_url": upload_res.get("draft_url"),
            "live_url": upload_res.get("live_url"),
            "item_id": upload_res.get("item_id"),
            "upload_record": upload_res.get("record"),
            "unpublished_url": upload_res.get("unpublished_url")
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))

    elif args.command == "generate-batch":
        if args.input_file:
            with open(Path(args.input_file).expanduser(), "r", encoding="utf-8") as f:
                data = json.load(f)
        elif args.payload:
            data = json.loads(args.payload)
        else:
            raise ValueError("請提供 JSON payload 或 --input-file")

        items = data.get("items", data) if isinstance(data, dict) else data
        if not isinstance(items, list) or len(items) == 0:
            raise ValueError("商品清單 (items) 必須為非空陣列")

        res = export_items_to_excel(items, output_arg=args.output, upload_images=not args.no_upload_images)
        if args.upload:
            upload_res = upload_excel_to_shopee(res["output_file"])
            res["upload_result"] = upload_res
            if "product_url" in upload_res:
                res["product_url"] = upload_res["product_url"]
                res["draft_url"] = upload_res.get("draft_url")
                res["live_url"] = upload_res.get("live_url")
                res["item_id"] = upload_res.get("item_id")

        print(json.dumps(res, ensure_ascii=False, indent=2))

    elif args.command == "inspect-batch":
        rows = inspect_batch_excel(args.excel_path)
        print(json.dumps({"file": args.excel_path, "rows": rows}, ensure_ascii=False, indent=2))

    elif args.command == "async-upload":
        if args.payload_file:
            with open(Path(args.payload_file).expanduser(), "r", encoding="utf-8") as f:
                data = json.load(f)
        elif args.payload:
            data = json.loads(args.payload)
        else:
            raise ValueError("請提供 JSON payload 或 --payload-file")

        items = data.get("items", data) if isinstance(data, dict) else data
        if isinstance(items, dict):
            items = [items]
        if not isinstance(items, list) or len(items) == 0:
            raise ValueError("商品資料 (items) 必須為非空物件或陣列")

        tasks_dir = PROJECT_ROOT / "data" / "shopee_tasks"
        tasks_dir.mkdir(parents=True, exist_ok=True)

        task_id = f"task_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}"
        payload_path = tasks_dir / f"{task_id}_payload.json"
        with open(payload_path, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)

        from task_manager import TaskManager
        tm = TaskManager()
        worker_script = Path(__file__).resolve().parent / "shopee_worker.py"
        spawn_res = tm.spawn(
            name=f"shopee_upload_{task_id}",
            script=str(worker_script),
            args=["--payload-file", str(payload_path), "--task-id", task_id],
            ttl_minutes=15,
            notify="ios",
            sync_memory=True,
        )

        first_item = items[0]
        out = {
            "status": "spawned",
            "task_id": task_id,
            "pid": spawn_res.get("pid"),
            "log_file": spawn_res.get("log_file"),
            "title": first_item.get("title", ""),
            "price": first_item.get("price", 0),
            "estimated_completion_sec": 20
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))

    elif args.command == "task-status":
        tasks_dir = PROJECT_ROOT / "data" / "shopee_tasks"
        cache_file = tasks_dir / f"{args.task_id}.json"
        if cache_file.exists():
            with open(cache_file, "r", encoding="utf-8") as f:
                res = json.load(f)
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            from task_manager import TaskManager, is_pid_alive
            tm = TaskManager()
            tasks = tm._load_tasks()
            matched = next((t for t in tasks if t["task_id"] == args.task_id), None)
            if matched and is_pid_alive(matched.get("pid", -1)):
                log_path = Path(matched.get("log_file", ""))
                recent_log = ""
                if log_path.exists():
                    with open(log_path, "r", encoding="utf-8") as lf:
                        recent_log = "".join(lf.readlines()[-5:])
                print(json.dumps({
                    "task_id": args.task_id,
                    "status": "running",
                    "pid": matched.get("pid"),
                    "recent_log": recent_log.strip()
                }, ensure_ascii=False, indent=2))
            else:
                print(json.dumps({
                    "task_id": args.task_id,
                    "status": "not_found",
                    "message": "查無此任務快取檔，可能未曾啟動或已清除"
                }, ensure_ascii=False, indent=2))

    elif args.command == "fetch-cover":
        covers = fetch_best_cover_images(args.query, limit=args.limit, save_dir=args.out_dir, min_dim=args.min_dim)
        print(json.dumps({"count": len(covers), "covers": covers}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
