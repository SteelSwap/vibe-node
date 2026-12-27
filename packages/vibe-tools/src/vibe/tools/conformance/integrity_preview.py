"""The script integrity hash of real preview transactions, against Haskell's verdicts (m7.4.8).

VNODE-478's acceptance: for every Plutus transaction of a preview sample, the script
integrity hash vibe computes (``mkScriptIntegrity pp tx langs``,
eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Tx.hs:457-476, through
:func:`vibe.cardano.ledger.eras.conway.rules.utxow.mk_script_integrity_tx`) equals the
one on chain. Haskell's verdict: every transaction of the M7.4.25 preview replay window
is in a block cardano-node 11.2.4 validated (db-analyser 11.2.4 replayed A to B, and the
pinned e5 oracle's ``tickThenApply`` of the window ends in B:
tests/conformance/vectors/block/preview-replay), so it passed UTXOW's
``checkScriptIntegrityHash`` (eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Rules/
Utxow.hs:278-298), which fails on any difference between the body's hash and
Haskell's ``hashScriptIntegrity <$> mkScriptIntegrity`` (``PPViewHashesDontMatch``
below protocol version 11, ``ScriptIntegrityHashMismatch`` from 11). The on-chain hash
is Haskell's.

Inputs per transaction, as Haskell's UTXOW takes them:

* ``pp``: the ledger state's current parameters at the block. The window crosses one
  epoch boundary; the blocks before it are judged under snapshot A's parameters and
  those after under snapshot B's (no parameter changes inside an epoch). The boundary is
  the first slot of B's epoch (preview: 86,400-slot epochs from slot 0; checked against
  both snapshots' ``nesEL``).
* ``langs``: ``asatPlutusLanguagesUsed`` (the languages of the needed scripts that are
  provided Plutus scripts), :func:`~vibe.cardano.ledger.eras.conway.rules.utxow.st_ann_tx_fields`
  on the UTxO the transaction was judged against
  (:func:`vibe.tools.conformance.scripts_needed_preview.iter_txs`).

Frozen (tests/conformance/vectors/ledger/integrity-preview/rows.jsonl.gz,
``python -m vibe.tools.conformance.integrity_preview --freeze``): per transaction its
slot, TxId, the parameters' snapshot, the languages, the on-chain hash and vibe's. The
inputs (VIBE_PREVIEW_DB, VIBE_PREVIEW_SNAPSHOT_A, VIBE_PREVIEW_SNAPSHOT_B) are the M7.4.25
replay's, checked against its frozen SHA-256s; none is in the repository.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import sys
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from vibe.tools.conformance import scripts_needed_preview as snp
from vibe.tools.oracle.replay_vectors import ReplayInputs, load_meta

__all__ = ["META", "OUT", "ROWS", "load_meta_file", "load_rows", "main", "rows", "summary"]

REPO = Path(__file__).resolve().parents[6]
OUT = REPO / "tests/conformance/vectors/ledger/integrity-preview"
ROWS = OUT / "rows.jsonl.gz"
META = OUT / "rows.meta.json"
EPOCH_LENGTH = 86_400
"""Preview's epoch length; every era from slot 0 (checked by :func:`_pparams`)."""


def _pparams(snapshot: Path) -> tuple[int, Any]:
    """A snapshot's ``nesEL`` and current ``PParams``."""
    from vibe.cardano.consensus.shelley.snapshot_codec import decode_snapshot_state
    from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state
    from vibe.tools.oracle.replay_vectors import snapshot_slot

    st = decode_snapshot_state((snapshot / "state").read_bytes())
    nes = st.ledger_state.current.current_state.shelley_ledger_state
    epoch = int(nes.nes_el)
    if epoch != snapshot_slot(snapshot) // EPOCH_LENGTH:
        raise ValueError(f"{snapshot.name}: epoch {epoch} is not slot // {EPOCH_LENGTH}")
    return epoch, cur_pparams_epoch_state(nes.nes_es)


