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
Haskell's bytes. The governance state has no typed decoder on ``main`` yet (m7.1.4's
credentials), so it is read by a stand-in walk over its seven fields: the proposals and
the committee vibe runs on are the generator's typed values, checked first to encode to
the ticked state's own bytes; the constitution and the parameters are decoded from their
slices. ``AccountAddress`` bytes come from the generator's ``standin_account_address``.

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

from vibe.cardano.binary.decoder import VersionedDecoder, decode_strict_maybe
from vibe.cardano.ledger.core.address import AccountAddress, AccountId
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.credential import KeyHashObj, ScriptHashObj
from vibe.cardano.ledger.core.keys import KeyHash, ScriptHash
from vibe.cardano.ledger.core.tx_in import TxId
from vibe.cardano.ledger.eras.conway.governance import _wire as w
from vibe.cardano.ledger.eras.conway.governance.drep_pulser import (
    DRPulsing,
    finish_drep_pulser,
    fresh_drep_pulser,
)
from vibe.cardano.ledger.eras.conway.governance.enact import RatifyState, encode_ratify_state
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    Anchor,
    GovActionId,
    InfoAction,
    ProposalProcedure,
)
from vibe.cardano.ledger.eras.conway.governance.proposals import (
    GovActionState,
    decode_prev_gov_action_ids,
    empty_proposals,
    proposals_add_action,
    to_prev_gov_action_ids,
)
from vibe.cardano.ledger.eras.conway.governance.state import decode_committee
from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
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


def _gov_fields(nes: Any) -> dict[str, bytes]:
    """The seven ``ConwayGovState`` field slices, and the ``DRComplete`` ratify state's."""
    raw = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state.raw
    f = rv.list_fields(raw, 7)
    roots, omap = rv.list_fields(f[0], 2)
    _snap, rs = rv.list_fields(f[6], 2)
    return {
        "roots": roots,
        "omap": omap,
        "committee": f[1],
        "constitution": f[2],
        "cur": f[3],
        "prev": f[4],
        "ratify_state": rs,
    }


def _ratify(nes: Any, f: dict[str, bytes], props: Any, committee: Any) -> RatifyState:
    """Vibe's fresh pulser over the ticked state, finished with vibe's RATIFY."""
    gov = SimpleNamespace(
        cgs_proposals=props,
        cgs_committee=committee,
        cgs_constitution=w.dec_constitution(VersionedDecoder(f["constitution"], 10)),
        cgs_cur_pparams=ConwayPParams.decode(VersionedDecoder(f["cur"], 10)),
        cgs_prev_pparams=ConwayPParams.decode(VersionedDecoder(f["prev"], 10)),
    )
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
    f = _gov_fields(nes)
    spec = rv.CASES[case]
    roots = decode_prev_gov_action_ids(VersionedDecoder(f["roots"], 9))
    with rv.standin_account_address():
        props = rv.typed_proposals(case, nes, empty_proposals())
        # the typed inputs are, byte for byte, the ones Haskell ran RATIFY over
        assert w.enc_seq(list(props.p_props.values()), _enc_gas) == f["omap"]
        assert to_prev_gov_action_ids(props.p_roots) == roots
        assert rv._enc_committee(spec.committee) == f["committee"]
        rs = _ratify(nes, f, props, spec.committee)
        assert encode_ratify_state(rs) == f["ratify_state"]
    names = _names(case, nes)
    assert [names[g.gas_id] for g in rs.rs_enacted] == spec.expect_enacted
    assert sorted(names[g] for g in rs.rs_expired) == sorted(spec.expect_expired)
    assert rs.rs_enact_state.ens_treasury == Coin(0)  # the base case
    assert rs.rs_delayed == any(
        type(g.gas_proposal_procedure.gov_action).__name__
        in {"NoConfidence", "HardForkInitiation", "UpdateCommittee", "NewConstitution"}
        for g in rs.rs_enacted
    )


def _enc_gas(gas: GovActionState) -> bytes:
    from vibe.cardano.ledger.eras.conway.governance.proposals import encode_gov_action_state

    return encode_gov_action_state(gas)


def test_mixed_enact_effects() -> None:
    """ENACT's effects in the ``mixed`` case, spelled out (the bytes already agree)."""
    row = next(r for r in ROWS if r["case"] == "mixed")
    nes = nes_codec.decode_new_epoch_state(bytes.fromhex(row["nes_cbor"]), nes_codec.CONWAY)
    f = _gov_fields(nes)
    with rv.standin_account_address():
        rs = _ratify(nes, f, rv.typed_proposals("mixed", nes, empty_proposals()), rv.committee())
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


def _info_proposals(omap: bytes) -> list[GovActionState]:
    """The ``InfoAction`` proposals of ``drep_pulser_vectors`` (no votes), by a walk."""
    d = VersionedDecoder(omap, 9)
    n = d.decode_list_len()
    out: list[GovActionState] = []
    for _ in range(n):
        assert d.decode_list_len() == 7
        assert d.decode_list_len() == 2
        g = GovActionId(TxId(d.decode_bytes()), d.decode_word())
        assert [d.decode_map_len() for _ in range(3)] == [0, 0, 0]
        assert d.decode_list_len() == 4
        deposit = d.decode_word()
        ra = d.decode_bytes()
        assert (d.decode_list_len(), d.decode_word()) == (1, 6)  # InfoAction
        d.decode_term()
        h = ra[1:]
        cred = ScriptHashObj(ScriptHash(h)) if ra[0] & 0x10 else KeyHashObj(KeyHash(h))
        proc = ProposalProcedure(
            Coin(deposit),
            AccountAddress(ra[0] & 0x0F, AccountId(cred)),
            InfoAction(),
            Anchor("", bytes(32)),
        )
        out.append(GovActionState(g, {}, {}, {}, proc, d.decode_word(), d.decode_word()))
    return out


def test_drep_pulser_synthetic_ratify_state_matches_haskell() -> None:
    row = next(r for r in PULSER_ROWS if r["case"] == "synthetic")
    nes = nes_codec.decode_new_epoch_state(bytes.fromhex(row["nes_cbor"]), nes_codec.CONWAY)
    f = _gov_fields(nes)
    # the devnet genesis committee: no members, threshold 0 (conway-genesis.json)
    committee = decode_strict_maybe(VersionedDecoder(f["committee"], 9), decode_committee)
    assert committee is not None and dict(committee.committee_members) == {}
    assert rv._enc_committee(committee) == f["committee"]
    gas = _info_proposals(f["omap"])
    assert len(gas) == 6
    props = empty_proposals()
    for g in gas:
        nxt = proposals_add_action(g, props)
        assert nxt is not None
        props = nxt
    rs = _ratify(nes, f, props, committee)
    assert (rs.rs_enacted, rs.rs_expired, rs.rs_delayed) == ((), frozenset(), False)
    assert encode_ratify_state(rs) == f["ratify_state"]
