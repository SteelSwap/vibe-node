"""vibe's local chain-sync server answers the captured 11.2.4 sessions byte for byte (m7.8.14b).

Haskell's side: a peerless cardano-node 11.2.4 on a devnet chain of 71 Conway
blocks (tip slot 1326, block 70), one N2C connection per session after a
``NodeToClientV_23`` handshake, recorded by
``infra/ledger-oracle/scripts/n2c_session_capture.py`` into
``tests/conformance/vectors/network/n2c_sessions.jsonl`` (the
``local-chain-sync`` and ``local-chain-sync-await`` sessions) with every chain
point in ``n2c_sessions.meta.json``. The node runs ``aChainSyncServer``
(ouroboros-consensus-diffusion ``Ouroboros/Consensus/Network/NodeToClient.hs:438-453``,
cited as ``NodeToClient.hs``): ``chainSyncBlocksServer`` over a
``SelectedChain`` follower of serialised blocks under ``runPeer`` with
``cChainSyncCodec``.

vibe's side: :func:`~vibe.cardano.network.node_to_client.local_chain_sync.server.run_local_chain_sync_server`
over :class:`CapturedChain`, a ChainDB rebuilt from the capture alone. Every
block a session streamed is put, exactly as the node sent it inside ``tag
24``, into a real M7 VolatileDB; every other block of the chain is a
:class:`~vibe.cardano.network.block.HeaderFields` stand-in in the in-memory
fragment, whose block no store holds, so a server that tried to send one
would fail the test. The client's bytes are fed one message at a time, and
after each one the bytes vibe sent must be the bytes 11.2.4 sent.

Caveat (a test limitation, not a divergence): the 11.2.4 node very likely held
most of the 71 blocks in its ImmutableDB, so its follower answered the deep
points from ``FollowerInImmutableDB``; here the whole chain is the in-memory
fragment anchored at genesis. ``Impl/Follower.hs`` answers both the same, and
the follower-level tests over Haskell-written preview chunks cover the
ImmutableDB path; the differential with Haskell's storage split waits for the
full-chain re-capture (m7.8.14c).
"""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cbor2
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import n2n_servers_replay as nsr  # noqa: E402

from vibe.cardano.binary.decoder import VersionedDecoder  # noqa: E402
from vibe.cardano.binary.decoding import (  # noqa: E402
    MIN_VERSION,
    DecoderErrorDeserialiseFailure,
)
from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, AnchoredFragment  # noqa: E402
from vibe.cardano.network.block import HeaderFields, Point, Tip, encode_tip  # noqa: E402
from vibe.cardano.network.chainsync_protocol import ChainSyncStateToken  # noqa: E402
from vibe.cardano.network.chainsync_server import run_chain_sync_headers_server  # noqa: E402
from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block  # noqa: E402
from vibe.cardano.storage.chain_db.follower_impl import FollowerEnv, new_follower  # noqa: E402
from vibe.cardano.storage.immutable_db.cardano_codec import CardanoImmutableCodec  # noqa: E402
from vibe.cardano.storage.immutable_db.chunks import cardano_chunk_info  # noqa: E402
from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs  # noqa: E402
from vibe.cardano.storage.immutable_db.impl import open_db as open_immutable_db  # noqa: E402
from vibe.cardano.storage.volatile_db.cardano_codec import CardanoVolatileCodec  # noqa: E402
from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs  # noqa: E402
from vibe.cardano.storage.volatile_db.impl import open_db as open_volatile_db  # noqa: E402
from vibe.cardano.testing.fakes.fs import SimHasFS  # noqa: E402
from vibe.core.protocols.agency import PeerRole  # noqa: E402
from vibe.core.protocols.limits import DecoderFailure, ExceededSizeLimit  # noqa: E402

pytestmark = [pytest.mark.conformance, pytest.mark.golden]

