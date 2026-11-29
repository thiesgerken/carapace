"use client";

import { useLocale, useTranslations } from "next-intl";
import { useEffect, useState } from "react";

import { fetchSandboxStats } from "@/lib/api";
import type { SandboxStats, SandboxStatsSample, SandboxStatsWindow } from "@/lib/types";
import { cn, formatBytes } from "@/lib/utils";

/** The server samples every 10 s, so polling faster shows nothing new. */
const POLL_INTERVAL_MS = 10_000;

export const SANDBOX_STATS_WINDOWS: SandboxStatsWindow[] = ["10m", "1h", "24h"];

const WINDOW_MS: Record<SandboxStatsWindow, number> = {
  "10m": 10 * 60_000,
  "1h": 60 * 60_000,
  "24h": 24 * 60 * 60_000,
};

/** Samples further apart than this break the line, so a scaled-down sandbox shows as a gap. */
const GAP_MS: Record<SandboxStatsWindow, number> = {
  "10m": 25_000,
  "1h": 25_000,
  "24h": 150_000,
};

// The graphs scale to the range's peak, since the limits are in the text. The floors keep an idle sandbox's
// noise from filling the height.
const CPU_SCALE_FLOOR_PERCENT = 5;
const MEMORY_SCALE_FLOOR_BYTES = 64 * 1024 ** 2;
const PEAK_HEADROOM = 1.1;

const VIEW_WIDTH = 300;
const VIEW_HEIGHT = 40;

export interface SandboxStatsState {
  stats: SandboxStats;
  /** When the stats arrived: the right edge of the graphs. */
  fetchedAt: number;
}

/**
 * The session's sandbox stats over *range*, polled while `enabled`. The inspector renders its panel twice
 * (desktop column and mobile sheet), so the caller holds the data. A range switch keeps the previous
 * range's stats showing until the new ones arrive; another session's never show.
 */
export function useSandboxStats(
  server: string,
  token: string,
  sessionId: string,
  range: SandboxStatsWindow,
  enabled: boolean,
): SandboxStatsState | null {
  const [outcome, setOutcome] = useState<(SandboxStatsState & { sessionId: string }) | null>(null);

  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    const load = () => {
      if (document.hidden) return;
      fetchSandboxStats(server, token, sessionId, range)
        .then((stats) => {
          if (!cancelled) setOutcome({ sessionId, stats, fetchedAt: Date.now() });
        })
        .catch((error: unknown) => {
          if (!cancelled) console.error("Failed to load sandbox stats", error);
        });
    };
    load();
    const timer = setInterval(load, POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [server, token, sessionId, range, enabled]);

  return outcome?.sessionId === sessionId ? outcome : null;
}

/** The area and line paths of each unbroken run of samples, scaled into the sparkline's view box. */
export function sparklinePaths(
  samples: SandboxStatsSample[],
  value: (sample: SandboxStatsSample) => number,
  { start, end, max, gapMs }: { start: number; end: number; max: number; gapMs: number },
): { area: string; line: string }[] {
  const runs: { x: number; y: number }[][] = [];
  let previousT: number | null = null;
  for (const sample of samples) {
    const t = Date.parse(sample.t);
    if (previousT === null || t - previousT > gapMs) runs.push([]);
    previousT = t;
    const x = ((t - start) / (end - start)) * VIEW_WIDTH;
    const y = VIEW_HEIGHT - (Math.min(value(sample), max) / max) * VIEW_HEIGHT;
    runs[runs.length - 1].push({ x: round(x), y: round(y) });
  }
  return runs.map((points) => {
    const line = points.map((p, i) => `${i === 0 ? "M" : "L"}${p.x},${p.y}`).join(" ");
    // A lone sample has no length; the round line cap still draws it as a dot.
    const tail = points.length === 1 ? ` L${points[0].x},${points[0].y}` : "";
    const first = points[0];
    const last = points[points.length - 1];
    return {
      line: line + tail,
      area: `M${first.x},${VIEW_HEIGHT} ${line.replace(/^M/, "L")} L${last.x},${VIEW_HEIGHT} Z`,
    };
  });
}

function round(n: number): number {
  return Math.round(n * 10) / 10;
}

type Series = "cpu" | "memory";

// The categorical palette of the other inspector charts: CPU in sky, RAM in violet.
const SERIES_CLASSES: Record<Series, { line: string; area: string }> = {
  cpu: { line: "stroke-sky-500 dark:stroke-sky-400", area: "fill-sky-500/15 dark:fill-sky-400/20" },
  memory: { line: "stroke-violet-500 dark:stroke-violet-400", area: "fill-violet-500/15 dark:fill-violet-400/20" },
};

