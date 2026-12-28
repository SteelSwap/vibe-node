"""``ExtLedgerState`` tick-then-apply and its codec, with the HFC tick (m7.3.13b).

Evidence, all written by Haskell:

* ``golden/cardano/disk/ExtLedgerState_<era>`` (ouroboros-consensus-cardano at
  the 11.2.4 pin, Shelley to Conway): ``decodeExtLedgerState`` with the disk
  codecs and ``encodeExtLedgerState`` round-trip byte for byte; the same bytes
  as a 2-element (pre-Peras) list decode with ``defaultPerasState`` and
  re-encode to the 3-element golden; any other length fails with Haskell's
  text, after the ledger and header state are read (Extended.hs:455-505).
* Preview ``PraosState`` values a Haskell node wrote, and the original headers
  between them (tests/fixtures/praos/preview): ``tick_then_reapply`` over each
  header (HFC ledger tick, ``protocolLedgerView``, HFC ``tick`` with the
  ``EpochInfo`` of the ledger view, ``revalidateHeader``, HFC ``reupdate``)
  ends in the Haskell state, inside Conway epoch 1038 and across the epoch
  1038/1039 boundary. The telescope's past-era bounds are cut from a Haskell
  preview ledger snapshot (tests/conformance/vectors/consensus/hfc-telescope).
* The order of a block's checks is Haskell's ``applyHelper`` (Extended.hs:288-333):
  the ledger first, then ``validateHeader``.

The preview blocks are headers only, so the era ledger is the envelope-only
fake (:mod:`vibe.cardano.testing.fakes.era_ledger`), installed per test with
``with_era_ledgers``; its ``NewEpochState`` never changes, and the header
path reads only the ``PraosState``, so the comparisons above do not depend on
it. Conway's real era ledger (m7.4.25) is tested in test_shelley_ledger_glue.py.
"""

from __future__ import annotations

import ast
import json
import os
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import (
    DecoderErrorDeserialiseFailure,
    DecoderErrorLeftover,
)
from vibe.cardano.binary.reader import CborReader
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, UnsupportedEra
from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config
from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    read_cardano_protocol_params,
)
from vibe.cardano.consensus.hardfork.combinator import ledger as hfl
from vibe.cardano.consensus.hardfork.combinator import protocol as hfp
from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
from vibe.cardano.consensus.hardfork.combinator.block import HardForkHeader, OneEraTipInfo
from vibe.cardano.consensus.hardfork.combinator.state import (
    Current,
    HardForkState,
    Past,
    TransitionUnknown,
    Translate,
    decode_telescope_from,
)
from vibe.cardano.consensus.header_validation import (
    AnnTip,
    HeaderEnvelopeFailure,
    HeaderState,
    UnexpectedBlockNo,
)
from vibe.cardano.consensus.ledger.extended import (
    DEFAULT_PERAS_STATE,
    DEFAULT_PERAS_STATE_CBOR,
    ComputeLedgerEvents,
    ExtLedgerCfg,
    ExtLedgerState,
    ExtValidationErrorHeader,
    ExtValidationErrorLedger,
    LedgerResult,
    TopLevelConfig,
    apply_chain_tick,
    decode_ext_ledger_state,
    decode_peras_state,
    encode_ext_ledger_state,
    encode_peras_state,
    tick_then_apply,
    tick_then_reapply,
    tick_then_reapply_ledger_result,
)
from vibe.cardano.consensus.protocol import praos as P
from vibe.cardano.consensus.protocol.praos_common import MaxMajorProtVer
from vibe.cardano.consensus.shelley.block import mk_shelley_header
from vibe.cardano.consensus.shelley.ledger import ShelleyTip
from vibe.cardano.ledger.core.base_types import (
    NEUTRAL_NONCE,
    PositiveUnitInterval,
    mk_active_slot_coeff,
)
from vibe.cardano.network.block import ORIGIN
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.cardano.protocol.praos.header import decode_header
from vibe.cardano.testing.fakes.era_ledger import EnvelopeOnlyEraLedger

pytestmark = pytest.mark.golden

ROOT = Path(__file__).resolve().parents[4]
DISK = ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"
PREVIEW = Path(__file__).resolve().parents[1] / "fixtures/praos/preview"
PREVIEW_CONFIG = ROOT / "infra/preview-deploy/haskell-preview/config/config.json"
PREVIEW_BOUNDS = (
    ROOT / "tests/conformance/vectors/consensus/hfc-telescope/preview-past-bounds.json"
)
SRC = ROOT / "packages/vibe-cardano/src"
EVS = ComputeLedgerEvents.OmitLedgerEvents


