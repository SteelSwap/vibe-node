"""The chain-sync follower (m7.0.7b, VNODE-643) against a scripted fake node.

Docker-free. The fake node speaks the node-to-node mux over a socket pair and
encodes its messages with cbor2, independently of the follower's own CBOR
module. Each test scripts one side of the protocol (ouroboros-network f4bf3dd0:
Handshake/Codec.hs, ChainSync/Type.hs and Codec.hs, KeepAlive/Codec.hs,
network-mux Codec.hs) and checks the follower's agency, messages, followed
chain and failure kinds.
"""

from __future__ import annotations

import hashlib
import queue
import socket
import struct
import threading
import time

import cbor2
import pytest

from vibe.tools.oracle import tipmon_follow as tf
from vibe.tools.oracle.tipmon import FollowerPool, NodeSpec, TipMon

MAGIC = 42
VD = [MAGIC, True, 0, False]
SDU = struct.Struct(">IHH")


# ---------------------------------------------------------------------------
# Headers
# ---------------------------------------------------------------------------


def praos_header_bytes(block: int, slot: int, prev: bytes | None, salt: bytes = b"a") -> bytes:
    """A Conway-shaped header: [10-field body, KES signature] (Praos/BlockHeader.hs:192-221)."""
    body = [
        block,
        slot,
        prev,
        b"\x11" * 32,
        b"\x22" * 32,
        [salt * 8, b"\x33" * 80],
        1024,
        b"\x44" * 32,
        [b"\x55" * 32, 0, 0, b"\x66" * 64],
        [10, 0],
    ]
    return cbor2.dumps([body, b"\x77" * 448])


class H:
    """A test header: its wire form, hash and point."""

    def __init__(self, block: int, slot: int, prev: H | None, salt: bytes = b"a", era: int = 6):
        self.block, self.slot = block, slot
        self.raw = praos_header_bytes(block, slot, None if prev is None else prev.hash, salt)
        self.hash = hashlib.blake2b(self.raw, digest_size=32).digest()
        self.wire = [era, cbor2.CBORTag(24, self.raw)]

    @property
    def point(self):
        return [self.slot, self.hash]

    def tip(self):
        return [self.point, self.block]


def chain(n: int, start: H | None = None, salt: bytes = b"a", slot_step: int = 5) -> list[H]:
    out: list[H] = []
    prev = start
    for _ in range(n):
        block = 0 if prev is None else prev.block + 1
        slot = 1 if prev is None else prev.slot + slot_step
        prev = H(block, slot, prev, salt)
        out.append(prev)
    return out


ORIGIN_TIP = [[], 0]


# ---------------------------------------------------------------------------
# The fake node
# ---------------------------------------------------------------------------


class FakeNode:
    """The responder end of one connection, scripted from the test thread."""

    def __init__(self, *, answer_keepalive: bool = True) -> None:
        self.mine, self.theirs = socket.socketpair()
        self.answer_keepalive = answer_keepalive
        self.inbox: dict[int, queue.Queue] = {p: queue.Queue() for p in (0, 2, 8)}
        self.sdus: list[tuple[int, int]] = []  # (raw mode|proto word, length) of client SDUs
        self.keepalives = 0
        self.closed = threading.Event()
        self.lock = threading.Lock()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        buf = b""
        try:
            while True:
                data = self.mine.recv(65536)
                if not data:
                    break
                buf += data
                while len(buf) >= 8:
                    _ts, word, n = SDU.unpack_from(buf)
                    if len(buf) < 8 + n:
                        break
                    payload, buf = buf[8 : 8 + n], buf[8 + n :]
                    self.sdus.append((word, n))
                    msg = cbor2.loads(payload)
                    proto = word & 0x7FFF
                    if proto == 8 and self.answer_keepalive:
                        self.keepalives += 1
                        self.send(8, [1, msg[1]])
                    else:
                        self.inbox[proto].put(msg)
        except OSError:
            pass
        self.closed.set()

    def connect(self) -> socket.socket:
        return self.theirs

    def expect(self, proto: int, timeout: float = 3.0):
        return self.inbox[proto].get(timeout=timeout)

    def send(self, proto: int, obj, *, responder: bool = True) -> None:
        self.send_raw(proto, cbor2.dumps(obj), responder=responder)

    def send_raw(self, proto: int, payload: bytes, *, responder: bool = True) -> None:
        word = proto | (0x8000 if responder else 0)
        with self.lock:
            try:
                self.mine.sendall(SDU.pack(0, word, len(payload)) + payload)
            except OSError:
                pass

    def close(self) -> None:
        try:
            self.mine.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.mine.close()

    # -- protocol steps ---------------------------------------------------------

    def accept(self, version: int = 15, vd=None) -> None:
        assert self.expect(0) == [0, {14: VD, 15: VD}]
        self.send(0, [1, version, VD if vd is None else vd])

    def intersect_origin(self, tip=ORIGIN_TIP) -> None:
        assert self.expect(2) == [4, [[]]]
        self.send(2, [5, [], tip])

    def next(self, reply, timeout: float = 3.0) -> None:
        assert self.expect(2, timeout) == [0]
        self.send(2, reply)


