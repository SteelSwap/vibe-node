"""TICK and TICKF against the 11.2.4 ledger on real devnet states (m7.4.24).

Three sets of frozen answers, each written by a pinned oracle image its meta names:

* ``tests/conformance/vectors/ledger/tick/`` (``python -m vibe.tools.oracle.tick_vectors``):
  states ticked to chosen slots inside an epoch and across a boundary, some edited so
  that ``solidifyNextEpochPParams`` and ``adoptGenesisDelegs`` change them, or so that
  the previous epoch's parameters, which RUPD's ``startStep`` reads, are not the current
  ones (M7.4.15b);
* ``epoch-boundary/`` and ``epoch-boundary-hardfork/`` (m7.4.13, m7.4.23b): states
  ticked to the first slot of the next epoch, here run through the whole of vibe's
  TICK (``apply_tick``) rather than EPOCH alone;
* ``tests/conformance/vectors/consensus/ledger-view-forecast/`` (plan module 3.11a):
  Haskell's ``ledgerViewForecastAt`` for future slots (``futureForecast``, TICKF) and
  ``protocolLedgerView`` after ``applyChainTick`` (TICK).

The ``EpochInfo`` is the HFC's for the devnet at each state's tip
(``_boundary.devnet_globals``), as the oracle's is. Each pre-state's own Conway gov
state is decoded typed (``test_hard_fork._typed_with_versions``: the credential leaf of
m7.1.4 and the ``DRepState`` leaf of m7.4.23a), so TICK's result is compared with
Haskell's post-state part by part and then as the whole ``NewEpochState``, byte for
byte: the DRep pulser, the proposals and the future parameters across a boundary
included. Slots inside the reward-update window run the reward pulser (M7.4.15b); its
own differential tests are ``eras/shelley/test_rupd_vectors.py``.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder, enforce_size
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.consensus import forecast as fc
from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
from vibe.cardano.consensus.hardfork.history.qry import PastHorizonException
from vibe.cardano.consensus.shelley.ledger import ShelleyLedgerConfig
from vibe.cardano.ledger.core.state_codec import enc_pool_distr
from vibe.cardano.ledger.eras.conway.state.cert_state import enc_conway_cert_state
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.cardano.ledger.eras.shelley.api.forecast import current_forecast, future_forecast
from vibe.cardano.ledger.eras.shelley.api.validation import apply_tick, apply_tick_no_events
from vibe.cardano.ledger.eras.shelley.genesis import shelley_genesis_from_json
from vibe.cardano.ledger.eras.shelley.reward_update import enc_pulsing_rew_update
from vibe.cardano.ledger.small_steps import EventPolicy

from ..shelley._boundary import ENV, ROOT, _load, devnet_globals
from .test_hard_fork import _pparams, _typed_with_versions

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

CONWAY = nes_codec.CONWAY
LEDGER = ROOT / "tests/conformance/vectors/ledger"
FORECAST = ROOT / "tests/conformance/vectors/consensus/ledger-view-forecast"


def _meta(d: Path) -> dict[str, Any]:
    return json.loads((d / "meta.json").read_text()) if (d / "meta.json").exists() else {}


SETS = {s: _meta(LEDGER / s) for s in ("tick", "epoch-boundary", "epoch-boundary-hardfork")}
CASES = [(s, c) for s, m in SETS.items() for c in m.get("cases", [])]


def _files(vset: str, case: dict[str, Any]) -> dict[str, bytes]:
    d = LEDGER / vset / case["name"]
    out = {f: (d / f).read_bytes() for f in case["sha256"]}
    for f, data in out.items():
        assert hashlib.sha256(data).hexdigest() == case["sha256"][f], f
    return out


def _bytes(fn: Any, v: Any) -> bytes:
    e = Encoder(CONWAY.version)
    fn(e, v)
    return e.result()


def _compare(got: Any, post: Any, pd_cbor: bytes, post_cbor: bytes) -> None:
    assert (got.nes_el, got.nes_bprev, got.nes_bcur) == (
        post.nes_el,
        post.nes_bprev,
        post.nes_bcur,
    )
    # nesRu: none, or (in the reward window) the pulser RUPD started (M7.4.15b)
    assert type(got.nes_ru) is type(post.nes_ru)
    if post.nes_ru is not None:
        assert _bytes(enc_pulsing_rew_update, got.nes_ru) == _bytes(
            enc_pulsing_rew_update, post.nes_ru
        )
    assert got.nes_pd == post.nes_pd
    assert _bytes(enc_pool_distr, got.nes_pd) == pd_cbor
    es, want = got.nes_es, post.nes_es
    assert es.es_snapshots == want.es_snapshots
    assert es.es_chain_account_state == want.es_chain_account_state
    cs, want_cs = es.es_l_state.ls_cert_state, want.es_l_state.ls_cert_state
    assert _bytes(enc_conway_cert_state, cs) == _bytes(enc_conway_cert_state, want_cs)
    us, want_us = es.es_l_state.ls_utxo_state, want.es_l_state.ls_utxo_state
    assert (us.utxos_deposited, us.utxos_fees) == (want_us.utxos_deposited, want_us.utxos_fees)
    gov = us.utxos_gov_state
    want_cur, want_prev, want_future = _pparams(want_us.utxos_gov_state.raw)
    assert (gov.cgs_cur_pparams, gov.cgs_prev_pparams) == (want_cur, want_prev)
    assert gov.cgs_future_pparams == want_future
    # and the whole state, the gov state (pulser, proposals, prediction) included
    assert nes_codec.encode_new_epoch_state(got, CONWAY) == post_cbor


def _ids(c: tuple[str, dict[str, Any]]) -> str:
    return f"{c[0]}/{c[1]['name']}"


@pytest.mark.parametrize("case", CASES or [pytest.param(None)], ids=_ids if CASES else None)
def test_tick_matches_haskell(case: tuple[str, dict[str, Any]] | None) -> None:
    """``applyTick`` (TICK under ``ValidateNone``) of the pre-state to the case's slot
    gives Haskell's post-state.
    """
    if case is None:
        pytest.skip("tick vectors not recorded")
    vset, c = case
    files = _files(vset, c)
    pre = nes_codec.decode_new_epoch_state(files["pre.nes.cbor"], CONWAY)
    post = nes_codec.decode_new_epoch_state(files["post.nes.cbor"], CONWAY)
    g = devnet_globals(c["tip_slot"])
    got, events = apply_tick(
        EventPolicy.EVENT_POLICY_RETURN, g, _typed_with_versions(pre), c["tick_slot"]
    )
    assert events == ()  # startStep tells nothing; NEWEPOCH's events are not produced yet
    _compare(got, post, files["post.pd.cbor"], files["post.nes.cbor"])


def _tick_case(name: str) -> tuple[Any, Any]:
    c = next(c for c in SETS["tick"]["cases"] if c["name"] == name)
    files = _files("tick", c)
    return (
        nes_codec.decode_new_epoch_state(files["pre.nes.cbor"], CONWAY),
        nes_codec.decode_new_epoch_state(files["post.nes.cbor"], CONWAY),
    )


def test_the_tick_vectors_are_not_vacuous() -> None:
    """What Haskell did, read from its own post-states: solidified updates, adopted
    genesis delegations, a boundary at 1900 and none at 1350/1400.
    """
    if not SETS["tick"]:
        pytest.skip("tick vectors not recorded")
    assert SETS["tick"]["oracle"]["target"] == "cardano-node 11.2.4"
    gov = lambda n: _pparams(n.nes_es.es_l_state.ls_utxo_state.utxos_gov_state.raw)  # noqa: E731
    pre, post = _tick_case("chain-e1-potential-t874")
    assert type(gov(pre)[2]).__name__ == "PotentialPParamsUpdate"
    assert type(gov(post)[2]).__name__ == "DefinitePParamsUpdate"
    _pre, post = _tick_case("chain-e1-potential-t1000")
    assert gov(post)[0].cpp_max_b_h_size == gov(pre)[0].cpp_max_b_h_size + 1
    _pre, post = _tick_case("chain-e1-potential-none-t874")
    assert type(gov(post)[2]).__name__ == "NoPParamsUpdate"
    ds = lambda n: n.nes_es.es_l_state.ls_cert_state.dstate  # noqa: E731
    sizes = []
    for t in (880, 900, 1000):
        pre, post = _tick_case(f"chain-e1-gendelegs-t{t}")
        sizes.append(len(ds(post).ds_future_gen_delegs))
        assert ds(post).ds_gen_delegs != ds(pre).ds_gen_delegs
    assert sizes == [3, 2, 1]
    for t, el in ((1350, 2), (1400, 2), (1900, 3)):
        _pre, post = _tick_case(f"devnet-conway-t{t}")
        assert post.nes_el == el
    # the reward window (M7.4.15b): RUPD started the pulser, nothing pulsed yet
    for name in ("devnet-conway-t1401", "devnet-conway-t1499", "chain-e1-t901", "chain-e1-t999"):
        _pre, post = _tick_case(name)
        assert type(post.nes_ru).__name__ == "Pulsing", name
        assert len(post.nes_ru.pulser.ans.accum_reward_ans) == 0
    assert _tick_case("devnet-conway-t1401")[1].nes_ru.pulser.free_vars.fv_pool_reward_info


def _reward_pp(p: Any) -> tuple[Any, ...]:
    return (p.cpp_rho, p.cpp_tau, p.cpp_a0, p.cpp_n_opt, p.cpp_protocol_version)


def test_the_prev_pparams_vectors_tell_prev_from_cur() -> None:
    """M7.4.15b: RUPD's ``startStep`` reads ``pr = es ^. prevPParamsEpochStateL`` (Shelley
    LedgerState/PulsingReward.hs:120): ``rho`` (:121-124), ``tau`` (:140), ``a0`` and
    ``nOpt`` (``mkPoolRewardInfo pr``, :144-151, Rewards.hs:382-384) and the protocol
    version (:180, :189, :203). The edited states' previous and current parameters differ in
    all five, and Haskell's own answers tell
    the readings apart: with the edit in ``prevPParams`` its pulser is not the unedited
    state's (``deltaR1`` doubles with ``rho``), with it in ``curPParams`` it is, byte for
    byte. Across the boundary (1900) EPOCH sets ``prevPParams`` to ``curPParams`` (Conway
    Rules/Epoch.hs:328).
    """
    gov = lambda n: _pparams(n.nes_es.es_l_state.ls_utxo_state.utxos_gov_state.raw)  # noqa: E731
    ru = lambda n: _bytes(enc_pulsing_rew_update, n.nes_ru)  # noqa: E731
    _pre, unedited = _tick_case("devnet-conway-t1401")
    pre, prev_post = _tick_case("devnet-conway-prev-pparams-t1401")
    cur, prev, _f = gov(pre)
    assert all(a != b for a, b in zip(_reward_pp(cur), _reward_pp(prev), strict=True))
    assert ru(prev_post) != ru(unedited)
    want, got = unedited.nes_ru.snapshot, prev_post.nes_ru.snapshot
    assert got.rew_delta_r1.un_coin == 2 * want.rew_delta_r1.un_coin  # rho 1/5, not 1/10
    assert got.rew_delta_t1 != want.rew_delta_t1
    assert got.rew_protocol_version != want.rew_protocol_version
    assert prev_post.nes_ru.pulser.free_vars != unedited.nes_ru.pulser.free_vars
    pre, cur_post = _tick_case("devnet-conway-cur-pparams-t1401")
    cur, prev, _f = gov(pre)
    assert all(a != b for a, b in zip(_reward_pp(cur), _reward_pp(prev), strict=True))
    assert ru(cur_post) == ru(unedited)
    pre, post = _tick_case("devnet-conway-prev-pparams-t1900")
    assert gov(post)[1] == gov(pre)[0] != gov(pre)[1]


@pytest.mark.parametrize(
    "name", ["devnet-conway-prev-pparams-t1401", "devnet-conway-cur-pparams-t1401"]
)
def test_reading_the_current_parameters_misses_haskells_pulser(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mutant of M7.4.15b: ``startStep`` reading ``curPParams`` instead of
    ``prevPParams`` gives a ``Pulsing`` update other than Haskell's on both edited states.
    """
    from vibe.cardano.ledger.eras.shelley import pulsing_reward

    c = next(c for c in SETS["tick"]["cases"] if c["name"] == name)
    pre, post = _tick_case(name)
    monkeypatch.setattr(
        pulsing_reward,
        "_prev_pparams",
        lambda es: es.es_l_state.ls_utxo_state.utxos_gov_state.cur_pparams,
    )
    got = apply_tick_no_events(devnet_globals(c["tip_slot"]), _typed_with_versions(pre), 1401)
    assert type(got.nes_ru).__name__ == "Pulsing"
    assert _bytes(enc_pulsing_rew_update, got.nes_ru) != _bytes(
        enc_pulsing_rew_update, post.nes_ru
    )


