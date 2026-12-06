"use client";

import { useEffect, useRef } from "react";
import { Clock, Paperclip, Undo2, Zap } from "lucide-react";
import { useTranslations } from "next-intl";
import { AutomationIcon } from "@/components/automation-icon";

import type { QueuedMessage } from "@/lib/types";

/**
 * The session's queue above the composer: what waits for the agent, each message recallable, and each one
 * can be sent now, for the agent to read at its next step.
 */
export function QueueList({
  messages,
  onRecall,
  recallDisabled = false,
  onSendNow,
}: {
  messages: QueuedMessage[];
  onRecall: (id: string) => void;
  recallDisabled?: boolean;
  onSendNow?: (id: string) => void;
}) {
  const t = useTranslations("chatInput.queue");
  if (messages.length === 0) return null;
  return (
    <section aria-label={t("label")} className="mx-auto mb-2 max-w-3xl">
      <p className="mb-1 flex items-center gap-1.5 text-xs text-muted-foreground">
        <Clock className="h-3 w-3" />
        {t("title", { count: messages.length })}
      </p>
      <ul className="flex max-h-40 flex-col gap-1 overflow-y-auto">
        {messages.map((message) => (
          <li key={message.id} className="flex items-center gap-2 rounded-lg bg-inset px-2.5 py-1.5 text-xs">
            {message.trigger ? (
              <span
                title={t("run", { name: message.trigger.automation_name })}
                className="flex max-w-40 shrink-0 items-center gap-1 rounded-md bg-info/10 px-1.5 py-0.5 text-info"
              >
                <AutomationIcon icon={message.trigger.automation_icon} size={12} />
                <span className="truncate">{message.trigger.automation_name}</span>
              </span>
            ) : null}
            {message.content ? <span className="min-w-0 flex-1 truncate">{message.content}</span> : null}
            <span className={message.content ? "flex shrink-0 gap-1" : "flex min-w-0 flex-1 gap-1"}>
              {message.attachments.map((attachment) => (
                <span
                  key={attachment.path}
                  title={attachment.path}
                  className="flex items-center gap-1 rounded-md bg-background px-1.5 py-0.5"
                >
                  <Paperclip className="h-3 w-3 shrink-0" />
                  <span className="max-w-32 truncate">{attachment.name}</span>
                </span>
              ))}
            </span>
            {message.send_now ? (
              <span className="flex shrink-0 items-center gap-1 text-primary">
                <Zap className="h-3 w-3" />
                {t("sendNowPending")}
              </span>
            ) : onSendNow ? (
              <button
                type="button"
                onClick={() => onSendNow(message.id)}
                title={t("sendNow")}
                aria-label={t("sendNow")}
                className="shrink-0 rounded-md p-1 text-muted-foreground hover:bg-background hover:text-foreground"
              >
                <Zap className="h-3.5 w-3.5" />
              </button>
            ) : null}
            <button
              type="button"
              onClick={() => onRecall(message.id)}
              disabled={recallDisabled}
              title={t("recall")}
              aria-label={t("recall")}
              className="shrink-0 rounded-md p-1 text-muted-foreground hover:bg-background hover:text-foreground disabled:opacity-50"
            >
              <Undo2 className="h-3.5 w-3.5" />
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

export type RecallMode = "replace" | "append";

/** Asks where a recalled message goes when the composer already holds something. Escape cancels. */
export function RecallDialog({ onChoose }: { onChoose: (mode: RecallMode | null) => void }) {
  const t = useTranslations("chatInput.queue.recallDialog");
  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const appendRef = useRef<HTMLButtonElement | null>(null);

  // React's autoFocus fires before showModal() opens the dialog, and opening focuses the first button.
  useEffect(() => {
    dialogRef.current?.showModal();
    appendRef.current?.focus();
  }, []);

  return (
    <dialog
      ref={dialogRef}
      onClose={() => onChoose(null)}
      aria-labelledby="recall-dialog-title"
      className="m-auto w-[min(26rem,calc(100vw-2rem))] rounded-2xl border border-border bg-background p-5 text-foreground shadow-xl backdrop:bg-black/40"
    >
      <h2 id="recall-dialog-title" className="text-sm font-medium">{t("title")}</h2>
      <p className="mt-1.5 text-sm text-muted-foreground">{t("description")}</p>
      <div className="mt-4 flex justify-end gap-2">
        <button type="button" onClick={() => onChoose(null)} className="rounded-lg px-3 py-1.5 text-sm text-muted-foreground hover:bg-inset">
          {t("cancel")}
        </button>
        <button type="button" onClick={() => onChoose("replace")} className="rounded-lg px-3 py-1.5 text-sm hover:bg-inset">
          {t("replace")}
        </button>
        <button
          type="button"
          ref={appendRef}
          onClick={() => onChoose("append")}
          className="rounded-lg bg-primary px-3 py-1.5 text-sm text-primary-foreground hover:bg-primary/90"
        >
          {t("append")}
        </button>
      </div>
    </dialog>
  );
}
