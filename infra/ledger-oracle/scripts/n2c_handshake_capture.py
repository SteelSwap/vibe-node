#!/usr/bin/env python3
"""Send raw N2C handshake proposals to a live cardano-node 11.2.4 and record its answers.

Module m7.8.1a (VNODE-654). The N2C handshake server's answer to a proposal
is a few bytes, but they carry Haskell texts (``show`` of the version data,
``show`` of a cborg ``Term``) and Haskell's choices for malformed input
(dropped keys, the size limit, decoder failures that end the connection with
no reply). ``cardano-cli`` only ever sends well-formed proposals, so this
script speaks the wire protocol itself, one fresh connection per proposal.

Runs inside the devnet-init image (the pinned 11.2.4 release binaries plus
Debian's python3; standard library only), through ``n2c_handshake_devnet.sh``
under the devnet lock, exactly like m7.0.10b's ``n2c_submit.py``:

1. ``apply_tx_corpus.chain``: a fresh ``conway`` environment (network magic
   42) and a short forged chain, then a peerless, non-forging node on it
   (``apply_tx_corpus.observer``);
2. for each proposal in :data:`PROPOSALS`: connect to the node's socket, send
   the bytes as one handshake SDU, and record the first complete reply
   message, or the connection ending, or no answer within the wait. After
   each one: whether the node is still running, and its handshake traces.

Output, in ``--out``: ``n2c_handshake.jsonl`` (one row per proposal) and
``n2c_handshake.meta.json``. Copy both to ``tests/conformance/vectors/network/``;
``tests/conformance/test_n2c_handshake_vectors.py`` then checks that vibe's
pure server (``vibe.cardano.network.handshake.server.run_n2c_handshake_server``)
gives the same bytes to the same proposals.

Wire formats (paths under vendor/, the 11.2.4 pins):

* mux SDU: u32 timestamp, u16 direction bit | mini-protocol number, u16
  length, big endian (network-mux/src/Network/Mux/Codec.hs:39-53); the
  handshake is mini-protocol 0 and runs straight on the bearer
  (``runHandshakeServer``, ouroboros-network/framework/lib/Ouroboros/Network/Protocol/Handshake.hs:256-277);
* ``MsgProposeVersions [0, {versionNumber: versionData}]``; ``NodeToClientV_23``
  is ``23 | 0x8000 = 32791``, version data ``[networkMagic, query]``
  (cardano-diffusion/api/lib/Cardano/Network/NodeToClient/Version.hs:84-152);
* replies ``[1, v, data]``, ``[2, refuseReason]``, ``[3, versionTable]``
  (ouroboros-network/framework/lib/Ouroboros/Network/Protocol/Handshake/Codec.hs:119-150);
  after ``MsgQueryReply`` the handler sleeps ``handshake_QUERY_SHUTDOWN_DELAY``
  (20 s, Handshake.hs:279-283) but the node closes the socket at once
  (ConnectionManager/Core.hs:903-905, Server.hs:241-248); the script closes
  its end itself once the reply is in;
* the local server runs with ``noTimeLimitsHandshake``
  (cardano-diffusion/lib/Cardano/Network/Diffusion.hs:92-100): a proposal cut
  short gets no answer at all, recorded as ``no_reply`` after ``--wait``.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import apply_tx_corpus as corpus  # noqa: E402

HANDSHAKE = 0
SDU_MAX = 12288
V23 = 23 | 0x8000
MAGIC = corpus.MAGIC  # 42

TRACE_OPTIONS = {
    "Net.Mux.Local": {"severity": "Info"},
    "Net.Handshake.Local": {"severity": "Debug", "detail": "DDetailed"},
    "Net.Server.Local": {"severity": "Info"},
    "Net.InboundGovernor.Local": {"severity": "Info"},
    "Net.ConnectionManager.Local": {"severity": "Info"},
}


# ---------------------------------------------------------------------------
# minimal CBOR
# ---------------------------------------------------------------------------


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


def bstr(b: bytes) -> bytes:
    return head(2, len(b)) + b


def arr(*items: bytes) -> bytes:
    return head(4, len(items)) + b"".join(items)


F, T = b"\xf4", b"\xf5"


def vdata(magic: int, query: bool = False) -> bytes:
    return arr(uint(magic), T if query else F)


def propose(entries: list[tuple[bytes, bytes]]) -> bytes:
    return arr(uint(0), head(5, len(entries)) + b"".join(k + v for k, v in entries))


def item_end(b: bytes, i: int = 0) -> int:
    """Offset just after the CBOR data item starting at ``i`` (IndexError if cut short)."""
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
        raise ValueError(f"bad additional info {ai} at {i - 1}")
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


# ---------------------------------------------------------------------------
# The proposals (label -> bytes, why)
# ---------------------------------------------------------------------------


def _proposals() -> list[tuple[str, bytes, str]]:
    ok = (uint(V23), vdata(MAGIC))
    big_entries = [(uint(V23 + 1 + i), tstr("x" * 20)) for i in range(250)]
    rows = [
        ("v23", propose([ok]), "the one version 11.2.4 speaks"),
        (
            "v23-noncanonical-key",
            propose([(b"\x1a\x00\x00\x80\x17", vdata(MAGIC))]),
            "key in 5 bytes",
        ),
        (
            "v16-v20-no-bit",
            propose([(uint(v), vdata(MAGIC)) for v in range(16, 21)]),
            "pre-M7 table",
        ),
        (
            "v16-v20-bit",
            propose([(uint(v | 0x8000), vdata(MAGIC)) for v in range(16, 21)]),
            "old versions",
        ),
        (
            "v16-v23-bit",
            propose([(uint(v | 0x8000), vdata(MAGIC)) for v in range(16, 24)]),
            "older + V23",
        ),
        ("v23-v24", propose([ok, (uint(V23 + 1), vdata(MAGIC))]), "a newer version too"),
        ("v23-v24-garbage", propose([ok, (uint(V23 + 1), tstr("?"))]), "newer version, odd data"),
        ("empty", propose([]), "no versions"),
        ("text-key", propose([(tstr("a"), vdata(MAGIC)), ok]), "undecodable key first"),
        ("negative-key", propose([(nint(-1), vdata(MAGIC)), ok]), "-1 has bit 15 set"),
        ("bignum-key", propose([(b"\xc2\x42\x80\x17", vdata(MAGIC))]), "TInteger key"),
        ("wrong-magic", propose([(uint(V23), vdata(2))]), "Refused text"),
        ("wrong-magic-query", propose([(uint(V23), vdata(2, True))]), "Refused text, query"),
        ("query", propose([(uint(V23), vdata(MAGIC, True))]), "MsgQueryReply"),
        ("magic-2^32", propose([(uint(V23), vdata(2**32))]), "out of bound"),
        ("magic-negative", propose([(uint(V23), arr(nint(-1), F))]), "out of bound, negative"),
        ("magic-uint64-max", propose([(uint(V23), arr(b"\x1b" + b"\xff" * 8, F))]), "TInteger"),
        ("data-short", propose([(uint(V23), arr(uint(MAGIC)))]), "show TList"),
        ("data-long", propose([(uint(V23), arr(uint(MAGIC), F, uint(1)))]), "show TList"),
        ("data-indefinite", propose([(uint(V23), b"\x9f\x18\x2a\xf4\xff")]), "show TListI"),
        ("data-string", propose([(uint(V23), tstr("garbage"))]), "show TString"),
        ("data-text-escapes", propose([(uint(V23), tstr('é1€"\\\n\x0eH\x7f'))]), "showLitString"),
        (
            "data-bytes",
            propose([(uint(V23), bstr(bytes([0, 1, 14, 72, 127, 128, 255, 49])))]),
            "show TBytes",
        ),
        (
            "data-mixed",
            propose(
                [
                    (
                        uint(V23),
                        arr(
                            b"\xa2\x01\x20\x02\x80",
                            b"\xd8\x18\x41\x01",
                            b"\xf6",
                            b"\xf7",
                            b"\xf8\x20",
                            b"\x5f\x41\x61\x41\x62\xff",
                            b"\x7f\x61\x61\xff",
                            b"\xbf\x01\x02\xff",
                            b"\xc2\x41\x05",
                            b"\x3b" + b"\xff" * 8,
                        ),
                    )
                ]
            ),
            "show of every other Term constructor",
        ),
        (
            "data-floats",
            propose(
                [
                    (
                        uint(V23),
                        arr(
                            b"\xf9\x3e\x00",
                            b"\xf9\x80\x00",
                            b"\xf9\x7c\x00",
                            b"\xf9\xfc\x00",
                            b"\xf9\x7e\x00",
                            b"\xfa\x3d\xcc\xcc\xcd",
                            b"\xfa\x7f\x7f\xff\xff",
                            b"\xfa\x00\x00\x00\x01",
                            b"\xfb" + struct.pack(">d", 0.1),
                            b"\xfb" + struct.pack(">d", 1e23),
                            b"\xfb" + struct.pack(">d", 1e7),
                            b"\xfb" + struct.pack(">d", 1234567.0),
                            b"\xfb" + struct.pack(">d", 0.01),
                            b"\xfb" + struct.pack(">d", -2.5),
                            b"\xfb" + struct.pack(">d", 5e-324),
                        ),
                    )
                ]
            ),
            "showFloat",
        ),
        ("data-deep", propose([(uint(V23), b"\x81" * 2000 + b"\x00")]), "deep nesting"),
        ("duplicate-v23", propose([ok, ok]), "unordered version"),
        (
            "unordered",
            propose([(uint(V23), vdata(MAGIC)), (uint(32790), vdata(MAGIC))]),
            "V22 after V23 dropped",
        ),
        ("accept-in-propose", arr(uint(1), uint(V23), vdata(MAGIC)), "unexpected key (1, 3)"),
        ("propose-len-3", arr(uint(0), b"\xa1" + b"".join(ok), uint(0)), "unexpected key (0, 3)"),
        ("query-reply-in-propose", arr(uint(3), b"\xa1" + b"".join(ok)), "unexpected key (3, 2)"),
        ("indefinite-map", b"\x82\x00\xbf" + b"".join(ok) + b"\xff", "decodeMapLen"),
        ("indefinite-list", b"\x9f\x00\xa1" + b"".join(ok) + b"\xff", "decodeListLen"),
        ("noncanonical-tag", b"\x82\x18\x00\xa1" + b"".join(ok), "decodeWord, any width"),
        ("not-cbor", b"\xff\xff", "decoder failure"),
        ("trailing-bytes", propose([ok]) + b"\x00\x01", "bytes after the message"),
        ("over-limit", propose([ok, *big_entries]), "more than 5760 bytes"),
        ("truncated", propose([ok])[:-1], "cut short: noTimeLimitsHandshake waits"),
    ]
    return rows


PROPOSALS = _proposals()


# ---------------------------------------------------------------------------
# One connection
# ---------------------------------------------------------------------------


class Closed(Exception):
    """The node ended the connection."""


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


def probe(sock_path: str, proposal: bytes, wait: float) -> dict:
    """Send ``proposal`` on the handshake channel; the first reply or how the connection ended."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(wait)
    sock.connect(sock_path)
    t0 = time.monotonic()
    res: dict = {}
    try:
        for at in range(0, len(proposal), SDU_MAX):
            chunk = proposal[at : at + SDU_MAX]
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
                    if end < len(buf):
                        res["reply_trailing_hex"] = buf[end:].hex()
                    break
            _ts, mode_proto, length = struct.unpack(">IHH", _recv_exact(sock, 8))
            if mode_proto & 0x7FFF != HANDSHAKE or not mode_proto & 0x8000:
                raise RuntimeError(f"unexpected SDU header {mode_proto:#06x}")
            buf += _recv_exact(sock, length)
    except Closed as e:
        res.update(outcome="closed", closed_by=str(e))
    except TimeoutError:
        res.update(outcome="no_reply")
    finally:
        res["elapsed_ms"] = round((time.monotonic() - t0) * 1000)
        sock.close()
    return res


