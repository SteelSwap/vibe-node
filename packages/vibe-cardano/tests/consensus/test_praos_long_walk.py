"""Multi-epoch catch-up regression tests for ``LedgerSeq.extend``.

These tests guard against the production failure observed in the 1254 -> 1319
bootstrap path, where ``LedgerSeq.extend`` previously walked across many epoch
boundaries inside an internal ``for intermediate_epoch in range(...)`` loop —
calling ``tick_praos_state`` back-to-back with NO intervening
``reupdate_praos_state``. Because ``tick_praos_state`` only updates
``epoch_nonce`` and ``last_epoch_block_nonce`` (and ``lab_nonce`` rotation only
happens in ``reupdate_praos_state``), repeated tick calls with no blocks in
between are a fixed point — every tick after the first returns the same
``epoch_nonce``. This caused empty-epoch catch-ups to silently freeze the
nonce evolution.

The Haskell reference (``tickChainDepState`` in
``Ouroboros.Consensus.Protocol.Praos``) does NOT iterate per epoch. It
evaluates ``isNewEpoch`` once against the target slot and performs AT MOST
ONE rotation regardless of how many epoch boundaries are bridged. The fix
in ``ledger_seq.py`` matches that semantic: a single ``tick_praos_state``
call to ``new_epoch`` per ``extend()``.

Tests:
    1. ``tick_praos_state`` is a fixed point under repeated invocation
       (this is the CORRECT Haskell behavior — successive calls without
       reupdate must not change anything).
    2. ``LedgerSeq.extend`` across many empty epochs performs exactly ONE
       rotation (matches Haskell ``tickChainDepState`` semantics).
    3. One block per epoch produces distinct epoch nonces (baseline
       sanity check for the normal forward-walking path).

Spec ref: Shelley formal spec, Section 11.1 (Evolving the nonce — UPDN rule).
Haskell ref: ``tickChainDepState`` in
    ``Ouroboros.Consensus.Protocol.Praos``.
"""

from __future__ import annotations

import hashlib

from vibe.cardano.consensus.praos_state import (
    PraosState,
    reupdate_praos_state,
    tick_praos_state,
)
from vibe.cardano.storage.ledger_seq import LedgerSeq, compute_retention_window

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

# Preview chain parameters (cardano-node-preview shelley-genesis.json).
EPOCH_LENGTH = 86_400
SECURITY_PARAM = 432
ACTIVE_SLOT_COEFF = 0.05

# Starting epoch matches the production bootstrap anchor point.
START_EPOCH = 1254
NUM_EPOCH_BOUNDARIES = 5  # Walk to epoch 1259 (cross 5 boundaries).


def _label_hash(label: bytes) -> bytes:
    """Deterministic 32-byte label hash."""
    return hashlib.blake2b(label, digest_size=32).digest()


def _vrf(label: bytes) -> bytes:
    """Deterministic 64-byte VRF output."""
    return hashlib.blake2b(label, digest_size=64).digest()


def _initial_state() -> PraosState:
    """Initial PraosState at epoch 1254 with non-degenerate nonces.

    Mirrors the post-bootstrap shape: candidate/lab differ, evolving differs,
    last_epoch_block_nonce is set, so the FIRST tick produces a meaningful
    new epoch_nonce.
    """
    return PraosState(
        epoch_nonce=_label_hash(b"epoch-nonce-1254"),
        evolving_nonce=_label_hash(b"evolving-nonce-1254"),
        candidate_nonce=_label_hash(b"candidate-nonce-1254"),
        lab_nonce=_label_hash(b"lab-nonce-1254"),
        last_epoch_block_nonce=_label_hash(b"last-epoch-blk-1254"),
        current_epoch=START_EPOCH,
        epoch_length=EPOCH_LENGTH,
        security_param=SECURITY_PARAM,
        active_slot_coeff=ACTIVE_SLOT_COEFF,
        randomness_stabilisation_window=None,
    )


def _snapshot(state: PraosState) -> dict:
    """Capture relevant fields for diagnostic output."""
    return {
        "current_epoch": state.current_epoch,
        "epoch_nonce": state.epoch_nonce.hex(),
        "candidate_nonce": state.candidate_nonce.hex(),
        "evolving_nonce": state.evolving_nonce.hex(),
        "lab_nonce": state.lab_nonce.hex(),
        "last_epoch_block_nonce": state.last_epoch_block_nonce.hex(),
    }


