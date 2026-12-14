"""Compression gateway — OpenAI- and Anthropic-compatible.

Point any tool at Sensei as its API base URL and Sensei transparently compresses
each prompt before forwarding it upstream, then returns a normal response.

- OpenAI clients (OpenAI SDK, Cursor, Continue, Aider, LangChain):
  base URL ``http://<host>:<port>/v1`` → ``/v1/chat/completions``.
- Codex and anything else on OpenAI's Responses API → ``/v1/responses``
  (plus ``/v1/responses/compact`` and ``/v1/responses/input_tokens``).
- Anthropic clients (Claude Code, Anthropic SDK): ``ANTHROPIC_BASE_URL`` →
  ``http://<host>:<port>`` → ``/v1/messages`` and ``/v1/messages/count_tokens``.

Auth is pass-through: whatever key the client sends (``Authorization: Bearer`` or
``x-api-key``) is forwarded upstream, so tools keep using their own credentials.
If the client sends no key, Sensei falls back to a server-configured one. Savings
are reported in ``X-Sensei-*`` headers and a ``sensei`` block in JSON responses.

Upstream failures are reported as what they were. A provider that answers 429
gets retried (honouring Retry-After) and, if it is still 429, the client sees
429 — not a 200 with an error hidden inside an event stream. Optionally a local
model takes over when the provider stays down; see ``fallback_enabled``.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import random
import re
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

import anyio
import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response, StreamingResponse

from sensei.compression.router import ContentRouter
from sensei.config import settings
from sensei.gateway import ccr, extras, pipeline
from sensei.gateway.intercept import Retriever
from sensei.gateway.session import live_zone
from sensei.models.api import APIModelProvider
from sensei.savings import get_savings_tracker
from sensei.security.filtering import check_policy
from sensei.security.redaction import redact_payload
from sensei.usage import Usage, UsageSniffer, from_response

logger = logging.getLogger(__name__)

router = APIRouter(tags=["gateway"])

# Don't compress content below this length — overhead isn't worth it.
_MIN_COMPRESS_LEN = 100
_ANTHROPIC_VERSION = "2023-06-01"

_content_router: ContentRouter | None = None


def init_gateway_deps(content_router: ContentRouter) -> None:
    global _content_router
    _content_router = content_router
    # Originals the compression pipeline stored itself (on disk, by the same
    # deterministic id) are reachable through `sensei_retrieve` too.
    ccr.store.fallback = content_router.retrieve_original


def _router() -> ContentRouter:
    """The shared content router, lazily created if startup hasn't run."""
    global _content_router
    if _content_router is None:
        _content_router = ContentRouter(enable_caching=False)
    return _content_router


# ─── savings bookkeeping ─────────────────────────────────────────────────────


def _no_savings() -> dict[str, Any]:
    return {
        "compression_enabled": False,
        "tokens_saved": 0,
        "blocks_compressed": 0,
        "prompt_tokens_before": 0,
        "prompt_tokens_after": 0,
        "compression_ratio": 1.0,
    }


def _savings(before: int, after: int, saved: int, blocks: int) -> dict[str, Any]:
    return {
        "compression_enabled": True,
        "tokens_saved": saved,
        "blocks_compressed": blocks,
        "prompt_tokens_before": before,
        "prompt_tokens_after": after,
        "compression_ratio": round(after / before, 4) if before else 1.0,
    }


class _Tally:
    """Running totals while one request body is compressed."""

    __slots__ = ("after", "before", "blocks", "saved")

    def __init__(self) -> None:
        self.before = self.after = self.saved = self.blocks = 0

    def add(self, before: int, after: int, saved: int, blocks: int) -> None:
        self.before += before
        self.after += after
        self.saved += saved
        self.blocks += blocks

    def result(self) -> dict[str, Any]:
        if self.before:
            return _savings(self.before, self.after, self.saved, self.blocks)
        return _savings(0, 0, 0, self.blocks) if self.blocks else _no_savings()


# Which client sent this. Ordered most- to least-specific, because several of
# these ship an SDK string as well as their own — Claude Code sends both
# "claude-cli" and "anthropic-sdk-python", and attributing its savings to the
# SDK would merge four different tools into one bar on the dashboard.
_CLIENT_SIGNATURES: tuple[tuple[str, str], ...] = (
    ("claude-cli", "Claude Code"),
    ("claude-code", "Claude Code"),
    ("cursor", "Cursor"),
    ("windsurf", "Windsurf"),
    ("codex", "Codex"),
    ("aider", "Aider"),
    ("cline", "Cline"),
    ("roo-code", "Roo Code"),
    ("kilo-code", "Kilo Code"),
    ("continue", "Continue"),
    ("opencode", "opencode"),
    ("goose", "Goose"),
    ("crush", "Crush"),
    ("zed", "Zed"),
    ("copilot", "Copilot"),
    ("rea-agents", "REA"),
    ("sensei", "Sensei UI"),
    # SDKs last: a bare SDK string means "something we don't have a name for",
    # which is still more useful on a chart than "unknown".
    ("anthropic", "Anthropic SDK"),
    ("openai", "OpenAI SDK"),
    ("langchain", "LangChain"),
    ("litellm", "LiteLLM"),
    ("httpx", "httpx"),
    ("curl", "curl"),
)


def _client_name(request: Request) -> str:
    """A stable, human-readable name for whatever sent this request.

    An explicit ``X-Sensei-Client`` header wins, so a tool that wants to be
    labelled correctly can say so instead of being pattern-matched.
    """
    explicit = request.headers.get("x-sensei-client", "").strip()
    if explicit:
        return explicit[:64]
    raw = request.headers.get("user-agent", "").strip()
    agent = raw.lower()
    for needle, label in _CLIENT_SIGNATURES:
        if needle in agent:
            return label

    # Fall back to the agent's own name rather than dropping it: an unmatched
    # `python-httpx/0.28` says which tool it was, and takes one line to add to
    # the table above. Only the product token, so versions group together.
    product = raw.split(" ", 1)[0].split("/", 1)[0]
    return product[:64] if product else ""


def _completion_tokens(data: dict[str, Any]) -> int:
    """How many tokens the model wrote, across every wire format."""
    return from_response(data).output


def _savings_headers(savings: dict[str, Any]) -> dict[str, str]:
    return {
        "X-Sensei-Tokens-Saved": str(savings.get("tokens_saved", 0)),
        "X-Sensei-Compression-Ratio": str(savings.get("compression_ratio", 1.0)),
        "X-Sensei-Compression-Enabled": str(savings.get("compression_enabled", False)).lower(),
    }


# ─── compression of request bodies ───────────────────────────────────────────


