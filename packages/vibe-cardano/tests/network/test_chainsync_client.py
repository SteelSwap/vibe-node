"""The consensus ChainSync client against its Haskell source and tests.

Haskell: ouroboros-consensus 88ae3dbc,
``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Client.hs``
(C below) and its test ``ouroboros-consensus/test/consensus-test/Test/Consensus/MiniProtocol/ChainSync/Client.hs``
(T below). Each test names the Haskell lines whose behaviour it checks:

* ``mkOffsets`` and the ``MsgFindIntersect`` sent at every connect (C:1050-1070,
  C:2025-2049), with ``encodeList`` point lists (ouroboros-network
  ChainSync/Codec.hs:124-125, 204-207);
* ``intersectFound``, ``InvalidIntersection`` and ``ForkTooDeep`` (C:1073-1158);
* roll forward and backward, ``mostRecentIntersection`` (C:1483-1625, 1900-1962);
* ``RolledBackPastIntersection`` after draining the pipe (C:1552-1582, 912-935);
* ``intersectsWithCurrentChain`` trimming and ``NoMoreIntersection`` (C:944-993, 1505-1514);
* ``AskedToTerminate`` (C:1258-1261), idling (C:1401-1411, 1454-1473), ``checkLoP`` (C:1972-1997);
* ``prop_chainSync``'s outcome checks for a completed sync (T:244-250);
* at most 300 requests in flight with the 200/300 marks (C:1386-1443);
* ``bracketChainSyncClient``'s handle registration (C:342-497) and the handle
  collection (Client/State.hs:144-176);
* the header decoded by the strict ``NS`` codec from a vendored Haskell golden.

The peer is an in-memory chain-sync server with the semantics of the
Haskell server (the peer's follower: intersect at the first known point,
then roll forward, ``MsgAwaitReply`` at the tip, ``MsgRollBackward`` to the
fork point after a switch).
"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cbor2
import pytest

from vibe.cardano.consensus.header_validation import (
    AnnTip,
    HeaderState,
    HeaderStateHistory,
    HeaderStateWithTime,
)
from vibe.cardano.network import chainsync_client as csc
from vibe.cardano.network.anchored_fragment import (
    ANCHOR_GENESIS,
    AnchoredFragment,
    anchor_from_block,
)
from vibe.cardano.network.block import (
    ORIGIN,
    HeaderFields,
    Point,
    PointOrOrigin,
    Tip,
    encode_point,
    encode_tip,
)
from vibe.cardano.network.chainsync import (
    MsgDone,
    MsgFindIntersect,
    MsgRequestNext,
    decode_client_message,
    encode_await_reply,
    encode_intersect_found,
    encode_intersect_not_found,
    encode_roll_backward,
)
from vibe.cardano.network.chainsync_client_state import (
    ChainSyncClientHandle,
    Disengaged,
    DisengagedInitState,
    new_chain_sync_client_handle_collection,
)
from vibe.cardano.network.chainsync_protocol import (
    ChainSyncProtocol,
    ChainSyncState,
    ChainSyncStateToken,
    CsMsgFindIntersect,
    CsMsgRequestNext,
    CsMsgRollForward,
)
from vibe.cardano.network.pipeline_decision import (
    PipelineDecision,
    pipeline_decision_low_high_mark,
    run_pipeline_decision,
)
from vibe.cardano.node.gsm import GsmState
from vibe.cardano.testing.fakes.chainsync_header_checks import UnvalidatedHeaderChecks
from vibe.core.protocols.agency import PeerRole
from vibe.core.protocols.limits import (
    DecoderFailure,
    ExceededTimeLimit,
    ProtocolTimeLimitsWithRnd,
)
from vibe.core.protocols.runner import ProtocolRunner
from vibe.core.stm import TVar, atomically

REPO = Path(__file__).resolve().parents[4]
N2N_GOLDEN = (
    REPO
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/CardanoNodeToNodeVersion2"
)


@pytest.fixture(autouse=True)
def _assertions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run with ``ENABLE_ASSERTIONS``: every ``KnownIntersectionState`` is checked."""
    monkeypatch.setattr(csc, "ASSERTIONS", True)


# ---------------------------------------------------------------------------
# A test header and chains of them
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TH:
    slot: int
    block_no: int
    hash: bytes

    def get_header_fields(self) -> HeaderFields:
        return HeaderFields(self.slot, self.block_no, self.hash)


def read_th(d: Any) -> TH:
    d.decode_list_len_of(3)
    return TH(d.decode_word64(), d.decode_word64(), d.decode_bytes())


def enc_th(h: TH) -> bytes:
    return cbor2.dumps([h.slot, h.block_no, h.hash])


def chain(n: int, fork: str = "a", base: list[TH] | None = None) -> list[TH]:
    """``base`` then ``n`` more headers on fork ``fork``; slots 2 apart."""
    out = list(base or [])
    for _ in range(n):
        i = len(out)
        h = hashlib.blake2b(f"{fork}:{i}".encode(), digest_size=32).digest()
        out.append(TH(slot=2 * i + 1, block_no=i, hash=h))
    return out


def pt(h: TH) -> Point:
    return Point(h.slot, h.hash)


def tip_of(c: list[TH]) -> Tip:
    return Tip(pt(c[-1]), c[-1].block_no) if c else Tip(ORIGIN, 0)


def _state(h: TH | None) -> HeaderStateWithTime:
    tip = ORIGIN if h is None else AnnTip(h.slot, h.block_no, h.hash)
    return HeaderStateWithTime(HeaderState(tip, None), 0)


def fragment(c: list[TH], k: int) -> AnchoredFragment[TH]:
    """``getCurrentChain``: the last ``k`` headers, anchored at the one before."""
    keep = c[-k:] if k else []
    before = c[: len(c) - len(keep)]
    anchor = anchor_from_block(before[-1]) if before else ANCHOR_GENESIS
    return AnchoredFragment.from_oldest_first(anchor, keep)


def history(c: list[TH], k: int) -> HeaderStateHistory:
    keep = c[-k:] if k else []
    before = c[: len(c) - len(keep)]
    return HeaderStateHistory(
        _state(before[-1] if before else None), tuple(_state(h) for h in keep)
    )


class FakeDb:
    """The ``ChainDbView`` of a node whose selected chain is ``self.chain``."""

    def __init__(self, c: list[TH], k: int) -> None:
        self.chain, self.k = c, k

    def view(self) -> csc.ChainDbView:
        return csc.ChainDbView(
            get_current_chain=lambda: fragment(self.chain, self.k),
            get_header_state_history=lambda: history(self.chain, self.k),
        )


def cfg_env(**kw: Any) -> csc.ConfigEnv:
    """A ``ConfigEnv`` with the test stand-in header checks unless ``header_checks`` is given.

    These tests check the client's state machine over hand-made headers that no
    ledger validates; the header checks are tested in
    ``test_chainsync_header_checks.py`` and ``tests/conformance``.
    """
    kw.setdefault("header_checks", UnvalidatedHeaderChecks())
    return csc.ConfigEnv(**kw)


# ---------------------------------------------------------------------------
# The peer: an in-memory chain-sync server
# ---------------------------------------------------------------------------


