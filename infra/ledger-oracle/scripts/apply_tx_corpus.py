#!/usr/bin/env python3
"""Real 11.2.4 ledger snapshots and a transaction corpus, judged by a live node.

Runs inside the devnet-init image (the pinned 11.2.4 release binaries plus
python3; infra/devnet/Dockerfile.init). Standard library only. Three phases,
each writing into ``--out``:

``chain``
    ``cardano-testnet create-env`` (the devnet's ``conway`` profile, via
    /opt/devnet/init_env.py), ``db-synthesizer`` forging a short chain with
    the three pools' credentials, then ``db-analyser --store-ledger`` at the
    ImmutableDB tip ``S``: ``snapshot/<S>_db-analyser`` is a real v1
    in-memory snapshot written by the 11.2.4 LedgerDB code. ``obs-db/`` is the
    chain's ImmutableDB alone, so a node opened on it has its tip at exactly
    ``S``.

``corpus``
    Builds ``txs.jsonl`` with ``cardano-cli conway transaction build-raw`` and
    ``sign``: three fan-out transactions from the genesis UTxO, then a seeded
    mix of valid spends (some chained on outputs that exist only in the
    mempool) and invalid ones (fee too small, value not conserved, bad or
    missing witnesses, expired or future validity intervals, unknown and
    double-spent inputs, outputs below the minimum, wrong network, oversized
    transactions, an already-submitted transaction, and signatures one byte
    short).

``submit``
    Starts ``cardano-node`` on ``obs-db`` with no peers and no forging keys,
    so its tip stays at ``S`` and its mempool ticks to ``S + 1``
    (Ouroboros.Consensus.Mempool.Impl.Common.tickLedgerState), and sends every
    transaction in order with ``cardano-cli conway transaction submit``
    (LocalTxSubmission, ``AddTxForLocalClient``). ``submit.jsonl`` records
    each exit code and output.

The ledger oracle replays the same thing offline (``load_snapshot``, ``tick``,
``apply_tx`` in order); vibe.tools.oracle.apply_tx_vectors compares the two
and freezes the vectors.
"""

from __future__ import annotations

import argparse
import calendar
import contextlib
import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

MAGIC = 42
ADA = 1_000_000
CHAIN_SLOTS = 1500
N_TXS = 500
SEED = 4990


def run(
    *argv: str, check: bool = True, timeout: float | None = None
) -> subprocess.CompletedProcess:
    """Run a command, capturing text output."""
    r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(argv)} failed ({r.returncode}):\n{r.stdout}\n{r.stderr}")
    return r


# ---------------------------------------------------------------------------
# chain
# ---------------------------------------------------------------------------


def immutable_tip(db: Path, config: Path) -> tuple[int, str]:
    """The ImmutableDB tip db-analyser reports (``ImmutableDB tip: Point (At (Block ...))``)."""
    r = run("db-analyser", "--db", str(db), "--config", str(config), "--count-blocks")
    m = re.search(
        r"blockPointSlot = SlotNo (\d+), blockPointHash = ([0-9a-f]+)", r.stdout + r.stderr
    )
    if not m:
        raise RuntimeError(f"no ImmutableDB tip in db-analyser output:\n{r.stdout}\n{r.stderr}")
    return int(m.group(1)), m.group(2)


