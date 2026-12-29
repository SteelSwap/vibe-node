"""FORGE-6: the forge loop checks leadership in every slot Haskell's does.

Haskell's ``forge`` (Ouroboros/Consensus/NodeKernel/Forge.hs:72-149) never
reads a peer's tip and never waits for sync; for a slot outside the ledger
view's forecast range it traces ``TraceNoLedgerView`` and skips
(``getLedgerView``, Forge.hs:327-356). Since M7.6.9d the range is the hard
fork forecast's of the ledger state at ``bcPrevPoint`` (no bound of the loop's
own): its bounds on Haskell's devnet database are checked in
``test_kernel_ledger_view.py``.

What is left here are the interim gates the loop keeps until M7.8.15
(VNODE-579), whose inputs are the ChainDB's (``getCurrentChain``,
``getTipPoint``): gate 1 (no leadership check until a peer has announced a
block and our tip has reached it) and gates 3 and 4 (no slot in a later epoch
than the tip). The loop runs over :class:`.forge_harness.FakeChainDb`, as a
sole producer with all the stake and ``f = 0.999``.
"""

from __future__ import annotations

import pytest

from .forge_harness import run_loop
from .test_node import _make_pool_keys

# FORGE-6 gate 1 is kept for now (an interim deviation, see the gap entry):
# no leadership check until a peer has announced a block and our tip has
# reached it. The fake chain's head is block 7.


def _forged(**kw: object) -> list[int]:
    run = run_loop(_make_pool_keys(), lag=3, **kw)  # type: ignore[arg-type]
    return [b.get_header_fields().slot for b in run.blocks]


def test_gate_1_waits_while_a_peer_is_ahead() -> None:
    assert _forged(peer_tip_block_no=8) == []


def test_gate_1_waits_until_a_peer_has_announced_a_block() -> None:
    assert _forged(peer_tip_block_no=0) == []


def test_gate_1_opens_once_our_tip_reaches_the_peer() -> None:
    assert _forged(peer_tip_block_no=7)


# FORGE-6 gates 3 and 4 are kept for now (NOT in Haskell, an interim deviation,
# see the gap entry). The loop's nonce is now the ticked state's, which crosses
# epochs as Haskell's does; M7.8.15 (VNODE-579) deletes the gates. Since
# M7.3.17b the gates read both epochs from ``tip_and_slot_epochs`` (the hard
# fork EpochInfo of the current ledger); the fake ChainDB has no ledger, so
# ``run_loop`` stands in single-era epochs of ``epoch_length`` slots.


def _boundary_slots(caplog: pytest.LogCaptureFixture, event: str) -> list[int]:
    return [
        int(r.args[0])  # type: ignore[index, arg-type]
        for r in caplog.records
        if r.name == "vibe.cardano.node.forge_loop" and r.msg.startswith(f"Forge.Loop.{event}:")
    ]


def test_gate_4_waits_in_the_epoch_after_the_tip(caplog: pytest.LogCaptureFixture) -> None:
    """Epochs of 10 slots, tip 3 slots before the checked slot: a slot whose epoch is
    the tip's plus one (slot mod 10 in 0..2) is ``EpochBoundaryWait`` and not
    forged; the others forge.
    """
    with caplog.at_level("DEBUG", logger="vibe.cardano.node.forge_loop"):
        forged = _forged(slots=20, epoch_length=10)
    waits = _boundary_slots(caplog, "EpochBoundaryWait")
    assert forged
    assert sorted(waits) == [s for s in range(101, 121) if s % 10 in (0, 1, 2)]
    assert all(s % 10 >= 3 for s in forged)
    assert _boundary_slots(caplog, "EpochBoundarySkip") == []


def test_gate_3_skips_two_epochs_past_the_tip(caplog: pytest.LogCaptureFixture) -> None:
    """Epochs of 2 slots, tip 3 slots before the checked slot: an even slot is two
    epochs past the tip, ``EpochBoundarySkip``; an odd one is one past,
    ``EpochBoundaryWait``. Nothing is forged.
    """
    with caplog.at_level("DEBUG", logger="vibe.cardano.node.forge_loop"):
        forged = _forged(slots=8, epoch_length=2)
    skips = _boundary_slots(caplog, "EpochBoundarySkip")
    waits = _boundary_slots(caplog, "EpochBoundaryWait")
    assert forged == []
    assert skips
    assert waits
    assert all(s % 2 == 0 for s in skips)
    assert all(s % 2 == 1 for s in waits)
