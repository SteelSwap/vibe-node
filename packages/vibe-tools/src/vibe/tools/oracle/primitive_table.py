"""Run the binary-decoder corpus through the ledger oracle and freeze the verdicts.

The corpus is ``packages/vibe-cardano/tests/binary/primitive_corpus.py``
(module m7.1.1): crafted byte strings, each run with one cardano-ledger-binary
decoder at one or more protocol versions. ``to_jsonl()`` writes it as one
``{id, decoder, version, cbor, expect, why, oracle_pending}`` row per
(case, version). This driver sends every row to the oracle's
``decode_primitive`` endpoint, which runs
``decodeFullDecoder version label <decoder> bytes`` with the cardano-node
11.2.4 libraries (cardano-ledger-binary 1.10.1.0
``Cardano/Ledger/Binary/Decoding.hs:109-127``; infra/ledger-oracle
``LedgerOracle.Primitive``), and writes the answers as a frozen golden table:

    {"id", "decoder", "version", "cbor", "verdict": {"ok": true, "value": ...}}
    {"id", "decoder", "version", "cbor", "verdict": {"ok": false, "error": {"kind", "text"}}}

``kind`` is ``DeserialiseFailure`` or ``Leftover``. Offline tests compare the
corpus and vibe's decoder with this table, so CI needs no oracle.

Usage (needs the oracle image, see infra/ledger-oracle/README.md)::

    python -m vibe.tools.oracle.primitive_table            # rewrite the golden table
    python -m vibe.tools.oracle.primitive_table --check    # compare, write nothing

``--corpus`` and ``--out`` run another corpus of the same row shape, e.g. the
Term-keyed map corpus (``term_ord_corpus.py`` into
``golden/term_ord.oracle.jsonl``, VNODE-624). A corpus whose ``expect`` is a
projection of the oracle's value defines ``project_value(value)``.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path
from types import ModuleType

from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable

REPO = Path(__file__).resolve().parents[6]
CORPUS = REPO / "packages/vibe-cardano/tests/binary/primitive_corpus.py"
GOLDEN = REPO / "packages/vibe-cardano/tests/binary/golden/primitive_decoders.oracle.jsonl"

FAIL = "FAIL"
LEFTOVER = "LEFTOVER"
ERROR_KIND = {"DeserialiseFailure": FAIL, "Leftover": LEFTOVER}


def load_corpus(path: Path = CORPUS) -> ModuleType:
    """Import the corpus module from its file (it is test code, not a package)."""
    spec = importlib.util.spec_from_file_location("primitive_corpus", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot import {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up here
    spec.loader.exec_module(module)
    return module


def corpus_rows(corpus: ModuleType) -> list[dict[str, object]]:
    """The corpus as the oracle reads it (``to_jsonl()``)."""
    return [json.loads(line) for line in corpus.to_jsonl().splitlines() if line]


def run_oracle(
    rows: Iterable[dict[str, object]], oracle: SubprocessLedgerOracle
) -> Iterator[dict[str, object]]:
    """Ask the oracle for every row's verdict."""
    for row in rows:
        a = oracle.decode_primitive(
            str(row["decoder"]),
            int(row["version"]),  # type: ignore[arg-type]
            bytes.fromhex(str(row["cbor"])),
            label=str(row["id"]),
        )
        verdict: dict[str, object] = (
            {"ok": True, "value": a.value}
            if a.ok
            else {"ok": False, "error": {"kind": a.error_kind, "text": a.error_text}}
        )
        yield {
            "id": row["id"],
            "decoder": row["decoder"],
            "version": row["version"],
            "cbor": row["cbor"],
            "verdict": verdict,
        }


def expectation(verdict: dict[str, object]) -> object:
    """A verdict in the corpus's ``expect`` vocabulary (a value, FAIL or LEFTOVER)."""
    if verdict["ok"]:
        return verdict["value"]
    error = verdict["error"]
    assert isinstance(error, dict)
    return ERROR_KIND.get(str(error["kind"]), f"unexpected error kind {error['kind']}")


def same(a: object, b: object) -> bool:
    """JSON equality where 1 == 1.0 but True is not 1 (bools are their own type)."""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b, strict=True))
    return a == b


def read_golden(path: Path = GOLDEN) -> list[dict[str, object]]:
    """The frozen oracle table."""
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def main(argv: list[str] | None = None) -> int:
    """Rewrite (or ``--check``) the golden table from a live oracle run."""
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--image", default=DEFAULT_IMAGE)
    p.add_argument("--corpus", type=Path, default=CORPUS)
    p.add_argument("--out", type=Path, default=GOLDEN)
    p.add_argument("--check", action="store_true", help="compare with --out, write nothing")
    args = p.parse_args(argv)

    corpus = load_corpus(args.corpus)
    project = getattr(corpus, "project_value", lambda v: v)
    rows = corpus_rows(corpus)
    with SubprocessLedgerOracle(image=args.image) as oracle:
        version = oracle.version()
        answers = list(run_oracle(rows, oracle))
        iid = oracle.image_id
    mismatched = [
        (r["id"], r["version"], r["expect"], project(expectation(a["verdict"])))  # type: ignore[arg-type]
        for r, a in zip(rows, answers, strict=True)
        if not same(r["expect"], project(expectation(a["verdict"])))  # type: ignore[arg-type]
    ]
    for case_id, v, want, got in mismatched:
        print(f"corpus disagrees with the oracle: {case_id} v{v}: expect {want!r}, oracle {got!r}")
    text = "".join(json.dumps(a, sort_keys=True) + "\n" for a in answers)
    if args.check:
        frozen = args.out.read_text() if args.out.exists() else ""
        if frozen != text:
            print(f"{args.out} differs from the oracle run")
            return 1
        print(f"{len(answers)} rows match {args.out} ({version.get('target')})")
        return 0
    require_freezable(iid)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text)
    print(f"wrote {len(answers)} rows to {args.out}; {len(mismatched)} corpus disagreements")
    return 0


if __name__ == "__main__":
    sys.exit(main())
