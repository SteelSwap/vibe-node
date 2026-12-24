"""``Ouroboros.Consensus.HeaderStateHistory`` (m7.3.8a): append, trim, rewind, time.

Supporting tests (plan rule 6): the history is the ``AnchoredSeq`` semantics of
``current``/``append``/``trim``/``rewind`` (HeaderStateHistory.hs:82-147 over
ouroboros-network ``AnchoredSeq.anchorNewest``/``splitAfterMeasure``), checked
case by case against what those functions do, including the anchor and
several states at one slot. The slot-to-time query is the merged
``Summary``/``Qry`` of plan module 3.4, already verified against Haskell
vectors; here it only has to be the one ``mkHeaderStateWithTimeFromSummary``
uses (``fromWithOrigin 0`` of the tip slot).
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

import pytest

from vibe.cardano.consensus import header_validation as hv
from vibe.cardano.consensus.blockchain_time import RelativeTime, SlotLength
from vibe.cardano.consensus.hardfork.history.summary import never_forks_summary
from vibe.cardano.consensus.ledger.extended import TopLevelConfig
from vibe.cardano.network.block import (
    GENESIS_HASH,
    ORIGIN,
    BlockHash,
    ChainHash,
    HeaderFields,
    Point,
)


def _hswt(slot: int | None, h: int = 0) -> hv.HeaderStateWithTime[str]:
    tip = ORIGIN if slot is None else hv.AnnTip(slot, slot, bytes([h]) * 32)
    t = RelativeTime(Fraction(0 if slot is None else slot))
    return hv.HeaderStateWithTime(hv.HeaderState(tip, f"cds{slot}/{h}"), t)


def _point(slot: int, h: int = 0) -> Point:
    return Point(slot, bytes([h]) * 32)


def _history(*slots: int) -> hv.HeaderStateHistory[str]:
    return hv.HeaderStateHistory(_hswt(None), tuple(_hswt(s) for s in slots))


def test_current_and_append() -> None:
    h = hv.HeaderStateHistory(_hswt(None))
    assert h.current() == _hswt(None)
    h2 = h.append(_hswt(3))
    assert h2.current() == _hswt(3)
    assert h.current() == _hswt(None)  # persistent


@pytest.mark.parametrize(
    ("n", "anchor", "kept"),
    [
        (5, None, [1, 2, 3]),
        (3, None, [1, 2, 3]),
        (2, 1, [2, 3]),
        (0, 3, []),
        (-1, 3, []),
    ],
)
def test_trim(n: int, anchor: int | None, kept: list[int]) -> None:
    """``anchorNewest (fromIntegral n)``: the anchor is not counted. ``-1`` goes to
    ``Word64`` and back to ``Int`` inside ``anchorNewest`` (``toDrop = len -
    fromIntegral n = len + 1``), so every state is dropped.
    """
    t = _history(1, 2, 3).trim(n)
    assert t.anchor == _hswt(anchor)
    assert [s.hswt_header_state.header_state_tip.ann_tip_slot_no for s in t.states] == kept


def test_trim_empty_history() -> None:
    """``anchorNewest`` of an empty sequence is the sequence (``linearDrop`` of ``Empty``)."""
    h = hv.HeaderStateHistory(_hswt(4))
    assert h.trim(-1) == h
    assert h.trim(0) == h


def test_rewind_split_is_the_prefix_up_to_the_first_larger_measure() -> None:
    """``FT.split (measureMax > k)`` cuts before the first state whose slot exceeds ``k``;
    a state at ``k`` after it is not searched.
    """
    h = hv.HeaderStateHistory(_hswt(None), (_hswt(5), _hswt(4)))
    assert h.rewind(_point(4)) is None


def test_rewind_to_a_state() -> None:
    h = _history(1, 2, 3, 4)
    prefix, oldest = h.rewind(_point(2))
    assert prefix == _history(1, 2)
    assert oldest == _hswt(3)


def test_rewind_to_the_tip_rewinds_nothing() -> None:
    h = _history(1, 2)
    assert h.rewind(_point(2)) == (h, None)


def test_rewind_to_the_anchor() -> None:
    """``anchorMeasure s == k, p (Left a)``: an empty sequence with the anchor, all rewound."""
    h = _history(1, 2)
    assert h.rewind(ORIGIN) == (hv.HeaderStateHistory(_hswt(None)), _hswt(1))
    anchored = hv.HeaderStateHistory(_hswt(5), (_hswt(6),))
    assert anchored.rewind(_point(5)) == (hv.HeaderStateHistory(_hswt(5)), _hswt(6))


def test_rewind_to_an_unknown_point() -> None:
    h = _history(1, 2, 4)
    assert h.rewind(_point(3)) is None  # no state at that slot
    assert h.rewind(_point(2, h=9)) is None  # slot known, hash not
    assert hv.HeaderStateHistory(_hswt(5), (_hswt(6),)).rewind(ORIGIN) is None  # before the anchor


def test_rewind_with_two_states_at_one_slot() -> None:
    """``splitAfterMeasure`` tries the states with the slot newest first (EBB-like)."""
    h = hv.HeaderStateHistory(_hswt(None), (_hswt(1), _hswt(2, h=1), _hswt(2, h=2), _hswt(3)))
    prefix, oldest = h.rewind(_point(2, h=1))
    assert prefix.states == (_hswt(1), _hswt(2, h=1))
    assert oldest == _hswt(2, h=2)


def test_header_state_with_time_from_summary() -> None:
    """``slot = fromWithOrigin 0 (pointSlot (headerStatePoint hst))``, then ``slotToWallclock``."""
    summary = never_forks_summary(100, SlotLength(Fraction(2)), 20, None)
    at_origin = hv.mk_header_state_with_time_from_summary(summary, hv.genesis_header_state("s"))
    assert at_origin.hswt_slot_time == RelativeTime(Fraction(0))
    st = hv.HeaderState(hv.AnnTip(7, 3, b"\x01" * 32), "s")
    assert hv.mk_header_state_with_time_from_summary(summary, st).hswt_slot_time == RelativeTime(
        Fraction(14)
    )


class _Proto:
    def tick_chain_dep_state(self, cfg: object, lv: object, slot: int, s: object) -> object:
        return ("ticked", slot, s)

    def update_chain_dep_state(self, cfg: object, view: object, slot: int, t: object) -> object:
        return ("updated", t)


@dataclass(frozen=True, slots=True)
class _Hdr(hv.BasicEnvelopeValidationDefaults):
    slot: int
    block_no: int
    hash: bytes
    prev: ChainHash

    def get_header_fields(self) -> HeaderFields:
        return HeaderFields(self.slot, self.block_no, self.hash)

    def header_prev_hash(self) -> ChainHash:
        return self.prev

    def get_tip_info(self) -> bytes:
        return self.hash

    @classmethod
    def other_header_envelope_error(cls) -> type[Exception]:
        return LookupError

    @classmethod
    def block_protocol(cls) -> _Proto:
        return _Proto()

    @classmethod
    def protocol_validation_err(cls) -> type[Exception]:
        return LookupError

    def validate_view(self, block_cfg: object) -> object:
        return None


def test_validate_header_history_ticks_validates_and_appends() -> None:
    """``HeaderStateHistory.validateHeader``: tick ``current`` to the header's slot,
    ``HeaderValidation.validateHeader``, ``append`` (no trim).
    """
    cfg = TopLevelConfig(None, None, None, None, None, {})
    h0 = hv.HeaderStateHistory(
        hv.HeaderStateWithTime(hv.genesis_header_state("g"), RelativeTime(0))
    )
    first = _Hdr(4, 0, b"\x0a" * 32, GENESIS_HASH)
    h1 = hv.validate_header_history(cfg, None, first, RelativeTime(Fraction(4)), h0)
    assert h1.anchor == h0.anchor
    assert h1.current() == hv.HeaderStateWithTime(
        hv.HeaderState(hv.AnnTip(4, 0, first.hash), ("updated", ("ticked", 4, "g"))),
        RelativeTime(Fraction(4)),
    )
    bad = _Hdr(5, 7, b"\x0b" * 32, BlockHash(first.hash))
    with pytest.raises(hv.HeaderEnvelopeFailure):
        hv.validate_header_history(cfg, None, bad, RelativeTime(Fraction(5)), h1)
