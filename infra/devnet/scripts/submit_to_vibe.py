#!/usr/bin/env python3
"""The same transactions to vibe-node and to a Haskell node over node-to-client (M7.8.9).

Runs in the ``tx-submit`` service (docker-compose.yml, profile ``submit``): the
devnet-init image, so python3 (standard library only, Debian's 3.13) and
cardano-cli 11.2.4, with the env volume and every node's socket volume
read-only under ``/sockets/<service>/node.socket``. Started by
``battery_steps/submit_to_vibe.sh`` (``check``) and
``battery_steps/sync_measure.sh`` (``load``, ``tips``).

Commands
--------

``check``: the M7.8.9 live differential. Builds a fixed set of Conway
transactions from one of the devnet's funded genesis keys
(``utxo-keys/utxo<N>``, ``--key``, default 3: ``tx_load.py`` pays from 1 and
2), sends each one as raw ``MsgSubmitTx`` bytes to the Haskell node and then to
vibe (``n2c_submit.submit_one``: one fresh connection per transaction,
handshake at ``NodeToClientV_23``), and after each asks both nodes' mempools
``MsgGetSizes`` and ``MsgHasTx`` over LocalTxMonitor. One ``SUBMIT {...}`` line
per transaction, then ``SUBMIT-SUMMARY {...}``.

The Haskell node is the oracle, and only an answer counts: ``MsgAcceptTx``,
``MsgRejectTx`` or the connection closed (a decoder failure). A transport
failure (``error``, ``timeout``, ``unexpected``, ``handshake_refused``, no
outcome) is no answer. Per case:

* the Haskell node gave no answer, or its LocalTxMonitor after the submission
  failed: the case is **void**, whatever vibe did (the same failure on both
  sides is not agreement);
* otherwise it is a **mismatch** if vibe's verdict is not Haskell's (a vibe
  transport failure included), a ``MsgRejectTx`` carries other ``ApplyTxErr``
  bytes, or vibe's mempool after the submission (``MsgReplyGetSizes``
  capacity, size and count, and ``MsgReplyHasTx``) is not Haskell's (a vibe
  LocalTxMonitor failure included).

Exit 1 (``fail``) if any case is a mismatch, else 2 (``void``) if any case is
void, else 0 (``pass``): the battery's order, the worse wins. Two mempool
snapshots that name different slots (a block reached one node first) are
asked again, up to ``--retries`` times, before they are compared.

The cases, in order (each spends its own output of ``fanout`` unless said):

=====================  ================================================  ===========================
case                   what                                              Haskell, expected
=====================  ================================================  ===========================
fanout                 the key's largest UTxO into 16 outputs of 20 ada  MsgAcceptTx
valid                  a payment                                         MsgAcceptTx
valid-chained          spends ``valid``'s change (in the mempool)        MsgAcceptTx
sig-63                 the vkey witness's signature one byte short       closes (decoder)
sig-65                 the signature one byte long                       closes (decoder)
sig-flip               the signature's last byte flipped (64 bytes)      MsgRejectTx (UTXOW)
vkey-31                the witness's vkey one byte short                 closes (decoder)
dup-witness            the vkey witness twice in the witness set         decoder or ledger
trailing-bytes         one byte after the transaction, inside tag 24     closes (decoder)
expired-ttl            ``--invalid-hereafter`` 100 slots before the tip  MsgRejectTx (UTXO)
wrong-network          pays to the key's mainnet address                 MsgRejectTx (UTXO)
double-spend           spends ``valid``'s input again                    MsgRejectTx (UTXO)
resubmit               ``valid`` again, the same bytes                   MsgRejectTx
unregistered-drep      a stake registration and a vote delegation to a   MsgRejectTx (DELEG,
                       DRep key hash nobody registered (EPOCH-M1)        DelegateeDRepNotRegistered)
valid-after            a payment, after every refusal                    MsgAcceptTx
=====================  ================================================  ===========================

The expectations are documentation; the verdict is agreement with the Haskell
node, whatever it answers. A pair of rejections whose bytes differ while
either node's mempool moved to another slot (``MsgAcquired`` before and after,
on both nodes) is sent again, up to ``--retries`` times: a rejection changes
no mempool, and ``expired-ttl``'s ``ApplyTxErr`` names the mempool's slot.

``load``: a payment chain from ``--key`` at ``--rate`` a second for
``--duration`` seconds, each payment sent to the Haskell node and the same
bytes to vibe (a worker thread, so a slow vibe never slows the Haskell side).
One ``LOAD {...}`` line per payment, then ``LOAD-SUMMARY {...}``.

``tips``: every ``--interval`` seconds each node's tip over N2N chain-sync
(``probe_tip.tip_of``) and, every ``--monitor-every`` polls, its mempool sizes
over LocalTxMonitor: one ``TIP {...}`` line per poll, for ``--duration``
seconds.

Wire formats: ``n2c_submit.py`` (handshake, LocalTxSubmission, the HFC
``GenTx`` at ``CardanoNodeToClientVersion19``). LocalTxMonitor is mini-protocol
9 (cardano-diffusion/lib/Cardano/Network/NodeToClient.hs:132-133); its
messages ``MsgAcquire [1]``, ``MsgAcquired [2, slot]``, ``MsgRelease [3]``,
``MsgHasTx [7, txid]``, ``MsgReplyHasTx [8, bool]``, ``MsgGetSizes [9]``,
``MsgReplyGetSizes [10, [capacity, size, count]]`` and ``MsgDone [0]``
(ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/LocalTxMonitor/Codec.hs:64-101);
the ``txid`` is the HFC ``GenTxId``, ``[6, bytes .size 32]`` for Conway (the
golden ``GenTxId_Conway`` of ouroboros-consensus-cardano at
CardanoNodeToClientVersion19 starts ``82 06 58 20``). No key or key path is
printed; generated keys stay in a temporary directory that is removed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

#: The ledger-oracle scripts (n2c_submit, apply_tx_corpus) and this directory's
#: probe scripts: mounted at /opt in the tx-submit service, beside us in the tree.
_HERE = Path(__file__).resolve().parent
for _p in (
    "/opt/ledger-oracle",
    str(_HERE.parents[1] / "ledger-oracle" / "scripts"),
    str(_HERE),
):
    if Path(_p, "n2c_submit.py").is_file() or Path(_p, "probe_tip.py").is_file():
        if _p not in sys.path:
            sys.path.insert(0, _p)

import n2c_submit as n2c  # noqa: E402
import probe_tip  # noqa: E402
from probe_header_pv import dec  # noqa: E402

ADA = 1_000_000
FEE = 500_000
LOCAL_TX_MONITOR = 9
SOCKETS = Path("/sockets")
ENV = Path("/env")

#: The DRep of ``unregistered-drep``: a key hash no certificate registers.
UNREGISTERED_DREP = hashlib.blake2b(
    b"vibe-node m7.8.9 unregistered drep", digest_size=28
).hexdigest()

CASES = (
    "fanout",
    "valid",
    "valid-chained",
    "sig-63",
    "sig-65",
    "sig-flip",
    "vkey-31",
    "dup-witness",
    "trailing-bytes",
    "expired-ttl",
    "wrong-network",
    "double-spend",
    "resubmit",
    "unregistered-drep",
    "valid-after",
)
FANOUT = 16


def emit(kind: str, row: dict) -> None:
    print(f"{kind} " + json.dumps(row, sort_keys=True, separators=(",", ":")), flush=True)


# ---------------------------------------------------------------------------
# transaction mutations (byte level; the witness layout is cardano-cli's)
# ---------------------------------------------------------------------------


def _witness_at(tx: bytes, vkey: bytes) -> int:
    """Offset of the vkey witness ``[vkey, signature]`` for ``vkey`` in ``tx``.

    A vkey witness is ``82 5820 <32-byte vkey> 5840 <64-byte signature>``
    (``WitVKey``, cardano-ledger-core Cardano/Ledger/Keys/WitVKey.hs).
    """
    at = tx.find(b"\x82\x58\x20" + vkey + b"\x58\x40")
    if at < 0:
        raise ValueError("no vkey witness for that key")
    return at


def mutate(tx: bytes, vkey: bytes, how: str) -> bytes:
    """``tx`` with its witness for ``vkey`` changed (``how``), or a byte appended."""
    if how == "trailing":
        return tx + b"\x00"
    w = _witness_at(tx, vkey)
    key_at, sig_at = w + 3, w + 3 + 32 + 2
    sig = tx[sig_at : sig_at + 64]
    end = sig_at + 64
    if how == "sig-63":
        return tx[: sig_at - 2] + b"\x58\x3f" + sig[:63] + tx[end:]
    if how == "sig-65":
        return tx[: sig_at - 2] + b"\x58\x41" + sig + b"\x00" + tx[end:]
    if how == "sig-flip":
        return tx[: end - 1] + bytes([sig[-1] ^ 0x01]) + tx[end:]
    if how == "vkey-31":
        return tx[: key_at - 2] + b"\x58\x1f" + vkey[:31] + tx[key_at + 32 :]
    if how == "dup-witness":
        return duplicate_witness(tx, w)
    raise ValueError(how)


def duplicate_witness(tx: bytes, w: int) -> bytes:
    """``tx`` with the vkey witness at ``w`` listed twice in its witness set.

    The witness set is the map after the body; key 0 holds the vkey witnesses,
    an array (in Conway, optionally behind tag 258). Only that array's count
    and contents change, so every other byte stays as it was.
    """
    if tx[0] != 0x84:
        raise ValueError("not a 4-element transaction")
    wits = n2c.item_end(tx, 1)
    ib = tx[wits]
    if ib >> 5 != 5 or ib & 31 >= 24:
        raise ValueError("witness set is not a small definite map")
    i = wits + 1
    for _ in range(ib & 31):
        key_at = i
        val = n2c.item_end(tx, key_at)
        nxt = n2c.item_end(tx, val)
        if tx[key_at] == 0x00:
            arr = val + 3 if tx[val : val + 3] == b"\xd9\x01\x02" else val
            head = tx[arr]
            if head >> 5 != 4 or head & 31 >= 23:
                raise ValueError("vkey witnesses are not a small definite array")
            if not arr < w < nxt:
                raise ValueError("the witness is not in key 0's array")
            one = tx[w : n2c.item_end(tx, w)]
            return tx[:arr] + bytes([head + 1]) + tx[arr + 1 : nxt] + one + tx[nxt:]
        i = nxt
    raise ValueError("no vkey witnesses (key 0)")


# ---------------------------------------------------------------------------
# node-to-client: LocalTxMonitor
# ---------------------------------------------------------------------------


def _handshake(b: n2c.Bearer, magic: int) -> bytes | None:
    b.send(n2c.HANDSHAKE, n2c.msg_propose_versions(magic))
    hs = b.recv(n2c.HANDSHAKE)
    return None if hs.startswith(b"\x83\x01" + n2c._head(0, n2c.N2C_V23)) else hs


def _gentxid(txid: str) -> bytes:
    """The HFC ``GenTxId`` of a Conway transaction: ``[6, bytes .size 32]``."""
    return b"\x82\x06\x58\x20" + bytes.fromhex(txid)


def monitor(sock: str, magic: int, txids: list[str] = ()) -> dict:  # type: ignore[assignment]
    """Acquire a mempool snapshot; its slot, sizes and ``MsgHasTx`` per txid."""
    try:
        b = n2c.Bearer(sock)
    except OSError as exc:
        return {"error": f"connect: {exc}"}
    try:
        refused = _handshake(b, magic)
        if refused is not None:
            return {"error": "handshake refused", "handshake_hex": refused.hex()}
        b.send(LOCAL_TX_MONITOR, b"\x81\x01")
        acquired = dec(b.recv(LOCAL_TX_MONITOR))[0]
        b.send(LOCAL_TX_MONITOR, b"\x81\x09")
        sizes_raw = b.recv(LOCAL_TX_MONITOR)
        sizes = dec(sizes_raw)[0]
        has = {}
        for t in txids:
            b.send(LOCAL_TX_MONITOR, b"\x82\x07" + _gentxid(t))
            has[t] = dec(b.recv(LOCAL_TX_MONITOR))[0][1]
        b.send(LOCAL_TX_MONITOR, b"\x81\x03")
        b.send(LOCAL_TX_MONITOR, b"\x81\x00")
        cap, size, count = sizes[1]
        return {
            "slot": acquired[1],
            "capacity": cap,
            "size": size,
            "count": count,
            "sizes_hex": sizes_raw.hex(),
            "has": has,
        }
    except (n2c.Closed, OSError, RuntimeError, ValueError, IndexError, TypeError) as exc:
        return {"error": f"{type(exc).__name__}: {exc}"[:300]}
    finally:
        b.close()


def submit(sock: str, magic: int, tx: bytes) -> dict:
    """``n2c_submit.submit_one``, with a connect or transport failure as an outcome.

    ``n2c.Closed`` is caught too: ``submit_one`` turns a close after
    ``MsgSubmitTx`` into ``connection_closed`` itself, so one that escapes is
    a close during the handshake, a transport failure (no answer), not a crash
    of the whole step.
    """
    try:
        res = n2c.submit_one(sock, magic, tx)
    except (n2c.Closed, OSError, RuntimeError, ValueError, IndexError) as exc:
        return {"outcome": "error", "error": f"{type(exc).__name__}: {exc}"[:300]}
    res.pop("sent_hex", None)
    res.pop("handshake_hex", None)
    return res


#: The outcomes that are a node's answer to ``MsgSubmitTx``; anything else
#: (``error``, ``timeout``, ``unexpected``, ``handshake_refused``) is a
#: transport failure, no answer.
ANSWERS = ("MsgAcceptTx", "MsgRejectTx", "connection_closed")


def verdict(res: dict) -> str:
    """The comparable part of an answer: the outcome, and a reject's bytes."""
    if res.get("outcome") == "MsgRejectTx":
        return "MsgRejectTx:" + res.get("reason_hex", "")
    return str(res.get("outcome"))