def _format_snapshot_table(snapshots: list[dict]) -> str:
    """Render captured per-epoch state for diagnostic visibility."""
    lines = ["", "Per-epoch PraosState capture:"]
    for i, snap in enumerate(snapshots):
        lines.append(
            f"  [{i:2d}] epoch={snap['current_epoch']} "
            f"epoch_nonce={snap['epoch_nonce'][:16]}.. "
            f"candidate={snap['candidate_nonce'][:16]}.. "
            f"lab={snap['lab_nonce'][:16]}.. "
            f"lebn={snap['last_epoch_block_nonce'][:16]}.. "
            f"evolving={snap['evolving_nonce'][:16]}.."
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Test 1: back-to-back tick (isolated reproduction of the fixed point)
# ---------------------------------------------------------------------------


def test_tick_back_to_back_is_fixed_point() -> None:
    """``tick_praos_state`` called N times with no reupdate is a fixed point.

    This characterises the pure ``tick_praos_state`` function. Per Haskell
    ``tickChainDepState`` semantics it only updates ``epoch_nonce`` and
    ``last_epoch_block_nonce``; the other nonce fields rotate only inside
    ``reupdateChainDepState`` (per-block). So calling tick repeatedly with
    no block-applied step in between is REQUIRED to be a fixed point — the
    rotation depends on inputs that the tick itself does not change.

    Because this fixed-point property is real, the multi-epoch catch-up
    bug must NOT be addressed by mutating ``tick_praos_state``. The fix is
    in ``LedgerSeq.extend`` — call tick AT MOST ONCE per extend, matching
    Haskell.
    """
    state = _initial_state()
    snapshots: list[dict] = [_snapshot(state)]

    # 5 successive ticks with no intervening reupdate.
    current = state
    for boundary_index in range(NUM_EPOCH_BOUNDARIES):
        new_epoch = START_EPOCH + boundary_index + 1
        current = tick_praos_state(current, new_epoch)
        snapshots.append(_snapshot(current))

    diagnostic = _format_snapshot_table(snapshots)
    print(diagnostic)

    # The fixed point is reached AT tick #2 (not tick #1). Reasoning:
    #   - Tick #1 consumes the INITIAL last_epoch_block_nonce, but writes
    #     last_epoch_block_nonce := lab_nonce (which differs from the
    #     initial lebn). So tick #1's output lebn differs from input lebn.
    #   - Tick #2 consumes lebn = lab_nonce (set by tick #1) and writes
    #     lebn = lab_nonce again. From here on, lebn == lab_nonce on every
    #     pass, candidate carries over, and lab carries over, so every
    #     subsequent tick recomputes _combine(candidate, lab_nonce) over
    #     identical inputs.
    #
    # Therefore: tick #2 onwards must all be identical.
    post_init = snapshots[1:]  # post_init[0] is tick #1, post_init[1] is tick #2
    assert len(post_init) >= 2, "test needs at least 2 ticks"
    fixed = post_init[1]  # tick #2
    for i, snap in enumerate(post_init[2:], start=3):
        assert snap["epoch_nonce"] == fixed["epoch_nonce"], (
            f"Tick #{i} produced a different epoch_nonce than tick #2; "
            f"tick_praos_state no longer reaches a fixed point at tick #2. "
            f"This would mean tick rotates fields it must not touch.\n"
            f"{diagnostic}"
        )
        assert snap["candidate_nonce"] == fixed["candidate_nonce"]
        assert snap["lab_nonce"] == fixed["lab_nonce"]
        assert snap["evolving_nonce"] == fixed["evolving_nonce"]
        assert snap["last_epoch_block_nonce"] == fixed["last_epoch_block_nonce"]


# ---------------------------------------------------------------------------
# Test 2: LedgerSeq.extend across multiple epoch boundaries
# ---------------------------------------------------------------------------


def test_ledger_seq_extend_across_many_empty_epochs() -> None:
    """LedgerSeq.extend performs ONE tick across many empty epochs.

    Regression for the 1254 -> 1319 bootstrap catch-up. Before the fix,
    ``LedgerSeq.extend`` iterated ``tick_praos_state`` per epoch boundary,
    which collapses to a fixed point after the first iteration and silently
    froze the nonce. After the fix, ``extend()`` calls tick AT MOST ONCE —
    matching the Haskell ``tickChainDepState`` semantics, which evaluates
    ``isNewEpoch`` once and rotates fields once regardless of how many
    epoch boundaries the slot crosses.

    Assertions:
    1. ``extend()`` advances ``current_epoch`` to the slot's epoch.
    2. ``extend()`` produces the SAME ``epoch_nonce`` as ONE direct call
       to ``tick_praos_state`` to the final epoch — proving only one
       rotation occurred (not N).
    3. The resulting nonce is NOT the iterated-N-times nonce (i.e. we did
       NOT collapse to the buggy fixed point).
    """
    initial = _initial_state()
    seq = LedgerSeq(
        anchor_state=initial,
        anchor_hash=_label_hash(b"anchor-1254-tip"),
        max_rollback=compute_retention_window(SECURITY_PARAM),
    )

    final_epoch = START_EPOCH + NUM_EPOCH_BOUNDARIES
    final_slot = final_epoch * EPOCH_LENGTH + 17
    block_hash = _label_hash(b"first-block-after-catchup")
    prev_hash = _label_hash(b"prev-of-first-block-after-catchup")
    vrf_output = _vrf(b"vrf-first-block-after-catchup")

    extended = seq.extend(
        slot=final_slot,
        block_hash=block_hash,
        prev_hash=prev_hash,
        vrf_output=vrf_output,
    )
    tip = extended.tip_state()

    # Reference: ONE tick to the final epoch (Haskell semantics), then the
    # per-block reupdate that ``extend()`` runs at the end.
    one_tick_state = tick_praos_state(initial, final_epoch)
    expected_after_reupdate = reupdate_praos_state(
        one_tick_state,
        final_slot,
        block_hash,
        prev_hash,
        vrf_output,
    )

    # Anti-reference: the previous BUGGY path — iterate tick N times. If
    # extend()'s nonce ever matches this, the bug is back.
    iterated_state = initial
    for boundary_index in range(NUM_EPOCH_BOUNDARIES):
        iterated_state = tick_praos_state(
            iterated_state,
            START_EPOCH + boundary_index + 1,
        )

    print(
        f"\nLedgerSeq.extend tip after catch-up:"
        f"\n  current_epoch={tip.current_epoch}"
        f"\n  epoch_nonce={tip.epoch_nonce.hex()}"
        f"\nExpected (single tick, then reupdate):"
        f"\n  epoch_nonce={expected_after_reupdate.epoch_nonce.hex()}"
        f"\nBuggy iterated-tick reference:"
        f"\n  epoch_nonce={iterated_state.epoch_nonce.hex()}"
    )

    assert tip.current_epoch == final_epoch, (
        f"extend() did not advance current_epoch to {final_epoch}; got {tip.current_epoch}"
    )
    assert tip.epoch_nonce == expected_after_reupdate.epoch_nonce, (
        "extend() across many empty epochs produced an epoch_nonce that "
        "does NOT match a single Haskell-faithful tick. Got "
        f"{tip.epoch_nonce.hex()}, expected "
        f"{expected_after_reupdate.epoch_nonce.hex()}."
    )
    # The buggy iterated-tick path produces the second tick's frozen nonce.
    # The fixed path produces the first tick's nonce. They must differ.
    assert tip.epoch_nonce != iterated_state.epoch_nonce, (
        "extend() produced the same epoch_nonce as the buggy "
        "iterated-tick path — the freeze bug has regressed."
    )


# ---------------------------------------------------------------------------
# Test 3: Block-per-epoch is the working baseline
# ---------------------------------------------------------------------------


def test_one_block_per_epoch_does_not_freeze() -> None:
    """Sanity baseline: one block per epoch DOES produce distinct nonces.

    When there is a block (and therefore a ``reupdate_praos_state`` call)
    between every pair of ticks, the recurrence is NOT a fixed point
    because reupdate rotates evolving_nonce (and candidate_nonce while
    inside the stability window) so the next tick sees fresh inputs.

    This is the path the short-walk oracle-anchored runs took, which is
    why they worked.
    """
    initial = _initial_state()
    seq = LedgerSeq(
        anchor_state=initial,
        anchor_hash=_label_hash(b"anchor-1254-tip"),
        max_rollback=compute_retention_window(SECURITY_PARAM),
    )

    snapshots = [_snapshot(initial)]
    prev_hash = _label_hash(b"anchor-1254-tip")

    # One block per epoch, placed at a slot INSIDE the new epoch.
    # The stability window for these params is ceil(3*432/0.05) = 25_920
    # slots. Placing the block at slot epoch*86_400 + 100 keeps us inside
    # the stability window so reupdate also rotates candidate_nonce.
    for boundary_index in range(NUM_EPOCH_BOUNDARIES):
        new_epoch = START_EPOCH + boundary_index + 1
        slot = new_epoch * EPOCH_LENGTH + 100
        block_hash = _label_hash(f"block-epoch-{new_epoch}".encode())
        vrf_out = _vrf(f"vrf-epoch-{new_epoch}".encode())
        seq = seq.extend(
            slot=slot,
            block_hash=block_hash,
            prev_hash=prev_hash,
            vrf_output=vrf_out,
        )
        snapshots.append(_snapshot(seq.tip_state()))
        prev_hash = block_hash

    diagnostic = _format_snapshot_table(snapshots)
    print(diagnostic)

    nonces = [s["epoch_nonce"] for s in snapshots[1:]]
    duplicates = [
        (i, j, nonces[i])
        for i in range(len(nonces))
        for j in range(i + 1, len(nonces))
        if nonces[i] == nonces[j]
    ]
    assert not duplicates, (
        f"Baseline (block-per-epoch) also collapsed to a fixed point — "
        f"this is unexpected and means the bug is deeper than the "
        f"tick-only path.\n{diagnostic}"
    )
