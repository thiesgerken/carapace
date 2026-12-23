# ChatGPT subscription models

carapace can run models on a user's own ChatGPT subscription instead of a platform API key. It uses Pydantic AI's [`openai-codex` provider](https://pydantic.dev/docs/ai/models/openai-codex/), which talks to the Codex backend with the OAuth credentials of a ChatGPT login. Every user connects their own subscription; requests in a session always use the credentials of the session owner.

## Admin setup

Under **Admin** -> **Models**, add a connection of type **ChatGPT subscription** and pick its models from the [list that ChatGPT offers](#model-catalog). That needs at least one user with a connected subscription, for example the admin. The connection has no key and no base URL. Its models may be used as platform defaults (agent, sentinel, title, compaction). Saving the platform settings does not need a connected subscription: building a Codex model loads no credentials, they are read on the first request.

Users without a connected subscription see these models locked in every model picker, with a link to the connect setting. The pickers unlock as soon as they connect one. If a session's agent or sentinel model is locked, chosen or inherited, a notice above the message input says so. A user's own default counts in every session without a selected model, so disconnecting the subscription stops those sessions too if that default is a ChatGPT model. **Admin** -> **Defaults** never locks them, because a platform default applies to every user and not just to the admin who sets it.

The lock is a hint in the web UI, not a check on the server: a request that uses a Codex model anyway (for example after `/model`, or from an automation) fails with an error that tells the user to connect ChatGPT in Settings.

## Connecting a subscription

Each user connects under **Settings** -> **Account** -> **ChatGPT subscription**:

1. **Connect ChatGPT** starts a login and shows a link to OpenAI's authorize page.
2. The user opens it and signs in to ChatGPT.
3. OpenAI redirects the browser to `http://localhost:1455/auth/callback?code=...&state=...`. That page fails to load, which is expected.
4. The user copies the full URL from the address bar, pastes it into the settings field and clicks **Complete login**. The server exchanges the code for tokens and stores them.

The section then shows the connected account email. **Reconnect** runs the login again (for example after the grant was revoked), **Disconnect** deletes the stored tokens.

### Why the paste step

The public Codex OAuth client only accepts the redirect URI `http://localhost:1455/auth/callback`, and OpenAI offers no device flow. On a laptop the Codex CLI listens on that port; a carapace server running in Kubernetes (or anywhere other than the user's machine) cannot receive the callback. The authorization code still ends up in the URL of the failed localhost page, so pasting that URL back hands the server everything it needs. The login is protected by PKCE and a `state` value that is bound to the user who started it; a pasted URL from another user's or an older login attempt is rejected. A started login expires after 10 minutes and lives in server memory, which is fine for the single-replica server deployment.

### Do not import `~/.codex/auth.json`

Connect through the settings flow instead of copying the Codex CLI's `~/.codex/auth.json` from a laptop. Refresh tokens are single-use and rotate on every refresh. If the laptop's Codex CLI and carapace share one grant, whichever refreshes first invalidates the other's refresh token and logs it out. A separate login gives carapace its own grant.

## Storage and token refresh

Credentials live in the database table `user_codex_credentials` (one row per user, deleted together with the user): access token, refresh token, ChatGPT account id, the account email for display, and the last update time. Like the API keys stored with [model connections](architecture.md#model-connections), the tokens are stored unencrypted, so protect database access and backups accordingly.

The table is separate from the user settings on purpose: settings saves rewrite the whole user config, which could overwrite a refresh token that rotated in the meantime.

The provider refreshes the access token when it expires and writes the rotated tokens back to the row. All Codex models of a user share one provider instance in the server, so refreshes for a user never run concurrently and cannot spend the same refresh token twice. A refresh never recreates a row that a disconnect removed.

If a refresh is rejected (the grant was revoked, for example by logging out of all ChatGPT sessions, or its refresh token was spent by another client), the turn fails with a message asking the user to reconnect under **Settings** -> **Account** -> **ChatGPT subscription**; the upstream error goes to the server log. If OpenAI's login server is unavailable (rate limit, server error, no connection), the login stays connected and the message says to try again later.

The server needs outbound HTTPS access to `auth.openai.com` and `chatgpt.com`.

## Model catalog

The models that ChatGPT offers depend on the plan, and the platform has no login of its own. So carapace reads the list **with the logins of the connected users**: it queries the Codex backend once per enabled user with a connected subscription and offers the union. This happens when an admin opens the list or adds a model, and also **by itself at every start of the server and once a day**, to keep the models up to date. Without any connected user there is no catalog, and the dialog says so. A user whose login fails is skipped, and the log names the user and the kind of error, never a token, account or email.

The queries run through the same provider as the user's chats. A second client could spend the single-use refresh token and log the user out. For the same reason, a query that takes too long is left to finish in the background instead of being cancelled.

The source is `GET /models`, which the Codex CLI reads as well. It is not a documented API and can change. The backend hides models that need a newer Codex CLI than the `client_version` in the request. carapace sends `99.0.0`, so new models show up without an update of carapace.

## Usage and cost

Codex requests count against the user's ChatGPT subscription limits, not an API bill. Their equivalent cost is the list price of the same model on the `openai` provider. See [Actual and equivalent cost](budgets-and-cost.md#actual-and-equivalent-cost) for `/usage`, the two budget limits and how older limits carry over.

## API

All routes require the `preferences` scope (`read` for the status, `write` otherwise) and act on the authenticated user.

| Route                            | Method   | Purpose                                                                |
| -------------------------------- | -------- | ---------------------------------------------------------------------- |
| `/api/user/codex`                | `GET`    | Connection status: `connected`, `email`, `updated_at`, and `models`, the IDs that need a subscription |
| `/api/user/codex/login`          | `POST`   | Start a login; returns `authorize_url`                                 |
| `/api/user/codex/login/complete` | `POST`   | Body `{"redirect_url": "..."}`; exchanges the code, returns the status |
| `/api/user/codex`                | `DELETE` | Disconnect (404 when nothing is connected)                             |
