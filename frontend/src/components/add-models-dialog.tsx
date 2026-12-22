"use client";

import { Loader2, Search, X } from "lucide-react";
import { useLocale, useTranslations } from "next-intl";
import { memo, useCallback, useDeferredValue, useEffect, useMemo, useRef, useState } from "react";

import { ModelLogo } from "@/components/brand-logos";
import { numericLimit } from "@/components/platform-form";
import { formatTokens } from "@/lib/memory";
import { matchesQuery, mayChat, pickModel, type CatalogModel, type PickedModel } from "@/lib/model-catalog";
import { cn } from "@/lib/utils";

/** Many providers report 1M tokens, which gets slow and expensive long before it is full. */
const DEFAULT_CONTEXT_LIMIT = "200000";

const COLUMNS = "sm:grid sm:grid-cols-[minmax(0,1fr)_6rem_4.5rem_4.5rem_4.5rem_4.5rem] sm:items-center sm:gap-3";

const NO_MODELS: CatalogModel[] = [];

const FACTS = ["vision", "tools", "thinking"] as const;

// Memoized: a proxy can offer hundreds of models, and a click changes only one row.
const CatalogRow = memo(function CatalogRow({ model, picked, added, onToggle }: {
  model: CatalogModel;
  picked: boolean;
  added: boolean;
  onToggle: (name: string) => void;
}) {
  const t = useTranslations("addModels");
  const locale = useLocale();
  const facts = [
    { key: "kind", value: model.kind && t(`kinds.${model.kind}`) },
    { key: "context", value: model.context_window && formatTokens(model.context_window, locale) },
    ...FACTS.map((key) => ({ key, value: model[key] === null ? null : t(model[key] ? "yes" : "no") })),
  ];
  return (
    <li className="[contain-intrinsic-size:auto_2.75rem] [content-visibility:auto]">
      <label
        className={cn(
          "flex items-start gap-3 rounded-lg px-3 py-2.5 text-sm has-focus-visible:ring-2 has-focus-visible:ring-ring has-focus-visible:ring-inset",
          added ? "text-muted-foreground" : "cursor-pointer hover:bg-muted",
        )}
      >
        <input
          type="checkbox"
          checked={picked || added}
          disabled={added}
          onChange={() => onToggle(model.name)}
          className="mt-0.5 h-4 w-4 shrink-0 accent-primary outline-none"
        />
        <span className={cn("min-w-0 flex-1", COLUMNS)}>
          <span className="flex min-w-0 items-center gap-2">
            <ModelLogo name={model.name} className={cn("h-4 w-4 shrink-0", added && "opacity-50")} />
            <span className="min-w-0 font-mono text-[13px] max-sm:break-all sm:truncate" title={model.name}>{model.name}</span>
            {added ? <span className="shrink-0 text-xs text-muted-foreground">{t("alreadyAdded")}</span> : null}
          </span>
          <span className="mt-1 flex flex-wrap gap-x-3 text-xs sm:contents sm:text-sm">
            {facts.map(({ key, value }) => (
              <span key={key} className={cn(value === null && "text-muted-foreground")}>
                <span className="text-muted-foreground sm:sr-only">{t(`columns.${key}`)}{" "}</span>
                {value ?? t("unknown")}
              </span>
            ))}
          </span>
        </span>
      </label>
    </li>
  );
});

