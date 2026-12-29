#!/usr/bin/env python3
"""The live Plutus battery (module 5.10, VNODE-571): phase-2 transactions sent to haskell-node-1.

Runs inside the devnet-init image (the pinned 11.2.4 release binaries plus
Debian's python3; standard library only), started by ``plutus_battery.sh``
under ``devnet-run``, with the run's ``env`` volume at ``/env`` (read only),
haskell-node-1's data volume at ``/node1`` (its ``node.socket``) and no
network. vibe-node takes no part: the Haskell node is the oracle.

Phases (``--phases``; later phases are added by the modules that need them):

``P0`` preflight
    the node's tip, ``query protocol-parameters`` (the protocol version, which
    languages have a cost model and how long each is) and ``query
    drep-stake-distribution``, which must give the genesis DReps non-zero
    stake. If one has none, the stake delegators' base addresses are funded
    from ``utxo1`` and the distribution is read again after the next epochs.

``P1`` the battery at the genesis protocol version (10.0)
    one funding transaction from ``utxo1`` (``cardano-cli conway transaction
    build-raw``/``sign``/``submit``) makes, for every case, a key output, a
    collateral output and, for a spending case, an output at the script's
    address with the datum ``42``; its outputs are the UTxO the cases spend,
    so it is recorded whole. Then one transaction per case of
    ``plutus_battery_cases.json`` (exported from the 5.10 tests, see
    ``packages/vibe-cardano/tests/plutus/ledger/plutus_devnet.py``), built and
    signed with ``cardano-cli`` and sent as a raw N2C ``MsgSubmitTx`` on a fresh
    connection (``infra/ledger-oracle/scripts/n2c_submit.py``'s framing), so the
    ``MsgRejectTx`` reason bytes, ``PlutusFailure`` text included, are the
    node's own. Accepted transactions are then looked for in the ledger at the
    tip: the first output of a valid one, the collateral gone (and the inputs
    still there) for one with ``is_valid`` false.

Every result is one line ``BATTERY <json>`` on stdout. Nothing under
``/env/*-keys`` or ``/env/stake-delegators`` is ever printed; the signing keys
are read only by ``cardano-cli``. The work directory is the container's own and
goes with it (``--rm``); the keys and the chain databases are in the run's
compose volumes, which the devnet-run teardown removes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, "/oracle-scripts")

import n2c_submit as n2c  # noqa: E402  (infra/ledger-oracle/scripts, mounted read only)

#: The run's testnet magic, read from ``/env/devnet.json`` (``init_env.py``) by :func:`main`.
MAGIC = 42
LANG_TYPE = {
    "PlutusV1": "PlutusScriptV1",
    "PlutusV2": "PlutusScriptV2",
    "PlutusV3": "PlutusScriptV3",
}
LANG_TAG = {"PlutusV1": 1, "PlutusV2": 2, "PlutusV3": 3}
INCLUSION_TIMEOUT = 240.0


def emit(record: dict) -> None:
    print("BATTERY " + json.dumps(record, sort_keys=True, separators=(",", ":")), flush=True)


class Cli:
    """``cardano-cli`` on haskell-node-1's socket, in a scratch directory."""

    def __init__(self, socket: str, work: Path) -> None:
        self.socket = socket
        self.work = work
        self.n = 0
        self.helped = False

    def path(self, suffix: str) -> Path:
        self.n += 1
        return self.work / f"{self.n}.{suffix}"

    def run(self, *argv: str, check: bool = True) -> subprocess.CompletedProcess:
        r = subprocess.run(["cardano-cli", *argv], capture_output=True, text=True, check=False)
        if check and r.returncode != 0:
            raise CliError(argv, r)
        return r

    def query(self, *argv: str, check: bool = True) -> subprocess.CompletedProcess:
        return self.run(
            "conway", "query", *argv, "--testnet-magic", str(MAGIC),
            "--socket-path", self.socket, check=check,
        )  # fmt: skip

    def query_json(self, *argv: str) -> object:
        out = self.path("json")
        self.query(*argv, "--out-file", str(out))
        return json.loads(out.read_text())

    def tip(self) -> dict:
        return json.loads(self.query("tip").stdout)

    def utxo(self, txin: str) -> dict:
        """``query utxo --tx-in``: the JSON map from ``txid#ix`` to the output."""
        out = self.path("json")
        r = self.query(
            "utxo", "--tx-in", txin, "--output-json", "--out-file", str(out), check=False
        )
        if r.returncode != 0:  # a cardano-cli without --output-json writes JSON to --out-file
            self.query("utxo", "--tx-in", txin, "--out-file", str(out))
        return json.loads(out.read_text())


