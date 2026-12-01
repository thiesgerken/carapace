"""Prefetch into hot sandboxes: closures in order of recent use, one at a time, until the budget is spent."""

from __future__ import annotations

import pytest

from carapace.sandbox.hot import HotSandbox, PrefetchSkill
from carapace.sandbox.prefetch import PREFETCH_PID_FILE, prefetch, unpacked_bytes
from carapace.sandbox.runtime import ExecResult

MIB = 1 << 20


def _path(char: str, name: str) -> str:
    return f"/nix/store/{char * 32}-{name}"


WEATHER = PrefetchSkill(skill="weather", store_paths=(_path("a", "weather"),))
TRACKER = PrefetchSkill(skill="tracker", store_paths=(_path("b", "tracker"), _path("c", "tracker-mcp")))
NOTES = PrefetchSkill(skill="notes", store_paths=(_path("d", "notes"),))


def _fetched(unpacked: str) -> str:
    return f"these 3 paths will be fetched (1.2 MiB download, {unpacked} unpacked):\n  /nix/store/...\n"


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        (_fetched("48.6 MiB"), int(48.6 * MIB)),
        (_fetched("1.5 GiB"), int(1.5 * (1 << 30))),
        (_fetched("812.0 KiB"), 812 * 1024),
        ("this path will be fetched (0.1 MiB download, 0.4 MiB unpacked):\n  /nix/store/...\n", int(0.4 * MIB)),
        # Nix prints nothing when every path is in the store already.
        ("", 0),
    ],
)
def test_the_dry_run_says_what_the_missing_paths_take_unpacked(output: str, expected: int) -> None:
    assert unpacked_bytes(output) == expected


def test_a_skill_with_a_path_that_is_no_store_path_is_refused() -> None:
    with pytest.raises(ValueError, match="not store paths"):
        PrefetchSkill(skill="evil", store_paths=("--option substituters http://evil",))


class _Sandbox:
    """Answers dry runs from *missing* (store path -> MiB unpacked) and substitutes on `nix-store -r`."""

    def __init__(
        self, missing: dict[str, float], failing: frozenset[str] = frozenset(), uncached: frozenset[str] = frozenset()
    ) -> None:
        self.missing = missing
        self.failing = failing
        self.uncached = uncached
        self.fetched: list[str] = []

    async def run(self, command: str) -> ExecResult:
        paths = [word.strip("'") for word in command.split() if word.strip("'").startswith("/nix/store/")]
        if "--dry-run" in command and set(paths) & self.uncached:
            # What Nix says, with exit code 0, for a path no substituter offers.
            output = "don't know how to build these paths:\n  " + "\n  ".join(paths) + "\n"
            return ExecResult(exit_code=0, output=output, stdout="", stderr=output)
        if "--dry-run" in command:
            size = sum(self.missing.get(path, 0) for path in paths)
            output = _fetched(f"{size:.1f} MiB") if size else ""
            return ExecResult(exit_code=0, output=output, stdout="", stderr=output)
        assert command.startswith(f"echo $$ > {PREFETCH_PID_FILE}; exec timeout 890 nix-store -r ")
        if set(paths) & self.failing:
            return ExecResult(exit_code=1, output="error: cannot substitute", stdout="", stderr="")
        self.fetched += [path for path in paths if path in self.missing]
        for path in paths:
            self.missing.pop(path, None)
        return ExecResult(exit_code=0, output="", stdout="", stderr="")


def _hot() -> HotSandbox:
    return HotSandbox(sandbox_id="pool-1", repo="demo", container_id="pool-1-0", ready=True)


@pytest.mark.anyio
async def test_closures_are_fetched_most_recent_first_and_present_ones_count_as_done() -> None:
    sandbox = _Sandbox({_path("a", "weather"): 10, _path("c", "tracker-mcp"): 20})
    hot = _hot()

    assert await prefetch(hot, [WEATHER, TRACKER, NOTES], 1024 * MIB, sandbox.run)

    assert sandbox.fetched == [_path("a", "weather"), _path("c", "tracker-mcp")]
    assert (hot.prefetch_done, hot.prefetch_total) == (3, 3)
    assert hot.prefetched_bytes == 30 * MIB


@pytest.mark.anyio
async def test_the_prefetch_stops_before_the_first_closure_that_would_pass_the_budget() -> None:
    sandbox = _Sandbox({_path("a", "weather"): 60, _path("b", "tracker"): 50, _path("d", "notes"): 1})
    hot = _hot()

    await prefetch(hot, [WEATHER, TRACKER, NOTES], 100 * MIB, sandbox.run)

    # notes would still fit, but it was used less recently than tracker, which does not.
    assert sandbox.fetched == [_path("a", "weather")]
    assert (hot.prefetch_done, hot.prefetch_total, hot.prefetched_bytes) == (1, 3, 60 * MIB)


@pytest.mark.anyio
async def test_the_budget_counts_what_earlier_prefetches_added() -> None:
    sandbox = _Sandbox({_path("d", "notes"): 30})
    hot = _hot()
    hot.prefetched_bytes = 80 * MIB

    await prefetch(hot, [NOTES], 100 * MIB, sandbox.run)

    assert sandbox.fetched == []
    assert hot.prefetch_done == 0


@pytest.mark.anyio
async def test_a_failed_substitution_skips_that_skill_and_goes_on() -> None:
    sandbox = _Sandbox({_path("a", "weather"): 10, _path("d", "notes"): 10}, failing=frozenset({_path("a", "weather")}))
    hot = _hot()

    assert not await prefetch(hot, [WEATHER, NOTES], 1024 * MIB, sandbox.run)

    assert sandbox.fetched == [_path("d", "notes")]
    assert (hot.prefetch_done, hot.prefetched_bytes) == (1, 10 * MIB)


@pytest.mark.anyio
async def test_a_closure_the_cache_does_not_have_is_a_failed_skill_not_a_done_one() -> None:
    sandbox = _Sandbox({_path("d", "notes"): 10}, uncached=frozenset({_path("a", "weather")}))
    hot = _hot()

    assert not await prefetch(hot, [WEATHER, NOTES], 1024 * MIB, sandbox.run)

    assert sandbox.fetched == [_path("d", "notes")]
    assert (hot.prefetch_done, hot.prefetch_total) == (1, 2)
