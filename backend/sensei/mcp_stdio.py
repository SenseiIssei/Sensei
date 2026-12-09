"""The stdio MCP server without the MCP SDK.

`sensei mcp` is started by an editor and lives as long as the editor does, so
what it costs while idle is paid all day. With the SDK it held about 63 MB, more
than half of that for the SDK itself (its protocol models, both protocol eras,
the HTTP transports) and none of it needed to answer four tool calls over a
pipe. This module speaks the stdio handshake that clients use (MCP
2024-11-05 to 2025-11-25) with the standard library and serves the same tool
functions as `sensei.mcp_server.build_server`, so the answers are identical.

The SDK is still used when it is needed:

- other MCP servers are configured behind Sensei (the proxy is an MCP client),
- SENSEI_MCP_SDK=1 is set, as a way back if a client ever needs the SDK,
- the HTTP transports.

A client that opens with something newer than `initialize` (a 2026-07-28
discovery probe) gets "method not found" and falls back to `initialize`, as it
does with every server that predates that protocol.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from typing import Any, BinaryIO

from sensei import __version__, mcp_server

HANDSHAKE_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
LATEST_VERSION = HANDSHAKE_VERSIONS[-1]

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602

# What the SDK's server advertised, so a client sees no difference.
CAPABILITIES: dict[str, Any] = {
    "experimental": {},
    "prompts": {"listChanged": False},
    "resources": {"listChanged": False, "subscribe": False},
    "tools": {"listChanged": False},
}


def usable() -> bool:
    """Whether stdio can be served without the SDK."""
    if os.environ.get("SENSEI_MCP_SDK", "").strip().lower() in ("1", "true", "yes"):
        return False
    from sensei.config import settings

    try:
        if not settings.mcp_servers_path.exists():
            # The usual case, answered without the proxy module: it brings
            # asyncio and ssl, which would then stay loaded for nothing.
            return True
        from sensei.mcp_proxy import load_config

        return not load_config()
    except Exception:
        # A broken servers file is reported by the SDK path, as before.
        return False


# ── Tool table ──────────────────────────────────────────────────────────────
# Schemas are written out to match what the SDK generated from the signatures
# in build_server; tests/test_mcp_stdio.py compares the two.


def _string(title: str) -> dict[str, Any]:
    return {"title": title, "type": "string"}


def _optional(kind: str, title: str) -> dict[str, Any]:
    return {"anyOf": [{"type": kind}, {"type": "null"}], "default": None, "title": title}


def _output(name: str) -> dict[str, Any]:
    return {
        "properties": {"result": {"title": "Result", "type": "string"}},
        "required": ["result"],
        "type": "object",
        "title": f"{name}Output",
    }


class Tool:
    def __init__(
        self,
        name: str,
        description: str,
        properties: dict[str, dict[str, Any]],
        required: list[str],
        func: Callable[..., str],
    ) -> None:
        self.name = name
        self.func = func
        self.properties = properties
        self.required = required
        schema: dict[str, Any] = {"properties": properties}
        if required:
            schema["required"] = required
        schema["type"] = "object"
        schema["title"] = f"{name}Arguments"
        self.listing = {
            "name": name,
            "description": description,
            "inputSchema": schema,
            "outputSchema": _output(name),
        }

    def arguments(self, given: Any) -> dict[str, Any]:
        """Check and coerce arguments the way the SDK's validation did."""
        if given is None:
            given = {}
        if not isinstance(given, dict):
            raise ValueError("arguments must be an object")
        missing = [name for name in self.required if name not in given]
        if missing:
            raise ValueError(f"missing required argument: {', '.join(missing)}")
        out: dict[str, Any] = {}
        for name, spec in self.properties.items():
            if name not in given:
                continue
            value = given[name]
            kinds = [o["type"] for o in spec["anyOf"]] if "anyOf" in spec else [spec["type"]]
            out[name] = _coerce(name, value, kinds)
        return out


def _coerce(name: str, value: Any, kinds: list[str]) -> Any:
    if value is None and "null" in kinds:
        return None
    if "string" in kinds and isinstance(value, str):
        return value
    if "integer" in kinds:
        if isinstance(value, bool):
            pass
        elif isinstance(value, int):
            return value
        elif isinstance(value, float) and value.is_integer():
            return int(value)
        elif isinstance(value, str):
            try:
                return int(value.strip())
            except ValueError:
                pass
    expected = " or ".join(k for k in kinds if k != "null")
    raise ValueError(f"{name}: expected {expected}, got {type(value).__name__}")


