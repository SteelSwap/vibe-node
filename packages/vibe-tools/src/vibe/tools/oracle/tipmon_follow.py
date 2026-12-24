"""Node-to-node chain-sync follower for the tip monitor (m7.0.7b, VNODE-643).

One :class:`Follower` per monitored node follows that node's selected chain
over a node-to-node TCP connection, the way a Haskell chain-sync client does,
and keeps it as a list of headers bounded to the 2160-slot window. The tip
monitor (:mod:`vibe.tools.oracle.tipmon`) judges agreement on those chains.
Haskell nodes and vibe-node are followed the same way. This module needs only
the standard library and the CBOR module :mod:`vibe.tools.oracle.tipmon_cbor`,
and imports nothing of vibe-node: it judges vibe, so it must not share its
code.

Wire formats (ouroboros-network f4bf3dd0, the cardano-node 11.2.4 pin; paths
under ``vendor/ouroboros-network/``):

* **Mux SDU** (``network-mux/src/Network/Mux/Codec.hs:17-99``): a 32-bit
  transmission time, a 16-bit word holding the direction bit (``0x8000`` set
  on what a responder sends, :53) and the mini-protocol number, a 16-bit
  payload length (a zero length is a ``short SDU``, :82-83). The follower is
  the initiator, so everything it receives must carry the responder bit. It
  runs handshake (0), chain-sync (2) and keep-alive (8)
  (``cardano-diffusion/lib/Cardano/Network/NodeToNode.hs:542-551``); an SDU
  for any other mini-protocol, or in the initiator direction, is a protocol
  error. A message can span SDUs and SDUs can carry several messages, so each
  mini-protocol has its own buffer, decoded one message at a time.
* **Handshake** (``ouroboros-network/framework/lib/Ouroboros/Network/Protocol/
  Handshake/Codec.hs:117-191``, ``cardano-diffusion/protocols/cddl/specs/
  handshake-node-to-node-v14.cddl``): ``MsgProposeVersions [0, {14: vd,
  15: vd}]`` with keys ascending (:195-241). 14 and 15 are the versions
  cardano-node 11.2.4 accepts without ``ExperimentalProtocolsEnabled``:
  ``supportedNodeToNodeVersions`` lists 14-16
  (``ouroboros-consensus-cardano/.../Cardano/Node.hs:322-327``, consensus
  88ae3dbc) and ``latestReleasedNodeVersion`` is ``NodeToNodeV_15`` (:349),
  which ``limitToLatestReleasedVersion`` keeps (cardano-node
  ``cardano-node/src/Cardano/Node/Run.hs:580-590``). The version data is
  ``[networkMagic, initiatorOnlyDiffusionMode, peerSharing, query]``
  (``cardano-diffusion/api/lib/Cardano/Network/NodeToNode/Version.hs:170-190``,
  ``node-to-node-version-data-v14.cddl``): the follower is
  ``InitiatorOnlyDiffusionMode``, encoded ``True`` (:179-181), with peer
  sharing disabled (0: V13 "disable PeerSharing with InitiatorOnly nodes",
  :77-82) and ``query`` false. ``MsgAcceptVersion [1, v, vd]`` must name a
  proposed version with our network magic; ``MsgRefuse [2, reason]`` and
  ``MsgQueryReply`` are handshake failures. Size limit 5760 bytes
  (``maxTransmissionUnit``, Handshake/Codec.hs:55), time limit 10 s
  (``shortWait``, :80-88).
* **Chain-sync** (``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/
  ChainSync/Type.hs:34-180``, ``Codec.hs:106-178``, ``chain-sync.cddl``):
  agency ``StIdle`` client, ``StNext``/``StIntersect`` server.
  ``MsgFindIntersect [4, points]``, then ``MsgIntersectFound [5, point, tip]``
  or ``MsgIntersectNotFound [6, tip]``; ``MsgRequestNext [0]``, answered by
  ``MsgAwaitReply [1]`` (only in ``StNext StCanAwait``, then the server owes
  a ``MsgRollForward``/``MsgRollBackward``), ``MsgRollForward [2, header,
  tip]`` or ``MsgRollBackward [3, point, tip]``. Points are ``[]`` (Origin) or
  ``[slot, hash]``, tips ``[point, blockNo]``
  (``ouroboros-network/api/lib/Ouroboros/Network/Block.hs:302-325``,
  :408-427). Every message frame is a definite-length list (``decodeListLen``,
  Codec.hs:146). Size limit 65535 bytes per message (``smallByteLimit``,
  ``Protocol/Limits.hs:108-109``; ``byteLimitsChainSync``, Codec.hs:40-51);
  time limits 10 s in ``StIntersect`` and ``StNext StCanAwait``, and at most
  ``maxChainSyncTimeout`` 911 s in ``StNext StMustReply``
  (``cardano-diffusion/protocols/lib/Cardano/Network/Protocol/ChainSync/Codec/
  TimeLimits.hs:43-87``, ``ChainSync/Codec.hs:56-63``).
* **Keep-alive** (``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/
  KeepAlive/Codec.hs:37-116``): ``MsgKeepAlive [0, cookie]``, answered by
  ``MsgKeepAliveResponse [1, cookie]`` with the same cookie. A Haskell
  responder closes a connection whose client sends no keep-alive for 97 s
  (``StClient``, :114), so the follower runs the client. Haskell's own client
  sends every 10 s (``KeepAliveInterval 10``, ouroboros-consensus-diffusion
  ``Ouroboros/Consensus/Network/NodeToNode.hs:1107``) and allows the answer
  60 s (:115). The follower sends every ``keepalive_interval`` (1 s) and
  allows ``liveness_timeout`` (5 s, ChainWatchdog's ``queryTimeoutMicros``):
  it is the monitor's liveness probe, so a paused node is a ``timeout``
  within seconds, as in m7.0.7.

Headers (``MsgRollForward``'s ``header``). The Cardano hard-fork combinator
sends ``[era index, payload]`` (``encodeNS``,
``ouroboros-consensus/.../HardFork/Combinator/AcrossEras.hs:128-150``; the
eras ``CardanoEras``, ``ouroboros-consensus-cardano/.../Cardano/Block.hs:
245-257``: 0 Byron, 1-4 Shelley to Alonzo under TPraos, 5-7 Babbage, Conway
and Dijkstra under Praos). For a Shelley-family era the payload is
``#6.24(header bytes)`` (``wrapCBORinCBOR``,
``ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Node/
Serialisation.hs:211-212``). The header is ``[header body, KES signature]``
whose body starts ``block number, slot, prev hash`` (null for genesis): 10
fields under Praos (cardano-ledger 8af7a3a9,
``libs/cardano-protocol/src/Cardano/Protocol/Praos/BlockHeader.hs:88-92``,
:192-195, :221), 15 under TPraos (``.../TPraos/BlockHeader.hs:132-134``,
:181-187, :238-240). The header hash is Blake2b-256 of the header's bytes as
received: ``headerHash = extractHash . hashAnnotated`` over the memoised
bytes (Praos/BlockHeader.hs:150-151, :169-172; TPraos ``bhHash``, :256-257,
:283-284; ``HASH = Blake2b_256``, ``libs/cardano-ledger-core/src/Cardano/
Ledger/Hashes.hs:121``), which consensus uses as the block hash
(``pHeaderHash``, ``.../Shelley/Protocol/Praos.hs:49`` and ``TPraos.hs:56``).
Byron headers (era 0) are not followed: a devnet started in a Shelley-family
era at slot 0 has none, and the monitor reports one as ``invalid_header``.

Each header must extend the followed chain as ``validateEnvelope`` requires
(``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/
HeaderValidation.hs:367-395``): its prev hash is the head's hash (genesis
when the chain is empty from Origin), its block number the head's plus one,
its slot above the head's, and its era index not below the head's. The
last is the part of the hard-fork combinator's check the monitor can make:
Haskell refuses a header whose era is not the ledger view's era at its slot
(``HardForkEnvelopeErrWrongEra``, ``.../HardFork/Combinator/Ledger.hs:395-403``),
and with no ledger view the monitor checks only that eras never go back. A ``MsgRollBackward`` must name a point on the
followed chain, as the consensus client's ``RolledBackPastIntersection``
requires (``.../MiniProtocol/ChainSync/Client.hs:1579``); a point below the
window's anchor is ``rollback``.

The followed chain. It starts at Origin (``MsgFindIntersect [Origin]``) and
keeps the headers within ``window_slots`` (2160) of its head; older headers
move into the anchor. After a disconnect the follower reconnects and offers
its head, points back at offsets 1, 2, 4, 8 ... and its anchor, as the
consensus client offers points of its fragment. If none is found (the node
dropped them), it starts again from Origin.

Failure kinds of a follower (the monitor's round fails with them; never
agreement): ``unreachable`` (connect refused, DNS failure, connection closed
or reset), ``timeout`` (no handshake, intersection, ``StCanAwait`` or
keep-alive answer in time), ``handshake`` (refused, or an answer with a
version we did not propose or another network magic), ``protocol`` (bytes
that are not CBOR, a message the state does not allow, an SDU in the wrong
direction or for a mini-protocol we do not run, a message over the size
limit, a keep-alive cookie mismatch, version data the Haskell client cannot
decode, a follower thread that no longer runs), ``invalid_header`` (a header that does
not decode or does not extend the chain), ``rollback`` (to a point not on the
followed chain), ``no_intersection`` (the node found none of our points, or
not even Origin), ``syncing`` (connected, not yet at the node's tip for the
first time) and ``lagging`` (the tip the node announced has not been on the
followed chain for longer than ``liveness_timeout``). A failure lasts until
the follower is at the node's tip again.

At the node's tip. The follower is at the tip when the tip in the node's
last message is on the followed chain, whether or not more follows.
``MsgAwaitReply`` (the server's follower has no instruction,
``chainSyncServerForFollower``, ``.../MiniProtocol/ChainSync/Server.hs:
126-142``) is at the tip only on that condition: a Haskell server answers it
only after it has sent every header up to the tip it announced, so an
``MsgAwaitReply`` with the announced tip off the followed chain is a server
that stopped serving its chain (``syncing`` before the first time at the tip,
``lagging`` after ``liveness_timeout`` later). Not "the tip equals the
head": the node-to-node server follows the tentative chain with diffusion
pipelining on (``ChainDB.TentativeChain``,
``ouroboros-consensus-diffusion/.../Network/NodeToNode.hs:869``;
``Storage/ChainDB/API.hs:954-960``), so it sends a pipelined header before
the node has adopted the block, while the tip it sends is the selected
chain's (``ChainDB.getCurrentTip``, ``Server.hs:75``). On the devnet
(cardano-node 11.2.4) every new header arrived with the previous block as the
tip, one block below the head. A tentative header whose body proves invalid
is rolled back by the node, and the follower follows that rollback. After a failure the follower reconnects every
``reconnect_delay`` seconds.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import select
import socket
import struct
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from vibe.tools.oracle import tipmon_cbor as cbor
from vibe.tools.oracle.tipmon_cbor import CBORError, Incomplete, IndefiniteList, Tag

__all__ = [
    "CHAIN_SYNC",
    "FOLLOWER_FAILURES",
    "HANDSHAKE",
    "KEEP_ALIVE",
    "N2N_VERSIONS",
    "Follower",
    "FollowerFailure",
    "FollowerSample",
    "Header",
    "Point",
    "ServerTip",
    "TranscriptRecorder",
    "decode_point",
    "decode_tip",
    "encode_find_intersect",
    "encode_propose_versions",
    "parse_header",
]

HANDSHAKE, CHAIN_SYNC, KEEP_ALIVE = 0, 2, 8
#: NodeToNodeV_14 and V_15: what cardano-node 11.2.4 accepts (module docstring).
N2N_VERSIONS = (14, 15)
RESPONDER_BIT = 0x8000
SDU_HEADER = struct.Struct(">IHH")
#: We send far less; the socket bearer's SDU size.
MAX_SDU_PAYLOAD = 12288
#: maxTransmissionUnit (Handshake/Codec.hs:55) and smallByteLimit (Limits.hs:108-109).
BYTE_LIMITS = {HANDSHAKE: 4 * 1440, CHAIN_SYNC: 0xFFFF, KEEP_ALIVE: 0xFFFF}
#: shortWait (Limits.hs:111-112) and maxChainSyncTimeout (ChainSync/Codec.hs:62-63).
SHORT_WAIT_S = 10.0
MUST_REPLY_S = 911.0
WINDOW_SLOTS = 2160
#: Era index -> header body length (Praos 10 fields, TPraos 15).
SHELLEY_ERAS = {1: 15, 2: 15, 3: 15, 4: 15, 5: 10, 6: 10, 7: 10}
#: Failure kinds a follower reports (module docstring).
FOLLOWER_FAILURES = (
    "unreachable",
    "timeout",
    "handshake",
    "protocol",
    "invalid_header",
    "rollback",
    "no_intersection",
    "syncing",
    "lagging",
)
_U64 = 1 << 64

#: A point: ``None`` is Origin, otherwise ``(slot, 32-byte hash)``.
Point = tuple[int, bytes] | None


class FollowerFailure(Exception):
    """A classified failure that ends a session."""

    def __init__(self, kind: str, detail: str) -> None:
        super().__init__(f"{kind}: {detail}")
        self.kind = kind
        self.detail = detail[:300]


def _protocol(detail: str) -> FollowerFailure:
    return FollowerFailure("protocol", detail)


@dataclass(frozen=True, slots=True)
class Header:
    """A followed header: hash (Blake2b-256 of its bytes), slot, block, parent, era.

    ``era`` is the ``NS`` index of ``CardanoEras`` the header was sent with.
    """

    hash: bytes
    slot: int
    block: int
    prev: bytes | None  # None: the parent is genesis
    era: int

    @property
    def point(self) -> tuple[int, bytes]:
        return (self.slot, self.hash)

    def to_json(self) -> list[object]:
        return [
            self.hash.hex(),
            self.slot,
            self.block,
            None if self.prev is None else self.prev.hex(),
            self.era,
        ]

    @classmethod
    def from_json(cls, row: Sequence[object]) -> Header:
        h, slot, block, prev, era = row
        return cls(
            bytes.fromhex(str(h)),
            int(slot),  # type: ignore[call-overload]
            int(block),  # type: ignore[call-overload]
            None if prev is None else bytes.fromhex(str(prev)),
            int(era),  # type: ignore[call-overload]
        )


@dataclass(frozen=True, slots=True)
class ServerTip:
    """The tip a node announced: its point and block number."""

    point: Point
    block: int


# ---------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------


def encode_propose_versions(magic: int, versions: Sequence[int] = N2N_VERSIONS) -> bytes:
    """``MsgProposeVersions``: initiator-only, no peer sharing, no query; keys ascending."""
    vd = [magic, True, 0, False]
    return cbor.dumps([0, {v: vd for v in sorted(versions)}])


def _encode_point(p: Point) -> list[object]:
    return [] if p is None else [p[0], p[1]]


def encode_find_intersect(points: Sequence[Point]) -> bytes:
    """``MsgFindIntersect [4, points]`` with the points as the Haskell client writes them.

    The codec's own ``encodeList`` (ChainSync/Codec.hs:125, :204-207) writes
    ``[]`` for no point and an indefinite-length array otherwise; its
    ``decodeList`` takes either (:209-214), so a Haskell server accepts both,
    but the monitor sends what a Haskell peer sends.
    """
    pts = [_encode_point(p) for p in points]
    return cbor.dumps([4, IndefiniteList(pts) if pts else []])


REQUEST_NEXT = cbor.dumps([0])


def encode_keep_alive(cookie: int) -> bytes:
    return cbor.dumps([0, cookie])


def _uint(x: object, what: str, bound: int = _U64) -> int:
    if type(x) is not int or not 0 <= x < bound:
        raise _protocol(f"{what} is not an unsigned integer below {bound}: {x!r}"[:200])
    return x


def decode_point(x: object) -> Point:
    """``[]`` is Origin, ``[slot, hash]`` a block point (Block.hs:417-427); hashes are 32 bytes."""
    if not isinstance(x, list):
        raise _protocol(f"a point is not a list: {x!r}"[:200])
    if not x:
        return None
    if len(x) != 2:
        raise _protocol(f"a point has {len(x)} fields")
    slot = _uint(x[0], "a point's slot")
    if not isinstance(x[1], bytes) or len(x[1]) != 32:
        raise _protocol(f"a point's hash is not 32 bytes: {x[1]!r}"[:200])
    return (slot, x[1])


def decode_tip(x: object) -> ServerTip:
    """``[point, blockNo]`` (Block.hs:302-325)."""
    if not isinstance(x, list) or len(x) != 2:
        raise _protocol(f"a tip is not [point, blockNo]: {x!r}"[:200])
    return ServerTip(decode_point(x[0]), _uint(x[1], "a tip's block number"))


def _invalid(detail: str) -> FollowerFailure:
    return FollowerFailure("invalid_header", detail)


def parse_header(x: object) -> Header:
    """A ``MsgRollForward`` header: ``[era, #6.24(bytes)]`` for a Shelley-family era."""
    if not isinstance(x, list) or len(x) != 2 or type(x[0]) is not int:
        raise _invalid(f"not an [era, header] pair: {x!r}"[:200])
    era, payload = x
    if era == 0:
        raise _invalid("a Byron header (era 0): the monitor follows Shelley-family eras only")
    body_len = SHELLEY_ERAS.get(era)
    if body_len is None:
        raise _invalid(f"unknown era index {era}")
    if not isinstance(payload, Tag) or payload.tag != 24 or not isinstance(payload.value, bytes):
        raise _invalid("the header is not CBOR-in-CBOR bytes (#6.24)")
    raw = payload.value
    try:
        hdr = cbor.loads(raw, indefinite=True)
    except CBORError as e:
        raise _invalid(f"the header bytes do not decode: {e}") from None
    if not isinstance(hdr, list) or len(hdr) != 2 or not isinstance(hdr[0], list):
        raise _invalid("the header is not [header body, signature]")
    body = hdr[0]
    if len(body) != body_len:
        raise _invalid(f"era {era} header body has {len(body)} fields, not {body_len}")
    block, slot, prev = body[0], body[1], body[2]
    if type(block) is not int or not 0 <= block < _U64:
        raise _invalid(f"block number {block!r}"[:100])
    if type(slot) is not int or not 0 <= slot < _U64:
        raise _invalid(f"slot {slot!r}"[:100])
    if prev is not None and not (isinstance(prev, bytes) and len(prev) == 32):
        raise _invalid(f"prev hash {prev!r}"[:100])
    return Header(hashlib.blake2b(raw, digest_size=32).digest(), slot, block, prev, era)


def _frame(msg: object, state: str) -> tuple[int, int]:
    """``(key, length)`` of a message frame: a definite list starting with its key."""
    if not isinstance(msg, list) or not msg or type(msg[0]) is not int:
        raise _protocol(f"{state}: not a message frame: {msg!r}"[:200])
    return msg[0], len(msg)


# ---------------------------------------------------------------------------
# The mux connection
# ---------------------------------------------------------------------------


class _KeepAlive:
    """The keep-alive client: one request at a time, a cookie per request."""

    __slots__ = ("conn", "interval", "timeout", "cookies", "outstanding", "next_due", "rtt")

    def __init__(
        self, conn: _Mux, interval: float, timeout: float, cookies: Iterator[int], now: float
    ) -> None:
        self.conn = conn
        self.interval = interval
        self.timeout = timeout
        self.cookies = cookies
        self.outstanding: tuple[int, float] | None = None
        self.next_due = now
        self.rtt: float | None = None

    def next_event(self) -> float:
        if self.outstanding is not None:
            return self.outstanding[1] + self.timeout
        return self.next_due

    def service(self, now: float) -> None:
        if self.outstanding is not None:
            if now - self.outstanding[1] > self.timeout:
                raise FollowerFailure("timeout", f"no keep-alive response in {self.timeout:g} s")
        elif now >= self.next_due:
            cookie = next(self.cookies) & 0xFFFF
            self.conn.send(KEEP_ALIVE, encode_keep_alive(cookie))
            self.outstanding = (cookie, now)

    def handle(self, msg: object, now: float) -> None:
        key, n = _frame(msg, "keep-alive StServer")
        if (key, n) != (1, 2):
            raise _protocol(f"keep-alive: unexpected message key {key}, length {n}")
        cookie = _uint(msg[1], "a keep-alive cookie", 1 << 16)  # type: ignore[index]
        if self.outstanding is None:
            raise _protocol("keep-alive: a response with no request outstanding")
        if cookie != self.outstanding[0]:
            raise _protocol(
                f"keep-alive: cookie {cookie} answers request {self.outstanding[0]}"
                " (KeepAliveCookieMissmatch)"
            )
        self.rtt = now - self.outstanding[1]
        self.outstanding = None
        self.next_due = now + self.interval


class _Mux:
    """One TCP bearer as the initiator: SDU framing, per-protocol buffers, deadlines."""

    def __init__(
        self,
        sock: socket.socket,
        clock: Callable[[], float],
        stopped: threading.Event,
        recorder: Callable[[str, bytes], None] | None,
    ) -> None:
        self.sock = sock
        self.clock = clock
        self.stopped = stopped
        self.recorder = recorder
        self.raw = bytearray()
        self.bufs: dict[int, bytearray] = {HANDSHAKE: bytearray()}
        self.ka: _KeepAlive | None = None
        self.t0 = time.monotonic()

    def open(self, protocols: Sequence[int]) -> None:
        """After the handshake only these mini-protocols may carry data."""
        self.bufs = {p: self.bufs.get(p, bytearray()) for p in protocols}

    def send(self, proto: int, payload: bytes) -> None:
        if len(payload) > MAX_SDU_PAYLOAD:
            raise ValueError("message larger than one SDU")
        ts = int((time.monotonic() - self.t0) * 1e6) & 0xFFFFFFFF
        sdu = SDU_HEADER.pack(ts, proto, len(payload)) + payload
        if self.recorder is not None:
            self.recorder("c", sdu)
        try:
            self.sock.sendall(sdu)
        except OSError as e:
            raise FollowerFailure("unreachable", f"send failed: {e}") from None

    def _feed(self, data: bytes) -> None:
        self.raw += data
        while len(self.raw) >= SDU_HEADER.size:
            _ts, num, length = SDU_HEADER.unpack_from(self.raw)
            if length == 0:
                raise _protocol("a zero-length SDU (short SDU, Mux/Codec.hs:82-83)")
            end = SDU_HEADER.size + length
            if len(self.raw) < end:
                return
            sdu = bytes(self.raw[:end])
            del self.raw[:end]
            if self.recorder is not None:
                self.recorder("s", sdu)
            proto = num & 0x7FFF
            if not num & RESPONDER_BIT:
                raise _protocol(f"an SDU for mini-protocol {proto} in the initiator direction")
            buf = self.bufs.get(proto)
            if buf is None:
                raise _protocol(f"an SDU for mini-protocol {proto}, which is not running")
            buf += sdu[SDU_HEADER.size :]

    def pop(self, proto: int) -> object | None:
        """The next whole message on ``proto``, if its buffer holds one."""
        buf = self.bufs[proto]
        if not buf:
            return None
        try:
            msg, end = cbor.load_prefix(buf)
        except Incomplete:
            if len(buf) > BYTE_LIMITS[proto]:
                raise _protocol(
                    f"mini-protocol {proto}: a message over {BYTE_LIMITS[proto]} bytes"
                ) from None
            return None
        except CBORError as e:
            raise _protocol(f"mini-protocol {proto}: {e}") from None
        if end > BYTE_LIMITS[proto]:
            raise _protocol(f"mini-protocol {proto}: a message over {BYTE_LIMITS[proto]} bytes")
        del buf[:end]
        return msg

    def wait(self, proto: int, timeout: float | None, state: str) -> object:
        """Block until a message on ``proto``, servicing keep-alive meanwhile."""
        deadline = None if timeout is None else self.clock() + timeout
        while True:
            if self.ka is not None:
                while (m := self.pop(KEEP_ALIVE)) is not None:
                    self.ka.handle(m, self.clock())
            msg = self.pop(proto)
            if msg is not None:
                return msg
            now = self.clock()
            if deadline is not None and now >= deadline:
                raise FollowerFailure("timeout", f"no answer in {state} within {timeout:g} s")
            if self.ka is not None:
                self.ka.service(now)
            if self.stopped.is_set():
                raise _Stopped
            limits = [0.25]
            if deadline is not None:
                limits.append(deadline - now)
            if self.ka is not None:
                limits.append(self.ka.next_event() - now)
            try:
                ready, _, _ = select.select([self.sock], [], [], max(0.0, min(limits)))
            except (OSError, ValueError) as e:
                raise FollowerFailure("unreachable", f"socket closed: {e}") from None
            if ready:
                try:
                    data = self.sock.recv(65536)
                except OSError as e:
                    raise FollowerFailure("unreachable", f"receive failed: {e}") from None
                if not data:
                    raise FollowerFailure("unreachable", "the node closed the connection")
                self._feed(data)


class _Stopped(Exception):  # noqa: N818
    pass


# ---------------------------------------------------------------------------
# The follower
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FollowerSample:
    """One snapshot: the followed head (``None`` is genesis) or a failure, and new headers."""

    ok: bool
    head: Header | None
    error: str | None
    detail: str | None
    rtt_s: float
    tip_block: int | None
    new_headers: tuple[Header, ...]


class Follower:
    """Follows one node's chain in a thread; :meth:`snapshot` reads it at any time."""

    def __init__(
        self,
        name: str,
        connect: Callable[[], socket.socket],
        magic: int,
        *,
        window_slots: int = WINDOW_SLOTS,
        liveness_timeout: float = 5.0,
        keepalive_interval: float = 1.0,
        reply_timeout: float = SHORT_WAIT_S,
        must_reply_timeout: float | None = MUST_REPLY_S,
        reconnect_delay: float = 1.0,
        versions: Sequence[int] = N2N_VERSIONS,
        clock: Callable[[], float] = time.monotonic,
        recorder: Callable[[str, bytes], None] | None = None,
        cookies: Iterator[int] | None = None,
        max_sessions: int | None = None,
    ) -> None:
        self.name = name
        self._connect_fn = connect
        self.magic = magic
        self.window_slots = window_slots
        self.liveness_timeout = liveness_timeout
        self.keepalive_interval = keepalive_interval
        self.reply_timeout = reply_timeout
        self.must_reply_timeout = must_reply_timeout
        self.reconnect_delay = reconnect_delay
        self.versions = tuple(sorted(versions))
        self.clock = clock
        self.recorder = recorder
        self.cookies = cookies if cookies is not None else itertools.count()
        self.max_sessions = max_sessions
        self._lock = threading.Lock()
        self._stopped = threading.Event()
        self._thread: threading.Thread | None = None
        self._sock: socket.socket | None = None
        # The followed chain: the anchor (None: Origin) and the headers after it.
        self._anchor: Header | None = None
        self._anchor_origin = True
        self._chain: deque[Header] = deque()
        self._outbox: list[Header] = []
        self._tip: ServerTip | None = None
        self._following = False
        self._synced = False
        self._lag_since: float | None = None
        self._failure: tuple[str, str] | None = None
        self._mux: _Mux | None = None
        self.version: int | None = None
        self.stats = {"sessions": 0, "forward": 0, "backward": 0, "await": 0, "failures": 0}
        self.last_failure: tuple[str, str] | None = None

    # -- the chain ---------------------------------------------------------------

    def _head(self) -> Header | None:
        return self._chain[-1] if self._chain else self._anchor

    def head(self) -> Header | None:
        with self._lock:
            return self._head()

    def chain(self) -> list[Header]:
        """The followed headers, oldest first (the anchor excluded)."""
        with self._lock:
            return list(self._chain)

    def _head_point(self) -> Point:
        h = self._head()
        return None if h is None else h.point

    def _select_points(self) -> list[Point]:
        """The head, points at offsets 1, 2, 4 ... back, and the anchor (or Origin)."""
        pts: list[Point] = []
        n = len(self._chain)
        off = 0
        while off < n:
            pts.append(self._chain[n - 1 - off].point)
            off = 1 if off == 0 else 2 * off
        if self._anchor is not None:
            pts.append(self._anchor.point)
        elif self._anchor_origin:
            pts.append(None)
        return pts

    def _reset_to_origin(self) -> None:
        self._chain.clear()
        self._anchor = None
        self._anchor_origin = True

    def _truncate_to(self, p: Point, why: str) -> None:
        """Make ``p`` the head: it must be on the followed chain (or its anchor)."""
        if p is None:
            if not self._anchor_origin:
                raise FollowerFailure("rollback", f"{why} to Origin, below the followed window")
            self._chain.clear()
            return
        for i in range(len(self._chain) - 1, -1, -1):
            if self._chain[i].point == p:
                for _ in range(len(self._chain) - 1 - i):
                    self._chain.pop()
                return
        if self._anchor is not None and self._anchor.point == p:
            self._chain.clear()
            return
        raise FollowerFailure(
            "rollback",
            f"{why} to slot {p[0]} {p[1].hex()[:16]}, which is not on the followed chain",
        )

    def _prune(self) -> None:
        head = self._head()
        if head is None:
            return
        floor = head.slot - self.window_slots
        while len(self._chain) > 1 and self._chain[0].slot < floor:
            self._anchor = self._chain.popleft()
            self._anchor_origin = False

    def _on_chain(self, p: Point) -> bool:
        """Is point ``p`` the head, a followed header, or the anchor?"""
        if p is None:
            return self._anchor_origin
        slot, hash_ = p
        for h in reversed(self._chain):
            if h.slot < slot:
                break
            if h.slot == slot and h.hash == hash_:
                return True
        a = self._anchor
        return a is not None and a.slot == slot and a.hash == hash_

    def _at_tip(self) -> None:
        self._synced = True
        self._failure = None
        self._lag_since = None

    def _update_tip(self, tip: ServerTip, now: float) -> None:
        self._tip = tip
        if self._on_chain(tip.point):
            self._at_tip()
        elif self._synced and self._lag_since is None:
            self._lag_since = now

    def _roll_forward(self, h: Header, tip: ServerTip) -> None:
        with self._lock:
            head = self._head()
            if head is None:
                if not self._anchor_origin:
                    raise _invalid("no anchor")  # pragma: no cover - the anchor is kept
                if h.prev is not None:
                    raise _invalid(
                        "the first header's prev hash is not genesis"
                        f" (UnexpectedPrevHash, {h.prev.hex()[:16]})"
                    )
            else:
                if h.prev != head.hash:
                    got = "genesis" if h.prev is None else h.prev.hex()[:16]
                    raise _invalid(
                        f"block {h.block} at slot {h.slot}: prev hash {got} is not the head"
                        f" {head.hash.hex()[:16]} (UnexpectedPrevHash)"
                    )
                if h.block != head.block + 1:
                    raise _invalid(
                        f"block number {h.block} after {head.block} (UnexpectedBlockNo)"
                    )
                if h.slot <= head.slot:
                    raise _invalid(f"slot {h.slot} after {head.slot} (UnexpectedSlotNo)")
                if h.era < head.era:
                    # The HFC validates a header against the ledger view's era
                    # at its slot and refuses another era
                    # (HardForkEnvelopeErrWrongEra, consensus 88ae3dbc
                    # HardFork/Combinator/Ledger.hs:395-403). The monitor has no
                    # ledger view; what it can check is that the era never goes
                    # back along the chain, which that check implies.
                    raise _invalid(
                        f"block {h.block} at slot {h.slot}: era {h.era} after era {head.era},"
                        " a past era (HardForkEnvelopeErrWrongEra)"
                    )
            self._chain.append(h)
            self._outbox.append(h)
            self.stats["forward"] += 1
            self._prune()
            self._update_tip(tip, self.clock())

    def _roll_backward(self, p: Point, tip: ServerTip) -> None:
        with self._lock:
            self._truncate_to(p, "MsgRollBackward")
            self.stats["backward"] += 1
            self._update_tip(tip, self.clock())

    # -- the session -------------------------------------------------------------

    def _fail(self, kind: str, detail: str) -> None:
        with self._lock:
            self._failure = (kind, detail)
            self.last_failure = (kind, detail)
            self.stats["failures"] += 1
            self._following = False
            self._synced = False
            self._lag_since = None

    def _connect(self) -> socket.socket:
        try:
            return self._connect_fn()
        except TimeoutError:
            raise FollowerFailure("timeout", "connect timed out") from None
        except OSError as e:
            raise FollowerFailure("unreachable", f"cannot connect: {e}") from None

    def _session(self) -> None:
        sock = self._connect()
        self._sock = sock
        try:
            sock.settimeout(None)
            mux = _Mux(sock, self.clock, self._stopped, self.recorder)
            self._mux = mux
            self._handshake(mux)
            mux.open((CHAIN_SYNC, KEEP_ALIVE))
            mux.ka = _KeepAlive(
                mux, self.keepalive_interval, self.liveness_timeout, self.cookies, self.clock()
            )
            mux.ka.service(self.clock())
            self._intersect(mux)
            with self._lock:
                self._following = True
            self._follow(mux)
        finally:
            self._sock = None
            self._mux = None
            try:
                sock.close()
            except OSError:
                pass

    def _handshake(self, mux: _Mux) -> None:
        mux.send(HANDSHAKE, encode_propose_versions(self.magic, self.versions))
        msg = mux.wait(HANDSHAKE, self.reply_timeout, "handshake StConfirm")
        key, n = _frame(msg, "handshake StConfirm")
        m: list[object] = msg  # type: ignore[assignment]
        if (key, n) == (1, 3):
            v = m[1]
            if type(v) is not int or v not in self.versions:
                raise FollowerFailure(
                    "handshake", f"accepted version {v!r}, which we did not propose"
                )
            vd = m[2]
            if (
                not isinstance(vd, list)
                or len(vd) != 4
                or type(vd[0]) is not int
                or type(vd[1]) is not bool
                or type(vd[2]) is not int
                or type(vd[3]) is not bool
            ):
                raise FollowerFailure("handshake", f"version data {vd!r} is not V14 data"[:200])
            if not 0 <= vd[0] <= 0xFFFFFFFF:
                raise FollowerFailure(
                    "handshake", f"networkMagic out of bound: {vd[0]} (Version.hs:201-203)"
                )
            if vd[2] not in (0, 1):
                raise FollowerFailure(
                    "handshake", f"peerSharing is out of bound: {vd[2]} (Version.hs:210-213)"
                )
            if vd[0] != self.magic:
                raise FollowerFailure(
                    "handshake", f"network magic {vd[0]}, not {self.magic} (version data mismatch)"
                )
            self.version = v
            return
        if (key, n) == (2, 2):
            raise FollowerFailure("handshake", f"refused: {m[1]!r}"[:200])
        if (key, n) == (3, 2):
            raise FollowerFailure("handshake", "a query reply to a proposal that did not query")
        if (key, n) == (0, 2):
            raise FollowerFailure(
                "handshake", "a version proposal in StConfirm (simultaneous open)"
            )
        raise _protocol(f"handshake StConfirm: unexpected message key {key}, length {n}")

    def _intersect(self, mux: _Mux) -> None:
        while True:
            with self._lock:
                points = self._select_points()
            mux.send(CHAIN_SYNC, encode_find_intersect(points))
            msg = mux.wait(CHAIN_SYNC, self.reply_timeout, "chain-sync StIntersect")
            key, n = _frame(msg, "chain-sync StIntersect")
            m: list[object] = msg  # type: ignore[assignment]
            if (key, n) == (5, 3):
                p, tip = decode_point(m[1]), decode_tip(m[2])
                if p not in points:
                    raise _protocol("MsgIntersectFound names a point we did not offer")
                with self._lock:
                    self._truncate_to(p, "MsgIntersectFound")
                    self._tip = tip
                return
            if (key, n) == (6, 2):
                tip = decode_tip(m[1])
                if points == [None]:
                    raise FollowerFailure(
                        "no_intersection",
                        "MsgIntersectNotFound for [Origin], the start of every chain",
                    )
                with self._lock:
                    self._failure = (
                        "no_intersection",
                        f"none of {len(points)} followed points is on the node's chain;"
                        " following again from Origin",
                    )
                    self.last_failure = self._failure
                    self._reset_to_origin()
                continue
            raise _protocol(f"chain-sync StIntersect: unexpected message key {key}, length {n}")

    def _follow(self, mux: _Mux) -> None:
        while True:
            if mux.bufs[CHAIN_SYNC]:
                raise _protocol("chain-sync: a message while the client has agency (StIdle)")
            mux.send(CHAIN_SYNC, REQUEST_NEXT)
            msg = mux.wait(CHAIN_SYNC, self.reply_timeout, "chain-sync StNext StCanAwait")
            key, n = _frame(msg, "chain-sync StNext")
            if (key, n) == (1, 1):
                with self._lock:
                    self.stats["await"] += 1
                    # MsgAwaitReply: the server's follower has nothing to send.
                    # A Haskell server gets there only after every header up to
                    # the tip it announced, so that tip is on the followed chain
                    # (one pipelined header may be past it); if it is not, the
                    # server stopped serving its own chain: not at the tip.
                    if self._tip is None or self._on_chain(self._tip.point):
                        self._at_tip()
                    elif self._synced and self._lag_since is None:
                        self._lag_since = self.clock()
                msg = mux.wait(
                    CHAIN_SYNC, self.must_reply_timeout, "chain-sync StNext StMustReply"
                )
                key, n = _frame(msg, "chain-sync StNext StMustReply")
                if (key, n) == (1, 1):
                    raise _protocol("chain-sync: MsgAwaitReply in StNext StMustReply")
            m: list[object] = msg  # type: ignore[assignment]
            if (key, n) == (2, 3):
                self._roll_forward(parse_header(m[1]), decode_tip(m[2]))
            elif (key, n) == (3, 3):
                self._roll_backward(decode_point(m[1]), decode_tip(m[2]))
            else:
                raise _protocol(f"chain-sync StNext: unexpected message key {key}, length {n}")
            if mux.ka is not None:
                mux.ka.service(self.clock())
            if self._stopped.is_set():
                raise _Stopped

    def _run(self) -> None:
        while not self._stopped.is_set():
            if self.max_sessions is not None and self.stats["sessions"] >= self.max_sessions:
                return
            self.stats["sessions"] += 1
            with self._lock:
                self._following = False
                self._synced = False
                self._lag_since = None
            try:
                self._session()
            except _Stopped:
                return
            except FollowerFailure as f:
                if self._stopped.is_set():
                    return
                self._fail(f.kind, f.detail)
            except Exception as e:  # noqa: BLE001 - a follower bug is a failure, never a crash
                self._fail("protocol", f"follower error: {e!r}")
            if self._stopped.wait(self.reconnect_delay):
                return

    # -- control -----------------------------------------------------------------

    def start(self) -> Follower:
        self._thread = threading.Thread(target=self._run, name=f"follow-{self.name}", daemon=True)
        self._thread.start()
        return self

    def stop(self, timeout: float = 2.0) -> None:
        self._stopped.set()
        sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout)

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def snapshot(self, *, drain: bool = True) -> FollowerSample:
        """The follower's state now, and the headers it added since the last snapshot.

        ``drain=False`` leaves the new headers for the next snapshot (a peek).
        """
        with self._lock:
            now = self.clock()
            new = tuple(self._outbox)
            if drain:
                self._outbox = []
            tip_block = None if self._tip is None else self._tip.block
            head = self._head()
            mux = self._mux
            rtt = mux.ka.rtt if mux is not None and mux.ka is not None else None
            rtt_s = 0.0 if rtt is None else rtt
            thread = self._thread
            if thread is not None and not thread.is_alive() and self._failure is None:
                # The follower no longer follows (stopped, or a thread that
                # ended): its last head is not a reading of the node now.
                return FollowerSample(
                    False, None, "protocol", "the follower is not running", rtt_s, tip_block, new
                )
            if not (self._following and self._synced):
                if self._failure is not None:
                    kind, detail = self._failure
                elif self._following:
                    kind, detail = "syncing", "following, not yet at the node's tip"
                else:
                    kind, detail = "syncing", "connecting"
                return FollowerSample(False, None, kind, detail, rtt_s, tip_block, new)
            if self._lag_since is not None and now - self._lag_since > self.liveness_timeout:
                return FollowerSample(
                    False,
                    None,
                    "lagging",
                    f"behind the node's tip (block {tip_block}) for {now - self._lag_since:.1f} s",
                    rtt_s,
                    tip_block,
                    new,
                )
            return FollowerSample(True, head, None, None, rtt_s, tip_block, new)


def tcp_connect(host: str, port: int, timeout: float) -> Callable[[], socket.socket]:
    """A connect function for :class:`Follower`: TCP to ``host:port`` within ``timeout``."""

    def connect() -> socket.socket:
        s = socket.create_connection((host, port), timeout=timeout)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return s

    return connect


class TranscriptRecorder:
    """Writes every SDU of a session to a JSONL transcript (``tipmon follow --record``).

    The first line describes the run, then one line per SDU: seconds since the
    start, the direction (``c`` client to node, ``s`` node to client) and the
    SDU bytes in hex (header and payload). No address is written.
    """

    def __init__(self, path: Path, meta: dict[str, object]) -> None:
        self.fh = path.open("w")
        self.t0 = time.monotonic()
        self.lock = threading.Lock()
        self.fh.write(json.dumps({"transcript": 1, **meta}, sort_keys=True) + "\n")

    def __call__(self, direction: str, sdu: bytes) -> None:
        with self.lock:
            t = round(time.monotonic() - self.t0, 4)
            self.fh.write(json.dumps({"t": t, "dir": direction, "sdu": sdu.hex()}) + "\n")
            self.fh.flush()

    def close(self) -> None:
        with self.lock:
            self.fh.close()
