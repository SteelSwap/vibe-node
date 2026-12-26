#!/usr/bin/env python3
"""Dissect the mux SDUs of one TCP direction of a pcap, as Haskell's codec reads them.

For the devnet check that vibe-node's egress is what a Haskell peer expects:
capture vibe-node's node-to-node traffic to a Haskell node (``tcpdump -w``,
classic pcap), then::

    python3 tests/conformance/network_oracle/pcap_sdus.py capture.pcap --dst-port <haskell-port>

It reassembles the TCP byte stream sent to ``--dst-port`` and walks it SDU by
SDU with the rules of ``decodeSDUHeader`` (ouroboros-network f4bf3dd0,
network-mux/src/Network/Mux/Codec.hs:70-99): an 8-byte header, a non-zero
length, the payload. It reports every SDU's protocol and length, any
malformed SDU (a zero length, or a stream that ends mid-SDU), and the SDUs
over the socket bearer's 12,288-byte SDU size (Bearer.hs:86), which
vibe-node's egress must never write (Egress.hs:299-304). The Haskell
project's own dissector, network-mux/wireshark-plugin/mux.lua, reads the
same stream for a visual check in Wireshark or tshark.

Standard library only. Link types: Ethernet (1), raw IP (101), BSD loopback
(0, 108), Linux cooked v1 (113) and v2 (276); IPv4 and IPv6.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path

SDU_SIZE = 12_288


@dataclass
class Report:
    sdus: list[tuple[int, bool, int]] = field(default_factory=list)  # (num, initiator, len)
    malformed: list[str] = field(default_factory=list)
    trailing: int = 0

    @property
    def oversized(self) -> list[tuple[int, bool, int]]:
        return [s for s in self.sdus if s[2] > SDU_SIZE]

    def summary(self) -> dict:
        return {
            "sdus": len(self.sdus),
            "max_len": max((s[2] for s in self.sdus), default=0),
            "full_sdus": sum(1 for s in self.sdus if s[2] == SDU_SIZE),
            "oversized": len(self.oversized),
            "malformed": self.malformed,
            "trailing_bytes": self.trailing,
        }


def walk_sdus(stream: bytes) -> Report:
    """Split a mux byte stream into SDUs (decodeSDUHeader, Codec.hs:70-99)."""
    rep = Report()
    off = 0
    while off < len(stream):
        if len(stream) - off < 8:
            rep.trailing = len(stream) - off
            break
        _ts, word, length = struct.unpack_from(">IHH", stream, off)
        if length == 0:
            rep.malformed.append(f"offset {off}: zero-length SDU (short SDU)")
            off += 8
            continue
        if off + 8 + length > len(stream):
            rep.trailing = len(stream) - off
            break
        rep.sdus.append((word & 0x7FFF, (word & 0x8000) == 0, length))
        off += 8 + length
    return rep


def _ip_tcp_addrs(pkt: bytes) -> tuple[str, str, int, int, int, bytes] | None:
    """(src_addr, dst_addr, src_port, dst_port, seq, payload) of a TCP segment in an IP packet."""
    if not pkt:
        return None
    ver = pkt[0] >> 4
    if ver == 4:
        ihl = (pkt[0] & 0x0F) * 4
        if pkt[9] != 6:
            return None
        total = struct.unpack_from(">H", pkt, 2)[0]
        src, dst = ipaddress.IPv4Address(pkt[12:16]), ipaddress.IPv4Address(pkt[16:20])
        seg = pkt[ihl:total]
    elif ver == 6:
        if pkt[6] != 6:
            return None
        plen = struct.unpack_from(">H", pkt, 4)[0]
        src, dst = ipaddress.IPv6Address(pkt[8:24]), ipaddress.IPv6Address(pkt[24:40])
        seg = pkt[40 : 40 + plen]
    else:
        return None
    if len(seg) < 20:
        return None
    sport, dport, seq = struct.unpack_from(">HHI", seg, 0)
    doff = (seg[12] >> 4) * 4
    return str(src), str(dst), sport, dport, seq, seg[doff:]


def _ip_tcp(pkt: bytes) -> tuple[int, int, int, bytes] | None:
    """(src_port, dst_port, seq, payload) of a TCP segment in an IP packet."""
    parsed = _ip_tcp_addrs(pkt)
    return None if parsed is None else parsed[2:]


def _strip_link(linktype: int, frame: bytes) -> bytes | None:
    if linktype == 1:  # Ethernet, maybe one VLAN tag
        etype = struct.unpack_from(">H", frame, 12)[0]
        off = 14
        if etype == 0x8100:
            etype = struct.unpack_from(">H", frame, 16)[0]
            off = 18
        return frame[off:] if etype in (0x0800, 0x86DD) else None
    if linktype == 101:
        return frame
    if linktype in (0, 108):
        return frame[4:]
    if linktype == 113:
        return frame[16:]
    if linktype == 276:
        return frame[20:]
    raise ValueError(f"unsupported pcap link type {linktype}")


def read_stream(pcap: bytes, dst_port: int) -> bytes:
    """The TCP payload bytes sent to ``dst_port``, in sequence order, deduplicated."""
    magic = pcap[:4]
    if magic in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1"):
        endian = "<"
    elif magic in (b"\xa1\xb2\xc3\xd4", b"\xa1\xb2\x3c\x4d"):
        endian = ">"
    else:
        raise ValueError("not a classic pcap file (write it with tcpdump -w or tshark -F pcap)")
    linktype = struct.unpack_from(endian + "I", pcap, 20)[0]
    off = 24
    # Keyed by sequence number relative to the first segment seen, so a
    # stream that wraps past 2**32 still sorts in order.
    segments: dict[int, bytes] = {}
    base: int | None = None
    while off + 16 <= len(pcap):
        incl = struct.unpack_from(endian + "IIII", pcap, off)[2]
        frame = pcap[off + 16 : off + 16 + incl]
        off += 16 + incl
        ip = _strip_link(linktype, frame)
        parsed = _ip_tcp(ip) if ip else None
        if parsed is None:
            continue
        _sport, dport, seq, payload = parsed
        if dport != dst_port or not payload:
            continue
        if base is None:
            base = seq
        rel = (seq - base) & 0xFFFFFFFF
        if len(payload) > len(segments.get(rel, b"")):
            segments[rel] = payload
    out = bytearray()
    for rel in sorted(segments):
        data = segments[rel]
        if rel > len(out):
            raise ValueError(f"gap in the TCP stream at relative sequence {rel}")
        out += data[len(out) - rel :]
    return bytes(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("pcap", type=Path)
    ap.add_argument("--dst-port", type=int, required=True)
    args = ap.parse_args()
    rep = walk_sdus(read_stream(args.pcap.read_bytes(), args.dst_port))
    print(json.dumps(rep.summary(), indent=2))
    return 1 if rep.malformed or rep.oversized else 0


if __name__ == "__main__":
    sys.exit(main())
