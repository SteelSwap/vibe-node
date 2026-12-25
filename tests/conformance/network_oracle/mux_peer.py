"""An adversarial node-to-node peer that speaks raw mux SDUs.

The harness that the network lane (M7.7.2, 7.7.3, 7.7.4, 7.7.7, 7.7.9,
7.7.13) uses to run the *same* byte-level script against a Haskell node and
against vibe-node, and compare what each does: answer, keep the connection, or
tear it down.

Standard library only, so it also runs on the devnet host's own ``python3``
(3.11 or later, where asyncio timeouts raise the builtin TimeoutError).

Wire formats (ouroboros-network f4bf3dd0, paths under vendor/ouroboros-network/):

* SDU: u32 timestamp, u16 direction bit | mini-protocol number, u16 length,
  big endian; the initiator sends with the bit clear
  (network-mux/src/Network/Mux/Codec.hs:39-53). A Haskell node reads any
  length up to 65,535 per SDU; a zero length is ``SDUDecodeError``
  (Codec.hs:75-83).
* N2N mini-protocol numbers: handshake 0, chain-sync 2, block-fetch 3,
  tx-submission 4, keep-alive 8, peer-sharing 10
  (cardano-diffusion/lib/Cardano/Network/NodeToNode.hs).
* handshake ``MsgProposeVersions [0, {14: vd, 15: vd}]`` with the V14 version
  data ``[networkMagic, initiatorOnlyDiffusionMode, peerSharing, query]``;
  the reply is ``MsgAcceptVersion [1, version, vd]`` or ``MsgRefuse [2, ...]``
  (cardano-diffusion/protocols/cddl/specs/handshake-node-to-node-v14.cddl,
  node-to-node-version-data-v14.cddl).
"""

from __future__ import annotations

import asyncio
import struct
import time
from dataclasses import dataclass, field

HANDSHAKE = 0
CHAIN_SYNC = 2
BLOCK_FETCH = 3
TX_SUBMISSION = 4
KEEP_ALIVE = 8
PEER_SHARING = 10

HEADER = struct.Struct(">IHH")
DIR_BIT = 0x8000


# ---------------------------------------------------------------------------
# Minimal CBOR (definite lengths only), enough for the handshake
# ---------------------------------------------------------------------------


def _head(major: int, n: int) -> bytes:
    if n < 24:
        return bytes([major << 5 | n])
    for ai, fmt in ((24, ">B"), (25, ">H"), (26, ">I"), (27, ">Q")):
        if n < 1 << (8 * struct.calcsize(fmt)):
            return bytes([major << 5 | ai]) + struct.pack(fmt, n)
    raise ValueError(n)


def cbor(obj: object) -> bytes:
    """Encode ints, bools, lists and int-keyed dicts (keys in insertion order)."""
    if obj is True:
        return b"\xf5"
    if obj is False:
        return b"\xf4"
    if isinstance(obj, int):
        return _head(0, obj) if obj >= 0 else _head(1, -1 - obj)
    if isinstance(obj, list):
        return _head(4, len(obj)) + b"".join(cbor(x) for x in obj)
    if isinstance(obj, dict):
        return _head(5, len(obj)) + b"".join(cbor(k) + cbor(v) for k, v in obj.items())
    raise TypeError(type(obj))


def first_uint_in_array(data: bytes) -> int | None:
    """The first element of a definite CBOR array of small uints, or None."""
    if len(data) < 2 or data[0] >> 5 != 4:
        return None
    b = data[1]
    return b if b < 24 else None


def msg_propose_versions(
    magic: int,
    versions: tuple[int, ...] = (14, 15),
    *,
    initiator_only: bool = True,
    peer_sharing: int = 0,
    query: bool = False,
) -> bytes:
    """``MsgProposeVersions`` with V14-format version data for every version."""
    vd = [magic, initiator_only, peer_sharing, query]
    return cbor([0, {v: vd for v in versions}])


# ---------------------------------------------------------------------------
# The peer
# ---------------------------------------------------------------------------


