r"""The chain-sync client's header checks: ``checkKnownInvalid``, ``checkTime``, ``validateHeader``.

The ChainSync client (:mod:`vibe.cardano.network.chainsync_client`) runs
these on every header a peer rolls forward, in ``rollForward``'s order
(ouroboros-consensus 88ae3dbc,
``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Client.hs``,
C below, C:1483-1527):

1. ``recordHeaderArrival`` of the in-future check, as the header arrives
   (C:1495; ``realHeaderInFutureCheck``, ``Client/InFutureCheck.hs:134-176``):
   ``(headerRealPoint hdr, now)``.
2. ``checkKnownInvalid`` (C:1652-1691): under ``DiffusionPipeliningOn`` (the
   node's) the header's *parent* must not be in the ChainDB's invalid set
   (the header itself is forgiven, it may be tentative); under
   ``DiffusionPipeliningOff`` the header's own hash. A hit is
   :class:`~vibe.cardano.network.chainsync_client.InvalidBlock`.
3. ``checkTime`` (C:1712-1888):

   * ``checkArrivalTime`` (C:1765-1786): ``readLedgerState`` of the ledger at
     the intersection with ``judgeHeaderArrival`` (the slot onset from the
     ledger's ``hardForkSummary``). ``PastHorizon`` there is a wait (below).
     Then ``handleHeaderArrival``: a header whose onset is more than the
     clock skew (2 s, ``defaultClockSkew``, InFutureCheck.hs:206-207) after
     its arrival is
     :class:`~vibe.cardano.network.chainsync_client.InFutureHeaderExceedsClockSkew`
     (``FarFutureHeaderException``); a header within the skew is held until
     its onset (the simple part of Ouroboros Chronos), then accepted. The
     onset is the header's slot time.
   * ``projectLedgerView`` (C:1867-1884): ``forecastFor
     (ledgerViewForecastAt (configLedger cfg) lst) slot`` over the *same*
     ledger state. ``OutsideForecastRange`` traces
     ``TraceWaitingBeyondForecastHorizon``, waits in ``readLedgerState`` with
     the projection, then traces ``TraceAccessingForecastHorizon``.
   * ``readLedgerState`` (C:1788-1825): ``intersectsWithCurrentChain`` and
     ``getPastLedger mostRecentIntersection``; when the projection is
     ``Nothing`` it runs ``checkPreferTheirsOverOurs`` (C:1840-1862: a
     candidate our selection beats is
     :class:`~vibe.cardano.network.chainsync_client.CandidateTooSparse`) and
     ``retry`` s until our selection moves. ``NoLongerIntersects`` ends the
     check early.

4. ``validateHeader`` of ``checkValid`` (C:1900-1933):
   ``HeaderStateHistory.validateHeader cfg ledgerView hdr slotTime history``
   (``HeaderStateHistory.hs:227-247``: the envelope's ``UnexpectedBlockNo``,
   ``UnexpectedSlotNo``, ``UnexpectedPrevHash``, then the protocol's
   ``updateChainDepState``); the client wraps a failure in
   ``HeaderError point err ourTip theirTip``.

One documented deviation (``docs/specs/gaps/networking.md``,
"readLedgerState reads the intersection and the past ledger in two steps"):
Haskell's ``readLedgerStateHelper`` reads ``intersectsWithCurrentChain`` and
``getPastLedger`` in one STM transaction, so the ledger at the intersection
it just found is always there. Here the first read is two lock-free reads.
A selection change publishes the LedgerDB before it writes ``cdbChain``, so
between them a reader can see the old chain with the new ledger: a missing
ledger proves nothing. The checks then re-run both reads under the ChainDB's
``cdbChain`` lock (``chain_lock``), which ``switchTo`` holds across both
writes, so that re-read is one selection, as Haskell's transaction is: it
gives ``NoLongerIntersects`` or the intersection's ledger, and only a ledger
missing there is Haskell's ``error`` ("intersection not within last k
blocks", C:1810-1819).

The waits are ``await`` s (a ``vibe.core.stm`` ``retry`` on
``getCurrentChain`` run in a helper thread, :func:`wait_for_our_chain_to_move`;
``asyncio.sleep`` for the Chronos delay), so the client's task can be
cancelled in them: :func:`~vibe.cardano.network.chainsync_client.bracket_chain_sync_client`
delivers ``cschGDDKill`` and the invalid-block watcher's ``link`` that way,
where Haskell's ``throwTo`` interrupts a blocked ``retry``.

:func:`cardano_chain_sync_header_checks` builds the checks the node runs
for the Cardano block, as ``mkHandlers`` builds the client's ``ConfigEnv``
from the ``NodeKernelArgs`` (``chainSyncFutureCheck =
realHeaderInFutureCheck llrnMaxClockSkew systemTime``, ``Node.hs:591``,
``llrnMaxClockSkew = defaultClockSkew``, ``Node.hs:1143-1144``;
``Network/NodeToNode.hs:308-320``).

Implementation module (a ``__haskell_api__`` marker belongs only on the
contract paths); Haskell counterpart named above.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from typing import Any, Final

from vibe.cardano.network.block import GenesisHash, block_hash, block_point
from vibe.cardano.network.chainsync_client import (
    CandidateTooSparse,
    InFutureHeaderExceedsClockSkew,
    InvalidBlock,
    KnownIntersectionState,
    NoLongerIntersects,
    StillIntersects,
    TraceAccessingForecastHorizon,
    TraceWaitingBeyondForecastHorizon,
    our_tip_from_chain,
)

__all__ = [
    "ChainSyncHeaderChecks",
    "cardano_chain_sync_header_checks",
    "wait_for_our_chain_to_move",
]


class _Nothing:
    """``Nothing`` of ``readLedgerState``'s projection (``LedgerState -> Maybe a``).

    Not ``None``: ``None`` is a ledger view (the TestBlock's, ``()``).
    """

    __slots__ = ()

    def __repr__(self) -> str:
        return "Nothing"


_NOTHING: Final = _Nothing()

type _Intersects = Callable[[KnownIntersectionState], NoLongerIntersects | StillIntersects[Any]]


def _header_prev_hash(hdr: Any) -> Any:
    """``headerPrevHash`` (``GetPrevHash``): the header's ``header_prev_hash()``."""
    return hdr.header_prev_hash()


class ChainSyncHeaderChecks:
    """The :class:`~vibe.cardano.network.chainsync_client.HeaderChecks` of the node.

    Args:
        in_future_check: ``someHeaderInFutureCheck``: a
            :class:`~vibe.cardano.consensus.in_future_check.HeaderInFutureCheck`
            (the node's is ``realHeaderInFutureCheck defaultClockSkew systemTime``).
        ledger_config: ``configLedger cfg``.
        ledger_view_forecast_at: ``ledgerViewForecastAt`` of the block's
            ``LedgerSupportsProtocol``: ``(ledger_config, ledger_state) ->
            Forecast``, whose ``forecast_for`` raises ``OutsideForecastRange``.
        validate_header: ``HeaderStateHistory.validateHeader cfg``:
            ``(ledger_view, hdr, slot_time, history) -> history``; raises
            ``vibe.cardano.consensus.header_validation.HeaderError``.
        get_past_ledger: ``getPastLedger`` of the ``ChainDbView``: the
            extended ledger state at a point of our chain's last ``k``, or
            ``None``.
        get_is_invalid_block: ``getIsInvalidBlock`` of the ``ChainDbView``:
            a ``WithFingerprint`` of ``hash -> reason | None``.
        prefer_theirs: ``shouldSwitch (preferAnchoredCandidate (configBlock
            cfg) emptyPerasWeightSnapshot ourFrag theirFrag)`` of
            ``checkPreferTheirsOverOurs`` (C:1840-1862), over (our fragment,
            their fragment).
        wait_our_chain_moved: the ``retry`` of ``readLedgerState``: returns
            once our selection's head is no longer the given point
            (:func:`wait_for_our_chain_to_move`).
        pipelining: ``getDiffusionPipeliningSupport``
            (``DiffusionPipeliningSupport``; the node's is ``On``).
        header_prev_hash: ``headerPrevHash``; by default the header's
            ``header_prev_hash()``.
        chain_lock: returns the lock under which ``getCurrentChain`` and
            ``getPastLedger`` read one selection (the node's ChainDB
            ``cdbChain`` lock, :meth:`~vibe.cardano.storage.chain_db.impl.ChainDbRecord.chain_lock`);
            ``readLedgerState`` re-reads both under it when the lock-free
            read finds no ledger. By default no lock (a fake whose reads are
            already one snapshot).
    """

    __slots__ = (
        "_chain_lock",
        "_get_is_invalid_block",
        "_get_past_ledger",
        "_header_prev_hash",
        "_in_future_check",
        "_ledger_config",
        "_ledger_view_forecast_at",
        "_pipelining",
        "_prefer_theirs",
        "_validate_header",
        "_wait_our_chain_moved",
    )

    def __init__(
        self,
        *,
        in_future_check: Any,
        ledger_config: Any,
        ledger_view_forecast_at: Callable[[Any, Any], Any],
        validate_header: Callable[[Any, Any, Any, Any], Any],
        get_past_ledger: Callable[[Any], Any],
        get_is_invalid_block: Callable[[], Any],
        prefer_theirs: Callable[[Any, Any], bool],
        wait_our_chain_moved: Callable[[Any], Awaitable[None]],
        pipelining: Any,
        header_prev_hash: Callable[[Any], Any] = _header_prev_hash,
        chain_lock: Callable[[], contextlib.AbstractContextManager[Any]] = contextlib.nullcontext,
    ) -> None:
        self._chain_lock = chain_lock
        self._in_future_check = in_future_check
        self._ledger_config = ledger_config
        self._ledger_view_forecast_at = ledger_view_forecast_at
        self._validate_header = validate_header
        self._get_past_ledger = get_past_ledger
        self._get_is_invalid_block = get_is_invalid_block
        self._prefer_theirs = prefer_theirs
        self._wait_our_chain_moved = wait_our_chain_moved
        self._pipelining = pipelining
        self._header_prev_hash = header_prev_hash

    # -- recordHeaderArrival ------------------------------------------------------

    async def record_header_arrival(self, hdr: Any) -> Any:
        """``recordHeaderArrival hdr`` of the in-future check (C:1495)."""
        return await self._in_future_check.record_header_arrival(hdr)

    # -- checkKnownInvalid ----------------------------------------------------------

    def check_known_invalid(self, hdr: Any) -> None:
        """Disconnect if the header's parent (pipelining on) or the header itself is known invalid.

        ``scrutinee`` is ``headerPrevHash hdr`` under ``DiffusionPipeliningOn``
        (a ``GenesisHash`` parent checks nothing) and ``BlockHash (headerHash
        hdr)`` under ``DiffusionPipeliningOff``; a reason in
        ``getIsInvalidBlock`` for it raises ``InvalidBlock (headerPoint hdr)
        hash reason``.

        Haskell: ``checkKnownInvalid`` (C:1652-1691).
        """
        from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import (
            DiffusionPipeliningSupport,
        )

        if self._pipelining is DiffusionPipeliningSupport.DIFFUSION_PIPELINING_OFF:
            scrutinee_hash = block_hash(hdr)
        else:
            prev = self._header_prev_hash(hdr)
            if isinstance(prev, GenesisHash):
                return
            scrutinee_hash = prev.hash
        is_invalid_block = self._get_is_invalid_block().forget_fingerprint
        reason = is_invalid_block(scrutinee_hash)
        if reason is not None:
            raise InvalidBlock(block_point(hdr), scrutinee_hash, reason)

    # -- checkTime ------------------------------------------------------------------

    async def check_time(
        self,
        kis: KnownIntersectionState,
        arrival: Any,
        slot: int,
        intersects_with_current_chain: _Intersects,
        tracer: Callable[[object], None],
    ) -> NoLongerIntersects | StillIntersects[Any]:
        """The header's arrival against its slot onset, then its ledger view.

        Returns ``NoLongerIntersects`` (our selection moved off the
        candidate while checking), or ``StillIntersects((ledger_view,
        slot_time), kis')``.

        Haskell: ``checkTime`` (C:1712-1738).
        """
        r = await self._check_arrival_time(kis, arrival, intersects_with_current_chain)
        if isinstance(r, NoLongerIntersects):
            return r
        lst, slot_time = r.value
        kis2 = r.kis
        ledger_view = self._project_ledger_view(slot, lst)
        if ledger_view is not _NOTHING:
            return StillIntersects((ledger_view, slot_time), kis2)
        tracer(TraceWaitingBeyondForecastHorizon(slot))
        r3 = await self._read_ledger_state(
            kis2, lambda st: self._project_ledger_view(slot, st), intersects_with_current_chain
        )
        if isinstance(r3, NoLongerIntersects):
            return r3
        tracer(TraceAccessingForecastHorizon(slot))
        return StillIntersects((r3.value, slot_time), r3.kis)

    async def _check_arrival_time(
        self, kis: KnownIntersectionState, arrival: Any, intersects: _Intersects
    ) -> NoLongerIntersects | StillIntersects[Any]:
        """``judgeHeaderArrival`` at the intersection's ledger, then ``handleHeaderArrival``.

        Returns ``StillIntersects((ledger_state, slot_time), kis')``.

        Haskell: ``checkArrivalTime`` (C:1765-1786).
        """
        from vibe.cardano.consensus.hardfork.history.qry import PastHorizonException
        from vibe.cardano.consensus.in_future_check import HeaderArrivalException

        ifc = self._in_future_check
        lcfg = self._ledger_config

        def judge(lst: Any) -> Any:
            try:
                judgment = ifc.judge_header_arrival(lcfg, lst, arrival)
            except PastHorizonException:
                return _NOTHING
            return (lst, judgment)

        r = await self._read_ledger_state(kis, judge, intersects)
        if isinstance(r, NoLongerIntersects):
            return r
        lst, judgment = r.value
        # For example, throw an exception if the header is from the far future.
        try:
            slot_time = await ifc.handle_header_arrival(judgment)
        except HeaderArrivalException as exn:
            raise InFutureHeaderExceedsClockSkew(exn) from exn
        return StillIntersects((lst, slot_time), r.kis)

    async def _read_ledger_state(
        self, kis: KnownIntersectionState, prj: Callable[[Any], Any], intersects: _Intersects
    ) -> NoLongerIntersects | StillIntersects[Any]:
        """Block until the projection of the ledger at the intersection is ``Just``.

        Exits early (``NoLongerIntersects``) if the intersection no longer
        exists. ``prj`` takes the ledger state (``ledgerState`` of the
        ``getPastLedger`` result) and returns :data:`_NOTHING` for ``Nothing``.

        Haskell: ``readLedgerState`` and ``readLedgerStateHelper``
        (C:1788-1825); the two reads are the deviation in the module docstring.
        """
        r = intersects(kis)
        while True:
            if isinstance(r, NoLongerIntersects):
                return r
            kis2 = r.kis
            ext = self._get_past_ledger(kis2.most_recent_intersection)
            if ext is None:
                # The lock-free reads may straddle a selection change (the LedgerDB
                # is published before ``cdbChain``): read both again as one selection.
                with self._chain_lock():
                    r = intersects(kis)
                    if isinstance(r, NoLongerIntersects):
                        return r
                    kis2 = r.kis
                    ext = self._get_past_ledger(kis2.most_recent_intersection)
                if ext is None:
                    raise RuntimeError(
                        f"intersection not within last k blocks: {kis2.most_recent_intersection}"
                    )
            a = prj(ext.ledger_state)
            if a is _NOTHING:
                self._check_prefer_theirs_over_ours(kis2)
                # ``retry``: wait for our selection to change, then run it all again.
                await self._wait_our_chain_moved(kis2.our_frag.head_point())
                r = intersects(kis)
                continue
            return StillIntersects(a, kis2)

    def _check_prefer_theirs_over_ours(self, kis: KnownIntersectionState) -> None:
        """``CandidateTooSparse`` unless their fragment is preferable to ours.

        Haskell: ``checkPreferTheirsOverOurs`` (C:1840-1862).
        """
        if self._prefer_theirs(kis.our_frag, kis.their_frag):
            return
        raise CandidateTooSparse(
            kis.most_recent_intersection,
            our_tip_from_chain(kis.our_frag),
            # ``theirTipFromChain`` is ``ourTipFromChain`` under the other newtype.
            our_tip_from_chain(kis.their_frag),
        )

    def _project_ledger_view(self, slot: int, lst: Any) -> Any:
        """``forecastFor (ledgerViewForecastAt (configLedger cfg) lst) slot``, or ``Nothing``.

        ``Nothing`` (:data:`_NOTHING`) when the slot is ``OutsideForecastRange``
        of the ledger state: the header is too far ahead of the intersection.

        Haskell: ``projectLedgerView`` (C:1867-1884).
        """
        from vibe.cardano.consensus.forecast import OutsideForecastRange

        forecast = self._ledger_view_forecast_at(self._ledger_config, lst)
        try:
            return forecast.forecast_for(slot)
        except OutsideForecastRange:
            return _NOTHING

    # -- checkValid's validateHeader -------------------------------------------------

    def validate_header(self, ledger_view: Any, hdr: Any, slot_time: Any, history: Any) -> Any:
        """``validateHeader cfg ledgerView hdr hdrSlotTime theirHeaderStateHistory`` (C:1926-1928).

        ``Ouroboros.Consensus.HeaderStateHistory.validateHeader``
        (HeaderStateHistory.hs:227-247); the client wraps its
        ``HeaderError`` (C:1929-1932).
        """
        return self._validate_header(ledger_view, hdr, slot_time, history)


def wait_for_our_chain_to_move(
    get_current_chain: Callable[[Any], Any],
    get_tip_point: Callable[[Any], Any] | None = None,
) -> Callable[[Any], Awaitable[None]]:
    """The ``retry`` of ``readLedgerState``: wait until ``getCurrentChain``'s head moves.

    A ``vibe.core.stm`` transaction reads ``get_current_chain(tx)`` (the
    ChainDB's ``cdbChain``) and retries while its head is the point the
    client saw; it wakes when another thread commits a new chain. It runs in
    a helper thread (``asyncio.to_thread``), so the client's task stays
    cancellable while it waits; a cancel writes a stop ``TVar`` that ends
    the transaction, so the helper never outlives the wait.

    ``get_tip_point`` (the ChainDB's ``getTipPoint``, Query.hs:230-235, taking
    a transaction) reads the same head without building the ``k``-header
    fragment. The ``vibe.core.stm`` retry wakes on every commit in the node,
    not only on ``cdbChain``'s, so the node passes it; ``None`` reads
    ``get_current_chain(tx).head_point()``.

    Haskell: the ``retry`` in ``readLedgerStateHelper`` (C:1820-1823).
    """
    from vibe.core.stm import BLOCKING, RetryTransaction, TVar, atomically

    async def wait(head: Any) -> None:
        stop = TVar(False)

        def moved(tx: Any) -> None:
            if tx.read(stop):
                return
            tip = (
                get_current_chain(tx).head_point() if get_tip_point is None else get_tip_point(tx)
            )
            if tip == head:
                raise RetryTransaction

        try:
            await asyncio.to_thread(atomically, moved, BLOCKING)
        finally:
            atomically(lambda tx: tx.write(stop, True))

    return wait


def cardano_chain_sync_header_checks(
    top_level_config: Any,
    system_time: Any,
    *,
    get_past_ledger: Callable[[Any], Any],
    get_is_invalid_block: Callable[[], Any],
    get_current_chain: Callable[[Any], Any],
    prefer_theirs: Callable[[Any, Any], bool],
    clock_skew: Any = None,
    pipelining: Any = None,
    get_tip_point: Callable[[Any], Any] | None = None,
    chain_lock: Callable[[], contextlib.AbstractContextManager[Any]] = contextlib.nullcontext,
) -> ChainSyncHeaderChecks:
    """The node's :class:`ChainSyncHeaderChecks` for the Cardano block.

    * the in-future check is ``realHeaderInFutureCheck llrnMaxClockSkew
      systemTime`` with ``llrnMaxClockSkew = defaultClockSkew`` (2 s)
      (``Node.hs:591``, ``Node.hs:1143-1144``;
      :func:`~vibe.cardano.consensus.in_future_check.real_header_in_future_check`):
      the slot onset from the hard fork ledger's ``hardForkSummary``;
      ``clock_skew`` ``None`` is ``defaultClockSkew``;
    * ``ledgerViewForecastAt`` is the hard fork block's
      (:func:`vibe.cardano.consensus.hardfork.combinator.ledger.ledger_view_forecast_at`);
    * ``validateHeader cfg`` is
      :func:`vibe.cardano.consensus.header_validation.validate_header_history`
      over the ``TopLevelConfig``: the hard fork header's envelope and
      protocol checks, as the ChainDB runs them (``applyHelper``);
    * ``getPastLedger`` and ``getIsInvalidBlock`` are the ChainDB's
      (``defaultChainDbView``, C:235-243), ``get_current_chain`` its
      ``getCurrentChain`` taking a ``vibe.core.stm`` transaction, and
      ``get_tip_point`` its ``getTipPoint`` for the wait's cheap re-read
      (:func:`wait_for_our_chain_to_move`), and ``chain_lock`` its ``cdbChain``
      lock, under which ``readLedgerState``'s re-read sees one selection;
    * ``pipelining`` ``None`` is ``DiffusionPipeliningOn``, the 11.2.4 node's.

    Haskell: the ``ConfigEnv`` of ``hChainSyncClient`` in ``mkHandlers``
    (``ouroboros-consensus-diffusion/.../Network/NodeToNode.hs:308-320``).
    """
    from vibe.cardano.consensus.hardfork.combinator.ledger import ledger_view_forecast_at
    from vibe.cardano.consensus.header_validation import validate_header_history
    from vibe.cardano.consensus.in_future_check import (
        DEFAULT_CLOCK_SKEW,
        real_header_in_future_check,
    )
    from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import (
        DiffusionPipeliningSupport,
    )

    tlc = top_level_config

    def validate(ledger_view: Any, hdr: Any, slot_time: Any, history: Any) -> Any:
        return validate_header_history(tlc, ledger_view, hdr, slot_time, history)

    return ChainSyncHeaderChecks(
        in_future_check=real_header_in_future_check(
            DEFAULT_CLOCK_SKEW if clock_skew is None else clock_skew, system_time
        ),
        ledger_config=tlc.ledger,
        ledger_view_forecast_at=ledger_view_forecast_at,
        validate_header=validate,
        get_past_ledger=get_past_ledger,
        get_is_invalid_block=get_is_invalid_block,
        prefer_theirs=prefer_theirs,
        wait_our_chain_moved=wait_for_our_chain_to_move(get_current_chain, get_tip_point),
        pipelining=(
            DiffusionPipeliningSupport.DIFFUSION_PIPELINING_ON
            if pipelining is None
            else pipelining
        ),
        chain_lock=chain_lock,
    )
