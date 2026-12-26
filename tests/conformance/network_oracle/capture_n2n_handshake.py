#!/usr/bin/env python3
"""Send raw N2N handshake proposals to a live Haskell node and record its answers.

Module m7.7.4b (VNODE-691), the node-to-node twin of
``infra/ledger-oracle/scripts/n2c_handshake_capture.py``. ``cardano-cli ping``
only sends well-formed tables (``capture_n2n_ping.py`` covers those against
vibe), so this script speaks the wire protocol itself: one fresh TCP
connection per proposal, sent as handshake SDUs, then the first complete
reply, the connection closing, or nothing within ``--wait`` seconds. The
first row is a version query, whose ``MsgQueryReply`` is the node's own
table: ``test_n2n_handshake_vectors.py`` builds vibe's table with the same
local fields (magic, diffusion mode, peer sharing, V16 or not) from it and
then requires the same reply bytes for every row.

Standard library only; runs on the devnet host's own python3 (3.11+), under
the devnet lock, against one of the devnet's Haskell 11.2.4 nodes::

    python3 tests/conformance/network_oracle/capture_n2n_handshake.py \\
        --target <haskell-host>:<n2n-port> --magic <devnet-magic> \\
        --node-version "$(cardano-node --version | head -1)" \\
        --out tests/conformance/vectors/network/n2n_handshake.json

Wire formats (ouroboros-network f4bf3dd0, paths under vendor/ouroboros-network/):

* SDU: u32 timestamp, u16 direction bit | mini-protocol number, u16 length
  (network-mux/src/Network/Mux/Codec.hs:39-53); the handshake is
  mini-protocol 0 and runs on the bearer before the mux
  (``runHandshakeServer``, ouroboros-network/framework/lib/Ouroboros/Network/Protocol/Handshake.hs:256-277);
* version data ``[magic, initiatorOnly, peerSharing, query]`` up to V15 and
  ``[..., perasSupport]`` from V16
  (cardano-diffusion/api/lib/Cardano/Network/NodeToNode/Version.hs:170-227);
* replies ``[1, v, data]``, ``[2, refuseReason]``, ``[3, versionTable]``
  (ouroboros-network/framework/lib/Ouroboros/Network/Protocol/Handshake/Codec.hs:119-150);
* the N2N server runs with ``timeLimitsHandshake`` (10 s in ``StPropose``,
  Codec.hs:80-88; cardano-diffusion/lib/Cardano/Network/Diffusion.hs:82-91), so
  a proposal cut short is closed after about 10 s: ``--wait`` must be longer.
"""

from __future__ import annotations

import argparse
import json
import socket
import struct
import time
from pathlib import Path

HANDSHAKE = 0
SDU_MAX = 12288
F, T = b"\xf4", b"\xf5"


def head(major: int, n: int) -> bytes:
    if n < 24:
        return bytes([major << 5 | n])
    for ai, fmt in ((24, ">B"), (25, ">H"), (26, ">I"), (27, ">Q")):
        if n < 1 << (8 * struct.calcsize(fmt)):
            return bytes([major << 5 | ai]) + struct.pack(fmt, n)
    raise ValueError(n)


def uint(n: int) -> bytes:
    return head(0, n)


def nint(n: int) -> bytes:
    return head(1, -1 - n)


def tstr(s: str) -> bytes:
    b = s.encode()
    return head(3, len(b)) + b


def arr(*items: bytes) -> bytes:
    return head(4, len(items)) + b"".join(items)


def vd(magic: int, io: bool = True, ps: int = 0, query: bool = False, peras=None) -> bytes:
    items = [uint(magic), T if io else F, uint(ps), T if query else F]
    if peras is not None:
        items.append(T if peras else F)
    return arr(*items)


def propose(entries: list[tuple[bytes, bytes]]) -> bytes:
    return arr(uint(0), head(5, len(entries)) + b"".join(k + v for k, v in entries))


