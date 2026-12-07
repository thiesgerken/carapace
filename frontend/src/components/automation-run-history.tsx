"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { ChartGantt, Loader2 } from "lucide-react";
import { useTranslations } from "next-intl";
import type { AutomationRunListener } from "@/components/app-shell-context";
import { formatRunCost, RunOutcomeIcon, RunStrip, runCostTitle } from "@/components/automation-card";
import { AutomationIcon } from "@/components/automation-icon";
import { EmojiText } from "@/components/emoji-text";
import { useAppLocale } from "@/components/locale-provider";
import { turnTimelineHref } from "@/components/message";
import { useSessionEmojiStyle } from "@/hooks/use-session-emoji-style";
import { listAutomationRuns } from "@/lib/api";
import { splitLeadingEmoji } from "@/lib/emoji";
import { formatAbsoluteTime, formatRelativeTime } from "@/lib/format-time";
import type { Automation, AutomationRun } from "@/lib/types";
import { cn } from "@/lib/utils";

/** Runs per page of the history. */
export const RUN_PAGE = 20;

interface RunPages {
  runs: AutomationRun[];
  cursor: string | null;
  hasMore: boolean;
}

/** *runs* with *run* in its place, or added on top as the newest one. */
export function upsertRun(runs: AutomationRun[], run: AutomationRun): AutomationRun[] {
  const index = runs.findIndex((entry) => entry.id === run.id);
  return index === -1 ? [run, ...runs] : runs.with(index, run);
}

/** *page* after *loaded*, without the runs a notice already put on top. */
function appendRuns(loaded: AutomationRun[], page: AutomationRun[]): AutomationRun[] {
  const known = new Set(loaded.map((run) => run.id));
  return [...loaded, ...page.filter((run) => !known.has(run.id))];
}

/** A queue wait shorter than this is the trigger reaching the session, not waiting behind a turn. */
const NOTABLE_WAIT_SECONDS = 5;

type HistoryT = ReturnType<typeof useTranslations<"automations.history">>;

/** Seconds from *from* to *to*, or null when either is missing. */
function secondsBetween(from: string | null, to: string | null): number | null {
  if (!from || !to) return null;
  const seconds = Math.round((Date.parse(to) - Date.parse(from)) / 1000);
  return Number.isNaN(seconds) ? null : Math.max(0, seconds);
}

/** "1 min 12 s", "45 s". */
function formatSeconds(seconds: number, t: HistoryT): string {
  return seconds < 60 ? t("seconds", { seconds }) : t("minutes", { minutes: Math.floor(seconds / 60), seconds: seconds % 60 });
}

/**
 * The automation's runs: its 30-day totals, the strip of its latest runs, and every run newest first as a row like the
 * sidebar's sessions. Run notices upsert rows while the page is open, and a session's new title reaches its runs.
 */
export function AutomationRunHistory({
  server,
  token,
  automation,
  now,
  subscribeAutomationRuns,
}: {
  server: string;
  token: string;
  automation: Automation;
  now: number;
  subscribeAutomationRuns: (listener: AutomationRunListener) => () => void;
}) {
  const t = useTranslations("automations");
  const tHistory = useTranslations("automations.history");
  const { locale } = useAppLocale();
  const [pages, setPages] = useState<RunPages | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loadRequest, setLoadRequest] = useState(0);
  const automationId = automation.id;

  useEffect(() => {
    let cancelled = false;
    listAutomationRuns(server, token, automationId, { limit: RUN_PAGE })
      .then((page) => {
        if (!cancelled) setPages({ runs: page.items, cursor: page.next_cursor ?? null, hasMore: page.has_more });
      })
      .catch((loadError: unknown) => {
        if (!cancelled) setError(loadError instanceof Error ? loadError.message : String(loadError));
      });
    return () => {
      cancelled = true;
    };
  }, [automationId, loadRequest, server, token]);

  useEffect(
    () =>
      subscribeAutomationRuns({
        onRun: ({ run }) => {
          if (run.automation_id !== automationId) return;
          setPages((current) => (current ? { ...current, runs: upsertRun(current.runs, run) } : current));
        },
        // The title comes after the run's turn, without a run notice of its own.
        onSession: ({ session_id: sessionId, title = null }) =>
          setPages((current) =>
            current?.runs.some((run) => run.session_id === sessionId && run.session_title !== title)
              ? { ...current, runs: current.runs.map((run) => (run.session_id === sessionId ? { ...run, session_title: title } : run)) }
              : current,
          ),
        onResync: () => setLoadRequest((request) => request + 1),
      }),
    [automationId, subscribeAutomationRuns],
  );

  const loadMore = useCallback(() => {
    if (!pages?.cursor || loadingMore) return;
    setLoadingMore(true);
    listAutomationRuns(server, token, automationId, { limit: RUN_PAGE, cursor: pages.cursor })
      .then((page) =>
        setPages((current) =>
          current
            ? { runs: appendRuns(current.runs, page.items), cursor: page.next_cursor ?? null, hasMore: page.has_more }
            : current,
        ))
      .catch((loadError: unknown) => setError(loadError instanceof Error ? loadError.message : String(loadError)))
      .finally(() => setLoadingMore(false));
  }, [automationId, loadingMore, pages, server, token]);

  const totals = automation.summary.last_30_days;
  return (
    <section aria-labelledby="automation-runs" className="flex flex-col gap-4">
      <div>
        <h2 id="automation-runs" className="text-[15px] font-semibold">{t("detail.sections.runs")}</h2>
        <p className="mt-0.5 text-xs text-muted-foreground">{tHistory("last30Days")}</p>
      </div>
      <dl className="grid grid-cols-3 gap-2">
        <Stat label={tHistory("runs")} value={String(totals.runs)} />
        <Stat label={tHistory("failed")} value={String(totals.failed)} className={totals.failed > 0 ? "text-destructive" : undefined} />
        <Stat label={tHistory("cost")} value={formatRunCost(totals, locale)} title={runCostTitle(totals, locale, t)} />
      </dl>
      {automation.summary.recent_runs.length > 0 ? <RunStrip runs={automation.summary.recent_runs} /> : null}
      {error ? <p role="alert" className="text-sm text-destructive">{error}</p> : null}
      {pages === null ? (
        error ? null : <Loader2 className="h-4 w-4 animate-spin text-muted-foreground" aria-label={t("loading")} />
      ) : pages.runs.length === 0 ? (
        <p className="text-sm text-muted-foreground">{t("sections.noInvocations")}</p>
      ) : (
        <ul className="flex flex-col rounded-xl bg-inset p-1.5">
          {pages.runs.map((run) => (
            <RunRow key={run.id} run={run} automation={automation} now={now} />
          ))}
        </ul>
      )}
      {pages?.hasMore ? (
        <button
          type="button"
          disabled={loadingMore}
          onClick={loadMore}
          className="-mt-1 inline-flex w-fit items-center gap-2 rounded-lg px-2 py-1.5 text-sm text-primary transition-colors hover:bg-primary/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
        >
          {loadingMore ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" /> : null}
          {t("sections.loadMoreInvocations")}
        </button>
      ) : null}
    </section>
  );
}

