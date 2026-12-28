from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from ..memory.models import PeriodDigest, Provenance, SessionExtraction, TaskEstimate
from ..model_catalog import CatalogModel
from ..models.automations import AutomationDefinition
from ..models.compaction import SessionCompaction
from ..models.config import Secret
from ..models.session import SessionState
from ..models.user import UserConfig
from ..notifications.models import NotificationSubscription
from ..sandbox.snapshot import SessionSandboxSnapshot
from ..usage import LlmContext, LlmRequestLog, UsageTracker
from .base import Base, JsonType, ModelMessagesJson, PydanticJson, UtcDateTime

# SQLite only autoincrements an "INTEGER PRIMARY KEY" rowid alias; a BIGINT primary key
# does not autoincrement there. Use a 64-bit type on real databases, plain INTEGER on SQLite.
AutoBigInt = BigInteger().with_variant(Integer(), "sqlite")


class User(Base):
    __tablename__ = "users"

    username: Mapped[str] = mapped_column(String(256), primary_key=True)
    password_hash: Mapped[str] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    token_version: Mapped[int] = mapped_column(Integer, default=1)
    display_name: Mapped[str] = mapped_column(Text, default="")
    email: Mapped[str | None] = mapped_column(Text, nullable=True)
    roles: Mapped[list[str]] = mapped_column(JsonType, default=list)
    # Full per-user settings (credentials, channels, git, default models, budgets).
    config: Mapped[UserConfig] = mapped_column(PydanticJson(UserConfig))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime)
    password_changed_at: Mapped[datetime] = mapped_column(UtcDateTime)
    last_login_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)


class DeletedUsername(Base):
    __tablename__ = "deleted_usernames"

    username: Mapped[str] = mapped_column(String(256), primary_key=True)