def _compress_text(text: Any, *, edit_target: bool | str = False) -> tuple[Any, int, int, int, int]:
    """Compress a single string; return (text, before, after, saved, blocks).

    Fails open: a compressor that trips over an input costs the saving on that
    block, never the request it was part of.
    """
    if not isinstance(text, str) or len(text) < _MIN_COMPRESS_LEN:
        return text, 0, 0, 0, 0
    try:
        r = _router().compress(
            text, edit_target=bool(edit_target), verbatim=edit_target == pipeline.VERBATIM
        )
    except Exception as exc:
        logger.warning("Compression failed, sending the block as it is: %s", type(exc).__name__)
        return text, 0, 0, 0, 0
    return r.compressed, r.original_tokens, r.compressed_tokens, r.tokens_saved, 1


# One worker, so turns are prepared in the order they arrive and the live zone
# sees one at a time, exactly as when this ran on the event loop. Off the loop,
# a 4 MB log being compressed no longer stops every other stream for a second.
_prepare_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sensei-prepare")


def _prepare_or_passthrough(api: str, body: dict[str, Any], **kwargs: Any) -> pipeline.Prepared:
    try:
        return pipeline.prepare(api, body, compress_text=_compress_text, **kwargs)
    except Exception:
        # The agent's turn matters more than its size: send it as it came.
        logger.exception("Preparing a %s request failed, forwarding it uncompressed", api)
        return pipeline.Prepared(api, dict(body), _no_savings(), cause="error")


async def _prepare(api: str, body: dict[str, Any], **kwargs: Any) -> pipeline.Prepared:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        _prepare_pool, partial(_prepare_or_passthrough, api, body, **kwargs)
    )


def _compress_part_list(
    parts: list[Any], tally: _Tally, *, edit_target: bool | str, types: tuple[str, ...]
) -> list[Any]:
    """Compress the text parts of a content list; images, audio and files pass."""
    out = []
    for part in parts:
        if isinstance(part, dict) and part.get("type") in types and "text" in part:
            new_text, *counts = _compress_text(part["text"], edit_target=edit_target)
            tally.add(*counts)
            out.append(part if new_text is part["text"] else {**part, "text": new_text})
        else:
            out.append(part)
    return out


def compress_request_messages(
    messages: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Compress OpenAI-style chat messages, preserving order/roles/extra fields.

    System messages are compressed only when ``gateway_compress_system`` is on.
    ``tool`` messages are tool results — what an agent read from disk or from a
    command — and are compressed as edit targets, so code in them stays exact.
    Images and audio parts pass through untouched.
    """
    if not settings.compression_enabled:
        return messages, _no_savings()

    preserve = settings.gateway_preserve_cache
    last_idx = len(messages) - 1
    tally = _Tally()

    out: list[dict[str, Any]] = []
    for idx, msg in enumerate(messages):
        role = msg.get("role", "user")
        content = msg.get("content")
        skip_system = role in ("system", "developer") and not settings.gateway_compress_system
        if (preserve and idx != last_idx) or skip_system:
            out.append(msg)
            continue
        edit_target = pipeline.exact_role(role)
        if isinstance(content, str):
            new_content, *counts = _compress_text(content, edit_target=edit_target)
            tally.add(*counts)
        elif isinstance(content, list):
            new_content = _compress_part_list(
                content, tally, edit_target=edit_target, types=("text",)
            )
        else:
            out.append(msg)
            continue
        out.append({**msg, "content": new_content})

    return out, tally.result()


def _compress_anthropic_content(
    content: Any, *, edit_target: bool | str = False
) -> tuple[Any, int, int, int, int]:
    """Compress an Anthropic ``content`` value (string or list of blocks)."""
    if isinstance(content, str):
        return _compress_text(content, edit_target=edit_target)
    if isinstance(content, list):
        tally = _Tally()
        out = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                new_text, *counts = _compress_text(block.get("text"), edit_target=edit_target)
                tally.add(*counts)
                out.append({**block, "text": new_text})
            elif isinstance(block, dict) and block.get("type") == "tool_result":
                # Tool outputs (file reads, command output, search results) are
                # where agents like Claude Code spend most tokens. They are
                # also what the model edits next, so code inside stays exact.
                inner, *counts = _compress_anthropic_content(block.get("content"), edit_target=True)
                tally.add(*counts)
                out.append({**block, "content": inner})
            else:
                out.append(block)
        return out, tally.before, tally.after, tally.saved, tally.blocks
    return content, 0, 0, 0, 0


def compress_anthropic_request(
    system: Any, messages: list[dict[str, Any]]
) -> tuple[Any, list[dict[str, Any]], dict[str, Any]]:
    """Compress an Anthropic Messages request (top-level ``system`` + messages)."""
    if not settings.compression_enabled:
        return system, messages, _no_savings()

    # Compression is deterministic: the same text always yields the same bytes.
    # The provider only ever sees the transformed request, so it caches *that*,
    # and next turn the same prefix transforms identically and the cache hits.
    # Compressing everything is therefore cache-safe, and measurably so — the
    # prefix hashes identical across two turns.
    #
    # What is not safe is a decision that depends on position. `preserve_cache`
    # compresses only the newest message, so a message compressed while it was
    # newest arrives uncompressed on the next turn: different bytes, cache miss.
    preserve = settings.gateway_preserve_cache
    tally = _Tally()
    new_system = system
    if system is not None and settings.gateway_compress_system and not preserve:
        new_system, *counts = _compress_anthropic_content(system)
        tally.add(*counts)

    new_messages = []
    last_idx = len(messages) - 1
    for idx, msg in enumerate(messages):
        if (preserve and idx != last_idx) or pipeline.untouched_role(msg.get("role")):
            new_messages.append(msg)  # keep the cached prefix byte-exact
            continue
        new_content, *counts = _compress_anthropic_content(
            msg.get("content"), edit_target=pipeline.exact_role(msg.get("role", "user"))
        )
        tally.add(*counts)
        new_messages.append({**msg, "content": new_content})

    return new_system, new_messages, tally.result()


# Responses API item types whose `output` is a tool result.
_TOOL_OUTPUT_ITEMS = (
    "function_call_output",
    "custom_tool_call_output",
    "local_shell_call_output",
    "mcp_call_output",
)
_TEXT_PART_TYPES = ("input_text", "output_text", "text")


def compress_responses_request(body: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Compress an OpenAI Responses request (``instructions`` + ``input``).

    Text parts of messages and the ``output`` of tool calls are compressed.
    Everything else — function calls, reasoning items (often encrypted),
    images, file references, item ids — passes through untouched, because the
    API validates them and the model relies on them being exactly as it left
    them.
    """
    if not settings.compression_enabled:
        return body, _no_savings()

    tally = _Tally()
    out = dict(body)
    preserve = settings.gateway_preserve_cache

    instructions = body.get("instructions")
    if isinstance(instructions, str) and settings.gateway_compress_system and not preserve:
        out["instructions"], *counts = _compress_text(instructions)
        tally.add(*counts)

    items = body.get("input")
    if isinstance(items, str):
        out["input"], *counts = _compress_text(items, edit_target=pipeline.exact_role("user"))
        tally.add(*counts)
        return out, tally.result()
    if not isinstance(items, list):
        return out, tally.result()

    last_idx = len(items) - 1
    new_items: list[Any] = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict) or (preserve and idx != last_idx):
            new_items.append(item)
            continue
        kind = item.get("type", "message" if "role" in item else "")
        if kind == "message":
            role = item.get("role")
            if role in ("system", "developer") and not settings.gateway_compress_system:
                new_items.append(item)
                continue
            content = item.get("content")
            exact = pipeline.exact_role(role)
            if isinstance(content, str):
                new_content, *counts = _compress_text(content, edit_target=exact)
                tally.add(*counts)
            elif isinstance(content, list):
                new_content = _compress_part_list(
                    content, tally, edit_target=exact, types=_TEXT_PART_TYPES
                )
            else:
                new_items.append(item)
                continue
            new_items.append({**item, "content": new_content})
        elif kind in _TOOL_OUTPUT_ITEMS:
            output = item.get("output")
            if isinstance(output, str):
                new_output, *counts = _compress_text(output, edit_target=True)
                tally.add(*counts)
            elif isinstance(output, list):
                new_output = _compress_part_list(
                    output, tally, edit_target=True, types=_TEXT_PART_TYPES
                )
            else:
                new_items.append(item)
                continue
            new_items.append({**item, "output": new_output})
        else:
            new_items.append(item)
    out["input"] = new_items
    return out, tally.result()


