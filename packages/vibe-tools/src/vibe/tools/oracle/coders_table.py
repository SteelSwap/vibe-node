"""Run the encoder and Coders corpus through the ledger oracle and freeze the answers.

The corpus is ``packages/vibe-cardano/tests/binary/coders_corpus.py`` (module
m7.1.3). ``to_jsonl()`` writes one oracle request per (case, version):
``encode_primitive`` rows (an encoder and a JSON value) and
``decode_primitive`` rows (a Coders decoder and input bytes), and ``decode``
rows (a transaction or body for ``hash_from_original_bytes``). The oracle
(infra/ledger-oracle ``LedgerOracle.Coders``) answers with the cardano-node
11.2.4 libraries, cardano-ledger-binary 1.10.1.0 and cborg 0.2.10.0:

    {"op": "encode_primitive", "id", "encoder", "version", "value", "cbor": hex}
    {"op": "decode_primitive", "id", "decoder", "version", "cbor",
     "verdict": {"ok": true, "value": ...} | {"ok": false, "error": {"kind", "text"}}}
    {"op": "decode", "id", "kind", "era", "cbor", "ok", "hash", "hash_kind", "error"}

The ``decode`` rows are ``MEMO_CASES``: the ``TxId`` Haskell takes over the
original bytes of non-canonically written Conway transactions.

The table is frozen in ``packages/vibe-cardano/tests/binary/golden/coders.oracle.jsonl``
with the image ID in ``coders.oracle.meta.json``; ``test_encoder_oracle.py``
and ``test_coders_oracle.py`` check vibe against it offline.

Usage (needs the pinned oracle image, see infra/ledger-oracle/README.md)::

    python -m vibe.tools.oracle.coders_table            # rewrite the golden table
    python -m vibe.tools.oracle.coders_table --check    # compare, write nothing
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path

from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable
from vibe.tools.oracle.primitive_table import load_corpus

REPO = Path(__file__).resolve().parents[6]
CORPUS = REPO / "packages/vibe-cardano/tests/binary/coders_corpus.py"
GOLDEN = REPO / "packages/vibe-cardano/tests/binary/golden/coders.oracle.jsonl"


def run_oracle(
    rows: Iterable[dict[str, object]], oracle: SubprocessLedgerOracle
) -> Iterator[dict[str, object]]:
    """Ask the oracle for every row's answer."""
    for row in rows:
        if row["op"] == "encode_primitive":
            cbor = oracle.encode_primitive(
                str(row["encoder"]),
                int(row["version"]),  # type: ignore[arg-type]
                row["value"],
            )
            yield {**row, "cbor": cbor.hex()}
        elif row["op"] == "decode":
            d = oracle.decode_detailed(
                row["kind"],  # type: ignore[arg-type]
                bytes.fromhex(str(row["cbor"])),
                era=str(row["era"]),
            )
            yield {
                **row,
                "ok": d.ok,
                "hash": d.hash.hex() if d.hash else None,
                "hash_kind": d.hash_kind,
                "error": d.error,
            }
        else:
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
            yield {**row, "verdict": verdict}


def main(argv: list[str] | None = None) -> int:
    """Rewrite (or ``--check``) the golden table from a live oracle run."""
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--image", default=DEFAULT_IMAGE)
    p.add_argument("--out", type=Path, default=GOLDEN)
    p.add_argument("--check", action="store_true", help="compare with --out, write nothing")
    args = p.parse_args(argv)

    corpus = load_corpus(CORPUS)
    rows = [json.loads(line) for line in corpus.to_jsonl().splitlines() if line]
    with SubprocessLedgerOracle(image=args.image) as oracle:
        version = oracle.version()
        answers = list(run_oracle(rows, oracle))
        iid = oracle.image_id
    text = "".join(json.dumps(a, sort_keys=True) + "\n" for a in answers)
    meta = args.out.with_name(args.out.name.removesuffix(".jsonl") + ".meta.json")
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
    meta.write_text(
        json.dumps(
            {
                "oracle": {"image_id": iid, "target": version.get("target")},
                "rows": len(answers),
                "regenerate": "python -m vibe.tools.oracle.coders_table",
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
    print(f"wrote {len(answers)} rows to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
