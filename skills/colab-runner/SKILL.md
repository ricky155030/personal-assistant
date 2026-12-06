---
name: colab-runner
description: 通用 Google Colab GPU/TPU 雲端執行技能；AI 依主人當下需求與附圖現寫客製化 Python 腳本，透過 Fast Handoff 派送 Colab（L4/T4/A100）背景執行、強制自動關機，並將成品圖與對照頁直接回傳至助理 App。
---

# Colab GPU 彈性雲端執行器 (`colab-runner`)

當主人需要 **GPU/CUDA 重算力處理**（例如照片精修、頭髮增量、指定人物瘦臉美白、去背換白底、文字指令改圖、大批圖片放大、長影音轉錄、資料批次向量化或微調）時使用本技能。

- **CLI 入口**：`.venv/bin/python .agents/skills/colab-runner/scripts/colab_tool.py`
- **任務暫存目錄**：`data/colab_jobs/<job_id>/`
- **產物與對照頁目錄**：`reports/`（透過 `/reports/...` 自動收錄進助理 App 聊天室與「產物櫃」）

---

## 核心黃金守則（嚴格遵守）

1. **禁止直接手動操作 `colab new` / `colab run`**：
   - 一律透過 `colab_tool.py submit` 派送，因為 Worker 內建 **預設 `A100,L4` 嚴格算力鎖定（`strict_gpu=True`）與 30 分鐘（1800 秒）高負載輪詢重試**——若 Colab CLI 靜默配發非指定顯卡（如指定 `A100,L4` 卻配發 `T4`），Worker 會自動驗證實際顯卡型號並立即 `force_stop_session` 拒絕降級 VM 繼續重試，絕不靜默降級執行（除非明確指定 `--gpus T4` 或 `--allow-downgrade`）。
   - 內建 **單次執行超時保護**、**完整 Python Traceback 堆疊與終端輸出擷取**（同時寫入 `status['error']`、App 通知摘要與展開至 16,000 字元的 `gallery.html` 日誌區）、**`try...finally` 強制 `colab stop` 關機驗收**，以及 **`on_fail_cmd` 殘留清理**，絕對不會漏關燒乾點數。
   - 依主人需求寫好 `job.py` ➔ 執行 `colab_tool.py submit`（< 1 秒返回 `job_id` 與 `task_id`）➔ 立即回覆主人「已送往 Colab GPU 背景處理，完成後會直接推播並送上成品到助理 App」，立刻結束當前 turn。
3. **只回傳給「助理 App」，絕不透過 Telegram 推播**：
   - `colab_worker.py` 完成後會自動產出結果圖與 Before/After 對照 HTML 並寫入 `/api/internal/brain-event`（同時自動登記進 App「產物櫃」與發送 iOS 未讀提醒）。
4. **若主人詢問進度**：
   - 呼叫 `colab_tool.py status <job_id 或 task_id>` 秒級讀取本地快取狀態，不要重開 VM。

---

## `job.py` 介面約定（寫腳本唯一規則）

你撰寫的 Python 腳本在遠端 Colab VM 執行時，只要遵守這兩條路徑規則即可完全自由發揮：
- **讀取輸入**：所有透過 `--input` 傳入的本機檔案／照片，都會依原檔名上傳至 **`/content/input/<basename>`**。
- **寫出成品**：所有你想回傳給主人的圖片（`.png` / `.jpg` / `.webp`）或文件／數據檔，全部存進 **`/content/output/`**（支援任意檔名，Worker 會自動抓取全部檔案拉回本機 `/reports/` 並生成對照頁）。

---

## 標準工作流

1. **看圖＆理解需求**：
   - 若主人從助理 App 傳入照片，先檢查傳入的圖片路徑（例如 `data/ios_uploads/...` 或對話附加的 `uri`）確認人物位置（左/右、男女）、光線與具體要修改的目標。
2. **依任務性質挑選／撰寫最佳演算法腳本**（存成暫存檔或用 `--script-stdin` 管線輸入）：
   - **路線 A — 瘦臉 / 美白 / 五官不變形精修（要求「不動長相」首選）**：
     - **不要用擴散模型重繪整張臉**（容易改變五官神韻）！
     - 用 `mediapipe` / `insightface` + `opencv-python-headless` 偵測指定人臉座標（依主大腦判斷的左/右或男女目標定位）做物理網格液化瘦臉（MLS），再用皮膚遮罩在 LAB 色彩空間柔和提亮 L 通道＋微調色溫，**100% 保留原臉像素與本人特徵**。
     - 建議：`--gpus L4`（或 `--gpus L4,T4`） `--pip "opencv-python-headless mediapipe numpy pillow"`。
   - **路線 B — 頭髮增量 / 髮際線補強 / 局部無中生有**：
     - 用 `jonathandinu/face-parsing`（**務必使用 `SegformerImageProcessor.from_pretrained(...)`，不可用 `AutoImageProcessor`**）精準切出頭髮＋頭頂擴張遮罩並嚴格鎖死眉毛、眼睛、鼻嘴與脖子（保護遮罩建議 `MaxFilter(size=23)`）。
     - 用免 Token 的 `diffusers/stable-diffusion-xl-1.0-inpainting-0.1`（`torch.float16` + `enable_model_cpu_offload()`，`strength` 建議 `0.48~0.58`）局部生成後，只將羽化頭髮區貼回原始高解析度照片。
     - 建議：`--gpus A100,L4` `--pip "diffusers transformers accelerate safetensors pillow"`。
   - **路線 C — 自由中文語意改圖（指定多人中某一位換衣／去路人／換場景／拿掉物品）**：
     - 使用開放權重 `Qwen/Qwen-Image-Edit-2511`（`QwenImageEditPlusPipeline`，搭配 `enable_model_cpu_offload()` 與 `vae.enable_tiling()`，`true_cfg_scale=4.0`，`negative_prompt=" "`）。
     - 因 20B 模型較重，建議：`--gpus A100,L4` `--timeout-sec 1800` `--pip "git+https://github.com/huggingface/diffusers.git transformers accelerate"`。
   - **路線 D — 精準去背（蝦皮電商／商品圖）／模糊圖放大／長影音轉錄**：
     - 去背用 `BiRefNet`（`RMBG`）或 `transformers` `AutoModelForImageSegmentation` 輸出透明 PNG / 補白底；長錄音轉錄加說話者分離用 `whisperx`。
3. **送出任務 (`submit`)**：
   ```bash
   .venv/bin/python .agents/skills/colab-runner/scripts/colab_tool.py submit \
     --title "女方瘦臉與自然提亮" \
     --prompt "一男一女合照，將右側女生臉微修小不動長相、膚色自然提亮" \
     --input "/abs/path/to/photo.jpg" \
     --gpus "A100,L4" \
     --pip "opencv-python-headless pillow numpy" \
     --script-stdin <<'EOF'
   # 你的 Python 腳本：讀 /content/input/... -> 輸出到 /content/output/...
   EOF
   ```

---

## 認證故障排除
- 若 Worker 回報認證過期或 Mac Keychain `-25308` 寫入失敗，請告知主人在 Mac 終端機執行一次 `gcloud auth application-default login --scopes=openid,https://www.googleapis.com/auth/cloud-platform,https://www.googleapis.com/auth/userinfo.email,https://www.googleapis.com/auth/colaboratory`（執行後本 Skill 會自動偵測並切換 `--auth=adc`，徹底擺脫 Keychain 限制）。
