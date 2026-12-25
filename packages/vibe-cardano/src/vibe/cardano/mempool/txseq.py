"""Ouroboros.Consensus.Mempool.TxSeq -- the mempool's sequence of ticketed transactions.

Haskell: ``Ouroboros.Consensus.Mempool.TxSeq``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Mempool/TxSeq.hs,
``TxSeq.hs`` below; ouroboros-consensus 5.5.0.0 at the 11.2.4 pin). Haskell
imports the module qualified, so its functions stay module-level functions
here (``TxSeq.lookupByTicketNo txs n`` is ``lookup_by_ticket_no(txs, n)``).

Each transaction gets a monotonically increasing :data:`TicketNo` as it
enters the mempool. The sequence is ordered by ticket, so a ticket is a
compact "reader position": TxSubmission and LocalTxMonitor ask for the txs
after the last ticket they saw (:func:`split_after_ticket_no`), and the forge
takes the longest prefix that fits a block (:func:`split_after_tx_size`).

**The structure under the sequence.** Haskell keeps the tickets in a
``StrictFingerTree (TxSeqMeasure sz)`` (TxSeq.hs:85-88). By decision (gap
entry "TxSeq is an ordered structure with cumulative measures, not a finger
tree", docs/specs/gaps/mempool.md) vibe keeps them in an immutable tuple with
the cached :class:`TxSeqMeasure` of the whole sequence. Every operation is
the finger-tree operation's definition evaluated left to right:

* ``FT.split p xs`` returns ``(empty, empty)`` for an empty tree and
  ``(xs, empty)`` when ``p (measure xs)`` is false; otherwise the left part
  ends just before the first ticket ``x`` for which ``p`` holds on the measure
  of the prefix up to and including ``x``;
* ``FT.search p t`` is ``OnLeft`` when ``p mempty (measure t)`` and
  ``p (measure t) mempty`` both hold, ``OnRight`` or ``Nowhere`` when
  ``p (measure t) mempty`` fails, and otherwise the ``Position`` of the first
  ticket ``x`` with ``p (prefix through x) (suffix after x)``.

For the predicates this module uses, these are the finger tree's results
whenever the predicate is monotone along the sequence, which holds for
tickets in ascending order (the mempool's invariant, TxSeq.hs:166) and for
sizes whose running sum does not wrap. Appends and splits cost O(n) instead
of O(1) and O(log n); the mempool holds about two blocks of transactions.

The measure ``sz`` is any ``Data.Measure`` (``zero``/``plus``/``min``/``max``,
:class:`~vibe.cardano.consensus.ledger.supports_mempool.Measure`). A generic
Python class cannot name ``Measure.zero`` of its type parameter, so the empty
sequence is built from the caller's zero (:meth:`TxSeq.empty`,
:func:`from_list`), as the mempool contract does (``MempoolMeasure``).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from vibe.cardano.mempool.api import TicketNo, zero_ticket_no

__all__ = [
    "TICKET_NO_MAX_BOUND",
    "TICKET_NO_MIN_BOUND",
    "TicketNo",
    "TxSeq",
    "TxSeqMeasure",
    "TxTicket",
    "from_list",
    "lookup_by_ticket_no",
    "measure_le",
    "split_after_ticket_no",
    "split_after_tx_size",
    "split_after_tx_size_on",
    "split_after_tx_size_spec",
    "to_list",
    "to_size",
    "to_tuples",
    "zero_ticket_no",
]

#: ``minBound :: TicketNo`` (``deriving newtype Bounded`` over ``Word64``, TxSeq.hs:50-52).
TICKET_NO_MIN_BOUND: TicketNo = 0
#: ``maxBound :: TicketNo``.
TICKET_NO_MAX_BOUND: TicketNo = 2**64 - 1


def measure_le(x: Any, y: Any) -> bool:
    """``Data.Measure.(<=)``: ``x <= y = x == min x y``, true iff every component of ``x`` is ``<=``.

    Haskell: cardano-base ``measures/src/Data/Measure.hs:31-36``.
    """
    return bool(x == x.min(y))


# ---------------------------------------------------------------------------
# Tickets and the measure
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TxTicket[Sz, Tx]:
    """A transaction with its ticket number and its size.

    Haskell: ``data TxTicket sz tx = TxTicket { txTicketTx, txTicketNo, txTicketSize }``
    (TxSeq.hs:58-68).
    """

    tx_ticket_tx: Tx
    """``txTicketTx``: the transaction."""

    tx_ticket_no: TicketNo
    """``txTicketNo``: the ticket number (``Word64``)."""

    tx_ticket_size: Sz
    """``txTicketSize``: the measure of the transaction."""

    def __post_init__(self) -> None:
        if not TICKET_NO_MIN_BOUND <= self.tx_ticket_no <= TICKET_NO_MAX_BOUND:
            raise ValueError(f"TicketNo out of Word64 range: {self.tx_ticket_no}")


@dataclass(frozen=True, slots=True)
class TxSeqMeasure[Sz]:
    """The measure of a subsequence: count, ticket range and summed size.

    Haskell: ``data TxSeqMeasure sz = TxSeqMeasure { mCount, mMinTicket, mMaxTicket, mSize }``
    (TxSeq.hs:95-111), with its ``Measured``, ``Semigroup`` and ``Monoid``
    instances (TxSeq.hs:113-140).
    """

    m_count: int
    m_min_ticket: TicketNo
    m_max_ticket: TicketNo
    m_size: Sz

    @classmethod
    def mempty(cls, zero: Sz) -> TxSeqMeasure[Sz]:
        """``mempty = TxSeqMeasure 0 maxBound minBound Measure.zero``: note the inversion (TxSeq.hs:132-140)."""
        return cls(0, TICKET_NO_MAX_BOUND, TICKET_NO_MIN_BOUND, zero)

    @classmethod
    def measure(cls, ticket: TxTicket[Sz, Any]) -> TxSeqMeasure[Sz]:
        """``measure ticket = TxSeqMeasure 1 txTicketNo txTicketNo txTicketSize`` (TxSeq.hs:113-122)."""
        n = ticket.tx_ticket_no
        return cls(1, n, n, ticket.tx_ticket_size)

    def combine(self, other: TxSeqMeasure[Sz]) -> TxSeqMeasure[Sz]:
        """``vl <> vr``: counts add, ticket ``min``/``max``, sizes ``Measure.plus`` (TxSeq.hs:124-130)."""
        lo, hi = self.m_min_ticket, self.m_max_ticket
        olo, ohi = other.m_min_ticket, other.m_max_ticket
        return TxSeqMeasure(
            self.m_count + other.m_count,
            lo if lo <= olo else olo,
            hi if hi >= ohi else ohi,
            self.m_size.plus(other.m_size),  # type: ignore[attr-defined]
        )


def _fold_measure(zero: Any, tickets: Iterable[TxTicket[Any, Any]]) -> TxSeqMeasure[Any]:
    m = TxSeqMeasure.mempty(zero)
    for t in tickets:
        m = m.combine(TxSeqMeasure.measure(t))
    return m


# ---------------------------------------------------------------------------
# The sequence
# ---------------------------------------------------------------------------


class TxSeq[Sz, Tx]:
    """An immutable sequence of :class:`TxTicket`, oldest first, with its cached measure.

    Haskell: ``newtype TxSeq sz tx = TxSeq (StrictFingerTree (TxSeqMeasure sz) (TxTicket sz tx))``
    (TxSeq.hs:70-88). The pattern synonyms ``Empty``, ``:>`` and ``:<``
    (TxSeq.hs:142-178) are :meth:`empty`/:meth:`is_empty`, :meth:`snoc` and
    :meth:`view_back`, and :meth:`view_front`. ``Foldable`` (TxSeq.hs:90-93)
    folds over the transactions: ``len`` is ``mCount`` and iteration yields
    each ``txTicketTx``.
    """

    __slots__ = ("_measure", "_tickets", "_zero")

    def __init__(
        self,
        zero: Sz,
        tickets: tuple[TxTicket[Sz, Tx], ...] = (),
        measure: TxSeqMeasure[Sz] | None = None,
    ) -> None:
        self._zero = zero
        self._tickets = tickets
        self._measure = _fold_measure(zero, tickets) if measure is None else measure

    @classmethod
    def empty(cls, zero: Sz) -> TxSeq[Sz, Tx]:
        """``Empty = TxSeq FingerTree.empty`` (TxSeq.hs:154-158); ``zero`` is ``Measure.zero`` of ``sz``."""
        return cls(zero)

    @property
    def zero(self) -> Sz:
        """The ``Measure.zero`` of ``sz`` this sequence was built with."""
        return self._zero

    @property
    def measure(self) -> TxSeqMeasure[Sz]:
        """``FingerTree.measure`` of the whole sequence (O(1), cached)."""
        return self._measure

    def is_empty(self) -> bool:
        """Matches the ``Empty`` pattern (``viewFront -> Nothing``, TxSeq.hs:155-156)."""
        return not self._tickets

    def snoc(self, ticket: TxTicket[Sz, Tx]) -> TxSeq[Sz, Tx]:
        """``txs :> tx``: add ``ticket`` at the back (TxSeq.hs:160-166).

        Like Haskell, the ticket order is not checked (the ``TODO`` at
        TxSeq.hs:166): the mempool only appends increasing tickets.
        """
        return TxSeq(
            self._zero,
            (*self._tickets, ticket),
            self._measure.combine(TxSeqMeasure.measure(ticket)),
        )

    def view_back(self) -> tuple[TxSeq[Sz, Tx], TxTicket[Sz, Tx]] | None:
        """``viewBack``, the ``txs :> tx`` view: the newest ticket and the rest (TxSeq.hs:142-146)."""
        if not self._tickets:
            return None
        return TxSeq(self._zero, self._tickets[:-1]), self._tickets[-1]

    def view_front(self) -> tuple[TxTicket[Sz, Tx], TxSeq[Sz, Tx]] | None:
        """``viewFront``, the ``tx :< txs`` view: the oldest ticket and the rest (TxSeq.hs:148-152)."""
        if not self._tickets:
            return None
        return self._tickets[0], TxSeq(self._zero, self._tickets[1:])

    def __len__(self) -> int:
        """``length (TxSeq txs) = mCount (FingerTree.measure txs)`` (TxSeq.hs:93)."""
        return self._measure.m_count

    def __iter__(self) -> Iterator[Tx]:
        """``foldMap f (TxSeq txs) = foldMap (f . txTicketTx) txs`` (TxSeq.hs:91)."""
        return (t.tx_ticket_tx for t in self._tickets)

    def __repr__(self) -> str:
        return f"TxSeq({list(self._tickets)!r})"

    def _split(
        self, pred: Callable[[TxSeqMeasure[Sz]], bool]
    ) -> tuple[TxSeq[Sz, Tx], TxSeq[Sz, Tx]]:
        """``FT.split pred`` (module docstring)."""
        tickets = self._tickets
        empty: TxSeq[Sz, Tx] = TxSeq(self._zero)
        if not tickets:
            return empty, empty
        if not pred(self._measure):
            return self, empty
        prefix = TxSeqMeasure.mempty(self._zero)
        for i, t in enumerate(tickets):
            acc = prefix.combine(TxSeqMeasure.measure(t))
            if pred(acc):
                return TxSeq(self._zero, tickets[:i], prefix), TxSeq(self._zero, tickets[i:])
            prefix = acc
        # The prefix through the last ticket is ``measure xs``, where ``pred`` holds.
        raise AssertionError("FT.split: p (measure xs) holds, so a split point exists")


# ---------------------------------------------------------------------------
# Conversions
# ---------------------------------------------------------------------------


def from_list[Sz, Tx](zero: Sz, tickets: Iterable[TxTicket[Sz, Tx]]) -> TxSeq[Sz, Tx]:
    """``fromList = foldl' (:>) Empty`` (TxSeq.hs:263-265); ``zero`` is ``Measure.zero`` of ``sz``."""
    return TxSeq(zero, tuple(tickets))


