// Notifications

export interface NotificationPreferences {
  escalation_pending: boolean;
  attended_turn_completed: boolean;
  unattended_turn_completed: boolean;
  unattended_turn_failed: boolean;
  session_foreground: boolean;
}

export interface NotificationPreferencesPatch {
  escalation_pending?: boolean;
  attended_turn_completed?: boolean;
  unattended_turn_completed?: boolean;
  unattended_turn_failed?: boolean;
  session_foreground?: boolean;
}

export interface NotificationSubscriptionCreateRequest {
  endpoint: string;
  p256dh: string;
  auth: string;
  device_name: string;
  preferences?: NotificationPreferencesPatch;
}

export interface NotificationSubscriptionRecord {
  subscription_id: string;
  device_name: string;
  endpoint: string;
  subscribed_at: string;
  expires_at: string;
  last_heartbeat?: string | null;
  preferences: NotificationPreferences;
}

// Session

export type SandboxRuntimeKind = "docker" | "kubernetes";
export type SandboxStatus =
  | "running"
  | "scaled_down"
  | "stopped"
  | "missing"
  | "pending"
  | "error";

export interface SessionSandboxSnapshot {
  exists: boolean;
  runtime?: SandboxRuntimeKind | null;
  status: SandboxStatus;
  sandbox_id?: string | null;
  resource_id?: string | null;
  resource_kind?: string | null;
  storage_present: boolean;
  provisioned_bytes?: number | null;
  last_measured_used_bytes?: number | null;
  last_measured_at?: string | null;
  updated_at?: string | null;
  last_error?: string | null;
}

/** Sandboxes the current user holds against the per-user limits; a limit of 0 is off. */
export interface SandboxUsage {
  count: number;
  warn_at: number;
  max: number;
}

export type SandboxStatsWindow = "10m" | "1h" | "24h";

/** One sandbox in the admin overview (`GET /api/admin/sandboxes`). */
export interface AdminSandbox {
  sandbox_id: string;
  name: string;
  kind: "hot" | "warm" | "assigned" | "scaled_down";
  status: "running" | "starting" | "stopped" | "scaled_down";
  session_id: string | null;
  session_title: string | null;
  user: string | null;
  image: string | null;
  stale: boolean;
  created_at: string | null;
  cpu_percent: number | null;
  cpu_cores: number | null;
  memory_bytes: number | null;
  memory_limit_bytes: number | null;
  disk_bytes: number | null;
  /** Set when `disk_bytes` is the usage measured after the session's last turn or scale-down, not a live value. */
  disk_measured_at: string | null;
  /** The provisioned workspace volume on Kubernetes; null on Docker. */
  disk_limit_bytes: number | null;
  /** A hot sandbox's prefetch: skills in its store, of its user's recently used ones. Null before its first one. */
  prefetch_done: number | null;
  prefetch_total: number | null;
}

export interface SandboxStatsSample {
  t: string;
  /** Share of the sandbox's CPU allowance (`cpu_cores`) in use; 100 means all of it. */
  cpu_percent: number;
  memory_bytes: number;
  /** The newest workspace measurement (taken once a minute), carried forward; null until one succeeded. */
  disk_bytes: number | null;
}

/** A session's sandbox CPU and RAM history over one window; limits and `latest` are null without any samples. */
export interface SandboxStats {
  cpu_cores: number | null;
  memory_limit_bytes: number | null;
  /** The provisioned workspace volume on Kubernetes; null on Docker. */
  disk_limit_bytes: number | null;
  /** When the oldest retained sample was taken. */
  history_start: string | null;
  /** The newest 10 s sample whatever the window; the day view's last point is a minute aggregate. */
  latest: SandboxStatsSample | null;
  samples: SandboxStatsSample[];
}

export interface SessionAttributes {
  private: boolean;
  archived: boolean;
  pinned: boolean;
  favorite: boolean;
  unattended: boolean;
  ask_mode: boolean;
  yolo_mode: boolean;
}

export interface SessionAttributesPatch {
  private?: boolean;
  archived?: boolean;
  pinned?: boolean;
  favorite?: boolean;
  unattended?: boolean;
  ask_mode?: boolean;
  yolo_mode?: boolean;
}

export interface SessionBudgetSettings {
  input_tokens?: number | null;
  output_tokens?: number | null;
  /** Billed per token; subscription usage costs nothing here. */
  cost_usd?: string | null;
  /** The price of everything, subscription usage included. */
  equivalent_cost_usd?: string | null;
  tool_calls?: number | null;
  /** Tool call attempts since the last human interaction. */
  autonomous_tool_calls?: number | null;
}

/** Limits as `/budget` accepts them ("100k", "2.50"); `null` clears one, an omitted key keeps it. */
export type SessionBudgetPatch = Partial<Record<keyof SessionBudgetSettings, string | null>>;

/** Who started a session: the user (web UI or API), or an automation run. */
export type SessionOrigin = "user" | "automation";

/** The automation a session belongs to. */
export interface SessionOwner {
  kind: "automation";
  id: string;
  name: string;
  /** The automation's icon, one emoji. */
  icon: string | null;
}

/** Foreground is the user's normal field of view; background sessions are alive but out of the way. */
export type SessionVisibility = "foreground" | "background";

/** Who moved a session between foreground and background. */
export type VisibilityActor = "user" | "agent" | "system";

/** Why carapace brought a session forward; the client words it (`visibilityCause` messages). */
export type VisibilityCause = "needs_approval";

export interface SessionInfo {
  session_id: string;
  origin: SessionOrigin;
  /** What the session belongs to now, independent of its origin; null for the user's own chats. */
  owner: SessionOwner | null;
  visibility: SessionVisibility;
  /** Why the agent brought the session forward, in its words; null otherwise and once it went back. */
  foreground_reason: string | null;
  /** Why carapace brought the session forward; null otherwise and once it went back. */
  foreground_cause: VisibilityCause | null;
  created_at: string;
  last_active: string;
  title?: string;
  agent_model_name?: string | null;
  sentinel_model_name?: string | null;
  title_model_name?: string | null;
  compaction_model_name?: string | null;
  attributes: SessionAttributes;
  budget: SessionBudgetSettings;
  latest_automation_run?: SessionLatestAutomationRun | null;
  knowledge_last_committed_at?: string | null;
  knowledge_last_archive_path?: string | null;
  knowledge_last_commit_trigger?: string | null;
  activated_rules: string[];
  disabled_rules: string[];
  message_count: number;
  /** Billed per token; subscription usage is only in the equivalent cost. */
  total_cost_usd?: number | null;
  total_equivalent_cost_usd?: number | null;
  sandbox?: SessionSandboxSnapshot | null;
  status: SessionStatus;
}

