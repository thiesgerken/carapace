"use client";

import { Loader2, RotateCcw } from "lucide-react";
import { useId, useState } from "react";
import { useTranslations } from "next-intl";

import type { KnowledgeSkillConfig, KnowledgeSkillSetting, SkillConfigValue } from "@/lib/api";

import { CredentialPicker } from "./credential-picker";

type Draft = Record<string, SkillConfigValue | null>;

/** Declarations can arrive after mount. Only explicit edits and the stale keys go into the commit. */
function formValues<T extends SkillConfigValue>(saved: [string, T | null][], edits: Record<string, T | null>, stale: string[]) {
  const values = Object.fromEntries(saved);
  const changes: Record<string, T | null> = Object.fromEntries(stale.map((name) => [name, null]));
  for (const [name, value] of saved) {
    if (Object.hasOwn(edits, name) && edits[name] !== value) {
      values[name] = edits[name];
      changes[name] = edits[name];
    }
  }
  return { values, changes };
}

/**
 * The message of Nix's last `error:` line: what went wrong, without the trace above it. Lines Nix marks
 * `error (ignored):` are noise from its caches. A log without such a line is shown as it is.
 */
export function nixError(log: string): string {
  const errors = log.split("\n").filter((line) => /^\s*error: /.test(line));
  return errors.length > 0 ? errors[errors.length - 1].trim().replace(/^error: /, "") : log.trim();
}

function SettingInput({
  setting,
  value,
  onChange,
}: {
  setting: KnowledgeSkillSetting;
  value: SkillConfigValue | null;
  onChange: (value: SkillConfigValue | null) => void;
}) {
  const id = `skill-setting-${setting.name}`;
  const cls = "w-full rounded-md border border-border bg-background px-2 py-1 font-mono text-xs";
  switch (setting.type) {
    case "bool":
      return (
        <input
          id={id}
          type="checkbox"
          checked={Boolean(value ?? setting.default)}
          onChange={(event) => onChange(event.target.checked)}
          className="h-4 w-4"
        />
      );
    case "int":
      return (
        <input
          id={id}
          type="number"
          step={1}
          value={value === null ? "" : String(value)}
          placeholder={setting.default === null ? "" : String(setting.default)}
          // Empty means back to the default; anything else must be a whole number, as the Nix option.
          onChange={(event) => onChange(event.target.value === "" ? null : Number(event.target.value))}
          className={cls}
        />
      );
    default:
      return (
        <input
          id={id}
          type="text"
          value={value === null ? "" : String(value)}
          placeholder={setting.default === null ? "" : String(setting.default)}
          onChange={(event) => onChange(event.target.value === "" ? null : event.target.value)}
          className={cls}
        />
      );
  }
}

