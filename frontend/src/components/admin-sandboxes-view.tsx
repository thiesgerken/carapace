"use client";

import { ArrowDown, ArrowUp, Check, Copy, Loader2 } from "lucide-react";
import { useLocale, useTranslations } from "next-intl";
import { useEffect, useState } from "react";

import { listAdminSandboxes } from "@/lib/api";
import { formatAbsoluteTime, formatRelativeTime } from "@/lib/format-time";
import { normalizeServer } from "@/lib/server-url";
import type { AdminSandbox } from "@/lib/types";
import { cn, formatBytes } from "@/lib/utils";

/** The server samples CPU and memory every 10 s, so polling faster shows nothing new. */
const POLL_INTERVAL_MS = 10_000;

const STATUS_DOT: Record<AdminSandbox["status"], string> = {
  running: "bg-success",
  starting: "bg-warning",
  stopped: "bg-muted-foreground",
  scaled_down: "bg-muted-foreground/50",
};

const KIND_BADGE: Record<AdminSandbox["kind"], string> = {
  assigned: "bg-primary/10 text-primary",
  hot: "bg-warning/10 text-warning",
  warm: "bg-info/10 text-info",
  scaled_down: "bg-muted text-muted-foreground",
};

/** The order the server lists sandboxes in, so sorting by kind matches the unsorted list. */
const KIND_ORDER: Record<AdminSandbox["kind"], number> = { assigned: 0, hot: 1, warm: 2, scaled_down: 3 };

/** Lifecycle order rather than the labels' alphabetical one, which differs per language. */
const STATUS_ORDER: Record<AdminSandbox["status"], number> = { running: 0, starting: 1, stopped: 2, scaled_down: 3 };

const SORT_KEYS = {
  kind: (sandbox) => KIND_ORDER[sandbox.kind],
  user: (sandbox) => sandbox.user,
  // Pool members have no session; their cell shows only the resource name.
  session: (sandbox, untitled) => (sandbox.session_id ? sandbox.session_title || untitled : null),
  state: (sandbox) => STATUS_ORDER[sandbox.status],
  // Negated, so ascending means youngest first, like the shown age.
  age: (sandbox) => (sandbox.created_at ? -Date.parse(sandbox.created_at) : null),
  image: (sandbox) => sandbox.image,
  cpu: (sandbox) => sandbox.cpu_percent,
  memory: (sandbox) => sandbox.memory_bytes,
  disk: (sandbox) => sandbox.disk_bytes,
} satisfies Record<string, (sandbox: AdminSandbox, untitled: string) => string | number | null>;

export type SortColumn = keyof typeof SORT_KEYS;
export type SandboxSort = { column: SortColumn; direction: "asc" | "desc" };

const COLUMNS: (SortColumn | "prefetch")[] = ["kind", "user", "session", "state", "age", "image", "prefetch", "cpu", "memory", "disk"];

/** Sorted by *sort*, sandboxes without a value last in both directions; ties keep the server's order. *untitled* is
 * the label an untitled session shows. */
export function sortSandboxes(sandboxes: AdminSandbox[], sort: SandboxSort, untitled: string): AdminSandbox[] {
  const key = SORT_KEYS[sort.column];
  const sign = sort.direction === "asc" ? 1 : -1;
  return sandboxes.toSorted((a, b) => {
    const left = key(a, untitled);
    const right = key(b, untitled);
    if (left === right) return 0;
    if (left === null) return 1;
    if (right === null) return -1;
    return sign * (typeof left === "number" && typeof right === "number" ? left - right : String(left).localeCompare(String(right)));
  });
}

/** Long enough to tell two images apart, short enough for the column; the full reference is in the tooltip. */
const IMAGE_LABEL_LENGTH = 12;

/** The image's tag (or digest), which is what tells two images apart; the repository is the same for all. */
export function imageLabel(image: string): string {
  const at = image.indexOf("@");
  if (at >= 0) return image.slice(at + 1).replace(/^sha256:/, "").slice(0, IMAGE_LABEL_LENGTH);
  const tag = image.slice(image.lastIndexOf("/") + 1);
  const colon = tag.lastIndexOf(":");
  return (colon >= 0 ? tag.slice(colon + 1) : tag).slice(0, IMAGE_LABEL_LENGTH);
}

