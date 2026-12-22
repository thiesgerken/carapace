from __future__ import annotations

import asyncio
import os
import shutil
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from functools import partial
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response, WebSocket, WebSocketException, status
from loguru import logger
from pydantic import BaseModel, SecretStr

from ..api_keys import Access, ApiKeyGrant, ApiKeyStore, Scope
from ..auth import AuthStore, UserIdentity, has_admin_role, normalize_username
from ..bootstrap import ensure_knowledge_dir
from ..models.credentials import BitwardenCredentialBackendConfig
from ..models.session import SessionState
from ..models.user import UserConfig, UserGitConfig
from .state import server_module

server = server_module()

router = APIRouter()


class LoginRequest(BaseModel):
    username: str
    password: SecretStr


class PublicUserIdentity(BaseModel):
    username: str
    display_name: str = ""
    email: str | None = None
    roles: list[str] = []
    config: dict[str, Any] = {}
    # The API key's grants as `<scope>:<access>`, so a client can check what its key may do; None for a session cookie.
    scopes: list[str] | None = None


class LoginResponse(BaseModel):
    user: PublicUserIdentity


class WebSocketTicketResponse(BaseModel):
    ticket: str


class AdminUserCreateRequest(BaseModel):
    username: str
    password: SecretStr
    display_name: str = ""
    email: str | None = None
    roles: list[str] = []
    config: UserConfig = UserConfig()


class AdminUserUpdateRequest(BaseModel):
    display_name: str | None = None
    email: str | None = None
    roles: list[str] | None = None
    enabled: bool | None = None
    password: SecretStr | None = None
    config: UserConfig | None = None


class AdminUserResponse(BaseModel):
    username: str
    enabled: bool
    token_version: int
    display_name: str
    email: str | None = None
    roles: list[str] = []
    created_at: str
    updated_at: str
    password_changed_at: str
    last_login_at: str | None = None
    config: dict[str, Any]


def _redact_user_config(config: UserConfig) -> dict[str, Any]:
    payload = config.model_dump(mode="json", exclude_none=True)
    git = payload.get("git", {})
    if isinstance(git, dict):
        git.pop("token", None)
    backends = payload.get("credentials", {}).get("backends", {})
    if isinstance(backends, dict):
        for backend in backends.values():
            if not isinstance(backend, dict):
                continue
            basic_auth = backend.get("basic_auth")
            if isinstance(basic_auth, dict):
                basic_auth.pop("password", None)
    return payload


def _public_identity(user: UserIdentity) -> PublicUserIdentity:
    return PublicUserIdentity(
        username=user.username,
        display_name=user.display_name,
        email=user.email,
        roles=user.roles,
        config=_redact_user_config(user.config),
    )


def _config_with_preserved_backend_passwords(username: str | None, config: UserConfig) -> UserConfig:
    merged = config.model_copy(deep=True)
    existing_user = _auth_store().get_user(username) if username is not None else None
    existing_config = existing_user.config if existing_user is not None else None

    for backend_name, backend in merged.credentials.backends.items():
        if not isinstance(backend, BitwardenCredentialBackendConfig) or backend.basic_auth is None:
            continue
        if backend.basic_auth.password is not None:
            continue
        existing_backend = None
        if existing_config is not None:
            existing_backend = existing_config.credentials.backends.get(backend_name)
        if isinstance(existing_backend, BitwardenCredentialBackendConfig) and existing_backend.basic_auth is not None:
            backend.basic_auth.password = existing_backend.basic_auth.password
        if backend.basic_auth.password is None:
            raise ValueError(f"basic_auth.password is required for credential backend {backend_name!r}")
    return merged


