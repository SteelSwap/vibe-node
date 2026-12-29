"""The epoch nonce the forge loop's leader check gets (FORGE-2, M7.6.9d).

Praos's ``checkIsLeader`` proves ``mkInputVRF slot eta0`` with ``eta0 =
praosStateEpochNonce`` of the ticked chain-dependent state (Praos.hs:408-430).
``forge`` ticks ``headerStateChainDep`` of the ledger state at ``bcPrevPoint``
to the slot with the slot's ledger view (``getTickedChainDepState``,
NodeKernel/Forge.hs:358-375; the hard fork ``tick``, Protocol.hs:198-240).
Ticking into a new epoch sets ``praosStateEpochNonce = praosStateCandidateNonce
⭒ praosStateLastEpochBlockNonce`` (``tickChainDepState``, Praos.hs:442-468 at
ouroboros-consensus 88ae3dbc); inside the epoch the nonce is unchanged. No
other nonce exists for the forge: no kernel copy, no ChainDB TVar.

Evidence: the node's own ported ChainDB over the frozen 11.2.4 devnet database
(epoch length 500, tip at 1812 in epoch 3): the forker's state at the tip,
ticked to slots of epoch 3 and of epoch 4, and the running loop handing its
leader check exactly the ticked state ``get_ticked_chain_dep_state`` made.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.ledger.core.base_types import NEUTRAL_NONCE, Nonce, nonce_combine
from vibe.cardano.node import forge as forge_mod
from vibe.cardano.node.forge_loop import get_ledger_view, get_ticked_chain_dep_state
from vibe.cardano.storage.ledger_db.api import SpecificPoint

from .forge_harness import DEVNET_TIP_SLOT, run_loop, with_devnet_chain_db
from .test_node import _make_pool_keys


def _eta0(ticked: Any) -> Nonce:
    praos = ticked.per_era.current.current_state
    return praos.ticked_praos_state_chain_dep_state.praos_state_epoch_nonce


@pytest.mark.golden
def test_the_ticked_epoch_nonce_of_the_state_at_bc_prev_point(tmp_path: Path) -> None:
    """Inside epoch 3 ``eta0`` is the state's epoch nonce; in epoch 4 it is
    ``candidate ⭒ lastEpochBlock`` of the state at 1812, and the ticked state is
    Conway's with the slot's ledger view.
    """

    def body(config: Any, chain_db: Any) -> dict[int, Any]:
        cfg = config.protocol_info.pinfo_config
        with chain_db.with_read_only_forker_at_point(
            SpecificPoint(chain_db.get_tip_point())
        ) as forker:
            unticked = forker.roforker_get_ledger_state()
        out = {"state": unticked.header_state.header_state_chain_dep.current.current_state}
        for slot in (DEVNET_TIP_SLOT + 1, 1999, 2000, 2100):
            view = get_ledger_view(lambda _ev: None, cfg, slot, unticked)
            ticked = get_ticked_chain_dep_state(cfg, slot, unticked, view)
            assert len(ticked.per_era.past) == CardanoEra.CONWAY
            praos = ticked.per_era.current.current_state
            assert praos.ticked_praos_state_ledger_view == view.per_era.current.current_state
            out[slot] = _eta0(ticked)
        return out

    out = with_devnet_chain_db(tmp_path, body)
    st = out["state"]
    assert st.praos_state_epoch_nonce != NEUTRAL_NONCE
    assert out[DEVNET_TIP_SLOT + 1] == out[1999] == st.praos_state_epoch_nonce
    next_eta0 = nonce_combine(
        st.praos_state_candidate_nonce, st.praos_state_last_epoch_block_nonce
    )
    assert next_eta0 != st.praos_state_epoch_nonce
    assert out[2000] == out[2100] == next_eta0


def test_the_leader_check_gets_the_ticked_state_get_ticked_chain_dep_state_made(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The loop passes the ticked state on unchanged: the ``eta0`` the leader check
    proves with is the ticked state's.
    """
    seen: list[Nonce] = []
    real = forge_mod.HardForkLeaderCheck.check_is_leader

    def spy(self: Any, cfg: Any, can_be_leader: Any, slot: int, ticked: Any) -> Any:
        seen.append(_eta0(ticked))
        return real(self, cfg, can_be_leader, slot, ticked)

    monkeypatch.setattr(forge_mod.HardForkLeaderCheck, "check_is_leader", spy)
    nonce = Nonce(b"\xe1" * 32)
    run = run_loop(_make_pool_keys(), epoch_nonce=nonce, slots=4)
    assert seen == [nonce] * 4
    assert run.blocks  # the leader check ran on the forged slots' nonce too
