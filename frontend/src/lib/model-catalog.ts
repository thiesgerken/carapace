export const MODEL_KINDS = ["chat", "embedding", "image", "audio", "video", "rerank", "other"] as const;
export type ModelKind = (typeof MODEL_KINDS)[number];

/** One model as its provider describes it. Null always means that the provider does not say, never "no". */
export interface CatalogModel {
  name: string;
  kind: ModelKind | null;
  context_window: number | null;
  vision: boolean | null;
  tools: boolean | null;
  thinking: boolean | null;
  /** False for a model that always thinks. */
  thinking_optional: boolean | null;
  /** Levels under the provider's own names. "Off" is not one of them, see `thinking_optional`. */
  thinking_efforts: string[] | null;
}

/** What to store for a model picked from a catalog. */
export interface PickedModel {
  name: string;
  /** Null follows the provider's value. */
  max_input_tokens: number | null;
}

export function mayChat(model: CatalogModel): boolean {
  return model.kind === null || model.kind === "chat";
}

/** What applies to a model of unknown size. Mirrors DEFAULT_CONTEXT_WINDOW_TOKENS in src/carapace/models/config.py. */
export const DEFAULT_CONTEXT_WINDOW = 200_000;

/**
 * Applies *limit* as an upper bound: a model that reports a smaller context window keeps following its provider. So does
 * one of unknown size if the limit is what applies to it anyway.
 */
export function pickModel(model: CatalogModel, limit: number | null): PickedModel {
  const limited = limit !== null && (model.context_window === null ? limit !== DEFAULT_CONTEXT_WINDOW : model.context_window > limit);
  return { name: model.name, max_input_tokens: limited ? limit : null };
}

/** Every word of *query* has to occur in the name, so "gemini lite" finds "gemini/gemini-3.5-flash-lite". */
export function matchesQuery(model: CatalogModel, query: string): boolean {
  const name = model.name.toLowerCase();
  return query.toLowerCase().split(/\s+/).every((word) => name.includes(word));
}

const THINKING_LEVELS = ["minimal", "low", "medium", "high", "xhigh"] as const;
/** "default" leaves it to the provider, "true" thinks at the provider's default level. */
export type ThinkingChoice = "default" | "true" | "false" | (typeof THINKING_LEVELS)[number];

/** The thinking settings to offer for a model, *current* among them even if the provider doesn't support it. */
export function thinkingChoices(catalog: CatalogModel | null, current: ThinkingChoice): ThinkingChoice[] {
  const all: ThinkingChoice[] = ["default", "true", "false", ...THINKING_LEVELS];
  function supported(choice: ThinkingChoice): boolean {
    if (choice === "default" || !catalog) return true;
    if (catalog.thinking === false) return false;
    if (choice === "false") return catalog.thinking_optional !== false;
    const efforts = catalog.thinking_efforts;
    // With levels to choose from, a plain "on" only repeats the default.
    return !efforts || efforts.includes(choice);
  }
  return all.filter((choice) => choice === current || supported(choice));
}