def _read(path: Path) -> bytes:
    if not path.is_file():
        if os.environ.get("CI"):
            pytest.fail(f"missing Haskell evidence {path}: check out submodules")
        pytest.skip(f"{path.name} not checked out (git submodule update)")
    return path.read_bytes()


# ---------------------------------------------------------------------------
# The ExtLedgerState codec against the disk goldens
# ---------------------------------------------------------------------------

SHELLEY_BASED = ["Shelley", "Allegra", "Mary", "Alonzo", "Babbage", "Conway"]


def _decode(data: bytes) -> ExtLedgerState[Any]:
    return decode_ext_ledger_state(
        sd.decode_disk_ledger_state,
        sd.decode_disk_chain_dep_state,
        sd.decode_disk_ann_tip,
        decode_peras_state,
        data,
    )


def _encode(st: ExtLedgerState[Any]) -> bytes:
    return encode_ext_ledger_state(
        sd.encode_disk_ledger_state,
        sd.encode_disk_chain_dep_state,
        sd.encode_disk_ann_tip,
        encode_peras_state,
        st,
    )


@pytest.mark.parametrize("era", SHELLEY_BASED)
def test_ext_ledger_state_golden_round_trips(era: str) -> None:
    data = _read(DISK / f"ExtLedgerState_{era}")
    assert data[0] == 0x83
    st = _decode(data)
    assert st.ledger_state.era == CardanoEra[era.upper()]
    assert st.header_state.header_state_chain_dep.era == st.ledger_state.era
    assert st.peras_state == DEFAULT_PERAS_STATE
    assert _encode(st) == data


def test_conway_golden_parts_are_the_part_goldens() -> None:
    """``ExtLedgerState_Conway`` is ``ExtLedgerState ledgerState (genesisHeaderState
    chainDepState) defaultPerasState`` of the same example values as
    ``LedgerState_Conway`` and ``ChainDepState_Conway``
    (ouroboros-consensus-cardano unstable-shelley-testlib/Test/Consensus/Shelley/Examples.hs:373).
    """
    st = _decode(_read(DISK / "ExtLedgerState_Conway"))
    hs = st.header_state
    assert hs.header_state_tip is ORIGIN
    assert sd.encode_disk_chain_dep_state(hs.header_state_chain_dep) == _read(
        DISK / "ChainDepState_Conway"
    )
    assert sd.encode_disk_ledger_state(st.ledger_state) == _read(DISK / "LedgerState_Conway")


def _as_length(data: bytes, n: int) -> bytes:
    """The golden's bytes under a list header of ``n`` with ``n - 2`` Peras states."""
    assert data[0] == 0x83 and data.endswith(DEFAULT_PERAS_STATE_CBOR)
    body = data[1 : -len(DEFAULT_PERAS_STATE_CBOR)]
    return bytes([0x80 + n]) + body + DEFAULT_PERAS_STATE_CBOR * max(n - 2, 0)


def test_two_element_ext_ledger_state_decodes_with_default_peras_state() -> None:
    data = _read(DISK / "ExtLedgerState_Conway")
    st = _decode(_as_length(data, 2))
    assert st.peras_state == DEFAULT_PERAS_STATE
    assert _encode(st) == data  # encodeExtLedgerState always writes 3 fields


@pytest.mark.parametrize("n", [0, 1, 4])
def test_other_lengths_fail_with_haskells_text(n: int) -> None:
    data = _read(DISK / "ExtLedgerState_Conway")
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode(_as_length(data, n))
    assert ei.value.label == "ExtLedgerState"
    assert f"unexpected list length: {n}" in ei.value.message


def test_length_is_checked_after_the_ledger_and_header_state() -> None:
    """A bad length behind a malformed header state reports the header state first."""
    data = _read(DISK / "ExtLedgerState_Conway")
    r = CborReader(data)
    r.decode_list_len()
    r.skip_term()  # ledger state
    at = r.offset()
    assert data[at] == 0x82  # HeaderState: encodeListLen 2
    bad = b"\x84" + data[1:at] + b"\x83" + data[at + 1 :]
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode(bad)
    assert "HeaderState" in ei.value.message
    assert "unexpected list length" not in ei.value.message


