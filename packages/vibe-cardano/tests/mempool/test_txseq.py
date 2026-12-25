"""TxSeq (m7.8.3): the Haskell ``Test.Consensus.Mempool`` TxSeq properties, ported.

Sources (vendored ouroboros-consensus at the 11.2.4 pin, 88ae3dbc):

* ``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Mempool/TxSeq.hs``
  (``TxSeq.hs`` below): the records, the measure monoid and every operation;
* ``ouroboros-consensus/test/consensus-test/Test/Consensus/Mempool.hs``
  (``Mempool.hs`` below): ``prop_TxSeq_lookupByTicketNo_complete`` (:947-961),
  ``prop_TxSeq_lookupByTicketNo_sound`` (:963-990),
  ``prop_TxSeq_splitAfterTxSize`` (:995-1007),
  ``prop_TxSeq_splitAfterTxSizeSpec`` (:1012-1025) and the
  ``TxSizeSplitTestSetup`` generator (:1030-1074). ``TheMeasure`` there is
  ``IgnoringOverflow ByteSize32``, which is :class:`ByteSize32` here.

The record and export checks read the Haskell source itself. The remaining
cases pin the branches of ``FT.split`` and ``FT.search`` that the ported
functions go through (``Data.FingerTree``, as transcribed in
:mod:`vibe.cardano.network.anchored_fragment`): an empty sequence, a
predicate false on the whole sequence, and the ``maxBound`` ticket that
``lookupByTicketNo`` cannot find because ``mMinTicket mempty = maxBound``.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.consensus.ledger.supports_mempool import ByteSize32
from vibe.cardano.mempool import txseq as ts
from vibe.cardano.mempool.txseq import (
    TICKET_NO_MAX_BOUND,
    TxSeq,
    TxSeqMeasure,
    TxTicket,
    from_list,
    lookup_by_ticket_no,
    measure_le,
    split_after_ticket_no,
    split_after_tx_size,
    split_after_tx_size_on,
    split_after_tx_size_spec,
    to_list,
    to_size,
    to_tuples,
    zero_ticket_no,
)

ROOT = Path(__file__).resolve().parents[4]
TXSEQ_HS = (
    ROOT
    / "vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus"
    / "Ouroboros/Consensus/Mempool/TxSeq.hs"
)

Z = ByteSize32(0)
WORD64_MAX = 2**64 - 1


def _hs() -> str:
    if not TXSEQ_HS.is_file():
        pytest.fail(f"{TXSEQ_HS.relative_to(ROOT)} missing: run `git submodule update --init`")
    return TXSEQ_HS.read_text()


def _snake(name: str) -> str:
    return re.sub(r"([a-z\d])([A-Z])", r"\1_\2", name).lower()


def _record_fields(src: str, type_name: str) -> list[str]:
    m = re.search(
        rf"^data {type_name}\b[^=]*= {type_name}\s*\n((?:\s+[{{,].*\n|\s+--.*\n)+)", src, re.M
    )
    assert m, type_name
    return re.findall(r"^\s*[{,]\s*(\w+)\s*::", m.group(1), re.M)


def _seq(sizes: list[int]) -> TxSeq[ByteSize32, int]:
    """``txSizeSplitTestSetupToTxSeq``: tx ``1``, tickets ``0..`` (Mempool.hs:1066-1073)."""
    return from_list(Z, [TxTicket(1, i, ByteSize32(s)) for i, s in enumerate(sizes)])


# ---------------------------------------------------------------------------
# The records and the module surface, read from TxSeq.hs
# ---------------------------------------------------------------------------


def test_tx_ticket_fields_follow_the_haskell_record() -> None:
    """``data TxTicket sz tx = TxTicket { txTicketTx, txTicketNo, txTicketSize }`` (TxSeq.hs:60-68)."""
    hs = _record_fields(_hs(), "TxTicket")
    assert hs == ["txTicketTx", "txTicketNo", "txTicketSize"]
    assert [f.name for f in TxTicket.__dataclass_fields__.values()] == [_snake(f) for f in hs]


def test_tx_seq_measure_fields_follow_the_haskell_record() -> None:
    """``data TxSeqMeasure sz = TxSeqMeasure { mCount, mMinTicket, mMaxTicket, mSize }`` (TxSeq.hs:105-111)."""
    hs = _record_fields(_hs(), "TxSeqMeasure")
    assert hs == ["mCount", "mMinTicket", "mMaxTicket", "mSize"]
    assert [f.name for f in TxSeqMeasure.__dataclass_fields__.values()] == [_snake(f) for f in hs]


def test_every_haskell_export_has_a_python_counterpart() -> None:
    """The export list (TxSeq.hs:16-32): functions by snake_case name; patterns as methods."""
    src = _hs()
    head = src[src.index("module Ouroboros.Consensus.Mempool.TxSeq") : src.index(") where")]
    body = re.sub(r"--[^\n]*", "", head)
    body = body[body.index("(") + 1 :]
    while (inner := re.sub(r"\([^()]*\)", "", body)) != body:  # drop ``(..)`` and pattern lists
        body = inner
    names = re.findall(r"(?:^|,)\s*([A-Za-z]\w*)", body)
    assert names == [
        "TicketNo",
        "TxSeq",
        "TxTicket",
        "fromList",
        "lookupByTicketNo",
        "splitAfterTicketNo",
        "splitAfterTxSize",
        "splitAfterTxSizeOn",
        "toList",
        "toSize",
        "toTuples",
        "zeroTicketNo",
        "splitAfterTxSizeSpec",
    ]
    for n in names:
        assert hasattr(ts, _snake(n)) or hasattr(ts, n), n
    # ``TxSeq (Empty, (:>), (:<))``: the pattern synonyms (TxSeq.hs:154-178).
    for method in ("empty", "snoc", "view_back", "view_front", "is_empty"):
        assert hasattr(TxSeq, method), method


def test_zero_ticket_no_and_the_word64_bounds() -> None:
    """``zeroTicketNo = TicketNo 0`` (TxSeq.hs:54-56); ``TicketNo`` is a bounded ``Word64`` (:50-52)."""
    assert zero_ticket_no == 0
    assert TICKET_NO_MAX_BOUND == WORD64_MAX
    with pytest.raises(ValueError):
        TxTicket("tx", -1, Z)
    with pytest.raises(ValueError):
        TxTicket("tx", WORD64_MAX + 1, Z)
    assert TxTicket("tx", WORD64_MAX, Z).tx_ticket_no == WORD64_MAX


# ---------------------------------------------------------------------------
# The measure monoid
# ---------------------------------------------------------------------------


def test_measure_mempty_inverts_the_ticket_bounds() -> None:
    """``mempty = TxSeqMeasure 0 maxBound minBound zero`` -- "note the inversion!" (TxSeq.hs:132-140)."""
    m = TxSeqMeasure.mempty(Z)
    assert (m.m_count, m.m_min_ticket, m.m_max_ticket, m.m_size) == (0, WORD64_MAX, 0, Z)
    assert TxSeq.empty(Z).measure == m


def test_measure_of_a_ticket_and_the_semigroup() -> None:
    """``measure ticket`` (TxSeq.hs:113-122) and ``vl <> vr`` (TxSeq.hs:124-130)."""
    a = TxSeqMeasure.measure(TxTicket("a", 7, ByteSize32(10)))
    assert a == TxSeqMeasure(1, 7, 7, ByteSize32(10))
    b = TxSeqMeasure.measure(TxTicket("b", 3, ByteSize32(2**32 - 4)))
    # mSize uses ``Measure.plus``: ``IgnoringOverflow ByteSize32`` wraps (SupportsMempool.hs:549-553).
    assert a.combine(b) == TxSeqMeasure(2, 3, 7, ByteSize32(6))
    mempty = TxSeqMeasure.mempty(Z)
    assert mempty.combine(a) == a == a.combine(mempty)


def test_measure_le_is_the_lattice_order() -> None:
    """``x <= y = x == min x y`` (Data.Measure, cardano-base measures/src/Data/Measure.hs:31-36)."""
    assert measure_le(ByteSize32(3), ByteSize32(3))
    assert measure_le(ByteSize32(2), ByteSize32(3))
    assert not measure_le(ByteSize32(4), ByteSize32(3))


# ---------------------------------------------------------------------------
# Sequence operations: patterns, Foldable, conversions
# ---------------------------------------------------------------------------


def test_snoc_views_and_foldable() -> None:
    """``:>`` adds at the back, ``:<``/``:>`` view either end; ``length = mCount`` (TxSeq.hs:90-93, 142-178)."""
    e = TxSeq.empty(Z)
    assert e.is_empty() and len(e) == 0 and list(e) == []
    assert e.view_front() is None and e.view_back() is None
    t0, t1, t2 = (TxTicket(f"tx{i}", i, ByteSize32(i + 1)) for i in range(3))
    s = e.snoc(t0).snoc(t1).snoc(t2)
    assert not s.is_empty() and len(s) == 3
    assert list(s) == ["tx0", "tx1", "tx2"]  # foldMap over txTicketTx
    front, rest = s.view_front()  # type: ignore[misc]
    assert front == t0 and to_list(rest) == [t1, t2]
    init, back = s.view_back()  # type: ignore[misc]
    assert back == t2 and to_list(init) == [t0, t1]
    assert rest.measure == TxSeqMeasure(2, 1, 2, ByteSize32(5))
    assert init.measure == TxSeqMeasure(2, 0, 1, ByteSize32(3))
    assert to_tuples(s) == [
        ("tx0", 0, ByteSize32(1)),
        ("tx1", 1, ByteSize32(2)),
        ("tx2", 2, ByteSize32(3)),
    ]
    assert to_size(s) == ByteSize32(6)
    assert to_size(e) == Z
    assert from_list(Z, [t0, t1, t2]).measure == s.measure  # fromList = foldl' (:>) Empty
    assert to_list(s) == [t0, t1, t2]
    assert e.snoc(t0) is not e and e.is_empty()  # persistent


# ---------------------------------------------------------------------------
# lookupByTicketNo (TxSeq.hs:180-190)
# ---------------------------------------------------------------------------


@settings(max_examples=200, deadline=None)
@given(st.lists(st.integers(min_value=-(2**63), max_value=2**63 - 1)))
def test_prop_txseq_lookup_by_ticket_no_complete(xs: list[int]) -> None:
    """``prop_TxSeq_lookupByTicketNo_complete`` (Mempool.hs:947-961): every element is found."""
    txseq = from_list(Z, [TxTicket(x, i, Z) for i, x in enumerate(xs)])
    for tx, tn, _size in to_tuples(txseq):
        assert lookup_by_ticket_no(txseq, tn) == tx


# ``Small Int`` (QuickCheck): at most the generator size, 100 by default.
_SMALL = st.integers(min_value=-100, max_value=100)


@settings(max_examples=300, deadline=None)
@given(st.lists(_SMALL), _SMALL)
def test_prop_txseq_lookup_by_ticket_no_sound(smalls: list[int], small: int) -> None:
    """``prop_TxSeq_lookupByTicketNo_sound`` (Mempool.hs:963-990): only elements are found."""
    haystack = sorted({abs(x) for x in smalls})
    needle = abs(small)
    txseq = TxSeq.empty(Z)
    for x in haystack:
        txseq = txseq.snoc(TxTicket(x, x, Z))
    hit = lookup_by_ticket_no(txseq, needle)
    if hit is not None:
        assert hit == needle
    else:
        assert needle not in haystack


def test_lookup_search_branches() -> None:
    """``FT.search``'s ``OnLeft``/``OnRight``/``Position`` cases, and the ``maxBound`` miss.

    With ``p ml mr = mMaxTicket ml >= n && mMinTicket mr > n``:
    ``p mempty t`` holds for ``n = 0`` when no ticket is 0 (``OnLeft``);
    ``p t mempty`` fails when every ticket is below ``n`` (``OnRight``), and
    always fails for ``n = maxBound`` because ``mMinTicket mempty = maxBound``
    is not ``> maxBound``, so a ticket ``maxBound`` is never found; a
    ``Position`` whose ticket is not ``n`` is ``Nothing`` (TxSeq.hs:182-190).
    """
    e = TxSeq.empty(Z)
    assert lookup_by_ticket_no(e, 0) is None
    assert lookup_by_ticket_no(e, 5) is None
    s = from_list(Z, [TxTicket("a", 2, Z), TxTicket("b", 4, Z), TxTicket("c", 9, Z)])
    assert lookup_by_ticket_no(s, 0) is None  # OnLeft
    assert lookup_by_ticket_no(s, 10) is None  # OnRight
    assert lookup_by_ticket_no(s, 3) is None  # Position at ticket 4
    assert [lookup_by_ticket_no(s, n) for n in (2, 4, 9)] == ["a", "b", "c"]
    top = from_list(Z, [TxTicket("a", 0, Z), TxTicket("z", WORD64_MAX, Z)])
    assert lookup_by_ticket_no(top, 0) == "a"
    assert lookup_by_ticket_no(top, WORD64_MAX) is None


# ---------------------------------------------------------------------------
# splitAfterTicketNo (TxSeq.hs:192-203)
# ---------------------------------------------------------------------------


@settings(max_examples=200, deadline=None)
@given(st.lists(st.integers(0, 50), unique=True).map(sorted), st.integers(0, 60))
def test_split_after_ticket_no(tickets: list[int], n: int) -> None:
    """The first part has tickets ``<= n``, the second ``> n`` (TxSeq.hs:192-195)."""
    s = from_list(Z, [TxTicket(t, t, ByteSize32(1)) for t in tickets])
    before, after = split_after_ticket_no(s, n)
    assert [t.tx_ticket_no for t in to_list(before)] == [t for t in tickets if t <= n]
    assert [t.tx_ticket_no for t in to_list(after)] == [t for t in tickets if t > n]
    assert len(before) + len(after) == len(s)
    assert to_size(before) == ByteSize32(len(before))


def test_split_after_ticket_no_branches() -> None:
    """``FT.split`` on an empty tree, and with the predicate false on the whole tree."""
    b, a = split_after_ticket_no(TxSeq.empty(Z), 3)
    assert b.is_empty() and a.is_empty()
    s = _seq([1, 2, 3])
    b, a = split_after_ticket_no(s, 2)
    assert to_list(b) == to_list(s) and a.is_empty()
    b, a = split_after_ticket_no(s, 0)
    assert [t.tx_ticket_no for t in to_list(b)] == [0]


# ---------------------------------------------------------------------------
# splitAfterTxSize (TxSeq.hs:205-229) against its specification (:231-261)
# ---------------------------------------------------------------------------

_TX_SIZE_MAX_BOUND = 10 * 1024 * 1024


@st.composite
def tx_size_split_test_setup(draw: st.DrawFn) -> tuple[list[int], int]:
    """``instance Arbitrary TxSizeSplitTestSetup`` (Mempool.hs:1036-1055)."""
    sizes = draw(st.lists(st.integers(1, _TX_SIZE_MAX_BOUND), max_size=100))
    total = sum(sizes)
    split_on = draw(
        st.one_of(
            st.just(0),
            st.integers(0, total),
            st.integers(0, total),
            st.integers(0, total),
            st.integers(0, total),
            st.integers(0, total),
            st.integers(0, total),
            st.integers(0, total),
            st.just(total),
            st.integers(total + 1, total + 1000),
        )
    )
    return sizes, split_on


@settings(max_examples=300, deadline=None)
@given(tx_size_split_test_setup())
def test_prop_txseq_split_after_tx_size(tss: tuple[list[int], int]) -> None:
    """``prop_TxSeq_splitAfterTxSize`` (Mempool.hs:995-1007): the first part fits."""
    sizes, split_on = tss
    before, _after = split_after_tx_size(_seq(sizes), ByteSize32(split_on))
    total = ByteSize32(0)
    for t in to_list(before):
        total = total.plus(t.tx_ticket_size)  # foldMap txTicketSize
    assert total <= ByteSize32(split_on)


@settings(max_examples=300, deadline=None)
@given(tx_size_split_test_setup())
def test_prop_txseq_split_after_tx_size_spec(tss: tuple[list[int], int]) -> None:
    """``prop_TxSeq_splitAfterTxSizeSpec`` (Mempool.hs:1012-1025): the split equals its spec."""
    sizes, split_on = tss
    txseq = _seq(sizes)
    impl_before, impl_after = split_after_tx_size(txseq, ByteSize32(split_on))
    spec_before, spec_after = split_after_tx_size_spec(txseq, ByteSize32(split_on))
    assert to_list(impl_before) == to_list(spec_before)
    assert to_list(impl_after) == to_list(spec_after)


def test_split_after_tx_size_examples() -> None:
    """The cumulative boundary: a prefix whose summed size is ``<=`` the bound (TxSeq.hs:205-214)."""
    s = _seq([100, 200, 300])
    cases = {0: 0, 99: 0, 100: 1, 299: 1, 300: 2, 599: 2, 600: 3, 10_000: 3}
    for bound, n in cases.items():
        before, after = split_after_tx_size(s, ByteSize32(bound))
        assert len(before) == n, bound
        assert [t.tx_ticket_no for t in to_list(after)] == list(range(n, 3))
    b, a = split_after_tx_size(TxSeq.empty(Z), Z)
    assert b.is_empty() and a.is_empty()


def test_split_after_tx_size_on_bounds_one_projection() -> None:
    """``splitAfterTxSizeOn proj`` bounds ``proj`` of the summed size only (TxSeq.hs:216-229)."""
    # A two-component measure ``(bytes, other)``: only the first is bounded.
    z2 = (ByteSize32(0), ByteSize32(0))

    class Pair(tuple):
        @classmethod
        def zero(cls) -> Pair:
            return cls(z2)

        def plus(self, o: Pair) -> Pair:
            return Pair((self[0].plus(o[0]), self[1].plus(o[1])))

        def min(self, o: Pair) -> Pair:
            return Pair((self[0].min(o[0]), self[1].min(o[1])))

        def max(self, o: Pair) -> Pair:
            return Pair((self[0].max(o[0]), self[1].max(o[1])))

    s = from_list(
        Pair.zero(),
        [TxTicket(i, i, Pair((ByteSize32(10), ByteSize32(1000)))) for i in range(4)],
    )
    before, after = split_after_tx_size_on(lambda m: m[0], s, ByteSize32(25))
    assert len(before) == 2 and len(after) == 2
    # The full measure bounds both components: (25, 25) admits none.
    before, _ = split_after_tx_size(s, Pair((ByteSize32(25), ByteSize32(25))))
    assert before.is_empty()
