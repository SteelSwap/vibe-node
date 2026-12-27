"""Haskell's ``getScriptsNeeded`` list against vibe's, transaction by transaction (m7.4.7).

VNODE-469's acceptance: "the scripts-needed sets for every tx in a 500-tx preview
sample equal the oracle's ``getScriptsNeeded``". The e7 ledger-oracle image (pinned,
m7.0.11c) answers ``scripts_needed``: ``getScriptsNeeded`` of a Conway transaction's
body over a given UTxO (``getConwayScriptsNeeded``, cardano-ledger 8af7a3a9,
eras/conway/impl/src/Cardano/Ledger/Conway/UTxO.hs:62-105), as a list of purpose,
redeemer tag, ``AsIxItem`` index, item and script hash in Haskell's order, and
``getScriptsHashesNeeded`` of it (Alonzo/UTxO.hs:241-242). This module asks it the
same questions M7.4.7's two sets were judged on, freezes the answers, and compares
them with vibe's ``get_conway_scripts_needed`` of the same transaction and UTxO:

* ``preview``: the 908 transactions of the M7.4.25 preview window, each over its
  restricted UTxO (the entries for its inputs, reference inputs and collateral of the
  UTxO it was judged against: snapshot A's table plus the window's earlier outputs,
  :func:`vibe.tools.conformance.scripts_needed_preview.iter_txs`). Their bytes come from
  the private preview inputs (``VIBE_PREVIEW_DB``, ``VIBE_PREVIEW_SNAPSHOT_A``,
  ``VIBE_PREVIEW_SNAPSHOT_B``, checked against the replay's frozen SHA-256s); the freeze
  holds only each question's SHA-256s, the TxId and Haskell's answer.
* ``cases``: the 840 frozen cases of :mod:`vibe.tools.conformance.scripts_needed_cases`,
  each over the M7.4.21 corpus's PV 10 pre-state UTxO (``pv10/pre.nes.cbor.gz``, the
  state Haskell's ``applyTx`` judged them on) restricted the same way.

A question agrees when the two ordered lists of ``(tag, index, script hash)`` are equal,
Haskell's hash set is vibe's ``get_scripts_hashes_needed``, and each Haskell entry's
purpose name is its tag's (``ConwayPlutusPurpose``, Conway/Scripts.hs:202-209). The
items are frozen as Haskell gives them (``EncCBOR`` at ``eraProtVerLow``) but not
compared: vibe's certificate, voter and proposal item encoders are M7.8.10's (PLU-1).

Frozen next to M7.4.7's vectors (``haskell.jsonl.gz`` and ``haskell.meta.json`` in
tests/conformance/vectors/ledger/scripts-needed and scripts-needed-preview): per
question ``n``, the SHA-256 of the transaction and UTxO bytes asked, and Haskell's list
and hash set; the meta holds the image ID, the input files' SHA-256s and the counts.

Usage (needs the pinned e7 image, infra/ledger-oracle/README.md; the preview set also
needs the preview inputs)::

    python -m vibe.tools.conformance.scripts_needed_haskell cases --freeze
    python -m vibe.tools.conformance.scripts_needed_haskell preview --check
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vibe.tools.conformance import scripts_needed_cases, scripts_needed_preview, tx_corpus

__all__ = [
    "PURPOSES",
    "SETS",
    "Question",
    "answer_row",
    "case_questions",
    "disagreements",
    "files",
    "load_meta",
    "load_rows",
    "main",
    "preview_questions",
    "vibe_needed",
]

#: Conway's ``eraProtVerLow``: the oracle decodes the transaction and the UTxO at it.
CONWAY_PV_LOW = 9
#: ``ConwayPlutusPurpose`` constructors in tag order (Conway/Scripts.hs:202-209).
PURPOSES = ("spending", "minting", "certifying", "withdrawing", "voting", "proposing")
SETS = {"cases": scripts_needed_cases.OUT, "preview": scripts_needed_preview.OUT}


@dataclass(frozen=True, slots=True)
class Question:
    """One ``scripts_needed`` question and vibe's answer to it.

    ``vibe`` is ``[tag, index, script hash hex]`` in vibe's order;
    ``vibe_hashes`` is ``get_scripts_hashes_needed`` of it, hex, sorted.
    """

    n: int
    txid: str
    tx: bytes
    utxo: bytes
    vibe: tuple[tuple[int, int, str], ...]
    vibe_hashes: tuple[str, ...]


def files(name: str) -> tuple[Path, Path]:
    """The frozen answers and meta of set ``name``."""
    out = SETS[name]
    return out / "haskell.jsonl.gz", out / "haskell.meta.json"


def vibe_needed(utxo: Any, tx: Any) -> tuple[tuple[tuple[int, int, str], ...], tuple[str, ...]]:
    """Vibe's ``get_conway_scripts_needed`` of ``tx``'s body over ``utxo`` and its hash set."""
    from vibe.cardano.ledger.eras.conway.utxo import (
        get_conway_scripts_needed,
        get_scripts_hashes_needed,
    )

    needed = get_conway_scripts_needed(utxo, tx.body.raw)
    rows = tuple((int(p.tag), p.as_ix_item.as_index, bytes(h).hex()) for p, h in needed)
    return rows, tuple(sorted(bytes(h).hex() for h in get_scripts_hashes_needed(needed)))


def case_questions() -> list[Question]:
    """The 840 frozen cases over the corpus's PV 10 pre-state UTxO (module docstring)."""
    from vibe.cardano.ledger.eras.shelley.ledger_state import decode_new_epoch_state
    from vibe.tools.conformance.txdiff import _decode_conway_tx

    nes = decode_new_epoch_state(tx_corpus.load_pre(scripts_needed_cases.PV))
    utxo = nes.nes_es.es_l_state.ls_utxo_state.utxos_utxo
    out = []
    for r in scripts_needed_cases.load_cases():
        raw = bytes.fromhex(r["cbor"])
        tx = _decode_conway_tx(raw)
        out.append(
            Question(
                int(r["n"]),
                bytes(tx.body.tx_id()).hex(),
                raw,
                scripts_needed_preview.restricted_utxo_cbor(utxo, tx, CONWAY_PV_LOW),
                *vibe_needed(utxo, tx),
            )
        )
    return out


