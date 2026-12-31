#!/usr/bin/env python3
"""A real 11.2.4 chain whose blocks carry transactions, and ledger snapshots along it (m7.4.25).

The m7.0.11a chain (``block_chain.py``) is forged by ``db-synthesizer``, which
forges empty blocks only, so no accepted block there changes the UTxO. This
chain is forged by a live ``cardano-node`` 11.2.4 that holds the three pools'
credentials (``--bulk-credentials-file``, the same ``[opcert, vrf, kes]``
envelopes db-synthesizer reads; cardano-node
src/Cardano/Node/Protocol/Shelley.hs:236-264 ``readLeaderCredentialsBulk``),
with no peers, while transactions are sent to its mempool over node-to-client
LocalTxSubmission (``n2c_submit.py``'s raw ``MsgSubmitTx``). The node's own
forging loop and mempool put them into blocks (ouroboros-consensus
Ouroboros/Consensus/NodeKernel.hs ``forkBlockForging``: the block holds the
mempool snapshot ticked to the slot). Runs inside the devnet-init image (the
pinned 11.2.4 release binaries plus python3; infra/devnet/Dockerfile.init),
standard library only, with no network and no image build::

    docker run --rm --network none --user "$(id -u):$(id -g)" -e HOME=/tmp \\
        -v "$PWD/infra:/infra:ro" -v "$OUT:/out" vibe-devnet-init:11.2.4 \\
        python3 /infra/devnet/scripts/tx_block_chain.py --out /out \\
        --image-id "$(docker image inspect --format '{{.Id}}' vibe-devnet-init:11.2.4)"

Steps:

1. ``cardano-testnet create-env`` with the devnet's ``conway`` profile
   (/opt/devnet/init_env.py; 500-slot epochs of 0.1 s, f = 0.05, k = 5,
   protocol version 10.0), then the producer node starts on an empty database.
2. After its first block (which carries no transaction, so the first
   snapshot is a state before every transaction), :data:`WAVES` of
   transactions built with ``cardano-cli conway transaction build-raw`` and
   ``sign`` (``apply_tx_corpus.Builder``) are sent, one wave per block: each
   wave is sent back to back and the next waits for the mempool to empty.
   The kinds: payments from the genesis UTxO, a payment spending an output of
   a transaction in the same wave (mempool chaining, so usually the same
   block), a native-script (``sig``) multi-asset mint and a later burn, a
   native-script spend, PlutusV1 (datum hash, datum in the witnesses), V2
   and V3 (inline datum) spends with collateral and validity intervals, a V3
   spend through a reference script, two ``IsValid = False`` spends of
   failing scripts (one with a collateral return and total collateral, one
   without), stake and DRep registration certificates (Conway ``reg`` with
   deposit, ``reg_drep``), a stake-and-vote delegation, a zero withdrawal and
   a payment with metadata. Any rejection stops the run with the node's
   reason (``cardano-cli transaction submit`` prints it).
3. The node keeps forging until slot :data:`END_SLOT` (three epoch
   boundaries) and every transaction's block is deeper than ``k``; a local
   chain-sync pass reads every block back and records which block carries
   which transaction (the block body's transaction ids, blake2b-256 of each
   body's bytes; ``invalid_transactions`` of the body).
4. The node is stopped (SIGINT), and ``db-analyser --store-ledger``
   (``block_chain.store_ledger``) stores the ledger after the first block,
   after the last transaction-bearing block, after the last block before
   slots :data:`CHECKPOINTS` and after the ImmutableDB's last block.

Output in ``--out``, the layout of ``block_chain.py``: ``env/`` (configuration
and genesis files; every key is removed), ``immutable/``,
``snapshot/<slot>_db-analyser``, and ``chain.json``: the blocks' slots and
numbers (and, per transaction-bearing block, its transactions), the
transactions (name, kind, id, block, ``is_valid``), the snapshots, the
devnet-init image ID (``--image-id``) and ``cardano-node --version`` without
its platform field. ``python -m vibe.tools.oracle.block_vectors --run <out>
--chain devnet-conway-tx-chain`` freezes it.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "ledger-oracle" / "scripts"))

import apply_tx_corpus as corpus  # noqa: E402
import block_chain  # noqa: E402
import n2c_submit as raw  # noqa: E402

MAGIC = corpus.MAGIC
ADA = corpus.ADA
K = 5  # shelley-genesis.json securityParam of the conway profile
END_SLOT = 1600  # epochs 0 to 3 (500-slot epochs)
CHECKPOINTS = (750, 1250)
LOCAL_CHAIN_SYNC = 5
EXUNITS = "(10000000, 100000)"

#: The ``conway`` values this script's constants assume (k = 5, f = 0.05,
#: 500-slot epochs). Checked on the environment it generates
#: (``init_env.require_env``), so a changed profile stops the run before it
#: forges anything, never a silent run with another k or f.
CONWAY_ENV = {
    "profile": "conway",
    "security_param": K,
    "active_slots_coeff": 0.05,
    "epoch_length": 500,
}


def require_conway_env(env: Path) -> None:
    """Refuse an environment that is not the ``conway`` profile's k = 5, f = 0.05."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import init_env  # noqa: PLC0415  (the tree's copy, beside this script)

    init_env.require_env(env, CONWAY_ENV, "tx_block_chain")


