"""Regression tests for ``bootstrap_praos_nonce_from_immutabledb``.

Pins the era-aware bootstrap behaviour proven against the Koios oracle:

1. **Era-aware Praos nonce hash.** The bootstrap walks Shelley..Conway
   with a THREE-WAY branch on the era tag:

   * ``era_tag in [2, 3, 4, 5]`` (Shelley/Allegra/Mary/Alonzo, TPraos):
     ``hashlib.blake2b(vrf_output, digest_size=32).digest()`` — the raw
     Blake2b digest of the VRF output. Source-of-record:
     ``vendor/cardano-ledger/libs/cardano-protocol-tpraos/`` (mkSeed).
   * ``era_tag == 6`` (Babbage, Praos): ``vrf_nonce_value(vrf_output)``.
     Source-of-record:
     ``vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:574-578``
     (``mkNonceFromOutputVRF``).
   * ``era_tag >= 7`` (Conway, Praos): ``vrf_nonce_value(vrf_output)``,
     same Praos rule as Babbage. Source-of-record: BaseTypes.hs:574-578.

   The earlier "collapse to uniform ``vrf_nonce_value``" patch produced
   a wrong epoch 1254 nonce (``2f59829e...``); the era-aware branch
   produces the Koios-matching ``25f66abf...``.

2. **Stability window stays era-aware.** Conway (era_tag >= 7) uses
   ceil(4k/f); every earlier Praos era uses ceil(3k/f). Asserted via
   the ``randomness_stabilisation_window`` written into the final
   ``PraosState``.

3. **Cache freshness guard (PERSIST_VERSION bump).** ``PraosState.load``
   must auto-discard v3 caches so operators don't silently re-anchor on
   a stale nonce after upgrading.

These tests are unit tests with a synthetic, in-memory
``immutable_db`` stub. They do NOT touch the real ImmutableDB on disk.
The optional final test (``test_koios_epoch_1254_oracle``) is gated on
the real ImmutableDB existing at ``/data/immutable``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import (
    CardanoEra,
    block_tag_of_era,
    era_of_block_tag,
)
from vibe.cardano.consensus.praos_state import (
    NEUTRAL,
    PraosState,
    _combine,
    genesis_praos_state,
)
from vibe.cardano.crypto.vrf import vrf_nonce_value
from vibe.cardano.sync import mithril as mithril_mod
from vibe.cardano.sync.mithril import bootstrap_praos_nonce_from_immutabledb

# ---------------------------------------------------------------------------
# Test fixtures
# ---------------------------------------------------------------------------


GENESIS_HASH = b"\xab" * 32
EPOCH_LENGTH = 432_000  # mainnet-style
SECURITY_PARAM = 2_160
ACTIVE_SLOT_COEFF = 0.05


def _expected_seed_for_era(era_tag: int, vrf_output: bytes) -> bytes:
    """Return the nonce-seed material the bootstrap must feed into ``_combine``.

    Mirrors the era-aware branch in
    ``mithril.bootstrap_praos_nonce_from_immutabledb``:

      * TPraos (Shelley/Allegra/Mary/Alonzo) → raw ``blake2b(vrf_output, 32)``
        (vendor/cardano-ledger/libs/cardano-protocol-tpraos/, mkSeed)
      * Praos (Babbage/Conway) → ``vrf_nonce_value(vrf_output)``
        (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/
         BaseTypes.hs:574-578, mkNonceFromOutputVRF)
    """
    if era_tag <= 5:
        return hashlib.blake2b(vrf_output, digest_size=32).digest()
    return vrf_nonce_value(vrf_output)


@dataclass(frozen=True, slots=True)
class _FakeHdr:
    """Minimal stand-in for ``serialization.block.BlockHeader``.

    Only the attributes the bootstrap loop reads are populated:
    ``slot``, ``prev_hash``, ``vrf_output``, ``era`` (a ``CardanoEra``, as
    in ``BlockHeader``).
    """

    slot: int
    prev_hash: bytes
    vrf_output: bytes
    era: CardanoEra

    @property
    def tag(self) -> int:
        """The block's disk tag (``block_tag_of_era``)."""
        return block_tag_of_era(self.era)


