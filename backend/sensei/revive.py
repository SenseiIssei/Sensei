"""Keep the gateway there while a tool depends on it, without a service.

Claude Code's tool-output hook posts every command output to the gateway and
takes the output unchanged when nothing answers. That is the right way for a
hook to fail, and it also means nobody notices: on 2026-12-22 a gateway had been
gone for eleven days, after the PC restarted, and every output in between went
to the model uncompressed.

So the processes that start anyway, an MCP session, `sensei start --if-needed`,
the session-start hook, look once whether the port answers and start the
gateway if it does not. Nothing runs in between: no autostart entry, no watcher.

Three rules:

* Only when a tool is wired to the gateway (its hook URL or base URL points at
  a loopback port), and only that port.
* Never after a person stopped it: `sensei stop`, Quit in the tray and Ctrl+C
  leave a marker that only a start removes. `SENSEI_AUTO_START=false` turns the
  whole thing off.
* One start at a time: fifteen sessions opening together start one gateway.

The gateway also notes here when it starts and how it stopped, in a small log
(``~/.sensei/gateway.log``). A start that finds the previous run's note without
a stop says so: the PC went off, it crashed, or something ended the process.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import socket
import sys
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger("sensei.lifecycle")

# Long enough for a cold start of the packed program on a busy PC, short enough
# that a start that died does not block the next session for long.
_STARTING_SECONDS = 20.0

# The path Sensei writes into Claude Code's hook (integrations.CLAUDE_HOOK_PATH).
_HOOK_PATH = "/hooks/claude/post-tool-use"


def _home() -> Path:
    from sensei import config

    return config.SENSEI_HOME


def _marker() -> Path:
    return _home() / "stopped"


def _pid_file() -> Path:
    return _home() / "gateway.pid"


def _lock() -> Path:
    return _home() / "starting"


# ── which port, and is anyone there ─────────────────────────────────────────


def wired_port() -> int | None:
    """The loopback port Claude Code's tool-output hook posts to, if it has one.

    Claude Code only: it is the tool whose hook is set up by default, and the
    one whose sessions start `sensei mcp`. Its settings, not ours: a gateway
    started with `--port 7100` wrote 7100 there. Read with `json` alone, because
    this runs in every MCP session and `sensei.integrations` would add 2.6 MB to
    each of them. A routed base URL has its own session-start hook.
    """
    from urllib.parse import urlsplit

    configured = os.environ.get("CLAUDE_CONFIG_DIR")
    folder = Path(configured).expanduser() if configured else Path.home() / ".claude"
    try:
        doc = json.loads((folder / "settings.json").read_text(encoding="utf-8"))
        groups = doc["hooks"]["PostToolUse"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    for group in groups if isinstance(groups, list) else []:
        entries = group.get("hooks") if isinstance(group, dict) else None
        for hook in entries if isinstance(entries, list) else []:
            url = hook.get("url") if isinstance(hook, dict) else None
            if not isinstance(url, str) or _HOOK_PATH not in url:
                continue
            with contextlib.suppress(ValueError):
                parts = urlsplit(url)
                if parts.hostname in ("127.0.0.1", "localhost", "::1") and parts.port:
                    return parts.port
    return None


def answering(port: int, timeout: float = 0.3) -> bool:
    """Does something accept connections on this loopback port?"""
    with socket.socket() as s:
        s.settimeout(timeout)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _is_gateway(port: object, version: object) -> bool:
    """Is it the gateway of this note that answers on its port?

    The note outlives a power cut and Windows hands process ids out again, so a
    living process with that id can be anything. A gateway that writes notes
    replaces this one when it starts: the right version on the right port means
    the id is right too.
    """
    import http.client

    if not isinstance(port, int):
        return False
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request("GET", "/health")
        answer = json.loads(connection.getresponse().read(4096))
        return isinstance(answer, dict) and answer.get("version") == version
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def stopped_on_purpose() -> str | None:
    """When a person stopped the gateway, if one did and it has not started since."""
    with contextlib.suppress(OSError):
        return _marker().read_text(encoding="utf-8").strip() or "earlier"
    return None


def hook_status() -> tuple[bool, str] | None:
    """Is the gateway that Claude Code's hook posts to answering? None: no hook.

    For `sensei doctor` and `sensei_stats`: the hook fails open, so a missing
    gateway shows up nowhere else.
    """
    port = wired_port()
    if port is None:
        return None
    if answering(port):
        return True, f"Claude Code's hook reaches the gateway on port {port}"
    why = stopped_on_purpose()
    text = (
        f"Claude Code's hook posts to port {port} and nothing answers: "
        "tool outputs reach the model uncompressed"
    )
    if why:
        text += f". Stopped on purpose {why}"
    return False, text


# ── starting ────────────────────────────────────────────────────────────────


def _claim_start() -> bool:
    """Only one caller starts the gateway; the others leave it to that one."""
    lock = _lock()
    with contextlib.suppress(OSError):
        if time.time() - lock.stat().st_mtime > _STARTING_SECONDS:
            lock.unlink()
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
        os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except FileExistsError:
        return False
    except OSError:
        return True  # an unwritable data folder is no reason not to start
    return True


def _in_a_job() -> bool:
    """Windows: is this process in a job object, whose end would end its children?"""
    if sys.platform != "win32":
        return False
    import ctypes

    inside = ctypes.c_int()
    ok = ctypes.windll.kernel32.IsProcessInJob(  # type: ignore[attr-defined]
        ctypes.c_void_p(-1), None, ctypes.byref(inside)
    )
    return bool(ok) and bool(inside.value)


# Reads command, folder and environment from its input, so none of them shows up
# in a command line. No cmdlets: a PSModulePath inherited from PowerShell 7 keeps
# 5.1 from finding even its own.
_OUTSIDE = """
$ErrorActionPreference = 'Stop'
$raw = [Convert]::FromBase64String([Console]::In.ReadToEnd().Trim())
$command, $folder, $env_ = [Text.Encoding]::UTF8.GetString($raw).Split([char]0)
$how = ([wmiclass]'Win32_ProcessStartup').CreateInstance()
$how.ShowWindow = 0
$how.CreateFlags = 0x208
$how.EnvironmentVariables = [string[]]$env_
exit ([wmiclass]'Win32_Process').Create($command, $folder, $how).ReturnValue
"""


def _spawn_outside_jobs(argv: list[str], env: dict[str, str], folder: str) -> bool:
    """Have Windows itself (WMI) start the process, so that no job of ours holds it.

    The Claude app keeps its sessions in a job nobody may leave, and jobs nest:
    leaving the inner one can succeed and still not be enough. A process that WMI
    starts has never been in any of them. It takes PowerShell a quarter of a
    second, once per start.
    """
    import base64
    import subprocess

    parts = [subprocess.list2cmdline(argv), folder, *(f"{k}={v}" for k, v in env.items())]
    powershell = Path(
        os.environ.get("SYSTEMROOT", r"C:\Windows"),
        "System32/WindowsPowerShell/v1.0/powershell.exe",
    )
    try:
        done = subprocess.run(  # noqa: S603 - our own script, the data goes to its input
            [str(powershell), "-NoProfile", "-NonInteractive", "-Command", _OUTSIDE],
            input=base64.b64encode("\0".join(parts).encode("utf-8", "surrogatepass")),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def spawn(port: int, started_by: str) -> bool:
    """Start the headless gateway, detached, without a window or a console.

    Headless rather than the tray: nobody asked for an icon, and it needs
    9 MB less. Outside the caller's job objects on Windows, because Claude Code
    ends its MCP servers' job with the session and a gateway inside it would end
    too. In the data folder, so it never holds a project folder open.
    """
    import subprocess

    from sensei.cli import system

    argv = [*system.launch_command(headless=True), "--port", str(port)]
    env = {**os.environ, "SENSEI_STARTED_BY": started_by}
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
        "env": env,
        "cwd": str(_home()) if _home().is_dir() else None,
    }
    if sys.platform != "win32":
        kwargs["start_new_session"] = True
        try:
            subprocess.Popen(argv, **kwargs)  # noqa: S603
        except OSError:
            return False
        return True
    flags = (
        subprocess.DETACHED_PROCESS  # type: ignore[attr-defined]
        | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
        | subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
    )
    if _in_a_job() and _spawn_outside_jobs(argv, env, kwargs["cwd"] or str(Path.home())):
        return True
    breakaway = 0x01000000  # CREATE_BREAKAWAY_FROM_JOB
    try:
        subprocess.Popen(argv, creationflags=flags | breakaway, **kwargs)  # noqa: S603
    except PermissionError:
        try:
            subprocess.Popen(argv, creationflags=flags, **kwargs)  # noqa: S603
        except OSError:
            return False
        logger.warning(
            "Started the gateway inside %s's job: it may end when that does.", started_by
        )
    except OSError:
        return False
    return True


def ensure(started_by: str, wait: float = 0.0) -> str:
    """Start the gateway if a tool depends on it and nothing answers.

    Returns what it found or did, one word: off, stopped, unwired, running,
    starting (someone else is), started, failed. Never raises.
    """
    try:
        from sensei.config import settings

        if not settings.auto_start:
            return "off"
        if stopped_on_purpose():
            return "stopped"
        port = wired_port()
        if port is None:
            return "unwired"
        if answering(port):
            return "running"
        if not _claim_start():
            return "starting"
        if answering(port):  # it came up between the look and the claim
            with contextlib.suppress(OSError):
                _lock().unlink()
            return "running"
        from sensei import logs

        logs.setup_file_only()  # a start that went wrong should say so somewhere
        if not spawn(port, started_by):
            return "failed"
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            time.sleep(0.2)
            if answering(port):
                break
        return "started"
    except Exception:
        return "failed"


def ensure_in_background(started_by: str) -> None:
    """`ensure` off the caller's path: an MCP handshake does not wait for it."""
    import threading

    threading.Thread(target=ensure, args=(started_by,), name="sensei-revive", daemon=True).start()


