"""Regression tests for the legacy ``bootstrap_praos_nonce`` (filesystem) path.

The legacy sibling at ``mithril.py:609`` scans ``.chunk`` / ``.primary`` /
``.secondary`` files directly under an ``immutable/`` directory. It runs in
the operator-facing CLI bootstrap (the "Mithril snapshot replay" path used
when there is no live ImmutableDB yet); the async sibling at
``bootstrap_praos_nonce_from_immutabledb`` is used once the node is live.

Both paths must implement the SAME era-aware seed-extraction rule:

  * TPraos eras (Shelley/Allegra/Mary/Alonzo, era_tag in 2..5):
    ``hashlib.blake2b(vrf_output, digest_size=32).digest()``.
    Source-of-record:
    ``vendor/cardano-ledger/libs/cardano-protocol-tpraos/`` (mkSeed).

  * Praos eras (Babbage/Conway, era_tag in {6, 7}):
    ``vrf_nonce_value(vrf_output)``. Source-of-record:
    ``vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:574-578``
    (``mkNonceFromOutputVRF``).

An earlier attempt to collapse the branch to uniform
``vrf_nonce_value(vrf_output)`` for ALL eras produced a wrong epoch 1254
nonce (``2f59829e...``) against the production preview ImmutableDB; the
era-aware branch produces the Koios-matching
``25f66abf1c1a8a137d399e0fe3d8a9a15c04aad21b568a8aeb60d9042714bc51``.

These tests pin the legacy path's era-aware behaviour:

1. **TPraos eras use raw blake2b, Praos eras use vrf_nonce_value.**
2. **Stability window stays era-aware.** Conway (era_tag >= 7) ⇒ 4k/f;
   Shelley..Babbage (era_tag in 2..6) ⇒ 3k/f.
3. **Completion log surfaces the snapshot tip.**
4. **The function under test is the legacy sibling.**
"""
from __future__ import annotations

import hashlib
import logging
import math
import struct
from pathlib import Path

import pytest

from vibe.cardano.consensus.praos_state import (
    NEUTRAL,
    _combine,
    genesis_praos_state,
)
from vibe.cardano.crypto.vrf import vrf_nonce_value
from vibe.cardano.sync import mithril as mithril_mod
from vibe.cardano.sync.mithril import bootstrap_praos_nonce


# ---------------------------------------------------------------------------
# Test fixtures
# ---------------------------------------------------------------------------


GENESIS_HASH = b"\xab" * 32
EPOCH_LENGTH = 432_000  # mainnet-style
SECURITY_PARAM = 2_160
ACTIVE_SLOT_COEFF = 0.05


def _expected_seed_for_era(era_tag: int, vrf_output: bytes) -> bytes:
    """Mirror of the era-aware seed-extraction rule used by the bootstrap.

      * TPraos (era<=5) → raw ``blake2b(vrf_output, 32)``
        (vendor/cardano-ledger/libs/cardano-protocol-tpraos/, mkSeed)
      * Praos (era>=6) → ``vrf_nonce_value(vrf_output)``
        (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/
         BaseTypes.hs:574-578, mkNonceFromOutputVRF)
    """
    if era_tag <= 5:
        return hashlib.blake2b(vrf_output, digest_size=32).digest()
    return vrf_nonce_value(vrf_output)


def _build_synthetic_chunk(
    immutable_dir: Path,
    era_tag: int,
    slot: int,
) -> bytes:
    """Lay down a one-block synthetic chunk + primary/secondary index.

    The chunk file contains a single fake block whose first two bytes are
    the CBOR header ``[0x82, era_tag]`` (a 2-element array tag followed by
    the era tag — the shape ``_read_era_tag`` consumes). Everything after
    the era tag is opaque placeholder bytes: header decoding is delegated
    to ``_extract_nonce_fields`` which is monkey-patched at test time.

    Returns:
        The 64-byte VRF output associated with this synthetic block, so
        the caller can assert against the expected ``_combine`` input.
    """
    immutable_dir.mkdir(parents=True, exist_ok=True)

    # 64-byte VRF output, deterministic from era + slot.
    vrf_output = bytes([era_tag]) * 32 + bytes([slot & 0xFF]) * 32
    assert len(vrf_output) == 64

    # Chunk file: [0x82, era_tag, ...placeholder header bytes...]
    # The header CBOR starts at ``block_offset + header_offset``, and its
    # length is ``header_size``. The decoder is patched, so contents don't
    # matter — only that ``hdr_end <= len(chunk_data)`` so the read
    # succeeds.
    chunk_data = bytearray()
    chunk_data.append(0x82)          # CBOR 2-element array tag
    chunk_data.append(era_tag)       # era tag (small unsigned)
    placeholder_header = b"\xff" * 32
    chunk_data.extend(placeholder_header)
    chunk_data.extend(b"\x00" * 32)  # body placeholder

    chunk_path = immutable_dir / "00000.chunk"
    chunk_path.write_bytes(bytes(chunk_data))

    # Secondary index: one 56-byte entry at offset 0.
    #   blockOffset  Word64 BE  = 0
    #   headerOffset Word16 BE  = 2    (skip 0x82, era_tag)
    #   headerSize   Word16 BE  = 32   (length of placeholder_header)
    #   checksum     Word32 BE  = 0
    #   headerHash   32 bytes   = 0x11..
    #   slot         Word64 BE  = slot
    sec_entry = (
        struct.pack(">Q", 0)
        + struct.pack(">H", 2)
        + struct.pack(">H", len(placeholder_header))
        + struct.pack(">I", 0)
        + (b"\x11" * 32)
        + struct.pack(">Q", slot)
    )
    assert len(sec_entry) == 56
    (immutable_dir / "00000.secondary").write_bytes(sec_entry)

    # Primary index: 1-byte version, then two uint32 BE offsets.
    # ``_read_haskell_primary_index`` returns the list of offsets;
    # consecutive equal values mean an empty slot, so we need
    # offsets[1] > offsets[0] to mark slot 0 as filled.
    primary = b"\x01" + struct.pack(">I", 0) + struct.pack(">I", 56)
    (immutable_dir / "00000.primary").write_bytes(primary)

    return vrf_output


