"use client";

import { Loader2, Pencil, Plus, RefreshCw, Search, User } from "lucide-react";
import { useLocale, useTranslations } from "next-intl";
import { Fragment, useEffect, useId, useMemo, useState } from "react";

import { ConnectionLogo } from "@/components/brand-logos";
import { AddModelsDialog } from "@/components/add-models-dialog";
import { ConnectionDialog } from "@/components/connection-dialog";
import { ModelPanel } from "@/components/model-panel";
import { PriceLegend } from "@/components/model-price";
import { Badge, ModelRow } from "@/components/model-row";
import { inputClassName } from "@/components/platform-form";
import {
  addPlatformModels,
  getConnectionCatalog,
  getPlatformCatalog,
  getPlatformDefaults,
  syncPlatformConnection,
  type PlatformConnectionInfo,
  type PlatformDefaultsInfo,
  type PlatformModelEntryInfo,
} from "@/lib/api";
import { formatAbsoluteTime, formatRelativeTime } from "@/lib/format-time";
import type { OfferedModel } from "@/lib/model-catalog";
import { rolesOfModel, rolesOfModels } from "@/lib/model-roles";
import { cn } from "@/lib/utils";

function baseUrlHost(baseUrl: string): string {
  return URL.canParse(baseUrl) ? new URL(baseUrl).host : baseUrl;
}

/** The models whose ID or provider's name contains every word of *query*. */
function matchingModels(models: PlatformModelEntryInfo[], query: string): PlatformModelEntryInfo[] {
  const words = query.toLowerCase().split(/\s+/);
  return models.filter(({ id, name }) => {
    const text = `${id} ${name}`.toLowerCase();
    return words.every((word) => text.includes(word));
  });
}

function hasPrice(model: PlatformModelEntryInfo): boolean {
  return model.estimated_price !== null || Boolean(model.catalog?.price);
}

type Editing =
  | { kind: "connection"; connection: PlatformConnectionInfo | null }
  // *offered* is the provider's list if it was read a moment ago.
  | { kind: "model"; connection: PlatformConnectionInfo; model: PlatformModelEntryInfo | null; offered?: OfferedModel[] | null };

