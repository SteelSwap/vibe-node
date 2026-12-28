"""The Praos ledger view and its forecast bounds (plan module 3.11a).

Evidence written by Haskell:

* the db-analyser 11.2.4 V2 snapshot of the Conway devnet at slot 1349
  (``tests/conformance/vectors/ledger/devnet-conway/snapshot/1349_db-analyser``)
  and the pinned ledger oracle's ``digests`` of the same snapshot, unticked
  and ticked by Haskell to slot 1350 (``apply_tx.meta.json``:
  ``snapshot_digests`` and ``mempool_digests``). ``pool_distr_cbor`` is
  ``nesPd`` and ``pparams_cbor`` is ``curPParamsEpochStateL``
  (infra/ledger-oracle/src/LedgerOracle/Ledger.hs ``digestNes``), exactly
  what ``protocolLedgerView`` reads (SupportsProtocol.hs:86-98); and the
  ``NewEpochState`` Haskell ticked to slot 1350 itself (``mempool_start.nes_cbor``),
  read with its gov state undecoded and with its pulser in the state store;
* the oracle's ``summary`` of the same snapshot
  (``vectors/consensus/hfc-summary``): the Conway era's safe zone, which
  ``shelleyEraParams`` sets to ``computeStabilityWindow`` (Ledger.hs:164-181),
  the same number ``mkShelleyGlobals`` puts in ``stabilityWindow``.

Haskell's own verdicts on ``forecastFor`` (``OutsideForecastRange`` and its
fields) need the oracle's new ``ledger_view_forecast`` op; they are checked by
``tests/conformance/consensus/test_ledger_view_forecast_vectors.py`` once its
image exists. The bound properties below port
ouroboros-consensus ``Test/Consensus/HardFork/Forecast.hs`` (``withinEraForecast``,
the ``crossEraForecastBound`` translation): supporting evidence only (plan rule 6).
"""

from __future__ import annotations

import dataclasses
import json
import re
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from vibe.cardano.binary.decoder import VersionedDecoder, enforce_size
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.consensus import forecast as fc
from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config
from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    read_cardano_protocol_params,
)
from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
from vibe.cardano.consensus.hardfork.history.qry import decode_interpreter
from vibe.cardano.consensus.protocol.praos import (
    PraosLedgerView,
    forecast_to_praos_ledger_view,
    translate_ledger_view_from_tpraos,
)
from vibe.cardano.consensus.shelley.ledger import (
    ShelleyLedgerConfig,
    ShelleyLedgerState,
    TickedShelleyLedgerState,
)
from vibe.cardano.ledger.core.base_types import NEUTRAL_NONCE, UnitInterval
from vibe.cardano.ledger.core.keys import GenDelegs
from vibe.cardano.ledger.core.state_codec import enc_pool_distr
from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.cardano.ledger.eras.shelley.api.forecast import (
    current_forecast,
    forecast_chain_checks,
    mk_forecast,
)
from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state
from vibe.cardano.ledger.state_store import StateStore
from vibe.cardano.ledger.state_store.snapshots import StoredPulserGovState
from vibe.cardano.network.block import ORIGIN
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.cardano.protocol.tpraos.api import TPraosLedgerView

ROOT = Path(__file__).resolve().parents[4]
VECTORS = ROOT / "tests/conformance/vectors"
DEVNET_STATE = VECTORS / "ledger/devnet-conway/snapshot/1349_db-analyser/state"
DEVNET_CONFIG = VECTORS / "ledger/devnet-conway/env/configuration.yaml"
APPLY_TX_META = VECTORS / "ledger/apply_tx.meta.json"
SUMMARY = VECTORS / "consensus/hfc-summary/summary.oracle.jsonl"
CONWAY = 6  # CardanoEras index
CONWAY_VERSION = 9  # eraProtVerLow @ConwayEra: what the oracle's digests encode with


def _read(path: Path) -> bytes:
    if not path.exists():
        pytest.skip(f"not checked out: {path.relative_to(ROOT)}")
    return path.read_bytes()


