# Session controls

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
- archiving commits public sessions to knowledge and tears down the sandbox for both public and private sessions. The web UI holds the request for five seconds behind an "Archived · Undo" toast. Undo in that window, or closing the page, leaves the session as it was. The chat header shows archiving as a button of its own (disabled while a turn runs, "Unarchive" on an archived session); a sidebar row offers it in its menu

The web UI also exposes turn-level controls on completed assistant turns:

- **Retry latest turn** reruns the latest completed turn from its first user message, with all of its user messages
- **Continue** replaces Retry on the error row of a failed or cancelled latest turn. A failed or cancelled turn keeps every step it finished (model responses, tool calls and results) in the history, so instead of rerunning the turn it sends a plain "Continue." message. A tool call the turn left open gets a failed result naming the unexpected error (or the cancellation), so the agent knows not to repeat it blindly. Retry on the turn's user prompt still reruns it from scratch
- **Reset to turn** rewinds the session to an earlier completed turn boundary
- **Fork** creates a new session from a chosen event boundary. The copy records its origin in `SessionState.forked_from`: the source session id and how many leading events it inherited. Resetting the copy to before that point lowers the count, since what follows is then the copy's own.

Retry and reset are WebSocket actions; fork is a REST action.

## Message queue

A message sent while a turn runs waits in the session's **queue** instead of being refused. The queue lives in its own table (`session_queue`), not in the session state that a running turn writes back whole, so it survives reloads, other devices and restarts. It holds any number of messages, each with its attachments and, for an automation run, its trigger.

```mermaid
stateDiagram-v2
    state "Next turn" as Next
    state "Queued" as Q
    state "This turn" as Now
    state "Stalled" as Wait
    [*] --> Q: Busy send
    Q --> Now: Send now<br/>Next model call
    Q --> Wait: Failure with no<br/>answer or restart
    Wait --> Next: Send, Retry<br/>or Send now
    Q --> Next: Answer, even<br/>task_failed, or<br/>Stop / Interrupt
```

