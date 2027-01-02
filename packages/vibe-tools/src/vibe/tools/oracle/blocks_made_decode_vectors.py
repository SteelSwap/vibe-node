"""Freeze Haskell's answer to the ``BlocksMade`` decode pins (module m7.4.1, VNODE-445).

``packages/vibe-cardano/tests/ledger/core/test_base_types_decoding.py`` pins vibe's
reading of ``decCBOR @BlocksMade`` on inputs no golden covers: a duplicate pool
from version 9 and below it, version 1's strictly increasing definite keys, a
short key hash, a negative and a bignum ``Natural``. This asks the ledger oracle
the same bytes at the same versions, through its ``encode`` op with
``value_cbor`` (``LedgerOracle.Encode.encodeOp``): ``decodeFullDecoder version
"blocks_made" decCBOR`` (cardano-ledger-binary ``Decoding.hs:109-127``), then the
decoded value as its ``ToJSON`` (pool hash to count). A refusal is the
oracle's ``value_cbor does not decode: <show DecoderError>``.

The pins are :data:`PINS`; the test checks its own parameters equal them, so a
pin added there without a Haskell row fails. Output:
``packages/vibe-cardano/tests/ledger/golden/blocks_made_decode.oracle.jsonl`` and
its ``.meta.json`` (the pinned image ID). Usage (needs a pinned image; on the
devnet host ``BM_FREEZE=1`` of ``infra/ledger-oracle/scripts/oracle_checks_devnet.sh``)::

    python -m vibe.tools.oracle.blocks_made_decode_vectors          # write
    python -m vibe.tools.oracle.blocks_made_decode_vectors --check  # compare
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[6]
GOLDEN = REPO / "packages/vibe-cardano/tests/ledger/golden"
OUT = GOLDEN / "blocks_made_decode.oracle.jsonl"
META = GOLDEN / "blocks_made_decode.oracle.meta.json"

#: The two pool key hashes of the pins (28 bytes each, CBOR byte strings).
PA, PB = "581c" + "01" * 28, "581c" + "02" * 28

#: ``(version, hex)`` of every pin in ``test_blocks_made_decoding``, in its order.
PINS: tuple[tuple[int, str], ...] = (
    (10, f"a2{PA}01{PB}02"),
    (10, f"bf{PA}01{PB}02ff"),
    (9, f"a2{PA}01{PA}02"),
    (8, f"a2{PA}01{PA}02"),
    (1, f"a2{PA}01{PB}02"),
    (1, f"a2{PB}02{PA}01"),
    (1, f"bf{PA}01ff"),
    (10, "a1581b" + "01" * 27 + "01"),
    (10, f"a1{PA}20"),
    (10, f"a1{PA}c249010000000000000000"),
)

#: The prefix of the oracle's error text for bytes ``decodeFullDecoder`` refused.
REFUSED = "value_cbor does not decode: "


def row_of(version: int, cbor: str, answer: dict) -> dict:
    """One frozen answer: the decoded value, or the refusal's ``show DecoderError``.

    Any other error object (an unsupported version, an unknown type) is not a
    Haskell verdict and stops the freeze.
    """
    row: dict[str, object] = {"version": version, "cbor": cbor}
    if answer.get("ok") is True:
        row |= {"ok": True, "value": answer["json"], "reencoded": answer["cbor"]}
        return row
    text = str(answer.get("error_text"))
    if not text.startswith(REFUSED):
        raise RuntimeError(f"not a decode verdict for {version} {cbor}: {text}")
    row |= {"ok": False, "error": text[len(REFUSED) :]}
    return row


def run(oracle: object) -> list[dict]:
    payloads = [
        {"op": "encode", "type": "blocks_made", "version": v, "value_cbor": c} for v, c in PINS
    ]
    answers = oracle.request_many(payloads)  # type: ignore[attr-defined]
    return [row_of(v, c, a) for (v, c), a in zip(PINS, answers, strict=True)]


def main(argv: list[str] | None = None) -> int:
    from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable

    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--check", action="store_true", help="compare with the committed answers")
    args = p.parse_args(argv)
    with SubprocessLedgerOracle() as oracle:
        iid = oracle.image_id
        rows = run(oracle)
        target = oracle.version().get("target")
    text = "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows)
    if args.check:
        same = OUT.read_text() == text
        print(f"{len(rows)} BlocksMade answers; " + ("identical" if same else "DIFFERENT"))
        return 0 if same else 1
    iid = require_freezable(iid)
    OUT.write_text(text)
    meta = {
        "module": "m7.4.1",
        "op": "encode (value_cbor: decodeFullDecoder version, decCBOR @BlocksMade)",
        "oracle": {"image": DEFAULT_IMAGE, "image_id": iid, "target": target},
        "rows": len(rows),
        "accepted": sum(1 for r in rows if r["ok"]),
        "rejected": sum(1 for r in rows if not r["ok"]),
        "files": {OUT.name: hashlib.sha256(text.encode()).hexdigest()},
        "regenerate": "python -m vibe.tools.oracle.blocks_made_decode_vectors",
    }
    META.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(f"froze {len(rows)} BlocksMade answers from {iid}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
