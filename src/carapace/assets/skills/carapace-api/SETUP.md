# Carapace setup

The skill lets the agent manage the user's own sessions, automations and settings over the
instance's REST API ([auth.md](../../../../../docs/auth.md#scripting-with-the-http-api)), with an
API key of the user's. The seeded `skills/config.json` turns it off until it has a key and the
instance's URL. This operator guide is not returned by `read_skill`.

## 1. An API key

Under **Settings** → **API Keys**, create a key for the skill with exactly these scopes:

- `sessions:write`: list, read, create, change and delete sessions, send them messages
- `history:read`: read a session's messages
- `automations:write`: list, create, change and run automations
- `preferences:write`: read and change the user's settings

Never `sessions:approve` and never `admin`: the agent must not answer approval and escalation
requests, its own included, or administer the instance. `carapace` checks the key's scopes on
every call (`GET /api/auth/me`) and refuses to run with either. Leave out `knowledge` and
`notifications` as well: the agent has its knowledge repo in the sandbox already.

`preferences:write` covers the git remote and token and the credential backends, and
`sessions:write` covers turning on `yolo_mode`, which skips the sentinel for that session. The
skill's `SKILL.md` has the sentinel escalate such calls. Drop a scope the agent should not have at
all: a call outside the key's scopes gets `403`.

## 2. The vault entry

Store the key as the password of a login entry in the vault and note its `<backend>/<id>` path.
Never put the key in chat or a skill file.

## 3. The URL

`CARAPACE_URL` is the instance's base URL as a browser reaches it, `https://<host>`, without
`/api`. The sandbox reaches it through the session proxy like any other domain, and the proxy
refuses internal addresses and the server's own ([sandbox.md](../../../../../docs/sandbox.md#internal-destinations)).
So the host must resolve, from the server, to a public address that is not the server's own, say
the ingress or load balancer in front of it. Where it resolves to a private one (a home server
whose DNS answers with its LAN address, or a cluster-internal name), list the host in
`CARAPACE_SANDBOX_PROXY_ALLOWED_HOSTS` (Helm: `sandbox.allowedInternalHosts`). Allowing the exact
host reopens only that name; never allow the server's network as a whole.

## 4. Turn the skill on

A knowledge repo created after the skill was bundled lists it in `skills/flake.nix`. An older one
installs it with "Install skill" on the skill list, from
`github:thiesgerken/carapace?dir=src/carapace/assets/skills/carapace-api` under the name `carapace-api`.

In `skills/config.json`, replace carapace-api's `"enable": false` with
`{"settings": {"CARAPACE_URL": "https://carapace.example.com"}, "credentials": {"CARAPACE_API_KEY": "<backend>/<id>"}}`,
or set the same in the skill's settings form, and push. A new session lists the skill in its
catalog.

Each `carapace` call asks with `cgate` for the instance's domain and the key, and the sentinel
decides for that exec with the operation and its arguments in view.
