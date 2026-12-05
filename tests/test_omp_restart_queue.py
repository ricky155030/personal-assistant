import json
import queue
from pathlib import Path
from unittest.mock import patch

import brain_engine  # noqa: F401  # ensure router initialized before omp_singleton
from omp_singleton import OmpResidentWorker


class _FakePipe:
    def __init__(self, lines):
        self._lines = list(lines)

    def readline(self):
        if self._lines:
            return self._lines.pop(0)
        return ""


class _FakeStdin:
    def __init__(self, on_write):
        self._on_write = on_write
        self.closed = False

    def write(self, data):
        for line in data.splitlines():
            if line.strip():
                self._on_write(json.loads(line))

    def flush(self):
        pass


class _FakeProc:
    def __init__(self):
        self._responses = queue.Queue()
        self.stdout = self
        self.stdin = _FakeStdin(self._handle_rpc)

    def _handle_rpc(self, msg):
        method = msg.get("method")
        req_id = msg.get("id")
        if method == "initialize":
            self._responses.put(json.dumps({"jsonrpc": "2.0", "id": req_id, "result": {"protocolVersion": 1}}) + "\n")
        elif method == "session/new":
            self._responses.put(json.dumps({"jsonrpc": "2.0", "id": req_id, "result": {"sessionId": "new-sess-123"}}) + "\n")

    def readline(self):
        try:
            return self._responses.get(timeout=2.0)
        except queue.Empty:
            return ""

    def poll(self):
        return None

    def terminate(self):
        pass

    def wait(self, timeout=None):
        return 0

    def kill(self):
        pass


def test_restart_isolates_stdout_queue_from_stale_eof(tmp_path: Path):
    worker = OmpResidentWorker(model="Gemini-GW-LB/gemini-4-hydrogen")
    worker.cwd = str(tmp_path)
    stale_queue = worker.stdout_queue
    stale_queue.put(None)  # 模擬舊 _reader 結束時放入的 EOF 哨兵

    fake_proc = _FakeProc()
    with (
        patch.object(worker, "_resolve_omp_bin", return_value="/usr/local/bin/omp"),
        patch.object(worker, "_clear_saved_session"),
        patch.object(worker, "_save_session_state"),
        patch.object(worker, "_set_model_unlocked"),
        patch("omp_singleton.subprocess.Popen", return_value=fake_proc),
    ):
        worker._start_unlocked(force_new_session=True)

    assert worker._is_ready is True
    assert worker.session_id == "new-sess-123"
    assert worker.stdout_queue is not stale_queue
    assert stale_queue.get_nowait() is None
