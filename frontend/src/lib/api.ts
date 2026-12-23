import type { ModelRole } from "./model-roles";
import { MODEL_KINDS, type CatalogModel, type OfferedModel, type TokenPrice } from "@/lib/model-catalog";
import type {
  Attachment,
  BackgroundGroupSummary,
  DebugRole,
  HistoryMessage,
  HomeData,
  Automation,
  AutomationDefinition,
  AutomationRunPage,
  AutomationRunResult,
  AutomationsFile,
  LlmContext,
  LlmRequestRecord,
  MemoryDigestLevel,
  MemoryFactFilter,
  MemoryFactListResponse,
  MemoryPeriodDetail,
  MemoryPeriodTree,
  MemoryRunEstimate,
  MemorySessionDetail,
  MemorySessionFilter,
  MemorySessionListResponse,
  MemoryOutdatedSpawnResponse,
  MemoryStatus,
  MemoryTaskCountResponse,
  MemoryTaskFilter,
  MemoryTaskListResponse,
  MemoryTaskSort,
  MemoryTaskRunRequest,
  MemoryTaskSelection,
  MemoryTaskSpawnRequest,
  MemoryTaskSpawnResponse,
  NotificationPreferencesPatch,
  NotificationSubscriptionCreateRequest,
  NotificationSubscriptionRecord,
  PromptPreview,
  PromptRole,
  RecalledMessage,
  SandboxStats,
  SandboxStatsWindow,
  AdminSandbox,
  SandboxUsage,
  SessionArchiveCommitResponse,
  SessionAttributesPatch,
  SessionBudgetPatch,
  SessionBudgetSettings,
  SessionInfo,
  SessionListPage,
  SessionOwner,
  SessionSandboxSnapshot,
  SessionSearchHit,
  SessionVisibility,
  TurnSummary,
  TurnTimeline,
} from "./types";
import { isRecord, readNumber, readString, readStringArray } from "./decoding";

export const AUTH_REQUIRED_EVENT = "carapace:auth-required";

function requestPath(input: RequestInfo | URL): string {
  if (input instanceof Request) return new URL(input.url).pathname;
  if (input instanceof URL) return input.pathname;
  return new URL(input, "http://carapace.local").pathname;
}

function shouldEmitAuthRequired(input: RequestInfo | URL): boolean {
  const path = requestPath(input);
  return path !== "/api/auth/login" && path !== "/api/auth/logout";
}

function emitAuthRequired(input: RequestInfo | URL): void {
  if (typeof window === "undefined" || !shouldEmitAuthRequired(input)) return;
  window.dispatchEvent(new Event(AUTH_REQUIRED_EVENT));
}

function requestMethod(input: RequestInfo | URL, init: RequestInit): string {
  if (init.method) return init.method;
  if (input instanceof Request) return input.method;
  return "GET";
}

async function fetch(
  input: RequestInfo | URL,
  init: RequestInit = {},
): Promise<Response> {
  const method = requestMethod(input, init).toUpperCase();
  const response = await globalThis.fetch(input, {
    ...init,
    cache:
      init.cache ??
      (method === "GET" || method === "HEAD" ? "no-store" : undefined),
    credentials: "include",
  });
  if (response.status === 401) {
    emitAuthRequired(input);
  }
  return response;
}

function headers(_session: string): HeadersInit {
  void _session;
  return {
    "Content-Type": "application/json",
  };
}

/** The fields that FastAPI rejected and why, from the list it answers with instead of a text. */
function describeInvalidFields(errors: unknown[]): string {
  return errors.filter(isRecord).map((error) => {
    // Starts with where the field is: "body", "query" or "path".
    const field = Array.isArray(error.loc) ? error.loc.slice(1).join(".") : "";
    const message = (readString(error, "msg") ?? "").replace(/^Value error, /, "");
    return field ? `${field}: ${message}` : message;
  }).join("; ");
}

async function readErrorMessage(
  res: Response,
  fallback: string,
): Promise<string> {
  try {
    const body = await res.json();
    if (isRecord(body)) {
      const detail = Array.isArray(body.detail) ? describeInvalidFields(body.detail) : readString(body, "detail");
      if (detail) return detail;
    }
  } catch {
    // Ignore parse errors and fall back to the generic status message below.
  }
  return `${fallback}: ${res.status}`;
}

export interface ServerMeta {
  version: string;
}

export interface AuthUserInfo {
  username: string;
  display_name: string | null;
  roles: string[];
  agentName: string;
  agentIcon: string;
}

export interface WebSocketTicketResponse {
  ticket: string;
}

export interface AdminUserInfo {
  username: string;
  enabled: boolean;
  token_version: number;
  display_name: string;
  email: string | null;
  roles: string[];
  created_at: string;
  updated_at: string;
  password_changed_at: string;
  last_login_at: string | null;
  config: unknown;
}

export interface AdminUserCreateInput {
  username: string;
  password: string;
  display_name?: string;
  email?: string | null;
  roles?: string[];
}

export interface AdminUserUpdateInput {
  display_name?: string;
  email?: string | null;
  roles?: string[];
  enabled?: boolean;
  password?: string;
}

function decodeAdminUser(raw: unknown): AdminUserInfo | null {
  if (!isRecord(raw)) return null;

  const username = readString(raw, "username");
  const displayName = readString(raw, "display_name");
  const createdAt = readString(raw, "created_at");
  const updatedAt = readString(raw, "updated_at");
  const passwordChangedAt = readString(raw, "password_changed_at");
  const tokenVersion = readNumber(raw, "token_version");
  if (
    !username ||
    displayName === undefined ||
    !createdAt ||
    !updatedAt ||
    !passwordChangedAt ||
    tokenVersion === undefined ||
    typeof raw.enabled !== "boolean"
  ) {
    return null;
  }

  return {
    username,
    enabled: raw.enabled,
    token_version: tokenVersion,
    display_name: displayName,
    email: readString(raw, "email") ?? null,
    roles: readStringArray(raw, "roles") ?? [],
    created_at: createdAt,
    updated_at: updatedAt,
    password_changed_at: passwordChangedAt,
    last_login_at: readString(raw, "last_login_at") ?? null,
    config: raw.config,
  };
}

function decodeAdminUsers(raw: unknown): AdminUserInfo[] {
  if (!Array.isArray(raw)) return [];
  return raw
    .map((item) => decodeAdminUser(item))
    .filter((item): item is AdminUserInfo => item !== null);
}

function decodeAuthUser(raw: unknown): AuthUserInfo | null {
  if (!isRecord(raw)) return null;
  const username = readString(raw, "username");
  if (!username) return null;
  const config = isRecord(raw.config) ? raw.config : {};
  return {
    username,
    display_name: readString(raw, "display_name") ?? null,
    roles: readStringArray(raw, "roles") ?? [],
    agentName: readString(config, "agent_name") ?? "",
    agentIcon: readString(config, "agent_icon") ?? "",
  };
}

