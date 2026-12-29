"""The forge loop runs ``forge`` once per change of the known slot (M7.3.17b).

Haskell's ``forkBlockForging`` runs ``forge`` under ``knownSlotWatcher btime``
(ouroboros-consensus-diffusion Ouroboros/Consensus/NodeKernel.hs:539-564;
``knownSlotWatcher``, ouroboros-consensus Ouroboros/Consensus/BlockchainTime/
API.hs:57-77, at 88ae3dbc): nothing runs while the slot is
``CurrentSlotUnknown`` (the reader ``retry`` s), a slot the clock skipped is
never checked (the watcher sees the latest value), and nothing but a slot
change wakes it. The loop runs over :class:`.forge_harness.FakeChainDb` with
:class:`.forge_harness.SlotTicks` as its ``BlockchainTime``, as a sole
producer with all the stake and ``f = 0.999``.
"""

from __future__ import annotations

import time

from vibe.cardano.consensus.blockchain_time import CURRENT_SLOT_UNKNOWN
from vibe.cardano.forge.trace import TraceStartLeadershipCheck
from vibe.core.stm import TVar, atomically

from .forge_harness import LoopRun, SlotTicks, run_loop
from .test_node import _make_pool_keys


def _checked(run: LoopRun) -> list[int]:
    return run.slots_of(TraceStartLeadershipCheck)


def _forged(run: LoopRun) -> list[int]:
    return [b.get_header_fields().slot for b in run.blocks]


def test_nothing_runs_while_the_slot_is_unknown() -> None:
    """``CurrentSlotUnknown``: no ``TraceStartLeadershipCheck``, no block, until a slot is known."""
    seen: dict[str, object] = {}

    def drive(ticks: SlotTicks, run: LoopRun) -> bool:
        assert ticks.await_decided()  # the loop read the unknown slot and retries
        time.sleep(0.3)
        seen["while_unknown"] = list(run.traces)
        return ticks.tick() and ticks.tick()

    run = run_loop(_make_pool_keys(), drive=drive)
    assert seen["while_unknown"] == []
    assert _checked(run) == [101, 102]
    assert _forged(run) == [101, 102]


def test_the_first_known_slot_is_decided_at_once() -> None:
    """``wInitial = Nothing``: ``runWatcher`` runs ``forge`` on the slot it first reads
    (Util/STM.hs:133-138), the start-up slot included.
    """
    run = run_loop(_make_pool_keys(), start_known=True, drive=lambda t, _r: t.tick())
    assert _checked(run) == [100, 101]


def test_unknown_again_stops_forging_until_a_slot_is_known() -> None:
    """Known to unknown (the tip fell past the safe zone) and back: only the known slots run."""

    def drive(ticks: SlotTicks, _run: LoopRun) -> bool:
        if not ticks.tick():
            return False
        assert ticks.await_decided()
        ticks.publish(CURRENT_SLOT_UNKNOWN)
        assert ticks.await_decided()
        time.sleep(0.2)
        ticks.publish(105)
        return True

    run = run_loop(_make_pool_keys(), drive=drive)
    assert _checked(run) == [101, 105]


def test_a_skipped_slot_is_never_checked() -> None:
    """The clock jumps from s to s + 2 (a slow forge thread, a loaded host): one check, at s + 2."""

    def drive(ticks: SlotTicks, _run: LoopRun) -> bool:
        return ticks.tick() and ticks.tick(by=2) and ticks.tick()

    run = run_loop(_make_pool_keys(), drive=drive)
    assert _checked(run) == [101, 103, 104]
    assert _forged(run) == [101, 103, 104]


def test_a_block_arrival_mid_slot_does_not_run_forge_again() -> None:
    """Only a slot change wakes the watcher: a block arrival (the receive thread's event,
    a ChainDB commit) inside a slot leaves it waiting.
    """
    other = TVar(0)

    def drive(ticks: SlotTicks, _run: LoopRun) -> bool:
        if not ticks.tick():
            return False
        for i in range(3):
            assert ticks.await_decided()
            atomically(lambda tx, i=i: tx.write(other, i + 1))  # wakes every retry
            time.sleep(0.05)
        return ticks.tick()

    run = run_loop(_make_pool_keys(), drive=drive)
    assert _checked(run) == [101, 102]
    assert _forged(run) == [101, 102]