def test_trailing_bytes_are_leftover() -> None:
    with pytest.raises(DecoderErrorLeftover):
        _decode(_read(DISK / "ExtLedgerState_Conway") + b"\x00")


# ---------------------------------------------------------------------------
# Preview: tick_then_reapply replays Haskell's PraosState
# ---------------------------------------------------------------------------

PREVIEW_ASC = mk_active_slot_coeff(PositiveUnitInterval.bound_rational(Fraction(1, 20)))


def _praos_params(era: CardanoEra) -> P.PraosParams:
    return P.mk_praos_params(
        era,
        slots_per_kes_period=129600,
        active_slots_coeff=PREVIEW_ASC,
        security_param=432,
        max_kes_evolutions=62,
        max_major_pv=MaxMajorProtVer(11),
    )


def _preview_ledger_config() -> Any:
    npc = build_node_configuration(["run", "--config", str(_read_path(PREVIEW_CONFIG))])
    return cardano_ledger_config(read_cardano_protocol_params(npc.protocol_config))


def _read_path(path: Path) -> Path:
    _read(path)
    return path


def _preview_past() -> tuple[tuple[Past, ...], Any]:
    """The past-era bounds of preview's Conway telescope, from a Haskell snapshot."""
    vec = json.loads(PREVIEW_BOUNDS.read_bytes())
    raw = bytes.fromhex("87" + "".join(vec["past"]) + "82" + vec["current_start"] + "00")
    st = decode_telescope_from(VersionedDecoder(raw, 2), lambda d, _era: d.decode_word8())
    return st.past, st.current.current_start


def _preview_cfg() -> ExtLedgerCfg:
    ledger = _preview_ledger_config()
    per_era: list[Any] = [object()] * 8
    per_era[CardanoEra.BABBAGE] = _praos_params(CardanoEra.BABBAGE)
    per_era[CardanoEra.CONWAY] = _praos_params(CardanoEra.CONWAY)
    protocol = hfp.HardForkConsensusConfig(432, ledger.shape, tuple(per_era))
    return ExtLedgerCfg(
        TopLevelConfig(
            protocol=protocol, ledger=ledger, block=None, codec=None, storage=None, checkpoints={}
        )
    )


def _praos_state(name: str) -> P.PraosState:
    """A preview ``PraosState``; a 10.x 7-field state gets a neutral previous epoch
    nonce (ouroboros-consensus 5598d9fbbb added the field; the first epoch
    boundary overwrites it).
    """
    data = (PREVIEW / name).read_bytes()
    if data[2] == 0x87:
        r = CborReader(data)
        r.decode_list_len(), r.decode_word(), r.decode_list_len()
        for _ in range(5):
            r.skip_term()
        at = r.offset()
        data = bytes([0x82, 0x00, 0x88]) + data[3:at] + NEUTRAL_NONCE.to_cbor() + data[at:]
    return P.decode_praos_state(data)


class _Block:
    """A Cardano block as far as ``tick_then_*`` reads it: its era and ``getHeader``."""

    def __init__(self, era: CardanoEra, header: Any) -> None:
        self.era_index = int(era)
        self._header = HardForkHeader(int(era), header)

    def get_header(self) -> HardForkHeader:
        return self._header


def _blocks(era: CardanoEra, name: str) -> list[_Block]:
    data = (PREVIEW / name).read_bytes()
    r = VersionedDecoder(data, 9)
    out = []
    while not r.at_end():
        out.append(_Block(era, mk_shelley_header(decode_header(r))))
    return out


def _ext_state(era: CardanoEra, praos: P.PraosState, first: _Block, start_slot: int) -> Any:
    """Preview's telescope (Haskell bounds) around the golden ``ShelleyLedgerState`` of
    ``era``, its tip moved to ``start_slot``; the header state holds ``praos``.
    """
    past, conway_start = _preview_past()
    if era == CardanoEra.CONWAY:
        era_past, era_start = past, conway_start
    else:
        era_past, era_start = past[: int(era)], past[int(era)].past_start
    golden = sd.decode_disk_ledger_state(_read(DISK / f"LedgerState_{era.name.title()}"))
    fields = first.get_header().get_header_fields()
    prev = first.get_header().header_prev_hash().hash
    shelley = replace(
        golden.current.current_state,
        shelley_ledger_tip=ShelleyTip(start_slot, fields.block_no - 1, prev),
    )
    ledger = HardForkState(era_past, Current(era_start, shelley))
    chain_dep = HardForkState(era_past, Current(era_start, praos))
    tip = AnnTip(start_slot, fields.block_no - 1, OneEraTipInfo(int(era), prev))
    return ExtLedgerState(ledger, HeaderState(tip, chain_dep))


