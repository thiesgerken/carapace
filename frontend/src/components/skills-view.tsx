"use client";

import { useTranslations } from "next-intl";

import { SkillSourcesPanel } from "@/components/skill-sources-panel";

/** The skill list: every skill skills/flake.nix lists, each linking to its page. */
export function SkillsView({ server }: { server: string }) {
  const t = useTranslations("skills");
  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
      <div className="mx-auto w-full max-w-3xl px-5 py-5 sm:px-6">
        <h1 className="pb-4 text-2xl font-semibold tracking-tight">{t("title")}</h1>
        <SkillSourcesPanel server={server} />
      </div>
    </div>
  );
}
