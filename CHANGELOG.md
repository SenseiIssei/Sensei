# Changelog

## [Unreleased]

## [0.3.5] - 2026-12-22

On Windows, a gateway that a session brought back now outlives that session.

### Fixed
- **A gateway started by a session of the Claude app no longer belongs to that
  app.** The app keeps its sessions in a job object nobody may leave, so the
  gateway 0.3.4 started from there stayed in it and could end with the session,
  leaving every other open session uncompressed until the next one started. When
  the caller is in a job, Windows itself (WMI) now starts the gateway, which puts
  it in none. It answers after about a second, and where WMI is not available it
  starts as before and says so in `gateway.log`.
- **Many sessions opening at once start one gateway, not sometimes two.** A
  session that looked just before the first gateway answered could start a second,
  which found the port taken, wrote an error to `gateway.log` and ended.

## [0.3.4] - 2026-12-22

A waiting editor session needs 0.8 MB instead of 15 MB, a gateway that is gone
comes back with the next session, and the findings of a code scan are closed.

### Added
- **A gateway that is gone comes back when a session starts.** Claude Code's
  hook takes a tool output unchanged when nothing answers, which is the right way
  for a hook to fail and also why nobody noticed: one gateway had been gone for
  eleven days after the PC restarted, and every output went to the model
  uncompressed. Now the session's MCP server looks once at startup, off the handshake's path:
  if Claude Code is wired to the gateway and the port is silent, it starts one,
  headless, without a window, outside the session's job so it outlives the
  session. One start at a time, no autostart entry, no watcher in between.
  After `sensei stop`, Quit in the tray or Ctrl+C it stays off until
  `sensei start` or `sensei up`. `SENSEI_AUTO_START=false` turns it off;
  `sensei start --if-needed` does the same check for other programs.
- **`sensei start` and `sensei stop`** run and end the gateway in the background.
  `stop` only ends a process that answers as this gateway.
- **`sensei doctor` and `sensei_stats` say when the hook reaches nobody.**
- **`~/.sensei/gateway.log` says when the gateway started and why it stopped**,
  plus warnings and errors, at most about 512 KB. A start that finds no stop for
  the previous run says so: the PC went off, it crashed, or something ended it.

### Changed
- **An open editor session costs 0.8 MB instead of 15 MB while it waits.** Editors
  keep one MCP server per session, and most sessions never call a tool. The new
  `sensei-mcp`, a native program of 0.4 MB, waits in place of `sensei mcp`: it
  answers the handshake and the tool list itself, starts `sensei mcp` for the
  first tool call and lets it go after five minutes without one. It is ready in
  27 ms instead of 116 ms and uses no CPU while it waits; the first call, and the
  first one after a pause, takes about 0.12 s longer. The invisible console window
  each session had on Windows (1.4 MB) is gone too. Windows 11, folder build,
  private bytes, both programs measured in turn on a busy PC.
  - It comes with the Windows installer and `.zip`, the `.tar.gz`, `.dmg`, `.deb`
    and `.rpm`, and `sensei connect` enters it where it lies next to `sensei`.
    Entries that say `sensei mcp` keep working. The single `.exe`, the AppImage and
    pip installations stay with Python.
  - With servers behind the MCP proxy, `SENSEI_MCP_FILE_ROOTS` or
    `SENSEI_MCP_SDK=1` it steps aside and `sensei mcp` runs as before.
  - The byte totals in `sensei_stats` count since Python last started, so they
    begin again after a pause. Originals and savings are on disk and stay.
- **A gateway started without a visible terminal writes nothing to the console.**
  Started hidden, it still had an invisible console and wrote a line into it for
  every hook call: 95 to 160 million CPU cycles in the console host per 100 calls,
  now 0 (Windows 11, from source). In a terminal nothing changes.

### Security
- **The crawler no longer follows a redirect to a private address.** It checked
  the first address against local and private ranges, then let the HTTP client
  follow redirects on its own, so a public page could send it on to `127.0.0.1`
  or the cloud metadata address. Every hop is checked now, as `fetch_url` already did.