# ─── upstream forwarding ─────────────────────────────────────────────────────


def _is_sensei_token(value: str) -> bool:
    """Sensei's own access token. It opens this door and goes no further."""
    if not settings.auth_enabled or not settings.auth_token:
        return False
    return hmac.compare_digest(value.encode(), settings.auth_token.encode())


def _bearer(value: str) -> str:
    return value[7:].strip() if value.lower().startswith("bearer ") else ""


def _incoming_bearer(request: Request) -> str | None:
    """The provider key the client sent, if that is what its bearer token is."""
    token = _bearer(request.headers.get("authorization", ""))
    return None if not token or _is_sensei_token(token) else token


# Client headers the provider needs to see: whose account and project pays,
# which beta features are on, retry safety, and which client this is. Anything
# not listed stays here, cookies and proxy headers above all.
_FORWARD_PREFIXES = ("openai-", "anthropic-", "x-stainless-", "x-claude-", "x-codex-")
_FORWARD_HEADERS = frozenset(
    {
        "user-agent",
        "idempotency-key",
        "x-client-request-id",
        "x-app",
        "originator",
        "session_id",
        "session-id",
        "chatgpt-account-id",
        # OpenRouter attributes requests with these two.
        "http-referer",
        "x-title",
    }
)


def _client_headers(request: Request) -> dict[str, str]:
    out: dict[str, str] = {}
    for name, value in request.headers.items():
        if name not in _FORWARD_HEADERS and not name.startswith(_FORWARD_PREFIXES):
            continue
        # A title with an umlaut in it is not worth failing a request over, and
        # httpx sends header values as ASCII.
        if not value.isascii():
            continue
        # Two `anthropic-beta` lines are one list.
        out[name] = f"{out[name]},{value}" if name == "anthropic-beta" and name in out else value
    return out


def _query(request: Request) -> str:
    """The client's query string, without Sensei's own ``?token=``."""
    pairs = [
        (k, v)
        for k, v in parse_qsl(request.url.query, keep_blank_values=True)
        if not (k == "token" and _is_sensei_token(v))
    ]
    return "?" + urlencode(pairs) if pairs else ""


def _openai_headers(request: Request, api_key: str) -> dict[str, str]:
    return {
        **_client_headers(request),
        "authorization": f"Bearer {api_key}",
        "content-type": "application/json",
    }


# Persistent, connection-pooled clients per upstream. Reusing keep-alive
# connections avoids a fresh TCP+TLS handshake on every request — the dominant
# added latency for a proxy. Auth headers are passed per-request, so a single
# pooled client safely serves requests carrying different keys.
_clients: dict[str, httpx.AsyncClient] = {}
_LIMITS = httpx.Limits(max_keepalive_connections=20, max_connections=100, keepalive_expiry=90.0)
_TIMEOUT = httpx.Timeout(300.0, connect=10.0)


def _pooled_client(base_url: str) -> httpx.AsyncClient:
    base = base_url.rstrip("/")
    client = _clients.get(base)
    if client is None or client.is_closed:
        try:
            client = httpx.AsyncClient(base_url=base, timeout=_TIMEOUT, limits=_LIMITS, http2=True)
        except ImportError:  # `h2` not installed — pooled HTTP/1.1 keep-alive
            client = httpx.AsyncClient(base_url=base, timeout=_TIMEOUT, limits=_LIMITS)
        _clients[base] = client
    return client


async def close_clients() -> None:
    for client in _clients.values():
        try:
            await client.aclose()
        except Exception as exc:
            logger.debug("upstream client did not close cleanly: %s", exc)
    _clients.clear()


def _failed(what: str, exc: Exception) -> str:
    """What the caller learns about a failed upstream call: the kind of failure, not its text.

    The text of a transport error can name internal hosts and addresses. It goes to the log.
    """
    logger.warning("%s: %s", what, exc)
    return f"{what} ({type(exc).__name__})"


def _error(status: int, message: str, etype: str, headers: dict[str, str]) -> JSONResponse:
    return JSONResponse(
        status_code=status, headers=headers, content={"error": {"message": message, "type": etype}}
    )


# 529 is Anthropic's "overloaded". 408/409 are not retried: a timeout already
# cost the client its patience, and a conflict will conflict again.
_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504, 529})
# Upstream response headers worth handing back: request ids for support
# tickets, and rate-limit state that Claude Code and the OpenAI SDK read to
# pace themselves. Hop-by-hop and encoding headers are never forwarded.
_PASS_HEADER_PREFIXES = ("anthropic-", "openai-", "x-ratelimit-", "x-request-id", "request-id")
_PASS_HEADERS = frozenset({"retry-after", "retry-after-ms"})


def _upstream_headers(resp: httpx.Response) -> dict[str, str]:
    out = {}
    for name, value in resp.headers.items():
        low = name.lower()
        if low in _PASS_HEADERS or low.startswith(_PASS_HEADER_PREFIXES):
            out[name] = value
    return out


def _retry_delay(resp: httpx.Response | None, attempt: int) -> float:
    cap = max(0.0, settings.upstream_retry_max_wait)
    if resp is not None:
        for header, scale in (("retry-after-ms", 0.001), ("retry-after", 1.0)):
            raw = resp.headers.get(header)
            if raw:
                try:
                    return min(cap, max(0.0, float(raw) * scale))
                except ValueError:
                    break
    # Exponential backoff with full jitter: up to 0.5s, 1s, 2s … randomised so
    # a dozen agents retrying at once do not all land in the same millisecond.
    return min(cap, random.uniform(0, 0.5 * 2**attempt))  # noqa: S311 — jitter, not crypto