PREVIEW_REPLAYS = [
    # Conway epoch 1038, across both randomness-window cut-offs (11.2.4 states).
    (
        CardanoEra.CONWAY,
        "praos_state_89735034.cbor",
        "praos_state_89743744.cbor",
        "headers_89735035_89743744.cbor",
        89735034,
        89743744,
    ),
    # Across the Conway epoch 1038/1039 boundary (slot 89769600).
    (
        CardanoEra.CONWAY,
        "praos_state_89766608.cbor",
        "praos_state_89771093.cbor",
        "headers_89765263_89771093.cbor",
        89766608,
        89771093,
    ),
]
# The Babbage fixtures (epoch 200) are not replayed here: the ledger view of a
# Babbage state needs its pre-Conway ``getPParams``, and the ledger codec reads
# only Conway's gov state (repair scope is Conway). The Praos part of that replay
# is test_praos_chain_dep_state.py's.


@pytest.mark.parametrize(("era", "start", "end", "headers", "lo", "hi"), PREVIEW_REPLAYS)
def test_tick_then_reapply_replays_preview_to_the_haskell_praos_state(
    era: CardanoEra, start: str, end: str, headers: str, lo: int, hi: int
) -> None:
    cfg = _preview_cfg()
    blocks = [
        b for b in _blocks(era, headers) if lo < b.get_header().get_header_fields().slot <= hi
    ]
    assert blocks
    st = _ext_state(era, _praos_state(start), blocks[0], lo)
    with hfl.with_era_ledgers({era: EnvelopeOnlyEraLedger(era.name)}):
        for blk in blocks:
            st = tick_then_reapply(EVS, cfg, blk, st)
    last = blocks[-1].get_header().get_header_fields()
    assert P.encode_praos_state(st.header_state.header_state_chain_dep.current.current_state) == (
        (PREVIEW / end).read_bytes()
    )
    assert st.header_state.header_state_tip == AnnTip(
        last.slot, last.block_no, OneEraTipInfo(int(era), last.hash)
    )
    assert st.ledger_state.current.current_state.shelley_ledger_tip == ShelleyTip(
        last.slot, last.block_no, last.hash
    )
    assert st.ledger_state.past == st.header_state.header_state_chain_dep.past
    assert st.peras_state == DEFAULT_PERAS_STATE


def test_apply_chain_tick_derives_the_view_from_the_ticked_ledger() -> None:
    era = CardanoEra.CONWAY
    blk = _blocks(era, "headers_89765263_89771093.cbor")[-1]
    st = _ext_state(era, _praos_state("praos_state_89766608.cbor"), blk, 89766608)
    slot = blk.get_header().get_header_fields().slot
    with hfl.with_era_ledgers({era: EnvelopeOnlyEraLedger(era.name)}):
        ticked = apply_chain_tick(EVS, _preview_cfg(), slot, st).lr_result
    view = ticked.ledger_view
    assert view.transition == TransitionUnknown(89766608)
    assert view.per_era.past == st.ledger_state.past
    nes = st.ledger_state.current.current_state.shelley_ledger_state
    assert view.per_era.current.current_state.plv_pool_distr == nes.nes_pd
    # The tick crossed into epoch 1039: the header state's nonces rotated.
    praos = ticked.ticked_header_state.ticked_header_state_chain_dep.per_era.current.current_state
    before = st.header_state.header_state_chain_dep.current.current_state
    assert praos.ticked_praos_state_chain_dep_state.praos_state_previous_epoch_nonce == (
        before.praos_state_epoch_nonce
    )
    assert ticked.ticked_header_state.unticked_header_state_tip == st.header_state.header_state_tip
    assert ticked.ticked_peras_state == st.peras_state


EPOCH_1039 = 89769600
"""The first slot of preview epoch 1039: 1039 * 86400 (preview Shelley genesis
``epochLength``; the eras before Conway are bounded by the Haskell snapshot's
telescope). The Haskell ``PraosState`` of slot 89771093 is past it."""


