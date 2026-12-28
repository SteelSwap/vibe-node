#!/usr/bin/env python3
"""A cost-model ParameterChange through Conway governance on the live devnet (m7.5.8 PLU-9).

Runs in the ``gov-runner`` service (the devnet-init image: the pinned 11.2.4 release
binaries plus Debian's python3; standard library only) against haskell-node-1's
socket, through ``cost_model_governance.sh`` under the devnet lock. vibe-node takes
no part: the two Haskell nodes are the oracle for the enactment and for every verdict.

Phases (each prints ``GOVREC <compact JSON>`` lines; nothing else is kept):

``P0``  preflight: both nodes' tips, the protocol parameters (PV 10.0, the genesis
        251-parameter PlutusV3 model, no PlutusV2), the DRep stake distribution.
``S``   one fan-out transaction from the first genesis UTxO key to 80 outputs of 20 ada
        at the same address: the inputs and the collateral of every later transaction.
        The input of a rejected transaction (or of one that failed to build) is unspent
        and goes back to the pool.
``P2``  ``HardForkInitiation`` 11.0 and an ``InfoAction`` (deposit 1 ada each, returned
        to the registered stake key of delegator 1), then, in the same epoch, one vote
        transaction with a yes from every DRep (drep-keys/drep{1,2,3}) and every pool
        (pools-keys/pool{1,2,3}/cold) on both actions. The committee is empty with
        threshold 0, so its vote counts as yes (Conway/Rules/Ratify.hs:121-135,
        Conway/Governance/Internal.hs:458-482). The votes go in the proposal's own
        epoch: the DRep pulser snapshots the proposals, with their votes, at the epoch
        boundary (``setFreshDRepPulsingState``, Conway/Governance.hs:473-500), and
        govActionLifetime is 1 epoch (cardano-testnet Testnet/Defaults.hs:157-200), so
        a vote cast after that boundary would come after the only ratification that
        could count it. Waits until ``query protocol-parameters`` gives PV 11.
``P3``  "before": at PV 11 under the genesis model, one minting transaction per script
        of ``inputs.json`` (``WORK`` and the 14 batch-6 builtins), with the ex units
        vibe computed under the new model (all over budget under the genesis model:
        ``WORK`` because the change lowers an existing addInteger value, batch 6
        because the genesis model pads it with ``maxBound``), built with ``transaction build-raw`` from
        the current protocol parameters (so the script integrity hash is theirs) and
        sent as a raw N2C ``MsgSubmitTx`` (infra/ledger-oracle/scripts/n2c_submit.py):
        ``MsgAcceptTx``, or ``MsgRejectTx`` with the ledger's reason bytes.
``P4``  a ``ParameterChange`` of ``costModels`` (``inputs.json`` ``cost_models``) with
        yes votes from the DReps only: ``cppCostModels`` is TechnicalGroup /
        NoStakePoolGroup (Conway/PParams.hs:676). Run strictly after P2's enactment
        (a ratified HardForkInitiation delays every other ratification for one epoch).
        Waits until the V3 model has 369 parameters.
``P5``  "after": the same transactions again under the new parameters, plus each of
        them once one step and once one memory unit short of vibe's budget (restricting
        mode, so these pin Haskell's cost to vibe's exactly); then which accepted ones
        reached the chain. A transaction that fails to build is a ``build_error``
        record and makes the run's ``end`` record ``ok: false``.

Every transaction is recorded with its CBOR, so the offline tests can resolve every
input and recompute vibe's verdict. Signing keys are the devnet's throwaway keys,
read in place from the env volume; none is ever printed. The runner's temporary
directory is printed as ``<tmp>``, so the freezer can refuse any other host path.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, "/opt/ledger-oracle")

import n2c_submit  # noqa: E402  (infra/ledger-oracle/scripts, mounted read-only)

MAGIC = 42
ADA = 1_000_000
FAN_OUT = 80
FAN_COIN = 20 * ADA
SCRIPT_FEE = 2 * ADA
ASSET = "74"  # asset name "t"
#: cardano-cli 11.7's ``transaction build`` downloads every proposal's anchor and checks
#: its hash ("Hash of the file is not valid" otherwise; measured on the first devnet run,
#: which could not resolve a placeholder host). As cardano-testnet's own governance
#: tests do (Testnet/Process/Cli/DRep.hs, ``serveFilesWhile``) and hardfork_pv11.sh does,
#: the anchors are served from inside the run: :func:`serve_anchors`, on the runner's own
#: loopback, which is where cardano-cli runs.
ANCHOR_PORT = 8000
ANCHOR_URL = f"http://localhost:{ANCHOR_PORT}/m7.5.8-cost-model-governance"
EPOCH_MARGIN = 200  # only start a proposal in the first (epoch length - margin) slots
ENACT_EPOCHS = 5  # give up on an enactment after this many epoch changes

T0 = time.monotonic()
TMP = Path(tempfile.mkdtemp(prefix="gov-"))
BUILD_ERRORS = 0


def rec(kind: str, **fields: object) -> None:
    fields["kind"] = kind
    fields["t"] = round(time.monotonic() - T0, 1)
    line = json.dumps(fields, sort_keys=True, separators=(",", ":"))
    print("GOVREC " + line.replace(str(TMP), "<tmp>"), flush=True)


class CliError(RuntimeError):
    pass


def cli(*argv: str, sock: str | None = None, check: bool = True) -> str:
    env = dict(os.environ)
    if sock:
        env["CARDANO_NODE_SOCKET_PATH"] = sock
    r = subprocess.run(
        ["cardano-cli", "conway", *argv], capture_output=True, text=True, env=env, check=False
    )
    if check and r.returncode != 0:
        raise CliError(
            f"cardano-cli conway {' '.join(argv[:3])} ({r.returncode}): {r.stderr.strip()}"
        )
    return r.stdout


class Node:
    def __init__(self, sock: str) -> None:
        self.sock = sock

    def q(self, *argv: str, check: bool = True) -> str:
        return cli("query", *argv, "--testnet-magic", str(MAGIC), sock=self.sock, check=check)

    def tip(self) -> dict:
        return json.loads(self.q("tip"))

    def pparams_text(self) -> str:
        f = TMP / "pp-query.json"
        self.q("protocol-parameters", "--out-file", str(f))
        return f.read_text()

    def utxo(self, address: str) -> dict:
        f = TMP / "utxo.json"
        self.q("utxo", "--address", address, "--output-json", "--out-file", str(f))
        return json.loads(f.read_text())


N1: Node
N2: Node
ENV: Path
COUNTER = 0


def tmp(suffix: str) -> Path:
    global COUNTER
    COUNTER += 1
    return TMP / f"{COUNTER:03d}.{suffix}"


def write_json(obj: object, suffix: str = "json") -> Path:
    p = tmp(suffix)
    p.write_text(json.dumps(obj))
    return p


def pp_summary(text: str) -> dict:
    pp = json.loads(text)
    pv = pp.get("protocolVersion", {})
    cms = pp.get("costModels", {})
    return {
        "pv": [pv.get("major"), pv.get("minor")],
        "cost_model_lengths": {k: len(v) for k, v in cms.items()},
    }


# --- waiting -----------------------------------------------------------------------


def wait_blocks(n: int, timeout: float = 300) -> dict:
    """haskell-node-1's tip once it has block ``n``.

    The runner starts right after ``docker compose up``: until the node has opened
    its socket, ``query tip`` fails (``Network.Socket.connect``), which is waiting,
    not an error, up to ``timeout``.
    """
    deadline = time.monotonic() + timeout
    while True:
        try:
            t = N1.tip()
        except CliError:
            if time.monotonic() > deadline:
                raise
            time.sleep(1)
            continue
        if t.get("block", 0) >= n:
            return t
        if time.monotonic() > deadline:
            raise RuntimeError(f"no block {n} within {timeout}s (tip {t})")
        time.sleep(1)


def wait_fresh_epoch(epoch_length: int) -> dict:
    """A tip early enough in its epoch for a proposal and its votes to land in it."""
    while True:
        t = N1.tip()
        if t["slotInEpoch"] < epoch_length - EPOCH_MARGIN:
            return t
        time.sleep(1)


def wait_utxo(address: str, txid: str, depth: int, timeout: float = 120) -> dict:
    """Wait until ``txid#0`` is at ``address`` and ``depth`` blocks have followed."""
    deadline = time.monotonic() + timeout
    seen_at = None
    while time.monotonic() < deadline:
        u = N1.utxo(address)
        t = N1.tip()
        if any(k.startswith(txid + "#") for k in u):
            if seen_at is None:
                seen_at = t["block"]
            if t["block"] - seen_at >= depth:
                return t
        else:
            seen_at = None  # rolled back
        time.sleep(1)
    raise RuntimeError(f"{txid} not confirmed within {timeout}s")


