"""The tool-output hook endpoints.

What matters most here is not how much they save but what they never do: break
the tool that called them, touch a file the model may edit next, or hand back
an output Claude Code would reject for not matching the tool's shape.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from sensei.compression.ccr import CCRStore
from sensei.compression.router import ContentRouter
from sensei.main import app
from sensei.routers import hooks

LOG = "\n".join(
    f"2026-10-16 12:00:{i % 60:02d} INFO worker-{i % 4} processed batch {i} ok in 12ms"
    for i in range(400)
)


@pytest.fixture
def recorded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """A private CCR store and a ledger stand-in that just remembers calls."""
    store = CCRStore(cache_dir=tmp_path / "ccr")
    monkeypatch.setattr(hooks, "_router", ContentRouter(ccr_store=store, enable_caching=True))
    calls: list[dict[str, Any]] = []

    class Tracker:
        def record(self, savings: dict[str, Any], **kw: Any) -> None:
            calls.append({**savings, **kw})

    monkeypatch.setattr(hooks, "get_savings_tracker", Tracker)
    return calls


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


def _claude(tool: str, response: Any) -> dict[str, Any]:
    return {
        "session_id": "s",
        "hook_event_name": "PostToolUse",
        "tool_name": tool,
        "tool_input": {},
        "tool_response": response,
        "tool_use_id": "t1",
    }


class TestClaudeCode:
    def test_bash_stdout_is_compressed_and_the_shape_kept(
        self, client: TestClient, recorded: list[dict[str, Any]]
    ) -> None:
        response = {"stdout": LOG, "stderr": "", "interrupted": False, "isImage": False}
        r = client.post("/hooks/claude/post-tool-use", json=_claude("Bash", response))
        assert r.status_code == 200
        out = r.json()["hookSpecificOutput"]
        assert out["hookEventName"] == "PostToolUse"
        updated = out["updatedToolOutput"]
        assert set(updated) == set(response), "Claude Code rejects a rewrite of another shape"
        assert len(updated["stdout"]) < len(LOG) / 5
        assert "mcp__sensei__sensei_retrieve(ccr_id=" in updated["stdout"]
        assert updated["interrupted"] is False
        (call,) = recorded
        assert call["tool"] == "Claude Code (hook)"
        assert call["tokens_saved"] > 0

    def test_powershell_is_compressed_like_bash(
        self, client: TestClient, recorded: list[dict[str, Any]]
    ) -> None:
        """Claude Code's other shell tool on Windows answers with the same fields."""
        response = {"stdout": LOG, "stderr": LOG, "interrupted": False, "isImage": False}
        r = client.post("/hooks/claude/post-tool-use", json=_claude("PowerShell", response))
        updated = r.json()["hookSpecificOutput"]["updatedToolOutput"]
        assert set(updated) == set(response)
        assert len(updated["stdout"]) < len(LOG) / 5
        assert len(updated["stderr"]) < len(LOG) / 5
        assert recorded[0]["blocks_compressed"] == 2

    def test_the_original_is_retrievable(
        self, client: TestClient, recorded: list[dict[str, Any]]
    ) -> None:
        r = client.post("/hooks/claude/post-tool-use", json=_claude("Bash", {"stdout": LOG}))
        stdout = r.json()["hookSpecificOutput"]["updatedToolOutput"]["stdout"]
        ccr_id = stdout.rsplit('ccr_id="', 1)[1].split('"', 1)[0]
        store = hooks._pipeline().ccr_store
        assert store is not None and store.retrieve(ccr_id) == LOG

    @pytest.mark.parametrize("tool", ["Read", "Edit", "Write", "NotebookEdit", "MultiEdit"])
    def test_file_tools_are_never_touched(
        self, client: TestClient, recorded: list[dict[str, Any]], tool: str
    ) -> None:
        payload = _claude(tool, {"file": {"content": LOG}, "content": LOG, "stdout": LOG})
        assert client.post("/hooks/claude/post-tool-use", json=payload).json() == {}
        assert recorded == []

    def test_small_output_passes_through(
        self, client: TestClient, recorded: list[dict[str, Any]]
    ) -> None:
        payload = _claude("Bash", {"stdout": "ok\n", "stderr": ""})
        assert client.post("/hooks/claude/post-tool-use", json=payload).json() == {}

    def test_mcp_text_blocks_are_compressed_but_never_senseis_own(
        self, client: TestClient, recorded: list[dict[str, Any]]
    ) -> None:
        blocks = [{"type": "text", "text": LOG}]
        r = client.post("/hooks/claude/post-tool-use", json=_claude("mcp__github__logs", blocks))
        (block,) = r.json()["hookSpecificOutput"]["updatedToolOutput"]
        assert block["type"] == "text" and len(block["text"]) < len(LOG)

        own = _claude("mcp__sensei__sensei_retrieve", blocks)
        assert client.post("/hooks/claude/post-tool-use", json=own).json() == {}

    def test_glob_keeps_its_shape_and_marks_the_cut(
        self, client: TestClient, recorded: list[dict[str, Any]]
    ) -> None:
        names = [f"src/module_{i}/file_{i}.py" for i in range(1000)]
        response = {"filenames": names, "durationMs": 3, "numFiles": 1000, "truncated": False}
        r = client.post("/hooks/claude/post-tool-use", json=_claude("Glob", response))
        updated = r.json()["hookSpecificOutput"]["updatedToolOutput"]
        assert updated["truncated"] is True
        assert updated["numFiles"] == 1000
        assert len(updated["filenames"]) < 1000
        assert "sensei_retrieve" in updated["filenames"][-1]

    def test_a_crash_inside_sensei_fails_open(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def boom(*_a: Any, **_k: Any) -> None:
            raise RuntimeError("compressor exploded")

        monkeypatch.setattr(hooks, "shrink", boom)
        r = client.post("/hooks/claude/post-tool-use", json=_claude("Bash", {"stdout": LOG}))
        assert r.status_code == 200 and r.json() == {}

    def test_garbage_is_an_empty_answer_not_an_error(self, client: TestClient) -> None:
        r = client.post("/hooks/claude/post-tool-use", content=b"not json")
        assert r.status_code == 200 and r.json() == {}

    def test_a_web_page_cannot_use_it(self, client: TestClient) -> None:
        payload = _claude("Bash", {"stdout": LOG})
        r = client.post(
            "/hooks/claude/post-tool-use", json=payload, headers={"Origin": "https://evil.example"}
        )
        assert r.status_code == 403

    def test_switched_off_by_setting(
        self,
        client: TestClient,
        recorded: list[dict[str, Any]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(hooks.settings, "hook_compression", False)
        r = client.post("/hooks/claude/post-tool-use", json=_claude("Bash", {"stdout": LOG}))
        assert r.json() == {}


def _grep(hits: int, text: str) -> str:
    return "\n".join(f"src/app/views.py:{n * 7}:{text} {n}" for n in range(1, hits + 1))


class TestWhatIsWorthReplacing:
    """How much has to be saved depends on whether anything was left out."""

    def test_a_short_output_that_only_gets_regrouped_is_replaced(
        self, recorded: list[dict[str, Any]]
    ) -> None:
        text = _grep(20, "value = compute")
        assert 500 < len(text) < 1000
        shrunk = hooks.shrink(text)
        assert shrunk is not None
        assert "omitted" not in shrunk.text
        assert all(f"{n * 7}:value = compute {n}\n" in shrunk.text for n in range(1, 21))

    def test_a_small_gain_is_enough_when_nothing_was_cut(
        self, recorded: list[dict[str, Any]]
    ) -> None:
        text = _grep(
            40, "    return self.repository.find_by_identifier(request, tenant, options)  #"
        )
        shrunk = hooks.shrink(text)
        assert shrunk is not None
        assert 0.05 < 1 - len(shrunk.text) / len(text) < 0.15

    def test_a_cut_in_a_short_output_has_to_save_twice_as_much(
        self, recorded: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        plain = [f"worker {chr(97 + i)} took over the queue from {chr(98 + i)}" for i in range(20)]
        noise = [f"   Compiling crate{i} v1.{i}.0" for i in range(60)]

        def saving(text: str) -> float:
            result = hooks._pipeline().compress(text, edit_target=True, persist=False)
            assert result.metadata["lossy"]
            hint = hooks._retrieve_hint("0" * 16, 1000, 1000, "")
            return 1 - (len(result.compressed) + len(hint)) / len(text)

        some = "\n".join([*noise[:20], *plain])
        most = "\n".join([*noise[:50], *plain[:6]])
        assert 500 < len(some) < 2000 and 0.15 < saving(some) < 0.30
        assert 500 < len(most) < 2000 and saving(most) > 0.30
        assert hooks.shrink(some) is None
        assert hooks.shrink(most) is not None

    def test_a_cut_in_a_longer_output_keeps_the_usual_share(
        self, recorded: list[dict[str, Any]]
    ) -> None:
        plain = [f"worker {chr(97 + i)} took over the queue from {chr(98 + i)}" for i in range(24)]
        noise = [f"   Compiling crate{i} v1.{i}.0" for i in range(28)]
        text = "\n".join([*noise, *plain, *[p.upper() for p in plain[:12]]])
        shrunk = hooks.shrink(text)
        assert len(text) > 2000 and shrunk is not None
        assert 1 - len(shrunk.text) / len(text) < 0.30

    def test_nothing_is_stored_for_an_output_that_stays(
        self, recorded: list[dict[str, Any]]
    ) -> None:
        store = hooks._pipeline().ccr_store
        assert store is not None
        text = _grep(
            8, "    return self.repository.find_by_identifier(request, tenant, options)  #"
        )
        assert len(
            hooks._pipeline().compress(text, edit_target=True, persist=False).compressed
        ) < len(text)
        assert hooks.shrink(text) is None
        assert store.stats()["total_entries"] == 0

        assert hooks.shrink(LOG) is not None
        assert store.stats()["total_entries"] == 1


def test_copilot_gets_a_modified_result(client: TestClient, recorded: list[dict[str, Any]]) -> None:
    payload = {
        "toolName": "bash",
        "toolArgs": "{}",
        "toolResult": {"resultType": "success", "textResultForLlm": LOG},
    }
    out = client.post("/hooks/copilot/post-tool-use", json=payload).json()
    assert out["modifiedResult"]["resultType"] == "success"
    assert len(out["modifiedResult"]["textResultForLlm"]) < len(LOG)
    assert recorded[0]["tool"] == "Copilot CLI (hook)"

    payload["toolName"] = "view"
    assert client.post("/hooks/copilot/post-tool-use", json=payload).json() == {}


def test_generic_endpoint_for_plugins(client: TestClient, recorded: list[dict[str, Any]]) -> None:
    out = client.post(
        "/hooks/compress",
        json={"tool": "bash", "text": LOG},
        headers={"X-Sensei-Client": "opencode (plugin)"},
    ).json()
    assert len(out["text"]) < len(LOG)
    assert recorded[0]["tool"] == "opencode (plugin)"
    assert client.post("/hooks/compress", json={"tool": "read", "text": LOG}).json() == {}


def test_there_is_no_gemini_or_cursor_endpoint(client: TestClient) -> None:
    """Both were removed after running the real tools: Gemini CLI can only
    deliver a replacement as a failure, and Cursor could not be verified."""
    assert client.post("/hooks/gemini/after-tool", json={}).status_code == 404
    assert client.post("/hooks/cursor/post-tool-use", json={}).status_code == 404
