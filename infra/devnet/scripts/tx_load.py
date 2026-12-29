"""A steady payment load on the running devnet (M7.0.6c, Plane VNODE-778).

Runs in the ``gov-runner`` service (the devnet-init image: python3 and
cardano-cli 11.2.4, the env volume and both Haskell nodes' sockets read-only),
started by ``battery_steps/tx_load.sh``. Standard library only.

Each target node gets its own chain of simple Conway payments from its own
genesis UTxO key (the i-th node in ``--nodes`` pays from ``utxo-keys/utxo<i>``,
as ``chaindb_capture.py load`` does), so two chains never spend one output.
A payment spends the previous payment's change output, which the node's
mempool already holds (the mempool applies each transaction on top of the ones
before it), so the load needs no confirmation between transactions and never
spends one output twice:

    tx_n: in  = tx_{n-1}#0                    (the first: the key's largest UTxO)
          out = #0 change to the key's address, #1 --amount to the same address
          fee = --fee (a fixed fee above the minimum: build-raw, no node query)

``cardano-cli conway transaction build-raw`` and ``transaction sign`` make the
transaction, and ``n2c_submit.submit_one`` (infra/ledger-oracle/scripts, the
node-to-client LocalTxSubmission client the tx differential uses) submits it
and returns the node's answer: ``MsgAcceptTx`` or ``MsgRejectTx`` (with its
reason bytes), or a transport outcome.

After anything but an accept the chain is picked up again where the node has
it (``Chain.resync``). No payment's #1 is ever spent (it is below what a
payment needs), so ``txid#1`` in ``query utxo`` means the payment is in a
block. Of the payments not in a block, ``query tx-mempool tx-exists``
(LocalTxMonitor) says which are still in the mempool: the chain goes on from
the newest of them; with none left, from the largest UTxO of the key, which
nothing of ours in the mempool spends any more.

A reject is ``rejected`` unless its input was the change of a payment that has
since left the mempool without reaching the ledger: then it is ``orphaned``.
That is a fork, not a verdict on the payment: when the node switches to a fork
without the block that held tx_n, the mempool revalidates only the
transactions it still holds (ouroboros-consensus Mempool/Update.hs,
``implSyncWithLedger`` -> ``revalidateTxsFor`` on ``isTxs``), so tx_n is gone
and the chained payments after it are dropped as their input is missing.

The rate is the total over all chains (round robin), for ``--duration``
seconds (the run stops then even when the payments fall behind the rate). Every
submission prints one ``TXLOAD {...}`` line and the run ends with one
``TXLOAD-SUMMARY {...}`` line: submitted, accepted, rejected, orphaned, errors
(a build, sign or transport failure), starved ticks (no spendable UTxO),
confirmed (accepted payments in a block when the run ends, from one last
``query utxo``: information, not a pass rule) and the counts per node. No key
or key path is printed.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

#: Where gov-runner mounts infra/ledger-oracle/scripts; in the tree, beside us.
for _p in (
    "/opt/ledger-oracle",
    str(Path(__file__).resolve().parents[2] / "ledger-oracle/scripts"),
):
    if Path(_p, "n2c_submit.py").is_file() and _p not in sys.path:
        sys.path.insert(0, _p)

ADA = 1_000_000


class CliError(RuntimeError):
    pass


def emit(kind: str, row: dict) -> None:
    print(f"{kind} " + json.dumps(row, sort_keys=True, separators=(",", ":")), flush=True)


class Cli:
    """``cardano-cli conway`` for one node socket; files under ``tmp``."""

    def __init__(self, sock: str, magic: int, tmp: Path) -> None:
        self.sock, self.magic, self.tmp, self.n = sock, magic, tmp, 0

    def run(self, *argv: str) -> str:
        env = dict(os.environ, CARDANO_NODE_SOCKET_PATH=self.sock)
        r = subprocess.run(
            ["cardano-cli", "conway", *argv], capture_output=True, text=True, env=env, check=False
        )
        if r.returncode != 0:
            raise CliError(f"{' '.join(argv[:2])} ({r.returncode}): {r.stderr.strip()[:300]}")
        return r.stdout

    def path(self, suffix: str) -> Path:
        self.n += 1
        return self.tmp / f"{self.n:06d}.{suffix}"

    def tip(self) -> dict:
        return json.loads(self.run("query", "tip", "--testnet-magic", str(self.magic)))

    def address(self, vkey: Path) -> str:
        return self.run(
            "address", "build", "--payment-verification-key-file", str(vkey),
            "--testnet-magic", str(self.magic),
        ).strip()  # fmt: skip

    def utxo(self, address: str) -> dict[str, int]:
        f = self.path("utxo.json")
        self.run(
            "query", "utxo", "--address", address, "--output-json", "--out-file", str(f),
            "--testnet-magic", str(self.magic),
        )  # fmt: skip
        doc = json.loads(f.read_text())
        f.unlink(missing_ok=True)
        return {k: int(v["value"]["lovelace"]) for k, v in doc.items()}

    def in_mempool(self, txid: str) -> bool:
        """``query tx-mempool tx-exists``: is ``txid`` in the node's mempool now."""
        out = self.run(
            "query", "tx-mempool", "--testnet-magic", str(self.magic), "tx-exists", txid
        )
        return json.loads(out)["exists"] is True

    def payment(
        self, txin: str, address: str, change: int, amount: int, fee: int, skey: Path
    ) -> bytes:
        body, tx = self.path("body"), self.path("tx")
        self.run(
            "transaction", "build-raw", "--tx-in", txin,
            "--tx-out", f"{address}+{change}", "--tx-out", f"{address}+{amount}",
            "--fee", str(fee), "--out-file", str(body),
        )  # fmt: skip
        self.run(
            "transaction", "sign", "--tx-body-file", str(body), "--signing-key-file", str(skey),
            "--testnet-magic", str(self.magic), "--out-file", str(tx),
        )  # fmt: skip
        out = bytes.fromhex(json.loads(tx.read_text())["cborHex"])
        body.unlink(missing_ok=True)
        tx.unlink(missing_ok=True)
        return out


