"""Tests for PRTCL nonce evolution and the HFC forecast safe zone.

This module exercises two consensus behaviors:

1. **Nonce evolution at the epoch boundary** — the evolved epoch nonce
   and the VRF-accumulation stability window.

2. **HFC forecast / safe zone** — The Hard Fork Combinator provides
   slot-to-epoch conversions only within the "safe zone" of the last
   known era.  Beyond that, ``PastHorizonError`` must be raised to
   prevent unreliable conversions.

Spec references:
    - Shelley formal spec, Section 11.1 — nonce evolution
    - Ouroboros Praos paper, Section 7 — nonce stability window
    - Ouroboros.Consensus.HardFork.History.Qry — PastHorizonException

Haskell references:
    - Cardano.Protocol.TPraos.API (evolveNonce, tickChainDepState)
    - Ouroboros.Consensus.HardFork.History.Summary (safe zone)
"""

from __future__ import annotations

import hashlib
import os

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hfc import (
    HardForkConfig,
    PastHorizonError,
    _era_start_slots,
    epoch_to_first_slot_hfc,
    slot_to_epoch_hfc,
)
from vibe.cardano.consensus.nonce import (
    NEUTRAL_NONCE,
    accumulate_vrf_output,
    evolve_nonce,
    is_in_stability_window,
)

# ===========================================================================
# Test 2: PRTCL with epoch boundary — nonce resets/evolves
# ===========================================================================


class TestPRTCLEpochBoundary:
    """Apply headers crossing an epoch boundary, verify nonce evolves per
    epoch transition rules.

    At an epoch boundary, the nonce for the new epoch is:
        eta_0(N+1) = Blake2b-256(eta_0(N) || eta_v(N))

    where eta_v(N) is the VRF accumulation from the first 2/3 of epoch N.

    Spec ref: Shelley formal spec, Section 11.1 — evolveNonce.
    Haskell ref: evolveNonce in Cardano.Protocol.TPraos.API.
    """

    def test_epoch_boundary_nonce_evolution(self) -> None:
        """Simulate blocks in epoch N (within stability window), then
        trigger epoch transition and verify the new nonce.
        """
        epoch_length = 100  # small epoch for test convenience
        stability_cutoff = (epoch_length * 2) // 3  # slot 66 relative

        # Epoch N starts at slot 0.  Place 3 blocks in the stability window.
        vrf_outputs = [os.urandom(64) for _ in range(3)]
        block_slots = [10, 30, 50]  # all < 66, within stability window

        # Verify these are in the stability window.
        for s in block_slots:
            assert is_in_stability_window(s, 0, epoch_length)

        # Accumulate VRF outputs for epoch N.
        eta_v = b"\x00" * 32
        for vrf_out in vrf_outputs:
            eta_v = accumulate_vrf_output(eta_v, vrf_out)

        # Evolve nonce at epoch boundary.
        prev_nonce = NEUTRAL_NONCE
        new_nonce = evolve_nonce(prev_nonce, eta_v)

        # Manual verification.
        expected = hashlib.blake2b(prev_nonce.value + eta_v, digest_size=32).digest()
        assert new_nonce.value == expected

    def test_block_outside_stability_window_excluded(self) -> None:
        """A block in the last 1/3 of the epoch should NOT be in the
        stability window — its VRF output must not contribute to eta_v.
        """
        epoch_length = 100
        # Slot 67 relative is past the 2/3 cutoff.
        assert not is_in_stability_window(67, 0, epoch_length)
        # Slot 99 (last slot) is also outside.
        assert not is_in_stability_window(99, 0, epoch_length)

    def test_extra_entropy_mixed_in(self) -> None:
        """When extra_entropy is provided, it gets mixed into the evolved nonce.

        This is used by the HFC for hard-fork nonce injection.
        """
        prev_nonce = NEUTRAL_NONCE
        eta_v = os.urandom(32)
        extra = os.urandom(32)

        nonce_without = evolve_nonce(prev_nonce, eta_v)
        nonce_with = evolve_nonce(prev_nonce, eta_v, extra_entropy=extra)

        # They must differ when extra entropy is present.
        assert nonce_without.value != nonce_with.value

        # Manual check: evolve_nonce first computes base, then mixes extra.
        base = hashlib.blake2b(prev_nonce.value + eta_v, digest_size=32).digest()
        expected = hashlib.blake2b(base + extra, digest_size=32).digest()
        assert nonce_with.value == expected


# ===========================================================================
# Test 3: HFC forecast within safe zone
# ===========================================================================


