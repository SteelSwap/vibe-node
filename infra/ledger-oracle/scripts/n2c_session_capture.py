#!/usr/bin/env python3
"""Record raw LocalTxMonitor, LocalStateQuery and local chain-sync sessions with a live cardano-node 11.2.4.

Module m7.8.2a (VNODE-655): the frozen replies are the Haskell bytes that
``tests/conformance/test_n2c_session_vectors.py`` decodes with vibe's N2C
codecs and re-encodes byte for byte. Module m7.8.14a added the local
chain-sync sessions (mini-protocol 5).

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
* Local chain-sync (mini-protocol 5), after an unrecorded pass that reads the
  whole chain to learn every block's point (``index_chain``). Session
  ``local-chain-sync``: ``MsgFindIntersect []``, ``MsgRequestNext`` (the
  ``FollowerInit`` rollback to Origin), three ``MsgRequestNext``,
  ``MsgFindIntersect [bogus]``, one ``MsgRequestNext`` (the follower did not
  move), ``MsgFindIntersect [tip-5, tip-2160 (or the first block on a shorter
  chain), bogus, Origin]``, ``MsgRequestNext`` (the rollback to tip-5), five
  ``MsgRequestNext`` up to the tip, ``MsgFindIntersect [bogus, middle, Origin]``
  and two ``MsgRequestNext`` (a rollback behind the follower, then the block
  after it), ``MsgDone [7]``. Session ``local-chain-sync-await``:
  ``MsgFindIntersect [tip]``, ``MsgRequestNext`` (the rollback to the tip),
  ``MsgRequestNext`` answered ``MsgAwaitReply``; the peerless node's chain never
  changes, so the connection is closed there.

Wire formats (paths under vendor/, the 11.2.4 pins):

* mini-protocol numbers: local chain-sync 5, LocalStateQuery 7, LocalTxMonitor 9
  (cardano-diffusion/lib/Cardano/Network/NodeToClient.hs:123-133);
* chain-sync messages: ouroboros-network/protocols/lib/Ouroboros/Network/
  Protocol/ChainSync/Codec.hs:106-139; ``MsgFindIntersect`` writes ``[]`` for
  no points and an indefinite list otherwise (``encodeList``, :204-207), as a
  Haskell client does; ``MsgRollForward``'s block is ``tag 24`` of the
  block's bytes (ouroboros-consensus .../HardFork/Combinator/Serialisation/
  SerialiseNodeToClient.hs:351-356);
* LocalTxMonitor messages: ouroboros-network/protocols/lib/Ouroboros/Network/
  Protocol/LocalTxMonitor/Codec.hs:59-113;
* LocalStateQuery messages: .../LocalStateQuery/Codec.hs:75-141; queries
  ``GetSystemStart = [1]`` and ``GetChainPoint = [3]``
  (ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Ledger/Query.hs:428-441);
* a GenTxId at CardanoNodeToClientVersion19 is ``[era index, txid bytes]``
  (golden QueryVersion3/CardanoNodeToClientVersion19/GenTxId_Conway starts
  ``82 06 58 20``).

A block's point is its slot and the blake2b-256 of its header's bytes: the
first item of ``[header, ...]`` inside ``[era, block]``, the slot the second
field of ``[header_body, signature]``'s body (Shelley-based eras; a Byron block
stops the capture).

Each row of ``--out/n2c_sessions.jsonl``: ``session``, ``step``,
``protocol``, ``state`` (the protocol state the message is sent in),
``sent_hex``, and for a server reply ``reply_state`` and ``received_hex``.

``--ltm-mempool`` (module m7.8.11a) records instead one LocalTxMonitor
session with transactions in the node's mempool, into
``--out/n2c_ltm_mempool.jsonl`` and ``n2c_ltm_mempool.meta.json``. Two
transactions are built with ``cardano-cli`` (tx 1 spends the first genesis
UTxO to a fresh key, tx 2 spends tx 1's output, so it is valid only after tx 1)
and the keys are deleted at once. Tx 1 is submitted (LocalTxSubmission,
``MsgAcceptTx`` required), then: ``MsgAcquire``, ``MsgGetSizes``,
``MsgGetMeasures``, ``MsgNextTx`` (tx 1), ``MsgGetMeasures`` (the cursor moved,
ouroboros-consensus MiniProtocol/LocalTxMonitor/Server.hs:75-84),
``MsgNextTx`` (none), ``MsgHasTx`` tx 1 (true), ``MsgHasTx`` absent (false),
``MsgAwaitAcquire`` (Server.hs:85-92), answered once tx 2 is submitted on a
second connection two seconds later (the row has ``submit_before_reply: 1``),
``MsgNextTx`` three times, ``MsgRelease``, ``MsgDone``. The peerless,
non-forging node never moves its tip, so nothing else changes the snapshot.
The meta file records each tx's ``GenTx`` bytes (``gentx_hex``) and txid, the
tip and ``query protocol-parameters``. The offline replay is
``test_ltm_mempool_live_session_replays`` in
packages/vibe-cardano/tests/network/n2c/test_local_tx_monitor_server.py.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import apply_tx_corpus as corpus  # noqa: E402
import n2c_submit as raw  # noqa: E402


def _provenance(out: Path) -> dict[str, object]:
    """The build behind the capture: the node's ``--version`` and the image IDs.

    ``images.json`` is written by n2c_session_capture_devnet.sh (as
    n2c_cli_capture_devnet.sh does); the evidence gate needs ``image_id`` to be a
    pinned build (tests/conformance/test_evidence_gate.py).
    """
    images: dict[str, object] = {}
    try:
        images = json.loads((out / "images.json").read_text())
    except FileNotFoundError:
        pass
    version = subprocess.run(
        ["cardano-node", "--version"], capture_output=True, text=True, check=False
    ).stdout.strip()
    return {"node_version": version, **images}


LOCAL_CHAIN_SYNC = 5
LOCAL_STATE_QUERY = 7
LOCAL_TX_MONITOR = 9
CONWAY_ERA_INDEX = 6

#: An absent Conway transaction id: ``[6, h'00..00']``.
ABSENT_TXID = b"\x82\x06\x58\x20" + bytes(32)
#: A block point that is not on any chain: ``[slot, h'ff..ff']``.
BOGUS_POINT = b"\x82\x1a\x00\x01\x00\x00\x58\x20" + b"\xff" * 32
#: ``encodePoint`` of genesis: ``[]``.
ORIGIN_POINT = b"\x80"
#: Chain-sync ``MsgRequestNext [0]``, ``MsgAwaitReply [1]``, ``MsgDone [7]``.
REQUEST_NEXT = b"\x81\x00"
AWAIT_REPLY = b"\x81\x01"
CS_DONE = b"\x81\x07"


def _session(sock_path: str, magic: int, protocol: int, name: str, plan) -> list[dict]:
    """Run ``plan`` on one fresh connection; ``plan(send)`` drives it."""
    rows: list[dict] = []
    b = raw.Bearer(sock_path)
    try:
        b.send(raw.HANDSHAKE, raw.msg_propose_versions(magic))
        hs = b.recv(raw.HANDSHAKE)
        if not hs.startswith(b"\x83\x01" + raw._head(0, raw.N2C_V23)):
            raise RuntimeError(f"handshake refused: {hs.hex()}")

        def send(state: str, msg: bytes, reply_state: str | None, **extra: object) -> bytes | None:
            row = {
                "session": name,
                "step": len(rows),
                "protocol": protocol,
                "state": state,
                "sent_hex": msg.hex(),
                **extra,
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


# ---------------------------------------------------------------------------
# Local chain-sync
# ---------------------------------------------------------------------------


def point_bytes(slot: int, header_hash: bytes) -> bytes:
    """``encodePoint`` of a block point: ``[slot, hash]``."""
    return b"\x82" + raw._head(0, slot) + raw._head(2, len(header_hash)) + header_hash


def msg_find_intersect(points: list[bytes]) -> bytes:
    """``MsgFindIntersect [4, points]`` as Haskell's ``encodeList`` writes it."""
    if not points:
        return b"\x82\x04\x80"
    return b"\x82\x04\x9f" + b"".join(points) + b"\xff"