export function AdminSandboxesView({ server }: { server: string }) {
  const [sandboxes, setSandboxes] = useState<AdminSandbox[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    const normalizedServer = normalizeServer(server);
    if (!normalizedServer) return;
    let cancelled = false;
    const load = () => {
      if (document.hidden) return;
      listAdminSandboxes(normalizedServer)
        .then((list) => {
          if (cancelled) return;
          setSandboxes(list);
          setFailed(false);
          setNow(Date.now());
        })
        .catch((error: unknown) => {
          if (cancelled) return;
          console.error("Failed to load sandboxes", error);
          setFailed(true);
        });
    };
    load();
    const timer = setInterval(load, POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [server]);

  return <AdminSandboxesTable sandboxes={sandboxes} failed={failed} now={now} />;
}

export function AdminSandboxesTable({
  sandboxes,
  failed,
  now,
}: {
  sandboxes: AdminSandbox[] | null;
  failed: boolean;
  now: number;
}) {
  const t = useTranslations("admin.sandboxes");
  const locale = useLocale();
  // Unset until a header is clicked: the server's order stays.
  const [sort, setSort] = useState<SandboxSort | null>(null);
  const rows = sandboxes && sort ? sortSandboxes(sandboxes, sort, t("untitled")) : sandboxes;

  function toggleSort(column: SortColumn): void {
    setSort((current) =>
      current?.column === column && current.direction === "asc" ? { column, direction: "desc" } : { column, direction: "asc" },
    );
  }

  return (
    <div className="min-h-0 flex-1 overflow-y-auto px-4 py-5 sm:px-6">
      <div className="mx-auto max-w-6xl space-y-4">
        <p className="text-sm text-muted-foreground">{t("description")}</p>
        {failed ? <p className="text-sm text-destructive">{t("error")}</p> : null}

        {rows === null ? (
          <p className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" />
            {t("loading")}
          </p>
        ) : rows.length === 0 ? (
          <p className="text-sm text-muted-foreground">{t("empty")}</p>
        ) : (
          <div className="overflow-x-auto rounded-2xl bg-surface">
            <table className="w-full min-w-[60rem] text-left text-sm">
              <thead className="text-xs text-muted-foreground">
                <tr className="border-b border-border/70">
                  {COLUMNS.map((column) => {
                    const direction = sort?.column === column ? sort.direction : null;
                    return (
                      <th
                        key={column}
                        scope="col"
                        aria-sort={direction === "asc" ? "ascending" : direction === "desc" ? "descending" : undefined}
                        className="whitespace-nowrap px-2.5 py-2.5 font-medium first:pl-4 last:pr-4"
                      >
                        {column === "prefetch" ? (
                          t(column)
                        ) : (
                          <button
                            type="button"
                            onClick={() => toggleSort(column)}
                            className={cn(
                              "inline-flex items-center gap-1 rounded transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                              direction && "text-foreground",
                            )}
                          >
                            {t(column)}
                            {direction === "asc" ? <ArrowUp className="h-3 w-3" /> : direction === "desc" ? <ArrowDown className="h-3 w-3" /> : null}
                          </button>
                        )}
                      </th>
                    );
                  })}
                </tr>
              </thead>
              <tbody>
                {rows.map((sandbox) => (
                  <tr key={sandbox.sandbox_id} className="border-b border-border/40 last:border-0">
                    <td className="px-2.5 py-2.5 pl-4">
                      <span className={cn("whitespace-nowrap rounded-md px-2 py-0.5 text-xs font-medium", KIND_BADGE[sandbox.kind])}>
                        {t(`kinds.${sandbox.kind}`)}
                      </span>
                    </td>
                    <td className="px-2.5 py-2.5">{sandbox.user ?? <Dash />}</td>
                    <td className="max-w-64 px-2.5 py-2.5">
                      {/* No link: session pages are their owner's only, admins included. */}
                      {sandbox.session_id ? (
                        <span title={sandbox.session_id} className="block truncate">
                          {sandbox.session_title || t("untitled")}
                        </span>
                      ) : null}
                      <ResourceName name={sandbox.name} />
                    </td>
                    <td className="px-2.5 py-2.5">
                      <span className="inline-flex items-center gap-2 whitespace-nowrap">
                        <span className={cn("h-2 w-2 rounded-full", STATUS_DOT[sandbox.status])} aria-hidden />
                        {t(`statuses.${sandbox.status}`)}
                      </span>
                    </td>
                    <td className="whitespace-nowrap px-2.5 py-2.5 text-muted-foreground">
                      {sandbox.created_at ? (
                        <span title={formatAbsoluteTime(sandbox.created_at, locale)}>
                          {formatRelativeTime(sandbox.created_at, locale, now, t("justNow"))}
                        </span>
                      ) : (
                        <Dash />
                      )}
                    </td>
                    <td className="whitespace-nowrap px-2.5 py-2.5">
                      {sandbox.image ? (
                        <span className="inline-flex items-center gap-2" title={sandbox.image}>
                          <span className="font-mono text-xs">{imageLabel(sandbox.image)}</span>
                          {sandbox.stale ? (
                            <span className="rounded-md bg-warning/10 px-1.5 py-0.5 text-xs font-medium text-warning" title={t(sandbox.status === "scaled_down" ? "staleScaledDownHint" : "staleHint")}>
                              {t("stale")}
                            </span>
                          ) : null}
                        </span>
                      ) : (
                        <Dash />
                      )}
                    </td>
                    <td className="whitespace-nowrap px-2.5 py-2.5 tabular-nums">
                      {sandbox.prefetch_total !== null ? (
                        <span title={t("prefetchHint")}>
                          {t("prefetchSkills", { done: sandbox.prefetch_done ?? 0, total: sandbox.prefetch_total })}
                        </span>
                      ) : (
                        <Dash />
                      )}
                    </td>
                    <td className="whitespace-nowrap px-2.5 py-2.5 tabular-nums">
                      {sandbox.cpu_percent !== null ? (
                        <span title={sandbox.cpu_cores !== null ? `${sandbox.cpu_cores} CPU` : undefined}>
                          {sandbox.cpu_percent.toFixed(sandbox.cpu_percent < 10 ? 1 : 0)} %
                        </span>
                      ) : (
                        <Dash title={t("notSampled")} />
                      )}
                    </td>
                    <td className="whitespace-nowrap px-2.5 py-2.5 tabular-nums">
                      {sandbox.memory_bytes !== null ? (
                        <Usage bytes={sandbox.memory_bytes} limit={sandbox.memory_limit_bytes} />
                      ) : (
                        <Dash title={t("notSampled")} />
                      )}
                    </td>
                    <td className="whitespace-nowrap px-2.5 py-2.5 pr-4 tabular-nums">
                      {sandbox.disk_bytes === null ? (
                        <Dash title={t("notSampled")} />
                      ) : (
                        <span
                          className={sandbox.disk_measured_at ? "text-muted-foreground" : undefined}
                          title={
                            sandbox.disk_measured_at
                              ? t("diskMeasured", { age: formatRelativeTime(sandbox.disk_measured_at, locale, now, t("justNow")) })
                              : undefined
                          }
                        >
                          <Usage bytes={sandbox.disk_bytes} limit={sandbox.disk_limit_bytes} />
                        </span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}

/** The runtime's name for the sandbox (StatefulSet, container), the handle for kubectl or docker; one click copies it. */
function ResourceName({ name }: { name: string }) {
  const t = useTranslations("admin.sandboxes");
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!copied) return;
    const timer = window.setTimeout(() => setCopied(false), 2000);
    return () => window.clearTimeout(timer);
  }, [copied]);

  async function copy(): Promise<void> {
    try {
      await navigator.clipboard.writeText(name);
      setCopied(true);
    } catch {
      // Clipboard denied (insecure origin, or the user said no): the name is still there to select.
    }
  }

  const label = copied ? t("copied") : t("copyName", { name });
  return (
    <button
      type="button"
      onClick={() => void copy()}
      title={label}
      aria-label={label}
      className="group flex max-w-full items-center gap-1.5 rounded font-mono text-xs text-muted-foreground transition-colors hover:text-foreground"
    >
      <span className="truncate">{name}</span>
      {copied ? (
        <Check className="h-3 w-3 shrink-0" />
      ) : (
        <Copy className="h-3 w-3 shrink-0 opacity-60 group-hover:opacity-100" />
      )}
    </button>
  );
}

/** Usage against its limit, `312 MB / 1 GB`, the limit muted; without a limit just the usage. */
function Usage({ bytes, limit }: { bytes: number; limit: number | null }) {
  return (
    <>
      {formatBytes(bytes)}
      {limit !== null ? <span className="text-muted-foreground"> / {formatBytes(limit)}</span> : null}
    </>
  );
}

function Dash({ title }: { title?: string }) {
  return (
    <span className="text-muted-foreground" title={title}>
      –
    </span>
  );
}
