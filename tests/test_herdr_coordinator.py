import sys
import json
from pathlib import Path
import pytest
from unittest.mock import patch, MagicMock

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from scripts.herdr_coordinator import (
    COORDINATION_RULE,
    inject_coordination_rule,
    clean_terminal_text,
    detect_question_or_confirmation,
    extract_completion_summary,
    list_herdr_agents,
    get_herdr_agent,
    read_herdr_agent_visible,
    send_herdr_keys,
    submit_herdr_prompt,
    dispatch_task,
    relay_answer,
    watch_agent,
    notify_question,
    notify_completion,
)

from scripts.herdr_coordinator import _push_pending_action as _REAL_PUSH_PENDING_ACTION
from scripts.herdr_coordinator import trigger_brain_completion_report as _REAL_TRIGGER_BRAIN_REPORT
from scripts.herdr_coordinator import _triage_question_via_main_brain as _REAL_TRIAGE_VIA_MAIN_BRAIN

@pytest.fixture(autouse=True)
def _isolate_pending_actions():
    """避免單元測試呼叫本機後端 /api/actions/pending 或 /api/internal/brain-event。"""
    with patch("scripts.herdr_coordinator._push_pending_action"), \
         patch("scripts.herdr_coordinator.trigger_brain_completion_report"), \
         patch("scripts.herdr_coordinator._triage_question_via_main_brain", return_value=None):
        yield

def test_inject_coordination_rule():
    prompt = "請重構 database.py 中的連線池模組"
    injected = inject_coordination_rule(prompt)
    assert prompt in injected
    assert COORDINATION_RULE in injected
    assert "單輪不設工具呼叫次數上限" in injected
    assert "嚴禁聲稱工具額度耗盡或提前中止" in injected

    # 再次注入不重複
    double_injected = inject_coordination_rule(injected)
    assert double_injected.count(COORDINATION_RULE) == 1

def test_clean_terminal_text():
    raw_terminal = (
        "\x1b[32m正在編譯專案...\x1b[0m\n"
        "────────────────────────────────────────────\n"
        "編譯完成，耗時 1.5 秒。\n"
        "────────────────────────────────────────────\n"
        ">\n"
        "模型: Gemini 3.8 Flash │ 上下文: 14.7% │ 權杖數: 154k │ 每週額度: 74%\n"
    )
    cleaned = clean_terminal_text(raw_terminal)
    assert "正在編譯專案..." in cleaned
    assert "編譯完成，耗時 1.5 秒。" in cleaned
    assert "模型:" not in cleaned
    assert "─" not in cleaned
    assert ">" not in cleaned.splitlines()



def test_clean_terminal_text_sanitizes_nerd_font_icons_and_omp_statusline():
    raw_terminal = (
        "╭─── \uf00d Edit: \ue628 src/core/dashboard.ts ───\n"
        "│   ├─ \uf096 Add latency chart\n"
        "│   └─ \uf046 Run unit tests\n"
        "└─ \uf017 64ms/5m\n"
        "\U000f12b7 Working…\n"
        "⠇ 2m · \U000f0aa1 Gemini 4 Hydrogen (LB) · \uf115 ~/Workspace/demo · \uf126 main · \ue70f 6.4%/1M \U000f0068\n"
        "⠇ 2m · \U000f0aa1 Gemini 4 Hydrogen (LB) · \uf115 ~/Workspace/trunc\n"
    )
    cleaned = clean_terminal_text(raw_terminal)
    assert "✗ Edit: src/core/dashboard.ts" in cleaned
    assert "├─ [ ] Add latency chart" in cleaned
    assert "└─ [x] Run unit tests" in cleaned
    assert "64ms/5m" in cleaned
    assert "⏳ Working…" in cleaned
    # OMP 狀態列（含截斷版）應被完整過濾
    assert "Gemini 4 Hydrogen (LB)" not in cleaned
    assert "6.4%/1M" not in cleaned
    # 不應殘留任何 Unicode Private Use Area 字元
    for ch in cleaned:
        cp = ord(ch)
        assert not (0xE000 <= cp <= 0xF8FF)
        assert not (0xF0000 <= cp <= 0x10FFFF)

def test_clean_terminal_text_strips_coordination_rule():
    # 確保規則本文被過濾，防止 Agent terminal 回顯 Prompt 造成假陽性提問判讀
    raw = (
        "User: 請執行架構分析。\n"
        f"{COORDINATION_RULE}\n"
        "Agent: 好的，我正在分析系統架構。\n"
    )
    cleaned = clean_terminal_text(raw)
    assert "【協調指令規範】" not in cleaned
    assert "好的，我正在分析系統架構。" in cleaned


def test_detect_question_patterns():
    # 測試 Q1 / 選項模式
    text_with_options = (
        "分析發現有兩種相容策略：\n"
        "Q1: 請問採用哪種備份方式？\n"
        "選項 1: 本地 SQLite 備份\n"
        "選項 2: 雲端同步備份\n"
    )
    detected = detect_question_or_confirmation(text_with_options, status="idle")
    assert detected is not None
    assert "Q1: 請問採用哪種備份方式？" in detected
    assert "選項 1: 本地 SQLite 備份" in detected

    # 測試 [Y/n] 或等待確認
    text_confirm = "即將刪除過期快取檔案，是否繼續？ [Y/n]"
    detected_confirm = detect_question_or_confirmation(text_confirm, status="idle")
    assert detected_confirm is not None
    assert "是否繼續？ [Y/n]" in detected_confirm

    # 測試純完工文字（不應誤判為問題）
    text_done = "測試通過！所有 12 個單元測試均為綠燈。\n代碼已完成重構。"
    assert detect_question_or_confirmation(text_done, status="idle") is None

    # 測試 Herdr blocked 狀態（即使無特定文字，亦需視為確認中）
    detected_blocked = detect_question_or_confirmation("", status="blocked")
    assert detected_blocked is not None


def test_extract_completion_summary():
    long_output = "\n".join([f"Step {i}: executed successfully" for i in range(100)])
    summary = extract_completion_summary(long_output)
    assert "Step 99: executed successfully" in summary


@patch("scripts.herdr_coordinator.run_herdr_cmd")
def test_list_herdr_agents(mock_cmd):
    mock_response = MagicMock()
    mock_response.returncode = 0
    mock_response.stdout = json.dumps({
        "result": {
            "agents": [
                {"agent": "agy", "pane_id": "w1:p1", "agent_status": "idle"},
                {"agent": "claude", "pane_id": "w1:p2", "agent_status": "working"},
            ]
        }
    })
    mock_cmd.return_value = mock_response

    agents = list_herdr_agents()
    assert len(agents) == 2
    assert agents[0]["agent"] == "agy"
    assert agents[1]["agent_status"] == "working"


@patch("scripts.herdr_coordinator.run_herdr_cmd")
def test_get_herdr_agent(mock_cmd):
    mock_response = MagicMock()
    mock_response.returncode = 0
    mock_response.stdout = json.dumps({
        "result": {
            "agent": {"agent": "agy", "pane_id": "wZ:p2", "agent_status": "idle"}
        }
    })
    mock_cmd.return_value = mock_response

    info = get_herdr_agent("agy")
    assert info is not None
    assert info["pane_id"] == "wZ:p2"
    assert info["agent_status"] == "idle"


@patch("scripts.herdr_coordinator.run_herdr_cmd")
def test_read_herdr_agent_visible(mock_cmd):
    mock_response = MagicMock()
    mock_response.returncode = 0
    mock_response.stdout = "Terminal visible lines here"
    mock_cmd.return_value = mock_response

    out = read_herdr_agent_visible("agy", lines=50)
    assert "Terminal visible lines here" in out
    mock_cmd.assert_called_with(["agent", "read", "agy", "--source", "visible", "--lines", "50"])


@patch("scripts.herdr_coordinator.run_herdr_cmd")
def test_send_herdr_keys(mock_cmd):
    mock_response = MagicMock()
    mock_response.returncode = 0
    mock_response.stdout = json.dumps({"result": {}})
    mock_cmd.return_value = mock_response

    res = send_herdr_keys("agy", "選項 1\n")
    assert res["success"] is True
    mock_cmd.assert_called_with(["agent", "send-keys", "agy", "選項 1\n"])


@patch("scripts.herdr_coordinator.run_herdr_cmd")
def test_submit_herdr_prompt(mock_cmd):
    mock_response = MagicMock()
    mock_response.returncode = 0
    mock_response.stdout = json.dumps({"result": {}})
    mock_cmd.return_value = mock_response

    res = submit_herdr_prompt("agy", "執行單元測試")
    assert res["success"] is True
    mock_cmd.assert_called_with(["agent", "prompt", "agy", "執行單元測試"])


@patch("scripts.herdr_coordinator.get_herdr_agent", return_value=None)
@patch("scripts.herdr_coordinator.submit_herdr_prompt")
def test_dispatch_task_no_watch(mock_submit, _mock_get):
    mock_submit.return_value = {"success": True}

    res = dispatch_task(
        agent="agy",
        prompt="請分析專案依賴",
        no_watch=True,
    )
    assert res["success"] is True
    assert "watch_task" not in res
    mock_submit.assert_called_once()
    prompt_arg = mock_submit.call_args[0][1]
    assert COORDINATION_RULE in prompt_arg


@patch("scripts.herdr_coordinator.get_herdr_agent", return_value=None)
@patch("task_manager.TaskManager.spawn")
@patch("scripts.herdr_coordinator.submit_herdr_prompt")
def test_dispatch_task_with_watch(mock_submit, mock_spawn, _mock_get):
    mock_submit.return_value = {"success": True}
    mock_spawn.return_value = {"task_id": "task_20261111_120000", "pid": 12345}

    res = dispatch_task(
        agent="coder",
        prompt="修復登入驗證錯誤",
        no_watch=False,
        interval=2.0,
    )
    assert res["success"] is True
    assert res["watch_task"]["task_id"] == "task_20261111_120000"
    mock_spawn.assert_called_once()


@patch("scripts.herdr_coordinator.submit_herdr_prompt")
@patch("scripts.herdr_coordinator.send_herdr_keys")
def test_relay_answer(mock_send_keys, mock_submit_prompt):
    mock_submit_prompt.return_value = {"success": True}
    mock_send_keys.return_value = {"success": True}

    # 文字答覆 -> 應調用 submit_herdr_prompt
    res = relay_answer("agy", "選項 2: 雲端備份")
    assert res["success"] is True
    mock_submit_prompt.assert_called_once_with("agy", "選項 2: 雲端備份")

    # 單一控制鍵 -> 應調用 send_herdr_keys
    res_key = relay_answer("agy", "Enter")
    assert res_key["success"] is True
    mock_send_keys.assert_called_once_with("agy", "Enter")


@patch("scripts.herdr_coordinator._push_pending_action")
@patch("scripts.herdr_coordinator.refine_question_for_action_queue", return_value={"formatted_question": "Q1: 採用何種方案？\n選項 1: A\n選項 2: B", "options": ["選項 1: A", "選項 2: B"]})
@patch("scripts.herdr_coordinator.get_herdr_agent", return_value=None)
@patch("scripts.herdr_coordinator._send_unified_app_alert")
def test_notify_question_and_completion(mock_app_alert, _mock_get, _mock_refine, _mock_push):
    mock_app_alert.return_value = True

    # 測試發送提問卡片至統一 App 通道
    ok_q = notify_question("agy", "Q1: 採用何種方案？\n選項 1: A\n選項 2: B")
    assert ok_q is True
    mock_app_alert.assert_called_once()
    kwargs_q = mock_app_alert.call_args.kwargs
    assert "Herdr Agent [agy] 請示主人" in kwargs_q["title"]
    assert "Q1:" in kwargs_q["message"]
    assert "選項 1" in (kwargs_q.get("memory_summary") or "")

    # 測試發送完工通知至統一 App 通道
    mock_app_alert.reset_mock()
    ok_c = notify_completion("agy", "所有程式碼重構完畢，測試全數通過！")
    assert ok_c is True
    mock_app_alert.assert_called_once()
    kwargs_c = mock_app_alert.call_args.kwargs
    assert "Herdr Agent [agy] 任務完成" in kwargs_c["title"]
    assert "所有程式碼重構完畢" in kwargs_c["message"]


@patch("scripts.herdr_coordinator.notify_question")
@patch("scripts.herdr_coordinator.read_herdr_agent_visible")
@patch("scripts.herdr_coordinator.get_herdr_agent")
def test_watch_agent_question_cycle(mock_get, mock_read, mock_notify):
    mock_notify.return_value = True
    mock_get.return_value = {"agent": "agy", "agent_status": "idle"}
    mock_read.return_value = (
        "Q1: 請確認是否覆蓋配置檔？\n"
        "選項 1: 覆蓋\n"
        "選項 2: 保留現狀\n"
    )

    # 執行 2 次迭代，驗證提問偵測有被觸發，且在相同提問時不重複發送 notification
    res = watch_agent("agy", interval=0.01, max_iterations=2, start_grace_seconds=0.0)
    assert res["status"] == "max_iterations_reached"
    # notify_question 應該只被調用 1 次（防重複通知）
    assert mock_notify.call_count == 1


@patch("scripts.herdr_coordinator.notify_completion")
@patch("scripts.herdr_coordinator.read_herdr_agent_visible")
@patch("scripts.herdr_coordinator.get_herdr_agent")
def test_watch_agent_completion_cycle(mock_get, mock_read, mock_notify):
    mock_notify.return_value = True

    # 模擬 2 個輪詢 tick：
    # Tick 1: Agent working
    # Tick 2: Agent idle (無提問，完工)
    mock_get.side_effect = [
        {"agent": "agy", "agent_status": "working"},
        {"agent": "agy", "agent_status": "idle"},
    ]
    mock_read.return_value = "測試通過！已將修正推播至主分支。\n所有功能驗證完畢。"

    res = watch_agent("agy", interval=0.01, start_grace_seconds=0.0)
    assert res["status"] == "completed"
    assert "測試通過" in res["summary"]
    mock_notify.assert_called_once()


from scripts.herdr_coordinator import main


@patch("scripts.herdr_coordinator.list_herdr_agents")
def test_cli_list(mock_list, capsys):
    mock_list.return_value = [{"agent": "agy", "agent_status": "idle", "pane_id": "w1:p1"}]
    with patch.object(sys, "argv", ["herdr_coordinator.py", "list"]):
        main()
    captured = capsys.readouterr()
    assert "agy" in captured.out
    assert "idle" in captured.out


@patch("scripts.herdr_coordinator.dispatch_task")
def test_cli_dispatch(mock_dispatch):
    mock_dispatch.return_value = {"success": True}
    with patch.object(sys, "argv", ["herdr_coordinator.py", "dispatch", "--agent", "agy", "--prompt", "測試任務", "--no-watch"]):
        main()
    mock_dispatch.assert_called_once_with(
        agent="agy",
        prompt="測試任務",
        name=None,
        no_watch=True,
        interval=3.0,
        ttl_minutes=120,
        criteria=None,
        max_retries=3,
        batch_id=None,
        batch_total=None,
        auto_review=True,
        force=False,
    )


