"use client";

import { Folder, FolderGit2, Puzzle } from "lucide-react";
import { type ReactNode } from "react";
import { useTranslations } from "next-intl";

import { cn } from "@/lib/utils";

import { SkillIcon } from "./skill-icon";

// The pieces the installed skills and the catalogs' skills share, so the two lists on /skills look alike.

/** A row's box: a list item, or the button an installed skill's row opens with. */
export const SKILL_ROW = "flex w-full min-w-0 items-center gap-2 rounded-lg px-2 py-2 text-left";
/** The quiet bordered button of the list toolbars and rows (Check for updates, Refresh, Add, Install). */
export const QUIET_BUTTON =
  "inline-flex shrink-0 items-center gap-1.5 rounded-md border border-border px-2.5 py-1 text-xs font-medium transition-colors hover:bg-muted disabled:cursor-not-allowed disabled:opacity-50";
/** A text field in those toolbars, the size of the quiet buttons beside it. */
export const TOOLBAR_INPUT =
  "min-w-0 rounded-md border border-border bg-background px-2.5 py-1 text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50";

/**
 * What a row shows of a skill: its icon (the skill page's puzzle without one, so names line up), its name and its
 * description, cut to the line.
 */
export function SkillRowSummary({ icon, name, description }: { icon: string | null; name: string; description: ReactNode }) {
  return (
    <>
      <span className="inline-flex h-4 w-4 shrink-0 items-center justify-center text-muted-foreground">
        <SkillIcon icon={icon} className="h-4 w-4 text-sm" fallback={<Puzzle aria-hidden="true" className="h-4 w-4" />} />
      </span>
      <span className="shrink-0 font-medium">{name}</span>
      <span className="min-w-0 flex-1 truncate text-xs text-muted-foreground">{description}</span>
    </>
  );
}

/**
 * A group's heading: where its skills come from (a repository, linked where a URL is known, or the local skills) and how
 * many; *details* follow on the same line (a directory, a badge, pending updates).
 */
export function SkillGroupHeading({
  label,
  url,
  title,
  count,
  details,
}: {
  /** null for the local skills. */
  label: string | null;
  url: string | null;
  title?: string;
  count: number;
  details?: ReactNode;
}) {
  const t = useTranslations("skills.list.group");
  const labelClass = "break-all font-mono font-medium text-foreground";
  const Icon = label === null ? Folder : FolderGit2;
  return (
    <h3 className="flex flex-wrap items-baseline gap-x-2 px-2 text-xs">
      <Icon aria-hidden="true" className="h-3.5 w-3.5 shrink-0 self-center text-muted-foreground" />
      {label === null ? (
        <span className="font-medium text-foreground">{t("local")}</span>
      ) : url ? (
        <a href={url} target="_blank" rel="noreferrer" title={title} className={cn(labelClass, "underline-offset-2 hover:underline")}>
          {label}
        </a>
      ) : (
        <span className={labelClass} title={title}>
          {label}
        </span>
      )}
      <span className="text-muted-foreground">{t("skills", { count })}</span>
      {details}
    </h3>
  );
}
