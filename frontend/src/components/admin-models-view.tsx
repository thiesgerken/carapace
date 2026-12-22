"use client";

import { Ban, Brain, BrainCircuit, ChevronDown, Copy, Eye, FileText, KeyRound, Pencil, Plus, StretchHorizontal, Terminal, Trash2 } from "lucide-react";
import { useTranslations } from "next-intl";
import { type ComponentType, useCallback, useState } from "react";

import {
  getPlatformCatalog,
  removePlatformConnection,
  updatePlatformModels,
  type PlatformConnectionInfo,
  type PlatformModelEntryInfo,
  type PlatformModelEntryInput,
} from "@/lib/api";
import { ConnectionDialog, hasOpenAIApi } from "@/components/connection-dialog";
import { Field, inputClassName, numericLimit, PlatformForm, TextInput, usePlatformForm, type Translate } from "@/components/platform-form";
import { SwitchTrack } from "@/components/switch-row";
import { cn } from "@/lib/utils";

type ThinkingDraft = "" | "true" | "false" | "minimal" | "low" | "medium" | "high" | "xhigh";

export interface ModelDraft {
  rowId: string;
  /** Null until the model is stored: only then its name can still change. */
  id: string | null;
  /** The connection's prefix. */
  connection: string;
  name: string;
  maxInputTokens: string;
  compactionThresholdTokens: string;
  thinking: ThinkingDraft;
  thinkingBudgetTokens: string;
  vision: boolean;
  enabled: boolean;
}

interface CatalogDraft {
  connections: PlatformConnectionInfo[];
  models: ModelDraft[];
}

type BadgeIcon = ComponentType<{ className?: string }>;

interface SummaryBadge {
  label: string;
  className: string;
  icon?: BadgeIcon;
}

const thinkingOptions: ThinkingDraft[] = ["", "true", "false", "minimal", "low", "medium", "high", "xhigh"];

const disabledBadgeClassName = "rounded-md bg-warning/10 px-2 py-0.5 text-xs text-warning";
const neutralBadgeClassName = "rounded-md bg-muted px-2 py-0.5 text-xs text-muted-foreground";

let modelDraftId = 0;

function nextModelDraftId(): string {
  modelDraftId += 1;
  return `platform-model-${modelDraftId}`;
}

function baseUrlHost(baseUrl: string): string {
  return URL.canParse(baseUrl) ? new URL(baseUrl).host : baseUrl;
}

function compactTokenCount(value: string): string {
  const normalized = value.trim().replaceAll(",", "").replaceAll("_", "");
  const parsed = Number(normalized);
  if (!Number.isFinite(parsed) || parsed <= 0) return value.trim();
  if (parsed < 1_000) return String(parsed);
  const compact = parsed / 1_000;
  return `${Number.isInteger(compact) ? compact.toFixed(0) : compact.toFixed(1)}k`;
}

function tokenLabel(value: string, t: Translate): string {
  return `${value} ${t("units.tokens")}`;
}

function thinkingBadgeLabel(thinking: ThinkingDraft, thinkingBudgetTokens: string, t: Translate): string {
  if (thinkingBudgetTokens.trim() === "0") return t("thinking.false");
  const budget = thinkingBudgetTokens.trim();
  if (!thinking) return tokenLabel(budget, t);
  const label = t(`thinking.${thinking}`);
  return budget ? `${label}: ${tokenLabel(budget, t)}` : label;
}

function modelId(model: Pick<ModelDraft, "connection" | "name" | "id">): string {
  return model.id ?? `${model.connection}:${model.name.trim()}`;
}

/** New models first, in the order they were added, then the stored ones by ID. */
export function sortModelDrafts(models: ModelDraft[]): ModelDraft[] {
  return [...models].sort((left, right) => {
    if (left.id === null || right.id === null) return Number(left.id !== null) - Number(right.id !== null);
    return left.id.localeCompare(right.id, undefined, { sensitivity: "base" });
  });
}

