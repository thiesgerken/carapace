"use client";

import { BookText, Download, KeyRound, Loader2, Puzzle, SlidersHorizontal, Terminal } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { useTranslations } from "next-intl";

import { MarkdownContent } from "@/components/markdown-content";
import { commitSkillPreview, previewSkillInstall, type KnowledgeSkillSources, type SkillCommandPreview, type SkillInstallPreview } from "@/lib/api";
import { defaultSkillName, toFlakeRef } from "@/lib/flake-refs";

import { SkillIcon } from "./skill-icon";

function message(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

/** A failed dry run answers with the end of the builder's log: kept as it is, scrollable. */
export function SkillChangeError({ error }: { error: string }) {
  return (
    <pre role="alert" className="max-h-60 overflow-auto whitespace-pre-wrap break-words rounded-md bg-destructive/10 p-2 font-mono text-xs text-destructive">
      {error}
    </pre>
  );
}

/**
 * Installing a skill by flake reference: the reference (or a forge URL, converted as typed) and its name, then the
 * builder's dry run to review, then the commit. *onInstalled* gets the skill list after it. A catalog's row passes
 * its reference and name as *initialRef* and *initialName*.
 */
export function SkillInstallDialog({
  server,
  initialRef = "",
  initialName = null,
  onClose,
  onInstalled,
}: {
  server: string;
  initialRef?: string;
  initialName?: string | null;
  onClose: () => void;
  onInstalled: (sources: KnowledgeSkillSources, preview: SkillInstallPreview) => void;
}) {
  const t = useTranslations("skills.install");
  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const [input, setInput] = useState(initialRef);
  // Null follows the name the reference suggests, until the user types one.
  const [typedName, setTypedName] = useState<string | null>(initialName);
  const [preview, setPreview] = useState<SkillInstallPreview | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    dialogRef.current?.showModal();
  }, []);

  const ref = toFlakeRef(input);
  const name = typedName ?? defaultSkillName(ref) ?? "";

  async function runPreview(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      setPreview(await previewSkillInstall(server, ref, name));
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  }

  function back() {
    setPreview(null);
    setError(null);
  }

  async function install() {
    if (!preview) return;
    setBusy(true);
    setError(null);
    try {
      onInstalled(await commitSkillPreview(server, preview.id), preview);
      dialogRef.current?.close();
    } catch (err) {
      setError(message(err));
      setBusy(false);
    }
  }

  const inputClass =
    "w-full rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50";
  return (
    <dialog
      ref={dialogRef}
      onClose={onClose}
      aria-labelledby="skill-install-title"
      className="m-auto max-h-[calc(100vh-2rem)] w-[min(40rem,calc(100vw-2rem))] overflow-y-auto rounded-2xl border border-border bg-background p-0 text-foreground shadow-xl backdrop:bg-black/40"
    >
      <div className="space-y-4 p-5">
        <h2 id="skill-install-title" className="text-lg font-semibold tracking-tight">{t("title")}</h2>

        {preview ? (
          <SkillInstallReview preview={preview} />
        ) : (
          <form id="skill-install-form" onSubmit={runPreview} className="space-y-3 text-sm">
            <label className="block space-y-1">
              <span className="text-xs font-medium text-muted-foreground">{t("ref")}</span>
              <input
                value={input}
                onChange={(event) => setInput(event.target.value)}
                disabled={busy}
                autoFocus
                spellCheck={false}
                className={inputClass}
                placeholder="github:owner/repo?dir=skills/name"
              />
              {ref && ref !== input.trim() ? (
                <span className="block break-all text-xs text-muted-foreground">
                  {t.rich("converted", { ref, code: (chunks) => <code className="font-mono text-foreground">{chunks}</code> })}
                </span>
              ) : (
                <span className="block text-xs text-muted-foreground">{t("refHint")}</span>
              )}
            </label>
            <label className="block space-y-1">
              <span className="text-xs font-medium text-muted-foreground">{t("name")}</span>
              <input
                value={name}
                onChange={(event) => setTypedName(event.target.value)}
                disabled={busy}
                spellCheck={false}
                pattern="[A-Za-z_][A-Za-z0-9_'\-]*"
                className={inputClass}
              />
              <span className="block text-xs text-muted-foreground">{t("nameHint")}</span>
            </label>
          </form>
        )}

        {error ? <SkillChangeError error={error} /> : null}

        <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
          {busy && !preview ? (
            <span className="mr-auto inline-flex items-center gap-2 text-xs text-muted-foreground">
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
              {t("previewing")}
            </span>
          ) : null}
          <button
            type="button"
            onClick={() => (preview ? back() : dialogRef.current?.close())}
            disabled={busy && preview !== null}
            className="rounded-lg px-4 py-2 text-sm font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-foreground disabled:opacity-50"
          >
            {preview ? t("back") : t("cancel")}
          </button>
          {preview ? (
            <button
              type="button"
              onClick={() => void install()}
              disabled={busy}
              className="inline-flex items-center gap-2 rounded-lg bg-primary px-4 py-2 text-sm font-medium text-primary-foreground transition-colors hover:bg-primary/90 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Download className="h-4 w-4" />}
              {busy ? t("installing") : t("install")}
            </button>
          ) : (
            <button
              type="submit"
              form="skill-install-form"
              disabled={busy || !ref || !name}
              className="inline-flex items-center gap-2 rounded-lg bg-primary px-4 py-2 text-sm font-medium text-primary-foreground transition-colors hover:bg-primary/90 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {t("preview")}
            </button>
          )}
        </div>
      </div>
    </dialog>
  );
}

