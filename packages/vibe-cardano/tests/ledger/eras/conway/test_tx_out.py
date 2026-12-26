"""Conway/Babbage transaction outputs against Haskell (plan module m7.1.8, value-txout).

Evidence, all from cardano-node 11.2.4 (Haskell only):

* ``../../golden/tx_out.oracle.jsonl``: the ledger oracle's verdict on each crafted
  output and mint map, decoded where the node decodes it (a minimal Conway or Babbage
  body, and the same body in a transaction) at the era's ``eraProtVerLow``, frozen with
  the pinned image ID (``vibe.tools.oracle.tx_out_vectors``). vibe must agree on every
  verdict, decoding the output alone with ``decode_babbage_tx_out`` and the container
  through the facade; the rows the pinned pycardano fork still gets wrong are strict
  xfails in ``tests/conformance/divergences/serialization.toml``.
* every output of the Haskell-accepted transactions of the fork's 1500 frozen 11.2.4
  verdicts, of ``tests/conformance/vectors/ledger/apply_tx.jsonl`` and of the preview
  chunks 30380-30382 decodes, keeps its original bytes (``Sized`` size = their length)
  and converts to the compact in-state form, which MemPack round-trips.

Haskell: ``decodeBabbageTxOut`` (vendor/cardano-ledger/eras/babbage/impl/src/Cardano/
Ledger/Babbage/TxOut.hs:555-676), ``decodeMaryValue`` and ``decodeMultiAsset``
(vendor/cardano-ledger/eras/mary/impl/src/Cardano/Ledger/Mary/Value.hs:299-352),
``decodeSized`` (vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/
Binary/Decoding/Sized.hs:63-71), ``mkTxOut`` (Babbage/TxOut.hs:436-472).
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder, decode_full
from vibe.cardano.binary.decoding import DecoderErrorDeserialiseFailure, Version
from vibe.cardano.core_types import Tx, TxBody, TxOut, original_cbor
from vibe.cardano.ledger.core.tx_out import (
    CompactTxOut,
    TxOutEra,
    tx_out_field_spans,
    tx_out_from_wire,
)
from vibe.cardano.ledger.eras.conway.tx_out import (
    BabbageTxOut,
    ConwayTxOut,
    SizedTxOut,
    decode_babbage_tx_out,
    decode_sized_tx_out,
    decode_tx_out_bytes,
)

pytestmark = pytest.mark.unit

TESTS = Path(__file__).resolve().parents[3]
REPO = TESTS.parents[2]
GOLDEN = TESTS / "ledger/golden/tx_out.oracle.jsonl"
ROWS = [json.loads(line) for line in GOLDEN.read_text().splitlines() if line]
FORK_VECTORS = REPO / "vendor/pycardano/test/resources/haskell/ledger_oracle/conway_tx_decode.json"
APPLY_TX = REPO / "tests/conformance/vectors/ledger/apply_tx.jsonl"
IMMUTABLE = TESTS / "fixtures/haskell-db/preview/immutable"
CONSENSUS_GOLDEN = REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden"
FAILURE = re.compile(r'DecoderErrorDeserialiseFailure "\w+" \(DeserialiseFailure (\d+) ')
ERA = {"conway": TxOutEra.CONWAY, "babbage": TxOutEra.BABBAGE}


def _require(path: Path) -> Path:
    if not path.exists():
        pytest.fail(f"{path.relative_to(REPO)} is missing: run `git submodule update --init`")
    return path


def _rows(what: str) -> list[dict]:
    rows = [r for r in ROWS if r["items"][0]["what"] == what]
    assert rows, what
    return rows


def _haskell_offset(row: dict) -> int:
    m = FAILURE.match(row["error"] or "")
    assert m, row["error"]
    return int(m.group(1))


def _check_accepted(out: TxOut, raw: bytes, era: TxOutEra) -> None:
    """An accepted output keeps its bytes and has a compact form MemPack round-trips.

    The bytes are the ``original_cbor`` the fork keeps, never a re-encoding: the
    fork's ``to_cbor`` of a decoded output whose inline datum is a CBOR list raises
    ``TypeError`` (a held-off row for the pycardano fork lane; no verdict reads it).
    """
    assert original_cbor(out) == raw
    compact = tx_out_from_wire(out, era)
    assert CompactTxOut.from_mempack(compact.mempack(), era) == compact
    assert compact.coin() == out.amount.coin


# --- the frozen 11.2.4 oracle table ------------------------------------------------


def test_the_wire_type_is_the_facades() -> None:
    """``TxOut ConwayEra = BabbageTxOut ConwayEra``: one type, the fork's ``TransactionOutput``."""
    assert BabbageTxOut is TxOut
    assert ConwayTxOut is TxOut