export async function login(
  server: string,
  username: string,
  password: string,
): Promise<AuthUserInfo> {
  const res = await fetch(`${server}/api/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password }),
  });
  if (!res.ok) {
    throw new Error(await readErrorMessage(res, "Login failed"));
  }
  const body: unknown = await res.json();
  if (!isRecord(body) || !isRecord(body.user)) {
    throw new Error("Invalid login response");
  }
  const user = decodeAuthUser(body.user);
  if (user === null) {
    throw new Error("Invalid login response");
  }
  return user;
}

export async function getCurrentUser(server: string): Promise<AuthUserInfo> {
  const res = await fetch(`${server}/api/auth/me`, {
    headers: { "Content-Type": "application/json" },
  });
  if (!res.ok) {
    throw new Error(
      await readErrorMessage(res, "Failed to fetch current user"),
    );
  }
  const user = decodeAuthUser(await res.json());
  if (user === null) {
    throw new Error("Invalid user response");
  }
  return user;
}

export async function getWebSocketTicket(
  server: string,
  token: string,
): Promise<string> {
  const res = await fetch(`${server}/api/auth/ws-ticket`, {
    method: "POST",
    headers: headers(token),
  });
  if (!res.ok)
    throw new Error(
      await readErrorMessage(res, "Failed to create websocket ticket"),
    );
  const body = (await res.json()) as WebSocketTicketResponse;
  return body.ticket;
}

export async function logout(server: string): Promise<void> {
  const res = await fetch(`${server}/api/auth/logout`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
  });
  if (!res.ok && res.status !== 401) {
    throw new Error(await readErrorMessage(res, "Logout failed"));
  }
}

export async function listAdminUsers(server: string): Promise<AdminUserInfo[]> {
  const res = await fetch(`${server}/api/admin/users`, {
    headers: { "Content-Type": "application/json" },
  });
  if (!res.ok) {
    throw new Error(await readErrorMessage(res, "Failed to list users"));
  }
  return decodeAdminUsers(await res.json());
}

export async function createAdminUser(
  server: string,
  body: AdminUserCreateInput,
): Promise<AdminUserInfo> {
  const res = await fetch(`${server}/api/admin/users`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    throw new Error(await readErrorMessage(res, "Failed to create user"));
  }
  const user = decodeAdminUser(await res.json());
  if (user === null) {
    throw new Error("Invalid user response");
  }
  return user;
}

export async function updateAdminUser(
  server: string,
  username: string,
  body: AdminUserUpdateInput,
): Promise<AdminUserInfo> {
  const res = await fetch(
    `${server}/api/admin/users/${encodeURIComponent(username)}`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    },
  );
  if (!res.ok) {
    throw new Error(await readErrorMessage(res, "Failed to update user"));
  }
  const user = decodeAdminUser(await res.json());
  if (user === null) {
    throw new Error("Invalid user response");
  }
  return user;
}

export async function deleteAdminUser(
  server: string,
  username: string,
): Promise<void> {
  const res = await fetch(
    `${server}/api/admin/users/${encodeURIComponent(username)}`,
    {
      method: "DELETE",
      headers: { "Content-Type": "application/json" },
    },
  );
  if (!res.ok) {
    throw new Error(await readErrorMessage(res, "Failed to delete user"));
  }
}

export interface ApiKeyInfo {
  id: string;
  name: string;
  prefix: string;
  scopes: string[];
  created_at: string;
  last_used_at: string | null;
  expires_at: string | null;
  revoked_at: string | null;
}

export interface ApiKeyCreateInput {
  name: string;
  scopes: string[];
  expires_in_days?: number | null;
}

export interface ApiKeyCreateResult {
  key: ApiKeyInfo;
  secret: string;
}

export async function listApiKeys(server: string): Promise<ApiKeyInfo[]> {
  const res = await fetch(`${server}/api/keys`, {
    headers: { "Content-Type": "application/json" },
  });
  if (!res.ok) {
    throw new Error(await readErrorMessage(res, "Failed to list API keys"));
  }
  return (await res.json()) as ApiKeyInfo[];
}

export async function createApiKey(
  server: string,
  body: ApiKeyCreateInput,
): Promise<ApiKeyCreateResult> {
  const res = await fetch(`${server}/api/keys`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    throw new Error(await readErrorMessage(res, "Failed to create API key"));
  }
  return (await res.json()) as ApiKeyCreateResult;
}

export async function revokeApiKey(server: string, id: string): Promise<void> {
  const res = await fetch(`${server}/api/keys/${encodeURIComponent(id)}`, {
    method: "DELETE",
    headers: { "Content-Type": "application/json" },
  });
  if (!res.ok) {
    throw new Error(await readErrorMessage(res, "Failed to revoke API key"));
  }
}

export async function getServerMeta(
  server: string,
  token: string,
): Promise<ServerMeta> {
  const res = await fetch(`${server}/api/meta`, {
    headers: headers(token),
  });
  if (!res.ok)
    throw new Error(`Failed to fetch server metadata: ${res.status}`);
  return res.json();
}

/** Moves a session between foreground and background; the server appends the move to its conversation. */
export async function moveSession(
  server: string,
  token: string,
  sessionId: string,
  visibility: SessionVisibility,
): Promise<SessionInfo> {
  const res = await fetch(`${server}/api/sessions/${sessionId}/visibility`, {
    method: "POST",
    headers: headers(token),
    body: JSON.stringify({ visibility }),
  });
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to move session"));
  return res.json();
}

/** The background sessions per owner (null: chats without owner), newest background activity first. */
export async function fetchBackgroundSummary(server: string, token: string): Promise<BackgroundGroupSummary[]> {
  const res = await fetch(`${server}/api/sessions/background-summary`, { headers: headers(token) });
  if (!res.ok) throw new Error(`Failed to load background summary: ${res.status}`);
  return res.json();
}

/**
 * One page of an owner's sessions (null: chats without owner), most recently active first: in both visibilities, or
 * with `visibility: "background"` the unarchived background sessions a sidebar hint hides.
 */
export async function listOwnerSessions(
  server: string,
  token: string,
  owner: Pick<SessionOwner, "kind" | "id"> | null,
  options: {
    limit: number;
    cursor?: string | null;
    visibility?: "background";
    includeArchived?: boolean;
    includeMessageCount?: boolean;
  },
): Promise<SessionListPage> {
  const params = new URLSearchParams();
  if (options.visibility) params.set("visibility", options.visibility);
  params.set("owner", owner ? `${owner.kind}:${owner.id}` : "none");
  params.set("limit", String(options.limit));
  if (options.includeMessageCount) params.set("include_message_count", "true");
  if (options.includeArchived) params.set("include_archived", "true");
  if (options.cursor) params.set("cursor", options.cursor);
  const res = await fetch(`${server}/api/sessions?${params.toString()}`, { headers: headers(token) });
  if (!res.ok) throw new Error(`Failed to list sessions: ${res.status}`);
  return res.json();
}

export async function listSessions(
  server: string,
  token: string,
  options?: {
    includeArchived?: boolean;
    includeMessageCount?: boolean;
    limit?: number;
    cursor?: string | null;
  },
): Promise<SessionListPage> {
  const params = new URLSearchParams();
  if (options?.includeMessageCount ?? true) {
    params.set("include_message_count", "true");
  }
  if (options?.includeArchived) {
    params.set("include_archived", "true");
  }
  if (typeof options?.limit === "number") {
    params.set("limit", String(options.limit));
  }
  if (options?.cursor) {
    params.set("cursor", options.cursor);
  }
  const res = await fetch(`${server}/api/sessions?${params.toString()}`, {
    headers: headers(token),
  });
  if (!res.ok) throw new Error(`Failed to list sessions: ${res.status}`);
  return res.json();
}

/** The user's sessions, active and archived, whose title (or, with `fulltext`, a chat message) contains `query`. */
export async function searchSessions(
  server: string,
  token: string,
  query: string,
  options: { fulltext: boolean },
): Promise<SessionSearchHit[]> {
  const params = new URLSearchParams({ q: query });
  if (options.fulltext) {
    params.set("fulltext", "true");
  }
  const res = await fetch(`${server}/api/sessions/search?${params.toString()}`, {
    headers: headers(token),
  });
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to search sessions"));
  return res.json();
}

export async function getSandboxUsage(
  server: string,
  token: string,
): Promise<SandboxUsage> {
  const res = await fetch(`${server}/api/sandboxes/usage`, {
    headers: headers(token),
  });
  if (!res.ok) throw new Error(`Failed to fetch sandbox usage: ${res.status}`);
  return res.json();
}

export async function getSession(
  server: string,
  token: string,
  sessionId: string,
): Promise<SessionInfo> {
  const res = await fetch(`${server}/api/sessions/${sessionId}`, {
    headers: headers(token),
  });
  if (!res.ok) throw new Error(`Failed to fetch session: ${res.status}`);
  return res.json();
}

export async function createSession(
  server: string,
  token: string,
  options?: {
    private?: boolean;
    unattended?: boolean;
    ask_mode?: boolean;
    yolo_mode?: boolean;
  },
): Promise<SessionInfo> {
  const res = await fetch(`${server}/api/sessions`, {
    method: "POST",
    headers: headers(token),
    body: JSON.stringify(options ?? {}),
  });
  if (!res.ok) throw new Error(`Failed to create session: ${res.status}`);
  return res.json();
}

export async function updateSession(
  server: string,
  token: string,
  sessionId: string,
  body: {
    title?: string;
    attributes?: SessionAttributesPatch;
    agent_model_name?: string | null;
    sentinel_model_name?: string | null;
    title_model_name?: string | null;
    compaction_model_name?: string | null;
    budget?: SessionBudgetPatch;
  },
): Promise<SessionInfo> {
  const res = await fetch(`${server}/api/sessions/${sessionId}`, {
    method: "PATCH",
    headers: headers(token),
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to update session"));
  return res.json();
}

export async function forkSession(
  server: string,
  token: string,
  sessionId: string,
  body: {
    eventIndex: number;
    unattended?: boolean;
    ask_mode?: boolean;
    yolo_mode?: boolean;
  },
): Promise<SessionInfo> {
  const res = await fetch(`${server}/api/sessions/${sessionId}/fork`, {
    method: "POST",
    headers: headers(token),
    body: JSON.stringify({
      event_index: body.eventIndex,
      unattended: body.unattended,
      ask_mode: body.ask_mode,
      yolo_mode: body.yolo_mode,
    }),
  });
  if (!res.ok) throw new Error(`Failed to fork session: ${res.status}`);
  return res.json();
}

export async function commitSessionKnowledge(
  server: string,
  token: string,
  sessionId: string,
): Promise<SessionArchiveCommitResponse> {
  const res = await fetch(
    `${server}/api/sessions/${sessionId}/knowledge/commit`,
    {
      method: "POST",
      headers: headers(token),
    },
  );
  if (!res.ok)
    throw new Error(`Failed to commit session knowledge: ${res.status}`);
  return res.json();
}

export async function deleteSession(
  server: string,
  token: string,
  sessionId: string,
): Promise<void> {
  const res = await fetch(`${server}/api/sessions/${sessionId}`, {
    method: "DELETE",
    headers: headers(token),
  });
  if (!res.ok) throw new Error(`Failed to delete session: ${res.status}`);
}

export async function fetchSandbox(
  server: string,
  token: string,
  sessionId: string,
): Promise<SessionSandboxSnapshot> {
  const res = await fetch(`${server}/api/sessions/${sessionId}/sandbox`, {
    headers: headers(token),
  });
  if (!res.ok) throw new Error(`Failed to fetch sandbox: ${res.status}`);
  return res.json();
}

export async function fetchSandboxStats(
  server: string,
  token: string,
  sessionId: string,
  window: SandboxStatsWindow,
): Promise<SandboxStats> {
  const res = await fetch(`${server}/api/sessions/${sessionId}/sandbox/stats?window=${window}`, {
    headers: headers(token),
  });
  if (!res.ok) throw new Error(`Failed to fetch sandbox stats: ${res.status}`);
  return res.json();
}

export async function listAdminSandboxes(server: string): Promise<AdminSandbox[]> {
  const res = await fetch(`${server}/api/admin/sandboxes`, { headers: headers("") });
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to list sandboxes"));
  return res.json();
}

export async function startSandbox(
  server: string,
  token: string,
  sessionId: string,
): Promise<SessionSandboxSnapshot> {
  const res = await fetch(`${server}/api/sessions/${sessionId}/sandbox/up`, {
    method: "POST",
    headers: headers(token),
  });
  if (!res.ok) throw new Error(`Failed to start sandbox: ${res.status}`);
  return res.json();
}

export async function stopSandbox(
  server: string,
  token: string,
  sessionId: string,
): Promise<SessionSandboxSnapshot> {
  const res = await fetch(`${server}/api/sessions/${sessionId}/sandbox/down`, {
    method: "POST",
    headers: headers(token),
  });
  if (!res.ok) throw new Error(`Failed to scale down sandbox: ${res.status}`);
  return res.json();
}

// Session actions -------------------------------------------------------
// Everything the chat does to a session goes over REST; the WebSocket only reports what happens.

async function sessionAction(server: string, sessionId: string, path: string, failure: string, body?: unknown, method = "POST"): Promise<Response> {
  const res = await fetch(`${server}/api/sessions/${sessionId}/${path}`, {
    method,
    headers: headers(""),
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) throw new Error(await readErrorMessage(res, failure));
  return res;
}

/**
 * Send the user's message: the server starts a turn when the session is idle and queues it otherwise; either
 * way the result arrives over the WebSocket. With *interrupt* the server also stops the running turn.
 */
export async function sendSessionMessage(
  server: string,
  sessionId: string,
  content: string,
  attachments: Attachment[],
  { interrupt = false }: { interrupt?: boolean } = {},
): Promise<void> {
  await sessionAction(server, sessionId, "messages", "Failed to send the message", { content, attachments, interrupt });
}

/** Take a queued message back out of the queue. Null when it is gone already: the agent has it, or another client took it. */
export async function recallQueuedMessage(server: string, sessionId: string, queuedMessageId: string): Promise<RecalledMessage | null> {
  const res = await fetch(`${server}/api/sessions/${sessionId}/queue/${queuedMessageId}`, { method: "DELETE", headers: headers("") });
  if (res.status === 409) return null;
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to recall the message"));
  return (await res.json()) as RecalledMessage;
}

/**
 * Hand a queued message to the running turn at its next model call (in an idle session: start a turn with the
 * whole queue). A message a turn already took (the click raced it) is no error.
 */
export async function sendQueuedMessageNow(server: string, sessionId: string, queuedMessageId: string): Promise<void> {
  const res = await fetch(`${server}/api/sessions/${sessionId}/queue/${queuedMessageId}/send-now`, {
    method: "POST",
    headers: headers(""),
  });
  if (!res.ok && res.status !== 409) throw new Error(await readErrorMessage(res, "Failed to send the message now"));
}

/** Stop the running turn. A turn that already ended on its own (the click raced it) is no error. */
export async function cancelTurn(server: string, sessionId: string): Promise<void> {
  const res = await fetch(`${server}/api/sessions/${sessionId}/cancel`, { method: "POST", headers: headers("") });
  if (!res.ok && res.status !== 409) throw new Error(await readErrorMessage(res, "Failed to stop the turn"));
}

/**
 * Answer a tool approval or a sentinel escalation by its request id. A request no longer open (answered in
 * another tab, a double click, a turn that ended) is no error: the click raced it.
 */
export async function answerApproval(
  server: string,
  sessionId: string,
  requestId: string,
  decision: "allow" | "deny",
  message: string | undefined,
): Promise<void> {
  const res = await fetch(`${server}/api/sessions/${sessionId}/approvals/${encodeURIComponent(requestId)}`, {
    method: "POST",
    headers: headers(""),
    body: JSON.stringify({ decision, message }),
  });
  if (!res.ok && res.status !== 404) throw new Error(await readErrorMessage(res, "Failed to send the answer"));
}

export async function retryLatestTurn(server: string, sessionId: string): Promise<string> {
  const res = await sessionAction(server, sessionId, "retry", "Failed to retry the turn");
  return ((await res.json()) as { turn_id: string }).turn_id;
}

export async function resetToTurn(server: string, sessionId: string, eventIndex: number): Promise<void> {
  await sessionAction(server, sessionId, "reset", "Failed to reset the session", { event_index: eventIndex });
}

export async function generateSessionTitle(server: string, sessionId: string): Promise<SessionInfo> {
  const res = await sessionAction(server, sessionId, "title/generate", "Failed to generate a title");
  return (await res.json()) as SessionInfo;
}

/** Compact the history now; the report is what the `compact` result card shows. */
export async function compactSession(server: string, sessionId: string, focus: string | undefined): Promise<unknown> {
  const res = await sessionAction(server, sessionId, "compaction", "Failed to compact the session", { focus });
  return res.json();
}

export async function uncompactSession(server: string, sessionId: string): Promise<unknown> {
  const res = await sessionAction(server, sessionId, "compaction", "Failed to uncompact the session", undefined, "DELETE");
  return res.json();
}

export async function wipeSandbox(
  server: string,
  token: string,
  sessionId: string,
): Promise<SessionSandboxSnapshot> {
  const res = await fetch(`${server}/api/sessions/${sessionId}/sandbox/wipe`, {
    method: "POST",
    headers: headers(token),
  });
  if (!res.ok) throw new Error(`Failed to wipe sandbox: ${res.status}`);
  return res.json();
}

// Git status / sync -----------------------------------------------------

export interface SandboxGitStatus {
  running: boolean;
  branch: string | null;
  upstream: boolean;
  ahead: number | null;
  behind: number | null;
  fetched: boolean;
}

export interface GlobalGitStatus {
  remote_configured: boolean;
  ahead: number;
  behind: number;
  head: string | null;
  head_subject: string | null;
}

export interface GitActionResult {
  ok: boolean;
  message: string;
  denied: boolean;
}

// B1: sandbox /workspace clone ↔ backend repo
export async function getSandboxGit(
  server: string,
  token: string,
  sessionId: string,
  options?: { fetch?: boolean },
): Promise<SandboxGitStatus> {
  const doFetch = options?.fetch ?? true;
  const res = await fetch(
    `${server}/api/sessions/${sessionId}/sandbox/git?fetch=${doFetch}`,
    { headers: headers(token) },
  );
  if (!res.ok) throw new Error(`Failed to fetch sandbox git status: ${res.status}`);
  return res.json();
}

export async function sandboxGitPull(
  server: string,
  token: string,
  sessionId: string,
): Promise<GitActionResult> {
  const res = await fetch(
    `${server}/api/sessions/${sessionId}/sandbox/git/pull`,
    { method: "POST", headers: headers(token) },
  );
  if (!res.ok) throw new Error(`Failed to pull sandbox: ${res.status}`);
  return res.json();
}

export async function sandboxGitPush(
  server: string,
  token: string,
  sessionId: string,
): Promise<GitActionResult> {
  const res = await fetch(
    `${server}/api/sessions/${sessionId}/sandbox/git/push`,
    { method: "POST", headers: headers(token) },
  );
  if (!res.ok) throw new Error(`Failed to push sandbox: ${res.status}`);
  return res.json();
}

// B2: backend per-user repo ↔ external remote
export async function getGlobalGit(
  server: string,
  token: string,
): Promise<GlobalGitStatus> {
  const res = await fetch(`${server}/api/git/status`, { headers: headers(token) });
  if (!res.ok) throw new Error(`Failed to fetch global git status: ${res.status}`);
  return res.json();
}

export async function globalGitPull(
  server: string,
  token: string,
): Promise<GitActionResult> {
  const res = await fetch(`${server}/api/git/pull`, {
    method: "POST",
    headers: headers(token),
  });
  if (!res.ok) throw new Error(`Failed to pull global repo: ${res.status}`);
  return res.json();
}

export async function globalGitPush(
  server: string,
  token: string,
): Promise<GitActionResult> {
  const res = await fetch(`${server}/api/git/push`, {
    method: "POST",
    headers: headers(token),
  });
  if (!res.ok) throw new Error(`Failed to push global repo: ${res.status}`);
  return res.json();
}

export interface UploadedFile {
  name: string;
  path: string;
  file_id: string;
  size: number;
  mime: string;
}

export function uploadSandboxFile(
  server: string,
  sessionId: string,
  file: File,
  opts: { onProgress?: (fraction: number) => void; signal?: AbortSignal } = {},
): Promise<UploadedFile> {
  return new Promise<UploadedFile>((resolve, reject) => {
    const form = new FormData();
    form.append("file", file, file.name);

    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${server}/api/sessions/${sessionId}/sandbox/files`);
    xhr.withCredentials = true;

    if (xhr.upload && opts.onProgress) {
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable) opts.onProgress!(e.loaded / e.total);
      };
    }

    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          resolve(JSON.parse(xhr.responseText) as UploadedFile);
        } catch {
          reject(new Error("Invalid upload response"));
        }
        return;
      }
      let detail = `Upload failed: ${xhr.status}`;
      try {
        const body = JSON.parse(xhr.responseText);
        if (isRecord(body)) {
          const d = readString(body, "detail");
          if (d) detail = d;
        }
      } catch {
        // keep generic message
      }
      reject(new Error(detail));
    };
    xhr.onerror = () => reject(new Error("Upload failed"));
    xhr.onabort = () => reject(new DOMException("Aborted", "AbortError"));

    if (opts.signal) {
      if (opts.signal.aborted) {
        xhr.abort();
        return;
      }
      opts.signal.addEventListener("abort", () => xhr.abort(), { once: true });
    }

    xhr.send(form);
  });
}