def follower(nodes, **kw) -> tf.Follower:
    """A follower whose connects hand out the fake nodes in turn."""
    it = iter(nodes)

    def connect():
        try:
            return next(it).connect()
        except StopIteration:
            raise ConnectionRefusedError("no more fake nodes") from None

    opts = dict(
        reply_timeout=2.0,
        liveness_timeout=1.0,
        keepalive_interval=0.2,
        reconnect_delay=0.05,
        clock=time.monotonic,
    )
    opts.update(kw)
    return tf.Follower("node", connect, MAGIC, **opts).start()


def wait_for(f: tf.Follower, pred, timeout: float = 3.0):
    """Poll snapshots until ``pred`` holds; return the last snapshot and all new headers."""
    end = time.monotonic() + timeout
    seen = []
    while True:
        s = f.snapshot()
        seen.extend(s.new_headers)
        if pred(s):
            return s, seen
        if time.monotonic() > end:
            raise AssertionError(f"timed out; last snapshot {s}")
        time.sleep(0.01)


def synced_at(h: H):
    return lambda s: s.ok and s.head is not None and s.head.hash == h.hash


def failed(kind: str):
    return lambda s: not s.ok and s.error == kind


def start_following(node: FakeNode, f_chain: list[H], tip: H | None = None) -> None:
    """Handshake, intersect at Origin, roll back to Origin and forward through ``f_chain``."""
    tip_ = (tip or f_chain[-1]).tip() if f_chain or tip else ORIGIN_TIP
    node.accept()
    node.intersect_origin(tip_)
    node.next([3, [], tip_])
    for h in f_chain:
        node.next([2, h.wire, tip_])


# ---------------------------------------------------------------------------
# Handshake
# ---------------------------------------------------------------------------


def test_the_handshake_proposes_v14_and_v15_initiator_only_from_the_initiator_side():
    node = FakeNode()
    f = follower([node])
    try:
        assert node.expect(0) == [0, {14: VD, 15: VD}]
        word, _ = node.sdus[0]
        assert word == 0  # handshake, initiator direction (Mux/Codec.hs:52-53)
        node.send(0, [1, 14, VD])
        assert node.expect(2) == [4, [[]]]  # FindIntersect [Origin]
        assert f.version == 14
    finally:
        f.stop()


@pytest.mark.parametrize(
    "reply,detail",
    [
        ([2, [0, [16]]], "refused"),
        ([2, [2, 15, "no"]], "refused"),
        ([1, 16, [MAGIC, True, 0, False, False]], "did not propose"),
        ([1, 15, [7, True, 0, False]], "network magic 7"),
        ([1, 15, [MAGIC, True, 0]], "not V14 data"),
        ([3, {14: VD}], "query reply"),
        ([0, {14: VD}], "simultaneous open"),
    ],
)
def test_a_handshake_that_does_not_accept_our_proposal_is_a_handshake_failure(reply, detail):
    node = FakeNode()
    f = follower([node], max_sessions=1)
    try:
        assert node.expect(0)[0] == 0
        node.send(0, reply)
        s, _ = wait_for(f, failed("handshake"))
        assert detail in s.detail
    finally:
        f.stop()