class Channel:
    """The client's end of a mux channel; the server reads ``sent``, writes ``inbox``."""

    def __init__(self) -> None:
        self.inbox: asyncio.Queue[bytes] = asyncio.Queue()
        self.sent: asyncio.Queue[bytes] = asyncio.Queue()
        self.log: list[bytes] = []

    async def send(self, payload: bytes) -> None:
        self.log.append(payload)
        await self.sent.put(payload)

    async def recv(self) -> bytes:
        return await self.inbox.get()


class Server:
    """A chain-sync server over ``chain`` with the Haskell server's replies.

    ``switch(new)`` changes the served chain; the next request then rolls the
    client back to the fork point (``MsgRollBackward``) before rolling forward.
    At the tip it sends ``MsgAwaitReply`` and answers when the chain changes.
    Also counts requests in flight: ``MsgRequestNext`` received minus complete
    replies sent.
    """

    def __init__(self, c: list[TH], *, enc=enc_th) -> None:
        self.chain = list(c)
        self.enc = enc
        self.pointer: list[TH] | None = None  # the client's read pointer (a prefix)
        self.changed = asyncio.Event()
        self.in_flight = 0
        self.max_in_flight = 0
        self.requests = 0
        self.done = False

    def switch(self, new: list[TH]) -> None:
        self.chain = list(new)
        self.changed.set()

    def _tip(self) -> Tip:
        return tip_of(self.chain)

    def _on_chain(self, p: PointOrOrigin) -> int | None:
        if p == ORIGIN:
            return 0
        for i, h in enumerate(self.chain):
            if pt(h) == p:
                return i + 1
        return None

    async def _reply(self, ch: Channel, payload: bytes, *, complete: bool) -> None:
        if complete:
            self.in_flight -= 1
        await ch.inbox.put(payload)

    async def _next(self, ch: Channel) -> None:
        assert self.pointer is not None
        while True:
            n = len(self.pointer)
            # Longest common prefix of the pointer and the chain.
            common = 0
            while (
                common < n
                and common < len(self.chain)
                and self.pointer[common] == self.chain[common]
            ):
                common += 1
            if common < n:
                self.pointer = self.chain[:common]
                p = pt(self.pointer[-1]) if self.pointer else ORIGIN
                await self._reply(ch, encode_roll_backward(p, self._tip()), complete=True)
                return
            if n < len(self.chain):
                h = self.chain[n]
                self.pointer = self.chain[: n + 1]
                payload = b"\x83\x02" + self.enc(h) + encode_tip(self._tip())
                await self._reply(ch, payload, complete=True)
                return
            await self._reply(ch, encode_await_reply(), complete=False)
            self.changed.clear()
            await self.changed.wait()

    async def run(self, ch: Channel) -> None:
        while True:
            msg = decode_client_message(await ch.sent.get())
            if isinstance(msg, MsgDone):
                self.done = True
                return
            if isinstance(msg, MsgFindIntersect):
                for p in msg.points:
                    i = self._on_chain(p)
                    if i is not None:
                        self.pointer = self.chain[:i]
                        await ch.inbox.put(encode_intersect_found(p, self._tip()))
                        break
                else:
                    await ch.inbox.put(encode_intersect_not_found(self._tip()))
                continue
            assert isinstance(msg, MsgRequestNext)
            self.requests += 1
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
            await self._next(ch)


class Recorder:
    """A ``DynamicEnv`` that records the candidate, latest slot and idling."""

    def __init__(self, control=None) -> None:
        self.candidate: AnchoredFragment | None = None
        self.candidates: list[AnchoredFragment] = []
        self.latest_slot: object = None
        self.latest_slots: list[object] = []
        self.idling = False
        self.idle_events: list[bool] = []
        self.control = control

    def env(self, **kw: Any) -> csc.DynamicEnv:
        def set_idle(v: bool) -> None:
            self.idling = v
            self.idle_events.append(v)

        def set_candidate(c: AnchoredFragment) -> None:
            self.candidate = c
            self.candidates.append(c)

        def set_latest_slot(s: object) -> None:
            self.latest_slot = s
            self.latest_slots.append(s)

        return csc.DynamicEnv(
            set_candidate=set_candidate,
            set_latest_slot=set_latest_slot,
            idling=csc.Idling(lambda: set_idle(True), lambda: set_idle(False)),
            control_message=(lambda: self.control(self)) if self.control else csc.continue_forever,
            **kw,
        )


def until_tip(server: Server):
    """Terminate once the candidate's head is the server's tip."""

    def control(rec: Recorder) -> csc.ControlMessage:
        if rec.candidate is not None and rec.candidate.head_point() == server._tip().point:
            return csc.ControlMessage.TERMINATE
        return csc.ControlMessage.CONTINUE

    return control


async def run_client(
    db: FakeDb,
    server: Server,
    rec: Recorder,
    *,
    k: int | None = None,
    timeout: float = 20,
    **cfg_kw: Any,
) -> tuple[Any, Channel]:
    ch = Channel()
    cfg = cfg_env(
        security_param=k if k is not None else db.k,
        chain_db_view=db.view(),
        read_header=read_th,
        **cfg_kw,
    )
    srv = asyncio.create_task(server.run(ch))
    try:
        result = await asyncio.wait_for(csc.chain_sync_client(cfg, rec.env(), ch), timeout)
    finally:
        srv.cancel()
        try:
            await srv
        except asyncio.CancelledError, Exception:
            pass
    return result, ch


def is_suffix(frag: AnchoredFragment, c: list[TH]) -> bool:
    """``syncedFragment `isSuffixOf` finalServerChain`` on points (T:246-247)."""
    pts = [pt(h) for h in c]
    mine = [p for p in (fragment_points(frag))]
    if not mine:
        return frag.anchor_point() == ORIGIN or frag.anchor_point() in pts
    return pts[len(pts) - len(mine) :] == mine


def fragment_points(frag: AnchoredFragment) -> list[Point]:
    return [
        Point(h.get_header_fields().slot, h.get_header_fields().hash)
        for h in frag.to_oldest_first()
    ]


# ---------------------------------------------------------------------------
# mkOffsets (C:2025-2049)
# ---------------------------------------------------------------------------


def test_mk_offsets_haddock_examples() -> None:
    # "For k = 2160, this evaluates to ..." and "For k = 5 ... [0,1,2,3,5]" (C:2034-2040)
    assert csc.mk_offsets(2160, 10**9) == [
        0, 1, 2, 3, 5, 8, 13, 21, 34, 55, 89, 144, 233, 377, 610, 987, 1597, 2160,
    ]  # fmt: skip
    assert csc.mk_offsets(5, 10**9) == [0, 1, 2, 3, 5]


def test_mk_offsets_short_fragment_uses_its_length() -> None:
    # "In case the fragment contains less than k blocks, we use the length of
    # the fragment as k" (C:2042-2044): l = min k maxOffset.
    assert csc.mk_offsets(2160, 100) == [0, 1, 2, 3, 5, 8, 13, 21, 34, 55, 89, 100]
    assert csc.mk_offsets(2160, 89) == [0, 1, 2, 3, 5, 8, 13, 21, 34, 55, 89]
    assert csc.mk_offsets(2160, 4) == [0, 1, 2, 3, 4]
    assert csc.mk_offsets(2160, 1) == [0, 1]
    assert csc.mk_offsets(2160, 0) == [0, 0]  # an empty fragment: the anchor twice


def test_fib_is_binets_formula() -> None:
    # Ouroboros.Consensus.Util.fib (Util.hs:444-449)
    assert [csc.fib(n) for n in range(2, 12)] == [1, 2, 3, 5, 8, 13, 21, 34, 55, 89]