export function AdminModelsView({ server, token }: { server: string; token: string }) {
  const t = useTranslations("platformSettings");
  const [connections, setConnections] = useState<PlatformConnectionInfo[] | null>(null);
  const [roleModels, setRoleModels] = useState<PlatformDefaultsInfo["default_models"] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  // What is open in a dialog; null adds a new connection or model.
  const [editing, setEditing] = useState<Editing | null>(null);
  const [syncing, setSyncing] = useState<ReadonlySet<string>>(new Set());
  const [actionError, setActionError] = useState<{ prefix: string; message: string } | null>(null);

  useEffect(() => {
    let current = true;
    Promise.all([getPlatformCatalog(server, token), getPlatformDefaults(server, token)]).then(
      ([catalog, defaults]) => {
        if (!current) return;
        setConnections(catalog);
        setRoleModels(defaults.default_models);
      },
      (error: unknown) => {
        if (current) setLoadError(error instanceof Error ? error.message : t("errors.load"));
      },
    );
    return () => { current = false; };
  }, [server, token, t]);

  if (loadError) {
    return <div role="alert" className="flex min-h-0 flex-1 items-center justify-center px-6 text-sm text-destructive">{loadError}</div>;
  }
  if (!connections || !roleModels) {
    return <div className="flex min-h-0 flex-1 items-center justify-center text-sm text-muted-foreground"><Loader2 className="mr-2 h-4 w-4 animate-spin" />{t("status.loading")}</div>;
  }

  // Other connections stay usable meanwhile: a server that doesn't answer takes about 20 seconds.
  async function syncConnection(prefix: string): Promise<void> {
    setActionError(null);
    setSyncing((current) => new Set(current).add(prefix));
    try {
      setConnections(await syncPlatformConnection(server, token, prefix));
    } catch (error) {
      setActionError({ prefix, message: error instanceof Error ? error.message : String(error) });
    } finally {
      setSyncing((current) => new Set([...current].filter((other) => other !== prefix)));
    }
  }

  function saveConnection(next: PlatformConnectionInfo[], offered: OfferedModel[] | null): void {
    const known = new Set(connections?.map(({ prefix }) => prefix));
    const added = next.find(({ prefix }) => !known.has(prefix));
    setConnections(next);
    if (added?.has_catalog) setEditing({ kind: "model", connection: added, model: null, offered });
  }

  const searching = query.trim() !== "";
  const shown = connections
    .map((connection) => ({ connection, models: searching ? matchingModels(connection.models, query.trim()) : connection.models }))
    .filter(({ models }) => !searching || models.length > 0);
  const shownModels = shown.flatMap(({ models }) => models);

  return (
    <div className="min-h-0 flex-1 overflow-y-auto px-5 py-5 sm:px-6">
      <div className="@container mx-auto flex w-full max-w-6xl flex-col gap-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <label className="relative min-w-0 flex-1 basis-56 sm:max-w-sm">
            <span className="sr-only">{t("model.search")}</span>
            <Search aria-hidden="true" className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
            <input type="search" value={query} placeholder={t("model.search")} onChange={(event) => setQuery(event.target.value)} className={cn(inputClassName, "pl-9")} />
          </label>
          <SecondaryButton onClick={() => setEditing({ kind: "connection", connection: null })}>
            <Plus className="h-4 w-4" />
            {t("connection.addTitle")}
          </SecondaryButton>
        </div>
        {searching && !shown.length ? <p role="status" className="text-sm text-muted-foreground">{t("model.noMatches")}</p> : null}
        {shownModels.some(hasPrice) ? (
          <p className="text-xs text-muted-foreground">
            <PriceLegend hasEstimates={shownModels.some((model) => model.estimated_price !== null)} />
          </p>
        ) : null}
        {shown.map(({ connection, models }) => (
          <ConnectionSection
            key={connection.prefix}
            connection={connection}
            syncing={syncing.has(connection.prefix)}
            error={actionError?.prefix === connection.prefix ? actionError.message : null}
            onSync={() => void syncConnection(connection.prefix)}
            onEdit={() => setEditing({ kind: "connection", connection })}
            onAddModel={() => setEditing({ kind: "model", connection, model: null })}
          >
            {models.map((model) => (
              <li key={model.id} className="@container last:*:rounded-b-2xl">
                <ModelRow
                  prefix={connection.prefix}
                  connectionEnabled={connection.enabled}
                  subscription={connection.type === "chatgpt"}
                  model={model}
                  roles={rolesOfModel(roleModels, model.id)}
                  onOpen={() => setEditing({ kind: "model", connection, model })}
                />
              </li>
            ))}
          </ConnectionSection>
        ))}
      </div>
      {editing?.kind === "connection" ? (
        <ConnectionDialog
          server={server}
          token={token}
          connection={editing.connection}
          roles={rolesOfModels(roleModels, editing.connection?.models.map(({ id }) => id) ?? [])}
          takenPrefixes={connections.map(({ prefix }) => prefix)}
          // Adding a connection goes on with its models, so there is another dialog open by the time this one closes.
          onClose={() => setEditing((current) => current?.kind === "connection" ? null : current)}
          onSaved={saveConnection}
        />
      ) : null}
      {editing?.kind === "model" && !editing.model && editing.connection.has_catalog ? (
        <CatalogDialog server={server} token={token} connection={editing.connection} offered={editing.offered ?? null} onClose={() => setEditing(null)} onSaved={setConnections} />
      ) : editing?.kind === "model" ? (
        <ModelPanel
          server={server}
          token={token}
          connection={editing.connection}
          model={editing.model}
          roles={editing.model ? rolesOfModel(roleModels, editing.model.id) : []}
          onClose={() => setEditing(null)}
          onSaved={setConnections}
        />
      ) : null}
    </div>
  );
}

