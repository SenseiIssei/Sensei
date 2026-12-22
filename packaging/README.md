# Installing & packaging Sensei

Three ways to install, easiest first.

## 1. One-line console install

**Windows (PowerShell):**
```powershell
powershell -ExecutionPolicy Bypass -File install.ps1 -Run
```

**macOS / Linux:**
```bash
./install.sh        # or: python install.py
```

This creates a venv, installs the backend, builds the web UI (if Node is
present), writes `.env`, and (with `-Run`) starts Sensei on
`http://localhost:7000`.

## 2. Single `.exe` (no Python needed by the end user)

Build a standalone `sensei.exe` that serves the backend + web UI and opens a
browser:

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build_exe.ps1
# -> dist\sensei.exe
```

Under the hood this uses [`packaging/sensei.spec`](sensei.spec) with
[`packaging/launcher.py`](launcher.py) as the entry point. Ship `dist\sensei.exe`
and double-click to run.

The Windows installer ([`sensei.iss`](sensei.iss)) and the release `.zip` ship
a folder instead: `SENSEI_BUNDLE=onedir` makes the same spec build
`sensei.exe`, `senseiw.exe` and the `_internal-<version>\` they share. A
one-file `.exe` runs as two processes, a bootloader that unpacks Python on every
start and then polls the real program ten times a second, and the folder has
neither.

The version is in the folder name so that the installer can update while editor
sessions have `sensei mcp` running: it renames the old programs, puts the new
libraries next to the old ones and restarts only the tray. The next update
removes what is no longer in use.

```powershell
$env:SENSEI_BUNDLE = "onedir"
pyinstaller packaging\sensei.spec --noconfirm --distpath dist-dir
iscc packaging\sensei.iss /DAppVersion=0.3.5 /DSourceDir=..\dist-dir\sensei
```

### `sensei-mcp`

An editor keeps one MCP server open per session, and most never get a call.
[`sensei-mcp`](../rust/sensei_mcp) is a small native program that waits in place
of `sensei mcp`: it answers the handshake and the tool list itself, starts
`sensei mcp` for the first tool call and lets it go after five minutes without
one. `sensei connect` writes it into the editors' configuration when it lies next
to `sensei`; entries that name `sensei mcp` keep working.

```powershell
cd rust\sensei_mcp
cargo build --release
copy target\release\sensei-mcp.exe ..\..\dist-dir\sensei\
```

It ships in the Windows installer and `.zip`, the `.tar.gz`, `.dmg`, `.deb` and
`.rpm`. The single `.exe`, the AppImage and pip installations have no place next
to the program for it and use `sensei mcp` as before. So does a configuration in
which the tools are not always the same: servers behind the MCP proxy,
`SENSEI_MCP_FILE_ROOTS`, `SENSEI_MCP_SDK`.

## 3. VS Code extension

```bash
cd extensions/vscode
npm install && npm run package      # -> sensei-tokens-0.1.0.vsix
code --install-extension sensei-tokens-0.1.0.vsix
```

Publish to the Marketplace with [`vsce`](https://github.com/microsoft/vscode-vsce):

```bash
npm i -g @vscode/vsce
vsce login senseiissei      # needs a publisher + PAT
vsce publish
```

## What the end user gets

- `http://localhost:7000/app` — the Sensei web UI (when the frontend is bundled)
- `http://localhost:7000/v1` — OpenAI-compatible compression gateway
- `http://localhost:7000` — Anthropic-compatible gateway (`/v1/messages`)
- the VS Code extension's status bar + chat panel + one-click tool routing
