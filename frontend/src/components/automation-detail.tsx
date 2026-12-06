"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  Archive,
  ArrowLeft,
  BookOpen,
  Bot,
  Brain,
  BrainCircuit,
  EyeOff,
  Loader2,
  Play,
  Plus,
  Save,
  ShieldOff,
  Trash2,
  X,
  Zap,
  type LucideIcon,
} from "lucide-react";
import { useTranslations } from "next-intl";
import type { AutomationRunListener } from "@/components/app-shell-context";
import { automationHref, RunOutcome } from "@/components/automation-card";
import { AutomationIcon } from "@/components/automation-icon";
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
  hasUnsavedDraft,
  normalizeAutomationDraft,
  toKebabCaseId,
} from "@/lib/automations";
import { formatRelativeTime, formatUpcomingTime } from "@/lib/format-time";
import type { Automation, AutomationCronTrigger, AutomationDefinition, SessionInfo } from "@/lib/types";
import { cn } from "@/lib/utils";

/** Chats offered for the persistent session; any other one can still be entered by its id. */
const ASSIGNABLE_CHATS = 50;

const inputClass =
  "w-full rounded-lg border border-border bg-background px-3 py-2 text-sm outline-none transition-colors focus:border-ring focus:ring-2 focus:ring-ring/30 disabled:cursor-not-allowed disabled:opacity-60";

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
  | "memory_enabled"
  | "memory_context";

/** Whether *value* is nothing or one emoji: what the icon field accepts. */
function isIconValue(value: string): boolean {
  const graphemes = [...new Intl.Segmenter(undefined, { granularity: "grapheme" }).segment(value)];
  return graphemes.length === 0 || (graphemes.length === 1 && /\p{Extended_Pictographic}|\p{Regional_Indicator}/u.test(value));
}