# --- transactions ------------------------------------------------------------------


class Wallet:
    """The first genesis UTxO key of the devnet (utxo-keys/utxo1)."""

    def __init__(self) -> None:
        d = ENV / "utxo-keys" / "utxo1"
        self.vkey, self.skey = d / "utxo.vkey", d / "utxo.skey"
        self.address = cli(
            "address",
            "build",
            "--payment-verification-key-file",
            str(self.vkey),
            "--testnet-magic",
            str(MAGIC),
        ).strip()
        self.fan: list[str] = []  # 20-ada inputs, in order
        self.collateral = ""

    def take(self) -> str:
        return self.fan.pop(0)

    def give_back(self, txin: str) -> None:
        """Return an input whose transaction was rejected or never built (still unspent)."""
        self.fan.append(txin)


def sign(body: Path, *skeys: Path) -> bytes:
    out = tmp("tx")
    argv = ["transaction", "sign", "--tx-body-file", str(body)]
    for sk in skeys:
        argv += ["--signing-key-file", str(sk)]
    cli(*argv, "--testnet-magic", str(MAGIC), "--out-file", str(out))
    return bytes.fromhex(json.loads(out.read_text())["cborHex"])


def submit(label: str, tx: bytes, **extra: object) -> dict:
    res = n2c_submit.submit_one(N1.sock, MAGIC, tx)
    row = {
        "label": label,
        "txid": n2c_submit.txid_of(tx),
        "cbor": tx.hex(),
        "outcome": res.get("outcome"),
        "reason_hex": res.get("reason_hex"),
        "closed_by": res.get("closed_by"),
        **extra,
    }
    rec("submit", **row)
    return row


