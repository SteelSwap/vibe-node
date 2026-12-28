#!/usr/bin/env python3
"""Chains and forks as two live 11.2.4 nodes see them (M7.0.11c, VNODE-748).

The helper of ``chaindb_capture.sh``. It runs inside the devnet-init image (the
pinned 11.2.4 release binaries plus python3; infra/devnet/Dockerfile.init),
standard library only, with no network: it reaches each node through the
node's own Unix socket on the node's data volume, mounted read-only.

Subcommands:

``snap --label L``
    For each node, a node-to-client LocalChainSync pass from Origin to the
    tip (``MsgFindIntersect [Origin]``, then ``MsgRequestNext`` until
    ``MsgAwaitReply``; ouroboros-network
    ``Ouroboros/Network/Protocol/ChainSync/Type.hs``), applying every
    ``MsgRollBackward``. The node serves its current chain (the ChainDB's
    selected chain; ``Ouroboros/Consensus/MiniProtocol/ChainSync/Server.hs``),
    each block as the bytes its ChainDB holds, wrapped in CBOR tag 24
    (``Serialised``). Every block goes to ``blocks/<hash>.cbor`` (the
    Blake2b-256 of its header, the Shelley header hash), and the chain each
    node selected at that moment to ``snaps/<L>.json``: its block hashes from
    genesis and its tip.

``load --node N --payer P``
    Transaction load against one node until ``--stop`` exists: each round
    spends one unspent output of the genesis UTxO key ``utxoP`` with
    ``cardano-cli conway transaction build`` (three 5 ADA outputs back to the
    same address plus the change), signs and submits it to node N's socket.
    The node's mempool and forging loop put the transactions into blocks
    (``NodeKernel.forkBlockForging``), so the chains' bodies are non-empty.
    Each submission's outcome goes to ``load-<N>.jsonl``.

``store --db DIR``
    Copies the ImmutableDB of a stopped node's database to ``chain/`` and
    stores the ledger there with ``db-analyser --store-ledger``
    (``block_chain.store_ledger``) after the first block, a middle block and
    the last block, in the layout ``vibe.tools.oracle.block_vectors`` adopts
    (``env/``, ``immutable/``, ``snapshot/<slot>_db-analyser``,
    ``chain.json``).

Haskell, the specs and our own measurements only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "ledger-oracle" / "scripts"))

import block_chain  # noqa: E402
import n2c_submit as raw  # noqa: E402

LOCAL_CHAIN_SYNC = 5
ADA = 1_000_000
GENESIS = (
    "configuration.yaml",
    "byron-genesis.json",
    "shelley-genesis.json",
    "alonzo-genesis.json",
    "conway-genesis.json",
)


# ---------------------------------------------------------------------------
# CBOR helpers (structure only)
# ---------------------------------------------------------------------------


def _arg(b: bytes, i: int) -> tuple[int, int]:
    """A definite head's argument and the offset after it."""
    ai = b[i] & 31
    if ai < 24:
        return ai, i + 1
    size = 1 << (ai - 24)
    return int.from_bytes(b[i + 1 : i + 1 + size], "big"), i + 1 + size


def _items(b: bytes, i: int) -> list[tuple[int, int]]:
    """The ``(start, end)`` of each element of the definite or indefinite array at ``i``."""
    out = []
    if b[i] & 31 == 31:
        j = i + 1
        while b[j] != 0xFF:
            e = raw.item_end(b, j)
            out.append((j, e))
            j = e
        return out
    n, j = _arg(b, i)
    for _ in range(n):
        e = raw.item_end(b, j)
        out.append((j, e))
        j = e
    return out


def block_info(block: bytes) -> dict:
    """Hash, slot, number, predecessor and transaction count of ``[era, [header, bodies, ...]]``."""
    era, inner = _items(block, 0)
    header, bodies = _items(block, inner[0])[:2]
    header_body = _items(block, header[0])[0]
    fields = _items(block, header_body[0])
    block_no = _arg(block, fields[0][0])[0]
    slot = _arg(block, fields[1][0])[0]
    prev_at = fields[2][0]
    prev = None if block[prev_at] == 0xF6 else block[prev_at + 2 : fields[2][1]].hex()
    return {
        "hash": hashlib.blake2b(block[header[0] : header[1]], digest_size=32).hexdigest(),
        "era": _arg(block, era[0])[0],
        "slot": slot,
        "block_no": block_no,
        "prev": prev,
        "txs": len(_items(block, bodies[0])),
    }


def _point_hash(b: bytes, i: int) -> str | None:
    """The hash of a chain-sync point at ``i``: ``[]`` (Origin) or ``[slot, hash]``."""
    items = _items(b, i)
    if not items:
        return None
    s, e = items[1]
    _n, j = _arg(b, s)
    return b[j:e].hex()