def answered(res: dict) -> bool:
    """The node answered: accepted, rejected or closed the connection."""
    return res.get("outcome") in ANSWERS


def settled(*snaps: dict) -> bool:
    """Every snapshot answered and all name one slot."""
    slots = {s.get("slot") for s in snaps}
    return len(slots) == 1 and None not in slots


# ---------------------------------------------------------------------------
# cardano-cli
# ---------------------------------------------------------------------------


class CliError(RuntimeError):
    pass


class Cli:
    """``cardano-cli conway`` against one node socket; files under ``tmp``."""

    def __init__(self, sock: str, magic: int, tmp: Path) -> None:
        self.sock, self.magic, self.tmp, self.n = sock, magic, tmp, 0

    def run(self, *argv: str) -> str:
        env = dict(os.environ, CARDANO_NODE_SOCKET_PATH=self.sock)
        r = subprocess.run(
            ["cardano-cli", "conway", *argv], capture_output=True, text=True, env=env, check=False
        )
        if r.returncode != 0:
            raise CliError(f"{' '.join(argv[:2])} ({r.returncode}): {r.stderr.strip()[:400]}")
        return r.stdout

    def path(self, suffix: str) -> Path:
        self.n += 1
        return self.tmp / f"{self.n:06d}.{suffix}"

    def net(self) -> list[str]:
        return ["--testnet-magic", str(self.magic)]

    def tip(self) -> dict:
        return json.loads(self.run("query", "tip", *self.net()))

    def pparams(self) -> dict:
        f = self.path("pparams.json")
        self.run("query", "protocol-parameters", *self.net(), "--out-file", str(f))
        return json.loads(f.read_text())

    def address(self, vkey: Path, *, mainnet: bool = False) -> str:
        net = ["--mainnet"] if mainnet else self.net()
        return self.run(
            "address", "build", "--payment-verification-key-file", str(vkey), *net
        ).strip()

    def utxo(self, address: str) -> dict[str, int]:
        f = self.path("utxo.json")
        self.run(
            "query",
            "utxo",
            "--address",
            address,
            "--output-json",
            "--out-file",
            str(f),
            *self.net(),
        )
        return {k: int(v["value"]["lovelace"]) for k, v in json.loads(f.read_text()).items()}

    def build(
        self,
        ins: list[str],
        outs: list[tuple[str, int]],
        fee: int = FEE,
        *,
        hereafter: int | None = None,
        certs: list[Path] = (),  # type: ignore[assignment]
    ) -> Path:
        body = self.path("body")
        argv = ["transaction", "build-raw", "--fee", str(fee)]
        for i in ins:
            argv += ["--tx-in", i]
        for a, v in outs:
            argv += ["--tx-out", f"{a}+{v}"]
        if hereafter is not None:
            argv += ["--invalid-hereafter", str(hereafter)]
        for c in certs:
            argv += ["--certificate-file", str(c)]
        self.run(*argv, "--out-file", str(body))
        return body

    def sign(self, body: Path, *skeys: Path) -> bytes:
        tx = self.path("tx")
        argv = ["transaction", "sign", "--tx-body-file", str(body)]
        for sk in skeys:
            argv += ["--signing-key-file", str(sk)]
        self.run(*argv, *self.net(), "--out-file", str(tx))
        return bytes.fromhex(json.loads(tx.read_text())["cborHex"])

    def stake_keys(self) -> tuple[Path, Path]:
        vk, sk = self.path("stake.vkey"), self.path("stake.skey")
        self.run(
            "stake-address",
            "key-gen",
            "--verification-key-file",
            str(vk),
            "--signing-key-file",
            str(sk),
        )
        return vk, sk

    def stake_registration(self, vk: Path, deposit: int) -> Path:
        f = self.path("reg.cert")
        self.run(
            "stake-address", "registration-certificate", "--stake-verification-key-file", str(vk),
            "--key-reg-deposit-amt", str(deposit), "--out-file", str(f),
        )  # fmt: skip
        return f

    def vote_delegation(self, vk: Path, drep_key_hash: str) -> Path:
        f = self.path("vote.cert")
        self.run(
            "stake-address", "vote-delegation-certificate", "--stake-verification-key-file", str(vk),
            "--drep-key-hash", drep_key_hash, "--out-file", str(f),
        )  # fmt: skip
        return f


