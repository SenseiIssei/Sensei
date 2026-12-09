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

The MCP server itself, measured with
[lean-agent](https://github.com/SenseiIssei/lean-agent)'s `measure.ps1` while
idle: 63 MB private bytes, 0 % CPU, 0 CPU cycles per second. Since then
`sensei mcp` answers stdio without the MCP Python SDK; from source that took it
from 64 MB to 30 MB after `initialize`. Reading the settings without
pydantic-settings took it to 20 MB, still 0 cycles while idle. Three starts on
the same machine answered `initialize` after 10.1 s, 15.7 s and 1.7 s. The
Windows release is a single-file executable that unpacks itself on every start,
which is the likely cause of the slow ones.
