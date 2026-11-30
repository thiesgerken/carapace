"use client";

import { ArrowUpCircle, ChevronRight, CircleAlert, CircleCheck, CircleX, CloudOff, Folder, FolderGit2, Loader2, Plus, PowerOff, RefreshCw, TriangleAlert } from "lucide-react";
import Link from "next/link";
import { useEffect, useState, type ReactNode } from "react";
import { useLocale, useTranslations } from "next-intl";

import {
  applySkillUpdates,
  checkSkillUpdates,
  fetchSkillSources,
  type KnowledgeSkillConfig,
  type KnowledgeSkillRepo,
  type KnowledgeSkillSource,
  type KnowledgeSkillSources,
  type KnowledgeSkillUpdate,
} from "@/lib/api";
import { useSkillsConfig } from "@/hooks/use-skills-config";
import { formatAbsoluteTime } from "@/lib/format-time";
import { skillHref } from "@/lib/knowledge-links";
import { cn } from "@/lib/utils";

import { SkillBadges, skillSetupGaps } from "./skill-badges";
import { SkillConfigForm } from "./skill-config-form";
import { SkillIcon } from "./skill-icon";
import { SkillInstallDialog } from "./skill-install-dialog";
import { SkillOrigin } from "./skill-origin";
import { SkillUninstallButton } from "./skill-uninstall";
import { Rev, UpdateVerdict } from "./skill-update";

const POLL_MS = 2000;

/** What a row shows of an update the user started and the server has not answered yet. */
type UpdateOverride = Pick<KnowledgeSkillSource, "locked_rev" | "locked_at" | "update">;

/** The row of a skill whose available update is being applied: already current, locked at the available commit. */
function updatedOverride(update: KnowledgeSkillUpdate): UpdateOverride {
  return {
    locked_rev: update.available_rev,
    locked_at: update.available_at,
    update: { state: "current", available_rev: null, available_at: null, detail: "" },
  };
}

function toggled(set: ReadonlySet<string>, key: string): ReadonlySet<string> {
  const next = new Set(set);
  if (!next.delete(key)) next.add(key);
  return next;
}

/** The skills of one repository, or the local ones (no source). */
export interface SkillGroup {
  source: KnowledgeSkillRepo | null;
  skills: KnowledgeSkillSource[];
}

/** The local skills first, then each repository by its label; the skills by name within. */
export function groupSkills(skills: KnowledgeSkillSource[]): SkillGroup[] {
  const groups = new Map<string | null, SkillGroup>();
  for (const skill of skills) {
    const key = skill.source?.label ?? null;
    const group = groups.get(key) ?? { source: skill.source, skills: [] };
    group.skills.push(skill);
    groups.set(key, group);
  }
  return Array.from(groups.values())
    .sort((a, b) => (a.source === null ? -1 : b.source === null ? 1 : a.source.label.localeCompare(b.source.label)))
    .map((group) => ({ ...group, skills: group.skills.toSorted((a, b) => a.name.localeCompare(b.name)) }));
}

/**
 * Every skill skills/flake.nix lists, grouped by where it comes from, one row each: what it does and how it stands, the
 * rest when opened. *initiallyOpen* opens a row, such as that of a skill just installed off.
 */
