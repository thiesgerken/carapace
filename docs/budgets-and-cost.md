# Budgets and cost

## Session budgets

`SessionBudget` caps a session's totals: input tokens, output tokens, actual and equivalent cost in USD (see below), and tool calls. It also holds the autonomy limit (see below). A new session starts from the user's default budget (**Settings** -> **Account**) if it sets any limit, otherwise from the platform default (**Admin** -> **Defaults**). Once one of the totals is reached, the next LLM call ends the turn with a "Session budget reached" error.

The totals count every model request as soon as its response arrives, including those of a running agent turn, and are saved right then (`session_usage`). So the checks before the sentinel's, compaction's and the sandbox's LLM calls already see what the running turn spent so far, and a server killed during a turn loses at most the request that was running (for the request count, the last finished one too; its tokens and cost are in). A turn that fails keeps its finished requests in the totals as well. The agent's own run checks the budget when it starts and after each approval pause, not before each of its requests; only the output limit is enforced per request, by pydantic-ai.

Per session, limits change in two places, which share one parser (`parse_budget_limit`) and one setter (`SessionEngine.update_session_budget`):

- `/budget input N`, `/budget output N`, `/budget cost N`, `/budget equivalent_cost N`, `/budget tools N`, `/budget autonomy N`. `N` accepts `k`/`M` suffixes for counts; `0` clears a limit.
- The **Budget** section of the session drawer in the web UI: click a limit, enter a value (same syntax), leave it empty for no limit. It sends `PATCH /api/sessions/{id}` with `{"budget": {"input_tokens": "100k"}}`; `null` clears a limit, omitted fields stay unchanged, and an invalid value is rejected with `400` before anything in the request is applied.

Both paths broadcast a `status` message with the new `budget` to every connected WebSocket client, so the budget gauges and the drawer refresh in every tab. `GET`/`PATCH /api/sessions/{id}` return the current limits as `budget`. The drawer's **Budget** section shows the current value of every gauge next to its limit.

The **Usage** section of the drawer shows the `/usage` breakdown. Clicking a gauge under the input opens it. It loads `GET /api/sessions/{id}/usage` (the same payload as the `/usage` shorthand), which reads in-memory state without the session lock, so it answers while a turn runs. While open, it reloads when an LLM request starts or ends and on every usage update.

## Actual and equivalent cost

Cost is tracked twice, because subscription models are not billed per token:

- **Cost** (actual, `cost_usd`, `/budget cost N`): what the session costs in real money. Subscription models add nothing.
- **Equivalent cost** (`equivalent_cost_usd`, `/budget equivalent_cost N`): the price of everything, subscription usage included, i.e. what the session would have cost on the API. It is always at least the actual cost, and the same as it for sessions without subscription usage.

Each model request is priced when its response arrives. The first of these that is known counts:

1. **What the provider charged**, if it says so with the response. OpenRouter does. With a provider key of your own there (BYOK), that is OpenRouter's fee plus what the provider bills.
2. **The price that the provider reports** for the model, as last synced (see [Price](architecture.md#model-connections)). It is the price that the models list shows, including one that a LiteLLM operator has set. Providers only report one price for input and one for output. The discount for cached input and higher rates for long requests are therefore taken from the list price and scaled: if the reported input price is half the listed one, cached input costs half as much, too. For a model without a list price, cached input counts in full, so a budget is reached too early rather than too late.
3. **The list price** that carapace knows for the model, from [genai-prices](https://github.com/pydantic/genai-prices).

The list price depends on the model's **origin**, the `provider` and `name` of its catalog entry, never on its ID, which admins choose freely. On an OpenAI-compatible endpoint (`openai`, `openai-chat`, `openai-responses`), a name that isn't an OpenAI model is looked up as a LiteLLM model name: `gemini/gemini-3.5-flash` is priced at that provider, a bare `gemini-3.5-flash` at the vendor of that model. The endpoint may be self-hosted, so a model you run yourself under the name of a commercial one gets its list price too. A model without a known price is reported as unpriced and adds nothing to the cost; only the token limits stop it.

The cost is stored with the session usage (`ModelUsage.equivalent_cost_usd`), so it stays the same when a price changes or the model leaves the catalog. That also means that usage without a known price keeps costing nothing if the price becomes known later. Usage from before costs were stored has none: it is priced at the list price of its total tokens on every read, until the session uses the model again, which stores its cost. The origin is stored as well (`UsageTracker.origins`), since it tells subscription usage apart. Memory estimates and records store both, too. Migration 0036 added the origin to existing data from the catalog, and from the ID (`provider:name`) for models that were no longer in it. It also dropped estimates without a price from memory tasks that may still run, so those are estimated again.

A model counts as a subscription model by its provider (`SUBSCRIPTION_PROVIDERS` in `models/config.py`, today only `openai-codex`, see [chatgpt-subscription.md](chatgpt-subscription.md)). In a mixed session, e.g. the agent on a ChatGPT subscription and the sentinel on a pay-per-token API, only the API part is actual cost.

Both are limited independently, and reaching either one blocks the next LLM call with a message naming the limit and its `/budget` key. The cost gauge shows with a limit, as the other gauges do; the equivalent cost gauge shows with a limit or as soon as the session used a subscription model, then without a limit. `/usage` shows one cost per model, marking subscription models ("$0.42 · subscription"), and the actual cost per category and in total, with "(≈ $X equivalent)" added where subscription usage makes it differ (for the total: whenever the equivalent cost gauge shows). The session drawer shows the equivalent total under the same rule.

Migration 0010 renamed every stored cost limit (platform default, user defaults, sessions) to an equivalent cost limit, since the old limit already priced subscription usage at list price. The actual cost limit starts unset.

## Autonomy limit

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