class CliError(RuntimeError):
    def __init__(self, argv: tuple[str, ...], r: subprocess.CompletedProcess) -> None:
        super().__init__(f"cardano-cli {argv[:3]} exited {r.returncode}")
        self.argv = argv
        self.rc = r.returncode
        self.stderr = scrub((r.stderr or "") + (r.stdout or ""))


#: The scratch directory (inside the container); :func:`scrub` writes it as ``<work>``.
WORK = {"dir": "/work"}


def scrub(text: str) -> str:
    """Only container paths ever appear in cardano-cli's output; keep them generic anyway."""
    return text.replace(WORK["dir"], "<work>").replace("/env/", "<env>/").strip()[-4000:]


#: ``--*-cbor-file`` options and their ``--*-value`` equivalents (the battery's datum is
#: always ``42`` and its redeemer ``0``), for a cardano-cli that lacks the CBOR forms.
VALUE_FORMS = {
    "--tx-out-inline-datum-cbor-file": ("--tx-out-inline-datum-value", "42"),
    "--tx-in-datum-cbor-file": ("--tx-in-datum-value", "42"),
    "--tx-in-redeemer-cbor-file": ("--tx-in-redeemer-value", "0"),
    "--mint-redeemer-cbor-file": ("--mint-redeemer-value", "0"),
}


def build_raw(cli: Cli, argv: list[str], body: Path) -> None:
    """``transaction build-raw``, retried once with the ``--*-value`` forms if a CBOR form is unknown."""
    try:
        cli.run(*argv, "--out-file", str(body))
    except CliError as e:
        if "Invalid option" not in e.stderr or not any(a in VALUE_FORMS for a in argv):
            raise
        alt: list[str] = []
        it = iter(argv)
        for a in it:
            if a in VALUE_FORMS:
                next(it)
                alt += list(VALUE_FORMS[a])
            else:
                alt.append(a)
        cli.run(*alt, "--out-file", str(body))


def cbor_bytes(b: bytes) -> bytes:
    """CBOR head of a byte string followed by ``b``."""
    n = len(b)
    if n < 24:
        return bytes([0x40 | n]) + b
    for ai, size in ((24, 1), (25, 2), (26, 4), (27, 8)):
        if n < 1 << (8 * size):
            return bytes([0x40 | ai]) + n.to_bytes(size, "big") + b
    raise ValueError(n)


# ---------------------------------------------------------------------------
# P0
# ---------------------------------------------------------------------------


def preflight(cli: Cli, devnet: dict) -> dict:
    """The tip, the protocol parameters, the DRep stake, and the genesis timing.

    ``devnet`` is ``/env/devnet.json``: its ``system_start``, ``epoch_length`` and
    ``slot_length`` are what the comparison converts validity intervals with.
    """
    tip = cli.tip()
    pp = cli.query_json("protocol-parameters")
    assert isinstance(pp, dict)
    cms = pp.get("costModels") or {}
    languages = {k: len(v) for k, v in cms.items()}
    drep = drep_stake(cli)
    rec = {
        "phase": "P0",
        "kind": "preflight",
        "cli_version": cli.run("--version").stdout.strip(),
        "tip": tip,
        "devnet": {
            k: devnet[k] for k in ("system_start", "epoch_length", "slot_length", "testnet_magic")
        },
        "protocol_version": pp.get("protocolVersion"),
        "cost_model_lengths": languages,
        "pparams": pp,
        "drep_stake": drep,
        "drep_stake_ok": drep_ok(drep),
    }
    emit(rec)
    return rec


def drep_stake(cli: Cli) -> object:
    try:
        return cli.query_json("drep-stake-distribution", "--all-dreps")
    except CliError as e:
        return {"error": e.stderr}