def chain(out: Path) -> None:
    env = out / "env"
    env.mkdir(parents=True, exist_ok=True)
    run("python3", "/opt/devnet/init_env.py", "--profile", "conway", "--out", str(env))
    config = env / "configuration.yaml"

    creds = []
    for i in (1, 2, 3):
        pool = env / "pools-keys" / f"pool{i}"
        creds.append(
            [json.loads((pool / f).read_text()) for f in ("opcert.cert", "vrf.skey", "kes.skey")]
        )
    creds_file = out / "bulk-creds.json"
    creds_file.write_text(json.dumps(creds))

    db = out / "chain-db"
    shutil.rmtree(db, ignore_errors=True)
    run(
        "db-synthesizer",
        "--config",
        str(config),
        "--db",
        str(db),
        "--bulk-credentials-file",
        str(creds_file),
        "--slots",
        str(CHAIN_SLOTS),
    )
    slot, block_hash = immutable_tip(db, config)

    # The observer's database: the ImmutableDB only, so the node's tip is S.
    obs = out / "obs-db"
    shutil.rmtree(obs, ignore_errors=True)
    shutil.copytree(db, obs)
    for sub in ("volatile", "ledger", "lsm"):
        shutil.rmtree(obs / sub, ignore_errors=True)
    # db-synthesizer writes no DB marker; the node refuses a non-empty
    # database without one (NoDbMarkerAndNotEmpty). The marker is the network
    # magic in decimal (ouroboros-consensus-diffusion
    # Ouroboros/Consensus/Node/DbMarker.hs:161-173).
    (obs / "protocolMagicId").write_text(str(MAGIC))

    # db-analyser --store-ledger on a copy (it writes into <db>/ledger).
    work = out / "analyser-db"
    shutil.rmtree(work, ignore_errors=True)
    shutil.copytree(obs, work)
    r = run("db-analyser", "--db", str(work), "--config", str(config), "--store-ledger", str(slot))
    m = re.search(r"Snapshot stored at SlotNo (\d+)", r.stdout + r.stderr)
    if not m or int(m.group(1)) != slot:
        raise RuntimeError(
            f"db-analyser did not store a snapshot at {slot}:\n{r.stdout}\n{r.stderr}"
        )
    name = f"{slot}_db-analyser"
    snap = out / "snapshot"
    shutil.rmtree(snap, ignore_errors=True)
    snap.mkdir()
    shutil.copytree(work / "ledger" / name, snap / name)
    shutil.rmtree(work)

    meta = {"tip_slot": slot, "tip_hash": block_hash, "snapshot": name, "chain_slots": CHAIN_SLOTS}
    (out / "chain.json").write_text(json.dumps(meta, indent=2) + "\n")
    print(json.dumps(meta))


def roundtrip(out: Path) -> None:
    """``snapshot-converter`` Mem -> exported LSM -> Mem, into ``snapshot-rt/``.

    lsm-tree does its I/O through io_uring (blockio-uring), which Docker's
    default seccomp profile refuses; the container needs
    ``--security-opt seccomp=unconfined`` for this phase only.
    """
    meta = json.loads((out / "chain.json").read_text())
    config = out / "env" / "configuration.yaml"
    name = meta["snapshot"]
    snap = out / "snapshot"
    rt = out / "snapshot-rt"
    shutil.rmtree(rt, ignore_errors=True)
    (rt / "lsm-out").mkdir(parents=True)
    (rt / "mem").mkdir()
    run(
        "snapshot-converter",
        "convert",
        "--config",
        str(config),
        "--snapshot-in",
        str(snap / name),
        "--snapshot-out",
        str(rt / "lsm-out" / name),
        "--lsm-export-to",
        str(rt / "exported"),
    )
    run(
        "snapshot-converter",
        "convert",
        "--config",
        str(config),
        "--snapshot-in",
        str(rt / "lsm-out" / name),
        "--lsm-import-from",
        str(rt / "exported"),
        "--snapshot-out",
        str(rt / "mem" / name),
    )
    shutil.rmtree(rt / "exported")
    shutil.rmtree(rt / "lsm-out")
    print(f"round trip written to {rt / 'mem' / name}")


# ---------------------------------------------------------------------------
# corpus
# ---------------------------------------------------------------------------