/** Independent flags; the sidebar row shows one icon for the first set: needs you, running, failed, unread. */
export interface SessionStatus {
  /** A running turn waits on the user's approval. */
  needs_you: boolean;
  running: boolean;
  /** The agent replied after the user last looked at the session. */
  unread: boolean;
  /** The latest turn failed and the user has not looked at the session since. */
  failed: boolean;
}

/** What `/api/sessions/events` pushes: a session's list row as it is now. */
export interface SessionUpserted {
  type: "session_upserted";
  session: SessionInfo;
}

export interface SessionLatestAutomationRun {
  automation_id: string;
  trigger_kind: AutomationTriggerKind;
  triggered_at: string;
  data?: string | null;
  cron_expression?: string | null;
}

/** `GET /api/sessions/background-summary`: what a hint says about hidden sessions. No unread: the background must not become a second inbox. */
export interface BackgroundSummary {
  count: number;
  running: boolean;
  failed: boolean;
}

/** The server's summary of one owner's background sessions; `owner` null stands for the chats without owner. */
export interface BackgroundGroupSummary extends BackgroundSummary {
  owner: SessionOwner | null;
}

export interface SessionListPage {
  items: SessionInfo[];
  next_cursor?: string | null;
  has_more: boolean;
}

export interface SessionSearchHit {
  session: SessionInfo;
  /** Excerpt of the first matching chat message; only fulltext searches set it. */
  snippet?: string | null;
}

export interface SessionArchiveCommitResponse {
  session: SessionInfo;
  committed: boolean;
  archive_path?: string | null;
  committed_at?: string | null;
  trigger: string;
  reason?: string | null;
}

// Automations

export interface AutomationCronTrigger {
  type: "cron";
  expression: string;
  timezone?: string | null;
}

export interface AutomationDefinition {
  id: string;
  name: string;
  enabled: boolean;
  triggers: AutomationCronTrigger[];
  prompt: string;
  private: boolean;
  unattended: boolean;
  ask_mode: boolean;
  yolo_mode: boolean;
  archive_previous_sessions: boolean;
  /** The sessions its runs create start in the background. */
  start_in_background: boolean;
  persistent_session_id?: string | null;
  agent_model_name?: string | null;
  sentinel_model_name?: string | null;
  title_model_name?: string | null;
  memory_enabled: boolean;
  memory_context: boolean;
  /** One emoji, drawn monochrome where the automation shows. */
  icon: string | null;
  /** The skills its sessions see; null for every skill. */
  skills: string[] | null;
  /** The vault paths its sessions may receive besides the declared ones; null for no limit. */
  credentials: { extra: string[] } | null;
  /** Whether its sessions may push to the knowledge repo. */
  knowledge_push: boolean;
}

export type AutomationRunOutcome = "queued" | "running" | "ok" | "failed" | "cancelled";

/** One run of an automation: what triggered it, where it ran and how it ended. Times are ISO 8601 in UTC. */
export interface AutomationRun {
  id: string;
  automation_id: string;
  trigger_kind: AutomationTriggerKind;
  triggered_at: string;
  /** Null while queued, and for a run recalled from the queue. */
  started_at: string | null;
  /** Null while queued or running. */
  ended_at: string | null;
  outcome: AutomationRunOutcome;
  session_id: string;
  /** Null until a turn takes the run. */
  turn_id: string | null;
  /** Decimal strings; null until a turn takes the run, and growing while it runs. */
  cost: { cost_usd: string; equivalent_cost_usd: string } | null;
  /** Null until the session has a title. */
  session_title: string | null;
}

export interface AutomationSummary {
  /** Null when paused or without cron triggers. */
  next_run_at: string | null;
  /** Newest first, at most 20: `[0]` is the last run. */
  recent_runs: AutomationRun[];
  last_30_days: { runs: number; failed: number; cost_usd: string; equivalent_cost_usd: string };
}

/** What the access settings come to with the knowledge repo at HEAD, resolved by the server. */
export interface AutomationAccess {
  /** The vault paths skills/config.json binds to a slot of an allowed, enabled skill; filled even without a limit. */
  declared: { vault_path: string; skill: string; slot: string }[];
  /** Listed skills that skills/flake.nix does not list. */
  missing_skills: string[];
  /** Listed skills that skills/config.json turns off. */
  disabled_skills: string[];
}

/** An automation as the server lists it: its definition, how its runs went and what its access comes to. */
export interface Automation extends AutomationDefinition {
  summary: AutomationSummary;
  access: AutomationAccess;
}

export interface AutomationsFile {
  automations: Automation[];
}

export interface AutomationRunPage {
  items: AutomationRun[];
  next_cursor?: string | null;
  has_more: boolean;
}

/** What `/api/sessions/events` pushes when a run starts, changes outcome or is created. */
export interface AutomationRunNotice {
  type: "automation_run";
  run: AutomationRun;
  summary: AutomationSummary;
}

export interface AutomationRunResult {
  automation_id: string;
  session_id: string;
  created_new_session: boolean;
  outcome: "started" | "queued";
  session: SessionInfo;
}

export interface Attachment {
  name: string;
  path: string;
  file_id?: string;
  size?: number;
  mime?: string;
}

export interface SentFile {
  file_id: string;
  name: string;
  mime: string;
  size: number;
}

/** One output stream of a finished exec, cut to the tool output limit. */
export interface CapturedStream {
  text: string;
  /** Characters cut from the end. */
  omitted_chars: number;
}