function modelDraftFromSettings(connection: string, model: PlatformModelEntryInfo): ModelDraft {
  return {
    rowId: nextModelDraftId(),
    id: model.id,
    connection,
    name: model.name,
    maxInputTokens: model.max_input_tokens?.toString() ?? "",
    compactionThresholdTokens: model.compaction_threshold_tokens?.toString() ?? "",
    thinking: model.thinking === true ? "true" : model.thinking === false ? "false" : model.thinking ?? "",
    thinkingBudgetTokens: model.thinking_budget_tokens?.toString() ?? "",
    vision: model.vision,
    enabled: model.enabled,
  };
}

function draftFromCatalog(connections: PlatformConnectionInfo[]): CatalogDraft {
  const models = connections.flatMap(({ prefix, models: entries }) => entries.map((model) => modelDraftFromSettings(prefix, model)));
  return { connections, models: sortModelDrafts(models) };
}

// Mirrors default_compaction_threshold in src/carapace/models/config.py.
function defaultCompactionThreshold(maxInputTokens: string): number {
  const window = Number(maxInputTokens.trim()) || 200_000;
  return Math.min(Math.floor(window * 0.6), 250_000);
}

function nonNegativeLimit(value: string, field: string, t: Translate): number | null {
  const normalized = value.trim();
  if (!normalized) return null;
  if (!/^\d+$/.test(normalized)) {
    throw new Error(t("errors.nonNegativeWholeNumber", { field }));
  }
  return Number(normalized);
}

function thinkingFromDraft(value: ThinkingDraft): PlatformModelEntryInput["thinking"] {
  if (!value) return null;
  if (value === "true") return true;
  if (value === "false") return false;
  return value;
}

export function modelsFromDraft({ connections, models }: CatalogDraft, t: Translate): PlatformModelEntryInput[] {
  const ids = new Set<string>();
  return models.map((model) => {
    const connection = connections.find(({ prefix }) => prefix === model.connection);
    if (!connection) throw new Error(`Model ${modelId(model)} has no connection`);
    const name = model.name.trim();
    if (!name) throw new Error(t("errors.nameRequired", { connection: connection.name }));
    const id = modelId(model);
    if (ids.has(id)) throw new Error(t("errors.duplicateModel", { id }));
    ids.add(id);
    return {
      id: model.id,
      connection: model.connection,
      name,
      max_input_tokens: numericLimit(model.maxInputTokens, t("fields.maxInputTokens"), t),
      compaction_threshold_tokens: numericLimit(model.compactionThresholdTokens, t("fields.compactionThresholdTokens"), t),
      thinking: thinkingFromDraft(model.thinking),
      thinking_budget_tokens: hasOpenAIApi(connection.type)
        ? nonNegativeLimit(model.thinkingBudgetTokens, t("fields.thinkingBudgetTokens"), t)
        : null,
      vision: model.vision,
      enabled: model.enabled,
    };
  });
}

function newModelDraft(connection: string): ModelDraft {
  return {
    rowId: nextModelDraftId(),
    id: null,
    connection,
    name: "",
    maxInputTokens: "",
    compactionThresholdTokens: "",
    thinking: "",
    thinkingBudgetTokens: "",
    vision: false,
    enabled: true,
  };
}

/** A new model with the settings of *model*; the suffixed name keeps the two IDs apart. */
function copyModelDraft(model: ModelDraft, t: Translate): ModelDraft {
  return { ...model, rowId: nextModelDraftId(), id: null, name: `${model.name} ${t("actions.copySuffix")}` };
}

/** Takes over a changed set of connections. Unsaved edits of the models that are left stay. */
function withConnections(draft: CatalogDraft, connections: PlatformConnectionInfo[]): CatalogDraft {
  const prefixes = new Set(connections.map(({ prefix }) => prefix));
  return { connections, models: draft.models.filter((model) => prefixes.has(model.connection)) };
}

