"""M7.4.17 (VNODE-549): vibe's RATIFY and ENACT against Haskell's, offline.

``tests/conformance/vectors/ledger/ratify/ticked.oracle.jsonl`` holds, for each case of
``python -m vibe.tools.oracle.ratify_vectors`` (cases in its docstring), the
``NewEpochState`` the 11.2.4 ledger oracle answered after ticking an edited devnet
snapshot into epoch 3. EPOCH ends with ``setFreshDRepPulsingState``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Epoch.hs:376) and
the encoder finishes that pulser (``finishDRepPulser``, Governance/DRepPulser.hs:388-430,
468-472), so the state's ``DRComplete`` carries Haskell's ``RatifyState``: RATIFY
(Rules/Ratify.hs:309-361) over the case's proposals, ENACT (Rules/Enact.hs:83-116)
applied to each one it ratified.

From the same state vibe builds the fresh pulser (``fresh_drep_pulser`` with
``rules.ratify.ratify_transition``), finishes it, and requires its ``RatifyState`` to be
Haskell's bytes. The ticked governance state is decoded typed (``DecCBOR (ConwayGovState
era)``, Governance.hs:341-356) and must encode back to its own bytes; the generator's
typed proposals and committee are checked first to equal it, and vibe's RATIFY runs on
it.

The DRep pulser's frozen ``synthetic`` vector (six ``InfoAction`` proposals,
``tests/conformance/vectors/ledger/drep-pulser``) is checked the same way: its
``RatifyState`` is the base case's (nothing enacted, nothing expired, ``ensTreasury``
0).
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from vibe.cardano.binary.decoder import Version, decode_full
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.eras.conway.governance.drep_pulser import (
    DRComplete,
    DRPulsing,
    finish_drep_pulser,
    fresh_drep_pulser,
)
from vibe.cardano.ledger.eras.conway.governance.enact import RatifyState, encode_ratify_state
from vibe.cardano.ledger.eras.conway.governance.procedures import GovActionId, InfoAction
from vibe.cardano.ledger.eras.conway.governance.proposals import (
    empty_proposals,
    encode_proposals,
)
from vibe.cardano.ledger.eras.conway.governance.state import (
    ConwayGovState,
    decode_conway_gov_state,
    encode_conway_gov_state,
)
from vibe.cardano.ledger.eras.conway.rules.ratify import ratify_transition
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.tools.oracle import ratify_vectors as rv

pytestmark = pytest.mark.conformance

REPO = Path(__file__).resolve().parents[2]
VECTORS = REPO / "tests/conformance/vectors/ledger/ratify/ticked.oracle.jsonl"
PULSER_VECTORS = REPO / "tests/conformance/vectors/ledger/drep-pulser/ticked.oracle.jsonl"
DEVNET_K = 5  # tests/conformance/vectors/ledger/devnet-conway/env/shelley-genesis.json
ROWS = [json.loads(line) for line in VECTORS.read_text().splitlines()]
PULSER_ROWS = [json.loads(line) for line in PULSER_VECTORS.read_text().splitlines()]


def _gov(nes: Any) -> ConwayGovState:
    """The state's ``ConwayGovState``, decoded typed; it encodes back to Haskell's bytes."""
    raw = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state.raw
    gov = decode_full(Version(9), "ConwayGovState", decode_conway_gov_state, raw)
    assert encode_conway_gov_state(gov) == raw
    return gov


def _haskell_ratify_state(gov: ConwayGovState) -> bytes:
    """The ``RatifyState`` of Haskell's ``DRComplete``, as bytes."""
    pulsing = gov.cgs_drep_pulsing_state
    assert isinstance(pulsing, DRComplete)
    return encode_ratify_state(pulsing.ratify_state)


def _ratify(nes: Any, gov: ConwayGovState) -> RatifyState:
    """Vibe's fresh pulser over the ticked state, finished with vibe's RATIFY."""
    es = nes.nes_es
    ls = es.es_l_state
    epoch_state = SimpleNamespace(
        es_l_state=SimpleNamespace(
            ls_utxo_state=SimpleNamespace(
                utxos_instant_stake=ls.ls_utxo_state.utxos_instant_stake, utxos_gov_state=gov
            ),
            ls_cert_state=ls.ls_cert_state,
        ),
        es_chain_account_state=es.es_chain_account_state,
    )
    p = fresh_drep_pulser(
        nes.nes_el,
        es.es_snapshots.ss_stake_mark_pool_distr,
        epoch_state,
        SimpleNamespace(security_parameter=DEVNET_K),
        ratify_transition,
    )
    return finish_drep_pulser(DRPulsing(p))[1]


