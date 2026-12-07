"use client";

import Image from "next/image";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { BellRing, Bot, CircleAlert, Eye, EyeOff, Loader2, Lock, Pin, Search, Star, TriangleAlert, X } from "lucide-react";
import { useTranslations } from "next-intl";
import { AppNavigation, showsAppNavigation, type ChatsAttention } from "@/components/app-navigation";
import { AutomationIcon } from "@/components/automation-icon";
import { EmojiText } from "@/components/emoji-text";
import { OwnerBadge } from "@/components/owner-badge";
import { useAppLocale } from "@/components/locale-provider";
import { NewSessionButton, type NewSessionOptions } from "@/components/new-session-button";
import { SandboxUsageBanner } from "@/components/sandbox-usage-banner";
import { SessionRowMenu, sessionMove } from "@/components/session-menu";
import { SidebarFooter } from "@/components/sidebar-footer";
import { agentIcon } from "@/hooks/use-brand";
import { overlayArchiving } from "@/hooks/use-delayed-archive";
import type { BackgroundSessions } from "@/hooks/use-background-sessions";
import { useSessionSearch, type SessionSearchMode } from "@/hooks/use-session-search";
import { useSessionEmojiStyle } from "@/hooks/use-session-emoji-style";
import type { AuthUserInfo } from "@/lib/api";
import {
  dateGroups,
  layoutSidebar,
  type BackgroundHint,
  type GroupHeading,
  type SessionGroup,
} from "@/lib/session-groups";
import type {
  BackgroundSummary,
  SandboxUsage,
  SessionAttributesPatch,
  SessionInfo,
  SessionSearchHit,
  SessionStatus,
  SessionVisibility,
} from "@/lib/types";
import { canArchiveSession, cn, splitOnMatches } from "@/lib/utils";
import { splitLeadingEmoji } from "@/lib/emoji";

interface SidebarProps {
  server: string;
  token: string;
  sessions: SessionInfo[];
  sandboxUsage?: SandboxUsage | null;
  showArchivedSessions?: boolean;
  activeSessionId: string | null;
  frontendVersion?: string | null;
  backendVersion?: string | null;
  currentUser?: AuthUserInfo | null;
  isAdmin: boolean;
  onSelect: (sessionId: string) => void;
  onNew: (options?: NewSessionOptions) => void;
  /** Called before every action that navigates, e.g. to close the mobile drawer. */
  onNavigate: () => void;
  onUpdateAttributes: (sessionId: string, attributes: SessionAttributesPatch) => Promise<SessionInfo>;
  /** The background summaries and revealed pages; `sessions` carries the foreground list. */
  background: BackgroundSessions;
  onMoveSession: (sessionId: string, visibility: SessionVisibility) => Promise<SessionInfo>;
  onOpenAutomation: (automationId: string) => void;
  /** Archiving waits for an undo first, see `AppShell.onSetSessionArchived`. */
  onSetArchived: (sessionId: string, archived: boolean) => Promise<void>;
  /** Search hits come from the server, which doesn't know about these yet; `sessions` already shows them archived. */
  archivingSessionIds: readonly string[];
  onDelete: (sessionId: string, options?: { skipUnpushedWarning?: boolean }) => Promise<void>;
  onDisconnect: () => void;
  githubUrl: string;
  loading?: boolean;
  hasMore?: boolean;
  loadingMore?: boolean;
  onLoadMore?: () => void;
}

function shouldConfirmDestructiveAction(event: { shiftKey: boolean }, confirmation: string): boolean {
  return event.shiftKey || window.confirm(confirmation);
}

function runSidebarAttributeUpdate(promise: Promise<unknown>): void {
  void promise.catch(() => {
    // Sidebar actions currently fail silently like delete; avoid unhandled rejections.
  });
}

function RowIndicator({ label, className, children }: { label: string; className: string; children: ReactNode }) {
  return (
    <span className={cn("inline-flex shrink-0 [&>svg]:h-3.5 [&>svg]:w-3.5", className)} title={label}>
      {children}
      <span className="sr-only">{label}</span>
    </span>
  );
}

type SessionMarker = "needsYou" | "running" | "failed" | "unread";