def test_handshake_garbage_is_a_protocol_failure():
    node = FakeNode()
    f = follower([node], max_sessions=1)
    try:
        node.expect(0)
        node.send_raw(0, b"\xff\xff")
        wait_for(f, failed("protocol"))
    finally:
        f.stop()


def test_no_handshake_answer_is_a_timeout():
    node = FakeNode()
    f = follower([node], max_sessions=1, reply_timeout=0.3)
    try:
        node.expect(0)
        s, _ = wait_for(f, failed("timeout"))
        assert "handshake" in s.detail
    finally:
        f.stop()


def test_a_refused_connection_is_unreachable():
    f = follower([], max_sessions=1)
    try:
        wait_for(f, failed("unreachable"))
    finally:
        f.stop()


# ---------------------------------------------------------------------------
# Chain-sync: following, agency, rollbacks
# ---------------------------------------------------------------------------


def test_the_follower_follows_from_origin_to_the_tip_and_waits():
    node = FakeNode()
    c = chain(4)
    f = follower([node])
    try:
        node.accept()
        node.intersect_origin(c[1].tip())
        # Peeks (drain=False): a draining snapshot here would take c[0] out of the
        # new headers when the follower is quick, and the check below would miss it.
        s = f.snapshot(drain=False)
        assert not s.ok and s.error == "syncing"
        node.next(
            [3, [], c[1].tip()]
        )  # the Haskell server's first answer: back to the intersection
        node.next([2, c[0].wire, c[1].tip()])
        s = f.snapshot(drain=False)
        assert (s.ok, s.error) == (False, "syncing")  # behind the announced tip
        node.next([2, c[1].wire, c[1].tip()])
        s, new = wait_for(f, synced_at(c[1]))
        assert [h.hash for h in new] == [c[0].hash, c[1].hash]
        assert (s.head.block, s.head.slot, s.head.prev) == (1, c[1].slot, c[0].hash)
        # At the tip: MsgAwaitReply, then the next block when it is forged.
        node.next([1])
        time.sleep(0.1)
        assert f.snapshot().ok
        node.send(2, [2, c[2].wire, c[2].tip()])
        wait_for(f, synced_at(c[2]))
        node.next([2, c[3].wire, c[3].tip()])
        s, _ = wait_for(f, synced_at(c[3]))
        assert [h.block for h in f.chain()] == [0, 1, 2, 3]
        assert f.stats["await"] == 1 and node.keepalives >= 1
    finally:
        f.stop()


def test_the_followed_hash_is_blake2b_256_of_the_header_bytes():
    raw = praos_header_bytes(0, 1, None)
    h = tf.parse_header([6, tf.Tag(24, raw)])
    assert h.hash == hashlib.blake2b(raw, digest_size=32).digest()
    assert (h.block, h.slot, h.prev) == (0, 1, None)


@pytest.mark.parametrize(
    "bad",
    [
        "intersect-found-in-next",
        "await-twice",
        "wrong-length",
        "unknown-key",
        "two-answers",
        "not-a-frame",
    ],
)
def test_a_message_the_state_does_not_allow_is_a_protocol_failure(bad):
    node = FakeNode()
    c = chain(2)
    f = follower([node], max_sessions=1)
    try:
        start_following(node, c[:1], tip=c[0])
        wait_for(f, synced_at(c[0]))
        assert node.expect(2) == [0]
        if bad == "intersect-found-in-next":
            node.send(2, [5, [], c[0].tip()])
        elif bad == "await-twice":
            node.send(2, [1])
            node.send(2, [1])
        elif bad == "wrong-length":
            node.send(2, [2, c[1].wire])
        elif bad == "unknown-key":
            node.send(2, [9])
        elif bad == "two-answers":
            # Two answers to one request in one SDU: the second arrives while
            # the client has agency (StIdle).
            two = cbor2.dumps([2, c[1].wire, c[1].tip()]) + cbor2.dumps([1])
            node.send_raw(2, two)
        elif bad == "not-a-frame":
            node.send(2, 5)
        wait_for(f, failed("protocol"))
    finally:
        f.stop()


