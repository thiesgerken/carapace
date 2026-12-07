"""What an automation lets the sessions it creates use: skills and credentials (docs/automations.md, "Access")."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from .builder.skill_config import ConfigRefusedError, config_at_head, skill_entry
from .builder.skills_head import skills_flake_at_head
from .models.automations import AutomationDefinition, CredentialLimit
from .models.session import SessionState


class DeclaredCredential(BaseModel):
    vault_path: str
    skill: str
    slot: str


class AutomationAccess(BaseModel):
    """The automation's limits resolved against the knowledge repo at HEAD, for the UI and the enforcement alike."""

    # The vault paths skills/config.json binds to a slot of an allowed skill that is listed and turned on.
    declared: list[DeclaredCredential]
    # Allowed by name, but skills/flake.nix does not list them.
    missing_skills: list[str]
    # Allowed by name, but turned off in skills/config.json.
    disabled_skills: list[str]


@dataclass(frozen=True)
class SessionRules:
    """The limits on a session an automation created, as its automation sets them now."""

    skills: list[str] | None
    credentials: CredentialLimit | None
    knowledge_push: bool


# A run of an automation deleted since keeps going in a session without owner; it keeps nothing it was not given.
DELETED_AUTOMATION_RULES = SessionRules(skills=[], credentials=CredentialLimit(), knowledge_push=False)


def session_rules(
    state: SessionState, get_automation: Callable[[str], AutomationDefinition | None]
) -> SessionRules | None:
    """The limits on *state*; None for a session no automation limits. Sessions an automation created follow it, but
    not one it runs in as its persistent session, where the user's own turns and the automation's share the sandbox.
    The user's chats are never limited."""
    if state.origin != "automation":
        return None
    automation = get_automation(state.owner.id) if state.owner is not None else None
    if automation is None:
        # Deleting an automation clears the owner of its sessions, while a run may still be queued or running.
        return DELETED_AUTOMATION_RULES
    if automation.persistent_session_id == state.session_id:
        return None
    return SessionRules(
        skills=automation.skills, credentials=automation.credentials, knowledge_push=automation.knowledge_push
    )


def allowed_skills(
    state: SessionState, get_automation: Callable[[str], AutomationDefinition | None]
) -> frozenset[str] | None:
    """The skills *state*'s agent may see and read; None for every skill."""
    rules = session_rules(state, get_automation)
    return None if rules is None or rules.skills is None else frozenset(rules.skills)


async def resolve_access(skills: list[str] | None, repo_dir: Path) -> AutomationAccess:
    """*skills* (None for every skill) resolved against the knowledge repo at HEAD."""
    head = await skills_flake_at_head(repo_dir)
    listed = [skill.name for skill in head.skills] if head is not None else []
    config = await _config_values(repo_dir)
    enabled = {name for name in listed if _entry(config, name).get("enable", True) is not False}
    chosen = listed if skills is None else skills
    named = skills or []
    return AutomationAccess(
        declared=[
            DeclaredCredential(vault_path=path, skill=skill, slot=slot)
            for skill in chosen
            if skill in enabled
            for slot, path in sorted(_entry(config, skill).get("credentials", {}).items())
            if isinstance(path, str) and path
        ],
        missing_skills=[skill for skill in named if skill not in listed],
        disabled_skills=[skill for skill in named if skill in listed and skill not in enabled],
    )


def allowed_vault_paths(credentials: CredentialLimit | None, access: AutomationAccess) -> frozenset[str] | None:
    """The vault paths a limited session may receive; None without a limit."""
    if credentials is None:
        return None
    return frozenset({credential.vault_path for credential in access.declared} | set(credentials.extra))


async def _config_values(repo_dir: Path) -> dict[str, Any]:
    # A broken skills/config.json declares nothing: the limit fails closed, and the skills page reports the error.
    try:
        return (await config_at_head(repo_dir)).values
    except ConfigRefusedError:
        return {}


def _entry(config: dict[str, Any], skill: str) -> dict[str, Any]:
    try:
        return skill_entry(config, skill)
    except ConfigRefusedError:
        return {}


SKILLS_CONFIG_PATH = "skills/config.json"


def push_refusal(rules: SessionRules, changed_paths: list[str]) -> str | None:
    """Why a push from a session under *rules* is refused, or None to review it as any push.

    With a credential limit, skills/config.json stays out of reach even where pushing is allowed: a slot bound there
    would add a declared credential.
    """
    if not rules.knowledge_push:
        return (
            "Denied: this automation may not push to the knowledge repo. The user decides that on the automation's "
            "page; keep the change local and say what it is in your answer."
        )
    if rules.credentials is not None and SKILLS_CONFIG_PATH in changed_paths:
        return (
            f"Denied: this automation's credentials are limited, so it may not change {SKILLS_CONFIG_PATH}, where "
            "skill slots are bound to vault paths. Push without that file, and leave the binding to the user."
        )
    return None