@pytest.mark.parametrize("row", _rows("output"), ids=lambda r: r["id"])
def test_output_verdict_is_haskells(row: dict) -> None:
    """The output alone, at the version Haskell decoded the body at, gets Haskell's verdict.

    Haskell's failure offset lies inside the output (so the verdict is the output's);
    vibe reports the output's own offset (the fork does not track offsets inside it,
    held off for the pycardano fork lane), or Haskell's where vibe's own walker refuses.
    """
    (item,) = row["items"]
    raw = bytes.fromhex(item["cbor"])
    version = row["decoder_version"]
    try:
        sized = decode_full(Version(version), "TxOut", decode_sized_tx_out, raw)
    except DecoderErrorDeserialiseFailure as e:
        assert not row["ok"], f"vibe rejects ({e}), Haskell accepts"
        hs = _haskell_offset(row) - item["offset"]
        assert 0 <= hs <= len(raw), row["error"]
        # 0 for a fork refusal; Haskell's own offset for vibe's reference-script walker
        # (``check_native_script_ref``, which reads the heads as Haskell does).
        assert e.offset in (0, hs), (e.offset, hs)
        return
    assert row["ok"], f"vibe accepts, Haskell: {row['error']}"
    assert sized.size == len(raw)
    _check_accepted(sized.value, raw, ERA[row["era"]])


@pytest.mark.parametrize("row", ROWS, ids=lambda r: r["id"])
def test_container_verdict_is_haskells(row: dict) -> None:
    """The whole body or transaction through the facade gets Haskell's verdict (outputs and mint)."""
    cbor = bytes.fromhex(row["cbor"])
    cls = TxBody if row["kind"] == "txbody" else Tx
    try:
        cls.from_cbor(cbor, protocol_version=row["decoder_version"])
    except Exception as e:
        assert not row["ok"], f"vibe rejects ({e}), Haskell accepts"
        return
    assert row["ok"], f"vibe accepts, Haskell: {row['error']}"


def test_the_version_gates_show_in_the_table() -> None:
    """Mutation guard: the rows differ between 9 and 7 exactly where a version gate is.

    Zero quantities, empty asset maps and repeated keys are refused at 9 and pruned
    or merged below (``decodeMultiAsset``, Value.hs:333-346; ``decodeMap`` counts the
    entries from 9); an empty mint is refused from 9 (Conway TxBody.hs); pointers out
    of range are refused at 9 and normalised at 7 (``fromCborBothAddr``,
    Address.hs:459-476); PlutusV3 is a Conway language. The 1489-asset map with one
    zero fits once pruned, so only the zero refuses it at 9. Decoding at the wrong
    version would flip these rows.
    """
    by_id = {r["id"]: r for r in ROWS}
    flips = sorted(
        r["id"].removeprefix("txbody/conway/")
        for r in ROWS
        if r["id"].startswith("txbody/conway/")
        and r["ok"] != by_id[r["id"].replace("/conway/", "/babbage/")]["ok"]
    )
    assert flips == [
        "mint/compact_bound_1489_one_zero",
        "mint/duplicate_policy",
        "mint/empty",
        "mint/empty_asset_map",
        "mint/zero",
        "output/addr_pointer_legacy_slot_2^33",
        "output/addr_pointer_slot_2^33",
        "output/ma_compact_bound_1489_one_zero",
        "output/ma_duplicate_asset",
        "output/ma_duplicate_policy",
        "output/ma_duplicate_policy_second_empty",
        "output/ma_empty_and_full_policy",
        "output/ma_empty_asset_map",
        "output/ma_zero_and_nonzero",
        "output/ma_zero_quantity",
        "output/script_plutus_v3",
    ], flips
    # ...and decoding a Conway row at 7 gives the Babbage answer, for a gated output.
    row = by_id["txbody/conway/output/ma_zero_quantity"]
    raw = bytes.fromhex(row["items"][0]["cbor"])
    with pytest.raises(DecoderErrorDeserialiseFailure, match="cannot contain zeros"):
        decode_tx_out_bytes(raw, 9)
    assert len(decode_tx_out_bytes(raw, 7).amount.multi_asset) == 0


