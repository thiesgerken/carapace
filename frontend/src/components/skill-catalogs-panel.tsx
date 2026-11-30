"use client";

import { CircleCheck, Download, FolderGit2, Loader2, Plus, RefreshCw, Search, TriangleAlert, X } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { useLocale, useTranslations } from "next-intl";

import {
  changeSkillCatalog,
  fetchSkillCatalogs,
  refreshSkillCatalogs,
  type CatalogEntry,
  type SkillCatalog,
  type SkillCatalogs,
  type SkillInstallPreview,
} from "@/lib/api";
import { toCatalogRef } from "@/lib/flake-refs";
import { formatAbsoluteTime } from "@/lib/format-time";

import { SkillIcon } from "./skill-icon";
import { SkillInstallDialog } from "./skill-install-dialog";
import { SkillOrigin } from "./skill-origin";

const POLL_MS = 2000;

function message(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

/** The skills of *catalog* whose name or description contains *filter*, ignoring case. */
export function matching(catalog: SkillCatalog, filter: string): CatalogEntry[] {
  const needle = filter.trim().toLowerCase();
  if (!needle) return catalog.skills;
  return catalog.skills.filter((skill) => `${skill.name} ${skill.description ?? ""}`.toLowerCase().includes(needle));
}

/**
 * The skills of every catalog, grouped by catalog, to install from: Carapace's own and those skills/catalogs.json
 * lists. *onInstalled* hears of an install, after the list here is marked.
 */
export function SkillCatalogsPanel({ server, onInstalled }: { server: string; onInstalled: (preview: SkillInstallPreview) => void }) {
  const t = useTranslations("skills.discover");
  const locale = useLocale();
  const [catalogs, setCatalogs] = useState<SkillCatalogs | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState("");
  const [adding, setAdding] = useState("");
  const [changing, setChanging] = useState(false);
  const [installing, setInstalling] = useState<CatalogEntry | null>(null);

  useEffect(() => {
    let cancelled = false;
    fetchSkillCatalogs(server)
      .then((next) => !cancelled && setCatalogs(next))
      .catch((err) => !cancelled && setError(message(err)));
    return () => {
      cancelled = true;
    };
  }, [server]);

  // Reading a catalog fetches it: follow that until it is done.
  useEffect(() => {
    if (!catalogs?.refreshing) return;
    const timer = window.setTimeout(async () => {
      try {
        setCatalogs(await fetchSkillCatalogs(server));
      } catch (err) {
        setError(message(err));
      }
    }, POLL_MS);
    return () => window.clearTimeout(timer);
  }, [catalogs, server]);

  async function run(action: () => Promise<SkillCatalogs>) {
    setError(null);
    setChanging(true);
    try {
      setCatalogs(await action());
      return true;
    } catch (err) {
      setError(message(err));
      return false;
    } finally {
      setChanging(false);
    }
  }

  const ref = toCatalogRef(adding);
  async function add(event: FormEvent) {
    event.preventDefault();
    if (await run(() => changeSkillCatalog(server, ref, "add"))) setAdding("");
  }

  async function installed(preview: SkillInstallPreview) {
    onInstalled(preview);
    try {
      setCatalogs(await fetchSkillCatalogs(server));
    } catch (err) {
      setError(message(err));
    }
  }

  if (!catalogs) return error ? <p className="text-sm text-destructive">{error}</p> : null;
  const groups = catalogs.catalogs
    .map((catalog) => ({ catalog, skills: matching(catalog, filter) }))
    .filter(({ catalog, skills }) => !filter.trim() || skills.length > 0 || catalog.error);
  return (
    <section className="rounded-lg bg-surface p-4 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <label className="flex min-w-0 flex-1 items-center gap-1.5 rounded-md border border-border bg-background px-2 py-1">
          <Search className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
          <input
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
            placeholder={t("filter")}
            aria-label={t("filter")}
            className="min-w-0 flex-1 bg-transparent text-xs focus-visible:outline-none"
          />
        </label>
        <button
          type="button"
          onClick={() => void run(() => refreshSkillCatalogs(server))}
          disabled={catalogs.refreshing || changing}
          className="inline-flex items-center gap-1.5 rounded-md border border-border px-2.5 py-1 text-xs font-medium transition-colors hover:bg-muted disabled:cursor-not-allowed disabled:opacity-50"
        >
          {catalogs.refreshing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
          {catalogs.refreshing ? t("refreshing") : t("refresh")}
        </button>
      </div>
      <form onSubmit={add} className="mt-2 space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <input
            value={adding}
            onChange={(event) => setAdding(event.target.value)}
            disabled={changing}
            spellCheck={false}
            placeholder={t("addPlaceholder")}
            aria-label={t("addPlaceholder")}
            className="min-w-0 flex-1 rounded-md border border-border bg-background px-2 py-1 font-mono text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
          />
          <button
            type="submit"
            disabled={changing || !ref}
            className="inline-flex items-center gap-1.5 rounded-md border border-border px-2.5 py-1 text-xs font-medium transition-colors hover:bg-muted disabled:cursor-not-allowed disabled:opacity-50"
          >
            <Plus className="h-3.5 w-3.5" />
            {t("add")}
          </button>
        </div>
        {ref && ref !== adding.trim() ? (
          <p className="break-all text-xs text-muted-foreground">
            {t.rich("converted", { ref, code: (chunks) => <code className="font-mono text-foreground">{chunks}</code> })}
          </p>
        ) : null}
      </form>
      {catalogs.catalogs_error ? <p className="mt-2 text-xs text-destructive">{catalogs.catalogs_error}</p> : null}
      {error ? <p className="mt-2 text-xs text-destructive">{error}</p> : null}

      <div className="-mx-2 mt-3 space-y-4">
        {groups.map(({ catalog, skills }) => (
          <section key={catalog.ref} aria-label={catalog.label}>
            <div className="flex flex-wrap items-center gap-x-2 gap-y-1 px-2 text-xs">
              <FolderGit2 aria-hidden="true" className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
              <h3 className="min-w-0 font-medium text-foreground">
                <SkillOrigin origin={catalog.ref} link={catalog.link} />
              </h3>
              {catalog.builtin ? (
                <span className="rounded-sm bg-muted px-1.5 py-0.5 text-muted-foreground">{t("builtin")}</span>
              ) : null}
              {/* When it was read stays in the tooltip, so the heading fits one line beside the repository. */}
              <span
                className="text-muted-foreground"
                title={catalog.checked_at ? t("checkedAt", { date: formatAbsoluteTime(catalog.checked_at, locale) }) : undefined}
              >
                {t("skills", { count: catalog.skills.length })}
              </span>
              {catalog.builtin ? null : (
                <button
                  type="button"
                  onClick={() => void run(() => changeSkillCatalog(server, catalog.ref, "remove"))}
                  disabled={changing}
                  className="ml-auto inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-muted-foreground transition-colors hover:bg-destructive/10 hover:text-destructive disabled:opacity-50"
                >
                  <X className="h-3.5 w-3.5" />
                  {t("remove")}
                </button>
              )}
            </div>
            {catalog.error ? (
              <pre className="mx-2 mt-1 max-h-32 overflow-auto whitespace-pre-wrap break-words rounded-md bg-destructive/10 p-2 font-mono text-[11px] text-destructive">
                {catalog.error}
              </pre>
            ) : null}
            {!catalog.error && catalog.checked_at === null ? (
              <p className="flex items-center gap-2 px-2 pt-1 text-xs text-muted-foreground">
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                {t("reading")}
              </p>
            ) : null}
            <ul className="mt-1 space-y-0.5">
              {skills.map((skill) => (
                <CatalogRow key={skill.name} skill={skill} onInstall={() => setInstalling(skill)} />
              ))}
            </ul>
          </section>
        ))}
      </div>

      {installing ? (
        <SkillInstallDialog
          server={server}
          initialRef={installing.install_ref}
          initialName={installing.name}
          onClose={() => setInstalling(null)}
          onInstalled={(_sources, preview) => void installed(preview)}
        />
      ) : null}
    </section>
  );
}

function CatalogRow({ skill, onInstall }: { skill: CatalogEntry; onInstall: () => void }) {
  const t = useTranslations("skills.discover");
  return (
    <li className="flex min-w-0 items-center gap-2 rounded-lg px-2 py-1.5 hover:bg-muted/60">
      <span className="inline-flex h-4 w-4 shrink-0 items-center justify-center">
        <SkillIcon icon={skill.icon} className="h-4 w-4 text-sm text-muted-foreground" />
      </span>
      <span className="shrink-0 font-medium">{skill.name}</span>
      <span className="min-w-0 flex-1 truncate text-xs text-muted-foreground">
        {skill.description}
        {skill.source ? <span className="ml-1.5 font-mono">{t("from", { source: skill.source })}</span> : null}
      </span>
      {skill.error ? (
        <span role="img" aria-label={t("broken")} title={`${t("broken")}: ${skill.error}`} className="inline-flex h-4 w-4 items-center justify-center">
          <TriangleAlert className="h-3.5 w-3.5 text-warning" />
        </span>
      ) : null}
      {skill.installed_as ? (
        <span className="inline-flex shrink-0 items-center gap-1 text-xs text-success" title={t("installedAs", { name: skill.installed_as })}>
          <CircleCheck className="h-3.5 w-3.5" />
          {t("installed")}
        </span>
      ) : (
        <button
          type="button"
          onClick={onInstall}
          className="inline-flex shrink-0 items-center gap-1 rounded-md px-1.5 py-0.5 text-xs font-medium text-primary transition-colors hover:bg-primary/10"
        >
          <Download className="h-3.5 w-3.5" />
          {t("install")}
        </button>
      )}
    </li>
  );
}
