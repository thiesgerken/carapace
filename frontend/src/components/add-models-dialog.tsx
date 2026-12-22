"use client";

import { Loader2, Search, X } from "lucide-react";
import { useTranslations } from "next-intl";
import { memo, useCallback, useDeferredValue, useEffect, useMemo, useRef, useState } from "react";

import { ModelLogo } from "@/components/brand-logos";
import { ModelPrice } from "@/components/model-price";
import { compactTokens } from "@/components/model-row";
import { matchesQuery, mayChat, type OfferedModel } from "@/lib/model-catalog";
import { cn } from "@/lib/utils";

const COLUMNS = "md:grid md:grid-cols-[minmax(0,1fr)_6rem_4.5rem_4.5rem_4.5rem_8.5rem] md:items-center md:gap-3";

const NO_MODELS: OfferedModel[] = [];

const FACTS = ["vision", "thinking"] as const;

// Memoized: a proxy can offer hundreds of models, and a click changes only one row.
const CatalogRow = memo(function CatalogRow({ model, subscription, picked, added, onToggle }: {
  model: OfferedModel;
  subscription: boolean;
  picked: boolean;
  added: boolean;
  onToggle: (name: string) => void;
}) {
  const t = useTranslations("addModels");
  const facts = [
    { key: "kind", value: model.kind && t(`kinds.${model.kind}`) },
    { key: "context", value: model.context_window && compactTokens(model.context_window) },
    ...FACTS.map((key) => ({ key, value: model[key] === null ? null : t(model[key] ? "yes" : "no") })),
  ];
  const priceLabel = t(subscription ? "columns.listPrice" : "columns.price");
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
            <span className="min-w-0 font-mono text-[13px] max-md:break-all md:truncate" title={model.name}>{model.name}</span>
            {model.tools === false && mayChat(model) ? <span className="shrink-0 text-xs text-warning">{t("noTools")}</span> : null}
          </span>
          <span className="mt-1 flex flex-wrap gap-x-3 text-xs md:contents md:text-sm">
            {facts.map(({ key, value }) => (
              <span key={key} className={cn("whitespace-nowrap", value === null && "text-muted-foreground")}>
                <span className="text-muted-foreground md:sr-only">{t(`columns.${key}`)}{" "}</span>
                {value ?? t("unknown")}
              </span>
            ))}
            {/* On a phone in a line of its own, so that the prices of all models line up there too. */}
            <span className={cn("max-md:basis-full md:justify-self-end", model.price === null && "text-muted-foreground")}>
              {model.price ?? model.estimated_price ? (
                <>
                  <span aria-hidden="true" className="mr-1.5 text-muted-foreground md:hidden">{priceLabel}</span>
                  <ModelPrice reported={model.price} estimated={model.estimated_price} subscription={subscription} />
                </>
              ) : <><span className="text-muted-foreground md:sr-only">{priceLabel}{" "}</span>{t("unknown")}</>}
            </span>
          </span>
        </span>
      </label>
    </li>
  );
});

export function AddModelsDialog({ connectionName, subscription, catalog, loadError, addedNames, onAdd, onClose }: {
  connectionName: string;
  /** Users pay the provider with a subscription of their own, so a price is only what the tokens would cost without. */
  subscription: boolean;
  /** Null while it loads, or if it could not be loaded. */
  catalog: OfferedModel[] | null;
  loadError: string | null;
  /** Provider's names of the models that the connection already has. */
  addedNames: ReadonlySet<string>;
  /** Stores the picked models, given by the provider's names. What it throws is shown, and the dialog stays open. */
  onAdd: (names: string[]) => Promise<void>;
  onClose: () => void;
}) {
  const t = useTranslations("addModels");
  const tPrice = useTranslations("modelPrice");
  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const [query, setQuery] = useState("");
  const [showAll, setShowAll] = useState(false);
  const [picked, setPicked] = useState<ReadonlySet<string>>(new Set());
  const [adding, setAdding] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    dialogRef.current?.showModal();
  }, []);

  // Typing stays responsive while a long list catches up.
  const deferredQuery = useDeferredValue(query);
  const models = catalog ?? NO_MODELS;
  const chatModels = useMemo(() => models.filter(mayChat), [models]);
  const listed = showAll ? models : chatModels;
  const shown = useMemo(() => listed.filter((model) => matchesQuery(model, deferredQuery)), [listed, deferredQuery]);
  const hasEstimates = listed.some((model) => model.estimated_price !== null);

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
      await onAdd(models.filter((model) => picked.has(model.name)).map((model) => model.name));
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
          {models.length > chatModels.length ? (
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
          ) : null}
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto">
          {/* Each row names its values for screen readers, so the visual header is hidden from them. It scrolls with the
              rows (sticky), so that a scrollbar can't shift the columns against it. */}
          <div aria-hidden="true" className="sticky top-0 z-10 hidden border-b border-border bg-surface pb-2 pl-12 pr-5 text-xs text-muted-foreground md:block">
            <div className={COLUMNS}>
              {(["name", "kind", "context", ...FACTS] as const).map((column) => <span key={column}>{t(`columns.${column}`)}</span>)}
              <span className="text-right">{t(subscription ? "columns.listPrice" : "columns.price")}</span>
            </div>
          </div>
          <ul className="px-2 py-1">
            {shown.map((model) => (
              <CatalogRow
                key={model.name}
                model={model}
                subscription={subscription}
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
          <div className="flex flex-wrap items-center justify-end gap-2">
            {hasEstimates ? <p className="mr-auto text-xs text-muted-foreground max-sm:basis-full">{tPrice("estimated")}</p> : null}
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
      </form>
    </dialog>
  );
}