def _head_arg(b: bytes, i: int, major: int) -> tuple[int, int]:
    """The definite argument of the head at ``i`` (of ``major`` type) and the offset after it."""
    if b[i] >> 5 != major or b[i] & 31 > 27:
        raise ValueError(f"not a definite major type {major} head at {i}")
    ai = b[i] & 31
    if ai < 24:
        return ai, i + 1
    size = 1 << (ai - 24)
    return int.from_bytes(b[i + 1 : i + 1 + size], "big"), i + 1 + size


def block_point(payload: bytes) -> tuple[int, bytes]:
    """The point of the block in a ``MsgRollForward`` payload ``tag 24 (bytes)``."""
    if not payload.startswith(b"\xd8\x18"):
        raise ValueError("the block is not tag 24")
    size, i = _head_arg(payload, 2, 2)
    block = payload[i : i + size]
    if block[0] != 0x82:
        raise ValueError("the block is not [era, block]")
    era, i = _head_arg(block, 1, 0)
    if era == 0:
        raise ValueError("a Byron block: the capture reads Shelley-based headers only")
    _fields, i = _head_arg(block, i, 4)
    header = block[i : raw.item_end(block, i)]
    if header[0] != 0x82:
        raise ValueError("the header is not [header_body, signature]")
    _fields, j = _head_arg(header, 1, 4)
    _block_no, j = _head_arg(header, j, 0)
    slot, _ = _head_arg(header, j, 0)
    return slot, hashlib.blake2b(header, digest_size=32).digest()


