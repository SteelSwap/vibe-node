#!/usr/bin/env python3
"""Probe a node's N2N per-state byte and time limits as an adversarial peer.

The live half of module m7.7.3 (VNODE-452). The same cases run against a
Haskell cardano-node 11.2.4 and against vibe-node, and
``tests/conformance/test_n2n_limits_differential.py`` compares the two
captures. vibe must close the connection exactly when Haskell does, and never
in a ``waitForever`` state.

Runs in the devnet-init image (Debian's python3 3.13, standard library only)
on the devnet's compose network. See ``n2n_limits_devnet.sh``. Each case opens
a fresh TCP connection, does the N2N handshake as an initiator-only peer at
V14/V15, and acts as the *client* of one mini-protocol, so the node's
*server* side is under test. These are the server limits that consensus
installs (ouroboros-consensus ``Ouroboros/Consensus/Network/NodeToNode.hs:875-971``):

* ``*-oversize-at-limit``: in a state where we have agency, send the first
  ``limit`` bytes of a message that is valid as far as it goes but never
  ends (a MsgFindIntersect with ever more points, a MsgRequestRange whose
  first hash is 10 MB long, a MsgReplyTxIds with ever more ids). Haskell's
  ``runDecoderWithLimit`` (ouroboros-network
  ``framework/lib/Ouroboros/Network/Driver/Limits.hs:281-331``) fails only when
  ``sz > limit``, so the connection must stay open.
* ``*-oversize-over-limit``: the same with ``limit + 1`` bytes. The node must
  close the connection with ``ExceededSizeLimit``.
* ``*-bad-key`` and ``*-bytes-head``: send ``[5, `` (a key no message of the
  state has) or the head of a byte string (where ``decodeListLen`` wants an
  array), and nothing more. Haskell's incremental decoder fails on that
  token (``case (key, len, stok)`` / ``decodeListLen`` in each
  ``Codec.hs``), so the node must close at once, even in ``waitForever``
  states. tx-submission ``StInit`` has no message that can grow (``[6]``),
  so its only size case is ``txsub-init-bytes-head``. The 2.5 MB states
  (``StTxIds``, ``StTxs``) are left to the unit tests: a 2.5 MB prefix can
  also overrun the tx-submission responder's mux ingress queue
  (cardano-diffusion ``Cardano/Network/NodeToNode.hs:436-470``) if the node
  reads slower than we send, which would close the connection for another
  reason.
* ``chainsync-idle-empty-list``: send ``[]`` alone. ``decodeWord`` reads the
  key past the empty array and waits for it, so the connection stays open.
* ``*-silent``: reach a state and send nothing. In ``waitForever`` states the
  connection must stay open for the whole hold. In tx-submission ``StTxs`` and
  ``StTxIds StNonBlocking`` (``shortWait``, ``TxSubmission2/Codec.hs:62-88``)
  it must close about 10 s after the node's request.

A keep-alive client runs on every connection (``MsgKeepAlive [0, cookie]``
at once and then every 20 s; ``KeepAlive/Codec.hs:41-56``). Its server's 97 s
``StClient`` limit therefore never fires, and every "still open" check is a
keep-alive round trip. Sending the first ping at once matters: a responder
starts on demand, at its first byte, and Haskell's connection manager
releases an inbound connection none of whose responders has started after
``ProtocolIdleTimeout`` (``defaultProtocolIdleTimeout = 5``,
ouroboros-network ``framework/lib/Ouroboros/Network/ConnectionManager/Core.hs:279-280``).
Without it, every case that sends nothing would measure that 5 s close
instead of the driver. ``no-miniprotocol-idle`` measures the close itself:
the handshake and nothing else, no keep-alive.

The tx-submission server waits ``TxSubmissionInitDelay`` (60 s by default,
``TxSubmission/Inbound/V2/Types.hs:856-857``; the ``threadDelay`` at
``TxSubmission/Inbound/V2.hs:160``) after ``MsgInit`` before its first
``MsgRequestTxIds``. Cases that need that request wait up to
``TXSUB_FIRST_REQUEST_WAIT`` for it and record ``first_request_after_s``.

Limits and tables (paths under vendor/ouroboros-network/ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/):
chain-sync ``StIdle`` 65535 bytes (``ChainSync/Codec.hs:39-51``), block-fetch
``BFIdle`` 65535 (``BlockFetch/Codec.hs:34-45``), tx-submission ``StInit`` and
``StIdle`` 65535 (``TxSubmission2/Codec.hs:46-59``).

Wire formats: the mux SDU header is u32 timestamp, u16 mode bit | protocol,
u16 length, big endian (network-mux ``Network/Mux/Codec.hs:39-53``). At most
12288 payload bytes go in one SDU. N2N protocol numbers are handshake 0,
chain-sync 2, block-fetch 3, tx-submission 4, keep-alive 8
(cardano-diffusion ``lib/Cardano/Network/NodeToNode.hs:541-560``). Handshake
``MsgProposeVersions [0, {14: params, 15: params}]`` with
``params = [magic, initiatorOnly=true, peerSharing=0, query=false]``.

Usage::

    n2n_limits_probe.py --target HOST:PORT --magic N --label haskell --out FILE.json
        [--only CASE ...] [--hold SECONDS]
"""

