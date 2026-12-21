"use client";

import { useEffect, type ReactNode } from "react";
import Link from "next/link";
import { useRouter, useSelectedLayoutSegment } from "next/navigation";
import { useTranslations } from "next-intl";
import { useAppShell } from "@/components/app-shell-context";
import { useBrand } from "@/hooks/use-brand";
import { ADMIN_TABS, type AdminTab } from "@/lib/admin-tabs";
import { handleTabListKeyDown, scrollingTabLinkClassName, scrollingTabListClassName, tabbedPageClassName } from "@/lib/tabs";

export default function AdminLayout({ children }: { children: ReactNode }) {
  const t = useTranslations();
  const router = useRouter();
  const { isAdmin, currentUser } = useAppShell();
  const { name: brand } = useBrand();
  const segment = useSelectedLayoutSegment() as AdminTab | null;
  const activeTab: AdminTab = segment ?? "models";
  // currentUser loads asynchronously on a stored connection; isAdmin is false until it resolves.
  // Only bounce once we actually know the user is a non-admin, else an admin deep-linking an
  // admin tab gets redirected before their roles are known.
  const denied = currentUser !== null && !isAdmin;

  useEffect(() => {
    if (denied) {
      router.replace("/");
    }
  }, [denied, router]);

  useEffect(() => {
    document.title = `${t(`navigation.${activeTab}`)} • ${brand}`;
  }, [activeTab, brand, t]);

  // On phones the tab row scrolls horizontally; keep the active tab visible after navigation. It renders only once
  // the roles are known, hence isAdmin.
  useEffect(() => {
    document.getElementById(`admin-tab-${activeTab}`)?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }, [activeTab, isAdmin]);

  if (!isAdmin) {
    return null;
  }

  return (
    <div className={tabbedPageClassName}>
      <div className="px-5 pt-4 sm:px-6">
        <h1 className="pb-4 text-2xl font-semibold tracking-tight">{t("navigation.admin")}</h1>

        <div
          role="tablist"
          onKeyDown={handleTabListKeyDown}
          aria-label={t("admin.sections")}
          className={scrollingTabListClassName}
        >
          {ADMIN_TABS.map((tab) => {
            const selected = activeTab === tab;
            return (
              <Link
                key={tab}
                id={`admin-tab-${tab}`}
                href={`/admin/${tab}`}
                role="tab"
                aria-selected={selected}
                aria-controls={`admin-panel-${tab}`}
                tabIndex={selected ? 0 : -1}
                className={scrollingTabLinkClassName(selected)}
              >
                {t(`navigation.${tab}`)}
              </Link>
            );
          })}
        </div>
      </div>

      {children}
    </div>
  );
}
