"""The typed view of a store-loaded Conway gov state (M7.4.3, VNODE-491, finding EPOCH-10).

Decoded with a ``StateStore``, a Conway ``NewEpochState``'s gov state is a
``StoredPulserGovState``: the completed DRep pulser's ``psDRepState`` sits in the store
and the rest of the record is kept as bytes (``state_store.snapshots``). Its typed view
(``StoredPulserGovState.typed``, ``governance.state.decode_conway_gov_state_around``) is
the ``ConwayGovState`` that ``DecCBOR (ConwayGovState era)`` gives (Governance.hs:341-358,
cardano-ledger 8af7a3a9), with ``psDRepState`` the store's map. Every rule and query
that took only the typed record (the former ``NotImplementedError("m7.4.3-conway-gov-
types")`` seams) now reads the store-loaded state through
``governance.state.typed_conway_gov_state``.

Evidence, all against frozen 11.2.4 answers:

* the view re-encodes to Haskell's gov-state bytes on every frozen Conway state
  (epoch-boundary, hard-fork, tick, reward-update, DRep-pulser and RATIFY vectors), and
  equals the in-memory typed decode field by field;
* one mutant per field family of the view is killed by that round trip;
* each former seam's caller runs on a store-loaded state with no in-memory typing:
  TICK across every frozen tick, epoch-boundary and hard-fork case (NEWEPOCH both
  branches, EPOCH with ``setFreshDRepPulsingState``'s fresh pulser, RUPD's
  ``startStep``, ``solidifyNextEpochPParams``) gives Haskell's post ``NewEpochState``
  byte for byte; TICKF (``futureForecast``) gives Haskell's forecast views; the
  gov-state queries, ``mkMempoolState``, ``obligationGovState`` and the snapshot codec's
  typed hook give what the typed in-memory state gives.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import DecoderError, Version
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.shelley.snapshot_codec import with_typed_gov_state_nes
from vibe.cardano.ledger.api import mempool
from vibe.cardano.ledger.api import state_query as sq
from vibe.cardano.ledger.core.state.governance import NoPParamsUpdate
from vibe.cardano.ledger.eras.conway.governance import _wire, enact
from vibe.cardano.ledger.eras.conway.governance import drep_pulser as dp
from vibe.cardano.ledger.eras.conway.governance import state as gs
from vibe.cardano.ledger.eras.conway.governance.drep_pulser import DRComplete
from vibe.cardano.ledger.eras.conway.governance.proposals import empty_proposals
from vibe.cardano.ledger.eras.conway.governance.state import (
    Committee,
    ConwayGovState,
    decode_conway_gov_state,
    encode_conway_gov_state,
    typed_conway_gov_state,
)
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.cardano.ledger.eras.shelley.api.forecast import future_forecast
from vibe.cardano.ledger.eras.shelley.api.validation import apply_tick
from vibe.cardano.ledger.eras.shelley.ledger_state import pot_equals_obligation
from vibe.cardano.ledger.small_steps import EventPolicy
from vibe.cardano.ledger.state_store import StateStore
from vibe.cardano.ledger.state_store.snapshots import (
    FrozenMap,
    StoredPulserGovState,
    ledger_state_groups,
)

from .test_tick_vectors import (
    CASES,
    LEDGER,
    ROWS,
    SETS,
    _compare,
    _files,
    _ids,
    _view,
    devnet_globals,
)

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

CONWAY = nes_codec.CONWAY


# ---------------------------------------------------------------------------
# The frozen Conway states
# ---------------------------------------------------------------------------


def _jsonl_states(vset: str) -> list[tuple[str, bytes]]:
    f = LEDGER / vset / "ticked.oracle.jsonl"
    if not f.exists():
        return []
    rows = [json.loads(x) for x in f.read_text().splitlines()]
    return [(f"{vset}:{r['case']}", bytes.fromhex(r["nes_cbor"])) for r in rows]


def _vector_states() -> list[tuple[str, bytes]]:
    """Every frozen Conway ``NewEpochState`` (sha256-checked where the meta has one)."""
    out: list[tuple[str, bytes]] = []
    for vset, c in CASES:
        for f, data in _files(vset, c).items():
            if f.endswith(".nes.cbor"):
                out.append((f"{vset}/{c['name']}/{f}", data))
    for p in sorted((LEDGER / "rupd").glob("*.nes.cbor")):
        out.append((f"rupd/{p.name}", p.read_bytes()))
    for vset in ("drep-pulser", "drep-pulser-ratify", "ratify"):
        out.extend(_jsonl_states(vset))
    return out


STATES = _vector_states()
BY_NAME = dict(STATES)

#: States whose every gov-state field family is non-trivial in at least one of them:
#: proposals, a committee, enacted and expired actions and a delayed ratify state
#: (``ratify:mixed``, ``ratify:no_confidence``), ``cur /= prev`` and a definite future
#: (the hard-fork pre-state), pulser snapshots with proposals and DRep stake.
RICH = [
    n
    for n in (
        "ratify:mixed",
        "ratify:no_confidence",
        "drep-pulser:synthetic",
        "epoch-boundary-hardfork/chain-e1-hf10/pre.nes.cbor",
    )
    if n in BY_NAME
]


def _haskell_gov_bytes(raw: bytes) -> bytes:
    """The gov state's bytes in Haskell's ``NewEpochState`` (the plain decode keeps them)."""
    nes = nes_codec.decode_new_epoch_state(raw, CONWAY)
    return _gov(nes).raw


def _gov(nes: Any) -> Any:
    return nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state


@contextmanager
def _stored(raw: bytes, tmp: Path) -> Iterator[Any]:
    with StateStore.open(tmp) as store:
        yield nes_codec.decode_new_epoch_state(raw, CONWAY, store)


def _ids_of(xs: list[str]) -> list[Any]:
    return xs or [pytest.param("(none)", marks=pytest.mark.skip(reason="vectors absent"))]


# ---------------------------------------------------------------------------
# The view: Haskell's bytes back, the in-memory decode's fields
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", _ids_of([n for n, _ in STATES]))
def test_the_view_round_trips_haskells_gov_state(name: str, tmp_path: Path) -> None:
    """``typed()`` of the store-loaded gov state re-encodes to Haskell's bytes and equals
    ``decode_conway_gov_state`` of them; its ``psDRepState`` is the store's map itself.
    """
    raw = BY_NAME[name]
    want = _haskell_gov_bytes(raw)
    with _stored(raw, tmp_path) as nes:
        gov = _gov(nes)
        assert isinstance(gov, StoredPulserGovState)
        view = gov.typed()
        assert isinstance(view, ConwayGovState)
        assert encode_conway_gov_state(view) == want == gov.encoded()
        mem = decode_full(Version(9), "ConwayGovState", decode_conway_gov_state, want)
        for f in dataclasses.fields(ConwayGovState)[:6]:
            assert getattr(view, f.name) == getattr(mem, f.name), f.name
        pulsing, mem_pulsing = view.cgs_drep_pulsing_state, mem.cgs_drep_pulsing_state
        assert isinstance(pulsing, DRComplete)
        assert pulsing.ratify_state == mem_pulsing.ratify_state
        snap, mem_snap = pulsing.snapshot, mem_pulsing.snapshot
        assert snap.ps_drep_state is gov.ps_drep_state
        assert isinstance(snap.ps_drep_state, FrozenMap)
        assert dict(snap.ps_drep_state) == dict(mem_snap.ps_drep_state)
        assert tuple(snap.ps_proposals) == tuple(mem_snap.ps_proposals)
        assert dict(snap.ps_drep_distr) == dict(mem_snap.ps_drep_distr)
        assert dict(snap.ps_pool_distr) == dict(mem_snap.ps_pool_distr)
        assert typed_conway_gov_state(gov) == view
        assert typed_conway_gov_state(view) is view


def test_the_vectors_are_not_vacuous() -> None:
    """The round trip covers well over a hundred Haskell states, the rich ones included."""
    if not STATES:
        pytest.skip("vectors not recorded")
    assert len(STATES) >= 100
    assert len(RICH) == 4


def test_the_view_refuses_leftover_bytes(tmp_path: Path) -> None:
    """Each part is decoded whole (``decodeFullDecoder``): a byte after the head or the tail
    is ``DecoderErrorLeftover``, as for the whole record.
    """
    if not RICH:
        pytest.skip("vectors not recorded")
    with _stored(BY_NAME[RICH[0]], tmp_path) as nes:
        gov = _gov(nes)
        for bad in (
            dataclasses.replace(gov, head=gov.head + b"\x00"),
            dataclasses.replace(gov, tail=gov.tail + b"\x00"),
        ):
            with pytest.raises(DecoderError):
                bad.typed()


# ---------------------------------------------------------------------------
# One mutant per field family, each killed by the round trip
# ---------------------------------------------------------------------------


def _read_then(change: Callable[[Any], Any]) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """A mutant that reads the field as usual, then replaces the value."""
    return lambda real: lambda *a: change(real(*a))


def _drop_last_proposal(real: Callable[..., Any]) -> Callable[..., Any]:
    return lambda d: real(d)[:-1]


def _drop_first_key(real: Callable[..., Any]) -> Callable[..., Any]:
    def mutant(d: Any) -> Any:
        m = dict(real(d))
        if m:
            del m[next(iter(m))]
        return m

    return mutant


def _swap_cur_prev(real: Callable[..., Any]) -> Callable[..., Any]:
    def mutant(d: Any) -> Any:
        props, comm, const, cur, prev, future = real(d)
        return props, comm, const, prev, cur, future

    return mutant


def _committee_member_dropped(real: Callable[..., Any]) -> Callable[..., Any]:
    def mutant(d: Any) -> Any:
        c = real(d)
        members = dict(c.committee_members)
        if members:
            del members[next(iter(members))]
        return Committee(members, c.committee_threshold)

    return mutant


def _constitution_url_changed(real: Callable[..., Any]) -> Callable[..., Any]:
    def mutant(d: Any) -> Any:
        c = real(d)
        anchor = dataclasses.replace(c.anchor, url=c.anchor.url + "x")
        return dataclasses.replace(c, anchor=anchor)

    return mutant


def _not_delayed(real: Callable[..., Any]) -> Callable[..., Any]:
    def mutant(d: Any) -> Any:
        rs = real(d)
        return dataclasses.replace(rs, rs_delayed=not rs.rs_delayed)

    return mutant


def _empty_drep_state(real: Callable[..., Any]) -> Callable[..., Any]:
    return lambda version, head, _ps_drep_state, tail: real(version, head, {}, tail)


MUTANTS: dict[str, tuple[Any, str, Callable[[Callable[..., Any]], Callable[..., Any]]]] = {
    "proposals": (gs, "decode_proposals_share", _read_then(lambda _x: empty_proposals())),
    "committee": (gs, "decode_committee", _committee_member_dropped),
    "constitution": (_wire, "dec_constitution", _constitution_url_changed),
    "cur-prev-pparams": (gs, "_decode_fields_before_pulser", _swap_cur_prev),
    "future-pparams": (gs, "decode_future_pparams", _read_then(lambda _x: NoPParamsUpdate())),
    "ps-proposals": (dp, "dec_ps_proposals", _drop_last_proposal),
    "ps-drep-distr": (dp, "dec_ps_drep_distr", _drop_first_key),
    "ps-drep-state": (gs, "decode_conway_gov_state_around", _empty_drep_state),
    "ps-pool-distr": (dp, "dec_ps_pool_distr", _drop_first_key),
    "ratify-state": (enact, "decode_ratify_state", _not_delayed),
}


def _round_trips(name: str, tmp: Path) -> bool:
    raw = BY_NAME[name]
    want = _haskell_gov_bytes(raw)
    with _stored(raw, tmp) as nes:
        return encode_conway_gov_state(_gov(nes).typed()) == want


@pytest.mark.parametrize("family", sorted(MUTANTS))
def test_each_field_family_mutant_is_killed(
    family: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The view with one field family read wrong no longer gives Haskell's bytes on the
    rich states (the plain decode of the reference bytes is taken before the mutation).
    """
    if not RICH:
        pytest.skip("vectors not recorded")
    assert all(_round_trips(n, tmp_path / f"ok-{i}") for i, n in enumerate(RICH))
    wants = {n: _haskell_gov_bytes(BY_NAME[n]) for n in RICH}
    module, attr, make = MUTANTS[family]
    monkeypatch.setattr(module, attr, make(getattr(module, attr)))
    killed = []
    for i, n in enumerate(RICH):
        with _stored(BY_NAME[n], tmp_path / f"m-{i}") as nes:
            killed.append(encode_conway_gov_state(_gov(nes).typed()) != wants[n])
    assert any(killed), family


