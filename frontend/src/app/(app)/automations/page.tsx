"use client";

import { useEffect } from "react";
import { useSearchParams } from "next/navigation";
import { Loader2 } from "lucide-react";
import { useTranslations } from "next-intl";
import { useAppShell } from "@/components/app-shell-context";
import { AutomationDetail } from "@/components/automation-detail";
import { AutomationsOverview } from "@/components/automations-overview";
import { useAutomations } from "@/hooks/use-automations";
import { useBrand } from "@/hooks/use-brand";

/** One page with two views: the overview at `/automations`, an automation at `?automation=<id>`, a draft at `?new`. */
export default function AutomationsPage() {
  const t = useTranslations();
  const shell = useAppShell();
  const { name: brand } = useBrand();
  const searchParams = useSearchParams();
  const { automations, error, upsert, remove } = useAutomations(shell.server, shell.token, shell.subscribeAutomationRuns);
  const requestedId = searchParams.get("automation");
  const creating = searchParams.has("new");
  const requested = requestedId ? automations?.find((automation) => automation.id === requestedId) : undefined;

  useEffect(() => {
    document.title = `${requested?.name ?? t("navigation.automations")} • ${brand}`;
  }, [brand, requested?.name, t]);

  let content;
  if (creating) {
    content = <AutomationDetail key="new" server={shell.server} token={shell.token} automation={null} subscribeAutomationRuns={shell.subscribeAutomationRuns} onSaved={upsert} onDeleted={remove} />;
  } else if (requestedId && requested) {
    content = <AutomationDetail key={requested.id} server={shell.server} token={shell.token} automation={requested} subscribeAutomationRuns={shell.subscribeAutomationRuns} onSaved={upsert} onDeleted={remove} />;
  } else if (requestedId && automations === null && !error) {
    content = (
      <p className="flex items-center gap-2 p-8 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
        {t("automations.loading")}
      </p>
    );
  } else {
    // An unknown id (deleted, or a stale link) falls back to the overview.
    content = <AutomationsOverview server={shell.server} token={shell.token} automations={automations} loadError={error} onChanged={upsert} />;
  }
  return <div className="flex min-h-0 flex-1 flex-col overflow-clip bg-background">{content}</div>;
}
