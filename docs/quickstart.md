# Quickstart

This guide walks you through deploying carapace with Docker Compose. For Kubernetes, see [Kubernetes deployment](kubernetes.md). Already have an account? See [Before you chat](before-you-chat.md).

## Prerequisites

- **Git** and **Docker** with the Compose plugin
- An **Anthropic API key** for the default models. For other providers, see [Choosing a provider](#choosing-a-provider).
- Published images support **Linux x64**. Apple Silicon developers use the [native ARM Linux Nix builds](development.md#native-linux-images-on-apple-silicon).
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
CARAPACE_TOKEN=pick-a-bootstrap-admin-password
CARAPACE_BUILDER_TOKEN=pick-a-random-builder-token
ANTHROPIC_API_KEY=sk-ant-...
```

If no enabled admin user exists yet, `CARAPACE_TOKEN` becomes the bootstrap `admin` user's initial password and must be at least 16 characters long. After startup, normal web UI, REST, WebSocket, and admin access uses username/password login and an HttpOnly session cookie.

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

Open <http://localhost:3001> and log in as `admin` with the `CARAPACE_TOKEN` value. Open **Admin** -> **Users** and create your normal user. carapace is multi-user by default: sessions, automations, notification subscriptions, Git remotes, model defaults, and credential backends are owned by the authenticated user.

### Choosing a provider

With `ANTHROPIC_API_KEY` set, leave the [built-in models](architecture.md#configuration) as they are and go to [your first chat](#4-your-first-chat).

Compose can start without an Anthropic key. If you use another provider, remove the example `ANTHROPIC_API_KEY` line from `.env`. For Gemini set `GOOGLE_API_KEY`, for OpenRouter `OPENROUTER_API_KEY`. If you change `.env` after startup, run `docker compose up -d carapace`.

A key alone does not switch models. As `admin`, add the models to the [catalog under **Admin** -> **Models**](architecture.md#configuration) and select defaults for **agent**, **sentinel** and **title** before chatting. For an OpenAI-compatible server, set its base URL on the model. For [ChatGPT subscription models](chatgpt-subscription.md#admin-setup), each user must also [connect their subscription](chatgpt-subscription.md#connecting-a-subscription).

## 4. Your first chat

If you're still signed in as `admin`, choose **Log out** from the account menu. Sign in with your normal account.

1. Open **Skills** from the account menu. Once the builds finish, every enabled skill should show a successful build.
2. Return to chat, click **+** (**New session**) in the sidebar and send:

   > Use the wikipedia skill to search English Wikipedia for Ada Lovelace. Give me the article title and link.

3. The agent should call `read_skill` for `wikipedia` and run `wiki-search` with `--lang en`. If the sentinel asks for approval, review the request. It can list both `de.wikipedia.org` and `en.wikipedia.org` because the skill declares both domains, even though this search only contacts `en.wikipedia.org`.

You should get a link to the [Ada Lovelace article](https://en.wikipedia.org/wiki/Ada_Lovelace). This checks the model, sandbox and a bundled skill without a password manager or a search API key. See [session controls](sessions.md#session-modes-and-controls) for what you can do next.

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

### Creating users through the API

You can also create users through the admin API after logging in and storing the session cookie:

```bash
python3 -c 'import getpass, json; print(json.dumps({"username": "admin", "password": getpass.getpass("Admin password: ")}))' |
  curl -fsS -c carapace.cookies http://localhost:3001/api/auth/login \
    -H "Content-Type: application/json" -d @-

curl -X POST http://localhost:3001/api/admin/users \
  -b carapace.cookies \
  -H "Content-Type: application/json" \
  -d '{"username":"alice","password":"change-me","display_name":"Alice"}'
```

See [auth.md](auth.md) for users, the admin API, and session-cookie behavior.

### Web UI

The frontend listens on 8080 internally. The web UI uses the same origin for frontend and API requests, so it only prompts for username and password on first connect.

Most configuration lives in the web UI:

- **Admin** -> **Models** manages the model catalog, platform default agent/sentinel/title models, OpenAI-compatible base URLs, OpenRouter API keys, reasoning options, and default session budget.
- **Admin** -> **Users** manages local users, roles, passwords, profile fields and enabled/disabled state.
- **Settings** -> **Account** manages each user's default models and budget, ChatGPT subscription for `openai-codex` models ([details](chatgpt-subscription.md)), Git remote, and credential backends.
- **Automations** manages saved automations and schedules.

### Server environment

Set `CARAPACE_IMAGE_TAG` to a matching release or PR tag when you need a version other than `latest`. All images are built with Nix, not Dockerfiles. This Compose file is the production path; for development from source use the [dev stack](development.md#dev-stack), and for locally built images see [testing images locally](development.md#testing-images-locally).

There is no `config.yaml`: operator/bootstrap config comes from environment variables (`CARAPACE_DATA_DIR`, `CARAPACE_DATABASE_URL`, `CARAPACE_AUTH_COOKIE__SECURE`, …) and platform settings live in the database, edited through Settings. The UI keeps write-only secrets out of API responses.

Compose uses `.env` for interpolation. The supplied `docker-compose.yml` does not pass cookie or notification settings through to the server. To set them, create `docker-compose.override.yml` alongside it, for example:

```yaml
services:
  carapace:
    environment:
      CARAPACE_NOTIFICATIONS_DEFAULT_PREFERENCES__UNATTENDED_TURN_COMPLETED: "true"
      # Only when serving the UI over HTTPS:
      # CARAPACE_AUTH_COOKIE__SECURE: "true"
```

Run `docker compose up -d carapace` to recreate the server with the changed environment.

The Redis URL is the environment variable `CARAPACE_CACHE_REDIS_URL` (Compose sets `redis://redis:6379/0`).

### Platform defaults

On first start, carapace seeds runtime files under `data/` and bootstraps one Git-backed knowledge repo per enabled user under `data/knowledges/<normalized-user>/`. The platform defaults edited under **Models** have this shape (shown as YAML):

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
  #   equivalent_cost_usd: 20.00 # list price, subscription usage included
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

Full backend behavior and API details live in [notifications.md](notifications.md).

carapace can auto-generate a VAPID keypair on startup and reuse it from `data/notifications/vapid_private_key.pem` if you do not configure one explicitly.

Notification delivery is on by default and configured through `CARAPACE_NOTIFICATIONS_*` environment variables, with `__` for nested keys (e.g. `CARAPACE_NOTIFICATIONS_DEFAULT_PREFERENCES__UNATTENDED_TURN_COMPLETED=true`). The settings and their defaults:

```yaml
notifications:
  enabled: true
  presence_ttl_seconds: 60
  subscription_ttl_days: 30
  # Optional. If omitted, carapace generates and persists a private key automatically.
  # vapid_private_key: "<private-key-pem>"
  # Optional. Defaults to "mailto:carapace@localhost".
  # vapid_subject: "mailto:you@example.com"
  send_timeout_seconds: 10
  retry_attempts: 2
  retry_backoff_seconds: 1.0
  max_payload_bytes: 4096
  delivery_ttl_seconds: 600
  default_preferences:
    escalation_pending: true
    session_foreground: true
    attended_turn_completed: true
    unattended_turn_completed: false
    unattended_turn_failed: true
```

Notes:

- If `vapid_private_key` is omitted, carapace generates one on startup and reuses it from `data/notifications/vapid_private_key.pem` on later restarts.
- If `vapid_subject` is omitted, carapace uses `mailto:carapace@localhost`.
- The public key is derived from the private key and exposed through `/api/config/vapid-public-key`.
- Delivery also requires at least one client subscription registered through the `/api/notifications/*` endpoints.
- Notification subscriptions are grouped by the authenticated username.

## Optional: set up credentials

carapace can fetch credentials from a password manager on demand. By default the sentinel reviews credential requests per `exec` and can escalate them to you. YOLO mode skips that review, not the [automation limits](credentials.md#automation-limits). Credentials are intended to be consumed inside the sandbox (exported by a skill command's wrapper or fetched with `ccred`) and must never be echoed or logged. Two backends are available.

### File backend (local trusted users only)

The file backend is disabled by default because its configured path is read by the server process. Only enable it with
`CARAPACE_ALLOW_FILE_CREDENTIAL_BACKEND=true` when the users who can influence credential backend config are
trustworthy.

Create a `.env`-format secrets file:

```bash
echo "github-token=ghp_xxxxxxxxxxxx" > data/secrets.env
echo "smtp-password=myapppassword" >> data/secrets.env
```

Add the backend in **Settings** -> **Account** -> **Credentials**. The equivalent backing user config is:

```yaml
users:
  alice:
    config:
      credentials:
        backends:
          dev:
            type: file
            # path defaults to <data_dir>/secrets.env
```

Credentials are accessible as `dev/github-token`, `dev/smtp-password`, etc.

### Bitwarden / Vaultwarden backend (optional)

This uses a `bw serve` sidecar container that shares the server's network namespace. carapace never sees your vault credentials — they stay in the sidecar.

1. Add your Bitwarden credentials to `.env`:

```env
# Optional. Empty means US cloud; the sidecar applies that once via `bw config server bitwarden.com`,
# records it under $BW_DATA_DIR/carapace-state/ (Compose mounts a named volume on /var/lib/bitwarden-cli), and only
# runs logout + `bw config server` again if you change this value. EU / self-hosted: set explicitly.
# BW_SERVER_URL=

BW_EMAIL=you@example.com
BW_CLIENTID=user.xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
BW_CLIENTSECRET=xxxxxxxxxxxxxxxxxxxx
BW_MASTER_PASSWORD=your-master-password
```

`BW_EMAIL` is required when using password login (no API key). `BW_CLIENTID` and `BW_CLIENTSECRET` are API keys generated in the Bitwarden web UI (Account Settings → Keys). Use them if your account has 2FA — password-only login would prompt for a TOTP code, which cannot work non-interactively in the sidecar.

If the logs show password login but you intended API key login, both `BW_CLIENTID` and `BW_CLIENTSECRET` must be non-empty in the environment Compose sees (check `.env` spelling and that variables are not commented out).

Self-hosted **Vaultwarden 1.35.5 or newer** is required for API-key login with the bundled Bitwarden CLI 2026.4.2. Older servers can fail with `TypeError: ... toWrappedAccountCryptographicState`; upgrade Vaultwarden (see [vaultwarden#6912](https://github.com/dani-garcia/vaultwarden/issues/6912)).

2. Start the sidecar:

```bash
docker compose up -d --scale bw=1
```

Startup messages from the entrypoint go to the **`bw` container** — use `docker compose logs -f bw` (not only `carapace`). Without a TTY, stdout is often block-buffered and lines can appear late or only after exit; this stack allocates a TTY for `bw` and logs progress to stderr so `docker compose logs` shows them as they run. The `bitwarden-cli-data` volume keeps Bitwarden CLI login/device state and the cached server URL across container recreation; removing that volume applies `BW_SERVER_URL` from scratch on the next start.

**Existing Compose installs:** the Bitwarden container runs as UID/GID 999. If its named volume was created by the root-running image, stop the stack with `docker compose down`, then remove only `<project>_bitwarden-cli-data` with `docker volume rm <project>_bitwarden-cli-data` once, or change that volume's ownership to `999:999`. This cache contains login/session state, not the vault itself. Recreating it triggers a login and may send one “new login” email. Do not use `docker compose down -v`, which would also delete the database volume.

3. Add the backend in **Settings** -> **Account** -> **Credentials**. The equivalent backing user config is:

```yaml
users:
  alice:
    config:
      credentials:
        backends:
          personal:
            type: bitwarden
            # url defaults to http://127.0.0.1:8087
            basic_auth:
              username: alice
              password: user-specific-random-proxy-password
```

Credentials are accessible by their Bitwarden UUID: `personal/9742101e-68b8-4a07-b5b1-...`. Look up UUIDs in the Bitwarden web UI or via `bw list items`.

### Exposure control

By default, all credentials in a backend are accessible (subject to sentinel + user approval). To restrict which credentials carapace can see, set expose/hide rules in **Settings** -> **Account** -> **Credentials**. The equivalent backing user config is:

```yaml
users:
  alice:
    config:
      credentials:
        backends:
          personal:
            type: bitwarden
            basic_auth:
              username: alice
              password: user-specific-random-proxy-password
            expose: # allowlist — only these UUIDs are accessible
              - "9742101e-68b8-4a07-b5b1-9578b5f88e6f"
              - "a1b2c3d4-e5f6-7890-abcd-ef1234567890"
            # OR:
            # hide:  # blocklist — these UUIDs are excluded
            #   - "deadbeef-..."
```

### Test the bundled web skill

To check the credential flow too, try a web search.

The bundled `web` skill uses Brave Search by default. Its credential slot `BRAVE_API_KEY` needs a binding to the entry that holds your key, which carapace hands to the skill as `BRAVE_API_KEY` when it runs.

If you use the file backend, add the key to your secrets file:

```bash
echo "brave-api-key=your-brave-search-api-key" >> data/secrets.env
```

With a file backend named `vault`, leave `path` unset: the default `secrets.env` is relative to the server's data directory (`./data/secrets.env` on the host). The key is `vault/brave-api-key`. Bind the slot to it in `skills/config.json` of your knowledge repo and turn the skill on there by dropping its `"enable": false`: `{"web": {"credentials": {"BRAVE_API_KEY": "vault/brave-api-key"}}}`.

You can get a Brave Search API key at <https://brave.com/search/api/>.

Once that is in place, ask the agent to search the web with the `web` skill. If the search succeeds, you have verified the credential lookup and its approval.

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