/** Picks models from what the provider offers right now. Asks the provider unless *offered* has the answer already. */
function CatalogDialog({ server, token, connection, offered, onClose, onSaved }: {
  server: string;
  token: string;
  connection: PlatformConnectionInfo;
  offered: OfferedModel[] | null;
  onClose: () => void;
  onSaved: (catalog: PlatformConnectionInfo[]) => void;
}) {
  const { prefix, name, models } = connection;
  const [catalog, setCatalog] = useState(offered);
  const [loadError, setLoadError] = useState<string | null>(null);
  const addedNames = useMemo(() => new Set(models.map((model) => model.name)), [models]);

  useEffect(() => {
    if (offered) return;
    let current = true;
    getConnectionCatalog(server, token, prefix).then(
      (models) => { if (current) setCatalog(models); },
      (error: unknown) => { if (current) setLoadError(error instanceof Error ? error.message : String(error)); },
    );
    return () => { current = false; };
  }, [server, token, prefix, offered]);

  return (
    <AddModelsDialog
      connectionName={name}
      subscription={connection.type === "chatgpt"}
      catalog={catalog}
      loadError={loadError}
      addedNames={addedNames}
      onAdd={async (names) => onSaved(await addPlatformModels(server, token, prefix, names.map((name) => ({ name }))))}
      onClose={onClose}
    />
  );
}

/** A connection with its models. On the left what is the case, on the right what can be done, at the same place for every connection. */
function ConnectionSection({ connection, syncing, error, onSync, onEdit, onAddModel, children }: {
  connection: PlatformConnectionInfo;
  syncing: boolean;
  error: string | null;
  onSync: () => void;
  onEdit: () => void;
  onAddModel: () => void;
  children: React.ReactNode[];
}) {
  const t = useTranslations("platformSettings.connection");
  const tFields = useTranslations("platformSettings.fields");
  const { type, name, base_url: baseUrl, provider, enabled, api_key: key } = connection;
  const typeLabel = type === "other" ? provider : t(`types.${type}`);
  const host = baseUrl ? baseUrlHost(baseUrl) : null;
  const syncs = connection.has_catalog && enabled;
  const details = [
    typeLabel === name ? null : typeLabel,
    host === name ? null : host,
    connection.users ? t("ownSubscription") : null,
    type === "chatgpt" && connection.models.some(hasPrice) ? t("listPrices") : null,
    // A stored key is the usual case, and the edit dialog shows it.
    key.source && key.source !== "raw" ? <><span className="sr-only">{t("keyFrom", { source: key.source })}</span><span className="break-all font-mono">{key.value}</span></> : null,
    syncs ? <SyncState sync={connection.sync} /> : null,
  ].filter((detail) => detail !== null);
  const addLabel = t(connection.has_catalog ? "addModels" : "addModel");
  const iconButton = "inline-flex h-10 w-10 items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-muted hover:text-foreground disabled:cursor-progress";
  return (
    <section aria-label={name} className="rounded-2xl bg-surface">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 p-4 sm:px-5">
        <span className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-muted">
          <ConnectionLogo type={type} className={cn("h-5 w-5", !enabled && "opacity-50")} />
        </span>
        {/* Where it is narrow, the details take a row of their own below the name and the buttons. */}
        <div className="contents @lg:block @lg:min-w-0 @lg:flex-1">
          <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-3 gap-y-1">
            <h2 className={cn("min-w-0 break-words text-sm font-semibold", enabled ? "text-foreground" : "text-muted-foreground")}>{name}</h2>
            {enabled ? null : <Badge>{tFields("disabled")}</Badge>}
          </div>
          {details.length ? (
            <p className="order-last basis-full break-words text-xs text-muted-foreground">
              {/* The space before the dot doesn't break, so that no line starts with one. */}
              {details.map((detail, index) => <Fragment key={index}>{index ? "\u00a0· " : null}{detail}</Fragment>)}
            </p>
          ) : null}
        </div>
        {connection.users && enabled ? (
          <div className="order-last flex basis-full @lg:pl-14 @3xl:order-none @3xl:basis-auto @3xl:pl-0"><SubscriptionUsers {...connection.users} /></div>
        ) : null}
        <div className="flex items-center gap-1">
          {syncs ? (
            <button type="button" disabled={syncing} onClick={onSync} title={t("syncTitle")} aria-label={t("sync", { name })} className={iconButton}>
              <RefreshCw className={cn("h-4 w-4", syncing && "animate-spin")} />
            </button>
          ) : null}
          <button type="button" onClick={onEdit} title={t("editTitle")} aria-label={t("edit", { name })} className={iconButton}>
            <Pencil className="h-4 w-4" />
          </button>
          {/* Always as wide, also without the button, so that the others don't move. */}
          <div className="ml-1 grid w-10 @lg:w-28">
            {enabled ? (
              <SecondaryButton label={addLabel} onClick={onAddModel}>
                <Plus className="h-4 w-4 shrink-0" />
                <span className="hidden @lg:inline">{addLabel}</span>
              </SecondaryButton>
            ) : null}
          </div>
        </div>
      </div>
      {connection.sync?.error ? (
        <p className="-mt-2 break-words px-4 pb-4 text-xs text-warning sm:px-5">{connection.sync.error}</p>
      ) : null}
      {error ? <p role="alert" className="px-4 pb-4 text-sm text-destructive sm:px-5">{error}</p> : null}
      {children.length ? <ul className="divide-y divide-border border-t border-border">{children}</ul> : <p className="px-4 pb-4 text-sm text-muted-foreground sm:px-5">{t("noModels")}</p>}
    </section>
  );
}

