"""`sensei-mcp` (rust/sensei_mcp): waits in place of `sensei mcp`, answers the same.

Needs the built program: `cargo build --release` in rust/sensei_mcp, or its path
in SENSEI_MCP_NATIVE. CI builds it and sets that, so there it cannot be skipped.
"""

from __future__ import annotations

import io
import json
import os
import queue
import socket
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from sensei import __version__, mcp_server, mcp_stdio

REPO = Path(__file__).resolve().parents[2]
_SUFFIX = ".exe" if sys.platform == "win32" else ""
_NAMED = os.environ.get("SENSEI_MCP_NATIVE", "")
NATIVE = Path(_NAMED or REPO / "rust/sensei_mcp/target/release" / f"sensei-mcp{_SUFFIX}")

built = pytest.mark.skipif(not _NAMED and not NATIVE.is_file(), reason="sensei-mcp is not built")
unix = pytest.mark.skipif(sys.platform == "win32", reason="needs a script as a program")

# The real server, from this checkout.
PYTHON_SERVER = [sys.executable, "-m", "sensei.cli", "mcp"]

# A server that does what a call tells it to, and says who it is.
FAKE_SERVER = """
import json, os, pathlib, sys, time
pathlib.Path("started").touch()
greeting = None
for line in sys.stdin:
    message = json.loads(line)
    if message["method"] == "initialize":
        greeting = message["params"]
        result = {}
    elif "id" not in message:
        continue
    else:
        args = message["params"]["arguments"]
        if args.get("do") == "die":
            sys.stdout.write('{"jsonrpc":"2.0","id":')
            sys.stdout.flush()
            os._exit(3)
        time.sleep(args.get("sleep", 0))
        result = {"pid": os.getpid(), "greeting": greeting, "echo": args.get("echo")}
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
"""


def _request(msg_id: Any, method: str, **params: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params}


def _call(msg_id: Any, name: str = "x", **arguments: Any) -> dict[str, Any]:
    return _request(msg_id, "tools/call", name=name, arguments=arguments)


INIT = _request(
    1,
    "initialize",
    protocolVersion="2025-06-18",
    capabilities={},
    clientInfo={"name": "client", "version": "1"},
)


def _env(home: Path, **extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("SENSEI_")}
    here = str(Path(__file__).resolve().parents[1])
    return {**env, "HOME": str(home), "USERPROFILE": str(home), "PYTHONPATH": here, **extra}


class Client:
    """An MCP client on the other end of the pipes, reading in the background."""

    def __init__(self, home: Path, *args: str, program: Path = NATIVE, **env: str) -> None:
        self.proc = subprocess.Popen(  # noqa: S603 - the program under test
            [str(program), *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            cwd=home,
            env=_env(home, **env),
        )
        self.lines: queue.Queue[bytes] = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self.proc.stdout
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(b"")

    def send(self, *messages: dict[str, Any] | bytes) -> None:
        assert self.proc.stdin
        for m in messages:
            self.proc.stdin.write((m if isinstance(m, bytes) else json.dumps(m).encode()) + b"\n")
        self.proc.stdin.flush()

    def receive(self, timeout: float = 30) -> dict[str, Any]:
        line = self.lines.get(timeout=timeout)
        assert line, "the program ended"
        return json.loads(line)

    def ask(self, message: dict[str, Any]) -> dict[str, Any]:
        self.send(message)
        return self.receive()

    def rest(self) -> list[bytes]:
        """Close the input and collect everything up to the end."""
        assert self.proc.stdin
        self.proc.stdin.close()
        lines = list(iter(lambda: self.lines.get(timeout=30), b""))
        assert self.proc.wait(timeout=30) == 0
        return lines


@pytest.fixture
def connect(tmp_path: Path):
    """Start clients against the fake server; whatever is left ends with the test."""
    # As after `sensei stop`: these tests must not go looking for a gateway.
    (tmp_path / ".sensei").mkdir()
    (tmp_path / ".sensei" / "stopped").touch()
    fake = tmp_path / "fake.py"
    fake.write_text(FAKE_SERVER, encoding="utf-8")
    clients: list[Client] = []

    def start(*args: str, server: list[str] | None = None, **env: str) -> Client:
        command = [sys.executable, "-I", str(fake)] if server is None else server
        clients.append(Client(tmp_path, *args, "--", *command, **env))
        return clients[-1]

    yield start
    for client in clients:
        client.proc.kill()
        client.proc.wait(timeout=10)
        client.proc.stdin.close()
        client.proc.stdout.close()


def _alive(pid: int) -> bool:
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True
    import ctypes

    kernel = ctypes.WinDLL("kernel32")
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = ctypes.c_void_p(kernel.OpenProcess(0x00100000, False, pid))  # SYNCHRONIZE
    if not handle:
        return False
    try:
        return kernel.WaitForSingleObject(handle, 0) == 0x102  # WAIT_TIMEOUT
    finally:
        kernel.CloseHandle(handle)


def _ends(pid: int, within: float = 15) -> bool:
    deadline = time.monotonic() + within
    while _alive(pid):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)
    return True


