"use client";

import { useEffect, useId, useMemo, useRef, useState, type MouseEvent as ReactMouseEvent } from "react";
import { ArrowRight, Check, ChevronDown, Lock, Search, User } from "lucide-react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { ModelLogo } from "@/components/brand-logos";
import { useModelLock } from "@/components/chatgpt-connection";
import { ModelPrice, PriceLegend } from "@/components/model-price";
import { compactTokens } from "@/components/model-row";
import type { AvailableModelInfo } from "@/lib/api";
import { SUBSCRIPTION_PROVIDER } from "@/lib/model-catalog";
import { cn } from "@/lib/utils";

/** The prefix of the entry's connection and the rest of its ID. A migrated model can have an ID without a prefix. */
function splitId({ id, provider, name }: AvailableModelInfo): [string | null, string] {
  const colon = id.indexOf(":");
  // Without a provider, nothing but the ID is known, so its name says nothing about the prefix.
  return colon < 0 || (provider && id === name) ? [null, id] : [id.slice(0, colon), id.slice(colon + 1)];
}

/** The entries by connection, in the order they came in: the server sorts them. Without a prefix, they go by provider. */
function groupEntries(entries: AvailableModelInfo[]): [string, AvailableModelInfo[]][] {
  const groups = new Map<string, AvailableModelInfo[]>();
  for (const entry of entries) {
    const key = splitId(entry)[0] ?? entry.provider;
    const group = groups.get(key);
    if (group) group.push(entry);
    else groups.set(key, [entry]);
  }
  return [...groups];
}

function matches({ id, provider, name }: AvailableModelInfo, words: string[]): boolean {
  const text = `${id} ${provider} ${name}`.toLowerCase();
  return words.every((word) => text.includes(word));
}

function hasPrice(entry: AvailableModelInfo): boolean {
  return Boolean(entry.price ?? entry.estimated_price);
}

function isSubscription(entry: AvailableModelInfo): boolean {
  return entry.provider === SUBSCRIPTION_PROVIDER;
}

function EntryPrice({ entry, compact }: { entry: AvailableModelInfo; compact?: boolean }) {
  return <ModelPrice reported={entry.price ?? null} estimated={entry.estimated_price ?? null} subscription={isSubscription(entry)} compact={compact} />;
}

export function withSelectedModelOption(
  entries: AvailableModelInfo[],
  selectedId: string | null | undefined,
): AvailableModelInfo[] {
  const normalizedId = selectedId?.trim();
  if (!normalizedId) {
    return entries;
  }
  if (entries.some((entry) => entry.id === normalizedId)) {
    return entries;
  }
  return [...entries, { id: normalizedId, provider: "", name: normalizedId, max_input_tokens: null }];
}

/** A model that applies while none is chosen, with a *label* if there are several. */
export interface DefaultModel {
  id: string;
  label?: string;
}

export interface ModelPickerProps {
  value: string | null | undefined;
  entries: AvailableModelInfo[];
  onChange: (value: string | null) => void;
  disabled: boolean;
  /** Names the choice of no model. */
  defaultLabel: string;
  /** What that choice comes down to. Empty while that is unknown, or if a model has to be chosen. */
  defaultModels?: DefaultModel[];
  /** The choice applies to every user, so the lack of an own ChatGPT subscription locks nothing. */
  forAllUsers?: boolean;
  /** Elements that name and describe the picker, where no <label> is around it. */
  labelId?: string;
  descriptionId?: string;
}

/** The choice of no model, with the models that apply then. */
function DefaultChoice({ label, models, entries, logoClassName }: { label: string; models: DefaultModel[]; entries: AvailableModelInfo[]; logoClassName: string }) {
  const logo = ({ id }: DefaultModel, size: string) => (
    <ModelLogo name={entries.find((entry) => entry.id === id)?.name || id} className={cn("shrink-0 opacity-60", size)} />
  );
  const single = models.length === 1;
  return (
    <>
      {single ? logo(models[0], logoClassName) : null}
      <span className="min-w-0 flex-1 leading-tight">
        <span className="block text-sm font-medium text-muted-foreground">{label}</span>
        {models.map((model) => (
          <span key={model.label ?? model.id} className="mt-1 flex items-center gap-1.5 text-[11px] text-muted-foreground">
            {single ? null : logo(model, "h-3.5 w-3.5")}
            <span className="min-w-0 break-all">{model.label ? `${model.label}: ` : null}<span className="font-mono">{model.id}</span></span>
          </span>
        ))}
      </span>
    </>
  );
}