class Builder:
    """cardano-cli conway transaction build-raw / sign / txid, in a scratch dir."""

    def __init__(self, out: Path) -> None:
        self.out = out
        self.env = out / "env"
        self.tmp = out / "tmp"
        self.tmp.mkdir(exist_ok=True)
        self.n = 0

    def path(self, suffix: str) -> Path:
        self.n += 1
        return self.tmp / f"{self.n}.{suffix}"

    def addr(self, vkey: Path, *, mainnet: bool = False) -> str:
        net = ["--mainnet"] if mainnet else ["--testnet-magic", str(MAGIC)]
        return run(
            "cardano-cli",
            "conway",
            "address",
            "build",
            "--payment-verification-key-file",
            str(vkey),
            *net,
        ).stdout.strip()

    def keygen(self, name: str) -> tuple[Path, Path]:
        vk, sk = self.tmp / f"{name}.vkey", self.tmp / f"{name}.skey"
        if not vk.exists():
            run(
                "cardano-cli",
                "conway",
                "address",
                "key-gen",
                "--verification-key-file",
                str(vk),
                "--signing-key-file",
                str(sk),
            )
        return vk, sk

    def build(
        self,
        ins: list[str],
        outs: list[tuple[str, int]],
        fee: int,
        *,
        before: int | None = None,
        hereafter: int | None = None,
        metadata: dict | None = None,
    ) -> Path:
        body = self.path("body")
        argv = ["cardano-cli", "conway", "transaction", "build-raw", "--fee", str(fee)]
        for i in ins:
            argv += ["--tx-in", i]
        for a, v in outs:
            argv += ["--tx-out", f"{a}+{v}"]
        if before is not None:
            argv += ["--invalid-before", str(before)]
        if hereafter is not None:
            argv += ["--invalid-hereafter", str(hereafter)]
        if metadata is not None:
            mf = self.path("meta.json")
            mf.write_text(json.dumps(metadata))
            argv += ["--metadata-json-file", str(mf)]
        run(*argv, "--out-file", str(body))
        return body

    def sign(self, body: Path, *skeys: Path) -> dict:
        tx = self.path("tx")
        argv = ["cardano-cli", "conway", "transaction", "sign", "--tx-body-file", str(body)]
        for sk in skeys:
            argv += ["--signing-key-file", str(sk)]
        run(*argv, "--testnet-magic", str(MAGIC), "--out-file", str(tx))
        return json.loads(tx.read_text())

    def txid(self, envelope: dict) -> str:
        f = self.path("tx")
        f.write_text(json.dumps(envelope))
        out = run(
            "cardano-cli", "conway", "transaction", "txid", "--tx-file", str(f), "--output-json"
        )
        return json.loads(out.stdout)["txhash"]


def vkey_hex(vkey: Path) -> str:
    """The 32 key bytes of a text-envelope verification key (cborHex is 5820 || key)."""
    return json.loads(vkey.read_text())["cborHex"][4:]


def mutate_signature(cbor_hex: str, vkey: str, mode: str) -> str:
    """Flip or drop a byte of the signature that follows ``vkey`` in a vkey witness.

    A vkey witness is ``[vkey, signature]``: ``82 5820 <32 bytes> 5840 <64 bytes>``.
    """
    marker = "5820" + vkey + "5840"
    i = cbor_hex.find(marker)
    if i < 0:
        raise ValueError("no vkey witness for that key")
    sig_at = i + len(marker)
    sig = cbor_hex[sig_at : sig_at + 128]
    if mode == "flip":
        last = f"{int(sig[-2:], 16) ^ 0x01:02x}"
        return cbor_hex[: sig_at + 126] + last + cbor_hex[sig_at + 128 :]
    if mode == "short":
        # Pi's 2026-05-18 test: a 63-byte signature (583f || 63 bytes).
        return cbor_hex[: sig_at - 4] + "583f" + sig[:126] + cbor_hex[sig_at + 128 :]
    raise ValueError(mode)


