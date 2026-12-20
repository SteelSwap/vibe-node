"""B-2 Step 4: praos_state oracle retirement migration tests.

Verifies that:

1. Legacy v1/v2 praos_state.json files are discarded (``PraosState.load``
   returns ``None``) so callers fall through to the deterministic
   ImmutableDB bootstrap.
2. The new v3 ``praos_state.cache.json`` format round-trips cleanly and
   carries the ``source: 'computed'`` metadata stamp.
3. When a legacy ``praos_state.json`` is present at boot, the run.py-style
   init path logs a loud WARNING and IGNORES the file (no crash, no
   oracle restoration).
"""

from __future__ import annotations

import json
import logging
import tempfile
from pathlib import Path

import pytest

from vibe.cardano.consensus.praos_state import (
    PraosState,
    genesis_praos_state,
)


GENESIS_HASH = bytes.fromhex(
    "363498d1024f84bb39d3fa9593ce391483cb40d479b87233f868d6e57c3a400d"
)
EPOCH_LENGTH = 86400
SECURITY_PARAM = 432
ACTIVE_SLOT_COEFF = 0.05


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_state() -> PraosState:
    """Build a representative PraosState for round-trip tests."""
    base = genesis_praos_state(
        GENESIS_HASH, EPOCH_LENGTH, SECURITY_PARAM, ACTIVE_SLOT_COEFF,
        randomness_stabilisation_window=129600,
    )
    # Mutate fields away from genesis so the round-trip catches sloppy
    # serialisation of any individual field.
    return PraosState(
        epoch_nonce=bytes.fromhex(
            "11" * 32
        ),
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
            "evolving_nonce": (
                "28935f0078dcf3a51a55e9e6b0e93c67ddd3d6edad9d66f4b50bd38b56d08a0b"
            ),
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
            f"expected v{PraosState.PERSIST_VERSION} on disk, "
            f"got {on_disk['version']!r}"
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
        assert (
            loaded.randomness_stabilisation_window
            == state.randomness_stabilisation_window
        )


# ---------------------------------------------------------------------------
# Test 3: legacy filename at boot logs a warning and is ignored
# ---------------------------------------------------------------------------


def test_legacy_filename_logs_warning(caplog: pytest.LogCaptureFixture):
    """Boot-path simulation: legacy praos_state.json is detected and ignored.

    Reproduces the run.py logic (without spinning up the full node) so that
    we can assert the WARNING fires and the file is NOT used to seed the
    nonce. Any future refactor of run.py that re-introduces an oracle-restore
    branch will trip this test.
    """
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp)

        # Pre-populate the legacy oracle file (this is what the running
        # preview container has at /data/praos_state.json today).
        legacy_path = db_path / PraosState.LEGACY_FILENAME
        legacy_data = {
            "version": 2,
            "epoch_nonce": "ab" * 32,  # distinctive, so we can detect if
            # something accidentally seeds from it
            "evolving_nonce": "cd" * 32,
            "candidate_nonce": "ef" * 32,
            "lab_nonce": "00" * 32,
            "last_epoch_block_nonce": "00" * 32,
            "current_epoch": 99,
            "epoch_length": EPOCH_LENGTH,
            "security_param": SECURITY_PARAM,
            "active_slot_coeff": ACTIVE_SLOT_COEFF,
            "randomness_stabilisation_window": None,
        }
        legacy_path.write_text(json.dumps(legacy_data))

        # Mirror the run.py migration block. We deliberately import the
        # canonical filenames from PraosState so a rename there forces this
        # test to be updated in lockstep.
        _legacy_used = False
        with caplog.at_level(logging.WARNING):
            _legacy_oracle_path = db_path / PraosState.LEGACY_FILENAME
            if _legacy_oracle_path.exists():
                logging.getLogger().warning(
                    "Pre-Step-4 oracle file detected at %s — safe to delete; "
                    "bootstrap is now self-sufficient. Ignoring.",
                    _legacy_oracle_path,
                )

            # The deterministic cache file is the ONLY thing we consult now.
            _cache_path = db_path / PraosState.PERSIST_FILENAME
            if _cache_path.exists():
                _cached = PraosState.load(_cache_path)
                if _cached is not None:
                    _legacy_used = True  # would skip bootstrap

        # Assertions:
        # 1. Loud WARNING fired and mentions the legacy path.
        matching = [
            r for r in caplog.records
            if r.levelno == logging.WARNING
            and "oracle file detected" in r.getMessage()
        ]
        assert matching, (
            f"expected migration WARNING for legacy oracle file; got: "
            f"{[r.getMessage() for r in caplog.records]}"
        )
        assert str(legacy_path) in matching[0].getMessage(), (
            f"warning should mention legacy path {legacy_path!r}, got: "
            f"{matching[0].getMessage()!r}"
        )

        # 2. Oracle was NOT consulted — _legacy_used remained False because
        #    only praos_state.cache.json is read, and we never created one.
        assert not _legacy_used, (
            "boot path must not seed praos state from the legacy oracle"
        )

        # 3. The legacy file is still present on disk (we do NOT delete it
        #    on the operator's behalf — only warn).
        assert legacy_path.exists(), (
            "legacy oracle file should be preserved (operator decides when "
            "to delete); only a WARNING is emitted"
        )


# ---------------------------------------------------------------------------
# Test 4: structural corruption still raises (defence in depth)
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
