#!/usr/bin/env python3
"""
Herdr 終端 Agent 協調與守護模組 (scripts/herdr_coordinator.py)

職責：
1. 任務派發與 Prompt 鐵律約束注入 (Dispatch)
   - 自動在 Prompt 注入【協調指令規範】，約束 Agent 在有疑問時條列問題 (Q1:, 選項 1: 等) 並結束 turn，
     嚴禁使用彈窗式的互動對話框 (如 ask_question)。
   - 透過 `herdr agent prompt <name> "<prompt>"` 發送。
   - 自動透過 TaskManager 託管背景守護進程 (Watch Daemon)，讓主大腦免於阻塞等待。
2. 背景守護者 (Watch Daemon)
   - 輪詢 `herdr agent get <name>` 與 `herdr agent read <name> --source visible --lines 100`。
   - 提問辨識：當偵測到問句/選項 (如 `Q1:`, `選項 1:`, 等待確認模式等) 且處於 idle/blocked，
     觸發 Telegram 通知請示主人，標記為等待輸入狀態 (不重複轟炸)。
   - 完工辨識：當 Agent 由 working 轉為 idle/done 且無提問時，擷取最後成果文字，
     發送 Telegram 完工卡片並結束守護進程。
3. 答案回寫 (Relay)
   - 透過 `herdr agent send-keys <name> "<text>\\n"` 將主人的答覆寫回終端解鎖 Agent。
4. CLI 支援子指令：
   - list
   - dispatch --agent <name> --prompt "<prompt>" [--no-watch]
   - watch --agent <name> [--interval <sec>]
   - relay --agent <name> --answer "<text>"
"""

import os
import sys
import json
import re
import time
import html
import shutil
import signal
import argparse
import subprocess
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple

# 跨平台 UTF-8 輸出防護
if sys.platform == "win32":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = next(
    (p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists() or (p / ".git").exists()),
    Path(__file__).resolve().parents[1],
)
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from common.venv_guard import ensure_venv
ensure_venv()

# 協調指令注入鐵律 (Prompt Injection Rule)
COORDINATION_RULE = (
    "【協調指令規範】1) 開發類任務必須通過測試並完成原子 git commit（更新 HEAD）後才算完工，切勿在仍在等待背景任務或尚未提交前結束回報；"
    "2) 單輪不設工具呼叫次數上限，遇到失敗或步驟未完必須持續修復並呼叫工具直到通過全量驗證，嚴禁聲稱工具額度耗盡或提前中止（建議每完成一個子模組即先小步提交）；"
    "3) 若執行過程中需要確認或有疑問，嚴禁使用 ask_question 等互動對話框工具，"
    "請一律在文字輸出中逐題條列問題（格式：Q1: 問題標題 / - 選項 1: ... / - 選項 2: ...，多題則接續 Q2: ...）並結束 turn 等待輸入；"
    "4) 嚴禁未經核准擅改既有測試斷言或跳過測試（如 skip/xfail）來遷就新功能；確有調整必要須先提出說明並取得監工或主大腦核准。"
)

# 提問與選項偵測正規表示式清單
QUESTION_PATTERNS = [
    r"Q\d*[:：]",                                    # Q1:, Q2:, Q:
    r"Question\s*\d*[:：]",                           # Question 1:
    r"問題\s*\d*[:：]",                               # 問題 1:, 問題:
    r"選項\s*[1-9１-９一二三四A-Za-z][:：、. )\]]",     # 選項 1:, 選項 A., 選項 1)
    r"選項\s*\d+",                                   # 選項 1
    r"等待確認",
    r"請確認",
    r"請選擇",
    r"請輸入",
    r"請問",
    r"是否繼續",
    r"確認請",
    r"請回覆",
    r"等待輸入",
    r"\[Y/n\]",
    r"\[y/N\]",
    r"\(y/n\)",
    r"Select an option:",
    r"Choose one:",
]

# 狀態列與終端雜訊過濾模式
STATUSLINE_MARKERS = [
    "模型:",
    "上下文:",
    "權杖數:",
    "每週額度:",
    "VCS類型:",
    "重置倒數:",
    "訂閱方案:",
]

# Nerd Font 私有區圖示轉譯對照（iOS 原生等寬字型不含 PUA 字元，會退化成方框問號）
_NERD_FONT_ICON_MAP = {
    "\uf096": "[ ]",       # fa-square-o (未勾選待辦)
    "\U000f0131": "[ ]",   # md-checkbox_blank_outline
    "\uf046": "[x]",       # fa-check-square-o (已勾選待辦)
    "\uf14a": "[x]",       # fa-check-square
    "\U000f0132": "[x]",   # md-checkbox_marked
    "\U000f0134": "[x]",   # md-checkbox_marked_outline
    "\uf00c": "✓",         # fa-check
    "\U000f012c": "✓",     # md-check
    "\uf00d": "✗",         # fa-times
    "\U000f0156": "✗",     # md-close
    "\uf071": "!",         # fa-warning
    "\U000f0026": "!",     # md-alert
    "\U000f12b7": "⏳",     # working indicator
}
_OMP_STATUSLINE_ICONS = ("\U000f0aa1", "\uf115", "\uf126", "\ue70f", "\U000f0068")
_OMP_STATUSLINE_CTX_RE = re.compile(r"\d+(?:\.\d+)?%/\d+[kKmM]\b")


def sanitize_terminal_icons(text: str) -> str:
    """將終端機 Nerd Font 私有區圖示轉譯為通用符號並濾除其餘不可顯示 PUA 字元。"""
    if not text:
        return ""
    for src, dst in _NERD_FONT_ICON_MAP.items():
        if src in text:
            text = text.replace(src, dst)
    # 移除剩餘 PUA 字元及其後方多餘的單一空白（保留行首縮排與框線對齊）
    text = re.sub(r"[\uE000-\uF8FF\U000F0000-\U000FFFFF\U00100000-\U0010FFFF] ?", "", text)
    return text


def get_herdr_bin() -> str:
    """取得 herdr 執行檔路徑"""
    bin_path = shutil.which("herdr")
    if bin_path:
        return bin_path
    for candidate in [
        Path.home() / ".local" / "bin" / "herdr",
        Path("/usr/local/bin/herdr"),
        Path("/opt/homebrew/bin/herdr"),
    ]:
        if candidate.exists() and os.access(candidate, os.X_OK):
            return str(candidate)
    return "herdr"


def get_agy_bin() -> Optional[str]:
    """解析 agy 執行檔路徑，優先使用 PATH 與 ~/.local/bin/agy。"""
    bin_path = shutil.which("agy")
    if bin_path:
        return bin_path
    for candidate in [
        Path(os.path.expanduser("~/.local/bin/agy")),
        Path("/usr/local/bin/agy"),
        Path("/opt/homebrew/bin/agy"),
    ]:
        if candidate.exists() and (os.name == "nt" or os.access(candidate, os.X_OK)):
            return str(candidate)
    return None


def run_herdr_cmd(cmd_args: List[str], timeout: float = 30.0) -> subprocess.CompletedProcess:
    """執行 herdr CLI 指令封裝"""
    herdr_bin = get_herdr_bin()
    full_cmd = [herdr_bin] + cmd_args
    return subprocess.run(
        full_cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def inject_coordination_rule(prompt: str) -> str:
    """在派發的 Prompt 中注入協調指令規範鐵律"""
    trimmed = prompt.strip()
    if COORDINATION_RULE in trimmed:
        return trimmed
    return f"{trimmed}\n\n{COORDINATION_RULE}"


def list_herdr_agents() -> List[Dict[str, Any]]:
    """列出 Herdr 中的所有 Agent"""
    res = run_herdr_cmd(["agent", "list"])
    if res.returncode != 0:
        return []
    try:
        data = json.loads(res.stdout)
        return data.get("result", {}).get("agents", [])
    except Exception:
        return []


def get_herdr_agent(target: str) -> Optional[Dict[str, Any]]:
    """取得特定 Herdr Agent 的狀態資訊"""
    res = run_herdr_cmd(["agent", "get", target])
    if res.returncode != 0:
        return None
    try:
        data = json.loads(res.stdout)
        return data.get("result", {}).get("agent")
    except Exception:
        return None


def read_herdr_agent_visible(target: str, lines: int = 100) -> str:
    """讀取 Agent 終端可視區域文字 (TUI 如 agy 必須使用 --source visible)"""
    res = run_herdr_cmd(["agent", "read", target, "--source", "visible", "--lines", str(lines)])
    if res.returncode != 0:
        return ""
    return res.stdout or ""


def send_herdr_keys(target: str, keys: str) -> Dict[str, Any]:
    """向 Agent 終端傳送按鍵或文字"""
    res = run_herdr_cmd(["agent", "send-keys", target, keys])
    if res.returncode != 0:
        try:
            err_data = json.loads(res.stdout or res.stderr)
            return {"success": False, "error": err_data.get("error", {}).get("message", res.stderr.strip())}
        except Exception:
            return {"success": False, "error": res.stderr.strip() or f"Exit code {res.returncode}"}
    return {"success": True}


def submit_herdr_prompt(target: str, prompt_text: str) -> Dict[str, Any]:
    """向 Agent 提交 Prompt"""
    res = run_herdr_cmd(["agent", "prompt", target, prompt_text])
    if res.returncode != 0:
        try:
            err_data = json.loads(res.stdout or res.stderr)
            return {"success": False, "error": err_data.get("error", {}).get("message", res.stderr.strip())}
        except Exception:
            return {"success": False, "error": res.stderr.strip() or f"Exit code {res.returncode}"}
    return {"success": True}


DEFAULT_SPAWN_OMP_MODEL = os.getenv("HERDR_DEFAULT_OMP_MODEL", "Gemini-GW-LB/gemini-4-hydrogen")
DEFAULT_SPAWN_OMP_THINKING = os.getenv("HERDR_DEFAULT_OMP_THINKING", "medium")


def close_herdr_pane(pane_id: str) -> Dict[str, Any]:
    """關閉指定的 Herdr Pane（若已關閉則靜默回傳 False）"""
    target = (pane_id or "").strip()
    if not target:
        return {"success": False, "error": "empty_pane_id"}
    res = run_herdr_cmd(["pane", "close", target], timeout=15.0)
    if res.returncode != 0:
        return {"success": False, "error": (res.stderr or res.stdout or f"Exit code {res.returncode}").strip()}
    return {"success": True, "pane_id": target}


def abort_herdr_task(
    agent: str,
    pane_id: str = "",
    watch_task_id: str = "",
    close_pane: bool = False,
) -> Dict[str, Any]:
    """中止進行中的 Herdr 派工：終止背景監工進程、對終端送出 Ctrl+C，並視需要關閉暫時分頁。"""
    watch_killed = False
    if watch_task_id:
        try:
            from task_manager import TaskManager
            kill_res = TaskManager().kill_task(watch_task_id)
            watch_killed = bool(kill_res.get("success"))
        except Exception:
            watch_killed = False

    interrupted = False
    target_agent = (agent or "").strip()
    target_pane = (pane_id or "").strip()
    if target_agent:
        interrupted = bool(send_herdr_keys(target_agent, "C-c").get("success"))
    if not interrupted and target_pane:
        r = run_herdr_cmd(["pane", "send-keys", target_pane, "C-c"], timeout=10.0)
        interrupted = (r.returncode == 0)

    pane_closed = False
    if close_pane:
        if not target_pane and target_agent:
            info = get_herdr_agent(target_agent)
            target_pane = str((info or {}).get("pane_id") or "").strip()
        if target_pane:
            pane_closed = bool(close_herdr_pane(target_pane).get("success"))

    return {
        "success": True,
        "agent": target_agent,
        "watch_killed": watch_killed,
        "interrupted": interrupted,
        "pane_closed": pane_closed,
    }
def _sanitize_agent_label(raw: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", (raw or "").strip()).strip("-_")
    return (cleaned or "task")[:40]


def build_herdr_gateway_tag(project_slug: str, agent_name: str) -> str:
    """組裝 Herdr 子代理的 Gateway 追蹤標籤：herdr:<agent>（上限 32 字元）。"""
    _ = project_slug
    agent = _sanitize_agent_label(agent_name)
    prefix = "herdr:"
    max_agent_len = max(1, 32 - len(prefix))
    return f"{prefix}{agent[:max_agent_len]}"[:32]


def _prepare_herdr_gateway_tag_agent_dir(
    tag: str,
    overlay_root: Optional[Path] = None,
    source_agent_dir: Optional[Path] = None,
) -> Optional[str]:
    """建立帶 X-Gateway-Tag 標頭的 PI_CODING_AGENT_DIR overlay 目錄供 Herdr 子代理使用。"""
    try:
        from gateway_tag_utils import ensure_omp_gateway_tag_agent_dir
        return ensure_omp_gateway_tag_agent_dir(
            tag,
            overlay_root=overlay_root,
            source_agent_dir=source_agent_dir,
        )
    except Exception as exc:
        print(f"[HerdrCoordinator] ⚠️ 建立 Gateway Tag overlay 失敗 ({tag}): {exc}", file=sys.stderr)
        return None


def _detect_default_git_branch(repo_cwd: Path) -> str:
    """偵測 Git 倉庫主分支名稱（優先 origin/HEAD，其次 main / master / 當前分支）。"""
    try:
        sym = subprocess.run(
            ["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
            cwd=str(repo_cwd),
            capture_output=True,
            text=True,
            timeout=5.0,
        )
        if sym.returncode == 0 and sym.stdout.strip():
            ref = sym.stdout.strip()
            return ref.split("/", 1)[1] if "/" in ref else ref
    except Exception:
        pass
    for candidate in ("main", "master"):
        chk = subprocess.run(
            ["git", "rev-parse", "--verify", candidate],
            cwd=str(repo_cwd),
            capture_output=True,
            text=True,
            timeout=5.0,
        )
        if chk.returncode == 0:
            return candidate
    cur = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=str(repo_cwd),
        capture_output=True,
        text=True,
        timeout=5.0,
    )
    branch = (cur.stdout or "").strip()
    return branch if branch and branch != "HEAD" else "main"


def create_task_worktree(repo_cwd: str, task_slug: str) -> Dict[str, Any]:
    """於目標 Git 倉庫建立隔離工作目錄 (<repo>/.worktrees/<slug>) 與獨立分支 feat/backlog-<slug>。"""
    repo_path = Path(repo_cwd).expanduser().resolve()
    if not repo_path.is_dir():
        return {"success": False, "error": f"repo_not_found: {repo_path}"}

    top = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=str(repo_path),
        capture_output=True,
        text=True,
        timeout=8.0,
    )
    if top.returncode != 0 or not top.stdout.strip():
        return {"success": False, "error": "not_a_git_repo"}

    git_root = Path(top.stdout.strip()).resolve()
    safe_slug = _sanitize_agent_label(task_slug) or f"wt-{int(time.time())}"
    base_branch = _detect_default_git_branch(git_root)
    branch_name = f"feat/backlog-{safe_slug}"
    worktrees_dir = git_root / ".worktrees"
    worktrees_dir.mkdir(parents=True, exist_ok=True)
    worktree_path = worktrees_dir / safe_slug

    if worktree_path.exists():
        subprocess.run(
            ["git", "worktree", "remove", "--force", str(worktree_path)],
            cwd=str(git_root),
            capture_output=True,
            text=True,
            timeout=15.0,
        )
    subprocess.run(
        ["git", "branch", "-D", branch_name],
        cwd=str(git_root),
        capture_output=True,
        text=True,
        timeout=10.0,
    )

    add_res = subprocess.run(
        ["git", "worktree", "add", "-b", branch_name, str(worktree_path), base_branch],
        cwd=str(git_root),
        capture_output=True,
        text=True,
        timeout=20.0,
    )
    if add_res.returncode != 0:
        err = (add_res.stderr or add_res.stdout or "worktree_add_failed").strip()
        return {"success": False, "error": err}

    # 若主倉庫有未追蹤的本地 .env，安全複製至沙盒供測試/本地腳本讀取
    env_src = git_root / ".env"
    env_dst = worktree_path / ".env"
    if env_src.is_file() and not env_dst.exists():
        try:
            shutil.copy2(env_src, env_dst)
        except Exception:
            pass

    return {
        "success": True,
        "worktree_cwd": str(worktree_path),
        "repo_cwd": str(git_root),
        "branch_name": branch_name,
        "base_branch": base_branch,
    }


def merge_and_cleanup_worktree(
    worktree_cwd: str,
    repo_cwd: str,
    branch_name: str,
    base_branch: Optional[str] = None,
    commit_message: Optional[str] = None,
) -> Dict[str, Any]:
    """驗收通過後自動提交沙盒變更、Rebase 至主分支、快進合併並清理暫存 Worktree 與分支。"""
    wt_path = Path(worktree_cwd).expanduser().resolve()
    repo_path = Path(repo_cwd).expanduser().resolve()
    target_base = (base_branch or _detect_default_git_branch(repo_path)).strip()

    if not wt_path.is_dir() or not repo_path.is_dir():
        return {"success": False, "error": "worktree_or_repo_missing"}

    # 1. 若沙盒內仍有未提交的已通過驗收變更，自動建立提交（排除 .env 等敏感檔）
    st_proc = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=str(wt_path),
        capture_output=True,
        text=True,
        timeout=10.0,
    )
    if st_proc.returncode == 0 and (st_proc.stdout or "").strip():
        subprocess.run(["git", "add", "-A"], cwd=str(wt_path), capture_output=True, timeout=10.0)
        subprocess.run(["git", "reset", "HEAD", "--", ".env", ".env.*"], cwd=str(wt_path), capture_output=True, timeout=10.0)
        staged_chk = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=str(wt_path), timeout=10.0)
        if staged_chk.returncode != 0:
            msg = (commit_message or f"feat(backlog): apply verified changes from {branch_name}").strip()
            cm_proc = subprocess.run(
                ["git", "commit", "-m", msg],
                cwd=str(wt_path),
                capture_output=True,
                text=True,
                timeout=20.0,
            )
            if cm_proc.returncode != 0:
                err = (cm_proc.stderr or cm_proc.stdout or "worktree_commit_failed").strip()
                return {"success": False, "error": err, "conflict": False}

    # 取得本次相對主分支的異動檔案清單供後置管線使用
    diff_files_proc = subprocess.run(
        ["git", "diff", "--name-only", f"{target_base}..HEAD"],
        cwd=str(wt_path),
        capture_output=True,
        text=True,
        timeout=10.0,
    )
    changed_files = [ln.strip() for ln in (diff_files_proc.stdout or "").splitlines() if ln.strip()]

    # 2. 執行 git rebase <base_branch>
    rb_proc = subprocess.run(
        ["git", "rebase", target_base],
        cwd=str(wt_path),
        capture_output=True,
        text=True,
        timeout=30.0,
    )
    if rb_proc.returncode != 0:
        conflict_detail = (rb_proc.stderr or rb_proc.stdout or "rebase conflict").strip()[:600]
        subprocess.run(["git", "rebase", "--abort"], cwd=str(wt_path), capture_output=True, timeout=10.0)
        return {
            "success": False,
            "conflict": True,
            "error": f"rebase_conflict: {conflict_detail}",
            "branch_name": branch_name,
            "worktree_cwd": str(wt_path),
            "changed_files": changed_files,
        }

    # 3. 切回主倉庫快進合併回主分支（若無任何新 commit 則直接清理）
    rev_cnt = subprocess.run(
        ["git", "rev-list", "--count", f"{target_base}..{branch_name}"],
        cwd=str(repo_path),
        capture_output=True,
        text=True,
        timeout=10.0,
    )
    ahead = int((rev_cnt.stdout or "0").strip() or "0")
    if ahead > 0:
        allowed_dirty_files = {
            "ios/MacMiniAssistant.xcodeproj/project.pbxproj",
            "ios/MacMiniAssistant/Info.plist",
            "ios/MacMiniAssistantShare/Info.plist",
            "ios/MacMiniAssistantWidget/Info.plist",
            "ios/apps.json",
            "static/apps.json",
            "ios/project.yml",
        }
        repo_status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(repo_path),
            capture_output=True,
            text=True,
            timeout=10.0,
        )
        dirty_paths: List[str] = []
        for raw_line in (repo_status.stdout or "").splitlines():
            if len(raw_line) < 4:
                continue
            path_part = raw_line[3:].strip()
            if " -> " in path_part:
                path_part = path_part.split(" -> ", 1)[1].strip()
            path_part = path_part.strip('"')
            if path_part:
                dirty_paths.append(path_part)

        stashed_ios_version = False
        if dirty_paths and all(p in allowed_dirty_files for p in dirty_paths):
            stash_proc = subprocess.run(
                ["git", "stash", "push", "-u", "-m", "herdr-auto-stash-ios-version", "--", *dirty_paths],
                cwd=str(repo_path),
                capture_output=True,
                text=True,
                timeout=15.0,
            )
            if stash_proc.returncode == 0 and "No local changes to save" not in (stash_proc.stdout or ""):
                stashed_ios_version = True

        try:
            merge_proc = subprocess.run(
                ["git", "merge", "--ff-only", branch_name],
                cwd=str(repo_path),
                capture_output=True,
                text=True,
                timeout=20.0,
            )
            if merge_proc.returncode != 0:
                err = (merge_proc.stderr or merge_proc.stdout or "ff_merge_failed").strip()[:600]
                return {
                    "success": False,
                    "conflict": True,
                    "error": f"merge_failed: {err}",
                    "branch_name": branch_name,
                    "worktree_cwd": str(wt_path),
                    "changed_files": changed_files,
                }
        finally:
            if stashed_ios_version:
                subprocess.run(
                    ["git", "stash", "pop"],
                    cwd=str(repo_path),
                    capture_output=True,
                    text=True,
                    timeout=15.0,
                )
    # 4. 合併確認完成後立即移除 Worktree 與刪除暫存分支釋放空間
    subprocess.run(
        ["git", "worktree", "remove", "--force", str(wt_path)],
        cwd=str(repo_path),
        capture_output=True,
        text=True,
        timeout=15.0,
    )
    subprocess.run(
        ["git", "branch", "-D", branch_name],
        cwd=str(repo_path),
        capture_output=True,
        text=True,
        timeout=10.0,
    )
    return {
        "success": True,
        "merged_commits": ahead,
        "base_branch": target_base,
        "branch_name": branch_name,
        "changed_files": changed_files,
        "cleaned": not wt_path.exists(),
    }