- **A vault with a master password derives its key with PBKDF2** (600,000 rounds,
  a random salt per file) instead of one SHA-256 of the password. A vault written
  by an earlier version opens as before and is rewritten in the new format.
- **Error messages of the gateway and the chat stream no longer carry the text of
  the exception**, which could name the internal address a connection failed on.
  The caller gets the kind of failure, the log keeps the rest.
- Names and addresses from sign-up and sign-in are logged quoted, so a line break
  in them cannot fake a log line.
- The VS Code chat builds its model list from elements instead of HTML text.
- The service worker only takes orders from its own pages.
- The release job that updates the Homebrew tap and the Scoop bucket sees only
  the one token it needs instead of every secret of the repository.
- The Docker images are pinned by digest, take Debian's security updates when
  they are built, and the backend image holds no pip: its bundled copies of
  setuptools, urllib3 and msgpack were behind on fixes and nothing used them.

## [0.3.3] - 2026-12-10

A gateway that only serves hooks needs 28 MB instead of 46 MB and sleeps while
nothing happens, and the hook shortens more of what an agent reads.

### Changed
- **The gateway needs 28 MB instead of 46 MB while it only serves hooks**, which
  is how Claude Code, Copilot CLI and the plugins are connected by default, and
  it is ready in 0.24 s instead of 0.5 s (`sensei up --no-browser`, Windows 11,
  folder build, private bytes). The tray needs 37 MB instead of 53 MB. The
  dashboard, the API and the model gateway are loaded by the first request for
  them, which takes about 0.3 s once. If model traffic went through the gateway in
  the last seven days, or a browser is about to open, they are loaded at startup
  as before. `uvicorn sensei.main:app` (Docker, systemd) is unchanged.
- **The gateway sleeps while it has nothing to do.** `sensei up`, `sensei tray`
  and `sensei mcp --transport ...` woke up ten times a second to see whether they
  should stop and to write a Date header nobody had asked for. Now stopping is
  what wakes them: about 4.5 million CPU cycles per second idle became 0 (Windows 11,
  folder build). Ctrl+C, signals, Quit in the tray, graceful shutdown and
  keep-alive work as before.
- **Looking for newly installed tools costs 4 ms instead of 170 ms**, every 30 s
  while automatic connecting is on. It asked the file system 12,000 questions per
  pass on an ordinary Windows PATH and read every tool's configuration; now it
  lists a PATH folder only when that folder has changed and reads configurations
  only when a tool appeared. With the first point, a gateway at default settings
  went from 33 to 1.3 million cycles per second over a minute.
- **The tool-output hook reaches more of what an agent actually reads.** On 75,700
  real tool outputs of one week (123 million characters) it now saves 3.2 % of
  the text instead of 2.7 %. Outputs from 500 characters on are looked at, not from
  2,000, and how much has to be saved depends on what happened to the text: 5 %
  is enough when lines were only regrouped or folded, 15 % as before when
  something was cut, 30 % when it was cut from a short output.
  `SENSEI_HOOK_MIN_CHARS` and `SENSEI_HOOK_MIN_SAVING` still set both.
- **Claude Code's PowerShell tool goes through the hook** like Bash. Existing
  setups get the new matcher the next time Sensei connects.
- The MCP SDK is now 2.3 (was below 2.3). The cap was there for GitHub Copilot
  CLI, which turned out to work with it. `sensei mcp` follows the SDK in no
  longer sending an empty `experimental` capability.
- **Originals are kept for 7 days instead of 24 hours**, so `sensei_retrieve`
  still works in a session picked up again after a weekend. They may take 200 MB
  on disk instead of 512 MB; when the oldest have to go before their time, the
  log says so. Claude Code sessions connected through the hook wrote about 1 MB
  per working hour on the machine this was measured on.
  `SENSEI_CCR_TTL_HOURS` and `SENSEI_CCR_MAX_MB` set both. `install.py` no longer
  writes the old value into a new `.env`; an existing `.env` with
  `SENSEI_CCR_TTL_HOURS=24` keeps it.
