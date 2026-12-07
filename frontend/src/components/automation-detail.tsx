"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";
import {
  Archive,
  ArrowLeft,
  BookOpen,
  Bot,
  Brain,
  BrainCircuit,
  Check,
  ChevronDown,
  Clock,
  EyeOff,
  Loader2,
  Play,
  Plus,
  ShieldOff,
  Trash2,
  X,
  Zap,
  type LucideIcon,
} from "lucide-react";
import { useTranslations } from "next-intl";
import type { AutomationRunListener } from "@/components/app-shell-context";
import { automationHref } from "@/components/automation-card";
import { AutomationIcon } from "@/components/automation-icon";
import { AutomationPrompt } from "@/components/automation-prompt";
import { AutomationRunHistory } from "@/components/automation-run-history";
import { useMinuteClock } from "@/components/automations-overview";
import { useAppLocale } from "@/components/locale-provider";
import { ModelPicker, withSelectedModelOption } from "@/components/model-picker";
import { SwitchTrack } from "@/components/switch-row";
import { useDismiss } from "@/hooks/use-dismiss";
import { useOwnerSessions } from "@/hooks/use-owner-sessions";
import {
  type AvailableModelInfo,
  createAutomation,
  deleteAutomation,
  fetchModels,
  runAutomation,
  updateAutomation,
} from "@/lib/api";
import {
  automationProblem,
  availableTimeZones,
  browserTimeZone,
  createEmptyAutomation,
  createEmptyTrigger,
  CRON_EXAMPLE_EXPRESSIONS,
  cronText,
  definitionOf,
  draftFields,
  forSessionMode,
  hasUnsavedDraft,
  normalizeAutomationDraft,
  toKebabCaseId,
} from "@/lib/automations";
import { isSingleEmoji } from "@/lib/emoji";
import { formatUpcomingTime } from "@/lib/format-time";
import type { Automation, AutomationCronTrigger, AutomationDefinition, SessionInfo } from "@/lib/types";
import { cn } from "@/lib/utils";

/** Chats offered for the persistent session; any other one can still be entered by its id. */
const ASSIGNABLE_CHATS = 50;

const inputClass =
  "w-full rounded-lg border border-border bg-background px-2.5 py-1.5 text-sm outline-none transition-colors focus:border-ring focus:ring-2 focus:ring-ring/30 disabled:cursor-not-allowed disabled:opacity-60";

/** The quiet buttons of the header: Run now and its menu. */
const QUIET_BUTTON =
  "inline-flex h-9 items-center bg-inset text-sm font-medium transition-colors hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50";

const MENU = "absolute right-0 top-full z-20 mt-1 w-52 rounded-lg border border-border bg-background p-1 shadow-lg";
const MENU_ITEM =
  "flex w-full items-center gap-2.5 rounded-md px-2.5 py-2 text-left text-sm transition-colors hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

type InstantField =
  | "enabled"
  | "icon"
  | "private"
  | "ask_mode"
  | "yolo_mode"
  | "unattended"
  | "archive_previous_sessions"
  | "start_in_background"
  | "agent_model_name"
  | "sentinel_model_name"
  | "title_model_name"
  | "memory_enabled"
  | "memory_context";

type ModelField = "agent_model_name" | "sentinel_model_name" | "title_model_name";

/** What the icon field accepts: nothing, or one emoji. */
function isIconValue(value: string): boolean {
  return value === "" || isSingleEmoji(value);
}

/**
 * An automation's own page: when it runs, what it does and where, with its runs beside them on a wide screen and below
 * them on a narrow one. Name, trigger, prompt and the persistent session are a draft with a save button; switches,
 * selects and the icon save at once and show what the server has, so a failed one leaves nothing behind. A new
 * automation is all draft until its first save creates it.
 */