@pytest.mark.parametrize(
    "make,detail",
    [
        (lambda c: H(2, c[1].slot + 1, c[0]).wire, "UnexpectedPrevHash"),
        (lambda c: H(3, c[1].slot + 1, c[1]).wire, "UnexpectedBlockNo"),
        (lambda c: H(2, c[1].slot, c[1]).wire, "UnexpectedSlotNo"),
        (lambda c: [0, [[0, 1], cbor2.CBORTag(24, b"\x80")]], "Byron"),
        (lambda c: [9, cbor2.CBORTag(24, c[1].raw)], "unknown era"),
        (lambda c: [6, c[1].raw], "#6.24"),
        (lambda c: [6, cbor2.CBORTag(24, c[1].raw + b"\x00")], "do not decode"),
        (lambda c: [2, cbor2.CBORTag(24, c[1].raw)], "not 15"),
        (lambda c: [6, cbor2.CBORTag(24, cbor2.dumps([[1, 2], b""]))], "fields"),
        (lambda c: [5, cbor2.CBORTag(24, H(2, c[1].slot + 1, c[1]).raw)], "past era"),
    ],
)
def test_a_header_that_does_not_extend_the_followed_chain_is_invalid(make, detail):
    node = FakeNode()
    c = chain(2)
    f = follower([node], max_sessions=1)
    try:
        start_following(node, c, tip=c[1])
        wait_for(f, synced_at(c[1]))
        node.next([2, make(c), [[999, b"\x01" * 32], 9]])
        s, _ = wait_for(f, failed("invalid_header"))
        assert detail in s.detail, s.detail
    finally:
        f.stop()


def test_a_header_may_move_to_a_later_era_and_the_era_is_kept_per_header():
    """The era index may grow along the chain (a hard fork), never shrink."""
    node = FakeNode()
    c = chain(2)
    babbage = [5, cbor2.CBORTag(24, c[1].raw)]
    nxt = H(2, c[1].slot + 1, c[1])  # era 6 (Conway)
    f = follower([node], max_sessions=1)
    try:
        node.accept()
        node.intersect_origin(nxt.tip())
        node.next([3, [], nxt.tip()])
        node.next([2, [5, cbor2.CBORTag(24, c[0].raw)], nxt.tip()])
        node.next([2, babbage, nxt.tip()])
        node.next([2, nxt.wire, nxt.tip()])
        wait_for(f, synced_at(nxt))
        assert [h.era for h in f._chain] == [5, 5, 6]
    finally:
        f.stop()


def test_the_first_header_from_origin_must_have_a_genesis_parent():
    node = FakeNode()
    c = chain(2)
    f = follower([node], max_sessions=1)
    try:
        node.accept()
        node.intersect_origin(c[1].tip())
        node.next([3, [], c[1].tip()])
        node.next([2, c[1].wire, c[1].tip()])
        s, _ = wait_for(f, failed("invalid_header"))
        assert "genesis" in s.detail
    finally:
        f.stop()


def test_a_rollback_on_the_followed_chain_moves_the_head_back_and_a_fork_extends_it():
    node = FakeNode()
    c = chain(5)
    fork = chain(2, start=c[2], salt=b"b")
    f = follower([node])
    try:
        start_following(node, c)
        wait_for(f, synced_at(c[4]))
        node.next([3, c[2].point, fork[1].tip()])
        s = f.snapshot()
        node.next([2, fork[0].wire, fork[1].tip()])
        node.next([2, fork[1].wire, fork[1].tip()])
        wait_for(f, synced_at(fork[1]))
        assert [h.hash for h in f.chain()] == [h.hash for h in c[:3] + fork]
        assert f.stats["backward"] == 2
        assert s is not None
    finally:
        f.stop()


def test_a_rollback_to_a_point_not_on_the_followed_chain_is_a_rollback_failure():
    node = FakeNode()
    c = chain(3)
    other = chain(2, salt=b"z")
    f = follower([node], max_sessions=1)
    try:
        start_following(node, c)
        wait_for(f, synced_at(c[2]))
        node.next([3, other[1].point, other[1].tip()])
        s, _ = wait_for(f, failed("rollback"))
        assert "not on the followed chain" in s.detail
    finally:
        f.stop()


