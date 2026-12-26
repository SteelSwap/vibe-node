"""Freeze Haskell's verdicts on transaction outputs, values and mint maps (plan module m7.1.8).

``BabbageTxOut``, ``MaryValue`` and ``MultiAsset`` have no decode kind of their own in
the ledger oracle (infra/ledger-oracle, ``LedgerOracle.Decode``), so each crafted value
is placed where cardano-node 11.2.4 decodes it and the oracle runs the era's own
decoder over the whole container:

* ``txbody`` (``decodeFullAnnotator`` of ``TxBody TopTx era``): a minimal body (one
  input, one output, a fee) whose output is the case (``decodeBabbageTxOut
  fromCborBothAddr``, Babbage/TxOut.hs:521-523, 555-676; ``decodeMaryValue`` and
  ``decodeMultiAsset``, Mary/Value.hs:299-352), or whose mint field (key 9,
  ``DecCBOR MultiAsset``, Value.hs:185-186) is the case;
* ``tx`` (``decodeFullAnnotator`` of ``Tx TopTx era``): the same body in a
  transaction with an empty witness set, ``True`` and no auxiliary data.

Every case is asked for Conway and Babbage at the era's ``eraProtVerLow`` (9 and 7, the
version the node decodes at), so each version gate of the decoders shows. The
container around the value is a minimal valid one, so the verdict is the value's. Every
row records its item: the value's bytes, what it is and its offset in the container,
so a test can decode the item alone and compare the offset Haskell's error names.

Usage (needs a pinned ``vibe-node/ledger-oracle`` image; set
``VIBE_LEDGER_ORACLE_IMAGE`` to its tag)::

    python -m vibe.tools.oracle.tx_out_vectors          # write the vectors
    python -m vibe.tools.oracle.tx_out_vectors --check  # compare with the oracle
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from vibe.tools.oracle.ledger import (
    DEFAULT_IMAGE,
    SubprocessLedgerOracle,
    image_id,
    require_freezable,
)
from vibe.tools.oracle.plutus_script_vectors import (
    ADDR,
    D_OK,
    DH,
    FLAT,
    KH,
    SIG,
    TXID,
    _head,
    arr,
    arr_indef,
    bignum,
    bstr,
    bstr_indef,
    cmap,
    nint,
    tag24,
    uint,
)

REPO = Path(__file__).resolve().parents[6]
OUT_DIR = REPO / "packages/vibe-cardano/tests/ledger/golden"
OUT = OUT_DIR / "tx_out.oracle.jsonl"
META = OUT_DIR / "tx_out.oracle.meta.json"

PID = bytes(range(28))
PID2 = bytes(range(1, 29))
COIN = uint(2_000_000)


def cmap_indef(*pairs: tuple[bytes, bytes]) -> bytes:
    return b"\xbf" + b"".join(k + v for k, v in pairs) + b"\xff"


def _word7s(n: int) -> bytes:
    """``putVariableLengthWord64``: 7-bit groups, high group first (Address.hs:372-373)."""
    groups = [n & 0x7F]
    n >>= 7
    while n:
        groups.append(0x80 | (n & 0x7F))
        n >>= 7
    return bytes(reversed(groups))


def _ptr_addr(slot: int, tx_ix: int, cert_ix: int) -> bytes:
    """A testnet pointer address with a key payment credential (header 0x40)."""
    return b"\x40" + bytes(range(50, 78)) + _word7s(slot) + _word7s(tx_ix) + _word7s(cert_ix)


def _assets(n: int, zeros: int = 0) -> bytes:
    """``{name: quantity}``: ``n`` assets named by two big-endian bytes, the last ``zeros`` 0."""
    return _head(5, n) + b"".join(
        bstr(i.to_bytes(2, "big")) + uint(0 if i >= n - zeros else 1) for i in range(n)
    )


def _ma(*policies: tuple[bytes, bytes]) -> bytes:
    return cmap(*((bstr(pid), assets) for pid, assets in policies))


def _value(ma: bytes) -> bytes:
    return arr(COIN, ma)


def _out(value: bytes, addr: bytes = bstr(ADDR), *extra: tuple[bytes, bytes]) -> bytes:
    """A map-form output ``{0: addr, 1: value, ...}``."""
    return cmap((uint(0), addr), (uint(1), value), *extra)


ONE = cmap((bstr(b"a"), uint(1)))

# Outputs: (id, bytes). The legacy array and the map form, the value, the multi-asset
# map, the datum option, the reference script and the address.
OUTPUT_CASES: list[tuple[str, bytes]] = [
    # The two forms (decodeBabbageTxOut, B:562-591, 618-676).
    ("legacy2", arr(bstr(ADDR), COIN)),
    ("legacy3_datum_hash", arr(bstr(ADDR), COIN, bstr(DH))),
    ("legacy3_inline_datum_tag", arr(bstr(ADDR), COIN, arr(uint(1), tag24(D_OK)))),
    ("legacy3_null_datum_hash", arr(bstr(ADDR), COIN, b"\xf6")),
    ("legacy4", arr(bstr(ADDR), COIN, bstr(DH), uint(0))),
    ("legacy1", arr(bstr(ADDR))),
    ("legacy_indef2", arr_indef(bstr(ADDR), COIN)),
    ("legacy_indef3_datum_hash", arr_indef(bstr(ADDR), COIN, bstr(DH))),
    ("legacy_indef4", arr_indef(bstr(ADDR), COIN, bstr(DH), uint(0))),
    ("map_basic", _out(COIN)),
    ("map_indefinite", cmap_indef((uint(0), bstr(ADDR)), (uint(1), COIN))),
    ("map_value_first", cmap((uint(1), COIN), (uint(0), bstr(ADDR)))),
    ("map_no_value", cmap((uint(0), bstr(ADDR)))),
    ("map_no_address", cmap((uint(1), COIN))),
    ("map_key4_unknown", _out(COIN, bstr(ADDR), (uint(4), uint(0)))),
    ("map_repeated_value_key", cmap((uint(0), bstr(ADDR)), (uint(1), COIN), (uint(1), COIN))),
    ("map_empty", cmap()),
    ("not_a_list_or_map", uint(0)),
    # The value (decodeMaryValue, Mary/Value.hs:299-322).
    ("coin_word64_max", _out(uint(2**64 - 1))),
    ("coin_bignum_2^64", _out(bignum(2**64))),
    ("coin_negative", _out(nint(-1))),
    ("coin_non_canonical_head", _out(uint(2_000_000, 8))),
    ("value_ada_only_pair", _out(arr(COIN, cmap()))),
    ("value_indefinite_pair", _out(arr_indef(COIN, _ma((PID, ONE))))),
    ("value_arity3", _out(arr(COIN, _ma((PID, ONE)), uint(0)))),
    ("value_arity1", _out(arr(COIN))),
    ("value_text", _out(b"\x61a")),
    ("value_non_canonical_quantity", _out(_value(_ma((PID, cmap((bstr(b"a"), uint(5, 8)))))))),
    ("value_non_canonical_coin_in_pair", _out(arr(uint(7, 4), _ma((PID, ONE))))),
    # The multi-asset map (decodeMultiAsset, Mary/Value.hs:331-352).
    ("ma_one", _out(_value(_ma((PID, ONE))))),
    ("ma_zero_quantity", _out(_value(_ma((PID, cmap((bstr(b"a"), uint(0)))))))),
    (
        "ma_zero_and_nonzero",
        _out(_value(_ma((PID, cmap((bstr(b"a"), uint(0)), (bstr(b"b"), uint(1))))))),
    ),
    ("ma_empty_asset_map", _out(_value(_ma((PID, cmap()))))),
    ("ma_empty_and_full_policy", _out(_value(_ma((PID, cmap()), (PID2, ONE))))),
    ("ma_quantity_word64_max", _out(_value(_ma((PID, cmap((bstr(b"a"), uint(2**64 - 1)))))))),
    ("ma_quantity_bignum_2^64", _out(_value(_ma((PID, cmap((bstr(b"a"), bignum(2**64)))))))),
    ("ma_quantity_negative", _out(_value(_ma((PID, cmap((bstr(b"a"), nint(-1)))))))),
    ("ma_asset_name_32", _out(_value(_ma((PID, cmap((bstr(b"n" * 32), uint(1)))))))),
    ("ma_asset_name_33", _out(_value(_ma((PID, cmap((bstr(b"n" * 33), uint(1)))))))),
    ("ma_asset_name_empty", _out(_value(_ma((PID, cmap((bstr(b""), uint(1)))))))),
    ("ma_asset_name_text", _out(_value(_ma((PID, cmap((b"\x61a", uint(1)))))))),
    ("ma_asset_name_indef_bytes", _out(_value(_ma((PID, cmap((bstr_indef(b"a"), uint(1)))))))),
    ("ma_policy_27", _out(_value(cmap((bstr(PID[:27]), ONE))))),
    ("ma_policy_29", _out(_value(cmap((bstr(PID + b"\x00"), ONE))))),
    ("ma_duplicate_policy", _out(_value(cmap((bstr(PID), ONE), (bstr(PID), ONE))))),
    (
        "ma_duplicate_policy_second_empty",
        _out(_value(cmap((bstr(PID), ONE), (bstr(PID), cmap())))),
    ),
    (
        "ma_duplicate_asset",
        _out(_value(_ma((PID, cmap((bstr(b"a"), uint(1)), (bstr(b"a"), uint(2))))))),
    ),
    ("ma_indefinite_outer", _out(_value(cmap_indef((bstr(PID), ONE))))),
    ("ma_indefinite_inner", _out(_value(_ma((PID, cmap_indef((bstr(b"a"), uint(1)))))))),
    ("ma_unsorted_policies", _out(_value(_ma((PID2, ONE), (PID, ONE))))),
    ("ma_compact_bound_1488", _out(_value(_ma((PID, _assets(1488)))))),
    ("ma_compact_bound_1489", _out(_value(_ma((PID, _assets(1489)))))),
    ("ma_compact_bound_1489_one_zero", _out(_value(_ma((PID, _assets(1489, zeros=1)))))),
    # The datum option (Datum, Plutus/Data.hs:220-239, 303-310).
    ("datum_hash", _out(COIN, bstr(ADDR), (uint(2), arr(uint(0), bstr(DH))))),
    ("datum_inline", _out(COIN, bstr(ADDR), (uint(2), arr(uint(1), tag24(D_OK))))),
    (
        "datum_inline_bytes_65",
        _out(COIN, bstr(ADDR), (uint(2), arr(uint(1), tag24(bstr(b"\xab" * 65))))),
    ),
    (
        "datum_inline_bytes_64",
        _out(COIN, bstr(ADDR), (uint(2), arr(uint(1), tag24(bstr(b"\xab" * 64))))),
    ),
    (
        "datum_inline_bytes_indef_64_1",
        _out(
            COIN,
            bstr(ADDR),
            (uint(2), arr(uint(1), tag24(bstr_indef(b"\xab" * 64, b"\xab")))),
        ),
    ),
    ("datum_tag2_unknown", _out(COIN, bstr(ADDR), (uint(2), arr(uint(2), bstr(DH))))),
    # A null under an optional key is not an absent field: the datum decoder runs on it
    # (SparseKeyed, Coders.hs; wave I review).
    ("datum_null", _out(COIN, bstr(ADDR), (uint(2), b"\xf6"))),
    # The bytes inside tag 24 are a definite byte string (decodeNestedCborBytes).
    (
        "datum_inline_tag24_indef_bytes",
        _out(COIN, bstr(ADDR), (uint(2), arr(uint(1), b"\xd8\x18" + bstr_indef(D_OK)))),
    ),
    # The reference script (decodeCIC "Script", B:648-669).
    ("script_native", _out(COIN, bstr(ADDR), (uint(3), tag24(arr(uint(0), SIG))))),
    ("script_plutus_v3", _out(COIN, bstr(ADDR), (uint(3), tag24(arr(uint(3), bstr(FLAT)))))),
    ("script_v4_unknown", _out(COIN, bstr(ADDR), (uint(3), tag24(arr(uint(4), bstr(FLAT)))))),
    ("script_no_tag24", _out(COIN, bstr(ADDR), (uint(3), arr(uint(1), bstr(FLAT))))),
    ("script_null", _out(COIN, bstr(ADDR), (uint(3), b"\xf6"))),
    (
        "script_tag24_indef_bytes",
        _out(COIN, bstr(ADDR), (uint(3), b"\xd8\x18" + bstr_indef(arr(uint(0), SIG)))),
    ),
    (
        "script_trailing_inside_tag24",
        _out(COIN, bstr(ADDR), (uint(3), tag24(arr(uint(1), bstr(FLAT)) + b"\x00"))),
    ),
    (
        "script_native_malformed",
        _out(COIN, bstr(ADDR), (uint(3), tag24(arr(uint(0), arr(uint(0), bstr(KH[:27])))))),
    ),
    (
        "datum_and_script",
        _out(
            COIN,
            bstr(ADDR),
            (uint(2), arr(uint(1), tag24(D_OK))),
            (uint(3), tag24(arr(uint(0), SIG))),
        ),
    ),
    # The address (fromCborBothAddr, Address.hs:459-503).
    ("addr_trailing_byte", _out(COIN, bstr(ADDR + b"\x00"))),
    ("addr_trailing_byte_legacy", arr(bstr(ADDR + b"\x00"), COIN)),
    ("addr_pointer_in_range", _out(COIN, bstr(_ptr_addr(10, 2, 3)))),
    ("addr_pointer_slot_2^33", _out(COIN, bstr(_ptr_addr(2**33, 0, 0)))),
    ("addr_pointer_legacy_slot_2^33", arr(bstr(_ptr_addr(2**33, 0, 0)), COIN)),
    (
        "addr_pointer_non_minimal",
        _out(COIN, bstr(b"\x40" + bytes(range(50, 78)) + b"\x80\x05\x00\x00")),
    ),
    ("addr_reward_header", _out(COIN, bstr(b"\xe0" + bytes(range(50, 78))))),
    ("addr_base", _out(COIN, bstr(b"\x00" + bytes(range(50, 78)) + KH))),
    ("addr_text", _out(COIN, b"\x61a")),
    ("addr_indef_bytes", _out(COIN, bstr_indef(ADDR[:10], ADDR[10:]))),
    ("addr_empty", _out(COIN, bstr(b""))),
]

# Mint maps (key 9, DecCBOR MultiAsset = decodeMultiAsset decodeIntegerBounded64).
MINT_CASES: list[tuple[str, bytes]] = [
    ("one", _ma((PID, ONE))),
    ("negative", _ma((PID, cmap((bstr(b"a"), nint(-5)))))),
    ("zero", _ma((PID, cmap((bstr(b"a"), uint(0)))))),
    ("empty_asset_map", _ma((PID, cmap()))),
    ("empty", cmap()),
    ("asset_name_33", _ma((PID, cmap((bstr(b"n" * 33), uint(1)))))),
    ("duplicate_policy", cmap((bstr(PID), ONE), (bstr(PID), ONE))),
    ("indefinite_outer", cmap_indef((bstr(PID), ONE))),
    ("compact_bound_1488", _ma((PID, _assets(1488)))),
    ("compact_bound_1489", _ma((PID, _assets(1489)))),
    ("compact_bound_1489_one_zero", _ma((PID, _assets(1489, zeros=1)))),
]

_INPUTS = arr(arr(bstr(TXID), uint(0)))
_FEE = uint(200_000)


def body_with_output(out: bytes) -> tuple[bytes, int]:
    """A body ``{0: [input], 1: [out], 2: fee}`` and the offset of ``out`` in it."""
    head = _head(5, 3) + uint(0) + _INPUTS + uint(1) + _head(4, 1)
    return head + out + uint(2) + _FEE, len(head)


def body_with_mint(mint: bytes) -> tuple[bytes, int]:
    """A body ``{0: [input], 1: [ada output], 2: fee, 9: mint}`` and the offset of ``mint``."""
    head = _head(5, 4) + uint(0) + _INPUTS + uint(1) + arr(_out(COIN)) + uint(2) + _FEE + uint(9)
    return head + mint, len(head)


def tx_of(body: bytes) -> bytes:
    """``[body, {}, True, null]``: the body's offset in it is 1."""
    return b"\x84" + body + b"\xa0\xf5\xf6"


