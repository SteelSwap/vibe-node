"""The hard fork block's header instances (m7.3.8a): ``AnnTip``, envelope, wrong era.

* ``distribAnnTip``/``undistribAnnTip`` and the NS ``AnnTip`` disk codec are
  checked byte for byte by the ``cardano/disk/AnnTip_*`` goldens
  (``test_codec_goldens.py``); here their inverse law and the Byron/Dijkstra
  refusals.
* ``BasicEnvelopeValidation (HardForkBlock xs)`` (Block.hs:237-279): within an
  era the era's rule, across eras ``succ``; checked on real Conway headers an
  11.2.4 node wrote, wrapped as ``HardForkHeader``.
* ``ValidateEnvelope (HardForkBlock xs)`` (Ledger.hs:392-440): an era mismatch
  between the header and the ledger view is ``HardForkEnvelopeErrWrongEra``
  (header era first), raised after the generic checks; a matching era reaches
  the per-era hook, plan module 3.8b. These verdicts are supporting until the
  ``validate_header`` oracle op runs (oracle image queue).
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW
from vibe.cardano.consensus import header_validation as hv
from vibe.cardano.consensus.hardfork.cardano.eras import (
    ByronBlockNotSupported,
    CardanoEra,
    UnsupportedEra,
)
from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
from vibe.cardano.consensus.hardfork.combinator.block import (
    HardForkHeader,
    OneEraTipInfo,
    distrib_ann_tip,
    undistrib_ann_tip,
)
from vibe.cardano.consensus.hardfork.combinator.ledger import (
    HardForkEnvelopeErr,
    HardForkEnvelopeErrWrongEra,
)
from vibe.cardano.consensus.hardfork.combinator.protocol import HardForkLedgerView
from vibe.cardano.consensus.hardfork.combinator.state import (
    TRANSITION_IMPOSSIBLE,
    Current,
    HardForkState,
    Past,
)
from vibe.cardano.consensus.hardfork.history.summary import INIT_BOUND
from vibe.cardano.consensus.ledger.extended import TopLevelConfig
from vibe.cardano.consensus.ledger.query import MismatchEraInfo, SingleEraInfo
from vibe.cardano.consensus.shelley.block import mk_shelley_header
from vibe.cardano.network.block import BlockHash
from vibe.cardano.protocol.praos.header import decode_header

IMMUTABLE = Path(__file__).resolve().parents[1] / "fixtures/haskell-db/preview/immutable"
CFG = TopLevelConfig(None, None, None, None, None, {})


def _conway_headers(n: int) -> list[HardForkHeader]:
    data = (IMMUTABLE / "30380.chunk").read_bytes()
    sec = (IMMUTABLE / "30380.secondary").read_bytes()
    out = []
    for i in range(0, 56 * n, 56):
        e = sec[i : i + 56]
        start = int.from_bytes(e[0:8]) + int.from_bytes(e[8:10])
        raw = data[start : start + int.from_bytes(e[10:12])]
        hdr = decode_full(ERA_PROT_VER_LOW["Conway"], "Header", decode_header, raw)
        out.append(HardForkHeader(CardanoEra.CONWAY, mk_shelley_header(hdr)))
    return out


def _view(era: CardanoEra) -> HardForkLedgerView:
    past = tuple(Past(INIT_BOUND, INIT_BOUND) for _ in range(era))
    return HardForkLedgerView(
        TRANSITION_IMPOSSIBLE, HardForkState(past, Current(INIT_BOUND, "lv"))
    )


def test_distrib_undistrib_are_inverse() -> None:
    tip = hv.AnnTip(14, 6, OneEraTipInfo(5, b"\x01" * 32))
    era, era_tip = distrib_ann_tip(tip)
    assert (era, era_tip) == (5, hv.AnnTip(14, 6, b"\x01" * 32))
    assert undistrib_ann_tip(era, era_tip) == tip
    assert hv.ann_tip_hash(tip) == b"\x01" * 32


def test_byron_and_dijkstra_ann_tips_are_refused() -> None:
    with pytest.raises(ByronBlockNotSupported):
        sd.encode_disk_ann_tip(hv.AnnTip(1, 1, OneEraTipInfo(0, b"\x00" * 32)))
    with pytest.raises(UnsupportedEra):
        sd.encode_disk_ann_tip(hv.AnnTip(1, 1, OneEraTipInfo(7, b"\x00" * 32)))


def test_hard_fork_header_fields_are_the_era_headers() -> None:
    prev, hdr = _conway_headers(2)
    assert hdr.get_header_fields() == hdr.header.get_header_fields()
    assert hdr.header_prev_hash() == BlockHash(prev.header.shelley_header_hash)
    assert hdr.get_tip_info() == OneEraTipInfo(6, hdr.header.shelley_header_hash)
    assert hv.get_ann_tip(hdr).ann_tip_info.era_index == 6


def test_hfc_next_block_no_and_slot_within_and_across_eras() -> None:
    same = OneEraTipInfo(6, b"\x01" * 32)
    assert HardForkHeader.expected_next_block_no(same, same, 9) == 10
    assert HardForkHeader.minimum_next_slot_no(same, same, 9) == 10
    # Across an era boundary the HFC expects ``succ`` without asking either era,
    # so a Byron tip followed by a Shelley header needs no Byron code.
    byron = OneEraTipInfo(0, b"\x02" * 32)
    shelley = OneEraTipInfo(1, b"\x03" * 32)
    assert HardForkHeader.expected_next_block_no(byron, shelley, 9) == 10
    assert HardForkHeader.minimum_next_slot_no(byron, shelley, 9) == 10
    with pytest.raises(ByronBlockNotSupported):  # Byron within Byron: TipInfoIsEBB
        HardForkHeader.expected_next_block_no(byron, byron, 9)
    assert HardForkHeader.expected_first_block_no() == 0
    assert HardForkHeader.minimum_possible_slot_no() == 0


def test_wrong_era_header() -> None:
    """A Conway header against a Babbage ledger view: ``HardForkEnvelopeErrWrongEra``
    with the header's era first (``bihcmap singleEraInfo ledgerViewInfo``).
    """
    prev, hdr = _conway_headers(2)
    with pytest.raises(hv.OtherHeaderEnvelopeError) as e:
        hv.validate_envelope(CFG, _view(CardanoEra.BABBAGE), hv.get_ann_tip(prev), hdr)
    err = e.value.error
    assert isinstance(err, HardForkEnvelopeErrWrongEra)
    assert isinstance(err, HardForkEnvelopeErr)
    assert err.mismatch == MismatchEraInfo(6, SingleEraInfo("Conway"), 5, SingleEraInfo("Babbage"))


def test_generic_checks_run_before_the_era_check() -> None:
    prev, hdr = _conway_headers(2)
    tip = replace(hv.get_ann_tip(prev), ann_tip_block_no=0)
    with pytest.raises(hv.UnexpectedBlockNo):
        hv.validate_envelope(CFG, _view(CardanoEra.BABBAGE), tip, hdr)


def test_matching_era_reaches_the_per_era_hook() -> None:
    """``distribTopLevelConfig`` and the Shelley ``envelopeChecks`` are plan module 3.8b."""
    prev, hdr = _conway_headers(2)
    with pytest.raises(NotImplementedError, match="m7.3.8b"):
        hv.validate_envelope(CFG, _view(CardanoEra.CONWAY), hv.get_ann_tip(prev), hdr)


def test_validate_view_tags_the_era(monkeypatch: pytest.MonkeyPatch) -> None:
    """``OneEraValidateView``: the era's ``validateView`` (plan module 3.5's), tagged."""
    from vibe.cardano.consensus.shelley import block as shelley_block

    _, hdr = _conway_headers(2)
    monkeypatch.setattr(shelley_block, "validate_view", lambda h: ("view", h))
    assert hdr.validate_view(None) == (CardanoEra.CONWAY, ("view", hdr.header))
