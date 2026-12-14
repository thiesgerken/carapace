# Sessions

Sessions are the core abstraction in carapace. A session is a conversation context with its own security state, decoupled from any client: the web UI, the HTTP API and automations create and drive sessions, but don't own them.

## Session model

Each session has a `SessionState` (`models/session.py`), stored in the `state` column of its `sessions` row:

```python
class SessionState(BaseModel):
    session_id: str
    origin: SessionOrigin       # "user" (web UI or API) | "automation"
    owner: SessionOwner | None  # what the session belongs to now ({kind: "automation", id}); see automations.md
    visibility: SessionVisibility  # "foreground" | "background"; see Foreground and background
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
| `sessions`             | Session metadata (`SessionState`, plus queryable columns such as user, origin, owner (kind and id), title, archived; a check constraint keeps the owner's kind and id set together), read tracking (see [Session status](#session-status)) and the latest sandbox snapshot |
| `session_history`      | Raw Pydantic AI message history used as model conversation state                                          |
| `session_events`       | User-facing session transcript and event stream (messages, tool calls/results, approvals)                 |
| `session_usage`        | Token usage breakdown by model                                                                            |
| `session_llm_requests` | Log of every LLM request (see [debug-view.md](debug-view.md))                                             |
| `session_llm_contexts` | Latest LLM context per role (see [debug-view.md](debug-view.md#roles-and-slots))                           |
| `session_spans`        | Timing spans of finished turns (see [debug-view.md](debug-view.md#timeline))                              |
| `session_compaction`   | Compaction summary tree (see [compaction.md](compaction.md#data-model))                                   |
| `session_audit`        | Security audit trail (sentinel verdicts, decisions)                                                       |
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

A turn that ends early (cancelled, blocked by a session budget, unusable model, or an unexpected error) is closed in both the history and the events:

- The history gets a synthetic failed return for every tool call still in flight, then the terminal message as the turn's final model response, so the model sees on the next turn that the previous one did not complete.
- The events get a synthetic `tool_result` (`exit_code` 130) for every tool call of this turn still waiting for a result (calls an earlier turn left open are not touched), then a `role: "error"` event with the terminal message. The error event ends the turn like a final assistant answer does: retry, reset, fork, and compaction treat it as the turn boundary, and the web UI renders it as an error both live and after a reload.
- Access decisions (`proxy_domain`, `credential_access`, and `git_push` events, nested under the tool call that triggered them) and denied tool calls never get a `tool_result`, so a failed turn never adds synthetic results for them.

### Turns a restart cut off

A server that is killed or restarted during a turn runs none of that. Until the turn ends, its steps exist only as events (written as they happen), the history row still holds the turns before it. The session state names the running turn (`running_turn_id`): set before the turn's first user event, cleared after its terminal event, whichever way it ends (answered, failed, stopped, or cancelled before it ran). An open turn in the events alone proves nothing, since reset and fork may cut inside a turn on purpose. So the next start closes the turns that a state still names, after it has closed their [unanswered requests](#unanswered-requests) and before any session is activated:

- The events get the synthetic results of a failed turn, saying that the server restarted during the call and that it may have taken effect. A boundary row the sentinel was still reviewing ends as `unknown`/`deny` with "The server restarted before the review ended.", not as a verdict of the sentinel. Then comes an `error` event with "The server restarted during this turn and ended it before completion.", timestamped at the turn's last event.
- The history gets the turn rebuilt from its events (`rebuild_model_history_from_events()`, as uncompact and fork do): its prompts with their attachments and the messages handed to it, the finished tool calls with their results, the closed ones, and the error as its final response. The history before the turn stays as it was. Lost are what only the process had: the turn's thinking, a provider compaction inside it (its marker goes from the events; the next request sends the originals, and the provider compacts again), and the background note of a triggered turn. A fold that ran during the turn is already in the compaction tree and the events, so then the history is rebuilt from its summary and the events no fold reached. If the history had already been saved with the turn (the process died between that and the final event), it stays as it is and only the error is added.
- The turn gets a root span with status `error` (from its first to its last event), so it counts as [failed](#session-status), and the error is its reply: the session is unread.

A state whose turn already ended (the process died between the end and clearing the name) or never wrote an event is only cleared. Turns cut off before the marker existed stay open. One query finds the sessions, and each one is written in one transaction, the cleared state included. A start that dies halfway repeats the work for the rest. A session that cannot be closed (events nobody foresaw) is logged and left as it is, so it does not keep the server from starting.

A budget stop names the `/budget` shorthand that raises each reached limit, e.g. `/budget cost N` ([Chat shorthands](#chat-shorthands); over REST it is `PATCH /api/sessions/{id}` with `budget`).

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

## Session modes and controls

`SessionAttributes` carry more than privacy state:

- `private` excludes the session from knowledge commits
- `archived` hides the session from the default active list and tears down its sandbox when archiving succeeds
- `pinned` and `favorite` are UI-facing organization flags
- `unattended` creates a session without a user approval path
- `ask_mode` keeps sentinel review enabled while restricting the agent to read-only operations outside the sandbox
- `yolo_mode` bypasses sentinel review entirely

Important behavior:

- `ask_mode` and `yolo_mode` are mutually exclusive
- `PATCH /api/sessions/{id}` can switch an idle session between attended and unattended by setting `attributes.unattended`. While a turn runs, the server refuses the switch with `409`. Either switch updates the sentinel's policy. Switching to attended also rewrites completed `task_done` and `task_failed` calls in the model history as plain assistant text
- archived sessions are hidden from the default session list but can still be listed explicitly through the API and shown in the web UI
- archiving commits public sessions to knowledge and tears down the sandbox for both public and private sessions. The web UI holds the request for five seconds behind an "Archived · Undo" toast. Undo in that window, or closing the page, leaves the session as it was

The web UI also exposes turn-level controls on completed assistant turns:

- **Retry latest turn** reruns the latest completed turn from its first user message, with all of its user messages
- **Continue** replaces Retry on the error row of a failed or cancelled latest turn. A failed or cancelled turn keeps every step it finished (model responses, tool calls and results) in the history, so instead of rerunning the turn it sends a plain "Continue." message. A tool call the turn left open gets a failed result naming the unexpected error (or the cancellation), so the agent knows not to repeat it blindly. Retry on the turn's user prompt still reruns it from scratch
- **Reset to turn** rewinds the session to an earlier completed turn boundary
- **Fork** creates a new session from a chosen event boundary. The copy records its origin in `SessionState.forked_from`: the source session id and how many leading events it inherited. Resetting the copy to before that point lowers the count, since what follows is then the copy's own.

Retry and reset are WebSocket actions; fork is a REST action.

### Message queue

A message sent while a turn runs waits in the session's **queue** instead of being refused. The queue lives in its own table (`session_queue`), not in the session state that a running turn writes back whole, so it survives reloads, other devices and restarts. It holds any number of messages, each with its attachments and, for an automation run, its trigger.

- **Send**: `POST /api/sessions/{id}/messages` with `content`, `attachments` and `interrupt` (default `false`). The server decides: an idle session starts a turn and answers `{"outcome": "started", "turn_id": …}`. A busy session (a turn runs, or the history is being compacted) queues the message and answers `{"outcome": "queued", "queued_message_id": …}`. The decision and the claim of the session happen with nothing in between, so a send at the moment a turn ends neither fails nor races.
- **Starting takes the queue along.** A turn that starts in an idle session takes the whole queue in order, then the new message, as one turn with several user messages ([Turns with several user messages](#turns-with-several-user-messages)). Retry does the same after the retried turn's messages.
- **Flush.** The end of a turn that answered or was stopped starts the next turn from the whole queue. A turn the agent of an unattended session ends with `task_failed` answered: it counts as [failed](#session-status), but its queue goes on, so one verdict like "could not do it today" does not stall the runs that follow. The end of a history compaction (`/compact`, `/uncompact`, also a failed one) starts it for what was queued during the compaction: always when the queue was empty before, and for a queue a turn that failed without an answer left only when the user sent a message or marked one "send now" meanwhile, as an idle send or send now takes it along. A run alone never restarts a stalled queue. Any other end of a turn leaves the queue alone: a turn cut off by a shutdown or a deploy (the queue waits across the restart), and a turn that failed without an answer (budget reached, model disabled, provider not connected, an unexpected error), so that a session that keeps failing does not run into the same failure again by itself. The queue then waits for the next send or Retry.
- **Interrupt** is "queue, then stop": with `interrupt: true` the message joins the end of the queue and the running turn is stopped, and its end starts the next turn from the queue. During a compaction it only queues.
- **Send now**: `POST /api/sessions/{id}/queue/{queued_message_id}/send-now` (`204`) marks a queued message, and the running turn hands it to the agent at its next model call: after the current tool results, in the same request, before the agent decides its next step. The run after an answered approval picks it up too. A marked message overtakes older unmarked ones. It becomes a user message of the running turn where the agent read it (a user event with the turn's `turn_id`, a `user_message` notice, an action log entry), and it restarts the [autonomy limit](#autonomy-limit)'s count, like any user message. If the turn answers without another model call, the marked message stays queued and the turn's end starts the next turn with it like any other. A turn that ends any other way (failed without an answer, cut off by a restart) unmarks it: send now means nothing without a running turn, so it waits like any queued message. In an idle session (a queue a turn that failed without an answer left) send now starts a turn with the whole queue, in order. `409` once the message is no longer queued. Only the user marks: automations never mark their own runs.
- **Recall**: `DELETE /api/sessions/{id}/queue/{queued_message_id}` takes the message out and answers `{"content", "attachments", "trigger"}`. Once a turn has taken the message (or another client recalled it first), the answer is `409`. To change a queued message, recall it, edit it and send it again: it goes to the end of the queue.
- Reset leaves the queue alone, a fork does not copy it, and archiving keeps it. An archived session refuses send, send now and recall with `409`. A restored session's queue waits for the next send.
- Every change of the queue, and every connect, sends the whole queue to the session's sockets as a `queue` notice ([websocket-session.md](websocket-session.md)). A queued message is no `user_message` yet: that comes when a turn takes it.

In the web UI the queue is a list above the composer: a row per message with a preview, its attachment chips, a recall button and a send-now button. A run carries its automation's badge in front of the preview. A message marked send now shows "on its way" in place of the button until the agent takes it. The client keeps no queue of its own and sends every message to the server, whether a turn runs or not. Recall fills an empty composer with the message's text and attachments; when the composer holds something, a dialog asks whether to replace it, append to it (the focused choice) or cancel, and cancelling leaves the message in the queue. A recall that comes too late (`409`) says so and leaves the composer alone. An archived session offers no recall. Alt+Enter is Interrupt and sends the attachments along. A send or Interrupt that does not go out stays in the composer and the chat says why; during a turn the turn goes on. [Chat shorthands](#chat-shorthands) are never queued: the queue holds only messages for the agent, so a shorthand typed during a turn runs right away, and one the busy session refuses (`/compact`) fails visibly and stays in the composer.

### Foreground and background

A session is in the **foreground**, the user's normal field of view, or in the **background**: alive and reachable, but out of the way. New sessions start in the foreground, except those of an automation with `start_in_background`. It is independent of archived: archiving and restoring leave it alone, and archived sessions are listed in the archived section whatever their visibility. Reading, answering or writing to a session never moves it, and neither does pinning.

The user moves a session with `POST /api/sessions/{id}/visibility` and `{"visibility": "foreground" | "background"}`; the answer is the updated `SessionInfo`. It works while a turn runs and on archived sessions. A move to where the session already is changes nothing, unless it comes forward with a reason or a cause: that is a call for the user's attention even in the foreground, so it is recorded and has its event line. Every move appends an event to the conversation, never to the model history, saying who moved the session:

```json
{"role": "visibility", "visibility": "background", "actor": "user", "reason": null, "cause": null, "timestamp": "…"}
```

`actor` is `user`, `agent` or `system`. A move to the foreground by the agent carries its `reason`, in its own words; one by carapace carries a `cause` instead, a code the client translates (`needs_approval`). Both are null for the user's moves and every move to the background (`GET …/history` leaves null fields out). An open chat gets the move over its WebSocket as `{"type": "visibility_changed", "visibility", "actor", "reason", "cause", "timestamp", "event_index"}`, and the session list's socket pushes the row (`session_upserted`) as for any other change. A move forward with a reason or a cause is a call for the user's attention and sends a push (`session_foreground`, see [notifications](notifications.md)), unless another push announces it already.

The web UI's transcript shows each move as a divider, the same as the trigger header of an automation run: who moved the session, the reason or cause, and the time. From the `sm` width up it is one line, and a reason too long for it is cut with an ellipsis (the line's tooltip has it whole) while the time is never cut; on a phone it wraps centred, the time on a line of its own. The agent's move is also its `move_session` call in the turn's tool group, a row like any other call: "brought to the foreground" or "sent to the background" with the reason as its detail. A failed call, a forward without a reason, keeps the action's wording.

The **agent** moves its own session with the `move_session` tool: towards the foreground only with a short reason, which the session list shows under the session (`SessionInfo.foreground_reason`, or `foreground_cause` for carapace's moves; null again once it goes back). Calling it in a session that already is in the foreground still records the reason. The tool is the agent's only way to get the user's attention, and it exists in every session with the same definition, so the tool list never differs between sessions. The agent also sends a session to the background when the user is done with it.

A turn an automation starts in a background session tells the agent so: the message the model gets ends with a note that the user sees nothing of this session until the agent brings it forward. The note is part of that turn's own message, on every such turn, never part of the system prompt, so the cached prefix stays intact and compaction cannot fold it away. The user's bubble and the event keep the plain prompt.

**carapace** moves a session when a request in it waits on the user. A tool approval (the autonomy pause), a sentinel escalation (domain, git push) or a credential request in an attended background session brings it forward with the cause `needs_approval`, when the request appears. Once no request waits any more (answered, or closed with the turn), carapace sends it back, unless the latest move is no longer its own: a session the user or the agent moved in between stays where they put it, also when the user sent it back while several requests wait and then answers them. A server restart closes the requests that died with the previous process and sends back the sessions they brought forward. Unattended sessions never wait on the user (their escalations are denied), so they never come forward this way.

The latest move (actor, and the reason or cause of a move forward) is kept in the session state (`latest_move`), not read from the events: retrying and resetting a turn rewrite the event log, move events included.

The visibility is a column of `sessions` next to `archived` and `pinned`, since the list filters on it. `GET /api/sessions` lists foreground sessions only (see [Clients](#web-frontend-websocket)); the background is read per owner, a page at a time, and summed up by `GET /api/sessions/background-summary`.

The web UI's sidebar lists the sessions on the chat page (`/`, with or without a session). Every other page (Knowledge, Skills, Memory, Automations, Settings, Admin) shows the app's sections there instead, the current one marked, under a link back to the chats. That link carries a dot for the most pressing marker the list shows, ranked as a row ranks its own and in that marker's colour: a session that needs you, else a failure (a row, or the background line for hidden sessions), else an unread row. A running session marks nothing there. The account menu holds the same entries on every page. In the session list, every automation with a foreground session forms a group above the chats, headed by its badge, which its rows then leave out. An automation whose only session is an unpinned foreground one gets no group: that row sits among the chats with its badge. A badge opens its automation on the Automations page. The chats stay in their date groups, and pinned sessions stay on top whatever their owner. Background sessions take no rows of their own. Each automation group ends in a quiet hint with how many of its sessions are in the background and whether one is running or failed (no unread: the background is no second inbox). One more hint stands for all background chats without owner, and the last line counts the background sessions that are hidden or shown, with "Show all" while a hint is closed and "Hide all" while one is open. A click on a hint reveals its sessions in place, greyed out, five at a time with "N more"; their rows show unread, running and failed like any row. An automation without a foreground session has no group and counts only in the last line until "Show all" lists it. The menus of every row and of the chat header offer "Move to background" or "Bring to foreground", and the conversation shows each move as a line. `useBackgroundSessions` (`frontend/src/hooks/use-background-sessions.ts`) loads the summaries and the revealed pages. It follows `session_upserted` and refetches the summaries at most once a second, after a push of a background session or of one the loaded list did not have in the foreground.

A row whose title starts with an emoji shows it in a column of its own, left of the title and the time; rows without one keep the empty slot, so their text lines up. The emoji is drawn in colour by default. Settings → Appearance switches it to monochrome for this browser (stored in `localStorage`, no server setting): then it is drawn like an [automation icon](automations.md#web-ui), with Noto Emoji in the text colour. The font loads only for emoji actually drawn in it, so a browser on the coloured setting fetches none of it for session titles.

### Session status

Every `SessionInfo` the API returns carries a `status` with four independent flags. The web UI's sidebar shows one icon per row for the first one set:

- `needs_you`: the running turn waits on the user's answer to an approval or escalation (warning triangle)
- `running`: a turn is running (spinner)
- `failed`: the latest turn failed and the user has not looked at the session since (red circle). It clears once the session is read or its next turn succeeds. A turn the agent of an unattended session ends with `task_failed` failed too, though it answered. A turn the user cancelled is interrupted, not failed
- `unread`: the agent replied after the user last looked at the session (dot)

Every turn ends in a reply: its answer, or the error or interruption that stopped it. A reply is unread unless the session is actively handled (see [presence](notifications.md#presence-model)) when it lands, whoever started the turn. A presence heartbeat that marks the session active marks it read. Both timestamps (`last_reply_at`, `last_read_at`) are columns of the `sessions` table, written apart from the session state, so marking a session read never races a turn saving its state. Failed needs no column of its own: the root span of a turn's timeline keeps how the turn ended, so a session is failed when its latest root span ended in an error (`task_failed` included) and it is unread. Running and needs-you come from the engine's in-memory state, so `GET /api/sessions` lays the live status over its cached page.

Status changes reach the web UI over `/api/sessions/events`, a WebSocket per user (same authentication as `/api/chat/{session_id}`). On a turn's start and end, an approval or escalation being raised or answered, and a session being marked read, it pushes the session's row: `{"type": "session_upserted", "session": SessionInfo}`. The same socket carries the changes of the user's automation runs (`automation_run`, see [automations.md](automations.md#run-history)). That is metadata only, never messages. The socket only pushes; a client reloads the list on every reconnect, so events it missed while disconnected don't matter. The push hub is in-process, like the engine state behind it.

### Session budgets

`SessionBudget` caps a session's totals: input tokens, output tokens, actual and equivalent cost in USD (see below), and tool calls. It also holds the autonomy limit (see below). A new session starts from the user's default budget (**Settings** -> **Account**) if it sets any limit, otherwise from the platform default (**Admin** -> **Models**). Once one of the totals is reached, the next LLM call ends the turn with a "Session budget reached" error.

The totals count every model request as soon as its response arrives, including those of a running agent turn, and are saved right then (`session_usage`). So the checks before the sentinel's, compaction's and the sandbox's LLM calls already see what the running turn spent so far, and a server killed during a turn loses at most the request that was running (for the request count, the last finished one too; its tokens and cost are in). A turn that fails keeps its finished requests in the totals as well. The agent's own run checks the budget when it starts and after each approval pause, not before each of its requests; only the output limit is enforced per request, by pydantic-ai.

Per session, limits change in two places, which share one parser (`parse_budget_limit`) and one setter (`SessionEngine.update_session_budget`):

- `/budget input N`, `/budget output N`, `/budget cost N`, `/budget equivalent_cost N`, `/budget tools N`, `/budget autonomy N`. `N` accepts `k`/`M` suffixes for counts; `0` clears a limit.
- The **Budget** section of the session drawer in the web UI: click a limit, enter a value (same syntax), leave it empty for no limit. It sends `PATCH /api/sessions/{id}` with `{"budget": {"input_tokens": "100k"}}`; `null` clears a limit, omitted fields stay unchanged, and an invalid value is rejected with `400` before anything in the request is applied.

Both paths broadcast a `status` message with the new `budget` to every connected WebSocket client, so the budget gauges and the drawer refresh in every tab. `GET`/`PATCH /api/sessions/{id}` return the current limits as `budget`. The drawer's **Budget** section shows the current value of every gauge next to its limit.

The **Usage** section of the drawer shows the `/usage` breakdown. Clicking a gauge under the input opens it. It loads `GET /api/sessions/{id}/usage` (the same payload as the `/usage` shorthand), which reads in-memory state without the session lock, so it answers while a turn runs. While open, it reloads when an LLM request starts or ends and on every usage update.

### Actual and equivalent cost

Cost is tracked twice, because subscription models are not billed per token:

- **Cost** (actual, `cost_usd`, `/budget cost N`): what the session costs in real money. Pay-per-token models count with the provider-reported cost or, without one, their list price. Subscription models add nothing.
- **Equivalent cost** (`equivalent_cost_usd`, `/budget equivalent_cost N`): the list price of everything, subscription usage included, i.e. what the session would have cost on the API. It is always at least the actual cost, and the same as it for sessions without subscription usage.

A model counts as a subscription model by its provider (`SUBSCRIPTION_PROVIDERS` in `models/config.py`, today only `openai-codex`, see [chatgpt-subscription.md](chatgpt-subscription.md)). In a mixed session, e.g. the agent on a ChatGPT subscription and the sentinel on a pay-per-token API, only the API part is actual cost.

Both are limited independently, and reaching either one blocks the next LLM call with a message naming the limit and its `/budget` key. The cost gauge shows with a limit, as the other gauges do; the equivalent cost gauge shows with a limit or as soon as the session used a subscription model, then without a limit. `/usage` shows one cost per model, marking subscription models ("$0.42 · subscription"), and the actual cost per category and in total, with "(≈ $X equivalent)" added where subscription usage makes it differ (for the total: whenever the equivalent cost gauge shows). The session drawer shows the equivalent total under the same rule.

Migration 0010 renamed every stored cost limit (platform default, user defaults, sessions) to an equivalent cost limit, since the old limit already priced subscription usage at list price. The actual cost limit starts unset.

### Autonomy limit

The **autonomous streak** is the tool calls the agent attempted since the last human interaction. The **autonomy limit** (`SessionBudget.autonomous_tool_calls`, `/budget autonomy N`) caps it. It is loop protection, not security: it applies in YOLO mode too, where nobody watches the agent.

What counts: every tool call attempt, including calls whose command then fails or whose boundary request is denied, since a model looping on failing calls is exactly the case to catch. Output tools (`task_done`, `task_failed`), access decisions nested under a tool call (`proxy_domain`, `credential_access`, `git_push`), and the re-run of a call the user approved don't count. The total `tool_calls` budget is separate and counts allowed calls only.

What resets the streak:

- a new user message,
- any approval or escalation the user resolves, allow or deny, except a deny of an autonomy-limit approval.

Sentinel approvals and unreviewed tool calls never reset it. Once the limit stopped the agent (see below), only the next user message lifts the stop; changing the limit lifts it too.

On reaching the limit:

- **Attended sessions** pause. Every call over the limit asks for approval with "Autonomy limit reached (N tool calls without you)", through the normal approval cards in the web UI. Allowing at least one card of a batch resets the streak, and the allowed calls run as if the limit had not been hit: "continue" is no verdict on the call itself, so it is not recorded as a user decision in the sentinel's action log. A denied card tells the model "Autonomy limit reached. Stop calling tools and report what you have." If the user allowed none of the autonomy cards of a batch, the next tool call ends the turn with a budget stop (`/budget autonomy N`), whatever else the user decided in that batch.
- **Unattended sessions** (`attributes.unattended`, the default for automations) have no one to ask: every call of the batch that crosses the limit is denied with the same wrap-up instruction, so an automation still ends with a report. The next tool call ends the turn with a budget stop. Automations with `persistent_session_id` are attended and pause instead.

There is no timeout on the pause, and a pending autonomy approval is closed like any other approval when the server restarts. The streak lives in memory on the active session; a restart resets it. The chat input shows it as the "Autonomy" gauge.

The platform default is 100 (`default_session_budget.autonomous_tool_calls`), overridable per user and per session like the other limits. A user default budget with any limit replaces the platform one as a whole, so **Settings** -> **Account** starts a new user default from the platform's autonomy limit, and migration 0009 added 100 to every stored user default that had a limit.

As a stopgap for model loops the per-tool-call streak doesn't see (e.g. calls that fail argument validation and never reach a tool), one agent run may make at most three times the autonomy limit in model requests. Hitting it ends the turn with an error like any other budget stop. Without an autonomy limit there is no request limit either: the user turned loop protection off.

## Automations and automation-linked sessions

Automations are a built-in feature. They can create fresh automation sessions or reuse a persistent attended session, and the resulting session records the latest automation run metadata in `latest_automation_run`.

See [automations.md](automations.md) for the automation definition format, scheduler behavior, and REST API.

## Notifications and presence

carapace also keeps a separate notification state for each session. This state is not part of `SessionState`; it lives in a dedicated notification store plus a runtime presence registry.

See [notifications.md](notifications.md) for the full backend model, config, delivery, and API details.

Short version:

- subscriptions live in the `notification_subscriptions` table
- delivery is filtered by per-device preferences and suppressed while a session is actively handled
- active handling is driven by web presence
- pending notifications are cleared again when the user returns to the session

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

`GET /api/sessions/background-summary` returns one entry per owner with unarchived background sessions, newest background activity first: `{"owner": {"kind", "id", "name", "icon"} | null, "count", "running", "failed"}`, `null` standing for all chats without owner. `running` is live, like a row's status. `failed` says that one of them has a failed latest turn the user has not looked at since, the same [failure marker](#session-status) a row shows.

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

The session list's own socket, `/api/sessions/events`, is described under [Session status](#session-status).

Message `type` values, JSON fields, authentication, and what the server sends on a **fresh connect** (including replay of pending approvals and escalations) are documented in **[websocket-session.md](websocket-session.md)**.

The web UI authenticates with a `ticket` query parameter from `POST /api/auth/ws-ticket`; the `carapace_session` cookie issued by `POST /api/auth/login` and an `api_key` query parameter work too. The optional WebSocket query parameters are `client_id`, used to keep interactive presence stable across reconnects, and `observe=true` for a connection that only watches the session and registers no presence (the debug view).

For presence tracking, the frontend also posts REST heartbeats and may attach a stable `client_id` query parameter to the WebSocket so reconnects map back to the same interactive client.

---

## Chat shorthands

The web UI's composer offers slash shorthands. The server parses no commands: the UI resolves a shorthand into REST calls and shows the result as a card in the chat, which is not kept in the history and is gone after a reload. A line starting with `/` that is no shorthand goes to the agent as a normal message.

| Shorthand                                       | REST                                                           |
| ----------------------------------------------- | -------------------------------------------------------------- |
| `/help`                                         | none: the UI lists its shorthands                              |
| `/session`                                      | none: the session id and origin the UI knows                   |
| `/skills`                                       | `GET /api/knowledge/skills`                                    |
| `/retitle [title]`                              | `PATCH /api/sessions/{id}` with `title`, or `POST …/title/generate` without one |
| `/budget [metric value]`                        | shows the budget gauges, or `PATCH /api/sessions/{id}` with `budget` (`0` clears a limit) |
| `/usage`                                        | `GET /api/sessions/{id}/usage`                                 |
| `/compact [focus]`                              | `POST /api/sessions/{id}/compaction` (see [compaction.md](compaction.md#compacting-on-demand)) |
| `/uncompact`                                    | `DELETE /api/sessions/{id}/compaction` (debug aid)            |
| `/reload`                                       | `POST /api/sessions/{id}/sandbox/wipe`. **Deletes the workspace, including unpushed commits and edits.** To sync, use [Pull](git.md#syncing-from-the-ui-and-api). |
| `/models`                                       | `GET /api/models`                                              |
| `/model [all] [NAME\|reset]`                    | `PATCH /api/sessions/{id}` with every `*_model_name` (`null` resets) |
| `/model [agent\|sentinel\|title\|compaction] [NAME\|reset]` | `PATCH` with that role's model; for `title` then `POST …/title/generate`, so the new model retitles the session |

Pulling from and pushing to an external Git remote are no shorthands; the web UI does them over REST (`POST /api/git/pull`, `POST /api/git/push`).

---

## Approval gate

For the two questions you can get in the chat, see [Why am I being asked?](before-you-chat.md#why-am-i-being-asked).

The approval gate holds tool calls over the [autonomy limit](#autonomy-limit) for the user. Tool calls are never escalated by the sentinel; its escalations of boundary requests and pushes have their own messages (domain access, credential access, git push). The flow:

1. Agent loop receives `DeferredToolRequests` (tools that need approval)
2. `ApprovalRequest` is broadcast to all session subscribers (WebSocket clients)
3. The request includes the reason ("Autonomy limit reached (N tool calls without you)"), tool name, and arguments
4. Agent loop blocks waiting on the approval queue
5. User approves or denies in the web UI, or a script with `POST /api/sessions/{id}/approvals/{request_id}`
6. `ApprovalResponse` is routed back through the approval queue
7. Agent resumes with the approved tools (denied tools receive a `ToolDenied` message)

### Proxy domain approvals

A separate approval flow handles domain requests from sandbox containers:

1. Sandbox container makes an outbound request through the proxy
2. Proxy checks the domain against what the running exec has been approved for
3. If unknown, proxy calls the sentinel via the security module
4. If sentinel escalates, a `DomainAccessApprovalRequest` is sent to subscribers
5. User decides (allow/deny)
6. Decision is applied and the proxy responds

### Unanswered requests

An approval request (tool, domain access, git push, or credential) can only be answered while the turn that raised it is still running. When a turn ends with a request still open (cancelled, failed, or completed while an escalation was pending), carapace closes it before the turn's terminal event (final assistant answer or error): it appends the regular response event with `decision` `denied` (tool) or `deny` (escalation), `decision_source: "system"`, and the message "Turn ended before a decision was made." Any escalation callback still blocked on the request is released with a denial.

An escalation (domain access, git push, or credential) belongs to the `exec` whose request raised it and closes the same way already when that `exec` ends, with the message "Command ended before a decision was made.": the command that asked is gone, and the agent is told what happened ([security.md](security.md#when-the-exec-ends)). The task that waits for an answer closes its request too if it is cancelled ("The request was cancelled before a decision was made."). Archiving or deleting a session closes its open escalations with "Session was closed before a decision was made."

A server restart kills turns without that cleanup, so the server closes such leftover requests in the same way at startup, before any session is activated, and then ends the turns themselves ([Turns a restart cut off](#turns-a-restart-cut-off)). Clients therefore never see an actionable request that nothing waits for anymore.
