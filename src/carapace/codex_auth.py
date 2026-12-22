"""ChatGPT subscription (OpenAI Codex) accounts: per-user credentials, providers and the login flow."""

from __future__ import annotations

import base64
import json
import secrets
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import httpx2
from loguru import logger
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.providers.openai_codex import (
    CredentialsRefreshError,
    OpenAICodexCredentials,
    OpenAICodexCredentialSource,
    OpenAICodexOAuthFlow,
    OpenAICodexProvider,
)
from sqlalchemy import delete, select, update
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from .database.engine import SessionFactory, affected_rows, saving_secrets
from .database.models import User, UserCodexCredentialsRow
from .llm import retry_http_client
from .models.config import CODEX_PROVIDER

# The authorization code is short-lived on OpenAI's side as well; this only bounds how long an
# abandoned login occupies memory.
_LOGIN_TTL = timedelta(minutes=10)

_PROFILE_CLAIM = "https://api.openai.com/profile"
_TOKEN_ENDPOINT_HOST = "auth.openai.com"


# Shown when the stored grant can no longer be refreshed (revoked, or its single-use refresh token
# was spent elsewhere): only a fresh login fixes that.
CODEX_RECONNECT_MESSAGE = (
    "Your ChatGPT subscription login is no longer valid. Reconnect it under Settings > ChatGPT subscription."
)

CODEX_UNAVAILABLE_MESSAGE = (
    "OpenAI's login server can't be reached right now. This is usually temporary: try again in a few minutes."
)


class CodexNotConnectedError(ModelAPIError):
    """A Codex model was used by a user who has not connected a ChatGPT subscription."""

    def __init__(self, user: str) -> None:
        super().__init__(
            model_name=CODEX_PROVIDER,
            message=(
                f"User {user!r} has not connected a ChatGPT subscription. "
                "Connect one under Settings > ChatGPT subscription to use openai-codex models."
            ),
        )


class CodexUnavailableError(CredentialsRefreshError):
    """OpenAI's token endpoint gave no usable answer, which says nothing about the user's login."""

    def __init__(self) -> None:
        super().__init__(CODEX_UNAVAILABLE_MESSAGE)


class CodexLoginError(ValueError):
    """The pasted login redirect cannot complete a login."""


@dataclass(frozen=True)
class CodexConnection:
    email: str | None
    updated_at: datetime


class CodexCredentialStore:
    """Database rows holding each user's Codex OAuth credentials."""

    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory

    def connection(self, user: str) -> CodexConnection | None:
        with self._session_factory() as db:
            row = db.get(UserCodexCredentialsRow, user)
            return None if row is None else CodexConnection(email=row.email, updated_at=row.updated_at)

    def load(self, user: str) -> OpenAICodexCredentials:
        with self._session_factory() as db:
            row = db.get(UserCodexCredentialsRow, user)
            if row is None:
                raise CodexNotConnectedError(user)
            return OpenAICodexCredentials(
                access_token=row.access_token, refresh_token=row.refresh_token, account_id=row.account_id
            )

    def connected_users(self) -> list[str]:
        """The enabled users with a connected subscription."""
        with self._session_factory() as db:
            connected = select(UserCodexCredentialsRow.user).join(User, User.username == UserCodexCredentialsRow.user)
            return list(db.scalars(connected.where(User.enabled).order_by(User.username)))

    def connect(self, user: str, credentials: OpenAICodexCredentials, *, email: str | None) -> CodexConnection:
        now = datetime.now(tz=UTC)
        with saving_secrets(), self._session_factory.begin() as db:
            db.merge(
                UserCodexCredentialsRow(
                    user=user,
                    access_token=credentials.access_token,
                    refresh_token=credentials.refresh_token,
                    account_id=credentials.account_id,
                    email=email,
                    updated_at=now,
                )
            )
        return CodexConnection(email=email, updated_at=now)

    def rotate(self, user: str, credentials: OpenAICodexCredentials) -> None:
        """Store refreshed tokens. Never recreates a row: a disconnect must not be undone by a refresh."""
        with saving_secrets(), self._session_factory.begin() as db:
            result = db.execute(
                update(UserCodexCredentialsRow)
                .where(UserCodexCredentialsRow.user == user)
                .values(
                    access_token=credentials.access_token,
                    refresh_token=credentials.refresh_token,
                    account_id=credentials.account_id,
                    updated_at=datetime.now(tz=UTC),
                )
            )
            if affected_rows(result) == 0:
                raise CodexNotConnectedError(user)

    def disconnect(self, user: str) -> bool:
        with self._session_factory.begin() as db:
            result = db.execute(delete(UserCodexCredentialsRow).where(UserCodexCredentialsRow.user == user))
            return affected_rows(result) > 0


class UserCodexCredentialSource(OpenAICodexCredentialSource):
    """One user's row in the credential store, as the provider's durable credential source."""

    def __init__(self, store: CodexCredentialStore, user: str) -> None:
        self._store = store
        self._user = user

    async def load(self) -> OpenAICodexCredentials:
        return self._store.load(self._user)

    async def save(self, credentials: OpenAICodexCredentials) -> None:
        self._store.rotate(self._user, credentials)


@contextmanager
def _token_request() -> Generator[None]:
    """Report a failed token request without the request.

    Its form holds the refresh token or the login code, and loguru prints the variables of every frame, chained
    exceptions included.
    """
    try:
        yield
    except CredentialsRefreshError as exc:
        raise CredentialsRefreshError(exc.message) from None
    except httpx2.HTTPError as exc:
        logger.warning(f"OpenAI's token endpoint is unavailable: {type(exc).__name__}: {exc}")
        raise CodexUnavailableError() from None


