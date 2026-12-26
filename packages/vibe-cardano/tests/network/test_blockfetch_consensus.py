"""The block-fetch client as consensus runs it: ``prop_blockFetch``'s client half (m7.7.9b).

Haskell's ``prop_blockFetch`` (ouroboros-consensus
``ouroboros-consensus/test/consensus-test/Test/Consensus/MiniProtocol/BlockFetch/Client.hs:111-131``)
runs one ``blockFetchClient`` per peer (:189) under the fetch logic, lets the
logical clock run out, writes ``Terminate`` to the control message (:263),
and checks, per client: no exception (``noException``), and blocks fetched
(``all (> 0)`` in the Praos modes, ``any (> 0)`` under Genesis). The fetch
logic that posts the requests is m7.7.12a's (its end-to-end run is
``test_blockfetch_logic.py``); here the requests are posted with
``addNewFetchRequest`` as the logic does (ClientState.hs:484-538), and the
same properties are checked on the client:

* the client returns normally once ``Terminate`` is written, after the
  replies in flight are in, and sends ``MsgClientDone`` last;
* it fetched blocks, in chain order, each through ``addFetchedBlock``;
* requests posted while a batch streams are taken and fetched (the logic
  posts again as blocks arrive);
* touching requests posted before the client takes them become one range
  (the ``FetchRequest`` semigroup, ClientState.hs:348-354), so a block is
  never asked for twice.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest

from vibe.cardano.network.anchored_fragment import Anchor, AnchoredFragment, AnchorGenesis
from vibe.cardano.network.block import HeaderFields, Point, block_point
from vibe.cardano.network.blockfetch_client import block_fetch_client
from vibe.cardano.network.blockfetch_client_state import (
    CompletedFetchBatch,
    FetchClientContext,
    FetchClientPolicy,
    FetchRequest,
    SendFetchRequest,
    add_new_fetch_request,
    new_fetch_client_state_vars,
)
from vibe.cardano.network.chainsync_client import ControlMessage
from vibe.cardano.network.peer_gsv import GSV, PeerGSV

pytestmark = pytest.mark.unit


@dataclass(frozen=True, slots=True)
class Hdr:
    n: int

    def get_header_fields(self) -> HeaderFields:
        return HeaderFields(slot=self.n, block_no=self.n, hash=self.n.to_bytes(32, "big"))


@dataclass(frozen=True, slots=True)
class Blk:
    header: Hdr

    def get_header_fields(self) -> HeaderFields:
        return self.header.get_header_fields()


CHAIN = [Hdr(i) for i in range(1, 9)]
GSV_ = PeerGSV(0, GSV(10**10, 2 * 10**6, 0), GSV(10**10, 2 * 10**6, 0))


def frag(lo: int, hi: int) -> AnchoredFragment[Hdr]:
    if lo == 1:
        anchor: Any = AnchorGenesis()
    else:
        prev = CHAIN[lo - 2].get_header_fields()
        anchor = Anchor(slot=prev.slot, hash=prev.hash, block_no=prev.block_no)
    return AnchoredFragment.from_oldest_first(anchor, CHAIN[lo - 1 : hi])


class Peer:
    """A peer that serves ``CHAIN`` honestly and records the client's messages."""

    def __init__(self) -> None:
        self.to_client: asyncio.Queue[bytes] = asyncio.Queue()
        self.from_client: asyncio.Queue[bytes] = asyncio.Queue()
        self.log: list[bytes] = []
        self.ranges: list[tuple[int, int]] = []

    async def send(self, payload: bytes) -> None:
        self.log.append(payload)
        await self.from_client.put(payload)

    async def recv(self) -> bytes:
        return await self.to_client.get()

    async def serve(self) -> None:
        while True:
            msg = await self.from_client.get()
            if msg == b"\x81\x01":
                return
            # [0, [slot, bytes(32)], [slot, bytes(32)]], slots below 24
            lo, hi = msg[3], msg[3 + 36]
            self.ranges.append((lo, hi))
            await self.to_client.put(b"\x81\x02")
            for n in range(lo, hi + 1):
                await self.to_client.put(b"\x82\x04" + bytes([n]))
            await self.to_client.put(b"\x81\x05")