from __future__ import annotations

import argparse
import json
import socket
import struct
import threading
import time

HANDSHAKE, CHAIN_SYNC, BLOCK_FETCH, TX_SUBMISSION, KEEP_ALIVE = 0, 2, 3, 4, 8
SDU_MAX = 12288
SMALL_BYTE_LIMIT = 0xFFFF
SHORT_WAIT = 10.0
KEEP_ALIVE_EVERY = 20.0
CLOSE_GRACE = 5.0  # how long a node gets to act on a broken size limit
TXSUB_FIRST_REQUEST_WAIT = 90.0  # past TxSubmissionInitDelay (60 s)
IDLE_HOLD = 30.0  # no-miniprotocol-idle: well past ProtocolIdleTimeout (5 s)

# A GenTxId of the Conway era, as the golden
# ouroboros-consensus-cardano/golden/cardano/CardanoNodeToNodeVersion2/GenTxId_Conway
# encodes one: [6, bytes(32)].
GEN_TX_ID = bytes.fromhex("82065820") + bytes(range(32))


def _head(major: int, n: int) -> bytes:
    if n < 24:
        return bytes([major << 5 | n])
    for ai, fmt in ((24, ">B"), (25, ">H"), (26, ">I"), (27, ">Q")):
        if n < 1 << (8 * struct.calcsize(fmt)):
            return bytes([major << 5 | ai]) + struct.pack(fmt, n)
    raise ValueError(n)


# A block point [slot 1, hash(32)] (decodePoint, Network/Block.hs:417-428).
POINT = bytes.fromhex("82015820") + b"\x11" * 32


