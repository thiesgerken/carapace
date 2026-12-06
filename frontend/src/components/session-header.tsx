"use client";

import type { ReactNode } from "react";
import { Menu } from "lucide-react";
import { useTranslations } from "next-intl";
import { useOpenSidebar } from "@/components/app-shell-context";
import { EmojiText } from "@/components/emoji-text";

/**
 * Whether the page at *pathname* shows a session header, and with it the phone's sidebar button. Truthy like the
 * page's own check: `/?session=` is the home view, which has no header and needs the app bar.
 */
export function showsSessionHeader(pathname: string | null, activeSessionId: string | null): boolean {
  return pathname === "/" && Boolean(activeSessionId);
}

/**
 * The session's title and id, with *badge* after the title, *idAccessory* after the id and *children* as actions on
 * the right. On phones it is the page's only bar, so it starts with the button that opens the sidebar.
 */
export function SessionHeader({
  sessionId,
  title,
  badge,
  idAccessory,
  children,
}: {
  sessionId: string;
  title: string | null | undefined;
  badge?: ReactNode;
  idAccessory?: ReactNode;
  children?: ReactNode;
}) {
  const t = useTranslations("navigation");
  const openSidebar = useOpenSidebar();
  const trimmedTitle = title?.trim();
  return (
    <div className="border-b border-border px-3 py-2.5 sm:px-4 sm:py-3">
      <div className="flex items-center justify-between gap-3 sm:items-start">
        <div className="flex min-w-0 items-center gap-1">
          {openSidebar ? (
            <button
              type="button"
              onClick={openSidebar}
              aria-label={t("openSidebar")}
              title={t("openSidebar")}
              className="-ml-1.5 shrink-0 rounded-md p-2 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring md:hidden"
            >
              <Menu className="h-5 w-5" />
            </button>
          ) : null}
          <div className="min-w-0">
            <div className="flex min-w-0 items-center gap-2">
              <div className="truncate text-sm font-semibold text-foreground">
                {trimmedTitle ? <EmojiText text={trimmedTitle} /> : sessionId}
              </div>
              {/* Phones keep the room for the title; the sidebar row shows the badge there. */}
              {badge ? <div className="hidden min-w-0 max-w-[50%] shrink-0 sm:block">{badge}</div> : null}
            </div>
            {/* Hidden on phones, where the header has no room for a second line. */}
            <div className="mt-1 hidden min-w-0 items-center gap-1.5 text-xs text-muted-foreground sm:flex">
              <span className="truncate font-mono">{sessionId}</span>
              {idAccessory}
            </div>
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-2">{children}</div>
      </div>
    </div>
  );
}