export function sentFileUrl(
  server: string,
  sessionId: string,
  fileId: string,
  opts: { download?: boolean; artifact?: boolean } = {},
): string {
  const query = opts.download ? "?download=1" : opts.artifact ? "?artifact=1" : "";
  return `${server}/api/sessions/${sessionId}/files/${fileId}${query}`;
}

export async function fetchSentFile(
  server: string,
  sessionId: string,
  fileId: string,
  opts: { download?: boolean } = {},
): Promise<Blob> {
  const res = await fetch(sentFileUrl(server, sessionId, fileId, opts));
  if (!res.ok) throw new Error(`Failed to fetch file: ${res.status}`);
  return res.blob();
}

export async function fetchHistory(
  server: string,
  token: string,
  sessionId: string,
): Promise<HistoryMessage[]> {
  const res = await fetch(`${server}/api/sessions/${sessionId}/history`, {
    headers: headers(token),
  });
  if (!res.ok) throw new Error(`Failed to fetch history: ${res.status}`);
  return res.json();
}

/** The `/usage` payload, also while a turn runs; shaped like that command's result data. */
export async function fetchSessionUsage(server: string, token: string, sessionId: string): Promise<unknown> {
  const res = await fetch(`${server}/api/sessions/${sessionId}/usage`, { headers: headers(token) });
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to load the session usage"));
  return res.json();
}

export interface CompactionPreviewInfo {
  context_tokens: number | null;
  threshold_tokens: number;
  context_window_tokens: number;
  thinking_dropped: number;
  turns_folded: number;
  fold_tokens: number;
  tool_outputs: { tool_name: string; tokens: number }[];
  estimated_tokens_without_summaries: number;
}

/** Dry run of `/compact` from the server's planners; no LLM call. */
export async function fetchCompactionPreview(server: string, token: string, sessionId: string): Promise<CompactionPreviewInfo> {
  const res = await fetch(`${server}/api/sessions/${sessionId}/compaction/preview`, { headers: headers(token) });
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to load the compaction preview"));
  return res.json();
}

/** The latest LLM context of *role* in the session; null before the role's first request. */
export async function fetchLlmContext(
  server: string,
  token: string,
  sessionId: string,
  role: DebugRole,
): Promise<LlmContext | null> {
  const res = await fetch(`${server}/api/sessions/${sessionId}/llm-contexts/${role}`, { headers: headers(token) });
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to load the LLM context"));
  return (await res.json()) as LlmContext | null;
}

export async function fetchLlmRequests(
  server: string,
  token: string,
  sessionId: string,
  role: DebugRole,
): Promise<LlmRequestRecord[]> {
  const res = await fetch(`${server}/api/sessions/${sessionId}/llm-requests?role=${role}`, { headers: headers(token) });
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to load the LLM requests"));
  return (await res.json()) as LlmRequestRecord[];
}

export async function fetchTurns(server: string, token: string, sessionId: string): Promise<TurnSummary[]> {
  const res = await fetch(`${server}/api/sessions/${sessionId}/turns`, { headers: headers(token) });
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to load the turns"));
  return (await res.json()) as TurnSummary[];
}

export async function fetchTurnTimeline(server: string, token: string, sessionId: string, turnId: string): Promise<TurnTimeline> {
  const res = await fetch(`${server}/api/sessions/${sessionId}/turns/${turnId}/timeline`, { headers: headers(token) });
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to load the turn timeline"));
  return (await res.json()) as TurnTimeline;
}

export async function postInteractivePresence(
  server: string,
  token: string,
  body: {
    session_id: string;
    source_id: string;
    focus_state: "visible" | "hidden" | "inactive";
  },
  options?: { keepalive?: boolean },
): Promise<void> {
  const res = await fetch(`${server}/api/notifications/presence`, {
    method: "POST",
    headers: headers(token),
    body: JSON.stringify(body),
    keepalive: options?.keepalive,
  });
  if (!res.ok) {
    throw new Error(`Failed to update presence: ${res.status}`);
  }
}

export async function postNotificationSubscriptionPresence(
  server: string,
  token: string,
  subscriptionId: string,
  body: {
    session_id: string;
    focus_state: "visible" | "hidden" | "inactive";
  },
  options?: { keepalive?: boolean },
): Promise<void> {
  const res = await fetch(
    `${server}/api/notifications/subscriptions/${subscriptionId}/presence`,
    {
      method: "POST",
      headers: headers(token),
      body: JSON.stringify(body),
      keepalive: options?.keepalive,
    },
  );
  if (!res.ok) {
    throw new Error(
      `Failed to update notification subscription presence: ${res.status}`,
    );
  }
}

export async function getVapidPublicKey(server: string): Promise<string> {
  const res = await fetch(`${server}/api/config/vapid-public-key`);
  if (!res.ok) {
    throw new Error(
      await readErrorMessage(res, "Failed to fetch VAPID public key"),
    );
  }
  const body = await res.json();
  if (!isRecord(body)) {
    throw new Error("Invalid VAPID public key response");
  }
  const vapidPublicKey = readString(body, "vapid_public_key");
  if (!vapidPublicKey) {
    throw new Error("Missing VAPID public key in response");
  }
  return vapidPublicKey;
}

export async function listNotificationSubscriptions(
  server: string,
  token: string,
): Promise<NotificationSubscriptionRecord[]> {
  const res = await fetch(`${server}/api/notifications/subscriptions`, {
    headers: headers(token),
  });
  if (!res.ok) {
    throw new Error(
      await readErrorMessage(res, "Failed to list notification subscriptions"),
    );
  }
  return res.json();
}

