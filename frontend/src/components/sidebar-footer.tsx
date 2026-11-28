"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { BookOpen, Brain, Loader2, LogOut, Puzzle, RefreshCw, Settings2, type LucideIcon } from "lucide-react";
import { useTranslations } from "next-intl";
import { AheadBehind, type GlobalGit, useGlobalGit } from "@/components/git-sync";
import { VersionBadge, versionMismatch } from "@/components/version-badge";
import { useDismiss } from "@/hooks/use-dismiss";
import { fetchSkillSources, type AuthUserInfo } from "@/lib/api";
import { cn } from "@/lib/utils";

const NAV_ITEMS: { href: string; labelKey: "knowledge" | "skills" | "memory" | "settings"; icon: LucideIcon }[] = [
  { href: "/knowledge", labelKey: "knowledge", icon: BookOpen },
  { href: "/skills", labelKey: "skills", icon: Puzzle },
  { href: "/memory", labelKey: "memory", icon: Brain },
  { href: "/settings", labelKey: "settings", icon: Settings2 },
];

const menuItemClassName = "flex w-full items-center gap-2 rounded-md px-2.5 py-2 text-left text-sm text-foreground transition-colors hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

function accountInitial(user: AuthUserInfo | null | undefined): string {
  const label = user?.display_name?.trim() || user?.username.trim() || "?";
  return label.slice(0, 1).toLocaleUpperCase();
}

function GitHubIcon({ className }: { className?: string }) {
  return (
    <svg
      viewBox="0 0 24 24"
      aria-hidden="true"
      className={className}
      fill="currentColor"
    >
      <path d="M12 1.5C6.201 1.5 1.5 6.201 1.5 12c0 4.64 3.01 8.577 7.184 9.966.525.097.716-.228.716-.507 0-.25-.009-.913-.015-1.792-2.922.635-3.538-1.409-3.538-1.409-.478-1.213-1.168-1.536-1.168-1.536-.955-.652.072-.639.072-.639 1.056.074 1.611 1.084 1.611 1.084.939 1.608 2.463 1.144 3.063.875.095-.68.368-1.144.668-1.407-2.333-.265-4.785-1.166-4.785-5.192 0-1.147.41-2.085 1.082-2.82-.108-.266-.469-1.336.102-2.786 0 0 .882-.282 2.89 1.077A10.048 10.048 0 0 1 12 6.59c.892.004 1.79.121 2.629.355 2.006-1.359 2.887-1.077 2.887-1.077.573 1.45.212 2.52.104 2.786.674.735 1.08 1.673 1.08 2.82 0 4.036-2.456 4.924-4.797 5.184.378.325.714.965.714 1.946 0 1.406-.013 2.54-.013 2.886 0 .282.189.609.723.506A10.503 10.503 0 0 0 22.5 12c0-5.799-4.701-10.5-10.5-10.5Z" />
    </svg>
  );
}

function isActiveRoute(pathname: string | null, href: string): boolean {
  return pathname === href || (pathname?.startsWith(`${href}/`) ?? false);
}

/**
 * How many skills have an update available, read when the menu mounts and on every opening: a check or an update
 * may have run since. Null until known. "Outdated" local skills do not count, since they have no Update button.
 */
function useAvailableSkillUpdates(server: string, openings: number): number | null {
  const [count, setCount] = useState<number | null>(null);

  useEffect(() => {
    let cancelled = false;
    fetchSkillSources(server)
      .then((sources) => {
        if (!cancelled) setCount(sources.skills.filter((skill) => skill.update?.state === "available").length);
      })
      // A number in a menu is no place for an error: the skills page shows it when opened.
      .catch(() => !cancelled && setCount(null));
    return () => {
      cancelled = true;
    };
  }, [server, openings]);

  return count;
}

