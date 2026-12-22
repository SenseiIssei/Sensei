"""The gateway comes back when a tool needs it, and stays off when a person said so."""

from __future__ import annotations

import json
import logging
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from sensei import integrations, logs, revive
from sensei.config import settings


@pytest.fixture(autouse=True)
def _own_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sensei import config

    monkeypatch.setattr(config, "SENSEI_HOME", tmp_path / "sensei-home")


@pytest.fixture
def lifecycle(caplog: pytest.LogCaptureFixture):
    """The lifecycle logger writes to its file only; listen to it directly."""
    log = logging.getLogger("sensei.lifecycle")
    log.addHandler(caplog.handler)
    log.setLevel(logging.INFO)
    yield caplog
    log.removeHandler(caplog.handler)


@pytest.fixture
def claude_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / ".claude"))
    (tmp_path / ".claude").mkdir()
    return tmp_path / ".claude"


def _wire(claude_dir: Path, url: str) -> None:
    doc = {"hooks": {"PostToolUse": [{"matcher": "Bash", "hooks": [{"type": "http", "url": url}]}]}}
    (claude_dir / "settings.json").write_text(json.dumps(doc), encoding="utf-8")


@pytest.fixture
def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ── which port ───────────────────────────────────────────────────────────────


def test_the_hook_url_gives_the_port(claude_dir: Path) -> None:
    _wire(claude_dir, f"http://127.0.0.1:{settings.port}/hooks/claude/post-tool-use")
    assert revive.wired_port() == settings.port


def test_the_same_path_as_integrations() -> None:
    assert revive._HOOK_PATH == integrations.CLAUDE_HOOK_PATH


def test_nothing_wired_and_foreign_ports_are_left_alone(claude_dir: Path) -> None:
    assert revive.wired_port() is None
    _wire(claude_dir, "http://192.168.1.5:7000/hooks/claude/post-tool-use")
    assert revive.wired_port() is None
    _wire(claude_dir, "http://127.0.0.1:7000/something/else")
    assert revive.wired_port() is None
    (claude_dir / "settings.json").write_text("{not json", encoding="utf-8")
    assert revive.wired_port() is None


# ── ensure ───────────────────────────────────────────────────────────────────


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, str]]:
    calls: list[tuple[int, str]] = []
    monkeypatch.setattr(revive, "spawn", lambda port, by: calls.append((port, by)) or True)
    return calls


def test_starts_once_when_wired_and_silent(
    monkeypatch: pytest.MonkeyPatch, free_port: int, spawned: list[tuple[int, str]]
) -> None:
    monkeypatch.setattr(revive, "wired_port", lambda: free_port)
    assert revive.ensure("sensei mcp") == "started"
    assert spawned == [(free_port, "sensei mcp")]
    # Fifteen sessions at once: the others see the start under way.
    assert revive.ensure("sensei mcp") == "starting"
    assert len(spawned) == 1


def test_a_stale_start_does_not_block_forever(
    monkeypatch: pytest.MonkeyPatch, free_port: int, spawned: list[tuple[int, str]]
) -> None:
    monkeypatch.setattr(revive, "wired_port", lambda: free_port)
    revive._lock().parent.mkdir(parents=True, exist_ok=True)
    revive._lock().write_text("")
    old = time.time() - 60
    import os

    os.utime(revive._lock(), (old, old))
    assert revive.ensure("x") == "started"


def test_leaves_a_running_gateway_alone(
    monkeypatch: pytest.MonkeyPatch, spawned: list[tuple[int, str]]
) -> None:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        monkeypatch.setattr(revive, "wired_port", lambda: listener.getsockname()[1])
        assert revive.ensure("x") == "running"
    assert spawned == []


