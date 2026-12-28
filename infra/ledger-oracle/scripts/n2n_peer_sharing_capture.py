#!/usr/bin/env python3
"""Capture a live cardano-node's keep-alive and peer-sharing bytes over raw N2N.

The CDDL sidecar's peer-sharing vectors come from the Haskell encoder run on
its own (infra/cddl/haskell/app/Main.hs). This script asks a running Haskell
node instead: it opens one node-to-node TCP connection as an initiator-only
client, so the node only answers, and records every message it sends back.

1. Handshake: ``MsgProposeVersions`` with ``NodeToNodeV_14`` and ``V_15``,
   version data ``[magic, initiatorOnlyDiffusionMode = true, peerSharing = 1,
   query = false]`` (cardano-diffusion/protocols/cddl/specs/node-to-node-version-data-v14.cddl;
   cardano-diffusion/api/lib/Cardano/Network/NodeToNode/Version.hs). The node
   must run with ``PeerSharing: true`` for the agreed value to be enabled.
2. Keep-alive (mini-protocol 8): ``--pings`` times ``MsgKeepAlive cookie``,
   recording the node's ``MsgKeepAliveResponse`` and the round trip.
3. Peer sharing (mini-protocol 10): ``MsgShareRequest amount``, recording the
   node's ``MsgSharePeers``. ``--expect ip:port`` (repeatable) lists the
   addresses the node may share (its advertisable roots), for the test.
4. ``MsgDone`` on both, then close.
5. For each ``--raw-request-hex``, a fresh connection and handshake, then the
   given bytes on mini-protocol 10 in place of ``[0, amount]``, recording
   whether the node answers with ``MsgSharePeers``, closes the connection, or
   stays silent (``kind = "raw-request"``). Commas separate SDUs:
   ``--raw-request-hex 8002,82000a`` sends ``80 02`` and ``82 00 0a`` as two
   SDUs. This is the live oracle for the driver's decoder framing:
   ``codecPeerSharing.decodeMsg`` ignores declared lengths
   (ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/PeerSharing/Codec.hs:62-70),
   so ``81 00 0a`` should read as ``MsgShareRequest 10``.

Output: JSON lines in ``--out``, one per message, read by
tests/conformance/test_n2n_peer_sharing_devnet_vectors.py. Standard library
only, so it runs in any image with python3 next to the node, under the devnet
lock.

Wire formats (paths under vendor/ouroboros-network, the pinned release):

* mux SDU: u32 timestamp, u16 direction bit | mini-protocol number, u16
  length, big endian; the initiator sends with the bit clear
  (network-mux/src/Network/Mux/Codec.hs:39-53).
* handshake 0, keep-alive 8, peer sharing 10
  (cardano-diffusion/lib/Cardano/Network/NodeToNode.hs).
* keep-alive ``[0, cookie]`` / ``[1, cookie]`` / ``[2]``
  (ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/KeepAlive/Codec.hs:43-56).
* peer sharing ``[0, amount]`` / ``[1, peers]`` / ``[2]``
  (ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/PeerSharing/Codec.hs:44-56).
"""

from __future__ import annotations

import argparse
import json
import random
import socket
import struct
import sys
import time

HANDSHAKE = 0
KEEP_ALIVE = 8
PEER_SHARING = 10
N2N_VERSIONS = (14, 15)
TIMEOUT = 30.0


def _head(major: int, n: int) -> bytes:
    if n < 24:
        return bytes([major << 5 | n])
    for ai, fmt in ((24, ">B"), (25, ">H"), (26, ">I"), (27, ">Q")):
        if n < 1 << (8 * struct.calcsize(fmt)):
            return bytes([major << 5 | ai]) + struct.pack(fmt, n)
    raise ValueError(n)


def item_end(b: bytes, i: int = 0) -> int:
    """Offset just after the CBOR data item starting at ``i`` (IndexError if cut short)."""
    ib = b[i]
    major, ai = ib >> 5, ib & 31
    i += 1
    if ai < 24:
        n: int | None = ai
    elif ai in (24, 25, 26, 27):
        size = 1 << (ai - 24)
        if i + size > len(b):
            raise IndexError(i)
        n = int.from_bytes(b[i : i + size], "big")
        i += size
    elif ai == 31:
        n = None
    else:
        raise ValueError(f"bad additional info {ai} at {i - 1}")
    if major in (0, 1) or (major == 7 and n is not None):
        return i
    if major in (2, 3):
        if n is None:
            while b[i] != 0xFF:
                i = item_end(b, i)
            return i + 1
        if i + n > len(b):
            raise IndexError(i)
        return i + n
    if major == 6:
        return item_end(b, i)
    per = 1 if major == 4 else 2
    if n is None:
        while b[i] != 0xFF:
            i = item_end(b, i)
        return i + 1
    for _ in range(n * per):
        i = item_end(b, i)
    return i


def msg_propose_versions(magic: int) -> bytes:
    """``[0, {v: [magic, true, 1, false]}]`` for each offered version, ascending keys."""
    data = b"\x84" + _head(0, magic) + b"\xf5\x01\xf4"
    table = b"".join(_head(0, v) + data for v in N2N_VERSIONS)
    return b"\x82\x00" + _head(5, len(N2N_VERSIONS)) + table


class Closed(Exception):
    """The node ended the connection."""