def corpus(out: Path) -> None:
    meta = json.loads((out / "chain.json").read_text())
    tip = meta["tip_slot"]
    b = Builder(out)
    rng = random.Random(SEED)
    rows: list[dict] = []

    def emit(kind: str, envelope: dict, note: str = "") -> None:
        rows.append({"n": len(rows), "kind": kind, "cbor": envelope["cborHex"], "note": note})

    utxo = []
    for i in (1, 2, 3):
        vk = b.env / "utxo-keys" / f"utxo{i}" / "utxo.vkey"
        sk = b.env / "utxo-keys" / f"utxo{i}" / "utxo.skey"
        txin = run(
            "cardano-cli",
            "conway",
            "genesis",
            "initial-txin",
            "--verification-key-file",
            str(vk),
            "--testnet-magic",
            str(MAGIC),
        ).stdout.strip()
        utxo.append((vk, sk, txin, b.addr(vk)))

    a_vk, a_sk = b.keygen("alice")
    m_vk, m_sk = b.keygen("mallory")
    alice = b.addr(a_vk)
    bob = b.addr(b.keygen("bob")[0])
    alice_mainnet = b.addr(a_vk, mainnet=True)
    akey = vkey_hex(a_vk)

    # Genesis funds per address, from the Shelley genesis (extraConfig.initialFunds).
    sg = json.loads((b.env / "shelley-genesis.json").read_text())
    funds = (sg.get("extraConfig") or {}).get("initialFunds", {}).get("data") or sg["initialFunds"]

    def lovelace_of(address: str) -> int:
        hexaddr = run("cardano-cli", "conway", "address", "info", "--address", address).stdout
        base16 = json.loads(hexaddr)["base16"]
        return int(funds[base16])

    # 1. Three fan-outs: 120 outputs of 20 ADA each to alice, change back.
    fresh: list[tuple[str, int]] = []  # (txin, lovelace) owned by alice, never spent yet
    for vk, sk, txin, address in utxo:
        total = lovelace_of(address)
        fee = 2 * ADA
        outs = [(alice, 20 * ADA)] * 120
        change = total - fee - 120 * 20 * ADA
        env = b.sign(b.build([txin], [*outs, (address, change)], fee), sk)
        tid = b.txid(env)
        emit("fanout", env, f"genesis {txin}")
        fresh += [(f"{tid}#{j}", 20 * ADA) for j in range(120)]
    rng.shuffle(fresh)

    spent: list[str] = []  # inputs consumed by accepted transactions
    chainable: list[tuple[str, int]] = []  # alice outputs of accepted txs (mempool only)
    accepted_envs: list[dict] = []

    def take() -> tuple[str, int]:
        return fresh.pop()

    def valid_spend(src: tuple[str, int], kind: str) -> None:
        txin, value = src
        fee = 300_000
        env = b.sign(b.build([txin], [(bob, 2 * ADA), (alice, value - 2 * ADA - fee)], fee), a_sk)
        tid = b.txid(env)
        emit(kind, env, txin)
        spent.append(txin)
        chainable.append((f"{tid}#1", value - 2 * ADA - fee))
        accepted_envs.append(env)

    kinds = (
        ["valid"] * 175
        + ["valid_chained"] * 40
        + ["fee_too_small"] * 25
        + ["value_not_conserved"] * 25
        + ["bad_signature"] * 30
        + ["missing_witness"] * 25
        + ["wrong_signer"] * 15
        + ["expired"] * 20
        + ["not_yet_valid"] * 20
        + ["unknown_input"] * 30
        + ["double_spend"] * 25
        + ["output_too_small"] * 20
        + ["wrong_network"] * 15
        + ["too_big"] * 10
        + ["resubmit"] * 15
        + ["short_signature"] * 7
    )
    assert len(kinds) == N_TXS - 3, len(kinds)
    rng.shuffle(kinds)
    for kind in kinds:
        if kind == "valid_chained" and not chainable:
            kind = "valid"
        if kind in ("double_spend", "resubmit") and not spent:
            kind = "valid"
        if kind == "valid":
            valid_spend(take(), kind)
        elif kind == "valid_chained":
            valid_spend(chainable.pop(0), kind)
        elif kind == "fee_too_small":
            txin, value = fresh[-1]
            fee = rng.choice([0, 1, 100])
            emit(kind, b.sign(b.build([txin], [(alice, value - fee)], fee), a_sk), txin)
        elif kind == "value_not_conserved":
            txin, value = fresh[-1]
            fee = 300_000
            extra = rng.choice([1, ADA, -ADA])
            emit(kind, b.sign(b.build([txin], [(alice, value - fee + extra)], fee), a_sk), txin)
        elif kind in ("bad_signature", "short_signature"):
            txin, value = fresh[-1]
            fee = 300_000
            env = b.sign(b.build([txin], [(alice, value - fee)], fee), a_sk)
            env = dict(env)
            env["cborHex"] = mutate_signature(
                env["cborHex"], akey, "flip" if kind == "bad_signature" else "short"
            )
            emit(kind, env, txin)
        elif kind == "missing_witness":
            txin, value = fresh[-1]
            fee = 300_000
            emit(kind, b.sign(b.build([txin], [(alice, value - fee)], fee)), txin)
        elif kind == "wrong_signer":
            txin, value = fresh[-1]
            fee = 300_000
            emit(kind, b.sign(b.build([txin], [(alice, value - fee)], fee), m_sk), txin)
        elif kind == "expired":
            txin, value = fresh[-1]
            fee = 300_000
            hereafter = rng.choice([tip - 100, tip, tip + 1])
            env = b.sign(b.build([txin], [(alice, value - fee)], fee, hereafter=hereafter), a_sk)
            emit(kind, env, f"{txin} invalid-hereafter {hereafter}")
        elif kind == "not_yet_valid":
            txin, value = fresh[-1]
            fee = 300_000
            before = rng.choice([tip + 2, tip + 100])
            env = b.sign(b.build([txin], [(alice, value - fee)], fee, before=before), a_sk)
            emit(kind, env, f"{txin} invalid-before {before}")
        elif kind == "unknown_input":
            txin = f"{rng.getrandbits(256):064x}#{rng.randrange(3)}"
            fee = 300_000
            emit(kind, b.sign(b.build([txin], [(alice, 20 * ADA - fee)], fee), a_sk), txin)
        elif kind == "double_spend":
            txin = rng.choice(spent)
            fee = 300_000
            emit(kind, b.sign(b.build([txin], [(bob, 20 * ADA - fee)], fee), a_sk), txin)
        elif kind == "output_too_small":
            txin, value = fresh[-1]
            fee = 300_000
            small = rng.choice([1, 1000, 100_000])
            env = b.sign(b.build([txin], [(bob, small), (alice, value - fee - small)], fee), a_sk)
            emit(kind, env, txin)
        elif kind == "wrong_network":
            txin, value = fresh[-1]
            fee = 300_000
            env = b.sign(b.build([txin], [(alice_mainnet, value - fee)], fee), a_sk)
            emit(kind, env, txin)
        elif kind == "too_big":
            txin, value = fresh[-1]
            fee = 2 * ADA
            meta_json = {"674": {"msg": [("x" * 64) for _ in range(rng.choice([300, 400]))]}}
            env = b.sign(b.build([txin], [(alice, value - fee)], fee, metadata=meta_json), a_sk)
            emit(kind, env, txin)
        elif kind == "resubmit":
            env = rng.choice(accepted_envs)
            emit(kind, env, "an accepted transaction, again")
    (out / "txs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    shutil.rmtree(b.tmp)
    print(f"{len(rows)} transactions")


# ---------------------------------------------------------------------------
# submit
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def observer(out: Path, trace_options: dict | None = None):
    """A non-forging, peerless ``cardano-node`` opened on ``obs-db``.

    Its tip stays at the snapshot slot ``S`` and its mempool ticks to ``S + 1``
    (Ouroboros.Consensus.Mempool.Impl.Common.tickLedgerState). Yields
    ``(node, cli_env, tip, log_path)`` once ``query tip`` reports ``S``;
    ``trace_options`` are merged into the configuration's
    ``HermodTracing.TraceOptions`` (namespace -> options).
    """
    meta = json.loads((out / "chain.json").read_text())
    env = out / "env"
    config = env / "configuration.yaml"
    work = out / "observer"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()
    if trace_options:
        cfg = json.loads(config.read_text())
        cfg["Configuration"]["HermodTracing"]["TraceOptions"].update(trace_options)
        for key in (
            "AlonzoGenesisFile",
            "ByronGenesisFile",
            "ConwayGenesisFile",
            "ShelleyGenesisFile",
        ):
            cfg["Configuration"]["Protocol"][key] = str(
                env / cfg["Configuration"]["Protocol"][key]
            )
        config = work / "configuration.yaml"
        config.write_text(json.dumps(cfg, indent=2))
    db = work / "db"
    shutil.copytree(out / "obs-db", db)
    topo = work / "topology.json"
    topo.write_text(json.dumps({"localRoots": [], "publicRoots": [], "useLedgerAfterSlot": -1}))
    sock = work / "node.socket"

    # Blocks must not be ahead of the wall clock when the node opens them.
    sg = json.loads((env / "shelley-genesis.json").read_text())
    start = calendar.timegm(time.strptime(sg["systemStart"], "%Y-%m-%dT%H:%M:%SZ"))
    ready_at = start + (meta["tip_slot"] + 50) * float(sg["slotLength"])
    if time.time() < ready_at:
        time.sleep(ready_at - time.time())

    log_path = work / "node.log"
    log = log_path.open("w")
    node = subprocess.Popen(
        [
            "cardano-node",
            "run",
            "--config",
            str(config),
            "--topology",
            str(topo),
            "--database-path",
            str(db),
            "--socket-path",
            str(sock),
            "--host-addr",
            "127.0.0.1",
            "--port",
            "3901",
        ],
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    try:
        cli_env = ["--testnet-magic", str(MAGIC), "--socket-path", str(sock)]
        deadline = time.time() + 300
        tip = None
        while time.time() < deadline:
            r = run("cardano-cli", "conway", "query", "tip", *cli_env, check=False)
            if r.returncode == 0:
                tip = json.loads(r.stdout)
                if tip.get("slot") == meta["tip_slot"]:
                    break
            time.sleep(1)
        if not tip or tip.get("slot") != meta["tip_slot"]:
            raise RuntimeError(f"observer tip {tip} is not the snapshot slot {meta['tip_slot']}")
        yield node, cli_env, tip, log_path
    finally:
        node.send_signal(signal.SIGINT)
        try:
            node.wait(timeout=60)
        except subprocess.TimeoutExpired:
            node.kill()
        log.close()


def submit(out: Path) -> None:
    """Send every corpus transaction with ``cardano-cli conway transaction submit``."""
    with observer(out) as (_node, cli_env, tip, _log):
        results = []
        tmp = out / "observer" / "tx.json"
        for row in (json.loads(x) for x in (out / "txs.jsonl").read_text().splitlines()):
            tmp.write_text(
                json.dumps({"type": "Tx ConwayEra", "description": "", "cborHex": row["cbor"]})
            )
            r = run(
                "cardano-cli",
                "conway",
                "transaction",
                "submit",
                "--tx-file",
                str(tmp),
                *cli_env,
                check=False,
                timeout=60,
            )
            results.append(
                {"n": row["n"], "rc": r.returncode, "stdout": r.stdout, "stderr": r.stderr}
            )
        after = json.loads(run("cardano-cli", "conway", "query", "tip", *cli_env).stdout)
        (out / "submit.jsonl").write_text("".join(json.dumps(x) + "\n" for x in results))
        (out / "submit-tip.json").write_text(
            json.dumps({"before": tip, "after": after}, indent=2) + "\n"
        )
        print(f"submitted {len(results)}; tip before {tip['slot']}, after {after['slot']}")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("phase", choices=["chain", "corpus", "submit", "roundtrip", "all"])
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    if args.phase in ("chain", "all"):
        chain(args.out)
    if args.phase in ("corpus", "all"):
        corpus(args.out)
    if args.phase in ("submit", "all"):
        submit(args.out)
    if args.phase == "roundtrip":
        roundtrip(args.out)
    os.system(f"chmod -R a+rX {args.out}")  # noqa: S605 - readable for the copy back
    return 0


if __name__ == "__main__":
    sys.exit(main())
