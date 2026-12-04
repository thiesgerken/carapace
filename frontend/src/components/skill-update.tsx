"use client";

import { ArrowUpCircle, CircleAlert, CircleCheck, CircleDashed, Loader2 } from "lucide-react";
import { type ReactNode } from "react";
import { useLocale, useTranslations } from "next-intl";

import type { KnowledgeSkillUpdate } from "@/lib/api";

function formatDate(iso: string | null, locale: string): string {
  return iso ? new Intl.DateTimeFormat(locale, { dateStyle: "medium" }).format(Date.parse(iso)) : "";
}

/** What a lock pins. A tarball or file input has no rev, only the time it was locked. */
export function Rev({ rev, at }: { rev: string | null; at: string | null }) {
  const locale = useLocale();
  return (
    <span className="whitespace-nowrap">
      {rev ? <code className="mr-1.5 font-mono" title={rev}>{rev.slice(0, 7)}</code> : null}
      {at ? <span>{formatDate(at, locale)}</span> : null}
    </span>
  );
}

/**
 * The last update check's verdict on a skill, with the Update button when one is available. While the skill builds, an
 * applied update is not done yet: that shows instead of a verdict with nothing to do.
 */
export function UpdateVerdict({
  update,
  applying,
  building = false,
  disabled = false,
  onApply,
}: {
  update: KnowledgeSkillUpdate | null;
  applying: boolean;
  building?: boolean;
  /** Another update, or an update check, is in flight. */
  disabled?: boolean;
  onApply: () => void;
}) {
  const t = useTranslations("skills.list.update");
  const states: Record<string, { icon: ReactNode; cls: string; label: string }> = {
    unchecked: { icon: <CircleDashed className="h-3.5 w-3.5" />, cls: "text-muted-foreground", label: t("unchecked") },
    current: { icon: <CircleCheck className="h-3.5 w-3.5" />, cls: "text-muted-foreground", label: t("current") },
    available: { icon: <ArrowUpCircle className="h-3.5 w-3.5" />, cls: "text-primary", label: t("available") },
    outdated: { icon: <CircleAlert className="h-3.5 w-3.5" />, cls: "text-warning", label: t("outdated") },
    failed: { icon: <CircleAlert className="h-3.5 w-3.5" />, cls: "text-destructive", label: t("failed") },
    building: { icon: <Loader2 className="h-3.5 w-3.5 animate-spin" />, cls: "text-muted-foreground", label: t("building") },
  };
  const style = states[building && update?.state !== "available" ? "building" : (update?.state ?? "unchecked")];
  // Wraps as needed, so it fits a narrow table cell as well as the end of a meta line.
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-1">
      <span className={`inline-flex items-center gap-1 font-medium ${style.cls}`} title={update?.detail || undefined}>
        {style.icon}
        {style.label}
      </span>
      {update?.state === "available" ? (
        <>
          <span className="text-muted-foreground">
            <Rev rev={update.available_rev} at={update.available_at} />
          </span>
          <button
            type="button"
            onClick={onApply}
            disabled={applying || disabled}
            className="flex items-center gap-1.5 rounded-md bg-primary px-2.5 py-1 text-xs font-medium text-primary-foreground transition-colors hover:bg-primary/90 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {applying ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <ArrowUpCircle className="h-3.5 w-3.5" />}
            {applying ? t("applying") : t("apply")}
          </button>
        </>
      ) : null}
      {update?.state === "outdated" ? <p className="basis-full break-words text-muted-foreground">{update.detail}</p> : null}
    </div>
  );
}