@patch("scripts.herdr_coordinator.relay_answer")
def test_cli_relay(mock_relay):
    mock_relay.return_value = {"success": True}
    with patch.object(sys, "argv", ["herdr_coordinator.py", "relay", "--agent", "agy", "--answer", "選項 1"]):
        main()
    mock_relay.assert_called_once_with(
        agent="agy",
        answer="選項 1",
    )


@patch("scripts.herdr_coordinator.watch_agent")
def test_cli_watch(mock_watch):
    mock_watch.return_value = {"status": "completed"}
    with patch.object(sys, "argv", ["herdr_coordinator.py", "watch", "--agent", "agy", "--interval", "1.5"]):
        main()
    mock_watch.assert_called_once_with(
        agent="agy",
        name=None,
        interval=1.5,
        timeout=None,
        task_prompt=None,
        criteria=None,
        max_retries=3,
        baseline_lines=0,
        batch_id=None,
        batch_total=None,
        auto_review=True,
    )


def test_read_session_turns_agy_baseline(tmp_path):
    from scripts.herdr_coordinator import read_session_turns

    log_file = tmp_path / "transcript_full.jsonl"
    lines = [
        json.dumps({"type": "USER_INPUT", "content": "old prompt"}),
        json.dumps({"type": "PLANNER_RESPONSE", "content": "old reply"}),
        json.dumps({"type": "USER_INPUT", "content": "new prompt"}),
        json.dumps(
            {
                "type": "PLANNER_RESPONSE",
                "content": "new reply done",
                "tool_calls": [{"name": "run_command"}],
            }
        ),
    ]
    log_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    with patch("scripts.herdr_coordinator.get_herdr_agent", return_value=None), \
         patch("scripts.herdr_coordinator.resolve_session_log_path", return_value=("agy", log_file)):
        res = read_session_turns("agy", baseline_lines=2)

    assert res["agent_kind"] == "agy"
    assert res["total_lines"] == 4
    assert res["user_inputs"] == ["new prompt"]
    assert res["latest_reply"] == "new reply done"
    assert "run_command" in res["tool_calls"]


def test_read_session_turns_omp_baseline(tmp_path):
    from scripts.herdr_coordinator import read_session_turns

    log_file = tmp_path / "omp_session.jsonl"
    lines = [
        json.dumps({"type": "session", "id": "s1"}),
        json.dumps(
            {
                "type": "message",
                "message": {"role": "user", "content": [{"type": "text", "text": "fix bug"}]},
            }
        ),
        json.dumps(
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "bug fixed"}],
                },
            }
        ),
        json.dumps(
            {
                "type": "message",
                "message": {"role": "toolResult", "toolName": "edit_file", "isError": False},
            }
        ),
    ]
    log_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    with patch("scripts.herdr_coordinator.get_herdr_agent", return_value=None), \
         patch("scripts.herdr_coordinator.resolve_session_log_path", return_value=("omp", log_file)):
        res = read_session_turns("omp-worker", baseline_lines=1)

    assert res["agent_kind"] == "omp"
    assert res["total_lines"] == 4
    assert res["user_inputs"] == ["fix bug"]
    assert res["latest_reply"] == "bug fixed"
    assert "edit_file" in res["tool_calls"]


@patch("scripts.herdr_coordinator.get_herdr_agent")
def test_dispatch_task_busy_guard(mock_get):
    mock_get.return_value = {"agent": "agy-worker", "agent_status": "working"}
    res = dispatch_task("agy-worker", "new task")
    assert res["success"] is False
    assert res["error"] == "agent_busy"


@patch("scripts.herdr_coordinator.notify_completion")
@patch("scripts.herdr_coordinator.record_task_to_history_and_memory")
@patch("scripts.herdr_coordinator.submit_herdr_prompt")
@patch("scripts.herdr_coordinator.review_worker_output")
@patch("scripts.herdr_coordinator.collect_workspace_evidence")
@patch("scripts.herdr_coordinator.read_session_turns")
@patch("scripts.herdr_coordinator.read_herdr_agent_visible", return_value="")
@patch("scripts.herdr_coordinator.get_herdr_agent")
def test_watch_agent_review_reject_then_pass(
    mock_get,
    _mock_read_visible,
    mock_turns,
    mock_evidence,
    mock_review,
    mock_submit,
    mock_record,
    mock_notify,
):
    mock_get.side_effect = [
        {"agent": "agy", "agent_status": "working", "cwd": "/tmp/repo"},
        {"agent": "agy", "agent_status": "idle", "cwd": "/tmp/repo"},
        {"agent": "agy", "agent_status": "working", "cwd": "/tmp/repo"},
        {"agent": "agy", "agent_status": "idle", "cwd": "/tmp/repo"},
    ]
    mock_turns.return_value = {
        "latest_reply": "fixed attempt",
        "total_lines": 8,
        "log_path": "/tmp/log",
        "tool_calls": ["pytest"],
    }
    mock_evidence.return_value = "M app.py"
    mock_review.side_effect = [
        {"verdict": "REJECT", "summary": "missing tests", "feedback": "Add unit tests"},
        {"verdict": "PASS", "summary": "tests added and passing", "feedback": ""},
    ]
    mock_submit.return_value = {"success": True}
    mock_notify.return_value = True

    res = watch_agent(
        "agy",
        interval=0.01,
        start_grace_seconds=0.0,
        task_prompt="implement feature",
        max_retries=3,
        auto_review=True,
    )

    assert res["status"] == "completed"
    assert res["retries_used"] == 1
    mock_submit.assert_called_once()
    assert "Add unit tests" in mock_submit.call_args[0][1]
    mock_record.assert_called_once()
    mock_notify.assert_called_once()


def test_update_batch_progress(tmp_path):
    from scripts.herdr_coordinator import update_batch_progress

    with patch("scripts.herdr_coordinator.BASE_DIR", tmp_path):
        b1 = update_batch_progress("batch-1", "agy-1", "Task 1", "completed", "done 1", batch_total=2)
        assert b1 is not None
        assert b1["total"] == 2
        assert len(b1["tasks"]) == 1

        b2 = update_batch_progress("batch-1", "agy-2", "Task 2", "completed", "done 2", batch_total=2)
        assert b2 is not None
        assert len(b2["tasks"]) == 2
        assert (tmp_path / "data" / "herdr_batches.json").exists()


def test_memory_manager_append_jsonl_locked(tmp_path):
    from memory_manager import MemoryManager

    mm = MemoryManager()
    jsonl_file = tmp_path / "history.jsonl"
    mm._append_jsonl_locked(jsonl_file, {"role": "user", "content": "hello"})
    mm._append_jsonl_locked(jsonl_file, {"role": "assistant", "content": "world"})

    lines = jsonl_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["content"] == "hello"
    assert json.loads(lines[1])["content"] == "world"


def test_resolve_workspace_label_and_refine_question_success():
    from scripts.herdr_coordinator import (
        notify_question,
        refine_question_for_action_queue,
        resolve_workspace_label,
    )

    info = {"agent": "agy", "pane_id": "w13:p1", "cwd": "/Users/demo/Workspace/market-ticker"}
    assert resolve_workspace_label("w13:p1", agent_info=info) == "market-ticker · agy · w13:p1"

    fake_parsed = {
        "summary": "平行抓取重構已完成測試，需確認是否重啟服務",
        "question": "是否立即重啟線上報價服務？",
        "options": ["選項 1：立即重啟服務套用", "選項 2：稍後手動重啟"],
    }
    with patch("common.stateless_llm.run_stateless_json", return_value=fake_parsed):
        refined = refine_question_for_action_queue("market-ticker · agy · w13:p1", "Q1: 請選擇\n選項 1: A\n選項 2: B")

    assert "【背景】平行抓取重構已完成測試" in refined["formatted_question"]
    assert "是否立即重啟線上報價服務？" in refined["formatted_question"]
    assert refined["options"] == ["選項 1：立即重啟服務套用", "選項 2：稍後手動重啟"]

    with patch("scripts.herdr_coordinator.get_herdr_agent", return_value=info), \
         patch("scripts.herdr_coordinator.refine_question_for_action_queue", return_value=refined), \
         patch("scripts.herdr_coordinator._push_pending_action") as mock_push, \
         patch("scripts.herdr_coordinator._send_unified_app_alert", return_value=True):
        ok = notify_question("w13:p1", "raw question", name="自訂任務名稱")

    assert ok is True
    mock_push.assert_called_once_with(
        agent="w13:p1",
        title="market-ticker · agy · w13:p1",
        question_text=refined["formatted_question"],
        options=refined["options"],
        question_items=refined.get("question_items") or [],
    )


def test_refine_question_for_action_queue_fallback_on_timeout():
    import subprocess
    from scripts.herdr_coordinator import refine_question_for_action_queue

    raw = "目前已完成單元測試\nQ1: 請選擇部署方式\n選項 1: 直接推上 main\n選項 2: 僅留本機測試"
    with patch("common.stateless_llm.run_stateless_json", side_effect=subprocess.TimeoutExpired("agy", 12)):
        res = refine_question_for_action_queue("market-ticker · agy · w13:p1", raw)

    assert "目前已完成單元測試" in res["formatted_question"]
    assert res["options"] == ["選項 1: 直接推上 main", "選項 2: 僅留本機測試"]


def test_notify_question_supervisor_auto_answer():
    """當工人提問屬於常規工程驗證（auto_answer 非空）時，監工應自動 relay 代答而不打擾主人。"""
    from scripts.herdr_coordinator import notify_question

    info = {"agent": "agy", "pane_id": "w13:p1", "cwd": "/Users/demo/Workspace/market-ticker"}
    refined_auto = {
        "formatted_question": "是否執行 pytest 驗證？",
        "options": [],
        "auto_answer": "請直接執行 pytest 並確認全綠",
    }
    with patch("scripts.herdr_coordinator.get_herdr_agent", return_value=info), \
         patch("scripts.herdr_coordinator.refine_question_for_action_queue", return_value=refined_auto), \
         patch("scripts.herdr_coordinator.relay_answer", return_value={"success": True}) as mock_relay, \
         patch("scripts.herdr_coordinator._push_pending_action") as mock_push, \
         patch("scripts.herdr_coordinator._send_unified_app_alert") as mock_alert:
        ok = notify_question("w13:p1", "請問是否要跑 pytest？", task_prompt="重構報價服務")

    assert ok is True
    mock_relay.assert_called_once_with("w13:p1", "請直接執行 pytest 並確認全綠")
    mock_alert.assert_not_called()
    assert mock_push.call_args.kwargs["status"] == "working"



def test_refine_task_requirement_prefers_llm_title_over_custom_name():
    from scripts.herdr_coordinator import refine_task_requirement_for_action_queue

    mock_llm = {
        "task_title": "實作背景自動派工與置頂排程",
        "task_summary": "- 依額度與閒置自動觸發派工\n- 支援置頂優先與熔斷退場",
    }
    with patch("scripts.herdr_coordinator._refine_via_local_gateway", return_value=mock_llm):
        res = refine_task_requirement_for_action_queue(
            "personal-assistant-prod · omp · w16:p1",
            "請實作額度充裕閒置自動派工排程",
            custom_name="MacMiniAssistant · 額度充裕閒置自動派工排程",
        )
    assert res["task_title"] == "實作背景自動派工與置頂排程"

    with patch("scripts.herdr_coordinator._refine_via_local_gateway", side_effect=RuntimeError("gateway down")):
        fallback_res = refine_task_requirement_for_action_queue(
            "personal-assistant-prod · omp · w16:p1",
            "請實作額度充裕閒置自動派工排程",
            custom_name="MacMiniAssistant · 額度充裕閒置自動派工排程",
        )
    assert fallback_res["task_title"] == "額度充裕閒置自動派工排程"


def test_push_and_upsert_pending_action_preserve_llm_task_title(tmp_path, monkeypatch):
    import json
    import urllib.request
    import main as app_main
    from scripts.herdr_coordinator import summarize_task_title

    assert summarize_task_title("新增 LB 節點停用隔離與持久化") == "新增 LB 節點停用隔離與持久化"
    assert summarize_task_title("為 market-ticker 專案實作：日期切換鎖定") == "日期切換鎖定"

    captured_payloads = []

    class _DummyResp:
        def read(self):
            return b'{"ok":true}'

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def _fake_urlopen(req, timeout=5):
        captured_payloads.append(json.loads(req.data.decode("utf-8")))
        return _DummyResp()

    monkeypatch.setattr("scripts.herdr_coordinator._get_assistant_endpoint_config", lambda: (8899, "test-key"))
    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    _REAL_PUSH_PENDING_ACTION(
        agent="gw-node-toggle",
        title="gemini-ai-gateway · omp · w1:p1",
        question_text="🔨 任務已派發，工人啟動執行中...",
        status="working",
        task_prompt="請先閱讀專案內的 README.md 與 design-doc.md，完成 Backlog 提案任務",
        task_title="新增 LB 節點停用隔離與持久化",
    )
    assert len(captured_payloads) == 1
    assert captured_payloads[0]["task_title"] == "新增 LB 節點停用隔離與持久化"

    pending_file = tmp_path / "pending_actions.json"
    monkeypatch.setattr(app_main, "_pending_actions_file", lambda: pending_file)
    created = app_main._upsert_pending_action(
        agent="gw-node-toggle",
        title="gemini-ai-gateway · omp · w1:p1",
        question="🔨 任務已派發，工人啟動執行中...",
        status="working",
        task_prompt="請先閱讀專案內的 README.md 與 design-doc.md，完成 Backlog 提案任務",
        task_title="新增 LB 節點停用隔離與持久化",
    )
    assert created["task_title"] == "新增 LB 節點停用隔離與持久化"

    updated = app_main._upsert_pending_action(
        agent="gw-node-toggle",
        title="gemini-ai-gateway · omp · w1:p1",
        question="✅ 任務已完成",
        status="completed",
    )
    assert updated["task_title"] == "新增 LB 節點停用隔離與持久化"


