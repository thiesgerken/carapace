# carapace

A security-first personal AI agent: every action the agent takes is gated by a second LLM, and
everything either of them sees stays inspectable.

## Sessions

**Session**:
One conversation between a user and the agent, with its own sandbox, security state and history.
_Avoid_: Chat, thread

**Transcript**:
The complete, human-readable record of a session as the user experienced it. Never compacted.
_Avoid_: Event log, chat history

**Model History**:
The conversation as the agent receives it, which may be compacted.
_Avoid_: Agent history, context

**Turn**:
One or more user messages and everything the agent does to answer them, up to its final reply, failure or stop.
Identified by a `turn_id`, which every user message of the turn carries.
_Avoid_: Round, exchange, run

**Queued Message**:
A user message or run that waits for the agent in its session's queue, because a turn was running (or the
history was being compacted) when it arrived. It becomes a user message of the next turn, or goes back to
the composer when recalled.
_Avoid_: Pending message, draft

**Rewind**:
Cutting a session back to an earlier turn, discarding the turns after it from transcript and model
history. Side effects in the sandbox are not undone.
_Avoid_: Reset, undo

**Fork**:
A new session that starts as a copy of another session up to a chosen turn.
_Avoid_: Clone, branch

**Automation**:
A saved prompt that carapace runs for its user: on demand, through the API or on a cron schedule,
in a fresh session or in the automation's persistent session.
_Avoid_: Job, cron job, schedule

**Owner**:
The automation a session belongs to: the sessions its runs created and its persistent session. A session
has at most one; it is not the user a session belongs to, and it can change, unlike the session's origin.
_Avoid_: Parent, source

**Foreground**:
Where a session is in the user's normal field of view: listed in the sidebar. New sessions start there unless their
automation starts them in the background. Independent of archived, pinned and read.
_Avoid_: Visible, active, inbox

**Background**:
Where a session is alive and reachable but out of the way: hidden in its group behind a hint. Only an explicit move
changes it: by the user, the agent (to get or release the user's attention) or carapace (while a request waits on
the user).
_Avoid_: Hidden, muted, snoozed

**Run**:
One firing of an automation: exactly one user message, answered in the turn it lands in, in a fresh
session or in the automation's persistent session. Runs that pile up while that session is busy wait
in its queue and are answered together in one turn.
_Avoid_: Job run, execution

**Trigger**:
What makes an automation start a run: a cron schedule, a manual start or an API call. A run's turn
records which automation and which kind of trigger started it, and when; the conversation shows that
as the trigger header in place of a user message.
_Avoid_: Invocation

**Compaction**:
Shrinking a model history or shadow conversation so it fits the model. For a model history the
transcript keeps the originals; a shadow conversation is overwritten, and the action log remains.
_Avoid_: Summarization, truncation

## Agent roles

**Agent Role**:
One of the LLM roles that work on a session: agent, sentinel, titler and compaction.
_Avoid_: Source, LLM type

**Agent**:
The role that talks to the user and calls tools.
_Avoid_: Main agent, assistant

**Sentinel**:
The role that decides whether an agent action is allowed, denied or escalated to the user.
_Avoid_: Security agent, gatekeeper, guard

## Security

**Action Log**:
The append-only record of what happened in a session, as the sentinel is told about it: user
messages, the agent's messages and actions, sentinel verdicts and user decisions.
_Avoid_: Audit log (that is the separate record of final security decisions)

**Shadow Conversation**:
The sentinel's own conversation within a session: its evaluations, its skill inspections and its
verdicts.
_Avoid_: Sentinel history

**Sentinel State**:
Everything the sentinel knows about a session: its shadow conversation and the action log.

**User Decision**:
A user approving or denying an action that the sentinel escalated.
_Avoid_: Approval (ambiguous with sentinel allows)

## Artifacts

**Artifact**:
A self-contained HTML page in the knowledge repository, identified by its slug. The knowledge
repository's history is its version history; a renamed slug is a new artifact.
_Avoid_: Report, page, document

**Artifact Reference**:
A transcript entry that points at an artifact by slug and always shows its current state, never a
copy from the time it was made. Only an artifact already in the knowledge repository can be
referenced.
_Avoid_: Sent artifact, artifact snapshot

**Artifact Update**:
Any artifact reference after the first one to the same artifact within a session.
_Avoid_: Resend

**Session Artifact**:
An artifact that a session changed through its own commits. Merely referencing an artifact does not
make it a session artifact.
_Avoid_: Used artifact, touched artifact

**Sent File**:
A copy of a sandbox file that the agent hands to the user in a session. It keeps the content it had
when sent. Artifacts are referenced, not sent.
_Avoid_: Attachment, upload

## Debugging

**LLM Context**:
The exact content of one request to a model: instructions, messages including tool calls and tool
returns, and tool definitions, together with the model's response.
_Avoid_: Prompt, history

**Debug View**:
The per-session view that shows the timeline of each turn and the latest LLM context of every agent
role, live.
_Avoid_: Agent view, inspector

**Span**:
One timed step of a turn, such as a tool call, a sentinel evaluation, a sandbox start or a wait on
the user. Spans nest; the root span is the turn itself.
_Avoid_: Event, trace entry

**Timeline**:
The spans of one turn together with its LLM requests, shown as a waterfall of where the turn's time
went.
_Avoid_: Trace, request timeline, Gantt
