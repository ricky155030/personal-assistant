---
name: backlog-spec
description: Backlog 提案與新功能規格收斂技能（Spec-Driven Development）。當主人提出新功能構想、從 App 帶入 Backlog 提案討論、或需要將模糊點子收斂成可派工規格時使用。
---

# Backlog 提案與新功能規格收斂流程 (`backlog-spec`)

本技能落實「先收斂、口頭定案、再派工」的協作紀律，避免未經充分對齊即腦補實作導致產出偏離預期。

## 1. 最高行為鐵律
- **口頭定案前嚴禁動手與派工**：在討論新功能或 Backlog 提案期間，**絕對禁止**直接修改業務程式碼或呼叫 `herdr_coordinator.py` 派工。必須等到主人明確**口頭確認定案**（例如「好，就這樣定案」「可以派工了」）才轉入執行階段。
- **克制一次性拋出整包方案**：討論初期禁止直接端出長篇大論的最終實作細節，應先對照現有架構（Grounding），只拋出最關鍵的 **1～2 個設計決策點**與主人來回對齊。

## 2. 四階段收斂閉環
1. **捕捉與現況對照 (Capture & Grounding)**
   - 隨口靈感可透過 `python3 scripts/backlog_cli.py add` 秒存（`status=pending`）。
   - 進入討論時，先唯讀檢視相關現有檔案、API 契約與專案規範，點出潛在衝突或複用機會，避免重複造輪子。
2. **多輪聚焦收斂 (Iterative Alignment)**
   - 每次回覆聚焦 **1～2 個高影響力取捨題**（例如資料流向、互動方式、邊界條件或排除範圍 Out of Scope），給予具體選項與建議取捨，讓主人輕鬆決策。
3. **規格回寫與摘要 (Spec Sync)**
   - 當討論取得階段共識或定案時，執行 `python3 scripts/backlog_cli.py update <item_id> --title "..." --project "..." --context "..."` 將結構化規格（目標、決策紀錄 Decisions、排除範圍、驗收標準 DoD）局部更新回該筆 Backlog，取代零散聊天紀錄。
4. **口頭定案與轉派工 (Oral Freeze & Dispatch)**
   - 收到主人口頭定案指令後，將定案規格凍結寫入 Backlog，再依據 `AGENTS.md` 與 `herdr-coordinator` 技能開立確定性背景派工。