class Key:
    """A funded genesis key of the env: ``utxo-keys/utxo<n>``."""

    def __init__(self, cli: Cli, n: int) -> None:
        d = ENV / "utxo-keys" / f"utxo{n}"
        self.vkey, self.skey = d / "utxo.vkey", d / "utxo.skey"
        self.raw = bytes.fromhex(json.loads(self.vkey.read_text())["cborHex"])[2:]
        self.address = cli.address(self.vkey)
        self.mainnet = cli.address(self.vkey, mainnet=True)

    def largest(self, cli: Cli) -> tuple[str, int]:
        utxo = cli.utxo(self.address)
        if not utxo:
            raise CliError("the key holds no UTxO")
        return max(utxo.items(), key=lambda kv: (kv[1], kv[0]))


# ---------------------------------------------------------------------------
# check
# ---------------------------------------------------------------------------


def build_cases(cli: Cli, key: Key, cases: tuple[str, ...]) -> list[dict]:
    """The transactions of ``cases``, in order; each ``{"case", "tx", "base"}``."""
    txin, total = key.largest(cli)
    me = key.address
    fanout = cli.sign(
        cli.build([txin], [(me, total - FANOUT * 20 * ADA - FEE)] + [(me, 20 * ADA)] * FANOUT),
        key.skey,
    )
    fid = n2c.txid_of(fanout)
    free = iter(f"{fid}#{j}" for j in range(1, FANOUT + 1))

    def pay(
        src: str, value: int = 20 * ADA, *, to: str = me, hereafter: int | None = None
    ) -> bytes:
        return cli.sign(
            cli.build([src], [(me, value - 5 * ADA - FEE), (to, 5 * ADA)], hereafter=hereafter),
            key.skey,
        )

    valid_in = next(free)
    valid = pay(valid_in)
    vid = n2c.txid_of(valid)
    tip = cli.tip()["slot"]
    out: dict[str, bytes] = {"fanout": fanout, "valid": valid}
    out["valid-chained"] = pay(f"{vid}#0", 20 * ADA - 5 * ADA - FEE)
    for how in ("sig-63", "sig-65", "sig-flip", "vkey-31", "dup-witness"):
        out[how] = mutate(pay(next(free)), key.raw, how)
    out["trailing-bytes"] = mutate(pay(next(free)), key.raw, "trailing")
    out["expired-ttl"] = pay(next(free), hereafter=max(0, tip - 100))
    out["wrong-network"] = pay(next(free), to=key.mainnet)
    out["double-spend"] = cli.sign(
        cli.build([valid_in], [(me, 20 * ADA - 2 * FEE)], 2 * FEE), key.skey
    )
    out["resubmit"] = valid
    if "unregistered-drep" in cases:
        deposit = int(cli.pparams()["stakeAddressDeposit"])
        svk, ssk = cli.stake_keys()
        certs = [cli.stake_registration(svk, deposit), cli.vote_delegation(svk, UNREGISTERED_DREP)]
        body = cli.build([next(free)], [(me, 20 * ADA - FEE - deposit)], certs=certs)
        out["unregistered-drep"] = cli.sign(body, key.skey, ssk)
    out["valid-after"] = pay(next(free))
    return [{"case": c, "tx": out[c]} for c in cases]