def _deep_merge_dict(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in patch.items():
        current = merged.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            merged[key] = _deep_merge_dict(current, value)
        else:
            merged[key] = value
    return merged


def _merge_user_config_patch(username: str, config: UserConfig) -> UserConfig:
    existing_user = _auth_store().get_user(username)
    existing_config = existing_user.config if existing_user is not None else UserConfig()
    merged_payload = _deep_merge_dict(
        existing_config.model_dump(mode="python"),
        config.model_dump(mode="python", exclude_unset=True),
    )
    return _config_with_preserved_backend_passwords(username, UserConfig.model_validate(merged_payload))


def _auth_store() -> AuthStore:
    store = getattr(server, "_auth_store", None)
    if isinstance(store, AuthStore):
        return store
    data_dir = getattr(server, "_data_dir", None)
    config = getattr(server, "_config", None)
    session_factory = getattr(server, "_session_factory", None)
    if data_dir is None or config is None or session_factory is None:
        raise HTTPException(status_code=503, detail="Auth store is not initialized")
    store = AuthStore(session_factory, config.auth, data_dir)
    server._auth_store = store  # type: ignore[attr-defined]
    return store


def _api_key_store() -> ApiKeyStore:
    store = getattr(server, "_api_key_store", None)
    if isinstance(store, ApiKeyStore):
        return store
    store = ApiKeyStore(_auth_store()._session_factory, _auth_store())
    server._api_key_store = store  # type: ignore[attr-defined]
    return store


def _user_response(username: str) -> AdminUserResponse:
    try:
        normalized_username = normalize_username(username)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    user = _auth_store().get_user(normalized_username)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    return AdminUserResponse(
        username=normalized_username,
        enabled=user.enabled,
        token_version=user.token_version,
        display_name=user.display_name,
        email=user.email,
        roles=user.roles,
        created_at=user.created_at.isoformat(),
        updated_at=user.updated_at.isoformat(),
        password_changed_at=user.password_changed_at.isoformat(),
        last_login_at=user.last_login_at.isoformat() if user.last_login_at is not None else None,
        config=_redact_user_config(user.config),
    )


class AuthContext(BaseModel):
    """Resolved principal for a request. ``grants`` is ``None`` for cookie sessions
    (full access); for API keys it is the set of grants the key carries."""

    identity: UserIdentity
    grants: frozenset[ApiKeyGrant] | None = None

    def allows(self, scope: Scope, access: Access) -> bool:
        """Whether an API key's grants cover *scope*/*access*; a cookie session passes any scope check."""
        return self.grants is None or any(grant.satisfies(scope, access) for grant in self.grants)


async def current_user(request: Request) -> UserIdentity:
    """Cookie-session identity only. Used by login-bootstrap and key-management routes."""
    session_cookie = request.cookies.get(server._config.auth.cookie.name)
    if not session_cookie:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    identity = _auth_store().validate_session_token(session_cookie)
    if identity is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid session")
    return identity


async def current_auth_context(request: Request) -> AuthContext:
    """Resolve identity from the session cookie OR an ``Authorization: Bearer`` API key."""
    session_cookie = request.cookies.get(server._config.auth.cookie.name)
    if session_cookie:
        identity = _auth_store().validate_session_token(session_cookie)
        if identity is not None:
            return AuthContext(identity=identity, grants=None)

    authorization = request.headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
        result = _api_key_store().validate_key(token)
        if result is not None:
            identity, grants = result
            return AuthContext(identity=identity, grants=frozenset(grants))

    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")


def owned_session_state(session_id: str, user: UserIdentity) -> SessionState:
    """The session's state if *user* owns it. A session of someone else's is as missing as one that does not exist."""
    state = server._engine.session_mgr.load_state(session_id)
    if state is None or not server._engine.session_mgr.is_owned_by(session_id, user.username):
        raise HTTPException(status_code=404, detail="Session not found")
    return state


def _enforce_scope(ctx: AuthContext, scope: Scope, access: Access) -> UserIdentity:
    if not ctx.allows(scope, access):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"API key missing {scope.value}:{access.value} scope",
        )
    if scope is Scope.admin and not has_admin_role(ctx.identity.roles):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin role required")
    return ctx.identity