def test_frozen_table_is_the_generators() -> None:
    """The frozen rows are the generator's cases (the answers aside), from a pinned image."""
    from vibe.tools.oracle.ledger import is_pinned
    from vibe.tools.oracle.tx_out_vectors import cases

    asked = [{k: v for k, v in r.items() if k in cases()[0]} for r in ROWS]
    assert asked == cases()
    meta = json.loads(GOLDEN.with_name("tx_out.oracle.meta.json").read_text())
    assert is_pinned(meta["image_id"]) and meta["rows"] == len(ROWS)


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
    from vibe.tools.oracle.tx_out_vectors import _ask, cases

    if not image_available(DEFAULT_IMAGE) or not is_pinned(image_id(DEFAULT_IMAGE)):
        pytest.skip(f"pinned ledger oracle image {DEFAULT_IMAGE} is not available")
    with SubprocessLedgerOracle() as oracle:
        assert [_ask(oracle, r) for r in cases()] == ROWS


# --- the decoder's contract ----------------------------------------------------------


def test_decode_reads_exactly_one_item_and_reports_its_offset() -> None:
    """The next item is the output; the decoder moves past it, and a failure names its offset."""
    good = bytes.fromhex(ROWS[0]["items"][0]["cbor"])
    zero = bytes.fromhex(
        next(r for r in ROWS if r["id"] == "txbody/conway/output/ma_zero_quantity")["items"][0][
            "cbor"
        ]
    )
    d = VersionedDecoder(b"\x83" + good + good + zero, Version(9))
    d.decode_list_len()
    first = decode_babbage_tx_out(d)
    assert d.offset() == 1 + len(good)
    assert original_cbor(decode_babbage_tx_out(d)) == original_cbor(first) == good
    with pytest.raises(DecoderErrorDeserialiseFailure) as e:
        decode_babbage_tx_out(d)
    assert e.value.offset == 1 + 2 * len(good)


def test_dijkstra_is_upgrade_track() -> None:
    good = bytes.fromhex(ROWS[0]["items"][0]["cbor"])
    with pytest.raises(NotImplementedError, match="Dijkstra"):
        decode_tx_out_bytes(good, 12)


# --- the real corpora -----------------------------------------------------------------


def _body_outputs(body: bytes) -> list[bytes]:
    """The encoded outputs (key 1) and collateral return (key 16) of an encoded body."""
    d = VersionedDecoder(body, Version(9))
    out = []
    n = d.decode_map_len_or_indef()
    i = 0
    while (i < n) if n is not None else not d.decode_break_or():
        key = d.decode_word()
        if key == 1:
            m = d.decode_list_len_or_indef()
            j = 0
            while (j < m) if m is not None else not d.decode_break_or():
                start = d.offset()
                d.skip_term()
                out.append(body[start : d.offset()])
                j += 1
        elif key == 16:
            start = d.offset()
            d.skip_term()
            out.append(body[start : d.offset()])
        else:
            d.skip_term()
        i += 1
    return out


def _check_tx(raw: bytes, version: int) -> int:
    tx = Tx.from_cbor(raw, protocol_version=version)
    body = tx.transaction_body.original_cbor
    outputs = _body_outputs(body)
    wire = list(tx.transaction_body.outputs)
    if tx.transaction_body.collateral_return is not None:
        wire.append(tx.transaction_body.collateral_return)
    assert [original_cbor(o) for o in wire] == outputs
    era = TxOutEra.CONWAY if version >= 9 else TxOutEra.BABBAGE
    for raw_out in outputs:
        sized = decode_full(Version(version), "TxOut", decode_sized_tx_out, raw_out)
        assert isinstance(sized, SizedTxOut) and sized.size == len(raw_out)
        _check_accepted(sized.value, raw_out, era)
    return len(outputs)


