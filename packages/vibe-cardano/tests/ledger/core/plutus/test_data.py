"""``Data``, ``BinaryData`` and ``Datum`` decode and hash as cardano-ledger-core does.

Every expectation comes from Haskell:

* ``../../golden/plutus_data_scripts.oracle.jsonl``: the cardano-node 11.2.4
  ledger oracle's verdict on each crafted datum, decoded where the node decodes
  it (a witness set's ``TxDats``, an output's datum option), frozen with its
  pinned image ID (``vibe.tools.oracle.plutus_script_vectors``). vibe must
  accept and reject the same bytes, failing at the same byte offset for a
  witness datum. Two rows at version 12 are the oracle's proof that
  ``hashData`` is taken over the original bytes: two copies of one encoding
  are a duplicate, two encodings of one value are not.
* cardano-ledger's ``golden/tx.cbor`` (Alonzo, Babbage, Conway) and
  ``golden/translations.cbor``: witness datums, redeemer data and inline
  datums Haskell wrote, compared with ``exampleDatum`` read from Examples.hs.
* the uplc 1.71 boundary corpus of module 5.2
  (``tests/plutus/data/golden/data_oracle_1.71.0.0.json``) through the ledger
  wrappers.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import (
    ERA_PROT_VER_LOW,
    DecoderErrorDeserialiseFailure,
    Version,
)
from vibe.cardano.binary.encoder import serialize, serialize_encoding
from vibe.cardano.binary.memo_bytes import SafeHash, hash_annotated
from vibe.cardano.core_types import DataDecodeError, data_eq, decode_data, encode_data
from vibe.cardano.ledger.core.plutus.data import (
    NO_DATUM,
    BinaryData,
    Data,
    DatumHash,
    InlineDatum,
    InvalidBinaryData,
    binary_data_to_data,
    data_to_binary_data,
    datum_data_hash,
    dec_binary_data,
    dec_data,
    dec_datum,
    decode_binary_data,
    enc_datum,
    hash_binary_data,
    hash_data,
    make_binary_data,
    mk_data,
    mk_hashed_datum,
    mk_inline_datum,
    un_data,
)
from vibe.cardano.testing.haskell_data import haskell_data_binding
from vibe.cardano.testing.plutus_data_oracle import DECODE_CASES, as_answer

pytestmark = [pytest.mark.golden]

ROOT = Path(__file__).resolve().parents[6]
LEDGER = ROOT / "vendor/cardano-ledger"
GOLDEN = Path(__file__).parents[2] / "golden" / "plutus_data_scripts.oracle.jsonl"
ROWS = [json.loads(line) for line in GOLDEN.read_text().splitlines() if line]
UPLC_GOLDEN = ROOT / "packages/vibe-cardano/tests/plutus/data/golden/data_oracle_1.71.0.0.json"
FAILURE = re.compile(r'DecoderErrorDeserialiseFailure "\w+" \(DeserialiseFailure (\d+) ')
CONWAY = ERA_PROT_VER_LOW["Conway"]

needs_ledger = pytest.mark.skipif(
    not (LEDGER / "eras/conway/impl/golden/tx.cbor").exists(),
    reason="vendor/cardano-ledger submodule not checked out",
)


def _rows(prefix: str) -> list[dict]:
    rows = [r for r in ROWS if r["id"].startswith(prefix)]
    assert rows, prefix
    return rows


# Where the uplc fork's ``decode_data`` reports a failure at the failing token's
# start while cborg reports the bytes consumed after it (an unknown tag, a
# byte string over 64 bytes). The verdicts agree; only the offset in the
# error differs. Recorded for the uplc fork; a fix there turns the strict
# check below red so this set shrinks with it.
UPLC_OFFSET_DIVERGENCES = frozenset(
    {
        "wits/data/tag128_unknown",
        "wits/data/tag1279_unknown",
        "wits/data/tag1401_unknown",
        "wits/data/bytes_65",
        "wits/data/bytes_indef_65",
        "wits/data/int_bignum_65_bytes",
    }
)


def _haskell_offset(row: dict) -> int | None:
    m = FAILURE.match(row["error"] or "")
    return int(m.group(1)) if m else None


# --- the frozen 11.2.4 oracle table ------------------------------------------------


@pytest.mark.parametrize("row", _rows("wits/data/"), ids=lambda r: r["id"])
def test_witness_datum_verdict_is_haskells(row: dict) -> None:
    """A witness datum (``TxDats``, Alonzo/TxWits.hs:344-362) decodes as Haskell decodes it.

    The datum is the witness set's only item, so Haskell's failure offset is
    the item's start plus vibe's offset inside it.
    """
    (item,) = row["items"]
    raw = bytes.fromhex(item["cbor"])
    try:
        d = decode_full(Version(row["decoder_version"]), "Data", dec_data, raw)
    except DecoderErrorDeserialiseFailure as e:
        assert not row["ok"], f"vibe rejects ({e}), Haskell accepts"
        same_offset = item["offset"] + e.offset == _haskell_offset(row)
        assert same_offset == (row["id"] not in UPLC_OFFSET_DIVERGENCES), row["error"]
        return
    assert row["id"] not in UPLC_OFFSET_DIVERGENCES
    assert row["ok"], f"vibe accepts, Haskell: {row['error']}"
    assert d.original_bytes == raw
    assert hash_data(d) == hash_annotated(raw)


@pytest.mark.parametrize("row", _rows("wits/dup/data_"), ids=lambda r: r["id"])
def test_data_hash_is_over_original_bytes(row: dict) -> None:
    """Haskell's ``hashData`` keys witness datums; from version 12 a repeated key is an error.

    ``noDuplicatesDatsDecoder`` (Alonzo/TxWits.hs:356-359) rejects two items
    with one ``hashData``; below 12 ``Map.fromElems`` merges them. vibe's hashes
    collide exactly where Haskell's do.
    """
    v = Version(row["decoder_version"])
    hashes = [
        hash_data(decode_full(v, "Data", dec_data, bytes.fromhex(i["cbor"]))) for i in row["items"]
    ]
    duplicate = len(set(hashes)) < len(hashes)
    assert row["ok"] == (not duplicate or v < Version(12)), row["error"]


@pytest.mark.parametrize("row", _rows("body/datum/"), ids=lambda r: r["id"])
def test_output_datum_verdict_is_haskells(row: dict) -> None:
    """An output's datum option (``DecCBOR (Datum era)``, Data.hs:303-318) gets Haskell's verdict.

    Among the rows: a 65-byte chunk inside an inline datum (rejected by
    ``makeBinaryData``), indefinite chunks of 64 (accepted), integers at
    ±2^64, trailing bytes inside tag 24 (``decodeFull'``) and an indefinite
    tag-24 byte string (``decodeBytes`` is definite below version 12).
    """
    (item,) = row["items"]
    raw = bytes.fromhex(item["cbor"])
    try:
        datum = decode_full(Version(row["decoder_version"]), "Datum", dec_datum, raw)
    except DecoderErrorDeserialiseFailure as e:
        assert not row["ok"], f"vibe rejects ({e}), Haskell accepts"
        return
    assert row["ok"], f"vibe accepts, Haskell: {row['error']}"
    out = serialize_encoding(CONWAY, lambda e: enc_datum(e, datum))
    if raw[0] == 0x82:  # a definite list re-encodes to the same bytes
        assert out == raw
    if isinstance(datum, InlineDatum):
        assert datum_data_hash(datum) == hash_annotated(datum.binary_data.binary)


def test_frozen_table_is_the_generators() -> None:
    """The frozen rows are exactly the generator's corpus (no row edited by hand)."""
    from vibe.tools.oracle.plutus_script_vectors import cases

    keys = ("id", "kind", "era", "protocol_version", "cbor", "items")
    assert [tuple(r[k] for k in keys) for r in cases()] == [
        tuple(r[k] for k in keys) for r in ROWS
    ]
    meta = json.loads(GOLDEN.with_name("plutus_data_scripts.oracle.meta.json").read_text())
    assert meta["rows"] == len(ROWS)


@pytest.mark.oracle
def test_frozen_vectors_are_the_live_oracles() -> None:
    """The live pinned oracle still gives every frozen verdict (skips without the image)."""
    from vibe.tools.oracle.ledger import (
        DEFAULT_IMAGE,
        SubprocessLedgerOracle,
        image_available,
        image_id,
        is_pinned,
    )
    from vibe.tools.oracle.plutus_script_vectors import _ask, cases

    if not image_available(DEFAULT_IMAGE) or not is_pinned(image_id(DEFAULT_IMAGE)):
        pytest.skip(f"pinned ledger oracle image {DEFAULT_IMAGE} is not available")
    meta = json.loads(GOLDEN.with_name("plutus_data_scripts.oracle.meta.json").read_text())
    assert is_pinned(meta["image_id"])
    with SubprocessLedgerOracle() as oracle:
        assert [_ask(oracle, r) for r in cases()] == ROWS


# --- Haskell-written goldens --------------------------------------------------------


def _alonzo_examples() -> Path:
    return LEDGER / "eras/alonzo/impl/testlib/Test/Cardano/Ledger/Alonzo/Examples.hs"


def _spans(buf: bytes, era: str) -> dict[str, list[bytes]]:
    """Witness datums and inline-datum options of an era's ``golden/tx.cbor``, as byte slices.

    The walk uses vibe's token reader only to find extents (``skip_term``),
    never to decide validity.
    """
    from vibe.cardano.binary.decoder import VersionedDecoder

    d = VersionedDecoder(buf, ERA_PROT_VER_LOW[era.capitalize()])

    def item() -> bytes:
        start = d.offset()
        d.skip_term()
        return buf[start : d.offset()]

    found: dict[str, list[bytes]] = {"datum": [], "option": []}
    assert d.decode_list_len() == 4
    n_body = d.decode_map_len()
    for _ in range(n_body):
        key = d.decode_word()
        if key != 1:
            d.skip_term()
            continue
        for _ in range(d.decode_list_len()):
            if d.peek_token_type().name.startswith("MAP"):
                for _ in range(d.decode_map_len()):
                    k = d.decode_word()
                    if k == 2:
                        found["option"].append(item())
                    else:
                        d.skip_term()
            else:
                d.skip_term()
    for _ in range(d.decode_map_len()):
        key = d.decode_word()
        if key == 4:
            if d.peek_token_type().name.startswith("TAG"):
                d.decode_tag()
            for _ in range(d.decode_list_len()):
                found["datum"].append(item())
        else:
            d.skip_term()
    return found


@needs_ledger
@pytest.mark.parametrize("era", ["alonzo", "babbage", "conway"])
def test_golden_tx_datums(era: str) -> None:
    """Witness and inline datums of ``golden/tx.cbor`` decode to ``exampleDatum`` with their bytes.

    ``exampleDatum`` (Alonzo Examples.hs:249-250) is built with the ``Data``
    pattern, so the golden bytes are what ``mkMemoizedEra`` wrote: vibe's
    :func:`mk_data` must write the same bytes, and an inline datum
    (``dataToBinaryData exampleDatum``, Babbage Examples.hs:184) is the same
    bytes again.
    """
    buf = (LEDGER / f"eras/{era}/impl/golden/tx.cbor").read_bytes()
    v = ERA_PROT_VER_LOW[era.capitalize()]
    expected = haskell_data_binding(_alonzo_examples(), "exampleDatum")
    found = _spans(buf, era)
    assert found["datum"]
    for raw in found["datum"]:
        d = decode_full(v, "Data", dec_data, raw)
        assert data_eq(un_data(d), expected)
        assert d.original_bytes == raw == mk_data(expected).original_bytes
        assert d == mk_data(expected)
        assert serialize(v, d) == raw
    inline = []
    for raw in found["option"]:
        datum = decode_full(v, "Datum", dec_datum, raw)
        assert isinstance(datum, DatumHash | InlineDatum)
        if isinstance(datum, InlineDatum):
            inline.append(datum)
            assert datum == mk_inline_datum(expected)
            assert data_eq(un_data(binary_data_to_data(datum.binary_data)), expected)
        assert serialize_encoding(v, lambda e, x=datum: enc_datum(e, x)) == raw
    assert bool(inline) == (era != "alonzo")


@needs_ledger
@pytest.mark.parametrize("era", ["alonzo", "babbage", "conway"])
def test_translation_datums_keep_their_bytes(era: str) -> None:
    """Every inline datum in ``golden/translations.cbor`` (Haskell ``Arbitrary`` UTxOs) is ``BinaryData``.

    The UTxO outputs were written by Haskell's encoder; ``makeBinaryData``
    accepted each one when Haskell decoded the file in its own golden test, so
    vibe's must too, keeping the bytes.
    """
    from vibe.cardano.binary.decoder import VersionedDecoder

    buf = (LEDGER / f"eras/{era}/impl/golden/translations.cbor").read_bytes()
    count = 0
    pos = 0
    pat = b"\x82\x01\xd8\x18"  # [1, #6.24(...)]: an inline datum option
    while (pos := buf.find(pat, pos)) >= 0:
        d = VersionedDecoder(buf, ERA_PROT_VER_LOW["Babbage"], offset=pos + 2)
        try:
            bd = dec_binary_data(d)
        except DecoderErrorDeserialiseFailure:
            pos += 1  # the pattern inside some other value, not an option
            continue
        assert bd.original_bytes == buf[d.offset() - len(bd.binary) : d.offset()]
        assert encode_data(decode_data(bd.binary)) == bd.binary
        count += 1
        pos = d.offset()
    if era == "alonzo":
        assert count == 0  # Alonzo outputs have no inline datums
    else:
        assert count >= 50


# --- uplc 1.71 boundary corpus (module 5.2) through the wrappers --------------------


@pytest.mark.parametrize("case", DECODE_CASES, ids=lambda c: c.name)
def test_uplc_boundary_corpus_through_ledger_wrappers(case) -> None:
    """``dec_data`` and ``make_binary_data`` give uplc 1.71's answer on each boundary case.

    The recorded oracle decodes with ``deserialiseOrFail`` (bytes after the
    value ignored), so ``trailing_byte`` is compared with a stream decode;
    ``makeBinaryData`` uses ``decodeFull'`` and must reject it.
    """
    expected = json.loads(UPLC_GOLDEN.read_text())["decode"][case.name]
    cbor = case.build()
    if case.name == "trailing_byte":
        from vibe.cardano.binary.decoder import VersionedDecoder

        d = dec_data(VersionedDecoder(cbor, CONWAY))
        assert as_answer(encode_data(un_data(d))) == expected
        with pytest.raises(InvalidBinaryData):
            make_binary_data(cbor)
        return
    try:
        d = decode_full(CONWAY, "Data", dec_data, cbor)
    except DecoderErrorDeserialiseFailure:
        assert expected == {"error_class": "decode"}
        with pytest.raises(InvalidBinaryData):
            make_binary_data(cbor)
        return
    assert as_answer(encode_data(un_data(d))) == expected
    assert d.original_bytes == cbor
    bd = make_binary_data(cbor)
    assert bd.original_bytes == cbor and data_to_binary_data(d) == bd
    assert hash_binary_data(bd) == hash_data(d) == SafeHash(hash_annotated(cbor))


# --- structure ----------------------------------------------------------------------


def test_datum_constructors() -> None:
    """``datumDataHash`` (Data.hs:337-342) and ``mkHashedDatum`` (Data.hs:334-335)."""
    value = decode_data(bytes.fromhex("d8799f0102ff"))
    assert datum_data_hash(NO_DATUM) is None
    hashed = mk_hashed_datum(value)
    assert hashed.data_hash == hash_data(mk_data(value))
    assert datum_data_hash(mk_inline_datum(value)) == hashed.data_hash
    with pytest.raises(TypeError):
        enc_datum(None, NO_DATUM)  # type: ignore[arg-type]


def test_binary_data_round_trip() -> None:
    """``decodeBinaryData`` memoizes the same bytes; ``BinaryData`` encodes as tag 24."""
    raw = bytes.fromhex("d8799f1801ff")  # non-canonical 1: kept as is
    bd = make_binary_data(raw)
    d = decode_binary_data(bd)
    assert d.original_bytes == raw and data_to_binary_data(d) == bd
    assert serialize(CONWAY, bd) == b"\xd8\x18\x46" + raw
    assert d != mk_data(un_data(d))  # same value, other bytes: MemoBytes Eq compares both
    assert data_eq(un_data(d), un_data(mk_data(un_data(d))))
    with pytest.raises(DataDecodeError):
        decode_binary_data(BinaryData(b"\x61a"))
    assert isinstance(d, Data)


# --- full preview history (where a preview ImmutableDB is) --------------------------


@pytest.mark.slow
@pytest.mark.oracle  # a preview ImmutableDB outside the repository (m7.0.15)
@pytest.mark.skipif(
    not os.environ.get("VIBE_PREVIEW_IMMUTABLE"),
    reason="set VIBE_PREVIEW_IMMUTABLE to a preview ImmutableDB's immutable directory",
)
def test_preview_witness_datums_hash_to_output_datum_hashes() -> None:
    """Every witness datum of preview history hashes to a datum hash some output carries.

    Haskell accepted each of these transactions, and its UTXOW rule only lets
    a witness datum through when its ``hashData`` is a datum hash the
    transaction needs (a spent output's, or an output's of the transaction or
    its reference inputs: ``MissingRequiredDatums`` /
    ``NotAllowedSupplementalDatums``). Every such hash is carried by an output
    created earlier in the chain or by the transaction itself, so scanning the
    chain from genesis, each witness datum vibe hashes over its original bytes
    must hit one. Measured on a full preview ImmutableDB (2026-12-23):
    20,781 chunks, 5,889,774 Alonzo-to-Conway transactions, 792,554 witness
    datums, every one resolved.
    """
    from vibe.cardano.ledger.core.plutus.data import DatumHash as OutputDatumHash
    from vibe.cardano.testing.tx_walk import chunk_txs

    immutable = Path(os.environ["VIBE_PREVIEW_IMMUTABLE"])
    versions = {e: ERA_PROT_VER_LOW[e] for e in ("Alonzo", "Babbage", "Conway")}
    chunks = sorted(int(p.stem) for p in immutable.glob("*.chunk"))
    seen: set[bytes] = set()
    n = 0
    for c in chunks:
        for tid, era, tx in chunk_txs(immutable, c):
            v = versions[era]
            seen.update(tx.output_datum_hashes)
            for raw in tx.datum_options:
                opt = decode_full(v, "Datum", dec_datum, raw)
                if isinstance(opt, OutputDatumHash):
                    seen.add(opt.data_hash)
            for raw in tx.datums:
                d = decode_full(v, "Data", dec_data, raw)
                assert d.original_bytes == raw
                assert hash_data(d) in seen, tid
                n += 1
    assert n > 0
