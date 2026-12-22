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

/** Input and output, e.g. "$2 / $10", or "~$0.075 / $0.30" if it is only an estimate. Null if neither is known. */
export function formatModelPrice(reported: TokenPrice | null, estimated: TokenPrice | null, locale: string): string | null {
  const price = reported ?? estimated;
  if (!price) return null;
  const format = new Intl.NumberFormat(locale, {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 2,
    maximumFractionDigits: 4,
    trailingZeroDisplay: "stripIfInteger",
  });
  const amounts = [price.input, price.output].filter((amount) => amount !== null).map((amount) => format.format(Number(amount)));
  return `${reported ? "" : "~"}${amounts.join(" / ")}`;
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