def _devnet_ledger() -> ShelleyLedgerState:
    """The Conway ``ShelleyLedgerState`` of the snapshot's ``ExtLedgerState``."""
    d = VersionedDecoder(_read(DEVNET_STATE), 2)
    enforce_size(d, "snapshot", 2)
    assert d.decode_word8() == 1
    enforce_size(d, "ExtLedgerState", 3)
    ledger = sd.decode_disk_ledger_state_from(d)
    assert ledger.era.value == CONWAY
    return ledger.current.current_state


def _conway_config() -> ShelleyLedgerConfig:
    npc = build_node_configuration(["run", "--config", str(DEVNET_CONFIG)]).protocol_config
    hf = cardano_ledger_config(read_cardano_protocol_params(npc))
    return hf.per_era[CONWAY].shelley_ledger_config


def _digests(key: str) -> dict[str, Any]:
    return json.loads(_read(APPLY_TX_META))[key]


def _within_epoch_tick(st: ShelleyLedgerState) -> TickedShelleyLedgerState:
    """The state ticked to a slot in the same epoch, where the ``NewEpochState``'s
    ``nesPd`` and pparams do not change (no NEWEPOCH; Haskell's own ticked
    digests at slot 1350 show the same bytes, ``test_haskell_tick_keeps_the_view_fields``).
    The real tick (TICK) is plan module 3.13's.
    """
    return TickedShelleyLedgerState(
        unticked_shelley_ledger_tip=st.shelley_ledger_tip,
        ticked_shelley_ledger_transition=st.shelley_ledger_transition,
        ticked_shelley_ledger_state=st.shelley_ledger_state,
    )


def _pool_distr_bytes(view: PraosLedgerView) -> bytes:
    e = Encoder(CONWAY_VERSION)
    enc_pool_distr(e, view.plv_pool_distr)
    return e.result()


def _assert_view_is_haskells(view: PraosLedgerView, digests: dict[str, Any]) -> None:
    assert _pool_distr_bytes(view) == bytes.fromhex(digests["pool_distr_cbor"])
    pp = ConwayPParams.from_cbor(bytes.fromhex(digests["pparams_cbor"]), CONWAY_VERSION)
    assert view.plv_max_header_size == pp.cpp_max_b_h_size
    assert view.plv_max_body_size == pp.cpp_max_b_b_size
    assert view.plv_protocol_version == pp.cpp_protocol_version
    for stake in view.plv_pool_distr.un_pool_distr.values():
        assert type(stake.individual_pool_stake) is Fraction


# ---------------------------------------------------------------------------
# protocolLedgerView and the ledger view at the tip, against Haskell's digests
# ---------------------------------------------------------------------------


@pytest.mark.golden
def test_haskell_tick_keeps_the_view_fields() -> None:
    """Haskell ticked the snapshot to slot 1350: ``nesPd`` and pparams are unchanged."""
    unticked, ticked = _digests("snapshot_digests"), _digests("mempool_digests")
    assert (unticked["tip_slot"], ticked["slot"], ticked["ticked"]) == (1349, 1350, True)
    assert ticked["pool_distr_cbor"] == unticked["pool_distr_cbor"]
    assert ticked["pparams_cbor"] == unticked["pparams_cbor"]


@pytest.mark.golden
@pytest.mark.parametrize("key", ["snapshot_digests", "mempool_digests"])
def test_protocol_ledger_view_is_haskells(key: str) -> None:
    st = _devnet_ledger()
    view = fc.protocol_ledger_view(_conway_config(), _within_epoch_tick(st))
    _assert_view_is_haskells(view, _digests(key))