def ping_table(magic: int, query: bool) -> bytes:
    """``cardano-cli ping``'s table (cardano-diffusion/ping/Cardano/Network/Ping.hs:1240-1257)."""
    return propose(
        [
            (uint(14), vd(magic, query=query)),
            (uint(15), vd(magic, query=query)),
            (uint(16), vd(magic, query=query, peras=True)),
        ]
    )


def item_end(b: bytes, i: int = 0) -> int:
    """Offset just after the CBOR data item at ``i`` (IndexError if cut short)."""
    ib = b[i]
    major, ai = ib >> 5, ib & 31
    i += 1
    if ai < 24:
        n = ai
    elif ai in (24, 25, 26, 27):
        size = 1 << (ai - 24)
        if i + size > len(b):
            raise IndexError("short head")
        n = int.from_bytes(b[i : i + size], "big")
        i += size
    elif ai == 31:
        n = None
    else:
        raise ValueError(f"bad additional info {ai}")
    if major in (0, 1) or (major == 7 and n is not None):
        return i
    if major in (2, 3):
        if n is None:
            while b[i] != 0xFF:
                i = item_end(b, i)
            return i + 1
        if i + n > len(b):
            raise IndexError("short string")
        return i + n
    if major == 6:
        return item_end(b, i)
    if major == 7:
        raise ValueError("break outside an indefinite item")
    per = 1 if major == 4 else 2
    if n is None:
        while b[i] != 0xFF:
            i = item_end(b, i)
        return i + 1
    for _ in range(n * per):
        i = item_end(b, i)
    return i


def proposals(magic: int) -> list[tuple[str, list[bytes], str]]:
    """(label, SDU payloads, why). The first row must be the query."""
    ok15 = (uint(15), vd(magic))
    big = [(uint(100 + i), tstr("x" * 20)) for i in range(250)]
    one = lambda *e: [propose(list(e))]  # noqa: E731
    return [
        ("ping-query", [ping_table(magic, True)], "MsgQueryReply: the node's own table"),
        ("ping", [ping_table(magic, False)], "accept the greatest common version"),
        ("v14", one((uint(14), vd(magic))), "V14 only"),
        (
            "v15-ir-ps",
            one((uint(15), vd(magic, io=False, ps=1))),
            "InitiatorAndResponder, sharing",
        ),
        ("v16-only", one((uint(16), vd(magic, peras=True))), "V16 only, 5 fields"),
        ("v16-four-fields", one((uint(16), vd(magic))), "V16 without perasSupport"),
        ("v15-five-fields", one((uint(15), vd(magic, peras=False))), "V15 with perasSupport"),
        ("wrong-magic", [ping_table(magic + 1, False)], "Refused: show local /= show remote"),
        ("wrong-magic-query", [ping_table(magic + 1, True)], "Refused, query"),
        ("empty", [propose([])], "VersionMismatch"),
        ("v13", one((uint(13), vd(magic))), "VersionMismatch, unknown key dropped"),
        (
            "unknown-keys",
            one((uint(13), uint(0)), ok15, (uint(32791), F)),
            "keys the codec cannot decode are dropped",
        ),
        ("text-key", one((tstr("a"), vd(magic)), ok15), "unexpected term key"),
        ("peer-sharing-2", one((uint(15), vd(magic, ps=2))), "peerSharing is out of bound"),
        ("magic-2^32", one((uint(15), vd(2**32))), "networkMagic out of bound"),
        (
            "magic-negative",
            one((uint(15), arr(nint(-1), T, uint(0), F))),
            "out of bound, negative",
        ),
        (
            "magic-bignum",
            one((uint(15), arr(b"\x1b" + b"\xff" * 8, T, uint(0), F))),
            "TInteger: unexpected encoding",
        ),
        (
            "data-indefinite",
            one((uint(15), b"\x9f" + uint(magic) + T + b"\x00" + F + b"\xff")),
            "TListI",
        ),
        ("data-short", one((uint(15), arr(uint(magic), T, uint(0)))), "show TList"),
        ("data-string", one((uint(15), tstr("garbage"))), "show TString"),
        ("duplicate", one(ok15, ok15), "unordered version: decoder failure"),
        ("unordered", one(ok15, (uint(14), vd(magic))), "unordered version: decoder failure"),
        ("accept-in-propose", [arr(uint(1), uint(15), vd(magic))], "unexpected key (1, 3)"),
        ("query-reply-in-propose", [arr(uint(3), head(5, 1) + b"".join(ok15))], "unexpected key"),
        ("indefinite-map", [b"\x82\x00\xbf" + b"".join(ok15) + b"\xff"], "decodeMapLen"),
        ("not-cbor", [b"\xff\xff"], "decoder failure"),
        ("trailing-bytes", [propose([ok15]) + b"\x00\x01"], "bytes after the message"),
        ("over-limit", [propose([ok15, *big])], "more than 5760 bytes"),
        ("two-sdus", [propose([ok15])[:4], propose([ok15])[4:]], "one message in two SDUs"),
        ("truncated", [propose([ok15])[:-1]], "cut short: closed by the 10 s time limit"),
        ("silent", [], "no proposal at all: closed by the 10 s time limit"),
    ]