# ---------------------------------------------------------------------------
# The former seams' callers, on a store-loaded state
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("case", CASES or [pytest.param(None)], ids=_ids if CASES else None)
def test_tick_on_a_store_loaded_state_matches_haskell(
    case: tuple[str, dict[str, Any]] | None, tmp_path: Path
) -> None:
    """``applyTick`` of the store-loaded pre-state, its gov state never typed in memory,
    gives Haskell's post ``NewEpochState`` byte for byte: NEWEPOCH (``eNo /= succ eL``:
    pulse and ``predictFuturePParams``; at the boundary EPOCH, whose
    ``setFreshDRepPulsingState`` builds the fresh pulser from the store), RUPD's
    ``startStep`` (``prevPParamsEpochStateL``) and ``solidifyNextEpochPParams``.
    """
    if case is None:
        pytest.skip("tick vectors not recorded")
    vset, c = case
    files = _files(vset, c)
    post = nes_codec.decode_new_epoch_state(files["post.nes.cbor"], CONWAY)
    with _stored(files["pre.nes.cbor"], tmp_path) as pre:
        assert isinstance(_gov(pre), StoredPulserGovState)
        got, _events = apply_tick(
            EventPolicy.EVENT_POLICY_RETURN, devnet_globals(c["tip_slot"]), pre, c["tick_slot"]
        )
        assert isinstance(_gov(got), ConwayGovState)
        _compare(got, post, files["post.pd.cbor"], files["post.nes.cbor"])


