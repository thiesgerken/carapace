# Credentials

carapace keeps credentials in vault backends and exposes them to sandboxed tools when needed. By default the sentinel reviews credential access one `exec` at a time. YOLO mode skips sentinel review, not [automation limits](#automation-limits).

## Design: pull, not push

- Credentials are fetched by sandbox workloads via the sandbox API (`/credentials`).
- A skill command declares the credentials it needs in its flake; its wrapper asks for them with `cgate request` and fetches them with `ccred get` when it starts.
- The agent should use credentials without printing them.

In short: credentials are consumed inside the sandbox, not returned to the user-facing agent response.

## Backends

Backends are a `credentials` object in each user's config (shown as YAML below). Sessions use the credential
backends owned by their session user.

```yaml
credentials:
  backends:
    dev:
      type: file
      path: secrets.env  # relative to the server's data directory
    personal:
      type: bitwarden
      url: http://carapace-bitwarden-alice
      basic_auth:
        username: alice
        password: user-specific-random-proxy-password
```

Users edit their own backends under Settings -> Account, which saves through `PATCH /api/user/settings` (body
`{"credentials": {...}}`). Send the full `backends` map: this replaces it, keeping the cache TTL if omitted.
The admin route `PATCH /api/admin/users/{username}` (body `{"config": {"credentials": {...}}}`) instead
merges the supplied fields recursively, keeping backends omitted from the patch.

Each user can point at their own vault proxy and authentication boundary. Admin API responses redact backend proxy
passwords, and updates that omit an existing proxy password keep the stored value.

Password fields are write-only in Settings -> Account: responses report whether a password is configured, but never return the stored value.

Each credential is addressed by `vault_path` as `<backend>/<id>`, for example:

- `dev/github-token`
- `personal/9742101e-68b8-4a07-b5b1-9578b5f88e6f`

### File backend (local trusted users only)

The file backend is **off by default**, including in Docker Compose. Enable it only if you trust every user:
each can choose a path, including an absolute path, that the server reads with its own permissions.

To opt in, set `CARAPACE_ALLOW_FILE_CREDENTIAL_BACKEND=true` in the server environment. With Compose,
put it in `.env` and run `docker compose up -d carapace` to recreate the server.

**Upgrading Compose:** existing file backends stay configured. With the switch off, requests to those
backends and searches across backends fail with instructions to re-enable them. Direct requests to other
backends still work. Remove the file backend from your account settings if you no longer need it.

The `file` backend reads `key=value` pairs. With Compose, the default path is `data/secrets.env` on the host. Create it before adding the backend. For example:

```env
github-token=ghp_xxxxxxxxxxxx
smtp-password=myapppassword
brave-api-key=your-brave-search-api-key
```

In your account's credential settings, name the backend `dev` and leave `path` unset. It defaults to `<data_dir>/secrets.env`. If the server has already loaded the file, restart it after editing the file: the backend reads it into memory once.

Credentials are accessible as `dev/github-token`, `dev/smtp-password`, etc. See [Bind a Brave Search key](#bind-a-brave-search-key) for an example.

### Bitwarden / Vaultwarden backend (optional)

**Compose sidecar: trusted users only.** The sidecar logs in to one vault and runs `bw serve` at
`http://127.0.0.1:8087` in the server's network namespace. Your vault login stays in the sidecar,
but every carapace user can point a backend at that same vault. `basic_auth` only sends an HTTP
header. The sidecar does not check it, and users control their own `expose` and `hide` filters.

If users need separate vaults, leave the shared sidecar off. Give each user a separate vault behind
a proxy that authenticates that user, and configure the proxy URL and matching `basic_auth` on their
backend. Keep the underlying `bw serve` listener reachable only by its proxy. See the
[per-user Kubernetes example](kubernetes.md#bitwarden--vaultwarden-credential-backends).

To share a vault with trusted users in Compose:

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

Set the backend type to `bitwarden` in your account's credential settings. With the Compose sidecar, leave the URL at its default. Credentials are accessible by their Bitwarden UUID: `personal/9742101e-68b8-4a07-b5b1-...`. Look up UUIDs in the Bitwarden web UI or via `bw list items`.

For a standalone Kubernetes `bw serve` Pod, keep `bw serve` bound to localhost inside that Pod and expose an nginx
proxy with HTTP Basic Auth. The proxy has to send `Host: 127.0.0.1:<port>` upstream and no `Origin` header: `bw serve`
answers 403 to any other Host and to any request with an Origin (the chart's sidecar does both). Configure the matching `basic_auth` block on the user's Bitwarden backend. carapace redacts
the proxy password from auth/admin API responses, but stores it in the user's `config` column in the database.

### Exposure controls

By default, the backend lists all its entries. To restrict which credentials carapace can see, set `expose` or `hide` in your account's credential settings:

```yaml
users:
  thies:
    config:
      credentials:
        backends:
          personal:
            type: bitwarden
            expose:
              - "9742101e-68b8-4a07-b5b1-9578b5f88e6f"
              - "a1b2c3d4-e5f6-7890-abcd-ef1234567890"
            # or:
            # hide:
            #   - "deadbeef-..."
```

- `expose`: allowlist mode (only listed IDs are accessible)
- `hide`: blocklist mode (listed IDs are hidden)

Hidden credentials are treated as not found. A request from the sandbox for one still answers `404`, but it is recorded in the action log like a refusal of an [automation's limit](#automation-limits), with approval source `policy`.

## Skill-declared credentials

A skill declares the credentials its commands need as credential slots in its flake (see [skill-flakes.md](skill-flakes.md#credential-slots)), not in its `SKILL.md`, and `skills/config.json` binds each slot to a vault path. The generated wrapper asks for everything the command needs with `cgate request` before it starts; `cgate` then fetches each bound credential with `ccred get` and exports it. A slot without a binding stops the command with a hint how to bind it. Nothing is injected from outside: the values reach the sandbox only through `ccred`, reviewed per `exec`. The server keeps what it read from the vault in memory for a short while ([Server-side cache](#server-side-cache)), so a command that starts again does not wait for the vault.

A command that needs a credential in a file writes it itself (`ccred get <vault_path> -o <file>`) and removes it when done.

The web UI binds slots with a server-side search ([skill-flakes.md](skill-flakes.md#skillsconfigjson)): `GET /api/knowledge/credentials?q=…` and `GET /api/knowledge/credentials/<vault path>` (browser session only, no sentinel review, since the user looks at their own vault) return name, username, URI host, folder, entry type and backend, never values (the search only logins and untyped entries, the ones whose password a slot can use), and apply the exposure controls like every other access. Those extra fields exist only there: the sandbox's listing below keeps to name, vault path and description.

### Bind a Brave Search key

The bundled `web` skill uses Brave Search by default. Its credential slot `BRAVE_API_KEY` needs a binding to the entry that holds your key, which carapace hands to the skill as `BRAVE_API_KEY` when it runs.

You can get a Brave Search API key at <https://brave.com/search/api/>. Store the key as `brave-api-key` in the [file backend](#file-backend-local-trusted-users-only) named `dev`. In the settings for `web`, search for `brave-api-key` in the `BRAVE_API_KEY` picker, bind `dev/brave-api-key` and enable the skill. The [saved entry](skill-flakes.md#skillsconfigjson) in `skills/config.json` contains the path, not the key:

```json
{"web": {"credentials": {"BRAVE_API_KEY": "dev/brave-api-key"}}}
```

If you edit the file by hand, remove `"enable": false` from the entry and push the change. [Test the binding with a search](quickstart.md#test-the-bundled-web-skill).

## On-demand use with `ccred`

Sandbox images include the `ccred` helper:

```bash
ccred list
ccred search gmail
ccred get <backend>/<id>
ccred get <backend>/<id> --login
ccred get <backend>/<id> --json
ccred get <backend>/<id> --access-token
ccred get <backend>/<id> -o ~/.ssh/id_ed25519
```

- `list`/`search` return metadata only (name, vault path, optional description). They still enumerate the vault, so the sentinel reviews them like `get`.
- `get` returns the raw password/value by default (or writes it to `-o` with mode `0400`).
- `--login` returns the provider login name when supported. Bitwarden supports it; unsupported providers fail with a non-zero exit code.
- `--json` returns the complete provider-specific item. Every provider supports this.
- `--access-token` returns a short-lived access token of an OAuth entry, which Carapace refreshes; `--refresh` forces a new one, once per `exec`. The entry itself (it holds the refresh token) is refused in every other form. See [skill-flakes.md](skill-flakes.md#oauth) for its format.
- `--login`, `--json` and `--access-token` are mutually exclusive.
- When review is needed, the command blocks until the sentinel (or the user, if it escalates) decides. A denial exits with status 1 and prints the reason on stderr, e.g. `error: Sentinel denied this operation. <explanation>`; the calling script decides how to continue.
- An approval holds for the rest of the `exec`, for the representation that was asked for: asking again for the same credential in the same form returns without another review, while `--login` or `--json` after an approved password is reviewed again. The next `exec` asks again.

`ccred` reads `CARAPACE_API_URL` from the sandbox environment to reach the sandbox API with session auth.

A command that knows its credentials in advance can declare them with `cgate request --credential <backend>/<id>` before it starts (see [sandbox.md](sandbox.md#declaring-needs-up-front-cgate)). One review covers the declaration, and the following `ccred get` calls for those credentials return without another one for the rest of the `exec`.

## Automation limits

A session an automation created receives only the credentials the automation allows ([automations.md](automations.md#access)): the vault paths bound to a slot of one of its skills in `skills/config.json`, plus extra ones the user listed. This is the hard limit, and it is deterministic: the server checks the vault path before anything else, before the YOLO bypass, before the `exec`'s earlier approvals and before the sentinel, on `ccred get` (every representation), `ccred get --access-token` and `cgate request` (a wrapper's slots included). A path outside it is refused with `403` and an explanation the agent reads; the vault is not read. The check itself is deterministic, but what counts as declared is read from the knowledge repo: when the automation may push there (`knowledge_push`), the limit is only as strong as the sentinel's push review ([automations.md](automations.md#access)). `ccred list` and `ccred search` are reviewed as before and then return only the entries inside the limit.

A refusal is recorded like a reviewed request (UI, action log as `credential_access` with `decision: denied`, audit log), with approval source `policy`: nobody decided during the run, the user did beforehand.

## API surface (sandbox-only)

- `GET /credentials?q=<query>`: list/search metadata (approval-gated per exec)
- `GET /oauth-token/{vault_path}[?refresh=true]`: access token of an OAuth entry (approval-gated per exec)
- `GET /credentials/{vault_path}?kind=password|login|json`: fetch the selected representation (approval-gated per exec)

A denial is a `403` with the explanation as a plain-text body.

These endpoints are served on the sandbox API port (`8322`) and require Basic auth (`session_id:token`).

## Approval and audit behavior

- Credential requests are [boundary requests](security.md#boundary-requests). Outside YOLO mode the sentinel decides them with the `exec` calls since its last decision in view. YOLO bypasses are recorded in the audit log.
- **Per-exec approval**: an approved credential (per vault path and representation) or listing needs no further review until the `exec` ends. There is no session-wide short-circuit.
- For a request that needs review, the sentinel may allow, deny, or escalate to the user.
- **No running exec**: a request from a process an earlier `exec` left behind is refused without a review. A decision that comes back after its `exec` ended is not granted either.
- The first request per credential and `exec` is recorded: visible in the UI (sentinel-allowed green, user-approved purple, denied red), appended to the session action log as `credential_access` and to the audit log. Repeats of an approved request within the same `exec` are not recorded again.

## Server-side cache

A skill command fetches its credentials every time it starts, and a Bitwarden read takes about a second. So the server keeps each value it read from a backend (per vault path and form: password, login, JSON) and each entry's metadata in memory for `cache_ttl_seconds` (in the user's `credentials` config, default 120). `cache_ttl_seconds: 0` turns the cache off, so every read goes to the vault; a negative value fails validation.

- The cache stands in for the backend read only. The same authentication and approval rules apply to cache hits and misses.
- It belongs to one user: each user has a registry of their own, and the server builds a new one, with an empty cache, whenever the user's credential settings change (a backend added or removed, exposure rules edited, the TTL changed).
- The cache stays in memory. An OAuth refresh writes the updated tokens back to the vault (on disk for the file backend) and drops the cached entry. Expired entries leave memory with the next read. A read that was still waiting for the vault when a write happened is returned but not kept, since it may carry the value from before the write.
- The trade-off: an entry changed or deleted in the vault itself can still be served until its TTL runs out, and a value read within the TTL sits in the server's memory, not only in the vault's.

## Redaction of tool results

A command can print a value it received without meaning to: `env`, a debug log, an error that echoes a header, `cat` of a config file written earlier. carapace knows the exact values it handed out, so it replaces them in every tool result before the model, the session events, the clients and the log line see it: each becomes `[REDACTED:<vault path>]`. There is no switch to see a value. Whoever needs to read a password opens the password manager.

- **Which values.** Everything the server vended to this session's sandbox, 8 characters or longer: the value of a `ccred get` (a password), an OAuth access token (`--access-token`), and every string leaf of a `--json` item except those under keys that are not secret. Those are the login name (`username`), the URIs (`uris`, `uri`) and the item's own metadata (`id`, `name`, `object`, `folderId`, `organizationId`, `collectionIds` and every key ending in `Date`), so a vault path, whose last part is the item's id, and the item's name stay readable. A `--login` fetch adds no value of its own; it supplies the login name for the HTTP Basic form. A shorter value is left alone, since it would be replaced wherever its few characters occur.
- **Which forms.** The raw value, its URL-encoded form, base64 of the value, and base64 of `user:password` (HTTP Basic) for a login name the session received with `--login` or in a `--json` item. Nothing else: no hex, no partial matches. All forms are replaced in one pass, the longest first wherever two start at the same place: a value inside a longer one leaves no pieces, and a marker is never searched again.
- **Where.** In `_emit_tool_result` (`agent/tools.py`), which every text tool result passes. An `exec` is redacted before its output is cut and spilled, on the agent's text and on the separate stdout and stderr the client shows, so a value on the cut is found whole and the spill file holds the redacted text. What reads the stored events inherits it: `read_tool_output`, the archived `conversation.json`, memory extraction.
- **Memory only.** The values live on the active session (`ActiveSession.vended_credentials`) and are never written to disk. After a restart or once the session was unloaded, the set is empty until the credential is fetched again. Parallel `exec`s of one session share it.

Not covered, by decision: images (an image read returns the file's bytes), files sent with `send_file`, artifacts, pushes to the knowledge repo, and any other file in the sandbox. Nothing checks a push against the vended values.

Redaction catches accidental leaks, not a determined agent, which can transform a value in ways no list of encodings covers. The boundary stays the sentinel's: what a value may reach is decided where it would leave.

## Security notes

- Credential values are intended to stay out of model-visible responses by workflow and policy; [redaction](#redaction-of-tool-results) replaces the ones that slip into a tool result anyway.
- This is defense-in-depth, not a hard protocol boundary: avoid commands that echo secrets.
- Never print, log, or commit credential values.