export function AutomationDetail({
  server,
  token,
  automation,
  subscribeAutomationRuns,
  onSaved,
  onDeleted,
}: {
  server: string;
  token: string;
  /** Null for a new automation. */
  automation: Automation | null;
  subscribeAutomationRuns: (listener: AutomationRunListener) => () => void;
  onSaved: (automation: Automation) => void;
  onDeleted: (automationId: string) => void;
}) {
  const t = useTranslations("automations");
  const tRoot = useTranslations();
  const router = useRouter();
  const { locale } = useAppLocale();
  const now = useMinuteClock();
  const isNew = automation === null;
  const [draft, setDraft] = useState<AutomationDefinition>(() => (automation ? definitionOf(automation) : createEmptyAutomation()));
  const [idFromName, setIdFromName] = useState(isNew);
  const [pending, setPending] = useState<"save" | "run" | "delete" | InstantField | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [runNotice, setRunNotice] = useState<string | null>(null);
  const [runDialogOpen, setRunDialogOpen] = useState(false);
  const [models, setModels] = useState<AvailableModelInfo[]>([]);
  const [detectedTimeZone] = useState(browserTimeZone);

  useEffect(() => {
    let cancelled = false;
    fetchModels(server, token)
      .then((entries) => {
        if (!cancelled) setModels(entries);
      })
      .catch(() => {
        // Without the list the pickers still offer the default and the current value.
      });
    return () => {
      cancelled = true;
    };
  }, [server, token]);

  const ownedSessions = useOwnerSessions(
    server,
    token,
    automation ? { kind: "automation", id: automation.id } : undefined,
    { limit: ASSIGNABLE_CHATS, includeArchived: false },
  );
  const unownedChats = useOwnerSessions(server, token, null, { limit: ASSIGNABLE_CHATS, includeArchived: false });
  const assignableSessions = useMemo(
    () => [...unownedChats.sessions, ...ownedSessions.sessions].filter((session) => !session.attributes.unattended),
    [ownedSessions.sessions, unownedChats.sessions],
  );

  const saved = automation ? definitionOf(automation) : null;
  /** Where the instant controls read from: the server's definition, or the draft of a new automation. */
  const base = saved ?? draft;
  /** What Save sends. */
  const toSave = normalizeAutomationDraft(forSessionMode(saved ? { ...saved, ...draftFields(draft) } : draft));
  const dirty = saved === null || hasUnsavedDraft(draft, saved);
  const problem = automationProblem(toSave);
  const persistent = draft.persistent_session_id != null;
  // The new-session options follow the saved mode: against a persistent definition they could not be saved.
  const freshSession = base.persistent_session_id == null;
  const showSessionOptions = !persistent && freshSession;
  const busy = pending !== null;
  const saving = busy && pending !== "run" && pending !== "delete";

  function problemText(found: NonNullable<ReturnType<typeof automationProblem>>): string {
    return t(`validation.${found.key}`, found.values);
  }

  async function attempt(kind: NonNullable<typeof pending>, action: () => Promise<void>, failure: string): Promise<void> {
    setPending(kind);
    setError(null);
    setRunNotice(null);
    try {
      await action();
    } catch (actionError) {
      setError(actionError instanceof Error ? actionError.message : failure);
    } finally {
      setPending(null);
    }
  }

  /** Saves *patch* at once on top of what the server has; the controls show the answer, nothing is kept locally. */
  function saveNow(field: InstantField, patch: Partial<AutomationDefinition>): void {
    if (!automation) {
      setDraft((current) => ({ ...current, ...patch }));
      return;
    }
    const next = normalizeAutomationDraft({ ...definitionOf(automation), ...patch });
    const found = automationProblem(next);
    if (found) {
      setError(problemText(found));
      return;
    }
    void attempt(field, async () => {
      onSaved(await updateAutomation(server, token, automation.id, next));
    }, t("errors.save"));
  }

  function save(): void {
    if (problem) {
      setError(problemText(problem));
      return;
    }
    void attempt("save", async () => {
      const answer = automation
        ? await updateAutomation(server, token, automation.id, toSave)
        : await createAutomation(server, token, toSave);
      onSaved(answer);
      setDraft(definitionOf(answer));
      if (isNew) router.replace(automationHref(answer.id));
    }, t("errors.save"));
  }

  function remove(): void {
    if (!automation || !window.confirm(t("confirmDelete", { name: automation.name }))) return;
    void attempt("delete", async () => {
      await deleteAutomation(server, token, automation.id);
      onDeleted(automation.id);
      router.push("/automations");
    }, t("errors.delete"));
  }

  function run(data?: string): void {
    if (!automation) return;
    void attempt("run", async () => {
      const result = await runAutomation(server, token, automation.id, data);
      setRunNotice(t(result.outcome === "queued" ? "notices.runQueued" : "notices.runStarted"));
    }, t("errors.run"));
  }

  function toggleSessionOption(key: "private" | "ask_mode" | "yolo_mode" | "unattended"): void {
    const on = !base[key];
    // Read-only and YOLO exclude each other.
    if (key === "ask_mode") saveNow(key, { ask_mode: on, yolo_mode: on ? false : base.yolo_mode });
    else if (key === "yolo_mode") saveNow(key, { yolo_mode: on, ask_mode: on ? false : base.ask_mode });
    else saveNow(key, { [key]: on });
  }

  function setIcon(value: string): void {
    const icon = value.trim() || null;
    if (icon !== base.icon) saveNow("icon", { icon });
  }

  const modelRow = (field: ModelField, label: string) => (
    <label className="flex items-center gap-2.5 text-sm text-muted-foreground">
      <span className="w-16 shrink-0">{label}</span>
      <span className="min-w-0 flex-1 text-foreground">
        <ModelPicker
          value={base[field] ?? null}
          entries={withSelectedModelOption(models, base[field])}
          onChange={(value) => saveNow(field, { [field]: value })}
          disabled={busy}
          defaultLabel={tRoot("commandResult.models.default")}
        />
      </span>
    </label>
  );

  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <div className="flex min-h-full flex-col xl:flex-row">
        <div className="min-w-0 xl:flex-1">
          <div className="mx-auto flex max-w-[50rem] flex-col gap-7 px-5 pt-5 pb-10 sm:px-8 sm:pt-6 xl:pb-14">
            <header className="flex flex-col gap-3.5">
              <Link
                href="/automations"
                className="inline-flex w-fit items-center gap-1.5 rounded-sm text-sm text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                <ArrowLeft className="h-4 w-4" aria-hidden="true" />
                {t("detail.back")}
              </Link>
              <div className="flex flex-wrap items-center gap-x-3 gap-y-3">
                {/* On a phone the menu stays beside the name and the other controls take the next line. */}
                <div className="flex min-w-0 flex-1 basis-[calc(100%-3rem)] items-center gap-3 sm:basis-64">
                  <IconPicker icon={base.icon ?? null} disabled={busy} onChange={setIcon} />
                  <div className="min-w-0 flex-1">
                    <h1 className="min-w-0">
                      <input
                        aria-label={t("fields.name")}
                        value={draft.name}
                        disabled={busy}
                        placeholder={t("placeholders.name")}
                        onChange={(event) => {
                          const name = event.target.value;
                          setDraft((current) => ({ ...current, name, ...(idFromName ? { id: toKebabCaseId(name) } : {}) }));
                        }}
                        className="-mx-1.5 w-[calc(100%+0.75rem)] truncate rounded-md bg-transparent px-1.5 text-2xl font-semibold tracking-tight outline-none transition-colors placeholder:text-muted-foreground/60 hover:bg-surface focus:bg-surface focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-60"
                      />
                    </h1>
                    {automation ? (
                      <p className="truncate font-mono text-xs text-muted-foreground">{automation.id}</p>
                    ) : (
                      <input
                        aria-label={t("fields.automationId")}
                        value={draft.id}
                        disabled={busy}
                        placeholder={t("placeholders.automationId")}
                        onChange={(event) => {
                          setIdFromName(false);
                          setDraft((current) => ({ ...current, id: event.target.value }));
                        }}
                        className="-mx-1.5 w-[calc(100%+0.75rem)] rounded-md bg-transparent px-1.5 font-mono text-xs text-muted-foreground outline-none transition-colors hover:bg-surface focus:bg-surface focus-visible:ring-2 focus-visible:ring-ring"
                      />
                    )}
                  </div>
                </div>
                <div className="order-2 flex flex-wrap items-center gap-3 sm:order-none">
                  {dirty ? (
                    <>
                      {isNew ? null : <span className="text-sm whitespace-nowrap text-muted-foreground">{t("detail.unsaved")}</span>}
                      <button
                        type="button"
                        disabled={busy}
                        onClick={save}
                        className="inline-flex h-9 items-center gap-2 rounded-lg bg-primary px-4 text-sm font-semibold text-primary-foreground transition-colors hover:bg-primary/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 disabled:opacity-50"
                      >
                        {pending === "save" ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" /> : null}
                        {isNew ? t("actions.create") : t("actions.save")}
                      </button>
                    </>
                  ) : (
                    <span role="status" className="inline-flex items-center gap-1.5 text-sm whitespace-nowrap text-muted-foreground">
                      {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" /> : <Check className="h-3.5 w-3.5" aria-hidden="true" />}
                      {saving ? t("detail.saving") : t("detail.saved")}
                    </span>
                  )}
                  {automation ? (
                    <>
                      <button
                        type="button"
                        role="switch"
                        aria-checked={base.enabled}
                        disabled={busy}
                        onClick={() => saveNow("enabled", { enabled: !base.enabled })}
                        className="ml-1 inline-flex items-center gap-2 rounded-lg px-1 text-sm text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
                      >
                        {t("fields.enabled")}
                        <SwitchTrack checked={base.enabled} small />
                      </button>
                      <RunButton disabled={busy} running={pending === "run"} onRun={() => run()} onRunWithInput={() => setRunDialogOpen(true)} />
                    </>
                  ) : null}
                </div>
                {automation ? <DetailMenu disabled={busy} onDelete={remove} /> : null}
              </div>
              {error ? (
                <p role="alert" className="rounded-lg bg-destructive/10 px-3 py-2 text-sm text-destructive">
                  {error}
                </p>
              ) : dirty && problem && !isNew ? (
                <p className="text-sm text-destructive">{problemText(problem)}</p>
              ) : runNotice ? (
                <p role="status" className="text-sm text-muted-foreground">
                  {runNotice}
                </p>
              ) : null}
            </header>

            <Section
              title={t("detail.sections.when")}
              action={
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => setDraft((current) => ({ ...current, triggers: [...current.triggers, createEmptyTrigger(detectedTimeZone)] }))}
                  className="inline-flex items-center gap-1.5 rounded-lg px-2 py-1 text-sm text-primary transition-colors hover:bg-primary/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
                >
                  <Plus className="h-4 w-4" aria-hidden="true" />
                  {t("actions.addTrigger")}
                </button>
              }
            >
              <TriggerEditor
                triggers={draft.triggers}
                defaultTimeZone={detectedTimeZone}
                disabled={busy}
                timeZones={availableTimeZones([detectedTimeZone, ...draft.triggers.map((trigger) => trigger.timezone)])}
                onChange={(triggers) => setDraft((current) => ({ ...current, triggers }))}
              />
              {automation ? (
                <p className="text-sm text-muted-foreground">
                  {t("card.nextRun")}{" "}
                  <span className="text-foreground">
                    {!automation.enabled
                      ? t("paused")
                      : automation.summary.next_run_at
                        ? formatUpcomingTime(automation.summary.next_run_at, locale, now)
                        : t("card.onDemand")}
                  </span>
                </p>
              ) : null}
            </Section>

            <Section title={t("detail.sections.do")}>
              <AutomationPrompt value={draft.prompt} disabled={busy} onChange={(prompt) => setDraft((current) => ({ ...current, prompt }))} />
            </Section>

            <Section title={t("detail.sections.where")}>
              <div className="grid items-start gap-3 md:grid-cols-2">
                <div className="flex flex-col gap-3">
                  <Group title={t("detail.sections.session")}>
                    <div role="group" aria-label={t("detail.sessionMode")} className="flex rounded-lg bg-background p-[3px]">
                      {[false, true].map((mode) => (
                        <button
                          key={String(mode)}
                          type="button"
                          aria-pressed={persistent === mode}
                          disabled={busy || (mode && base.unattended)}
                          title={mode && base.unattended ? t("fields.persistentSessionDisabled") : undefined}
                          onClick={() => setDraft((current) => ({ ...current, persistent_session_id: mode ? (current.persistent_session_id ?? "") : null }))}
                          className={cn(
                            "min-h-[30px] flex-1 rounded-md px-2.5 py-1 text-[13px] leading-tight text-balance transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50",
                            persistent === mode ? "bg-muted font-medium text-foreground" : "text-muted-foreground hover:text-foreground",
                          )}
                        >
                          {mode ? t("fields.persistentSession") : t("detail.freshSession")}
                        </button>
                      ))}
                    </div>
                    {persistent ? (
                      <PersistentSessionField
                        value={draft.persistent_session_id ?? ""}
                        sessions={assignableSessions}
                        disabled={busy}
                        onChange={(persistentSessionId) => setDraft((current) => ({ ...current, persistent_session_id: persistentSessionId }))}
                      />
                    ) : freshSession ? (
                      <>
                        <OptionSwitch icon={EyeOff} label={t("fields.startInBackground")} help={t("fields.startInBackgroundHelp")} checked={base.start_in_background} disabled={busy} onChange={(on) => saveNow("start_in_background", { start_in_background: on })} />
                        <OptionSwitch icon={Archive} label={t("fields.archivePreviousSessions")} help={t("fields.archivePreviousSessionsHelp")} checked={base.archive_previous_sessions} disabled={busy} onChange={(on) => saveNow("archive_previous_sessions", { archive_previous_sessions: on })} />
                      </>
                    ) : (
                      <p className="text-xs text-muted-foreground">{t("detail.saveForSessionOptions")}</p>
                    )}
                  </Group>
                  {showSessionOptions ? (
                    <Group title={t("fields.models")}>
                      {modelRow("agent_model_name", t("fields.agentModel"))}
                      {modelRow("sentinel_model_name", t("fields.sentinelModel"))}
                      {modelRow("title_model_name", t("fields.titleModel"))}
                    </Group>
                  ) : null}
                </div>
                <div className="flex flex-col gap-3">
                  {showSessionOptions ? (
                    <Group title={t("detail.sections.behaviour")}>
                      <OptionSwitch icon={BookOpen} label={tRoot("newSessionButton.private.enabledTitle")} help={tRoot("newSessionButton.private.enabledDescription")} checked={base.private} disabled={busy} onChange={() => toggleSessionOption("private")} />
                      <OptionSwitch icon={ShieldOff} label={tRoot("newSessionButton.ask.enabledTitle")} help={tRoot("newSessionButton.ask.enabledDescription")} checked={base.ask_mode} disabled={busy} onChange={() => toggleSessionOption("ask_mode")} />
                      <OptionSwitch icon={Zap} label={tRoot("newSessionButton.yolo.enabledTitle")} help={tRoot("newSessionButton.yolo.enabledDescription")} hint={t("detail.yoloHint")} checked={base.yolo_mode} disabled={busy} onChange={() => toggleSessionOption("yolo_mode")} />
                      <OptionSwitch icon={Bot} label={tRoot("newSessionButton.unattended.enabledTitle")} help={tRoot("newSessionButton.unattended.enabledDescription")} hint={t("detail.unattendedHint")} checked={base.unattended} disabled={busy} onChange={() => toggleSessionOption("unattended")} />
                    </Group>
                  ) : null}
                  {/* In both modes: the automation's own sessions, persistent or not, follow these flags. */}
                  <Group title={t("detail.sections.memory")}>
                    <OptionSwitch icon={Brain} label={t("fields.memoryEnabled")} help={t("fields.memoryEnabledHelp")} checked={base.memory_enabled} disabled={busy} onChange={(on) => saveNow("memory_enabled", { memory_enabled: on })} />
                    <OptionSwitch icon={BrainCircuit} label={t("fields.memoryContext")} help={t("fields.memoryContextHelp")} hint={t("detail.memoryContextHint")} checked={base.memory_context} disabled={busy} onChange={(on) => saveNow("memory_context", { memory_context: on })} />
                  </Group>
                </div>
              </div>
            </Section>
          </div>
        </div>
        {automation ? (
          <aside className="px-5 pb-14 sm:px-8 xl:w-[23.75rem] xl:shrink-0 xl:bg-surface xl:px-5 xl:pt-6">
            <div className="mx-auto max-w-[50rem] xl:max-w-none">
              <AutomationRunHistory server={server} token={token} automation={automation} now={now} subscribeAutomationRuns={subscribeAutomationRuns} />
            </div>
          </aside>
        ) : null}
      </div>
      {runDialogOpen ? (
        <RunWithInputDialog
          onClose={() => setRunDialogOpen(false)}
          onRun={(data) => run(data)}
        />
      ) : null}
    </div>
  );
}

