#!/usr/bin/env python3
"""The mini-protocol 4 (N2N TxSubmission2) messages of a pcap per direction, judged for NET-18.

M7.7.6, finding NET-18: the preview host logged tx-submission decode
failures on 44- and 84-byte messages from Haskell peers. Those are the sizes
of a ``MsgReplyTxIds`` with one or two Conway ``GenTxId``s and a size of
256..65535 bytes, and both shapes decode in the unit tests; this checks the
hypothesis on the wire. N1's tx-load step captures haskell-node-1's port 3001
(``infra/devnet/scripts/sdu_pcap.sh`` with ``JUDGE=mp4``) while transactions
are submitted to haskell-node-1, whose tx-submission outbound then offers
them to vibe-relay's inbound::

    python tests/conformance/network_oracle/pcap_mp4.py sdu.pcap --port 3001 \
        --vibe-host 192.0.2.3 --haskell-host 192.0.2.1 --summary summary.json

Each direction of every TCP connection between the two hosts with one end on
``--port`` is walked SDU by SDU (``decodeSDUHeader``, ouroboros-network
f4bf3dd0, network-mux/src/Network/Mux/Codec.hs:70-99). The payloads of
mini-protocol 4 (``txSubmissionMiniProtocolNum``,
cardano-diffusion/lib/Cardano/Network/NodeToNode.hs:548) are joined per
sender and mux direction (the header's mode bit), split into CBOR items, and
each item is decoded with vibe's port of consensus's ``cTxSubmission2Codec``
(``cardano_codec_tx_submission2``; ``codecTxSubmission2``, TxSubmission2/Codec.hs:240-256).

The connections are up since the soak, so the capture joins them mid-stream.
Such a stream starts at the first offset, within one SDU's length, from which
every SDU header to the end is an N2N one: a mini-protocol number in
``N2N_NUMS`` and 1..12,288 bytes (``makeSocketBearer'``, network-mux/src/Network/Mux/Bearer.hs:83-86). Its channels start at their first SDU from
which a whole message decodes. Each stream is walked up to its first missing
segment.

Verdict, written as a battery ``summary.json`` with ``--summary``:

- fail: a mini-protocol 4 item is not well-formed CBOR or does not decode, or
  a 44- or 84-byte message from haskell-node-1 is not a ``MsgReplyTxIds`` with
  one or two Conway ``GenTxId``s (the hypothesis is refuted);
- void: no mini-protocol 4 message between the two hosts, no
  ``MsgReplyTxIds`` with a txid from haskell-node-1 (the load never reached
  vibe), no 44-byte message from haskell-node-1, or an unreadable capture;
- pass: otherwise.

Exit 0 pass, 1 fail, 2 void. It needs vibe's packages: on the devnet it runs
in the devnet-tests image.
"""

from __future__ import annotations

import argparse
import ipaddress
import itertools
import json
import struct
import sys
from collections import Counter
from pathlib import Path

from pcap_sdus import SDU_SIZE, Connection, split_connections

from vibe.cardano.binary.decoding import DecoderErrorDeserialiseFailure
from vibe.cardano.network.txsubmission.cardano_codec import cardano_codec_tx_submission2
from vibe.cardano.network.txsubmission.codec import MsgReplyTxIds
from vibe.cardano.serialization.cardano_block import cbor_item_end
from vibe.core.protocols.codec import CodecError

#: The N2N mini-protocol numbers (``handshakeProtocolNum``, ouroboros-network
#: framework/lib/Ouroboros/Network/Protocol/Handshake.hs:57-58, and
#: ``chainSyncMiniProtocolNum`` to ``perasVoteDiffusionMiniProtocolNum``,
#: cardano-diffusion/lib/Cardano/Network/NodeToNode.hs:541-560).
N2N_NUMS = frozenset({0, 2, 3, 4, 8, 10, 16, 17})
TX_SUBMISSION = 4
CONWAY = 6
#: NET-18's message sizes and the txid count of a ``MsgReplyTxIds`` of that size.
NET18_SHAPES = {44: 1, 84: 2}


def iter_sdus(data: bytes, start: int):
    """(num, from_initiator, payload) of each whole SDU from ``start``."""
    off = start
    while off + 8 <= len(data):
        _ts, word, n = struct.unpack_from(">IHH", data, off)
        if off + 8 + n > len(data):
            break
        yield word & 0x7FFF, not word & 0x8000, data[off + 8 : off + 8 + n]
        off += 8 + n


def _n2n_header(num: int, n: int) -> bool:
    return num in N2N_NUMS and 0 < n <= SDU_SIZE


def _chain_ok(data: bytes, off: int) -> bool:
    """Every SDU header from ``off`` to the end (the last, partial SDU's too) is
    an N2N one, and at least one SDU is whole.
    """
    whole = 0
    while off + 8 <= len(data):
        word, n = struct.unpack_from(">xxxxHH", data, off)
        if not _n2n_header(word & 0x7FFF, n):
            return False
        off += 8 + n
        whole += off <= len(data)
    return whole > 0


def sync(conn: Connection, data: bytes) -> int | None:
    """Where the SDU walk starts: 0 after a SYN; joined mid-stream, the first
    offset of the first SDU's length (an SDU boundary must lie there) from
    which :func:`_chain_ok` holds; ``None`` if there is none.
    """
    if conn.opened:
        return 0
    return next((o for o in range(min(len(data), 8 + SDU_SIZE)) if _chain_ok(data, o)), None)


