import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import task_manager as tm


def test_extract_clean_log_tail_strips_ansi(tmp_path):
    log_file = tmp_path / "task.log"
    log_file.write_text("\x1b[32mPASS\x1b[0m line 1\n\nline 2\n", encoding="utf-8")

    tail = tm._extract_clean_log_tail(log_file, max_lines=10)
    assert "PASS line 1" in tail
    assert "line 2" in tail
    assert "\x1b" not in tail


def test_spawn_backward_compat(tmp_path):
    script_file = tmp_path / "demo.py"
    script_file.write_text("print('hi')\n", encoding="utf-8")

    mgr = tm.TaskManager()
    with patch.object(tm, "TASKS_JSON_PATH", tmp_path / "tasks.json"), \
         patch.object(tm, "TASK_LOGS_DIR", tmp_path / "logs"), \
         patch("task_manager.subprocess.Popen") as mock_popen:
        (tmp_path / "logs").mkdir(exist_ok=True)
        mock_popen.return_value = MagicMock(pid=12345)

        res = mgr.spawn(name="legacy", script=str(script_file), args=["--flag"])

    assert res["success"] is True
    assert res["pid"] == 12345
    launched_cmd = mock_popen.call_args[0][0]
    assert "_wrap" not in launched_cmd
    assert str(script_file) in launched_cmd
    assert "--flag" in launched_cmd


def test_spawn_cmd_uses_wrap(tmp_path):
    mgr = tm.TaskManager()
    with patch.object(tm, "TASKS_JSON_PATH", tmp_path / "tasks.json"), \
         patch.object(tm, "TASK_LOGS_DIR", tmp_path / "logs"), \
         patch("task_manager.subprocess.Popen") as mock_popen:
        (tmp_path / "logs").mkdir(exist_ok=True)
        mock_popen.return_value = MagicMock(pid=54321)

        res = mgr.spawn_cmd(
            name="CI Watch",
            cmd="echo ci_done",
            cwd=str(tmp_path),
            ttl_minutes=15,
            notify="telegram",
            sync_memory=True,
        )

    assert res["success"] is True
    assert res["pid"] == 54321
    launched_cmd = mock_popen.call_args[0][0]
    assert "_wrap" in launched_cmd
    assert "--cmd" in launched_cmd
    assert "echo ci_done" in launched_cmd
    assert "--notify" in launched_cmd
    assert "telegram" in launched_cmd
    assert "--sync-memory" in launched_cmd


def test_run_wrapped_task_success_notify_and_sync(tmp_path):
    log_file = tmp_path / "wrap_ok.log"
    hook_marker = tmp_path / "hook_ok.txt"
    cmd = f'"{sys.executable}" -c "print(\'wrapped success output\')"'
    on_ok = f'"{sys.executable}" -c "import os; open(r\'{hook_marker}\', \'w\').write(os.environ[\'TASK_EXIT_CODE\'])"'

    with patch("task_manager._send_telegram_notification", return_value=True) as mock_tg, \
         patch("task_manager.urllib.request.urlopen") as mock_urlopen, \
         patch("memory_manager.memory_manager.log_interaction") as mock_log_interaction:
        mock_resp = MagicMock()
        mock_resp.__enter__.return_value = mock_resp
        mock_resp.read.return_value = b'{"status":"ok","handled_by_brain":true}'
        mock_urlopen.return_value = mock_resp
        rc = tm._run_wrapped_task(
            task_id="task_test_ok",
            name="Test OK",
            log_file=str(log_file),
            ttl_minutes=5,
            notify="telegram",
            sync_memory=True,
            cwd=str(tmp_path),
            cmd=cmd,
            on_success_cmd=on_ok,
        )

    assert rc == 0
    assert "wrapped success output" in log_file.read_text(encoding="utf-8")
    mock_tg.assert_called_once()
    assert "執行完成" in mock_tg.call_args[0][0]
    mock_urlopen.assert_called_once()
    mock_log_interaction.assert_not_called()
    assert hook_marker.read_text(encoding="utf-8") == "0"