# ---------------------------------------------------------------------------
# Test 1 — era-aware hash across the Praos spectrum (legacy path)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("era_tag", [2, 3, 4, 5, 6, 7])
def test_legacy_era_aware_hash_branching(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    era_tag: int,
) -> None:
    """The legacy bootstrap must hash via the era-appropriate function.

    TPraos eras (2..5) use raw ``blake2b(vrf_output, digest_size=32)``
    (vendor/cardano-ledger/libs/cardano-protocol-tpraos/); Praos eras
    (>=6) use ``vrf_nonce_value(vrf_output)`` (vendor/cardano-ledger/
    libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:574-578).

    Walks a synthetic snapshot with one block per era and asserts byte
    parity with the hand-computed ``_combine(evolving, era_seed)``. Also
    asserts the OTHER branch's seed material is NOT what the bootstrap
    produced (so the branching cannot silently collapse to uniform).
    """
    immutable_dir = tmp_path / "immutable"
    vrf_output = _build_synthetic_chunk(immutable_dir, era_tag=era_tag, slot=1)

    # Patch the header decoder to return our deterministic VRF output.
    def _fake_extract(_header_cbor: bytes, _slot: int) -> tuple[bytes, bytes, int]:
        # ``prev_hash = NEUTRAL`` → ``new_lab`` stays NEUTRAL (no surprises).
        # Field count is irrelevant downstream; 10 is a plausible Praos shape.
        return (NEUTRAL, vrf_output, 10)

    monkeypatch.setattr(mithril_mod, "_extract_nonce_fields", _fake_extract)

    state = bootstrap_praos_nonce(
        immutable_dir=immutable_dir,
        genesis_hash=GENESIS_HASH,
        epoch_length=EPOCH_LENGTH,
        security_param=SECURITY_PARAM,
        active_slot_coeff=ACTIVE_SLOT_COEFF,
    )

    # Expected: _combine(genesis_evolving, era_aware_seed(vrf_output))
    seed = genesis_praos_state(
        GENESIS_HASH, EPOCH_LENGTH, SECURITY_PARAM, ACTIVE_SLOT_COEFF,
    )
    expected = _combine(seed.evolving_nonce, _expected_seed_for_era(era_tag, vrf_output))
    assert state.evolving_nonce == expected, (
        f"era={era_tag}: legacy bootstrap diverged from the era-aware "
        f"seed ({'raw blake2b' if era_tag <= 5 else 'vrf_nonce_value'})"
    )

    # Cross-branch guard: the OTHER seed function must NOT produce the
    # observed nonce. This prevents a silent collapse back to uniform.
    if era_tag <= 5:
        # TPraos must NOT match the Praos formula.
        wrong = _combine(seed.evolving_nonce, vrf_nonce_value(vrf_output))
        assert state.evolving_nonce != wrong, (
            f"era={era_tag}: TPraos era using vrf_nonce_value — "
            "era-branch was collapsed and must be restored "
            "(see vendor/cardano-ledger/libs/cardano-protocol-tpraos/)"
        )
    else:
        # Praos must NOT match the TPraos formula.
        wrong = _combine(
            seed.evolving_nonce,
            hashlib.blake2b(vrf_output, digest_size=32).digest(),
        )
        assert state.evolving_nonce != wrong, (
            f"era={era_tag}: Praos era using raw blake2b — "
            "era-branch is wired the wrong way around "
            "(see vendor/cardano-ledger/libs/cardano-ledger-core/src/"
            "Cardano/Ledger/BaseTypes.hs:574-578)"
        )


