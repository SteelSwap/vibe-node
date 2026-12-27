"""``getConwayScriptsNeeded`` over real preview transactions, against Haskell's verdicts (m7.4.7).

VNODE-469's acceptance asks that vibe's scripts-needed sets equal Haskell's
``getScriptsNeeded`` for every transaction of a preview sample of at least 500.
This module's rows are the evidence of Haskell's verdicts; the direct comparison
with Haskell's own list, the pinned e7 image's ``scripts_needed`` asked over the
UTxO :func:`iter_txs` gives, is :mod:`vibe.tools.conformance.scripts_needed_haskell`.
Haskell's verdict: every transaction here is in a
block that cardano-node 11.2.4 validated (db-analyser 11.2.4 replayed the
window from snapshot A to snapshot B, and the pinned e5 oracle replayed it with
``tickThenApply`` to the same end state: tests/conformance/vectors/block/
preview-replay). A transaction Haskell accepts has passed two UTXOW checks that
read ``getScriptsNeeded`` directly:

* ``babbageMissingScripts`` (eras/babbage/impl/src/Cardano/Ledger/Babbage/
  Rules/Utxow.hs:208-223, called at :366-369): with ``sNeeded`` the needed
  hashes, ``sRefs`` the reference scripts of ``referenceInputs ∪ inputs``
  (``getReferenceScripts``, Babbage/UTxO.hs:150-166) and ``sReceived`` the
  witness set's scripts, neither ``sReceived \\ (sNeeded \\ sRefs)`` nor
  ``(sNeeded \\ sRefs) \\ sReceived`` has an element; so
  ``sNeeded \\ sRefs == sReceived``.
* ``hasExactSetOfRedeemers`` (eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Rules/
  Utxow.hs:251-274): the redeemer keys are exactly ``toAsIx`` of every needed
  purpose whose script is a provided Plutus script; so every Plutus purpose's
  tag and index (``zipAsIxItem``, Alonzo/UTxO.hs:364-368) is pinned.

:func:`analyse` computes vibe's needed set for one transaction on the UTxO it
was judged against (vibe's own decoding of snapshot A's ``tables`` file, plus
the outputs of the window's earlier transactions: ``txouts``, or the collateral
return of an ``IsValid = False`` one, Babbage/Rules/Utxos.hs) and both sides of
both equations. It does not see the needed hashes that a reference script
provides and that no redeemer names (a native script behind a reference input),
and not the indices of native-script purposes; neither reaches a Haskell
verdict except through ``validateFailedBabbageScripts``, which runs only on the
needed scripts that are provided. The direct comparison, Haskell's own
``getScriptsNeeded`` list, covers them (:mod:`vibe.tools.conformance.scripts_needed_haskell`).

Frozen (tests/conformance/vectors/ledger/scripts-needed-preview/rows.jsonl.gz,
``python -m vibe.tools.conformance.scripts_needed_preview --freeze``): per
transaction its slot, block hash, TxId, the SHA-256 of its bytes and of its
restricted UTxO (``EncCBOR (UTxO era)`` of the entries for its inputs,
reference inputs and collateral), the witness scripts, reference scripts and
redeemer keys Haskell's verdict was taken on, and vibe's needed list. The
inputs (VIBE_PREVIEW_DB, VIBE_PREVIEW_SNAPSHOT_A, VIBE_PREVIEW_SNAPSHOT_B) are
the M7.4.25 preview replay's and are checked against its frozen SHA-256s; none
is in the repository.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections import ChainMap, Counter
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from vibe.tools.oracle.replay_vectors import ReplayInputs, check_inputs, iter_frozen, load_meta

__all__ = [
    "ENV",
    "OUT",
    "REPLAY",
    "analyse",
    "inputs_from_env",
    "iter_txs",
    "load_meta_file",
    "load_rows",
    "main",
    "restricted_utxo_cbor",
    "rows",
]

REPO = Path(__file__).resolve().parents[6]
OUT = REPO / "tests/conformance/vectors/ledger/scripts-needed-preview"
ROWS = OUT / "rows.jsonl.gz"
META = OUT / "rows.meta.json"
REPLAY = REPO / "tests/conformance/vectors/block/preview-replay"
CONFIG = REPO / "infra/preview-deploy/haskell-preview/config/config.json"
ENV = ("VIBE_PREVIEW_DB", "VIBE_PREVIEW_SNAPSHOT_A", "VIBE_PREVIEW_SNAPSHOT_B")
#: The acceptance's sample size; the window holds more and all are analysed.
SAMPLE = 500


def inputs_from_env() -> ReplayInputs | None:
    """The preview replay's inputs the environment names, or ``None`` when one is unset."""
    env = [os.environ.get(v) for v in ENV]
    if not all(env):
        return None
    db, a, b = (Path(str(p)) for p in env)
    immutable = db / "immutable" if (db / "immutable").is_dir() else db
    return ReplayInputs(Path(a), immutable, CONFIG, load_meta(REPLAY)["end_slot"], Path(b))