def test_title_single_source_of_truth_and_immutability(tmp_path, monkeypatch):
    import urllib.request
    import main as app_main
    from scripts.herdr_coordinator import (
        dispatch_task,
        refine_task_requirement_for_action_queue,
        summarize_task_title,
    )

    # 1. Backlog 模板前綴（含新版帶提案 ID 格式與舊版格式）應被乾淨剝除，萃取出純標題
    backlog_prompt = "請執行 Backlog 提案任務（專案：`@personal-assistant-prod`）：[deadbeef1234] **修復督工卡片標題錯亂**\n- 提案 ID：`deadbeef1234`\n- 嚴禁在主對話直接修改業務程式碼或自行實作，必須立即調用 `herdr-coordinator` 技能。"
    assert summarize_task_title(backlog_prompt) == "修復督工卡片標題錯亂"
    legacy_backlog_prompt = "請執行 Backlog 提案任務（專案：`@personal-assistant-prod`）：**修復督工卡片標題錯亂**\n\n【背景脈絡與定案規格】\n細節"
    assert summarize_task_title(legacy_backlog_prompt) == "修復督工卡片標題錯亂"
    # 2. explicit_task_title 優先於 LLM 與 custom_name
    with patch("scripts.herdr_coordinator._refine_via_local_gateway", return_value={"task_title": "LLM 猜測標題", "task_summary": "- 重點"}):
        refined = refine_task_requirement_for_action_queue(
            "personal-assistant-prod · omp · w1:p1",
            backlog_prompt,
            custom_name="自動派工 · personal-assistant-prod · 截斷標題",
            explicit_task_title="修復督工卡片標題錯亂",
        )
    assert refined["task_title"] == "修復督工卡片標題錯亂"

    # 3. _push_pending_action 未傳 task_title 時，不從 task_prompt 捏造覆蓋
    captured = []

    class _DummyResp:
        def read(self):
            return b'{"ok":true}'
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    monkeypatch.setattr("scripts.herdr_coordinator._get_assistant_endpoint_config", lambda: (8899, "test-key"))
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=5: (captured.append(json.loads(req.data.decode("utf-8"))), _DummyResp())[1])

    _REAL_PUSH_PENDING_ACTION(
        agent="omp-poll-test",
        title="personal-assistant-prod · omp · w2:p1",
        question_text="🔨 工人正在執行任務...",
        status="working",
        task_prompt="另一段不同的輪詢 Prompt",
    )
    assert "task_title" not in captured[-1]

    # 4. _upsert_pending_action 同一輪進行中任務已確立 task_title 時不可被後續進度更新覆蓋
    pending_file = tmp_path / "pending_actions.json"
    monkeypatch.setattr(app_main, "_pending_actions_file", lambda: pending_file)
    app_main._upsert_pending_action(
        agent="omp-poll-test",
        title="personal-assistant-prod · omp · w2:p1",
        question="🔨 任務已派發",
        status="working",
        task_prompt="初始需求",
        task_title="原始定案標題",
    )
    polled = app_main._upsert_pending_action(
        agent="omp-poll-test",
        title="personal-assistant-prod · omp · w2:p1",
        question="🔨 工人正在執行任務...",
        status="working",
        task_prompt="被重寫的輪詢 Prompt",
        task_title="企圖覆蓋的錯誤標題",
    )
    assert polled["task_title"] == "原始定案標題"

    # 5. dispatch_task 傳遞 --task-title 給 watch 子進程
    with patch("scripts.herdr_coordinator.get_herdr_agent", return_value={"agent": "omp-1", "agent_status": "idle", "pane_id": "w3:p1", "cwd": str(tmp_path)}), \
         patch("scripts.herdr_coordinator.submit_herdr_prompt", return_value={"success": True}), \
         patch("scripts.herdr_coordinator._refine_via_local_gateway", return_value=None), \
         patch("task_manager.TaskManager.spawn", return_value={"task_id": "t1"}) as mock_spawn:
        disp_res = dispatch_task(agent="omp-1", prompt=backlog_prompt, task_title="修復督工卡片標題錯亂")
    assert disp_res["success"] is True
    assert disp_res["task_title"] == "修復督工卡片標題錯亂"
    spawn_args = mock_spawn.call_args.kwargs["args"]
    assert "--task-title" in spawn_args
    assert spawn_args[spawn_args.index("--task-title") + 1] == "修復督工卡片標題錯亂"

def test_detect_question_ignores_working_and_stale_scrollback():
    stale_top = "\n".join([f"Q1: 舊問題 {i}？" for i in range(5)] + [f"普通輸出行 {i}" for i in range(35)])
    assert detect_question_or_confirmation(stale_top, status="idle") is None
    assert detect_question_or_confirmation("Q1: 新問題？", status="working") is None

    from scripts.herdr_coordinator import _summarize_fallback_question
    long_raw = "\n".join([f"步驟 {i} 說明..." for i in range(20)] + ["請問要採用選項 1 還是選項 2？"])
    short = _summarize_fallback_question(long_raw)
    assert len(short) <= 140
    assert "選項 1" in short


def test_read_session_turns_extracts_ask_tools_for_agy_and_omp(tmp_path):
    from scripts.herdr_coordinator import read_session_turns, _detect_question_for_watch

    agy_log = tmp_path / "agy_transcript.jsonl"
    agy_log.write_text(
        "\n".join([
            json.dumps({"type": "PLANNER_RESPONSE", "content": "舊問句？"}),
            json.dumps({
                "type": "PLANNER_RESPONSE",
                "tool_calls": [{
                    "name": "ask_question",
                    "arguments": {"questions": [{"question": "要採用方案 A 還是 B？", "options": ["方案 A", "方案 B"]}]},
                }],
            }),
        ]),
        encoding="utf-8",
    )
    info_agy = {"agent": "agy", "agent_session": {"agent": "agy", "kind": "path", "value": str(agy_log)}}
    with patch("scripts.herdr_coordinator.resolve_session_log_path", return_value=("agy", agy_log)):
        turns_agy = read_session_turns("agy", agent_info=info_agy, baseline_lines=1)
        assert len(turns_agy["pending_questions"]) == 1
        assert "Q1: 要採用方案 A 還是 B？" in turns_agy["pending_questions"][0]
        assert "選項 1: 方案 A" in turns_agy["pending_questions"][0]

        # 終端機捲軸殘留舊文字時，應優先回傳日誌中的 ask_question 而非舊畫面
        detected = _detect_question_for_watch(
            "agy", "捲軸舊問題？\n一般輸出", info_agy, baseline_lines=1, status="idle"
        )
        assert detected is not None
        assert "要採用方案 A 還是 B？" in detected

    omp_log = tmp_path / "omp_session.jsonl"
    omp_log.write_text(
        "\n".join([
            json.dumps({"type": "message", "message": {"role": "user", "content": "開始"}}),
            json.dumps({
                "type": "message",
                "message": {
                    "role": "assistant",
                    "content": [{
                        "type": "toolCall",
                        "name": "ask",
                        "arguments": {"question": "確認部署到 production 嗎？", "options": ["確認", "取消"]},
                    }],
                },
            }),
        ]),
        encoding="utf-8",
    )
    info_omp = {"agent": "omp", "agent_session": {"agent": "omp", "kind": "path", "value": str(omp_log)}}
    turns_omp = read_session_turns("omp-worker", agent_info=info_omp, baseline_lines=1)
    assert len(turns_omp["pending_questions"]) == 1
    assert "確認部署到 production 嗎？" in turns_omp["pending_questions"][0]

    # 即使終端機捲軸停在舊問題上，只要日誌有路徑且無新提問，就不應誤報；但 [Y/n] 仍要抓到
    omp_done_log = tmp_path / "omp_done.jsonl"
    omp_done_log.write_text(
        "\n".join([
            json.dumps({"type": "message", "message": {"role": "user", "content": "舊問句？"}}),
            json.dumps({"type": "message", "message": {"role": "assistant", "content": [{"type": "text", "text": "已全部完成。"}]}}),
        ]),
        encoding="utf-8",
    )
    info_done = {"agent": "omp", "agent_session": {"agent": "omp", "kind": "path", "value": str(omp_done_log)}}
    assert _detect_question_for_watch(
        "omp-worker", "捲軸舊問題：請問要怎麼處理？\n正常輸出", info_done, baseline_lines=1, status="idle"
    ) is None
    assert _detect_question_for_watch(
        "omp-worker", "Proceed with overwrite? [Y/n]", info_done, baseline_lines=1, status="idle"
    ) is not None


def test_record_task_to_history_and_memory_logs_chat_bubble_by_default():
    from scripts.herdr_coordinator import record_task_to_history_and_memory

    with patch("memory_manager.memory_manager.log_interaction") as mock_log, \
         patch("urllib.request.urlopen") as mock_urlopen:
        mock_resp = MagicMock()
        mock_resp.__enter__.return_value = mock_resp
        mock_urlopen.return_value = mock_resp

        record_task_to_history_and_memory(
            agent="w16:p1",
            display_title="gemini-ai-gateway · Release v0.1.0",
            task_prompt="發布 v0.1.0",
            summary="✅ 完成項目\n- 已建立 v0.1.0 Release",
            log_path="/tmp/session.jsonl",
        )

    mock_log.assert_called_once()
    args, kwargs = mock_log.call_args
    assert args[0] == ""
    assert "📋 **gemini-ai-gateway · Release v0.1.0** 任務完成" in args[1]
    assert "✅ 完成項目" in args[1]
    assert kwargs["actions"] == ["herdr_coordinator (w16:p1)", "session_log: /tmp/session.jsonl"]
    assert kwargs["metadata"] == {
        "task_name": "Release v0.1.0",
        "task_status": "ok",
        "exit_code": 0,
    }



def test_spawn_herdr_agent_and_retry_and_close(tmp_path):
    from scripts.herdr_coordinator import spawn_herdr_agent, close_herdr_pane

    tab_ok = MagicMock(returncode=0, stdout=json.dumps({
        "result": {"root_pane": {"pane_id": "w20:p1", "tab_id": "w20:t1"}}
    }), stderr="")
    start_fail = MagicMock(returncode=1, stdout="", stderr="prompt eaten")
    ctrl_c = MagicMock(returncode=0, stdout="", stderr="")
    start_ok = MagicMock(returncode=0, stdout=json.dumps({"result": {"agent": {"pane_id": "w20:p1"}}}), stderr="")
    close_ok = MagicMock(returncode=0, stdout=json.dumps({"result": {}}), stderr="")

    with patch("scripts.herdr_coordinator.time.sleep"), \
         patch("scripts.herdr_coordinator.run_herdr_cmd", side_effect=[tab_ok, start_fail, ctrl_c, start_ok]) as mock_cmd:
        res = spawn_herdr_agent(cwd=str(tmp_path), label="my_task", kind="omp", model="M/test", thinking="high")
    assert res["success"] is True
    assert res["agent"] == "my_task"
    assert res["pane_id"] == "w20:p1"
    assert res["ephemeral"] is True
    # 應包含停用 oh-my-zsh 更新的環境變數與重試 C-c
    first_call = mock_cmd.call_args_list[0][0][0]
    assert "DISABLE_AUTO_UPDATE=true" in first_call
    assert "DISABLE_UPDATE_PROMPT=true" in first_call
    assert mock_cmd.call_args_list[2][0][0] == ["pane", "send-keys", "w20:p1", "C-c"]

    # 兩次啟動皆失敗時應自動關閉暫時分頁
    with patch("scripts.herdr_coordinator.time.sleep"), \
         patch("scripts.herdr_coordinator.run_herdr_cmd", side_effect=[tab_ok, start_fail, ctrl_c, start_fail, close_ok]) as mock_cmd2:
        res_fail = spawn_herdr_agent(cwd=str(tmp_path), label="bad_task", kind="omp")
    assert res_fail["success"] is False
    assert mock_cmd2.call_args_list[-1][0][0] == ["pane", "close", "w20:p1"]

    # close_herdr_pane 空值檢查
    assert close_herdr_pane("")["success"] is False


def test_spawn_and_dispatch_marks_ephemeral_and_cleans_up_on_dispatch_error(tmp_path):
    from scripts.herdr_coordinator import spawn_and_dispatch

    fake_spawn = {
        "success": True,
        "agent": "proj-omp-123456",
        "pane_id": "w21:p2",
        "tab_id": "w21:t2",
        "cwd": str(tmp_path),
        "kind": "omp",
        "ephemeral": True,
    }
    with patch("scripts.herdr_coordinator.spawn_herdr_agent", return_value=fake_spawn), \
         patch("scripts.herdr_coordinator.dispatch_task", return_value={"success": True, "agent": "proj-omp-123456"}) as mock_disp:
        res = spawn_and_dispatch(cwd=str(tmp_path), prompt="跑測試", label="proj-test")
    assert res["success"] is True
    assert res["spawned"] is True
    assert mock_disp.call_args.kwargs["ephemeral"] is True
    assert mock_disp.call_args.kwargs["pane_id"] == "w21:p2"
    assert mock_disp.call_args.kwargs["cwd"] == str(tmp_path)

    # dispatch 失敗時應自動關閉剛剛開啟的 pane
    with patch("scripts.herdr_coordinator.spawn_herdr_agent", return_value=fake_spawn), \
         patch("scripts.herdr_coordinator.dispatch_task", return_value={"success": False, "error": "boom"}), \
         patch("scripts.herdr_coordinator.close_herdr_pane") as mock_close:
        res_err = spawn_and_dispatch(cwd=str(tmp_path), prompt="跑測試")
    assert res_err["success"] is False
    mock_close.assert_called_once_with("w21:p2")


def test_objective_review_precheck_and_fast_reject():
    from scripts.herdr_coordinator import _objective_review_precheck, review_worker_output

    assert _objective_review_precheck("pytest: 2 failed, 10 passed") is not None
    assert _objective_review_precheck("pytest: 0 failed, 12 passed") is None
    assert _objective_review_precheck("BUILD SUCCEEDED") is None
    assert _objective_review_precheck("BUILD FAILED with exit code 65") is not None

    # 客觀檢核失敗時不呼叫 agy -p，直接快速 REJECT
    with patch("scripts.herdr_coordinator.subprocess.run") as mock_run:
        res = review_worker_output(
            task_prompt="修復單元測試",
            criteria="pytest 全綠",
            turn_data={"latest_reply": "Traceback (most recent call last):\nAssertionError: boom", "tool_calls": ["bash"]},
        )
    assert res["verdict"] == "REJECT"
    assert "客觀錯誤訊號" in res["feedback"]
    mock_run.assert_not_called()


def test_abort_herdr_task_kills_watch_interrupts_and_closes_pane():
    from scripts.herdr_coordinator import abort_herdr_task

    with patch("task_manager.TaskManager.kill_task", return_value={"success": True}) as mock_kill, \
         patch("scripts.herdr_coordinator.send_herdr_keys", return_value={"success": True}) as mock_keys, \
         patch("scripts.herdr_coordinator.close_herdr_pane", return_value={"success": True}) as mock_close:
        res = abort_herdr_task(
            agent="demo-omp-101010",
            pane_id="w25:p1",
            watch_task_id="task_20261129_101010",
            close_pane=True,
        )
    assert res["success"] is True
    assert res["watch_killed"] is True
    assert res["interrupted"] is True
    assert res["pane_closed"] is True
    mock_kill.assert_called_once_with("task_20261129_101010")
    mock_keys.assert_called_once_with("demo-omp-101010", "C-c")
    mock_close.assert_called_once_with("w25:p1")


