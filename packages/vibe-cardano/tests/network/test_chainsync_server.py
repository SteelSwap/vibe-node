"""The chain-sync server's mapping of follower instructions to messages (m7.7.7b).

Every expectation is consensus's ``chainSyncServerForFollower``
(ouroboros-consensus 88ae3dbc,
``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Server.hs:99-166``,
cited as ``Server.hs``) under network's ``chainSyncServerPeer``
(ouroboros-network f4bf3dd0,
``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/ChainSync/Server.hs:97-147``,
cited as ``NServer.hs``), and ``aChainSyncServer``
(``ouroboros-consensus-diffusion/.../Network/NodeToNode.hs:858-883``):

* ``handleRequestNext`` (Server.hs:120-142): ``followerInstruction``; on
  ``Just`` the update at once, on ``Nothing`` ``MsgAwaitReply`` and then the
  update ``followerInstructionBlocking`` gives (NServer.hs:106-111): exactly
  one ``MsgRollForward`` or ``MsgRollBackward`` follows the ``MsgAwaitReply``
  (NET-M1);
* ``sendNext`` (Server.hs:144-155): ``MsgRollForward (withoutPoint b) tip``,
  the stored component itself, never a placeholder (NET-M2), or
  ``MsgRollBackward pt tip``, with the tip read *after* the follower answered;
* ``handleFindIntersect`` (Server.hs:157-166): ``followerForward``, then
  ``MsgIntersectFound pt tip`` or ``MsgIntersectNotFound tip``;
* ``MsgDone`` returns (Server.hs:114); the follower is closed however the
  server ends (``bracket ... followerClose``, Server.hs:65-75 and
  ``chainSyncHeaderServerFollower``);
* the traces ``TraceChainSyncServerUpdate tip (point <$> update) blocking
  enclosing``, ``RisingEdge`` before and ``FallingEdge`` after the send
  (Server.hs:144-155, 172-188).

The replay of Haskell's own server bytes is
tests/conformance/network/test_chainsync_server_vectors.py.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import MIN_VERSION
from vibe.cardano.network.anchored_fragment import Anchor, AnchoredFragment
from vibe.cardano.network.block import (
    ORIGIN,
    TIP_GENESIS,
    AddBlock,
    Point,
    RollBack,
    Tip,
    encode_point,
    encode_tip,
)
from vibe.cardano.network.chainsync_codec import codec_chain_sync_serialised
from vibe.cardano.network.chainsync_protocol import (
    ChainSyncProtocol,
    byte_limits_chain_sync,
)
from vibe.cardano.network.chainsync_server import (
    BlockingType,
    Enclosing,
    TraceChainSyncServerUpdate,
    chain_sync_server_for_follower,
    run_chain_sync_headers_server,
    serialised_header_from_pair,
    serialised_header_with_point,
)
from vibe.cardano.serialization.cardano_block import (
    ByronHeaderCtxt,
    NestedCtxt,
    SerialisedHeader,
    decode_serialised_header,
    encode_serialised_header,
)
from vibe.cardano.storage.cardano_disk import CardanoNestedCtxt
from vibe.cardano.storage.chain_db.api import WithPoint
from vibe.cardano.storage.chain_db.follower import ChainType
from vibe.core.protocols.agency import PeerRole, ProtocolError
from vibe.core.protocols.limits import DecoderFailure
from vibe.core.protocols.runner import ProtocolRunner

REPO = Path(__file__).resolve().parents[4]
GOLDEN = (
    REPO
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/CardanoNodeToNodeVersion2"
)

H1 = bytes([1]) * 32
H2 = bytes([2]) * 32
P1 = Point(slot=10, hash=H1)
P2 = Point(slot=20, hash=H2)
HDR = SerialisedHeader(NestedCtxt(6), bytes.fromhex("8201820304"))


def _tip(slot: int, bno: int) -> Tip:
    return Tip(point=Point(slot=slot, hash=bytes([slot % 256]) * 32), block_number=bno)


T1 = _tip(100, 50)
T2 = _tip(200, 90)

REQUEST_NEXT = b"\x81\x00"
DONE = b"\x81\x07"
AWAIT = b"\x81\x01"


def _find(*pts: Any) -> bytes:
    if not pts:
        return b"\x82\x04\x80"
    return b"\x82\x04\x9f" + b"".join(encode_point(p) for p in pts) + b"\xff"


class FakeFollower:
    """A follower whose answers the test scripts; it records every call."""

    def __init__(
        self,
        updates: Sequence[Any] = (),
        blocking: Sequence[Any] = (),
        forward: Any = None,
        on_blocking: Any = None,
    ) -> None:
        self.updates = list(updates)
        self.blocking = list(blocking)
        self.forward = forward
        self.on_blocking = on_blocking
        self.calls: list[Any] = []
        self.closed = 0

    async def follower_instruction(self) -> Any:
        self.calls.append("instruction")
        return self.updates.pop(0) if self.updates else None

    async def follower_instruction_blocking(self) -> Any:
        self.calls.append("blocking")
        if self.on_blocking is not None:
            self.on_blocking()
        return self.blocking.pop(0)

    async def follower_forward(self, points: Sequence[Any]) -> Any:
        self.calls.append(("forward", list(points)))
        return self.forward

    async def follower_close(self) -> None:
        self.closed += 1


class Channel:
    """Feeds client messages; records what the server sends."""

    def __init__(self, inbound: Sequence[bytes]) -> None:
        self.inbound = list(inbound)
        self.sent: list[bytes] = []

    async def send(self, data: bytes) -> None:
        self.sent.append(bytes(data))

    async def recv(self) -> bytes | None:
        if not self.inbound:
            await asyncio.Event().wait()
        return self.inbound.pop(0)


def _runner(ch: Channel) -> ProtocolRunner[Any]:
    return ProtocolRunner(
        role=PeerRole.Responder,
        protocol=ChainSyncProtocol(),
        codec=codec_chain_sync_serialised(PeerRole.Responder),
        channel=ch,
    )


async def _serve(
    flr: FakeFollower, inbound: Sequence[bytes], tip: Any = lambda: T1, tracer: Any = None
) -> tuple[Channel, list[TraceChainSyncServerUpdate]]:
    ch = Channel(inbound)
    traces: list[TraceChainSyncServerUpdate] = []
    await asyncio.wait_for(
        chain_sync_server_for_follower(
            _runner(ch),
            tip,
            flr,
            tracer or traces.append,  # type: ignore[arg-type]
        ),
        5,
    )
    return ch, traces


def _wp(hdr: SerialisedHeader, p: Point) -> WithPoint[SerialisedHeader]:
    return WithPoint(without_point=hdr, point=p)


# ---------------------------------------------------------------------------
# handleRequestNext / sendNext
# ---------------------------------------------------------------------------


async def test_request_next_with_an_update_sends_it_at_once() -> None:
    flr = FakeFollower(updates=[AddBlock(_wp(HDR, P1))])
    ch, traces = await _serve(flr, [REQUEST_NEXT, DONE])
    assert ch.sent == [b"\x83\x02" + encode_serialised_header(HDR) + encode_tip(T1)]
    assert flr.calls == ["instruction"]
    assert traces == [
        TraceChainSyncServerUpdate(T1, AddBlock(P1), BlockingType.NonBlocking, e)
        for e in (Enclosing.RisingEdge, Enclosing.FallingEdge)
    ]


async def test_roll_backward_carries_the_point_and_tip() -> None:
    flr = FakeFollower(updates=[RollBack(ORIGIN)])
    ch, _ = await _serve(flr, [REQUEST_NEXT, DONE], tip=lambda: TIP_GENESIS)
    assert ch.sent == [b"\x83\x03\x80\x82\x80\x00"]


@pytest.mark.parametrize("update", [AddBlock(_wp(HDR, P2)), RollBack(P2)], ids=["fwd", "back"])
async def test_await_reply_is_followed_by_exactly_one_update(update: Any) -> None:
    """NET-M1: ``Nothing`` sends ``MsgAwaitReply``, then the blocking answer, once.

    The tip is read when the update is sent, after the follower blocked
    (Server.hs:126-142): here it moves from ``T1`` to ``T2`` while blocked.
    """
    tip = [T1]
    flr = FakeFollower(blocking=[update], on_blocking=lambda: tip.__setitem__(0, T2))
    ch, traces = await _serve(flr, [REQUEST_NEXT, DONE], tip=lambda: tip[0])
    assert ch.sent[0] == AWAIT
    assert len(ch.sent) == 2
    if isinstance(update, AddBlock):
        assert ch.sent[1] == b"\x83\x02" + encode_serialised_header(HDR) + encode_tip(T2)
        pts: Any = AddBlock(P2)
    else:
        assert ch.sent[1] == b"\x83\x03" + encode_point(P2) + encode_tip(T2)
        pts = RollBack(P2)
    assert flr.calls == ["instruction", "blocking"]
    assert [t.blocking for t in traces] == [BlockingType.Blocking] * 2
    assert traces[0] == TraceChainSyncServerUpdate(
        T2, pts, BlockingType.Blocking, Enclosing.RisingEdge
    )


async def test_successive_request_next_follow_the_follower() -> None:
    flr = FakeFollower(
        updates=[RollBack(ORIGIN), AddBlock(_wp(HDR, P1)), None],
        blocking=[AddBlock(_wp(HDR, P2))],
    )
    ch, _ = await _serve(flr, [REQUEST_NEXT, REQUEST_NEXT, REQUEST_NEXT, DONE])
    assert [m[:2] for m in ch.sent] == [b"\x83\x03", b"\x83\x02", b"\x81\x01", b"\x83\x02"]


async def test_roll_forward_payload_is_the_stored_header_bytes() -> None:
    """NET-M2: each golden ``SerialisedHeader`` goes out as Haskell wrote it, never empty."""
    for golden in sorted(GOLDEN.glob("SerialisedHeader_*")):
        raw = golden.read_bytes()
        hdr = decode_serialised_header(VersionedDecoder(raw, MIN_VERSION))
        flr = FakeFollower(updates=[AddBlock(_wp(hdr, P1))])
        ch, _ = await _serve(flr, [REQUEST_NEXT, DONE])
        assert ch.sent == [b"\x83\x02" + raw + encode_tip(T1)], golden.name


# ---------------------------------------------------------------------------
# handleFindIntersect
# ---------------------------------------------------------------------------


async def test_find_intersect_found() -> None:
    flr = FakeFollower(forward=P2)
    ch, _ = await _serve(flr, [_find(P1, P2, ORIGIN), DONE])
    assert ch.sent == [b"\x83\x05" + encode_point(P2) + encode_tip(T1)]
    assert flr.calls == [("forward", [P1, P2, ORIGIN])]


async def test_find_intersect_not_found() -> None:
    flr = FakeFollower(forward=None)
    ch, _ = await _serve(flr, [_find(), DONE], tip=lambda: TIP_GENESIS)
    assert ch.sent == [b"\x82\x06\x82\x80\x00"]
    assert flr.calls == [("forward", [])]


async def test_find_intersect_tip_is_read_after_forward() -> None:
    tip = [T1]

    class F(FakeFollower):
        async def follower_forward(self, points: Sequence[Any]) -> Any:
            tip[0] = T2
            return P1

    ch, _ = await _serve(F(), [_find(P1), DONE], tip=lambda: tip[0])
    assert ch.sent == [b"\x83\x05" + encode_point(P1) + encode_tip(T2)]


# ---------------------------------------------------------------------------
# Ending, the runner, the follower's lifetime
# ---------------------------------------------------------------------------


async def test_done_returns_without_sending() -> None:
    flr = FakeFollower()
    ch, traces = await _serve(flr, [DONE])
    assert ch.sent == [] and traces == [] and flr.calls == []


async def test_server_needs_the_responder_role() -> None:
    ch = Channel([])
    runner: ProtocolRunner[Any] = ProtocolRunner(
        role=PeerRole.Initiator,
        protocol=ChainSyncProtocol(),
        codec=codec_chain_sync_serialised(PeerRole.Initiator),
        channel=ch,
    )
    with pytest.raises(ProtocolError):
        await chain_sync_server_for_follower(runner, lambda: T1, FakeFollower())  # type: ignore[arg-type]


class FakeChainDb:
    """``getCurrentChain`` and ``newFollower`` only."""

    def __init__(self, flr: FakeFollower, tip: Anchor) -> None:
        self.flr = flr
        self.chain = AnchoredFragment.empty(tip)
        self.opened: list[Any] = []

    def get_current_chain(self) -> AnchoredFragment[Any]:
        return self.chain

    async def new_follower(self, registry: Any, chain_type: Any, component: Any) -> Any:
        self.opened.append((registry, chain_type, component))
        return self.flr


async def test_headers_server_closes_the_follower_on_done() -> None:
    flr = FakeFollower(updates=[RollBack(ORIGIN)])
    db = FakeChainDb(flr, Anchor(slot=7, hash=H1, block_no=3))
    ch = Channel([REQUEST_NEXT, DONE])
    await asyncio.wait_for(run_chain_sync_headers_server(db, ch), 5)  # type: ignore[arg-type]
    # getCurrentTip = anchorToTip . headAnchor of the current chain.
    assert ch.sent == [
        b"\x83\x03\x80" + encode_tip(Tip(point=Point(slot=7, hash=H1), block_number=3))
    ]
    assert flr.closed == 1
    ((registry, chain_type, _component),) = db.opened
    assert registry is None and chain_type is ChainType.SelectedChain


async def test_headers_server_closes_the_follower_on_a_decoder_failure() -> None:
    """A message the state does not allow ends the server (``DecoderFailure``); the follower is closed."""
    flr = FakeFollower()
    db = FakeChainDb(flr, Anchor(slot=7, hash=H1, block_no=3))
    ch = Channel([AWAIT])
    with pytest.raises(DecoderFailure):
        await asyncio.wait_for(run_chain_sync_headers_server(db, ch), 5)  # type: ignore[arg-type]
    assert flr.closed == 1 and ch.sent == []


async def test_headers_server_applies_the_byte_limits() -> None:
    """``byteLimitsChainSync``: ``smallByteLimit`` = 65535 in ``StIdle`` (Codec.hs:39-51)."""
    from vibe.cardano.network.chainsync_protocol import ChainSyncStateToken

    limit = byte_limits_chain_sync().size_limit_for_state(ChainSyncStateToken.StIdle)
    assert limit == 65535
    flr = FakeFollower()
    db = FakeChainDb(flr, Anchor(slot=7, hash=H1, block_no=3))
    big = b"\x82\x04\x9f" + encode_point(P1) * (limit // len(encode_point(P1)) + 1) + b"\xff"
    ch = Channel([big[i : i + 4096] for i in range(0, len(big), 4096)])
    with pytest.raises(Exception, match="(?i)size|limit"):
        await asyncio.wait_for(run_chain_sync_headers_server(db, ch), 5)  # type: ignore[arg-type]
    assert flr.closed == 1


# ---------------------------------------------------------------------------
# The header component (ChainDB/API.hs:762-782, Cardano/Node.hs:211-222)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tag", "size", "want"),
    [
        (0, 900, NestedCtxt(0, ByronHeaderCtxt(is_ebb=True, block_size=900))),
        (1, 901, NestedCtxt(0, ByronHeaderCtxt(is_ebb=False, block_size=901))),
        (2, 5, NestedCtxt(1)),
        (6, 5, NestedCtxt(5)),
        (7, 5, NestedCtxt(6)),
        (8, 5, NestedCtxt(7)),
    ],
)
def test_nested_ctxt_from_disk_tag(tag: int, size: int, want: NestedCtxt) -> None:
    """``reconstructHfcNestedCtxt``: tag 0/1 Byron EBB/regular with the size; ``n`` is era ``n - 1``."""
    assert serialised_header_from_pair(CardanoNestedCtxt(tag, size), b"\x80") == SerialisedHeader(
        want, b"\x80"
    )


def test_nested_ctxt_rejects_unknown_tags() -> None:
    with pytest.raises(ValueError):
        serialised_header_from_pair(CardanoNestedCtxt(9, 1), b"\x80")


def test_golden_contexts_match_the_disk_tags() -> None:
    """The goldens' contexts are the ones the disk tags give (Byron EBB 0, regular 1, Conway 7)."""
    for name, tag in (("Byron_EBB", 0), ("Byron_regular", 1), ("Shelley", 2), ("Conway", 7)):
        raw = (GOLDEN / f"SerialisedHeader_{name}").read_bytes()
        hdr = decode_serialised_header(VersionedDecoder(raw, MIN_VERSION))
        size = hdr.ctxt.byron.block_size if hdr.ctxt.byron else 0
        assert serialised_header_from_pair(CardanoNestedCtxt(tag, size), hdr.raw) == hdr


def test_serialised_header_with_point_is_a_composed_component() -> None:
    """``WithPoint <$> getSerialisedHeader <*> getPoint`` (ChainDB/API.hs:779-782)."""
    from vibe.cardano.storage.immutable_db.api import BlockComponent, GetApply, GetPure

    comp = serialised_header_with_point()
    leaves: list[Any] = []

    def walk(c: Any) -> None:
        if isinstance(c, GetApply):
            walk(c.fn)
            walk(c.arg)
        elif isinstance(c, BlockComponent):
            leaves.append(c)
        else:
            assert isinstance(c, GetPure)

    walk(comp)
    assert leaves == [
        BlockComponent.GET_NESTED_CTXT,
        BlockComponent.GET_RAW_HEADER,
        BlockComponent.GET_SLOT,
        BlockComponent.GET_HASH,
    ]
