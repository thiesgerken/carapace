"use client";

import { useAppShell } from "@/components/app-shell-context";
import { AdminSandboxesView } from "@/components/admin-sandboxes-view";
import { AdminUsersPage } from "@/components/admin-users-page";
import { PlatformSettingsView } from "@/components/platform-settings-view";
import type { AdminTab } from "@/lib/admin-tabs";

function AdminTabContent({ tab }: { tab: AdminTab }) {
  const shell = useAppShell();
  switch (tab) {
    case "models":
      return <PlatformSettingsView server={shell.server} token={shell.token} />;
    case "users":
      return <AdminUsersPage key={shell.server} embedded server={shell.server} currentUsername={shell.currentUser?.username ?? null} />;
    case "sandboxes":
      return <AdminSandboxesView server={shell.server} />;
  }
}

export function AdminTabPanel({ tab }: { tab: AdminTab }) {
  return (
    <div id={`admin-panel-${tab}`} role="tabpanel" aria-labelledby={`admin-tab-${tab}`} className="flex min-h-0 flex-1 flex-col overflow-clip">
      <AdminTabContent tab={tab} />
    </div>
  );
}
