"""The chain-sync client's header checks over the TestBlock, end to end through the client (M7.7.13).

Haskell: ouroboros-consensus 88ae3dbc,
``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Client.hs``
(C below): ``rollForward`` (C:1483-1530) runs ``checkKnownInvalid`` (C:1652-1691),
``checkTime`` (C:1712-1888) and ``checkValid``'s ``validateHeader`` (C:1900-1933);
``bracketChainSyncClient`` (C:342-497) runs the ``rejectInvalidBlocks`` watcher
(``invalidBlockRejector``, C:2103-2163) and gives the GDD its ``cschGDDKill``.

Each test runs the real client (:func:`~vibe.cardano.network.chainsync_client.chain_sync_client`)
with the node's checks
(:class:`~vibe.cardano.network.chainsync_header_checks.ChainSyncHeaderChecks`) over the
TestBlock's instances (``Test/Ouroboros/Storage/TestBlock.hs``, TB below:
``realHeaderInFutureCheck`` over ``neverForksHardForkSummary`` with 20 s slots,
``trivialForecast`` or a bounded one, the envelope and BFT header checks), against an
in-memory peer that rolls forward a scripted list of headers. The Cardano rows (Praos
failures, the replay of Haskell-accepted devnet headers) are in
``tests/conformance/consensus/test_chainsync_header_checks_devnet.py``.

Each test says why it fails without M7.7.13: before it the client ran
``UnvalidatedHeaderChecks``, which rejected nothing, and ``bracketChainSyncClient``
ran no watcher.
"""

from __future__ import annotations

import asyncio
import threading
import time
from fractions import Fraction
from typing import Any

import cbor2
import pytest

from vibe.cardano.consensus.blockchain_time import RelativeTime
from vibe.cardano.consensus.forecast import constant_forecast_in_range
from vibe.cardano.consensus.header_validation import (
    HeaderEnvelopeFailure,
    HeaderStateHistory,
    HeaderStateWithTime,
    UnexpectedBlockNo,
    UnexpectedPrevHash,
    UnexpectedSlotNo,
    genesis_header_state,
)
from vibe.cardano.consensus.ledger.extended import ExtLedgerState
from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import (
    DiffusionPipeliningSupport,
)
from vibe.cardano.network import chainsync_client as csc
from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, AnchoredFragment
from vibe.cardano.network.block import (
    GENESIS_HASH,
    ORIGIN,
    BlockHash,
    Origin,
    Point,
    Tip,
    encode_tip,
)
from vibe.cardano.network.blockfetch.consensus_interface import (
    Fingerprint,
    WithFingerprint,
)
from vibe.cardano.network.chainsync import (
    MsgDone,
    MsgFindIntersect,
    decode_client_message,
    encode_await_reply,
    encode_intersect_found,
)
from vibe.cardano.network.chainsync_client_state import new_chain_sync_client_handle_collection
from vibe.cardano.node.gsm import GsmState
from vibe.cardano.testing.chain_db_test_block import (
    TestBlock,
    TestBlockConfig,
    TestBody,
    TestLedger,
    _header_from_term,
    encode_test_header,
    first_block,
    mk_block,
    mk_next_block,
    test_block_chain_sync_header_checks,
)
from vibe.cardano.testing.fakes.clock import FakeClock
from vibe.core.resource_registry import ExceptionInLinkedThread
from vibe.core.stm import TVar, atomically, wake_retrying

ON = DiffusionPipeliningSupport.DIFFUSION_PIPELINING_ON
OFF = DiffusionPipeliningSupport.DIFFUSION_PIPELINING_OFF

K = 10
CFG = TestBlockConfig(k=K, epoch_size=100, ebbs_allowed=False)
SLOT_S = 20  # eraSlotLength = slotLengthFromSec 20 (TB:811-813)
#: A clock past every onset these chains reach: no header is in the future.
LATE = RelativeTime(Fraction(10**9))


