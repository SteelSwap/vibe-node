#!/usr/bin/env python3
"""Send transactions to a live cardano-node 11.2.4 as raw N2C MsgSubmitTx bytes.

The "short-signature case" (the public description of the attack on another node:
a vkey witness signature shortened by one byte, submitted over node-to-client)
cannot be reproduced with ``cardano-cli transaction submit``: the CLI decodes
the transaction file itself and refuses a 63-byte signature before it opens a
connection. This script skips the CLI and speaks the wire protocol itself, so
the node's own decoder sees the bytes.

Runs inside the devnet-init image (the pinned 11.2.4 release binaries plus
Debian's python3 3.13; standard library only, no 3.14-only syntax), through
``n2c_submit_devnet.sh`` under the devnet lock. Phases, all writing into
``--out``:

1. ``apply_tx_corpus.chain``: a fresh ``conway`` environment, a forged chain,
   the ledger snapshot at its ImmutableDB tip ``S`` and ``obs-db`` (the
   ImmutableDB alone).
2. Controls built with ``cardano-cli conway transaction build-raw``/``sign``:
   one transaction ``V`` spending the first genesis UTxO, and two copies of it
   with the signature altered (``mutate_signature``): one byte flipped
   (64 bytes, a ledger failure) and one byte dropped (63 bytes).
3. A peerless, non-forging node on ``obs-db`` (``apply_tx_corpus.observer``),
   then one fresh N2C connection per transaction (a codec failure ends the
   connection): handshake at ``NodeToClientV_23``, ``MsgSubmitTx``, and the
   node's answer, ``MsgAcceptTx``, ``MsgRejectTx`` with its reason bytes, or
   the connection ending. After every step: the node is still running, the
   mempool (``query tx-mempool info`` / ``tx-exists``, LocalTxMonitor) and the
   tip, and the node's trace lines written during the step.

Wire formats (paths under vendor/, the 11.2.4 pins):

* mux SDU: u32 timestamp, u16 direction bit | mini-protocol number, u16
  length, big endian; the initiator sends with the bit clear
  (ouroboros-network network-mux/src/Network/Mux/Codec.hs:39-53). At most
  12288 payload bytes per SDU (``makeSocketBearer``,
  network-mux/src/Network/Mux/Bearer.hs:79-87).
* mini-protocol numbers: handshake 0, LocalTxSubmission 6
  (cardano-diffusion/lib/Cardano/Network/NodeToClient.hs:127).
* handshake ``MsgProposeVersions [0, {32791: [magic, false]}]``: version 23
  with bit 15 set, version data ``[networkMagic, query]``
  (cardano-diffusion/api/lib/Cardano/Network/NodeToClient/Version.hs:84-111,
  137-142; cardano-diffusion/protocols/cddl/specs/handshake-node-to-client.cddl).
* LocalTxSubmission ``MsgSubmitTx [0, tx]``, ``MsgAcceptTx [1]``,
  ``MsgRejectTx [2, reason]``, ``MsgDone [3]``
  (ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/LocalTxSubmission/Codec.hs:101-128).
* ``tx`` is ``encodeNodeToClient`` of the Cardano ``GenTx`` at
  ``CardanoNodeToClientVersion19`` (the version NodeToClientV_23 maps to,
  ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs:303-316,345-347):
  the HFC ``dispatchEncoder`` (HardFork/Combinator/Serialisation/SerialiseNodeToClient.hs:224-245,362-367)
  writes ``encodeNS``, ``[era_index, era_encoding]``
  (HardFork/Combinator/AcrossEras.hs:128-138), and the Shelley-based era
  encoding is ``wrapCBORinCBOR toCBOR tx``, tag 24 around the transaction
  bytes (ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Mempool.hs:280-290,
  Shelley/Node/Serialisation.hs:383-388). Conway is era index 6. The golden
  file ouroboros-consensus-cardano/golden/cardano/QueryVersion3/CardanoNodeToClientVersion19/GenTx_Conway
  starts ``82 06 d8 18 4e ...``, the same shape.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import socket
import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import apply_tx_corpus as corpus  # noqa: E402

HANDSHAKE = 0
LOCAL_TX_SUBMISSION = 6
N2C_V23 = 23 | 0x8000
CONWAY_ERA_INDEX = 6
SDU_MAX = 12288
ANSWER_TIMEOUT = 30.0

# Trace namespaces the observer raises for this run (cardano-node 11.2.4
# cardano-node/src/Cardano/Node/Tracing/Tracers.hs:285,475,616,631 and the
# Net.Server/InboundGovernor/ConnectionManager Local namespaces).
TRACE_OPTIONS = {
    "Net.Mux.Local": {"severity": "Info"},
    "Net.Handshake.Local": {"severity": "Info"},
    "Net.Server.Local": {"severity": "Info"},
    "Net.InboundGovernor.Local": {"severity": "Info"},
    "Net.ConnectionManager.Local": {"severity": "Info"},
    "TxSubmission.Local": {"severity": "Debug", "detail": "DDetailed"},
    "TxSubmission.LocalServer": {"severity": "Debug", "detail": "DDetailed"},
    "Mempool": {"severity": "Debug"},
}


# ---------------------------------------------------------------------------
# minimal CBOR
# ---------------------------------------------------------------------------


def _head(major: int, n: int) -> bytes:
    if n < 24:
        return bytes([major << 5 | n])
    for ai, fmt in ((24, ">B"), (25, ">H"), (26, ">I"), (27, ">Q")):
        if n < 1 << (8 * struct.calcsize(fmt)):
            return bytes([major << 5 | ai]) + struct.pack(fmt, n)
    raise ValueError(n)


def item_end(b: bytes, i: int = 0) -> int:
    """Offset just after the CBOR data item starting at ``i``."""
    ib = b[i]
    major, ai = ib >> 5, ib & 31
    i += 1
    if ai < 24:
        n = ai
    elif ai in (24, 25, 26, 27):
        size = 1 << (ai - 24)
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


def txid_of(tx: bytes) -> str:
    """blake2b-256 of the transaction body's bytes as they appear in ``tx``.

    ``txIdTx`` hashes the memoised body bytes (cardano-ledger-core
    Cardano/Ledger/Core.hs:672-675); the body is the first field of
    ``[body, witnesses, is_valid, auxiliary_data]``.
    """
    if tx[0] != 0x84:
        raise ValueError("not a 4-element transaction")
    end = item_end(tx, 1)
    return hashlib.blake2b(tx[1:end], digest_size=32).hexdigest()


def gentx_n2c(tx: bytes) -> bytes:
    """``encodeNodeToClient`` of a Conway ``GenTx`` at CardanoNodeToClientVersion19."""
    return b"\x82" + _head(0, CONWAY_ERA_INDEX) + b"\xd8\x18" + _head(2, len(tx)) + tx


def msg_submit_tx(tx: bytes) -> bytes:
    """LocalTxSubmission ``MsgSubmitTx``: ``[0, gentx]``."""
    return b"\x82\x00" + gentx_n2c(tx)


def msg_propose_versions(magic: int) -> bytes:
    """Handshake ``MsgProposeVersions [0, {V23: [magic, false]}]``."""
    return b"\x82\x00\xa1" + _head(0, N2C_V23) + b"\x82" + _head(0, magic) + b"\xf4"


# ---------------------------------------------------------------------------
# mux over the node's Unix socket
# ---------------------------------------------------------------------------


class Closed(Exception):
    """The node ended the connection."""


class Bearer:
    """One N2C connection; we are the initiator."""

    def __init__(self, path: str) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(ANSWER_TIMEOUT)
        self.sock.connect(path)
        self.buf: dict[int, bytes] = {}

    def send(self, proto: int, payload: bytes) -> None:
        for at in range(0, len(payload), SDU_MAX):
            chunk = payload[at : at + SDU_MAX]
            ts = int(time.monotonic() * 1e6) & 0xFFFFFFFF
            self.sock.sendall(struct.pack(">IHH", ts, proto, len(chunk)) + chunk)

    def _read(self, n: int) -> bytes:
        data = b""
        while len(data) < n:
            try:
                chunk = self.sock.recv(n - len(data))
            except ConnectionResetError as e:
                raise Closed(f"ECONNRESET ({e})") from e
            if not chunk:
                raise Closed("EOF")
            data += chunk
        return data

    def recv(self, proto: int) -> bytes:
        """The raw bytes of the next complete message on ``proto``."""
        while True:
            pending = self.buf.get(proto, b"")
            if pending:
                try:
                    end = item_end(pending)
                except IndexError:
                    end = None
                if end is not None and end <= len(pending):
                    self.buf[proto] = pending[end:]
                    return pending[:end]
            _ts, mode_proto, length = struct.unpack(">IHH", self._read(8))
            p = mode_proto & 0x7FFF
            if not mode_proto & 0x8000:
                raise RuntimeError(f"SDU without the responder bit on {p}")
            self.buf[p] = self.buf.get(p, b"") + self._read(length)

    def close(self) -> None:
        self.sock.close()


def submit_one(sock_path: str, magic: int, tx: bytes) -> dict:
    """Handshake, ``MsgSubmitTx``, and whatever the node answers."""
    res: dict = {"sent_hex": msg_submit_tx(tx).hex()}
    b = Bearer(sock_path)
    try:
        b.send(HANDSHAKE, msg_propose_versions(magic))
        hs = b.recv(HANDSHAKE)
        res["handshake_hex"] = hs.hex()
        if not hs.startswith(b"\x83\x01" + _head(0, N2C_V23)):
            res["outcome"] = "handshake_refused"
            return res
        t0 = time.monotonic()
        b.send(LOCAL_TX_SUBMISSION, msg_submit_tx(tx))
        try:
            answer = b.recv(LOCAL_TX_SUBMISSION)
        except Closed as e:
            res["outcome"] = "connection_closed"
            res["closed_by"] = str(e)
            res["elapsed_ms"] = round((time.monotonic() - t0) * 1000)
            return res
        except TimeoutError:
            res["outcome"] = "timeout"
            return res
        res["elapsed_ms"] = round((time.monotonic() - t0) * 1000)
        res["answer_hex"] = answer.hex()
        if answer == b"\x81\x01":
            res["outcome"] = "MsgAcceptTx"
        elif answer.startswith(b"\x82\x02"):
            res["outcome"] = "MsgRejectTx"
            res["reason_hex"] = answer[2:].hex()
        else:
            res["outcome"] = "unexpected"
        # A clean end of the protocol: MsgDone, then the node closes.
        b.send(LOCAL_TX_SUBMISSION, b"\x81\x03")
        return res
    finally:
        b.close()


# ---------------------------------------------------------------------------
# the run
# ---------------------------------------------------------------------------


def controls(out: Path) -> list[dict]:
    """``V`` (spends the first genesis UTxO) and its flipped and short copies."""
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
    address = b.addr(vk)
    sg = json.loads((b.env / "shelley-genesis.json").read_text())
    funds = (sg.get("extraConfig") or {}).get("initialFunds", {}).get("data") or sg["initialFunds"]
    info = corpus.run("cardano-cli", "conway", "address", "info", "--address", address).stdout
    total = int(funds[json.loads(info)["base16"]])
    fee = 300_000
    alice = b.addr(b.keygen("alice")[0])
    env = b.sign(b.build([txin], [(alice, total - fee)], fee), sk)
    cli_txid = b.txid(env)
    key = corpus.vkey_hex(vk)
    valid = env["cborHex"]
    rows = [
        {"label": "control_valid", "cbor": valid},
        {"label": "control_flip", "cbor": corpus.mutate_signature(valid, key, "flip")},
        {"label": "control_short", "cbor": corpus.mutate_signature(valid, key, "short")},
    ]
    if txid_of(bytes.fromhex(valid)) != cli_txid:
        raise RuntimeError(f"txid_of disagrees with cardano-cli: {cli_txid}")
    shutil.rmtree(b.tmp)  # the generated keys never leave the container
    for r in rows:
        r["txid"] = cli_txid
        r["note"] = f"spends genesis {txin}"
    return rows


def _json(r) -> object:
    try:
        return json.loads(r.stdout)
    except ValueError:
        return {"raw": r.stdout, "stderr": r.stderr, "rc": r.returncode}


def mempool(cli_env: list[str], txid: str) -> dict:
    """The mempool (LocalTxMonitor, via cardano-cli) and the tip."""
    q = ["cardano-cli", "conway", "query", "tx-mempool", *cli_env]
    i = _json(corpus.run(*q, "info", check=False))
    e = _json(corpus.run(*q, "tx-exists", txid, check=False))
    t = _json(corpus.run("cardano-cli", "conway", "query", "tip", *cli_env, check=False))
    return {
        "mempool_txs": i.get("numberOfTxs"),
        "mempool_bytes": i.get("sizeInBytes"),
        "mempool_slot": i.get("slot"),
        "tx_exists": e.get("exists"),
        "tip_slot": t.get("slot"),
        "tip_hash": t.get("hash"),
        "raw": {"info": i, "tx_exists": e},
    }


def trace_lines(log: Path, offset: int) -> tuple[list[dict], int]:
    """Trace objects the node wrote since ``offset`` (without the ``host`` field)."""
    with log.open("rb") as f:
        f.seek(offset)
        data = f.read()
    lines = []
    for raw in data.decode(errors="replace").splitlines():
        try:
            obj = json.loads(raw)
        except ValueError:
            lines.append({"raw": raw})
            continue
        if isinstance(obj, dict):
            obj.pop("host", None)
            obj.pop("thread", None)
        lines.append(obj)
    return lines, offset + len(data)


def n2c(out: Path, frozen: Path) -> None:
    rows = controls(out)
    short = [json.loads(x) for x in frozen.read_text().splitlines()]
    short = [r for r in short if r["kind"] == "short_signature"]
    if len(short) != 7:
        raise RuntimeError(f"expected 7 short_signature rows, found {len(short)}")
    by = {r["label"]: r for r in rows}
    plan = [by["control_short"]]
    plan += [
        {"label": f"frozen_short_{r['n']}", "cbor": r["cbor"], "n": r["n"], "note": r["note"]}
        for r in short
    ]
    plan += [
        by["control_flip"],
        by["control_valid"],
        dict(by["control_valid"], label="control_valid_again"),
    ]
    plan += [dict(by["control_short"], label="control_short_after_valid")]
    for p in plan:
        p.setdefault("txid", txid_of(bytes.fromhex(p["cbor"])))

    with corpus.observer(out, TRACE_OPTIONS) as (node, cli_env, tip, log):
        sock = cli_env[-1]
        time.sleep(2)
        _, offset = trace_lines(log, 0)
        results = []
        for step, p in enumerate(plan):
            before = mempool(cli_env, p["txid"])
            res = submit_one(sock, corpus.MAGIC, bytes.fromhex(p["cbor"]))
            time.sleep(2)
            traces, offset = trace_lines(log, offset)
            row = {
                "step": step,
                "label": p["label"],
                "n": p.get("n"),
                "txid": p["txid"],
                "cbor": p["cbor"],
                "note": p.get("note", ""),
                "node": res,
                "node_running": node.poll() is None,
                "before": before,
                "after": mempool(cli_env, p["txid"]),
                "traces": traces,
            }
            results.append(row)
            print(
                json.dumps(
                    {k: row[k] for k in ("step", "label", "node_running")}
                    | {"outcome": res.get("outcome"), "after": row["after"]}
                )
            )
            if not row["node_running"]:
                raise RuntimeError("the node exited")
        after = json.loads(corpus.run("cardano-cli", "conway", "query", "tip", *cli_env).stdout)
    (out / "n2c.jsonl").write_text("".join(json.dumps(x) + "\n" for x in results))
    (out / "n2c-tip.json").write_text(json.dumps({"before": tip, "after": after}, indent=2) + "\n")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--frozen", type=Path, required=True, help="apply_tx.jsonl of the corpus run")
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    corpus.chain(args.out)
    n2c(args.out, args.frozen)
    os.system(f"chmod -R a+rX {args.out}")  # noqa: S605 - readable for the copy back
    return 0


if __name__ == "__main__":
    sys.exit(main())