VECTORS = nsr.ROOT / "tests/conformance/vectors/network"
SESSIONS = VECTORS / "n2c_sessions.jsonl"
META = VECTORS / "n2c_sessions.meta.json"
PREVIEW_CHUNKS = nsr.ROOT / "packages/vibe-cardano/tests/fixtures/haskell-db/preview/immutable"
CHAIN_SYNC = 2


def _server() -> Any:
    """The module under test, imported per test so a missing entry point fails each test."""
    from vibe.cardano.network.node_to_client.local_chain_sync import server

    return server


# ---------------------------------------------------------------------------
# The captured chain
# ---------------------------------------------------------------------------


def _rows(session: str) -> list[dict[str, Any]]:
    if not SESSIONS.is_file():
        pytest.skip("n2c_sessions.jsonl not captured: run n2c_session_capture_devnet.sh")
    rows = [json.loads(x) for x in SESSIONS.read_text().splitlines() if x]
    rows = [r for r in rows if r["session"] == session]
    if not rows:
        pytest.skip(f"no {session} rows: re-run the N2C session capture")
    return rows


def _meta() -> dict[str, Any]:
    return json.loads(META.read_text())


def _roll_forward_payloads(rows: list[dict[str, Any]]) -> list[bytes]:
    """The bytes inside ``tag 24`` of every ``MsgRollForward`` the node sent, read with cbor2."""
    out = []
    for r in rows:
        if "received_hex" not in r:
            continue
        msg = cbor2.loads(bytes.fromhex(r["received_hex"]))
        if msg[0] == 2:
            assert isinstance(msg[1], cbor2.CBORTag) and msg[1].tag == 24
            out.append(bytes(msg[1].value))
    return out


def _no_unnest(_hdr: object) -> tuple[object, bytes]:
    raise AssertionError("local chain-sync reads no raw header or nested context")


@dataclass
class CapturedChain:
    """The 11.2.4 node's chain, rebuilt from the capture: a ChainDB with an empty ImmutableDB,
    a real VolatileDB holding every streamed block, and the 71-block fragment anchored at
    genesis.

    ``new_follower`` and ``get_current_chain`` are what ``aChainSyncServer`` and
    ``getCurrentTip`` call (ChainDB API.hs:207-240, :528-531); the shape is
    ``n2n_servers_replay.FixtureChainDb``'s.
    """

    env: FollowerEnv[Any, Any]
    points: list[Point]
    real: dict[int, bytes]

    def get_current_chain(self) -> AnchoredFragment[Any]:
        return self.env.chain

    def get_env(self) -> FollowerEnv[Any, Any]:
        return self.env

    async def new_follower(self, registry: Any, chain_type: Any, component: Any) -> Any:
        return await new_follower(self.env, self.get_env, registry, chain_type, component)

    @property
    def tip(self) -> Tip:
        return Tip(point=self.points[-1], block_number=len(self.points) - 1)


def captured_chain() -> CapturedChain:
    meta = _meta()
    points = [Point(slot=s, hash=bytes.fromhex(h)) for s, h in meta["chain_points"]]
    assert len(points) == meta["tip"]["block"] + 1 == 71
    assert points[-1] == Point(slot=meta["tip"]["slot"], hash=bytes.fromhex(meta["tip"]["hash"]))
    imm = open_immutable_db(
        ImmutableDbArgs(
            has_fs=SimHasFS(),
            chunk_info=cardano_chunk_info(nsr.K),
            codec_config=CardanoImmutableCodec(),
            check_integrity=lambda _b: True,
        )
    )
    vol = open_volatile_db(
        VolatileDbArgs(check_integrity=bool, codec=CardanoVolatileCodec(), has_fs=SimHasFS())
    )
    real: dict[int, bytes] = {}
    headers: dict[int, Any] = {}
    for session in ("local-chain-sync", "local-chain-sync-await"):
        for raw in _roll_forward_payloads(_rows(session)):
            block = decode_cardano_disk_block(raw)
            hdr = block.get_header()
            f = hdr.get_header_fields()
            assert points[f.block_no] == Point(slot=f.slot, hash=f.hash)
            if f.block_no not in real:
                vol.put_block(block)
                real[f.block_no] = raw
                headers[f.block_no] = hdr
    chain = [
        headers.get(i, HeaderFields(slot=p.slot, block_no=i, hash=p.hash))
        for i, p in enumerate(points)
    ]
    env: FollowerEnv[Any, Any] = FollowerEnv(
        imm, vol, _no_unnest, chain=AnchoredFragment.from_oldest_first(ANCHOR_GENESIS, chain)
    )
    return CapturedChain(env, points, real)


