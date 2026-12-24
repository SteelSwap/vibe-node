"""The chain-sync follower on bytes recorded from the devnet (m7.0.7b, VNODE-643).

Docker-free. ``recorded/transcripts/`` holds what ``tipmon follow --record``
exchanged with two cardano-node 11.2.4 block producers and with vibe-node (a
keyless relay) on the devnet (``manifest.json``). A replay node plays the
node's side back SDU for SDU, byte for byte, and checks that the follower
sends the bytes it sent then. One exception: the capture predates the
follower writing ``MsgFindIntersect``'s points as the Haskell client's
``encodeList`` does (an indefinite array, ChainSync/Codec.hs:204-207; the
m7.0.7b review), so a ``MsgFindIntersect`` must carry the recorded points in
that encoding (``reencoded``). The follower must end on the chain the Haskell
node reported (``cardano-cli query tip`` after the capture), follow the
Haskell node's rollback, stay at the tip although every header arrives with
the previous block as the tip (the tentative chain), and classify vibe's
answer as the Haskell mux would. The CBOR module is cross-checked with cbor2
on every recorded message.
"""

from __future__ import annotations

import json
import socket
import struct
import threading
import time
from pathlib import Path

import cbor2
import pytest

from vibe.tools.oracle import tipmon_cbor
from vibe.tools.oracle import tipmon_follow as tf

HERE = Path(__file__).parent / "recorded" / "transcripts"
MANIFEST = json.loads((HERE / "manifest.json").read_text())
SDU = struct.Struct(">IHH")
KEEP_ALIVE = 8


def load(name: str) -> tuple[dict, list[list[tuple[str, int, bytes]]]]:
    """A transcript's header and its sessions: lists of (dir, protocol, raw SDU)."""
    lines = (HERE / f"{name}.jsonl").read_text().splitlines()
    meta = json.loads(lines[0])
    sessions: list[list[tuple[str, int, bytes]]] = []
    for line in lines[1:]:
        e = json.loads(line)
        raw = bytes.fromhex(e["sdu"])
        _ts, word, n = SDU.unpack_from(raw)
        assert len(raw) == 8 + n
        proto = word & 0x7FFF
        if e["dir"] == "c" and proto == 0:
            sessions.append([])
        sessions[-1].append((e["dir"], proto, raw))
    return meta, sessions


def messages(session: list[tuple[str, int, bytes]], direction: str, proto: int) -> list[bytes]:
    """The whole messages one side sent on one mini-protocol, split as CBOR items."""
    buf = b"".join(raw[8:] for d, p, raw in session if d == direction and p == proto)
    out, i = [], 0
    while i < len(buf):
        _, j = tipmon_cbor.load_prefix(buf, i)
        out.append(buf[i:j])
        i = j
    return out


class Replay:
    """The node's side of the recorded sessions, one socket pair per session."""

    def __init__(self, sessions: list[list[tuple[str, int, bytes]]]) -> None:
        self.sessions = list(sessions)
        self.mismatches: list[str] = []
        self.reencoded: list[str] = []
        self.done = threading.Event()

    def connect(self) -> socket.socket:
        if not self.sessions:
            raise ConnectionRefusedError("the recording has no more sessions")
        steps = [s for s in self.sessions.pop(0) if s[1] != KEEP_ALIVE]
        mine, theirs = socket.socketpair()
        last = not self.sessions
        threading.Thread(target=self._serve, args=(mine, steps, last), daemon=True).start()
        return theirs

    def _serve(self, sock: socket.socket, steps, last: bool) -> None:
        buf = b""

        def client_sdu() -> tuple[int, bytes] | None:
            nonlocal buf
            while True:
                while len(buf) >= 8:
                    _ts, word, n = SDU.unpack_from(buf)
                    if len(buf) < 8 + n:
                        break
                    payload, buf = buf[8 : 8 + n], buf[8 + n :]
                    proto = word & 0x7FFF
                    if proto == KEEP_ALIVE:  # answer with the follower's own cookie
                        cookie = cbor2.loads(payload)[1]
                        body = cbor2.dumps([1, cookie])
                        sock.sendall(SDU.pack(0, 0x8000 | KEEP_ALIVE, len(body)) + body)
                        continue
                    return proto, payload
                data = sock.recv(65536)
                if not data:
                    return None
                buf += data

        try:
            pending = b""
            for i, (direction, proto, raw) in enumerate(steps):
                if direction == "s":
                    # The node's consecutive SDUs go out in one write: in the
                    # recording they reached the follower together (vibe's
                    # handshake answer and its tx-submission MsgInit, 40-160 µs
                    # apart). Two writes let the follower read the answer alone
                    # and send MsgFindIntersect before the MsgInit fails it.
                    pending += raw
                    if i + 1 == len(steps) or steps[i + 1][0] != "s":
                        sock.sendall(pending)
                        pending = b""
                    continue
                got = client_sdu()
                if got is None:
                    self.mismatches.append(f"closed before the recorded {raw[8:].hex()}")
                    return
                if got != (proto, raw[8:]) and self._find_intersect_reencoded(got, proto, raw):
                    self.reencoded.append(raw[8:].hex())
                elif got != (proto, raw[8:]):
                    self.mismatches.append(
                        f"sent {got[1].hex()} on {got[0]}, recorded {raw[8:].hex()}"
                    )
            if last:
                self.done.set()
            while (got := client_sdu()) is not None:  # the follower now waits in StMustReply
                self.mismatches.append(f"sent {got[1].hex()} after the recording ended")
        except OSError:
            pass
        finally:
            if last:
                self.done.set()
            sock.close()

    @staticmethod
    def _find_intersect_reencoded(got: tuple[int, bytes], proto: int, raw: bytes) -> bool:
        """``got`` is the recorded (definite) MsgFindIntersect in the Haskell client's encoding."""
        recorded = cbor2.loads(raw[8:])
        if got[0] != proto or proto != 2 or recorded[0] != 4:
            return False
        points = [None if not p else (p[0], p[1]) for p in recorded[1]]
        return got[1] == tf.encode_find_intersect(points)