# Babbage genesis delegation and MIR certificates: M7.1.4e (VNODE-687), as in
# ledger/core/test_core_types_swap.py.
PRE_CONWAY_CERT_ROWS = ("s6 genesis delegation at babbage", "s6 mir to ")


def test_fork_vector_outputs_decode() -> None:
    """Every output of every transaction Haskell accepts in the fork's 1500 frozen verdicts."""
    vectors = json.loads(_require(FORK_VECTORS).read_text())["vectors"]
    assert len(vectors) == 1500
    txs = outs = 0
    for v in vectors:
        if v["haskell_ok"] not in (True, "True") or v["name"].startswith(PRE_CONWAY_CERT_ROWS):
            continue
        outs += _check_tx(bytes.fromhex(v["cbor"]), v.get("protocol_version", 10))
        txs += 1
    assert (txs, outs) == (466, 471), (txs, outs)


def test_apply_tx_vector_outputs_decode() -> None:
    """Every output of the transactions the 11.2.4 mempool was given.

    The 7 ``short_signature`` rows are refused at decode (a 63-byte signature) and
    hold nothing else; the other 493 decode.
    """
    rows = [json.loads(line) for line in _require(APPLY_TX).read_text().splitlines() if line]
    assert len(rows) == 500
    rows = [r for r in rows if r["kind"] != "short_signature"]
    assert len(rows) == 493
    outs = sum(_check_tx(bytes.fromhex(r["cbor"]), 10) for r in rows)
    assert outs == 1103, outs


def test_preview_chunk_outputs_decode() -> None:
    """Every output of the Conway transactions of the Haskell-written preview chunks."""
    from vibe.cardano.testing.tx_walk import _items, _pairs, _skip, _uint  # CBOR heads

    txs = outs = 0
    for chunk in (30380, 30381, 30382):
        data = _require(IMMUTABLE / f"{chunk:05d}.chunk").read_bytes()
        sec = (IMMUTABLE / f"{chunk:05d}.secondary").read_bytes()
        for i in range(0, len(sec), 56):
            off = int.from_bytes(sec[i : i + 8])
            if data[off] != 0x82 or data[off + 1] != 7:
                continue
            parts, _ = _items(data, off + 2)
            bodies, _ = _items(data, parts[1])
            wits, _ = _items(data, parts[2])
            aux = {_uint(data, k): data[v : _skip(data, v)] for k, v in _pairs(data, parts[3])}
            invalid = {_uint(data, p) for p in _items(data, parts[4])[0]}
            for t, (body, w) in enumerate(zip(bodies, wits, strict=True)):
                body_raw = data[body : _skip(data, body)]
                valid = b"\xf4" if t in invalid else b"\xf5"
                raw = b"\x84" + body_raw + data[w : _skip(data, w)] + valid + aux.get(t, b"\xf6")
                assert hashlib.blake2b(body_raw, digest_size=32).digest() == bytes(
                    Tx.from_cbor(raw, protocol_version=10).id
                )
                outs += _check_tx(raw, 10)
                txs += 1
    assert (txs, outs) == (418, 1319), (txs, outs)


def test_no_result_utxo_golden_is_left_undecoded() -> None:
    """The consensus N2C goldens at the 11.2.4 pin hold no ``Result_*UTxO*`` query result.

    A ``GetUTxOByAddress`` / ``GetUTxOByTxIn`` / ``GetUTxOWhole`` result golden would
    carry ``TxOut`` values in their CBOR form; none is vendored (360 golden files, the
    ``Result_*`` ones are the epoch, tip, parameter, stake and peer-snapshot queries).
    When a repin adds one, this test fails: decode its outputs here.
    """
    files = list(_require(CONSENSUS_GOLDEN).rglob("*"))
    assert len([f for f in files if f.is_file()]) >= 300
    assert not [f for f in files if f.name.startswith("Result_") and "UTxO" in f.name]


