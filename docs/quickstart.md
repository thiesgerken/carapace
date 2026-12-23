# Quickstart

This guide walks you through deploying carapace with Docker Compose. For Kubernetes, see [Kubernetes deployment](kubernetes.md). Already have an account? See [Before you chat](before-you-chat.md).

## Prerequisites

- **Git** and **Docker** with the Compose plugin
- An **Anthropic API key** for the default models. For other providers, see [Choosing a provider](#choosing-a-provider).
- Published images support **Linux x64**. Apple Silicon developers use the [native ARM Linux Nix builds](checks-and-releases.md#native-linux-images-on-apple-silicon).
- The skill builder needs unprivileged user namespaces. On hosts that restrict them (including Ubuntu 23.10+), check the [host requirements](builder.md#docker-compose) or run the builder on another machine.

## 1. Create your `.env`

Clone the [repository](https://github.com/thiesgerken/carapace) and work from its root:

```bash
git clone https://github.com/thiesgerken/carapace.git
cd carapace
cp .env.example .env
```

Replace the example values in `.env`. The default setup uses Anthropic for the agent, sentinel and session titles:

```env
CARAPACE_BOOTSTRAP_ADMIN_PASSWORD=pick-a-bootstrap-admin-password
CARAPACE_BUILDER_TOKEN=pick-a-random-builder-token
ANTHROPIC_API_KEY=sk-ant-...
```

If no enabled admin user exists yet, `CARAPACE_BOOTSTRAP_ADMIN_PASSWORD` becomes the bootstrap `admin` user's initial password and must be at least 16 characters long. After startup, normal web UI, REST, WebSocket, and admin access uses username/password login and an HttpOnly session cookie.

`CARAPACE_BUILDER_TOKEN` authenticates the server to the [skill builder](builder.md); any long random string works (`openssl rand -hex 20`).

On Linux, the server runs as `999:999`. Make sure it can write to the host's `./data` and access `/var/run/docker.sock`. For a fresh install with rootful Docker:

```bash
mkdir -m 0700 data
sudo chgrp 999 data
chmod 0770 data
printf 'DOCKER_GID=%s\n' "$(stat -c '%g' /var/run/docker.sock)" >> .env
```

`DOCKER_GID` adds the socket's group to the server process (default `0`). The group needs read and write access to the socket.

## 2. Pull and start

Compose publishes the proxy (`3001:80`) and the direct API (`8321:8321`) on all host interfaces by default. For local-only access, change the two `ports` entries in `docker-compose.yml` to `127.0.0.1:3001:80` and `127.0.0.1:8321:8321`, or bind only the proxy to loopback and remove the API publication.

```bash
docker compose --profile build pull
docker compose up -d
```

This starts:

- **Proxy** at `http://localhost:3001`, serving the frontend and routing `/api` to the backend container internally
- **Redis** for mandatory session-list caching
- **Postgres** as the database, in the `pgdata` volume
- **Skill builder**, which builds skill flakes for the server ([builder](builder.md)); its Nix store lives in the `builder-nix` volume
- **Sandbox image** is pulled with the other images

Check `docker compose logs carapace` for builder warnings at startup.

## 3. Create a user

Open <http://localhost:3001> and log in as `admin` with the `CARAPACE_BOOTSTRAP_ADMIN_PASSWORD` value. Open **Admin** -> **Users** and create your normal user. carapace is multi-user by default: sessions, automations, notification subscriptions, Git remotes, model defaults, and credential backends are owned by the authenticated user.

For scripts, see [creating a user through the admin API](auth.md#creating-users), [session cookies](auth.md#session-cookies) and [API keys](auth.md#api-keys).

### Choosing a provider

With `ANTHROPIC_API_KEY` set, leave the [built-in models](architecture.md#configuration) as they are and go to [your first chat](#4-your-first-chat).

Compose can start without an Anthropic key. If you use another provider, remove the example `ANTHROPIC_API_KEY` line from `.env`. For Gemini set `GOOGLE_API_KEY`, for OpenRouter `OPENROUTER_API_KEY`. If you change `.env` after startup, run `docker compose up -d carapace`.

A key alone does not switch models. As `admin`, add the models to the [catalog under **Admin** -> **Models**](architecture.md#configuration) and select defaults for **agent**, **sentinel** and **title** under **Admin** -> **Defaults** before chatting. An OpenAI-compatible server is added as a [connection](architecture.md#model-connections) with its base URL first. For [ChatGPT subscription models](chatgpt-subscription.md#admin-setup), each user must also [connect their subscription](chatgpt-subscription.md#connecting-a-subscription).

## 4. Your first chat

If you're still signed in as `admin`, choose **Log out** from the account menu. Sign in with your normal account.

1. Open **Skills** from the account menu. Once the builds finish, every enabled skill should show a successful build.
2. Return to chat, click **+** (**New session**) in the sidebar and send:

   > Use the wikipedia skill to search English Wikipedia for Ada Lovelace. Give me the article title and link.

3. The agent should call `read_skill` for `wikipedia` and run `wiki-search` with `--lang en`. If the sentinel asks for approval, review the request. It can list both `de.wikipedia.org` and `en.wikipedia.org` because the skill declares both domains, even though this search only contacts `en.wikipedia.org`.

You should get a link to the [Ada Lovelace article](https://en.wikipedia.org/wiki/Ada_Lovelace). This checks the model, sandbox and a bundled skill without a password manager or a search API key. See [session controls](session-controls.md) for what you can do next.

### Troubleshooting your first run

| Symptom | Look here first | See |
| --- | --- | --- |
| Builder warning at startup | `docker compose logs carapace` | [Builder setup](builder.md#running-it) |
| The Compose builder exits at startup | `docker compose logs builder` | [Host setup](builder.md#docker-compose) |
| One skill fails to build | Its build log under **Skills** | [Builds and retries](skills.md#building-skills) |
| The chat fails or stalls | Session menu, **Debug view**, **Turns** | [Timeline](debug-view.md#turns-tab) and [requests](debug-view.md#using-it) |
| Kubernetes: `password authentication failed` | The Postgres Secret | [Postgres with GitOps](kubernetes.md#database) |
| Kubernetes: `401 Invalid builder token` | The token Secrets in both namespaces | [Builder token](builder.md#kubernetes) |

## Settings and defaults

### Web UI

The frontend listens on 8080 internally. The web UI uses the same origin for frontend and API requests, so it only prompts for username and password on first connect.

Most configuration lives in the web UI:

- **Admin** -> **Models** manages the [connections](architecture.md#model-connections) to model providers with their base URLs and API keys, and the models of each with their reasoning options.
- **Admin** -> **Defaults** manages the platform default model per role, the default session budget, and the compaction settings.
- **Admin** -> **Users** manages local users, roles, passwords, profile fields and enabled/disabled state.
- **Settings** -> **Account** manages each user's default models and budget, ChatGPT subscription for `openai-codex` models ([details](chatgpt-subscription.md)), Git remote, and credential backends.
- **Automations** manages saved automations and schedules.

### Server environment

Set `CARAPACE_IMAGE_TAG` to a matching release or PR tag when you need a version other than `latest`. All images are built with Nix, not Dockerfiles. This Compose file is the production path; for development from source use the [dev stack](development.md#dev-stack), and for locally built images see [testing images locally](development.md#testing-images-locally).

There is no `config.yaml`: operator/bootstrap config comes from environment variables (`CARAPACE_DATA_DIR`, `CARAPACE_DATABASE_URL`, `CARAPACE_AUTH_COOKIE__SECURE`, …) and platform settings live in the database, edited through Settings. The UI keeps write-only secrets out of API responses.

Compose uses `.env` for interpolation. For cookie and notification settings, see the [Compose override example](notifications.md#compose-override).

The Redis URL is the environment variable `CARAPACE_CACHE_REDIS_URL` (Compose sets `redis://redis:6379/0`).

### Platform defaults

On first start, carapace seeds runtime files under `data/` and bootstraps one Git-backed knowledge repo per enabled user under `data/knowledges/<normalized-user>/`. The settings edited under **Models** and **Defaults** have this shape (shown as YAML):

```yaml
agent:
  model: anthropic:claude-sonnet-4-6
  sentinel_model: anthropic:claude-haiku-5-5
  title_model: anthropic:claude-haiku-5-5
  # Optional defaults for every new session.
  # Omit a field, or set it to 0, to keep that budget unlimited.
  # default_session_budget:
  #   input_tokens: 100000
  #   output_tokens: 50000
  #   cost_usd: 5.00             # billed per token
  #   equivalent_cost_usd: 20.00 # price of everything, subscription usage included
  #   autonomous_tool_calls: 100  # the platform default when the whole block is omitted
```

### Session commits

The session commit flow runs on built-in defaults that no UI, API route or environment variable changes:

```yaml
sessions:
  commit:
    enabled: true
    # Histories are written to data/knowledges/<user>/sessions/YYYY/MM/<session_id>/conversation.json
    path_prefix: sessions
    autosave_enabled: true
    autosave_inactivity_hours: 4
    # Deleting a public session attempts to remove its snapshot. Private sessions skip cleanup.
    delete_from_knowledge_on_session_delete: true
```

Session histories live in the database. The `sessions.commit.*` defaults drive a secondary commit flow into the owning user's knowledge repo so the agent can refer back to past conversations later.

By default the knowledge root is `data/knowledges/`. Each enabled user gets a repo at `data/knowledges/<normalized-user>/`, initialized independently on startup. If a user has a Git remote configured, carapace adds that remote and pulls its configured branch before seeding any missing bootstrap files into that user's repo.

In the web UI, public sessions expose a "Commit to knowledge" action. Private sessions do not. Autosave uses the same privacy rule: only public, inactive sessions are eligible.

## Optional: configure notification delivery

[Enable and test push on one device](notifications.md) or [configure delivery on the server](notifications.md#configuration). The defaults work for local deployments.

## Optional: set up credentials

carapace can fetch credentials from a password manager on demand. By default the sentinel reviews credential requests per `exec` and can escalate them to you. YOLO mode skips that review, not the [automation limits](credentials.md#automation-limits). Credentials are intended to be consumed inside the sandbox (exported by a skill command's wrapper or fetched with `ccred`) and must never be echoed or logged. Two backends are available.

- [File backend](credentials.md#file-backend-local-trusted-users-only): off by default in Compose too. Enable it only if you trust every user to choose files the server can read.
- [Bitwarden or Vaultwarden with the Compose sidecar](credentials.md#bitwarden--vaultwarden-backend-optional)
- [Limit which entries are visible](credentials.md#exposure-controls)

### Test the bundled web skill

[Bind the Brave Search key and enable the skill](credentials.md#bind-a-brave-search-key). Once the build finishes, ask the agent in a new chat to search the web with the `web` skill. A successful `web_search` checks the credential lookup and, with sentinel review on, its approval. Fetching a URL with `web_fetch` doesn't use the key.

## Personalise

Edit the workspace files in your own knowledge repo to shape carapace's behaviour. With the default config, user `alice` would edit files under `data/knowledges/alice/`:

| File          | Purpose                                                   |
| ------------- | --------------------------------------------------------- |
| `SOUL.md`     | Agent personality and communication style                 |
| `USER.md`     | Information about you (name, preferences, context)        |
| `SECURITY.md` | Natural-language security policy (sentinel system prompt) |
| `AGENTS.md`   | Agent behavioural guide                                   |

## Next steps

- [Before you chat: privacy, approvals and stopping the agent](before-you-chat.md)
- [Install a skill from Discover or a URL](skills.md#installing-and-uninstalling) or [write one in your knowledge repo](skill-flakes.md#writing-your-first-skill) (by default under `data/knowledges/<your-user>/skills/`)
- Explore the [architecture](architecture.md) and [security model](security.md)
- Explore [automations.md](automations.md) for scheduled and on-demand automation runs
- [Deploy to Kubernetes](kubernetes.md) with the [Helm chart](../charts/carapace/README.md)