# ---------------------------------------------------------------------------
# The replay
# ---------------------------------------------------------------------------


async def _replay(db: CapturedChain, messages: list[bytes]) -> nsr.Replay:
    server = _server()

    async def serve(ch: nsr.ScriptChannel) -> None:
        await server.run_local_chain_sync_server(db, ch)

    return await nsr.replay(serve, messages)


def _sent_and_replies(rows: list[dict[str, Any]]) -> tuple[list[bytes], list[list[bytes]]]:
    sent = [bytes.fromhex(r["sent_hex"]) for r in rows]
    replies = [[bytes.fromhex(r["received_hex"])] if "received_hex" in r else [] for r in rows]
    return sent, replies


async def local_chain_sync_frames() -> list[bytes]:
    """Every frame vibe's server writes for the ``local-chain-sync`` session (the CDDL lane reads it)."""
    sent, _ = _sent_and_replies(_rows("local-chain-sync"))
    got = await _replay(captured_chain(), sent)
    return [frame for step in got.sent for frame in step]


async def test_vibe_answers_the_local_chain_sync_session_as_11_2_4_did() -> None:
    """All 17 replies of ``local-chain-sync``, byte for byte: ``FindIntersect []`` is
    ``IntersectNotFound`` (Follower.hs:444-458), the first ``RequestNext`` the ``FollowerInit``
    rollback to Origin (Follower.hs:105, :245-246), three blocks under ``tag 24``, a bogus point
    leaves the follower, ``[tip-5, deep, bogus, Origin]`` is found with a rollback and five blocks,
    ``[bogus, middle, Origin]`` a rollback behind the follower and one block. ``MsgDone`` gets no
    reply and ends the server (``recvMsgDoneClient``, Server.hs:114), which closes its follower
    (``bracketWithPrivateRegistry ... followerClose``, NodeToClient.hs:444-446).
    """
    rows = _rows("local-chain-sync")
    sent, want = _sent_and_replies(rows)
    assert len(sent) == 18 and sum(map(len, want)) == 17
    db = captured_chain()
    got = await _replay(db, sent)
    for i, (g, w) in enumerate(zip(got.sent, want, strict=True)):
        assert [m.hex() for m in g] == [m.hex() for m in w], f"step {i}: {rows[i]['sent_hex']}"
    assert got.outcome == "ended", got.error
    assert db.env.followers == {}


async def _wait_for(pred: Any, timeout: float = 5.0) -> None:
    async with asyncio.timeout(timeout):
        while not pred():
            await asyncio.sleep(0)


def _preview_block() -> bytes:
    """The first block of the Haskell-written preview chunk 30382, sliced with its secondary index."""
    data = (PREVIEW_CHUNKS / "30382.chunk").read_bytes()
    index = (PREVIEW_CHUNKS / "30382.secondary").read_bytes()
    return data[: int.from_bytes(index[56:64])]