# ---------------------------------------------------------------------------
# MsgFindIntersect at connect (C:1050-1070)
# ---------------------------------------------------------------------------


def _find_intersect_bytes(points: list[PointOrOrigin]) -> bytes:
    return b"\x82\x04\x9f" + b"".join(encode_point(p) for p in points) + b"\xff"


async def test_find_intersect_points_are_mk_offsets_of_current_chain() -> None:
    c = chain(20)
    db = FakeDb(c, k=5)
    rec = Recorder()
    server = Server(chain(3, "z"))  # no common point: ForkTooDeep
    result, ch = await run_client(db, server, rec)
    # offsets [0,1,2,3,5] over the last 5 headers: the tip, 3 before it, and the anchor
    want = [pt(c[19]), pt(c[18]), pt(c[17]), pt(c[16]), pt(c[14])]
    assert ch.log[0] == _find_intersect_bytes(want)
    assert isinstance(result, csc.ForkTooDeep)


async def test_find_intersect_from_genesis_offers_origin_twice() -> None:
    # empty current chain: mkOffsets k 0 = [0, 0], selectPoints gives the anchor twice
    db = FakeDb([], k=5)
    server = Server(chain(4))
    rec = Recorder(until_tip(server))
    result, ch = await run_client(db, server, rec)
    assert ch.log[0] == bytes.fromhex("82049f8080ff")
    assert result == csc.AskedToTerminate()


class _ShortFragmentDb(FakeDb):
    """A current chain of fewer than ``k`` blocks over a non-genesis anchor (the ImmutableDB tip)."""

    def __init__(self, anchor: TH, blocks: list[TH], k: int) -> None:
        super().__init__([anchor, *blocks], k)
        self.anchor, self.blocks = anchor, blocks

    def view(self) -> csc.ChainDbView:
        return csc.ChainDbView(
            get_current_chain=lambda: AnchoredFragment.from_oldest_first(
                anchor_from_block(self.anchor), self.blocks
            ),
            get_header_state_history=lambda: HeaderStateHistory(
                _state(self.anchor), tuple(_state(h) for h in self.blocks)
            ),
        )


async def test_find_intersect_offers_the_immutable_anchor_of_a_short_fragment() -> None:
    """M7.0.14 condition 2: a one-block chain over the ImmutableDB tip offers the tip and the anchor.

    The restored chain of the M7.0.14 power-loss run: block 744 over the
    ImmutableDB tip 743, devnet ``k = 5`` (synthetic hashes; the slots and
    block numbers are the run's). Haskell's ``findIntersectionTop`` offers, in its
    ``findIntersection``, ``AF.selectPoints (mkOffsets k (AF.length ourFrag)) ourFrag``
    (``Ouroboros/Consensus/MiniProtocol/ChainSync/Client.hs:1050-1064``).
    ``mkOffsets 5 1 = [0, 1]``: the last offset is ``min k (length frag)``
    (:2045-2049), and offset ``length frag`` is the anchor (ouroboros-network
    ``api/lib/Ouroboros/Network/AnchoredFragment.hs:392-398``, ``selectPoints``
    over ``AnchoredSeq.selectOffsets``, ``AnchoredSeq.hs:670-688``). So the
    points are ``[744, anchor 743]``: a peer whose chain forked right after
    743 still finds an intersection. The legacy Fibonacci points never
    offered the anchor, and the relay stayed at "no intersection".
    """
    imm_tip = TH(slot=22821, block_no=743, hash=hashlib.blake2b(b"743", digest_size=32).digest())
    b744 = TH(slot=22833, block_no=744, hash=hashlib.blake2b(b"744", digest_size=32).digest())
    db = _ShortFragmentDb(imm_tip, [b744], k=5)
    assert csc.mk_offsets(5, 1) == [0, 1]
    server = Server(chain(3, "z"))  # no common point: the client ends with ForkTooDeep
    result, ch = await run_client(db, server, Recorder())
    assert ch.log[0] == _find_intersect_bytes([pt(b744), Point(22821, imm_tip.hash)])
    assert isinstance(result, csc.ForkTooDeep)


async def test_points_recomputed_at_every_connect() -> None:
    """NET-14/LIVE-11: a reconnect offers points of the chain as it is then."""
    c = chain(12)
    db = FakeDb(c, k=5)
    server = Server(chain(2, base=c))
    rec = Recorder(until_tip(server))
    await run_client(db, server, rec)
    db.chain = chain(3, base=c)  # our selection advanced
    server2 = Server(chain(2, base=db.chain))
    rec2 = Recorder(until_tip(server2))
    _, ch2 = await run_client(db, server2, rec2)
    new = db.chain
    assert ch2.log[0] == _find_intersect_bytes(
        [pt(new[-1]), pt(new[-2]), pt(new[-3]), pt(new[-4]), pt(new[-6])]
    )


# ---------------------------------------------------------------------------
# Intersection (C:1073-1158)
# ---------------------------------------------------------------------------


async def test_intersect_not_found_is_fork_too_deep_with_genesis() -> None:
    c = chain(8)
    db = FakeDb(c, k=5)
    server = Server(chain(6, "z"))
    result, ch = await run_client(db, server, Recorder())
    # recvMsgIntersectNotFound -> terminate (mkResult ourTip theirTip), mkResult =
    # ForkTooDeep GenesisPoint (C:868-876, 1079-1081)
    assert result == csc.ForkTooDeep(ORIGIN, tip_of(c), tip_of(server.chain))
    assert ch.log[-1] == bytes.fromhex("8107")  # MsgDone
    # T:221-224: the intersection is not within the client's fragment bounds
    # (genesis is not, the fragment being anchored past it)
    assert not fragment(c, 5).within_fragment_bounds(result.intersection)


class LyingServer(Server):
    """Answers MsgFindIntersect with a point we never offered."""

    async def run(self, ch: Channel) -> None:
        await ch.sent.get()
        bogus = Point(999, b"\x09" * 32)
        await ch.inbox.put(encode_intersect_found(bogus, Tip(bogus, 99)))
        await asyncio.Event().wait()


async def test_intersection_not_on_our_fragment_is_invalid_intersection() -> None:
    c = chain(8)
    db = FakeDb(c, k=5)
    traces: list[object] = []
    with pytest.raises(csc.InvalidIntersection) as ei:
        await run_client(db, LyingServer([]), Recorder(), tracer=traces.append)
    assert ei.value.intersection == Point(999, b"\x09" * 32)
    assert ei.value.our_tip == tip_of(c)
    assert any(isinstance(t, csc.TraceException) for t in traces)  # traceException (C:906-910)


async def test_intersect_found_candidate_is_our_fragment_rolled_back() -> None:
    c = chain(10)
    db = FakeDb(c, k=5)
    fork = chain(3, "b", base=c[:7])
    server = Server(fork)
    rec = Recorder(until_tip(server))
    result, _ = await run_client(db, server, rec)
    first = rec.candidates[0]
    # the intersection is c[6] (offset 3 of [0,1,2,3,5]); the candidate is
    # ourFrag rolled back to it, with the same anchor (C:1125-1156)
    assert first.anchor_point() == fragment(c, 5).anchor_point()
    assert first.head_point() == pt(c[6])
    assert rec.latest_slots[0] == c[6].slot  # setLatestSlot (AF.headSlot theirFrag)
    assert result == csc.AskedToTerminate()
    assert rec.candidate.head_point() == pt(fork[-1])