def _hex_set(xs: Any) -> list[str]:
    return sorted(bytes(x).hex() for x in xs)


def analyse(utxo: Any, tx: Any) -> dict[str, Any]:
    """Vibe's ``getConwayScriptsNeeded`` of ``tx`` on ``utxo`` and the sets Haskell's UTXOW
    checked it against (module docstring).
    """
    from vibe.cardano.ledger.eras.alonzo.scripts import PlutusScript
    from vibe.cardano.ledger.eras.babbage.utxo import get_reference_scripts
    from vibe.cardano.ledger.eras.conway.rules.utxow import tx_wits_fields
    from vibe.cardano.ledger.eras.conway.utxo import (
        get_conway_scripts_needed,
        get_scripts_hashes_needed,
    )

    body = tx.body.raw
    wits = tx_wits_fields(tx)
    needed = get_conway_scripts_needed(utxo, body)
    refs = get_reference_scripts(utxo, set(body.reference_inputs) | set(body.spend_inputs))
    provided = {**dict(wits.script_tx_wits), **refs}
    s_needed = get_scripts_hashes_needed(needed)
    plutus_ptrs = sorted(
        {p.as_ix() for p, h in needed if isinstance(provided.get(h), PlutusScript)}
    )
    return {
        "needed": [[int(p.tag), p.as_ix_item.as_index, bytes(h).hex()] for p, h in needed],
        "needed_non_refs": _hex_set(s_needed - set(refs)),
        "witness_scripts": _hex_set(wits.script_tx_wits),
        "reference_scripts": _hex_set(refs),
        "plutus_pointers": [list(p) for p in plutus_ptrs],
        "redeemers": [list(k) for k in wits.rdmrs_keys],
    }


def restricted_utxo_cbor(utxo: Any, tx: Any, version: int) -> bytes:
    """``EncCBOR (UTxO era)`` of ``utxo`` restricted to the transaction's inputs, reference
    inputs and collateral (what its verdict reads; the UTxO a ``scripts_needed`` question
    carries).
    """
    from vibe.tools.conformance.blockdiff import _enc_utxo

    body = tx.body.raw
    keys = set(body.spend_inputs) | set(body.reference_inputs) | set(body.collateral_inputs)
    outs = utxo.un_utxo
    entries = sorted(
        ((k, outs[k]) for k in keys if k in outs),
        key=lambda kv: (bytes(kv[0].transaction_id), kv[0].index),
    )
    return _enc_utxo(entries, version)


def restricted_utxo_sha256(utxo: Any, tx: Any, version: int) -> str:
    """SHA-256 of :func:`restricted_utxo_cbor`."""
    return hashlib.sha256(restricted_utxo_cbor(utxo, tx, version)).hexdigest()


def iter_txs(inputs: ReplayInputs) -> Iterator[tuple[Any, Any, Any]]:
    """``(block, tx, utxo)`` for every transaction of the replay window, in chain order:
    ``utxo`` is the UTxO the transaction was judged against (snapshot A's table plus the
    window's earlier outputs), valid while the caller handles this transaction (raises
    unless every input is the frozen one).
    """
    from vibe.cardano.core_types import TxIn
    from vibe.cardano.ledger.core.state.utxo import UTxO, txouts
    from vibe.cardano.ledger.core.tx_out import tx_out_from_wire
    from vibe.cardano.ledger.eras.conway.rules.bbody import tx_seq_block_body
    from vibe.tools.conformance.blockdiff import LibraryExtLedgerSink, decode_hard_fork_block

    bad = check_inputs(inputs, load_meta(REPLAY))
    if bad:
        raise ValueError(f"the preview inputs are not the frozen ones: {bad}")
    sink = LibraryExtLedgerSink(inputs.config)
    st = sink.load_state(inputs.snapshot)
    added: dict[Any, Any] = {}
    view = UTxO(ChainMap(added, st.utxo))  # type: ignore[arg-type]
    for b, _ in iter_frozen(REPLAY, inputs):
        blk = decode_hard_fork_block(b.raw)
        body = blk.block.shelley_block_raw.block_body
        for tx in tx_seq_block_body(body) if body.abb_tx_bodies else ():
            raw = tx.body.raw
            yield b, tx, view
            if tx.is_valid:
                added.update(txouts(tx.body).un_utxo)
            elif raw.collateral_return is not None:
                ix = TxIn(tx.body.tx_id(), len(raw.outputs))
                added[ix] = tx_out_from_wire(raw.collateral_return.value)


