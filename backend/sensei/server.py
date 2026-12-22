"""uvicorn without its ten wake-ups a second.

`uvicorn.Server` runs a loop that sleeps 0.1 s, looks whether it should exit,
and once a second writes a new Date header for whatever response comes next. In
a gateway that waits next to an editor all day that is nearly all the CPU it
ever uses, and it keeps a laptop's processor from settling into a deeper sleep.

Both jobs have an event to hang on. Exiting is somebody setting `should_exit`,
so setting it wakes the loop. The Date header only matters to a response, so it
is worked out when a response asks for it. Signals, graceful shutdown, reload
and keep-alive timers are uvicorn's own and unchanged.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from email.utils import formatdate
from types import FrameType
from typing import Any

import uvicorn
from uvicorn.server import ServerState


class _LazyDate(ServerState):
    """Server state whose default headers carry the time they are read at."""

    def __init__(self) -> None:
        self._headers: list[tuple[bytes, bytes]] = []
        self._second = 0
        self.date = False
        super().__init__()

    @property
    def default_headers(self) -> list[tuple[bytes, bytes]]:
        if self.date and (now := int(time.time())) != self._second:
            # A new list, never an edited one: a response in flight holds on to
            # the list it started with.
            self._headers = [(b"date", formatdate(now, usegmt=True).encode()), *self._headers[1:]]
            self._second = now
        return self._headers

    @default_headers.setter
    def default_headers(self, value: list[tuple[bytes, bytes]]) -> None:
        self._headers = value


class Server(uvicorn.Server):
    """A `uvicorn.Server` that sleeps until there is something to do."""

    def __init__(
        self,
        config: uvicorn.Config,
        on_signal: Callable[[int], None] | None = None,
        on_started: Callable[[], None] | None = None,
    ) -> None:
        self.on_started = on_started
        # Told about the first signal before shutting down, because uvicorn
        # raises it again afterwards, and a SIGTERM raised again ends the
        # process before anything after `run` gets to say why it stopped.
        self.on_signal = on_signal
        self.exit_signal: int | None = None
        self._should_exit = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._exit: asyncio.Event | None = None
        super().__init__(config)
        self.server_state = _LazyDate()

    async def startup(self, sockets: Any = None) -> None:
        await super().startup(sockets)
        # Only once the port is ours: a second gateway that fails to bind must
        # not claim to be the one running.
        if self.started and self.on_started is not None:
            with contextlib.suppress(Exception):
                self.on_started()

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        if self.exit_signal is None:
            self.exit_signal = sig
            if self.on_signal is not None:
                with contextlib.suppress(Exception):
                    self.on_signal(sig)
        super().handle_exit(sig, frame)

    @property
    def should_exit(self) -> bool:
        return self._should_exit

    @should_exit.setter
    def should_exit(self, value: bool) -> None:
        """Set from the loop, a signal handler or another thread (the tray)."""
        self._should_exit = value
        if value and self._loop is not None and self._exit is not None:
            # RuntimeError: the loop is closed, so the server has already gone.
            with contextlib.suppress(RuntimeError):
                self._loop.call_soon_threadsafe(self._exit.set)

    async def main_loop(self) -> None:
        config = self.config
        if config.limit_max_requests is not None or config.callback_notify is not None:
            # These two do need looking at now and then. Sensei uses neither.
            await super().main_loop()
            return

        # Once by hand: it fills in the default headers.
        done = await self.on_tick(0)
        self.server_state.date = config.date_header
        self._exit = asyncio.Event()
        self._loop = asyncio.get_running_loop()
        # Looked at again after the event exists: whoever set it before that had
        # nothing to wake.
        if not (done or self.should_exit):
            await self._exit.wait()


def run(
    app: Any,
    on_signal: Callable[[int], None] | None = None,
    on_started: Callable[[], None] | None = None,
    **options: Any,
) -> None:
    """`uvicorn.run` for one process without reload."""
    Server(uvicorn.Config(app, **options), on_signal=on_signal, on_started=on_started).run()