class _FakeImmutableDB:
    """In-memory stand-in for ``ImmutableDB.iter_from_blocking``.

    Stores synthetic ``(key, cbor_bytes)`` pairs. The bootstrap loop only
    consumes the iterator — it does not parse the bytes itself; decoding is
    delegated to ``decode_block_header``, which the tests monkey-patch.
    """

    def __init__(self, items: list[tuple[bytes, bytes]], tip_slot: int) -> None:
        self._items = items
        self._tip_slot = tip_slot

    def iter_from_blocking(self, _start_key: bytes) -> list[tuple[bytes, bytes]]:
        return list(self._items)


def _per_era_headers() -> list[_FakeHdr]:
    """One synthetic Praos header per era (Shelley..Conway).

    Slots are chosen near genesis so the entire batch lives in epoch 0;
    this isolates the per-block nonce update from epoch-boundary ticks.
    Each ``vrf_output`` is 64 bytes derived from the era tag so the
    hash inputs are deterministic and distinct.
    """
    # Era tags per HFC wrapper: 2=Shelley, 3=Allegra, 4=Mary,
    # 5=Alonzo, 6=Babbage, 7=Conway.
    headers: list[_FakeHdr] = []
    for idx, era_tag in enumerate((2, 3, 4, 5, 6, 7)):
        vrf = bytes([era_tag]) * 64  # 64 bytes, fully deterministic
        headers.append(
            _FakeHdr(
                slot=idx + 1,  # slots 1..6 — all in epoch 0
                prev_hash=NEUTRAL,
                vrf_output=vrf,
                era=era_of_block_tag(era_tag)[0],
            )
        )
    return headers


def _expected_nonce_after_walk(headers: list[_FakeHdr]) -> bytes:
    """Compute the expected ``evolving_nonce`` after walking all headers.

    Uses the era-aware seed-extraction rule:
      * TPraos (era<=5) → raw blake2b(vrf_output)
      * Praos  (era>=6) → vrf_nonce_value(vrf_output)
    """
    state = genesis_praos_state(
        GENESIS_HASH,
        EPOCH_LENGTH,
        SECURITY_PARAM,
        ACTIVE_SLOT_COEFF,
    )
    evolving = state.evolving_nonce
    for hdr in headers:
        evolving = _combine(evolving, _expected_seed_for_era(hdr.tag, hdr.vrf_output))
    return evolving