async def _raise_for_token_endpoint_outage(response: httpx2.Response) -> None:
    """Response hook: pydantic-ai reports every error status alike, whether the grant is rejected or the server down."""
    if response.request.url.host == _TOKEN_ENDPOINT_HOST and response.is_server_error:
        response.raise_for_status()


# Nothing was sent if connecting failed, so the single-use refresh token is still good. The OpenAI SDK's own retries
# don't see these errors, because they leave the refresh as CodexUnavailableError.
_retry_connecting = retry(
    retry=retry_if_exception_type((httpx2.ConnectError, httpx2.ConnectTimeout)),
    wait=wait_exponential(multiplier=0.5),
    stop=stop_after_attempt(3),
    reraise=True,
)


class _UserCodexProvider(OpenAICodexProvider):
    async def _refresh_grant(
        self, credentials: OpenAICodexCredentials, http_client: httpx2.AsyncClient
    ) -> OpenAICodexCredentials:
        with _token_request():
            return await _retry_connecting(super()._refresh_grant)(credentials, http_client)


@dataclass(frozen=True)
class _PendingLogin:
    flow: OpenAICodexOAuthFlow
    started_at: datetime


class CodexAccounts:
    """Per-user ChatGPT subscription lifecycle: login, disconnect, and the provider serving requests.

    Every model of a user shares one provider: the provider is the single-flight unit for token
    refreshes, and refresh tokens are single-use, so two providers refreshing the same user's grant
    concurrently would spend the same token and log that user out.

    Pending logins live in memory. The server runs as a single replica and a login only has to
    survive the minutes between opening the authorize URL and pasting the redirect back.
    """

    def __init__(self, store: CodexCredentialStore) -> None:
        self._store = store
        self._providers: dict[str, OpenAICodexProvider] = {}
        self._pending: dict[str, _PendingLogin] = {}

    def provider_for(self, user: str) -> OpenAICodexProvider:
        """The user's provider. Construction does no I/O: credentials load on the first request."""
        provider = self._providers.get(user)
        if provider is None:
            http_client = retry_http_client()
            http_client.event_hooks["response"].append(_raise_for_token_endpoint_outage)
            provider = _UserCodexProvider(
                credential_source=UserCodexCredentialSource(self._store, user), http_client=http_client
            )
            self._providers[user] = provider
        return provider

    def connected_providers(self) -> dict[str, OpenAICodexProvider]:
        """The provider of every enabled user with a connected subscription."""
        return {user: self.provider_for(user) for user in self._store.connected_users()}

    def connection(self, user: str) -> CodexConnection | None:
        return self._store.connection(user)

    def connected_users(self) -> list[str]:
        return self._store.connected_users()

    def start_login(self, user: str) -> str:
        """Begin a login and return the authorize URL; replaces any login the user left pending."""
        flow = OpenAICodexOAuthFlow()
        self._pending[user] = _PendingLogin(flow=flow, started_at=datetime.now(tz=UTC))
        return flow.authorization_url()

    async def complete_login(self, user: str, redirect_url: str) -> CodexConnection:
        """Finish the user's pending login from the localhost redirect URL their browser landed on."""
        code, state = _parse_redirect(redirect_url)
        pending = self._pending.get(user)
        if pending is None or datetime.now(tz=UTC) - pending.started_at > _LOGIN_TTL:
            self._pending.pop(user, None)
            raise CodexLoginError("No ChatGPT login is in progress or it expired. Start the login again.")
        if not secrets.compare_digest(state.encode(), pending.flow.state.encode()):
            raise CodexLoginError("This redirect URL belongs to a different login attempt. Start the login again.")
        del self._pending[user]
        with _token_request():
            credentials = await pending.flow.exchange_code(code)
        email = _email_from_access_token(credentials.access_token)
        # The token must not be in this line: loguru prints the values of the lines in a traceback.
        connection = self._store.connect(user, credentials, email=email)
        # The cached provider holds the previous login in memory and would keep using it.
        self._providers.pop(user, None)
        return connection

    def disconnect(self, user: str) -> bool:
        self._pending.pop(user, None)
        self._providers.pop(user, None)
        return self._store.disconnect(user)


def _parse_redirect(redirect_url: str) -> tuple[str, str]:
    query = parse_qs(urlsplit(redirect_url.strip()).query)
    if error := query.get("error"):
        description = query.get("error_description", error)[0]
        raise CodexLoginError(f"ChatGPT login failed: {description}")
    code = query.get("code")
    state = query.get("state")
    if not code or not state:
        raise CodexLoginError("The pasted URL has no 'code' and 'state' parameters. Paste the full address bar URL.")
    return code[0], state[0]


def _email_from_access_token(access_token: str) -> str | None:
    """The account email from the access token's unverified profile claim, for display only.

    Read from the access token because ``exchange_code()`` does not hand out the id_token.
    """
    try:
        segment = access_token.split(".")[1]
        payload = json.loads(base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))
    except (IndexError, ValueError):
        return None
    profile = payload.get(_PROFILE_CLAIM) if isinstance(payload, dict) else None
    email = profile.get("email") if isinstance(profile, dict) else None
    return email if isinstance(email, str) and email else None
