import cronstrue from "cronstrue";
import "cronstrue/locales/de";

import { uses24HourClock } from "./format-time";
import type { Automation, AutomationCronTrigger, AutomationDefinition } from "./types";

export const CRON_EXAMPLE_EXPRESSIONS = [
  "*/15 * * * *",
  "0 * * * *",
  "0 7 * * *",
  "0 9 * * 1-5",
  "30 18 * * 1-5",
  "0 9 1 * *",
  "0 0 * * 0",
];

export function browserTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

export function availableTimeZones(extraTimeZones: Array<string | null | undefined> = []): string[] {
  const values = new Set<string>(["UTC"]);
  for (const timeZone of extraTimeZones) {
    if (typeof timeZone === "string" && timeZone.trim()) {
      values.add(timeZone.trim());
    }
  }

  if (typeof Intl.supportedValuesOf === "function") {
    for (const timeZone of Intl.supportedValuesOf("timeZone")) {
      values.add(timeZone);
    }
  }

  return Array.from(values).sort((left, right) => left.localeCompare(right));
}

export function createEmptyTrigger(timeZone: string): AutomationCronTrigger {
  return {
    type: "cron",
    expression: "",
    timezone: timeZone,
  };
}

export function createEmptyAutomation(): AutomationDefinition {
  return {
    id: "",
    name: "",
    enabled: true,
    triggers: [],
    prompt: "",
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
    credentials: { extra: [] },
    knowledge_push: false,
  };
}

export function normalizeAutomationDraft(draft: AutomationDefinition): AutomationDefinition {
  return {
    ...draft,
    id: draft.id.trim(),
    name: draft.name.trim(),
    prompt: draft.prompt.trim(),
    // Empty but not null: persistent mode is chosen, the session not yet, which validation reports.
    persistent_session_id: draft.persistent_session_id == null ? null : draft.persistent_session_id.trim(),
    agent_model_name: draft.agent_model_name?.trim() || null,
    sentinel_model_name: draft.sentinel_model_name?.trim() || null,
    title_model_name: draft.title_model_name?.trim() || null,
    triggers: draft.triggers.map((trigger) => ({
      type: "cron" as const,
      expression: trigger.expression.trim(),
      timezone: trigger.timezone?.trim() || null,
    })),
  };
}

export function toKebabCaseId(value: string): string {
  return value
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
}

/**
 * *expression* in words ("At 07:00", "At 7:00 AM"), in *locale* where cronstrue has it and on the locale's clock, so
 * it reads like the times the app formats itself. Throws on an invalid expression.
 */
export function cronText(expression: string, locale: string): string {
  const twentyFourHours = uses24HourClock(locale);
  const options = { throwExceptionOnParseError: true, use24HourTimeFormat: twentyFourHours };
  let text: string;
  try {
    text = cronstrue.toString(expression, { ...options, locale });
  } catch {
    text = cronstrue.toString(expression, options);
  }
  // cronstrue pads the hour on a 12-hour clock too ("07:00 AM"), where Intl writes "7:00 AM".
  return twentyFourHours ? text : text.replace(/(?<![\d:])0(\d:\d\d)/g, "$1");
}

/** The fields edited as a draft: the rest saves at once, so a half-typed prompt or cron expression never goes live. */
export const DRAFT_FIELDS = ["name", "triggers", "prompt", "persistent_session_id"] as const satisfies readonly (keyof AutomationDefinition)[];

/** Whether *draft* differs from *saved* in a field that waits for the save button. */
export function hasUnsavedDraft(draft: AutomationDefinition, saved: AutomationDefinition): boolean {
  const normalizedDraft = normalizeAutomationDraft(draft);
  const normalizedSaved = normalizeAutomationDraft(saved);
  return DRAFT_FIELDS.some((field) => JSON.stringify(normalizedDraft[field]) !== JSON.stringify(normalizedSaved[field]));
}

/** What the server takes: the definition without the run summary the list adds. */
export function definitionOf(automation: Automation): AutomationDefinition {
  const definition: AutomationDefinition & { summary?: unknown; access?: unknown } = { ...automation };
  delete definition.summary;
  delete definition.access;
  return definition;
}

/** Why *draft* cannot be saved, as a key under `automations.validation` with its values; null when it can. */
export function automationProblem(draft: AutomationDefinition): { key: string; values?: Record<string, string> } | null {
  if (!draft.id.trim()) return { key: "idRequired" };
  if (!draft.name.trim()) return { key: "nameRequired" };
  if (!draft.prompt.trim()) return { key: "promptRequired" };
  const persistentSessionId = draft.persistent_session_id;
  if (persistentSessionId != null && !persistentSessionId.trim()) return { key: "persistentSessionIdRequired" };
  if (draft.ask_mode && draft.yolo_mode) return { key: "askAndYoloMutuallyExclusive" };
  if (persistentSessionId?.trim()) {
    if (draft.unattended) return { key: "persistentSessionMustBeAttended" };
    if (draft.private || draft.ask_mode || draft.yolo_mode) return { key: "sessionModesRequireFreshSession" };
    if ([draft.agent_model_name, draft.sentinel_model_name, draft.title_model_name].some((value) => value?.trim())) {
      return { key: "modelOverridesRequireFreshSession" };
    }
  }
  if (draft.triggers.some((trigger) => !trigger.expression.trim())) return { key: "cronEmpty" };
  const invalid = draft.triggers.find((trigger) => !isValidCron(trigger.expression));
  if (invalid) return { key: "cronInvalid", values: { expression: invalid.expression } };
  return null;
}

function isValidCron(expression: string): boolean {
  try {
    cronstrue.toString(expression.trim(), { throwExceptionOnParseError: true });
    return true;
  } catch {
    return false;
  }
}

/** *draft*'s fields that wait for Save. */
export function draftFields(draft: AutomationDefinition): Partial<AutomationDefinition> {
  return Object.fromEntries(DRAFT_FIELDS.map((field) => [field, draft[field]]));
}

/**
 * *definition* as a chosen persistent session needs it: that session keeps its own options and models, so the
 * fresh-session ones are cleared instead of failing validation.
 */
export function forSessionMode(definition: AutomationDefinition): AutomationDefinition {
  if (!definition.persistent_session_id?.trim()) return definition;
  return {
    ...definition,
    unattended: false,
    archive_previous_sessions: false,
    start_in_background: false,
    private: false,
    ask_mode: false,
    yolo_mode: false,
    agent_model_name: null,
    sentinel_model_name: null,
    title_model_name: null,
  };
}