class Closed(Exception):
    pass


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    data = b""
    while len(data) < n:
        try:
            chunk = sock.recv(n - len(data))
        except ConnectionResetError as e:
            raise Closed(f"ECONNRESET ({e})") from e
        if not chunk:
            raise Closed("EOF")
        data += chunk
    return data


def probe(host: str, port: int, payloads: list[bytes], wait: float) -> dict:
    sock = socket.create_connection((host, port), timeout=wait)
    sock.settimeout(wait)
    t0 = time.monotonic()
    res: dict = {}
    try:
        for i, p in enumerate(payloads):
            if i:
                time.sleep(0.2)
            for at in range(0, len(p), SDU_MAX):
                chunk = p[at : at + SDU_MAX]
                ts = int(time.monotonic() * 1e6) & 0xFFFFFFFF
                sock.sendall(struct.pack(">IHH", ts, HANDSHAKE, len(chunk)) + chunk)
        buf = b""
        while True:
            if buf:
                try:
                    end = item_end(buf)
                except IndexError:
                    end = None
                if end is not None:
                    res.update(outcome="reply", reply_hex=buf[:end].hex())
                    break
            _ts, word, length = struct.unpack(">IHH", _recv_exact(sock, 8))
            if word & 0x7FFF != HANDSHAKE or not word & 0x8000:
                raise RuntimeError(f"unexpected SDU header {word:#06x}")
            buf += _recv_exact(sock, length)
    except Closed as e:
        res.update(outcome="closed", closed_by=str(e))
    except TimeoutError:
        res.update(outcome="no_reply")
    finally:
        res["elapsed_s"] = round(time.monotonic() - t0, 3)
        sock.close()
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--target", required=True, help="host:port of a Haskell N2N listener")
    ap.add_argument("--magic", type=int, required=True)
    ap.add_argument("--wait", type=float, default=15.0)
    ap.add_argument("--node-version", default="")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    host, _, port = args.target.rpartition(":")
    rows = []
    for label, payloads, why in proposals(args.magic):
        res = probe(host, int(port), payloads, args.wait)
        rows.append(
            {"label": label, "why": why, "payloads_hex": [p.hex() for p in payloads], **res}
        )
        print(json.dumps({k: rows[-1].get(k) for k in ("label", "outcome", "elapsed_s")}))
        time.sleep(1.0)
    doc = {
        "captured_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "node_version": args.node_version,
        "network_magic": args.magic,
        "wait_s": args.wait,
        "script": "tests/conformance/network_oracle/capture_n2n_handshake.py",
        "rows": rows,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(doc, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
