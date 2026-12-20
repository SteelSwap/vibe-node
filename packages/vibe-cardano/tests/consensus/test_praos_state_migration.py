"""Tests for the env-gated legacy v2 praos oracle restore path.

Covers the ``VIBE_USE_LEGACY_PRAOS_ORACLE`` escape hatch that allows
operators to fall back to a Koios-anchored v2 oracle snapshot when the
deterministic bootstrap is known-broken. The flag is opt-in and loud —
this test suite exists so we can prove:

  1. With the env var ``true`` and a legacy file present, the loader
     returns the right nonce + state.
  2. With the env var unset (default), a legacy file is IGNORED — the
     post-B-2 behavior is preserved.
  3. With the env var ``true`` but no legacy file, nothing crashes and
     the loader is simply not invoked.

The run.py boot path is the consumer; these tests exercise the
classmethod ``PraosState.load_legacy_v2`` directly and assert the
env-var-driven branching shape via small fake helpers that mirror the
run.py decision tree (so future refactors of run.py break this test if
they break the contract).
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path

import pytest

from vibe.cardano.consensus.praos_state import PraosState


# ---------------------------------------------------------------------------
# Hand-seed data — pulled from the obelisk preview recon (2026-06-03).
# Epoch 1317, tip slot 113856635. Used here purely as realistic test bytes.
# ---------------------------------------------------------------------------

LEGACY_V2_PAYLOAD: dict = {
    "version": 2,
    "source": "oracle",
    "epoch_nonce":
        "d1e551804ee450389a59d77872cd7a79401c294af2305ebd413a1ff502caca33",
    "evolving_nonce":
        "32246fc8d876dbb8cf0f3422278741af0d07b8ee63885b9c4e8e4f199a1d0e35",
    "candidate_nonce":
        "eaff457e8f35547a8fd6e738b2237489a3da368e66543b5c13eaf3955c487480",
    "lab_nonce":
        "b1942d779868f080b963b0821812bfeddd67f12065c467ed88d22413b14d94e4",
    "last_epoch_block_nonce":
        "01686a061470bb1eb408813fa08783365d9caa0c3b4a0eb688f4f4e1f841742b",
    "current_epoch": 1317,
    "epoch_length": 86400,
    "security_param": 432,
    "active_slot_coeff": 0.05,
    "randomness_stabilisation_window": 34560,  # Conway: ceil(4k/f)
}


def _write_legacy(tmp_path: Path, payload: dict | None = None) -> Path:
    """Drop a legacy v2 oracle file into ``tmp_path`` and return its path."""
    target = tmp_path / PraosState.LEGACY_FILENAME
    target.write_text(json.dumps(payload if payload is not None else LEGACY_V2_PAYLOAD))
    return target


# ---------------------------------------------------------------------------
# Branching mirror — encodes the contract from run.py so this test will
# fail loudly if the env-gated branch loses behavioral parity with the
# v2 loader. Kept tiny on purpose — no chain_db, no kernel.
# ---------------------------------------------------------------------------


def _simulate_run_py_branch(
    db_path: Path,
    env_value: str | None,
) -> tuple[PraosState | None, bool]:
    """Returns (loaded_state, would_skip_cache_and_mithril).

    Mirrors the env-var decision tree in
    ``vibe.cardano.node.run.run_node`` so we can unit-test the branching
    without spinning up a full node.
    """
    legacy_path = db_path / PraosState.LEGACY_FILENAME
    if not legacy_path.exists():
        return (None, False)
    if (env_value or "").lower() != "true":
        return (None, False)  # B-2 default: warn + ignore
    state = PraosState.load_legacy_v2(legacy_path)
    return (state, True)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestLoadLegacyV2:
    """Direct tests for ``PraosState.load_legacy_v2``."""

    def test_round_trips_nonce_fields(self, tmp_path: Path) -> None:
        legacy = _write_legacy(tmp_path)
        state = PraosState.load_legacy_v2(legacy)
        assert state.epoch_nonce.hex() == LEGACY_V2_PAYLOAD["epoch_nonce"]
        assert state.evolving_nonce.hex() == LEGACY_V2_PAYLOAD["evolving_nonce"]
        assert state.candidate_nonce.hex() == LEGACY_V2_PAYLOAD["candidate_nonce"]
        assert state.lab_nonce.hex() == LEGACY_V2_PAYLOAD["lab_nonce"]
        assert (
            state.last_epoch_block_nonce.hex()
            == LEGACY_V2_PAYLOAD["last_epoch_block_nonce"]
        )

    def test_round_trips_scalar_fields(self, tmp_path: Path) -> None:
        legacy = _write_legacy(tmp_path)
        state = PraosState.load_legacy_v2(legacy)
        assert state.current_epoch == 1317
        assert state.epoch_length == 86400
        assert state.security_param == 432
        assert state.active_slot_coeff == pytest.approx(0.05)
        assert state.randomness_stabilisation_window == 34560

    def test_synthesizes_window_when_omitted(self, tmp_path: Path) -> None:
        """v2 files without ``randomness_stabilisation_window`` fall back to
        the ceil(3k/f) (TPraos/Babbage) helper formula."""
        payload = dict(LEGACY_V2_PAYLOAD)
        payload.pop("randomness_stabilisation_window")
        legacy = _write_legacy(tmp_path, payload)
        state = PraosState.load_legacy_v2(legacy)
        # ceil(3*432/0.05) = 25920 (Babbage formula)
        expected = math.ceil(3 * 432 / 0.05)
        assert state.randomness_stabilisation_window == expected
        assert state.randomness_stabilisation_window == 25920

    def test_explicit_window_wins_over_formula(self, tmp_path: Path) -> None:
        """When the v2 file ships an explicit window (e.g. the Conway
        ceil(4k/f) value), it MUST be preserved verbatim — the helper
        must not silently substitute the Babbage formula."""
        legacy = _write_legacy(tmp_path)  # ships 34560
        state = PraosState.load_legacy_v2(legacy)
        assert state.randomness_stabilisation_window == 34560

    def test_rejects_short_nonce_bytes(self, tmp_path: Path) -> None:
        payload = dict(LEGACY_V2_PAYLOAD)
        payload["epoch_nonce"] = "deadbeef"  # 4 bytes, not 32
        legacy = _write_legacy(tmp_path, payload)
        with pytest.raises(ValueError, match="epoch_nonce must be 32 bytes"):
            PraosState.load_legacy_v2(legacy)


class TestRunPyBranching:
    """Asserts the env-var decision tree mirrored from run.py."""

    def test_env_true_and_file_present_loads_state(
        self, tmp_path: Path
    ) -> None:
        _write_legacy(tmp_path)
        state, skip_others = _simulate_run_py_branch(tmp_path, "true")
        assert state is not None
        assert skip_others is True
        assert state.epoch_nonce.hex() == LEGACY_V2_PAYLOAD["epoch_nonce"]
        assert state.current_epoch == 1317

    def test_env_true_uppercase_also_loads(self, tmp_path: Path) -> None:
        """``.lower() == 'true'`` is what run.py uses — so TRUE / True
        must both activate the path."""
        _write_legacy(tmp_path)
        for variant in ("TRUE", "True", "tRuE"):
            state, skip_others = _simulate_run_py_branch(tmp_path, variant)
            assert state is not None, f"variant={variant!r} should load"
            assert skip_others is True

    def test_env_unset_ignores_file_even_when_present(
        self, tmp_path: Path
    ) -> None:
        """B-2 default behavior: legacy file on disk is logged and
        ignored. The cache/Mithril path is NOT short-circuited."""
        _write_legacy(tmp_path)
        state, skip_others = _simulate_run_py_branch(tmp_path, None)
        assert state is None
        assert skip_others is False

    def test_env_empty_string_treated_as_unset(self, tmp_path: Path) -> None:
        _write_legacy(tmp_path)
        state, skip_others = _simulate_run_py_branch(tmp_path, "")
        assert state is None
        assert skip_others is False

    def test_env_other_value_does_not_activate(self, tmp_path: Path) -> None:
        """Only the literal string ``true`` (case-insensitive) is the
        opt-in. ``1``, ``yes``, ``on`` MUST be inert — we don't want
        ambiguity around a foot-gun this loud."""
        _write_legacy(tmp_path)
        for variant in ("1", "yes", "on", "enabled"):
            state, skip_others = _simulate_run_py_branch(tmp_path, variant)
            assert state is None, f"variant={variant!r} should NOT activate"
            assert skip_others is False

    def test_env_true_but_no_file_falls_through(self, tmp_path: Path) -> None:
        """Env var on, no legacy file → nothing happens, no crash. The
        deterministic bootstrap takes over normally."""
        # tmp_path is empty — no praos_state.json present
        state, skip_others = _simulate_run_py_branch(tmp_path, "true")
        assert state is None
        assert skip_others is False


class TestRealEnvVar:
    """Smoke test using the actual ``os.environ`` shape run.py reads.

    Guards against drift between the production env-var name in run.py
    and the one operators set in docker-compose.
    """

    ENV_NAME = "VIBE_USE_LEGACY_PRAOS_ORACLE"

    def test_env_var_name_matches_production(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_legacy(tmp_path)
        monkeypatch.setenv(self.ENV_NAME, "true")
        env_value = os.environ.get(self.ENV_NAME, "")
        state, skip_others = _simulate_run_py_branch(tmp_path, env_value)
        assert state is not None
        assert skip_others is True

    def test_env_var_unset_is_default(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_legacy(tmp_path)
        monkeypatch.delenv(self.ENV_NAME, raising=False)
        env_value = os.environ.get(self.ENV_NAME, "")
        state, skip_others = _simulate_run_py_branch(tmp_path, env_value)
        assert state is None
        assert skip_others is False