def _encode(payload: dict[str, Any]) -> bytes:
    """The request body, for anything a client can legally send.

    Tool output cut in the middle of an emoji leaves half a surrogate pair,
    which JavaScript agents write as a ``\\ud83d`` escape. That cannot be UTF-8,
    so it stays an escape, the way the client wrote it.
    """
    try:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except UnicodeEncodeError:
        return json.dumps(payload, separators=(",", ":")).encode("ascii")


async def _send(
    base_url: str, path: str, payload: dict[str, Any], headers: dict[str, str]
) -> tuple[httpx.Response | None, Exception | None]:
    """POST upstream with retries; the response is returned unread (streaming).

    Retries happen only here, before a single byte has reached the client, so
    a retried request is indistinguishable from a slow one.
    """
    client = _pooled_client(base_url)
    content = _encode(payload)
    attempts = 1 + max(0, settings.upstream_retries)
    last_exc: Exception | None = None
    for attempt in range(attempts):
        resp: httpx.Response | None = None
        try:
            request = client.build_request("POST", path, content=content, headers=headers)
            resp = await client.send(request, stream=True)
        except _NEVER_SENT as exc:
            last_exc = exc
            logger.warning(
                "Upstream %s%s unreachable (attempt %d): %s", base_url, path, attempt + 1, exc
            )
        except httpx.TransportError as exc:
            # A read timeout or a dropped connection after the request went
            # out: the provider may be generating — and billing — already.
            # Retrying would pay for it twice.
            logger.warning("Upstream %s%s failed after sending: %s", base_url, path, exc)
            return None, exc
        if resp is not None:
            if resp.status_code not in _RETRY_STATUSES or attempt == attempts - 1:
                return resp, None
            logger.info("Upstream %s%s answered %d, retrying", base_url, path, resp.status_code)
        if attempt < attempts - 1:
            delay = _retry_delay(resp, attempt)
            if resp is not None:
                await resp.aclose()
            await asyncio.sleep(delay)
    return None, last_exc


# Failures that happen before a single byte of the request is accepted, so a
# retry cannot double-bill.
_NEVER_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


def _fallback_target(api: str) -> tuple[str, str] | None:
    """Base URL and path for the local fallback, or None when it is off."""
    if not settings.fallback_enabled or not settings.fallback_base_url:
        return None
    base = settings.fallback_base_url.rstrip("/")
    if not base.endswith("/v1"):
        base += "/v1"
    paths = {"anthropic": "/messages", "openai": "/chat/completions", "responses": "/responses"}
    return base, paths[api]


async def _try_fallback(
    api: str, payload: dict[str, Any], headers: dict[str, str]
) -> tuple[httpx.Response | None, str]:
    target = _fallback_target(api)
    if target is None:
        return None, ""
    base, path = target
    model = settings.fallback_model or settings.ollama_model
    local_payload = {**payload, "model": model}
    # Never hand the client's provider credential, or its account and
    # organisation ids, to another server.
    keep = ("content-type", "anthropic-version", "anthropic-beta")
    local_headers = {k: v for k, v in headers.items() if k.lower() in keep}
    local_headers["authorization"] = "Bearer sensei-fallback"
    try:
        client = _pooled_client(base)
        request = client.build_request(
            "POST", path, content=_encode(local_payload), headers=local_headers
        )
        resp = await client.send(request, stream=True)
    except httpx.TransportError as exc:
        logger.warning("Local fallback %s unreachable: %s", base, exc)
        return None, ""
    if resp.status_code >= 400:
        await resp.aclose()
        logger.warning("Local fallback %s answered %d", base, resp.status_code)
        return None, ""
    logger.warning("Provider unavailable — answered by local fallback %s (%s)", base, model)
    return resp, model


def _observe(prepared: pipeline.Prepared | None, usage: Usage) -> None:
    """Tell the live zone what the provider cached, for next turn's boundary.

    Only Anthropic reports cache *writes*. OpenAI caches automatically and says
    so only on a read, so a zero there means "not reported", not "not cached".
    """
    if prepared is None or not prepared.key or not usage.known:
        return
    if prepared.api != "anthropic" and not usage.cache_read:
        return
    live_zone.observe_usage(prepared.key, usage.cache_read, usage.cache_write, True)


def _sensei_block(savings: dict[str, Any], prepared: pipeline.Prepared | None) -> dict[str, Any]:
    block = dict(savings)
    if prepared is not None:
        block["live_zone"] = prepared.cause
        for key in ("tool_tokens_saved", "dedup_tokens_saved", "stale_reads", "tools_deferred"):
            if prepared.info.get(key):
                block[key] = prepared.info[key]
    return block