def test_the_generated_answers_are_current() -> None:
    """Not built from hand-copied schemas: scripts/gen_mcp_native.py asks the
    Python server. When this fails, run that script."""
    out = subprocess.run(  # noqa: S603 - our own script
        [sys.executable, str(REPO / "scripts" / "gen_mcp_native.py"), "--check"],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert out.returncode == 0, out.stderr


@built
class TestSameAnswers:
    """Line for line what `sensei.mcp_stdio` says to the same input."""

    @pytest.fixture(autouse=True)
    def _store(self, tmp_path, monkeypatch):
        monkeypatch.setattr("sensei.config.settings.ccr_cache_dir", str(tmp_path / "ccr"))
        monkeypatch.setattr("sensei.config.settings.mcp_file_roots", "")
        monkeypatch.setattr(mcp_server, "_router", None)
        monkeypatch.setattr(mcp_server, "_store", None)

    def _compare(self, client: Client, messages: list[dict[str, Any] | bytes]) -> list[bytes]:
        lines = [m if isinstance(m, bytes) else json.dumps(m).encode() for m in messages]
        expected = io.BytesIO()
        mcp_stdio.serve(io.BytesIO(b"".join(line + b"\n" for line in lines)), expected)
        client.send(*messages)
        got = client.rest()
        assert got == expected.getvalue().splitlines(keepends=True)
        return got

    def test_everything_it_answers_itself(self, connect, tmp_path):
        got = self._compare(
            connect(),
            [
                b"not json",
                b"{",
                b'{"jsonrpc": "2.0", "id": 1',
                b"\xff\xfe",
                b"[1, 2]",
                b"17",
                b"",
                b"   ",
                b"{}",
                {"jsonrpc": "1.0", "id": 1, "method": "ping"},
                _request(1, "server/discover"),
                _request(2, "tools/list"),
                _request(3, "tools/call", name="sensei_stats"),
                _request(4, "ping"),
                INIT,
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {}},
                {"jsonrpc": "2.0", "id": 9, "result": {}},
                {"jsonrpc": "2.0", "id": 9, "method": None},
                _request("text id", "tools/list"),
                _request(None, "ping"),
                _request(5, "resources/list"),
                _request(6, "resources/templates/list"),
                _request(7, "prompts/list"),
                _request(8, "logging/setLevel", level="info"),
                _request(9, "bogus/method"),
                {"jsonrpc": "2.0", "id": 10, "method": 5},
                {"jsonrpc": "2.0", "id": 11, "method": "ping", "params": [1]},
                {"jsonrpc": "2.0", "id": 12, "method": "ping", "params": "x"},
                *(
                    {"jsonrpc": "2.0", "id": 13, "method": "ping", "params": nothing}
                    for nothing in (None, [], "", 0, 0.0, False)
                ),
                b'{"method":"ping","id":14,"id":15,"jsonrpc":"2.0"}\r',
                *(
                    _request(16, "initialize", protocolVersion=version)
                    for version in [*mcp_stdio.HANDSHAKE_VERSIONS, "2099-01-01", 7, None]
                ),
                {"jsonrpc": "2.0", "id": 17, "method": "initialize"},
            ],
        )
        assert len(got) > 30
        assert not (tmp_path / "started").exists(), "none of this needs Python"

    def test_tool_calls(self, connect):
        text = "\n".join(f"10:00:{i % 60:02d} INFO worker {i % 7} läuft 日本" for i in range(400))
        ccr_id = json.loads(mcp_server.compress_text(text))["ccr_id"]
        self._compare(
            connect(server=PYTHON_SERVER),
            [
                INIT,
                _call(2, "sensei_compress", text=text),
                _call(3, "sensei_retrieve", ccr_id=ccr_id),
                _call("four", "sensei_retrieve", ccr_id=ccr_id, offset="10", max_chars=50),
                _call(5, "sensei_compress"),
                _call(6, "no such tool"),
                _call(None, "sensei_retrieve", ccr_id=5),
                {"jsonrpc": "2.0", "id": 7, "method": "tools/call"},
            ],
        )

    def test_it_reports_the_version_of_the_backend(self, connect):
        assert connect().ask(INIT)["result"]["serverInfo"]["version"] == __version__