def to_list[Sz, Tx](txs: TxSeq[Sz, Tx]) -> list[TxTicket[Sz, Tx]]:
    """``toList``: the tickets, oldest first (TxSeq.hs:267-269)."""
    return list(txs._tickets)


def to_tuples[Sz, Tx](txs: TxSeq[Sz, Tx]) -> list[tuple[Tx, TicketNo, Sz]]:
    """``toTuples``: ``(txTicketTx, txTicketNo, txTicketSize)`` per ticket (TxSeq.hs:271-282)."""
    return [(t.tx_ticket_tx, t.tx_ticket_no, t.tx_ticket_size) for t in txs._tickets]


def to_size[Sz, Tx](txs: TxSeq[Sz, Tx]) -> Sz:
    """``toSize``: the ``mSize`` of the whole sequence, O(1) (TxSeq.hs:284-288)."""
    return txs.measure.m_size


# ---------------------------------------------------------------------------
# Lookup and splits
# ---------------------------------------------------------------------------


def lookup_by_ticket_no[Sz, Tx](txs: TxSeq[Sz, Tx], n: TicketNo) -> Tx | None:
    """``lookupByTicketNo``: the tx with ticket ``n``, if present (TxSeq.hs:180-190).

    ``FT.search (\\ml mr -> mMaxTicket ml >= n && mMinTicket mr > n)``, then
    the ``Position``'s ticket must equal ``n``. Every other search result is
    ``Nothing``; in particular ticket ``maxBound`` is never found, because the
    empty suffix has ``mMinTicket = maxBound`` (module docstring).
    """
    if not TICKET_NO_MIN_BOUND <= n <= TICKET_NO_MAX_BOUND:
        raise ValueError(f"TicketNo out of Word64 range: {n}")
    m = txs.measure
    # p mempty (measure t) and p (measure t) mempty.
    p_left = TICKET_NO_MIN_BOUND >= n and m.m_min_ticket > n
    p_right = m.m_max_ticket >= n and TICKET_NO_MAX_BOUND > n
    if p_left or not p_right:  # OnLeft, OnRight or Nowhere
        return None
    tickets = txs._tickets
    # suffix_min[j]: mMinTicket of the suffix after ticket j.
    suffix_min = [TICKET_NO_MAX_BOUND] * len(tickets)
    running = TICKET_NO_MAX_BOUND
    for j in range(len(tickets) - 1, -1, -1):
        suffix_min[j] = running
        no = tickets[j].tx_ticket_no
        if no < running:
            running = no
    left_max = TICKET_NO_MIN_BOUND
    for j, t in enumerate(tickets):
        no = t.tx_ticket_no
        if no > left_max:
            left_max = no
        if left_max >= n and suffix_min[j] > n:  # Position l t r
            return t.tx_ticket_tx if no == n else None
    raise AssertionError("FT.search: p (measure t) mempty holds, so a position exists")


