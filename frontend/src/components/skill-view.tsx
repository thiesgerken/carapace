"use client";

import { BookText, ChevronRight, FolderOpen, GitBranch, Loader2, Puzzle, SlidersHorizontal } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";

import { MarkdownContent } from "@/components/markdown-content";
import { useSkillsConfig } from "@/hooks/use-skills-config";
import { applySkillUpdates, fetchSkill, retrySkillBuild, type KnowledgeSkillDetail } from "@/lib/api";
import { knowledgeBrowseHref } from "@/lib/knowledge-links";

import { SkillBadges } from "./skill-badges";
import { SkillBuildPanel } from "./skill-build-panel";
import { SkillConfigForm } from "./skill-config-form";
import { SkillIcon } from "./skill-icon";
import { SkillOrigin } from "./skill-origin";
import { SkillUninstallButton } from "./skill-uninstall";
import { Rev, UpdateVerdict } from "./skill-update";

const POLL_MS = 3000;

function message(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

/**
 * One skill skills/flake.nix lists, addressed by its name: the same page for local, shared and overridden skills.
 * *onUninstalled* leaves the page of a skill that is gone.
 */
export function SkillView({ server, name, onUninstalled }: { server: string; name: string; onUninstalled: () => void }) {
  const t = useTranslations("skills");
  const tList = useTranslations("skills.list");
  const [loaded, setLoaded] = useState<KnowledgeSkillDetail | null>(null);
  const [failure, setFailure] = useState<{ name: string; message: string } | null>(null);
  const [applying, setApplying] = useState(false);
  // Bumped to read the skill again: after an update or a settings save, and while it builds.
  const [reloadToken, setReloadToken] = useState(0);
  const { config, error: configError, saving, save } = useSkillsConfig(server);
  // What another name loaded, or why it failed, must not show while this one loads.
  const skill = loaded?.name === name ? loaded : null;
  const error = failure?.name === name ? failure.message : null;
  const skillConfig = config?.skills.find((entry) => entry.name === name);

  useEffect(() => {
    let cancelled = false;
    fetchSkill(server, name)
      .then((next) => {
        if (cancelled) return;
        setLoaded(next);
        setFailure(null);
      })
      .catch((err) => !cancelled && setFailure({ name, message: message(err) }));
    return () => {
      cancelled = true;
    };
  }, [server, name, reloadToken]);

  // A build takes seconds to minutes, and its description and SKILL.md come with it: follow it until it settles.
  useEffect(() => {
    if (skill?.build.state !== "building") return;
    const timer = window.setTimeout(() => setReloadToken((token) => token + 1), POLL_MS);
    return () => window.clearTimeout(timer);
  }, [skill]);

  async function retry() {
    const build = await retrySkillBuild(server, name);
    setLoaded((current) => (current?.name === name ? { ...current, build } : current));
  }

  async function apply() {
    setFailure(null);
    setApplying(true);
    try {
      await applySkillUpdates(server, [name]);
      setReloadToken((token) => token + 1);
    } catch (err) {
      setFailure({ name, message: message(err) });
    } finally {
      setApplying(false);
    }
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
      <div className="mx-auto flex w-full max-w-3xl flex-col gap-4 px-5 py-5 sm:px-6">
        <nav aria-label={t("title")} className="flex min-w-0 items-center gap-1 text-sm">
          <Link
            href="/skills"
            className="shrink-0 rounded-sm font-medium text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            {t("title")}
          </Link>
          <ChevronRight className="h-3.5 w-3.5 shrink-0 text-muted-foreground/60" />
          <span className="truncate font-medium text-foreground">{name}</span>
        </nav>

        {error ? <p role="alert" className="text-sm text-destructive">{error}</p> : null}
        {configError ? <p className="text-sm text-destructive">{configError}</p> : null}

        {skill ? (
          <>
            <section className="rounded-lg bg-surface p-4">
              <div className="flex flex-wrap items-center gap-2">
                {skill.build.icon ? (
                  <SkillIcon icon={skill.build.icon} className="h-5 w-5 text-lg text-accent-foreground/70" />
                ) : (
                  <Puzzle className="h-4 w-4 shrink-0 text-accent-foreground/70" />
                )}
                <h1 className="min-w-0 break-all font-mono text-lg font-semibold">{skill.name}</h1>
                <SkillBadges overridden={skill.build.overridden} config={skillConfig} />
                <div className="ml-auto flex items-center gap-1">
                  {skill.path ? (
                    <Link
                      href={knowledgeBrowseHref(skill.path)}
                      className="inline-flex items-center gap-1.5 rounded-md px-2 py-1 text-xs font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
                    >
                      <FolderOpen className="h-3.5 w-3.5" />
                      {t("files")}
                    </Link>
                  ) : null}
                  {skill.local ? null : <SkillUninstallButton server={server} name={name} overridden={skill.build.overridden} onUninstalled={onUninstalled} />}
                </div>
              </div>
              {skill.build.description ? <p className="mt-1.5 text-sm text-muted-foreground">{skill.build.description}</p> : null}
            </section>

            <SkillBuildPanel build={skill.build} onRetry={retry} />

            {skillConfig && config ? (
              <section className="rounded-lg bg-surface p-4 text-sm">
                <h2 className="mb-3 flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
                  <SlidersHorizontal className="h-3.5 w-3.5" />
                  {t("settings")}
                </h2>
                {/* Keyed by config.json's version: a save, or anyone's commit, starts the form afresh. */}
                <SkillConfigForm
                  server={server}
                  key={config.base}
                  skill={skillConfig}
                  saving={saving === name}
                  onSave={async (enable, settings, credentials) => {
                    await save(name, enable, settings, credentials);
                    setReloadToken((token) => token + 1);
                  }}
                />
              </section>
            ) : null}

            <section className="rounded-lg bg-surface p-4 text-sm">
              <h2 className="mb-2 flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
                <GitBranch className="h-3.5 w-3.5" />
                {t("origin")}
              </h2>
              <div className="text-xs">
                <SkillOrigin origin={skill.origin} link={skill.origin_link} />
                <div className="mt-1 flex flex-wrap items-center gap-x-1.5 gap-y-1">
                  <span className="text-muted-foreground" title={tList("locked")}>
                    {skill.locked_rev || skill.locked_at ? <Rev rev={skill.locked_rev} at={skill.locked_at} /> : tList("local")}
                  </span>
                  <span aria-hidden="true" className="text-muted-foreground">·</span>
                  <UpdateVerdict update={skill.update} applying={applying} building={skill.build.state === "building"} onApply={apply} />
                </div>
              </div>
            </section>

            <section>
              <h2 className="mb-2 flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
                <BookText className="h-3.5 w-3.5" />
                SKILL.md
              </h2>
              {skill.skill_md ? (
                <MarkdownContent content={skill.skill_md} />
              ) : (
                <p className="text-sm text-muted-foreground">{t("noSkillMd")}</p>
              )}
            </section>
          </>
        ) : error ? null : (
          <div className="flex items-center gap-2 py-8 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" />
            {t("loading")}
          </div>
        )}
      </div>
    </div>
  );
}