@built
class TestTheServerBehindIt:
    def test_starts_with_the_first_call_and_not_before(self, connect, tmp_path):
        client = connect()
        client.ask(INIT)
        client.ask(_request(2, "tools/list"))
        assert not (tmp_path / "started").exists()
        result = client.ask(_call(3, echo="hi"))["result"]
        assert result["echo"] == "hi"
        # It gets the handshake the client had, in the version they agreed on.
        assert result["greeting"]["protocolVersion"] == "2025-06-18"
        assert client.ask(_call(4))["result"]["pid"] == result["pid"]

    def test_ends_when_idle_and_comes_back(self, connect):
        client = connect("--idle-seconds", "1")
        client.ask(INIT)
        first = client.ask(_call(2))["result"]["pid"]
        assert _ends(first)
        assert client.ask(_request(3, "ping"))["result"] == {}
        second = client.ask(_call(4))["result"]["pid"]
        assert second != first
        assert _ends(second)

    def test_a_long_call_is_not_idleness(self, connect):
        client = connect("--idle-seconds", "1")
        client.ask(INIT)
        reply = client.ask(_call(2, sleep=2.5, echo="done"))
        assert reply["result"]["echo"] == "done"

    def test_a_crash_answers_the_call_and_the_next_one_works(self, connect):
        client = connect()
        client.ask(INIT)
        first = client.ask(_call(2))["result"]["pid"]
        client.send(_call("a", do="die"), _call("b"))
        for msg_id in ("a", "b"):
            reply = client.receive()
            assert reply["id"] == msg_id
            assert reply["result"]["isError"] is True
            assert "ended before it answered" in reply["result"]["content"][0]["text"]
        assert client.ask(_call(5))["result"]["pid"] != first

    @pytest.mark.parametrize("server", [[sys.executable, "-c", ""], ["no-such-program-here"]])
    def test_a_server_that_cannot_start_is_a_failed_call(self, connect, server):
        client = connect(server=server)
        client.ask(INIT)
        for msg_id in (2, 3):
            reply = client.ask(_call(msg_id))
            assert reply["id"] == msg_id
            assert reply["result"]["isError"] is True
            assert "did not start" in reply["result"]["content"][0]["text"]
        assert client.ask(_request(4, "ping"))["result"] == {}

    def test_many_calls_at_once(self, connect):
        """Large both ways and nobody waiting for anybody, which is how two pipes
        come to block each other."""
        client = connect()
        client.ask(INIT)
        for i in range(30):
            client.send(_call(i, echo=f"{i}:" + "x" * 200_000), _request(f"p{i}", "ping"))
        replies = [client.receive() for _ in range(60)]
        echoes = {r["id"]: r["result"]["echo"] for r in replies if "echo" in r["result"]}
        assert {i: e.split(":")[0] for i, e in echoes.items()} == {i: str(i) for i in range(30)}
        assert all(len(e) > 200_000 for e in echoes.values())
        assert sum(str(r["id"]).startswith("p") for r in replies) == 30

    def test_the_end_of_input_still_answers_what_was_asked(self, connect):
        client = connect()
        client.ask(INIT)
        pid = client.ask(_call(2))["result"]["pid"]
        client.send(_call(3, sleep=1), _call(4))
        assert [json.loads(line)["id"] for line in client.rest()] == [3, 4]
        assert not _alive(pid)

    @pytest.mark.parametrize("busy", [False, True])
    def test_dies_with_it(self, connect, busy):
        if busy and sys.platform != "win32":
            pytest.skip("on Unix the server sees the end of its input after the call")
        client = connect()
        client.ask(INIT)
        pid = client.ask(_call(2))["result"]["pid"]
        if busy:
            client.send(_call(3, sleep=60))
        client.proc.kill()
        assert _ends(pid)


