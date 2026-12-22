"""Replay a devnet transaction corpus through the ledger oracle and freeze the vectors.

Input is the directory ``infra/ledger-oracle/scripts/apply_tx_devnet.sh``
leaves on the devnet host (copied back), or the committed fixture:

* ``chain.json``: the ImmutableDB tip ``S`` and the snapshot's name;
* ``snapshot/<S>_db-analyser``: the v1 in-memory ledger snapshot
  ``db-analyser --store-ledger`` wrote there;
* ``env/``: the node configuration and genesis files (no keys);
* ``txs.jsonl``: the transactions, in submission order;
* ``submit.jsonl``: what ``cardano-cli conway transaction submit`` said for
  each one, against a cardano-node 11.2.4 whose tip was ``S`` (optional for
  ``--check``).

The oracle replays the node's mempool path: ``load_snapshot`` (S),
``tick`` to ``S + 1`` (``Ouroboros.Consensus.Mempool.Impl.Common.tickLedgerState``),
then ``apply_tx`` in order, each accepted transaction's diffs threaded into
the next (``Ouroboros.Consensus.Mempool.Update.pureTryAddTx``). For every
transaction the live node's verdict must equal the oracle's, and a rejection's
ledger error must be the one the node reported. The agreed verdicts are
written as ledger-rule vectors (env = snapshot + slot, state = the mempool's
ledger state so far, signal = the transaction, result = accept with its TxId
or the ``ApplyTxErr``):

    tests/conformance/vectors/ledger/apply_tx.jsonl
    tests/conformance/vectors/ledger/apply_tx.meta.json
    tests/conformance/vectors/ledger/devnet-conway/{chain.json, env/, snapshot/}

Usage (needs the oracle image, see infra/ledger-oracle/README.md)::

    python -m vibe.tools.oracle.apply_tx_vectors --run DIR     # compare and freeze
    python -m vibe.tools.oracle.apply_tx_vectors --check       # replay the fixture, compare
    python -m vibe.tools.oracle.apply_tx_vectors --check --record-image
        # and, when it agrees, record this (pinned) image's ID in the meta
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

from vibe.tools.oracle.ledger import (
    DEFAULT_IMAGE,
    ApplyTxAnswer,
    SubprocessLedgerOracle,
    require_freezable,
)

REPO = Path(__file__).resolve().parents[6]
VECTORS = REPO / "tests/conformance/vectors/ledger"
FIXTURE = VECTORS / "devnet-conway"
GENESIS = (
    "configuration.yaml",
    "byron-genesis.json",
    "shelley-genesis.json",
    "alonzo-genesis.json",
    "conway-genesis.json",
)

#: cardano-cli's rejection line: ``Error while submitting tx: ShelleyTxValidationError
#: ShelleyBasedEraConway (<ApplyTxError>)`` (cardano-api ``TxValidationErrorInCardanoMode``).
SUBMIT_ERROR = re.compile(r"ShelleyTxValidationError ShelleyBasedEra\w+ \((.*)\)\s*$", re.S)
#: cborg's ``DeserialiseFailure offset "message"``, as both sides print it.
DESERIALISE = re.compile(r'DeserialiseFailure \d+ "[^"]*"')


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def node_verdict(result: dict) -> dict:
    """What the live node said, reduced to verdict and error text."""
    if result["rc"] == 0:
        # cardano-cli prints {"txhash": ...} on stdout and the
        # "Transaction successfully submitted" line on stderr.
        return {"accepted": True, "txid": json.loads(result["stdout"])["txhash"]}
    err = result["stderr"]
    m = SUBMIT_ERROR.search(err.split("\nCallStack", 1)[0])
    if m:
        return {"accepted": False, "stage": "node", "error": m.group(1)}
    d = DESERIALISE.search(err)
    if d:
        # cardano-cli decodes the envelope before it submits, with the same
        # ledger decoder (cardano-api deserialiseFromCBOR -> decodeFullAnnotator).
        return {"accepted": False, "stage": "decode", "error": d.group(0)}
    return {"accepted": False, "stage": "other", "error": err.strip()}


def agree(oracle: ApplyTxAnswer, node: dict) -> bool:
    """The live node and the oracle give the same verdict and the same error."""
    if oracle.accepted or node["accepted"]:
        txid = oracle.txid.hex() if oracle.txid else None
        return oracle.accepted == node["accepted"] and txid == node["txid"]
    if oracle.stage == "decode":
        d = DESERIALISE.search(oracle.err_text or "")
        return node["stage"] == "decode" and d is not None and d.group(0) == node["error"]
    return node["stage"] == "node" and node["error"] == oracle.era_err_text


def replay(run: Path, image: str) -> tuple[dict, list[tuple[dict, ApplyTxAnswer]], dict]:
    """Load the snapshot, tick, apply every transaction in order."""
    chain = json.loads((run / "chain.json").read_text())
    # The fixture keeps the transactions only once, in the vectors.
    txs = read_jsonl(
        run / "txs.jsonl" if (run / "txs.jsonl").exists() else VECTORS / "apply_tx.jsonl"
    )
    snap = run / "snapshot" / chain["snapshot"]
    config = run / "env" / "configuration.yaml"
    answers: list[tuple[dict, ApplyTxAnswer]] = []
    with SubprocessLedgerOracle(image=image, mounts=[str(run.resolve())]) as oracle:
        state = oracle.load_snapshot(str(snap.resolve()), str(config.resolve()))
        digests = oracle.digests_detailed(state)
        rt = run / "snapshot-rt" / "mem" / chain["snapshot"]
        rt_digests = None
        if rt.is_dir():
            rt_state = oracle.load_snapshot(str(rt.resolve()), str(config.resolve()))
            rt_digests = oracle.digests_detailed(rt_state)
        ticked = oracle.tick(state)
        start = oracle.digests_detailed(ticked, nes=True)
        for tx in txs:
            a = oracle.apply_tx_detailed(ticked, bytes.fromhex(tx["cbor"]))
            if a.accepted:
                assert a.state_id is not None
                ticked = a.state_id
            answers.append((tx, a))
        final = oracle.digests_detailed(ticked)
        version = oracle.version()
        image_id = oracle.image_id
    meta = {
        "chain": chain,
        # The pinned image's ID, never a tag (a tag can name any build).
        "oracle": {"image_id": image_id, "target": version.get("target")},
        "snapshot_digests": _strip(digests),
        "snapshot_roundtrip_digests": _strip(rt_digests) if rt_digests else None,
        "mempool_digests": _strip(final),
        # The vectors' starting state: the NewEpochState the mempool holds
        # after ticking the snapshot to S + 1, before any transaction.
        "mempool_start": {"slot": start["slot"], "nes_cbor": start["nes_cbor"]},
    }
    return chain, answers, meta


def _strip(d: dict | None) -> dict | None:
    if d is None:
        return None
    return {k: v for k, v in d.items() if k not in ("id", "ok", "state")}


def vector(tx: dict, a: ApplyTxAnswer, node: dict | None) -> dict:
    row: dict = {
        "n": tx["n"],
        "kind": tx["kind"],
        "note": tx.get("note", ""),
        "cbor": tx["cbor"],
        "accepted": a.accepted,
    }
    if a.accepted:
        row["txid"] = a.txid.hex() if isinstance(a.txid, bytes) else a.txid
    else:
        row["stage"] = a.stage
        row["err_text"] = a.era_err_text if a.stage != "decode" else a.err_text
        row["err_cbor"] = a.err_cbor.hex() if a.err_cbor else None
    if node is not None:
        row["node"] = node
    return row


def freeze(run: Path, rows: list[dict], meta: dict) -> None:
    VECTORS.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(FIXTURE, ignore_errors=True)
    (FIXTURE / "env").mkdir(parents=True)
    for name in GENESIS:
        shutil.copy2(run / "env" / name, FIXTURE / "env" / name)
    shutil.copytree(run / "snapshot", FIXTURE / "snapshot")
    shutil.copy2(run / "chain.json", FIXTURE / "chain.json")
    (VECTORS / "apply_tx.jsonl").write_text(
        "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows)
    )
    (VECTORS / "apply_tx.meta.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--run", type=Path, help="a copied-back apply_tx_devnet.sh result directory")
    src.add_argument(
        "--check", action="store_true", help="replay the committed fixture and compare"
    )
    p.add_argument("--image", default=DEFAULT_IMAGE)
    p.add_argument(
        "--record-image",
        action="store_true",
        help="with --check: when every vector agrees, record the image ID in the meta",
    )
    args = p.parse_args(argv)

    run = args.run if args.run else FIXTURE
    chain, answers, meta = replay(run, args.image)
    if args.check:
        frozen = read_jsonl(VECTORS / "apply_tx.jsonl")
        fresh = [vector(t, a, None) for t, a in answers]
        bad = [
            f["n"]
            for f, r in zip(frozen, fresh, strict=True)
            if {k: v for k, v in f.items() if k != "node"} != r
        ]
        old_meta = json.loads((VECTORS / "apply_tx.meta.json").read_text())
        for key in ("snapshot_digests", "mempool_digests", "mempool_start"):
            if old_meta[key] != meta[key]:
                bad.append(key)
        print(
            f"{len(fresh)} vectors replayed; {len(bad)} differ" + (f": {bad[:20]}" if bad else "")
        )
        if not bad and args.record_image:
            require_freezable(meta["oracle"]["image_id"])
            old_meta["oracle"] = meta["oracle"]
            (VECTORS / "apply_tx.meta.json").write_text(
                json.dumps(old_meta, indent=2, sort_keys=True) + "\n"
            )
            print(f"recorded oracle image {meta['oracle']['image_id']}")
        return 1 if bad else 0

    submitted = {r["n"]: r for r in read_jsonl(run / "submit.jsonl")}
    rows, disagree = [], []
    for tx, a in answers:
        node = node_verdict(submitted[tx["n"]])
        if not agree(a, node):
            disagree.append(
                {"n": tx["n"], "kind": tx["kind"], "node": node, "oracle": vector(tx, a, None)}
            )
        rows.append(vector(tx, a, node))
    accepted = sum(1 for _, a in answers if a.accepted)
    meta["comparison"] = {
        "transactions": len(answers),
        "accepted": accepted,
        "rejected": len(answers) - accepted,
        "disagreements": len(disagree),
    }
    meta["node_tip"] = json.loads((run / "submit-tip.json").read_text())
    if meta["node_tip"]["after"]["slot"] != chain["tip_slot"]:
        print("the node's tip moved while the corpus was submitted", file=sys.stderr)
        return 1
    if disagree:
        for d in disagree[:20]:
            print(json.dumps(d)[:600], file=sys.stderr)
        print(
            f"{len(disagree)} of {len(answers)} verdicts differ; nothing frozen", file=sys.stderr
        )
        return 1
    # Acceptance: digests(load_snapshot(s)) is stable across snapshot-converter
    # (Mem -> LSM -> Mem, apply_tx_corpus.py roundtrip). Checked before
    # anything is written; a run without the round trip is not frozen.
    if meta["snapshot_roundtrip_digests"] != meta["snapshot_digests"]:
        print(
            "snapshot-converter round trip missing or changed the digests; nothing frozen",
            file=sys.stderr,
        )
        return 1
    require_freezable(meta["oracle"]["image_id"])
    freeze(run, rows, meta)
    print(f"{len(rows)} vectors frozen ({accepted} accepted); the live node agrees on every one")
    return 0


if __name__ == "__main__":
    sys.exit(main())
