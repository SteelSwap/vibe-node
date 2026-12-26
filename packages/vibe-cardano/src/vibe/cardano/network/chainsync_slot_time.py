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
  ``MiniProtocol/ChainSync/Client.hs:1786-1806``): ``intersectsWithCurrentChain``,
  then ``getPastLedger mostRecentIntersection``, an ``error`` ("intersection
  not within last k blocks") when the ChainDB has no such ledger;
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
    time of :meth:`slot_time`.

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

    def slot_time(self, kis: KnownIntersectionState, hdr: Any) -> Any:
        """The slot time of ``hdr`` at the ledger of ``kis``'s ``mostRecentIntersection``.

        Raises:
            RuntimeError: the ChainDB has no ledger at the intersection
                (Haskell's ``error``, C:1797-1806).
            PastHorizonException: that ledger cannot place the slot.
        """
        point = kis.most_recent_intersection
        ext = self._get_past_ledger(point)
        if ext is None:
            raise RuntimeError(f"intersection not within last k blocks: {point}")
        return self._mk_header_with_time(ext, hdr).hwt_slot_relative_time

    async def check_time(
        self,
        kis: KnownIntersectionState,
        arrival: Any,
        slot: int,
        intersects_with_current_chain: Callable[
            [KnownIntersectionState], NoLongerIntersects | StillIntersects[Any]
        ],
    ) -> NoLongerIntersects | StillIntersects[Any]:
        r = intersects_with_current_chain(kis)
        if isinstance(r, NoLongerIntersects):
            return r
        return StillIntersects((None, self.slot_time(r.kis, arrival)), r.kis)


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
