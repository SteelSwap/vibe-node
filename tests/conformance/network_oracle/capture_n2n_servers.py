#!/usr/bin/env python3
"""Record what Haskell's chain-sync and block-fetch servers send, script by script.

Modules m7.7.7b and m7.7.7c (VNODE-703, VNODE-704). The servers are
``immdb-server`` (ouroboros-consensus 88ae3dbc,
``ouroboros-consensus-cardano/app/immdb-server.hs`` and
``src/unstable-cardano-tools/Cardano/Tools/ImmDBServer/{Diffusion,MiniProtocols}.hs``):
consensus's own ``chainSyncServerForFollower`` (MiniProtocol/ChainSync/Server.hs:99-166)
over an ImmutableDB follower and ``blockFetchServer'``
(MiniProtocol/BlockFetch/Server.hs:72-147) over ``ImmutableDB.stream``, with
``cChainSyncCodecSerialised`` and ``cBlockFetchCodecSerialised`` from
``defaultCodecs`` (ouroboros-consensus-diffusion NodeToNode.hs:460-486). They
run in the ``n2n-server-traces`` image (infra/ledger-oracle/n2n-server-traces/)
over the committed fixture ImmutableDB, and ``capture.sh`` there starts them
and runs this script inside the same container (immdb-server listens on
127.0.0.1 only).

Each script is one connection: the node-to-node handshake (V14 and V15
proposed, ``InitiatorOnlyDiffusionMode``, as ``mux_peer.msg_propose_versions``
writes it), then client messages on one mini-protocol, each followed by the
server's whole reply: one chain-sync message, or a block-fetch
``MsgNoBlocks`` or ``MsgStartBatch .. MsgBatchDone``. After the last step the
script waits for the connection to close. Points are named symbolically
(``("blk", i)`` is the ``i``-th block of the chain) and resolved against the
chain the server itself reports in a first discovery connection, so the
scripts do not depend on vibe.

Output: JSON with ``points`` (the discovered chain: slot, hash, block number
per block, and the tip) and one record per script: the client messages sent,
every server message per step (hex, in order), and how the connection ended.
``tests/conformance/network/test_chainsync_server_vectors.py`` and
``test_blockfetch_server_vectors.py`` replay the same scripts against vibe.

Standard library only, Python 3.11 or later (the image's python3).
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import mux_peer  # noqa: E402

CHAIN_SYNC = mux_peer.CHAIN_SYNC
BLOCK_FETCH = mux_peer.BLOCK_FETCH

#: The tools-test configuration's network magic (test/tools-test/disk/config).
MAGIC = 42


# ---------------------------------------------------------------------------
# Minimal CBOR: enough to split a stream into items and read a header
# ---------------------------------------------------------------------------


class Incomplete(Exception):
    """The buffer ends inside an item."""


def _arg(buf: bytes, off: int) -> tuple[int, int, int | None, int]:
    """(major, additional info, argument or None for indefinite, offset after the head)."""
    if off >= len(buf):
        raise Incomplete
    ib = buf[off]
    major, ai = ib >> 5, ib & 0x1F
    off += 1
    if ai < 24:
        return major, ai, ai, off
    if ai == 31:
        return major, ai, None, off
    if ai > 27:
        raise ValueError(f"reserved additional info {ai}")
    size = 1 << (ai - 24)
    if off + size > len(buf):
        raise Incomplete
    return major, ai, int.from_bytes(buf[off : off + size], "big"), off + size


def decode(buf: bytes, off: int = 0) -> tuple[object, int]:
    """Decode one item at ``off``: ints, bytes, text, lists, maps, ``("tag", n, v)``."""
    major, ai, n, off = _arg(buf, off)
    if major in (0, 1):
        assert n is not None
        return (n if major == 0 else -1 - n), off
    if major in (2, 3):
        if n is None:
            parts = []
            while True:
                if off >= len(buf):
                    raise Incomplete
                if buf[off] == 0xFF:
                    off += 1
                    break
                part, off = decode(buf, off)
                parts.append(part)
            return (b"".join(parts) if major == 2 else "".join(parts)), off  # type: ignore[arg-type]
        if off + n > len(buf):
            raise Incomplete
        raw = buf[off : off + n]
        return (raw if major == 2 else raw.decode("utf-8")), off + n
    if major == 4:
        out = []
        if n is None:
            while True:
                if off >= len(buf):
                    raise Incomplete
                if buf[off] == 0xFF:
                    return out, off + 1
                item, off = decode(buf, off)
                out.append(item)
        for _ in range(n):
            item, off = decode(buf, off)
            out.append(item)
        return out, off
    if major == 5:
        pairs = []
        count = n
        while count is None or len(pairs) < count:
            if count is None:
                if off >= len(buf):
                    raise Incomplete
                if buf[off] == 0xFF:
                    off += 1
                    break
            k, off = decode(buf, off)
            v, off = decode(buf, off)
            pairs.append((k, v))
        return pairs, off
    if major == 6:
        v, off = decode(buf, off)
        return ("tag", n, v), off
    if ai == 31:
        raise ValueError("unexpected break")
    return ("simple", n), off


def split_items(buf: bytes) -> tuple[list[bytes], bytes]:
    """The complete items at the front of ``buf`` and the rest."""
    items = []
    off = 0
    while off < len(buf):
        try:
            _, end = decode(buf, off)
        except Incomplete:
            break
        items.append(buf[off:end])
        off = end
    return items, buf[off:]


# ---------------------------------------------------------------------------
# Client messages (chain-sync.cddl, block-fetch.cddl), as a Haskell client writes them
# ---------------------------------------------------------------------------


def cbor_bytes(b: bytes) -> bytes:
    return mux_peer._head(2, len(b)) + b


def enc_point(p: tuple[int, bytes] | None) -> bytes:
    """``encodePoint``: ``[]`` for Origin, ``[slot, hash]`` otherwise (Block.hs)."""
    if p is None:
        return b"\x80"
    return b"\x82" + mux_peer.cbor(p[0]) + cbor_bytes(p[1])


def find_intersect(points: list[tuple[int, bytes] | None]) -> bytes:
    """``MsgFindIntersect`` with ``encodeList``: ``80`` or indefinite (Codec.hs:204-207)."""
    if not points:
        return b"\x82\x04\x80"
    return b"\x82\x04\x9f" + b"".join(enc_point(p) for p in points) + b"\xff"


REQUEST_NEXT = b"\x81\x00"
CS_DONE = b"\x81\x07"
BF_CLIENT_DONE = b"\x81\x01"


def request_range(lo: tuple[int, bytes] | None, hi: tuple[int, bytes] | None) -> bytes:
    """``MsgRequestRange`` ``[0, from, to]`` (BlockFetch/Codec.hs:84-88)."""
    return b"\x83\x00" + enc_point(lo) + enc_point(hi)


# ---------------------------------------------------------------------------
# Scripts
# ---------------------------------------------------------------------------

#: A symbolic point: ("origin",), ("blk", i), ("tip",), ("wrong-hash", i)
#: (block i's slot with its hash's last byte flipped) or ("unknown", i) (a
#: slot after block i that holds no block, with a hash that is no block's).
Sym = tuple


@dataclass(frozen=True)
class Step:
    """One client message: ``kind`` names how it is built from ``args``."""

    kind: str  # find-intersect | request-next | done | request-range | client-done | raw
    args: tuple = ()


@dataclass(frozen=True)
class Script:
    name: str
    protocol: int
    steps: tuple[Step, ...]
    expect_close: bool
    haskell_ref: str
    empty_db: bool = False


def _fi(*pts: Sym) -> Step:
    return Step("find-intersect", pts)


_RN = Step("request-next")


def _rr(lo: Sym, hi: Sym) -> Step:
    return Step("request-range", (lo, hi))


def _raw(hex_: str) -> Step:
    return Step("raw", (hex_,))


_HASH31 = "581f" + "00" * 31
_CS = "ChainSync/Server.hs:99-166"
_BF = "BlockFetch/Server.hs:72-147"

SCRIPTS: tuple[Script, ...] = (
    # -- chain-sync: FindIntersect (handleFindIntersect, Server.hs:157-166) ---
    Script(
        "cs-find-intersect-empty-db",
        CHAIN_SYNC,
        (_fi(),),
        False,
        "followerForward [] = Nothing; getImmutableTip Origin = TipGenesis (MiniProtocols.hs:232-246)",
        empty_db=True,
    ),
    Script("cs-find-intersect-empty", CHAIN_SYNC, (_fi(),), False, _CS),
    Script("cs-find-intersect-origin", CHAIN_SYNC, (_fi(("origin",)), _RN, _RN), False, _CS),
    Script("cs-find-intersect-mid", CHAIN_SYNC, (_fi(("blk", 500)), _RN, _RN, _RN), False, _CS),
    Script(
        "cs-find-intersect-first-match",
        CHAIN_SYNC,
        (_fi(("unknown", 900), ("blk", 700), ("blk", 300)), _RN, _RN),
        False,
        "followerForward: the first offered point on the chain (MiniProtocols.hs:232-240)",
    ),
    Script(
        "cs-find-intersect-wrong-hash",
        CHAIN_SYNC,
        (_fi(("wrong-hash", 400)), _RN, _RN),
        False,
        "streamAfterPoint fails on a wrong hash: IntersectNotFound, the follower is unchanged",
    ),
    Script(
        "cs-find-intersect-wrong-then-right",
        CHAIN_SYNC,
        (_fi(("wrong-hash", 400), ("blk", 400)), _RN, _RN),
        False,
        _CS,
    ),
    Script("cs-find-intersect-unknown", CHAIN_SYNC, (_fi(("unknown", 10)),), False, _CS),
    Script(
        "cs-find-intersect-tip",
        CHAIN_SYNC,
        (_fi(("tip",)), _RN),
        False,
        "the tip is on the chain: IntersectFound tip, then RollBackward tip",
    ),
    Script(
        "cs-find-intersect-twice",
        CHAIN_SYNC,
        (_fi(("blk", 100)), _fi(("blk", 200)), _RN, _RN),
        False,
        "the second FindIntersect replaces the first",
    ),
    Script(
        "cs-find-intersect-definite-list",
        CHAIN_SYNC,
        (_raw("8204" + "81" + "<blk:50>"), _RN, _RN),
        False,
        "decodeList takes a definite list too (Codec.hs:209-214)",
    ),
    Script(
        "cs-find-intersect-wide-heads",
        CHAIN_SYNC,
        (_raw("9802" + "1804" + "81" + "<blk:60>"), _RN),
        False,
        "decodeListLen and decodeWord take non-canonical heads (cborg)",
    ),
    # -- chain-sync: RequestNext (handleRequestNext, Server.hs:120-155) -------
    Script(
        "cs-request-next",
        CHAIN_SYNC,
        (_RN, _RN, _RN, _RN, _RN, _RN),
        False,
        "JustNegotiatedIntersection Genesis: RollBackward Origin first (MiniProtocols.hs:208-215)",
    ),
    Script(
        "cs-request-next-chunk-boundary",
        CHAIN_SYNC,
        (_fi(("blk", 1113)), _RN, _RN, _RN, _RN, _RN, _RN),
        False,
        "the follower crosses from chunk 0 into chunk 1",
    ),
    Script(
        "cs-done",
        CHAIN_SYNC,
        (_RN, Step("done")),
        False,
        "recvMsgDoneClient = pure () (Server.hs:114)",
    ),
    # -- chain-sync: malformed (decode stok fails, the connection closes) -----
    Script(
        "cs-malformed-server-key",
        CHAIN_SYNC,
        (_raw("8101"),),
        True,
        "MsgAwaitReply in StIdle: fmterr (Codec.hs:184-201)",
    ),
    Script("cs-malformed-unknown-key", CHAIN_SYNC, (_raw("8108"),), True, "fmterr"),
    Script("cs-malformed-wrong-len", CHAIN_SYNC, (_raw("820000"),), True, "(0, 2): fmterr"),
    Script(
        "cs-malformed-indefinite-outer",
        CHAIN_SYNC,
        (_raw("9f00ff"),),
        True,
        "decodeListLen takes definite lists only (cborg)",
    ),
    Script(
        "cs-malformed-hash-31",
        CHAIN_SYNC,
        (_raw("82049f8201" + _HASH31 + "ff"),),
        True,
        "decodeRawHash: a 31-byte hash fails",
    ),
    # -- block-fetch (blockFetchServer', BlockFetch/Server.hs:72-147) ----------
    Script("bf-one-block", BLOCK_FETCH, (_rr(("blk", 10), ("blk", 10)),), False, _BF),
    Script("bf-many-blocks", BLOCK_FETCH, (_rr(("blk", 100), ("blk", 120)),), False, _BF),
    Script(
        "bf-chunk-boundary",
        BLOCK_FETCH,
        (_rr(("blk", 1110), ("blk", 1124)),),
        False,
        "a range from chunk 0 into chunk 1",
    ),
    Script(
        "bf-two-requests",
        BLOCK_FETCH,
        (_rr(("blk", 1), ("blk", 2)), _rr(("blk", 3), ("blk", 3)), Step("client-done")),
        False,
        _BF,
    ),
    Script(
        "bf-unknown-start",
        BLOCK_FETCH,
        (_rr(("unknown", 5), ("blk", 10)),),
        False,
        "Left MissingBlock: MsgNoBlocks",
    ),
    Script("bf-unknown-end", BLOCK_FETCH, (_rr(("blk", 10), ("unknown", 20)),), False, _BF),
    Script(
        "bf-wrong-hash-start", BLOCK_FETCH, (_rr(("wrong-hash", 10), ("blk", 20)),), False, _BF
    ),
    Script("bf-wrong-hash-end", BLOCK_FETCH, (_rr(("blk", 10), ("wrong-hash", 20)),), False, _BF),
    Script(
        "bf-origin-start",
        BLOCK_FETCH,
        (_rr(("origin",), ("blk", 10)),),
        True,
        "NoGenesisBlock (BlockFetch/Server.hs:111-113)",
    ),
    Script(
        "bf-origin-end",
        BLOCK_FETCH,
        (_rr(("blk", 10), ("origin",)),),
        True,
        "NoGenesisBlock (BlockFetch/Server.hs:111-113)",
    ),
    Script(
        "bf-start-after-end",
        BLOCK_FETCH,
        (_rr(("blk", 20), ("blk", 10)),),
        True,
        "ImmutableDB.stream: not validBounds, InvalidIteratorRangeError",
    ),
    Script("bf-client-done", BLOCK_FETCH, (Step("client-done"),), False, "MsgClientDone"),
    Script(
        "bf-malformed-server-key",
        BLOCK_FETCH,
        (_raw("8102"),),
        True,
        "MsgStartBatch in BFIdle: fail (BlockFetch/Codec.hs:132-143)",
    ),
    Script(
        "bf-malformed-hash-31",
        BLOCK_FETCH,
        (_raw("83008201" + _HASH31 + "<blk:10>"),),
        True,
        "decodeRawHash: a 31-byte hash fails",
    ),
    Script(
        "bf-malformed-extra-element",
        BLOCK_FETCH,
        (_raw("8400" + "<blk:10>" + "<blk:10>" + "00"),),
        True,
        "(0, 4): fail (BlockFetch/Codec.hs:132-143)",
    ),
    Script(
        "bf-malformed-indefinite-outer",
        BLOCK_FETCH,
        (_raw("9f01ff"),),
        True,
        "decodeListLen takes definite lists only (cborg)",
    ),
)


# ---------------------------------------------------------------------------
# Resolving symbols against the discovered chain
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Chain:
    """The server's chain: ``blocks[i] = (slot, hash, block_no)``; ``tip`` likewise."""

    blocks: tuple[tuple[int, bytes, int], ...]
    tip: tuple[int, bytes, int] | None

    def point(self, sym: Sym) -> tuple[int, bytes] | None:
        kind = sym[0]
        if kind == "origin":
            return None
        if kind == "tip":
            assert self.tip is not None
            return self.tip[0], self.tip[1]
        slot, h, _ = self.blocks[sym[1]]
        if kind == "blk":
            return slot, h
        if kind == "wrong-hash":
            return slot, h[:-1] + bytes([h[-1] ^ 0xFF])
        if kind == "unknown":
            taken = {b[0] for b in self.blocks}
            s = slot + 1
            while s in taken:
                s += 1
            return s, b"\xab" * 32
        raise ValueError(sym)

    def encode(self, step: Step) -> bytes:
        """The bytes of one client message."""
        if step.kind == "find-intersect":
            return find_intersect([self.point(s) for s in step.args])
        if step.kind == "request-next":
            return REQUEST_NEXT
        if step.kind == "done":
            return CS_DONE
        if step.kind == "request-range":
            return request_range(self.point(step.args[0]), self.point(step.args[1]))
        if step.kind == "client-done":
            return BF_CLIENT_DONE
        if step.kind == "raw":
            text = step.args[0]
            while "<blk:" in text:
                i = text.index("<blk:")
                j = text.index(">", i)
                text = (
                    text[:i]
                    + enc_point(self.point(("blk", int(text[i + 5 : j])))).hex()
                    + text[j + 1 :]
                )
            return bytes.fromhex(text)
        raise ValueError(step.kind)

    def to_json(self) -> dict:
        return {
            "blocks": [[s, h.hex(), n] for s, h, n in self.blocks],
            "tip": None if self.tip is None else [self.tip[0], self.tip[1].hex(), self.tip[2]],
        }

    @classmethod
    def from_json(cls, doc: dict) -> Chain:
        tip = doc["tip"]
        return cls(
            tuple((s, bytes.fromhex(h), n) for s, h, n in doc["blocks"]),
            None if tip is None else (tip[0], bytes.fromhex(tip[1]), tip[2]),
        )


