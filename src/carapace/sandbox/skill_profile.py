"""Keeps each sandbox's skill profile at the builds of its session's activated skills, in the background.

The sync is an ordinary process in the sandbox, so the leftover-process killer before every exec kills it
like any other (no exemption a root agent could borrow). The killer reports the profile's marker, and the
sync starts again right after it: a killed `nix-env` keeps every path it substituted, so each run continues
where the last one stopped, and the profile only ever switches as a whole.

The sync a sandbox start begins is the exception: the first exec after it waits for it instead of killing it,
since a sandbox that just started or resumed has no skill commands, or old ones, until it is done. A session
that activated nothing has nothing to sync, so a fresh sandbox of it starts no `nix-env` at all.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from loguru import logger

from ..builder.profile import SKILLS_PROFILE, SKILLS_PROFILE_MARKER, ProfilePlan, sync_script
from ..span_names import SKILL_PROFILE_SYNC_SPAN
from ..spans import span
from .runtime import ContainerGoneError, ContainerRuntime, ExecResult
from .session_lifecycle import SessionContainer

# The running sync's shell, so the killer can leave it out of the count it reports to the agent.
SYNC_PID_FILE = f"{SKILLS_PROFILE}.sync-pid"
# A cold sync of a large skill set takes minutes; one that runs longer is stuck.
_SYNC_TIMEOUT_SECONDS = 1800
# How long the first exec after a start waits for the start's sync. A measured sync takes about 32 s; the
# margin covers a cold cache. A sync that takes longer must not hold the session's exec lock.
START_SYNC_WAIT_SECONDS = 300
# bash reports a SIGKILLed child as 128 + 9: the killer before an exec ended this sync.
_KILLED = 137

_HINT = (
    "[carapace] Skill commands are still being installed in this sandbox. "
    "If a skill command was not found, try again in a moment."
)
_NOT_ACTIVATED = (
    "[carapace] Only the commands of skills read_skill activated in this session are on PATH. "
    "If this is a skill command, call read_skill first."
)
_NOT_INSTALLED_YET = (
    "[carapace] Skill commands are not on PATH yet: the skill profile of this sandbox is still being installed."
)

type ProfilePlanCallback = Callable[[str], Awaitable[ProfilePlan]]


class SkillProfileSync:
    def __init__(self, runtime: ContainerRuntime) -> None:
        self._runtime = runtime
        self._plan_for_session: ProfilePlanCallback | None = None
        self._tasks: dict[str, asyncio.Task[str | None]] = {}
        # The sync each sandbox start began, until the next exec has waited for it.
        self._after_start: dict[str, asyncio.Task[str | None]] = {}
        # Sessions whose `nix-env` runs right now: what the "still being installed" hint means.
        self._installing: set[str] = set()
        # What the profile holds after each session's last sync task finished well, until the next one starts.
        self._reached: dict[str, str] = {}
        # Sessions whose sandbox held a profile with paths when its last sync ended, and no sync since started over.
        self._installed: set[str] = set()

    def set_plan_callback(self, plan_for_session: ProfilePlanCallback) -> None:
        self._plan_for_session = plan_for_session

    def start(self, sc: SessionContainer, *, marker: str | None) -> None:
        """Bring the profile to the session's plan in the background, unless *marker* says it is there.

        *marker* is what the sandbox last finished syncing to; None for a sandbox that just started, which
        always syncs (`nix-env` is a no-op when nothing changed) unless its plan is empty.
        """
        self.stop(sc.session_id)
        if marker is None:
            self._installed.discard(sc.session_id)
        task = asyncio.create_task(self._sync(sc, marker))
        task.add_done_callback(lambda done: _log_crash(done, sc.session_id))
        self._tasks[sc.session_id] = task
        if marker is None:
            self._after_start[sc.session_id] = task

    async def wait_after_start(self, session_id: str) -> bool:
        """Wait for the sync the last sandbox start began, once; False when it outlasted the wait.

        Every later exec goes straight on. After a timeout, the exec's killer ends the sync like any other
        and it starts again behind the exec.
        """
        if (task := self._after_start.get(session_id)) is None:
            return True
        done, _ = await asyncio.wait({task}, timeout=START_SYNC_WAIT_SECONDS)
        # Only now: an exec cancelled while it waits leaves the wait to the next one. A start in between
        # (one outside the exec lock) put its own sync there, which the next exec waits for.
        if self._after_start.get(session_id) is task:
            del self._after_start[session_id]
        if not done:
            logger.warning(
                f"Skill profile sync of session {session_id} still runs after {START_SYNC_WAIT_SECONDS}s; "
                "the exec goes on without it"
            )
        return bool(done)

    async def sync(self, sc: SessionContainer) -> str | None:
        """Bring the profile to the session's plan and wait for it: why it failed, or None.

        The caller holds the session's exec lock, so no killer ends this sync halfway.
        """
        running = self._tasks.get(sc.session_id)
        # A sync still in flight says where it left the profile once it ends, which saves an exec to read the
        # marker: nothing else touches the profile in between under the exec lock the caller holds. One that ended
        # earlier says nothing, since the container may have restarted in place since.
        in_flight = running is not None and not running.done()
        if running is not None:
            # Its plan may predate a build that just finished: let it end, then compare again.
            await asyncio.wait({running})
        reached = self._reached.get(sc.session_id) if in_flight else None
        self.start(sc, marker=reached if reached is not None else await self._read_marker(sc))
        task = self._tasks[sc.session_id]
        await asyncio.wait({task})
        if task.cancelled():
            return "The skill profile sync was cancelled."
        return task.result()

    def lost_profile(self, session_id: str, marker: str) -> bool:
        """Whether the sandbox lost the profile it last held: its marker reads *marker*, empty.

        Only a container layer that is new has no marker after a sync installed paths: a pod Kubernetes replaced
        behind carapace's back (#550). Judged from memory, so the exec pays nothing for it (the plan itself would
        read the knowledge repo); a sync that starts over forgets it until it succeeds, so a failing reinstall
        is not waited for on every exec.
        """
        return not marker and session_id in self._installed

    def _note_installed(self, session_id: str, plan: ProfilePlan) -> None:
        if plan.store_paths:
            self._installed.add(session_id)
        else:
            self._installed.discard(session_id)

    def stop(self, session_id: str) -> None:
        """Drop the session's sync task, so a sync still computing its plan cannot start `nix-env` later.

        The killer ends a `nix-env` that already runs; this keeps a pending one from starting after it.
        """
        self._reached.pop(session_id, None)
        if (task := self._tasks.pop(session_id, None)) is not None:
            task.cancel()

    def is_syncing(self, session_id: str) -> bool:
        return session_id in self._installing

    def with_hint(self, session_id: str, result: ExecResult) -> ExecResult:
        """Point a "command not found" at a running sync, or else at read_skill."""
        if result.exit_code != 127 and "command not found" not in result.output:
            return result
        hint = _HINT if self.is_syncing(session_id) else _NOT_ACTIVATED
        return result.model_copy(update={"notes": [*result.notes, hint]})

    @staticmethod
    def with_not_installed_note(result: ExecResult) -> ExecResult:
        """Tell the agent the exec ran before the start's sync was done, so a missing command is not a mystery."""
        return result.model_copy(update={"notes": [*result.notes, _NOT_INSTALLED_YET]})

    async def _read_marker(self, sc: SessionContainer) -> str:
        """What the sandbox last finished syncing to; empty when it never synced."""
        result = await self._runtime.exec(sc.container_id, ["/bin/sh", "-c", KILLER_MARKER], timeout=30)
        return result.stdout.strip()

    async def _sync(self, sc: SessionContainer, marker: str | None) -> str | None:
        """Why the sync failed, or None when the profile holds the plan."""
        session_id = sc.session_id
        if self._plan_for_session is None:
            return None
        plan = await self._plan_for_session(session_id)
        if marker is None and not plan.store_paths:
            # Every start passes None. A resumed sandbox may hold an older profile that has to go; only one that
            # never synced (no marker file) is empty already and needs no `nix-env`.
            try:
                marker = await self._read_marker(sc)
            except ContainerGoneError:
                return "The sandbox went away during the skill profile sync."
        if plan.digest == marker or (not plan.store_paths and not marker):
            self._reached[session_id] = marker or ""
            self._note_installed(session_id, plan)
            return None
        script = f"echo $$ > {SYNC_PID_FILE}\n{sync_script(plan)}rm -f {SYNC_PID_FILE}\n"
        try:
            # Started from an exec or a sandbox start, so the span lands in that turn's timeline.
            with span("skill", SKILL_PROFILE_SYNC_SPAN, paths=len(plan.store_paths)):
                self._installing.add(session_id)
                try:
                    # The session env carries NIX_CONFIG (the builder cache as substituter) and the proxy.
                    # A sandbox claimed from the warm pool has neither in its pod spec, only here.
                    result = await self._runtime.exec(
                        sc.container_id,
                        ["/bin/bash", "-c", script],
                        timeout=_SYNC_TIMEOUT_SECONDS,
                        env=sc.session_env or None,
                    )
                finally:
                    self._installing.discard(session_id)
        except ContainerGoneError:
            logger.debug(f"Sandbox of session {session_id} went away during its skill profile sync")
            return "The sandbox went away during the skill profile sync."
        if result.exit_code == _KILLED:
            logger.debug(f"Skill profile sync of session {session_id} was interrupted by an exec; it restarts")
            return "The skill profile sync was interrupted by an exec."
        if result.exit_code != 0:
            # The marker stays stale, so the next exec tries again.
            logger.warning(f"Skill profile sync of session {session_id} failed: {result.output[-2000:]}")
            return f"The skill profile sync failed: {result.output[-2000:]}"
        self._reached[session_id] = plan.digest
        self._note_installed(session_id, plan)
        return None


def _log_crash(task: asyncio.Task[str | None], session_id: str) -> None:
    if not task.cancelled() and (exc := task.exception()) is not None:
        logger.opt(exception=exc).error(f"Skill profile sync of session {session_id} crashed")


# Leftover-process killer additions: skip the sync when counting, then report the marker.
KILLER_SYNC_PID = f"sync=$(cat {SYNC_PID_FILE} 2>/dev/null || true)"
KILLER_MARKER = f"cat {SKILLS_PROFILE_MARKER} 2>/dev/null || true"