def test_a_rollback_past_the_window_is_a_rollback_failure():
    """The chain keeps ``window_slots`` below its head; older headers become the anchor."""
    node = FakeNode()
    c = chain(30)  # slots 1, 6, ..., 146
    f = follower([node], max_sessions=1, window_slots=20)
    try:
        start_following(node, c)
        wait_for(f, synced_at(c[29]))
        kept = f.chain()
        assert kept[0].slot >= c[29].slot - 20 - 5 and len(kept) <= 6
        # The anchor (the last header dropped) is still a valid rollback point...
        node.next([3, c[24].point, c[24].tip()])
        wait_for(f, synced_at(c[24]))
        # ...but anything below it is past the window, Origin included.
        node.next([3, c[3].point, c[3].tip()])
        s, _ = wait_for(f, failed("rollback"))
        assert "not on the followed chain" in s.detail
    finally:
        f.stop()


def test_a_rollback_to_origin_after_the_window_moved_is_a_rollback_failure():
    node = FakeNode()
    c = chain(10)
    f = follower([node], max_sessions=1, window_slots=10)
    try:
        start_following(node, c)
        wait_for(f, synced_at(c[9]))
        node.next([3, [], ORIGIN_TIP])
        s, _ = wait_for(f, failed("rollback"))
        assert "Origin" in s.detail
    finally:
        f.stop()


# ---------------------------------------------------------------------------
# Liveness, reconnects and intersections
# ---------------------------------------------------------------------------


def test_a_closed_connection_is_unreachable_then_the_follower_reconnects_from_its_chain():
    first, second = FakeNode(), FakeNode()
    c = chain(12)
    f = follower([first, second])
    try:
        start_following(first, c[:10])
        wait_for(f, synced_at(c[9]))
        first.close()
        wait_for(f, failed("unreachable"))
        second.accept()
        msg = second.expect(2)
        # Head, then offsets 1, 2, 4, 8 back, then Origin (the chain starts there).
        assert msg == [4, [c[i].point for i in (9, 8, 7, 5, 1)] + [[]]]
        second.send(2, [5, c[9].point, c[11].tip()])
        second.next([3, c[9].point, c[11].tip()])
        assert not f.snapshot().ok  # still the failure until at the tip again
        second.next([2, c[10].wire, c[11].tip()])
        second.next([2, c[11].wire, c[11].tip()])
        s, new = wait_for(f, synced_at(c[11]))
        assert [h.block for h in f.chain()] == list(range(12))
    finally:
        f.stop()


def test_no_intersection_on_reconnect_starts_again_from_origin():
    first, second = FakeNode(), FakeNode()
    c = chain(3)
    f = follower([first, second])
    try:
        start_following(first, c)
        wait_for(f, synced_at(c[2]))
        first.close()
        second.accept()
        assert second.expect(2)[0] == 4
        second.send(2, [6, c[0].tip()])  # the node lost our points (a wiped database)
        assert second.expect(2) == [4, [[]]]
        s = f.snapshot()
        assert (s.ok, s.error) == (False, "no_intersection")
        second.send(2, [5, [], c[0].tip()])
        second.next([3, [], c[0].tip()])
        second.next([2, c[0].wire, c[0].tip()])
        wait_for(f, synced_at(c[0]))
    finally:
        f.stop()


def test_intersect_not_found_for_origin_is_no_intersection():
    """A server that cannot find Origin (the start of every chain) is broken."""
    node = FakeNode()
    f = follower([node], max_sessions=1)
    try:
        node.accept()
        assert node.expect(2) == [4, [[]]]
        node.send(2, [6, ORIGIN_TIP])
        wait_for(f, failed("no_intersection"))
    finally:
        f.stop()


def test_an_intersection_we_did_not_offer_is_a_protocol_failure():
    node = FakeNode()
    c = chain(2)
    f = follower([node], max_sessions=1)
    try:
        node.accept()
        node.expect(2)
        node.send(2, [5, c[1].point, c[1].tip()])
        wait_for(f, failed("protocol"))
    finally:
        f.stop()