def index_chain(sock_path: str, magic: int) -> list[tuple[int, bytes]]:
    """Every block's point, oldest first: one unrecorded pass from Origin to ``MsgAwaitReply``."""
    points: list[tuple[int, bytes]] = []
    b = raw.Bearer(sock_path)
    try:
        b.send(raw.HANDSHAKE, raw.msg_propose_versions(magic))
        hs = b.recv(raw.HANDSHAKE)
        if not hs.startswith(b"\x83\x01" + raw._head(0, raw.N2C_V23)):
            raise RuntimeError(f"handshake refused: {hs.hex()}")
        b.send(LOCAL_CHAIN_SYNC, msg_find_intersect([ORIGIN_POINT]))
        b.recv(LOCAL_CHAIN_SYNC)
        while True:
            b.send(LOCAL_CHAIN_SYNC, REQUEST_NEXT)
            msg = b.recv(LOCAL_CHAIN_SYNC)
            if msg == AWAIT_REPLY:
                return points
            if msg.startswith(b"\x83\x02"):
                points.append(block_point(msg[2 : raw.item_end(msg, 2)]))
            elif not msg.startswith(b"\x83\x03"):
                raise RuntimeError(f"unexpected chain-sync reply: {msg[:64].hex()}")
    finally:
        b.close()