function ModelOption({ entry, selected, onSelect, lockedHintId }: {
  entry: AvailableModelInfo;
  selected: boolean;
  onSelect: () => void;
  /** Set on a locked model: the element that explains why it can't be chosen. */
  lockedHintId?: string;
}) {
  const ownId = splitId(entry)[1];
  // A variant's ID is the provider's name with a suffix. A model that is no longer known has its ID as its name.
  const namedLikeId = [entry.id, ownId].includes(entry.name) || ownId.startsWith(`${entry.name}-`);
  const locked = lockedHintId !== undefined;
  return (
    <button
      type="button"
      role="option"
      aria-selected={selected}
      // Not `disabled`: keyboard users must be able to reach the option to learn that it is locked, and why.
      aria-disabled={locked || undefined}
      aria-describedby={lockedHintId}
      onClick={locked ? undefined : onSelect}
      className={cn(
        "flex w-full items-center gap-3 rounded-lg px-3 py-2 text-left transition-colors",
        locked && "cursor-not-allowed text-muted-foreground",
        selected ? "bg-accent text-accent-foreground" : !locked && "hover:bg-accent/50",
      )}
    >
      <ModelLogo name={entry.name || entry.id} className={cn("h-4 w-4 shrink-0", locked && "opacity-50")} />
      <span className="flex min-w-0 flex-1 flex-col gap-x-4 gap-y-0.5 @md:flex-row @md:items-center">
        <span className="flex min-w-0 flex-1 flex-wrap items-baseline gap-x-2 break-all font-mono text-xs leading-tight">
          <span className="font-medium">{ownId}</span>
          {entry.name && !namedLikeId ? <>{" "}<span className="text-[11px] text-muted-foreground">{entry.name}</span></> : null}
        </span>
        {/* Keeps its columns without a value, so that those of all rows line up. */}
        <span className="flex flex-wrap items-baseline gap-x-3 text-[11px] text-muted-foreground">
          <span className="@md:w-10 @md:text-right">{entry.max_input_tokens ? compactTokens(entry.max_input_tokens) : null}</span>
          <span className="ml-auto @md:w-36 @md:text-right">{hasPrice(entry) ? <EntryPrice entry={entry} /> : null}</span>
        </span>
      </span>
      <span className="w-4 shrink-0">
        {selected ? <Check aria-hidden="true" className="h-4 w-4 text-primary" /> : locked ? <Lock aria-hidden="true" className="h-3.5 w-3.5" /> : null}
      </span>
    </button>
  );
}

function ModelGroups({ entries, value, onSelect, lockedHintId }: {
  entries: AvailableModelInfo[];
  value: string | null;
  onSelect: (id: string) => void;
  lockedHintId?: string;
}) {
  const t = useTranslations("modelPicker");
  return groupEntries(entries).map(([key, group]) => {
    const name = key || t("other");
    const label = group.some((entry) => isSubscription(entry) && hasPrice(entry)) ? `${name} · ${t("listPrices")}` : name;
    return (
      <div key={key} role="group" aria-label={label}>
        <div aria-hidden="true" className="break-all px-3 pb-1 pt-3 text-[11px] font-medium text-muted-foreground">{label}</div>
        {group.map((entry) => (
          <ModelOption key={entry.id} entry={entry} selected={entry.id === value} onSelect={() => onSelect(entry.id)} lockedHintId={lockedHintId} />
        ))}
      </div>
    );
  });
}

