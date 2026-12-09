"""Compiler and linter diagnostics printed as blocks: rustc, clippy, ruff.

    F401 [*] `os` imported but unused
     --> app/a.py:1:8
      |
    1 | import os
      |        ^^
    help: Remove unused import: `os`

Forty of those say one thing forty times, and most of the text is source code
around the spot, which is in the file at the location given. The first block of
each kind stays as it is. A later one becomes its own header line and its own
location, byte for byte, in the place where the block was::

    F401 [*] `sys` imported but unused --> app/a.py:2:8

Anything else the block says and the first one of its kind did not say stays
too: a caret label (``expected `u32`, found `&str```), a note, a help text, a
second location, suggested code. "The same" means the same after the names in
the header are swapped, so ``Remove unused import: `sys``` counts as said. What
goes is the source excerpt and the frame around it, under one marker.

The text between the blocks is never touched.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from sensei.compression.markers import Context, plural

# `warning: x`, `error[E0308]: x`, `F401 [*] x`, `unused-import: [*] x`.
_HEADER = re.compile(
    r"^(?:(?:warning|error)(?:\[[\w:-]+\])?: |[A-Z]{1,5}\d{2,5} |[a-z][a-z-]+: )\S"
)
_ARROW = re.compile(r"^ *--> (\S.*:\d+)$")
# The numbered side of a block: `12 | code`, `12 - code`, ruff's `   - code`.
_SOURCE = re.compile(r"^ *\d+ +[|-]|^ *\d+$|^ +- ")
_ADDED = re.compile(r"^ *\d+ +\+ ")
_GUTTER = re.compile(r"^ *\|")
_PLUS_ROW = re.compile(r"^ *\|[ +~]*$")
_UNDERLINE = " |/\\_^-~+"
_QUOTED = re.compile(r"`([^`]+)`")
_NUMBER = re.compile(r"\d+")

MIN_BLOCKS = 3
MIN_SHARE = 0.5
# Blocks of one kind that stay whole.
KEEP = 1
# Names taken from one header. More than a few is not a compiler talking, and each
# is looked for in every quoted word of the block.
MAX_NAMES = 8


@dataclass
class _Block:
    start: int
    end: int  # exclusive, without the blank line that ends it
    where: str
    names: list[str] = field(default_factory=list)


def _blocks(lines: list[str]) -> list[_Block]:
    out: list[_Block] = []
    i = 0
    n = len(lines)
    while i + 1 < n:
        m = _ARROW.match(lines[i + 1])
        if m is None or not _HEADER.match(lines[i]):
            i += 1
            continue
        j = i + 2
        while j < n and lines[j].strip():
            # `note: defined here` with its own arrow belongs to this block.
            if (
                j + 1 < n
                and _ARROW.match(lines[j + 1])
                and _HEADER.match(lines[j])
                and not lines[j].startswith(("note: ", "help: "))
            ):
                break
            j += 1
        out.append(
            _Block(i, j, m.group(1), list(dict.fromkeys(_QUOTED.findall(lines[i])))[:MAX_NAMES])
        )
        i = j
    return out


def detect(text: str) -> bool:
    """Mostly diagnostic blocks, and at least three of them."""
    if text.count("--> ") < MIN_BLOCKS:
        return False
    lines = text.split("\n")
    blocks = _blocks(lines)
    if len(blocks) < MIN_BLOCKS:
        return False
    inside = sum(len(ln) for b in blocks for ln in lines[b.start : b.end])
    return inside >= MIN_SHARE * sum(len(ln) for ln in lines)


def _facts(lines: list[str], block: _Block) -> list[str]:
    """What a block says beyond its header, location and source excerpt."""
    out: list[str] = []
    for k in range(block.start + 2, block.end):
        line = lines[k]
        if _ADDED.match(line):
            out.append(line.strip())
            continue
        if _SOURCE.match(line):
            # `12 |     x.to_string()` above a row of plus signs is suggested code.
            below = lines[k + 1] if k + 1 < block.end else ""
            if _PLUS_ROW.match(below) and ("+" in below or "~" in below):
                out.append(line.strip())
            continue
        rest = line.lstrip(_UNDERLINE) if _GUTTER.match(line) else line.strip()
        if rest and rest != "...":
            out.append(rest)
    return out


def _template(fact: str, names: list[str]) -> str:
    """The fact with the header's names taken out, inside backticks only."""
    # Longest first, so that `foo` is not taken out of `foo_bar`; numbered by
    # place in the header, so that two names cannot trade places.
    order = sorted(range(len(names)), key=lambda k: -len(names[k]))

    def swap(m: re.Match[str]) -> str:
        for k in order:
            if names[k] in m.group(1):
                return f"`{m.group(1).replace(names[k], f'{chr(0)}{k}')}`"
        return m.group(0)

    return _QUOTED.sub(swap, fact)


class DiagnosticsCompressor:
    def compress(self, text: str, ctx: Context | None = None) -> str:
        ctx = ctx or Context()
        lines = text.split("\n")
        seen: dict[str, int] = {}
        said: dict[str, set[str]] = {}
        out: list[str] = []
        at = 0
        folded = 0
        last = -1  # index in `out` of the last folded line
        previous: str | None = None  # header of the line above, if a location can join it

        for block in _blocks(lines):
            header = lines[block.start]
            kind = _NUMBER.sub("#", _QUOTED.sub("`#`", header))
            seen[kind] = seen.get(kind, 0) + 1
            known = said.setdefault(kind, set())
            facts = [(f, _template(f, block.names)) for f in _facts(lines, block)]
            between = lines[at : block.start]
            out.extend(between)
            at = block.start
            if seen[kind] <= KEEP:
                known.update(t for _, t in facts)
                if folded and not between:
                    out.append("")
                continue
            new = list(dict.fromkeys(f for f, t in facts if t not in known))
            if not between and previous == header and not new:
                out[-1] += f", {block.where}"
            else:
                out.append(f"{header} --> {block.where}")
                out.extend(f"  {f}" for f in new)
            previous = None if new else header
            folded += 1
            at = block.end
            # The blank line that ended the block goes with it when another
            # folded one follows; otherwise it still separates what comes next.
            if at + 1 < len(lines) and not lines[at].strip():
                at += 1
            last = len(out)

        if not folded:
            return text
        what = f"source excerpts of {plural(folded, 'diagnostic')} above omitted"
        out.insert(last, ctx.mark(what, folded))
        if at < len(lines) and lines[at].strip():
            out.insert(last + 1, "")
        out.extend(lines[at:])
        return "\n".join(out)