- **Repeated compiler and linter diagnostics become one line each.** Forty `F401`
  blocks from ruff came through in full, as "code". Now the first block of each
  kind stays whole; a later one keeps its header, its location and every label,
  note or suggestion the first one did not have. Only the source excerpt goes, and
  the original is retrievable. Works for rustc, clippy and ruff.

### Fixed
- German error lines (`Fehler`, `fehlgeschlagen`, `Warnung`) count as important in
  logs. MSVC, MSBuild and PowerShell print them on a German Windows, and the log
  compressor could cut them.
- The hook no longer writes an original to disk for an output it then leaves
  as it was.
- **Container images for arm64 are built on arm64 machines.** They were built
  under emulation, where npm crashed during the 0.3.2 release and held back
  everything else in it. CI now builds and starts the images on both
  architectures too, so a broken arm64 image shows up before a release.
- Markers no longer name an id to a model that has no tool to look it up with. That
  was the case for a Claude subscription routed through the gateway without
  Sensei's MCP server. With the server connected the ids stay.
- **Starting the release workflow by hand only builds.** It was described as a dry
  run but would have replaced the `latest` container images and run the release
  job. Now only a pushed `v*` tag publishes or signs anything.

## [0.3.2] - 2026-12-09

Updating on Windows leaves open sessions alone, and `sensei mcp` waits with
15 MB instead of 26 MB.

### Fixed
- **Updating on Windows no longer ends Sensei in every open session.** The
  installer closed all `sensei mcp` processes, and Claude Code does not start a
  lost stdio server again by itself: `sensei_retrieve` was gone until the session
  was restarted. Now open sessions keep the version they started with, new ones
  get the new version under the same path, and the next update removes the files
  nobody uses any more. Sessions still running 0.3.0 or 0.3.1 keep
  `sensei_retrieve` through this first update; if another Sensei tool reports an
  error there, restart the session.
- Uninstalling stops only the tray of the copy being removed, not every
  `senseiw.exe` on the machine, and also removes `sensei.log`.
- `sensei setup-tools --status` and other output no longer fail with
  `UnicodeEncodeError` when piped on Windows.

### Changed
- **`sensei mcp` waits with 15 MB instead of 26 MB**, ready in 0.1 s instead of
  0.2 s (Windows folder build, Windows 11, private bytes after `initialize`).
  The compressors are loaded by the first call that compresses, the MCP proxy
  only when servers are configured, and `sensei_retrieve` needs neither. After a
  first compression it holds 17.5 MB.
- The release binaries no longer contain setuptools. Its PyInstaller hook loaded
  it, distutils, http and email into every Sensei process at startup, about 8 MB.

## [0.3.1] - 2026-12-09

The release that fixes what an audit of 0.3.0 found, and makes `sensei mcp`
small: 26 MB instead of 65 MB on Windows, ready in 0.18 s, no CPU while idle.

### Worth knowing before you update

- **What you type and paste is no longer rewritten**, and neither is the system
  prompt. Prose lost words and spaces, pasted code lost comments and docstrings,
  without a marker. `SENSEI_GATEWAY_REWRITE_USER_TEXT` and
  `SENSEI_GATEWAY_COMPRESS_SYSTEM` bring it back. On 477 replayed turns the
  saving is the same with and without it: 0.96 % of the bill.
- **Data moved to `~/.sensei`**: settings (`.env`), key vault, conversations,
  sessions, accounts, audit log, knowledge base, watch list. They were relative
  to the working directory, and in the downloadable binary the settings were in
  the system temp directory. Existing files are copied over once.
- **A public host name needs `SENSEI_ALLOWED_HOSTS` or auth.** Without either it
  is refused (DNS rebinding).
- With docker compose, data is in the `sensei-home` volume.

### Changed
- **`sensei mcp` needs half the memory.** Over stdio it now answers without
  the MCP Python SDK: 30 MB private bytes instead of 64 MB after `initialize`,
  ready in 0.5 s instead of 1.1 s (from source, Windows 11). Handshake, tool
  list and results are the same as before. The SDK is still used for the HTTP
  transports, when other MCP servers are proxied, and with `SENSEI_MCP_SDK=1`.