# ── the gateway's own notes ─────────────────────────────────────────────────


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        kernel = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        try:
            ok = kernel.GetExitCodeProcess(handle, ctypes.byref(code))
        finally:
            kernel.CloseHandle(handle)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _read_pid_file() -> dict[str, Any] | None:
    with contextlib.suppress(OSError, ValueError):
        data = json.loads(_pid_file().read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("pid"), int):
            return data
    return None


def started(port: int, mode: str) -> None:
    """The gateway is up: say so, and say if the last one never said goodbye."""
    from sensei import __version__

    before = _read_pid_file()
    if before and before.get("pid") != os.getpid() and not _alive(before["pid"]):
        logger.warning(
            "The previous gateway (pid %s, started %s) ended without stopping: "
            "the PC went off, it crashed, or something ended the process.",
            before["pid"],
            before.get("started", "?"),
        )
    with contextlib.suppress(OSError):
        _marker().unlink()
    record = {
        "pid": os.getpid(),
        "port": port,
        "started": time.strftime("%Y-%m-%d %H:%M:%S"),
        "version": __version__,
    }
    with contextlib.suppress(OSError):
        _pid_file().parent.mkdir(parents=True, exist_ok=True)
        _pid_file().write_text(json.dumps(record), encoding="utf-8")
    with contextlib.suppress(OSError):
        _lock().unlink()
    by = os.environ.pop("SENSEI_STARTED_BY", "") or "hand"
    logger.info(
        "Started %s %s on port %s, pid %s, by %s.", mode, __version__, port, os.getpid(), by
    )


