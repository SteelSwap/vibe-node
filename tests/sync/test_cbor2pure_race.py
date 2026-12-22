"""Stress test: VNODE-416 Step 3 cbor2pure / asyncio race.

Since m7.1.1c the decodes go through ``legacy_cbor`` (the cbor2 6.x fork,
whose decoder keeps no module-level state); the test still guards the
synchronous bootstrap path.

The async ``iter_from`` generator yields control between blocks, and
other tasks running on the same loop call ``legacy_cbor.loads`` on
unrelated bytes. cbor2pure carries module-level decoder state, and
interleaved decodes corrupt that state, producing failures on blocks
that decode cleanly in isolation.

The Step 3 fix is to drive the bootstrap loop via the synchronous
``iter_from_blocking``: a plain ``for`` loop that never yields to the
event loop. This test concurrently runs:

1. A tight loop that stress-decodes synthetic CBOR with cbor2pure on
   the asyncio loop.
2. The bootstrap path itself (in an executor so we can still race
   against it from the main loop).

Under the old async path, stress task #1 corrupted bootstrap path #2's
decoder state and the resulting PraosState was non-deterministic. With
``iter_from_blocking`` the bootstrap result must be byte-identical to a
quiet run.
"""

from __future__ import annotations

import asyncio

import pytest

from vibe.cardano.serialization import legacy_cbor

# ---------------------------------------------------------------------------
# Test fixtures — a small in-memory ImmutableDB with synthetic blocks.
# ---------------------------------------------------------------------------


def _synthetic_cbor_blob(slot: int) -> bytes:
    """Build a CBOR blob that looks like a Byron block envelope.

    A 0x82 0x00 header makes ``bootstrap_praos_nonce_from_immutabledb``
    treat the block as Byron and skip cleanly at the byte-level Byron
    detection step — but the bytes are still decodable CBOR, so other
    stress tasks calling ``legacy_cbor.loads`` see real work. This lets us
    stress the decoder without requiring real Praos headers.
    """
    # [0, <int>] — a 2-element CBOR array, era tag 0 (Byron), payload is
    # the slot number. legacy_cbor.loads will return a real Python list.
    return b"\x82\x00" + legacy_cbor.dumps(slot)


def _hash(seed: int) -> bytes:
    return seed.to_bytes(4, "big").rjust(32, b"\xaa")


async def _populate_db(db, n_blocks: int) -> None:
    """Append ``n_blocks`` synthetic Byron-shaped blocks at evenly
    spaced slots.
    """
    for i in range(n_blocks):
        slot = (i + 1) * 20  # 20 slots / Byron block
        body = _synthetic_cbor_blob(slot)
        await db.append_block(slot, _hash(slot), body)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _stress_cbor(stop_event: asyncio.Event, n_iters_target: int) -> int:
    """Burn CPU calling legacy_cbor.loads in a tight loop until the stop event
    is set or we've done ``n_iters_target`` decodes. Returns the count
    of decodes that ran without raising.
    """
    payloads = [legacy_cbor.dumps([i, b"\xff" * 32, [1, 2, 3]]) for i in range(64)]
    ok = 0
    while not stop_event.is_set() and ok < n_iters_target:
        for p in payloads:
            try:
                legacy_cbor.loads(p)
                ok += 1
            except Exception:
                # cbor2 should not raise on these payloads; if it does
                # that's information for the test (race signature).
                pass
            if ok >= n_iters_target:
                break
        # Yield to the loop so the bootstrap task gets a chance.
        await asyncio.sleep(0)
    return ok


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


async def test_bootstrap_under_concurrent_cbor_stress(tmp_path):
    """Run the ImmutableDB bootstrap concurrently with three tight
    legacy_cbor.loads loops on the same event loop. With iter_from_blocking
    the bootstrap must:
      * Not raise.
      * Return a PraosState (epoch >= 0).
      * Produce the SAME epoch_nonce as a quiet (no-stress) run.

    Under the old async iter_from path, the concurrent stress would
    corrupt cbor2pure decoder state and the bootstrap would either
    raise or return a different nonce. Step 3 eliminates the race.
    """
    from vibe.cardano.storage.immutable import ImmutableDB
    from vibe.cardano.sync.mithril import (
        bootstrap_praos_nonce_from_immutabledb,
    )

    db = ImmutableDB(base_dir=tmp_path / "imm", epoch_size=10_000)
    await _populate_db(db, n_blocks=200)

    genesis_hash = b"\x01" * 32
    epoch_length = 86_400
    security_param = 432
    active_slot_coeff = 0.05

    # Quiet baseline — establish the expected nonce.
    baseline = await bootstrap_praos_nonce_from_immutabledb(
        immutable_db=db,
        genesis_hash=genesis_hash,
        epoch_length=epoch_length,
        security_param=security_param,
        active_slot_coeff=active_slot_coeff,
    )

    # Now run again with three concurrent cbor2 stress tasks.
    stop = asyncio.Event()
    stress_tasks = [
        asyncio.create_task(_stress_cbor(stop, n_iters_target=5_000)) for _ in range(3)
    ]

    try:
        result = await bootstrap_praos_nonce_from_immutabledb(
            immutable_db=db,
            genesis_hash=genesis_hash,
            epoch_length=epoch_length,
            security_param=security_param,
            active_slot_coeff=active_slot_coeff,
        )
    finally:
        stop.set()
        # Drain the stress tasks; ignore their return values.
        await asyncio.gather(*stress_tasks, return_exceptions=True)

    # The bootstrap must produce a stable result regardless of
    # whatever the concurrent stress tasks did.
    assert result.epoch_nonce == baseline.epoch_nonce, (
        "Bootstrap nonce diverged under concurrent cbor2 stress; "
        f"baseline={baseline.epoch_nonce.hex()} "
        f"stressed={result.epoch_nonce.hex()}"
    )
    assert result.current_epoch == baseline.current_epoch
    assert result.evolving_nonce == baseline.evolving_nonce
    assert result.candidate_nonce == baseline.candidate_nonce


async def test_bootstrap_does_not_swallow_decode_errors(tmp_path):
    """If a non-Byron block fails to decode, the bootstrap MUST raise
    RuntimeError, NOT silently skip it.

    Pre-Step-3 behavior: ``skipped_decode`` counter incremented and the
    function returned a successful (but incorrect) PraosState.
    Post-Step-3 behavior: the function raises with full context.
    """
    from vibe.cardano.storage.immutable import ImmutableDB
    from vibe.cardano.sync.mithril import (
        bootstrap_praos_nonce_from_immutabledb,
    )

    db = ImmutableDB(base_dir=tmp_path / "imm", epoch_size=10_000)

    # Insert one valid-looking Byron block (so the loop runs at least
    # once) followed by an outright corrupt non-Byron block. Byron uses
    # the leading-byte hint 0x82 0x00, so we'll use 0x82 0x06 (Babbage)
    # to force the decode path and a deliberately broken payload.
    await db.append_block(20, _hash(20), _synthetic_cbor_blob(20))
    await db.append_block(
        40,
        _hash(40),
        b"\x82\x06" + b"\xff" * 8,  # Babbage header marker + garbage
    )

    with pytest.raises(RuntimeError) as ei:
        await bootstrap_praos_nonce_from_immutabledb(
            immutable_db=db,
            genesis_hash=b"\x01" * 32,
            epoch_length=86_400,
            security_param=432,
            active_slot_coeff=0.05,
        )

    msg = str(ei.value)
    assert "header decode failed" in msg or "VRF output length" in msg or "Skipped" in msg, (
        f"unexpected RuntimeError text: {msg!r}"
    )