def judge(h_sock: str, v_sock: str, magic: int, tx: bytes, retries: int) -> dict:
    """Send ``tx`` to the Haskell node, then to vibe; again while a reject races a tip."""
    try:
        txid = n2c.txid_of(tx)
    except (ValueError, IndexError):
        txid = None
    ids = [txid] if txid else []
    attempts = []
    for _ in range(max(1, retries)):
        hb, vb = monitor(h_sock, magic), monitor(v_sock, magic)
        h, v = submit(h_sock, magic, tx), submit(v_sock, magic, tx)
        ha, va = monitor(h_sock, magic, ids), monitor(v_sock, magic, ids)
        attempts.append(
            {
                "haskell": h,
                "vibe": v,
                "slots": [hb.get("slot"), ha.get("slot"), vb.get("slot"), va.get("slot")],
            }
        )
        same = verdict(h) == verdict(v)
        both_rejected = h.get("outcome") == v.get("outcome") == "MsgRejectTx"
        if same or not both_rejected or settled(hb, ha, vb, va):
            break
    last = attempts[-1]
    # A block between the two monitors moves one mempool first: ask both again
    # while the snapshots differ and name different slots.
    polls = 1
    while not _mempool_match(ha, va) and not settled(ha, va) and polls < max(1, retries):
        ha, va = monitor(h_sock, magic, ids), monitor(v_sock, magic, ids)
        polls += 1
    h_ok, h_mem_ok = answered(last["haskell"]), "error" not in ha
    void_reason = None
    if not h_ok:
        void_reason = "haskell: no answer to MsgSubmitTx"
    elif not h_mem_ok:
        void_reason = "haskell: LocalTxMonitor failed"
    return {
        "txid": txid,
        "haskell": last["haskell"],
        "vibe": last["vibe"],
        # The oracle did not answer: nothing to compare vibe with.
        "void": void_reason is not None,
        "void_reason": void_reason,
        "verdict_match": h_ok and verdict(last["haskell"]) == verdict(last["vibe"]),
        "attempts": len(attempts),
        "slots": last["slots"],
        "haskell_mempool": ha,
        "vibe_mempool": va,
        "mempool_polls": polls,
        "mempool_match": _mempool_match(ha, va),
    }


