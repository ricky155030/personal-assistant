"""HTML Widget 與圖片連結區塊抽取與串流過濾工具。

支援從助理回覆中抽取 `<widget_html>...</widget_html>`（或 ```widget-html ... ```）
以及 `<image_urls>...</image_urls>`（或 ```image-urls ... ```）區塊，
確保語音 TTS 與對話純文字氣泡不被標籤原始碼干擾，並將結果放入 metadata。
"""
import json
import re
from typing import List, Optional, Tuple

_WIDGET_HTML_TAG_RE = re.compile(r"<widget_html>\s*(.*?)\s*</widget_html>", re.IGNORECASE | re.DOTALL)
_WIDGET_HTML_FENCE_RE = re.compile(r"```widget-html\s*(.*?)\s*```", re.IGNORECASE | re.DOTALL)
_IMAGE_URLS_TAG_RE = re.compile(r"<image_urls>\s*(.*?)\s*</image_urls>", re.IGNORECASE | re.DOTALL)
_IMAGE_URLS_FENCE_RE = re.compile(r"```image-urls\s*(.*?)\s*```", re.IGNORECASE | re.DOTALL)
_MD_IMAGE_OR_LINK_RE = re.compile(r"^!?\[[^\]]*\]\(\s*([^\s)]+)(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)$")

_CODE_SEGMENT_RE = re.compile(r"(```[\s\S]*?(?:```|$)|`[^`\n]+`)")
_VALID_URL_PREFIXES = ("http://", "https://", "/static/", "/reports/")
_IMAGE_EXT_RE = re.compile(r"\.(?:jpe?g|png|webp|gif)(?:[?#][^\s)]*)?$", re.IGNORECASE)
_INNER_MD_LINK_RE = re.compile(
    r"\[[^\]]*\]\(\s*<?((?:https?://|/static/|/reports/)[^\s>)]+)>?(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)"
)
_BROKEN_JOIN_URL_RE = re.compile(
    r"\]\(\s*<?((?:https?://|/static/|/reports/)[^\s>)]+)>?(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)\s*$"
)
_BARE_IMAGE_URL_RE = re.compile(
    r"(?<![(\w\"'=])<?((?:https?://[^\s<>()\[\]\"']+|(?:/static/|/reports/)[^\s<>()\[\]\"']+?)\.(?:jpe?g|png|webp|gif)(?:[?#][^\s<>()\[\]\"']*)?)>?",
    re.IGNORECASE,
)
_EMPTY_BULLET_LINE_RE = re.compile(r"^[ \t]*(?:[-*+]|\d+\.)[ \t]*$")

_OPEN_TAGS = ("<widget_html>", "```widget-html", "<image_urls>", "```image-urls")
_CLOSE_TAGS = {
    "<widget_html>": "</widget_html>",
    "```widget-html": "```",
    "<image_urls>": "</image_urls>",
    "```image-urls": "```",
}


def _is_valid_url(url: str) -> bool:
    return url.startswith(_VALID_URL_PREFIXES)


def _is_image_url(url: str) -> bool:
    return _is_valid_url(url) and bool(_IMAGE_EXT_RE.search(url))


def _transform_outside_code(text: str, transform_fn) -> str:
    """僅對圍欄程式碼區塊 (```...```) 與行內代碼 (`...`) 以外的段落套用轉換。"""
    if not text:
        return text
    parts = _CODE_SEGMENT_RE.split(text)
    out: List[str] = []
    for idx, part in enumerate(parts):
        if idx % 2 == 1:
            out.append(part)
        else:
            out.append(transform_fn(part))
    return "".join(out)


def _extract_target_url(raw_target: str) -> Optional[str]:
    """從 (...) 目標字串中還原單一乾淨 URL（處理巢狀連結與中途切斷重包）。"""
    target = raw_target.strip()
    if not target:
        return None

    # 1. 內含完整巢狀 Markdown 連結：[...](url) 或 prefix[...](url)
    inner_matches = list(_INNER_MD_LINK_RE.finditer(target))
    if inner_matches:
        candidate = inner_matches[-1].group(1).strip()
        if _is_valid_url(candidate):
            return candidate

    # 2. 中途切斷重包：url_part](url)
    broken_match = _BROKEN_JOIN_URL_RE.search(target)
    if broken_match:
        candidate = broken_match.group(1).strip()
        if _is_valid_url(candidate):
            return candidate

    return None