@pytest.mark.parametrize(("slot", "rotated"), [(EPOCH_1039 - 1, False), (EPOCH_1039, True)])
def test_header_state_tick_rotates_the_nonces_exactly_at_the_epoch_boundary(
    slot: int, rotated: bool
) -> None:
    """``tickHeaderState`` at the tick's own slot (Extended.hs:240-245), with the
    ``EpochInfo`` of the ledger view (Protocol.hs:198-240): the last slot of epoch
    1038 leaves the ``PraosState`` as it is, the first slot of 1039 rotates it
    (``tickChainDepState``, Praos.hs:442-468).
    """
    era = CardanoEra.CONWAY
    blk = _blocks(era, "headers_89765263_89771093.cbor")[-1]
    st = _ext_state(era, _praos_state("praos_state_89766608.cbor"), blk, 89766608)
    with hfl.with_era_ledgers({era: EnvelopeOnlyEraLedger(era.name)}):
        ticked = apply_chain_tick(EVS, _preview_cfg(), slot, st).lr_result
    before = st.header_state.header_state_chain_dep.current.current_state
    after = ticked.ticked_header_state.ticked_header_state_chain_dep.per_era.current.current_state
    after_state = after.ticked_praos_state_chain_dep_state
    if rotated:
        assert after_state.praos_state_previous_epoch_nonce == before.praos_state_epoch_nonce
        assert after_state.praos_state_last_epoch_block_nonce == before.praos_state_lab_nonce
    else:
        assert after_state == before


def test_hfc_tick_aligns_the_protocol_telescope_before_ticking() -> None:
    """The HFC ``tick`` is ``State.align`` with the ledger view, then the era's tick
    (Protocol.hs:198-240, State/Infra.hs:133-188): a protocol telescope still in
    Babbage, ticked with a Conway ledger view, comes out in Conway with the view's
    bounds (Haskell's preview snapshot) and ticked as the Conway telescope is
    (Praos to Praos is the identity, ShelleyHFC.hs:272-287).
    """
    era = CardanoEra.CONWAY
    blk = _blocks(era, "headers_89765263_89771093.cbor")[-1]
    st = _ext_state(era, _praos_state("praos_state_89766608.cbor"), blk, 89766608)
    slot = blk.get_header().get_header_fields().slot
    cfg = _preview_cfg()
    with hfl.with_era_ledgers({era: EnvelopeOnlyEraLedger(era.name)}):
        ticked = apply_chain_tick(EVS, cfg, slot, st).lr_result
    view = ticked.ledger_view
    past = view.per_era.past
    praos = st.header_state.header_state_chain_dep.current.current_state
    behind = HardForkState(
        past[: CardanoEra.BABBAGE], Current(past[CardanoEra.BABBAGE].past_start, praos)
    )
    got = hfp.tick(cfg.top_level_config.protocol, view, slot, behind)
    assert got.per_era.past == past
    assert got.per_era == ticked.ticked_header_state.ticked_header_state_chain_dep.per_era


def test_the_peras_state_is_carried_through_the_tick_and_the_block() -> None:
    """11.2.4 keeps the Peras state on a tick (the resolver tick is commented out,
    "HOTFIX: disabled for now", Extended.hs:248-257), and a block without a Peras
    certificate keeps the ticked one (``reapplyBlockLedgerResult``, Extended.hs:386-405;
    ``applyHelper``'s ``Nothing`` branch, :305-333).
    """
    era = CardanoEra.CONWAY
    blk = _blocks(era, "headers_89765263_89771093.cbor")[-1]
    st = _ext_state(era, _praos_state("praos_state_89766608.cbor"), blk, 89766608)
    peras = replace(DEFAULT_PERAS_STATE, latest_peras_cert_on_chain_round=7)
    st = replace(st, peras_state=peras)
    cfg = _preview_cfg()
    with hfl.with_era_ledgers({era: EnvelopeOnlyEraLedger(era.name)}):
        slot = blk.get_header().get_header_fields().slot
        assert apply_chain_tick(EVS, cfg, slot, st).lr_result.ticked_peras_state == peras
        assert tick_then_reapply(EVS, cfg, blk, st).peras_state == peras


# ---------------------------------------------------------------------------
# applyHelper: the ledger first, then the header
# ---------------------------------------------------------------------------


