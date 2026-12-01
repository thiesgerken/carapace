"use client";

import { Loader2, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";

import { commitSkillPreview, previewSkillUninstall, type KnowledgeSkillSources, type SkillUninstallPreview } from "@/lib/api";

import { SkillChangeError } from "./skill-install-dialog";

function message(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

/**
 * "Uninstall" for a skill from elsewhere: a confirmation that lists what goes, then one commit. An *overridden* skill
 * gets what to do first instead: the override is Nix code in skills/flake.nix, which the dry run does not edit.
 */
export function SkillUninstallButton({
  server,
  name,
  overridden,
  onUninstalled,
}: {
  server: string;
  name: string;
  overridden: boolean;
  onUninstalled: (sources: KnowledgeSkillSources) => void;
}) {
  const t = useTranslations("skills.uninstall");
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="inline-flex items-center gap-1.5 rounded-md px-2 py-1 text-xs font-medium text-destructive transition-colors hover:bg-destructive/10"
      >
        <Trash2 className="h-3.5 w-3.5" />
        {t("open")}
      </button>
      {open ? (
        <SkillUninstallDialog server={server} name={name} overridden={overridden} onClose={() => setOpen(false)} onUninstalled={onUninstalled} />
      ) : null}
    </>
  );
}

function SkillUninstallDialog({
  server,
  name,
  overridden,
  onClose,
  onUninstalled,
}: {
  server: string;
  name: string;
  overridden: boolean;
  onClose: () => void;
  onUninstalled: (sources: KnowledgeSkillSources) => void;
}) {
  const t = useTranslations("skills.uninstall");
  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const [preview, setPreview] = useState<SkillUninstallPreview | null>(null);
  const [committing, setCommitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    dialogRef.current?.showModal();
    if (overridden) return;
    let cancelled = false;
    previewSkillUninstall(server, name)
      .then((next) => !cancelled && setPreview(next))
      .catch((err) => !cancelled && setError(message(err)));
    return () => {
      cancelled = true;
    };
  }, [server, name, overridden]);

  async function confirm() {
    if (!preview) return;
    setCommitting(true);
    setError(null);
    try {
      const sources = await commitSkillPreview(server, preview.id);
      dialogRef.current?.close();
      onUninstalled(sources);
    } catch (err) {
      setError(message(err));
      setCommitting(false);
    }
  }

  return (
    <dialog
      ref={dialogRef}
      onClose={onClose}
      aria-labelledby="skill-uninstall-title"
      className="m-auto w-[min(32rem,calc(100vw-2rem))] rounded-2xl border border-border bg-background p-0 text-foreground shadow-xl backdrop:bg-black/40"
    >
      <div className="space-y-4 p-5 text-sm">
        <h2 id="skill-uninstall-title" className="text-lg font-semibold tracking-tight">
          {t.rich("title", { name, code: (chunks) => <code className="font-mono">{chunks}</code> })}
        </h2>
        {overridden ? (
          <p className="text-muted-foreground">
            {t.rich("overridden", { name, code: (chunks) => <code className="font-mono text-foreground">{chunks}</code> })}
          </p>
        ) : preview ? (
          <div className="space-y-1.5">
            <p>{t("removes")}</p>
            <ul className="list-disc space-y-0.5 pl-5 text-muted-foreground">
              <li>{t("input")}</li>
              {preview.config_entry ? <li>{t("configEntry")}</li> : null}
              {preview.directory ? <li>{t("directory", { path: preview.directory })}</li> : null}
            </ul>
          </div>
        ) : error ? null : (
          <p className="flex items-center gap-2 text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" />
            {t("checking")}
          </p>
        )}
        {error ? <SkillChangeError error={error} /> : null}
        <div className="flex justify-end gap-2 pt-1">
          <button
            type="button"
            onClick={() => dialogRef.current?.close()}
            disabled={committing}
            className="rounded-lg px-4 py-2 text-sm font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-foreground disabled:opacity-50"
          >
            {overridden ? t("close") : t("cancel")}
          </button>
          {overridden ? null : (
            <button
              type="button"
              onClick={() => void confirm()}
              disabled={!preview || committing}
              className="inline-flex items-center gap-2 rounded-lg bg-destructive px-4 py-2 text-sm font-medium text-destructive-foreground transition-colors hover:bg-destructive/90 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {committing ? <Loader2 className="h-4 w-4 animate-spin" /> : <Trash2 className="h-4 w-4" />}
              {committing ? t("uninstalling") : t("confirm")}
            </button>
          )}
        </div>
      </div>
    </dialog>
  );
}