def drep_ok(dist: object) -> bool:
    """Every genesis DRep (``drep-keyHash-...``) has non-zero stake."""
    pairs = dist.items() if isinstance(dist, dict) else dist if isinstance(dist, list) else []
    stakes = []
    for p in pairs:
        if isinstance(p, (list, tuple)) and len(p) == 2:
            k, v = p
            if "keyHash" in str(k):
                stakes.append(int(v) if isinstance(v, int) else 0)
    return len(stakes) >= 3 and all(s > 0 for s in stakes)


def fund_delegators(cli: Cli, env: Path, utxo1: dict) -> None:
    """Fund each stake delegator's base address from ``utxo1``, then wait for the epochs."""
    dirs = sorted((env / "stake-delegators").glob("delegator*"))
    addrs = []
    for d in dirs:
        addrs.append(
            cli.run(
                "conway", "address", "build",
                "--payment-verification-key-file", str(d / "payment.vkey"),
                "--stake-verification-key-file", str(d / "staking.vkey"),
                "--testnet-magic", str(MAGIC),
            ).stdout.strip()
        )  # fmt: skip
    fee = 2_000_000
    each = 1_000_000_000_000
    outs = [(a, each) for a in addrs]
    change = utxo1["total"] - fee - each * len(addrs)
    body = cli.path("body")
    argv = ["conway", "transaction", "build-raw", "--fee", str(fee), "--tx-in", utxo1["txin"]]
    for a, v in [*outs, (utxo1["addr"], change)]:
        argv += ["--tx-out", f"{a}+{v}"]
    build_raw(cli, argv, body)
    tx = sign(cli, body, utxo1["skey"])
    txid = txid_of(cli, tx)
    cli.run(
        "conway", "transaction", "submit", "--tx-file", str(tx), "--testnet-magic", str(MAGIC),
        "--socket-path", cli.socket,
    )  # fmt: skip
    wait_utxo(cli, f"{txid}#{len(addrs)}", present=True)
    utxo1["txin"] = f"{txid}#{len(addrs)}"
    utxo1["total"] = change
    epoch = cli.tip()["epoch"]
    while cli.tip()["epoch"] < epoch + 2:
        time.sleep(2)
    emit({"phase": "P0", "kind": "delegators_funded", "txid": txid, "count": len(addrs)})


# ---------------------------------------------------------------------------
# P1
# ---------------------------------------------------------------------------


def sign(cli: Cli, body: Path, skey: Path) -> Path:
    tx = cli.path("tx")
    cli.run(
        "conway", "transaction", "sign", "--tx-body-file", str(body),
        "--signing-key-file", str(skey), "--testnet-magic", str(MAGIC), "--out-file", str(tx),
    )  # fmt: skip
    return tx


def txid_of(cli: Cli, tx: Path) -> str:
    out = cli.run("conway", "transaction", "txid", "--tx-file", str(tx), "--output-json").stdout
    return json.loads(out)["txhash"]