def replay_follower(name: str, **kw) -> tuple[tf.Follower, Replay]:
    meta, sessions = load(name)
    replay = Replay(sessions)
    opts = dict(
        liveness_timeout=0.3,
        keepalive_interval=0.2,
        reply_timeout=2.0,
        reconnect_delay=0.05,
        max_sessions=len(sessions),
        versions=tuple(meta["versions"]),
    )
    opts.update(kw)
    f = tf.Follower(name, replay.connect, meta["magic"], **opts).start()
    return f, replay


def wait(pred, timeout: float = 5.0) -> None:
    end = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > end:
            raise AssertionError("timed out")
        time.sleep(0.01)


def norm(x):
    """One shape for tipmon_cbor's and cbor2's decodings."""
    if isinstance(x, (tipmon_cbor.Tag, cbor2.CBORTag)):
        return ("tag", x.tag, norm(x.value))
    if isinstance(x, (list, tuple)):
        return tuple(norm(v) for v in x)
    if isinstance(x, dict):
        return ("map", tuple(sorted((norm(k), norm(v)) for k, v in x.items())))
    return x


# ---------------------------------------------------------------------------
# The recording itself
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["haskell-node-1", "haskell-node-2", "vibe-uv-standin"])
def test_the_cbor_module_decodes_every_recorded_message_as_cbor2_does(name):
    _, sessions = load(name)
    count = 0
    for session in sessions:
        for direction in ("c", "s"):
            for proto in (0, 2, 4, KEEP_ALIVE):
                for msg in messages(session, direction, proto):
                    assert norm(tipmon_cbor.loads(msg)) == norm(cbor2.loads(msg))
                    count += 1
    assert count > 0


def test_the_haskell_node_accepts_v15_initiator_only_without_peer_sharing():
    for name in ("haskell-node-1", "haskell-node-2"):
        _, sessions = load(name)
        [reply] = messages(sessions[0], "s", 0)
        # Accept with the agreed data: our magic, initiator-only (min of the two
        # modes), PeerSharingDisabled (local <> remote), no query
        # (cardano-diffusion NodeToNode/Version.hs:134-144).
        assert cbor2.loads(reply) == [1, 15, [42, True, 0, False]]


def test_the_follower_hashes_headers_as_the_haskell_node_does():
    """The followed head's hash is the one cardano-cli query tip reported."""
    _, sessions = load("haskell-node-1")
    qt = MANIFEST["haskell_node_1_query_tip_after_capture"]
    found = None
    for msg in messages(sessions[0], "s", 2):
        m = tipmon_cbor.loads(msg)
        if m[0] == 2:
            h = tf.parse_header(m[1])
            if (h.slot, h.block) == (qt["slot"], qt["block"]):
                found = h
    assert found is not None and found.hash.hex() == qt["hash"]


# ---------------------------------------------------------------------------
# The follower on the recording
# ---------------------------------------------------------------------------


