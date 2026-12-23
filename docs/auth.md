# Authentication

carapace uses database-backed users and HttpOnly session cookies for the web UI, REST, WebSocket API, and admin API. Scripts and integrations can use [API keys](#api-keys) instead. `CARAPACE_BOOTSTRAP_ADMIN_PASSWORD` is only used as the initial password for the bootstrap `admin` user when no enabled admin user exists yet.

For [scripting and API access](#scripting-with-the-http-api), use a scoped [API key](#api-keys). For the first account, see [Creating Users](#creating-users).

## Storage

Auth state lives in the database (`CARAPACE_DATABASE_URL`) and one file:

| Location                                 | Purpose                                                           |
| ---------------------------------------- | ----------------------------------------------------------------- |
| `users` table                            | Stable local users, password hashes, roles, and per-user `config` |
| `deleted_usernames` table                | Permanently reserved names of deleted accounts                   |
| `auth_sessions` table                    | Server-side session records used for logout and revocation        |
| `$CARAPACE_DATA_DIR/auth/session_secret` | HMAC signing secret for browser session JWT cookies               |

One user row looks like this (shown as YAML):

```yaml
alice:
  password_hash: "$argon2id$v=19$..."
  enabled: true
  token_version: 1
  display_name: Alice
  email: alice@example.com
  roles: []
  created_at: "2026-05-24T12:00:00Z"
  updated_at: "2026-05-24T12:00:00Z"
  password_changed_at: "2026-05-24T12:00:00Z"
  last_login_at: null
  config:
    credentials:
      backends:
        vault:
          type: bitwarden
          url: http://carapace-bitwarden-alice
          basic_auth:
            username: alice
            password: user-specific-random-proxy-password
    git: {}
    default_models:
      agent: anthropic:claude-sonnet-4-6
      sentinel: anthropic:claude-haiku-5-5
      title: anthropic:claude-haiku-5-5
    budgets: {}
```

Choose a lowercase username for each account. [Deleted usernames cannot be reused](#owned-data).
Per-user credential backend secrets are stored in the user's `config` column; API responses redact backend proxy passwords, and updates
that omit an existing proxy password keep the stored value.

## Creating Users

Set `CARAPACE_BOOTSTRAP_ADMIN_PASSWORD` to a random bootstrap password in the server environment, then start the server. If the database does not contain any enabled user with the `admin` role, carapace creates an `admin` user with this password. The password must be at least 16 characters long. If it is missing or too short while the bootstrap user is needed, the server exits and prints a suggested 24-character replacement.

If the `admin` account was [deleted](#owned-data), the bootstrap account is called `admin-2`, or `admin-3` if that name is taken too, and so on. It starts empty and gets nothing from the old account. The server log names the account to log in with. If the database doesn't know the name but `knowledges/<name>` exists, the server doesn't start: check the database and the data directory, or move the knowledge directory away. A disabled or demoted `admin` account is enabled again with the bootstrap password and keeps its data.

Log in as `admin` (or the name from the log) with that bootstrap password. Admin users get an **Admin** entry in the account menu (`/admin`), with **Models**, **Defaults**, **Users** and **Sandboxes** tabs; other users don't see it, and the pages send them back to the start page. The users panel can create users, edit passwords, profile fields, and roles, enable or disable users, and delete users.

You can also create users through the admin API after logging in and storing the session cookie:

Set `CARAPACE_URL` to your instance's base URL. The example uses the Compose proxy (`http://localhost:3001`), which forwards `/api`. If you connect to the server directly, use `http://localhost:8321` instead.

```bash
CARAPACE_URL=http://localhost:3001
(
  set -eo pipefail
  cookies=$(mktemp)
  trap 'rm -f "$cookies"' EXIT
  python3 -c 'import getpass, json; print(json.dumps({"username": "admin", "password": getpass.getpass("Admin password: ")}))' |
    curl -fsS -c "$cookies" "$CARAPACE_URL/api/auth/login" \
      -H "Content-Type: application/json" -d @-

  python3 -c 'import getpass, json; print(json.dumps({"username": "alice", "password": getpass.getpass("New password for Alice: "), "display_name": "Alice"}))' |
    curl -fsS -b "$cookies" "$CARAPACE_URL/api/admin/users" \
      -H "Content-Type: application/json" -d @-
)
```

New users can log in only after Git setup succeeds. If setup fails, retry with the same username.
Creation also checks for an existing `knowledges/<username>/` under the server data directory. Move it
aside before creating the account; carapace will not give a new user an existing repo.

The web UI logs in with username and password.

## Session Cookies

`POST /api/auth/login` verifies the password, creates a server-side session in the `auth_sessions` table, and sets the `carapace_session` HttpOnly cookie. The cookie contains a signed JWT with the username, session id, expiry, and token version. The server still checks the session record and user record on every request, so logout and disabled users take effect without waiting for cookie expiry.

`POST /api/auth/logout` revokes the server-side session and deletes the cookie.

Changing a password increments `token_version`, which invalidates older cookies for that user.

## API Keys

Each user can create API keys under **Settings** -> **API Keys** (or `POST /api/keys`). The secret is shown once. Clients send it as `Authorization: Bearer <key>`, and the WebSocket accepts it as the `api_key` query parameter. Keys live in the `api_keys` table as hashes and are deleted together with their user.

A key carries scopes of the form `<scope>:<access>` (`sessions`, `automations`, `preferences`, `notifications`, `history`, `knowledge`, `admin`; `read` or `write`, where `write` includes `read`; for `sessions` also `approve`, a right of its own next to the level) and an optional expiry. Cookie sessions are not scope-limited.

On REST routes that accept either credential, a valid session cookie takes precedence over the bearer key. Omit cookies when testing a key's identity or permissions.

Answering approval and escalation requests needs `sessions:approve`. It is neither implied by `write` nor implies it: a key that drives a session (say, a script that sends messages) cannot approve what its own turns ask for, and a key that only approves (say, a phone shortcut) cannot send, cancel or change anything. Approve alone does not list the pending requests or read the session either; a key that should find what to answer gets `sessions:read` next to it, which the API key dialog points out. The `admin` scope additionally requires the owner's `admin` role.

## Scripting with the HTTP API

Scripts and integrations talk to the REST API with an API key. Every route and its models are in the server's OpenAPI schema at `/api/openapi.json` (Swagger UI at `/api/docs`), e.g. `https://carapace.example.com/api/openapi.json`. Each operation's id is the name of its route function (`list_sessions`, `get_session_history`), so clients generated from the schema, such as [restish](https://rest.sh), get readable commands. `GET /api/auth/me` tells a key whom it belongs to and lists its `scopes` (`null` for a browser session); the account's settings in its `config` need `preferences:read`.

The bundled [`carapace-api` skill](skills.md#bundled-skills) lets the agent itself drive these routes with a key of its own, and the repo's Claude Code skill of the same name does the same from a dev machine ([development.md](development.md#debugging-an-instance-over-its-api)).

```bash
export CARAPACE_URL=https://carapace.example.com CARAPACE_API_KEY=...   # a key with the scopes below
auth=(-H "Authorization: Bearer $CARAPACE_API_KEY")

# Sessions (sessions:read / sessions:write)
curl "${auth[@]}" "$CARAPACE_URL/api/sessions?limit=20"
curl "${auth[@]}" "$CARAPACE_URL/api/sessions/$SESSION_ID"
curl "${auth[@]}" -X POST "$CARAPACE_URL/api/sessions"
curl "${auth[@]}" -X PATCH "$CARAPACE_URL/api/sessions/$SESSION_ID" -H "Content-Type: application/json" \
  -d '{"attributes": {"archived": true}}'

# A session's messages and the approvals it waits for (history:read, sessions:read)
curl "${auth[@]}" "$CARAPACE_URL/api/sessions/$SESSION_ID/history"
curl "${auth[@]}" "$CARAPACE_URL/api/sessions/$SESSION_ID/pending-approvals"

# Drive a turn (sessions:write): 202 with {"outcome": "started", "turn_id"} (the turn runs on in the server),
# or {"outcome": "queued", "queued_message_id"} while a turn runs; "interrupt": true also stops the running turn.
# A queued message can be recalled (answers it) or marked send now (the running turn hands it to the agent next)
curl "${auth[@]}" -X POST "$CARAPACE_URL/api/sessions/$SESSION_ID/messages" -H "Content-Type: application/json" \
  -d '{"content": "Summarize my unread mail"}'
curl "${auth[@]}" -X POST "$CARAPACE_URL/api/sessions/$SESSION_ID/messages" -H "Content-Type: application/json" \
  -d '{"content": "Stop, only the invoices", "interrupt": true}'
curl "${auth[@]}" -X DELETE "$CARAPACE_URL/api/sessions/$SESSION_ID/queue/$QUEUED_MESSAGE_ID"
curl "${auth[@]}" -X POST "$CARAPACE_URL/api/sessions/$SESSION_ID/queue/$QUEUED_MESSAGE_ID/send-now"
curl "${auth[@]}" -X POST "$CARAPACE_URL/api/sessions/$SESSION_ID/cancel"
curl "${auth[@]}" -X POST "$CARAPACE_URL/api/sessions/$SESSION_ID/retry"
curl "${auth[@]}" -X POST "$CARAPACE_URL/api/sessions/$SESSION_ID/reset" -H "Content-Type: application/json" \
  -d '{"event_index": 3}'

# Answer an approval or escalation by the id pending-approvals lists (sessions:approve)
curl "${auth[@]}" -X POST "$CARAPACE_URL/api/sessions/$SESSION_ID/approvals/$REQUEST_ID" \
  -H "Content-Type: application/json" -d '{"decision": "deny", "message": "not on a Sunday"}'

# Title, models, budget, compaction (sessions:write)
curl "${auth[@]}" -X PATCH "$CARAPACE_URL/api/sessions/$SESSION_ID" -H "Content-Type: application/json" \
  -d '{"title": "Taxes 2026", "budget": {"cost_usd": "2.50"}}'
curl "${auth[@]}" -X POST "$CARAPACE_URL/api/sessions/$SESSION_ID/title/generate"
curl "${auth[@]}" -X POST "$CARAPACE_URL/api/sessions/$SESSION_ID/compaction" -H "Content-Type: application/json" \
  -d '{"focus": "the open invoices"}'
curl "${auth[@]}" -X DELETE "$CARAPACE_URL/api/sessions/$SESSION_ID/compaction"

# Automations (automations:read / automations:write); automation.json is an automation definition as GET returns it, without `user`
curl "${auth[@]}" "$CARAPACE_URL/api/automations"
curl "${auth[@]}" -X POST "$CARAPACE_URL/api/automations" -H "Content-Type: application/json" -d @automation.json
curl "${auth[@]}" -X PUT "$CARAPACE_URL/api/automations/$AUTOMATION_ID" -H "Content-Type: application/json" -d @automation.json
curl "${auth[@]}" -X POST "$CARAPACE_URL/api/automations/$AUTOMATION_ID/run"
curl "${auth[@]}" -X DELETE "$CARAPACE_URL/api/automations/$AUTOMATION_ID"
```

A script needs no WebSocket. To wait for a turn, poll `GET /api/sessions/$SESSION_ID` until `status.running` is `false`, then read the history; `status.needs_you` is `true` while the turn waits for an approval or escalation answer (list them with `pending-approvals`). The server parses no slash commands from REST messages: text starting with `/` goes to the agent like any other.

A retry while a turn runs, a cancel with no turn running, and a recall or send now of a message no longer queued get `409`. On archived sessions, operations that require an active session (such as file uploads) also get `409`. You can still unarchive an idle session or delete an archived session. An approval request that is unknown or already answered and a reset target that does not exist get `404`.

## Owned Data

User ownership is a `user` column on the owned database records:

- `sessions` rows contain `user: <username>`.
- `automations` rows contain `user: <username>`.
- `notification_subscriptions` rows contain `user: <username>`.

**Disable an account instead of deleting it** if the user may need access again. Disabling blocks
access but preserves the account and its data. The account's automations pause until it is enabled again;
[missed runs](automations.md#owner-disabled-or-deleted) are not caught up. A turn that is already running ends normally.

Deletion is not erasure. It removes the account and its settings, revokes browser sessions and deletes
API keys. The chats, automations and notification subscriptions above keep their original username.
The user's [knowledge repo](git.md), including archived chats, stays on disk. Account-linked memory,
ChatGPT credentials and artifact share links are deleted.

A deleted username is permanently reserved, even if the user never started a chat. On upgrade, carapace
also reserves names found on the records above or on login sessions without a matching account. It cannot
identify a name that left no trace or separate data already assigned to a reused name.
