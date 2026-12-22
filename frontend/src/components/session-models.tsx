"use client";

import { Link2, Link2Off } from "lucide-react";
import { useTranslations } from "next-intl";

import { ModelPicker, withSelectedModelOption } from "@/components/model-picker";
import { useDefaultChoice } from "@/hooks/use-default-models";
import type { AvailableModelInfo, EffectiveDefaultModels } from "@/lib/api";
import type { SessionInfo } from "@/lib/types";
import { cn } from "@/lib/utils";

const ROLES = [
  { role: "agent", label: "agentModel" },
  { role: "sentinel", label: "sentinelModel" },
] as const;

/** The pickers for a session's agent and sentinel model, which can be linked so that both change together. */
export function SessionModels({ session, entries, defaults, linked, onToggleLinked, onChange, disabled, error }: {
  session: SessionInfo | null | undefined;
  entries: AvailableModelInfo[];
  defaults: EffectiveDefaultModels | null;
  linked: boolean;
  onToggleLinked: () => void;
  onChange: (role: "agent" | "sentinel", model: string | null) => void;
  disabled: boolean;
  error: string | null;
}) {
  const t = useTranslations("automations.fields");
  const defaultChoice = useDefaultChoice();
  const LinkIcon = linked ? Link2 : Link2Off;
  return (
    <section className="py-4">
      <div className="flex items-center justify-between gap-2">
        <div className="text-xs font-medium text-muted-foreground">{t("models")}</div>
        <button
          type="button"
          onClick={onToggleLinked}
          aria-pressed={linked}
          aria-label={t(linked ? "modelsLinked" : "modelsUnlinked")}
          title={t(linked ? "modelsLinkedHelp" : "modelsUnlinkedHelp")}
          className={cn(
            "inline-flex h-7 w-7 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground",
            linked && "text-primary",
          )}
        >
          <LinkIcon className="h-3.5 w-3.5" />
        </button>
      </div>

      <div className="mt-3 space-y-3">
        {ROLES.map(({ role, label }) => {
          const model = session?.[`${role}_model_name`];
          return (
            <label key={role} className="space-y-1.5">
              <span className="text-xs font-medium text-muted-foreground">{t(label)}</span>
              <ModelPicker
                value={model}
                entries={withSelectedModelOption(entries, model)}
                onChange={(value) => onChange(role, value)}
                disabled={disabled}
                {...defaultChoice(defaults?.[role])}
              />
            </label>
          );
        })}
      </div>

      {error ? <div className="mt-3 text-xs text-destructive">{error}</div> : null}
    </section>
  );
}