/** The one marker a row shows for its session's state, the most pressing first: needs you, running, failed, then unread. */
function sessionMarker(status: SessionStatus): SessionMarker | null {
  if (status.needs_you) return "needsYou";
  if (status.running) return "running";
  if (status.failed) return "failed";
  if (status.unread) return "unread";
  return null;
}

/**
 * The most pressing marker the session list shows, for the dot on the navigation's way back to it, ranked as a row
 * ranks its own: a row that needs you, then a failed row or a failed background line, then an unread row. Running
 * marks nothing here. Read from the rows' own markers, so the dot never says what the list does not.
 */
function chatsAttention(rows: readonly SessionInfo[], background: BackgroundSummary | null): ChatsAttention {
  const markers = rows.map((session) => sessionMarker(session.status));
  if (markers.includes("needsYou")) return "needsYou";
  if (background?.failed || markers.includes("failed")) return "failed";
  return markers.includes("unread") ? "unread" : null;
}

function SessionStatusIndicator({ status }: { status: SessionStatus }) {
  const t = useTranslations("sidebar.status");
  switch (sessionMarker(status)) {
    case "needsYou":
      return <RowIndicator label={t("needsYou")} className="text-warning"><TriangleAlert /></RowIndicator>;
    case "running":
      return (
        <RowIndicator label={t("running")} className="text-muted-foreground">
          <Loader2 className="animate-spin" />
        </RowIndicator>
      );
    case "failed":
      return <RowIndicator label={t("failed")} className="text-destructive"><CircleAlert /></RowIndicator>;
    case "unread":
      return (
        <RowIndicator label={t("unread")} className="h-3.5 w-3.5 items-center justify-center">
          <span className="h-2 w-2 rounded-full bg-primary" />
        </RowIndicator>
      );
    case null:
      return null;
  }
}

/** Running and failed among hidden sessions; unread is left out on purpose, the background is no second inbox. */
function BackgroundMarkers({ summary }: { summary: BackgroundSummary }) {
  const t = useTranslations("sidebar.background");
  return (
    <>
      {summary.running ? (
        <span className="inline-flex shrink-0 items-center gap-1">
          <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
          {t("running")}
        </span>
      ) : null}
      {summary.failed ? (
        <span className="inline-flex shrink-0 items-center gap-1 text-destructive">
          <TriangleAlert className="h-3 w-3" aria-hidden="true" />
          {t("failed")}
        </span>
      ) : null}
    </>
  );
}

const hintButtonClass =
  "rounded-sm transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";
const hintLinkClass =
  "rounded-sm text-primary hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

/** The quiet line after a group that stands for its background sessions; it reveals them in place and hides them again. */
function BackgroundHintLine({
  hint,
  chats,
  onToggle,
  onMore,
}: {
  hint: BackgroundHint;
  /** The hint of the chats without owner, which says "chats". */
  chats: boolean;
  onToggle: () => void;
  onMore: () => void;
}) {
  const t = useTranslations("sidebar.background");
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5 px-3 py-1 text-xs text-muted-foreground">
      <EyeOff className="h-3 w-3 shrink-0" aria-hidden="true" />
      <button type="button" onClick={onToggle} aria-expanded={hint.revealed} className={hintButtonClass}>
        {hint.revealed ? t("hide") : t(chats ? "hintChats" : "hintSessions", { count: hint.background.count })}
      </button>
      {hint.revealed ? (
        hint.more > 0 ? (
          <>
            <span aria-hidden="true">·</span>
            <button type="button" onClick={onMore} className={hintLinkClass}>
              {t("more", { count: hint.more })}
            </button>
          </>
        ) : null
      ) : (
        <BackgroundMarkers summary={hint.background} />
      )}
    </div>
  );
}

const SEARCH_MODES: readonly SessionSearchMode[] = ["title", "fulltext"];

function HighlightedText({ text, query }: { text: string; query: string }) {
  return splitOnMatches(text, query).map((part, index) => (
    part.match ? (
      <mark key={index} className="rounded-sm bg-primary/20 px-0.5 text-foreground">
        {part.text}
      </mark>
    ) : (
      <span key={index}>{part.text}</span>
    )
  ));
}