def build_online(w: Wallet, ins: list[str], extra: list[str], witnesses: int) -> Path:
    body = tmp("body")
    argv = ["transaction", "build"]
    for i in ins:
        argv += ["--tx-in", i]
    argv += [*extra, "--change-address", w.address, "--witness-override", str(witnesses)]
    cli(*argv, "--testnet-magic", str(MAGIC), "--out-file", str(body), sock=N1.sock)
    return body


def setup(w: Wallet) -> None:
    utxo = N1.utxo(w.address)
    txin = max(utxo, key=lambda k: utxo[k]["value"]["lovelace"])
    outs: list[str] = []
    for _ in range(FAN_OUT):
        outs += ["--tx-out", f"{w.address}+{FAN_COIN}"]
    body = build_online(w, [txin], outs, 1)
    tx = sign(body, w.skey)
    row = submit("setup_fan_out", tx, spends=txin)
    if row["outcome"] != "MsgAcceptTx":
        raise RuntimeError("the fan-out transaction was rejected")
    wait_utxo(w.address, row["txid"], 3)
    w.fan = [f"{row['txid']}#{i}" for i in range(FAN_OUT)]
    w.collateral = w.take()


def anchor_hash(text: str) -> str:
    return hashlib.blake2b(text.encode(), digest_size=32).hexdigest()


