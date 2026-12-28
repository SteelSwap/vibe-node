"""``skip_term`` gives ``decode_term``'s verdict on indefinite maps (M7.1.1, M7.1.12c review).

``CborReader.skip_term`` is ``decode_term(build=False)``: it must accept and
refuse exactly what cborg ``decodeTerm`` does, at the same offset with the
same message. An indefinite map that ends after a key (``bf 00 ff``) is
refused by cborg: ``decodeMapIndefLen`` reads the key, then the value with
``decodeTerm``, which peeks the break and fails ``"unexpected break"`` at the
break's offset (cborg-0.2.10.0 ``src/Codec/CBOR/Term.hs:197``, ``:244-250``).
Until this fix ``skip_term`` counted a map's items only when it built them,
so it accepted those maps.

Evidence: ``golden/skip_term_parity.oracle.jsonl``, the pinned 11.2.4 ledger
oracle's ``decode_primitive`` with the ``term`` decoder
(``decodeFullDecoder version label decodeTerm``, cardano-ledger-binary
``Decoding.hs:109-127``) on the four inputs the review found and on a
generated set of small terms: indefinite maps with an even or an odd number
of items, indefinite and definite lists, tags, nested in each other. Both
modes of ``decode_term`` must give each row's verdict: the term (accepted),
``Leftover``, or ``DeserialiseFailure <offset> "<message>"``.

Regenerate (pinned image only)::

    python packages/vibe-cardano/tests/binary/test_skip_term_parity.py
"""

from __future__ import annotations

import json
import random
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from vibe.cardano.binary.decoding import (
    DecoderErrorDeserialiseFailure,
    DecoderErrorLeftover,
    Version,
    decode_full_decoder,
)
from vibe.cardano.binary.reader import CborReader

pytestmark = [pytest.mark.serialization, pytest.mark.golden]

HERE = Path(__file__).parent
GOLDEN = HERE / "golden" / "skip_term_parity.oracle.jsonl"
META = GOLDEN.with_name("skip_term_parity.oracle.meta.json")
IMAGE = "vibe-node/ledger-oracle:11.2.4-e4"
VERSION = 9  # decodeTerm is not version-gated (Decoder.hs:1708-1709)
SEED = 20261227
N_GEN = 400

#: The review's inputs: a dangling key at the top, after one entry, inside a
#: definite list, inside an indefinite list; then nested and even controls.
NAMED = (
    "bf00ff",
    "bf000102ff",
    "82bf00ff00",
    "9fbf00ffff",
    "bf00bf00ffff",
    "bfbf00ffff",
    "bf0001ff",
    "bfff",
    "bf9fff00ff",
    "bfd81800d81801ff",
    "a1bf0001ff9f00ff",
)


def _item(rng: random.Random, depth: int) -> bytes:
    """A small term; an indefinite map gets an odd item count about a third of the time."""
    k = rng.randrange(8 if depth < 4 else 3)
    if k == 0:
        return bytes([rng.randrange(24)])
    if k == 1:
        return b"\x41" + bytes([rng.randrange(256)])
    if k == 2:
        return rng.choice((b"\xf6", b"\xf5", b"\x20"))
    if k in (3, 4):  # indefinite map, even or odd
        n = rng.randint(0, 4) * 2 + (rng.random() < 0.35)
        return b"\xbf" + b"".join(_item(rng, depth + 1) for _ in range(n)) + b"\xff"
    if k == 5:
        n = rng.randint(0, 3)
        body = b"".join(_item(rng, depth + 1) for _ in range(n))
        return b"\x9f" + body + b"\xff" if rng.random() < 0.6 else bytes([0x80 + n]) + body
    if k == 6:
        n = rng.randint(0, 2)
        body = b"".join(_item(rng, depth + 1) + _item(rng, depth + 1) for _ in range(n))
        return bytes([0xA0 + n]) + body
    return rng.choice((b"\xd8\x18", b"\xc1", b"\xd9\x01\x02")) + _item(rng, depth + 1)