def test_a_tick_past_the_horizon_fails_as_in_haskell() -> None:
    """The 11.2.4 oracle fails the tick of the devnet state at 1349 to slot 2000 with
    ``PastHorizon`` from ``getTheSlotOfNoReturn`` (vibe.tools.oracle.tick_vectors);
    vibe's TICK raises ``PastHorizonException`` there too.
    """
    pre, _post = _tick_case("devnet-conway-t1350")
    with pytest.raises(PastHorizonException):
        apply_tick_no_events(devnet_globals(1349), _typed_with_versions(pre), 2000)


# ---------------------------------------------------------------------------
# The ledger-view forecast vectors: TICKF (futureForecast) and TICK (applyChainTick)
# ---------------------------------------------------------------------------

ROWS: list[dict[str, Any]] = (
    [json.loads(x) for x in (FORECAST / "forecast.oracle.jsonl").read_text().splitlines()]
    if (FORECAST / "forecast.oracle.jsonl").exists()
    else []
)


def _snapshot(row: dict[str, Any]) -> Any:
    d = VersionedDecoder((LEDGER.parent / row["snapshot"] / "state").read_bytes(), 2)
    enforce_size(d, "snapshot", 2)
    assert d.decode_word8() == 1
    enforce_size(d, "ExtLedgerState", 3)
    st = sd.decode_disk_ledger_state_from(d).current.current_state
    return dataclasses.replace(
        st, shelley_ledger_state=_typed_with_versions(st.shelley_ledger_state)
    )


