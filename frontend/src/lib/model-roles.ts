import type { PlatformDefaultsInfo } from "@/lib/api";

export type ModelRole = keyof PlatformDefaultsInfo["default_models"];

/** The label of each role in the `platformSettings.fields` messages. */
export const MODEL_ROLE_LABELS = {
  agent: "agent",
  sentinel: "sentinel",
  title: "title",
  compaction: "compaction",
  memory_low: "memoryLow",
  memory_high: "memoryHigh",
} as const satisfies Record<ModelRole, string>;

const ROLES = Object.keys(MODEL_ROLE_LABELS) as ModelRole[];

/** The roles that name one of the models with these *ids*. A role that follows another one doesn't count. */
export function rolesOfModels(defaults: PlatformDefaultsInfo["default_models"], ids: string[]): ModelRole[] {
  return ROLES.filter((role) => ids.includes(defaults[role] ?? ""));
}

export function rolesOfModel(defaults: PlatformDefaultsInfo["default_models"], id: string): ModelRole[] {
  return rolesOfModels(defaults, [id]);
}