def decode_channel(payloads: list[bytes], codec, *, joined: bool) -> dict:
    """The messages of one channel; joined mid-stream, from the first SDU where one decodes."""
    buf = b"".join(payloads)
    off = 0
    if joined:
        starts = itertools.accumulate((len(p) for p in payloads[:-1]), initial=0)
        off = next((s for s in starts if _decodes_at(buf, s, codec)), len(buf))
    out = {"skipped_bytes": off, "messages": [], "failures": []}
    while off < len(buf):
        try:
            end = cbor_item_end(buf, off)
        except DecoderErrorDeserialiseFailure as e:
            if e.message != "end of input":
                out["failures"].append((buf[off : off + 128], f"not well-formed CBOR: {e}"))
            break
        raw = buf[off:end]
        try:
            out["messages"].append((raw, codec.decode(raw)))
        except CodecError as e:
            out["failures"].append((raw, str(e)))
        off = end
    out["trailing_bytes"] = len(buf) - off
    return out


def _decodes_at(buf: bytes, off: int, codec) -> bool:
    try:
        codec.decode(buf[off : cbor_item_end(buf, off)])
    except DecoderErrorDeserialiseFailure, CodecError:
        return False
    return True


def judge(pcap: bytes, port: int, vibe_host: str, haskell_host: str) -> dict:
    """The NET-18 verdict over the mini-protocol 4 traffic between the two hosts."""
    vibe, hs = str(ipaddress.ip_address(vibe_host)), str(ipaddress.ip_address(haskell_host))
    names = {vibe: "vibe-relay", hs: "haskell-node-1"}
    pairs = split_connections(
        pcap, lambda s, d, sp, dp: {s, d} == {vibe, hs} and s != d and port in (sp, dp)
    )
    codec = cardano_codec_tx_submission2()
    channels, failures, refuted = [], [], []
    shapes: Counter[str] = Counter()
    replies = unsynced = gaps = 0
    for (src, *_rest), conn in pairs:
        data, gap = conn.stream()
        gaps += gap
        start = sync(conn, data)
        if start is None:
            unsynced += 1
            continue
        by_mode: dict[bool, list[bytes]] = {}
        for num, initiator, payload in iter_sdus(data, start):
            if num == TX_SUBMISSION:
                by_mode.setdefault(initiator, []).append(payload)
        for initiator, payloads in sorted(by_mode.items()):
            ch = decode_channel(payloads, codec, joined=not conn.opened)
            who = {"from": names[src], "mode": "initiator" if initiator else "responder"}
            for raw, msg in ch["messages"]:
                is_reply = isinstance(msg, MsgReplyTxIds)
                if src == hs and is_reply and msg.txids:
                    replies += 1
                if src == hs and len(raw) in NET18_SHAPES:
                    n = len(msg.txids) if is_reply else 0
                    eras = {t.era_index for t, _size in msg.txids} if is_reply else set()
                    shape = f"{len(raw)}: {type(msg).__name__} {n} txids, eras {sorted(eras)}"
                    shapes[shape] += 1
                    if not (n == NET18_SHAPES[len(raw)] and eras == {CONWAY}):
                        refuted.append(shape)
            failures += [
                {**who, "bytes": len(r), "error": e, "hex": r[:128].hex()}
                for r, e in ch["failures"]
            ]
            channels.append(
                {
                    **who,
                    "opened_in_capture": conn.opened,
                    "gap": gap,
                    "messages": len(ch["messages"]),
                    "kinds": dict(Counter(type(m).__name__ for _r, m in ch["messages"])),
                    "failures": len(ch["failures"]),
                    "skipped_bytes": ch["skipped_bytes"],
                    "trailing_bytes": ch["trailing_bytes"],
                }
            )
    total = sum(c["messages"] for c in channels)
    out = {
        "directions": len(pairs),
        "unsynced": unsynced,
        "with_gap": gaps,
        "messages": total,
        "replies_with_txids_from_haskell": replies,
        "net18_shapes": dict(shapes),
        "failures": failures[:20],
        "channels": channels,
    }
    if failures or refuted:
        verdict = "fail"
        reason = f"{len(failures)} mini-protocol 4 messages do not decode; " + (
            f"NET-18 refuted: {refuted[0]}" if refuted else "the NET-18 shapes hold"
        )
    elif total == 0:
        verdict, reason = (
            "void",
            "no mini-protocol 4 message between vibe-relay and haskell-node-1",
        )
    elif replies == 0:
        verdict, reason = (
            "void",
            "no MsgReplyTxIds with a txid from haskell-node-1: no load reached vibe",
        )
    elif not any(s.startswith("44:") for s in shapes):
        verdict, reason = (
            "void",
            "no 44-byte message from haskell-node-1: the NET-18 shape did not occur",
        )
    else:
        verdict = "pass"
        reason = f"{total} mini-protocol 4 messages decode both ways; NET-18 shapes: " + "; ".join(
            f"{v} x {k}" for k, v in sorted(shapes.items())
        )
    return {"verdict": verdict, "reason": reason, **out}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("pcap", type=Path)
    ap.add_argument("--port", type=int, default=3001)
    ap.add_argument("--vibe-host", required=True)
    ap.add_argument("--haskell-host", required=True)
    ap.add_argument("--summary", type=Path, help="write the verdict here (summary.json)")
    args = ap.parse_args()
    try:
        result = judge(args.pcap.read_bytes(), args.port, args.vibe_host, args.haskell_host)
    except (OSError, ValueError, struct.error) as e:
        result = {"verdict": "void", "reason": f"capture unreadable: {e}"}
    text = json.dumps(result, indent=2)
    print(text)
    if args.summary:
        args.summary.write_text(text + "\n")
    return {"pass": 0, "fail": 1}.get(result["verdict"], 2)


if __name__ == "__main__":
    sys.exit(main())