export async function upsertNotificationSubscription(
  server: string,
  token: string,
  body: NotificationSubscriptionCreateRequest,
): Promise<NotificationSubscriptionRecord> {
  const res = await fetch(`${server}/api/notifications/subscriptions`, {
    method: "POST",
    headers: headers(token),
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    throw new Error(
      await readErrorMessage(res, "Failed to save notification subscription"),
    );
  }
  return res.json();
}

export async function updateNotificationSubscriptionPreferences(
  server: string,
  token: string,
  subscriptionId: string,
  body: NotificationPreferencesPatch,
): Promise<NotificationSubscriptionRecord> {
  const res = await fetch(
    `${server}/api/notifications/subscriptions/${subscriptionId}/preferences`,
    {
      method: "PATCH",
      headers: headers(token),
      body: JSON.stringify(body),
    },
  );
  if (!res.ok) {
    throw new Error(
      await readErrorMessage(res, "Failed to update notification preferences"),
    );
  }
  return res.json();
}

export async function sendTestNotification(
  server: string,
  token: string,
  subscriptionId: string,
): Promise<void> {
  const res = await fetch(
    `${server}/api/notifications/subscriptions/${subscriptionId}/test`,
    {
      method: "POST",
      headers: headers(token),
    },
  );
  if (!res.ok) {
    throw new Error(
      await readErrorMessage(res, "Failed to send test notification"),
    );
  }
}

export async function deleteNotificationSubscription(
  server: string,
  token: string,
  subscriptionId: string,
): Promise<void> {
  const res = await fetch(
    `${server}/api/notifications/subscriptions/${subscriptionId}`,
    {
      method: "DELETE",
      headers: headers(token),
    },
  );
  if (!res.ok && res.status !== 404) {
    throw new Error(
      await readErrorMessage(res, "Failed to delete notification subscription"),
    );
  }
}

export interface SlashCommand {
  command: string;
  description: string;
}

export function decodeSlashCommand(raw: unknown): SlashCommand | null {
  if (!isRecord(raw)) return null;

  const command = readString(raw, "command");
  const description = readString(raw, "description");
  if (!command || description === undefined) return null;

  return { command, description };
}

export interface AvailableModelInfo {
  id: string;
  /** Of its connection. Null for a model that the server doesn't offer. */
  prefix: string | null;
  provider: string;
  name: string;
  max_input_tokens?: number | null;
  /** What the provider reports. */
  price?: TokenPrice | null;
  /** carapace's own list price, only if the provider reports none. */
  estimated_price?: TokenPrice | null;
}

export interface PlatformSecretInfo {
  source: "raw" | "env" | "file" | null;
  value: string | null;
  configured: boolean;
}

/** What an admin can change about a model. Null follows the provider. */
export interface PlatformModelSettings {
  max_input_tokens: number | null;
  compaction_threshold_tokens: number | null;
  thinking: boolean | "minimal" | "low" | "medium" | "high" | "xhigh" | null;
  thinking_budget_tokens: number | null;
  vision: boolean | null;
  enabled: boolean;
}

export interface PlatformModelEntryInfo extends PlatformModelSettings {
  id: string;
  name: string;
  /** What the provider said when the model was last listed. Null if it never was. */
  catalog: CatalogModel | null;
  /** carapace's own list price, only if the provider reports none. */
  estimated_price: TokenPrice | null;
  /** The provider listed it once, but doesn't any more. It can't be chosen, but stays where it is in use. */
  gone: boolean;
}

/** The last attempts to read the list of a provider. */
export interface ConnectionSync {
  synced_at: string | null;
  /** When the attempts started to fail, for whatever reason. Null if the last one succeeded. */
  unreachable_since: string | null;
  error: string | null;
}

export interface NewPlatformModel extends Partial<PlatformModelSettings> {
  name: string;
  /** Ends the ID of a variant: a further model on the same provider model. */
  id_suffix?: string | null;
}

export const CONNECTION_TYPES = [
  "litellm", "openai", "anthropic", "google", "google-vertex", "openrouter", "openai-compatible", "chatgpt",
] as const;
/** "other" only comes from migrated catalogs and can't be added. */
export type ConnectionType = (typeof CONNECTION_TYPES)[number] | "other";
export type OpenAIApi = "chat" | "responses";

export interface PlatformConnectionInfo {
  prefix: string;
  type: ConnectionType;
  name: string;
  base_url: string | null;
  api: OpenAIApi | null;
  /** The API behind it, as `provider` of the models that users see. */
  provider: string;
  api_key: PlatformSecretInfo;
  /** While it is off, its provider isn't contacted and none of its models can be used, whatever their own setting is. */
  enabled: boolean;
  /** Null unless users sign in on their own. `connected` has the IDs of those who did. */
  users: { connected: string[]; total: number } | null;
  /** Whether the provider lists its models. New ones can only be picked from that list then. */
  has_catalog: boolean;
  /** Null before the first sync, and for providers without a list. */
  sync: ConnectionSync | null;
  models: PlatformModelEntryInfo[];
}

export interface UserDefaultModelsSettings {
  agent?: string | null;
  sentinel?: string | null;
  title?: string | null;
  compaction?: string | null;
  memory_low?: string | null;
  memory_high?: string | null;
}

export interface BasicAuthSettingsInfo {
  username: string;
  password_set: boolean;
}

export type CredentialBackendSettingsInfo =
  | {
      type: "file";
      path: string;
      expose: string[];
      hide: string[];
    }
  | {
      type: "bitwarden";
      url: string;
      basic_auth?: BasicAuthSettingsInfo | null;
      expose: string[];
      hide: string[];
    };

export interface CredentialsSettingsInfo {
  backends: Record<string, CredentialBackendSettingsInfo>;
}

export interface GitSettingsInfo {
  remote: string;
  branch: string;
  author: string;
  token_set: boolean;
}

/** Null disables that limit. Costs are decimal strings: actual cost and equivalent cost. */
export interface MemoryBudgetSettings {
  cost_usd_per_day: string | null;
  cost_usd_per_month: string | null;
  equivalent_cost_usd_per_day: string | null;
  equivalent_cost_usd_per_month: string | null;
  input_tokens_per_day: number | null;
  input_tokens_per_month: number | null;
}

export interface MemorySettingsInfo {
  auto_mode: boolean;
  budget: MemoryBudgetSettings;
  /** Memory tokens in the agent's system prompt; null uses the platform default, 0 turns it off. */
  prompt_budget_tokens: number | null;
}

export interface UserSettingsInfo {
  agent_name: string;
  agent_icon: string;
  default_models: UserDefaultModelsSettings;
  default_budget: SessionBudgetSettings;
  /** IANA zone; defines memory weeks, months and budget windows. */
  timezone: string;
  memory: MemorySettingsInfo;
  credentials: CredentialsSettingsInfo;
  git: GitSettingsInfo;
}

/** A default model that applies, and whether it is the user's own or the platform's. */
export interface EffectiveDefaultModel {
  model: string;
  own: boolean;
}

export type EffectiveDefaultModels = Record<ModelRole, EffectiveDefaultModel>;

export interface UserSettingsResponseInfo {
  capabilities: {
    file_credential_backend: boolean;
  };
  server_defaults: {
    models: {
      agent: string;
      sentinel: string;
      title: string;
      memory_low: string;
      memory_high: string;
    };
    budget: SessionBudgetSettings;
    memory_prompt_budget_tokens: number;
  };
  effective_default_models: EffectiveDefaultModels;
  available_models: AvailableModelInfo[];
  settings: UserSettingsInfo;
}

export interface UserSettingsPatchInput {
  agent_name?: string | null;
  agent_icon?: string | null;
  default_models?: UserDefaultModelsSettings | null;
  default_budget?: SessionBudgetSettings | null;
  timezone?: string | null;
  memory?: MemorySettingsInfo | null;
  credentials?: unknown;
  git?: Partial<{
    remote: string | null;
    branch: string | null;
    author: string | null;
    token: string | null;
    clear_token: boolean;
  }> | null;
}

export interface PlatformCompactionSettings {
  keep_turns: number;
  verbatim_tool_turns: number;
  tool_output_floor_tokens: number;
}

export interface PlatformDefaultModelsSettings {
  agent: string;
  sentinel: string;
  title: string;
  compaction: string | null;
  memory_low: string | null;
  memory_high: string | null;
}

export interface PlatformDefaultsInfo {
  default_models: PlatformDefaultModelsSettings;
  default_budget: SessionBudgetSettings;
  compaction: PlatformCompactionSettings;
}

export interface PlatformSecretInput {
  source: "raw" | "env" | "file" | null;
  value?: string | null;
}

/** What can change about a connection. A missing `api_key` keeps the stored one. */
export interface PlatformConnectionInput {
  type: ConnectionType;
  name: string;
  base_url: string | null;
  api: OpenAIApi | null;
  api_key?: PlatformSecretInput;
  enabled: boolean;
}

function readBoolean(
  record: Record<string, unknown>,
  key: string,
  fallback = false,
): boolean {
  const value = record[key];
  return typeof value === "boolean" ? value : fallback;
}

function decodeBudget(raw: unknown): SessionBudgetSettings {
  if (!isRecord(raw)) return {};
  const usd = (key: string) => readString(raw, key) ?? (typeof raw[key] === "number" ? String(raw[key]) : undefined);
  return {
    input_tokens: readNumber(raw, "input_tokens") ?? null,
    output_tokens: readNumber(raw, "output_tokens") ?? null,
    cost_usd: usd("cost_usd") ?? null,
    equivalent_cost_usd: usd("equivalent_cost_usd") ?? null,
    tool_calls: readNumber(raw, "tool_calls") ?? null,
    autonomous_tool_calls: readNumber(raw, "autonomous_tool_calls") ?? null,
  };
}

function decodeDefaultModels(raw: unknown): UserDefaultModelsSettings {
  if (!isRecord(raw)) return {};
  return {
    agent: readString(raw, "agent") ?? null,
    sentinel: readString(raw, "sentinel") ?? null,
    title: readString(raw, "title") ?? null,
    compaction: readString(raw, "compaction") ?? null,
    memory_low: readString(raw, "memory_low") ?? null,
    memory_high: readString(raw, "memory_high") ?? null,
  };
}

function decodeCredentialsSettings(raw: unknown): CredentialsSettingsInfo {
  if (!isRecord(raw) || !isRecord(raw.backends)) return { backends: {} };
  const backends: Record<string, CredentialBackendSettingsInfo> = {};
  for (const [name, backend] of Object.entries(raw.backends)) {
    if (!isRecord(backend)) continue;
    const type = readString(backend, "type");
    if (type === "file") {
      backends[name] = {
        type: "file",
        path: readString(backend, "path") ?? "",
        expose: readStringArray(backend, "expose") ?? [],
        hide: readStringArray(backend, "hide") ?? [],
      };
    } else if (type === "bitwarden") {
      const basicAuth = isRecord(backend.basic_auth)
        ? {
            username: readString(backend.basic_auth, "username") ?? "",
            password_set: readBoolean(backend.basic_auth, "password_set"),
          }
        : null;
      backends[name] = {
        type: "bitwarden",
        url: readString(backend, "url") ?? "http://127.0.0.1:8087",
        basic_auth: basicAuth,
        expose: readStringArray(backend, "expose") ?? [],
        hide: readStringArray(backend, "hide") ?? [],
      };
    }
  }
  return { backends };
}

function decodeGitSettings(raw: unknown): GitSettingsInfo {
  const record = isRecord(raw) ? raw : {};
  return {
    remote: readString(record, "remote") ?? "",
    branch: readString(record, "branch") ?? "main",
    author: readString(record, "author") ?? "carapace <carapace@%h>",
    token_set: readBoolean(record, "token_set"),
  };
}

function decodeMemorySettings(raw: unknown): MemorySettingsInfo {
  if (!isRecord(raw) || !isRecord(raw.budget)) throw new Error("Invalid memory settings");
  const budget = raw.budget;
  const cost = (key: string) => readString(budget, key) ?? null;
  const tokens = (key: string) => readNumber(budget, key) ?? null;
  return {
    auto_mode: readBoolean(raw, "auto_mode"),
    budget: {
      cost_usd_per_day: cost("cost_usd_per_day"),
      cost_usd_per_month: cost("cost_usd_per_month"),
      equivalent_cost_usd_per_day: cost("equivalent_cost_usd_per_day"),
      equivalent_cost_usd_per_month: cost("equivalent_cost_usd_per_month"),
      input_tokens_per_day: tokens("input_tokens_per_day"),
      input_tokens_per_month: tokens("input_tokens_per_month"),
    },
    prompt_budget_tokens: readNumber(raw, "prompt_budget_tokens") ?? null,
  };
}

function requireString(record: Record<string, unknown>, key: string): string {
  const value = readString(record, key);
  if (value === undefined) throw new Error(`Invalid settings response: missing ${key}`);
  return value;
}

function requireNumber(record: Record<string, unknown>, key: string): number {
  const value = readNumber(record, key);
  if (value === undefined) throw new Error(`Invalid settings response: missing ${key}`);
  return value;
}

function decodeEffectiveDefaultModels(raw: unknown): EffectiveDefaultModels {
  const decode = (role: ModelRole): EffectiveDefaultModel => {
    const entry = isRecord(raw) ? raw[role] : undefined;
    if (!isRecord(entry)) throw new Error(`Invalid settings response: missing default model of ${role}`);
    return { model: requireString(entry, "model"), own: readBoolean(entry, "own") };
  };
  return {
    agent: decode("agent"),
    sentinel: decode("sentinel"),
    title: decode("title"),
    compaction: decode("compaction"),
    memory_low: decode("memory_low"),
    memory_high: decode("memory_high"),
  };
}

function decodeUserSettingsResponse(raw: unknown): UserSettingsResponseInfo {
  if (!isRecord(raw)) throw new Error("Invalid settings response");
  const capabilities = isRecord(raw.capabilities) ? raw.capabilities : {};
  const serverDefaults = isRecord(raw.server_defaults)
    ? raw.server_defaults
    : {};
  const serverModels = isRecord(serverDefaults.models)
    ? serverDefaults.models
    : {};
  const settings = isRecord(raw.settings) ? raw.settings : {};
  return {
    capabilities: {
      file_credential_backend: readBoolean(
        capabilities,
        "file_credential_backend",
      ),
    },
    server_defaults: {
      models: {
        agent: readString(serverModels, "agent") ?? "",
        sentinel: readString(serverModels, "sentinel") ?? "",
        title: readString(serverModels, "title") ?? "",
        memory_low: readString(serverModels, "memory_low") ?? "",
        memory_high: readString(serverModels, "memory_high") ?? "",
      },
      budget: decodeBudget(serverDefaults.budget),
      memory_prompt_budget_tokens: requireNumber(serverDefaults, "memory_prompt_budget_tokens"),
    },
    effective_default_models: decodeEffectiveDefaultModels(raw.effective_default_models),
    available_models: decodeAvailableModels(raw.available_models),
    settings: {
      agent_name: readString(settings, "agent_name") ?? "",
      agent_icon: readString(settings, "agent_icon") ?? "",
      default_models: decodeDefaultModels(settings.default_models),
      default_budget: decodeBudget(settings.default_budget),
      timezone: requireString(settings, "timezone"),
      memory: decodeMemorySettings(settings.memory),
      credentials: decodeCredentialsSettings(settings.credentials),
      git: decodeGitSettings(settings.git),
    },
  };
}

function decodePlatformSecret(raw: unknown): PlatformSecretInfo {
  const record = isRecord(raw) ? raw : {};
  const rawSource = readString(record, "source");
  const source =
    rawSource === "raw" || rawSource === "env" || rawSource === "file"
      ? rawSource
      : null;
  return {
    source,
    value: readString(record, "value") ?? null,
    configured: readBoolean(record, "configured"),
  };
}

function optionalBoolean(value: unknown): boolean | null {
  return typeof value === "boolean" ? value : null;
}

function decodeTokenPrice(raw: unknown): TokenPrice | null {
  if (raw == null) return null;
  if (!isRecord(raw)) throw new Error("Invalid price in a provider's catalog");
  return { input: requireString(raw, "input"), output: readString(raw, "output") ?? null };
}

function decodeCatalogModel(raw: unknown): CatalogModel {
  if (!isRecord(raw)) throw new Error("Invalid model in a provider's catalog");
  return {
    name: requireString(raw, "name"),
    kind: MODEL_KINDS.find((kind) => kind === raw.kind) ?? null,
    context_window: readNumber(raw, "context_window") ?? null,
    vision: optionalBoolean(raw.vision),
    tools: optionalBoolean(raw.tools),
    thinking: optionalBoolean(raw.thinking),
    thinking_optional: optionalBoolean(raw.thinking_optional),
    thinking_efforts: readStringArray(raw, "thinking_efforts") ?? null,
    price: decodeTokenPrice(raw.price),
  };
}

function decodeOfferedModel(raw: unknown): OfferedModel {
  const model = decodeCatalogModel(raw);
  return { ...model, estimated_price: decodeTokenPrice((raw as Record<string, unknown>).estimated_price) };
}

function decodePlatformModelEntry(raw: unknown): PlatformModelEntryInfo {
  if (!isRecord(raw)) throw new Error("Invalid model in the platform catalog");
  const rawThinking = raw.thinking;
  const thinking =
    typeof rawThinking === "boolean" ||
    rawThinking === "minimal" ||
    rawThinking === "low" ||
    rawThinking === "medium" ||
    rawThinking === "high" ||
    rawThinking === "xhigh"
      ? rawThinking
      : null;
  return {
    id: requireString(raw, "id"),
    name: requireString(raw, "name"),
    max_input_tokens: readNumber(raw, "max_input_tokens") ?? null,
    compaction_threshold_tokens: readNumber(raw, "compaction_threshold_tokens") ?? null,
    thinking,
    thinking_budget_tokens: readNumber(raw, "thinking_budget_tokens") ?? null,
    vision: optionalBoolean(raw.vision),
    enabled: readBoolean(raw, "enabled", true),
    catalog: raw.catalog == null ? null : decodeCatalogModel(raw.catalog),
    estimated_price: decodeTokenPrice(raw.estimated_price),
    gone: readBoolean(raw, "gone"),
  };
}

function decodeSubscriptionUsers(raw: unknown): PlatformConnectionInfo["users"] {
  const connected = isRecord(raw) ? readStringArray(raw, "connected") : undefined;
  if (!isRecord(raw) || !connected) throw new Error("Invalid users of a connection in the platform catalog");
  return { connected, total: requireNumber(raw, "total") };
}

function decodePlatformConnection(raw: unknown): PlatformConnectionInfo {
  if (!isRecord(raw) || !Array.isArray(raw.models)) throw new Error("Invalid connection in the platform catalog");
  const type = raw.type === "other" ? raw.type : CONNECTION_TYPES.find((known) => known === raw.type);
  if (!type) throw new Error(`Unknown connection type ${String(raw.type)}`);
  return {
    prefix: requireString(raw, "prefix"),
    type,
    name: requireString(raw, "name"),
    base_url: readString(raw, "base_url") ?? null,
    api: raw.api === "chat" || raw.api === "responses" ? raw.api : null,
    provider: requireString(raw, "provider"),
    api_key: decodePlatformSecret(raw.api_key),
    enabled: readBoolean(raw, "enabled", true),
    users: raw.users === null ? null : decodeSubscriptionUsers(raw.users),
    has_catalog: readBoolean(raw, "has_catalog"),
    sync: isRecord(raw.sync) ? {
      synced_at: readString(raw.sync, "synced_at") ?? null,
      unreachable_since: readString(raw.sync, "unreachable_since") ?? null,
      error: readString(raw.sync, "error") ?? null,
    } : null,
    models: raw.models.map(decodePlatformModelEntry),
  };
}

function decodePlatformDefaults(raw: unknown): PlatformDefaultsInfo {
  if (!isRecord(raw) || !isRecord(raw.default_models) || !isRecord(raw.compaction)) {
    throw new Error("Invalid platform defaults response");
  }
  const { default_models: models, compaction } = raw;
  return {
    default_models: {
      agent: requireString(models, "agent"),
      sentinel: requireString(models, "sentinel"),
      title: requireString(models, "title"),
      compaction: readString(models, "compaction") ?? null,
      memory_low: readString(models, "memory_low") ?? null,
      memory_high: readString(models, "memory_high") ?? null,
    },
    default_budget: decodeBudget(raw.default_budget),
    compaction: {
      keep_turns: requireNumber(compaction, "keep_turns"),
      verbatim_tool_turns: requireNumber(compaction, "verbatim_tool_turns"),
      tool_output_floor_tokens: requireNumber(compaction, "tool_output_floor_tokens"),
    },
  };
}

function decodePlatformCatalog(raw: unknown): PlatformConnectionInfo[] {
  if (!isRecord(raw) || !Array.isArray(raw.connections)) throw new Error("Invalid platform catalog response");
  return raw.connections.map(decodePlatformConnection);
}

export function decodeAvailableModel(raw: unknown): AvailableModelInfo | null {
  if (typeof raw === "string") {
    if (!raw) return null;
    const splitIndex = raw.indexOf(":");
    if (splitIndex === -1) {
      return { id: raw, prefix: null, provider: "", name: raw, max_input_tokens: null };
    }

    return {
      id: raw,
      prefix: null,
      provider: raw.slice(0, splitIndex),
      name: raw.slice(splitIndex + 1),
      max_input_tokens: null,
    };
  }

  if (!isRecord(raw)) return null;

  const rawId =
    readString(raw, "id") ??
    (typeof raw.id === "number" ? String(raw.id) : undefined);
  if (!rawId) return null;

  return {
    id: rawId,
    prefix: readString(raw, "prefix") ?? null,
    provider: readString(raw, "provider") ?? "",
    name: readString(raw, "name") ?? "",
    max_input_tokens: readNumber(raw, "max_input_tokens") ?? null,
    price: decodeTokenPrice(raw.price),
    estimated_price: decodeTokenPrice(raw.estimated_price),
  };
}

function decodeAvailableModels(raw: unknown): AvailableModelInfo[] {
  if (!Array.isArray(raw)) return [];
  return raw
    .map((item) => decodeAvailableModel(item))
    .filter((item): item is AvailableModelInfo => item !== null);
}

export async function fetchModels(
  server: string,
  token: string,
): Promise<AvailableModelInfo[]> {
  const res = await fetch(`${server}/api/models`, { headers: headers(token) });
  if (!res.ok) return [];
  const raw: unknown = await res.json();
  return decodeAvailableModels(raw);
}

export async function getUserSettings(
  server: string,
  token: string,
): Promise<UserSettingsResponseInfo> {
  const res = await fetch(`${server}/api/user/settings`, {
    headers: headers(token),
  });
  if (!res.ok)
    throw new Error(
      await readErrorMessage(res, "Failed to load user settings"),
    );
  return decodeUserSettingsResponse(await res.json());
}

export async function updateUserSettings(
  server: string,
  token: string,
  body: UserSettingsPatchInput,
): Promise<UserSettingsResponseInfo> {
  const res = await fetch(`${server}/api/user/settings`, {
    method: "PATCH",
    headers: headers(token),
    body: JSON.stringify(body),
  });
  if (!res.ok)
    throw new Error(
      await readErrorMessage(res, "Failed to update user settings"),
    );
  return decodeUserSettingsResponse(await res.json());
}

export interface CodexStatusInfo {
  connected: boolean;
  email: string | null;
  updated_at: string | null;
  /** IDs of the models that need a connected subscription, also of those that are no longer offered. */
  models: string[];
}

export async function getCodexStatus(
  server: string,
  token: string,
): Promise<CodexStatusInfo> {
  const res = await fetch(`${server}/api/user/codex`, {
    headers: headers(token),
  });
  if (!res.ok)
    throw new Error(
      await readErrorMessage(res, "Failed to load ChatGPT subscription status"),
    );
  return (await res.json()) as CodexStatusInfo;
}

export async function startCodexLogin(
  server: string,
  token: string,
): Promise<string> {
  const res = await fetch(`${server}/api/user/codex/login`, {
    method: "POST",
    headers: headers(token),
  });
  if (!res.ok)
    throw new Error(
      await readErrorMessage(res, "Failed to start ChatGPT login"),
    );
  const body = (await res.json()) as { authorize_url: string };
  return body.authorize_url;
}

export async function completeCodexLogin(
  server: string,
  token: string,
  redirectUrl: string,
): Promise<CodexStatusInfo> {
  const res = await fetch(`${server}/api/user/codex/login/complete`, {
    method: "POST",
    headers: headers(token),
    body: JSON.stringify({ redirect_url: redirectUrl }),
  });
  if (!res.ok)
    throw new Error(
      await readErrorMessage(res, "Failed to complete ChatGPT login"),
    );
  return (await res.json()) as CodexStatusInfo;
}

export async function disconnectCodex(
  server: string,
  token: string,
): Promise<void> {
  const res = await fetch(`${server}/api/user/codex`, {
    method: "DELETE",
    headers: headers(token),
  });
  if (!res.ok)
    throw new Error(
      await readErrorMessage(res, "Failed to disconnect ChatGPT subscription"),
    );
}

export async function getPlatformDefaults(server: string, token: string): Promise<PlatformDefaultsInfo> {
  const res = await fetch(`${server}/api/admin/platform/defaults`, { headers: headers(token) });
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to load platform defaults"));
  return decodePlatformDefaults(await res.json());
}

export async function updatePlatformDefaults(
  server: string,
  token: string,
  defaults: PlatformDefaultsInfo,
): Promise<PlatformDefaultsInfo> {
  const res = await fetch(`${server}/api/admin/platform/defaults`, {
    method: "PUT",
    headers: headers(token),
    body: JSON.stringify(defaults),
  });
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to update platform defaults"));
  return decodePlatformDefaults(await res.json());
}

async function platformRequest(
  server: string,
  token: string,
  path: string,
  fallbackError: string,
  init: { method?: string; body?: unknown } = {},
): Promise<unknown> {
  const res = await fetch(`${server}/api/admin/platform/${path}`, {
    method: init.method ?? "GET",
    headers: headers(token),
    ...(init.body === undefined ? {} : { body: JSON.stringify(init.body) }),
  });
  if (!res.ok) throw new Error(await readErrorMessage(res, fallbackError));
  return res.json();
}

async function platformCatalogRequest(...request: Parameters<typeof platformRequest>): Promise<PlatformConnectionInfo[]> {
  return decodePlatformCatalog(await platformRequest(...request));
}

/** The connections, each with its models. Every change below returns the new catalog. */
export function getPlatformCatalog(server: string, token: string): Promise<PlatformConnectionInfo[]> {
  return platformCatalogRequest(server, token, "models", "Failed to load the model catalog");
}

/** *id* as part of a path. Slashes stay as they are: some ingresses reject or decode an encoded one. */
function idPath(id: string): string {
  return id.split("/").map(encodeURIComponent).join("/");
}

/** The models that the provider of a connection offers right now. */
export async function getConnectionCatalog(server: string, token: string, prefix: string): Promise<OfferedModel[]> {
  const res = await fetch(`${server}/api/admin/platform/connections/${idPath(prefix)}/catalog`, { headers: headers(token) });
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to load the provider's models"));
  const raw: unknown = await res.json();
  if (!isRecord(raw) || !Array.isArray(raw.models)) throw new Error("Invalid catalog response");
  return raw.models.map(decodeOfferedModel);
}

/** Adds all *models* or none of them. */
export function addPlatformModels(
  server: string,
  token: string,
  connection: string,
  models: NewPlatformModel[],
): Promise<PlatformConnectionInfo[]> {
  const init = { method: "POST", body: { connection, models } };
  return platformCatalogRequest(server, token, "models", "Failed to add the model", init);
}

export function updatePlatformModel(
  server: string,
  token: string,
  id: string,
  settings: PlatformModelSettings,
): Promise<PlatformConnectionInfo[]> {
  const path = `models/${idPath(id)}`;
  return platformCatalogRequest(server, token, path, "Failed to update the model", { method: "PUT", body: settings });
}

export function removePlatformModel(server: string, token: string, id: string): Promise<PlatformConnectionInfo[]> {
  const path = `models/${idPath(id)}`;
  return platformCatalogRequest(server, token, path, "Failed to remove the model", { method: "DELETE" });
}

/** *offered* is what the provider listed when the server checked the connection. Null if there was nothing to check. */
export async function addPlatformConnection(
  server: string,
  token: string,
  connection: PlatformConnectionInput & { prefix: string },
): Promise<{ connections: PlatformConnectionInfo[]; offered: OfferedModel[] | null }> {
  const init = { method: "POST", body: connection };
  const raw = await platformRequest(server, token, "connections", "Failed to add the connection", init);
  const connections = decodePlatformCatalog(raw);
  if (!isRecord(raw) || (raw.offered !== null && !Array.isArray(raw.offered))) throw new Error("Invalid response to a new connection");
  return { connections, offered: raw.offered && raw.offered.map(decodeOfferedModel) };
}

export function updatePlatformConnection(
  server: string,
  token: string,
  prefix: string,
  connection: PlatformConnectionInput,
): Promise<PlatformConnectionInfo[]> {
  const path = `connections/${idPath(prefix)}`;
  return platformCatalogRequest(server, token, path, "Failed to update the connection", { method: "PUT", body: connection });
}

/** Reads the provider's list anew. If that fails, the reason is in the connection's `sync`. */
export function syncPlatformConnection(server: string, token: string, prefix: string): Promise<PlatformConnectionInfo[]> {
  return platformCatalogRequest(server, token, `connections/${idPath(prefix)}/sync`, "Failed to sync the connection", { method: "POST" });
}

export function removePlatformConnection(server: string, token: string, prefix: string): Promise<PlatformConnectionInfo[]> {
  const path = `connections/${idPath(prefix)}`;
  return platformCatalogRequest(server, token, path, "Failed to remove the connection", { method: "DELETE" });
}

export async function listAutomations(
  server: string,
  token: string,
): Promise<AutomationsFile> {
  const res = await fetch(`${server}/api/automations`, {
    headers: headers(token),
  });
  if (!res.ok) throw new Error(`Failed to list automations: ${res.status}`);
  return res.json();
}

export async function createAutomation(
  server: string,
  token: string,
  body: AutomationDefinition,
): Promise<Automation> {
  const res = await fetch(`${server}/api/automations`, {
    method: "POST",
    headers: headers(token),
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`Failed to create automation: ${res.status}`);
  return res.json();
}

export async function updateAutomation(
  server: string,
  token: string,
  automationId: string,
  body: AutomationDefinition,
): Promise<Automation> {
  const res = await fetch(`${server}/api/automations/${encodeURIComponent(automationId)}`, {
    method: "PUT",
    headers: headers(token),
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`Failed to update automation: ${res.status}`);
  return res.json();
}

/** One page of an automation's runs, newest first. */
export async function listAutomationRuns(
  server: string,
  token: string,
  automationId: string,
  options: { limit: number; cursor?: string | null },
): Promise<AutomationRunPage> {
  const params = new URLSearchParams({ limit: String(options.limit) });
  if (options.cursor) params.set("cursor", options.cursor);
  const res = await fetch(`${server}/api/automations/${encodeURIComponent(automationId)}/runs?${params.toString()}`, {
    headers: headers(token),
  });
  if (!res.ok) throw new Error(`Failed to list automation runs: ${res.status}`);
  return res.json();
}

export async function deleteAutomation(
  server: string,
  token: string,
  automationId: string,
): Promise<void> {
  const res = await fetch(`${server}/api/automations/${encodeURIComponent(automationId)}`, {
    method: "DELETE",
    headers: headers(token),
  });
  if (!res.ok) throw new Error(`Failed to delete automation: ${res.status}`);
}

export async function runAutomation(
  server: string,
  token: string,
  automationId: string,
  data?: string,
): Promise<AutomationRunResult> {
  const res = await fetch(
    `${server}/api/automations/${encodeURIComponent(automationId)}/run`,
    {
      method: "POST",
      headers: headers(token),
      // The web UI only runs automations by hand; a run without trigger_kind counts as an API call.
      body: JSON.stringify({ trigger_kind: "manual", data: data ?? null }),
    },
  );
  if (!res.ok) throw new Error(`Failed to run automation: ${res.status}`);
  return res.json();
}

export function wsUrl(
  server: string,
  sessionId: string,
  _session: string,
  clientId?: string,
  observe = false,
): string {
  void _session;
  const base = server.replace("http://", "ws://").replace("https://", "wss://");
  const params = new URLSearchParams();
  if (clientId) {
    params.set("client_id", clientId);
  }
  if (observe) {
    params.set("observe", "true");
  }
  const query = params.toString();
  return `${base}/api/chat/${sessionId}${query ? `?${query}` : ""}`;
}

export function sessionEventsUrl(server: string): string {
  const base = server.replace("http://", "ws://").replace("https://", "wss://");
  return `${base}/api/sessions/events`;
}

export interface KnowledgeEntry {
  name: string;
  type: "file" | "dir";
  size: number | null;
  /** Working-tree mtime, ISO 8601. Files only; fallback when `commit` is null. */
  modified: string | null;
  /** Newest commit touching this entry; null for uncommitted paths. */
  commit: { hash: string; short: string; subject: string; committed_at: string } | null;
  /** Recognized directory convention. */
  kind: "session" | "skill" | "artifact" | null;
  /** Human label, such as a session or artifact title. */
  label: string | null;
  session_id: string | null;
  shared: boolean;
}

export type SkillBuildState = "building" | "succeeded" | "failed" | "unavailable";

export interface SkillCommandNeeds {
  domains: string[];
  /** Credential slot (its environment variable) to the bound vault path; null while unbound. */
  credentials: Record<string, string | null>;
  tunnels: string[];
  /** OAuth slot to the vault path of its entry; null while unbound. */
  oauth: Record<string, string | null>;
}

/** How the skill is built at HEAD; uncommitted edits are not built. */
export interface KnowledgeSkillBuild {
  state: SkillBuildState;
  key: string;
  commands: Record<string, { description: string; needs: SkillCommandNeeds }>;
  /** Why it failed or is unavailable: the end of the build log. */
  log_tail: string;
  /** The catalog line from the manifest; null while building or when the manifest does not evaluate. */
  description: string | null;
  /** mkSkill's icon: one emoji or `lucide:<name>` (SkillIcon); null without one. */
  icon: string | null;
  /** Whether skills/flake.nix adjusts the skill with an override. */
  overridden: boolean;
}

export interface ArtifactSession {
  session_id: string;
  title: string | null;
}

export interface KnowledgeArtifact {
  slug: string;
  title: string;
  created_in: ArtifactSession | null;
  updated_in: ArtifactSession | null;
}

export interface KnowledgeDirListing {
  type: "dir";
  /** Recognized directory convention, e.g. a skill dir. */
  kind: "skill" | "artifact" | null;
  /** For a skill's directory: the skill's name in skills/flake.nix, which names its page. */
  skill: string | null;
  /** The directory's README, inlined by the server. */
  doc_name: string | null;
  doc: string | null;
  artifact: KnowledgeArtifact | null;
  /** On the root and skills/: why the repo has no skills, with the fix. */
  skills_error: string | null;
  path: string;
  entries: KnowledgeEntry[];
}

export interface KnowledgeFileInfo {
  type: "file";
  path: string;
  name: string;
  size: number;
  mime: string;
  /** Inlined by the server for text files under its size cap; null for binaries. */
  content: string | null;
  artifact: KnowledgeArtifact | null;
}

export type KnowledgeBrowseResult = KnowledgeDirListing | KnowledgeFileInfo;

function knowledgeBrowsePath(path: string): string {
  const clean = path.replace(/^\/+/, "").replace(/\/+$/, "");
  if (!clean) return "/api/knowledge/browse";
  return `/api/knowledge/browse/${clean.split("/").map(encodeURIComponent).join("/")}`;
}

export async function browseKnowledge(
  server: string,
  path: string,
): Promise<KnowledgeBrowseResult> {
  const res = await fetch(`${server}${knowledgeBrowsePath(path)}`);
  if (!res.ok) {
    throw new Error(await readErrorMessage(res, "Failed to browse knowledge"));
  }
  return (await res.json()) as KnowledgeBrowseResult;
}

/** Build a skill whose build failed again; answers its build, now building. */
export async function retrySkillBuild(server: string, skill: string): Promise<KnowledgeSkillBuild> {
  const res = await fetch(`${server}/api/knowledge/skills/${encodeURIComponent(skill)}/build/retry`, { method: "POST" });
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to retry the build"));
  return (await res.json()) as KnowledgeSkillBuild;
}

export type SkillUpdateState = "current" | "available" | "outdated" | "failed";

export interface KnowledgeSkillUpdate {
  state: SkillUpdateState;
  available_rev: string | null;
  available_at: string | null;
  /** How to fix an outdated skill, or why the check failed for it. */
  detail: string;
}

/** Where a browser shows a skill's source, as the server derives it from the lock. */
export interface KnowledgeSkillOriginLink {
  url: string;
  /** host/owner/repo */
  label: string;
  dir: string | null;
  /** The branch or tag the flake reference names; null for the default branch. */
  ref: string | null;
}

/** The repository a skill comes from, whatever ref or subdirectory: the skill list groups by it. */
export interface KnowledgeSkillRepo {
  /** host/owner/repo where a browser URL is known, else the flake reference without ref, rev and dir. */
  label: string;
  /** The repository's root page; null without a known browser URL. */
  url: string | null;
}

/** A skill skills/flake.nix lists at HEAD: where it comes from, and the last update check's verdict. */
export interface KnowledgeSkillSource {
  name: string;
  /** The skill's directory in the repo; null for a skill from another flake. */
  path: string | null;
  origin: string;
  /** Null for a local skill and for sources without a known browser URL. */
  origin_link: KnowledgeSkillOriginLink | null;
  /** Null for a local skill. */
  source: KnowledgeSkillRepo | null;
  locked_rev: string | null;
  locked_at: string | null;
  /** Null until a check covered it. */
  update: KnowledgeSkillUpdate | null;
  /** Whether skills/flake.nix adjusts the skill with an override, as its last build says. */
  overridden: boolean;
  /** The catalog line its last readable build read; null before one and for a skill that is off. */
  description: string | null;
  /** mkSkill's icon from the same build: one emoji or `lucide:<name>` (SkillIcon). */
  icon: string | null;
}

export interface KnowledgeSkillSources {
  skills: KnowledgeSkillSource[];
  checked_at: string | null;
  checking: boolean;
  /** Why the last check could not run at all. */
  check_error: string | null;
  config_error: string | null;
  /** Why the repo has no skills (skills/flake.nix or its lock unusable), with the fix. */
  skills_error: string | null;
}

/** Everything about one skill skills/flake.nix lists at HEAD, for its page. */
export interface KnowledgeSkillDetail {
  name: string;
  origin: string;
  origin_link: KnowledgeSkillOriginLink | null;
  locked_rev: string | null;
  locked_at: string | null;
  update: KnowledgeSkillUpdate | null;
  /** A `path:` input of skills/flake.nix: it cannot be uninstalled from here. */
  local: boolean;
  /** The skill's directory in the repo: a local skill's own, or skills/<name>/ with an override's files. */
  path: string | null;
  build: KnowledgeSkillBuild;
  /** What the build read; null and empty while building or after a build that failed before reading it. */
  skill_md: string | null;
  skill_files: string[];
}

/** One skill by name; looking starts its build if it has none yet. Unlisted names fail with the server's 404. */
export async function fetchSkill(server: string, name: string): Promise<KnowledgeSkillDetail> {
  const res = await fetch(`${server}/api/knowledge/skills/${encodeURIComponent(name)}`);
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to load the skill"));
  return (await res.json()) as KnowledgeSkillDetail;
}

export async function fetchSkillSources(server: string): Promise<KnowledgeSkillSources> {
  const res = await fetch(`${server}/api/knowledge/skills`);
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to load the skills"));
  return (await res.json()) as KnowledgeSkillSources;
}

/** Start an update check; poll fetchSkillSources until `checking` is false. */
export async function checkSkillUpdates(server: string): Promise<KnowledgeSkillSources> {
  const res = await fetch(`${server}/api/knowledge/skills/updates/check`, { method: "POST" });
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to start the update check"));
  return (await res.json()) as KnowledgeSkillSources;
}

export type SkillConfigValue = string | number | boolean;

export interface KnowledgeSkillSetting {
  name: string;
  type: "str" | "int" | "bool";
  description: string;
  default: SkillConfigValue | null;
  /** From skills/config.json; null when it sets none. */
  value: SkillConfigValue | null;
  /** Neither a value nor a default: the skill fails to evaluate until one is set. */
  missing: boolean;
}

export type CredentialSlotType = "secret" | "oauth";

export interface KnowledgeSkillCredential {
  name: string;
  type: CredentialSlotType;
  description: string;
  /** The vault path config.json binds it to; null while unbound, which refuses the commands that need it. */
  binding: string | null;
}

export interface KnowledgeSkillConfig {
  name: string;
  enabled: boolean;
  state: "building" | "succeeded" | "failed" | "unavailable";
  /** Why the skill failed to evaluate or build; empty otherwise. */
  detail: string;
  /** Null until the skill's declarations are known. */
  settings: KnowledgeSkillSetting[] | null;
  credentials: KnowledgeSkillCredential[] | null;
  stale_settings: string[];
  stale_credentials: string[];
}

export interface KnowledgeSkillsConfig {
  /** The Git id of skills/config.json at HEAD; a change names it so nothing newer is overwritten. */
  base: string;
  skills: KnowledgeSkillConfig[];
}

export interface SkillConfigChange {
  base: string;
  enable: boolean;
  /** null resets a setting to its default. */
  settings: Record<string, SkillConfigValue | null>;
  /** null unbinds a credential slot. */
  credentials: Record<string, string | null>;
}

export type CredentialEntryType = "login" | "secure_note" | "card" | "identity" | "ssh_key";

/** A vault entry as the credential picker shows it: metadata, never values; null where its backend has no such field. */
export interface CredentialEntry {
  vault_path: string;
  name: string;
  description: string;
  backend: string;
  type: CredentialEntryType | null;
  username: string | null;
  host: string | null;
  folder: string | null;
}

/**
 * The user's password-manager entries matching *q*, to bind a credential slot, logins first. The server answers a query
 * of fewer than 2 characters with no entries, and at most 20 otherwise.
 */
export async function searchCredentials(server: string, q: string, signal?: AbortSignal): Promise<CredentialEntry[]> {
  const params = new URLSearchParams({ q });
  const res = await fetch(`${server}/api/knowledge/credentials?${params}`, { signal });
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to search the password manager"));
  return (await res.json()) as CredentialEntry[];
}

/** The entry *vaultPath* names; null when none of the user's backends has it, or it is hidden. */
export async function fetchCredential(server: string, vaultPath: string): Promise<CredentialEntry | null> {
  const path = vaultPath.split("/").map(encodeURIComponent).join("/");
  const res = await fetch(`${server}/api/knowledge/credentials/${path}`);
  if (res.status === 404) return null;
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to look up the credential"));
  return (await res.json()) as CredentialEntry;
}

export async function fetchSkillsConfig(server: string): Promise<KnowledgeSkillsConfig> {
  const res = await fetch(`${server}/api/knowledge/skills/config`);
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to load the skill settings"));
  return (await res.json()) as KnowledgeSkillsConfig;
}

/** Commit *name*'s entry in skills/config.json; a 409 means config.json changed since it was loaded. */
export async function saveSkillConfig(server: string, name: string, change: SkillConfigChange): Promise<KnowledgeSkillsConfig> {
  const res = await fetch(`${server}/api/knowledge/skills/${encodeURIComponent(name)}/config`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(change),
  });
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to save the skill settings"));
  return (await res.json()) as KnowledgeSkillsConfig;
}

/**
 * Commit and push the updates the last check found for the skills *names* in one commit; they then build like any push.
 * The server answers 409 while another update of the repo runs.
 */
export async function applySkillUpdates(server: string, names: string[]): Promise<KnowledgeSkillSources> {
  const res = await fetch(`${server}/api/knowledge/skills/updates/apply`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ names }),
  });
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to update the skills"));
  return (await res.json()) as KnowledgeSkillSources;
}