#: Plutus scripts as text-envelope ``cborHex``: the CBOR byte string around the
#: ``PlutusBinary`` (itself the CBOR byte string around the flat program, as
#: ``uplc.tools.flatten`` writes it and vibe.tools.oracle.utxos_phase2_vectors
#: records). V1 and V2 spending validators take datum, redeemer and context; a
#: V3 validator takes the context and must return unit.
SCRIPTS = {
    # (program 1.0.0 (lam d (lam r (lam c (con unit ())))))
    "v1-pass": ("PlutusScriptV1", "4746010000222499"),
    "v2-pass": ("PlutusScriptV2", "4746010000222499"),
    # (program 1.0.0 (lam d (lam r (lam c (error)))))
    "v2-fail": ("PlutusScriptV2", "4746010000222601"),
    # (program 1.1.0 (lam c (con unit ())))
    "v3-pass": ("PlutusScriptV3", "46450101002499"),
    # (program 1.1.0 (lam c (error)))
    "v3-fail": ("PlutusScriptV3", "46450101002601"),
}


def cli(*argv: str) -> str:
    return corpus.run("cardano-cli", "conway", *argv).stdout.strip()


# ---------------------------------------------------------------------------
# The producer node
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def producer(out: Path):
    """A peerless ``cardano-node`` forging with all three pools' credentials.

    Yields ``(node, sock, cli_env)`` once ``query tip`` answers.
    """
    env = out / "env"
    work = out / "node"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()
    creds = []
    for i in (1, 2, 3):
        pool = env / "pools-keys" / f"pool{i}"
        creds.append(
            [json.loads((pool / f).read_text()) for f in ("opcert.cert", "vrf.skey", "kes.skey")]
        )
    creds_file = work / "bulk-creds.json"
    creds_file.write_text(json.dumps(creds))
    creds_file.chmod(0o600)
    topo = work / "topology.json"
    topo.write_text(json.dumps({"localRoots": [], "publicRoots": [], "useLedgerAfterSlot": -1}))
    sock = work / "node.socket"
    log = (out / "node.log").open("w")
    node = subprocess.Popen(
        ["cardano-node", "run", "--config", str(env / "configuration.yaml"),
         "--topology", str(topo), "--database-path", str(work / "db"),
         "--socket-path", str(sock), "--host-addr", "127.0.0.1", "--port", "3901",
         "--bulk-credentials-file", str(creds_file)],
        stdout=log, stderr=subprocess.STDOUT,
    )  # fmt: skip
    try:
        cli_env = ["--testnet-magic", str(MAGIC), "--socket-path", str(sock)]
        deadline = time.time() + 300
        while time.time() < deadline:
            if node.poll() is not None:
                raise RuntimeError(f"the node exited ({node.returncode}); see node.log")
            r = corpus.run("cardano-cli", "conway", "query", "tip", *cli_env, check=False)
            if r.returncode == 0:
                break
            time.sleep(0.5)
        else:
            raise RuntimeError("the node never answered query tip")
        yield node, str(sock), cli_env
    finally:
        node.send_signal(signal.SIGINT)
        try:
            node.wait(timeout=60)
        except subprocess.TimeoutExpired:
            node.kill()
        log.close()
        creds_file.unlink(missing_ok=True)