class Bearer:
    """One N2N TCP connection; we are the initiator."""

    def __init__(self, host: str, port: int) -> None:
        self.sock = socket.create_connection((host, port), timeout=TIMEOUT)
        self.buf: dict[int, bytes] = {}

    def send(self, proto: int, payload: bytes) -> None:
        ts = int(time.monotonic() * 1e6) & 0xFFFFFFFF
        self.sock.sendall(struct.pack(">IHH", ts, proto, len(payload)) + payload)

    def _read(self, n: int) -> bytes:
        data = b""
        while len(data) < n:
            chunk = self.sock.recv(n - len(data))
            if not chunk:
                raise Closed("EOF")
            data += chunk
        return data

    def recv(self, proto: int) -> bytes:
        """The raw bytes of the next complete message on ``proto``."""
        while True:
            pending = self.buf.get(proto, b"")
            if pending:
                try:
                    end = item_end(pending)
                except IndexError:
                    end = None
                if end is not None:
                    self.buf[proto] = pending[end:]
                    return pending[:end]
            _ts, mode_proto, length = struct.unpack(">IHH", self._read(8))
            p = mode_proto & 0x7FFF
            if not mode_proto & 0x8000:
                raise RuntimeError(f"SDU without the responder bit on {p}")
            self.buf[p] = self.buf.get(p, b"") + self._read(length)

    def close(self) -> None:
        self.sock.close()


def _expect(spec: str) -> dict:
    ip, _, port = spec.rpartition(":")
    return {"ip": ip.strip("[]"), "port": int(port)}


def capture(args: argparse.Namespace) -> list[dict]:
    rows: list[dict] = []
    b = Bearer(args.host, args.port)
    try:
        b.send(HANDSHAKE, msg_propose_versions(args.magic))
        hs = b.recv(HANDSHAKE)
        rows.append({"kind": "handshake", "received_hex": hs.hex()})
        if not hs.startswith(b"\x83\x01"):
            return rows
        for _ in range(args.pings):
            cookie = random.randint(0, 0xFFFF)
            sent = b"\x82\x00" + _head(0, cookie)
            t0 = time.monotonic()
            b.send(KEEP_ALIVE, sent)
            got = b.recv(KEEP_ALIVE)
            rows.append(
                {
                    "kind": "keep-alive",
                    "cookie": cookie,
                    "sent_hex": sent.hex(),
                    "received_hex": got.hex(),
                    "rtt_ms": round((time.monotonic() - t0) * 1000, 3),
                }
            )
            time.sleep(args.interval)
        sent = b"\x82\x00" + _head(0, args.amount)
        b.send(PEER_SHARING, sent)
        got = b.recv(PEER_SHARING)
        rows.append(
            {
                "kind": "share-peers",
                "amount": args.amount,
                "sent_hex": sent.hex(),
                "received_hex": got.hex(),
                "expected": [_expect(e) for e in args.expect],
            }
        )
        b.send(PEER_SHARING, b"\x81\x02")
        b.send(KEEP_ALIVE, b"\x81\x02")
    except (Closed, TimeoutError, ConnectionError) as exc:
        rows.append({"kind": "closed", "reason": f"{type(exc).__name__}: {exc}"})
    finally:
        b.close()
    return rows


def raw_request(args: argparse.Namespace, spec: str) -> dict:
    """Send ``spec`` (hex SDUs separated by commas) on peer sharing; record the outcome."""
    parts = [bytes.fromhex(x) for x in spec.split(",")]
    row: dict = {"kind": "raw-request", "sent_hex": [x.hex() for x in parts]}
    b = Bearer(args.host, args.port)
    try:
        b.send(HANDSHAKE, msg_propose_versions(args.magic))
        if not b.recv(HANDSHAKE).startswith(b"\x83\x01"):
            row["outcome"] = "refused"
            return row
        for x in parts:
            b.send(PEER_SHARING, x)
        b.sock.settimeout(args.raw_timeout)
        got = b.recv(PEER_SHARING)
        row["outcome"] = "share-peers" if got[:2] == b"\x82\x01" else "other"
        row["received_hex"] = got.hex()
    except TimeoutError:
        row["outcome"] = "silent"
    except (Closed, ConnectionError) as exc:
        row["outcome"] = "closed"
        row["reason"] = f"{type(exc).__name__}: {exc}"
    finally:
        b.close()
    return row


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--host", required=True, help="the Haskell node's N2N address")
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--magic", type=int, required=True, help="network magic")
    ap.add_argument("--amount", type=int, default=10, help="peers to request (word8)")
    ap.add_argument("--pings", type=int, default=3)
    ap.add_argument("--interval", type=float, default=1.0, help="seconds between pings")
    ap.add_argument("--expect", action="append", default=[], help="ip:port the node may share")
    ap.add_argument(
        "--raw-request-hex",
        action="append",
        default=[],
        help="hex bytes to send on peer sharing instead of [0, amount]; commas separate SDUs",
    )
    ap.add_argument(
        "--raw-timeout", type=float, default=10.0, help="seconds to wait for a raw-request reply"
    )
    ap.add_argument("--out", required=True, help="JSON-lines output file")
    args = ap.parse_args(argv)
    rows = capture(args)
    ok = bool(rows) and rows[-1]["kind"] != "closed"
    rows += [raw_request(args, spec) for spec in args.raw_request_hex]
    with open(args.out, "w") as f:
        for r in rows:
            f.write(json.dumps(r, sort_keys=True) + "\n")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
