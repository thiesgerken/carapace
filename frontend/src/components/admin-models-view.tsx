"use client";

import { Ban, Brain, BrainCircuit, ChevronDown, Cloud, Copy, Eye, KeyRound, Plus, StretchHorizontal, Trash2 } from "lucide-react";
import { useTranslations } from "next-intl";
import { type ComponentType, useCallback, useId, useRef, useState } from "react";

import {
  getPlatformModels,
  updatePlatformModels,
  type PlatformModelEntryInfo,
  type PlatformModelEntryInput,
} from "@/lib/api";
import { Field, inputClassName, numericLimit, PlatformForm, Section, TextInput, usePlatformForm, type Translate } from "@/components/platform-form";
import { SwitchTrack } from "@/components/switch-row";
import { cn } from "@/lib/utils";

type SecretSource = "none" | "raw" | "env" | "file";
type ThinkingDraft = "" | "true" | "false" | "minimal" | "low" | "medium" | "high" | "xhigh";

export interface ModelDraft {
  rowId: string;
  provider: string;
  name: string;
  id: string;
  maxInputTokens: string;
  compactionThresholdTokens: string;
  thinking: ThinkingDraft;
  thinkingBudgetTokens: string;
  baseUrl: string;
  vision: boolean;
  enabled: boolean;
  apiKeySource: SecretSource;
  apiKeyValue: string;
  apiKeyConfigured: boolean;
  apiKeyConfiguredSource: SecretSource;
}

interface CatalogDraft {
  models: ModelDraft[];
}

type BadgeIcon = ComponentType<{ className?: string }>;

interface SummaryBadge {
  label: string;
  className: string;
  icon?: BadgeIcon;
}

const providerPresets = ["anthropic", "google-gla", "google-vertex", "openai", "openai-chat", "openai-codex", "openrouter"];
const thinkingOptions: ThinkingDraft[] = ["", "true", "false", "minimal", "low", "medium", "high", "xhigh"];

const disabledBadgeClassName = "rounded-md bg-warning/10 px-2 py-0.5 text-xs text-warning";
const neutralBadgeClassName = "rounded-md bg-muted px-2 py-0.5 text-xs text-muted-foreground";

let modelDraftId = 0;

function nextModelDraftId(): string {
  modelDraftId += 1;
  return `platform-model-${modelDraftId}`;
}

function baseUrlHost(baseUrl: string): string {
  const trimmed = baseUrl.trim();
  if (!trimmed) return "";
  try {
    return new URL(trimmed).hostname;
  } catch {
    try {
      return new URL(`http://${trimmed}`).hostname;
    } catch {
      return "";
    }
  }
}