def test_an_unanswered_keep_alive_is_a_timeout():
    """A paused node: the connection stays open and nothing answers."""
    node = FakeNode(answer_keepalive=False)
    c = chain(1)
    f = follower([node], max_sessions=1, liveness_timeout=0.4)
    try:
        start_following(node, c)
        wait_for(f, synced_at(c[0]))
        node.next([1])  # at the tip: no chain-sync deadline now
        s, _ = wait_for(f, failed("timeout"))
        assert "keep-alive" in s.detail
    finally:
        f.stop()


def test_no_answer_to_request_next_is_a_timeout():
    node = FakeNode()
    c = chain(1)
    f = follower([node], max_sessions=1, reply_timeout=0.3)
    try:
        start_following(node, c)
        wait_for(f, synced_at(c[0]))
        s, _ = wait_for(f, failed("timeout"))
        assert "StCanAwait" in s.detail
    finally:
        f.stop()


def test_a_follower_behind_the_announced_tip_for_too_long_is_lagging():
    node = FakeNode()
    c = chain(3)
    f = follower([node], max_sessions=1, liveness_timeout=0.3, reply_timeout=5.0)
    try:
        start_following(node, c[:1])
        wait_for(f, synced_at(c[0]))
        node.next([2, c[1].wire, c[2].tip()])  # the node is already at block 2
        s, _ = wait_for(f, lambda s: s.tip_block == 2)
        assert s.ok and s.head.hash == c[1].hash  # briefly behind: still its head
        s, _ = wait_for(f, failed("lagging"))
        assert "block 2" in s.detail
    finally:
        f.stop()


def test_a_pipelined_header_ahead_of_the_announced_tip_is_at_the_tip():
    """With diffusion pipelining the node sends a header before it adopts the block.

    The tip in each MsgRollForward is the selected chain's, one block below
    the header (ChainSync/Server.hs:75, NodeToNode.hs:869; seen on every
    header from cardano-node 11.2.4 on the devnet).
    """
    node = FakeNode()
    c = chain(4)
    f = follower([node], max_sessions=1, liveness_timeout=0.2, reply_timeout=5.0)
    try:
        start_following(node, c[:1])
        wait_for(f, synced_at(c[0]))
        for prev, h in zip(c, c[1:]):
            node.next([2, h.wire, prev.tip()])
        node.next([1])
        s, _ = wait_for(f, synced_at(c[3]))
        time.sleep(0.5)
        s = f.snapshot()
        assert s.ok and s.head.hash == c[3].hash and s.tip_block == 2
    finally:
        f.stop()


def test_an_announced_tip_on_another_fork_at_the_same_height_is_lagging_if_it_persists():
    node = FakeNode()
    c = chain(2)
    other = H(1, c[1].slot, c[0], salt=b"z")
    f = follower([node], max_sessions=1, liveness_timeout=0.3, reply_timeout=5.0)
    try:
        start_following(node, c[:1])
        wait_for(f, synced_at(c[0]))
        node.next([2, c[1].wire, other.tip()])  # the node switched; no rollback follows
        s, _ = wait_for(f, failed("lagging"))
        assert "block 1" in s.detail
    finally:
        f.stop()


def test_a_keep_alive_cookie_mismatch_is_a_protocol_failure():
    node = FakeNode(answer_keepalive=False)
    f = follower([node], max_sessions=1)
    try:
        node.accept()
        ka = node.expect(8)
        node.send(8, [1, (ka[1] + 1) & 0xFFFF])
        s, _ = wait_for(f, failed("protocol"))
        assert "cookie" in s.detail
    finally:
        f.stop()


@pytest.mark.parametrize(
    "send,detail",
    [
        (lambda n: n.send(2, [1], responder=False), "initiator direction"),
        (lambda n: n.send(3, [0]), "not running"),
        (lambda n: n.mine.sendall(SDU.pack(0, 0x8002, 0)), "zero-length"),
        (
            lambda n: [
                n.send_raw(
                    2, (b"\x5a" + (70000).to_bytes(4, "big") + b"\x00" * 12000)[i : i + 12000]
                )
                for i in range(0, 12005, 12000)
            ],
            "over 65535",
        ),
    ],
)
def test_bad_sdus_are_protocol_failures(send, detail):
    node = FakeNode()
    c = chain(1)
    f = follower([node], max_sessions=1)
    try:
        start_following(node, c)
        wait_for(f, synced_at(c[0]))
        assert node.expect(2) == [0]
        send(node)
        if detail == "over 65535":
            for _ in range(5):
                node.send_raw(2, b"\x00" * 12000)
        s, _ = wait_for(f, failed("protocol"))
        assert detail in s.detail, s.detail
    finally:
        f.stop()