def _view(f: Any) -> dict[str, Any]:
    pv = f.bf_protocol_version
    return {
        "pool_distr_cbor": _bytes(enc_pool_distr, f.bf_pool_distr).hex(),
        "max_header_size": f.bf_max_block_header_size,
        "max_body_size": f.bf_max_block_body_size,
        "protocol_version": [int(pv.major), pv.minor],
    }


def _rows() -> list[Any]:
    return ROWS or [pytest.param(None, marks=pytest.mark.skip(reason="forecast vectors absent"))]


@pytest.mark.parametrize("row", _rows(), ids=lambda r: r["name"] if r else "pending")
def test_the_future_forecast_matches_haskell(row: dict[str, Any]) -> None:
    """Every future slot inside the range: ``futureForecast`` (TICKF), directly and
    through consensus's ``ledgerViewForecastAt``, gives Haskell's view, and the view
    across the boundary is not the tip's.
    """
    st = _snapshot(row)
    nes = st.shelley_ledger_state
    g = devnet_globals(row["tip"])
    genesis = shelley_genesis_from_json(_load("shelley-genesis.json"))
    f = fc.ledger_view_forecast_at(ShelleyLedgerConfig(genesis, g), st)
    tip_view = _view(current_forecast(nes))
    future = [v for v in row["views"] if v["ok"] and v["slot"] != row["forecast_at"]]
    assert {v["slot"] // 500 for v in future} == {row["tip"] // 500, row["tip"] // 500 + 1}
    for v in future:
        ours = _view(future_forecast(g, v["slot"], nes))
        assert ours == {k: v[k] for k in ours}, v["slot"]
        want = fc.forecast_to_praos_ledger_view(future_forecast(g, v["slot"], nes))
        assert f.forecast_for(v["slot"]) == want
        if v["slot"] // 500 > row["tip"] // 500:
            assert ours != tip_view


@pytest.mark.parametrize("row", _rows(), ids=lambda r: r["name"] if r else "pending")
def test_the_ticked_ledger_view_matches_haskell(row: dict[str, Any]) -> None:
    """``protocolLedgerView`` of ``applyChainTick`` at each recorded slot: TICK, then the
    view of the ticked state. 1499 is inside the reward-update window (after 1400), where
    RUPD starts the reward pulser (M7.4.15b).
    """
    st = _snapshot(row)
    g = devnet_globals(row["tip"])
    checked = 0
    for p in row["protocol_ledger_views"]:
        ticked = apply_tick_no_events(g, st.shelley_ledger_state, p["slot"])
        ours = _view(current_forecast(ticked))
        assert ours == {k: p[k] for k in ours}, p["slot"]
        checked += 1
    assert checked >= 3


def test_env_matches_the_forecast_fixture() -> None:
    """The forecast snapshots' epoch and slot parameters are the devnet ones
    ``devnet_globals`` reads (the genesis files differ only in keys and funds).
    """
    keys = ("epochLength", "slotLength", "securityParam", "activeSlotsCoeff")
    want = json.loads((ENV / "shelley-genesis.json").read_text())
    for row in ROWS:
        got = json.loads((LEDGER.parent / row["env"] / "env/shelley-genesis.json").read_text())
        assert {k: got[k] for k in keys} == {k: want[k] for k in keys}