def preview_questions(inputs: Any) -> list[Question]:
    """The preview window's transactions over their restricted UTxO (module docstring)."""
    out = []
    for n, (_, tx, view) in enumerate(scripts_needed_preview.iter_txs(inputs)):
        out.append(
            Question(
                n,
                bytes(tx.body.tx_id()).hex(),
                tx.to_cbor(),
                scripts_needed_preview.restricted_utxo_cbor(view, tx, CONWAY_PV_LOW),
                *vibe_needed(view, tx),
            )
        )
    return out


def answer_row(q: Question, answer: Mapping[str, Any]) -> dict[str, Any]:
    """The frozen row of one question: its SHA-256s and Haskell's answer."""
    return {
        "n": q.n,
        "txid": q.txid,
        "tx_sha256": hashlib.sha256(q.tx).hexdigest(),
        "utxo_sha256": hashlib.sha256(q.utxo).hexdigest(),
        "era": answer["era"],
        "needed": [
            [
                str(e["purpose"]),
                int(e["tag"]),
                int(e["index"]),
                str(e["item"]),
                str(e["script_hash"]),
            ]
            for e in answer["scripts_needed"]
        ],
        "script_hashes": sorted(str(h) for h in answer["script_hashes"]),
    }


def disagreements(
    row: Mapping[str, Any], vibe: Sequence[Sequence[Any]], vibe_hashes: Sequence[str]
) -> list[str]:
    """Where Haskell's frozen answer ``row`` and vibe's list and hash set differ."""
    out = []
    haskell = [[tag, ix, h] for _, tag, ix, _, h in row["needed"]]
    if haskell != [list(v) for v in vibe]:
        out.append(f"list: haskell {haskell} vibe {[list(v) for v in vibe]}")
    if list(row["script_hashes"]) != sorted(vibe_hashes):
        out.append(f"hash set: haskell {row['script_hashes']} vibe {sorted(vibe_hashes)}")
    if sorted({h for *_, h in row["needed"]}) != list(row["script_hashes"]):
        out.append("haskell's hash set is not its list's hashes")
    for purpose, tag, *_ in row["needed"]:
        if not 0 <= tag < len(PURPOSES) or PURPOSES[tag] != purpose:
            out.append(f"purpose {purpose} with tag {tag}")
    return out


