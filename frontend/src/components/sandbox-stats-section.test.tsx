import assert from "node:assert/strict";
import test from "node:test";
import { NextIntlClientProvider } from "next-intl";

import messages from "../../messages/en.json";
import { click, installDom, renderReact } from "../../test/react-test-utils";
import type { SandboxStats, SandboxStatsSample, SandboxStatsWindow } from "@/lib/types";

import { availableRanges, SandboxStatsSection, type SandboxStatsState, sparklinePaths } from "./sandbox-stats-section";

const NOW = Date.parse("2026-11-29T12:10:00Z");

const MIB = 1024 ** 2;

function ago(seconds: number): string {
  return new Date(NOW - seconds * 1000).toISOString();
}

function sample(secondsBeforeNow: number, cpu: number, memory: number, disk: number | null = null): SandboxStatsSample {
  return { t: ago(secondsBeforeNow), cpu_percent: cpu, memory_bytes: memory, disk_bytes: disk };
}

const STATS: SandboxStats = {
  cpu_cores: 2,
  memory_limit_bytes: 1024 ** 3,
  disk_limit_bytes: 1024 ** 3,
  history_start: ago(2 * 3600),
  // Not the last of the samples: in the day view that one is a minute aggregate.
  latest: sample(5, 42.4, 412 * MIB, 100 * MIB),
  samples: [sample(20, 10, 200 * MIB, 90 * MIB), sample(10, 33, 440 * MIB, 100 * MIB)],
};

const EMPTY: SandboxStats = {
  cpu_cores: null,
  memory_limit_bytes: null,
  disk_limit_bytes: null,
  history_start: null,
  latest: null,
  samples: [],
};

async function renderSection(
  stats: SandboxStats | null,
  { running = true, onRangeChange = () => {} }: { running?: boolean; onRangeChange?: (range: SandboxStatsWindow) => void } = {},
) {
  const restore = installDom();
  const state: SandboxStatsState | null = stats ? { stats, fetchedAt: NOW } : null;
  const view = await renderReact(
    <NextIntlClientProvider locale="en" messages={messages} timeZone="UTC">
      <SandboxStatsSection state={state} range="10m" onRangeChange={onRangeChange} running={running} />
    </NextIntlClientProvider>,
  );
  return {
    container: view.container,
    async cleanup() {
      await view.unmount();
      restore();
    },
  };
}

test("shows the current CPU, RAM and disk with their limits and one graph each", async () => {
  const view = await renderSection(STATS);
  try {
    const text = view.container.textContent ?? "";
    assert.match(text, /CPU42% of 2 cores/);
    assert.match(text, /RAM412 MB of 1\.0 GB/);
    assert.match(text, /Disk100 MB of 1\.0 GB/);
    assert.deepEqual(
      [...view.container.querySelectorAll("svg[role=img]")].map((svg) => svg.getAttribute("aria-label")),
      ["CPU over the last 10m", "RAM over the last 10m", "Disk over the last 10m"],
    );
    assert.equal(view.container.querySelector("[aria-checked=true]")?.textContent, "10m");
  } finally {
    await view.cleanup();
  }
});

test("graphs scale to the range's peak rather than the limit", async () => {
  const view = await renderSection(STATS);
  try {
    const lines = [...view.container.querySelectorAll("svg path[fill=none]")].map((path) => path.getAttribute("d"));
    // The peak sits at 1/1.1 of the height (40 / 1.1 ≈ 3.6 from the top), for every series alike.
    assert.deepEqual(lines, ["M290,29 L295,3.6", "M290,23.5 L295,3.6", "M290,7.3 L295,3.6"]);
  } finally {
    await view.cleanup();
  }
});

test("an idle sandbox's noise stays near the bottom", () => {
  const idle = [sample(20, 0.5, 0), sample(10, 1, 0)];
  const [run] = sparklinePaths(idle, (s) => s.cpu_percent, { start: NOW - 600_000, end: NOW, max: 5, gapMs: 25_000 });
  assert.equal(run.line, "M290,36 L295,32");
});

test("a scaled-down sandbox keeps its history but shows no current values", async () => {
  const view = await renderSection(
    { ...STATS, memory_limit_bytes: null, disk_limit_bytes: null },
    { running: false },
  );
  try {
    const text = view.container.textContent ?? "";
    assert.match(text, /CPU– of 2 cores/);
    assert.match(text, /RAM–Disk–/);
    assert.equal(view.container.querySelectorAll("svg path").length, 6);
  } finally {
    await view.cleanup();
  }
});

test("hidden without any samples from the last day", async () => {
  for (const stats of [null, EMPTY]) {
    const view = await renderSection(stats);
    try {
      assert.equal(view.container.innerHTML, "");
    } finally {
      await view.cleanup();
    }
  }
});

test("an empty range keeps the switch so another range can be picked", async () => {
  const picked: SandboxStatsWindow[] = [];
  const view = await renderSection({ ...STATS, samples: [] }, { onRangeChange: (range) => picked.push(range) });
  try {
    assert.match(view.container.textContent ?? "", /No samples in this time range/);
    const dayButton = [...view.container.querySelectorAll("button")].find((b) => b.textContent === "24h");
    await click(dayButton!);
    assert.deepEqual(picked, ["24h"]);
  } finally {
    await view.cleanup();
  }
});

test("ranges show once the history reaches past the range before them", async () => {
  const ranges = (historyMinutes: number | null) =>
    availableRanges({
      stats: { ...STATS, history_start: historyMinutes === null ? null : ago(historyMinutes * 60) },
      fetchedAt: NOW,
    });

  assert.deepEqual(ranges(null), ["10m"]);
  assert.deepEqual(ranges(9), ["10m"]);
  assert.deepEqual(ranges(10), ["10m", "1h"]);
  assert.deepEqual(ranges(59), ["10m", "1h"]);
  assert.deepEqual(ranges(60), ["10m", "1h", "24h"]);

  const view = await renderSection({ ...STATS, history_start: ago(15 * 60) });
  try {
    assert.deepEqual([...view.container.querySelectorAll("[role=radio]")].map((b) => b.textContent), ["10m", "1h"]);
  } finally {
    await view.cleanup();
  }
});

test("a sample without a disk measurement breaks the disk line", () => {
  const samples = [sample(30, 0, 0, null), sample(20, 0, 0, 50), sample(10, 0, 0, 100)];
  const paths = sparklinePaths(samples, (s) => s.disk_bytes, { start: NOW - 600_000, end: NOW, max: 100, gapMs: 25_000 });
  assert.deepEqual(paths.map((p) => p.line), ["M290,20 L295,0"]);
});

test("sparkline paths scale into the view box and break at gaps", () => {
  const start = NOW - 600_000;
  const samples = [sample(600, 0, 0), sample(590, 50, 0), sample(100, 100, 0)];

  const paths = sparklinePaths(samples, (s) => s.cpu_percent, { start, end: NOW, max: 100, gapMs: 25_000 });

  assert.deepEqual(paths, [
    { line: "M0,40 L5,20", area: "M0,40 L0,40 L5,20 L5,40 Z" },
    // A lone sample after the gap still draws, as a dot.
    { line: "M250,0 L250,0", area: "M250,40 L250,0 L250,40 Z" },
  ]);
});
