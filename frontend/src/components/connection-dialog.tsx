"use client";

import { Loader2 } from "lucide-react";
import { useTranslations } from "next-intl";
import { type FormEvent, type ReactNode, useEffect, useRef, useState } from "react";

import { ConnectionLogo } from "@/components/brand-logos";
import { inputClassName, SwitchField, TextInput } from "@/components/platform-form";
import {
  addPlatformConnection,
  CONNECTION_TYPES,
  removePlatformConnection,
  updatePlatformConnection,
  type ConnectionType,
  type OpenAIApi,
  type PlatformConnectionInfo,
  type PlatformConnectionInput,
} from "@/lib/api";
import type { OfferedModel } from "@/lib/model-catalog";
import { MODEL_ROLE_LABELS, type ModelRole } from "@/lib/model-roles";
import { cn } from "@/lib/utils";

type SecretSource = "none" | "raw" | "env" | "file";
const SECRET_SOURCES: SecretSource[] = ["none", "raw", "env", "file"];

/** The types that may be switched later: a migrated catalog can't tell a LiteLLM proxy from other servers. */
const SELF_HOSTED: ConnectionType[] = ["litellm", "openai-compatible"];

/** What the server falls back to without a key of the connection's own. */
const KEY_VARIABLES: Partial<Record<ConnectionType, string>> = {
  anthropic: "ANTHROPIC_API_KEY",
  google: "GOOGLE_API_KEY",
  openai: "OPENAI_API_KEY",
  openrouter: "OPENROUTER_API_KEY",
};

const DEFAULT_PREFIXES: Partial<Record<ConnectionType, string>> = { litellm: "proxy", "google-vertex": "vertex", "openai-compatible": "local" };

export function isSelfHosted(type: ConnectionType): boolean {
  return SELF_HOSTED.includes(type);
}

export function hasOpenAIApi(type: ConnectionType): boolean {
  return type === "openai" || isSelfHosted(type);
}

function takesKey(type: ConnectionType): boolean {
  return type !== "chatgpt" && type !== "other";
}

function defaultApi(type: ConnectionType): OpenAIApi {
  return type === "openai" ? "responses" : "chat";
}

