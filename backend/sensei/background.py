"""What the server does on its own: purge old data, re-check watched pages,
connect tools that were installed later.

Started by whichever part of the server is up first (see front.py), so both may
call `start` and `stop`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from sensei import autowire
from sensei.config import settings

logger = logging.getLogger(__name__)

_tasks: list[asyncio.Task[None]] = []


async def _purge_loop() -> None:
    from sensei.purge import purge_expired

    while True:
        try:
            # It looks at every stored original: a pause others should not feel.
            await asyncio.to_thread(purge_expired)
        except Exception as exc:
            logger.debug("purge loop error: %s", exc)
        await asyncio.sleep(max(60, settings.purge_interval_minutes * 60))


async def _watch_loop() -> None:
    while True:
        await asyncio.sleep(max(60, settings.watch_check_interval_minutes * 60))
        try:
            if not settings.watch_path.exists():
                continue  # nobody watches anything: leave httpx unloaded
            from sensei.watch import check_watches

            await check_watches()
        except Exception as exc:
            logger.debug("watch loop error: %s", exc)


def start() -> None:
    loop = asyncio.get_running_loop()
    if any(t.get_loop() is loop and not t.done() for t in _tasks):
        return
    _tasks.clear()
    if settings.purge_interval_minutes > 0:
        _tasks.append(asyncio.create_task(_purge_loop(), name="sensei-purge"))
    if settings.watch_check_interval_minutes > 0:
        _tasks.append(asyncio.create_task(_watch_loop(), name="sensei-watch"))
    autowire.start()


async def stop() -> None:
    while _tasks:
        task = _tasks.pop()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    await autowire.stop()
