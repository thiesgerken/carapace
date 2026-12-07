import type { Automation, AutomationRun, AutomationRunOutcome } from "../src/lib/types";

/** A run of *automationId* triggered *minutesAgo* minutes before 2026-12-06 12:00 UTC, ended as *outcome*. */
export function run(id: string, outcome: AutomationRunOutcome, minutesAgo = 60, automationId = "digest"): AutomationRun {
  const triggered = new Date(Date.UTC(2026, 11, 6, 12) - minutesAgo * 60_000);
  const started = outcome === "queued" ? null : new Date(triggered.getTime() + 1_000).toISOString();
  const ended = outcome === "queued" || outcome === "running" ? null : new Date(triggered.getTime() + 72_000).toISOString();
  return {
    id,
    automation_id: automationId,
    trigger_kind: "cron",
    triggered_at: triggered.toISOString(),
    started_at: started,
    ended_at: ended,
    outcome,
    session_id: `session-${id}`,
    turn_id: started ? `turn-${id}` : null,
    cost: started ? { cost_usd: "0.0100", equivalent_cost_usd: "0.0100" } : null,
    session_title: null,
  };
}

export function automation(overrides: Partial<Automation> = {}): Automation {
  return {
    id: "digest",
    name: "Daily digest",
    enabled: true,
    triggers: [{ type: "cron", expression: "0 7 * * *", timezone: "UTC" }],
    prompt: "Summarize my day.",
    private: false,
    unattended: true,
    ask_mode: false,
    yolo_mode: false,
    archive_previous_sessions: false,
    start_in_background: false,
    persistent_session_id: null,
    agent_model_name: null,
    sentinel_model_name: null,
    title_model_name: null,
    memory_enabled: false,
    memory_context: false,
    icon: null,
    skills: null,
    credentials: null,
    knowledge_push: true,
    summary: {
      next_run_at: "2026-12-07T07:00:00Z",
      recent_runs: [],
      last_30_days: { runs: 0, failed: 0, cost_usd: "0", equivalent_cost_usd: "0" },
    },
    access: { declared: [], missing_skills: [], disabled_skills: [] },
    ...overrides,
  };
}
