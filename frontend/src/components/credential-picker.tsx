"use client";

import { Check, CircleAlert, Folder, Globe, KeyRound, Loader2, User } from "lucide-react";
import { useEffect, useId, useState } from "react";
import { useTranslations } from "next-intl";

import { fetchCredential, searchCredentials, type CredentialEntry } from "@/lib/api";
import { cn } from "@/lib/utils";

const MIN_QUERY = 2;
const DEBOUNCE_MS = 250;

type Search = { query: string; entries: CredentialEntry[] } | { query: string; error: string };
type Resolution = { path: string; entry: CredentialEntry | null } | { path: string; error: string };
type Option = { kind: "entry"; entry: CredentialEntry } | { kind: "path"; path: string };

function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

/** How a bound slot names its entry: "name (username)". */
export function entryLabel(entry: CredentialEntry): string {
  return entry.username ? `${entry.name} (${entry.username})` : entry.name;
}

/**
 * Binds a credential slot to a vault path: searches the user's password manager on the server as one types, and
 * shows a bound path by its entry's name. Typed text with a `/` can be bound as a path as it is, for an entry the
 * search does not surface.
 */
export function CredentialPicker({
  id,
  server,
  value,
  disabled = false,
  onChange,
}: {
  id: string;
  server: string;
  value: string | null;
  disabled?: boolean;
  onChange: (vaultPath: string) => void;
}) {
  const t = useTranslations("skills.credentialPicker");
  const listId = useId();
  const statusId = useId();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(-1);
  const [search, setSearch] = useState<Search | null>(null);
  const [resolution, setResolution] = useState<Resolution | null>(null);

  const trimmed = query.trim();
  const tooShort = trimmed.length < MIN_QUERY;
  const current = search?.query === trimmed ? search : null;
  const loading = open && !tooShort && current === null;
  // The previous query's hits stay while the next one loads, so the list does not flicker on every key.
  const entries = !tooShort && search !== null && "entries" in search ? search.entries : [];
  const options: Option[] = [
    ...entries.map((entry): Option => ({ kind: "entry", entry })),
    ...(trimmed.includes("/") ? [{ kind: "path", path: trimmed } as const] : []),
  ];
  const active = activeIndex < options.length ? activeIndex : -1;
  const optionId = (index: number) => `${listId}-option-${index}`;

  useEffect(() => {
    if (!open || trimmed.length < MIN_QUERY) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      searchCredentials(server, trimmed, controller.signal)
        .then((found) => setSearch({ query: trimmed, entries: found }))
        .catch((err) => !controller.signal.aborted && setSearch({ query: trimmed, error: errorMessage(err) }));
    }, DEBOUNCE_MS);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [open, server, trimmed]);

  // Looked up per path, never from a preloaded list: the browser only ever sees the entries it asks about.
  useEffect(() => {
    if (value === null || resolution?.path === value) return;
    let cancelled = false;
    fetchCredential(server, value)
      .then((entry) => !cancelled && setResolution({ path: value, entry }))
      .catch((err) => !cancelled && setResolution({ path: value, error: errorMessage(err) }));
    return () => {
      cancelled = true;
    };
  }, [server, value, resolution?.path]);

  useEffect(() => {
    if (active >= 0) document.getElementById(`${listId}-option-${active}`)?.scrollIntoView?.({ block: "nearest" });
  }, [active, listId]);

  const resolved = value !== null && resolution?.path === value ? resolution : null;
  const boundEntry = resolved !== null && "entry" in resolved ? resolved.entry : null;
  const boundLabel = value === null ? "" : boundEntry ? entryLabel(boundEntry) : value;

  function close(): void {
    setOpen(false);
    setQuery("");
    setActiveIndex(-1);
  }

  function pick(option: Option): void {
    if (option.kind === "entry") {
      setResolution({ path: option.entry.vault_path, entry: option.entry });
      onChange(option.entry.vault_path);
    } else {
      onChange(option.path);
    }
    close();
  }

  function onKeyDown(event: React.KeyboardEvent<HTMLInputElement>): void {
    switch (event.key) {
      case "ArrowDown":
      case "ArrowUp": {
        event.preventDefault();
        setOpen(true);
        if (options.length === 0) return;
        const step = event.key === "ArrowDown" ? 1 : -1;
        setActiveIndex(active < 0 ? (step > 0 ? 0 : options.length - 1) : (active + step + options.length) % options.length);
        return;
      }
      case "Enter":
        // Closed, Enter submits the form as in any other field.
        if (!open) return;
        event.preventDefault();
        if (active >= 0) pick(options[active]);
        return;
      case "Escape":
        // Also while closed: a search input would otherwise clear itself and reopen the list.
        event.preventDefault();
        close();
        return;
    }
  }

  let status: React.ReactNode = null;
  if (tooShort) status = t("typeMore");
  else if (current !== null && "error" in current) status = <span className="text-destructive">{current.error}</span>;
  else if (loading && entries.length === 0) status = t("searching");
  else if (current !== null && entries.length === 0) status = t("noMatches");

  return (
    <div className="relative min-w-0">
      <div className="relative">
        <input
          id={id}
          // A search input: honest for a search box, and the one thing that keeps Bitwarden from offering logins here.
          type="search"
          role="combobox"
          aria-expanded={open}
          aria-controls={listId}
          aria-autocomplete="list"
          aria-activedescendant={open && active >= 0 ? optionId(active) : undefined}
          aria-describedby={value === null ? undefined : statusId}
          value={open ? query : boundLabel}
          placeholder={(open && boundLabel) || t("placeholder")}
          title={value ?? undefined}
          disabled={disabled}
          onFocus={() => setOpen(true)}
          onBlur={close}
          onChange={(event) => {
            setQuery(event.target.value);
            setActiveIndex(-1);
            setOpen(true);
          }}
          onKeyDown={onKeyDown}
          className="w-full rounded-md border border-border bg-background py-1 pl-2 pr-7 text-xs disabled:cursor-not-allowed disabled:opacity-60 [&::-webkit-search-cancel-button]:appearance-none"
        />
        {loading ? <Loader2 className="absolute right-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 animate-spin text-muted-foreground" /> : null}
      </div>
      {value !== null ? (
        <div id={statusId} className="mt-0.5 text-[11px]">
          {boundEntry ? <span className="block break-all font-mono text-muted-foreground">{value}</span> : null}
          {resolved !== null && "error" in resolved ? (
            <Warning>{t("lookupFailed", { error: resolved.error })}</Warning>
          ) : resolved !== null && boundEntry === null ? (
            <Warning>{t("notFound")}</Warning>
          ) : boundEntry?.type && boundEntry.type !== "login" ? (
            // The slot's value is the entry's password, which only a login has: say so now, not at the first fetch.
            <Warning>{t("notLogin", { type: t(`types.${boundEntry.type}`) })}</Warning>
          ) : null}
        </div>
      ) : null}
      {open ? (
        <div className="absolute z-30 mt-1 w-full overflow-hidden rounded-lg border border-border bg-background shadow-xl">
          {status ? (
            <p role="status" className="px-3 py-2 text-xs text-muted-foreground">
              {status}
            </p>
          ) : null}
          <div id={listId} role="listbox" aria-label={t("results")} className="max-h-72 overflow-y-auto p-1 empty:hidden">
            {options.map((option, index) => (
              <div
                key={option.kind === "entry" ? option.entry.vault_path : "path"}
                id={optionId(index)}
                role="option"
                aria-selected={index === active}
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => pick(option)}
                className={cn(
                  "flex cursor-pointer items-start gap-2 rounded-md px-2.5 py-2",
                  index === active ? "bg-accent text-accent-foreground" : "hover:bg-accent/50",
                )}
              >
                {option.kind === "entry" ? <EntryOption entry={option.entry} bound={option.entry.vault_path === value} /> : <PathOption path={option.path} />}
              </div>
            ))}
          </div>
        </div>
      ) : null}
    </div>
  );
}