def header_point(header_item: object) -> tuple[int, bytes, int]:
    """(slot, hash, block number) of a Shelley-based ``SerialisedHeader`` ``[era, tag24(h)]``.

    The hash is Blake2b-256 of the header bytes; the header is
    ``[header_body, signature]`` with ``header_body = [block_number, slot, ...]``
    (conway.cddl ``header``/``header_body``).
    """
    assert isinstance(header_item, list) and len(header_item) == 2
    tagged = header_item[1]
    assert isinstance(tagged, tuple) and tagged[0] == "tag" and tagged[1] == 24
    raw = tagged[2]
    assert isinstance(raw, bytes)
    hdr, _ = decode(raw)
    assert isinstance(hdr, list)
    body = hdr[0]
    assert isinstance(body, list)
    return int(body[1]), hashlib.blake2b(raw, digest_size=32).digest(), int(body[0])


def tip_of(item: object) -> tuple[int, bytes, int] | None:
    """``decodeTip``: ``[[], 0]`` is genesis, ``[[slot, hash], block_no]`` otherwise."""
    assert isinstance(item, list) and len(item) == 2
    pt, bno = item
    assert isinstance(pt, list)
    if not pt:
        return None
    return int(pt[0]), bytes(pt[1]), int(bno)


# ---------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------