class AuthSessionRow(Base):
    __tablename__ = "auth_sessions"

    id: Mapped[str] = mapped_column(String(256), primary_key=True)
    user: Mapped[str] = mapped_column(String(256), index=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    expires_at: Mapped[datetime] = mapped_column(UtcDateTime, index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    user_agent: Mapped[str] = mapped_column(Text, default="")


class ArtifactRow(Base):
    __tablename__ = "artifacts"

    owner: Mapped[str] = mapped_column(String(256), ForeignKey("users.username", ondelete="CASCADE"), primary_key=True)
    slug: Mapped[str] = mapped_column(String(256), primary_key=True)
    share_token: Mapped[str | None] = mapped_column(String(256), nullable=True)
    shared_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)

    __table_args__ = (UniqueConstraint("share_token", name="uq_artifacts_share_token"),)


class SkillUsageRow(Base):
    """When a user last activated a skill with ``read_skill``: runtime data, so not in ``users.config``."""

    __tablename__ = "skill_usage"

    user: Mapped[str] = mapped_column(String(256), ForeignKey("users.username", ondelete="CASCADE"), primary_key=True)
    skill: Mapped[str] = mapped_column(String(256), primary_key=True)
    last_used_at: Mapped[datetime] = mapped_column(UtcDateTime)


class AutomationRow(Base):
    __tablename__ = "automations"

    id: Mapped[str] = mapped_column(String(256), primary_key=True)
    user: Mapped[str] = mapped_column(String(256), index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    name: Mapped[str] = mapped_column(Text)
    prompt: Mapped[str] = mapped_column(Text)
    memory_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    # Full automation definition (triggers, modes, model overrides); id/user/enabled/name/prompt/
    # memory_enabled above are queryable projections kept in sync on write.
    data: Mapped[AutomationDefinition] = mapped_column(PydanticJson(AutomationDefinition))


class AutomationRunRow(Base):
    """One run of an automation, from its trigger to the end of the turn that answered it (see docs/automations.md,
    "Run history")."""

    __tablename__ = "automation_runs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    automation_id: Mapped[str] = mapped_column(String(256), ForeignKey("automations.id", ondelete="CASCADE"))
    session_id: Mapped[str] = mapped_column(String(256), ForeignKey("sessions.session_id", ondelete="CASCADE"))
    trigger_kind: Mapped[str] = mapped_column(String(16))
    triggered_at: Mapped[datetime] = mapped_column(UtcDateTime)
    outcome: Mapped[str] = mapped_column(String(16))
    turn_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # The user messages of that turn: the run's share of the turn's cost is one of them.
    turn_messages: Mapped[int | None] = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)

    __table_args__ = (
        Index("ix_automation_runs_automation_triggered", "automation_id", "triggered_at"),
        Index("ix_automation_runs_session_turn", "session_id", "turn_id"),
    )


class NotificationSubscriptionRow(Base):
    __tablename__ = "notification_subscriptions"

    id: Mapped[str] = mapped_column(String(256), primary_key=True)
    user: Mapped[str] = mapped_column(String(256), index=True)
    endpoint: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(UtcDateTime, index=True)
    # Full subscription (keys, prefs, device, timestamps); columns above are the index.
    data: Mapped[NotificationSubscription] = mapped_column(PydanticJson(NotificationSubscription))

    __table_args__ = (UniqueConstraint("user", "endpoint", name="uq_subscription_user_endpoint"),)


class SessionRow(Base):
    __tablename__ = "sessions"

    session_id: Mapped[str] = mapped_column(String(256), primary_key=True)
    user: Mapped[str] = mapped_column(String(256), index=True)
    # Who started the session (SessionOrigin), and what it belongs to now (SessionOwner, both NULL for none).
    origin: Mapped[str] = mapped_column(String(16), index=True)
    owner_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    owner_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    last_active: Mapped[datetime] = mapped_column(UtcDateTime, index=True)
    archived: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    pinned: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    favorite: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    visibility: Mapped[str] = mapped_column(String(16), default="foreground", index=True)
    # Read tracking, outside the state blob: a presence heartbeat marking a session read must not
    # race a running turn that saves its whole state. Unread while last_reply_at > last_read_at.
    last_reply_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    last_read_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    # Full session state (attributes, budget, model names, approved operations, knowledge
    # bookkeeping); the scalar columns above are queryable projections kept in sync on write.
    # Nullable: a database may still hold owner-only rows without a state.
    state: Mapped[SessionState | None] = mapped_column(PydanticJson(SessionState), nullable=True)
    # Latest sandbox/container status snapshot for this session (UI display).
    sandbox_snapshot: Mapped[SessionSandboxSnapshot | None] = mapped_column(
        PydanticJson(SessionSandboxSnapshot), nullable=True
    )

    __table_args__ = (
        CheckConstraint("(owner_kind IS NULL) = (owner_id IS NULL)", name="ck_sessions_owner_complete"),
        Index("ix_sessions_owner", "owner_kind", "owner_id"),
    )


class PendingNotificationRow(Base):
    """A push a device may still show: the push service took it, and not yet its clear."""

    __tablename__ = "pending_notifications"

    session_id: Mapped[str] = mapped_column(
        String(256), ForeignKey("sessions.session_id", ondelete="CASCADE"), primary_key=True
    )
    notif_id: Mapped[str] = mapped_column(String(256), primary_key=True)
    subscription_id: Mapped[str] = mapped_column(
        String(256), ForeignKey("notification_subscriptions.id", ondelete="CASCADE"), primary_key=True
    )


class SessionHistoryRow(Base):
    __tablename__ = "session_history"

    session_id: Mapped[str] = mapped_column(
        String(256), ForeignKey("sessions.session_id", ondelete="CASCADE"), primary_key=True
    )
    # pydantic-ai conversation history, read/written as a whole.
    messages: Mapped[list[Any]] = mapped_column(ModelMessagesJson, default=list)


class SessionEventRow(Base):
    __tablename__ = "session_events"

    id: Mapped[int] = mapped_column(AutoBigInt, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(
        String(256), ForeignKey("sessions.session_id", ondelete="CASCADE"), index=True
    )
    seq: Mapped[int] = mapped_column(Integer)
    timestamp: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    # Heterogeneous UI/display event payload (messages, tool calls, approvals, ...).
    data: Mapped[dict[str, Any]] = mapped_column(JsonType)

    __table_args__ = (Index("ix_session_events_session_seq", "session_id", "seq"),)


class SessionUsageRow(Base):
    __tablename__ = "session_usage"

    session_id: Mapped[str] = mapped_column(
        String(256), ForeignKey("sessions.session_id", ondelete="CASCADE"), primary_key=True
    )
    tracker: Mapped[UsageTracker] = mapped_column(PydanticJson(UsageTracker))


class SessionLlmRequestRow(Base):
    __tablename__ = "session_llm_requests"

    session_id: Mapped[str] = mapped_column(
        String(256), ForeignKey("sessions.session_id", ondelete="CASCADE"), primary_key=True
    )
    log: Mapped[LlmRequestLog] = mapped_column(PydanticJson(LlmRequestLog))


class SessionLlmContextRow(Base):
    """Latest LLM context per session and agent role, overwritten on every request."""

    __tablename__ = "session_llm_contexts"

    session_id: Mapped[str] = mapped_column(
        String(256), ForeignKey("sessions.session_id", ondelete="CASCADE"), primary_key=True
    )
    role: Mapped[str] = mapped_column(String(32), primary_key=True)
    context: Mapped[LlmContext] = mapped_column(PydanticJson(LlmContext))


class SessionSpanRow(Base):
    """One timing span of a finished turn (see docs/debug-view.md, "Timeline")."""

    __tablename__ = "session_spans"

    session_id: Mapped[str] = mapped_column(
        String(256), ForeignKey("sessions.session_id", ondelete="CASCADE"), primary_key=True
    )
    span_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    turn_id: Mapped[str] = mapped_column(String(32))
    parent_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    kind: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(UtcDateTime)
    ended_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(16))
    attrs: Mapped[dict[str, Any]] = mapped_column(JsonType)

    __table_args__ = (
        Index("ix_session_spans_session_turn", "session_id", "turn_id"),
        # A session's latest root span (SessionManager.failed_sessions) without reading its child spans.
        Index("ix_session_spans_session_parent_started", "session_id", "parent_id", "started_at"),
    )


class SessionQueueRow(Base):
    """A user message or run waiting for the agent (see docs/session-controls.md#message-queue).

    Its own table, not the session state: a running turn writes the state back whole, and would
    undo a change to the queue made meanwhile.
    """

    __tablename__ = "session_queue"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(256), ForeignKey("sessions.session_id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)
    # A TurnMessage: content, attachments, trigger and, for a run, its run_context.
    message: Mapped[dict[str, Any]] = mapped_column(JsonType)
    send_now: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)

    __table_args__ = (Index("ix_session_queue_session_position", "session_id", "position"),)


class SessionCompactionRow(Base):
    __tablename__ = "session_compaction"

    session_id: Mapped[str] = mapped_column(
        String(256), ForeignKey("sessions.session_id", ondelete="CASCADE"), primary_key=True
    )
    # Compaction summary tree (folded-turn summaries).
    tree: Mapped[SessionCompaction] = mapped_column(PydanticJson(SessionCompaction))


class SessionAuditRow(Base):
    __tablename__ = "session_audit"

    id: Mapped[int] = mapped_column(AutoBigInt, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(
        String(256), ForeignKey("sessions.session_id", ondelete="CASCADE"), index=True
    )
    timestamp: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    # Security audit entry payload (AuditEntry dump; stored loosely for append-only logging).
    data: Mapped[dict[str, Any]] = mapped_column(JsonType)


class SessionSentinelRow(Base):
    __tablename__ = "session_sentinel"

    session_id: Mapped[str] = mapped_column(
        String(256), ForeignKey("sessions.session_id", ondelete="CASCADE"), primary_key=True
    )
    # The sentinel's shadow conversation (pydantic-ai history), read/written as a whole.
    messages: Mapped[list[Any]] = mapped_column(ModelMessagesJson, default=list)
    # How many action log entries (by seq) the shadow conversation has already been told about.
    synced_entries: Mapped[int] = mapped_column(Integer, default=0)
    eval_count: Mapped[int] = mapped_column(Integer, default=0)
    # Whether a compaction may have folded the agent's skill reads out of `messages`.
    skill_reads_due: Mapped[bool] = mapped_column(Boolean, default=False)


class SessionActionLogRow(Base):
    __tablename__ = "session_action_log"

    id: Mapped[int] = mapped_column(AutoBigInt, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(256), ForeignKey("sessions.session_id", ondelete="CASCADE"))
    seq: Mapped[int] = mapped_column(Integer)
    # One ActionLogEntry dump, discriminated by its ``type``.
    data: Mapped[dict[str, Any]] = mapped_column(JsonType)

    __table_args__ = (UniqueConstraint("session_id", "seq", name="uq_session_action_log_seq"),)


class SandboxTokenRow(Base):
    __tablename__ = "sandbox_tokens"

    session_id: Mapped[str] = mapped_column(
        String(256), ForeignKey("sessions.session_id", ondelete="CASCADE"), primary_key=True
    )
    token: Mapped[str] = mapped_column(String(128), unique=True, index=True)


class ApiKeyRow(Base):
    __tablename__ = "api_keys"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # uuid4 hex
    prefix: Mapped[str] = mapped_column(String(16), unique=True, index=True)  # non-secret lookup handle
    secret_hash: Mapped[str] = mapped_column(String(128))  # sha256 hex of the full token
    # Owning user; ON DELETE CASCADE drops keys with their user so a reused username can't inherit them.
    user: Mapped[str] = mapped_column(String(256), ForeignKey("users.username", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(Text, default="")
    # Granted scopes as "scope:access" strings (e.g. "sessions:write", "automations:read").
    scopes: Mapped[list[str]] = mapped_column(JsonType, default=list)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    last_used_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True, index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)


class UserCodexCredentialsRow(Base):
    """A user's ChatGPT subscription (OpenAI Codex) OAuth credentials.

    Its own table rather than part of ``User.config``: settings saves read-modify-write that blob
    and would clobber a refresh token rotated in between, and refresh tokens are single-use.
    """

    __tablename__ = "user_codex_credentials"

    user: Mapped[str] = mapped_column(String(256), ForeignKey("users.username", ondelete="CASCADE"), primary_key=True)
    access_token: Mapped[str] = mapped_column(Text)
    refresh_token: Mapped[str] = mapped_column(Text)
    account_id: Mapped[str] = mapped_column(Text)
    # Display only: the ChatGPT login is not guaranteed to carry an email claim.
    email: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime)


class ModelConnectionRow(Base):
    """A ModelConnection; the columns are its fields."""

    __tablename__ = "model_connections"

    prefix: Mapped[str] = mapped_column(String(256), primary_key=True)
    type: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(Text)
    base_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    api: Mapped[str | None] = mapped_column(String(16), nullable=True)
    other_provider: Mapped[str | None] = mapped_column(String(128), nullable=True)
    api_key: Mapped[Secret | None] = mapped_column(PydanticJson(Secret), nullable=True)
    enabled: Mapped[bool] = mapped_column(server_default=true())


class ModelRow(Base):
    __tablename__ = "models"

    id: Mapped[str] = mapped_column(String(256), primary_key=True)
    connection: Mapped[str] = mapped_column(String(256), ForeignKey("model_connections.prefix"), index=True)
    # The provider's name of the model.
    name: Mapped[str] = mapped_column(Text)
    # The explicitly set fields of the AvailableModelEntry, without the ones above.
    data: Mapped[dict[str, Any]] = mapped_column(JsonType)
    # What the provider said about the model when it was last listed.
    catalog: Mapped[CatalogModel | None] = mapped_column(PydanticJson(CatalogModel), nullable=True)
    gone: Mapped[bool] = mapped_column(server_default=false())


class ModelConnectionSyncRow(Base):
    """A ConnectionSync; the columns are its fields.

    No foreign key: saving the agent config deletes and inserts all connections, which must not touch this.
    """

    __tablename__ = "model_connection_syncs"

    prefix: Mapped[str] = mapped_column(String(256), primary_key=True)
    synced_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    unreachable_since: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class PlatformSettingRow(Base):
    __tablename__ = "platform_settings"

    # Section key ('agent' scalar settings, 'sessions' SessionsConfig dump).
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    data: Mapped[dict[str, Any]] = mapped_column(JsonType)


# Partial index predicates, valid on both SQLite and PostgreSQL.
_OPEN_MEMORY_TASK = text("status IN ('pending', 'queued', 'running')")
_IS_CURRENT = text("is_current")


class MemoryTaskRow(Base):
    __tablename__ = "memory_tasks"

    id: Mapped[int] = mapped_column(AutoBigInt, primary_key=True, autoincrement=True)
    user: Mapped[str] = mapped_column(String(256), ForeignKey("users.username", ondelete="CASCADE"), index=True)
    # TaskKind / TaskStatus / BlockedReason / SpawnedBy values (memory.models).
    kind: Mapped[str] = mapped_column(String(32))
    # Session id, week key (2026-W36), month key (2026-09) or the username (mirror).
    target: Mapped[str] = mapped_column(String(256))
    status: Mapped[str] = mapped_column(String(16), index=True)
    # Period the target falls into, for period filters: the session's week (first user message)
    # for extractions, the target itself for digests. NULL for mirror (and month digests' week).
    week_key: Mapped[str | None] = mapped_column(String(16), nullable=True, index=True)
    month_key: Mapped[str | None] = mapped_column(String(16), nullable=True, index=True)
    # Model of the latest estimate, replaced by the model that actually ran on completion.
    model: Mapped[str | None] = mapped_column(String(256), nullable=True)
    blocked_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    spawned_by: Mapped[str] = mapped_column(String(16))
    model_override: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    estimate: Mapped[TaskEstimate | None] = mapped_column(PydanticJson(TaskEstimate), nullable=True)
    provenance: Mapped[Provenance | None] = mapped_column(PydanticJson(Provenance), nullable=True)
    # What every attempt so far was billed, summed; a retry never resets it. Cost in integer
    # micro-USD because SQLite stores NUMERIC as float. billed_at is the latest billed finish.
    billed_input_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    billed_output_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    billed_cost_micro_usd: Mapped[int] = mapped_column(BigInteger, default=0)
    billed_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True, index=True)
    # Produced extraction or digest id (table depends on kind).
    result_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    queued_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)

    __table_args__ = (
        Index(
            "uq_memory_tasks_open",
            "user",
            "kind",
            "target",
            unique=True,
            sqlite_where=_OPEN_MEMORY_TASK,
            postgresql_where=_OPEN_MEMORY_TASK,
        ),
    )