def read_block(d: Any) -> Blk:
    return Blk(CHAIN[d.decode_word() - 1])


class Harness:
    def __init__(self) -> None:
        self.vars = new_fetch_client_state_vars()
        self.ctrl = ControlMessage.CONTINUE
        self.fetched: list[Point] = []
        self.events: list[Any] = []
        self.on_event: Any = None
        self.peer = Peer()

        async def add(p: Point, _b: Blk) -> None:
            self.fetched.append(p)

        self.policy = FetchClientPolicy(
            block_fetch_size=lambda _h: 1000,
            block_matches_header=lambda _h, b: b,
            add_fetched_block=add,
            header_forge_utc_time=lambda _h: datetime(2026, 1, 1, tzinfo=UTC),
        )

    def tracer(self, e: Any) -> None:
        self.events.append(e)
        if self.on_event is not None:
            self.on_event(e)

    def post(self, *fragments: AnchoredFragment[Hdr]) -> None:
        add_new_fetch_request(
            self.tracer, lambda _h: 1000, FetchRequest(fragments), GSV_, self.vars
        )

    async def run_until(self, done: Any) -> None:
        """Run the client; write ``Terminate`` once ``done()`` holds (the clock ran out)."""
        server = asyncio.ensure_future(self.peer.serve())
        client = asyncio.ensure_future(
            block_fetch_client(
                FetchClientContext(policy=self.policy, state_vars=self.vars, tracer=self.tracer),
                self.peer,
                control_message=lambda: self.ctrl,
                read_block=read_block,
            )
        )
        for _ in range(500):
            if done():
                break
            await asyncio.sleep(0.01)
        self.ctrl = ControlMessage.TERMINATE
        await asyncio.wait_for(client, 5)  # noException: the client returns normally
        await asyncio.wait_for(server, 5)


async def test_terminate_after_fetching() -> None:
    """``noException`` and ``all (> 0)``: blocks fetched in order, ``MsgClientDone`` last."""
    h = Harness()
    h.post(frag(1, 3))
    await h.run_until(lambda: len(h.fetched) == 3)
    assert h.fetched == [block_point(CHAIN[i]) for i in range(3)]
    assert h.peer.log[-1] == b"\x81\x01"


async def test_requests_posted_while_streaming_are_fetched() -> None:
    """The logic posts more as blocks arrive; the client takes each and fetches it."""
    h = Harness()
    posted: list[bool] = []

    def more(e: Any) -> None:
        if isinstance(e, CompletedFetchBatch) and not posted:
            posted.append(True)
            h.post(frag(4, 6))

    h.on_event = more
    h.post(frag(1, 3))
    await h.run_until(lambda: len(h.fetched) == 6)
    assert h.fetched == [block_point(CHAIN[i]) for i in range(6)]
    assert h.peer.ranges == [(1, 3), (4, 6)]


async def test_touching_requests_are_one_range() -> None:
    """Two touching requests posted before the client takes them are one
    ``MsgRequestRange`` (``AF.join``), and every block is fetched once.
    """
    h = Harness()
    h.post(frag(1, 2))
    h.post(frag(3, 5))
    await h.run_until(lambda: len(h.fetched) == 5)
    assert h.peer.ranges == [(1, 5)]
    assert len(set(h.fetched)) == len(h.fetched) == 5


async def test_apart_requests_are_two_pipelined_ranges() -> None:
    """Fragments that do not touch stay two: two ranges, both sent before either
    reply is read (``YieldPipelined``, Client.hs:170-174).
    """
    h = Harness()
    h.post(frag(1, 2), frag(5, 6))
    await h.run_until(lambda: len(h.fetched) == 4)
    sends = [e for e in h.events if isinstance(e, SendFetchRequest)]
    assert len(sends) == 2
    assert h.peer.ranges == [(1, 2), (5, 6)]