async def _forward(
    *,
    base_url: str,
    path: str,
    payload: dict[str, Any],
    up_headers: dict[str, str],
    savings: dict[str, Any],
    stream: bool,
    api: str = "openai",
    meta: dict[str, Any] | None = None,
    redactions: int = 0,
    tool: str = "",
    shaped: int = -1,
    record: bool = True,
    fallback: bool = True,
    prepared: pipeline.Prepared | None = None,
    extra_headers: dict[str, str] | None = None,
    cache_key: str | None = None,
) -> Any:
    headers = _savings_headers(savings)
    if extra_headers:
        headers.update(extra_headers)
    if redactions:
        headers["X-Sensei-Redactions"] = str(redactions)
    if shaped >= 0:
        # Visible to the caller so a holdout assignment can be correlated with
        # what came back, without having to read the ledger.
        headers["X-Sensei-Output-Shaped"] = "true" if shaped else "false"
    if prepared is not None and prepared.cause != "off":
        headers["X-Sensei-Live-Zone"] = prepared.cause

    tracker = get_savings_tracker()
    row_id = None
    if record:
        row_id = tracker.record(
            savings,
            tool=tool,
            provider=str((meta or {}).get("provider") or (meta or {}).get("api") or ""),
            model=str((meta or {}).get("model") or ""),
            shaped=shaped,
            cache_event=prepared.cause if prepared is not None else "",
        )
        if settings.gateway_tool_budgets.strip():
            extras.budget_meter.add(tool or "unknown", int(savings.get("prompt_tokens_after") or 0))
        if meta is not None:
            from sensei.audit import get_audit_log

            if redactions:
                meta = {**meta, "redactions": redactions}
            get_audit_log().record("gateway.request", **meta)

    resp, exc = await _send(base_url, path, payload, up_headers)
    from_fallback = False

    # Only a full request can be answered by another model. A count or a
    # compaction sent to a local /responses would come back as a normal reply
    # where the client expects something else entirely.
    if fallback and (resp is None or resp.status_code in _RETRY_STATUSES):
        fallback_resp, model = await _try_fallback(api, payload, up_headers)
        if fallback_resp is not None:
            if resp is not None:
                await resp.aclose()
            resp = fallback_resp
            from_fallback = True
            headers["X-Sensei-Fallback"] = model

    if resp is None:
        return _error(502, _failed("Upstream request failed", exc), "upstream_error", headers)

    headers.update(_upstream_headers(resp))
    content_type = resp.headers.get("content-type", "")

    # Errors go back as errors, with the provider's own status and body. A
    # streaming request that hit a 429 used to come back as `200 OK` with
    # `text/event-stream` and a JSON error inside, which clients parse as a
    # stream that ended early — the rate limit was invisible.
    if resp.status_code >= 400:
        try:
            body = await resp.aread()
        except httpx.HTTPError as err:
            return _error(
                502, _failed("Upstream response broke off", err), "upstream_error", headers
            )
        finally:
            await resp.aclose()
        return Response(
            content=body,
            status_code=resp.status_code,
            media_type=content_type or "application/json",
            headers=headers,
        )

    retriever: Retriever | None = None
    if (
        prepared is not None
        and prepared.inject
        and settings.gateway_retrieve_intercept
        and not from_fallback
    ):
        # Another request, so not under the key that says "the same request".
        more_headers = {k: v for k, v in up_headers.items() if k != "idempotency-key"}

        async def send_more(next_payload: dict[str, Any]) -> httpx.Response | None:
            more, _ = await _send(base_url, path, next_payload, more_headers)
            return more

        retriever = Retriever(
            api,
            payload,
            send_more,
            policy=_hidden_policy,
            scope=prepared.scope,
            prefix=prepared.prefix,
        )

    if stream and "event-stream" in content_type:
        return StreamingResponse(
            _relay(resp, retriever, prepared, row_id),
            status_code=resp.status_code,
            media_type=content_type,
            headers=headers,
        )

    try:
        raw = await resp.aread()
    except httpx.HTTPError as err:
        return _error(502, _failed("Upstream response broke off", err), "upstream_error", headers)
    finally:
        await resp.aclose()
    if content_type.startswith("application/json"):
        try:
            data = resp.json()
        except ValueError:
            data = None
        if isinstance(data, dict):
            usage = from_response(data)
            if retriever is not None:
                data = await retriever.complete(data)
                usage = retriever.usage
                if retriever.rounds:
                    headers["X-Sensei-Retrieve-Rounds"] = str(retriever.rounds)
            if cache_key is not None and resp.status_code == 200:
                extras.response_cache.put(cache_key, data)
            if record:
                block = _sensei_block(savings, prepared)
                if retriever is not None and retriever.rounds:
                    block["retrieve"] = {
                        "rounds": retriever.rounds,
                        "billed_prompt_tokens_all_rounds": usage.prompt,
                        "billed_output_tokens_all_rounds": usage.output,
                    }
                data["sensei"] = block
                tracker.ledger.set_usage(row_id, usage)
                if retriever is not None:
                    tracker.ledger.set_retrieve_rounds(row_id, retriever.rounds)
            _observe(prepared, usage)
            return JSONResponse(status_code=resp.status_code, content=data, headers=headers)
    return Response(
        content=raw, status_code=resp.status_code, media_type=content_type or None, headers=headers
    )


class UpstreamBrokeOffError(RuntimeError):
    """The provider's stream ended early. Raised to end the client's the same way."""


async def _relay(
    upstream: httpx.Response,
    retriever: Retriever | None,
    prepared: pipeline.Prepared | None,
    row_id: int | None,
):
    """The response stream, byte for byte — or spliced, when retrieve is on."""
    ledger = get_savings_tracker().ledger
    if retriever is not None and settings.gateway_retrieve_in_streams:
        try:
            async for chunk in retriever.stream(upstream):
                yield chunk
            if retriever.broken is not None:
                raise UpstreamBrokeOffError(str(retriever.broken))
        finally:
            usage = retriever.usage_so_far()
            ledger.set_usage(row_id, usage)
            ledger.set_retrieve_rounds(row_id, retriever.rounds)
            _observe(prepared, usage)
            # A client that hangs up mid-splice must not leave a follow-up
            # request's connection open.
            await retriever.aclose()
            with anyio.CancelScope(shield=True):
                await upstream.aclose()
        return

    sniffer = UsageSniffer()
    try:
        async for chunk in upstream.aiter_bytes():
            sniffer.feed(chunk)
            yield chunk
    except httpx.HTTPError as err:
        # Headers are already sent. Ending the response normally would hand the
        # client half an answer that looks complete; breaking the connection is
        # what it would have seen without Sensei, and what makes it retry.
        logger.warning("Upstream stream broke off: %s", err)
        raise UpstreamBrokeOffError(str(err)) from err
    finally:
        # Usage first: a client that hangs up (Esc in Claude Code) cancels this
        # generator, and anything after an await in a cancelled `finally`
        # never runs.
        usage = sniffer.close()
        ledger.set_usage(row_id, usage)
        _observe(prepared, usage)
        with anyio.CancelScope(shield=True):
            await upstream.aclose()


