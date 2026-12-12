# Architecture

This document describes carapace's high-level architecture, component responsibilities, data flow, deployment model, and configuration.

## High-level diagram

```mermaid
flowchart TB
    subgraph clients [Clients]
        WebUI["Web Frontend (Next.js)"]
    end

    subgraph carapace [carapace Core]
        Server[FastAPI Server]
        SessionEngine[Session Engine]
        SessionMgr[Session Manager]
        SecurityMod["Security Module"]
        Sentinel["Sentinel Agent (LLM)"]
        ApprovalGate[Approval Gate]
        AgentLoop[Agent Loop]
        Agent["Pydantic AI Agent"]
        SkillBuilds["Skill Builds<br/>(catalog, skill files)"]
        GitStore[Git Store]
        CredentialRegistry[Credential Registry]
        Proxy[HTTP Forward Proxy]
        MemorySvc["Memory Service<br/>(task queue + worker)"]
    end

    subgraph sandbox [Sandbox Container]
        Container["Session Container<br/>(Nix image with nix-ld)"]
    end

    subgraph builderbox [Skill Builder]
        Builder["Build API + binary cache"]
    end

    subgraph external [External Services]
        Web[Web / APIs]
        Vault[Password Manager / Vault]
    end

    subgraph datadir ["$CARAPACE_DATA_DIR"]
        DBFile["carapace.db (SQLite mode)"]
        Sessions[sessions/]
    end

    subgraph knowledgedir ["Knowledge Dir (Git repo)"]
        SecurityPolicy[SECURITY.md]
        WorkspaceFiles["AGENTS.md · SOUL.md · USER.md"]
        Skills[skills/]
        MemoryMirror["memory/ (generated)"]
    end

    WebUI --> Server
    Server --> SessionEngine
    SessionEngine <--> SessionMgr
    SessionEngine --> AgentLoop
    AgentLoop <--> Agent
    Agent <--> SkillBuilds
    Agent -->|tool calls, logged| SecurityMod
    Proxy -->|domain requests| SecurityMod
    SecurityMod --> Sentinel
    Sentinel --> ApprovalGate
    ApprovalGate -.->|approval request| SessionEngine

    Agent <-->|exec, file ops| Container
    Container -->|outbound traffic| Proxy
    Proxy --> Web
    Container -->|git push| GitStore
    Container -->|GET /credentials| CredentialRegistry
    CredentialRegistry --> Vault
    GitStore --> Sentinel
    GitStore -->|skill trees| Builder
    SkillBuilds <-->|results, SKILL.md, skill files| Builder
    Proxy -->|cache.carapace.internal| Builder

    Server --> MemorySvc
    MemorySvc -.->|reads events| SessionMgr
    MemorySvc -->|mirror commits| MemoryMirror

    knowledgedir -.->|git clone| Container
    WorkspaceFiles -.-> Container
```

## Compact overview

This is the smaller system diagram used in the README.

```mermaid
flowchart TD
    WebUI["Web UI (Next.js)"] -->|"REST + WebSocket"| Server["FastAPI Server"]

    Server --> Engine[Session Engine]
    Engine --> Agent[Pydantic AI Agent]
    Engine --> Security[Security Module]
    Security --> ActionLog["Action log (tool calls, unreviewed)"]
    Security --> Sentinel["Sentinel Agent (LLM)"]
    Sentinel --> Gate["Approval Gate → subscribers"]

    Agent --> Skills[Skill Registry]
    Agent -->|"exec, file ops"| Sandbox["Sandbox Container\n(Docker or K8s pod)"]
    Sandbox -->|"outbound traffic"| Proxy[HTTP Proxy]
    Proxy --> Sentinel
    Engine --> Knowledge["Git-backed knowledge repo"]
```

## Component responsibilities

### FastAPI Server

The HTTP/WebSocket entry point. `src/carapace/server/__init__.py` is the public facade that exposes `app`, `sandbox_app`, and `main`, owns process startup/shutdown wiring, and keeps shared runtime state for compatibility with tests and route modules. Routes are split into focused modules: `server/auth.py` for cookie-session auth and admin user-management routes, `server/notifications.py` for notification and presence endpoints, `server/websocket.py` for the chat WebSocket, `server/meta.py` for server metadata, the model list and the VAPID key, `server/sandbox_api.py` for the API sandboxes call (`sandbox_app`), `server/internal_api.py` for the loopback-only pre-receive hook API (`internal_app`), and `server/state.py` for accessing the mutable facade state from extracted routes.

`server/artifacts.py` serves authenticated artifact pages and browser-session-only
sharing controls. The anonymous `GET /api/public/a/{token}` route resolves a
revocable database token to its owner's single `artifacts/<slug>/index.html`;
it cannot serve adjacent assets or other knowledge files. Private pages, sent-file
snapshots, and public pages reuse the CSP sandbox headers from
`server/artifact_rendering.py`. Public responses also disable caching and
referrers. Keeping the public route under `/api` uses the existing backend ingress
rather than frontend static-file serving. See [artifacts.md](artifacts.md) for the
rendering constraints, navigation risk, and authoring workflow.

### Session Engine