# ---------------------------------------------------------------------------
# Syncing (prop_chainSync, T:244-250)
# ---------------------------------------------------------------------------


async def test_sync_to_server_tip_satisfies_prop_chain_sync() -> None:
    c = chain(30)
    db = FakeDb(c[:20], k=10)
    server = Server(c)
    rec = Recorder(until_tip(server))
    result, ch = await run_client(db, server, rec)
    assert result == csc.AskedToTerminate()
    synced = rec.candidate
    our = fragment(db.chain, 10)
    # T:244-250: a suffix of the server chain, intersecting ours within k, same anchor
    assert is_suffix(synced, server.chain)
    assert synced.anchor_point() == our.anchor_point()
    ours, theirs = fragment_points(our), fragment_points(synced)
    assert theirs[: len(ours)] == ours
    assert synced.head_point() == pt(c[-1])
    assert ch.log[-1] == bytes.fromhex("8107")


async def test_rollback_within_candidate_then_forward() -> None:
    c = chain(14)
    db = FakeDb(c[:10], k=10)
    server = Server(c)
    rec = Recorder()
    ch = Channel()
    cfg = cfg_env(security_param=10, chain_db_view=db.view(), read_header=read_th)
    srv = asyncio.create_task(server.run(ch))
    stop = asyncio.Event()

    def control() -> csc.ControlMessage:
        return csc.ControlMessage.TERMINATE if stop.is_set() else csc.ControlMessage.CONTINUE

    task = asyncio.create_task(
        csc.chain_sync_client(
            cfg,
            csc.DynamicEnv(
                set_candidate=lambda f: setattr(rec, "candidate", f),
                set_latest_slot=lambda s: setattr(rec, "latest_slot", s),
                control_message=control,
            ),
            ch,
        )
    )
    for _ in range(200):
        await asyncio.sleep(0.01)
        if rec.candidate is not None and rec.candidate.head_point() == pt(c[-1]):
            break
    # the server switches to a fork off c[11]: MsgRollBackward to c[11], then forward
    fork = chain(4, "b", base=c[:12])
    server.switch(fork)
    for _ in range(200):
        await asyncio.sleep(0.01)
        if rec.candidate.head_point() == pt(fork[-1]):
            break
    stop.set()
    server.switch(fork + chain(1, "c", base=fork)[len(fork) :])
    result = await asyncio.wait_for(task, 10)
    srv.cancel()
    assert result == csc.AskedToTerminate()
    pts = fragment_points(rec.candidate)
    assert pt(c[12]) not in pts and pt(c[11]) in pts
    assert rec.latest_slot == rec.candidate.head_slot()


async def test_rollback_past_anchor_is_rolled_back_past_intersection() -> None:
    c = chain(14)
    db = FakeDb(c[:10], k=4)  # our fragment: c[6..9], anchored at c[5]
    server = Server(c[:10])
    ch = Channel()
    rec = Recorder()
    cfg = cfg_env(security_param=4, chain_db_view=db.view(), read_header=read_th)
    srv = asyncio.create_task(server.run(ch))
    task = asyncio.create_task(csc.chain_sync_client(cfg, rec.env(), ch))
    for _ in range(200):
        await asyncio.sleep(0.01)
        if rec.idling:
            break
    # a fork off c[3], before the candidate's anchor c[5]
    fork = chain(9, "b", base=c[:4])
    server.switch(fork)
    result = await asyncio.wait_for(task, 10)
    srv.cancel()
    # C:1552-1582: terminateAfterDrain n (RolledBackPastIntersection point ourTip theirTip)
    assert result == csc.RolledBackPastIntersection(pt(c[3]), tip_of(c[:10]), tip_of(fork))
    assert ch.log[-1] == bytes.fromhex("8107")
    # T:234-237: the point is not within the synced fragment's bounds
    assert not rec.candidate.within_fragment_bounds(result.point)


async def test_most_recent_intersection_advances_and_moves_back() -> None:
    """``checkValid`` advances it over our own headers (C:1941-1950); a rollback to a
    point on ourFrag makes that point the intersection, and a rollback to a point
    off ourFrag leaves it unchanged (``rollBackward``, C:1593-1606).
    """
    c = chain(10)
    db = FakeDb(c, k=6)
    ch = Channel()
    cfg = cfg_env(security_param=6, chain_db_view=db.view(), read_header=read_th)
    client = csc._Client(cfg, Recorder().env(), None)  # type: ignore[arg-type]
    uis = csc.UnknownIntersectionState(fragment(c, 6), history(c, 6), 0)
    step = client._intersect_found(pt(c[5]), tip_of(c), uis)
    kis = step.kis
    assert kis.most_recent_intersection == pt(c[5])
    kis = client._check_valid(c[6], 0, tip_of(c), kis, None)  # our successor of c[5]
    assert kis.most_recent_intersection == pt(c[6])
    other = TH(slot=c[7].slot, block_no=7, hash=b"\x77" * 32)
    kis = client._check_valid(other, 0, tip_of(c), kis, None)  # not ours: unchanged
    assert kis.most_recent_intersection == pt(c[6])
    other2 = TH(slot=c[8].slot, block_no=8, hash=b"\x78" * 32)
    kis = client._check_valid(other2, 0, tip_of(c), kis, None)
    assert kis.most_recent_intersection == pt(c[6])
    # rollBackward (C:1593-1606): a rollback point not within ourFrag's bounds
    # leaves the intersection where it was (it was already before the point) ...
    step = await client._roll_backward(kis, pt(other), tip_of(c))
    kis = step.kis
    assert fragment_points(kis.their_frag)[-1] == pt(other)
    assert not kis.our_frag.within_fragment_bounds(pt(other))
    assert kis.most_recent_intersection == pt(c[6])
    # ... and a rollback point on ourFrag becomes the new intersection.
    step = await client._roll_backward(kis, pt(c[5]), tip_of(c))
    kis = step.kis
    assert kis.their_frag.head_point() == pt(c[5])
    assert kis.most_recent_intersection == pt(c[5])
    assert csc.check_known_intersection_invariants(kis) is None
    del ch


async def test_our_chain_moving_trims_the_candidate() -> None:
    """``intersectsWithCurrentChain``: trim theirFrag to ourFrag's new anchor (C:959-993)."""
    c = chain(12)
    db = FakeDb(c[:8], k=4)
    cfg = cfg_env(security_param=4, chain_db_view=db.view(), read_header=read_th)
    client = csc._Client(cfg, Recorder().env(), None)  # type: ignore[arg-type]
    uis = csc.UnknownIntersectionState(fragment(c[:8], 4), history(c[:8], 4), 0)
    kis = client._intersect_found(pt(c[7]), tip_of(c), uis).kis
    for h in c[8:11]:
        kis = client._check_valid(h, 0, tip_of(c), kis, None)
    same = client._intersects_with_current_chain(kis)
    assert isinstance(same, csc.StillIntersects) and same.kis is kis  # noChange
    db.chain = c[:10]  # we adopted two of their headers
    r = client._intersects_with_current_chain(kis)
    assert isinstance(r, csc.StillIntersects)
    assert r.kis.their_frag.anchor_point() == fragment(c[:10], 4).anchor_point()
    assert r.kis.most_recent_intersection == pt(c[9])
    assert len(r.kis.their_header_state_history.states) == r.kis.their_frag.length()
    db.chain = chain(8, "x")  # a different chain altogether
    assert isinstance(client._intersects_with_current_chain(kis), csc.NoLongerIntersects)


