# AGENTS.md

## Project overview

carapace is a security-first personal AI agent with LLM-powered security gating. Python 3.12+, async, Pydantic AI.

## Setup commands

- Enter the pinned toolchain: `nix develop` (or `direnv allow` with nix-direnv). uv still manages `.venv`; the shell sets `UV_PYTHON` and disables interpreter downloads.
- Install the base deps (shared by server and skill builder): `uv sync`
- Install server stack: `uv sync --extra server`
- Install with dev deps: `uv sync --dev` (includes the `server` extra)
- Start the dev stack (server, frontend, Redis, builder, sandboxes): `process-compose up` in the dev shell; ports from `CARAPACE_DEV_STACK` in `.env` (stack 0: frontend 7500, server 7501), demo data via `process-compose process start demo`. See `docs/development.md#dev-stack`
- Start frontend: `cd frontend && npm ci && npm run dev`
- Run type checks: `uv run pyrefly check`
- Run tests: `uv run pytest -n auto`
- Run single test: `uv run pytest tests/test_session_status.py -k unread`
- Build runtime images: `nix build .#packages.<system>.{server,frontend,bitwarden,sandbox,builder}-image`; use `aarch64-linux` via the native Linux builder on Apple Silicon.
- Nix checks: `nix flake check` on Linux, or `nix flake check --system aarch64-linux` through the builder. See `docs/checks-and-releases.md#checks-and-runtime-smoke`.

## Code style