/**
 * An automation's own page. Name, trigger, prompt and the persistent session are a draft with a save button;
 * switches, selects and the icon save at once. A new automation is all draft until its first save creates it.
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
  const [notice, setNotice] = useState<string | null>(null);
  const [iconInput, setIconInput] = useState(automation?.icon ?? "");
  const [models, setModels] = useState<AvailableModelInfo[]>([]);
  const [runData, setRunData] = useState("");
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

  const dirty = isNew || hasUnsavedDraft(draft, definitionOf(automation));
  const problem = automationProblem(normalizeAutomationDraft(draft));
  const persistent = draft.persistent_session_id != null;
  const busy = pending !== null;

  function problemText(found: NonNullable<ReturnType<typeof automationProblem>>): string {
    return t(`validation.${found.key}`, found.values);
  }

  async function attempt(kind: NonNullable<typeof pending>, action: () => Promise<void>, failure: string): Promise<void> {
    setPending(kind);
    setError(null);
    setNotice(null);
    try {
      await action();
    } catch (actionError) {
      setError(actionError instanceof Error ? actionError.message : failure);
    } finally {
      setPending(null);
    }
  }

  /** Saves *patch* at once on top of what the server has, and carries it into the draft. */
  function saveNow(field: InstantField, patch: Partial<AutomationDefinition>): void {
    setDraft((current) => ({ ...current, ...patch }));
    if (!automation) return;
    const next = normalizeAutomationDraft({ ...definitionOf(automation), ...patch });
    const found = automationProblem(next);
    if (found) {
      setError(problemText(found));
      setDraft((current) => ({ ...current, ...pickFields(definitionOf(automation), patch) }));
      return;
    }
    void attempt(field, async () => {
      onSaved(await updateAutomation(server, token, automation.id, next));
    }, t("errors.save"));
  }

  function save(): void {
    const normalized = normalizeAutomationDraft(draft);
    const found = automationProblem(normalized);
    if (found) {
      setError(problemText(found));
      return;
    }
    void attempt("save", async () => {
      const saved = automation
        ? await updateAutomation(server, token, automation.id, normalized)
        : await createAutomation(server, token, normalized);
      onSaved(saved);
      setDraft(definitionOf(saved));
      setNotice(isNew ? t("notices.created") : t("notices.saved"));
      if (isNew) router.replace(automationHref(saved.id));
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
      setNotice(t(result.outcome === "queued" ? "notices.runQueued" : "notices.runStarted"));
    }, t("errors.run"));
  }

  function toggleSessionOption(key: "private" | "ask_mode" | "yolo_mode" | "unattended"): void {
    const on = !draft[key];
    // Read-only and YOLO exclude each other; an unattended automation has no persistent session to talk to.
    if (key === "ask_mode") saveNow(key, { ask_mode: on, yolo_mode: on ? false : draft.yolo_mode });
    else if (key === "yolo_mode") saveNow(key, { yolo_mode: on, ask_mode: on ? false : draft.ask_mode });
    else if (key === "unattended") saveNow(key, { unattended: on, persistent_session_id: on ? null : draft.persistent_session_id });
    else saveNow(key, { private: on });
  }

  function setPersistentSessionId(persistentSessionId: string): void {
    const chosen = persistentSessionId.trim() !== "";
    // A persistent session keeps its own options and models; the fresh-session ones would only fail validation.
    setDraft((current) => ({
      ...current,
      persistent_session_id: persistentSessionId,
      ...(chosen
        ? {
            unattended: false,
            archive_previous_sessions: false,
            start_in_background: false,
            private: false,
            ask_mode: false,
            yolo_mode: false,
            agent_model_name: null,
            sentinel_model_name: null,
            title_model_name: null,
          }
        : {}),
    }));
  }

  function setIcon(value: string): void {
    setIconInput(value);
    if (!isIconValue(value.trim())) return;
    const icon = value.trim() || null;
    if (icon !== (automation?.icon ?? null) || isNew) saveNow("icon", { icon });
  }

  const lastRun = automation?.summary.recent_runs[0];
  const title = draft.name.trim() || (isNew ? t("editor.newAutomation") : automation.name);

  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto flex max-w-3xl flex-col gap-9 px-5 pt-5 pb-14 sm:px-8 sm:pt-6">
        <div className="flex flex-col gap-3">
          <Link
            href="/automations"
            className="inline-flex w-fit items-center gap-1.5 rounded-sm text-sm text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            <ArrowLeft className="h-4 w-4" aria-hidden="true" />
            {t("detail.back")}
          </Link>
          <header className="flex flex-wrap items-center gap-3">
            <div className="flex min-w-0 flex-1 basis-64 items-center gap-3">
              <AutomationIcon icon={automation?.icon ?? draft.icon} size={22} className="text-primary" />
              <div className="min-w-0">
                <h1 className="truncate text-2xl font-semibold tracking-tight">{title}</h1>
                {automation ? <p className="truncate font-mono text-xs text-muted-foreground">{automation.id}</p> : null}
              </div>
            </div>
            {automation ? (
              <>
                <button
                  type="button"
                  role="switch"
                  aria-checked={draft.enabled}
                  disabled={busy}
                  onClick={() => saveNow("enabled", { enabled: !draft.enabled })}
                  className="inline-flex items-center gap-2 rounded-lg px-1 text-sm text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
                >
                  {t("fields.enabled")}
                  <SwitchTrack checked={draft.enabled} small />
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => run()}
                  className="inline-flex h-10 items-center gap-2 rounded-lg bg-muted px-3.5 text-sm font-medium transition-colors hover:bg-muted/70 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
                >
                  {pending === "run" ? <Loader2 className="h-4 w-4 animate-spin" /> : <Play className="h-4 w-4" aria-hidden="true" />}
                  {t("actions.runNow")}
                </button>
              </>
            ) : null}
            <button
              type="button"
              disabled={busy || !dirty}
              onClick={save}
              className="inline-flex h-10 items-center gap-2 rounded-lg bg-primary px-4 text-sm font-semibold text-primary-foreground transition-colors hover:bg-primary/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 disabled:opacity-50"
            >
              {pending === "save" ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" aria-hidden="true" />}
              {isNew ? t("actions.create") : t("actions.save")}
            </button>
            {automation ? <DetailMenu disabled={busy} onDelete={remove} /> : null}
          </header>
          {automation ? (
            <p className="flex flex-wrap gap-x-5 gap-y-1 text-sm text-muted-foreground">
              <span>
                {t("card.nextRun")}{" "}
                <span className="text-foreground">
                  {!automation.enabled
                    ? t("paused")
                    : automation.summary.next_run_at
                      ? formatUpcomingTime(automation.summary.next_run_at, locale, now)
                      : t("card.onDemand")}
                </span>
              </span>
              <span className="inline-flex items-center gap-1.5">
                {t("card.lastRun")}{" "}
                {lastRun ? (
                  <RunOutcome outcome={lastRun.outcome}>
                    {" · "}
                    {formatRelativeTime(lastRun.ended_at ?? lastRun.started_at ?? lastRun.triggered_at, locale, now, t("card.justNow"))}
                  </RunOutcome>
                ) : (
                  <span className="text-foreground">{t("card.never")}</span>
                )}
              </span>
            </p>
          ) : null}
          {!isNew && dirty ? (
            <p className="text-sm text-warning" role="status">
              {t("detail.unsaved")}
            </p>
          ) : null}
          {error ? (
            <p role="alert" className="rounded-lg bg-destructive/10 px-3 py-2 text-sm text-destructive">
              {error}
            </p>
          ) : notice ? (
            <p role="status" className="rounded-lg bg-success/10 px-3 py-2 text-sm text-success">
              {notice}
            </p>
          ) : dirty && problem && !isNew ? (
            <p className="text-sm text-destructive">{problemText(problem)}</p>
          ) : null}
        </div>

        <Section title={t("detail.sections.general")}>
          <div className="grid gap-3 sm:grid-cols-[minmax(0,1fr)_7rem]">
            <label className="flex flex-col gap-1.5 text-xs text-muted-foreground">
              {t("fields.name")}
              <input
                value={draft.name}
                disabled={busy}
                placeholder={t("placeholders.name")}
                onChange={(event) => {
                  const name = event.target.value;
                  setDraft((current) => ({ ...current, name, ...(idFromName ? { id: toKebabCaseId(name) } : {}) }));
                }}
                className={inputClass}
              />
            </label>
            <label className="flex flex-col gap-1.5 text-xs text-muted-foreground" title={t("detail.iconHelp")}>
              {t("fields.icon")}
              <input
                value={iconInput}
                disabled={pending === "icon"}
                placeholder="📬"
                aria-invalid={!isIconValue(iconInput.trim())}
                onChange={(event) => setIcon(event.target.value)}
                className={cn(inputClass, "text-center text-lg leading-none", !isIconValue(iconInput.trim()) && "border-destructive")}
              />
            </label>
          </div>
          {isNew ? (
            <label className="flex flex-col gap-1.5 text-xs text-muted-foreground">
              {t("fields.automationId")}
              <input
                value={draft.id}
                disabled={busy}
                placeholder={t("placeholders.automationId")}
                onChange={(event) => {
                  setIdFromName(false);
                  setDraft((current) => ({ ...current, id: event.target.value }));
                }}
                className={cn(inputClass, "font-mono")}
              />
            </label>
          ) : null}
        </Section>

        <Section title={t("detail.sections.trigger")}>
          <TriggerEditor
            triggers={draft.triggers}
            defaultTimeZone={detectedTimeZone}
            disabled={busy}
            timeZones={availableTimeZones([detectedTimeZone, ...draft.triggers.map((trigger) => trigger.timezone)])}
            onChange={(triggers) => setDraft((current) => ({ ...current, triggers }))}
            onAdd={() => setDraft((current) => ({ ...current, triggers: [...current.triggers, createEmptyTrigger(detectedTimeZone)] }))}
          />
        </Section>

        <Section title={t("fields.prompt")}>
          <textarea
            aria-label={t("fields.prompt")}
            value={draft.prompt}
            disabled={busy}
            rows={6}
            placeholder={t("placeholders.prompt")}
            onChange={(event) => setDraft((current) => ({ ...current, prompt: event.target.value }))}
            className={cn(inputClass, "resize-y py-2.5 leading-relaxed")}
          />
        </Section>

        <Section title={t("detail.sections.session")}>
          <div role="group" aria-label={t("detail.sessionMode")} className="inline-flex w-fit rounded-xl bg-surface p-1">
            {[false, true].map((mode) => (
              <button
                key={String(mode)}
                type="button"
                aria-pressed={persistent === mode}
                disabled={busy || (mode && draft.unattended)}
                title={mode && draft.unattended ? t("fields.persistentSessionDisabled") : undefined}
                onClick={() => setDraft((current) => ({ ...current, persistent_session_id: mode ? (current.persistent_session_id ?? "") : null }))}
                className={cn(
                  "h-8 rounded-lg px-3 text-sm transition-colors disabled:cursor-not-allowed disabled:opacity-50",
                  persistent === mode ? "bg-background font-medium text-foreground shadow-sm" : "text-muted-foreground hover:text-foreground",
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
              onChange={setPersistentSessionId}
            />
          ) : (
            <CompactRows>
              <CompactSwitch icon={Archive} label={t("fields.archivePreviousSessions")} help={t("fields.archivePreviousSessionsHelp")} checked={draft.archive_previous_sessions} disabled={busy} onChange={(on) => saveNow("archive_previous_sessions", { archive_previous_sessions: on })} />
              <CompactSwitch icon={EyeOff} label={t("fields.startInBackground")} help={t("fields.startInBackgroundHelp")} checked={draft.start_in_background} disabled={busy} onChange={(on) => saveNow("start_in_background", { start_in_background: on })} />
            </CompactRows>
          )}
        </Section>

        {persistent ? null : (
          <Section title={t("detail.sections.behaviour")}>
            <CompactRows>
              <CompactSwitch icon={BookOpen} label={tRoot("newSessionButton.private.enabledTitle")} help={tRoot("newSessionButton.private.enabledDescription")} checked={draft.private} disabled={busy} onChange={() => toggleSessionOption("private")} />
              <CompactSwitch icon={ShieldOff} label={tRoot("newSessionButton.ask.enabledTitle")} help={tRoot("newSessionButton.ask.enabledDescription")} checked={draft.ask_mode} disabled={busy} onChange={() => toggleSessionOption("ask_mode")} />
              <CompactSwitch icon={Zap} label={tRoot("newSessionButton.yolo.enabledTitle")} help={tRoot("newSessionButton.yolo.enabledDescription")} checked={draft.yolo_mode} warning disabled={busy} onChange={() => toggleSessionOption("yolo_mode")} />
              <CompactSwitch icon={Bot} label={tRoot("newSessionButton.unattended.enabledTitle")} help={tRoot("newSessionButton.unattended.enabledDescription")} checked={draft.unattended} warning disabled={busy} onChange={() => toggleSessionOption("unattended")} />
            </CompactRows>
          </Section>
        )}

        {persistent ? null : (
          <Section title={t("fields.models")} aside={t("detail.modelsDefault")}>
            <div className="grid gap-3 sm:grid-cols-2">
              <label className="flex flex-col gap-1.5 text-xs text-muted-foreground">
                {t("fields.agentModel")}
                <ModelPicker
                  value={draft.agent_model_name ?? null}
                  entries={withSelectedModelOption(models, draft.agent_model_name)}
                  onChange={(value) => saveNow("agent_model_name", { agent_model_name: value })}
                  disabled={busy}
                  defaultLabel={tRoot("commandResult.models.default")}
                />
              </label>
              <label className="flex flex-col gap-1.5 text-xs text-muted-foreground">
                {t("fields.sentinelModel")}
                <ModelPicker
                  value={draft.sentinel_model_name ?? null}
                  entries={withSelectedModelOption(models, draft.sentinel_model_name)}
                  onChange={(value) => saveNow("sentinel_model_name", { sentinel_model_name: value })}
                  disabled={busy}
                  defaultLabel={tRoot("commandResult.models.default")}
                />
              </label>
            </div>
          </Section>
        )}

        <Section title={t("detail.sections.memory")}>
          <CompactRows>
            <CompactSwitch icon={Brain} label={t("fields.memoryEnabled")} help={t("fields.memoryEnabledHelp")} checked={draft.memory_enabled} disabled={busy} onChange={(on) => saveNow("memory_enabled", { memory_enabled: on })} />
            <CompactSwitch icon={BrainCircuit} label={t("fields.memoryContext")} help={t("fields.memoryContextHelp")} checked={draft.memory_context} warning disabled={busy} onChange={(on) => saveNow("memory_context", { memory_context: on })} />
          </CompactRows>
        </Section>

        {automation ? (
          <>
            <Section title={t("detail.sections.runWithInput")}>
              <div className="flex flex-col gap-2 sm:flex-row sm:items-start">
                <textarea
                  aria-label={t("fields.inputOptional")}
                  value={runData}
                  disabled={busy}
                  rows={2}
                  placeholder={t("fields.inputOptional")}
                  onChange={(event) => setRunData(event.target.value)}
                  className={cn(inputClass, "flex-1 resize-y font-mono")}
                />
                <button
                  type="button"
                  disabled={busy || runData.trim() === ""}
                  onClick={() => run(runData)}
                  className="inline-flex h-10 shrink-0 items-center gap-2 rounded-lg bg-muted px-3.5 text-sm font-medium transition-colors hover:bg-muted/70 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
                >
                  <Play className="h-4 w-4" aria-hidden="true" />
                  {t("actions.runWithInput")}
                </button>
              </div>
            </Section>
            <AutomationRunHistory server={server} token={token} automation={automation} now={now} subscribeAutomationRuns={subscribeAutomationRuns} />
          </>
        ) : null}
      </div>
    </div>
  );
}

/** The values *patch* names, as *source* has them: to take back a change the server would refuse. */
function pickFields(source: AutomationDefinition, patch: Partial<AutomationDefinition>): Partial<AutomationDefinition> {
  return Object.fromEntries(Object.keys(patch).map((key) => [key, source[key as keyof AutomationDefinition]]));
}

function Section({ title, aside, children }: { title: string; aside?: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-3">
      <h2 className="text-sm font-medium text-muted-foreground">
        {title}
        {aside ? <span className="font-normal"> · {aside}</span> : null}
      </h2>
      {children}
    </section>
  );
}

function CompactRows({ children }: { children: ReactNode }) {
  return <div className="grid gap-2 sm:grid-cols-2">{children}</div>;
}

/** A switch as one quiet row; the explanation is its tooltip, read once rather than every time. */
function CompactSwitch({
  icon: Icon,
  label,
  help,
  checked,
  warning = false,
  disabled,
  onChange,
}: {
  icon: LucideIcon;
  label: string;
  help: string;
  checked: boolean;
  /** On lowers a safeguard or costs tokens: the track says so. */
  warning?: boolean;
  disabled: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      title={help}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className="flex h-10 items-center gap-2.5 rounded-lg bg-surface px-3 text-left text-sm transition-colors hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-60"
    >
      <Icon className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden="true" />
      <span className="min-w-0 flex-1 truncate">{label}</span>
      <SwitchTrack checked={checked} warning={warning} small />
    </button>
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
        className="inline-flex h-10 w-10 items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
      >
        <span aria-hidden="true" className="text-lg leading-none">⋯</span>
      </button>
      {open ? (
        <div role="menu" className="absolute right-0 top-full z-20 mt-1 w-48 rounded-lg border border-border bg-background p-1 shadow-lg">
          <button
            type="button"
            role="menuitem"
            onClick={() => {
              setOpen(false);
              onDelete();
            }}
            className="flex w-full items-center gap-2.5 rounded-md px-2.5 py-2 text-left text-sm text-destructive transition-colors hover:bg-destructive/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            <Trash2 className="h-4 w-4" aria-hidden="true" />
            {t("actions.delete")}
          </button>
        </div>
      ) : null}
    </div>
  );
}

function TriggerEditor({
  triggers,
  defaultTimeZone,
  disabled,
  timeZones,
  onChange,
  onAdd,
}: {
  triggers: AutomationCronTrigger[];
  /** What a trigger without a time zone shows, as the page always did: the browser's. */
  defaultTimeZone: string;
  disabled: boolean;
  timeZones: string[];
  onChange: (triggers: AutomationCronTrigger[]) => void;
  onAdd: () => void;
}) {
  const t = useTranslations("automations");
  const { locale } = useAppLocale();
  const update = (index: number, patch: Partial<AutomationCronTrigger>) =>
    onChange(triggers.map((trigger, triggerIndex) => (triggerIndex === index ? { ...trigger, ...patch } : trigger)));
  return (
    <div className="flex flex-col gap-3">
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
          <div key={index} className="flex flex-col gap-1.5">
            <div className="flex flex-wrap items-end gap-3">
              <label className="flex min-w-0 flex-1 basis-44 flex-col gap-1.5 text-xs text-muted-foreground">
                {t("fields.expression")}
                <input
                  list="automation-cron-examples"
                  value={trigger.expression}
                  disabled={disabled}
                  aria-invalid={description?.invalid}
                  onChange={(event) => update(index, { expression: event.target.value })}
                  className={cn(inputClass, "font-mono")}
                />
              </label>
              <label className="flex min-w-0 flex-1 basis-44 flex-col gap-1.5 text-xs text-muted-foreground">
                {t("fields.timeZone")}
                <select
                  value={trigger.timezone ?? defaultTimeZone}
                  disabled={disabled}
                  onChange={(event) => update(index, { timezone: event.target.value || null })}
                  className={inputClass}
                >
                  {timeZones.map((timeZone) => (
                    <option key={timeZone} value={timeZone}>
                      {timeZone}
                    </option>
                  ))}
                </select>
              </label>
              <button
                type="button"
                disabled={disabled}
                aria-label={t("actions.remove")}
                title={t("actions.remove")}
                onClick={() => onChange(triggers.filter((_, triggerIndex) => triggerIndex !== index))}
                className="inline-flex h-[2.375rem] w-10 items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-destructive/10 hover:text-destructive focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            {description ? (
              <p className={cn("text-xs", description.invalid ? "text-destructive" : "text-muted-foreground")}>{description.text}</p>
            ) : null}
          </div>
        );
      })}
      <datalist id="automation-cron-examples">
        {CRON_EXAMPLE_EXPRESSIONS.map((expression) => (
          <option key={expression} value={expression} label={cronText(expression, locale)} />
        ))}
      </datalist>
      <button
        type="button"
        disabled={disabled}
        onClick={onAdd}
        className="inline-flex w-fit items-center gap-2 rounded-lg px-2 py-1.5 text-sm text-primary transition-colors hover:bg-primary/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
      >
        <Plus className="h-4 w-4" aria-hidden="true" />
        {t("actions.addTrigger")}
      </button>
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
      {t("fields.persistentSession")}
      <input
        list="automation-session-options"
        value={value}
        disabled={disabled}
        placeholder={t("placeholders.persistentSession")}
        onChange={(event) => onChange(event.target.value)}
        className={cn(inputClass, "font-mono")}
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