def tip(cli_env: list[str]) -> dict:
    return json.loads(cli("query", "tip", *cli_env))


def wait_tip(cli_env: list[str], pred, what: str, timeout: float = 600) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        t = tip(cli_env)
        if pred(t):
            return t
        time.sleep(0.3)
    raise RuntimeError(f"timed out waiting for {what}; tip {tip(cli_env)}")


def mempool_size(cli_env: list[str]) -> int:
    info = json.loads(cli("query", "tx-mempool", "info", *cli_env))
    return int(info["numberOfTxs"])


# ---------------------------------------------------------------------------
# The transactions
# ---------------------------------------------------------------------------


class TxBuilder(corpus.Builder):
    """``apply_tx_corpus.Builder`` with the whole of ``build-raw``'s argument list."""

    def build_args(self, args: list[str]) -> Path:
        body = self.path("body")
        corpus.run("cardano-cli", "conway", "transaction", "build-raw", *args,
                   "--out-file", str(body))  # fmt: skip
        return body

    def file(self, name: str, content: dict) -> Path:
        p = self.tmp / name
        p.write_text(json.dumps(content))
        return p


def build_waves(out: Path, cli_env: list[str]) -> list[list[dict]]:
    """Every wave's transactions: ``{name, kind, cbor, txid}``, in submission order."""
    b = TxBuilder(out)
    env = b.env
    pp = b.tmp / "pparams.json"
    cli("query", "protocol-parameters", *cli_env, "--out-file", str(pp))

    def genesis(i: int) -> tuple[Path, str, str, int]:
        vk = env / "utxo-keys" / f"utxo{i}" / "utxo.vkey"
        sk = env / "utxo-keys" / f"utxo{i}" / "utxo.skey"
        txin = cli("genesis", "initial-txin", "--verification-key-file", str(vk),
                   "--testnet-magic", str(MAGIC))  # fmt: skip
        sg = json.loads((env / "shelley-genesis.json").read_text())
        funds = (sg.get("extraConfig") or {}).get("initialFunds", {}).get("data") or sg[
            "initialFunds"
        ]
        address = b.addr(vk)
        base16 = json.loads(cli("address", "info", "--address", address))["base16"]
        return sk, txin, address, int(funds[base16])

    a_vk, a_sk = b.keygen("alice")
    alice = b.addr(a_vk)
    bob = b.addr(b.keygen("bob")[0])
    s_vk, s_sk = b.tmp / "stake.vkey", b.tmp / "stake.skey"
    cli("stake-address", "key-gen", "--verification-key-file", str(s_vk),
        "--signing-key-file", str(s_sk))  # fmt: skip
    alice_base = cli("address", "build", "--payment-verification-key-file", str(a_vk),
                     "--stake-verification-key-file", str(s_vk), "--testnet-magic", str(MAGIC))  # fmt: skip
    stake_addr = cli("stake-address", "build", "--stake-verification-key-file", str(s_vk),
                     "--testnet-magic", str(MAGIC))  # fmt: skip
    d_vk, d_sk = b.tmp / "drep.vkey", b.tmp / "drep.skey"
    cli("governance", "drep", "key-gen", "--verification-key-file", str(d_vk),
        "--signing-key-file", str(d_sk))  # fmt: skip
    drep_hash = cli("governance", "drep", "id", "--drep-verification-key-file", str(d_vk),
                    "--output-hex")  # fmt: skip
    pool_id = cli("stake-pool", "id", "--cold-verification-key-file",
                  str(env / "pools-keys" / "pool1" / "cold.vkey"), "--output-hex")  # fmt: skip
    key_hash = cli("address", "key-hash", "--payment-verification-key-file", str(a_vk))
    native = b.file(
        "native.json", {"type": "all", "scripts": [{"type": "sig", "keyHash": key_hash}]}
    )
    policy = cli("transaction", "policyid", "--script-file", str(native))
    token = f"{policy}.{b'vibe'.hex()}"
    native_addr = cli("address", "build", "--payment-script-file", str(native),
                      "--testnet-magic", str(MAGIC))  # fmt: skip
    plutus: dict[str, tuple[Path, str]] = {}
    for name, (ty, cbor_hex) in SCRIPTS.items():
        f = b.file(f"{name}.plutus", {"type": ty, "description": "", "cborHex": cbor_hex})
        plutus[name] = (f, cli("address", "build", "--payment-script-file", str(f),
                               "--testnet-magic", str(MAGIC)))  # fmt: skip

    def tx(name: str, kind: str, args: list[str], *skeys: Path, invalid: bool = False) -> dict:
        env_ = b.sign(b.build_args(args), *skeys)
        cbor = bytes.fromhex(env_["cborHex"])
        if (cbor[raw.item_end(cbor, raw.item_end(cbor, 1))] == 0xF4) != invalid:
            raise RuntimeError(f"{name}: the IsValid flag is not {not invalid}")
        return {"name": name, "kind": kind, "cbor": env_["cborHex"], "txid": raw.txid_of(cbor)}

    now = tip(cli_env)["slot"]
    g1_sk, g1_in, g1_addr, g1_total = genesis(1)
    g2_sk, g2_in, g2_addr, g2_total = genesis(2)

    # Wave 1: the funding transaction and, in the same block, transactions
    # spending its outputs (mempool chaining) and an independent genesis spend.
    outs: list[list[str]] = []
    labels: dict[str, int] = {}

    def out_(label: str, *args: str) -> None:
        labels[label] = len(outs)
        outs.append(list(args))

    for i in range(6):
        out_(f"pay{i}", "--tx-out", f"{alice}+{100 * ADA}")
    for i in range(6):
        out_(f"coll{i}", "--tx-out", f"{alice}+{5 * ADA}")
    out_("native", "--tx-out", f"{native_addr}+{10 * ADA}")
    out_(
        "v1", "--tx-out", f"{plutus['v1-pass'][1]}+{10 * ADA}", "--tx-out-datum-embed-value", "42"
    )
    for name in ("v2-pass", "v3-pass", "v2-fail", "v3-fail"):
        out_(
            name, "--tx-out", f"{plutus[name][1]}+{10 * ADA}", "--tx-out-inline-datum-value", "42"
        )
    out_("v3-ref-target", "--tx-out", f"{plutus['v3-pass'][1]}+{10 * ADA}",
         "--tx-out-inline-datum-value", "43")  # fmt: skip
    out_("ref-script", "--tx-out", f"{alice}+{20 * ADA}",
         "--tx-out-reference-script-file", str(plutus["v3-pass"][0]))  # fmt: skip
    out_("base", "--tx-out", f"{alice_base}+{200 * ADA}")
    spent = 6 * 100 + 6 * 5 + 10 + 10 + 4 * 10 + 10 + 20 + 200
    fee = ADA
    # The embedded datum and the reference script make it a script-data transaction.
    fund_args = ["--tx-in", g1_in, "--fee", str(fee), "--protocol-params-file", str(pp)]
    for o in outs:
        fund_args += o
    fund_args += ["--tx-out", f"{g1_addr}+{g1_total - fee - spent * ADA}"]
    fund = tx("fund", "payment", fund_args, g1_sk)
    f = fund["txid"]

    def at(label: str) -> str:
        return f"{f}#{labels[label]}"

    chained = tx("chained", "payment_same_block_chained",
                 ["--tx-in", at("pay0"), "--fee", "300000",
                  "--tx-out", f"{bob}+{30 * ADA}", "--tx-out", f"{alice}+{70 * ADA - 300000}"],
                 a_sk)  # fmt: skip
    mint = tx("mint", "multi_asset_mint",
              ["--tx-in", at("pay1"), "--fee", "300000",
               "--mint", f"1000 {token}", "--mint-script-file", str(native),
               "--tx-out", f"{alice_base}+{5 * ADA}+1000 {token}",
               "--tx-out", f"{alice}+{95 * ADA - 300000}"],
              a_sk)  # fmt: skip
    g2 = tx("genesis2", "payment",
            ["--tx-in", g2_in, "--fee", "300000",
             "--tx-out", f"{bob}+{1000 * ADA}",
             "--tx-out", f"{g2_addr}+{g2_total - 300000 - 1000 * ADA}"],
            g2_sk)  # fmt: skip
    wave1 = [fund, chained, mint, g2]

    # Wave 2: script spends.
    # A Plutus transaction's validity interval is translated to POSIX time
    # through the HFC's epoch info, which ends at the forecast horizon
    # (``TimeTranslationPastHorizon`` otherwise; the safe zone is 3k/f = 300
    # slots, rounded up to an epoch boundary): stay inside it.
    hereafter = str(now + 250)

    def plutus_spend(name, kind, script, src, coll, extra, invalid=False):
        args = ["--tx-in", at(src), "--tx-in-script-file", str(plutus[script][0]), *extra,
                "--tx-in-redeemer-value", "0", "--tx-in-execution-units", EXUNITS,
                "--tx-in-collateral", at(coll), "--fee", str(ADA),
                "--tx-out", f"{alice}+{9 * ADA}", "--protocol-params-file", str(pp)]  # fmt: skip
        if invalid:
            args.insert(0, "--script-invalid")
        return tx(name, kind, args, a_sk, invalid=invalid)

    wave2 = [
        tx(
            "native_spend",
            "native_script_spend",
            [
                "--tx-in",
                at("native"),
                "--tx-in-script-file",
                str(native),
                "--fee",
                "300000",
                "--tx-out",
                f"{alice}+{10 * ADA - 300000}",
            ],
            a_sk,
        ),  # fmt: skip
        plutus_spend(
            "plutus_v1", "plutus_v1_spend", "v1-pass", "v1", "coll0", ["--tx-in-datum-value", "42"]
        ),  # fmt: skip
        plutus_spend(
            "plutus_v2",
            "plutus_v2_spend",
            "v2-pass",
            "v2-pass",
            "coll1",
            ["--tx-in-inline-datum-present", "--invalid-hereafter", hereafter],
        ),  # fmt: skip
        plutus_spend(
            "plutus_v3",
            "plutus_v3_spend",
            "v3-pass",
            "v3-pass",
            "coll2",
            [
                "--tx-in-inline-datum-present",
                "--invalid-before",
                str(now),
                "--invalid-hereafter",
                hereafter,
            ],
        ),  # fmt: skip
        tx(
            "plutus_v3_ref",
            "plutus_v3_reference_script_spend",
            [
                "--tx-in",
                at("v3-ref-target"),
                "--spending-tx-in-reference",
                at("ref-script"),
                "--spending-plutus-script-v3",
                "--spending-reference-tx-in-inline-datum-present",
                "--spending-reference-tx-in-redeemer-value",
                "0",
                "--spending-reference-tx-in-execution-units",
                EXUNITS,
                "--tx-in-collateral",
                at("coll3"),
                "--fee",
                str(ADA),
                "--tx-out",
                f"{alice}+{9 * ADA}",
                "--protocol-params-file",
                str(pp),
            ],
            a_sk,
        ),  # fmt: skip
        plutus_spend(
            "invalid_v3",
            "plutus_is_valid_false_collateral_return",
            "v3-fail",
            "v3-fail",
            "coll4",
            [
                "--tx-in-inline-datum-present",
                "--tx-out-return-collateral",
                f"{alice}+{3 * ADA}",
                "--tx-total-collateral",
                str(2 * ADA),
            ],
            invalid=True,
        ),  # fmt: skip
        plutus_spend(
            "invalid_v2",
            "plutus_is_valid_false",
            "v2-fail",
            "v2-fail",
            "coll5",
            ["--tx-in-inline-datum-present"],
            invalid=True,
        ),  # fmt: skip
    ]

    # Wave 3: certificates, and a burn of some of the minted tokens.
    reg = b.tmp / "reg.cert"
    cli("stake-address", "registration-certificate", "--stake-verification-key-file", str(s_vk),
        "--key-reg-deposit-amt", "400000", "--out-file", str(reg))  # fmt: skip
    drep_reg = b.tmp / "drep-reg.cert"
    cli("governance", "drep", "registration-certificate", "--drep-verification-key-file",
        str(d_vk), "--key-reg-deposit-amt", "1000000", "--out-file", str(drep_reg))  # fmt: skip
    mint_out = f"{mint['txid']}#0"
    wave3 = [
        tx(
            "certs",
            "stake_and_drep_registration",
            [
                "--tx-in",
                at("pay2"),
                "--fee",
                "300000",
                "--certificate-file",
                str(reg),
                "--certificate-file",
                str(drep_reg),
                "--tx-out",
                f"{alice_base}+{100 * ADA - 300000 - 1400000}",
            ],
            a_sk,
            s_sk,
            d_sk,
        ),  # fmt: skip
        tx(
            "burn",
            "multi_asset_burn_and_transfer",
            [
                "--tx-in",
                mint_out,
                "--tx-in",
                at("pay3"),
                "--fee",
                "300000",
                "--mint",
                f"-10 {token}",
                "--mint-script-file",
                str(native),
                "--tx-out",
                f"{bob}+{5 * ADA}+90 {token}",
                "--tx-out",
                f"{alice_base}+{100 * ADA - 300000}+900 {token}",
            ],
            a_sk,
        ),  # fmt: skip
    ]

    # Wave 4: stake and vote delegation (to pool 1 and the new DRep).
    deleg = b.tmp / "deleg.cert"
    cli("stake-address", "stake-and-vote-delegation-certificate", "--stake-verification-key-file",
        str(s_vk), "--stake-pool-id", pool_id, "--drep-key-hash", drep_hash,
        "--out-file", str(deleg))  # fmt: skip
    wave4 = [
        tx(
            "delegation",
            "stake_and_vote_delegation",
            [
                "--tx-in",
                at("pay4"),
                "--fee",
                "300000",
                "--certificate-file",
                str(deleg),
                "--tx-out",
                f"{alice_base}+{100 * ADA - 300000}",
            ],
            a_sk,
            s_sk,
        ),  # fmt: skip
    ]

    # Wave 5: a zero withdrawal (Conway needs the DRep delegation first) and metadata.
    meta = b.file("meta.json", {"674": {"msg": ["vibe-node m7.4.25 tx chain"]}})
    wave5 = [
        tx(
            "withdrawal",
            "zero_withdrawal",
            [
                "--tx-in",
                at("pay5"),
                "--fee",
                "300000",
                "--withdrawal",
                f"{stake_addr}+0",
                "--tx-out",
                f"{alice}+{100 * ADA - 300000}",
            ],
            a_sk,
            s_sk,
        ),  # fmt: skip
        tx(
            "metadata",
            "payment_with_metadata",
            [
                "--tx-in",
                f"{chained['txid']}#1",
                "--fee",
                "300000",
                "--metadata-json-file",
                str(meta),
                "--tx-out",
                f"{bob}+{70 * ADA - 600000}",
            ],
            a_sk,
        ),  # fmt: skip
    ]
    return [wave1, wave2, wave3, wave4, wave5]


