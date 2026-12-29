#!/usr/bin/env python3
"""The live PlutusV3 reject battery of M7.5.9b (VNODE-564), against a Haskell node.

Runs inside the devnet-init image (the pinned 11.2.4 release binaries plus Debian's
python3; standard library only), started by ``v3_reject_battery.sh`` under the devnet
lock, with haskell-node-1's socket and the generated environment mounted read-only.
No vibe-node takes part: the Haskell node's own answers are the oracle, and vibe is
compared offline on the frozen answers
(packages/vibe-cardano/tests/plutus/ledger/test_v3_reject_battery.py).

Every transaction is built with ``cardano-cli conway transaction build-raw`` and
``sign`` and sent as raw N2C ``MsgSubmitTx`` bytes (infra/ledger-oracle/scripts/
n2c_submit.py framing), so the ``MsgRejectTx`` reason is the node's own CBOR, byte
for byte. Each rejected one is then submitted again with
``cardano-cli conway transaction submit`` (the card's wording), keeping its exit code
and stderr. Phases:

``P0``  preflight: both pools forge, the tip moves, protocol version 10.0, cost
        models for PlutusV1/V2/V3, non-zero DRep stake.
``S``   one setup transaction from the first genesis UTxO: key outputs (one per
        case), a collateral output, two outputs used as reference inputs (a plain
        one and one with inline datum 42), and
        script outputs (inline datum 42) at the always-succeeding V2 and V3 scripts.
``P2``  one transaction with two proposals, an ``InfoAction`` (index 0) and a
        ``HardForkInitiation`` to protocol version 11.0 (index 1); then, while the
        ``InfoAction`` is live, ``v2_mint_with_drep_vote``: an always-succeeding V2
        mint in a transaction that also carries a DRep ``Yes`` vote on it (Conway
        TxInfo.hs:375-404, ``VotingProceduresFieldNotSupported``, tag 12); then the
        yes votes on the hard fork from the three DReps and the three pools. The
        constitutional committee is empty with threshold 0 (cardano-testnet's
        ``defaultConwayGenesis``), which counts as accepted.
``P3``  after the enactment (protocol version 11.0; every case records the protocol
        version it was judged at): the V1 mints with a reference
        input. The card expects ``ReferenceInputsNotSupported``, but that is Babbage's
        V1 rule (Babbage/TxInfo.hs:369); Conway's V1 ``toPlutusTxInfo``
        (Conway/TxInfo.hs:421-454) translates reference inputs with
        ``transTxInInfoV1`` and drops them, so ``v1_mint_with_plain_reference_input``
        (a key output) is accepted and ``v1_mint_with_inline_datum_reference_input``
        is refused with ``InlineDatumsNotSupported (TxOutFromInput _)`` (the split
        replaces the card's wording: decided by the coordinator, 2026-12-27). Then
        ``v3_spend_input_also_referenced`` (``ReferenceInputsNotDisjointFromInputs``,
        TxInfo.hs:512, :825-836), ``v2_spend_input_also_referenced`` (the control:
        accepted, since UTXO's disjointness rule stops at PV 10,
        Babbage/Rules/Utxo.hs:222-228) and ``v3_always_fails_is_valid_true`` (the
        debug blob: ``PlutusFailure`` with the base64 ``PlutusWithContext``,
        Alonzo/Rules/Utxos.hs:259-288; it also reads the plain reference output, so the
        blob's V3 ``ScriptContext`` carries a ``txInfoReferenceInputs`` entry).

Output: one ``V3REJ <json>`` line per record on stdout (the console is the only copy
back). Records never carry key material: only addresses, scripts,
transactions (public once submitted) and the node's answers.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, "/oracle")

import n2c_submit as n2c  # noqa: E402

ADA = 1_000_000
FEE = 3 * ADA
#: The scripts (``PlutusBinary``: the CBOR bytestring of the flat program), from
#: packages/vibe-cardano/tests/plutus/ledger/phase2_cases.py, flattened with the uplc
#: fork; test_v3_reject_battery.py checks these constants against it.
SCRIPTS = {
    # (program 1.0.0 (lam r (lam ctx (con unit ()))))
    "v1_mint": ("PlutusScriptV1", "46010000224981"),
    # (program 1.0.0 (lam r (lam ctx (con integer 7))))
    "v2_mint": ("PlutusScriptV2", "4701000022480381"),
    # (program 1.0.0 (lam d (lam r (lam ctx (con unit ())))))
    "v2_spend": ("PlutusScriptV2", "46010000222499"),
    # (program 1.1.0 (lam ctx (con unit ())))
    "v3_always": ("PlutusScriptV3", "450101002499"),
    # (program 1.1.0 (lam ctx (error)))
    "v3_fail": ("PlutusScriptV3", "450101002601"),
}
ASSET = "76696265"  # "vibe"
KEY_OUTPUTS = ("k_votes", "k_v1", "k_v1d", "k_v3", "k_v2", "k_fail", "k_gov", "k_hfvotes")
SCRIPT_COIN = 20 * ADA
KEY_COIN = 50 * ADA


def emit(rec: str, **fields: object) -> None:
    print("V3REJ " + json.dumps({"rec": rec, **fields}, sort_keys=True), flush=True)


class Fail(Exception):
    pass


class Run:
    def __init__(self, env: Path, sock: str, work: Path) -> None:
        self.env = env
        self.sock = sock
        self.work = work
        work.mkdir(parents=True, exist_ok=True)
        self.meta = json.loads((env / "devnet.json").read_text())
        self.magic = int(self.meta["testnet_magic"])
        self.net = ["--testnet-magic", str(self.magic)]
        self.n = 0
        self.t0 = time.monotonic()

    # --- cardano-cli -----------------------------------------------------------------

    def cli(self, *argv: str, check: bool = True) -> subprocess.CompletedProcess:
        r = subprocess.run(
            ["cardano-cli", *argv],
            capture_output=True,
            text=True,
            env=dict(os.environ, CARDANO_NODE_SOCKET_PATH=self.sock),
            check=False,
            timeout=120,
        )
        if check and r.returncode != 0:
            emit("cli_error", argv=list(argv), rc=r.returncode, stdout=r.stdout, stderr=r.stderr)
            raise Fail(f"cardano-cli {' '.join(argv[:3])} failed")
        return r

    def q(self, *argv: str) -> object:
        f = self.path("json")
        self.cli("conway", "query", *argv, *self.net, "--out-file", str(f))
        return json.loads(f.read_text())

    def tip(self) -> dict:
        return json.loads(self.cli("conway", "query", "tip", *self.net).stdout)

    def path(self, suffix: str) -> Path:
        self.n += 1
        return self.work / f"{self.n}.{suffix}"

    def elapsed(self) -> float:
        return round(time.monotonic() - self.t0, 1)

    # --- keys, scripts, addresses ----------------------------------------------------

    def key(self, *parts: str) -> Path:
        return self.env.joinpath(*parts)

    def addr_of_vkey(self, vkey: Path) -> str:
        return self.cli(
            "conway", "address", "build", "--payment-verification-key-file", str(vkey), *self.net
        ).stdout.strip()

    def script_file(self, name: str) -> Path:
        kind, binary = SCRIPTS[name]
        f = self.work / f"{name}.plutus"
        b = bytes.fromhex(binary)
        outer = n2c._head(2, len(b)) + b  # serialiseToCBOR: CBOR bytes of the binary
        f.write_text(json.dumps({"type": kind, "description": "", "cborHex": outer.hex()}))
        return f

    def script_addr(self, name: str) -> str:
        return self.cli(
            "conway",
            "address",
            "build",
            "--payment-script-file",
            str(self.script_file(name)),
            *self.net,
        ).stdout.strip()

    def policy_id(self, name: str) -> str:
        return self.cli(
            "conway", "transaction", "policyid", "--script-file", str(self.script_file(name))
        ).stdout.strip()

    # --- transactions ----------------------------------------------------------------

    def build_sign(self, argv: list[str], skeys: list[Path]) -> bytes:
        body = self.path("body")
        self.cli("conway", "transaction", "build-raw", *argv, "--out-file", str(body))
        signed = self.path("tx")
        sargs = ["conway", "transaction", "sign", "--tx-body-file", str(body)]
        for sk in skeys:
            sargs += ["--signing-key-file", str(sk)]
        self.cli(*sargs, *self.net, "--out-file", str(signed))
        return bytes.fromhex(json.loads(signed.read_text())["cborHex"])

    def submit_raw(self, tx: bytes) -> dict:
        return n2c.submit_one(self.sock, self.magic, tx)

    def submit_cli(self, tx: bytes) -> dict:
        f = self.path("tx")
        f.write_text(json.dumps({"type": "Tx ConwayEra", "description": "", "cborHex": tx.hex()}))
        r = self.cli(
            "conway", "transaction", "submit", "--tx-file", str(f), *self.net, check=False
        )
        return {"rc": r.returncode, "stdout": r.stdout, "stderr": r.stderr}

    def wait_utxo(self, txin: str, timeout: float = 120.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.q("utxo", "--tx-in", txin):
                return
            time.sleep(1)
        raise Fail(f"{txin} never appeared")

    def pparams(self, label: str) -> dict:
        f = self.work / "pp.json"
        self.cli("conway", "query", "protocol-parameters", *self.net, "--out-file", str(f))
        pp = json.loads(f.read_text())
        emit("pparams", label=label, tip=self.tip(), pparams=pp)
        return pp

    def protocol_version(self) -> dict:
        """The ledger's current ``protocolVersion`` (``query protocol-parameters``)."""
        f = self.work / "pp-poll.json"
        self.cli("conway", "query", "protocol-parameters", *self.net, "--out-file", str(f))
        return json.loads(f.read_text())["protocolVersion"]


