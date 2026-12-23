from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging  # stdlib logging used only for _InterceptHandler → loguru bridge
import os
import re
import sys
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

import httpx
import logfire
import loguru
import uvicorn
from dotenv import load_dotenv
from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from genai_prices import UpdatePrices
from loguru import logger
from pydantic_ai.models import Model
from sqlalchemy import Engine

from .. import get_version
from ..api_keys import ApiKeyStore
from ..artifact_shares import ArtifactShareStore
from ..auth import BOOTSTRAP_ADMIN_PASSWORD_ENV, AuthStore, refuse_old_bootstrap_password_name
from ..automation_access import allowed_skills
from ..automations import AutomationsScheduler, AutomationsStore
from ..bootstrap import ensure_data_dir, ensure_knowledge_dir
from ..builder.client import BuilderClient, knowledge_remote_credential
from ..builder.models import FetchCredential
from ..builder.profile import ProfilePlan, profile_plan
from ..builder.skill_builds import SkillBuilds
from ..builder.skill_catalogs import SkillCatalogs
from ..builder.skill_installs import SkillInstalls
from ..cache import SessionListCache
from ..codex_auth import CodexAccounts, CodexCredentialStore
from ..config import build_config
from ..credentials import CredentialRegistry, build_credential_registry
from ..database.engine import SessionFactory, create_engine_and_factory, run_migrations
from ..git.http import GitHttpHandler
from ..knowledge import KnowledgeRepoHandle, KnowledgeRepoRegistry
from ..llm import ModelFactory, make_model_factory
from ..memory.handlers import DigestHandler, MirrorHandler, SessionExtractHandler
from ..memory.models import DigestLevel, TaskKind
from ..memory.service import MemoryService
from ..memory.store import MemoryStore
from ..models.config import BuilderConfig, Config, SandboxConfig
from ..models.user import UserConfig
from ..notifications.presence import NotificationPresenceRegistry
from ..notifications.router import NotificationRouter
from ..notifications.sender import WebPushSender
from ..notifications.store import NotificationStore
from ..notifications.vapid import ensure_vapid_config
from ..platform_store import PlatformSettingsStore
from ..prompt_prefix import shared_prompt_prefix
from ..sandbox.destinations import DestinationPolicy
from ..sandbox.egress_check import SandboxStartupError, probe_env
from ..sandbox.hot import HotKnobs, PrefetchSkill
from ..sandbox.manager import SandboxLimitError, SandboxManager
from ..sandbox.prefetch import PREFETCH_WINDOW
from ..sandbox.proxy import ProxyServer
from ..sandbox.runtime import ContainerRuntime
from ..sandbox.state import users_by_recent_activity
from ..sandbox.stats import SAMPLE_INTERVAL
from ..session import SessionEngine, SessionManager
from ..session.archive import SessionArchiveService
from ..skill_usage import SkillUsageStore
from .admin_sandboxes import router as admin_sandboxes_router
from .api_keys import router as api_keys_router
from .artifacts import router as artifacts_router
from .auth import router as auth_router
from .auth import verify_ws_token
from .automations import _automations_scheduler_loop
from .automations import router as automations_router
from .catalog_sync import catalog_sync_loop
from .codex_auth import router as codex_auth_router
from .history import router as history_router
from .home import router as home_router
from .internal_api import internal_app as internal_app
from .knowledge import router as knowledge_router
from .knowledge_git import router as knowledge_git_router
from .live_socket import AbortableWebSocketProtocol
from .memory import router as memory_router
from .meta import router as meta_router
from .notifications import _set_notification_presence as _set_notification_presence
from .notifications import router as notifications_router
from .platform_settings import router as platform_settings_router
from .prompts import router as prompts_router
from .runtime import KnowledgeGitConfig, KnowledgeGitRuntime
from .sandbox_api import sandbox_app as sandbox_app
from .session_actions import router as session_actions_router
from .session_events import publish_run_change, publish_session_change
from .session_events import router as session_events_router
from .session_sandbox import router as session_sandbox_router
from .sessions import router as sessions_router
from .skill_catalogs import router as skill_catalogs_router
from .user_settings import router as user_settings_router
from .validation_errors import hide_submitted_values
from .websocket import router as websocket_router

load_dotenv()

# --- Shared state populated in lifespan ---

_data_dir: Path
_config: Config
_model_factory: ModelFactory
_engine_db: Engine
_session_factory: SessionFactory
_engine: SessionEngine
_destinations: DestinationPolicy
_git_handler: GitHttpHandler
_knowledge_repo_registry: KnowledgeRepoRegistry
_knowledge_git_runtime: KnowledgeGitRuntime
_user_credential_registries: dict[str, tuple[str, CredentialRegistry]]
_session_archive: SessionArchiveService
_session_list_cache: SessionListCache
_automations_store: AutomationsStore
_automations_scheduler: AutomationsScheduler
_notification_store: NotificationStore
_notification_presence: NotificationPresenceRegistry
_notification_router: NotificationRouter
_auth_store: AuthStore
_api_key_store: ApiKeyStore
_artifact_share_store: ArtifactShareStore
_platform_store: PlatformSettingsStore
_codex_accounts: CodexAccounts
_memory_service: MemoryService
_builder: BuilderClient | None
_skill_builds: SkillBuilds
_skill_installs: SkillInstalls
_skill_catalogs: SkillCatalogs


