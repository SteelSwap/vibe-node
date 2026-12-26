"""B-2 Step 4: praos_state oracle retirement migration tests.

Verifies that:

1. Legacy v1/v2 praos_state.json files are discarded (``PraosState.load``
   returns ``None``) so callers fall through to the deterministic
   ImmutableDB bootstrap.
2. The new v3 ``praos_state.cache.json`` format round-trips cleanly and
   carries the ``source: 'computed'`` metadata stamp.
3. Structural corruption inside the current version raises.

The boot path reads no nonce oracle file (RUN-14, M7.8.18a); the guard for
that lives in ``packages/vibe-cardano/tests/node/test_no_oracle_files.py``.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from vibe.cardano.consensus.praos_state import (
    PraosState,
    genesis_praos_state,
)

GENESIS_HASH = bytes.fromhex("363498d1024f84bb39d3fa9593ce391483cb40d479b87233f868d6e57c3a400d")
EPOCH_LENGTH = 86400
SECURITY_PARAM = 432
ACTIVE_SLOT_COEFF = 0.05


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_state() -> PraosState:
    """Build a representative PraosState for round-trip tests."""
    base = genesis_praos_state(
        GENESIS_HASH,
        EPOCH_LENGTH,
        SECURITY_PARAM,
        ACTIVE_SLOT_COEFF,
        randomness_stabilisation_window=129600,
    )
    # Mutate fields away from genesis so the round-trip catches sloppy
    # serialisation of any individual field.
    return PraosState(
        epoch_nonce=bytes.fromhex("11" * 32),
        evolving_nonce=bytes.fromhex("22" * 32),
        candidate_nonce=bytes.fromhex("33" * 32),
        lab_nonce=bytes.fromhex("44" * 32),
        last_epoch_block_nonce=bytes.fromhex("55" * 32),
        current_epoch=42,
        epoch_length=base.epoch_length,
        security_param=base.security_param,
        active_slot_coeff=base.active_slot_coeff,
        randomness_stabilisation_window=base.randomness_stabilisation_window,
    )


# ---------------------------------------------------------------------------
# Test 1: old PERSIST_VERSION is discarded (returns None)
# ---------------------------------------------------------------------------


def test_old_format_discarded():
    """``PraosState.load`` must return ``None`` for any pre-v3 file.

    The callers in run.py interpret ``None`` as "discard and re-bootstrap"
    rather than raising, so a stale oracle file never blocks startup.
    """
    with tempfile.TemporaryDirectory() as tmp:
        # Write a v1-shaped oracle file (Koios-anchored snapshot).
        v1_path = Path(tmp) / "praos_state.json"
        v1_data = {
            "version": 1,
            "epoch_nonce": "28935f0078dcf3a51a55e9e6b0e93c67ddd3d6edad9d66f4b50bd38b56d08a0b",
            "evolving_nonce": ("28935f0078dcf3a51a55e9e6b0e93c67ddd3d6edad9d66f4b50bd38b56d08a0b"),
            "candidate_nonce": (
                "28935f0078dcf3a51a55e9e6b0e93c67ddd3d6edad9d66f4b50bd38b56d08a0b"
            ),
            "lab_nonce": "00" * 32,
            "last_epoch_block_nonce": "00" * 32,
            "current_epoch": 1,
            "epoch_length": EPOCH_LENGTH,
            "security_param": SECURITY_PARAM,
            "active_slot_coeff": ACTIVE_SLOT_COEFF,
        }
        v1_path.write_text(json.dumps(v1_data))

        assert PraosState.load(v1_path) is None, (
            "v1 file should be discarded (returns None), not raise"
        )

        # Repeat with v2 (the immediately-prior format) — also discarded.
        v2_path = Path(tmp) / "praos_state.cache.json"
        v2_data = dict(v1_data)
        v2_data["version"] = 2
        v2_data["randomness_stabilisation_window"] = None
        v2_path.write_text(json.dumps(v2_data))

        assert PraosState.load(v2_path) is None, (
            "v2 file should be discarded (returns None), not raise"
        )

        # Every earlier computed format (v3, and v4 from the deleted
        # full-chain nonce fold, M7.3.14b) is discarded too, on a
        # Mithril-restored database (the default).
        for old in range(3, PraosState.PERSIST_VERSION):
            old_path = Path(tmp) / f"v{old}.json"
            old_data = dict(v1_data)
            old_data["version"] = old
            old_data["source"] = "computed"
            old_data["randomness_stabilisation_window"] = 129_600
            old_path.write_text(json.dumps(old_data))
            assert PraosState.load(old_path) is None, f"v{old} file should be discarded"

        # A database that is not Mithril-restored keeps its v4 cache: the
        # fold never ran there (PERSIST_VERSION 5). v3 stays discarded.
        v4 = PraosState.load(Path(tmp) / "v4.json", accept_v4=True)
        assert v4 is not None and v4.current_epoch == 1
        assert PraosState.load(Path(tmp) / "v3.json", accept_v4=True) is None

        # And an entirely missing version field.
        missing_path = Path(tmp) / "no_version.json"
        missing_data = dict(v1_data)
        missing_data.pop("version")
        missing_path.write_text(json.dumps(missing_data))

        assert PraosState.load(missing_path) is None, (
            "file with no version tag should be discarded (returns None)"
        )


# ---------------------------------------------------------------------------
# Test 2: new v3 round-trips cleanly with source='computed'
# ---------------------------------------------------------------------------


def test_new_format_round_trips():
    """v3 save -> load returns an equivalent PraosState.

    Also asserts the on-disk JSON carries ``source: 'computed'`` so the
    metadata stamp is visible to humans/tools inspecting the cache file.
    """
    state = _make_state()

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / PraosState.PERSIST_FILENAME
        state.save(path)

        # Inspect the raw JSON: version + source must be present.
        on_disk = json.loads(path.read_text())
        assert on_disk["version"] == PraosState.PERSIST_VERSION, (
            f"expected v{PraosState.PERSIST_VERSION} on disk, got {on_disk['version']!r}"
        )
        assert on_disk["source"] == "computed", (
            f"expected source='computed' stamp, got {on_disk.get('source')!r}"
        )

        # load() returns an equivalent PraosState (not None).
        loaded = PraosState.load(path)
        assert loaded is not None, "v3 file must load successfully"

        # Field-by-field equality (frozen dataclasses compare by value).
        assert loaded == state, (
            f"round-tripped state differs from original:\n"
            f"  orig epoch_nonce  = {state.epoch_nonce.hex()}\n"
            f"  loaded epoch_nonce= {loaded.epoch_nonce.hex()}"
        )
        # Belt-and-braces: the most-load-bearing fields explicitly.
        assert loaded.epoch_nonce == state.epoch_nonce
        assert loaded.evolving_nonce == state.evolving_nonce
        assert loaded.candidate_nonce == state.candidate_nonce
        assert loaded.lab_nonce == state.lab_nonce
        assert loaded.last_epoch_block_nonce == state.last_epoch_block_nonce
        assert loaded.current_epoch == state.current_epoch
        assert loaded.randomness_stabilisation_window == state.randomness_stabilisation_window


# ---------------------------------------------------------------------------
# Test 3: structural corruption still raises (defence in depth)
# ---------------------------------------------------------------------------


def test_corrupt_v3_field_length_raises():
    """A v3 file with wrong-length nonce bytes raises ValueError.

    ``load`` returning ``None`` is reserved for *version* mismatch.
    Structural corruption inside the current version must surface loudly
    so we don't silently boot from a half-written file.
    """
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / PraosState.PERSIST_FILENAME
        corrupt = {
            "version": PraosState.PERSIST_VERSION,
            "source": "computed",
            "epoch_nonce": "ab" * 16,  # only 16 bytes — should be 32
            "evolving_nonce": "00" * 32,
            "candidate_nonce": "00" * 32,
            "lab_nonce": "00" * 32,
            "last_epoch_block_nonce": "00" * 32,
            "current_epoch": 0,
            "epoch_length": EPOCH_LENGTH,
            "security_param": SECURITY_PARAM,
            "active_slot_coeff": ACTIVE_SLOT_COEFF,
            "randomness_stabilisation_window": None,
        }
        path.write_text(json.dumps(corrupt))
        with pytest.raises(ValueError, match="must be 32 bytes"):
            PraosState.load(path)
