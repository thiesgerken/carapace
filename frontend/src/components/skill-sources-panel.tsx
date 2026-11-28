"use client";

import { Loader2, RefreshCw, SlidersHorizontal } from "lucide-react";
import Link from "next/link";
import { Fragment, useEffect, useState } from "react";
import { useLocale, useTranslations } from "next-intl";

import { applySkillUpdate, checkSkillUpdates, fetchSkillSources, type KnowledgeSkillSources } from "@/lib/api";
import { useSkillsConfig } from "@/hooks/use-skills-config";
import { formatAbsoluteTime } from "@/lib/format-time";
import { skillHref } from "@/lib/knowledge-links";

import { SkillBadges } from "./skill-badges";
import { SkillConfigForm } from "./skill-config-form";
import { Rev, UpdateVerdict } from "./skill-update";

const POLL_MS = 2000;

/** Every skill skills/flake.nix lists: where it comes from, what is locked, and whether something newer is there. */
export function SkillSourcesPanel({ server }: { server: string }) {
  const t = useTranslations("skills.list");
  const locale = useLocale();
  const [sources, setSources] = useState<KnowledgeSkillSources | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [applying, setApplying] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const { config, error: configError, saving, save } = useSkillsConfig(server);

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

  async function apply(name: string) {
    setError(null);
    setApplying(name);
    try {
      setSources(await applySkillUpdate(server, name));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setApplying(null);
    }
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
          onClick={check}
          disabled={sources.checking}
          className="ml-auto inline-flex items-center gap-1.5 rounded-md border border-border px-2.5 py-1 text-xs font-medium transition-colors hover:bg-muted disabled:cursor-not-allowed disabled:opacity-50"
        >
          {sources.checking ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
          {sources.checking ? t("checking") : t("check")}
        </button>
      </div>
      {sources.config_error ? <p className="mt-2 text-xs text-destructive">{sources.config_error}</p> : null}
      {sources.check_error ? <p className="mt-2 text-xs text-destructive">{sources.check_error}</p> : null}
      {error ? <p className="mt-2 text-xs text-destructive">{error}</p> : null}
      {configError ? <p className="mt-2 text-xs text-destructive">{configError}</p> : null}
      <table className="mt-3 w-full text-left text-xs">
        <thead className="text-muted-foreground">
          <tr className="border-b border-border">
            <th className="py-1.5 pr-3 font-medium">{t("columns.skill")}</th>
            <th className="w-2/5 py-1.5 font-medium">{t("columns.update")}</th>
          </tr>
        </thead>
        <tbody>
          {sources.skills.map((skill) => {
            const skillConfig = config?.skills.find((entry) => entry.name === skill.name);
            return (
              <Fragment key={skill.name}>
                <tr className="border-b border-border/60 align-top last:border-0">
                  <td className="py-2 pr-3">
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-1 font-medium">
                      <Link href={skillHref(skill.name)} className="underline-offset-2 hover:underline">
                        {skill.name}
                      </Link>
                      <SkillBadges overridden={skill.overridden} config={skillConfig} />
                      {skillConfig ? (
                        <button
                          type="button"
                          aria-expanded={open === skill.name}
                          onClick={() => setOpen(open === skill.name ? null : skill.name)}
                          className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] font-normal text-muted-foreground hover:bg-muted"
                        >
                          <SlidersHorizontal className="h-3 w-3" />
                          {t("configure")}
                        </button>
                      ) : null}
                    </div>
                    {/* Origin and what is locked under the name, so the verdict keeps its column on a phone. */}
                    <code className="mt-0.5 block break-all font-mono text-muted-foreground" title={t("columns.origin")}>
                      {skill.origin}
                    </code>
                    <div className="mt-0.5 text-muted-foreground" title={t("columns.locked")}>
                      {skill.path ? t("local") : <Rev rev={skill.locked_rev} at={skill.locked_at} />}
                    </div>
                  </td>
                  <td className="py-2">
                    <UpdateVerdict update={skill.update} applying={applying !== null} onApply={() => apply(skill.name)} />
                  </td>
                </tr>
                {open === skill.name && skillConfig && config ? (
                  <tr className="border-b border-border/60">
                    <td colSpan={2} className="pb-3">
                      {/* Keyed by config.json's version: a save, or anyone's commit, starts the form afresh. */}
                      <SkillConfigForm
                        server={server}
                        key={config.base}
                        skill={skillConfig}
                        saving={saving === skill.name}
                        onSave={(enable, settings, credentials) => save(skill.name, enable, settings, credentials)}
                      />
                    </td>
                  </tr>
                ) : null}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </section>
  );
}
