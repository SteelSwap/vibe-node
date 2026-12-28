"""applytx_timing.py: M7.4.21's applyTx timing, both sides, on the M7.4.21 gate corpus.

Run by infra/devnet/scripts/applytx_timing.sh through the devnet lock, in the
devnet-tests image of the shipped commit with vibe.tools from the shipped tree
(the M7.4.21 held-off row "applyTx timing on the devnet host",
docs/development/milestones.md). A timing is a measurement, not a verdict:
both sides must still give the frozen Haskell verdict on every timed case, and
the run exits 2 if either does not.

The corpus (tests/conformance/differential/tx/corpus, vibe.tools.conformance.tx_corpus)
    The timed set at each protocol version (10 and 11) is every case whose frozen
    Haskell verdict reaches ``applyTx`` (accepted, or refused by ``applyTx``;
    ``CorpusLibrarySink.applies``) except :data:`EXCLUDE`. The same cases are
    timed on both sides, against the same states: the ``corpus`` family threaded
    in order (each accepted transaction's state feeds the next, Mempool/Update.hs:
    342-347), every other case against the state before its base or the ticked
    state (``tx_corpus.judge``).

Haskell's side
    The pinned ledger oracle (infra/ledger-oracle; ``SubprocessLedgerOracle``,
    ``docker run -i`` of the image ID), one ``apply_tx`` request at a time, timed
    around the request: decode (``decodeGenTx``), ``txMeasurePhase1``/``2``,
    ``applyTx`` (Mempool/Update.hs:209-347 as the oracle runs it, Ledger.hs
    ``applyTxOp``), and for a rejection the error's ``show`` text and its N2C
    encoding, plus the JSON-lines round trip. That round trip alone, a request
    the oracle refuses at once (``drop_state`` of an unknown id), is recorded as
    ``transport_floor`` so the reader can subtract it.

vibe's side
    ``CorpusLibrarySink``'s path, split: the Conway ``Tx`` decode
    (``decodeFullAnnotator`` at ``eraProtVerLow``), ``apply_tx_with_full_validation``
    (Shelley API/Mempool.hs:406-413) and for a rejection ``ApplyTxError.to_cbor``;
    ``total`` is the three, the same span as ``txdiff.run``'s ``elapsed_ns``.

Both sides first judge :data:`WARMUP` generated cases untimed. Percentiles are
nearest-rank. Output: one JSON summary (stdout, between ``=== APPLYTX-TIMING-JSON``
markers) and the per-case timings as gzipped JSON lines (``--per-case``).
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import os
import platform
import shutil
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from vibe.tools.conformance import tx_corpus, txdiff

#: Kinds left out of the timed set, with the reason. ``plutus_extra_redeemer``:
#: vibe's verdict agrees but its error's ``BadTranslation`` payload has no encoder
#: yet (the registered divergence in tests/conformance/divergences/ledger-tx.toml,
#: PLU-1, owner M7.8.10), so ``to_cbor`` raises and the bytes cannot be compared.
EXCLUDE: Mapping[str, str] = {
    "plutus_extra_redeemer": "PLU-1: the BadTranslation payload's EncCBOR is held (M7.8.10)",
}
#: Untimed warm-up cases per side and protocol version.
WARMUP = 250
#: Round trips of the transport floor.
FLOOR_REPS = 2000


def dist(ns: Sequence[int]) -> dict[str, Any]:
    """Count, mean, median, p90, p99 and max of ``ns`` (nanoseconds), in milliseconds."""
    if not ns:
        return {"n": 0}
    s = sorted(ns)

    def rank(p: float) -> float:
        return s[max(0, math.ceil(p * len(s)) - 1)] / 1e6

    return {
        "n": len(s),
        "mean_ms": round(sum(s) / len(s) / 1e6, 3),
        "median_ms": round(rank(0.5), 3),
        "p90_ms": round(rank(0.9), 3),
        "p99_ms": round(rank(0.99), 3),
        "max_ms": round(s[-1] / 1e6, 3),
    }


def timed_rows(pv: int) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """The timed set at ``pv``: (case, frozen verdict) in corpus order."""
    sink = tx_corpus.CorpusLibrarySink(pv)
    return [
        (r, v)
        for r, v in tx_corpus.iter_rows(pv)
        if r["kind"] not in EXCLUDE and sink.applies(tx_corpus.frozen_verdict(v))
    ]


def _same(v: Mapping[str, Any], got: Mapping[str, Any]) -> bool:
    """A Haskell answer (``tx_corpus._verdict`` form) is the frozen verdict: the stage, the
    mempool stage (a timed rejection must still come from ``applyTx``, not ``txMeasure``),
    the error bytes, and an accepted transaction's TxId.
    """
    if any(got[k] != v[k] for k in ("stage", "mempool_stage", "err")):
        return False
    return v["stage"] != "accepted" or got["txid"] == v["txid"]


def haskell_side(oracle: Any, pv: int, work: Path, timed: set[int]) -> dict[str, Any]:
    """Every case of the corpus in order at ``pv``, timed where ``timed`` holds its ``n``."""
    rows, verdicts = tx_corpus.load_cases(), tx_corpus.load_verdicts(pv)
    config = str((tx_corpus.FIXTURE / "env/configuration.yaml").resolve())
    snap = tx_corpus.derive_snapshot(work, pv)
    s0 = oracle.load_snapshot(str(snap.resolve()), config)
    t0 = oracle.tick(s0)

    def apply(state: str, cbor: str) -> tuple[dict[str, Any], int]:
        payload = {"op": "apply_tx", "state": int(state), "cbor": cbor, "intervene": True}
        a = time.perf_counter_ns()
        answer = oracle.request(payload)
        return answer, time.perf_counter_ns() - a

    def drop(state: str | None) -> None:
        if state is not None:
            oracle.request({"op": "drop_state", "state": int(state)})

    warm = [r for r in rows if r["family"] == "generated" and r["n"] in timed][:WARMUP]
    for r in warm:
        answer, _ = apply(t0, r["cbor"])
        drop(answer.get("state") if answer.get("accepted") else None)
    floor = []
    for _ in range(FLOOR_REPS):
        a = time.perf_counter_ns()
        oracle.request({"op": "drop_state", "state": -1})
        floor.append(time.perf_counter_ns() - a)

    state, before, threaded = t0, {}, [t0]
    out: dict[int, int] = {}
    differ: list[int] = []
    for r, v in zip(rows, verdicts, strict=True):
        if r["family"] == "corpus":
            before[r["index"]] = state
            base = state
        else:
            base = before[r["base_n"]] if r["base_n"] is not None else t0
        answer, ns = apply(base, r["cbor"])
        accepted_state = str(answer["state"]) if answer.get("accepted") else None
        if r["family"] == "corpus" and accepted_state is not None:
            state = accepted_state
            threaded.append(state)
        elif r["family"] != "corpus":
            drop(accepted_state)
        if r["n"] in timed:
            out[r["n"]] = ns
            if not _same(v, tx_corpus._verdict(tx_corpus._apply_answer(answer))):
                differ.append(r["n"])
    for sid in [*threaded, s0]:
        drop(sid)
    return {"ns": out, "differ": differ, "floor": dist(floor), "warmup": len(warm)}


def vibe_side(pv: int, rows: Sequence[tuple[dict[str, Any], dict[str, Any]]]) -> dict[str, Any]:
    """``CorpusLibrarySink.judge``'s path on every timed case, split into its three steps."""
    from vibe.cardano.ledger.api import mempool

    sink = tx_corpus.CorpusLibrarySink(pv)
    sink.prepare(tx_corpus.load_cases(), tx_corpus.load_verdicts(pv))

    def judge(r: Mapping[str, Any]) -> tuple[txdiff.Verdict, int, int, int]:
        cbor = bytes.fromhex(r["cbor"])
        state = sink.before[r["base_n"]] if r["base_n"] is not None else sink.start
        a = time.perf_counter_ns()
        tx = txdiff._decode_conway_tx(cbor)
        b = time.perf_counter_ns()
        got = mempool.apply_tx_with_full_validation(sink.globals, sink.env, state, tx)
        c = time.perf_counter_ns()
        txid = bytes(tx.tx_id())
        if isinstance(got, mempool.ApplyTxError):
            verdict = txdiff.Verdict(txdiff.Stage.LEDGER_REJECT, txid=txid, err_cbor=got.to_cbor())
        else:
            verdict = txdiff.Verdict(txdiff.Stage.ACCEPTED, txid=txid)
        d = time.perf_counter_ns()
        return verdict, b - a, c - b, d - a

    warm = [r for r, _ in rows if r["family"] == "generated"][:WARMUP]
    for r in warm:
        judge(r)
    out: dict[int, tuple[int, int, int]] = {}
    differ: list[int] = []
    for r, v in rows:
        verdict, dec, app, tot = judge(r)
        out[r["n"]] = (dec, app, tot)
        case = txdiff.TxCase(r["n"], r["kind"], tx_corpus.SEED, -1, b"", pv=(pv, 0))
        if txdiff.compare(case, tx_corpus.frozen_verdict(v), verdict, sink.scope):
            differ.append(r["n"])
    return {"ns": out, "differ": differ, "warmup": len(warm)}


