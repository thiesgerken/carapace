# WebSocket chat protocol (per session)

This document describes JSON messages on the session chat WebSocket. The canonical Pydantic definitions live in [`src/carapace/ws_models.py`](../src/carapace/ws_models.py).

For the broader notification backend, including presence, suppression, and push delivery, see [notifications.md](notifications.md).

Every client → server action here also exists as a REST route, which runs the same engine code (see [Scripting with the HTTP API](auth.md#scripting-with-the-http-api)). The client → server messages are on their way out: the web UI moves to REST, and the socket becomes server → client only ([#811](https://github.com/thiesgerken/carapace/issues/811)).

## Endpoint and authentication

- **URL:** `ws://<host>/api/chat/{session_id}` or `wss://…` for HTTPS deployments.
- Optional query parameter: `client_id=<stable-client-id>` to let reconnects map to the same interactive presence source.
- Optional query parameter: `observe=true` for a connection that only watches the session (the [debug view](debug-view.md)). It registers no presence, so it never suppresses notifications.
- **Auth:** one of
  - `ticket=<ticket>` query parameter, from `POST /api/auth/ws-ticket` (needs the session cookie). The web UI uses this.
  - the `carapace_session` HttpOnly cookie issued by `POST /api/auth/login` (a script after a login).
  - `api_key=<key>` query parameter; the key needs `sessions` write scope.

If no credential is valid, or an API key lacks the scope, the server closes the socket with policy violation (`1008`) before accepting.

If `session_id` does not exist or belongs to another user, the server closes with code **4004** and reason `Session not found` before completing the handshake.

## What the web UI does besides WebSocket

The Next.js client loads transcript rows from **REST** (`GET /api/sessions/{session_id}/history`) when opening a session. The WebSocket does **not** replay full history on connect; it only delivers live updates and the handshake described below.

For notification suppression and clearing, the web client also updates the shared presence registry:

- `POST /api/notifications/presence` with `session_id`, `source_id`, and `focus_state`
- periodic keepalive heartbeats while the session stays open
- websocket connect and disconnect also mark presence active/inactive using the same `client_id` when provided, except for `observe=true` connections

There is currently no separate WebSocket `presence_update` message type. Presence is tracked out-of-band through the notification REST API plus websocket lifecycle hooks.

## Fresh connect (server → client, in order)

After `subscribe` succeeds:

1. **`status`** — `StatusUpdate`
   - `agent_running`: whether an agent turn task is still running (e.g. after reconnect).
   - `usage`: last **agent** LLM request stats from the session log (input/output tokens, optional breakdown %, model id, context cap), or `null` if none yet.
   - `llm_activity`: current in-flight LLM activity metadata, if a request is active.
   - `budget`: the session's budget limits (`input_tokens`, `output_tokens`, `cost_usd`, `equivalent_cost_usd`, `tool_calls`, `autonomous_tool_calls`; `null` means no limit). The same message is broadcast after every budget change.

2. **Running spans (zero or more)**: while a turn runs, a `span` message with `status: "running"` for every span of it still open, oldest first (the turn's root, tool calls, and their steps such as a skill build wait). They are the messages a client connected all along got when those spans started, `started_at` included, plus `replayed: true`, so a reconnected or reloaded chat names a running call's step again (see [`span`](#span)). LLM bars are not replayed: `llm_activity` in `status` carries the request in flight.

3. **Pending tool approvals (zero or more)** — for each entry in `active.pending_approval_requests`:
   - `approval_request`

4. **Pending escalations (zero or more)** — for each entry in `active.pending_escalations`:
   - `git_push_approval_request` if `kind == "git_push"`
   - `credential_approval_request` if `kind == "credential_access"`
   - otherwise `domain_access_approval_request` (domain / proxy escalation)

Then the server waits for **client** JSON messages. If an agent turn was already in progress, new subscribers keep receiving **broadcast** events (`token`, `tool_call`, etc.) as they occur.

## Client → server messages

All messages are JSON objects with a `type` field. Invalid types or bodies yield an `error` response and the read loop continues.

| `type`                | Purpose                                                | Fields                                           |
| --------------------- | ------------------------------------------------------ | ------------------------------------------------ |
| `message`             | User text; starts an agent turn if not a slash command | `content` (string), optional `attachments`       |
| `approval_response`   | Answer to `approval_request`                           | `tool_call_id`, `approved` (bool), optional `message` |
| `escalation_response` | Answer to domain / git-push / credential escalation    | `request_id`, `decision` (`"allow"` \| `"deny"`), optional `message` |
| `cancel`              | Cancel the in-flight agent turn                        | (none)                                           |
| `retry_latest_turn`   | Rewind the latest completed turn and run it again      | (none)                                           |
| `reset_to_turn`       | Rewind the session to a completed turn boundary        | `event_index`                                    |

A message with empty `content` after trim and no attachments is ignored. The slash commands of the server's catalog (`SLASH_COMMANDS`, see [sessions.md](sessions.md#slash-commands)) are handled without starting an agent turn; `/quit` / `/exit` close the socket (code `1000`). Any other text starting with `/` goes to the agent as a normal message.

`message`, `retry_latest_turn` and `reset_to_turn` get an `error` (to the sending socket only) while a turn runs or the session is archived, `retry_latest_turn` also without a completed turn, `reset_to_turn` for an unknown target. A `cancel` with no turn running, and an answer to a request that is no longer open, are dropped without an error: both happen when a click races the turn. An API key needs `sessions:approve` to answer requests (see [auth.md](auth.md#api-keys)); without it the answer gets an `error`.

## Server → client messages

Each message is one JSON object with a `type` field.

| `type`                           | When                                                | Main fields                                                                                      |
| -------------------------------- | --------------------------------------------------- | ------------------------------------------------------------------------------------------------ |
| `status`                         | On connect and after a session budget change        | `agent_running`, `usage`, `llm_activity`, `budget`                                               |
| `llm_activity`                   | LLM request phase changed, or its output grew       | `activity` or `null`                                                                             |
| `token`                          | Streaming assistant text                            | `content`                                                                                        |
| `thinking`                       | Streaming reasoning text                            | `content`                                                                                        |
| `tool_call_start`                | Agent model started writing a tool call             | `tool_call_id`, `tool` (see [Streaming tool calls](#streaming-tool-calls))                       |
| `tool_call_delta`                | Next piece of that call's args                      | `tool_call_id`, `args_delta` (raw JSON text, append in order)                                    |
| `tool_call_end`                  | Model stopped writing the call                      | `tool_call_id`, `aborted`                                                                        |
| `tool_call`                      | Tool started / security notification                | `tool`, `args`, `detail`; optional `approval_source`, `approval_verdict`, `approval_explanation`, `approval_comment` |
| `tool_result`                    | Tool finished                                       | `tool`, `result`, `exit_code`; optional `files` (sent files), `duration_ms`, `streams`, `skill_icon` |
| `approval_request`               | A **tool** call is held at the autonomy limit       | `tool_call_id`, `tool`, `args`, `explanation`                                                    |
| `domain_access_approval_request` | Sentinel escalated **proxy domain** access          | `request_id`, `domain`, `command`                                                                |
| `git_push_approval_request`      | Sentinel escalated **git push**                     | `request_id`, `ref`, `explanation`, `changed_files`                                              |
| `credential_approval_request`    | Sentinel escalated **credential** access or an up-front request | `request_id`, `vault_paths`, `names`, `descriptions`, `domains`, `explanation`       |
| `done`                           | Agent turn finished                                 | `content` (final assistant text, empty when an attended turn ends without an answer), `turn_id`, optional `thinking`, `usage`, `final_status` |
| `command_result`                 | Slash command or turn-control acknowledgement       | `command`, `data` (arbitrary)                                                                    |
| `error`                          | Parse error, busy agent, archived session, failed turn, etc. | `detail`, `turn_terminal`; on the error that ended a turn also its `turn_id`; optional `traceback` |
| `cancelled`                      | Turn cancelled after `cancel`                       | `detail` (default explains cancellation), `turn_id`                                              |
| `session_title`                  | Title changed                                       | `title`, optional `usage`                                                                        |
| `llm_context`                    | An LLM role's latest context changed status         | `role`, `request_id`, `status` (see [debug-view.md](debug-view.md#api))                          |
| `span`                           | A span of the running turn started or ended; on connect, its open spans | `turn_id`, `span_id`, `kind`, `name`, `status`, `started_at`, `tool_call_id`, `replayed`; LLM bars included (see [debug-view.md](debug-view.md#websocket)) |
| `user_message`                   | Echo: user line from this client or another channel | `content`, `attachments`                                                                         |

### `llm_activity`

`activity` describes the session's current LLM request (`null` once it ends):

- `phase`: `processing_prompt` until the first token, then `thinking`, `generating` (answer text) or
  `tool_call` (the model is writing a tool call's arguments, `tool_name` names the tool). An output
  tool's call (an unattended run's `task_done`, the sentinel's verdict) is the answer, so it counts as
  `generating`.
- `started_at` and the phase timestamps (`first_thinking_at`, `last_thinking_at`, `first_text_at`).
- `streamed_chars`: characters of thinking, text and tool-call arguments streamed so far. The web UI
  shows a quarter of it as approximate output tokens; the provider's count only arrives with the
  request's record once the response is complete.

A phase change is sent right away. Growth of `streamed_chars` alone is sent at most every 0.1 s, so a
long tool call streams a live counter without one message per chunk. Clients tick the elapsed time
themselves from `started_at`.
While the agent writes a tool call, the web UI shows the counter in the header of the newest card still
streaming its arguments, not on the waiting line below the messages.

### `span`

Every span of the running turn sends one message when it starts and one when it ends: `turn_id`,
`span_id`, `kind` (`tool`, `sentinel`, `sandbox`, `skill`, `domain`, `wait`, `llm`, ...),
`name` (a tool's name, a sandbox step, a domain), `status` and `started_at` (ISO 8601 on the server's
clock, so a client that joins mid-span counts the step's duration from its real start). `tool_call_id`
is the provider's id of the tool call whose `tool` span the span is or nests under, `null` outside one.
A `tool_call` event in the history carries the same id as `model_tool_call_id`, so a reloaded chat finds
the card a replayed span belongs to. Calls from inside the
sandbox (proxy domain checks) nest under the newest running exec, with parallel execs possibly the
other one. The chat uses it to show what a
running call's card waits for (the sentinel, a sandbox start, a domain check, an approval, another
command holding the sandbox: `wait` named `exec lock`), the Debug view to refetch its timeline. On
connect the server sends the spans still running again (see [Fresh connect](#fresh-connect-server--client-in-order)).
The web UI keeps them until they end and applies them again to the cards the history load brings, since
that load can land after them. A disconnect takes every step off the cards, and a replayed step
(`replayed: true`, live notices have `false`) makes its card spin again if the call has no result yet. A
live notice never does: a new call's `tool` span starts before its card exists and, with a provider that
reuses ids such as `call_0`, would hit an older card.

The waiting line below the messages acts out what the turn waits on. While an approval or escalation
card of the current turn is open, it says only "Waits for your go…". It takes that from the card, not
from spans: the turn's approval `wait` span belongs to no call, and a user wait's span outlives the
answer for a moment, so the line skips those spans. Otherwise it shows the newest running card's step;
nested steps of one kind (a sandbox start's stages, the sentinel reviewing a domain check) count from
the outermost one, so the counter doesn't restart with each. A card that names no step but runs an
`exec` span gets "Runs the command…" there; the card itself keeps its spinner. The card labels and a
collapsed group's header still name a user wait's span, ranked above a newer card's step.

#### Span names clients match on

Clients key some behaviour on a span's `kind` and `name`, so these names are part of the protocol. The
server defines them in `src/carapace/spans.py`; the web UI matches them in
`frontend/src/lib/tool-call-status.ts`.

| `kind` | `name` | Meaning | Matched by |
| --- | --- | --- | --- |
| `skill` | `build wait` | `read_skill` waits for a skill's build (`SKILL_BUILD_WAIT_SPAN`) | web UI (card label, waiting line) |
| `skill` | `profile sync` | the sandbox's skill profile gets the activated skills' commands (`SKILL_PROFILE_SYNC_SPAN`) | web UI (card label, waiting line) |
| `wait` | `exec lock` | a call queued behind another command holding the sandbox (`EXEC_LOCK_WAIT_SPAN`) | web UI (card label, waiting line; the Debug view doesn't count it as waiting for you) |

Any other `wait` span waits for the user's answer. Other names fall back to their kind's label.

### `tool_call` variants

The same envelope is used for normal agent tools and for security-side notifications. Examples:

- Regular tools: `tool` matches the agent tool name (`read`, `exec`, `read_skill`, …).
- Domain decisions: `tool` is `proxy_domain`, `args` includes `domain`.
- Git push summary: `tool` is `git_push`.
- Credential decision summary: `tool` is `credential_access`, `args` includes `vault_path`.

Exact args depend on the producer; see `WebSocketSubscriber` in [`src/carapace/server/websocket.py`](../src/carapace/server/websocket.py).

`tool_call` and `tool_result` may also include stable `tool_id` values, and nested tool calls include `parent_tool_id` so the frontend can render tool trees. Calls the agent model made also carry the model's `tool_call_id` (the one the streaming messages below use); it is `null` for calls the model did not make, such as `proxy_domain`.

`result` is the text the agent read. A finished `exec` also sends `streams`: `stdout` and `stderr` apart (`{text, omitted_chars}`, each cut to `agent.tool_output_max_chars`; `omitted_chars` counts what was cut) and `notes`, the sentences `result` adds below them (processes of earlier commands killed, where a long output was saved, skill commands still installing). A client can show them without parsing the `[stderr]` and `[exit code: N]` markers out of `result`. An exec that never finished (a timeout) has no `streams`, nor do results saved before the field existed. `duration_ms` is the wall-clock time from the call's `tool_call` to its result, waits for access decisions included; `list_skills` has none, since it sends no `tool_call`. A `read_skill` that read its skill sends `skill_icon`, the skill's [`icon`](skill-flakes.md#commands-and-what-they-need) (one emoji or `lucide:<name>`) for its card; the agent never sees it. History returns the same fields on `tool_result` events.

### Streaming tool calls

While the agent model writes a tool call, the client sees it before it runs:

1. `tool_call_start` as soon as the model starts the call.
2. `tool_call_delta` with the args text written since the previous delta, at most about twenty per second and call. Concatenated, the deltas are the call's JSON args; parsing the partial JSON is up to the client. Providers that hand over args as an object send them as one delta at the end.
3. `tool_call_end`. `aborted: false` means the args are complete: the call shows up as `tool_call` (later `tool_result`) with the same `tool_call_id`, or as an `approval_request`, whose `tool_call_id` is that id too. `aborted: true` means the request was cancelled or failed while the call was still being written; the turn's `cancelled` or `error` follows.

Parallel calls in one response each stream under their own `tool_call_id`. Some OpenAI-compatible servers reuse ids (`call_0`) across responses, so a `tool_call_start` with an id the client has already seen starts a new card, and later messages with that id belong to the newest one. A provider that sends a call's id only after its name streams it under a stand-in id the executed call does not carry; the server logs a warning, and the card ends up "not run" next to the real call. A finished call can still never run, for instance when its args fail validation, so a client should mark a card still waiting for its `tool_call` when the turn ends as not run, and keep it visible. `list_skills` sends no `tool_call`, only its `tool_result`. Only the agent role streams calls; sentinel, titler and compaction requests do not. Nothing of this is persisted: history only has the executed call, and a client that connects mid-call sees it from its `tool_call` on.

### Streamed tool calls in the web UI

The web UI opens a tool card at `tool_call_start`, before the call runs, and fills it from the
`tool_call_delta`s: it appends them to the args text and parses that tolerantly
([partial-json](https://www.npmjs.com/package/partial-json)), so the card shows what the final one
will (the command of an `exec`, the file text of a `write` with its line breaks). A box below the row
shows that growing text, tail in view, until `tool_call_end`; it is plain text, not highlighted, so
long args stay cheap.

- The final `tool_call` replaces the card in place, matched by `tool_call_id`. An `approval_request`
  for the call does the same, so the call never shows twice. A `tool_result` completes a card that
  got no `tool_call` of its own (`list_skills` sends none).
- Only a card still waiting for its final `tool_call` matches: some providers reuse ids such as
  `call_0` across responses. A repeated `tool_call_start` opens a new card, and an open card under
  that id from the earlier response is marked not run (that response's calls ran before).
- Parallel calls each get their own card.
- `tool_call_end` with `aborted: true` marks the card **not run**. So does the end of the turn
  (`done`, `cancelled`, `error`) for a card whose final `tool_call` never came, e.g. when its args
  failed validation. A group of tool calls counts it apart (`1 not run`).
- Nothing of a streamed call is persisted before its final `tool_call`, so a not-run card is kept
  client-side: when the chat re-renders from the saved history after `done` (or a compaction), it
  goes back before what followed it (the next saved call or user message), so it stays below the
  thinking and text it came after. Only a reload or a session switch drops it.
- A dropped connection is not the end of the turn: the cards still streaming go, and after the
  reconnect the server sends those calls as `tool_call`.

### `approval_source` / `approval_verdict` (on `tool_call`)

Present when something decided about the call. An agent tool call that just runs has neither, since none is reviewed by itself (see [Tool calls](security.md#tool-calls)).

- `approval_source`: `sentinel` \| `user` \| `bypass` \| `autonomy` \| `policy` \| `unknown`, plus `safe-list` and `skill` in history from older versions
- `approval_verdict`: `allow` \| `deny` \| `escalate`
- `approval_comment`: what the sentinel told the agent about a git push it allowed (see [Sentinel comments](security.md#sentinel-comments))

**`safe-list`** — only in sessions from older versions, which labelled every agent tool call with it. The UI shows these calls without a badge, like a call without a decision today.

**`skill`** — only in sessions from before skills were read instead of activated: the action was covered by a skill's context grant.

**`bypass`** — a boundary request or push was allowed without sentinel evaluation because the session is in YOLO mode.

**`policy`** — the proxy refused a private or internal destination by its destination policy, without asking the sentinel (see [Internal destinations](sandbox.md#internal-destinations)).

## Turn-control messages

Two client message types are not slash commands but explicit UI controls:

- `retry_latest_turn` rewinds to the latest completed user-turn boundary and reruns it.
- `reset_to_turn` rewinds the session to a specific completed turn boundary identified by `event_index`.

Both controls operate on the normalized event log used by `/api/sessions/{session_id}/history`.

## Typical turn flow (server → client)

1. Optional: `user_message` (if echoed).
2. `llm_activity` and optional `thinking` chunks while the model is working.
3. Many `token` chunks (streaming).
4. `tool_call_start` / `tool_call_delta` / `tool_call_end` while the model writes a tool call, then interleaved `tool_call` / `tool_result` pairs while tools run.
5. Possible: `approval_request` or escalation requests — client must respond; turn stays blocked until then. If the turn ends first (cancel, failure, restart), the server records a system denial for the request instead (see [sessions.md](sessions.md#unanswered-requests)).
6. `done` with final text and optional `usage`.

## Reconnect behaviour

- Pending **tool** approvals and **escalations** are **re-sent** on every new subscription so a refreshed browser can answer them.
- Ongoing streaming and tool events only arrive while connected; there is no backfill of missed `token` chunks over the socket (rely on history API for past transcript).
- A reconnect with the same `client_id` marks the session active again in the presence registry, which can clear any pending push notifications for that session.

## Related code

| Piece                          | Location                                                              |
| ------------------------------ | --------------------------------------------------------------------- |
| Message models & parser        | `src/carapace/ws_models.py`                                           |
| WebSocket route & handshake    | `src/carapace/server/websocket.py` (`chat_ws`, `WebSocketSubscriber`) |
| Broadcasts from session engine | `src/carapace/session/engine.py`                                      |
| Frontend types                 | `frontend/src/lib/types.ts`                                           |