class MemorySessionExtractionRow(Base):
    __tablename__ = "memory_session_extractions"

    id: Mapped[int] = mapped_column(AutoBigInt, primary_key=True, autoincrement=True)
    user: Mapped[str] = mapped_column(String(256), ForeignKey("users.username", ondelete="CASCADE"), index=True)
    session_id: Mapped[str] = mapped_column(
        String(256), ForeignKey("sessions.session_id", ondelete="CASCADE"), index=True
    )
    week_key: Mapped[str] = mapped_column(String(16), index=True)
    month_key: Mapped[str] = mapped_column(String(16), index=True)
    # Older rows stay as version history (other models, prompt versions, inputs).
    is_current: Mapped[bool] = mapped_column(Boolean)
    input_hash: Mapped[str] = mapped_column(String(64))
    # Projections of provenance, kept queryable for "outdated" filters.
    model: Mapped[str] = mapped_column(String(256))
    prompt_version: Mapped[str] = mapped_column(String(64))
    input_format_version: Mapped[int] = mapped_column(Integer)
    provenance: Mapped[Provenance] = mapped_column(PydanticJson(Provenance))
    extraction: Mapped[SessionExtraction] = mapped_column(PydanticJson(SessionExtraction))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)

    __table_args__ = (
        Index(
            "uq_memory_session_extractions_current",
            "session_id",
            unique=True,
            sqlite_where=_IS_CURRENT,
            postgresql_where=_IS_CURRENT,
        ),
    )