- **Settings are read without pydantic-settings**, by a small reader in the
  standard library that takes the same environment variables and `.env` syntax
  and rejects the same bad values. That takes `sensei mcp` further down to
  20 MB, ready in 0.17 s, and drops `pydantic-settings` and `python-dotenv`
  from the dependencies.
- Together, in the Windows release executable: `sensei mcp` holds 27.7 MB
  instead of 64.9 MB in v0.3.0, ready in 0.57 s instead of 0.90 s. See
  [docs/mcp-before-after.md](docs/mcp-before-after.md).
- **The Windows installer and `.zip` ship a folder** instead of a one-file
  executable. The one-file bootloader unpacked Python on every start and then
  polled the real program ten times a second for as long as it ran. Now
  `sensei mcp` is ready in 0.18 s instead of 0.57 s and uses no CPU at all while
  idle. The bare `sensei-windows-x64.exe` stays one file for winget. A portable
  copy updated by hand: delete the old `_internal` folder before unzipping.

### Fixed

- Originals fetched through MCP were compressed again by the gateway, so the
  model could never get them.
- Half an emoji in a prompt, or an exception in a compressor, was a 500. Blocks
  and requests now fail open; redaction and the block-list still apply.
- A provider stream that broke off looked complete to the client.
- 60 requests a minute from local agents were answered with 429 by Sensei.
- `OpenAI-Organization`, `OpenAI-Project`, `Idempotency-Key`, client headers and
  the query string now reach the provider. Other `/v1` endpoints are relayed with
  the caller's own key instead of 404.
- Compressing one large log no longer stops every other stream.
- The store of originals no longer loads everything into every process. 3,000
  entries: opening 42.7 s and 153 MB before, under 1 ms after (cold files,
  Windows with Defender).
- The MCP server makes no promises and books only what was saved. New, off unless
  `SENSEI_MCP_FILE_ROOTS` names directories: `sensei_read_file`.
- `SENSEI_JWT_SECRET` works from `.env`; sign-ins survive a restart.
- The accelerator wheel carries the release version instead of 0.1.0.
- Running the test suite no longer edits `~/.cursor/mcp.json`.

### Security

- A web page could spend the configured key through `/v1`, use the chat
  WebSocket and read the answers, or rebind DNS and read everything.
- With auth on, the WebSocket was open, and the Sensei token was forwarded to the
  provider when a client sent it as its bearer.
- `/tmp/.env` was read by the Linux and macOS binaries.
- The vault key was derived from `user@hostname`. It is random now; old vaults
  still open.

## [0.3.0] — 2026-10-16

The release that makes Sensei connect itself to every AI tool it finds, handle
real coding-agent traffic, and measure itself honestly, including against
Headroom.

### Switch it on once

- **`sensei connect` / `sensei disconnect`**, plus the same two buttons in the
  tray and on the Connections page. Sensei wires every tool it detects and
  explains every tool it can't, with the reason. New tools are picked up while
  it runs. Every edit is backed up, hash-checked and reversible.
- **25 tools.** New: VS Code Copilot, Copilot CLI, Antigravity, Qwen Code,
  Crush, Factory, Junie, Kimi, Amp, Kiro, Warp, Augment, LM Studio and Goose.
  Fixed: opencode (shape and path), Kilo (`kilo.jsonc`), Devin (macOS path,
  windsurf-next), Cline (CLI and every editor), the Claude Desktop MSIX
  install, Continue (YAML), and Codex. Codex's `config.toml` is now edited
  table by table, so the Codex app rewriting the file no longer drops Sensei's
  settings.
- **Claude Code uses a hook by default, not a base URL.** A PostToolUse HTTP
  hook compresses Bash, Grep, Glob, WebFetch and MCP output before it enters
  the conversation. Read, Edit and Write are never touched. If Sensei is not
  running, the hook does nothing and Claude Code carries on. Remote Control
  and the desktop app's Code tab keep working. Routing the whole conversation
  through the gateway is still available with `--route`, with a session-start
  hook that clears the base URL if Sensei has gone away. Copilot CLI,
  opencode and Kilo get the same hook approach.