def _row(rid: str, kind: str, era: str, cbor: bytes, what: str, item: bytes, offset: int) -> dict:
    return {
        "id": rid,
        "kind": kind,
        "era": era,
        "protocol_version": None,
        "cbor": cbor.hex(),
        "items": [{"what": what, "cbor": item.hex(), "offset": offset}],
    }


def cases() -> list[dict]:
    rows: list[dict] = []
    for era in ("conway", "babbage"):
        for name, out in OUTPUT_CASES:
            body, off = body_with_output(out)
            rows.append(
                _row(f"txbody/{era}/output/{name}", "txbody", era, body, "output", out, off)
            )
        for name, mint in MINT_CASES:
            body, off = body_with_mint(mint)
            rows.append(_row(f"txbody/{era}/mint/{name}", "txbody", era, body, "mint", mint, off))
    for name, out in OUTPUT_CASES:
        body, off = body_with_output(out)
        rows.append(
            _row(f"tx/conway/output/{name}", "tx", "conway", tx_of(body), "output", out, off + 1)
        )
    ids = [r["id"] for r in rows]
    assert len(ids) == len(set(ids)), "duplicate row ids"
    return rows


def _ask(oracle: SubprocessLedgerOracle, row: dict) -> dict:
    answer = oracle.decode_detailed(row["kind"], bytes.fromhex(row["cbor"]), era=row["era"])
    return {
        **row,
        "ok": answer.ok,
        "decoder_version": answer.decoder_version,
        "hash": answer.hash.hex() if answer.ok and answer.hash else None,
        "error": None if answer.ok else answer.error,
    }


def _dumps(rows: list[dict]) -> str:
    return "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--check", action="store_true", help="compare the frozen rows with the oracle")
    args = p.parse_args(argv)
    corpus = cases()
    with SubprocessLedgerOracle() as oracle:
        answers = [_ask(oracle, r) for r in corpus]
    if args.check:
        if OUT.read_text() != _dumps(answers):
            print("frozen TxOut vectors differ from the oracle's answers", file=sys.stderr)
            return 1
        print(f"{len(answers)} rows agree with {DEFAULT_IMAGE}")
        return 0
    iid = require_freezable(image_id(DEFAULT_IMAGE))
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    OUT.write_text(_dumps(answers))
    META.write_text(
        json.dumps(
            {
                "image": DEFAULT_IMAGE,
                "image_id": iid,
                "rows": len(answers),
                "target": "cardano-node 11.2.4",
                "generator": "python -m vibe.tools.oracle.tx_out_vectors",
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
    print(f"wrote {len(answers)} rows to {OUT.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
