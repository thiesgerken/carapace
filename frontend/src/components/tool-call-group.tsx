"use client";

import { useTranslations } from "next-intl";
import { useState } from "react";
import { ChevronRight, Layers } from "lucide-react";
import type { ReactNode } from "react";
import { isUserWait, runningStep, toolCallActivity, toolCallStatus } from "@/lib/tool-call-status";
import type { ChatMessage } from "@/lib/types";
import { cn } from "@/lib/utils";
import { ToolActivityText } from "./tool-activity-text";
import { StepLabel } from "./tool-call-badge";

interface ToolCallGroupProps {
  /** The grouped tool_call / thinking messages, for summary counting. */
  items: ChatMessage[];
  /** Pre-rendered child rows, shown when expanded. */
  children: ReactNode;
  /** Run still active (last message in the conversation) → start expanded. */
  inProgress: boolean;
}

export type RenderItem =
  | { type: "message"; index: number }
  | { type: "group"; start: number; indices: number[]; inProgress: boolean };

function isToolish(m: ChatMessage): boolean {
  // Deliveries must stay visible when the surrounding activity collapses.
  return (m.kind === "tool_call" && m.tool !== "send_file" && m.tool !== "show_artifact") || m.kind === "thinking" || m.kind === "thinking_streaming";
}

/**
 * Group maximal runs of tool/thinking messages. A run becomes a collapsible group only when it has
 * ≥2 items and contains ≥1 tool_call; otherwise its items render individually. A group that reaches
 * the end of the list is still in progress (rendered expanded).
 */
export function groupRenderItems(messages: ChatMessage[]): RenderItem[] {
  const items: RenderItem[] = [];
  let i = 0;
  while (i < messages.length) {
    if (!isToolish(messages[i])) {
      items.push({ type: "message", index: i });
      i++;
      continue;
    }
    const start = i;
    const indices: number[] = [];
    while (i < messages.length && isToolish(messages[i])) {
      indices.push(i);
      i++;
    }
    const hasToolCall = indices.some((j) => messages[j].kind === "tool_call");
    if (indices.length >= 2 && hasToolCall) {
      items.push({ type: "group", start, indices, inProgress: i >= messages.length });
    } else {
      for (const j of indices) items.push({ type: "message", index: j });
    }
  }
  return items;
}

interface ToolCallLike {
  tool: string;
  args: Record<string, unknown>;
}

/** All tool calls in the run that ran or run, including ones nested as children rows. */
function flattenToolCalls(items: ChatMessage[]): ToolCallLike[] {
  const out: ToolCallLike[] = [];
  for (const m of items) {
    if (m.kind !== "tool_call" || m.notRun) continue;
    out.push({ tool: m.tool, args: m.args });
    for (const c of m.children ?? []) out.push({ tool: c.tool, args: c.args });
  }
  return out;
}

function distinctPathCount(
  calls: ToolCallLike[],
  tool: string,
): { calls: number; files: number } {
  let count = 0;
  const paths = new Set<string>();
  for (const c of calls) {
    if (c.tool !== tool) continue;
    count++;
    const p = c.args.path;
    if (typeof p === "string" && p.length > 0) paths.add(p);
  }
  return { calls: count, files: paths.size || count };
}

function buildSummary(
  items: ChatMessage[],
  inProgress: boolean,
  t: (key: string, values?: Record<string, number>) => string,
): string {
  const tense = inProgress ? "present" : "past";
  const calls = flattenToolCalls(items);
  const exec = calls.filter((c) => c.tool === "exec").length;
  const read = distinctPathCount(calls, "read");
  const write = distinctPathCount(calls, "write");
  const edit = distinctPathCount(calls, "str_replace");
  const skill = calls.filter((c) => c.tool === "read_skill").length;
  const counted = new Set([
    "exec",
    "read",
    "write",
    "str_replace",
    "read_skill",
  ]);
  const other = calls.filter((c) => !counted.has(c.tool)).length;

  const parts: string[] = [];
  if (exec > 0) parts.push(t(`${tense}.exec`, { count: exec }));
  if (read.calls > 0) parts.push(t(`${tense}.read`, { count: read.files }));
  if (write.calls > 0) parts.push(t(`${tense}.write`, { count: write.files }));
  if (edit.calls > 0) parts.push(t(`${tense}.edit`, { count: edit.files }));
  if (skill > 0) parts.push(t(`${tense}.skill`, { count: skill }));
  if (other > 0) parts.push(t(`${tense}.other`, { count: other }));
  const notRun = items.filter((m) => m.kind === "tool_call" && m.notRun).length;
  if (notRun > 0) parts.push(t("notRun", { count: notRun }));

  const joined = parts.join(", ");
  if (joined.length === 0) return t("empty");
  return joined.charAt(0).toUpperCase() + joined.slice(1);
}

export function ToolCallGroup({
  items,
  children,
  inProgress,
}: ToolCallGroupProps) {
  const t = useTranslations("toolCallGroup");
  // Until the user toggles, follow inProgress (collapse when the run finishes).
  const [override, setOverride] = useState<boolean | null>(null);
  const open = override ?? inProgress;

  // Collapsed, the header is the only place that says what the group is waiting for.
  const step = open ? null : runningStep(items);
  let hasRunning = false;
  let hasChecking = false;
  let hasPreparing = false;
  if (inProgress) {
    for (const item of items) {
      if (item.kind !== "tool_call" || !item.loading || item.notRun) continue;
      const activity = toolCallActivity(item, toolCallStatus(item.runningSpans));
      if (activity === "checking") hasChecking = true;
      if (activity === "running") {
        if (item.argsText != null) hasPreparing = true;
        else hasRunning = true;
      }
    }
  }
  const checking = !open && (step?.kind === "sentinel" || (!step && hasChecking && !hasRunning && !hasPreparing));
  const animateSummary = (hasRunning || hasPreparing) && !checking && !(step && isUserWait(step));
  const summary = hasPreparing && !hasRunning && !hasChecking
    ? t("preparing")
    : buildSummary(items, inProgress, t);

  return (
    <div className="my-1 w-full min-w-0">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOverride(!open)}
        className={cn(
          "flex w-full min-w-0 items-center gap-1.5 rounded-md px-2 py-1 text-xs text-left",
          "text-muted-foreground hover:bg-accent transition-colors",
          open && "bg-accent",
        )}
      >
        <ChevronRight
          className={cn(
            "h-3 w-3 shrink-0 transition-transform",
            open && "rotate-90",
          )}
        />
        <Layers className="h-3 w-3 shrink-0 text-foreground/65 dark:text-foreground/70" />
        <span className="min-w-0 flex-1 overflow-hidden text-ellipsis whitespace-nowrap font-medium text-foreground/75 dark:text-foreground/80">
          {checking && <><ToolActivityText activity="checking">{t("checking")}</ToolActivityText>{" · "}</>}
          <ToolActivityText activity={animateSummary ? "running" : undefined}>{summary}</ToolActivityText>
          {step && !checking && (
            <span className="font-normal text-muted-foreground">
              {" · "}
              <StepLabel step={step} />
            </span>
          )}
        </span>
      </button>

      {open && (
        <div className="ml-3 mt-0.5 border-l border-border/80 pl-3">
          {children}
        </div>
      )}
    </div>
  );
}