def test_get_agy_bin_prefers_local_bin(tmp_path):
    from scripts.herdr_coordinator import get_agy_bin

    fake_home = tmp_path / "home"
    local_agy = fake_home / ".local" / "bin" / "agy"
    local_agy.parent.mkdir(parents=True)
    local_agy.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    local_agy.chmod(0o755)

    with patch("scripts.herdr_coordinator.shutil.which", return_value=None), \
         patch.dict("os.environ", {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}):
        assert get_agy_bin() == str(local_agy)


def test_extract_session_context_metadata_and_push_fields(tmp_path):
    from scripts.herdr_coordinator import extract_session_context_metadata

    omp_log = tmp_path / "2026-11-29T12-00-00_abcd1234efgh.jsonl"
    records = [
        {"type": "session", "id": "abcd1234efgh5678"},
        {"type": "model_change", "provider": "Gemini-GW-LB", "modelId": "gemini-4-hydrogen"},
        {"type": "thinking_level_change", "thinkingLevel": "high"},
        {
            "type": "message",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "已完成三層升級驗證"}],
                "usage": {"totalTokens": 18500},
            },
        },
    ]
    omp_log.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n", encoding="utf-8")

    agent_info = {
        "agent": "omp-worker",
        "agent_session": {"agent": "omp", "kind": "path", "value": str(omp_log)},
    }
    meta = extract_session_context_metadata(agent="omp-worker", agent_info=agent_info)
    assert meta["session_id"] == "abcd1234"
    assert meta["model_name"] == "Gemini-GW-LB/gemini-4-hydrogen"
    assert meta["thinking_level"] == "high"
    assert meta["context_tokens"] == 18500

    # usage.totalTokens 為 0 時依字元數估算 (~total_chars // 3)
    omp_log_zero = tmp_path / "2026-11-29T12-10-00_99887766aabb.jsonl"
    records_zero = [
        {"type": "message", "message": {"role": "user", "content": "x" * 300, "usage": {"totalTokens": 0}}},
    ]
    omp_log_zero.write_text(json.dumps(records_zero[0]) + "\n", encoding="utf-8")
    meta_zero = extract_session_context_metadata(
        agent="omp-worker2",
        agent_info={"agent": "omp", "agent_session": {"agent": "omp", "kind": "path", "value": str(omp_log_zero)}},
    )
    assert meta_zero["session_id"] == "99887766"
    assert meta_zero["context_tokens"] == 100

    # 驗證 _push_pending_action 將四個新欄位送往後端
    captured_payloads = []

    class _FakeResp:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self):
            return b'{"status":"ok"}'

    def _fake_urlopen(req, timeout=5.0):
        captured_payloads.append(json.loads(req.data.decode("utf-8")))
        return _FakeResp()

    with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        _REAL_PUSH_PENDING_ACTION(
            agent="omp-worker",
            title="prod · omp",
            question_text="已完成",
            status="completed",
            session_id=meta["session_id"],
            model_name=meta["model_name"],
            thinking_level=meta["thinking_level"],
            context_tokens=meta["context_tokens"],
        )
    assert len(captured_payloads) == 1
    sent = captured_payloads[0]
    assert sent["session_id"] == "abcd1234"
    assert sent["model_name"] == "Gemini-GW-LB/gemini-4-hydrogen"
    assert sent["thinking_level"] == "high"
    assert sent["context_tokens"] == 18500


def test_backend_upsert_pending_action_preserves_metadata(tmp_path):
    import main as app_main

    with patch.object(app_main.settings, "DATA_DIR", tmp_path):
        first = app_main._upsert_pending_action(
            agent="omp-test",
            title="demo",
            question="執行中",
            status="working",
            session_id="deadbeef",
            model_name="Gemini-GW-LB/gemini-4-hydrogen",
            thinking_level="medium",
            context_tokens=12345,
        )
        assert first["session_id"] == "deadbeef"
        assert first["context_tokens"] == 12345

        # 後續更新未帶 metadata 時保留既有紀錄值
        second = app_main._upsert_pending_action(
            agent="omp-test",
            title="demo",
            question="✅ 完成",
            status="completed",
        )
        assert second["session_id"] == "deadbeef"
        assert second["model_name"] == "Gemini-GW-LB/gemini-4-hydrogen"
        assert second["thinking_level"] == "medium"
        assert second["context_tokens"] == 12345


def test_backend_upsert_pending_action_summarizes_task_title(tmp_path):
    import main as app_main
    from scripts.herdr_coordinator import summarize_task_title

    normal_prompt = "為 gemini-ai-gateway 實作督工抽屜卡片摺疊與需求短標題自動提煉功能，並驗證編譯通過"
    short_title = summarize_task_title(normal_prompt)
    assert short_title == "督工抽屜卡片摺疊與需求短標題自動提煉功能，並驗證編譯通過"
    assert not short_title.endswith("…")
    very_long_prompt = "為 gemini-ai-gateway 實作督工抽屜卡片摺疊與需求短標題自動提煉功能，並驗證編譯與全量測試通過及完整長標題自動截斷保護與多行完整展示機制超長測試補充字元"
    capped_title = summarize_task_title(very_long_prompt)
    assert capped_title.endswith("…")
    assert len(capped_title) <= 60
    with patch.object(app_main.settings, "DATA_DIR", tmp_path):
        card = app_main._upsert_pending_action(
            agent="omp-title",
            title="personal-assistant-prod · omp",
            question="執行中",
            status="working",
            task_prompt=normal_prompt,
        )
        assert card["task_title"] == short_title

        # 後續狀態更新未帶 task_prompt 時保留既有 task_title
        updated = app_main._upsert_pending_action(
            agent="omp-title",
            title="personal-assistant-prod · omp",
            question="✅ 完成",
            status="completed",
        )
        assert updated["task_title"] == short_title


def test_parse_question_items_and_refine_multi_question(tmp_path):
    import main as app_main
    from scripts.herdr_coordinator import _parse_question_items, refine_question_for_action_queue

    raw_multi = (
        "在開始動手修改程式前，請確認以下設計方向：\n\n"
        "Q1: Model 分線的呈現粒度\n"
        " - 選項 1: 保留 model / effort（正規化去掉後綴）\n"
        " - 選項 2: 只按純 model 名稱分線\n\n"
        "Q2: Dashboard 重新設計的版面與功能重點\n"
        " - 選項 1: 保持現有完整圖表與指標，修正分線正規化\n"
        " - 選項 2: 大幅精簡並重組版面\n"
    )
    parsed_items = _parse_question_items(raw_multi)
    assert len(parsed_items) == 2
    assert parsed_items[0]["id"] == "Q1"
    assert "Model 分線" in parsed_items[0]["title"]
    assert len(parsed_items[0]["options"]) == 2
    assert parsed_items[1]["id"] == "Q2"
    assert len(parsed_items[1]["options"]) == 2

    with patch("common.stateless_llm.run_stateless_json", return_value=None):
        refined = refine_question_for_action_queue("gemini-ai-gateway · omp", raw_multi)
    assert len(refined["question_items"]) == 2
    assert refined["question_items"][0]["id"] == "Q1"
    assert refined["question_items"][1]["id"] == "Q2"

    with patch.object(app_main.settings, "DATA_DIR", tmp_path):
        card = app_main._upsert_pending_action(
            agent="omp-multi",
            title="gemini-ai-gateway · omp",
            question=refined["formatted_question"],
            options=refined["options"],
            question_items=refined["question_items"],
            status="waiting_decision",
        )
        assert len(card["question_items"]) == 2
        assert card["question_items"][1]["id"] == "Q2"

        working_card = app_main._upsert_pending_action(
            agent="omp-multi",
            title="gemini-ai-gateway · omp",
            question="🔨 繼續執行中...",
            options=[],
            question_items=[],
            status="working",
        )
        assert working_card["question_items"] == []


def test_refine_task_requirement_and_persist_summary(tmp_path):
    import main as app_main
    from scripts.herdr_coordinator import refine_task_requirement_for_action_queue

    gw_result = {
        "task_title": "重構 Dashboard 模型分線與佈局",
        "task_summary": "- 正規化圖表模型分線，移除後綴\n- 精簡雙欄卡片版面佈局",
    }
    with patch("scripts.herdr_coordinator._refine_via_local_gateway", return_value=gw_result):
        req_meta = refine_task_requirement_for_action_queue(
            "gemini-ai-gateway · omp",
            "幫我重新檢視並重新設計 dashboard 我的 model 分線不需要後面有 retry 或 from medium 這種",
        )

    assert req_meta["task_title"] == "重構 Dashboard 模型分線與佈局"
    assert "正規化圖表模型分線" in req_meta["task_summary"]

    with patch.object(app_main.settings, "DATA_DIR", tmp_path):
        card = app_main._upsert_pending_action(
            agent="omp-req",
            title="gemini-ai-gateway · omp",
            question="執行中",
            status="working",
            task_prompt="原始長需求字串",
            task_title=req_meta["task_title"],
            task_summary=req_meta["task_summary"],
        )
        assert card["task_title"] == "重構 Dashboard 模型分線與佈局"
        assert card["task_summary"] == req_meta["task_summary"]

        # 後續狀態更新未帶 task_summary 時保留既有精煉結果
        updated = app_main._upsert_pending_action(
            agent="omp-req",
            title="gemini-ai-gateway · omp",
            question="✅ 完成",
            status="completed",
        )
        assert updated["task_title"] == "重構 Dashboard 模型分線與佈局"
        assert updated["task_summary"] == req_meta["task_summary"]


def test_refine_task_requirement_prefers_local_gateway_and_api_persists_summary(tmp_path):
    from fastapi.testclient import TestClient
    import main as app_main
    from scripts.herdr_coordinator import refine_task_requirement_for_action_queue

    gw_result = {
        "task_title": "放寬上游逾時並加入 TTL 快取",
        "task_summary": "- 放寬 FinLab 上游請求逾時門檻\n- 新增 180 秒 TTL 與舊快取降級機制",
    }
    with patch("scripts.herdr_coordinator._refine_via_local_gateway", return_value=gw_result) as mock_gw:
        req_meta = refine_task_requirement_for_action_queue(
            "market-ticker · omp",
            "針對 market-ticker 解決部分子服務逾時問題...",
        )
    mock_gw.assert_called_once()
    assert req_meta["task_title"] == "放寬上游逾時並加入 TTL 快取"
    assert "180 秒 TTL" in req_meta["task_summary"]
    orig_data_dir = app_main.settings.DATA_DIR
    app_main.settings.DATA_DIR = tmp_path
    client = TestClient(app_main.app)
    app_main.app.dependency_overrides[app_main.verify_token] = lambda: True
    try:
        resp = client.post("/api/actions/pending", json={
            "agent": "omp-api-summary",
            "title": "market-ticker · omp",
            "question": "🔨 執行中",
            "status": "working",
            "task_prompt": "原始完整需求長文",
            "task_title": req_meta["task_title"],
            "task_summary": req_meta["task_summary"],
            "question_items": [{"id": "Q1", "title": "Q1: 確認方案", "options": ["選項 1: A"]}],
        })
        assert resp.status_code == 200
        action = resp.json()["action"]
        assert action["task_title"] == req_meta["task_title"]
        assert action["task_summary"] == req_meta["task_summary"]
        assert len(action["question_items"]) == 1
    finally:
        app_main.app.dependency_overrides.pop(app_main.verify_token, None)
        app_main.settings.DATA_DIR = orig_data_dir


def test_refine_task_requirement_strips_boilerplate_and_prefers_custom_name():
    from scripts.herdr_coordinator import refine_task_requirement_for_action_queue, summarize_task_title

    prompt_with_boilerplate = (
        "請先閱讀專案根目錄 AGENTS.md 並嚴格遵守所有開發、測試、編譯與打包規範。\n\n"
        "任務目標：優化 iOS App 切換歷史日期時的載入 UX、UI 操作鎖定與請求取消能力。"
    )

    # 1. 本地擷取標題應自動過濾前置規範句，精準抓取真正任務目標
    local_title = summarize_task_title(prompt_with_boilerplate, max_len=28)
    assert "AGENTS.md" not in local_title
    assert "優化 iOS App 切換歷史日期時的載入" in local_title

    # 2. 當模型提煉降級時，若有傳入 custom_name（--name），優先擷取純任務短標題
    with patch("scripts.herdr_coordinator._refine_via_local_gateway", return_value=None):
        req_meta = refine_task_requirement_for_action_queue(
            "market-ticker · omp",
            prompt_with_boilerplate,
            custom_name="market-ticker · 日期切換載入鎖定與取消機制",
        )
    assert req_meta["task_title"] == "日期切換載入鎖定與取消機制"
    assert "AGENTS.md" not in req_meta["task_summary"]

def test_refine_task_requirement_enforces_schema_and_protects_custom_title():
    import json
    import main as app_main
    from unittest.mock import patch
    from scripts.herdr_coordinator import refine_task_requirement_for_action_queue

    captured_payloads = []

    class _FakeResp:
        def __init__(self, body_dict):
            self._raw = json.dumps(body_dict).encode("utf-8")

        def read(self):
            return self._raw

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def _fake_urlopen(req, timeout=20.0):
        captured_payloads.append(json.loads(req.data.decode("utf-8")))
        return _FakeResp({
            "choices": [{
                "message": {
                    "content": json.dumps({
                        "task_title": "請先閱讀專案根目錄 AGENTS.md 並嚴格遵守規範",
                        "task_summary": "- 週末日期自動對齊週五\n- 實作三級 TTL 與 SQLite 快取",
                    }, ensure_ascii=False)
                }
            }]
        })

    with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        res = refine_task_requirement_for_action_queue(
            workspace_label="market-ticker",
            task_prompt="請先閱讀專案根目錄 AGENTS.md 並嚴格遵守所有規範。\n\n任務目標：實作三級快取。",
            custom_name="market-ticker · 三級時效分流與 SQLite 歷史快取",
        )

    assert len(captured_payloads) == 1
    rf = captured_payloads[0].get("response_format") or {}
    assert rf.get("type") == "json_schema"
    assert rf["json_schema"]["schema"]["required"] == ["task_title", "task_summary"]
    assert res["task_title"] == "三級時效分流與 SQLite 歷史快取"
    assert "AGENTS.md" not in res["task_title"]

    sanitized = app_main._summarize_task_title("請先閱讀專案根目錄 AGENTS.md 並嚴格遵守所有開發、測試、服務…")
    assert sanitized == ""


