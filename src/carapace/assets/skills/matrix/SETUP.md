# Matrix setup

The skill acts as the user's own Matrix account: only then do its messages reach the bridged
networks, and only then does it see every portal room. It authenticates with an OAuth session
of that account, so the homeserver needs [Matrix Authentication Service](https://element-hq.github.io/matrix-authentication-service/)
(MAS). This operator guide is not returned by `read_skill`.

Matrix client API scopes are all or nothing (`urn:matrix:client:api:*`): there is no read-only
token. What keeps the agent from sending on its own is the split into `matrix-rx` and
`matrix-tx`, the rules in `SKILL.md` and the sentinel, which escalates every `matrix-tx` call.

## 1. Bridges without encryption

The skill has no end-to-end encryption. It lists encrypted rooms but refuses to read or send
there. Run the bridges with their own encryption off (in mautrix bridges, `encryption.allow:
false`, the default), so that their portal rooms are unencrypted. A room that is encrypted once
stays encrypted.

## 2. A static client in MAS

Add a public client to the MAS configuration (the `clients` section; with the ESS Helm chart
under `matrixAuthenticationService.additional`):

```yaml
clients:
  - client_id: 01JEXAMPLE0000000000000000   # any ULID, e.g. from the one-liner below
    client_auth_method: none
```

```bash
python3 -c 'import os,time;n=int(time.time()*1000)<<80|int.from_bytes(os.urandom(10));a="0123456789ABCDEFGHJKMNPQRSTVWXYZ";print("".join(a[n>>5*i&31] for i in range(25,-1,-1)))'
```

MAS syncs static clients into its database when it starts. The device authorization grant,
which the next step uses, is on by default (`oauth.device_code_grant_enabled`). No redirect URI
is needed.

## 3. Authorize a session of the user's account

On any machine with `curl` and `jq`, with the homeserver's client API base URL (the
`m.homeserver` `base_url` of `https://<server name>/.well-known/matrix/client`):

```bash
HS=https://matrix.example.org
CLIENT_ID=01JEXAMPLE0000000000000000
read -r DEVICE_URL TOKEN_URL < <(curl -sf "$HS/_matrix/client/v1/auth_metadata" \
  | jq -r '"\(.device_authorization_endpoint) \(.token_endpoint)"')
# The session's device ID: letters, digits and dashes, at least 10 characters.
DEVICE_ID="carapace-$(openssl rand -hex 4)"
curl -sf "$DEVICE_URL" -d "client_id=$CLIENT_ID" \
  --data-urlencode "scope=urn:matrix:client:api:* urn:matrix:client:device:$DEVICE_ID" | tee device.json
```

Open the `verification_uri` from `device.json` (MAS's `/link` page), sign in as the user and
enter the `user_code`. Then fetch the tokens:

```bash
curl -sf "$TOKEN_URL" -d "client_id=$CLIENT_ID" \
  -d grant_type=urn:ietf:params:oauth:grant-type:device_code \
  -d "device_code=$(jq -r .device_code device.json)" | tee token.json
```

Before you have signed in, this answers `authorization_pending`; run it again.

## 4. The vault entry

Build the entry Carapace refreshes from:

```bash
python scripts/mcp_oauth_blob.py --token-url "$TOKEN_URL" --client-id "$CLIENT_ID" \
  --refresh-token "$(jq -r .refresh_token token.json)"
```

Store its output in the vault as a login entry, the output as its password (a backend that
supports writes: Carapace writes every rotated refresh token back into the password field, so a
secure note, which has none, does not work), and note its `<backend>/<id>` path. Then delete `device.json`
and `token.json`. Use this session nowhere else: MAS rotates the refresh token on every refresh,
so a second user of it would log Carapace out. Access tokens live five minutes; Carapace
refreshes them, and the refresh token never enters the sandbox.

The session shows in the user's device list under `$DEVICE_ID`. Signing it out there cuts the
skill off.

## 5. Turn the skill on

A knowledge repo created after the skill was bundled lists it in `skills/flake.nix`. An older
one installs it with "Install skill" on the skill list, from
`github:thiesgerken/carapace?dir=src/carapace/assets/skills/matrix` under the name `matrix`.

In `skills/config.json`, replace matrix's `"enable": false` with
`{"settings": {"MATRIX_URL": "https://matrix.example.org"}, "credentials": {"MATRIX_OAUTH": "<backend>/<id>"}}`,
or set the same in the skill's settings form, and push. A new session lists the skill in its
catalog.

Each `matrix-rx` and `matrix-tx` call asks with `cgate` for the homeserver's domain and the
access token, and the sentinel decides for that exec.
