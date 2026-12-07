"""Tests for X-Gateway-Tag injection in omp_singleton and herdr_coordinator."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import brain_engine  # noqa: F401
import omp_singleton
from scripts import herdr_coordinator
SAMPLE_MODELS_YML = """providers:
  Gemini-GW-LB:
    baseUrl: http://127.0.0.1:8786/v1
    auth: none
    api: openai-completions
    models:
      - id: gemini-4-hydrogen
        name: Gemini 4 Hydrogen (LB)
  other-provider:
    baseUrl: https://api.example.com/v1
    apiKey: dummy-key
"""


def test_ensure_omp_gateway_tag_agent_dir_injects_header(tmp_path):
    src_dir = tmp_path / "src_agent"
    src_dir.mkdir()
    (src_dir / "models.yml").write_text(SAMPLE_MODELS_YML, encoding="utf-8")
    (src_dir / "config.yml").write_text("theme:\n  dark: titanium\n", encoding="utf-8")
    (src_dir / "sessions").mkdir()

    overlay_root = tmp_path / "overlays"
    out_dir = omp_singleton._ensure_omp_gateway_tag_agent_dir(
        "brain",
        overlay_root=overlay_root,
        source_agent_dir=src_dir,
    )
    assert out_dir is not None
    out_path = Path(out_dir)
    assert (out_path / "config.yml").is_symlink()
    assert (out_path / "sessions").is_symlink()

    rendered_yml = (out_path / "models.yml").read_text(encoding="utf-8")
    assert '      X-Gateway-Tag: "brain"' in rendered_yml
    assert rendered_yml.count("X-Gateway-Tag:") == 1


def test_build_omp_subprocess_env_defaults_to_brain_and_allows_override(monkeypatch, tmp_path):
    monkeypatch.delenv("OMP_GATEWAY_TAG", raising=False)
    monkeypatch.setattr(
        omp_singleton,
        "_ensure_omp_gateway_tag_agent_dir",
        lambda tag: str(tmp_path / f"overlay_{tag}"),
    )

    env_default = omp_singleton._build_omp_subprocess_env(base_env={"PATH": "/usr/bin"})
    assert env_default["OMP_GATEWAY_TAG"] == "brain"
    assert env_default["PI_CODING_AGENT_DIR"] == str(tmp_path / "overlay_brain")

    monkeypatch.setenv("OMP_GATEWAY_TAG", "brain:custom")
    env_override = omp_singleton._build_omp_subprocess_env(base_env={"PATH": "/usr/bin"})
    assert env_override["OMP_GATEWAY_TAG"] == "brain:custom"
    assert env_override["PI_CODING_AGENT_DIR"] == str(tmp_path / "overlay_brain:custom")


def test_omp_resident_and_subprocess_pass_injected_env(monkeypatch, tmp_path):
    captured_envs: list[dict] = []

    class _FakeSubproc:
        def __init__(self, cmd, **kwargs):
            captured_envs.append(dict(kwargs.get("env") or {}))
            self.stdin = MagicMock()
            self.stdout = iter([])
            self.stderr = MagicMock()
            self.returncode = 0

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def terminate(self):
            pass

        def kill(self):
            pass

    monkeypatch.delenv("OMP_GATEWAY_TAG", raising=False)
    monkeypatch.setattr(
        omp_singleton,
        "_ensure_omp_gateway_tag_agent_dir",
        lambda tag: str(tmp_path / f"agent_{tag}"),
    )
    monkeypatch.setattr(omp_singleton.subprocess, "Popen", _FakeSubproc)

    eng = omp_singleton.OmpBrainEngine()
    monkeypatch.setattr(eng, "_resolve_omp_bin", lambda: "/usr/local/bin/omp")
    monkeypatch.setattr(eng._worker, "_resolve_omp_bin", lambda: "/usr/local/bin/omp")
    monkeypatch.setattr(eng._worker, "_wait_for_rpc_response", lambda *a, **kw: {"result": {"sessionId": "sess-12345678"}})
    monkeypatch.setattr(eng._worker, "_set_model_unlocked", lambda *a, **kw: True)
    monkeypatch.setattr(eng._worker, "_save_session_state", lambda: None)
    eng._worker.session_state_path = tmp_path / "omp_acp_session.json"

    eng._worker._start_unlocked(force_new_session=True)
    assert len(captured_envs) == 1
    assert captured_envs[0]["OMP_GATEWAY_TAG"] == "brain"
    assert captured_envs[0]["PI_CODING_AGENT_DIR"] == str(tmp_path / "agent_brain")

    list(eng._send_query_stream_subprocess("ping"))
    assert len(captured_envs) == 2
    assert captured_envs[1]["OMP_GATEWAY_TAG"] == "brain"
    assert captured_envs[1]["PI_CODING_AGENT_DIR"] == str(tmp_path / "agent_brain")


def test_ensure_omp_gateway_tag_agent_dir_truncates_to_32_chars(tmp_path):
    src_dir = tmp_path / "src_agent"
    src_dir.mkdir()
    (src_dir / "models.yml").write_text(SAMPLE_MODELS_YML, encoding="utf-8")

    overlay_root = tmp_path / "overlays"
    long_tag = "herdr:very-long-agent-label-exceeding-32-chars"
    out_dir = omp_singleton._ensure_omp_gateway_tag_agent_dir(
        long_tag,
        overlay_root=overlay_root,
        source_agent_dir=src_dir,
    )
    assert out_dir is not None
    out_path = Path(out_dir)
    assert len(out_path.name) <= 32
    rendered_yml = (out_path / "models.yml").read_text(encoding="utf-8")
    expected_tag = long_tag[:32]
    assert f'      X-Gateway-Tag: "{expected_tag}"' in rendered_yml


def test_build_herdr_gateway_tag_format_and_length_cap():
    tag = herdr_coordinator.build_herdr_gateway_tag("gemini-ai-gateway", "gw-tag-impl")
    assert tag == "herdr:gw-tag-impl"
    assert len(tag) <= 32

    long_tag = herdr_coordinator.build_herdr_gateway_tag(
        "very-long-project-name-exceeding-limit",
        "very-long-agent-task-label-name-here",
    )
    assert long_tag.startswith("herdr:")
    assert "/" not in long_tag
    assert len(long_tag) == 32
    assert long_tag == "herdr:very-long-agent-task-label"


def test_spawn_herdr_agent_injects_gateway_tag_env(monkeypatch, tmp_path):
    proj_dir = tmp_path / "demo-project"
    proj_dir.mkdir()
    overlay_dir = str(tmp_path / "overlay_herdr")

    recorded_cmds: list[list[str]] = []

    def _fake_run_herdr(cmd_args, timeout=30.0):
        recorded_cmds.append(list(cmd_args))
        res = MagicMock()
        res.returncode = 0
        res.stderr = ""
        if cmd_args[:2] == ["tab", "create"]:
            res.stdout = '{"result": {"root_pane": {"pane_id": "p99", "tab_id": "t88"}}}'
        else:
            res.stdout = "{}"
        return res

    monkeypatch.setattr(herdr_coordinator, "run_herdr_cmd", _fake_run_herdr)
    monkeypatch.setattr(herdr_coordinator.time, "sleep", lambda *_: None)
    monkeypatch.setattr(herdr_coordinator.time, "strftime", lambda *_: "135022")
    monkeypatch.setattr(
        herdr_coordinator,
        "_prepare_herdr_gateway_tag_agent_dir",
        lambda tag: overlay_dir,
    )

    out = herdr_coordinator.spawn_herdr_agent(
        cwd=str(proj_dir),
        label="fix-bug",
        kind="omp",
    )
    assert out["success"] is True
    assert out["gateway_tag"] == "herdr:fix-bug"

    tab_cmd = recorded_cmds[0]
    assert "OMP_GATEWAY_TAG=herdr:fix-bug" in tab_cmd
    assert f"PI_CODING_AGENT_DIR={overlay_dir}" in tab_cmd

    recorded_cmds.clear()
    out_default = herdr_coordinator.spawn_herdr_agent(
        cwd=str(proj_dir),
        kind="omp",
    )
    assert out_default["success"] is True
    assert out_default["agent"] == "omp-135022"
    assert out_default["gateway_tag"] == "herdr:omp-135022"
    assert "OMP_GATEWAY_TAG=herdr:omp-135022" in recorded_cmds[0]


def test_herdr_coordinator_standalone_subprocess_prepares_overlay_without_circular_import(tmp_path):
    """Verify scripts/herdr_coordinator.py can build PI_CODING_AGENT_DIR in a fresh Python process without pre-importing brain_engine."""
    import subprocess

    src_dir = tmp_path / "src_agent"
    src_dir.mkdir()
    (src_dir / "models.yml").write_text(SAMPLE_MODELS_YML, encoding="utf-8")
    overlay_root = tmp_path / "overlays"

    code = (
        "import sys; "
        f"sys.path.insert(0, {str(ROOT)!r}); "
        "from pathlib import Path; "
        "from scripts import herdr_coordinator; "
        "out = herdr_coordinator._prepare_herdr_gateway_tag_agent_dir("
        "'herdr:demo/standalone-test', "
        f"overlay_root=Path({str(overlay_root)!r}), "
        f"source_agent_dir=Path({str(src_dir)!r})"
        "); "
        "assert out is not None, 'overlay should not be None'; "
        "print(out)"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, proc.stderr
    out_dir = Path(proc.stdout.strip())
    assert out_dir.is_dir()
    rendered = (out_dir / "models.yml").read_text(encoding="utf-8")
    assert '      X-Gateway-Tag: "herdr:demo/standalone-test"' in rendered