- **Installer fixes.** `SENSEI_SETUP_TOOLS=no` is now honoured; before, the
  running server wired everything 30 seconds later anyway. `install.ps1` no
  longer hangs on a real desktop.
- **Remote MCP** for clients that only accept HTTPS (ChatGPT, claude.ai
  connectors): bearer token, Host and Origin checks, and a tunnel recipe in
  `docs/remote-mcp.md`.

### Compression for what agents actually read

- **New compressors** for grep/rg results, diffs, git output, test and build
  output, directory listings, configs, HTML, minified files and base64 blobs.
- **Lossless folds first.** Each fold is verified by a round trip before
  anything lossy runs.
- **Lossy cuts can be undone.** Every lossy cut leaves a
  `[sensei: …; retrieve ccr=<id>]` marker. The id is the content hash, so the
  same input always gives the same bytes.
- **Nothing can grow.** A result that comes out larger than the input is
  replaced by the original.
- **File reads stay byte-exact**, including code that only looks like prose.
- An independent review found nine ways the first version could hide
  information, such as diff lines folded away and distinct compiler errors
  merged into one. All nine are fixed and each has a regression test.

### A gateway that respects the prompt cache

- **Live zone.** Each turn replays what was sent last turn byte for byte and
  compresses only the new messages. That keeps the provider's cache hitting
  and keeps thinking-block signatures valid. Cache misses are attributed
  (cold start, TTL, prefix change). Preparing a request takes 15 ms of CPU,
  against 84 ms in 0.2.
- **`sensei_retrieve`, answered by the gateway.** When the model asks for an
  original, the gateway fetches it and continues the upstream call, so the
  client never sees the extra round trip.
- **Tool definitions** are compacted safely; Anthropic tool search is opt-in.
- **Repeated tool output** across turns becomes a one-line reference.
- **Opt-in extras:** a model router, an exact response cache, and per-tool
  budgets.

### Honest numbers

- The README's 79% is gone; it came from six hand-written samples. On 430 real
  Claude Code and Codex sessions, Sensei removes **3.9%** of tool-output
  tokens. That is **0.68%** of the bill once prompt caching is priced in
  (Headroom 0.41 on the same data: 3.6% and 0.56%).
- On a seeded corpus of realistic agent tool output, Sensei removes **37.9%**
  (Headroom: 18.1%) and keeps 74 of 74 facts.
- `cd backend && python -m benchmarks.refresh` regenerates every number,
  graphic and README table. Nightly CI fails on regressions or a stale README.

## [0.2.0] — 2026-10-16

The release that makes Sensei safe to put in front of a coding agent all day,
easy to install on every OS, and calm to look at.

### Works with the agents people use now

- **Codex routes through Sensei again.** Codex only speaks OpenAI's Responses
  API since early 2026, and refuses to start with the `wire_api = "chat"` that
  `setup-tools` used to write. Sensei now serves `/v1/responses` (plus
  `/compact` and `/input_tokens`), compresses tool outputs inside it, and writes
  `wire_api = "responses"`.
- **Claude Code's token counting works through the gateway.**
  `/v1/messages/count_tokens` used to 404; it now counts the request as Sensei
  will actually send it, so Claude Code compacts at the right moment.
- **Agents' edits keep matching.** Source code and line-numbered file views in
  tool results now pass through byte-exact: Claude Code's Edit and Codex's
  apply_patch match text exactly, and a model that never saw a comment writes
  an `old_string` without it. `SENSEI_CODE_COMPRESSION=aggressive` restores
  rewriting for people who want the extra savings.
- **The code compressor stopped corrupting code.** It removed `#` and `//`
  inside string literals (`return "#16a34a"` became `return "`), left
  multi-line docstrings half-deleted, and folded runs of JavaScript `const`
  declarations away as if they were imports. Comment stripping is now a
  linear, string-aware scanner.
- **Errors arrive as errors.** A 429 on a streaming request used to come back
  as `200 text/event-stream`. Upstream status, body and rate-limit headers are
  now passed through; 429/5xx/529 and connection failures are retried (honouring
  `Retry-After`) before the first byte reaches the client.
