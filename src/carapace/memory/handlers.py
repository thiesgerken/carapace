from __future__ import annotations

import os
from collections.abc import Awaitable, Callable, Set
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from loguru import logger
from pydantic import BaseModel

from .. import get_version
from ..knowledge import KnowledgeRepoResolver
from ..llm import ModelFactory, resolve_available_model_entry
from ..models.config import Config
from ..models.session import SessionState
from ..models.user import UserConfig
from .budget import estimate_cost
from .coverage import coverage_hash, month_coverage, week_coverage
from .digest_input import render_month_input, render_week_input
from .input import first_user_message_at, render_extraction_input
from .llm import (
    CallUsage,
    LlmCallError,
    capped_model_settings,
    ensure_fits_context,
    prompt_tokens,
    run_structured,
    system_tokens,
)
from .models import (
    CoverageEntry,
    DigestFact,
    DigestLevel,
    DigestRecord,
    DigestResult,
    DigestTheme,
    ExtractionRecord,
    ExtractionResult,
    Fact,
    FactSourceKind,
    MemoryTask,
    MirrorResult,
    ModelRole,
    PeriodDigest,
    PeriodDigestOutput,
    Provenance,
    SessionExtraction,
    SessionExtractionOutput,
    TaskEstimate,
    TaskKind,
    TaskOutcome,
    violated_provenance_rule,
)
from .periods import month_key_for_week, month_weeks, period_dates, week_key
from .prompts import MONTH_DIGEST, SESSION_EXTRACT, WEEK_DIGEST, PromptTemplate, system_prompt
from .render import MIRROR_ROOT, render_mirror


class TaskHandler(Protocol):
    """Executes one task kind. The worker dispatches through ``dict[TaskKind, TaskHandler]``."""

    # Read-only, so implementations may narrow the types (a class attribute ModelRole.memory_low).
    @property
    def kind(self) -> TaskKind: ...

    # None for tasks without an LLM call (mirror): they get no estimate and run with model None.
    @property
    def model_role(self) -> ModelRole | None: ...

    async def estimate(self, user: str, target: str, model: str) -> TaskEstimate:
        """Called before the task exists: the store only spawns estimated LLM tasks."""
        ...

    async def run(self, task: MemoryTask, model: str | None) -> TaskOutcome: ...


class TaskRunError(Exception):
    """A run that failed after the provider billed it: its usage still counts towards spend.

    Raise this (not a bare exception) once the LLM call has consumed tokens, e.g. when output
    validation retries are exhausted or a usage limit is hit mid-run.
    """

    def __init__(self, message: str, provenance: Provenance) -> None:
        super().__init__(message)
        self.provenance = provenance


# The caps are passed as `max_tokens`, and reasoning models (OpenAI, Codex, Anthropic with thinking,
# Haiku 5.5 even without a thinking setting) spend part of it on reasoning tokens, so each cap is well
# above the visible output. Estimates reserve the whole cap, so they are an upper bound far above
# typical spend.
# An extraction's abstract, lists and facts of a long session take a few thousand tokens.
SESSION_EXTRACT_OUTPUT_CAP = 16_000
# Synthesizing many sources takes far more reasoning than the visible digest.
# A week digest restates themes, highlights and deduplicated facts of one week's sessions.
WEEK_DIGEST_OUTPUT_CAP = 20_000
# A month digest merges up to five week digests.
MONTH_DIGEST_OUTPUT_CAP = 50_000


@dataclass(frozen=True, slots=True)
class _LlmCall:
    """What an LLM task sends, fixed before it is estimated or run."""

    template: PromptTemplate
    # The agent's shared prompt prefix ahead of the template's instructions, see ``system_prompt``.
    system: str
    user_prompt: str
    output_cap: int
    input_hash: str
    input_format_version: int


def _estimate(config: Config, call: _LlmCall, model: str) -> TaskEstimate:
    output_cap = capped_model_settings(config, model, call.output_cap)["max_tokens"]
    input_tokens = prompt_tokens(call.system, call.user_prompt, model)
    origin = resolve_available_model_entry(config, model).origin
    return TaskEstimate(
        model=model,
        origin=origin,
        input_tokens=input_tokens,
        output_tokens_cap=output_cap,
        equivalent_cost_usd=estimate_cost(
            origin, input_tokens, output_cap, cached_tokens=system_tokens(call.system, model)
        ),
    )


