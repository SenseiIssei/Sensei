"""Repeated compiler and linter diagnostics: one full block per kind, then one line each.

The contract: every location and every message of its own is still there, what
is not a diagnostic is untouched, and the original comes back byte for byte.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

import pytest

from sensei.compression import diagcomp
from sensei.compression.ccr import CCRStore
from sensei.compression.diagcomp import DiagnosticsCompressor
from sensei.compression.markers import Context
from sensei.compression.router import ContentRouter, ContentType

MODULES = ["os", "sys", "json", "shutil", "socket", "random"]


def _ruff_unused(name: str, path: str, line: int) -> str:
    return (
        f"F401 [*] `{name}` imported but unused\n"
        f" --> {path}:{line}:8\n"
        "  |\n"
        f"{line} | import {name}\n"
        f"  |        {'^' * len(name)}\n"
        "  |\n"
        f"help: Remove unused import: `{name}`\n"
        "  |\n"
        f"  - import {name}\n"
        "  |\n"
    )


RUFF = "\n".join(
    [_ruff_unused(m, f"app/mod_{f}.py", i + 1) for f in range(7) for i, m in enumerate(MODULES)]
    + ["Found 42 errors.", "[*] 42 fixable with the `--fix` option.", ""]
)


def _mismatch(want: str, got: str, line: int) -> str:
    return (
        "error[E0308]: mismatched types\n"
        f"  --> src/main.rs:{line}:18\n"
        "   |\n"
        f"{line} |     let v: {want} = make();\n"
        f"   |            ---   ^^^^^^ expected `{want}`, found `{got}`\n"
        "   |            |\n"
        "   |            expected due to this\n"
    )


RUSTC = "\n".join(
    [
        _mismatch("u32", "String", 10),
        _mismatch("u32", "String", 20),
        _mismatch("bool", "Vec<u8>", 30),
        "warning: unused variable: `count`\n"
        "  --> src/lib.rs:4:9\n"
        "   |\n"
        "4  |     let count = 1;\n"
        "   |         ^^^^^ help: if this is intentional, prefix it with an underscore: `_count`\n"
        "   |\n"
        "   = note: `#[warn(unused_variables)]` on by default\n",
        "warning: unused variable: `total`\n"
        "  --> src/lib.rs:9:9\n"
        "   |\n"
        "9  |     let total = 1;\n"
        "   |         ^^^^^ help: if this is intentional, prefix it with an underscore: `_total`\n",
        "error: could not compile `demo` (lib) due to 3 previous errors; 2 warnings emitted\n",
    ]
)


def _compress(text: str) -> str:
    return DiagnosticsCompressor().compress(text, Context(ccr_id="0" * 16))


class TestRuff:
    def test_every_location_and_message_stays(self) -> None:
        out = _compress(RUFF)
        for header in re.findall(r"(?m)^F401 .*$", RUFF):
            assert header in out
        for where in re.findall(r"(?m)^ --> (.+)$", RUFF):
            assert where in out
        assert out.endswith("Found 42 errors.\n[*] 42 fixable with the `--fix` option.\n")

    def test_it_is_several_times_shorter(self) -> None:
        assert len(_compress(RUFF)) < len(RUFF) / 2

    def test_the_first_block_is_untouched_and_the_rest_is_one_line_each(self) -> None:
        out = _compress(RUFF)
        assert out.startswith(_ruff_unused("os", "app/mod_0.py", 1))
        assert "F401 [*] `sys` imported but unused --> app/mod_0.py:2:8\n" in out
        # `Remove unused import: `sys`` is the first block's help with the name swapped.
        assert "help: Remove unused import: `sys`" not in out

    def test_one_marker_says_what_is_gone(self) -> None:
        out = _compress(RUFF)
        assert out.count("[sensei: ") == 1
        assert (
            "[sensei: source excerpts of 41 diagnostics above omitted; "
            "retrieve ccr=0000000000000000]\n\nFound 42 errors."
        ) in out


class TestRustc:
    def test_a_label_of_its_own_stays(self) -> None:
        """Three `mismatched types`, and the third mismatches something else."""
        out = _compress(RUSTC)
        assert "error[E0308]: mismatched types --> src/main.rs:20:18\n" in out
        assert (
            "error[E0308]: mismatched types --> src/main.rs:30:18\n"
            "  expected `bool`, found `Vec<u8>`\n"
        ) in out

    def test_a_label_that_only_swaps_the_name_is_not_repeated(self) -> None:
        out = _compress(RUSTC)
        assert "warning: unused variable: `total` --> src/lib.rs:9:9\n" in out
        assert "`_count`" in out
        assert "`_total`" not in out

    def test_names_cannot_trade_places(self) -> None:
        """`use a` after "a vs longer" does not stand for `use y` after "x vs y"."""

        def block(first: str, second: str, advice: str, line: int) -> str:
            return (
                f"warning: `{first}` shadows `{second}`\n --> src/a.rs:{line}:1\n  |\n"
                f"{line} | x\n  | ^ rename `{advice}`\n"
            )

        text = "\n".join(
            [block("ab", "longer", "ab", 1), block("longest", "b", "b", 2), block("c", "d", "c", 3)]
        )
        out = _compress(text)
        assert "src/a.rs:2:1\n  rename `b`" in out
        assert "rename `c`" not in out

    def test_second_locations_and_suggested_code_stay(self) -> None:
        def block(line: int) -> str:
            return (
                "error[E0277]: the trait bound is not satisfied\n"
                f" --> src/a.rs:{line}:1\n"
                "  |\n"
                f"{line} | call(x);\n"
                "  | ^^^^^^^\n"
                "note: required by this bound\n"
                f" --> src/b.rs:{line + 50}:9\n"
                "help: borrow it\n"
                "  |\n"
                f"{line} | call(&x{line});\n"
                "  |      +\n"
                "help: change this to\n"
                "  |\n"
                f"{line} - call(x);\n"
                f"{line} + call(y{line});\n"
            )

        out = _compress("\n".join(block(n) for n in (1, 2, 3)))
        for n in (2, 3):
            assert f"--> src/b.rs:{n + 50}:9" in out
            assert f"{n} | call(&x{n});" in out
            assert f"{n} + call(y{n});" in out


def test_the_same_message_in_a_row_becomes_one_line() -> None:
    text = "\n".join(
        f"E702 Multiple statements on one line\n --> a.py:{n}:5\n  |\n{n} | x; y\n  |  ^\n"
        for n in range(1, 6)
    )
    assert (
        "E702 Multiple statements on one line --> a.py:2:5, a.py:3:5, a.py:4:5, a.py:5:5"
        in _compress(text)
    )


def test_text_between_the_blocks_is_untouched() -> None:
    note = "Running the linter on the second package now"
    text = "\n".join(
        [_ruff_unused("os", "a.py", 1), note, _ruff_unused("os", "b.py", 1), note + "!", ""]
    )
    out = _compress(text + _ruff_unused("os", "c.py", 1))
    assert f"\n{note}\n" in out
    assert f"\n{note}!\n" in out


def test_blocks_of_different_kinds_are_left_alone() -> None:
    text = "\n".join(
        f"{code} {what}\n --> a.py:{n}:5\n  |\n{n} | x\n  | ^\n"
        for n, (code, what) in enumerate(
            [
                ("E711", "Comparison to None"),
                ("E712", "Comparison to True"),
                ("E722", "Bare except"),
            ]
        )
    )
    assert _compress(text) == text


def test_a_header_full_of_names_is_not_slow() -> None:
    names = "".join(f"`n{i}`" for i in range(20_000))
    labels = "".join(f"`m{i}`" for i in range(20_000))
    lines = [f"warning: {names}", " --> a:1", f"  | ^ {labels}", ""]
    text = "\n".join(lines * 3)
    started = time.perf_counter()
    _compress(text)
    assert time.perf_counter() - started < 5


class TestRouting:
    @pytest.mark.parametrize("text", [RUFF, RUSTC])
    def test_detected_before_code_and_retrievable(self, text: str, tmp_path: Path) -> None:
        router = ContentRouter(ccr_store=CCRStore(cache_dir=tmp_path))
        result = router.compress(text, edit_target=True)
        assert result.content_type is ContentType.diagnostics
        assert result.metadata["lossy"]
        assert result.ccr_id is not None
        assert len(result.compressed) < len(text)
        assert CCRStore(cache_dir=tmp_path).retrieve(result.ccr_id) == text

    def test_a_source_file_that_quotes_diagnostics_is_not_one(self) -> None:
        code = "\n".join(f"def check_{n}(value):\n    return value + {n}\n" for n in range(60))
        text = (
            code + '"""\n' + "\n".join(_ruff_unused("os", "a.py", n) for n in (1, 2, 3)) + '"""\n'
        )
        assert not diagcomp.detect(text)
        assert ContentRouter().compress(text, edit_target=True).compressed == text

    def test_a_numbered_file_view_stays_byte_exact(self) -> None:
        view = "\n".join(f"{n:6}\t{line}" for n, line in enumerate(RUFF.split("\n"), 1))
        assert ContentRouter().compress(view, edit_target=True).compressed == view