# --- the phases ----------------------------------------------------------------------


def preflight(r: Run) -> dict:
    deadline = time.monotonic() + 600
    tip: dict = {}
    while time.monotonic() < deadline:
        try:
            tip = r.tip()
        except Fail:
            tip = {}
        if tip.get("block", 0) >= 10 and tip.get("era") == "Conway":
            break
        time.sleep(2)
    else:
        raise Fail(f"no Conway tip with 10 blocks: {tip}")
    # The DRep stake distribution is the pulser's result, complete only from the first
    # epoch boundary on (psDRepDistr, Conway Governance/DRepPulser.hs:100; empty in epoch 0,
    # measured on the first devnet run). Wait for it, on the same deadline.
    drep = r.q("drep-stake-distribution", "--all-dreps")
    while _drep_total(drep) <= 0 and time.monotonic() < deadline:
        time.sleep(2)
        drep = r.q("drep-stake-distribution", "--all-dreps")
        tip = r.tip()
    pp = r.pparams("P0")
    emit("preflight", environment=r.meta, tip=tip, drep_stake=drep)
    pv = pp["protocolVersion"]
    langs = sorted(pp.get("costModels", {}))
    checks = {
        "pv_10_0": (pv["major"], pv["minor"]) == (10, 0),
        "cost_models_v1_v2_v3": {"PlutusV1", "PlutusV2", "PlutusV3"} <= set(langs),
        "drep_stake_nonzero": _drep_total(drep) > 0,
    }
    emit(
        "preflight_checks",
        checks=checks,
        cost_model_lengths={k: len(v) for k, v in pp["costModels"].items()},
    )
    if not all(checks.values()):
        raise Fail(f"preflight: {checks}")
    return pp


