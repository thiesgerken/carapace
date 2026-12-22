from __future__ import annotations

import os
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    IPvAnyNetwork,
    SecretStr,
    computed_field,
    field_serializer,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from ..model_catalog.record import CatalogModel
from ..notifications.models import NotificationsConfig
from .session import SessionBudget

OPENAI_COMPATIBLE_PROVIDERS = {"openai", "openai-chat", "openai-responses"}
# Authenticates with each user's own ChatGPT subscription instead of a platform API key.
CODEX_PROVIDER = "openai-codex"
# Billed as a flat-rate subscription, not per token: their usage has an equivalent list price but no actual cost.
SUBSCRIPTION_PROVIDERS = frozenset({CODEX_PROVIDER})


class ConfigModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ModelOrigin(BaseModel):
    """The provider that serves a model and the model's name there, which decide what its usage costs.

    A model ID can't tell: it is free-form. Usage is stored with its origin, so that it keeps its price after
    the model left the catalog.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    # None only for usage from before origins were stored, of a model whose ID named no provider and that had
    # already left the catalog (migration 0036).
    provider: str | None
    name: str

    @property
    def is_subscription(self) -> bool:
        """Whether usage is covered by a subscription instead of billed per token."""
        return self.provider in SUBSCRIPTION_PROVIDERS


class Secret(ConfigModel):
    """Flexible secret source: raw value, environment variable, or file.

    Accepts a plain string as shorthand for ``Secret(raw="...")``.
    Resolution priority: raw > env > file.
    """

    raw: str | None = Field(default=None, repr=False)
    env: str | None = None
    file: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _accept_plain_string(cls, data: Any) -> Any:
        if isinstance(data, str):
            return {"raw": data}
        return data

    def resolve(self) -> SecretStr:
        """Return the resolved secret value.

        Raises ``ValueError`` when no source is configured or the
        configured source (env var / file) does not exist or can't be read.
        """
        if self.raw is not None:
            return SecretStr(self.raw)
        if self.env is not None:
            val = os.environ.get(self.env)
            if val is None:
                raise ValueError(f"Environment variable {self.env!r} is not set")
            return SecretStr(val)
        if self.file is not None:
            path = Path(self.file)
            if not path.exists():
                raise ValueError(f"Secret file {self.file!r} does not exist")
            try:
                return SecretStr(path.read_text().strip())
            except OSError as exc:
                raise ValueError(f"Secret file {self.file!r} can't be read: {exc.strerror}") from exc
        raise ValueError("Secret has no source configured (set raw, env, or file)")


class JwtCookieConfig(ConfigModel):
    name: str = "carapace_session"
    issuer: str = "carapace"
    audience: str = "carapace-web"
    ttl_seconds: int = Field(default=60 * 60 * 24 * 14, ge=60)
    secure: bool = False
    same_site: Literal["lax", "strict", "none"] = "lax"


class AuthConfig(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CARAPACE_AUTH_", env_nested_delimiter="__", extra="forbid")

    cookie: JwtCookieConfig = JwtCookieConfig()


# Context window assumed for catalog rows (or unknown models) without max_input_tokens.
DEFAULT_CONTEXT_WINDOW_TOKENS = 200_000


def default_compaction_threshold(window: int) -> int:
    """Compact at 60 % of the context window: room for the system prompt, the next request and the
    model's answer. Capped at 250k because huge windows get slow and expensive long before they fill.

    The settings UI mirrors this formula for its placeholder (``defaultCompactionThreshold``).
    """
    return min(window * 6 // 10, 250_000)


class ConnectionType(StrEnum):
    litellm = "litellm"
    openai = "openai"
    anthropic = "anthropic"
    google = "google"
    google_vertex = "google-vertex"
    openrouter = "openrouter"
    openai_compatible = "openai-compatible"
    chatgpt = "chatgpt"
    # Any other pydantic-ai provider, with its credentials from the environment. Only migrated catalogs have it.
    other = "other"


# The types an admin may switch between: a catalog migrated from per-model endpoints can't tell a LiteLLM proxy
# from other OpenAI-compatible servers. Both have the same model origins, so usage keeps its price.
SELF_HOSTED_CONNECTION_TYPES = frozenset({ConnectionType.litellm, ConnectionType.openai_compatible})
OPENAI_API_CONNECTION_TYPES = SELF_HOSTED_CONNECTION_TYPES | {ConnectionType.openai}

OpenAIApi = Literal["chat", "responses"]

_PROVIDER_BY_TYPE = {
    ConnectionType.anthropic: "anthropic",
    ConnectionType.google: "google-gla",
    ConnectionType.google_vertex: "google-vertex",
    ConnectionType.openrouter: "openrouter",
    ConnectionType.chatgpt: CODEX_PROVIDER,
}
_CONNECTION_NAMES = {
    ConnectionType.anthropic: "Anthropic",
    ConnectionType.google: "Google AI Studio",
    ConnectionType.google_vertex: "Google Vertex",
    ConnectionType.openrouter: "OpenRouter",
    ConnectionType.chatgpt: "ChatGPT subscription",
}


class ModelConnection(ConfigModel):
    """One endpoint plus one credential, shared by all models that belong to it."""

    # Starts the ID of every model added to the connection and identifies the connection itself, so it never changes.
    prefix: str = Field(min_length=1)
    type: ConnectionType
    name: str = Field(min_length=1)
    # Required for self-hosted servers. The other types always use the provider's own endpoint.
    base_url: str | None = None
    # Which OpenAI API to call. Required for the types that offer both.
    api: OpenAIApi | None = None
    # The pydantic-ai provider of an ``other`` connection.
    other_provider: str | None = None
    # None leaves the credentials to the environment (ANTHROPIC_API_KEY and the like).
    api_key: Secret | None = Field(default=None, exclude=True, repr=False)
    # Nothing contacts the provider of a disabled connection, and none of its models can be used.
    enabled: bool = True

    @model_validator(mode="after")
    def _validate_fields_of_type(self) -> ModelConnection:
        if ":" in self.prefix:
            raise ValueError("the prefix of a connection must not contain a colon")
        for field_name, value, types in (
            ("base_url", self.base_url, SELF_HOSTED_CONNECTION_TYPES),
            ("api", self.api, OPENAI_API_CONNECTION_TYPES),
            ("other_provider", self.other_provider, {ConnectionType.other}),
        ):
            if (value is not None) != (self.type in types):
                problem = "requires" if self.type in types else "does not take"
                raise ValueError(f"a connection of type {self.type.value!r} {problem} {field_name}")
        if self.api_key is not None and self.type in (ConnectionType.chatgpt, ConnectionType.other):
            raise ValueError(f"a connection of type {self.type.value!r} does not take api_key")
        return self

    @classmethod
    def from_environment(cls, provider: str) -> ModelConnection:
        """The connection to *provider*'s own endpoint, with the credentials from the environment."""
        if provider in OPENAI_COMPATIBLE_PROVIDERS:
            api: OpenAIApi = "chat" if provider == "openai-chat" else "responses"
            return cls(prefix=provider, type=ConnectionType.openai, name="OpenAI", api=api)
        for connection_type, type_provider in _PROVIDER_BY_TYPE.items():
            if provider == type_provider:
                return cls(prefix=provider, type=connection_type, name=_CONNECTION_NAMES[connection_type])
        return cls(prefix=provider, type=ConnectionType.other, name=provider, other_provider=provider)

    @property
    def provider(self) -> str:
        """The pydantic-ai provider that serves the models."""
        if self.other_provider is not None:
            return self.other_provider
        if self.api is not None:
            return f"openai-{self.api}"
        return _PROVIDER_BY_TYPE[self.type]