@pytest.fixture(autouse=True)
def _assertions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run with ``ENABLE_ASSERTIONS``: every ``KnownIntersectionState`` is checked."""
    monkeypatch.setattr(csc, "ASSERTIONS", True)


# ---------------------------------------------------------------------------
# Chains, our node and the peer
# ---------------------------------------------------------------------------


def blocks(n: int, *, fork: int = 0, start: TestBlock | None = None) -> list[TestBlock]:
    """``n`` blocks in consecutive slots from genesis (or after ``start``)."""
    out: list[TestBlock] = []
    prev = start
    for _ in range(n):
        if prev is None:
            prev = first_block(0, TestBody(fork))
        else:
            prev = mk_next_block(prev, prev.header.slot + 1, TestBody(fork))
        out.append(prev)
    return out


def pt(b: TestBlock) -> Point:
    return Point(b.header.slot, b.header.hash)


def read_header(d: Any) -> Any:
    return _header_from_term(cbor2.loads(d.decode_bytes()))


def roll_forward(b: TestBlock, tip: Tip) -> bytes:
    return b"\x83\x02" + cbor2.dumps(encode_test_header(b.header)) + encode_tip(tip)


def ext_at(b: TestBlock | None) -> ExtLedgerState[TestLedger]:
    """The ledger after ``b`` (only ``ledgerState`` is read by ``checkTime``)."""
    if b is None:
        return ExtLedgerState(TestLedger(ORIGIN, GENESIS_HASH), genesis_header_state(None))
    return ExtLedgerState(TestLedger(pt(b), BlockHash(b.header.hash)), genesis_header_state(None))


class OurNode:
    """Our ChainDB as the client's ``ChainDbView`` sees it: a selection and the invalid set.

    The selection is a ``vibe.core.stm`` ``TVar``, so the beyond-horizon ``retry``
    wakes when :meth:`select` commits a new one. Only a selection of at most ``k``
    blocks is used, so the genesis anchor and its ledger stay in the window.
    """

    def __init__(self) -> None:
        self.selection: TVar[list[TestBlock]] = TVar([])
        self.invalid: dict[bytes, object] = {}
        self.fingerprint = 0

    def select(self, chain: list[TestBlock]) -> None:
        assert len(chain) <= K
        atomically(lambda tx: tx.write(self.selection, list(chain)))

    def mark_invalid(self, b: TestBlock, reason: object = "invalid") -> None:
        """``addInvalidBlock``: a new reason and a new fingerprint, waking the watchers."""
        self.invalid[b.header.hash] = reason
        self.fingerprint += 1
        wake_retrying()

    def frag(self, chain: list[TestBlock]) -> AnchoredFragment[Any]:
        return AnchoredFragment.from_oldest_first(ANCHOR_GENESIS, [b.header for b in chain])

    def get_current_chain(self, tx: Any = None) -> AnchoredFragment[Any]:
        if tx is not None:
            return self.frag(tx.read(self.selection))
        return self.frag(atomically(lambda t: t.read(self.selection)))

    def get_is_invalid_block(self) -> WithFingerprint[Any]:
        invalid = dict(self.invalid)
        return WithFingerprint(invalid.get, Fingerprint(self.fingerprint))

    def get_past_ledger(self, point: Any) -> Any:
        if isinstance(point, Origin):
            return ext_at(None)
        for b in atomically(lambda t: t.read(self.selection)):
            if pt(b) == point:
                return ext_at(b)
        return None

    def view(self) -> csc.ChainDbView:
        return csc.ChainDbView(
            get_current_chain=self.get_current_chain,
            get_header_state_history=lambda: HeaderStateHistory(
                HeaderStateWithTime(genesis_header_state(None), RelativeTime(Fraction(0))), ()
            ),
            get_is_invalid_block=self.get_is_invalid_block,
        )


class Channel:
    def __init__(self) -> None:
        self.inbox: asyncio.Queue[bytes] = asyncio.Queue()
        self.sent: asyncio.Queue[bytes] = asyncio.Queue()

    async def send(self, payload: bytes) -> None:
        await self.sent.put(payload)

    async def recv(self) -> bytes:
        return await self.inbox.get()


class Peer:
    """Intersects at Origin, then rolls forward ``script`` in order (duplicates and all).

    Past the script it answers ``MsgAwaitReply`` and never rolls forward again.
    The tip it announces is the last header of the script.
    """

    def __init__(self, script: list[TestBlock]) -> None:
        self.script = list(script)
        last = script[-1]
        self.tip = Tip(pt(last), last.header.block_no)
        self.sent: list[TestBlock] = []

    async def run(self, ch: Channel) -> None:
        i = 0
        while True:
            msg = decode_client_message(await ch.sent.get())
            if isinstance(msg, MsgDone):
                return
            if isinstance(msg, MsgFindIntersect):
                await ch.inbox.put(encode_intersect_found(ORIGIN, self.tip))
                continue
            if i < len(self.script):
                b = self.script[i]
                i += 1
                self.sent.append(b)
                await ch.inbox.put(roll_forward(b, self.tip))
            else:
                await ch.inbox.put(encode_await_reply())


class Run:
    """One client run: the node, the checks, the recorded candidate and traces."""

    def __init__(
        self,
        script: list[TestBlock],
        *,
        node: OurNode | None = None,
        clock: FakeClock | None = None,
        pipelining: Any = ON,
        forecast: Any = None,
        prefer_theirs: Any = None,
        stop_at: TestBlock | None = None,
    ) -> None:
        self.node = node or OurNode()
        self.peer = Peer(script)
        self.clock = clock or FakeClock(LATE)
        self.traces: list[object] = []
        self.candidate: AnchoredFragment[Any] | None = None
        kw: dict[str, Any] = {}
        if forecast is not None:
            kw["ledger_view_forecast_at"] = forecast
        self.checks = test_block_chain_sync_header_checks(
            CFG,
            self.clock,
            get_past_ledger=self.node.get_past_ledger,
            get_is_invalid_block=self.node.get_is_invalid_block,
            get_current_chain=self.node.get_current_chain,
            pipelining=pipelining,
            prefer_theirs=prefer_theirs,
            **kw,
        )
        self.cfg = csc.ConfigEnv(
            security_param=K,
            chain_db_view=self.node.view(),
            header_checks=self.checks,
            read_header=read_header,
            tracer=self.traces.append,
        )
        self.stop_at = stop_at

    def _control(self) -> csc.ControlMessage:
        c = self.candidate
        if self.stop_at is not None and c is not None and c.head_point() == pt(self.stop_at):
            return csc.ControlMessage.TERMINATE
        return csc.ControlMessage.CONTINUE

    def dyn(self, **kw: Any) -> csc.DynamicEnv:
        def set_candidate(c: AnchoredFragment[Any]) -> None:
            self.candidate = c

        kw.setdefault("set_candidate", set_candidate)
        return csc.DynamicEnv(
            set_latest_slot=lambda _s: None,
            idling=csc.Idling(lambda: None, lambda: None),
            control_message=self._control,
            **kw,
        )

    def head(self) -> Any:
        return None if self.candidate is None else self.candidate.head_point()

    async def client(self, ch: Channel, dyn: csc.DynamicEnv | None = None) -> Any:
        return await csc.chain_sync_client(self.cfg, dyn or self.dyn(), ch)

    async def run(self, timeout: float = 30) -> Any:
        ch = Channel()
        srv = asyncio.create_task(self.peer.run(ch))
        try:
            return await asyncio.wait_for(self.client(ch), timeout)
        finally:
            srv.cancel()


def _envelope_error(exc: BaseException) -> object:
    assert isinstance(exc, csc.HeaderError), exc
    assert isinstance(exc.error, HeaderEnvelopeFailure), exc.error
    return exc.error.error


# ---------------------------------------------------------------------------
# checkValid's validateHeader (C:1900-1933): the envelope
# ---------------------------------------------------------------------------


async def test_a_valid_chain_is_accepted() -> None:
    """Six valid headers: every one validated (``TraceValidatedHeader``), the candidate their chain."""
    c = blocks(6)
    r = Run(c, stop_at=c[-1])
    assert await r.run() == csc.AskedToTerminate()
    assert r.head() == pt(c[-1])
    validated = [ev.header for ev in r.traces if isinstance(ev, csc.TraceValidatedHeader)]
    assert validated == [b.header for b in c]


async def test_dup_header_repeat_is_unexpected_block_no() -> None:
    """G19 ``dup_header_repeat``: blocks 0-5, then block 5's header again.

    Haskell rejects the repeat in ``validateEnvelope`` (HeaderValidation.hs:377-389):
    ``HeaderError point (HeaderEnvelopeError (UnexpectedBlockNo 6 5)) ourTip theirTip``
    (C:1928-1932), and the client ends with it. Fails without M7.7.13: the stand-in
    accepted the repeat and synced on.
    """
    c = blocks(6)
    r = Run([*c, c[5]])
    with pytest.raises(csc.HeaderError) as info:
        await r.run()
    exc = info.value
    assert exc.point == pt(c[5])
    assert _envelope_error(exc) == UnexpectedBlockNo(expected=6, actual=5)
    assert exc.our_tip == Tip(ORIGIN, 0)
    assert exc.their_tip == Tip(pt(c[5]), 5)
    assert r.head() == pt(c[5])  # the candidate kept the six valid headers
    assert [ev for ev in r.traces if isinstance(ev, csc.TraceException)] == [
        csc.TraceException(exc)
    ]


async def test_a_slot_not_after_its_predecessor_is_unexpected_slot_no() -> None:
    """Block 6 in block 5's slot: ``UnexpectedSlotNo (succ 5's slot) 5's slot`` (HV:267-270).
    Fails without M7.7.13 (accepted).
    """
    c = blocks(6)
    bad = mk_block(TestBody(0), BlockHash(c[5].header.hash), c[5].header.slot, 6, 7, None)
    r = Run([*c, bad])
    with pytest.raises(csc.HeaderError) as info:
        await r.run()
    assert info.value.point == pt(bad)
    assert _envelope_error(info.value) == UnexpectedSlotNo(
        expected=c[5].header.slot + 1, actual=c[5].header.slot
    )


async def test_a_wrong_parent_is_unexpected_prev_hash() -> None:
    """Block 6 whose parent is block 4: ``UnexpectedPrevHash (5's hash) (4's hash)`` (HV:271-274).
    Fails without M7.7.13 (accepted).
    """
    c = blocks(6)
    bad = mk_block(TestBody(0), BlockHash(c[4].header.hash), c[5].header.slot + 1, 6, 7, None)
    r = Run([*c, bad])
    with pytest.raises(csc.HeaderError) as info:
        await r.run()
    assert _envelope_error(info.value) == UnexpectedPrevHash(
        old_tip=c[5].header.hash, prev_hash=BlockHash(c[4].header.hash)
    )


# ---------------------------------------------------------------------------
# checkKnownInvalid (C:1652-1691)
# ---------------------------------------------------------------------------


async def test_a_known_invalid_parent_disconnects_on_roll_forward() -> None:
    """Pipelining on: block 3 is known invalid; the peer's block 3 itself is forgiven (it
    may be tentative), its child block 4 is ``InvalidBlock (point 4) (hash 3) reason``.
    Fails without M7.7.13: nothing read the invalid set.
    """
    c = blocks(6)
    node = OurNode()
    node.mark_invalid(c[3], "bad body")
    r = Run(c, node=node)
    with pytest.raises(csc.InvalidBlock) as info:
        await r.run()
    assert (info.value.point, info.value.hash, info.value.reason) == (
        pt(c[4]),
        c[3].header.hash,
        "bad body",
    )
    assert r.head() == pt(c[3])  # block 3 was accepted as the tip


async def test_the_known_invalid_tip_is_forgiven_under_pipelining() -> None:
    """Pipelining on and the invalid block the peer's tip: no disconnect (C:1662-1677)."""
    c = blocks(4)
    node = OurNode()
    node.mark_invalid(c[3])
    r = Run(c, node=node, stop_at=c[3])
    assert await r.run() == csc.AskedToTerminate()
    assert r.head() == pt(c[3])


