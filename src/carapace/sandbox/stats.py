"""CPU and RAM history of running sandboxes, read from the cgroup v2 files inside each container.

The same files exist under Docker and Kubernetes, so one exec serves both runtimes. The values come
from inside the untrusted sandbox and are only displayed, never acted on.

The history lives in memory and is lost on restart: 10 s samples for the last hour, and one-minute
buckets for the last day, where CPU is averaged and RAM keeps its peak so short spikes survive.
"""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal

from loguru import logger
from pydantic import BaseModel, Field

from .runtime import ContainerGoneError, ContainerRuntime
from .session_lifecycle import SessionContainer

SAMPLE_INTERVAL = timedelta(seconds=10)
FINE_SAMPLES = 360  # one hour of 10 s samples
COARSE_BUCKET = timedelta(minutes=1)
COARSE_BUCKETS = 1440  # one day of one-minute buckets
RETENTION = timedelta(hours=24)
_READ_TIMEOUT_SECONDS = 5

# `grep -H .` prefixes every line with its file name, so the files' varying line counts parse unambiguously.
# `nproc` stands in for the core count when cpu.max sets no quota.
STATS_COMMAND = (
    "cd /sys/fs/cgroup && grep -H . cpu.stat memory.current memory.stat memory.max cpu.max && echo nproc:$(nproc)"
)

StatsWindow = Literal["10m", "1h", "24h"]
_WINDOW_SPANS: dict[StatsWindow, timedelta] = {
    "10m": timedelta(minutes=10),
    "1h": timedelta(hours=1),
    "24h": timedelta(hours=24),
}


class SandboxStatsError(Exception):
    """A sandbox's cgroup files could not be read, or did not look like cgroup v2."""


class CgroupReading(BaseModel):
    """One read of a sandbox's cgroup counters and limits."""

    usage_usec: int = Field(ge=0)
    # The working set, as `docker stats` and `kubectl top` show it: page cache the kernel can drop
    # right away (`inactive_file`) left out, so a large clone or read doesn't look like memory pressure.
    memory_bytes: int = Field(ge=0)
    memory_limit_bytes: int | None = Field(gt=0)
    cpu_cores: float = Field(gt=0)

    @classmethod
    def parse(cls, output: str) -> CgroupReading:
        """Parse the output of ``STATS_COMMAND``; raises ``SandboxStatsError`` on anything unexpected."""
        lines: dict[str, list[str]] = {}
        try:
            for line in output.splitlines():
                name, value = line.split(":", 1)
                lines.setdefault(name, []).append(value.strip())
            cpu_stat = dict(_key_value(line) for line in lines["cpu.stat"])
            memory_stat = dict(_key_value(line) for line in lines["memory.stat"])
            (memory_current,) = lines["memory.current"]
            (memory_max,) = lines["memory.max"]
            (cpu_max,) = lines["cpu.max"]
            (nproc,) = lines["nproc"]
            quota, period = cpu_max.split()
            return cls(
                usage_usec=int(cpu_stat["usage_usec"]),
                memory_bytes=max(0, int(memory_current) - int(memory_stat["inactive_file"])),
                memory_limit_bytes=None if memory_max == "max" else int(memory_max),
                cpu_cores=int(nproc) if quota == "max" else int(quota) / int(period),
            )
        # pydantic's ValidationError is a ValueError; a zero period can only come from faked output.
        except (KeyError, ValueError, ZeroDivisionError) as exc:
            raise SandboxStatsError(f"Unexpected cgroup output: {output!r}") from exc


def _key_value(line: str) -> tuple[str, str]:
    key, value = line.split()
    return key, value


class StatsSample(BaseModel):
    t: datetime
    # Share of the sandbox's CPU allowance (``cpu_cores``) in use, so 100 means all of it.
    cpu_percent: float
    memory_bytes: int


class SandboxStats(BaseModel):
    """A session's sandbox history over one window, with the limits and values of its newest sample."""

    cpu_cores: float | None = None
    memory_limit_bytes: int | None = None
    # The newest 10 s sample, whatever the window: the day view's last point is a minute aggregate.
    latest: StatsSample | None = None
    samples: list[StatsSample] = []


@dataclass
class _Counter:
    """The previous CPU counter of a sandbox; a CPU percentage needs two reads of the same container."""

    container_id: str
    usage_usec: int
    t: datetime


def _bucket_start(t: datetime) -> datetime:
    return t.replace(second=0, microsecond=0)


def _bucket_sample(samples: list[StatsSample]) -> StatsSample:
    return StatsSample(
        t=_bucket_start(samples[0].t),
        cpu_percent=sum(s.cpu_percent for s in samples) / len(samples),
        memory_bytes=max(s.memory_bytes for s in samples),
    )


