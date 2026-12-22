export type ModelKind = "chat" | "embedding" | "image" | "audio" | "video" | "rerank" | "other";

/** One model as its provider describes it. Null always means that the provider does not say, never "no". */
export interface CatalogModel {
  name: string;
  kind: ModelKind | null;
  context_window: number | null;
  vision: boolean | null;
  tools: boolean | null;
  thinking: boolean | null;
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

/** Applies *limit* as an upper bound: a model that reports a smaller context window keeps following its provider. */
export function pickModel(model: CatalogModel, limit: number | null): PickedModel {
  const limited = limit !== null && (model.context_window === null || model.context_window > limit);
  return { name: model.name, max_input_tokens: limited ? limit : null };
}

/** Every word of *query* has to occur in the name, so "gemini lite" finds "gemini/gemini-3.5-flash-lite". */
export function matchesQuery(model: CatalogModel, query: string): boolean {
  const name = model.name.toLowerCase();
  return query.toLowerCase().split(/\s+/).every((word) => name.includes(word));
}