async def test_without_pipelining_the_known_invalid_header_itself_disconnects() -> None:
    """Pipelining off: the header's own hash is the scrutinee (C:1678-1680)."""
    c = blocks(4)
    node = OurNode()
    node.mark_invalid(c[3], "bad")
    r = Run(c, node=node, pipelining=OFF)
    with pytest.raises(csc.InvalidBlock) as info:
        await r.run()
    assert (info.value.point, info.value.hash) == (pt(c[3]), c[3].header.hash)


# ---------------------------------------------------------------------------
# checkTime: the in-future check (C:1765-1786, InFutureCheck.hs:134-176)
# ---------------------------------------------------------------------------


async def test_a_far_future_header_exceeds_the_clock_skew() -> None:
    """A header whose onset is 120 s after its arrival: ``InFutureHeaderExceedsClockSkew``
    of ``FarFutureHeaderException`` (skew 2 s, ``defaultClockSkew``). Fails without M7.7.13:
    the stand-in judged nothing.
    """
    from vibe.cardano.consensus.in_future_check import FarFutureHeaderException

    c = blocks(1)
    far = mk_next_block(c[0], 7, TestBody(0))  # onset 140 s
    clock = FakeClock(RelativeTime(Fraction(7 * SLOT_S - 120)))
    r = Run([c[0], far], clock=clock)
    with pytest.raises(csc.InFutureHeaderExceedsClockSkew) as info:
        await r.run()
    inner = info.value.args[0]
    assert isinstance(inner, FarFutureHeaderException)
    assert inner.age_upon_arrival == Fraction(-120)
    assert r.head() == pt(c[0])