/** A finished exec's output streams apart; the agent reads them joined in `result`. */
export interface ExecStreams {
  stdout: CapturedStream;
  stderr: CapturedStream;
  /** The sentences the agent's text adds below the streams: processes killed, where a long output was saved. */
  notes: string[];
}

/** The verdict of the sentinel or the user on an action. */
export type ApprovalVerdict = "allow" | "deny" | "escalate";
/**
 * Who decided: `policy` is the proxy's destination policy, not a reviewer. `skill` and `safe-list` only appear on
 * tool calls stored by older versions; their transcripts still render. `safe-list` marked every unreviewed tool
 * call, so it gets no badge, like a tool call without a decision today.
 */
export type ApprovalSource = "safe-list" | "sentinel" | "user" | "skill" | "bypass" | "autonomy" | "policy" | "unknown";

export type AutomationTriggerKind = "api" | "cron" | "manual";

/** Which automation and which kind of trigger started a turn; the conversation shows it as a header instead of a
 * user bubble. */
export interface TurnTrigger {
  automation_id: string;
  /** The automation's name when it fired. */
  automation_name: string;
  /** Its icon when it fired; triggers recorded before automations had icons have none. */
  automation_icon?: string | null;
  kind: AutomationTriggerKind;
  triggered_at: string;
}

export interface HistoryMessage {
  role: string;
  content: string;
  /** On the error event of a turn that stopped on an unexpected error. */
  traceback?: string;
  attachments?: Attachment[];
  final_status?: "success" | "warning";
  event_index?: number;
  timestamp?: string;
  /** On the user event that started a turn and the assistant event that ended it; older turns have none. */
  turn_id?: string;
  /** On the user event of a turn an automation started; older triggered turns have none. */
  trigger?: TurnTrigger;
  /** On a `visibility` event: where the session moved, who moved it and, towards the foreground, why. */
  visibility?: SessionVisibility;
  actor?: VisibilityActor;
  reason?: string | null;
  cause?: VisibilityCause | null;
  usage?: {
    model?: string | null;
    input_tokens?: number;
    output_tokens?: number;
    ttft_ms?: number | null;
    generation_ms?: number | null;
  };
  partial?: boolean;
  reasoning_duration_ms?: number;
  reasoning_tokens?: number;
  tool?: string;
  args?: Record<string, unknown>;
  detail?: string;
  approval_source?: ApprovalSource;
  approval_verdict?: ApprovalVerdict;
  approval_explanation?: string;
  /** What the sentinel told the agent about an operation it allowed. */
  approval_comment?: string;
  result?: string;
  files?: SentFile[];
  exit_code?: number;
  /** On a tool_result: a finished exec's streams; results saved before these fields have none. */
  streams?: ExecStreams;
  duration_ms?: number;
  /** On a read_skill result: the skill's icon for its card. */
  skill_icon?: string | null;
  /** On a domain access approval: the exec command that asked. */
  command?: string;
  request_id?: string;
  domain?: string;
  decision?: string;
  tool_call_id?: string;
  decision_source?: "user" | "system";
  message?: string;
  explanation?: string;
  ref?: string;
  changed_files?: string[];
  /** With `changed_files`: what is missing from it. Older push approvals have none. */
  changed_files_left_out?: LeftOutPaths[];
  vault_paths?: string[];
  names?: string[];
  descriptions?: string[];
  domains?: string[];
  tool_id?: string;
  /** On a `tool_call` or `tool_result` event: the provider's id of the call, which span notices name it by. */
  model_tool_call_id?: string;
  parent_tool_id?: string;
  compaction?: CompactionAnnotation;
  /** On a `compaction` event: the provider that compacted the context server-side. */
  provider?: string;
  /** On a `compaction` event: the provider's readable summary (Anthropic); absent when it is encrypted. */
  summary?: string;
  /** On a `compaction` event: why the provider's compaction failed. */
  failed?: string;
  /** With `failed`: the provider refused the setting, so the model compacts locally from now on. */
  rejected?: boolean;
}

/**
 * Compaction annotation attached to a history event:
 * - `{ folded_into, summary }` on a user/assistant/tool event folded into a summary node
 * - `{ orig_tokens, summary_tokens, model_text }` on a summarized tool_result
 *
 * `summary` / `model_text` carry the model-facing text so the main (uncompacted) view can show,
 * on demand, exactly what the model sees for a folded run or a shortened tool output.
 */
export interface CompactionAnnotation {
  folded_into?: string;
  summary?: string;
  orig_tokens?: number;
  summary_tokens?: number;
  model_text?: string;
}

export interface CompactionReport {
  mode: "manual" | "auto";
  before_tokens: number;
  after_tokens: number;
  thinking_dropped: number;
  turns_folded: number;
  tool_returns_compacted: number;
  message: string;
  error?: string;
}

// WebSocket protocol — Server → Client

export interface TokenChunk {
  type: "token";
  content: string;
  /** Sent on connect: all the running request wrote that no saved message holds; it replaces the open bubble's text. */
  replayed?: boolean;
}

export interface ThinkingChunk {
  type: "thinking";
  content: string;
  /** Sent on connect: the running request's thinking so far; it replaces the open bubble's text. */
  replayed?: boolean;
}

export type LlmActivityPhase = "processing_prompt" | "thinking" | "generating" | "tool_call";

export interface LlmActivity {
  request_id: string;
  source: "agent" | "sentinel";
  model?: string | null;
  phase: LlmActivityPhase;
  started_at: string;
  first_thinking_at?: string | null;
  last_thinking_at?: string | null;
  first_text_at?: string | null;
  /** The tool whose call the model is writing, while the phase is tool_call. */
  tool_name?: string | null;
  /** Characters of thinking, text and tool-call arguments streamed so far. */
  streamed_chars?: number;
}

export interface LlmActivityUpdate {
  type: "llm_activity";
  activity?: LlmActivity | null;
}

export interface LlmContextUpdate {
  type: "llm_context";
  role: DebugRole;
  request_id: string;
  status: LlmContextStatus;
}