async def test_no_longer_intersecting_restarts_find_intersection() -> None:
    """``NoLongerIntersects`` on a roll forward: drain, then ``findIntersectionTop``
    with ``NoMoreIntersection`` (C:1505-1514); not found ends the client (T:225-233).
    """
    c = chain(10)
    db = FakeDb(c[:6], k=4)
    server = Server(c)
    rec = Recorder()

    class Switching(UnvalidatedHeaderChecks):
        async def check_time(self, kis, arrival, slot, iwcc, tracer):  # type: ignore[no-untyped-def]
            if slot >= c[8].slot:
                db.chain = chain(5, "x")  # our selection jumped to an unrelated chain
            return await super().check_time(kis, arrival, slot, iwcc, tracer)

    result, ch = await run_client(db, server, rec, header_checks=Switching())
    assert result == csc.NoMoreIntersection(tip_of(db.chain), tip_of(c))
    finds = [m for m in ch.log if m[:2] == b"\x82\x04"]
    assert len(finds) == 2  # the second from the new current chain
    new = db.chain
    # k = 4: the last four headers and the anchor, new[0] (offsets [0,1,2,3,4])
    assert finds[1] == _find_intersect_bytes(
        [pt(new[-1]), pt(new[-2]), pt(new[-3]), pt(new[-4]), pt(new[0])]
    )


# ---------------------------------------------------------------------------
# Idling and LoP (C:1401-1411, 1454-1473, 1972-1997)
# ---------------------------------------------------------------------------


async def test_await_reply_sets_idling_and_roll_forward_clears_it() -> None:
    c = chain(6)
    db = FakeDb(c[:6], k=4)
    server = Server(c)
    rec = Recorder()
    ch = Channel()
    cfg = cfg_env(security_param=4, chain_db_view=db.view(), read_header=read_th)
    srv = asyncio.create_task(server.run(ch))
    task = asyncio.create_task(csc.chain_sync_client(cfg, rec.env(), ch))
    for _ in range(200):
        await asyncio.sleep(0.01)
        if rec.idling:
            break
    assert rec.idling  # MsgAwaitReply: idlingStart
    seen = len(rec.idle_events)
    server.switch(chain(1, base=c))
    for _ in range(200):
        await asyncio.sleep(0.01)
        if rec.candidate.head_point() == pt(server.chain[-1]):
            break
    # the roll forward: idlingStop; then at the tip again, MsgAwaitReply: idlingStart
    assert rec.idle_events[seen:][:1] == [False]
    assert rec.candidate.head_point() == pt(server.chain[-1])
    task.cancel()
    srv.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_check_lop_tracks_best_block_number() -> None:
    c = chain(6)
    traces: list[object] = []
    tokens: list[int] = []
    cfg = cfg_env(security_param=4, chain_db_view=FakeDb(c, 4).view(), tracer=traces.append)
    dyn = csc.DynamicEnv(
        set_candidate=lambda _f: None,
        set_latest_slot=lambda _s: None,
        lop_bucket=csc.LoPBucket(lb_grant_token=lambda: tokens.append(1)),
    )
    client = csc._Client(cfg, dyn, None)  # type: ignore[arg-type]
    kis = csc.KnownIntersectionState(ORIGIN, fragment([], 4), fragment([], 4), history([], 4), 3)
    kis2 = client._check_lop(c[5], kis)  # 5 > 3: a token, new best
    assert kis2.k_best_block_no == 5 and tokens == [1]
    kis3 = client._check_lop(c[2], kis2)  # 2 <= 5: nothing
    assert kis3 is kis2 and tokens == [1]
    assert [t.gave for t in traces if isinstance(t, csc.TraceGaveLoPToken)] == [True, False]


# ---------------------------------------------------------------------------
# Pipelining (C:1386-1443, the 200/300 marks)
# ---------------------------------------------------------------------------


class SlowServer(Server):
    """Answers requests only in batches, so the client's pipeline fills."""

    async def run(self, ch: Channel) -> None:  # type: ignore[override]
        pending = 0
        while True:
            try:
                raw = await asyncio.wait_for(ch.sent.get(), 0.05)
            except TimeoutError:
                for _ in range(pending):
                    await self._next(ch)
                pending = 0
                continue
            msg = decode_client_message(raw)
            if isinstance(msg, MsgDone):
                self.done = True
                return
            if isinstance(msg, MsgFindIntersect):
                self.pointer = []
                await ch.inbox.put(encode_intersect_found(ORIGIN, self._tip()))
                continue
            self.requests += 1
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
            pending += 1


class WireCount(Channel):
    """Requests in flight on the wire, as a capture would count them: requests
    sent minus complete replies read, sampled before each request.
    """

    def __init__(self) -> None:
        super().__init__()
        self.out = 0
        self.at_send: list[int] = []

    async def send(self, payload: bytes) -> None:
        if payload == b"\x81\x00":  # MsgRequestNext
            self.at_send.append(self.out)
            self.out += 1
        await super().send(payload)

    async def recv(self) -> bytes:
        payload = await super().recv()
        if payload[:2] in (b"\x83\x02", b"\x83\x03"):  # MsgRollForward, MsgRollBackward
            self.out -= 1
        return payload


async def test_pipelining_never_exceeds_the_high_mark() -> None:
    """At most 300 in flight; after 300, collect to 200 before pipelining again."""
    c = chain(1200)
    db = FakeDb([], k=10)
    server = SlowServer(c)
    rec = Recorder(until_tip(server))
    ch = WireCount()
    cfg = cfg_env(security_param=10, chain_db_view=db.view(), read_header=read_th)
    srv = asyncio.create_task(server.run(ch))
    result = await asyncio.wait_for(csc.chain_sync_client(cfg, rec.env(), ch), 60)
    srv.cancel()
    assert result == csc.AskedToTerminate()
    assert server.max_in_flight == 300
    assert max(ch.at_send) == 299  # the 300th request is the last before collecting
    i = ch.at_send.index(299)
    assert ch.at_send[i + 1] <= 200  # goHigh collects down to the low mark first
    assert rec.candidate.head_point() == pt(c[-1])


def _roll_forward_bytes(h: TH, tip: Tip) -> bytes:
    return b"\x83\x02" + enc_th(h) + encode_tip(tip)


