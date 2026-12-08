import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

SKILL_SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "colab-runner" / "scripts"
if str(SKILL_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SKILL_SCRIPTS))

import colab_tool  # noqa: E402
import colab_worker  # noqa: E402
from scripts import setup_wizard  # noqa: E402


def _cp(args, rc=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args=args, returncode=rc, stdout=stdout, stderr=stderr)


def test_colab_runner_manifest_discovered_by_setup_wizard():
    manifests = setup_wizard.load_all_manifests()
    assert "colab-runner" in manifests
    assert manifests["colab-runner"]["category"] == "compute"
    assert manifests["colab-runner"]["prerequisites"]["binaries"][0]["cmd"] == "colab"


def test_provision_session_falls_back_from_l4_timeout_to_t4():
    calls = []

    def fake_runner(cmd, **_kwargs):
        calls.append(cmd)
        if "L4" in cmd:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=55)
        if "stop" in cmd:
            return _cp(cmd, rc=0, stdout="[colab] Session terminated.")
        if "sessions" in cmd:
            return _cp(cmd, rc=0, stdout="[colab] No active sessions found on server.")
        if "T4" in cmd:
            return _cp(cmd, rc=0, stdout="[colab] Session READY (allocated T4).")
        return _cp(cmd, rc=0)

    gpu = colab_worker.provision_session_with_fallback(
        "/usr/local/bin/colab",
        ["--auth=adc"],
        "colab-abc123",
        ["L4", "T4"],
        provision_wait_sec=0,
        runner=fake_runner,
    )
    assert gpu == "T4"
    assert any("L4" in c for c in calls)
    assert any("stop" in c for c in calls)
    assert any("T4" in c for c in calls)


def test_provision_session_retries_across_rounds_until_capacity_available():
    attempts = []

    def fake_runner(cmd, **_kwargs):
        attempts.append(cmd)
        if "new" in cmd:
            # Fail first full round (A100 & T4), succeed on round 2 A100
            new_calls = [c for c in attempts if "new" in c]
            if len(new_calls) <= 2:
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=55)
            if "A100" in cmd:
                return _cp(cmd, rc=0, stdout="[colab] Session READY (allocated A100).")
            return _cp(cmd, rc=0, stdout="[colab] Session terminated.")
        if "sessions" in cmd:
            return _cp(cmd, rc=0, stdout="[colab] No active sessions found on server.")
        return _cp(cmd, rc=0)

    with patch.object(colab_worker.time, "sleep") as mock_sleep:
        gpu = colab_worker.provision_session_with_fallback(
            "/usr/local/bin/colab",
            ["--auth=adc"],
            "colab-retry01",
            ["A100", "T4"],
            provision_wait_sec=1800,
            retry_interval_sec=15.0,
            runner=fake_runner,
        )
    assert gpu == "A100"
    assert mock_sleep.call_count == 1
    new_gpus = [c[c.index("--gpu") + 1] for c in attempts if "new" in c]
    assert new_gpus == ["A100", "T4", "A100"]


def test_provision_session_rejects_silent_downgrade_to_t4_and_stops_vm():
    calls = []
    stats = {}

    def fake_runner(cmd, **_kwargs):
        calls.append(cmd)
        if "new" in cmd:
            gpu_req = cmd[cmd.index("--gpu") + 1]
            new_calls = [c for c in calls if "new" in c]
            # Round 1: A100 silently downgraded to T4; L4 times out
            if len(new_calls) == 1 and gpu_req == "A100":
                return _cp(cmd, rc=0, stdout="[colab] Session READY. Allocated NVIDIA Tesla T4.")
            if len(new_calls) == 2 and gpu_req == "L4":
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=55)
            # Round 2: A100 genuinely allocated
            return _cp(cmd, rc=0, stdout="[colab] Session READY. Allocated NVIDIA A100-SXM4-40GB.")
        if "stop" in cmd:
            return _cp(cmd, rc=0, stdout="[colab] Session terminated.")
        if "sessions" in cmd:
            return _cp(cmd, rc=0, stdout="[colab] No active sessions found on server.")
        return _cp(cmd, rc=0)

    with patch.object(colab_worker.time, "sleep") as mock_sleep:
        gpu = colab_worker.provision_session_with_fallback(
            "/usr/local/bin/colab",
            ["--auth=adc"],
            "colab-strict01",
            ["A100", "L4"],
            strict_gpu=True,
            provision_wait_sec=1800,
            retry_interval_sec=15.0,
            stats_out=stats,
            runner=fake_runner,
        )

    assert gpu == "A100"
    assert mock_sleep.call_count == 1
    assert stats["rejected_downgrades"] == 1
    assert "silently allocated T4" in stats["rejected_details"][0]
    stop_calls = [c for c in calls if "stop" in c]
    assert len(stop_calls) >= 2