def _scan_markdown_links(segment: str, on_link) -> str:
    """掃描非程式碼區段中的 Markdown 連結/圖片並透過 on_link(is_image, label, target, full_raw) 處理。"""
    n = len(segment)
    i = 0
    out: List[str] = []

    while i < n:
        # 偵測 [[label](url1)](url2) 雙層方括號包覆
        if segment[i] == "[" and i + 1 < n and segment[i + 1] == "[":
            inner_start = i + 1
            close_inner = segment.find("]", inner_start + 1)
            if close_inner != -1 and close_inner + 1 < n and segment[close_inner + 1] == "(":
                depth = 1
                p = close_inner + 2
                while p < n and depth > 0:
                    if segment[p] == "(":
                        depth += 1
                    elif segment[p] == ")":
                        depth -= 1
                    p += 1
                if depth == 0 and p < n and segment[p] == "]" and p + 1 < n and segment[p + 1] == "(":
                    depth2 = 1
                    p2 = p + 2
                    while p2 < n and depth2 > 0:
                        if segment[p2] == "(":
                            depth2 += 1
                        elif segment[p2] == ")":
                            depth2 -= 1
                        p2 += 1
                    if depth2 == 0:
                        label = segment[inner_start + 1 : close_inner]
                        inner_target = segment[close_inner + 2 : p - 1]
                        cleaned_inner = _extract_target_url(inner_target) or inner_target.strip().strip("<>")
                        if _is_valid_url(cleaned_inner):
                            collapsed = f"[{label}]({cleaned_inner})"
                            replacement = on_link(False, label, cleaned_inner, collapsed)
                            out.append(replacement)
                            i = p2
                            continue

        is_image = False
        bracket_start = i
        if segment[i] == "!" and i + 1 < n and segment[i + 1] == "[":
            is_image = True
            bracket_start = i + 1
        elif segment[i] != "[":
            out.append(segment[i])
            i += 1
            continue

        # 尋找配對的 ]（允許內部含單層 ![alt](url) 以支援 [![alt](img)](link)）
        j = bracket_start + 1
        bracket_depth = 1
        valid_label = True
        while j < n and bracket_depth > 0:
            ch = segment[j]
            if ch == "\n" and j + 1 < n and segment[j + 1] == "\n":
                valid_label = False
                break
            if ch == "\\" and j + 1 < n:
                j += 2
                continue
            if ch == "[":
                bracket_depth += 1
            elif ch == "]":
                bracket_depth -= 1
                if bracket_depth == 0:
                    break
            j += 1

        if not valid_label or bracket_depth != 0 or j + 1 >= n or segment[j + 1] != "(":
            out.append(segment[i])
            i += 1
            continue

        label = segment[bracket_start + 1 : j]
        paren_start = j + 1
        k = paren_start + 1
        paren_depth = 1
        while k < n and paren_depth > 0:
            ch = segment[k]
            if ch == "\n":
                break
            if ch == "(":
                paren_depth += 1
            elif ch == ")":
                paren_depth -= 1
                if paren_depth == 0:
                    k += 1
                    break
            k += 1

        # 若遇中途切斷導致括號差一層（如 [title](url](url)），嘗試收尾到行末右括號
        if paren_depth == 1:
            line_end = segment.find("\n", paren_start + 1)
            if line_end == -1:
                line_end = n
            raw_slice = segment[paren_start + 1 : line_end]
            if raw_slice.endswith(")") and _extract_target_url(raw_slice):
                full_raw = segment[i:line_end]
                out.append(on_link(is_image, label, raw_slice, full_raw))
                i = line_end
                continue

        if paren_depth != 0:
            out.append(segment[i])
            i += 1
            continue

        target = segment[paren_start + 1 : k - 1]
        full_raw = segment[i:k]
        out.append(on_link(is_image, label, target, full_raw))
        i = k

    return "".join(out)