/** What a command of a skill to install needs for its settings' defaults: slot names, not bindings. */
export interface SkillCommandNeedsPreview {
  domains: string[];
  credentials: string[];
  oauth: string[];
  tunnels: string[];
}

export interface SkillCommandPreview {
  description: string;
  mcp: boolean;
  /** Null when the needs depend on a setting without a default; depends_on names those. */
  needs: SkillCommandNeedsPreview | null;
  depends_on: string[];
}

/** What a skill to install declares, as its flake says (`passthru.carapace`). */
export interface SkillPreview {
  description: string;
  icon: string | null;
  settings: Record<string, { type: "str" | "int" | "bool"; description: string; default: SkillConfigValue | null }>;
  credentials: Record<string, { type: string; description: string }>;
  commands: Record<string, SkillCommandPreview>;
}

/** An install dry run, to review and then commit by its id. */
export interface SkillInstallPreview {
  id: string;
  name: string;
  skill: SkillPreview;
  skill_md: string | null;
  /** Settings without a default: the skill is installed off until they are set. */
  missing_settings: string[];
}

/** An uninstall dry run: what goes besides the input, to confirm and then commit by its id. */
export interface SkillUninstallPreview {
  id: string;
  name: string;
  /** Whether skills/config.json has an entry for it. */
  config_entry: boolean;
  /** skills/<name>/ with an override's files; null without one. */
  directory: string | null;
}

