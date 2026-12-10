---
name: herdr-coordinator
description: 透過 Herdr 開設獨立視窗派發跨專案或耗時開發/調研任務，並透過 scripts/herdr_coordinator.py 啟動背景監工、無狀態自動代答與品管驗收迴圈。
---

# Herdr 派工協調與背景品管技能 (`herdr-coordinator`)

## 1. 派工黃金鐵律
- **預設一任務一全新子代理（引擎自動跟隨主大腦）**：除非主人明確要求沿用既有視窗，否則每個單一任務一律視為獨立子代理，直接於目標專案目錄開啟全新 Herdr 分頁與子代理（未指定 `--kind` 時自動跟隨目前主大腦啟用的 `agy` 或 `omp` 引擎，無狀態設定時安全回退至 `omp`，並自動載入該專案的 Skills 與 `AGENTS.md` / `agent.md`），不共用舊對話上下文。
- **嚴禁阻塞主大腦**：凡涉及深度調研、多檔開發、編譯打包或耗時回測，嚴禁在主對話 turn 內直接執行或使用原生子代理，一律透過 `scripts/herdr_coordinator.py` 在背景派工執行。

## 2. 一鍵原子化開新子代理並派工（首選）
協調器已封裝「建分頁（停用 oh-my-zsh 更新提示）→ 啟動 OMP → 就緒重試保護 → 派發任務與背景監工」，直接執行單一指令即可（在 OMP 環境若由背景啟動守護進程，記得以 `o2ctl services add <name> <pid>` 納管避免回收）：
```bash
python3 scripts/herdr_coordinator.py spawn-dispatch \
  --cwd "<專案絕對路徑>" \
  --label "<簡短任務標籤，如 market-sentiment>" \
  --name "<顯示名稱，如：market-ticker · 資金情緒分頁>" \
  --prompt "<自包含任務需求、專案規範與驗證方式>" \
  --criteria "<具體可驗證的完工標準>" \
  --max-retries 3
```
- 亦可於 `dispatch` 直接帶 `--cwd` 達成相同效果；可選參數：`--kind auto|omp|agy`（未指定或 `auto` 時預設跟隨主大腦當前引擎 `agy` / `omp`，無設定時回退 `omp`）、`--model <Provider/Model>`、`--thinking <low|medium|high>`、`--no-review`、`--batch-id <id> --batch-total <N>`。

## 3. 沿用既有視窗派工（僅主人明確要求時）
```bash
python3 scripts/herdr_coordinator.py dispatch \
  --agent <agent-name> \
  --name "<顯示名稱>" \
  --prompt "<任務需求>" \
  --criteria "<完工標準>" \
  --max-retries 3
```

## 4. 生命週期、結案自動關窗與 Follow-up 回溯
- **督工抽屜整合**：執行進度、卡住請示與完工報告（「✅ 完成項目 + 🧪 驗證結果」）統一收斂於 iOS App 右上角 **Herdr 派工督工抽屜（Action Queue UI）**；結案時靜默同步至主大腦記憶並發送背景未讀通知。
- **結案自動關閉暫時分頁**：由 `spawn-dispatch` 建立的子代理會標記為 `ephemeral: true`；在 iOS App 點「結案歸檔」時會自動關閉該暫時 Herdr 分頁，避免分頁堆積。若日後從歷史紀錄「喚醒續派」，原視窗已關時會自動於原專案目錄重開全新子代理接手。手動關窗亦可執行 `python3 scripts/herdr_coordinator.py close --pane <pane_id>`。
- **現場監工代答與打回重修**：`watch_agent` 遇到常規無害工程確認（如跑測試、檢查 lint）會自動代答解鎖；涉及產品偏好或外部副作用才進待決策佇列請示主人。完工時依 `--criteria` 進行品管驗收，未通過自動打回重修（預設上限 3 次）。
- **答案回寫**：手動解鎖請示可執行 `python3 scripts/herdr_coordinator.py relay --agent <agent-name> --answer "<答覆>"`.
- **歷史追問回溯**：主人在主對話追問先前任務細節時，透過 `herdr agent list` 取得 `agent_session`（`agy` 的 `transcript_full.jsonl` 或 `omp` 的 `.jsonl`）精準回溯完整紀錄。