def require(scope: Scope, access: Access) -> Callable[[AuthContext], Awaitable[UserIdentity]]:
    """Build a dependency that requires the given scope/access for API keys.

    Cookie sessions bypass scope checks (full access), except ``admin`` which always
    requires the admin role.
    """

    async def dependency(ctx: Annotated[AuthContext, Depends(current_auth_context)]) -> UserIdentity:
        return _enforce_scope(ctx, scope, access)

    return dependency


async def require_browser_session(ctx: Annotated[AuthContext, Depends(current_auth_context)]) -> UserIdentity:
    if ctx.grants is not None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Browser session required")
    return ctx.identity


async def current_ws_context(websocket: WebSocket) -> AuthContext:
    cookie_name = server._config.auth.cookie.name
    token = websocket.cookies.get(cookie_name)
    ticket = websocket.query_params.get("ticket")
    api_key = websocket.query_params.get("api_key")
    # Try each credential in order, falling through on failure (a stale browser cookie must not
    # block a valid api_key in the query string — mirrors the REST cookie→Bearer fall-through).
    if token:
        identity = _auth_store().validate_session_token(token)
        if identity is not None:
            return AuthContext(identity=identity, grants=None)
    if ticket:
        identity = _auth_store().validate_websocket_token(ticket)
        if identity is not None:
            return AuthContext(identity=identity, grants=None)
    if api_key:
        result = _api_key_store().validate_key(api_key)
        if result is not None:
            identity, grants = result
            return AuthContext(identity=identity, grants=frozenset(grants))
    raise WebSocketException(code=status.WS_1008_POLICY_VIOLATION)


async def verify_ws_context(websocket: WebSocket) -> AuthContext:
    """A live session stream's principal: the sockets only send, so following a session takes sessions:read."""
    ctx = await current_ws_context(websocket)
    if not ctx.allows(Scope.sessions, Access.read):
        raise WebSocketException(code=status.WS_1008_POLICY_VIOLATION)
    return ctx


async def verify_token(ctx: Annotated[AuthContext, Depends(current_auth_context)]) -> UserIdentity:
    """Any authenticated principal (cookie or API key), no scope requirement."""
    return ctx.identity


async def verify_ws_token(websocket: WebSocket) -> UserIdentity:
    return (await verify_ws_context(websocket)).identity


async def verify_admin_user(ctx: Annotated[AuthContext, Depends(current_auth_context)]) -> UserIdentity:
    return _enforce_scope(ctx, Scope.admin, Access.write)


def _enabled_admin_usernames() -> set[str]:
    return {
        username
        for username, user in _auth_store().load_users().users.items()
        if user.enabled and has_admin_role(user.roles)
    }


def _assert_not_removing_last_admin(username: str, updates: dict[str, object]) -> None:
    normalized_username = normalize_username(username)
    enabled_admins = _enabled_admin_usernames()
    if normalized_username not in enabled_admins or len(enabled_admins) > 1:
        return

    existing = _auth_store().get_user(normalized_username)
    if existing is None:
        return

    next_enabled = updates.get("enabled", existing.enabled)
    next_roles = updates.get("roles", existing.roles)
    if next_enabled is False or not (isinstance(next_roles, list) and has_admin_role(next_roles)):
        raise HTTPException(status_code=400, detail="Cannot remove the last enabled admin")


def _assert_user_can_be_deleted(username: str, admin_user: UserIdentity) -> None:
    normalized_username = normalize_username(username)
    if normalized_username == normalize_username(admin_user.username):
        raise HTTPException(status_code=400, detail="Cannot delete your own user")

    existing = _auth_store().get_user(normalized_username)
    if existing is None:
        raise HTTPException(status_code=404, detail="User not found")

    if existing.enabled and has_admin_role(existing.roles) and len(_enabled_admin_usernames()) <= 1:
        raise HTTPException(status_code=400, detail="Cannot remove the last enabled admin")


