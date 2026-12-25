#!/usr/bin/env python3
"""Extract one node-to-node connection's chain-sync messages from a pcap, in wire order.

For the devnet checks of the chain-sync client (m7.7.8): capture a node's
outbound connection to a Haskell node (``tcpdump -w``, classic pcap, on the
client's side of the connection), then::

    python3 tests/conformance/network_oracle/capture_chainsync_client.py capture.pcap \\
        --server-port <haskell-n2n-port> --client haskell --k <devnet-k> \\
        --out tests/conformance/vectors/network/chainsync_client_haskell.jsonl

``--client`` names the node that opened the connection: ``haskell`` (one
Haskell node syncing from another, which pins what the Haskell client does)
or ``vibe`` (vibe-node syncing from a Haskell node). The first connection to
``--server-port`` in the capture is the one extracted; restrict the capture
(``tcpdump ... port <n2n-port> and host <client>``) or pass ``--client-port``.

Each output line is one chain-sync message: ``{"kind": "chain-sync",
"dir": "client" | "server", "hex": ...}`` in the order the capture saw its
last byte, after one ``{"kind": "meta", ...}`` line. The order across the two
directions is the capture's, so on the client's host a reply counts as
received no later than the client read it: the requests in flight it gives
are never more than the client's own count, and the checks of
``tests/conformance/test_chainsync_client_devnet_vectors.py`` are sound
upper bounds.

Wire formats (ouroboros-network f4bf3dd0): the SDU header of
network-mux/src/Network/Mux/Codec.hs:39-53 (u32 timestamp, u16 direction bit
| mini-protocol number, u16 length); chain-sync is mini-protocol 2
(cardano-diffusion/lib/Cardano/Network/NodeToNode.hs). A message may span
SDUs; each is one CBOR item.

Standard library only (3.11+), so it runs on the devnet host's own python3.
"""

from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pcap_sdus  # noqa: E402

CHAIN_SYNC = 2
DIR_BIT = 0x8000


def cbor_item_end(buf: bytes, off: int) -> int | None:
    """The offset just past the CBOR item at ``off``, or ``None`` if ``buf`` ends first."""
    if off >= len(buf):
        return None
    ib = buf[off]
    major, info = ib >> 5, ib & 0x1F
    off += 1
    if info < 24:
        arg = info
    elif info in (24, 25, 26, 27):
        n = 1 << (info - 24)
        if off + n > len(buf):
            return None
        arg = int.from_bytes(buf[off : off + n], "big")
        off += n
    elif info == 31:
        if major in (0, 1, 6):
            raise ValueError(f"indefinite length on major type {major}")
        if major == 7:  # a stray break
            raise ValueError("unexpected break")
        while True:
            if off >= len(buf):
                return None
            if buf[off] == 0xFF:
                return off + 1
            end = cbor_item_end(buf, off)
            if end is None:
                return None
            off = end
    else:
        raise ValueError(f"reserved additional information {info}")
    if major in (0, 1, 7):
        return off
    if major in (2, 3):
        return off + arg if off + arg <= len(buf) else None
    if major == 6:
        return cbor_item_end(buf, off)
    count = arg if major == 4 else 2 * arg
    for _ in range(count):
        end = cbor_item_end(buf, off)
        if end is None:
            return None
        off = end
    return off


def _packets(pcap: bytes):
    """(src_port, dst_port, seq, payload) of every TCP segment, in capture order."""
    for packet in _packets_addrs(pcap):
        yield packet[2:]


def _packets_addrs(pcap: bytes):
    """(src_addr, dst_addr, src_port, dst_port, seq, payload) of every TCP segment, in capture order."""
    magic = pcap[:4]
    if magic in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1"):
        endian = "<"
    elif magic in (b"\xa1\xb2\xc3\xd4", b"\xa1\xb2\x3c\x4d"):
        endian = ">"
    else:
        raise ValueError("not a classic pcap file (write it with tcpdump -w or tshark -F pcap)")
    linktype = struct.unpack_from(endian + "I", pcap, 20)[0]
    off = 24
    while off + 16 <= len(pcap):
        incl = struct.unpack_from(endian + "IIII", pcap, off)[2]
        frame = pcap[off + 16 : off + 16 + incl]
        off += 16 + incl
        ip = pcap_sdus._strip_link(linktype, frame)
        parsed = pcap_sdus._ip_tcp_addrs(ip) if ip else None
        if parsed is not None and parsed[5]:
            yield parsed


class _Direction:
    """One TCP direction: reassembled bytes, then SDUs, then chain-sync messages.

    Only the SDUs of one mini-protocol instance are kept: the client's
    (``InitiatorDir``, direction bit clear) on the client's side and the
    server's (``ResponderDir``, bit 0x8000) on the server's side
    (``putNumAndMode``, network-mux Codec.hs:50-52). A Haskell N2N connection
    is duplex, so the same TCP direction can also carry the other node's
    chain-sync instance, which is dropped here.
    """

    def __init__(self, initiator: bool, base: int | None) -> None:
        self.initiator = initiator
        self.base = base  # the lowest sequence number of the direction
        self.stream = bytearray()
        self.pending: dict[int, bytes] = {}
        self.sdu_off = 0
        self.cs = bytearray()
        self.cs_off = 0

    def add(self, seq: int, payload: bytes) -> list[bytes]:
        if self.base is None:
            self.base = seq
        rel = (seq - self.base) & 0xFFFFFFFF
        if len(payload) > len(self.pending.get(rel, b"")):
            self.pending[rel] = payload
        while True:  # extend the in-order stream with whatever now joins it
            joined = False
            for r in sorted(self.pending):
                data = self.pending[r]
                if r <= len(self.stream):
                    if r + len(data) > len(self.stream):
                        self.stream += data[len(self.stream) - r :]
                    del self.pending[r]
                    joined = True
                    break
            if not joined:
                break
        while self.sdu_off + 8 <= len(self.stream):
            _ts, num, length = struct.unpack_from(">IHH", self.stream, self.sdu_off)
            if length == 0:
                raise ValueError("a zero-length SDU (SDUDecodeError, Codec.hs:75-83)")
            if self.sdu_off + 8 + length > len(self.stream):
                break
            body = self.stream[self.sdu_off + 8 : self.sdu_off + 8 + length]
            self.sdu_off += 8 + length
            if (num & ~DIR_BIT) == CHAIN_SYNC and bool(num & DIR_BIT) != self.initiator:
                self.cs += body
        out = []
        while True:
            end = cbor_item_end(bytes(self.cs), self.cs_off)
            if end is None:
                break
            out.append(bytes(self.cs[self.cs_off : end]))
            self.cs_off = end
        return out


