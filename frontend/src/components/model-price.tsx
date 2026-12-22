import { useLocale, useTranslations } from "next-intl";

import { formatPrice, type TokenPrice } from "@/lib/model-catalog";
import { cn } from "@/lib/utils";

/** In characters. A space is a whole one in a monospaced font, so the sign would seem to belong to the slash. */
const SIGN_GAP = 0.25;

/** An amount from `formatPrice`, with a narrow gap where the language has a space before the sign. */
function Amount({ children }: { children: string }) {
  const [number, sign] = children.split(/\s/);
  return <>{number}{sign ? <span style={{ marginLeft: `${SIGN_GAP}ch` }}>{sign}</span> : null}</>;
}

/**
 * The reported price of a model, or else the estimate with a "~". Nothing if neither is known.
 *
 * The mark and both amounts have places of their own, wide enough for amounts below 100, so prices that end at the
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
  const widest = formatPrice("25", locale);
  const amountWidth = `minmax(${widest.replace(/\s/, "").length + (/\s/.test(widest) ? SIGN_GAP : 0)}ch, auto)`;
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
        <span aria-hidden="true" className="whitespace-nowrap font-mono text-[0.93em]">
          {reported ? "" : "~"}<Amount>{input}</Amount>{output === null ? null : <> / <Amount>{output}</Amount></>}
        </span>
      ) : (
        <span
          aria-hidden="true"
          className="inline-grid max-w-full whitespace-nowrap text-right font-mono text-[0.93em]"
          // The gaps shrink where there is no room, such as in a narrow picker.
          style={{ gridTemplateColumns: `minmax(1ch, 1.5ch) ${amountWidth} minmax(1.5ch, 2.5ch) ${amountWidth}` }}
        >
          {/* Always there, because an empty cell would shift the baseline. */}
          <span className={cn("text-left", reported && "invisible")}>~</span>
          <span><Amount>{input}</Amount></span>
          <span className="text-center">{output === null ? null : "/"}</span>
          <span>{output === null ? null : <Amount>{output}</Amount>}</span>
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
