"""Prefetch for hot sandboxes: the closures of the user's recently used skills, substituted before any session.

It only fills the store. `nix-store -r` substitutes a closure and installs nothing, so a skill's commands still
reach PATH only through `read_skill`, whose profile sync then finds every path local. The store lives in the
container layer, where outgrowing the ephemeral-storage limit evicts the pod, so a budget caps what the
prefetch adds. One closure at a time, so a claim that aborts it loses at most the one in flight; Nix writes
each path atomically, and the finished ones stay.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Awaitable, Callable
from datetime import timedelta

from loguru import logger

from .hot import HotSandbox, PrefetchSkill
from .runtime import ExecResult

# Skills activated within this window are prefetched, the most recently used first.
PREFETCH_WINDOW = timedelta(days=30)
# The exec's client-side timeout. Cancelling an exec, by timeout or by a claim, leaves its process running in
# the pod, so `nix-store` runs under an in-pod deadline that ends it first, and under a pidfile a claim kills.
PREFETCH_TIMEOUT_SECONDS = 900
_IN_POD_DEADLINE_SECONDS = PREFETCH_TIMEOUT_SECONDS - 10
PREFETCH_PID_FILE = "/tmp/carapace-prefetch.pid"
# Kills the PID only while it is still the prefetch's `timeout`, which passes the signal on to `nix-store`.
STOP_PREFETCH_COMMAND = f"pkill -F {PREFETCH_PID_FILE} -x timeout; rm -f {PREFETCH_PID_FILE}"

_FETCHED = re.compile(r"will be fetched \([\d.]+ \w+ download, ([\d.]+) (\w+) unpacked\)")
# Paths no substituter offers (the cache lost them or is unreachable): the dry run still exits 0.
_NOT_SUBSTITUTABLE = re.compile(r"don't know how to build these paths|will be built")
_UNIT_BYTES = {"KiB": 1 << 10, "MiB": 1 << 20, "GiB": 1 << 30, "TiB": 1 << 40}


def unpacked_bytes(dry_run_output: str) -> int:
    """What the missing paths take in the store (their NarSize sum), from `nix-store -r --dry-run`.

    Nix prints nothing when no path is missing.
    """
    match = _FETCHED.search(dry_run_output)
    return 0 if match is None else int(float(match[1]) * _UNIT_BYTES[match[2]])


async def prefetch(
    hot: HotSandbox, plan: list[PrefetchSkill], budget_bytes: int, run: Callable[[str], Awaitable[ExecResult]]
) -> bool:
    """Substitute each skill's closure in turn until the next one would take the store past *budget_bytes*.

    False when a skill failed, so the next pool pass tries again: paths already in the store cost nothing then.
    """
    hot.prefetch_total = len(plan)
    hot.prefetch_done = 0
    complete = True
    for skill in plan:
        paths = " ".join(map(shlex.quote, skill.store_paths))
        dry_run = await run(f"nix-store -r --dry-run {paths}")
        if dry_run.exit_code != 0 or _NOT_SUBSTITUTABLE.search(dry_run.output):
            logger.warning(f"Prefetch dry run of {skill.skill} in {hot.sandbox_id} failed: {dry_run.output[-2000:]}")
            complete = False
            continue
        size = unpacked_bytes(dry_run.output)
        if hot.prefetched_bytes + size > budget_bytes:
            logger.info(f"Prefetch in {hot.sandbox_id} stops before {skill.skill}: it would pass the budget")
            return complete
        if size:
            deadline = f"timeout {_IN_POD_DEADLINE_SECONDS}"
            result = await run(f"echo $$ > {PREFETCH_PID_FILE}; exec {deadline} nix-store -r {paths} > /dev/null")
            if result.exit_code != 0:
                logger.warning(f"Prefetch of {skill.skill} in {hot.sandbox_id} failed: {result.output[-2000:]}")
                complete = False
                continue
            hot.prefetched_bytes += size
        hot.prefetch_done += 1
    return complete
