# Architecture

This document describes carapace's high-level architecture, component responsibilities, data flow, deployment model, and configuration.

## Compact overview

```mermaid
---
config:
  flowchart:
    rankSpacing: 26
---
flowchart TD
    WebUI["Web UI (Next.js)"] <--> Server[FastAPI server]
    Server <--> Sandbox[Sandbox]
    Sandbox --> Proxy[HTTP proxy]
    Proxy --> Sentinel[Sentinel]
```

The server runs the session engine and the agent loop. The agent runs commands and works on files in a sandbox (a Docker container or Kubernetes pod) with a clone of the user's knowledge repo. The HTTP proxy asks the sentinel to review new domain requests.

See the [detailed diagram](#detailed-diagram) for the full set of connections, or the [Python module map](python-module-map.md) for the source files.

## Data flow example

This sequence shows what happens when a user asks: "Search the web for Python 3.14 release notes." It assumes the [web skill](quickstart.md#test-the-bundled-web-skill) is enabled and its Brave Search credential is bound.

1. The web frontend sends the message over REST. The session engine starts the agent loop.
2. The Pydantic AI agent reads the `web` skill. The tool call goes into the action log without a review. Reading the skill puts its commands on the sandbox's `PATH`.
3. The agent runs `web_search`. Before the search, the command asks for `api.search.brave.com` and the credential bound to `BRAVE_API_KEY`. The sentinel allows both in this example.
4. The sandbox connects through the HTTP proxy. The approval holds for this `exec`. The agent gets the results and streams its summary back to the web frontend over the WebSocket.

See the [request sequence](#request-sequence) for the individual calls.

## Component responsibilities

```mermaid
flowchart TD
    WebUI["Web UI (Next.js)"] -->|"REST + WebSocket"| Server["FastAPI Server"]

    Server --> Engine[Session Engine]
    Engine --> Agent[Pydantic AI Agent]
    Engine --> Security[Security Module]
    Security --> ActionLog["Action log (tool calls, unreviewed)"]
    Security --> Sentinel["Sentinel Agent (LLM)"]
    Sentinel --> Gate["Approval Gate → subscribers"]

    Agent --> Skills[Skill Catalog]
    Agent -->|"exec, file ops"| Sandbox["Sandbox Container\n(Docker or K8s pod)"]
    Sandbox -->|"outbound traffic"| Proxy[HTTP Proxy]
    Proxy --> Sentinel
    Engine --> Knowledge["Git-backed knowledge repo"]
```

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
| `move_session` | Move the session into the user's foreground (with a reason) or into the background ([session-controls.md](session-controls.md#foreground-and-background)) |

The agent persists its changes to workspace files and skills with `git commit` + `git push` inside the sandbox. A pre-receive hook sends sandbox pushes to the security sentinel unless the session is in YOLO mode. The server's own commits (session archives, the memory mirror, bootstrap seeding) and the ones a user makes in the UI, such as [applying a skill update](skills.md#updates), go in without that review: they do not come from the agent.
`read_skill` activates a skill for the current session. Its built commands join `PATH` unless [command names collide](sandbox.md#skill-commands-on-path). They ask for the domains and credentials they declare when they start (`cgate`, `ccred`), with sentinel review per `exec` by default (see [skills.md](skills.md)).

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

## Deployment

carapace runs as a Docker container with the Docker socket mounted (to orchestrate sandbox containers), alongside a Next.js web frontend.

[`docker-compose.yml`](../docker-compose.yml) runs the server, frontend, a Traefik reverse proxy, Postgres, Redis, the Bitwarden CLI and the [skill builder](builder.md) (`builder-init` and `builder`); the server orchestrates sandbox containers on the internal `carapace-sandbox-<instance>` network (see [instances](sandbox.md#instances)).

For Kubernetes deployments, the Docker socket is replaced by in-cluster Kubernetes API access — see [kubernetes.md](kubernetes.md).

The `$CARAPACE_DATA_DIR` environment variable (defaults to `./data`) points to the runtime data directory. Runtime state — the SQL database (when using SQLite), auth secret, session files, notification state — lives there. There is no `config.yaml`: operator config comes from env vars and platform config from the database. Git-backed knowledge state lives under a per-user root at `data/knowledges/<normalized-user>/` in the default setup. Session owner determines which repo, skills tree, archive path, and sandbox clone URL are used.

## Configuration

Platform configuration (model catalog, agent/sentinel/title defaults, session budget) is stored in the **database** (`model_connections`, `models` and `platform_settings` tables) and edited from **Admin** -> **Models** (the catalog, `/api/admin/platform/models`) and **Admin** -> **Defaults** (everything else, `/api/admin/platform/defaults`). Each tab saves only its own part. A model that a role uses can be neither removed nor disabled until the role points to another one. The built-in default model shape:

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

Admins can update connections and their keys, the model catalog, platform defaults, and default session budget from the web UI. Users can override the default agent, sentinel, and title models plus their own default session budget from **Settings** -> **Account**. The own default models apply to every session that has no model selected for the role, also to existing ones and to those of automations; without an own default, the platform's applies. A session stores only what was selected in it, and `/model reset` removes that. Older sessions can hold a copy of the defaults from their start, which counts as a selection. The own default budget applies to new sessions only. In a session's details, the agent and sentinel model can be linked, so that changing one changes both. When a session is opened, the link is on only if the defaults for both are the same model.

### Model connections

A **connection** is one endpoint plus one credential. Every model belongs to exactly one and has no endpoint or key of its own, so a new key or URL applies to all its models at once, without a restart. **Admin** -> **Models** groups the models by connection.

| Type | Base URL | Without a key of its own |
| --- | --- | --- |
| LiteLLM, OpenAI-compatible | required | no key is sent, not even one from the environment |
| OpenAI | | `OPENAI_API_KEY` |
| Anthropic | | `ANTHROPIC_API_KEY` |
| Google AI Studio | | `GOOGLE_API_KEY` or `GEMINI_API_KEY` |
| Google Vertex | | Google Cloud credentials (`GOOGLE_APPLICATION_CREDENTIALS`, `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION`) |
| OpenRouter | | `OPENROUTER_API_KEY` (`OPENROUTER_APP_URL` and `OPENROUTER_APP_TITLE` are read as well) |
| ChatGPT subscription | | takes no key: every user connects their own account, see [chatgpt-subscription.md](chatgpt-subscription.md) |

- **Key**: a value stored in the database, the name of an environment variable, or the path of a file on the server (see [Secrets](#secrets)). The API never returns a stored value, only that there is one. When the scheme, host or port of the base URL changes, the key has to be entered again, so that it never goes to another server unnoticed.
- **Base URL**: without a user name or password. Migrated ones that have them keep working until the connection is edited.
- **API**: OpenAI, LiteLLM and OpenAI-compatible connections use Chat Completions or the Responses API. The default is Responses for OpenAI and Chat Completions for the other two.
- **Prefix**: identifies the connection and starts the ID of every new model, `<prefix>:<provider's name>`. It is unique and fixed.
- **Fixed after creation**: a connection's prefix and type, and a model's ID, connection and provider's name. Roles, sessions, automations and stored usage refer to the ID. The one exception is switching between LiteLLM and OpenAI-compatible, which are priced the same way.
- **Disabling** a connection keeps it with its key and models, for a server that isn't always on or a key that is missing for now. carapace doesn't contact the provider then: no sync, no model list, and no request to its models. An agent turn that is already running still finishes with its model, so stop it if the provider must not be contacted any more. The models count as disabled, whatever their own setting is, and that setting applies again once the connection is enabled, which also syncs it. No models can be added meanwhile. Disabling is refused while a role uses one of the models.
- **Removing** a connection removes its models. That is refused while a role uses one of them.

The page lists the connection first whose models are used most by the [default roles](#configuration), then the unused ones by name, and the disabled ones last. A model counts once, however many roles use it. Within a connection, the cheapest model comes first: by the shown price for input, then for output, then by name. Models without a known price come last. `GET /api/models` and the user settings have the same order, so every model picker does too.

**Model pickers.** A picker groups the models by connection, with the prefix as heading, and shows the provider's name of a model only if the ID doesn't say it. A migrated model whose ID starts differently is in its connection's group too. For that, users get the prefix of a model's connection from the API, and nothing else about the connection. The choice of no model always names the model that applies then: "Platform default" the platform's, and "Default" the user's own. Which one it is comes from the server (`effective_default_models` in the user settings).

**What the provider reports.** For a connection with a model list, new models are picked from that list, and nothing is ever added automatically. A model stores only the settings that an admin changed. Everything else follows the provider: context window, vision and the thinking levels on offer. The provider's record is stored with the model and is updated by every sync and whenever models are added to the connection. Anything it doesn't report counts as unknown, not as unsupported: the context window is then taken as 200k tokens, and image input is off until an admin turns it on.

| Type | Model list | Reported |
| --- | --- | --- |
| LiteLLM | `GET /model_group/info` next to `/v1`, only the models that the key may use | kind, context window, vision, tools, thinking levels, price. Usually nothing for self-hosted models |
| OpenAI | `GET /v1/models` | names only. Embedding, image and speech models are listed with the chat models, as unknown |
| Anthropic | `GET /v1/models` | context window, vision, thinking levels, whether thinking can be turned off |
| Google AI Studio | `GET /v1beta/models` | kind, context window, thinking. Some image and speech models look like chat models |
| OpenRouter | `GET /api/v1/models/user`, the models that the key may use | whether it can chat, context window, vision, tools, thinking levels, whether thinking can be turned off, price |
| OpenAI-compatible | `GET /v1/models` | names only, except for the three below |
| vLLM (as OpenAI-compatible) | the same | context window |
| llama.cpp (as OpenAI-compatible) | the same | the context window that the server allows, vision of a loaded model |
| LM Studio (as OpenAI-compatible) | also `GET /api/v1/models` | kind, context window (of the loaded instance if there is one), vision, tools, thinking levels |
| ChatGPT subscription | `GET /models` of the Codex backend, with the logins of the connected users, see [chatgpt-subscription.md](chatgpt-subscription.md#model-catalog) | context window, vision, thinking levels |
| Google Vertex, other providers | none, the provider's name of a model is typed in | |

**Price.** The models list, the dialog that adds models and every model picker show what 1M input and output tokens cost. The price that the provider reports comes first. If it reports none, carapace shows its own [list price](budgets-and-cost.md#actual-and-equivalent-cost), marked with "~". This estimate isn't stored. For a ChatGPT connection this is always such a list price, since users pay with their subscription. Higher rates for long requests are left out. LiteLLM reports 0 for input and output when it knows no price, so that counts as none, and a model that is really free shows the estimate or nothing. On OpenRouter, routers and models that are billed only per request have no price. Cost and budgets [use the same price](budgets-and-cost.md#actual-and-equivalent-cost), and also take the discount for cached input and higher rates for long requests into account.

The list is read from where the requests go. `OPENAI_BASE_URL`, `ANTHROPIC_BASE_URL` and `GOOGLE_GEMINI_BASE_URL` in the server's environment redirect both.

Adding a connection with a model list fails if the list can't be read, e.g. because of a wrong URL or key. ChatGPT is the exception: it can be added before any user has connected.

**Thinking.** pydantic-ai adapts a chosen setting to the model, by its name. On OpenAI's own API, it leaves the setting out for models that can't reason, and moves it to a level that the model has: "Off" for `gpt-5` goes out as `minimal`. A LiteLLM or OpenAI-compatible connection has other names, so carapace sends the setting there exactly as chosen, unless the name is that of one of OpenAI's reasoning models. "Off" goes out as `reasoning_effort: none`, which LiteLLM, vLLM and llama.cpp understand. A model that can't turn thinking off then thinks as little as possible or rejects the request, depending on the server.

Without a setting, a model on a LiteLLM or OpenAI-compatible connection thinks as its provider decides, again except for the names of OpenAI's reasoning models. On all other connections, carapace asks for thinking.

**Older Claude models behind a proxy**, those with a thinking budget such as Haiku 4.5, work only partly with a level set:

- As sentinel and for memory they don't work at all, whatever the proxy's settings are. Both force a tool call in every request, which Anthropic rejects while the model thinks.
- As agent, they reject tool results that come without their thinking blocks, and the OpenAI API has no field for those. With `modify_params: true`, LiteLLM turns thinking off for such a request instead.

Leave them on "Default", or connect Anthropic directly.

Several models can use the same provider model with different settings, e.g. one with thinking off. The ID of such a **variant** gets a suffix: `<prefix>:<provider's name>-<suffix>`. A model can't be disabled or removed while a role uses it.

**Catalog sync**: carapace reads the model lists of all enabled connections that have one at startup, then once a day, when a connection is saved, and on demand. A sync updates what the provider says about each model, which applies to every setting that an admin left empty. It never adds or removes a model. An instance that still runs on the built-in models is not synced by itself: that starts once an admin saves something under **Models** or **Defaults**, or once a sync that they start themselves finds something new about a model.

- A model that the provider listed before but no longer does is **gone**: users can't select it any more, but roles, sessions and automations that use it keep it, and requests still go out. It comes back as soon as a sync lists it again.
- A model that was never listed is left alone. Providers accept names that they don't list, such as aliases or what a proxy's wildcard route matches. So is one that was added while the provider was answering.
- llama.cpp may leave out the context window of a model that it hasn't loaded. If it says that a model isn't loaded, a sync keeps what an earlier one found and the new list leaves out. From every other provider, a value that is no longer reported becomes unknown.
- A failed sync changes no model. The connection keeps the time of its last successful sync and records since when it is unreachable and why.
- An empty list marks nothing as gone: a proxy can answer before it has loaded its models. For ChatGPT, a model is only gone if the list could be read for every connected user, because [each plan has its own](chatgpt-subscription.md#model-catalog).
- Running sessions keep their prompt cache: nothing in the system prompt or the tool definitions depends on what a provider reports.

Routes under `/api/admin/platform`: `GET /models` (the connections with their models), `POST /models` (adds models to a connection, all or none), `PUT` and `DELETE /models/{id}`, `POST /connections`, `PUT` and `DELETE /connections/{prefix}`. Each answers with the new catalog, and a `PUT` replaces all settings it covers. `GET /connections/{prefix}/catalog` reads the provider's model list, and `POST /connections/{prefix}/sync` syncs the connection. For a provider with a model list, the answer to `POST /connections` also has that list as `offered`. In both lists and for each stored model, `estimated_price` is the list price, and null if the provider reports a `price`. Slashes in an ID or prefix need no encoding in the path, other special characters do. Users only see a model's ID, provider, settings and price (`GET /api/models`), never its endpoint.

Migration 0037 built the connections from the endpoints and keys that models had before: models with the same provider API, URL and key share one, and all model IDs stayed as they were. The prefix is the one that the IDs share, otherwise the host of the base URL, otherwise the provider. A LiteLLM proxy became an "OpenAI-compatible" connection, since the two look the same, and can be switched by hand. Models of any other provider, such as `groq`, are in connections of type "Other". Those take their credentials from the environment and can't be added in the UI.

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

Session commit settings control how conversation histories are copied into the knowledge repo. No UI, API route or environment variable sets them, so they always have the built-in defaults shown in [quickstart.md](quickstart.md#session-commits):

- `sessions.commit.enabled`: master switch for the feature
- `sessions.commit.path_prefix`: subtree inside the knowledge repo where `conversation.json` files are written
- `sessions.commit.autosave_enabled`: enable the background inactivity-based commit sweep
- `sessions.commit.autosave_inactivity_hours`: inactivity threshold before a public session is auto-committed
- `sessions.commit.delete_from_knowledge_on_session_delete`: whether deleting a public session attempts to remove its current snapshot from the knowledge repo (see [privacy model](sessions.md#privacy-model))

LLM API keys are provided as standard environment variables (`ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`, `OPENROUTER_API_KEY`, etc.) or configured on a [connection](#model-connections).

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
            url: http://carapace-bitwarden-alice
            basic_auth:
              username: alice
              password: user-specific-random-proxy-password
            expose:
              - "9742101e-68b8-4a07-b5b1-9578b5f88e6f"
```

Here Alice has her own authenticated vault proxy. The [Compose sidecar](credentials.md#bitwarden--vaultwarden-backend-optional) instead shares one vault among all users.

[File credential backends](credentials.md#file-backend-local-trusted-users-only) require `CARAPACE_ALLOW_FILE_CREDENTIAL_BACKEND=true` on the server process.

### Secrets

Global config `Secret` fields, such as the API key of a model connection, support three sources:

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

## Detailed diagram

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

## Request sequence

The individual calls in the [web search example](#data-flow-example):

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
    Frontend->>Engine: POST /api/sessions/{id}/messages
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