def test_herdr_bubble_title_unifies_with_clean_short_title():
    from scripts.herdr_coordinator import _build_herdr_bubble_title

    boilerplate_prompt = (
        "【排查與修復任務】請先閱讀專案根目錄 AGENTS.md / CLAUDE.md 並嚴守所有規範。\n\n"
        "任務目標：排查並修正每日損益排程通知機器人"
    )
    assert (
        _build_herdr_bubble_title("finlab_assistant · 排查並修正每日損益排程通知機器人", boilerplate_prompt)
        == "排查並修正每日損益排程通知機器人"
    )
    assert (
        _build_herdr_bubble_title("Herdr Agent [finlab-pnl-bot-fix]", boilerplate_prompt)
        == "Herdr · 排查並修正每日損益排程通知機器人"
    )


def test_review_worker_output_uses_stateless_readonly_cli_and_falls_back(tmp_path):
    from unittest.mock import patch
    from scripts.herdr_coordinator import review_worker_output

    turn_data = {
        "latest_reply": "已完成資料表遷移並通過驗證。",
        "tool_calls": ["edit", "bash"],
    }

    # 1. 工作區存在時優先使用獨立無狀態唯讀 CLI 審查（不呼叫主大腦）
    with patch(
        "scripts.herdr_coordinator._invoke_readonly_cli_review",
        return_value={
            "verdict": "REJECT",
            "summary": "- 缺少邊界測試",
            "feedback": "請補上空陣列輸入的單元測試並重新執行 pytest。",
            "notes": "請補上空陣列輸入的單元測試並重新執行 pytest。",
            "reviewed_by": "stateless_readonly_cli",
        },
    ) as mock_cli:
        res = review_worker_output(
            task_prompt="實作資料遷移",
            criteria="需包含完整單元測試",
            turn_data=turn_data,
            agent="omp_1",
            display_title="專案 · 遷移",
            cwd=str(tmp_path),
        )

    mock_cli.assert_called_once()
    assert res["verdict"] == "REJECT"
    assert res["reviewed_by"] == "stateless_readonly_cli"
    assert "單元測試" in res["feedback"]

    # 2. 獨立唯讀 CLI 逾時或失敗時，自動降級至無狀態 Gateway (run_stateless_json)
    with patch("scripts.herdr_coordinator._invoke_readonly_cli_review", return_value=None), \
         patch(
             "common.stateless_llm.run_stateless_json",
             return_value={"verdict": "PASS", "summary": "- 遷移與測試通過", "feedback": ""},
         ) as mock_gw:
        gw_res = review_worker_output(
            task_prompt="實作資料遷移",
            criteria="需包含完整單元測試",
            turn_data=turn_data,
            cwd=str(tmp_path),
        )
    mock_gw.assert_called_once()
    assert gw_res["verdict"] == "PASS"
    assert gw_res["reviewed_by"] == "stateless_gateway_fallback"

    # 3. Gateway 也離線或逾時時，優雅降級為精簡條列回報且不拋出例外
    with patch("scripts.herdr_coordinator._invoke_readonly_cli_review", return_value=None), \
         patch("common.stateless_llm.run_stateless_json", side_effect=RuntimeError("offline")):
        fb_res = review_worker_output(
            task_prompt="實作資料遷移",
            criteria="需包含完整單元測試",
            turn_data=turn_data,
            cwd=str(tmp_path),
        )
    assert fb_res["verdict"] == "PASS"
    assert fb_res["reviewed_by"] == "stateless_fallback"
    assert fb_res["summary"]

def test_refine_question_auto_answer_policy_allows_edits_and_arch_choices():
    import inspect
    from unittest.mock import patch
    from scripts.herdr_coordinator import refine_question_for_action_queue

    src = inspect.getsource(refine_question_for_action_queue)
    assert "檔案修改" in src
    assert "架構選型" in src
    assert "方向不明確" in src

    captured_prompts = []

    def _fake_stateless_json(prompt, **kwargs):
        captured_prompts.append(prompt)
        return {
            "summary": "- 準備寫入日經期貨程式",
            "question": "- 是否修改 fetcher.py 並跑測試？",
            "options": ["確認修改並測試"],
            "question_items": [],
            "auto_answer": "請直接修改並執行測試驗證",
        }

    with patch("common.stateless_llm.run_stateless_json", side_effect=_fake_stateless_json):
        res = refine_question_for_action_queue("market-ticker", "是否套用 fetcher.py 修改並執行 pytest？")

    assert len(captured_prompts) == 1
    assert res.get("auto_answer") == "請直接修改並執行測試驗證"


def test_trigger_brain_completion_report_posts_expected_payload():
    import json

    captured = {}

    class _FakeResp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'{"status": "ok"}'

    def _fake_urlopen(req, timeout=None):
        captured["url"] = req.full_url
        captured["headers"] = dict(req.headers)
        captured["body"] = json.loads(req.data.decode("utf-8"))
        captured["timeout"] = timeout
        return _FakeResp()

    with patch("scripts.herdr_coordinator._get_assistant_endpoint_config", return_value=(8899, "test-secret")), \
         patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        ok = _REAL_TRIGGER_BRAIN_REPORT(
            agent="omp-worker-1",
            display_title="專案 · 測試任務",
            task_prompt="實作完工主動彙報",
            worker_output="✅ 全部測試通過",
            is_error=False,
            timeout_sec=12.0,
            async_fire=False,
        )

    assert ok is True
    assert captured["url"].endswith("/api/internal/brain-event") and ":8899/" in captured["url"]
    assert captured["headers"].get("X-agent-key") == "test-secret"
    assert captured["body"]["event_type"] == "task_summary"
    assert captured["body"]["report_to_chat"] is True
    assert captured["body"]["notify_app"] is True
    assert captured["body"]["task_prompt"] == "實作完工主動彙報"
    assert captured["body"]["worker_output"] == "✅ 全部測試通過"


def test_trigger_brain_completion_report_handles_backend_offline_gracefully():

    with patch("scripts.herdr_coordinator._get_assistant_endpoint_config", return_value=(8899, "")), \
         patch("urllib.request.urlopen", side_effect=ConnectionRefusedError("Connection refused")):
        ok = _REAL_TRIGGER_BRAIN_REPORT(
            agent="omp-worker-1",
            display_title="專案 · 離線容錯",
            task_prompt="測試離線容錯",
            worker_output="完成",
            async_fire=False,
        )
    assert ok is False


def test_finalize_watch_completion_single_and_batch_triggers_brain_report_once(tmp_path):
    from scripts.herdr_coordinator import _finalize_watch_completion

    with patch("scripts.herdr_coordinator.BASE_DIR", tmp_path), \
         patch("scripts.herdr_coordinator.read_session_turns", return_value={"latest_reply": "done", "tool_calls": [], "log_path": ""}), \
         patch("scripts.herdr_coordinator.extract_completion_summary", return_value="完成摘要"), \
         patch("scripts.herdr_coordinator.notify_completion"), \
         patch("scripts.herdr_coordinator.record_task_to_history_and_memory") as mock_record, \
         patch("scripts.herdr_coordinator._push_pending_action") as mock_push, \
         patch("scripts.herdr_coordinator.send_telegram_alert") as mock_tg, \
         patch("scripts.herdr_coordinator.trigger_brain_completion_report") as mock_report:
        # 1. 單任務完工 -> 觸發 1 次主動彙報，且不重複寫入背景回報卡片 (log_to_chat_history=False)
        _finalize_watch_completion(
            agent="omp-single",
            visible_text="done",
            agent_info={"agent": "omp-single", "cwd": str(tmp_path)},
            name="單任務",
            task_prompt="執行單一任務",
            criteria=None,
            baseline_lines=0,
            retries_used=0,
            max_retries=3,
            auto_review=False,
            batch_id=None,
            batch_total=None,
        )
        assert mock_report.call_count == 1
        assert mock_report.call_args.kwargs["agent"] == "omp-single"
        mock_push.assert_called_once()
        mock_record.assert_called_once()
        assert mock_record.call_args.kwargs["log_to_chat_history"] is False
        # 2. 多任務批次 (2 件)：第 1 件完成不觸發，第 2 件最後完工才觸發 1 次總彙報
        mock_report.reset_mock()
        mock_record.reset_mock()
        _finalize_watch_completion(
            agent="omp-b1",
            visible_text="done 1",
            agent_info={"agent": "omp-b1", "cwd": str(tmp_path)},
            name="子任務1",
            task_prompt="批次任務第一部分",
            criteria=None,
            baseline_lines=0,
            retries_used=0,
            max_retries=3,
            auto_review=False,
            batch_id="batch-xyz",
            batch_total=2,
        )
        assert mock_report.call_count == 0
        assert mock_record.call_args.kwargs["log_to_chat_history"] is True

        mock_record.reset_mock()
        _finalize_watch_completion(
            agent="omp-b2",
            visible_text="done 2",
            agent_info={"agent": "omp-b2", "cwd": str(tmp_path)},
            name="子任務2",
            task_prompt="批次任務第二部分",
            criteria=None,
            baseline_lines=0,
            retries_used=0,
            max_retries=3,
            auto_review=False,
            batch_id="batch-xyz",
            batch_total=2,
        )
        assert mock_report.call_count == 1
        assert mock_record.call_args.kwargs["log_to_chat_history"] is False
        mock_tg.assert_called_once()
        assert "批次任務 (2/2)" in mock_report.call_args.kwargs["display_title"]
        assert "子任務1" in mock_report.call_args.kwargs["worker_output"]
        assert "子任務2" in mock_report.call_args.kwargs["worker_output"]


def test_triage_question_via_main_brain_and_auto_answer_skips_stateless_agy():
    import urllib.error
    from scripts.herdr_coordinator import (
        _triage_question_via_main_brain,
        notify_question,
        refine_question_for_action_queue,
    )

    captured = {}

    class _FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps({
                "status": "ok",
                "handled_by_brain": True,
                "auto_answer": "請使用 task_title 欄位並執行 pytest",
                "summary": "- 確認 API 欄位命名",
                "formatted_question": "是否使用 task_title？",
                "options": [],
                "question_items": [],
            }).encode("utf-8")

    def _fake_urlopen(req, timeout=None):
        captured["url"] = req.full_url
        captured["timeout"] = timeout
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _FakeResp()

    with patch("scripts.herdr_coordinator._get_assistant_endpoint_config", return_value=(8899, "test-key")), \
         patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        triaged = _REAL_TRIAGE_VIA_MAIN_BRAIN(
            workspace_label="personal-assistant-prod · omp · w1:p1",
            raw_question_context="請問欄位名稱要用 task_title 還是 title？",
            task_prompt="調整 API 欄位",
            task_name="修改 API",
            agent_name="omp-1",
            timeout_sec=45.0,
        )

    assert captured["url"].endswith("/api/internal/brain-event")
    assert captured["timeout"] == 50.0
    assert captured["body"]["event_type"] == "herdr_question"
    assert triaged is not None
    assert triaged["handled_by_brain"] is True
    assert triaged["auto_answer"] == "請使用 task_title 欄位並執行 pytest"

    # 主大腦成功裁決時，refine_question_for_action_queue 與 notify_question 不得呼叫無狀態 LLM
    info = {"agent": "omp", "pane_id": "w1:p1", "cwd": "/Users/demo/Workspace/personal-assistant-prod"}
    with patch("scripts.herdr_coordinator.get_herdr_agent", return_value=info), \
         patch("scripts.herdr_coordinator._triage_question_via_main_brain", return_value=triaged) as mock_brain, \
         patch("common.stateless_llm.run_stateless_json") as mock_stateless_run, \
         patch("scripts.herdr_coordinator.relay_answer", return_value={"success": True}) as mock_relay, \
         patch("scripts.herdr_coordinator._push_pending_action") as mock_push, \
         patch("scripts.herdr_coordinator._send_unified_app_alert") as mock_alert:
        refined = refine_question_for_action_queue("personal-assistant-prod · omp · w1:p1", "請問欄位名稱？")
        assert refined.get("handled_by_brain") is True
        assert refined.get("auto_answer") == "請使用 task_title 欄位並執行 pytest"
        mock_stateless_run.assert_not_called()

        ok = notify_question(
            "w1:p1",
            "請問欄位名稱要用 task_title 還是 title？",
            task_prompt="調整 API 欄位",
            task_title="修改 API",
        )

    assert ok is True
    assert mock_brain.call_count == 2
    mock_stateless_run.assert_not_called()
    mock_relay.assert_called_once_with("w1:p1", "請使用 task_title 欄位並執行 pytest")
    mock_alert.assert_not_called()
    assert mock_push.call_args.kwargs["status"] == "working"
    assert "主大腦已自動代答" in mock_push.call_args.kwargs["question_text"]


def test_triage_question_falls_back_to_stateless_agy_on_brain_timeout():
    import urllib.error
    from scripts.herdr_coordinator import (
        _triage_question_via_main_brain,
        refine_question_for_action_queue,
    )

    with patch("scripts.herdr_coordinator._get_assistant_endpoint_config", return_value=(8899, "test-key")), \
         patch("urllib.request.urlopen", side_effect=urllib.error.URLError("timed out")):
        triaged = _REAL_TRIAGE_VIA_MAIN_BRAIN(
            "market-ticker · omp · w2:p1",
            "Q1: 請選擇 UI 風格\n選項 1: 深色模式\n選項 2: 淺色模式",
        )
    assert triaged is None

    fake_parsed = {
        "summary": "- 確認介面預設主題",
        "question": "- 請選擇 UI 預設風格",
        "options": ["選項 1: 深色模式", "選項 2: 淺色模式"],
        "auto_answer": "",
    }
    with patch("scripts.herdr_coordinator._triage_question_via_main_brain", return_value=None), \
         patch("common.stateless_llm.run_stateless_json", return_value=fake_parsed) as mock_stateless_run:
        res = refine_question_for_action_queue(
            "market-ticker · omp · w2:p1",
            "Q1: 請選擇 UI 風格\n選項 1: 深色模式\n選項 2: 淺色模式",
        )

    mock_stateless_run.assert_called_once()
    assert res.get("handled_by_brain") is not True
    assert res["options"] == ["選項 1: 深色模式", "選項 2: 淺色模式"]


def test_hard_gate_runner_and_review_rejects_on_nonzero_exit(tmp_path):
    import sys
    from scripts.herdr_coordinator import run_hard_gate, review_worker_output

    py = f'"{sys.executable}"'
    pass_res = run_hard_gate(str(tmp_path), [f'{py} -c "print(123)"'])
    assert pass_res["passed"] is True
    assert len(pass_res["executed"]) == 1

    fail_res = run_hard_gate(str(tmp_path), [f'{py} -c "import sys; sys.stderr.write(\'boom\'); sys.exit(2)"'])
    assert fail_res["passed"] is False
    assert "boom" in fail_res["output"]

    # Hard Gate 失敗時直接打回重修，不放行進入無狀態審查 Agent
    with patch("scripts.herdr_coordinator.run_stateless_readonly_review") as mock_review:
        rev = review_worker_output(
            task_prompt="實作功能",
            criteria=f'## 驗收標準 (DoD)\n- 執行 `{py} -c "import sys; sys.exit(1)"` 必須通過',
            turn_data={"latest_reply": "已完成修改並通過測試", "tool_calls": ["edit"]},
            cwd=str(tmp_path),
            verify_commands=[f'{py} -c "import sys; sys.stderr.write(\'gate_fail\'); sys.exit(1)"'],
        )
    assert rev["verdict"] == "REJECT"
    assert "Hard Gate" in rev["feedback"]
    assert "gate_fail" in rev["feedback"]
    mock_review.assert_not_called()