def test_a_crash_inside_the_follower_is_a_failure_not_a_dead_thread():
    node = FakeNode()
    f = follower([node], max_sessions=1)
    f._intersect = None  # type: ignore[assignment] - calling it raises TypeError
    try:
        node.accept()
        s, _ = wait_for(f, failed("protocol"))
        assert "follower error" in s.detail
    finally:
        f.stop()


# ---------------------------------------------------------------------------
# The monitor on followers
# ---------------------------------------------------------------------------


def test_the_monitor_judges_followed_chains_through_the_follower_pool():
    """Two Haskell fakes on one chain, a vibe fake one block behind: every round agrees."""
    c = chain(3)
    fakes = {"haskell-node-1": FakeNode(), "haskell-node-2": FakeNode(), "vibe": FakeNode()}
    nodes = [
        NodeSpec.parse("haskell-node-1=haskell:n2n:h1:3001"),
        NodeSpec.parse("haskell-node-2=haskell:n2n:h2:3001"),
        NodeSpec.parse("vibe=vibe:n2n:v:3001"),
    ]
    pool = FollowerPool(
        nodes, MAGIC, probe_timeout_s=1.0, keepalive_s=0.2, connect=lambda n: fakes[n.name].connect
    ).start()
    t = [1000.0]
    mon = TipMon(nodes, lambda n: None, source=pool, clock=lambda: t[0], grace_s=0.0)
    try:
        start_following(fakes["haskell-node-1"], c)
        start_following(fakes["haskell-node-2"], c)
        start_following(fakes["vibe"], c[:2], tip=c[1])
        for f, h in zip(pool.followers.values(), (c[2], c[2], c[1]), strict=True):
            end = time.monotonic() + 3
            while f.head() is None or f.head().hash != h.hash or not f.snapshot(drain=False).ok:
                assert time.monotonic() < end
                time.sleep(0.01)
        rounds = []
        for _ in range(3):
            rounds.append(mon.poll())
            t[0] += 1.0
        mon.finish()
        d = mon.summary.to_dict(t[0])
        assert d["rule"] == "ancestry" and d["format"] == 3
        assert d["classes"]["control"]["agreed"] == d["classes"]["control"]["rounds"] == 3
        assert d["classes"]["vibe"]["agreed"] == 3
        assert d["pairs"]["haskell-node-1|vibe"]["match"] == {"ancestor": 3}
        assert rounds[0].format == 2 and len(rounds[0].headers) == 3  # each header once
        assert rounds[0].samples["vibe"].tip.block == 1
    finally:
        pool.stop()


# ---------------------------------------------------------------------------
# The m7.0.7b review
# ---------------------------------------------------------------------------


def test_find_intersect_lists_its_points_as_the_haskell_client_encodes_them():
    """``encodeList``: an indefinite array for one point or more, ``[]`` for none.

    ChainSync/Codec.hs:125 and :204-207 (ouroboros-network f4bf3dd0). A node
    whose server decodes only one form must fail the monitor as it would fail
    a Haskell peer.
    """
    p = (1200, bytes(range(32)))
    assert tf.encode_find_intersect([None]).hex() == "82049f80ff"
    assert tf.encode_find_intersect([]).hex() == "820480"
    assert tf.encode_find_intersect([p, None]) == (
        b"\x82\x04\x9f" + cbor2.dumps([1200, p[1]]) + b"\x80\xff"
    )
    assert cbor2.loads(tf.encode_find_intersect([p, None])) == [4, [[1200, p[1]], []]]


