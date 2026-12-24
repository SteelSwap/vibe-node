"""Freeze Haskell's verdicts on datums and scripts embedded in transactions (plan module m7.1.6).

``Data``, ``BinaryData``, ``Datum``, ``Timelock`` and ``AlonzoScript`` have no
decode kind of their own in the ledger oracle (infra/ledger-oracle,
``LedgerOracle.Decode``), so each crafted value is placed where cardano-node
11.2.4 decodes it in a transaction and the oracle runs the era's own decoder
over the whole container:

* ``witnesses`` (``decodeFullAnnotator`` of ``TxWits era``): native scripts
  under key 1, Plutus V1/V2/V3 scripts under keys 3/6/7, datums under key 4
  (``AlonzoTxWits``, Alonzo/TxWits.hs:628-785);
* ``txbody`` (``decodeFullAnnotator`` of ``TxBody TopTx era``): one output
  whose datum option (key 2, ``Datum``) or reference script (key 3,
  ``decodeCIC "Script"``) is the value (Babbage/TxOut.hs:618-670).

The container around the value is a minimal valid one, so the verdict is the
value's. Every row records its items: the value's bytes, what it is, where it
sits in the container (``offset``, for top-level witness items) and, for
witness lists that refuse duplicates (Plutus scripts from version 9, native
scripts and datums from 12, keyed by ``hashScript``/``hashData``), whether two
items must hash alike. Those duplicate rows are the oracle's own evidence
that the hash is taken over the original bytes: two encodings of one value
are two entries for Haskell, while two copies of one byte string are one.

Usage (needs a pinned ``vibe-node/ledger-oracle`` image; set
``VIBE_LEDGER_ORACLE_IMAGE`` to its tag)::

    python -m vibe.tools.oracle.plutus_script_vectors          # write the vectors
    python -m vibe.tools.oracle.plutus_script_vectors --check  # compare with the oracle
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

REPO = Path(__file__).resolve().parents[6]
OUT_DIR = REPO / "packages/vibe-cardano/tests/ledger/golden"
OUT = OUT_DIR / "plutus_data_scripts.oracle.jsonl"
META = OUT_DIR / "plutus_data_scripts.oracle.meta.json"


# ---------------------------------------------------------------------------
# CBOR spelled out byte by byte (no vibe encoder involved)
# ---------------------------------------------------------------------------


def _head(major: int, value: int, width: int | None = None) -> bytes:
    """A CBOR head; ``width`` forces a non-shortest argument size (1, 2, 4 or 8)."""
    if width is None:
        if value < 24:
            return bytes([major << 5 | value])
        width = 1 if value < 2**8 else 2 if value < 2**16 else 4 if value < 2**32 else 8
    ai = {1: 24, 2: 25, 4: 26, 8: 27}[width]
    return bytes([major << 5 | ai]) + value.to_bytes(width, "big")


def uint(v: int, width: int | None = None) -> bytes:
    return _head(0, v, width)


def nint(v: int) -> bytes:
    """``-1 - n`` for ``v = -1 - n``."""
    assert v < 0
    return _head(1, -1 - v)


def bstr(b: bytes, width: int | None = None) -> bytes:
    return _head(2, len(b), width) + b


def bstr_indef(*chunks: bytes) -> bytes:
    return b"\x5f" + b"".join(bstr(c) for c in chunks) + b"\xff"


def arr(*items: bytes, width: int | None = None) -> bytes:
    return _head(4, len(items), width) + b"".join(items)


def arr_indef(*items: bytes) -> bytes:
    return b"\x9f" + b"".join(items) + b"\xff"


def cmap(*pairs: tuple[bytes, bytes]) -> bytes:
    return _head(5, len(pairs)) + b"".join(k + v for k, v in pairs)


def tag(t: int, body: bytes) -> bytes:
    return _head(6, t) + body


def tag24(inner: bytes) -> bytes:
    return tag(24, bstr(inner))


def bignum(v: int) -> bytes:
    """Tag 2/3 bignum, shortest big-endian payload (``encodeInteger`` outside 64 bits)."""
    if v >= 0:
        return tag(2, bstr(v.to_bytes(max(1, (v.bit_length() + 7) // 8), "big")))
    n = -1 - v
    return tag(3, bstr(n.to_bytes(max(1, (n.bit_length() + 7) // 8), "big")))


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

KH = bytes(range(28))
KH2 = bytes(range(100, 128))
DH = bytes(range(32))
TXID = bytes(range(200, 232))
ADDR = b"\x60" + bytes(range(50, 78))  # enterprise, testnet, key credential

SIG = arr(uint(0), bstr(KH))
SIG2 = arr(uint(0), bstr(KH2))

D_OK = tag(121, arr_indef(uint(1), uint(2)))  # Constr 0 [I 1, I 2], encodeData's spelling
D_OK_NONCANON = tag(121, arr_indef(uint(1, 1), uint(2)))  # the same value, other bytes
FLAT = bytes.fromhex("4d01000033222220051200120011")  # any bytes: not deserialised at decode

DATA_CASES: list[tuple[str, bytes]] = [
    ("constr0", D_OK),
    ("constr0_definite", tag(121, arr(uint(1), uint(2)))),
    ("constr6_tag127", tag(127, arr())),
    ("constr7_tag1280", tag(1280, arr())),
    ("constr127_tag1400", tag(1400, arr())),
    ("tag128_unknown", tag(128, arr())),
    ("tag1279_unknown", tag(1279, arr())),
    ("tag1401_unknown", tag(1401, arr())),
    ("constr102_general", tag(102, arr(uint(2000), arr()))),
    ("constr102_ix_max_word64", tag(102, arr(uint(2**64 - 1), arr()))),
    ("constr102_ix_bignum", tag(102, arr(bignum(2**64), arr()))),
    ("constr102_arity3", tag(102, arr(uint(0), arr(), uint(0)))),
    ("bytes_0", bstr(b"")),
    ("bytes_64", bstr(b"\xab" * 64)),
    ("bytes_65", bstr(b"\xab" * 65)),
    ("bytes_indef_64_64", bstr_indef(b"\xab" * 64, b"\xcd" * 64)),
    ("bytes_indef_65", bstr_indef(b"\xab" * 65)),
    ("bytes_indef_empty", b"\x5f\xff"),
    ("bytes_indef_zero_chunk", bstr_indef(b"")),
    ("int_2^64-1", uint(2**64 - 1)),
    ("int_2^64_bignum", bignum(2**64)),
    ("int_-2^64", nint(-(2**64))),
    ("int_-2^64-1_bignum", bignum(-(2**64) - 1)),
    ("int_bignum_small_nonminimal", tag(2, bstr(b"\x00\x05"))),
    ("int_bignum_64_bytes", tag(2, bstr(b"\x01" * 64))),
    ("int_bignum_65_bytes", tag(2, bstr(b"\x01" * 65))),
    ("int_nonminimal_head", uint(5, 8)),
    ("map_duplicate_keys", cmap((uint(1), uint(1)), (uint(1), uint(2)))),
    ("list_nested_1000", b"\x81" * 1000 + uint(0)),
    ("text_string", b"\x61a"),
    ("float", b"\xf9\x3c\x00"),
    ("null", b"\xf6"),
]

# Native scripts: (id, bytes). The six constructors, their arities and field domains.
TIMELOCK_CASES: list[tuple[str, bytes]] = [
    ("sig", SIG),
    ("sig_hash27", arr(uint(0), bstr(KH[:27]))),
    ("sig_hash29", arr(uint(0), bstr(KH + b"\x00"))),
    ("sig_hash_indef_bytes", arr(uint(0), bstr_indef(KH[:14], KH[14:]))),
    ("sig_arity1", arr(uint(0))),
    ("sig_arity3", arr(uint(0), bstr(KH), uint(0))),
    ("sig_indefinite", arr_indef(uint(0), bstr(KH))),
    ("sig_indefinite_extra", arr_indef(uint(0), bstr(KH), uint(0))),
    ("sig_len_nonshortest", arr(uint(0), bstr(KH), width=1)),
    ("sig_tag_nonshortest", arr(uint(0, 1), bstr(KH))),
    ("sig_tag_negative", arr(nint(-1), bstr(KH))),
    ("all_empty", arr(uint(1), arr())),
    ("all_two", arr(uint(1), arr(SIG, SIG2))),
    ("all_indef_seq", arr(uint(1), arr_indef(SIG, SIG2))),
    ("all_set_tag", arr(uint(1), tag(258, arr(SIG)))),
    ("all_arity1", arr(uint(1))),
    ("all_arity3", arr(uint(1), arr(), uint(0))),
    ("any_one", arr(uint(2), arr(SIG))),
    ("any_inner_bad", arr(uint(2), arr(arr(uint(0), bstr(KH[:27]))))),
    ("any_inner_arity", arr(uint(2), arr(arr(uint(4))))),
    ("mof_1", arr(uint(3), uint(1), arr(SIG))),
    ("mof_negative", arr(uint(3), nint(-2), arr())),
    ("mof_int_max", arr(uint(3), uint(2**63 - 1), arr())),
    ("mof_int_max_plus_1", arr(uint(3), uint(2**63), arr())),
    ("mof_int_min", arr(uint(3), nint(-(2**63)), arr())),
    ("mof_int_min_minus_1", arr(uint(3), nint(-(2**63) - 1), arr())),
    ("mof_bignum", arr(uint(3), bignum(2**64), arr())),
    ("mof_arity2", arr(uint(3), arr())),
    ("mof_arity4", arr(uint(3), uint(1), arr(), uint(0))),
    ("start_0", arr(uint(4), uint(0))),
    ("start_word64_max", arr(uint(4), uint(2**64 - 1))),
    ("start_word64_bignum", arr(uint(4), bignum(2**64))),
    ("start_negative", arr(uint(4), nint(-1))),
    ("start_arity1", arr(uint(4))),
    ("start_arity3", arr(uint(4), uint(1), uint(2))),
    ("expire_1", arr(uint(5), uint(1))),
    ("expire_arity1", arr(uint(5))),
    ("tag6_unknown", arr(uint(6), uint(0))),
    ("tag_word64_max_unknown", arr(uint(2**64 - 1), uint(0))),
    ("not_a_list", uint(0)),
    ("nested_2000", b"\x82\x01\x81" * 2000 + SIG),  # AllOf [AllOf [... [sig]]]
]

# Reference scripts (output key 3): the AlonzoScript inside tag 24.
SCRIPT_CASES: list[tuple[str, bytes]] = [
    ("native", arr(uint(0), SIG)),
    ("native_bad_arity", arr(uint(0), arr(uint(0), bstr(KH), uint(0)))),
    ("v1", arr(uint(1), bstr(FLAT))),
    ("v2", arr(uint(2), bstr(FLAT))),
    ("v3", arr(uint(3), bstr(FLAT))),
    ("v4", arr(uint(4), bstr(FLAT))),
    ("tag5_unknown", arr(uint(5), bstr(FLAT))),
    ("tag6_unknown", arr(uint(6), bstr(FLAT))),
    ("v1_arity3", arr(uint(1), bstr(FLAT), uint(0))),
    ("v1_arity1", arr(uint(1))),
    ("v1_indef_bytes", arr(uint(1), bstr_indef(FLAT[:5], FLAT[5:]))),
    ("v1_indefinite_list", arr_indef(uint(1), bstr(FLAT))),
    ("v1_empty_bytes", arr(uint(1), bstr(b""))),
    ("v1_text", arr(uint(1), b"\x61a")),
]

# Inline-datum and datum-hash options (output key 2).
DATUM_CASES: list[tuple[str, bytes]] = [
    ("hash", arr(uint(0), bstr(DH))),
    ("hash_31", arr(uint(0), bstr(DH[:31]))),
    ("hash_arity3", arr(uint(0), bstr(DH), uint(0))),
    ("hash_indefinite", arr_indef(uint(0), bstr(DH))),
    ("tag2_unknown", arr(uint(2), bstr(DH))),
    ("inline_ok", arr(uint(1), tag24(D_OK))),
    ("inline_bytes_64", arr(uint(1), tag24(bstr(b"\xab" * 64)))),
    ("inline_bytes_65_chunk", arr(uint(1), tag24(bstr(b"\xab" * 65)))),
    ("inline_bytes_indef_64", arr(uint(1), tag24(bstr_indef(b"\xab" * 64, b"\xab")))),
    ("inline_bytes_indef_65_chunk", arr(uint(1), tag24(bstr_indef(b"\xab" * 65)))),
    ("inline_int_2^64", arr(uint(1), tag24(bignum(2**64)))),
    ("inline_int_-2^64-1", arr(uint(1), tag24(bignum(-(2**64) - 1)))),
    ("inline_int_2^64-1", arr(uint(1), tag24(uint(2**64 - 1)))),
    ("inline_int_-2^64", arr(uint(1), tag24(nint(-(2**64))))),
    ("inline_trailing_byte", arr(uint(1), tag24(D_OK + b"\x00"))),
    ("inline_empty", arr(uint(1), tag24(b""))),
    ("inline_not_data", arr(uint(1), tag24(b"\x61a"))),
    ("inline_no_tag24", arr(uint(1), D_OK)),
    ("inline_tag25", arr(uint(1), tag(25, bstr(D_OK)))),
    ("inline_indef_outer_bytes", arr(uint(1), tag(24, bstr_indef(D_OK[:3], D_OK[3:])))),
    ("inline_arity3", arr(uint(1), tag24(D_OK), uint(0))),
]


def _row(rid: str, kind: str, era: str, pv: int | None, cbor: bytes, items: list[dict]) -> dict:
    return {
        "id": rid,
        "kind": kind,
        "era": era,
        "protocol_version": None if pv is None else [pv, 0],
        "cbor": cbor.hex(),
        "items": items,
    }


def _wits(
    key: int, values: list[bytes], *, what: str, language: int | None = None
) -> tuple[bytes, list[dict]]:
    """``{key: [values]}`` and the items with their offsets in it."""
    head = _head(5, 1) + uint(key) + _head(4, len(values))
    items, off, body = [], len(head), b""
    for v in values:
        item = {"what": what, "cbor": v.hex(), "offset": off + len(body)}
        if language is not None:
            item["language"] = language
        items.append(item)
        body += v
    return head + body, items


def _body(out: bytes) -> bytes:
    """A Conway/Babbage body: one input, one output, a fee."""
    return cmap(
        (uint(0), arr(arr(bstr(TXID), uint(0)))),
        (uint(1), arr(out)),
        (uint(2), uint(200_000)),
    )


def cases() -> list[dict]:
    rows: list[dict] = []
    # Plutus Data in the witness set (TxDats: decodeNonEmptyList of Data at 9..11).
    for name, v in DATA_CASES:
        cbor, items = _wits(4, [v], what="data")
        rows.append(_row(f"wits/data/{name}", "witnesses", "conway", None, cbor, items))
    # Native scripts in the witness set (key 1), Conway at 9 and Allegra at 3.
    for name, v in TIMELOCK_CASES:
        cbor, items = _wits(1, [v], what="timelock")
        rows.append(_row(f"wits/timelock/{name}", "witnesses", "conway", None, cbor, items))
    for name in ("sig", "sig_arity3", "mof_int_max_plus_1", "sig_indefinite", "all_set_tag"):
        v = dict(TIMELOCK_CASES)[name]
        cbor, items = _wits(1, [v], what="timelock")
        rows.append(
            _row(f"wits/allegra/timelock/{name}", "witnesses", "allegra", None, cbor, items)
        )
    # Plutus scripts in the witness set (keys 3, 6, 7: PlutusBinary bytes).
    for key, lang in ((3, 0), (6, 1), (7, 2)):
        for name, v in (
            ("bytes", bstr(FLAT)),
            ("empty", bstr(b"")),
            ("indef_bytes", bstr_indef(FLAT[:5], FLAT[5:])),
            ("text", b"\x61a"),
        ):
            cbor, items = _wits(key, [v], what="plutus_script", language=lang)
            rows.append(
                _row(f"wits/plutus_v{lang + 1}/{name}", "witnesses", "conway", None, cbor, items)
            )
    # Duplicates: which pairs Haskell keys alike (hashScript / hashData over original bytes).
    pairs = [
        ("wits/dup/plutus_v1_same_bytes", 3, 0, [bstr(FLAT), bstr(FLAT)], None),
        ("wits/dup/plutus_v1_same_content_other_head", 3, 0, [bstr(FLAT), bstr(FLAT, 2)], None),
        ("wits/dup/plutus_v1_other_content", 3, 0, [bstr(FLAT), bstr(FLAT + b"\x00")], None),
        ("wits/dup/plutus_v3_same_bytes", 7, 2, [bstr(FLAT), bstr(FLAT)], None),
        ("wits/dup/timelock_same_bytes_v12", 1, None, [SIG, SIG], 12),
        ("wits/dup/timelock_two_encodings_v12", 1, None, [SIG, arr(uint(0, 1), bstr(KH))], 12),
        ("wits/dup/timelock_same_bytes_v9", 1, None, [SIG, SIG], None),
        ("wits/dup/data_same_bytes_v12", 4, None, [D_OK, D_OK], 12),
        ("wits/dup/data_two_encodings_v12", 4, None, [D_OK, D_OK_NONCANON], 12),
        ("wits/dup/data_same_bytes_v9", 4, None, [D_OK, D_OK], None),
    ]
    for rid, key, lang, values, pv in pairs:
        what = "plutus_script" if lang is not None else ("timelock" if key == 1 else "data")
        cbor, items = _wits(key, values, what=what, language=lang)
        rows.append(_row(rid, "witnesses", "conway", pv, cbor, items))
    # Datum options and reference scripts inside an output.
    for name, v in DATUM_CASES:
        out = cmap((uint(0), bstr(ADDR)), (uint(1), uint(2_000_000)), (uint(2), v))
        rows.append(
            _row(
                f"body/datum/{name}",
                "txbody",
                "conway",
                None,
                _body(out),
                [{"what": "datum", "cbor": v.hex()}],
            )
        )
    for era in ("babbage", "conway"):
        for name, v in SCRIPT_CASES:
            out = cmap((uint(0), bstr(ADDR)), (uint(1), uint(2_000_000)), (uint(3), tag24(v)))
            rows.append(
                _row(
                    f"body/{era}/script_ref/{name}",
                    "txbody",
                    era,
                    None,
                    _body(out),
                    [{"what": "script_ref", "cbor": v.hex()}],
                )
            )
        out = cmap(
            (uint(0), bstr(ADDR)),
            (uint(1), uint(2_000_000)),
            (uint(3), tag24(arr(uint(1), bstr(FLAT)) + b"\x00")),
        )
        rows.append(
            _row(
                f"body/{era}/script_ref/trailing_inside_tag24",
                "txbody",
                era,
                None,
                _body(out),
                [{"what": "script_ref", "cbor": (arr(uint(1), bstr(FLAT)) + b"\x00").hex()}],
            )
        )
    ids = [r["id"] for r in rows]
    assert len(ids) == len(set(ids)), "duplicate row ids"
    return rows


def _ask(oracle: SubprocessLedgerOracle, row: dict) -> dict:
    pv = row["protocol_version"]
    answer = oracle.decode_detailed(
        row["kind"],
        bytes.fromhex(row["cbor"]),
        era=row["era"],
        protocol_version=None if pv is None else (pv[0], pv[1]),
    )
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
            print("frozen datum/script vectors differ from the oracle's answers", file=sys.stderr)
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
                "generator": "python -m vibe.tools.oracle.plutus_script_vectors",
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