def submit_wave(out: Path, sock: str, cli_env: list[str], wave: list[dict]) -> None:
    """Send ``wave`` back to back; on a rejection raise with the node's reason."""
    for t in wave:
        res = raw.submit_one(sock, MAGIC, bytes.fromhex(t["cbor"]))
        if res.get("outcome") != "MsgAcceptTx":
            f = out / "tmp" / "rejected.json"
            f.write_text(
                json.dumps({"type": "Tx ConwayEra", "description": "", "cborHex": t["cbor"]})
            )
            r = corpus.run("cardano-cli", "conway", "transaction", "submit", "--tx-file", str(f),
                           *cli_env, check=False)  # fmt: skip
            raise RuntimeError(f"{t['name']} rejected: {res}\n{r.stdout}\n{r.stderr}")
        print(f"accepted {t['name']} {t['txid']}", flush=True)


# ---------------------------------------------------------------------------
# Reading the chain back
# ---------------------------------------------------------------------------


def _arg(b: bytes, i: int) -> tuple[int, int]:
    """A definite head's argument and the offset after it."""
    ai = b[i] & 31
    if ai < 24:
        return ai, i + 1
    size = 1 << (ai - 24)
    return int.from_bytes(b[i + 1 : i + 1 + size], "big"), i + 1 + size