def _drep_total(drep: object) -> int:
    total = 0
    items = drep.items() if isinstance(drep, dict) else drep  # type: ignore[union-attr]
    for item in items:  # type: ignore[union-attr]
        v = item[1] if isinstance(item, (list, tuple)) else item
        if isinstance(v, int):
            total += v
    return total


def setup(r: Run, pp: dict) -> dict:
    vk = r.key("utxo-keys", "utxo1", "utxo.vkey")
    sk = r.key("utxo-keys", "utxo1", "utxo.skey")
    addr = r.addr_of_vkey(vk)
    utxo = r.q("utxo", "--address", addr)
    best, coin = max(
        ((k, v["value"]["lovelace"]) for k, v in utxo.items() if set(v["value"]) == {"lovelace"}),
        key=lambda kv: kv[1],
    )
    outs: list[tuple[str, str, list[str]]] = []
    for name in KEY_OUTPUTS:
        outs.append((name, f"{addr}+{KEY_COIN}", []))
    outs.append(("collateral", f"{addr}+{20 * ADA}", []))
    outs.append(("reference", f"{addr}+{5 * ADA}", []))
    outs.append(("reference_datum", f"{addr}+{5 * ADA}", ["--tx-out-inline-datum-value", "42"]))
    for name in ("v3_always", "v2_spend"):
        outs.append(
            (
                f"s_{name}",
                f"{r.script_addr(name)}+{SCRIPT_COIN}",
                ["--tx-out-inline-datum-value", "42"],
            )
        )
    spent = sum(int(o[1].rsplit("+", 1)[1]) for o in outs)
    outs.append(("change", f"{addr}+{coin - spent - ADA}", []))
    argv = ["--tx-in", best, "--fee", str(ADA)]
    for _, out, extra in outs:
        argv += ["--tx-out", out, *extra]
    tx = r.build_sign(argv, [sk])
    txid = n2c.txid_of(tx)
    res = r.submit_raw(tx)
    emit("setup", tx=tx.hex(), txid=txid, genesis_in=best, outputs=[o[0] for o in outs], node=res)
    if res.get("outcome") != "MsgAcceptTx":
        raise Fail("setup rejected")
    r.wait_utxo(f"{txid}#0")
    return {
        "addr": addr,
        "sk": sk,
        "ins": {name: f"{txid}#{i}" for i, (name, _, _) in enumerate(outs)},
    }


