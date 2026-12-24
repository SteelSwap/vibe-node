"""Run a crafted header corpus through the ledger oracle and freeze the answers.

Two corpora, one per header protocol (``--protocol``):

* ``praos``: ``packages/vibe-cardano/tests/protocol/praos/header_corpus.py``
  (module m7.1.5), decoded at versions 7, 9 and 12 as
  ``Cardano.Protocol.Praos.BlockHeader.Header`` (Babbage, Conway);
* ``tpraos``: ``packages/vibe-cardano/tests/protocol/tpraos/header_corpus.py``
  (module m7.1.5b), decoded at versions 2 to 6 as
  ``Cardano.Protocol.TPraos.BlockHeader.BHeader`` (Shelley to Alonzo).

Each holds real Haskell-written headers and one-detail mutations of them. The
oracle (infra/ledger-oracle, kind ``header``, which picks the protocol from
the era) runs ``decodeFullAnnotator`` with the cardano-node 11.2.4 libraries
(cardano-protocol 0.2.0.3) and answers, per row::

    {"id", "kind", "era", "protocol_version", "version", "cbor",
     "ok", "hash", "decoder_version", "error"}

``hash`` is ``headerHash`` / ``bhHash`` (Blake2b-256 of the original bytes)
when Haskell accepts the bytes. The tables are frozen in
``packages/vibe-cardano/tests/protocol/golden/{praos,tpraos}_header.oracle.jsonl``
with the image ID in the matching ``.meta.json``; each protocol's
``test_header_oracle.py`` checks vibe against its table offline.

Usage (needs the pinned oracle image, see infra/ledger-oracle/README.md)::

    python -m vibe.tools.oracle.header_vectors                      # rewrite the Praos table
    python -m vibe.tools.oracle.header_vectors --protocol tpraos    # the TPraos table
    python -m vibe.tools.oracle.header_vectors --check              # compare, write nothing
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
_TESTS = REPO / "packages/vibe-cardano/tests/protocol"
CORPORA: dict[str, tuple[Path, Path]] = {
    p: (_TESTS / p / "header_corpus.py", _TESTS / "golden" / f"{p}_header.oracle.jsonl")
    for p in ("praos", "tpraos")
}
"""Per header protocol: the corpus module and its frozen table."""
CORPUS, GOLDEN = CORPORA["praos"]


def run_oracle(
    rows: Iterable[dict[str, object]], oracle: SubprocessLedgerOracle
) -> Iterator[dict[str, object]]:
    """Ask the oracle for every row's verdict and header hash."""
    for row in rows:
        pv = row["protocol_version"]
        a = oracle.decode_detailed(
            "header",
            bytes.fromhex(str(row["cbor"])),
            era=str(row["era"]),
            protocol_version=tuple(pv) if pv else None,  # type: ignore[arg-type]
        )
        if a.decoder_version != row["version"]:
            raise RuntimeError(
                f"{row['id']}: decoded at {a.decoder_version}, not {row['version']}"
            )
        yield {
            **row,
            "ok": a.ok,
            "hash": a.hash.hex() if a.hash else None,
            "decoder_version": a.decoder_version,
            "error": a.error,
        }


def main(argv: list[str] | None = None) -> int:
    """Rewrite (or ``--check``) the golden table from a live oracle run."""
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--image", default=DEFAULT_IMAGE)
    p.add_argument("--protocol", choices=sorted(CORPORA), default="praos")
    p.add_argument("--out", type=Path, default=None, help="default: the protocol's table")
    p.add_argument("--check", action="store_true", help="compare with --out, write nothing")
    args = p.parse_args(argv)
    corpus_path, golden = CORPORA[args.protocol]
    if args.out is None:
        args.out = golden

    corpus = load_corpus(corpus_path)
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
                "regenerate": "python -m vibe.tools.oracle.header_vectors"
                + ("" if args.protocol == "praos" else f" --protocol {args.protocol}"),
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
