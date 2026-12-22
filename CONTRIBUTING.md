# Contributing to Sensei

Thank you for your interest in contributing to Sensei! This is a community-driven project.

## Development Setup

### Prerequisites
- Python 3.11 to 3.14 (CI tests all four on Linux, macOS and Windows)
- Node.js 24+
- Rust stable (only if you touch the optional accelerator)
- Git

### Get the pre-commit hooks first

They run the same lint and format checks CI does, so you find out in one second
instead of after a push.

```bash
pip install pre-commit && pre-commit install
```

### Backend
```bash
cd backend
pip install -e ".[dev]"
pytest -q                      # run tests
ruff check .                   # lint (CI blocks on this)
ruff format --check .          # formatting (CI blocks on this too)
```

### Frontend
```bash
cd frontend
npm ci
npm run dev            # dev server
npm run typecheck      # tsc --noEmit
npm run test           # vitest
npm run test:e2e       # playwright (no backend needed — it mocks)
npm run build          # production build
```

### Rust accelerator (optional)
```bash
cd rust/sensei_core
cargo fmt --check
cargo clippy --all-targets -- -D warnings
cargo build --release

# Build and install the wheel, then re-run the backend suite to prove the
# Rust path is byte-identical to the Python one. CI does exactly this.
pip install "maturin>=1.9,<2"
maturin build --release --out dist && pip install dist/*.whl
(cd ../../backend && pytest -q)
```

### The program editors start (`sensei-mcp`)
```bash
cd rust/sensei_mcp     # from inside it: .cargo/config.toml has to apply
cargo fmt --check
cargo clippy --release --all-targets -- -D warnings
cargo build --release
(cd ../../backend && pytest -q tests/test_mcp_native.py)

# Its handshake and tool list come from backend/sensei/mcp_stdio.py. After
# changing a tool's description or schema:
python scripts/gen_mcp_native.py
```

### VS Code extension
```bash
cd extensions/vscode
npm ci
npm run compile        # typecheck + esbuild bundle
npm run package        # -> sensei-tokens-<version>.vsix
```

## Code Style

- **Python**: ruff, line length 100, target 3.11+. The lint rule set is pinned
  explicitly in `backend/pyproject.toml` — if a rule fights the architecture
  (lazy optional imports, deliberate broad excepts), it's ignored there with a
  written reason rather than sprinkled `# noqa` everywhere.
- **TypeScript**: strict mode, no implicit any.
- **Rust**: `cargo fmt`, and clippy is `-D warnings`.
- **Commits**: Conventional format — `feat:`, `fix:`, `perf:`, `deps:`, `docs:`,
  `test:`, `refactor:`, `ci:`, `chore:`. This is not cosmetic: release-please
  builds `CHANGELOG.md` and picks the next version number from these prefixes.
  Use `feat!:` or a `BREAKING CHANGE:` footer for anything breaking.

## Changing the compression pipeline

This is the part of Sensei that people install it for, so it has an extra bar:

```bash
python backend/benchmarks/compression_benchmark.py
```

Report the aggregate before and after in your PR. Nightly CI fails if that
six-sample aggregate drops below 75%, if the agent corpus loses more than a point
or any fact, and if the Rust and Python paths produce different output. None of
these numbers is what a user saves; see [docs/benchmarks.md](docs/benchmarks.md).

## Pull Request Process

1. Fork the repo and create a feature branch (`git checkout -b feat/my-feature`)
2. Write tests for new features
3. Ensure all tests pass (`pytest -v` for backend, `npx tsc --noEmit` for frontend)
4. Update documentation if needed
5. Open a PR with a clear description
6. **Direct commits to `main` are blocked** — everything goes through a PR
7. Linear history is enforced — rebase, don't merge

### What branch protection actually enforces

Stating this accurately matters, because a rule people believe in but that
isn't configured is worse than no rule.

- `main` rejects direct pushes, including from admins (`enforce_admins` is on)
- Force pushes and branch deletion are blocked
- Stale reviews are dismissed when new commits land
- **Approving reviews are not currently required** (the count is 0), so a PR
  can be merged by its author
- **CI is not currently a required status check.** It runs on every PR and you
  should not merge a red one, but nothing at the platform level stops you

The `CI OK` job in `ci.yml` exists precisely to be pointed at: it aggregates
every other job, so setting it as the single required status check gates merges
on the whole matrix without needing reconfiguration when a job is added.
Turning that on is a repository setting, not something this file can do.

### How to Contribute

```bash
# Fork on GitHub, then:
git clone https://github.com/YOUR_USERNAME/Sensei.git
cd Sensei
git checkout -b feat/your-feature

# Make changes, commit
git add -A
git commit -m "feat: add your feature"

# Push and open PR
git push origin feat/your-feature
# Then open a PR on GitHub targeting main
```

## Areas That Need Help

- **Compression algorithms** — Better heuristics for code, JSON, prose
- **Model provider integrations** — New providers, better error handling
- **UI/UX** — Frontend improvements, accessibility, mobile, Claude-like client
- **Evaluation**: paired runs of real tasks with and without Sensei ([ROADMAP.md](ROADMAP.md), item 1)
- **Security**: review of the gateway, the MCP server and the installers
- **Testing** — More test coverage, E2E tests, performance benchmarks
- **Documentation** — Tutorials, guides, API docs, translations

## Sensei-1 Model Training

Interested in helping train Sensei-1? See `training/README.md` for the full pipeline.

- Contribute training data (opt-in, anonymized)
- Help with LoRA/QLoRA training configs
- Run evaluations on different hardware
- Contribute quantized model variants

## Questions?

Open an issue or join the discussion on GitHub.
Add me on Discord: **senseiissei**
