"use client";

import { Loader2, X } from "lucide-react";
import { useTranslations } from "next-intl";
import { type FormEvent, type ReactNode, useEffect, useRef, useState } from "react";

import { ModelLogo } from "@/components/brand-logos";
import { Choices, hasOpenAIApi, isSelfHosted } from "@/components/connection-dialog";
import { Field, inputClassName, numericLimit, TextInput, type Translate } from "@/components/platform-form";
import { SwitchTrack } from "@/components/switch-row";
import {
  addPlatformModels,
  removePlatformModel,
  updatePlatformModel,
  type PlatformConnectionInfo,
  type PlatformModelEntryInfo,
  type PlatformModelSettings,
} from "@/lib/api";
import { DEFAULT_CONTEXT_WINDOW, type ThinkingChoice, thinkingChoices } from "@/lib/model-catalog";
import { modelFamily } from "@/lib/model-family";
import { MODEL_ROLE_LABELS, type ModelRole } from "@/lib/model-roles";
import { cn } from "@/lib/utils";

// Mirrors default_compaction_threshold in src/carapace/models/config.py.
function defaultCompactionThreshold(window: number): number {
  return Math.min(Math.floor(window * 0.6), 250_000);
}

/** Unlike the limits, 0 is a value of its own here: no thinking at all. */
function thinkingBudget(value: string, field: string, t: Translate): number | null {
  const normalized = value.trim();
  if (!normalized) return null;
  if (!/^\d+$/.test(normalized)) throw new Error(t("errors.nonNegativeWholeNumber", { field }));
  return Number(normalized);
}

function thinkingFromChoice(choice: ThinkingChoice): PlatformModelSettings["thinking"] {
  if (choice === "default") return null;
  if (choice === "true" || choice === "false") return choice === "true";
  return choice;
}

/**
 * Side panel with the settings of *model*, or of a new one on *connection* if it is null. A model that has *roles*
 * can't be disabled or removed. *onSaved* gets the new catalog.
 */