/** A turn's span started or ended; clients refetch its timeline, and the turn list on a new *turn_id*. */
export interface SpanUpdate {
  type: "span";
  turn_id: string;
  span_id: string;
  kind: string;
  name: string;
  status: SpanStatus;
  /** ISO timestamp on the server's clock, also when the span is replayed to a client that (re)connects mid-turn. */
  started_at: string;
  /** The provider id of the tool call whose span this is or nests under. */
  tool_call_id?: string | null;
  /** Sent again on (re)connect because the span still runs, not because it just started. */
  replayed: boolean;
}

/** A step of a tool call that is still running, as far as its card needs it. */
export interface RunningSpan {
  spanId: string;
  kind: string;
  name: string;
  /** When the step started on the server's clock (ms since the epoch), also for a step replayed after a reconnect. */
  startedAt: number;
}

export interface ToolCallInfo {
  type: "tool_call";
  tool: string;
  args: Record<string, unknown>;
  detail: string;
  approval_source?: ApprovalSource;
  approval_verdict?: ApprovalVerdict;
  approval_explanation?: string;
  /** What the sentinel told the agent about an operation it allowed. */
  approval_comment?: string;
  tool_id?: string;
  parent_tool_id?: string;
  /** The provider's id of a model-issued call: links it to the card its streamed args opened. */
  tool_call_id?: string | null;
}

export interface ToolResultInfo {
  type: "tool_result";
  tool: string;
  result: string;
  exit_code?: number;
  tool_id?: string;
  tool_call_id?: string | null;
  files?: SentFile[];
  /** Only on an exec whose command finished; `result` stays the text the agent read. */
  streams?: ExecStreams;
  duration_ms?: number;
  /** Only on a read_skill that read the skill: its icon (SkillIcon). */
  skill_icon?: string | null;
}

/** The model started a tool call; its args follow as `tool_call_delta`s. */
export interface ToolCallStart {
  type: "tool_call_start";
  tool_call_id: string;
  tool: string;
}

/** The next piece of a streaming call's raw JSON args, to append to the ones before. */
export interface ToolCallDelta {
  type: "tool_call_delta";
  tool_call_id: string;
  args_delta: string;
}

/** The model finished writing the call's args, or the request was cancelled or failed while it did (`aborted`). */
export interface ToolCallEnd {
  type: "tool_call_end";
  tool_call_id: string;
  aborted: boolean;
}

export interface ApprovalRequest {
  type: "approval_request";
  tool_call_id: string;
  tool: string;
  args: Record<string, unknown>;
  explanation: string;
}

export interface DomainAccessApprovalRequest {
  type: "domain_access_approval_request";
  request_id: string;
  domain: string;
  command: string;
}

/** How many changed files below one top-level directory are missing from a list. */
export interface LeftOutPaths {
  /** "" for files at the top level, null for all directories that are not told apart. */
  directory: string | null;
  count: number;
}

export interface GitPushApprovalRequest {
  type: "git_push_approval_request";
  request_id: string;
  ref: string;
  explanation: string;
  changed_files: string[];
  changed_files_left_out: LeftOutPaths[];
}

export interface CredentialApprovalRequest {
  type: "credential_approval_request";
  request_id: string;
  vault_paths: string[];
  names: string[];
  descriptions: string[];
  /** Domains an up-front request (`cgate request`) asks for next to its credentials. */
  domains: string[];
  explanation: string;
}

/** Tiktoken prompt-mix percents for the last agent request (sum 100). */
export interface TurnUsageBreakdownPct {
  system: number;
  user: number;
  assistant: number;
  tool_calls: number;
  tool_returns: number;
  other: number;
}

export interface BudgetGauge {
  key: "input" | "output" | "cost" | "equivalent_cost" | "tool_calls" | "autonomy";
  label: string;
  current_value: string;
  current_amount?: number | null;
  /** `null` for a gauge shown without a limit: the equivalent cost of subscription usage. */
  limit_value: string | null;
  remaining_value?: string | null;
  fill_pct: number;
  reached: boolean;
  unavailable_reason?: string | null;
}

export interface TurnUsage {
  input_tokens: number;
  output_tokens: number;
  breakdown_pct?: TurnUsageBreakdownPct | null;
  /** Canonical agent model id for this usage row (e.g. anthropic:claude-haiku-4-5). */
  model?: string | null;
  /** Backend-resolved context window for this usage row. */
  context_cap_tokens?: number | null;
  ttft_ms?: number | null;
  total_duration_ms?: number | null;
  reasoning_duration_ms?: number | null;
  reasoning_tokens?: number | null;
  started_at?: string | null;
  first_thinking_at?: string | null;
  last_thinking_at?: string | null;
  first_text_at?: string | null;
  completed_at?: string | null;
  /** Session budget gauges rendered below the context gauge. */
  budget_gauges?: BudgetGauge[];
}

export interface Done {
  type: "done";
  content: string;
  thinking?: string;
  usage?: TurnUsage;
  final_status?: "success" | "warning";
  turn_id: string;
}

export interface ErrorMessage {
  type: "error";
  detail: string;
  turn_terminal?: boolean;
  /** Set on the error that ended a turn. */
  turn_id?: string;
  /** On an unexpected error: the server-side traceback, shown collapsed under the short detail. */
  traceback?: string | null;
}

export interface Cancelled {
  type: "cancelled";
  detail: string;
  turn_id: string;
}

export interface SessionTitleUpdate {
  type: "session_title";
  title: string;
  usage?: TurnUsage | null;
}

export interface StatusUpdate {
  type: "status";
  agent_running: boolean;
  usage?: TurnUsage;
  llm_activity?: LlmActivity | null;
  budget: SessionBudgetSettings;
}

export interface UserMessageNotification {
  type: "user_message";
  content: string;
  attachments?: Attachment[];
  trigger?: TurnTrigger | null;
  turn_id: string;
}

/** A message waiting for the agent in the session's queue: the user's own, or an automation run's (`trigger`). */
export interface QueuedMessage {
  id: string;
  content: string;
  attachments: Attachment[];
  trigger: TurnTrigger | null;
  /** Marked to reach the agent at the running turn's next model call. */
  send_now: boolean;
  created_at: string;
}