def ex_units(pp: dict) -> str:
    m = pp["maxTxExecutionUnits"]
    n = min(10_000_000, int(m["memory"]), int(m["steps"]))
    return f"({n}, {n})"


def case(r: Run, name: str, tx: bytes, expect: str) -> dict:
    # The protocol version the node judged the case at, measured right before it.
    pv = r.protocol_version()
    res = r.submit_raw(tx)
    row = {
        "case": name,
        "tx": tx.hex(),
        "txid": n2c.txid_of(tx),
        "expect": expect,
        "node": res,
        "protocol_version": pv,
    }
    if res.get("outcome") == "MsgRejectTx":
        row["cli"] = r.submit_cli(tx)
    row["tip"] = r.tip()
    row["elapsed_s"] = r.elapsed()
    emit("case", **row)
    return row


def governance(r: Run, pp: dict, s: dict) -> dict:
    deposit = int(pp["govActionDeposit"])
    ret = r.key("stake-delegators", "delegator1", "staking.vkey")
    anchor_file = r.path("anchor")
    anchor_file.write_text("vibe-node m7.5.9b live V3 reject battery\n")
    anchor = r.cli("hash", "anchor-data", "--file-binary", str(anchor_file)).stdout.strip()
    common = [
        "--testnet",
        "--governance-action-deposit",
        str(deposit),
        "--deposit-return-stake-verification-key-file",
        str(ret),
        "--anchor-url",
        "https://example.invalid/anchor/m7-5-9b",
        "--anchor-data-hash",
        anchor,
    ]
    info = r.path("action")
    r.cli("conway", "governance", "action", "create-info", *common, "--out-file", str(info))
    hf = r.path("action")
    r.cli(
        "conway",
        "governance",
        "action",
        "create-hardfork",
        *common,
        "--protocol-major-version",
        "11",
        "--protocol-minor-version",
        "0",
        "--out-file",
        str(hf),
    )
    argv = [
        "--tx-in",
        s["ins"]["k_gov"],
        "--tx-out",
        f"{s['addr']}+{KEY_COIN - 2 * deposit - FEE}",
        "--proposal-file",
        str(info),
        "--proposal-file",
        str(hf),
        "--fee",
        str(FEE),
    ]
    tx = r.build_sign(argv, [s["sk"]])
    txid = n2c.txid_of(tx)
    res = r.submit_raw(tx)
    emit("proposals", tx=tx.hex(), txid=txid, node=res, tip=r.tip(), elapsed_s=r.elapsed())
    if res.get("outcome") != "MsgAcceptTx":
        raise Fail("proposals rejected")
    r.wait_utxo(f"{txid}#0")
    return {"txid": txid, "info": 0, "hardfork": 1}


