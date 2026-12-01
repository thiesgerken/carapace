"use client";

import { useEffect } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { useTranslations } from "next-intl";

import { useAppShell } from "@/components/app-shell-context";
import { SkillView } from "@/components/skill-view";
import { SkillsView } from "@/components/skills-view";
import { useBrand } from "@/hooks/use-brand";

// The skill's name is a query param: the static export cannot route on runtime path segments (knowledge-links.ts).
export default function SkillsPage() {
  const t = useTranslations("skills");
  const { server } = useAppShell();
  const { name: brand } = useBrand();
  const name = useSearchParams().get("name");
  const router = useRouter();

  useEffect(() => {
    document.title = `${name ?? t("title")} • ${brand}`;
  }, [name, t, brand]);

  return name ? <SkillView server={server} name={name} onUninstalled={() => router.push("/skills")} /> : <SkillsView server={server} />;
}
