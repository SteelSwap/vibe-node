"""Regression tests for the era handling of ``bootstrap_praos_nonce``.

Since M7.2.7 the bootstrap streams the Haskell-format ImmutableDB opened in
place (``stream_all``, ImmutableDB/API.hs). These tests put synthetic
blocks of every Shelley-based era into a real ImmutableDB in memory and pin
the era-aware behaviour proven against the Koios oracle:

1. **Era-aware Praos nonce hash**, a THREE-WAY branch on the era tag:

   * ``era_tag in [2, 3, 4, 5]`` (Shelley/Allegra/Mary/Alonzo, TPraos):
     ``hashlib.blake2b(vrf_output, digest_size=32).digest()``, the raw
     Blake2b digest of the VRF output. Source-of-record:
     ``vendor/cardano-ledger/libs/cardano-protocol-tpraos/`` (mkSeed).
   * ``era_tag == 6`` (Babbage, Praos): ``vrf_nonce_value(vrf_output)``.
     Source-of-record:
     ``vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:574-578``
     (``mkNonceFromOutputVRF``).
   * ``era_tag >= 7`` (Conway, Praos): ``vrf_nonce_value(vrf_output)``.

   The earlier "collapse to uniform ``vrf_nonce_value``" patch produced a
   wrong epoch 1254 nonce (``2f59829e...``); the era-aware branch produces
   the Koios-matching ``25f66abf...`` (pinned against a real preview
   database in ``tests/test_mithril_nonce.py``).

2. **Stability window stays era-aware.** Conway (era_tag >= 7) uses
   ceil(4k/f); every earlier era uses ceil(3k/f).

3. **Cache freshness guard (PERSIST_VERSION bump).** ``PraosState.load``
   must auto-discard v3 caches.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math

import cbor2
import pytest

from vibe.cardano.consensus.praos_state import (
    PraosState,
    _combine,
    genesis_praos_state,
)
from vibe.cardano.crypto.vrf import vrf_nonce_value
from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block
from vibe.cardano.sync.mithril import bootstrap_praos_nonce
from vibe.cardano.testing.chain_blocks import open_immutable_db

GENESIS_HASH = b"\xab" * 32
EPOCH_LENGTH = 432_000  # mainnet-style
SECURITY_PARAM = 2_160
ACTIVE_SLOT_COEFF = 0.05
WINDOW_3KF = math.ceil(3 * SECURITY_PARAM / ACTIVE_SLOT_COEFF)
WINDOW_4KF = math.ceil(4 * SECURITY_PARAM / ACTIVE_SLOT_COEFF)


# ---------------------------------------------------------------------------
# Synthetic per-era blocks
# ---------------------------------------------------------------------------


def era_block(
    era_tag: int, slot: int, block_no: int, prev_hash: bytes | None, vrf: bytes | None
) -> bytes:
    """A disk block ``[era_tag, block]`` of a Shelley-based era with the
    nonce VRF output ``vrf``.

    TPraos (tags 2-5): the 15-field header body with two VRF certificates
    (``nonce_vrf`` at index 5, ``leader_vrf`` at 6). Praos (tags 6+): the
    10-field header body with the single ``vrf_result`` at index 5
    (shelley.cddl / babbage.cddl / conway.cddl ``header_body``). Alonzo and
    later blocks carry the fifth ``invalid_transactions`` element.
    """
    if era_tag <= 5:
        body: list[object] = [
            block_no,
            slot,
            prev_hash,
            b"i" * 32,
            b"v" * 32,
            [vrf, b"p" * 80],
            [b"l" * 64, b"q" * 80],
            0,
            b"b" * 32,
            b"h" * 32,
            0,
            0,
            b"s" * 64,
            era_tag,
            0,
        ]
    else:
        body = [
            block_no,
            slot,
            prev_hash,
            b"i" * 32,
            b"v" * 32,
            [vrf, b"p" * 80],
            0,
            b"b" * 32,
            [b"h" * 32, 0, 0, b"s" * 64],
            [era_tag + 2, 0],
        ]
    parts: list[object] = [[body, b"k" * 448], [], [], {}]
    if era_tag >= 5:
        parts.append([])
    return cbor2.dumps([era_tag, parts])


def db_with(blocks: list[tuple[int, int, bytes | None]]):
    """An in-memory ImmutableDB holding one block per ``(era_tag, slot,
    vrf)``, chained, numbered from 1.
    """
    db = open_immutable_db(chunk_size=1000)
    prev: bytes | None = None
    for i, (era_tag, slot, vrf) in enumerate(blocks):
        blk = decode_cardano_disk_block(era_block(era_tag, slot, i + 1, prev, vrf))
        db.append_block(blk)
        prev = blk.header.hash
    return db


def bootstrap(db, **kw):
    return bootstrap_praos_nonce(
        immutable_db=db,
        genesis_hash=GENESIS_HASH,
        epoch_length=EPOCH_LENGTH,
        security_param=SECURITY_PARAM,
        active_slot_coeff=ACTIVE_SLOT_COEFF,
        **kw,
    )


def expected_seed(era_tag: int, vrf_output: bytes) -> bytes:
    """The nonce seed the bootstrap must feed into ``_combine``."""
    if era_tag <= 5:
        return hashlib.blake2b(vrf_output, digest_size=32).digest()
    return vrf_nonce_value(vrf_output)


def genesis_evolving() -> bytes:
    return genesis_praos_state(
        GENESIS_HASH, EPOCH_LENGTH, SECURITY_PARAM, ACTIVE_SLOT_COEFF
    ).evolving_nonce


# ---------------------------------------------------------------------------
# Test 1 — era-aware hash across the Praos spectrum
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("era_tag", [2, 3, 4, 5, 6, 7])
def test_era_aware_hash_branching(era_tag: int) -> None:
    """Each era hashes via its own function, and the other branch's seed
    does NOT give the observed nonce (no silent collapse to uniform).
    """
    vrf = bytes([era_tag]) * 64
    db = db_with([(era_tag, 1, vrf)])
    state = bootstrap(db)
    db.close_db()

    seed0 = genesis_evolving()
    assert state.evolving_nonce == _combine(seed0, expected_seed(era_tag, vrf))
    if era_tag <= 5:
        wrong = _combine(seed0, vrf_nonce_value(vrf))
    else:
        wrong = _combine(seed0, hashlib.blake2b(vrf, digest_size=32).digest())
    assert state.evolving_nonce != wrong


# ---------------------------------------------------------------------------
# Test 2 — stability window stays era-aware
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("era_tag", "window"), [(5, WINDOW_3KF), (6, WINDOW_3KF), (7, WINDOW_4KF)]
)
def test_window_is_era_aware(era_tag: int, window: int) -> None:
    """Conway (era>=7) gives ceil(4k/f); earlier eras ceil(3k/f)."""
    db = db_with([(era_tag, 1, bytes([era_tag]) * 64)])
    assert bootstrap(db).randomness_stabilisation_window == window
    db.close_db()


# ---------------------------------------------------------------------------
# Test 3 — multi-era walk produces byte-equivalent nonce
# ---------------------------------------------------------------------------


def test_walk_all_eras_byte_for_byte() -> None:
    """One block per Shelley-based era, all in epoch 0: the final
    ``evolving_nonce`` equals the hand-computed era-aware fold, the
    ``lab_nonce`` is the tip's predecessor, and the window is Conway's.
    """
    blocks: list[tuple[int, int, bytes | None]] = [
        (tag, idx + 1, bytes([tag]) * 64) for idx, tag in enumerate((2, 3, 4, 5, 6, 7))
    ]
    db = db_with(blocks)
    state = bootstrap(db)
    db.close_db()

    evolving = genesis_evolving()
    for tag, _slot, vrf in blocks:
        assert vrf is not None
        evolving = _combine(evolving, expected_seed(tag, vrf))
    assert state.evolving_nonce == evolving
    assert state.candidate_nonce == evolving
    assert state.randomness_stabilisation_window == WINDOW_4KF


def test_epoch_ticks_and_stop_at_epoch() -> None:
    """Blocks in epochs 0, 1 and 3: every intermediate epoch is ticked, and
    ``stop_at_epoch`` returns the state as soon as that epoch is entered,
    before the block that crossed into it.
    """
    blocks: list[tuple[int, int, bytes | None]] = [
        (7, 10, b"\x01" * 64),
        (7, EPOCH_LENGTH + 10, b"\x02" * 64),
        (7, 3 * EPOCH_LENGTH + 10, b"\x03" * 64),
    ]
    db = db_with(blocks)
    full = bootstrap(db)
    stopped = bootstrap(db, stop_at_epoch=1)
    db.close_db()
    assert full.current_epoch == 3
    assert stopped.current_epoch == 1
    # Epoch 1 was entered with only the first block folded in.
    assert stopped.evolving_nonce == _combine(genesis_evolving(), vrf_nonce_value(b"\x01" * 64))


def test_byron_free_empty_db_is_genesis() -> None:
    """An empty ImmutableDB gives the genesis state."""
    db = open_immutable_db()
    state = bootstrap(db)
    db.close_db()
    assert state == genesis_praos_state(
        GENESIS_HASH, EPOCH_LENGTH, SECURITY_PARAM, ACTIVE_SLOT_COEFF
    )


def test_header_without_vrf_output_aborts() -> None:
    """A non-Byron header without a 64-byte VRF output stops the bootstrap
    with ``RuntimeError`` instead of being skipped (VNODE-416 Step 3).
    """
    # An empty output: Haskell's decoder reads it (OutputVRF is any byte
    # string), where a null in its place fails the block's decode (VNODE-763).
    db = db_with([(7, 1, b"\x01" * 64), (7, 2, b"")])
    with pytest.raises(RuntimeError, match="header decode failed at slot=2"):
        bootstrap(db)
    db.close_db()


# ---------------------------------------------------------------------------
# Test 4 — PERSIST_VERSION bump auto-discards stale v3 caches
# ---------------------------------------------------------------------------


def test_v3_cache_is_auto_discarded_after_version_bump(tmp_path) -> None:
    """``PraosState.load`` returns ``None`` for any v3 cache so the boot
    path falls through to the ImmutableDB bootstrap.
    """
    assert PraosState.PERSIST_VERSION >= 4, (
        "PERSIST_VERSION must be >= 4 to invalidate pre-fix v3 caches"
    )

    cache_path = tmp_path / PraosState.PERSIST_FILENAME
    cache_path.write_text(
        json.dumps(
            {
                "version": 3,
                "source": "computed",
                "epoch_nonce": "11" * 32,
                "evolving_nonce": "22" * 32,
                "candidate_nonce": "33" * 32,
                "lab_nonce": "44" * 32,
                "last_epoch_block_nonce": "55" * 32,
                "current_epoch": 100,
                "epoch_length": EPOCH_LENGTH,
                "security_param": SECURITY_PARAM,
                "active_slot_coeff": ACTIVE_SLOT_COEFF,
                "randomness_stabilisation_window": 129_600,
            }
        )
    )
    assert PraosState.load(cache_path) is None


def test_current_version_cache_round_trips(tmp_path) -> None:
    """A cache written by the current ``save()`` round-trips."""
    state = genesis_praos_state(GENESIS_HASH, EPOCH_LENGTH, SECURITY_PARAM, ACTIVE_SLOT_COEFF)
    cache_path = tmp_path / PraosState.PERSIST_FILENAME
    state.save(cache_path)

    loaded = PraosState.load(cache_path)
    assert loaded is not None, "save() must produce a cache file that load() accepts"
    assert loaded.epoch_nonce == state.epoch_nonce
    assert loaded.evolving_nonce == state.evolving_nonce
    assert loaded.candidate_nonce == state.candidate_nonce


# ---------------------------------------------------------------------------
# Test 5 — completion log surfaces the ImmutableDB tip
# ---------------------------------------------------------------------------


def test_completion_log_includes_immutable_db_tip(caplog: pytest.LogCaptureFixture) -> None:
    """The completion log names the ImmutableDB tip and a zero skip count:
    the signals operators use to see that the walked epoch lags the live
    tip, and that no header was dropped.
    """
    caplog.set_level(logging.INFO, logger="vibe.cardano.sync.mithril")
    db = db_with([(7, 1, b"\x07" * 64), (7, 99_999, b"\x08" * 64)])
    bootstrap(db)
    db.close_db()

    lines = [
        r.getMessage() for r in caplog.records if "Nonce bootstrap complete" in r.getMessage()
    ]
    assert lines, "bootstrap completion log was not emitted"
    assert any("ImmutableDB tip slot 99999" in line for line in lines), lines
    assert all("skipped_decode=0" in line for line in lines), lines