export function AdminModelsView({ server, token }: { server: string; token: string }) {
  const t = useTranslations("platformSettings");
  const [copiedRowIds, setCopiedRowIds] = useState<Set<string>>(new Set());
  // The connection being edited, or "new".
  const [editing, setEditing] = useState<PlatformConnectionInfo | "new" | null>(null);
  const [removeError, setRemoveError] = useState<{ prefix: string; message: string } | null>(null);

  const load = useCallback(async () => draftFromCatalog(await getPlatformCatalog(server, token)), [server, token]);
  const form = usePlatformForm<CatalogDraft>(load, async (draft) => (
    draftFromCatalog(await updatePlatformModels(server, token, modelsFromDraft(draft, t)))
  ));
  const { draft, saving, updateDraft, applyStored } = form;

  async function removeConnection({ prefix, name, models }: PlatformConnectionInfo): Promise<void> {
    if (!window.confirm(t("connection.confirmRemove", { name, count: models.length }))) return;
    setRemoveError(null);
    try {
      const connections = await removePlatformConnection(server, token, prefix);
      applyStored((draft) => withConnections(draft, connections));
    } catch (error) {
      setRemoveError({ prefix, message: error instanceof Error ? error.message : String(error) });
    }
  }

  return (
    <>
      <PlatformForm form={form}>
        {({ connections, models }) => (
          <>
            <div className="flex justify-end">
              <SecondaryButton disabled={saving} onClick={() => setEditing("new")}>
                <Plus className="h-4 w-4" />
                {t("connection.addTitle")}
              </SecondaryButton>
            </div>
            {connections.map((connection) => (
              <ConnectionSection
                key={connection.prefix}
                connection={connection}
                disabled={saving}
                error={removeError?.prefix === connection.prefix ? removeError.message : null}
                onEdit={() => setEditing(connection)}
                onRemove={() => void removeConnection(connection)}
                onAddModel={() => updateDraft({ models: [newModelDraft(connection.prefix), ...models] })}
              >
                {models.filter((model) => model.connection === connection.prefix).map((model) => (
                  <ModelRow
                    key={model.rowId}
                    model={model}
                    hasThinkingBudget={hasOpenAIApi(connection.type)}
                    disabled={saving}
                    defaultOpen={copiedRowIds.has(model.rowId)}
                    onChange={(patch) => updateDraft({ models: models.map((item) => item.rowId === model.rowId ? { ...item, ...patch } : item) })}
                    onRemove={() => updateDraft({ models: models.filter((item) => item.rowId !== model.rowId) })}
                    onCopy={() => {
                      const copy = copyModelDraft(model, t);
                      setCopiedRowIds((previous) => new Set(previous).add(copy.rowId));
                      updateDraft({ models: [copy, ...models] });
                    }}
                    t={t}
                  />
                ))}
              </ConnectionSection>
            ))}
          </>
        )}
      </PlatformForm>
      {/* Outside the page's form: the dialog has one of its own. */}
      {editing && draft ? (
        <ConnectionDialog
          server={server}
          token={token}
          connection={editing === "new" ? null : editing}
          takenPrefixes={draft.connections.map(({ prefix }) => prefix)}
          onClose={() => setEditing(null)}
          onSaved={(changed) => applyStored((current) => withConnections(current, changed))}
        />
      ) : null}
    </>
  );
}

function ConnectionSection({ connection, disabled, error, onEdit, onRemove, onAddModel, children }: {
  connection: PlatformConnectionInfo;
  disabled: boolean;
  error: string | null;
  onEdit: () => void;
  onRemove: () => void;
  onAddModel: () => void;
  children: React.ReactNode[];
}) {
  const t = useTranslations("platformSettings.connection");
  const { type, name, base_url: baseUrl, provider } = connection;
  const typeLabel = type === "other" ? provider : t(`types.${type}`);
  const details = [typeLabel === name ? null : typeLabel, baseUrl ? baseUrlHost(baseUrl) : null].filter((detail) => detail && detail !== name);
  const iconButton = "inline-flex h-10 w-10 items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-muted disabled:cursor-not-allowed disabled:opacity-50";
  return (
    <section aria-label={name} className="rounded-2xl bg-surface p-4 sm:p-5">
      <div className="mb-4 flex flex-wrap items-center gap-x-4 gap-y-2">
        <div className="min-w-0 flex-1 basis-48">
          <h2 className="break-words text-sm font-semibold text-foreground">{name}</h2>
          {details.length ? <p className="break-all text-xs text-muted-foreground">{details.join(" · ")}</p> : null}
        </div>
        <ConnectionKey connection={connection} />
        <div className="flex items-center gap-1">
          <SecondaryButton disabled={disabled} onClick={onAddModel}>
            <Plus className="h-4 w-4" />
            {t("addModel")}
          </SecondaryButton>
          <button type="button" disabled={disabled} onClick={onEdit} title={t("editTitle")} aria-label={t("edit", { name })} className={cn(iconButton, "hover:text-foreground")}>
            <Pencil className="h-4 w-4" />
          </button>
          <button type="button" disabled={disabled} onClick={onRemove} title={t("removeTitle")} aria-label={t("remove", { name })} className={cn(iconButton, "hover:text-destructive")}>
            <Trash2 className="h-4 w-4" />
          </button>
        </div>
      </div>
      {error ? <p role="alert" className="mb-3 text-sm text-destructive">{error}</p> : null}
      {children.length ? <div className="space-y-3">{children}</div> : <p className="text-sm text-muted-foreground">{t("noModels")}</p>}
    </section>
  );
}