class _RejectingLedger:
    def __init__(self) -> None:
        self.blocks = 0

    def apply_chain_tick_ledger_result(self, evs: Any, cfg: Any, slot: int, st: Any) -> Any:
        return EnvelopeOnlyEraLedger("Conway").apply_chain_tick_ledger_result(evs, cfg, slot, st)

    def apply_block_ledger_result_with_validation(self, *_a: Any) -> Any:
        self.blocks += 1
        return "ledger says no"


def _first_conway_block_and_state(bad_block_no: bool) -> tuple[_Block, Any]:
    blk = _blocks(CardanoEra.CONWAY, "headers_89765263_89771093.cbor")[-1]
    st = _ext_state(CardanoEra.CONWAY, _praos_state("praos_state_89766608.cbor"), blk, 89766608)
    if bad_block_no:
        tip = st.header_state.header_state_tip
        st = replace(
            st,
            header_state=replace(
                st.header_state, header_state_tip=replace(tip, ann_tip_block_no=0)
            ),
        )
    return blk, st


def test_ledger_error_is_reported_before_a_header_error() -> None:
    blk, st = _first_conway_block_and_state(bad_block_no=True)
    rejecting = _RejectingLedger()
    with hfl.with_era_ledgers({CardanoEra.CONWAY: rejecting}):
        with pytest.raises(ExtValidationErrorLedger) as ei:
            tick_then_apply(EVS, _preview_cfg(), blk, st)
    err = ei.value.error
    assert isinstance(err, hfl.HardForkLedgerErrorFromEra)
    assert (err.era, err.error) == (CardanoEra.CONWAY, "ledger says no")
    assert rejecting.blocks == 1


def test_header_is_validated_once_the_ledger_accepts() -> None:
    blk, st = _first_conway_block_and_state(bad_block_no=True)
    fields = blk.get_header().get_header_fields()
    with hfl.with_era_ledgers({CardanoEra.CONWAY: EnvelopeOnlyEraLedger("Conway")}):
        with pytest.raises(ExtValidationErrorHeader) as ei:
            tick_then_apply(EVS, _preview_cfg(), blk, st)
    err = ei.value.error
    assert isinstance(err, HeaderEnvelopeFailure)
    assert err.error == UnexpectedBlockNo(expected=1, actual=fields.block_no)


def test_wrong_era_block_is_a_ledger_error() -> None:
    blk, st = _first_conway_block_and_state(bad_block_no=False)
    babbage = _Block(CardanoEra.BABBAGE, blk.get_header().header)
    with hfl.with_era_ledgers({CardanoEra.CONWAY: EnvelopeOnlyEraLedger("Conway")}):
        with pytest.raises(ExtValidationErrorLedger) as ei:
            tick_then_apply(EVS, _preview_cfg(), babbage, st)
    assert isinstance(ei.value.error, hfl.HardForkLedgerErrorWrongEra)
    assert ei.value.error.mismatch.other_era.single_era_name == "Babbage"
    assert ei.value.error.mismatch.ledger_era.single_era_name == "Conway"


def test_events_are_tagged_with_the_era_tick_first() -> None:
    """``tickThenReapplyLedgerResult``: the tick's events, then the block's
    (Ledger/Abstract.hs:223-242), each wrapped by ``injectLedgerEvent``.
    """
    blk, st = _first_conway_block_and_state(bad_block_no=False)
    fake = EnvelopeOnlyEraLedger("Conway")

    class _Evented:
        def apply_chain_tick_ledger_result(self, *a: Any) -> Any:
            return LedgerResult(("tick",), fake.apply_chain_tick_ledger_result(*a).lr_result)

        def apply_block_ledger_result_with_validation(self, *a: Any) -> Any:
            r = fake.apply_block_ledger_result_with_validation(*a)
            return LedgerResult(("bbody",), r.lr_result)

    with hfl.with_era_ledgers({CardanoEra.CONWAY: _Evented()}):
        res = tick_then_reapply_ledger_result(
            ComputeLedgerEvents.ComputeLedgerEvents, _preview_cfg(), blk, st
        )
    assert res.lr_events == (
        hfl.OneEraLedgerEvent(CardanoEra.CONWAY, "tick"),
        hfl.OneEraLedgerEvent(CardanoEra.CONWAY, "bbody"),
    )


