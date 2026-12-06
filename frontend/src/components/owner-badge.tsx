"use client";

import { useTranslations } from "next-intl";
import { AutomationIcon } from "@/components/automation-icon";
import type { SessionOwner } from "@/lib/types";
import { cn } from "@/lib/utils";

const badgeClass =
  "inline-flex min-w-0 max-w-full items-center gap-1 rounded-full bg-info/10 px-2 py-0.5 text-[11px] font-medium leading-4 text-info";

/**
 * The automation a session belongs to; with *onOpen* a button that opens the automation's settings. Its click stays
 * inside, so the badge can sit in a clickable sidebar row without also opening the session.
 */
export function OwnerBadge({ owner, onOpen }: { owner: SessionOwner; onOpen?: (automationId: string) => void }) {
  const t = useTranslations("automations");
  const content = (
    <>
      <AutomationIcon icon={owner.icon} size={12} />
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
      onClick={(event) => {
        event.stopPropagation();
        onOpen(owner.id);
      }}
      title={t("openOwner", { name: owner.name })}
      aria-label={t("openOwner", { name: owner.name })}
      className={cn(
        badgeClass,
        "transition-colors hover:bg-info/20 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
      )}
    >
      {content}
    </button>
  );
}
