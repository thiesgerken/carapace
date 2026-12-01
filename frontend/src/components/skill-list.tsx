"use client";

import { Folder, FolderGit2, Puzzle } from "lucide-react";
import { type ReactNode } from "react";
import { useTranslations } from "next-intl";

import { cn } from "@/lib/utils";

import { SkillIcon } from "./skill-icon";

// The pieces the installed skills and the catalogs' skills share, so the two lists on /skills look alike.

/** A row's box: a list item, or the button an installed skill's row opens with. */
export const SKILL_ROW = "flex w-full min-w-0 items-center gap-2 rounded-lg px-2 py-2 text-left";
/**
 * A row's hover on its group's inset background: toward the page background, which is lighter in light mode and darker
 * in dark, so it shows in both. An opened row takes the page background in full.
 */
export const SKILL_ROW_HOVER = "transition-colors hover:bg-background/60";
/** The list containing the groups, under the toolbar of its section. */
export const SKILL_GROUPS = "mt-4 space-y-3";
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
 * A group of skills: an inset block of its own, the heading and an *action* (Update all, Remove) at its top, the rows
 * below. The background sets groups apart, not a border.
 */
export function SkillGroup({
  heading,
  action,
  ariaLabel,
  children,
}: {
  heading: ReactNode;
  action?: ReactNode;
  ariaLabel?: string;
  children: ReactNode;
}) {
  return (
    <section aria-label={ariaLabel} className="rounded-lg bg-inset p-2">
      {/* The action sits beside the heading's first line; the second line runs under both. */}
      <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-2 px-2 pb-1.5 pt-1">
        {heading}
        {action ? <div className="col-start-2 row-start-1">{action}</div> : null}
      </div>
      {children}
    </section>
  );
}

/** A path that breaks only after a slash on a narrow screen, never inside a name. */
export function breakingAfterSlashes(path: string): ReactNode[] {
  return path.split("/").flatMap((part, index) => (index ? [<wbr key={index} />, `/${part}`] : [part]));
}

/**
 * A group's heading, two lines whatever the width: where its skills come from (a repository, linked where a URL is known,
 * or the local skills), then how many and the *details* (a directory, a branch or tag, pending updates), joined by dots.
 */
export function SkillGroupHeading({
  label,
  url,
  title,
  count,
  details = [],
}: {
  /** null for the local skills. */
  label: string | null;
  url: string | null;
  title?: string;
  count: number;
  /** Absent details are null and left out. */
  details?: ReactNode[];
}) {
  const t = useTranslations("skills.list.group");
  const labelClass = "min-w-0 break-words font-mono font-medium text-foreground";
  const Icon = label === null ? Folder : FolderGit2;
  const text = label === null ? null : breakingAfterSlashes(label);
  const facts = [t("skills", { count }), ...details.filter((detail) => detail !== null && detail !== undefined)];
  return (
    <>
      <h3 className="flex min-w-0 items-center gap-2 text-sm">
        <Icon aria-hidden="true" className="h-4 w-4 shrink-0 text-muted-foreground" />
        {label === null ? (
          <span className="font-medium text-foreground">{t("local")}</span>
        ) : url ? (
          <a href={url} target="_blank" rel="noreferrer" title={title} className={cn(labelClass, "underline-offset-2 hover:underline")}>
            {text}
          </a>
        ) : (
          <span className={labelClass} title={title}>
            {text}
          </span>
        )}
      </h3>
      <p className="col-span-full mt-0.5 flex flex-wrap gap-x-1.5 pl-6 text-xs text-muted-foreground">
        {/* A dot stays with the fact before it, so a wrapped line never starts with one. */}
        {facts.map((fact, index) => (
          <span key={index} className="min-w-0 break-words">
            {fact}
            {index < facts.length - 1 ? <span aria-hidden="true" className="ml-1.5">·</span> : null}
          </span>
        ))}
      </p>
    </>
  );
}