class Conn:
    """One mini-protocol's byte stream over an ``AdversarialPeer``."""

    def __init__(self, peer: mux_peer.AdversarialPeer, num: int) -> None:
        self.peer = peer
        self.num = num
        self.buf = b""
        self.closed: str | None = None

    async def next_message(self, timeout: float) -> bytes | None:
        while True:
            items, rest = split_items(self.buf)
            if items:
                self.buf = self.buf[len(items[0]) :]
                return items[0]
            if self.closed:
                return None
            try:
                sdu = await self.peer.read_sdu(timeout)
            except TimeoutError:
                return None
            except asyncio.IncompleteReadError:
                self.closed = "eof"
                continue
            except OSError:
                self.closed = "reset"
                continue
            if sdu.num == self.num and not sdu.from_initiator:
                self.buf += sdu.payload

    async def reply(self, timeout: float) -> list[bytes]:
        """The server's whole answer to one client message."""
        if self.num == CHAIN_SYNC:
            m = await self.next_message(timeout)
            return [] if m is None else [m]
        out: list[bytes] = []
        while True:
            m = await self.next_message(timeout)
            if m is None:
                return out
            out.append(m)
            if m[1] in (3, 5):  # MsgNoBlocks, MsgBatchDone
                return out


#: ``MsgKeepAlive 4242`` (keep-alive.cddl ``[0, cookie]``).
KEEP_ALIVE_PROBE = b"\x82\x00\x19\x10\x92"


