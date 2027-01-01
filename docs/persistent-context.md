# Persistent context and workspace files

Persistent context is ordinary content in the Git-backed knowledge repo: top-level workspace files, skills, archived session snapshots, and the generated `memory/` mirror.

For a lasting preference, [edit `USER.md`](#how-editing-works), not the generated mirror. To [inspect facts from earlier chats](memory.md#facts) or [make room in the current one](compaction.md#compacting-on-demand), you don't need to edit a file.

---

## Workspace files

Top-level Markdown files in the knowledge repo define the agent's identity, user context, and policy. They are cloned into each session sandbox at `/workspace/` and loaded into system prompts at session start (`SECURITY.md` into the sentinel's, the others into the agent's). The agent's files also lead the prompts of compaction and [long-term memory](memory.md#persona-context), see [system prompt loading](#system-prompt-loading).

| File          | Purpose                                                                            | Agent-writable?                      |
| ------------- | ---------------------------------------------------------------------------------- | ------------------------------------ |
| `AGENTS.md`   | Master behavioral guide: what to do, safety rules, and coding/project conventions. | Yes (via `git push`, sentinel-gated) |
| `SOUL.md`     | Agent personality, tone, and boundaries.                                           | Yes (via `git push`, sentinel-gated) |
| `USER.md`     | User context and durable preferences.                                              | Yes (via `git push`, sentinel-gated) |
| `SECURITY.md` | Natural-language security policy for the sentinel agent.                           | Yes (via `git push`, sentinel-gated) |

## Archived sessions

When session commit/autosave is enabled, conversation snapshots are written into the knowledge repo under `sessions/YYYY/MM/<session_id>/conversation.json`. These archives are plain files, so the agent can search them with tools such as `rg` when it needs prior context.

Session runtime state lives in carapace's database (see [sessions.md](sessions.md#session-persistence)); archived session files are the Git-backed copy intended for long-term recall and review.

## Memory mirror

[Long-term memory](memory.md) distills archived sessions into per-session extractions and weekly and monthly digests, plus one file per fact category collecting the facts of all sessions. Its source of truth is carapace's database; a one-way mirror renders the current records into the knowledge repo so the agent can read and search them like any other file:

```
memory/README.md
memory/sessions/YYYY/MM/<session_id>.md
memory/weeks/YYYY-Www.md
memory/months/YYYY-MM.md
memory/facts/<category>.md
```

The mirror owns `memory/`: each run rewrites it from the database in one commit and deletes files of removed records, so edits pushed there are reverted. Change memory in the Memory area of the web UI instead.

## How editing works

1. On container creation, the knowledge repo is Git-cloned into the session's `/workspace/` directory.
2. The agent can edit working-copy files inside the sandbox with `read`, `write`, `str_replace`, and `exec`.
3. To make changes permanent, the agent uses `git add`, `git commit`, and `git push` inside the sandbox.
4. Every push is evaluated by the sentinel via a pre-receive hook. Changes that violate the security policy are denied or escalated for user approval.

## System prompt loading

Every role that acts as the user's agent starts its system prompt with the same **shared prefix** (`prompt_prefix.shared_prompt_prefix()`):

1. `AGENTS.md`: behavioral guide
2. `SOUL.md`: personality
3. `USER.md`: context about the human
4. Skill catalog: names and descriptions only, from the builds, frozen per session ([skills.md](skills.md#how-the-agent-discovers-skills-progressive-disclosure)). Origins and update checks stay out of it ([skills.md](skills.md#updates)): they reach the agent in `read_skill` and `list_skills` results

Each file sits under a `# <file name>` heading (`# SOUL.md`), so role instructions can refer to the files by name whatever headings they contain. Missing or empty files are left out.

The roles are agent turns, compaction summaries, session extraction, and week and month digests. Each role puts its own instructions after the prefix:

- **Agent turns** (`build_system_prompt()`): sandbox environment, the sandbox's [resource limits](sandbox.md#memory-and-cpu-limits), response format, the memory block (see [memory.md](memory.md#in-the-agents-prompt)), then the session's mode (unattended, ask), and last the date and session ID. The memory block is frozen per session and only refreshed by compaction, so it doesn't break the cached conversation. It goes before the modes because those can change within a session.
- **Compaction**: the fold or tool-output summary instructions.
- **Memory tasks**: the extraction or digest instructions. Dates and periods travel in the user prompt.

The sentinel and the titler stay out on purpose. The sentinel must judge the agent independently, and `SOUL.md`/`USER.md` are agent-writable. A title isn't worth the prefix tokens.

### Prompt preview

`GET /api/prompts/preview?role=<role>` (knowledge read scope) shows what one role sends now: `agent`, `sentinel`, `titler`, `compaction`, `session_extract`, `week_digest` or `month_digest`. The response lists the request's sections in order, each with its token estimate:

- tool definitions (Anthropic sends them ahead of the system prompt)
- shared prefix, role instructions, and the memory block (agent) or `SECURITY.md` (sentinel)
- the volatile tail (the agent's session info), or a user prompt with labelled placeholder material (memory tasks)

`cacheable_until` is the index of the last section inside the cached prefix (null for the titler, which sets no breakpoint). For the agent, `memory_budget_tokens` and `memory_used_tokens` show the budget and what the block uses. The agent is previewed as a fresh session with default attributes, so its memory block is what a session starting now would get. Compaction shows the fold instructions; tool-output compaction uses shorter ones.

The preview builds each role's real agent with the function its real calls use (`create_agent()`, the sentinel's agent, `title_agent()`, `summary_agent()`, `structured_agent()`) and runs it against a model that only records the first request, so no provider is called. The tool definitions come straight from that request. The sections are the assembly pieces the instructions are joined from, and if they no longer add up to the recorded instructions, the endpoint fails (`PromptDriftError`) instead of showing a prompt the role does not send.

### Prefix caching

Prefix caching is a hard requirement. An agent session re-sends the shared prefix, its instructions and the whole conversation on every model request, often dozens per turn. On Anthropic a hit bills that at 0.1x the input price, a miss re-bills all of it as a cache write at 1.25x and adds latency. So a change that breaks the prefix is a regression, even when the output stays the same.

The order is built so that a prefix cache can hit: stable first, volatile last. Nothing per session or per call (the current date, the session ID, a role split) may come before the long shared text, and the tool definitions and instructions of a session should not change between requests. The `read` tool therefore has one description for models with and without image input: which of the two applies can change while a session runs, e.g. when the provider reports something new.

Some providers (OpenAI, Gemini) cache matching prompt prefixes on their own. Anthropic (direct or on Bedrock) caches only up to explicit breakpoints. The roles that lead with the shared prefix, and the sentinel, set those breakpoints through the Anthropic and Bedrock cache settings (`llm.with_prompt_cache()`), which other providers ignore. pydantic-ai's provider-agnostic `cache` setting is off limits: it also sends OpenAI's `prompt_cache_options`, which some backends (Codex) reject with a 400. The breakpoints:

- **Agent turns**: after the tool definitions and after the stable instructions, plus the growing conversation, so every request of a turn reads the history written by the previous one. The date and session ID are a separate dynamic instruction behind the breakpoint, so they don't split the cached prefix. Sentinel comments (see [security.md](security.md#sentinel-comments)) are mid-conversation system messages appended to the history. Models without inline system messages get them as `<system>`-tagged text, and pydantic-ai then adds a sentence explaining that tag to the start of the standing prompt. The agent sets `framing_announcement="always"`, so that sentence is part of every request from the session's first one on; with pydantic-ai's default it would appear with the first comment and vanish when compaction folds the comments away, each time re-writing the whole prompt.
- **Sentinel**: after the tool definitions and on the growing shadow conversation. The shadow conversation is append-only, so each evaluation reads everything up to the previous one from the cache and only pays for the new action log entries, the request and its verdict. Its system prompt is the sentinel instructions, the session's mode blocks and `SECURITY.md`, all stable between evaluations. Compaction, a mode change or an edited `SECURITY.md` rewrites it once. What `read_skill` returned reaches the sentinel as action log entries, never through its system prompt; after a compaction, the next evaluation's prompt starts with the latest read of each skill, behind the compacted conversation, so the conversation stays append-only.
- **Compaction and memory tasks**: the system prompt only. Their user prompt is a one-off and is never read back.

The titler sets no breakpoints.

Each role's own prefix is what gets reused between its calls. Two roles share a cache entry only when they run on the same model, and providers that put tool definitions ahead of the system prompt (Anthropic does) keep the agent (with tools) and the tool-less roles apart. Anthropic only caches prompts above a model-specific minimum length, and an entry lives for 5 minutes after its last use.

#### Known breaks

Each of these changes the agent's tools or instructions mid-session, so the next request misses on everything behind the change, the whole conversation included.

- **Mode changes**: the unattended and read-only (ask) blocks follow the session attributes. Toggling a mode re-writes the system prompt from the memory block on. Acceptable because it is rare and user-driven.
- **Model changes**: caches belong to one model, so a session that changes its agent model writes everything anew. That also happens to every session without a selected model when the default that applies to it changes, the user's own or the platform's. Acceptable because it happens once per session and change, and whoever wants to keep a model in a session can select it there.
- **Releases**: a release that adds or removes a tool, changes a tool definition (its parameters, their order, a docstring, its strict flag) or the instructions makes each existing session's first request after the deploy miss on everything and write it anew. Acceptable because it happens once per session and release, never between two requests of the same server version.
- **Sandbox limit changes**: the instructions name the sandbox's configured memory and CPU limits, read once at server start. A server restarted with other limits makes each existing session's first request miss on everything behind the tool definitions. Acceptable because it happens once per session and change, and the agent should know the limits that apply.
- **Skill catalog**: none within a session. The catalog is frozen per session like the memory block: taken from the builds on the session's first turn, kept in the session state, and taken anew only on the turn after `/compact`, which misses the cache anyway. A skill pushed mid-session is missing from the catalog until then; `read_skill` finds it by name right away. Across sessions an entry differs when the skill was added or removed or a finished build brought a different description, and a session an automation created lists only the automation's [skills](automations.md#access): a prefix per automation, fixed for each of its sessions like any other catalog. A re-keyed skill keeps the description of its last succeeded build until the new build is done; only a skill that was never built says it is being built. After a server restart, taking a catalog waits up to 5 seconds for the builder to say which results it already has.
- **Date rollover**: the date sits in the dynamic instruction, behind the instructions breakpoint but still ahead of the messages. The first request after midnight re-writes the conversation. Acceptable because it happens at most once a day.

- **Compaction**: a fold or a summarized tool output rewrites the conversation from that point on, so the next request writes it anew. `/compact` takes this miss on the next turn, which also refreshes the memory block and the skill catalog. Automatic compaction takes it inside the run, right before the request that would otherwise cross the threshold, and leaves the memory block alone so the next turn does not miss a second time. Acceptable because it only happens once the conversation is large, and the shorter history is cheaper on every later request.

- **Restart during a turn**: the history gets the cut-off turn rebuilt from its events, without its thinking (see [sessions.md](sessions.md#turns-a-restart-cut-off)). The history before that turn stays byte-identical, so the next request reads it from the cache and writes only the rebuilt turn anew. Acceptable because the turn's own requests are gone anyway.

- **Provider-side compaction**: on a model that compacts server-side (see [compaction.md](compaction.md#provider-side-compaction)), the provider replaces the conversation behind its compaction point by design, so the request after it writes the shorter conversation anew. Acceptable for the same reason as carapace's own compaction.

Usage and cost count cache writes and reads at their own rates. Memory estimates price the system prompt as a cache write, so they stay an upper bound.
