"""M7.4.16b (VNODE-662): the RATIFY half of vibe's DRep pulser against Haskell's, offline.

Every frozen 11.2.4 ledger-oracle state that holds a fresh pulser is used: the DRep
pulser's own (``tests/conformance/vectors/ledger/drep-pulser``), RATIFY's
(``.../ledger/ratify``, M7.4.17) and the active-voting-stake cases
(``.../ledger/drep-pulser-ratify``, ``python -m vibe.tools.oracle.drep_pulser_ratify_vectors``).
Each is a devnet snapshot, edited, ticked across the boundary into epoch 3 by Haskell:
EPOCH ends with ``setFreshDRepPulsingState``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance.hs:462-520;
Rules/Epoch.hs:376), and the ``NewEpochState`` encoder finishes that pulser
(``EncCBOR (DRepPulsingState era)``, Governance/DRepPulser.hs:468-472: ``finishDRepPulser``
:388-430, then ``Rec DRComplete``), so the answered bytes are what Haskell writes for its
running pulser.

From the same state vibe builds its own fresh pulser (``fresh_drep_pulser``, with its
default RATIFY: no rule is passed in), pulses it once per tick with Haskell's pulse size
(``pulseDRepPulsingState`` :494-503), and after every pulse, while it is still running
and once it completes, requires:

* the ``RatifyState`` of ``finishDRepPulser`` to be Haskell's bytes;
* the governance state holding that pulser, with the future parameters re-predicted from
  it (``predictFuturePParams``, Governance.hs:300-327: a lazy thunk over the pulser's
  RATIFY), to be Haskell's ``ConwayGovState`` bytes;
* the whole ``NewEpochState`` holding it to be Haskell's bytes.

The same runs over the state store, where the pulser pages its frozen ``drep_pulser``
group by key.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from vibe.cardano.binary.decoder import Version, decode_full
from vibe.cardano.ledger.core.state.governance import PotentialPParamsUpdate
from vibe.cardano.ledger.eras.conway.governance.drep_pulser import (
    DRComplete,
    DRPulsing,
    finish_drep_pulser,
    fresh_drep_pulser,
    pulse_drep_pulsing_state,
)
from vibe.cardano.ledger.eras.conway.governance.enact import encode_ratify_state
from vibe.cardano.ledger.eras.conway.governance.state import (
    ConwayGovState,
    decode_conway_gov_state,
    encode_conway_gov_state,
    predict_future_pparams,
)
from vibe.cardano.ledger.eras.conway.rules.ratify import ratify_transition
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.cardano.ledger.state_store import StateStore
from vibe.cardano.ledger.state_store.snapshots import FrozenMap

pytestmark = pytest.mark.conformance

REPO = Path(__file__).resolve().parents[2]
VECTORS = REPO / "tests/conformance/vectors/ledger"
SETS = ("drep-pulser", "ratify", "drep-pulser-ratify")
DEVNET_K = 5  # tests/conformance/vectors/ledger/devnet-conway/env/shelley-genesis.json
ROWS = [
    (s, json.loads(line))
    for s in SETS
    for line in (VECTORS / s / "ticked.oracle.jsonl").read_text().splitlines()
]
IDS = [f"{s}-{r['case']}" for s, r in ROWS]


def _gov(raw: bytes) -> ConwayGovState:
    """The ``NewEpochState``'s ``ConwayGovState``, typed; it encodes back to its own bytes."""
    nes = nes_codec.decode_new_epoch_state(raw, nes_codec.CONWAY)
    g = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state.raw
    gov = decode_full(Version(9), "ConwayGovState", decode_conway_gov_state, g)
    assert encode_conway_gov_state(gov) == g
    assert isinstance(gov.cgs_drep_pulsing_state, DRComplete)
    assert isinstance(gov.cgs_future_pparams, PotentialPParamsUpdate)
    return gov