async def _run_llm[OutputT: BaseModel](
    task: MemoryTask,
    model: str,
    call: _LlmCall,
    output_type: type[OutputT],
    *,
    config: Config,
    model_factory: ModelFactory,
) -> tuple[OutputT, Provenance]:
    """Run the call; a billed failure raises ``TaskRunError`` carrying what it cost."""
    ensure_fits_context(config, model, prompt_tokens(call.system, call.user_prompt, model))
    entry = resolve_available_model_entry(config, model)

    def provenance(usage: CallUsage) -> Provenance:
        return Provenance(
            carapace_version=get_version(),
            model=model,
            origin=entry.origin,
            prompt_version=call.template.version(output_type),
            input_format_version=call.input_format_version,
            input_hash=call.input_hash,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            equivalent_cost_usd=usage.equivalent_cost_usd,
            duration_ms=usage.duration_ms,
            task_id=task.id,
            created_at=datetime.now(tz=UTC),
        )

    try:
        result = await run_structured(
            call.system,
            output_type,
            call.user_prompt,
            model=entry,
            user=task.user,
            model_factory=model_factory,
            model_settings=capped_model_settings(config, model, call.output_cap),
        )
    except LlmCallError as exc:
        raise TaskRunError(str(exc), provenance=provenance(exc.usage)) from exc
    return result.output, provenance(result.usage)


@dataclass(frozen=True, slots=True)
class _PreparedExtraction:
    call: _LlmCall
    week_key: str
    seqs: frozenset[int]
    user_seqs: frozenset[int]


class SessionExtractHandler:
    kind = TaskKind.session_extract
    model_role = ModelRole.memory_low

    def __init__(
        self,
        *,
        current_config: Callable[[], Config],
        load_state: Callable[[str], SessionState | None],
        load_events: Callable[[str], list[dict[str, Any]]],
        user_config_for: Callable[[str], UserConfig],
        prompt_prefix_for: Callable[[str], str],
        model_factory: ModelFactory,
    ) -> None:
        self._current_config = current_config
        self._load_state = load_state
        self._load_events = load_events
        self._user_config_for = user_config_for
        self._prompt_prefix_for = prompt_prefix_for
        self._model_factory = model_factory

    async def estimate(self, user: str, target: str, model: str) -> TaskEstimate:
        return _estimate(self._current_config(), self._prepare(user, target).call, model)

    async def run(self, task: MemoryTask, model: str | None) -> TaskOutcome:
        if model is None:
            raise ValueError("session extraction needs a model")
        prepared = self._prepare(task.user, task.target)
        output, provenance = await _run_llm(
            task,
            model,
            prepared.call,
            SessionExtractionOutput,
            config=self._current_config(),
            model_factory=self._model_factory,
        )
        extraction = _traceable_extraction(task, output, prepared.seqs, prepared.user_seqs)
        result = ExtractionResult(
            session_id=task.target,
            week_key=prepared.week_key,
            month_key=month_key_for_week(prepared.week_key),
            extraction=extraction,
        )
        return TaskOutcome(provenance=provenance, result=result)

    def _prepare(self, user: str, session_id: str) -> _PreparedExtraction:
        state = self._load_state(session_id)
        if state is None:
            raise ValueError(f"session {session_id} no longer exists")
        events = self._load_events(session_id)
        started_at = first_user_message_at(events, state.created_at)
        if started_at is None:
            raise ValueError(f"session {session_id} has no user message to extract")
        tz = ZoneInfo(self._user_config_for(user).timezone)
        rendered = render_extraction_input(events)
        session_date = started_at.astimezone(tz).date().isoformat()
        return _PreparedExtraction(
            call=_LlmCall(
                template=SESSION_EXTRACT,
                system=system_prompt(SESSION_EXTRACT, self._prompt_prefix_for(user)),
                user_prompt=SESSION_EXTRACT.user_prompt(rendered.text, session_date=session_date),
                output_cap=SESSION_EXTRACT_OUTPUT_CAP,
                input_hash=rendered.input_hash,
                input_format_version=rendered.input_format_version,
            ),
            week_key=week_key(started_at, tz),
            seqs=rendered.seqs,
            user_seqs=rendered.user_seqs,
        )


@dataclass(frozen=True, slots=True)
class _PreparedDigest:
    call: _LlmCall
    coverage: list[CoverageEntry]


