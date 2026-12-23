"""Tests for PRTCL nonce evolution at the epoch boundary.

The evolved epoch nonce and the VRF-accumulation stability window. The HFC
forecast / safe-zone tests that were here exercised the invented
``hfc.slot_to_epoch_hfc`` / ``PastHorizonError``, which m7.3.4 deleted; the
safe zone and ``PastHorizonException`` of the port of
``Ouroboros.Consensus.HardFork.History`` are checked against Haskell's own
answers in tests/conformance/consensus/test_hfc_history_replay.py.

Spec references:
    - Shelley formal spec, Section 11.1 — nonce evolution
    - Ouroboros Praos paper, Section 7 — nonce stability window

Haskell references:
    - Cardano.Protocol.TPraos.API (evolveNonce, tickChainDepState)
"""

from __future__ import annotations

import hashlib
import os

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
