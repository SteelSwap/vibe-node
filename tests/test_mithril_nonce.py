"""Test nonce bootstrap from Mithril snapshot against Koios reference values.

Requires the Mithril snapshot volume to be mounted at the path below.
Skip if not available (CI won't have it).
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest

MITHRIL_IMMUTABLE = Path("/mithril/db/immutable")
# Also check host path via Docker volume mount
HOST_MITHRIL = os.environ.get("MITHRIL_SNAPSHOT_PATH")
if HOST_MITHRIL:
    MITHRIL_IMMUTABLE = Path(HOST_MITHRIL) / "immutable"

# Skip the snapshot-backed assertions if the fixture is not mounted.
# We keep importing the bootstrap helpers unconditionally so that the
# call-shape regression tests below still run on CI.
_HAS_SNAPSHOT = MITHRIL_IMMUTABLE.exists()

# Reference epoch nonces from Koios (preview network)
# https://preview.koios.rest/api/v1/epoch_params?_epoch_no=N
KOIOS_REFERENCE_NONCES = {
    1: "28935f0078dcf3a51a55e9e6b0e93c67ddd3d6edad9d66f4b50bd38b56d08a0b",
    2: "d7839611b424d2df71a576e09642e005ce22a80f3a39d33cde844d1d7373f1ac",
    3: "21676ea41e877705d7ae925cdada5b668072ec986bf77e0188427b39d05a4ff7",
    4: "7592a2c31c22eadea60322f28867550a30f28aa07b1832446b496bbfca542603",
    5: "e4844fc215c6c17e58561153088f74faba723cd96aeefd4099b479bbbb21e4cd",
    10: "01113c93dc9c6026c018db2fc7f4c2875fb518be9ecb8ea21f718262521bedeb",
}

# Preview genesis parameters
GENESIS_HASH = bytes.fromhex("363498d1024f84bb39d3fa9593ce391483cb40d479b87233f868d6e57c3a400d")
EPOCH_LENGTH = 86400
SECURITY_PARAM = 432
ACTIVE_SLOT_COEFF = 0.05


# --------------------------------------------------------------------------
# Snapshot-backed regression tests
# --------------------------------------------------------------------------


@pytest.mark.skipif(not _HAS_SNAPSHOT, reason="Mithril snapshot not available")
def test_nonce_epoch_1():
    """Verify epoch 1 nonce matches Koios."""
    _check_nonce_at_epoch(1)


@pytest.mark.skipif(not _HAS_SNAPSHOT, reason="Mithril snapshot not available")
def test_nonce_epoch_2():
    """Verify epoch 2 nonce matches Koios."""
    _check_nonce_at_epoch(2)


@pytest.mark.skipif(not _HAS_SNAPSHOT, reason="Mithril snapshot not available")
def test_nonce_epoch_5():
    """Verify epoch 5 nonce matches Koios (Babbage transition)."""
    _check_nonce_at_epoch(5)


@pytest.mark.skipif(not _HAS_SNAPSHOT, reason="Mithril snapshot not available")
def test_nonce_epoch_10():
    """Verify epoch 10 nonce matches Koios."""
    _check_nonce_at_epoch(10)


@pytest.mark.skipif(not _HAS_SNAPSHOT, reason="Mithril snapshot not available")
def test_bootstrap_no_decode_skips(caplog):
    """VNODE-416 Step 3 — under iter_from_blocking the bootstrap must
    NOT silently skip any blocks.

    Prior behavior (async iter_from): ~4,985 of 4.3M blocks were
    dropped due to cbor2pure module-state corruption from asyncio
    task interleaving, and the function returned a successful
    PraosState with ``skipped_decode > 0`` and a warning log.

    Post-Step-3 behavior: any non-Byron decode failure raises
    RuntimeError, and the final summary line reports
    ``skipped_decode=0``. We assert both: the bootstrap completes
    and the summary log shows zero skips.
    """
    from vibe.cardano.sync.mithril import bootstrap_praos_nonce

    caplog.set_level(logging.INFO, logger="vibe.cardano.sync.mithril")

    # Run a short bootstrap (epoch 2 is enough to exercise the loop
    # past genesis without taking forever on CI).
    state = bootstrap_praos_nonce(
        immutable_dir=MITHRIL_IMMUTABLE,
        genesis_hash=GENESIS_HASH,
        epoch_length=EPOCH_LENGTH,
        security_param=SECURITY_PARAM,
        active_slot_coeff=ACTIVE_SLOT_COEFF,
        stop_at_epoch=2,
    )
    assert state.current_epoch >= 2

    # The bootstrap completion log MUST include ``skipped_decode=0``.
    # If it ever reports a non-zero value the helper would itself
    # have raised, but we double-check here to catch any future drift.
    matching = [
        rec
        for rec in caplog.records
        if "Nonce bootstrap complete" in rec.getMessage()
        or "Nonce bootstrap (ImmutableDB) complete" in rec.getMessage()
    ]
    assert matching, "Did not observe a bootstrap completion log line"
    for rec in matching:
        assert "skipped_decode=0" in rec.getMessage(), (
            f"Bootstrap reported a non-zero skip count: {rec.getMessage()!r}"
        )


def _check_nonce_at_epoch(target_epoch: int) -> None:
    from vibe.cardano.sync.mithril import bootstrap_praos_nonce

    state = bootstrap_praos_nonce(
        immutable_dir=MITHRIL_IMMUTABLE,
        genesis_hash=GENESIS_HASH,
        epoch_length=EPOCH_LENGTH,
        security_param=SECURITY_PARAM,
        active_slot_coeff=ACTIVE_SLOT_COEFF,
        stop_at_epoch=target_epoch,
    )

    expected = KOIOS_REFERENCE_NONCES[target_epoch]
    actual = state.epoch_nonce.hex()
    assert actual == expected, (
        f"Epoch {target_epoch} nonce mismatch:\n"
        f"  expected: {expected}\n"
        f"  actual:   {actual}\n"
        f"  epoch:    {state.current_epoch}"
    )


# --------------------------------------------------------------------------
# Call-shape regression test (runs without a Mithril snapshot fixture)
# --------------------------------------------------------------------------


def test_bootstrap_uses_iter_from_blocking():
    """VNODE-416 Step 3 — the ImmutableDB-backed bootstrap path must
    drive iteration through ``iter_from_blocking`` (sync), NOT the
    async ``iter_from`` generator.

    This is a static-source assertion so it runs on any CI machine
    even without the Mithril fixture. If a future refactor reintroduces
    the async generator, this test will fail and force a re-review.
    """
    from vibe.cardano.sync import mithril

    src = Path(mithril.__file__).read_text()

    # The async-iteration form must not appear inside the ImmutableDB
    # bootstrap path. Spot-check both the substring and the literal
    # pre-collect call.
    bootstrap_idx = src.index("def bootstrap_praos_nonce_from_immutabledb")
    body = src[bootstrap_idx : bootstrap_idx + 6000]
    assert "iter_from_blocking" in body, (
        "bootstrap_praos_nonce_from_immutabledb no longer calls "
        "iter_from_blocking — Step 3 race fix may have regressed."
    )
    assert "async for" not in body, (
        "bootstrap_praos_nonce_from_immutabledb still contains an "
        "`async for` loop — Step 3 race fix has regressed."
    )
