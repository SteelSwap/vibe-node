"""Stress test: VNODE-416 Step 3 cbor2pure / asyncio race.

Since m7.1.1c the decodes go through ``legacy_cbor`` (the cbor2 6.x fork,
whose decoder keeps no module-level state), and since M7.2.7 the nonce
bootstrap is a plain synchronous loop over the Haskell-format ImmutableDB's
``stream`` iterator: it never yields to the event loop. These tests still
guard that path.

The old async ``iter_from`` generator yielded control between blocks while
other tasks on the same loop called ``legacy_cbor.loads`` on unrelated
bytes; with cbor2pure's module-level decoder state, interleaved decodes
corrupted blocks that decode cleanly in isolation. Here the bootstrap runs
in an executor thread while three tight decode loops run on the event
loop, and its result must be byte-identical to a quiet run.
"""

from __future__ import annotations

import asyncio

import pytest

from vibe.cardano.serialization import legacy_cbor
from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block
from vibe.cardano.sync.mithril import bootstrap_praos_nonce
from vibe.cardano.testing.chain_blocks import open_immutable_db, synth_block, synth_chain

GENESIS_HASH = b"\x01" * 32
EPOCH_LENGTH = 86_400
SECURITY_PARAM = 432
ACTIVE_SLOT_COEFF = 0.05


def _bootstrap(db):
    return bootstrap_praos_nonce(
        immutable_db=db,
        genesis_hash=GENESIS_HASH,
        epoch_length=EPOCH_LENGTH,
        security_param=SECURITY_PARAM,
        active_slot_coeff=ACTIVE_SLOT_COEFF,
    )


async def _stress_cbor(stop_event: asyncio.Event, n_iters_target: int) -> int:
    """Call legacy_cbor.loads in a tight loop until the stop event is set or
    ``n_iters_target`` decodes ran. Returns the count of clean decodes.
    """
    payloads = [legacy_cbor.dumps([i, b"\xff" * 32, [1, 2, 3]]) for i in range(64)]
    ok = 0
    while not stop_event.is_set() and ok < n_iters_target:
        for p in payloads:
            try:
                legacy_cbor.loads(p)
                ok += 1
            except Exception:
                pass
            if ok >= n_iters_target:
                break
        await asyncio.sleep(0)
    return ok


async def test_bootstrap_under_concurrent_cbor_stress():
    """200 Conway blocks over three epochs, bootstrapped quietly and then
    under three concurrent decode loops: the same state both times.
    """
    db = open_immutable_db(chunk_size=10_000)
    for blk in synth_chain(200, slot_step=1_500):
        db.append_block(decode_cardano_disk_block(blk.raw))

    baseline = _bootstrap(db)
    assert baseline.current_epoch == 3

    stop = asyncio.Event()
    stress_tasks = [
        asyncio.create_task(_stress_cbor(stop, n_iters_target=5_000)) for _ in range(3)
    ]
    try:
        result = await asyncio.get_running_loop().run_in_executor(None, _bootstrap, db)
    finally:
        stop.set()
        await asyncio.gather(*stress_tasks, return_exceptions=True)
    db.close_db()

    assert result == baseline, (
        "Bootstrap nonce diverged under concurrent cbor2 stress; "
        f"baseline={baseline.epoch_nonce.hex()} stressed={result.epoch_nonce.hex()}"
    )


async def test_bootstrap_does_not_swallow_decode_errors():
    """A non-Byron header that does not give a VRF output makes the
    bootstrap raise ``RuntimeError``, NOT skip it.

    Pre-Step-3 behaviour: a ``skipped_decode`` counter was incremented and
    the function returned a successful (but incorrect) PraosState.
    """
    db = open_immutable_db()
    (first,) = synth_chain(1)
    db.append_block(decode_cardano_disk_block(first.raw))
    # A Conway header whose vrf_result output is null.
    broken = synth_block(2, 2, first.hash, vrf_output=b"")
    db.append_block(decode_cardano_disk_block(broken.raw))

    with pytest.raises(RuntimeError, match="header decode failed"):
        _bootstrap(db)
    db.close_db()