def _names(case: str, nes: Any) -> dict[GovActionId, str]:
    return {rv.gid(p.name): p.name for p in rv.CASES[case].proposals}


@pytest.mark.parametrize("row", ROWS, ids=[r["case"] for r in ROWS])
def test_ratify_matches_haskell(row: dict[str, Any]) -> None:
    case = row["case"]
    nes = nes_codec.decode_new_epoch_state(bytes.fromhex(row["nes_cbor"]), nes_codec.CONWAY)
    assert nes.nes_el == rv.EPOCH
    gov = _gov(nes)
    spec = rv.CASES[case]
    # the generator's typed inputs are, byte for byte, the ones Haskell ran RATIFY over
    props = rv.typed_proposals(case, nes, empty_proposals())
    assert encode_proposals(props) == encode_proposals(gov.cgs_proposals)
    assert rv._enc_committee(spec.committee) == rv._enc_committee(gov.cgs_committee)
    rs = _ratify(nes, gov)
    assert encode_ratify_state(rs) == _haskell_ratify_state(gov)
    names = _names(case, nes)
    assert [names[g.gas_id] for g in rs.rs_enacted] == spec.expect_enacted
    assert sorted(names[g] for g in rs.rs_expired) == sorted(spec.expect_expired)
    assert rs.rs_enact_state.ens_treasury == Coin(0)  # the base case
    assert rs.rs_delayed == any(
        type(g.gas_proposal_procedure.gov_action).__name__
        in {"NoConfidence", "HardForkInitiation", "UpdateCommittee", "NewConstitution"}
        for g in rs.rs_enacted
    )


def test_mixed_enact_effects() -> None:
    """ENACT's effects in the ``mixed`` case, spelled out (the bytes already agree)."""
    row = next(r for r in ROWS if r["case"] == "mixed")
    nes = nes_codec.decode_new_epoch_state(bytes.fromhex(row["nes_cbor"]), nes_codec.CONWAY)
    rs = _ratify(nes, _gov(nes))
    ens = rs.rs_enact_state
    ada = rv.ADA
    # tw1 to X, then tw3: X twice (testnet 5, mainnet 7: ``Map.mapKeys`` keeps the
    # greater address, mainnet) and Z (tw3, then tw6)
    assert dict(ens.ens_withdrawals) == {
        rv.X: Coin(3_000_000 * ada + 7 * ada),
        rv.Z: Coin(3 * ada),
    }
    pp = ens.ens_cur_pparams
    assert (pp.cpp_key_deposit.un_compact_coin, pp.cpp_n_opt, pp.cpp_max_b_h_size) == (
        500_000,
        100,
        1_200,
    )
    assert ens.ens_prev_gov_action_ids.gr_pparam_update == rv.gid("pc5")
    # tw2 (3M ada) did not fit what tw1 left
    assert nes.nes_es.es_chain_account_state.cas_treasury.un_coin < 6_000_000 * ada


# ---------------------------------------------------------------------------
# The DRep pulser's synthetic vector (six InfoActions)
# ---------------------------------------------------------------------------


def test_drep_pulser_synthetic_ratify_state_matches_haskell() -> None:
    row = next(r for r in PULSER_ROWS if r["case"] == "synthetic")
    nes = nes_codec.decode_new_epoch_state(bytes.fromhex(row["nes_cbor"]), nes_codec.CONWAY)
    gov = _gov(nes)
    # the devnet genesis committee: no members, threshold 0 (conway-genesis.json)
    assert gov.cgs_committee is not None and dict(gov.cgs_committee.committee_members) == {}
    gas = list(gov.cgs_proposals.p_props.values())
    assert len(gas) == 6
    assert all(isinstance(g.gas_proposal_procedure.gov_action, InfoAction) for g in gas)
    assert all(
        not (g.gas_committee_votes or g.gas_drep_votes or g.gas_stake_pool_votes) for g in gas
    )
    rs = _ratify(nes, gov)
    assert (rs.rs_enacted, rs.rs_expired, rs.rs_delayed) == ((), frozenset(), False)
    assert encode_ratify_state(rs) == _haskell_ratify_state(gov)
