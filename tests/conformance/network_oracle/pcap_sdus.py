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
over the socket bearer's 12,288-byte SDU size
(``makeSocketBearer'``, network-mux/src/Network/Mux/Bearer.hs:83-86), which vibe-node's egress must never write
(``processSingleWanton``, network-mux/src/Network/Mux/Egress.hs:292-304). The Haskell
project's own dissector, network-mux/wireshark-plugin/mux.lua, reads the
same stream for a visual check in Wireshark or tshark.

With ``--src-host`` and/or ``--dst-host`` it keeps only the segments between
those addresses and splits them per TCP connection (a SYN starts a new one,
so a 4-tuple reused by a redial is two). Only connections whose SYN is in
the capture are walked: a connection already open when the capture started
does not begin at an SDU boundary. With ``--join-mid-stream`` those are walked
too, from the first offset at which ``SYNC_RUN`` SDUs in a row have N2N
headers (N1 judges part 1 on its tx-load capture, whose connections are up
since the soak). Each stream is walked up to its first missing segment. That mode reports per connection and judges the M7.7.2
part 1 (NET-2) criteria, written as a battery ``summary.json`` with
``--summary``: no malformed SDU, none over 12,288 bytes, and at least one
SDU of exactly 12,288 bytes, which only a message over the SDU size makes
(``--no-require-full-sdu`` reports that count without enforcing it). Exit
0 pass, 1 fail, 2 void (no connection opened inside the capture, nothing
to walk, no full SDU, or an unreadable file)::

    python3 tests/conformance/network_oracle/pcap_sdus.py capture.pcap --dst-port 3001 \
        --src-host 192.0.2.3 --dst-host 192.0.2.1 --summary summary.json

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
#: The N2N mini-protocol numbers (``handshakeProtocolNum``, ouroboros-network
#: framework/lib/Ouroboros/Network/Protocol/Handshake.hs:57-58, and
#: ``chainSyncMiniProtocolNum`` to ``perasVoteDiffusionMiniProtocolNum``,
#: cardano-diffusion/lib/Cardano/Network/NodeToNode.hs:541-560).
N2N_NUMS = frozenset({0, 2, 3, 4, 8, 10, 16, 17})
#: How many whole SDUs in a row must have N2N headers where a stream joined
#: mid-stream is taken to start.
SYNC_RUN = 8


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
    """Split a mux byte stream into SDUs (``decodeSDUHeader``, Mux/Codec.hs:70-99)."""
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


def _n2n_run(stream: bytes, off: int, run: int) -> bool:
    """``run`` whole SDUs from ``off`` with N2N headers (a NodeToNode
    mini-protocol number and 1..SDU_SIZE bytes), or every SDU to the end of
    a shorter stream, at least one of them whole.
    """
    whole = 0
    while whole < run and off + 8 <= len(stream):
        word, n = struct.unpack_from(">xxxxHH", stream, off)
        if (word & 0x7FFF) not in N2N_NUMS or not 0 < n <= SDU_SIZE:
            return False
        if off + 8 + n > len(stream):
            break
        whole += 1
        off += 8 + n
    return whole > 0


def sync_mid_stream(stream: bytes, run: int = SYNC_RUN) -> int | None:
    """Where a stream the capture joined mid-stream starts: the first offset,
    within one SDU's length (8 + SDU_SIZE bytes), from which ``run`` SDUs in a
    row have N2N headers; ``None`` if there is none. An SDU boundary must lie
    in that span. From there :func:`walk_sdus` judges every later SDU, so an
    oversized or zero-length SDU after the start still fails; one inside the
    first ``run`` leaves the stream unsynced, which the judge counts as void.
    """
    return next(
        (o for o in range(min(len(stream), 8 + SDU_SIZE)) if _n2n_run(stream, o, run)), None
    )


def _ip_tcp_addrs(pkt: bytes) -> tuple[str, str, int, int, int, bytes] | None:
    """(src_addr, dst_addr, src_port, dst_port, seq, payload) of a TCP segment in an IP packet."""
    parsed = _tcp_segment(pkt)
    return None if parsed is None else parsed[:5] + parsed[6:]


def _tcp_segment(pkt: bytes) -> tuple[str, str, int, int, int, int, bytes] | None:
    """(src_addr, dst_addr, src_port, dst_port, seq, flags, payload) of a TCP segment."""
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
    return str(src), str(dst), sport, dport, seq, seg[13], seg[doff:]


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


def _frames(pcap: bytes):
    """The IP packet of every record of a classic pcap, in capture order."""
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
        if off + 16 + incl > len(pcap):
            break  # the last record was cut short (tcpdump stopped mid-write)
        frame = pcap[off + 16 : off + 16 + incl]
        off += 16 + incl
        ip = _strip_link(linktype, frame)
        if ip:
            yield ip


def _assemble(segments: dict[int, bytes], *, strict: bool) -> tuple[bytes, bool]:
    """Segments keyed by relative sequence number, as one stream; and whether it has a gap."""
    out = bytearray()
    for rel in sorted(segments):
        data = segments[rel]
        if rel > len(out):
            if strict:
                raise ValueError(f"gap in the TCP stream at relative sequence {rel}")
            return bytes(out), True
        out += data[len(out) - rel :]
    return bytes(out), False


def read_stream(pcap: bytes, dst_port: int) -> bytes:
    """The TCP payload bytes sent to ``dst_port``, in sequence order, deduplicated."""
    # Keyed by sequence number relative to the first segment seen, so a
    # stream that wraps past 2**32 still sorts in order.
    segments: dict[int, bytes] = {}
    base: int | None = None
    for ip in _frames(pcap):
        parsed = _ip_tcp(ip)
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
    return _assemble(segments, strict=True)[0]


@dataclass
class Connection:
    """One direction of one TCP connection; ``opened``: its SYN is in the capture."""

    opened: bool
    base: int
    segments: dict[int, bytes] = field(default_factory=dict)

    def stream(self) -> tuple[bytes, bool]:
        """The bytes up to the first missing segment, and whether one is missing."""
        return _assemble(self.segments, strict=False)


def read_connections(
    pcap: bytes, dst_port: int, src_host: str | None = None, dst_host: str | None = None
) -> list[Connection]:
    """Per connection, the segments sent to ``dst_port`` from ``src_host`` to ``dst_host``."""
    want_src = str(ipaddress.ip_address(src_host)) if src_host else None
    want_dst = str(ipaddress.ip_address(dst_host)) if dst_host else None
    return [
        c
        for _key, c in split_connections(
            pcap,
            lambda src, dst, _sport, dport: (
                dport == dst_port and want_src in (None, src) and want_dst in (None, dst)
            ),
        )
    ]


Key = tuple[str, int, str, int]  # (src, sport, dst, dport)


def split_connections(pcap: bytes, keep) -> list[tuple[Key, Connection]]:
    """Per TCP connection direction, the segments ``keep(src, dst, sport, dport)`` accepts.

    A SYN (or SYN-ACK) starts a new connection, so a 4-tuple reused by a
    redial is two.
    """
    done: list[tuple[Key, Connection]] = []
    live: dict[Key, Connection] = {}
    for ip in _frames(pcap):
        parsed = _tcp_segment(ip)
        if parsed is None:
            continue
        src, dst, sport, dport, seq, flags, payload = parsed
        if not keep(src, dst, sport, dport):
            continue
        key = (src, sport, dst, dport)
        conn = live.get(key)
        if flags & 0x02:  # SYN: the stream starts at seq + 1
            if conn is not None and conn.segments:
                done.append((key, conn))
            live[key] = Connection(True, (seq + 1) & 0xFFFFFFFF)
            continue
        if not payload:
            continue
        if conn is None:
            conn = live[key] = Connection(False, seq)
        rel = (seq - conn.base) & 0xFFFFFFFF
        if len(payload) > len(conn.segments.get(rel, b"")):
            conn.segments[rel] = payload
    return [*done, *live.items()]


def judge(
    conns: list[Connection], *, require_full_sdu: bool = True, join_mid_stream: bool = False
) -> dict:
    """The M7.7.2 part 1 (NET-2) verdict over the connections opened inside the
    capture, and with ``join_mid_stream`` also over those already open when it
    started (N1's tx-load capture: vibe's connections are up since the soak),
    each from :func:`sync_mid_stream`. A joined stream longer than one SDU
    with no such start makes the verdict void; a shorter one cannot hold a
    whole SDU there and is only counted (``too_short``).
    """
    opened = [c for c in conns if c.opened]
    walked: list[tuple[Connection, bytes, bool, int]] = []
    unsynced = too_short = 0
    for c in conns:
        data, gap = c.stream()
        if c.opened:
            walked.append((c, data, gap, 0))
        elif join_mid_stream:
            start = sync_mid_stream(data)
            if start is not None:
                walked.append((c, data[start:], gap, start))
            elif len(data) > 8 + SDU_SIZE:
                unsynced += 1
            else:
                too_short += 1
    per = []
    for c, data, gap, start in walked:
        rep = walk_sdus(data)
        per.append(
            {**rep.summary(), "bytes": len(data), "gap": gap, "opened": c.opened, "skipped": start}
        )
    malformed = [m for p in per for m in p["malformed"]]
    out = {
        "connections": len(walked),
        "joined_mid_stream": len(conns) - len(opened),
        "unsynced": unsynced,
        "too_short": too_short,
        "with_gap": sum(p["gap"] for p in per),
        "sdus": sum(p["sdus"] for p in per),
        "max_len": max((p["max_len"] for p in per), default=0),
        "full_sdus": sum(p["full_sdus"] for p in per),
        "oversized": sum(p["oversized"] for p in per),
        "malformed": malformed[:20],
        "per_connection": per,
    }
    if malformed or out["oversized"]:
        verdict = "fail"
        reason = f"{len(malformed)} malformed SDUs, {out['oversized']} over {SDU_SIZE} bytes"
    elif unsynced:
        verdict = "void"
        reason = f"{unsynced} connections joined mid-stream have no N2N SDU start to judge from"
    elif out["sdus"] == 0:
        verdict = "void"
        reason = (
            "no SDU on a connection the capture could walk"
            if join_mid_stream
            else "no SDU on a connection opened inside the capture"
        )
    elif require_full_sdu and out["full_sdus"] == 0:
        verdict = "void"
        reason = f"no SDU of {SDU_SIZE} bytes: no message over the SDU size was sent"
    else:
        verdict = "pass"
        reason = (
            f"{out['sdus']} SDUs on {len(walked)} connections, none malformed or over "
            f"{SDU_SIZE} bytes, {out['full_sdus']} of exactly {SDU_SIZE}"
        )
    return {"verdict": verdict, "reason": reason, **out}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("pcap", type=Path)
    ap.add_argument("--dst-port", type=int, required=True)
    ap.add_argument(
        "--src-host", help="keep only segments from this address (per-connection mode)"
    )
    ap.add_argument("--dst-host", help="keep only segments to this address (per-connection mode)")
    ap.add_argument("--summary", type=Path, help="write the judge's verdict here (summary.json)")
    ap.add_argument("--no-require-full-sdu", action="store_true")
    ap.add_argument(
        "--join-mid-stream",
        action="store_true",
        help="also walk connections open before the capture, from their first N2N SDU start",
    )
    args = ap.parse_args()
    if args.src_host or args.dst_host or args.summary:
        try:
            conns = read_connections(
                args.pcap.read_bytes(), args.dst_port, args.src_host, args.dst_host
            )
            result = judge(
                conns,
                require_full_sdu=not args.no_require_full_sdu,
                join_mid_stream=args.join_mid_stream,
            )
        except (OSError, ValueError, struct.error) as e:
            result = {"verdict": "void", "reason": f"capture unreadable: {e}"}
        text = json.dumps(result, indent=2)
        print(text)
        if args.summary:
            args.summary.write_text(text + "\n")
        return {"pass": 0, "fail": 1}.get(result["verdict"], 2)
    rep = walk_sdus(read_stream(args.pcap.read_bytes(), args.dst_port))
    print(json.dumps(rep.summary(), indent=2))
    return 1 if rep.malformed or rep.oversized else 0


if __name__ == "__main__":
    sys.exit(main())