def cases() -> Iterator[tuple[str, bytes]]:
    """``(id, bytes)`` of every row: the named inputs, then the generated set (deduplicated)."""
    seen = set()
    for h in NAMED:
        seen.add(h)
        yield f"named/{h}", bytes.fromhex(h)
    rng = random.Random(SEED)
    i = 0
    while i < N_GEN:
        data = _item(rng, 0)
        if data.hex() in seen:
            continue
        seen.add(data.hex())
        yield f"gen/{i:03d}", data
        i += 1


def _verdict(run: Callable[[CborReader], object], data: bytes) -> str:
    """The verdict in the oracle's vocabulary (``show`` of a failure)."""
    try:
        decode_full_decoder(Version(VERSION), "term", run, data)
    except DecoderErrorDeserialiseFailure as e:
        return f"DeserialiseFailure {e.offset} {json.dumps(e.message)}"
    except DecoderErrorLeftover:
        return "Leftover"
    return "ok"


def build_verdict(data: bytes) -> str:
    return _verdict(lambda d: d.decode_term(), data)


def skip_verdict(data: bytes) -> str:
    return _verdict(lambda d: d.skip_term(), data)


def ask(oracle, row_id: str, data: bytes) -> dict:  # type: ignore[no-untyped-def]
    a = oracle.decode_primitive("term", VERSION, data)
    if a.ok:
        verdict = "ok"
    elif a.error_kind == "DeserialiseFailure":
        verdict = a.error_text
    else:
        verdict = a.error_kind
    return {"cbor": data.hex(), "id": row_id, "verdict": verdict}


ROWS = (
    [json.loads(line) for line in GOLDEN.read_text().splitlines() if line]
    if GOLDEN.exists()
    else []
)


def test_rows_cover_the_cases() -> None:
    assert [(r["id"], r["cbor"]) for r in ROWS] == [(i, d.hex()) for i, d in cases()]


def test_generated_set_has_both_verdicts() -> None:
    gen = [r["verdict"] for r in ROWS if r["id"].startswith("gen/")]
    odd = sum('"unexpected break"' in v for v in gen)
    assert odd >= 50 and gen.count("ok") >= 100, (odd, gen.count("ok"))


@pytest.mark.parametrize("row", ROWS, ids=[r["id"] for r in ROWS])
def test_both_modes_give_the_oracle_verdict(row: dict) -> None:
    data = bytes.fromhex(row["cbor"])
    assert build_verdict(data) == row["verdict"]
    assert skip_verdict(data) == row["verdict"]


def test_plain_reader_skip_term_refuses_a_dangling_key() -> None:
    """The ``CborReader`` method the fixture tools call, without ``decode_full_decoder``."""
    r = CborReader(bytes.fromhex("9fbf00ffff"))
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        r.skip_term()
    assert (ei.value.offset, ei.value.message) == (3, "unexpected break")


@pytest.mark.oracle
def test_oracle_still_gives_the_frozen_rows() -> None:
    """The live pinned oracle gives every frozen verdict (skips without the image)."""
    from vibe.tools.oracle.ledger import (
        SubprocessLedgerOracle,
        image_available,
        image_id,
        is_pinned,
    )

    meta = json.loads(META.read_text())
    if not image_available(meta["image"]) or not is_pinned(image_id(meta["image"])):
        pytest.skip(f"pinned ledger oracle image {meta['image']} is not available")
    assert image_id(meta["image"]) == meta["image_id"]
    with SubprocessLedgerOracle(image=meta["image"]) as oracle:
        assert [ask(oracle, i, d) for i, d in cases()] == ROWS


def _freeze() -> None:
    from vibe.tools.oracle.ledger import SubprocessLedgerOracle, image_id, is_pinned

    iid = image_id(IMAGE)
    assert is_pinned(iid), iid
    with SubprocessLedgerOracle(image=IMAGE) as oracle:
        rows = [ask(oracle, i, d) for i, d in cases()]
    GOLDEN.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
    meta = {
        "cardano_node": "11.2.4",
        "cborg": "0.2.10.0",
        "decoder": "decode_primitive term (decodeFullDecoder version label decodeTerm)",
        "generator": "tests/binary/test_skip_term_parity.py (cases, ask)",
        "image": IMAGE,
        "image_id": iid,
        "rows": len(rows),
        "version": VERSION,
    }
    META.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    _freeze()