def stopped(reason: str, deliberate: bool) -> None:
    """The gateway is going: say why, and stay off if a person asked for that."""
    logger.info("Stopped: %s.", reason)
    before = _read_pid_file()
    if before and before.get("pid") == os.getpid():
        with contextlib.suppress(OSError):
            _pid_file().unlink()
    if deliberate:
        mark_stopped(reason)


def mark_stopped(reason: str) -> None:
    with contextlib.suppress(OSError):
        _marker().parent.mkdir(parents=True, exist_ok=True)
        _marker().write_text(f"{time.strftime('%Y-%m-%d %H:%M')} ({reason})", encoding="utf-8")


# ── sensei start / sensei stop ──────────────────────────────────────────────


def run_start(port: int | None, if_needed: bool) -> int:
    """`sensei start`: by a person, or with --if-needed by a program."""
    if if_needed:
        print(ensure("sensei start --if-needed"))
        return 0
    from sensei.config import settings

    with contextlib.suppress(OSError):
        _marker().unlink()
    port = port or wired_port() or settings.port
    if answering(port):
        print(f"Sensei is already running on port {port}.")
        return 0
    if not spawn(port, "sensei start"):
        print("Could not start Sensei.")
        return 1
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        time.sleep(0.2)
        if answering(port):
            print(f"Sensei is running on port {port}.")
            return 0
    print(f"Sensei did not answer on port {port}. See {_home() / 'gateway.log'}.")
    return 1


def run_stop() -> int:
    """`sensei stop`: end the gateway this data folder belongs to, and keep it off."""
    from sensei import logs

    logs.setup_file_only()
    mark_stopped("sensei stop")
    record = _read_pid_file()
    if not record or not _alive(record["pid"]):
        print("Sensei is not running. It stays off until you start it: sensei start")
        return 0
    pid, port = record["pid"], record.get("port")
    if not _is_gateway(port, record.get("version")):
        print(
            f"No gateway answers on port {port}, so process {pid} was left alone: it may be "
            "another program by now. Sensei stays off until you start it: sensei start"
        )
        return 0
    logger.info("Stopped: sensei stop (pid %s).", pid)
    with contextlib.suppress(OSError):
        _pid_file().unlink()
    import signal

    try:
        os.kill(pid, signal.SIGTERM)
    except OSError as exc:
        print(f"Could not stop Sensei (pid {pid}): {exc}")
        return 1
    deadline = time.monotonic() + 5
    while isinstance(port, int) and answering(port) and time.monotonic() < deadline:
        time.sleep(0.1)
    print("Sensei stopped. It stays off until you start it: sensei start")
    return 0