def capture(out: Path, wait: float) -> None:
    with corpus.observer(out, TRACE_OPTIONS) as (node, cli_env, tip, log):
        sock = cli_env[-1]
        time.sleep(2)
        offset = log.stat().st_size
        rows = []
        for label, data, why in PROPOSALS:
            res = probe(sock, data, wait)
            time.sleep(1)
            with log.open("rb") as f:
                f.seek(offset)
                new = f.read()
            offset += len(new)
            traces = []
            for raw in new.decode(errors="replace").splitlines():
                try:
                    obj = json.loads(raw)
                except ValueError:
                    obj = {"raw": raw}
                if isinstance(obj, dict):
                    obj.pop("host", None)
                    obj.pop("thread", None)
                traces.append(obj)
            row = {
                "label": label,
                "why": why,
                "proposal_hex": data.hex(),
                **res,
                "node_running": node.poll() is None,
                "traces": traces,
            }
            rows.append(row)
            print(
                json.dumps(
                    {k: row.get(k) for k in ("label", "outcome", "reply_hex", "node_running")}
                )
            )
            if not row["node_running"]:
                raise RuntimeError("the node exited")
        version = corpus.run("cardano-node", "--version").stdout
    (out / "n2c_handshake.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    meta = {
        "network_magic": MAGIC,
        "node_version": version.strip(),
        "tip": tip,
        "wait_s": wait,
        "script": "infra/ledger-oracle/scripts/n2c_handshake_capture.py",
    }
    (out / "n2c_handshake.meta.json").write_text(json.dumps(meta, indent=2) + "\n")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--wait", type=float, default=10.0, help="seconds to wait for an answer")
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    corpus.chain(args.out)
    capture(args.out, args.wait)
    os.system(f"chmod -R a+rX {args.out}")  # noqa: S605 - readable for the copy back
    return 0


if __name__ == "__main__":
    sys.exit(main())
