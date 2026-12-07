"""What an automation lets the sessions it creates use: skills and credentials (docs/automations.md, "Access")."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from .builder.skill_config import ConfigRefusedError, config_at_head, skill_entry
from .builder.skills_head import skills_flake_at_head
from .models.automations import AutomationDefinition, AutomationDefinitionInput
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


def limiting_automation(
    state: SessionState, get_automation: Callable[[str], AutomationDefinition | None]
) -> AutomationDefinition | None:
    """The automation whose limits apply to *state*: the one that created the session and still owns it. Not one
    that runs in it as its persistent session, where the user's own turns and the automation's share the sandbox."""
    owner = state.owner
    if state.origin != "automation" or owner is None or owner.kind != "automation":
        return None
    automation = get_automation(owner.id)
    if automation is None or automation.persistent_session_id == state.session_id:
        return None
    return automation


def allowed_skills(
    state: SessionState, get_automation: Callable[[str], AutomationDefinition | None]
) -> frozenset[str] | None:
    """The skills *state*'s agent may see and read; None for every skill."""
    automation = limiting_automation(state, get_automation)
    return None if automation is None or automation.skills is None else frozenset(automation.skills)


async def resolve_access(automation: AutomationDefinitionInput, repo_dir: Path) -> AutomationAccess:
    head = await skills_flake_at_head(repo_dir)
    listed = [skill.name for skill in head.skills] if head is not None else []
    config = await _config_values(repo_dir)
    enabled = {name for name in listed if _entry(config, name).get("enable", True) is not False}
    chosen = listed if automation.skills is None else automation.skills
    named = automation.skills or []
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


def allowed_vault_paths(automation: AutomationDefinitionInput, access: AutomationAccess) -> frozenset[str] | None:
    """The vault paths the automation's sessions may receive; None without a limit."""
    if automation.credentials is None:
        return None
    return frozenset({credential.vault_path for credential in access.declared} | set(automation.credentials.extra))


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


def push_refusal(automation: AutomationDefinition, changed_paths: list[str]) -> str | None:
    """Why a push from a session *automation* created is refused, or None to review it as any push.

    With a credential limit, skills/config.json stays out of reach even where pushing is allowed: a slot bound there
    would add a declared credential.
    """
    if not automation.knowledge_push:
        return (
            "Denied: this automation may not push to the knowledge repo. The user decides that on the automation's "
            "page; keep the change local and say what it is in your answer."
        )
    if automation.credentials is not None and SKILLS_CONFIG_PATH in changed_paths:
        return (
            f"Denied: this automation's credentials are limited, so it may not change {SKILLS_CONFIG_PATH}, where "
            "skill slots are bound to vault paths. Push without that file, and leave the binding to the user."
        )
    return None