function Sparkline({ series, label, paths }: { series: Series; label: string; paths: { area: string; line: string }[] }) {
  const classes = SERIES_CLASSES[series];
  return (
    <svg
      role="img"
      aria-label={label}
      viewBox={`0 0 ${VIEW_WIDTH} ${VIEW_HEIGHT}`}
      preserveAspectRatio="none"
      className="mt-1 block h-8 w-full overflow-visible rounded-sm bg-inset"
    >
      {paths.map((path, i) => (
        <g key={i}>
          <path d={path.area} className={classes.area} />
          <path
            d={path.line}
            className={classes.line}
            fill="none"
            strokeWidth={1.5}
            strokeLinecap="round"
            strokeLinejoin="round"
            vectorEffect="non-scaling-stroke"
          />
        </g>
      ))}
    </svg>
  );
}

function StatRow({
  series,
  label,
  value,
  graphLabel,
  paths,
}: {
  series: Series;
  label: string;
  value: string;
  graphLabel: string;
  paths: { area: string; line: string }[];
}) {
  return (
    <div>
      <div className="flex items-baseline justify-between gap-2 text-xs">
        <span className="text-muted-foreground">{label}</span>
        <span className="truncate tabular-nums text-foreground">{value}</span>
      </div>
      <Sparkline series={series} label={graphLabel} paths={paths} />
    </div>
  );
}

/**
 * CPU and RAM sparklines of the session's sandbox with a range switch. Shown whenever the server holds
 * samples from the last day, also after a scale-down, so the history stays visible; the current values
 * show only while the sandbox runs.
 */
export function SandboxStatsSection({
  state,
  range,
  onRangeChange,
  running,
}: {
  state: SandboxStatsState | null;
  range: SandboxStatsWindow;
  onRangeChange: (range: SandboxStatsWindow) => void;
  running: boolean;
}) {
  const t = useTranslations("chatView.sandbox.stats");
  const locale = useLocale();
  const stats = state?.stats;
  const cpuCores = stats?.cpu_cores;
  if (state === null || stats === undefined || cpuCores == null) return null;

  const latest = running ? stats.latest : null;
  const scale = { start: state.fetchedAt - WINDOW_MS[range], end: state.fetchedAt, gapMs: GAP_MS[range] };
  const cpuMax = Math.max(CPU_SCALE_FLOOR_PERCENT, ...stats.samples.map((s) => s.cpu_percent * PEAK_HEADROOM));
  const memoryMax = Math.max(MEMORY_SCALE_FLOOR_BYTES, ...stats.samples.map((s) => s.memory_bytes * PEAK_HEADROOM));
  const percent = new Intl.NumberFormat(locale, { style: "percent", maximumFractionDigits: 0 });
  const cpuValue = latest ? percent.format(latest.cpu_percent / 100) : "–";
  const memoryValue = latest ? formatBytes(latest.memory_bytes) : "–";

  return (
    <div className="mt-4 space-y-2">
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs text-muted-foreground">{t("title")}</span>
        <div role="radiogroup" aria-label={t("range")} className="flex rounded-md bg-muted p-0.5 text-[11px] font-medium">
          {SANDBOX_STATS_WINDOWS.map((option) => (
            <button
              key={option}
              type="button"
              role="radio"
              aria-checked={option === range}
              onClick={() => onRangeChange(option)}
              className={cn(
                "rounded px-1.5 py-0.5 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                option === range ? "bg-background text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground",
              )}
            >
              {option}
            </button>
          ))}
        </div>
      </div>
      {stats.samples.length === 0 ? <div className="text-xs text-muted-foreground">{t("noSamples")}</div> : null}
      <StatRow
        series="cpu"
        label={t("cpu")}
        value={t("cpuValue", { value: cpuValue, cores: cpuCores })}
        graphLabel={t("graph", { series: t("cpu"), range })}
        paths={sparklinePaths(stats.samples, (s) => s.cpu_percent, { ...scale, max: cpuMax })}
      />
      <StatRow
        series="memory"
        label={t("memory")}
        value={
          stats.memory_limit_bytes === null
            ? memoryValue
            : t("memoryValue", { value: memoryValue, limit: formatBytes(stats.memory_limit_bytes) })
        }
        graphLabel={t("graph", { series: t("memory"), range })}
        paths={sparklinePaths(stats.samples, (s) => s.memory_bytes, { ...scale, max: memoryMax })}
      />
    </div>
  );
}
