"""The chain-sync client's slot time of each header: ``mkHeaderWithTime`` at the intersection's ledger.

Every header the chain-sync client adds to its candidate carries the
wall-clock time of its slot (``HeaderWithTime``), which the block-fetch
client reads as ``headerForgeUTCTime`` for every block it fetches
(``ClientInterface.hs:295-298``) and which raises there when it is missing.
The m7.7.8 stand-in :class:`~vibe.cardano.network.chainsync_client.UnvalidatedHeaderChecks`
gives none (``slot_time`` ``None``). :class:`SlotTimeHeaderChecks` keeps the
stand-in's no-validation behaviour and adds the slot time, computed as
Haskell computes it:

* ``checkTime``'s ``readLedgerState`` (ouroboros-consensus 88ae3dbc,
  ``MiniProtocol/ChainSync/Client.hs:1786-1830``): ``intersectsWithCurrentChain``,
  then ``getPastLedger mostRecentIntersection``, an ``error`` ("intersection
  not within last k blocks") when the ChainDB has no such ledger. Haskell
  does both in one STM transaction; here they are two reads, so a missing
  ledger first re-runs the intersection (:meth:`SlotTimeHeaderChecks.check_time`)
  and is the ``error`` only when our chain did not move in between;
* the slot onset of that ledger state's ``hardForkSummary``:
  ``slotToWallclock (realPointSlot p)`` in ``realHeaderInFutureCheck``'s
  ``judgeHeaderArrival`` (``Client/InFutureCheck.hs:147-153``), which is what
  ``mkHeaderWithTime`` (``HeaderValidation.hs:649-668``) computes: the slot
  time ``fst (runQueryPure (slotToWallclock slot) (hardForkSummary cfg lst))``.

The ``mk_header_with_time`` it takes is ChainSel's dictionary of the same name
(``ChainSelConfig.mk_header_with_time``, ``ExtLedgerState -> header ->
HeaderWithTime``): for the Cardano block it is ``mkHeaderWithTime lcfg
(ledgerState st)`` over the hard fork summary
(:func:`cardano_slot_time_header_checks`).

Not here (M7.7.13's, ``realHeaderInFutureCheck`` and ``checkTime`` in full):
the in-future judgement (``handleHeaderArrival``: the Chronos delay and
``FarFutureHeaderException``), the ledger view and its forecast wait
(``projectLedgerView``, ``TraceWaitingBeyondForecastHorizon``), header
validation, and the wait for the selection to move when the intersection's
ledger cannot place the slot yet (``judgeHeaderArrival`` returning
``PastHorizon`` makes Haskell's ``readLedgerState`` run
``checkPreferTheirsOverOurs`` and ``retry``). Here ``PastHorizonException``
is raised instead and ends the peer's chain-sync client; the gap is
``docs/specs/gaps/networking.md``, "the chain-sync client's slot time does
not wait past the horizon".

Implementation module (a ``__haskell_api__`` marker belongs only on the
contract paths); Haskell counterpart named above.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from vibe.cardano.network.chainsync_client import (
    KnownIntersectionState,
    NoLongerIntersects,
    StillIntersects,
    UnvalidatedHeaderChecks,
)

__all__ = ["SlotTimeHeaderChecks", "cardano_slot_time_header_checks"]


class SlotTimeHeaderChecks(UnvalidatedHeaderChecks):
    """:class:`~vibe.cardano.network.chainsync_client.UnvalidatedHeaderChecks` with each header's slot time.

    ``record_header_arrival`` keeps the header (Haskell's arrival is
    ``(headerRealPoint hdr, now)``; only the point is read here).
    ``check_time`` returns ``StillIntersects((None, slot_time), kis)``: no
    ledger view (nothing validates headers before M7.7.13), and the slot
    time of ``hdr`` at the ledger of the (updated) ``mostRecentIntersection``.
    It raises ``RuntimeError`` when the ChainDB has no ledger there and our
    chain did not move (Haskell's ``error``, C:1810-1819), and
    ``PastHorizonException`` when that ledger cannot place the slot.

    Args:
        get_past_ledger: ``getPastLedger`` of the ChainDB: the extended
            ledger state at a point of the current chain's last ``k``, or
            ``None``.
        mk_header_with_time: ``mkHeaderWithTime`` over an extended ledger
            state: ``(ext_ledger_state, header) -> HeaderWithTime``; raises
            ``PastHorizonException`` when the state cannot place the slot.
    """

    __slots__ = ("_get_past_ledger", "_mk_header_with_time")

    def __init__(
        self,
        get_past_ledger: Callable[[Any], Any],
        mk_header_with_time: Callable[[Any, Any], Any],
    ) -> None:
        self._get_past_ledger = get_past_ledger
        self._mk_header_with_time = mk_header_with_time

    def record_header_arrival(self, hdr: Any) -> Any:  # type: ignore[override]
        return hdr

    async def check_time(
        self,
        kis: KnownIntersectionState,
        arrival: Any,
        slot: int,
        intersects_with_current_chain: Callable[
            [KnownIntersectionState], NoLongerIntersects | StillIntersects[Any]
        ],
    ) -> NoLongerIntersects | StillIntersects[Any]:
        # Haskell reads ``intersectsWithCurrentChain`` and ``getPastLedger`` in one
        # ``atomically`` (``readLedgerStateHelper``, C:1800-1830), so the ledger at
        # the intersection it just found is always there. Here the two are plain
        # reads: a selection switch between them can roll the intersection back
        # out of the LedgerDB. So a missing ledger re-runs the intersection: a
        # changed chain gives what the single transaction would have seen
        # (``NoLongerIntersects``, or the new intersection's ledger); only an
        # unchanged chain (the same ``kis`` back) is Haskell's ``error``.
        r = intersects_with_current_chain(kis)
        while True:
            if isinstance(r, NoLongerIntersects):
                return r
            point = r.kis.most_recent_intersection
            ext = self._get_past_ledger(point)
            if ext is not None:
                return StillIntersects(
                    (None, self._mk_header_with_time(ext, arrival).hwt_slot_relative_time),
                    r.kis,
                )
            again = intersects_with_current_chain(r.kis)
            if isinstance(again, StillIntersects) and again.kis is r.kis:
                raise RuntimeError(f"intersection not within last k blocks: {point}")
            r = again


def cardano_slot_time_header_checks(
    get_past_ledger: Callable[[Any], Any], ledger_config: Any
) -> SlotTimeHeaderChecks:
    """:class:`SlotTimeHeaderChecks` for the Cardano block.

    ``mk_header_with_time`` is ``mkHeaderWithTime lcfg (ledgerState st)``
    (:func:`vibe.cardano.consensus.header_validation.mk_header_with_time`,
    over :func:`~vibe.cardano.consensus.hardfork.combinator.ledger.hard_fork_summary`),
    as the Cardano ChainSel config builds it
    (``consensus.hardfork.cardano.chain_sel``).

    Args:
        get_past_ledger: ``getPastLedger`` of the ChainDB.
        ledger_config: the ``HardForkLedgerConfig`` (``configLedger``).
    """
    from vibe.cardano.consensus.header_validation import mk_header_with_time

    def header_with_time(ext: Any, hdr: Any) -> Any:
        return mk_header_with_time(ledger_config, ext.ledger_state, hdr)

    return SlotTimeHeaderChecks(get_past_ledger, header_with_time)
