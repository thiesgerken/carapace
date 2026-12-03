"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { CircleAlert, Clock, RefreshCw, ShieldAlert, Wallet, type LucideIcon } from "lucide-react";
import { useLocale, useTranslations } from "next-intl";
import { ChatInput } from "@/components/chat-input";
import { HomeTortoise } from "@/components/home-tortoise";
import { SessionOptionsDropdown, type NewSessionOptions } from "@/components/new-session-button";
import { getHome } from "@/lib/api";
import { formatUsd } from "@/lib/memory";
import { saveChatDraft } from "@/lib/storage";
import type { HomeData, HomeNotices } from "@/lib/types";
import { cn } from "@/lib/utils";

/** Draft key of the home composer; session ids never take this form. */
const HOME_DRAFT_KEY = "home";

const sessionHref = (sessionId: string): string => `/?session=${encodeURIComponent(sessionId)}`;

function useHomeData(server: string): { data: HomeData | null; error: string | null } {
  const [data, setData] = useState<HomeData | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    getHome(server)
      .then((home) => {
        if (!cancelled) setData(home);
      })
      .catch((loadError: unknown) => {
        if (!cancelled) setError(loadError instanceof Error ? loadError.message : String(loadError));
      });
    return () => {
      cancelled = true;
    };
  }, [server]);

  return { data, error };
}

/**
 * The landing page without an open session: a composer that starts one, the tortoise, and notices
 * when something needs attention. Notice links are built from ids, never from text.
 */
export function HomeView({ server, agentName, onStart }: {
  server: string;
  agentName: string;
  /** Creates a session and sends `content` into it; resolves to false when creating failed. */
  onStart: (content: string, options: NewSessionOptions) => Promise<boolean>;
}) {
  const { data, error } = useHomeData(server);
  const [options, setOptions] = useState<NewSessionOptions>({});
  const [starting, setStarting] = useState(false);
  // Remounting the composer is how a draft restored after a failed start shows up again.
  const [composerKey, setComposerKey] = useState(0);

  async function start(content: string): Promise<void> {
    setStarting(true);
    const started = await onStart(content, options);
    setStarting(false);
    if (!started) {
      saveChatDraft(HOME_DRAFT_KEY, content);
      setComposerKey((key) => key + 1);
    }
  }

  // Phones keep the composer at the foot, where a session's composer sits and thumbs reach it, with the
  // tortoise in the space above. From md up the composer sits in the middle of the page: the outer rows
  // share the leftover height, the tortoise sinking to the composer and the notices hanging below it.
  return (
    <div className="flex h-full min-h-0 flex-1 flex-col overflow-y-auto md:grid md:grid-rows-[1fr_auto_1fr]">
      <div className="flex min-h-0 flex-1 flex-col items-center justify-center overflow-hidden px-4 py-6 md:justify-end md:overflow-visible">
        <HomeTortoise />
      </div>
      {/* Above the composer's fade on phones, which would otherwise wash out the chips. */}
      <div className="relative z-10 px-4 empty:hidden md:row-start-3">
        {error ? <p className="text-center text-sm text-destructive">{error}</p> : null}
        {data ? <NoticeChips notices={data.notices} /> : null}
      </div>
      <div className="md:row-start-2">
        <ChatInput
          key={composerKey}
          sessionId={HOME_DRAFT_KEY}
          onSend={(content) => void start(content)}
          connected
          disabled={starting}
          agentName={agentName}
          accessory={(
            <SessionOptionsDropdown
              options={options}
              onChange={setOptions}
              disabled={starting}
              openUpward
              className="rounded-lg border-0 bg-transparent p-2 text-muted-foreground"
            />
          )}
        />
      </div>
    </div>
  );
}

const BUDGET_NOTICE_LABELS = {
  cost: { day: "budgetDay", month: "budgetMonth" },
  equivalent_cost: { day: "budgetDayEquivalent", month: "budgetMonthEquivalent" },
} as const;

function NoticeChips({ notices }: { notices: HomeNotices }) {
  const t = useTranslations("home.notices");
  const locale = useLocale();
  const approvals = notices.pending_approvals;
  const budget = notices.memory_budget;

  const chips: { key: string; href: string; icon: LucideIcon; label: string; urgent: boolean }[] = [];
  if (approvals.length > 0) {
    chips.push({
      key: "approvals",
      href: sessionHref(approvals[0].session_id),
      icon: ShieldAlert,
      label: approvals.length === 1
        ? t("approval", { title: approvals[0].session_title ?? t("untitledSession") })
        : t("approvals", { count: approvals.length }),
      urgent: true,
    });
  }
  if (notices.failed_memory_tasks > 0) {
    chips.push({ key: "failed", href: "/memory/tasks?status=failed", icon: CircleAlert, label: t("failedTasks", { count: notices.failed_memory_tasks }), urgent: true });
  }
  if (notices.outdated_memory_records > 0) {
    chips.push({ key: "outdated", href: "/memory/timeline", icon: RefreshCw, label: t("outdatedRecords", { count: notices.outdated_memory_records }), urgent: false });
  }
  if (budget) {
    chips.push({
      key: "budget",
      href: "/settings/account#memory",
      icon: budget.window === "day" ? Clock : Wallet,
      label: t(BUDGET_NOTICE_LABELS[budget.metric][budget.window], { used: formatUsd(budget.used_usd, locale), limit: formatUsd(budget.limit_usd, locale) }),
      urgent: false,
    });
  }
  if (chips.length === 0) return null;

  return (
    <ul className="mx-auto flex max-w-3xl flex-wrap justify-center gap-2">
      {chips.map(({ key, href, icon: Icon, label, urgent }) => (
        <li key={key}>
          <Link
            href={href}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs transition-colors",
              urgent
                ? "border-warning/40 bg-warning/10 text-warning hover:bg-warning/15"
                : "border-border text-muted-foreground hover:bg-muted hover:text-foreground",
            )}
          >
            <Icon aria-hidden="true" className="h-3.5 w-3.5" />
            {label}
          </Link>
        </li>
      ))}
    </ul>
  );
}