def _lcs(points: list[tuple[int, bytes]]):
    """The ``local-chain-sync`` plan over the chain's points (oldest first)."""
    n = len(points)
    if n < 10:
        raise RuntimeError(f"the chain has {n} blocks; the plan needs 10")

    def pt(i: int) -> bytes:
        return point_bytes(*points[i])

    def plan(send) -> None:
        send("StIdle", msg_find_intersect([]), "StIntersect")
        send("StIdle", REQUEST_NEXT, "StNext StCanAwait")
        for _ in range(3):
            send("StIdle", REQUEST_NEXT, "StNext StCanAwait")
        send("StIdle", msg_find_intersect([BOGUS_POINT]), "StIntersect")
        send("StIdle", REQUEST_NEXT, "StNext StCanAwait")
        deep = pt(max(0, n - 1 - 2160))
        send(
            "StIdle",
            msg_find_intersect([pt(n - 6), deep, BOGUS_POINT, ORIGIN_POINT]),
            "StIntersect",
        )
        send("StIdle", REQUEST_NEXT, "StNext StCanAwait")
        for _ in range(5):
            send("StIdle", REQUEST_NEXT, "StNext StCanAwait")
        send("StIdle", msg_find_intersect([BOGUS_POINT, pt(n // 2), ORIGIN_POINT]), "StIntersect")
        send("StIdle", REQUEST_NEXT, "StNext StCanAwait")
        send("StIdle", REQUEST_NEXT, "StNext StCanAwait")
        send("StIdle", CS_DONE, None)

    return plan


def _lcs_await(points: list[tuple[int, bytes]]):
    """The ``local-chain-sync-await`` plan: to the tip, then ``MsgAwaitReply``."""

    def plan(send) -> None:
        send("StIdle", msg_find_intersect([point_bytes(*points[-1])]), "StIntersect")
        send("StIdle", REQUEST_NEXT, "StNext StCanAwait")
        send("StIdle", REQUEST_NEXT, "StNext StCanAwait")

    return plan


def capture(out: Path) -> None:
    with corpus.observer(out) as (node, cli_env, tip, _log):
        sock = cli_env[-1]
        time.sleep(2)
        rows = _session(sock, corpus.MAGIC, LOCAL_TX_MONITOR, "local-tx-monitor", _ltm)
        rows += _session(sock, corpus.MAGIC, LOCAL_STATE_QUERY, "local-state-query", _lsq)
        points = index_chain(sock, corpus.MAGIC)
        rows += _session(sock, corpus.MAGIC, LOCAL_CHAIN_SYNC, "local-chain-sync", _lcs(points))
        rows += _session(
            sock, corpus.MAGIC, LOCAL_CHAIN_SYNC, "local-chain-sync-await", _lcs_await(points)
        )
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
                "chain_points": [[slot, h.hex()] for slot, h in points],
                "script": "infra/ledger-oracle/scripts/n2c_session_capture.py",
                **_provenance(out),
            },
            indent=2,
        )
        + "\n"
    )


# ---------------------------------------------------------------------------
# LocalTxMonitor with transactions in the mempool (m7.8.11a)
# ---------------------------------------------------------------------------


def ltm_txs(out: Path) -> list[bytes]:
    """Tx 1 (genesis UTxO -> alice) and tx 2 (tx 1's output -> bob), signed; the keys are deleted."""
    b = corpus.Builder(out)
    vk = b.env / "utxo-keys" / "utxo1" / "utxo.vkey"
    sk = b.env / "utxo-keys" / "utxo1" / "utxo.skey"
    txin = corpus.run(
        "cardano-cli",
        "conway",
        "genesis",
        "initial-txin",
        "--verification-key-file",
        str(vk),
        "--testnet-magic",
        str(corpus.MAGIC),
    ).stdout.strip()
    sg = json.loads((b.env / "shelley-genesis.json").read_text())
    funds = (sg.get("extraConfig") or {}).get("initialFunds", {}).get("data") or sg["initialFunds"]
    info = corpus.run("cardano-cli", "conway", "address", "info", "--address", b.addr(vk)).stdout
    total = int(funds[json.loads(info)["base16"]])
    fee = 300_000
    alice_vk, alice_sk = b.keygen("alice")
    bob_vk, _ = b.keygen("bob")
    tx1 = b.sign(b.build([txin], [(b.addr(alice_vk), total - fee)], fee), sk)
    tx1_id = b.txid(tx1)
    tx2 = b.sign(b.build([f"{tx1_id}#0"], [(b.addr(bob_vk), total - 2 * fee)], fee), alice_sk)
    txs = [bytes.fromhex(tx1["cborHex"]), bytes.fromhex(tx2["cborHex"])]
    if raw.txid_of(txs[0]) != tx1_id:
        raise RuntimeError(f"txid_of disagrees with cardano-cli: {tx1_id}")
    shutil.rmtree(b.tmp)  # the generated keys never leave the container
    return txs


def _ltm_mempool(sock: str, txs: list[bytes]):
    def txid(tx: bytes) -> bytes:
        return b"\x82\x06\x58\x20" + bytes.fromhex(raw.txid_of(tx))

    def plan(send) -> None:
        send("StIdle", b"\x81\x01", "StAcquiring")
        send("StAcquired", b"\x81\x09", "StBusy GetSizes")
        send("StAcquired", b"\x81\x0b", "StBusy GetMeasures")
        send("StAcquired", b"\x81\x05", "StBusy NextTx")
        send("StAcquired", b"\x81\x0b", "StBusy GetMeasures")
        send("StAcquired", b"\x81\x05", "StBusy NextTx")
        send("StAcquired", b"\x82\x07" + txid(txs[0]), "StBusy HasTx")
        send("StAcquired", b"\x82\x07" + ABSENT_TXID, "StBusy HasTx")
        results: list[dict] = []
        timer = threading.Timer(
            2.0, lambda: results.append(raw.submit_one(sock, corpus.MAGIC, txs[1]))
        )
        timer.start()
        send("StAcquired", b"\x81\x01", "StAcquiring", submit_before_reply=1)
        timer.join()
        if not results or results[0].get("outcome") != "MsgAcceptTx":
            raise RuntimeError(f"tx 2 was not accepted: {results}")
        send("StAcquired", b"\x81\x05", "StBusy NextTx")
        send("StAcquired", b"\x81\x05", "StBusy NextTx")
        send("StAcquired", b"\x81\x05", "StBusy NextTx")
        send("StAcquired", b"\x81\x03", None)
        send("StIdle", b"\x81\x00", None)

    return plan


def capture_ltm_mempool(out: Path) -> None:
    txs = ltm_txs(out)
    with corpus.observer(out) as (node, cli_env, tip, _log):
        sock = cli_env[-1]
        time.sleep(2)
        first = raw.submit_one(sock, corpus.MAGIC, txs[0])
        if first.get("outcome") != "MsgAcceptTx":
            raise RuntimeError(f"tx 1 was not accepted: {first}")
        rows = _session(
            sock,
            corpus.MAGIC,
            LOCAL_TX_MONITOR,
            "local-tx-monitor-mempool",
            _ltm_mempool(sock, txs),
        )
        pp = json.loads(
            corpus.run("cardano-cli", "conway", "query", "protocol-parameters", *cli_env).stdout
        )
        if node.poll() is not None:
            raise RuntimeError("the node exited")
    (out / "n2c_ltm_mempool.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (out / "n2c_ltm_mempool.meta.json").write_text(
        json.dumps(
            {
                "target": "cardano-node 11.2.4",
                "handshake": "NodeToClientV_23",
                "network_magic": corpus.MAGIC,
                "tip": tip,
                "protocol_parameters": pp,
                "txs": [
                    {"txid": raw.txid_of(tx), "gentx_hex": raw.gentx_n2c(tx).hex()} for tx in txs
                ],
                "script": "infra/ledger-oracle/scripts/n2c_session_capture.py --ltm-mempool",
                **_provenance(out),
            },
            indent=2,
        )
        + "\n"
    )


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", type=Path, required=True)
    p.add_argument(
        "--ltm-mempool",
        action="store_true",
        help="record only the LocalTxMonitor session with transactions in the mempool (m7.8.11a)",
    )
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    corpus.chain(args.out)
    if args.ltm_mempool:
        capture_ltm_mempool(args.out)
    else:
        capture(args.out)
    os.system(f"chmod -R a+rX {args.out}")  # noqa: S605 - readable for the copy back
    return 0


if __name__ == "__main__":
    sys.exit(main())
