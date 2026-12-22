import { useTranslations } from "next-intl";

/** Explains the prices of `formatModelPrice` once for a whole list. */
export function PriceLegend({ hasEstimates }: { hasEstimates: boolean }) {
  const t = useTranslations("modelPrice");
  return <>{t("legend")}{hasEstimates ? ` · ${t("estimated")}` : null}</>;
}