def _mempool_match(h: dict, v: dict) -> bool:
    keys = ("capacity", "size", "count", "has")
    return "error" not in h and "error" not in v and all(h.get(k) == v.get(k) for k in keys)


def summarise(rows: list[dict], haskell: str, vibe: str) -> dict:
    """The step's summary: ``fail`` if a judged case differs, else ``void`` if a
    case had no Haskell answer, else ``pass``.
    """
    void = [r["case"] for r in rows if r["void"]]
    judged = [r for r in rows if not r["void"]]
    bad = [r["case"] for r in judged if not r["verdict_match"]]
    mem = [r["case"] for r in judged if not r["mempool_match"]]
    if bad or mem:
        result = "fail"
        parts = [f"verdicts differ on {', '.join(bad)}"] if bad else []
        parts += [f"mempools differ on {', '.join(mem)}"] if mem else []
        reason = f"{len(rows)} transactions against {haskell}: " + "; ".join(parts)
        if void:
            reason += f"; no {haskell} answer (void) on {', '.join(void)}"
    elif void:
        result = "void"
        reason = f"{haskell} gave no answer on {len(void)} of {len(rows)}: {', '.join(void)}"
    else:
        result = "pass"
        reason = (
            f"{len(rows)} transactions: every verdict, every rejection's bytes "
            f"and every mempool answer are {haskell}'s"
        )
    return {
        "verdict": result,
        "reason": reason,
        "cases": len(rows),
        "verdict_mismatches": bad,
        "mempool_mismatches": mem,
        "void_cases": void,
        "haskell": haskell,
        "vibe": vibe,
        "table": [
            {
                "case": r["case"],
                "haskell": verdict(r["haskell"])[:80],
                "vibe": verdict(r["vibe"])[:80],
                "match": None if r["void"] else r["verdict_match"],
                "mempool_match": None if r["void"] else r["mempool_match"],
            }
            for r in rows
        ],
    }


