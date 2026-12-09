"""Where the server's log lines go."""

from __future__ import annotations

import logging
from pathlib import Path

from sensei.config import settings

_FORMAT = "%(asctime)s [%(name)s] %(levelname)s: %(message)s"
_done = False


def setup() -> None:
    """Console, plus a rotating file when one is configured. Idempotent."""
    global _done
    if _done:
        return
    _done = True
    logging.basicConfig(level=logging.INFO, format=_FORMAT)
    if not settings.log_file:
        return
    from logging.handlers import RotatingFileHandler

    Path(settings.log_file).expanduser().parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        settings.log_file, maxBytes=5_000_000, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter(_FORMAT))
    for name in ("", "uvicorn", "uvicorn.error", "uvicorn.access"):
        logging.getLogger(name).addHandler(handler)