async def keep_alive_answers(peer: mux_peer.AdversarialPeer, conn: Conn, timeout: float) -> bool:
    """Whether the connection's mux still runs: keep-alive answers ``MsgKeepAlive``.

    ``immdb-server``'s connection thread runs the mux and returns when a
    mini-protocol throws (``Mux.run`` rethrows, network-mux Mux.hs:614-621),
    but never closes the accepted socket (``acceptOne``,
    ouroboros-network framework ``Server/Simple.hs:129-155``), so the TCP
    connection stays open after the failure. A dead mux answers nothing.
    """
    await peer.send_sdu(mux_peer.KEEP_ALIVE, KEEP_ALIVE_PROBE)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        left = deadline - loop.time()
        if left <= 0:
            return False
        try:
            sdu = await peer.read_sdu(left)
        except TimeoutError:
            return False
        except asyncio.IncompleteReadError:
            conn.closed = "eof"
            return False
        except OSError:
            conn.closed = "reset"
            return False
        if sdu.num == mux_peer.KEEP_ALIVE and not sdu.from_initiator:
            return sdu.payload == b"\x82\x01\x19\x10\x92"
        if sdu.num == conn.num and not sdu.from_initiator:
            conn.buf += sdu.payload


async def _connect(host: str, port: int) -> tuple[mux_peer.AdversarialPeer, str]:
    peer = await mux_peer.AdversarialPeer.connect(host, port)
    accepted, reply = await peer.n2n_handshake(MAGIC)
    if not accepted:
        raise RuntimeError(f"handshake refused: {reply.hex()}")
    return peer, reply.hex()


