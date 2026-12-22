"""Record the protocol version carried by a Haskell node's block headers.

Runs inside the devnet-init container (stdlib only, Debian's python3 3.13:
keep it free of 3.14-only syntax) on the compose network. It
connects to a node over node-to-node, chain-syncs from Origin, and prints the
``protocol_version`` field of each header it receives. It is a measurement of
Haskell output, not vibe code: the CBOR is read field by field, without vibe's
decoders.

Wire formats followed (11.2.4 pins):
* mux SDU header: ouroboros-network network-mux Network/Mux/Codec.hs
  (u32 timestamp, u16 mode-bit|mini-protocol number, u16 payload length);
* handshake MsgProposeVersions ``[0, {version: params}]`` with N2N version data
  ``[magic, initiatorOnly, peerSharing, query]`` for V14 and V15
  (cardano-diffusion/api/lib/Cardano/Network/NodeToNode/Version.hs:170-190);
* chain-sync MsgFindIntersect ``[4, [point]]`` / MsgRequestNext ``[0]``;
  MsgRollForward ``[2, header, tip]``, where the HFC N2N header is
  ``[era_index, #6.24(bytes)]``;
* Praos header ``[header_body, kes_signature]``; ``header_body[9]`` is the
  ``[major, minor]`` protocol version (cardano-protocol 0.2.0.3,
  Cardano/Protocol/Praos/BlockHeader.hs).

Usage: probe_header_pv.py HOST PORT MAGIC [COUNT]
Prints one JSON object: negotiated version, headers seen, and a histogram of
(era index, protocol version).
"""

from __future__ import annotations

import json
import socket
import struct
import sys
import time

HANDSHAKE, CHAIN_SYNC = 0, 2


# ---- minimal CBOR (only what these messages use) --------------------------


def _head(major: int, n: int) -> bytes:
    if n < 24:
        return bytes([major << 5 | n])
    for ai, fmt in ((24, ">B"), (25, ">H"), (26, ">I"), (27, ">Q")):
        if n < 1 << (8 * struct.calcsize(fmt)):
            return bytes([major << 5 | ai]) + struct.pack(fmt, n)
    raise ValueError(n)


def enc(x: object) -> bytes:
    """Encode ints, bools, lists and int-keyed dicts."""
    if x is True:
        return b"\xf5"
    if x is False:
        return b"\xf4"
    if isinstance(x, int):
        return _head(0, x) if x >= 0 else _head(1, -1 - x)
    if isinstance(x, list):
        return _head(4, len(x)) + b"".join(enc(i) for i in x)
    if isinstance(x, dict):
        return _head(5, len(x)) + b"".join(enc(k) + enc(v) for k, v in x.items())
    raise TypeError(type(x))


class Incomplete(IndexError):
    """More bytes are needed (an IndexError, like slicing past the end)."""


def dec(b: bytes, i: int = 0) -> tuple[object, int]:
    """Decode one item; returns (value, next offset). Tags become ('tag', n, v)."""
    if i >= len(b):
        raise Incomplete
    ib = b[i]
    major, ai = ib >> 5, ib & 31
    i += 1
    if ai < 24:
        n = ai
    elif ai in (24, 25, 26, 27):
        size = 1 << (ai - 24)
        if i + size > len(b):
            raise Incomplete
        n = int.from_bytes(b[i : i + size], "big")
        i += size
    elif ai == 31:
        n = None
    else:
        raise ValueError(f"bad additional info {ai}")
    if major == 0:
        return n, i
    if major == 1:
        return -1 - n, i
    if major in (2, 3):
        if n is None:
            chunks = []
            while b[i] != 0xFF:
                c, i = dec(b, i)
                chunks.append(c)
            return (b"" if major == 2 else "").join(chunks), i + 1
        if i + n > len(b):
            raise Incomplete
        raw = b[i : i + n]
        return (raw if major == 2 else raw.decode()), i + n
    if major == 4:
        out = []
        if n is None:
            while True:
                if i >= len(b):
                    raise Incomplete
                if b[i] == 0xFF:
                    return out, i + 1
                v, i = dec(b, i)
                out.append(v)
        for _ in range(n):
            v, i = dec(b, i)
            out.append(v)
        return out, i
    if major == 5:
        m = {}
        count = 0
        while n is None or count < n:
            if n is None and b[i] == 0xFF:
                return m, i + 1
            k, i = dec(b, i)
            v, i = dec(b, i)
            m[k if not isinstance(k, list) else tuple(k)] = v
            count += 1
        return m, i
    if major == 6:
        v, i = dec(b, i)
        return ("tag", n, v), i
    # major 7: simple values and floats
    return {20: False, 21: True, 22: None}.get(ai, n), i


