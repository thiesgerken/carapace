import { useLocale, useTranslations } from "next-intl";

import { formatPrice, type TokenPrice } from "@/lib/model-catalog";
import { cn } from "@/lib/utils";

/**
 * The reported price of a model, or else the estimate with a "~". Nothing if neither is known.
 *
 * All numbers and marks have places of their own, so prices that end at the same edge line up. The currency and the
 * unit are left to a `PriceLegend` or a column header. A *compact* price stands on its own: it has the currency, and
 * takes only the room it needs.
 */
export function ModelPrice({ reported, estimated, subscription, compact = false }: {
  reported: TokenPrice | null;
  estimated: TokenPrice | null;
  /** Users pay the provider with a subscription of their own, so this is only a list price. */
  subscription: boolean;
  compact?: boolean;
}) {
  const t = useTranslations("modelPrice");
  const locale = useLocale();
  const price = reported ?? estimated;
  if (!price) return null;
  const [input, output] = [price.input, price.output].map((amount) => amount && formatPrice(amount, locale, compact ? "currency" : "decimal"));
  return (
    <>
      <span className="sr-only">
        {t("spoken", {
          listPrice: String(subscription),
          estimated: String(!reported),
          input: formatPrice(price.input, locale),
          hasOutput: String(price.output !== null),
          output: price.output === null ? "" : formatPrice(price.output, locale),
        })}
      </span>
      {compact ? (
        <span aria-hidden="true" className="whitespace-nowrap">{reported ? "" : "~"}{[input, output].filter(Boolean).join(" / ")}</span>
      ) : (
        <span aria-hidden="true" className="inline-grid grid-cols-[1ch_minmax(2.75em,auto)_1.25em_minmax(3.3em,auto)] whitespace-nowrap text-right tabular-nums">
          {/* Always there, because an empty cell would shift the baseline. */}
          <span className={cn(reported && "invisible")}>~</span>
          <span>{input}</span>
          <span className="text-center">{output ? "/" : null}</span>
          <span>{output}</span>
        </span>
      )}
    </>
  );
}

/** Explains the prices of `ModelPrice` once for a whole list. */
export function PriceLegend({ hasEstimates }: { hasEstimates: boolean }) {
  const t = useTranslations("modelPrice");
  return <>{t("legend")}{hasEstimates ? ` · ${t("estimated")}` : null}</>;
}