def _epoch_state(nes: Any, gov: ConwayGovState) -> Any:
    """What ``setFreshDRepPulsingState`` reads, after EPOCH's other steps.

    The ticked state is that one: ``setFreshDRepPulsingState`` is EPOCH's last step
    (Epoch.hs:376) and changes only the pulser and the future parameters.
    """
    es = nes.nes_es
    ls = es.es_l_state
    return SimpleNamespace(
        es_l_state=SimpleNamespace(
            ls_utxo_state=SimpleNamespace(
                utxos_instant_stake=ls.ls_utxo_state.utxos_instant_stake, utxos_gov_state=gov
            ),
            ls_cert_state=ls.ls_cert_state,
        ),
        es_chain_account_state=es.es_chain_account_state,
    )


def _with_gov(nes: Any, gov: Any) -> Any:
    es = nes.nes_es
    ls = es.es_l_state
    us = dataclasses.replace(ls.ls_utxo_state, utxos_gov_state=gov)
    return dataclasses.replace(
        nes, nes_es=dataclasses.replace(es, es_l_state=dataclasses.replace(ls, ls_utxo_state=us))
    )


def _check(raw: bytes, nes: Any, gov: ConwayGovState) -> int:
    """Pulse vibe's fresh pulser to completion; every state must write Haskell's bytes."""
    haskell = gov.cgs_drep_pulsing_state
    assert isinstance(haskell, DRComplete)
    hs_ratify = encode_ratify_state(haskell.ratify_state)
    p = fresh_drep_pulser(
        nes.nes_el,
        nes.nes_es.es_snapshots.ss_stake_mark_pool_distr,
        _epoch_state(nes, gov),
        SimpleNamespace(security_parameter=DEVNET_K),
    )
    assert p.dp_ratify is ratify_transition  # the default: nothing passed in
    gov_raw = encode_conway_gov_state(gov)
    state: Any = DRPulsing(p)
    pulses = 0
    while True:
        _, rs = finish_drep_pulser(state)
        assert encode_ratify_state(rs) == hs_ratify, pulses
        # ``predictFuturePParams`` over this pulser: lazy, so nothing runs until encoded
        running = predict_future_pparams(
            dataclasses.replace(
                gov, cgs_drep_pulsing_state=state, cgs_future_pparams=PotentialPParamsUpdate(None)
            )
        )
        assert not running.cgs_future_pparams.is_evaluated
        assert encode_conway_gov_state(running) == gov_raw, pulses
        assert nes_codec.encode_new_epoch_state(_with_gov(nes, running), nes_codec.CONWAY) == (
            raw
        ), pulses
        if isinstance(state, DRComplete):
            return pulses
        state = pulse_drep_pulsing_state(state)
        pulses += 1


@pytest.mark.parametrize(("vset", "row"), ROWS, ids=IDS)
def test_running_pulser_writes_haskells_state_in_memory(vset: str, row: dict[str, Any]) -> None:
    raw = bytes.fromhex(row["nes_cbor"])
    nes = nes_codec.decode_new_epoch_state(raw, nes_codec.CONWAY)
    gov = _gov(raw)
    pulses = _check(raw, nes, gov)
    n = len(nes.nes_es.es_l_state.ls_cert_state.dstate.ds_accounts.accounts_map)
    assert pulses >= 1 and (n <= 1 or pulses >= 2)  # completion is reached by pulsing
    # ``Eq (DRepPulsingState era)`` compares finished forms (DRepPulser.hs:461-462)
    p = fresh_drep_pulser(
        nes.nes_el,
        nes.nes_es.es_snapshots.ss_stake_mark_pool_distr,
        _epoch_state(nes, gov),
        SimpleNamespace(security_parameter=DEVNET_K),
    )
    assert finish_drep_pulser(DRPulsing(p))[1] == gov.cgs_drep_pulsing_state.ratify_state


