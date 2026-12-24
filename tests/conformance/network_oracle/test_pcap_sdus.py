"""vibe-node's egress on the wire, read SDU by SDU with Haskell's codec rules.

``pcap_sdus`` walks a captured TCP stream with ``decodeSDUHeader``'s rules
(ouroboros-network f4bf3dd0, network-mux/src/Network/Mux/Codec.hs:70-99).
The first test feeds it the bytes vibe-node's mux writes for one
70,000-byte message, framed as a pcap with out-of-order and retransmitted
segments: Haskell's reader sees 5 x 12,288 + 8,560-byte SDUs
(``BL.splitAt sduSize``, Egress.hs:304). The second reads a devnet capture of
vibe-node talking to a Haskell node and skips while there is none.
"""

from __future__ import annotations

import asyncio
import os
import socket
import struct
from pathlib import Path

import pcap_sdus
import pytest

from vibe.core.multiplexer import SDU_SIZE, Bearer, Multiplexer


async def _vibe_wire_bytes(message: bytes) -> bytes:
    a, b = socket.socketpair()
    ra, wa = await asyncio.open_connection(sock=a)
    rb, wb = await asyncio.open_connection(sock=b)
    mux = Multiplexer(Bearer(ra, wa), is_initiator=False)
    ch = mux.add_protocol(3)
    task = asyncio.create_task(mux.run())
    await ch.send(message)
    n_sdus = -(-len(message) // SDU_SIZE)
    try:
        return await asyncio.wait_for(rb.readexactly(len(message) + 8 * n_sdus), 2)
    finally:
        await mux.close()
        await asyncio.gather(task, return_exceptions=True)
        wb.close()


def _pcap(stream: bytes, *, dst_port: int, isn: int) -> bytes:
    """Ethernet/IPv4/TCP frames of ``stream``: 1,448-byte segments, the
    second segment sent last and the first sent twice.
    """
    chunks = [(i, stream[i : i + 1448]) for i in range(0, len(stream), 1448)]
    order = [chunks[0], *chunks[2:], chunks[1], chunks[0]]
    out = bytearray(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1))
    for off, data in order:
        tcp = struct.pack(
            ">HHIIBBHHH", 40000, dst_port, (isn + off) & 0xFFFFFFFF, 0, 5 << 4, 0x18, 65535, 0, 0
        )
        ip = struct.pack(
            ">BBHHHBBH4s4s",
            0x45,
            0,
            20 + len(tcp) + len(data),
            0,
            0,
            64,
            6,
            0,
            b"\xc0\x00\x02\x01",
            b"\xc0\x00\x02\x02",
        )
        frame = b"\x00" * 12 + b"\x08\x00" + ip + tcp + data
        out += struct.pack("<IIII", 0, 0, len(frame), len(frame)) + frame
    return bytes(out)


@pytest.mark.parametrize("isn", [1000, 0xFFFFF000], ids=["isn", "isn-wraps"])
async def test_vibe_egress_reads_as_sdus_of_at_most_12288_bytes(isn: int) -> None:
    msg = bytes(range(256)) * 273 + b"\x01" * 112  # 70,000 bytes
    wire = await _vibe_wire_bytes(msg)
    stream = pcap_sdus.read_stream(_pcap(wire, dst_port=3001, isn=isn), 3001)
    assert stream == wire
    rep = pcap_sdus.walk_sdus(stream)
    assert rep.malformed == [] and rep.trailing == 0
    assert [length for _, _, length in rep.sdus] == [12_288] * 5 + [8_560]
    assert {(num, init) for num, init, _ in rep.sdus} == {(3, False)}
    assert rep.oversized == []


def test_a_zero_length_sdu_is_reported_malformed() -> None:
    stream = struct.pack(">IHH", 0, 8, 0) + struct.pack(">IHH", 0, 8, 2) + b"\x82\x00"
    rep = pcap_sdus.walk_sdus(stream)
    assert len(rep.malformed) == 1 and rep.sdus == [(8, True, 2)]


@pytest.mark.oracle
def test_devnet_capture_of_vibe_to_haskell() -> None:
    """A capture of vibe-node's node-to-node stream to a Haskell 11.2.4 node.

    Set ``VIBE_MUX_PCAP`` (a classic pcap) and ``VIBE_MUX_PCAP_PORT`` (the
    Haskell node's port). The capture must hold a message over 12,288 bytes
    (a block-fetch MsgBlock), so at least one full SDU.
    """
    path = os.environ.get("VIBE_MUX_PCAP")
    port = os.environ.get("VIBE_MUX_PCAP_PORT")
    if not path or not port:
        pytest.skip("no devnet capture: set VIBE_MUX_PCAP and VIBE_MUX_PCAP_PORT")
    rep = pcap_sdus.walk_sdus(pcap_sdus.read_stream(Path(path).read_bytes(), int(port)))
    assert rep.malformed == []
    assert rep.oversized == []
    assert any(length == SDU_SIZE for _, _, length in rep.sdus)