export function Sidebar({
  server,
  token,
  sessions,
  sandboxUsage = null,
  showArchivedSessions = true,
  activeSessionId,
  frontendVersion = null,
  backendVersion = null,
  currentUser = null,
  isAdmin,
  onSelect,
  onNew,
  onNavigate,
  onUpdateAttributes,
  background,
  onMoveSession,
  onOpenAutomation,
  onSetArchived,
  archivingSessionIds,
  onDelete,
  onDisconnect,
  githubUrl,
  loading,
  hasMore = false,
  loadingMore = false,
  onLoadMore,
}: SidebarProps) {
  const t = useTranslations();
  const tSidebar = useTranslations("sidebar");
  const tCause = useTranslations("visibilityCause");
  const emojiStyle = useSessionEmojiStyle();
  const { locale } = useAppLocale();
  // Pages other than the chat show the app's sections instead of the sessions, and with them go the search and the background line.
  // The sandbox usage banner stays, like the new-session button that runs into the limit.
  const appNavigation = showsAppNavigation(usePathname());
  const scrollRootRef = useRef<HTMLDivElement | null>(null);
  const loadMoreRef = useRef<HTMLDivElement | null>(null);
  const [referenceTime, setReferenceTime] = useState<number>(() => Date.now());
  const [searchQuery, setSearchQuery] = useState("");
  // Opened from the header; a query keeps the row open on its own, so a typed search never hides.
  const [searchOpen, setSearchOpen] = useState(false);
  const searchVisible = !appNavigation && (searchOpen || searchQuery !== "");
  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const searchToggleRef = useRef<HTMLButtonElement | null>(null);
  const [searchMode, setSearchMode] = useState<SessionSearchMode>("title");
  const [searchRevision, setSearchRevision] = useState(0);
  const search = useSessionSearch(server, token, searchQuery, searchMode, searchRevision);
  const searchHits = search.hits;

  useEffect(() => {
    if (searchOpen) searchInputRef.current?.focus();
  }, [searchOpen]);

  /** Closes and clears the search; focus goes back to the magnifier, as the input it was in disappears. */
  function closeSearch(): void {
    setSearchOpen(false);
    setSearchQuery("");
    searchToggleRef.current?.focus();
  }
  const searching = searchHits !== null;
  const layout = layoutSidebar(
    sessions.filter((session) => !session.attributes.archived && session.visibility === "foreground"),
    background.summaries,
    background.reveal,
    new Date(referenceTime),
  );
  const archivedSessions = showArchivedSessions
    ? sessions.filter((session) => session.attributes.archived)
    : [];

  /** Row actions change hits the parent's session list may not hold (archived ones), so the search re-runs. */
  function refreshSearch(): void {
    setSearchRevision((revision) => revision + 1);
  }

  function updateAttributes(sessionId: string, attributes: SessionAttributesPatch): void {
    runSidebarAttributeUpdate(onUpdateAttributes(sessionId, attributes).then(refreshSearch));
  }

  useEffect(() => {
    const updateReferenceTime = (): void => {
      setReferenceTime(Date.now());
    };

    updateReferenceTime();
    const intervalId = window.setInterval(updateReferenceTime, 60_000);
    return () => {
      window.clearInterval(intervalId);
    };
  }, []);

  function dateLabel(heading: Exclude<GroupHeading, { kind: "automation" }>): string {
    if (heading.kind === "period") return tSidebar(`sections.${heading.period}`);
    const month = new Date(heading.year, heading.month, 1);
    const withYear = heading.year !== new Date(referenceTime).getFullYear();
    return new Intl.DateTimeFormat(locale, withYear ? { month: "long", year: "numeric" } : { month: "long" }).format(month);
  }

  function formatTime(iso: string): string {
    const parsed = Date.parse(iso);
    if (Number.isNaN(parsed)) {
      return iso;
    }

    const diff = referenceTime - parsed;
    if (diff < 60_000) return tSidebar("time.justNow");

    const formatter = new Intl.RelativeTimeFormat(locale, { numeric: "auto" });
    if (diff < 3_600_000) return formatter.format(-Math.floor(diff / 60_000), "minute");
    if (diff < 86_400_000) return formatter.format(-Math.floor(diff / 3_600_000), "hour");
    if (diff < 604_800_000) return formatter.format(-Math.floor(diff / 86_400_000), "day");

    return new Intl.DateTimeFormat(locale, {
      day: "2-digit",
      month: "2-digit",
      year: "numeric",
    }).format(parsed);
  }

  function shouldConfirmSessionDeletion(
    session: Pick<SessionInfo, "message_count">,
    event: { shiftKey: boolean },
  ): boolean {
    return session.message_count === 0
      || shouldConfirmDestructiveAction(
        event,
        tSidebar("confirm.deleteSession"),
      );
  }

  useEffect(() => {
    if (searching || !hasMore || !onLoadMore) return;
    const root = scrollRootRef.current;
    const target = loadMoreRef.current;
    if (!root || !target) return;

    const observer = new IntersectionObserver(
      (entries) => {
        if (!entries.some((entry) => entry.isIntersecting)) {
          return;
        }
        onLoadMore();
      },
      { root, rootMargin: "160px 0px" },
    );

    observer.observe(target);
    return () => {
      observer.disconnect();
    };
  }, [hasMore, onLoadMore, searching, sessions.length]);

  function renderPinned(pinned: SessionInfo[], hasMore: boolean) {
    if (pinned.length === 0) return null;
    return (
      <>
        <div className="space-y-0.5">{pinned.map((session) => renderSessionRow(session))}</div>
        {hasMore ? (
          <div className="mx-3 my-2 h-px bg-gradient-to-r from-transparent via-border to-transparent" aria-hidden="true" />
        ) : null}
      </>
    );
  }

  function openAutomation(automationId: string): void {
    onNavigate();
    onOpenAutomation(automationId);
  }

  function toggleHint(hint: BackgroundHint): void {
    if (hint.revealed) background.hide(hint.key);
    else background.showMore(hint.key);
  }

  function renderHint(hint: BackgroundHint | null, chats: boolean) {
    if (!hint) return null;
    return (
      <BackgroundHintLine
        hint={hint}
        chats={chats}
        onToggle={() => toggleHint(hint)}
        onMore={() => background.showMore(hint.key)}
      />
    );
  }

  function renderGroup(group: SessionGroup<SessionInfo>) {
    const inAutomation = group.heading.kind === "automation";
    return (
      <div key={group.key}>
        <div className="flex px-3 pb-1 text-xs font-medium text-muted-foreground">
          {group.heading.kind === "automation" ? <OwnerBadge owner={group.heading.owner} onOpen={openAutomation} /> : dateLabel(group.heading)}
        </div>
        <div className="space-y-0.5">
          {group.rows.map((row) => renderSessionRow(row.session, { background: row.background, inAutomation }))}
        </div>
        {renderHint(group.hint, false)}
      </div>
    );
  }

  /** What the footer claims: hidden, shown, or how many of them are still hidden. */
  function backgroundCountText(count: number, hidden: number): string {
    if (hidden === count) return tSidebar("background.hidden", { count });
    if (hidden === 0) return tSidebar("background.shown", { count });
    return tSidebar("background.partlyHidden", { hidden, count });
  }

  /** Automation groups above the chats' date groups, background sessions behind hints, and the hint for all of them. */
  function renderSessionList() {
    const summary = layout.background;
    return (
      <>
        {renderPinned(layout.pinned, layout.groups.length > 0)}
        {layout.groups.map(renderGroup)}
        {renderHint(layout.chats, true)}
        {summary ? (
          <div className="flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5 px-3 text-xs text-muted-foreground">
            {layout.hiddenBackground === 0 ? (
              <Eye className="h-3 w-3 shrink-0" aria-hidden="true" />
            ) : (
              <EyeOff className="h-3 w-3 shrink-0" aria-hidden="true" />
            )}
            <span>{backgroundCountText(summary.count, layout.hiddenBackground)}</span>
            <BackgroundMarkers summary={summary} />
            {layout.backgroundGroups.some((key) => !background.reveal.has(key)) ? (
              <>
                <span aria-hidden="true">·</span>
                <button type="button" onClick={() => background.showAll(layout.backgroundGroups)} className={hintLinkClass}>
                  {tSidebar("background.showAll")}
                </button>
              </>
            ) : null}
            {layout.backgroundGroups.some((key) => background.reveal.has(key)) ? (
              <>
                <span aria-hidden="true">·</span>
                <button type="button" onClick={background.hideAll} className={hintLinkClass}>
                  {tSidebar("background.hideAll")}
                </button>
              </>
            ) : null}
          </div>
        ) : null}
      </>
    );
  }

  /** The archived section, independent of foreground and background: pinned ones first, then by date. */
  function renderArchived(archived: SessionInfo[]) {
    const pinned = archived.filter((session) => session.attributes.pinned);
    const rows = archived
      .filter((session) => !session.attributes.pinned)
      .map((session) => ({ session, background: false }));
    const groups = dateGroups(rows, new Date(referenceTime));
    return (
      <>
        {renderPinned(pinned, groups.length > 0)}
        {groups.map(renderGroup)}
      </>
    );
  }

  function renderSearchResults(hits: SessionSearchHit[]) {
    if (search.failed || hits.length === 0) {
      const message = search.failed
        ? tSidebar("search.failed")
        : search.loading ? tSidebar("search.searching") : tSidebar("search.noResults");
      return <p className="px-3 py-4 text-center text-xs text-muted-foreground">{message}</p>;
    }
    return (
      <div className="space-y-0.5">
        {hits.map((hit) => renderSessionRow(overlayArchiving(hit.session, archivingSessionIds), { snippet: hit.snippet }))}
      </div>
    );
  }

  /**
   * `snippet` is the match excerpt of a fulltext search hit, shown under the title. A revealed `background` row is
   * greyed out; `inAutomation` leaves out the owner badge, which the group's heading already shows.
   */
  function renderSessionRow(
    session: SessionInfo,
    { snippet, background: revealed = false, inAutomation = false }: { snippet?: string | null; background?: boolean; inAutomation?: boolean } = {},
  ) {
    const active = session.session_id === activeSessionId;
    const inBackground = session.visibility === "background";
    const forwardWhy = session.foreground_reason ?? (session.foreground_cause ? tCause(session.foreground_cause) : null);
    const privateLabel = tSidebar("privateSession");
    const title = splitLeadingEmoji(session.title ?? "");
    const selectSession = (): void => {
      onNavigate();
      onSelect(session.session_id);
    };
    const handleRowKeyDown = (event: React.KeyboardEvent<HTMLDivElement>): void => {
      // Keys on the row's menu belong to the menu.
      if (event.target !== event.currentTarget || (event.key !== "Enter" && event.key !== " ")) {
        return;
      }
      event.preventDefault();
      selectSession();
    };

    return (
      <div
        key={session.session_id}
        role="button"
        tabIndex={0}
        onClick={selectSession}
        onKeyDown={handleRowKeyDown}
        aria-pressed={active}
        className={cn(
          "group relative cursor-pointer rounded-lg px-3 py-2 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2",
          // Room for the actions wherever they show; touch screens have no hover, so there they always show.
          "hover:pr-10 focus-visible:pr-10 has-focus-visible:pr-10 has-data-open:pr-10 pointer-coarse:pr-10",
          // Lifts the open menu over the rows below it, which are positioned too.
          "has-data-open:z-10",
          active ? "bg-primary/10 text-foreground" : "text-foreground/80 hover:bg-muted",
        )}
      >
        <div className="flex min-w-0 items-center gap-2.5">
          {/* The title's leading emoji stands in a column of its own; rows without one keep the slot, so text edges align.
              It is centred on the title and meta lines (20 + 2 + 16 px), not on a snippet or reason line below them. */}
          <span className={cn("flex h-[38px] w-7 shrink-0 items-center justify-center self-start text-[23px] leading-none", revealed && "opacity-60")} aria-hidden="true">
            {title.emoji === null ? null : emojiStyle === "mono" ? (
              <AutomationIcon icon={title.emoji} size={24} />
            ) : (
              <EmojiText text={title.emoji} />
            )}
          </span>
          <div className="min-w-0 flex-1">
            <div className="flex min-w-0 items-center gap-2.5 overflow-hidden">
              <div
                className={cn("min-w-0 flex-1 truncate text-sm font-medium", revealed && "text-muted-foreground")}
                title={session.title || session.session_id}
              >
                {session.title ? (
                  <EmojiText text={title.text} />
                ) : (
                  <span className="font-mono">{session.session_id}</span>
                )}
              </div>
              <SessionStatusIndicator status={session.status} />
              {inBackground ? (
                <RowIndicator label={tSidebar("background.backgroundSession")} className="text-muted-foreground"><EyeOff /></RowIndicator>
              ) : null}
              {session.attributes.unattended ? (
                <RowIndicator label={tSidebar("unattendedSession")} className="text-muted-foreground"><Bot /></RowIndicator>
              ) : null}
              {session.attributes.favorite ? (
                <RowIndicator label={tSidebar("favoriteSession")} className="text-primary"><Star /></RowIndicator>
              ) : null}
              {session.attributes.pinned ? (
                <RowIndicator label={tSidebar("pinnedSession")} className="text-primary"><Pin /></RowIndicator>
              ) : null}
            </div>
            {snippet ? (
              <div className="mt-0.5 line-clamp-2 break-words text-xs text-muted-foreground">
                <HighlightedText text={snippet} query={search.hitsQuery} />
              </div>
            ) : null}
            <div className="mt-0.5 flex min-w-0 items-center gap-1.5 overflow-hidden whitespace-nowrap text-xs text-muted-foreground">
              <span className="shrink-0">{formatTime(session.last_active)}</span>
              {session.owner && !inAutomation ? <OwnerBadge owner={session.owner} onOpen={openAutomation} /> : null}
              {session.attributes.private ? (
                <span className="inline-flex items-center" title={privateLabel}>
                  <Lock className="mt-px h-3 w-3 shrink-0" />
                  <span className="sr-only">{privateLabel}</span>
                </span>
              ) : null}
            </div>
            {/* Why the agent or carapace brought the session forward; the server clears it once the session goes back. */}
            {forwardWhy ? (
              <div className="mt-0.5 flex min-w-0 items-center gap-1.5 text-xs text-foreground/80">
                <BellRing className="h-3 w-3 shrink-0 text-primary" aria-hidden="true" />
                <span className="truncate" title={forwardWhy}>{forwardWhy}</span>
              </div>
            ) : null}
          </div>
        </div>
        <SessionRowMenu
          className="absolute right-1.5 top-1/2 -translate-y-1/2 opacity-0 group-hover:opacity-100 group-focus-visible:opacity-100 has-focus-visible:opacity-100 data-open:opacity-100 pointer-coarse:opacity-100"
          pinned={session.attributes.pinned}
          favorite={session.attributes.favorite}
          archived={session.attributes.archived}
          canArchive={canArchiveSession(session)}
          attributesDisabled={false}
          onTogglePinned={() => updateAttributes(session.session_id, { pinned: !session.attributes.pinned })}
          onToggleFavorite={() => updateAttributes(session.session_id, { favorite: !session.attributes.favorite })}
          onToggleArchived={() => runSidebarAttributeUpdate(onSetArchived(session.session_id, !session.attributes.archived).then(refreshSearch))}
          move={sessionMove(session, () =>
            runSidebarAttributeUpdate(onMoveSession(session.session_id, inBackground ? "foreground" : "background").then(refreshSearch)))}
          onDelete={(event) => {
            if (!shouldConfirmSessionDeletion(session, event)) return;
            void onDelete(session.session_id, { skipUnpushedWarning: event.shiftKey }).then(refreshSearch);
          }}
        />
      </div>
    );
  }

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center gap-2 py-2.5 pl-4 pr-3">
        <Link
          href="/"
          onClick={onNavigate}
          className="mr-auto flex min-w-0 items-center gap-1.5 rounded-sm text-sm font-semibold leading-none tracking-tight focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2"
        >
          <Image src={agentIcon(currentUser?.agentIcon)} alt="" width={18} height={18} aria-hidden="true" className="shrink-0" />
          <span className="truncate">{currentUser?.agentName?.trim() || t("app.name")}</span>
        </Link>
        {appNavigation ? null : <button
          ref={searchToggleRef}
          type="button"
          onClick={() => (searchVisible ? closeSearch() : setSearchOpen(true))}
          aria-expanded={searchVisible}
          title={tSidebar("search.placeholder")}
          aria-label={tSidebar("search.placeholder")}
          className={cn(
            "shrink-0 rounded-lg p-2 transition-colors hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
            searchVisible ? "text-primary" : "text-muted-foreground hover:text-foreground",
          )}
        >
          <Search className="h-4 w-4" />
        </button>}
        <NewSessionButton
          onCreate={(options) => {
            onNavigate();
            onNew(options);
          }}
          disabled={loading}
        />
      </div>

      {/* Session search, on demand */}
      {searchVisible ? <div className="px-3 pb-1">
        <div className="flex items-center gap-1.5 rounded-lg border border-border bg-background pl-2.5 pr-1 focus-within:ring-2 focus-within:ring-ring">
          {search.loading ? (
            <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-muted-foreground" aria-hidden="true" />
          ) : (
            <Search className="h-3.5 w-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
          )}
          <input
            ref={searchInputRef}
            type="text"
            enterKeyHint="search"
            value={searchQuery}
            onChange={(event) => setSearchQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Escape") {
                event.preventDefault();
                closeSearch();
              }
            }}
            placeholder={tSidebar("search.placeholder")}
            aria-label={tSidebar("search.placeholder")}
            className="min-w-0 flex-1 bg-transparent py-1.5 text-base outline-none placeholder:text-muted-foreground sm:text-sm"
          />
          <div
            role="radiogroup"
            aria-label={tSidebar("search.mode")}
            className="flex shrink-0 rounded-md bg-muted p-0.5 text-[11px] font-medium"
          >
            {SEARCH_MODES.map((mode) => (
              <button
                key={mode}
                type="button"
                role="radio"
                aria-checked={searchMode === mode}
                title={tSidebar(`search.${mode}Hint`)}
                onClick={() => setSearchMode(mode)}
                className={cn(
                  "rounded px-1.5 py-0.5 transition-colors",
                  searchMode === mode
                    ? "bg-background text-foreground shadow-sm"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                {tSidebar(`search.${mode}`)}
              </button>
            ))}
          </div>
          <button
            type="button"
            onClick={closeSearch}
            title={tSidebar("search.close")}
            aria-label={tSidebar("search.close")}
            className="shrink-0 rounded-md p-1 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      </div> : null}

      {/* Session list, or the app's sections on pages other than the chat */}
      <div ref={scrollRootRef} className="flex-1 overflow-y-auto px-3 py-2">
        <div className="space-y-4">
          <SandboxUsageBanner usage={sandboxUsage} />
          {appNavigation ? <AppNavigation
              isAdmin={isAdmin}
              onNavigate={onNavigate}
              chatsAttention={chatsAttention(
                [...layout.pinned, ...layout.groups.flatMap((group) => group.rows.map((row) => row.session)), ...archivedSessions],
                layout.background,
              )}
            /> : searching ? renderSearchResults(searchHits) : (
            <>
              {renderSessionList()}
              {archivedSessions.length > 0 ? (
                <div className="space-y-4">
                  <div className="px-3 pb-1 text-xs font-medium text-muted-foreground">
                    {tSidebar("sections.archived")}
                  </div>
                  {renderArchived(archivedSessions)}
                </div>
              ) : null}
              {sessions.length === 0 && !loading && (
                <p className="px-3 py-4 text-center text-xs text-muted-foreground">
                  {tSidebar("empty")}
                </p>
              )}
              {hasMore || loadingMore ? (
                <div ref={loadMoreRef} className="px-3 py-2">
                  {loadingMore ? (
                    <div className="flex items-center justify-center gap-2 text-xs text-muted-foreground">
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      {tSidebar("loadingMore")}
                    </div>
                  ) : (
                    <div className="h-4" aria-hidden="true" />
                  )}
                </div>
              ) : null}
            </>
          )}
        </div>
      </div>

      <SidebarFooter
        server={server}
        token={token}
        currentUser={currentUser}
        isAdmin={isAdmin}
        frontendVersion={frontendVersion}
        backendVersion={backendVersion}
        githubUrl={githubUrl}
        onNavigate={onNavigate}
        onDisconnect={onDisconnect}
      />
    </div>
  );
}
