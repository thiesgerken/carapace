"use client";

import { useTranslations } from "next-intl";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Archive, ArrowDownToLine, ArrowUpFromLine, Bot, Clock, ExternalLink, Link2, Link2Off, Loader2, Lock, MessageSquare, PanelRightClose, PanelRightOpen, Pin, Play, RotateCcw, Save, Settings2, Square, Star } from "lucide-react";
import { EmojiText } from "@/components/emoji-text";
import { ChatMemorySection } from "@/components/chat-memory-section";
import { ChatUsageSection, useSessionUsage } from "@/components/chat-usage-section";
import { useMemorySessionDetail } from "@/components/memory-extraction-detail";
import { SandboxGitControls } from "@/components/git-sync";
import { availableRanges, SandboxStatsSection, useSandboxStats } from "@/components/sandbox-stats-section";
import { ModelPicker, withSelectedModelOption } from "@/components/model-picker";
import { SessionBudgetSection, type SessionBudgetField } from "@/components/session-budget-section";
import { InspectorTabs } from "@/components/inspector-tabs";
import { SessionOptionSwitches } from "@/components/session-option-tiles";
import { WaitingIndicator } from "@/components/waiting-indicator";
import { useAppLocale } from "@/components/locale-provider";
import { useAppShell } from "@/components/app-shell-context";
import { useSessionPresence } from "@/hooks/use-session-presence";
import { useNow } from "@/hooks/use-now";
import { useWebSocket, useWebSocketTicket } from "@/hooks/use-websocket";
import {
  answerApproval,
  type AvailableModelInfo,
  cancelTurn,
  commitSessionKnowledge,
  fetchHistory,
  fetchSandbox,
  fetchModels,
  forkSession,
  resetToTurn,
  retryLatestTurn,
  recallQueuedMessage,
  sendQueuedMessageNow,
  sendSessionMessage,
  startSandbox,
  stopSandbox,
  updateSession,
  uploadSandboxFile,
  wipeSandbox,
  wsUrl,
} from "@/lib/api";
import type {
  ApprovalSource,
  ApprovalVerdict,
  Attachment,
  AutomationTriggerKind,
  ChatMessage,
  CompactionAnnotation,
  EscalationDecision,
  HistoryMessage,
  LlmActivity,
  QueuedMessage,
  RecalledMessage,
  SessionAttributesPatch,
  SandboxStatsWindow,
  ServerMessage,
  SessionInfo,
  SessionSandboxSnapshot,
  SessionVisibility,
  SpanUpdate,
  ToolResultInfo,
  TurnUsage,
} from "@/lib/types";
import { isRecord } from "@/lib/decoding";
import { runShorthand, SHORTHANDS } from "@/lib/shorthands";
import { knowledgeBrowseHref } from "@/lib/knowledge-links";
import { artifactReferences } from "@/lib/artifacts";
import { formatRelativeTime } from "@/lib/format-time";
import { type InspectorTab, shownInspectorTab, visibleInspectorTabs } from "@/lib/inspector-tabs";
import { getInspectorOpen, getInspectorTab, getPresenceClientId, saveInspectorOpen, saveInspectorTab } from "@/lib/storage";
import {
  canArchiveSession,
  cn,
  formatBytes,
  sandboxStatusIndicatorClass,
  sandboxStatusKey,
  sessionHasKnowledgeChanges,
} from "@/lib/utils";
import {
  applySpanToToolCall,
  applySpansToToolCalls,
  dropRunningSpans,
  isEscalationCard,
  trackRunningSpan,
  waitingLineState,
  type EscalationCard,
} from "@/lib/tool-call-status";
import {
  appendStreamedArgs,
  completeStreamedCall,
  dropOpenCalls,
  endStreamedCall,
  isOpen,
  keepUnrunCalls,
  markUnrunCalls,
  replaceStreamedCall,
  startStreamedCall,
  streamingCallIndex,
} from "@/lib/live-tool-calls";
import { Message } from "./message";
import { ToolCallGroup, groupRenderItems } from "./tool-call-group";
import { hasSessionArtifacts, SessionArtifactsSection, useSessionArtifacts } from "./session-artifacts-section";
import { ChatInput } from "./chat-input";
import { OwnerBadge } from "./owner-badge";
import { SessionHeader } from "./session-header";
import { SessionMenu } from "./session-menu";

interface ChatViewProps {
  server: string;
  token: string;
  sessionId: string;
  session: SessionInfo | null;
  initialSandbox?: SessionSandboxSnapshot | null;
  onTitleUpdate?: (title: string) => void;
  onBudgetUpdate?: (budget: SessionInfo["budget"]) => void;
  onSessionUpdate?: (session: SessionInfo) => void;
  onSandboxUpdate?: (sandbox: SessionSandboxSnapshot) => void;
  onForkSession?: (session: SessionInfo) => void;
  onOpenAutomationSettings?: (automationId: string) => void;
  onMoveSession?: (sessionId: string, visibility: SessionVisibility) => Promise<SessionInfo>;
  onUpdateSessionAttributes?: (sessionId: string, attributes: SessionAttributesPatch) => Promise<SessionInfo>;
  /** Archiving goes through the shell's undo window, see `AppShell.onSetSessionArchived`. */
  onSetSessionArchived: (sessionId: string, archived: boolean) => Promise<void>;
  onDeleteSession?: () => Promise<void>;
  /** Sent once the session is connected and its history loaded, e.g. typed into the home composer. */
  initialMessage?: string;
  onInitialMessageSent?: () => void;
}

const SANDBOX_STARTUP_TOOL_NAMES = new Set(["read_skill", "read", "write", "str_replace", "exec", "send_file"]);
// Sent as a plain user message: the history already holds the failed turn's tool calls, so the
// agent picks up from there. English on purpose, every model follows it whatever the UI language.
const CONTINUE_PROMPT = "Continue.";

/** *liveUsedBytes* is the running sandbox's newest measurement; the snapshot's is only taken at scale-down. */
function sandboxStorageLabel(
  snapshot: SessionSandboxSnapshot | null,
  t: (key: string, values?: Record<string, string | number | Date>) => string,
  liveUsedBytes: number | null = null,
): string {
  if (!snapshot) return "";
  if (snapshot.status === "missing" && !snapshot.storage_present) return "";
  const details: string[] = [];
  const usedBytes = liveUsedBytes ?? snapshot.last_measured_used_bytes;
  if (typeof usedBytes === "number") {
    details.push(t("sandbox.storage.used", { size: formatBytes(usedBytes) }));
  } else if (!snapshot.storage_present) {
    details.push(t("sandbox.storage.none"));
  }
  if (
    snapshot.runtime === "kubernetes"
    && typeof snapshot.provisioned_bytes === "number"
  ) {
    details.push(t("sandbox.storage.allocated", { size: formatBytes(snapshot.provisioned_bytes) }));
  }
  return details.join(" · ");
}

function sandboxIdentifier(snapshot: SessionSandboxSnapshot | null): string | null {
  const sandboxId = snapshot?.sandbox_id?.trim();
  return sandboxId ? sandboxId : null;
}

/** The sandbox's liveness after the id in the session header, with the inspector's details as tooltip. */
export function SandboxHeaderStatus({
  sandbox,
  t,
}: {
  sandbox: SessionSandboxSnapshot | null;
  t: (key: string, values?: Record<string, string | number | Date>) => string;
}) {
  if (!sandbox || (sandbox.status === "missing" && !sandbox.storage_present)) return null;
  const status = t(`sandbox.status.${sandboxStatusKey(sandbox.status)}`);
  const sandboxId = sandboxIdentifier(sandbox);
  const details = [
    status,
    sandboxStorageLabel(sandbox, t),
    sandboxId ? `${t("sandbox.fields.id")}: ${sandboxId}` : "",
    sandbox.last_error ?? "",
  ].filter(Boolean);
  return (
    <span className="inline-flex shrink-0 items-center gap-1.5" title={details.join("\n")}>
      <span aria-hidden="true">·</span>
      <span className={cn("h-2 w-2 shrink-0 rounded-full", sandboxStatusIndicatorClass(sandbox.status))} />
      {status}
    </span>
  );
}

function thinkingUsageMeta(usage?: TurnUsage | null): {
  reasoningDurationMs?: number;
  reasoningTokens?: number;
} {
  const meta: {
    reasoningDurationMs?: number;
    reasoningTokens?: number;
  } = {};
  if (typeof usage?.reasoning_duration_ms === "number") {
    meta.reasoningDurationMs = usage.reasoning_duration_ms;
  }
  if (typeof usage?.reasoning_tokens === "number") {
    meta.reasoningTokens = usage.reasoning_tokens;
  }
  return meta;
}

function normalizedDecisionMessage(message?: string | null): string | undefined {
  if (message == null) return undefined;
  const trimmed = message.trim();
  return trimmed.length > 0 ? trimmed : undefined;
}

function errorDetail(
  error: unknown,
  t: (key: string, values?: Record<string, string | number | Date>) => string,
): string {
  if (error instanceof Error && error.message.trim().length > 0) {
    return error.message;
  }
  return t("errors.unexpected");
}

function formatArchiveTimestamp(
  iso: string | null | undefined,
  locale: string,
  t: (key: string, values?: Record<string, string | number | Date>) => string,
): string {
  if (!iso) return t("knowledge.notCommittedYet");
  const value = new Date(iso);
  if (Number.isNaN(value.getTime())) return t("knowledge.committed");
  return t("knowledge.savedAt", {
    timestamp: value.toLocaleString(locale, {
      day: "2-digit",
      month: "2-digit",
      year: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    }),
  });
}