async def test_vibe_answers_the_await_session_as_11_2_4_did() -> None:
    """``local-chain-sync-await``: ``IntersectFound tip``, ``RollBackward tip``, then ``8101``
    (``MsgAwaitReply``) at the tip, byte for byte (Server.hs:134-142). The server then waits in
    ``followerInstructionBlocking``, not in ``recv``; cancelling it there closes its follower.

    A second connection waits the same way; when the chain grows by a block only the
    VolatileDB holds, it sends ``MsgRollForward #6.24(bytes) tip'`` with that block's stored
    bytes and the new tip. The block is a Haskell-written preview block standing in as block 71
    (only its bytes and its point are read); the expected frame is written with cbor2.
    """
    rows = _rows("local-chain-sync-await")
    sent, want = _sent_and_replies(rows)
    assert want[-1] == [b"\x81\x01"]
    db = captured_chain()
    server = _server()

    async def connect() -> tuple[nsr.ScriptChannel, asyncio.Task[None]]:
        ch = nsr.ScriptChannel(sent)
        task = asyncio.ensure_future(server.run_local_chain_sync_server(db, ch))
        await _wait_for(lambda: len(ch.sent) == 3 and ch.sent[-1] == [b"\x81\x01"])
        for _ in range(5):
            await asyncio.sleep(0)
        assert not task.done() and not ch.waiting.is_set()
        assert ch.sent == want
        assert len(db.env.followers) == 1
        return ch, task

    _ch, task = await connect()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert db.env.followers == {}

    ch, task = await connect()
    raw = _preview_block()
    block = decode_cardano_disk_block(raw)
    f = block.get_header().get_header_fields()
    db.env.volatile_db.put_block(block)
    db.env.write_chain(db.env.chain.add_block(HeaderFields(slot=f.slot, block_no=71, hash=f.hash)))
    await _wait_for(ch.waiting.is_set)
    tip2 = [[f.slot, f.hash], 71]
    assert ch.sent[-1] == [b"\x81\x01", cbor2.dumps([2, cbor2.CBORTag(24, raw), tip2])]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert db.env.followers == {}


async def test_the_tip_in_every_reply_is_the_current_chains() -> None:
    """Every reply's tip is ``getCurrentTip`` (``anchorToTip . headAnchor`` of the current chain,
    API.hs:528-531): block 70 at the capture's tip slot and hash, ``encodeTip`` bytes last.
    """
    db = captured_chain()
    meta = _meta()["tip"]
    tip = Tip(point=Point(slot=meta["slot"], hash=bytes.fromhex(meta["hash"])), block_number=70)
    assert db.tip == tip
    tip_bytes = encode_tip(tip)
    assert tip_bytes == cbor2.dumps([[meta["slot"], bytes.fromhex(meta["hash"])], 70])
    sent, _ = _sent_and_replies(_rows("local-chain-sync"))
    got = await _replay(db, sent)
    frames = [m for step in got.sent for m in step]
    assert len(frames) == 17
    for frame in frames:
        assert frame.endswith(tip_bytes)
        assert cbor2.loads(frame)[-1] == [[meta["slot"], bytes.fromhex(meta["hash"])], 70]


# ---------------------------------------------------------------------------
# Malformed client messages (runPeer: DecoderFailure, no reply)
# ---------------------------------------------------------------------------


def _failed() -> list[dict[str, Any]]:
    if not nsr.TRACES.exists():
        return []
    return [r for r in nsr.results(CHAIN_SYNC) if r["outcome"] == "failed"]