function ReviewSection({ icon, title, children }: { icon: ReactNode; title: string; children: ReactNode }) {
  return (
    <section className="space-y-1.5">
      <h3 className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
        {icon}
        {title}
      </h3>
      {children}
    </section>
  );
}

/** What the dry run says the skill would bring: its card, what its commands reach, what it asks to be configured, SKILL.md. */
function SkillInstallReview({ preview }: { preview: SkillInstallPreview }) {
  const t = useTranslations("skills.install");
  const { skill } = preview;
  const commands = Object.entries(skill.commands);
  const credentials = Object.entries(skill.credentials);
  const settings = Object.entries(skill.settings);
  return (
    <div className="space-y-4 text-sm">
      <div className="rounded-lg bg-surface p-3">
        <div className="flex items-center gap-2">
          {skill.icon ? (
            <SkillIcon icon={skill.icon} className="h-5 w-5 text-lg text-accent-foreground/70" />
          ) : (
            <Puzzle className="h-4 w-4 shrink-0 text-accent-foreground/70" />
          )}
          <span className="break-all font-mono font-semibold">{preview.name}</span>
        </div>
        <p className="mt-1 text-muted-foreground">{skill.description}</p>
      </div>
      <p className="text-xs text-muted-foreground">{t("review")}</p>
      {preview.missing_settings.length ? (
        <p className="rounded-md bg-warning/10 px-3 py-2 text-xs text-warning">
          {t("installedOff", { settings: preview.missing_settings.join(", ") })}
        </p>
      ) : null}

      <ReviewSection icon={<Terminal className="h-3.5 w-3.5" />} title={t("commands")}>
        {commands.length ? (
          <ul className="space-y-1.5">
            {commands.map(([command, declared]) => (
              <li key={command} className="flex min-w-0 flex-col gap-0.5">
                <code className="break-all font-mono text-xs font-semibold">{command}</code>
                <span className="break-words text-xs text-muted-foreground">{declared.description}</span>
                <CommandNeeds command={declared} />
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-xs text-muted-foreground">{t("noCommands")}</p>
        )}
      </ReviewSection>

      {credentials.length ? (
        <ReviewSection icon={<KeyRound className="h-3.5 w-3.5" />} title={t("credentials")}>
          <ul className="space-y-1">
            {credentials.map(([slot, declared]) => (
              <li key={slot} className="text-xs">
                <code className="font-mono font-semibold">{slot}</code>
                <span className="text-muted-foreground"> · {declared.type}{declared.description ? ` · ${declared.description}` : ""}</span>
              </li>
            ))}
          </ul>
          <p className="text-xs text-muted-foreground">{t("credentialsHint")}</p>
        </ReviewSection>
      ) : null}

      {settings.length ? (
        <ReviewSection icon={<SlidersHorizontal className="h-3.5 w-3.5" />} title={t("settings")}>
          <ul className="space-y-1">
            {settings.map(([setting, declared]) => (
              <li key={setting} className="text-xs">
                <code className="font-mono font-semibold">{setting}</code>
                <span className="text-muted-foreground">
                  {" · "}
                  {declared.default === null ? (
                    <span className="text-warning">{t("required")}</span>
                  ) : (
                    t("default", { value: JSON.stringify(declared.default) })
                  )}
                  {declared.description ? ` · ${declared.description}` : ""}
                </span>
              </li>
            ))}
          </ul>
        </ReviewSection>
      ) : null}

      <ReviewSection icon={<BookText className="h-3.5 w-3.5" />} title="SKILL.md">
        {preview.skill_md ? (
          <div className="max-h-80 overflow-y-auto rounded-md bg-inset p-3">
            <MarkdownContent content={preview.skill_md} />
          </div>
        ) : (
          <p className="text-xs text-muted-foreground">{t("noSkillMd")}</p>
        )}
      </ReviewSection>
    </div>
  );
}

function CommandNeeds({ command }: { command: SkillCommandPreview }) {
  const t = useTranslations("skills.install");
  const line = "break-all font-mono text-[11px] text-muted-foreground";
  if (!command.needs) return <span className={line}>{t("dependsOn", { settings: command.depends_on.join(", ") })}</span>;
  const reached = [...command.needs.domains, ...command.needs.tunnels];
  const slots = [...command.needs.credentials, ...command.needs.oauth];
  return (
    <>
      {reached.length ? <span className={line}>{t("reaches", { domains: reached.join(", ") })}</span> : null}
      {slots.length ? <span className={line}>{t("uses", { slots: slots.join(", ") })}</span> : null}
    </>
  );
}