def _hidden_policy(payload: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    """Redaction and the block-list for a follow-up the gateway sends itself."""
    payload, _, reason = _apply_policy(payload)
    return payload, reason


def _apply_policy(payload: dict[str, Any]) -> tuple[dict[str, Any], int, str | None]:
    """Redaction, then the block-list. Returns (payload, redactions, reason)."""
    redactions = 0
    if settings.redaction_enabled:
        payload, counts = redact_payload(payload)
        redactions = sum(counts.values())
    return payload, redactions, check_policy(payload)


def _not_json(constant: str) -> Any:
    """NaN and Infinity: Python parses them, no provider accepts them."""
    raise ValueError(f"{constant} is not JSON")


async def _json_body(request: Request) -> dict[str, Any] | JSONResponse:
    try:
        body = json.loads(await request.body(), parse_constant=_not_json)
    except (ValueError, RecursionError):
        return _error(400, "Invalid JSON body", "invalid_request_error", {})
    if not isinstance(body, dict):
        return _error(400, "Request body must be a JSON object", "invalid_request_error", {})
    return body


# ─── OpenAI-compatible endpoints ─────────────────────────────────────────────


@router.get("/v1/models")
async def list_models_openai(request: Request) -> Any:
    """The provider's model list, or Sensei's own when nobody can ask for it."""
    if _has_own_key(request):
        resp = await _passthrough("models", request)
        if resp.status_code < 400:
            return resp
    provider = APIModelProvider()
    model_id = provider.model or settings.ollama_model
    return {
        "object": "list",
        "data": [
            {
                "id": model_id,
                "object": "model",
                "created": int(time.time()),
                "owned_by": f"sensei:{provider.provider_name}",
            }
        ],
    }


def _openai_auth(request: Request, provider: APIModelProvider) -> str | None:
    return _incoming_bearer(request) or provider.api_key or None


def _no_key(provider: APIModelProvider, savings: dict[str, Any]) -> JSONResponse:
    return _error(
        502,
        f"No API key. Send Authorization: Bearer <key> or set "
        f"SENSEI_{provider.provider_name.upper()}_API_KEY.",
        "upstream_not_configured",
        _savings_headers(savings),
    )


def _over_budget(tool: str, api: str) -> JSONResponse | None:
    """A 429 when this tool has used up its configured budget."""
    if not settings.gateway_tool_budgets.strip():
        return None
    over = extras.budget_meter.check(tool or "unknown")
    if over is None and settings.savings_persist:
        # The in-memory meter starts empty after a restart; the ledger does not.
        limits = extras.budgets()
        limit = limits.get((tool or "unknown").lower(), limits.get("*"))
        if limit is not None:
            since = time.time() - settings.gateway_tool_budget_window_hours * 3600
            used = get_savings_tracker().ledger.tool_tokens_since(tool or "unknown", since)
            if used >= limit:
                extras.budget_meter.add(tool or "unknown", used - extras.budget_meter.used(tool))
                over = extras.budget_meter.check(tool or "unknown")
    if over is None:
        return None
    error = {"type": "rate_limit_error", "message": over["message"]}
    content: dict[str, Any] = {"error": {**error, "sensei_budget": over}}
    if api == "anthropic":
        content = {"type": "error", **content}
    return JSONResponse(
        status_code=429,
        content=content,
        headers={"X-Sensei-Budget-Exceeded": over["tool"], "Retry-After": "3600"},
    )


def _route(api: str, payload: dict[str, Any], extra: dict[str, str]) -> None:
    target = extras.route_model(api, payload)
    if target:
        extra["X-Sensei-Routed-From"] = str(payload.get("model") or "")
        payload["model"] = target


def _cached_response(
    api: str, path: str, payload: dict[str, Any], auth: str, savings: dict[str, Any]
) -> tuple[str | None, JSONResponse | None]:
    """(cache key, cached response) for the opt-in exact response cache."""
    if not extras.cacheable(payload):
        return None, None
    key = extras.response_cache.key(api, path, payload, auth)
    hit = extras.response_cache.get(key)
    if hit is None:
        return key, None
    headers = {**_savings_headers(savings), "X-Sensei-Cache": "hit"}
    return key, JSONResponse(status_code=200, content=hit, headers=headers)


@router.post("/v1/chat/completions")
async def chat_completions(request: Request) -> Any:
    """OpenAI-compatible chat completions with transparent prompt compression."""
    body = await _json_body(request)
    if isinstance(body, JSONResponse):
        return body

    messages = body.get("messages")
    if not isinstance(messages, list):
        return _error(400, "'messages' must be a list", "invalid_request_error", {})
    tool = _client_name(request)
    if refused := _over_budget(tool, "openai"):
        return refused

    prepared = await _prepare("openai", body, credential=_incoming_bearer(request) or "")
    savings = prepared.savings

    provider = APIModelProvider()
    api_key = _openai_auth(request, provider)
    if not api_key:
        return _no_key(provider, savings)

    payload = prepared.payload
    if not payload.get("model"):
        payload["model"] = provider.model
    extra: dict[str, str] = {}
    _route("openai", payload, extra)

    payload, red_total, reason = _apply_policy(payload)
    if reason:
        return _error(403, reason, "blocked_by_policy", _savings_headers(savings))

    cache_key, cached = _cached_response("openai", "/chat/completions", payload, api_key, savings)
    if cached is not None:
        return cached

    return await _forward(
        base_url=provider.base_url,
        path="/chat/completions" + _query(request),
        payload=payload,
        up_headers=_openai_headers(request, api_key),
        savings=savings,
        stream=bool(payload.get("stream")),
        api="openai",
        redactions=red_total,
        tool=tool,
        shaped=prepared.shaped,
        prepared=prepared,
        extra_headers=extra,
        cache_key=cache_key,
        meta={
            "api": "openai",
            "provider": provider.provider_name,
            "model": payload.get("model"),
            "tokens_saved": savings.get("tokens_saved", 0),
        },
    )


@router.post("/v1/responses")
async def responses(request: Request) -> Any:
    """OpenAI Responses API with transparent prompt compression.

    This is the API Codex speaks — its config accepts only
    ``wire_api = "responses"`` — and the one OpenAI requires for tool calling
    on its current models. Requests are compressed and forwarded to the
    configured provider's ``/responses``; Ollama, llama.cpp, LM Studio and vLLM
    serve it locally too.
    """
    body = await _json_body(request)
    if isinstance(body, JSONResponse):
        return body
    if "input" not in body:
        return _error(400, "'input' is required", "invalid_request_error", {})
    tool = _client_name(request)
    if refused := _over_budget(tool, "responses"):
        return refused

    if isinstance(body.get("input"), list):
        prepared: pipeline.Prepared | None = await _prepare(
            "responses",
            body,
            credential=_incoming_bearer(request) or "",
        )
        payload, savings = prepared.payload, prepared.savings
    else:
        prepared = None
        payload, savings = compress_responses_request(body)

    provider = APIModelProvider()
    api_key = _openai_auth(request, provider)
    if not api_key:
        return _no_key(provider, savings)
    if not payload.get("model"):
        payload["model"] = provider.model
    extra: dict[str, str] = {}
    _route("responses", payload, extra)

    payload, red_total, reason = _apply_policy(payload)
    if reason:
        return _error(403, reason, "blocked_by_policy", _savings_headers(savings))

    cache_key, cached = _cached_response("responses", "/responses", payload, api_key, savings)
    if cached is not None:
        return cached

    return await _forward(
        base_url=provider.base_url,
        path="/responses" + _query(request),
        payload=payload,
        up_headers=_openai_headers(request, api_key),
        savings=savings,
        stream=bool(payload.get("stream")),
        api="responses",
        redactions=red_total,
        tool=tool,
        shaped=prepared.shaped if prepared is not None else -1,
        prepared=prepared,
        extra_headers=extra,
        cache_key=cache_key,
        meta={
            "api": "responses",
            "provider": provider.provider_name,
            "model": payload.get("model"),
            "tokens_saved": savings.get("tokens_saved", 0),
        },
    )


# The caller's path segment never reaches a log line or the upstream URL:
# it selects one of these fixed strings or gets a 404.
_RESPONSES_ACTIONS = {"compact": "compact", "input_tokens": "input_tokens"}


@router.post("/v1/responses/{action}")
async def responses_action(action: str, request: Request) -> Any:
    """``/responses/compact`` and ``/responses/input_tokens``.

    Codex calls ``compact`` with the whole conversation when its context fills
    up; the input is compressed exactly as for ``/responses``, so a token count
    taken here matches what a real turn would send. Neither call is a turn, so
    neither is remembered by the live zone.
    """
    endpoint = _RESPONSES_ACTIONS.get(action)
    if endpoint is None:
        return _error(404, "Unknown /v1/responses endpoint", "not_found", {})
    body = await _json_body(request)
    if isinstance(body, JSONResponse):
        return body
    provider = APIModelProvider()
    if isinstance(body.get("input"), list):
        prepared = await _prepare(
            "responses",
            body,
            commit=False,
            shape=False,
            credential=_incoming_bearer(request) or "",
        )
        payload, savings = prepared.payload, prepared.savings
    else:
        payload, savings = compress_responses_request(body)
    api_key = _openai_auth(request, provider)
    if not api_key:
        return _no_key(provider, savings)
    # `compact` sends the whole conversation: it gets the same redaction and
    # block-list as a turn, or it would be the way around both.
    payload, red_total, reason = _apply_policy(payload)
    if reason:
        return _error(403, reason, "blocked_by_policy", _savings_headers(savings))
    return await _forward(
        base_url=provider.base_url,
        path=f"/responses/{endpoint}{_query(request)}",
        payload=payload,
        up_headers=_openai_headers(request, api_key),
        savings=savings,
        stream=False,
        api="responses",
        tool=_client_name(request),
        record=endpoint == "compact",
        fallback=False,
        redactions=red_total,
        meta={"api": "responses", "provider": provider.provider_name, "model": body.get("model")},
    )


# ─── Anthropic-compatible endpoints (Claude Code) ────────────────────────────


def _anthropic_headers(request: Request) -> dict[str, str] | None:
    """Forward the client's auth verbatim so both API-key and OAuth (Claude
    subscription) modes work; fall back to a server-configured key."""
    up_headers = {
        **_client_headers(request),
        "anthropic-version": request.headers.get("anthropic-version", _ANTHROPIC_VERSION),
        "content-type": "application/json",
    }
    has_auth = False
    if (xk := request.headers.get("x-api-key")) and not _is_sensei_token(xk):
        up_headers["x-api-key"] = xk
        has_auth = True
    if (auth := request.headers.get("authorization")) and not _is_sensei_token(_bearer(auth)):
        up_headers["authorization"] = auth
        has_auth = True
    if not has_auth and settings.anthropic_api_key:
        up_headers["x-api-key"] = settings.anthropic_api_key
        has_auth = True
    return up_headers if has_auth else None


def _anthropic_no_key(savings: dict[str, Any]) -> JSONResponse:
    return _error(
        502,
        "No API key. Send x-api-key: <key> or set SENSEI_ANTHROPIC_API_KEY.",
        "upstream_not_configured",
        _savings_headers(savings),
    )


def _anthropic_credential(request: Request) -> str:
    key = request.headers.get("x-api-key") or ""
    if key and not _is_sensei_token(key):
        return key
    auth = request.headers.get("authorization") or ""
    return "" if _is_sensei_token(_bearer(auth)) else auth


def _first_party_anthropic() -> bool:
    """Tool search is a first-party feature; a proxy or a cloud host may not have it."""
    host = urlsplit(settings.anthropic_api_base_url).hostname or ""
    return host.lower() == "api.anthropic.com"


@router.post("/v1/messages")
async def messages_anthropic(request: Request) -> Any:
    """Anthropic Messages API with transparent prompt compression."""
    body = await _json_body(request)
    if isinstance(body, JSONResponse):
        return body

    messages = body.get("messages")
    if not isinstance(messages, list):
        return _error(400, "'messages' must be a list", "invalid_request_error", {})
    tool = _client_name(request)
    if refused := _over_budget(tool, "anthropic"):
        return refused

    up_headers = _anthropic_headers(request)
    # A Claude subscription token: its tools and cache markers go upstream
    # exactly as Claude Code sent them.
    oauth = up_headers is not None and pipeline.is_oauth(up_headers)
    prepared = await _prepare(
        "anthropic",
        body,
        oauth=oauth,
        first_party=_first_party_anthropic(),
        credential=_anthropic_credential(request),
    )
    savings = prepared.savings
    if up_headers is None:
        return _anthropic_no_key(savings)

    payload = prepared.payload
    extra: dict[str, str] = {}
    _route("anthropic", payload, extra)

    payload, red_total, reason = _apply_policy(payload)
    if reason:
        return _error(403, reason, "blocked_by_policy", _savings_headers(savings))

    auth = up_headers.get("x-api-key") or up_headers.get("authorization") or ""
    cache_key, cached = _cached_response("anthropic", "/messages", payload, auth, savings)
    if cached is not None:
        return cached

    return await _forward(
        base_url=settings.anthropic_api_base_url,
        path="/messages" + _query(request),
        payload=payload,
        up_headers=up_headers,
        savings=savings,
        stream=bool(payload.get("stream")),
        api="anthropic",
        redactions=red_total,
        tool=tool,
        shaped=prepared.shaped,
        prepared=prepared,
        extra_headers=extra,
        cache_key=cache_key,
        meta={
            "api": "anthropic",
            "provider": "anthropic",
            "model": payload.get("model"),
            "tokens_saved": savings.get("tokens_saved", 0),
        },
    )


@router.post("/v1/messages/count_tokens")
async def count_tokens_anthropic(request: Request) -> Any:
    """Token counting, over the request as Sensei would actually send it.

    Claude Code calls this to decide when to compact. Without this route it got
    a 404 through the gateway; an uncompressed passthrough would count a prompt
    bigger than the one really sent, and compact too early.

    A dry run of the same pipeline: the live zone is read, never written, and
    tool search is left out because the counting endpoint rejects server tools.
    """
    body = await _json_body(request)
    if isinstance(body, JSONResponse):
        return body
    messages = body.get("messages")
    if not isinstance(messages, list):
        return _error(400, "'messages' must be a list", "invalid_request_error", {})
    up_headers = _anthropic_headers(request)
    oauth = up_headers is not None and pipeline.is_oauth(up_headers)
    prepared = await _prepare(
        "anthropic",
        body,
        oauth=oauth,
        first_party=False,
        commit=False,
        shape=False,
        credential=_anthropic_credential(request),
    )
    savings = prepared.savings
    if up_headers is None:
        return _anthropic_no_key(savings)
    payload, _, reason = _apply_policy(prepared.payload)
    if reason:
        return _error(403, reason, "blocked_by_policy", _savings_headers(savings))
    return await _forward(
        base_url=settings.anthropic_api_base_url,
        path="/messages/count_tokens" + _query(request),
        payload=payload,
        up_headers=up_headers,
        savings=savings,
        stream=False,
        api="anthropic",
        record=False,
        fallback=False,
    )


# ─── Everything else under /v1 ───────────────────────────────────────────────

# First path segments worth relaying. A tool pointed at Sensei as its base URL
# uses more than the chat endpoints, and a 404 on embeddings or token batches
# meant it could not be pointed here at all.
_RELAYED = frozenset(
    {
        "assistants",
        "audio",
        "batches",
        "chat",
        "complete",
        "completions",
        "conversations",
        "embeddings",
        "files",
        "fine_tuning",
        "images",
        "messages",
        "models",
        "moderations",
        "rerank",
        "responses",
        "threads",
        "uploads",
        "vector_stores",
    }
)
_RELAY_PATH = re.compile(r"[A-Za-z0-9_][\w.:@-]*(?:/[A-Za-z0-9_][\w.:@-]*)*", re.ASCII)
_RELAY_MAX_BODY = 512 * 1024 * 1024


def _own_api_key(request: Request) -> str:
    key = request.headers.get("x-api-key") or ""
    return "" if _is_sensei_token(key) else key


def _has_own_key(request: Request) -> bool:
    return bool(_incoming_bearer(request) or _own_api_key(request))


def _speaks_anthropic(path: str, request: Request) -> bool:
    if path.split("/", 1)[0] in ("messages", "complete"):
        return True
    keys = (_own_api_key(request), _incoming_bearer(request) or "")
    return "anthropic-version" in request.headers or any(k.startswith("sk-ant-") for k in keys)


def _models_in(obj: Any) -> set[str]:
    """Every ``model`` in a body: a batch names one per request in it."""
    found: set[str] = set()
    stack = [obj]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            if isinstance(item.get("model"), str):
                found.add(item["model"])
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return found


async def _passthrough(path: str, request: Request) -> Response:
    """Relay a request Sensei has nothing to add to, with the caller's own key.

    Only the caller's: the key configured in Sensei is for the endpoints Sensei
    understands, not for deleting somebody's files. Redaction and the block-list
    apply to what can be read; what cannot be (an upload) is refused while
    either is on, or this would be the way around them.
    """
    if not _has_own_key(request):
        return _error(
            401,
            "This endpoint is relayed with your own provider key; send Authorization or x-api-key.",
            "authentication_error",
            {},
        )
    headers: dict[str, str] | None
    tool = _client_name(request)
    if _speaks_anthropic(path, request):
        api, base_url = "anthropic", settings.anthropic_api_base_url
        headers = _anthropic_headers(request) or {}
    else:
        api, base_url = "openai", APIModelProvider().base_url
        bearer = _incoming_bearer(request)
        if bearer is None:
            return _error(
                401,
                "This endpoint needs Authorization: Bearer <key>.",
                "authentication_error",
                {},
            )
        headers = _openai_headers(request, bearer)
    headers.pop("content-type", None)
    if request.method == "POST" and (refused := _over_budget(tool, api)):
        return refused
    content_type = request.headers.get("content-type", "")
    content = await request.body()
    if len(content) > _RELAY_MAX_BODY:
        return _error(413, "Request body too large to relay", "invalid_request_error", {})
    if content:
        if content_type:
            headers["content-type"] = content_type
        if settings.redaction_enabled or settings.blocked_patterns or settings.blocked_models:
            try:
                body = json.loads(content, parse_constant=_not_json)
            except (ValueError, RecursionError):
                body = None
            if not isinstance(body, dict):
                return _error(
                    403,
                    "Redaction or a block-list is on, and this body cannot be checked.",
                    "blocked_by_policy",
                    {},
                )
            body, _, reason = _apply_policy(body)
            for model in sorted(_models_in(body)):
                reason = reason or check_policy({"model": model})
            if reason:
                return _error(403, reason, "blocked_by_policy", {})
            content = _encode(body)
    from sensei.audit import get_audit_log

    get_audit_log().record(
        "gateway.relay", api=api, method=request.method, endpoint=path.split("/", 1)[0], tool=tool
    )

    client = _pooled_client(base_url)
    upstream_request = client.build_request(
        request.method, f"/{path}{_query(request)}", content=content or None, headers=headers
    )
    try:
        resp = await client.send(upstream_request, stream=True)
    except httpx.TransportError as exc:
        logger.warning("Relay to %s failed", base_url)
        return _error(502, _failed("Upstream request failed", exc), "upstream_error", {})
    media_type = resp.headers.get("content-type")
    if resp.status_code >= 400:
        # Read here rather than streamed: whoever called may throw this answer
        # away, and a response nobody reads keeps its connection for good.
        try:
            failed = await resp.aread()
        except httpx.HTTPError as err:
            return _error(502, _failed("Upstream response broke off", err), "upstream_error", {})
        finally:
            await resp.aclose()
        return Response(
            content=failed,
            status_code=resp.status_code,
            media_type=media_type,
            headers=_upstream_headers(resp),
        )

    async def relay():
        try:
            async for chunk in resp.aiter_bytes():
                yield chunk
        except httpx.HTTPError as err:
            raise UpstreamBrokeOffError(str(err)) from err
        finally:
            with anyio.CancelScope(shield=True):
                await resp.aclose()

    return StreamingResponse(
        relay(),
        status_code=resp.status_code,
        media_type=media_type,
        headers=_upstream_headers(resp),
    )


# Registered last, so every endpoint above wins.
@router.api_route(
    "/v1/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    include_in_schema=False,
)
async def relay_other(path: str, request: Request) -> Any:
    """Endpoints Sensei does not compress, relayed as they are."""
    if path.endswith("/") and not path.endswith("//"):
        # What the framework would have done if this route did not match first.
        return RedirectResponse(str(request.url.replace(path=request.url.path[:-1])), 307)
    if path.split("/", 1)[0] not in _RELAYED or not _RELAY_PATH.fullmatch(path):
        return _error(404, "Unknown /v1 endpoint", "not_found", {})
    return await _passthrough(path, request)


# ─── What the cache-aware gateway is doing ───────────────────────────────────


@router.get("/api/gateway/stats")
async def gateway_stats() -> dict[str, Any]:
    """Live-zone outcomes, why caches missed, and the opt-in features' state.

    ``live_zone`` is this process; ``ledger`` is every recorded request, with
    what the provider billed per outcome — the place to look when the cache hit
    rate is lower than it should be.
    """
    return {
        "live_zone": live_zone.stats(),
        "ledger": get_savings_tracker().ledger.cache_events(),
        "retrieve_tool": settings.gateway_retrieve_tool,
        "tool_schema_compaction": settings.gateway_tool_schema_compaction,
        "tool_search": settings.gateway_tool_search,
        "dedup": settings.gateway_dedup,
        "response_cache": extras.response_cache.stats(),
        "model_router": bool(settings.gateway_model_router.strip()),
        "tool_budgets": extras.budgets(),
    }