def test_the_follower_replays_a_haskell_node_byte_for_byte_and_ends_on_its_tip():
    qt = MANIFEST["haskell_node_1_query_tip_after_capture"]
    f, replay = replay_follower("haskell-node-1", window_slots=10**6)
    try:
        assert replay.done.wait(10)
        wait(lambda: (h := f.head()) is not None and h.block == qt["block"])
        assert replay.mismatches == []
        assert replay.reencoded == ["82048180"]  # [Origin], now 82 04 9f 80 ff
        head = f.head()
        assert head is not None and head.hash.hex() == qt["hash"] and head.slot == qt["slot"]
        # Contiguous from genesis (the window is opened up here; the devnet's
        # 2160 slots hold all but the first few): each header's parent is the
        # one before it.
        ch = f.chain()
        assert ch[0].block == 0 and ch[0].prev is None
        assert all(b.prev == a.hash and b.block == a.block + 1 for a, b in zip(ch, ch[1:]))
        # The initial MsgRollBackward to Origin, and the slot battle at block 45:
        # the node's own block, then the other pool's in the same slot.
        assert f.stats["backward"] == 2 and f.stats["failures"] == 0
        assert f.version == 15
        # Every new header came with the previous block as the tip (the
        # tentative chain), so the head runs one block ahead of the tip: that
        # is at the tip, not lagging, however long it lasts.
        time.sleep(0.6)
        s = f.snapshot()
        assert s.ok, s
        assert s.head == head and s.tip_block == qt["block"] - 1
    finally:
        f.stop()


def test_the_followed_chains_of_the_two_haskell_nodes_are_one_chain():
    f1, r1 = replay_follower("haskell-node-1", window_slots=10**6)
    f2, r2 = replay_follower("haskell-node-2", window_slots=10**6)
    try:
        assert r1.done.wait(10) and r2.done.wait(10)
        wait(lambda: (h := f1.head()) is not None and h.block == 72)
        wait(lambda: f2.snapshot(drain=False).ok)
        assert r1.mismatches == [] and r2.mismatches == []
        c1 = {h.hash: h for h in f1.chain()}
        c2 = f2.chain()
        # haskell-node-2's head (60 s in) is an ancestor of haskell-node-1's.
        assert c2 and all(h.hash in c1 for h in c2)
        # The block haskell-node-1 rolled back is on neither followed chain.
        battle = [h for h in c1.values() if h.block == 45]
        assert len(battle) == 1 and battle[0].hash == next(h for h in c2 if h.block == 45).hash
    finally:
        f1.stop()
        f2.stop()


def test_vibe_running_tx_submission_on_an_initiator_only_connection_is_a_protocol_failure():
    """The vibe node sends MsgInit on tx-submission from its side of an initiator-only link.

    The Haskell mux delivers an SDU to the mini-protocol in the opposite
    direction; an initiator-only connection runs no responder protocols, so
    it throws ``InitiatorOnly``/``UnknownMiniProtocol`` and closes the
    connection (network-mux ``Ingress.hs:125-132``). The follower does the
    same and reports a classified ``protocol`` failure, never agreement.
    """
    _, sessions = load("vibe-uv-standin")
    [accept] = messages(sessions[0], "s", 0)
    # vibe answers with its own version data (peer sharing on), not the
    # agreed data; a Haskell client checks only the magic (Handshake/Client.hs:
    # 147-172 with NodeToNode/Version.hs:134-144), so the follower accepts it.
    assert cbor2.loads(accept) == [1, 15, [42, True, 1, False]]
    assert [cbor2.loads(m) for m in messages(sessions[0], "s", 4)] == [[6]]
    f, replay = replay_follower("vibe-uv-standin")
    try:
        assert replay.done.wait(10)
        wait(lambda: f.stats["sessions"] == len(sessions) and f.stats["failures"] == len(sessions))
        assert replay.mismatches == []
        # The SDU arrives with the handshake's answer, and the mux fails on it.
        assert f.last_failure == (
            "protocol",
            "an SDU for mini-protocol 4 in the initiator direction",
        )
        s = f.snapshot()
        assert not s.ok and s.error == "protocol" and s.head is None
    finally:
        f.stop()


def test_the_window_keeps_2160_slots_of_the_recorded_chain():
    qt = MANIFEST["haskell_node_1_query_tip_after_capture"]
    f, replay = replay_follower("haskell-node-1")
    try:
        assert replay.done.wait(10)
        wait(lambda: (h := f.head()) is not None and h.block == qt["block"])
        ch = f.chain()
        assert ch[0].slot >= qt["slot"] - tf.WINDOW_SLOTS > 0
        assert ch[0].block > 0
    finally:
        f.stop()