export function AddModelsDialog({ connectionName, catalog, loadError, addedNames, onAdd, onClose }: {
  connectionName: string;
  /** Null while it loads, or if it could not be loaded. */
  catalog: CatalogModel[] | null;
  loadError: string | null;
  /** Provider's names of the models that the connection already has. */
  addedNames: ReadonlySet<string>;
  /** Stores the picked models. What it throws is shown, and the dialog stays open. */
  onAdd: (models: PickedModel[]) => Promise<void>;
  onClose: () => void;
}) {
  const t = useTranslations("addModels");
  const tFields = useTranslations("platformSettings");
  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const [query, setQuery] = useState("");
  const [showAll, setShowAll] = useState(false);
  const [picked, setPicked] = useState<ReadonlySet<string>>(new Set());
  const [contextLimit, setContextLimit] = useState(DEFAULT_CONTEXT_LIMIT);
  const [adding, setAdding] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    dialogRef.current?.showModal();
  }, []);

  // Typing stays responsive while a long list catches up.
  const deferredQuery = useDeferredValue(query);
  const models = catalog ?? NO_MODELS;
  const chatModels = useMemo(() => models.filter(mayChat), [models]);
  const shown = useMemo(
    () => (showAll ? models : chatModels).filter((model) => matchesQuery(model, deferredQuery)),
    [models, chatModels, deferredQuery, showAll],
  );

  const toggle = useCallback((name: string) => {
    setPicked((current) => {
      const next = new Set(current);
      if (!next.delete(name)) next.add(name);
      return next;
    });
  }, []);

  async function add(): Promise<void> {
    setAdding(true);
    setError(null);
    try {
      const limit = numericLimit(contextLimit, t("contextLimit"), tFields);
      await onAdd(models.filter((model) => picked.has(model.name)).map((model) => pickModel(model, limit)));
      dialogRef.current?.close();
    } catch (addError) {
      setError(addError instanceof Error ? addError.message : String(addError));
      setAdding(false);
    }
  }

  return (
    <dialog
      ref={dialogRef}
      onClose={onClose}
      aria-labelledby="add-models-title"
      className="m-auto h-[min(48rem,calc(100dvh-2rem))] max-h-none w-[min(52rem,calc(100vw-1rem))] max-w-none overflow-hidden rounded-2xl border border-border bg-surface p-0 text-foreground shadow-xl backdrop:bg-black/40"
    >
      <form
        className="flex h-full flex-col"
        onSubmit={(event) => {
          event.preventDefault();
          void add();
        }}
      >
        <div className="flex items-start justify-between gap-3 px-5 pt-5">
          <div className="min-w-0">
            <h2 id="add-models-title" className="text-lg font-semibold tracking-tight">{t("title")}</h2>
            <p className="truncate text-sm text-muted-foreground">
              {catalog ? t("offered", { connection: connectionName, count: catalog.length }) : connectionName}
            </p>
          </div>
          <button
            type="button"
            onClick={() => dialogRef.current?.close()}
            aria-label={t("close")}
            className="rounded-md p-2 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="flex flex-col gap-2 px-5 py-3 sm:flex-row sm:items-center">
          <div className="relative min-w-0 flex-1">
            <Search aria-hidden="true" className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
            <input
              type="search"
              value={query}
              autoFocus
              onChange={(event) => setQuery(event.target.value)}
              // Enter would submit the form, and with it whatever is picked so far.
              onKeyDown={(event) => {
                if (event.key === "Enter") event.preventDefault();
              }}
              aria-label={t("search")}
              placeholder={t("search")}
              className="w-full rounded-lg bg-inset py-2 pl-9 pr-3 text-sm outline-none placeholder:text-muted-foreground/50 focus-visible:ring-2 focus-visible:ring-ring"
            />
          </div>
          <div role="group" aria-label={t("filter")} className="flex shrink-0 gap-1">
            {[false, true].map((all) => (
              <button
                key={String(all)}
                type="button"
                aria-pressed={showAll === all}
                onClick={() => setShowAll(all)}
                className={cn(
                  "rounded-lg px-3 py-2 text-sm transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                  showAll === all ? "bg-muted font-medium" : "text-muted-foreground hover:text-foreground",
                )}
              >
                {all ? t("all", { count: models.length }) : t("chatAndUnknown", { count: chatModels.length })}
              </button>
            ))}
          </div>
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto">
          {/* Each row names its values for screen readers, so the visual header is hidden from them. It scrolls with the
              rows (sticky), so that a scrollbar can't shift the columns against it. */}
          <div aria-hidden="true" className="sticky top-0 z-10 hidden border-b border-border bg-surface pb-2 pl-12 pr-5 text-xs text-muted-foreground sm:block">
            <div className={COLUMNS}>
              {(["name", "kind", "context", ...FACTS] as const).map((column) => <span key={column}>{t(`columns.${column}`)}</span>)}
            </div>
          </div>
          <ul className="px-2 py-1">
            {shown.map((model) => (
              <CatalogRow
                key={model.name}
                model={model}
                picked={picked.has(model.name)}
                added={addedNames.has(model.name)}
                onToggle={toggle}
              />
            ))}
            {catalog && shown.length === 0 ? <li className="px-3 py-6 text-center text-sm text-muted-foreground">{t("noMatches")}</li> : null}
          </ul>
          {loadError ? <p role="alert" className="px-5 py-6 text-center text-sm text-destructive">{loadError}</p> : null}
          {!catalog && !loadError ? (
            <p role="status" className="flex items-center justify-center gap-2 py-6 text-sm text-muted-foreground"><Loader2 className="h-4 w-4 animate-spin" />{t("loading")}</p>
          ) : null}
        </div>

        <div className="border-t border-border px-5 py-3">
          {error ? <p role="alert" className="mb-2 text-sm text-destructive">{error}</p> : null}
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="text-sm">
              <label className="flex items-center gap-2">
                {t("contextLimit")}
                <input
                  inputMode="numeric"
                  value={contextLimit}
                  onChange={(event) => setContextLimit(event.target.value)}
                  aria-describedby="add-models-limit-hint"
                  className="w-24 rounded-lg bg-inset px-2.5 py-1.5 font-mono text-[13px] outline-none focus-visible:ring-2 focus-visible:ring-ring"
                />
                {t("tokens")}
              </label>
              <p id="add-models-limit-hint" className="mt-1 text-xs text-muted-foreground">{t("contextLimitHint")}</p>
            </div>
            <div className="ml-auto flex gap-2">
              <button
                type="button"
                onClick={() => dialogRef.current?.close()}
                className="rounded-lg bg-muted px-4 py-2 text-sm font-medium transition-colors hover:bg-muted/70"
              >
                {t("cancel")}
              </button>
              <button
                type="submit"
                disabled={adding || picked.size === 0}
                className="inline-flex items-center gap-2 rounded-lg bg-primary px-4 py-2 text-sm font-medium text-primary-foreground transition-colors hover:bg-primary/90 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {adding ? <Loader2 className="h-4 w-4 animate-spin" /> : null}
                {t("add", { count: picked.size })}
              </button>
            </div>
          </div>
        </div>
      </form>
    </dialog>
  );
}