@pytest.mark.golden
@pytest.mark.parametrize("stored", [False, True], ids=["undecoded-gov", "store-gov"])
def test_protocol_ledger_view_of_haskells_ticked_state(tmp_path: Path, stored: bool) -> None:
    """``protocolLedgerView`` of the ``NewEpochState`` Haskell itself ticked to slot 1350.

    ``mempool_start.nes_cbor`` is the oracle's ticked state (not a vibe tick), decoded
    with the gov state undecoded and with its pulser in the state store
    (``StoredPulserGovState``): both projections must give Haskell's view.
    """
    raw = bytes.fromhex(_digests("mempool_start")["nes_cbor"])
    st = _devnet_ledger()
    with StateStore.open(tmp_path) as store:
        nes = nes_codec.decode_new_epoch_state(raw, nes_codec.CONWAY, store if stored else None)
        gov = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
        kind = StoredPulserGovState if stored else nes_codec.UndecodedGovState
        assert isinstance(gov, kind)
        ticked = TickedShelleyLedgerState(
            unticked_shelley_ledger_tip=st.shelley_ledger_tip,
            ticked_shelley_ledger_transition=st.shelley_ledger_transition,
            ticked_shelley_ledger_state=nes,
        )
        view = fc.protocol_ledger_view(_conway_config(), ticked)
        _assert_view_is_haskells(view, _digests("mempool_digests"))
        assert forecast_to_praos_ledger_view(current_forecast(nes)) == view


@pytest.mark.golden
def test_cur_pparams_is_haskells() -> None:
    """``curPParamsEpochStateL`` of the undecoded gov state equals Haskell's pparams."""
    pp = cur_pparams_epoch_state(_devnet_ledger().shelley_ledger_state.nes_es)
    haskell = _digests("snapshot_digests")["pparams_cbor"]
    assert pp == ConwayPParams.from_cbor(bytes.fromhex(haskell), CONWAY_VERSION)


@pytest.mark.golden
def test_forecast_at_the_tip_is_the_current_view() -> None:
    """``NotOrigin for == at``: ``forecastToPraosLedgerView (currentForecast nes)``."""
    st = _devnet_ledger()
    cfg = _conway_config()
    f = fc.ledger_view_forecast_at(cfg, st)
    assert f.forecast_at == 1349
    view = f.forecast_for(1349)
    _assert_view_is_haskells(view, _digests("snapshot_digests"))
    assert view == fc.protocol_ledger_view(cfg, _within_epoch_tick(st))
    nes = st.shelley_ledger_state
    assert forecast_to_praos_ledger_view(current_forecast(nes)) == view
    assert current_forecast(nes) == mk_forecast(nes)


# ---------------------------------------------------------------------------
# The bound
# ---------------------------------------------------------------------------


def _haskell_stability_window() -> int:
    """The Conway era's safe zone in Haskell's summary of the 1349 snapshot."""
    row = next(
        json.loads(line)
        for line in _read(SUMMARY).decode().splitlines()
        if json.loads(line)["name"] == "devnet-1349"
    )
    summary = decode_interpreter(bytes.fromhex(row["interpreter_cbor"]), 8).summary
    return summary.eras[CONWAY].era_params.era_safe_zone.safe_from_tip


@pytest.mark.golden
def test_stability_window_is_haskells() -> None:
    assert _conway_config().shelley_ledger_globals.stability_window == _haskell_stability_window()


@pytest.mark.golden
@pytest.mark.parametrize("past", [0, 1, 500])
def test_outside_forecast_range_from_the_tip(past: int) -> None:
    """``maxFor = succWithOrigin at + stabilityWindow`` is exclusive (SupportsProtocol.hs:109-127)."""
    st = _devnet_ledger()
    max_for = 1349 + 1 + _haskell_stability_window()
    f = fc.ledger_view_forecast_at(_conway_config(), st)
    with pytest.raises(fc.OutsideForecastRange) as e:
        f.forecast_for(max_for + past)
    assert e.value == fc.OutsideForecastRange(1349, max_for, max_for + past)


@pytest.mark.golden
def test_outside_forecast_range_from_origin() -> None:
    """At ``Origin`` there is no current branch and the bound is the stability window itself."""
    st = dataclasses.replace(_devnet_ledger(), shelley_ledger_tip=None)
    window = _haskell_stability_window()
    f = fc.ledger_view_forecast_at(_conway_config(), st)
    assert f.forecast_at is ORIGIN
    with pytest.raises(fc.OutsideForecastRange) as e:
        f.forecast_for(window)
    assert e.value == fc.OutsideForecastRange(ORIGIN, window, window)