def test_collect_workspace_evidence_excludes_lockfiles_and_diff_review_blocks_secrets(tmp_path):
    import subprocess
    from scripts.herdr_coordinator import collect_workspace_evidence, run_independent_diff_review

    subprocess.run(["git", "init", "-b", "main"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=tmp_path, check=True)
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "uv.lock").write_text("lock-v1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=tmp_path, check=True, capture_output=True)

    (tmp_path / "app.py").write_text("x = 2\n", encoding="utf-8")
    (tmp_path / "uv.lock").write_text("lock-v2-noise\n", encoding="utf-8")
    (tmp_path / "helper.py").write_text("def ok(): return True\n", encoding="utf-8")

    ev = collect_workspace_evidence(str(tmp_path))
    assert "x = 2" in ev
    assert "lock-v2-noise" not in ev
    assert "def ok(): return True" in ev

    # 偵測硬編碼金鑰直接打回（動態組裝測試字串避免觸發暫存區靜態掃描）
    fake_tok = "sk-" + "1234567890abcdefghijklmno"
    bad_ev = f"[git diff]\n+API_KEY = '{fake_tok}'"
    sec_rev = run_independent_diff_review("新增設定", "無硬編碼機敏", bad_ev)
    assert sec_rev["verdict"] == "REJECT"

def test_git_worktree_isolation_rebase_merge_cleanup_and_conflict_escalation(tmp_path):
    import subprocess
    from scripts.herdr_coordinator import create_task_worktree, merge_and_cleanup_worktree

    repo = tmp_path / "demo-repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=repo, check=True)
    (repo / ".gitignore").write_text(".env\n.worktrees/\n", encoding="utf-8")
    (repo / ".env").write_text("LOCAL_DEV=1\n", encoding="utf-8")
    (repo / "main.py").write_text("print('v1')\n", encoding="utf-8")
    subprocess.run(["git", "add", ".gitignore", "main.py"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    # 1. 建立平行隔離 Worktree 並自動複製未追蹤 .env
    wt = create_task_worktree(str(repo), "task-a")
    assert wt["success"] is True
    wt_path = Path(wt["worktree_cwd"])
    assert wt_path.is_dir()
    assert (wt_path / ".env").read_text(encoding="utf-8") == "LOCAL_DEV=1\n"

    # 在沙盒修改新檔案，同時主分支推進無衝突提交
    (wt_path / "feature_a.py").write_text("VALUE = 42\n", encoding="utf-8")
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "docs on main"], cwd=repo, check=True, capture_output=True)

    merged = merge_and_cleanup_worktree(
        worktree_cwd=str(wt_path),
        repo_cwd=str(repo),
        branch_name=wt["branch_name"],
        commit_message="feat: add feature_a",
    )
    assert merged["success"] is True
    assert merged["cleaned"] is True
    assert not wt_path.exists()
    assert (repo / "feature_a.py").read_text(encoding="utf-8") == "VALUE = 42\n"

    # 2. 製造同檔同列衝突，驗證自動 rebase --abort 並保留現場分支升級
    wt2 = create_task_worktree(str(repo), "task-conflict")
    assert wt2["success"] is True
    wt2_path = Path(wt2["worktree_cwd"])
    (wt2_path / "main.py").write_text("print('branch_change')\n", encoding="utf-8")
    (repo / "main.py").write_text("print('main_change')\n", encoding="utf-8")
    subprocess.run(["git", "add", "main.py"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "conflict on main"], cwd=repo, check=True, capture_output=True)

    conflict_res = merge_and_cleanup_worktree(
        worktree_cwd=str(wt2_path),
        repo_cwd=str(repo),
        branch_name=wt2["branch_name"],
    )
    assert conflict_res["success"] is False
    assert conflict_res["conflict"] is True
    assert wt2_path.is_dir()


def test_project_aware_post_pipeline_skips_ci_when_no_workflows(tmp_path):
    import subprocess
    from scripts.herdr_coordinator import run_project_aware_post_pipeline

    subprocess.run(["git", "init", "-b", "main"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / "tool.py").write_text("print('hi')\n", encoding="utf-8")
    res = run_project_aware_post_pipeline(str(tmp_path), changed_files=["tool.py"])
    assert res["ci_triggered"] is False
    assert res["ci_skipped_reason"] == "no_github_workflows"
    assert res["reload_scheduled"] is False
    assert res["ios_build_triggered"] is False



def test_project_aware_post_pipeline_resolves_run_id_for_gh_watch(tmp_path):
    from scripts.herdr_coordinator import run_project_aware_post_pipeline

    wf_dir = tmp_path / ".github" / "workflows"
    wf_dir.mkdir(parents=True)
    (wf_dir / "ci.yml").write_text("name: CI\n", encoding="utf-8")

    spawned_calls = []

    def fake_run(cmd, **kwargs):
        if cmd[:3] == ["git", "remote", "get-url"]:
            return MagicMock(returncode=0, stdout="https://github.com/example/repo.git](https://github.com/example/repo.git)\n", stderr="")
        if cmd[:2] == ["git", "push"]:
            return MagicMock(returncode=0, stdout="", stderr="")
        if cmd[:3] == ["gh", "run", "list"]:
            return MagicMock(returncode=0, stdout='[{"databaseId": 987654321}]', stderr="")
        return MagicMock(returncode=0, stdout="", stderr="")

    with patch("scripts.herdr_coordinator.subprocess.run", side_effect=fake_run), \
         patch("task_manager.TaskManager.spawn_cmd", side_effect=lambda **kw: spawned_calls.append(kw) or {"success": True}):
        res = run_project_aware_post_pipeline(str(tmp_path), changed_files=["README.md"])

    assert res["ci_triggered"] is True
    assert len(spawned_calls) == 1
    assert spawned_calls[0]["cmd"] == "gh run watch 987654321 --exit-status"
    assert spawned_calls[0]["name"] == "CI 監控 987654321"
    assert spawned_calls[0]["notify"] == "none"

def test_project_aware_post_pipeline_triggers_ios_bump_release(tmp_path):
    from scripts.herdr_coordinator import run_project_aware_post_pipeline

    pkg_sh = tmp_path / "package_ios.sh"
    pkg_sh.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    pkg_sh.chmod(0o755)

    recorded_cmds = []

    def fake_run(cmd, **kwargs):
        recorded_cmds.append(list(cmd))
        return MagicMock(returncode=0, stdout="", stderr="")

    with patch("scripts.herdr_coordinator.subprocess.run", side_effect=fake_run):
        res = run_project_aware_post_pipeline(str(tmp_path), changed_files=["ios/MacMiniAssistant/Views/HandsFreeMainView.swift"])

    assert res["ios_build_triggered"] is True
    assert "ios_package" in res["actions"]
    assert ["./package_ios.sh", "--bump", "patch"] in recorded_cmds

def test_upsert_pending_action_accumulates_elapsed_seconds_across_retries_and_rounds(tmp_path):
    import main as app_main

    pending_file = tmp_path / "pending_actions.json"
    history_file = tmp_path / "herdr_history.json"
    with patch.object(app_main, "_pending_actions_file", return_value=pending_file), \
         patch.object(app_main, "_herdr_history_file", return_value=history_file):
        # Round 1: working -> retrying -> completed (120s)
        c1 = app_main._upsert_pending_action(
            agent="omp",
            title="personal-assistant",
            question="🔨 工人正在執行任務...",
            status="working",
            task_prompt="第一輪任務",
            elapsed_seconds=45,
        )
        assert c1["elapsed_seconds"] == 45

        c2 = app_main._upsert_pending_action(
            agent="omp",
            title="personal-assistant",
            question="🔁 第 1/3 次打回重修",
            status="retrying",
            task_prompt="第一輪任務",
            elapsed_seconds=80,
            retry_count=1,
        )
        assert c2["elapsed_seconds"] == 80

        c3 = app_main._upsert_pending_action(
            agent="omp",
            title="personal-assistant",
            question="✅ 第一輪完工",
            status="completed",
            task_prompt="第一輪任務",
            elapsed_seconds=120,
        )
        assert c3["elapsed_seconds"] == 120

        # Round 2: 同分頁續派（新輪次先送 0 秒，再送該輪累積 35s 與 60s）
        r2_start = app_main._upsert_pending_action(
            agent="omp",
            title="personal-assistant",
            question="🔨 第 2 輪啟動...",
            status="working",
            task_prompt="第二輪續派任務",
            elapsed_seconds=0,
        )
        assert r2_start["round_no"] == 2
        assert r2_start["prior_elapsed_seconds"] == 120
        assert r2_start["elapsed_seconds"] == 120
        assert r2_start["rounds"][0]["elapsed_seconds"] == 120

        r2_mid = app_main._upsert_pending_action(
            agent="omp",
            title="personal-assistant",
            question="🔨 執行中...",
            status="working",
            task_prompt="第二輪續派任務",
            elapsed_seconds=35,
        )
        assert r2_mid["elapsed_seconds"] == 155

        r2_done = app_main._upsert_pending_action(
            agent="omp",
            title="personal-assistant",
            question="✅ 第二輪完工",
            status="completed",
            task_prompt="第二輪續派任務",
            elapsed_seconds=60,
        )
        assert r2_done["elapsed_seconds"] == 180


def test_resolve_pending_action_followup_preserves_cumulative_elapsed_seconds(tmp_path):
    from fastapi.testclient import TestClient
    import main as app_main

    pending_file = tmp_path / "pending_actions.json"
    history_file = tmp_path / "herdr_history.json"

    with patch.object(app_main, "_pending_actions_file", return_value=pending_file), \
         patch.object(app_main, "_herdr_history_file", return_value=history_file), \
         patch("worker_manager.worker_manager.relay_to_worker", return_value={"success": True, "worker_id": "omp", "session_id": "sess-test"}) as mock_relay, \
         patch.object(app_main, "verify_token", return_value=True):
        app_main.app.dependency_overrides[app_main.verify_token] = lambda: True
        try:
            card = app_main._upsert_pending_action(
                agent="omp",
                title="personal-assistant",
                question="✅ 第一輪完工",
                status="completed",
                task_prompt="第一輪任務",
                elapsed_seconds=150,
                pane_id="w1:p1",
            )
            with patch("subprocess.run", side_effect=AssertionError("must not invoke external subprocess in unit test")):
                client = TestClient(app_main.app)
                resp = client.post(
                    f"/api/actions/pending/{card['id']}/resolve",
                    json={"answer": "繼續補上單元測試"},
                )
            assert resp.status_code == 200
            assert mock_relay.called
            body = resp.json()
            updated = body["actions"][0]
            assert updated["round_no"] == 2
            assert updated["prior_elapsed_seconds"] == 150
            assert updated["elapsed_seconds"] == 150
            assert updated["rounds"][0]["elapsed_seconds"] == 150

            # 第二輪執行 40 秒後應累計為 190 秒
            after = app_main._upsert_pending_action(
                agent="omp",
                title="personal-assistant",
                question="✅ 第二輪完工",
                status="completed",
                task_prompt="繼續補上單元測試",
                elapsed_seconds=40,
            )
            assert after["elapsed_seconds"] == 190
        finally:
            app_main.app.dependency_overrides.clear()


def test_archive_and_pending_api_backfill_zero_elapsed_seconds_from_timestamps(tmp_path):
    from fastapi.testclient import TestClient
    import main as app_main

    pending_file = tmp_path / "pending_actions.json"
    history_file = tmp_path / "herdr_history.json"
    history_file.write_text(
        json.dumps([
            {
                "id": "hist_legacy_1",
                "agent": "omp",
                "title": "personal-assistant",
                "status": "archived",
                "created_at": "2026-12-07T10:00:00",
                "archived_at": "2026-12-07T10:16:43",
                "updated_at": "2026-12-07T10:16:43",
                "elapsed_seconds": 0,
                "tool_count": 12,
            }
        ], ensure_ascii=False),
        encoding="utf-8",
    )

    with patch.object(app_main, "_pending_actions_file", return_value=pending_file), \
         patch.object(app_main, "_herdr_history_file", return_value=history_file):
        # 1. _archive_herdr_action 遇到 elapsed_seconds == 0 時應以 created_at 與 updated_at 補算
        archived = app_main._archive_herdr_action({
            "id": "act_legacy_2",
            "agent": "agy",
            "title": "personal-assistant",
            "status": "completed",
            "created_at": "2026-12-07T09:00:00",
            "updated_at": "2026-12-07T10:02:00",
            "elapsed_seconds": 0,
        })
        assert archived["elapsed_seconds"] == 3720

        # 2. /api/actions/pending 回傳歷史資料時應自動補算舊資料耗時
        app_main.app.dependency_overrides[app_main.verify_token] = lambda: True
        try:
            client = TestClient(app_main.app)
            resp = client.get("/api/actions/pending")
            assert resp.status_code == 200
            hist = resp.json()["history"]
            by_id = {x["id"]: x for x in hist}
            assert by_id["hist_legacy_1"]["elapsed_seconds"] == 1003
            assert by_id["act_legacy_2"]["elapsed_seconds"] == 3720
        finally:
            app_main.app.dependency_overrides.clear()


def _init_git_repo(repo_dir):
    import subprocess
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=repo_dir, check=True)


def test_dispatch_records_baseline_commit_and_committed_worker_passes_review(tmp_path):
    """子代理先 commit 後，品管仍能取得 baseline_commit..HEAD 完整變更並驗收通過，且排除 iOS 打包噪音。"""
    import subprocess
    from scripts.herdr_coordinator import (
        _finalize_watch_completion,
        collect_workspace_evidence,
        dispatch_task,
    )

    _init_git_repo(tmp_path)
    (tmp_path / "core.py").write_text("def val(): return 1\n", encoding="utf-8")
    (tmp_path / "ios").mkdir()
    (tmp_path / "ios" / "MacMiniAssistant").mkdir()
    (tmp_path / "ios" / "apps.json").write_text('{"version": "1.0.0"}\n', encoding="utf-8")
    (tmp_path / "ios" / "MacMiniAssistant" / "Info.plist").write_text("<plist>1</plist>\n", encoding="utf-8")
    (tmp_path / "ios" / "project.yml").write_text("MARKETING_VERSION: 1.0.0\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=tmp_path, check=True, capture_output=True)
    base_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=tmp_path, check=True, capture_output=True, text=True
    ).stdout.strip()

    with patch("scripts.herdr_coordinator.get_herdr_agent", return_value={"agent": "omp-1", "agent_status": "idle", "cwd": str(tmp_path)}), \
         patch("scripts.herdr_coordinator.submit_herdr_prompt", return_value={"success": True}), \
         patch("task_manager.TaskManager.spawn", return_value={"task_id": "t_base_1"}) as mock_spawn:
        disp = dispatch_task(agent="omp-1", prompt="優化 core.py", cwd=str(tmp_path))

    assert disp["success"] is True
    assert disp["baseline_commit"] == base_sha
    spawn_args = mock_spawn.call_args.kwargs["args"]
    idx = spawn_args.index("--baseline-commit")
    assert spawn_args[idx + 1] == base_sha

    # 模擬子代理先修改核心程式碼與 iOS 版號噪音並完成 git commit，工作區呈現乾淨狀態
    (tmp_path / "core.py").write_text("def val(): return 42\n", encoding="utf-8")
    (tmp_path / "ios" / "apps.json").write_text('{"version": "1.0.1", "noise": true}\n', encoding="utf-8")
    (tmp_path / "ios" / "MacMiniAssistant" / "Info.plist").write_text("<plist>2</plist>\n", encoding="utf-8")
    (tmp_path / "ios" / "project.yml").write_text("MARKETING_VERSION: 1.0.1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-m", "feat: update val to 42"], cwd=tmp_path, check=True, capture_output=True)

    # 同時再留一筆尚未 commit 的新函式修改，驗證雙軌疊加
    (tmp_path / "extra.py").write_text("def extra(): return 'untracked'\n", encoding="utf-8")

    ev = collect_workspace_evidence(str(tmp_path), baseline_commit=base_sha)
    assert "[git log (committed)]" in ev
    assert "feat: update val to 42" in ev
    assert "[git diff (committed)]" in ev
    assert "return 42" in ev
    assert '"noise": true' not in ev
    assert "<plist>2</plist>" not in ev
    assert "MARKETING_VERSION: 1.0.1" not in ev
    assert "def extra(): return 'untracked'" in ev

    captured_evidence = {}

    def _fake_review(**kwargs):
        captured_evidence["ev"] = kwargs.get("git_evidence", "")
        return {"verdict": "PASS", "summary": "核心改動與測試皆已驗證通過", "feedback": ""}

    with patch("scripts.herdr_coordinator.read_session_turns", return_value={"latest_reply": "已提交並通過測試", "tool_calls": ["pytest"], "log_path": ""}), \
         patch("scripts.herdr_coordinator.extract_completion_summary", return_value="已提交"), \
         patch("scripts.herdr_coordinator.review_worker_output", side_effect=_fake_review), \
         patch("scripts.herdr_coordinator.run_project_aware_post_pipeline"), \
         patch("scripts.herdr_coordinator.notify_completion"), \
         patch("scripts.herdr_coordinator.record_task_to_history_and_memory"), \
         patch("scripts.herdr_coordinator.trigger_brain_completion_report"):
        fin = _finalize_watch_completion(
            agent="omp-1",
            visible_text="",
            agent_info={"agent": "omp-1", "cwd": str(tmp_path)},
            name="omp-1",
            task_prompt="優化 core.py",
            criteria="core.py 回傳 42",
            baseline_lines=0,
            retries_used=0,
            max_retries=3,
            auto_review=True,
            batch_id=None,
            batch_total=None,
            baseline_commit=base_sha,
        )

    assert fin["action"] == "done"
    assert fin["result"]["status"] == "completed"
    assert "return 42" in captured_evidence["ev"]