- **Optional local fallback.** With `SENSEI_FALLBACK_ENABLED=true`, a request
  the provider cannot serve is answered by Ollama, llama.cpp, LM Studio or vLLM
  instead — never silently: the response carries `X-Sensei-Fallback`, and the
  provider's key is never sent to the local server.
- Current defaults: Claude Sonnet 5.5, GPT-6.1 Sol, Gemini 3.8 Flash, GLM-5.3,
  DeepSeek V4 Flash, gpt-oss on Groq; a refreshed local catalogue (Qwen3.5/3.8,
  Gemma 4, gpt-oss, Ornith). Gemini, Cohere and HuggingFace base URLs that could
  not have worked are fixed.

### Honest numbers

- **Prompt-cache accounting.** The ledger now records what the provider billed
  — including cache reads and writes, from JSON responses and from streams —
  and the dashboard shows the cache hit rate next to the savings. Compression
  that broke caching would show up here.

### New

- **MCP proxy.** List other MCP servers in `~/.sensei/mcp-servers.json` (Claude
  Desktop's format) and an agent sees two tools instead of all of theirs:
  `sensei_find_tools` and `sensei_call_tool`. Results come back compressed;
  long ones arrive as a first page plus an id that `sensei_retrieve` pages
  through. `sensei mcp --transport streamable-http` serves MCP over HTTP.
- **Disassembly compression** for objdump, GDB, radare2, Ghidra and IDA
  listings: opcode bytes, flow gutters and padding runs go; every address,
  mnemonic and operand stays. 42–56% fewer tokens on typical listings — useful
  behind reverse-engineering MCP servers like REA or GhidraMCP.

### Install, start, update — on every OS

- **One-command installers.** `curl -fsSL …/install.sh | sh` (macOS, Linux)
  and `irm …/install.ps1 | iex` (Windows) download the release binary, verify
  it against `SHA256SUMS`, and offer autostart and tool wiring. No Python
  needed. The README's pipx, Homebrew, Scoop and winget lines pointed at
  packages that were never published; they are gone.
- **`sensei autostart on|off|status`**: a Run key on Windows, a LaunchAgent on
  macOS, a systemd user service (or XDG autostart) on Linux. Per-user,
  reversible, no administrator rights.
- **`sensei update [--check]`**: asks GitHub only when you run it (or daily with
  `SENSEI_UPDATE_CHECK=true`), replaces binary installs in place after verifying
  the checksum, runs the Windows installer silently, and tells pip users the
  one command. The tray menu gains "Start at login" and "Check for updates".
- The Windows installer puts `sensei` on the user's PATH and survives being
  run over a running copy.

### A calm redesign

- New look after dpm.lol: quiet surfaces, hairline borders, one periwinkle
  accent, gold only for the number a page is about. **Light and dark**,
  following the system by default. Same tokens and font as Odysync.
- New **Connections** page (which tools are routed, gateway addresses, MCP) and
  a real **Settings** page (theme, the chat's provider, updates, autostart) in
  place of a panel whose sliders changed nothing.
- New logo; tray and Windows icons to match.

### Security

- DLP redaction now recognises OpenAI's current key formats (`sk-proj-…`,
  `sk-svcacct-…`), which slipped through, and covers `count_tokens` and
  `responses/compact` too. It no longer rewrites thinking signatures or
  encrypted reasoning, which providers verify byte for byte.
- A quadratic regular expression in the prose compressor, a log-injection path
  and an exception message reaching clients — all found by CodeQL — are fixed.
- CI is green again: the frontend's vitest/coverage mismatch, the extension's
  `braces` advisory (via an `ovsx` override), the nightly benchmark push, and
  the extension's `@types/vscode` drift are fixed. Python 3.14 joins the matrix,
  and every installer is run for real on Windows, macOS and Linux in CI.

## Earlier releases

See the [GitHub releases](https://github.com/SenseiIssei/Sensei/releases) for
0.1.0 – 0.1.19.