def _enabled_user_git_configs(auth_store: AuthStore) -> dict[str, KnowledgeGitConfig]:
    configs: dict[str, KnowledgeGitConfig] = {}
    for username, user in sorted(auth_store.load_users().users.items()):
        if not user.enabled:
            continue
        configs[username] = KnowledgeGitConfig(
            owner=username,
            remote=user.config.git.remote,
            branch=user.config.git.branch,
            author=user.config.git.author,
            token=user.config.git.token,
        )
    return configs


def _fetch_credentials(repo_dir: Path) -> FetchCredential | None:
    """What fetching the skill inputs of the knowledge repo in *repo_dir* may use: its owner's remote token."""
    owner = next((repo.owner for repo in _knowledge_repo_registry.existing() if repo.knowledge_dir == repo_dir), None)
    user = _auth_store.get_user(owner) if owner else None
    return knowledge_remote_credential(user.config.git) if user else None


async def _bootstrap_user_knowledge_repo(
    repo_registry: KnowledgeRepoRegistry,
    username: str,
    config: KnowledgeGitConfig,
) -> None:
    handle = repo_registry.ensure_user_repo(username)
    git_store = handle.git_store
    git_store.remote_branch = config.branch
    git_store.author_template = config.author
    await git_store.ensure_repo()
    # Packs what the repo collected while the server was down or before it kept the repo packed.
    await git_store.repack()

    if config.remote:
        logger.info(f"Using knowledge Git remote from user {username}")
        await git_store.add_remote(config.remote, config.token)
        try:
            summary = await git_store.pull_from_remote()
            logger.info(f"Pulled from remote for user {username}: {summary}")
        except RuntimeError as exc:
            # An unreachable or diverged remote must not keep the server from starting. Seeding
            # is skipped too: on a fresh repo the pull would have adopted the remote branch, and
            # a local seed commit instead would fork the history so later pulls never fast-forward.
            logger.error(
                f"Pulling knowledge Git remote for user {username} failed, continuing with the local repo: {exc}"
            )
            return
    else:
        await git_store.remove_remote()

    try:
        committed = await git_store.commit(
            partial(ensure_knowledge_dir, handle.knowledge_dir), "🔧 bootstrap: seed default files"
        )
    except RuntimeError as exc:
        logger.warning(f"Bootstrap knowledge seed commit failed for user {username}: {exc}")
        return
    if committed and git_store.remote_configured:
        await git_store.push_to_remote()


_SESSION_COMMIT_SWEEP_SECONDS = 15 * 60
_APP_VERSION = get_version()
_verify_ws_token = verify_ws_token


async def _connect_builder(config: BuilderConfig) -> BuilderClient | None:
    if config.url is None:
        logger.warning("No skill builder configured (CARAPACE_BUILDER_URL); skills with commands are not built")
        return None
    assert config.token is not None, "BuilderConfig requires a token with a URL"
    client = BuilderClient(config.url, config.token.get_secret_value(), config.timeout_seconds)
    try:
        await client.check_system()
    except httpx.HTTPError as exc:
        # Not fatal: the builder may come up after the server, and the first build checks again.
        # A builder for another architecture is: BuilderSystemMismatchError stops the start.
        logger.warning(f"Skill builder at {config.url} is unreachable ({exc}); checking again on first use")
    return client


async def _after_push(owner: str) -> None:
    """A sandbox push was accepted: build the skills it changed ahead of use, then mirror it upstream."""
    try:
        await _skill_builds.ensure_built(_knowledge_repo_registry.get_for_user(owner).knowledge_dir)
        # The replaced trees start their grace period now rather than at the next hourly sync.
        await _skill_builds.sync_roots(repo.knowledge_dir for repo in _knowledge_repo_registry.existing())
    finally:
        await _knowledge_git_runtime.push_if_configured(owner)


def _destination_policy(config: SandboxConfig, server_addresses: list[str]) -> DestinationPolicy:
    own = {ipaddress.ip_address(address) for address in server_addresses}
    # The Kubernetes API, as the service address every pod sees.
    if kubernetes_api := os.environ.get("KUBERNETES_SERVICE_HOST"):
        own.add(ipaddress.ip_address(kubernetes_api))
    return DestinationPolicy(
        allowed_networks=tuple(config.proxy_allowed_networks),
        allowed_hosts=frozenset(host.lower() for host in config.proxy_allowed_hosts),
        own_addresses=frozenset(own),
    )