def repeat(prefix: bytes, unit: bytes, n: int) -> bytes:
    """``prefix`` then ``unit`` again and again, cut to ``n`` bytes."""
    return (prefix + unit * ((n - len(prefix)) // len(unit) + 1))[:n]


def huge_bytes(prefix: bytes, n: int) -> bytes:
    """``prefix`` then the start of a 10 MB byte string, cut to ``n`` bytes."""
    head = prefix + b"\x5a" + (10_000_000).to_bytes(4, "big")
    return head + b"\x00" * (n - len(head))


def find_intersect_prefix(n: int) -> bytes:
    """MsgFindIntersect ``[4, [_ point, point, ...`` (ChainSync/Codec.hs:174-175, 209-214)."""
    return repeat(b"\x82\x04\x9f", POINT, n)


def request_range_prefix(n: int) -> bytes:
    """MsgRequestRange ``[0, [0, <10 MB hash>`` (BlockFetch/Codec.hs:115-118)."""
    return huge_bytes(b"\x83\x00\x82\x00", n)


class Closed(Exception):
    """The node ended the connection."""


class Conn:
    """One N2N connection: we are the initiator (mode bit clear)."""

    def __init__(self, host: str, port: int) -> None:
        self.sock = socket.create_connection((host, port), timeout=10)
        self.lock = threading.Lock()
        self.inbox: dict[int, bytearray] = {}
        self.closed_at: float | None = None
        self.cookie = 0
        self.stop = threading.Event()

    def send(self, proto: int, payload: bytes) -> None:
        with self.lock:
            for at in range(0, len(payload), SDU_MAX):
                chunk = payload[at : at + SDU_MAX]
                ts = int(time.monotonic() * 1e6) & 0xFFFFFFFF
                self.sock.sendall(struct.pack(">IHH", ts, proto, len(chunk)) + chunk)

    def _read_exact(self, n: int) -> bytes:
        out = bytearray()
        while len(out) < n:
            chunk = self.sock.recv(n - len(out))
            if not chunk:
                raise Closed
            out += chunk
        return bytes(out)

    def recv_sdu(self, timeout: float) -> tuple[int, bytes]:
        self.sock.settimeout(timeout)
        hdr = self._read_exact(8)
        _ts, proto, length = struct.unpack(">IHH", hdr)
        return proto & 0x7FFF, self._read_exact(length)

    def close(self) -> None:
        self.stop.set()
        try:
            self.sock.close()
        except OSError:
            pass


def handshake(c: Conn, magic: int) -> int:
    params = b"\x84" + _head(0, magic) + b"\xf5\x00\xf4"
    c.send(HANDSHAKE, b"\x82\x00\xa2\x0e" + params + b"\x0f" + params)
    proto, reply = c.recv_sdu(10)
    if proto != HANDSHAKE or reply[:2] != b"\x83\x01":
        raise RuntimeError(f"handshake refused: {reply.hex()[:200]}")
    return reply[2]


def reader(c: Conn) -> None:
    """Collect SDUs per protocol and record when the node closes."""
    while not c.stop.is_set():
        try:
            proto, payload = c.recv_sdu(1.0)
        except TimeoutError:
            continue
        except (Closed, OSError):
            if c.closed_at is None:
                c.closed_at = time.monotonic()
            return
        c.inbox.setdefault(proto, bytearray()).extend(payload)


def keep_alive(c: Conn) -> None:
    """Ping at once (so the connection is not idle), then every ``KEEP_ALIVE_EVERY``."""
    while True:
        if c.closed_at is not None:
            return
        try:
            c.cookie = (c.cookie + 1) & 0xFFFF
            c.send(KEEP_ALIVE, b"\x82\x00" + _head(0, c.cookie))
        except OSError:
            return
        if c.stop.wait(KEEP_ALIVE_EVERY):
            return


def is_open(c: Conn) -> bool:
    """A keep-alive round trip, unless the node already closed."""
    if c.closed_at is not None:
        return False
    before = len(c.inbox.get(KEEP_ALIVE, b""))
    try:
        c.cookie = (c.cookie + 1) & 0xFFFF
        c.send(KEEP_ALIVE, b"\x82\x00" + _head(0, c.cookie))
    except OSError:
        return False
    deadline = time.monotonic() + CLOSE_GRACE
    while time.monotonic() < deadline:
        if c.closed_at is not None:
            return False
        if len(c.inbox.get(KEEP_ALIVE, b"")) > before:
            return True
        time.sleep(0.05)
    return c.closed_at is None


def wait_inbox(c: Conn, proto: int, timeout: float) -> bytes:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if c.inbox.get(proto):
            data = bytes(c.inbox[proto])
            c.inbox[proto] = bytearray()
            return data
        if c.closed_at is not None:
            raise Closed
        time.sleep(0.05)
    raise TimeoutError(f"no message on protocol {proto} in {timeout}s")


def _first_tx_request(c: Conn, result: dict) -> bytes:
    """Wait for the node's first ``MsgRequestTxIds`` after ``MsgInit``; time it."""
    init_at = time.monotonic()
    msg = wait_inbox(c, TX_SUBMISSION, TXSUB_FIRST_REQUEST_WAIT)
    result["first_request_after_s"] = round(time.monotonic() - init_at, 3)
    return msg


def _prefix(proto: int, preamble: list[bytes], payload: bytes):
    """Send ``payload`` after ``preamble`` and nothing more; report whether
    the node closed the connection within ``CLOSE_GRACE``.
    """

    def run(c: Conn, hold: float) -> dict:
        result: dict = {}
        for msg in preamble:
            c.send(proto, msg)
        if proto == TX_SUBMISSION and preamble:
            _first_tx_request(c, result)  # the node's MsgRequestTxIds
        sent_at = time.monotonic()
        c.send(proto, payload)
        time.sleep(CLOSE_GRACE)
        open_ = is_open(c)
        result.update(
            {
                "bytes": len(payload),
                "open": open_,
                "closed_after_s": None if open_ else round((c.closed_at or sent_at) - sent_at, 3),
            }
        )
        return result

    return run


def _oversize(proto: int, preamble: list[bytes], make, n: int):
    return _prefix(proto, preamble, make(n))


def _silent(proto: int, preamble: list[bytes], reply: bytes | None = None):
    def run(c: Conn, hold: float) -> dict:
        result: dict = {}
        for msg in preamble:
            c.send(proto, msg)
        node_msgs: list[str] = []
        if proto == TX_SUBMISSION and preamble:
            # Reach StTxIds StBlocking: the node's first request, after its delay.
            node_msgs.append(_first_tx_request(c, result).hex())
        if reply is not None:
            c.send(proto, reply)
        start = time.monotonic()
        # Record what the node asks next (MsgRequestTxs or a non-blocking
        # MsgRequestTxIds); the wait under test starts with it.
        asked_at = start
        deadline = start + hold
        while time.monotonic() < deadline and c.closed_at is None:
            if c.inbox.get(proto):
                node_msgs.append(bytes(c.inbox[proto]).hex())
                c.inbox[proto] = bytearray()
                asked_at = time.monotonic()
            time.sleep(0.05)
        open_ = c.closed_at is None and is_open(c)
        result.update(
            {
                "hold_s": hold,
                "open": open_,
                "node_messages": node_msgs,
                "closed_after_request_s": None
                if open_
                else round((c.closed_at or time.monotonic()) - asked_at, 3),
            }
        )
        return result

    return run


def _idle(c: Conn, hold: float) -> dict:
    """The handshake and nothing else: no responder ever starts."""
    start = time.monotonic()
    deadline = start + IDLE_HOLD
    while time.monotonic() < deadline and c.closed_at is None:
        time.sleep(0.05)
    open_ = c.closed_at is None
    return {
        "hold_s": IDLE_HOLD,
        "open": open_,
        "closed_after_s": None if open_ else round(c.closed_at - start, 3),
    }


MSG_INIT = b"\x81\x06"
# MsgReplyTxIds [1, [_ [GenTxId, 100]]], indefinite list as Haskell's
# encodeTxSubmission2 writes it.
MSG_REPLY_ONE_TXID = b"\x82\x01\x9f\x82" + GEN_TX_ID + b"\x18\x64\xff"

BAD_KEY = b"\x82\x05"  # [5, ...: no message of these states has key 5
BYTES_HEAD = b"\x5a" + (10_000_000).to_bytes(4, "big")

CASES = {
    "chainsync-idle-oversize-at-limit": _oversize(
        CHAIN_SYNC, [], find_intersect_prefix, SMALL_BYTE_LIMIT
    ),
    "chainsync-idle-oversize-over-limit": _oversize(
        CHAIN_SYNC, [], find_intersect_prefix, SMALL_BYTE_LIMIT + 1
    ),
    "blockfetch-idle-oversize-at-limit": _oversize(
        BLOCK_FETCH, [], request_range_prefix, SMALL_BYTE_LIMIT
    ),
    "blockfetch-idle-oversize-over-limit": _oversize(
        BLOCK_FETCH, [], request_range_prefix, SMALL_BYTE_LIMIT + 1
    ),
    "chainsync-idle-bad-key": _prefix(CHAIN_SYNC, [], BAD_KEY),
    "chainsync-idle-bytes-head": _prefix(CHAIN_SYNC, [], BYTES_HEAD),
    "blockfetch-idle-bad-key": _prefix(BLOCK_FETCH, [], BAD_KEY),
    "txsub-init-bad-key": _prefix(TX_SUBMISSION, [], BAD_KEY),
    "txsub-init-bytes-head": _prefix(TX_SUBMISSION, [], BYTES_HEAD),
    "txsub-txids-blocking-bad-key": _prefix(TX_SUBMISSION, [MSG_INIT], BAD_KEY),
    "chainsync-idle-empty-list": _prefix(CHAIN_SYNC, [], b"\x80"),
    "chainsync-idle-silent": _silent(CHAIN_SYNC, []),
    "blockfetch-idle-silent": _silent(BLOCK_FETCH, []),
    "txsub-init-silent": _silent(TX_SUBMISSION, []),
    "txsub-txids-blocking-silent": _silent(TX_SUBMISSION, [MSG_INIT]),
    "txsub-after-reply-silent": _silent(TX_SUBMISSION, [MSG_INIT], MSG_REPLY_ONE_TXID),
    "no-miniprotocol-idle": _idle,
}
# Cases without the keep-alive client: it would start a responder.
NO_KEEP_ALIVE = {"no-miniprotocol-idle"}


def run_case(name: str, host: str, port: int, magic: int, hold: float) -> dict:
    c = Conn(host, port)
    try:
        version = handshake(c, magic)
        threading.Thread(target=reader, args=(c,), daemon=True).start()
        if name not in NO_KEEP_ALIVE:
            threading.Thread(target=keep_alive, args=(c,), daemon=True).start()
        result = CASES[name](c, hold)
        result["version"] = version
        return result
    except (OSError, Closed, RuntimeError, TimeoutError) as exc:
        return {"error": f"{type(exc).__name__}: {exc}"[:300]}
    finally:
        c.close()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--target", required=True, help="HOST:PORT of the node under test")
    p.add_argument("--magic", type=int, required=True)
    p.add_argument("--label", required=True, help="haskell or vibe")
    p.add_argument("--out", required=True)
    p.add_argument("--only", nargs="*", default=None)
    p.add_argument("--hold", type=float, default=60.0, help="seconds per silent case")
    a = p.parse_args()
    host, port = a.target.rsplit(":", 1)
    names = a.only or list(CASES)
    results = {}
    for name in names:
        results[name] = run_case(name, host, int(port), a.magic, a.hold)
        print(name, json.dumps(results[name]), flush=True)
    with open(a.out, "w") as f:
        json.dump({"label": a.label, "probe": "n2n_limits_probe/2", "cases": results}, f, indent=2)


if __name__ == "__main__":
    main()