function Section({ title, action, children }: { title: string; action?: ReactNode; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-2.5">
      <div className="flex min-h-8 items-center gap-2">
        <h2 className="flex-1 text-[15px] font-semibold">{title}</h2>
        {action}
      </div>
      {children}
    </section>
  );
}

/** A group of options in an inset block of its own. */
function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-2.5 rounded-xl bg-inset px-3.5 pt-3 pb-3.5">
      <h3 className="text-[13px] font-semibold">{title}</h3>
      {children}
    </section>
  );
}

/**
 * A switch as one quiet row. The explanation is its tooltip; an option that lowers a safeguard or costs tokens says so
 * in a muted *hint* below its label, so its switch keeps the colour of every other one.
 */
function OptionSwitch({
  icon: Icon,
  label,
  help,
  hint,
  checked,
  disabled,
  onChange,
}: {
  icon: LucideIcon;
  label: string;
  help: string;
  hint?: string;
  checked: boolean;
  disabled: boolean;
  onChange: (checked: boolean) => void;
}) {
  const hintId = useId();
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      aria-describedby={hint ? hintId : undefined}
      title={help}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className="-mx-1.5 flex min-h-[30px] items-center gap-2.5 rounded-md px-1.5 text-left text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-60"
    >
      <Icon className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
      <span className="flex min-w-0 flex-1 flex-col">
        <span>{label}</span>
        {hint ? <span id={hintId} className="text-xs text-muted-foreground">{hint}</span> : null}
      </span>
      <SwitchTrack checked={checked} small />
    </button>
  );
}