def wait_utxo(
    cli: Cli, txin: str, *, present: bool, timeout: float = INCLUSION_TIMEOUT
) -> dict | None:
    """Poll the ledger at the tip until ``txin`` is (or is no longer) unspent; the tip then."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            u = cli.utxo(txin)
        except CliError:
            u = None
        if u is not None and (txin in u) == present:
            return cli.tip()
        time.sleep(2)
    return None


def genesis_utxo1(cli: Cli, env: Path) -> dict:
    vk = env / "utxo-keys" / "utxo1" / "utxo.vkey"
    sk = env / "utxo-keys" / "utxo1" / "utxo.skey"
    txin = cli.run(
        "conway", "genesis", "initial-txin", "--verification-key-file", str(vk),
        "--testnet-magic", str(MAGIC),
    ).stdout.strip()  # fmt: skip
    addr = cli.run(
        "conway", "address", "build", "--payment-verification-key-file", str(vk),
        "--testnet-magic", str(MAGIC),
    ).stdout.strip()  # fmt: skip
    # The genesis funds of the address (Shelley genesis extraConfig.initialFunds, keyed by
    # the address's hex), as infra/ledger-oracle/scripts/apply_tx_corpus.py reads them.
    sg = json.loads((env / "shelley-genesis.json").read_text())
    funds = (sg.get("extraConfig") or {}).get("initialFunds", {}).get("data") or sg["initialFunds"]
    info = json.loads(cli.run("conway", "address", "info", "--address", addr).stdout)
    total = int(funds[info["base16"]])
    return {"txin": txin, "addr": addr, "total": total, "skey": sk}


class Scripts:
    """The cases' scripts as text envelopes, with their policy ids and addresses."""

    def __init__(self, cli: Cli, spec: dict) -> None:
        self.cli = cli
        self.dir = cli.work / "scripts"
        self.dir.mkdir(exist_ok=True)
        self.spec = spec
        self.file: dict[str, Path] = {}
        self.policy: dict[str, str] = {}
        self.address: dict[str, str] = {}
        for name, s in spec.items():
            flat = bytes.fromhex(s["flat"])
            f = self.dir / f"{name}.plutus"
            f.write_text(
                json.dumps(
                    {
                        "type": LANG_TYPE[s["language"]],
                        "description": "",
                        "cborHex": cbor_bytes(flat).hex(),
                    }
                )
            )
            self.file[name] = f
            ours = hashlib.blake2b(
                bytes([LANG_TAG[s["language"]]]) + flat, digest_size=28
            ).hexdigest()
            assert ours == s["hash"], name
            self.policy[name] = ours

    def addr(self, name: str) -> str:
        if name not in self.address:
            self.address[name] = self.cli.run(
                "conway", "address", "build", "--payment-script-file", str(self.file[name]),
                "--testnet-magic", str(MAGIC),
            ).stdout.strip()  # fmt: skip
        return self.address[name]

    def cli_policy_id(self, name: str) -> str:
        return self.cli.run(
            "conway", "transaction", "policyid", "--script-file", str(self.file[name])
        ).stdout.strip()


def fund(cli: Cli, battery: dict, scripts: Scripts, utxo1: dict, pp_file: Path) -> dict:
    """The funding transaction; returns where each case's outputs are."""
    datum = bytes.fromhex(battery["datum_cbor"])
    datum_hash = hashlib.blake2b(datum, digest_size=32).hexdigest()
    datum_file = cli.work / "datum.cbor"
    datum_file.write_bytes(datum)
    outs: list[list[str]] = []
    where: dict[str, dict] = {}
    for c in battery["cases"]:
        if c["phase"] != "P1":
            continue
        w: dict = {"key": len(outs)}
        outs.append([f"{utxo1['addr']}+{battery['key_coin']}"])
        w["collateral"] = len(outs)
        outs.append([f"{utxo1['addr']}+{battery['collateral_coin']}"])
        if c["spend"]:
            w["script"] = len(outs)
            lang = scripts.spec[c["script"]]["language"]
            out = [f"{scripts.addr(c['script'])}+{battery['script_coin']}"]
            if lang == "PlutusV3":
                out += ["--tx-out-inline-datum-cbor-file", str(datum_file)]
            else:
                out += ["--tx-out-datum-hash", datum_hash]
            outs.append(out)
        where[c["label"]] = w
    fee = 2_000_000
    per_case = battery["key_coin"] + battery["collateral_coin"]
    total_out = sum(
        per_case + (battery["script_coin"] if c["spend"] else 0)
        for c in battery["cases"]
        if c["phase"] == "P1"
    )
    change = utxo1["total"] - fee - total_out
    argv = ["conway", "transaction", "build-raw", "--fee", str(fee), "--tx-in", utxo1["txin"]]
    for o in outs:
        argv += ["--tx-out", *o]
    argv += ["--tx-out", f"{utxo1['addr']}+{change}"]
    body = cli.path("body")
    build_raw(cli, argv, body)
    tx = sign(cli, body, utxo1["skey"])
    txid = txid_of(cli, tx)
    cbor = json.loads(tx.read_text())["cborHex"]
    r = cli.run(
        "conway", "transaction", "submit", "--tx-file", str(tx), "--testnet-magic", str(MAGIC),
        "--socket-path", cli.socket, check=False,
    )  # fmt: skip
    seen = wait_utxo(cli, f"{txid}#0", present=True)
    emit(
        {
            "phase": "P1",
            "kind": "funding",
            "txid": txid,
            "cbor": cbor,
            "spends": utxo1["txin"],
            "submit_rc": r.returncode,
            "submit_out": scrub(r.stdout + r.stderr),
            "seen_at": seen,
            "where": where,
        }
    )
    if seen is None:
        raise RuntimeError("the funding transaction never reached the ledger")
    utxo1["txin"] = f"{txid}#{len(outs)}"
    utxo1["total"] = change
    return {"txid": txid, "where": where}