function Warning({ children }: { children: React.ReactNode }) {
  return (
    <span className="flex items-start gap-1 text-warning">
      <CircleAlert className="mt-px h-3 w-3 shrink-0" />
      {children}
    </span>
  );
}

function EntryOption({ entry, bound }: { entry: CredentialEntry; bound: boolean }) {
  const t = useTranslations("skills.credentialPicker");
  const details = [
    { icon: User, label: t("username"), text: entry.username },
    { icon: Globe, label: t("host"), text: entry.host },
    { icon: Folder, label: t("folder"), text: entry.folder },
  ].filter((detail) => detail.text);
  return (
    <>
      <span className="min-w-0 flex-1">
        <span className="flex flex-wrap items-center gap-1.5">
          <span className="break-words text-sm font-medium">{entry.name}</span>
          {entry.type ? <span className="rounded bg-muted px-1.5 text-[11px] text-muted-foreground">{t(`types.${entry.type}`)}</span> : null}
          <span className="rounded bg-muted px-1.5 font-mono text-[11px] text-muted-foreground">{entry.backend}</span>
        </span>
        {details.length > 0 ? (
          <span className="mt-0.5 flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-muted-foreground">
            {details.map(({ icon: Icon, label, text }) => (
              <span key={label} title={label} className="inline-flex min-w-0 items-center gap-1 break-all">
                <Icon className="h-3 w-3 shrink-0" aria-label={label} />
                {text}
              </span>
            ))}
          </span>
        ) : null}
      </span>
      {bound ? <Check className="h-4 w-4 shrink-0" /> : null}
    </>
  );
}

function PathOption({ path }: { path: string }) {
  const t = useTranslations("skills.credentialPicker");
  return (
    <span className="flex min-w-0 items-start gap-2">
      <KeyRound className="mt-0.5 h-3.5 w-3.5 shrink-0 text-muted-foreground" />
      <span className="min-w-0">
        <span className="block text-sm">{t("usePath")}</span>
        <span className="block break-all font-mono text-xs text-muted-foreground">{path}</span>
      </span>
    </span>
  );
}