def extract(
    pcap: bytes,
    server_port: int,
    client_port: int | None = None,
    client_addr: str | None = None,
) -> list[dict]:
    """The chain-sync messages of the first connection to ``server_port``, in capture order.

    With ``client_addr`` the client is told by its address, not its port: a
    Haskell node in ``InitiatorAndResponderDiffusionMode`` binds its outbound
    sockets to its own listening address (ouroboros-network f4bf3dd0,
    ConnectionManager/Core.hs:1482-1490), so between two Haskell nodes both
    ends use the N2N port.
    """
    if client_addr is not None:
        return _extract_by_addr(pcap, server_port, client_addr)
    packets = list(_packets(pcap))
    # First pass: the connection, and each direction's lowest sequence number
    # (a segment may be captured out of order, before the stream's first one).
    firsts: dict[bool, int] = {}
    lows: dict[bool, int] = {}
    for sport, dport, seq, _payload in packets:
        if dport == server_port and (client_port is None or sport == client_port):
            client_port, initiator = sport, True
        elif sport == server_port and client_port is not None and dport == client_port:
            initiator = False
        else:
            continue
        first = firsts.setdefault(initiator, seq)
        delta = ((seq - first + 2**31) & 0xFFFFFFFF) - 2**31  # signed, wrap-safe
        lows[initiator] = min(lows.get(initiator, 0), delta)
    base = {d: (firsts[d] + lows[d]) & 0xFFFFFFFF for d in firsts}
    client = _Direction(initiator=True, base=base.get(True))
    server = _Direction(initiator=False, base=base.get(False))
    rows: list[dict] = []
    for sport, dport, seq, payload in packets:
        if dport == server_port and (client_port is None or sport == client_port):
            client_port = sport
            for m in client.add(seq, payload):
                rows.append({"kind": "chain-sync", "dir": "client", "hex": m.hex()})
        elif sport == server_port and client_port is not None and dport == client_port:
            for m in server.add(seq, payload):
                rows.append({"kind": "chain-sync", "dir": "server", "hex": m.hex()})
    return rows


def _extract_by_addr(pcap: bytes, server_port: int, client_addr: str) -> list[dict]:
    packets = list(_packets_addrs(pcap))
    conn: tuple[str, int, str] | None = (
        None  # client port, server address, fixed by the first segment
    )
    sides: list[tuple[bool, int, bytes]] = []
    for src, dst, sport, dport, seq, payload in packets:
        if src == client_addr and dport == server_port:
            key, from_client = (str(sport), dst), True
        elif dst == client_addr and sport == server_port:
            key, from_client = (str(dport), src), False
        else:
            continue
        if conn is None:
            conn = key
        if key != conn:
            continue
        sides.append((from_client, seq, payload))
    firsts: dict[bool, int] = {}
    lows: dict[bool, int] = {}
    for from_client, seq, _payload in sides:
        first = firsts.setdefault(from_client, seq)
        delta = ((seq - first + 2**31) & 0xFFFFFFFF) - 2**31
        lows[from_client] = min(lows.get(from_client, 0), delta)
    base = {d: (firsts[d] + lows[d]) & 0xFFFFFFFF for d in firsts}
    client = _Direction(initiator=True, base=base.get(True))
    server = _Direction(initiator=False, base=base.get(False))
    rows: list[dict] = []
    for from_client, seq, payload in sides:
        direction, name = (client, "client") if from_client else (server, "server")
        for m in direction.add(seq, payload):
            rows.append({"kind": "chain-sync", "dir": name, "hex": m.hex()})
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("pcap", type=Path)
    ap.add_argument("--server-port", type=int, required=True)
    ap.add_argument("--client-port", type=int)
    ap.add_argument(
        "--client-addr",
        help="the client's address in the capture (needed when both ends use the N2N port); not written out",
    )
    ap.add_argument("--client", choices=("haskell", "vibe"), required=True)
    ap.add_argument("--k", type=int, required=True, help="the devnet's security parameter")
    ap.add_argument("--node-version", default="11.2.4")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    rows = extract(args.pcap.read_bytes(), args.server_port, args.client_port, args.client_addr)
    meta = {
        "kind": "meta",
        "client": args.client,
        "k": args.k,
        "haskell_node_version": args.node_version,
    }
    args.out.write_text("".join(json.dumps(r) + "\n" for r in [meta, *rows]))
    print(f"{len(rows)} chain-sync messages -> {args.out}")
    return 0 if rows else 1


if __name__ == "__main__":
    sys.exit(main())