@pytest.mark.parametrize(("vset", "row"), ROWS, ids=IDS)
def test_running_pulser_writes_haskells_state_over_the_store(
    vset: str, row: dict[str, Any], tmp_path: Path
) -> None:
    raw = bytes.fromhex(row["nes_cbor"])
    gov = _gov(raw)
    with StateStore.open(tmp_path) as store:
        nes = nes_codec.decode_new_epoch_state(raw, nes_codec.CONWAY, store)
        p = fresh_drep_pulser(
            nes.nes_el,
            nes.nes_es.es_snapshots.ss_stake_mark_pool_distr,
            _epoch_state(nes, gov),
            SimpleNamespace(security_parameter=DEVNET_K),
        )
        assert isinstance(p.dp_accounts, FrozenMap)  # RATIFY's reAccounts too
        _check(raw, nes, gov)


# ---------------------------------------------------------------------------
# The active-voting-stake cases: what Haskell enacted, and why it is on the margin
# ---------------------------------------------------------------------------

AVS_ROWS = [r for s, r in ROWS if s == "drep-pulser-ratify"]


@pytest.mark.parametrize("row", AVS_ROWS, ids=[r["case"] for r in AVS_ROWS])
def test_active_voting_stake_cases(row: dict[str, Any]) -> None:
    """Imp ``Active voting stake`` (RatifySpec.hs:764-1283) as exact margins.

    vibe's pulser enacts what Haskell's did (``rsEnacted`` by name, the bytes above),
    the DRep and SPO voting stake are the sums of instant stake, balance and returned
    deposits, and the devnet pools' stake is the generator's ``BASE_STAKE``.
    """
    from vibe.tools.oracle import drep_pulser_ratify_vectors as avs
    from vibe.tools.oracle import ratify_vectors as rv

    raw = bytes.fromhex(row["nes_cbor"])
    nes = nes_codec.decode_new_epoch_state(raw, nes_codec.CONWAY)
    gov = _gov(raw)
    case = avs.CASES[row["case"]]
    names = {rv.gid(p.name): p.name for p in case.proposals}
    p = fresh_drep_pulser(
        nes.nes_el,
        nes.nes_es.es_snapshots.ss_stake_mark_pool_distr,
        _epoch_state(nes, gov),
        SimpleNamespace(security_parameter=DEVNET_K),
    )
    assert p.dp_pulse_size == 2  # the filler accounts: the chunking runs
    snap, rs = finish_drep_pulser(DRPulsing(p))
    haskell = gov.cgs_drep_pulsing_state
    assert [names[g.gas_id] for g in rs.rs_enacted] == case.expect_enacted
    assert [names[g.gas_id] for g in haskell.ratify_state.rs_enacted] == case.expect_enacted
    assert rs.rs_expired == frozenset()
    if row["case"] == "drep_active_stake":
        distr = {d: c.un_compact_coin for d, c in snap.ps_drep_distr.items()}
        stake = {k: distr[avs._drep_of(avs.DREPS[k])] for k in avs.DREPS}
        assert stake == {
            "u": 51 * avs.M,  # instant stake only
            "r": 51 * avs.M,  # balance only
            "p": 51 * avs.M,  # a returned deposit only
            "all": 51 * avs.M,  # a third of each, two deposits
            "low": 51 * avs.M - 1,
            "n": 49 * avs.M - avs.NO_CONFIDENCE,
        }
        # ledger #4772: the unregistered DRep's delegator counts for nothing
        assert avs._drep_of(avs.kc("unregistered-drep")) not in distr
    else:
        pools = sorted(snap.ps_pool_distr)
        mark = nes.nes_es.es_snapshots.ss_stake_mark_pool_distr.un_pool_distr
        # SNAP's mark (instant stake and balance) excludes the deposits; the pulser adds them
        assert [mark[q].individual_total_pool_stake.un_compact_coin for q in pools] == [
            avs.S0 - avs.D0,
            avs.S1 - avs.D1,
            avs.BASE_STAKE[2],
        ]
        d0 = avs.D0 - (row["case"] == "spo_active_stake_low")
        assert [snap.ps_pool_distr[q].un_compact_coin for q in pools] == [
            avs.S0 - avs.D0 + d0,
            avs.S1,
            avs.BASE_STAKE[2],
        ]