@pytest.mark.parametrize("rec", _failed(), ids=[r["script"] for r in _failed()])
async def test_malformed_client_messages_fail_where_cborg_fails(rec: dict[str, Any]) -> None:
    """The bad message of every failing Haskell ``immdb-server`` chain-sync script, sent to a
    fresh local server: vibe sends nothing, raises ``DecoderFailure`` (``runPeer``'s driver,
    Driver/Simple.hs:92-101) and closes the follower, and ``cChainSyncCodec`` fails at cborg's
    byte offset with cborg's message.

    Why the N2N capture is evidence for N2C: in ``StIdle`` a client sends only
    ``MsgRequestNext``, ``MsgFindIntersect`` or ``MsgDone``, none of which carries a header. The
    N2C ``cChainSyncCodec`` (NodeToClient.hs:201-208) and the N2N ``cChainSyncCodecSerialised``
    (NodeToNode.hs:468-475) decode them with the same ``codecChainSync`` and the same
    ``decodePoint (decodeRawHash p)``, so cborg fails both at the same byte with the same text.
    """
    exc = rec["haskell_exception"]
    assert exc["name"] == "DecoderFailure"
    server = _server()
    db = captured_chain()
    got = await _replay(db, [bytes.fromhex(rec["sent"][-1])])
    assert got.outcome == "failed"
    assert isinstance(got.error, DecoderFailure), got.error
    assert got.sent == [[]]
    assert db.env.followers == {}
    codec = server.c_chain_sync_codec(PeerRole.Responder)
    d = VersionedDecoder(bytes.fromhex(rec["sent"][-1]), MIN_VERSION)
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        codec.read(ChainSyncStateToken.StIdle, d)
    assert (ei.value.offset, ei.value.message) == (exc["offset"], exc["message"])


def test_the_malformed_scripts_were_recorded() -> None:
    names = {r["script"] for r in _failed()}
    if not names:
        pytest.skip("no recorded Haskell server vectors")
    assert {
        "cs-malformed-hash-31",
        "cs-malformed-indefinite-outer",
        "cs-malformed-server-key",
    } <= (names)


async def test_no_byte_or_time_limit() -> None:
    """``aChainSyncServer`` runs ``runPeer`` (NodeToClient.hs:446-453), with no limits, where the
    N2N one runs ``runPeerWithLimits`` under ``byteLimitsChainSync`` and ``timeLimitsChainSync``
    (NodeToNode.hs:858-883). A ``MsgFindIntersect`` of 3000 points, over N2N's
    ``smallByteLimit`` of 65535 bytes in ``StIdle`` (ChainSync/Codec.hs:39-51), is answered
    ``MsgIntersectFound`` with its last point, the only one on the chain; under the N2N runner the
    same bytes exceed the limit and nothing is sent.
    """
    server = _server()
    db = captured_chain()
    off_chain = [[100_000 + i, b"\xee" * 32] for i in range(2999)]
    target = db.points[10]
    msg = cbor2.dumps([4, [*off_chain, [target.slot, target.hash]]])
    assert len(msg) > 65535
    got = await _replay(db, [msg])
    tip = [[db.tip.point.slot, db.tip.point.hash], 70]
    assert got.sent == [[cbor2.dumps([5, [target.slot, target.hash], tip])]]
    assert got.outcome == "running", got.error

    n2n = await nsr.replay(lambda ch: run_chain_sync_headers_server(db, ch), [msg])  # type: ignore[arg-type]
    assert n2n.outcome == "failed" and isinstance(n2n.error, ExceededSizeLimit)
    assert n2n.sent == [[]]

    runner = server.local_chain_sync_runner(nsr.ScriptChannel([]))
    assert runner.role is PeerRole.Responder
    assert runner._reader._size_limits is None
    assert runner._reader._time_limits is None


# ---------------------------------------------------------------------------
# Today's live path (N2C-13 until m7.8.14c registers this server)
# ---------------------------------------------------------------------------


def test_the_pre_m7_local_chain_sync_roll_forward_is_not_haskells() -> None:
    """The pre-M7 ``network/local_chainsync.py`` the node still registers writes the block
    without ``tag 24`` (N2C-13). Registered as a strict xfail in divergences/n2c.toml; m7.8.14c
    deletes this test with the module.
    """
    from vibe.cardano.network import local_chainsync

    rows = _rows("local-chain-sync")
    first = next(r for r in rows if cbor2.loads(bytes.fromhex(r["received_hex"]))[0] == 2)
    raw = _roll_forward_payloads([first])[0]
    db = captured_chain()
    tip = Tip(point=db.points[-1], block_number=70)
    assert local_chainsync.encode_n2c_roll_forward(raw, tip) == bytes.fromhex(
        first["received_hex"]
    )