class DigestHandler:
    """Week or month digest, one instance per level.

    A week reads its sessions' current extractions, a month the current digests of its weeks
    (those whose Thursday falls into it). Partial coverage is fine: the digest records what it
    consumed and goes stale when more arrives.
    """

    model_role = ModelRole.memory_high

    def __init__(
        self,
        *,
        level: DigestLevel,
        current_config: Callable[[], Config],
        current_extractions: Callable[[str, str], list[ExtractionRecord]],
        current_digests: Callable[[str, DigestLevel, list[str]], list[DigestRecord]],
        prompt_prefix_for: Callable[[str], str],
        model_factory: ModelFactory,
    ) -> None:
        self.level = level
        self.kind = TaskKind.week_digest if level is DigestLevel.week else TaskKind.month_digest
        self._current_config = current_config
        self._current_extractions = current_extractions
        self._current_digests = current_digests
        self._prompt_prefix_for = prompt_prefix_for
        self._model_factory = model_factory

    async def estimate(self, user: str, target: str, model: str) -> TaskEstimate:
        return _estimate(self._current_config(), self._prepare(user, target).call, model)

    async def run(self, task: MemoryTask, model: str | None) -> TaskOutcome:
        if model is None:
            raise ValueError(f"{self.level} digests need a model")
        prepared = self._prepare(task.user, task.target)
        output, provenance = await _run_llm(
            task,
            model,
            prepared.call,
            PeriodDigestOutput,
            config=self._current_config(),
            model_factory=self._model_factory,
        )
        digest = _traceable_digest(task, output, {entry.source_id for entry in prepared.coverage})
        result = DigestResult(
            level=self.level,
            period_key=task.target,
            coverage=prepared.coverage,
            coverage_hash=coverage_hash(prepared.coverage),
            digest=digest,
        )
        return TaskOutcome(provenance=provenance, result=result)

    def _prepare(self, user: str, period_key: str) -> _PreparedDigest:
        match self.level:
            case DigestLevel.week:
                extractions = self._current_extractions(user, period_key)
                rendered, coverage = render_week_input(extractions), week_coverage(extractions)
                first_day, last_day = period_dates(self.level, period_key)
                template, output_cap = WEEK_DIGEST, WEEK_DIGEST_OUTPUT_CAP
                user_prompt = WEEK_DIGEST.user_prompt(
                    rendered.text,
                    period_key=period_key,
                    first_day=first_day.isoformat(),
                    last_day=last_day.isoformat(),
                )
            case DigestLevel.month:
                weeks = self._current_digests(user, DigestLevel.week, month_weeks(period_key))
                rendered, coverage = render_month_input(weeks), month_coverage(weeks)
                template, output_cap = MONTH_DIGEST, MONTH_DIGEST_OUTPUT_CAP
                user_prompt = MONTH_DIGEST.user_prompt(rendered.text, period_key=period_key)
        if not coverage:
            raise ValueError(f"{self.level} {period_key} has no current sources to digest")
        return _PreparedDigest(
            call=_LlmCall(
                template=template,
                system=system_prompt(template, self._prompt_prefix_for(user)),
                user_prompt=user_prompt,
                output_cap=output_cap,
                input_hash=rendered.input_hash,
                input_format_version=rendered.input_format_version,
            ),
            coverage=coverage,
        )


def _traceable_extraction(
    task: MemoryTask, output: SessionExtractionOutput, seqs: Set[int], user_seqs: Set[int]
) -> SessionExtraction:
    """Keep the facts that can be traced and may be stored.

    Invented seqs are removed. A fact is dropped when no valid seq remains, when it breaks a
    provenance rule (facts about the user or their people must be ``user_said``), or when it
    claims ``user_said`` without citing a user message: tool output must not pass as the user's word.
    """
    facts: list[Fact] = []
    dropped_refs = 0
    for fact in output.facts:
        valid = [seq for seq in fact.source_seqs if seq in seqs]
        dropped_refs += len(fact.source_seqs) - len(valid)
        cites_user = any(seq in user_seqs for seq in valid)
        if (
            valid
            and violated_provenance_rule(fact) is None
            and (fact.source_kind is not FactSourceKind.user_said or cites_user)
        ):
            facts.append(Fact(**fact.model_dump(exclude={"source_seqs"}), source_seqs=valid))
    _warn_dropped(task, dropped_refs, len(output.facts) - len(facts))
    return SessionExtraction(**output.model_dump(exclude={"facts"}), facts=facts)


