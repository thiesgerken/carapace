"""Auth module tests (no LLM tokens needed)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from carapace.auth import (
    ADMIN_ROLE,
    ADMIN_USERNAME,
    BOOTSTRAP_ADMIN_PASSWORD_MIN_LENGTH,
    BOOTSTRAP_ADMIN_PASSWORD_SUGGESTED_LENGTH,
    AuthSession,
    AuthStore,
    SessionsFile,
    hash_password,
    normalize_username,
    refuse_old_bootstrap_password_name,
    validate_bootstrap_admin_password,
    verify_password,
)
from carapace.database.engine import SessionFactory
from carapace.models.config import AuthConfig, JwtCookieConfig
from carapace.models.user import UserConfig


def test_validate_bootstrap_admin_password_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CARAPACE_BOOTSTRAP_ADMIN_PASSWORD", "test-token-12345")
    assert validate_bootstrap_admin_password() == "test-token-12345"


def test_validate_bootstrap_admin_password_strips_whitespace(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CARAPACE_BOOTSTRAP_ADMIN_PASSWORD", "  my-token-is-long  ")
    assert validate_bootstrap_admin_password() == "my-token-is-long"


def test_validate_bootstrap_admin_password_raises_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CARAPACE_BOOTSTRAP_ADMIN_PASSWORD", raising=False)
    with pytest.raises(RuntimeError, match="CARAPACE_BOOTSTRAP_ADMIN_PASSWORD"):
        validate_bootstrap_admin_password()


def test_validate_bootstrap_admin_password_raises_when_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CARAPACE_BOOTSTRAP_ADMIN_PASSWORD", "")
    with pytest.raises(RuntimeError, match="CARAPACE_BOOTSTRAP_ADMIN_PASSWORD"):
        validate_bootstrap_admin_password()


def test_validate_bootstrap_admin_password_raises_when_too_short_with_suggestion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CARAPACE_BOOTSTRAP_ADMIN_PASSWORD", "short")

    with pytest.raises(RuntimeError, match=rf"at least {BOOTSTRAP_ADMIN_PASSWORD_MIN_LENGTH} characters") as exc_info:
        validate_bootstrap_admin_password()

    suggestion = str(exc_info.value).split("Suggested replacement: ", maxsplit=1)[1]
    assert len(suggestion) == BOOTSTRAP_ADMIN_PASSWORD_SUGGESTED_LENGTH
    assert suggestion.isalnum()


@pytest.mark.parametrize("new", [None, ""])
def test_only_the_old_password_variable_is_refused(monkeypatch: pytest.MonkeyPatch, new: str | None) -> None:
    monkeypatch.setenv("CARAPACE_TOKEN", "bootstrap-secret-123")
    monkeypatch.delenv("CARAPACE_BOOTSTRAP_ADMIN_PASSWORD", raising=False)
    if new is not None:
        monkeypatch.setenv("CARAPACE_BOOTSTRAP_ADMIN_PASSWORD", new)

    with pytest.raises(RuntimeError, match="CARAPACE_BOOTSTRAP_ADMIN_PASSWORD") as refused:
        refuse_old_bootstrap_password_name()
    assert "bootstrap-secret-123" not in str(refused.value)


def test_the_new_password_variable_wins_over_the_old_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CARAPACE_TOKEN", "old-secret-of-the-admin")
    monkeypatch.setenv("CARAPACE_BOOTSTRAP_ADMIN_PASSWORD", "bootstrap-secret-123")

    refuse_old_bootstrap_password_name()
    assert validate_bootstrap_admin_password() == "bootstrap-secret-123"


def test_no_password_variable_is_fine_until_a_bootstrap_admin_is_needed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CARAPACE_TOKEN", raising=False)
    monkeypatch.delenv("CARAPACE_BOOTSTRAP_ADMIN_PASSWORD", raising=False)

    refuse_old_bootstrap_password_name()


def test_normalize_username_accepts_canonical_usernames() -> None:
    assert normalize_username("thies") == "thies"
    assert normalize_username("ada-lovelace_01.test") == "ada-lovelace_01.test"


@pytest.mark.parametrize(
    ("username", "message"),
    [
        ("", "username must not be empty"),
        (" ", "username must not be empty"),
        (" thies", "username must not contain leading or trailing whitespace"),
        ("thies ", "username must not contain leading or trailing whitespace"),
        ("Thies", "username must be lowercase"),
        ("thies gerken", "username may only contain lowercase letters, digits, '_', '-', or '.'"),
        ("thies!", "username may only contain lowercase letters, digits, '_', '-', or '.'"),
    ],
)
def test_normalize_username_rejects_noncanonical_usernames(username: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        normalize_username(username)


def test_password_hashing_never_accepts_plaintext_hashes() -> None:
    password_hash = hash_password("correct-horse-battery")

    assert password_hash != "correct-horse-battery"
    assert verify_password("correct-horse-battery", password_hash) is True
    assert verify_password("wrong", password_hash) is False
    assert verify_password("correct-horse-battery", "") is False

    with pytest.raises(ValueError, match="password must not be empty"):
        hash_password("")


def test_create_user_persists_and_verifies_password(db_factory, tmp_path) -> None:
    store = AuthStore(db_factory, AuthConfig(), tmp_path)
    config = UserConfig(default_models={"agent": "anthropic:test"})

    user = store.create_user(
        username="thies",
        password="secret",
        display_name=" Thies Gerken ",
        email=" thies@example.com ",
        roles=[" Admin ", ""],
        config=config,
    )

    assert user.password_hash != "secret"
    persisted = store.load_users().users
    assert list(persisted) == ["thies"]
    assert persisted["thies"].display_name == "Thies Gerken"
    assert persisted["thies"].email == "thies@example.com"
    assert persisted["thies"].roles == ["admin"]
    assert persisted["thies"].config.default_models.agent == "anthropic:test"
    assert store.verify_password("thies", "secret") is not None
    assert store.verify_password("thies", "wrong") is None


def test_verify_password_rejects_invalid_username_format(db_factory, tmp_path) -> None:
    store = AuthStore(db_factory, AuthConfig(), tmp_path)
    store.create_user(username="thies", password="secret")

    with pytest.raises(ValueError, match="username must be lowercase"):
        store.verify_password("THIES", "secret")


def test_user_git_config_rejects_secret_source_objects() -> None:
    with pytest.raises(ValidationError):
        UserConfig.model_validate(
            {
                "git": {
                    "remote": "https://gitea.example.com/team/knowledge.git",
                    "token": {"env": "CARAPACE_GIT_TOKEN"},
                }
            }
        )


def test_create_user_rejects_invalid_and_duplicate_usernames(db_factory, tmp_path) -> None:
    store = AuthStore(db_factory, AuthConfig(), tmp_path)

    with pytest.raises(ValueError, match="username must not be empty"):
        store.create_user(username=" ", password="secret")

    with pytest.raises(ValueError, match="username must be lowercase"):
        store.create_user(username="Thies", password="secret")

    store.create_user(username="thies", password="secret")

    with pytest.raises(ValueError, match="already exists"):
        store.create_user(username="thies", password="secret")


@pytest.mark.parametrize("name", [".", ".."])
def test_account_repo_must_not_be_a_parent_directory(db_factory: SessionFactory, tmp_path: Path, name: str) -> None:
    store = AuthStore(db_factory, AuthConfig(), tmp_path)
    with pytest.raises(ValueError, match="knowledge directory"):
        store.create_user(username=name, password="initial")
    assert store.get_user(name) is None


def test_deletion_reserves_the_name_even_without_owned_data(db_factory: SessionFactory, tmp_path: Path) -> None:
    store = AuthStore(db_factory, AuthConfig(), tmp_path)
    store.create_user(username="alice", password="initial")
    store.delete_user("alice")

    restarted = AuthStore(db_factory, AuthConfig(), tmp_path)
    with pytest.raises(ValueError, match=r"'alice'.*deleted account.*cannot be reused"):
        restarted.create_user(username="alice", password="new")
    assert restarted.get_user("alice") is None
    restarted.create_user(username="bob", password="unrelated")
    assert restarted.verify_password("bob", "unrelated") is not None


@pytest.fixture
def admin_deleted_earlier(db_factory: SessionFactory, tmp_path: Path) -> AuthStore:
    store = AuthStore(db_factory, AuthConfig(), tmp_path)
    store.create_user(username=ADMIN_USERNAME, password="initial", roles=[ADMIN_ROLE])
    store.delete_user(ADMIN_USERNAME)
    return store


def test_bootstrap_does_not_reclaim_a_deleted_admin(
    admin_deleted_earlier: AuthStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CARAPACE_BOOTSTRAP_ADMIN_PASSWORD", "bootstrap-secret-123")
    store = admin_deleted_earlier

    assert store.ensure_bootstrap_admin() == "admin-2"
    assert store.get_user(ADMIN_USERNAME) is None
    created = store.verify_password("admin-2", "bootstrap-secret-123")
    assert created is not None
    assert created.roles == [ADMIN_ROLE]
    assert store.ensure_bootstrap_admin() is None
    with pytest.raises(ValueError, match=r"'admin'.*deleted account"):
        store.create_user(username=ADMIN_USERNAME, password="new")


def test_bootstrap_skips_every_name_that_is_taken(
    admin_deleted_earlier: AuthStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CARAPACE_BOOTSTRAP_ADMIN_PASSWORD", "bootstrap-secret-123")
    store = admin_deleted_earlier
    store.create_user(username="admin-2", password="not an admin")
    store.create_user(username="admin-3", password="initial")
    store.delete_user("admin-3")

    assert store.ensure_bootstrap_admin() == "admin-4"
    other = store.verify_password("admin-2", "not an admin")
    assert other is not None
    assert other.roles == []


def test_bootstrap_refuses_an_existing_knowledge_directory(
    db_factory: SessionFactory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CARAPACE_BOOTSTRAP_ADMIN_PASSWORD", "bootstrap-secret-123")
    store = AuthStore(db_factory, AuthConfig(), tmp_path)
    (tmp_path / "knowledges" / ADMIN_USERNAME).mkdir(parents=True)

    with pytest.raises(ValueError, match=r"knowledges/admin.*Move it away"):
        store.ensure_bootstrap_admin()
    assert store.load_users().users == {}


def test_ensure_bootstrap_admin_creates_admin_from_env(db_factory, tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CARAPACE_BOOTSTRAP_ADMIN_PASSWORD", "bootstrap-secret-123")
    store = AuthStore(db_factory, AuthConfig(), tmp_path)

    created = store.ensure_bootstrap_admin()
    repeated = store.ensure_bootstrap_admin()

    assert created == ADMIN_USERNAME
    assert repeated is None
    assert store.verify_password(ADMIN_USERNAME, "bootstrap-secret-123") is not None
    admin = store.get_user(ADMIN_USERNAME)
    assert admin is not None
    assert admin.roles == [ADMIN_ROLE]


def test_ensure_bootstrap_admin_skips_when_another_admin_exists(
    db_factory,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CARAPACE_BOOTSTRAP_ADMIN_PASSWORD", raising=False)
    store = AuthStore(db_factory, AuthConfig(), tmp_path)
    store.create_user(username="thies", password="secret", roles=[ADMIN_ROLE])

    created = store.ensure_bootstrap_admin()

    assert created is None
    assert store.get_user(ADMIN_USERNAME) is None


def test_ensure_bootstrap_admin_repairs_disabled_admin_placeholder(
    db_factory,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CARAPACE_BOOTSTRAP_ADMIN_PASSWORD", "bootstrap-secret-123")
    store = AuthStore(db_factory, AuthConfig(), tmp_path)
    store.create_user(username=ADMIN_USERNAME, password="temporary-secret")
    placeholder = store.update_user(ADMIN_USERNAME, {"enabled": False, "password_hash": ""})

    assert store.ensure_bootstrap_admin() == ADMIN_USERNAME
    repaired = store.get_user(ADMIN_USERNAME)

    assert repaired is not None
    assert repaired.enabled is True
    assert repaired.roles == [ADMIN_ROLE]
    assert repaired.token_version == placeholder.token_version + 1
    assert store.verify_password(ADMIN_USERNAME, "bootstrap-secret-123") is not None


def test_disabled_users_cannot_login_or_keep_existing_sessions(db_factory, tmp_path) -> None:
    store = AuthStore(db_factory, AuthConfig(), tmp_path)
    store.create_user(username="thies", password="secret")
    auth_session = store.create_session(username="thies")
    token = store.issue_session_token(auth_session)

    assert store.validate_session_token(token) is not None

    store.update_user("thies", {"enabled": False})

    assert store.verify_password("thies", "secret") is None
    assert store.validate_session_token(token) is None


def test_session_token_roundtrip_persists_session_and_identity(db_factory, tmp_path) -> None:
    store = AuthStore(db_factory, AuthConfig(cookie=JwtCookieConfig(ttl_seconds=3600)), tmp_path)
    store.create_user(username="thies", password="secret", display_name="Thies")

    auth_session = store.create_session(username="thies", user_agent="pytest")
    token = store.issue_session_token(auth_session)
    identity = store.validate_session_token(token)

    assert auth_session.user == "thies"
    persisted_session = store.get_session(auth_session.id)
    assert persisted_session is not None
    assert persisted_session.user_agent == "pytest"
    persisted_user = store.get_user("thies")
    assert persisted_user is not None
    assert persisted_user.last_login_at is not None
    assert identity is not None
    assert identity.username == "thies"
    assert identity.display_name == "Thies"


def test_revoke_token_invalidates_session(db_factory, tmp_path) -> None:
    store = AuthStore(db_factory, AuthConfig(), tmp_path)
    store.create_user(username="thies", password="secret")
    auth_session = store.create_session(username="thies")
    token = store.issue_session_token(auth_session)

    assert store.revoke_token(token) is True
    assert store.validate_session_token(token) is None
    revoked_session = store.get_session(auth_session.id)
    assert revoked_session is not None
    assert revoked_session.revoked_at is not None
    assert store.revoke_token("not-a-token") is False


def test_create_session_prunes_expired_sessions_and_keeps_revoked_audit_trail(db_factory, tmp_path) -> None:
    store = AuthStore(db_factory, AuthConfig(cookie=JwtCookieConfig(ttl_seconds=3600)), tmp_path)
    store.create_user(username="thies", password="secret")
    now = datetime.now(tz=UTC)
    expired_session = AuthSession(
        id="expired-session",
        user="thies",
        created_at=now - timedelta(hours=2),
        expires_at=now - timedelta(hours=1),
    )
    revoked_session = AuthSession(
        id="revoked-session",
        user="thies",
        created_at=now - timedelta(minutes=30),
        expires_at=now + timedelta(minutes=30),
        revoked_at=now - timedelta(minutes=1),
    )
    store.save_sessions(
        SessionsFile(
            sessions={
                expired_session.id: expired_session,
                revoked_session.id: revoked_session,
            }
        )
    )

    fresh_session = store.create_session(username="thies")

    persisted_sessions = store.load_sessions().sessions
    assert list(persisted_sessions) == [revoked_session.id, fresh_session.id]
    assert persisted_sessions[revoked_session.id].revoked_at == revoked_session.revoked_at


def test_websocket_token_is_scoped_to_session_and_revocation(db_factory, tmp_path) -> None:
    store = AuthStore(db_factory, AuthConfig(cookie=JwtCookieConfig(ttl_seconds=3600)), tmp_path)
    store.create_user(username="thies", password="secret")
    auth_session = store.create_session(username="thies")
    session_token = store.issue_session_token(auth_session)

    websocket_token = store.issue_websocket_token(session_token)

    assert websocket_token is not None
    identity = store.validate_websocket_token(websocket_token)
    assert identity is not None
    assert identity.username == "thies"
    assert store.validate_session_token(websocket_token) is None
    store.revoke_token(session_token)
    assert store.validate_websocket_token(websocket_token) is None


def test_websocket_ticket_expires_after_a_minute_and_never_outlives_its_session(
    db_factory, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = AuthStore(db_factory, AuthConfig(cookie=JwtCookieConfig(ttl_seconds=3600)), tmp_path)
    store.create_user(username="thies", password="secret")
    session = store.create_session(username="thies")
    session_token = store.issue_session_token(session)
    start = datetime.now(tz=UTC)

    def at(moment: datetime) -> None:
        clock = MagicMock(wraps=datetime)
        clock.now.return_value = moment
        monkeypatch.setattr("carapace.auth.datetime", clock)

    at(start)
    ticket = store.issue_websocket_token(session_token)
    assert ticket is not None
    at(start + timedelta(seconds=50))
    assert store.validate_websocket_token(ticket) is not None
    at(start + timedelta(seconds=61))
    assert store.validate_websocket_token(ticket) is None
    assert store.validate_session_token(session_token) is not None

    at(session.expires_at - timedelta(seconds=10))
    last_ticket = store.issue_websocket_token(session_token)
    assert last_ticket is not None
    claims = store._decode_token_claims(last_ticket, expected_type="websocket")
    assert claims is not None
    assert claims.exp == int(session.expires_at.timestamp())
    at(session.expires_at + timedelta(seconds=1))
    assert store.validate_websocket_token(last_ticket) is None


def test_password_change_increments_token_version_and_invalidates_old_tokens(db_factory, tmp_path) -> None:
    store = AuthStore(db_factory, AuthConfig(), tmp_path)
    store.create_user(username="thies", password="old-secret")
    old_session = store.create_session(username="thies")
    old_token = store.issue_session_token(old_session)

    updated = store.set_password("thies", "new-secret")
    new_session = store.create_session(username="thies")
    new_token = store.issue_session_token(new_session)

    assert updated.token_version == 2
    assert store.verify_password("thies", "old-secret") is None
    assert store.verify_password("thies", "new-secret") is not None
    assert store.validate_session_token(old_token) is None
    assert store.validate_session_token(new_token) is not None


def test_set_password_raises_for_missing_user(db_factory, tmp_path) -> None:
    store = AuthStore(db_factory, AuthConfig(), tmp_path)

    with pytest.raises(KeyError):
        store.set_password("missing", "new-secret")


def test_expired_token_is_rejected(db_factory, tmp_path) -> None:
    store = AuthStore(db_factory, AuthConfig(), tmp_path)
    store.create_user(username="thies", password="secret")
    now = datetime.now(tz=UTC)
    expired_session = AuthSession(
        id="expired-session",
        user="thies",
        created_at=now - timedelta(minutes=2),
        expires_at=now - timedelta(minutes=1),
    )
    store.save_sessions(SessionsFile(sessions={expired_session.id: expired_session}))
    token = store.issue_session_token(expired_session)

    assert store.validate_session_token(token) is None


def test_token_signed_for_different_auth_config_is_rejected(db_factory, tmp_path) -> None:
    store = AuthStore(
        db_factory,
        AuthConfig(cookie=JwtCookieConfig(issuer="carapace-a", audience="web-a")),
        tmp_path,
    )
    store.create_user(username="thies", password="secret")
    auth_session = store.create_session(username="thies")
    token = store.issue_session_token(auth_session)

    other_config_store = AuthStore(
        db_factory,
        AuthConfig(cookie=JwtCookieConfig(issuer="carapace-b", audience="web-b")),
        tmp_path,
    )

    assert other_config_store.validate_session_token(token) is None


def test_signing_secret_is_reused_across_store_instances(db_factory, tmp_path) -> None:
    store = AuthStore(db_factory, AuthConfig(), tmp_path)
    first_secret = store.signing_secret()

    reloaded_store = AuthStore(db_factory, AuthConfig(), tmp_path)

    assert reloaded_store.signing_secret() == first_secret


def test_signing_secret_is_cached_per_store_instance(db_factory, tmp_path) -> None:
    store = AuthStore(db_factory, AuthConfig(), tmp_path)
    first_secret = store.signing_secret()
    store._secret_path.write_text("changed-on-disk", encoding="utf-8")

    assert store.signing_secret() == first_secret
    assert (tmp_path / "auth" / "session_secret").stat().st_mode & 0o777 == 0o600
