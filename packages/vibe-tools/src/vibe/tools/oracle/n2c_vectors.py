"""Compare a raw-N2C submission run with the ledger oracle and freeze the outcomes.

Input is the directory ``infra/ledger-oracle/scripts/n2c_submit_devnet.sh``
leaves on the devnet host (copied back), or the committed fixture:

* ``chain.json``, ``snapshot/<S>_db-analyser``, ``env/`` (no keys): the
  chain the live node was opened on, as in the apply_tx run;
* ``n2c.jsonl``: one row per step, in order: the transaction, the exact
  ``MsgSubmitTx`` bytes sent, and what the live cardano-node 11.2.4 did
  (``MsgAcceptTx``, ``MsgRejectTx`` with its reason bytes, or the connection
  ending), the mempool and tip before and after, and its trace lines;
* ``n2c-tip.json``: the node's tip before and after the run.

For every step the oracle answers two questions with the node's own code:

1. ``decode`` kind ``n2c-gentx``: ``decodeNodeToClient`` of the
   ``GenTx (CardanoBlock StandardCrypto)`` inside the sent message, at
   ``CardanoNodeToClientVersion19`` (the decoder the node's LocalTxSubmission
   codec runs on ``MsgSubmitTx``; SerialiseNodeToClient.hs:362-367,
   Shelley/Ledger/Mempool.hs:285-290);
2. ``apply_tx`` on the snapshot ticked to ``S + 1``, steps applied in order and
   accepted transactions threaded, as the mempool does.

Agreement means: the node closed the connection exactly when the GenTx does
not decode (and the codec failure in its trace is the oracle's decoder error);
the node sent ``MsgAcceptTx`` exactly when the oracle accepts, with the same
tx id; the node sent ``MsgRejectTx`` exactly when the oracle rejects after
decoding, and the reason bytes are byte-identical to the oracle's
``encodeNodeToClient`` of the ``ApplyTxErr`` (the oracle also prints them,
``n2c-apply-tx-err``); and nothing rejected reached the mempool or the chain.
The agreed outcomes are frozen:

    tests/conformance/vectors/ledger/n2c_submit.jsonl
    tests/conformance/vectors/ledger/n2c_submit.meta.json
    tests/conformance/vectors/ledger/devnet-conway-n2c/{chain.json, env/, snapshot/}

Usage (needs the pinned oracle image, see infra/ledger-oracle/README.md)::

    python -m vibe.tools.oracle.n2c_vectors --run DIR     # compare and freeze
    python -m vibe.tools.oracle.n2c_vectors --check       # replay the fixture, compare
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable
from vibe.tools.oracle.toolbox import PINNED_IMAGES as TOOLBOX_PINS

REPO = Path(__file__).resolve().parents[6]
VECTORS = REPO / "tests/conformance/vectors/ledger"
FIXTURE = VECTORS / "devnet-conway-n2c"
GENESIS = (
    "configuration.yaml",
    "byron-genesis.json",
    "shelley-genesis.json",
    "alonzo-genesis.json",
    "conway-genesis.json",
)
#: cborg's failure, as the oracle and the node's trace print it; the offset
#: is relative to what each side decoded, so only the message is compared.
DESERIALISE = re.compile(r'DeserialiseFailure (\d+) \\?"(.*?)\\?"')
#: MsgSubmitTx is ``[0, gentx]``: the two bytes ``82 00`` precede the GenTx.
SUBMIT_PREFIX = "8200"


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def failure(text: str | None) -> tuple[int, str] | None:
    """``(offset, message)`` of the first DeserialiseFailure in ``text``."""
    m = DESERIALISE.search(text or "")
    return (int(m.group(1)), m.group(2)) if m else None


#: Trace namespaces kept in the vectors: the LocalTxSubmission server and
#: protocol, the mempool, and how a local connection ended in error
#: (cardano-node 11.2.4 Cardano/Node/Tracing/Tracers.hs; ouroboros-network
#: Network.Mux.Trace ``TraceExceptionExit``).
KEPT = (
    "TxSubmission.",
    "Mempool.",
    "Net.Mux.Local.ExceptionExit",
    "Net.InboundGovernor.Local.ResponderErrored",
    "Net.InboundGovernor.Local.MuxErrored",
    "Net.ConnectionManager.Local.ConnectionHandler.Error",
)


def codec_trace(traces: list[dict]) -> dict | None:
    """The mux's ``ExceptionExit`` line: the LocalTxSubmission codec failure."""
    for t in traces:
        if t.get("ns") == "Net.Mux.Local.ExceptionExit":
            ev = t["data"]["event"]
            return {
                "ns": t["ns"],
                "exception": ev.get("exception"),
                "miniProtocolNum": ev.get("miniProtocolNum"),
                "miniProtocolDir": ev.get("miniProtocolDir"),
            }
    return None