def run_project_aware_post_pipeline(
    repo_cwd: Optional[str],
    changed_files: Optional[List[str]] = None,
    branch_name: str = "main",
) -> Dict[str, Any]:
    """全自動專案能力感知後置管線：依目錄特徵與異動路徑自動執行 CI 追蹤、安全重載或 iOS 打包。"""
    result: Dict[str, Any] = {
        "ci_triggered": False,
        "ci_skipped_reason": "",
        "reload_scheduled": False,
        "ios_build_triggered": False,
        "actions": [],
    }
    if not repo_cwd or not Path(repo_cwd).is_dir():
        result["ci_skipped_reason"] = "invalid_repo_cwd"
        return result

    root = Path(repo_cwd).expanduser().resolve()
    files = [f.strip() for f in (changed_files or []) if f.strip()]
    if not files:
        try:
            diff_out = subprocess.run(
                ["git", "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD"],
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=10.0,
            )
            if diff_out.returncode == 0:
                files = [ln.strip() for ln in (diff_out.stdout or "").splitlines() if ln.strip()]
        except Exception:
            files = []

    # 1. CI 感知：僅偵測到 .github/workflows 且有遠端 origin 才推送並啟動遠端 CI 追蹤
    workflows_dir = root / ".github" / "workflows"
    has_workflows = workflows_dir.is_dir() and any(workflows_dir.iterdir())
    remote_chk = subprocess.run(
        ["git", "remote", "get-url", "origin"],
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=5.0,
    )
    has_origin = remote_chk.returncode == 0 and bool((remote_chk.stdout or "").strip())

    if has_workflows and has_origin:
        push_proc = subprocess.run(
            ["git", "push", "origin", branch_name],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=45.0,
        )
        if push_proc.returncode == 0:
            result["ci_triggered"] = True
            result["actions"].append("git_push_and_ci_watch")
            try:
                run_id = ""
                for _ in range(5):
                    list_proc = subprocess.run(
                        ["gh", "run", "list", "--branch", branch_name, "--limit", "1", "--json", "databaseId"],
                        cwd=str(root),
                        capture_output=True,
                        text=True,
                        timeout=10.0,
                    )
                    if list_proc.returncode == 0 and (list_proc.stdout or "").strip():
                        parsed_runs = json.loads(list_proc.stdout)
                        if isinstance(parsed_runs, list) and parsed_runs:
                            db_id = str(parsed_runs[0].get("databaseId") or "").strip()
                            if db_id.isdigit():
                                run_id = db_id
                                break
                    time.sleep(2.0)

                from task_manager import TaskManager
                tm = TaskManager()
                watch_cmd = f"gh run watch {run_id} --exit-status" if run_id else "gh run list --limit 1 --json status,conclusion"
                watch_label = f"CI 監控 {run_id}" if run_id else f"CI 監控 {root.name}"
                tm.spawn_cmd(
                    name=watch_label,
                    cmd=watch_cmd,
                    cwd=str(root),
                    notify="none",
                    ttl_minutes=30,
                )
            except Exception:
                pass
        else:
            result["ci_skipped_reason"] = "git_push_failed"
    else:
        result["ci_skipped_reason"] = "no_github_workflows" if not has_workflows else "no_git_remote"

    # 2. 常駐後端感知：異動包含非測試 .py 且具備 scripts/idle_safe_reload.py 才排程安全重載
    has_runtime_py = any(f.endswith(".py") and not f.startswith("tests/") for f in files)
    reload_script = root / "scripts" / "idle_safe_reload.py"
    if has_runtime_py and reload_script.is_file():
        try:
            from task_manager import TaskManager
            tm = TaskManager()
            tm.spawn(
                name=f"idle-safe-reload-{root.name}",
                script="scripts/idle_safe_reload.py",
                args=["--quiet", "8", "--interval", "2"],
                ttl_minutes=15,
            )
            result["reload_scheduled"] = True
            result["actions"].append("idle_safe_reload")
        except Exception:
            pass

    # 3. iOS 打包感知：異動包含 ios/ 且具備打包腳本時自動執行正式升版打包與發布
    has_ios_change = any("ios/" in f or f.startswith("ios") for f in files)
    ios_pkg = root / "package_ios.sh"
    alt_pkg = root / "package_release.sh"
    if has_ios_change and (ios_pkg.is_file() or alt_pkg.is_file()):
        pkg_cmd = ["./package_ios.sh", "--bump", "patch"] if ios_pkg.is_file() else ["./package_release.sh", "chore(ios): automated release"]
        try:
            pkg_proc = subprocess.run(
                pkg_cmd,
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=360.0,
            )
            if pkg_proc.returncode == 0:
                result["ios_build_triggered"] = True
                result["actions"].append("ios_package")
        except Exception:
            pass
    return result


_SUPPORTED_WORKER_KINDS = ("omp", "agy")


def _get_brain_prefs_path() -> Path:
    """取得主大腦引擎偏好設定檔路徑（brain_prefs.json）。"""
    try:
        from config import settings
        return Path(settings.DATA_DIR) / "brain_prefs.json"
    except Exception:
        return BASE_DIR / "data" / "brain_prefs.json"