@asynccontextmanager
async def _provision_user_repo(username: str, git: UserGitConfig) -> AsyncGenerator[os.stat_result, None]:
    # Claim the directory exclusively before Git writes anything. A failed pull must not leave a
    # partial checkout that blocks retry, nor may rollback remove a directory someone else supplied.
    registry = getattr(server, "_knowledge_repo_registry", None)
    if registry is None:
        raise HTTPException(status_code=503, detail="Knowledge repo registry is not initialized")
    path = registry.knowledge_repos_dir / username
    try:
        path.mkdir(parents=True)
    except FileExistsError as exc:
        raise ValueError(f"Knowledge path {path} already exists") from exc
    created = path.lstat()
    try:
        await _bootstrap_user_knowledge_repo(username, git, creating=True)
        yield created
    except (Exception, asyncio.CancelledError):
        if path.exists(follow_symlinks=False) and os.path.samestat(created, path.lstat()):
            # A replacement can appear under the username while deletion waits for a worker.
            failed = path.rename(path.with_name(f".failed-{uuid4().hex}"))
            if not os.path.samestat(created, failed.lstat()):
                raise RuntimeError(f"Knowledge directory changed during cleanup; preserved at {failed}") from None
            await asyncio.to_thread(shutil.rmtree, failed)
        raise


async def _bootstrap_user_knowledge_repo(username: str, git: UserGitConfig, *, creating: bool = False) -> None:
    normalized_username = normalize_username(username)
    repo_registry = getattr(server, "_knowledge_repo_registry", None)
    runtime = getattr(server, "_knowledge_git_runtime", None)
    if repo_registry is None:
        raise HTTPException(status_code=503, detail="Knowledge repo registry is not initialized")
    if runtime is None:
        raise HTTPException(status_code=503, detail="Git runtime is not initialized")

    try:
        await runtime.apply_user_config(normalized_username, git)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Knowledge Git settings reload failed")
        raise HTTPException(status_code=500, detail=f"Git settings reload failed: {exc}") from exc

    handle = repo_registry.ensure_user_repo(normalized_username)
    try:
        committed = await handle.git_store.commit(
            partial(ensure_knowledge_dir, handle.knowledge_dir), "🔧 bootstrap: seed default files"
        )
    except RuntimeError as exc:
        if creating:
            raise HTTPException(status_code=500, detail="Could not seed the knowledge repository") from exc
        logger.warning(f"Bootstrap knowledge seed commit failed for user {normalized_username}: {exc}")
        return
    if committed and handle.git_store.remote_configured:
        await handle.git_store.push_to_remote()


@router.post("/auth/login", response_model=LoginResponse)
async def login(request: Request, response: Response, body: LoginRequest) -> LoginResponse:
    store = _auth_store()
    try:
        username = normalize_username(body.username)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    user = store.verify_password(username, body.password.get_secret_value())
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid username or password")
    auth_session = store.create_session(username=username, user_agent=request.headers.get("user-agent", ""))
    token = store.issue_session_token(auth_session)
    cookie = server._config.auth.cookie
    response.set_cookie(
        key=cookie.name,
        value=token,
        max_age=cookie.ttl_seconds,
        expires=cookie.ttl_seconds,
        httponly=True,
        secure=cookie.secure,
        samesite=cookie.same_site,
        path="/",
    )
    return LoginResponse(user=_public_identity(user.identity(username)))


@router.post("/auth/logout", status_code=204)
async def logout(
    request: Request,
    response: Response,
) -> Response:
    session_cookie = request.cookies.get(server._config.auth.cookie.name)
    if session_cookie:
        _auth_store().revoke_token(session_cookie)
    cookie = server._config.auth.cookie
    response.delete_cookie(key=cookie.name, path="/")
    response.status_code = 204
    return response


