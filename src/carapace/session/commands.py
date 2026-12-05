"""Slash-command handling for SessionEngine."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Protocol

from loguru import logger

from ..models.compaction import CompactionReport, UncompactionReport
from ..models.config import Config
from ..models.skills import SkillInfo
from ..sandbox.manager import SandboxManager
from ..usage import BudgetMetric, SessionUsageDetails
from ..ws_models import SLASH_COMMANDS
from .compaction_engine import CompactionError
from .errors import SessionConflictError
from .manager import SessionManager
from .types import ActiveSession
from .usage_budget import parse_budget_limit


class SessionCommandHost(Protocol):
    _active: dict[str, ActiveSession]
    _config: Config
    _sandbox_mgr: SandboxManager
    _session_mgr: SessionManager

    async def set_title(self, session_id: str, title: str) -> None: ...
    async def generate_session_title(self, session_id: str) -> str: ...
    def _handle_models_command(self, active: ActiveSession) -> dict[str, Any]: ...
    async def _handle_model_selector_command(
        self, active: ActiveSession, arg: str, *, slash_line: str
    ) -> dict[str, Any]: ...
    async def compact(self, session_id: str, *, focus: str | None = None) -> CompactionReport: ...
    async def uncompact(self, session_id: str) -> UncompactionReport: ...
    def _skill_catalog_for_session(self, session_id: str) -> list[SkillInfo]: ...
    def _skill_icons_for_session(self, session_id: str) -> dict[str, str]: ...
    async def _ensure_skill_catalog(self, active: ActiveSession) -> None: ...
    def usage_details(self, active: ActiveSession) -> SessionUsageDetails: ...
    def _budget_command_payload(self, active: ActiveSession, *, message: str | None = None) -> dict[str, Any]: ...
    async def update_session_budget(
        self, session_id: str, limits: Mapping[BudgetMetric, int | Decimal | None]
    ) -> list[str]: ...


class SessionCommandMixin:
    _active: dict[str, ActiveSession]
    _config: Config
    _sandbox_mgr: SandboxManager
    _session_mgr: SessionManager

    if TYPE_CHECKING:

        async def set_title(self, session_id: str, title: str) -> None: ...
        async def generate_session_title(self, session_id: str) -> str: ...
        def _handle_models_command(self, active: ActiveSession) -> dict[str, Any]: ...
        async def _handle_model_selector_command(
            self, active: ActiveSession, arg: str, *, slash_line: str
        ) -> dict[str, Any]: ...
        async def compact(self, session_id: str, *, focus: str | None = None) -> CompactionReport: ...
        async def uncompact(self, session_id: str) -> UncompactionReport: ...
        def _skill_catalog_for_session(self, session_id: str) -> list[SkillInfo]: ...
        def _skill_icons_for_session(self, session_id: str) -> dict[str, str]: ...
        async def _ensure_skill_catalog(self, active: ActiveSession) -> None: ...
        def usage_details(self, active: ActiveSession) -> SessionUsageDetails: ...
        def _budget_command_payload(self, active: ActiveSession, *, message: str | None = None) -> dict[str, Any]: ...
        async def update_session_budget(
            self, session_id: str, limits: Mapping[BudgetMetric, int | Decimal | None]
        ) -> list[str]: ...

    async def handle_slash_command(self, session_id: str, command: str) -> dict[str, Any] | None:
        """Process a slash command, return structured data or ``None``."""
        active = self._active.get(session_id)
        if not active:
            return None

        parts = command.strip().split(maxsplit=1)
        cmd = parts[0].lower()

        if cmd == "/help":
            return {"command": "help", "data": {"commands": SLASH_COMMANDS}}

        if cmd == "/session":
            return {
                "command": "session",
                "data": {
                    "session_id": session_id,
                    "origin": active.state.origin,
                    "allowed_domains": self._sandbox_mgr.get_domain_info(session_id),
                },
            }

        if cmd == "/skills":
            await self._ensure_skill_catalog(active)
            icons = self._skill_icons_for_session(session_id)
            skills = [
                {"name": skill.name, "description": skill.description.strip(), "icon": icons.get(skill.name)}
                for skill in self._skill_catalog_for_session(session_id)
            ]
            return {"command": "skills", "data": skills}

        if cmd == "/retitle":
            arg = parts[1].strip() if len(parts) > 1 else ""
            if arg:
                await self.set_title(session_id, arg)
                return {"command": "retitle", "data": {"message": f"Title set to: {arg}"}}
            new_title = await self.generate_session_title(session_id)
            if not new_title:
                return {
                    "command": "retitle",
                    "data": {"message": "Could not generate a title (no eligible messages yet, or generation failed)."},
                }
            return {"command": "retitle", "data": {"message": f"Title: {new_title}"}}

        if cmd == "/models":
            return self._handle_models_command(active)

        if cmd == "/model":
            return await self._handle_model_selector_command(
                active,
                parts[1].strip() if len(parts) > 1 else "",
                slash_line=command.strip(),
            )

        if cmd == "/usage":
            return {"command": "usage", "data": self.usage_details(active).model_dump(mode="json")}

        if cmd == "/budget":
            return await self._handle_budget_command(active, parts)

        if cmd == "/compact":
            return await self._handle_compact_command(session_id, parts[1].strip() if len(parts) > 1 else "")

        if cmd == "/uncompact":
            return await self._handle_uncompact_command(session_id)

        if cmd == "/reload":
            return await self._handle_reload_command(session_id)

        return None

    async def _handle_compact_command(self, session_id: str, focus: str) -> dict[str, Any]:
        try:
            report = await self.compact(session_id, focus=focus or None)
        except SessionConflictError as exc:
            return {"command": "compact", "data": {"error": str(exc)}}
        except CompactionError as exc:
            logger.opt(exception=exc).error(f"/compact failed in session {session_id}")
            return {"command": "compact", "data": {"error": str(exc)}}
        return {"command": "compact", "data": report.model_dump(mode="json")}

    async def _handle_uncompact_command(self, session_id: str) -> dict[str, Any]:
        try:
            report = await self.uncompact(session_id)
        except SessionConflictError as exc:
            return {"command": "uncompact", "data": {"restored": False, "message": str(exc)}}
        return {"command": "uncompact", "data": report.model_dump(mode="json")}

    async def _handle_budget_command(self, active: ActiveSession, parts: list[str]) -> dict[str, Any]:
        if len(parts) == 1:
            return {"command": "budget", "data": self._budget_command_payload(active)}

        args = parts[1].strip().split(maxsplit=1)
        metric_aliases: dict[str, BudgetMetric] = {
            "input": "input",
            "output": "output",
            "cost": "cost",
            "equivalent_cost": "equivalent_cost",
            "equivalent-cost": "equivalent_cost",
            "tools": "tool_calls",
            "tool": "tool_calls",
            "tool_calls": "tool_calls",
            "tool-calls": "tool_calls",
            "autonomy": "autonomy",
        }
        metric = metric_aliases.get(args[0].lower()) if len(args) == 2 else None
        if len(args) != 2 or metric is None:
            return {
                "command": "budget",
                "data": {
                    **self._budget_command_payload(active),
                    "error": "Usage: /budget, /budget input N, /budget output N, /budget cost N, "
                    "/budget equivalent_cost N, /budget tools N, or /budget autonomy N",
                },
            }

        try:
            value = parse_budget_limit(metric, args[1].strip())
        except ValueError as exc:
            return {
                "command": "budget",
                "data": {**self._budget_command_payload(active), "error": str(exc)},
            }
        [message] = await self.update_session_budget(active.state.session_id, {metric: value})
        return {
            "command": "budget",
            "data": self._budget_command_payload(active, message=message),
        }

    async def _handle_reload_command(self, session_id: str) -> dict[str, Any]:
        """Handle the ``/reload`` slash command — reset the sandbox completely."""
        try:
            await self._sandbox_mgr.reset_session(session_id)
            return {
                "command": "reload",
                "data": {
                    "message": "Sandbox reset. A fresh workspace will be created from Git on the next command.",
                },
            }
        except Exception as exc:
            return {"command": "reload", "data": {"message": f"Reload failed: {exc}"}}