const KEY_ICONS = { raw: KeyRound, env: Terminal, file: FileText };

/** Where the key comes from. Nothing without a key of its own: that is the provider's default from the environment. */
function ConnectionKey({ connection: { type, api_key: key } }: { connection: PlatformConnectionInfo }) {
  const t = useTranslations("platformSettings.connection");
  if (type === "chatgpt") return <span className="text-xs text-muted-foreground">{t("perUser")}</span>;
  if (!key.source) return null;
  const Icon = KEY_ICONS[key.source];
  return (
    <span className={cn("inline-flex min-w-0 items-center gap-1.5 text-xs text-muted-foreground", key.source !== "raw" && "break-all font-mono")}>
      <Icon className="h-3.5 w-3.5 shrink-0" />
      {key.source === "raw" ? t("keyStored") : key.value}
    </span>
  );
}

function SecondaryButton({ children, disabled, onClick }: { children: React.ReactNode; disabled?: boolean; onClick: () => void }) {
  return (
    <button type="button" disabled={disabled} onClick={onClick} className="inline-flex min-h-10 items-center justify-center gap-2 rounded-lg border border-border bg-background px-3 py-2 text-sm font-medium transition-colors hover:bg-muted disabled:cursor-not-allowed disabled:opacity-50">
      {children}
    </button>
  );
}