@router.get("/auth/me", response_model=PublicUserIdentity)
async def me(ctx: Annotated[AuthContext, Depends(current_auth_context)]) -> PublicUserIdentity:
    identity = _public_identity(ctx.identity)
    if ctx.grants is None:
        return identity
    # Any key may ask who it is and what it may do. The settings are what preferences:read reads.
    return identity.model_copy(
        update={
            "scopes": sorted(grant.to_str() for grant in ctx.grants),
            "config": identity.config if ctx.allows(Scope.preferences, Access.read) else {},
        }
    )


@router.post("/auth/ws-ticket", response_model=WebSocketTicketResponse)
async def create_websocket_ticket(
    request: Request,
    _user: Annotated[UserIdentity, Depends(current_user)],
) -> WebSocketTicketResponse:
    session_cookie = request.cookies.get(server._config.auth.cookie.name)
    if not session_cookie:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    ticket = _auth_store().issue_websocket_token(session_cookie)
    if ticket is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid session")
    return WebSocketTicketResponse(ticket=ticket)


@router.get("/admin/users", response_model=list[AdminUserResponse])
async def list_admin_users(
    _admin_user: Annotated[UserIdentity, Depends(require(Scope.admin, Access.read))],
) -> list[AdminUserResponse]:
    users = _auth_store().load_users().users
    return [_user_response(username) for username in sorted(users)]


@router.post("/admin/users", response_model=AdminUserResponse, status_code=201)
async def create_admin_user(
    body: AdminUserCreateRequest,
    _admin_user: Annotated[UserIdentity, Depends(require(Scope.admin, Access.write))],
) -> AdminUserResponse:
    store = _auth_store()
    try:
        store.check_new_username(body.username)
        if not body.password:
            raise ValueError("password must not be empty")
        config = _config_with_preserved_backend_passwords(None, body.config)
        # A chat created during setup would outlive a rollback and be inherited on retry.
        async with _provision_user_repo(body.username, config.git) as repo:
            store.create_user(
                username=body.username,
                password=body.password.get_secret_value(),
                display_name=body.display_name,
                email=body.email,
                roles=body.roles,
                config=config,
                provisioned_repo=repo,
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _user_response(body.username)


@router.patch("/admin/users/{username}", response_model=AdminUserResponse)
async def update_admin_user(
    username: str,
    body: AdminUserUpdateRequest,
    _admin_user: Annotated[UserIdentity, Depends(require(Scope.admin, Access.write))],
) -> AdminUserResponse:
    store = _auth_store()
    existing_user = store.get_user(username)
    if existing_user is None:
        raise HTTPException(status_code=404, detail="User not found")
    changed = None
    updates = body.model_dump(exclude_unset=True, exclude={"config", "password"})
    password = body.password if "password" in body.model_fields_set else None
    git_config_changed = False
    if "config" in body.model_fields_set and body.config is not None:
        merged_config = _merge_user_config_patch(username, body.config)
        updates["config"] = merged_config
        git_config_changed = merged_config.git != existing_user.config.git
    try:
        if updates:
            _assert_not_removing_last_admin(username, updates)
            changed = store.update_user(username, updates)
        if password is not None:
            changed = store.set_password(username, password.get_secret_value())
        if changed is not None and changed.enabled and (not existing_user.enabled or git_config_changed):
            await _bootstrap_user_knowledge_repo(username, changed.config.git)
        if changed is not None and changed.config.default_models != existing_user.config.default_models:
            server._engine.reset_user_models(username)
    except Exception as exc:
        if changed is not None:
            store.rollback_user_change(username, changed, existing_user)
        if isinstance(exc, KeyError):
            raise HTTPException(status_code=404, detail="User not found") from exc
        if isinstance(exc, ValueError):
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        raise
    return _user_response(username)


@router.delete("/admin/users/{username}", status_code=204)
async def delete_admin_user(
    username: str,
    admin_user: Annotated[UserIdentity, Depends(require(Scope.admin, Access.write))],
) -> Response:
    try:
        normalized_username = normalize_username(username)
        _assert_user_can_be_deleted(normalized_username, admin_user)
        _auth_store().delete_user(normalized_username)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="User not found") from exc
    return Response(status_code=204)
