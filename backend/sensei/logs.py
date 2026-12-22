"""Where the server's log lines go.

Into the terminal when a person is looking at one. Started in the background,
the gateway still had a console, an invisible one, and wrote a line into it for
every hook call: each line woke the console host, for an audience of nobody.

Always into a small file, ``~/.sensei/gateway.log``: starts, stops and
warnings, at most about 512 KB. A gateway that is gone should leave a reason
behind (see sensei/revive.py).
"""

from __future__ import annotations

import logging
import sys
import threading
from pathlib import Path

from sensei.config import settings

_FORMAT = "%(asctime)s [%(name)s] %(levelname)s: %(message)s"
_LIFECYCLE = "sensei.lifecycle"
_LOG_BYTES = 256 * 1024
_done = False
_file_done = False


def interactive() -> bool:
    """Is there a terminal on stdout that a person can see?

    Not for `senseiw.exe` (stdout is a file), not for a pipe, and not for a
    console whose window is hidden, which is what a start without a window
    gets on Windows.
    """
    stream = sys.stdout
    try:
        if stream is None or not stream.isatty():
            return False
    except (AttributeError, ValueError):
        return False
    if sys.platform == "win32":
        import ctypes

        try:
            window = ctypes.windll.kernel32.GetConsoleWindow()  # type: ignore[attr-defined]
            return bool(window) and bool(ctypes.windll.user32.IsWindowVisible(window))  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            return True
    return True


class _Notable(logging.Filter):
    """Starts and stops, and anything from a warning up."""

    def filter(self, record: logging.LogRecord) -> bool:
        return record.levelno >= logging.WARNING or record.name == _LIFECYCLE


def gateway_log() -> Path:
    from sensei import config

    return config.SENSEI_HOME / "gateway.log"


def setup_file_only() -> None:
    """The small file log, nothing else. Idempotent; never raises."""
    global _file_done
    if _file_done:
        return
    _file_done = True
    from logging.handlers import RotatingFileHandler

    try:
        path = gateway_log()
        path.parent.mkdir(parents=True, exist_ok=True)
        # delay: the file is opened by the first line, not by every CLI command.
        handler = RotatingFileHandler(
            path, maxBytes=_LOG_BYTES, backupCount=1, encoding="utf-8", delay=True
        )
    except OSError:
        return
    handler.setFormatter(logging.Formatter(_FORMAT))
    handler.addFilter(_Notable())
    logging.getLogger().addHandler(handler)
    # Starts and stops go to the file only: a terminal shows them its own way,
    # and `sensei stop` prints a sentence instead.
    lifecycle = logging.getLogger(_LIFECYCLE)
    lifecycle.setLevel(logging.INFO)
    lifecycle.propagate = False
    lifecycle.addHandler(handler)

    def _thread_died(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is SystemExit:
            return
        logging.getLogger("sensei").error(
            "Thread %s failed",
            getattr(args.thread, "name", "?"),
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),  # type: ignore[arg-type]
        )

    threading.excepthook = _thread_died


def setup() -> None:
    """Terminal when there is one to see, the small file always, and a rotating
    file when one is configured. Idempotent."""
    global _done
    if _done:
        return
    _done = True
    if interactive():
        logging.basicConfig(level=logging.INFO, format=_FORMAT)
    else:
        root = logging.getLogger()
        for handler in list(root.handlers):
            # The CLI's own basicConfig: a stream nobody reads.
            if type(handler) is logging.StreamHandler and handler.stream in (
                sys.stdout,
                sys.stderr,
            ):
                root.removeHandler(handler)
    setup_file_only()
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


def uvicorn_options() -> dict[str, object]:
    """uvicorn's own handlers print to the terminal; without one, none at all."""
    if interactive():
        return {}
    return {"log_config": None, "access_log": False}
