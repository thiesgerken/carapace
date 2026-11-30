import { CircleAlert } from "lucide-react";
import { useTranslations } from "next-intl";

import type { KnowledgeSkillConfig } from "@/lib/api";

/** What an enabled skill lacks before all of it works: a required setting, a credential binding. */
export function skillSetupGaps(config: KnowledgeSkillConfig | undefined): { needsConfig: boolean; unbound: boolean } {
  // A skill that is off needs neither: Nix asks it for no values, and nothing runs its commands.
  const active = config?.enabled ?? false;
  return {
    needsConfig: active && (config?.settings?.some((setting) => setting.missing) ?? false),
    // Every declared slot is needed by some command, so an unbound one refuses part of the skill.
    unbound: active && (config?.credentials?.some((slot) => slot.binding === null) ?? false),
  };
}

/** How a skill is set up and what it lacks, on the skill list and the skill's page. */
export function SkillBadges({ overridden, config }: { overridden: boolean; config: KnowledgeSkillConfig | undefined }) {
  const t = useTranslations("skills.badges");
  const { needsConfig, unbound } = skillSetupGaps(config);
  return (
    <>
      {config && !config.enabled ? (
        <span className="rounded bg-muted px-1.5 text-[11px] font-normal text-muted-foreground">{t("off")}</span>
      ) : null}
      {overridden ? (
        <span className="rounded bg-info/10 px-1.5 text-[11px] font-normal text-info" title={t("overriddenHint")}>
          {t("overridden")}
        </span>
      ) : null}
      {needsConfig ? (
        <span className="inline-flex items-center gap-1 text-[11px] font-normal text-warning">
          <CircleAlert className="h-3 w-3" />
          {t("needsConfig")}
        </span>
      ) : null}
      {unbound ? (
        <span className="inline-flex items-center gap-1 text-[11px] font-normal text-warning">
          <CircleAlert className="h-3 w-3" />
          {t("credentialUnbound")}
        </span>
      ) : null}
    </>
  );
}
