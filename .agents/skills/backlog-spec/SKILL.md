---
name: backlog-spec
description: Backlog 提案與新功能規格收斂技能（Spec-Driven Development）。當主人提出新功能構想、從 App 帶入 Backlog 提案討論、或需要將模糊點子收斂成可派工規格時使用。
---

# Backlog 提案與新功能規格收斂流程 (`backlog-spec`)

本技能落實「先收斂、口頭定案、再派工」的協作紀律，避免未經充分對齊即腦補實作導致產出偏離預期。

## 1. 最高行為鐵律
- **口頭定案前嚴禁動手與派工，定案後亦嚴禁自行派工**：在討論新功能或 Backlog 提案期間，**絕對禁止**直接修改業務程式碼或呼叫 `worker_cli.py spawn` / `herdr_coordinator.py` 派工。當主人確認定案（含回覆「好，請執行」確認寫回 Backlog）時，**只能回寫 Backlog 並設為 `ready`，嚴禁順手自行派工**，必須留給主人審閱（Review）寫回的 Spec 後再決定是否從 Backlog 抽屜觸發派工。
- **克制一次性拋出整包方案**：討論初期禁止直接端出長篇大論的最終實作細節，應先對照現有架構（Grounding），只拋出最關鍵的 **1～2 個設計決策點**與主人來回對齊。

## 2. 四階段收斂閉環
1. **捕捉與現況對照 (Capture & Grounding)**
   - 隨口靈感可透過 `python3 scripts/backlog_cli.py add` 秒存（`status=pending`）。
   - 進入討論時，先唯讀檢視相關現有檔案、API 契約與專案規範，點出潛在衝突或複用機會，避免重複造輪子。
2. **多輪聚焦收斂 (Iterative Alignment)**
   - 每次回覆聚焦 **1～2 個高影響力取捨題**（例如資料流向、互動方式、邊界條件或排除範圍 Out of Scope），給予具體選項與建議取捨，讓主人輕鬆決策。
3. **規格回寫與「定案」凍結 (Spec Sync & Oral Freeze)**
   - 當討論取得共識或主人確認定案（含回覆「好，請執行」確認寫回 Backlog）時，**僅執行** `python3 scripts/backlog_cli.py update <item_id> --title "..." --project "..." --context "..." --status ready` 將結構化規格（目標、決策紀錄 Decisions、排除範圍、驗收標準 DoD）完整回寫並標記為 `ready`，隨即向主人回報已寫回供檢視，**絕對禁止主動呼叫 `worker_cli.py spawn` 或 `herdr_coordinator.py` 派工**。
4. **由主人審閱 Spec 後從 Backlog 抽屜觸發派工 (User Review & Triggered Dispatch)**
   - 規格定案回寫後即正式結束流程，方便主人先於 App Backlog 抽屜審閱（Review）並微調剛寫入的 Spec 內容；僅在主人後續從 Backlog 抽屜親自點選「派工」時，才由系統開立確定性背景派工。

## 3. 定案規格範本（必填四要素與三層驗證）
回寫 Backlog 的 `context` 必須採用以下結構，確保下游執行代理具備完整邊界與驗證依據：
```markdown
## 目標
說明要解決的問題、目標專案與相關模組路徑（Grounding 結果）。

## 已定案決策
1. 列出所有經主人拍板的互動細節、資料流與狀態規則（鎖死邊界，禁止自由發揮）。

## 排除範圍 (Out of Scope)
- 明確列出不更動的檔案、模組與延後功能，防止範圍蔓延。

## 驗收標準 (DoD)
1. **隔離工作樹內程式與預檢驗證**：限定背景代理於隔離工作樹（Worktree）內執行單元測試（如 `PYTHONPATH=. uv run pytest` 或 `npm test`）與本地預檢編譯（如 `./package_ios.sh --local-only`）；嚴禁在隔離工作樹內執行正式升版打包（`--bump`）或推送主分支。
2. **正式打包與發布職責解耦**：正式升版打包（如 `./package_ios.sh --bump patch` 且 `static/apps.json` 保留雙 App）、遠端推送與常駐服務安全重載，統一交由合流後的專案後置管線或主線收尾執行。
3. **乾淨交付與資安**：通過零機敏掃描，僅原子提交本次相關檔案，不影響工作區既有未追蹤／未提交變更。

## 4. 派工與監督閉環（銜接無頭長駐 Worker 機制）
- **精簡 ID 路由與背景完整透傳**：主人從 Backlog 觸發派工時，`build_dispatch_prompt()` 預設僅傳遞提案 ID 與強制路由無頭 Worker（`scripts/worker_cli.py spawn --role backlog --worktree`）派工指令（避免主對話塞入冗長 Spec 並防止主大腦直接動手）；主大腦再透過 `python3 scripts/backlog_cli.py get <id>` 讀取完整定案規格與目標專案路徑，傳入 `--prompt` 與 `--criteria` 啟動隔離工作樹背景 Worker。
- **中途分級代答**：Worker 遇到常規工程確認（跑測試、編譯檢查、技術細節）會由主大腦自動代答解鎖；僅在涉及產品介面偏好或高風險不可逆操作時，才會推播至督工抽屜請示主人。
- **完工獨立品管打回**：Worker 回報完成後，自動依 `--criteria` 進行品管驗收；任一驗收標準未達標即直接判 `REJECT` 並附具體修改指示打回重修（預設上限 3 次），通過後自動合流 Worktree 並向主人主動彙報。