def _items(b: bytes, i: int) -> list[tuple[int, int]]:
    """The ``(start, end)`` of each item of the array or map at ``i`` (keys and values)."""
    major, ai = b[i] >> 5, b[i] & 31
    out = []
    if ai == 31:
        j = i + 1
        while b[j] != 0xFF:
            e = raw.item_end(b, j)
            out.append((j, e))
            j = e
        return out
    n, j = _arg(b, i)
    for _ in range(n * (2 if major == 5 else 1)):
        e = raw.item_end(b, j)
        out.append((j, e))
        j = e
    return out


def block_txs(block: bytes) -> tuple[int, int, list[str], list[int]]:
    """``(slot, block_no, tx ids, invalid indices)`` of ``[era, [header, bodies, wits, aux, invalid]]``."""
    _era, inner = _items(block, 0)
    header, bodies, _wits, _aux, invalid = _items(block, inner[0])
    hb = _items(block, header[0])[0]
    block_no_at, slot_at = _items(block, hb[0])[:2]
    block_no = _arg(block, block_no_at[0])[0]
    slot = _arg(block, slot_at[0])[0]
    txids = [
        hashlib.blake2b(block[s:e], digest_size=32).hexdigest()
        for s, e in _items(block, bodies[0])
    ]
    bad = [_arg(block, s)[0] for s, _e in _items(block, invalid[0])]
    return slot, block_no, txids, bad


