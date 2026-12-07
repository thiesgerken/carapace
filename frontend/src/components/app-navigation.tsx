"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { ArrowLeft, BookOpen, Brain, Puzzle, Settings2, ShieldCheck, Workflow, type LucideIcon } from "lucide-react";
import { useTranslations } from "next-intl";
import { cn } from "@/lib/utils";

export const NAV_ITEMS: {
  href: string;
  labelKey: "knowledge" | "skills" | "memory" | "automations" | "settings" | "admin";
  icon: LucideIcon;
  adminOnly?: boolean;
}[] = [
  { href: "/knowledge", labelKey: "knowledge", icon: BookOpen },
  { href: "/skills", labelKey: "skills", icon: Puzzle },
  { href: "/memory", labelKey: "memory", icon: Brain },
  { href: "/automations", labelKey: "automations", icon: Workflow },
  { href: "/settings", labelKey: "settings", icon: Settings2 },
  { href: "/admin", labelKey: "admin", icon: ShieldCheck, adminOnly: true },
];

export function isActiveRoute(pathname: string | null, href: string): boolean {
  return pathname === href || (pathname?.startsWith(`${href}/`) ?? false);
}

/** Every page but the chat (`/`, whose session and debug view are query parameters) shows the app's sections in the sidebar. */
export function showsAppNavigation(pathname: string | null): boolean {
  return pathname !== null && pathname !== "/";
}

/** The dot for the most pressing marker the session list shows, in that marker's colour. */
const ATTENTION_DOTS = {
  needsYou: { label: "chatsNeedYou", colour: "bg-warning" },
  failed: { label: "chatsFailed", colour: "bg-destructive" },
  unread: { label: "chatsUnread", colour: "bg-primary" },
} as const;

export type ChatsAttention = keyof typeof ATTENTION_DOTS | null;

const rowClassName =
  "flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

/** The sidebar of a page that is not a chat: a way back to the chats, then the app's sections with the current one marked. */
export function AppNavigation({
  isAdmin,
  onNavigate,
  chatsAttention,
}: {
  isAdmin: boolean;
  onNavigate: () => void;
  chatsAttention: ChatsAttention;
}) {
  const t = useTranslations("navigation");
  const pathname = usePathname();
  return (
    <nav aria-label={t("sections")} className="space-y-4">
      <Link href="/" onClick={onNavigate} className={cn(rowClassName, "text-muted-foreground hover:bg-muted hover:text-foreground")}>
        <ArrowLeft className="h-4 w-4 shrink-0" />
        {t("backToChats")}
        {chatsAttention ? (
          <span title={t(ATTENTION_DOTS[chatsAttention].label)} className="ml-auto flex shrink-0 items-center">
            <span aria-hidden="true" className={cn("h-2 w-2 rounded-full", ATTENTION_DOTS[chatsAttention].colour)} />
            <span className="sr-only">{t(ATTENTION_DOTS[chatsAttention].label)}</span>
          </span>
        ) : null}
      </Link>
      <div className="space-y-0.5">
        {NAV_ITEMS.filter((item) => isAdmin || !item.adminOnly).map(({ href, labelKey, icon: Icon }) => {
          const active = isActiveRoute(pathname, href);
          return (
            <Link
              key={href}
              href={href}
              onClick={onNavigate}
              aria-current={active ? "page" : undefined}
              className={cn(rowClassName, active ? "bg-primary/10 font-medium text-foreground" : "text-foreground/80 hover:bg-muted")}
            >
              <Icon className={cn("h-4 w-4 shrink-0", active ? "text-primary" : "text-muted-foreground")} />
              {t(labelKey)}
            </Link>
          );
        })}
      </div>
    </nav>
  );
}