#: ``summarise``'s verdict as the exit code (the battery's 0 pass, 1 fail, 2 void).
EXIT = {"pass": 0, "fail": 1, "void": 2}


def wait_synced(h_svc: str, v_svc: str, magic: int, timeout: float) -> dict:
    """Until vibe's tip over N2N is the Haskell node's (both on port 3001)."""
    deadline = time.monotonic() + timeout
    last: dict = {}
    while True:
        a = probe_tip.tip_of(h_svc, 3001, magic)
        b = probe_tip.tip_of(v_svc, 3001, magic)
        last = {"haskell": a, "vibe": b}
        if a.get("hash") and a.get("hash") == b.get("hash"):
            return {"synced": True, **last}
        if time.monotonic() >= deadline:
            return {"synced": False, **last}
        time.sleep(1)


def cmd_check(args: argparse.Namespace) -> int:
    magic = json.loads((ENV / "devnet.json").read_text())["testnet_magic"]
    h_sock = str(SOCKETS / args.haskell / "node.socket")
    v_sock = str(SOCKETS / args.vibe / "node.socket")
    cases = tuple(c for c in CASES if args.cases == "all" or c in args.cases.split(","))
    unknown = set(args.cases.split(",")) - set(CASES) - {"all"}
    if unknown:
        emit("SUBMIT-SUMMARY", {"verdict": "void", "reason": f"unknown cases: {sorted(unknown)}"})
        return 2
    sync = wait_synced(args.haskell, args.vibe, magic, args.sync_timeout)
    emit("SUBMIT-SYNC", sync)
    if not sync["synced"]:
        emit(
            "SUBMIT-SUMMARY",
            {
                "verdict": "void",
                "reason": f"{args.vibe} did not reach {args.haskell}'s tip in {args.sync_timeout:.0f} s",
            },
        )
        return 2
    with tempfile.TemporaryDirectory(prefix="submit-") as tmp:
        cli = Cli(h_sock, magic, Path(tmp))
        try:
            key = Key(cli, args.key)
            plan = build_cases(cli, key, cases)
        except (CliError, OSError, ValueError) as exc:
            emit(
                "SUBMIT-SUMMARY",
                {"verdict": "fail", "reason": f"building the transactions: {exc}"[:500]},
            )
            return 1
    rows = []
    for n, p in enumerate(plan):
        row = {
            "n": n,
            "case": p["case"],
            "tx_hex": p["tx"].hex(),
            **judge(h_sock, v_sock, magic, p["tx"], args.retries),
        }
        emit("SUBMIT", row)
        rows.append(row)
    summary = summarise(rows, args.haskell, args.vibe)
    emit("SUBMIT-SUMMARY", summary)
    return EXIT[summary["verdict"]]