async def test_a_near_future_header_is_waited_on_then_accepted() -> None:
    """A header 1 s early (within the 2 s skew) is held until its onset, then accepted with
    its onset as slot time. Fails without M7.7.13: no wait, and no slot time.
    """
    c = blocks(1)
    near = mk_next_block(c[0], 5, TestBody(0))  # onset 100 s
    clock = FakeClock(RelativeTime(Fraction(5 * SLOT_S - 1)))
    r = Run([c[0], near], clock=clock, stop_at=near)
    t0 = time.monotonic()
    assert await r.run() == csc.AskedToTerminate()
    assert time.monotonic() - t0 >= 0.9
    assert r.candidate is not None
    hwt = r.candidate.to_newest_first()[0]
    assert hwt.hwt_header == near.header
    assert hwt.hwt_slot_relative_time == RelativeTime(Fraction(5 * SLOT_S))


# ---------------------------------------------------------------------------
# checkTime: beyond the forecast horizon (C:1726-1738, 1788-1884)
# ---------------------------------------------------------------------------


def _forecast_range(n: int) -> Any:
    """``ledgerViewForecastAt`` that forecasts ``n`` slots past the ledger's tip."""

    def forecast(_cfg: Any, st: TestLedger) -> Any:
        p = st.last_applied_point
        return constant_forecast_in_range(n, None, ORIGIN if isinstance(p, Origin) else p.slot)

    return forecast