class TestHFCForecastWithinSafeZone:
    """Slot/epoch conversions within the safe zone succeed.

    The safe zone extends from the last known era's start slot by
    ``safe_zone`` slots.  Queries within this range should succeed.

    Spec ref: Ouroboros.Consensus.HardFork.History.Summary — safe zone.
    Haskell ref: summaryEnd in Summary.
    """

    def test_slot_within_safe_zone_succeeds(self) -> None:
        """Query a slot within the safe zone — should return a valid epoch."""
        config = HardForkConfig(
            era_transitions={CardanoEra.BYRON: 0, CardanoEra.SHELLEY: 10},
            safe_zone=50000,
        )
        # Byron: 10 epochs * 21600 = 216000 slots.
        # Shelley starts at slot 216000.
        # Safe zone horizon = 216000 + 50000 = 266000.
        shelley_start = _era_start_slots(config)[-1][1]
        assert shelley_start == 216000

        # A slot well within the safe zone.
        test_slot = shelley_start + 10000  # 226000
        epoch = slot_to_epoch_hfc(test_slot, config)

        # Shelley epoch length = 432000.
        # slot offset into Shelley = 10000, epoch offset = 10000 // 432000 = 0.
        # So epoch = 10 (Shelley start epoch) + 0 = 10.
        assert epoch == 10

    def test_epoch_within_safe_zone_succeeds(self) -> None:
        """Convert an epoch within the safe zone to a first slot."""
        config = HardForkConfig(
            era_transitions={CardanoEra.BYRON: 0, CardanoEra.SHELLEY: 10},
            safe_zone=500000,
        )
        # Epoch 10 is Shelley's start — should be at slot 216000.
        first_slot = epoch_to_first_slot_hfc(10, config)
        assert first_slot == 216000


# ===========================================================================
# Test 4: HFC forecast beyond safe zone
# ===========================================================================


class TestHFCForecastBeyondSafeZone:
    """Queries beyond the safe zone must raise PastHorizonError.

    This prevents clients from relying on slot/epoch conversions that
    could be invalidated by a future hard fork.

    Spec ref: PastHorizonException in Ouroboros.Consensus.HardFork.History.Qry.
    """

    def test_slot_beyond_safe_zone_raises(self) -> None:
        """A slot past the horizon raises PastHorizonError."""
        config = HardForkConfig(
            era_transitions={CardanoEra.BYRON: 0, CardanoEra.SHELLEY: 10},
            safe_zone=1000,
        )
        shelley_start = _era_start_slots(config)[-1][1]
        # Horizon = shelley_start + 1000.
        beyond_slot = shelley_start + 1001

        with pytest.raises(PastHorizonError) as exc_info:
            slot_to_epoch_hfc(beyond_slot, config)

        assert exc_info.value.slot_or_epoch == beyond_slot
        assert exc_info.value.horizon_slot == shelley_start + 1000

    def test_epoch_beyond_safe_zone_raises(self) -> None:
        """An epoch whose first slot is past the horizon raises PastHorizonError."""
        config = HardForkConfig(
            era_transitions={CardanoEra.BYRON: 0, CardanoEra.SHELLEY: 10},
            safe_zone=1000,
        )
        # Epoch 11 starts at shelley_start + 432000, which is way past
        # shelley_start + 1000.
        with pytest.raises(PastHorizonError):
            epoch_to_first_slot_hfc(11, config)


# ===========================================================================
# Test 5: HFC forecast across era boundary
# ===========================================================================


class TestHFCForecastAcrossEraBoundary:
    """Slot/epoch conversion for a slot in the next era uses that era's params.

    When converting a slot that falls after a known era transition, the
    HFC must use the new era's epoch length and slot length — not the
    previous era's.

    Spec ref: Ouroboros.Consensus.HardFork.History.Qry — multi-era queries.
    """

    def test_slot_in_next_era_uses_correct_params(self) -> None:
        """A slot in the Shelley era after a Byron->Shelley transition
        uses Shelley's 432000-slot epoch length, not Byron's 21600.
        """
        config = HardForkConfig(
            era_transitions={
                CardanoEra.BYRON: 0,
                CardanoEra.SHELLEY: 208,
                CardanoEra.ALLEGRA: 236,
            },
        )
        era_starts = _era_start_slots(config)
        # Byron: 208 epochs * 21600 = 4,492,800 slots.
        byron_slots = 208 * 21600
        assert era_starts[0] == (CardanoEra.BYRON, 0)
        assert era_starts[1] == (CardanoEra.SHELLEY, byron_slots)

        # A slot 100,000 into the Shelley era.
        shelley_offset = 100_000
        test_slot = byron_slots + shelley_offset

        epoch = slot_to_epoch_hfc(test_slot, config)

        # Expected: Shelley start epoch (208) + 100000 // 432000 = 208 + 0 = 208.
        assert epoch == 208

        # Slot at Shelley epoch 209's start (208 + 432000 = Shelley epoch 1).
        test_slot_2 = byron_slots + 432000
        epoch_2 = slot_to_epoch_hfc(test_slot_2, config)
        assert epoch_2 == 209

    def test_epoch_in_allegra_maps_correctly(self) -> None:
        """Converting an Allegra-era epoch to first slot uses the right base."""
        config = HardForkConfig(
            era_transitions={
                CardanoEra.BYRON: 0,
                CardanoEra.SHELLEY: 208,
                CardanoEra.ALLEGRA: 236,
            },
        )
        era_starts = _era_start_slots(config)
        byron_slots = 208 * 21600  # 4,492,800
        shelley_epochs = 236 - 208  # 28 Shelley epochs
        shelley_slots = shelley_epochs * 432000  # 12,096,000
        allegra_start_slot = byron_slots + shelley_slots

        assert era_starts[2] == (CardanoEra.ALLEGRA, allegra_start_slot)

        # Epoch 236 is the first Allegra epoch.
        first_slot = epoch_to_first_slot_hfc(236, config)
        assert first_slot == allegra_start_slot

        # Epoch 237 should be one Shelley-length epoch after Allegra start
        # (Allegra uses the same epoch length as Shelley: 432000).
        first_slot_237 = epoch_to_first_slot_hfc(237, config)
        assert first_slot_237 == allegra_start_slot + 432000
