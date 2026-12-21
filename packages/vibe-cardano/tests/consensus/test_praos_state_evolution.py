"""Regression tests for per-block PraosState evolution.

These tests defend against the silent-stale-nonce bug diagnosed in
``project_nonce_drift_investigation.md`` and codified in the
candidate-evolution fix:

  * ``reupdate_praos_state`` MUST advance ``evolving_nonce`` on every
    block (and ``candidate_nonce`` while the slot is inside the stability
    window) without ever touching ``epoch_nonce``.
  * Once ``slot + window >= first_slot_next_epoch`` the candidate freezes
    while the evolving nonce keeps moving until the epoch boundary.
  * ChainDB MUST publish the FULL evolved PraosState (via the new
    ``praos_state_tvar``) so downstream consumers (forge loop /
    leader-eval) can see candidate motion across the epoch boundary.
  * A block with empty ``vrf_output`` MUST be refused — silently advancing
    the tip while skipping nonce evolution is the original poisoning
    vector.

Spec ref: Ouroboros Praos paper, Section 7; Shelley formal spec, §11.1.
Haskell ref: ``Ouroboros.Consensus.Protocol.Praos.reupdateChainDepState``.
"""

from __future__ import annotations

import hashlib

import pytest

from vibe.cardano.consensus.praos_state import (
    PraosState,
    genesis_praos_state,
    reupdate_praos_state,
    tick_praos_state,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

GENESIS_HASH = hashlib.blake2b(b"genesis-evolution", digest_size=32).digest()
EPOCH_LENGTH = 100
SECURITY_PARAM = 1
ACTIVE_SLOT_COEFF = 0.5
# stability window default (ceil(3k/f)) = ceil(3*1/0.5) = 6 slots.
# slot + 6 < 100 → slots 0..93 inside window; 94+ frozen.
STABILITY_WINDOW = 6


def _vrf(label: bytes) -> bytes:
    """Return a deterministic, well-formed 64-byte VRF output for tests."""
    return hashlib.blake2b(label, digest_size=64).digest()


def _hash32(label: bytes) -> bytes:
    return hashlib.blake2b(label, digest_size=32).digest()


# ---------------------------------------------------------------------------
# Per-block evolution
# ---------------------------------------------------------------------------


class TestPerBlockEvolution:
    """Each block must move evolving_nonce; candidate moves only inside window."""

    def test_evolving_and_candidate_advance_inside_window(self):
        """Two synthetic blocks inside the stability window: both nonces advance.

        epoch_nonce is FROZEN within the epoch by design (Haskell
        reupdateChainDepState does not touch it). This is the
        anti-regression check for the bug where forge loop saw a static
        epoch_nonce instead of an evolving candidate.
        """
        state = genesis_praos_state(
            GENESIS_HASH,
            EPOCH_LENGTH,
            SECURITY_PARAM,
            ACTIVE_SLOT_COEFF,
        )

        initial_epoch_nonce = state.epoch_nonce
        initial_evolving = state.evolving_nonce
        initial_candidate = state.candidate_nonce

        # Block 1 at slot 10 (well inside the window).
        vrf1 = _vrf(b"blk-1")
        state1 = reupdate_praos_state(
            state,
            slot=10,
            block_hash=_hash32(b"blk-1-h"),
            prev_hash=_hash32(b"blk-0-h"),
            vrf_output=vrf1,
        )
        # epoch_nonce MUST NOT change inside the epoch.
        assert state1.epoch_nonce == initial_epoch_nonce
        # evolving and candidate MUST both advance (both inside window).
        assert state1.evolving_nonce != initial_evolving
        assert state1.candidate_nonce != initial_candidate
        # Inside the window, candidate is set to the new evolving.
        assert state1.candidate_nonce == state1.evolving_nonce

        # Block 2 at slot 20 with a DIFFERENT VRF output.
        vrf2 = _vrf(b"blk-2")
        assert vrf2 != vrf1
        state2 = reupdate_praos_state(
            state1,
            slot=20,
            block_hash=_hash32(b"blk-2-h"),
            prev_hash=_hash32(b"blk-1-h"),
            vrf_output=vrf2,
        )
        # Each block continues to advance the evolving nonce.
        assert state2.epoch_nonce == initial_epoch_nonce  # still frozen
        assert state2.evolving_nonce != state1.evolving_nonce
        assert state2.candidate_nonce != state1.candidate_nonce
        # candidate still tracks evolving.
        assert state2.candidate_nonce == state2.evolving_nonce

    def test_lab_nonce_tracks_prev_hash(self):
        """lab_nonce = prev_hash (neutral if all-zeros)."""
        state = genesis_praos_state(
            GENESIS_HASH,
            EPOCH_LENGTH,
            SECURITY_PARAM,
            ACTIVE_SLOT_COEFF,
        )
        prev = _hash32(b"some-prev")
        new_state = reupdate_praos_state(
            state,
            slot=15,
            block_hash=_hash32(b"some-block"),
            prev_hash=prev,
            vrf_output=_vrf(b"blk"),
        )
        assert new_state.lab_nonce == prev

    def test_candidate_freezes_past_stability_window(self):
        """Block at slot >= first_slot_next_epoch - window freezes candidate.

        The candidate_nonce stops absorbing new VRF outputs once the
        block's slot is too close to the next epoch boundary, so the
        nonce that will be locked in for the next epoch reflects only the
        VRF outputs that landed early enough to stabilise. evolving_nonce
        continues to move regardless (it is the running hash of ALL VRF
        outputs in the epoch).
        """
        state = genesis_praos_state(
            GENESIS_HASH,
            EPOCH_LENGTH,
            SECURITY_PARAM,
            ACTIVE_SLOT_COEFF,
        )

        # Block 1 at slot 10 (inside window — both nonces advance).
        state1 = reupdate_praos_state(
            state,
            slot=10,
            block_hash=_hash32(b"f1-h"),
            prev_hash=_hash32(b"f0-h"),
            vrf_output=_vrf(b"f1"),
        )
        candidate_at_freeze = state1.candidate_nonce
        assert candidate_at_freeze == state1.evolving_nonce

        # Block 2 at slot 95 — past the freeze point (95 + 6 >= 100).
        state2 = reupdate_praos_state(
            state1,
            slot=95,
            block_hash=_hash32(b"f2-h"),
            prev_hash=_hash32(b"f1-h"),
            vrf_output=_vrf(b"f2"),
        )
        # evolving keeps moving …
        assert state2.evolving_nonce != state1.evolving_nonce
        # … but candidate is FROZEN at the value from block 1.
        assert state2.candidate_nonce == candidate_at_freeze
        assert state2.candidate_nonce != state2.evolving_nonce

    def test_epoch_boundary_uses_candidate_not_evolving(self):
        """At tick: new epoch_nonce derives from candidate (frozen), not evolving."""
        state = genesis_praos_state(
            GENESIS_HASH,
            EPOCH_LENGTH,
            SECURITY_PARAM,
            ACTIVE_SLOT_COEFF,
        )
        # Block before freeze.
        state = reupdate_praos_state(
            state,
            slot=10,
            block_hash=_hash32(b"a-h"),
            prev_hash=_hash32(b"a0-h"),
            vrf_output=_vrf(b"a"),
        )
        candidate_at_freeze = state.candidate_nonce
        # Block AFTER freeze — evolving moves, candidate frozen.
        state = reupdate_praos_state(
            state,
            slot=95,
            block_hash=_hash32(b"b-h"),
            prev_hash=_hash32(b"a-h"),
            vrf_output=_vrf(b"b"),
        )
        assert state.candidate_nonce == candidate_at_freeze
        assert state.evolving_nonce != candidate_at_freeze

        # Tick to next epoch: epoch_nonce = candidate (lastEpochBlockNonce = neutral)
        ticked = tick_praos_state(state, new_epoch=1)
        assert ticked.epoch_nonce == candidate_at_freeze
        # evolving carries over unchanged across the boundary.
        assert ticked.evolving_nonce == state.evolving_nonce
        # candidate carries over unchanged across the boundary.
        assert ticked.candidate_nonce == candidate_at_freeze

    def test_consecutive_blocks_diverge_when_vrf_outputs_differ(self):
        """Same starting state + different VRF outputs ⇒ different evolved state.

        This is the most direct anti-regression test for the original bug:
        every block with a distinct VRF output MUST produce a distinct
        evolving_nonce.
        """
        state = genesis_praos_state(
            GENESIS_HASH,
            EPOCH_LENGTH,
            SECURITY_PARAM,
            ACTIVE_SLOT_COEFF,
        )
        a = reupdate_praos_state(
            state,
            slot=5,
            block_hash=_hash32(b"a"),
            prev_hash=_hash32(b"a-prev"),
            vrf_output=_vrf(b"vrf-a"),
        )
        b = reupdate_praos_state(
            state,
            slot=5,
            block_hash=_hash32(b"b"),
            prev_hash=_hash32(b"b-prev"),
            vrf_output=_vrf(b"vrf-b"),
        )
        assert a.evolving_nonce != b.evolving_nonce
        assert a.candidate_nonce != b.candidate_nonce


# ---------------------------------------------------------------------------
# ChainDB publish boundary — the actual bug surface
# ---------------------------------------------------------------------------


class TestChainDBPublishBoundary:
    """The praos_state_tvar must publish per-block PraosState motion.

    The original bug: ChainDB._process_block evolved the full PraosState
    via LedgerSeq.extend(), then published only epoch_nonce to
    praos_nonce_tvar — so downstream consumers (forge loop) saw a static
    nonce within the epoch, even though candidate/evolving were updating
    in the checkpoint underneath. The fix: publish the FULL state via a
    parallel praos_state_tvar.
    """

    def _build_chaindb(self, tmp_path):
        from vibe.cardano.storage.chaindb import ChainDB
        from vibe.cardano.storage.immutable import ImmutableDB
        from vibe.cardano.storage.ledger import LedgerDB
        from vibe.cardano.storage.volatile import VolatileDB

        immutable = ImmutableDB(base_dir=tmp_path / "immutable", epoch_size=100)
        volatile = VolatileDB(db_dir=None)
        ledger = LedgerDB(k=SECURITY_PARAM)
        chain_db = ChainDB(
            immutable_db=immutable,
            volatile_db=volatile,
            ledger_db=ledger,
            k=SECURITY_PARAM,
        )
        chain_db.init_praos_state(
            genesis_hash=GENESIS_HASH,
            epoch_length=EPOCH_LENGTH,
            security_param=SECURITY_PARAM,
            active_slot_coeff=ACTIVE_SLOT_COEFF,
        )
        return chain_db

    def test_praos_state_tvar_published_at_init(self, tmp_path):
        """init_praos_state populates BOTH the bytes TVar and the state TVar."""
        chain_db = self._build_chaindb(tmp_path)
        # Legacy bytes TVar.
        assert chain_db.praos_nonce_tvar.value == GENESIS_HASH
        # New state TVar.
        ps = chain_db.praos_state_tvar.value
        assert ps is not None
        assert isinstance(ps, PraosState)
        assert ps.epoch_nonce == GENESIS_HASH
        assert ps.candidate_nonce == GENESIS_HASH
        assert ps.evolving_nonce == GENESIS_HASH

    @pytest.mark.asyncio
    async def test_per_block_state_motion_visible_through_tvar(self, tmp_path):
        """Apply 5 blocks; assert candidate_nonce moves per block on the state TVar.

        This is the most direct integration check for the original bug:
        the candidate_nonce visible to downstream consumers (forge loop)
        MUST change after every block within the epoch, even though
        epoch_nonce stays constant. Pre-fix this was hidden inside the
        LedgerSeq checkpoint and never published to the kernel TVar.
        """
        db = self._build_chaindb(tmp_path)
        db.start_chain_sel_runner()
        try:
            prev = GENESIS_HASH
            initial_state = db.praos_state_tvar.value
            assert initial_state is not None
            initial_candidate = initial_state.candidate_nonce
            initial_evolving = initial_state.evolving_nonce
            initial_epoch_nonce = initial_state.epoch_nonce

            seen_candidates: list[bytes] = [initial_candidate]
            for n in range(1, 6):
                blk = _hash32(f"int-blk-{n}".encode())
                vrf = _vrf(f"int-vrf-{n}".encode())
                result = db.add_block(
                    slot=n,
                    block_hash=blk,
                    predecessor_hash=prev,
                    block_number=n,
                    cbor_bytes=blk * 2,  # any non-empty cbor
                    vrf_output=vrf,
                )
                assert result.adopted is True
                ps = db.praos_state_tvar.value
                assert ps is not None
                # epoch_nonce stays frozen within the epoch.
                assert ps.epoch_nonce == initial_epoch_nonce
                # candidate_nonce MUST advance each block (all slots
                # are well inside the stability window).
                assert ps.candidate_nonce != seen_candidates[-1]
                # evolving_nonce also advances.
                assert ps.evolving_nonce != initial_evolving
                seen_candidates.append(ps.candidate_nonce)
                prev = blk

            # All 5 published candidates must be pairwise distinct
            # (i.e. nonce moved on every single block).
            assert len(set(seen_candidates)) == 6

            # Final consistency check: state TVar value matches the
            # LedgerSeq tip state byte-for-byte.
            tip_state = db._ledger_seq.tip_state()
            assert db.praos_state_tvar.value == tip_state
            assert db.praos_nonce_tvar.value == tip_state.epoch_nonce
        finally:
            db.stop_chain_sel_runner()

    @pytest.mark.asyncio
    async def test_missing_vrf_refuses_advance(self, tmp_path):
        """A block with empty VRF output must NOT silently advance the chain.

        Pre-fix: the simple-extension path logged a WARNING and skipped
        nonce update, but still advanced tip_tvar — so the tip moved
        forward while the nonce stayed frozen. This is the original
        silent-poisoning vector. Post-fix: the missing-VRF case raises
        ValueError, which add_block re-raises to the caller.
        """
        db = self._build_chaindb(tmp_path)
        db.start_chain_sel_runner()
        try:
            blk = _hash32(b"no-vrf-block")
            with pytest.raises(ValueError, match="no VRF output"):
                db.add_block(
                    slot=1,
                    block_hash=blk,
                    predecessor_hash=GENESIS_HASH,
                    block_number=1,
                    cbor_bytes=blk * 2,
                    vrf_output=b"",  # empty — must trigger hard failure
                )

            # The tip must NOT have advanced to the empty-VRF block.
            tip = db.tip_tvar.value
            assert tip is None or tip.block_hash != blk
            # State TVar should still reflect the genesis state — neither
            # the candidate nor the evolving nonce moved.
            ps = db.praos_state_tvar.value
            assert ps is not None
            assert ps.candidate_nonce == GENESIS_HASH
            assert ps.evolving_nonce == GENESIS_HASH
        finally:
            db.stop_chain_sel_runner()


# ---------------------------------------------------------------------------
# Integration: epoch-boundary nonce match against the obelisk-confirmed value
# ---------------------------------------------------------------------------


# Confirmed by the obelisk Haskell node for preview epoch 1318.
PREVIEW_EPOCH_1318_NONCE_HEX = "f9d4b9a9e2088f2b163364b1e219d0bff9e4aeb1ca5610d2464d8b39f9ac8ebe"


@pytest.mark.skipif(
    True,
    reason=(
        "Requires preview-net block fixtures spanning the 1317→1318 "
        "boundary. Add the fixtures and remove the skip to enable. "
        "Expected epoch-1318 nonce: " + PREVIEW_EPOCH_1318_NONCE_HEX
    ),
)
def test_preview_epoch_1318_nonce_matches_obelisk():
    """End-to-end: replay preview blocks across 1317→1318 boundary.

    When fixtures are available, this test asserts that the computed
    epoch-1318 nonce matches the value the Haskell obelisk node
    independently produced — the single highest-fidelity end-to-end
    check for the nonce evolution path.
    """
    raise NotImplementedError(
        "Block fixtures not present. Expected nonce: " + PREVIEW_EPOCH_1318_NONCE_HEX
    )