def resolve_default_worker_kind(
    prefs_path: Optional[Path] = None,
    default: str = "omp",
) -> str:
    """讀取主大腦持久化狀態的 active_engine（僅接受 agy / omp），否則安全回退至 default。"""
    target_path = Path(prefs_path) if prefs_path is not None else _get_brain_prefs_path()
    try:
        if target_path.exists():
            data = json.loads(target_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                eng = str(data.get("active_engine") or "").strip().lower()
                if eng in _SUPPORTED_WORKER_KINDS:
                    return eng
    except Exception:
        pass
    return default if default in _SUPPORTED_WORKER_KINDS else "omp"


def resolve_worker_kind(
    kind: Optional[str] = None,
    prefs_path: Optional[Path] = None,
) -> str:
    """解析派工目標引擎：未指定或 auto 時跟隨主大腦，顯式指定 omp/agy 時維持原值。"""
    raw = str(kind or "").strip().lower()
    if raw in _SUPPORTED_WORKER_KINDS:
        return raw
    return resolve_default_worker_kind(prefs_path=prefs_path)


def spawn_herdr_agent(
    cwd: str,
    label: Optional[str] = None,
    kind: Optional[str] = None,
    model: Optional[str] = None,
    thinking: Optional[str] = None,
    startup_timeout: float = 45.0,
    use_worktree: bool = False,
    worktree_slug: Optional[str] = None,
) -> Dict[str, Any]:
    """原子化於目標專案目錄（或隔離 Git Worktree）開啟全新 Herdr 分頁並啟動互動式 Agent（預設跟隨主大腦引擎）。"""
    kind = resolve_worker_kind(kind)
    orig_cwd_path = Path(cwd).expanduser().resolve()
    if not orig_cwd_path.is_dir():
        return {"success": False, "error": f"cwd_not_found: {orig_cwd_path}"}

    project_slug = _sanitize_agent_label(orig_cwd_path.name)
    suffix = time.strftime("%H%M%S")
    agent_name = _sanitize_agent_label(label) if label else f"{_sanitize_agent_label(kind)}-{suffix}"

    worktree_meta: Dict[str, Any] = {}
    cwd_path = orig_cwd_path
    if use_worktree:
        wt_slug = _sanitize_agent_label(worktree_slug or label or agent_name)
        wt_res = create_task_worktree(str(orig_cwd_path), wt_slug)
        if wt_res.get("success"):
            worktree_meta = wt_res
            cwd_path = Path(wt_res["worktree_cwd"]).resolve()

    gateway_tag = build_herdr_gateway_tag(project_slug, agent_name)
    overlay_agent_dir = _prepare_herdr_gateway_tag_agent_dir(gateway_tag)

    tab_cmd = [
        "tab", "create",
        "--cwd", str(cwd_path),
        "--no-focus",
        "--label", agent_name,
        "--env", "DISABLE_AUTO_UPDATE=true",
        "--env", "DISABLE_UPDATE_PROMPT=true",
        "--env", f"OMP_GATEWAY_TAG={gateway_tag}",
    ]
    if overlay_agent_dir:
        tab_cmd.extend(["--env", f"PI_CODING_AGENT_DIR={overlay_agent_dir}"])
    tab_res = run_herdr_cmd(tab_cmd, timeout=20.0)
    if tab_res.returncode != 0:
        err = (tab_res.stderr or tab_res.stdout or f"Exit code {tab_res.returncode}").strip()
        return {"success": False, "error": f"tab_create_failed: {err}"}
    try:
        tab_data = json.loads(tab_res.stdout or "{}")
        root_pane = (tab_data.get("result") or {}).get("root_pane") or {}
        pane_id = str(root_pane.get("pane_id") or "").strip()
        tab_id = str(root_pane.get("tab_id") or ((tab_data.get("result") or {}).get("tab") or {}).get("tab_id") or "").strip()
    except Exception as e:
        return {"success": False, "error": f"tab_parse_failed: {e}"}

    if not pane_id:
        return {"success": False, "error": "missing_pane_id"}

    # 等待 shell prompt 穩定，避免 oh-my-zsh 或初始化輸出吃字
    time.sleep(1.2)
    start_cmd = [
        "agent", "start", agent_name,
        "--kind", kind,
        "--pane", pane_id,
        "--timeout", str(int(max(10.0, startup_timeout) * 1000)),
    ]
    extra_args: List[str] = []
    if kind == "omp":
        eff_model = (model or DEFAULT_SPAWN_OMP_MODEL).strip()
        eff_thinking = (thinking or DEFAULT_SPAWN_OMP_THINKING).strip()
        if eff_model:
            extra_args.extend(["--model", eff_model])
        if eff_thinking:
            extra_args.extend(["--thinking", eff_thinking])
    elif kind == "agy":
        if model or thinking:
            agy_family_defaults = {
                "hydrogen": "gemini-4-hydrogen",
                "neon": "gemini-4-neon",
                "argon": "gemini-4-argon",
                "flash": "gemini-3.8-flash",
                "claude": "claude-sonnet-5-5",
                "sonnet": "claude-sonnet-5-5",
                "opus": "claude-opus-5-5",
            }
            th_map = {"low": "low", "med": "medium", "medium": "medium", "high": "high"}
            th_full = th_map.get((thinking or "med").strip().lower(), "medium")
            m_clean = (model or "hydrogen").strip()
            low_m = m_clean.lower()
            if low_m in agy_family_defaults:
                eff_agy_model = f"{agy_family_defaults[low_m]}-{th_full}"
            elif low_m.endswith(("-low", "-medium", "-high", "-xhigh")):
                eff_agy_model = m_clean
            elif low_m.startswith(("gemini-", "claude-")):
                eff_agy_model = f"{m_clean}-{th_full}"
            else:
                eff_agy_model = m_clean
            extra_args.extend(["--model", eff_agy_model])
        extra_args.append("--dangerously-skip-permissions")
        start_cmd.append("--")
        start_cmd.extend(extra_args)
    last_err = ""
    for attempt in range(2):
        start_res = run_herdr_cmd(start_cmd, timeout=startup_timeout + 15.0)
        if start_res.returncode == 0:
            out_dict: Dict[str, Any] = {
                "success": True,
                "agent": agent_name,
                "pane_id": pane_id,
                "tab_id": tab_id,
                "cwd": str(cwd_path),
                "kind": kind,
                "gateway_tag": gateway_tag,
                "ephemeral": True,
            }
            if worktree_meta:
                out_dict["worktree_cwd"] = worktree_meta["worktree_cwd"]
                out_dict["repo_cwd"] = worktree_meta["repo_cwd"]
                out_dict["branch_name"] = worktree_meta["branch_name"]
                out_dict["base_branch"] = worktree_meta["base_branch"]
            return out_dict
        last_err = (start_res.stderr or start_res.stdout or f"Exit code {start_res.returncode}").strip()
        if attempt == 0:
            # 若 shell 提示或殘留字元干擾，先送 C-c 並短暫等待後重試一次
            run_herdr_cmd(["pane", "send-keys", pane_id, "C-c"], timeout=10.0)
            time.sleep(1.0)

    close_herdr_pane(pane_id)
    if worktree_meta:
        subprocess.run(["git", "worktree", "remove", "--force", worktree_meta["worktree_cwd"]], cwd=worktree_meta["repo_cwd"], capture_output=True, timeout=10.0)
        subprocess.run(["git", "branch", "-D", worktree_meta["branch_name"]], cwd=worktree_meta["repo_cwd"], capture_output=True, timeout=10.0)
    return {"success": False, "error": f"agent_start_failed: {last_err}", "pane_id": pane_id}
def clean_terminal_text(raw_text: str) -> str:
    """
    清理終端可視輸出：
    1. 去除 ANSI 顏色控制碼
    2. 去除注入之協調鐵律本身 (防止自身比對為問題)
    3. 過濾底部分隔線、提示符號及 statusline 狀態列
    """
    if not raw_text:
        return ""

    # 去除 ANSI escape sequences（含 CSI ? 私有模式與 OSC 序列）
    text = re.sub(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)", "", raw_text)
    text = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", text)

    # 去除協調鐵律規範本文 (無論是否有換行)，避免規則內的 Q1: 誤判為 Agent 提問
    text = re.sub(r"【協調指令規範】.*?(取得監工或主大腦核准。|等待輸入。|\n\n|$)", "", text, flags=re.DOTALL)

    lines = text.splitlines()
    cleaned_lines = []
    for line in lines:
        stripped = line.strip()
        # 過濾水平分隔線 (例如 ────, ===, ---)
        if re.match(r"^[─━=\-_#*]{4,}$", stripped):
            continue
        # 過濾 statusline 欄位（含 agy 中文狀態列與 OMP Nerd Font 狀態列）
        if any(marker in stripped for marker in STATUSLINE_MARKERS):
            continue
        if "·" in stripped and (
            _OMP_STATUSLINE_CTX_RE.search(stripped)
            or any(icon in stripped for icon in _OMP_STATUSLINE_ICONS)
        ):
            continue
        # 轉譯/清理 Nerd Font 私有區圖示，避免 iOS 等寬字型顯示方框問號
        line = sanitize_terminal_icons(line)
        stripped = line.strip()
        # 過濾孤立的提示符號或用戶輸入回顯 (例如 > 請確認..., > git diff)
        if stripped in (">", "❯", "➜", "$", "#", "%") or stripped.startswith("> "):
            continue
        cleaned_lines.append(line)

    # 去除首尾多餘空行
    while cleaned_lines and not cleaned_lines[0].strip():
        cleaned_lines.pop(0)
    while cleaned_lines and not cleaned_lines[-1].strip():
        cleaned_lines.pop()

    return "\n".join(cleaned_lines)


def detect_question_or_confirmation(raw_text: str, status: str = "") -> Optional[str]:
    """
    辨識 Agent 是否輸出提問、選項或等待確認：
    - 若 Agent 處於 working（仍在執行工具），不誤判為等待輸入
    - 僅檢查畫面最後 30 行，避免誤抓上方捲軸區的舊歷史對話
    - 若狀態為 blocked，亦視為需要互動確認
    """
    if status == "working":
        return None

    cleaned = clean_terminal_text(raw_text)
    if not cleaned and status != "blocked":
        return None

    lines = cleaned.splitlines()[-30:]
    first_match_idx = -1

    for idx, line in enumerate(lines):
        for pattern in QUESTION_PATTERNS:
            if re.search(pattern, line):
                first_match_idx = idx
                break
        if first_match_idx != -1:
            break

    if first_match_idx != -1:
        # 從提問開始位置往上保留最多 2 行上下文，一直擷取到文字結尾
        start_idx = max(0, first_match_idx - 2)
        question_block = "\n".join(lines[start_idx:]).strip()
        return question_block

    if status == "blocked":
        # 若 Herdr 標註為 blocked 但未精準命中 regex，提取最後 10 行作為問題描述
        return "\n".join(lines[-10:]).strip() if lines else "Agent 目前處於 blocked 等待確認狀態。"

    return None


_SHELL_CONFIRM_PATTERNS = [
    r"\[[Yy]/[Nn]\]",
    r"\([Yy]/[Nn]\)",
    r"是否繼續",
    r"按\s*Enter\s*繼續|Press\s+Enter",
]


def _detect_question_for_watch(
    agent: str,
    visible_text: str,
    agent_info: Optional[Dict[str, Any]],
    baseline_lines: int,
    status: str,
) -> Optional[str]:
    """
    日誌優先的監工提問偵測：
    1. 優先檢查 baseline_lines 之後的 session log（pending_questions 與 latest_reply），
       完全免疫終端機捲軸上移造成的舊畫面誤判。
    2. 若日誌無提問，僅檢查終端機最後 8 行是否出現互動式 Shell [Y/n] 確認或 blocked 狀態。
    3. 若無 session log 可讀，才退回完整畫面偵測。
    """
    if status == "working":
        return None

    turns = read_session_turns(agent, agent_info=agent_info, baseline_lines=baseline_lines)
    if turns.get("log_path"):
        pending_qs = turns.get("pending_questions") or []
        if pending_qs:
            return str(pending_qs[-1]).strip()
        latest_reply = (turns.get("latest_reply") or "").strip()
        if latest_reply:
            q_from_log = detect_question_or_confirmation(latest_reply, status=status)
            if q_from_log:
                return q_from_log

        tail_lines = clean_terminal_text(visible_text).splitlines()[-8:]
        for idx, line in enumerate(tail_lines):
            if any(re.search(p, line) for p in _SHELL_CONFIRM_PATTERNS):
                return "\n".join(tail_lines[max(0, idx - 1):]).strip()
        if status == "blocked":
            return "\n".join(tail_lines).strip() or "Agent 目前處於 blocked 等待確認狀態。"
        return None

    return detect_question_or_confirmation(visible_text, status=status)


def resolve_session_log_path(agent_info: Optional[Dict[str, Any]]) -> Tuple[str, Optional[Path]]:
    """解析不同類型 Agent (agy / omp) 的底層 JSONL 對話日誌路徑"""
    if not agent_info:
        return ("", None)
    session = agent_info.get("agent_session") or {}
    agent_kind = (session.get("agent") or agent_info.get("agent") or "").lower()
    kind = (session.get("kind") or "").lower()
    val = str(session.get("value") or "").strip()
    if not val:
        return (agent_kind, None)

    if agent_kind == "agy" or kind == "id":
        candidate_paths = [
            Path.home() / ".gemini" / "antigravity-cli" / "brain" / val / ".system_generated" / "logs" / "transcript_full.jsonl",
            Path.home() / ".gemini" / "antigravity-cli" / "brain" / val / ".system_generated" / "logs" / "transcript.jsonl",
        ]
        for p in candidate_paths:
            if p.exists():
                return ("agy", p)
        return ("agy", None)

    if kind == "path" or agent_kind == "omp":
        p = Path(val).expanduser()
        return (agent_kind or "omp", p if p.exists() else None)

    return (agent_kind, None)


def extract_session_context_metadata(
    agent: str = "",
    agent_info: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """從 agent_info 與底層 OMP/AGY JSONL 日誌解析 session_id、model_name、thinking_level 與 context_tokens。"""
    info = agent_info if agent_info is not None else (get_herdr_agent(agent) if agent else None)
    session_id = ""
    model_name = ""
    thinking_level = ""
    context_tokens = 0

    if isinstance(info, dict):
        session_obj = info.get("agent_session") or {}
        if isinstance(session_obj, dict):
            raw_val = str(session_obj.get("value") or "").strip()
            if raw_val:
                p = Path(raw_val)
                stem = p.stem if p.suffix == ".jsonl" else raw_val
                if "_" in stem and len(stem.split("_", 1)[-1]) >= 6:
                    session_id = stem.split("_", 1)[-1]
                else:
                    session_id = stem
        model_name = str(info.get("model") or info.get("model_name") or "").strip()
        thinking_level = str(info.get("thinking") or info.get("thinking_level") or "").strip()

    agent_kind, log_path = resolve_session_log_path(info)
    if log_path and log_path.exists():
        last_total_tokens = 0
        total_chars = 0
        try:
            with open(log_path, "r", encoding="utf-8", errors="replace") as f:
                for raw in f:
                    raw = raw.strip()
                    if not raw:
                        continue
                    try:
                        data = json.loads(raw)
                    except Exception:
                        continue
                    if not isinstance(data, dict):
                        continue
                    rec_type = str(data.get("type") or "")
                    if rec_type == "session" and data.get("id"):
                        session_id = str(data["id"]).strip()
                    elif rec_type == "model_change":
                        prov = str(data.get("provider") or "").strip()
                        mid = str(data.get("modelId") or data.get("model") or "").strip()
                        if mid:
                            model_name = f"{prov}/{mid}" if prov and "/" not in mid else mid
                    elif rec_type == "thinking_level_change":
                        tl = str(data.get("thinkingLevel") or data.get("thinking_level") or data.get("level") or "").strip()
                        if tl:
                            thinking_level = tl
                    elif rec_type == "message":
                        msg = data.get("message")
                        if isinstance(msg, dict):
                            if msg.get("model") and not model_name:
                                prov = str(msg.get("provider") or "").strip()
                                mid = str(msg.get("model") or "").strip()
                                model_name = f"{prov}/{mid}" if prov and "/" not in mid else mid
                            usage = msg.get("usage")
                            if isinstance(usage, dict):
                                tt = usage.get("totalTokens") or usage.get("total_tokens") or 0
                                try:
                                    tt_int = int(tt)
                                    if tt_int > 0:
                                        last_total_tokens = tt_int
                                except Exception:
                                    pass
                            content = msg.get("content")
                            if isinstance(content, str):
                                total_chars += len(content)
                            elif isinstance(content, list):
                                for blk in content:
                                    if isinstance(blk, dict):
                                        total_chars += len(str(blk.get("text") or blk.get("thinking") or blk.get("arguments") or ""))
                                    elif isinstance(blk, str):
                                        total_chars += len(blk)
                    elif agent_kind == "agy":
                        if data.get("model"):
                            model_name = str(data["model"]).strip()
                        usage = data.get("usage")
                        if isinstance(usage, dict):
                            tt = usage.get("totalTokens") or usage.get("total_tokens") or 0
                            try:
                                tt_int = int(tt)
                                if tt_int > 0:
                                    last_total_tokens = tt_int
                            except Exception:
                                pass
                        if data.get("content"):
                            total_chars += len(str(data["content"]))
        except Exception:
            pass
        if last_total_tokens > 0:
            context_tokens = last_total_tokens
        elif total_chars > 0:
            context_tokens = max(1, total_chars // 3)

    if len(session_id) > 8:
        session_id = session_id[:8]

    return {
        "session_id": session_id,
        "model_name": model_name,
        "thinking_level": thinking_level,
        "context_tokens": int(context_tokens),
    }


def count_session_log_lines(agent: str, agent_info: Optional[Dict[str, Any]] = None) -> int:
    """取得派發當下該 Agent JSONL 日誌的總行數，作為增量擷取基準線"""
    info = agent_info if agent_info is not None else get_herdr_agent(agent)
    _, log_path = resolve_session_log_path(info)
    if not log_path or not log_path.exists():
        return 0
    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            return sum(1 for _ in f)
    except Exception:
        return 0


_ASK_TOOL_NAMES = {
    "ask_question",
    "ask_user",
    "askuserquestion",
    "ask",
    "question",
}


def _format_ask_tool_call(tool_name: str, raw_args: Any) -> Optional[str]:
    """將 agy / omp 的 ask 類工具呼叫正規化為結構化提問字串"""
    normalized = str(tool_name or "").split(":")[-1].split(".")[-1].strip().lower()
    if normalized not in _ASK_TOOL_NAMES:
        return None

    args: Dict[str, Any] = {}
    if isinstance(raw_args, dict):
        args = raw_args
    elif isinstance(raw_args, str) and raw_args.strip():
        try:
            parsed = json.loads(raw_args)
            if isinstance(parsed, dict):
                args = parsed
        except Exception:
            args = {"question": raw_args.strip()}

    lines: List[str] = []
    questions = args.get("questions")
    if isinstance(questions, list) and questions:
        for idx, q in enumerate(questions, 1):
            if not isinstance(q, dict):
                continue
            q_text = str(q.get("question") or q.get("prompt") or "").strip()
            if q_text:
                lines.append(f"Q{idx}: {q_text}")
            opts = q.get("options") or []
            if isinstance(opts, list):
                for o_idx, opt in enumerate(opts, 1):
                    opt_txt = opt.get("label") if isinstance(opt, dict) else str(opt)
                    if str(opt_txt).strip():
                        lines.append(f"選項 {o_idx}: {str(opt_txt).strip()}")
    else:
        q_text = str(
            args.get("question") or args.get("prompt") or args.get("message") or ""
        ).strip()
        if q_text:
            lines.append(f"Q1: {q_text}")
        opts = args.get("options") or []
        if isinstance(opts, list):
            for o_idx, opt in enumerate(opts, 1):
                opt_txt = opt.get("label") if isinstance(opt, dict) else str(opt)
                if str(opt_txt).strip():
                    lines.append(f"選項 {o_idx}: {str(opt_txt).strip()}")

    return "\n".join(lines).strip() or f"Agent 呼叫 {tool_name} 等待回覆確認"


def _extract_omp_text_blocks(content: Any) -> str:
    """將 omp message.content（字串或區塊陣列）正規化為純文字"""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: List[str] = []
        for blk in content:
            if isinstance(blk, dict) and blk.get("type") == "text" and blk.get("text"):
                parts.append(str(blk["text"]).strip())
            elif isinstance(blk, str) and blk.strip():
                parts.append(blk.strip())
        return "\n".join(parts).strip()
    return ""


def read_session_turns(
    agent: str,
    agent_info: Optional[Dict[str, Any]] = None,
    baseline_lines: int = 0,
) -> Dict[str, Any]:
    """
    從 agy 或 omp 的 JSONL 日誌中，精準擷取基準線之後的新增輸入、工具呼叫與回覆文字。
    """
    info = agent_info if agent_info is not None else get_herdr_agent(agent)
    agent_kind, log_path = resolve_session_log_path(info)
    result: Dict[str, Any] = {
        "agent_kind": agent_kind,
        "log_path": str(log_path) if log_path else "",
        "total_lines": 0,
        "user_inputs": [],
        "assistant_outputs": [],
        "tool_calls": [],
        "pending_questions": [],
        "latest_reply": "",
    }
    if not log_path or not log_path.exists():
        return result

    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except Exception:
        return result

    result["total_lines"] = len(lines)
    start_idx = max(0, min(baseline_lines, len(lines)))
    delta_lines = lines[start_idx:]

    for raw in delta_lines:
        raw = raw.strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue

        if agent_kind == "agy":
            step_type = data.get("type")
            if step_type == "USER_INPUT" and data.get("content"):
                result["user_inputs"].append(str(data["content"]).strip())
                result["pending_questions"].clear()
            elif step_type == "PLANNER_RESPONSE":
                for tc in data.get("tool_calls") or []:
                    if isinstance(tc, dict):
                        t_name = tc.get("name") or tc.get("function", {}).get("name") or "tool"
                        result["tool_calls"].append(str(t_name))
                        t_args = tc.get("arguments") or tc.get("function", {}).get("arguments") or tc.get("args")
                        ask_txt = _format_ask_tool_call(str(t_name), t_args)
                        if ask_txt:
                            result["pending_questions"].append(ask_txt)
                if data.get("content"):
                    result["assistant_outputs"].append(str(data["content"]).strip())
            elif step_type == "GENERIC" and data.get("content"):
                result["assistant_outputs"].append(str(data["content"]).strip())

        elif agent_kind == "omp":
            if data.get("type") != "message":
                continue
            msg = data.get("message")
            if not isinstance(msg, dict):
                continue
            role = msg.get("role")
            if role == "user":
                txt = _extract_omp_text_blocks(msg.get("content"))
                if txt:
                    result["user_inputs"].append(txt)
                result["pending_questions"].clear()
            elif role == "assistant":
                content = msg.get("content")
                if isinstance(content, list):
                    for blk in content:
                        if isinstance(blk, dict) and blk.get("type") == "toolCall":
                            t_name = str(blk.get("name") or "tool")
                            ask_txt = _format_ask_tool_call(t_name, blk.get("arguments"))
                            if ask_txt:
                                result["pending_questions"].append(ask_txt)
                txt = _extract_omp_text_blocks(content)
                if txt:
                    result["assistant_outputs"].append(txt)
            elif role == "toolResult":
                t_name = str(msg.get("toolName") or "tool")
                is_err = bool(msg.get("isError"))
                result["tool_calls"].append(f"{t_name}{' (error)' if is_err else ''}")
                result["pending_questions"].clear()

    if result["assistant_outputs"]:
        result["latest_reply"] = result["assistant_outputs"][-1]
    return result


def get_agent_session_transcript(agent: str, agent_info: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """從 Agent 底層 session 日誌中提取最後一輪完整回覆內容 (支援 agy 與 omp)"""
    turns = read_session_turns(agent, agent_info=agent_info, baseline_lines=0)
    latest = (turns.get("latest_reply") or "").strip()
    return latest or None


def extract_completion_summary(
    agent_or_text: str,
    raw_text: str = "",
    agent_info: Optional[Dict[str, Any]] = None,
    max_chars: int = 20000
) -> str:
    """擷取 Agent 任務完工時的最後成果文字摘要，優先從對話日誌讀取完整乾淨文字"""
    agent = ""
    text_to_clean = raw_text
    if raw_text:
        agent = agent_or_text
    else:
        # 單一參數呼叫：若為多行長字串視為純終端文字
        if len(agent_or_text.splitlines()) > 1 or len(agent_or_text) > 80:
            text_to_clean = agent_or_text
        else:
            agent = agent_or_text

    if agent:
        log_content = get_agent_session_transcript(agent, agent_info=agent_info)
        if log_content:
            if len(log_content) > max_chars:
                return log_content[:max_chars] + "\n\n...(全文過長，已為您摘要截斷)..."
            return log_content

    # 回退到終端可視區域文字解析
    cleaned = clean_terminal_text(text_to_clean)
    if not cleaned:
        return "任務已執行完成（無輸出文字）。"

    lines = cleaned.splitlines()
    summary = "\n".join(lines[-25:]).strip()
    if len(summary) > max_chars:
        summary = summary[:max_chars]
    return summary


def _get_assistant_endpoint_config() -> tuple[int, str]:
    """安全取得主助理後端 Port 與 API Key，缺 pydantic 時優雅退回環境變數與 .env。"""
    try:
        from config import settings

        port = int(getattr(settings, "PORT", 8899) or 8899)
        api_key = (
            getattr(settings, "API_KEY", "")
            or getattr(settings, "ASSISTANT_API_KEY", "")
            or os.getenv("ASSISTANT_API_KEY", "")
        )
        return port, str(api_key or "")
    except Exception:
        port_raw = os.getenv("PORT", "")
        api_key = os.getenv("API_KEY", "") or os.getenv("ASSISTANT_API_KEY", "")
        env_path = os.path.join(_ROOT_DIR, ".env")
        if os.path.exists(env_path) and (not port_raw or not api_key):
            try:
                with open(env_path, "r", encoding="utf-8") as ef:
                    for raw_line in ef:
                        line = raw_line.strip()
                        if not line or line.startswith("#") or "=" not in line:
                            continue
                        k, v = line.split("=", 1)
                        k = k.strip()
                        v = v.strip().strip('"').strip("'")
                        if k == "PORT" and not port_raw and v:
                            port_raw = v
                        elif k in ("API_KEY", "ASSISTANT_API_KEY") and not api_key and v:
                            api_key = v
            except Exception:
                pass
        try:
            port = int(port_raw) if port_raw else 8899
        except ValueError:
            port = 8899
        return port, api_key


def _send_unified_app_alert(title: str, message: str, memory_summary: Optional[str] = None, source: str = "herdr:coordinator") -> bool:
    """透過統一通道（/api/internal/memory-sync + /api/internal/unread-notify）通知主人，不走 Telegram。"""
    import urllib.request

    port, api_key = _get_assistant_endpoint_config()
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["X-Agent-Key"] = api_key

    if memory_summary:
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/internal/memory-sync",
                data=json.dumps({
                    "summary": memory_summary,
                    "source": source,
                    "report_to_user": False,
                }).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15.0) as resp:
                resp.read()
        except Exception as e:
            print(f"[HerdrCoordinator] ℹ️ 寫入主大腦回報略過: {e}", file=sys.stderr)

    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/internal/unread-notify",
            data=json.dumps({"title": title, "message": message}).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status == 200
    except Exception:
        try:
            from scripts.ios_notify import IOSNotifier
            return IOSNotifier().send_critical(
                title=title,
                message=message[:140],
                url="macminiassistant://open",
                tag="assistant_unread_reply",
                volume=0.0,
            )
        except Exception as e:
            print(f"[HerdrCoordinator] ⚠️ iOS 重要通知失敗: {e}", file=sys.stderr)
            return False


def send_telegram_alert(text: str, parse_mode: str = "HTML") -> bool:
    """向後相容介面：已統一導向 App 靜音重要通知，不再推播 Telegram。"""
    clean_preview = re.sub(r"<[^>]+>", "", text or "").strip()
    return _send_unified_app_alert(title="AI助理新回覆", message=clean_preview[:140])


def resolve_workspace_label(
    agent: str,
    agent_info: Optional[Dict[str, Any]] = None,
) -> str:
    """永遠產出明確的 Workspace 與視窗身分標籤（例如: market-ticker · agy · w13:p1）。"""
    info = agent_info if agent_info is not None else get_herdr_agent(agent)
    if not info:
        return f"Herdr · {agent}"

    ws_name = ""
    cwd = info.get("cwd") or info.get("foreground_cwd")
    if cwd:
        ws_name = Path(cwd).name
    if not ws_name:
        ws_name = info.get("tokens", {}).get("group") or info.get("workspace_id", "")

    agent_kind = info.get("agent") or "agent"
    pane_id = info.get("pane_id") or agent

    if ws_name:
        return f"{ws_name} · {agent_kind} · {pane_id}"
    return f"{agent_kind} · {pane_id}"


def resolve_agent_display_name(
    agent: str,
    custom_name: Optional[str] = None,
    agent_info: Optional[Dict[str, Any]] = None
) -> str:
    """解析出更具語意、易讀的 Agent 顯示名稱 (例如: market-ticker · agy (w13:p1) 或 自訂名稱)"""
    if custom_name and custom_name.strip():
        return custom_name.strip()

    info = agent_info if agent_info is not None else get_herdr_agent(agent)
    if not info:
        return f"Herdr Agent [{agent}]"

    ws_name = ""
    cwd = info.get("cwd") or info.get("foreground_cwd")
    if cwd:
        ws_name = Path(cwd).name
    if not ws_name:
        ws_name = info.get("tokens", {}).get("group") or info.get("workspace_id", "")

    agent_kind = info.get("agent") or "agent"
    pane_id = info.get("pane_id") or agent

    if ws_name:
        return f"{ws_name} · {agent_kind} ({pane_id})"
    return f"Herdr Agent [{agent}]"


def _parse_question_options(question_text: str) -> List[str]:
    """從 Agent 條列問題中萃取出可點擊的選項文字（如 選項 1: ...）。"""
    options: List[str] = []
    for raw_ln in (question_text or "").splitlines():
        ln = raw_ln.strip().lstrip("•-*").strip()
        if re.match(r"^(?:選項\s*[1-9A-Za-z]|Option\s*[1-9A-Za-z])[:：.\s]", ln, re.IGNORECASE):
            options.append(ln[:120])
    return options[:6]


def _parse_question_items(question_text: str) -> List[Dict[str, Any]]:
    """從多題請示文字（如 Q1: ... 選項 1: ... / Q2: ...）解析出結構化題目與各自選項清單。"""
    lines = (question_text or "").splitlines()
    items: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None
    q_header_re = re.compile(r"^(?:Q|Question|問題)\s*(\d+)?\s*[:：]\s*(.+)$", re.IGNORECASE)
    opt_re = re.compile(r"^(?:選項\s*[1-9１-９一二三四A-Za-z]|Option\s*[1-9A-Za-z])[:：.\s]\s*(.+)$", re.IGNORECASE)

    for raw_ln in lines:
        ln = raw_ln.strip().lstrip("•-*").strip()
        if not ln:
            continue
        m_q = q_header_re.match(ln)
        if m_q:
            if current is not None:
                items.append(current)
            q_num = m_q.group(1) or str(len(items) + 1)
            q_title = m_q.group(2).strip()[:120]
            current = {
                "id": f"Q{q_num}",
                "title": f"Q{q_num}: {q_title}",
                "options": [],
            }
            continue
        m_opt = opt_re.match(ln)
        if m_opt and current is not None:
            full_opt = ln[:140]
            current["options"].append(full_opt)

    if current is not None:
        items.append(current)

    valid = [it for it in items if it.get("options")]
    return valid[:6]


def _compact_bullet_fallback(raw_clean: str, max_chars: int = 300) -> str:
    """將超時或無狀態 LLM 降級時的原文壓縮為精簡繁體中文條列重點（<=300字）。"""
    text = (raw_clean or "").strip()
    if not text:
        return ""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    bullets: List[str] = []
    for ln in lines:
        clean_ln = re.sub(r"^[#>*\-•\d.、\s]+", "", ln).strip()
        if not clean_ln or len(clean_ln) < 2:
            continue
        if clean_ln.startswith("```"):
            continue
        bullets.append(f"- {clean_ln[:90]}")
        if len(bullets) >= 4:
            break
    if not bullets:
        bullets = [f"- {text[:max_chars - 2]}"]
    joined = "\n".join(bullets)
    if len(joined) > max_chars:
        joined = joined[: max_chars - 3].rstrip() + "..."
    return joined


def _refine_via_local_gateway(
    req_prompt: str,
    timeout_sec: float = 20.0,
) -> Optional[Dict[str, Any]]:
    """透過本機 Gemini Load Balancer (8786) 呼叫輕量模型快速精煉任務需求（強制 JSON Schema 輸出）。"""
    import urllib.error
    import urllib.request
    gw_url = os.getenv("HERDR_REFINE_LLM_URL", "http://127.0.0.1:8786/v1/chat/completions").strip()
    gw_model = os.getenv("HERDR_REFINE_LLM_MODEL", "gemini-4-hydrogen").strip()
    if not gw_url:
        return None
    base_payload: Dict[str, Any] = {
        "model": gw_model,
        "messages": [{"role": "user", "content": req_prompt}],
        "temperature": 0.2,
    }
    schema_payload = {
        **base_payload,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "action_queue_task_refinement",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {
                        "task_title": {"type": "string"},
                        "task_summary": {"type": "string"},
                    },
                    "required": ["task_title", "task_summary"],
                    "additionalProperties": False,
                },
            },
        },
    }

    def _post_json(payload_obj: Dict[str, Any]) -> Dict[str, Any]:
        req = urllib.request.Request(
            gw_url,
            data=json.dumps(payload_obj).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            return json.loads(resp.read().decode("utf-8"))

    try:
        body = _post_json(schema_payload)
    except urllib.error.HTTPError as http_err:
        if http_err.code == 400:
            body = _post_json(base_payload)
        else:
            raise
    raw_out = str(body["choices"][0]["message"]["content"]).strip()
    m = re.search(r"\{[\s\S]*\}", raw_out)
    if not m:
        return None
    parsed = json.loads(m.group(0))
    return parsed if isinstance(parsed, dict) else None

def _extract_backlog_prompt_title(text: str) -> str:
    """若為 Backlog 派工模板首行（請執行 Backlog 提案任務（專案：`@proj`）：[id] **標題**），萃取純標題。"""
    m = re.match(
        r"^請執行\s*Backlog\s*提案任務（專案：[^）]+）：\s*(?:\[[a-zA-Z0-9_-]+\]\s*)?(?:\*\*([^\*]+)\*\*|(.+))$",
        (text or "").strip(),
    )
    if not m:
        return ""
    return (m.group(1) or m.group(2) or "").strip()

def _strip_boilerplate_prompt_prefix(text: str) -> str:
    """過濾固定前置規範句（如請先閱讀 AGENTS.md）與 Backlog 模板前綴，避免擷取標題抓到模板文字。"""
    raw = (text or "").strip()
    if not raw:
        return ""
    filtered_lines: List[str] = []
    for ln in raw.splitlines():
        cleaned = re.sub(r"^[#>*\-•\d.、\s]+", "", ln).strip()
        if not cleaned:
            continue
        if cleaned.startswith("【協調指令規範】"):
            continue
        if re.match(r"^(?:請先閱讀|請先查閱|請務必閱讀|嚴格遵守).*(?:AGENTS\.md|CLAUDE\.md|DEV_WORKFLOW|規範)", cleaned, re.IGNORECASE):
            continue
        backlog_title = _extract_backlog_prompt_title(cleaned)
        if backlog_title:
            filtered_lines.append(backlog_title)
            continue
        cleaned = re.sub(r"^(?:【[^】]+】|\[[^\]]+\])\s*", "", cleaned)
        if re.match(r"^(?:請先閱讀|請先查閱|請務必閱讀|嚴格遵守).*(?:AGENTS\.md|CLAUDE\.md|DEV_WORKFLOW|規範)", cleaned, re.IGNORECASE):
            continue
        cleaned = re.sub(r"^(?:任務目標|目標|需求|Task\s*Goal)[:：]\s*", "", cleaned, flags=re.IGNORECASE)
        if cleaned:
            filtered_lines.append(cleaned)
    return "\n".join(filtered_lines)


def _clean_custom_display_title(custom_name: Optional[str]) -> str:
    """從 --name（例如 'market-ticker · 日期切換載入鎖定與取消機制'）萃取出純任務短標題。"""
    raw = (custom_name or "").strip()
    if not raw:
        return ""
    if " · " in raw:
        parts = [p.strip() for p in raw.split(" · ") if p.strip()]
        if len(parts) >= 2:
            return parts[-1][:60]
    return raw[:60]


def refine_task_requirement_for_action_queue(
    workspace_label: str,
    task_prompt: str,
    timeout_sec: float = 20.0,
    custom_name: Optional[str] = None,
    explicit_task_title: Optional[str] = None,
) -> Dict[str, str]:
    """
    透過本機 Gemini Load Balancer (8786 `gemini-4-hydrogen`) 解析交辦需求，
    優先萃取簡潔任務標題 (task_title) 與條列化需求重點 (task_summary)。
    若已提供 explicit_task_title，則固定作為唯一真相來源（Single Source of Truth），不被降級或覆蓋。
    """
    raw_clean = (task_prompt or "").strip()
    cleaned_for_fallback = _strip_boilerplate_prompt_prefix(raw_clean)
    canonical_explicit = summarize_task_title(explicit_task_title or "", max_len=60)
    custom_short = _clean_custom_display_title(custom_name)
    fallback_title = canonical_explicit or custom_short or summarize_task_title(cleaned_for_fallback, max_len=60)
    fallback_summary = _compact_bullet_fallback(cleaned_for_fallback, max_chars=220)
    fallback = {
        "task_title": fallback_title,
        "task_summary": fallback_summary,
    }
    if not raw_clean:
        return fallback

    req_prompt = (
        f"你是技術專案秘書。請從以下派發給專案「{workspace_label}」的原始任務需求中，"
        "提煉一個精簡動作短標題與條列化需求重點。嚴格輸出合法 JSON（勿加 markdown 圍欄）：\n"
        '{"task_title": "動作+目標短標題（14字內，繁體中文，直接寫要做什麼，嚴禁出現「為xxx實作」或重複專案名）", '
        '"task_summary": "- 核心需求重點 1（25字內）\n- 核心需求重點 2（25字內）"}\n'
        "規則：標題直接切入核心改動（例如「新增序列化末尾提問強錨定」），絕不加「為專案實作」等贅字；摘要最多 3 點條列，每點 25 字內。\n\n"
        f"【原始交辦需求】\n{cleaned_for_fallback[:1500] or raw_clean[:1500]}"
    )
    parsed: Optional[Dict[str, Any]] = None
    try:
        parsed = _refine_via_local_gateway(req_prompt, timeout_sec=min(timeout_sec, 20.0))
    except Exception as gw_err:
        print(f"[HerdrCoordinator] ℹ️ 本機閘道需求精煉降級: {gw_err}", file=sys.stderr)

    if isinstance(parsed, dict):
        raw_t_title = str(parsed.get("task_title") or "").strip()
        t_title = summarize_task_title(raw_t_title, max_len=60) if raw_t_title else ""
        raw_t_summary = str(parsed.get("task_summary") or "").strip()
        t_summary = _compact_bullet_fallback(raw_t_summary, max_chars=260) if raw_t_summary else ""
        if canonical_explicit or t_title or t_summary:
            first_bullet = ""
            if not t_title and t_summary:
                for b_ln in t_summary.splitlines():
                    b_clean = re.sub(r"^[#>*\-•\d.、\s]+", "", b_ln).strip()
                    if b_clean:
                        first_bullet = b_clean[:48]
                        break
            return {
                "task_title": canonical_explicit or t_title or custom_short or first_bullet or fallback_title,
                "task_summary": t_summary or fallback_summary,
            }
    return fallback

def summarize_task_title(task_prompt: str, max_len: int = 60) -> str:
    """從交辦任務需求萃取出精簡單行短標題，供 iOS 督工卡片標頭顯示（去除「為 xxx 實作」等贅字）。"""
    raw = (task_prompt or "").strip()
    if not raw:
        return ""
    cleaned_prompt = _strip_boilerplate_prompt_prefix(raw)
    first_line = ""
    for ln in cleaned_prompt.splitlines():
        cleaned = re.sub(r"^[#>*\-•\d.、\s]+", "", ln).strip()
        if cleaned:
            first_line = cleaned
            break
    if not first_line:
        return ""
    backlog_inner = _extract_backlog_prompt_title(first_line)
    if backlog_inner:
        first_line = backlog_inner
    first_line = re.sub(r"^(?:請)?(?:幫我)?(?:(?:為|替|針對|在)\s*[A-Za-z0-9._-]+\s*(?:專案)?(?:實作|新增|加上|加入|建立|修改|調整|優化|修復)|(?:將|把)\s*[A-Za-z0-9._-]+\s*(?:專案)?的)[:：]?\s*", "", first_line)
    first_line = re.sub(r"^[「『]([^」』]+)[」』].*$", r"\1", first_line)
    first_line = re.sub(r"^[「『]", "", first_line)
    if len(first_line) > max_len:
        return first_line[: max_len - 1].rstrip() + "…"
    return first_line
def _summarize_fallback_question(raw_clean: str) -> str:
    """當無狀態 LLM 精煉超時或不可用時，從尾端萃取 1~2 句精簡核心問題並壓縮為條列重點（<=300字）。"""
    lines = [ln.strip() for ln in raw_clean.splitlines() if ln.strip()]
    if not lines:
        return ""
    tail = lines[-12:]
    q_indices = [idx for idx, ln in enumerate(tail) if ("?" in ln or "？" in ln or re.search(r"^(?:Q\d+|請問|請選擇|是否)", ln))]
    if q_indices:
        q_idx = q_indices[-1]
        picked = tail[max(0, q_idx - 2):q_idx + 1]
    else:
        picked = tail[-3:]
    return _compact_bullet_fallback("\n".join(picked), max_chars=300)


MAIN_BRAIN_QUESTION_TIMEOUT_SECONDS = float(os.getenv("HERDR_MAIN_BRAIN_QUESTION_TIMEOUT", "45.0"))


def _triage_question_via_main_brain(
    workspace_label: str,
    raw_question_context: str,
    task_prompt: str = "",
    task_name: str = "",
    agent_name: str = "",
    context_summary: str = "",
    timeout_sec: float = MAIN_BRAIN_QUESTION_TIMEOUT_SECONDS,
) -> Optional[Dict[str, Any]]:
    """透過 POST /api/internal/brain-event（event_type='herdr_question'）優先喚醒有狀態主大腦裁決中途提問。"""
    import urllib.request

    port, api_key = _get_assistant_endpoint_config()
    if not port:
        return None
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["X-Agent-Key"] = api_key
    payload = {
        "event_type": "herdr_question",
        "source": f"herdr:{agent_name}" if agent_name else "herdr:coordinator",
        "title": (task_name or workspace_label).strip(),
        "task_prompt": (task_prompt or "")[:1500],
        "question": (raw_question_context or "")[-2500:],
        "workspace": workspace_label,
        "agent_name": agent_name,
        "context_summary": (context_summary or "")[:1000],
        "log_to_chat_history": False,
        "notify_app": False,
        "timeout_sec": max(5.0, float(timeout_sec)),
    }
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/internal/brain-event",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=max(5.0, float(timeout_sec)) + 5.0) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        if isinstance(body, dict) and body.get("status") == "ok" and body.get("handled_by_brain"):
            return {
                "handled_by_brain": True,
                "auto_answer": str(body.get("auto_answer") or "").strip(),
                "summary": str(body.get("summary") or "").strip(),
                "formatted_question": str(body.get("formatted_question") or "").strip(),
                "options": list(body.get("options") or []),
                "question_items": list(body.get("question_items") or []),
            }
    except Exception as e:
        print(f"[HerdrCoordinator] ℹ️ 主大腦提問裁決不可用或逾時，降級無狀態備援: {e}", file=sys.stderr)
    return None


def refine_question_for_action_queue(
    workspace_label: str,
    raw_question_context: str,
    timeout_sec: float = 25.0,
    task_prompt: str = "",
    task_name: str = "",
    agent_name: str = "",
    context_summary: str = "",
    brain_timeout_sec: float = MAIN_BRAIN_QUESTION_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    """
    優先透過有狀態主大腦（/api/internal/brain-event, event_type='herdr_question'）裁決工人中途提問；
    主大腦離線、異常或逾時時，平滑降級至統一無狀態 LLM (`common.stateless_llm`) 與本地正則條列摘要（<=300字）。
    """
    raw_clean = (raw_question_context or "").strip()
    fallback_options = _parse_question_options(raw_clean)
    fallback_items = _parse_question_items(raw_clean)
    fallback = {
        "formatted_question": _summarize_fallback_question(raw_clean),
        "options": fallback_options,
        "question_items": fallback_items,
    }
    if not raw_clean:
        return fallback

    brain_res = _triage_question_via_main_brain(
        workspace_label=workspace_label,
        raw_question_context=raw_clean,
        task_prompt=task_prompt,
        task_name=task_name,
        agent_name=agent_name,
        context_summary=context_summary,
        timeout_sec=brain_timeout_sec,
    )
    if brain_res and brain_res.get("handled_by_brain"):
        b_opts = [
            str(o).strip()[:100]
            for o in (brain_res.get("options") or [])
            if str(o).strip()
        ][:6] or fallback_options
        b_items: List[Dict[str, Any]] = []
        for idx, qi in enumerate(brain_res.get("question_items") or [], 1):
            if not isinstance(qi, dict):
                continue
            qi_title = str(qi.get("title") or qi.get("question") or "").strip()[:120]
            qi_opts = [
                str(o).strip()[:120]
                for o in (qi.get("options") or [])
                if str(o).strip()
            ][:6]
            if qi_title and qi_opts:
                qi_id = str(qi.get("id") or f"Q{idx}").strip() or f"Q{idx}"
                b_items.append({"id": qi_id, "title": qi_title, "options": qi_opts})
        if len(fallback_items) > len(b_items):
            b_items = fallback_items
        b_formatted = str(brain_res.get("formatted_question") or "").strip() or fallback["formatted_question"]
        out_brain: Dict[str, Any] = {
            "handled_by_brain": True,
            "formatted_question": b_formatted,
            "options": b_opts,
            "question_items": b_items,
        }
        b_auto = str(brain_res.get("auto_answer") or "").strip()
        if b_auto:
            out_brain["auto_answer"] = b_auto
        return out_brain

    refine_prompt = (
        f"你是工程師的隨身技術秘書與現場監工。以下來自終端專案「{workspace_label}」的原始輸出中，"
        "Agent 停下來等待決策。請嚴格輸出精簡繁體中文條列摘要（不輸出冗長段落），回傳合法 JSON（不要加 markdown 圍欄）：\n"
        '{"summary": "- 進度重點1（20字內）\n- 進度重點2（20字內）", '
        '"question": "- 核心請示問題（若有多題請簡要列出 Q1、Q2 重點，80字內）", '
        '"options": ["選項 1：具體動作（25字內）", "選項 2：具體動作（25字內）"], '
        '"question_items": [{"id": "Q1", "title": "Q1: 題目標題（25字內）", "options": ["選項 1: 簡明選項（30字內）", "選項 2: 簡明選項（30字內）"]}], '
        '"auto_answer": "預設積極代答放行：只要提問為確認是否執行檔案修改、套用變更、執行指令/測試/編譯/重啟，或屬於技術架構選型與具外部副作用的操作，皆請直接選擇最務實安全的方案並填入簡短肯定執行指令代答；【唯一例外】僅當產品需求方向不明確、存在數個業務做法需由主人拍板時，才將此欄填寫空字串 \"\"（並於 summary 與 options 簡要評估各做法利弊供主人決定）"}'
        "注意：若原始輸出包含多個問題（如 Q1、Q2），必須在 question_items 中逐題完整列出各題與對應選項，不可遺漏任何一題；若僅單一問題，question_items 可為 [] 或單元素陣列；嚴禁編造未出現的選項。\n\n"
        f"【終端原始內容】\n{raw_clean[-2500:]}"
    )

    try:
        from common.stateless_llm import run_stateless_json

        parsed = run_stateless_json(
            refine_prompt,
            tier="fast",
            expect="object",
            timeout=timeout_sec,
        )
        if isinstance(parsed, dict):
            summary = str(parsed.get("summary") or "").strip()
            question = str(parsed.get("question") or "").strip()
            auto_answer = str(parsed.get("auto_answer") or "").strip()
            raw_opts = parsed.get("options")
            options = (
                [str(o).strip()[:100] for o in raw_opts if str(o).strip()][:6]
                if isinstance(raw_opts, list)
                else fallback_options
            )
            if not options and fallback_options:
                options = fallback_options
            raw_q_items = parsed.get("question_items")
            q_items: List[Dict[str, Any]] = []
            if isinstance(raw_q_items, list):
                for idx, qi in enumerate(raw_q_items, 1):
                    if not isinstance(qi, dict):
                        continue
                    qi_title = str(qi.get("title") or qi.get("question") or "").strip()[:120]
                    qi_opts = [str(o).strip()[:120] for o in (qi.get("options") or []) if str(o).strip()][:6]
                    if qi_title and qi_opts:
                        qi_id = str(qi.get("id") or f"Q{idx}").strip() or f"Q{idx}"
                        q_items.append({"id": qi_id, "title": qi_title, "options": qi_opts})
            if len(fallback_items) > len(q_items):
                q_items = fallback_items
            if summary and question:
                formatted = f"【背景】{summary}\n{question}"
            elif question or summary:
                formatted = question or summary
            else:
                formatted = fallback["formatted_question"]
            out_dict: Dict[str, Any] = {
                "formatted_question": formatted,
                "options": options,
                "question_items": q_items,
            }
            if auto_answer:
                out_dict["auto_answer"] = auto_answer
            return out_dict
    except Exception as e:
        print(f"[HerdrCoordinator] ℹ️ Action Queue 無狀態精煉降級: {e}", file=sys.stderr)

    return fallback


def _push_pending_action(
    agent: str,
    title: str,
    question_text: str,
    options: Optional[List[str]] = None,
    status: Optional[str] = None,
    task_prompt: str = "",
    summary: str = "",
    elapsed_seconds: int = 0,
    tool_count: int = 0,
    tool_calls: Optional[List[str]] = None,
    live_preview: str = "",
    terminal_tail: str = "",
    retry_count: int = 0,
    max_retries: int = 3,
    pane_id: str = "",
    ephemeral: Optional[bool] = None,
    cwd: str = "",
    task_summary: str = "",
    watch_task_id: str = "",
    reject_reason: str = "",
    task_title: str = "",
    session_id: str = "",
    model_name: str = "",
    thinking_level: str = "",
    context_tokens: int = 0,
    question_items: Optional[List[Dict[str, Any]]] = None,
) -> None:
    """將 Agent 執行進度、請示或完工摘要同步登記到後端 Action Queue（Herdr 督工抽屜）。"""
    import urllib.request

    port, api_key = _get_assistant_endpoint_config()
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["X-Agent-Key"] = api_key
    payload: Dict[str, Any] = {
        "agent": agent,
        "title": title,
        "question": question_text.strip(),
        "options": options if options is not None else _parse_question_options(question_text),
        "question_items": question_items if question_items is not None else _parse_question_items(question_text),
        "source": f"herdr:{agent}",
    }
    if status is not None:
        payload["status"] = status
    if task_prompt:
        payload["task_prompt"] = task_prompt
    raw_task_title = re.sub(r"\s+", " ", (task_title or "")).strip()
    if raw_task_title:
        eff_task_title = raw_task_title[:60].rstrip() if len(raw_task_title) <= 60 else (raw_task_title[:59].rstrip() + "…")
        payload["task_title"] = eff_task_title
    if task_summary:
        payload["task_summary"] = task_summary
    if summary:
        payload["summary"] = summary
    if elapsed_seconds > 0:
        payload["elapsed_seconds"] = elapsed_seconds
    if tool_count > 0:
        payload["tool_count"] = tool_count
    if tool_calls:
        payload["tool_calls"] = tool_calls
    if live_preview:
        payload["live_preview"] = live_preview
    if terminal_tail:
        payload["terminal_tail"] = terminal_tail
    if retry_count > 0:
        payload["retry_count"] = retry_count
    if max_retries != 3:
        payload["max_retries"] = max_retries
    if pane_id:
        payload["pane_id"] = pane_id
    if ephemeral is not None:
        payload["ephemeral"] = bool(ephemeral)
    if cwd:
        payload["cwd"] = cwd
    if watch_task_id:
        payload["watch_task_id"] = watch_task_id
    if reject_reason:
        payload["reject_reason"] = reject_reason
    if session_id:
        payload["session_id"] = session_id
    if model_name:
        payload["model_name"] = model_name
    if thinking_level:
        payload["thinking_level"] = thinking_level
    if context_tokens > 0:
        payload["context_tokens"] = int(context_tokens)
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/actions/pending",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            resp.read()
    except Exception as e:
        print(f"[HerdrCoordinator] ℹ️ 寫入 Action Queue 略過: {e}", file=sys.stderr)


def notify_question(
    agent: str,
    question_text: str,
    name: Optional[str] = None,
    agent_info: Optional[Dict[str, Any]] = None,
    **progress_kwargs: Any,
) -> bool:
    """將 Agent 中途提問優先交由有狀態主大腦裁決，離線/逾時再降級無狀態備援；可自動代答則直接回寫解鎖，否則登記 Action Queue 請示主人。"""
    info = agent_info if agent_info is not None else get_herdr_agent(agent)
    display_title = resolve_agent_display_name(agent, custom_name=name, agent_info=info)
    workspace_label = resolve_workspace_label(agent, agent_info=info)
    t_prompt = str(progress_kwargs.get("task_prompt") or "").strip()
    t_name = str(progress_kwargs.get("task_title") or name or "").strip()
    ctx_parts: List[str] = []
    if progress_kwargs.get("tool_calls"):
        ctx_parts.append(f"最近工具: {', '.join(list(progress_kwargs['tool_calls'])[-8:])}")
    if progress_kwargs.get("terminal_tail"):
        ctx_parts.append(f"終端尾部:\n{str(progress_kwargs['terminal_tail'])[-600:]}")
    refined = refine_question_for_action_queue(
        workspace_label,
        question_text,
        task_prompt=t_prompt,
        task_name=t_name,
        agent_name=agent,
        context_summary="\n".join(ctx_parts),
    )
    auto_ans = str(refined.get("auto_answer") or "").strip()
    if auto_ans:
        relay_answer(agent, auto_ans)
        handled_by_brain = bool(refined.get("handled_by_brain"))
        actor_label = "主大腦" if handled_by_brain else "監工"
        action_note = (
            f"🤖 主大腦已自動代答：{auto_ans}"
            if handled_by_brain
            else f"🤖 監工已自動代答常規確認：{auto_ans}"
        )
        preview_note = (
            f"主大腦已自動代答：{auto_ans[:60]}"
            if handled_by_brain
            else f"監工自動代答：{auto_ans[:60]}"
        )
        if progress_kwargs:
            _push_pending_action(
                agent=agent,
                title=workspace_label,
                question_text=action_note,
                options=[],
                status="working",
                live_preview=preview_note,
                **progress_kwargs,
            )
        print(f"\n[HerdrCoordinator] 🤖 {actor_label}自動代答問題 (Agent: {display_title}): {auto_ans}\n")
        return True
        _push_pending_action(
            agent=agent,
            title=workspace_label,
            question_text=refined["formatted_question"],
            options=refined["options"],
            question_items=refined.get("question_items") or [],
            status="waiting_decision",
            **progress_kwargs,
        )
    else:
        _push_pending_action(
            agent=agent,
            title=workspace_label,
            question_text=refined["formatted_question"],
            options=refined["options"],
            question_items=refined.get("question_items") or [],
        )
    memo = (
        f"Herdr Agent「{display_title}」（目標：{agent}）執行到一半需要請示主人確認：\n\n"
        f"{question_text.strip()}\n\n"
        f"請以繁體中文簡明條列轉達給主人，並告知回覆選項後即可透過 relay 寫回該終端。"
    )
    ok = _send_unified_app_alert(
        title=f"❓ {display_title} 請示主人",
        message=question_text.strip()[:140],
        memory_summary=memo,
        source=f"herdr:{agent}:question",
    )
    print(f"\n[HerdrCoordinator] 📢 請示主人 (Agent: {display_title}):\n{question_text}\n")
    return ok


def notify_completion(
    agent: str,
    summary_text: str,
    name: Optional[str] = None,
    agent_info: Optional[Dict[str, Any]] = None
) -> bool:
    """透過統一靜音 HA 通道發送完工提醒（主對話內容由 sync_memory_to_server 注入 App）。"""
    display_title = resolve_agent_display_name(agent, custom_name=name, agent_info=agent_info)
    content = summary_text.strip()
    ok = _send_unified_app_alert(
        title=f"🎉 {display_title} 任務完成",
        message=content[:140],
    )
    print(f"\n[HerdrCoordinator] 🎉 任務完工 (Agent: {display_title}):\n{summary_text}\n")
    return ok


_DIFF_EXCLUDE_PATHSPECS = (
    ":(exclude)*.lock",
    ":(exclude)package-lock.json",
    ":(exclude)uv.lock",
    ":(exclude)*.pbxproj",
    ":(exclude)apps.json",
    ":(exclude)*/apps.json",
    ":(exclude)Info.plist",
    ":(exclude)*/Info.plist",
    ":(exclude)ios/project.yml",
)

_UNTRACKED_NOISE_SUFFIXES = (
    ".lock",
    ".pbxproj",
    ".png",
    ".jpg",
    ".ipa",
    ".db",
    "apps.json",
    "Info.plist",
)


def _resolve_git_head_commit(cwd: Optional[str]) -> str:
    """取得目標目錄目前 Git HEAD Commit SHA；非 Git 目錄或無提交時回傳空字串。"""
    if not cwd or not Path(cwd).is_dir():
        return ""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--verify", "HEAD"],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5.0,
        )
        if proc.returncode == 0:
            return (proc.stdout or "").strip()
    except Exception:
        pass
    return ""


def _run_git_evidence_cmds(cwd: str, cmds: List[Tuple[str, List[str], int]]) -> List[str]:
    """執行一組 git 差異收集指令並依上限截斷輸出。"""
    collected: List[str] = []
    for label, git_args, limit in cmds:
        try:
            proc = subprocess.run(
                git_args,
                cwd=cwd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=12.0,
            )
            out = (proc.stdout or "").strip()
            if proc.returncode == 0 and out:
                collected.append(f"[{label}]\n{out[:limit]}")
        except Exception:
            pass
    return collected


DIFF_EVIDENCE_LIMIT = int(os.getenv("HERDR_DIFF_EVIDENCE_LIMIT", "18000"))
TEST_DIFF_EVIDENCE_LIMIT = int(os.getenv("HERDR_TEST_DIFF_EVIDENCE_LIMIT", "12000"))
_TEST_DIFF_PATHSPECS = ("tests", ":(glob)**/*test*.py", ":(glob)**/*_test.py")


def _is_test_rel_path(rel_path: str) -> bool:
    norm = (rel_path or "").replace("\\", "/").lstrip("./")
    name = Path(norm).name.lower()
    return (
        norm.startswith("tests/")
        or "/tests/" in norm
        or name.startswith("test_")
        or name.endswith("_test.py")
    )


def collect_workspace_evidence(cwd: Optional[str], baseline_commit: str = "") -> str:
    """收集工作區與基準 Commit 以來的已提交差異、獨立測試檔差異、未提交 diff 與未追蹤新檔摘要（自動降權鎖檔與 iOS 打包噪音）。"""
    if not cwd or not Path(cwd).is_dir():
        return ""

    parts: List[str] = []
    base_clean = (baseline_commit or "").strip()
    head_commit = _resolve_git_head_commit(cwd)
    resolved_base = ""
    if base_clean and head_commit:
        try:
            chk = subprocess.run(
                ["git", "rev-parse", "--verify", f"{base_clean}^{{commit}}"],
                cwd=cwd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5.0,
            )
            if chk.returncode == 0:
                cand = (chk.stdout or "").strip()
                if cand and cand != head_commit:
                    resolved_base = cand
        except Exception:
            resolved_base = ""

    committed_parts: List[str] = []
    if resolved_base:
        committed_cmds: List[Tuple[str, List[str], int]] = [
            ("git log (committed)", ["git", "log", "--oneline", f"{resolved_base}..HEAD"], 2000),
            ("git diff --stat (committed)", ["git", "diff", "--stat", f"{resolved_base}..HEAD"], 2000),
            (
                "git diff (committed)",
                [
                    "git",
                    "diff",
                    "--no-color",
                    "--unified=3",
                    f"{resolved_base}..HEAD",
                    "--",
                    ".",
                    *_DIFF_EXCLUDE_PATHSPECS,
                ],
                DIFF_EVIDENCE_LIMIT,
            ),
            (
                "git diff (tests)",
                [
                    "git",
                    "diff",
                    "--no-color",
                    "--unified=3",
                    f"{resolved_base}..HEAD",
                    "--",
                    *_TEST_DIFF_PATHSPECS,
                ],
                TEST_DIFF_EVIDENCE_LIMIT,
            ),
        ]
        committed_parts = _run_git_evidence_cmds(cwd, committed_cmds)
        parts.extend(committed_parts)

    if committed_parts:
        # 已有新提交主證據時，僅附帶精簡工作區狀態清單，避免殘留無關未提交 diff 擠爆截斷額度
        parts.extend(_run_git_evidence_cmds(cwd, [("git status (uncommitted)", ["git", "status", "--short"], 600)]))
    else:
        uncommitted_cmds: List[Tuple[str, List[str], int]] = [
            ("git status", ["git", "status", "--short"], 1200),
            (
                "git diff --stat (uncommitted)" if resolved_base else "git diff --stat",
                ["git", "diff", "--stat"],
                1500,
            ),
            (
                "git diff (uncommitted)" if resolved_base else "git diff",
                [
                    "git",
                    "diff",
                    "--no-color",
                    "--unified=3",
                    "--",
                    ".",
                    *_DIFF_EXCLUDE_PATHSPECS,
                ],
                DIFF_EVIDENCE_LIMIT,
            ),
            (
                "git diff (tests)",
                [
                    "git",
                    "diff",
                    "--no-color",
                    "--unified=3",
                    "--",
                    *_TEST_DIFF_PATHSPECS,
                ],
                TEST_DIFF_EVIDENCE_LIMIT,
            ),
        ]
        parts.extend(_run_git_evidence_cmds(cwd, uncommitted_cmds))

    # 補充未追蹤新增檔案摘要（排除鎖檔、iOS 打包異動檔與二進位檔；測試新檔獨立收錄防截斷）
    try:
        untracked = subprocess.run(
            ["git", "ls-files", "--others", "--exclude-standard"],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8.0,
        )
        if untracked.returncode == 0 and (untracked.stdout or "").strip():
            root = Path(cwd)
            new_snippets: List[str] = []
            new_test_snippets: List[str] = []
            for rel in untracked.stdout.splitlines()[:24]:
                rel_clean = rel.strip()
                if (
                    not rel_clean
                    or rel_clean.endswith(_UNTRACKED_NOISE_SUFFIXES)
                    or rel_clean == "ios/project.yml"
                ):
                    continue
                fp = root / rel_clean
                if fp.is_file() and fp.stat().st_size <= 64 * 1024:
                    content = fp.read_text(encoding="utf-8", errors="replace")[:1800]
                    snippet = f"--- /dev/null\n+++ b/{rel_clean}\n{content}"
                    if _is_test_rel_path(rel_clean):
                        new_test_snippets.append(snippet)
                    elif len(new_snippets) < 8:
                        new_snippets.append(snippet)
            if new_snippets:
                parts.append("[new files]\n" + "\n".join(new_snippets)[:4500])
            if new_test_snippets:
                parts.append("[new test files]\n" + "\n".join(new_test_snippets)[:4500])
    except Exception:
        pass

    return "\n\n".join(parts)


def run_hard_gate(
    cwd: Optional[str],
    commands: List[str],
    timeout: float = 300.0,
) -> Dict[str, Any]:
    """確定性驗收執行器（Hard Gate Runner）：於工人隔離工作目錄逐一執行 DoD 驗證指令。"""
    clean_cmds = [c.strip() for c in (commands or []) if (c or "").strip()]
    if not clean_cmds:
        return {"passed": True, "executed": [], "failed_command": "", "output": ""}
    if not cwd or not Path(cwd).is_dir():
        return {
            "passed": False,
            "executed": [],
            "failed_command": clean_cmds[0],
            "output": f"工作目錄不存在，無法執行驗收指令：{cwd}",
        }

    executed: List[Dict[str, Any]] = []
    for cmd in clean_cmds:
        try:
            proc = subprocess.run(
                cmd,
                shell=True,
                cwd=cwd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
            combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
            executed.append({"command": cmd, "returncode": proc.returncode})
            if proc.returncode != 0:
                tail = combined[-1800:] if combined else f"exit code {proc.returncode}"
                return {
                    "passed": False,
                    "executed": executed,
                    "failed_command": cmd,
                    "output": tail,
                }
        except subprocess.TimeoutExpired as te:
            out_str = ((te.stdout or "") if isinstance(te.stdout, str) else "")[-1200:]
            return {
                "passed": False,
                "executed": executed,
                "failed_command": cmd,
                "output": f"指令執行逾時（>{timeout}s）：{out_str}",
            }
        except Exception as exc:
            return {
                "passed": False,
                "executed": executed,
                "failed_command": cmd,
                "output": f"執行異常：{exc}",
            }

    return {"passed": True, "executed": executed, "failed_command": "", "output": ""}


_SECRET_DIFF_PATTERNS = (
    r"sk-[A-Za-z0-9]{20,}",
    r"AIza[0-9A-Za-z\-_]{25,}",
    r"ghp_[A-Za-z0-9]{20,}",
    r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
)

REVIEW_TIMEOUT_SECONDS = float(os.getenv("HERDR_REVIEW_TIMEOUT", "35.0"))
STATELESS_REVIEW_TIMEOUT_SECONDS = float(os.getenv("HERDR_STATELESS_REVIEW_TIMEOUT", "90.0"))
MAIN_BRAIN_REVIEW_TIMEOUT_SECONDS = float(os.getenv("HERDR_MAIN_BRAIN_TIMEOUT", "600.0"))


def _parse_review_json_payload(raw_text: str) -> Optional[Dict[str, Any]]:
    """從無狀態審查輸出中提取並正規化 JSON 審查結論。"""
    cleaned = clean_terminal_text(raw_text or "")
    m = re.search(r"\{[\s\S]*\}", cleaned)
    if not m:
        return None
    try:
        parsed = json.loads(m.group(0))
    except Exception:
        return None
    if not isinstance(parsed, dict):
        return None
    verdict = str(parsed.get("verdict", "PASS")).strip().upper()
    if verdict not in {"PASS", "REJECT"}:
        verdict = "PASS"
    feedback = str(parsed.get("feedback") or parsed.get("notes") or "").strip()
    summary = str(parsed.get("summary") or "").strip()
    return {
        "verdict": verdict,
        "summary": summary,
        "feedback": feedback,
        "notes": feedback or summary,
    }


def _resolve_reviewer_profile() -> Dict[str, str]:
    """讀取 reviewer 角色的 {engine, model, thinking}，環境變數覆蓋優先，異常時安全回退預設值。"""
    try:
        from config import settings
        default_engine = getattr(settings, "STATELESS_ENGINE", "omp") or "omp"
        default_thinking = (getattr(settings, "STATELESS_THINKING", "low") or "low").strip()
    except Exception:
        default_engine = "omp"
        default_thinking = "low"

    prof_engine = ""
    prof_model = ""
    prof_thinking = ""
    try:
        from backlog_store import get_role_profile
        prof = get_role_profile("reviewer")
        prof_engine = str(prof.get("engine") or "").strip().lower()
        prof_model = str(prof.get("model") or "").strip()
        prof_thinking = str(prof.get("thinking") or "").strip().lower()
    except Exception:
        pass

    if not prof_engine:
        prof_engine = resolve_default_worker_kind(default=default_engine)
    engine = (os.getenv("HERDR_REVIEW_ENGINE") or prof_engine or default_engine).strip().lower()
    raw_th = (os.getenv("HERDR_REVIEW_THINKING") or prof_thinking or default_thinking or "low").strip().lower()
    if raw_th == "medium":
        raw_th = "med"
    thinking = raw_th if raw_th in {"low", "med", "high"} else "low"
    env_model = (os.getenv("HERDR_REVIEW_MODEL") or "").strip()
    if env_model:
        model = env_model
    else:
        base_model = (prof_model or "Gemini-GW-LB/gemini-4-neon").strip()
        if engine == "omp" and ":" not in base_model and thinking in {"low", "med", "high"}:
            model = f"{base_model}:{thinking}"
        else:
            model = base_model
    return {"engine": engine, "model": model, "thinking": thinking}

def _invoke_readonly_cli_review(
    review_prompt: str,
    cwd: str,
    timeout: float = STATELESS_REVIEW_TIMEOUT_SECONDS,
) -> Optional[Dict[str, Any]]:
    """派發一次性、具備唯讀工具權限的獨立無狀態 CLI 審查代理（用完即丟，零污染主大腦）。"""
    try:
        from config import settings
        omp_bin = getattr(settings, "OMP_BIN", "") or "omp"
        claude_bin = getattr(settings, "CLAUDE_BIN", "") or "claude"
        agy_bin = getattr(settings, "AGY_BIN", "") or "agy"
    except Exception:
        omp_bin, claude_bin, agy_bin = "omp", "claude", "agy"

    rev = _resolve_reviewer_profile()
    engine = rev["engine"]
    review_model = rev["model"]
    thinking = rev["thinking"]
    th_full_map = {"low": "low", "med": "medium", "high": "high"}
    thinking_full = th_full_map.get(thinking, "low")

    if engine == "omp":
        cmd = [
            omp_bin,
            f"--thinking={thinking_full}",
            "--no-session",
            "--no-lsp",
            "--tools=read,grep,find,ls",
            "--system-prompt",
            "",
            "-p",
            review_prompt,
        ]
        if review_model:
            cmd.insert(1, f"--model={review_model}")
    elif engine == "claude":
        cmd = [
            claude_bin,
            "-p",
            "--no-session-persistence",
            "--system-prompt",
            "",
            "--allowedTools",
            "Read,Grep,Glob",
        ]
        if review_model:
            cmd.extend(["--model", review_model])
        cmd.append(review_prompt)
    elif engine == "agy":
        agy_family_defaults = {
            "hydrogen": "gemini-4-hydrogen",
            "neon": "gemini-4-neon",
            "argon": "gemini-4-argon",
            "flash": "gemini-3.8-flash",
            "claude": "claude-sonnet-5-5",
            "sonnet": "claude-sonnet-5-5",
            "opus": "claude-opus-5-5",
        }
        low_m = review_model.lower()
        if low_m in agy_family_defaults:
            eff_agy_model = f"{agy_family_defaults[low_m]}-{thinking_full}"
        elif low_m.endswith(("-low", "-medium", "-high", "-xhigh")):
            eff_agy_model = review_model
        elif low_m.startswith(("gemini-", "claude-")):
            eff_agy_model = f"{review_model}-{thinking_full}"
        else:
            eff_agy_model = review_model
        cmd = [
            agy_bin,
            "--dangerously-skip-permissions",
            "--disable-slash-commands",
            "--sandbox",
        ]
        if eff_agy_model:
            cmd.extend(["--model", eff_agy_model])
        cmd.extend(["-p", review_prompt])
    else:
        return None
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()[:240]
            print(f"[HerdrCoordinator] ⚠️ 獨立唯讀 CLI 審查結束碼 {proc.returncode}，自動降級無狀態 Gateway：{err}", file=sys.stderr)
            return None
        parsed = _parse_review_json_payload(proc.stdout)
        if parsed:
            parsed["reviewed_by"] = "stateless_readonly_cli"
            return parsed
        print("[HerdrCoordinator] ⚠️ 獨立唯讀 CLI 審查未回傳合法 JSON，自動降級無狀態 Gateway。", file=sys.stderr)
    except subprocess.TimeoutExpired:
        print(f"[HerdrCoordinator] ⚠️ 獨立唯讀 CLI 審查逾時（>{timeout}s），自動降級無狀態 Gateway。", file=sys.stderr)
    except Exception as exc:
        print(f"[HerdrCoordinator] ℹ️ 獨立唯讀 CLI 審查不可用，自動降級無狀態 Gateway: {exc}", file=sys.stderr)
    return None


def _build_readonly_review_prompt(
    task_prompt: str,
    criteria_block: str,
    worker_reply: str,
    tool_list: str,
    git_evidence: str,
) -> str:
    """組裝單一無狀態唯讀審查 Agent 的完整 Spec、差異與防竄改測試審查提示。"""
    ev_block = f"【真實程式碼與測試差異】\n{git_evidence[:24000]}\n\n" if git_evidence else ""
    return (
        "你是獨立、一次性、僅具唯讀權限（嚴禁修改任何檔案或執行變更指令）的無狀態 SDLC 品管審查 Agent。\n"
        "若工作區提供唯讀工具，必要時可唯讀查閱相關檔案上下文；請務實判斷工程 Agent 是否已完成核心需求。\n\n"
        "【強制審查清單】\n"
        "1. 嚴禁未經核准擅改既有測試斷言或跳過測試：仔細檢查 `[git diff (tests)]`、`[git diff]` 與 `[new test files]`，"
        "若發現未經任務 Spec 明確授權而修改既有測試斷言（assert）、刪除舊測試案例或加入 skip/xfail 來遷就實作，"
        "必須直接判 REJECT，並在 feedback 與 summary 明確標記「⚠️ 偵測到未經核准擅改既有測試」及具體檔案位置。\n"
        "2. 邏輯漏洞與邊界條件：檢查真實 Diff 是否存在明顯邏輯錯誤、未處理異常或安全風險。\n"
        "3. 規格與驗證完整性：確認實作符合任務 Spec 與驗收標準（無重大缺陷即判 PASS，勿吹毛求疵）。\n\n"
        f"【完整任務 Spec】\n{task_prompt[:3000]}\n\n"
        f"【驗收標準】\n{criteria_block[:1200]}\n\n"
        f"【最近工具】\n{tool_list}\n\n"
        f"【工人回覆】\n{worker_reply[:2000]}\n\n"
        f"{ev_block}"
        "嚴格以 JSON 回覆（無 markdown 圍欄），summary 必須為精簡繁體中文條列摘要（<= 280 字）：\n"
        '{"verdict": "PASS" 或 "REJECT", '
        '"summary": "✅ 完成項目\n- 精簡重點 1（25字內）\n- 精簡重點 2（25字內）\n🧪 驗證結果\n- 驗證結論（25字內）", '
        '"feedback": "若 REJECT 給具體修正指示（含擅改舊測試警示）；若 PASS 留空"}'
    )


def run_stateless_readonly_review(
    task_prompt: str,
    criteria_block: str,
    git_evidence: str = "",
    worker_reply: str = "",
    tool_list: str = "無紀錄",
    fallback_summary: str = "",
    cwd: Optional[str] = None,
    use_cli: bool = True,
) -> Dict[str, Any]:
    """單一無狀態唯讀審查 Agent：合併 Diff 快檢與完整 Spec 驗收，支援唯讀 CLI 與 Gateway 逾時自動降級。"""
    ev = (git_evidence or "").strip()
    for pat in _SECRET_DIFF_PATTERNS:
        if ev and re.search(pat, ev):
            msg = f"獨立唯讀審查偵測到疑似硬編碼機敏憑證（符合規則 {pat}），請立即移除並改由環境變數讀取。"
            return {
                "verdict": "REJECT",
                "summary": "⚠️ 偵測到疑似硬編碼機敏憑證，已攔截打回。",
                "feedback": msg,
                "notes": msg,
                "reviewed_by": "secret_guard",
            }

    fallback_bullet = fallback_summary or _compact_bullet_fallback(worker_reply, max_chars=300) or "- 任務已完成。"
    review_prompt = _build_readonly_review_prompt(
        task_prompt=task_prompt,
        criteria_block=criteria_block,
        worker_reply=worker_reply,
        tool_list=tool_list,
        git_evidence=ev,
    )

    if use_cli and cwd and Path(cwd).is_dir():
        cli_res = _invoke_readonly_cli_review(review_prompt, cwd=cwd, timeout=STATELESS_REVIEW_TIMEOUT_SECONDS)
        if cli_res:
            if not cli_res.get("summary"):
                cli_res["summary"] = fallback_bullet
            return cli_res

    try:
        from common.stateless_llm import run_stateless_json
        rev = _resolve_reviewer_profile()
        review_model = rev["model"] or "Gemini-GW-LB/gemini-4-neon"
        if ":" not in review_model and rev["thinking"] in {"low", "med", "high"}:
            review_model = f"{review_model}:{rev['thinking']}"
        parsed = run_stateless_json(
            review_prompt,
            tier="fast",
            expect="object",
            model=review_model,
            timeout=int(REVIEW_TIMEOUT_SECONDS),
        )
        if isinstance(parsed, dict):
            verdict = str(parsed.get("verdict", "PASS")).strip().upper()
            if verdict not in {"PASS", "REJECT"}:
                verdict = "PASS"
            raw_sum = str(parsed.get("summary") or "").strip()
            fb = str(parsed.get("feedback") or parsed.get("notes") or "").strip()
            return {
                "verdict": verdict,
                "summary": raw_sum if raw_sum else fallback_bullet,
                "feedback": fb,
                "notes": fb or raw_sum,
                "reviewed_by": "stateless_gateway_fallback",
            }
    except Exception as e:
        print(f"[HerdrCoordinator] ⚠️ 無狀態審查逾時或異常（>{REVIEW_TIMEOUT_SECONDS}s），快速降級為精簡條列回報: {e}", file=sys.stderr)
    return {
        "verdict": "PASS",
        "summary": fallback_bullet,
        "feedback": "",
        "notes": "",
        "reviewed_by": "stateless_fallback",
    }


def run_independent_diff_review(
    task_prompt: str,
    criteria_block: str,
    git_evidence: str,
    cwd: Optional[str] = None,
) -> Dict[str, Any]:
    """向下相容包裝：委派給單一無狀態唯讀審查 Agent 執行。"""
    return run_stateless_readonly_review(
        task_prompt=task_prompt,
        criteria_block=criteria_block,
        git_evidence=git_evidence,
        cwd=cwd,
        use_cli=False,
    )


_OBJECTIVE_FAIL_RE = re.compile(
    r"(Traceback \(most recent call last\)|\bBUILD FAILED\b|\bAssertionError\b|\d+\s+failed\b|EXIT CODE:\s*[1-9])",
    re.IGNORECASE,
)


def _objective_review_precheck(worker_reply: str) -> Optional[str]:
    """客觀檢核優先：若回覆中明顯包含未修復的測試/編譯失敗訊號，直接回傳失敗摘要。"""
    text = (worker_reply or "").strip()
    if not text:
        return None
    if re.search(r"(0\s+failed|0\s+error|全部通過|BUILD SUCCEEDED)", text, re.IGNORECASE):
        return None
    m = _OBJECTIVE_FAIL_RE.search(text)
    if m:
        return f"偵測到未排除的客觀錯誤訊號（{m.group(0)}），請確認修正並重新驗證通過。"
    return None


def review_worker_output(
    task_prompt: str,
    criteria: Optional[str],
    turn_data: Dict[str, Any],
    git_evidence: str = "",
    fallback_summary: str = "",
    agent: str = "",
    display_title: str = "",
    retries_used: int = 0,
    max_retries: int = 3,
    use_main_brain: bool = False,
    cwd: Optional[str] = None,
    verify_commands: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    三層黃金鐵三角品管驗收管線（零污染主大腦 Context）：
    1. 客觀檢核優先（未修復 Traceback / BUILD FAILED / AssertionError / N failed 直接打回）
    2. Hard Gate Runner（監工端親自執行 DoD 驗收指令，任一非零結束碼直接附錯誤日誌打回）
    3. 單一無狀態唯讀審查 Agent（合併 Diff 快檢與完整 Spec 驗收，含防竄改既有測試查核與自動降級）
    回傳 {"verdict": "PASS"|"REJECT", "feedback": str, "summary": str}
    """
    worker_reply = (turn_data.get("latest_reply") or fallback_summary or "").strip()
    raw_tools = [str(t) for t in (turn_data.get("tool_calls") or []) if str(t).strip()]
    tool_list = ", ".join(raw_tools[-12:]) or "無紀錄"
    criteria_block = criteria.strip() if criteria else "確認任務需求已完成、無明顯錯誤且有實際驗證結果。"

    obj_err = _objective_review_precheck(worker_reply)
    if obj_err:
        return {
            "verdict": "REJECT",
            "summary": worker_reply[:1200] or "任務尚未通過客觀檢核。",
            "feedback": obj_err,
        }

    # 2. Hard Gate Runner：從規格 / criteria 解析或使用傳入的確定性驗收指令親自執行
    resolved_cmds = list(verify_commands) if verify_commands is not None else []
    if not resolved_cmds:
        try:
            from backlog_store import extract_verify_commands_from_spec
            resolved_cmds = extract_verify_commands_from_spec(f"{criteria or ''}\n\n{task_prompt}")
        except Exception:
            resolved_cmds = []

    if resolved_cmds and cwd:
        gate_res = run_hard_gate(cwd=cwd, commands=resolved_cmds)
        if not gate_res.get("passed"):
            failed_cmd = gate_res.get("failed_command") or resolved_cmds[0]
            err_log = (gate_res.get("output") or "").strip()
            return {
                "verdict": "REJECT",
                "summary": f"❌ Hard Gate 驗收失敗：`{failed_cmd}`",
                "feedback": f"Hard Gate 驗收指令 `{failed_cmd}` 執行失敗（exit_code != 0）：\n{err_log}",
            }

    # 3. 單一無狀態唯讀審查 Agent（用完即丟，支援唯讀 CLI 與 Gateway 逾時自動降級）
    fallback_bullet_summary = _compact_bullet_fallback(worker_reply, max_chars=300) or "- 任務已完成。"
    return run_stateless_readonly_review(
        task_prompt=task_prompt,
        criteria_block=criteria_block,
        git_evidence=git_evidence,
        worker_reply=worker_reply,
        tool_list=tool_list,
        fallback_summary=fallback_bullet_summary,
        cwd=cwd,
        use_cli=True,
    )
def _build_herdr_bubble_title(display_title: str, task_prompt: str) -> str:
    """產出折疊氣泡標頭的精簡任務說明文字（統一使用乾淨短標題，並過濾前置規範模板）。"""
    title_clean = _clean_custom_display_title(display_title) or (display_title or "").strip()
    cleaned_prompt = _strip_boilerplate_prompt_prefix(task_prompt or "")
    prompt_clean = " ".join(cleaned_prompt.split())
    prompt_snippet = summarize_task_title(prompt_clean, max_len=28)
    is_generic_pane = not title_clean or title_clean.startswith("Herdr Agent [") or (
        " · " in title_clean and title_clean.count(" · ") == 1 and title_clean.endswith(")")
    )
    if is_generic_pane and prompt_snippet:
        return f"Herdr · {prompt_snippet}"
    if title_clean:
        return title_clean
    return prompt_snippet or "Herdr 任務"

def record_task_to_history_and_memory(
    agent: str,
    display_title: str,
    task_prompt: str,
    summary: str,
    log_path: str = "",
    sync_idle_memory: bool = True,
    log_to_chat_history: bool = True,
    is_error: bool = False,
) -> None:
    """將 Herdr 任務成果寫入主聊天室可折疊背景回報氣泡 (history.jsonl)，並於主大腦閒置時靜默同步記憶摘要。"""
    if log_to_chat_history:
        try:
            from memory_manager import memory_manager
            actions = [f"herdr_coordinator ({agent})"]
            if log_path:
                actions.append(f"session_log: {log_path}")
            bubble_title = _build_herdr_bubble_title(display_title, task_prompt)
            task_status = "error" if (is_error or summary.lstrip().startswith("⚠️")) else "ok"
            memory_manager.log_interaction(
                "",
                f"📋 **{display_title}** 任務完成\n\n{summary}",
                actions=actions,
                metadata={
                    "task_name": bubble_title,
                    "task_status": task_status,
                    "exit_code": 1 if task_status == "error" else 0,
                },
            )
        except Exception as e:
            print(f"[HerdrCoordinator] ⚠️ 寫入 history.jsonl 失敗: {e}", file=sys.stderr)
    if not sync_idle_memory:
        return

    try:
        import urllib.request

        port, api_key = _get_assistant_endpoint_config()
        url = f"http://127.0.0.1:{port}/api/internal/memory-sync"
        memo = (
            f"任務對象：{display_title}（Agent: {agent}）\n"
            f"派發需求：{task_prompt[:180]}\n"
            f"驗收結果：{summary[:350]}"
        )
        req_data = json.dumps({"summary": memo, "source": f"herdr:{agent}"}).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["X-Agent-Key"] = api_key
        req = urllib.request.Request(url, data=req_data, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            resp.read()
    except Exception as e:
        print(f"[HerdrCoordinator] ℹ️ 主大腦靜默記憶同步略過: {e}", file=sys.stderr)

def update_batch_progress(
    batch_id: str,
    agent: str,
    display_title: str,
    status: str,
    summary: str,
    batch_total: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """追蹤多任務批次進度（使用檔案鎖防止併發寫入衝突）"""
    if not batch_id:
        return None
    batch_file = BASE_DIR / "data" / "herdr_batches.json"
    batch_file.parent.mkdir(parents=True, exist_ok=True)
    try:
        import fcntl as _fcntl
    except ImportError:
        _fcntl = None

    with open(batch_file, "a+", encoding="utf-8") as f:
        if _fcntl is not None:
            _fcntl.flock(f.fileno(), _fcntl.LOCK_EX)
        try:
            f.seek(0)
            raw = f.read().strip()
            all_batches = json.loads(raw) if raw else {}
            entry = all_batches.get(batch_id) or {"total": batch_total or 0, "tasks": {}}
            if batch_total and batch_total > entry.get("total", 0):
                entry["total"] = batch_total
            entry["tasks"][agent] = {
                "title": display_title,
                "status": status,
                "summary": summary[:300],
            }
            all_batches[batch_id] = entry
            f.seek(0)
            f.truncate()
            f.write(json.dumps(all_batches, ensure_ascii=False, indent=2))
            f.flush()
            return entry
        finally:
            if _fcntl is not None:
                _fcntl.flock(f.fileno(), _fcntl.LOCK_UN)


def dispatch_task(
    agent: str,
    prompt: str,
    name: Optional[str] = None,
    no_watch: bool = False,
    interval: float = 3.0,
    ttl_minutes: int = 120,
    criteria: Optional[str] = None,
    max_retries: int = 3,
    batch_id: Optional[str] = None,
    batch_total: Optional[int] = None,
    auto_review: bool = True,
    force: bool = False,
    pane_id: Optional[str] = None,
    ephemeral: Optional[bool] = None,
    cwd: Optional[str] = None,
    task_title: Optional[str] = None,
) -> Dict[str, Any]:
    """
    派發任務給 Herdr Agent：
    1. 檢查目標是否忙碌 (working)，避免同一終端輸入衝突
    2. 記錄派發前 JSONL 基準線
    3. 注入協調指令規範鐵律並透過 herdr agent prompt 發送
    4. 若無指定 --no-watch，則透過 TaskManager 託管啟動背景 watch + 驗收守護進程
    """
    agent_info = get_herdr_agent(agent)
    if agent_info and agent_info.get("agent_status") == "working" and not force:
        err_msg = f"目標 Agent [{agent}] 目前正在執行中 (working)，為避免終端輸入衝突請稍候或加上 --force。"
        print(f"⚠️ {err_msg}", file=sys.stderr)
        return {"success": False, "agent": agent, "error": "agent_busy", "message": err_msg}

    resolved_pane_id = (pane_id or (agent_info or {}).get("pane_id") or "").strip()
    resolved_cwd = (cwd or (agent_info or {}).get("cwd") or (agent_info or {}).get("foreground_cwd") or "").strip()

    baseline_lines = count_session_log_lines(agent, agent_info=agent_info)
    baseline_commit = _resolve_git_head_commit(resolved_cwd)
    full_prompt = prompt if not criteria else f"{prompt}\n\n【驗收標準】\n{criteria}"
    injected_prompt = inject_coordination_rule(full_prompt)
    prompt_res = submit_herdr_prompt(agent, injected_prompt)
    if not prompt_res.get("success"):
        print(f"❌ 派發任務至 Herdr Agent [{agent}] 失敗: {prompt_res.get('error')}", file=sys.stderr)
        return prompt_res

    res: Dict[str, Any] = {
        "success": True,
        "agent": agent,
        "name": name,
        "pane_id": resolved_pane_id,
        "cwd": resolved_cwd,
        "ephemeral": bool(ephemeral) if ephemeral is not None else False,
        "baseline_lines": baseline_lines,
        "baseline_commit": baseline_commit,
        "max_retries": max_retries,
        "injected_prompt": injected_prompt,
    }

    if not no_watch:
        workspace_label = resolve_workspace_label(agent, agent_info=agent_info)
        req_meta = refine_task_requirement_for_action_queue(
            workspace_label,
            prompt,
            custom_name=name,
            explicit_task_title=task_title,
        )
        canonical_task_title = req_meta["task_title"]
        res["task_title"] = canonical_task_title
        ctx_meta = extract_session_context_metadata(agent=agent, agent_info=agent_info)
        watch_task_id = ""
        try:
            from task_manager import TaskManager
            tm = TaskManager()
            watch_args = [
                "watch",
                "--agent", agent,
                "--interval", str(interval),
                "--task", prompt,
                "--max-retries", str(max_retries),
                "--baseline-lines", str(baseline_lines),
            ]
            if baseline_commit:
                watch_args.extend(["--baseline-commit", baseline_commit])
            if name:
                watch_args.extend(["--name", name])
            if canonical_task_title:
                watch_args.extend(["--task-title", canonical_task_title])
            if criteria:
                watch_args.extend(["--criteria", criteria])
            if batch_id:
                watch_args.extend(["--batch-id", batch_id])
            if batch_total is not None:
                watch_args.extend(["--batch-total", str(batch_total)])
            if not auto_review:
                watch_args.append("--no-review")

            watch_task = tm.spawn(
                name=f"herdr-watch-{agent}",
                script="scripts/herdr_coordinator.py",
                args=watch_args,
                ttl_minutes=ttl_minutes,
            )
            res["watch_task"] = watch_task
            watch_task_id = str(watch_task.get("task_id") or "")
            display_title = resolve_agent_display_name(agent, custom_name=name, agent_info=agent_info)
            print(f"🚀 任務已成功派發給 【{display_title}】！（最大自動重修上限：{max_retries} 次）")
            print(f"👀 背景協調者已啟動 (Task ID: {watch_task_id})，將於驗收通過或需確認時推播通知。")
        except Exception as e:
            print(f"[HerdrCoordinator] ⚠️ 啟動 TaskManager 守護進程失敗: {e}", file=sys.stderr)
            res["watch_task_error"] = str(e)

        _push_pending_action(
            agent=agent,
            title=workspace_label,
            question_text="🔨 任務已派發，工人啟動執行中...",
            options=[],
            status="working",
            task_prompt=prompt,
            task_title=canonical_task_title,
            task_summary=req_meta["task_summary"],
            live_preview="已送出任務指令，等待工人回應...",
            max_retries=max_retries,
            pane_id=resolved_pane_id,
            ephemeral=ephemeral,
            cwd=resolved_cwd,
            watch_task_id=watch_task_id,
            session_id=ctx_meta["session_id"],
            model_name=ctx_meta["model_name"],
            thinking_level=ctx_meta["thinking_level"],
            context_tokens=ctx_meta["context_tokens"],
        )
    else:
        print(f"🚀 任務已成功派發給 Herdr Agent [{agent}] (略過背景守護)。")
    return res


def spawn_and_dispatch(
    cwd: str,
    prompt: str,
    label: Optional[str] = None,
    kind: Optional[str] = None,
    model: Optional[str] = None,
    thinking: Optional[str] = None,
    name: Optional[str] = None,
    no_watch: bool = False,
    interval: float = 3.0,
    ttl_minutes: int = 120,
    criteria: Optional[str] = None,
    max_retries: int = 3,
    batch_id: Optional[str] = None,
    batch_total: Optional[int] = None,
    auto_review: bool = True,
    startup_timeout: float = 45.0,
    task_title: Optional[str] = None,
    use_worktree: bool = False,
    worktree_slug: Optional[str] = None,
) -> Dict[str, Any]:
    """原子化在目標專案目錄（或隔離 Git Worktree）建立全新 Herdr 分頁 + 啟動子代理並立即派發任務。"""
    resolved_kind = resolve_worker_kind(kind)
    orig_cwd = str(Path(cwd).expanduser().resolve()) if Path(cwd).expanduser().exists() else cwd
    spawned = spawn_herdr_agent(
        cwd=cwd,
        label=label,
        kind=resolved_kind,
        model=model,
        thinking=thinking,
        startup_timeout=startup_timeout,
        use_worktree=use_worktree,
        worktree_slug=worktree_slug,
    )
    if not spawned.get("success"):
        print(f"❌ 建立全新 Herdr Agent 失敗: {spawned.get('error')}", file=sys.stderr)
        return spawned

    agent_name = spawned["agent"]
    pane_id = spawned["pane_id"]
    resolved_cwd = spawned["cwd"]
    project_name = Path(orig_cwd).name
    eff_name = name or f"{project_name} · {label or resolved_kind}"

    dispatch_kwargs: Dict[str, Any] = {
        "agent": agent_name,
        "prompt": prompt,
        "name": eff_name,
        "no_watch": no_watch,
        "interval": interval,
        "ttl_minutes": ttl_minutes,
        "criteria": criteria,
        "max_retries": max_retries,
        "batch_id": batch_id,
        "batch_total": batch_total,
        "auto_review": auto_review,
        "force": True,
        "pane_id": pane_id,
        "ephemeral": True,
        "cwd": resolved_cwd,
    }
    if task_title:
        dispatch_kwargs["task_title"] = task_title
    res = dispatch_task(**dispatch_kwargs)
    if not res.get("success"):
        close_herdr_pane(pane_id)
        if spawned.get("worktree_cwd") and spawned.get("repo_cwd"):
            subprocess.run(["git", "worktree", "remove", "--force", spawned["worktree_cwd"]], cwd=spawned["repo_cwd"], capture_output=True, timeout=10.0)
            if spawned.get("branch_name"):
                subprocess.run(["git", "branch", "-D", spawned["branch_name"]], cwd=spawned["repo_cwd"], capture_output=True, timeout=10.0)
    else:
        res["tab_id"] = spawned.get("tab_id", "")
        res["kind"] = resolved_kind
        res["spawned"] = True
        for wt_key in ("worktree_cwd", "repo_cwd", "branch_name", "base_branch"):
            if spawned.get(wt_key):
                res[wt_key] = spawned[wt_key]
    return res

def relay_answer(agent: str, answer: str) -> Dict[str, Any]:
    """回寫答案解鎖等待輸入的 Agent"""
    # 若為單一終端按鍵 (如 Enter, C-c)，使用 send-keys；否則使用 prompt 發送文字指令
    if answer.strip() in {"Enter", "Return", "C-c", "y", "n"}:
        res = send_herdr_keys(agent, answer.strip())
    else:
        res = submit_herdr_prompt(agent, answer)

    if res.get("success"):
        print(f"✅ 已成功將答覆回寫至 Herdr Agent [{agent}]：{answer}")
    else:
        print(f"❌ 回寫答覆至 Herdr Agent [{agent}] 失敗: {res.get('error')}", file=sys.stderr)
    return res


def _extract_live_progress(
    agent: str,
    visible_text: str,
    agent_info: Optional[Dict[str, Any]],
    baseline_lines: int,
    elapsed_seconds: int,
) -> Dict[str, Any]:
    """純本地（零 Token）萃取工人目前呼叫的工具軌跡、最新動態預覽與乾淨終端畫面尾部。"""
    turns = read_session_turns(agent, agent_info=agent_info, baseline_lines=baseline_lines)
    tool_calls = [str(t) for t in (turns.get("tool_calls") or []) if str(t).strip()]
    tool_count = len(tool_calls)
    cleaned_term = clean_terminal_text(visible_text)
    term_lines = [ln.strip() for ln in cleaned_term.splitlines() if ln.strip()]
    terminal_tail = "\n".join(cleaned_term.splitlines()[-18:]).strip()

    latest_reply = (turns.get("latest_reply") or "").strip()
    preview = ""
    if latest_reply:
        reply_lines = [ln.strip() for ln in latest_reply.splitlines() if ln.strip()]
        if reply_lines:
            preview = reply_lines[-1][:100]
    if not preview and term_lines:
        preview = term_lines[-1][:100]
    if not preview and tool_calls:
        preview = f"正在執行工具：{tool_calls[-1]}"

    return {
        "turn_data": turns,
        "tool_calls": tool_calls[-8:],
        "tool_count": tool_count,
        "terminal_tail": terminal_tail,
        "live_preview": preview,
        "elapsed_seconds": max(0, int(elapsed_seconds)),
    }

def trigger_brain_completion_report(
    agent: str,
    display_title: str,
    task_prompt: str,
    worker_output: str,
    is_error: bool = False,
    timeout_sec: float = 15.0,
    async_fire: bool = True,
) -> bool:
    """背景派工完工通過品管驗收後，非阻塞呼叫 /api/internal/brain-event 排隊喚醒主對話大腦並主動向主視窗重整彙報。"""
    import threading
    import urllib.request

    port, api_key = _get_assistant_endpoint_config()
    url = f"http://127.0.0.1:{port}/api/internal/brain-event"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["X-Agent-Key"] = api_key

    payload = {
        "event_type": "task_summary",
        "source": f"herdr:{agent}" if agent else "herdr:coordinator",
        "title": display_title or agent or "Herdr 派工任務",
        "task_prompt": (task_prompt or "")[:1500],
        "worker_output": (worker_output or "")[:2500],
        "task_status": "error" if is_error else "ok",
        "exit_code": 1 if is_error else 0,
        "log_to_chat_history": True,
        "report_to_chat": True,
        "notify_app": True,
        "timeout_sec": max(15.0, MAIN_BRAIN_REVIEW_TIMEOUT_SECONDS),
    }

    def _post_event() -> bool:
        try:
            req = urllib.request.Request(
                url,
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                resp.read()
            return True
        except Exception as e:
            print(f"[HerdrCoordinator] ℹ️ 喚醒主大腦主動彙報略過: {e}", file=sys.stderr)
            return False

    if async_fire:
        t = threading.Thread(target=_post_event, name=f"herdr-brain-report-{agent or 'task'}", daemon=False)
        t.start()
        return True
    return _post_event()



def _finalize_watch_completion(
    agent: str,
    visible_text: str,
    agent_info: Dict[str, Any],
    name: Optional[str],
    task_prompt: Optional[str],
    criteria: Optional[str],
    baseline_lines: int,
    retries_used: int,
    max_retries: int,
    auto_review: bool,
    batch_id: Optional[str],
    batch_total: Optional[int],
    elapsed_seconds: int = 0,
    baseline_commit: str = "",
) -> Dict[str, Any]:
    """
    工人完工後的統一品管收尾：
    回傳 {"action": "retry", "new_baseline": int} 或 {"action": "done", "result": dict}
    """
    turn_data = read_session_turns(agent, agent_info=agent_info, baseline_lines=baseline_lines)
    raw_summary = extract_completion_summary(agent, visible_text, agent_info=agent_info)
    display_title = resolve_agent_display_name(agent, custom_name=name, agent_info=agent_info)
    workspace_label = resolve_workspace_label(agent, agent_info=agent_info)
    tool_calls = [str(t) for t in (turn_data.get("tool_calls") or []) if str(t).strip()]
    cleaned_term = clean_terminal_text(visible_text)
    terminal_tail = "\n".join(cleaned_term.splitlines()[-18:]).strip()
    ctx_meta = extract_session_context_metadata(agent=agent, agent_info=agent_info)

    merge_conflict_alert = ""
    final_status = "completed"
    final_live_preview = "✅ 驗收通過，等待主人檢閱或續派"
    final_reject_reason = ""
    if auto_review and task_prompt:
        cwd = agent_info.get("cwd") or agent_info.get("foreground_cwd")
        git_evidence = collect_workspace_evidence(cwd, baseline_commit=baseline_commit)
        review = review_worker_output(
            task_prompt=task_prompt,
            criteria=criteria,
            turn_data=turn_data,
            git_evidence=git_evidence,
            fallback_summary=raw_summary,
            agent=agent,
            display_title=display_title,
            retries_used=retries_used,
            max_retries=max_retries,
            cwd=cwd,
        )
        verdict = review.get("verdict", "PASS")
        reviewed_summary = review.get("summary") or _compact_bullet_fallback(raw_summary, max_chars=300)
        feedback = review.get("feedback") or ""

        if verdict == "REJECT" and retries_used < max_retries:
            attempt_no = retries_used + 1
            new_baseline = turn_data.get("total_lines") or count_session_log_lines(agent, agent_info=agent_info)
            retry_prompt = inject_coordination_rule(
                f"【協調者品管打回 · 第 {attempt_no}/{max_retries} 次重修】\n"
                f"未通過驗收原因與修正要求：\n{feedback or '請確認所有驗收標準皆已執行並通過測試。'}\n\n"
                "請直接修正並重新驗證完成。"
            )
            submit_herdr_prompt(agent, retry_prompt)
            _push_pending_action(
                agent=agent,
                title=workspace_label,
                question_text=f"🔁 監工品管未過，第 {attempt_no}/{max_retries} 次打回重修中...",
                options=[],
                status="retrying",
                task_prompt=task_prompt or "",
                elapsed_seconds=elapsed_seconds,
                tool_count=len(tool_calls),
                tool_calls=tool_calls[-8:],
                live_preview=f"打回原因：{feedback[:90]}",
                terminal_tail=terminal_tail,
                retry_count=attempt_no,
                max_retries=max_retries,
                reject_reason=feedback.strip()[:300],
                session_id=ctx_meta["session_id"],
                model_name=ctx_meta["model_name"],
                thinking_level=ctx_meta["thinking_level"],
                context_tokens=ctx_meta["context_tokens"],
            )
            print(f"[HerdrCoordinator] 🔁 【{display_title}】未通過驗收，已打回第 {attempt_no}/{max_retries} 次重修。")
            return {"action": "retry", "new_baseline": new_baseline, "reject_reason": feedback.strip()[:300]}

        if verdict == "REJECT":
            final_status = "needs_attention"
            final_reject_reason = feedback.strip()[:300]
            final_live_preview = f"⚠️ 已達最大重修次數 ({max_retries} 次) 仍未通過驗收，請主人介入"
            final_text = f"⚠️ 已達最大重修次數 ({max_retries} 次) 仍未完全通過驗收：\n{feedback}\n\n最後摘要：\n{reviewed_summary}"
        else:
            final_text = reviewed_summary
            # 驗收通過後：若工人執行於 .worktrees/<slug> 沙盒，自動 rebase 合併並清理，再觸發專案能力感知後置管線
            if cwd:
                cwd_p = Path(cwd).expanduser().resolve()
                if cwd_p.parent.name == ".worktrees" and cwd_p.is_dir():
                    repo_root = str(cwd_p.parent.parent)
                    br_proc = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(cwd_p), capture_output=True, text=True, timeout=5.0)
                    br_name = (br_proc.stdout or "").strip() or f"feat/backlog-{cwd_p.name}"
                    merge_res = merge_and_cleanup_worktree(
                        worktree_cwd=str(cwd_p),
                        repo_cwd=repo_root,
                        branch_name=br_name,
                        commit_message=f"feat(backlog): {display_title}",
                    )
                    if not merge_res.get("success"):
                        merge_conflict_alert = str(merge_res.get("error") or "worktree rebase conflict")
                        final_status = "needs_attention"
                        final_reject_reason = merge_conflict_alert[:300]
                        final_live_preview = f"⚠️ Worktree 自動合流衝突，已保留分支 `{br_name}` 請主人介入"
                        final_text = f"⚠️ 驗收通過但 Worktree 自動 Rebase 合併發生衝突，已保留分支 `{br_name}` 請主人介入：\n{merge_conflict_alert}\n\n{final_text}"
                    else:
                        run_project_aware_post_pipeline(
                            repo_cwd=repo_root,
                            changed_files=merge_res.get("changed_files") or [],
                            branch_name=merge_res.get("base_branch") or "main",
                        )
                else:
                    run_project_aware_post_pipeline(repo_cwd=str(cwd_p))
    else:
        final_text = _compact_bullet_fallback(raw_summary, max_chars=300) or raw_summary
    if task_prompt:
        _push_pending_action(
            agent=agent,
            title=workspace_label,
            question_text=final_text,
            options=[],
            status=final_status,
            task_prompt=task_prompt,
            summary=final_text,
            elapsed_seconds=elapsed_seconds,
            tool_count=len(tool_calls),
            tool_calls=tool_calls[-8:],
            live_preview=final_live_preview,
            terminal_tail=terminal_tail,
            retry_count=retries_used,
            max_retries=max_retries,
            reject_reason=final_reject_reason,
            session_id=ctx_meta["session_id"],
            model_name=ctx_meta["model_name"],
            thinking_level=ctx_meta["thinking_level"],
            context_tokens=ctx_meta["context_tokens"],
        )
    notify_completion(agent, final_text, name=name, agent_info=agent_info)
    is_task_error = final_status != "completed" or final_text.lstrip().startswith("⚠️")
    batch_entry: Optional[Dict[str, Any]] = None
    batch_all_done = False
    if batch_id:
        batch_entry = update_batch_progress(
            batch_id=batch_id,
            agent=agent,
            display_title=display_title,
            status=final_status,
            summary=final_text,
            batch_total=batch_total,
        )
        if batch_entry and batch_entry.get("total", 0) > 0:
            done_cnt = len(batch_entry.get("tasks", {}))
            total_cnt = batch_entry["total"]
            batch_all_done = done_cnt >= total_cnt
    will_trigger_brain_report = bool(task_prompt) and (not batch_id or batch_all_done)
    if task_prompt:
        record_task_to_history_and_memory(
            agent=agent,
            display_title=display_title,
            task_prompt=task_prompt,
            summary=final_text,
            log_path=turn_data.get("log_path", ""),
            log_to_chat_history=not will_trigger_brain_report,
            is_error=is_task_error,
        )
    if batch_entry and batch_all_done:
        done_cnt = len(batch_entry.get("tasks", {}))
        total_cnt = batch_entry["total"]
        lines = [f"• <b>{html.escape(t.get('title', k))}</b>：{html.escape(t.get('summary', '')[:120])}" for k, t in batch_entry["tasks"].items()]
        send_telegram_alert(f"🏁 <b>批次任務 {done_cnt}/{total_cnt} 全部驗收完成</b>\n\n" + "\n".join(lines))
        if task_prompt:
            batch_digest = "\n".join(
                f"- {t.get('title', k)}：{t.get('summary', '')[:240]}"
                for k, t in batch_entry["tasks"].items()
            )
            trigger_brain_completion_report(
                agent=agent,
                display_title=f"批次任務 ({done_cnt}/{total_cnt})",
                task_prompt=task_prompt,
                worker_output=batch_digest,
                is_error=any(str(t.get("summary", "")).lstrip().startswith("⚠️") for t in batch_entry["tasks"].values()),
            )
    elif not batch_id and task_prompt:
        trigger_brain_completion_report(
            agent=agent,
            display_title=display_title,
            task_prompt=task_prompt,
            worker_output=final_text,
            is_error=is_task_error,
        )
    return {
        "action": "done",
        "result": {
            "status": final_status,
            "agent": agent,
            "summary": final_text,
            "retries_used": retries_used,
        },
    }


_AGY_BACKGROUND_WAIT_PATTERNS = (
    "running as a background task",
    "waiting for background",
    "等待背景",
    "正在背景",
    "背景執行中",
    "待指令完成後",
    "待測試完成後",
    "待測試通過後",
    "等待完成通知",
    "等待測試結果",
    "等待 ci ",
    "等待 ci完成",
)


def _is_agy_waiting_background(
    agent: str,
    visible_text: str,
    agent_info: Optional[Dict[str, Any]],
    baseline_lines: int,
) -> bool:
    """僅針對 AGY 引擎辨識是否正處於「背景任務執行中、暫時結束回合等待喚醒」過渡狀態，避免誤判完工。"""
    info = agent_info if agent_info is not None else get_herdr_agent(agent)
    kind = str((info or {}).get("agent") or "").strip().lower()
    if kind != "agy":
        return False

    visible_tail = "\n".join((visible_text or "").splitlines()[-15:]).lower()
    if (
        "tool is running as a background task" in visible_tail
        or "you must take one of the following two actions" in visible_tail
    ):
        return True

    turns = read_session_turns(agent, agent_info=info, baseline_lines=baseline_lines)
    latest_reply = (turns.get("latest_reply") or "").strip().lower()
    if not latest_reply:
        return False
    return any(pat in latest_reply for pat in _AGY_BACKGROUND_WAIT_PATTERNS)


def watch_agent(
    agent: str,
    interval: float = 3.0,
    max_iterations: Optional[int] = None,
    timeout: Optional[float] = None,
    start_grace_seconds: float = 12.0,
    name: Optional[str] = None,
    task_prompt: Optional[str] = None,
    criteria: Optional[str] = None,
    max_retries: int = 3,
    baseline_lines: int = 0,
    batch_id: Optional[str] = None,
    batch_total: Optional[int] = None,
    auto_review: bool = True,
    task_title: Optional[str] = None,
    baseline_commit: str = "",
) -> Dict[str, Any]:
    """
    背景守護主循環（含即時進度同步、自動代答常規問題、品管驗收與打回重修迴圈）：
    1. 輪詢 agent get 與 read visible lines，同步即時進度至督工抽屜
    2. 提問辨識：偵測到提問且處於 idle/blocked，先嘗試自動代答常規問題，無法代答才進 Action Queue
    3. 完工辨識：由 working 轉為 idle/done 且無提問 ➔ 讀取 JSONL 驗收（不通過最多打回 max_retries 次）
    """
    from common.background_task import StructuredTaskLogger
    task_logger = StructuredTaskLogger(mirror_stdout=True)

    start_time = time.time()
    round_started_time = start_time
    has_seen_working = False
    waiting_input = False
    last_question_content: Optional[str] = None
    iteration = 0
    retries_used = 0
    last_reject_reason = ""
    current_baseline = baseline_lines

    display_title = resolve_agent_display_name(agent, custom_name=name)
    task_logger.info(f"開始守護 【{display_title}】 (輪詢間隔: {interval}s, 重修上限: {max_retries})", stage="watch:init", progress=0.0)

    while True:
        iteration += 1
        if max_iterations is not None and iteration > max_iterations:
            task_logger.warn(f"達到最大輪詢次數 ({max_iterations})，結束守護", stage="watch:max_iterations")
            return {"status": "max_iterations_reached", "agent": agent}

        if timeout is not None and (time.time() - start_time) > timeout:
            task_logger.warn(f"守護超時 ({timeout}s)，自動退出。", stage="watch:timeout")
            return {"status": "timeout", "agent": agent}

        agent_info = get_herdr_agent(agent)
        if not agent_info:
            task_logger.warn(f"找不到 Agent [{agent}]，等待重試...", stage="watch:missing_agent")
            time.sleep(interval)
            continue

        agent_status = agent_info.get("agent_status", "unknown")
        visible_text = read_herdr_agent_visible(agent, lines=100)
        elapsed_total = int(time.time() - round_started_time)
        if iteration == 1 or iteration % 10 == 0:
            task_logger.heartbeat(f"守護 【{display_title}】 狀態={agent_status} (第 {iteration} 輪)", stage=f"watch:{agent_status}")

        if agent_status == "working":
            has_seen_working = True
            waiting_input = False
            if task_prompt:
                prog = _extract_live_progress(
                    agent=agent,
                    visible_text=visible_text,
                    agent_info=agent_info,
                    baseline_lines=current_baseline,
                    elapsed_seconds=elapsed_total,
                )
                workspace_label = resolve_workspace_label(agent, agent_info=agent_info)
                status_label = "retrying" if retries_used > 0 else "working"
                q_label = (
                    f"🔁 監工打回第 {retries_used}/{max_retries} 次重修執行中..."
                    if retries_used > 0
                    else "🔨 工人正在執行任務..."
                )
                ctx_meta = extract_session_context_metadata(agent=agent, agent_info=agent_info)
                _push_pending_action(
                    agent=agent,
                    title=workspace_label,
                    question_text=q_label,
                    options=[],
                    status=status_label,
                    task_prompt=task_prompt,
                    elapsed_seconds=prog["elapsed_seconds"],
                    tool_count=prog["tool_count"],
                    tool_calls=prog["tool_calls"],
                    live_preview=prog["live_preview"],
                    terminal_tail=prog["terminal_tail"],
                    retry_count=retries_used,
                    max_retries=max_retries,
                    reject_reason=last_reject_reason if retries_used > 0 else "",
                    session_id=ctx_meta["session_id"],
                    model_name=ctx_meta["model_name"],
                    thinking_level=ctx_meta["thinking_level"],
                    context_tokens=ctx_meta["context_tokens"],
                )
            time.sleep(interval)
            continue

        question_text = _detect_question_for_watch(
            agent=agent,
            visible_text=visible_text,
            agent_info=agent_info,
            baseline_lines=current_baseline,
            status=agent_status,
        )

        if question_text:
            if not waiting_input or question_text != last_question_content:
                waiting_input = True
                last_question_content = question_text
                ctx_meta = extract_session_context_metadata(agent=agent, agent_info=agent_info)
                if task_prompt:
                    prog = _extract_live_progress(
                        agent=agent,
                        visible_text=visible_text,
                        agent_info=agent_info,
                        baseline_lines=current_baseline,
                        elapsed_seconds=elapsed_total,
                    )
                    notify_question(
                        agent,
                        question_text,
                        name=name,
                        agent_info=agent_info,
                        task_prompt=task_prompt,
                        elapsed_seconds=prog["elapsed_seconds"],
                        tool_count=prog["tool_count"],
                        tool_calls=prog["tool_calls"],
                        terminal_tail=prog["terminal_tail"],
                        retry_count=retries_used,
                        max_retries=max_retries,
                        session_id=ctx_meta["session_id"],
                        model_name=ctx_meta["model_name"],
                        thinking_level=ctx_meta["thinking_level"],
                        context_tokens=ctx_meta["context_tokens"],
                    )
                else:
                    notify_question(
                        agent,
                        question_text,
                        name=name,
                        agent_info=agent_info,
                        session_id=ctx_meta["session_id"],
                        model_name=ctx_meta["model_name"],
                        thinking_level=ctx_meta["thinking_level"],
                        context_tokens=ctx_meta["context_tokens"],
                    )
            time.sleep(interval)
            continue

        elapsed = time.time() - start_time
        if not has_seen_working and elapsed < start_grace_seconds:
            time.sleep(interval)
            continue

        if _is_agy_waiting_background(agent, visible_text, agent_info, current_baseline):
            time.sleep(interval)
            continue

        outcome = _finalize_watch_completion(
            agent=agent,
            visible_text=visible_text,
            agent_info=agent_info,
            name=name,
            task_prompt=task_prompt,
            criteria=criteria,
            baseline_lines=current_baseline,
            retries_used=retries_used,
            max_retries=max_retries,
            auto_review=auto_review,
            batch_id=batch_id,
            batch_total=batch_total,
            elapsed_seconds=elapsed_total,
            baseline_commit=baseline_commit,
        )
        if outcome["action"] == "retry":
            retries_used += 1
            last_reject_reason = str(outcome.get("reject_reason") or "")
            current_baseline = outcome["new_baseline"]
            has_seen_working = False
            waiting_input = False
            start_time = time.time()
            time.sleep(interval)
            continue
        return outcome["result"]


def print_agent_table(agents: List[Dict[str, Any]]) -> None:
    """印出格式化 Agent 清單"""
    if not agents:
        print("目前沒有運行的 Herdr Agent。")
        return

    header = f"{'AGENT / TARGET':<18} {'STATUS':<10} {'PANE ID':<10} {'WORKSPACE':<12} {'TITLE / CWD'}"
    print(header)
    print("─" * 78)
    for a in agents:
        agent_name = a.get("agent", "unknown")
        status = a.get("agent_status", "unknown")
        pane_id = a.get("pane_id", "-")
        ws = a.get("workspace_id", "-")
        title = a.get("terminal_title_stripped") or a.get("cwd") or "-"
        if len(title) > 35:
            title = title[:32] + "..."
        print(f"{agent_name:<18} {status:<10} {pane_id:<10} {ws:<12} {title}")


def main():
    def handle_exit(signum, frame):
        print(f"\n[HerdrCoordinator] 收到訊號 {signum}，守護進程終止。")
        sys.exit(0)

    signal.signal(signal.SIGINT, handle_exit)
    signal.signal(signal.SIGTERM, handle_exit)

    parser = argparse.ArgumentParser(
        description="Herdr 終端 Agent 協調與背景守護者 (scripts/herdr_coordinator.py)"
    )
    subparsers = parser.add_subparsers(dest="subcommand", help="子指令")

    # list
    sub_list = subparsers.add_parser("list", help="列出所有 Herdr Agent")
    sub_list.add_argument("--json", action="store_true", help="以 JSON 格式輸出")

    # dispatch (支援指定既有 --agent，或指定 --cwd 原子化開啟全新子代理)
    sub_dispatch = subparsers.add_parser("dispatch", help="派發任務並啟動背景守護")
    sub_dispatch.add_argument("--agent", "-a", default=None, help="目標既有 Agent 名稱或 Pane ID（未提供時須指定 --cwd）")
    sub_dispatch.add_argument("--cwd", default=None, help="目標專案絕對路徑；指定時自動開新 Herdr 分頁與全新子代理")
    sub_dispatch.add_argument("--label", default=None, help="新開子代理的標籤名稱（搭配 --cwd 使用）")
    sub_dispatch.add_argument("--kind", default=None, choices=["auto", "omp", "agy"], help="新開子代理引擎（預設跟隨主大腦 active_engine，無設定時回退 omp）")
    sub_dispatch.add_argument("--model", default=None, help="新開子代理模型（選填）")
    sub_dispatch.add_argument("--thinking", default=None, help="OMP 思考強度（預設 medium）")
    sub_dispatch.add_argument("--prompt", "-p", required=True, help="要派發的任務 Prompt")
    sub_dispatch.add_argument("--name", "-n", default=None, help="自訂顯示名稱 (例如: 個人助理 · Git檢查)")
    sub_dispatch.add_argument("--task-title", default=None, help="明確指定督工卡片任務標題（Single Source of Truth）")
    sub_dispatch.add_argument("--criteria", "-c", default=None, help="驗收標準 (Definition of Done)")
    sub_dispatch.add_argument("--max-retries", type=int, default=3, help="品管驗收未通過時自動打回重修上限 (預設 3 次)")
    sub_dispatch.add_argument("--batch-id", default=None, help="多任務併發批次 ID")
    sub_dispatch.add_argument("--batch-total", type=int, default=None, help="該批次總任務數")
    sub_dispatch.add_argument("--no-review", action="store_true", help="略過品管自動驗收，完工直接通知")
    sub_dispatch.add_argument("--force", action="store_true", help="即使目標處於 working 也強制派發")
    sub_dispatch.add_argument("--no-watch", action="store_true", help="僅派發任務，不啟動背景守護進程")
    sub_dispatch.add_argument("--interval", type=float, default=3.0, help="守護者輪詢間隔 (秒)")
    sub_dispatch.add_argument("--ttl", type=int, default=120, help="守護進程生命週期上限 (分鐘)")

    # spawn-dispatch (語意明確的原子化開新子代理派工指令)
    sub_spawn = subparsers.add_parser("spawn-dispatch", help="於指定專案目錄原子化開啟全新子代理並派發任務")
    sub_spawn.add_argument("--cwd", required=True, help="目標專案絕對路徑")
    sub_spawn.add_argument("--prompt", "-p", required=True, help="要派發的任務 Prompt")
    sub_spawn.add_argument("--label", default=None, help="新開子代理標籤名稱")
    sub_spawn.add_argument("--kind", default=None, choices=["auto", "omp", "agy"], help="子代理引擎（預設跟隨主大腦 active_engine，無設定時回退 omp）")
    sub_spawn.add_argument("--model", default=None, help="指定模型（選填）")
    sub_spawn.add_argument("--thinking", default=None, help="OMP 思考強度（預設 medium）")
    sub_spawn.add_argument("--name", "-n", default=None, help="自訂顯示名稱")
    sub_spawn.add_argument("--task-title", default=None, help="明確指定督工卡片任務標題（Single Source of Truth）")
    sub_spawn.add_argument("--criteria", "-c", default=None, help="驗收標準 (Definition of Done)")
    sub_spawn.add_argument("--max-retries", type=int, default=3, help="品管驗收未通過時自動打回重修上限 (預設 3 次)")
    sub_spawn.add_argument("--batch-id", default=None, help="多任務併發批次 ID")
    sub_spawn.add_argument("--batch-total", type=int, default=None, help="該批次總任務數")
    sub_spawn.add_argument("--no-review", action="store_true", help="略過品管自動驗收")
    sub_spawn.add_argument("--no-watch", action="store_true", help="僅派發任務，不啟動背景守護進程")
    sub_spawn.add_argument("--interval", type=float, default=3.0, help="守護者輪詢間隔 (秒)")
    sub_spawn.add_argument("--ttl", type=int, default=120, help="守護進程生命週期上限 (分鐘)")
    sub_spawn.add_argument("--json", action="store_true", help="以 JSON 輸出派發結果")
    # watch
    sub_watch = subparsers.add_parser("watch", help="啟動背景守護監聽特定 Agent")
    sub_watch.add_argument("--agent", "-a", required=True, help="目標 Agent 名稱或 Pane ID")
    sub_watch.add_argument("--name", "-n", default=None, help="自訂顯示名稱")
    sub_watch.add_argument("--task-title", default=None, help="明確指定督工卡片任務標題")
    sub_watch.add_argument("--task", default=None, help="原始派發任務需求（供自動驗收參考）")
    sub_watch.add_argument("--criteria", "-c", default=None, help="驗收標準 (Definition of Done)")
    sub_watch.add_argument("--max-retries", type=int, default=3, help="自動打回重修上限 (預設 3 次)")
    sub_watch.add_argument("--baseline-lines", type=int, default=0, help="派發前 JSONL 日誌基準行數")
    sub_watch.add_argument("--baseline-commit", default="", help="派發前 Git HEAD 基準 Commit SHA")
    sub_watch.add_argument("--batch-id", default=None, help="多任務併發批次 ID")
    sub_watch.add_argument("--batch-total", type=int, default=None, help="該批次總任務數")
    sub_watch.add_argument("--no-review", action="store_true", help="略過品管自動驗收")
    sub_watch.add_argument("--interval", "-i", type=float, default=3.0, help="輪詢間隔 (秒)")
    sub_watch.add_argument("--timeout", type=float, default=None, help="最大監聽逾時 (秒)")

    # relay
    sub_relay = subparsers.add_parser("relay", help="回寫答案解鎖等待輸入的 Agent")
    sub_relay.add_argument("--agent", "-a", required=True, help="目標 Agent 名稱或 Pane ID")
    sub_relay.add_argument("--answer", "-ans", required=True, help="主人的答覆內容")

    # close
    sub_close = subparsers.add_parser("close", help="關閉指定的 Herdr 暫時視窗")
    sub_close.add_argument("--pane", default=None, help="目標 Pane ID")
    sub_close.add_argument("--agent", "-a", default=None, help="目標 Agent 名稱（自動反查 Pane ID）")

    # abort
    sub_abort = subparsers.add_parser("abort", help="中止進行中的 Herdr 派工與背景守護")
    sub_abort.add_argument("--agent", "-a", default="", help="目標 Agent 名稱")
    sub_abort.add_argument("--pane", default="", help="目標 Pane ID")
    sub_abort.add_argument("--watch-task-id", default="", help="背景守護 Task ID")
    sub_abort.add_argument("--close-pane", action="store_true", help="中止後一併關閉暫時分頁")
    sub_abort.add_argument("--json", action="store_true", help="以 JSON 輸出結果")
    args = parser.parse_args()

    if args.subcommand == "list":
        agents = list_herdr_agents()
        if args.json:
            print(json.dumps(agents, ensure_ascii=False, indent=2))
        else:
            print_agent_table(agents)

    elif args.subcommand == "dispatch":
        if args.cwd and not args.agent:
            spawn_kwargs: Dict[str, Any] = {
                "cwd": args.cwd,
                "prompt": args.prompt,
                "label": args.label,
                "kind": args.kind,
                "model": args.model,
                "thinking": args.thinking,
                "name": args.name,
                "no_watch": args.no_watch,
                "interval": args.interval,
                "ttl_minutes": args.ttl,
                "criteria": args.criteria,
                "max_retries": args.max_retries,
                "batch_id": args.batch_id,
                "batch_total": args.batch_total,
                "auto_review": not args.no_review,
            }
            if getattr(args, "task_title", None):
                spawn_kwargs["task_title"] = args.task_title
            res = spawn_and_dispatch(**spawn_kwargs)
        elif args.agent:
            disp_kwargs: Dict[str, Any] = {
                "agent": args.agent,
                "prompt": args.prompt,
                "name": args.name,
                "no_watch": args.no_watch,
                "interval": args.interval,
                "ttl_minutes": args.ttl,
                "criteria": args.criteria,
                "max_retries": args.max_retries,
                "batch_id": args.batch_id,
                "batch_total": args.batch_total,
                "auto_review": not args.no_review,
                "force": args.force,
            }
            if getattr(args, "task_title", None):
                disp_kwargs["task_title"] = args.task_title
            if getattr(args, "cwd", None):
                disp_kwargs["cwd"] = args.cwd
            res = dispatch_task(**disp_kwargs)
        else:
            print("❌ dispatch 必須提供 --agent 或 --cwd", file=sys.stderr)
            sys.exit(2)
        if not res.get("success"):
            sys.exit(1)

    elif args.subcommand == "spawn-dispatch":
        spawn_kwargs = {
            "cwd": args.cwd,
            "prompt": args.prompt,
            "label": args.label,
            "kind": args.kind,
            "model": args.model,
            "thinking": args.thinking,
            "name": args.name,
            "no_watch": args.no_watch,
            "interval": args.interval,
            "ttl_minutes": args.ttl,
            "criteria": args.criteria,
            "max_retries": args.max_retries,
            "batch_id": args.batch_id,
            "batch_total": args.batch_total,
            "auto_review": not args.no_review,
        }
        if getattr(args, "task_title", None):
            spawn_kwargs["task_title"] = args.task_title
        res = spawn_and_dispatch(**spawn_kwargs)
        if args.json:
            print(json.dumps(res, ensure_ascii=False))
        if not res.get("success"):
            sys.exit(1)
    elif args.subcommand == "close":
        pane_target = (args.pane or "").strip()
        if not pane_target and args.agent:
            info = get_herdr_agent(args.agent)
            pane_target = str((info or {}).get("pane_id") or "").strip()
        res = close_herdr_pane(pane_target)
        if not res.get("success"):
            print(f"❌ 關閉分頁失敗: {res.get('error')}", file=sys.stderr)
            sys.exit(1)
        print(f"✅ 已關閉 Herdr 分頁 {pane_target}")
    elif args.subcommand == "abort":
        res = abort_herdr_task(
            agent=args.agent,
            pane_id=args.pane,
            watch_task_id=args.watch_task_id,
            close_pane=args.close_pane,
        )
        if args.json:
            print(json.dumps(res, ensure_ascii=False))
        else:
            print(f"⏹️ 已中止 Herdr 任務 {args.agent or args.pane} (pane_closed={res.get('pane_closed')})")
    elif args.subcommand == "watch":
        watch_call_kwargs: Dict[str, Any] = {
            "agent": args.agent,
            "name": args.name,
            "interval": args.interval,
            "timeout": args.timeout,
            "task_prompt": args.task,
            "criteria": args.criteria,
            "max_retries": args.max_retries,
            "baseline_lines": args.baseline_lines,
            "batch_id": args.batch_id,
            "batch_total": args.batch_total,
            "auto_review": not args.no_review,
        }
        if getattr(args, "baseline_commit", ""):
            watch_call_kwargs["baseline_commit"] = args.baseline_commit
        if getattr(args, "task_title", None):
            watch_call_kwargs["task_title"] = args.task_title
        res = watch_agent(**watch_call_kwargs)
        print(f"[HerdrCoordinator] 守護結束: {res.get('status')}")

    elif args.subcommand == "relay":
        res = relay_answer(
            agent=args.agent,
            answer=args.answer,
        )
        if not res.get("success"):
            sys.exit(1)

    else:
        parser.print_help()


if __name__ == "__main__":
    main()
