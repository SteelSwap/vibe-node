"""Signed Conway cases whose needed script comes from a spent output's reference script (M7.4.8).

Module M7.4.8 (VNODE-478), finding LTX-10's held row: nothing pinned that
``getBabbageScriptsProvided`` takes the reference scripts of the outputs the *spending*
inputs point at, not only the reference inputs' (``referenceInputs ∪ inputs``,
cardano-ledger 8af7a3a9 eras/babbage/impl/src/Cardano/Ledger/Babbage/UTxO.hs:136-148).
A mutant of vibe's ``get_babbage_scripts_provided`` that dropped the spending inputs
survived every test and the preview sweep: no transaction there takes a needed script
from an output it spends.

These cases do, on the gate corpus's derived devnet states (PV 10 and 11,
:func:`vibe.tools.conformance.tx_corpus.derive_snapshot`) with its keys and planted
outputs (:mod:`vibe.tools.conformance.tx_corpus_gen`), so vibe's side starts from the
corpus's frozen pre-state. Each needed script is in no witness set:

* ``plutus-spend-script-from-spent-input``: a planted PlutusV3 output spent with its
  redeemer and collateral, the script coming only from planted output 105 (``u15``'s,
  carrying that script as its reference script), which the transaction also spends;
* ``mint-script-from-spent-input``: a mint under the policy of planted output 100's
  native reference script (``RequireAnyOf`` of ``u3``'s signature), output 100 spent;
* ``mint-script-from-reference-input``: the same mint with output 100 a reference input
  (the reference-input half of the union, for contrast);
* ``mint-script-missing``: the same mint with output 100 neither spent nor referenced.

The verdicts, not the case names, are the expected answers: each is Haskell's ``applyTx``
answer from the pinned image (its ID in ``meta.json``). The scripts these cases spend
from or mint with count in the reference-script fee (``txNonDistinctRefScriptsSize``
over ``referenceInputs ∪ inputs``, Conway/UTxO.hs), which the drafts pay.

Usage (needs the pinned oracle image, infra/ledger-oracle/README.md)::

    python -m vibe.tools.conformance.scripts_provided_cases --freeze
    python -m vibe.tools.conformance.scripts_provided_cases --check
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from vibe.tools.conformance import tx_corpus, tx_corpus_gen
from vibe.tools.conformance import tx_corpus_gen as g

REPO = tx_corpus.REPO
OUT = REPO / "tests/conformance/vectors/ledger/scripts-provided"
CASES = OUT / "cases.jsonl"
META = OUT / "meta.json"
IMAGE = "vibe-node/ledger-oracle:11.2.4-e7"

#: Planted output 100: ``u15``'s, carrying ``ns_big(1028)`` (``RequireAnyOf`` of ``u3``'s
#: signature clause) as its reference script.
REF_NATIVE_IX = 100
#: Planted output 105: ``u15``'s, carrying the PlutusV3 script of outputs 90-93.
REF_PLUTUS_IX = 105
#: The policy of output 100's reference script, and the token the mint cases mint.
POLICY = g.script_hash(g.PLANTED[REF_NATIVE_IX].script[1])  # type: ignore[index]
TOKEN = {POLICY: {b"provided": 1}}


_BUILDERS: dict[str, Callable[[Any, tx_corpus_gen.Ctx], bytes]] = {}


def case(fn: Callable[[Any, tx_corpus_gen.Ctx], Any]) -> Callable[[Any, tx_corpus_gen.Ctx], Any]:
    """Register a case under its function name (leading ``_`` dropped)."""
    name = fn.__name__.lstrip("_").replace("_", "-")

    def build(rng: Any, ctx: tx_corpus_gen.Ctx) -> bytes:
        return g.finish(fn(rng, ctx), ctx, rng)

    if name in _BUILDERS:
        raise ValueError(f"duplicate case {name}")
    _BUILDERS[name] = build
    return fn


@case
def _plutus_spend_script_from_spent_input(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    d = g._plutus(rng, ctx)
    # The script is no witness: output 105, spent, carries it. Inputs sort by index
    # under the one planted TxId, so the script input's redeemer index is unchanged.
    d.plutus_v3.clear()
    d.inputs.append(REF_PLUTUS_IX)
    d.signers.add(g.PLANTED[REF_PLUTUS_IX].owner)  # type: ignore[arg-type]
    d.ref_size += g.PLANTED[REF_PLUTUS_IX].ref_size
    return d


def _mint(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    d = g.base(rng, ctx, n_in=1)
    d.mint = {p: dict(ns) for p, ns in TOKEN.items()}
    d.signers.add("u3")  # RequireAnyOf [RequireSignature u3, ...]
    return d


@case
def _mint_script_from_spent_input(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    d = _mint(rng, ctx)
    d.inputs.append(REF_NATIVE_IX)
    d.signers.add(g.PLANTED[REF_NATIVE_IX].owner)  # type: ignore[arg-type]
    d.ref_size += g.PLANTED[REF_NATIVE_IX].ref_size
    return d


@case
def _mint_script_from_reference_input(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    d = _mint(rng, ctx)
    d.fields[18] = g.set_of([g.pin(REF_NATIVE_IX)])
    d.ref_size += g.PLANTED[REF_NATIVE_IX].ref_size
    return d


@case
def _mint_script_missing(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    return _mint(rng, ctx)


def names() -> list[str]:
    return list(_BUILDERS)


def build(name: str, ctx: tx_corpus_gen.Ctx | None = None) -> bytes:
    """The bytes of case ``name``: a function of the generator's seed and the case name."""
    c = ctx if ctx is not None else tx_corpus.context()
    return _BUILDERS[name](g.case_rng(g.SEED, f"m7.4.8/{name}", 0), c)


