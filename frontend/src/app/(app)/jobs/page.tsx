"use client";

import { useEffect } from "react";
import { useSearchParams } from "next/navigation";
import { useTranslations } from "next-intl";
import { useAppShell } from "@/components/app-shell-context";
import { JobsView } from "@/components/jobs-view";
import { useBrand } from "@/hooks/use-brand";

export default function JobsPage() {
  const t = useTranslations("navigation");
  const shell = useAppShell();
  const { name: brand } = useBrand();
  const searchParams = useSearchParams();

  useEffect(() => {
    document.title = `${t("jobs")} • ${brand}`;
  }, [brand, t]);

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-clip bg-background">
      <div className="border-b border-border/80 px-5 pt-4 sm:px-6">
        <h1 className="pb-4 text-2xl font-semibold tracking-tight">{t("jobs")}</h1>
      </div>
      <div className="grid min-h-0 flex-1 content-start gap-0 overflow-y-auto lg:content-stretch lg:grid-cols-[22rem_minmax(0,1fr)] lg:overflow-clip">
        <JobsView
          server={shell.server}
          token={shell.token}
          sessions={shell.sessions}
          requestedJobId={searchParams.get("job")}
          onSessionActivated={shell.onForkSession}
        />
      </div>
    </div>
  );
}
