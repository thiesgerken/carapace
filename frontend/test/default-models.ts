import type { EffectiveDefaultModels, UserDefaultModelsSettings } from "@/lib/api";
import type { ModelRole } from "@/lib/model-roles";

const PLATFORM: Record<ModelRole, string> = {
  agent: "anthropic:agent",
  sentinel: "anthropic:guard",
  title: "anthropic:title",
  compaction: "anthropic:title",
  memory_low: "anthropic:guard",
  memory_high: "anthropic:agent",
};

/** What the server sends for the *own* default models of a user on a *platform*. */
export function effectiveDefaults(own: UserDefaultModelsSettings = {}, platform: Partial<Record<ModelRole, string>> = {}): EffectiveDefaultModels {
  const role = (name: ModelRole) => ({ model: own[name] ?? platform[name] ?? PLATFORM[name], own: Boolean(own[name]) });
  return { agent: role("agent"), sentinel: role("sentinel"), title: role("title"), compaction: role("compaction"), memory_low: role("memory_low"), memory_high: role("memory_high") };
}
