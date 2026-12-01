"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";

import { SkillCatalogsPanel } from "@/components/skill-catalogs-panel";
import { SkillSourcesPanel } from "@/components/skill-sources-panel";
import { cn } from "@/lib/utils";

type Tab = "installed" | "discover";

/** The skill list: every skill skills/flake.nix lists, each linking to its page; and the catalogs' skills to install. */
export function SkillsView({ server }: { server: string }) {
  const t = useTranslations("skills");
  const [tab, setTab] = useState<Tab>("installed");
  // A skill installed off from Discover: its row opens on the settings form, as after an install from the list.
  const [openOn, setOpenOn] = useState<string | undefined>(undefined);
  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
      <div className="mx-auto w-full max-w-3xl px-5 py-5 sm:px-6">
        <h1 className="pb-4 text-2xl font-semibold tracking-tight">{t("title")}</h1>
        <div role="tablist" aria-label={t("title")} className="mb-3 flex gap-1">
          {(["installed", "discover"] as const).map((name) => (
            <button
              key={name}
              type="button"
              role="tab"
              aria-selected={tab === name}
              onClick={() => setTab(name)}
              className={cn(
                "rounded-md px-3 py-1 text-sm font-medium transition-colors",
                tab === name ? "bg-surface text-foreground" : "text-muted-foreground hover:bg-muted hover:text-foreground",
              )}
            >
              {t(`tabs.${name}`)}
            </button>
          ))}
        </div>
        {tab === "installed" ? (
          <SkillSourcesPanel server={server} initiallyOpen={openOn} />
        ) : (
          <SkillCatalogsPanel
            server={server}
            onInstalled={(preview) => {
              if (!preview.missing_settings.length) return;
              setOpenOn(preview.name);
              setTab("installed");
            }}
          />
        )}
      </div>
    </div>
  );
}