class ConnectionSync(ConfigModel):
    """How the last catalog syncs of a connection went."""

    # The last successful one.
    synced_at: datetime | None = None
    # The first failure since then, and what the admin should know about the latest one.
    unreachable_since: datetime | None = None
    error: str | None = None


class AvailableModelEntry(ConfigModel):
    """One model of the catalog. The shorthand ``provider:name`` connects through the environment's credentials.

    An unset field follows the provider. ``input_limit``, ``context_window``, ``compaction_threshold`` and
    ``accepts_images`` are the values that apply.
    """

    connection: ModelConnection = Field(exclude=True)
    # What the provider said about the model when it was last listed. None if it never was.
    catalog: CatalogModel | None = Field(default=None, exclude=True)
    # The provider no longer lists the model. It still works for whoever uses it, but is no longer offered.
    gone: bool = Field(default=False, exclude=True)
    name: str = Field(
        description="Provider-specific model name sent to that API.",
    )
    id: str | None = Field(
        default=None,
        description="Stable id for this row (model switches, API). Defaults to the connection's prefix and the name.",
    )
    max_input_tokens: int | None = None
    compaction_threshold_tokens: int | None = Field(
        default=None,
        ge=1,
        description="Context tokens that trigger automatic compaction (see default_compaction_threshold).",
    )
    thinking: bool | Literal["minimal", "low", "medium", "high", "xhigh"] | None = Field(
        default=None,
        description="Enable model thinking/reasoning. true/false to toggle, or an effort level.",
    )
    thinking_budget_tokens: int | None = Field(
        default=None,
        ge=0,
        description="Optional llama.cpp reasoning budget for OpenAI-compatible rows.",
    )
    vision: bool | None = Field(
        default=None,
        description="Model accepts image input; enables raw-image read-tool results. Off if the provider doesn't say.",
    )
    enabled: bool = Field(
        default=True,
        description="The model's own setting. Whether it can be used also depends on its connection, see ``usable``.",
    )

    @model_validator(mode="before")
    @classmethod
    def _coerce_shorthand_string(cls, data: Any) -> Any:
        if isinstance(data, str):
            if ":" not in data:
                msg = f"model string must be 'provider:name', got {data!r}"
                raise ValueError(msg)
            provider, name = data.split(":", 1)
            return {"connection": ModelConnection.from_environment(provider), "name": name}
        return data

    @model_validator(mode="after")
    def _validate_thinking_budget(self) -> AvailableModelEntry:
        if self.thinking_budget_tokens is not None and self.connection.type not in OPENAI_API_CONNECTION_TYPES:
            raise ValueError("thinking_budget_tokens is only supported for OpenAI and OpenAI-compatible connections")
        return self

    @property
    def model_id(self) -> str:
        return self.id if self.id is not None else f"{self.connection.prefix}:{self.name}"

    @computed_field
    @property
    def provider(self) -> str:
        return self.connection.provider

    @property
    def usable(self) -> bool:
        """Unusable models are hidden from pickers and rejected by the LLM call."""
        return self.enabled and self.connection.enabled

    @property
    def origin(self) -> ModelOrigin:
        return ModelOrigin(provider=self.provider, name=self.name)

    @property
    def input_limit(self) -> int | None:
        """The context window as far as it is known."""
        return self.max_input_tokens or (self.catalog.context_window if self.catalog is not None else None)

    @property
    def context_window(self) -> int:
        return self.input_limit or DEFAULT_CONTEXT_WINDOW_TOKENS

    @property
    def compaction_threshold(self) -> int:
        own = self.compaction_threshold_tokens
        # The provider can shrink the window below a stored threshold at any time.
        if own is not None and own < self.context_window:
            return own
        return default_compaction_threshold(self.context_window)

    @property
    def accepts_images(self) -> bool:
        if self.vision is not None:
            return self.vision
        return self.catalog is not None and self.catalog.vision is True

    def with_applied_values(self) -> AvailableModelEntry:
        """A copy for readers that don't know the provider's values. Not to be stored, it would override them."""
        return self.model_copy(update={"max_input_tokens": self.input_limit, "vision": self.accepts_images})

    @field_serializer("id")
    def _serialize_id(self, _id: str | None) -> str:
        return self.model_id


