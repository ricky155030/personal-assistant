---
name: gemini-image-gen
description: Gemini 生圖與參考圖改圖技能；透過本機 gemini-ai-gateway OpenAI Images API 支援純文生圖 (/v1/images/generations) 與多圖編輯 (/v1/images/edits)，含輸入縮放去重、多節點備援與自動副檔名判定，成圖存入 reports/ 並回傳預覽圖庫。
---

# Gemini 生圖與參考圖改圖技能 (Gemini Image Generation & Editing)

本技能透過標準 HTTP 介面呼叫本機 `gemini-ai-gateway` 提供的 OpenAI Images API，支援**純文生圖**與**主圖＋多張參考圖編輯**，並內建高畫質輸入預處理、多節點自動備援與真實格式副檔名判定，將成圖穩定儲存至 `reports/`。

- **腳本路徑**：`.agents/skills/gemini-image-gen/scripts/generate_image.py`
- **環境變數配置（選填，於 `.env` 設定）**：
  - `GEMINI_GATEWAY_URLS`：逗號分隔的 Gateway 節點清單（預設依序輪詢 `http://127.0.0.1:8789,http://127.0.0.1:8788,http://127.0.0.1:8787,http://127.0.0.1:8791`）
  - `GEMINI_GATEWAY_URL`：單一 Gateway 位址（未設定 `GEMINI_GATEWAY_URLS` 時採用）
  - `GEMINI_GATEWAY_API_KEY`：選填，若本機 Gateway 啟用 Bearer 驗證時設定

---

## 核心操作指令 (CLI Usage)

### 1. 純文生圖 (`POST /v1/images/generations`)
```bash
python3 .agents/skills/gemini-image-gen/scripts/generate_image.py \
  --prompt "A cozy minimalist Nordic living room bathed in warm morning sunlight, architectural photography" \
  --prefix "living_room"
```

### 2. 參考圖改圖／多圖編輯 (`POST /v1/images/edits`)
使用 `--image` 指定**待改主圖**（固定排在 `image[]` 第一位），並可重複傳入 `--ref` 附加多張參考圖：
```bash
python3 .agents/skills/gemini-image-gen/scripts/generate_image.py \
  --prompt "Replace the sofa with a warm cognac leather sofa matching the reference style, keep lighting and room layout" \
  --image "/path/to/main_room.jpg" \
  --ref "/path/to/sofa_ref1.png" \
  --ref "/path/to/palette_ref2.jpg" \
  --prefix "sofa_edit"
```

### 常用參數
- `--prefix <名稱>`：自訂輸出檔名前綴，成圖存為 `reports/<prefix>_<timestamp>.<ext>`（預設 `gen_image`）。
- `--size <WxH>` / `--model <名稱>` / `--n <張數>`：選填，透傳至 Gateway API。
- `--gateway-url <URL>`：可重複傳入，臨時覆寫預設多節點輪詢清單。
- `--timeout <秒數>`：同步 HTTP 等待逾時秒數（預設 `180` 秒）。

---

## 內建防呆與規格保證

1. **多節點同步備援**：採同步 HTTP 請求等待生成完成（不開背景輪詢排程）；單一節點遇連線失敗、逾時、408/429 或 5xx 錯誤時，自動切換下一個可用節點重試。
2. **高畫質輸入預處理與去重**：
   - 上傳前自動以 Pillow 驗證圖檔並依 EXIF 轉正。
   - 依原始檔案內容 SHA-256 雜湊自動過濾重複參考圖（主圖固定排第一，其後依序附加不重複參考圖）。
   - 長邊超過 `2048px` 的手機原圖自動等比縮放至長邊 `2048px`、高品質 JPEG（`quality=92`）後送出，兼顧細節還原並避免上游首幀 502 逾時。
3. **真實格式副檔名判定**：解碼 `b64_json` 後依 Pillow `im.format` 與 magic bytes 自動判定 `.jpg`、`.png` 或 `.webp`（不再寫死副檔名）。

---

## 標準作業流程 (SOP)

1. **執行生圖腳本**：呼叫 `generate_image.py` 取得 JSON 輸出，內含 `images[].file_path` 與 `images[].url`。
2. **先讀圖檢核視覺品質**：務必先以 `read_file` 讀取生成的 `file_path` 圖片，確認主體、構圖、風格與細節符合主人要求且無明顯破圖或文字錯亂；若品質不佳應調整 prompt 重新生成。
3. **雙軌回傳預覽（對齊 iOS App v1.13.31 圖庫卡片與 Telegram）**：
   - 於回覆正文中附上完整 Tailscale 預覽網址（含完整副檔名）。
   - 於回覆末尾附上 `<image_urls>` 區塊，讓 iOS App 自動渲染底部圖庫預覽卡片並同步支援 Telegram 傳圖：

```text
已完成圖片生成：http://<your-device-domain>.ts.net:8899/reports/gen_image_20261209_183000.jpg

<image_urls>
http://<your-device-domain>.ts.net:8899/reports/gen_image_20261209_183000.jpg
</image_urls>
```

---

## 排除範圍
- 嚴禁透過 CDP 操控瀏覽器或繞過 Gateway 連線，一律透過 Gateway OpenAI Images API 通訊。