@dataclass
class _SessionHistory:
    cpu_cores: float
    memory_limit_bytes: int | None
    fine: deque[StatsSample] = field(default_factory=lambda: deque(maxlen=FINE_SAMPLES))
    coarse: deque[StatsSample] = field(default_factory=lambda: deque(maxlen=COARSE_BUCKETS))
    open_bucket: list[StatsSample] = field(default_factory=list)

    def add(self, sample: StatsSample) -> None:
        if self.open_bucket and _bucket_start(self.open_bucket[0].t) != _bucket_start(sample.t):
            self.coarse.append(_bucket_sample(self.open_bucket))
            self.open_bucket = []
        self.open_bucket.append(sample)
        self.fine.append(sample)

    def samples_since(self, start: datetime, window: StatsWindow) -> list[StatsSample]:
        if window == "24h":
            # The open minute counts too, so the day view reaches the present.
            samples = [*self.coarse, *([_bucket_sample(self.open_bucket)] if self.open_bucket else [])]
        else:
            samples = list(self.fine)
        return [s for s in samples if s.t >= start]


class SandboxStatsHistory:
    """The in-memory sample history per session, kept for a day after the session's newest sample."""

    def __init__(self) -> None:
        self._counters: dict[str, _Counter] = {}
        self._histories: dict[str, _SessionHistory] = {}

    def record(self, session_id: str, container_id: str, reading: CgroupReading, t: datetime) -> None:
        """Add a sample from *reading*. The first read of a container only sets the CPU counter."""
        previous = self._counters.get(session_id)
        self._counters[session_id] = _Counter(container_id=container_id, usage_usec=reading.usage_usec, t=t)
        if previous is None or previous.container_id != container_id:
            return
        elapsed_usec = (t - previous.t).total_seconds() * 1_000_000
        used_usec = reading.usage_usec - previous.usage_usec
        # A restarted container resets its counter; the next read measures from the new value.
        if elapsed_usec <= 0 or used_usec < 0:
            return

        history = self._histories.get(session_id)
        if history is None:
            history = self._histories[session_id] = _SessionHistory(reading.cpu_cores, reading.memory_limit_bytes)
        history.cpu_cores = reading.cpu_cores
        history.memory_limit_bytes = reading.memory_limit_bytes
        history.add(
            StatsSample(
                t=t,
                cpu_percent=used_usec / elapsed_usec / reading.cpu_cores * 100,
                memory_bytes=reading.memory_bytes,
            )
        )

    def window(self, session_id: str, window: StatsWindow, now: datetime) -> SandboxStats:
        history = self._histories.get(session_id)
        if history is None:
            return SandboxStats()
        return SandboxStats(
            cpu_cores=history.cpu_cores,
            memory_limit_bytes=history.memory_limit_bytes,
            latest=history.fine[-1],
            samples=history.samples_since(now - _WINDOW_SPANS[window], window),
        )

    def prune(self, sampled: set[str], now: datetime) -> None:
        """Drop the counters of sandboxes that were not sampled, and histories older than ``RETENTION``.

        A sandbox that comes back after a scale-down starts over with a fresh counter, so its
        downtime never reads as a CPU delta.
        """
        for session_id in self._counters.keys() - sampled:
            del self._counters[session_id]
        for session_id, history in list(self._histories.items()):
            if now - history.fine[-1].t > RETENTION:
                del self._histories[session_id]

    def forget(self, session_id: str) -> None:
        self._counters.pop(session_id, None)
        self._histories.pop(session_id, None)


class SandboxStatsSampler:
    """Reads the cgroup counters of running sandboxes into a ``SandboxStatsHistory``.

    It execs on the runtime directly, not through the agent's exec path: sampling must neither
    count as sandbox activity (the idle timer) nor show up in the action log.
    """

    def __init__(self, runtime: ContainerRuntime) -> None:
        self._runtime = runtime
        self.history = SandboxStatsHistory()

    async def sample(self, containers: list[SessionContainer]) -> None:
        """Sample every container; one that fails is logged and skipped, the others still count."""
        try:
            await asyncio.gather(*(self._sample_one(sc) for sc in containers))
        finally:
            # Also when an unexpected error escapes, so one broken sandbox can't stop eviction for all.
            self.history.prune({sc.session_id for sc in containers}, datetime.now(tz=UTC))

    async def _sample_one(self, sc: SessionContainer) -> None:
        try:
            reading = await self._read(sc.container_id)
        except ContainerGoneError:
            # A sandbox scaled down between listing and sampling.
            logger.debug(f"Sandbox of session {sc.session_id} went away before its stats were read")
            return
        except SandboxStatsError as exc:
            logger.warning(f"Cannot read sandbox stats of session {sc.session_id}: {exc}")
            return
        self.history.record(sc.session_id, sc.container_id, reading, datetime.now(tz=UTC))

    async def _read(self, container_id: str) -> CgroupReading:
        result = await self._runtime.exec(container_id, STATS_COMMAND, timeout=_READ_TIMEOUT_SECONDS)
        if result.exit_code != 0:
            raise SandboxStatsError(f"exit code {result.exit_code}: {result.output}")
        return CgroupReading.parse(result.stdout)