async def test_collect_or_pipeline_collects_a_reply_already_queued() -> None:
    """``CollectOrPipeline`` with a reply queued: the reply is handled, nothing more is sent.

    ``requestNext`` answers ``(Succ n', CollectOrPipeline)`` with
    ``CollectResponse (Just (SendMsgRequestNextPipelined ...)) (handleNext ...)``
    (C:1426-1439); the driver polls the collect queue with ``tryReadTQueue``
    and runs ``handleNext`` on a queued reply, the pipelined request only
    when nothing is there (typed-protocols Driver.hs:315-322). With one
    request out, the candidate at block 3 and their tip at block 9,
    ``goLow`` decides ``CollectOrPipeline`` (``At 3 + 1 < At 9``, ``1 < 300``;
    ouroboros-network ChainSync/PipelineDecision.hs:193-205).
    """
    c = chain(10)
    db = FakeDb(c[:4], k=4)  # ourFrag c[0..3], anchored at genesis
    their_tip = tip_of(c)
    ch = Channel()
    runner: ProtocolRunner[ChainSyncState] = ProtocolRunner(
        role=PeerRole.Initiator,
        protocol=ChainSyncProtocol(),
        codec=csc.ChainSyncClientCodec(read_th),
        channel=ch,
    )
    cfg = cfg_env(security_param=4, chain_db_view=db.view(), read_header=read_th)
    client = csc._Client(cfg, Recorder().env(), runner)
    try:
        await runner.send_message(CsMsgFindIntersect([pt(c[3])]))
        await ch.inbox.put(encode_intersect_found(pt(c[3]), their_tip))
        await runner.recv_message()
        uis = csc.UnknownIntersectionState(fragment(c[:4], 4), history(c[:4], 4), 0)
        kis = client._intersect_found(pt(c[3]), their_tip, uis).kis
        # One request out, its reply read by the receiver and queued for collection.
        await runner.send_pipelined(CsMsgRequestNext())
        await ch.inbox.put(_roll_forward_bytes(c[4], their_tip))
        for _ in range(1000):
            if runner._results:
                break
            await asyncio.sleep(0)
        assert runner._results, "the receiver did not queue the reply"
        mk = csc.default_mk_pipeline_decision()
        decision, _ = run_pipeline_decision(mk, runner.outstanding, 3, 9)
        assert decision is PipelineDecision.COLLECT_OR_PIPELINE
        sent = len(ch.log)
        msg, _mk = await asyncio.wait_for(client._request_next(kis, mk, their_tip), 10)
        assert isinstance(msg, CsMsgRollForward) and msg.header == c[4]
        assert len(ch.log) == sent  # no further MsgRequestNext pipelined
        assert runner.outstanding == 0
    finally:
        await runner.aclose()


class EventChannel(Channel):
    """A channel that logs sends and receives in one ordered list."""

    def __init__(self) -> None:
        super().__init__()
        self.events: list[tuple[str, bytes]] = []

    async def send(self, payload: bytes) -> None:
        self.events.append(("send", payload))
        await super().send(payload)

    async def recv(self) -> bytes:
        payload = await super().recv()
        self.events.append(("recv", payload))
        return payload


def _drain_setup(
    control: Any = None,
) -> tuple[list[TH], FakeDb, EventChannel, Recorder, list[object], csc.ConfigEnv, Tip]:
    c = chain(12)
    db = FakeDb(c[:8], k=4)  # ourFrag c[4..7], anchored at c[3]
    ch = EventChannel()
    rec = Recorder(control)
    traces: list[object] = []
    # low 1, high 3: Pipeline, CollectOrPipeline, CollectOrPipeline (nothing is
    # queued: the peer has not answered), then Collect at 3 out
    # (PipelineDecision.hs:181-205).
    cfg = cfg_env(
        security_param=4,
        chain_db_view=db.view(),
        read_header=read_th,
        mk_pipeline_decision0=pipeline_decision_low_high_mark(1, 3),
        tracer=traces.append,
    )
    return c, db, ch, rec, traces, cfg, Tip(Point(999, b"\x09" * 32), 50)


async def _three_requests(ch: EventChannel, c: list[TH], their_tip: Tip) -> None:
    raw = await ch.sent.get()
    assert isinstance(decode_client_message(raw), MsgFindIntersect)
    await ch.inbox.put(encode_intersect_found(pt(c[7]), their_tip))
    for _ in range(3):
        assert isinstance(decode_client_message(await ch.sent.get()), MsgRequestNext)


def _assert_drained_then_done(ch: EventChannel, traces: list[object], recvs: int) -> None:
    """Two replies drained (``TraceDrainingThePipe`` 2, 1, 0) and read before ``MsgDone``.

    ``drainThePipe n`` issues ``CollectResponse Nothing`` once per outstanding
    request, dropping each reply, and continues with ``terminate`` (``SendMsgDone``)
    only at ``Zero`` (C:901-905, 912-935): ``Done`` needs no reply outstanding
    (typed-protocols Peer.hs:173-178).
    """
    assert [t.n for t in traces if isinstance(t, csc.TraceDrainingThePipe)] == [2, 1, 0]
    sends = [p for kind, p in ch.events if kind == "send"]
    assert sends.count(b"\x81\x00") == 3  # no request sent while draining
    assert sends.count(bytes.fromhex("8107")) == 1
    assert sends[-1] == bytes.fromhex("8107")  # MsgDone last
    done_at = ch.events.index(("send", bytes.fromhex("8107")))
    # every message the peer sent was read before MsgDone
    assert sum(kind == "recv" for kind, _ in ch.events[:done_at]) == recvs
    assert all(kind != "recv" for kind, _ in ch.events[done_at:])


async def test_rolled_back_past_intersection_drains_the_pipe_first() -> None:
    """``RolledBackPastIntersection`` with two requests out: ``terminateAfterDrain n``
    (C:1552-1582) collects both replies before ``MsgDone``.
    """
    c, db, ch, rec, traces, cfg, their_tip = _drain_setup()
    fork = chain(3, "b", base=c[:2])

    async def peer() -> None:
        await _three_requests(ch, c, their_tip)
        # c[1] is before ourFrag's anchor c[3]: attemptRollback fails.
        await ch.inbox.put(encode_roll_backward(pt(c[1]), their_tip))
        await asyncio.sleep(0.05)  # a client that does not drain sends MsgDone now
        await ch.inbox.put(_roll_forward_bytes(fork[2], their_tip))
        await asyncio.sleep(0.02)
        await ch.inbox.put(_roll_forward_bytes(fork[3], their_tip))
        assert decode_client_message(await ch.sent.get()) == MsgDone()

    srv = asyncio.create_task(peer())
    result = await asyncio.wait_for(csc.chain_sync_client(cfg, rec.env(), ch), 10)
    await asyncio.wait_for(srv, 5)
    assert result == csc.RolledBackPastIntersection(pt(c[1]), tip_of(c[:8]), their_tip)
    _assert_drained_then_done(ch, traces, recvs=4)  # MsgIntersectFound and three replies
    # the drained replies are dropped: the candidate is still the first one
    assert rec.candidates[-1].head_point() == pt(c[7])
    assert isinstance(traces[-1], csc.TraceTermination)


async def test_asked_to_terminate_drains_the_pipe_first() -> None:
    """``Terminate`` at ``nextStep`` with two requests out: ``terminateAfterDrain n
    AskedToTerminate`` (C:1258-1261) collects both, one of them ``MsgAwaitReply``
    then ``MsgRollForward``, before ``MsgDone``; the drained headers are dropped
    (``recvMsgRollForward = \\_hdr _tip -> go n' s``, C:932).
    """
    target = pt(chain(12)[8])  # c[8] of _drain_setup's chain

    def control(rec: Recorder) -> csc.ControlMessage:
        if rec.candidate is not None and rec.candidate.head_point() == target:
            return csc.ControlMessage.TERMINATE
        return csc.ControlMessage.CONTINUE

    c, db, ch, rec, traces, cfg, their_tip = _drain_setup(control)

    async def peer() -> None:
        await _three_requests(ch, c, their_tip)
        await ch.inbox.put(_roll_forward_bytes(c[8], their_tip))
        await asyncio.sleep(0.05)
        await ch.inbox.put(_roll_forward_bytes(c[9], their_tip))
        await ch.inbox.put(encode_await_reply())
        await asyncio.sleep(0.02)
        await ch.inbox.put(_roll_forward_bytes(c[10], their_tip))
        assert decode_client_message(await ch.sent.get()) == MsgDone()

    srv = asyncio.create_task(peer())
    result = await asyncio.wait_for(csc.chain_sync_client(cfg, rec.env(), ch), 10)
    await asyncio.wait_for(srv, 5)
    assert result == csc.AskedToTerminate()
    # MsgIntersectFound, three replies and a MsgAwaitReply
    _assert_drained_then_done(ch, traces, recvs=5)
    assert rec.candidate.head_point() == pt(c[8])  # c[9], c[10] never reach the candidate