@built
class TestStepsAside:
    """What it does not know about, `sensei mcp` serves as if started directly."""

    def _greeting(self, client: Client) -> Any:
        client.send(INIT)
        client.receive()
        return client.ask(_call(2))["result"]["greeting"]

    @pytest.mark.parametrize(
        "env",
        [
            {"SENSEI_MCP_SDK": "1"},
            {"SENSEI_MCP_FILE_ROOTS": "/logs"},
            {"SENSEI_MCP_SERVERS_FILE": "servers.json"},
        ],
        ids=lambda env: next(iter(env)),
    )
    def test_for_these_variables(self, connect, env):
        # The server sees the client's own handshake, not one of ours.
        assert self._greeting(connect(**env))["clientInfo"]["name"] == "client"

    @pytest.mark.parametrize(
        ("name", "text"),
        [("mcp-servers.json", "{}"), (".env", "X=1\nsensei_mcp_file_roots = /logs\n")],
    )
    def test_for_these_files(self, connect, tmp_path, name, text):
        (tmp_path / ".sensei" / name).write_text(text, encoding="utf-8")
        assert self._greeting(connect())["clientInfo"]["name"] == "client"

    def test_not_for_other_settings(self, connect, tmp_path):
        env = "SENSEI_AUTO_CONNECT=false\n# SENSEI_MCP_FILE_ROOTS=/logs\n"
        (tmp_path / ".sensei" / ".env").write_text(env, encoding="utf-8")
        client = connect(SENSEI_MCP_FILE_ROOTS="")
        assert self._greeting(client)["clientInfo"]["name"] == "sensei-mcp"


@built
@unix
class TestNextToSensei:
    """Installed, it finds `sensei` beside itself. The packed programs are tested
    by scripts/check_mcp_native.py in the release workflow."""

    @pytest.fixture
    def installed(self, tmp_path):
        import shutil

        program = tmp_path / "bin" / "sensei-mcp"
        program.parent.mkdir()
        shutil.copy2(NATIVE, program)
        sensei = program.with_name("sensei")
        sensei.write_text(
            textwrap.dedent(
                f"""\
                #!/bin/sh
                echo "$@" >> "{tmp_path}/ran"
                """
            ),
            encoding="utf-8",
        )
        sensei.chmod(0o755)
        (tmp_path / ".sensei").mkdir()
        return program

    def _ran(self, tmp_path: Path, wait: float) -> str:
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline and not (tmp_path / "ran").exists():
            time.sleep(0.05)
        time.sleep(0.1)
        return (tmp_path / "ran").read_text() if (tmp_path / "ran").exists() else ""

    def test_other_arguments_are_pythons(self, installed, tmp_path):
        Client(tmp_path, "mcp", "--transport", "sse", program=installed).rest()
        assert self._ran(tmp_path, 5) == "mcp --transport sse\n"

    def test_asks_for_a_gateway_that_does_not_answer(self, installed, tmp_path):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        (tmp_path / ".sensei" / "gateway.pid").write_text(json.dumps({"pid": 1, "port": port}))
        client = Client(tmp_path, "mcp", program=installed)
        client.ask(INIT)
        assert self._ran(tmp_path, 5) == "start --if-needed\n"
        client.rest()

    @pytest.mark.parametrize("why", ["answers", "stopped"])
    def test_leaves_it_alone_otherwise(self, installed, tmp_path, why):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            if why == "answers":
                s.listen()
            else:
                (tmp_path / ".sensei" / "stopped").touch()
            note = json.dumps({"pid": 1, "port": s.getsockname()[1]})
            (tmp_path / ".sensei" / "gateway.pid").write_text(note)
            client = Client(tmp_path, "mcp", program=installed)
            client.ask(INIT)
            assert self._ran(tmp_path, 1) == ""
            client.rest()
