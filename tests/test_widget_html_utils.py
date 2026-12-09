import json
from datetime import datetime

from fast_intent import format_coupang_fast_reply, format_fb_monitor_fast_reply, try_fast_intent
from widget_html_utils import WidgetHtmlStreamFilter, extract_widget_html


def test_extract_widget_html_no_widget():
    text = "目前台積電股價為 1050 元，上漲 2.5%。"
    cleaned, widget = extract_widget_html(text)
    assert cleaned == text
    assert widget is None


def test_extract_widget_html_tag_and_preserve_hex():
    raw = (
        "台積電目前表現強勢，漲幅達 2.5%。\n\n"
        "<widget_html>\n"
        "<div style='color:#0ea5e9'>TSMC 2330</div>\n"
        "</widget_html>"
    )
    cleaned, widget = extract_widget_html(raw)
    assert cleaned == "台積電目前表現強勢，漲幅達 2.5%。"
    assert widget == "<div style='color:#0ea5e9'>TSMC 2330</div>"


def test_extract_widget_html_fence_case_insensitive():
    raw = "摘要如下：\n```WIDGET-HTML\n<p>OK</p>\n```\n以上。"
    cleaned, widget = extract_widget_html(raw)
    assert cleaned == "摘要如下：\n\n以上。"
    assert widget == "<p>OK</p>"


def test_stream_filter_hides_widget_across_chunk_boundaries():
    full = "你好，<widget_html><div>秘密卡片</div></widget_html>完成了！"
    flt = WidgetHtmlStreamFilter()
    emitted = []
    # 故意以 2 字元切塊測試跨 chunk 邊界標籤切割
    for i in range(0, len(full), 2):
        chunk = flt.feed(full[i : i + 2])
        if chunk:
            emitted.append(chunk)
    tail = flt.flush()
    if tail:
        emitted.append(tail)

    assert "".join(emitted) == "你好，完成了！"


def test_stream_filter_preserves_normal_angle_brackets():
    full = "條件是 3 < 5 且 6 > 4。"
    flt = WidgetHtmlStreamFilter()
    out = "".join(flt.feed(ch) for ch in full) + flt.flush()
    assert out == full


