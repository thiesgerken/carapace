/**
 * Chat shorthands: slash lines the composer resolves into REST calls itself. The server parses no
 * commands; a line that is no shorthand goes to the agent as an ordinary message. A result is shown
 * in the chat as a card, like the old command results, but kept only until the chat reloads.
 */

import {
  compactSession,
  fetchModels,
  fetchSessionUsage,
  fetchSkillSources,
  generateSessionTitle,
  uncompactSession,
  updateSession,
  wipeSandbox,
  type SlashCommand,
} from "./api";
import type { BudgetGauge, SessionBudgetPatch, SessionInfo } from "./types";

export const SHORTHANDS: SlashCommand[] = [
  { command: "/session", description: "Show current session state" },
  { command: "/skills", description: "List available skills" },
  { command: "/retitle", description: "Regenerate session title, or set it: /retitle My title" },
  { command: "/reload", description: "Reset sandbox (delete container + workspace, fresh git clone)" },
  { command: "/models", description: "View all models and available options" },
  {
    command: "/model",
    description:
      "View models, switch all with /model all NAME, or target one role (agent/sentinel/title/compaction) with /model sentinel NAME",
  },
  {
    command: "/budget",
    description:
      "Show current budgets. Set with /budget input N, /budget output N, /budget cost N (billed per token), " +
      "/budget equivalent_cost N (list price, subscription usage included), /budget tools N, or /budget autonomy N (tool calls without you)",
  },
  { command: "/usage", description: "Show token usage for this session" },
  { command: "/compact", description: "Compact history to save context. /compact [focus] keeps what the focus names in the summaries" },
  { command: "/uncompact", description: "Undo compaction: rebuild the full history from the transcript (debug aid)" },
  { command: "/help", description: "Show this help" },
];

const MODEL_ROLES = ["agent", "sentinel", "title", "compaction"] as const;
type ModelRole = (typeof MODEL_ROLES)[number];

const BUDGET_FIELDS: Record<string, keyof SessionBudgetPatch> = {
  input: "input_tokens",
  output: "output_tokens",
  cost: "cost_usd",
  equivalent_cost: "equivalent_cost_usd",
  "equivalent-cost": "equivalent_cost_usd",
  tools: "tool_calls",
  tool: "tool_calls",
  tool_calls: "tool_calls",
  "tool-calls": "tool_calls",
  autonomy: "autonomous_tool_calls",
};

const BUDGET_HINT =
  "Set budgets with /budget input N, /budget output N, /budget cost N (billed per token), " +
  "/budget equivalent_cost N (list price, subscription usage included), /budget tools N, " +
  "or /budget autonomy N. Use 0 to clear a limit.";

export interface ShorthandContext {
  server: string;
  sessionId: string;
  session: SessionInfo | null;
  /** The budget gauges the chat shows now (from the WebSocket's status). */
  budgetGauges: BudgetGauge[];
  /** How the chat names a role's default model, which the client does not know by name. */
  defaultModelLabel: string;
  onSessionUpdate: (session: SessionInfo) => void;
}

export interface ShorthandResult {
  command: string;
  data: unknown;
  /** The server rewrote the session's history: the chat must reload it. */
  historyChanged?: boolean;
}

/** Run *line* if it is a shorthand; null when it is not one and goes to the agent as a message. Throws when the call fails. */
export async function runShorthand(line: string, context: ShorthandContext): Promise<ShorthandResult | null> {
  const [head, ...rest] = line.trim().split(/\s+/);
  const arg = line.trim().slice(head.length).trim();
  const { server, sessionId } = context;
  switch (head.toLowerCase()) {
    case "/help":
      return { command: "help", data: { commands: SHORTHANDS } };
    case "/session":
      return { command: "session", data: { session_id: sessionId, origin: context.session?.origin } };
    case "/skills": {
      const sources = await fetchSkillSources(server);
      return {
        command: "skills",
        data: sources.skills.map((skill) => ({ name: skill.name, description: skill.description, icon: skill.icon })),
      };
    }
    case "/retitle":
      if (arg) {
        context.onSessionUpdate(await updateSession(server, "", sessionId, { title: arg }));
        return { command: "retitle", data: { message: `Title set to: ${arg}` } };
      } else {
        const titled = await generateSessionTitle(server, sessionId);
        context.onSessionUpdate(titled);
        return { command: "retitle", data: { message: `Title: ${titled.title ?? ""}` } };
      }
    case "/models":
      return { command: "models", data: { available: await fetchModels(server, "") } };
    case "/model":
      return runModel(rest, context);
    case "/budget":
      return runBudget(rest, context);
    case "/usage":
      return { command: "usage", data: await fetchSessionUsage(server, "", sessionId) };
    case "/compact":
      return { command: "compact", data: await compactSession(server, sessionId, arg || undefined), historyChanged: true };
    case "/uncompact":
      return { command: "uncompact", data: await uncompactSession(server, sessionId), historyChanged: true };
    case "/reload":
      await wipeSandbox(server, "", sessionId);
      return {
        command: "reload",
        data: { message: "Sandbox reset. A fresh workspace will be created from Git on the next command." },
      };
    default:
      return null;
  }
}