def rows(inputs: ReplayInputs) -> Iterator[dict[str, Any]]:
    """Every transaction of the replay window, in chain order, analysed (raises unless every
    input is the frozen one).
    """
    for n, (b, tx, view) in enumerate(iter_txs(inputs)):
        yield {
            "n": n,
            "slot": b.slot,
            "block_hash": b.hash.hex(),
            "txid": bytes(tx.body.tx_id()).hex(),
            "is_valid": bool(tx.is_valid),
            "tx_sha256": hashlib.sha256(tx.to_cbor()).hexdigest(),
            "utxo_sha256": restricted_utxo_sha256(view, tx, 9),
            "haskell": "accepted",
            **analyse(view, tx),
        }


def haskell_disagreements(row: Mapping[str, Any]) -> list[str]:
    """The UTXOW checks Haskell's acceptance implies that vibe's needed set breaks."""
    out = []
    if row["needed_non_refs"] != row["witness_scripts"]:
        out.append("babbageMissingScripts: sNeeded \\ sRefs /= sReceived")
    if row["plutus_pointers"] != row["redeemers"]:
        out.append("hasExactSetOfRedeemers: Plutus purposes /= redeemer keys")
    return out


def summary(rs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    tags: Counter[int] = Counter()
    for r in rs:
        tags.update(t for t, _, _ in r["needed"])
    return {
        "txs": len(rs),
        "blocks": len({r["block_hash"] for r in rs}),
        "is_valid_false": sum(not r["is_valid"] for r in rs),
        "with_scripts_needed": sum(bool(r["needed"]) for r in rs),
        "with_redeemers": sum(bool(r["redeemers"]) for r in rs),
        "with_reference_scripts": sum(bool(r["reference_scripts"]) for r in rs),
        "with_witness_scripts": sum(bool(r["witness_scripts"]) for r in rs),
        "needed_by_purpose": {str(k): v for k, v in sorted(tags.items())},
        "disagreements": sum(bool(haskell_disagreements(r)) for r in rs),
    }


def _gz(data: bytes) -> bytes:
    import gzip

    return gzip.compress(data, compresslevel=9, mtime=0)


def load_rows() -> list[dict[str, Any]]:
    import gzip

    return [json.loads(x) for x in gzip.decompress(ROWS.read_bytes()).decode().splitlines() if x]


def load_meta_file() -> dict[str, Any]:
    return json.loads(META.read_text())  # type: ignore[no-any-return]


def main(argv: list[str] | None = None) -> int:
    """``--freeze`` the analysed rows, or ``--check`` a fresh analysis against them."""
    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--freeze", action="store_true")
    g.add_argument("--check", action="store_true")
    args = p.parse_args(argv)
    inputs = inputs_from_env()
    if inputs is None:
        print(f"set {', '.join(ENV)}", file=sys.stderr)
        return 2
    rs = list(rows(inputs))
    data = _gz("".join(json.dumps(r, sort_keys=True) + "\n" for r in rs).encode())
    replay = load_meta(REPLAY)
    meta = {
        "module": "m7.4.7",
        "check": "python -m vibe.tools.conformance.scripts_needed_preview --check",
        "haskell": {
            "verdict": "every transaction accepted: its block is on the chain db-analyser 11.2.4 "
            "replayed from A to B, and the e5 oracle's tickThenApply of the window ends in B",
            "replay_meta": str((REPLAY / "replay.meta.json").relative_to(REPO)),
            "oracle_image_id": replay["oracle"]["image_id"],
        },
        "inputs_sha256": {
            "start_snapshot": replay["files"]["start_snapshot"],
            "chunks": replay["files"]["chunks"],
        },
        "sample": SAMPLE,
        "counts": summary(rs),
        "rows_sha256": hashlib.sha256(data).hexdigest(),
    }
    if args.check:
        ok = ROWS.read_bytes() == data and load_meta_file()["counts"] == meta["counts"]
        print("every frozen row agrees" if ok else "the rows differ")
        return 0 if ok else 1
    OUT.mkdir(parents=True, exist_ok=True)
    ROWS.write_bytes(data)
    META.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(json.dumps(meta["counts"], sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