function providerBadgeLabel(provider: string, baseUrl: string): string {
  const providerName = provider.trim();
  const host = baseUrlHost(baseUrl);
  return host ? `${providerName} @ ${host}` : providerName;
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

function modelId(model: Pick<ModelDraft, "provider" | "name" | "id">): string {
  return model.id.trim() || `${model.provider.trim()}:${model.name.trim()}`;
}

function compareModelText(left: string, right: string): number {
  return left.localeCompare(right, undefined, { sensitivity: "base" });
}

function isIncompleteModelDraft(model: Pick<ModelDraft, "provider" | "name">): boolean {
  return !model.provider.trim() || !model.name.trim();
}

export function sortModelDrafts(models: ModelDraft[]): ModelDraft[] {
  return [...models].sort((left, right) => {
    const leftIncomplete = isIncompleteModelDraft(left);
    const rightIncomplete = isIncompleteModelDraft(right);
    if (leftIncomplete !== rightIncomplete) {
      return leftIncomplete ? -1 : 1;
    }
    if (leftIncomplete && rightIncomplete) {
      return 0;
    }

    const providerOrder = compareModelText(left.provider.trim(), right.provider.trim());
    if (providerOrder !== 0) return providerOrder;

    const nameOrder = compareModelText(left.name.trim(), right.name.trim());
    if (nameOrder !== 0) return nameOrder;

    return compareModelText(modelId(left), modelId(right));
  });
}

function isOpenAICompatibleProvider(provider: string): boolean {
  const normalized = provider.trim().toLowerCase();
  return normalized === "openai" || normalized === "openai-chat";
}

function supportsModelApiKey(provider: string): boolean {
  const normalized = provider.trim().toLowerCase();
  return isOpenAICompatibleProvider(normalized) || normalized === "openrouter";
}

function hasReusableRawSecret(model: Pick<ModelDraft, "apiKeyConfigured" | "apiKeyConfiguredSource">): boolean {
  return model.apiKeyConfigured && model.apiKeyConfiguredSource === "raw";
}

function apiKeySourceChangePatch(model: ModelDraft, apiKeySource: SecretSource): Partial<ModelDraft> {
  return {
    apiKeySource,
    apiKeyValue: "",
    apiKeyConfigured: model.apiKeyConfigured,
    apiKeyConfiguredSource: model.apiKeyConfiguredSource,
  };
}

function modelDraftFromSettings(model: PlatformModelEntryInfo): ModelDraft {
  const apiKeySource = model.api_key.source ?? "none";
  return {
    rowId: nextModelDraftId(),
    provider: model.provider,
    name: model.name,
    id: model.id === `${model.provider}:${model.name}` ? "" : model.id,
    maxInputTokens: model.max_input_tokens?.toString() ?? "",
    compactionThresholdTokens: model.compaction_threshold_tokens?.toString() ?? "",
    thinking: model.thinking === true ? "true" : model.thinking === false ? "false" : model.thinking ?? "",
    thinkingBudgetTokens: model.thinking_budget_tokens?.toString() ?? "",
    baseUrl: model.base_url ?? "",
    vision: model.vision ?? false,
    enabled: model.enabled,
    apiKeySource,
    apiKeyValue: apiKeySource === "raw" ? "" : model.api_key.value ?? "",
    apiKeyConfigured: model.api_key.configured,
    apiKeyConfiguredSource: model.api_key.configured ? apiKeySource : "none",
  };
}

function draftFromCatalog(models: PlatformModelEntryInfo[]): CatalogDraft {
  return { models: sortModelDrafts(models.map(modelDraftFromSettings)) };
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

export function modelsFromDraft(models: ModelDraft[], t: Translate): PlatformModelEntryInput[] {
  const ids = new Set<string>();
  return models.map((model, index) => {
    const provider = model.provider.trim();
    const name = model.name.trim();
    const id = model.id.trim() || null;
    if (!provider) throw new Error(t("errors.providerRequired", { index: index + 1 }));
    if (!name) throw new Error(t("errors.nameRequired", { index: index + 1 }));
    const effectiveId = id ?? `${provider}:${name}`;
    if (ids.has(effectiveId)) throw new Error(t("errors.duplicateModel", { id: effectiveId }));
    ids.add(effectiveId);
    const openAICompatible = isOpenAICompatibleProvider(provider);
    const modelApiKeySupported = supportsModelApiKey(provider);
    if (modelApiKeySupported && model.apiKeySource === "raw" && !model.apiKeyValue.trim() && !hasReusableRawSecret(model)) {
      throw new Error(t("errors.rawSecretRequired", { id: effectiveId }));
    }
    if (modelApiKeySupported && (model.apiKeySource === "env" || model.apiKeySource === "file") && !model.apiKeyValue.trim()) {
      throw new Error(t("errors.secretValueRequired", { id: effectiveId }));
    }

    const entry: PlatformModelEntryInput = {
      provider,
      name,
      id,
      max_input_tokens: numericLimit(model.maxInputTokens, t("fields.maxInputTokens"), t),
      compaction_threshold_tokens: numericLimit(model.compactionThresholdTokens, t("fields.compactionThresholdTokens"), t),
      thinking: thinkingFromDraft(model.thinking),
      vision: model.vision,
      enabled: model.enabled,
    };
    if (openAICompatible) {
      entry.thinking_budget_tokens = nonNegativeLimit(model.thinkingBudgetTokens, t("fields.thinkingBudgetTokens"), t);
      entry.base_url = model.baseUrl.trim() || null;
    }
    if (modelApiKeySupported) {
      entry.api_key = model.apiKeySource === "none"
        ? { source: null }
        : {
            source: model.apiKeySource,
            ...(model.apiKeyValue.trim() ? { value: model.apiKeyValue.trim() } : {}),
          };
    }
    return entry;
  });
}

function newModelDraft(): ModelDraft {
  return {
    rowId: nextModelDraftId(),
    provider: "openai",
    name: "",
    id: "",
    maxInputTokens: "",
    compactionThresholdTokens: "",
    thinking: "",
    thinkingBudgetTokens: "",
    baseUrl: "",
    vision: false,
    enabled: true,
    apiKeySource: "none",
    apiKeyValue: "",
    apiKeyConfigured: false,
    apiKeyConfiguredSource: "none",
  };
}

// ponytail: everything but the stored secret is copied; the suffixed name/id keep the duplicate from colliding.
function copyModelDraft(model: ModelDraft, t: Translate): ModelDraft {
  const suffix = t("actions.copySuffix");
  return {
    ...model,
    rowId: nextModelDraftId(),
    name: `${model.name} ${suffix}`,
    id: model.id.trim() ? `${model.id} ${suffix}` : "",
    apiKeyValue: "",
    apiKeyConfigured: false,
    apiKeyConfiguredSource: "none",
  };
}

export function AdminModelsView({ server, token }: { server: string; token: string }) {
  const t = useTranslations("platformSettings");
  const [copiedRowIds, setCopiedRowIds] = useState<Set<string>>(new Set());

  const load = useCallback(async () => draftFromCatalog(await getPlatformModels(server, token)), [server, token]);
  const form = usePlatformForm<CatalogDraft>(load, async (draft) => (
    draftFromCatalog(await updatePlatformModels(server, token, modelsFromDraft(draft.models, t)))
  ));
  const { saving, updateDraft } = form;

  return (
    <PlatformForm form={form}>
      {({ models }) => (
        <Section
          title={t("sections.catalog")}
          action={(
            <SecondaryButton disabled={saving} onClick={() => updateDraft({ models: [newModelDraft(), ...models] })}>
              <Plus className="h-4 w-4" />
              {t("actions.addModel")}
            </SecondaryButton>
          )}
        >
          <div className="space-y-3">
            {models.map((model) => (
              <ModelRow
                key={model.rowId}
                model={model}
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
          </div>
        </Section>
      )}
    </PlatformForm>
  );
}

function SecondaryButton({ children, disabled, onClick }: { children: React.ReactNode; disabled?: boolean; onClick: () => void }) {
  return (
    <button type="button" disabled={disabled} onClick={onClick} className="inline-flex min-h-10 items-center justify-center gap-2 rounded-lg border border-border bg-background px-3 py-2 text-sm font-medium transition-colors hover:bg-muted disabled:cursor-not-allowed disabled:opacity-50">
      {children}
    </button>
  );
}

function ProviderInput({ value, disabled, onChange }: { value: string; disabled: boolean; onChange: (value: string) => void }) {
  const [open, setOpen] = useState(false);
  const listId = useId();
  const inputRef = useRef<HTMLInputElement>(null);
  const wrapperRef = useRef<HTMLDivElement>(null);

  function closeWhenFocusLeaves(event: React.FocusEvent<HTMLDivElement>): void {
    const nextTarget = event.relatedTarget;
    if (nextTarget instanceof Node && wrapperRef.current?.contains(nextTarget)) return;
    setOpen(false);
  }

  function toggleDropdown(): void {
    if (disabled) return;
    setOpen((current) => !current);
    window.setTimeout(() => inputRef.current?.focus(), 0);
  }

  return (
    <div ref={wrapperRef} className="relative" onBlur={closeWhenFocusLeaves}>
      <input
        ref={inputRef}
        type="text"
        value={value}
        disabled={disabled}
        role="combobox"
        aria-expanded={open}
        aria-controls={listId}
        aria-haspopup="listbox"
        aria-autocomplete="list"
        onFocus={() => setOpen(true)}
        onKeyDown={(event) => {
          if (event.key === "ArrowDown") setOpen(true);
          if (event.key === "Escape") setOpen(false);
        }}
        onChange={(event) => onChange(event.target.value)}
        className={cn(inputClassName, "pr-10")}
      />
      <button
        type="button"
        disabled={disabled}
        aria-label="Provider presets"
        aria-expanded={open}
        onMouseDown={(event) => event.preventDefault()}
        onClick={toggleDropdown}
        className="absolute right-1 top-1/2 inline-flex h-8 w-8 -translate-y-1/2 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted disabled:cursor-not-allowed disabled:opacity-50"
      >
        <ChevronDown className={cn("h-4 w-4 transition-transform", open ? "rotate-180" : null)} />
      </button>
      {open ? (
        <div id={listId} role="listbox" className="absolute z-30 mt-2 max-h-56 w-full overflow-y-auto rounded-xl border border-border bg-background p-1 shadow-xl">
          {providerPresets.map((provider) => (
            <button
              key={provider}
              type="button"
              role="option"
              aria-selected={provider === value}
              className={cn(
                "block w-full rounded-lg px-2.5 py-2 text-left font-mono text-sm transition-colors focus:outline-none",
                provider === value ? "bg-accent text-accent-foreground" : "hover:bg-accent/50 focus:bg-accent/50",
              )}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => {
                onChange(provider);
                setOpen(false);
                inputRef.current?.focus();
              }}
            >
              {provider}
            </button>
          ))}
        </div>
      ) : null}
    </div>
  );
}

export function ModelRow({ model, disabled, defaultOpen = false, onChange, onRemove, onCopy, t }: { model: ModelDraft; disabled: boolean; defaultOpen?: boolean; onChange: (patch: Partial<ModelDraft>) => void; onRemove: () => void; onCopy: () => void; t: Translate }) {
  const incomplete = isIncompleteModelDraft(model);
  const [expanded, setExpanded] = useState(incomplete || defaultOpen);
  const open = expanded || incomplete;
  const effectiveId = modelId(model);
  const summaryId = model.name.trim() ? effectiveId : t("placeholders.generatedId");
  const provider = model.provider.trim();
  const openAICompatible = isOpenAICompatibleProvider(provider);
  const modelApiKeySupported = supportsModelApiKey(provider);
  const openAIFieldsDisabled = disabled || !openAICompatible;
  const apiKeyFieldsDisabled = disabled || !modelApiKeySupported;
  const providerLabel = providerBadgeLabel(provider, openAICompatible ? model.baseUrl : "");
  const summaryBadges: SummaryBadge[] = [];
  if (provider) summaryBadges.push({ label: providerLabel, className: neutralBadgeClassName, icon: Cloud });
  if (model.name.trim()) summaryBadges.push({ label: model.name.trim(), className: neutralBadgeClassName, icon: BrainCircuit });
  if (model.maxInputTokens.trim()) summaryBadges.push({ label: tokenLabel(compactTokenCount(model.maxInputTokens), t), className: neutralBadgeClassName, icon: StretchHorizontal });
  if (model.thinking || (openAICompatible && model.thinkingBudgetTokens.trim())) summaryBadges.push({ label: thinkingBadgeLabel(model.thinking, openAICompatible ? model.thinkingBudgetTokens : "", t), className: neutralBadgeClassName, icon: Brain });
  if (model.vision) summaryBadges.push({ label: t("fields.vision"), className: neutralBadgeClassName, icon: Eye });
  if (!model.enabled) summaryBadges.push({ label: t("fields.disabled"), className: disabledBadgeClassName, icon: Ban });
  const rawSecretConfigured = model.apiKeySource === "raw" && hasReusableRawSecret(model);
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
          <div className="break-all font-mono text-sm font-medium">{summaryId}</div>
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
        <Field label={t("fields.provider")}>
          <ProviderInput value={model.provider} disabled={disabled} onChange={(provider) => onChange({ provider })} />
        </Field>
        <TextInput label={t("fields.name")} value={model.name} disabled={disabled} onChange={(name) => onChange({ name })} />
        <TextInput label={t("fields.id")} value={model.id} disabled={disabled} placeholder={t("placeholders.generatedId")} onChange={(id) => onChange({ id })} />
        <TextInput label={t("fields.maxInputTokens")} value={model.maxInputTokens} disabled={disabled} onChange={(maxInputTokens) => onChange({ maxInputTokens })} />
        <TextInput label={t("fields.compactionThresholdTokens")} title={t("fields.compactionThresholdTokensHint")} value={model.compactionThresholdTokens} disabled={disabled} placeholder={t("placeholders.compactionThresholdDefault", { tokens: defaultCompactionThreshold(model.maxInputTokens).toLocaleString() })} onChange={(compactionThresholdTokens) => onChange({ compactionThresholdTokens })} />
        <Field label={t("fields.thinking")}>
          <select value={model.thinking} disabled={disabled} onChange={(event) => onChange({ thinking: event.target.value as ThinkingDraft })} className={inputClassName}>
            {thinkingOptions.map((value) => <option key={value || "default"} value={value}>{value ? t(`thinking.${value}`) : t("thinking.default")}</option>)}
          </select>
        </Field>
        <TextInput label={t("fields.thinkingBudgetTokens")} value={model.thinkingBudgetTokens} disabled={openAIFieldsDisabled} onChange={(thinkingBudgetTokens) => onChange({ thinkingBudgetTokens })} />
        <TextInput label={t("fields.baseUrl")} value={model.baseUrl} disabled={openAIFieldsDisabled} onChange={(baseUrl) => onChange({ baseUrl })} />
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
        <Field label={t("fields.apiKeySource")}>
          <select value={model.apiKeySource} disabled={apiKeyFieldsDisabled} onChange={(event) => onChange(apiKeySourceChangePatch(model, event.target.value as SecretSource))} className={inputClassName}>
            <option value="none">{t("secretSources.none")}</option>
            <option value="raw">{t("secretSources.raw")}</option>
            <option value="env">{t("secretSources.env")}</option>
            <option value="file">{t("secretSources.file")}</option>
          </select>
        </Field>
        {modelApiKeySupported && model.apiKeySource !== "none" ? (
          <Field label={model.apiKeySource === "raw" ? t("fields.apiKey") : t("fields.secretReference")}>
            <div className="relative">
              <KeyRound className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
              <input
                type={model.apiKeySource === "raw" ? "password" : "text"}
                value={model.apiKeyValue}
                disabled={disabled}
                placeholder={rawSecretConfigured ? t("placeholders.keepSecret") : undefined}
                autoComplete="new-password"
                onChange={(event) => onChange({ apiKeyValue: event.target.value })}
                className={cn(inputClassName, "pl-9")}
              />
            </div>
          </Field>
        ) : null}
      </div>
    </details>
  );
}
