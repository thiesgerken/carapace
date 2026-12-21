import type { KeyboardEvent } from "react";
import { cn } from "@/lib/utils";

export const tabbedPageClassName = "flex min-h-0 flex-1 flex-col overflow-clip bg-background";

export const tabLinkClassName = (selected: boolean): string => cn(
  "whitespace-nowrap rounded-t-lg border border-b-0 px-4 py-2 text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2",
  selected
    ? "relative z-10 -mb-px border-border bg-background text-foreground"
    : "border-transparent text-muted-foreground hover:border-border/60 hover:bg-surface hover:text-foreground",
);

/** A tab row that scrolls horizontally on phones, for its `role="tablist"` element. */
export const scrollingTabListClassName =
  "flex items-end gap-1 overflow-x-auto shadow-[inset_0_-1px_0_var(--border)] [scrollbar-width:none] md:flex-wrap md:overflow-visible md:border-b md:border-border/80 md:shadow-none";

/** The scrolling row clips anything outside its box, so there the active tab cannot overlap the border below it and
 * the focus ring has to sit inside. */
export const scrollingTabLinkClassName = (selected: boolean): string => cn(
  tabLinkClassName(selected),
  "max-md:mb-0 max-md:focus-visible:ring-inset max-md:focus-visible:ring-offset-0",
);

const TAB_KEYS = new Set(["ArrowLeft", "ArrowRight", "Home", "End"]);

/**
 * Roving focus for a tablist whose tabs are links: only the selected tab sits in the tab order,
 * so the arrow keys are how keyboard users reach the others. Focus moves without navigating
 * (manual activation); Enter follows the link.
 */
export function handleTabListKeyDown(event: KeyboardEvent<HTMLElement>): void {
  if (!TAB_KEYS.has(event.key)) return;
  const tabs = Array.from(event.currentTarget.querySelectorAll<HTMLElement>('[role="tab"]'));
  const current = tabs.indexOf(document.activeElement as HTMLElement);
  const last = tabs.length - 1;
  const next = event.key === "Home"
    ? 0
    : event.key === "End"
      ? last
      : event.key === "ArrowLeft"
        ? (current <= 0 ? last : current - 1)
        : (current === last ? 0 : current + 1);
  event.preventDefault();
  tabs[next]?.focus();
}