class _Anchor(BaseHTTPRequestHandler):
    """``GET {ANCHOR_URL}/<label>``: the bytes of ``<label>``, whose hash :func:`anchor_hash` is."""

    def do_GET(self) -> None:  # noqa: N802  (the http.server hook's name)
        prefix = ANCHOR_URL.split(str(ANCHOR_PORT), 1)[1] + "/"
        if not self.path.startswith(prefix):
            self.send_error(404)
            return
        body = self.path[len(prefix) :].encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:  # the console holds GOVREC lines only
        pass


def serve_anchors() -> None:
    server = ThreadingHTTPServer(("localhost", ANCHOR_PORT), _Anchor)
    threading.Thread(target=server.serve_forever, daemon=True).start()


def action_common(label: str) -> list[str]:
    pp = json.loads(N1.pparams_text())
    deposit = pp["govActionDeposit"]
    return [
        "--testnet",
        "--governance-action-deposit",
        str(deposit),
        "--deposit-return-stake-verification-key-file",
        str(ENV / "stake-delegators" / "delegator1" / "staking.vkey"),
        "--anchor-url",
        f"{ANCHOR_URL}/{label}",
        "--anchor-data-hash",
        anchor_hash(label),
    ]


def voters(dreps: bool, pools: bool) -> list[tuple[str, Path, Path]]:
    out = []
    if dreps:
        for d in sorted((ENV / "drep-keys").glob("drep*")):
            out.append(("--drep-verification-key-file", d / "drep.vkey", d / "drep.skey"))
    if pools:
        for p in sorted((ENV / "pools-keys").glob("pool*")):
            if (p / "cold.vkey").exists():
                out.append(("--cold-verification-key-file", p / "cold.vkey", p / "cold.skey"))
    return out


def govern(
    w: Wallet,
    phase: str,
    actions: list[tuple[str, list[str]]],
    who: list[tuple[str, Path, Path]],
    enacted,  # noqa: ANN001  (pparams JSON -> bool)
    epoch_length: int,
) -> None:
    """Propose ``actions`` in one transaction, vote yes with ``who`` in the same epoch,
    then wait for ``enacted`` on the protocol parameters, recording each epoch's.
    """
    for attempt in range(3):
        t0 = wait_fresh_epoch(epoch_length)
        files = []
        for name, argv in actions:
            f = tmp("action")
            cli("governance", "action", *argv, "--out-file", str(f))
            files.append(f)
        extra: list[str] = []
        for f in files:
            extra += ["--proposal-file", str(f)]
        ptx = sign(build_online(w, [w.take()], extra, 1), w.skey)
        prow = submit(
            f"{phase}_proposal",
            ptx,
            epoch=t0["epoch"],
            attempt=attempt,
            actions=[n for n, _ in actions],
        )
        if prow["outcome"] != "MsgAcceptTx":
            raise RuntimeError(f"{phase}: the proposal was rejected")
        wait_utxo(w.address, prow["txid"], 3)
        vote_files = []
        for ix in range(len(actions)):
            for flag, vk, _sk in who:
                f = tmp("vote")
                cli(
                    "governance",
                    "vote",
                    "create",
                    "--yes",
                    "--governance-action-tx-id",
                    prow["txid"],
                    "--governance-action-index",
                    str(ix),
                    flag,
                    str(vk),
                    "--out-file",
                    str(f),
                )
                vote_files.append(f)
        extra = []
        for f in vote_files:
            extra += ["--vote-file", str(f)]
        vbody = build_online(w, [w.take()], extra, 1 + len(who))
        vtx = sign(vbody, w.skey, *[sk for _, _, sk in who])
        vrow = submit(
            f"{phase}_votes",
            vtx,
            voters=[str(vk.parent.name) for _, vk, _ in who],
            action_tx=prow["txid"],
        )
        if vrow["outcome"] != "MsgAcceptTx":
            raise RuntimeError(f"{phase}: the votes were rejected")
        t1 = wait_utxo(w.address, vrow["txid"], 3)
        rec(
            "vote_window",
            phase=phase,
            proposal_epoch=t0["epoch"],
            votes_confirmed_epoch=t1["epoch"],
            slot_in_epoch=t1["slotInEpoch"],
        )
        if t1["epoch"] == t0["epoch"]:
            break
    else:
        raise RuntimeError(f"{phase}: votes never landed in the proposal's epoch")

    gs = N1.q("gov-state", check=False)
    try:
        props = [
            p
            for p in json.loads(gs).get("proposals", [])
            if p.get("actionId", {}).get("txId") == prow["txid"]
        ]
    except ValueError:
        props = [{"raw": gs[:2000]}]
    rec("gov_state_proposals", phase=phase, proposals=props)

    last_epoch = t1["epoch"]
    changes = 0
    while True:
        t = N1.tip()
        if t["epoch"] != last_epoch:
            last_epoch = t["epoch"]
            changes += 1
            text = N1.pparams_text()
            rec(
                "epoch_pparams",
                phase=phase,
                epoch=t["epoch"],
                slot=t["slot"],
                summary=pp_summary(text),
                pparams=json.loads(text),
            )
            if enacted(json.loads(text)):
                rec("enacted", phase=phase, epoch=t["epoch"])
                return
            if changes >= ENACT_EPOCHS:
                raise RuntimeError(f"{phase}: not enacted after {changes} epochs")
        time.sleep(2)