/** What the closed picker shows of the chosen model. */
function SelectedModel({ entry }: { entry: AvailableModelInfo }) {
  const t = useTranslations("modelPrice");
  const [prefix, ownId] = splitId(entry);
  const details = [prefix, entry.max_input_tokens ? compactTokens(entry.max_input_tokens) : null].filter(Boolean).join(" · ");
  return (
    <>
      <ModelLogo name={entry.name || entry.id} className="h-5 w-5 shrink-0" />
      <span className="min-w-0 flex-1 leading-tight">
        <span className="block break-all font-mono text-xs font-medium">{ownId}</span>
        <span className="mt-1 flex flex-wrap items-baseline gap-x-2 text-[11px] text-muted-foreground empty:hidden">
          {details ? <span className="break-all">{details}</span> : null}
          {hasPrice(entry) ? (
            <span>{isSubscription(entry) ? <span aria-hidden="true">{t("listPrice")} </span> : null}<EntryPrice entry={entry} compact /></span>
          ) : null}
        </span>
      </span>
    </>
  );
}

const NO_MODELS: DefaultModel[] = [];

export function ModelPicker({ value, entries, onChange, disabled, defaultLabel, defaultModels = NO_MODELS, forAllUsers = false, labelId, descriptionId }: ModelPickerProps) {
  const tModels = useTranslations("commandResult.models");
  const t = useTranslations("modelPicker");
  const lockedForUser = useModelLock();
  const lockedId = useId();
  const triggerId = useId();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const rootRef = useRef<HTMLDivElement | null>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const returnFocusRef = useRef(false);
  const filterInputRef = useRef<HTMLInputElement | null>(null);

  function closePicker(): void {
    setOpen(false);
    setQuery("");
  }

  useEffect(() => {
    if (!open) {
      return;
    }

    function handlePointerDown(event: MouseEvent): void {
      if (!rootRef.current?.contains(event.target as Node)) {
        closePicker();
      }
    }

    document.addEventListener("mousedown", handlePointerDown);
    return () => {
      document.removeEventListener("mousedown", handlePointerDown);
    };
  }, [open]);

  useEffect(() => {
    if (open || !query) {
      return;
    }

    let cancelled = false;
    queueMicrotask(() => {
      if (!cancelled) {
        setQuery("");
      }
    });

    return () => {
      cancelled = true;
    };
  }, [open, query]);

  useEffect(() => {
    if (!open) {
      return;
    }

    filterInputRef.current?.focus();
    filterInputRef.current?.select();
  }, [open]);

  const normalizedValue = value?.trim() || null;
  const selected = normalizedValue ? entries.find((entry) => entry.id === normalizedValue) ?? null : null;
  const triggerLabel = selected?.id ?? defaultLabel;
  const filteredEntries = useMemo(() => {
    const words = query.toLowerCase().split(/\s+/).filter(Boolean);
    return entries.filter((entry) => matches(entry, words));
  }, [entries, query]);
  const isLocked = (entry: AvailableModelInfo) => !forAllUsers && lockedForUser(entry.id);
  const usableEntries = filteredEntries.filter((entry) => !isLocked(entry));
  const lockedEntries = filteredEntries.filter(isLocked);

  function closeAndReturnFocus(): void {
    returnFocusRef.current = true;
    closePicker();
  }

  function select(model: string | null): void {
    onChange(model);
    closeAndReturnFocus();
  }

  // Closing removes the focused element, which drops the focus to the page. The trigger can't take it while a choice
  // is being saved and the picker is disabled, so this waits for that, unless the user has moved on by then.
  useEffect(() => {
    if (open || disabled || !returnFocusRef.current) return;
    returnFocusRef.current = false;
    if (document.activeElement === null || document.activeElement === document.body) triggerRef.current?.focus();
  }, [disabled, open]);

  // Forms wrap the picker in a <label>, where a click on plain text would press the trigger and close the list.
  function keepOpen(event: ReactMouseEvent<HTMLElement>): void {
    if (!(event.target as Element).closest("a")) event.preventDefault();
  }

  return (
    <div ref={rootRef} className="relative">
      <button
        ref={triggerRef}
        id={triggerId}
        type="button"
        // Its own text belongs to the name, as it does within a <label>.
        aria-labelledby={labelId ? `${labelId} ${triggerId}` : undefined}
        aria-describedby={descriptionId}
        onClick={() => {
          if (open) {
            closePicker();
            return;
          }
          setOpen(true);
        }}
        disabled={disabled}
        title={triggerLabel}
        className={cn(
          "flex w-full items-center justify-between gap-3 rounded-xl border border-border bg-background px-3 py-2.5 text-left outline-none transition-colors",
          "focus:border-ring focus:ring-2 focus:ring-ring/30 disabled:cursor-not-allowed disabled:opacity-60",
          open && "border-ring ring-2 ring-ring/30",
        )}
        aria-haspopup="listbox"
        aria-expanded={open}
      >
        <span className="flex min-w-0 flex-1 items-center gap-3">
          {selected ? <SelectedModel entry={selected} /> : <DefaultChoice label={defaultLabel} models={defaultModels} entries={entries} logoClassName="h-5 w-5" />}
        </span>
        <span className="flex shrink-0 items-center gap-1.5 text-muted-foreground">
          {selected && isLocked(selected) ? (
            <>
              <Lock aria-hidden="true" className="h-3.5 w-3.5" />
              <span className="sr-only">{t("subscriptionTitle")}</span>
            </>
          ) : null}
          <ChevronDown className={cn("h-4 w-4 transition-transform", open && "rotate-180")} />
        </span>
      </button>

      {open && (
        <div className="absolute z-30 mt-2 w-full overflow-hidden rounded-2xl border border-border bg-background shadow-xl">
          <div className="flex items-center gap-2.5 border-b border-border/70 px-5">
            <Search aria-hidden="true" className="h-4 w-4 shrink-0 text-muted-foreground" />
            <input
              ref={filterInputRef}
              type="text"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Escape") {
                  event.preventDefault();
                  closeAndReturnFocus();
                }
              }}
              placeholder={tModels("filterPlaceholder")}
              className="w-full bg-transparent py-3 text-sm outline-none"
            />
          </div>
          <div className="@container max-h-96 overflow-y-auto p-2">
            <div role="listbox">
              <button
                type="button"
                role="option"
                aria-selected={!selected}
                onClick={() => select(null)}
                className={cn(
                  "flex w-full items-center gap-3 rounded-lg px-3 py-2 text-left transition-colors",
                  !selected ? "bg-accent text-accent-foreground" : "hover:bg-accent/50",
                )}
              >
                <DefaultChoice label={defaultLabel} models={defaultModels} entries={entries} logoClassName="h-4 w-4" />
                {!selected && <Check aria-hidden="true" className="h-4 w-4 shrink-0 text-primary" />}
              </button>

              {entries.length === 0 ? (
                <div className="px-3 py-2 text-sm text-muted-foreground">{tModels("noneAvailable")}</div>
              ) : filteredEntries.length === 0 ? (
                <div className="px-3 py-2 text-sm text-muted-foreground">{tModels("noMatches")}</div>
              ) : (
                <ModelGroups entries={usableEntries} value={normalizedValue} onSelect={select} />
              )}
            </div>
            {lockedEntries.length > 0 ? (
              <>
                <div className="mt-2 space-y-1.5 rounded-xl bg-info/10 px-3 py-2.5 text-xs" onClick={keepOpen}>
                  <div id={`${lockedId}-title`} className="flex items-start gap-1.5 font-medium text-info">
                    <User aria-hidden="true" className="mt-px h-3.5 w-3.5 shrink-0" />
                    {t("subscriptionTitle")}
                  </div>
                  <p id={`${lockedId}-hint`} className="text-muted-foreground">{t("subscriptionHint")}</p>
                  <Link
                    href="/settings/account#chatgpt"
                    onClick={closePicker}
                    className="inline-flex items-center gap-1 font-medium text-primary underline underline-offset-4"
                  >
                    {t("connect")}
                    <ArrowRight aria-hidden="true" className="h-3.5 w-3.5" />
                  </Link>
                </div>
                <div role="listbox" aria-labelledby={`${lockedId}-title`}>
                  <ModelGroups entries={lockedEntries} value={normalizedValue} onSelect={select} lockedHintId={`${lockedId}-hint`} />
                </div>
              </>
            ) : null}
          </div>
          {filteredEntries.some(hasPrice) ? (
            <p className="border-t border-border/70 px-5 py-2 text-[11px] text-muted-foreground" onClick={keepOpen}>
              <PriceLegend hasEstimates={filteredEntries.some((entry) => Boolean(entry.estimated_price))} />
            </p>
          ) : null}
        </div>
      )}
    </div>
  );
}