def test_await_reply_with_the_announced_tip_off_the_followed_chain_is_lagging():
    """MsgAwaitReply says the server's follower is at its chain's end.

    A Haskell server reaches it only after sending every header up to the tip
    it announces (Server.hs:126-142), so an AwaitReply while the announced tip
    is not on the followed chain is a server that stopped serving its own
    chain: the follower must not call that "at the tip".
    """
    node = FakeNode()
    c = chain(3)
    f = follower([node], max_sessions=1, liveness_timeout=0.3, reply_timeout=5.0)
    try:
        start_following(node, c[:1])
        wait_for(f, synced_at(c[0]))
        node.next([2, c[1].wire, c[2].tip()])  # the node says it is at block 2
        node.next([1])  # ... and then that it has nothing more
        s, _ = wait_for(f, failed("lagging"))
        assert "block 2" in s.detail
        time.sleep(0.4)
        assert f.snapshot().error == "lagging"  # it lasts while the stall does
    finally:
        f.stop()


def test_await_reply_at_origin_with_a_tip_ahead_is_never_at_the_tip():
    """A server that announces a chain and then serves none of it (genesis forever)."""
    node = FakeNode()
    c = chain(3)
    f = follower([node], max_sessions=1, liveness_timeout=0.3, reply_timeout=5.0)
    try:
        node.accept()
        node.intersect_origin(c[2].tip())
        node.next([3, [], c[2].tip()])
        node.next([1])
        time.sleep(0.6)
        s = f.snapshot()
        assert not s.ok and s.error == "syncing"
    finally:
        f.stop()


@pytest.mark.parametrize(
    "vd,detail",
    [
        ([MAGIC, True, 2, False], "peerSharing"),  # decodePeerSharing: 0 or 1 (Version.hs:210-213)
        ([MAGIC, True, -1, False], "peerSharing"),
        ([2**32 + MAGIC, True, 0, False], "networkMagic"),  # decodeNetworkMagic (:201-203)
    ],
)
def test_version_data_the_haskell_client_cannot_decode_is_a_handshake_failure(vd, detail):
    node = FakeNode()
    f = follower([node], max_sessions=1)
    try:
        assert node.expect(0)[0] == 0
        node.send(0, [1, 15, vd])
        s, _ = wait_for(f, failed("handshake"))
        assert detail in s.detail, s.detail
    finally:
        f.stop()


def test_a_follower_whose_thread_ended_is_a_failure_not_a_frozen_head():
    node = FakeNode()
    c = chain(1)
    f = follower([node])
    try:
        start_following(node, c)
        node.next([1])
        wait_for(f, synced_at(c[0]))
        dead = threading.Thread(target=lambda: None)
        dead.start()
        dead.join()
        f._thread = dead  # as if the thread had died while at the tip
        s = f.snapshot()
        assert not s.ok and s.error == "protocol" and "not running" in s.detail
    finally:
        f.stop()


def test_await_reply_and_the_next_header_in_one_sdu_and_a_header_split_over_sdus():
    node = FakeNode()
    c = chain(3)
    f = follower([node])
    try:
        start_following(node, c[:1])
        wait_for(f, synced_at(c[0]))
        assert node.expect(2) == [0]
        node.send_raw(2, cbor2.dumps([1]) + cbor2.dumps([2, c[1].wire, c[1].tip()]))
        wait_for(f, synced_at(c[1]))
        assert node.expect(2) == [0]
        msg = cbor2.dumps([2, c[2].wire, c[2].tip()])
        for i in range(0, len(msg), 7):
            node.send_raw(2, msg[i : i + 7])
            time.sleep(0.002)
        wait_for(f, synced_at(c[2]))
    finally:
        f.stop()


@pytest.mark.parametrize("what", ["chain-sync", "keep-alive"])
def test_a_flooding_server_is_a_protocol_failure_and_never_hangs(what):
    node = FakeNode()
    c = chain(1)
    f = follower([node], max_sessions=1)
    try:
        start_following(node, c)
        wait_for(f, synced_at(c[0]))
        msg = [1] if what == "chain-sync" else [1, 7]
        payload = cbor2.dumps(msg) * 50
        for _ in range(40):
            node.send_raw(2 if what == "chain-sync" else 8, payload)
        wait_for(f, failed("protocol"))
    finally:
        f.stop()