/** The session's whole queue, in order: on connect and on every change. */
export interface QueueUpdate {
  type: "queue";
  messages: QueuedMessage[];
}

/** A queued message taken back out of the queue, for the composer. */
export interface RecalledMessage {
  content: string;
  attachments: Attachment[];
  trigger: TurnTrigger | null;
}

/** A move between foreground and background, for the event line in the open conversation. */
export interface VisibilityChanged {
  type: "visibility_changed";
  visibility: SessionVisibility;
  actor: VisibilityActor;
  reason?: string | null;
  cause?: VisibilityCause | null;
  timestamp: string;
  event_index: number;
}

export type ServerMessage =
  | TokenChunk
  | ThinkingChunk
  | ToolCallInfo
  | ToolResultInfo
  | ToolCallStart
  | ToolCallDelta
  | ToolCallEnd
  | ApprovalRequest
  | DomainAccessApprovalRequest
  | GitPushApprovalRequest
  | CredentialApprovalRequest
  | Done
  | ErrorMessage
  | Cancelled
  | SessionTitleUpdate
  | LlmActivityUpdate
  | LlmContextUpdate
  | SpanUpdate
  | StatusUpdate
  | UserMessageNotification
  | QueueUpdate
  | VisibilityChanged;

/** The user's answer to an approval or escalation request (sent over REST). */
export type EscalationDecision = "allow" | "deny";

// Chat UI messages

export type ChatMessage =
  | {
      kind: "user";
      content: string;
      attachments?: Attachment[];
      trigger?: TurnTrigger;
      compaction?: CompactionAnnotation;
      timestamp?: string;
      turnIndex?: number;
      turnId?: string;
      eventIndex?: number;
    }
  | {
      kind: "assistant";
      content: string;
      eventIndex?: number;
      finalStatus?: "success" | "warning";
      compaction?: CompactionAnnotation;
      timestamp?: string;
      turnIndex?: number;
      turnDurationMs?: number;
      toolCount?: number;
      model?: string;
      inputTokens?: number;
      outputTokens?: number;
      ttftMs?: number;
      generationMs?: number;
      /** Intermediate narration emitted before a tool call, not the turn's final answer. */
      partial?: boolean;
      /** 1-based position of this assistant bubble within its turn, and the turn's total. */
      messageIndexInTurn?: number;
      turnMessageCount?: number;
      /** Only on the bubble that ended a turn with a timeline; links it to the debug view. */
      turnId?: string;
    }
  | {
      kind: "compaction_summary";
      nodeId: string;
      foldedCount: number;
      /** Turns (not raw messages) the fold covers, for the rail header label. */
      turnCount: number;
      /** Model-facing summary text shown when the rail header is expanded. */
      summary?: string;
      origTokens?: number;
      summaryTokens?: number;
      children: ChatMessage[];
    }
  | {
      kind: "visibility";
      visibility: SessionVisibility;
      actor: VisibilityActor;
      reason?: string | null;
      cause?: VisibilityCause | null;
      timestamp?: string;
    }
  | {
      kind: "provider_compaction";
      provider?: string;
      summary?: string;
      failed?: string;
      rejected?: boolean;
    }
  | { kind: "streaming"; content: string }
  | {
      kind: "thinking";
      content: string;
      reasoningDurationMs?: number;
      reasoningTokens?: number;
    }
  | {
      kind: "thinking_streaming";
      content: string;
      reasoningDurationMs?: number;
      reasoningTokens?: number;
    }
  | {
      kind: "tool_call";
      tool: string;
      args: Record<string, unknown>;
      detail: string;
      approvalSource?: ApprovalSource;
      approvalVerdict?: ApprovalVerdict;
      approvalExplanation?: string;
      approvalComment?: string;
      decisionMessage?: string;
      result?: string;
      files?: SentFile[];
      exitCode?: number;
      streams?: ExecStreams;
      durationMs?: number;
      /** A read_skill card's skill icon, once its result says it. */
      skillIcon?: string | null;
      loading?: boolean;
      toolId?: string;
      parentToolId?: string;
      compaction?: CompactionAnnotation;
      eventIndex?: number;
      /** The provider's id of a call the model is streaming; see `argsText`. */
      toolCallId?: string;
      /** The raw JSON args streamed so far. Set only on a streamed card, until its final tool_call replaces it. */
      argsText?: string;
      /** The model is still writing the args. */
      argsStreaming?: boolean;
      /** The streamed call never ran: the turn was cancelled, the model failed, or its args were rejected. */
      notRun?: boolean;
      /** The call's steps still running (sentinel, sandbox start, domain check...), from span notifications. */
      runningSpans?: RunningSpan[];
      children?: Array<{
        kind: "tool_call";
        tool: string;
        args: Record<string, unknown>;
        detail: string;
        approvalSource?: ApprovalSource;
        approvalVerdict?: ApprovalVerdict;
        approvalExplanation?: string;
        approvalComment?: string;
        decisionMessage?: string;
        result?: string;
        files?: SentFile[];
        exitCode?: number;
        loading?: boolean;
        toolId?: string;
        parentToolId?: string;
        compaction?: CompactionAnnotation;
      }>;
    }
  | { kind: "approval"; request: ApprovalRequest }
  | {
      kind: "domain_access_approval";
      request: DomainAccessApprovalRequest;
      decision?: EscalationDecision;
    }
  | {
      kind: "git_push_approval";
      request: GitPushApprovalRequest;
      decision?: EscalationDecision;
    }
  | {
      kind: "credential_approval";
      request: CredentialApprovalRequest;
      decision?: EscalationDecision;
    }
  /** A chat shorthand the UI ran (`line`) and what its REST calls answered; never part of the history. */
  | { kind: "command"; line: string; command: string; data: unknown }
  | {
      kind: "error";
      detail: string;
      eventIndex?: number;
      compaction?: CompactionAnnotation;
      turnTerminal?: boolean;
      /** On the error that ended a turn with a timeline; links it to the debug view. */
      turnId?: string;
      /** On an unexpected error: the server-side traceback, shown collapsed. */
      traceback?: string;
    };