The central coordinator. Takes the actions the REST routes and automations hand it (messages, cancels, approval answers, rewinds), manages session lifecycle, runs agent turns, and broadcasts what happens to subscribers (the chat WebSockets). `session/engine.py` is the lifecycle and dependency-wiring facade; model selection, approvals, transcript helpers, turn execution, and usage/budget logic live in focused `session/` modules. See [sessions.md](sessions.md).

### Memory Service

Long-term memory (`memory/`): distills archived sessions into per-session extractions and weekly and monthly digests, runs every LLM call as a task in a per-user queue with estimates and a budget, and mirrors the results into the knowledge repo under `memory/`. `MemoryService` is the only entry point: the server's lifespan constructs it with its collaborators and starts its worker loop as one background task, and `server/memory.py` is a thin router over it. See [memory.md](memory.md).

The package keeps strict boundaries:

- **Dependency direction**: `server → memory → (database, session manager read-only, knowledge, git, llm, usage)`. `memory` never imports `server`, and the session engine never imports `memory`.
- **No engine hooks**: the spawner polls the sessions table and reads events through `SessionManager`. Nothing in the turn path knows about memory.
- **Pure core, thin shell**: input rendering, periods, coverage, budget math and Markdown rendering are pure functions. IO lives in the store, the LLM calls, the worker and the mirror handler.
- **One SQL owner**: only `memory/store.py` queries the memory tables.
- **One protocol for task kinds**: each kind has a `TaskHandler` (estimate + run), dispatched from a plain `dict[TaskKind, TaskHandler]`.

### Session Manager

Handles session persistence: creating, loading, saving, listing, and deleting sessions. Each session's state, history, events, usage, LLM requests, spans, compaction tree, sandbox snapshot, and audit trail are rows in the SQL database (`database/models.py`). `$CARAPACE_DATA_DIR/sessions/<session_id>/` holds only files: those the agent sent with `send_file` (`files/`), the state of an LLM request in flight (`llm_activity.yaml`), and on Docker the sandbox workspace. Knowledge files live in the separate Git-backed knowledge repos.

### Agent Loop

Orchestrates a single agent turn: streams tokens to subscribers, handles the deferred tool approval cycle (when a call is held at the autonomy limit), records usage, and returns the final response. Implements the retry loop for `DeferredToolRequests`.

### Pydantic AI Agent