function formatSessionTimestamp(
  iso: string | null | undefined,
  locale: string,
  t: (key: string, values?: Record<string, string | number | Date>) => string,
): string {
  if (!iso) return t("unknown");
  const value = new Date(iso);
  if (Number.isNaN(value.getTime())) return t("unknown");
  return value.toLocaleString(locale, {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatUsd(value: number, locale: string): string {
  return new Intl.NumberFormat(locale, {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: value < 0.01 ? 4 : 2,
    maximumFractionDigits: value < 0.01 ? 4 : 2,
  }).format(value);
}

/** Moves the open session out of the foreground or brings it back; reading or writing never moves it by itself. */
function MoveSessionButton({
  session,
  onMove,
}: {
  session: SessionInfo;
  onMove: (sessionId: string, visibility: SessionVisibility) => Promise<SessionInfo>;
}) {
  const t = useTranslations("sidebar.background");
  const [moving, setMoving] = useState(false);
  const inBackground = session.visibility === "background";
  const label = inBackground ? t("bringToForeground") : t("moveToBackground");
  return (
    <button
      type="button"
      disabled={moving}
      onClick={() => {
        setMoving(true);
        void onMove(session.session_id, inBackground ? "foreground" : "background")
          .catch(() => {
            // The button stays as it was; the session did not move.
          })
          .finally(() => setMoving(false));
      }}
      title={label}
      aria-label={label}
      className="inline-flex h-9 items-center gap-2 rounded-lg px-2.5 text-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
    >
      {inBackground ? <ArrowUpFromLine className="h-4 w-4" /> : <ArrowDownToLine className="h-4 w-4" />}
      <span className="hidden sm:inline">{label}</span>
    </button>
  );
}

function formatAutomationTriggerKind(
  triggerKind: AutomationTriggerKind,
  t: (key: string, values?: Record<string, string | number | Date>) => string,
): string {
  if (triggerKind === "api") return t("automationRun.trigger.api");
  if (triggerKind === "cron") return t("automationRun.trigger.cron");
  return t("automationRun.trigger.manual");
}

function formatSessionAutomationData(data?: string | null): { value: string; isJson: boolean } | null {
  if (typeof data !== "string") return null;
  if (data.trim().length === 0) return null;
  try {
    return { value: JSON.stringify(JSON.parse(data), null, 2), isJson: true };
  } catch {
    return { value: data, isJson: false };
  }
}

function knowledgeStatusBadge(
  session: SessionInfo | null,
  hasKnowledgeChanges: boolean,
  t: (key: string, values?: Record<string, string | number | Date>) => string,
): { label: string; className: string; icon: typeof Archive } {
  const isInKnowledgeRepo = Boolean(
    session?.knowledge_last_committed_at || session?.knowledge_last_archive_path,
  );

  if (session?.attributes.private && !isInKnowledgeRepo) {
    return {
      label: t("knowledge.badges.excluded"),
      className: "bg-muted text-muted-foreground",
      icon: Lock,
    };
  }

  if (!isInKnowledgeRepo) {
    return {
      label: t("knowledge.badges.missing"),
      className: "bg-muted text-muted-foreground",
      icon: Archive,
    };
  }

  if (hasKnowledgeChanges) {
    return {
      label: t("knowledge.badges.outdated"),
      className: "bg-warning/10 text-warning",
      icon: RotateCcw,
    };
  }

  return {
    label: t("knowledge.badges.upToDate"),
    className: "bg-success/10 text-success",
    icon: Save,
  };
}

function localizedSessionSourceInfo(
  session: SessionInfo | null,
  t: (key: string, values?: Record<string, string | number | Date>) => string,
): {
  label: string;
  icon: typeof Bot;
} {
  if (!session) {
    return { label: t("source.unknown"), icon: MessageSquare };
  }
  return session.origin === "automation"
    ? { label: t("source.automation"), icon: Bot }
    : { label: t("source.user"), icon: MessageSquare };
}

function optimisticPendingSandbox(
  snapshot: SessionSandboxSnapshot | null,
): SessionSandboxSnapshot {
  return {
    exists: snapshot?.exists ?? false,
    runtime: snapshot?.runtime,
    status: "pending",
    sandbox_id: snapshot?.sandbox_id,
    resource_id: snapshot?.resource_id,
    resource_kind: snapshot?.resource_kind,
    storage_present: snapshot?.storage_present ?? false,
    provisioned_bytes: snapshot?.provisioned_bytes,
    last_measured_used_bytes: snapshot?.last_measured_used_bytes,
    last_measured_at: snapshot?.last_measured_at,
    updated_at: new Date().toISOString(),
    last_error: null,
  };
}

function shouldOptimisticallyShowPendingSandbox(
  tool: string,
  snapshot: SessionSandboxSnapshot | null,
): boolean {
  if (!SANDBOX_STARTUP_TOOL_NAMES.has(tool)) {
    return false;
  }
  return snapshot?.status !== "running" && snapshot?.status !== "pending";
}

function shouldShowStartSandbox(snapshot: SessionSandboxSnapshot | null): boolean {
  if (!snapshot) return true;
  return snapshot.status === "missing"
    || snapshot.status === "scaled_down"
    || snapshot.status === "stopped"
    || snapshot.status === "error";
}

function argsMatch(
  left: Record<string, unknown>,
  right: Record<string, unknown>,
): boolean {
  return JSON.stringify(left) === JSON.stringify(right);
}

function isEscalatedToolCallFor(
  message: ChatMessage,
  request: { tool: string; args: Record<string, unknown> },
): message is ToolCallMessage {
  return (
    message.kind === "tool_call" &&
    message.tool === request.tool &&
    message.approvalVerdict === "escalate" &&
    argsMatch(message.args, request.args)
  );
}

function applyDeniedApprovalToMessages(
  messages: ChatMessage[],
  request: {
    tool: string;
    args: Record<string, unknown>;
  },
  message?: string,
): ChatMessage[] {
  const decisionMessage = normalizedDecisionMessage(message);
  const updated = [...messages];
  for (let index = updated.length - 1; index >= 0; index--) {
    const entry = updated[index];
    if (isEscalatedToolCallFor(entry, request)) {
      updated[index] = {
        ...entry,
        approvalSource: "user",
        approvalVerdict: "deny",
        approvalExplanation: decisionMessage ? entry.approvalExplanation : undefined,
        decisionMessage,
        loading: false,
      };
      break;
    }
  }
  return updated;
}

function applyApprovedApprovalToMessages(
  messages: ChatMessage[],
  request: {
    tool: string;
    args: Record<string, unknown>;
  },
  loading = false,
): ChatMessage[] {
  const updated = [...messages];
  for (let index = updated.length - 1; index >= 0; index--) {
    const entry = updated[index];
    if (isEscalatedToolCallFor(entry, request)) {
      updated[index] = {
        ...entry,
        approvalSource: "user",
        approvalVerdict: "allow",
        approvalExplanation: undefined,
        decisionMessage: undefined,
        loading,
      };
      break;
    }
  }
  return updated;
}

function isUserApprovedReplay(
  tool: string,
  detail: string | undefined,
  approvalSource: ApprovalSource | undefined,
  approvalVerdict: ApprovalVerdict | undefined,
): boolean {
  return (
    approvalSource === "user" &&
    approvalVerdict === "allow" &&
    detail === "[user approved]" &&
    tool === "exec"
  );
}

type ToolCallMessage = Extract<ChatMessage, { kind: "tool_call" }>;
type ToolCallChildMessage = NonNullable<ToolCallMessage["children"]>[number];

function isToolCallLoading(tool: string, approvalVerdict?: ApprovalVerdict): boolean {
  const isGitPush = tool === "git_push";
  if (
    tool === "proxy_domain" ||
    tool === "credential_access" ||
    isGitPush
  ) {
    return false;
  }
  // Nothing reviews a tool call by itself, so one without a decision is running; held back ones carry a deny.
  return approvalVerdict == null || approvalVerdict === "allow";
}

function updateToolCallMessageById(
  messages: ChatMessage[],
  toolId: string,
  updater: (message: ToolCallMessage | ToolCallChildMessage) =>
    | ToolCallMessage
    | ToolCallChildMessage,
): { messages: ChatMessage[]; found: boolean } {
  let found = false;
  const updated = messages.map((entry) => {
    if (entry.kind !== "tool_call") return entry;

    if (entry.toolId === toolId) {
      found = true;
      return updater(entry) as ToolCallMessage;
    }

    if (!entry.children?.length) return entry;

    let childChanged = false;
    const children = entry.children.map((child) => {
      if (child.toolId !== toolId) return child;
      found = true;
      childChanged = true;
      return updater(child) as ToolCallChildMessage;
    });

    return childChanged ? { ...entry, children } : entry;
  });

  return { messages: found ? updated : messages, found };
}

type ToolOutcome = Pick<ToolCallMessage, "result" | "files" | "exitCode" | "streams" | "durationMs" | "skillIcon">;

/** What a tool_result, live or saved, puts on its card. */
function toolOutcome(
  entry: Pick<ToolResultInfo, "files" | "exit_code" | "streams" | "duration_ms" | "skill_icon"> & { result?: string },
): ToolOutcome {
  return {
    result: entry.result ?? "",
    files: entry.files,
    exitCode: entry.exit_code,
    streams: entry.streams,
    durationMs: entry.duration_ms,
    skillIcon: entry.skill_icon,
  };
}

function updateToolResultById(
  messages: ChatMessage[],
  toolId: string,
  outcome: ToolOutcome,
  compaction?: CompactionAnnotation,
): { messages: ChatMessage[]; found: boolean } {
  return updateToolCallMessageById(messages, toolId, (entry) => ({
    ...entry,
    ...outcome,
    loading: false,
    compaction:
      compaction
      ?? (entry as { compaction?: CompactionAnnotation }).compaction,
  }));
}

function normalizeOptionalString(value: unknown): string | undefined {
  return typeof value === "string" ? value : undefined;
}

function normalizeStringList(value: unknown): string[] | undefined {
  if (!Array.isArray(value)) return undefined;
  return value.filter((entry): entry is string => typeof entry === "string");
}

function normalizeToolArgs(args: unknown): Record<string, unknown> {
  return isRecord(args) ? args : {};
}

function findLaterEscalationDecision(
  history: HistoryMessage[],
  fromIndex: number,
  requestId: string,
  roleMatches: (role: string) => boolean,
): EscalationDecision | undefined {
  for (let index = fromIndex + 1; index < history.length; index++) {
    const entry = history[index];
    if (entry.request_id !== requestId || !roleMatches(entry.role)) continue;
    const decision = entry.decision;
    if (decision === "allow" || decision === "deny") return decision;
  }
  return undefined;
}

function isTurnTerminalMessage(message: ChatMessage): boolean {
  // A turn ends at its final assistant answer, never at intermediate narration (partial), so
  // reset/fork/retry stay anchored to real turn boundaries (matching the backend event log).
  return (
    (message.kind === "assistant" && !message.partial)
    || (message.kind === "error" && message.turnTerminal === true)
  );
}

/**
 * The message index of the assistant answer that terminates the turn enclosing `from` (the nearest
 * turn-terminal at or after it), or undefined while that turn is still in progress. Lets any message
 * — a user prompt, an intermediate bubble — drive fork/reset, snapping to its turn boundary.
 */
function enclosingTurnTerminalMessageIndex(
  messages: ChatMessage[],
  from: number,
): number | undefined {
  for (let index = from; index < messages.length; index++) {
    if (isTurnTerminalMessage(messages[index])) return index;
  }
  return undefined;
}

function completedTurnMessageIndices(messages: ChatMessage[]): number[] {
  return messages.flatMap((message, index) => (isTurnTerminalMessage(message) ? [index] : []));
}

/**
 * A user message starts a turn unless it belongs to the open one: the messages of a stacked start
 * share their turn's id. A turn that crashed has no final answer or error, so the next turn is
 * told apart by its id, not by position. Messages from before turn ids always start a turn.
 * Cuts like the server's `transcript.turn_start_indexes`.
 */
function startsTurn(turnId: string | undefined, openTurnId: string | undefined): boolean {
  return !turnId || turnId !== openTurnId;
}

/** Where the latest completed turn starts: its first user message, so Retry resends all of them. */
export function latestCompletedTurnStartMessageIndex(messages: ChatMessage[]): number {
  const latestTerminal = completedTurnMessageIndices(messages).at(-1);
  if (latestTerminal == null) return messages.length;
  let start = messages.length;
  let openTurnId: string | undefined;
  for (const [index, message] of messages.slice(0, latestTerminal).entries()) {
    if (message.kind !== "user") continue;
    if (startsTurn(message.turnId, openTurnId)) start = index;
    openTurnId = message.turnId;
  }
  return start;
}

/** Messages that carry retry/reset/fork: user prompts, assistant answers, and turn-ending errors. */
export function isTurnActionMessage(message: ChatMessage): boolean {
  return message.kind === "user" || message.kind === "assistant" || isTurnTerminalMessage(message);
}

function eventIndexForMessage(message: ChatMessage): number | undefined {
  if (message.kind === "assistant" || message.kind === "error" || message.kind === "user") {
    return typeof message.eventIndex === "number" ? message.eventIndex : undefined;
  }
  return undefined;
}

/** Any persisted message's event, for deep-link anchors (wider than the fork/reset targets above). */
function anchorEventIndex(message: ChatMessage): number | undefined {
  return "eventIndex" in message && typeof message.eventIndex === "number" ? message.eventIndex : undefined;
}

function groupChildToolCalls(messages: ChatMessage[]): ChatMessage[] {
  const parentIndex = new Map<string, number>();
  for (let index = 0; index < messages.length; index++) {
    const message = messages[index];
    if (message.kind === "tool_call" && message.toolId) {
      parentIndex.set(message.toolId, index);
    }
  }

  const childIndices = new Set<number>();
  for (let index = 0; index < messages.length; index++) {
    const message = messages[index];
    if (message.kind !== "tool_call" || !message.parentToolId) continue;

    const parentMessageIndex = parentIndex.get(message.parentToolId);
    if (parentMessageIndex == null) continue;

    const parent = messages[parentMessageIndex];
    if (parent.kind !== "tool_call") continue;

    if (!parent.children) parent.children = [];
    parent.children.push(message);
    childIndices.add(index);
  }

  return childIndices.size > 0
    ? messages.filter((_, index) => !childIndices.has(index))
    : messages;
}

function foldNodeOf(message: ChatMessage): string | undefined {
  if (
    message.kind === "user"
    || message.kind === "assistant"
    || message.kind === "tool_call"
    || message.kind === "error"
  ) {
    return message.compaction?.folded_into;
  }
  return undefined;
}

function foldAnnotationOf(message: ChatMessage): CompactionAnnotation | undefined {
  if (
    message.kind === "user"
    || message.kind === "assistant"
    || message.kind === "tool_call"
    || message.kind === "error"
  ) {
    return message.compaction;
  }
  return undefined;
}

/**
 * Wrap each run of folded messages (same node) in a rail group. Originals stay inline and
 * expanded — the rail just marks the span and exposes the model-facing summary on demand.
 */
function groupFoldedMessages(messages: ChatMessage[]): ChatMessage[] {
  const out: ChatMessage[] = [];
  let i = 0;
  while (i < messages.length) {
    const node = foldNodeOf(messages[i]);
    if (!node) {
      out.push(messages[i]);
      i++;
      continue;
    }
    const children: ChatMessage[] = [];
    let annotation: CompactionAnnotation | undefined;
    while (i < messages.length && foldNodeOf(messages[i]) === node) {
      annotation = annotation ?? foldAnnotationOf(messages[i]);
      children.push(messages[i]);
      i++;
    }
    out.push({
      kind: "compaction_summary",
      nodeId: node,
      foldedCount: children.length,
      turnCount: new Set(children.flatMap((c) => (c.kind === "user" ? [c.turnIndex] : []))).size || 1,
      summary: annotation?.summary,
      origTokens: annotation?.orig_tokens,
      summaryTokens: annotation?.summary_tokens,
      children,
    });
  }
  return out;
}

export function projectHistoryToMessages(history: HistoryMessage[]): ChatMessage[] {
  const messages: ChatMessage[] = [];
  const pendingToolCallIndices = new Map<string, number[]>();
  let turn = 0;
  let openTurnId: string | undefined;
  let turnStartTs: string | undefined;
  let turnToolCount = 0;

  for (let index = 0; index < history.length; index++) {
    const entry = history[index];

    if (entry.role === "user") {
      if (startsTurn(entry.turn_id, openTurnId)) {
        turn++;
        turnStartTs = entry.timestamp;
        turnToolCount = 0;
      }
      openTurnId = entry.turn_id;
      messages.push({
        kind: "user",
        content: entry.content,
        attachments: entry.attachments,
        trigger: entry.trigger,
        compaction: entry.compaction,
        timestamp: entry.timestamp,
        turnIndex: turn,
        turnId: entry.turn_id,
        eventIndex: typeof entry.event_index === "number" ? entry.event_index : undefined,
      });
      continue;
    }

    if (entry.role === "tool_call") turnToolCount++;

    if (entry.role === "tool_call") {
      const tool = entry.tool ?? "";
      const args = normalizeToolArgs(entry.args);
      const loading = isToolCallLoading(tool, entry.approval_verdict);

      // The server usually overwrites the escalated event in place with the approved one, so
      // there may be no escalated message to patch; then render this event as the tool call.
      if (
        isUserApprovedReplay(
          tool,
          entry.detail,
          entry.approval_source,
          entry.approval_verdict,
        )
        && messages.some((message) => isEscalatedToolCallFor(message, { tool, args }))
      ) {
        const patched = applyApprovedApprovalToMessages(
          messages,
          { tool, args },
          loading,
        );
        messages.length = 0;
        messages.push(...patched);
        continue;
      }

      messages.push({
        kind: "tool_call",
        tool,
        args,
        detail: entry.detail ?? "",
        approvalSource: entry.approval_source,
        approvalVerdict: entry.approval_verdict,
        approvalExplanation: entry.approval_explanation,
        approvalComment: entry.approval_comment,
        loading,
        toolId: normalizeOptionalString(entry.tool_id),
        parentToolId: normalizeOptionalString(entry.parent_tool_id),
        // What the running turn's span notices name the call by, so a reload shows its running step.
        toolCallId: normalizeOptionalString(entry.model_tool_call_id),
        compaction: entry.compaction,
        eventIndex: typeof entry.event_index === "number" ? entry.event_index : undefined,
      });

      const queue = pendingToolCallIndices.get(tool) ?? [];
      queue.push(messages.length - 1);
      pendingToolCallIndices.set(tool, queue);
      continue;
    }

    if (entry.role === "tool_result") {
      const toolResultId = normalizeOptionalString(entry.tool_id);
      if (toolResultId) {
        const updated = updateToolResultById(messages, toolResultId, toolOutcome(entry), entry.compaction);
        if (updated.found) {
          messages.length = 0;
          messages.push(...updated.messages);
          continue;
        }
      }

      const toolName = entry.tool ?? "";
      const queue = pendingToolCallIndices.get(toolName);
      const toolIndex = queue?.shift();
      if (toolIndex != null && messages[toolIndex]?.kind === "tool_call") {
        const toolCall = messages[toolIndex];
        messages[toolIndex] = {
          ...toolCall,
          ...toolOutcome(entry),
          loading: false,
          compaction: entry.compaction ?? toolCall.compaction,
        };
      }
      if (queue && queue.length === 0) {
        pendingToolCallIndices.delete(toolName);
      }
      continue;
    }

    if (entry.role === "approval_response") {
      continue;
    }

    if (entry.role === "approval_request" && entry.tool_call_id) {
      const request = {
        type: "approval_request" as const,
        tool_call_id: entry.tool_call_id,
        tool: entry.tool ?? "",
        args: normalizeToolArgs(entry.args),
        explanation: entry.explanation ?? "",
      };
      const response = history.find(
        (candidate) =>
          candidate.role === "approval_response"
          && candidate.tool_call_id === entry.tool_call_id,
      );
      if (!response) {
        messages.push({ kind: "approval", request });
      } else if (response.decision === "approved") {
        const patched = applyApprovedApprovalToMessages(messages, request);
        messages.length = 0;
        messages.push(...patched);
      } else if (response.decision === "denied") {
        const patched = applyDeniedApprovalToMessages(
          messages,
          request,
          response.message,
        );
        messages.length = 0;
        messages.push(...patched);
      }
      continue;
    }

    if (
      (entry.role === "domain_access_approval"
        || entry.role === "proxy_approval")
      && entry.request_id
    ) {
      if (!entry.decision) {
        const decision = findLaterEscalationDecision(
          history,
          index,
          entry.request_id,
          (role) =>
            role === "domain_access_approval" || role === "proxy_approval",
        );
        if (!decision) {
          messages.push({
            kind: "domain_access_approval",
            request: {
              type: "domain_access_approval_request",
              request_id: entry.request_id,
              domain: entry.domain ?? "",
              command: entry.command ?? "",
            },
            decision,
          });
        }
      }
      continue;
    }

    if (entry.role === "git_push_approval" && entry.request_id) {
      if (!entry.decision) {
        const decision = findLaterEscalationDecision(
          history,
          index,
          entry.request_id,
          (role) => role === "git_push_approval",
        );
        if (!decision) {
          messages.push({
            kind: "git_push_approval",
            request: {
              type: "git_push_approval_request",
              request_id: entry.request_id,
              ref: entry.ref ?? "",
              explanation: entry.explanation ?? "",
              changed_files: normalizeStringList(entry.changed_files) ?? [],
            },
            decision,
          });
        }
      }
      continue;
    }

    if (entry.role === "credential_approval" && entry.request_id) {
      if (!entry.decision) {
        const decision = findLaterEscalationDecision(
          history,
          index,
          entry.request_id,
          (role) => role === "credential_approval",
        );
        if (!decision) {
          messages.push({
            kind: "credential_approval",
            request: {
              type: "credential_approval_request",
              request_id: entry.request_id,
              vault_paths: normalizeStringList(entry.vault_paths) ?? [],
              names: normalizeStringList(entry.names) ?? [],
              descriptions: normalizeStringList(entry.descriptions) ?? [],
              domains: normalizeStringList(entry.domains) ?? [],
              explanation: entry.explanation ?? "",
            },
            decision,
          });
        }
      }
      continue;
    }

    if (entry.role === "git_push") {
      messages.push({
        kind: "tool_call",
        tool: "git_push",
        args: { ref: entry.ref ?? "", decision: entry.decision ?? "" },
        detail: entry.detail ?? "",
        approvalSource: entry.approval_source,
        approvalVerdict: entry.approval_verdict,
        approvalExplanation: entry.approval_explanation,
        approvalComment: entry.approval_comment,
        toolId: normalizeOptionalString(entry.tool_id),
        parentToolId: normalizeOptionalString(entry.parent_tool_id),
        eventIndex: typeof entry.event_index === "number" ? entry.event_index : undefined,
      });
      continue;
    }

    if (entry.role === "visibility" && entry.visibility && entry.actor) {
      messages.push({ kind: "visibility", visibility: entry.visibility, actor: entry.actor, reason: entry.reason, cause: entry.cause, timestamp: entry.timestamp });
      continue;
    }

    if (entry.role === "compaction") {
      messages.push({ kind: "provider_compaction", provider: entry.provider, summary: entry.summary, failed: entry.failed, rejected: entry.rejected });
      continue;
    }

    if (entry.role === "error") {
      messages.push({
        kind: "error",
        detail: entry.content,
        eventIndex: typeof entry.event_index === "number" ? entry.event_index : undefined,
        compaction: entry.compaction,
        turnTerminal: true,
        turnId: entry.turn_id,
        traceback: entry.traceback,
      });
      continue;
    }

    if (entry.role === "thinking" && entry.content) {
      messages.push({
        kind: "thinking",
        content: entry.content,
        reasoningDurationMs: entry.reasoning_duration_ms,
        reasoningTokens: entry.reasoning_tokens,
      });
      continue;
    }

    const isPartial = entry.partial === true;
    const durationMs =
      turnStartTs && entry.timestamp
        ? new Date(entry.timestamp).getTime() - new Date(turnStartTs).getTime()
        : undefined;
    messages.push({
      kind: "assistant",
      content: entry.content,
      finalStatus: entry.final_status,
      eventIndex: typeof entry.event_index === "number" ? entry.event_index : undefined,
      compaction: entry.compaction,
      timestamp: entry.timestamp,
      turnIndex: turn,
      partial: isPartial || undefined,
      // Whole-turn stats belong on the final answer, not on intermediate narration.
      turnDurationMs:
        !isPartial && typeof durationMs === "number" && durationMs >= 0 ? durationMs : undefined,
      toolCount: !isPartial ? turnToolCount || undefined : undefined,
      model: !isPartial ? (entry.usage?.model ?? undefined) : undefined,
      inputTokens: !isPartial ? entry.usage?.input_tokens : undefined,
      outputTokens: !isPartial ? entry.usage?.output_tokens : undefined,
      ttftMs: !isPartial ? (entry.usage?.ttft_ms ?? undefined) : undefined,
      generationMs: !isPartial ? (entry.usage?.generation_ms ?? undefined) : undefined,
      turnId: entry.turn_id,
    });
  }

  // Number assistant bubbles within each turn ("message 2 of 3") for the metadata tooltip.
  const assistantIdxByTurn = new Map<number, number[]>();
  messages.forEach((m, i) => {
    if (m.kind === "assistant" && m.turnIndex != null) {
      const arr = assistantIdxByTurn.get(m.turnIndex) ?? [];
      arr.push(i);
      assistantIdxByTurn.set(m.turnIndex, arr);
    }
  });
  assistantIdxByTurn.forEach((indices) => {
    indices.forEach((i, k) => {
      const m = messages[i];
      if (m.kind === "assistant") {
        m.messageIndexInTurn = k + 1;
        m.turnMessageCount = indices.length;
      }
    });
  });

  return groupFoldedMessages(groupChildToolCalls(messages));
}


// What the model is still writing: the history gets narration only once its response finishes.
const isInFlight = (m: ChatMessage) => m.kind === "streaming" || m.kind === "thinking_streaming" || isOpen(m);

/**
 * The chat re-projected from the saved *history*, keeping the live not-run cards and putting the still
 * *running* spans back on their cards: after a reconnect, the history has what the socket missed. The live
 * tail the model is still writing stays at the end, so its next tokens append to it.
 */
export function catchUpFromHistory(
  live: ChatMessage[],
  history: HistoryMessage[],
  running: Iterable<SpanUpdate>,
): ChatMessage[] {
  const inFlight = live.slice(live.findLastIndex((m) => !isInFlight(m)) + 1);
  const settled = live.slice(0, live.length - inFlight.length);
  return [...applySpansToToolCalls(keepUnrunCalls(settled, projectHistoryToMessages(history)), running), ...inFlight];
}

function escalationRequestId(card: EscalationCard): string {
  return card.kind === "approval" ? card.request.tool_call_id : card.request.request_id;
}

// The server re-sends every pending escalation when a WebSocket subscribes, and the history
// fetch on (re)opening a session already projects the same request into a card.
export function appendEscalationCard(
  messages: ChatMessage[],
  card: EscalationCard,
): ChatMessage[] {
  const id = escalationRequestId(card);
  const alreadyShown = messages.some(
    (message) =>
      isEscalationCard(message) && message.kind === card.kind && escalationRequestId(message) === id,
  );
  return alreadyShown ? messages : [...messages, card];
}

export function countSubmittedUserMessages(messages: ChatMessage[]): number {
  return messages.filter((message) => message.kind === "user").length;
}

export function nextUnattendedInputLockBaseline({
  previousSessionId,
  sessionId,
  previousUnattended,
  sessionUnattended,
  previousBaseline,
  submittedUserMessageCount,
}: {
  previousSessionId: string;
  sessionId: string;
  previousUnattended: boolean;
  sessionUnattended: boolean;
  previousBaseline: number | null;
  submittedUserMessageCount: number;
}): number | null {
  if (!sessionUnattended) {
    return null;
  }
  if (previousSessionId !== sessionId) {
    return 0;
  }
  if (!previousUnattended) {
    return submittedUserMessageCount;
  }
  return previousBaseline ?? 0;
}

export function isUnattendedInputLocked(
  sessionUnattended: boolean,
  submittedUserMessageCount: number,
  baseline: number | null,
): boolean {
  if (!sessionUnattended) {
    return false;
  }
  return submittedUserMessageCount > (baseline ?? 0);
}

/**
 * The server refuses messages to an archived session, so a send into one brings it back first.
 * Resolves to whether the message went out: a failed unarchive shows why and sends nothing.
 */
export async function sendAfterUnarchive(
  unarchive: () => Promise<void>,
  send: () => Promise<boolean>,
  showError: (error: unknown) => void,
): Promise<boolean> {
  try {
    await unarchive();
  } catch (error) {
    showError(error);
    return false;
  }
  return send();
}

/**
 * Sends a message and resolves to whether it went out, so the composer keeps a message that did not. A failure
 * undoes only what this send changed: during a running turn the turn goes on and only the error shows; otherwise
 * the turn this send started optimistically goes back too.
 */
export async function postAndReport(
  post: () => Promise<void>,
  turnWasRunning: boolean,
  { showError, undoStart }: { showError: (error: unknown) => void; undoStart: (error: unknown) => void },
): Promise<boolean> {
  try {
    await post();
    return true;
  } catch (error) {
    (turnWasRunning ? showError : undoStart)(error);
    return false;
  }
}

export function ChatView({
  server,
  token,
  sessionId,
  session,
  initialSandbox,
  onTitleUpdate,
  onBudgetUpdate,
  onSessionUpdate,
  onSandboxUpdate,
  onForkSession,
  onOpenAutomationSettings,
  onMoveSession,
  onUpdateSessionAttributes,
  onSetSessionArchived,
  onDeleteSession,
  initialMessage,
  onInitialMessageSent,
}: ChatViewProps) {
  const t = useTranslations("chatView");
  const tRoot = useTranslations();
  const { locale } = useAppLocale();
  const { currentUser } = useAppShell();
  const agentName = currentUser?.agentName?.trim() || tRoot("app.name");
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [waiting, setWaiting] = useState(false);
  const [queue, setQueue] = useState<QueuedMessage[]>([]);
  const [recallTooLate, setRecallTooLate] = useState(false);
  const [usage, setUsage] = useState<TurnUsage | null>(null);
  const [llmActivity, setLlmActivity] = useState<LlmActivity | null>(null);
  const [loadingHistory, setLoadingHistory] = useState(true);
  const [availableModelEntries, setAvailableModelEntries] = useState<
    AvailableModelInfo[]
  >([]);
  const [sandbox, setSandbox] = useState<SessionSandboxSnapshot | null>(
    initialSandbox ?? null,
  );
  const [sandboxLoading, setSandboxLoading] = useState(false);
  const [sandboxPowerAction, setSandboxPowerAction] = useState<"starting" | "stopping" | null>(null);
  const [wipingSandbox, setWipingSandbox] = useState(false);
  const [deletingSession, setDeletingSession] = useState(false);
  const [savingKnowledge, setSavingKnowledge] = useState(false);
  const [mobileInspectorOpen, setMobileInspectorOpen] = useState(false);
  const [inspectorOpen, setInspectorOpen] = useState(getInspectorOpen);
  const [inspectorTab, setInspectorTab] = useState(getInspectorTab);
  // Fixed at mount: the meta line only needs "how long ago" roughly, not a ticking clock.
  const now = useNow(false);
  const [updatingSessionAttribute, setUpdatingSessionAttribute] = useState<"archived" | "private" | "pinned" | "favorite" | "mode" | null>(null);
  const [showDelayedSessionAttributeStatus, setShowDelayedSessionAttributeStatus] = useState(false);
  const [updatingSessionModel, setUpdatingSessionModel] = useState<"agent" | "sentinel" | null>(null);
  const [modelsUnlocked, setModelsUnlocked] = useState(false);
  const [modelUpdateError, setModelUpdateError] = useState<string | null>(null);
  const [turnActionBusyIndex, setTurnActionBusyIndex] = useState<number | null>(null);
  const [knowledgeNotice, setKnowledgeNotice] = useState<{
    tone: "neutral" | "success" | "error";
    message: string;
  } | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const mobileInspectorTouchStartRef = useRef<{ x: number; y: number } | null>(null);
  const isAtBottomRef = useRef(true);
  const targetEvent = useSearchParams().get("event");
  const scrolledToEventRef = useRef<string | null>(null);
  const memoryState = useMemorySessionDetail(server, sessionId);
  const [memoryOpen, setMemoryOpen] = useState(false);
  // The open usage breakdown refetches on every live usage update, and mid-turn whenever an LLM
  // request starts or ends (turn usage only arrives with the turn's end).
  const llmRequestId = llmActivity?.request_id ?? null;
  const usageRefreshKey = useMemo(() => ({ usage, llmRequestId }), [usage, llmRequestId]);
  // Fetched only while the Usage tab shows. On a phone, a panel left open on desktop also counts, although
  // its column is hidden there; one extra fetch is cheaper than tracking the breakpoint.
  const usageVisible = inspectorTab === "usage" && (inspectorOpen || mobileInspectorOpen);
  const usageState = useSessionUsage(server, token, sessionId, usageVisible, usageRefreshKey);
  const [sandboxStatsRange, setSandboxStatsRange] = useState<SandboxStatsWindow>("10m");
  const environmentVisible = inspectorTab === "environment" && (inspectorOpen || mobileInspectorOpen);
  const sandboxStats = useSandboxStats(server, token, sessionId, sandboxStatsRange, environmentVisible);
  // A range can disappear (another session, eviction): fall back to the largest one left. Adjusting state while
  // rendering avoids drawing the vanished range once more.
  const availableStatsRanges = sandboxStats ? availableRanges(sandboxStats) : null;
  if (availableStatsRanges && !availableStatsRanges.includes(sandboxStatsRange)) {
    setSandboxStatsRange(availableStatsRanges[availableStatsRanges.length - 1]);
  }
  // The open usage card refetches mid-turn while turn usage only arrives at turn ends: show its
  // newer gauges, so the Budget and Usage cards never disagree. Only while open, since a closed
  // card's last fetch goes stale.
  const budgetGauges = (usageVisible ? usageState.data?.budget_gauges : undefined) ?? usage?.budget_gauges ?? [];
  const lastThinkingStartedAtRef = useRef<string | null>(null);
  // The turn's steps still running, by span id. The replay on connect can arrive before the history load
  // brings the cards it belongs to, so the load applies them again.
  const runningSpansRef = useRef(new Map<string, SpanUpdate>());
  const resetRollbackRef = useRef<ChatMessage[] | null>(null);
  // Monotonic id for the on-done history re-projection so only the newest turn's refetch applies
  // (older async responses are dropped, preventing duplicate/missing bubbles when turns overlap).
  const doneRefetchSeqRef = useRef(0);
  const onSandboxUpdateRef = useRef(onSandboxUpdate);
  const sandboxRef = useRef(sandbox);
  const previousSessionIdRef = useRef(sessionId);
  const previousSessionUnattendedRef = useRef(session?.attributes.unattended ?? false);
  const unattendedInputLockBaselineRef = useRef<number | null>(
    session?.attributes.unattended ? 0 : null,
  );

  useEffect(() => {
    if (updatingSessionAttribute == null) {
      setShowDelayedSessionAttributeStatus(false);
      return;
    }

    const timeoutId = window.setTimeout(() => {
      setShowDelayedSessionAttributeStatus(true);
    }, 200);

    return () => {
      window.clearTimeout(timeoutId);
      setShowDelayedSessionAttributeStatus(false);
    };
  }, [updatingSessionAttribute]);
  const sandboxRefreshParamsRef = useRef({ server, token, sessionId });
  const sandboxRefreshPendingRef = useRef(false);
  const sandboxRefreshRunningRef = useRef(false);
  const sandboxRefreshEpochRef = useRef(0);

  useEffect(() => {
    onSandboxUpdateRef.current = onSandboxUpdate;
  }, [onSandboxUpdate]);

  const markSessionKnowledgeChanged = useCallback((hasNewMessage = false) => {
    if (!session) return;
    onSessionUpdate?.({
      ...session,
      last_active: new Date().toISOString(),
      message_count: hasNewMessage ? Math.max(session.message_count, 1) : session.message_count,
    });
  }, [onSessionUpdate, session]);

  useEffect(() => {
    sandboxRef.current = sandbox;
  }, [sandbox]);

  useEffect(() => {
    sandboxRefreshParamsRef.current = { server, token, sessionId };
    sandboxRefreshEpochRef.current += 1;
  }, [server, sessionId, token]);

  useEffect(() => {
    setMobileInspectorOpen(false);
  }, [sessionId]);

  useEffect(() => {
    setModelUpdateError(null);
  }, [sessionId]);

  useEffect(() => {
    setModelsUnlocked(false);
  }, [sessionId]);

  const handleMobileInspectorTouchStart = useCallback((event: React.TouchEvent<HTMLDivElement>) => {
    const touch = event.touches[0];
    mobileInspectorTouchStartRef.current = { x: touch.clientX, y: touch.clientY };
  }, []);

  const handleMobileInspectorTouchEnd = useCallback((event: React.TouchEvent<HTMLDivElement>) => {
    const start = mobileInspectorTouchStartRef.current;
    if (!start) return;

    mobileInspectorTouchStartRef.current = null;
    const touch = event.changedTouches[0];
    const dx = Math.abs(touch.clientX - start.x);
    const dy = touch.clientY - start.y;

    if (dy > 48 && dy > dx) {
      setMobileInspectorOpen(false);
    }
  }, []);

  // Fetch the available models on mount
  useEffect(() => {
    fetchModels(server, token).then(setAvailableModelEntries);
  }, [server, token]);

  const applySandboxSnapshot = useCallback((nextSandbox: SessionSandboxSnapshot) => {
    setSandbox(nextSandbox);
    onSandboxUpdateRef.current?.(nextSandbox);
  }, []);

  const refreshSandbox = useCallback(async () => {
    sandboxRefreshPendingRef.current = true;
    if (sandboxRefreshRunningRef.current) return;

    sandboxRefreshRunningRef.current = true;
    try {
      while (sandboxRefreshPendingRef.current) {
        sandboxRefreshPendingRef.current = false;
        const refreshEpoch = sandboxRefreshEpochRef.current;
        const {
          server: currentServer,
          token: currentToken,
          sessionId: currentSessionId,
        } = sandboxRefreshParamsRef.current;

        setSandboxLoading(true);
        try {
          const nextSandbox = await fetchSandbox(currentServer, currentToken, currentSessionId);
          if (refreshEpoch !== sandboxRefreshEpochRef.current) {
            continue;
          }
          applySandboxSnapshot(nextSandbox);
        } catch (error) {
          if (refreshEpoch === sandboxRefreshEpochRef.current) {
            console.error("Failed to refresh sandbox", error);
          }
        } finally {
          if (refreshEpoch === sandboxRefreshEpochRef.current && !sandboxRefreshPendingRef.current) {
            setSandboxLoading(false);
          }
        }
      }
    } finally {
      sandboxRefreshRunningRef.current = false;
      setSandboxLoading(false);
    }
  }, [applySandboxSnapshot]);

  useEffect(() => {
    void refreshSandbox();
  }, [refreshSandbox, sessionId, server, token]);

  // Load history on mount
  useEffect(() => {
    let cancelled = false;

    fetchHistory(server, token, sessionId)
      .then((history) => {
        if (cancelled) return;
        setMessages(applySpansToToolCalls(projectHistoryToMessages(history), runningSpansRef.current.values()));
      })
      .catch(() => {
        // history fetch can fail for new sessions - that's fine
      })
      .finally(() => {
        if (!cancelled) setLoadingHistory(false);
      });

    return () => {
      cancelled = true;
    };
    // sessionId excluded: component remounts (via key) on session change
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [server, token]);

  // Clear the loading spinner on any tool_call messages still pending
  const clearToolLoading = useCallback(() => {
    setMessages((prev) => {
      if (!prev.some((m) => m.kind === "tool_call" && m.loading)) return prev;
      return prev.map((m) =>
        m.kind === "tool_call" && m.loading ? { ...m, loading: false } : m,
      );
    });
  }, []);

  // The server starts the next turn from its queue by itself; that turn's user_message sets waiting again.
  const finishWaiting = useCallback(() => {
    clearToolLoading();
    setWaiting(false);
  }, [clearToolLoading]);

  // The turn is over: a streamed call that has not become a real one by now never ran.
  const endTurn = useCallback(() => {
    // Nothing runs after the turn: a span whose end notice got lost must not revive a card on the next history load.
    runningSpansRef.current.clear();
    setMessages(markUnrunCalls);
    finishWaiting();
  }, [finishWaiting]);

  const snapshotThinkingDurationMs = useCallback((): number | undefined => {
    const startedAt = lastThinkingStartedAtRef.current;
    if (!startedAt) return undefined;
    const parsed = Date.parse(startedAt);
    if (Number.isNaN(parsed)) return undefined;
    return Math.max(0, Date.now() - parsed);
  }, []);

  const finalizeThinkingMessages = useCallback((messages: ChatMessage[]): ChatMessage[] => {
    const updated = [...messages];
    const thinkIdx = updated.findIndex((m) => m.kind === "thinking_streaming");
    if (thinkIdx !== -1) {
      const thinking = updated[thinkIdx] as Extract<ChatMessage, { kind: "thinking_streaming" }>;
      updated[thinkIdx] = {
        kind: "thinking",
        content: thinking.content,
        reasoningDurationMs:
          thinking.reasoningDurationMs ?? snapshotThinkingDurationMs(),
        reasoningTokens: thinking.reasoningTokens,
      };
    }
    return updated;
  }, [snapshotThinkingDurationMs]);

  const onMessage = useCallback(
    (msg: ServerMessage) => {
      switch (msg.type) {
        case "done": {
          resetRollbackRef.current = null;
          let doneBaselineLen = 0;
          setMessages((prev) => {
            const updated = [...prev];
            const thinkingMeta = thinkingUsageMeta(msg.usage);
            const currentStreamIdx = updated.findLastIndex((m) => m.kind === "streaming");
            // Finalize thinking: update thinking_streaming or existing thinking with authoritative content
            const thinkStreamIdx = updated.findIndex((m) => m.kind === "thinking_streaming");
            if (thinkStreamIdx !== -1) {
              updated[thinkStreamIdx] = {
                kind: "thinking",
                content: msg.thinking ?? (updated[thinkStreamIdx] as { content: string }).content,
                ...thinkingMeta,
              };
            } else if (msg.thinking) {
              const thinkIdx =
                currentStreamIdx > 0 && updated[currentStreamIdx - 1].kind === "thinking"
                  ? currentStreamIdx - 1
                  : updated.length > 0 && updated[updated.length - 1].kind === "thinking"
                    ? updated.length - 1
                    : -1;
              if (thinkIdx !== -1) {
                updated[thinkIdx] = { kind: "thinking", content: msg.thinking, ...thinkingMeta };
              } else if (currentStreamIdx !== -1) {
                updated.splice(currentStreamIdx, 0, {
                  kind: "thinking",
                  content: msg.thinking,
                  ...thinkingMeta,
                });
              } else {
                updated.push({ kind: "thinking", content: msg.thinking, ...thinkingMeta });
              }
            }
            // Finalize every streaming bubble (intermediate text emitted before a tool call) into a
            // partial assistant message. The final answer was streamed only if the last streaming
            // bubble is the tail — no tool call after it. Otherwise the answer arrived only in the
            // done payload (e.g. a structured/unattended output that never streamed tokens); the
            // streamed bubbles are all narration, so append the answer as its own message. Matches
            // what reload rebuilds from events.
            const lastStreamIdx = updated.findLastIndex((m) => m.kind === "streaming");
            const finalWasStreamed =
              lastStreamIdx !== -1
              && !updated.slice(lastStreamIdx + 1).some((m) => m.kind === "tool_call");
            for (let i = 0; i < updated.length; i++) {
              if (updated[i].kind !== "streaming") continue;
              updated[i] =
                finalWasStreamed && i === lastStreamIdx
                  ? { kind: "assistant", content: msg.content, finalStatus: msg.final_status, turnId: msg.turn_id }
                  : { kind: "assistant", content: (updated[i] as { content: string }).content, partial: true };
            }
            if (!finalWasStreamed) {
              // The backend always persists a final assistant event (even empty), so append it
              // unconditionally to keep the live transcript in step with the reloaded event log.
              updated.push({ kind: "assistant", content: msg.content, finalStatus: msg.final_status, turnId: msg.turn_id });
            }
            doneBaselineLen = updated.length;
            return updated;
          });
          // The live transcript can't carry persisted-only metadata (timestamps, event indices,
          // per-turn numbering, usage / tok-s). Re-project from the now-persisted event log so the
          // finished turn shows the same data as a reload, preserving any tail that arrived since.
          // Sequence-guard so a slower earlier refetch can't clobber a newer turn's projection.
          const refetchSeq = ++doneRefetchSeqRef.current;
          fetchHistory(server, token, sessionId)
            .then((history) => {
              if (refetchSeq !== doneRefetchSeqRef.current) return;
              setMessages((prev) => [
                ...keepUnrunCalls(prev.slice(0, doneBaselineLen), projectHistoryToMessages(history)),
                ...prev.slice(doneBaselineLen),
              ]);
            })
            .catch(() => {
              // Refetch failed — keep the live transcript; metadata fills in on the next reload.
            });
          if (msg.usage) setUsage(msg.usage);
          void refreshSandbox();
          setLlmActivity(null);
          lastThinkingStartedAtRef.current = null;
          endTurn();
          break;
        }
        case "tool_call": {
          const isGitPush = msg.tool === "git_push";
          if (!isGitPush) setWaiting(true); // agent is active (may restore after reconnect)
          const currentSandbox = sandboxRef.current;
          if (shouldOptimisticallyShowPendingSandbox(msg.tool, currentSandbox)) {
            applySandboxSnapshot(optimisticPendingSandbox(currentSandbox));
          }
          const isLoading = isToolCallLoading(msg.tool, msg.approval_verdict);
          const newMsg: ChatMessage = {
            kind: "tool_call",
            tool: msg.tool,
            args: msg.args,
            detail: msg.detail,
            approvalSource: msg.approval_source,
            approvalVerdict: msg.approval_verdict,
            approvalExplanation: msg.approval_explanation,
            approvalComment: msg.approval_comment,
            loading: isLoading,
            toolId: msg.tool_id,
            parentToolId: msg.parent_tool_id,
            // Also without a streamed card (a client that connected mid-call), so span status finds it.
            // Conditional, so a later update of the call by tool_id keeps the id.
            ...(msg.tool_call_id && { toolCallId: msg.tool_call_id }),
          };
          // The card the call's streamed args opened becomes this call; without one, it is placed as before.
          const intoStreamedCard = (place: (prev: ChatMessage[]) => ChatMessage[]) => (prev: ChatMessage[]) =>
            replaceStreamedCall(prev, msg.tool_call_id, newMsg) ?? place(prev);
          if (
            isUserApprovedReplay(
              msg.tool,
              msg.detail,
              msg.approval_source,
              msg.approval_verdict,
            )
          ) {
            setMessages((prev) =>
              applyApprovedApprovalToMessages(
                finalizeThinkingMessages(prev),
                { tool: msg.tool, args: msg.args },
                isLoading,
              ),
            );
            break;
          }
          if (msg.tool_id) {
            setMessages(intoStreamedCard((prev) => {
              const withThinkingFinalized = finalizeThinkingMessages(prev);
              const updated = updateToolCallMessageById(withThinkingFinalized, msg.tool_id!, (entry) => ({
                ...entry,
                ...newMsg,
              }));
              if (updated.found) return updated.messages;

              if (msg.parent_tool_id) {
                for (let i = withThinkingFinalized.length - 1; i >= 0; i--) {
                  const m = withThinkingFinalized[i];
                  if (m.kind === "tool_call" && m.toolId === msg.parent_tool_id) {
                    const next = [...withThinkingFinalized];
                    next[i] = {
                      ...m,
                      children: [...(m.children ?? []), newMsg],
                    };
                    return next;
                  }
                }
              }

              return [...withThinkingFinalized, newMsg];
            }));
            if (isGitPush) finishWaiting();
            break;
          }
          if (msg.parent_tool_id) {
            // Attach to parent tool call
            setMessages((prev) => {
              const updated = finalizeThinkingMessages(prev);
              for (let i = updated.length - 1; i >= 0; i--) {
                const m = updated[i];
                if (m.kind === "tool_call" && m.toolId === msg.parent_tool_id) {
                  updated[i] = {
                    ...m,
                    children: [...(m.children ?? []), newMsg],
                  };
                  return updated;
                }
              }
              // Parent not found — render top-level
              return [...updated, newMsg];
            });
          } else {
            setMessages(intoStreamedCard((prev) => [...finalizeThinkingMessages(prev), newMsg]));
          }
          if (isGitPush) finishWaiting();
          break;
        }
        case "tool_result":
          setWaiting(true);
          setMessages((prev) => {
            const outcome = toolOutcome(msg);
            const completed = completeStreamedCall(prev, msg.tool_call_id, { ...outcome, toolId: msg.tool_id });
            if (completed) return completed;
            if (msg.tool_id) {
              const updatedById = updateToolResultById(prev, msg.tool_id, outcome);
              if (updatedById.found) return updatedById.messages;
            }

            const updated = [...prev];
            for (let i = updated.length - 1; i >= 0; i--) {
              const m = updated[i];
              if (m.kind === "tool_call" && m.loading && m.tool === msg.tool) {
                updated[i] = {
                  ...m,
                  ...outcome,
                  loading: false,
                };
                break;
              }
            }
            return updated;
          });
          if (sandboxRef.current?.status === "pending") {
            void refreshSandbox();
          }
          break;
        case "tool_call_start":
          setWaiting(true);
          setMessages((prev) => startStreamedCall(finalizeThinkingMessages(prev), msg.tool_call_id, msg.tool));
          break;
        case "tool_call_delta":
          setMessages((prev) => appendStreamedArgs(prev, msg.tool_call_id, msg.args_delta));
          break;
        case "tool_call_end":
          setMessages((prev) => endStreamedCall(prev, msg.tool_call_id, msg.aborted));
          break;
        case "approval_request":
          setWaiting(true);
          setMessages((prev) => {
            const card = { kind: "approval", request: msg } as const;
            return replaceStreamedCall(prev, msg.tool_call_id, card) ?? appendEscalationCard(prev, card);
          });
          break;
        case "domain_access_approval_request":
          setWaiting(true);
          setMessages((prev) =>
            appendEscalationCard(prev, { kind: "domain_access_approval", request: msg }),
          );
          break;
        case "git_push_approval_request":
          setWaiting(true);
          setMessages((prev) =>
            appendEscalationCard(prev, { kind: "git_push_approval", request: msg }),
          );
          break;
        case "credential_approval_request":
          setWaiting(true);
          setMessages((prev) =>
            appendEscalationCard(prev, { kind: "credential_approval", request: msg }),
          );
          break;
        case "error":
          setMessages((prev) => {
            const rollback = resetRollbackRef.current;
            resetRollbackRef.current = null;
            if (rollback !== null) {
              return [
                ...rollback,
                {
                  kind: "error",
                  detail: msg.detail,
                  turnTerminal: msg.turn_terminal === true,
                  turnId: msg.turn_id,
                  traceback: msg.traceback ?? undefined,
                },
              ];
            }
            return [
              ...prev,
              {
                kind: "error",
                detail: msg.detail,
                turnTerminal: msg.turn_terminal === true,
                turnId: msg.turn_id,
                traceback: msg.traceback ?? undefined,
              },
            ];
          });
          setLlmActivity(null);
          lastThinkingStartedAtRef.current = null;
          endTurn();
          break;
        case "cancelled":
          resetRollbackRef.current = null;
          // The server closes the turn's open approvals and escalations as denied; nobody can answer them now.
          setMessages((prev) => [
            ...prev.filter((m) => !isEscalationCard(m)),
            { kind: "error", detail: msg.detail, turnTerminal: true, turnId: msg.turn_id },
          ]);
          setLlmActivity(null);
          lastThinkingStartedAtRef.current = null;
          endTurn();
          break;
        case "span":
          trackRunningSpan(runningSpansRef.current, msg);
          setMessages((prev) => applySpanToToolCall(prev, msg));
          break;
        case "llm_activity":
          setLlmActivity(msg.activity ?? null);
          if (typeof msg.activity?.first_thinking_at === "string") {
            lastThinkingStartedAtRef.current = msg.activity.first_thinking_at;
          } else if (msg.activity?.phase === "processing_prompt") {
            lastThinkingStartedAtRef.current = null;
          }
          break;
        case "session_title":
          onTitleUpdate?.(msg.title);
          if (msg.usage) setUsage(msg.usage);
          break;
        case "status":
          if (msg.agent_running) setWaiting(true);
          if (msg.usage) setUsage(msg.usage);
          onBudgetUpdate?.(msg.budget);
          setLlmActivity(msg.llm_activity ?? null);
          if (typeof msg.llm_activity?.first_thinking_at === "string") {
            lastThinkingStartedAtRef.current = msg.llm_activity.first_thinking_at;
          } else if (msg.llm_activity?.phase === "processing_prompt") {
            lastThinkingStartedAtRef.current = null;
          }
          break;
        case "queue":
          setQueue(msg.messages);
          break;
        case "visibility_changed":
          setMessages((prev) => [
            ...prev,
            { kind: "visibility", visibility: msg.visibility, actor: msg.actor, reason: msg.reason, cause: msg.cause, timestamp: msg.timestamp },
          ]);
          break;
        case "user_message":
          resetRollbackRef.current = null;
          setWaiting(true);
          setMessages((prev) => [
            ...prev,
            { kind: "user", content: msg.content, attachments: msg.attachments, trigger: msg.trigger ?? undefined, turnId: msg.turn_id },
          ]);
          break;
        case "token":
          setWaiting(true);
          setMessages((prev) => {
            const updated = finalizeThinkingMessages(prev);
            const lastIdx = updated.length - 1;
            if (lastIdx >= 0 && updated[lastIdx].kind === "streaming") {
              updated[lastIdx] = {
                kind: "streaming",
                content: (updated[lastIdx] as { content: string }).content + msg.content,
              };
            } else {
              updated.push({ kind: "streaming", content: msg.content });
            }
            return updated;
          });
          break;
        case "thinking":
          setWaiting(true);
          setMessages((prev) => {
            if (prev.length > 0 && prev[prev.length - 1].kind === "thinking_streaming") {
              const last = prev[prev.length - 1] as {
                kind: "thinking_streaming";
                content: string;
                reasoningDurationMs?: number;
                reasoningTokens?: number;
              };
              return [
                ...prev.slice(0, -1),
                {
                  kind: "thinking_streaming",
                  content: last.content + msg.content,
                  reasoningDurationMs: last.reasoningDurationMs,
                  reasoningTokens: last.reasoningTokens,
                },
              ];
            }
            return [...prev, { kind: "thinking_streaming", content: msg.content }];
          });
          break;
      }
    },
    [applySandboxSnapshot, endTurn, finalizeThinkingMessages, finishWaiting, onBudgetUpdate, onTitleUpdate, refreshSandbox, server, token, sessionId],
  );

  const onWsDisconnect = useCallback(() => {
    resetRollbackRef.current = null;
    lastThinkingStartedAtRef.current = null;
    // The server sends the spans still running again on the reconnect; one that ends meanwhile must not stay.
    runningSpansRef.current.clear();
    // The server keeps writing and running these calls; after the reconnect they arrive as tool_call.
    setMessages((prev) => dropRunningSpans(dropOpenCalls(prev)));
    clearToolLoading();
    setWaiting(false);
  }, [clearToolLoading]);
  // The server doesn't resend what it broadcast while the socket was down (a call's result, a finished
  // turn), so the chat catches up from the saved history. The same sequence guard as `done`'s refetch.
  const onWsReconnect = useCallback(() => {
    const refetchSeq = ++doneRefetchSeqRef.current;
    fetchHistory(server, token, sessionId)
      .then((history) => {
        if (refetchSeq !== doneRefetchSeqRef.current) return;
        setMessages((prev) => catchUpFromHistory(prev, history, runningSpansRef.current.values()));
      })
      .catch(() => {
        // Refetch failed: the cards keep what they had; the next `done` or a reload fills them in.
      });
  }, [server, token, sessionId]);
  const presenceClientId = useRef(getPresenceClientId()).current;
  const webSocketTicket = useWebSocketTicket(server, token);
  const url = webSocketTicket ? wsUrl(server, sessionId, token, presenceClientId, webSocketTicket) : null;
  const { status } = useWebSocket(url, onMessage, onWsDisconnect, onWsReconnect);
  useSessionPresence(server, token, sessionId, status, presenceClientId);

  const terminalIndices = completedTurnMessageIndices(messages);
  const latestTerminalIndex = terminalIndices.length > 0 ? terminalIndices[terminalIndices.length - 1] : -1;
  const artifacts = useSessionArtifacts(server, sessionId, latestTerminalIndex);
  // Content stays hidden while both still load, and for sessions memory doesn't cover (404) without artifacts.
  const hasContent = memoryState.detail != null || memoryState.error != null || hasSessionArtifacts(artifacts);
  const visibleTabs = visibleInspectorTabs(hasContent);
  const shownTab = shownInspectorTab(inspectorTab, visibleTabs);
  // The card being written carries the request's counter; the waiting line covers the other phases.
  const streamingCall = waiting ? streamingCallIndex(messages, llmActivity) : -1;
  // Between model requests the waiting line acts out what the turn waits on: the user, or a tool call's step.
  const { awaitsUser, step } = waiting ? waitingLineState(messages) : { awaitsUser: false, step: null };
  const turnActionsDisabled = waiting || loadingHistory || status !== "connected" || turnActionBusyIndex !== null;

  function showInspector(open: boolean): void {
    setInspectorOpen(open);
    saveInspectorOpen(open);
  }

  function selectInspectorTab(tab: InspectorTab): void {
    setInspectorTab(tab);
    saveInspectorTab(tab);
  }

  /** Opens the inspector on *tab*: the desktop column, or the sheet on narrow screens. */
  function showInspectorTab(tab: InspectorTab): void {
    selectInspectorTab(tab);
    if (window.matchMedia("(min-width: 64rem)").matches) showInspector(true);
    else setMobileInspectorOpen(true);
  }

  function showUsageSection(): void {
    showInspectorTab("usage");
  }

  // Deep link (?event=<seq>) from memory fact sources and push notifications. Not every event
  // renders (approvals, collapsed tool groups), so land on the nearest rendered anchor at or
  // before the seq. Align it to the top: a notification points at where to start reading (an
  // attended turn's user message, an automation's final answer), read downward.
  useEffect(() => {
    if (targetEvent === null || loadingHistory || targetEvent === scrolledToEventRef.current) return;
    const target = Number(targetEvent);
    const anchors = Array.from(scrollRef.current?.querySelectorAll<HTMLElement>("[data-event-index]") ?? []);
    // DOM order is event order, so the last anchor at or before the target is the closest.
    const anchor = anchors.filter((element) => Number(element.dataset.eventIndex) <= target).at(-1);
    if (!anchor) return;
    scrolledToEventRef.current = targetEvent;
    isAtBottomRef.current = false;
    anchor.scrollIntoView({ block: "start" });
    anchor.animate?.([{ backgroundColor: "color-mix(in oklch, var(--accent) 80%, transparent)" }, { backgroundColor: "transparent" }], { duration: 2000 });
  }, [targetEvent, loadingHistory, messages]);

  // Auto-scroll only when already at bottom
  useEffect(() => {
    if (isAtBottomRef.current) {
      const element = scrollRef.current;
      if (!element) return;
      element.scrollTop = element.scrollHeight;
    }
  }, [messages]);

  const handleScroll = useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    const threshold = 64;
    isAtBottomRef.current =
      el.scrollHeight - el.scrollTop - el.clientHeight < threshold;
  }, []);

  const uploadFile = useCallback(
    (
      file: File,
      opts?: { onProgress?: (fraction: number) => void; signal?: AbortSignal },
    ) => uploadSandboxFile(server, sessionId, file, opts ?? {}),
    [server, sessionId],
  );

  function handleSend(content: string, attachments: Attachment[] = []): Promise<boolean> {
    if (sessionArchived) {
      return sendAfterUnarchive(
        () => onSetSessionArchived(sessionId, false),
        () => submit(content, attachments),
        showActionError,
      );
    }
    return submit(content, attachments);
  }

  /** An action that failed while the turn goes on (an answer, a stop): the chat says why. */
  function showActionError(error: unknown) {
    setMessages((prev) => [...prev, { kind: "error", detail: errorDetail(error, t) }]);
  }

  /** A send, retry or reset that failed: what it showed optimistically goes back, and the chat says why. */
  function failAction(error: unknown) {
    setMessages((prev) => {
      const rollback = resetRollbackRef.current;
      resetRollbackRef.current = null;
      return [...(rollback ?? prev), { kind: "error", detail: errorDetail(error, t) }];
    });
    setWaiting(false);
  }

  // The server decides whether a message starts a turn or waits in the queue.
  // A shorthand runs right away, also during a turn: the server's queue holds only messages for the agent.
  function submit(content: string, attachments: Attachment[]): Promise<boolean> {
    resetRollbackRef.current = null;
    setRecallTooLate(false);
    if (attachments.length === 0 && content.trim().startsWith("/")) return submitShorthand(content);
    return postMessage(content, attachments);
  }

  function postMessage(content: string, attachments: Attachment[]): Promise<boolean> {
    const turnWasRunning = waiting;
    lastThinkingStartedAtRef.current = null;
    markSessionKnowledgeChanged(true);
    setWaiting(true);
    // The message itself shows when the server echoes it over the WebSocket.
    return postAndReport(() => sendSessionMessage(server, sessionId, content, attachments), turnWasRunning, {
      showError: showActionError,
      undoStart: failAction,
    });
  }

  /**
   * Run a shorthand and show its result; a slash line that is none goes to the agent. Neither is kept in the history.
   * Resolves to whether it ran: one that failed (a busy session refuses /compact) stays in the composer.
   */
  async function submitShorthand(line: string): Promise<boolean> {
    let result;
    try {
      result = await runShorthand(line, {
        server,
        sessionId,
        session: session ?? null,
        budgetGauges: usage?.budget_gauges ?? [],
        defaultModelLabel: tRoot("commandResult.models.default"),
        onSessionUpdate: (updated) => onSessionUpdate?.(updated),
      });
    } catch (error) {
      setMessages((prev) => [...prev, { kind: "error", detail: `${line}: ${errorDetail(error, t)}` }]);
      return false;
    }
    if (result === null) return postMessage(line, []);
    const card: ChatMessage = { kind: "command", line, command: result.command, data: result.data };
    let baseline = 0;
    setMessages((prev) => {
      baseline = prev.length;
      return [...prev, card];
    });
    if (!result.historyChanged) return true;
    try {
      // The server rewrote the history: re-project it so folds and badges render, and keep what came after.
      const history = await fetchHistory(server, token, sessionId);
      setMessages((prev) => [
        ...keepUnrunCalls(prev.slice(0, baseline), projectHistoryToMessages(history)),
        ...prev.slice(baseline),
      ]);
    } catch {
      setMessages((prev) => [...prev, { kind: "error", detail: t("errors.compactRefresh") }]);
    }
    return true;
  }

  const initialMessageSentRef = useRef(false);
  useEffect(() => {
    if (!initialMessage || initialMessageSentRef.current || status !== "connected" || loadingHistory) return;
    initialMessageSentRef.current = true;
    void handleSend(initialMessage);
    onInitialMessageSent?.();
    // handleSend and the callback are fresh every render; the ref keeps this to one send.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialMessage, status, loadingHistory]);

  function handleInterrupt(content: string, attachments: Attachment[]): Promise<boolean> {
    resetRollbackRef.current = null;
    return postAndReport(() => sendSessionMessage(server, sessionId, content, attachments, { interrupt: true }), waiting, {
      showError: showActionError,
      undoStart: failAction,
    });
  }

  function handleSendNow(id: string) {
    sendQueuedMessageNow(server, sessionId, id).catch(showActionError);
  }

  async function handleRecall(id: string): Promise<RecalledMessage | null> {
    setRecallTooLate(false);
    try {
      const recalled = await recallQueuedMessage(server, sessionId, id);
      setRecallTooLate(recalled === null);
      return recalled;
    } catch (error) {
      showActionError(error);
      return null;
    }
  }

  function handleRetry() {
    if (waiting || status !== "connected") return;
    const currentMessages = messages;
    const startIndex = latestCompletedTurnStartMessageIndex(messages);
    if (startIndex >= messages.length) return;

    resetRollbackRef.current = currentMessages;
    lastThinkingStartedAtRef.current = null;
    setLlmActivity(null);
    setMessages((prev) => prev.slice(0, startIndex));
    setWaiting(true);
    retryLatestTurn(server, sessionId).catch(failAction);
  }

  function handleContinue() {
    if (waiting || status !== "connected") return;
    void handleSend(CONTINUE_PROMPT);
  }

  async function resolveTurnTargetEventIndex(messageIndex: number): Promise<number | undefined> {
    const currentMessages = messages;
    // Event-granular: each message carries its own event index, so reset/fork cut exactly here
    // (the backend keeps the older turns compacted and rebuilds the cut turn verbatim).
    const own = eventIndexForMessage(currentMessages[messageIndex]);
    if (own != null) return own;

    // Live message not yet persisted (no event index): refetch and align by position — once the
    // turn is on disk the reprojection has the same shape, so the same index resolves.
    const history = await fetchHistory(server, token, sessionId);
    const canonicalMessages = projectHistoryToMessages(history);
    const candidate = canonicalMessages[messageIndex];
    if (candidate != null && candidate.kind === currentMessages[messageIndex].kind) {
      return eventIndexForMessage(candidate);
    }
    return undefined;
  }

  async function handleReset(messageIndex: number) {
    if (waiting || status !== "connected") return;

    const currentMessages = messages;
    setTurnActionBusyIndex(messageIndex);
    try {
      const targetEventIndex = await resolveTurnTargetEventIndex(messageIndex);

      if (targetEventIndex == null) {
        setMessages((prev) => [
          ...prev,
          { kind: "error", detail: t("errors.resetTarget") },
        ]);
        return;
      }

      resetRollbackRef.current = currentMessages;
      // Cut exactly at the clicked message — mid-turn resets keep the bubbles up to here.
      setMessages((prev) => prev.slice(0, messageIndex + 1));
      try {
        await resetToTurn(server, sessionId, targetEventIndex);
        resetRollbackRef.current = null;
      } catch (error) {
        failAction(error);
      }
    } finally {
      setTurnActionBusyIndex(null);
    }
  }

  async function handleFork(messageIndex: number) {
    if (waiting || status !== "connected" || !onForkSession) return;

    setTurnActionBusyIndex(messageIndex);
    try {
      const targetEventIndex = await resolveTurnTargetEventIndex(messageIndex);
      if (targetEventIndex == null) {
        setMessages((prev) => [
          ...prev,
          { kind: "error", detail: t("errors.forkTarget") },
        ]);
        return;
      }

      const forked = await forkSession(server, token, sessionId, {
        eventIndex: targetEventIndex,
        unattended: session?.attributes.unattended ? false : undefined,
      });
      onForkSession(forked);
    } catch (error) {
      setMessages((prev) => [...prev, { kind: "error", detail: errorDetail(error, t) }]);
    } finally {
      setTurnActionBusyIndex(null);
    }
  }

  async function handleWipeSandbox() {
    if (waiting || sandboxPowerAction || wipingSandbox || deletingSession) return;
    if (!window.confirm(t("confirm.wipeSandbox"))) {
      return;
    }
    setWipingSandbox(true);
    try {
      const nextSandbox = await wipeSandbox(server, token, sessionId);
      applySandboxSnapshot(nextSandbox);
    } catch (error) {
      console.error("Failed to wipe sandbox", error);
      setMessages((prev) => [...prev, { kind: "error", detail: errorDetail(error, t) }]);
    } finally {
      setWipingSandbox(false);
    }
  }

  async function handleSandboxPowerAction() {
    if (waiting || sandboxPowerAction || wipingSandbox || deletingSession) return;

    const currentSandbox = sandboxRef.current;
    const shouldStart = shouldShowStartSandbox(currentSandbox);
    if (!shouldStart && !window.confirm(t("confirm.scaleDownSandbox"))) {
      return;
    }

    setSandboxPowerAction(shouldStart ? "starting" : "stopping");
    try {
      if (shouldStart) {
        applySandboxSnapshot(optimisticPendingSandbox(currentSandbox));
        const nextSandbox = await startSandbox(server, token, sessionId);
        applySandboxSnapshot(nextSandbox);
      } else {
        const nextSandbox = await stopSandbox(server, token, sessionId);
        applySandboxSnapshot(nextSandbox);
      }
    } catch (error) {
      console.error(`Failed to ${shouldStart ? "start" : "scale down"} sandbox`, error);
      setMessages((prev) => [...prev, { kind: "error", detail: errorDetail(error, t) }]);
      void refreshSandbox();
    } finally {
      setSandboxPowerAction(null);
    }
  }

  async function handleDeleteSession() {
    if (waiting || sandboxPowerAction || wipingSandbox || deletingSession || !onDeleteSession) return;
    if (
      (session?.message_count ?? 0) > 0
      && !window.confirm(t("confirm.deleteSession"))
    ) {
      return;
    }
    setDeletingSession(true);
    try {
      await onDeleteSession();
    } finally {
      setDeletingSession(false);
    }
  }

  async function handleToggleArchived() {
    if (!session || updatingSessionAttribute || deletingSession) return;

    if (!session.attributes.archived) {
      // Settles only after the undo window, so it doesn't hold the menu's spinner.
      if (canArchiveSession(session)) void onSetSessionArchived(sessionId, true);
      return;
    }

    setUpdatingSessionAttribute("archived");
    try {
      await onSetSessionArchived(sessionId, false);
    } finally {
      setUpdatingSessionAttribute(null);
    }
  }

  async function handleCommitKnowledge() {
    if (!session || session.attributes.private || session.attributes.archived || waiting || savingKnowledge || deletingSession) return;

    setSavingKnowledge(true);
    setKnowledgeNotice(null);
    try {
      const result = await commitSessionKnowledge(server, token, sessionId);
      onSessionUpdate?.(result.session);
      setKnowledgeNotice({
        tone: result.committed ? "success" : "neutral",
        message:
          result.reason
          ?? (result.committed_at ? formatArchiveTimestamp(result.committed_at, locale, t) : t("knowledge.committedToRepo")),
      });
    } catch (error) {
      setKnowledgeNotice({ tone: "error", message: errorDetail(error, t) });
    } finally {
      setSavingKnowledge(false);
    }
  }

  async function handleTogglePrivacy() {
    if (!session || updatingSessionAttribute || deletingSession) return;

    const nextPrivate = !session.attributes.private;
    if (
      nextPrivate
      && session.knowledge_last_committed_at
      && !window.confirm(t("confirm.makePrivate"))
    ) {
      return;
    }

    setUpdatingSessionAttribute("private");
    setKnowledgeNotice(null);
    try {
      const updated = onUpdateSessionAttributes
        ? await onUpdateSessionAttributes(sessionId, { private: nextPrivate })
        : await updateSession(server, token, sessionId, { attributes: { private: nextPrivate } });
      onSessionUpdate?.(updated);
      setKnowledgeNotice({
        tone: "neutral",
        message: nextPrivate
          ? updated.knowledge_last_committed_at
            ? t("knowledge.privateExistingCommits")
            : t("knowledge.privateExcluded")
          : t("knowledge.includedInRepo"),
      });
    } catch (error) {
      setKnowledgeNotice({ tone: "error", message: errorDetail(error, t) });
    } finally {
      setUpdatingSessionAttribute(null);
    }
  }

  async function handleTogglePinned() {
    if (!session || updatingSessionAttribute || deletingSession || !onUpdateSessionAttributes) return;

    setUpdatingSessionAttribute("pinned");
    try {
      const updated = await onUpdateSessionAttributes(sessionId, { pinned: !session.attributes.pinned });
      onSessionUpdate?.(updated);
    } finally {
      setUpdatingSessionAttribute(null);
    }
  }

  async function handleToggleFavorite() {
    if (!session || updatingSessionAttribute || deletingSession || !onUpdateSessionAttributes) return;

    setUpdatingSessionAttribute("favorite");
    try {
      const updated = await onUpdateSessionAttributes(sessionId, { favorite: !session.attributes.favorite });
      onSessionUpdate?.(updated);
    } finally {
      setUpdatingSessionAttribute(null);
    }
  }

  async function handleToggleSessionMode(mode: "ask" | "yolo" | "unattended") {
    if (!session || updatingSessionAttribute || deletingSession || !onUpdateSessionAttributes) return;

    const nextAttributes: SessionAttributesPatch = mode === "ask"
      ? session.attributes.ask_mode
        ? { ask_mode: false }
        : { ask_mode: true, yolo_mode: false }
      : mode === "yolo"
        ? session.attributes.yolo_mode
          ? { yolo_mode: false }
          : { yolo_mode: true, ask_mode: false }
        : { unattended: !session.attributes.unattended };

    if (Object.entries(nextAttributes).every(([key, value]) => session.attributes[key as keyof SessionAttributesPatch] === value)) {
      return;
    }

    setUpdatingSessionAttribute("mode");
    try {
      const updated = await onUpdateSessionAttributes(sessionId, nextAttributes);
      onSessionUpdate?.(updated);
    } finally {
      setUpdatingSessionAttribute(null);
    }
  }

  async function handleUpdateSessionModel(modelType: "agent" | "sentinel", value: string | null) {
    if (!session || updatingSessionModel || waiting || deletingSession || sessionArchived) {
      return;
    }

    const currentAgentValue = session.agent_model_name ?? null;
    const currentSentinelValue = session.sentinel_model_name ?? null;
    const nextAgentValue = !modelsUnlocked || modelType === "agent" ? value : currentAgentValue;
    const nextSentinelValue = !modelsUnlocked || modelType === "sentinel" ? value : currentSentinelValue;
    const patch: { agent_model_name?: string | null; sentinel_model_name?: string | null } = {};

    if (nextAgentValue !== currentAgentValue) {
      patch.agent_model_name = nextAgentValue;
    }
    if (nextSentinelValue !== currentSentinelValue) {
      patch.sentinel_model_name = nextSentinelValue;
    }
    if (Object.keys(patch).length === 0) {
      return;
    }

    setUpdatingSessionModel(modelType);
    setModelUpdateError(null);
    try {
      const updated = await updateSession(server, token, sessionId, patch);
      onSessionUpdate?.(updated);
    } catch (error) {
      setModelUpdateError(errorDetail(error, t));
    } finally {
      setUpdatingSessionModel(null);
    }
  }

  async function handleUpdateSessionBudget(field: SessionBudgetField, value: string | null) {
    const updated = await updateSession(server, token, sessionId, { budget: { [field]: value } });
    onSessionUpdate?.(updated);
  }

  function handleApproval(
    toolCallId: string,
    approved: boolean,
    responseMessage?: string,
  ) {
    const normalizedMessage = normalizedDecisionMessage(responseMessage);
    answerApproval(server, sessionId, toolCallId, approved ? "allow" : "deny", normalizedMessage).catch(showActionError);
    markSessionKnowledgeChanged();
    setMessages((prev) => {
        let request: { tool: string; args: Record<string, unknown> } | null = null;
        const withoutApproval = prev.filter((entry) => {
          if (entry.kind === "approval" && entry.request.tool_call_id === toolCallId) {
            request = { tool: entry.request.tool, args: entry.request.args };
            return false;
          }
          return true;
        });
        if (!approved && request) {
          return applyDeniedApprovalToMessages(
            withoutApproval,
            request,
            normalizedMessage,
          );
        }
        if (approved && request) {
          return applyApprovedApprovalToMessages(withoutApproval, request);
        }
        return withoutApproval;
      });
  }

  function handleEscalation(
    requestId: string,
    decision: EscalationDecision,
    responseMessage?: string,
  ) {
    answerApproval(server, sessionId, requestId, decision, normalizedDecisionMessage(responseMessage)).catch(showActionError);
    markSessionKnowledgeChanged();
    setMessages((prev) =>
      prev.filter(
        (m) =>
          !(
            (m.kind === "domain_access_approval" ||
              m.kind === "git_push_approval") &&
            m.request.request_id === requestId
          ),
      ),
    );
  }

  function handleCredentialEscalation(
    requestId: string,
    decision: EscalationDecision,
    responseMessage?: string,
  ) {
    answerApproval(server, sessionId, requestId, decision, normalizedDecisionMessage(responseMessage)).catch(showActionError);
    markSessionKnowledgeChanged();
    setMessages((prev) =>
      prev.filter(
        (m) =>
          !(
            m.kind === "credential_approval" &&
            m.request.request_id === requestId
          ),
      ),
    );
  }

  function handleCancel() {
    cancelTurn(server, sessionId).catch(showActionError);
  }

  const connected = status === "connected";
  const hasKnowledgeContent = messages.length > 0;
  const hasKnowledgeChanges = sessionHasKnowledgeChanges(session);
  const sessionArchived = session?.attributes.archived ?? false;
  const sessionUnattended = session?.attributes.unattended ?? false;
  const sessionAskMode = session?.attributes.ask_mode ?? false;
  const sessionYoloMode = session?.attributes.yolo_mode ?? false;
  const submittedUserMessageCount = countSubmittedUserMessages(messages);
  const unattendedInputLockBaseline = nextUnattendedInputLockBaseline({
    previousSessionId: previousSessionIdRef.current,
    sessionId,
    previousUnattended: previousSessionUnattendedRef.current,
    sessionUnattended,
    previousBaseline: unattendedInputLockBaselineRef.current,
    submittedUserMessageCount,
  });
  const unattendedInputLocked = isUnattendedInputLocked(
    sessionUnattended,
    submittedUserMessageCount,
    unattendedInputLockBaseline,
  );
  const sessionPrivate = session?.attributes.private ?? false;
  const sessionPinned = session?.attributes.pinned ?? false;
  const sessionFavorite = session?.attributes.favorite ?? false;
  const sessionCanArchive = canArchiveSession(session);
  const canCommitKnowledge = !!session && !sessionPrivate && !sessionArchived && hasKnowledgeContent && hasKnowledgeChanges;
    const showsStartSandbox = shouldShowStartSandbox(sandbox);
    const sandboxActionDisabled = waiting
      || sandboxLoading
      || !!sandboxPowerAction
      || wipingSandbox
      || deletingSession
      || sandbox?.status === "pending";
    const sandboxPowerButtonLabel = sandboxPowerAction === "starting"
      ? t("sandbox.actions.starting")
      : sandboxPowerAction === "stopping"
        ? t("sandbox.actions.scalingDown")
        : sandbox?.status === "pending"
          ? t("sandbox.actions.starting")
        : showsStartSandbox
          ? t("sandbox.actions.start")
          : t("sandbox.actions.scaleDown");
    const archiveStatusLabel = formatArchiveTimestamp(session?.knowledge_last_committed_at, locale, t);
    const knowledgeBadge = knowledgeStatusBadge(session, hasKnowledgeChanges, t);
    const archiveButtonDisabled = !canCommitKnowledge || waiting || savingKnowledge || deletingSession;
    const commitButtonTitle = !hasKnowledgeContent
      ? t("knowledge.commitDisabledNoHistory")
      : session?.knowledge_last_committed_at
        ? hasKnowledgeChanges
          ? archiveStatusLabel
          : t("knowledge.noNewChanges", { status: archiveStatusLabel })
        : undefined;
  const sessionDisplayTitle = session?.title?.trim() || sessionId;
  const source = localizedSessionSourceInfo(session, t);
    const defaultModelLabel = tRoot("commandResult.models.default");
    const agentModelOptions = useMemo(
      () => withSelectedModelOption(availableModelEntries, session?.agent_model_name),
      [availableModelEntries, session?.agent_model_name],
    );
    const sentinelModelOptions = useMemo(
      () => withSelectedModelOption(availableModelEntries, session?.sentinel_model_name),
      [availableModelEntries, session?.sentinel_model_name],
    );
  const latestAutomationRun = session?.latest_automation_run ?? null;
  const latestAutomationData = formatSessionAutomationData(latestAutomationRun?.data);
  const fallbackSourceAutomationId = latestAutomationRun ? null : (session?.owner?.id ?? null);
  const totalCostUsd = session?.total_cost_usd ?? 0;
  const totalEquivalentCostUsd = session?.total_equivalent_cost_usd ?? 0;
  // The equivalent total follows its gauge: shown with a limit or when the session used a subscription.
  const showEquivalentCost = usage?.budget_gauges?.some((gauge) => gauge.key === "equivalent_cost") ?? false;
  const automationLinkClass = "-mx-1 inline-flex items-center gap-1 rounded px-1 font-mono text-xs leading-5 text-foreground transition-colors hover:bg-muted";
  useEffect(() => {
    previousSessionIdRef.current = sessionId;
    previousSessionUnattendedRef.current = sessionUnattended;
    unattendedInputLockBaselineRef.current = unattendedInputLockBaseline;
  }, [sessionId, sessionUnattended, unattendedInputLockBaseline]);

  const renderAutomationSettingsLink = (automationId: string) => {
    if (!onOpenAutomationSettings) {
      return automationId;
    }

    return (
      <button
        type="button"
        onClick={() => onOpenAutomationSettings(automationId)}
        className={automationLinkClass}
      >
        <span>{automationId}</span>
        <ExternalLink className="h-3 w-3 shrink-0 self-center text-muted-foreground" />
      </button>
    );
  };
  const sessionDetailBadges = [
    sessionArchived
      ? { label: t("badges.archived"), icon: Archive }
      : null,
    sessionPinned
      ? { label: t("badges.pinned"), icon: Pin }
      : null,
    sessionFavorite
      ? { label: t("badges.favorite"), icon: Star }
      : null,
  ].filter((value): value is { label: string; icon: typeof Archive } => value !== null);
  const inspectorBadgeClass = "inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-medium";
  const inspectorActionClass = "rounded-md p-1.5 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground disabled:cursor-not-allowed disabled:opacity-50";
  const inspectorPanels: Record<InspectorTab, ReactNode> = {
    session: (
      <>
        <section className="py-4">
          {session ? (
            <p
              title={`${t("session.created")}: ${formatSessionTimestamp(session.created_at, locale, t)}\n${t("session.lastActive")}: ${formatSessionTimestamp(session.last_active, locale, t)}`}
              className="truncate text-xs leading-5 text-muted-foreground"
            >
              <source.icon className="mr-1 inline h-3.5 w-3.5 align-[-0.2em]" />
              {source.label} · {t("session.meta", {
                created: formatRelativeTime(session.created_at, locale, now, tRoot("sidebar.time.justNow")),
                count: session.message_count,
              })}
            </p>
          ) : null}

          {/* Only the facts a session has; with none, the empty list takes no room. */}
          <dl className="mt-3 grid grid-cols-[4.5rem_minmax(0,1fr)] items-start gap-x-3 gap-y-2 text-sm empty:hidden">
            {totalCostUsd > 0 ? (
              <>
                <dt className="text-muted-foreground">{t("session.totalCost")}</dt>
                <dd className="text-foreground">{formatUsd(totalCostUsd, locale)}</dd>
              </>
            ) : null}

            {showEquivalentCost && totalEquivalentCostUsd > 0 ? (
              <>
                <dt className="text-muted-foreground" title={t("budget.equivalentCostHint")}>
                  {t("session.totalEquivalentCost")}
                </dt>
                <dd className="text-foreground">≈ {formatUsd(totalEquivalentCostUsd, locale)}</dd>
              </>
            ) : null}

            {fallbackSourceAutomationId ? (
              <>
                <dt className="text-muted-foreground">{t("session.automation")}</dt>
                <dd className="break-all">{renderAutomationSettingsLink(fallbackSourceAutomationId)}</dd>
              </>
            ) : null}


          </dl>

          <div className="mt-4">
            <SessionOptionSwitches
              items={[
                {
                  key: "private",
                  active: sessionPrivate,
                  disabled: !session || deletingSession || updatingSessionAttribute !== null,
                  onClick: () => void handleTogglePrivacy(),
                },
                {
                  key: "ask_mode",
                  active: sessionAskMode,
                  disabled: !session || deletingSession || !onUpdateSessionAttributes || updatingSessionAttribute !== null,
                  onClick: () => void handleToggleSessionMode("ask"),
                },
                {
                  key: "yolo_mode",
                  active: sessionYoloMode,
                  disabled: !session || deletingSession || !onUpdateSessionAttributes || updatingSessionAttribute !== null,
                  onClick: () => void handleToggleSessionMode("yolo"),
                },
                {
                  key: "unattended",
                  active: sessionUnattended,
                  disabled: !session || deletingSession || !onUpdateSessionAttributes || updatingSessionAttribute !== null,
                  onClick: () => void handleToggleSessionMode("unattended"),
                },
              ]}
            />

            {showDelayedSessionAttributeStatus && updatingSessionAttribute === "private" ? (
              <div className="inline-flex items-center gap-2 pt-2 text-xs text-muted-foreground">
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                <span>{t("session.savingPrivate")}</span>
              </div>
            ) : null}

            {showDelayedSessionAttributeStatus && updatingSessionAttribute === "mode" ? (
              <div className="inline-flex items-center gap-2 pt-2 text-xs text-muted-foreground">
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                <span>{t("session.updatingMode")}</span>
              </div>
            ) : null}
          </div>

          <div className="mt-3 flex flex-wrap gap-2 empty:hidden">
            {sessionDetailBadges.map((badge) => (
              <span
                key={badge.label}
                className={cn(inspectorBadgeClass, "gap-1 bg-muted text-muted-foreground")}
              >
                <badge.icon className="h-3 w-3 shrink-0" />
                {badge.label}
              </span>
            ))}
          </div>
        </section>

        <section className="py-4">
          <div className="flex items-center justify-between gap-2">
            <div className="text-xs font-medium text-muted-foreground">
              {tRoot("automations.fields.models")}
            </div>
            <button
              type="button"
              onClick={() => setModelsUnlocked((current) => !current)}
              aria-pressed={!modelsUnlocked}
              aria-label={modelsUnlocked ? tRoot("automations.fields.modelsUnlinked") : tRoot("automations.fields.modelsLinked")}
              title={modelsUnlocked ? tRoot("automations.fields.modelsUnlinkedHelp") : tRoot("automations.fields.modelsLinkedHelp")}
              className={cn(
                "inline-flex h-7 w-7 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground",
                !modelsUnlocked && "text-primary",
              )}
            >
              {modelsUnlocked ? <Link2Off className="h-3.5 w-3.5" /> : <Link2 className="h-3.5 w-3.5" />}
            </button>
          </div>

          <div className="mt-3 space-y-3">
            <label className="space-y-1.5">
              <span className="text-xs font-medium text-muted-foreground">{tRoot("automations.fields.agentModel")}</span>
              <ModelPicker
                value={session?.agent_model_name}
                entries={agentModelOptions}
                onChange={(value) => void handleUpdateSessionModel("agent", value)}
                disabled={!session || waiting || deletingSession || sessionArchived || updatingSessionModel !== null}
                defaultLabel={defaultModelLabel}
              />
            </label>

            <label className="space-y-1.5">
              <span className="text-xs font-medium text-muted-foreground">{tRoot("automations.fields.sentinelModel")}</span>
              <ModelPicker
                value={session?.sentinel_model_name}
                entries={sentinelModelOptions}
                onChange={(value) => void handleUpdateSessionModel("sentinel", value)}
                disabled={!session || waiting || deletingSession || sessionArchived || updatingSessionModel !== null}
                defaultLabel={defaultModelLabel}
              />
            </label>
          </div>

          {modelUpdateError ? (
            <div className="mt-3 text-xs text-destructive">{modelUpdateError}</div>
          ) : null}
        </section>

        {latestAutomationRun ? (
          <section className="py-4">
            <div className="text-xs font-medium text-muted-foreground">
              {t("automationRun.title")}
            </div>

            <dl className="mt-3 grid grid-cols-[4.5rem_minmax(0,1fr)] items-start gap-x-3 gap-y-2 text-sm">
              <dt className="text-muted-foreground">{t("automationRun.automation")}</dt>
              <dd className="break-all">{renderAutomationSettingsLink(latestAutomationRun.automation_id)}</dd>

              <dt className="text-muted-foreground">{t("automationRun.trigger.label")}</dt>
              <dd className="text-foreground">{formatAutomationTriggerKind(latestAutomationRun.trigger_kind, t)}</dd>

              <dt className="text-muted-foreground">{t("automationRun.ranAt")}</dt>
              <dd className="text-foreground">{formatSessionTimestamp(latestAutomationRun.triggered_at, locale, t)}</dd>

              {latestAutomationRun.cron_expression ? (
                <>
                  <dt className="text-muted-foreground">{t("automationRun.schedule")}</dt>
                  <dd className="break-all font-mono text-xs text-foreground">{latestAutomationRun.cron_expression}</dd>
                </>
              ) : null}
            </dl>

            {latestAutomationData ? (
              <div className="mt-3 space-y-1.5">
                <div className="text-xs font-medium text-muted-foreground">
                  {t("automationRun.data")}
                </div>
                <pre className="overflow-x-auto rounded-lg bg-inset px-3 py-2 font-mono text-xs leading-5 text-foreground whitespace-pre-wrap break-words">
                  {latestAutomationData.value}
                </pre>
              </div>
            ) : null}
          </section>
        ) : null}
      </>
    ),
    usage: (
      <>
        <ChatUsageSection
          state={usageState}
          compaction={{
            server,
            token,
            sessionId,
            disabled: !connected || waiting || sessionArchived,
            onCompact: (focus) => handleSend(focus ? `/compact ${focus}` : "/compact"),
            onUncompact: () => handleSend("/uncompact"),
          }}
        />

        {session ? (
          <SessionBudgetSection
            budget={session.budget}
            gauges={budgetGauges}
            disabled={deletingSession || sessionArchived}
            onSave={handleUpdateSessionBudget}
          />
        ) : null}
      </>
    ),
    environment: (
      <>
        <section className="py-4">
          <div className="flex items-start justify-between gap-2">
            <div className="text-xs font-medium text-muted-foreground">
              {t("sandbox.title")}
            </div>
            <div className="flex shrink-0 items-center gap-1">
              <button
                onClick={() => void handleSandboxPowerAction()}
                disabled={sandboxActionDisabled || sessionArchived}
                title={sandboxPowerButtonLabel}
                className={inspectorActionClass}
              >
                {sandboxPowerAction ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : showsStartSandbox ? (
                  <Play className="h-3.5 w-3.5" />
                ) : (
                  <Square className="h-3.5 w-3.5" />
                )}
              </button>
              <button
                onClick={() => void handleWipeSandbox()}
                disabled={waiting || !!sandboxPowerAction || wipingSandbox || deletingSession || sessionArchived}
                title={t("sandbox.actions.reset")}
                className={inspectorActionClass}
              >
                {wipingSandbox ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <RotateCcw className="h-3.5 w-3.5" />
                )}
              </button>
            </div>
          </div>
          <div className="mt-2 space-y-1">
            <div className="flex min-w-0 items-center gap-2 text-sm font-medium text-foreground">
              <span
                className={cn(
                  "h-2 w-2 shrink-0 rounded-full",
                  sandboxLoading
                    ? "animate-pulse bg-warning"
                    : sandbox
                      ? sandboxStatusIndicatorClass(sandbox.status)
                      : "bg-muted-foreground/40",
                )}
              />
              <span className="truncate">
                {sandboxLoading
                  ? t("sandbox.refreshing")
                  : sandbox
                    ? t(`sandbox.status.${sandboxStatusKey(sandbox.status)}`)
                    : t("sandbox.checking")}
              </span>
            </div>
            <div className="text-xs text-muted-foreground">
              {sandboxStorageLabel(
                sandbox,
                t,
                sandbox?.status === "running" ? (sandboxStats?.stats.latest?.disk_bytes ?? null) : null,
              )}
            </div>
            {sandboxIdentifier(sandbox) ? (
              <div className="flex min-w-0 items-center gap-2 text-xs text-muted-foreground">
                <span>{t("sandbox.fields.id")}</span>
                <span className="break-all font-mono text-foreground">{sandboxIdentifier(sandbox)}</span>
              </div>
            ) : null}
          </div>
          <SandboxStatsSection
            state={sandboxStats}
            range={sandboxStatsRange}
            onRangeChange={setSandboxStatsRange}
            running={sandbox?.status === "running"}
          />
          <div className="mt-4">
            <SandboxGitControls
              server={server}
              token={token}
              sessionId={sessionId}
              disabled={waiting || !!sandboxPowerAction || wipingSandbox || deletingSession}
              refreshKey={sandbox?.status}
            />
          </div>
        </section>

        <section className="py-4">
          <div className="flex items-start justify-between gap-2">
            <div className="text-xs font-medium text-muted-foreground">
              {t("knowledge.title")}
            </div>
            <button
              onClick={() => void handleCommitKnowledge()}
              disabled={archiveButtonDisabled}
              title={commitButtonTitle ?? t("knowledge.commit")}
              className={inspectorActionClass}
            >
              {savingKnowledge ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Save className="h-3.5 w-3.5" />
              )}
            </button>
          </div>
          <div className="mt-2 flex min-w-0 flex-wrap items-center gap-2 text-xs text-muted-foreground">
            <span
              className={cn(
                inspectorBadgeClass,
                "gap-1",
                knowledgeBadge.className,
              )}
            >
              <knowledgeBadge.icon className="h-3 w-3 shrink-0" />
              {knowledgeBadge.label}
            </span>
            <span className="truncate">{archiveStatusLabel}</span>
          </div>
          {session?.knowledge_last_archive_path ? (
            <Link
              href={knowledgeBrowseHref(session.knowledge_last_archive_path)}
              title={t("knowledge.openInBrowser")}
              className="mt-2 block break-all rounded-sm font-mono text-xs text-muted-foreground underline-offset-2 transition-colors hover:text-foreground hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              {session.knowledge_last_archive_path}
            </Link>
          ) : null}
          {knowledgeNotice ? (
            <div
              className={cn(
                "mt-2 text-xs",
                knowledgeNotice.tone === "error"
                  ? "text-destructive"
                  : knowledgeNotice.tone === "success"
                    ? "text-success"
                    : "text-muted-foreground",
              )}
            >
              {knowledgeNotice.message}
            </div>
          ) : null}
        </section>
      </>
    ),
    content: (
      <>
        <ChatMemorySection
          sessionId={sessionId}
          state={memoryState}
          open={memoryOpen}
          onOpenChange={setMemoryOpen}
          onSourceNavigate={() => setMobileInspectorOpen(false)}
        />

        <SessionArtifactsSection artifacts={artifacts} />
      </>
    ),
  };
  const inspectorTabs = <InspectorTabs tabs={visibleTabs} value={shownTab} onChange={selectInspectorTab} />;
  const inspectorPanel = (
    <div role="tabpanel" aria-label={t(`inspector.tabs.${shownTab}`)} className="divide-y divide-border">
      {inspectorPanels[shownTab]}
    </div>
  );

  return (
    <div className="flex h-full min-h-0 flex-1 flex-col overflow-clip">
      {/* Status bar */}
      {status !== "connected" && (
        <div className="flex items-center gap-2 border-b border-border px-4 py-2 text-xs text-muted-foreground">
          <span
            className={`h-1.5 w-1.5 rounded-full ${status === "connecting" ? "bg-warning animate-pulse" : "bg-destructive"}`}
          />
          {status === "connecting" ? t("status.connecting") : t("status.disconnected")}
        </div>
      )}

      <div className={cn("min-h-0 flex flex-1 flex-col", inspectorOpen && "lg:grid lg:grid-cols-[minmax(0,1fr)_22rem]")}>
        <div className="min-h-0 flex flex-1 flex-col">
          <SessionHeader
            sessionId={sessionId}
            title={session?.title}
            badge={session?.owner ? <OwnerBadge owner={session.owner} onOpen={onOpenAutomationSettings} /> : null}
            idAccessory={<SandboxHeaderStatus sandbox={sandbox} t={t} />}
          >
            {session && onMoveSession ? <MoveSessionButton session={session} onMove={onMoveSession} /> : null}
            <SessionMenu
              sessionId={sessionId}
              pinned={sessionPinned}
              favorite={sessionFavorite}
              archived={sessionArchived}
              canArchive={sessionCanArchive}
              attributesDisabled={!session || !!updatingSessionAttribute || deletingSession || !onUpdateSessionAttributes}
              deleteDisabled={waiting || !!sandboxPowerAction || wipingSandbox || deletingSession || !onDeleteSession}
              busy={!!updatingSessionAttribute || deletingSession}
              onTogglePinned={() => void handleTogglePinned()}
              onToggleFavorite={() => void handleToggleFavorite()}
              onToggleArchived={() => void handleToggleArchived()}
              onDelete={() => void handleDeleteSession()}
            />
            <button
              type="button"
              onClick={() => showInspector(!inspectorOpen)}
              aria-pressed={inspectorOpen}
              aria-label={inspectorOpen ? t("inspector.hide") : t("inspector.show")}
              title={inspectorOpen ? t("inspector.hide") : t("inspector.show")}
              className={cn(
                "hidden h-9 w-9 items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring lg:inline-flex",
                inspectorOpen && "text-primary",
              )}
            >
              {inspectorOpen ? <PanelRightClose className="h-4 w-4" /> : <PanelRightOpen className="h-4 w-4" />}
            </button>
            <button
              type="button"
              onClick={() => setMobileInspectorOpen(true)}
              className="inline-flex items-center gap-2 rounded-lg border border-border bg-background px-3 py-2 text-sm font-medium hover:bg-muted lg:hidden"
            >
              <Settings2 className="h-4 w-4" />
              {t("mobile.details")}
            </button>
          </SessionHeader>

          <div
            ref={scrollRef}
            onScroll={handleScroll}
            className="min-h-0 flex-1 overflow-y-auto px-4 pt-4 pb-6"
          >
            <div className="session-chat-content mx-auto max-w-3xl space-y-3">
              {loadingHistory && (
                <div className="flex justify-center py-8">
                  <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
                </div>
              )}
              {!loadingHistory && messages.length === 0 && (
                <div className="flex flex-col items-center justify-center py-16 text-center">
                  <p className="text-lg font-medium text-foreground/80">{agentName}</p>
                  <p className="mt-1 text-sm text-muted-foreground">
                    {connected
                      ? t("empty.start")
                      : t("empty.connectingSession")}
                  </p>
                </div>
              )}
              {(() => {
                const references = artifactReferences(messages);
                const renderMessage = (i: number) => {
                  const msg = messages[i];
                  // Event-granular: fork/reset cut exactly at this message (mid-turn included).
                  // Retry still re-runs the latest turn.
                  const actionable = isTurnActionMessage(msg);
                  const enclosingTerminal = enclosingTurnTerminalMessageIndex(messages, i);
                  // A persisted/completed message can be a cut target; its event index is resolved
                  // (refetched if a freshly-finished turn hasn't been reprojected) when acted on.
                  const inHistory =
                    typeof eventIndexForMessage(msg) === "number" || enclosingTerminal != null;
                  const canFork = actionable && inHistory;
                  // Resetting the very last bubble removes nothing — offer it only with a tail to drop.
                  const canReset = canFork && i < messages.length - 1;
                  const inLatestTurn = actionable && enclosingTerminal === latestTerminalIndex;
                  // A failed turn keeps its tool calls in the history, so its error row continues from
                  // there; rerunning it from scratch stays available as Retry on its user bubble.
                  const canContinue = inLatestTurn && msg.kind === "error";
                  const canRetry = inLatestTurn && !canContinue;
                  return (
                    <div key={i} data-event-index={anchorEventIndex(msg)} className="rounded-lg">
                      <Message
                        message={msg}
                        server={server}
                        sessionId={sessionId}
                        activeLlmActivity={llmActivity}
                        streamingActivity={i === streamingCall ? llmActivity : null}
                        artifactReference={references.get(i)}
                        canFork={canFork}
                        canRetry={canRetry}
                        canContinue={canContinue}
                        canReset={canReset}
                        actionDisabled={turnActionsDisabled}
                        onApproval={handleApproval}
                        onEscalation={handleEscalation}
                        onCredentialApproval={handleCredentialEscalation}
                        onFork={canFork ? () => void handleFork(i) : undefined}
                        onRetry={canRetry ? handleRetry : undefined}
                        onContinue={canContinue ? handleContinue : undefined}
                        onReset={canReset ? () => void handleReset(i) : undefined}
                      />
                    </div>
                  );
                };
                return groupRenderItems(messages).map((item) =>
                  item.type === "message" ? (
                    renderMessage(item.index)
                  ) : (
                    <div key={`g-${item.start}`} data-event-index={anchorEventIndex(messages[item.start])} className="rounded-lg">
                      <ToolCallGroup
                        items={item.indices.map((j) => messages[j])}
                        inProgress={item.inProgress}
                      >
                        {item.indices.map((j) => renderMessage(j))}
                      </ToolCallGroup>
                    </div>
                  ),
                );
              })()}
              {waiting && <WaitingIndicator activity={llmActivity} step={step} awaitsUser={awaitsUser} hidden={streamingCall !== -1} />}
              <div ref={bottomRef} />
            </div>
          </div>

          <ChatInput
            sessionId={sessionId}
            onSend={handleSend}
            onCancel={handleCancel}
            onInterrupt={handleInterrupt}
            connected={connected}
            disabled={unattendedInputLocked}
            disabledPlaceholder={t("inputDisabled.unattended")}
            agentName={agentName}
            waiting={waiting}
            queue={queue}
            onRecall={sessionArchived ? undefined : handleRecall}
            onSendNow={sessionArchived ? undefined : handleSendNow}
            notice={
              sessionArchived
                ? { icon: Archive, message: t("archivedNotice") }
                : recallTooLate
                  ? { icon: Clock, message: t("recallTooLate") }
                  : null
            }
            commands={SHORTHANDS}
            availableModelEntries={availableModelEntries}
            usage={usage}
            onShowUsage={showUsageSection}
            sandboxRunning={sandbox?.status === "running"}
            uploadFile={uploadFile}
          />
        </div>

        {inspectorOpen ? (
          <aside className="hidden min-h-0 flex-col bg-surface lg:flex">
            <div className="px-4 pt-3">{inspectorTabs}</div>
            {/* Keyed by tab, so a new tab (or a jump to one) starts at its top. */}
            <div key={shownTab} className="min-h-0 flex-1 overflow-y-auto px-4">{inspectorPanel}</div>
          </aside>
        ) : null}
      </div>

      {mobileInspectorOpen ? (
        <div className="fixed inset-0 z-40 lg:hidden">
          <div
            className="absolute inset-0 bg-black/30 backdrop-blur-[1px]"
            onClick={() => setMobileInspectorOpen(false)}
          />
          <div className="absolute inset-x-0 bottom-0 flex max-h-[85vh] min-h-0 flex-col overflow-hidden rounded-t-3xl border border-border bg-background shadow-2xl">
            <div
              className="border-b border-border"
              onTouchStart={handleMobileInspectorTouchStart}
              onTouchEnd={handleMobileInspectorTouchEnd}
            >
              <div className="flex justify-center px-4 pt-2 pb-1.5">
                <span className="h-1.5 w-12 rounded-full bg-border/80" />
              </div>
              <div className="flex items-start justify-between gap-3 px-4 py-2.5">
                <div className="min-w-0">
                  <div className="text-sm font-semibold text-foreground">{t("mobile.details")}</div>
                  <div className="truncate text-xs text-muted-foreground">
                    {session?.title?.trim() ? <EmojiText text={sessionDisplayTitle} /> : sessionDisplayTitle}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => setMobileInspectorOpen(false)}
                  className="rounded-lg border border-border bg-background px-2.5 py-1.5 text-sm font-medium hover:bg-muted"
                >
                  {t("mobile.done")}
                </button>
              </div>
            </div>
            <div className="px-4 pt-3">{inspectorTabs}</div>
            <div key={shownTab} className="min-h-0 flex-1 overflow-y-auto px-4 pb-[max(1.5rem,calc(env(safe-area-inset-bottom)+0.75rem))]">
              {inspectorPanel}
            </div>
          </div>
        </div>
      ) : null}

    </div>
  );
}