def _traceable_digest(task: MemoryTask, output: PeriodDigestOutput, source_ids: Set[str]) -> PeriodDigest:
    """Drop refs outside the digest's coverage. Themes keep their text without them; a learned
    entry left without any ref, or breaking a provenance rule, is dropped."""
    dropped_refs = 0
    themes: list[DigestTheme] = []
    for theme in output.on_my_mind:
        valid = [ref for ref in theme.refs if ref in source_ids]
        dropped_refs += len(theme.refs) - len(valid)
        themes.append(theme.model_copy(update={"refs": valid}))
    learned: list[DigestFact] = []
    for fact in output.learned:
        valid = [ref for ref in fact.refs if ref in source_ids]
        dropped_refs += len(fact.refs) - len(valid)
        if valid and violated_provenance_rule(fact) is None:
            learned.append(DigestFact(**fact.model_dump(exclude={"refs"}), refs=valid))
    _warn_dropped(task, dropped_refs, len(output.learned) - len(learned))
    return PeriodDigest(**output.model_dump(exclude={"on_my_mind", "learned"}), on_my_mind=themes, learned=learned)


def _warn_dropped(task: MemoryTask, refs: int, entries: int) -> None:
    if refs or entries:
        logger.warning(
            f"memory task {task.id} ({task.kind} {task.target}): dropped {refs} unknown source refs "
            f"and {entries} untraceable entries from the model output"
        )


class MirrorHandler:
    """Writes the user's current memory records into ``memory/`` of their knowledge repo.

    One commit per run however many records changed; the worker debounces runs, so a backfill of
    many extractions ends up in few commits.
    """

    kind = TaskKind.mirror
    model_role = None

    def __init__(
        self,
        *,
        current_extractions: Callable[[str], list[ExtractionRecord]],
        current_digests: Callable[[str, DigestLevel], list[DigestRecord]],
        knowledge_repo_for_user: KnowledgeRepoResolver,
        push_if_configured: Callable[[str], Awaitable[None]],
    ) -> None:
        self._current_extractions = current_extractions
        self._current_digests = current_digests
        self._knowledge_repo_for_user = knowledge_repo_for_user
        self._push_if_configured = push_if_configured

    async def estimate(self, user: str, target: str, model: str) -> TaskEstimate:
        raise ValueError("mirror tasks are free and never estimated")

    async def run(self, task: MemoryTask, model: str | None) -> TaskOutcome:
        if model is not None:
            raise ValueError("mirror tasks run without a model")
        digests = [
            *self._current_digests(task.user, DigestLevel.week),
            *self._current_digests(task.user, DigestLevel.month),
        ]
        files = render_mirror(self._current_extractions(task.user), digests)

        handle = self._knowledge_repo_for_user(task.user)
        if not (handle.knowledge_dir / ".git").exists():
            await handle.git_store.ensure_repo()

        def sync_mirror() -> list[str]:
            _sync_mirror(handle.knowledge_dir, files)
            return [MIRROR_ROOT]

        # Always commit, not only after a disk change: a run that wrote files but never committed
        # (crash, failed commit) must be caught up by the next one. `git add memory` stages
        # removals too, so new, changed and deleted files form one commit.
        commit = await handle.git_store.commit_returning_sha(
            sync_mirror, f"🧠 memory: update mirror ({len(files) - 1} records)"
        )
        if commit is not None:
            await self._push_if_configured(task.user)
        return TaskOutcome(provenance=None, result=MirrorResult(commit=commit))


def _sync_mirror(knowledge_dir: Path, files: dict[str, str]) -> None:
    """Make ``memory/`` contain exactly *files*.

    The agent can push anything into the knowledge repo, symlinks included. Every symlink under
    ``memory/`` is removed before writing, so a write can never be redirected outside the mirror.
    """
    mirror_dir = knowledge_dir / MIRROR_ROOT
    if mirror_dir.is_symlink():
        mirror_dir.unlink()
    existing: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(mirror_dir):
        directory = Path(dirpath)
        for name in [*dirnames, *filenames]:
            path = directory / name
            if path.is_symlink():
                path.unlink()
            elif name in filenames:
                existing.add(path.relative_to(knowledge_dir).as_posix())
        dirnames[:] = [name for name in dirnames if (directory / name).is_dir()]

    for stale in existing - files.keys():
        (knowledge_dir / stale).unlink()
    for relative, content in files.items():
        target = knowledge_dir / relative
        if relative in existing and target.read_text(encoding="utf-8") == content:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    for dirpath, _, _ in sorted(os.walk(mirror_dir), key=lambda entry: len(entry[0]), reverse=True):
        if dirpath != str(mirror_dir) and not any(Path(dirpath).iterdir()):
            Path(dirpath).rmdir()
