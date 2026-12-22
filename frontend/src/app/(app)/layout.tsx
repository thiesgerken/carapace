"use client";

import { Suspense, useCallback, useEffect, useState, type ReactNode } from "react";
import { usePathname } from "next/navigation";
import { Menu, X } from "lucide-react";
import { useTranslations } from "next-intl";
import { AppShellProvider, OpenSidebarProvider, useAppShell } from "@/components/app-shell-context";
import { ChatGptConnectionProvider } from "@/components/chatgpt-connection";
import { ConnectForm } from "@/components/connect-form";
import { showsSessionHeader } from "@/components/session-header";
import { Sidebar } from "@/components/sidebar";
import { Toast } from "@/components/toast";
import { VersionBadge } from "@/components/version-badge";
import { cn } from "@/lib/utils";
import { useBrand } from "@/hooks/use-brand";
import { useSwipeDrawer } from "@/hooks/use-swipe-drawer";

const GITHUB_REPO_URL = "https://github.com/thiesgerken/carapace";
const BUILD_APP_VERSION = process.env.NEXT_PUBLIC_CARAPACE_VERSION?.trim() || null;

function AppChrome({ children }: { children: ReactNode }) {
  const t = useTranslations();
  const pathname = usePathname();
  const shell = useAppShell();
  const [sidebarOpen, setSidebarOpen] = useState(false);
  useSwipeDrawer(sidebarOpen, setSidebarOpen);
  const openSidebar = useCallback(() => setSidebarOpen(true), []);

  const isSettings = pathname?.startsWith("/settings") ?? false;
  // A session page's header (chat and debug view) opens the sidebar itself, so phones need no bar above it.
  const hasSessionHeader = showsSessionHeader(pathname, shell.activeSessionId);
  const { name: brand, icon: brandIcon } = useBrand();

  // The icon assets live in public/ rather than as app/ file conventions, so nothing
  // else declares a rel="icon" and this link needs no precedence guessing. It is
  // appended by hand instead of rendered: React must not own the node, or unmounting
  // it collides with our head mutation. Replacing the element on change is also what
  // makes browsers re-read the favicon.
  useEffect(() => {
    const link = document.createElement("link");
    link.rel = "icon";
    link.type = "image/svg+xml";
    link.href = brandIcon;
    document.head.append(link);
    return () => link.remove();
  }, [brandIcon]);

  if (!shell.connected) {
    return <ConnectForm onConnect={shell.onConnect} />;
  }

  if (pathname === "/artifacts") {
    return <main className="relative flex h-dvh min-w-0 flex-col overflow-clip">{children}</main>;
  }

  // The shell and the page frames below it clip rather than hide: an overflow:hidden box is still a
  // scroll container, so a hash jump or scrollIntoView shifts the whole shell (header out of view,
  // blank strip below) as soon as anything overflows it. Only the inner panes may scroll.
  // It is positioned so that it clips absolute descendants too: without a positioned ancestor, one
  // (an sr-only label deep in a long chat) is laid out against the page and makes the page scroll.
  return (
    <div className="relative flex h-dvh overflow-clip">
      {/* Mobile overlay */}
      {sidebarOpen && (
        <div
          className="fixed inset-0 z-30 bg-black/40 md:hidden"
          onClick={() => setSidebarOpen(false)}
        />
      )}

      {/* Sidebar */}
      <aside
        className={cn(
          "fixed inset-y-0 left-0 z-40 w-72 bg-surface transition-transform duration-200 md:static md:w-84 md:translate-x-0",
          sidebarOpen ? "translate-x-0" : "-translate-x-full",
        )}
      >
        <Sidebar
          server={shell.server}
          token={shell.token}
          sessions={shell.sessions}
          sandboxUsage={shell.sandboxUsage}
          showArchivedSessions={shell.showArchivedSessions}
          activeSessionId={shell.activeSessionId}
          frontendVersion={BUILD_APP_VERSION}
          backendVersion={shell.serverVersion}
          currentUser={shell.currentUser}
          isAdmin={shell.isAdmin}
          onSelect={shell.onSelectSession}
          onNew={shell.onNewSession}
          onNavigate={() => setSidebarOpen(false)}
          onUpdateAttributes={shell.onUpdateSessionAttributes}
          background={shell.background}
          onMoveSession={shell.onMoveSession}
          onOpenAutomation={shell.onOpenAutomationSettings}
          onSetArchived={shell.onSetSessionArchived}
          archivingSessionIds={shell.archivingSessionIds}
          onDelete={shell.onDeleteSession}
          onDisconnect={shell.onDisconnect}
          githubUrl={GITHUB_REPO_URL}
          loading={shell.loading}
          hasMore={shell.hasMore}
          loadingMore={shell.loadingMore}
          onLoadMore={shell.onLoadMore}
        />
      </aside>

      {/* Main content */}
      <main className="flex min-h-0 flex-1 flex-col min-w-0 overflow-clip">
        {/* Mobile header */}
        {hasSessionHeader ? null : <div className="flex items-center gap-3 border-b border-border px-4 py-2 md:hidden">
          <button
            onClick={() => setSidebarOpen(!sidebarOpen)}
            className="rounded-md p-2.5 hover:bg-muted transition-colors"
          >
            {sidebarOpen ? <X className="h-5 w-5" /> : <Menu className="h-5 w-5" />}
          </button>
          <div className="flex min-w-0 flex-1 items-center gap-2">
            <span className="min-w-0 truncate text-sm font-semibold">
              {isSettings ? t("navigation.settings") : brand}
            </span>
            {isSettings ? null : (
              <VersionBadge frontendVersion={BUILD_APP_VERSION} backendVersion={shell.serverVersion} />
            )}
          </div>
        </div>}

        <OpenSidebarProvider value={openSidebar}>
          <ChatGptConnectionProvider server={shell.server} token={shell.token}>{children}</ChatGptConnectionProvider>
        </OpenSidebarProvider>
      </main>

      {shell.pendingArchive ? (
        <Toast
          message={t("toast.archived")}
          action={{ label: t("toast.undo"), onClick: shell.pendingArchive.undo }}
          onClose={shell.pendingArchive.commitNow}
        />
      ) : shell.archiveFailed ? (
        <Toast message={t("toast.archiveFailed")} onClose={shell.onDismissArchiveFailure} />
      ) : null}
    </div>
  );
}

export default function AppLayout({ children }: { children: ReactNode }) {
  return (
    <Suspense>
      <AppShellProvider>
        <AppChrome>{children}</AppChrome>
      </AppShellProvider>
    </Suspense>
  );
}