/** Scheme, host and port as written, without a user name and password. The server compares the same, and rejects other URLs. */
function serverOf(baseUrl: string): string | undefined {
  return /^(https?:\/\/)(?:[^/?#]*@)?([^/?#]*)/.exec(baseUrl.trim())?.slice(1).join("").toLowerCase();
}

/** The usual prefix of the type, numbered like the server does it for migrated connections. */
export function suggestedPrefix(type: ConnectionType, taken: string[]): string {
  const base = DEFAULT_PREFIXES[type] ?? type;
  let prefix = base;
  for (let number = 2; taken.includes(prefix); number += 1) prefix = `${base}-${number}`;
  return prefix;
}

/** Adds a connection, or edits *connection*, which can't be disabled or removed while its models have *roles*. *onSaved* gets the new catalog, and what the provider of a new connection offers. */
export function ConnectionDialog({
  server,
  token,
  connection,
  roles,
  takenPrefixes,
  onClose,
  onSaved,
}: {
  server: string;
  token: string;
  connection: PlatformConnectionInfo | null;
  roles: ModelRole[];
  takenPrefixes: string[];
  onClose: () => void;
  onSaved: (catalog: PlatformConnectionInfo[], offered: OfferedModel[] | null) => void;
}) {
  const t = useTranslations("platformSettings.connection");
  const tFields = useTranslations("platformSettings.fields");
  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const [type, setType] = useState<ConnectionType>(connection?.type ?? "litellm");
  // Null follows the type, until the admin types something.
  const [typedName, setTypedName] = useState<string | null>(connection?.name ?? null);
  const [typedPrefix, setTypedPrefix] = useState<string | null>(null);
  const [typedApi, setTypedApi] = useState<OpenAIApi | null>(connection?.api ?? null);
  const [baseUrl, setBaseUrl] = useState(connection?.base_url ?? "");
  const storedSource = connection?.api_key.source ?? "none";
  const [source, setSource] = useState<SecretSource>(connection ? storedSource : "raw");
  const [secret, setSecret] = useState(connection?.api_key.value ?? "");
  const [enabled, setEnabled] = useState(connection?.enabled ?? true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    dialogRef.current?.showModal();
  }, []);

  const name = typedName ?? t(`types.${type}`);
  const prefix = connection?.prefix ?? typedPrefix ?? suggestedPrefix(type, takenPrefixes);
  const api = typedApi ?? defaultApi(type);
  const hasStoredKey = source === "raw" && storedSource === "raw";
  const typedServer = serverOf(baseUrl);
  // A stored key never goes to another server.
  const needsNewKey = hasStoredKey && isSelfHosted(type) && typedServer !== undefined && typedServer !== serverOf(connection?.base_url ?? "");
  const keepsStoredKey = hasStoredKey && !needsNewKey && !secret;
  const typeOptions = !connection ? CONNECTION_TYPES : isSelfHosted(connection.type) ? SELF_HOSTED : [];

  function changeSource(next: SecretSource): void {
    setSource(next);
    setSecret(next === storedSource ? connection?.api_key.value ?? "" : "");
  }

  /** Closes the dialog once *request* is through. If that fails, the dialog stays and says why. */
  async function change(request: () => Promise<void>): Promise<void> {
    setSaving(true);
    setError(null);
    try {
      await request();
      dialogRef.current?.close();
    } catch (changeError) {
      setError(changeError instanceof Error ? changeError.message : String(changeError));
      setSaving(false);
    }
  }

  function save(event: FormEvent): void {
    event.preventDefault();
    const input: PlatformConnectionInput = {
      type,
      name,
      base_url: isSelfHosted(type) ? baseUrl : null,
      api: hasOpenAIApi(type) ? api : null,
      enabled,
      ...(takesKey(type) && !keepsStoredKey ? { api_key: source === "none" ? { source: null } : { source, value: secret } } : {}),
    };
    void change(async () => {
      if (connection) {
        onSaved(await updatePlatformConnection(server, token, connection.prefix, input), null);
      } else {
        const added = await addPlatformConnection(server, token, { ...input, prefix });
        onSaved(added.connections, added.offered);
      }
    });
  }

  function remove({ prefix, name, models }: PlatformConnectionInfo): void {
    if (!window.confirm(t("confirmRemove", { name, count: models.length }))) return;
    void change(async () => onSaved(await removePlatformConnection(server, token, prefix), null));
  }

  const variable = KEY_VARIABLES[type];
  return (
    <dialog
      ref={dialogRef}
      onClose={onClose}
      aria-labelledby="connection-dialog-title"
      className="m-auto max-h-[calc(100vh-2rem)] w-[min(38rem,calc(100vw-2rem))] overflow-y-auto rounded-2xl border border-border bg-background p-0 text-foreground shadow-xl backdrop:bg-black/40"
    >
      <form onSubmit={save} className="space-y-5 p-5">
        <h2 id="connection-dialog-title" className="text-lg font-semibold tracking-tight">
          {connection ? t("editTitle") : t("addTitle")}
        </h2>

        {typeOptions.length ? (
          <Choices
            label={t("type")}
            name="connection-type"
            options={typeOptions.map((value) => ({
              value,
              label: <span className="flex flex-col items-center gap-1.5"><ConnectionLogo type={value} className="h-5 w-5" />{t(`types.${value}`)}</span>,
            }))}
            value={type}
            disabled={saving}
            onChange={setType}
            className="grid grid-cols-2 gap-2 sm:grid-cols-4"
            optionClassName="bg-surface px-2 py-3 has-checked:bg-primary/15 has-checked:text-primary"
          />
        ) : null}

        {isSelfHosted(type) ? (
          <TextInput label={t("baseUrl")} value={baseUrl} disabled={saving} placeholder="https://llm.example.com/v1" onChange={setBaseUrl} />
        ) : null}

        <div className="space-y-1.5">
          <div className={cn("grid gap-4", connection ? null : "sm:grid-cols-[1fr_12rem]")}>
            <TextInput label={t("name")} value={name} disabled={saving} onChange={setTypedName} />
            {connection ? null : <TextInput label={t("prefix")} value={prefix} disabled={saving} onChange={setTypedPrefix} />}
          </div>
          {connection ? null : (
            <p className="text-xs text-muted-foreground">
              {t.rich("prefixHint", { id: `${prefix}:gemini-3.5-flash`, code: (chunks) => <code className="break-all font-mono text-foreground">{chunks}</code> })}
            </p>
          )}
        </div>

        {takesKey(type) ? (
          <div className="space-y-2">
            <Choices
              label={t("apiKey")}
              name="connection-key-source"
              options={SECRET_SOURCES.map((value) => ({ value, label: t(`sources.${value}`) }))}
              value={source}
              disabled={saving}
              onChange={changeSource}
              className="grid grid-cols-2 gap-1 rounded-xl bg-inset p-1 sm:grid-cols-4"
              optionClassName="min-h-9 px-2 text-muted-foreground has-checked:bg-background has-checked:text-foreground"
            />
            {source === "none" ? (
              <p className="text-xs text-muted-foreground">{variable ? t("noKeyVariable", { variable }) : t(type === "google-vertex" ? "noKeyVertex" : "noKey")}</p>
            ) : (
              <input
                type={source === "raw" ? "password" : "text"}
                value={secret}
                disabled={saving}
                required={needsNewKey}
                aria-label={t(`values.${source}`)}
                aria-describedby={needsNewKey ? "connection-new-key-hint" : undefined}
                placeholder={hasStoredKey && !needsNewKey ? t("keepKey") : t(`values.${source}`)}
                autoComplete="new-password"
                data-1p-ignore="true"
                data-bwignore="true"
                data-lpignore="true"
                spellCheck={false}
                onChange={(event) => setSecret(event.target.value)}
                className={cn(inputClassName, "font-mono")}
              />
            )}
            {needsNewKey ? <p id="connection-new-key-hint" className="text-xs text-muted-foreground">{t("newKeyHint")}</p> : null}
          </div>
        ) : type === "chatgpt" ? (
          <p className="text-sm text-muted-foreground">{t("chatgptHint")}</p>
        ) : null}

        {hasOpenAIApi(type) ? (
          <label className="block space-y-1.5">
            <span className="text-xs font-medium text-muted-foreground">{t("api")}</span>
            <select value={api} disabled={saving} onChange={(event) => setTypedApi(event.target.value as OpenAIApi)} className={inputClassName}>
              <option value="chat">{t("apis.chat")}</option>
              <option value="responses">{t("apis.responses")}</option>
            </select>
          </label>
        ) : null}

        {connection ? (
          <SwitchField
            label={tFields("enabled")}
            hint={roles.length ? t("lockedByRole", { roles: roles.map((role) => tFields(MODEL_ROLE_LABELS[role])).join(", ") }) : t("enabledHint")}
            checked={enabled}
            disabled={saving || roles.length > 0}
            onChange={setEnabled}
          />
        ) : null}

        {error ? <p role="alert" className="break-words text-sm text-destructive">{error}</p> : null}

        <div className="flex flex-wrap justify-end gap-2">
          {connection ? (
            <button type="button" disabled={saving || roles.length > 0} onClick={() => remove(connection)} className="-ml-3 mr-auto min-h-10 rounded-lg px-3 text-sm font-medium text-destructive transition-colors hover:bg-destructive/10 disabled:cursor-not-allowed disabled:opacity-50">
              {t("remove")}
            </button>
          ) : null}
          <div className="flex gap-2">
            <button type="button" disabled={saving} onClick={() => dialogRef.current?.close()} className="min-h-10 rounded-lg bg-muted px-4 text-sm font-medium transition-colors hover:bg-muted/80 disabled:opacity-50">
              {t("cancel")}
            </button>
            <button type="submit" disabled={saving} className="inline-flex min-h-10 items-center gap-2 rounded-lg bg-primary px-4 text-sm font-medium text-primary-foreground transition-colors hover:bg-primary/90 disabled:opacity-50">
              {saving ? <Loader2 className="h-4 w-4 animate-spin" /> : null}
              {connection ? t("save") : t("add")}
            </button>
          </div>
        </div>
      </form>
    </dialog>
  );
}

export function Choices<Value extends string>({ label, name, options, value, disabled, onChange, className, optionClassName }: {
  label: string;
  name: string;
  options: { value: Value; label: ReactNode }[];
  value: Value;
  disabled: boolean;
  onChange: (value: Value) => void;
  className: string;
  optionClassName: string;
}) {
  return (
    <fieldset disabled={disabled} className="space-y-1.5">
      <legend className="text-xs font-medium text-muted-foreground">{label}</legend>
      <div className={className}>
        {options.map((option) => (
          <label
            key={option.value}
            className={cn(
              "flex cursor-pointer items-center justify-center rounded-lg text-center text-sm font-medium transition-colors",
              "has-focus-visible:ring-2 has-focus-visible:ring-ring",
              optionClassName,
            )}
          >
            <input type="radio" name={name} value={option.value} checked={option.value === value} onChange={() => onChange(option.value)} className="sr-only" />
            {option.label}
          </label>
        ))}
      </div>
    </fieldset>
  );
}