/** A dry run of listing the flake *ref* as skill *name*; a failed one throws the end of the builder's log. */
export async function previewSkillInstall(server: string, ref: string, name: string): Promise<SkillInstallPreview> {
  const res = await fetch(`${server}/api/knowledge/skills/install/preview`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ref, name }),
  });
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to preview the install"));
  return (await res.json()) as SkillInstallPreview;
}

/** A dry run of removing skill *name*; refused for a local skill. */
export async function previewSkillUninstall(server: string, name: string): Promise<SkillUninstallPreview> {
  const res = await fetch(`${server}/api/knowledge/skills/${encodeURIComponent(name)}/uninstall/preview`, { method: "POST" });
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to preview the uninstall"));
  return (await res.json()) as SkillUninstallPreview;
}

/** Commit what an install or uninstall preview prepared; answers the skill list after it. */
export async function commitSkillPreview(server: string, id: string): Promise<KnowledgeSkillSources> {
  const res = await fetch(`${server}/api/knowledge/skills/previews/${encodeURIComponent(id)}/commit`, { method: "POST" });
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to commit the change"));
  return (await res.json()) as KnowledgeSkillSources;
}

/** A skill a catalog lists, with what installs it. */
export interface CatalogEntry {
  name: string;
  description: string | null;
  icon: string | null;
  /** Why its package does not evaluate; empty when it does. The install preview decides whether that matters. */
  error: string;
  install_ref: string;
  /** The repository it comes from, when that is not the catalog's own. */
  source: string | null;
  /** The attribute skills/flake.nix lists it under; null when it is not installed. */
  installed_as: string | null;
}

