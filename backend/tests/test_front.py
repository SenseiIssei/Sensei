"""The small gateway: hooks and health alone, everything else on first use."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sensei import background, config
from sensei.front import Front
from sensei.main import app as full_app

HOOK = "/hooks/claude/post-tool-use"
LOG = "\n".join(f"2026-12-09 22:00:{i % 60:02d} INFO worker {i % 7} ok {i}" for i in range(400))


def _bash(stdout: str) -> dict[str, object]:
    return {"tool_name": "Bash", "tool_response": {"stdout": stdout, "stderr": ""}}


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(config, "SENSEI_HOME", tmp_path)
    monkeypatch.setattr(config.settings, "auto_connect", False)
    return tmp_path


def test_answers_like_the_whole_app() -> None:
    small = Front()
    with TestClient(small) as a, TestClient(full_app) as b:
        for response in (a.get("/health"), b.get("/health")):
            assert response.status_code == 200
        assert a.get("/health").json() == b.get("/health").json()
        one, two = (c.post(HOOK, json=_bash("ok")) for c in (a, b))
        assert (one.status_code, one.json()) == (two.status_code, two.json()) == (200, {})
        one, two = (c.post(HOOK, json=_bash(LOG)) for c in (a, b))
        assert one.json() == two.json()
        assert "sensei_retrieve" in one.json()["hookSpecificOutput"]["updatedToolOutput"]["stdout"]
        assert small._full is None, "hooks and health must not load the rest"


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [("GET", HOOK, 405), ("POST", "/hooks/nope", 404), ("GET", "/api/stats", 200)],
)
def test_everything_else_is_the_whole_apps_answer(method: str, path: str, status: int) -> None:
    small = Front()
    with TestClient(small) as client:
        assert client.request(method, path).status_code == status
        assert small._full is full_app
        # …and from here on it gets the hooks too.
        assert client.post(HOOK, json=_bash("ok")).json() == {}


def test_a_browser_gets_cors_from_the_whole_app() -> None:
    origin = config.settings.cors_origin_list[0]
    with TestClient(Front()) as client:
        answer = client.get("/health", headers={"Origin": origin})
    assert answer.headers["access-control-allow-origin"] == origin


def test_a_foreign_host_name_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """DNS rebinding: the guard has to sit in front of the small part as well."""
    with TestClient(Front()) as client:
        assert client.get("/health", headers={"Host": "evil.example"}).status_code == 403
        assert client.post(HOOK, json={}, headers={"Host": "evil.example"}).status_code == 403


def test_the_dashboard_is_mounted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "index.html").write_text("<p>dashboard</p>", encoding="utf-8")
    monkeypatch.setitem(sys.modules, "sensei.main", types.SimpleNamespace(app=FastAPI()))
    with TestClient(Front(webui=tmp_path)) as client:
        assert "dashboard" in client.get("/app/").text


class TestWhenItLoads:
    def test_model_traffic_is_remembered_for_the_next_start(self, home: Path) -> None:
        first = Front()
        with TestClient(first) as client:
            assert first._full is None
            client.post("/v1/messages", content=b"not json")
        assert (home / "gateway-used").exists()

        second = Front()
        with TestClient(second):
            assert second._full is full_app, "a routed tool would wait for it again"

    def test_the_dashboard_is_not_model_traffic(self, home: Path) -> None:
        with TestClient(Front()) as client:
            client.get("/api/stats")
        assert not (home / "gateway-used").exists()

    def test_unused_for_a_week_starts_small(self, home: Path) -> None:
        marker = home / "gateway-used"
        marker.touch()
        old = time.time() - 8 * 86400
        os.utime(marker, (old, old))
        small = Front()
        with TestClient(small):
            assert small._full is None

    def test_a_browser_about_to_open_loads_it(self) -> None:
        small = Front(preload=True)
        with TestClient(small):
            assert small._full is full_app


async def _startup(app: Front) -> tuple[asyncio.Queue, asyncio.Task]:
    """Run the lifespan by hand, to send requests on the same loop."""
    inbox: asyncio.Queue = asyncio.Queue()
    sent: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(app({"type": "lifespan"}, inbox.get, sent.put))
    await inbox.put({"type": "lifespan.startup"})
    assert (await sent.get())["type"] == "lifespan.startup.complete"
    return inbox, task


def _scope(path: str) -> dict[str, object]:
    return {"type": "http", "method": "GET", "path": path, "headers": [], "server": None}


async def test_many_first_requests_load_it_once(monkeypatch: pytest.MonkeyPatch) -> None:
    loads, starts = [], []

    class App:
        def __init__(self) -> None:
            self.router = types.SimpleNamespace(lifespan_context=self.lifespan)

        def lifespan(self, _app):
            import contextlib

            @contextlib.asynccontextmanager
            async def run():
                starts.append("up")
                yield
                starts.append("down")

            return run()

        async def __call__(self, scope, receive, send) -> None:
            await send(scope["path"])

    def slow_import(self):
        time.sleep(0.2)
        loads.append(1)
        return App()

    monkeypatch.setattr(Front, "_import", slow_import)
    small = Front()
    inbox, task = await _startup(small)
    sent: list[object] = []

    async def send(message: object) -> None:
        sent.append(message)

    impatient = asyncio.create_task(small(_scope("/api/a"), None, send))
    await asyncio.sleep(0.05)
    impatient.cancel()  # its client hung up; the others still want the app
    started = time.perf_counter()
    waiting = [asyncio.create_task(small(_scope(f"/api/{i}"), None, send)) for i in range(5)]
    await small(_scope("/health"), None, send)
    assert time.perf_counter() - started < 0.1, "health had to wait for the import"
    await asyncio.gather(*waiting)
    assert loads == [1]
    assert starts == ["up"]
    assert {f"/api/{i}" for i in range(5)} <= {m for m in sent if isinstance(m, str)}

    await inbox.put({"type": "lifespan.shutdown"})
    await task
    assert starts == ["up", "down"]
    assert background._tasks == []


async def test_a_failed_load_is_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = []

    def broken(self):
        attempts.append(1)
        raise ImportError("half an update")

    monkeypatch.setattr(Front, "_import", broken)
    small = Front()
    inbox, task = await _startup(small)
    for _ in range(2):
        with pytest.raises(ImportError):
            await small(_scope("/api/x"), None, None)
    assert attempts == [1, 1]
    await inbox.put({"type": "lifespan.shutdown"})
    await task


async def test_background_work_is_started_once() -> None:
    background.start()
    first = list(background._tasks)
    background.start()
    assert background._tasks == first
    assert first
    await background.stop()
    assert all(t.done() for t in first)


_SCRIPT = f"""
import json, sys
from starlette.testclient import TestClient
from sensei.front import Front
with TestClient(Front()) as client:
    assert client.get("/health").status_code == 200
    out = client.post({HOOK!r}, json={json.dumps(_bash(LOG))}).json()
    assert out["hookSpecificOutput"]
print([m for m in ("fastapi", "sensei.main", "sensei.routers.chat", "sensei.models") if m in sys.modules])
"""


def test_hooks_need_none_of_the_heavy_modules(tmp_path: Path) -> None:
    """The point of it all. One stray import at the top of a module undoes it."""
    env = {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    env["SENSEI_AUTO_CONNECT"] = "false"
    out = subprocess.run(  # noqa: S603
        [sys.executable, "-c", _SCRIPT],
        check=False,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip().splitlines()[-1] == "[]"
