"use client";

import { Bot, Database, Eye, FoldVertical, Lightbulb, Shield, Type, type LucideIcon } from "lucide-react";
import { useLocale, useTranslations } from "next-intl";
import type { ReactNode } from "react";

import { ModelLogo } from "@/components/brand-logos";
import type { PlatformModelEntryInfo } from "@/lib/api";
import { DEFAULT_CONTEXT_WINDOW, formatModelPrice } from "@/lib/model-catalog";
import { MODEL_ROLE_LABELS, type ModelRole } from "@/lib/model-roles";
import { cn } from "@/lib/utils";

const ROLE_ICONS: Record<ModelRole, LucideIcon> = {
  agent: Bot,
  sentinel: Shield,
  title: Type,
  compaction: FoldVertical,
  memory_low: Database,
  memory_high: Database,
};

const compactNumber = new Intl.NumberFormat("en", { notation: "compact" });

/** "200k", "1M": the same in every language, like the model names around it. */
export function compactTokens(tokens: number): string {
  return compactNumber.format(tokens).replace("K", "k");
}

const BADGE_TONES = {
  muted: "bg-muted text-muted-foreground",
  accent: "bg-primary/15 text-primary",
  warning: "bg-warning/10 text-warning",
};

export function Badge({ icon: Icon, tone = "muted", title, children }: { icon?: LucideIcon; tone?: keyof typeof BADGE_TONES; title?: string; children: ReactNode }) {
  return (
    <span title={title} className={cn("inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-xs", BADGE_TONES[tone])}>
      {Icon ? <Icon aria-hidden="true" className="h-3 w-3" /> : null}
      {children}
    </span>
  );
}

function ThinkingBadge({ thinking, thinking_budget_tokens: budget }: PlatformModelEntryInfo) {
  const t = useTranslations("platformSettings");
  if (thinking === null && budget === null) return null;
  const off = thinking === false || budget === 0;
  const parts = [thinking === null || thinking === false ? null : t(`thinking.${thinking}`), budget ? t("model.tokens", { tokens: compactTokens(budget) }) : null];
  return (
    <Badge icon={Lightbulb}>
      {off ? t("model.thinkingOff") : t("model.thinkingBadge", { level: parts.filter(Boolean).join(", ") })}
    </Badge>
  );
}

/** One model in its connection's list, a button that opens the model's settings. Its parent has to be a `@container`. */
export function ModelRow({ prefix, connectionEnabled, subscription, model, roles, onOpen }: {
  prefix: string;
  connectionEnabled: boolean;
  /** As in AddModelsDialog. */
  subscription: boolean;
  model: PlatformModelEntryInfo;
  roles: ModelRole[];
  onOpen: () => void;
}) {
  const t = useTranslations("platformSettings");
  const tColumns = useTranslations("addModels.columns");
  const price = formatModelPrice(model.catalog?.price ?? null, model.estimated_price, useLocale());
  // A migrated model can have an ID without its connection's prefix.
  const idPrefix = model.id.startsWith(`${prefix}:`) ? `${prefix}:` : "";
  const ownId = model.id.slice(idPrefix.length);
  const selectable = connectionEnabled && model.enabled && !model.gone;
  const reportedWindow = model.catalog?.context_window ?? DEFAULT_CONTEXT_WINDOW;
  const tokens = compactTokens(model.max_input_tokens ?? reportedWindow);
  const reported = compactTokens(reportedWindow);
  return (
    <button
      type="button"
      onClick={onOpen}
      className="flex w-full items-start gap-3 px-4 py-3 text-left transition-colors hover:bg-muted/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring @2xl:items-center @2xl:px-5"
    >
      <ModelLogo name={model.name} className={cn("mt-0.5 h-5 w-5 shrink-0 @2xl:mt-0", !selectable && "opacity-50")} />
      <span className="flex min-w-0 flex-1 flex-col gap-x-4 gap-y-1.5 @2xl:flex-row @2xl:items-center">
        <span className="flex min-w-0 flex-1 flex-wrap items-center gap-x-3 gap-y-1.5">
          <span className="break-all font-mono text-sm text-muted-foreground">
            {idPrefix}<span className={selectable ? "text-foreground" : undefined}>{ownId}</span>
          </span>
          {model.name === ownId ? null : <span className="break-all font-mono text-xs text-muted-foreground">{model.name}</span>}
          {roles.map((role) => <Badge key={role} icon={ROLE_ICONS[role]} tone="accent">{t(`fields.${MODEL_ROLE_LABELS[role]}`)}</Badge>)}
          <ThinkingBadge {...model} />
          {/* The panel says the same in full, for the keyboard and for touch. */}
          {model.gone ? <Badge tone="warning" title={t("model.goneHint")}>{t("model.gone")}</Badge> : null}
          {model.enabled ? null : <Badge>{t("fields.disabled")}</Badge>}
        </span>
        <span className="flex shrink-0 flex-wrap items-center gap-x-3 text-xs text-muted-foreground @2xl:w-80 @2xl:text-sm">
          <span className="@2xl:flex-1">
            {model.catalog?.context_window && tokens !== reported ? t("model.tokensOf", { tokens, reported }) : t("model.tokens", { tokens })}
          </span>
          {model.vision ?? model.catalog?.vision ? <Eye role="img" aria-label={t("fields.visionHint")} className="h-4 w-4" /> : null}
          {/* Keeps its width without a price, so that the values of all rows line up. */}
          <span className="whitespace-nowrap empty:hidden @2xl:w-34 @2xl:text-right @2xl:empty:inline">
            {price ? <><span className="sr-only">{tColumns(subscription ? "listPrice" : "price")}{" "}</span>{price}</> : null}
          </span>
        </span>
      </span>
    </button>
  );
}
