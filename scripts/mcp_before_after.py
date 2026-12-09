"""Before/after token counts through Sensei's MCP server, the way an agent calls it.

    python -I scripts/mcp_before_after.py <file> [<file> ...]

Starts `sensei mcp` over stdio (standard library only, no MCP SDK needed), sends
each file to `sensei_compress`, and prints a Markdown table with the token counts
Sensei reports. Also prints how long the server took to answer `initialize`, and
its process id so you can measure its memory while it idles, for example with
lean-agent's measure.ps1 -Id <pid> -Idle 10.

Set SENSEI_CMD to use another command line (default: "sensei mcp").
"""

import json
import os
import shlex
import subprocess
import sys
import time


def main(paths):
    cmd = os.environ.get("SENSEI_CMD", "sensei mcp")
    if os.name != "nt":
        cmd = shlex.split(cmd)  # Windows takes the command line as one string
    t0 = time.perf_counter()
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        bufsize=1,
    )
    next_id = 0

    def call(method, params):
        nonlocal next_id
        next_id += 1
        proc.stdin.write(
            json.dumps(
                {"jsonrpc": "2.0", "id": next_id, "method": method, "params": params}
            )
            + "\n"
        )
        proc.stdin.flush()
        while True:
            msg = json.loads(proc.stdout.readline())
            if msg.get("id") == next_id:
                if "error" in msg:
                    raise RuntimeError(msg["error"])
                return msg["result"]

    call(
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "before-after", "version": "1"},
        },
    )
    ready_ms = (time.perf_counter() - t0) * 1000
    proc.stdin.write(
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n"
    )
    proc.stdin.flush()

    rows, total_in, total_out = [], 0, 0
    for p in paths:
        with open(p, encoding="utf-8", errors="replace") as f:
            text = f.read()
        t = time.perf_counter()
        res = call(
            "tools/call", {"name": "sensei_compress", "arguments": {"text": text}}
        )
        ms = (time.perf_counter() - t) * 1000
        body = res["content"][0]["text"]
        data = json.loads(body)
        if "result" in data and isinstance(data["result"], str):
            data = json.loads(data["result"])
        a, b = data["original_tokens"], data["compressed_tokens"]
        total_in += a
        total_out += b
        rows.append(
            (
                os.path.basename(p),
                data.get("content_type", "?"),
                a,
                b,
                100 * (a - b) / a if a else 0,
                ms,
            )
        )

    print(f"server ready in {ready_ms:.0f} ms, pid {proc.pid}\n")
    print("| Input | Detected as | Tokens before | Tokens after | Saved | Time |")
    print("|---|---|--:|--:|--:|--:|")
    for name, kind, a, b, pct, ms in rows:
        print(f"| {name} | {kind} | {a:,} | {b:,} | {pct:.1f}% | {ms:.0f} ms |")
    print(
        f"| **All** | | **{total_in:,}** | **{total_out:,}** | **{100 * (total_in - total_out) / total_in:.1f}%** | |"
    )
    if os.environ.get("HOLD"):
        time.sleep(float(os.environ["HOLD"]))
    proc.stdin.close()
    proc.wait(timeout=10)


if __name__ == "__main__":
    main(sys.argv[1:])