def sanitize_markdown_links(text: str) -> str:
    """還原串流自動超連結造成的畸形巢狀連結與中途切斷重包語法，避開程式碼區塊與行內代碼。"""
    if not text:
        return text

    def _sanitize_segment(segment: str) -> str:
        def _on_link(is_image: bool, label: str, target: str, full_raw: str) -> str:
            restored = _extract_target_url(target)
            if restored:
                prefix = "!" if is_image else ""
                return f"{prefix}[{label}]({restored})"
            return full_raw

        result = segment
        for _ in range(3):
            updated = _scan_markdown_links(result, _on_link)
            if updated == result:
                break
            result = updated
        return result

    return _transform_outside_code(text, _sanitize_segment)


def _strip_url_wrappers(raw_item: str) -> str:
    """剝除 Markdown 圖片/連結語法（含可選 title）或尖括號 `<url>` 包裝，提取內部目標網址。"""
    item = raw_item.strip()
    if not item:
        return ""

    md_match = _MD_IMAGE_OR_LINK_RE.match(item)
    if md_match:
        item = md_match.group(1).strip()

    if item.startswith("<") and item.endswith(">") and len(item) > 2:
        item = item[1:-1].strip()

    return item


def _parse_image_url_block(raw: str) -> List[str]:
    """解析單一 <image_urls> 區塊內的 URL（支援 JSON 陣列或逐行/逗號分隔）。"""
    content = (raw or "").strip()
    if not content:
        return []

    candidates: List[str] = []
    if content.startswith("["):
        try:
            parsed = json.loads(content)
            if isinstance(parsed, list):
                candidates.extend(str(item).strip() for item in parsed if item)
        except Exception:
            pass

    if not candidates:
        for line in content.splitlines():
            for part in line.split(","):
                item = part.strip().lstrip("-•* ").strip().strip('"').strip("'")
                if item:
                    candidates.append(item)

    valid: List[str] = []
    seen = set()
    for candidate in candidates:
        url = _strip_url_wrappers(candidate)
        if url.startswith(("http://", "https://", "/static/", "/reports/")) and url not in seen:
            seen.add(url)
            valid.append(url)
    return valid


def _strip_target_url(raw_target: str) -> str:
    """從 Markdown (...) 目標字串剝除可選 title 與尖括號，回傳純淨 URL。"""
    target = raw_target.strip()
    if not target:
        return ""
    title_match = re.match(r'^(\S+)\s+(?:"[^"]*"|\'[^\']*\')\s*$', target)
    if title_match:
        target = title_match.group(1).strip()
    if target.startswith("<") and target.endswith(">") and len(target) > 2:
        target = target[1:-1].strip()
    return target


def extract_image_urls(text: str) -> Tuple[str, List[str]]:
    """從完整回覆中抽取圖片 URL 清單（含 <image_urls> 與正文圖片/圖片連結）並回傳 (清理後純文字, image_urls)。"""
    if not text:
        return "", []

    block_urls: List[str] = []
    body_urls: List[str] = []

    def _collect(match: re.Match) -> str:
        block_urls.extend(_parse_image_url_block(match.group(1) or ""))
        return ""

    cleaned = _IMAGE_URLS_TAG_RE.sub(_collect, text)
    cleaned = _IMAGE_URLS_FENCE_RE.sub(_collect, cleaned)
    cleaned = sanitize_markdown_links(cleaned)

    def _extract_body_images(segment: str) -> str:
        def _on_link(is_image: bool, label: str, target: str, full_raw: str) -> str:
            url = _strip_target_url(target)
            if is_image:
                if _is_valid_url(url):
                    body_urls.append(url)
                    return ""
                return full_raw

            # 處理 [![alt](img_url)](link_url)
            nested_img = re.match(
                r"^!\[([^\]]*)\]\(\s*([^)]+)\s*\)$",
                label.strip(),
            )
            if nested_img:
                alt_text = nested_img.group(1).strip()
                img_url = _strip_target_url(nested_img.group(2))
                if _is_valid_url(img_url):
                    body_urls.append(img_url)
                    if not _is_valid_url(url) or url == img_url or _is_image_url(url):
                        return ""
                    return f"[{alt_text}]({url})" if alt_text else ""

            if _is_image_url(url):
                body_urls.append(url)
                return ""
            return full_raw

        updated = _scan_markdown_links(segment, _on_link)

        def _on_bare_url(match: re.Match) -> str:
            url = match.group(1).strip()
            if _is_image_url(url):
                body_urls.append(url)
                return ""
            return match.group(0)

        updated = _BARE_IMAGE_URL_RE.sub(_on_bare_url, updated)
        return updated

    cleaned = _transform_outside_code(cleaned, _extract_body_images)

    # 清理因抽離圖片語法而留下的空白清單項目與多餘空行
    if body_urls:
        lines = []
        for line in cleaned.splitlines():
            if _EMPTY_BULLET_LINE_RE.match(line):
                continue
            lines.append(line.rstrip())
        cleaned = "\n".join(lines)

    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()

    urls: List[str] = []
    seen = set()
    for url in block_urls + body_urls:
        if url not in seen:
            seen.add(url)
            urls.append(url)

    return cleaned, urls