# --- the script transactions ----------------------------------------------------------


def script_tx(
    w: Wallet, s: dict, pp_file: Path, txin: str, steps_delta: int = 0, memory_delta: int = 0
) -> bytes:
    sfile = write_json(s["envelope"], "plutus")
    pid, ex = s["policy_id"], s["ex_units"]
    asset = f"1 {pid}.{ASSET}"
    body = tmp("body")
    cli(
        "transaction",
        "build-raw",
        "--tx-in",
        txin,
        "--tx-in-collateral",
        w.collateral,
        "--tx-out",
        f"{w.address}+{FAN_COIN - SCRIPT_FEE}+{asset}",
        "--mint",
        asset,
        "--mint-script-file",
        str(sfile),
        "--mint-redeemer-value",
        "0",
        "--mint-execution-units",
        f"({ex['steps'] + steps_delta},{ex['memory'] + memory_delta})",
        "--fee",
        str(SCRIPT_FEE),
        "--protocol-params-file",
        str(pp_file),
        "--out-file",
        str(body),
    )
    return sign(body, w.skey)


def battery(w: Wallet, phase: str, inputs: dict, short: bool) -> list[dict]:
    text = N1.pparams_text()
    pp_file = tmp("pp.json")
    pp_file.write_text(text)
    t = N1.tip()
    rec(
        "battery_pparams",
        phase=phase,
        epoch=t["epoch"],
        slot=t["slot"],
        summary=pp_summary(text),
        pparams=json.loads(text),
    )
    global BUILD_ERRORS
    rows = []
    plan = [(n, 0, 0, "") for n in sorted(inputs["scripts"])]
    if short:
        plan += [(n, -1, 0, "_short_steps") for n in inputs["one_unit_short"]]
        plan += [(n, 0, -1, "_short_memory") for n in inputs["one_unit_short"]]
    for name, d_steps, d_mem, suffix in plan:
        label = f"{phase}_{name}{suffix}"
        txin = w.take()
        try:
            tx = script_tx(w, inputs["scripts"][name], pp_file, txin, d_steps, d_mem)
        except CliError as e:
            BUILD_ERRORS += 1
            w.give_back(txin)
            rec("build_error", label=label, error=str(e)[:4000])
            continue
        row = submit(
            label,
            tx,
            phase=phase,
            script=name,
            steps_delta=d_steps,
            memory_delta=d_mem,
            epoch=t["epoch"],
            spends=txin,
        )
        if row["outcome"] == "MsgRejectTx":
            w.give_back(txin)
        rows.append(row)
    return rows