function Stat({ label, value, title, className }: { label: string; value: string; title?: string; className?: string }) {
  return (
    <div className="min-w-0" title={title}>
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className={cn("truncate text-xl font-semibold tabular-nums", className)}>{value}</dd>
    </div>
  );
}

/**
 * A run as a session row: the session title's emoji in its column, the title, then how it was triggered, when, how long
 * it took and its cost. A persistent session's runs all share one title, so there the time leads instead. The whole
 * row opens the session; the timeline icon opens the run's turn.
 */
function RunRow({ run, automation, now }: { run: AutomationRun; automation: Automation; now: number }) {
  const t = useTranslations("automations");
  const tHistory = useTranslations("automations.history");
  const { locale } = useAppLocale();
  const emojiStyle = useSessionEmojiStyle();
  // Per run: runs from before a switch of the session mode keep their own layout.
  const persistent = run.session_id === automation.persistent_session_id;
  const title = splitLeadingEmoji(run.session_title ?? "");
  const took = secondsBetween(run.started_at, run.ended_at);
  const waited = secondsBetween(run.triggered_at, run.started_at);
  const time = (
    <span
      title={[
        formatAbsoluteTime(run.triggered_at, locale),
        ...(run.started_at ? [tHistory("startedAt", { time: formatAbsoluteTime(run.started_at, locale) })] : []),
      ].join("\n")}
    >
      {formatRelativeTime(run.triggered_at, locale, now, t("card.justNow"))}
    </span>
  );
  const facts = [
    <span key="kind">{t(`history.kind.${run.trigger_kind}`)}</span>,
    ...(persistent ? [] : [<span key="time">{time}</span>]),
    ...(took === null ? [] : [<span key="took">{formatSeconds(took, tHistory)}</span>]),
    ...(waited !== null && waited >= NOTABLE_WAIT_SECONDS
      ? [<span key="waited">{tHistory("waited", { duration: formatSeconds(waited, tHistory) })}</span>]
      : []),
    ...(run.cost ? [<span key="cost" title={runCostTitle(run.cost, locale, t)}>{formatRunCost(run.cost, locale)}</span>] : []),
  ];
  return (
    <li className="relative flex items-center gap-2.5 rounded-lg px-2 py-1.5 transition-colors hover:bg-background/60">
      {persistent ? null : (
        // Centred on the two lines (20 + 2 + 16 px), like the sidebar's emoji column.
        <span aria-hidden="true" className="flex h-[38px] w-7 shrink-0 items-center justify-center text-[23px] leading-none">
          {title.emoji === null ? null : emojiStyle === "mono" ? <AutomationIcon icon={title.emoji} size={24} /> : <EmojiText text={title.emoji} />}
        </span>
      )}
      <div className="min-w-0 flex-1">
        <Link
          href={`/?session=${encodeURIComponent(run.session_id)}`}
          title={persistent ? undefined : run.session_title ?? undefined}
          className="block truncate text-sm leading-5 font-medium after:absolute after:inset-0 after:rounded-lg focus-visible:outline-none focus-visible:after:ring-2 focus-visible:after:ring-ring"
        >
          {persistent ? time : run.session_title ? <EmojiText text={title.text} /> : automation.name}
        </Link>
        <p className="mt-0.5 truncate text-xs leading-4 text-muted-foreground">
          {facts.flatMap((fact, index) => (index ? [" · ", fact] : [fact]))}
        </p>
      </div>
      {run.turn_id ? (
        <Link
          href={turnTimelineHref(run.session_id, run.turn_id)}
          aria-label={tHistory("turnTimeline")}
          title={tHistory("turnTimeline")}
          className="relative z-10 inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-background hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <ChartGantt className="h-4 w-4" aria-hidden="true" />
        </Link>
      ) : null}
      <RunOutcomeIcon outcome={run.outcome} />
    </li>
  );
}