- **Send**: `POST /api/sessions/{id}/messages` with `content`, `attachments` and `interrupt` (default `false`) returns `{"outcome": "started", "turn_id": …}` or `{"outcome": "queued", "queued_message_id": …}`. Busy means a turn or compaction is running. The decision and the claim of the session happen with nothing in between, so a send at the moment a turn ends neither fails nor races.
- **Order.** A new turn takes the whole queue in order, even when **Send now** restarts a stalled queue. An idle send starts a turn with the new message after the queue ([Turns with several user messages](sessions.md#turns-with-several-user-messages)). Retry takes the queue after the retried turn's messages. An unattended `task_failed` verdict counts as [failed](#session-status) but is an answer. Failure without an answer (budget reached, model disabled, provider not connected, unexpected error) leaves the queue waiting rather than repeating the failure. A shutdown or deploy also leaves it waiting across the restart.
- **Interrupt** (`interrupt: true`) appends the message before stopping the turn. During compaction it only queues.
- **Send now**: `POST /api/sessions/{id}/queue/{queued_message_id}/send-now` (`204`) marks the message if the session is busy. Only a running turn can take a marked message ahead of older unmarked ones. It joins the request after the current tool results, even on resuming after approval. It becomes a user message of the running turn where the agent read it (a user event with the turn's `turn_id`, a `user_message` notice, an action log entry), and it restarts the [autonomy limit](budgets-and-cost.md#autonomy-limit)'s count, like any user message. If no further model call comes, the message follows the ordinary queue path. A failure without an answer or a restart clears the mark. `409` once the message is no longer queued. Only the user marks: automations never mark their own runs.
- **Compaction.** The end of a history compaction (`/compact`, `/uncompact`, also a failed one) starts a turn for what was queued during the compaction: always when the queue was empty before, and for a queue a turn that failed without an answer left only when the user sent a message or marked one "send now" meanwhile, as an idle send or send now takes it along. A run alone never restarts a stalled queue.
- **Recall**: `DELETE /api/sessions/{id}/queue/{queued_message_id}` takes the message out and answers `{"content", "attachments", "trigger"}`. Once a turn has taken the message (or another client recalled it first), the answer is `409`. To change a queued message, recall it, edit it and send it again: it goes to the end of the queue.
- Reset leaves the queue alone, a fork does not copy it, and archiving keeps it. An archived session refuses send, send now and recall with `409`. A restored session's queue waits for the next send.
- Every change of the queue, and every connect, sends the whole queue to the session's sockets as a `queue` notice ([websocket-session.md](websocket-session.md)). A queued message is no `user_message` yet: that comes when a turn takes it.

In the web UI the queue is a list above the composer: a row per message with a preview, its attachment chips, a recall button and a send-now button. A run carries its automation's badge in front of the preview. A message marked send now shows "on its way" in place of the button until the agent takes it. The client keeps no queue of its own and sends every message to the server, whether a turn runs or not. Recall fills an empty composer with the message's text and attachments; when the composer holds something, a dialog asks whether to replace it, append to it (the focused choice) or cancel, and cancelling leaves the message in the queue. A recall that comes too late (`409`) says so and leaves the composer alone. An archived session offers no recall. Alt+Enter is Interrupt and sends the attachments along. A send or Interrupt that does not go out stays in the composer and the chat says why; during a turn the turn goes on. [Chat shorthands](#chat-shorthands) are never queued: the queue holds only messages for the agent, so a shorthand typed during a turn runs right away, and one the busy session refuses (`/compact`) fails visibly and stays in the composer.

## Foreground and background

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

The visibility is a column of `sessions` next to `archived` and `pinned`, since the list filters on it. `GET /api/sessions` lists foreground sessions only (see [Clients](sessions.md#web-frontend-websocket)); the background is read per owner, a page at a time, and summed up by `GET /api/sessions/background-summary`.

The web UI's sidebar lists the sessions on the chat page (`/`, with or without a session). Every other page (Knowledge, Skills, Memory, Automations, Settings, Admin) shows the app's sections there instead, the current one marked, under a link back to the chats. That link carries a dot for the most pressing marker the list shows, ranked as a row ranks its own and in that marker's colour: a session that needs you, else a failure (a row, or the background line for hidden sessions), else an unread row. A running session marks nothing there. The account menu holds the same entries on every page. In the session list, every automation with a foreground session forms a group above the chats, headed by its badge, which its rows then leave out. An automation whose only session is an unpinned foreground one gets no group: that row sits among the chats with its badge. A badge opens its automation on the Automations page. The chats stay in their date groups, and pinned sessions stay on top whatever their owner. Background sessions take no rows of their own. Each automation group ends in a quiet hint with how many of its sessions are in the background and whether one is running or failed (no unread: the background is no second inbox). One more hint stands for all background chats without owner, and the last line counts the background sessions that are hidden or shown, with "Show all" while a hint is closed and "Hide all" while one is open. A click on a hint reveals its sessions in place, greyed out, five at a time with "N more"; their rows show unread, running and failed like any row. An automation without a foreground session has no group and counts only in the last line until "Show all" lists it. The menus of every row and of the chat header offer "Move to background" or "Bring to foreground", and the conversation shows each move as a line. `useBackgroundSessions` (`frontend/src/hooks/use-background-sessions.ts`) loads the summaries and the revealed pages. It follows `session_upserted` and refetches the summaries at most once a second, after a push of a background session or of one the loaded list did not have in the foreground.

A row whose title starts with an emoji shows it in a column of its own, left of the title and the time; rows without one keep the empty slot, so their text lines up. The emoji is drawn in colour by default. Settings → Appearance switches it to monochrome for this browser (stored in `localStorage`, no server setting): then it is drawn like an [automation icon](automations.md#web-ui), with Noto Emoji in the text colour. The font loads only for emoji actually drawn in it, so a browser on the coloured setting fetches none of it for session titles.

## Session status

Every `SessionInfo` the API returns carries a `status` with four independent flags. The web UI's sidebar shows one icon per row for the first one set:

- `needs_you`: the running turn waits on the user's answer to an approval or escalation (warning triangle)
- `running`: a turn is running (spinner)
- `failed`: the latest turn failed and the user has not looked at the session since (red circle). It clears once the session is read or its next turn succeeds. A turn the agent of an unattended session ends with `task_failed` failed too, though it answered. A turn the user cancelled is interrupted, not failed
- `unread`: the agent replied after the user last looked at the session (dot)

Every turn ends in a reply: its answer, or the error or interruption that stopped it. A reply is unread unless the session is actively handled (see [presence](notifications.md#presence-model)) when it lands, whoever started the turn. A presence heartbeat that marks the session active marks it read. Both timestamps (`last_reply_at`, `last_read_at`) are columns of the `sessions` table, written apart from the session state, so marking a session read never races a turn saving its state. Failed needs no column of its own: the root span of a turn's timeline keeps how the turn ended, so a session is failed when its latest root span ended in an error (`task_failed` included) and it is unread. Running and needs-you come from the engine's in-memory state, so `GET /api/sessions` lays the live status over its cached page.

Status changes reach the web UI over `/api/sessions/events`, a WebSocket per user (same authentication as `/api/chat/{session_id}`). On a turn's start and end, an approval or escalation being raised or answered, and a session being marked read, it pushes the session's row: `{"type": "session_upserted", "session": SessionInfo}`. The same socket carries the changes of the user's automation runs (`automation_run`, see [automations.md](automations.md#run-history)). That is metadata only, never messages. The socket only pushes; a client reloads the list on every reconnect, so events it missed while disconnected don't matter. The push hub is in-process, like the engine state behind it.

---

## Chat shorthands

The web UI's composer offers slash shorthands. The server parses no commands: the UI resolves a shorthand into REST calls and shows the result as a card in the chat, which is not kept in the history and is gone after a reload. A line starting with `/` that is no shorthand goes to the agent as a normal message.

| Shorthand                                       | REST                                                           |
| ----------------------------------------------- | -------------------------------------------------------------- |
| `/help`                                         | none: the UI lists its shorthands                              |
| `/session`                                      | none: the session id and origin the UI knows                   |
| `/skills`                                       | `GET /api/knowledge/skills`                                    |
| `/retitle [title]`                              | `PATCH /api/sessions/{id}` with `title`, or `POST …/title/generate` without one |
| `/budget [metric value]`                        | shows the [budget gauges](budgets-and-cost.md#session-budgets), or `PATCH /api/sessions/{id}` with `budget` (`0` clears a limit) |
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

The approval gate holds tool calls over the [autonomy limit](budgets-and-cost.md#autonomy-limit) for the user. Tool calls are never escalated by the sentinel; its escalations of boundary requests and pushes have their own messages (domain access, credential access, git push). An attended turn can pause twice, even for one `exec`:

```mermaid
---
config:
  sequence:
    width: 82
    actorMargin: 16
    diagramMarginX: 4
    messageMargin: 24
    height: 45
    mirrorActors: false
    messageFontSize: 14
    noteFontSize: 14
---
sequenceDiagram
    participant S as Server
    participant U as You
    Note over S,U: Autonomy limit reached<br/>before the tool runs
    S->>U: WebSocket: continue?
    Note over S,U: Expires with the turn
    U->>S: REST: continue
    Note over S,U: New host during exec<br/>Sentinel escalates
    S->>U: WebSocket: allow host?
    Note over S,U: Expires with this exec
    U->>S: REST: allow or deny
```

Both answers go to `POST /api/sessions/{id}/approvals/{request_id}`. For `DeferredToolRequests`, the agent loop waits on the approval queue. Each `ApprovalRequest` gives subscribers the reason (“Autonomy limit reached (N tool calls without you)”), tool name and arguments. Once the loop has an `ApprovalResponse` for each call, approved calls run and denied ones get `ToolDenied`.

### Proxy domain approvals

A proxy request for a domain already granted to this `exec` needs no new domain verdict. Otherwise the security module checks it. Only an escalation sends subscribers a `DomainAccessApprovalRequest`. Denial blocks the request, not the whole command.

### Unanswered requests

An approval request (tool, domain access, git push, or credential) can only be answered while the turn that raised it is still running. When a turn ends with a request still open (cancelled, failed, or completed while an escalation was pending), carapace closes it before the turn's terminal event (final assistant answer or error): it appends the regular response event with `decision` `denied` (tool) or `deny` (escalation), `decision_source: "system"`, and the message "Turn ended before a decision was made." Any escalation callback still blocked on the request is released with a denial.

An escalation (domain access, git push, or credential) belongs to the `exec` whose request raised it and closes the same way already when that `exec` ends, with the message "Command ended before a decision was made.": the command that asked is gone, and the agent is told what happened ([security.md](security.md#when-the-exec-ends)). The task that waits for an answer closes its request too if it is cancelled ("The request was cancelled before a decision was made."). Archiving or deleting a session closes its open escalations with "Session was closed before a decision was made."

A server restart kills turns without that cleanup, so the server closes such leftover requests in the same way at startup, before any session is activated, and then ends the turns themselves ([Turns a restart cut off](sessions.md#turns-a-restart-cut-off)). Clients therefore never see an actionable request that nothing waits for anymore.
