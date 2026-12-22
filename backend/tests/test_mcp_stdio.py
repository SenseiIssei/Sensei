"""The SDK-free stdio server: same tools, same answers, a fraction of the memory.

`sensei.mcp_stdio` exists to keep `sensei mcp` small while it idles next to an
editor. It is only worth having if a client cannot tell it from the SDK server,
so most of these tests compare the two directly.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from sensei import mcp_server, mcp_stdio


@pytest.fixture(autouse=True)
def _isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr("sensei.config.settings.ccr_cache_dir", str(tmp_path / "ccr"))
    monkeypatch.setattr(mcp_server, "_router", None)
    monkeypatch.setattr(mcp_server, "_store", None)


def _session(*messages: dict) -> list[dict]:
    """Feed messages to serve() and return every reply, in order."""
    stdin = io.BytesIO(b"".join(json.dumps(m).encode() + b"\n" for m in messages))
    stdout = io.BytesIO()
    assert mcp_stdio.serve(stdin, stdout) == 0
    return [json.loads(line) for line in stdout.getvalue().splitlines()]


INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "1"},
    },
}


def _call(msg_id: int, name: str, **arguments) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }


def _wire(tmp_path, *, sdk: bool, file_roots: str = "") -> list[dict]:
    """A real `sensei mcp` process over a pipe: initialize, then tools/list."""
    env = {
        **os.environ,
        "USERPROFILE": str(tmp_path),
        "HOME": str(tmp_path),
        "PYTHONUTF8": "1",
        # The code under test, not whatever `pip install -e` points at.
        "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
        "SENSEI_MCP_FILE_ROOTS": file_roots,
        "SENSEI_MCP_SDK": "1" if sdk else "",
    }
    session = [INIT, {"jsonrpc": "2.0", "method": "notifications/initialized"}]
    session.append({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    proc = subprocess.Popen(
        [sys.executable, "-m", "sensei.cli", "mcp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=env,
        cwd=tmp_path,
    )
    replies = []
    try:
        for message in session:
            proc.stdin.write(json.dumps(message).encode() + b"\n")
            proc.stdin.flush()
            if "id" in message:
                replies.append(json.loads(proc.stdout.readline()))
    finally:
        proc.kill()
        proc.wait(timeout=10)
        proc.stdin.close()
        proc.stdout.close()
    for reply in replies:
        reply.get("result", {}).get("serverInfo", {}).pop("version", None)
    return replies


class TestSameAsTheSdk:
    """Byte for byte what the SDK server sent, apart from the version string."""

    @pytest.mark.parametrize("roots", [False, True], ids=["plain", "with-file-roots"])
    def test_handshake_and_tool_list_match(self, tmp_path, roots):
        pytest.importorskip("mcp")
        file_roots = str(tmp_path) if roots else ""
        sdk = _wire(tmp_path, sdk=True, file_roots=file_roots)
        lean = _wire(tmp_path, sdk=False, file_roots=file_roots)
        assert lean == sdk
        names = [t["name"] for t in lean[1]["result"]["tools"]]
        assert ("sensei_read_file" in names) is roots

    def test_instructions_are_the_shared_ones(self):
        reply = _session(INIT)[0]
        assert reply["result"]["instructions"] == mcp_server.server_instructions(
            mcp_server.file_roots()
        )


class TestHandshake:
    def test_echoes_a_known_protocol_version(self):
        assert _session(INIT)[0]["result"]["protocolVersion"] == "2025-06-18"

    def test_answers_an_unknown_version_with_its_latest(self):
        init = {**INIT, "params": {**INIT["params"], "protocolVersion": "2099-01-01"}}
        assert _session(init)[0]["result"]["protocolVersion"] == mcp_stdio.LATEST_VERSION

    def test_names_itself_and_its_version(self):
        info = _session(INIT)[0]["result"]["serverInfo"]
        assert info["name"] == "sensei"
        assert info["version"]

    def test_a_probe_before_initialize_fails_and_initialize_still_works(self):
        probe = {"jsonrpc": "2.0", "id": 1, "method": "server/discover", "params": {}}
        replies = _session(probe, {**INIT, "id": 2})
        assert replies[0]["error"]["code"] == mcp_stdio.METHOD_NOT_FOUND
        assert "result" in replies[1]

    def test_notifications_get_no_reply(self):
        replies = _session(INIT, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert len(replies) == 1

    def test_ping_works_at_any_time(self):
        assert _session({"jsonrpc": "2.0", "id": 7, "method": "ping"})[0]["result"] == {}

    def test_empty_lists_for_what_it_does_not_offer(self):
        replies = _session(
            INIT,
            {"jsonrpc": "2.0", "id": 2, "method": "resources/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "prompts/list"},
        )
        assert replies[1]["result"] == {"resources": []}
        assert replies[2]["result"] == {"prompts": []}

    def test_unknown_methods_are_method_not_found(self):
        reply = _session(INIT, {"jsonrpc": "2.0", "id": 2, "method": "bogus/method"})[1]
        assert reply["error"]["code"] == mcp_stdio.METHOD_NOT_FOUND

    def test_garbage_and_batches_are_errors_not_crashes(self):
        stdin = io.BytesIO(b"not json\n[1, 2]\n" + json.dumps(INIT).encode() + b"\n")
        stdout = io.BytesIO()
        mcp_stdio.serve(stdin, stdout)
        replies = [json.loads(line) for line in stdout.getvalue().splitlines()]
        assert replies[0]["error"]["code"] == mcp_stdio.PARSE_ERROR
        assert replies[1]["error"]["code"] == mcp_stdio.INVALID_REQUEST
        assert "result" in replies[2]


class TestTools:
    def test_compress_and_retrieve_round_trip(self):
        text = json.dumps([{"id": i, "name": f"item-{i}"} for i in range(60)])
        reply = _session(INIT, _call(2, "sensei_compress", text=text))[1]["result"]
        assert reply["isError"] is False
        body = json.loads(reply["content"][0]["text"])
        assert reply["structuredContent"] == {"result": reply["content"][0]["text"]}
        assert body["tokens_saved"] > 0
        back = _session(INIT, _call(2, "sensei_retrieve", ccr_id=body["ccr_id"]))[1]["result"]
        assert back["content"][0]["text"] == text

    def test_same_payload_as_the_shared_function(self):
        text = "line\n" * 50
        reply = _session(INIT, _call(2, "sensei_compress", text=text))[1]["result"]
        assert reply["content"][0]["text"] == mcp_server.compress_text(text)

    def test_integer_arguments_are_coerced_like_the_sdk_did(self):
        text = "x" * 500
        ccr = mcp_server._pipeline()[1].store(text, "short", "text")
        reply = _session(INIT, _call(2, "sensei_retrieve", ccr_id=ccr, offset="10", max_chars=5))[1]
        assert reply["result"]["content"][0]["text"].startswith("xxxxx\n[sensei:")

    def test_bad_arguments_are_tool_errors(self):
        replies = _session(
            INIT,
            _call(2, "sensei_compress"),
            _call(3, "sensei_retrieve", ccr_id="x", offset="abc"),
        )
        for reply in replies[1:]:
            assert reply["result"]["isError"] is True
            assert reply["result"]["content"][0]["text"].startswith("Error executing tool")

    def test_unknown_tool(self):
        reply = _session(INIT, _call(2, "nope"))[1]["result"]
        assert reply == {
            "content": [{"type": "text", "text": "Unknown tool: nope"}],
            "isError": True,
        }

    def test_stats(self):
        reply = _session(INIT, _call(2, "sensei_stats"))[1]["result"]
        assert "version" in json.loads(reply["content"][0]["text"])


class TestWhenTheSdkIsStillUsed:
    def test_by_default_stdio_is_served_without_it(self, monkeypatch, tmp_path):
        monkeypatch.delenv("SENSEI_MCP_SDK", raising=False)
        monkeypatch.setattr("sensei.config.settings.mcp_servers_file", str(tmp_path / "none.json"))
        assert mcp_stdio.usable()

    def test_a_servers_file_without_servers_does_not_need_it(self, monkeypatch, tmp_path):
        monkeypatch.delenv("SENSEI_MCP_SDK", raising=False)
        servers = tmp_path / "mcp-servers.json"
        servers.write_text('{"mcpServers": {}}', encoding="utf-8")
        monkeypatch.setattr("sensei.config.settings.mcp_servers_file", str(servers))
        assert mcp_stdio.usable()

    def test_the_proxy_needs_it(self, monkeypatch, tmp_path):
        monkeypatch.delenv("SENSEI_MCP_SDK", raising=False)
        servers = tmp_path / "mcp-servers.json"
        servers.write_text('{"mcpServers": {"rea": {"command": "x"}}}', encoding="utf-8")
        monkeypatch.setattr("sensei.config.settings.mcp_servers_file", str(servers))
        assert not mcp_stdio.usable()

    def test_it_can_be_asked_for(self, monkeypatch):
        monkeypatch.setenv("SENSEI_MCP_SDK", "1")
        assert not mcp_stdio.usable()

    def test_serving_imports_neither_it_nor_pydantic(self, tmp_path):
        code = (
            "import io, json, sys\n"
            "from sensei import mcp_stdio\n"
            "msgs = [{'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}},\n"
            "        {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'},\n"
            "        {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call',\n"
            "         'params': {'name': 'sensei_compress', 'arguments': {'text': 'a ' * 200}}}]\n"
            "out = io.BytesIO()\n"
            "mcp_stdio.serve(io.BytesIO(b''.join(json.dumps(m).encode() + b'\\n' for m in msgs)), out)\n"
            "assert len(out.getvalue().splitlines()) == 3\n"
            "heavy = {'mcp', 'pydantic', 'pydantic_core', 'pydantic_settings', 'asyncio'}\n"
            "print(sorted({m.split('.')[0] for m in sys.modules} & heavy))\n"
        )
        env = {**os.environ, "USERPROFILE": str(tmp_path), "HOME": str(tmp_path)}
        out = subprocess.run(  # noqa: S603 - our own interpreter and code
            [sys.executable, "-c", code],
            check=False,
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        assert out.returncode == 0, out.stderr
        assert out.stdout.strip() == "[]"

    def test_waiting_for_a_call_loads_no_compressor(self, tmp_path):
        """Most sessions start the server and never call it. Until one does, it
        holds neither the compressors nor what the proxy needs."""
        code = textwrap.dedent(
            """
            import io, json, sys
            from sensei import mcp_stdio

            WATCHED = {"asyncio", "ssl", "sensei.mcp_proxy",
                       "sensei.compression.ccr", "sensei.compression.router"}

            def ask(method, **params):
                init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
                message = {"jsonrpc": "2.0", "id": 2, "method": method, "params": params}
                lines = [json.dumps(m).encode() for m in (init, message)]
                out = io.BytesIO()
                mcp_stdio.serve(io.BytesIO(bytes([10]).join(lines)), out)
                assert len(out.getvalue().splitlines()) == 2
                print(sorted(WATCHED & set(sys.modules)), file=sys.__stdout__)

            assert mcp_stdio.usable()
            ask("tools/list")
            ask("tools/call", name="sensei_retrieve", arguments={"ccr_id": "none"})
            ask("tools/call", name="sensei_compress", arguments={"text": "a " * 200})
            """
        )
        env = {**os.environ, "USERPROFILE": str(tmp_path), "HOME": str(tmp_path)}
        env.pop("SENSEI_MCP_SDK", None)
        out = subprocess.run(  # noqa: S603 - our own interpreter and code
            [sys.executable, "-c", code],
            check=False,
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        assert out.returncode == 0, out.stderr
        waiting, retrieving, compressing = out.stdout.splitlines()
        assert waiting == "[]"
        assert retrieving == "['sensei.compression.ccr']"
        assert "sensei.compression.router" in compressing