def test_watch_agent_retains_baseline_commit_across_retries(tmp_path):
    """多輪自動打回重修期間固定沿用首次派工的 baseline_commit，不因第 1 輪已 commit 而遺失基準。"""
    import subprocess
    from scripts.herdr_coordinator import watch_agent

    _init_git_repo(tmp_path)
    (tmp_path / "mod.py").write_text("v = 0\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=tmp_path, check=True, capture_output=True)
    base_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=tmp_path, check=True, capture_output=True, text=True
    ).stdout.strip()

    seen_baselines = []

    def _spy_collect(cwd, baseline_commit=""):
        seen_baselines.append(baseline_commit)
        return f"diff against {baseline_commit}"

    with patch("scripts.herdr_coordinator.get_herdr_agent", side_effect=[
            {"agent": "agy", "agent_status": "working", "cwd": str(tmp_path)},
            {"agent": "agy", "agent_status": "idle", "cwd": str(tmp_path)},
            {"agent": "agy", "agent_status": "working", "cwd": str(tmp_path)},
            {"agent": "agy", "agent_status": "idle", "cwd": str(tmp_path)},
        ]), \
         patch("scripts.herdr_coordinator.read_herdr_agent_visible", return_value=""), \
         patch("scripts.herdr_coordinator.read_session_turns", return_value={"latest_reply": "done", "total_lines": 10, "log_path": "", "tool_calls": ["pytest"]}), \
         patch("scripts.herdr_coordinator.collect_workspace_evidence", side_effect=_spy_collect), \
         patch("scripts.herdr_coordinator.review_worker_output", side_effect=[
             {"verdict": "REJECT", "summary": "缺測試", "feedback": "請補測試"},
             {"verdict": "PASS", "summary": "已補測試通過", "feedback": ""},
         ]), \
         patch("scripts.herdr_coordinator.submit_herdr_prompt", return_value={"success": True}), \
         patch("scripts.herdr_coordinator.run_project_aware_post_pipeline"), \
         patch("scripts.herdr_coordinator.notify_completion"), \
         patch("scripts.herdr_coordinator.record_task_to_history_and_memory"), \
         patch("scripts.herdr_coordinator.trigger_brain_completion_report"):
        res = watch_agent(
            "agy",
            interval=0.01,
            start_grace_seconds=0.0,
            task_prompt="實作功能",
            max_retries=3,
            auto_review=True,
            baseline_commit=base_sha,
        )

    assert res["status"] == "completed"
    assert res["retries_used"] == 1
    assert seen_baselines == [base_sha, base_sha]


