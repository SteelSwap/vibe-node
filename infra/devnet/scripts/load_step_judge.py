#!/usr/bin/env python3
"""Verdict of the N1 tx-load battery step (M7.8.7c, pre-C2 half).

``load_step.sh`` runs ``chaindb_capture.py load`` against haskell-node-1,
stops it, lets the mempool drain and windows both logs to
[LOAD_START, DRAIN_END]. This reads what it left in the step directory and
writes ``summary.json`` (the battery step interface, infra/devnet/README.md):

* void: the load submitted nothing (no free genesis UTxO of its keys, or the
  cli never answered); there is nothing to judge.
* fail: vibe-relay stopped; a connection between vibe and a Haskell node was
  set up again inside the window (an outbound ``Peer haskell-node-N:3001
  connecting`` or an inbound ``Peer ('<ip>', <port>) connected (inbound)``,
  the soak's own patterns in n2n_both_ways.sh); a vibe Traceback or
  DecoderFailure; a Haskell mux, time-limit, decoder or tx-submission protocol
  error.
* pass otherwise. ``MempoolFailClosedNoReply`` lines are counted and reported,
  never failed: pre-C2 vibe fails closed there by design (divergences.py).

Exit code: 0 pass, 1 fail, 2 void.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

HASKELL_ERRORS = (
    "MuxError",
    "ExceededTimeLimit",
    "ProtocolLimitFailure",
    "DecoderFailure",
    "TxSubmissionProtocolError",
)


def _at(line: str) -> str:
    m = re.search(r'"at":"([0-9T:-]{19})', line)
    return m.group(1) if m else ""


def judge(out: Path) -> dict:
    meta = json.loads((out / "load-meta.json").read_text())
    start, end = meta["marks"]["LOAD_START"], meta["marks"]["DRAIN_END"]
    entries = [
        json.loads(line)
        for f in sorted(out.glob("load-*.jsonl"))
        for line in f.read_text().splitlines()
        if line.strip()
    ]
    accepted = sum(1 for e in entries if e.get("txid"))
    failed: dict[str, int] = {}
    for e in entries:
        if "failed" in e:
            failed[e["failed"]] = failed.get(e["failed"], 0) + 1
    vlog = (out / "vibe-relay.log").read_text(errors="replace")
    hlines = (out / "haskell-node-1.log").read_text(errors="replace").splitlines()
    # docker logs --since/--until windowed the log; Haskell's own "at" too.
    hlines = [ln for ln in hlines if not _at(ln) or start[:19] <= _at(ln) <= end[:19]]
    hosts = meta.get("haskell_ips", {})
    redials = {n: len(re.findall(rf"Peer {re.escape(n)}:3001 connecting", vlog)) for n in hosts}
    reconnects = {
        n: sum(
            len(re.findall(rf"Peer \('{re.escape(a)}', \d+\) connected \(inbound\)", vlog))
            for a in addrs
        )
        for n, addrs in hosts.items()
    }
    counts = {
        "tracebacks": vlog.count("Traceback (most recent call last)"),
        "vibe_decoder_failure": vlog.count("DecoderFailure"),
        **{f"haskell_{k}": sum(ln.count(k) for ln in hlines) for k in HASKELL_ERRORS},
    }
    detail = {
        "window": [start, end],
        "marks": meta["marks"],
        "payers": meta.get("payers"),
        "submitted": len(entries),
        "accepted": accepted,
        "failed_by_step": failed,
        "mempool_after_drain": meta.get("mempool_after_drain"),
        "vibe_relay_running": meta.get("vibe_relay_running"),
        "redials": redials,
        "inbound_reconnects": reconnects,
        "counts": counts,
        "mempool_fail_closed_no_reply": vlog.count("MempoolFailClosedNoReply"),
    }
    problems = []
    if not meta.get("vibe_relay_running"):
        problems.append("vibe-relay stopped during the load")
    problems += [f"vibe re-dialled {n} {k}x" for n, k in redials.items() if k]
    problems += [f"{n} reconnected to vibe {k}x" for n, k in reconnects.items() if k]
    problems += [f"{k}={v}" for k, v in counts.items() if v]
    if accepted == 0:
        verdict, reason = (
            "void",
            f"the load submitted no transaction ({len(entries)} attempts, {failed})",
        )
    elif problems:
        verdict, reason = "fail", "; ".join(problems)
    else:
        verdict = "pass"
        reason = f"{accepted} txs through haskell-node-1, no disconnect, mux or decoder error in the window"
    return {"verdict": verdict, "reason": reason, "detail": detail}


def main() -> int:
    out = Path(sys.argv[1])
    try:
        doc = judge(out)
    except (OSError, ValueError, KeyError) as exc:
        doc = {"verdict": "void", "reason": f"load step left no judgeable output: {exc}"}
    (out / "summary.json").write_text(json.dumps(doc, sort_keys=True) + "\n")
    print(f"load_step: {doc['verdict']}: {doc['reason']}")
    return {"pass": 0, "fail": 1}.get(doc["verdict"], 2)


if __name__ == "__main__":
    sys.exit(main())
