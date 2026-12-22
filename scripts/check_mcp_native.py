#!/usr/bin/env python3
"""Compare a packed `sensei-mcp` with the packed `sensei mcp` next to it.

    python scripts/check_mcp_native.py dist-dir/sensei/sensei-mcp.exe

The release workflow runs this on what it is about to ship. It is the only place
where the two are found and started the way they are on a user's machine. Uses a
data folder of its own and the standard library.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TEXT = "\n".join(f"2026-01-01 10:00:{i % 60:02d} INFO worker {i % 7} ok" for i in range(3000))


def _request(msg_id: int, method: str, **params: object) -> dict[str, object]:
    return {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params}


def talk(argv: list[str], home: str) -> list[object]:
    # A marker as `sensei stop` leaves it: checking must not start a gateway.
    Path(home, ".sensei").mkdir()
    Path(home, ".sensei", "stopped").write_text("check", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("SENSEI_")}
    env |= {"HOME": home, "USERPROFILE": home}
    began = time.perf_counter()
    with subprocess.Popen(  # noqa: S603 - the program under test
        argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env, cwd=home
    ) as proc:
        def ask(message: dict[str, object]) -> dict:
            proc.stdin.write(json.dumps(message).encode() + b"\n")
            proc.stdin.flush()
            reply = json.loads(proc.stdout.readline())
            print(f"  {(time.perf_counter() - began) * 1000:7.0f} ms  {message['method']}")
            return reply

        def call(msg_id: int, name: str, **arguments: object) -> dict:
            return ask(_request(msg_id, "tools/call", name=name, arguments=arguments))

        replies = [
            ask(_request(1, "initialize", protocolVersion="2025-06-18", capabilities={})),
            ask(_request(2, "tools/list")),
            call(3, "sensei_compress", text=TEXT),
        ]
        ccr_id = json.loads(replies[-1]["result"]["content"][0]["text"])["ccr_id"]
        replies.append(call(4, "sensei_retrieve", ccr_id=ccr_id))
        if replies[-1]["result"]["content"][0]["text"] != TEXT:
            raise SystemExit("the original did not come back")
        proc.stdin.close()
        if proc.wait(timeout=30) != 0:
            raise SystemExit(f"{argv[0]} ended with {proc.returncode}")
    return replies


def main() -> int:
    native = Path(sys.argv[1]).resolve()
    sensei = native.with_name(f"sensei{native.suffix}")
    answers = []
    for argv in ([str(native)], [str(sensei), "mcp"]):
        print(" ".join(argv))
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
            answers.append(talk(argv, home))
    if answers[0] != answers[1]:
        print("::error::sensei-mcp and sensei mcp do not answer the same", file=sys.stderr)
        return 1
    print(f"Same answers. {native.name}: {native.stat().st_size:,} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