class MemoryFactRow(Base):
    """Queryable projection of the facts in current extractions, rewritten on re-extraction."""

    __tablename__ = "memory_facts"

    id: Mapped[int] = mapped_column(AutoBigInt, primary_key=True, autoincrement=True)
    user: Mapped[str] = mapped_column(String(256), ForeignKey("users.username", ondelete="CASCADE"), index=True)
    extraction_id: Mapped[int] = mapped_column(
        AutoBigInt, ForeignKey("memory_session_extractions.id", ondelete="CASCADE"), index=True
    )
    session_id: Mapped[str] = mapped_column(String(256))
    category: Mapped[str] = mapped_column(String(16), index=True)
    subject: Mapped[str | None] = mapped_column(Text, nullable=True)
    statement: Mapped[str] = mapped_column(Text)
    source_kind: Mapped[str] = mapped_column(String(16))
    confidence: Mapped[str] = mapped_column(String(16))
    durability: Mapped[str] = mapped_column(String(16))
    valid_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    source_seqs: Mapped[list[int]] = mapped_column(JsonType)
    week_key: Mapped[str] = mapped_column(String(16), index=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)


class MemoryDigestRow(Base):
    __tablename__ = "memory_digests"

    id: Mapped[int] = mapped_column(AutoBigInt, primary_key=True, autoincrement=True)
    user: Mapped[str] = mapped_column(String(256), ForeignKey("users.username", ondelete="CASCADE"))
    level: Mapped[str] = mapped_column(String(8))
    period_key: Mapped[str] = mapped_column(String(16))
    is_current: Mapped[bool] = mapped_column(Boolean)
    # list[CoverageEntry] dumps: the source records this digest consumed.
    coverage: Mapped[list[dict[str, str]]] = mapped_column(JsonType)
    coverage_hash: Mapped[str] = mapped_column(String(64))
    # Projections of provenance, kept queryable for "outdated" filters.
    model: Mapped[str] = mapped_column(String(256))
    prompt_version: Mapped[str] = mapped_column(String(64))
    input_format_version: Mapped[int] = mapped_column(Integer)
    provenance: Mapped[Provenance] = mapped_column(PydanticJson(Provenance))
    digest: Mapped[PeriodDigest] = mapped_column(PydanticJson(PeriodDigest))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)

    __table_args__ = (
        Index("ix_memory_digests_period", "user", "level", "period_key"),
        Index(
            "uq_memory_digests_current",
            "user",
            "level",
            "period_key",
            unique=True,
            sqlite_where=_IS_CURRENT,
            postgresql_where=_IS_CURRENT,
        ),
    )