def kept_traces(traces: list[dict]) -> list[dict]:
    """The step's relevant trace lines, without times, peers and the repeated reason."""
    out = []
    for t in traces:
        ns = t.get("ns") or ""
        if not ns.startswith(KEPT):
            continue
        data = {
            k: v
            for k, v in (t.get("data") or {}).items()
            if k not in ("peer", "connectionId", "bearer", "reason", "event", "connectionHandler")
        }
        out.append({"ns": ns, "sev": t.get("sev"), "data": data})
    return out


def oracle_answers(run: Path, steps: list[dict], image: str) -> tuple[list[dict], dict]:
    chain = json.loads((run / "chain.json").read_text())
    snap = run / "snapshot" / chain["snapshot"]
    config = run / "env" / "configuration.yaml"
    out = []
    with SubprocessLedgerOracle(image=image, mounts=[str(run.resolve())]) as oracle:
        state = oracle.tick(oracle.load_snapshot(str(snap.resolve()), str(config.resolve())))
        for s in steps:
            sent = s["node"]["sent_hex"]
            if not sent.startswith(SUBMIT_PREFIX):
                raise ValueError(f"step {s['step']}: not a MsgSubmitTx: {sent[:16]}")
            d = oracle.decode_detailed("n2c-gentx", bytes.fromhex(sent[len(SUBMIT_PREFIX) :]))
            a = oracle.apply_tx_detailed(state, bytes.fromhex(s["cbor"]))
            if a.accepted:
                assert a.state_id is not None
                state = a.state_id
            reason = s["node"].get("reason_hex")
            reason_text = None
            if reason:
                r = oracle.decode_detailed("n2c-apply-tx-err", bytes.fromhex(reason))
                reason_text = r.value_text if r.ok else f"undecodable: {r.error}"
            out.append(
                {
                    "gentx_decodes": d.ok,
                    "gentx_error": d.error,
                    "gentx_txid": d.hash.hex() if d.hash else None,
                    "accepted": a.accepted,
                    "txid": a.txid.hex() if a.txid else None,
                    "stage": a.stage,
                    "err_text": a.err_text,
                    "era_err_text": a.era_err_text,
                    "err_cbor": a.err_cbor.hex() if a.err_cbor else None,
                    "node_reason_text": reason_text,
                }
            )
        version = oracle.version()
        image_id = oracle.image_id
    meta = {"chain": chain, "oracle": {"image_id": image_id, "target": version.get("target")}}
    return out, meta


def agree(step: dict, o: dict) -> list[str]:
    """Every way the live node and the oracle differ on one step (empty: agreed)."""
    node = step["node"]
    outcome = node.get("outcome")
    bad = []
    if outcome == "connection_closed":
        if o["gentx_decodes"]:
            bad.append("node closed the connection but the GenTx decodes")
        if o["stage"] != "decode":
            bad.append(f"oracle apply_tx stage {o['stage']}, expected decode")
        trace = codec_trace(step.get("traces", []))
        tf = failure(trace["exception"]) if trace else None
        of = failure(o["gentx_error"])
        # Same message; the node's offset counts the two-byte MsgSubmitTx
        # head ``82 00`` that precedes the GenTx the oracle decoded.
        if tf is None or of is None or tf != (of[0] + 2, of[1]):
            bad.append(f"codec failure differs: node {tf}, oracle {of}")
    elif outcome == "MsgAcceptTx":
        if not (o["gentx_decodes"] and o["accepted"]):
            bad.append("node accepted, oracle did not")
        if o["txid"] != step["txid"] or o["gentx_txid"] != step["txid"]:
            bad.append(f"tx id {step['txid']} vs oracle {o['txid']} / {o['gentx_txid']}")
    elif outcome == "MsgRejectTx":
        if not o["gentx_decodes"] or o["accepted"] or o["stage"] == "decode":
            bad.append(f"node rejected after decoding, oracle: {o['stage']}")
        if node.get("reason_hex") != o["err_cbor"]:
            bad.append("MsgRejectTx reason bytes differ from the oracle's ApplyTxErr encoding")
        if o["node_reason_text"] != o["err_text"]:
            bad.append("the node's reason, decoded, is not the oracle's ApplyTxErr")
    else:
        bad.append(f"unexpected node outcome {outcome}")
    if outcome != "MsgAcceptTx":
        before, after = step["before"], step["after"]
        if after["tx_exists"] and not before["tx_exists"]:
            bad.append("a rejected transaction is in the mempool")
        if after["mempool_txs"] != before["mempool_txs"]:
            bad.append("the mempool changed after a rejection")
    if not step["node_running"]:
        bad.append("the node exited")
    return bad


