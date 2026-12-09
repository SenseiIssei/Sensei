"""Tests for the tray icon and the Windows installer script.

Neither can be fully exercised without a desktop session and Inno Setup, so
these cover the parts that are checkable and the mistakes that would ship
silently: an icon that renders as a blank square, and an installer that leaves
other programs pointing at a gateway it just deleted.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("PIL", reason="the tray extra is optional")

from sensei.cli import tray

ISS = Path(__file__).resolve().parents[2] / "packaging" / "sensei.iss"


class TestIcon:
    def test_renders_at_every_size_windows_asks_for(self) -> None:
        """16px in the tray, 256 for the file thumbnail. Drawing the bolt in
        fractions rather than pixels is what makes the small ones legible."""
        for size in (16, 32, 64, 256):
            image = tray._icon_image(size)
            assert image.size == (size, size)
            assert image.mode == "RGBA"

    def test_is_not_a_blank_square(self) -> None:
        """The failure this catches is an icon that builds, packages and ships
        as an empty box — visible only to whoever installs it."""
        image = tray._icon_image(64)
        colours = {image.getpixel((x, y)) for x in range(64) for y in range(64)}
        colours = {c for c in colours if c[3] == 255}

        def near(target: tuple[int, ...]) -> bool:
            # Downsampling blends edges; the middle of each stroke stays true.
            return any(
                all(abs(a - b) <= 6 for a, b in zip(c, target, strict=True)) for c in colours
            )

        assert near(tray._ACCENT), "the lines are missing"
        assert near(tray._GOLD), "the dot is missing"
        assert near(tray._DARK), "the tile is missing"

    def test_the_corners_are_transparent(self) -> None:
        """A rounded tile drawn on an opaque background looks like a sticker on
        a dark taskbar and like a black box on a light one."""
        image = tray._icon_image(64)
        assert image.getpixel((0, 0))[3] == 0


class TestUrl:
    def test_bind_address_maps_to_something_a_browser_can_open(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(tray.settings, "host", "0.0.0.0")
        monkeypatch.setattr(tray.settings, "port", 7000)
        assert tray._url() == "http://localhost:7000/app/"

    def test_uses_the_configured_port(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(tray.settings, "host", "127.0.0.1")
        monkeypatch.setattr(tray.settings, "port", 7123)
        assert tray._url("") == "http://127.0.0.1:7123"


class TestInstallerScript:
    """Read rather than run: Inno Setup is Windows-only and not a test
    dependency. What is checked here are the decisions, not the syntax."""

    @pytest.fixture
    def script(self) -> str:
        return ISS.read_text(encoding="utf-8")

    def test_asks_for_no_administrator_rights(self, script: str) -> None:
        """Sensei listens on loopback and edits files in the user's own home.
        Requesting elevation would be asking for a privilege in order not to
        use it."""
        assert "PrivilegesRequired=lowest" in script

    def test_unwires_the_other_tools_on_uninstall(self, script: str) -> None:
        """Sensei writes its address into Claude Code, Cursor and the rest.
        Removing the binary without putting those back leaves every one of them
        failing with a connection error that never mentions Sensei."""
        assert "setup-tools --undo" in script
        assert "[UninstallRun]" in script

    def test_the_undo_waits_for_the_files_to_still_be_there(self, script: str) -> None:
        """`waituntilterminated`, because after the binary is gone there is
        nothing left to run it with.

        Scoped to the [UninstallRun] section: the header comment mentions the
        same command, and matching that instead would make this test pass on a
        script that never runs it.
        """
        section = script.split("[UninstallRun]", 1)[1].split("\n[", 1)[0]
        assert "setup-tools --undo" in section
        assert "waituntilterminated" in section

    def test_the_shortcut_starts_the_tray_not_a_console(self, script: str) -> None:
        """Clicking "Sensei" in the Start menu should not open a terminal
        window that has to stay open.

        `Parameters: "tray"` used to be what carried this, and it was not
        enough: a console-subsystem binary allocates a window whichever verb it
        is given, so the shortcut opened a black rectangle and then sat in the
        tray behind it. What actually settles it is which binary the shortcut
        names, so that is what this asserts.
        """
        icons = script.split("[Icons]", 1)[1].split("[Run]", 1)[0]
        shortcuts = [
            line for line in icons.splitlines() if "Filename:" in line and "{app}\\" in line
        ]
        assert shortcuts, "no shortcuts point into the install directory at all"
        for line in shortcuts:
            assert "senseiw.exe" in line, f"shortcut opens a console: {line.strip()}"

    def test_both_binaries_are_shipped(self, script: str) -> None:
        """Shortcuts naming `senseiw.exe` are worth nothing if the installer
        never puts it there."""
        files = script.split("[Files]", 1)[1].split("[Icons]", 1)[0]
        assert "senseiw.exe" in files
        assert "sensei.exe" in files

    def test_the_source_paths_climb_out_of_packaging(self, script: str) -> None:
        """The defaults are relative to this file, which lives in packaging/.

        They read `dist-app\\...` and so resolved to `packaging\\dist-app\\...`,
        a directory that exists nowhere. The release workflow happened to pass
        an explicit `..\\` path for SourceExe and nothing for SourceExeW, so the
        broken default was the one that got used and the Windows installer job
        died on a missing file — after the tag had been pushed.
        """
        for line in script.splitlines():
            if line.startswith("  #define SourceExe"):
                assert "..\\dist-app" in line, line.strip()

    def test_an_update_leaves_open_sessions_running(self, script: str) -> None:
        """`CloseApplications=force` ended the `sensei mcp` of every open editor
        session, and Claude Code does not start a lost one again by itself."""
        assert "\nCloseApplications=no\n" in script
        assert "sensei.exe /F" not in script
        files = script.split("\n[Files]\n", 1)[1].split("\n[", 1)[0]
        for name in ("sensei.exe", "senseiw.exe"):
            assert f"BeforeInstall: MoveAside('{name}')" in files
        # Into a folder of its own, with the copy launcher.py reads from.
        assert 'DestDir: "{app}\\{#Library}"' in files
        assert 'DestName: "sensei.bundle"' in files

    def test_old_versions_go_only_when_nothing_uses_them(self, script: str) -> None:
        code = script.split("\n[Code]\n", 1)[1]
        remove = code.split("procedure RemoveUnusedVersions", 1)[1].split("\nend;", 1)[0]
        assert "not InUse(App + Found.Name)" in remove
        assert "'{#Library}'" in remove
        assert "[InstallDelete]" not in script

    def test_the_tray_is_stopped_before_files_are_replaced(self, script: str) -> None:
        """It serves the old version until it is restarted, and Restart Manager
        never could close it: it has no window. Found by path, so that another
        copy of Sensei on the machine is left alone."""
        code = script.split("\n[Code]\n", 1)[1]
        prepare = code.split("function PrepareToInstall", 1)[1].split("\nend;", 1)[0]
        assert "StopTray;" in prepare
        stop = code.split("procedure StopTray", 1)[1].split("\nend;", 1)[0]
        assert "ExecutablePath" in stop
        uninstall = code.split("procedure CurUninstallStepChanged", 1)[1]
        assert "StopTray;" in uninstall

    def test_wiring_the_tools_is_a_choice(self, script: str) -> None:
        """Editing other programs' configuration is not something an installer
        should do without being asked."""
        assert "Tasks: wiretools" in script
        assert 'Name: "wiretools"' in script


def test_the_bundle_leaves_setuptools_out() -> None:
    """PyInstaller's hook for it imports setuptools, distutils, http and email
    in every process before Sensei starts: 8 MB in each idle `sensei mcp`."""
    spec = Path(__file__).resolve().parents[2] / "packaging" / "sensei.spec"
    excludes = spec.read_text(encoding="utf-8").split("excludes=[", 1)[1].split("]", 1)[0]
    for name in ("setuptools", "_distutils_hack", "pkg_resources"):
        assert f'"{name}"' in excludes


class TestRunningThroughAnUpdate:
    """The installer swaps sensei.exe under a running `sensei mcp`."""

    def _archive(self, monkeypatch, tmp_path: Path, exe: str, bundle: bool) -> str:
        import importlib.util
        import sys
        import types

        spec = importlib.util.spec_from_file_location("launcher", ISS.with_name("launcher.py"))
        assert spec and spec.loader
        launcher = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(launcher)

        if bundle:
            (tmp_path / "sensei.bundle").write_bytes(b"")
        archive = types.SimpleNamespace(_filename="by path")
        importers = types.SimpleNamespace(pyz_archive=archive)
        monkeypatch.setitem(sys.modules, "pyimod02_importers", importers)
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
        monkeypatch.setattr(sys, "executable", str(tmp_path / exe))
        launcher._survive_update()
        return archive._filename

    def test_code_comes_from_the_copy_no_update_replaces(self, monkeypatch, tmp_path) -> None:
        got = self._archive(monkeypatch, tmp_path, "sensei.exe", bundle=True)
        assert got == str(tmp_path / "sensei.bundle")

    def test_a_portable_copy_is_left_as_it_is(self, monkeypatch, tmp_path) -> None:
        assert self._archive(monkeypatch, tmp_path, "sensei.exe", bundle=False) == "by path"

    def test_the_tray_has_its_own_code(self, monkeypatch, tmp_path) -> None:
        """senseiw.exe is another file with other offsets."""
        assert self._archive(monkeypatch, tmp_path, "senseiw.exe", bundle=True) == "by path"
