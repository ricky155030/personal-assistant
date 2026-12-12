from io import BytesIO
import json
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

import main
from memory_manager import MemoryManager


def test_clean_history_query_preserves_multiline_user_query():
    raw = (
        "【語音輸出嚴格規範】\n1. 長度限制\n\n"
        "【回覆長度約束：標準模式】重點突出。\n\n"
        "請詳細說明眼前這張照片的物品名稱。\n\n"
        "（主人補充語音：這是要怎麼用？）"
    )
    cleaned = main._clean_history_query(raw)
    assert cleaned == "請詳細說明眼前這張照片的物品名稱。\n\n（主人補充語音：這是要怎麼用？）"


def test_clean_history_query_strips_expanded_file_preview():
    raw = (
        "【回覆長度約束：細節模式】重點。\n\n"
        "整理這份投資報告並告訴我值得投資的產業\n\n"
        "📎 檔案：Report_2026Q4.pdf（本機路徑：/tmp/ios_doc_123_Report_2026Q4.pdf）\n"
        "[第 1 頁]\n這是第一頁的大量內文...\n\n[第 2 頁]\n這是第二頁的大量內文..."
    )
    cleaned = main._clean_history_query(raw)
    assert cleaned == "整理這份投資報告並告訴我值得投資的產業\n\n📎 Report_2026Q4.pdf"



def test_clean_history_query_strips_project_collaboration_header():
    from agent import build_ios_voice_query
    from brain_engine import clean_query_for_history
    raw = (
        "【指定派工專案：@demo-proj（目錄：/tmp/demo-proj）｜主人透過 @ 指定此專案準備派工，請先與主人討論確認需求與驗收標準，待確認後再由主大腦透過 herdr_coordinator.py 派工】\n"
        "@demo-proj 幫我重構登入流程"
    )
    assert main._clean_history_query(raw) == "@demo-proj 幫我重構登入流程"
    assert clean_query_for_history(raw) == "@demo-proj 幫我重構登入流程"
    wrapped = build_ios_voice_query(f"【回覆長度約束：細節模式】重點。\n\n{raw}")
    assert main._clean_history_query(wrapped) == "@demo-proj 幫我重構登入流程"
    assert clean_query_for_history(wrapped) == "@demo-proj 幫我重構登入流程"
def test_tts_sanitizes_markdown_file_links():
    import sys
    from unittest.mock import MagicMock
    with patch.dict(sys.modules, {"edge_tts": MagicMock()}):
        import tts_service
        sample = "請檢查 [task_manager.py](file:///Users/demo/project/task_manager.py#L163-L195) 與 https://example.com"
        assert main.sanitize_for_tts(sample) == "請檢查 taskmanager.py 與"
        assert tts_service.sanitize_text_for_tts(sample) == "請檢查 taskmanager.py 與"


def test_save_compressed_history_images_and_log_interaction(tmp_path):
    src_img = tmp_path / "big.png"
    Image.new("RGBA", (1600, 1200), color=(255, 0, 0, 255)).save(src_img)

    history_file = tmp_path / "history.jsonl"
    mm = MemoryManager()
    with patch("memory_manager.settings.DATA_DIR", tmp_path), \
         patch("memory_manager.settings.HISTORY_LOG_PATH", history_file):
        saved = mm.save_compressed_history_images([{"mime_type": "image/png", "uri": str(src_img)}])
        assert len(saved) == 1
        out_path = tmp_path / "history_images" / saved[0]
        assert out_path.exists()
        with Image.open(out_path) as out_img:
            assert max(out_img.size) <= 720

        mm.log_interaction("看這張圖", "這是一張紅圖", images=saved)

    from history_store import get_history_store
    records = get_history_store(history_path=history_file).get_history(limit=10)
    assert len(records) == 1
    assert records[0]["images"] == saved


def test_get_history_image_endpoint_security_and_serving(tmp_path):
    img_dir = tmp_path / "history_images"
    img_dir.mkdir(parents=True)
    buf = BytesIO()
    Image.new("RGB", (64, 64), color=(0, 128, 255)).save(buf, format="JPEG")
    (img_dir / "sample.jpg").write_bytes(buf.getvalue())

    client = TestClient(main.app)
    with patch("main.settings.DATA_DIR", tmp_path), \
         patch("main.settings.API_KEY", ""):
        ok_resp = client.get("/api/history/images/sample.jpg")
        assert ok_resp.status_code == 200
        assert ok_resp.headers["content-type"].startswith("image/jpeg")

        missing_resp = client.get("/api/history/images/missing.jpg")
        assert missing_resp.status_code == 404


