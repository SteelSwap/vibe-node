#!/usr/bin/env python3
"""Extract one node-to-node connection's block-fetch messages from a pcap, and check them.

For the devnet checks of the block-fetch client (m7.7.9b, deferred to the
devnet run): capture a node's outbound connection to a Haskell node
(``tcpdump -w``, classic pcap, on the client's side), then::

    python3 tests/conformance/network_oracle/capture_blockfetch_client.py capture.pcap \\
        --server-port <haskell-n2n-port> --client vibe \\
        --out tests/conformance/vectors/network/blockfetch-client/devnet_vibe_<peer>.jsonl

``--client`` names the node that opened the connection: ``haskell`` (one
Haskell node fetching from another, which pins what Haskell's client sends)
or ``vibe``. Each output line is one block-fetch message, ``{"kind":
"block-fetch", "dir": "client" | "server", "hex": ...}``, in the order the
capture saw its last byte, after one ``{"kind": "meta", ...}`` line. Blocks
are recorded by length and Blake2b-256 of the bytes only (``"block": {"len",
"blake2b_256"}``): no chain data lands in the repository.

:func:`check` is what ``tests/conformance/network/test_blockfetch_client_vectors.py``
runs on every such file (it skips while there is none): the client sends
``MsgRequestRange`` with ``from <= to`` (by slot), every range is answered
by ``MsgNoBlocks`` or one batch, replies come in request order, and a
``MsgClientDone`` is the client's last message. For the C2 gate
(rework-plan.md section 4.4) two files, one per Haskell peer, of one vibe run
must each pass with at least one block fetched.

Wire formats (ouroboros-network f4bf3dd0): the SDU header of
network-mux/src/Network/Mux/Codec.hs:39-53; block-fetch is mini-protocol 3
(cardano-diffusion/lib/Cardano/Network/NodeToNode.hs); the messages are
``codecBlockFetch`` (protocols/lib/Ouroboros/Network/Protocol/BlockFetch/Codec.hs:78-137).

Standard library only (3.11+), so it runs on the devnet host's own python3.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import capture_chainsync_client as cs  # noqa: E402

BLOCK_FETCH = 3
DIR_BIT = 0x8000


class _Direction:
    """One TCP direction: reassembled bytes, then SDUs, then block-fetch messages."""

    def __init__(self, base: int | None) -> None:
        self.base = base
        self.stream = bytearray()
        self.pending: dict[int, bytes] = {}
        self.sdu_off = 0
        self.bf = bytearray()
        self.bf_off = 0

    def add(self, seq: int, payload: bytes) -> list[bytes]:
        if self.base is None:
            self.base = seq
        rel = (seq - self.base) & 0xFFFFFFFF
        if len(payload) > len(self.pending.get(rel, b"")):
            self.pending[rel] = payload
        while True:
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
            if (num & ~DIR_BIT) == BLOCK_FETCH:
                self.bf += body
        out = []
        while True:
            end = cs.cbor_item_end(bytes(self.bf), self.bf_off)
            if end is None:
                break
            out.append(bytes(self.bf[self.bf_off : end]))
            self.bf_off = end
        return out


def _row(direction: str, msg: bytes) -> dict:
    if direction == "server" and msg[:2] == b"\x82\x04":
        block = msg[2:]
        return {
            "kind": "block-fetch",
            "dir": "server",
            "tag": 4,
            "block": {
                "len": len(block),
                "blake2b_256": hashlib.blake2b(block, digest_size=32).hexdigest(),
            },
        }
    return {"kind": "block-fetch", "dir": direction, "hex": msg.hex()}


def extract(pcap: bytes, server_port: int, client_port: int | None = None) -> list[dict]:
    """The block-fetch messages of the first connection to ``server_port``, in capture order."""
    packets = list(cs._packets(pcap))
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
        delta = ((seq - first + 2**31) & 0xFFFFFFFF) - 2**31
        lows[initiator] = min(lows.get(initiator, 0), delta)
    base = {d: (firsts[d] + lows[d]) & 0xFFFFFFFF for d in firsts}
    client = _Direction(base.get(True))
    server = _Direction(base.get(False))
    rows: list[dict] = []
    for sport, dport, seq, payload in packets:
        if dport == server_port and (client_port is None or sport == client_port):
            client_port = sport
            rows.extend(_row("client", m) for m in client.add(seq, payload))
        elif sport == server_port and client_port is not None and dport == client_port:
            rows.extend(_row("server", m) for m in server.add(seq, payload))
    return rows


def _slot(buf: bytes, off: int) -> tuple[int | None, int]:
    """(slot or ``None`` for genesis, offset after) of an ``encodePoint`` at ``off``."""
    if buf[off] == 0x80:
        return None, off + 1
    assert buf[off] == 0x82, "a point is [] or [slot, hash]"
    info = buf[off + 1] & 0x1F
    if info < 24:
        slot, p = info, off + 2
    else:
        n = 1 << (info - 24)
        slot, p = int.from_bytes(buf[off + 2 : off + 2 + n], "big"), off + 2 + n
    return slot, cs.cbor_item_end(buf, p) or p


def check(rows: list[dict]) -> dict:
    """The protocol checks of one connection; returns counts, raises ``AssertionError``.

    ``rows`` are :func:`extract`'s (with or without the meta line).
    """
    outstanding: list[tuple[int | None, int | None]] = []
    state = "idle"  # of the reply being read: idle, busy, streaming
    ranges = blocks = no_blocks = 0
    done = False
    for r in rows:
        if r.get("kind") != "block-fetch":
            continue
        if r["dir"] == "client":
            assert not done, "a client message after MsgClientDone"
            msg = bytes.fromhex(r["hex"])
            if msg == b"\x81\x01":
                done = True
                continue
            assert msg[:2] == b"\x83\x00", f"not a client message: {r['hex'][:16]}"
            lo, p = _slot(msg, 2)
            hi, _ = _slot(msg, p)
            assert lo is None or (hi is not None and lo <= hi), "range from > to"
            outstanding.append((lo, hi))
            ranges += 1
            continue
        tag = r["tag"] if "tag" in r else bytes.fromhex(r["hex"])[1]
        if state == "streaming":
            assert tag in (4, 5), f"message {tag} while streaming"
            if tag == 4:
                blocks += 1
            else:
                state = "idle"
                outstanding.pop(0)
            continue
        assert outstanding, f"server message {tag} with no request outstanding"
        assert tag in (2, 3), f"message {tag} in BFBusy"
        if tag == 3:
            no_blocks += 1
            outstanding.pop(0)
        else:
            state = "streaming"
    return {
        "ranges": ranges,
        "blocks": blocks,
        "no_blocks": no_blocks,
        "client_done": done,
        "unanswered": len(outstanding),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("pcap", type=Path)
    ap.add_argument("--server-port", type=int, required=True)
    ap.add_argument("--client-port", type=int)
    ap.add_argument("--client", choices=("haskell", "vibe"), required=True)
    ap.add_argument("--node-version", default="11.2.4")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    rows = extract(args.pcap.read_bytes(), args.server_port, args.client_port)
    meta = {"kind": "meta", "client": args.client, "haskell_node_version": args.node_version}
    summary = check(rows)
    args.out.write_text("".join(json.dumps(r) + "\n" for r in [meta, *rows]))
    print(f"{len(rows)} block-fetch messages -> {args.out}: {summary}")
    return 0 if rows else 1


if __name__ == "__main__":
    sys.exit(main())