# ---------------------------------------------------------------------------
# load and tips (sync_measure.sh)
# ---------------------------------------------------------------------------


def cmd_load(args: argparse.Namespace) -> int:
    magic = json.loads((ENV / "devnet.json").read_text())["testnet_magic"]
    h_sock = str(SOCKETS / args.haskell / "node.socket")
    v_sock = str(SOCKETS / args.vibe / "node.socket") if args.vibe else None
    n2c.ANSWER_TIMEOUT = args.answer_timeout
    counts: dict[str, Any] = {
        "submitted": 0,
        "haskell": {},
        "vibe": {},
        "vibe_dropped": 0,
        "errors": 0,
    }
    todo: queue.Queue[bytes | None] = queue.Queue(maxsize=1000)

    def bump(side: str, res: dict) -> None:
        o = res.get("outcome", "error")
        counts[side][o] = counts[side].get(o, 0) + 1

    def vibe_worker() -> None:
        while (tx := todo.get()) is not None:
            res = submit(v_sock, magic, tx)
            bump("vibe", res)
            emit(
                "LOAD-VIBE",
                {
                    "txid": n2c.txid_of(tx),
                    "outcome": res.get("outcome"),
                    "reason_hex": res.get("reason_hex", "")[:120],
                },
            )

    worker = threading.Thread(target=vibe_worker, daemon=True)
    if v_sock:
        worker.start()
    with tempfile.TemporaryDirectory(prefix="load-") as tmp:
        cli = Cli(h_sock, magic, Path(tmp))
        key = Key(cli, args.key)
        cur: tuple[str, int] | None = None
        last_ok: str | None = None
        start = time.monotonic()
        n = 0
        while time.monotonic() - start < args.duration:
            due = start + n / args.rate
            time.sleep(max(0.0, due - time.monotonic()))
            n += 1
            try:
                if cur is None:
                    if last_ok and monitor(h_sock, magic, [last_ok]).get("has", {}).get(last_ok):
                        continue  # our chain is still in the mempool: wait for it to clear
                    cur = key.largest(cli)
                txin, value = cur
                amount, fee = ADA, 300_000
                tx = cli.sign(
                    cli.build(
                        [txin], [(key.address, value - amount - fee), (key.address, amount)], fee
                    ),
                    key.skey,
                )
            except (CliError, OSError, ValueError) as exc:
                counts["errors"] += 1
                emit("LOAD", {"n": n, "error": str(exc)[:200]})
                cur = None
                continue
            res = submit(h_sock, magic, tx)
            bump("haskell", res)
            counts["submitted"] += 1
            tid = n2c.txid_of(tx)
            emit(
                "LOAD",
                {"n": n, "t": round(time.time(), 3), "txid": tid, "haskell": res.get("outcome")},
            )
            if res.get("outcome") == "MsgAcceptTx":
                cur, last_ok = (f"{tid}#0", value - amount - fee), tid
                if v_sock:
                    try:
                        todo.put_nowait(tx)
                    except queue.Full:
                        counts["vibe_dropped"] += 1
            else:
                cur = None
    if v_sock:
        todo.put(None)
        worker.join(timeout=args.answer_timeout + 5)
    emit("LOAD-SUMMARY", counts)
    return 0