def vote_file(r: Run, gov: dict, index: int, flag: str, vkey: Path) -> Path:
    f = r.path("vote")
    r.cli(
        "conway",
        "governance",
        "vote",
        "create",
        "--yes",
        "--governance-action-tx-id",
        gov["txid"],
        "--governance-action-index",
        str(index),
        flag,
        str(vkey),
        "--out-file",
        str(f),
    )
    return f


def v2_mint_with_drep_vote(r: Run, pp: dict, s: dict, gov: dict) -> dict:
    vote = vote_file(
        r,
        gov,
        gov["info"],
        "--drep-verification-key-file",
        r.key("drep-keys", "drep1", "drep.vkey"),
    )
    pid = r.policy_id("v2_mint")
    argv = [
        "--tx-in",
        s["ins"]["k_votes"],
        "--tx-in-collateral",
        s["ins"]["collateral"],
        "--tx-out",
        f"{s['addr']}+{KEY_COIN - FEE}+1 {pid}.{ASSET}",
        "--mint",
        f"1 {pid}.{ASSET}",
        "--mint-script-file",
        str(r.script_file("v2_mint")),
        "--mint-redeemer-value",
        "0",
        "--mint-execution-units",
        ex_units(pp),
        "--vote-file",
        str(vote),
        "--protocol-params-file",
        str(r.work / "pp.json"),
        "--fee",
        str(FEE),
    ]
    tx = r.build_sign(argv, [s["sk"], r.key("drep-keys", "drep1", "drep.skey")])
    return case(r, "v2_mint_with_drep_vote", tx, "reject")


def hardfork_votes(r: Run, s: dict, gov: dict) -> None:
    votes, skeys = [], [s["sk"]]
    for i in (1, 2, 3):
        votes.append(
            vote_file(
                r,
                gov,
                gov["hardfork"],
                "--drep-verification-key-file",
                r.key("drep-keys", f"drep{i}", "drep.vkey"),
            )
        )
        skeys.append(r.key("drep-keys", f"drep{i}", "drep.skey"))
        votes.append(
            vote_file(
                r,
                gov,
                gov["hardfork"],
                "--cold-verification-key-file",
                r.key("pools-keys", f"pool{i}", "cold.vkey"),
            )
        )
        skeys.append(r.key("pools-keys", f"pool{i}", "cold.skey"))
    argv = ["--tx-in", s["ins"]["k_hfvotes"], "--tx-out", f"{s['addr']}+{KEY_COIN - FEE}"]
    for v in votes:
        argv += ["--vote-file", str(v)]
    tx = r.build_sign([*argv, "--fee", str(FEE)], skeys)
    txid = n2c.txid_of(tx)
    res = r.submit_raw(tx)
    emit("hardfork_votes", tx=tx.hex(), txid=txid, node=res, tip=r.tip(), elapsed_s=r.elapsed())
    if res.get("outcome") != "MsgAcceptTx":
        raise Fail("hard-fork votes rejected")
    r.wait_utxo(f"{txid}#0")