/** Shown only while the knowledge repo needs attention: out of sync with its remote, mid-sync, or after a failed sync. */
function KnowledgeSyncRow({ git, onNavigate }: { git: GlobalGit; onNavigate: () => void }) {
  const t = useTranslations();
  const behind = git.counts?.behind ?? 0;
  const ahead = git.counts?.ahead ?? 0;
  const syncing = git.busy !== null;
  const failure = git.outcome && !git.outcome.ok ? git.outcome : null;
  if (!syncing && !failure && (git.configured !== true || (behind === 0 && ahead === 0))) return null;
  return (
    <div className="flex h-8 items-center gap-2 px-2 text-xs text-muted-foreground">
      <Link
        href="/knowledge"
        onClick={onNavigate}
        title={failure ? failure.detail || failure.errorLabel : t("git.global.outOfSync", { behind, ahead })}
        className="flex min-w-0 flex-1 items-center gap-2 rounded-md transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <span className="shrink-0">{t("navigation.knowledge")}</span>
        {failure ? (
          <span className="truncate text-destructive">{failure.errorLabel}</span>
        ) : (
          <AheadBehind counts={{ ahead, behind }} upToDateLabel={t("git.upToDate")} />
        )}
      </Link>
      <button
        type="button"
        onClick={git.sync}
        disabled={syncing || git.loading}
        title={t("git.global.sync")}
        aria-label={t("git.global.sync")}
        className="rounded-md p-1 transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50"
      >
        {syncing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
      </button>
    </div>
  );
}

/** The bottom of the sidebar: the knowledge sync row and the account row, whose menu holds the app navigation, the GitHub link and logout. */
export function SidebarFooter({
  server,
  token,
  currentUser,
  frontendVersion,
  backendVersion,
  githubUrl,
  onNavigate,
  onDisconnect,
}: {
  server: string;
  token: string;
  currentUser: AuthUserInfo | null;
  frontendVersion: string | null;
  backendVersion: string | null;
  githubUrl: string;
  onNavigate: () => void;
  onDisconnect: () => void;
}) {
  const t = useTranslations();
  const pathname = usePathname();
  const globalGit = useGlobalGit(server, token);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const [open, setOpen] = useState(false);
  const [openings, setOpenings] = useState(0);
  const availableSkillUpdates = useAvailableSkillUpdates(server, openings);
  const closeMenu = useCallback(() => setOpen(false), []);
  const accountName = currentUser?.display_name?.trim() || currentUser?.username || t("account.unknown");

  useDismiss(menuRef, open, closeMenu);

  return (
    // Below md the drawer is fixed to the viewport, so the body's safe-area padding does not reach it.
    <div className="px-3 pt-2 pb-[max(0.5rem,env(safe-area-inset-bottom))] md:pb-2">
      <KnowledgeSyncRow git={globalGit} onNavigate={onNavigate} />
      <div ref={menuRef} className="relative">
        <button
          type="button"
          onClick={() => {
            if (!open) setOpenings((count) => count + 1);
            setOpen(!open);
          }}
          title={t("account.openMenu")}
          aria-haspopup="menu"
          aria-expanded={open}
          className="flex w-full items-center gap-2.5 rounded-lg px-2 py-1.5 text-left text-sm transition-colors hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-accent text-[11px] font-semibold text-accent-foreground">
            {accountInitial(currentUser)}
          </span>
          <span className="min-w-0 flex-1 truncate font-medium">{accountName}</span>
          {/* What the closed menu hides but should not wait for it: a stale frontend. */}
          {versionMismatch(frontendVersion, backendVersion) ? (
            <VersionBadge frontendVersion={frontendVersion} backendVersion={backendVersion} textClassName="sr-only" />
          ) : null}
        </button>

        {open ? (
          <div
            role="menu"
            aria-label={t("account.menu")}
            className="absolute inset-x-0 bottom-full z-50 mb-1 rounded-lg border border-border bg-background p-1 text-foreground shadow-lg"
          >
            {NAV_ITEMS.map(({ href, labelKey, icon: Icon }) => {
              const active = isActiveRoute(pathname, href);
              return (
                <Link
                  key={href}
                  role="menuitem"
                  href={href}
                  onClick={() => {
                    setOpen(false);
                    onNavigate();
                  }}
                  aria-current={active ? "page" : undefined}
                  className={cn(menuItemClassName, active && "bg-primary/10 hover:bg-primary/10")}
                >
                  <Icon className={cn("h-4 w-4 shrink-0", active ? "text-primary" : "text-muted-foreground")} />
                  <span className="flex-1">{t(`navigation.${labelKey}`)}</span>
                  {labelKey === "skills" && availableSkillUpdates ? (
                    <span
                      title={t("navigation.skillUpdates", { count: availableSkillUpdates })}
                      className="rounded-full bg-primary/10 px-1.5 text-xs font-medium tabular-nums text-primary"
                    >
                      {availableSkillUpdates}
                    </span>
                  ) : null}
                </Link>
              );
            })}
            <div role="separator" className="my-1 h-px bg-border" />
            <a
              role="menuitem"
              href={githubUrl}
              target="_blank"
              rel="noreferrer"
              onClick={() => setOpen(false)}
              className={menuItemClassName}
            >
              <GitHubIcon className="h-4 w-4 shrink-0 text-muted-foreground" />
              <span className="min-w-0 flex-1 truncate">{t("navigation.github")}</span>
              <VersionBadge frontendVersion={frontendVersion} backendVersion={backendVersion} className="shrink-0" />
            </a>
            <button
              type="button"
              role="menuitem"
              onClick={() => {
                setOpen(false);
                onDisconnect();
              }}
              className={menuItemClassName}
            >
              <LogOut className="h-4 w-4 shrink-0 text-muted-foreground" />
              {t("account.logout")}
            </button>
          </div>
        ) : null}
      </div>
    </div>
  );
}