// Memory (/api/memory). Mirrors src/carapace/memory/models.py.
// Decimal amounts arrive as strings, datetimes and dates as ISO strings.

export type MemoryTaskKind = "session_extract" | "week_digest" | "month_digest" | "mirror";
export type MemoryTaskStatus = "pending" | "queued" | "running" | "done" | "failed" | "cancelled";
/** "activity": last change first. "period": newest target period first, the order "run newest N" picks. */
export type MemoryTaskSort = "activity" | "period";
export type MemoryBlockedReason = "budget" | "dependencies";
export type MemorySpawnedBy = "auto" | "manual";
export type MemoryModelRole = "memory_low" | "memory_high";
export type MemoryDigestLevel = "week" | "month";
export type MemoryFactCategory = "user" | "social" | "surroundings";
export type MemoryFactSourceKind = "user_said" | "observed";
export type MemoryConfidence = "low" | "medium" | "high";
export type MemoryDurability = "durable" | "dated";
export type MemoryOutdatedReason = "prompt_version" | "model" | "input_format_version";
export type MemoryExtractionState = "missing" | "current" | "outdated";

export interface MemoryFact {
  category: MemoryFactCategory;
  statement: string;
  subject: string | null;
  source_seqs: number[];
  source_kind: MemoryFactSourceKind;
  confidence: MemoryConfidence;
  durability: MemoryDurability;
  valid_until: string | null;
}

export interface MemorySessionExtraction {
  abstract: string;
  outcomes: string[];
  open_loops: string[];
  on_my_mind: string[];
  facts: MemoryFact[];
  friction: string[];
  tags: string[];
}

export interface MemoryDigestTheme {
  theme: string;
  /** Session ids (week digests) or week keys (month digests). */
  refs: string[];
}

/** A deduplicated fact; user_said only if every merged source was. */
export interface MemoryDigestFact {
  category: MemoryFactCategory;
  statement: string;
  subject: string | null;
  source_kind: MemoryFactSourceKind;
  confidence: MemoryConfidence;
  durability: MemoryDurability;
  valid_until: string | null;
  /** Session ids (week digests) or week keys (month digests). */
  refs: string[];
}

export interface MemoryPeriodDigest {
  summary: string;
  on_my_mind: MemoryDigestTheme[];
  highlights: string[];
  open_loops: string[];
  learned: MemoryDigestFact[];
}

export interface MemoryProvenance {
  carapace_version: string;
  model: string;
  prompt_version: string;
  input_format_version: number;
  input_hash: string;
  input_tokens: number;
  output_tokens: number;
  /** Actual cost, derived from the model: 0 on a subscription. null when the model has no known pricing. */
  cost_usd: string | null;
  /** Subscription usage included. null when the model has no known price. */
  equivalent_cost_usd: string | null;
  duration_ms: number;
  task_id: number;
  created_at: string;
}

export interface MemoryTaskEstimate {
  model: string;
  input_tokens: number;
  output_tokens_cap: number;
  /** Actual cost, derived from the model: 0 on a subscription. null when the model has no known pricing. */
  cost_usd: string | null;
  /** Subscription usage included. null when the model has no known price. */
  equivalent_cost_usd: string | null;
}

export interface MemoryCoverageEntry {
  source_id: string;
  source_hash: string;
}

export interface MemoryTask {
  id: number;
  user: string;
  kind: MemoryTaskKind;
  target: string;
  status: MemoryTaskStatus;
  /** Session's week for extractions, the target for digests. */
  week_key: string | null;
  month_key: string | null;
  /** Model of the latest estimate, or the model that ran once finished. */
  model: string | null;
  blocked_reason: MemoryBlockedReason | null;
  spawned_by: MemorySpawnedBy;
  model_override: string | null;
  attempts: number;
  estimate: MemoryTaskEstimate | null;
  provenance: MemoryProvenance | null;
  result_id: number | null;
  error: string | null;
  created_at: string;
  queued_at: string | null;
  started_at: string | null;
  finished_at: string | null;
}

/** A digest's source tasks in its period, each counted by its latest task. */
export interface MemoryDependencySummary {
  /** Queued or running sources: the digest waits for them. */
  waiting: number;
  /** Pending sources: nobody runs them, so the digest does not wait. */
  pending_ids: number[];
  /** Sources without a current record whose latest attempt failed or was cancelled. */
  failed: number;
}

export interface MemoryTaskView extends MemoryTask {
  target_label: string;
  /** null for tasks that are not digests. */
  dependencies: MemoryDependencySummary | null;
}

export interface MemoryExtractionRecord {
  id: number;
  session_id: string;
  week_key: string;
  month_key: string;
  is_current: boolean;
  input_hash: string;
  provenance: MemoryProvenance;
  extraction: MemorySessionExtraction;
  created_at: string;
}

export interface MemoryDigestRecord {
  id: number;
  level: MemoryDigestLevel;
  period_key: string;
  is_current: boolean;
  coverage: MemoryCoverageEntry[];
  coverage_hash: string;
  provenance: MemoryProvenance;
  digest: MemoryPeriodDigest;
  created_at: string;
}

export interface MemoryBudgetWindowStatus {
  window_start: string;
  spent_cost_usd: string;
  spent_equivalent_cost_usd: string;
  spent_input_tokens: number;
  limit_cost_usd: string | null;
  limit_equivalent_cost_usd: string | null;
  limit_input_tokens: number | null;
}

export interface MemoryStatus {
  auto_mode: boolean;
  timezone: string;
  day: MemoryBudgetWindowStatus;
  month: MemoryBudgetWindowStatus;
  queue: Record<MemoryTaskStatus, number>;
  /** Queued tasks held back by the budget gate. */
  blocked: number;
  models: Record<MemoryModelRole, string>;
  /** Legacy sessions without a stored transcript, skipped by memory (as of the last sweep). */
  sessions_without_transcript: number;
  /** Outdated records without an open task: what POST /tasks/spawn-outdated would spawn. */
  outdated: MemoryTaskKindCounts;
}

