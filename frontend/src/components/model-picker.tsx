"use client";

import { useEffect, useId, useMemo, useRef, useState, type MouseEvent as ReactMouseEvent } from "react";
import { ArrowRight, Check, ChevronDown, Lock, User } from "lucide-react";
import Link from "next/link";
import { useLocale, useTranslations } from "next-intl";
import { useModelLock } from "@/components/chatgpt-connection";
import { ModelPrice, PriceLegend } from "@/components/model-price";
import type { AvailableModelInfo } from "@/lib/api";
import { SUBSCRIPTION_PROVIDER } from "@/lib/model-catalog";
import { cn } from "@/lib/utils";

function formatContextWindow(value: number, locale: string): string {
  return `${new Intl.NumberFormat(locale).format(value)} ctx`;
}

function formatModelSecondaryLabel(entry: AvailableModelInfo): string | null {
  if (!entry.provider || !entry.name) {
    return null;
  }

  const fallbackId = `${entry.provider}:${entry.name}`;
  return entry.id !== fallbackId ? fallbackId : null;
}

function formatModelContextLabel(entry: AvailableModelInfo, locale: string): string | null {
  return typeof entry.max_input_tokens === "number" ? formatContextWindow(entry.max_input_tokens, locale) : null;
}

function hasPrice(entry: AvailableModelInfo): boolean {
  return Boolean(entry.price ?? entry.estimated_price);
}

function EntryPrice({ entry, compact }: { entry: AvailableModelInfo; compact?: boolean }) {
  const t = useTranslations("modelPrice");
  const subscription = entry.provider === SUBSCRIPTION_PROVIDER;
  return (
    <>
      {subscription ? <span aria-hidden="true">{t("listPrice")} </span> : null}
      <ModelPrice reported={entry.price ?? null} estimated={entry.estimated_price ?? null} subscription={subscription} compact={compact} />
    </>
  );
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

interface ModelPickerProps {
  value: string | null | undefined;
  entries: AvailableModelInfo[];
  onChange: (value: string | null) => void;
  disabled: boolean;
  defaultLabel: string;
  defaultDescription?: string;
  /** The choice applies to every user, so the lack of an own ChatGPT subscription locks nothing. */
  forAllUsers?: boolean;
}

function ModelOption({ entry, selected, onSelect, lockedHintId }: {
  entry: AvailableModelInfo;
  selected: boolean;
  onSelect: () => void;
  /** Set on a locked model: the element that explains why it can't be chosen. */
  lockedHintId?: string;
}) {
  const secondaryLabel = formatModelSecondaryLabel(entry);
  const contextLabel = formatModelContextLabel(entry, useLocale());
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
        "mt-1 block w-full rounded-xl px-3 py-2.5 text-left transition-colors",
        locked && "cursor-not-allowed text-muted-foreground",
        selected ? "bg-accent text-accent-foreground" : !locked && "hover:bg-accent/50",
      )}
    >
      <span className="flex items-start justify-between gap-3">
        <span className="min-w-0 flex-1">
          <span className="block break-all font-mono text-xs font-medium leading-tight">{entry.id}</span>
          {secondaryLabel && (
            <span className="mt-0.5 block break-all text-xs text-muted-foreground">{secondaryLabel}</span>
          )}
        </span>
        {selected && <Check aria-hidden="true" className="h-4 w-4 shrink-0" />}
        {locked && <Lock aria-hidden="true" className="h-4 w-4 shrink-0" />}
      </span>
      {/* Below the icon and not beside it, so that the prices of all options line up. */}
      {contextLabel || hasPrice(entry) ? (
        <span className="mt-0.5 flex flex-wrap items-baseline justify-between gap-x-3 text-[11px] text-muted-foreground">
          <span>{contextLabel}</span>
          {hasPrice(entry) ? <span className="ml-auto"><EntryPrice entry={entry} /></span> : null}
        </span>
      ) : null}
    </button>
  );
}

export function ModelPicker({ value, entries, onChange, disabled, defaultLabel, defaultDescription, forAllUsers = false }: ModelPickerProps) {
  const tModels = useTranslations("commandResult.models");
  const t = useTranslations("modelPicker");
  const lockedForUser = useModelLock();
  const lockedId = useId();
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
  const normalizedQuery = query.trim().toLowerCase();
  const filteredEntries = useMemo(() => {
    if (!normalizedQuery) {
      return entries;
    }

    return entries.filter((entry) => {
      const searchableParts = [entry.id, entry.provider, entry.name]
        .filter((part): part is string => typeof part === "string" && part.length > 0)
        .map((part) => part.toLowerCase());
      return searchableParts.some((part) => part.includes(normalizedQuery));
    });
  }, [entries, normalizedQuery]);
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
        type="button"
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
        {selected ? (
          // The price wraps below the name before it takes any room from it.
          <span className="flex min-w-0 flex-1 flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5 leading-tight">
            <span className="min-w-0 break-all font-mono text-xs">{triggerLabel}</span>
            {hasPrice(selected) ? <span className="text-[11px] text-muted-foreground"><EntryPrice entry={selected} compact /></span> : null}
          </span>
        ) : (
          <span className="min-w-0 break-all text-sm font-medium leading-tight text-muted-foreground">{defaultLabel}</span>
        )}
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
          <div className="border-b border-border/70 p-2">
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
              className="w-full rounded-xl border border-border bg-background px-3 py-2 text-sm outline-none transition-colors focus:border-ring focus:ring-2 focus:ring-ring/30"
            />
          </div>
          <div className="max-h-72 overflow-y-auto p-2">
            <div role="listbox">
              <button
                type="button"
                role="option"
                aria-selected={!selected}
                onClick={() => select(null)}
                className={cn(
                  "flex w-full items-start justify-between gap-3 rounded-xl px-3 py-2.5 text-left transition-colors",
                  !selected ? "bg-accent text-accent-foreground" : "hover:bg-accent/50",
                )}
              >
                <span className="min-w-0 flex-1">
                  <span className="block break-all text-xs font-medium leading-tight">{defaultLabel}</span>
                  {defaultDescription ? (
                    <span className="mt-0.5 block break-all font-mono text-xs text-muted-foreground">{defaultDescription}</span>
                  ) : null}
                </span>
                {!selected && <Check className="h-4 w-4 shrink-0" />}
              </button>

              {entries.length === 0 ? (
                <div className="px-3 py-2 text-sm text-muted-foreground">{tModels("noneAvailable")}</div>
              ) : filteredEntries.length === 0 ? (
                <div className="px-3 py-2 text-sm text-muted-foreground">{tModels("noMatches")}</div>
              ) : (
                usableEntries.map((entry) => (
                  <ModelOption key={entry.id} entry={entry} selected={entry.id === normalizedValue} onSelect={() => select(entry.id)} />
                ))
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
                  {lockedEntries.map((entry) => (
                    <ModelOption
                      key={entry.id}
                      entry={entry}
                      selected={entry.id === normalizedValue}
                      onSelect={() => select(entry.id)}
                      lockedHintId={`${lockedId}-hint`}
                    />
                  ))}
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
