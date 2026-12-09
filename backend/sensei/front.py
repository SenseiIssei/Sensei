"""The small part of the gateway that is always loaded.

Claude Code, Copilot CLI and the plugins are connected through hooks by default,
so on most machines the gateway gets nothing but `/hooks/*` and `/health` for
days. Those need the compressors and an HTTP server. The dashboard, the model
gateway and everything under `/api` need FastAPI, pydantic models, httpx and a
hundred routes on top, which is nearly half the memory of the process and most
of its start time.

So `Front` answers hooks and health itself and loads `sensei.main` on the first
request for anything else. From then on that app gets every request, hooks
included, exactly as if it had been there from the start. A machine that sends
model traffic through the gateway gets it loaded at startup instead: see `_used`.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from pathlib import Path
from typing import Any

from sensei import __version__, background, config, logs
from sensei.security.csrf import HostGuard
from sensei.security.rate_limit import RateLimitMiddleware

logger = logging.getLogger(__name__)

_WEEK = 7 * 86400
_HEALTH = json.dumps({"status": "ok", "version": __version__}, separators=(",", ":")).encode()


def _used() -> Path:
    """Touched when model traffic comes through, at most once a day.

    While it is younger than a week the whole app is loaded at startup, so a
    tool routed through the gateway never waits for it.
    """
    return config.SENSEI_HOME / "gateway-used"


def _routed_lately() -> bool:
    try:
        return time.time() - _used().stat().st_mtime < _WEEK
    except OSError:
        return False


async def _small_app(scope: Any, receive: Any, send: Any) -> None:
    if scope["path"] == "/health":
        headers = [
            (b"content-length", str(len(_HEALTH)).encode()),
            (b"content-type", b"application/json"),
        ]
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        await send({"type": "http.response.body", "body": _HEALTH})
        return
    from starlette.requests import Request

    from sensei.routers.hooks import HANDLERS

    response = await HANDLERS[scope["path"]](Request(scope, receive))
    await response(scope, receive, send)


def _is_small(scope: Any) -> bool:
    if scope["type"] != "http" or any(name == b"origin" for name, _ in scope["headers"]):
        # A browser. CORS is the full app's business.
        return False
    if scope["path"] == "/health":
        return bool(scope["method"] == "GET")
    if scope["path"].startswith("/hooks/") and scope["method"] == "POST":
        from sensei.routers.hooks import HANDLERS

        return scope["path"] in HANDLERS
    return False


class Front:
    """The ASGI app `sensei up` and `sensei tray` serve.

    `webui` is the folder of the built dashboard, `preload` loads the whole app
    at startup because a browser is about to ask for it.
    """

    def __init__(self, *, webui: Path | None = None, preload: bool = False) -> None:
        self.webui = webui
        self.preload = preload
        # In the order sensei.main has them. The other two guard /api and /v1.
        self._small = RateLimitMiddleware(HostGuard(_small_app))
        self._full: Any = None
        self._loading: asyncio.Task[None] | None = None
        self._running: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._marked = 0.0

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            await self._lifespan(receive, send)
            return
        if scope["path"].startswith("/v1") and time.time() - self._marked > 86400:
            self._marked = time.time()
            with contextlib.suppress(OSError):
                _used().parent.mkdir(parents=True, exist_ok=True)
                _used().touch()
        if self._full is None:
            if _is_small(scope):
                await self._small(scope, receive, send)
                return
            await self.load()
        await self._full(scope, receive, send)

    async def load(self) -> None:
        """Load the whole app. Everybody who asks meanwhile waits for the one load."""
        if self._full is not None:
            return
        if self._loading is None:
            self._loading = asyncio.create_task(self._load(), name="sensei-load")
        loading = self._loading
        try:
            # Shielded: the client that asked first may hang up.
            await asyncio.shield(loading)
        except Exception:
            if self._loading is loading:
                self._loading = None  # let the next request try again
            raise

    async def _load(self) -> None:
        started = time.perf_counter()
        # In a thread, so hooks keep being answered.
        app = await asyncio.to_thread(self._import)
        ready = asyncio.Event()
        self._running = asyncio.create_task(self._run_lifespan(app, ready), name="sensei-app")
        waiting = asyncio.create_task(ready.wait())
        await asyncio.wait({self._running, waiting}, return_when=asyncio.FIRST_COMPLETED)
        if not ready.is_set():
            waiting.cancel()
            await self._running  # raises what the startup raised
        self._full = app
        logger.info("Dashboard and model gateway loaded in %.1f s", time.perf_counter() - started)

    def _import(self) -> Any:
        from sensei.main import app

        if self.webui:
            from fastapi.staticfiles import StaticFiles

            app.mount("/app", StaticFiles(directory=str(self.webui), html=True), name="webapp")
        return app

    async def _run_lifespan(self, app: Any, ready: asyncio.Event) -> None:
        """One task for startup and shutdown, as under uvicorn."""
        async with app.router.lifespan_context(app):
            ready.set()
            await self._stop.wait()

    async def _lifespan(self, receive: Any, send: Any) -> None:
        await receive()
        try:
            logs.setup()
            if self.preload or _routed_lately():
                await self.load()
            else:
                logger.info("Sensei v%s ready for hooks", __version__)
                background.start()
        except Exception as exc:
            logger.exception("Sensei could not start")
            await send({"type": "lifespan.startup.failed", "message": str(exc)})
            return
        await send({"type": "lifespan.startup.complete"})
        await receive()
        if self._loading is not None:
            with contextlib.suppress(Exception):
                await self._loading
        self._stop.set()
        if self._running is not None:
            with contextlib.suppress(Exception):
                await self._running
        await background.stop()
        await send({"type": "lifespan.shutdown.complete"})