export function ModelPanel({ server, token, connection, model, roles, onClose, onSaved }: {
  server: string;
  token: string;
  connection: PlatformConnectionInfo;
  model: PlatformModelEntryInfo | null;
  roles: ModelRole[];
  onClose: () => void;
  onSaved: (catalog: PlatformConnectionInfo[]) => void;
}) {
  const t = useTranslations("platformSettings");
  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const [name, setName] = useState(model?.name ?? "");
  // Null unless the panel adds a variant of *model*.
  const [suffix, setSuffix] = useState<string | null>(null);
  const [maxInputTokens, setMaxInputTokens] = useState(model?.max_input_tokens?.toString() ?? "");
  const [compactAt, setCompactAt] = useState(model?.compaction_threshold_tokens?.toString() ?? "");
  const [thinking, setThinking] = useState<ThinkingChoice>(model?.thinking == null ? "default" : `${model.thinking}`);
  const [budget, setBudget] = useState(model?.thinking_budget_tokens?.toString() ?? "");
  const [vision, setVision] = useState(model?.vision ?? null);
  const [enabled, setEnabled] = useState(model?.enabled ?? true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    dialogRef.current?.showModal();
  }, []);

  const variant = suffix !== null;
  const stored = variant ? null : model;
  const catalog = model?.catalog ?? null;
  const reportedWindow = catalog?.context_window ?? null;
  const defaultWindow = reportedWindow ?? DEFAULT_CONTEXT_WINDOW;
  const [initialThinking] = useState(thinking);
  const lockedRoles = stored ? roles : [];
  // Not for newer ones, but which those are is only known to the proxy.
  const mayRejectThinking = isSelfHosted(connection.type) && modelFamily(name) === "claude" && thinking !== "default" && thinking !== "false";
  const newId = `${connection.prefix}:${name.trim()}${suffix === null ? "" : `-${suffix.trim()}`}`;

  function settings(): PlatformModelSettings {
    return {
      max_input_tokens: numericLimit(maxInputTokens, t("fields.maxInputTokens"), t),
      compaction_threshold_tokens: numericLimit(compactAt, t("fields.compactionThresholdTokens"), t),
      thinking: thinkingFromChoice(thinking),
      thinking_budget_tokens: hasOpenAIApi(connection.type) ? thinkingBudget(budget, t("fields.thinkingBudgetTokens"), t) : null,
      vision,
      enabled,
    };
  }

  async function change(request: () => Promise<PlatformConnectionInfo[]>): Promise<void> {
    setSaving(true);
    setError(null);
    try {
      onSaved(await request());
      dialogRef.current?.close();
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : String(requestError));
      setSaving(false);
    }
  }

  function save(event: FormEvent): void {
    event.preventDefault();
    void change(async () => (
      stored
        ? updatePlatformModel(server, token, stored.id, settings())
        : addPlatformModels(server, token, connection.prefix, [{ ...settings(), name: name.trim(), id_suffix: suffix?.trim() ?? null }])
    ));
  }

  function remove(id: string): void {
    if (window.confirm(t("actions.confirmRemoveModel", { name: id }))) void change(() => removePlatformModel(server, token, id));
  }

  function startVariant(): void {
    setSuffix("");
    setEnabled(true);
    setError(null);
  }

  function reported(value: number | boolean | null): string | null {
    return catalog && t(value === null ? "model.notReported" : "model.fromProvider");
  }

  /** Where the value of *field* comes from, with a way back to *inherited*. Only for providers that list their models. */
  function origin(field: string, overridden: boolean, inherited: string | null, reset: () => void, position = "right-0 top-0"): ReactNode {
    if (!connection.has_catalog) return null;
    return (
      <span className={cn("absolute flex gap-2 text-xs text-muted-foreground", position)}>
        {overridden ? (
          <>
            <span className="text-primary">{t("model.overridden")}</span>
            <button type="button" disabled={saving} onClick={reset} aria-label={t("model.resetField", { field })} className="rounded underline underline-offset-2 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
              {t("model.reset")}
            </button>
          </>
        ) : inherited}
      </span>
    );
  }

  const secondaryButton = "min-h-10 rounded-lg px-3 text-sm font-medium transition-colors hover:bg-muted disabled:cursor-not-allowed disabled:opacity-50";
  return (
    <dialog
      ref={dialogRef}
      onClose={onClose}
      aria-labelledby="model-panel-title"
      className="m-0 ml-auto h-dvh max-h-none w-full max-w-md overflow-hidden bg-background p-0 text-foreground shadow-xl backdrop:bg-black/40"
    >
      <form onSubmit={save} className="flex h-full flex-col">
        <div className="flex items-start gap-3 p-5">
          <ModelLogo name={name} className="mt-1 h-5 w-5 shrink-0" />
          <h2 id="model-panel-title" className={cn("min-w-0 flex-1 text-lg font-semibold tracking-tight", stored && "break-all font-mono text-base leading-7")}>
            {stored?.id ?? t(variant ? "model.variantTitle" : "model.addTitle")}
          </h2>
          <button type="button" onClick={() => dialogRef.current?.close()} aria-label={t("model.close")} className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-muted hover:text-foreground">
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="min-h-0 flex-1 space-y-5 overflow-y-auto px-5 pb-5">
          <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-2 rounded-xl bg-inset p-4 text-sm">
            <dt className="text-muted-foreground">{t("model.connection")}</dt>
            <dd className="break-words">{connection.name}</dd>
            {model ? (
              <>
                <dt className="text-muted-foreground">{t("model.providerName")}</dt>
                <dd className="break-all font-mono">{model.name}</dd>
              </>
            ) : null}
          </dl>

          {stored?.gone ? (
            <div className="space-y-1 rounded-xl bg-warning/10 p-4 text-sm">
              <p className="font-medium text-warning">{t("model.gone")}</p>
              <p className="text-xs text-muted-foreground">{t("model.goneHint")}</p>
            </div>
          ) : null}

          {stored ? null : (
            <div className="space-y-1.5">
              {variant ? (
                <Field label={t("model.suffix")}>
                  <input autoFocus required type="text" value={suffix} disabled={saving} spellCheck={false} onChange={(event) => setSuffix(event.target.value)} className={cn(inputClassName, "font-mono")} />
                </Field>
              ) : (
                <Field label={t("model.providerName")}>
                  <input required type="text" value={name} disabled={saving} spellCheck={false} onChange={(event) => setName(event.target.value)} className={cn(inputClassName, "font-mono")} />
                </Field>
              )}
              <p className="text-xs text-muted-foreground">
                {t.rich("model.idHint", { id: newId, code: (chunks) => <code className="break-all font-mono text-foreground">{chunks}</code> })}
              </p>
            </div>
          )}

          <div className="relative space-y-1.5">
            <TextInput label={t("fields.maxInputTokens")} value={maxInputTokens} disabled={saving} placeholder={t("placeholders.compactionThresholdDefault", { tokens: defaultWindow.toLocaleString() })} onChange={setMaxInputTokens} />
            {origin(t("fields.maxInputTokens"), maxInputTokens.trim() !== "", reported(reportedWindow), () => setMaxInputTokens(""), "right-0 top-1")}
            {reportedWindow !== null && maxInputTokens.trim() ? (
              <p className="text-xs text-muted-foreground">{t("model.reportedWindow", { tokens: reportedWindow.toLocaleString() })}</p>
            ) : null}
          </div>
          <div className="relative">
            <TextInput label={t("fields.compactionThresholdTokens")} title={t("fields.compactionThresholdTokensHint")} value={compactAt} disabled={saving} placeholder={t("placeholders.compactionThresholdDefault", { tokens: defaultCompactionThreshold(Number(maxInputTokens.trim()) || defaultWindow).toLocaleString() })} onChange={setCompactAt} />
            {origin(t("fields.compactionThresholdTokens"), compactAt.trim() !== "", t("model.automatic"), () => setCompactAt(""), "right-0 top-1")}
          </div>
          <div className="relative space-y-1.5">
            <Choices
              label={t("fields.thinking")}
              name="model-thinking"
              options={thinkingChoices(catalog, initialThinking).map((value) => ({ value, label: t(`thinking.${value}`) }))}
              value={thinking}
              disabled={saving}
              onChange={setThinking}
              className="grid grid-cols-4 gap-1 rounded-xl bg-inset p-1"
              optionClassName="min-h-9 px-1 text-muted-foreground has-checked:bg-background has-checked:text-foreground"
            />
            {origin(t("fields.thinking"), thinking !== "default", reported(catalog?.thinking ?? null), () => setThinking("default"))}
            {catalog?.thinking_efforts ? <p className="text-xs text-muted-foreground">{t("model.supportedLevels")}</p> : null}
            {mayRejectThinking ? <p className="text-xs text-warning">{t("model.claudeBehindProxy")}</p> : null}
          </div>
          {hasOpenAIApi(connection.type) ? (
            <div className="relative">
              <TextInput label={t("fields.thinkingBudgetTokens")} value={budget} disabled={saving} onChange={setBudget} />
              {origin(t("fields.thinkingBudgetTokens"), budget.trim() !== "", null, () => setBudget(""), "right-0 top-1")}
            </div>
          ) : null}
          <div className="relative">
            <PanelSwitch label={t("fields.vision")} hint={t("fields.visionHint")} checked={vision ?? catalog?.vision ?? false} disabled={saving} onChange={setVision} />
            {origin(t("fields.vision"), vision !== null, reported(catalog?.vision ?? null), () => setVision(null), "right-16 top-2.5")}
          </div>
          <PanelSwitch
            label={t("fields.enabled")}
            hint={lockedRoles.length ? t("model.lockedByRole", { roles: lockedRoles.map((role) => t(`fields.${MODEL_ROLE_LABELS[role]}`)).join(", ") }) : t("fields.enabledHint")}
            checked={enabled}
            disabled={saving || lockedRoles.length > 0}
            onChange={setEnabled}
          />
        </div>

        <div className="space-y-3 border-t border-border p-4">
          {error ? <p role="alert" className="break-words text-sm text-destructive">{error}</p> : null}
          <div className="flex flex-wrap items-center gap-2">
            {stored ? (
              <>
                <button type="button" disabled={saving || lockedRoles.length > 0} onClick={() => remove(stored.id)} className={cn(secondaryButton, "text-destructive")}>
                  {t("model.remove")}
                </button>
                <button type="button" disabled={saving} onClick={startVariant} className={secondaryButton}>
                  {t("model.addVariant")}
                </button>
              </>
            ) : null}
            <button type="submit" disabled={saving} className="ml-auto inline-flex min-h-10 items-center gap-2 rounded-lg bg-primary px-4 text-sm font-medium text-primary-foreground transition-colors hover:bg-primary/90 disabled:opacity-50">
              {saving ? <Loader2 className="h-4 w-4 animate-spin" /> : null}
              {stored ? t("actions.save") : t("connection.add")}
            </button>
          </div>
        </div>
      </form>
    </dialog>
  );
}

function PanelSwitch({ label, hint, checked, disabled, onChange }: {
  label: string;
  hint: string;
  checked: boolean;
  disabled: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className="flex w-full items-center justify-between gap-4 rounded-lg text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed"
    >
      <span className="min-w-0">
        <span className="block text-sm font-medium">{label}</span>
        <span className="block text-xs text-muted-foreground">{hint}</span>
      </span>
      <SwitchTrack checked={checked} className={disabled ? "opacity-50" : undefined} />
    </button>
  );
}