def build_case(
    cli: Cli,
    battery: dict,
    scripts: Scripts,
    utxo1: dict,
    funding: dict,
    case: dict,
    pp_file: Path,
) -> Path:
    tid, w = funding["txid"], funding["where"][case["label"]]
    name = case["script"]
    lang = scripts.spec[name]["language"]
    mem, steps = case["ex_units"]
    exu = f"({steps}, {mem})"  # cardano-cli: (time, space)
    redeemer = cli.work / "redeemer.cbor"
    redeemer.write_bytes(bytes.fromhex(battery["redeemer_cbor"]))
    datum = cli.work / "datum.cbor"
    fee = battery["fee"]
    argv = ["conway", "transaction", "build-raw"]
    if not case["is_valid"]:
        argv.append("--script-invalid")
    argv += ["--tx-in", f"{tid}#{w['key']}"]
    value = battery["key_coin"]
    if case["spend"]:
        argv += ["--tx-in", f"{tid}#{w['script']}", "--tx-in-script-file", str(scripts.file[name])]
        if lang == "PlutusV3":
            argv.append("--tx-in-inline-datum-present")
        else:
            argv += ["--tx-in-datum-cbor-file", str(datum)]
        argv += ["--tx-in-redeemer-cbor-file", str(redeemer), "--tx-in-execution-units", exu]
        value += battery["script_coin"]
    argv += ["--tx-in-collateral", f"{tid}#{w['collateral']}"]
    out = f"{utxo1['addr']}+{value - fee}"
    if not case["spend"]:
        asset = f"1 {scripts.policy[name]}.74"
        out += f"+{asset}"
        argv += [
            "--mint", asset, "--mint-script-file", str(scripts.file[name]),
            "--mint-redeemer-cbor-file", str(redeemer), "--mint-execution-units", exu,
        ]  # fmt: skip
    argv += ["--tx-out", out, "--fee", str(fee), "--protocol-params-file", str(pp_file)]
    body = cli.path("body")
    build_raw(cli, argv, body)
    return sign(cli, body, utxo1["skey"])


def battery_p1(cli: Cli, battery: dict, utxo1: dict, pp_file: Path) -> None:
    scripts = Scripts(cli, battery["scripts"])
    mismatched = {}
    for name in scripts.spec:
        theirs = scripts.cli_policy_id(name)
        if theirs != scripts.policy[name]:
            mismatched[name] = theirs
    emit(
        {
            "phase": "P1",
            "kind": "scripts",
            "count": len(scripts.spec),
            "policy_id_mismatches": mismatched,
        }
    )
    funding = fund(cli, battery, scripts, utxo1, pp_file)
    accepted: list[dict] = []
    for case in battery["cases"]:
        if case["phase"] != "P1":
            continue
        rec: dict = {
            "phase": "P1",
            "kind": "case",
            "label": case["label"],
            "expect": case["expect"],
        }
        try:
            tx = build_case(cli, battery, scripts, utxo1, funding, case, pp_file)
        except CliError as e:
            rec.update(outcome="cli_refused", cli_rc=e.rc, cli_error=e.stderr)
            if not cli.helped:
                cli.helped = True
                rec["build_raw_help"] = scrub(
                    cli.run("conway", "transaction", "build-raw", "--help", check=False).stdout
                )[-4000:]
            emit(rec)
            continue
        cbor = bytes.fromhex(json.loads(tx.read_text())["cborHex"])
        rec["txid"] = txid_of(cli, tx)
        rec["cbor"] = cbor.hex()
        res = submit(cli.socket, cbor)
        rec["node"] = res
        rec["outcome"] = res.get("outcome")
        emit(rec)
        if rec["outcome"] == "MsgAcceptTx":
            w = funding["where"][case["label"]]
            accepted.append(
                {
                    "label": case["label"],
                    "txid": rec["txid"],
                    "is_valid": case["is_valid"],
                    "where": w,
                }
            )
    tid = funding["txid"]
    for a in accepted:
        if a["is_valid"]:
            seen = wait_utxo(cli, f"{a['txid']}#0", present=True)
            spent_ok = None
        else:
            seen = wait_utxo(cli, f"{tid}#{a['where']['collateral']}", present=False)
            spent_ok = f"{tid}#{a['where']['key']}" in cli.utxo(f"{tid}#{a['where']['key']}")
        emit(
            {
                "phase": "P1",
                "kind": "inclusion",
                "label": a["label"],
                "txid": a["txid"],
                "seen_at": seen,
                "key_input_still_unspent": spent_ok,
            }
        )
    emit({"phase": "P1", "kind": "done", "tip": cli.tip(), "mempool": mempool(cli)})


