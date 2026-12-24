#!/usr/bin/env python3
"""Record raw LocalTxMonitor and LocalStateQuery sessions with a live cardano-node 11.2.4.

Module m7.8.2a (VNODE-655): the frozen replies are the Haskell bytes that
``tests/conformance/test_n2c_session_vectors.py`` decodes with vibe's N2C
codecs and re-encodes byte for byte.

Runs inside the devnet-init image (the pinned 11.2.4 release binaries plus
Debian's python3; standard library only), through
``n2c_session_capture_devnet.sh`` under the devnet lock. It reuses the m7.0.10b
pieces next to it: ``apply_tx_corpus.chain`` (a fresh ``conway`` environment
and a forged chain), ``apply_tx_corpus.observer`` (a peerless, non-forging
node on its ImmutableDB) and the raw mux client of ``n2c_submit.py``
(``Bearer``, the ``NodeToClientV_23`` handshake).

Sessions, one N2C connection each, every message sent as raw bytes:

* LocalTxMonitor (mini-protocol 9): ``MsgAcquire [1]``, ``MsgGetSizes [9]``,
  ``MsgGetMeasures [11]``, ``MsgNextTx [5]``, ``MsgHasTx [7, txid]`` (an
  absent Conway tx id), ``MsgRelease [3]``, ``MsgDone [0]``.
* LocalStateQuery (mini-protocol 7): ``MsgAcquire VolatileTip [8]``,
  ``MsgQuery GetSystemStart [3, [1]]``, ``MsgQuery GetChainPoint [3, [3]]``,
  ``MsgReAcquire VolatileTip [9]``, ``MsgReAcquire ImmutableTip [11]``,
  ``MsgRelease [5]``, ``MsgAcquire ImmutableTip [10]``, ``MsgRelease``,
  ``MsgAcquire (SpecificPoint bogus) [0, [slot, hash]]`` (a point not on the
  chain), ``MsgAcquire (SpecificPoint origin) [0, []]``, then ``MsgRelease``
  if that was acquired, and ``MsgDone [7]``.

Wire formats (paths under vendor/, the 11.2.4 pins):

* mini-protocol numbers: LocalStateQuery 7, LocalTxMonitor 9
  (cardano-diffusion/lib/Cardano/Network/NodeToClient.hs:130-133);
* LocalTxMonitor messages: ouroboros-network/protocols/lib/Ouroboros/Network/
  Protocol/LocalTxMonitor/Codec.hs:59-113;
* LocalStateQuery messages: .../LocalStateQuery/Codec.hs:75-141; queries
  ``GetSystemStart = [1]`` and ``GetChainPoint = [3]``
  (ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Ledger/Query.hs:428-441);
* a GenTxId at CardanoNodeToClientVersion19 is ``[era index, txid bytes]``
  (golden QueryVersion3/CardanoNodeToClientVersion19/GenTxId_Conway starts
  ``82 06 58 20``).

Each row of ``--out/n2c_sessions.jsonl``: ``session``, ``step``,
``protocol``, ``state`` (the protocol state the message is sent in),
``sent_hex``, and for a server reply ``reply_state`` and ``received_hex``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import apply_tx_corpus as corpus  # noqa: E402
import n2c_submit as raw  # noqa: E402

LOCAL_STATE_QUERY = 7
LOCAL_TX_MONITOR = 9
CONWAY_ERA_INDEX = 6

#: An absent Conway transaction id: ``[6, h'00..00']``.
ABSENT_TXID = b"\x82\x06\x58\x20" + bytes(32)
#: A block point that is not on any chain: ``[slot, h'ff..ff']``.
BOGUS_POINT = b"\x82\x1a\x00\x01\x00\x00\x58\x20" + b"\xff" * 32


def _session(sock_path: str, magic: int, protocol: int, name: str, plan) -> list[dict]:
    """Run ``plan`` on one fresh connection; ``plan(send)`` drives it."""
    rows: list[dict] = []
    b = raw.Bearer(sock_path)
    try:
        b.send(raw.HANDSHAKE, raw.msg_propose_versions(magic))
        hs = b.recv(raw.HANDSHAKE)
        if not hs.startswith(b"\x83\x01" + raw._head(0, raw.N2C_V23)):
            raise RuntimeError(f"handshake refused: {hs.hex()}")

        def send(state: str, msg: bytes, reply_state: str | None) -> bytes | None:
            row = {
                "session": name,
                "step": len(rows),
                "protocol": protocol,
                "state": state,
                "sent_hex": msg.hex(),
            }
            b.send(protocol, msg)
            answer = None
            if reply_state is not None:
                answer = b.recv(protocol)
                row["reply_state"] = reply_state
                row["received_hex"] = answer.hex()
            rows.append(row)
            print(json.dumps(row))
            return answer

        plan(send)
    finally:
        b.close()
    return rows


def _ltm(send) -> None:
    send("StIdle", b"\x81\x01", "StAcquiring")
    send("StAcquired", b"\x81\x09", "StBusy GetSizes")
    send("StAcquired", b"\x81\x0b", "StBusy GetMeasures")
    send("StAcquired", b"\x81\x05", "StBusy NextTx")
    send("StAcquired", b"\x82\x07" + ABSENT_TXID, "StBusy HasTx")
    send("StAcquired", b"\x81\x03", None)
    send("StIdle", b"\x81\x00", None)


def _lsq(send) -> None:
    send("StIdle", b"\x81\x08", "StAcquiring")
    send("StAcquired", b"\x82\x03\x81\x01", "StQuerying GetSystemStart")
    send("StAcquired", b"\x82\x03\x81\x03", "StQuerying GetChainPoint")
    send("StAcquired", b"\x81\x09", "StAcquiring")
    send("StAcquired", b"\x81\x0b", "StAcquiring")
    send("StAcquired", b"\x81\x05", None)
    send("StIdle", b"\x81\x0a", "StAcquiring")
    send("StAcquired", b"\x81\x05", None)
    # A failure goes back to StIdle (LocalStateQuery/Type.hs:156-158).
    answer = send("StIdle", b"\x82\x00" + BOGUS_POINT, "StAcquiring")
    if answer != b"\x81\x01" and not (answer or b"").startswith(b"\x82\x02"):
        raise RuntimeError(f"unexpected answer to a bogus point: {answer!r}")
    if answer == b"\x81\x01":
        send("StAcquired", b"\x81\x05", None)
    answer = send("StIdle", b"\x82\x00\x80", "StAcquiring")
    if answer == b"\x81\x01":
        send("StAcquired", b"\x81\x05", None)
    send("StIdle", b"\x81\x07", None)


def capture(out: Path) -> None:
    with corpus.observer(out) as (node, cli_env, tip, _log):
        sock = cli_env[-1]
        time.sleep(2)
        rows = _session(sock, corpus.MAGIC, LOCAL_TX_MONITOR, "local-tx-monitor", _ltm)
        rows += _session(sock, corpus.MAGIC, LOCAL_STATE_QUERY, "local-state-query", _lsq)
        if node.poll() is not None:
            raise RuntimeError("the node exited")
    (out / "n2c_sessions.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (out / "n2c_sessions.meta.json").write_text(
        json.dumps(
            {
                "target": "cardano-node 11.2.4",
                "handshake": "NodeToClientV_23",
                "network_magic": corpus.MAGIC,
                "tip": tip,
                "script": "infra/ledger-oracle/scripts/n2c_session_capture.py",
            },
            indent=2,
        )
        + "\n"
    )


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    corpus.chain(args.out)
    capture(args.out)
    os.system(f"chmod -R a+rX {args.out}")  # noqa: S605 - readable for the copy back
    return 0


if __name__ == "__main__":
    sys.exit(main())
