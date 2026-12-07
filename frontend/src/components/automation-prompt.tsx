"use client";

import { useLayoutEffect, useRef, useState } from "react";
import { Pencil } from "lucide-react";
import { useTranslations } from "next-intl";
import { MarkdownContent } from "@/components/markdown-content";

/**
 * The prompt, read as the agent's markdown while nobody edits it. A click on it (not on a link) or keyboard focus on its
 * pencil opens a tall editor that grows with the text instead of scrolling inside; leaving the editor shows the
 * markdown again. An empty prompt stays in the editor.
 */
export function AutomationPrompt({
  value,
  disabled,
  onChange,
}: {
  value: string;
  disabled: boolean;
  onChange: (prompt: string) => void;
}) {
  const t = useTranslations("automations");
  const [editing, setEditing] = useState(false);
  const editorRef = useRef<HTMLTextAreaElement | null>(null);
  const showEditor = editing || value.trim() === "";

  // ponytail: JS sizing, `field-sizing: content` once Safari and Firefox have it.
  useLayoutEffect(() => {
    const editor = editorRef.current;
    if (!editor) return;
    editor.style.height = "auto";
    editor.style.height = `${editor.scrollHeight}px`;
  }, [showEditor, value]);

  if (showEditor) {
    return (
      <div className="flex flex-col gap-1.5">
        <textarea
          ref={editorRef}
          aria-label={t("fields.prompt")}
          value={value}
          disabled={disabled}
          // Opened on purpose: the caret goes where the user wanted to write. An empty prompt shows the editor unasked.
          autoFocus={editing}
          placeholder={t("placeholders.prompt")}
          onChange={(event) => onChange(event.target.value)}
          // Typing into an empty prompt must not swap the editor for the preview on the first character.
          onFocus={() => setEditing(true)}
          onBlur={() => setEditing(false)}
          className="min-h-64 w-full resize-none overflow-hidden rounded-xl border border-border bg-surface px-5 py-4 font-mono text-[13.5px] leading-relaxed outline-none transition-colors focus:border-primary focus:ring-2 focus:ring-ring/30 disabled:cursor-not-allowed disabled:opacity-60"
        />
        <p className="text-xs text-muted-foreground">{t("detail.promptHelp")}</p>
      </div>
    );
  }

  return (
    <div
      className="relative cursor-text rounded-xl bg-surface px-5 py-4 pr-14"
      onClick={(event) => {
        if (!disabled && !(event.target as Element).closest("a")) setEditing(true);
      }}
    >
      <button
        type="button"
        aria-label={t("detail.editPrompt")}
        title={t("detail.editPrompt")}
        disabled={disabled}
        onFocus={() => setEditing(true)}
        className="absolute top-2.5 right-2.5 inline-flex h-8 w-8 items-center justify-center rounded-lg bg-inset text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
      >
        <Pencil className="h-4 w-4" aria-hidden="true" />
      </button>
      <MarkdownContent content={value} />
    </div>
  );
}