export interface MemoryTaskKindCounts {
  session_extract: number;
  week_digest: number;
  month_digest: number;
}

export interface MemoryOutdatedSpawnResponse {
  created: MemoryTaskKindCounts;
  skipped: MemorySpawnSkip[];
}

/** GET /tasks query params (lists repeat the param) and the `filter` of a selection. */
export interface MemoryTaskFilter {
  status?: MemoryTaskStatus[] | null;
  kind?: MemoryTaskKind[] | null;
  /** Week (2026-W36) or month (2026-09) key. */
  period?: string | null;
  model?: string | null;
}

/** Exactly one of ids or filter; newest limits a filter to its newest N. */
export interface MemoryTaskSelection {
  ids?: number[] | null;
  filter?: MemoryTaskFilter | null;
  newest?: number | null;
}

/** Body of POST /tasks/estimate and POST /tasks/run. */
export interface MemoryTaskRunRequest {
  selection: MemoryTaskSelection;
  model_override?: string | null;
  /** Adds the pending and failed source tasks of the selected digests, so the digests wait for them. */
  include_dependencies?: boolean;
}

/** Body of POST /tasks/spawn: explicit targets, or (session_extract only) every session matching a filter. */
export interface MemoryTaskSpawnRequest {
  kind: MemoryTaskKind;
  targets?: string[] | null;
  filter?: MemorySessionFilter | null;
  model_override?: string | null;
}

export interface MemoryTaskCountResponse {
  count: number;
}

export interface MemorySpawnSkip {
  target: string;
  /** An ineligibility reason (private, automation_excluded, agent_running, no_transcript, no_user_message, deleted) or why the target got no task. */
  reason: string;
}

export interface MemoryTaskSpawnResponse {
  task_ids: number[];
  skipped: MemorySpawnSkip[];
}

export interface MemoryEstimateTotal {
  task_count: number;
  input_tokens: number;
  output_tokens_cap: number;
  /** Sums over priced tasks; unpriced_count tasks had no known pricing. */
  cost_usd: string;
  equivalent_cost_usd: string;
  unpriced_count: number;
}

/** Response of POST /tasks/estimate. */
export interface MemoryRunEstimate extends MemoryEstimateTotal {
  /** Tasks the run queues without an estimate: mirrors, and tasks whose input cannot be prepared. */
  unestimated: number;
  /** Pending and failed source tasks of the selection's digests that it leaves out; include_dependencies runs them too. */
  missing_dependencies: number;
}

export interface MemoryTaskListResponse {
  items: MemoryTaskView[];
  next_cursor: string | null;
  total: number;
  estimate: MemoryEstimateTotal;
}

export interface MemoryTaskRef {
  id: number;
  status: MemoryTaskStatus;
  blocked_reason: MemoryBlockedReason | null;
}

export interface MemoryFactCounts {
  user: number;
  social: number;
  surroundings: number;
}

export interface MemoryExtractionSummary {
  id: number;
  abstract: string;
  fact_counts: MemoryFactCounts;
  model: string;
  prompt_version: string;
  cost_usd: string | null;
  equivalent_cost_usd: string | null;
  created_at: string;
  /** Empty when current. */
  outdated: MemoryOutdatedReason[];
}

/** GET /sessions query params. */
export interface MemorySessionFilter {
  week?: string | null;
  state?: MemoryExtractionState[] | null;
  task_status?: MemoryTaskStatus[] | null;
  model?: string | null;
  origin?: SessionOrigin | null;
  /** Matched against the current extraction, for bulk respawns. */
  outdated_reason?: MemoryOutdatedReason | null;
}

export interface MemorySessionRow {
  session_id: string;
  title: string | null;
  origin: SessionOrigin;
  created_at: string;
  /** From the current extraction or the open task; null until first spawned. */
  week_key: string | null;
  extraction: MemoryExtractionSummary | null;
  task: MemoryTaskRef | null;
}

export interface MemorySessionListResponse {
  items: MemorySessionRow[];
  next_cursor: string | null;
  total: number;
}

export interface MemorySessionDetail {
  session: MemorySessionRow;
  current: MemoryExtractionRecord | null;
  /** Earlier extractions, newest first. */
  history: MemoryExtractionRecord[];
}

export interface MemoryDigestSummary {
  id: number;
  model: string;
  prompt_version: string;
  carapace_version: string;
  cost_usd: string | null;
  equivalent_cost_usd: string | null;
  created_at: string;
  /** Empty when current. */
  outdated: MemoryOutdatedReason[];
}

export interface MemoryPeriodNode {
  level: MemoryDigestLevel;
  key: string;
  start: string;
  end: string;
  /** Week: extracted/eligible sessions. Month: weeks with a current digest/weeks. */
  covered: number;
  total: number;
  digest: MemoryDigestSummary | null;
  /** Current digest's coverage no longer matches the period's sources. */
  stale: boolean;
  task: MemoryTaskRef | null;
}

export interface MemoryWeekNode extends MemoryPeriodNode {
  /** The week's sessions per day, Monday first. */
  days: number[];
}

export interface MemoryMonthNode extends MemoryPeriodNode {
  weeks: MemoryWeekNode[];
}

export interface MemoryPeriodTree {
  months: MemoryMonthNode[];
}

export interface MemoryPeriodDetail {
  node: MemoryPeriodNode;
  current: MemoryDigestRecord | null;
  history: MemoryDigestRecord[];
  /** Sources: sessions for a week, weeks for a month (the other list is empty). */
  sessions: MemorySessionRow[];
  weeks: MemoryPeriodNode[];
}

/** GET /facts query params. */
export interface MemoryFactFilter {
  category?: MemoryFactCategory[] | null;
  subject?: string | null;
  confidence?: MemoryConfidence[] | null;
  durability?: MemoryDurability[] | null;
  source_kind?: MemoryFactSourceKind[] | null;
  period?: string | null;
}

export interface MemoryFactView {
  id: number;
  extraction_id: number;
  session_id: string;
  session_title: string | null;
  category: MemoryFactCategory;
  subject: string | null;
  statement: string;
  source_kind: MemoryFactSourceKind;
  confidence: MemoryConfidence;
  durability: MemoryDurability;
  valid_until: string | null;
  source_seqs: number[];
  week_key: string;
  created_at: string;
}