def test_format_coupang_fast_reply_builds_fixed_widget(tmp_path):
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    state_file = tmp_path / "coupang_state.json"
    state_file.write_text(
        json.dumps(
            {
                "last_checked_at": now_str,
                "last_cart_sync_at": now_str,
                "total_checks": 42,
                "cart_baselines": {
                    "MacBook Air <M5>": {
                        "title": "MacBook Air <M5>",
                        "option": "午夜色",
                        "last_price": 50000,
                        "wave_high_24h": 51000,
                        "last_seen": now_str,
                    },
                    "濕巾": {
                        "title": "濕巾",
                        "option": "18包",
                        "last_price": 600,
                        "wave_high_24h": 600,
                        "last_seen": now_str,
                    },
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    reply = format_coupang_fast_reply(state_path=state_file)
    assert reply is not None
    spoken, widget = extract_widget_html(reply)
    assert "2 項商品在線盯價" in spoken
    assert "降了 1,000 元來到 50,000 元" in spoken
    assert widget is not None
    assert "MacBook Air &lt;M5&gt;" in widget
    assert "$50,000" in widget
    assert "$600" in widget


def test_try_fast_intent_strips_length_constraint_prefix(monkeypatch):
    monkeypatch.setattr("fast_intent.format_coupang_fast_reply", lambda: "OK<widget_html><div>x</div></widget_html>")
    q = "【回覆長度約束：細節模式】以結構化條理分明方式回覆\n\n查詢酷澎最新追蹤價格與狀態"
    assert try_fast_intent(q) == "OK<widget_html><div>x</div></widget_html>"


def test_format_fb_monitor_fast_reply_builds_fixed_widget():
    sample = {
        "group_title": "(6) 竹北測試社團 <XSS> | Facebook",
        "group_url": "https://www.facebook.com/groups/123/",
        "daemon": {"is_running": True, "uptime": "2 小時 10 分"},
        "last_poll_at": "2026-11-16 11:49:39",
        "total_seen_posts": 120,
        "recent_polls": [{"cycle": 55}],
        "recent_posts": [
            {
                "checked_at": "2026-11-16 11:35:30",
                "author": "王小明",
                "image_count": 2,
                "status": "MATCHED",
                "summary": "免費贈送嬰兒推車",
                "permalink": "https://www.facebook.com/groups/123/posts/1/",
            },
            {
                "checked_at": "2026-11-16 11:20:00",
                "author": "匿名成員",
                "image_count": 0,
                "status": "EXCLUDED",
                "reason": "付費販售",
                "permalink": "https://www.facebook.com/groups/123/posts/2/",
            },
        ],
    }
    reply = format_fb_monitor_fast_reply(data=sample)
    assert reply is not None
    spoken, widget = extract_widget_html(reply)
    assert "運行中" in spoken
    assert "1 篇命中通知" in spoken
    assert widget is not None
    assert "竹北測試社團 &lt;XSS&gt;" in widget
    assert "✅ 命中通知" in widget
    assert "免費贈送嬰兒推車" in widget


def test_try_fast_intent_fb_trigger(monkeypatch):
    monkeypatch.setattr("fast_intent.format_fb_monitor_fast_reply", lambda: "FB_OK<widget_html><div>fb</div></widget_html>")
    q = "【回覆長度約束：細節模式】...\n\n查詢FB社團近期巡檢狀態與貼文"
    assert try_fast_intent(q) == "FB_OK<widget_html><div>fb</div></widget_html>"


def test_extract_image_urls_supports_multiline_and_json_and_dedups():
    from widget_html_utils import extract_image_urls, extract_rich_blocks

    raw = (
        "幫你找到三張風景照。\n\n"
        "<image_urls>\n"
        "https://example.com/a.jpg\n"
        "https://example.com/b.jpg\n"
        "https://example.com/a.jpg\n"
        "invalid-url\n"
        "</image_urls>\n"
        "<widget_html><div>card</div></widget_html>"
    )
    cleaned, widget, imgs = extract_rich_blocks(raw)
    assert cleaned == "幫你找到三張風景照。"
    assert widget == "<div>card</div>"
    assert imgs == ["https://example.com/a.jpg", "https://example.com/b.jpg"]

    json_raw = '看這裡\n```image-urls\n["/static/1.png", "https://example.com/2.png"]\n```'
    c2, imgs2 = extract_image_urls(json_raw)
    assert c2 == "看這裡"
    assert imgs2 == ["/static/1.png", "https://example.com/2.png"]


def test_stream_filter_strips_image_urls_in_chunks():
    from widget_html_utils import WidgetHtmlStreamFilter

    f = WidgetHtmlStreamFilter()
    text = "前面說明。<image_urls>\nhttps://example.com/1.jpg\n</image_urls>後面結尾。"
    out = []
    for i in range(0, len(text), 4):
        out.append(f.feed(text[i:i + 4]))
    out.append(f.flush())
    assert "".join(out) == "前面說明。後面結尾。"


def test_extract_image_urls_strips_markdown_links_images_and_angle_brackets():
    from widget_html_utils import extract_image_urls

    raw = (
        "以下是整理後的圖片：\n"
        "<image_urls>\n"
        "- [封面圖](https://example.com/cover.jpg)\n"
        "* ![商品細節](https://example.com/detail.png \"產品細節\")\n"
        "![單引號標題](/static/local.webp '本地預覽')\n"
        "<https://example.com/angle.jpg>\n"
        "<javascript:alert(1)>\n"
        "[非法檔案](file:///etc/passwd)\n"
        "[重複封面](https://example.com/cover.jpg)\n"
        "</image_urls>"
    )
    cleaned, imgs = extract_image_urls(raw)
    assert cleaned == "以下是整理後的圖片："
    assert imgs == [
        "https://example.com/cover.jpg",
        "https://example.com/detail.png",
        "/static/local.webp",
        "https://example.com/angle.jpg",
    ]


def test_extract_image_urls_json_array_with_markdown_links_and_ignores_body_links():
    from widget_html_utils import extract_image_urls

    raw = (
        "正文提及的 [文件連結](https://example.com/doc.pdf) 不應被抽取。\n"
        "```image-urls\n"
        "[\n"
        "  \"[報告圖表](/reports/chart_1.png \\\"第一季\\\")\",\n"
        "  \"![圖二](https://example.com/2.jpg)\",\n"
        "  \"<https://example.com/3.jpg>\",\n"
        "  \"javascript:void(0)\"\n"
        "]\n"
        "```"
    )
    cleaned, imgs = extract_image_urls(raw)
    assert cleaned == "正文提及的 [文件連結](https://example.com/doc.pdf) 不應被抽取。"
    assert imgs == [
        "/reports/chart_1.png",
        "https://example.com/2.jpg",
        "https://example.com/3.jpg",
    ]


def test_sanitize_markdown_links_restores_nested_and_broken_links():
    from widget_html_utils import sanitize_markdown_links

    raw = (
        "1. 巢狀連結：[新聞標題]([https://example.com/news](https://example.com/news))\n"
        "2. 雙層方括號：[[官方文件](https://example.com/docs)](https://example.com/docs)\n"
        "3. 中途切斷重包：[公告](https://example.com/a/b]([https://example.com/a/b](https://example.com/a/b))\n"
        "4. 中途切斷單層：[條款](https://example.com/terms](https://example.com/terms))\n"
        "4b. 中途切斷缺尾括號：[隱私](https://example.com/privacy](https://example.com/privacy)\n"
        "5. 路徑片段重包：[說明](https://example.com/[guide](https://example.com/guide))\n"
        "6. 正常含括號網址：[Swift](https://en.wikipedia.org/wiki/Swift_(programming_language))\n"
        "7. 行內代碼保護：`[不應還原]([https://example.com](https://example.com))`\n"
        "```markdown\n"
        "[程式碼區塊內不應還原]([https://example.com](https://example.com))\n"
        "```"
    )
    sanitized = sanitize_markdown_links(raw)
    assert "[新聞標題](https://example.com/news)" in sanitized
    assert "[官方文件](https://example.com/docs)" in sanitized
    assert "[[官方文件]" not in sanitized
    assert "[公告](https://example.com/a/b)" in sanitized
    assert "[條款](https://example.com/terms)" in sanitized
    assert "[隱私](https://example.com/privacy)" in sanitized
    assert "[說明](https://example.com/guide)" in sanitized
    assert "[Swift](https://en.wikipedia.org/wiki/Swift_(programming_language))" in sanitized
    assert "`[不應還原]([https://example.com](https://example.com))`" in sanitized
    assert "[程式碼區塊內不應還原]([https://example.com](https://example.com))" in sanitized


def test_extract_image_urls_from_body_markdown_links_relative_paths_and_dedups():
    from widget_html_utils import extract_rich_blocks

    raw = (
        "這是結果：\n"
        "- ![風景](https://example.com/photo.jpg \"風景\")\n"
        "- ![巢狀圖]([https://example.com/nested.webp](https://example.com/nested.webp))\n"
        "- [點擊看圖](/static/uploads/chart.png)\n"
        "- 報告頁：[查看報告](/reports/daily.html)\n"
        "- 裸網址：https://example.com/raw.gif?v=2\n"
        "- 相對裸圖：/reports/summary.jpeg\n"
        "行內代碼保護：`![ignore](https://example.com/ignore.png)`\n"
        "```\n"
        "![code_ignore](/static/code.jpg)\n"
        "```\n"
        "<image_urls>\n"
        "https://example.com/photo.jpg\n"
        "/static/extra.png\n"
        "</image_urls>"
    )
    cleaned, widget, imgs = extract_rich_blocks(raw)
    assert widget is None
    assert imgs == [
        "https://example.com/photo.jpg",
        "/static/extra.png",
        "https://example.com/nested.webp",
        "/static/uploads/chart.png",
        "https://example.com/raw.gif?v=2",
        "/reports/summary.jpeg",
    ]
    assert "[查看報告](/reports/daily.html)" in cleaned
    assert "`![ignore](https://example.com/ignore.png)`" in cleaned
    assert "![code_ignore](/static/code.jpg)" in cleaned
    assert "https://example.com/photo.jpg" not in cleaned
    assert "/static/uploads/chart.png" not in cleaned
    assert "https://example.com/nested.webp" not in cleaned