# ---------------------------------------------------------------------------
# Invariants and helpers (C:691-756, 1164-1191, 2067-2082)
# ---------------------------------------------------------------------------


def _kis(c: list[TH], k: int) -> csc.KnownIntersectionState:
    f = fragment(c, k)
    return csc.KnownIntersectionState(
        f.head_point(), f, csc.with_time(f, history(c, k)), history(c, k), 0
    )


def test_known_intersection_invariants_hold() -> None:
    assert csc.check_known_intersection_invariants(_kis(chain(8), 4)) is None


def test_invariant_history_tips_must_match_candidate() -> None:
    c = chain(8)
    kis = _kis(c, 4)
    bad = csc.KnownIntersectionState(
        kis.most_recent_intersection, kis.our_frag, kis.their_frag, history(c[:7], 3), 0
    )
    assert "theirHeaderStateHistory" in csc.check_known_intersection_invariants(bad)


def test_invariant_anchors_must_match() -> None:
    c = chain(8)
    kis = _kis(c, 4)
    bad = csc.KnownIntersectionState(
        kis.most_recent_intersection,
        fragment(c, 5),
        kis.their_frag,
        kis.their_header_state_history,
        0,
    )
    assert "different anchor points" in csc.check_known_intersection_invariants(bad)


def test_invariant_most_recent_intersection() -> None:
    c = chain(8)
    kis = _kis(c, 4)
    bad = csc.KnownIntersectionState(
        pt(c[5]), kis.our_frag, kis.their_frag, kis.their_header_state_history, 0
    )
    assert "mostRecentIntersection" in csc.check_known_intersection_invariants(bad)
    with pytest.raises(AssertionError):
        csc.assert_known_intersection_invariants(bad)


def test_assertions_off_skips_the_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(csc, "ASSERTIONS", False)
    c = chain(8)
    kis = _kis(c, 4)
    bad = csc.KnownIntersectionState(
        pt(c[5]), kis.our_frag, kis.their_frag, kis.their_header_state_history, 0
    )
    assert csc.assert_known_intersection_invariants(bad) is bad


def test_with_time_length_mismatch_is_an_assertion() -> None:
    c = chain(8)
    with pytest.raises(AssertionError, match="different lengths"):
        csc.with_time(fragment(c, 4), history(c, 3))


def test_attempt_rollback_branches() -> None:
    c = chain(8)
    f, h = csc.with_time(fragment(c, 4), history(c, 4)), history(c, 4)
    frag2, hist2, oldest = csc.attempt_rollback(pt(c[5]), f, h)
    assert frag2.head_point() == pt(c[5])
    assert len(hist2.states) == 2
    assert oldest == _state(c[6])  # the oldest state rewound
    same = csc.attempt_rollback(pt(c[7]), f, h)
    assert same is not None and same[2] is None  # nothing rewound
    assert csc.attempt_rollback(pt(c[2]), f, h) is None  # past the anchor: AF.rollback fails
    # a history that cannot rewind to a point the fragment holds
    assert csc.attempt_rollback(pt(c[5]), f, history(chain(8, "q"), 4)) is None


def test_our_tip_from_chain() -> None:
    c = chain(5)
    assert csc.our_tip_from_chain(fragment(c, 3)) == tip_of(c)
    assert csc.our_tip_from_chain(fragment([], 3)) == Tip(ORIGIN, 0)


# ---------------------------------------------------------------------------
# bracketChainSyncClient and the handle collection
# ---------------------------------------------------------------------------


def _bracket(handles: Any, peer: object, get_gsm_state: Any = None) -> Any:
    """``bracketChainSyncClient`` over a ChainDB with no invalid blocks, pipelining on."""
    from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import (
        DiffusionPipeliningSupport,
    )
    from vibe.cardano.network.blockfetch.consensus_interface import initial_with_fingerprint

    view = csc.ChainDbView(
        get_current_chain=lambda: fragment([], 4),
        get_header_state_history=lambda: history([], 4),
        get_is_invalid_block=lambda: initial_with_fingerprint(lambda _h: None),
    )
    return csc.bracket_chain_sync_client(
        handles,
        peer,
        tracer=lambda _e: None,
        chain_db_view=view,
        get_gsm_state=(lambda _tx: GsmState.PRE_SYNCING)
        if get_gsm_state is None
        else get_gsm_state,
        version=None,
        pipelining=DiffusionPipeliningSupport.DIFFUSION_PIPELINING_ON,
    )


async def test_bracket_registers_and_removes_the_handle() -> None:
    handles = new_chain_sync_client_handle_collection()
    async with _bracket(handles, "peer-a") as view:
        m = atomically(handles.cschc_map)
        h = m["peer-a"]
        st = h.csch_state.value
        assert st.cs_candidate.null() and st.cs_candidate.anchor_point() == ORIGIN  # C:404-410
        assert st.cs_latest_slot is None and st.cs_idling is False
        assert h.csch_jumping.value == Disengaged(DisengagedInitState.DISENGAGED_DONE)
        assert h.csch_jump_info.value is None
        c = chain(3)
        view.csv_set_candidate(fragment(c, 3))
        view.csv_set_latest_slot(5)
        view.csv_idling.idling_start()
        st = h.csch_state.value
        assert st.cs_candidate.head_point() == pt(c[-1])
        assert st.cs_latest_slot == 5 and st.cs_idling
    assert atomically(handles.cschc_map) == {}
    assert atomically(handles.cschc_seq) == ()


async def test_bracket_reads_the_gsm_state_in_the_insert_transaction() -> None:
    """``insertHandle = atomicallyWithMonotonicTime $ \\time -> do gsmState <- getGsmState; ...``
    (C:430-433): the kernel's ``getGsmState`` is read once, in the transaction that adds the
    handle. The handle's ``cschOnGsmStateChanged`` is ``updateLopBucketConfig lopBucket``
    (C:425), which takes a ``GsmState`` and a ``Time`` and, with the LoP bucket disabled
    (``dummyConfig``, C:495), changes nothing.
    """
    handles = new_chain_sync_client_handle_collection()
    var = TVar(GsmState.CAUGHT_UP)
    reads: list[tuple[GsmState, bool]] = []

    def get_gsm_state(tx: Any) -> GsmState:
        state: GsmState = tx.read(var)
        reads.append((state, "peer-g" in handles.cschc_map(tx)))
        return state

    async with _bracket(handles, "peer-g", get_gsm_state):
        assert reads == [(GsmState.CAUGHT_UP, False)]
        h = atomically(handles.cschc_map)["peer-g"]
        before = h.csch_state.value
        for st in GsmState:
            atomically(lambda tx, st=st: h.csch_on_gsm_state_changed(tx, st, 123))
        assert h.csch_state.value is before
    assert reads == [(GsmState.CAUGHT_UP, False)]  # only at startup (C:356-357)