def test_provision_session_probes_nvidia_smi_and_rejects_downgrade_when_cli_silent():
    calls = []
    stats = {}

    def fake_runner(cmd, **kwargs):
        calls.append(cmd)
        if "new" in cmd:
            return _cp(cmd, rc=0, stdout="[colab] Session READY.")
        if "sessions" in cmd:
            return _cp(cmd, rc=0, stdout="[colab] No active sessions found on server.")
        if "exec" in cmd and "nvidia-smi" in (kwargs.get("input") or ""):
            return _cp(cmd, rc=0, stdout="__COLAB_GPU_PROBE__:Tesla T4\n")
        if "stop" in cmd:
            return _cp(cmd, rc=0, stdout="[colab] Session terminated.")
        return _cp(cmd, rc=0)

    with pytest.raises(RuntimeError, match="已拒絕靜默降級 2 次"):
        colab_worker.provision_session_with_fallback(
            "/usr/local/bin/colab",
            ["--auth=adc"],
            "colab-strict02",
            ["A100", "L4"],
            strict_gpu=True,
            provision_wait_sec=0,
            stats_out=stats,
            runner=fake_runner,
        )

    assert stats["rejected_downgrades"] == 2
    assert len([c for c in calls if "stop" in c]) == 2

def test_execute_job_always_stops_vm_and_delivers_to_assistant_app_only(tmp_path):
    in_img = tmp_path / "portrait.jpg"
    in_img.write_bytes(b"fake-jpg-bytes")
    script = tmp_path / "job.py"
    script.write_text("print('hi')\n", encoding="utf-8")
    fake_colab = tmp_path / "colab"
    fake_colab.write_text("#!/bin/sh\n", encoding="utf-8")

    job_dir = tmp_path / "job_state"
    job_dir.mkdir()
    job_file = job_dir / "job.json"
    job_file.write_text(
        json.dumps(
            {
                "job_id": "colab_test_001",
                "title": "測試人像處理",
                "session_name": "colab-t001",
                "script_path": str(script),
                "inputs": [str(in_img)],
                "pip_packages": ["pillow"],
                "gpus": ["L4", "T4"],
                "timeout_sec": 300,
                "auth": "adc",
                "generate_gallery": True,
                "task_prompt": "測試把臉修小",
                "colab_bin": str(tmp_path / "colab"),
            }
        ),
        encoding="utf-8",
    )

    reports_dir = tmp_path / "reports"
    commands_seen = []

    def fake_runner(cmd, **kwargs):
        commands_seen.append((cmd, kwargs.get("input")))
        if "new" in cmd:
            return _cp(cmd, rc=0, stdout="READY (allocated L4)")
        if "install" in cmd:
            return _cp(cmd, rc=0, stdout="Installed")
        if "upload" in cmd:
            return _cp(cmd, rc=0, stdout="Uploaded")
        if "exec" in cmd:
            stdin_code = kwargs.get("input") or ""
            if "__COLAB_OUTPUTS__" in stdin_code:
                return _cp(cmd, rc=0, stdout='__COLAB_OUTPUTS__:["edited.png"]\n')
            return _cp(cmd, rc=0, stdout="OK\n")
        if "download" in cmd:
            local_dest = Path(cmd[-1])
            local_dest.parent.mkdir(parents=True, exist_ok=True)
            local_dest.write_bytes(b"fake-png-bytes")
            return _cp(cmd, rc=0, stdout="Downloaded")
        if "stop" in cmd:
            return _cp(cmd, rc=0, stdout="Stopped")
        if "sessions" in cmd:
            return _cp(cmd, rc=0, stdout="[colab] No active sessions found on server.")
        return _cp(cmd, rc=0)

    captured_notifications = []

    def fake_notify(**kwargs):
        captured_notifications.append(kwargs)
        return True

    with patch.object(colab_worker.settings, "REPORTS_DIR", reports_dir), \
         patch.object(colab_worker, "_notify_assistant_app", side_effect=fake_notify):
        rc = colab_worker.execute_job(job_file, runner=fake_runner)

    assert rc == 0
    status = json.loads((job_dir / "status.json").read_text(encoding="utf-8"))
    assert status["stage"] == "done"
    assert status["gpu_used"] == "L4"
    assert status["vm_stopped"] is True
    assert len(status["outputs"]) == 1
    assert (reports_dir / "colab_test_001_0_edited.png").exists()
    assert (reports_dir / "colab_test_001_gallery.html").exists()

    # Verify stop & sessions verification ran and exec passed --timeout
    exec_cmds = [cmd for cmd, _ in commands_seen if "exec" in cmd]
    assert exec_cmds and all("--timeout" in cmd for cmd in exec_cmds)
    assert any("stop" in cmd for cmd, _ in commands_seen)
    assert any("sessions" in cmd for cmd, _ in commands_seen)
    assert "/reports/colab_test_001_0_edited.png" in captured_notifications[0]["worker_output"]
    assert "/reports/colab_test_001_gallery.html" in captured_notifications[0]["worker_output"]