@dataclass
class Sdu:
    """One SDU as read from the wire."""

    timestamp: int
    num: int
    from_initiator: bool
    payload: bytes


def encode_sdu(num: int, payload: bytes, *, initiator: bool = True, timestamp: int = 0) -> bytes:
    word = num if initiator else num | DIR_BIT
    return HEADER.pack(timestamp & 0xFFFFFFFF, word, len(payload)) + payload


@dataclass
class Teardown:
    """How a connection ended, as seen from the peer."""

    torn_down: bool
    how: str  # "eof", "reset" or "open"
    after_s: float
    received: list[Sdu] = field(default_factory=list)


class AdversarialPeer:
    """A raw TCP peer: write any bytes, read SDUs, watch for the teardown."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer

    @classmethod
    async def connect(cls, host: str, port: int, timeout: float = 5.0) -> AdversarialPeer:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
        return cls(reader, writer)

    async def send_raw(self, data: bytes) -> None:
        self.writer.write(data)
        await self.writer.drain()

    async def send_sdu(
        self, num: int, payload: bytes, *, initiator: bool = True, timestamp: int = 0
    ) -> None:
        await self.send_raw(encode_sdu(num, payload, initiator=initiator, timestamp=timestamp))

    async def read_sdu(self, timeout: float) -> Sdu:
        header = await asyncio.wait_for(self.reader.readexactly(HEADER.size), timeout)
        ts, word, length = HEADER.unpack(header)
        payload = await asyncio.wait_for(self.reader.readexactly(length), timeout)
        return Sdu(ts, word & 0x7FFF, (word & DIR_BIT) == 0, payload)

    async def n2n_handshake(
        self,
        magic: int,
        versions: tuple[int, ...] = (14, 15),
        *,
        initiator_only: bool = True,
        timeout: float = 5.0,
    ) -> tuple[bool, bytes]:
        """Propose ``versions``; return (accepted, the reply's bytes)."""
        await self.send_sdu(
            HANDSHAKE, msg_propose_versions(magic, versions, initiator_only=initiator_only)
        )
        reply = await self.read_sdu(timeout)
        if reply.num != HANDSHAKE:
            raise RuntimeError(f"expected a handshake reply, got protocol {reply.num}")
        return first_uint_in_array(reply.payload) == 1, reply.payload

    async def wait_teardown(self, timeout: float) -> Teardown:
        """Read (and keep) whatever arrives until the peer closes or ``timeout``."""
        start = time.monotonic()
        received: list[Sdu] = []
        deadline = start + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                return Teardown(False, "open", time.monotonic() - start, received)
            try:
                received.append(await self.read_sdu(left))
            except TimeoutError:
                return Teardown(False, "open", time.monotonic() - start, received)
            except asyncio.IncompleteReadError:
                return Teardown(True, "eof", time.monotonic() - start, received)
            except (ConnectionResetError, BrokenPipeError):
                return Teardown(True, "reset", time.monotonic() - start, received)

    async def close(self) -> None:
        self.writer.close()
        try:
            await self.writer.wait_closed()
        except (ConnectionError, OSError):
            pass


# ---------------------------------------------------------------------------
# Scripts: the same steps against any target
# ---------------------------------------------------------------------------

#: The keep-alive ingress budget of a Haskell node-to-node connection:
#: ``ingressLimitWithMargin (framedSize 1280)`` = 1288 + 1288 div 10 = 1416
#: (cardano-diffusion/lib/Cardano/Network/NodeToNode.hs:343-352, 498-501).
HASKELL_KEEP_ALIVE_INGRESS_LIMIT = 1416


@dataclass(frozen=True)
class Script:
    """A named adversarial script and the outcome Haskell's mux implies.

    ``steps`` are ``(num, payload, initiator)`` SDUs sent after an accepted
    handshake. ``expect_teardown`` is what the Haskell source says must
    happen; the recorded vectors say what a Haskell node did.
    """

    name: str
    steps: tuple[tuple[int, bytes, bool], ...]
    expect_teardown: bool
    haskell_ref: str


SCRIPTS: tuple[Script, ...] = (
    Script(
        "unknown-mini-protocol",
        ((99, b"\x80", True),),
        True,
        "UnknownMiniProtocol (network-mux Ingress.hs:130)",
    ),
    Script(
        "keep-alive-ingress-flood",
        # 1,366 valid MsgKeepAlive [0, 7] messages (4,098 bytes) in one SDU. Every
        # byte decodes, so only an ingress budget can end the connection: Haskell's
        # keep-alive budget is ingressLimitWithMargin (framedSize 1280) = 1,416 bytes
        # (cardano-diffusion NodeToNode.hs:497-500). Garbage bytes would also be
        # torn down by the codec's DecoderFailure and so prove nothing about the
        # budget.
        ((KEEP_ALIVE, cbor([0, 7]) * 1366, True),),
        True,
        "IngressQueueOverRun past maximumIngressQueue (Ingress.hs:146-161)",
    ),
    Script(
        "zero-length-sdu",
        ((KEEP_ALIVE, b"", True),),
        True,
        'SDUDecodeError "short SDU" (Codec.hs:75-83)',
    ),
    Script(
        "peer-sharing-not-negotiated",
        # MsgShareRequest [0, 10] (peer-sharing.cddl) after proposing
        # PeerSharingDisabled: the agreed peerSharing is Disabled
        # (PeerSharingDisabled <> _, PeerSharing.hs:29-33), so protocol 10 is
        # not in the connection's bundle (cardano-diffusion NodeToNode.hs:325-333).
        ((PEER_SHARING, cbor([0, 10]), True),),
        True,
        "UnknownMiniProtocol 10: peer sharing not agreed (NodeToNode.hs:325-333, Ingress.hs:130)",
    ),
    Script(
        "initiator-only-reverse-direction",
        # MsgKeepAliveResponse [1, 7] with the responder bit set, on a
        # connection that agreed InitiatorOnlyDiffusionMode: the inbound side
        # of a Unidirectional connection registers only ResponderDirection
        # (framework Mux.hs:319-327; ntnDataFlow, NodeToNode.hs:606-610), so
        # the initiator direction of keep-alive is unused.
        ((KEEP_ALIVE, cbor([1, 7]), False),),
        True,
        "InitiatorOnly 8: no initiator direction on an initiator-only connection (Ingress.hs:131-132)",
    ),
    Script(
        "handshake-after-handshake",
        # A second MsgProposeVersions [0, {}] after the accept: the connection
        # handler ran the handshake on the bearer and built the mux from the
        # negotiated bundle only (framework ConnectionHandler.hs:455-458), so
        # mini-protocol 0 is not in the mux.
        ((HANDSHAKE, cbor([0, {}]), True),),
        True,
        "UnknownMiniProtocol 0: the handshake is not in the mux (ConnectionHandler.hs:455-458, Ingress.hs:130)",
    ),
    Script(
        "keep-alive-ping",
        # MsgKeepAlive [0, cookie] (keep-alive.cddl): a valid message.
        ((KEEP_ALIVE, cbor([0, 7]), True),),
        False,
        "control: a valid message keeps the connection",
    ),
)


async def run_script(
    host: str, port: int, magic: int, script: Script, *, settle: float = 5.0
) -> dict:
    """Handshake, send ``script``'s SDUs, and report how the connection ended."""
    peer = await AdversarialPeer.connect(host, port)
    try:
        accepted, reply = await peer.n2n_handshake(magic)
        if not accepted:
            return {"script": script.name, "handshake": "refused", "reply": reply.hex()}
        for num, payload, initiator in script.steps:
            await peer.send_sdu(num, payload, initiator=initiator)
        td = await peer.wait_teardown(settle)
        return {
            "script": script.name,
            "handshake": "accepted",
            "torn_down": td.torn_down,
            "how": td.how,
            "after_s": round(td.after_s, 3),
            "replies": [[s.num, s.from_initiator, s.payload.hex()] for s in td.received],
        }
    finally:
        await peer.close()