# ---- mux -------------------------------------------------------------------


class Mux:
    """One TCP bearer; we are the initiator (mode bit 0 on what we send)."""

    def __init__(self, host: str, port: int) -> None:
        self.sock = socket.create_connection((host, port), timeout=30)
        self.buf: dict[int, bytes] = {}

    def send(self, proto: int, payload: bytes) -> None:
        ts = int(time.monotonic() * 1e6) & 0xFFFFFFFF
        self.sock.sendall(struct.pack(">IHH", ts, proto, len(payload)) + payload)

    def _read(self, n: int) -> bytes:
        data = b""
        while len(data) < n:
            chunk = self.sock.recv(n - len(data))
            if not chunk:
                raise ConnectionError("peer closed the connection")
            data += chunk
        return data

    def recv(self, proto: int) -> object:
        """Next complete message on ``proto`` (messages may span SDUs)."""
        while True:
            pending = self.buf.get(proto, b"")
            if pending:
                try:
                    msg, used = dec(pending)
                    self.buf[proto] = pending[used:]
                    return msg
                except IndexError:
                    pass
            _ts, mode_proto, length = struct.unpack(">IHH", self._read(8))
            p = mode_proto & 0x7FFF
            self.buf[p] = self.buf.get(p, b"") + self._read(length)


def main(argv: list[str]) -> int:
    """Chain-sync COUNT headers and print the protocol-version histogram."""
    host, port, magic = argv[1], int(argv[2]), int(argv[3])
    count = int(argv[4]) if len(argv) > 4 else 20
    mux = Mux(host, port)

    params = [magic, True, 0, False]  # initiator-only, no peer sharing, no query
    mux.send(HANDSHAKE, enc([0, {14: params, 15: params}]))
    reply = mux.recv(HANDSHAKE)
    if not (isinstance(reply, list) and reply[0] == 1):
        print(json.dumps({"error": "handshake refused", "reply": repr(reply)}))
        return 1
    version = reply[1]

    mux.send(CHAIN_SYNC, enc([4, [[]]]))  # FindIntersect [Origin]
    mux.recv(CHAIN_SYNC)
    seen: dict[str, int] = {}
    headers = 0
    deadline = time.monotonic() + 300
    while headers < count and time.monotonic() < deadline:
        mux.send(CHAIN_SYNC, enc([0]))  # RequestNext
        msg = mux.recv(CHAIN_SYNC)
        if msg[0] == 1:  # AwaitReply: the next message arrives when a block does
            msg = mux.recv(CHAIN_SYNC)
        if msg[0] != 2:  # RollBackward etc.
            continue
        era, wrapped = msg[1]
        _tag, _n, raw = wrapped
        header, _ = dec(raw)
        body = header[0]
        pv = body[9] if len(body) > 9 and isinstance(body[9], list) else None
        key = f"era={era} pv={pv[0]}.{pv[1]}" if pv else f"era={era} pv=? body_len={len(body)}"
        seen[key] = seen.get(key, 0) + 1
        headers += 1
    print(json.dumps({"n2n_version": version, "headers": headers, "seen": seen}))
    return 0 if headers else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
