# Python module map

This map describes the Python modules under `src/carapace/`. It is meant as a navigation aid for contributors; runtime data under `data/` and generated cache folders are not part of this map.

## Top-level package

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
| `model_catalog/` | Clients that read a provider's model list, one module per API, and `record.py` with the `CatalogModel` they all return. |
| `platform_store.py` | Database store for platform settings, model connections and the model catalog.           |
| `prompt_prefix.py` | System prompt prefix shared by the agent, compaction and memory tasks (see [persistent context](persistent-context.md#system-prompt-loading)). |
| `prompt_preview.py` | What every LLM role sends, split into sections with token counts.                        |
| `skills.py`    | The skill list from `skills/flake.lock`.                                                       |
| `skill_usage.py` | When each user last activated each skill, and its database store.                          |
| `spans.py`     | Timing spans of a running turn (`TurnTrace`, `span()`, `attach_sandbox_call`) and the span names clients match on. |
| `usage.py`     | Usage tracking, cost estimation, budget gauges, and LLM request activity records.             |
| `user_defaults.py` | The default models that apply to a user's sessions and memory, and the budget of new sessions.   |
| `usernames.py` | Username normalization.                                                                       |
| `ws_models.py` | WebSocket protocol models and client-message parser.                                          |

## Agent package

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

## Credentials package

| Module                     | Responsibility                                              |
| -------------------------- | ----------------------------------------------------------- |
| `credentials/__init__.py`  | Credential registry facade and builder exports.             |
| `credentials/bitwarden.py` | Bitwarden backend using a running `bw serve` API.           |
| `credentials/file.py`      | File-backed credential backend for local/dev secrets.       |
| `credentials/oauth.py`     | OAuth state in the vault: refreshes it, hands sandboxes only the access token. |
| `credentials/protocol.py`  | Backend protocols and shared credential backend types.      |
| `credentials/registry.py`  | Multi-backend credential registry and backend construction. |

## Database package

| Module                 | Responsibility                                                           |
| ---------------------- | ------------------------------------------------------------------------ |
| `database/__init__.py` | Re-exports the declarative base, engine factory and migration runner.    |
| `database/base.py`     | Declarative base and the JSON/UTC column types.                          |
| `database/engine.py`   | Database URL resolution (SQLite or Postgres), engine and session factory, Alembic migrations. |
| `database/models.py`   | ORM tables for users, sessions, automations and their runs, notifications, API keys, platform settings, and memory. |
| `database/cli.py`      | Command that upgrades the schema.                                        |
| `database/alembic/`    | Alembic migrations.                                                      |

## Git package

| Module            | Responsibility                                                           |
| ----------------- | ------------------------------------------------------------------------ |
| `git/__init__.py` | Git integration facade.                                                  |
| `git/flake_lock.py` | Plain-text summary of the inputs a push changes in a `flake.lock`, for the sentinel. |
| `git/http.py`     | Sandbox-facing Git Smart HTTP backend wrapper around `git http-backend`. |
| `git/pre_receive.py` | The pre-receive hook, run standalone by Git with only the standard library. |
| `git/store.py`    | Knowledge repo initialization, commit/push/pull, and hook management.    |

## Memory package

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

## Models package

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

## Notifications package

| Module                      | Responsibility                                                    |
| --------------------------- | ----------------------------------------------------------------- |
| `notifications/__init__.py` | Package marker only.                                              |
| `notifications/models.py`   | Web push subscription, preference, delivery, and presence models. |
| `notifications/presence.py` | Short-lived active-client presence registry.                      |
| `notifications/router.py`   | Notification dispatch and clear-routing logic.                    |
| `notifications/sender.py`   | Web Push sender implementation.                                   |
| `notifications/store.py`    | Notification subscription persistence in the database.            |
| `notifications/vapid.py`    | VAPID key generation, loading, and public-key derivation.         |

## Sandbox package

| Module                         | Responsibility                                                                             |
| ------------------------------ | ------------------------------------------------------------------------------------------ |
| `sandbox/__init__.py`          | Sandbox package namespace.                                                                 |
| `sandbox/destinations.py`      | Which addresses the session proxy may connect a sandbox to (internal-destination block and allowlist). |
| `sandbox/egress_check.py`      | Each sandbox checks before use that it cannot reach the internet or resolve names except through its proxy. |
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

## Builder package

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

## Security package

| Module                       | Responsibility                                                                    |
| ---------------------------- | --------------------------------------------------------------------------------- |
| `security/__init__.py`       | Records tool calls; evaluates domains, credentials, up-front requests and pushes. |
| `security/context.py`        | Session security state, action log entries, approval records, and callback types. |
| `security/sentinel.py`       | LLM-powered sentinel agent and persistent shadow conversation handling.           |

## Server package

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
| `server/platform_settings.py` | Admin routes for model connections with their keys, the model catalog and the platform defaults.                                      |
| `server/platform_config.py` | Puts a changed agent config into effect: saves it and hands it to the running server and its sessions. |
| `server/model_catalogs.py` | Picks the client, address and key to read the model list of a connection, and sorts connections and models for every list. |
| `server/catalog_sync.py` | Daily and on-demand sync of the models with what their providers list. |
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
| `server/validation_errors.py` | Answers to requests that don't match their route's model, without the submitted values. |
| `server/websocket.py`     | Chat WebSocket route and `WebSocketSubscriber`.                                                                                       |

## Session package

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

## Bundled skill modules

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