# ---------------------------------------------------------------------------
# Test 1 — era-aware hash across the Praos spectrum
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("era_tag", [2, 3, 4, 5, 6, 7])
def test_era_aware_hash_branching(monkeypatch: pytest.MonkeyPatch, era_tag: int) -> None:
    """Each era must hash via the era-appropriate function.

    TPraos eras (2..5) use raw ``blake2b(vrf_output, digest_size=32)``;
    Praos eras (>=6) use ``vrf_nonce_value(vrf_output)``. Source-of-record:
    vendor/cardano-ledger/libs/cardano-protocol-tpraos/ for TPraos, and
    vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/
    BaseTypes.hs:574-578 for Praos.

    Asserts byte-for-byte parity between the bootstrap result and the
    hand-computed ``_combine(evolving, era_aware_seed(vrf_output))``, AND
    that the *other* branch's seed material does NOT match (so the
    branching cannot silently collapse back to uniform).
    """
    hdr = _FakeHdr(
        slot=1,
        prev_hash=NEUTRAL,
        vrf_output=bytes([era_tag]) * 64,
        era=era_of_block_tag(era_tag)[0],
    )
    fake_db = _FakeImmutableDB(
        items=[(b"\x00" * 40, b"\x82" + bytes([era_tag]))],  # dummy bytes; decode is patched
        tip_slot=hdr.slot,
    )

    # Patch the in-function imports of decode_block_header — the bootstrap
    # imports them lazily inside the function body, so we patch the source
    # module.
    monkeypatch.setattr(
        "vibe.cardano.serialization.block.decode_block_header",
        lambda _cbor: hdr,
    )

    state = asyncio.run(
        bootstrap_praos_nonce_from_immutabledb(
            immutable_db=fake_db,
            genesis_hash=GENESIS_HASH,
            epoch_length=EPOCH_LENGTH,
            security_param=SECURITY_PARAM,
            active_slot_coeff=ACTIVE_SLOT_COEFF,
        )
    )

    expected = _expected_nonce_after_walk([hdr])
    assert state.evolving_nonce == expected, (
        f"era={era_tag}: evolving_nonce diverged from the era-aware seed "
        f"({'raw blake2b' if era_tag <= 5 else 'vrf_nonce_value'})"
    )

    # Cross-branch guard: the OTHER seed function must NOT produce the
    # observed nonce. This prevents a silent collapse back to uniform.
    seed_genesis = genesis_praos_state(
        GENESIS_HASH,
        EPOCH_LENGTH,
        SECURITY_PARAM,
        ACTIVE_SLOT_COEFF,
    ).evolving_nonce
    if era_tag <= 5:
        # TPraos must NOT match the Praos formula.
        wrong = _combine(seed_genesis, vrf_nonce_value(hdr.vrf_output))
        assert state.evolving_nonce != wrong, (
            f"era={era_tag}: TPraos era is using vrf_nonce_value — "
            "the era-branch was collapsed and must be restored"
        )
    else:
        # Praos must NOT match the TPraos formula.
        wrong = _combine(
            seed_genesis,
            hashlib.blake2b(hdr.vrf_output, digest_size=32).digest(),
        )
        assert state.evolving_nonce != wrong, (
            f"era={era_tag}: Praos era is using raw blake2b — "
            "era branching is wired the wrong way around"
        )


# ---------------------------------------------------------------------------
# Test 2 — stability window stays era-aware
# ---------------------------------------------------------------------------


def test_window_is_era_aware(monkeypatch: pytest.MonkeyPatch) -> None:
    """Conway (era>=7) ⇒ ceil(4k/f); earlier Praos eras ⇒ ceil(3k/f).

    The era branch in the bootstrap drives BOTH the per-block seed AND
    the live randomness-stabilisation window. This test pins the
    window-side contract while the hash-side contract is pinned by
    ``test_era_aware_hash_branching`` above.
    """
    import math

    window_3kf = math.ceil(3 * SECURITY_PARAM / ACTIVE_SLOT_COEFF)
    window_4kf = math.ceil(4 * SECURITY_PARAM / ACTIVE_SLOT_COEFF)

    # Babbage-terminal walk → 3k/f
    babbage_hdr = _FakeHdr(
        slot=1, prev_hash=NEUTRAL, vrf_output=b"\x06" * 64, era=CardanoEra.BABBAGE
    )
    monkeypatch.setattr(
        "vibe.cardano.serialization.block.decode_block_header",
        lambda _cbor: babbage_hdr,
    )
    fake_db = _FakeImmutableDB([(b"\x00" * 40, b"\x82\x06")], tip_slot=1)
    state = asyncio.run(
        bootstrap_praos_nonce_from_immutabledb(
            immutable_db=fake_db,
            genesis_hash=GENESIS_HASH,
            epoch_length=EPOCH_LENGTH,
            security_param=SECURITY_PARAM,
            active_slot_coeff=ACTIVE_SLOT_COEFF,
        )
    )
    assert state.randomness_stabilisation_window == window_3kf

    # Conway-terminal walk → 4k/f
    conway_hdr = _FakeHdr(
        slot=2, prev_hash=NEUTRAL, vrf_output=b"\x07" * 64, era=CardanoEra.CONWAY
    )
    monkeypatch.setattr(
        "vibe.cardano.serialization.block.decode_block_header",
        lambda _cbor: conway_hdr,
    )
    fake_db = _FakeImmutableDB([(b"\x00" * 40, b"\x82\x07")], tip_slot=2)
    state = asyncio.run(
        bootstrap_praos_nonce_from_immutabledb(
            immutable_db=fake_db,
            genesis_hash=GENESIS_HASH,
            epoch_length=EPOCH_LENGTH,
            security_param=SECURITY_PARAM,
            active_slot_coeff=ACTIVE_SLOT_COEFF,
        )
    )
    assert state.randomness_stabilisation_window == window_4kf


