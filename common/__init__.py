"""
Mac mini Assistant 共用底層基礎設施模組 (Common Infrastructure Package)
- gws_client: Google Workspace CLI (gws) 執行緒/進程安全呼叫層、憑證鎖定備份與過期預警
- venv_guard: 自動確保腳本運行於專案 .venv 虛擬環境之防呆守衛
- stateless_llm: 統一無狀態輕量 Agent / LLM 推論入口（不載入 AGENTS.md / Skills / System Prompt，支援一鍵切換引擎）
"""
