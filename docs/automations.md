# Automations

carapace can run saved automations on demand or on a cron schedule. Automations are a first-class server feature with REST endpoints, a web UI, and persistent definitions stored in the database.

## Overview

Automations let you save a prompt plus session mode and optional model overrides, then run it:

- manually from the web UI or REST API
- automatically from cron triggers
- either in a fresh unattended session or in a reused attended session

Definitions live in the `automations` database table, one row per automation, owned by the user who created it.

Each run records lightweight run context in the target session so the UI can show which automation triggered it, when it ran, and any invocation payload that was supplied.

## Run an automation by hand

An automation needs no schedule. For example, save `Word of the day` without a trigger and run it by hand with this prompt:

> Give me a German word, its English translation and an example sentence.

With a [fresh session](#fresh-session-automation) each word gets its own chat. A [persistent session](#persistent-session-automation) keeps the words in one conversation. It must be attended and keeps its own models and modes. The automation's [access limits](#access) don't apply to a persistent session, whether you picked an existing chat or had the automation create one on save.

The [run history](#run-history) shows how the run ended and links to the chat. To get a word at 9 every weekday morning, add the [cron trigger](#trigger-model) `0 9 * * 1-5` with your time zone.

## Storage model

An automation definition looks like this (shown as YAML; API responses also carry the owning `user`):

```yaml
automations:
  - id: morning-briefing
    name: Morning briefing
    enabled: true
    triggers:
      - type: cron
        expression: "0 7 * * 1-5"
        timezone: Europe/Berlin
    prompt: >
      Summarize overnight alerts, yesterday's failed automations, and anything that
      still needs manual attention.
    private: false
    unattended: true
    ask_mode: false
    yolo_mode: false
    archive_previous_sessions: false
    start_in_background: false
    persistent_session_id: null
    agent_model_name: null
    sentinel_model_name: null
    title_model_name: null
    memory_enabled: false
    memory_context: false
```

## Automation fields

| Field                   | Meaning                                                                                                    |
| ----------------------- | ---------------------------------------------------------------------------------------------------------- |
| `id`                    | Stable identifier used in the API and UI                                                                   |
| `name`                  | Human-readable label                                                                                       |
| `enabled`               | Whether cron scheduling should consider the automation                                                            |
| `triggers`              | Zero or more cron triggers                                                                                 |
| `prompt`                | Instructions sent to the agent when the automation runs                                                           |
| `private`               | Whether a fresh session created for this automation starts private                                                |
| `unattended`            | Whether a fresh session created for this automation runs without a user approval path                             |
| `ask_mode`              | Restrict a fresh session to read-only operations outside the sandbox while keeping sentinel review enabled |
| `yolo_mode`             | Bypass sentinel review for a fresh session                                                                 |
| `archive_previous_sessions` | When a fresh session is created, archive earlier still-open sessions from this automation (fresh-session automations only) |
| `start_in_background` | Sessions the runs create start in the [background](session-controls.md#foreground-and-background) (fresh-session automations only); the agent gets a note on every run there and brings the session forward with `move_session` when it needs the user |
| `persistent_session_id` | Reuse an existing attended session instead of creating a fresh one                                         |
| `agent_model_name`      | Optional agent model override for fresh sessions                                                           |
| `sentinel_model_name`   | Optional sentinel model override for fresh sessions                                                        |
| `title_model_name`      | Optional title-model override for fresh sessions                                                           |
| `memory_enabled`        | Include this automation's sessions in [long-term memory](memory.md) (default `false`)                             |
| `memory_context`        | Give fresh sessions of this automation the [memory block](memory.md#in-the-agents-prompt) in their system prompt (default `false`) |
| `icon`                  | Optional single emoji, shown instead of the generic automation icon on its badges, trigger headers and card; anything else is rejected with `422` |
| `skills`                | The skills the sessions it creates see, as a list of names (`[]` for none); `null` (the default) for every skill. See [Access](#access) |
| `credentials`           | `{"extra": [vault paths]}`: the sessions it creates receive only their declared credentials plus these (the default for a new automation); `null` for no limit. See [Access](#access) |
| `knowledge_push`        | Whether the sessions it creates may push to the knowledge repo (default `false`). See [Access](#access) |

## Trigger model

Each trigger currently has type `cron`:

```yaml
triggers:
  - type: cron
    expression: "*/15 * * * *"
    timezone: UTC
```

Notes:

- `expression` must be a valid cron expression.
- `timezone` is optional. If omitted, UTC is used.
- The scheduler tracks the last sweep time and backfills cron ticks missed between two sweeps up to an internal limit. The sweep time is kept in memory only, so ticks that fall into a server downtime are not run after the restart.
- Setting `enabled: false` disables scheduling without deleting the automation definition.

### Owner disabled or deleted

An automation runs only while its owner's account exists and is enabled, whatever triggers it. A scheduled run is skipped otherwise, with a line in the server log and no entry in the [run history](#run-history). A [queued run](#queued-runs) ends `cancelled` when its turn would start; messages the user queued themselves are still answered. A run whose turn already runs ends normally.

The automation itself stays as it is. After the account is enabled again it runs at its next tick, and the ticks in between are not caught up. The automations of a deleted account stay stored but never run.

## Fresh session vs persistent session

Automations run in one of two ways.

### Fresh session automation

If `persistent_session_id` is not set, each run creates a new session with:

- `origin: "automation"`
- `owner: {kind: "automation", id: "<automation-id>"}`
- the configured `private`, `unattended`, `ask_mode`, and `yolo_mode` flags
- `visibility: "background"` with `start_in_background`, `"foreground"` otherwise
- optional per-automation model overrides

This is the usual pattern for unattended automation.

If `archive_previous_sessions` is set, the run archives any earlier sessions this automation owns that are not already archived: each is committed to knowledge, marked archived, and has its sandbox torn down. Sessions with an agent turn still running are skipped. This keeps a recurring automation (e.g. a daily digest) from accumulating idle sessions and sandboxes. It only applies to fresh-session automations and is rejected together with `persistent_session_id`.

### Persistent session automation

If `persistent_session_id` is set, the run reuses an existing session instead of creating a new one.

Choose **Use existing** to pick a chat, or **Create on save** to start one for the automation. The latter creates one attended session in the background, titled with the automation's name. It belongs to the automation and has origin `automation`, just like a session a run creates. A run leaves it wherever it is: the agent can bring it forward with `move_session` when it needs you.

On `POST` or `PUT`, send `"persistent_session_id": "@new"` with `"unattended": false` to create the session on save. The answer and the stored definition carry its actual ID. Send that ID on subsequent edits: sending `@new` again creates another session.

Restrictions enforced by validation:

- the referenced session must exist, be the user's, and belong to no other automation (checked on save; the error names the automation that owns it)
- it must be attended, not unattended
- it must not be archived
- automation-level session mode overrides are not allowed
- automation-level model overrides are not allowed
- `archive_previous_sessions` is not allowed
- `start_in_background` is not allowed: a run never moves the session it reuses

Use this when you want recurring work to accumulate in one long-lived session thread. It can be a chat you started yourself: its origin stays `user`.

#### Queued runs

A run that finds its persistent session busy (a turn runs, or the history is being compacted) waits in the session's [message queue](session-controls.md#message-queue) like a message the user sent, with its trigger: the queue list marks it as the automation's, and the user can recall it like their own messages. Runs that pile up, and messages of the user queued alongside them, are answered together in the next turn, one trigger header per run. A turn with at least one message of the user counts as the user's for notifications. Memory works per session, not per turn, and a session follows its origin there: a chat the user started (origin `user`) is the user's either way, while in a session an automation created (origin `automation`) memory follows its latest run's automation (`memory_enabled`, `memory_context`), even after a turn that also answered a message of the user.

A run never restarts a stalled queue: when the session is idle but its queue still waits after a failed turn, the run only joins the queue (a turn its agent ends with `task_failed` answered and stalls nothing), and the user's next send or Retry takes everything along. A session that keeps failing therefore cannot be driven into a loop of failing turns by incoming runs; the failure marker shows the stall. With an empty queue, a run at an idle session starts its turn right away.

A queued run keeps the trigger and the run context it fired with, so it is answered even if its automation is deleted in the meantime. A recalled run ends `cancelled` in the [run history](#run-history).

## Access

An automation often reads untrusted input (a webhook payload, a stranger's mail) and runs with nobody watching. Three settings fix up front what the sessions it creates may use. The lists are allowlists, so a new skill or vault entry is never allowed by accident.

- **`skills`**: the skills its sessions see. `null` is every skill.
- **`credentials`**: the vault paths its sessions may receive, `null` for no limit. Otherwise the *declared* credentials (the vault paths `skills/config.json` binds to a slot of one of its skills that is listed in `skills/flake.nix` and turned on), plus the vault paths in `extra`.
- **`knowledge_push`**: whether its sessions may push to the knowledge repo.

A replace (`PUT`) that leaves `skills`, `credentials` or `knowledge_push` out keeps them as stored, so a client that does not know them cannot lift a limit; it sends the value to change one. A new automation starts with `credentials: {"extra": []}` and `knowledge_push: false`, however it is created (web UI, API, or the agent through the API); `skills` starts at `null`. Migrations 0033 and 0034 wrote `credentials: null` and `knowledge_push: true` into every automation that existed before, so they kept working unchanged.

They apply only to the sessions the automation created: the server finds the automation through the session's owner, not through the turn. A persistent session mixes the user's own turns with the automation's, and a running `exec` does not know which turn it belongs to, so there the settings are stored but not applied, and so is any session of the automation that became its persistent session. Interactive sessions are never limited: the user is there, and the sentinel can ask them. A session whose automation was deleted (a run may still be queued or running, and deleting the automation cleared its owner) keeps no skills and no credentials, and may not push.

**The skill list is not a sandbox.** For a session of the automation:

- the [skill catalog](skills.md#how-the-agent-discovers-skills-progressive-disclosure) in the system prompt and `list_skills` hold only its skills (the catalog is still taken once per session, so the prompt prefix stays fixed for the session's lifetime);
- `read_skill` refuses any other skill, so no other skill's commands reach the sandbox's `PATH`;
- `cgate request --command` for a command of another skill is refused.

It keeps the agent from being confused by skills it does not need and decides which credentials count as declared. It is no hard boundary: a wrapper without credentials or settings never asks the server, and a process in the sandbox can still reach any store path.

**The credential list is the hard limit.** It is checked on vault paths, before the YOLO bypass, the `exec`'s earlier grants and the sentinel: `ccred get` and the OAuth token route refuse a path outside it, and so does a wrapper's or a command's `cgate request`, while `ccred list` and `ccred search` return only the entries inside it, so skills that search keep working. A refusal is a hard deny, not an escalation (there is nobody to ask, and the user decided beforehand): the agent reads why, and the action log records a denied credential access with approval source `policy` (see [credentials.md](credentials.md#automation-limits)). The sentinel still reviews everything that passes. Both settings are read on every request, from the automation as it is saved and from the knowledge repo at `HEAD`, so a change the user saves applies to a run in progress. The skill catalog is the exception: it stays as the session took it.

**Pushes.** Without `knowledge_push`, every push from a session of the automation is refused in the [push review](security.md#git-push-evaluation), before the YOLO bypass and the sentinel. With it, pushes go to the sentinel as any other. A refusal tells the agent why and is logged with approval source `policy`. The server's own commits to the knowledge repo (archived conversations, the memory mirror) are no pushes and never pass this check.

With pushes allowed, the credential limit is only as strong as the sentinel's push review: the declared credentials are read from `skills/config.json` and `skills/flake.nix` in the knowledge repo, so a run that pushes a new slot binding or skill there widens its own limit unless the sentinel refuses the push.

A listed skill that is missing from `skills/flake.nix` or turned off does not fail a run; it simply declares nothing. The API reports both with the automation ([REST API](#rest-api)).

## Owner

An automation owns the sessions its runs create and its persistent session. The sidebar row and the chat header show the owner's name as a badge, which opens the automation. The session API returns it as `owner: {kind, id, name, icon}`, `null` for the user's own chats.

The owner is written in two places only: when a run creates a session, and when an automation is saved with a `persistent_session_id`. Saving accepts a session without owner or one this automation already owns, and rejects any other with a `409`. When an automation points at another persistent session, or at none, a chat you started loses its owner; a session the automation created on save or on a run keeps it. Deleting an automation clears the owner of every session it owned without archiving it. These sessions become normal chats in the list, but their origin stays the same, so [memory](memory.md) still treats those the automation created as automation sessions.

## Run context in the session

The turn that answers a run stores its metadata in `SessionState.latest_automation_run`; a turn that answers several stores the last one's. It includes:

- `automation_id`
- `trigger_kind`: `api`, `cron`, or `manual`
- `triggered_at`
- optional invocation `data`
- optional `cron_expression`

The web UI uses this to label automation-driven sessions and show the most recent run details.

## Trigger header

The user event that starts a run's turn carries a `trigger`: `automation_id`, `automation_name` and `automation_icon` (the name and icon when it fired, so a later change leaves the conversation as it was; triggers from before the icon have no `automation_icon`), `kind` (`cron`, `manual` or `api`) and `triggered_at`. The model still gets the generated run message as the turn's prompt; the conversation shows a header ("Triggered by automation …", linking to the automation) instead of a user bubble with that message. Retrying the turn keeps its trigger. Turns from before the trigger existed have none and still show the run message as a user bubble.

## Run history

carapace records every run in the `automation_runs` table: the automation, the trigger kind and time, the session, the turn that took it, its outcome, and when that turn started and ended. The session's `latest_automation_run` stays as it is.

- **Written** where a run is triggered (the scheduler, `POST …/run`) as `queued`, before the run reaches its session. A session that refuses it there (archived meanwhile) ends it `failed` at once.
- **Started** (`running`) where a turn takes the run: at once at an idle session, or from the queue. The run's id travels inside the queued message (server-side only, like its run context), so the turn that takes it finds its row. A run the user marks "send now" starts in the turn it is handed to.
- **Ended** with the turn: `ok`, or `failed` for a turn that raised or that the agent ended with `task_failed` (the session's [failure marker](session-controls.md#session-status)). The user's Stop ends it `cancelled`, and so does recalling it from the queue or an [owner who is disabled or deleted](#owner-disabled-or-deleted) while it waits there. A turn cut off by a shutdown or a restart ends it `failed`; a run left `running` by a hard kill is ended `failed` at the next start.
- **Retry** runs the turn again: its runs follow the new attempt (`running`, then its end) and take its cost. The cost of the abandoned attempt is not counted.
- A run goes with its automation and with its session: deleting either deletes the run, so the 30-day totals drop with a deleted session.

A run's cost is its share of the turn's cost: every LLM request recorded for the turn (agent, sentinel, title), in the usual split (`cost_usd` billed, `equivalent_cost_usd` with subscription usage included). A turn with several user messages ([queued runs](#queued-runs), messages of the user, "send now") divides its cost equally among them; the share of a message of the user shows in no automation. The run row keeps only the turn's number of user messages: the cost is read from the session's request log when the run is read, so the title request, which lands after the turn's end, still counts. A run has no cost until a turn takes it.

Runs before this history come from the user events that carry a `trigger`, where the turn's end can be told (its final answer or error); a turn the user stopped and one a restart cut off both end in the same error there, so such past runs count as `cancelled`. Runs before the trigger existed, and runs of automations deleted since, are not reconstructed.

Run changes reach the web UI over the session list's socket (`/api/sessions/events`, see [session-controls.md](session-controls.md#session-status)): `{"type": "automation_run", "run": <run>, "summary": <summary>}`, whenever a run is written or changes its outcome. A run carries its session's `session_title` (null until the session has one); the title lands after the run's turn, so the page takes it from the session's own change on that socket.

## Invocation payloads

Manual and API-triggered runs may include an optional free-form payload string. carapace appends that payload to the generated automation-run message so the agent sees both the saved automation prompt and the invocation-specific data.

## Web UI

The Automations page (`/automations`, in the account menu) is one page with two views:

<a href="assets/screenshots/automation-overview.png" aria-label="Automation run outcomes (full size)">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/screenshots/automation-overview-dark.png">
  <img src="assets/screenshots/automation-overview.png" alt="Automation overview: Backup check is paused after a successful run, Price watch failed but is still scheduled, Paper inbox has never run, and Mail triage shows several recent runs." width="1000">
</picture>
</a>

- **Overview** (`/automations`): pausing stops scheduled runs. A failed last run doesn't pause the schedule. The switch takes effect immediately, as does a manual run (`trigger_kind: "manual"`). The rest of the card opens the automation. Without automations the page offers one action, creating the first.

  Each bar in the strip represents one recent run: red for failed, amber for cancelled, blue for running, muted for successful or queued. Each bar's tooltip gives its outcome and the strip's accessible name counts the outcomes.
- **An automation** (`/automations?automation=<id>`, a new one at `/automations?new`): a header with the icon, the name, the id, the save state, the switch, "Run now" and the `⋯` menu, then three sections. **When**: the cron triggers, each in words, and the next run. **Do**: the prompt, rendered as markdown like a chat message (links stay links); a click on it or keyboard focus on its pencil opens an editor that grows with the text, and leaving the editor shows the markdown again. A new automation and an empty prompt start in the editor. **Where**: a new session per run or a persistent session. Only a new session takes the options in inset blocks beside it (start in background, archive previous sessions, the models, private, read-only, YOLO, unattended), since the server applies them when it creates the session: a persistent session keeps its own model and modes. The memory switches show in both modes: they apply to every session the automation created, including one it now runs in persistently, while a chat of the user's follows the usual [memory](memory.md) rules. Nothing is behind a disclosure; options that lower a safeguard or cost tokens say so in a muted line, and every switch has the same colour.

  The [runs](#run-history) stand on the right of a wide screen and below the sections on a narrow one: the 30-day runs, failures and cost, the strip of the latest runs, then every run newest first, 20 a page, as a row like the sidebar's sessions. A row shows the session title's leading emoji in a column of its own (coloured or monochrome as the browser's session emoji setting says), the title (the automation's name until the session has one), and how it was triggered, when, how long it took, how long it waited in the session's queue when that was more than a few seconds, and its cost. The outcome icon at its end is muted for ok and coloured only for failed and cancelled; beside it a link opens the run's turn in the debug view's timeline, and the rest of the row opens the session. The runs of a persistent session share its title, so there the time leads and there is no emoji column. A cost is the equivalent cost (`equivalent_cost_usd`); what was billed is in its tooltip. "Run now" has a menu that runs with an [invocation payload](#invocation-payloads), asked for in a dialog.

  Below the options, the **Access** block sets what the sessions the automation creates get (#873): the skills (all, or only the ones picked from the user's skills, shown with their icons), "Declared credentials only" with the vault paths that count as declared (bound to a slot of an allowed skill, as the server resolves them in the item's `access`) and extra vault paths picked with the skill slots' credential search, and "May push to the knowledge repo". A listed skill the repo lacks or turns off stays in the list, marked "missing" or "turned off". The block says plainly that the skill list only limits what the agent sees, while the credential list is enforced. With a persistent session the block is disabled with a hint: the limits only cover sessions the automation creates. All of it saves at once.

Saving: switches, selects and the icon save at once, on top of what the server has, and show what it answered, so a failed one leaves nothing behind. Name, trigger, prompt and the persistent session are a draft behind Save, with a quiet "Unsaved changes" beside it ("Saved" otherwise), so a half-typed prompt or cron expression never runs. Save sends the server's definition with the draft's fields; choosing a persistent session clears the new-session options and models it keeps for itself. The icon is a button beside the name; its field takes one emoji in emoji presentation, as the server does. A new automation is all draft until its first save creates it. Delete is in the page's `⋯` menu.

The icon is drawn monochrome in the text colour with Noto Emoji (`@fontsource/noto-emoji`, self-hosted): its `@font-face` rules are split by unicode range, so a browser fetches only the chunks of the emoji it shows (3 to 109 KB each, about 510 KB for all). U+FE0F is dropped before drawing, as it makes Chrome pick the colour emoji font. Flags show as Noto's boxed letters, skin tones as the neutral glyph, and an emoji newer than the font in the system's colour glyph.

Both views follow the [run notices](#run-history), so a card's summary and the history change while the page is open; after the socket reconnects they load again. Automation-linked sessions show the automation's badge in the sidebar and the chat header, which opens its page.

## REST API

| Endpoint                 | Method   | Purpose               |
| ------------------------ | -------- | --------------------- |
| `/api/automations`              | `GET`    | List your automations        |
| `/api/automations`              | `POST`   | Create an automation          |
| `/api/automations/{automation_id}`     | `GET`    | Fetch one automation         |
| `/api/automations/{automation_id}`     | `PUT`    | Replace an automation         |
| `/api/automations/{automation_id}`     | `DELETE` | Delete an automation          |
| `/api/automations/{automation_id}/run` | `POST`   | Run an automation immediately |
| `/api/automations/{automation_id}/runs` | `GET`   | The automation's runs, newest first, paged (`limit`, `cursor`) |

The list, a fetch, a create and a replace answer with the automation, its `access` and its `summary`. `access` resolves the [Access](#access) settings against the knowledge repo at `HEAD`: `declared` lists the declared credentials as `{"vault_path", "skill", "slot"}` (also with `credentials: null`, so a client can show what a limit would allow), `missing_skills` the listed skills that `skills/flake.nix` does not list, and `disabled_skills` those turned off in `skills/config.json`. The `summary` holds `next_run_at` (the next cron trigger, `null` when paused or without triggers), `recent_runs` (the latest 20 runs, newest first) and `last_30_days` (`runs`, `failed`, `cost_usd`, `equivalent_cost_usd` over the runs triggered in the last 30 days).

A run is `{"id", "automation_id", "trigger_kind", "triggered_at", "started_at", "ended_at", "outcome", "session_id", "turn_id", "cost"}`, `cost` being `{"cost_usd", "equivalent_cost_usd"}` or `null` until a turn takes the run. The runs route answers `{"items", "next_cursor", "has_more"}`; `next_cursor` goes back as `cursor` for the next page.

A run takes `{"data", "trigger_kind"}`, both optional: `data` is the [invocation payload](#invocation-payloads), and `trigger_kind` is `api` (the default) or `manual`, which the web UI's "run now" sends so the [run history](#run-history) tells the user's own runs from external callers. A run answers `{"automation_id", "session_id", "created_new_session", "outcome", "session"}`. `outcome` is `started` when the run's turn began, or `queued` when its persistent session was busy or held a queue a turn that failed without an answer left (see [Queued runs](#queued-runs)); a busy session is no `409`.

Example manual run:

```bash
curl -c carapace-cookie.jar \
  -H "Content-Type: application/json" \
  http://localhost:8321/api/auth/login \
  -d '{"username":"alice","password":"change-me"}'

curl -X POST \
  -b carapace-cookie.jar \
  -H "Content-Type: application/json" \
  http://localhost:8321/api/automations/morning-briefing/run \
  -d '{"data":"Focus on production incidents only."}'
```

## Scheduling lifecycle

The server runs an internal scheduler loop that:

- wakes periodically
- loads the enabled automations from the database
- computes due cron runs
- starts the due runs one by one

Cron-triggered runs use `trigger_kind="cron"`. Manual API-triggered runs use `trigger_kind="api"`.

## Operational notes

- Automations target normal carapace sessions, so sandbox lifecycle, credential approval rules, knowledge commits, and notifications still apply.
- Unattended automation sessions can emit `unattended_turn_completed` and `unattended_turn_failed` notifications. A run whose agent ends it with `task_failed` counts as failed (failure marker, `unattended_turn_failed`), but the session's queue goes on with the next run.
- A run that finds its persistent session busy waits in the session's queue (see [Queued runs](#queued-runs)), whether it fired on a schedule or through the API.
- Automation sessions stay out of long-term memory unless `memory_enabled` is set, so a recurring automation does not flood the weekly digests with near-identical runs.
- Sessions an automation creates, on save or on a run, only see the memory block when their latest run's automation sets `memory_context`, for example a daily digest automation that should know the user and the recent history. It costs input tokens on every run and exposes recent personal context to the automation. A chat you started yourself keeps its block even as a persistent session. The two flags are separate on purpose: an automation that reads memory is not extracted back into it unless it also sets `memory_enabled`, so its own summaries of memory don't feed the next digests.

## Related docs

- [Session lifecycle](sessions.md#session-lifecycle) and [session controls](session-controls.md)
- [memory.md](memory.md) for long-term memory and which sessions it includes
- [notifications.md](notifications.md) for unattended completion notifications
- [quickstart.md](quickstart.md) for deployment and basic configuration