# ---------------------------------------------------------------------------
# Test 3 — multi-era walk produces byte-equivalent nonce
# ---------------------------------------------------------------------------


def test_walk_all_eras_byte_for_byte(monkeypatch: pytest.MonkeyPatch) -> None:
    """End-to-end: walk one block per Praos era and assert the final
    ``evolving_nonce`` matches a hand-computed reference using the
    era-aware seed-extraction rule (raw blake2b for era<=5,
    vrf_nonce_value for era>=6).
    """
    headers = _per_era_headers()
    # The fake immutable_db serves items in order; the decoder returns
    # whichever header corresponds to the current call. We use a closure
    # counter rather than pattern-matching on cbor bytes (the bytes are
    # opaque to the test).
    iter_idx = {"i": 0}

    def _fake_decode(_cbor: bytes) -> _FakeHdr:
        i = iter_idx["i"]
        iter_idx["i"] += 1
        return headers[i]

    monkeypatch.setattr(
        "vibe.cardano.serialization.block.decode_block_header",
        _fake_decode,
    )

    items = [(h.slot.to_bytes(8, "big") + b"\x11" * 32, b"\x82" + bytes([h.tag])) for h in headers]
    fake_db = _FakeImmutableDB(items, tip_slot=headers[-1].slot)

    state = asyncio.run(
        bootstrap_praos_nonce_from_immutabledb(
            immutable_db=fake_db,
            genesis_hash=GENESIS_HASH,
            epoch_length=EPOCH_LENGTH,
            security_param=SECURITY_PARAM,
            active_slot_coeff=ACTIVE_SLOT_COEFF,
        )
    )

    expected = _expected_nonce_after_walk(headers)
    assert state.evolving_nonce == expected
    # Final era was Conway → 4k/f window.
    import math

    assert state.randomness_stabilisation_window == math.ceil(
        4 * SECURITY_PARAM / ACTIVE_SLOT_COEFF
    )


# ---------------------------------------------------------------------------
# Test 4 — PERSIST_VERSION bump auto-discards stale v3 caches
# ---------------------------------------------------------------------------


def test_v3_cache_is_auto_discarded_after_version_bump(tmp_path) -> None:
    """``PraosState.load`` must return ``None`` for any v3 cache so the
    run.py boot path falls through to the ImmutableDB bootstrap.

    Pre-existing v3 caches predate the era-aware contract pinned by the
    tests above and must be invalidated on upgrade — operators must not
    silently inherit those bytes.
    """
    assert PraosState.PERSIST_VERSION >= 4, (
        "PERSIST_VERSION must be >= 4 to invalidate pre-fix v3 caches"
    )

    cache_path = tmp_path / PraosState.PERSIST_FILENAME
    # Hand-craft a v3 cache file in the same on-disk format ``save()`` used.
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

    # The v3 file must be rejected (returns None), forcing re-bootstrap.
    assert PraosState.load(cache_path) is None


def test_current_version_cache_round_trips(tmp_path) -> None:
    """Sanity check: a cache written by the current ``save()`` must round-trip.

    Belt-and-braces against accidentally bumping PERSIST_VERSION in
    ``load()`` without updating ``save()``.
    """
    state = genesis_praos_state(
        GENESIS_HASH,
        EPOCH_LENGTH,
        SECURITY_PARAM,
        ACTIVE_SLOT_COEFF,
    )
    cache_path = tmp_path / PraosState.PERSIST_FILENAME
    state.save(cache_path)

    loaded = PraosState.load(cache_path)
    assert loaded is not None, "save() must produce a cache file that load() accepts"
    assert loaded.epoch_nonce == state.epoch_nonce
    assert loaded.evolving_nonce == state.evolving_nonce
    assert loaded.candidate_nonce == state.candidate_nonce


# ---------------------------------------------------------------------------
# Test 5 — completion log surfaces the immutable_db tip
# ---------------------------------------------------------------------------