def extract_rich_blocks(text: str) -> Tuple[str, Optional[str], List[str]]:
    """一次抽取 `<widget_html>` 與 `<image_urls>`，回傳 (清理後純文字, widget_html, image_urls)。"""
    cleaned, widget_html = extract_widget_html(text)
    cleaned, image_urls = extract_image_urls(cleaned)
    return cleaned, widget_html, image_urls


def extract_widget_html(text: str) -> Tuple[str, Optional[str]]:
    """從完整回覆中抽取 HTML Widget 內容並回傳 (清理後純文字, widget_html 或 None)。"""
    if not text:
        return "", None

    fragments: list[str] = []

    def _collect(match: re.Match) -> str:
        inner = (match.group(1) or "").strip()
        if inner:
            fragments.append(inner)
        return ""

    cleaned = _WIDGET_HTML_TAG_RE.sub(_collect, text)
    cleaned = _WIDGET_HTML_FENCE_RE.sub(_collect, cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()

    if not fragments:
        return cleaned, None
    return cleaned, "\n".join(fragments)


def _trailing_prefix_len(buf: str, candidates: Tuple[str, ...]) -> int:
    """回傳 buf 尾端與任一 candidate 開頭部分重疊的最大長度（大小寫不敏感）。"""
    lower_buf = buf.lower()
    max_keep = 0
    for tag in candidates:
        limit = min(len(lower_buf), len(tag) - 1)
        for k in range(1, limit + 1):
            if lower_buf.endswith(tag[:k]):
                if k > max_keep:
                    max_keep = k
    return max_keep


class WidgetHtmlStreamFilter:
    """串流過濾器：在 SSE text_delta 與 TTS 切句前即時隱藏 `<widget_html>...</widget_html>` 區塊。"""

    def __init__(self) -> None:
        self._buf = ""
        self._active_close_tag: Optional[str] = None

    def feed(self, delta: str) -> str:
        if not delta:
            return ""
        self._buf += delta
        out_parts: list[str] = []

        while self._buf:
            if self._active_close_tag is None:
                lower_buf = self._buf.lower()
                found_idx = -1
                found_tag = None
                for tag in _OPEN_TAGS:
                    idx = lower_buf.find(tag)
                    if idx != -1 and (found_idx == -1 or idx < found_idx):
                        found_idx = idx
                        found_tag = tag

                if found_idx != -1 and found_tag is not None:
                    if found_idx > 0:
                        out_parts.append(self._buf[:found_idx])
                    self._buf = self._buf[found_idx + len(found_tag):]
                    self._active_close_tag = _CLOSE_TAGS[found_tag]
                    continue

                keep = _trailing_prefix_len(self._buf, _OPEN_TAGS)
                emit_len = len(self._buf) - keep
                if emit_len > 0:
                    out_parts.append(self._buf[:emit_len])
                    self._buf = self._buf[emit_len:]
                break
            else:
                close_tag = self._active_close_tag
                lower_buf = self._buf.lower()
                close_idx = lower_buf.find(close_tag)
                if close_idx != -1:
                    self._buf = self._buf[close_idx + len(close_tag):]
                    self._active_close_tag = None
                    continue

                keep = _trailing_prefix_len(self._buf, (close_tag,))
                self._buf = self._buf[len(self._buf) - keep:] if keep > 0 else ""
                break

        return "".join(out_parts)

    def flush(self) -> str:
        if self._active_close_tag is not None:
            self._buf = ""
            self._active_close_tag = None
            return ""
        rem = self._buf
        self._buf = ""
        return rem
