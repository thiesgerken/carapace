"""CPU, RAM and disk history of running sandboxes.

CPU and RAM come from the cgroup v2 files inside each container. The same files exist under Docker
and Kubernetes, so one exec serves both runtimes. Disk is the workspace usage the runtime measures,
once a minute. The values come from the untrusted sandbox: they are displayed, and the agent reads its own
command's memory peak (``MemoryWatch``), but nothing acts on them.

The history lives in memory and is lost on restart: 10 s samples for the last hour, and one-minute
buckets for the last day, where CPU is averaged and RAM and disk keep their peak so short spikes survive.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Generator
from contextlib import contextmanager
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
# A command whose memory use exceeded this share of the limit gets a note about it.
_MEMORY_NOTE_THRESHOLD = 0.5
_MIB = 1024 * 1024
# Every sixth round, i.e. once a minute: on Docker the workspace is measured by walking all its files.
DISK_EVERY_ROUNDS = 6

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
    # The working set without the rest of the file cache and the kernel's reclaimable slab (dentries, inodes). Both
    # outlive the command that filled them, and the kernel drops them before it kills anything.
    unreclaimable_bytes: int = Field(ge=0)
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
            working_set = int(memory_current) - int(memory_stat["inactive_file"])
            other_caches = int(memory_stat["active_file"]) + int(memory_stat["slab_reclaimable"])
            return cls(
                usage_usec=int(cpu_stat["usage_usec"]),
                memory_bytes=max(0, working_set),
                unreclaimable_bytes=max(0, working_set - other_caches),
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
    # The newest workspace measurement, carried forward between measurements; None until one succeeded.
    disk_bytes: int | None


class SandboxStats(BaseModel):
    """A session's sandbox history over one window, with the limits and values of its newest sample."""

    cpu_cores: float | None = None
    memory_limit_bytes: int | None = None
    # The provisioned workspace volume on Kubernetes; Docker workspaces have no limit.
    disk_limit_bytes: int | None = None
    # When the oldest retained sample was taken: ranges reaching further back show nothing more.
    history_start: datetime | None = None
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
    disk = [s.disk_bytes for s in samples if s.disk_bytes is not None]
    return StatsSample(
        t=_bucket_start(samples[0].t),
        cpu_percent=sum(s.cpu_percent for s in samples) / len(samples),
        memory_bytes=max(s.memory_bytes for s in samples),
        disk_bytes=max(disk, default=None),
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

    def start(self) -> datetime:
        return self.coarse[0].t if self.coarse else self.fine[0].t


class SandboxStatsHistory:
    """The in-memory sample history per session, kept for a day after the session's newest sample."""

    def __init__(self) -> None:
        self._counters: dict[str, _Counter] = {}
        self._histories: dict[str, _SessionHistory] = {}

    def record(
        self, session_id: str, container_id: str, reading: CgroupReading, disk_bytes: int | None, t: datetime
    ) -> None:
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
                disk_bytes=disk_bytes,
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
            history_start=history.start(),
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


@dataclass
class MemoryWatch:
    """The highest memory use sampled while one command ran, without caches: those may be an earlier command's.

    Spikes between two samples are missed.
    """

    peak_bytes: int = 0
    # The container's own limit, which may be older than the configured one.
    limit_bytes: int | None = None

    def add(self, reading: CgroupReading) -> None:
        self.peak_bytes = max(self.peak_bytes, reading.unreclaimable_bytes)
        self.limit_bytes = reading.memory_limit_bytes

    def note(self) -> str | None:
        """What the agent reads below the command's output; None while memory was not tight."""
        if self.limit_bytes is None or self.peak_bytes <= self.limit_bytes * _MEMORY_NOTE_THRESHOLD:
            return None
        return (
            f"Memory use reached {self.peak_bytes // _MIB} MiB of the sandbox's {self.limit_bytes // _MIB} MiB limit "
            + f"(sampled every {SAMPLE_INTERVAL.seconds} s, so the real peak may be higher)."
        )


class SandboxStatsSampler:
    """Reads the cgroup counters of running sandboxes into a ``SandboxStatsHistory``.

    It execs on the runtime directly, not through the agent's exec path: sampling must neither
    count as sandbox activity (the idle timer) nor show up in the action log.
    """

    def __init__(self, runtime: ContainerRuntime) -> None:
        self._runtime = runtime
        self.history = SandboxStatsHistory()
        self._round = 0
        self._disk_bytes: dict[str, int | None] = {}
        self._memory_watches: dict[str, MemoryWatch] = {}

    @contextmanager
    def watch_memory(self, session_id: str) -> Generator[MemoryWatch]:
        """Collect the memory samples of the session's sandbox taken meanwhile. One watch per session at a time."""
        watch = self._memory_watches[session_id] = MemoryWatch()
        try:
            yield watch
        finally:
            del self._memory_watches[session_id]

    async def sample(self, containers: list[SessionContainer]) -> None:
        """Sample every container; one that fails is logged and skipped, the others still count."""
        measure_disk = self._round % DISK_EVERY_ROUNDS == 0
        self._round += 1
        sampled = {sc.session_id for sc in containers}
        try:
            await asyncio.gather(*(self._sample_one(sc, measure_disk=measure_disk) for sc in containers))
        finally:
            # Also when an unexpected error escapes, so one broken sandbox can't stop eviction for all.
            self.history.prune(sampled, datetime.now(tz=UTC))
            for session_id in self._disk_bytes.keys() - sampled:
                del self._disk_bytes[session_id]

    def forget(self, session_id: str) -> None:
        self.history.forget(session_id)
        self._disk_bytes.pop(session_id, None)

    async def _sample_one(self, sc: SessionContainer, *, measure_disk: bool) -> None:
        # A sandbox that just started gets its first disk value right away instead of up to a minute later.
        if measure_disk or sc.session_id not in self._disk_bytes:
            await self._measure_disk(sc)
        # Taken before the read: one that began before a command did may still show its predecessor's memory.
        watch = self._memory_watches.get(sc.session_id)
        try:
            reading = await self._read(sc.container_id)
        except ContainerGoneError:
            # A sandbox scaled down between listing and sampling.
            logger.debug(f"Sandbox of session {sc.session_id} went away before its stats were read")
            return
        except SandboxStatsError as exc:
            logger.warning(f"Cannot read sandbox stats of session {sc.session_id}: {exc}")
            return
        if watch is not None:
            watch.add(reading)
        self.history.record(
            sc.session_id, sc.container_id, reading, self._disk_bytes.get(sc.session_id), datetime.now(tz=UTC)
        )

    async def _measure_disk(self, sc: SessionContainer) -> None:
        """Measure the workspace; on failure the previous value stays, and CPU and RAM sampling goes on."""
        try:
            self._disk_bytes[sc.session_id] = await self._runtime.measure_workspace_usage(
                sc.session_id, sc.container_id
            )
        except ContainerGoneError:
            logger.debug(f"Sandbox of session {sc.session_id} went away before its workspace was measured")
        except OSError as exc:
            # Docker walks the workspace on the host, where the agent's files may be unreadable.
            logger.warning(f"Cannot measure the workspace of session {sc.session_id}: {exc}")
            self._disk_bytes.setdefault(sc.session_id, None)

    async def _read(self, container_id: str) -> CgroupReading:
        result = await self._runtime.exec(container_id, STATS_COMMAND, timeout=_READ_TIMEOUT_SECONDS)
        if result.exit_code != 0:
            raise SandboxStatsError(f"exit code {result.exit_code}: {result.output}")
        return CgroupReading.parse(result.stdout)