class Chain:
    """One node's payment chain: the output the next payment spends."""

    def __init__(self, node: str, cli: Any, address: str, skey: Path) -> None:
        self.node, self.cli, self.address, self.skey = node, cli, address, skey
        self.head: tuple[str, int] | None = None
        #: The payment whose change ``head`` is, while it may be in the mempool
        #: (None: ``head`` is a UTxO read from the ledger).
        self.parent: str | None = None
        #: Payments that may be in the node's mempool, oldest first:
        #: (txid, its input, its change). Pruned by ``resync``.
        self.pending: list[tuple[str, str, int]] = []
        #: Every accepted payment, for the confirmed count at the end.
        self.accepted: list[str] = []
        self.counts = {
            "submitted": 0,
            "accepted": 0,
            "rejected": 0,
            "orphaned": 0,
            "errors": 0,
            "starved": 0,
        }
        self.resyncs = 0

    def ledger(self) -> dict[str, int] | None:
        try:
            return self.cli.utxo(self.address)
        except CliError:
            return None

    def in_mempool(self, txid: str) -> bool | None:
        try:
            return self.cli.in_mempool(txid)
        except (CliError, ValueError, KeyError):
            return None

    def resync(self) -> None:
        """Pick the chain up where the node has it (module docstring)."""
        self.resyncs += 1
        self.head = self.parent = None
        ledger = self.ledger()
        if ledger is None:
            return
        # In a block: its #1, which no payment spends, is a UTxO.
        self.pending = [p for p in self.pending if f"{p[0]}#1" not in ledger]
        live = [self.in_mempool(txid) for txid, _, _ in self.pending]
        if None in live:
            return  # the mempool did not answer: starve this tick, ask again next
        # The rest left the mempool (into a block since the read above, or
        # dropped): none of them can come back, so none holds its input.
        self.pending = [p for p, here in zip(self.pending, live, strict=True) if here]
        if self.pending:
            txid, _, change = self.pending[-1]
            self.head, self.parent = (f"{txid}#0", change), txid
            return
        # Nothing of ours in the mempool: every UTxO of the key is free. Read
        # after the mempool answered, so a payment that went into a block
        # meanwhile is in this read.
        ledger = self.ledger()
        if ledger:
            self.head = max(ledger.items(), key=lambda kv: kv[1])

    def classify_reject(self, parent: str | None) -> str:
        """``orphaned`` or ``rejected``, for a reject of a payment spending ``parent``'s change.

        ``orphaned`` when the parent left the mempool without reaching the
        ledger (a fork), else ``rejected``.
        """
        if parent is None:
            return "rejected"  # a ledger UTxO nothing of ours in the mempool spent
        if self.in_mempool(parent) is not False:
            return "rejected"  # the parent is still there (or no answer)
        ledger = self.ledger()
        if ledger is None or f"{parent}#0" in ledger:
            return "rejected"  # the parent is in a block, its change unspent
        return "orphaned"

    def confirmed(self) -> int | None:
        """How many accepted payments are in a block now (their #1 is a UTxO)."""
        ledger = self.ledger()
        if ledger is None:
            return None
        return sum(f"{txid}#1" in ledger for txid in self.accepted)