def tools() -> dict[str, Tool]:
    roots = mcp_server.file_roots()
    table = [
        Tool(
            "sensei_compress",
            mcp_server.COMPRESS_DESCRIPTION,
            {"text": _string("Text"), "content_type": _optional("string", "Content Type")},
            ["text"],
            mcp_server.compress_text,
        ),
    ]
    if roots:
        table.append(
            Tool(
                "sensei_read_file",
                mcp_server.read_file_description(roots),
                {"path": _string("Path")},
                ["path"],
                lambda path: mcp_server.read_file_text(path, roots),
            )
        )
    table += [
        Tool(
            "sensei_retrieve",
            mcp_server.RETRIEVE_DESCRIPTION,
            {
                "ccr_id": _string("Ccr Id"),
                "offset": {"default": 0, "title": "Offset", "type": "integer"},
                "max_chars": _optional("integer", "Max Chars"),
                "view": {"default": "original", "title": "View", "type": "string"},
            },
            ["ccr_id"],
            mcp_server.retrieve_text,
        ),
        Tool("sensei_stats", mcp_server.STATS_DESCRIPTION, {}, [], mcp_server.stats_text),
    ]
    return {t.name: t for t in table}


# ── Protocol ────────────────────────────────────────────────────────────────


class Server:
    def __init__(self) -> None:
        self.tools = tools()
        self.instructions = mcp_server.server_instructions(mcp_server.file_roots())
        self.initialized = False

    def handle(self, message: Any) -> dict[str, Any] | None:
        """One incoming message in, at most one response out."""
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return _error(None, INVALID_REQUEST, "Invalid Request")
        method = message.get("method")
        msg_id = message.get("id")
        if method is None:
            return None  # a response to something we never send
        if "id" not in message:
            return None  # notifications: initialized, cancelled, progress
        params = message.get("params") or {}
        if not isinstance(method, str) or not isinstance(params, dict):
            return _error(msg_id, INVALID_REQUEST, "Invalid Request")

        if method == "initialize":
            return _result(msg_id, self.initialize(params))
        if method == "ping":
            return _result(msg_id, {})
        if not self.initialized:
            # A newer client probing first; it falls back to initialize.
            return _error(msg_id, METHOD_NOT_FOUND, "Method not found", method)
        if method == "tools/list":
            return _result(msg_id, {"tools": [t.listing for t in self.tools.values()]})
        if method == "tools/call":
            return _result(msg_id, self.call(params))
        if method == "resources/list":
            return _result(msg_id, {"resources": []})
        if method == "resources/templates/list":
            return _result(msg_id, {"resourceTemplates": []})
        if method == "prompts/list":
            return _result(msg_id, {"prompts": []})
        if method == "logging/setLevel":
            return _result(msg_id, {})
        return _error(msg_id, METHOD_NOT_FOUND, "Method not found", method)

    def initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        requested = params.get("protocolVersion")
        version = requested if requested in HANDSHAKE_VERSIONS else LATEST_VERSION
        self.initialized = True
        return {
            "capabilities": CAPABILITIES,
            "instructions": self.instructions,
            "protocolVersion": version,
            "serverInfo": {"name": "sensei", "version": __version__},
        }

    def call(self, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        tool = self.tools.get(name) if isinstance(name, str) else None
        if tool is None:
            return _tool_error(f"Unknown tool: {name}")
        try:
            kwargs = tool.arguments(params.get("arguments"))
        except ValueError as exc:
            return _tool_error(f"Error executing tool {name}: {exc}")
        try:
            text = tool.func(**kwargs)
        except Exception as exc:
            return _tool_error(f"Error executing tool {name}: {exc}")
        return {
            "content": [{"type": "text", "text": text}],
            "isError": False,
            "structuredContent": {"result": text},
        }


def _result(msg_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": msg_id, "error": error}


def _tool_error(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": True}


def serve(stdin: BinaryIO | None = None, stdout: BinaryIO | None = None) -> int:
    """Answer newline-delimited JSON-RPC on stdin until it closes.

    Blocks on the read between messages, so an idle server uses no CPU.
    """
    reader = stdin or sys.stdin.buffer
    writer = stdout or sys.stdout.buffer
    if stdout is None:
        # Anything else that prints must not land between protocol messages.
        sys.stdout = sys.stderr
    server = Server()
    for raw in iter(reader.readline, b""):
        line = raw.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            reply: dict[str, Any] | None = _error(None, PARSE_ERROR, "Parse error")
        else:
            if isinstance(message, list):
                reply = _error(None, INVALID_REQUEST, "Batches are not supported")
            else:
                reply = server.handle(message)
        if reply is not None:
            writer.write(
                json.dumps(reply, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            )
            writer.write(b"\n")
            writer.flush()
    return 0