def _default_agent_available_models() -> list[AvailableModelEntry]:
    return [
        AvailableModelEntry.model_validate("anthropic:claude-sonnet-4-6"),
        AvailableModelEntry.model_validate("anthropic:claude-haiku-5-5"),
    ]


class CompactionConfig(ConfigModel):
    """Compaction tuning: the agent's manual `/compact` and the sentinel's automatic compaction."""

    # Default number of recent completed turns kept verbatim when folding.
    keep_turns: int = Field(default=8, ge=1)
    # Number of most-recent completed turns whose tool outputs stay fully verbatim (never
    # summarized), so the agent keeps exact fidelity on its latest work. 0 disables the hot zone.
    verbatim_tool_turns: int = Field(default=4, ge=0)
    # Tool returns below this token count are left alone (marker overhead would exceed the saving).
    tool_output_floor_tokens: int = Field(default=4000, ge=1)


class AgentConfig(ConfigModel):
    model: str = "anthropic:claude-sonnet-4-6"
    sentinel_model: str = "anthropic:claude-haiku-5-5"
    title_model: str = "anthropic:claude-haiku-5-5"
    # Model used for compaction summaries. None -> fall back to title_model.
    compaction_model: str | None = None
    # Session extraction. None -> sentinel model (the cheap tier).
    memory_low_model: str | None = None
    # Weekly/monthly memory digests. None -> agent model.
    memory_high_model: str | None = None
    # Default for the memory block in the agent's system prompt (users can override it). 0 turns it off.
    memory_prompt_budget_tokens: int = Field(default=4000, ge=0)
    compaction: CompactionConfig = Field(default_factory=CompactionConfig)
    default_session_budget: SessionBudget = Field(default_factory=lambda: SessionBudget(autonomous_tool_calls=100))

    connections: list[ModelConnection] = Field(default_factory=lambda: [ModelConnection.from_environment("anthropic")])
    # Each belongs to one of the connections.
    available_models: list[AvailableModelEntry] = Field(default_factory=_default_agent_available_models)

    max_parallel_llm: int = 2

    # Maximum number of sentinel-backed proxy domain review batches one exec can trigger.
    # 0 disables the cap.
    max_sentinel_calls_per_exec: int = 10

    # Debounce window for coalescing proxy domain requests within an exec.
    sentinel_domain_batch_window_ms: int = 100

    # Max wall-clock time for one sentinel LLM review.
    sentinel_timeout_seconds: int = Field(default=600, ge=1)

    # Cap string length returned to the model (and mirrored to tool_result_callback). 0 = no limit.
    # read_skill's SKILL.md is exempt: a cut one loses the commands and files its end names.
    tool_output_max_chars: int = 16_000

    @property
    def role_models(self) -> dict[str, str]:
        """Model ID by role, without the roles that fall back to another role's model."""
        roles = {
            "agent": self.model,
            "sentinel": self.sentinel_model,
            "title": self.title_model,
            "compaction": self.compaction_model,
            "memory extraction": self.memory_low_model,
            "memory digests": self.memory_high_model,
        }
        return {role: model_id for role, model_id in roles.items() if model_id is not None}

    @model_validator(mode="after")
    def _defaults_listed_in_available_models(self) -> AgentConfig:
        if self.max_sentinel_calls_per_exec < 0:
            raise ValueError("agent.max_sentinel_calls_per_exec must be >= 0")
        if self.sentinel_domain_batch_window_ms < 0:
            raise ValueError("agent.sentinel_domain_batch_window_ms must be >= 0")
        connections = {c.prefix: c for c in self.connections}
        if len(connections) != len(self.connections):
            raise ValueError("Two connections have the same prefix.")
        for entry in self.available_models:
            if connections.get(entry.connection.prefix) != entry.connection:
                raise ValueError(f"The connection of {entry.model_id!r} is not in the model catalog.")
        catalog = {e.model_id: e for e in self.available_models}
        broken = []
        for role, model_id in self.role_models.items():
            entry = catalog.get(model_id)
            if entry is None:
                broken.append(f"The {role} role uses {model_id!r}, which is not in the model catalog.")
            elif not entry.usable:
                disabled = "whose connection is disabled" if entry.enabled else "which is disabled"
                broken.append(f"The {role} role uses {model_id!r}, {disabled}.")
        if broken:
            raise ValueError(" ".join(broken))
        return self