export interface SkillCatalog {
  ref: string;
  /** host/owner/repo once read, the reference until then. */
  label: string;
  /** Where a browser shows it, with its directory and a branch or tag it names; null until read. */
  link: KnowledgeSkillOriginLink | null;
  /** Carapace's own catalog: not in skills/catalogs.json, cannot be removed. */
  builtin: boolean;
  checked_at: string | null;
  /** Why it could not be read. */
  error: string | null;
  skills: CatalogEntry[];
}

export interface SkillCatalogs {
  catalogs: SkillCatalog[];
  refreshing: boolean;
  /** What is wrong with skills/catalogs.json. */
  catalogs_error: string | null;
}

/** Every catalog's skills as last read; poll while `refreshing`. */
export async function fetchSkillCatalogs(server: string): Promise<SkillCatalogs> {
  const res = await fetch(`${server}/api/knowledge/skills/catalogs`);
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to load the skill catalogs"));
  return (await res.json()) as SkillCatalogs;
}

/** Read every catalog again. */
export async function refreshSkillCatalogs(server: string): Promise<SkillCatalogs> {
  const res = await fetch(`${server}/api/knowledge/skills/catalogs/refresh`, { method: "POST" });
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to refresh the skill catalogs"));
  return (await res.json()) as SkillCatalogs;
}