def _forecast_pre(row: dict[str, Any]) -> bytes:
    """The epoch-boundary pre-state frozen from the forecast row's own snapshot."""
    fixture = row["snapshot"].split("/")[1]
    snapshot = row["snapshot"].rsplit("/", 1)[1]
    (c,) = [
        c
        for c in SETS["epoch-boundary"]["cases"]
        if c["fixture"] == fixture and c["snapshot"] == snapshot and not c.get("mutation")
    ]
    return _files("epoch-boundary", c)["pre.nes.cbor"]


def _forecast_rows() -> list[Any]:
    return ROWS or [pytest.param(None, marks=pytest.mark.skip(reason="forecast vectors absent"))]


@pytest.mark.parametrize("row", _forecast_rows(), ids=lambda r: r["name"] if r else "pending")
def test_tickf_on_a_store_loaded_state_matches_haskell(
    row: dict[str, Any], tmp_path: Path
) -> None:
    """``futureForecast`` (TICKF) of the store-loaded snapshot state gives Haskell's
    ``ledgerViewForecastAt`` view at every future slot, across the boundary included.
    """
    g = devnet_globals(row["tip"])
    future = [v for v in row["views"] if v["ok"] and v["slot"] != row["forecast_at"]]
    assert any(v["slot"] // 500 > row["tip"] // 500 for v in future)
    with _stored(_forecast_pre(row), tmp_path) as nes:
        assert isinstance(_gov(nes), StoredPulserGovState)
        for v in future:
            ours = _view(future_forecast(g, v["slot"], nes))
            assert ours == {k: v[k] for k in ours}, v["slot"]


GOV_QUERIES: dict[str, Callable[[Any], Any]] = {
    "gov_state": sq.query_gov_state,
    "constitution": sq.query_constitution,
    "drep_stake_distr": lambda n: sq.query_drep_stake_distr(n, frozenset()),
    "spo_stake_distr": lambda n: sq.query_spo_stake_distr(n, frozenset()),
    "registered_drep_stake_distr": lambda n: sq.query_registered_drep_stake_distr(n, frozenset()),
    "committee_members_state": lambda n: sq.query_committee_members_state(
        frozenset(), frozenset(), frozenset(), n
    ),
    "proposals": lambda n: sq.query_proposals(n, frozenset()),
    "ratify_state": sq.query_ratify_state,
}


def _typed_in_memory(raw: bytes) -> Any:
    nes = nes_codec.decode_new_epoch_state(raw, CONWAY)
    return with_typed_gov_state_nes(CardanoEra.CONWAY, nes)


def _plain(x: Any) -> Any:
    """A query answer with its store-backed maps read out (``Map`` equality)."""
    if isinstance(x, ConwayGovState):
        p = x.cgs_drep_pulsing_state
        snap = dataclasses.replace(p.snapshot, ps_drep_state=dict(p.snapshot.ps_drep_state))
        return dataclasses.replace(x, cgs_drep_pulsing_state=DRComplete(snap, p.ratify_state))
    return x


@pytest.mark.parametrize("name", _ids_of(RICH))
def test_the_gov_queries_on_a_store_loaded_state(name: str, tmp_path: Path) -> None:
    """Every gov-state query answers on the store-loaded state as on the typed one."""
    mem = _typed_in_memory(BY_NAME[name])
    with _stored(BY_NAME[name], tmp_path) as nes:
        for q, query in GOV_QUERIES.items():
            assert _plain(query(nes)) == _plain(query(mem)), q


@pytest.mark.parametrize("name", _ids_of(RICH))
def test_the_mempool_state_of_a_store_loaded_state(name: str, tmp_path: Path) -> None:
    """``mkMempoolState`` holds the typed view; its gov state's bytes are Haskell's."""
    want = _haskell_gov_bytes(BY_NAME[name])
    with _stored(BY_NAME[name], tmp_path) as nes:
        ls = mempool.mk_mempool_state(nes)
        gov = ls.ls_utxo_state.utxos_gov_state
        assert isinstance(gov, ConwayGovState)
        assert encode_conway_gov_state(gov) == want


@pytest.mark.parametrize("name", _ids_of(RICH))
def test_obligations_and_the_typed_hook_on_a_store_loaded_state(name: str, tmp_path: Path) -> None:
    """``obligationGovState`` reads the view (Haskell's states keep the deposit pot equal
    to the obligation, ``potEqualsObligation``); the snapshot codec's typed hook gives the
    view, whose pulser group stays among the state's groups.
    """
    mem = _typed_in_memory(BY_NAME[name])
    with _stored(BY_NAME[name], tmp_path) as nes:
        gov = _gov(nes)
        assert gov.obligation_gov_state() == _gov(mem).obligation_gov_state()
        us = nes.nes_es.es_l_state.ls_utxo_state
        assert pot_equals_obligation(nes.nes_es.es_l_state.ls_cert_state, us)
        typed = with_typed_gov_state_nes(CardanoEra.CONWAY, nes)
        assert isinstance(_gov(typed), ConwayGovState)
        assert encode_conway_gov_state(_gov(typed)) == gov.encoded()
        assert gov.ps_drep_state.group.gid in ledger_state_groups(typed)


def test_proposal_deposits_are_obligations() -> None:
    """Not vacuous: a rich state's gov obligation is its proposals' deposits, non-zero."""
    if "ratify:mixed" not in BY_NAME:
        pytest.skip("vectors not recorded")
    mem = _typed_in_memory(BY_NAME["ratify:mixed"])
    assert _gov(mem).obligation_gov_state().obl_proposal.un_coin > 0
