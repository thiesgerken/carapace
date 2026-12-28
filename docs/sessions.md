# Sessions

Sessions are the core abstraction in carapace. A session is a conversation context with its own security state, decoupled from any client: the web UI, the HTTP API and automations create and drive sessions, but don't own them.

## Session model

Each session has a `SessionState` (`models/session.py`), stored in the `state` column of its `sessions` row:

```python
class SessionState(BaseModel):
    session_id: str
    origin: SessionOrigin       # "user" (web UI or API) | "automation"
    owner: SessionOwner | None  # what the session belongs to now ({kind: "automation", id}); see automations.md
    visibility: SessionVisibility  # "foreground" | "background"; see session-controls.md#foreground-and-background
    title: str | None           # auto-generated after first messages
    agent_model_name: str | None
    sentinel_model_name: str | None
    title_model_name: str | None
    compaction_model_name: str | None
    attributes: SessionAttributes  # private / archived / pinned / favorite / unattended / ask_mode / yolo_mode
    approved_operations: list[str]
    budget: SessionBudget
    created_at: datetime
    last_active: datetime
    latest_automation_run: SessionAutomationRunContext | None
    knowledge_last_committed_at: datetime | None
    knowledge_last_archive_path: str | None
    knowledge_last_export_hash: str | None
    knowledge_last_commit_trigger: str | None
    forked_from: SessionFork | None
    memory: MemorySnapshot | None        # frozen memory block of the agent prompt
    skill_catalog: list[SkillInfo] | None  # frozen skill catalog of the agent prompt
    compacted_through: datetime | None
```

Each session also has an `ActiveSession` in-memory object (when loaded) that holds:

- `SessionSecurity` — action log, audit trail, sentinel evaluation count
- `Sentinel` — LLM sentinel agent with shadow conversation
- `UsageTracker` — token usage with cost tracking
- Subscriber list — connected WebSocket clients
- Approval queues — for tool and proxy domain approvals

## Session persistence

Sessions are stored in carapace's database (`database/models.py`), one table per kind of state, all keyed by session ID:

| Table                  | Contents                                                                                                  |
| ---------------------- | --------------------------------------------------------------------------------------------------------- |
| `sessions`             | Session metadata (`SessionState`, plus queryable columns such as user, origin, owner (kind and id), title, archived; a check constraint keeps the owner's kind and id set together), read tracking (see [Session status](session-controls.md#session-status)) and the latest sandbox snapshot |
| `session_history`      | Raw Pydantic AI message history used as model conversation state                                          |
| `session_events`       | User-facing session transcript and event stream (messages, tool calls/results, approvals)                 |
| `session_usage`        | Token usage breakdown by model                                                                            |
| `session_llm_requests` | Log of every LLM request (see [debug-view.md](debug-view.md))                                             |
| `session_llm_contexts` | Latest LLM context per role (see [debug-view.md](debug-view.md#roles-and-slots))                           |
| `session_spans`        | Timing spans of finished turns (see [debug-view.md](debug-view.md#timeline))                              |
| `session_compaction`   | Compaction summary tree (see [compaction.md](compaction.md#data-model))                                   |
| `session_audit`        | Security audit trail (sentinel verdicts, decisions)                                                       |
| `pending_notifications` | Pushes that devices may still show (see [notifications.md](notifications.md#suppression-and-clear-behavior)) |
| `session_sentinel`, `session_action_log` | Sentinel state: shadow conversation and action log                                      |

`$CARAPACE_DATA_DIR/sessions/<session_id>/` holds a session's files: sent and uploaded files (`files/`), the Docker runtime's workspace (`workspace/`), and the in-flight LLM request (`llm_activity.yaml`). Deleting a session removes its rows (by foreign-key cascade) and this directory.

Sessions persist across server restarts. The sentinel state (action log and shadow conversation) is persisted too and loaded when a session is reactivated, so the sentinel continues where it stopped (see [security.md](security.md#sentinel-state)).

History and events serve different purposes:

- The history (`session_history`) stores the full `ModelMessage` sequence that is fed back into Pydantic AI on the next turn. This is the model-side conversation state.
- The events (`session_events`) store the normalized session transcript used by the UI and APIs. It includes items that do not belong in model history, such as approval requests/responses and other operational events.
- The REST history endpoint reads the events as the user-facing transcript source.
- Retry, reset, fork, and knowledge export align both by completed turns, but they do not collapse them into a single source of truth.

### Turns with several user messages

A turn can hold more than one user message: several it starts with, and (with "send now") messages handed to it between tool calls. Each one is its own user event with the turn's `turn_id` (and, for an automation run, its `trigger`), and its own entry in the sentinel's action log. On the model side the messages a turn starts with are one request with one user prompt part per message, and a handed-over message rides in the request with the tool returns it follows.

Everything that counts or cuts turns (completed turns, retry, reset, fork, the rewind entry's turn count, compaction) finds the boundaries the same way:

- **Events**: a user event starts a turn unless it carries the `turn_id` of the turn already open. A user event without a `turn_id` (written before turns had ids) always starts one. A turn ends at its final assistant event or its error event. Other events, such as foreground/background moves, never move a boundary. Reset and fork still cut at an event index, also inside a turn.
- **History**: a turn starts at a request with user prompt parts and no tool returns or retry feedback (what pydantic-ai sends back on a response without usable output). A handed-over message rides in that request.

Retry cuts before the turn's first user event and starts a new turn with all of its user messages, stacked, with their attachments and triggers. Existing sessions have one user message per turn, so they cut exactly as before. That includes a turn a restart cut off before its end: the next user message has a new `turn_id`, so it starts a turn of its own instead of joining the unfinished one.

### Failed turns

A turn that ends early (cancelled, blocked by a session budget, unusable model, a [sandbox that died](sandbox.md#a-container-that-dies-under-a-command), or an unexpected error) is closed in both the history and the events:

- The history gets a synthetic failed return for every tool call still in flight, then the terminal message as the turn's final model response, so the model sees on the next turn that the previous one did not complete.
- The events get a synthetic `tool_result` (`exit_code` 130) for every tool call of this turn still waiting for a result (calls an earlier turn left open are not touched), then a `role: "error"` event with the terminal message. The error event ends the turn like a final assistant answer does: retry, reset, fork, and compaction treat it as the turn boundary, and the web UI renders it as an error both live and after a reload.
- Access decisions (`proxy_domain`, `credential_access`, and `git_push` events, nested under the tool call that triggered them) and denied tool calls never get a `tool_result`, so a failed turn never adds synthetic results for them.

### Turns a restart cut off

A server that is killed or restarted during a turn runs none of that. Until the turn ends, its steps exist only as events (written as they happen), the history row still holds the turns before it. The session state names the running turn (`running_turn_id`): set before the turn's first user event, cleared after its terminal event, whichever way it ends (answered, failed, stopped, or cancelled before it ran). An open turn in the events alone proves nothing, since reset and fork may cut inside a turn on purpose. So the next start closes the turns that a state still names, after it has closed their [unanswered requests](session-controls.md#unanswered-requests) and before any session is activated:

- The events get the synthetic results of a failed turn, saying that the server restarted during the call and that it may have taken effect. A boundary row the sentinel was still reviewing ends as `unknown`/`deny` with "The server restarted before the review ended.", not as a verdict of the sentinel. Then comes an `error` event with "The server restarted during this turn and ended it before completion.", timestamped at the turn's last event.
- The history gets the turn rebuilt from its events (`rebuild_model_history_from_events()`, as uncompact and fork do): its prompts with their attachments and the messages handed to it, the finished tool calls with their results, the closed ones, and the error as its final response. The history before the turn stays as it was. Lost are what only the process had: the turn's thinking, a provider compaction inside it (its marker goes from the events; the next request sends the originals, and the provider compacts again), and the background note of a triggered turn. A fold that ran during the turn is already in the compaction tree and the events, so then the history is rebuilt from its summary and the events no fold reached. If the history had already been saved with the turn (the process died between that and the final event), it stays as it is and only the error is added.
- The turn gets a root span with status `error` (from its first to its last event), so it counts as [failed](session-controls.md#session-status), and the error is its reply: the session is unread.

A state whose turn already ended (the process died between the end and clearing the name) or never wrote an event is only cleared. Turns cut off before the marker existed stay open. One query finds the sessions, and each one is written in one transaction, the cleared state included. A start that dies halfway repeats the work for the rest. A session that cannot be closed (events nobody foresaw) is logged and left as it is, so it does not keep the server from starting.

A budget stop names the `/budget` shorthand that raises each reached limit, e.g. `/budget cost N` ([Chat shorthands](session-controls.md#chat-shorthands); over REST it is `PATCH /api/sessions/{id}` with `budget`).

## Knowledge commits

carapace can optionally commit session histories into the Git-backed knowledge repository. This is a secondary persistence path for long-term recall, not the primary runtime store.

- The canonical committed artifact is `conversation.json`
- Session snapshots are written under `<knowledge_dir>/sessions/YYYY/MM/<session_id>/conversation.json` by default
- The payload is built from the normalized session event log, so it includes user messages, assistant replies, tool calls, tool results, approvals, and event timestamps
- The payload carries a `schema_version` (currently 4) next to `session`, `archive` and `history`. Readers outside carapace gate on it, so a breaking change to the payload's shape (a renamed, removed or re-typed field) bumps it. Version 1 had `session.channel_type` and `session.channel_ref` where version 2 has `session.origin` (`user` or `job`) and `session.job_id` (the job's id, `null` for a user session). Version 3 renames jobs to automations: `session.origin` is `user` or `automation`, and `session.automation_id` replaces `session.job_id`. Version 4 replaces `session.automation_id` with `session.owner` (`{"kind": "automation", "id": ...}` or `null`): what the session belongs to when it was committed, which is not always where it came from
- The user event of an automation run's turn has a `trigger` (`automation_id`, `automation_name`, `automation_icon`, `kind`, `triggered_at`; see [automations.md](automations.md#trigger-header)). It is an added field, so the schema version stays; older runs have none. `automation_icon` is added to it the same way: optional, `null` without an icon, missing on triggers recorded before it
- A turn with several user messages has one user event per message, all with the turn's `turn_id` ([Turns with several user messages](#turns-with-several-user-messages)). They are added entries of the existing shape, so the schema version stays; a reader that takes every user event as the start of a turn should group them by `turn_id`
- A snapshot is only rewritten when its session is committed again, so the repo keeps older versions next to the current one. Autosave skips sessions without activity since their last commit; a manual commit rewrites a snapshot of an older version even if the session itself is unchanged
- A forked session's snapshot has `session.forked_from` (`session_id`, `event_count`): its first `event_count` history entries are copies of the source's, with the source's timestamps. Readers that index archives (e.g. search) skip them so each turn appears once, under the session it was written in. Other snapshots don't have the key.
- Sessions themselves live primarily in the database (see [Session persistence](#session-persistence))

### Privacy model

See [Who can see what, and what remains?](before-you-chat.md#who-can-see-what-and-what-remains) for the consequences of this choice.

- Every session has an `attributes.private` flag in `SessionState`
- New sessions start public unless the caller explicitly sets them private
- Private sessions are excluded from manual commits to knowledge and from autosave commits
- Making a public session private leaves its last committed snapshot in the **current tree** as well as in Git history. Deleting the session while it is private leaves that snapshot in place too.

### Save triggers

- **Manual**: the web UI exposes a "Commit to knowledge" action for public sessions
- **Automatic**: when `sessions.commit.autosave_enabled` is true, the server periodically checks for inactive public sessions and commits them after `sessions.commit.autosave_inactivity_hours`
- **Deletion**: if `sessions.commit.delete_from_knowledge_on_session_delete` is true, deleting a public session attempts to remove its snapshot and commit the removal. Cleanup failure does not stop session deletion.

## Session lifecycle

- Sessions are **persistent** — they survive carapace restarts
- **Containers** are ephemeral: destroyed after an idle timeout (configurable, default 60 min). When the user sends a new message after containers expire, they are recreated. See [sandbox.md](sandbox.md).
- **Title generation**: After the 1st and 3rd user messages, a title is auto-generated using a lightweight LLM model. The 3rd-message run sees the current title and keeps it unless the topic has clearly changed
- **Privacy**: Sessions start public by default unless the creator explicitly marks them private
- **Deletion**: Sessions can be deleted via the REST API (`DELETE /api/sessions/{id}`), which also cleans up any running sandbox container and may remove the committed `conversation.json` from the knowledge repo

---

## Clients

A client follows a session through the `SessionSubscriber` protocol, which defines callbacks for receiving streamed tokens, tool call info, approval requests, and other events.

### Web Frontend (WebSocket)

The interactive client. A Next.js web app connects to the carapace server via WebSocket.

**REST API:**

| Endpoint                              | Method   | Description                                                                    |
| ------------------------------------- | -------- | ------------------------------------------------------------------------------ |
| `/api/sessions`                       | `POST`   | Create a new session                                                           |
| `/api/sessions`                       | `GET`    | List sessions (`include_archived`, `include_message_count`, `limit`, `cursor`, `visibility`, `owner`) |
| `/api/sessions/background-summary`    | `GET`    | Background sessions per owner: count, whether one is running and whether one failed unseen |
| `/api/sessions/search`                | `GET`    | Search titles, or with `fulltext=true` also chat messages (`q`, `fulltext`)    |
| `/api/sessions/{id}`                  | `GET`    | Get session details                                                            |
| `/api/sessions/{id}`                  | `PATCH`  | Update session attributes, model overrides, and budget limits                  |
| `/api/sessions/{id}/fork`             | `POST`   | Fork a session from a chosen event boundary                                    |
| `/api/sessions/{id}/visibility`       | `POST`   | Move the session to the foreground or the background                           |
| `/api/sessions/{id}`                  | `DELETE` | Delete session + cleanup sandbox                                               |
| `/api/sessions/{id}/knowledge/commit` | `POST`   | Commit the session snapshot into the knowledge repo                            |
| `/api/sessions/{id}/history`          | `GET`    | Get chat history (optional `limit` param)                                      |
| `/api/sessions/{id}/sandbox`          | `GET`    | Get sandbox status and storage snapshot                                        |
| `/api/sessions/{id}/artifacts`        | `GET`    | List the session artifacts (see [artifacts](artifacts.md#session-artifacts))   |
| `/api/sessions/{id}/sandbox/up`       | `POST`   | Start or warm the sandbox                                                      |
| `/api/sessions/{id}/sandbox/down`     | `POST`   | Stop or scale down the sandbox                                                 |
| `/api/sessions/{id}/sandbox/wipe`     | `POST`   | Destroy the workspace and start fresh later. **Unpushed changes are lost.** To sync, use [Pull](git.md#syncing-from-the-ui-and-api). |

`GET /api/sessions` pages in a fixed order: active sessions before archived ones, pinned first within each, then most recently active. Active means unarchived and in the foreground; archived sessions come whatever their visibility.

With `visibility=background&owner=…` the same endpoint returns one owner's unarchived background sessions instead: `owner=automation:<id>` for an automation's, `owner=none` for the chats without owner. They come newest first, without pinned-first, so revealed rows sit where they belong. The cursor is opaque and continues after the last row of the previous page (by `last_active` and session id), so sessions arriving at the top in between don't repeat rows. `owner` is required there (`400` otherwise), and so is leaving out `include_archived`.

With `owner=…` alone the endpoint returns that owner's sessions in both visibilities, the same way paged and ordered, archived ones only with `include_archived`. The automation page loads its run history this way (archived runs included) and offers the chats without owner, together with the automation's own sessions, as its persistent session: from the server, not from the sidebar's foreground list. `visibility=foreground` with an `owner` is a `400`.

`GET /api/sessions/background-summary` returns one entry per owner with unarchived background sessions, newest background activity first: `{"owner": {"kind", "id", "name", "icon"} | null, "count", "running", "failed"}`, `null` standing for all chats without owner. `running` is live, like a row's status. `failed` says that one of them has a failed latest turn the user has not looked at since, the same [failure marker](session-controls.md#session-status) a row shows.

`GET /api/sessions/search` returns at most 50 of the user's sessions, active and archived alike, most recently active first. It matches `q` as a case-insensitive substring of the title; `fulltext=true` also matches the text of user and assistant messages (no tool calls or tool output) and returns a snippet around the first matching message. It scans the event rows without a full-text index. A blank `q` is a 422.

**Notification API:**

| Endpoint                                            | Method   | Description                                                                      |
| --------------------------------------------------- | -------- | -------------------------------------------------------------------------------- |
| `/api/notifications/subscriptions`                  | `GET`    | List current subscriptions for the authenticated owner key                       |
| `/api/notifications/subscriptions`                  | `POST`   | Create or update a push subscription                                             |
| `/api/notifications/subscriptions/{id}`             | `DELETE` | Remove a push subscription                                                       |
| `/api/notifications/subscriptions/{id}/preferences` | `PATCH`  | Update per-device notification preferences                                       |
| `/api/notifications/subscriptions/{id}/test`        | `POST`   | Send a test notification to one subscription                                     |
| `/api/notifications/subscriptions/{id}/presence`    | `POST`   | Update presence for a subscription-backed client and refresh expiry              |
| `/api/notifications/presence`                       | `POST`   | Update interactive presence for clients that are not tied to a push subscription |

**Other useful REST endpoints:**

| Endpoint        | Method         | Description                                               |
| --------------- | -------------- | --------------------------------------------------------- |
| `/api/models`   | `GET`          | Return the configured model catalog                       |
| `/api/meta`     | `GET`          | Return server metadata such as version                    |
| `/api/automations`     | `GET` / `POST` | List or create automations                                       |

**WebSocket protocol** (`/api/chat/{session_id}`):

The session list's own socket, `/api/sessions/events`, is described under [Session status](session-controls.md#session-status).

Message `type` values, JSON fields, authentication, and what the server sends on a **fresh connect** (including replay of pending approvals and escalations) are documented in **[websocket-session.md](websocket-session.md)**.

The web UI authenticates with a `ticket` query parameter from `POST /api/auth/ws-ticket`; the `carapace_session` cookie issued by `POST /api/auth/login` and an `api_key` query parameter work too. The optional WebSocket query parameters are `client_id`, used to keep interactive presence stable across reconnects, and `observe=true` for a connection that only watches the session and registers no presence (the debug view).

For presence tracking, the frontend also posts REST heartbeats and may attach a stable `client_id` query parameter to the WebSocket so reconnects map back to the same interactive client.