def summary(rows: Sequence[Mapping[str, Any]], questions: Sequence[Question]) -> dict[str, Any]:
    tags: Counter[str] = Counter()
    for r in rows:
        tags.update(str(e[1]) for e in r["needed"])
    return {
        "questions": len(rows),
        "with_scripts_needed": sum(bool(r["needed"]) for r in rows),
        "needed": sum(len(r["needed"]) for r in rows),
        "needed_by_tag": dict(sorted(tags.items())),
        "disagreements": sum(
            bool(disagreements(r, q.vibe, q.vibe_hashes))
            for r, q in zip(rows, questions, strict=True)
        ),
    }


def _gz(data: bytes) -> bytes:
    return gzip.compress(data, compresslevel=9, mtime=0)


def load_rows(name: str) -> list[dict[str, Any]]:
    rows_path, _ = files(name)
    text = gzip.decompress(rows_path.read_bytes()).decode()
    return [json.loads(x) for x in text.splitlines() if x]


def load_meta(name: str) -> dict[str, Any]:
    return json.loads(files(name)[1].read_text())  # type: ignore[no-any-return]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _inputs(name: str) -> dict[str, Any]:
    """The SHA-256s of what the questions were built from (no private paths)."""
    rel = scripts_needed_cases.REPO
    if name == "cases":
        f = scripts_needed_cases.CASES
        return {
            str(f.relative_to(rel)): _sha(f),
            str(tx_corpus.pre_path(scripts_needed_cases.PV).relative_to(rel)): _sha(
                tx_corpus.pre_path(scripts_needed_cases.PV)
            ),
        }
    vibe_meta = scripts_needed_preview.load_meta_file()
    return {
        str(scripts_needed_preview.ROWS.relative_to(rel)): _sha(scripts_needed_preview.ROWS),
        "preview": vibe_meta["inputs_sha256"],
    }


def ask(questions: Sequence[Question]) -> tuple[list[dict[str, Any]], str]:
    """Haskell's answers, from one pinned oracle container; and the image ID."""
    from vibe.tools.oracle.ledger import LedgerOracleError, SubprocessLedgerOracle

    with SubprocessLedgerOracle() as o:
        if "scripts_needed" not in o.version().get("ops", []):  # type: ignore[operator]
            raise LedgerOracleError("the oracle image has no scripts_needed op (needs e7)")
        rows = [answer_row(q, o.scripts_needed_detailed(q.tx, q.utxo)) for q in questions]
        assert o.image_id is not None
        return rows, o.image_id


def main(argv: list[str] | None = None) -> int:
    """``--freeze`` Haskell's answers for one set, or ``--check`` fresh ones against them."""
    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    p.add_argument("set", choices=sorted(SETS))
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--freeze", action="store_true")
    g.add_argument("--check", action="store_true")
    args = p.parse_args(argv)
    if args.set == "cases":
        questions = case_questions()
    else:
        inputs = scripts_needed_preview.inputs_from_env()
        if inputs is None:
            print(f"set {', '.join(scripts_needed_preview.ENV)}", file=sys.stderr)
            return 2
        questions = preview_questions(inputs)
    rows, image = ask(questions)
    data = _gz("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows).encode())
    meta = {
        "module": "m7.4.7",
        "check": f"python -m vibe.tools.conformance.scripts_needed_haskell {args.set} --check",
        "oracle": {"image_id": image, "op": "scripts_needed", "target": "cardano-node 11.2.4"},
        "inputs_sha256": _inputs(args.set),
        "counts": summary(rows, questions),
        "rows_sha256": hashlib.sha256(data).hexdigest(),
    }
    for r, q in zip(rows, questions, strict=True):
        for d in disagreements(r, q.vibe, q.vibe_hashes):
            print(f"{args.set} n={q.n} txid={q.txid}: {d}")
    rows_path, meta_path = files(args.set)
    if args.check:
        ok = rows_path.read_bytes() == data and load_meta(args.set)["counts"] == meta["counts"]
        print("every frozen answer agrees" if ok else "the answers differ")
        return 0 if ok else 1
    rows_path.write_bytes(data)
    meta_path.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(json.dumps(meta["counts"], sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