- Python 3.12+ — use modern syntax (`match`, f-strings, `str | None`, lowercase generics)
- Fully typed: all function signatures have type annotations (params + return)
- `from __future__ import annotations` in every module
- Async by default for I/O-bound code
- Concise, functional style: comprehensions, early returns, small pure helpers
- Pydantic `BaseModel` / `@dataclass` for structured data — no raw dicts
- `pathlib.Path` over `os.path`
- Logging: `loguru` (`from loguru import logger`) — never stdlib `logging`. Use f-strings in log calls.
- No silent failures: don't swallow exceptions with bare `except` or `except Exception` + `logger.warning`. Let errors propagate; catch only specific, expected exceptions. If something goes wrong, it should be loud.
- Imports ordered: stdlib → third-party → local, separated by blank lines
- Local `carapace` imports should be relative inside the package (`from .foo` / `from ..foo`) unless an import string or external integration requires an absolute path.
- No deferred (in-function) imports or `TYPE_CHECKING` guards — restructure modules to break circular dependencies instead
- Linting: `uvx ruff check src/` — fix all warnings before committing
- Git hooks use [prek](https://github.com/j178/prek) (`prek install`). Stage your changes, then run `prek run` before committing to catch issues early — this avoids the commit being rejected and having to re-run the git command.

## Project structure

```text
src/carapace/          # main package
  server/              # FastAPI server package (REST, WebSocket, startup wiring)
    __init__.py        # public facade: app, sandbox_app, main, shared runtime state
    auth.py            # FastAPI bearer/WebSocket auth dependencies
    meta.py            # server version, model list, VAPID public key
    notifications.py   # notification and presence routes
    session_actions.py # REST actions on a session: send, cancel, approve, retry, reset, title, compaction
    knowledge_git.py   # sandbox git and global knowledge git routes
    sandbox_api.py     # sandbox_app: the API sandboxes call (git, credentials, cgate, OAuth tokens)
    internal_api.py    # internal_app: loopback-only API for the pre-receive hook's push review
    websocket.py       # chat WebSocket: live updates only, actions go over REST
    live_socket.py     # sends to a WebSocket with a timeout and drops a client that stops reading
  auth.py              # Bearer token generation and validation
  bootstrap.py         # first-run directory and file seeding
  config.py            # configuration loading
  models/              # Pydantic models and dataclasses
  ws_models.py         # WebSocket message protocol models
  usage.py             # token usage tracking (ModelUsage, UsageTracker)
  spans.py             # timing spans of a running turn (TurnTrace, span(), attach_sandbox_call), span names clients match on
  prompt_prefix.py     # shared system prompt prefix (AGENTS/SOUL/USER.md, skill catalog)
  prompt_preview.py    # what every LLM role sends, split into sections (GET /api/prompts/preview)
  skills.py            # skill list from skills/flake.lock
  credentials/         # credential backends (Bitwarden, secrets file) and OAuth refresh
  database/            # SQLAlchemy tables, engine and Alembic migrations (SQLite by default)
  agent/
    __init__.py        # re-exports (create_agent, build_system_prompt, run_agent_turn)
    tools.py           # Pydantic AI agent definition and tools
    loop.py            # channel-agnostic agent turn runner
    tool_stream.py     # streams tool calls to clients while the model writes them
  session/
    __init__.py        # re-exports (SessionEngine, SessionManager)
    engine.py          # session lifecycle, session actions, agent turn orchestration
    manager.py         # session persistence (load, save, list, delete)
    titler.py          # LLM-powered session title generation
    timeline.py        # turn list and turn timeline read model (spans joined with LLM requests)
  git/
    __init__.py        # re-exports (GitHttpHandler, GitStore)
    http.py            # Git HTTP Smart Protocol handler (git http-backend CGI)
    store.py           # Git CLI wrapper (init, commit, push, pull, hooks)
  builder/
    app.py             # skill builder service (carapace-builder): build API, start-up sandbox probe
    nix.py             # the nix build/eval subprocesses behind it
    client.py          # the server's client for the builder
  model_catalog/       # clients that read a provider's model list, one module per API
  memory/
    service.py         # MemoryService facade: long-term memory tasks, worker, queries (see docs/memory.md)
  security/
    __init__.py        # public API: record_tool_call(), evaluate_domain_with(), boundary and push evaluations
    sentinel.py        # LLM-powered security agent (shadow conversation)
    context.py         # action log entries, sentinel verdict, session security state
  sandbox/
    manager.py         # sandbox container lifecycle and auth
    proxy.py           # HTTP forward proxy with per-exec domain approvals
    runtime.py         # abstract container runtime interface
    docker.py          # Docker runtime implementation
    kubernetes.py      # Kubernetes runtime implementation
site/                  # Starlight docs site (nix build .#docs); edit README.md and docs/*.md, not generated pages
frontend/              # Next.js web UI (React 19, Tailwind CSS 4)
  src/app/             # Next.js app router pages and layout
  src/components/      # React components (chat, sidebar, approval flow)
  src/hooks/           # custom hooks (WebSocket connection)
tests/                 # pytest tests
data/                  # runtime data directory (SQLite database, session files, auth secrets, knowledge repos)
```

## Testing

- Framework: pytest
- Run all tests: `uv run pytest -n auto` (pytest-xdist, like the Nix check); single tests and `--pdb` run without `-n`
- Tests run in parallel and in any order: no fixed ports or shared paths, no reliance on state an earlier test left behind, and wait for background tasks instead of polling for them
- Run `uv run pyrefly check` in addition to tests before opening or updating a PR
- Tests live in `tests/` and are prefixed `test_`
- No LLM tokens needed for smoke tests

## CI

- GitHub Actions PR CI calls reusable `nix-verify.yml`: nix-fast-build realizes `ciBuilds.x86_64-linux` (pytest, pyrefly, Ruff, frontend lint/test/build, Helm, packages, and images).
- Verification loads all images, runs `scripts/smoke-images.py`, and uploads verified archives without registry write permissions.
- `prek` stays a separate job because its hooks fetch from the network.
- Trusted `workflow_run` PR publication checks open-PR/same-repo/same-SHA provenance before publishing archives and charts.
- `release.yml` releases every push to `main` with Presswerk (declared in the flake's `presswerk.default`): the push run prepares and pushes the release commit, verifies it with `nix-verify.yml` and publishes tag, Nix images, chart and GitHub Release from Cachix.
- Python 3.14 comes from pinned nixpkgs; Python dependencies come from `uv.lock` via uv2nix. Nix is the single build/check definition for application images.

## Key conventions

- Commit messages use [gitmoji](https://gitmoji.dev/) (e.g. `🐛 fix:`, `✨ feat:`, `♻️ refactor:`). The emoji sets the release level per [Presswerk's Gitmoji catalog](https://presswerk.dev/reference/analyzers/gitmoji/), with ♻️ and 👷 raised to patch
- Try to commit isolated fixes / features
- Security policy is a natural-language `SECURITY.md` that becomes the sentinel agent's system prompt
- Tool calls are not reviewed: `security.record_tool_call()` puts each one into the action log. The LLM sentinel reviews what crosses the sandbox boundary (proxy domains, credentials, `cgate request`, git pushes)
- The sentinel maintains a persistent shadow conversation per session for contextual decisions
- An append-only action log tracks all agent actions, user messages, and security decisions
- Skills are modeled on the open [AgentSkills](https://agentskills.io/) format, but `name` and `description` live in the skill's `mkSkill`, not in SKILL.md frontmatter (docs/skills.md)
- All runtime state lives under `$CARAPACE_DATA_DIR` (defaults to `./data`)
- Secrets come from a password manager, never stored in the repo
- Frontend colors come from the semantic tokens in `frontend/src/app/globals.css` (`primary`, `success`, `info`, `warning`, `destructive`, the `surface`/`inset` levels), never from raw Tailwind palette classes; only categorical series (debug timeline, context breakdown, budget gauges, prompt sections) keep a palette. Panels differ by background, not by bordered cards
- Healthy resting states (ok, saved, built, up to date) are muted: colour marks only exceptions and actions. Lists are rows in inset blocks, like the sidebar's sessions, not tables
- UI PRs get screenshots of the changed pages (before/after, light/dark, phone if the layout changes), demo data only, attached with `gh pr edit --attach`; see `docs/screenshots.md`
- The archived `conversation.json` is a contract with readers outside this repo (search indexes such as ferret's carapace plugin) that parse it and gate on its `schema_version`: any breaking change to its shape (a renamed, removed or re-typed field) bumps `_SCHEMA_VERSION` in `session/archive.py` and is described under "Knowledge commits" in `docs/sessions.md`
- Sandbox setup must survive a pod replacement (Kubernetes may evict or restart a sandbox pod at any time, #550): nothing a session depends on may live only in the container layer (global git config, files in `/etc` or `$HOME`). Per-session settings go in the per-exec env, persistent data on the PVC (`/workspace`, `/tmp`), and anything else is reconciled on every exec, like the skill profile. See "Runtime state" in `docs/sandbox.md`
- Prefix caching is a hard requirement, not an optimization: a miss re-bills the whole system prompt and conversation (as a cache write on Anthropic). LLM system prompts put the stable shared prefix first (`prompt_prefix.shared_prompt_prefix()`), then role instructions, and anything volatile (current time, session ID, per-call data) last. Never put volatile text or a per-role split before the long shared text, and don't change tool definitions or instructions mid-session. The requirement is stability within a session's lifetime; reuse across sessions or roles is a nice-to-have: a prefix may differ per session (e.g. an automation's filtered skill catalog) as long as it stays fixed for that session. Anything that has to break the prefix needs a stated reason and a mention in `docs/persistent-context.md` (see its known breaks)