def _slowest(rows: Sequence[tuple[dict[str, Any], dict[str, Any]]], ns: Mapping[int, int]) -> list:
    by_n = {r["n"]: r for r, _ in rows}
    top = sorted(ns, key=lambda n: ns[n], reverse=True)[:5]
    return [{"n": n, "kind": by_n[n]["kind"], "ms": round(ns[n] / 1e6, 3)} for n in top]


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main(argv: list[str] | None = None) -> int:
    from vibe.tools.oracle.ledger import SubprocessLedgerOracle

    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    p.add_argument("--image", default=os.environ.get("VIBE_LEDGER_ORACLE_IMAGE", tx_corpus.IMAGE))
    p.add_argument("--per-case", type=Path, required=True, help="gzipped JSON lines out")
    p.add_argument("--every", type=int, default=1, help="time every K-th case only (a dry run)")
    args = p.parse_args(argv)

    sets = {pv: timed_rows(pv) for pv in tx_corpus.PVS}
    if args.every > 1:
        sets = {pv: rows[:: args.every] for pv, rows in sets.items()}
    hs: dict[int, dict[str, Any]] = {}
    work = Path(tempfile.mkdtemp(prefix="vibe-m7421-timing-"))
    started = time.time()
    try:
        with SubprocessLedgerOracle(
            image=args.image, mounts=[str(tx_corpus.FIXTURE.resolve()), str(work.resolve())]
        ) as oracle:
            image_id = oracle.image_id
            target = oracle.version().get("target")
            for pv in tx_corpus.PVS:
                hs[pv] = haskell_side(oracle, pv, work, {r["n"] for r, _ in sets[pv]})
    finally:
        shutil.rmtree(work, ignore_errors=True)
    vs = {pv: vibe_side(pv, sets[pv]) for pv in tx_corpus.PVS}

    corpus = tx_corpus.OUT
    files = ["cases.jsonl.gz"] + [
        f"pv{pv}/{f}" for pv in tx_corpus.PVS for f in ("verdicts.jsonl.gz", "pre.nes.cbor.gz")
    ]
    summary: dict[str, Any] = {
        "module": "m7.4.21",
        "what": "applyTx per-transaction time on the M7.4.21 gate corpus, Haskell and vibe",
        "vibe_commit": os.environ.get("VIBE_DEVNET_REVISION") or None,
        "tests_image_id": os.environ.get("TESTS_IMAGE_ID") or None,
        "oracle": {"image_id": image_id, "target": target},
        "python": f"{platform.python_implementation()} {platform.python_version()}",
        "corpus": {
            "dir": str(corpus.relative_to(tx_corpus.REPO)),
            "meta_sha256": _sha256(tx_corpus.META),
            "files_sha256": {f: _sha256(corpus / f) for f in files},
        },
        "excluded_kinds": dict(EXCLUDE),
        "warmup_cases": WARMUP,
        "every": args.every,
        "elapsed_s": round(time.time() - started),
        "pv": {},
    }
    lines: list[str] = []
    bad = 0
    for pv in tx_corpus.PVS:
        rows, h, v = sets[pv], hs[pv], vs[pv]
        total = {n: t[2] for n, t in v["ns"].items()}
        fams: dict[str, Any] = {}
        for fam in ("corpus", "corpus_mutation", "generated"):
            ns = [r["n"] for r, _ in rows if r["family"] == fam]
            fams[fam] = {
                "haskell": dist([h["ns"][n] for n in ns]),
                "vibe_total": dist([total[n] for n in ns]),
            }
        bad += len(h["differ"]) + len(v["differ"])
        summary["pv"][f"pv{pv}"] = {
            "cases": len(rows),
            "accepted": sum(1 for _, x in rows if x["stage"] == "accepted"),
            "haskell_round_trip": dist(list(h["ns"].values())),
            "haskell_transport_floor": h["floor"],
            "vibe_total": dist(list(total.values())),
            "vibe_apply_only": dist([t[1] for t in v["ns"].values()]),
            "vibe_decode_only": dist([t[0] for t in v["ns"].values()]),
            "by_family": fams,
            "slowest_haskell": _slowest(rows, h["ns"]),
            "slowest_vibe": _slowest(rows, total),
            "haskell_differs_from_frozen": h["differ"],
            "vibe_differs_from_frozen": v["differ"],
        }
        for r, _ in rows:
            n = r["n"]
            dec, app, tot = v["ns"][n]
            lines.append(
                json.dumps(
                    {
                        "pv": pv,
                        "n": n,
                        "kind": r["kind"],
                        "haskell_ns": h["ns"][n],
                        "vibe_decode_ns": dec,
                        "vibe_apply_ns": app,
                        "vibe_total_ns": tot,
                    },
                    sort_keys=True,
                )
            )
    args.per_case.parent.mkdir(parents=True, exist_ok=True)
    args.per_case.write_bytes(
        gzip.compress(("\n".join(lines) + "\n").encode(), compresslevel=9, mtime=0)
    )
    summary["per_case"] = {
        "file": args.per_case.name,
        "rows": len(lines),
        "sha256": _sha256(args.per_case),
    }
    print("=== APPLYTX-TIMING-JSON-BEGIN")
    print(json.dumps(summary, indent=2, sort_keys=True))
    print("=== APPLYTX-TIMING-JSON-END")
    if bad:
        print(
            f"applytx_timing: {bad} timed cases differ from the frozen verdicts", file=sys.stderr
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