async def discover(host: str, port: int, timeout: float) -> Chain:
    """Walk the whole chain with RequestNext; the server ends at its tip (ReachedImmutableTip)."""
    peer, _ = await _connect(host, port)
    conn = Conn(peer, CHAIN_SYNC)
    blocks: list[tuple[int, bytes, int]] = []
    tip = None
    try:
        while True:
            await peer.send_sdu(CHAIN_SYNC, REQUEST_NEXT)
            r = await conn.reply(timeout)
            if not r:
                break
            msg, _ = decode(r[0])
            assert isinstance(msg, list)
            tip = tip_of(msg[2])
            if msg[0] == 2:
                blocks.append(header_point(msg[1]))
    finally:
        await peer.close()
    return Chain(tuple(blocks), tip)


async def run_script(
    host: str, port: int, chain: Chain, script: Script, timeout: float, settle: float
) -> dict:
    peer, hs = await _connect(host, port)
    local_port = peer.writer.get_extra_info("sockname")[1]
    conn = Conn(peer, script.protocol)
    sent: list[str] = []
    replies: list[list[str]] = []
    try:
        for step in script.steps:
            data = chain.encode(step)
            sent.append(data.hex())
            await peer.send_sdu(script.protocol, data)
            if step.kind in ("done", "client-done"):
                replies.append([])
                continue
            replies.append([m.hex() for m in await conn.reply(timeout)])
        extra = await conn.next_message(settle)
        while extra is not None:
            replies[-1].append(extra.hex())
            extra = await conn.next_message(settle)
        alive = False
        if conn.closed is None:
            alive = await keep_alive_answers(peer, conn, settle)
    finally:
        await peer.close()
    return {
        "script": script.name,
        "protocol": script.protocol,
        "empty_db": script.empty_db,
        "handshake_reply": hs,
        "sent": sent,
        "replies": replies,
        "closed": conn.closed is not None,
        "how": conn.closed or "open",
        "mux_alive": alive,
        "_port": local_port,
        "expect_close": script.expect_close,
        "haskell_ref": script.haskell_ref,
    }


