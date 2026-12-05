"use client";

import { useAppShell } from "@/components/app-shell-context";
import { ApiKeysView } from "@/components/api-keys-view";
import { PreferencesView } from "@/components/preferences-view";
import { PromptPreviewView } from "@/components/prompt-preview-view";
import { UserSettingsView } from "@/components/user-settings-view";
import type { SettingsTab } from "@/lib/settings-tabs";

const panelClassName = "flex min-h-0 flex-1 flex-col overflow-clip";

export function SettingsTabPanel({ tab }: { tab: SettingsTab }) {
  const shell = useAppShell();

  switch (tab) {
    case "account":
      return (
        <div id="settings-panel-account" role="tabpanel" aria-labelledby="settings-tab-account" className={panelClassName}>
          <UserSettingsView server={shell.server} token={shell.token} />
        </div>
      );
    case "prompts":
      return (
        <div id="settings-panel-prompts" role="tabpanel" aria-labelledby="settings-tab-prompts" className={panelClassName}>
          <PromptPreviewView server={shell.server} />
        </div>
      );
    case "api-keys":
      return (
        <div id="settings-panel-api-keys" role="tabpanel" aria-labelledby="settings-tab-api-keys" className={panelClassName}>
          <ApiKeysView server={shell.server} token={shell.token} isAdmin={shell.isAdmin} />
        </div>
      );
    default:
      return (
        <div id="settings-panel-preferences" role="tabpanel" aria-labelledby="settings-tab-preferences" className={panelClassName}>
          <PreferencesView
            embedded
            server={shell.server}
            token={shell.token}
            showArchivedSessions={shell.showArchivedSessions}
            onShowArchivedSessionsChange={shell.onShowArchivedSessionsChange}
          />
        </div>
      );
  }
}