async def test_bracket_removes_the_handle_on_failure_and_gdd_kill_raises() -> None:
    handles = new_chain_sync_client_handle_collection()

    async def body() -> None:
        async with _bracket(handles, "p"):
            atomically(handles.cschc_map)["p"].csch_gdd_kill()
            await asyncio.sleep(10)

    with pytest.raises(csc.DensityTooLow):
        await asyncio.create_task(body())
    assert atomically(handles.cschc_map) == {}


def _handle() -> ChainSyncClientHandle:
    return ChainSyncClientHandle(
        lambda: None, lambda _t, _g, _x: None, TVar(None), TVar(None), TVar(None)
    )


def test_handle_collection_add_remove_rotate() -> None:
    hs = new_chain_sync_client_handle_collection()
    a, b, c = _handle(), _handle(), _handle()
    for p, h in (("a", a), ("b", b), ("c", c)):
        atomically(lambda tx, p=p, h=h: hs.cschc_add_handle(tx, p, h))
    assert [p for p, _ in atomically(hs.cschc_seq)] == ["a", "b", "c"]
    atomically(lambda tx: hs.cschc_rotate_handle(tx, "a"))  # to the end (State.hs:167-170)
    assert [p for p, _ in atomically(hs.cschc_seq)] == ["b", "c", "a"]
    atomically(lambda tx: hs.cschc_rotate_handle(tx, "zz"))  # absent: unchanged
    assert [p for p, _ in atomically(hs.cschc_seq)] == ["b", "c", "a"]
    atomically(lambda tx: hs.cschc_remove_handle(tx, "c"))
    assert [p for p, _ in atomically(hs.cschc_seq)] == ["b", "a"]
    assert set(atomically(hs.cschc_map)) == {"a", "b"}
    atomically(hs.cschc_remove_all_handles)
    assert atomically(hs.cschc_seq) == () and atomically(hs.cschc_map) == {}


# ---------------------------------------------------------------------------
# Headers: the strict NS codec over Haskell's bytes (SER-M1)
# ---------------------------------------------------------------------------


@pytest.fixture
def shelley_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Register the Shelley-based strict header decoders, as the golden adapter does."""
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.protocol.praos.header import decode_header
    from vibe.cardano.protocol.tpraos.header import decode_bheader
    from vibe.cardano.serialization import cardano_block as cb

    monkeypatch.setattr(cb, "_HEADER_DECODERS", dict(cb._DEFAULT_HEADER_DECODERS))
    for era in (CardanoEra.SHELLEY, CardanoEra.ALLEGRA, CardanoEra.MARY, CardanoEra.ALONZO):
        cb.register_header_decoder(era, lambda d, _c: decode_bheader(d))
    for era in (CardanoEra.BABBAGE, CardanoEra.CONWAY):
        cb.register_header_decoder(era, lambda d, _c: decode_header(d))


needs_goldens = pytest.mark.skipif(
    not (N2N_GOLDEN / "Header_Conway").exists(), reason="vendor/ouroboros-consensus goldens absent"
)


@needs_goldens
@pytest.mark.parametrize(
    ("name", "era"), [("Header_Babbage", 5), ("Header_Conway", 6), ("Header_Shelley", 1)]
)
def test_roll_forward_header_is_the_ns_header_with_its_bytes(
    shelley_headers: None, name: str, era: int
) -> None:
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.serialization import cardano_block as cb

    golden = (N2N_GOLDEN / name).read_bytes()
    tip = Tip(Point(42, b"\x05" * 32), 7)
    msg = csc.ChainSyncClientCodec().decode(b"\x83\x02" + golden + encode_tip(tip))
    assert isinstance(msg, CsMsgRollForward)
    assert msg.tip == tip
    hdr = msg.header
    assert hdr.era_index == era  # the NS index of CardanoEras, not a disk tag
    ser = decode_full(0, "SerialisedHeader", cb.decode_serialised_header, golden)
    raw = hdr.header.shelley_header_raw
    assert raw.memo.original_bytes == ser.raw  # the original bytes, kept
    f = hdr.get_header_fields()
    assert f.hash == hashlib.blake2b(ser.raw, digest_size=32).digest()
    assert (f.slot, f.block_no) == (raw.body.slot_no, raw.body.block_no)


@needs_goldens
def test_malformed_header_fails_the_receive(shelley_headers: None) -> None:
    golden = bytearray((N2N_GOLDEN / "Header_Conway").read_bytes())
    golden[1] = 0x09  # NS index 9: no such era
    with pytest.raises(Exception) as ei:
        csc.ChainSyncClientCodec().decode(b"\x83\x02" + bytes(golden) + encode_tip(Tip(ORIGIN, 0)))
    assert "codec" in type(ei.value).__name__.lower() or "decod" in type(ei.value).__name__.lower()


@needs_goldens
async def test_malformed_header_tears_the_client_down(shelley_headers: None) -> None:
    """A header the codec rejects is a ``DecoderFailure`` from the driver: the
    connection goes down, the header is never kept (SER-M1).
    """
    golden = (N2N_GOLDEN / "Header_Conway").read_bytes()
    inner = cbor2.loads(golden)[1].value  # the tag-24 contents: the header's bytes
    at = golden.index(inner)
    assert golden[at] == 0x82  # [header body, KES signature]
    bad = golden[:at] + b"\x83" + golden[at + 1 :]  # a 3-item header: the era decoder fails
    ch = Channel()
    db = FakeDb([], k=4)
    cfg = cfg_env(security_param=4, chain_db_view=db.view())

    async def server() -> None:
        await ch.sent.get()
        await ch.inbox.put(encode_intersect_found(ORIGIN, Tip(Point(9, b"\x01" * 32), 1)))
        await ch.sent.get()
        await ch.inbox.put(b"\x83\x02" + bad + encode_tip(Tip(Point(9, b"\x01" * 32), 1)))

    srv = asyncio.create_task(server())
    with pytest.raises(DecoderFailure):
        await asyncio.wait_for(csc.chain_sync_client(cfg, Recorder().env(), ch), 10)
    srv.cancel()


async def test_time_limits_argument_is_what_the_driver_enforces() -> None:
    """The client runs under the limits it is given: ``chainSyncTimeouts peerTrustable``
    of ``mkApps`` (ouroboros-consensus ``Network/NodeToNode.hs:785-787``, :840), not
    a fixed ``timeLimitsChainSync``. A server that never answers ``MsgFindIntersect``
    ends the client with ``ExceededTimeLimit`` in ``StIntersect`` after the given 0.2 s,
    well before ``timeLimitsChainSync``'s ``shortWait`` (10 s) there.
    """
    asked: list[object] = []

    def limit(token: object, rnd: Any) -> tuple[float | None, Any]:
        asked.append(token)
        return 0.2, rnd

    ch = Channel()
    cfg = cfg_env(security_param=4, chain_db_view=FakeDb([], k=4).view())
    limits = ProtocolTimeLimitsWithRnd(time_limit_for_state_with_rnd=limit)
    with pytest.raises(ExceededTimeLimit):
        await asyncio.wait_for(
            csc.chain_sync_client(cfg, Recorder().env(), ch, time_limits=limits), 5
        )
    assert asked == [ChainSyncStateToken.StIntersect]
    assert ch.sent.qsize() == 1  # the MsgFindIntersect, never answered


def test_codec_rejects_a_client_message() -> None:
    with pytest.raises(Exception):
        csc.ChainSyncClientCodec(read_th).decode(bytes.fromhex("8100"))