async def test_beyond_the_horizon_the_client_waits_and_resumes_when_our_chain_moves() -> None:
    """Their header at slot 3 is the first past Origin's forecast range (3 slots, ``maxFor``
    exclusive, Shelley SupportsProtocol.hs:125-127): the client traces
    ``TraceWaitingBeyondForecastHorizon 3`` and waits; we select their blocks 0-2, the
    intersection moves to block 2 whose ledger forecasts up to slot 5, and the client goes
    on (``TraceAccessingForecastHorizon 3``). Fails without M7.7.13: no ledger view was
    asked.
    """
    c = blocks(6)
    node = OurNode()
    r = Run(c, node=node, forecast=_forecast_range(3), stop_at=c[5])
    task = asyncio.create_task(r.run())
    for _ in range(200):
        if csc.TraceWaitingBeyondForecastHorizon(3) in r.traces:
            break
        await asyncio.sleep(0.02)
    # Origin's forecast reaches slot 2 (``succWithOrigin Origin + 3`` excluded): slot 3 waits.
    assert csc.TraceWaitingBeyondForecastHorizon(3) in r.traces
    await asyncio.sleep(0.2)
    assert not task.done()
    assert r.head() == pt(c[2])
    node.select(c[:3])
    assert await asyncio.wait_for(task, 10) == csc.AskedToTerminate()
    assert csc.TraceAccessingForecastHorizon(3) in r.traces
    assert r.head() == pt(c[5])


async def test_beyond_the_horizon_a_candidate_ours_beats_is_candidate_too_sparse() -> None:
    """Blocked beyond the horizon, our selection moves to a better chain of our own: on the
    re-check ``checkPreferTheirsOverOurs`` finds their fragment not preferable, and the
    client disconnects with ``CandidateTooSparse`` (C:1840-1862). Fails without M7.7.13.
    """
    theirs = blocks(6)
    ours = blocks(5, fork=1)
    node = OurNode()
    r = Run(theirs, node=node, forecast=_forecast_range(3))
    task = asyncio.create_task(r.run())
    for _ in range(200):
        if csc.TraceWaitingBeyondForecastHorizon(3) in r.traces:
            break
        await asyncio.sleep(0.02)
    assert not task.done()
    node.select(ours)  # five blocks beat their three
    with pytest.raises(csc.CandidateTooSparse) as info:
        await asyncio.wait_for(task, 10)
    exc = info.value
    assert exc.intersection == ORIGIN
    assert exc.our_tip == Tip(pt(ours[-1]), 4)
    assert exc.their_tip == Tip(pt(theirs[2]), 2)


# ---------------------------------------------------------------------------
# bracketChainSyncClient: the rejectInvalidBlocks watcher and cschGDDKill
# ---------------------------------------------------------------------------