def vector(step: dict, o: dict) -> dict:
    node = step["node"]
    trace = codec_trace(step.get("traces", []))
    return {
        "step": step["step"],
        "label": step["label"],
        "n": step.get("n"),
        "txid": step["txid"],
        "cbor": step["cbor"],
        "note": step.get("note", ""),
        "sent_hex": node["sent_hex"],
        "node": {
            "outcome": node["outcome"],
            "handshake_hex": node.get("handshake_hex"),
            "answer_hex": node.get("answer_hex"),
            "reason_hex": node.get("reason_hex"),
            "closed_by": node.get("closed_by"),
            "codec_trace": trace,
            "traces": kept_traces(step.get("traces", [])),
            "elapsed_ms": node.get("elapsed_ms"),
            "running_after": step["node_running"],
            "before": {k: v for k, v in step["before"].items() if k != "raw"},
            "after": {k: v for k, v in step["after"].items() if k != "raw"},
        },
        "oracle": o,
    }


def freeze(run: Path, rows: list[dict], meta: dict) -> None:
    shutil.rmtree(FIXTURE, ignore_errors=True)
    (FIXTURE / "env").mkdir(parents=True)
    for name in GENESIS:
        shutil.copy2(run / "env" / name, FIXTURE / "env" / name)
    shutil.copytree(run / "snapshot", FIXTURE / "snapshot")
    shutil.copy2(run / "chain.json", FIXTURE / "chain.json")
    (VECTORS / "n2c_submit.jsonl").write_text(
        "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows)
    )
    (VECTORS / "n2c_submit.meta.json").write_text(
        json.dumps(meta, indent=2, sort_keys=True) + "\n"
    )


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--run", type=Path, help="a copied-back n2c_submit_devnet.sh directory")
    src.add_argument("--check", action="store_true", help="replay the committed fixture")
    p.add_argument("--image", default=DEFAULT_IMAGE)
    p.add_argument("--commit", help="the commit devnet-run shipped (its first output line)")
    p.add_argument(
        "--toolbox-id", help="the pinned toolbox image ID devnet-run reported for the run"
    )
    args = p.parse_args(argv)

    if args.check:
        frozen = read_jsonl(VECTORS / "n2c_submit.jsonl")
        steps = [
            {
                "step": r["step"],
                "cbor": r["cbor"],
                "node": {**r["node"], "sent_hex": r["sent_hex"]},
            }
            for r in frozen
        ]
        answers, _ = oracle_answers(FIXTURE, steps, args.image)
        bad = [r["step"] for r, o in zip(frozen, answers, strict=True) if r["oracle"] != o]
        print(f"{len(frozen)} steps replayed; {len(bad)} differ" + (f": {bad}" if bad else ""))
        return 1 if bad else 0

    run = args.run
    steps = read_jsonl(run / "n2c.jsonl")
    answers, meta = oracle_answers(run, steps, args.image)
    rows, disagree = [], []
    for s, o in zip(steps, answers, strict=True):
        bad = agree(s, o)
        if bad:
            disagree.append({"step": s["step"], "label": s["label"], "differences": bad})
        rows.append(vector(s, o))
    tips = json.loads((run / "n2c-tip.json").read_text())
    meta["node_tip"] = tips
    meta["devnet"] = {
        "commit": args.commit,
        "toolbox_image_id": args.toolbox_id,
        "script": "infra/ledger-oracle/scripts/n2c_submit_devnet.sh",
    }
    pinned = {d for pin in TOOLBOX_PINS for d in (pin.manifest_digest, pin.config_digest)}
    if args.toolbox_id not in pinned or not args.commit:
        print("--commit and a pinned --toolbox-id are required with --run", file=sys.stderr)
        return 1
    meta["comparison"] = {
        "steps": len(steps),
        "outcomes": {
            k: sum(1 for s in steps if s["node"]["outcome"] == k)
            for k in sorted({s["node"]["outcome"] for s in steps})
        },
        "disagreements": len(disagree),
    }
    if (
        tips["after"]["slot"] != meta["chain"]["tip_slot"]
        or tips["after"]["hash"] != tips["before"]["hash"]
    ):
        print("the node's tip moved during the run", file=sys.stderr)
        return 1
    if disagree:
        for d in disagree:
            print(json.dumps(d)[:800], file=sys.stderr)
        print(f"{len(disagree)} of {len(steps)} steps differ; nothing frozen", file=sys.stderr)
        return 1
    require_freezable(meta["oracle"]["image_id"])
    freeze(run, rows, meta)
    print(f"{len(rows)} steps frozen; the live node and the oracle agree on every one")
    return 0


if __name__ == "__main__":
    sys.exit(main())