def test_prepare_media_and_image_contexts_sha256_dedupe_and_path_injection(tmp_path):
    import base64
    img_bytes = b"\x89PNG\r\n\x1a\nfake-image-payload-for-sha256-dedupe"
    b64_str = base64.b64encode(img_bytes).decode("ascii")
    payload = main.ChatRequest(
        query="幫我看這兩張圖",
        media=[
            {"mime_type": "image/png", "data_base64": b64_str},
            {"mime_type": "image/png", "data_base64": b64_str},
        ],
        image_base64=b64_str,
    )
    media_1, ctx_1 = main._prepare_media_and_image_contexts(payload, upload_dir=tmp_path)
    assert len(media_1) == 1
    assert len(ctx_1) == 1
    saved_path = tmp_path / f"img_{media_1[0]['sha256']}.png"
    assert saved_path.exists()
    assert media_1[0]["uri"] == str(saved_path.resolve())
    assert f"🖼️ 圖片：{saved_path.name}（本機路徑：{saved_path.resolve()}）" == ctx_1[0]

    # 第二次上傳相同二進位內容應複用同一實體檔案而不重複寫入
    mtime_before = saved_path.stat().st_mtime_ns
    media_2, ctx_2 = main._prepare_media_and_image_contexts(
        main.ChatRequest(query="再看一次", image_base64=b64_str),
        upload_dir=tmp_path,
    )
    assert len(media_2) == 1
    assert media_2[0]["uri"] == str(saved_path.resolve())
    assert saved_path.stat().st_mtime_ns == mtime_before
    assert ctx_2 == ctx_1

    # 歷史查詢清理應將圖片路徑提示精簡為 🖼️ <檔名>
    raw_q = f"幫我看這兩張圖\n\n{ctx_1[0]}"
    assert main._clean_history_query(raw_q) == f"幫我看這兩張圖\n\n🖼️ {saved_path.name}"


def test_omp_build_prompt_blocks_omits_base64_and_retry_dedupes_same_fingerprint(tmp_path):
    from omp_singleton import OmpResidentWorker

    img_file = tmp_path / "img_deadbeefcafebabe.jpg"
    img_file.write_bytes(b"fake-jpeg-bytes")
    media = [{"mime_type": "image/jpeg", "uri": str(img_file), "sha256": "deadbeefcafebabe"}]
    query_with_path = f"請分析這張圖\n\n🖼️ 圖片：{img_file.name}（本機路徑：{img_file.resolve()}）"

    # 1. _build_prompt_blocks 僅輸出純文字區塊，絕不夾帶 Base64 image block
    blocks = OmpResidentWorker._build_prompt_blocks(query_with_path, media=media)
    assert blocks == [{"type": "text", "text": query_with_path}]
    assert all(b.get("type") != "image" for b in blocks)

    # 2. 模擬首輪失敗（502 / 空回覆）後緊接著送入相同圖文指紋，應標註沿用前次圖片路徑不重複注入
    worker = OmpResidentWorker("Gemini-GW-1/gemini-4-hydrogen")
    worker._is_ready = True
    worker.session_id = "sess-retry-dedupe"
    worker._save_session_state = lambda: None
    sent_payloads = []

    class DummyProc:
        def poll(self):
            return None

    worker.proc = DummyProc()
    rpc_seq = iter([101, 102, 103])
    worker._next_rpc_id = lambda: next(rpc_seq)

    def fake_send_rpc(payload):
        sent_payloads.append(payload)
        rid = payload["id"]
        if rid == 101:
            worker.stdout_queue.put({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {"sessionId": "sess-retry-dedupe", "update": {"sessionUpdate": "agent_message_chunk", "content": {"text": "HTTP 502 Bad Gateway"}}},
            })
            worker.stdout_queue.put({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
        else:
            worker.stdout_queue.put({
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {"sessionId": "sess-retry-dedupe", "update": {"sessionUpdate": "agent_message_chunk", "content": {"text": "分析完成"}}},
            })
            worker.stdout_queue.put({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})

    worker._send_rpc = fake_send_rpc

    # 第 1 次送出（失敗）
    list(worker.send_query_stream(query_with_path, media=media))
    first_prompt = sent_payloads[0]["params"]["prompt"]
    assert len(first_prompt) == 1 and first_prompt[0]["type"] == "text"
    assert "🖼️ 圖片：img_deadbeefcafebabe.jpg" in first_prompt[0]["text"]

    # 第 2 次重試相同圖文（去重標註複用路徑）
    list(worker.send_query_stream(query_with_path, media=media))
    second_prompt = sent_payloads[1]["params"]["prompt"]
    assert len(second_prompt) == 1 and second_prompt[0]["type"] == "text"
    assert "重試沿用前次圖片路徑，略過重複注入" in second_prompt[0]["text"]
    assert "🖼️ 圖片：" not in second_prompt[0]["text"]

    # 第 3 次在成功後再次送出相同圖文（已清除失敗指紋，恢復正常注入）
    list(worker.send_query_stream(query_with_path, media=media))
    third_prompt = sent_payloads[2]["params"]["prompt"]
    assert "🖼️ 圖片：img_deadbeefcafebabe.jpg" in third_prompt[0]["text"]