def test_collect_workspace_evidence_invalid_baseline_and_non_git_fallback(tmp_path):
    """非 Git 目錄與無效/空 baseline_commit 時安全降級回原工作區 diff 行為。"""
    import subprocess
    from scripts.herdr_coordinator import _resolve_git_head_commit, collect_workspace_evidence

    # 1. 非 Git 目錄不報錯，安全回傳空字串
    non_git = tmp_path / "plain_dir"
    non_git.mkdir()
    (non_git / "note.txt").write_text("hello\n", encoding="utf-8")
    assert _resolve_git_head_commit(str(non_git)) == ""
    assert collect_workspace_evidence(str(non_git), baseline_commit="deadbeef") == ""

    # 2. Git 目錄但傳入無效 baseline_commit -> 安全降級只看工作區未提交變更
    git_dir = tmp_path / "git_repo"
    git_dir.mkdir()
    _init_git_repo(git_dir)
    (git_dir / "app.py").write_text("a = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=git_dir, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=git_dir, check=True, capture_output=True)
    (git_dir / "app.py").write_text("a = 2\n", encoding="utf-8")

    ev = collect_workspace_evidence(str(git_dir), baseline_commit="invalid_sha_0000")
    assert "[git log (committed)]" not in ev
    assert "[git diff]" in ev
    assert "a = 2" in ev


def test_committed_evidence_isolates_stale_uncommitted_dirty_diff(tmp_path):
    """已有新 commit 時，不讓工作區既有未提交髒檔的冗長 diff 擠爆或混入主證據。"""
    import subprocess
    from scripts.herdr_coordinator import _resolve_git_head_commit, collect_workspace_evidence

    _init_git_repo(tmp_path)
    (tmp_path / "dirty_old.md").write_text("old-0\n", encoding="utf-8")
    (tmp_path / "feature.py").write_text("def feat(): return 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=tmp_path, check=True, capture_output=True)
    base_sha = _resolve_git_head_commit(str(tmp_path))

    # 工人先 commit 核心實作
    (tmp_path / "feature.py").write_text("def feat(): return 999\n", encoding="utf-8")
    subprocess.run(["git", "add", "feature.py"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-m", "feat: return 999"], cwd=tmp_path, check=True, capture_output=True)

    # 工作區同時殘留無關未提交髒檔
    (tmp_path / "dirty_old.md").write_text("stale-dirty-noise-content\n", encoding="utf-8")

    ev = collect_workspace_evidence(str(tmp_path), baseline_commit=base_sha)
    assert "[git diff (committed)]" in ev
    assert "return 999" in ev
    assert "stale-dirty-noise-content" not in ev
    assert "[git status (uncommitted)]" in ev
    assert "dirty_old.md" in ev


def test_is_agy_waiting_background_only_defers_agy_not_omp():
    """僅 AGY 引擎在等待背景任務喚醒時回傳 True；OMP 一律回傳 False 不受影響。"""
    from scripts.herdr_coordinator import _is_agy_waiting_background

    with patch("scripts.herdr_coordinator.read_session_turns", return_value={"latest_reply": "已啟動背景測試，等待指令完成後回報。"}):
        assert _is_agy_waiting_background(
            "agy-1",
            visible_text="",
            agent_info={"agent": "agy"},
            baseline_lines=0,
        ) is True
        assert _is_agy_waiting_background(
            "omp-1",
            visible_text="Tool is running as a background task",
            agent_info={"agent": "omp"},
            baseline_lines=0,
        ) is False

    with patch("scripts.herdr_coordinator.read_session_turns", return_value={"latest_reply": "已完成所有修改並推送至 main。"}):
        assert _is_agy_waiting_background(
            "agy-1",
            visible_text="Task finished",
            agent_info={"agent": "agy"},
            baseline_lines=0,
        ) is False


@patch("scripts.herdr_coordinator.time.sleep")
def test_watch_agent_defers_completion_while_agy_waiting_background(mock_sleep, tmp_path):
    """AGY 暫時 idle 等待背景任務時，watch_agent 不得誤判完工或打回，應等到真正完成才驗收。"""
    from scripts.herdr_coordinator import watch_agent

    with patch(
        "scripts.herdr_coordinator.get_herdr_agent",
        side_effect=[
            {"agent": "agy", "agent_status": "working", "cwd": str(tmp_path)},
            {"agent": "agy", "agent_status": "idle", "cwd": str(tmp_path)},
            {"agent": "agy", "agent_status": "working", "cwd": str(tmp_path)},
            {"agent": "agy", "agent_status": "idle", "cwd": str(tmp_path)},
        ],
    ), patch(
        "scripts.herdr_coordinator.read_herdr_agent_visible",
        return_value="",
    ), patch(
        "scripts.herdr_coordinator.read_session_turns",
        side_effect=[
            {"latest_reply": "正在背景執行 pytest，待測試通過後回報。", "total_lines": 5, "log_path": "", "tool_calls": ["run_command"]},
            {"latest_reply": "已完成提交並通過全部測試。", "total_lines": 8, "log_path": "", "tool_calls": ["run_command"]},
        ],
    ), patch(
        "scripts.herdr_coordinator._finalize_watch_completion",
        return_value={"action": "done", "result": {"status": "completed", "retries_used": 0, "summary": "ok"}},
    ) as mock_finalize, patch(
        "scripts.herdr_coordinator._push_pending_action",
    ), patch(
        "scripts.herdr_coordinator._extract_live_progress",
        return_value={"elapsed_seconds": 5, "tool_count": 1, "tool_calls": ["run_command"], "live_preview": "", "terminal_tail": ""},
    ), patch(
        "scripts.herdr_coordinator.extract_session_context_metadata",
        return_value={"session_id": "", "model_name": "", "thinking_level": "", "context_tokens": 0},
    ), patch(
        "scripts.herdr_coordinator.resolve_workspace_label",
        return_value="test",
    ):
        res = watch_agent(
            agent="agy-bg",
            interval=0.01,
            max_iterations=10,
            start_grace_seconds=0.0,
            task_prompt="請實作並測試",
            baseline_commit="abc123",
        )

    assert res["status"] == "completed"
    assert res["retries_used"] == 0
    mock_finalize.assert_called_once()


def test_coordination_rule_forbids_unauthorized_test_tampering():
    from scripts.herdr_coordinator import COORDINATION_RULE

    assert "嚴禁未經核准擅改既有測試斷言" in COORDINATION_RULE
    assert "跳過測試" in COORDINATION_RULE


def test_collect_workspace_evidence_isolates_test_diff_from_large_code_diff(tmp_path):
    """主程式碼差異極大時，tests/ 測試檔差異仍獨立抽取防截斷，且新測試檔獨立收錄。"""
    import subprocess
    from scripts.herdr_coordinator import (
        DIFF_EVIDENCE_LIMIT,
        _resolve_git_head_commit,
        collect_workspace_evidence,
    )

    _init_git_repo(tmp_path)
    (tmp_path / "tests").mkdir()
    (tmp_path / "big_module.py").write_text("x = 0\n", encoding="utf-8")
    (tmp_path / "tests" / "test_core.py").write_text(
        "def test_core():\n    assert 1 == 1\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=tmp_path, check=True, capture_output=True)
    base_sha = _resolve_git_head_commit(str(tmp_path))

    # 產生超過 DIFF_EVIDENCE_LIMIT 的巨大產品程式碼異動，同時修改既有測試斷言
    huge_lines = "\n".join(f"VAR_{i} = {i}  # padding_for_large_diff_{i}" for i in range(600))
    (tmp_path / "big_module.py").write_text(huge_lines + "\n", encoding="utf-8")
    (tmp_path / "tests" / "test_core.py").write_text(
        "def test_core():\n    assert 1 == 2  # tampered_assertion_marker\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-m", "feat: huge change + test edit"], cwd=tmp_path, check=True, capture_output=True)

    # 再新增一個未追蹤的新測試檔
    (tmp_path / "tests" / "test_new_feature.py").write_text(
        "def test_new_feature():\n    assert True\n",
        encoding="utf-8",
    )

    ev = collect_workspace_evidence(str(tmp_path), baseline_commit=base_sha)
    assert DIFF_EVIDENCE_LIMIT >= 15000
    assert "[git diff (tests)]" in ev
    assert "tampered_assertion_marker" in ev
    assert "[new test files]" in ev
    assert "test_new_feature.py" in ev


def test_stateless_readonly_review_rejects_unauthorized_test_tampering(tmp_path):
    """無狀態唯讀審查 Agent Prompt 必含防竄改既有測試查核指令，且偵測到擅改舊測試即直接 REJECT。"""
    import json
    import subprocess
    from scripts.herdr_coordinator import review_worker_output

    captured_cmds = []

    def _fake_cli_run(cmd, **kwargs):
        captured_cmds.append(cmd)
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=0,
            stdout=json.dumps({
                "verdict": "REJECT",
                "summary": "⚠️ 偵測到未經核准擅改既有測試：tests/test_core.py",
                "feedback": "⚠️ 偵測到未經核准擅改既有測試（tests/test_core.py 將 assert 1 == 1 改為 1 == 2），請還原舊測試斷言。",
            }),
            stderr="",
        )

    git_ev = (
        "[git diff (committed)]\n+def feat(): return 1\n\n"
        "[git diff (tests)]\n-    assert 1 == 1\n+    assert 1 == 2"
    )
    with patch("scripts.herdr_coordinator.subprocess.run", side_effect=_fake_cli_run):
        res = review_worker_output(
            task_prompt="新增 feat 函式",
            criteria="pytest 全綠",
            turn_data={"latest_reply": "已完成修改並通過測試", "tool_calls": ["edit", "bash"]},
            git_evidence=git_ev,
            cwd=str(tmp_path),
        )

    assert res["verdict"] == "REJECT"
    assert "未經核准擅改既有測試" in res["feedback"]
    assert len(captured_cmds) == 1
    prompt_sent = captured_cmds[0][-1]
    assert "嚴禁未經核准擅改既有測試斷言或跳過測試" in prompt_sent
    assert "[git diff (tests)]" in prompt_sent


def test_watch_agent_retry_spawns_fresh_stateless_review_agent_from_baseline(tmp_path):
    """閉環重修：第 1 輪 REJECT 銷毀審查並打回同工人；補改 commit 後重開全新無狀態審查 Agent 從 baseline_commit..HEAD 重審。"""
    import json
    import subprocess
    from scripts.herdr_coordinator import _resolve_git_head_commit, watch_agent

    _init_git_repo(tmp_path)
    (tmp_path / "tests").mkdir()
    (tmp_path / "mod.py").write_text("def calc(): return 0\n", encoding="utf-8")
    (tmp_path / "tests" / "test_mod.py").write_text("from mod import calc\ndef test_calc(): assert calc() == 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=tmp_path, check=True, capture_output=True)
    base_sha = _resolve_git_head_commit(str(tmp_path))

    # 第 1 輪工人 commit 錯誤實作並擅改舊測試
    (tmp_path / "mod.py").write_text("def calc(): return 99\n", encoding="utf-8")
    (tmp_path / "tests" / "test_mod.py").write_text("from mod import calc\ndef test_calc(): assert calc() == 99\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-m", "bad fix"], cwd=tmp_path, check=True, capture_output=True)

    review_calls = []

    def _fake_stateless_review(**kwargs):
        review_calls.append(kwargs)
        if len(review_calls) == 1:
            # 模擬第 2 輪前工人補改並再次 commit
            (tmp_path / "mod.py").write_text("def calc(): return 1\n", encoding="utf-8")
            (tmp_path / "tests" / "test_mod.py").write_text("from mod import calc\ndef test_calc(): assert calc() == 1\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
            subprocess.run(["git", "commit", "-m", "proper fix"], cwd=tmp_path, check=True, capture_output=True)
            return {
                "verdict": "REJECT",
                "summary": "⚠️ 擅改舊測試",
                "feedback": "請還原 test_mod.py 並修正 calc() 回傳 1",
                "reviewed_by": "stateless_readonly_cli",
            }
        return {
            "verdict": "PASS",
            "summary": "✅ 已修正 calc() 並通過測試",
            "feedback": "",
            "reviewed_by": "stateless_readonly_cli",
        }

    with patch("scripts.herdr_coordinator.get_herdr_agent", side_effect=[
            {"agent": "worker-1", "agent_status": "working", "cwd": str(tmp_path)},
            {"agent": "worker-1", "agent_status": "idle", "cwd": str(tmp_path)},
            {"agent": "worker-1", "agent_status": "working", "cwd": str(tmp_path)},
            {"agent": "worker-1", "agent_status": "idle", "cwd": str(tmp_path)},
        ]), \
         patch("scripts.herdr_coordinator.read_herdr_agent_visible", return_value=""), \
         patch("scripts.herdr_coordinator.read_session_turns", return_value={"latest_reply": "已提交並通過 pytest", "total_lines": 10, "log_path": "", "tool_calls": ["bash"]}), \
         patch("scripts.herdr_coordinator.run_stateless_readonly_review", side_effect=_fake_stateless_review), \
         patch("scripts.herdr_coordinator.submit_herdr_prompt", return_value={"success": True}) as mock_submit, \
         patch("scripts.herdr_coordinator.run_project_aware_post_pipeline"), \
         patch("scripts.herdr_coordinator.notify_completion"), \
         patch("scripts.herdr_coordinator.record_task_to_history_and_memory"), \
         patch("scripts.herdr_coordinator.trigger_brain_completion_report") as mock_brain_report:
        res = watch_agent(
            "worker-1",
            interval=0.01,
            start_grace_seconds=0.0,
            task_prompt="修正 calc() 回傳 1",
            max_retries=3,
            auto_review=True,
            baseline_commit=base_sha,
        )

    assert res["status"] == "completed"
    assert res["retries_used"] == 1
    assert len(review_calls) == 2
    # 兩輪無狀態審查皆收到針對最初 baseline_commit..HEAD 的差異，且第 2 輪包含最新 commit
    assert "bad fix" in review_calls[0]["git_evidence"]
    assert "proper fix" in review_calls[1]["git_evidence"]
    # 打回訊息發送給同一個工人
    mock_submit.assert_called_once()
    assert mock_submit.call_args.args[0] == "worker-1"
    assert "還原 test_mod.py" in mock_submit.call_args.args[1]
    # 僅在最終通過時向主大腦彙報精簡摘要
    mock_brain_report.assert_called_once()


def test_merge_and_cleanup_worktree_auto_stashes_ios_version_files_and_blocks_code_dirty(tmp_path):
    """主倉庫僅有 iOS 版號或軟體源未提交異動時應自動 stash push/pop 合流；若有業務程式碼髒檔則維持安全攔截。"""
    import subprocess
    from scripts.herdr_coordinator import create_task_worktree, merge_and_cleanup_worktree

    repo = tmp_path / "ios-repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=repo, check=True)

    (repo / ".gitignore").write_text(".worktrees/\n", encoding="utf-8")
    (repo / "ios" / "MacMiniAssistant").mkdir(parents=True)
    (repo / "static").mkdir(parents=True)
    (repo / "ios" / "apps.json").write_text('{"version": "1.0.0"}\n', encoding="utf-8")
    (repo / "static" / "apps.json").write_text('{"version": "1.0.0"}\n', encoding="utf-8")
    (repo / "ios" / "MacMiniAssistant" / "Info.plist").write_text("<plist>1</plist>\n", encoding="utf-8")
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    # 1. 建立隔離 worktree 並修改業務程式
    wt1 = create_task_worktree(str(repo), "ios-version-stash")
    assert wt1["success"] is True
    wt1_path = Path(wt1["worktree_cwd"])
    (wt1_path / "feature.py").write_text("ok = True\n", encoding="utf-8")

    # 在主倉庫製造僅限 iOS 版號 / apps.json 的未提交異動
    (repo / "ios" / "apps.json").write_text('{"version": "1.0.1"}\n', encoding="utf-8")
    (repo / "static" / "apps.json").write_text('{"version": "1.0.1"}\n', encoding="utf-8")
    (repo / "ios" / "MacMiniAssistant" / "Info.plist").write_text("<plist>2</plist>\n", encoding="utf-8")

    merged = merge_and_cleanup_worktree(
        worktree_cwd=str(wt1_path),
        repo_cwd=str(repo),
        branch_name=wt1["branch_name"],
        commit_message="feat: add feature with dirty ios version",
    )
    assert merged["success"] is True
    assert (repo / "feature.py").read_text(encoding="utf-8") == "ok = True\n"
    # 確認 stash pop 已還原主倉庫的版號未提交異動
    assert (repo / "ios" / "apps.json").read_text(encoding="utf-8") == '{"version": "1.0.1"}\n'
    assert (repo / "static" / "apps.json").read_text(encoding="utf-8") == '{"version": "1.0.1"}\n'

    # 2. 若主倉庫存在業務程式碼髒檔（app.py），不觸發自動 stash，無碰撞時快進合併仍保留本地髒檔
    wt2 = create_task_worktree(str(repo), "keep-code-dirty-without-stash")
    assert wt2["success"] is True
    wt2_path = Path(wt2["worktree_cwd"])
    (wt2_path / "other.py").write_text("y = 2\n", encoding="utf-8")
    (repo / "app.py").write_text("x = 999\n", encoding="utf-8")

    kept = merge_and_cleanup_worktree(
        worktree_cwd=str(wt2_path),
        repo_cwd=str(repo),
        branch_name=wt2["branch_name"],
    )
    assert kept["success"] is True
    assert (repo / "other.py").read_text(encoding="utf-8") == "y = 2\n"
    assert (repo / "app.py").read_text(encoding="utf-8") == "x = 999\n"

def test_watch_agent_max_retries_failure_sets_needs_attention_and_counts(tmp_path):
    """重修達上限仍 REJECT 時，應寫入 needs_attention 狀態、警示 live_preview，並計入 attention。"""
    import main as app_main
    from scripts.herdr_coordinator import _finalize_watch_completion

    agent_info = {"agent": "omp-fail", "pane_id": "w9:p1", "cwd": str(tmp_path), "agent_status": "idle"}
    pushed_payloads = []

    with patch("scripts.herdr_coordinator.read_session_turns", return_value={"tool_calls": ["edit"], "total_lines": 10}), \
         patch("scripts.herdr_coordinator.extract_completion_summary", return_value="嘗試修改但測試仍失敗"), \
         patch("scripts.herdr_coordinator.collect_workspace_evidence", return_value="diff"), \
         patch("scripts.herdr_coordinator.review_worker_output", return_value={"verdict": "REJECT", "summary": "仍缺測試", "feedback": "pytest 失敗"}), \
         patch("scripts.herdr_coordinator._push_pending_action", side_effect=lambda **kw: pushed_payloads.append(kw)), \
         patch("scripts.herdr_coordinator.notify_completion"), \
         patch("scripts.herdr_coordinator.record_task_to_history_and_memory"), \
         patch("scripts.herdr_coordinator.trigger_brain_completion_report"):
        outcome = _finalize_watch_completion(
            agent="omp-fail",
            visible_text="done",
            agent_info=agent_info,
            name="修復失敗測試",
            task_prompt="修復某功能",
            criteria="pytest pass",
            baseline_lines=0,
            retries_used=3,
            max_retries=3,
            auto_review=True,
            batch_id=None,
            batch_total=None,
        )

    assert outcome["action"] == "done"
    assert outcome["result"]["status"] == "needs_attention"
    assert len(pushed_payloads) == 1
    assert pushed_payloads[0]["status"] == "needs_attention"
    assert "已達最大重修次數" in pushed_payloads[0]["live_preview"]

    attention, working = app_main._compute_action_counts([{"status": pushed_payloads[0]["status"]}])
    assert attention == 1
    assert working == 0


def test_resolve_default_worker_kind(tmp_path):
    from scripts.herdr_coordinator import resolve_default_worker_kind, resolve_worker_kind

    prefs = tmp_path / "brain_prefs.json"

    # 狀態檔不存在時安全回退 omp
    assert resolve_default_worker_kind(prefs_path=prefs) == "omp"

    # active_engine = agy
    prefs.write_text(json.dumps({"active_engine": "agy"}), encoding="utf-8")
    assert resolve_default_worker_kind(prefs_path=prefs) == "agy"
    assert resolve_worker_kind(None, prefs_path=prefs) == "agy"
    assert resolve_worker_kind("auto", prefs_path=prefs) == "agy"
    assert resolve_worker_kind("omp", prefs_path=prefs) == "omp"

    # active_engine = omp
    prefs.write_text(json.dumps({"active_engine": "omp"}), encoding="utf-8")
    assert resolve_default_worker_kind(prefs_path=prefs) == "omp"
    assert resolve_worker_kind(None, prefs_path=prefs) == "omp"
    assert resolve_worker_kind("agy", prefs_path=prefs) == "agy"

    # 非 agy/omp（如 claude）或損毀 JSON 時安全回退 omp
    prefs.write_text(json.dumps({"active_engine": "claude"}), encoding="utf-8")
    assert resolve_default_worker_kind(prefs_path=prefs) == "omp"

    prefs.write_text("{invalid json", encoding="utf-8")
    assert resolve_default_worker_kind(prefs_path=prefs) == "omp"


def test_spawn_and_dispatch_follows_active_engine_and_respects_explicit_kind(tmp_path):
    from scripts.herdr_coordinator import spawn_and_dispatch

    prefs = tmp_path / "brain_prefs.json"

    def _fake_spawn(**kwargs):
        k = kwargs.get("kind") or "omp"
        return {
            "success": True,
            "agent": f"proj-{k}-123456",
            "pane_id": "w30:p1",
            "tab_id": "w30:t1",
            "cwd": str(tmp_path),
            "kind": k,
            "ephemeral": True,
        }

    with patch("scripts.herdr_coordinator._get_brain_prefs_path", return_value=prefs), \
         patch("scripts.herdr_coordinator.spawn_herdr_agent", side_effect=_fake_spawn) as mock_spawn, \
         patch("scripts.herdr_coordinator.dispatch_task", return_value={"success": True, "agent": "proj-agy-123456"}):
        # 1. active_engine=agy 且未傳 kind -> 跟隨 agy
        prefs.write_text(json.dumps({"active_engine": "agy"}), encoding="utf-8")
        res_agy = spawn_and_dispatch(cwd=str(tmp_path), prompt="跑測試")
        assert res_agy["success"] is True
        assert res_agy["kind"] == "agy"
        assert mock_spawn.call_args.kwargs["kind"] == "agy"

        # 2. active_engine=agy 但顯式指定 kind="omp" -> 不被覆蓋
        res_explicit_omp = spawn_and_dispatch(cwd=str(tmp_path), prompt="跑測試", kind="omp")
        assert res_explicit_omp["kind"] == "omp"
        assert mock_spawn.call_args.kwargs["kind"] == "omp"

        # 3. active_engine=omp 且未傳 kind -> 跟隨 omp
        prefs.write_text(json.dumps({"active_engine": "omp"}), encoding="utf-8")
        res_omp = spawn_and_dispatch(cwd=str(tmp_path), prompt="跑測試")
        assert res_omp["kind"] == "omp"
        assert mock_spawn.call_args.kwargs["kind"] == "omp"

        # 4. active_engine=omp 但顯式指定 kind="agy" -> 不被覆蓋
        res_explicit_agy = spawn_and_dispatch(cwd=str(tmp_path), prompt="跑測試", kind="agy")
        assert res_explicit_agy["kind"] == "agy"
        assert mock_spawn.call_args.kwargs["kind"] == "agy"