/** One skill's entry in skills/config.json: on or off, and its settings. Saving commits it. */
export function SkillConfigForm({
  server,
  skill,
  saving,
  onSave,
}: {
  server: string;
  skill: KnowledgeSkillConfig;
  saving: boolean;
  onSave: (enable: boolean, settings: Draft, credentials: Record<string, string | null>) => void;
}) {
  const t = useTranslations("skills.config");
  const settings = skill.settings ?? [];
  const [enabled, setEnabled] = useState(skill.enabled);
  const enabledHintId = useId();
  const slots = skill.credentials ?? [];
  const [edits, setEdits] = useState<Draft>({});
  const [bindingEdits, setBindingEdits] = useState<Record<string, string | null>>({});
  const { values: draft, changes: changed } = formValues(
    settings.map((setting) => [setting.name, setting.value]), edits, skill.stale_settings,
  );
  const { values: bindings, changes: changedBindings } = formValues(
    slots.map((slot) => [slot.name, slot.binding]), bindingEdits, skill.stale_credentials,
  );

  const invalid = settings.some((setting) => setting.type === "int" && draft[setting.name] != null && !Number.isInteger(draft[setting.name]));
  const dirty = enabled !== skill.enabled || Object.keys(changed).length > 0 || Object.keys(changedBindings).length > 0;

  function staleRow(name: string) {
    return (
      <div key={name} className="grid gap-1 sm:grid-cols-[12rem_1fr] sm:gap-3">
        <code className="break-all font-mono font-medium">{name}</code>
        <span className="text-warning">{t("stale")}</span>
      </div>
    );
  }

  return (
    <form
      className="space-y-3 rounded-md bg-inset p-3"
      onSubmit={(event) => {
        event.preventDefault();
        onSave(enabled, changed, changedBindings);
      }}
    >
      <label className="flex items-start gap-2">
        <input
          type="checkbox"
          checked={enabled}
          onChange={(event) => setEnabled(event.target.checked)}
          aria-describedby={enabledHintId}
          className="mt-0.5 h-4 w-4 shrink-0"
        />
        <span className="min-w-0">
          <span className="block font-medium">{t("enabled")}</span>
          <span id={enabledHintId} className="block text-xs text-muted-foreground">{t("enabledHint")}</span>
        </span>
      </label>
      {skill.detail ? (
        <div className="space-y-1 text-xs">
          <p className="break-words font-mono text-destructive">{nixError(skill.detail)}</p>
          <details>
            <summary className="cursor-pointer text-muted-foreground">{t("fullLog")}</summary>
            <pre className="mt-1 whitespace-pre-wrap break-words text-muted-foreground">{skill.detail}</pre>
          </details>
        </div>
      ) : null}
      {skill.settings === null ? (
        <p className="text-muted-foreground">{t("notKnownYet")}</p>
      ) : settings.length === 0 && skill.stale_settings.length === 0 ? (
        <p className="text-muted-foreground">{t("noSettings")}</p>
      ) : (
        <div className="space-y-2">
          {settings.map((setting) => (
            <div key={setting.name} className="grid gap-1 sm:grid-cols-[12rem_1fr_auto] sm:items-center sm:gap-3">
              <label htmlFor={`skill-setting-${setting.name}`} className="min-w-0">
                <code className="font-mono font-medium">{setting.name}</code>
                {setting.missing && draft[setting.name] == null ? <span className="ml-2 text-warning">{t("required")}</span> : null}
                {setting.description ? <span className="block text-muted-foreground">{setting.description}</span> : null}
              </label>
              <SettingInput
                setting={setting}
                value={draft[setting.name] ?? null}
                onChange={(value) => setEdits((current) => ({ ...current, [setting.name]: value }))}
              />
              <button
                type="button"
                title={t("reset")}
                aria-label={t("reset")}
                disabled={draft[setting.name] == null}
                onClick={() => setEdits((current) => ({ ...current, [setting.name]: null }))}
                className="justify-self-start rounded-md p-1 text-muted-foreground hover:bg-muted disabled:opacity-30"
              >
                <RotateCcw className="h-3.5 w-3.5" />
              </button>
            </div>
          ))}
          {skill.stale_settings.map(staleRow)}
        </div>
      )}
      {slots.length > 0 || skill.stale_credentials.length > 0 ? (
        <div className="space-y-2">
          <h3 className="text-xs font-medium text-muted-foreground">{t("credentials")}</h3>
          {slots.map((slot) => (
            <div key={slot.name} className="grid gap-1 sm:grid-cols-[12rem_1fr_auto] sm:items-center sm:gap-3">
              <label htmlFor={`skill-credential-${slot.name}`} className="min-w-0">
                <code className="font-mono font-medium">{slot.name}</code>
                {bindings[slot.name] == null ? <span className="ml-2 text-warning">{t("unbound")}</span> : null}
                {slot.description ? <span className="block text-muted-foreground">{slot.description}</span> : null}
              </label>
              <CredentialPicker
                id={`skill-credential-${slot.name}`}
                server={server}
                value={bindings[slot.name] ?? null}
                onChange={(vaultPath) => setBindingEdits((current) => ({ ...current, [slot.name]: vaultPath }))}
              />
              <button
                type="button"
                title={t("unbind")}
                aria-label={t("unbind")}
                disabled={bindings[slot.name] == null}
                onClick={() => setBindingEdits((current) => ({ ...current, [slot.name]: null }))}
                className="justify-self-start rounded-md p-1 text-muted-foreground hover:bg-muted disabled:opacity-30"
              >
                <RotateCcw className="h-3.5 w-3.5" />
              </button>
            </div>
          ))}
          {skill.stale_credentials.map(staleRow)}
        </div>
      ) : null}
      <button
        type="submit"
        disabled={!dirty || invalid || saving}
        className="inline-flex items-center gap-1.5 rounded-md bg-primary px-2.5 py-1 text-xs font-medium text-primary-foreground transition-colors hover:bg-primary/90 disabled:cursor-not-allowed disabled:opacity-50"
      >
        {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
        {saving ? t("saving") : t("save")}
      </button>
    </form>
  );
}
