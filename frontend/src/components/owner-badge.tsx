"use client";

import { Workflow } from "lucide-react";
import type { SessionOwner } from "@/lib/types";
import { cn } from "@/lib/utils";

const badgeClass =
  "inline-flex min-w-0 max-w-full items-center gap-1 rounded-full bg-info/10 px-2 py-0.5 text-[11px] font-medium leading-4 text-info";

/** The automation a session belongs to; with *onOpen* a button that opens the automation's settings. */
export function OwnerBadge({ owner, onOpen }: { owner: SessionOwner; onOpen?: (automationId: string) => void }) {
  const content = (
    <>
      <Workflow className="h-3 w-3 shrink-0" />
      <span className="truncate">{owner.name}</span>
    </>
  );
  if (!onOpen) {
    return (
      <span className={badgeClass} title={owner.name}>
        {content}
      </span>
    );
  }
  return (
    <button
      type="button"
      onClick={() => onOpen(owner.id)}
      title={owner.name}
      className={cn(
        badgeClass,
        "transition-colors hover:bg-info/20 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
      )}
    >
      {content}
    </button>
  );
}
