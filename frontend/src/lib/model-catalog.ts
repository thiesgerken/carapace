export const MODEL_KINDS = ["chat", "embedding", "image", "audio", "video", "rerank", "other"] as const;
export type ModelKind = (typeof MODEL_KINDS)[number];

/** Its users pay with a subscription of their own, so a price is only what the tokens would cost without it. */
export const SUBSCRIPTION_PROVIDER = "openai-codex";

/** USD per 1M tokens, as decimal strings. */
export interface TokenPrice {
  input: string;
  /** Null for a model that is only billed for its input, such as an embedding model. */
  output: string | null;
}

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
  price: TokenPrice | null;
}

/** A model in the list to pick from. */
export interface OfferedModel extends CatalogModel {
  /** carapace's own list price, only if the provider reports none. */
  estimated_price: TokenPrice | null;
}

/** Always two decimals, so that the length of a number shows its size: "8.00", "0.10", "<0.01". Free is "0.00". */
export function formatPrice(amount: string, locale: string): string {
  const format = new Intl.NumberFormat(locale, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const value = Number(amount);
  return value > 0 && value < 0.01 ? `<${format.format(0.01)}` : format.format(value);
}

/** The dollar sign, and whether the language puts it before the amount. */
export function dollarSign(locale: string): { sign: string; leads: boolean } {
  const parts = new Intl.NumberFormat(locale, { style: "currency", currency: "USD" }).formatToParts(0);
  const position = parts.findIndex(({ type }) => type === "currency");
  return { sign: parts[position].value, leads: position < parts.findIndex(({ type }) => type === "integer") };
}

export function mayChat(model: CatalogModel): boolean {
  return model.kind === null || model.kind === "chat";
}

/** What applies to a model of unknown size. Mirrors DEFAULT_CONTEXT_WINDOW_TOKENS in src/carapace/models/config.py. */
export const DEFAULT_CONTEXT_WINDOW = 200_000;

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