async def main_async(args: argparse.Namespace) -> dict:
    chain = await discover(args.host, args.port, args.timeout)
    empty = await discover(args.host, args.empty_port, args.timeout)
    assert not empty.blocks and empty.tip is None, "the empty server is not empty"
    results = []
    for s in SCRIPTS:
        port = args.empty_port if s.empty_db else args.port
        r = await run_script(args.host, port, chain, s, args.timeout, args.settle)
        r["_server_port"] = port
        results.append(r)
    return {"chain": chain.to_json(), "results": results}


_EXC = re.compile(
    r"ConnectionHandlerException \(ConnectionId \{localAddress = [0-9.]+:(\d+), "
    r"remoteAddress = [0-9.]+:(\d+)\}\) (.*)"
)
_DESERIALISE = re.compile(r'\(DeserialiseFailure (\d+) "(.*)"\)$')


def exception_summary(text: str) -> dict:
    """The exception's constructor and, for a ``DecoderFailure``, cborg's offset and message."""
    text = text.lstrip("(")
    name = text.split()[0] if text else ""
    out: dict = {"name": name}
    m = _DESERIALISE.search(text)
    if name == "DecoderFailure" and m:
        out["offset"] = int(m.group(1))
        out["message"] = m.group(2)
    elif name == "ApiMisuse":
        out["detail"] = text.split()[1].lstrip("(")
    return out


