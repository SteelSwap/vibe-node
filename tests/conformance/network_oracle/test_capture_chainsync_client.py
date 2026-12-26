"""The chain-sync pcap extractor on a synthetic capture.

Checks that ``capture_chainsync_client.extract`` reassembles TCP (out of
order, retransmitted), splits SDUs (Network/Mux/Codec.hs:39-53), keeps only
mini-protocol 2, and splits messages that span SDUs at CBOR item boundaries.
The CBOR splitter is checked against cbor2's encoder, including the
indefinite point list of ``encodeList`` (ChainSync/Codec.hs:204-207).
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

import cbor2
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import capture_chainsync_client as cap  # noqa: E402

CLIENT_PORT, SERVER_PORT = 40001, 3001


def _tcp_ipv4(
    sport: int,
    dport: int,
    seq: int,
    payload: bytes,
    src: bytes = b"\x7f\0\0\1",
    dst: bytes = b"\x7f\0\0\1",
) -> bytes:
    tcp = struct.pack(">HHIIBBHHH", sport, dport, seq, 0, 5 << 4, 0x18, 65535, 0, 0) + payload
    total = 20 + len(tcp)
    ip = struct.pack(">BBHHHBBH4s4s", 0x45, 0, total, 0, 0, 64, 6, 0, src, dst)
    return ip + tcp


def _pcap(packets: list[bytes]) -> bytes:
    out = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 101)
    for p in packets:
        out += struct.pack("<IIII", 0, 0, len(p), len(p)) + p
    return out


def _sdu(num: int, payload: bytes, *, initiator: bool) -> bytes:
    return struct.pack(">IHH", 0, num | (0 if initiator else 0x8000), len(payload)) + payload


def test_cbor_item_end_matches_cbor2() -> None:
    for obj in (
        0,
        2**40,
        -5,
        b"\x01" * 30,
        "x",
        [1, [2, 3]],
        {1: [b"a"]},
        cbor2.CBORTag(24, b"ab"),
        1.5,
    ):
        enc = cbor2.dumps(obj)
        assert cap.cbor_item_end(enc + b"\x00", 0) == len(enc)
        assert cap.cbor_item_end(enc[:-1], 0) is None or len(enc) == 1
    indef = b"\x82\x04\x9f\x80\x82\x05\x58\x20" + b"\x11" * 32 + b"\xff"
    assert cap.cbor_item_end(indef, 0) == len(indef)
    assert cap.cbor_item_end(indef[:-1], 0) is None
    with pytest.raises(ValueError):
        cap.cbor_item_end(b"\xff", 0)


def test_extract_reassembles_and_orders_both_directions() -> None:
    find = b"\x82\x04\x9f\x80\xff"
    found = b"\x83\x05\x80\x82\x80\x00"
    req = b"\x81\x00"
    hs = _sdu(0, b"\x82\x00\xa0", initiator=True)
    # the find-intersect split over two SDUs, the second SDU in one segment with a request
    c1 = hs + _sdu(2, find[:3], initiator=True)
    c2 = _sdu(2, find[3:], initiator=True) + _sdu(2, req, initiator=True)
    s1 = _sdu(2, found, initiator=False)
    pk = [
        _tcp_ipv4(CLIENT_PORT, SERVER_PORT, 1000 + len(c1), c2),  # out of order
        _tcp_ipv4(CLIENT_PORT, SERVER_PORT, 1000, c1),
        _tcp_ipv4(CLIENT_PORT, SERVER_PORT, 1000, c1),  # retransmitted
        _tcp_ipv4(9999, SERVER_PORT, 5, _sdu(2, req, initiator=True)),  # another connection
        _tcp_ipv4(SERVER_PORT, CLIENT_PORT, 77, s1),
    ]
    rows = cap.extract(_pcap(pk), SERVER_PORT)
    assert rows == [
        {"kind": "chain-sync", "dir": "client", "hex": find.hex()},
        {"kind": "chain-sync", "dir": "client", "hex": req.hex()},
        {"kind": "chain-sync", "dir": "server", "hex": found.hex()},
    ]


def test_extract_by_address_when_both_ends_use_the_n2n_port() -> None:
    """Two Haskell nodes: both ends bind the N2N port (ConnectionManager/Core.hs:1482-1490).

    The connection is duplex, so each TCP direction also carries the other
    node's chain-sync instance (direction bit 0x8000 on the client's side,
    clear on the server's), which the extract drops.
    """
    a, b = b"\xc0\0\x02\x02", b"\xc0\0\x02\x03"  # 192.0.2.2 (RFC 5737) is the client
    find = b"\x82\x04\x9f\x80\xff"
    found = b"\x83\x05\x80\x82\x80\x00"
    req = b"\x81\x00"
    await_reply = b"\x81\x01"
    c1 = _sdu(2, find, initiator=True) + _sdu(
        2, await_reply, initiator=False
    )  # the 2nd: a's server
    c2 = _sdu(2, req, initiator=True)
    s1 = _sdu(2, req, initiator=True) + _sdu(2, found, initiator=False)  # the 1st: b's client
    pk = [
        _tcp_ipv4(SERVER_PORT, SERVER_PORT, 500, c1, src=a, dst=b),
        _tcp_ipv4(SERVER_PORT, SERVER_PORT, 900, s1, src=b, dst=a),
        _tcp_ipv4(SERVER_PORT, SERVER_PORT, 500 + len(c1), c2, src=a, dst=b),
    ]
    rows = cap.extract(_pcap(pk), SERVER_PORT, client_addr="192.0.2.2")
    assert rows == [
        {"kind": "chain-sync", "dir": "client", "hex": find.hex()},
        {"kind": "chain-sync", "dir": "server", "hex": found.hex()},
        {"kind": "chain-sync", "dir": "client", "hex": req.hex()},
    ]
    # by port alone every segment looks like the client's: the reason for --client-addr
    assert {r["dir"] for r in cap.extract(_pcap(pk), SERVER_PORT)} == {"client"}