export interface MemoryFactListResponse {
  items: MemoryFactView[];
}

/** The agent roles with a per-session LLM context (memory is not bound to a session). */
export const DEBUG_ROLES = ["agent", "sentinel", "titler", "compaction"] as const;
export type DebugRole = (typeof DEBUG_ROLES)[number];
export type LlmContextStatus = "running" | "completed" | "failed" | "interrupted";
/** The debug view's tabs: the turn timeline, then one per role. */
export const DEBUG_TABS = ["timeline", ...DEBUG_ROLES] as const;
export type DebugTab = (typeof DEBUG_TABS)[number];

/**
 * pydantic-ai's own serialization of messages and parts. Only the fields the formatted view reads are typed;
 * the raw toggle shows everything else, provider-specific fields included.
 */
export interface LlmPart {
  part_kind: string;
  content?: unknown;
  tool_name?: string;
  args?: unknown;
  tool_call_id?: string;
  outcome?: string;
  [key: string]: unknown;
}

export interface LlmMessage {
  kind: "request" | "response";
  parts: LlmPart[];
  usage?: LlmRequestUsage;
  [key: string]: unknown;
}

/** pydantic-ai's RequestUsage; `details` holds provider-specific counts such as reasoning tokens. */
export interface LlmRequestUsage {
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens?: number;
  cache_write_tokens?: number;
  input_audio_tokens?: number;
  output_audio_tokens?: number;
  cache_audio_read_tokens?: number;
  details?: Record<string, number>;
}

/** Both costs null when the model has no known pricing and the provider reported no cost (see PricedCost). */
export interface LlmRequestCost {
  cost_usd: string | null;
  equivalent_cost_usd: string | null;
  provider_cost_usd: string | null;
}

/** One recorded request of a role, for the debug view's timeline. Counts that are null are unknown: the record predates them. */
export interface LlmRequestRecord {
  ts: string;
  request_id: string | null;
  source: DebugRole | "memory";
  model_name: string | null;
  outcome: "completed" | "interrupted" | "failed";
  /** Null outside a turn (e.g. the titler) and on records from before turns were tagged. */
  turn_id: string | null;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number | null;
  cache_write_tokens: number | null;
  reasoning_tokens: number | null;
  cost: LlmRequestCost | null;
  started_at: string | null;
  first_token_at: string | null;
  first_thinking_at: string | null;
  last_thinking_at: string | null;
  first_text_at: string | null;
  completed_at: string | null;
  /** Estimated share of the input per message kind (sums to about 1), not billed tokens; null when not measured. */
  input_shape: InputShape | null;
}

export const INPUT_SHAPE_KINDS = ["system", "user", "assistant", "tool_calls", "tool_returns", "other"] as const;
export type InputShape = Record<(typeof INPUT_SHAPE_KINDS)[number], number>;

export interface LlmInstructionPart {
  content: string;
  dynamic: boolean;
  name: string | null;
}

export interface LlmToolDefinition {
  name: string;
  description?: string | null;
  parameters_json_schema: Record<string, unknown>;
  [key: string]: unknown;
}

export interface LlmContext {
  request_id: string;
  role: DebugRole;
  compaction_target: "agent" | "sentinel" | null;
  model_name: string;
  status: LlmContextStatus;
  started_at: string;
  completed_at: string | null;
  instructions: LlmInstructionPart[];
  messages: LlmMessage[];
  tool_definitions: LlmToolDefinition[];
  response: LlmMessage | null;
  error: string | null;
  cost: LlmRequestCost | null;
}

export type SpanStatus = "running" | "ok" | "error" | "interrupted";

/** One turn of a session; *status* is its root span's. */
export interface TurnSummary {
  turn_id: string;
  started_at: string;
  ended_at: string | null;
  prompt_preview: string;
  status: SpanStatus;
}

/** An LLM span's request: phase timestamps (null until reached, or unknown) and, once completed, usage and cost. */
export interface LlmPhases {
  role: DebugRole;
  request_id: string;
  model_name: string | null;
  first_token_at: string | null;
  first_thinking_at: string | null;
  last_thinking_at: string | null;
  first_text_at: string | null;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number | null;
  cache_write_tokens: number | null;
  cost: LlmRequestCost | null;
}

/** One timed step of a turn. The root has kind `turn` and no parent; unknown kinds are valid and count as "other". */
export interface Span {
  span_id: string;
  parent_id: string | null;
  kind: string;
  name: string;
  started_at: string;
  ended_at: string | null;
  status: SpanStatus;
  attrs: Record<string, string | number | boolean>;
  llm: LlmPhases | null;
}

export interface TurnTimeline {
  turn: TurnSummary;
  spans: Span[];
}

export const PROMPT_ROLES = ["agent", "sentinel", "titler", "compaction", "session_extract", "week_digest", "month_digest"] as const;
export type PromptRole = (typeof PROMPT_ROLES)[number];

export interface PromptSection {
  key: string;
  title: string;
  text: string;
  tokens: number;
}

/** A role's system prompt as the backend would assemble it now (the agent as a fresh session). */
export interface PromptPreview {
  role: PromptRole;
  model: string;
  sections: PromptSection[];
  total_tokens: number;
  /** Index of the last section in the cacheable prefix; null when nothing is cached. */
  cacheable_until: number | null;
  /** Agent only; null for the other roles. */
  memory_budget_tokens: number | null;
  memory_used_tokens: number | null;
}

// Home

export interface HomeNotices {
  /** Sessions with a pending approval or escalation, most recently active first. */
  pending_approvals: { session_id: string; session_title: string | null }[];
  failed_memory_tasks: number;
  outdated_memory_records: number;
  /** Only set when a memory budget is close to its limit. Amounts are decimal strings. */
  memory_budget: { metric: "cost" | "equivalent_cost"; used_usd: string; limit_usd: string; window: "day" | "month" } | null;
}

export interface HomeData {
  notices: HomeNotices;
}