# --- the field spans the converter reads ------------------------------------------------


def test_field_spans() -> None:
    legacy = bytes.fromhex(
        next(r for r in ROWS if r["id"] == "txbody/conway/output/legacy3_datum_hash")["items"][0][
            "cbor"
        ]
    )
    spans = tx_out_field_spans(legacy)
    assert sorted(spans) == [0, 1, 2] and spans[2][1] == len(legacy)
    repeated = bytes.fromhex(
        next(r for r in ROWS if r["id"] == "txbody/babbage/output/map_repeated_value_key")[
            "items"
        ][0]["cbor"]
    )
    # SparseKeyed applies the fields in order: the last value key is the one kept.
    assert tx_out_field_spans(repeated)[1][1] == len(repeated)


# --- the converter against Haskell's MemPack bytes ----------------------------------------

PREVIEW_TX_OUTS = TESTS / "ledger/golden/tx_out_mempack_preview.json"


def _cbor_head(major: int, n: int) -> bytes:
    if n < 24:
        return bytes([major << 5 | n])
    for ai, width in ((24, 1), (25, 2), (26, 4), (27, 8)):
        if n < 1 << (8 * width):
            return bytes([major << 5 | ai]) + n.to_bytes(width, "big")
    raise ValueError(n)


def _bstr(b: bytes) -> bytes:
    return _cbor_head(2, len(b)) + b


def _wire_of(v: dict) -> bytes:
    """A Conway map-form output with the vector's ``viewTxOut`` fields."""
    coin = _cbor_head(0, v["coin"])
    if v["multi_asset"]:
        ma = _cbor_head(5, len(v["multi_asset"]))
        for pid, assets in sorted(v["multi_asset"].items()):
            ma += _bstr(bytes.fromhex(pid)) + _cbor_head(5, len(assets))
            for name, q in sorted(assets.items(), key=lambda kv: bytes.fromhex(kv[0])):
                ma += _bstr(bytes.fromhex(name)) + _cbor_head(0, q)
        value = b"\x82" + coin + ma
    else:
        value = coin
    fields = [b"\x00" + _bstr(bytes.fromhex(v["address"])), b"\x01" + value]
    if v["datum"] and "hash" in v["datum"]:
        fields.append(b"\x02\x82\x00" + _bstr(bytes.fromhex(v["datum"]["hash"])))
    elif v["datum"]:
        fields.append(b"\x02\x82\x01\xd8\x18" + _bstr(bytes.fromhex(v["datum"]["inline"])))
    if v["script"] and "native" in v["script"]:
        inner = b"\x82\x00" + bytes.fromhex(v["script"]["native"])
        fields.append(b"\x03\xd8\x18" + _bstr(inner))
    elif v["script"]:
        inner = _cbor_head(4, 2) + _cbor_head(0, v["script"]["plutus"] + 1)
        inner += _bstr(bytes.fromhex(v["script"]["bytes"]))  # the PlutusBinary
        fields.append(b"\x03\xd8\x18" + _bstr(inner))
    return _cbor_head(5, len(fields)) + b"".join(fields)


@pytest.mark.parametrize(
    "v", json.loads(PREVIEW_TX_OUTS.read_text())["vectors"], ids=lambda v: v["case"]
)
def test_wire_to_compact_is_haskells_mempack(v: dict) -> None:
    """``mkTxOut`` of the wire output is the Haskell node's MemPack ``TxOut``, byte for byte.

    The vectors are a preview LedgerDB's own entries (one per constructor, address,
    datum and script shape); the wire output carries the same ``viewTxOut`` fields,
    decoded at 9 and converted (``tx_out_from_wire``). The AddrHash28 forms (tags 2,
    3), the inline datum's ``BinaryData`` bytes and a native script's original bytes
    each show here.
    """
    raw = _wire_of(v)
    out = decode_tx_out_bytes(raw, 9)
    assert original_cbor(out) == raw
    assert tx_out_from_wire(out, TxOutEra.CONWAY).mempack() == bytes.fromhex(v["tx_out"])