export function SkillSourcesPanel({ server, initiallyOpen }: { server: string; initiallyOpen?: string }) {
  const t = useTranslations("skills.list");
  const tInstall = useTranslations("skills.install");
  const locale = useLocale();
  const [sources, setSources] = useState<KnowledgeSkillSources | null>(null);
  const [error, setError] = useState<string | null>(null);
  // The skills of the update in flight, at most one at a time: the server refuses a second one per repo.
  const [overrides, setOverrides] = useState<Record<string, UpdateOverride>>({});
  const updating = Object.keys(overrides).length > 0;
  const [open, setOpen] = useState<ReadonlySet<string>>(() => new Set(initiallyOpen ? [initiallyOpen] : []));
  const [installing, setInstalling] = useState(false);
  const { config, error: configError, saving, save, reload: reloadConfig } = useSkillsConfig(server);

  useEffect(() => {
    let cancelled = false;
    fetchSkillSources(server)
      .then((next) => !cancelled && setSources(next))
      .catch((err) => !cancelled && setError(err instanceof Error ? err.message : String(err)));
    return () => {
      cancelled = true;
    };
  }, [server]);

  // A check fetches from every upstream; follow it until it is done.
  useEffect(() => {
    if (!sources?.checking) return;
    const timer = window.setTimeout(async () => {
      try {
        setSources(await fetchSkillSources(server));
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      }
    }, POLL_MS);
    return () => window.clearTimeout(timer);
  }, [sources, server]);

  async function check() {
    setError(null);
    try {
      setSources(await checkSkillUpdates(server));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  /** The skills of *skills* with an update available, as the list shows them (an update in flight counts as done). */
  function withUpdates(skills: KnowledgeSkillSource[]): KnowledgeSkillSource[] {
    return skills.filter((listed) => (overrides[listed.name] ?? listed).update?.state === "available");
  }

  /**
   * Updates the available ones of *skills* in one commit. Shows them updated right away; the server's answer replaces
   * that, or undoes it when the update failed.
   */
  async function apply(skills: KnowledgeSkillSource[]) {
    const batch = skills.flatMap((listed) => (listed.update?.state === "available" ? [[listed.name, listed.update] as const] : []));
    setError(null);
    setOverrides(Object.fromEntries(batch.map(([name, update]) => [name, updatedOverride(update)])));
    try {
      setSources(await applySkillUpdates(server, batch.map(([name]) => name)));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setOverrides({});
    }
  }

  /** The list after an install or uninstall; a skill installed off opens on its settings form. */
  function changed(next: KnowledgeSkillSources, openOn?: string) {
    setSources(next);
    void reloadConfig();
    if (openOn) setOpen((current) => new Set(current).add(openOn));
  }

  function renderRow(listed: KnowledgeSkillSource) {
    const override = overrides[listed.name];
    const skill = override ? { ...listed, ...override } : listed;
    const skillConfig = config?.skills.find((entry) => entry.name === skill.name);
    const expanded = open.has(skill.name);
    return (
      <li key={skill.name} className={cn("rounded-lg transition-colors", expanded ? "bg-background" : "hover:bg-muted/60")}>
        <button
          type="button"
          aria-expanded={expanded}
          onClick={() => setOpen((current) => toggled(current, skill.name))}
          className="flex w-full min-w-0 items-center gap-2 rounded-lg px-2 py-2 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <ChevronRight className={cn("h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform", expanded && "rotate-90")} />
          {/* The slot stays without an icon too, so every row's name starts in the same place. */}
          <span className="inline-flex h-4 w-4 shrink-0 items-center justify-center">
            <SkillIcon icon={skill.icon} className="h-4 w-4 text-sm text-muted-foreground" />
          </span>
          <span className="shrink-0 font-medium">{skill.name}</span>
          <span className="min-w-0 flex-1 truncate text-xs text-muted-foreground">{skill.description}</span>
          <SkillStatus config={skillConfig} update={skill.update} />
        </button>
        {expanded ? (
          <div className="space-y-2 pb-3 pl-7.5 pr-2 text-xs">
            <div className="min-w-0">
              <SkillOrigin origin={skill.origin} link={skill.origin_link} repoShown />
              <div className="mt-1 flex flex-wrap items-center gap-x-1.5 gap-y-1">
                <span className="text-muted-foreground" title={t("locked")}>
                  {skill.path ? t("local") : <Rev rev={skill.locked_rev} at={skill.locked_at} />}
                </span>
                <span aria-hidden="true" className="text-muted-foreground">·</span>
                <UpdateVerdict
                  update={skill.update}
                  applying={override !== undefined}
                  disabled={updating}
                  onApply={() => void apply([listed])}
                />
              </div>
              {/* Its own line, so the words for the row's icons don't wrap into the verdict; empty, it takes no room. */}
              <div className="mt-1 flex flex-wrap items-center gap-2 empty:hidden">
                <SkillBadges overridden={skill.overridden} config={skillConfig} />
              </div>
            </div>
            {skillConfig && config ? (
              // Keyed by config.json's version: a save, or anyone's commit, starts the form afresh.
              <SkillConfigForm
                server={server}
                key={config.base}
                skill={skillConfig}
                saving={saving === skill.name}
                onSave={(enable, settings, credentials) => save(skill.name, enable, settings, credentials)}
              />
            ) : null}
            <div className="flex flex-wrap items-center justify-between gap-2">
              <Link href={skillHref(skill.name)} className="inline-block font-medium text-primary underline-offset-2 hover:underline">
                {t("details")} →
              </Link>
              {/* A local skill is a directory of the repo: removing it is a change to make there. */}
              {skill.path === null ? <SkillUninstallButton server={server} name={skill.name} overridden={skill.overridden} onUninstalled={(next) => changed(next)} /> : null}
            </div>
          </div>
        ) : null}
      </li>
    );
  }

  if (!sources) return error ? <p className="text-sm text-destructive">{error}</p> : null;
  if (sources.skills_error) {
    return (
      <p role="alert" className="rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">
        {sources.skills_error}
      </p>
    );
  }
  return (
    <section className="rounded-lg bg-surface p-4 text-sm">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="text-xs text-muted-foreground" title={sources.checked_at ? formatAbsoluteTime(sources.checked_at, locale) : undefined}>
          {sources.checked_at ? t("checkedAt", { date: formatAbsoluteTime(sources.checked_at, locale) }) : t("neverChecked")}
        </span>
        <button
          type="button"
          onClick={() => setInstalling(true)}
          className="ml-auto inline-flex items-center gap-1.5 rounded-md border border-border px-2.5 py-1 text-xs font-medium transition-colors hover:bg-muted"
        >
          <Plus className="h-3.5 w-3.5" />
          {tInstall("open")}
        </button>
        <button
          type="button"
          onClick={check}
          disabled={sources.checking}
          className="inline-flex items-center gap-1.5 rounded-md border border-border px-2.5 py-1 text-xs font-medium transition-colors hover:bg-muted disabled:cursor-not-allowed disabled:opacity-50"
        >
          {sources.checking ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
          {sources.checking ? t("checking") : t("check")}
        </button>
        {withUpdates(sources.skills).length > 0 ? (
          <UpdateAllButton variant="primary" disabled={updating} onClick={() => void apply(sources.skills)} />
        ) : null}
      </div>
      {installing ? (
        <SkillInstallDialog
          server={server}
          onClose={() => setInstalling(false)}
          onInstalled={(next, preview) => changed(next, preview.missing_settings.length ? preview.name : undefined)}
        />
      ) : null}
      {sources.config_error ? <p className="mt-2 text-xs text-destructive">{sources.config_error}</p> : null}
      {sources.check_error ? <p className="mt-2 text-xs text-destructive">{sources.check_error}</p> : null}
      {error ? <p className="mt-2 text-xs text-destructive">{error}</p> : null}
      {configError ? <p className="mt-2 text-xs text-destructive">{configError}</p> : null}
      <div className="-mx-2 mt-3 space-y-4">
        {groupSkills(sources.skills).map((group) => (
          <section key={group.source?.label ?? ""}>
            {/* Wraps the button below a heading that doesn't fit beside it, rather than breaking the label. */}
            <div className="flex flex-wrap items-center gap-x-2 gap-y-1 pr-2">
              <SkillGroupHeading source={group.source} count={group.skills.length} updates={withUpdates(group.skills).length} />
              {withUpdates(group.skills).length > 0 ? (
                <UpdateAllButton variant="quiet" disabled={updating} onClick={() => void apply(group.skills)} />
              ) : null}
            </div>
            <ul className="mt-1 space-y-0.5">{group.skills.map(renderRow)}</ul>
          </section>
        ))}
      </div>
    </section>
  );
}

/** A group's heading: its repository (linked where the server knows a URL) or "Local", its size and pending updates. */
function SkillGroupHeading({ source, count, updates }: { source: KnowledgeSkillRepo | null; count: number; updates: number }) {
  const t = useTranslations("skills.list.group");
  const labelClass = "break-all font-mono font-medium text-foreground";
  const Icon = source === null ? Folder : FolderGit2;
  return (
    <h3 className="flex flex-wrap items-baseline gap-x-2 px-2 text-xs">
      <Icon aria-hidden="true" className="h-3.5 w-3.5 shrink-0 self-center text-muted-foreground" />
      {source === null ? (
        <span className="font-medium text-foreground">{t("local")}</span>
      ) : source.url ? (
        <a href={source.url} target="_blank" rel="noreferrer" className={cn(labelClass, "underline-offset-2 hover:underline")}>
          {source.label}
        </a>
      ) : (
        <span className={labelClass}>{source.label}</span>
      )}
      <span className="text-muted-foreground">{t("skills", { count })}</span>
      {updates > 0 ? <span className="text-primary">{t("updates", { count: updates })}</span> : null}
    </h3>
  );
}

/** The list's one main action is the global button (*primary*); a group's (*quiet*) stays as light as its heading. */
function UpdateAllButton({ variant, disabled, onClick }: { variant: "primary" | "quiet"; disabled: boolean; onClick: () => void }) {
  const t = useTranslations("skills.list");
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className={cn(
        "inline-flex shrink-0 items-center gap-1.5 rounded-md text-xs font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50",
        variant === "primary"
          ? "bg-primary px-2.5 py-1 text-primary-foreground hover:bg-primary/90"
          : "ml-auto px-1.5 py-0.5 text-primary hover:bg-primary/10",
      )}
    >
      <ArrowUpCircle className="h-3.5 w-3.5" />
      {t("updateAll")}
    </button>
  );
}

function StatusIcon({ label, children }: { label: string; children: ReactNode }) {
  return (
    <span role="img" aria-label={label} title={label} className="inline-flex h-4 w-4 items-center justify-center">
      {children}
    </span>
  );
}

/** The row's state at a glance, icons only with their words in the tooltip: setup gaps, update, build. */
function SkillStatus({ config, update }: { config: KnowledgeSkillConfig | undefined; update: KnowledgeSkillSource["update"] }) {
  const t = useTranslations("skills");
  const { needsConfig, unbound } = skillSetupGaps(config);
  const gaps = [needsConfig ? t("badges.needsConfig") : null, unbound ? t("badges.credentialUnbound") : null]
    .filter((gap) => gap !== null)
    .join(" · ");
  return (
    <span className="flex shrink-0 items-center gap-1.5">
      {gaps ? (
        <StatusIcon label={gaps}>
          <TriangleAlert className="h-3.5 w-3.5 text-warning" />
        </StatusIcon>
      ) : null}
      {update?.state === "available" ? (
        <StatusIcon label={t("list.update.available")}>
          <span className="h-2 w-2 rounded-full bg-primary" />
        </StatusIcon>
      ) : update?.state === "outdated" || update?.state === "failed" ? (
        <StatusIcon label={[t(`list.update.${update.state}`), update.detail].filter(Boolean).join(": ")}>
          <CircleAlert className="h-3.5 w-3.5 text-warning" />
        </StatusIcon>
      ) : null}
      {config ? <BuildIcon config={config} /> : null}
    </span>
  );
}

function BuildIcon({ config }: { config: KnowledgeSkillConfig }) {
  const t = useTranslations("skills");
  if (!config.enabled) {
    return (
      <StatusIcon label={t("list.off")}>
        <PowerOff className="h-3.5 w-3.5 text-muted-foreground" />
      </StatusIcon>
    );
  }
  const label = t(`build.state.${config.state}`);
  switch (config.state) {
    case "succeeded":
      return (
        <StatusIcon label={label}>
          <CircleCheck className="h-3.5 w-3.5 text-success" />
        </StatusIcon>
      );
    case "building":
      return (
        <StatusIcon label={label}>
          <Loader2 className="h-3.5 w-3.5 animate-spin text-muted-foreground" />
        </StatusIcon>
      );
    case "failed":
      return (
        <StatusIcon label={label}>
          <CircleX className="h-3.5 w-3.5 text-destructive" />
        </StatusIcon>
      );
    case "unavailable":
      return (
        <StatusIcon label={label}>
          <CloudOff className="h-3.5 w-3.5 text-muted-foreground" />
        </StatusIcon>
      );
  }
}