def submit(sock_path: str, tx: bytes) -> dict:
    """Handshake at NodeToClientV_23, ``MsgSubmitTx``, the node's answer, then ``MsgDone``.

    ``n2c_submit.submit_one`` with the closing ``MsgDone`` allowed to fail: the
    answer is what is recorded.
    """
    res: dict = {}
    b = n2c.Bearer(sock_path)
    try:
        b.send(n2c.HANDSHAKE, n2c.msg_propose_versions(MAGIC))
        hs = b.recv(n2c.HANDSHAKE)
        res["handshake_hex"] = hs.hex()
        if not hs.startswith(b"\x83\x01" + n2c._head(0, n2c.N2C_V23)):
            res["outcome"] = "handshake_refused"
            return res
        t0 = time.monotonic()
        b.send(n2c.LOCAL_TX_SUBMISSION, n2c.msg_submit_tx(tx))
        try:
            answer = b.recv(n2c.LOCAL_TX_SUBMISSION)
        except n2c.Closed as e:
            res.update(outcome="connection_closed", closed_by=str(e))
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
        try:
            b.send(n2c.LOCAL_TX_SUBMISSION, b"\x81\x03")  # MsgDone
        except OSError as e:
            res["done_error"] = str(e)
        return res
    finally:
        b.close()


def mempool(cli: Cli) -> object:
    r = cli.query("tx-mempool", "info", check=False)
    try:
        return json.loads(r.stdout)
    except ValueError:
        return {"rc": r.returncode, "out": scrub(r.stdout + r.stderr)}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--socket", required=True)
    p.add_argument("--env", type=Path, required=True)
    p.add_argument("--cases", type=Path, required=True)
    p.add_argument("--work", type=Path, default=None, help="default: a fresh temporary directory")
    p.add_argument("--phases", default="P0,P1")
    args = p.parse_args()
    phases = set(args.phases.split(","))
    if args.work is None:
        args.work = Path(tempfile.mkdtemp(prefix="battery-"))
    args.work.mkdir(parents=True, exist_ok=True)
    WORK["dir"] = str(args.work)
    global MAGIC
    devnet = json.loads((args.env / "devnet.json").read_text())
    MAGIC = int(devnet["testnet_magic"])
    cli = Cli(args.socket, args.work)
    battery = json.loads(args.cases.read_text())
    try:
        pre = preflight(cli, devnet)
        pp_file = args.work / "pparams.json"
        pp_file.write_text(json.dumps(pre["pparams"]))
        utxo1 = genesis_utxo1(cli, args.env)
        if "P0" in phases and not pre["drep_stake_ok"]:
            # The DRep distribution is pulsed over an epoch: read it again after epoch 2.
            while cli.tip()["epoch"] < 2:
                time.sleep(2)
            dist = drep_stake(cli)
            emit(
                {
                    "phase": "P0",
                    "kind": "drep_stake_epoch2",
                    "drep_stake": dist,
                    "drep_stake_ok": drep_ok(dist),
                }
            )
            if not drep_ok(dist):
                fund_delegators(cli, args.env, utxo1)
                dist = drep_stake(cli)
                emit(
                    {
                        "phase": "P0",
                        "kind": "drep_stake_after",
                        "drep_stake": dist,
                        "drep_stake_ok": drep_ok(dist),
                    }
                )
        if "P1" in phases:
            battery_p1(cli, battery, utxo1, pp_file)
    except CliError as e:
        emit(
            {
                "kind": "aborted",
                "cli_rc": e.rc,
                "argv": [scrub(a) for a in e.argv[:4]],
                "error": e.stderr,
            }
        )
        return 1
    finally:
        shutil.rmtree(args.work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