def test_a_gateway_that_came_up_meanwhile_is_not_started_twice(
    monkeypatch: pytest.MonkeyPatch, spawned: list[tuple[int, str]]
) -> None:
    answers = iter([False, True])
    monkeypatch.setattr(revive, "wired_port", lambda: 7000)
    monkeypatch.setattr(revive, "answering", lambda port: next(answers))
    assert revive.ensure("x") == "running"
    assert spawned == []
    assert not revive._lock().exists(), "the next start must not wait for this one"


def test_respects_off_stop_and_unwired(
    monkeypatch: pytest.MonkeyPatch, free_port: int, spawned: list[tuple[int, str]]
) -> None:
    monkeypatch.setattr(revive, "wired_port", lambda: None)
    assert revive.ensure("x") == "unwired"
    monkeypatch.setattr(revive, "wired_port", lambda: free_port)
    revive.mark_stopped("sensei stop")
    assert revive.ensure("x") == "stopped"
    revive._marker().unlink()
    monkeypatch.setattr(settings, "auto_start", False)
    assert revive.ensure("x") == "off"
    assert spawned == []


def test_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> int:
        raise RuntimeError("boom")

    monkeypatch.setattr(revive, "wired_port", broken)
    assert revive.ensure("x") == "failed"


# ── outside the caller's job ─────────────────────────────────────────────────


_REPORT = """
import json, os, sys
from sensei import revive
report = [revive._in_a_job(), os.environ["SENSEI_PROBE"], os.getcwd()]
with open(sys.argv[1] + ".part", "w", encoding="utf-8") as f:
    json.dump(report, f)
os.replace(sys.argv[1] + ".part", sys.argv[1])
"""


@pytest.mark.skipif(sys.platform != "win32", reason="job objects are a Windows thing")
def test_a_process_started_by_windows_is_in_no_job(tmp_path: Path) -> None:
    """With its folder, its environment and a path that needs quotes intact."""
    import os

    report = tmp_path / "with space" / "ä.json"
    report.parent.mkdir()
    env = {
        **os.environ,
        "SENSEI_PROBE": 'ü "quoted" = 1\nsecond line',
        "PYTHONPATH": os.pathsep.join(sys.path),
    }
    # A virtual environment's python.exe puts the real one in a job of its own.
    python = getattr(sys, "_base_executable", None) or sys.executable
    argv = [python, "-c", _REPORT, str(report)]
    assert revive._spawn_outside_jobs(argv, env, str(report.parent))
    deadline = time.monotonic() + 30
    while not report.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    in_a_job, probe, folder = json.loads(report.read_text(encoding="utf-8"))
    assert not in_a_job
    assert probe == env["SENSEI_PROBE"]
    assert Path(folder) == report.parent


@pytest.mark.skipif(sys.platform != "win32", reason="job objects are a Windows thing")
@pytest.mark.parametrize(
    ("in_a_job", "windows_helps", "own_starts"),
    [(True, True, 0), (True, False, 1), (False, True, 1)],
)
def test_windows_starts_it_only_out_of_a_job(
    monkeypatch: pytest.MonkeyPatch, in_a_job: bool, windows_helps: bool, own_starts: int
) -> None:
    asked: list[list[str]] = []
    own: list[list[str]] = []
    monkeypatch.setattr(revive, "_in_a_job", lambda: in_a_job)
    monkeypatch.setattr(
        revive,
        "_spawn_outside_jobs",
        lambda argv, env, folder: asked.append(argv) or windows_helps,
    )
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **_: own.append(argv))
    assert revive.spawn(7123, "x")
    assert len(asked) == int(in_a_job)
    assert len(own) == own_starts
    assert (asked + own)[0][-2:] == ["--port", "7123"]


# ── the gateway's notes ──────────────────────────────────────────────────────