def split_after_ticket_no[Sz, Tx](
    txs: TxSeq[Sz, Tx], n: TicketNo
) -> tuple[TxSeq[Sz, Tx], TxSeq[Sz, Tx]]:
    """``splitAfterTicketNo``: tickets ``<= n``, then tickets ``> n`` (TxSeq.hs:192-203).

    ``FT.split (\\m -> mMaxTicket m > n)``.
    """
    return txs._split(lambda m: m.m_max_ticket > n)


def split_after_tx_size[Sz, Tx](txs: TxSeq[Sz, Tx], n: Sz) -> tuple[TxSeq[Sz, Tx], TxSeq[Sz, Tx]]:
    """``splitAfterTxSize = splitAfterTxSizeOn id``: the longest prefix whose summed size is ``<= n``.

    ``<=`` is the lattice order (:func:`measure_le`): every component must
    fit. Haskell: TxSeq.hs:205-214.
    """
    return split_after_tx_size_on(lambda sz: sz, txs, n)


def split_after_tx_size_on[Sz, Sz2, Tx](
    proj: Callable[[Sz], Sz2], txs: TxSeq[Sz, Tx], n: Sz2
) -> tuple[TxSeq[Sz, Tx], TxSeq[Sz, Tx]]:
    """``splitAfterTxSizeOn proj``: like :func:`split_after_tx_size`, bounding only ``proj`` of the size.

    ``FT.split (\\m -> not $ proj (mSize m) Measure.<= n)``. ``proj`` must
    distribute over ``Measure.plus`` (a record-field projection does), or the
    predicate is not monotone. Haskell: TxSeq.hs:216-229.
    """
    return txs._split(lambda m: not measure_le(proj(m.m_size), n))


def split_after_tx_size_spec[Sz, Tx](
    txs: TxSeq[Sz, Tx], n: Sz
) -> tuple[TxSeq[Sz, Tx], TxSeq[Sz, Tx]]:
    """``splitAfterTxSizeSpec``: the O(n) specification of :func:`split_after_tx_size` (TxSeq.hs:231-261).

    Walk the tickets accumulating ``Measure.plus``; stop at the first ticket
    whose running sum is not ``Measure.<= n``.
    """
    zero = txs.zero
    acc_size = zero
    tickets = txs._tickets
    for i, t in enumerate(tickets):
        acc = acc_size.plus(t.tx_ticket_size)  # type: ignore[attr-defined]
        if not measure_le(acc, n):
            return from_list(zero, tickets[:i]), from_list(zero, tickets[i:])
        acc_size = acc
    return from_list(zero, tickets), from_list(zero, ())