def step(
    chain: Chain,
    amount: int,
    fee: int,
    submit: Callable[[bytes], dict],
    txid_of: Callable[[bytes], str],
) -> dict:
    """Build, sign and submit the chain's next payment; the record printed for it."""
    if chain.head is None:
        chain.resync()
    if chain.head is None or chain.head[1] < amount + fee + ADA:
        chain.counts["starved"] += 1
        chain.head = chain.parent = None  # read the node again next tick
        return {"node": chain.node, "outcome": "starved"}
    (txin, value), parent = chain.head, chain.parent
    change = value - amount - fee
    row: dict = {"node": chain.node, "spends": txin}
    try:
        tx = chain.cli.payment(txin, chain.address, change, amount, fee, chain.skey)
    except CliError as exc:
        chain.counts["errors"] += 1
        chain.head = chain.parent = None
        error = str(exc).replace(str(chain.skey), "<skey>")
        return {**row, "outcome": "build_failed", "error": error}
    txid = txid_of(tx)
    chain.counts["submitted"] += 1
    try:
        res = submit(tx)
    except Exception as exc:  # noqa: BLE001 - any transport failure is a counted error
        res = {"outcome": "transport_error", "closed_by": f"{type(exc).__name__}: {exc}"}
    outcome = res.get("outcome")
    row.update(txid=txid, outcome=outcome, elapsed_ms=res.get("elapsed_ms"))
    if outcome == "MsgAcceptTx":
        chain.counts["accepted"] += 1
        chain.accepted.append(txid)
        chain.pending.append((txid, txin, change))
        chain.head, chain.parent = (f"{txid}#0", change), txid
        return row
    if outcome == "MsgRejectTx":
        # Not in the mempool: its input is not held by it.
        row["counted_as"] = chain.classify_reject(parent)
        chain.counts[row["counted_as"]] += 1
    else:
        # It may have reached the mempool all the same: resync asks.
        chain.counts["errors"] += 1
        chain.pending.append((txid, txin, change))
    row["reason_hex"] = (res.get("reason_hex") or "")[:400] or None
    row["closed_by"] = res.get("closed_by")
    chain.head = chain.parent = None  # pick the chain up from the node before the next payment
    return row


def summarize(
    chains: list[Chain], args: argparse.Namespace, elapsed: float, confirmed: list[int | None]
) -> dict:
    total = {k: sum(c.counts[k] for c in chains) for k in chains[0].counts}
    return {
        **total,
        "confirmed": None if None in confirmed else sum(confirmed),  # type: ignore[arg-type]
        "per_node": {
            c.node: {**c.counts, "resyncs": c.resyncs, "confirmed": n}
            for c, n in zip(chains, confirmed, strict=True)
        },
        "rate": args.rate,
        "duration_s": args.duration,
        "elapsed_s": round(elapsed, 1),
        "amount": args.amount,
        "fee": args.fee,
    }


def run(
    chains: list[Chain],
    args: argparse.Namespace,
    submit: Callable[[Chain, bytes], dict],
    txid_of: Callable[[bytes], str],
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    """``rate`` payments a second, round robin over ``chains``, for ``duration`` seconds.

    It stops at ``duration`` even when the payments fall behind the rate (each
    is two cardano-cli runs and a handshake), so the step's timeout is never
    the end of it.
    """
    t0 = clock()
    end = t0 + args.duration
    k = 0
    while True:
        due = t0 + k / args.rate
        if due >= end or clock() >= end:
            break
        wait = due - clock()
        if wait > 0:
            sleep(wait)
        chain = chains[k % len(chains)]
        row = step(chain, args.amount, args.fee, lambda tx, c=chain: submit(c, tx), txid_of)
        row["n"] = k
        emit("TXLOAD", row)
        k += 1
    elapsed = clock() - t0
    summary = summarize(chains, args, elapsed, [c.confirmed() for c in chains])
    emit("TXLOAD-SUMMARY", summary)
    return summary


def wait_for(cli: Cli, timeout: float) -> None:
    """Until the node answers ``query tip`` (its socket may not be open yet)."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            cli.tip()
            return
        except CliError:
            if time.monotonic() > deadline:
                raise
            time.sleep(1)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--env", type=Path, default=Path("/env"))
    ap.add_argument("--sockets", type=Path, default=Path("/sockets"))
    ap.add_argument("--nodes", default="haskell-node-1", help="comma-separated compose services")
    ap.add_argument(
        "--rate", type=float, default=1.0, help="payments a second, all nodes together"
    )
    ap.add_argument("--duration", type=float, default=300.0, help="seconds")
    ap.add_argument("--amount", type=int, default=2 * ADA)
    ap.add_argument("--fee", type=int, default=500_000, help="lovelace, above the minimum fee")
    ap.add_argument("--wait", type=float, default=120.0, help="seconds to wait for each socket")
    args = ap.parse_args(argv)
    nodes = [n for n in args.nodes.split(",") if n]
    if not nodes or args.rate <= 0 or args.duration <= 0:
        ap.error("--nodes, --rate and --duration must be non-empty and positive")

    import n2c_submit  # infra/ledger-oracle/scripts (mounted at /opt/ledger-oracle)

    magic = int(json.loads((args.env / "devnet.json").read_text())["testnet_magic"])
    tmp = Path(tempfile.mkdtemp(prefix="txload-"))
    chains = []
    for i, node in enumerate(nodes, 1):
        keys = args.env / "utxo-keys" / f"utxo{i}"
        cli = Cli(str(args.sockets / node / "node.socket"), magic, tmp)
        wait_for(cli, args.wait)
        chains.append(Chain(node, cli, cli.address(keys / "utxo.vkey"), keys / "utxo.skey"))
    run(
        chains,
        args,
        lambda c, tx: n2c_submit.submit_one(c.cli.sock, magic, tx),
        n2c_submit.txid_of,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