# ---------------------------------------------------------------------------
# snap
# ---------------------------------------------------------------------------


def read_chain(sock: str, magic: int, blocks_dir: Path) -> list[dict]:
    """The node's selected chain from genesis, every block saved under ``blocks_dir``."""
    chain: list[dict] = []
    bearer = raw.Bearer(sock)
    try:
        bearer.send(raw.HANDSHAKE, raw.msg_propose_versions(magic))
        bearer.recv(raw.HANDSHAKE)
        bearer.send(LOCAL_CHAIN_SYNC, b"\x82\x04\x9f\x80\xff")  # MsgFindIntersect [Origin]
        bearer.recv(LOCAL_CHAIN_SYNC)
        while True:
            bearer.send(LOCAL_CHAIN_SYNC, b"\x81\x00")  # MsgRequestNext
            msg = bearer.recv(LOCAL_CHAIN_SYNC)
            if msg == b"\x81\x01":  # MsgAwaitReply: at the tip
                return chain
            if msg.startswith(b"\x83\x02"):  # MsgRollForward [2, tag24 block, tip]
                payload = msg[2 : raw.item_end(msg, 2)]
                if payload[:2] != b"\xd8\x18":
                    raise RuntimeError(f"a block not in tag 24: {payload[:8].hex()}")
                size, i = _arg(payload, 2)
                block = payload[i : i + size]
                info = block_info(block)
                prev = chain[-1]["hash"] if chain else None
                if info["prev"] != prev:
                    raise RuntimeError(f"block {info['hash']} does not extend {prev}")
                f = blocks_dir / f"{info['hash']}.cbor"
                if not f.exists():
                    f.write_bytes(block)
                elif f.read_bytes() != block:
                    raise RuntimeError(f"block {info['hash']} served with other bytes")
                chain.append(info)
            elif msg.startswith(b"\x83\x03"):  # MsgRollBackward [3, point, tip]
                to = _point_hash(msg, 2)
                while chain and chain[-1]["hash"] != to:
                    chain.pop()
                if to is not None and not chain:
                    raise RuntimeError(f"rollback to an unknown point {to}")
            else:
                raise RuntimeError(f"unexpected chain-sync reply {msg[:32].hex()}")
    finally:
        bearer.close()


def snap(args: argparse.Namespace) -> int:
    out: Path = args.out
    (out / "blocks").mkdir(parents=True, exist_ok=True)
    (out / "snaps").mkdir(parents=True, exist_ok=True)
    record = {"label": args.label, "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    for spec in args.nodes.split(","):
        name, sock = spec.split("=", 1)
        chain = read_chain(sock, args.magic, out / "blocks")
        record[name] = {
            "hashes": [b["hash"] for b in chain],
            "tip": [chain[-1]["slot"], chain[-1]["hash"], chain[-1]["block_no"]]
            if chain
            else None,
            "txs": sum(b["txs"] for b in chain),
        }
    (out / "snaps" / f"{args.label}.json").write_text(json.dumps(record, indent=1) + "\n")
    print(json.dumps({n: v["tip"] for n, v in record.items() if isinstance(v, dict)}))
    return 0


# ---------------------------------------------------------------------------
# load
# ---------------------------------------------------------------------------


def _cli(env: dict[str, str], *argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["cardano-cli", "conway", *argv], env=env, capture_output=True, text=True, check=False
    )


def load(args: argparse.Namespace) -> int:
    keys = Path(args.env) / "utxo-keys" / f"utxo{args.payer}"
    work = Path("/tmp") / f"load-{args.node}"
    work.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, CARDANO_NODE_SOCKET_PATH=args.socket,
               CARDANO_NODE_NETWORK_ID=str(args.magic))  # fmt: skip
    addr_file = keys / "utxo.addr"
    if addr_file.exists():
        addr = addr_file.read_text().strip()
    else:
        r = _cli(env, "address", "build", "--payment-verification-key-file",
                 str(keys / "utxo.vkey"), "--testnet-magic", str(args.magic))  # fmt: skip
        addr = r.stdout.strip()
    used: set[str] = set()
    log = (args.out / f"load-{args.node}.jsonl").open("a")
    n = 0
    while not Path(args.stop).exists():
        q = _cli(env, "query", "utxo", "--address", addr, "--out-file", str(work / "utxo.json"))
        if q.returncode != 0:
            time.sleep(1)
            continue
        utxo = json.loads((work / "utxo.json").read_text())
        free = sorted(
            (int(v["value"]["lovelace"]), k)
            for k, v in utxo.items()
            if k not in used and int(v["value"]["lovelace"]) >= 20 * ADA
        )
        if not free:
            time.sleep(0.5)
            continue
        txin = free[-1][1]
        used.add(txin)
        n += 1
        body, signed = work / f"{n}.body", work / f"{n}.tx"
        outs = [a for _ in range(3) for a in ("--tx-out", f"{addr}+{5 * ADA}")]
        steps = [
            ("transaction", "build", "--tx-in", txin, *outs, "--change-address", addr,
             "--out-file", str(body)),
            ("transaction", "sign", "--tx-body-file", str(body), "--signing-key-file",
             str(keys / "utxo.skey"), "--out-file", str(signed)),
            ("transaction", "submit", "--tx-file", str(signed)),
        ]  # fmt: skip
        entry: dict = {"utc": time.time(), "node": args.node, "txin": txin}
        for step in steps:
            r = _cli(env, *step)
            if r.returncode != 0:
                entry["failed"] = step[1]
                entry["err"] = (r.stderr or r.stdout).strip().splitlines()[:3]
                break
        else:
            t = _cli(env, "transaction", "txid", "--tx-file", str(signed)).stdout.strip()
            entry["txid"] = json.loads(t)["txhash"] if t.startswith("{") else t
        log.write(json.dumps(entry) + "\n")
        log.flush()
        for f in (body, signed):
            f.unlink(missing_ok=True)
        time.sleep(args.pause)
    log.close()
    return 0