/** Without the year, which the tooltip has: the header of a connection is narrow. */
function shortTime(iso: string, locale: string): string {
  return new Intl.DateTimeFormat(locale, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }).format(Date.parse(iso));
}

function LastSync({ at }: { at: string }) {
  const t = useTranslations("platformSettings.connection");
  const locale = useLocale();
  const [now] = useState(() => Date.now());
  return <span title={formatAbsoluteTime(at, locale)}>{t("synced", { time: formatRelativeTime(at, locale, now, t("justNow")) })}</span>;
}

/** When the provider's list was last read, or since when that fails. */
function SyncState({ sync }: Pick<PlatformConnectionInfo, "sync">) {
  const t = useTranslations("platformSettings.connection");
  const locale = useLocale();
  const { synced_at: syncedAt = null, unreachable_since: unreachableSince = null } = sync ?? {};
  return (
    <span role="status">
      {unreachableSince ? (
        <span title={formatAbsoluteTime(unreachableSince, locale)} className="text-warning">
          {t("syncFailingSince", { time: shortTime(unreachableSince, locale) })}
        </span>
      ) : syncedAt ? (
        // Keyed, so that its idea of "now" is never older than the sync.
        <LastSync key={syncedAt} at={syncedAt} />
      ) : t("notSynced")}
    </span>
  );
}

/** How many users signed in with their own subscription. Who they are is in a tooltip, for the mouse and the keyboard. */
function SubscriptionUsers({ connected, total }: NonNullable<PlatformConnectionInfo["users"]>) {
  const t = useTranslations("platformSettings.connection");
  const tooltipId = useId();
  return (
    <span className="group relative inline-flex">
      <button
        type="button"
        aria-describedby={tooltipId}
        className={cn(
          "inline-flex cursor-default items-center gap-1.5 rounded-md px-2 py-1 text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
          connected.length < total ? "bg-info/10 text-info" : "text-muted-foreground",
        )}
      >
        <User aria-hidden="true" className="h-3.5 w-3.5" />
        {t("users", { connected: connected.length, total })}
      </button>
      <span
        id={tooltipId}
        role="tooltip"
        className="invisible absolute left-0 top-full z-10 mt-1 max-h-60 w-max max-w-64 overflow-y-auto break-words rounded-lg bg-foreground px-3 py-2 text-xs text-background shadow-lg group-focus-within:visible group-hover:visible"
      >
        {connected.length ? connected.join(", ") : t("noUsers")}
      </span>
    </span>
  );
}

function SecondaryButton({ label, children, onClick }: { label?: string; children: React.ReactNode; onClick: () => void }) {
  return (
    <button type="button" aria-label={label} onClick={onClick} className="inline-flex min-h-10 items-center justify-center gap-2 rounded-lg border border-border bg-background px-3 py-2 text-sm font-medium transition-colors hover:bg-muted">
      {children}
    </button>
  );
}