def cases() -> list[dict[str, Any]]:
    """Every case as a corpus-style row (``generated`` family, judged on the ticked state)."""
    ctx = tx_corpus.context()
    return [
        {
            "n": n,
            "family": "generated",
            "cls": "scripts_provided",
            "kind": name,
            "index": 0,
            "base_n": None,
            "cbor": build(name, ctx).hex(),
        }
        for n, name in enumerate(names())
    ]


# ---------------------------------------------------------------------------
# Freezing
# ---------------------------------------------------------------------------


def compute(image: str, work: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Every case through ``applyTx`` at PV 10 and 11; ``(rows, meta)``."""
    from vibe.tools.oracle.ledger import SubprocessLedgerOracle

    rows = cases()
    out = [{"name": r["kind"], "cbor": r["cbor"]} for r in rows]
    states: dict[str, Any] = {}
    frozen = json.loads(tx_corpus.META.read_text())["states"]
    with SubprocessLedgerOracle(
        image=image, mounts=[str(tx_corpus.FIXTURE.resolve()), str(work.resolve())]
    ) as oracle:
        txids, _ = tx_corpus.decodes(oracle, rows)
        for pv in tx_corpus.PVS:
            snap = tx_corpus.derive_snapshot(work, pv)
            verdicts, pre = tx_corpus.judge(oracle, snap, rows, txids)
            sha = hashlib.sha256(pre).hexdigest()
            if sha != frozen[f"pv{pv}"]["pre_nes_sha256"]:
                raise ValueError(f"pv{pv}: the ticked state is not the gate corpus's")
            for o, v in zip(out, verdicts, strict=True):
                v = {k: x for k, x in v.items() if k not in ("n", "post_nes_sha256")}
                o[f"pv{pv}"] = v
            states[f"pv{pv}"] = {"protocol_version": [pv, 0], "pre_nes_sha256": sha}
        iid = oracle.image_id
        target = oracle.version().get("target")
    meta = {
        "module": "m7.4.8",
        "check": "python -m vibe.tools.conformance.scripts_provided_cases --check",
        "oracle": {"image_id": iid, "target": target},
        "states": states,
        "pre_state": "tests/conformance/differential/tx/corpus/pv<N>/pre.nes.cbor.gz",
        "covers": ["cases.jsonl"],
        "generator": {
            "seed": g.SEED,
            "sources_sha256": {
                str(Path(m.__file__).resolve().relative_to(REPO)): hashlib.sha256(
                    Path(m.__file__).read_bytes()  # type: ignore[arg-type]
                ).hexdigest()
                for m in (tx_corpus_gen, sys.modules[__name__])
            },
        },
        "cases": len(out),
    }
    return out, meta


def _rows_bytes(rows: Sequence[dict[str, Any]]) -> bytes:
    return "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows).encode()


def load() -> list[dict[str, Any]]:
    return [json.loads(x) for x in CASES.read_text().splitlines() if x]


def main(argv: list[str] | None = None) -> int:
    from vibe.tools.oracle.ledger import require_freezable

    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    m = p.add_mutually_exclusive_group(required=True)
    m.add_argument("--freeze", action="store_true")
    m.add_argument("--check", action="store_true")
    p.add_argument("--image", default=os.environ.get("VIBE_LEDGER_ORACLE_IMAGE", IMAGE))
    args = p.parse_args(argv)
    work = Path(tempfile.mkdtemp(prefix="vibe-m748-"))
    try:
        rows, meta = compute(args.image, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    data = _rows_bytes(rows)
    if args.check:
        if CASES.read_bytes() != data:
            print("the oracle's answers differ from the frozen rows", file=sys.stderr)
            return 1
        print(f"{len(rows)} rows match")
        return 0
    meta["oracle"]["image_id"] = require_freezable(meta["oracle"]["image_id"])
    meta["cases_sha256"] = hashlib.sha256(data).hexdigest()
    OUT.mkdir(parents=True, exist_ok=True)
    CASES.write_bytes(data)
    META.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(f"froze {len(rows)} cases x {len(tx_corpus.PVS)} PVs with {meta['oracle']['image_id']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