/** The icon as a button beside the name; it opens a field for one emoji, which saves at once once it is one. */
function IconPicker({ icon, disabled, onChange }: { icon: string | null; disabled: boolean; onChange: (icon: string) => void }) {
  const t = useTranslations("automations");
  const rootRef = useRef<HTMLDivElement | null>(null);
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState(icon ?? "");
  const invalid = !isIconValue(value.trim());
  useDismiss(rootRef, open, () => setOpen(false));
  return (
    <div ref={rootRef} className="relative shrink-0">
      <button
        type="button"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={t("detail.changeIcon")}
        title={t("detail.changeIcon")}
        onClick={() => {
          // What the server has, not what was typed and refused before.
          setValue(icon ?? "");
          setOpen((current) => !current);
        }}
        className="inline-flex h-11 w-11 items-center justify-center rounded-xl bg-inset text-foreground transition-colors hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <AutomationIcon icon={icon} size={22} />
      </button>
      {open ? (
        <div role="dialog" aria-label={t("fields.icon")} className="absolute left-0 top-full z-20 mt-1 flex w-64 flex-col gap-1.5 rounded-lg border border-border bg-background p-3 shadow-lg">
          <label className="flex flex-col gap-1.5 text-xs text-muted-foreground">
            {t("fields.icon")}
            <input
              value={value}
              disabled={disabled}
              autoFocus
              placeholder="📬"
              aria-invalid={invalid}
              onChange={(event) => {
                setValue(event.target.value);
                if (isIconValue(event.target.value.trim())) onChange(event.target.value);
              }}
              onKeyDown={(event) => {
                if (event.key === "Enter" || event.key === "Escape") setOpen(false);
              }}
              className={cn(inputClass, "text-center text-lg leading-none", invalid && "border-destructive")}
            />
          </label>
          <p className="text-xs text-muted-foreground">{t("detail.iconHelp")}</p>
        </div>
      ) : null}
    </div>
  );
}

