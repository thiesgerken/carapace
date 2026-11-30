"use client";

import { Check, Copy } from "lucide-react";
import { useTranslations } from "next-intl";
import { useEffect, useState } from "react";

import type { KnowledgeSkillOriginLink } from "@/lib/api";

/**
 * Where a skill comes from: a short link to its source where the server knows a URL (host/owner/repo, then its
 * directory and a branch or tag it names), else the flake reference as written. The full reference is in the
 * tooltip and one click away on the clipboard.
 */
export function SkillOrigin({ origin, link }: { origin: string; link: KnowledgeSkillOriginLink | null }) {
  const t = useTranslations("skills.originLink");
  if (link === null) return <code className="break-all font-mono">{origin}</code>;
  return (
    <span className="inline-flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5">
      <a
        href={link.url}
        target="_blank"
        rel="noreferrer"
        title={origin}
        className="break-all font-mono text-foreground underline-offset-2 hover:underline"
      >
        {link.label}
      </a>
      {link.dir ? <span className="break-all font-mono text-muted-foreground">· {link.dir}</span> : null}
      {link.ref ? (
        <span className="rounded bg-muted px-1.5 font-mono text-[11px] text-muted-foreground" title={t("ref")}>
          {link.ref}
        </span>
      ) : null}
      <CopyOrigin origin={origin} />
    </span>
  );
}

function CopyOrigin({ origin }: { origin: string }) {
  const t = useTranslations("skills.originLink");
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!copied) return;
    const timer = window.setTimeout(() => setCopied(false), 2000);
    return () => window.clearTimeout(timer);
  }, [copied]);

  async function copy(): Promise<void> {
    try {
      await navigator.clipboard.writeText(origin);
      setCopied(true);
    } catch {
      // Clipboard denied (insecure origin, or the user said no): the reference is still in the tooltip.
    }
  }

  const label = copied ? t("copied") : t("copy", { origin });
  return (
    <button
      type="button"
      onClick={() => void copy()}
      title={label}
      aria-label={label}
      className="rounded p-0.5 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
    >
      {copied ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
    </button>
  );
}
