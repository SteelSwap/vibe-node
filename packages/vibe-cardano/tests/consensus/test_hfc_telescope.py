"""The HFC telescope (``HardForkState``): disk codecs, ``reconstructSummary``, ``extendToSlot``.

Evidence, all written by Haskell:

* ouroboros-consensus-cardano's own disk goldens
  ``golden/cardano/disk/{LedgerState,ChainDepState}_<era>`` (cardano-node
  11.2.4 pin) decode and re-encode byte for byte;
* the db-analyser V2 snapshot of the Conway devnet
  (tests/conformance/vectors/ledger/devnet-conway/snapshot) and the preview
  past-era bounds cut from a Haskell preview snapshot
  (tests/conformance/vectors/consensus/hfc-telescope/preview-past-bounds.json);
* ``Result_HardFork``, the N2C golden that Haskell built with
  ``reconstructSummary cardanoShape (TransitionKnown 10)`` of a Byron state
  (Test/Consensus/Cardano/Examples.hs:365-371);
* the hfc-history exporter's ``summarize`` cases (vibe-node/hfc-history:11.2.4),
  on the inputs where ``summarize`` and ``reconstructSummary`` compute the
  same thing (see :func:`_as_reconstruct`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder, enforce_size
from vibe.cardano.binary.decoding import DecoderError
from vibe.cardano.binary.reader import CborReader
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, UnsupportedEra
from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config
from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    read_cardano_protocol_params,
)
from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
from vibe.cardano.consensus.hardfork.combinator.ledger import hard_fork_summary
from vibe.cardano.consensus.hardfork.combinator.state import (
    TRANSITION_IMPOSSIBLE,
    Current,
    HardForkLedgerConfig,
    HardForkState,
    Past,
    TransitionKnown,
    TransitionUnknown,
    Translate,
    decode_telescope,
    decode_telescope_from,
    encode_telescope,
    epoch_info_ledger,
    extend_to_slot,
    match_era,
    most_recent_transition_info,
    reconstruct_summary,
    reconstruct_summary_ledger,
)
from vibe.cardano.consensus.hardfork.history import era_params as ep
from vibe.cardano.consensus.hardfork.history import summary as sm
from vibe.cardano.consensus.hardfork.history.summary import INIT_BOUND, Shape, mk_upper_bound
from vibe.cardano.consensus.ledger.query import MismatchEraInfo, SingleEraInfo
from vibe.cardano.consensus.protocol.praos import PraosState
from vibe.cardano.consensus.shelley.ledger import ShelleyLedgerState
from vibe.cardano.ledger.core.state_codec import UndecodedTerm
from vibe.cardano.node.cardano_config import build_node_configuration

ROOT = Path(__file__).resolve().parents[4]
CONSENSUS_CARDANO = ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
DISK = CONSENSUS_CARDANO / "disk"
N2C = CONSENSUS_CARDANO / "QueryVersion3/CardanoNodeToClientVersion19"
VECTORS = ROOT / "tests/conformance/vectors"
DEVNET_STATE = VECTORS / "ledger/devnet-conway/snapshot/1349_db-analyser/state"
DEVNET_CONFIG = VECTORS / "ledger/devnet-conway/env/configuration.yaml"
PREVIEW_CONFIG = ROOT / "infra/preview-deploy/haskell-preview/config/config.json"
PREVIEW_BOUNDS = VECTORS / "consensus/hfc-telescope/preview-past-bounds.json"
HFC_HISTORY = VECTORS / "consensus/hfc-history"

ERAS = ("Byron", "Shelley", "Allegra", "Mary", "Alonzo", "Babbage", "Conway")


def _read(path: Path) -> bytes:
    if not path.exists():
        pytest.skip(f"not checked out: {path.relative_to(ROOT)}")
    return path.read_bytes()


def _config(path: Path) -> HardForkLedgerConfig:
    npc = build_node_configuration(["run", "--config", str(path)]).protocol_config
    return cardano_ledger_config(read_cardano_protocol_params(npc))


# ---------------------------------------------------------------------------
# Disk codecs against the Haskell goldens
# ---------------------------------------------------------------------------


@pytest.mark.golden
@pytest.mark.parametrize("era", ERAS)
def test_ledger_state_golden_round_trips(era: str) -> None:
    data = _read(DISK / f"LedgerState_{era}")
    st = sd.decode_disk_ledger_state(data)
    assert st.era == CardanoEra[era.upper()]
    assert len(st.past) == ERAS.index(era)
    assert sd.encode_disk_ledger_state(st) == data
    cur = st.current.current_state
    if era == "Byron":
        assert isinstance(cur, UndecodedTerm)
    else:
        assert isinstance(cur, ShelleyLedgerState)
        assert cur.shelley_ledger_tables is None  # EmptyMK


@pytest.mark.golden
@pytest.mark.parametrize("era", ERAS)
def test_chain_dep_state_golden_round_trips(era: str) -> None:
    data = _read(DISK / f"ChainDepState_{era}")
    st = sd.decode_disk_chain_dep_state(data)
    assert len(st.past) == ERAS.index(era)
    assert sd.encode_disk_chain_dep_state(st) == data
    praos = era in ("Babbage", "Conway")
    assert isinstance(st.current.current_state, PraosState) is praos


@pytest.mark.golden
@pytest.mark.parametrize("kind", ["LedgerState", "ChainDepState"])
def test_dijkstra_telescope_is_unsupported(kind: str) -> None:
    """A telescope of 8 (Dijkstra current) is ``UnsupportedEra`` (decision D1)."""
    data = _read(DISK / f"{kind}_Dijkstra")
    dec = sd.decode_disk_ledger_state if kind == "LedgerState" else sd.decode_disk_chain_dep_state
    with pytest.raises(UnsupportedEra):
        dec(data)
    with pytest.raises(UnsupportedEra):
        encode_telescope(
            lambda _e, _x: b"\x00",
            HardForkState((Past(INIT_BOUND, INIT_BOUND),) * 7, Current(INIT_BOUND, 0)),
        )


@pytest.mark.golden
def test_bytes_level_telescope_codec_matches_the_streaming_one() -> None:
    data = _read(DISK / "ChainDepState_Conway")
    st = decode_telescope(lambda _era, raw: raw, data)
    assert encode_telescope(lambda _era, raw: raw, st) == data


_BOUND0 = "8400000000"  # [0, 0, 0, 0]


@pytest.mark.parametrize(
    "hexdata",
    [
        "80",  # decodeTelescope: invalid telescope length (ix < 1)
        "81" + "83" + _BOUND0 + "0000",  # decodeCurrent: enforceSize 2
        "82" + "81" + _BOUND0 + "82" + _BOUND0 + "00",  # decodePast: enforceSize 2
        "89" + ("82" + _BOUND0 + _BOUND0) * 8 + "82" + _BOUND0 + "00",  # longer than CardanoEras
        "9f82" + _BOUND0 + "00ff",  # decodeListLen: definite only
    ],
)
def test_malformed_telescopes_are_rejected(hexdata: str) -> None:
    with pytest.raises(DecoderError):
        decode_telescope(lambda _era, raw: raw, bytes.fromhex(hexdata))


# ---------------------------------------------------------------------------
# Snapshots written by Haskell nodes
# ---------------------------------------------------------------------------


def _devnet_snapshot() -> tuple[bytes, Any, tuple[int, int], Any, tuple[int, int]]:
    """``[1, ExtLedgerState]`` with ``ExtLedgerState = [ledger, [annTip, chainDep], peras]``."""
    data = _read(DEVNET_STATE)
    d = VersionedDecoder(data, 2)
    enforce_size(d, "snapshot", 2)
    assert d.decode_word8() == 1
    enforce_size(d, "ExtLedgerState", 3)
    a = d.offset()
    ledger = sd.decode_disk_ledger_state_from(d)
    ledger_span = (a, d.offset())
    enforce_size(d, "HeaderState", 2)
    d.skip_term()  # type: ignore[attr-defined]
    b = d.offset()
    chain_dep = sd.decode_disk_chain_dep_state_from(d)
    return data, ledger, ledger_span, chain_dep, (b, d.offset())


def test_devnet_snapshot_telescopes_round_trip() -> None:
    data, ledger, (a, b), chain_dep, (c, e) = _devnet_snapshot()
    assert sd.encode_disk_ledger_state(ledger) == data[a:b]
    assert sd.encode_disk_chain_dep_state(chain_dep) == data[c:e]
    assert ledger.era == CardanoEra.CONWAY and chain_dep.era == CardanoEra.CONWAY
    assert all(p.past_start == p.past_end == INIT_BOUND for p in ledger.past)
    tip = ledger.current.current_state.shelley_ledger_tip
    assert (tip.shelley_tip_slot_no, tip.shelley_tip_block_no) == (1349, 66)


def test_devnet_snapshot_summary() -> None:
    """Conway at the tip, no Dijkstra update adopted: the horizon is a safe zone past the tip.

    ``applySafeZone`` from ``next 1349``: slot 1350 + 300 is in epoch 3, so the
    era ends at the next epoch boundary, epoch 4 = slot 2000 (100 ms slots).
    """
    _, ledger, _, _, _ = _devnet_snapshot()
    cfg = _config(DEVNET_CONFIG)
    assert most_recent_transition_info(cfg, ledger) == TransitionUnknown(1349)
    summary = reconstruct_summary_ledger(cfg, ledger)
    assert summary == hard_fork_summary(cfg, ledger)
    assert len(summary.eras) == 7
    end = summary.eras[-1].era_end
    assert (end.bound_slot, end.bound_epoch, end.bound_time.seconds) == (2000, 4, 200)
    info = epoch_info_ledger(cfg, ledger)
    assert info.epoch_info_epoch(1999) == 3


def test_preview_past_bounds_decode_and_match_the_era_params() -> None:
    """Preview's past eras as a Haskell node wrote them (3-field ``Bound``s).

    Each past era's end is ``mkUpperBound`` of vibe's era params for preview
    from its start and end epoch: Shelley..Mary ended at epoch 0, Alonzo at
    epoch 3 (slot 259200: 86400-slot epochs), Babbage at epoch 646.
    """
    vec = json.loads(_read(PREVIEW_BOUNDS))
    placeholder_current = "00"
    raw = bytes.fromhex(
        "87" + "".join(vec["past"]) + "82" + vec["current_start"] + placeholder_current
    )
    st = decode_telescope_from(VersionedDecoder(raw, 2), lambda d, _era: d.decode_word8())
    assert st.era == CardanoEra.CONWAY
    cfg = _config(PREVIEW_CONFIG)
    for i, p in enumerate(st.past):
        assert (
            mk_upper_bound(cfg.shape.eras[i], p.past_start, p.past_end.bound_epoch) == p.past_end
        )
    assert [p.past_end.bound_epoch for p in st.past] == [0, 0, 0, 0, 3, 646]
    assert st.current.current_start == st.past[-1].past_end
    # encodeBound always writes the 4-field form.
    out = encode_telescope(lambda _era, x: bytes([x]), st)
    assert decode_telescope(lambda _era, b: b[0], out) == st
    assert out != raw


# ---------------------------------------------------------------------------
# reconstructSummary
# ---------------------------------------------------------------------------


def _golden_shape() -> Shape:
    data = _read(N2C / "LedgerConfig")
    r = CborReader(data)
    assert r.decode_list_len() == 2
    assert r.decode_list_len() == 8
    return Shape(tuple(ep.decode_era_params_from(r) for _ in range(8)))


@pytest.mark.golden
def test_reconstruct_summary_gives_the_result_hard_fork_golden() -> None:
    """``Result_HardFork`` = ``mkInterpreter (reconstructSummary cardanoShape
    (TransitionKnown shelleyTransitionEpoch) byronTelescope)`` (Examples.hs:365-371).
    """
    byron = HardForkState((), Current(INIT_BOUND, object()))
    s = reconstruct_summary(_golden_shape(), TransitionKnown(10), byron)
    assert sm.encode_summary(s) == _read(N2C / "Result_HardFork")


def _as_reconstruct(case: dict[str, Any]) -> tuple[Any, HardForkState[Any]] | None:
    """The ``reconstructSummary`` input that gives the same summary as ``summarize``.

    ``summarize tip`` (Summary.hs:400-458) ends the last era at a safe zone from
    ``max (next tip) (boundSlot lo)``. ``reconstructSummary`` records past
    bounds and ends the current era at a safe zone from ``next tip``
    (``TransitionUnknown``), or, with ``TransitionKnown e``, ends it at ``e``
    and gives the next era a safe zone from its start (State/Infra.hs:194-300).
    So with the tip in the summary's last era the telescope's current era is
    that era with ``TransitionUnknown tip``; with the tip before it, the era
    before it with ``TransitionKnown`` of the last transition. Other cases
    (transitions known further ahead than one era) have no telescope.
    """
    s = sm.decode_summary(bytes.fromhex(case["summary"]), case["n_eras"])
    tip = case["ledger_tip"]
    nxt = 0 if tip is None else tip + 1
    eras = s.eras
    last = eras[-1]
    if nxt >= last.era_start.bound_slot:
        past = tuple(Past(e.era_start, e.era_end) for e in eras[:-1])
        return TransitionUnknown(tip), HardForkState(past, Current(last.era_start, None))
    if len(eras) >= 2 and nxt >= eras[-2].era_start.bound_slot:
        past = tuple(Past(e.era_start, e.era_end) for e in eras[:-2])
        trans = TransitionKnown(case["transitions"][len(eras) - 2])
        return trans, HardForkState(past, Current(eras[-2].era_start, None))
    return None


@pytest.mark.parametrize("name", ["network", "summarize"])
def test_reconstruct_summary_matches_haskell_summaries(name: str) -> None:
    lines = _read(HFC_HISTORY / f"{name}.jsonl").decode().splitlines()
    checked = 0
    for line in lines:
        case = json.loads(line)
        shape = Shape(tuple(ep.decode_era_params(bytes.fromhex(h)) for h in case["shape"]))
        mapped = _as_reconstruct(case)
        if mapped is None:
            continue
        transition, st = mapped
        got = sm.encode_summary(reconstruct_summary(shape, transition, st)).hex()
        assert got == case["summary"], (case.get("name", case.get("seed")), transition)
        checked += 1
    assert checked >= (6 if name == "network" else 100), checked


def test_transition_impossible_applies_the_safe_zone_from_the_era_start() -> None:
    shape = _golden_shape()
    st = HardForkState((), Current(INIT_BOUND, None))
    s = reconstruct_summary(shape, TRANSITION_IMPOSSIBLE, st)
    params = shape.eras[0]
    zone = params.era_safe_zone.safe_from_tip  # type: ignore[union-attr]
    expected = mk_upper_bound(params, INIT_BOUND, sm.slot_to_epoch_bound(params, INIT_BOUND, zone))
    assert s.eras == (sm.EraSummary(INIT_BOUND, expected, params),)


def test_transition_known_in_the_last_era_has_no_successor() -> None:
    shape = Shape(_golden_shape().eras[:1])
    s = reconstruct_summary(
        shape, TransitionKnown(3), HardForkState((), Current(INIT_BOUND, None))
    )
    assert len(s.eras) == 1
    assert s.eras[0].era_end == mk_upper_bound(shape.eras[0], INIT_BOUND, 3)


# ---------------------------------------------------------------------------
# extendToSlot and WrongEra, with stand-in per-era configs
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _AtEpoch:
    """A partial config whose ``singleEraTransition`` is a fixed epoch (or none)."""

    epoch: int | None

    def single_era_transition(self, _params: Any, _start: Any, _st: Any) -> int | None:
        return self.epoch


@dataclass(frozen=True)
class _State:
    era: int
    tip: int | None = None

    def ledger_tip_slot(self) -> int | None:
        return self.tip


def _cfg(epochs: list[int | None]) -> HardForkLedgerConfig:
    shape = _golden_shape()
    return HardForkLedgerConfig(shape, tuple(_AtEpoch(e) for e in epochs))


def _translations(n: int) -> tuple[Translate[Any, Any], ...]:
    return tuple(Translate(lambda _e, st, i=i: _State(i + 1, st.tip)) for i in range(n))


def test_extend_to_slot_before_the_boundary_is_the_identity() -> None:
    cfg = _cfg([10, None, None, None, None, None, None, None])
    st = HardForkState((), Current(INIT_BOUND, _State(0, 5)))
    end = mk_upper_bound(cfg.shape.eras[0], INIT_BOUND, 10)
    assert extend_to_slot(cfg, end.bound_slot - 1, st) is st


def test_extend_to_slot_crosses_known_boundaries() -> None:
    cfg = _cfg([10, 11, None, None, None, None, None, None])
    st = HardForkState((), Current(INIT_BOUND, _State(0, 5)))
    byron_end = mk_upper_bound(cfg.shape.eras[0], INIT_BOUND, 10)
    shelley_end = mk_upper_bound(cfg.shape.eras[1], byron_end, 11)
    out = extend_to_slot(cfg, shelley_end.bound_slot, st, _translations(7))
    assert out.past == (Past(INIT_BOUND, byron_end), Past(byron_end, shelley_end))
    assert out.current == Current(shelley_end, _State(2, 5))
    # One slot earlier only the Byron boundary is crossed.
    one = extend_to_slot(cfg, shelley_end.bound_slot - 1, st, _translations(7))
    assert one.current == Current(byron_end, _State(1, 5))


def test_extend_to_slot_uses_the_cardano_table() -> None:
    """The default table is ``CanHardFork``'s: Byron -> Shelley needs a ``ByronLedgerState``."""
    from vibe.cardano.ledger.eras.shelley.api.byron_translation import ByronUTxONotTranslated

    cfg = _cfg([0, None, None, None, None, None, None, None])
    st = HardForkState((), Current(INIT_BOUND, _State(0)))
    with pytest.raises(ByronUTxONotTranslated):
        extend_to_slot(cfg, 0, st)


def test_extend_to_slot_into_dijkstra_is_unsupported() -> None:
    cfg = _cfg([0, 0, 0, 0, 0, 0, 0, None])
    st = HardForkState((), Current(INIT_BOUND, _State(0)))
    with pytest.raises(UnsupportedEra):
        extend_to_slot(cfg, 0, st, _translations(7))


def test_most_recent_transition_info() -> None:
    st = HardForkState((), Current(INIT_BOUND, _State(0, 7)))
    assert most_recent_transition_info(_cfg([4] + [None] * 7), st) == TransitionKnown(4)
    assert most_recent_transition_info(_cfg([None] * 8), st) == TransitionUnknown(7)
    origin = HardForkState((), Current(INIT_BOUND, _State(0, None)))
    assert most_recent_transition_info(_cfg([None] * 8), origin) == TransitionUnknown(None)


def test_match_era() -> None:
    conway = HardForkState((Past(INIT_BOUND, INIT_BOUND),) * 6, Current(INIT_BOUND, None))
    assert match_era(6, conway) is None
    assert match_era(5, conway) == MismatchEraInfo(
        5, SingleEraInfo("Babbage"), 6, SingleEraInfo("Conway")
    )
