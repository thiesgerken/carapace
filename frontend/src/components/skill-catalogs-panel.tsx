"use client";

import { CircleCheck, Download, Loader2, Plus, RefreshCw, TriangleAlert, X } from "lucide-react";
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
import { cn } from "@/lib/utils";

import { SkillInstallDialog } from "./skill-install-dialog";
import { QUIET_BUTTON, SKILL_ROW, SkillGroupHeading, SkillRowSummary, TOOLBAR_INPUT } from "./skill-list";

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
        <input
          value={filter}
          onChange={(event) => setFilter(event.target.value)}
          placeholder={t("filter")}
          aria-label={t("filter")}
          className={cn(TOOLBAR_INPUT, "flex-1")}
        />
        <button
          type="button"
          onClick={() => void run(() => refreshSkillCatalogs(server))}
          disabled={catalogs.refreshing || changing}
          className={QUIET_BUTTON}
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
            className={cn(TOOLBAR_INPUT, "flex-1 font-mono")}
          />
          <button type="submit" disabled={changing || !ref} className={QUIET_BUTTON}>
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
          <CatalogGroup
            key={catalog.ref}
            catalog={catalog}
            skills={skills}
            changing={changing}
            onRemove={() => void run(() => changeSkillCatalog(server, catalog.ref, "remove"))}
            onInstall={setInstalling}
          />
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

/** One catalog's group, headed like a repository's group of installed skills, with its directory and branch or tag. */
function CatalogGroup({
  catalog,
  skills,
  changing,
  onRemove,
  onInstall,
}: {
  catalog: SkillCatalog;
  /** Those of its skills the filter lets through. */
  skills: CatalogEntry[];
  changing: boolean;
  onRemove: () => void;
  onInstall: (skill: CatalogEntry) => void;
}) {
  const t = useTranslations("skills.discover");
  const tOrigin = useTranslations("skills.originLink");
  const locale = useLocale();
  const { link } = catalog;
  const read = catalog.checked_at ? t("checkedAt", { date: formatAbsoluteTime(catalog.checked_at, locale) }) : undefined;
  return (
    <section aria-label={catalog.label}>
      {/* Wraps Remove below a heading that doesn't fit beside it, as Update all does on the installed list. */}
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 pr-2">
        <SkillGroupHeading
          // Not read yet, or it could not be: the reference is all there is to show.
          label={link?.label ?? catalog.ref}
          url={link?.url ?? null}
          title={read ? `${catalog.ref} · ${read}` : catalog.ref}
          count={catalog.skills.length}
          details={
            <>
              {link?.dir ? <span className="break-all font-mono text-muted-foreground">{link.dir}</span> : null}
              {link?.ref ? (
                <span className="rounded bg-muted px-1.5 font-mono text-[11px] text-muted-foreground" title={tOrigin("ref")}>
                  {link.ref}
                </span>
              ) : null}
              {catalog.builtin ? <span className="rounded bg-muted px-1.5 text-muted-foreground">{t("builtin")}</span> : null}
            </>
          }
        />
        {catalog.builtin ? null : (
          <button
            type="button"
            onClick={onRemove}
            disabled={changing}
            className="ml-auto inline-flex shrink-0 items-center gap-1 rounded-md px-1.5 py-0.5 text-xs font-medium text-muted-foreground transition-colors hover:bg-destructive/10 hover:text-destructive disabled:opacity-50"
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
          <CatalogRow key={skill.name} skill={skill} onInstall={() => onInstall(skill)} />
        ))}
      </ul>
    </section>
  );
}

function CatalogRow({ skill, onInstall }: { skill: CatalogEntry; onInstall: () => void }) {
  const t = useTranslations("skills.discover");
  return (
    <li className={cn(SKILL_ROW, "transition-colors hover:bg-muted/60")}>
      <SkillRowSummary
        icon={skill.icon}
        name={skill.name}
        description={
          <>
            {skill.description}
            {skill.source ? <span className="ml-1.5 font-mono">{t("from", { source: skill.source })}</span> : null}
          </>
        }
      />
      {skill.error ? (
        <span role="img" aria-label={t("broken")} title={`${t("broken")}: ${skill.error}`} className="inline-flex h-4 w-4 shrink-0 items-center justify-center">
          <TriangleAlert className="h-3.5 w-3.5 text-warning" />
        </span>
      ) : null}
      {skill.installed_as ? (
        <span className="inline-flex shrink-0 items-center gap-1 text-xs text-muted-foreground" title={t("installedAs", { name: skill.installed_as })}>
          <CircleCheck className="h-3.5 w-3.5" />
          {t("installed")}
        </span>
      ) : (
        // -my-1: the button is taller than a line of text, and the row keeps the height of the others.
        <button type="button" onClick={onInstall} className={cn(QUIET_BUTTON, "-my-1")}>
          <Download className="h-3.5 w-3.5" />
          {t("install")}
        </button>
      )}
    </li>
  );
}
