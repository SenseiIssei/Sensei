# Before and after, through MCP

The table at the top of the README, in full. Measured on 9 Dec 2026 on Windows 11
with Sensei 0.3.0 (release binary), by sending each file to `sensei_compress` over
stdio, exactly as a coding agent does. Token counts are the ones Sensei reports.

```bash
python -I scripts/mcp_before_after.py pytest.txt cargo-build.txt npm-install.txt ...
```

| Input | What it is | Detected as | Tokens before | Tokens after | Saved |
|---|---|---|--:|--:|--:|
| pytest.txt | `pytest -v`, 185 tests, 4 failing | logs | 4,170 | 580 | 86.1% |
| cargo-build.txt | `cargo build -v` of a crate using serde_json and regex | text | 4,510 | 1,555 | 65.5% |
| npm-install.txt | `npm install --loglevel=http express` | logs | 4,260 | 110 | 97.4% |
| app-log.txt | last 3,000 lines of a service log | logs | 70,088 | 27,591 | 60.6% |
| git-diff.txt | 1,500 lines of a real diff of Sensei's compression code | diff | 14,404 | 14,174 | 1.6% |
| git-log.txt | `git log -n 60 --stat` of this repository | text | 39,542 | 37,635 | 4.8% |
| rg.txt | `rg -n "def compress" backend` | search | 585 | 548 | 6.3% |
| gh-releases.json | `gh api repos/SenseiIssei/Sensei/releases?per_page=3` | json | 66,252 | 66,097 | 0.2% |
| npm-react.json | `npm view react --json` | json | 85,400 | 75,610 | 11.5% |
| **All** | | | **289,211** | **223,900** | **22.6%** |

What this says:

- Logs are where Sensei shines: test runs, builds, installs and service logs lose
  60 to 97 % of their tokens, and the failures, warnings and errors stay.
- JSON API responses, diffs, git log and short grep output barely shrink. Their
  content is mostly unique, and Sensei does not drop facts to hit a number.
- Over whole real coding sessions the saving is about 4 %, because most of what an
  agent reads are file contents that have to reach the model byte for byte. See
  [benchmarks.md](benchmarks.md).

## The MCP server itself

`sensei mcp` runs next to the editor for as long as the editor is open, so what it
holds while idle matters more than how fast it compresses. Measured on Windows 11
with release builds made as in `release.yml`, the same pytest log through
`sensei_compress`, median of five starts:

| | v0.3.0 (installed) | before #190, one file | after #192, one file | after #192, folder |
|---|---|---|---|---|
| private bytes after `initialize` | 59.2 MB | 58.5 MB | 26.2 MB | 26.2 MB |
| private bytes after a compression | 62.9 MB | 58.5 MB | 26.2 MB | 26.2 MB |
| plus the bootloader process | 1.4 MB | 1.4 MB | 1.4 MB | none |
| total | 64.9 MB | 60.2 MB | 27.7 MB | 26.2 MB |
| ready for `initialize` after | 0.90 s | 0.90 s | 0.57 s | 0.18 s |
| CPU while idle, cycles per second | ~750,000 | ~750,000 | ~750,000 | 0 |

From source (`python -m sensei.cli mcp`) it is 64.9 MB before and 19.8 MB after,
ready in 1.15 s before and 0.17 s after. The release carries more because it
brings a full Python and its extension modules.

What changed: over stdio the server answers without the MCP Python SDK (#190),
settings are read without pydantic-settings (#192), and the Windows installer
and `.zip` ship a folder instead of a one-file executable. Handshake, tool list
and results are the same.

Why the folder: a one-file executable is two processes. The bootloader unpacks
Python into a temp directory on every start, then waits for the real program
and cleans up after it, and PyInstaller 6.22 waits on Windows by polling the
child ten times a second (`WaitForSingleObject(child, 100)` in a loop in
`bootloader/src/pyi_utils_win32.c`). The server process itself used 0 cycles
while idle all along; the bootloader was what kept waking up. The bare
`sensei-windows-x64.exe` stays one file, because winget installs it as a
portable single executable, so it still has the bootloader. On macOS and Linux
the bootloader waits with a blocking `waitpid` and costs nothing while idle.

Earlier, cold starts of the v0.3.0 executable took 10.1 s, 15.7 s and 1.7 s,
most likely the unpacking on a cold disk cache. The starts above were warm.

### The published 0.3.1

Downloaded from the [v0.3.1 release](https://github.com/SenseiIssei/Sensei/releases/tag/v0.3.1),
checked against its `SHA256SUMS`, measured the same way on the same machine,
median of five starts:

| | `sensei-windows-x64.zip` (folder, as the installer ships it) | `sensei-windows-x64.exe` (one file) |
|---|---|---|
| private bytes after `initialize` | 25.9 MB | 26.1 MB |
| plus the bootloader process | none | 1.4 MB |
| total | 25.9 MB | 27.5 MB |
| ready for `initialize` after | 0.20 s | 0.79 s |
| CPU while idle, cycles per second | 0 | ~870,000 |

The pytest log came back 86.1 % smaller from both (4,170 to 580 tokens). After
the 70,088-token service log, the folder build held 29.4 MB.