The main agent, built on [Pydantic AI](https://ai.pydantic.dev/). It receives messages from sessions, decides which tools/skills to invoke, and produces responses. Registered tools:

| Tool          | Description                                                               |
| ------------- | ------------------------------------------------------------------------- |
| `list_skills` | List skills with descriptions and build state                             |
| `read_skill`  | Read and activate a skill: instructions, commands, whether on `PATH`      |
| `read`        | Read a file or list a directory inside the sandbox                        |
| `write`       | Write content to a file in the sandbox                                    |
| `str_replace` | Search-and-replace edit of a file in the sandbox                          |
| `exec`        | Run a shell command in the sandbox (timeout: 3600s)                       |
| `send_file`   | Copy a sandbox file into the session for the user to view or download     |
| `show_artifact` | Reference a pushed artifact in chat; the chat always shows its current version |
| `read_tool_output` | Return the original output of an earlier tool call whose output was compacted |
| `move_session` | Move the session into the user's foreground (with a reason) or into the background ([sessions.md](sessions.md#foreground-and-background)) |

Persistent writes to workspace files, skills, and archived session snapshots happen via `git commit` + `git push` inside the sandbox. Each push is evaluated by the security sentinel through a pre-receive hook, so the agent's persistent knowledge changes do not bypass the sentinel. The server's own commits (session archives, the memory mirror, bootstrap seeding) and the ones a user makes in the UI, such as [applying a skill update](skills.md#updates), go in without that review: they do not come from the agent.
Skill commands are built by the builder and are on `PATH` in every session; they ask for the domains and credentials they declare when they start (`cgate`, `ccred`), and the sentinel reviews those requests per `exec` (see [skills.md](skills.md)).

### Security Module

The security boundary. Agent tool calls are not reviewed: `security.record_tool_call()` puts them into the action log for the sentinel. What leaves the sandbox (proxy domains, credentials, up-front `cgate request`s, git pushes) goes to the sentinel agent. See [security.md](security.md).

### Sentinel Agent

An LLM-powered agent that evaluates actions against the natural-language `SECURITY.md` policy. Maintains a persistent "shadow conversation" per session, giving it full context of the session history. Returns structured verdicts (allow / escalate / deny; an allow can carry a comment, for pushes only). See [security.md](security.md).

### Approval Gate

When the sentinel escalates a boundary request or a push, the session engine sends a structured approval request (domain access, credential or up-front request, git push) to all session subscribers (WebSocket clients) and waits for a response (approve/deny). The request includes the sentinel's explanation. The agent loop's own approval requests come only from the autonomy limit.

### Skill Catalog

Lists the skills of `skills/flake.lock` with the descriptions from their manifests, which the builder evaluates for each skill's build (`builder/skill_builds.py`). The full `SKILL.md` comes from the build too, when the agent reads a skill with `read_skill`. See [skills.md](skills.md).

### Git Store

Manages the knowledge directory as a Git repository. Initialises the repo on startup, installs a pre-receive hook that gates every push through the sentinel, and optionally syncs with an external remote. Sandbox containers receive a Git clone of this repo as their `/workspace/`; the agent persists changes by committing and pushing back. See the "Server port architecture" table for the sandbox-facing Git HTTP backend on port 8322.

### Credential Registry

Routes `vault_path` identifiers (`<backend>/<id>`) to named credential backends and provides three operations: `search(query)`, `fetch_metadata(vault_path)`, and `fetch(vault_path)`. Backends implement a small protocol (`file` and Bitwarden via `bw serve` are built in), including per-backend exposure rules (`expose` allowlist / `hide` blocklist).

Credential reads are sandbox-only: containers call `GET /credentials` and `GET /credentials/{vault_path}` on the sandbox API using their session token. Each fetch is reviewed by the sentinel for the `exec` it comes from (escalated to the user if needed); an approval holds until that exec ends, and every access is appended to the action log as a `credential_access` entry.

### HTTP Forward Proxy

An async forward proxy (HTTP + HTTPS CONNECT) running inside the carapace server process. All outbound traffic from sandbox containers is routed through this proxy. It lets a domain through only once it is approved for the running exec, with token-based authentication, and delegates unknown domain requests to the security module for sentinel evaluation or user approval. See [sandbox.md](sandbox.md).

## Python module map

This map describes the Python modules under `src/carapace/`. It is meant as a navigation aid for contributors; runtime data under `data/` and generated cache folders are not part of this map.

### Top-level package

| Module         | Responsibility                                                                                |
| -------------- | --------------------------------------------------------------------------------------------- |
| `__init__.py`  | Package version helper (`get_version`).                                                       |
| `__main__.py`  | `python -m carapace` entry point; delegates to the server CLI entry point.                    |
| `api_keys.py`  | API keys: scopes, grants, and their database store.                                           |
| `artifact_shares.py` | Public share tokens for artifacts and their database store.                             |
| `artifacts.py` | Artifact lookup in a knowledge repo: slug validation, `index.html` resolution, and its title. |
| `auth.py`      | Database-backed users, password hashing, signed session cookies, and bootstrap admin handling. |
| `bootstrap.py` | First-run data and knowledge directory seeding, including bundled knowledge files and skills. |
| `cache.py`     | Redis cache for paginated session-list responses.                                             |
| `codex_auth.py` | Per-user ChatGPT subscription credentials, login flow, and `openai-codex` providers.         |
| `config.py`    | Config construction from env vars, knowledge path resolution, and workspace-file loading.     |
| `automations.py`      | Automation persistence in the database, cron scheduling and the next run, and automation-run prompt construction. |
| `automation_runs.py`  | The run history: one row per automation run from its trigger to its turn's end, and each run's share of the turn's cost. |
| `knowledge.py` | Per-user knowledge repo registry and `contained_target`, the guard for reads inside a repo.   |
| `llm.py`       | Pydantic AI model factory and model settings helpers.                                         |
| `platform_store.py` | Database store for platform settings and the model catalog.                              |
| `prompt_prefix.py` | System prompt prefix shared by the agent, compaction and memory tasks (see [persistent context](persistent-context.md#system-prompt-loading)). |
| `prompt_preview.py` | What every LLM role sends, split into sections with token counts.                        |
| `skills.py`    | The skill list from `skills/flake.lock`.                                                       |
| `skill_usage.py` | When each user last activated each skill, and its database store.                          |
| `spans.py`     | Timing spans of a running turn (`TurnTrace`, `span()`, `attach_sandbox_call`) and the span names clients match on. |
| `usage.py`     | Usage tracking, cost estimation, budget gauges, and LLM request activity records.             |
| `user_defaults.py` | A user's effective default models and budgets for new sessions, automations and memory.          |
| `usernames.py` | Username normalization.                                                                       |
| `ws_models.py` | WebSocket protocol models and client-message parser.                                          |

### Agent package

| Module              | Responsibility                                                                                                                         |
| ------------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| `agent/__init__.py` | Re-exports agent creation and turn runner APIs.                                                                                        |
| `agent/autonomy.py` | Autonomy limit: caps the tool calls the agent attempts since the last human interaction.                                               |
| `agent/deps.py`     | Pydantic AI dependency model injected into agent tools.                                                                                |
| `agent/history_compaction.py` | Compaction inside an agent run, so a long autonomous turn never outgrows the context window.                                 |
| `agent/loop.py`     | Channel-agnostic single-turn runner, streaming callbacks, and deferred tool approval retry loop.                                       |
| `agent/security_messages.py` | Hands the agent the security gate's system messages: sentinel comments on allowed pushes and exec reports.                    |
| `agent/tool_stream.py` | Streams tool calls to clients while the model is still writing them.                                                                |
| `agent/tools.py`    | Agent construction, system prompt assembly, and registered tools (`list_skills`, `read_skill`, `read`, `write`, `str_replace`, `exec`, `send_file`, `show_artifact`, `read_tool_output`). |

### Credentials package

| Module                     | Responsibility                                              |
| -------------------------- | ----------------------------------------------------------- |
| `credentials/__init__.py`  | Credential registry facade and builder exports.             |
| `credentials/bitwarden.py` | Bitwarden backend using a running `bw serve` API.           |
| `credentials/file.py`      | File-backed credential backend for local/dev secrets.       |
| `credentials/oauth.py`     | OAuth state in the vault: refreshes it, hands sandboxes only the access token. |
| `credentials/protocol.py`  | Backend protocols and shared credential backend types.      |
| `credentials/registry.py`  | Multi-backend credential registry and backend construction. |

### Database package

| Module                 | Responsibility                                                           |
| ---------------------- | ------------------------------------------------------------------------ |
| `database/__init__.py` | Re-exports the declarative base, engine factory and migration runner.    |
| `database/base.py`     | Declarative base and the JSON/UTC column types.                          |
| `database/engine.py`   | Database URL resolution (SQLite or Postgres), engine and session factory, Alembic migrations. |
| `database/models.py`   | ORM tables for users, sessions, automations and their runs, notifications, API keys, platform settings, and memory. |
| `database/cli.py`      | Command that upgrades the schema.                                        |
| `database/alembic/`    | Alembic migrations.                                                      |

### Git package

| Module            | Responsibility                                                           |
| ----------------- | ------------------------------------------------------------------------ |
| `git/__init__.py` | Git integration facade.                                                  |
| `git/diff.py`     | Paths a push touches.                                                    |
| `git/flake_lock.py` | Plain-text summary of the inputs a push changes in a `flake.lock`, for the sentinel. |
| `git/http.py`     | Sandbox-facing Git Smart HTTP backend wrapper around `git http-backend`. |
| `git/pre_receive.py` | The pre-receive hook, run standalone by Git with only the standard library. |
| `git/store.py`    | Knowledge repo initialization, commit/push/pull, and hook management.    |

### Memory package

| Module                   | Responsibility                                                                                         |
| ------------------------ | ------------------------------------------------------------------------------------------------------ |
| `memory/__init__.py`     | Package marker only; no re-exports, which would create an import cycle.                                 |
| `memory/models.py`       | Extraction and digest schemas, provenance, task enums and records, API view models.                    |
| `memory/periods.py`      | Pure period math: ISO weeks in the user timezone, week-to-month by Thursday, period ends.              |
| `memory/input.py`        | Pure rendering of session events into the extraction input (clamping, seq labels, hash, token count). |
| `memory/digest_input.py` | Pure rendering of extractions or weekly digests into the digest input text.                           |
| `memory/coverage.py`     | Pure coverage of a digest (which source records it consumed) and the hash that marks it stale.        |
| `memory/prompts.py`      | Prompt templates and their computed `prompt_version`s.                                                 |
| `memory/prompt_block.py` | The memory block of the main agent's system prompt.                                                    |
| `memory/budget.py`       | Pure spend windows, budget gate and estimate math.                                                     |
| `memory/llm.py`          | Single-shot pydantic-ai calls for extractions and digests, with usage and cost.                       |
| `memory/handlers.py`     | `TaskHandler` protocol and one handler per task kind (extract, week, month, mirror).                  |
| `memory/outdated.py`     | What a fresh run would record per task kind, and why a stored record is outdated.                      |
| `memory/render.py`       | Pure rendering of current records into the `memory/` Markdown mirror.                                  |
| `memory/store.py`        | `MemoryStore`, the only module that queries the memory tables.                                         |
| `memory/spawner.py`      | Eligibility, staleness and settled rules: which tasks to spawn and which records to purge.            |
| `memory/worker.py`       | Queue loop: auto-mode promotion, budget gate, claim, dispatch, record results.                         |
| `memory/service.py`      | `MemoryService` facade used by the server.                                                              |

### Models package

| Module                  | Responsibility                                                         |
| ----------------------- | ---------------------------------------------------------------------- |
| `models/__init__.py`    | Package marker only.                                                   |
| `models/compaction.py`  | Compaction summary tree persisted alongside a session's history.       |
| `models/config.py`      | Runtime configuration models and secret resolution.                    |
| `models/credentials.py` | Credential metadata, declarations, and registry protocol models.       |
| `models/git.py`         | Git status and action result models for the UI.                        |
| `models/automations.py`        | Scheduled automation configuration models.                                    |
| `models/session.py`     | Session state, attributes, budgets, automation-run context, and audit models. |
| `models/skills.py`      | Skill catalog and carapace-specific skill metadata models.             |
| `models/tooling.py`     | Tool callback/result types and tool-argument normalization.            |
| `models/user.py`        | Per-user settings: credentials, git, default models, memory.          |

### Notifications package

| Module                      | Responsibility                                                    |
| --------------------------- | ----------------------------------------------------------------- |
| `notifications/__init__.py` | Package marker only.                                              |
| `notifications/models.py`   | Web push subscription, preference, delivery, and presence models. |
| `notifications/presence.py` | Short-lived active-client presence registry.                      |
| `notifications/router.py`   | Notification dispatch and clear-routing logic.                    |
| `notifications/sender.py`   | Web Push sender implementation.                                   |
| `notifications/store.py`    | Notification subscription persistence in the database.            |
| `notifications/vapid.py`    | VAPID key generation, loading, and public-key derivation.         |

### Sandbox package

| Module                         | Responsibility                                                                             |
| ------------------------------ | ------------------------------------------------------------------------------------------ |
| `sandbox/__init__.py`          | Sandbox package namespace.                                                                 |
| `sandbox/destinations.py`      | Which addresses the session proxy may connect a sandbox to (internal-destination block and allowlist). |
| `sandbox/egress_check.py`      | Start-up self-test: a sandbox must not reach the internet or resolve names except through its proxy. |
| `sandbox/container_scripts.py` | Python snippets executed inside sandboxes for setup and helper operations.                 |
| `sandbox/docker.py`            | Docker runtime implementation.                                                             |
| `sandbox/exec_flow.py`         | Exec orchestration: leftover killer, exec scope, opening and closing its tunnels.          |
| `sandbox/tunnels.py`           | `cgate --tunnel` tunnels: host:port parsing, loopback addresses, open and close scripts.   |
| `sandbox/exec_scope.py`        | `RunningExec`: what one running exec has been granted, and its id for exec-scoped reviews. |
| `sandbox/file_ops.py`          | Read/write/replace file operation helpers and size/window limits.                          |
| `sandbox/k8s_exec_v5.py`       | Pod exec with stdin over the `v5.channel.k8s.io` websocket subprotocol.                    |
| `sandbox/kubernetes.py`        | Kubernetes StatefulSet/PVC runtime implementation.                                         |
| `sandbox/hot.py`               | Hot sandboxes: their in-memory records, pre-session tokens and the per-user assignment.    |
| `sandbox/prefetch.py`          | Hot sandbox prefetch: recently used skills' closures, one at a time, within a budget.       |
| `sandbox/manager.py`           | High-level sandbox session manager used by tools and server routes.                        |
| `sandbox/overview.py`          | Every sandbox of the instance for the admin overview, with its newest stats sample.        |
| `sandbox/proxy.py`             | HTTP/HTTPS forward proxy that lets through only domains approved for the running exec.     |
| `sandbox/runtime.py`           | Abstract runtime protocol and shared sandbox runtime types.                                |
| `sandbox/session_lifecycle.py` | Container lifecycle state and ensure/cleanup/reload operations.                            |
| `sandbox/skill_profile.py`     | Keeps each sandbox's skill profile (the skill commands on `PATH`) at its activated skills. |
| `sandbox/snapshot.py`          | The persisted sandbox snapshot model.                                                      |
| `sandbox/state.py`             | Load/save of the sandbox snapshot on the session row, per-user counts, owner/title joins.  |

### Builder package

| Module                    | Responsibility                                                                         |
| ------------------------- | -------------------------------------------------------------------------------------- |
| `builder/app.py`          | The builder's HTTP API: a skill directory archive in, store paths and metadata out.    |
| `builder/cache.py`        | The builder's binary cache: its own store through harmonia, then the upstream caches.  |
| `builder/nix.py`          | The Nix commands the builder runs, each as an unprivileged subprocess.                 |
| `builder/store.py`        | Build results and GC roots on the builder's store volume, and garbage collection.      |
| `builder/models.py`       | Wire format between the server and the builder.                                        |
| `builder/client.py`       | The server's side of the builder API.                                                  |
| `builder/skill_builds.py` | Server side: which skills are built, building or failed (per build key), and their commands. |
| `builder/profile.py`      | What a skill profile should hold: activated skills minus colliding command names.      |
| `builder/skill_config.py` | `skills/config.json` as the skill pages edit it, one skill's entry at a time.      |
| `builder/skill_dir.py`    | A built skill's directory in the store: its `SKILL.md`, file list and single files.    |
| `builder/skill_updates.py` | Whether a skill has something newer than `skills/flake.lock` pins.                   |
| `builder/skills_head.py`  | `skills/` of a knowledge repo at HEAD, read from Git objects for builds and update checks. |

### Security package

| Module                       | Responsibility                                                                    |
| ---------------------------- | --------------------------------------------------------------------------------- |
| `security/__init__.py`       | Records tool calls; evaluates domains, credentials, up-front requests and pushes. |
| `security/context.py`        | Session security state, action log entries, approval records, and callback types. |
| `security/sentinel.py`       | LLM-powered sentinel agent and persistent shadow conversation handling.           |

### Server package

| Module                    | Responsibility                                                                                                                        |
| ------------------------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| `server/__init__.py`      | FastAPI app facade, startup/shutdown lifecycle, shared state, router wiring, and `main()`.                                            |
| `server/admin_sandboxes.py` | Admin sandbox overview route (`/api/admin/sandboxes`).                                                                              |
| `server/api_keys.py`      | API key create, list, and revoke routes.                                                                                              |
| `server/artifact_rendering.py` | CSP sandbox headers for artifact pages.                                                                                          |
| `server/artifacts.py`     | Artifact pages, share controls, and the anonymous public artifact route.                                                              |
| `server/auth.py`          | Login/logout, cookie-session and API-key FastAPI dependencies, WebSocket auth, and admin user-management routes.                      |
| `server/codex_auth.py`    | ChatGPT subscription status, login, and disconnect routes.                                                                            |
| `server/history.py`       | Session history, LLM contexts and requests, turn list and turn timeline routes.                                                       |
| `server/automations.py`          | Automation CRUD and run routes.                                                                                                              |
| `server/internal_api.py`  | Loopback-only `internal_app`: the sentinel's review of a sandbox push, called by the pre-receive hook.                                |
| `server/knowledge.py`     | Knowledge repo browsing, skill builds, updates and config, and credentials list.                                                      |
| `server/knowledge_git.py` | Sandbox git (`/sessions/{id}/sandbox/git…`) and global knowledge git routes (`/git/*`).                                               |
| `server/home.py`          | Home page route (`/api/home`): notices from `MemoryService` and the engine's active sessions.                                         |
| `server/memory.py`        | Long-term memory routes (`/api/memory`): status, tasks, sessions, periods, facts; delegates to `MemoryService`.                       |
| `server/meta.py`          | Server version, enabled models, and the VAPID public key.                                                                             |
| `server/notifications.py` | Notification subscription, test, and presence routes.                                                                                 |
| `server/platform_settings.py` | Admin platform settings routes (model catalog, defaults, provider keys).                                                          |
| `server/prompts.py`       | Prompt preview route (`/api/prompts/preview`).                                                                                        |
| `server/runtime.py`       | Per-user knowledge Git runtime.                                                                                                       |
| `server/sandbox_api.py`   | `sandbox_app`, the API sandboxes call: knowledge repo git, credentials, `cgate` requests, OAuth access tokens.                         |
| `server/session_events.py` | Live session list: a WebSocket (`/api/sessions/events`) that sends each status change of a session, and each change of an automation run (`automation_run`), to its owner. |
| `server/session_sandbox.py` | Sandbox usage, start, stop, wipe, upload and sent-file download routes.                                                             |
| `server/session_actions.py` | REST actions on a session: send, cancel, answer approvals, retry, reset, title generation, compaction.                              |
| `server/sessions.py`      | Session CRUD, search, fork, knowledge commit, usage, and artifacts.                                                                   |
| `server/skill_catalogs.py` | Skill catalogs: reading other skills flakes for the Discover tab, adding and removing entries of `skills/catalogs.json`. |
| `server/state.py`         | Helper for extracted route modules to access the mutable `carapace.server` facade.                                                    |
| `server/user_settings.py` | User settings routes (credential backends, git, default models).                                                                      |
| `server/websocket.py`     | Chat WebSocket route and `WebSocketSubscriber`.                                                                                       |

### Session package

| Module                       | Responsibility                                                                                                                   |
| ---------------------------- | -------------------------------------------------------------------------------------------------------------------------------- |
| `session/__init__.py`        | Session package facade.                                                                                                          |
| `session/approvals.py`       | Security approval callbacks, escalations, and tool-call event recording.                                                         |
| `session/archive.py`         | Session-to-knowledge archive/commit/delete service.                                                                              |
| `session/attachments.py`     | The hidden preamble that tells the agent about user-uploaded files.                                                              |
| `session/compaction.py`      | Pure compaction strategies over the model history.                                                                               |
| `session/compaction_engine.py` | Engine mixin that compacts a session's history, on request (`POST …/compaction`) or automatically inside a run.                                   |
| `session/compaction_summarizer.py` | LLM summaries for compaction (folded turns, large tool outputs).                                                           |
| `session/engine.py`          | Public session engine facade, lifecycle management, dependency wiring, subscribers, retry/reset/fork APIs, and title generation. |
| `session/escalation_waiters.py` | Routes escalation answers to the callbacks waiting for them.                                                                  |
| `session/live_stream.py`  | What the running model request has streamed and no event holds yet, replayed to a client that connects.                               |
| `session/manager.py`         | Database-backed session persistence for state, history, events, usage, spans, sandbox snapshots, and LLM activity.               |
| `session/model_selection.py` | Available model catalog and per-session model override logic.                                                                    |
| `session/open_approvals.py`  | Detection and system denial of approval requests whose turn ended without a decision.                                            |
| `session/sent_files.py`      | Storage for files the agent sends the user with `send_file`.                                                                     |
| `session/timeline.py`        | Turn list and turn timeline read model (spans joined with LLM requests).                                                         |
| `session/titler.py`          | Lightweight LLM title generation.                                                                                                |
| `session/transcript.py`      | Transcript/history helpers for retry, reset, fork, and unattended-output normalization.                                          |
| `session/turns.py`           | Agent-turn execution, cancellation/failure handling, and subscriber notifications.                                               |
| `session/types.py`           | Shared session runtime datatypes and `SessionSubscriber` protocol.                                                               |
| `session/usage_budget.py`    | Session budget parsing, gauges, usage payloads, and LLM activity recording.                                                      |

### Bundled skill modules

| Module                                                | Responsibility                                                              |
| ----------------------------------------------------- | --------------------------------------------------------------------------- |
| `assets/__init__.py`                                  | Resource package for bundled prompt/policy files and bundled skills.        |
| `assets/skills/web/src/web_skill/__init__.py`         | Web skill package marker.                                                   |
| `assets/skills/web/src/web_skill/backends.py`         | Search backend protocol and Brave Search backend.                           |
| `assets/skills/web/src/web_skill/fetch.py`            | URL fetch and readable-content extraction CLI.                              |
| `assets/skills/web/src/web_skill/search.py`           | Web search CLI.                                                             |
| `assets/skills/wikipedia/src/wiki_skill/__init__.py`  | Wikipedia skill package marker.                                             |
| `assets/skills/wikipedia/src/wiki_skill/fetch.py`     | Wikipedia article fetch CLI.                                                |
| `assets/skills/wikipedia/src/wiki_skill/search.py`    | Wikipedia search CLI.                                                       |

## Server port architecture

carapace runs four separate listener ports for security isolation:

| Port                | Bind address                   | Auth                                 | Purpose                                                                               |
| ------------------- | ------------------------------ | ------------------------------------ | ------------------------------------------------------------------------------------- |
| 8321 (public API)   | `CARAPACE_SERVER_HOST`         | HttpOnly session cookie or API key   | REST API, WebSocket — used by the frontend and scripts                                |
| 8322 (sandbox API)  | `CARAPACE_SERVER_SANDBOX_HOST` | HTTP Basic Auth (`session_id:token`) | Git HTTP backend (`/git/`), credentials (`/credentials`, `/oauth-token`) and `cgate` (`/gate`) — used by sandbox containers |
| 8320 (internal API) | `127.0.0.1`                    | None (loopback only)                 | Sentinel callback — used by the pre-receive hook                                      |
| 3128 (proxy)        | `CARAPACE_SERVER_SANDBOX_HOST` | Proxy-Authorization Basic Auth       | HTTP forward proxy — used by sandbox containers for outbound traffic                  |

Both bind addresses default to `127.0.0.1`; the server image sets them to `0.0.0.0`. See [sandbox.md](sandbox.md#server-address) for the address sandboxes connect to.

The internal API (8320) binds to loopback, so no sandbox reaches it. On Kubernetes the NetworkPolicy lets sandboxes reach only ports 3128 (proxy) and 8322 (sandbox API). Docker's internal network only cuts sandboxes off from the internet: with the main API bound to `0.0.0.0` (as in the server image), the public API (8321) is reachable on the server's address on the sandbox network, where it asks for a session cookie or API key like from any other client.

## Data flow example

This sequence shows what happens when a user asks: "Search the web for Python 3.14 release notes."

```mermaid
sequenceDiagram
    participant User
    participant Frontend as Web Frontend
    participant Engine as Session Engine
    participant Agent as Agent Loop
    participant Security as Security Module
    participant Sentinel as Sentinel Agent
    participant Sandbox as Sandbox Container
    participant Proxy as HTTP Proxy

    User->>Frontend: "Search the web for Python 3.14 release notes"
    Frontend->>Engine: WebSocket message
    Engine->>Agent: run_agent_turn()

    Note over Agent: Agent decides to use the web skill

    Agent->>Security: record_tool_call(read_skill, "web")
    Security-->>Agent: logged for the sentinel, not reviewed

    Note over Agent: Skill read and activated, its commands are on PATH

    Agent->>Sandbox: exec("web_search 'python 3.14 release notes'")
    Sandbox->>Sentinel: cgate request --command web_search: domain api.search.brave.com, credential bound to BRAVE_API_KEY
    Sentinel-->>Sandbox: verdict: allow (fits the search)
    Sandbox->>Proxy: CONNECT api.search.brave.com:443
    Proxy->>Sandbox: connection established (approved for this exec)
    Sandbox-->>Agent: search results

    Agent->>Engine: streamed response with search summary
    Engine->>Frontend: TokenChunk messages
    Frontend->>User: "Here are the Python 3.14 release notes..."
```

## Deployment

carapace runs as a Docker container with the Docker socket mounted (to orchestrate sandbox containers), alongside a Next.js web frontend.

[`docker-compose.yml`](../docker-compose.yml) runs the server, frontend, a Traefik reverse proxy, Postgres, Redis, the Bitwarden CLI and the [skill builder](builder.md) (`builder-init` and `builder`); the server orchestrates sandbox containers on the internal `carapace-sandbox-<instance>` network (see [instances](sandbox.md#instances)).

For Kubernetes deployments, the Docker socket is replaced by in-cluster Kubernetes API access — see [kubernetes.md](kubernetes.md).

The `$CARAPACE_DATA_DIR` environment variable (defaults to `./data`) points to the runtime data directory. Runtime state — the SQL database (when using SQLite), auth secret, session files, notification state — lives there. There is no `config.yaml`: operator config comes from env vars and platform config from the database. Git-backed knowledge state lives under a per-user root at `data/knowledges/<normalized-user>/` in the default setup. Session owner determines which repo, skills tree, archive path, and sandbox clone URL are used.

## Configuration

Platform configuration (model catalog, agent/sentinel/title defaults, session budget) is stored in the **database** (`models` + `platform_settings` tables) and edited from **Admin** -> **Models**. The built-in default model shape:

```yaml
agent:
  model: "anthropic:claude-sonnet-4-6"
  sentinel_model: "anthropic:claude-haiku-5-5"
  title_model: "anthropic:claude-haiku-5-5"
  default_session_budget:
    autonomous_tool_calls: 100
  available_models:
    - "anthropic:claude-sonnet-4-6"
    - "anthropic:claude-haiku-5-5"
  max_parallel_llm: 2
```

`max_parallel_llm` sizes the pool of LLM slots that sessions share: agent model requests, sentinel reviews, title generation, and compaction summaries each take a slot for the duration of one request. Tool runs and waits for approvals and escalations hold no slot, so the number of concurrently running turns is not limited by it. The memory worker runs its tasks in a separate pool of the same size, so the server can have up to twice that many LLM requests in flight.

Admins can update the model catalog, platform defaults, provider keys, and default session budget from the web UI. Users can override the default agent, sentinel, and title models plus their own default session budget from **Settings** -> **Account**. Those defaults apply to newly created web and non-persistent automation sessions; existing sessions keep their current model overrides and budget.

OpenRouter is exposed as its own model provider. It uses Pydantic AI's `OpenRouterProvider`, including `OPENROUTER_API_KEY`, `OPENROUTER_APP_URL`, and `OPENROUTER_APP_TITLE` environment variable fallback. Example row:

```yaml
agent:
  available_models:
    - provider: openrouter
      name: anthropic/claude-sonnet-4.5
      api_key:
        env: OPENROUTER_API_KEY
```

`openai-codex` rows run on each user's own ChatGPT subscription instead of a platform key; users connect it from **Settings** -> **Account**. See [chatgpt-subscription.md](chatgpt-subscription.md).

Operator/bootstrap configuration comes entirely from **environment variables** (no config file). Each section maps to a prefix; nested fields use `__`:

| Section | Env prefix | Examples |
| --- | --- | --- |
| data root | `CARAPACE_DATA_DIR` | `CARAPACE_DATA_DIR=/var/lib/carapace` (knowledge repos live at `<data_dir>/knowledges`) |
| logging | `CARAPACE_` | `CARAPACE_LOG_LEVEL`, `CARAPACE_LOGFIRE_TOKEN` |
| database | `CARAPACE_DATABASE_` | `CARAPACE_DATABASE_URL` |
| cache | `CARAPACE_CACHE_` | `CARAPACE_CACHE_REDIS_URL` |
| server | `CARAPACE_SERVER_` | `CARAPACE_SERVER_PORT`, `CARAPACE_SERVER_CORS_ORIGINS` |
| auth cookie | `CARAPACE_AUTH_` | `CARAPACE_AUTH_COOKIE__SECURE=true`, `CARAPACE_AUTH_COOKIE__SAME_SITE` |
| notifications | `CARAPACE_NOTIFICATIONS_` | `CARAPACE_NOTIFICATIONS_VAPID_SUBJECT` |
| sandbox | `CARAPACE_SANDBOX_` | `CARAPACE_SANDBOX_RUNTIME`, `CARAPACE_SANDBOX_K8S_NAMESPACE`, `CARAPACE_SANDBOX_PROXY_ALLOWED_NETWORKS` |
| builder | `CARAPACE_BUILDER_` | `CARAPACE_BUILDER_URL`, `CARAPACE_BUILDER_CACHE_URL`, `CARAPACE_BUILDER_TOKEN` |

Session commit settings control how conversation histories are copied into the knowledge repo. No UI, API route or environment variable sets them, so they always have the built-in defaults shown in [quickstart.md](quickstart.md#3-configure-from-settings):

- `sessions.commit.enabled`: master switch for the feature
- `sessions.commit.path_prefix`: subtree inside the knowledge repo where `conversation.json` files are written
- `sessions.commit.autosave_enabled`: enable the background inactivity-based commit sweep
- `sessions.commit.autosave_inactivity_hours`: inactivity threshold before a public session is auto-committed
- `sessions.commit.delete_from_knowledge_on_session_delete`: whether deleting a session also removes its current committed snapshot directory from the knowledge repo

LLM API keys are provided as standard environment variables (`ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`, `OPENROUTER_API_KEY`, etc.) or configured on model rows that support per-row keys.

Credential backends are configured per user under `config.credentials` (part of the user's database row). Sandbox credential requests resolve the session
owner before listing or fetching credentials:

```yaml
users:
  alice:
    config:
      credentials:
        backends:
          personal:
            type: bitwarden
            url: http://127.0.0.1:8087
            basic_auth:
              username: alice
              password: user-specific-random-proxy-password
            expose:
              - "9742101e-68b8-4a07-b5b1-9578b5f88e6f"
```

File credential backends are ignored unless `CARAPACE_ALLOW_FILE_CREDENTIAL_BACKEND=true` is set on the server process.

### Secrets

Global config `Secret` fields, such as OpenAI-compatible and OpenRouter model API keys, support three sources:

```yaml
# Inline value (also accepts a plain string as shorthand)
api_key:
  raw: "my-secret-value"
api_key: "my-secret-value"  # equivalent shorthand

# Environment variable (raises if the variable is not set)
api_key:
  env: OPENAI_API_KEY

# File path (raises if the file does not exist)
api_key:
  file: /run/secrets/openai_api_key
```

Resolution priority: `raw` > `env` > `file`. Exactly one source should be set. `resolve()` returns a `SecretStr` and raises `ValueError` if the configured source is missing.

Secret fields are optional (`Secret | None`). When omitted, the feature that requires the secret is simply unavailable.

Scheduled automations are stored in the database (`automations` table) and managed through `/api/automations` and the web UI; see [automations.md](automations.md).
