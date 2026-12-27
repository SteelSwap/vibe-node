"""vibe decodes crafted TPraos headers exactly as cardano-node 11.2.4 does.

``../golden/tpraos_header.oracle.jsonl`` holds the 11.2.4 ledger oracle's
answer for every row of ``header_corpus`` (real Haskell-written headers and
one-detail mutations of them, at decoder versions 2 to 6):
``decodeFullAnnotator`` of ``Cardano.Protocol.TPraos.BlockHeader.BHeader``
(infra/ledger-oracle, kind ``header``, ``ViaTPraos``). For each row vibe's
:func:`~vibe.cardano.protocol.tpraos.header.decode_bheader` must

* accept exactly the bytes Haskell accepts, with the same ``bhHash``
  (Blake2b-256 of the original bytes, however they were written);
* reject exactly the bytes Haskell rejects, with the same ``DecoderError``
  constructor, for a token-level failure at the same byte offset, and with
  the same whole text (Haskell's derived ``Show DecoderError``).

Among the answers, the same at every version 2 to 6: the body and the header
are ``decodeRecordNamed`` records, so an indefinite list is accepted and a
short definite list fails on the item after it; the OCert and the protocol
version are inline groups, so a nested list is rejected; and a VRF output of
any length is accepted.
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
from vibe.cardano.protocol.praos.header import kes_period
from vibe.cardano.protocol.tpraos.header import (
    bh_hash,
    decode_bheader,
    header_size,
    signable_representation,
)

from . import header_corpus

pytestmark = [pytest.mark.serialization, pytest.mark.golden]

GOLDEN = Path(__file__).parents[1] / "golden" / "tpraos_header.oracle.jsonl"
ROWS = [json.loads(line) for line in GOLDEN.read_text().splitlines() if line]
FAILURE = re.compile(r'DecoderErrorDeserialiseFailure "BHeader" \(DeserialiseFailure (\d+) ')
#: Rows whose verdict and offset are Haskell's but whose text is not: ``DecCBOR
#: (OutputVRF v)`` reads a ``ByteArray`` (``decCBOR``, DecCBOR.hs:627-637), whose
#: cborg failure is ``expected string``; vibe's ``CertifiedVRF.decode`` reads bytes
#: (``expected bytes``). Held off in docs/development/milestones.md (M7.1.5).
TEXT_ONLY = {"preview/eta_output_chunked"}
GENESIS = json.loads(
    (
        header_corpus.REPO / "infra/preview-deploy/haskell-preview/config/shelley-genesis.json"
    ).read_text()
)
SLOTS_PER_KES_PERIOD = GENESIS["slotsPerKESPeriod"]


def test_golden_covers_the_corpus() -> None:
    corpus = [json.loads(line) for line in header_corpus.to_jsonl().splitlines()]
    keys = ("id", "era", "protocol_version", "version", "cbor")
    assert [tuple(r[k] for k in keys) for r in corpus] == [tuple(r[k] for k in keys) for r in ROWS]
    assert {r["version"] for r in ROWS} == {2, 3, 4, 5, 6}
    assert all(r["decoder_version"] == r["version"] for r in ROWS)


def _vibe(row: dict) -> tuple[str, object]:
    try:
        h = decode_full(
            Version(row["version"]), "BHeader", decode_bheader, bytes.fromhex(row["cbor"])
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
        assert bh_hash(got).hex() == row["hash"]  # type: ignore[arg-type]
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
    # The whole error, as Haskell's derived ``Show DecoderError`` prints it (m7.1.1b),
    # but for the rows in ``TEXT_ONLY``.
    same = show_decoder_error(got) == error  # type: ignore[arg-type]
    assert same != (row["id"] in TEXT_ONLY), (show_decoder_error(got), error)  # type: ignore[arg-type]


def test_records_accept_indefinite_lists_at_every_version() -> None:
    """Unlike Praos below version 12 (``RecD``), TPraos is ``decodeRecordNamed`` throughout."""
    for case in ("preview/body_indef", "preview/header_indef"):
        assert {r["version"] for r in ROWS if r["id"] == case and r["ok"]} == {2, 3, 4, 5, 6}


# Accepted non-canonical encodings of the KES-signed preview header: the hash
# is over the bytes as received, the KES message is the canonical body.
_NON_CANONICAL = sorted(
    {
        r["id"]
        for r in ROWS
        if r["ok"] and r["id"].startswith("preview/") and r["id"] != "preview/canonical"
    }
)
_RESIGNED = {
    "preview/prev_null",
    "preview/protver_major_13",
    "preview/eta_output_empty",
    "preview/ocert_kes_period_2_32",
}
"""Accepted rows whose *value* differs from the signed header (the KES check fails there)."""


@pytest.mark.parametrize("case_id", _NON_CANONICAL)
def test_kes_message_is_the_canonical_body(case_id: str) -> None:
    """``getSignableRepresentation`` re-serialises the body (BlockHeader.hs:174-175).

    The preview base was KES-signed by its issuer over Haskell's ``serialize'``
    of its body, so the signature still verifies over vibe's re-encoding of
    every accepted variant that changes only how the same value is written
    (wider integer heads, an indefinite body or header).
    """
    row = next(r for r in ROWS if r["id"] == case_id and r["ok"])
    h = decode_full(Version(row["version"]), "BHeader", decode_bheader, bytes.fromhex(row["cbor"]))
    body = h.body
    t = kes_period(body.slot_no, SLOTS_PER_KES_PERIOD) - body.ocert.kes_period
    verifies = kes_verify(
        body.ocert.vk_hot, CARDANO_KES_DEPTH, t, h.sig, signable_representation(body)
    )
    changed = case_id in _RESIGNED or "_output_6" in case_id
    assert verifies is not changed
