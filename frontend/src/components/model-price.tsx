import { useLocale, useTranslations } from "next-intl";

import { dollarSign, formatPrice, type TokenPrice } from "@/lib/model-catalog";
import { cn } from "@/lib/utils";

/**
 * The reported price of a model, or else the estimate with a "~". Nothing if neither is known.
 *
 * The marks and both amounts have places of their own, wide enough for amounts below 100, so prices that end at the
 * same edge line up. A *compact* price stands on its own and takes only the room it needs.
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
  const input = formatPrice(price.input, locale);
  const output = price.output === null ? null : formatPrice(price.output, locale);
  const { sign, leads } = dollarSign(locale);
  return (
    <>
      <span className="sr-only">
        {t("spoken", {
          listPrice: String(subscription),
          estimated: String(!reported),
          input,
          hasOutput: String(output !== null),
          output: output ?? "",
        })}
      </span>
      {compact ? (
        <span aria-hidden="true" className="whitespace-nowrap">
          {reported ? "" : "~"}{leads ? sign : ""}{output === null ? input : `${input} / ${output}`}{leads ? "" : ` ${sign}`}
        </span>
      ) : (
        <span
          aria-hidden="true"
          className={cn(
            "inline-grid whitespace-nowrap text-right tabular-nums",
            leads
              ? "grid-cols-[0.9em_auto_minmax(2.6em,auto)_1em_minmax(2.6em,auto)]"
              : "grid-cols-[0.9em_minmax(2.6em,auto)_1em_minmax(2.6em,auto)_0.9em]",
          )}
        >
          {/* Always there, because an empty cell would shift the baseline. */}
          <span className={cn("text-left", reported && "invisible")}>~</span>
          {leads ? <span>{sign}</span> : null}
          <span>{input}</span>
          {/* Without an output price, a sign that follows the amount follows the input price. */}
          <span className="text-center">{output !== null ? "/" : leads ? null : sign}</span>
          <span>{output}</span>
          {leads || output === null ? null : <span>{sign}</span>}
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
