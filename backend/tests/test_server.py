"""The server that sleeps: nothing ticks, and everything uvicorn's tick did still happens."""

from __future__ import annotations

import asyncio
import http.client
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from email.utils import parsedate_to_datetime

import pytest
import uvicorn

from sensei import server as server_mod
from sensei.server import Server


async def _app(scope, receive, send) -> None:
    if scope["type"] == "lifespan":
        while True:
            message = await receive()
            await send({"type": f"{message['type']}.complete"})
            if message["type"] == "lifespan.shutdown":
                return
    if scope["path"] == "/slow":
        await asyncio.sleep(0.5)
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"done"})


class _Running:
    def __init__(self, **options) -> None:
        options = {"host": "127.0.0.1", "port": 0, "log_level": "critical", **options}
        self.ticks = 0
        self.server = Server(uvicorn.Config(_app, **options))
        on_tick = self.server.on_tick

        async def counted(counter: int) -> bool:
            self.ticks += 1
            return await on_tick(counter)

        self.server.on_tick = counted  # type: ignore[method-assign]
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        deadline = time.time() + 20
        while self.ticks == 0 and time.time() < deadline:
            time.sleep(0.01)
        self.port = self.server.servers[0].sockets[0].getsockname()[1]

    def connect(self) -> http.client.HTTPConnection:
        return http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)

    def stop(self) -> float:
        start = time.perf_counter()
        self.server.should_exit = True
        self.thread.join(timeout=10)
        assert not self.thread.is_alive()
        return time.perf_counter() - start


@pytest.fixture
def running() -> Iterator[_Running]:
    run = _Running()
    yield run
    run.stop()


def _get(conn: http.client.HTTPConnection, path: str = "/") -> http.client.HTTPResponse:
    conn.request("GET", path)
    response = conn.getresponse()
    assert response.read() == b"done"
    return response


def test_nothing_ticks_while_it_waits(running: _Running) -> None:
    _get(running.connect())
    time.sleep(0.5)
    assert running.ticks == 1, "uvicorn's loop is running again"


def test_another_thread_can_stop_it(running: _Running) -> None:
    """What the tray's Quit does. uvicorn itself waits 0.1 s for connections."""
    time.sleep(0.2)
    assert running.stop() < 2


def test_asked_to_stop_before_it_waits() -> None:
    server = Server(uvicorn.Config(_app, host="127.0.0.1", port=0, log_level="critical"))

    async def startup_then_exit(sockets=None) -> None:
        await uvicorn.Server.startup(server, sockets)
        server.should_exit = True

    server.startup = startup_then_exit  # type: ignore[method-assign]
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    thread.join(timeout=10)
    assert not thread.is_alive()


def test_a_request_in_flight_is_answered_before_it_stops(running: _Running) -> None:
    conn = running.connect()
    conn.request("GET", "/slow")
    time.sleep(0.2)
    running.stop()
    assert conn.getresponse().read() == b"done"


def test_the_date_header_is_the_time_of_the_response(
    running: _Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a connection that was open before, so a cached header would show."""
    conn = running.connect()
    first = _get(conn)
    assert abs(parsedate_to_datetime(first.headers["date"]).timestamp() - time.time()) < 5
    assert first.headers["server"] == "uvicorn"

    later = time.time() + 3600
    monkeypatch.setattr(server_mod.time, "time", lambda: later)
    second = _get(conn)
    assert parsedate_to_datetime(second.headers["date"]).timestamp() == int(later)
    assert second.headers["server"] == "uvicorn"
    assert len(second.headers.get_all("date")) == 1


def test_no_date_header_when_switched_off() -> None:
    run = _Running(date_header=False)
    try:
        assert "date" not in _get(run.connect()).headers
    finally:
        run.stop()


def test_an_idle_connection_is_still_closed() -> None:
    """Keep-alive has a timer of its own and must not depend on the tick."""
    run = _Running(timeout_keep_alive=1)
    try:
        conn = run.connect()
        _get(conn)
        assert isinstance(conn.sock, socket.socket)
        conn.sock.settimeout(5)
        assert conn.sock.recv(1) == b""
    finally:
        run.stop()


def test_options_that_need_the_tick_keep_it() -> None:
    run = _Running(limit_max_requests=1)
    _get(run.connect())
    run.thread.join(timeout=10)
    assert not run.thread.is_alive()


_SCRIPT = """
import sys
from sensei import server

async def app(scope, receive, send):
    assert scope["type"] == "lifespan"
    while True:
        message = await receive()
        print(message["type"], flush=True)
        await send({"type": message["type"] + ".complete"})

server.run(app, host="127.0.0.1", port=0, log_level="critical")
"""

_SIGNALS = [signal.CTRL_BREAK_EVENT] if sys.platform == "win32" else [signal.SIGINT, signal.SIGTERM]


@pytest.mark.parametrize("sig", _SIGNALS)
def test_a_signal_ends_it(sig: int) -> None:
    """Ctrl+C, `kill` and `systemctl stop`, sent while it has nothing to do."""
    group = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
    proc = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", _SCRIPT],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        env=dict(os.environ),
        creationflags=group,
    )
    try:
        assert proc.stdout is not None
        assert proc.stdout.readline().strip() == "lifespan.startup"
        time.sleep(1)
        try:
            proc.send_signal(sig)
        except OSError:
            pytest.skip("no console to send Ctrl+Break through")
        out, _ = proc.communicate(timeout=15)
        assert "lifespan.shutdown" in out, "ended without a clean shutdown"
    finally:
        proc.kill()