def test_run_wrapped_task_failure_triggers_on_fail_hook(tmp_path):
    log_file = tmp_path / "wrap_fail.log"
    hook_marker = tmp_path / "hook_fail.txt"
    cmd = f'"{sys.executable}" -c "import sys; print(\'boom\'); sys.exit(2)"'
    on_fail = f'"{sys.executable}" -c "import os; open(r\'{hook_marker}\', \'w\').write(os.environ[\'TASK_EXIT_CODE\'])"'

    with patch("task_manager._send_telegram_notification", return_value=True) as mock_tg:
        rc = tm._run_wrapped_task(
            task_id="task_test_fail",
            name="Test Fail",
            log_file=str(log_file),
            ttl_minutes=5,
            notify="telegram",
            sync_memory=False,
            cwd=str(tmp_path),
            cmd=cmd,
            on_fail_cmd=on_fail,
        )

    assert rc == 2
    mock_tg.assert_called_once()
    assert "執行失敗" in mock_tg.call_args[0][0]
    assert hook_marker.read_text(encoding="utf-8") == "2"


def test_terminate_process_kills_entire_process_group(tmp_path):
    if sys.platform == "win32":
        return

    import subprocess
    import time

    child_pid_file = tmp_path / "child.pid"
    wrapper_code = (
        f"import subprocess, sys, time; "
        f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
        f"open(r'{child_pid_file}', 'w').write(str(p.pid)); "
        f"time.sleep(30)"
    )
    wrapper = subprocess.Popen([sys.executable, "-c", wrapper_code], start_new_session=True)
    try:
        for _ in range(30):
            if child_pid_file.exists() and child_pid_file.read_text().strip():
                break
            time.sleep(0.05)

        child_pid = int(child_pid_file.read_text().strip())
        mgr = tm.TaskManager()
        assert mgr._terminate_process(wrapper.pid) is True
        wrapper.wait(timeout=3)

        time.sleep(0.1)
        assert not tm.is_pid_alive(child_pid)
    finally:
        if wrapper.poll() is None:
            wrapper.kill()


def test_send_task_alert_dispatches_to_requested_channels():
    with patch("task_manager._send_ios_notification", return_value=True) as mock_ios, \
         patch("task_manager._send_telegram_notification", return_value=True) as mock_tg:
        res = tm.send_task_alert(
            title="🔐 蝦皮需要登入驗證",
            message="請完成 OTP 驗證 <test>",
            channels="ios,telegram",
        )

    assert res == {"ios": True, "telegram": True}
    mock_ios.assert_called_once_with(title="🔐 蝦皮需要登入驗證", message="請完成 OTP 驗證 <test>")
    mock_tg.assert_called_once()
    assert "&lt;test&gt;" in mock_tg.call_args[0][0]


def test_audit_task_outcome_and_brain_event_callback(tmp_path):
    assert tm._audit_task_outcome(0, False, "all good")["task_status"] == "ok"
    assert tm._audit_task_outcome(1, False, "")["task_status"] == "error"
    assert tm._audit_task_outcome(0, True, "")["status_str"] == "逾時終止"
    err_audit = tm._audit_task_outcome(0, False, "Traceback (most recent call last):\nValueError: bad")
    assert err_audit["task_status"] == "error"
    assert err_audit["exit_code"] == 1

    log_file = tmp_path / "brain_evt.log"
    cmd = f'"{sys.executable}" -c "import sys; sys.stdout.write(chr(84)+chr(114)+chr(97)+chr(99)+chr(101)+chr(98)+chr(97)+chr(99)+chr(107)+chr(32)+chr(40)+chr(109)+chr(111)+chr(115)+chr(116)+chr(32)+chr(114)+chr(101)+chr(99)+chr(101)+chr(110)+chr(116)+chr(32)+chr(99)+chr(97)+chr(108)+chr(108)+chr(32)+chr(108)+chr(97)+chr(115)+chr(116)+chr(41)+chr(58)+chr(10))"'
    captured = []

    class _FakeResp:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self):
            return b'{"status":"ok","handled_by_brain":true}'

    def _fake_urlopen(req, timeout=40.0):
        captured.append((req.full_url, json.loads(req.data.decode("utf-8"))))
        return _FakeResp()

    with patch("task_manager.urllib.request.urlopen", side_effect=_fake_urlopen), \
         patch("memory_manager.memory_manager.log_interaction") as mock_log:
        rc = tm._run_wrapped_task(
            task_id="task_audit_1",
            name="Audit Check",
            log_file=str(log_file),
            ttl_minutes=5,
            notify="none",
            sync_memory=True,
            cwd=str(tmp_path),
            cmd=cmd,
        )

    assert rc == 0
    assert len(captured) == 1
    url, payload = captured[0]
    assert url.endswith("/api/internal/brain-event")
    assert payload["event_type"] == "task_summary"
    assert payload["task_status"] == "error"
    assert payload["notify_app"] is True
    mock_log.assert_not_called()
