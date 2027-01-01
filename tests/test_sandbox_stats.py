"""Sandbox CPU and RAM history: cgroup parsing, CPU deltas, downsampling, eviction and the sampler."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from carapace.sandbox.manager import SandboxManager
from carapace.sandbox.runtime import ContainerGoneError, ExecResult
from carapace.sandbox.session_lifecycle import SessionContainer
from carapace.sandbox.state import SessionSandboxSnapshot, save_sandbox_snapshot
from carapace.sandbox.stats import (
    DISK_EVERY_ROUNDS,
    FINE_SAMPLES,
    STATS_COMMAND,
    CgroupReading,
    MemoryWatch,
    SandboxStatsError,
    SandboxStatsHistory,
    SandboxStatsSampler,
)
from tests.runtime_mocks import exec_ok, make_runtime_mock
from tests.test_sandbox_manager import _sandbox_manager, _seed_session_row

T0 = datetime(2026, 11, 29, 12, 0, 0, tzinfo=UTC)


def _cgroup_output(
    *,
    usage_usec: int = 1_000_000,
    memory: int = 50_000_000,
    inactive_file: int = 10_000_000,
    active_file: int = 5_000_000,
    slab_reclaimable: int = 2_000_000,
    memory_max: str = "1073741824",
    cpu_max: str = "200000 100000",
    nproc: int = 8,
) -> str:
    return "\n".join(
        [
            f"cpu.stat:usage_usec {usage_usec}",
            "cpu.stat:user_usec 600000",
            "cpu.stat:system_usec 400000",
            "cpu.stat:nr_periods 0",
            f"memory.current:{memory}",
            "memory.stat:anon 30000000",
            f"memory.stat:inactive_file {inactive_file}",
            f"memory.stat:active_file {active_file}",
            f"memory.stat:slab_reclaimable {slab_reclaimable}",
            f"memory.max:{memory_max}",
            f"cpu.max:{cpu_max}",
            f"nproc:{nproc}",
        ]
    )


def _reading(usage_usec: int, *, memory: int = 100, cpu_cores: float = 2.0) -> CgroupReading:
    return CgroupReading(
        usage_usec=usage_usec,
        memory_bytes=memory,
        unreclaimable_bytes=memory,
        memory_limit_bytes=1000,
        cpu_cores=cpu_cores,
    )


class TestCgroupReading:
    def test_parses_limits_and_the_working_set(self):
        reading = CgroupReading.parse(_cgroup_output())

        # RAM leaves out the page cache the kernel can drop right away (inactive_file).
        assert reading == CgroupReading(
            usage_usec=1_000_000,
            memory_bytes=40_000_000,
            unreclaimable_bytes=33_000_000,
            memory_limit_bytes=1073741824,
            cpu_cores=2.0,
        )

    def test_working_set_never_goes_negative(self):
        assert CgroupReading.parse(_cgroup_output(memory=100, inactive_file=200)).memory_bytes == 0

    def test_without_limits_uses_the_visible_cpus_and_no_memory_limit(self):
        reading = CgroupReading.parse(_cgroup_output(memory_max="max", cpu_max="max 100000", nproc=10))

        assert reading.cpu_cores == 10
        assert reading.memory_limit_bytes is None

    def test_fractional_quota(self):
        assert CgroupReading.parse(_cgroup_output(cpu_max="50000 100000")).cpu_cores == 0.5

    @pytest.mark.parametrize(
        "output",
        [
            "",
            _cgroup_output().replace("cpu.stat:usage_usec", "cpu.stat:usage"),
            _cgroup_output().replace("memory.stat:inactive_file", "memory.stat:inactive"),
            _cgroup_output(memory_max="lots"),
            _cgroup_output(cpu_max="max 100000", nproc=0),
            _cgroup_output(cpu_max="100000 0"),
            _cgroup_output() + "\nmemory.current:12",
            "garbage without a file name",
        ],
    )
    def test_rejects_unexpected_output(self, output: str):
        with pytest.raises(SandboxStatsError):
            CgroupReading.parse(output)


class TestHistory:
    def test_first_read_only_sets_the_counter(self):
        history = SandboxStatsHistory()

        history.record("s1", "c1", _reading(1_000_000), None, T0)

        assert history.window("s1", "10m", T0).samples == []

    def test_cpu_percent_is_the_counter_delta_over_wall_time_and_cores(self):
        history = SandboxStatsHistory()
        history.record("s1", "c1", _reading(1_000_000), None, T0)

        # 5 CPU-seconds in 10 s on 2 cores: a quarter of the allowance.
        history.record("s1", "c1", _reading(6_000_000, memory=300), None, T0 + timedelta(seconds=10))

        stats = history.window("s1", "10m", T0 + timedelta(seconds=10))
        assert stats.cpu_cores == 2.0
        assert stats.memory_limit_bytes == 1000
        assert [(s.cpu_percent, s.memory_bytes) for s in stats.samples] == [(25.0, 300)]

    def test_a_new_container_or_a_reset_counter_starts_over(self):
        history = SandboxStatsHistory()
        history.record("s1", "c1", _reading(9_000_000), None, T0)
        history.record("s1", "c2", _reading(1_000_000), None, T0 + timedelta(seconds=10))
        history.record("s1", "c2", _reading(500_000), None, T0 + timedelta(seconds=20))
        assert history.window("s1", "10m", T0 + timedelta(seconds=20)).samples == []

        history.record("s1", "c2", _reading(2_500_000), None, T0 + timedelta(seconds=30))
        assert [s.cpu_percent for s in history.window("s1", "10m", T0 + timedelta(seconds=30)).samples] == [10.0]

    def test_windows_cut_the_fine_tier_and_the_day_uses_minute_buckets(self):
        history = SandboxStatsHistory()
        usage = 0
        history.record("s1", "c1", _reading(usage), None, T0 - timedelta(seconds=5))
        # Two minutes of 10 s samples: the first minute at 10 % with a RAM spike, the second at 50 %.
        for i in range(1, 13):
            usage += 2_000_000 if i <= 6 else 10_000_000
            memory = 900 if i == 3 else 100
            history.record("s1", "c1", _reading(usage, memory=memory), None, T0 + timedelta(seconds=10 * i - 5))
        now = T0 + timedelta(seconds=115)

        assert len(history.window("s1", "10m", now).samples) == 12
        assert len(history.window("s1", "1h", now).samples) == 12
        day = history.window("s1", "24h", now).samples
        assert [(s.t, s.cpu_percent, s.memory_bytes) for s in day] == [
            (T0, 10.0, 900),
            # The open minute is included so the day view reaches the present.
            (T0 + timedelta(minutes=1), 50.0, 100),
        ]

    def test_ten_minute_window_drops_older_samples(self):
        history = SandboxStatsHistory()
        history.record("s1", "c1", _reading(0), None, T0)
        history.record("s1", "c1", _reading(1_000_000), None, T0 + timedelta(seconds=10))
        history.record("s1", "c1", _reading(2_000_000), None, T0 + timedelta(minutes=15))

        now = T0 + timedelta(minutes=15)
        assert len(history.window("s1", "10m", now).samples) == 1
        assert len(history.window("s1", "1h", now).samples) == 2

    def test_fine_tier_is_bounded(self):
        history = SandboxStatsHistory()
        for i in range(FINE_SAMPLES + 20):
            history.record("s1", "c1", _reading(i * 1_000_000), None, T0 + timedelta(seconds=10 * i))

        now = T0 + timedelta(seconds=10 * (FINE_SAMPLES + 19))
        assert len(history.window("s1", "1h", now).samples) == FINE_SAMPLES

    def test_history_survives_a_scale_down_until_retention_ends(self):
        history = SandboxStatsHistory()
        history.record("s1", "c1", _reading(0), None, T0)
        history.record("s1", "c1", _reading(1_000_000), None, T0 + timedelta(seconds=10))

        history.prune(set(), T0 + timedelta(hours=23))
        assert len(history.window("s1", "24h", T0 + timedelta(hours=23)).samples) == 1
        # The dropped counter means the resumed sandbox's first read is not a delta against the old one.
        history.record("s1", "c1", _reading(5_000_000), None, T0 + timedelta(hours=23))
        assert len(history.window("s1", "1h", T0 + timedelta(hours=23)).samples) == 0

        history.prune(set(), T0 + timedelta(hours=24, seconds=11))
        assert history.window("s1", "24h", T0 + timedelta(hours=24, seconds=11)).samples == []

    def test_forget_drops_the_session(self):
        history = SandboxStatsHistory()
        history.record("s1", "c1", _reading(0), None, T0)
        history.record("s1", "c1", _reading(1_000_000), None, T0 + timedelta(seconds=10))

        history.forget("s1")

        assert history.window("s1", "1h", T0 + timedelta(seconds=10)).samples == []

    def test_latest_is_the_newest_fine_sample_in_every_window(self):
        history = SandboxStatsHistory()
        history.record("s1", "c1", _reading(0), None, T0)
        history.record("s1", "c1", _reading(2_000_000, memory=800), None, T0 + timedelta(seconds=10))
        history.record("s1", "c1", _reading(4_000_000, memory=200), None, T0 + timedelta(seconds=20))
        now = T0 + timedelta(seconds=20)

        latest = {window: history.window("s1", window, now).latest for window in ("10m", "1h", "24h")}

        assert {(s.cpu_percent, s.memory_bytes) for s in latest.values() if s} == {(10.0, 200)}
        # The day view's last point is the minute's aggregate (RAM peak), not the current value.
        assert history.window("s1", "24h", now).samples[-1].memory_bytes == 800

    def test_day_buckets_keep_the_disk_peak(self):
        history = SandboxStatsHistory()
        history.record("s1", "c1", _reading(0), None, T0)
        history.record("s1", "c1", _reading(0), None, T0 + timedelta(seconds=10))
        history.record("s1", "c1", _reading(0), 500, T0 + timedelta(seconds=20))
        history.record("s1", "c1", _reading(0), 300, T0 + timedelta(seconds=30))

        day = history.window("s1", "24h", T0 + timedelta(seconds=30)).samples
        assert [s.disk_bytes for s in day] == [500]

    def test_history_start_is_the_oldest_retained_sample(self):
        history = SandboxStatsHistory()
        history.record("s1", "c1", _reading(0), None, T0 + timedelta(seconds=5))
        history.record("s1", "c1", _reading(0), None, T0 + timedelta(seconds=15))
        assert history.window("s1", "10m", T0 + timedelta(seconds=15)).history_start == T0 + timedelta(seconds=15)

        # Once the first minute is closed, the day bucket (by its start) is the oldest sample.
        history.record("s1", "c1", _reading(0), None, T0 + timedelta(minutes=1, seconds=5))
        now = T0 + timedelta(minutes=1, seconds=5)
        assert history.window("s1", "10m", now).history_start == T0

    def test_unknown_session_is_empty(self):
        stats = SandboxStatsHistory().window("nope", "24h", T0)

        assert (stats.cpu_cores, stats.memory_limit_bytes, stats.latest, stats.history_start, stats.samples) == (
            None,
            None,
            None,
            None,
            [],
        )


def _container(session_id: str, container_id: str, last_used: float = 1000.0) -> SessionContainer:
    return SessionContainer(container_id=container_id, session_id=session_id, created_at=0.0, last_used=last_used)


class TestSampler:
    @pytest.mark.anyio
    async def test_sampling_does_not_count_as_sandbox_activity(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        runtime.exec.side_effect = None
        runtime.exec.return_value = ExecResult.from_streams(0, _cgroup_output(), "")
        mgr = _sandbox_manager(runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=db_factory)
        sc = _container("s1", "c1", last_used=1000.0)
        mgr._sessions["s1"] = sc

        await mgr.sample_stats()
        await mgr.sample_stats()

        assert sc.last_used == 1000.0
        runtime.exec.assert_awaited_with("c1", STATS_COMMAND, timeout=5)
        assert mgr.running_exec("s1") is None
        assert len(mgr.stats("s1", "10m").samples) == 1

    @pytest.mark.anyio
    async def test_one_failing_sandbox_does_not_stop_the_others(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()

        async def exec_stats(container_id: str, *_args: object, **_kwargs: object) -> ExecResult:
            match container_id:
                case "gone":
                    raise ContainerGoneError(container_id)
                case "odd":
                    return ExecResult.from_streams(0, "memory.current:not a number", "")
                case "failing":
                    return ExecResult.from_streams(2, "", "grep: cpu.stat: No such file or directory")
            return ExecResult.from_streams(0, _cgroup_output(), "")

        runtime.exec.side_effect = exec_stats
        mgr = _sandbox_manager(runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=db_factory)
        for session_id in ("gone", "odd", "failing", "ok"):
            mgr._sessions[session_id] = _container(session_id, session_id)

        await mgr.sample_stats()
        await mgr.sample_stats()

        assert [len(mgr.stats(sid, "10m").samples) for sid in ("gone", "odd", "failing", "ok")] == [0, 0, 0, 1]

    @pytest.mark.anyio
    async def test_disk_is_measured_once_a_minute_and_carried_forward(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        runtime.exec.side_effect = None
        runtime.exec.return_value = ExecResult.from_streams(0, _cgroup_output(), "")
        runtime.measure_workspace_usage.side_effect = [100, 200]
        mgr = _sandbox_manager(runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=db_factory)
        mgr._sessions["s1"] = _container("s1", "c1")

        for _ in range(DISK_EVERY_ROUNDS + 1):
            await mgr.sample_stats()

        assert runtime.measure_workspace_usage.await_count == 2
        runtime.measure_workspace_usage.assert_awaited_with("s1", "c1")
        assert [s.disk_bytes for s in mgr.stats("s1", "10m").samples] == [100] * (DISK_EVERY_ROUNDS - 1) + [200]

    @pytest.mark.anyio
    async def test_a_new_sandbox_is_measured_in_its_first_round(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        runtime.exec.side_effect = None
        runtime.exec.return_value = ExecResult.from_streams(0, _cgroup_output(), "")
        runtime.measure_workspace_usage.return_value = 100
        mgr = _sandbox_manager(runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=db_factory)
        mgr._sessions["s1"] = _container("s1", "c1")
        await mgr.sample_stats()

        mgr._sessions["s2"] = _container("s2", "c2")
        await mgr.sample_stats()

        runtime.measure_workspace_usage.assert_awaited_with("s2", "c2")
        assert runtime.measure_workspace_usage.await_count == 2

    @pytest.mark.anyio
    async def test_a_failed_disk_measurement_keeps_cpu_and_ram(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        runtime.exec.side_effect = None
        runtime.exec.return_value = ExecResult.from_streams(0, _cgroup_output(), "")
        runtime.measure_workspace_usage.side_effect = PermissionError("workspace/secret")
        mgr = _sandbox_manager(runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=db_factory)
        mgr._sessions["s1"] = _container("s1", "c1")

        await mgr.sample_stats()
        await mgr.sample_stats()

        [sample] = mgr.stats("s1", "10m").samples
        assert (sample.memory_bytes, sample.disk_bytes) == (40_000_000, None)
        # Not retried every round: the next try comes with the minute's measurement.
        assert runtime.measure_workspace_usage.await_count == 1

    @pytest.mark.anyio
    async def test_disk_limit_is_the_provisioned_volume(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        runtime.exec.side_effect = None
        runtime.exec.return_value = ExecResult.from_streams(0, _cgroup_output(), "")
        _seed_session_row(db_factory, tmp_path, "s1")
        save_sandbox_snapshot(db_factory, "s1", SessionSandboxSnapshot(provisioned_bytes=1024**3))
        mgr = _sandbox_manager(runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=db_factory)
        mgr._sessions["s1"] = _container("s1", "c1")
        assert mgr.stats("s1", "10m").disk_limit_bytes is None

        await mgr.sample_stats()
        await mgr.sample_stats()

        assert mgr.stats("s1", "10m").disk_limit_bytes == 1024**3

    @pytest.mark.anyio
    async def test_an_unexpected_error_still_prunes(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        runtime.exec.side_effect = None
        runtime.exec.return_value = ExecResult.from_streams(0, _cgroup_output(), "")
        mgr = _sandbox_manager(runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=db_factory)
        mgr._sessions["s1"] = _container("s1", "c1")
        await mgr.sample_stats()
        prune = MagicMock(wraps=mgr._stats.history.prune)
        mgr._stats.history.prune = prune
        runtime.exec.side_effect = RuntimeError("runtime API down")

        with pytest.raises(RuntimeError):
            await mgr.sample_stats()

        prune.assert_called_once()

    @pytest.mark.anyio
    async def test_destroying_the_session_drops_its_history(self, tmp_path: Path, db_factory):
        runtime = make_runtime_mock()
        runtime.exec.side_effect = None
        runtime.exec.return_value = ExecResult.from_streams(0, _cgroup_output(), "")
        mgr = _sandbox_manager(runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=db_factory)
        mgr._sessions["s1"] = _container("s1", "c1")
        await mgr.sample_stats()
        await mgr.sample_stats()

        await mgr.destroy_session("s1")

        assert mgr.stats("s1", "24h").samples == []


_MIB = 1024 * 1024


class TestMemoryNote:
    """What the agent reads about the memory its command used."""

    @staticmethod
    def _sandbox(tmp_path: Path, db_factory, *, limit: str = str(512 * _MIB)) -> tuple[SandboxManager, dict[str, int]]:
        """A manager whose session s1 runs commands named in the returned dict: the sampler reads that many MiB
        while one runs, and 500 MiB in between."""
        _seed_session_row(db_factory, tmp_path, "s1")
        runtime = make_runtime_mock()
        mgr = _sandbox_manager(runtime=runtime, data_dir=tmp_path, knowledge_dir=tmp_path, session_factory=db_factory)
        mgr._sessions["s1"] = _container("s1", "c1")
        used: dict[str, int] = {}
        running: list[str] = []

        async def exec_in_sandbox(container_id: str, command: str | list[str], **kwargs: object) -> ExecResult:
            if command == STATS_COMMAND:
                memory = used[running[-1]] if running else 500
                output = _cgroup_output(
                    memory=memory * _MIB, inactive_file=0, active_file=0, slab_reclaimable=0, memory_max=limit
                )
                return ExecResult.from_streams(0, output, "")
            if not isinstance(command, str) or command not in used:
                # The killer before each command: a sample taken here still sees the previous command's memory.
                await mgr.sample_stats()
                return await exec_ok(container_id, command, **kwargs)
            running.append(command)
            await mgr.sample_stats()
            running.pop()
            return ExecResult.from_streams(0, "done", "")

        runtime.exec.side_effect = exec_in_sandbox
        return mgr, used

    @pytest.mark.anyio
    async def test_a_command_above_half_the_limit_gets_a_note_from_its_first_sample_on(
        self, tmp_path: Path, db_factory
    ):
        mgr, used = self._sandbox(tmp_path, db_factory)
        used["make"] = 489

        result = await mgr.exec_command("s1", "make", tool_call_id=None)

        [note] = result.notes
        assert note.startswith("Memory use reached 489 MiB of the sandbox's 512 MiB limit (sampled every 10 s")

    @pytest.mark.anyio
    async def test_half_the_limit_or_no_limit_gets_no_note(self, tmp_path: Path, db_factory):
        mgr, used = self._sandbox(tmp_path, db_factory)
        used["make"] = 256
        assert (await mgr.exec_command("s1", "make", tool_call_id=None)).notes == []

        unlimited, used = self._sandbox(tmp_path, db_factory, limit="max")
        used["make"] = 489
        assert (await unlimited.exec_command("s1", "make", tool_call_id=None)).notes == []

    @pytest.mark.anyio
    async def test_a_queued_command_is_not_blamed_for_the_one_before_it(self, tmp_path: Path, db_factory):
        mgr, used = self._sandbox(tmp_path, db_factory)
        used |= {"make": 489, "ls": 20}

        make, ls = await asyncio.gather(
            mgr.exec_command("s1", "make", tool_call_id=None), mgr.exec_command("s1", "ls", tool_call_id=None)
        )

        assert len(make.notes) == 1
        assert ls.notes == []

    def test_caches_an_earlier_command_may_have_left_do_not_count(self):
        caches = {"inactive_file": 50 * _MIB, "active_file": 200 * _MIB, "slab_reclaimable": 150 * _MIB}
        reading = CgroupReading.parse(_cgroup_output(memory=500 * _MIB, memory_max=str(512 * _MIB), **caches))
        memory = MemoryWatch()

        memory.add(reading)

        assert reading.memory_bytes == 450 * _MIB  # what the graphs show
        assert memory.peak_bytes == 100 * _MIB
        assert memory.note() is None

    @pytest.mark.anyio
    async def test_a_read_that_began_before_the_command_does_not_count(self):
        reading, finish = asyncio.Event(), asyncio.Event()

        async def slow_read(*_args: object, **_kwargs: object) -> ExecResult:
            reading.set()
            await finish.wait()
            return ExecResult.from_streams(0, _cgroup_output(), "")

        runtime = make_runtime_mock()
        runtime.exec.side_effect = slow_read
        sampler = SandboxStatsSampler(runtime)
        sample = asyncio.create_task(sampler.sample([_container("s1", "c1")]))
        await reading.wait()

        with sampler.watch_memory("s1") as memory:
            finish.set()
            await sample

        assert memory.peak_bytes == 0