def _create_sandbox_runtime(config: Config, data_dir: Path) -> ContainerRuntime:
    """Instantiate the sandbox container runtime based on config."""
    if config.sandbox.runtime == "kubernetes":
        from ..sandbox.kubernetes import KubernetesRuntime

        server_service = config.sandbox.k8s_server_service
        if not server_service:
            raise ValueError("CARAPACE_SANDBOX_K8S_SERVER_SERVICE is required with the kubernetes runtime")
        return KubernetesRuntime(
            namespace=config.sandbox.k8s_namespace,
            pvc_claim=config.sandbox.k8s_pvc_claim,
            data_dir=data_dir,
            service_account=config.sandbox.k8s_service_account,
            priority_class=config.sandbox.k8s_priority_class,
            owner_ref=config.sandbox.k8s_owner_ref,
            server_deployment_name=config.sandbox.k8s_server_deployment_name,
            server_service=server_service,
            instance=config.sandbox.instance,
            sandboxes_name=config.sandbox.k8s_sandboxes_name,
            app_instance=config.sandbox.k8s_app_instance,
            session_pvc_size=config.sandbox.k8s_session_pvc_size,
            session_pvc_storage_class=config.sandbox.k8s_session_pvc_storage_class,
            resource_requests_cpu=config.sandbox.k8s_resource_requests_cpu,
            resource_requests_memory=config.sandbox.k8s_resource_requests_memory,
            resource_requests_ephemeral_storage=config.sandbox.k8s_resource_requests_ephemeral_storage,
            resource_limits_ephemeral_storage=config.sandbox.k8s_resource_limits_ephemeral_storage,
            resource_limits_cpu=config.sandbox.k8s_resource_limits_cpu,
            resource_limits_memory=config.sandbox.k8s_resource_limits_memory,
        )

    from ..sandbox.docker import DockerRuntime

    host_data_dir_env = os.environ.get("CARAPACE_HOST_DATA_DIR")
    return DockerRuntime(
        data_dir=data_dir,
        host_data_dir=Path(host_data_dir_env) if host_data_dir_env else None,
        instance=config.sandbox.instance,
        network_name=config.sandbox.network_name,
    )


_RESOLV_CONF = Path("/etc/resolv.conf")


async def _sandbox_facing_host(runtime: ContainerRuntime, config: SandboxConfig, network: str) -> str:
    """Where sandboxes reach this server's proxy and sandbox API; exits when there is no such address."""
    if config.server_host:
        return config.server_host
    host = await runtime.get_host_ip(network)
    if host is None:
        logger.error(
            f"No address at which sandboxes reach this server: it is not a container on the network '{network}'. "
            f"Attach the server container to '{network}' (Compose: the network key "
            f"'carapace-sandbox-{config.instance}'), or set CARAPACE_SANDBOX_SERVER_HOST, which a server outside a "
            "container always needs (see docs/sandbox.md#server-address)."
        )
        raise SystemExit(1)
    return host


def _enabled_usernames() -> list[str]:
    return [name for name, user in _auth_store.load_users().users.items() if user.enabled]


def _user_enabled(username: str) -> bool:
    """Whether *username* has an account that may be used: neither deleted nor disabled."""
    user = _auth_store.get_user(username)
    return user is not None and user.enabled


# Admins swap ``_config`` and ``_model_factory`` at runtime (platform settings). Memory reads them
# through these on every use, so a model added or removed applies without a restart.
def _live_config() -> Config:
    return _config


def _live_model_factory(model_name: str, *, user: str) -> Model:
    return _model_factory(model_name, user=user)


def _user_config(username: str) -> UserConfig:
    user = _auth_store.get_user(username)
    if user is None:
        raise KeyError(username)
    return user.config


def _session_owner_config(username: str) -> UserConfig:
    """The settings of a session's owner. Sessions outlive their account, and can still be active when it is deleted."""
    user = _auth_store.get_user(username)
    return user.config if user is not None else UserConfig()


def _credential_config_fingerprint(username: str) -> str:
    user = _auth_store.get_user(username)
    if user is None:
        raise KeyError(username)
    return user.config.credentials.model_dump_json(exclude_none=True)


async def _credential_registry_for_user(username: str) -> CredentialRegistry:
    fingerprint = _credential_config_fingerprint(username)

    cached = _user_credential_registries.get(username)
    if cached is not None:
        cached_fingerprint, cached_registry = cached
        if cached_fingerprint == fingerprint:
            return cached_registry
        await cached_registry.close()

    user = _auth_store.get_user(username)
    if user is None:
        raise KeyError(username)
    registry = await build_credential_registry(
        user.config.credentials,
        _data_dir,
    )
    _user_credential_registries[username] = (fingerprint, registry)
    if registry.backend_names:
        logger.info(f"Credential backends for user {username!r}: {', '.join(registry.backend_names)}")
    return registry


async def _credential_registry_for_session(session_id: str) -> CredentialRegistry:
    meta = _engine.session_mgr.load_meta(session_id)
    return await _credential_registry_for_user(meta.user)


async def _idle_cleanup_loop(sandbox_mgr: SandboxManager) -> None:
    """Periodically clean up idle sandbox containers."""
    while True:
        await asyncio.sleep(60)
        try:
            await sandbox_mgr.cleanup_idle()
        except Exception as exc:
            logger.warning(f"Sandbox idle cleanup error: {exc}")


async def _sandbox_stats_loop(sandbox_mgr: SandboxManager) -> None:
    """Sample the CPU and RAM of every running sandbox for the inspector's history graphs."""
    while True:
        await asyncio.sleep(SAMPLE_INTERVAL.total_seconds())
        try:
            await sandbox_mgr.sample_stats()
        except Exception:
            # A runtime API hiccup must not end the history for good; the next round tries again.
            logger.exception("Sandbox stats sampling failed")