/** Run now, with a menu beside it that runs with an input. */
function RunButton({ disabled, running, onRun, onRunWithInput }: { disabled: boolean; running: boolean; onRun: () => void; onRunWithInput: () => void }) {
  const t = useTranslations("automations");
  const rootRef = useRef<HTMLDivElement | null>(null);
  const [open, setOpen] = useState(false);
  useDismiss(rootRef, open, () => setOpen(false));
  return (
    <div ref={rootRef} className="relative flex gap-px">
      <button type="button" disabled={disabled} onClick={onRun} className={cn(QUIET_BUTTON, "gap-2 rounded-l-lg pr-3 pl-3.5")}>
        {running ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" /> : <Play className="h-4 w-4" aria-hidden="true" />}
        {t("actions.runNow")}
      </button>
      <button
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={t("actions.runOptions")}
        title={t("actions.runOptions")}
        disabled={disabled}
        onClick={() => setOpen((current) => !current)}
        className={cn(QUIET_BUTTON, "w-8 justify-center rounded-r-lg text-muted-foreground", open && "bg-muted")}
      >
        <ChevronDown className="h-4 w-4" aria-hidden="true" />
      </button>
      {open ? (
        <div role="menu" className={MENU}>
          <button
            type="button"
            role="menuitem"
            onClick={() => {
              setOpen(false);
              onRunWithInput();
            }}
            className={MENU_ITEM}
          >
            <Play className="h-4 w-4 text-muted-foreground" aria-hidden="true" />
            {t("actions.runWithInput")}
          </button>
        </div>
      ) : null}
    </div>
  );
}

function RunWithInputDialog({ onRun, onClose }: { onRun: (data: string) => void; onClose: () => void }) {
  const t = useTranslations("automations");
  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const [data, setData] = useState("");

  useEffect(() => {
    dialogRef.current?.showModal();
  }, []);

  return (
    <dialog
      ref={dialogRef}
      onClose={onClose}
      aria-labelledby="automation-run-input-title"
      className="m-auto w-[min(32rem,calc(100vw-2rem))] rounded-2xl border border-border bg-background p-0 text-foreground shadow-xl backdrop:bg-black/40"
    >
      <form
        method="dialog"
        className="flex flex-col gap-4 p-5"
        onSubmit={() => onRun(data)}
      >
        <h2 id="automation-run-input-title" className="text-lg font-semibold tracking-tight">{t("runDialog.title")}</h2>
        <label className="flex flex-col gap-1.5 text-xs text-muted-foreground">
          {t("runDialog.input")}
          <textarea
            value={data}
            autoFocus
            rows={4}
            placeholder={t("runDialog.placeholder")}
            onChange={(event) => setData(event.target.value)}
            className={cn(inputClass, "resize-y font-mono leading-relaxed text-foreground")}
          />
        </label>
        <div className="flex justify-end gap-2">
          <button
            type="button"
            onClick={() => dialogRef.current?.close()}
            className="rounded-lg px-4 py-2 text-sm font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
          >
            {t("runDialog.cancel")}
          </button>
          <button
            type="submit"
            disabled={data.trim() === ""}
            className="inline-flex items-center gap-2 rounded-lg bg-primary px-4 py-2 text-sm font-semibold text-primary-foreground transition-colors hover:bg-primary/90 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <Play className="h-4 w-4" aria-hidden="true" />
            {t("runDialog.run")}
          </button>
        </div>
      </form>
    </dialog>
  );
}

function DetailMenu({ disabled, onDelete }: { disabled: boolean; onDelete: () => void }) {
  const t = useTranslations("automations");
  const rootRef = useRef<HTMLDivElement | null>(null);
  const [open, setOpen] = useState(false);
  useDismiss(rootRef, open, () => setOpen(false));
  return (
    <div ref={rootRef} className="relative">
      <button
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={t("detail.more")}
        title={t("detail.more")}
        disabled={disabled}
        onClick={() => setOpen((current) => !current)}
        className="inline-flex h-9 w-9 items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
      >
        <span aria-hidden="true" className="text-lg leading-none">⋯</span>
      </button>
      {open ? (
        <div role="menu" className={MENU}>
          <button
            type="button"
            role="menuitem"
            onClick={() => {
              setOpen(false);
              onDelete();
            }}
            className={cn(MENU_ITEM, "text-destructive hover:bg-destructive/10")}
          >
            <Trash2 className="h-4 w-4" aria-hidden="true" />
            {t("actions.delete")}
          </button>
        </div>
      ) : null}
    </div>
  );
}

/** The cron triggers, one row each: expression, time zone, the schedule in words. Without any it runs on demand only. */
function TriggerEditor({
  triggers,
  defaultTimeZone,
  disabled,
  timeZones,
  onChange,
}: {
  triggers: AutomationCronTrigger[];
  /** What a trigger without a time zone shows, as the page always did: the browser's. */
  defaultTimeZone: string;
  disabled: boolean;
  timeZones: string[];
  onChange: (triggers: AutomationCronTrigger[]) => void;
}) {
  const t = useTranslations("automations");
  const { locale } = useAppLocale();
  const update = (index: number, patch: Partial<AutomationCronTrigger>) =>
    onChange(triggers.map((trigger, triggerIndex) => (triggerIndex === index ? { ...trigger, ...patch } : trigger)));
  return (
    <div className="flex flex-col gap-2.5">
      {triggers.length === 0 ? <p className="text-sm text-muted-foreground">{t("detail.onDemandHelp")}</p> : null}
      {triggers.map((trigger, index) => {
        const expression = trigger.expression.trim();
        let description: { text: string; invalid: boolean } | null = null;
        if (expression) {
          try {
            description = { text: cronText(expression, locale), invalid: false };
          } catch {
            description = { text: t("cron.invalidExpression"), invalid: true };
          }
        }
        return (
          <div key={index} className="flex flex-wrap items-center gap-2">
            <input
              aria-label={t("fields.expression")}
              list="automation-cron-examples"
              value={trigger.expression}
              disabled={disabled}
              aria-invalid={description?.invalid}
              onChange={(event) => update(index, { expression: event.target.value })}
              className={cn(inputClass, "w-auto min-w-0 flex-[0_1_9.5rem] font-mono")}
            />
            <select
              aria-label={t("fields.timeZone")}
              value={trigger.timezone ?? defaultTimeZone}
              disabled={disabled}
              onChange={(event) => update(index, { timezone: event.target.value || null })}
              className={cn(inputClass, "w-auto min-w-0 flex-[0_1_11.5rem]")}
            >
              {timeZones.map((timeZone) => (
                <option key={timeZone} value={timeZone}>
                  {timeZone}
                </option>
              ))}
            </select>
            <span className={cn("inline-flex min-w-0 flex-1 basis-48 items-center gap-1.5 text-sm", description?.invalid ? "text-destructive" : "text-muted-foreground")}>
              {description ? <Clock className="h-3.5 w-3.5 shrink-0" aria-hidden="true" /> : null}
              {description?.text}
            </span>
            <button
              type="button"
              disabled={disabled}
              aria-label={t("actions.remove")}
              title={t("actions.remove")}
              onClick={() => onChange(triggers.filter((_, triggerIndex) => triggerIndex !== index))}
              className="inline-flex h-8 w-8 items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-destructive/10 hover:text-destructive focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        );
      })}
      <datalist id="automation-cron-examples">
        {CRON_EXAMPLE_EXPRESSIONS.map((expression) => (
          <option key={expression} value={expression} label={cronText(expression, locale)} />
        ))}
      </datalist>
    </div>
  );
}

function PersistentSessionField({
  value,
  sessions,
  disabled,
  onChange,
}: {
  value: string;
  sessions: SessionInfo[];
  disabled: boolean;
  onChange: (sessionId: string) => void;
}) {
  const t = useTranslations("automations");
  return (
    <label className="flex flex-col gap-1.5 text-xs text-muted-foreground">
      <input
        aria-label={t("fields.persistentSession")}
        list="automation-session-options"
        value={value}
        disabled={disabled}
        placeholder={t("placeholders.persistentSession")}
        onChange={(event) => onChange(event.target.value)}
        className={cn(inputClass, "font-mono text-foreground")}
      />
      <datalist id="automation-session-options">
        {sessions.map((session) => (
          <option
            key={session.session_id}
            value={session.session_id}
            label={session.title?.trim() ? `${session.title.trim()} (${session.session_id})` : session.session_id}
          />
        ))}
      </datalist>
      <span>{value.trim() ? t("fields.persistentSessionActiveHelp") : t("fields.persistentSessionMissingIdHelp")}</span>
    </label>
  );
}