function currentModel(session: SessionInfo | null, role: ModelRole, defaultLabel: string): string {
  return session?.[`${role}_model_name`] ?? defaultLabel;
}

/** Set *roles* to *name*; returns a note when the follow-up retitle produced no title. */
async function setModels(context: ShorthandContext, roles: readonly ModelRole[], name: string | null): Promise<string> {
  const patch = Object.fromEntries(roles.map((role) => [`${role}_model_name`, name]));
  context.onSessionUpdate(await updateSession(context.server, "", context.sessionId, patch));
  if (!(roles.length === 1 && roles[0] === "title")) return "";
  // Switching the title model retitles the session with it, as `/model title` always did. Best effort: the
  // switch already happened, and a session without messages has nothing to title yet.
  try {
    context.onSessionUpdate(await generateSessionTitle(context.server, context.sessionId));
    return "";
  } catch {
    return " (no title generated yet)";
  }
}

async function runModel(args: string[], context: ShorthandContext): Promise<ShorthandResult> {
  const label = context.defaultModelLabel;
  const role = MODEL_ROLES.find((r) => r === args[0]?.toLowerCase());
  if (role === undefined) {
    // `/model`, `/model reset`, `/model NAME` and `/model all …` act on all roles.
    const value = args[0]?.toLowerCase() === "all" ? args.slice(1).join(" ") : args.join(" ");
    if (!value) {
      const models = Object.fromEntries(
        MODEL_ROLES.map((r) => [r, { current: currentModel(context.session, r, label), default: label }]),
      );
      return { command: "model", data: { models } };
    }
    const name = value === "reset" ? null : value;
    await setModels(context, MODEL_ROLES, name);
    const models = Object.fromEntries(MODEL_ROLES.map((r) => [r, { current: name ?? label, default: label }]));
    const message = name === null ? "Reset all models to defaults." : `Switched agent, sentinel, title, and compaction to: ${name}`;
    return { command: "model", data: { models, message } };
  }
  const command = `model-${role}`;
  const value = args.slice(1).join(" ");
  if (!value) return { command, data: { current: currentModel(context.session, role, label), default: label } };
  const name = value === "reset" ? null : value;
  const note = await setModels(context, [role], name);
  return { command, data: { message: (name === null ? `Reset to default: ${label}` : `Switched to: ${name}`) + note } };
}

async function runBudget(args: string[], context: ShorthandContext): Promise<ShorthandResult> {
  if (args.length === 0) {
    return { command: "budget", data: { gauges: context.budgetGauges, usage_hint: BUDGET_HINT } };
  }
  const field = BUDGET_FIELDS[args[0].toLowerCase()];
  if (args.length !== 2 || field === undefined) {
    return {
      command: "budget",
      data: {
        gauges: context.budgetGauges,
        usage_hint: BUDGET_HINT,
        error:
          "Usage: /budget, /budget input N, /budget output N, /budget cost N, " +
          "/budget equivalent_cost N, /budget tools N, or /budget autonomy N",
      },
    };
  }
  context.onSessionUpdate(await updateSession(context.server, "", context.sessionId, { budget: { [field]: args[1] } }));
  // The new gauges arrive with the next status over the WebSocket and show in the inspector.
  const message = Number(args[1]) === 0 ? `${args[0]} budget cleared` : `${args[0]} budget set to ${args[1]}`;
  return { command: "budget", data: { gauges: [], usage_hint: BUDGET_HINT, message } };
}