def read_chain(sock: str) -> list[tuple[int, int, list[str], list[int]]]:
    """Every block's slot, number, transaction ids and invalid indices: local chain-sync from Origin."""
    blocks = []
    bearer = raw.Bearer(sock)
    try:
        bearer.send(raw.HANDSHAKE, raw.msg_propose_versions(MAGIC))
        bearer.recv(raw.HANDSHAKE)
        bearer.send(LOCAL_CHAIN_SYNC, b"\x82\x04\x9f\x80\xff")  # MsgFindIntersect [Origin]
        bearer.recv(LOCAL_CHAIN_SYNC)
        while True:
            bearer.send(LOCAL_CHAIN_SYNC, b"\x81\x00")  # MsgRequestNext
            msg = bearer.recv(LOCAL_CHAIN_SYNC)
            if msg == b"\x81\x01":  # MsgAwaitReply: at the tip
                return blocks
            if msg.startswith(b"\x83\x02"):  # MsgRollForward [2, tag24 block, tip]
                payload = msg[2 : raw.item_end(msg, 2)]
                size, i = _arg(payload, 2)
                blocks.append(block_txs(payload[i : i + size]))
            elif msg.startswith(b"\x83\x03"):  # MsgRollBackward
                continue
            else:
                raise RuntimeError(f"unexpected chain-sync reply {msg[:32].hex()}")
    finally:
        bearer.close()


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------