async def _bracketed(r: Run, *, pipelining: Any = ON) -> tuple[asyncio.Task[Any], Any]:
    """The client inside ``bracketChainSyncClient``, as ``aChainSyncClient`` runs it."""
    handles = new_chain_sync_client_handle_collection()
    ch = Channel()
    srv = asyncio.create_task(r.peer.run(ch))

    async def body() -> Any:
        # ``ExceptionInLinkedThread`` is a ``SystemExit``, which asyncio re-raises out of
        # the event loop instead of into an awaiting task: return it, as the client's own
        # thread (``asyncio_run`` in the node) would see it raised.
        try:
            async with csc.bracket_chain_sync_client(
                handles,
                "peer",
                tracer=r.traces.append,
                chain_db_view=r.node.view(),
                get_gsm_state=lambda _tx: GsmState.PRE_SYNCING,
                version=None,
                pipelining=pipelining,
            ) as view:
                set_c = view.csv_set_candidate

                def set_candidate(c: AnchoredFragment[Any]) -> None:
                    r.candidate = c
                    set_c(c)

                return await r.client(ch, r.dyn(set_candidate=set_candidate))
        except ExceptionInLinkedThread as e:
            return e
        finally:
            srv.cancel()

    return asyncio.create_task(body()), handles


async def _until_head(r: Run, b: TestBlock) -> None:
    for _ in range(500):
        if r.head() == pt(b):
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"the candidate never reached {pt(b)}")


async def test_the_rejector_disconnects_when_the_invalid_set_changes() -> None:
    """Synced to 0-5 and idle: block 2 becomes invalid; the watcher sees the new fingerprint,
    finds block 2 in the candidate and kills the client with ``InvalidBlock (point 2)``,
    arriving as ``ExceptionInLinkedThread "ChainSync.Client.rejectInvalidBlocks"``
    (C:381-384, 2103-2163). Fails without M7.7.13: no watcher ran.
    """
    c = blocks(6)
    r = Run(c)
    task, _ = await _bracketed(r)
    await _until_head(r, c[5])
    r.node.mark_invalid(c[2], "bad")
    got = await asyncio.wait_for(task, 10)
    assert isinstance(got, ExceptionInLinkedThread)
    assert got.label == csc.REJECT_INVALID_BLOCKS_LABEL
    inner = got.exception
    assert isinstance(inner, csc.InvalidBlock)
    assert (inner.point, inner.hash, inner.reason) == (pt(c[2]), c[2].header.hash, "bad")
    assert csc.TraceException(inner) in r.traces


async def test_the_rejector_skips_the_candidates_tip_under_pipelining() -> None:
    """The tip may be tentative: marking block 5 (the tip) invalid does not disconnect;
    marking block 4 then does (``drop 1`` under ``DiffusionPipeliningOn``, C:2147-2153).
    """
    c = blocks(6)
    r = Run(c)
    task, _ = await _bracketed(r)
    await _until_head(r, c[5])
    r.node.mark_invalid(c[5])
    await asyncio.sleep(0.5)
    assert not task.done(), "disconnected for the tentative tip"
    r.node.mark_invalid(c[4], "bad 4")
    got = await asyncio.wait_for(task, 10)
    assert isinstance(got, ExceptionInLinkedThread)
    assert got.exception.point == pt(c[4])


async def test_the_rejector_checks_the_tip_without_pipelining() -> None:
    """``DiffusionPipeliningOff``: the tip is checked too."""
    c = blocks(6)
    r = Run(c, pipelining=OFF)
    task, _ = await _bracketed(r, pipelining=OFF)
    await _until_head(r, c[5])
    r.node.mark_invalid(c[5])
    got = await asyncio.wait_for(task, 10)
    assert isinstance(got, ExceptionInLinkedThread)
    assert got.exception.point == pt(c[5])


async def test_gdd_kill_from_another_thread_ends_the_client_with_density_too_low() -> None:
    """``cschGDDKill = throwTo tid DensityTooLow`` (C:418-435), called from the GDD's thread:
    the client, blocked waiting for its peer, ends with ``DensityTooLow``, and the handle is
    removed. Fails without M7.7.13: the kill raised in the caller's thread.
    """
    c = blocks(3)
    r = Run(c)
    task, handles = await _bracketed(r)
    await _until_head(r, c[2])
    handle = atomically(lambda tx: handles.cschc_map(tx))["peer"]
    errors: list[BaseException] = []

    def gdd() -> None:
        try:
            handle.csch_gdd_kill()
        except BaseException as e:  # noqa: BLE001 - the kill must not raise here
            errors.append(e)

    t = threading.Thread(target=gdd)
    t.start()
    t.join()
    assert errors == []
    with pytest.raises(csc.DensityTooLow):
        await asyncio.wait_for(task, 10)
    assert atomically(lambda tx: handles.cschc_map(tx)) == {}