def annotate(doc: dict, logs: list[Path]) -> dict:
    """Attach each connection's ``ConnectionHandlerException`` (immdb-server's stdout).

    ``Server.Simple`` traces the exception that ended a connection thread
    (``errorHandler``, Server/Simple.hs:150-152). A connection whose mux was
    still running when the script closed it ends in ``BearerClosed``, which is
    the script's doing and is dropped. The ephemeral ports are removed.
    """
    seen: dict[tuple[int, int], str] = {}
    for log in logs:
        for line in log.read_text(errors="replace").splitlines():
            m = _EXC.search(line)
            if m:
                seen[(int(m.group(1)), int(m.group(2)))] = m.group(3)
    for r in doc["results"]:
        port = r.pop("_port")
        server = r.pop("_server_port")
        exc = seen.get((server, port))
        if exc is None or (exc.startswith("(BearerClosed") and r["mux_alive"]):
            r["haskell_exception"] = None
        else:
            r["haskell_exception"] = exception_summary(exc)
        if r["mux_alive"]:
            r["outcome"] = "running"
        elif r["haskell_exception"] is None:
            r["outcome"] = "ended"
        else:
            r["outcome"] = "failed"
    return doc


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int)
    ap.add_argument("--empty-port", type=int)
    ap.add_argument(
        "--annotate",
        type=Path,
        nargs="+",
        help="the servers' stdout logs: attach their exceptions to --out (after the servers exit)",
    )
    ap.add_argument("--timeout", type=float, default=5.0)
    ap.add_argument("--settle", type=float, default=2.0)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    if args.annotate:
        doc = annotate(json.loads(args.out.read_text()), args.annotate)
        args.out.write_text(json.dumps(doc, indent=1) + "\n")
        for r in doc["results"]:
            exc = r["haskell_exception"]
            print(r["script"], r["outcome"], exc and (exc.get("message") or exc["name"]))
        return
    if args.port is None or args.empty_port is None:
        ap.error("--port and --empty-port are required")
    doc = asyncio.run(main_async(args))
    args.out.write_text(json.dumps(doc, indent=1) + "\n")


if __name__ == "__main__":
    main()
