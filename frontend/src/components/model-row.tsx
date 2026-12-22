"use client";

import { Bot, Database, Eye, FoldVertical, Lightbulb, Shield, Type, type LucideIcon } from "lucide-react";
import { useTranslations } from "next-intl";
import type { ReactNode } from "react";

import { ModelLogo } from "@/components/brand-logos";
import type { PlatformModelEntryInfo } from "@/lib/api";
import { MODEL_ROLE_LABELS, type ModelRole } from "@/lib/model-roles";
import { cn } from "@/lib/utils";

/** Mirrors DEFAULT_CONTEXT_WINDOW_TOKENS in src/carapace/models/config.py. */
export const DEFAULT_CONTEXT_WINDOW = 200_000;

const ROLE_ICONS: Record<ModelRole, LucideIcon> = {
  agent: Bot,
  sentinel: Shield,
  title: Type,
  compaction: FoldVertical,
  memory_low: Database,
  memory_high: Database,
};

const compactNumber = new Intl.NumberFormat("en", { notation: "compact", maximumSignificantDigits: 3 });

/** "200k", "1M": the same in every language, like the model names around it. */
export function compactTokens(tokens: number): string {
  return compactNumber.format(tokens).replace("K", "k");
}

function Badge({ icon: Icon, accent = false, children }: { icon?: LucideIcon; accent?: boolean; children: ReactNode }) {
  return (
    <span className={cn("inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-xs", accent ? "bg-primary/15 text-primary" : "bg-muted text-muted-foreground")}>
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

/** One model in its connection's list, a button that opens the model's settings. */
export function ModelRow({ prefix, model, roles, onOpen }: {
  prefix: string;
  model: PlatformModelEntryInfo;
  roles: ModelRole[];
  onOpen: () => void;
}) {
  const t = useTranslations("platformSettings");
  // A migrated model can have an ID without its connection's prefix.
  const idPrefix = model.id.startsWith(`${prefix}:`) ? `${prefix}:` : "";
  const ownId = model.id.slice(idPrefix.length);
  const reported = model.catalog?.context_window ?? null;
  const window = model.max_input_tokens ?? reported ?? DEFAULT_CONTEXT_WINDOW;
  const limited = reported !== null && window !== reported;
  return (
    <button
      type="button"
      onClick={onOpen}
      className="flex w-full items-start gap-3 px-4 py-3 text-left transition-colors hover:bg-muted/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring sm:items-center sm:px-5"
    >
      <ModelLogo name={model.name} className={cn("mt-0.5 h-5 w-5 shrink-0 sm:mt-0", !model.enabled && "opacity-50")} />
      <span className="flex min-w-0 flex-1 flex-col gap-x-4 gap-y-1.5 sm:flex-row sm:items-center">
        <span className="flex min-w-0 flex-1 flex-wrap items-center gap-x-3 gap-y-1.5">
          <span className="break-all font-mono text-sm text-muted-foreground">
            {idPrefix}<span className={model.enabled ? "text-foreground" : undefined}>{ownId}</span>
          </span>
          {model.name === ownId ? null : <span className="break-all font-mono text-xs text-muted-foreground">{model.name}</span>}
          {roles.map((role) => <Badge key={role} icon={ROLE_ICONS[role]} accent>{t(`fields.${MODEL_ROLE_LABELS[role]}`)}</Badge>)}
          <ThinkingBadge {...model} />
          {model.enabled ? null : <Badge>{t("fields.disabled")}</Badge>}
        </span>
        <span className="flex shrink-0 items-center gap-3 text-xs text-muted-foreground sm:w-44 sm:text-sm">
          <span className="sm:flex-1">
            {limited
              ? t("model.tokensOf", { tokens: compactTokens(window), reported: compactTokens(reported) })
              : t("model.tokens", { tokens: compactTokens(window) })}
          </span>
          {model.vision ?? model.catalog?.vision ? <Eye role="img" aria-label={t("fields.visionHint")} className="h-4 w-4" /> : null}
        </span>
      </span>
    </button>
  );
}