def node_version() -> str:
    """``cardano-node --version`` without its platform field (``- <os>-<arch> -``)."""
    v = corpus.run("cardano-node", "--version").stdout.strip()
    return re.sub(r" - [a-z0-9_]+-[a-z0-9_]+ - ", " - ", v).replace("\n", " ")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--image-id", required=True, help="the devnet-init image's ID (sha256:...)")
    args = p.parse_args()
    out: Path = args.out
    env = out / "env"
    env.mkdir(parents=True, exist_ok=True)
    corpus.run("python3", "/opt/devnet/init_env.py", "--profile", "conway", "--out", str(env))
    require_conway_env(env)
    config = env / "configuration.yaml"
    chain_db = out / "chain-db"
    try:
        with producer(out) as (_node, sock, cli_env):
            first = wait_tip(cli_env, lambda t: t.get("block") is not None, "the first block")
            print(f"first block at slot {first['slot']}", flush=True)
            waves = build_waves(out, cli_env)
            for n, wave in enumerate(waves, 1):
                submit_wave(out, sock, cli_env, wave)
                deadline = time.time() + 120
                while mempool_size(cli_env) and time.time() < deadline:
                    time.sleep(0.2)
                if mempool_size(cli_env):
                    raise RuntimeError(f"wave {n} never left the mempool")
                print(f"wave {n} forged; tip {tip(cli_env)}", flush=True)
            chain = read_chain(sock)
            where = {txid: (blk, bad) for blk in chain for txid in blk[2] for bad in [blk[3]]}
            last_tx_block = max(where[t["txid"]][0][1] for w in waves for t in w)
            wait_tip(cli_env, lambda t: t["slot"] >= END_SLOT and t["block"] > last_tx_block + K + 2,
                     f"slot {END_SLOT}")  # fmt: skip
            chain = read_chain(sock)
        # The node is stopped; its ImmutableDB is the frozen chain.
        shutil.rmtree(chain_db, ignore_errors=True)
        shutil.copytree(out / "node" / "db", chain_db)
        for sub in ("volatile", "ledger", "lsm"):
            shutil.rmtree(chain_db / sub, ignore_errors=True)
        listing = block_chain.run("db-analyser", "--db", str(chain_db), "--config", str(config),
                                  "--show-slot-block-no")  # fmt: skip
        blocks = sorted(
            (int(s), int(b)) for b, s in re.findall(r"BlockNo (\d+)\tSlotNo (\d+)", listing)
        )
        by_slot = {c[0]: c for c in chain}
        txs_of = {}
        for s, bno in blocks:
            if s not in by_slot or by_slot[s][1] != bno:
                raise RuntimeError(f"block {bno} at slot {s} is not on the chain read back")
            txs_of[s] = by_slot[s][2:]
        txs = []
        for w, wave in enumerate(waves, 1):
            for t in wave:
                (slot,) = [s for s, (ids, _bad) in txs_of.items() if t["txid"] in ids]
                ids, bad = txs_of[slot]
                ix = ids.index(t["txid"])
                txs.append({"name": t["name"], "kind": t["kind"], "txid": t["txid"], "wave": w,
                            "slot": slot, "block_no": dict(blocks)[slot], "index": ix,
                            "is_valid": ix not in bad})  # fmt: skip
        if blocks[0][0] in {t["slot"] for t in txs}:
            raise RuntimeError("the first block carries a transaction")
        slots = [s for s, _ in blocks]
        stops = [slots[0], max(t["slot"] for t in txs)]
        for c in CHECKPOINTS:
            before = [s for s in slots if s <= c]
            if before and before[-1] > stops[-1]:
                stops.append(before[-1])
        if slots[-1] > stops[-1]:
            stops.append(slots[-1])
        (out / "snapshot").mkdir(exist_ok=True)
        snapshots = [
            {"slot": s, "snapshot": block_chain.store_ledger(chain_db, config, s, out)}
            for s in stops
        ]
        shutil.rmtree(out / "immutable", ignore_errors=True)
        shutil.copytree(chain_db / "immutable", out / "immutable")
        names = {}
        for t in txs:
            names.setdefault(t["slot"], []).append(t["name"])
        meta = {
            "script": "infra/devnet/scripts/tx_block_chain.py",
            "devnet_init_image_id": args.image_id,
            "cardano_node_version": node_version(),
            "end_slot": END_SLOT,
            "blocks": [
                {"slot": s, "block_no": b, **({"txs": names[s]} if s in names else {})}
                for s, b in blocks
            ],
            "transactions": txs,
            "snapshots": snapshots,
        }
        (out / "chain.json").write_text(json.dumps(meta, indent=2) + "\n")
        print(json.dumps({"blocks": len(blocks), "txs": len(txs), "snapshots": snapshots}))
    finally:
        shutil.rmtree(chain_db, ignore_errors=True)
        shutil.rmtree(out / "node", ignore_errors=True)
        shutil.rmtree(out / "tmp", ignore_errors=True)
        # create-env keeps every key in a subdirectory of env/; only the top-level
        # genesis and configuration files stay.
        for d in env.iterdir():
            if d.is_dir():
                shutil.rmtree(d)
        os.system(f"chmod -R a+rX {out}")  # noqa: S605 - readable for the copy back
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