export function ModelRow({ model, hasThinkingBudget, disabled, defaultOpen = false, onChange, onRemove, onCopy, t }: { model: ModelDraft; hasThinkingBudget: boolean; disabled: boolean; defaultOpen?: boolean; onChange: (patch: Partial<ModelDraft>) => void; onRemove: () => void; onCopy: () => void; t: Translate }) {
  const incomplete = !model.name.trim();
  const [expanded, setExpanded] = useState(incomplete || defaultOpen);
  const open = expanded || incomplete;
  const summaryBadges: SummaryBadge[] = [];
  // The provider's name of the model, where the ID doesn't show it.
  if (model.id && !model.id.endsWith(`:${model.name}`)) summaryBadges.push({ label: model.name, className: neutralBadgeClassName, icon: BrainCircuit });
  if (model.maxInputTokens.trim()) summaryBadges.push({ label: tokenLabel(compactTokenCount(model.maxInputTokens), t), className: neutralBadgeClassName, icon: StretchHorizontal });
  if (model.thinking || (hasThinkingBudget && model.thinkingBudgetTokens.trim())) summaryBadges.push({ label: thinkingBadgeLabel(model.thinking, hasThinkingBudget ? model.thinkingBudgetTokens : "", t), className: neutralBadgeClassName, icon: Brain });
  if (model.vision) summaryBadges.push({ label: t("fields.vision"), className: neutralBadgeClassName, icon: Eye });
  if (!model.enabled) summaryBadges.push({ label: t("fields.disabled"), className: disabledBadgeClassName, icon: Ban });
  return (
    <details
      className="group rounded-lg border border-border bg-background"
      open={open}
      onToggle={(event) => {
        const nextOpen = event.currentTarget.open;
        if (!nextOpen && incomplete) {
          event.currentTarget.open = true;
          setExpanded(true);
          return;
        }
        setExpanded(nextOpen);
      }}
    >
      <summary className="flex cursor-pointer list-none items-center justify-between gap-3 p-4 outline-none transition-colors hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring/30 [&::-webkit-details-marker]:hidden">
        <div className="min-w-0 space-y-2">
          <div className="break-all font-mono text-sm font-medium">{modelId(model)}</div>
          {summaryBadges.length ? (
            <div className="flex flex-wrap gap-1.5">
              {summaryBadges.map((badge) => {
                const Icon = badge.icon;
                return (
                  <span key={badge.label} className={cn(badge.className, Icon ? "inline-flex items-center gap-1" : null)}>
                    {Icon ? <Icon className="h-3 w-3" /> : null}
                    {badge.label}
                  </span>
                );
              })}
            </div>
          ) : null}
        </div>
        <div className="flex shrink-0 items-center gap-1">
          <button type="button" disabled={disabled} onClick={(event) => { event.preventDefault(); event.stopPropagation(); onCopy(); }} title={t("actions.copyModel")} aria-label={t("actions.copyModel")} className="inline-flex h-9 w-9 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground disabled:cursor-not-allowed disabled:opacity-50">
            <Copy className="h-4 w-4" />
          </button>
          <button type="button" disabled={disabled} onClick={(event) => { event.preventDefault(); event.stopPropagation(); if (incomplete || window.confirm(t("actions.confirmRemoveModel", { name: model.name.trim() }))) onRemove(); }} title={t("actions.removeModel")} aria-label={t("actions.removeModel")} className="inline-flex h-9 w-9 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-destructive disabled:cursor-not-allowed disabled:opacity-50">
            <Trash2 className="h-4 w-4" />
          </button>
          <ChevronDown className="h-4 w-4 text-muted-foreground transition-transform group-open:rotate-180" />
        </div>
      </summary>
      <div className="grid gap-4 border-t border-border p-4 md:grid-cols-2 lg:grid-cols-3">
        <TextInput label={t("fields.name")} title={model.id ? t("fields.nameFixedHint") : undefined} value={model.name} disabled={disabled || model.id !== null} onChange={(name) => onChange({ name })} />
        <TextInput label={t("fields.maxInputTokens")} value={model.maxInputTokens} disabled={disabled} onChange={(maxInputTokens) => onChange({ maxInputTokens })} />
        <TextInput label={t("fields.compactionThresholdTokens")} title={t("fields.compactionThresholdTokensHint")} value={model.compactionThresholdTokens} disabled={disabled} placeholder={t("placeholders.compactionThresholdDefault", { tokens: defaultCompactionThreshold(model.maxInputTokens).toLocaleString() })} onChange={(compactionThresholdTokens) => onChange({ compactionThresholdTokens })} />
        <Field label={t("fields.thinking")}>
          <select value={model.thinking} disabled={disabled} onChange={(event) => onChange({ thinking: event.target.value as ThinkingDraft })} className={inputClassName}>
            {thinkingOptions.map((value) => <option key={value || "default"} value={value}>{value ? t(`thinking.${value}`) : t("thinking.default")}</option>)}
          </select>
        </Field>
        {hasThinkingBudget ? (
          <TextInput label={t("fields.thinkingBudgetTokens")} value={model.thinkingBudgetTokens} disabled={disabled} onChange={(thinkingBudgetTokens) => onChange({ thinkingBudgetTokens })} />
        ) : null}
        <div className="block space-y-1.5">
          <span className="text-xs font-medium text-muted-foreground">{t("fields.vision")}</span>
          <button
            type="button"
            role="switch"
            aria-checked={model.vision}
            disabled={disabled}
            onClick={() => onChange({ vision: !model.vision })}
            className="flex h-9 items-center gap-2 text-sm transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-ring/30 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <SwitchTrack checked={model.vision} />
            <span className="text-muted-foreground">{t("fields.visionHint")}</span>
          </button>
        </div>
        <div className="block space-y-1.5">
          <span className="text-xs font-medium text-muted-foreground">{t("fields.enabled")}</span>
          <button
            type="button"
            role="switch"
            aria-checked={model.enabled}
            disabled={disabled}
            onClick={() => onChange({ enabled: !model.enabled })}
            className="flex h-9 items-center gap-2 text-sm transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-ring/30 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <SwitchTrack checked={model.enabled} />
            <span className="text-muted-foreground">{t("fields.enabledHint")}</span>
          </button>
        </div>
      </div>
    </details>
  );
}
