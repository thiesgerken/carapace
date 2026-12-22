"use client";

import { FileText, KeyRound, Loader2, Pencil, Plus, RefreshCw, Search, Terminal, Trash2, User } from "lucide-react";
import { useLocale, useTranslations } from "next-intl";
import { useEffect, useId, useMemo, useState } from "react";

import { ConnectionLogo } from "@/components/brand-logos";
import { AddModelsDialog } from "@/components/add-models-dialog";
import { ConnectionDialog } from "@/components/connection-dialog";
import { ModelPanel } from "@/components/model-panel";
import { Badge, ModelRow } from "@/components/model-row";
import { inputClassName } from "@/components/platform-form";
import {
  addPlatformModels,
  getConnectionCatalog,
  getPlatformCatalog,
  getPlatformDefaults,
  removePlatformConnection,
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
  const tAdd = useTranslations("addModels");
  const [connections, setConnections] = useState<PlatformConnectionInfo[] | null>(null);
  const [roleModels, setRoleModels] = useState<PlatformDefaultsInfo["default_models"] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  // What is open in a dialog; null adds a new connection or model.
  const [editing, setEditing] = useState<Editing | null>(null);
  const [removing, setRemoving] = useState(false);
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

  async function removeConnection({ prefix, name, models }: PlatformConnectionInfo): Promise<void> {
    if (!window.confirm(t("connection.confirmRemove", { name, count: models.length }))) return;
    setActionError(null);
    setRemoving(true);
    try {
      setConnections(await removePlatformConnection(server, token, prefix));
    } catch (error) {
      setActionError({ prefix, message: error instanceof Error ? error.message : String(error) });
    } finally {
      setRemoving(false);
    }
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
      <div className="mx-auto flex w-full max-w-6xl flex-col gap-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <label className="relative min-w-0 flex-1 basis-56 sm:max-w-sm">
            <span className="sr-only">{t("model.search")}</span>
            <Search aria-hidden="true" className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
            <input type="search" value={query} placeholder={t("model.search")} onChange={(event) => setQuery(event.target.value)} className={cn(inputClassName, "pl-9")} />
          </label>
          <SecondaryButton disabled={removing} onClick={() => setEditing({ kind: "connection", connection: null })}>
            <Plus className="h-4 w-4" />
            {t("connection.addTitle")}
          </SecondaryButton>
        </div>
        {searching && !shown.length ? <p role="status" className="text-sm text-muted-foreground">{t("model.noMatches")}</p> : null}
        {shownModels.some(hasPrice) ? (
          <p className="text-xs text-muted-foreground">
            {t("model.priceLegend")}
            {shownModels.some((model) => model.estimated_price !== null) ? ` · ${tAdd("estimatedPrice")}` : null}
          </p>
        ) : null}
        {shown.map(({ connection, models }) => (
          <ConnectionSection
            key={connection.prefix}
            connection={connection}
            disabled={removing}
            syncing={syncing.has(connection.prefix)}
            error={actionError?.prefix === connection.prefix ? actionError.message : null}
            onSync={() => void syncConnection(connection.prefix)}
            onEdit={() => setEditing({ kind: "connection", connection })}
            onRemove={() => void removeConnection(connection)}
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

function ConnectionSection({ connection, disabled, syncing, error, onSync, onEdit, onRemove, onAddModel, children }: {
  connection: PlatformConnectionInfo;
  disabled: boolean;
  syncing: boolean;
  error: string | null;
  onSync: () => void;
  onEdit: () => void;
  onRemove: () => void;
  onAddModel: () => void;
  children: React.ReactNode[];
}) {
  const t = useTranslations("platformSettings.connection");
  const tFields = useTranslations("platformSettings.fields");
  const { type, name, base_url: baseUrl, provider, enabled } = connection;
  const typeLabel = type === "other" ? provider : t(`types.${type}`);
  const details = [typeLabel === name ? null : typeLabel, baseUrl ? baseUrlHost(baseUrl) : null, connection.users ? t("ownSubscription") : null, type === "chatgpt" && connection.models.some(hasPrice) ? t("listPrices") : null].filter((detail) => detail && detail !== name);
  const addLabel = t(connection.has_catalog ? "addModels" : "addModel");
  const iconButton = "inline-flex h-10 w-10 items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-muted disabled:cursor-not-allowed disabled:opacity-50";
  return (
    <section aria-label={name} className="rounded-2xl bg-surface">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 p-4 sm:px-5">
        <span className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-lg bg-muted">
          <ConnectionLogo type={type} className={cn("h-5 w-5", !enabled && "opacity-50")} />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <h2 className={cn("break-words text-sm font-semibold", enabled ? "text-foreground" : "text-muted-foreground")}>{name}</h2>
            {enabled ? null : <Badge>{tFields("disabled")}</Badge>}
          </div>
          {details.length ? <p className="break-words text-xs text-muted-foreground">{details.join(" · ")}</p> : null}
        </div>
        {/* On a phone below the name and the buttons, in a row of its own. */}
        <div className="order-last flex min-w-0 basis-full flex-wrap items-center gap-x-4 gap-y-1 empty:hidden sm:order-none sm:basis-auto">
          {!connection.users ? <ConnectionKey connection={connection} /> : enabled ? <SubscriptionUsers {...connection.users} /> : null}
          {connection.has_catalog && enabled ? <SyncState connection={connection} syncing={syncing} onSync={onSync} /> : null}
        </div>
        <div className="flex items-center gap-1">
          {enabled ? (
            <SecondaryButton label={addLabel} disabled={disabled} onClick={onAddModel}>
              <Plus className="h-4 w-4" />
              <span className="hidden sm:inline">{addLabel}</span>
            </SecondaryButton>
          ) : null}
          <button type="button" disabled={disabled} onClick={onEdit} title={t("editTitle")} aria-label={t("edit", { name })} className={cn(iconButton, "hover:text-foreground")}>
            <Pencil className="h-4 w-4" />
          </button>
          <button type="button" disabled={disabled} onClick={onRemove} title={t("removeTitle")} aria-label={t("remove", { name })} className={cn(iconButton, "hover:text-destructive")}>
            <Trash2 className="h-4 w-4" />
          </button>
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

const KEY_ICONS = { raw: KeyRound, env: Terminal, file: FileText };

/** Where the key comes from. Nothing without a key of its own: that is the provider's default from the environment. */
function ConnectionKey({ connection: { api_key: key } }: { connection: PlatformConnectionInfo }) {
  const t = useTranslations("platformSettings.connection");
  if (!key.source) return null;
  const Icon = KEY_ICONS[key.source];
  return (
    <span className={cn("inline-flex min-w-0 items-center gap-1.5 text-xs text-muted-foreground", key.source !== "raw" && "break-all font-mono")}>
      <Icon className="h-3.5 w-3.5 shrink-0" />
      {key.source === "raw" ? t("keyStored") : key.value}
    </span>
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

/** When the provider's list was last read, or since when that fails, and a button to read it now. */
function SyncState({ connection: { name, sync }, syncing, onSync }: { connection: PlatformConnectionInfo; syncing: boolean; onSync: () => void }) {
  const t = useTranslations("platformSettings.connection");
  const locale = useLocale();
  const { synced_at: syncedAt = null, unreachable_since: unreachableSince = null } = sync ?? {};
  return (
    <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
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
      <button type="button" disabled={syncing} onClick={onSync} title={t("syncTitle")} aria-label={t("sync", { name })} className="inline-flex h-8 w-8 items-center justify-center rounded-lg transition-colors hover:bg-muted hover:text-foreground disabled:cursor-progress">
        <RefreshCw className={cn("h-3.5 w-3.5", syncing && "animate-spin")} />
      </button>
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

function SecondaryButton({ label, children, disabled, onClick }: { label?: string; children: React.ReactNode; disabled?: boolean; onClick: () => void }) {
  return (
    <button type="button" aria-label={label} disabled={disabled} onClick={onClick} className="inline-flex min-h-10 items-center justify-center gap-2 rounded-lg border border-border bg-background px-3 py-2 text-sm font-medium transition-colors hover:bg-muted disabled:cursor-not-allowed disabled:opacity-50">
      {children}
    </button>
  );
}
