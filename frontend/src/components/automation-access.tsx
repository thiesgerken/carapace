"use client";

import { useEffect, useId, useState, type ReactNode } from "react";
import { Check, GitBranch, KeyRound, Puzzle, TriangleAlert, X } from "lucide-react";
import { useTranslations } from "next-intl";
import { Group, OptionSwitch, Segmented } from "@/components/automation-options";
import { CredentialPicker } from "@/components/credential-picker";
import { SkillIcon } from "@/components/skill-icon";
import { fetchSkillSources, type KnowledgeSkillSource } from "@/lib/api";
import type { AutomationAccess, AutomationDefinition } from "@/lib/types";
import { cn } from "@/lib/utils";

export type AccessField = "skills" | "credentials" | "knowledge_push";

/**
 * Which skills, credentials and knowledge pushes the sessions an automation creates get. Every control saves at once;
 * what the settings come to (the declared paths, missing skills) is the server's *access*, null before the first save.
 */
export function AccessGroup({
  server,
  definition,
  access,
  applies,
  disabled,
  onSave,
}: {
  server: string;
  definition: AutomationDefinition;
  access: AutomationAccess | null;
  /** False with a persistent session, whose sessions these limits do not cover. */
  applies: boolean;
  disabled: boolean;
  onSave: (field: AccessField, patch: Partial<AutomationDefinition>) => void;
}) {
  const t = useTranslations("automations.access");
  const off = disabled || !applies;
  const limited = definition.credentials !== null;
  const extra = definition.credentials?.extra ?? [];
  const pickerId = useId();

  return (
    <Group title={t("title")}>
      <p className="text-xs text-muted-foreground">{applies ? t("help") : t("persistentHint")}</p>

      <Subsection title={t("skills")}>
        <Segmented
          label={t("skills")}
          value={definition.skills !== null}
          disabled={off}
          options={[
            { value: false, label: t("allSkills") },
            { value: true, label: t("onlyTheseSkills") },
          ]}
          onChange={(only) => onSave("skills", { skills: only ? [] : null })}
        />
        {definition.skills === null ? null : (
          <SkillChoice server={server} listed={definition.skills} access={access} disabled={off} onChange={(skills) => onSave("skills", { skills })} />
        )}
      </Subsection>

      <Subsection title={t("credentials")}>
        <OptionSwitch
          icon={KeyRound}
          label={t("declaredOnly")}
          help={t("declaredOnlyHelp")}
          checked={limited}
          disabled={off}
          onChange={(on) => onSave("credentials", { credentials: on ? { extra: [] } : null })}
        />
        <div className="flex flex-col gap-1">
          <span className="text-xs text-muted-foreground">{t("declared")}</span>
          {access === null ? (
            <p className="text-xs text-muted-foreground">{t("declaredAfterSave")}</p>
          ) : access.declared.length === 0 ? (
            <p className="text-xs text-muted-foreground">{t("noneDeclared")}</p>
          ) : (
            <ul className="flex flex-col gap-0.5">
              {access.declared.map((entry) => (
                <li key={`${entry.skill}/${entry.slot}`} className="flex flex-wrap items-baseline gap-x-2 text-xs">
                  <span className="break-all font-mono text-foreground">{entry.vault_path}</span>
                  <span className="text-muted-foreground">{t("boundBy", { skill: entry.skill, slot: entry.slot })}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
        {limited ? (
          <div className="flex flex-col gap-1">
            <label htmlFor={pickerId} className="text-xs text-muted-foreground">
              {t("extra")}
            </label>
            {extra.length > 0 ? (
              <ul className="flex flex-col gap-0.5">
                {extra.map((path) => (
                  <li key={path} className="flex items-center gap-2 text-xs">
                    <span className="min-w-0 flex-1 break-all font-mono">{path}</span>
                    <button
                      type="button"
                      disabled={off}
                      aria-label={t("removeExtra", { path })}
                      title={t("removeExtra", { path })}
                      onClick={() => onSave("credentials", { credentials: { extra: extra.filter((entry) => entry !== path) } })}
                      className="rounded-md p-1 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground disabled:opacity-50"
                    >
                      <X className="h-3.5 w-3.5" aria-hidden="true" />
                    </button>
                  </li>
                ))}
              </ul>
            ) : null}
            <CredentialPicker
              id={pickerId}
              server={server}
              value={null}
              disabled={off}
              onChange={(path) => {
                if (!extra.includes(path)) onSave("credentials", { credentials: { extra: [...extra, path] } });
              }}
            />
          </div>
        ) : null}
      </Subsection>

      <Subsection title={t("knowledge")}>
        <OptionSwitch
          icon={GitBranch}
          label={t("knowledgePush")}
          help={t("knowledgePushHelp")}
          hint={definition.knowledge_push && limited ? t("configStaysLocked") : undefined}
          checked={definition.knowledge_push}
          disabled={off}
          onChange={(on) => onSave("knowledge_push", { knowledge_push: on })}
        />
      </Subsection>
    </Group>
  );
}

function Subsection({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-2 pt-1">
      <h4 className="text-xs font-medium text-muted-foreground">{title}</h4>
      {children}
    </div>
  );
}

/** The user's skills as toggles with their icons; a listed skill the repo lacks or turns off stays, marked. */
function SkillChoice({
  server,
  listed,
  access,
  disabled,
  onChange,
}: {
  server: string;
  listed: string[];
  access: AutomationAccess | null;
  disabled: boolean;
  onChange: (skills: string[]) => void;
}) {
  const t = useTranslations("automations.access");
  const [skills, setSkills] = useState<KnowledgeSkillSource[]>([]);

  useEffect(() => {
    let cancelled = false;
    fetchSkillSources(server)
      .then((sources) => !cancelled && setSkills(sources.skills))
      // Without the list the listed skills still show and can be removed.
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [server]);

  const icons = new Map(skills.map((skill) => [skill.name, skill.icon]));
  const names = [...skills.map((skill) => skill.name), ...listed.filter((name) => !icons.has(name))];

  function problem(name: string): string | null {
    if (access?.missing_skills.includes(name)) return t("missing");
    if (access?.disabled_skills.includes(name)) return t("turnedOff");
    return null;
  }

  return (
    <>
      {listed.length === 0 ? <p className="text-xs text-muted-foreground">{t("noSkills")}</p> : null}
      <div role="group" aria-label={t("skillList")} className="flex flex-wrap gap-1.5">
        {names.map((name) => {
          const on = listed.includes(name);
          const issue = on ? problem(name) : null;
          return (
            <button
              key={name}
              type="button"
              aria-pressed={on}
              disabled={disabled}
              title={issue ?? undefined}
              onClick={() => onChange(on ? listed.filter((entry) => entry !== name) : [...listed, name])}
              className={cn(
                "inline-flex h-7 items-center gap-1.5 rounded-md px-2 text-[13px] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-60",
                on ? "bg-background font-medium text-foreground" : "text-muted-foreground hover:bg-muted hover:text-foreground",
              )}
            >
              <SkillIcon icon={icons.get(name)} className="h-3.5 w-3.5 text-xs" fallback={<Puzzle className="h-3.5 w-3.5" aria-hidden="true" />} />
              {name}
              {issue ? (
                <span className="inline-flex items-center gap-1 text-xs font-normal text-warning">
                  <TriangleAlert className="h-3 w-3" aria-hidden="true" />
                  {issue}
                </span>
              ) : on ? (
                <Check className="h-3 w-3 text-muted-foreground" aria-hidden="true" />
              ) : null}
            </button>
          );
        })}
      </div>
    </>
  );
}