def wait_pv11(r: Run, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        pv = r.protocol_version()
        tip = r.tip()
        if tip.get("epoch") != last:
            last = tip.get("epoch")
            emit("epoch", tip=tip, protocol_version=pv, elapsed_s=r.elapsed())
        if pv["major"] == 11:
            return
        time.sleep(3)
    try:
        emit("proposals_state", proposals=r.q("proposals", "--all-proposals"))
    except Fail:
        pass
    raise Fail("protocol version 11 not enacted in time")


def v1_mint(
    r: Run, s: dict, pid: str, ex: str, ppf: str, key: str, ref: str, name: str, expect: str
) -> None:
    tx = r.build_sign(
        [
            "--tx-in",
            s["ins"][key],
            "--read-only-tx-in-reference",
            s["ins"][ref],
            "--tx-in-collateral",
            s["ins"]["collateral"],
            "--tx-out",
            f"{s['addr']}+{KEY_COIN - FEE}+1 {pid}.{ASSET}",
            "--mint",
            f"1 {pid}.{ASSET}",
            "--mint-script-file",
            str(r.script_file("v1_mint")),
            "--mint-redeemer-value",
            "0",
            "--mint-execution-units",
            ex,
            "--protocol-params-file",
            ppf,
            "--fee",
            str(FEE),
        ],
        [s["sk"]],
    )
    row = case(r, name, tx, expect)
    if row["node"].get("outcome") == "MsgAcceptTx":
        r.wait_utxo(f"{row['txid']}#0")
        emit("included", case=name, tip=r.tip())


def pv11_cases(r: Run, pp: dict, s: dict) -> None:
    ex = ex_units(pp)
    ppf = str(r.work / "pp.json")
    # V1 mints with a reference input: a plain key output, then one with an inline datum.
    pid = r.policy_id("v1_mint")
    for key, ref, name, expect in (
        ("k_v1", "reference", "v1_mint_with_plain_reference_input", "accept"),
        ("k_v1d", "reference_datum", "v1_mint_with_inline_datum_reference_input", "reject"),
    ):
        v1_mint(r, s, pid, ex, ppf, key, ref, name, expect)
    # V3 and V2 spends whose spent script input is also a reference input.
    for lang, script, key, expect in (
        ("v3", "v3_always", "k_v3", "reject"),
        ("v2", "v2_spend", "k_v2", "accept"),
    ):
        sin = s["ins"][f"s_{script}"]
        tx = r.build_sign(
            [
                "--tx-in",
                sin,
                "--tx-in-script-file",
                str(r.script_file(script)),
                "--tx-in-inline-datum-present",
                "--tx-in-redeemer-value",
                "0",
                "--tx-in-execution-units",
                ex,
                "--tx-in",
                s["ins"][key],
                "--read-only-tx-in-reference",
                sin,
                "--tx-in-collateral",
                s["ins"]["collateral"],
                "--tx-out",
                f"{s['addr']}+{KEY_COIN + SCRIPT_COIN - FEE}",
                "--protocol-params-file",
                ppf,
                "--fee",
                str(FEE),
            ],
            [s["sk"]],
        )
        row = case(r, f"{lang}_spend_input_also_referenced", tx, expect)
        if expect == "accept" and row["node"].get("outcome") == "MsgAcceptTx":
            r.wait_utxo(f"{row['txid']}#0")
            emit("included", case=row["case"], tip=r.tip())
    # The debug blob: an always-failing V3 mint with is_valid = true. It also reads the
    # plain reference output, so the blob's ScriptContext covers txInfoReferenceInputs.
    pid = r.policy_id("v3_fail")
    tx = r.build_sign(
        [
            "--tx-in",
            s["ins"]["k_fail"],
            "--read-only-tx-in-reference",
            s["ins"]["reference"],
            "--tx-in-collateral",
            s["ins"]["collateral"],
            "--tx-out",
            f"{s['addr']}+{KEY_COIN - FEE}+1 {pid}.{ASSET}",
            "--mint",
            f"1 {pid}.{ASSET}",
            "--mint-script-file",
            str(r.script_file("v3_fail")),
            "--mint-redeemer-value",
            "0",
            "--mint-execution-units",
            ex,
            "--protocol-params-file",
            ppf,
            "--fee",
            str(FEE),
        ],
        [s["sk"]],
    )
    case(r, "v3_always_fails_is_valid_true", tx, "reject")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--env", type=Path, default=Path("/env"))
    p.add_argument("--socket", default="/node1/node.socket")
    p.add_argument("--work", type=Path, default=Path("/tmp/v3rej"))
    p.add_argument("--pv11-timeout", type=float, default=900.0)
    args = p.parse_args()
    r = Run(args.env, args.socket, args.work)
    emit(
        "start",
        cardano_cli=r.cli("--version").stdout.strip().splitlines()[:1],
        # The commit devnet-run shipped (host-run.sh exports it; the .sh passes it in).
        revision=os.environ.get("VIBE_DEVNET_REVISION", ""),
    )
    try:
        pp = preflight(r)
        s = setup(r, pp)
        gov = governance(r, pp, s)
        v2_mint_with_drep_vote(r, pp, s, gov)
        hardfork_votes(r, s, gov)
        wait_pv11(r, args.pv11_timeout)
        pp11 = r.pparams("P3")
        pv11_cases(r, pp11, s)
    except Fail as e:
        emit("end", ok=False, error=str(e), elapsed_s=r.elapsed())
        return 1
    emit("end", ok=True, elapsed_s=r.elapsed(), tip=r.tip())
    return 0


if __name__ == "__main__":
    sys.exit(main())