def test_execute_job_guarantees_vm_stop_even_when_remote_script_fails(tmp_path):
    script = tmp_path / "bad_job.py"
    script.write_text("raise RuntimeError('boom')\n", encoding="utf-8")
    fake_colab = tmp_path / "colab"
    fake_colab.write_text("#!/bin/sh\n", encoding="utf-8")

    job_dir = tmp_path / "job_fail"
    job_dir.mkdir()
    job_file = job_dir / "job.json"
    job_file.write_text(
        json.dumps(
            {
                "job_id": "colab_fail_001",
                "title": "失敗保護測試",
                "session_name": "colab-f001",
                "script_path": str(script),
                "inputs": [],
                "pip_packages": [],
                "gpus": ["T4"],
                "timeout_sec": 300,
                "auth": "oauth2",
                "generate_gallery": True,
                "colab_bin": str(tmp_path / "colab"),
            }
        ),
        encoding="utf-8",
    )

    reports_dir = tmp_path / "reports"
    stop_called = False

    def fake_runner(cmd, **kwargs):
        nonlocal stop_called
        if "stop" in cmd:
            stop_called = True
            return _cp(cmd, rc=0)
        if "sessions" in cmd:
            return _cp(cmd, rc=0, stdout="[colab] No active sessions found on server.")
        if "exec" in cmd and "job.py" in (kwargs.get("input") or ""):
            tb_out = (
                "Loading model weights...\n"
                "Traceback (most recent call last):\n"
                "  File \"/content/job.py\", line 42, in <module>\n"
                "    pipe.to('cuda')\n"
                "RuntimeError: CUDA out of memory. Tried to allocate 4.00 GiB\n"
            )
            return _cp(
                cmd,
                rc=1,
                stdout=tb_out,
                stderr="\n__COLAB_JOB_FAILED__ rc=1\n" + tb_out,
            )
        return _cp(cmd, rc=0)

    captured_notifications = []

    with patch.object(colab_worker.settings, "REPORTS_DIR", reports_dir), \
         patch.object(colab_worker, "_notify_assistant_app", side_effect=lambda **kw: captured_notifications.append(kw) or True):
        rc = colab_worker.execute_job(job_file, runner=fake_runner)

    assert rc == 1
    assert stop_called is True
    status = json.loads((job_dir / "status.json").read_text(encoding="utf-8"))
    assert status["stage"] == "error"
    assert status["vm_stopped"] is True
    assert "Traceback (most recent call last):" in status["error"]
    assert "RuntimeError: CUDA out of memory" in status["error"]
    assert captured_notifications[0]["ok"] is False
    assert "RuntimeError: CUDA out of memory" in captured_notifications[0]["worker_output"]
    assert "已關閉" in captured_notifications[0]["worker_output"]
    gallery_html = (reports_dir / "colab_fail_001_gallery.html").read_text(encoding="utf-8")
    assert "RuntimeError: CUDA out of memory" in gallery_html
    assert "File &quot;/content/job.py&quot;, line 42" in gallery_html


def test_submit_fast_handoff_uses_app_only_and_cleanup_hook(tmp_path):
    in_img = tmp_path / "photo.png"
    in_img.write_bytes(b"png")
    script = tmp_path / "user_job.py"
    script.write_text("print('done')\n", encoding="utf-8")

    spawn_calls = []

    class DummyTM:
        def spawn(self, **kwargs):
            spawn_calls.append(kwargs)
            return {"success": True, "task_id": "t_123456"}

    args = MagicMock(
        title="彈性測試任務",
        prompt="測試需求",
        script=str(script),
        script_stdin=False,
        input=[str(in_img)],
        pip=["pillow"],
        gpus="",
        allow_downgrade=False,
        timeout_sec=600,
        provision_wait_sec=None,
        auth="auto",
        no_gallery=False,
    )

    jobs_dir = tmp_path / "colab_jobs"
    with patch.object(colab_tool, "JOBS_DIR", jobs_dir), \
         patch.object(colab_tool, "resolve_colab_bin", return_value="/usr/local/bin/colab"), \
         patch.object(colab_tool, "TaskManager", return_value=DummyTM()):
        res = colab_tool.cmd_submit(args)
        assert res["status"] == "queued"
        assert res["gpus"] == ["A100", "L4"]
        assert res["strict_gpu"] is True
        assert res["provision_wait_sec"] == 1800
        assert res["task_id"] == "t_123456"
        assert len(spawn_calls) == 1
        assert spawn_calls[0]["ttl_minutes"] >= 55
        assert spawn_calls[0]["notify"] is None
        assert "cleanup-session" in spawn_calls[0]["on_fail_cmd"]
        assert res["session_name"] in spawn_calls[0]["on_fail_cmd"]
        stat_by_job = colab_tool.cmd_status(res["job_id"])
        stat_by_task = colab_tool.cmd_status("t_123456")
        assert stat_by_job["job_id"] == res["job_id"]
        assert stat_by_task["task_id"] == "t_123456"