# ---------------------------------------------------------------------------
# store
# ---------------------------------------------------------------------------


def store(args: argparse.Namespace) -> int:
    out: Path = args.out / "chain"
    env = Path(args.env)
    shutil.rmtree(out, ignore_errors=True)
    (out / "env").mkdir(parents=True)
    for name in GENESIS:
        shutil.copy2(env / name, out / "env" / name)
    config = out / "env" / "configuration.yaml"
    db = args.out / "work-db"
    shutil.rmtree(db, ignore_errors=True)
    db.mkdir()
    shutil.copytree(Path(args.db) / "immutable", db / "immutable")
    listing = block_chain.run("db-analyser", "--db", str(db), "--config", str(config),
                              "--show-slot-block-no")  # fmt: skip
    blocks = sorted(
        (int(s), int(b)) for b, s in re.findall(r"BlockNo (\d+)\tSlotNo (\d+)", listing)
    )
    if [b for _, b in blocks] != list(range(len(blocks))):
        raise RuntimeError("the ImmutableDB does not hold blocks 0.. in order")
    slots = [s for s, _ in blocks]
    stops = sorted({slots[0], slots[len(slots) // 2], slots[-1]})
    (out / "snapshot").mkdir()
    snapshots = [
        {"slot": s, "snapshot": block_chain.store_ledger(db, config, s, out)} for s in stops
    ]
    shutil.copytree(db / "immutable", out / "immutable")
    shutil.rmtree(db)
    # The ImmutableDB's blocks are the first blocks of the final chain node 1 served.
    final = json.loads((args.out / "snaps" / "final.json").read_text())["n1"]["hashes"]
    listed = []
    for (s, b), h in zip(blocks, final, strict=False):
        info = block_info((args.out / "blocks" / f"{h}.cbor").read_bytes())
        if (info["slot"], info["block_no"]) != (s, b):
            raise RuntimeError(f"ImmutableDB block {b} is not the final chain's ({h})")
        listed.append({"slot": s, "block_no": b, "hash": h, "txs": info["txs"]})
    if len(listed) != len(blocks):
        raise RuntimeError("the ImmutableDB is longer than the final chain")
    meta = {
        "script": "infra/devnet/scripts/chaindb_capture.sh",
        "blocks": listed,
        "snapshots": snapshots,
    }
    (out / "chain.json").write_text(json.dumps(meta, indent=2) + "\n")
    print(json.dumps({"blocks": len(blocks), "snapshots": snapshots}))
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("snap")
    s.add_argument("--label", required=True)
    s.add_argument("--nodes", required=True, help="name=socket,name=socket")
    s.add_argument("--magic", type=int, required=True)
    s.add_argument("--out", type=Path, required=True)
    ld = sub.add_parser("load")
    ld.add_argument("--node", required=True)
    ld.add_argument("--socket", required=True)
    ld.add_argument("--payer", type=int, required=True)
    ld.add_argument("--env", default="/env")
    ld.add_argument("--magic", type=int, required=True)
    ld.add_argument("--stop", required=True)
    ld.add_argument("--pause", type=float, default=0.3)
    ld.add_argument("--out", type=Path, required=True)
    st = sub.add_parser("store")
    st.add_argument("--db", required=True)
    st.add_argument("--env", default="/env")
    st.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    return {"snap": snap, "load": load, "store": store}[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
