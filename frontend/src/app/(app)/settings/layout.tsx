"use client";

import { useEffect, type ReactNode } from "react";
import Link from "next/link";
import { useSelectedLayoutSegment } from "next/navigation";
import { useTranslations } from "next-intl";
import { useBrand } from "@/hooks/use-brand";
import type { SettingsTab } from "@/lib/settings-tabs";
import { handleTabListKeyDown, scrollingTabLinkClassName, scrollingTabListClassName, tabbedPageClassName } from "@/lib/tabs";

export default function SettingsLayout({ children }: { children: ReactNode }) {
  const t = useTranslations();
  const tAutomations = useTranslations("automations");
  const { name: brand } = useBrand();
  const segment = useSelectedLayoutSegment() as SettingsTab | null;
  const activeTab: SettingsTab = segment ?? "preferences";

  useEffect(() => {
    document.title = `${t("navigation.settings")} • ${brand}`;
  }, [brand, t]);

  // On phones the tab row scrolls horizontally; keep the active tab visible after navigation.
  useEffect(() => {
    document.getElementById(`settings-tab-${activeTab}`)?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }, [activeTab]);

  function tab(value: SettingsTab, label: string) {
    const selected = activeTab === value;
    return (
      <Link
        id={`settings-tab-${value}`}
        href={`/settings/${value}`}
        role="tab"
        aria-selected={selected}
        aria-controls={`settings-panel-${value}`}
        tabIndex={selected ? 0 : -1}
        className={scrollingTabLinkClassName(selected)}
      >
        {label}
      </Link>
    );
  }

  return (
    <div className={tabbedPageClassName}>
      <div className="px-5 pt-2 sm:px-6 md:pt-4">
        <div className="flex flex-col">
          {/* The mobile app header already names the page. */}
          <div className="hidden pb-4 md:block">
            <h1 className="text-2xl font-semibold tracking-tight">{t("navigation.settings")}</h1>
          </div>

          <div
            role="tablist"
            onKeyDown={handleTabListKeyDown}
            aria-label={tAutomations("settingsSections")}
            className={scrollingTabListClassName}
          >
            {tab("preferences", t("navigation.preferences"))}
            {tab("account", t("navigation.account"))}
            {tab("prompts", t("navigation.systemPrompts"))}
            {tab("api-keys", t("navigation.apiKeys"))}
          </div>
        </div>
      </div>

      {children}
    </div>
  );
}
