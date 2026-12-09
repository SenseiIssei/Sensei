"""Compressors, one per kind of text, and the router that picks between them.

The names below are looked up on first use. `sensei mcp` idles next to an editor
all day and needs none of the compressors until a tool is called; importing them
here made every import of any one module in this package load all of them.
"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sensei.compression.cachealign import CacheAligner
    from sensei.compression.ccr import CCRStore
    from sensei.compression.codecomp import CodeCompressor
    from sensei.compression.logcomp import LogCompressor
    from sensei.compression.router import CompressionResult, ContentRouter, ContentType
    from sensei.compression.smartcrusher import SmartCrusher
    from sensei.compression.textcomp import TextCompressor

__all__ = [
    "CCRStore",
    "CacheAligner",
    "CodeCompressor",
    "CompressionResult",
    "ContentRouter",
    "ContentType",
    "LogCompressor",
    "SmartCrusher",
    "TextCompressor",
]

_HOME = {
    "CCRStore": "ccr",
    "CacheAligner": "cachealign",
    "CodeCompressor": "codecomp",
    "CompressionResult": "router",
    "ContentRouter": "router",
    "ContentType": "router",
    "LogCompressor": "logcomp",
    "SmartCrusher": "smartcrusher",
    "TextCompressor": "textcomp",
}


def __getattr__(name: str) -> Any:
    module = _HOME.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(f"{__name__}.{module}"), name)
    globals()[name] = value
    return value