def _log_loop_crash(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and (exc := task.exception()) is not None:
        logger.opt(exception=exc).error(f"Background loop {task.get_name()} crashed")


async def _builder_roots_loop() -> None:
    """Send the builder the skill trees of all heads at start and then hourly.

    Hourly is well inside the builder's grace period (24 hours by default), so a reachable server
    never lets a referenced tree expire. A sandbox push syncs right away (`_after_push`).
    """
    while True:
        try:
            await _skill_builds.sync_roots(repo.knowledge_dir for repo in _knowledge_repo_registry.existing())
        except httpx.HTTPError as exc:
            # The builder may be down or not up yet; its grace period covers the gap.
            logger.warning(f"Cannot send GC roots to the skill builder ({exc}); retrying in an hour")
        await asyncio.sleep(3600)


async def _warm_pool_loop(sandbox_mgr: SandboxManager, target_size: int) -> None:
    """Keep the warm sandbox pool at its target size.

    Runs an initial pass immediately (in the background, so it never blocks API
    startup) and then maintains the pool on an interval.
    """
    while True:
        try:
            await sandbox_mgr.ensure_warm_pool(target_size)
        except Exception as exc:
            logger.warning(f"Warm sandbox pool maintenance error: {exc}")
        await asyncio.sleep(60)


async def _session_archive_loop() -> None:
    """Periodically archive inactive sessions into the knowledge repo, then repack the repos."""
    while True:
        await asyncio.sleep(_SESSION_COMMIT_SWEEP_SECONDS)
        try:
            await _autosave_inactive_sessions()
        except Exception as exc:
            logger.warning(f"Session archive autosave loop error: {exc}")
        # Packs what this sweep archived and what pushes, other commits and upstream pulls added since the last one.
        for repo in _knowledge_repo_registry.existing():
            await repo.git_store.repack()


async def _autosave_inactive_sessions() -> None:
    if not _session_archive.enabled or not _config.sessions.commit.autosave_enabled:
        return

    cutoff = datetime.now(tz=UTC) - timedelta(hours=_config.sessions.commit.autosave_inactivity_hours)
    try:
        session_ids = _engine.session_mgr.list_sessions()
    except Exception as exc:
        logger.warning(f"Session archive autosave error while listing sessions: {exc}")
        return

    for session_id in session_ids:
        try:
            state = _engine.session_mgr.load_state(session_id)
            if state is None or state.attributes.private or state.last_active > cutoff:
                continue
            if state.knowledge_last_committed_at is not None and state.knowledge_last_committed_at >= state.last_active:
                continue
            if _engine.is_agent_running(session_id):
                continue
            await _session_archive.commit_session(
                session_id,
                trigger="autosave",
                autosave_cutoff=cutoff,
                is_agent_running=lambda session_id=session_id: _engine.is_agent_running(session_id),
            )
        except Exception as exc:
            logger.warning(f"Session archive autosave error for {session_id}: {exc}")


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncGenerator[None]:
    global \
        _data_dir, \
        _config, \
        _model_factory, \
        _engine_db, \
        _session_factory, \
        _engine, \
        _git_handler, \
        _knowledge_repo_registry, \
        _knowledge_git_runtime, \
        _user_credential_registries, \
        _session_archive, \
        _session_list_cache, \
        _automations_store, \
        _automations_scheduler, \
        _notification_store, \
        _notification_presence, \
        _notification_router, \
        _auth_store, \
        _api_key_store, \
        _artifact_share_store, \
        _platform_store, \
        _codex_accounts, \
        _memory_service, \
        _builder, \
        _skill_builds, \
        _skill_installs, \
        _skill_catalogs, \
        _destinations

    # Before the migrations, so that the previous version still runs on the database.
    refuse_old_bootstrap_password_name()

    # 1. Build config from env (CARAPACE_DATA_DIR + CARAPACE_* subsections; no config file)
    _config = build_config()
    _data_dir = Path(_config.data_dir).resolve()

    # 2. Bootstrap directories + database
    ensure_data_dir(_data_dir)
    _engine_db, _session_factory = create_engine_and_factory(_config.database, _data_dir)
    run_migrations(_engine_db)

    # Runtime platform config (model catalog + scalar agent/sessions settings) lives in the DB.
    # Overlay the DB values onto the in-memory Config. An empty catalog falls back to the
    # AgentConfig code defaults, so a fresh DB boots until an admin configures the catalog.
    _platform_store = PlatformSettingsStore(_session_factory)
    _config = _platform_store.overlay_config(_config)

    _auth_store = AuthStore(_session_factory, _config.auth, _data_dir)
    _api_key_store = ApiKeyStore(_session_factory, _auth_store)
    _artifact_share_store = ArtifactShareStore(_session_factory)
    _codex_accounts = CodexAccounts(CodexCredentialStore(_session_factory))
    if (bootstrap_admin := _auth_store.ensure_bootstrap_admin()) is not None:
        logger.warning(
            f"No enabled admin existed. Log in as {bootstrap_admin!r} "
            f"with the password from {BOOTSTRAP_ADMIN_PASSWORD_ENV}"
        )
    _knowledge_repo_registry = KnowledgeRepoRegistry(_data_dir)
    user_git_configs = _enabled_user_git_configs(_auth_store)
    for username, git_config in user_git_configs.items():
        await _bootstrap_user_knowledge_repo(_knowledge_repo_registry, username, git_config)

    if _config.carapace.logfire_token:
        logfire.configure(token=_config.carapace.logfire_token, console=False)
        logfire.instrument_pydantic_ai()

    _session_list_cache = SessionListCache(_config.cache)
    session_mgr = SessionManager(_session_factory, _data_dir, on_change=_session_list_cache.invalidate_sync)
    # No eager default-model construction: a fresh install has no provider credentials yet, and
    # the admin needs the server up to configure them. SessionEngine resolves on first use.
    _model_factory = make_model_factory(_config, _codex_accounts.provider_for)

    runtime = _create_sandbox_runtime(_config, _data_dir)

    network_info = await runtime.get_self_network_info()
    if network_info:
        for net_name, ip in network_info.items():
            logger.info(f"Network interface: {net_name} → {ip}")
    else:
        logger.warning("Could not determine any network addresses")

    base_image = _config.sandbox.base_image

    if not runtime.image_exists(base_image):
        logger.error(
            f"Sandbox image '{base_image}' not found. "
            f"Build it with: docker compose build sandbox\n"
            f"Or pull it with: docker pull {base_image}"
        )
        raise SystemExit(1)

    _builder = await _connect_builder(_config.builder)
    _skill_builds = SkillBuilds(_builder, _fetch_credentials)
    _skill_installs = SkillInstalls(_builder, _fetch_credentials)
    _skill_catalogs = SkillCatalogs(_builder, _fetch_credentials)

    sandbox_network = _config.sandbox.network_name
    if _config.sandbox.runtime == "docker":
        # Resolve the actual Docker network name once at startup.
        # Docker Compose prefixes networks with the project name, so the logical
        # name "carapace-sandbox-default" may be "carapace_carapace-sandbox-default" in Docker.
        sandbox_network = await runtime.resolve_self_network_name(sandbox_network)
        if sandbox_network != _config.sandbox.network_name:
            logger.info(f"Resolved sandbox network '{_config.sandbox.network_name}' → '{sandbox_network}'")

    # Before the network is created, so a server without an address exits without leaving one behind.
    server_host = await _sandbox_facing_host(runtime, _config.sandbox, sandbox_network)
    logger.info(f"Sandboxes reach this server at {server_host}")

    if _config.sandbox.runtime == "docker":
        # Pre-create the network when not already managed by docker-compose,
        # always as internal so sandbox containers have no direct internet egress.
        await runtime.ensure_network(sandbox_network, internal=True)
    proxy_port = _config.sandbox.proxy_port
    if _config.sandbox.egress_self_test:
        runtime.egress_probe = probe_env(server_host, proxy_port, _RESOLV_CONF.read_text())
    else:
        logger.warning(
            "Sandbox egress self-test is OFF (CARAPACE_SANDBOX_EGRESS_SELF_TEST=false): nothing verifies that "
            "sandboxes reach the network only through the session proxy. Use this for development only, never "
            "for a server that runs real sessions."
        )

    def resolve_session_owner(session_id: str) -> str:
        return session_mgr.load_meta(session_id).user

    def knowledge_repo_for_session(session_id: str) -> KnowledgeRepoHandle:
        return _knowledge_repo_registry.get_for_session(session_id, resolve_session_owner)

    def prompt_prefix_for_user(user: str) -> str:
        handle = _knowledge_repo_registry.get_for_user(user)
        return shared_prompt_prefix(handle.knowledge_dir, _skill_builds.catalog(handle.knowledge_dir))

    def hot_repos() -> list[str]:
        """The knowledge repos of the enabled users active within the hot window, most recently active first."""
        since = datetime.now(tz=UTC) - timedelta(days=_config.sandbox.hot_active_within_days)
        enabled = set(_enabled_usernames())
        handles = [
            _knowledge_repo_registry.get_for_user(user)
            for user in users_by_recent_activity(_session_factory, since)
            if user in enabled
        ]
        return [handle.knowledge_dir.name for handle in handles if handle.knowledge_dir.is_dir()]

    skill_usage = SkillUsageStore(_session_factory)

    async def prefetch_plan(repo: str) -> list[PrefetchSkill]:
        """The built skills *repo*'s user activated within the prefetch window, the most recently used first."""
        # A hot sandbox's repo is named after its user.
        builds = await _skill_builds.installable(_knowledge_repo_registry.get_for_user(repo).knowledge_dir)
        paths = {build.skill: tuple(build.store_paths) for build in builds if build.store_paths}
        recent = skill_usage.used_within(repo, PREFETCH_WINDOW)
        return [PrefetchSkill(skill=skill, store_paths=paths[skill]) for skill in recent if skill in paths]

    _sandbox_mgr = SandboxManager(
        runtime=runtime,
        data_dir=_data_dir,
        session_factory=_session_factory,
        base_image=base_image,
        network_name=sandbox_network,
        server_host=server_host,
        idle_timeout_minutes=_config.sandbox.idle_timeout_minutes,
        proxy_port=proxy_port,
        sandbox_port=_config.server.sandbox_port,
        warm_pool_size=_config.sandbox.warm_pool_size,
        max_sandboxes_per_user=_config.sandbox.max_per_user,
        knowledge_repo_for_session=knowledge_repo_for_session,
        nix_config=_builder.sandbox_nix_config if _builder is not None else None,
        hot_knobs=HotKnobs(
            max_total=_config.sandbox.hot_max_total,
            per_user=_config.sandbox.hot_per_user,
            prewarm_budget_bytes=_config.sandbox.hot_prewarm_budget_mib << 20,
        ),
        hot_repos=hot_repos,
        prefetch_plan=prefetch_plan,
    )

    async def skill_profile_plan(session_id: str) -> ProfilePlan:
        # Also what starts building a tree nobody asked for yet: content that arrived without a push.
        installable = await _skill_builds.installable(knowledge_repo_for_session(session_id).knowledge_dir)
        # A loaded session's in-memory state is the current one.
        state = active.state if (active := _engine.get_active(session_id)) else session_mgr.load_state(session_id)
        return profile_plan(installable, state.activated_skills if state else [])

    _sandbox_mgr.set_skill_profile_plan_callback(skill_profile_plan)
    logger.info(f"Sandbox enabled (image={base_image}, network={sandbox_network})")

    _knowledge_git_runtime = KnowledgeGitRuntime(
        repo_registry=_knowledge_repo_registry,
        sandbox_mgr=_sandbox_mgr,
        current_configs=user_git_configs,
    )

    if _config.sandbox.cleanup_orphans_on_startup:
        known = set(session_mgr.list_sessions())
        removed = await _sandbox_mgr.cleanup_orphaned_sandboxes(known)
        if removed:
            logger.info(f"Cleaned up {removed} orphaned sandbox(es)")

    # Warm pool is provisioned by _warm_pool_loop (background task) so it never
    # blocks API startup; its first iteration runs immediately.

    _user_credential_registries = {}

    _config.notifications = ensure_vapid_config(_config.notifications, _data_dir)

    _notification_store = NotificationStore(_session_factory)
    _notification_presence = NotificationPresenceRegistry(
        ttl=timedelta(seconds=_config.notifications.presence_ttl_seconds)
    )
    _notification_router = NotificationRouter(
        store=_notification_store,
        presence=_notification_presence,
        sender=WebPushSender(
            store=_notification_store,
            vapid_private_key=_config.notifications.vapid_private_key,
            vapid_subject=_config.notifications.vapid_subject,
            timeout_seconds=_config.notifications.send_timeout_seconds,
            retry_attempts=_config.notifications.retry_attempts,
            retry_backoff_seconds=_config.notifications.retry_backoff_seconds,
            max_payload_bytes=_config.notifications.max_payload_bytes,
            delivery_ttl_seconds=_config.notifications.delivery_ttl_seconds,
        ),
        owner_for_session=resolve_session_owner,
    )

    _engine = SessionEngine(
        config=_config,
        data_dir=_data_dir,
        session_mgr=session_mgr,
        sandbox_mgr=_sandbox_mgr,
        skill_builds=_skill_builds,
        skill_usage=skill_usage,
        credential_registry_for_session=_credential_registry_for_session,
        knowledge_repo_for_session=knowledge_repo_for_session,
        # Late-bound: the memory service is built after the engine, and only turns call this.
        memory_block_for=lambda user, state: _memory_service.session_prompt_block(user, state).text,
        # Late-bound like the memory service: the automations store is built after the engine.
        allowed_skills_for=lambda state: allowed_skills(state, _automations_store.get_automation),
        user_config_for=_session_owner_config,
        user_enabled=_user_enabled,
        model_factory=_model_factory,
        notification_router=_notification_router,
        on_session_change=publish_session_change,
    )
    # A restart kills turns without running their finalization, so their open approval
    # requests are closed here, before any channel or automation can activate a session.
    _engine.close_orphaned_approval_requests()
    _engine.close_cut_off_turns()
    # Likewise "send now": the turns the marks were meant for are gone, so the messages wait unmarked.
    session_mgr.clear_all_send_now()
    # And a run still running had its turn cut off by the restart.
    session_mgr.runs.fail_running()
    session_mgr.runs.on_change = publish_run_change
    _session_archive = SessionArchiveService(
        session_mgr=session_mgr,
        config=_config.sessions.commit,
        knowledge_repo_for_session=knowledge_repo_for_session,
    )
    _automations_store = AutomationsStore(_session_factory)
    _automations_scheduler = AutomationsScheduler(_automations_store)
    memory_store = MemoryStore(_session_factory)
    _memory_service = MemoryService(
        current_config=_live_config,
        store=memory_store,
        sessions=session_mgr,
        automations=_automations_store,
        handlers={
            TaskKind.session_extract: SessionExtractHandler(
                current_config=_live_config,
                load_state=session_mgr.load_state,
                load_events=session_mgr.load_events,
                user_config_for=_user_config,
                prompt_prefix_for=prompt_prefix_for_user,
                model_factory=_live_model_factory,
            ),
            TaskKind.week_digest: DigestHandler(
                level=DigestLevel.week,
                current_config=_live_config,
                current_extractions=memory_store.current_extractions,
                current_digests=memory_store.current_digests,
                prompt_prefix_for=prompt_prefix_for_user,
                model_factory=_live_model_factory,
            ),
            TaskKind.month_digest: DigestHandler(
                level=DigestLevel.month,
                current_config=_live_config,
                current_extractions=memory_store.current_extractions,
                current_digests=memory_store.current_digests,
                prompt_prefix_for=prompt_prefix_for_user,
                model_factory=_live_model_factory,
            ),
            TaskKind.mirror: MirrorHandler(
                current_extractions=memory_store.current_extractions,
                current_digests=memory_store.current_digests,
                knowledge_repo_for_user=_knowledge_repo_registry.ensure_user_repo,
                push_if_configured=_knowledge_git_runtime.push_if_configured,
            ),
        },
        user_config_for=_user_config,
        users=_enabled_usernames,
        is_agent_running=_engine.is_agent_running,
    )

    # Git HTTP handler — serves the knowledge repo on the sandbox API
    _git_handler = GitHttpHandler(
        knowledge_root=_knowledge_repo_registry.knowledge_repos_dir,
        owner_for_session=resolve_session_owner,
        default_branch="main",
        api_port=_config.server.internal_port,
        verify_session_token=_sandbox_mgr.verify_session_token,
        repo_for_pre_session=_repo_for_pre_session,
        repo_lock=lambda repo: _knowledge_repo_registry.get_for_user(repo).git_store.lock,
        on_push_success=_after_push,
    )

    _destinations = _destination_policy(_config.sandbox, list(network_info.values()))
    proxy = ProxyServer(
        verify_session_token=_sandbox_mgr.verify_session_token,
        verify_pre_session_token=_is_pre_session_token,
        get_allowed_domains=_sandbox_mgr.get_effective_domains,
        attach_sandbox_call=_engine.attach_sandbox_call,
        request_approval=_sandbox_mgr.request_domain_approval,
        notify_domain_access=_sandbox_mgr.notify_domain_access,
        destinations=_destinations,
        builder_cache_url=_config.builder.cache_url,
        host=_config.server.sandbox_host,
        port=proxy_port,
    )
    await proxy.start()

    # Start sandbox-facing API server (Basic Auth, accessible by containers)
    sandbox_server = uvicorn.Server(
        uvicorn.Config(
            sandbox_app,
            host=_config.server.sandbox_host,
            port=_config.server.sandbox_port,
            log_level=_config.carapace.log_level,
            log_config=None,
        )
    )
    sandbox_task = asyncio.create_task(sandbox_server.serve())
    logger.info(f"Sandbox API listening on {_config.server.sandbox_host}:{_config.server.sandbox_port}")

    # Start internal API server (loopback only, no auth)
    internal_server = uvicorn.Server(
        uvicorn.Config(
            internal_app,
            host="127.0.0.1",
            port=_config.server.internal_port,
            log_level=_config.carapace.log_level,
            log_config=None,
        )
    )
    internal_task = asyncio.create_task(internal_server.serve())
    logger.info(f"Internal API listening on 127.0.0.1:{_config.server.internal_port}")

    await _session_list_cache.start()

    price_updater = UpdatePrices()
    price_updater.start()

    cleanup_task = asyncio.create_task(_idle_cleanup_loop(_sandbox_mgr))
    stats_task = asyncio.create_task(_sandbox_stats_loop(_sandbox_mgr))
    warm_pool_task = None
    # Run on Kubernetes regardless of size: a target of 0 tears down any
    # leftover pool StatefulSets after the feature is disabled or shrunk.
    if _config.sandbox.runtime == "kubernetes":
        warm_pool_task = asyncio.create_task(_warm_pool_loop(_sandbox_mgr, _config.sandbox.warm_pool_size))
    archive_task = asyncio.create_task(_session_archive_loop())
    automations_task = asyncio.create_task(_automations_scheduler_loop())
    memory_task = asyncio.create_task(_memory_service.run())
    roots_task = asyncio.create_task(_builder_roots_loop(), name="builder roots")
    roots_task.add_done_callback(_log_loop_crash)
    updates_task = asyncio.create_task(
        _skill_builds.updates.check_every(
            timedelta(days=1), lambda: [repo.knowledge_dir for repo in _knowledge_repo_registry.existing()]
        ),
        name="skill updates",
    )
    updates_task.add_done_callback(_log_loop_crash)
    catalogs_task = asyncio.create_task(
        _skill_catalogs.refresh_every(
            timedelta(days=1), lambda: [repo.knowledge_dir for repo in _knowledge_repo_registry.existing()]
        ),
        name="skill catalogs",
    )
    catalogs_task.add_done_callback(_log_loop_crash)
    model_sync_task = asyncio.create_task(catalog_sync_loop(), name="model catalogs")
    model_sync_task.add_done_callback(_log_loop_crash)

    logger.info(
        f"carapace server ready — model={_config.agent.model}, "
        f"user_repos={len(user_git_configs)}, proxy_port={proxy_port}"
    )
    yield
    logger.info("Server shutting down…")
    cleanup_task.cancel()
    stats_task.cancel()
    if warm_pool_task is not None:
        warm_pool_task.cancel()
    archive_task.cancel()
    automations_task.cancel()
    memory_task.cancel()
    roots_task.cancel()
    updates_task.cancel()
    catalogs_task.cancel()
    model_sync_task.cancel()
    sandbox_server.should_exit = True
    internal_server.should_exit = True
    sandbox_task.cancel()
    internal_task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await sandbox_task
    with contextlib.suppress(asyncio.CancelledError):
        await internal_task
    await proxy.stop()
    for _, registry in _user_credential_registries.values():
        await registry.close()
    await _sandbox_mgr.cleanup_all()
    if _builder is not None:
        await _builder.aclose()
    await _session_list_cache.close()
    _engine_db.dispose()
    price_updater.stop()
    logger.info("Shutdown complete")


def _operation_id(route: APIRoute) -> str:
    """The route function's name, so OpenAPI clients get readable commands (`list-sessions`, docs/auth.md).

    FastAPI's default appends path and method, which makes every id unique but unreadable; a test keeps these unique.
    """
    return route.name


# Under /api, the only prefix the frontend's proxy forwards, so the schema is reachable at the instance's public URL.
app = FastAPI(
    title="carapace",
    version=_APP_VERSION,
    lifespan=_lifespan,
    openapi_url="/api/openapi.json",
    docs_url="/api/docs",
    redoc_url=None,
    generate_unique_id_function=_operation_id,
)
hide_submitted_values(app)

router = APIRouter(prefix="/api")

# CORS must be added before the app starts (Starlette forbids it in lifespan).
# Read the allowed origins from env early (no config file).
_cors_config = build_config()
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_config.server.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(SandboxLimitError)
async def _sandbox_limit_reached(_request: Request, exc: SandboxLimitError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(SandboxStartupError)
async def _sandbox_start_failed(_request: Request, exc: SandboxStartupError) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": str(exc)})


_NO_STORE_API_PREFIX = "/api"


def _should_disable_cache(path: str, method: str) -> bool:
    if method not in {"GET", "HEAD"}:
        return False
    return path == _NO_STORE_API_PREFIX or path.startswith(f"{_NO_STORE_API_PREFIX}/")


@app.middleware("http")
async def add_cache_control_headers(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    response = await call_next(request)
    if _should_disable_cache(request.url.path, request.method):
        response.headers["Cache-Control"] = "no-store"
    return response


class _InterceptHandler(logging.Handler):
    """Route stdlib logging records to loguru."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            level = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno
        frame, depth = logging.currentframe(), 0
        while frame and (depth == 0 or frame.f_code.co_filename == logging.__file__):
            frame = frame.f_back
            depth += 1
        logger.opt(depth=depth, exception=record.exc_info).log(level, record.getMessage())


# Session cookies and WebSocket tickets (JWTs), and API keys (`api_keys.py`). Matched by their format, because they
# reach the log in many places: URLs, the headers that websockets logs at DEBUG, and the variables in a traceback.
_CREDENTIAL = re.compile(r"eyJ[\w-]+\.[\w.-]+|ck_[0-9a-f]{8}\.[\w-]+")


def _setup_logging(level: str = "INFO") -> None:
    logging.root.handlers = [_InterceptHandler()]
    logging.root.setLevel(logging.DEBUG)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "fastapi"):
        log = logging.getLogger(name)
        log.handlers = [_InterceptHandler()]
        log.propagate = False

    for name in (
        "httpcore",
        "httpx",
        "docker",
        "anthropic",
        "openai",
        "openai._base_client",
        "websockets",
        "websockets.server",
        "urllib3",
    ):
        logging.getLogger(name).setLevel(logging.WARNING)

    def _abbrev_patcher(record: loguru.Record) -> None:
        if record["name"]:
            record["name"] = record["name"].replace("carapace.", "cp.").replace("sandbox.", "sndbx.")

    stderr = sys.stderr

    # Redacted in the sink, which sees every line, whichever logger or traceback it comes from.
    def write_redacted(message: str) -> None:
        stderr.write(_CREDENTIAL.sub("[redacted]", message))
        stderr.flush()

    logger.remove()
    logger.add(
        write_redacted,
        colorize=True,
        level=level.upper(),
        # backtrace and diagnose keep loguru's defaults, which are on: LOGURU_BACKTRACE and LOGURU_DIAGNOSE
        # turn them off per deployment (docs/kubernetes.md#logging).
        format=(
            "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
            "<level>{level: <8}</level> | "
            "<cyan>{name}:{function}:{line}</cyan> | "
            "<level>{message}</level>"
        ),
    )
    logger.configure(patcher=_abbrev_patcher)


def main() -> None:
    """Entry point for `python -m carapace` / `carapace-server`."""
    load_dotenv()

    config = build_config()
    ensure_data_dir(Path(config.data_dir).resolve())
    _setup_logging(config.carapace.log_level)
    logger.info(f"Starting carapace server on {config.server.host}:{config.server.port}")
    logger.info(f"Sandbox API on {config.server.sandbox_host}:{config.server.sandbox_port}")
    logger.info(f"Internal API on 127.0.0.1:{config.server.internal_port}")

    uvicorn.run(
        "carapace.server:app",
        host=config.server.host,
        port=config.server.port,
        ws=AbortableWebSocketProtocol,
        log_level=config.carapace.log_level,
        log_config=None,
    )


router.include_router(sessions_router)
router.include_router(session_actions_router)
router.include_router(knowledge_git_router)
router.include_router(history_router)
router.include_router(automations_router)
router.include_router(skill_catalogs_router)
router.include_router(knowledge_router)
router.include_router(artifacts_router)
router.include_router(memory_router)
router.include_router(prompts_router)
router.include_router(home_router)
router.include_router(session_sandbox_router)
router.include_router(admin_sandboxes_router)
router.include_router(notifications_router)
router.include_router(platform_settings_router)
router.include_router(user_settings_router)
router.include_router(codex_auth_router)
router.include_router(meta_router)
router.include_router(websocket_router)
router.include_router(session_events_router)
router.include_router(auth_router)
router.include_router(api_keys_router)
app.include_router(router)


def _is_pre_session_token(sandbox_id: str, token: str) -> bool:
    return _engine.sandbox_mgr.pre_session_tokens.lookup(sandbox_id, token) is not None


def _repo_for_pre_session(name: str, token: str) -> str | None:
    grant = _engine.sandbox_mgr.pre_session_tokens.lookup(name, token)
    return grant.repo if grant is not None else None


if __name__ == "__main__":
    main()