# ---------------------------------------------------------------------------
# Test 2 — stability window stays era-aware (legacy path)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "era_tag,expected_multiplier",
    [
        (2, 3),  # Shelley → 3k/f
        (3, 3),  # Allegra → 3k/f
        (4, 3),  # Mary    → 3k/f
        (5, 3),  # Alonzo  → 3k/f
        (6, 3),  # Babbage → 3k/f
        (7, 4),  # Conway  → 4k/f
    ],
)
def test_legacy_window_is_era_aware(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    era_tag: int,
    expected_multiplier: int,
) -> None:
    """Conway (era>=7) ⇒ ceil(4k/f); Shelley..Babbage ⇒ ceil(3k/f).

    The era branch drives BOTH the per-block seed AND the
    randomness-stabilisation window. This test pins the window-side
    contract while the hash-side contract is pinned by
    ``test_legacy_era_aware_hash_branching`` above.
    """
    immutable_dir = tmp_path / "immutable"
    vrf_output = _build_synthetic_chunk(immutable_dir, era_tag=era_tag, slot=1)

    monkeypatch.setattr(
        mithril_mod,
        "_extract_nonce_fields",
        lambda _cbor, _slot: (NEUTRAL, vrf_output, 10),
    )

    state = bootstrap_praos_nonce(
        immutable_dir=immutable_dir,
        genesis_hash=GENESIS_HASH,
        epoch_length=EPOCH_LENGTH,
        security_param=SECURITY_PARAM,
        active_slot_coeff=ACTIVE_SLOT_COEFF,
    )

    expected_window = math.ceil(
        expected_multiplier * SECURITY_PARAM / ACTIVE_SLOT_COEFF
    )
    assert state.randomness_stabilisation_window == expected_window, (
        f"era={era_tag}: legacy bootstrap wrote "
        f"window={state.randomness_stabilisation_window}, "
        f"expected {expected_window} (={expected_multiplier}k/f)"
    )


# ---------------------------------------------------------------------------
# Test 3 — completion log surfaces the snapshot tip
# ---------------------------------------------------------------------------


def test_legacy_completion_log_includes_immutable_db_tip(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The legacy completion log must include ``immutable_db tip=slot ...``.

    Mirrors the async sibling's diagnostic line; operators rely on this
    to spot DB-short conditions where the Mithril snapshot lags the live
    tip by tens of epochs (the live chain-sync path must catch up the gap;
    if the bootstrap nonce was wrong, that gap inherits a corrupt nonce).
    """
    caplog.set_level(logging.INFO, logger="vibe.cardano.sync.mithril")

    immutable_dir = tmp_path / "immutable"
    target_slot = 8_675_309
    vrf_output = _build_synthetic_chunk(immutable_dir, era_tag=7, slot=target_slot)
    monkeypatch.setattr(
        mithril_mod,
        "_extract_nonce_fields",
        lambda _cbor, _slot: (NEUTRAL, vrf_output, 10),
    )

    bootstrap_praos_nonce(
        immutable_dir=immutable_dir,
        genesis_hash=GENESIS_HASH,
        epoch_length=EPOCH_LENGTH,
        security_param=SECURITY_PARAM,
        active_slot_coeff=ACTIVE_SLOT_COEFF,
    )

    completion_lines = [
        rec.getMessage()
        for rec in caplog.records
        if rec.getMessage().startswith("Nonce bootstrap complete:")
    ]
    assert completion_lines, "legacy bootstrap completion log was not emitted"
    line = completion_lines[-1]
    assert f"immutable_db tip=slot {target_slot}" in line, (
        f"legacy completion log missing tip slot; got: {line!r}"
    )
    assert "chunk=00000.chunk" in line, (
        f"legacy completion log missing chunk file name; got: {line!r}"
    )


# ---------------------------------------------------------------------------
# Test 4 — guard: function under test really IS the legacy sibling
# ---------------------------------------------------------------------------


def test_function_under_test_is_the_legacy_sibling() -> None:
    """Belt-and-braces: ``bootstrap_praos_nonce`` must be the filesystem path.

    The async sibling is ``bootstrap_praos_nonce_from_immutabledb``; a
    refactor that swaps the legacy entry point for the async one would
    silently make tests 1-3 above pass against the wrong target. This
    test pins the contract:

      * ``bootstrap_praos_nonce`` is a synchronous function
        (NOT a coroutine) and takes an ``immutable_dir: Path`` parameter.
      * ``bootstrap_praos_nonce_from_immutabledb`` is async and takes an
        ``immutable_db: Any`` parameter.
    """
    import inspect
    from vibe.cardano.sync.mithril import (
        bootstrap_praos_nonce,
        bootstrap_praos_nonce_from_immutabledb,
    )

    assert not inspect.iscoroutinefunction(bootstrap_praos_nonce), (
        "legacy bootstrap_praos_nonce must be synchronous (filesystem path)"
    )
    assert inspect.iscoroutinefunction(bootstrap_praos_nonce_from_immutabledb), (
        "async bootstrap_praos_nonce_from_immutabledb must be a coroutine"
    )

    legacy_params = inspect.signature(bootstrap_praos_nonce).parameters
    assert "immutable_dir" in legacy_params, (
        "legacy bootstrap_praos_nonce must accept immutable_dir: Path"
    )

    async_params = inspect.signature(bootstrap_praos_nonce_from_immutabledb).parameters
    assert "immutable_db" in async_params, (
        "async bootstrap must accept immutable_db: Any"
    )
