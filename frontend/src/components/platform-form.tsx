"use client";

import { Check, Loader2, Save } from "lucide-react";
import { useTranslations } from "next-intl";
import { type ReactNode, useCallback, useEffect, useState } from "react";

import { SwitchTrack } from "@/components/switch-row";
import { cn } from "@/lib/utils";

/** Messages of the `platformSettings` namespace, which the admin's Models and Defaults tabs share. */
export type Translate = (key: string, values?: Record<string, string | number>) => string;

export const inputClassName = cn(
  "w-full rounded-xl border border-border bg-background px-3 py-2.5 text-sm",
  "outline-none transition-colors placeholder:text-muted-foreground/50",
  "focus:border-ring focus:ring-2 focus:ring-ring/30",
);

interface PlatformFormState<Draft> {
  /** Null until loaded, and when loading failed (see `error`). */
  draft: Draft | null;
  loading: boolean;
  saving: boolean;
  changed: boolean;
  error: string | null;
  notice: string | null;
  updateDraft: (patch: Partial<Draft>) => void;
  submit: () => Promise<void>;
}

/** The draft of one admin tab: loaded on mount, edited locally, replaced by what the server returns on save.
 * `load` has to be stable, a new one reloads the draft. `save` throws what the user should read. */
export function usePlatformForm<Draft extends object>(
  load: () => Promise<Draft>,
  save: (draft: Draft) => Promise<Draft>,
): PlatformFormState<Draft> {
  const t = useTranslations("platformSettings");
  const [stored, setStored] = useState<Draft | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const reset = useCallback((next: Draft) => {
    setStored(next);
    setDraft(next);
  }, []);

  const reload = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      reset(await load());
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : t("errors.load"));
    } finally {
      setLoading(false);
    }
  }, [load, reset, t]);

  useEffect(() => {
    const timer = window.setTimeout(() => void reload(), 0);
    return () => window.clearTimeout(timer);
  }, [reload]);

  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(null), 30_000);
    return () => window.clearTimeout(timer);
  }, [notice]);

  const changed = JSON.stringify(draft) !== JSON.stringify(stored);

  function updateDraft(patch: Partial<Draft>): void {
    setNotice(null);
    setDraft((current) => current ? { ...current, ...patch } : current);
  }

  async function submit(): Promise<void> {
    if (!draft || !changed) return;
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      reset(await save(draft));
      setNotice(t("notices.saved"));
    } catch (saveError) {
      setError(saveError instanceof Error ? saveError.message : t("errors.save"));
    } finally {
      setSaving(false);
    }
  }

  return { draft, loading, saving, changed, error, notice, updateDraft, submit };
}

export function PlatformForm<Draft>({ form, children }: { form: PlatformFormState<Draft>; children: (draft: Draft) => ReactNode }) {
  const t = useTranslations("platformSettings");
  const { draft, loading, saving, changed, error, notice } = form;

  if (loading) {
    return <div className="flex min-h-0 flex-1 items-center justify-center text-sm text-muted-foreground"><Loader2 className="mr-2 h-4 w-4 animate-spin" />{t("status.loading")}</div>;
  }

  if (!draft) {
    return <div className="flex min-h-0 flex-1 items-center justify-center px-6 text-sm text-destructive">{error ?? t("status.unavailable")}</div>;
  }

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        void form.submit();
      }}
      className="flex min-h-0 flex-1 flex-col"
    >
      {/* Outside the scroll container, so it can never cover a field or its label. */}
      <div className="shrink-0 px-5 py-3 sm:px-6">
        <div className="mx-auto flex w-full max-w-6xl items-center justify-between gap-3">
          <div role="status" className={cn("min-w-0 text-sm", error ? "text-destructive" : "text-muted-foreground")}>
            {error ?? (notice ? <span className="inline-flex items-center gap-2"><Check className="h-4 w-4" />{notice}</span> : null)}
          </div>
          <button
            type="submit"
            disabled={saving || !changed}
            className="inline-flex min-h-10 shrink-0 items-center justify-center gap-2 rounded-lg bg-primary px-4 py-2 text-sm font-medium text-primary-foreground transition-colors hover:bg-primary/90 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {saving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
            {saving ? t("actions.saving") : t("actions.save")}
          </button>
        </div>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-5 pb-5 sm:px-6">
        <div className="mx-auto flex w-full max-w-6xl flex-col gap-4">{children(draft)}</div>
      </div>
    </form>
  );
}

export function Section({ title, action, children }: { title: string; action?: ReactNode; children: ReactNode }) {
  return (
    <section className="rounded-2xl bg-surface p-4 sm:p-5">
      <div className="mb-4 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <h2 className="text-sm font-semibold text-foreground">{title}</h2>
        {action ? <div className="shrink-0">{action}</div> : null}
      </div>
      {children}
    </section>
  );
}

export function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label className="block space-y-1.5">
      <span className="text-xs font-medium text-muted-foreground">{label}</span>
      {children}
    </label>
  );
}

export function TextInput({ label, value, onChange, placeholder, onBlur, disabled = false, title }: { label: string; value: string; onChange: (value: string) => void; placeholder?: string; onBlur?: () => void; disabled?: boolean; title?: string }) {
  return (
    <Field label={label}>
      <input type="text" value={value} disabled={disabled} placeholder={placeholder} title={title} onBlur={onBlur} onChange={(event) => onChange(event.target.value)} className={inputClassName} />
    </Field>
  );
}

/** A limit field: empty and 0 both mean no limit. */
export function numericLimit(value: string, field: string, t: Translate): number | null {
  const normalized = value.trim();
  if (!normalized) return null;
  if (!/^\d+$/.test(normalized)) {
    throw new Error(t("errors.wholeNumber", { field }));
  }
  const parsed = Number(normalized);
  return parsed > 0 ? parsed : null;
}

/** A switch with its label on the left, like the other fields of a dialog. */
export function SwitchField({ label, hint, checked, disabled, onChange }: {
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
