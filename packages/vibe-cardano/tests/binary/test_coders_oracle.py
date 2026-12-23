"""vibe's Coders decode like cardano-ledger-binary's, verdict and failure offset.

``golden/coders.oracle.jsonl`` holds, for every ``decode_primitive`` row of
``coders_corpus.DECODE_CASES``, the 11.2.4 ledger oracle's
``decodeFullDecoder`` verdict with a Coders decoder of the ledger-binary test
types (infra/ledger-oracle ``LedgerOracle.Coders``, Decoding/Coders.hs). vibe
decodes the same bytes with the same coders (``coders_types``) and must give
the same value, or fail at the same byte offset with the same
``DecoderErrorCustom`` label and message where Haskell raised one (RecD's
"Excess terms in array", ``invalidKey``, ``duplicateKey``,
``unusedRequiredKeys``, ``ApplyErr``'s "decoding error:").
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from vibe.cardano.binary.decoding import (
    DecoderErrorCustom,
    DecoderErrorDeserialiseFailure,
    DecoderErrorLeftover,
    DecoderErrorSizeMismatch,
    Version,
    decode_full_decoder,
)

from .coders_corpus import DECODE_CASES, to_jsonl
from .coders_types import DECODERS

pytestmark = [pytest.mark.serialization, pytest.mark.golden]

GOLDEN = Path(__file__).parent / "golden" / "coders.oracle.jsonl"
ROWS = [
    json.loads(line)
    for line in GOLDEN.read_text().splitlines()
    if line and json.loads(line)["op"] == "decode_primitive"
]
CUSTOM = re.compile(r"An error occured while decoding (.*)\.\nError: (.*)", re.DOTALL)
SIZE = re.compile(r"Size mismatch when decoding (.*)\.\nExpected (\d+), but found (\d+)\.")
FAILURE = re.compile(r'DeserialiseFailure (\d+) (".*")', re.DOTALL)


def test_golden_covers_the_corpus() -> None:
    corpus = [json.loads(line) for line in to_jsonl().splitlines()]
    corpus = [r for r in corpus if r["op"] == "decode_primitive"]
    assert [(r["id"], r["decoder"], r["version"], r["cbor"]) for r in corpus] == [
        (r["id"], r["decoder"], r["version"], r["cbor"]) for r in ROWS
    ]
    assert {c.decoder for c in DECODE_CASES} == set(DECODERS)


def _vibe(row: dict) -> tuple[str, object]:
    dec, to_json = DECODERS[row["decoder"]]
    try:
        v = decode_full_decoder(
            Version(row["version"]), row["id"], dec, bytes.fromhex(row["cbor"])
        )
    except DecoderErrorDeserialiseFailure as e:
        return "DeserialiseFailure", e
    except DecoderErrorLeftover as e:
        return "Leftover", e
    return "ok", json.loads(json.dumps(to_json(v)))


@pytest.mark.parametrize("row", ROWS, ids=[f"{r['id']}-v{r['version']}" for r in ROWS])
def test_vibe_verdict_is_haskells(row: dict) -> None:
    kind, got = _vibe(row)
    verdict = row["verdict"]
    if verdict["ok"]:
        assert kind == "ok", f"vibe {got!r}, Haskell accepts {verdict['value']!r}"
        assert got == verdict["value"]
        return
    error = verdict["error"]
    assert kind == error["kind"], f"vibe {kind} {got!r}, Haskell {error}"
    if kind != "DeserialiseFailure":
        return
    m = FAILURE.fullmatch(error["text"])
    assert m, error["text"]
    assert isinstance(got, DecoderErrorDeserialiseFailure)
    assert got.offset == int(m.group(1)), f"vibe {got}, Haskell {error['text']}"
    message = json.loads(m.group(2))
    cause = got.__cause__
    if custom := CUSTOM.fullmatch(message):
        assert isinstance(cause, DecoderErrorCustom), f"vibe {got}, Haskell {message}"
        assert (cause.label, cause.message) == (custom.group(1), custom.group(2))
    elif size := SIZE.fullmatch(message):
        assert isinstance(cause, DecoderErrorSizeMismatch), f"vibe {got}, Haskell {message}"
        assert (cause.label, cause.expected, cause.actual) == (
            size.group(1),
            int(size.group(2)),
            int(size.group(3)),
        )
    else:
        assert got.message == message
