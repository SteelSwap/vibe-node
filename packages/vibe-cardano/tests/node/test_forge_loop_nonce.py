"""The epoch nonce the forge loop's leader check gets (FORGE-2, interim until M7.8.15).

Praos's ``checkIsLeader`` proves ``mkInputVRF slot eta0`` with ``eta0 =
praosStateEpochNonce`` of the ticked chain-dependent state (Praos.hs:408-430).
Ticking into a new epoch sets ``praosStateEpochNonce = praosStateCandidateNonce
⭒ praosStateLastEpochBlockNonce`` (tickChainDepState, Praos.hs:447-462 at
ouroboros-consensus 88ae3dbc); inside the epoch the nonce is unchanged.

The forge loop reads the ChainDB's published ``PraosState``
(``praos_state_tvar``, wired in production by chaindb.py and run.py), so these
cases wire it, with an epoch nonce, a candidate nonce and a last-epoch-block
nonce that are all different, and record the ``eta0`` the leader check sees.
"""

from __future__ import annotations

import hashlib
from typing import Any

import pytest

from vibe.cardano.consensus.praos_state import NEUTRAL, PraosState
from vibe.cardano.ledger.core.base_types import Nonce
from vibe.cardano.node import forge as forge_mod

from .test_forge_loop_hotkey import _run

EPOCH_LENGTH = 10_000  # the harness's NodeConfig and SlotConfig epoch length

EPOCH_NONCE = b"\xe1" * 32
CANDIDATE_NONCE = b"\xc1" * 32
LAST_EPOCH_BLOCK_NONCE = b"\xb1" * 32


def _state(current_epoch: int, last_epoch_block_nonce: bytes = LAST_EPOCH_BLOCK_NONCE) -> Any:
    return PraosState(
        epoch_nonce=EPOCH_NONCE,
        evolving_nonce=b"\xa1" * 32,
        candidate_nonce=CANDIDATE_NONCE,
        lab_nonce=b"\xd1" * 32,
        last_epoch_block_nonce=last_epoch_block_nonce,
        current_epoch=current_epoch,
        epoch_length=EPOCH_LENGTH,
        security_param=1,
        active_slot_coeff=0.999,
    )


def _eta0s(monkeypatch: pytest.MonkeyPatch, start_slot: int, state: Any) -> tuple[Any, set[Any]]:
    """Run the loop on ``state``; the run and every ``eta0`` its leader check proved with."""
    seen: list[Any] = []
    real = forge_mod.InterimPraosLeaderProtocol.check_is_leader

    def spy(self: Any, cfg: Any, can_be_leader: Any, slot: int, ticked: Any) -> Any:
        seen.append(ticked.epoch_nonce)
        return real(self, cfg, can_be_leader, slot, ticked)

    monkeypatch.setattr(forge_mod.InterimPraosLeaderProtocol, "check_is_leader", spy)
    run = _run(monkeypatch, start_slot=start_slot, praos_state=state)
    assert seen
    return run, set(seen)


def test_inside_the_epoch_the_nonce_is_the_states_epoch_nonce(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Slots in the published state's epoch: ``eta0 = praosStateEpochNonce``, not the
    candidate, the last-epoch-block nonce, the bytes TVar's (zeros) or NeutralNonce.
    """
    run, seen = _eta0s(monkeypatch, 100, _state(current_epoch=0))
    assert seen == {Nonce(EPOCH_NONCE)}
    assert run.added  # the leader check ran on the forged slots' nonce too


def test_a_later_epoch_ticks_candidate_with_last_epoch_block_nonce(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Slots one epoch past the published state (the tip is already in that epoch, so
    FORGE-6 gates 3 and 4 let them through): the ticked ``eta0`` is
    ``candidateNonce ⭒ lastEpochBlockNonce``, Blake2b-256 of the two, not the
    candidate nonce alone.
    """
    _run_, seen = _eta0s(monkeypatch, EPOCH_LENGTH + 100, _state(current_epoch=0))
    combined = hashlib.blake2b(CANDIDATE_NONCE + LAST_EPOCH_BLOCK_NONCE, digest_size=32).digest()
    assert seen == {Nonce(combined)}


def test_a_neutral_last_epoch_block_nonce_is_the_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``x ⭒ NeutralNonce = x``: with no last-epoch-block nonce yet, the ticked
    ``eta0`` is the candidate nonce.
    """
    _run_, seen = _eta0s(
        monkeypatch, EPOCH_LENGTH + 100, _state(current_epoch=0, last_epoch_block_nonce=NEUTRAL)
    )
    assert seen == {Nonce(CANDIDATE_NONCE)}