# ---------------------------------------------------------------------------
# translateLedgerView TPraos -> Praos (Praos.hs:761-767)
# ---------------------------------------------------------------------------


@pytest.mark.golden
def test_translate_ledger_view_keeps_pool_distr_and_chain_checks() -> None:
    """A TPraos view with Haskell's pool distribution and chain checks maps field for field."""
    nes = _devnet_ledger().shelley_ledger_state
    f = mk_forecast(nes)
    tpraos = TPraosLedgerView(
        tplv_d=UnitInterval.bound_rational(Fraction(0)),
        tplv_extra_entropy=NEUTRAL_NONCE,
        tplv_pool_distr=f.bf_pool_distr,
        tplv_gen_delegs=GenDelegs({}),
        tplv_chain_checks=forecast_chain_checks(f),
    )
    view = translate_ledger_view_from_tpraos(tpraos)
    _assert_view_is_haskells(view, _digests("snapshot_digests"))
    assert view == forecast_to_praos_ledger_view(f)


def test_tpraos_ledger_view_fields_match_haskell() -> None:
    hs = (
        ROOT / "vendor/cardano-ledger-protocol/libs/cardano-protocol-tpraos/src"
        "/Cardano/Protocol/TPraos/API.hs"
    )
    if not hs.exists():
        pytest.fail(f"{hs.relative_to(ROOT)} missing: run git submodule update --init")
    text = hs.read_text()
    body = text.split("data TPraosLedgerView = TPraosLedgerView", 1)[1].split("}", 1)[0]
    names = re.findall(r"(\w+)\s*::", body)
    snake = [re.sub(r"(?<!^)(?=[A-Z])", "_", n).lower() for n in names]
    assert [f.name for f in dataclasses.fields(TPraosLedgerView)] == snake


# ---------------------------------------------------------------------------
# Ports of the Forecast.hs bound properties (supporting evidence only)
# ---------------------------------------------------------------------------

_slot = st.integers(min_value=0, max_value=2**40)
_at = st.one_of(st.just(ORIGIN), _slot)


def _succ(at: Any) -> int:
    return 0 if at is ORIGIN else at + 1


@given(at=_at, look=st.integers(0, 2**20), extra=st.integers(0, 2**20))
def test_within_era_bound_is_exclusive(at: Any, look: int, extra: int) -> None:
    """``withinEraForecast``: ``for >= addSlots maxLookAhead (succWithOrigin tip)`` is outside."""
    f = fc.constant_forecast_in_range(look, "v", at)
    bound = _succ(at) + look
    with pytest.raises(fc.OutsideForecastRange) as e:
        f.forecast_for(bound + extra)
    assert e.value == fc.OutsideForecastRange(at, bound, bound + extra)
    if look > 0:
        assert f.forecast_for(bound - 1) == "v"


@given(at=_at, transition=_slot, cur=st.integers(0, 2**20), nxt=st.integers(0, 2**20))
def test_cross_era_forecast_bound(at: Any, transition: int, cur: int, nxt: int) -> None:
    """The bound is the earliest slot either era's next block can change the ledger."""
    bound = fc.cross_era_forecast_bound(at, transition, cur, nxt)
    assert bound <= transition + nxt
    if _succ(at) < transition:
        assert bound == min(transition + nxt, _succ(at) + cur)
    else:
        assert bound == transition + nxt


@given(at=_at, ahead=st.integers(0, 2**20))
def test_constant_forecast_and_map(at: Any, ahead: int) -> None:
    f = fc.map_forecast(lambda x: x + 1, fc.constant_forecast_of(41, at))
    assert f.forecast_at == at
    assert f.forecast_for(_succ(at) + ahead) == 42


def test_constant_forecast_checks_its_precondition() -> None:
    with pytest.raises(AssertionError, match="precondition"):
        fc.constant_forecast_of(0, 10).forecast_for(9)


def test_trivial_forecast_is_at_the_tip() -> None:
    st_ = ShelleyLedgerState(None, None, None)  # type: ignore[arg-type]
    assert fc.trivial_forecast(st_).forecast_at is ORIGIN
    assert fc.trivial_forecast(st_).forecast_for(0) is None