def rows(inputs: ReplayInputs) -> Iterator[dict[str, Any]]:
    """Every transaction of the window, in chain order, with both hashes."""
    from vibe.cardano.ledger.eras.conway.rules.utxow import (
        mk_script_integrity_tx,
        st_ann_tx_fields,
    )

    assert inputs.end_snapshot is not None
    epoch_a, pp_a = _pparams(inputs.snapshot)
    epoch_b, pp_b = _pparams(inputs.end_snapshot)
    if epoch_b - epoch_a > 1:
        raise ValueError("the window crosses more than one epoch boundary")
    boundary = epoch_b * EPOCH_LENGTH
    for n, (b, tx, view) in enumerate(snp.iter_txs(inputs)):
        which = "b" if b.slot >= boundary else "a"
        pp = pp_b if which == "b" else pp_a
        _, _, langs = st_ann_tx_fields(view, tx)
        si = mk_script_integrity_tx(pp, tx, langs)
        vibe = None if si is None else hashlib.blake2b(si.original_bytes, digest_size=32).digest()
        chain = tx.body.raw.script_integrity_hash
        yield {
            "n": n,
            "slot": b.slot,
            "txid": bytes(tx.body.tx_id()).hex(),
            "is_valid": bool(tx.is_valid),
            "pparams": which,
            "protocol_version": int(pp.cpp_protocol_version.major),
            "langs": sorted(int(lang) for lang in langs),
            "on_chain": None if chain is None else bytes(chain).hex(),
            "vibe": None if vibe is None else vibe.hex(),
        }


def summary(rs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    plutus = [r for r in rs if r["langs"]]
    return {
        "txs": len(rs),
        "plutus_txs": len(plutus),
        "with_integrity_hash": sum(r["on_chain"] is not None for r in rs),
        "by_language": {str(lang): sum(lang in r["langs"] for r in rs) for lang in (0, 1, 2)},
        "multi_language": sum(len(r["langs"]) > 1 for r in rs),
        "after_the_boundary": sum(r["pparams"] == "b" for r in rs),
        "is_valid_false": sum(not r["is_valid"] for r in rs),
        "protocol_versions": sorted({r["protocol_version"] for r in rs}),
        "disagreements": sum(r["on_chain"] != r["vibe"] for r in rs),
    }


def load_rows() -> list[dict[str, Any]]:
    return [json.loads(x) for x in gzip.decompress(ROWS.read_bytes()).decode().splitlines() if x]


def load_meta_file() -> dict[str, Any]:
    return json.loads(META.read_text())  # type: ignore[no-any-return]


def main(argv: list[str] | None = None) -> int:
    """``--freeze`` the rows, or ``--check`` a fresh computation against them."""
    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--freeze", action="store_true")
    g.add_argument("--check", action="store_true")
    args = p.parse_args(argv)
    inputs = snp.inputs_from_env()
    if inputs is None:
        print(f"set {', '.join(snp.ENV)}", file=sys.stderr)
        return 2
    rs = list(rows(inputs))
    data = gzip.compress(
        "".join(json.dumps(r, sort_keys=True) + "\n" for r in rs).encode(),
        compresslevel=9,
        mtime=0,
    )
    replay = load_meta(snp.REPLAY)
    meta = {
        "module": "m7.4.8",
        "check": "python -m vibe.tools.conformance.integrity_preview --check",
        "haskell": {
            "verdict": "every transaction accepted (checkScriptIntegrityHash passed): its block "
            "is on the chain db-analyser 11.2.4 replayed from A to B, and the e5 oracle's "
            "tickThenApply of the window ends in B",
            "replay_meta": str((snp.REPLAY / "replay.meta.json").relative_to(REPO)),
            "oracle_image_id": replay["oracle"]["image_id"],
        },
        "inputs_sha256": {
            "start_snapshot": replay["files"]["start_snapshot"],
            "chunks": replay["files"]["chunks"],
        },
        "sources_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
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