def agent_available_model_entries(agent: AgentConfig) -> list[AvailableModelEntry]:
    """Catalog for API and model factory: YAML order, duplicate ``model_id`` keeps last row; sorted ids."""
    by_id: dict[str, AvailableModelEntry] = {}
    for e in agent.available_models:
        by_id[e.model_id] = e
    return sorted(by_id.values(), key=lambda e: e.model_id)


class SandboxConfig(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CARAPACE_SANDBOX_", extra="forbid")

    # Container backend: "docker" for local development, "kubernetes" for cluster deployments.
    runtime: Literal["docker", "kubernetes"] = "docker"
    # Container image used for sandbox pods/containers.
    base_image: str = "carapace-sandbox:latest"
    # Minutes of inactivity before a sandbox is automatically cleaned up.
    idle_timeout_minutes: int = 60
    # Separates carapace servers that share a Docker daemon or a Kubernetes namespace: every sandbox resource
    # carries it as the carapace.instance label, and a server only lists, cleans up and probes its own. On Docker
    # it also names the sandbox network (see network_name). Must be valid as a Kubernetes label value.
    instance: str = Field(default="default", pattern=r"^[A-Za-z0-9]([A-Za-z0-9_.-]{0,61}[A-Za-z0-9])?$")
    # Host name or IP at which sandboxes reach the server's proxy and sandbox API (both ports on that host).
    # Unset, a server in a container uses its own address on the sandbox network (Kubernetes: its Service IP);
    # a server outside a container has no usable default and must set it.
    server_host: str | None = None
    # Port of the HTTP proxy sidecar that sandbox traffic is routed through.
    proxy_port: int = 3128
    # The proxy refuses private and internal destinations. These lift that for hosts a skill should
    # reach anyway (a homelab, in-cluster services): CIDRs, and host names matched exactly. A
    # domain approval is still needed. See docs/sandbox.md#internal-destinations.
    proxy_allowed_networks: list[IPvAnyNetwork] = []
    proxy_allowed_hosts: list[str] = []
    # Number of generic warm sandboxes to keep ready ahead of assignment (Kubernetes runtime only).
    warm_pool_size: int = Field(default=0, ge=0)
    # Hot sandboxes: warm-pool members pre-assigned to an active user, with the user's knowledge repo cloned
    # (docs/sandbox.md#hot-sandboxes). They count towards warm_pool_size. 0 turns them off.
    hot_max_total: int = Field(default=0, ge=0)
    # Hot sandboxes per active user.
    hot_per_user: int = Field(default=1, ge=1)
    # A user counts as active with a session active within this many days.
    hot_active_within_days: int = Field(default=7, ge=1)
    # What a hot sandbox may prefetch into its store: the closures of its user's skills activated within the
    # last 30 days, summed from the builder cache's NarSize. The store is in the container layer, where passing
    # the ephemeral-storage limit evicts the pod.
    hot_prewarm_budget_mib: int = Field(default=1024, ge=0)
    # Sandboxes a user may hold (running or suspended, until their session is deleted or reset).
    # Starting a new one at the limit fails; resuming an existing one never does. 0 disables.
    max_per_user: int = Field(default=100, ge=0)
    # Sandbox count at which the sidebar warns the user to delete old sessions. 0 disables.
    warn_per_user: int = Field(default=20, ge=0)
    # Kubernetes namespace where sandbox pods are created.
    k8s_namespace: str = "carapace"
    # PVC claim name for the shared data volume mounted into sandbox pods.
    k8s_pvc_claim: str = "carapace-data"
    # ServiceAccount assigned to sandbox pods (None = namespace default).
    k8s_service_account: str | None = None
    # PriorityClass for sandbox pods (None = cluster default).
    k8s_priority_class: str | None = None
    # Attach ownerReferences on sandbox StatefulSets (and legacy pod sandboxes).
    # When False, resources rely on labels + argocd.argoproj.io/tracking-id only.
    k8s_owner_ref: bool = True
    # Server Deployment name for ownerReference fallback (Helm: release name).
    k8s_server_deployment_name: str = "carapace"
    # Service in front of the server (Helm: release name). Sandboxes have no DNS, so the server resolves
    # it to the ClusterIP they reach the proxy at. Required with the kubernetes runtime.
    k8s_server_service: str | None = None
    # Preferred owner for sandbox resources (namespaced Sandboxes CRD singleton).
    # Set to null or an empty string to use k8s_server_deployment_name instead.
    # When set, the named Sandboxes object must exist.
    k8s_sandboxes_name: str | None = "carapace-sandboxes"
    # ArgoCD application / Helm release name. Used for the app.kubernetes.io/instance
    # label and the argocd.argoproj.io/tracking-id annotation so that sandbox pods
    # appear in the ArgoCD resource tree even without an ownerReference.
    k8s_app_instance: str = "carapace"
    # Size of per-session PVCs created via StatefulSet volumeClaimTemplates.
    k8s_session_pvc_size: str = "1Gi"
    # StorageClass for per-session PVCs (empty = cluster default).
    k8s_session_pvc_storage_class: str = ""
    # Resource requests/limits for sandbox containers (empty = no constraint).
    k8s_resource_requests_cpu: str = ""
    k8s_resource_requests_memory: str = ""
    k8s_resource_limits_cpu: str = ""
    k8s_resource_limits_memory: str = ""
    # The skill profile and its store paths live in the container layer: 2 to 8 GB depending on the skill
    # set. A modest request keeps warm-pool and idle sandboxes schedulable on small nodes; size it up for
    # large skill sets. No limit by default, since exceeding one evicts the pod.
    k8s_resource_requests_ephemeral_storage: str = "2Gi"
    k8s_resource_limits_ephemeral_storage: str = ""
    # Remove sandbox resources for sessions that no longer exist on disk at startup.
    cleanup_orphans_on_startup: bool = True
    # Gate each sandbox on the egress self-test (docs/security.md). Disable only for development.
    egress_self_test: bool = True

    @model_validator(mode="after")
    def _hot_within_pool(self) -> SandboxConfig:
        if self.hot_max_total > self.warm_pool_size:
            raise ValueError(
                f"sandbox hot_max_total ({self.hot_max_total}) must not exceed warm_pool_size ({self.warm_pool_size}):"
                " hot sandboxes are warm-pool members"
            )
        return self

    @property
    def network_name(self) -> str:
        """The Docker network sandboxes sit on (Compose prefixes it with its project name)."""
        return f"carapace-sandbox-{self.instance}"


class BuilderConfig(BaseSettings):
    """Where the skill builder is; see docs/builder.md. No URL means no builder."""

    model_config = SettingsConfigDict(env_prefix="CARAPACE_BUILDER_", extra="forbid")

    url: str | None = None
    token: SecretStr | None = None
    # The builder's binary cache listener, which the session proxy forwards sandboxes to.
    cache_url: str | None = None
    # For the builder's other calls, and for connecting and sending a build; a build's answer waits without a
    # deadline, since it queues behind the builder's capped builds, which time themselves out.
    timeout_seconds: float = Field(default=1800, gt=0)

    @model_validator(mode="after")
    def _token_with_url(self) -> BuilderConfig:
        if self.url is not None and not (self.token and self.token.get_secret_value()):
            raise ValueError("CARAPACE_BUILDER_TOKEN is required when CARAPACE_BUILDER_URL is set")
        if (self.url is None) != (self.cache_url is None):
            raise ValueError("CARAPACE_BUILDER_URL and CARAPACE_BUILDER_CACHE_URL go together")
        return self


class SessionCommitConfig(ConfigModel):
    enabled: bool = True
    path_prefix: str = "sessions"
    autosave_enabled: bool = True
    autosave_inactivity_hours: int = 4
    delete_from_knowledge_on_session_delete: bool = True

    @model_validator(mode="after")
    def _validate_commit_settings(self) -> SessionCommitConfig:
        if self.autosave_inactivity_hours <= 0:
            raise ValueError("sessions.commit.autosave_inactivity_hours must be > 0")
        prefix = Path(self.path_prefix)
        if prefix.is_absolute() or ".." in prefix.parts:
            raise ValueError("sessions.commit.path_prefix must stay inside the knowledge directory")
        normalized = str(prefix).strip("/")
        self.path_prefix = normalized or "sessions"
        return self


class SessionsConfig(ConfigModel):
    commit: SessionCommitConfig = SessionCommitConfig()


class CacheConfig(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CARAPACE_CACHE_", extra="forbid")

    ttl_seconds: int = 1800
    redis_url: str = "redis://localhost:6379/0"

    @model_validator(mode="after")
    def _validate(self) -> CacheConfig:
        if self.ttl_seconds <= 0:
            raise ValueError("cache.ttl_seconds must be > 0")
        if not self.redis_url.strip():
            raise ValueError("cache.redis_url must not be empty")
        return self


class DatabaseConfig(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CARAPACE_DATABASE_", extra="forbid")

    # SQLAlchemy URL. The default SQLite file is resolved under the data dir (see
    # carapace.database.engine.resolve_database_url), so it lands beside the data tree.
    # For Postgres use e.g. "postgresql+psycopg://carapace:carapace@postgres:5432/carapace".
    url: str = "sqlite+pysqlite:///carapace.db"
    # Connection pool sizing (ignored for SQLite).
    pool_size: int = 5
    max_overflow: int = 10
    # Echo SQL statements to the logger.
    echo: bool = False

    @model_validator(mode="after")
    def _validate(self) -> DatabaseConfig:
        if not self.url.strip():
            raise ValueError("database.url must not be empty")
        return self


class ServerConfig(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CARAPACE_SERVER_", extra="forbid")

    # Loopback by default; the server image binds both to 0.0.0.0 via env.
    host: str = "127.0.0.1"
    port: int = 8321
    # The sandbox API and the session proxy, the listeners sandboxes connect to.
    sandbox_host: str = "127.0.0.1"
    sandbox_port: int = 8322
    internal_port: int = 8320
    cors_origins: list[str] = [
        "http://localhost:3000",
        "http://localhost:3001",
        "http://localhost:3002",
        "http://127.0.0.1:3000",
        "http://127.0.0.1:3001",
        "http://127.0.0.1:3002",
    ]


class CarapaceConfig(BaseSettings):
    # Operator/bootstrap config: read from CARAPACE_LOG_LEVEL / CARAPACE_LOGFIRE_TOKEN env vars.
    model_config = SettingsConfigDict(env_prefix="CARAPACE_", extra="forbid")

    log_level: str = "info"
    logfire_token: str = ""


class Config(ConfigModel):
    # default_factory (not a shared instance) so the BaseSettings sections re-read their
    # CARAPACE_* env vars every time a Config is built — i.e. at build_config() call time,
    # after load_dotenv() — rather than once at import.
    carapace: CarapaceConfig = Field(default_factory=CarapaceConfig)
    cache: CacheConfig = Field(default_factory=CacheConfig)
    database: DatabaseConfig = Field(default_factory=DatabaseConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)
    auth: AuthConfig = Field(default_factory=AuthConfig)
    notifications: NotificationsConfig = Field(default_factory=NotificationsConfig)
    agent: AgentConfig = Field(default_factory=AgentConfig)
    sessions: SessionsConfig = Field(default_factory=SessionsConfig)
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)
    builder: BuilderConfig = Field(default_factory=BuilderConfig)
    # Absolute data root (sessions, auth secrets, sqlite, vapid keys, knowledges/). Sourced
    # from CARAPACE_DATA_DIR via config.build_config; default "./data".
    data_dir: str = "./data"