def test_start_and_stop_notes(lifecycle: pytest.LogCaptureFixture) -> None:
    revive.mark_stopped("Quit in the tray")
    revive.started(7000, "gateway")
    assert revive.stopped_on_purpose() is None, "a start undoes a stop"
    record = json.loads(revive._pid_file().read_text())
    assert record["port"] == 7000
    assert "Started gateway" in lifecycle.text

    revive.stopped("Ctrl+C", deliberate=True)
    assert not revive._pid_file().exists()
    assert "Ctrl+C" in (revive.stopped_on_purpose() or "")

    revive.started(7000, "gateway")
    revive.stopped("SIGTERM", deliberate=False)
    assert revive.stopped_on_purpose() is None


def test_a_run_that_never_said_goodbye_is_reported(lifecycle: pytest.LogCaptureFixture) -> None:
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    revive._pid_file().parent.mkdir(parents=True, exist_ok=True)
    revive._pid_file().write_text(json.dumps({"pid": gone.pid, "started": "yesterday"}))
    revive.started(7000, "gateway")
    assert "ended without stopping" in lifecycle.text
    assert "yesterday" in lifecycle.text


def test_another_process_does_not_remove_the_running_gateways_note() -> None:
    revive._pid_file().parent.mkdir(parents=True, exist_ok=True)
    revive._pid_file().write_text(json.dumps({"pid": 1, "port": 7000}))
    revive.stopped("the server ended", deliberate=False)
    assert revive._pid_file().exists()


# ── sensei stop ──────────────────────────────────────────────────────────────


_HEALTH_ONLY = """
import http.server, sys
class Health(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"status": "ok", "version": "1.2.3"}')
server = http.server.HTTPServer(("127.0.0.1", 0), Health)
print(server.server_port, flush=True)
server.serve_forever()
"""


def _note(**record: object) -> None:
    revive._pid_file().parent.mkdir(parents=True, exist_ok=True)
    revive._pid_file().write_text(json.dumps(record))


def test_stop_ends_the_gateway_and_keeps_it_off(capsys: pytest.CaptureFixture[str]) -> None:
    argv = [sys.executable, "-c", _HEALTH_ONLY]
    child = subprocess.Popen(argv, stdout=subprocess.PIPE)  # noqa: S603 - our own script
    try:
        assert child.stdout is not None
        _note(pid=child.pid, port=int(child.stdout.readline()), version="1.2.3")
        assert revive.run_stop() == 0
        assert child.wait(timeout=10) is not None
        assert "stays off" in capsys.readouterr().out
        assert revive.stopped_on_purpose()
        assert not revive._pid_file().exists()
    finally:
        child.kill()


def test_stop_leaves_a_process_that_got_the_old_id_alone(
    capsys: pytest.CaptureFixture[str], free_port: int
) -> None:
    """After a power cut the note is still there and its id may be a game's."""
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        _note(pid=other.pid, port=free_port, version="1.2.3")
        assert revive.run_stop() == 0
        assert other.poll() is None
        assert "left alone" in capsys.readouterr().out
        assert revive.stopped_on_purpose()
    finally:
        other.kill()


def test_stop_without_a_gateway_still_keeps_it_off() -> None:
    assert revive.run_stop() == 0
    assert revive.stopped_on_purpose()


# ── reports ──────────────────────────────────────────────────────────────────


def test_hook_status(monkeypatch: pytest.MonkeyPatch, free_port: int) -> None:
    monkeypatch.setattr(revive, "wired_port", lambda: None)
    assert revive.hook_status() is None
    monkeypatch.setattr(revive, "wired_port", lambda: free_port)
    reached, text = revive.hook_status() or (True, "")
    assert not reached and "uncompressed" in text
    revive.mark_stopped("sensei stop")
    assert "on purpose" in (revive.hook_status() or (True, ""))[1]


def test_no_terminal_means_no_console_log(monkeypatch: pytest.MonkeyPatch) -> None:
    class File:
        def isatty(self) -> bool:
            return False

    monkeypatch.setattr(sys, "stdout", File())
    assert not logs.interactive()
    assert logs.uvicorn_options() == {"log_config": None, "access_log": False}
    monkeypatch.setattr(sys, "stdout", None)
    assert not logs.interactive()
