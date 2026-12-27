"""vibe decodes crafted Praos headers exactly as cardano-node 11.2.4 does.

``../golden/praos_header.oracle.jsonl`` holds the 11.2.4 ledger oracle's
answer for every row of ``header_corpus`` (real Haskell-written headers and
one-detail mutations of them, at decoder versions 7, 9 and 12):
``decodeFullAnnotator`` of ``Cardano.Protocol.Praos.BlockHeader.Header``
(infra/ledger-oracle, kind ``header``). For each row vibe's
:func:`~vibe.cardano.protocol.praos.header.decode_header` must

* accept exactly the bytes Haskell accepts, with the same ``headerHash``
  (Blake2b-256 of the original bytes, however they were written);
* reject exactly the bytes Haskell rejects, with the same ``DecoderError``
  constructor, for a token-level failure at the same byte offset, and with
  the same whole text (Haskell's derived ``Show DecoderError``).

Among the answers: below version 12 an indefinite-length header or body is
rejected by ``RecD`` before any field is read; a CBORGroup (the OCert and the
protocol version) is a ``groupRecord`` that accepts an indefinite list at
every version; and below version 12 a VRF output of any length is accepted.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import (
    DecoderErrorDeserialiseFailure,
    DecoderErrorLeftover,
    Version,
    show_decoder_error,
)
from vibe.cardano.crypto.kes import CARDANO_KES_DEPTH, kes_verify
from vibe.cardano.protocol.praos.header import (
    decode_header,
    header_hash,
    header_size,
    kes_period,
    signable_representation,
)

from . import header_corpus

pytestmark = [pytest.mark.serialization, pytest.mark.golden]

GOLDEN = Path(__file__).parents[1] / "golden" / "praos_header.oracle.jsonl"
ROWS = [json.loads(line) for line in GOLDEN.read_text().splitlines() if line]
FAILURE = re.compile(r'DecoderErrorDeserialiseFailure "Header" \(DeserialiseFailure (\d+) ')
SLOTS_PER_KES_PERIOD = 129600  # preview shelley-genesis slotsPerKESPeriod


def test_golden_covers_the_corpus() -> None:
    corpus = [json.loads(line) for line in header_corpus.to_jsonl().splitlines()]
    keys = ("id", "era", "protocol_version", "version", "cbor")
    assert [tuple(r[k] for k in keys) for r in corpus] == [tuple(r[k] for k in keys) for r in ROWS]


def _vibe(row: dict) -> tuple[str, object]:
    try:
        h = decode_full(
            Version(row["version"]), "Header", decode_header, bytes.fromhex(row["cbor"])
        )
    except DecoderErrorDeserialiseFailure as e:
        return "DeserialiseFailure", e
    except DecoderErrorLeftover as e:
        return "Leftover", e
    return "ok", h


@pytest.mark.parametrize("row", ROWS, ids=[f"{r['id']}-v{r['version']}" for r in ROWS])
def test_vibe_verdict_is_haskells(row: dict) -> None:
    kind, got = _vibe(row)
    if row["ok"]:
        assert kind == "ok", f"vibe {got!r}, Haskell accepts"
        assert header_hash(got).hex() == row["hash"]  # type: ignore[arg-type]
        assert header_size(got) == len(bytes.fromhex(row["cbor"]))  # type: ignore[arg-type]
        return
    error = row["error"]
    if error.startswith("DecoderErrorLeftover"):
        assert kind == "Leftover", f"vibe {kind} {got!r}, Haskell {error}"
    else:
        m = FAILURE.match(error)
        assert m, error
        assert kind == "DeserialiseFailure", f"vibe {kind} {got!r}, Haskell {error}"
        assert got.offset == int(m.group(1)), f"vibe {got}, Haskell {error}"  # type: ignore[attr-defined]
    # The whole error, as Haskell's derived ``Show DecoderError`` prints it (m7.1.1b).
    assert show_decoder_error(got) == error  # type: ignore[arg-type]


# Accepted non-canonical encodings of the KES-signed preview header: the hash
# is over the bytes as received, the KES message is the canonical body.
_NON_CANONICAL = sorted(
    {
        r["id"]
        for r in ROWS
        if r["ok"] and r["id"].startswith("preview/") and r["id"] != "preview/canonical"
    }
)
_RESIGNED = {"preview/prev_null", "preview/protver_major_13", "preview/vrf_output_63"}
"""Accepted rows whose *value* differs from the signed header (the KES check fails there)."""


@pytest.mark.parametrize("case_id", _NON_CANONICAL)
def test_kes_message_is_the_canonical_body(case_id: str) -> None:
    """``getSignableRepresentation`` re-serialises the body (BlockHeader.hs:118-122).

    The preview base was KES-signed by a real pool over Haskell's
    ``serialize'`` of its body, so the signature still verifies over vibe's
    re-encoding of every accepted variant that changes only how the same
    value is written (wider integer heads, an indefinite CBORGroup, an
    indefinite body at version 12, a chunked signature at version 12).
    """
    row = next(r for r in ROWS if r["id"] == case_id and r["ok"])
    h = decode_full(Version(row["version"]), "Header", decode_header, bytes.fromhex(row["cbor"]))
    body = h.body
    t = kes_period(body.slot_no, SLOTS_PER_KES_PERIOD) - body.ocert.kes_period
    verifies = kes_verify(
        body.ocert.vk_hot, CARDANO_KES_DEPTH, t, h.sig, signable_representation(body)
    )
    if case_id in _RESIGNED or case_id.startswith("preview/vrf_output_6"):
        assert not verifies
    else:
        assert verifies