/** Add (or remove) a catalog in skills/catalogs.json: one commit as the user. */
export async function changeSkillCatalog(server: string, ref: string, change: "add" | "remove"): Promise<SkillCatalogs> {
  const res =
    change === "add"
      ? await fetch(`${server}/api/knowledge/skills/catalogs`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ref }),
        })
      : await fetch(`${server}/api/knowledge/skills/catalogs?${new URLSearchParams({ ref })}`, { method: "DELETE" });
  if (!res.ok) throw new Error(await readErrorMessage(res, `Failed to ${change} the catalog`));
  return (await res.json()) as SkillCatalogs;
}

/** The artifact's current metadata, or null once it no longer exists (deleted or renamed). */
export async function getArtifact(server: string, slug: string): Promise<KnowledgeArtifact | null> {
  const res = await fetch(`${server}${knowledgeBrowsePath(`artifacts/${slug}`)}`);
  if (res.status === 404) return null;
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to load artifact"));
  return ((await res.json()) as KnowledgeBrowseResult).artifact;
}

export interface SessionArtifact {
  slug: string;
  title: string;
  change: "created" | "updated";
  last_changed: string;
  exists: boolean;
}

/** The artifacts this session created or changed through its own commits, most recently changed first. */
export async function getSessionArtifacts(server: string, sessionId: string): Promise<SessionArtifact[]> {
  const res = await fetch(`${server}/api/sessions/${encodeURIComponent(sessionId)}/artifacts`);
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to load the session artifacts"));
  return (await res.json()) as SessionArtifact[];
}

export function knowledgeRawUrl(
  server: string,
  path: string,
  opts: { download?: boolean } = {},
): string {
  const query = opts.download ? "?raw=1&download=1" : "?raw=1";
  return `${server}${knowledgeBrowsePath(path)}${query}`;
}

export function knowledgeArtifactUrl(server: string, slug: string): string {
  return `${server}/api/artifacts/${encodeURIComponent(slug)}`;
}

export interface ArtifactShareState {
  /** Public path relative to the backend origin, or null while sharing is off. */
  url: string | null;
  shared_at: string | null;
}

export async function getArtifactShare(server: string, slug: string): Promise<ArtifactShareState> {
  const response = await fetch(`${knowledgeArtifactUrl(server, slug)}/share`);
  if (!response.ok) throw new Error(await readErrorMessage(response, "Failed to load artifact sharing"));
  return await response.json() as ArtifactShareState;
}

export async function setArtifactShared(server: string, slug: string, shared: boolean): Promise<ArtifactShareState> {
  const response = await fetch(`${knowledgeArtifactUrl(server, slug)}/share`, { method: shared ? "PUT" : "DELETE" });
  if (!response.ok) throw new Error(await readErrorMessage(response, "Failed to update artifact sharing"));
  return await response.json() as ArtifactShareState;
}

function memoryTaskQuery(filter: MemoryTaskFilter, sort: MemoryTaskSort, cursor: string | null): string {
  const params = new URLSearchParams({ sort });
  for (const status of filter.status ?? []) params.append("status", status);
  for (const kind of filter.kind ?? []) params.append("kind", kind);
  if (filter.period) params.set("period", filter.period);
  if (filter.model) params.set("model", filter.model);
  if (cursor) params.set("cursor", cursor);
  return params.toString();
}

async function postMemory<T>(server: string, path: string, body: unknown, failure: string): Promise<T> {
  const res = await fetch(`${server}/api/memory${path}`, {
    method: "POST",
    headers: headers(""),
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(await readErrorMessage(res, failure));
  return (await res.json()) as T;
}

export async function getMemoryStatus(server: string): Promise<MemoryStatus> {
  const res = await fetch(`${server}/api/memory/status`);
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to load memory status"));
  return (await res.json()) as MemoryStatus;
}

export async function listMemoryTasks(
  server: string,
  filter: MemoryTaskFilter,
  sort: MemoryTaskSort,
  cursor: string | null = null,
): Promise<MemoryTaskListResponse> {
  const res = await fetch(`${server}/api/memory/tasks?${memoryTaskQuery(filter, sort, cursor)}`);
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to list memory tasks"));
  return (await res.json()) as MemoryTaskListResponse;
}

export function estimateMemoryTasks(server: string, body: MemoryTaskRunRequest): Promise<MemoryRunEstimate> {
  return postMemory(server, "/tasks/estimate", body, "Failed to estimate memory tasks");
}

export function runMemoryTasks(server: string, body: MemoryTaskRunRequest): Promise<MemoryTaskCountResponse> {
  return postMemory(server, "/tasks/run", body, "Failed to run memory tasks");
}

export function cancelMemoryTasks(server: string, selection: MemoryTaskSelection): Promise<MemoryTaskCountResponse> {
  return postMemory(server, "/tasks/cancel", selection, "Failed to cancel memory tasks");
}

export function spawnMemoryTasks(server: string, body: MemoryTaskSpawnRequest): Promise<MemoryTaskSpawnResponse> {
  return postMemory(server, "/tasks/spawn", body, "Failed to spawn memory tasks");
}

export function spawnOutdatedMemoryTasks(server: string): Promise<MemoryOutdatedSpawnResponse> {
  return postMemory(server, "/tasks/spawn-outdated", {}, "Failed to spawn tasks for outdated memory");
}

function memorySessionQuery(filter: MemorySessionFilter, cursor: string | null): string {
  const params = new URLSearchParams();
  if (filter.week) params.set("week", filter.week);
  for (const state of filter.state ?? []) params.append("state", state);
  for (const status of filter.task_status ?? []) params.append("task_status", status);
  if (filter.model) params.set("model", filter.model);
  if (filter.origin) params.set("origin", filter.origin);
  if (filter.outdated_reason) params.set("outdated_reason", filter.outdated_reason);
  if (cursor) params.set("cursor", cursor);
  return params.toString();
}

export async function listMemorySessions(
  server: string,
  filter: MemorySessionFilter,
  cursor: string | null = null,
): Promise<MemorySessionListResponse> {
  const res = await fetch(`${server}/api/memory/sessions?${memorySessionQuery(filter, cursor)}`);
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to list memory sessions"));
  return (await res.json()) as MemorySessionListResponse;
}

/** Null when the session is not eligible for memory (private, excluded automation, or unknown). */
export async function getMemorySession(server: string, sessionId: string): Promise<MemorySessionDetail | null> {
  const res = await fetch(`${server}/api/memory/sessions/${encodeURIComponent(sessionId)}`);
  if (res.status === 404) return null;
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to load session memory"));
  return (await res.json()) as MemorySessionDetail;
}

export async function getMemoryPeriods(server: string): Promise<MemoryPeriodTree> {
  const res = await fetch(`${server}/api/memory/periods`);
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to load memory periods"));
  return (await res.json()) as MemoryPeriodTree;
}

/** Null when the key is invalid or the period has no sessions. */
export async function getMemoryPeriod(server: string, level: MemoryDigestLevel, key: string): Promise<MemoryPeriodDetail | null> {
  const res = await fetch(`${server}/api/memory/periods/${level}/${encodeURIComponent(key)}`);
  if (res.status === 404) return null;
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to load memory period"));
  return (await res.json()) as MemoryPeriodDetail;
}

export async function listMemoryFacts(server: string, filter: MemoryFactFilter): Promise<MemoryFactListResponse> {
  const params = new URLSearchParams();
  for (const category of filter.category ?? []) params.append("category", category);
  if (filter.subject) params.set("subject", filter.subject);
  for (const confidence of filter.confidence ?? []) params.append("confidence", confidence);
  for (const durability of filter.durability ?? []) params.append("durability", durability);
  for (const kind of filter.source_kind ?? []) params.append("source_kind", kind);
  if (filter.period) params.set("period", filter.period);
  const res = await fetch(`${server}/api/memory/facts?${params.toString()}`);
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to load memory facts"));
  return (await res.json()) as MemoryFactListResponse;
}

export async function getPromptPreview(server: string, role: PromptRole): Promise<PromptPreview> {
  const res = await fetch(`${server}/api/prompts/preview?role=${role}`);
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to load prompt preview"));
  return (await res.json()) as PromptPreview;
}

export async function getHome(server: string): Promise<HomeData> {
  const res = await fetch(`${server}/api/home`);
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to load the home page"));
  return (await res.json()) as HomeData;
}