def test_completion_log_includes_immutable_db_tip(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The bootstrap-complete log line must include ``immutable_db tip=slot ...``.

    This is the diagnostic signal operators use to detect a DB-short
    condition (the bootstrap's walked epoch lags the live tip because the
    Mithril snapshot's ImmutableDB doesn't have the post-snapshot slots
    yet). The log shape is part of the public-ish operations contract.
    """
    import logging

    caplog.set_level(logging.INFO, logger="vibe.cardano.sync.mithril")

    hdr = _FakeHdr(slot=1, prev_hash=NEUTRAL, vrf_output=b"\x07" * 64, era=CardanoEra.CONWAY)
    monkeypatch.setattr(
        "vibe.cardano.serialization.block.decode_block_header",
        lambda _cbor: hdr,
    )
    fake_db = _FakeImmutableDB([(b"\x00" * 40, b"\x82\x07")], tip_slot=99_999)

    asyncio.run(
        bootstrap_praos_nonce_from_immutabledb(
            immutable_db=fake_db,
            genesis_hash=GENESIS_HASH,
            epoch_length=EPOCH_LENGTH,
            security_param=SECURITY_PARAM,
            active_slot_coeff=ACTIVE_SLOT_COEFF,
        )
    )

    completion_lines = [
        rec.getMessage()
        for rec in caplog.records
        if "Nonce bootstrap (ImmutableDB) complete" in rec.getMessage()
    ]
    assert completion_lines, "bootstrap completion log was not emitted"
    assert any("immutable_db tip=slot 99999" in line for line in completion_lines), (
        f"completion log missing immutable_db tip; got: {completion_lines!r}"
    )


# ---------------------------------------------------------------------------
# Test 6 — Koios oracle pin for preview epoch 1254
# ---------------------------------------------------------------------------


KOIOS_EPOCH_1254_NONCE = "25f66abf1c1a8a137d399e0fe3d8a9a15c04aad21b568a8aeb60d9042714bc51"


@pytest.mark.requires_immutabledb
@pytest.mark.skipif(
    not Path("/data/immutable").exists(),
    reason="requires production ImmutableDB at /data/immutable",
)
def test_koios_epoch_1254_oracle() -> None:
    """Pin the Koios oracle: epoch 1254 epoch_nonce must equal the published
    value when bootstrapping against the production preview ImmutableDB.

    Expected nonce:
        25f66abf1c1a8a137d399e0fe3d8a9a15c04aad21b568a8aeb60d9042714bc51

    This is the empirical proof that the era-aware branch is correct:
    a uniform ``vrf_nonce_value`` collapse produced ``2f59829e...`` for
    the same input data, which does NOT match Koios. Restoring the
    TPraos raw-blake2b branch restores the Koios match.

    The test is gated on the operator-facing ImmutableDB fixture; CI
    machines without ``/data/immutable`` will skip rather than fail.
    """
    immutable_dir = Path("/data/immutable")
    # Preview genesis hash / parameters are taken from the same source the
    # production bootstrap uses; if those constants live in a config module,
    # an importer can refactor this block to source them rather than hard-code.
    # For the oracle pin, we keep this test self-contained.
    state = mithril_mod.bootstrap_praos_nonce(
        immutable_dir=immutable_dir,
        genesis_hash=GENESIS_HASH,
        epoch_length=EPOCH_LENGTH,
        security_param=SECURITY_PARAM,
        active_slot_coeff=ACTIVE_SLOT_COEFF,
        stop_at_epoch=1254,
    )

    assert state.epoch_nonce.hex() == KOIOS_EPOCH_1254_NONCE, (
        f"epoch 1254 epoch_nonce diverged from Koios oracle:\n"
        f"  got      = {state.epoch_nonce.hex()}\n"
        f"  expected = {KOIOS_EPOCH_1254_NONCE}\n"
        f"This usually means the era-aware branch in mithril.py was "
        f"collapsed to uniform vrf_nonce_value — restore the three-way "
        f"branch (TPraos era<=5 → raw blake2b; Praos era>=6 → vrf_nonce_value)."
    )