def cmd_tips(args: argparse.Namespace) -> int:
    magic = json.loads((ENV / "devnet.json").read_text())["testnet_magic"]
    start = time.monotonic()
    n = 0
    while args.duration is None or time.monotonic() - start < args.duration:
        due = start + n * args.interval
        time.sleep(max(0.0, due - time.monotonic()))
        row: dict[str, Any] = {"n": n, "t": round(time.time(), 3)}
        for svc in args.node:
            row[svc] = probe_tip.tip_of(svc, 3001, magic)
            if args.monitor_every and n % args.monitor_every == 0:
                m = monitor(str(SOCKETS / svc / "node.socket"), magic)
                m.pop("sizes_hex", None)
                m.pop("has", None)
                row[svc]["mempool"] = m
        emit("TIP", row)
        n += 1
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="the live differential (one SUBMIT line per transaction)")
    c.add_argument("--haskell", default="haskell-node-1")
    c.add_argument("--vibe", default="vibe-relay")
    c.add_argument("--key", type=int, default=3, help="pay from utxo-keys/utxo<KEY>")
    c.add_argument(
        "--cases", default="all", help="all, or a comma-separated subset of " + ",".join(CASES)
    )
    c.add_argument("--retries", type=int, default=5)
    c.add_argument("--sync-timeout", type=float, default=600.0)
    c.set_defaults(fn=cmd_check)
    lo = sub.add_parser("load", help="a payment chain to the Haskell node, mirrored to vibe")
    lo.add_argument("--haskell", default="haskell-node-1")
    lo.add_argument("--vibe", default="vibe-relay", help="empty: the Haskell node only")
    lo.add_argument("--key", type=int, default=3)
    lo.add_argument("--rate", type=float, default=1.0)
    lo.add_argument("--duration", type=float, default=300.0)
    lo.add_argument("--answer-timeout", type=float, default=10.0)
    lo.set_defaults(fn=cmd_load)
    t = sub.add_parser("tips", help="tips over N2N and mempool sizes over LocalTxMonitor")
    t.add_argument("--node", action="append", required=True)
    t.add_argument("--interval", type=float, default=1.0)
    t.add_argument("--monitor-every", type=int, default=5)
    t.add_argument("--duration", type=float)
    t.set_defaults(fn=cmd_tips)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