def test_era_dispatch_is_the_real_conway_ledger_unless_a_test_installs_one() -> None:
    """Conway dispatches to its ``ShelleyBlock`` instance (m7.4.25); the pre-Conway eras
    have no ported rules (DEFER-LOW) and Byron is ``ByronBlockNotSupported``; a fake
    installed with ``with_era_ledgers`` holds only inside its ``with`` block.
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import ByronBlockNotSupported
    from vibe.cardano.consensus.shelley.ledger import CONWAY_LEDGER

    assert hfl.era_ledger(CardanoEra.CONWAY) is CONWAY_LEDGER
    with hfl.with_era_ledgers({CardanoEra.CONWAY: EnvelopeOnlyEraLedger("Conway")}):
        assert isinstance(hfl.era_ledger(CardanoEra.CONWAY), EnvelopeOnlyEraLedger)
    assert hfl.era_ledger(CardanoEra.CONWAY) is CONWAY_LEDGER
    for era in (CardanoEra.SHELLEY, CardanoEra.ALONZO, CardanoEra.BABBAGE):
        with pytest.raises(NotImplementedError, match="DEFER-LOW"):
            hfl.era_ledger(era)
    with pytest.raises(ByronBlockNotSupported):
        hfl.era_ledger(CardanoEra.BYRON)


def test_the_era_ledger_fake_is_never_reached_from_src() -> None:
    """Plan §2.4: no module under ``src`` outside ``vibe.cardano.testing`` imports the
    envelope-only fake, and none but the HFC's own dispatch names ``with_era_ledgers``.
    The old ``reapply_only`` placeholder module is gone.
    """
    assert not (SRC / "vibe/cardano/consensus/hardfork/combinator/reapply_only.py").exists()
    hits = []
    for path in SRC.rglob("*.py"):
        rel = path.relative_to(SRC).as_posix()
        if rel.startswith("vibe/cardano/testing/"):
            continue
        if rel == "vibe/cardano/consensus/hardfork/combinator/ledger.py":
            continue
        text = path.read_text()
        if not any(
            w in text
            for w in (
                "era_ledger import",
                "EnvelopeOnlyEraLedger",
                "with_era_ledgers",
                "reapply_only",
            )
        ):
            continue
        for node in ast.walk(ast.parse(text)):
            if (
                isinstance(node, ast.ImportFrom)
                and node.module
                and (node.module.endswith("fakes.era_ledger") or "reapply_only" in node.module)
            ):
                hits.append(rel)
            if isinstance(node, ast.Attribute) and node.attr == "with_era_ledgers":
                hits.append(rel)
            if isinstance(node, ast.Name) and node.id in {
                "EnvelopeOnlyEraLedger",
                "ReapplyOnlyEraLedger",
                "with_era_ledgers",
            }:
                hits.append(rel)
    assert hits == []


# ---------------------------------------------------------------------------
# HFC tick: align across a boundary, and its precondition
# ---------------------------------------------------------------------------


def test_align_moves_babbage_chain_dep_state_to_the_conway_view() -> None:
    """A Babbage ``PraosState`` ticked with a Conway ledger view crosses into Conway at
    the end Haskell's snapshot records for Babbage; Praos to Praos is the identity
    (``translateChainDepStateAcrossShelley``, ShelleyHFC.hs:272-287).
    """
    past, conway_start = _preview_past()
    praos = _praos_state("praos_state_17340524.cbor")
    chain_dep = HardForkState(past[:5], Current(past[5].past_start, praos))
    view = HardForkState(past, Current(conway_start, object()))
    cfg = _preview_cfg().top_level_config.protocol
    aligned = hfp.align(hfp.consensus_translations(cfg), view, chain_dep)
    assert aligned.past == past
    assert aligned.current == Current(conway_start, praos)
    assert hfp.align(hfp.consensus_translations(cfg), view, aligned) is aligned
    with pytest.raises(RuntimeError, match="precondition"):
        hfp.align(hfp.consensus_translations(cfg), chain_dep, aligned)


def test_tick_into_dijkstra_is_unsupported() -> None:
    cfg = _preview_cfg().top_level_config.protocol
    table = hfp.consensus_translations(cfg)
    assert len(table) == 7
    with pytest.raises(UnsupportedEra):
        table[CardanoEra.CONWAY].translate_with(0, object())
    with pytest.raises(NotImplementedError, match="m7.3.18"):
        table[CardanoEra.BYRON].translate_with(0, object())
    assert isinstance(table[CardanoEra.ALLEGRA], Translate)