def included(w: Wallet, rows: list[dict]) -> None:
    time.sleep(10)
    u = N1.utxo(w.address)
    for r in rows:
        if r["outcome"] == "MsgAcceptTx":
            rec(
                "included",
                label=r["label"],
                txid=r["txid"],
                on_chain=any(k.startswith(r["txid"] + "#") for k in u),
            )


# --- main ---------------------------------------------------------------------------------


def main() -> int:
    global N1, N2, ENV
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--env", type=Path, default=Path("/env"))
    ap.add_argument("--socket1", default="/sockets/haskell-node-1/node.socket")
    ap.add_argument("--socket2", default="/sockets/haskell-node-2/node.socket")
    ap.add_argument("--inputs", type=Path, default=Path("/in/inputs.json"))
    args = ap.parse_args()
    ENV, N1, N2 = args.env, Node(args.socket1), Node(args.socket2)
    inputs = json.loads(args.inputs.read_text())
    devnet = json.loads((ENV / "devnet.json").read_text())
    epoch_length = devnet["epoch_length"]
    version = subprocess.run(
        ["cardano-cli", "--version"], capture_output=True, text=True, check=False
    ).stdout.strip()
    # "cardano-cli X - <platform> - ghc-Y" and "git rev <sha>": keep the version and the
    # rev only (the platform names the build, not something the vectors need).
    lines = version.splitlines() or [""]
    cli_version = "\n".join([lines[0].split(" - ")[0], *lines[1:]])
    rec("start", devnet=devnet, cli_version=cli_version)
    serve_anchors()
    try:
        # P0
        wait_blocks(5)
        text = N1.pparams_text()
        rec(
            "p0",
            tip1=N1.tip(),
            tip2=N2.tip(),
            summary=pp_summary(text),
            pparams=json.loads(text),
            drep_stake=N1.q("drep-stake-distribution", "--all-dreps", check=False)[:4000],
        )
        w = Wallet()
        setup(w)
        # P2
        govern(
            w,
            "p2_hard_fork",
            [
                (
                    "hard_fork_11_0",
                    [
                        "create-hardfork",
                        *action_common("hard-fork-11.0"),
                        "--protocol-major-version",
                        "11",
                        "--protocol-minor-version",
                        "0",
                    ],
                ),
                ("info", ["create-info", *action_common("info")]),
            ],
            voters(dreps=True, pools=True),
            lambda pp: pp["protocolVersion"]["major"] == 11,
            epoch_length,
        )
        # P3
        before = battery(w, "p3_before", inputs, short=False)
        # P4
        cm_file = write_json(inputs["cost_models"])
        govern(
            w,
            "p4_cost_models",
            [
                (
                    "cost_models",
                    [
                        "create-protocol-parameters-update",
                        *action_common("cost-models"),
                        "--cost-model-file",
                        str(cm_file),
                    ],
                )
            ],
            voters(dreps=True, pools=False),
            lambda pp: (
                len(pp["costModels"].get("PlutusV3", [])) == len(inputs["cost_models"]["PlutusV3"])
            ),
            epoch_length,
        )
        # P5
        after = battery(w, "p5_after", inputs, short=True)
        included(w, before + after)
        ok = BUILD_ERRORS == 0
        rec("end", tip1=N1.tip(), tip2=N2.tip(), ok=ok, build_errors=BUILD_ERRORS)
        return 0 if ok else 1
    except Exception as e:  # noqa: BLE001  (record, then fail the run)
        rec("end", ok=False, error=f"{type(e).__name__}: {e}"[:4000])
        return 1


if __name__ == "__main__":
    sys.exit(main())
