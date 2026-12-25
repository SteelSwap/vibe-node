"""Freeze Haskell's verdicts on mutated block bodies (plan module m7.1.12a).

The goldens show only well-formed bodies. These vectors show which malformed
or unusual *bodies* cardano-node 11.2.4 accepts: the ledger oracle
(infra/ledger-oracle, ``LedgerOracle.Decode``, kind ``block``) runs the era's
own ``DecCBOR (Annotator (Block h era))`` at ``eraProtVerLow`` over each
(``decodeRecordNamed "Block"``, then the ``ShelleyBlockBody`` or
``AlonzoBlockBody`` decoder: eras/shelley/impl/src/Cardano/Ledger/Shelley/BlockBody/Internal.hs:254-291,
eras/alonzo/impl/src/Cardano/Ledger/Alonzo/BlockBody/Internal.hs:212-255).

Every mutation changes only the block's list head or its segments' structure
(list heads, the aux-data map's keys, the IsValid indices, the number of
witness sets) and reuses the golden's own transaction parts byte for byte, so
Haskell's verdict is the body decoder's, not a transaction decoder's.

Base blocks: the ledger block inside each ``disk/Block_{Shelley..Conway}``
consensus golden, the Alonzo test-suite ``block.cbor``, the mainnet Alonzo
block of ``hex-block-node-issue-4228.cbor`` (18 transactions) and one Conway
block with two or more transactions from the Haskell-written preview
ImmutableDB fixture.

Each row records the era, the SHA-256 of the bytes (:func:`cases` rebuilds
them), Haskell's verdict and error text, or the exception Haskell throws when
the block's transactions are built; the meta records the pinned oracle image
ID. Usage (needs a pinned image)::

    python -m vibe.tools.oracle.block_body_vectors          # write the vectors
    python -m vibe.tools.oracle.block_body_vectors --check  # compare with the oracle
"""

from __future__ import annotations

import argparse
import binascii
import hashlib
import json
import sys
from pathlib import Path

from vibe.tools.oracle.ledger import (
    DEFAULT_IMAGE,
    LedgerOracleError,
    SubprocessLedgerOracle,
    image_id,
    require_freezable,
)

REPO = Path(__file__).resolve().parents[6]
CONSENSUS_DISK = (
    REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"
)
ALONZO_GOLDEN = REPO / "vendor/cardano-ledger/eras/alonzo/test-suite/golden"
IMMUTABLE = REPO / "packages/vibe-cardano/tests/fixtures/haskell-db/preview/immutable"
OUT_DIR = REPO / "packages/vibe-cardano/tests/ledger/eras/golden"
OUT = OUT_DIR / "block_body.oracle.jsonl"
META = OUT_DIR / "block_body.oracle.meta.json"

ERAS = ("Shelley", "Allegra", "Mary", "Alonzo", "Babbage", "Conway")
_SHELLEY_BODY = frozenset({"Shelley", "Allegra", "Mary"})


# ---------------------------------------------------------------------------
# Byte-level helpers (the mutations are spelled out; no vibe decoder involved)
# ---------------------------------------------------------------------------


def _head(major: int, value: int) -> bytes:
    if value < 24:
        return bytes([major << 5 | value])
    width = 1 if value < 2**8 else 2 if value < 2**16 else 4 if value < 2**32 else 8
    ai = {1: 24, 2: 25, 4: 26, 8: 27}[width]
    return bytes([major << 5 | ai]) + value.to_bytes(width, "big")


def _int(v: int) -> bytes:
    return _head(0, v) if v >= 0 else _head(1, -1 - v)


def _list(items: list[bytes]) -> bytes:
    return _head(4, len(items)) + b"".join(items)


def _list_indef(items: list[bytes]) -> bytes:
    return b"\x9f" + b"".join(items) + b"\xff"


def _map(pairs: list[tuple[bytes, bytes]]) -> bytes:
    return _head(5, len(pairs)) + b"".join(k + v for k, v in pairs)


def _item_end(buf: bytes, pos: int) -> int:
    """The end of the well-formed CBOR item starting at ``pos`` (RFC 8949 framing)."""
    ib = buf[pos]
    major, ai = ib >> 5, ib & 0x1F
    pos += 1
    if ai < 24:
        arg = ai
    elif ai <= 27:
        n = 1 << (ai - 24)
        arg = int.from_bytes(buf[pos : pos + n], "big")
        pos += n
    elif ai == 31:
        if major in (2, 3):
            while buf[pos] != 0xFF:
                pos = _item_end(buf, pos)
            return pos + 1
        if major in (4, 5):
            while buf[pos] != 0xFF:
                pos = _item_end(buf, pos)
                if major == 5:
                    pos = _item_end(buf, pos)
            return pos + 1
        raise ValueError(f"unexpected indefinite head {ib:#x}")
    else:
        raise ValueError(f"reserved head {ib:#x}")
    if major in (0, 1, 7):
        return pos
    if major in (2, 3):
        return pos + arg
    if major == 4:
        for _ in range(arg):
            pos = _item_end(buf, pos)
        return pos
    if major == 5:
        for _ in range(2 * arg):
            pos = _item_end(buf, pos)
        return pos
    return _item_end(buf, pos)  # major 6: one tagged item


def _items(buf: bytes, pos: int, count: int | None) -> tuple[list[bytes], int]:
    """``count`` items from ``pos`` (or items to a break if ``None``); returns them and the end."""
    out = []
    while (count is None and buf[pos] != 0xFF) or (count is not None and len(out) < count):
        end = _item_end(buf, pos)
        out.append(buf[pos:end])
        pos = end
    return out, (pos + 1 if count is None else pos)


def _container(seg: bytes) -> tuple[int, list[bytes]]:
    """A list or map segment: (major type, its items; a map's as alternating key, value)."""
    ib = seg[0]
    major, ai = ib >> 5, ib & 0x1F
    if ai == 31:
        items, _ = _items(seg, 1, None)
        return major, items
    start = 1 if ai < 24 else 1 + (1 << (ai - 24))
    n = ai if ai < 24 else int.from_bytes(seg[1:start], "big")
    items, _ = _items(seg, start, n * (2 if major == 5 else 1))
    return major, items


def _split_block(blk: bytes) -> tuple[bytes, list[bytes]]:
    """A definite ledger block: (header, segments)."""
    n = blk[0] - 0x80
    assert 4 <= n <= 5, blk[:2].hex()
    items, end = _items(blk, 1, n)
    assert end == len(blk)
    return items[0], items[1:]


def _join(header: bytes, segments: list[bytes], head: bytes | None = None) -> bytes:
    return (
        (head if head is not None else _head(4, 1 + len(segments))) + header + b"".join(segments)
    )


# ---------------------------------------------------------------------------
# The bases
# ---------------------------------------------------------------------------


def _disk_payload(path: Path) -> bytes:
    data = path.read_bytes()
    assert data[0] == 0x82 and data[1] < 0x18, data[:2].hex()
    return data[2:]


def _immutable_conway() -> bytes:
    """The first block of chunk 30380 with at least two transactions."""
    chunk = (IMMUTABLE / "30380.chunk").read_bytes()
    sec = (IMMUTABLE / "30380.secondary").read_bytes()
    offs = [int.from_bytes(sec[i : i + 8], "big") for i in range(0, len(sec), 56)] + [len(chunk)]
    for a, b in zip(offs, offs[1:], strict=False):
        payload = chunk[a:b][2:]
        _, segs = _split_block(payload)
        if len(_container(segs[0])[1]) >= 2:
            return payload
    raise AssertionError("no multi-transaction block in chunk 30380")


def bases() -> list[tuple[str, str, bytes]]:
    """``(label, era, ledger block bytes)``."""
    out = [(f"disk/{e}", e, _disk_payload(CONSENSUS_DISK / f"Block_{e}")) for e in ERAS]
    out.append(("alonzo/block.cbor", "Alonzo", (ALONZO_GOLDEN / "block.cbor").read_bytes()))
    hex_4228 = (ALONZO_GOLDEN / "hex-block-node-issue-4228.cbor").read_bytes().strip()
    out.append(("alonzo/node-issue-4228", "Alonzo", binascii.unhexlify(hex_4228)))
    out.append(("immutable/30380", "Conway", _immutable_conway()))
    return out


# ---------------------------------------------------------------------------
# The mutations
# ---------------------------------------------------------------------------


def _mutations(era: str, blk: bytes) -> list[tuple[str, bytes]]:
    header, segs = _split_block(blk)
    _, bodies = _container(segs[0])
    _, wits = _container(segs[1])
    _, aux_kv = _container(segs[2])
    n = len(bodies)
    aux_value = aux_kv[1] if aux_kv else b"\xa0"
    rows: list[tuple[str, bytes]] = [
        ("control", blk),
        ("trailing_byte", blk + b"\x00"),
        ("block_indefinite", b"\x9f" + header + b"".join(segs) + b"\xff"),
        ("block_len_plus_one", _join(header, segs, _head(4, 2 + len(segs)))),
        ("block_len_minus_one", _join(header, segs, _head(4, len(segs)))),
        ("bodies_indefinite", _join(header, [_list_indef(bodies), *segs[1:]])),
        ("wits_indefinite", _join(header, [segs[0], _list_indef(wits), *segs[2:]])),
        ("bodies_not_a_list", _join(header, [b"\x00", *segs[1:]])),
        ("wits_one_fewer", _join(header, [segs[0], _list(wits[:-1]), *segs[2:]])),
        ("wits_one_more", _join(header, [segs[0], _list([*wits, wits[-1]]), *segs[2:]])),
        (
            "aux_index_at_count",
            _join(header, [*segs[:2], _map([(_int(n), aux_value)]), *segs[3:]]),
        ),
        (
            "aux_index_negative",
            _join(header, [*segs[:2], _map([(_int(-1), aux_value)]), *segs[3:]]),
        ),
        (
            "aux_index_duplicate",
            _join(
                header, [*segs[:2], _map([(_int(0), aux_value), (_int(0), aux_value)]), *segs[3:]]
            ),
        ),
        (
            "aux_indefinite",
            _join(
                header,
                [*segs[:2], b"\xbf" + b"".join(aux_kv) + b"\xff", *segs[3:]],
            ),
        ),
        ("aux_index_bytes", _join(header, [*segs[:2], _map([(b"\x40", aux_value)]), *segs[3:]])),
    ]
    if era in _SHELLEY_BODY:
        rows.append(("extra_segment", _join(header, [*segs, _list([])])))
        return rows
    is_valid = segs[3]
    rows += [
        ("is_valid_index_at_count", _join(header, [*segs[:3], _list([_int(n)])])),
        ("is_valid_index_negative", _join(header, [*segs[:3], _list([_int(-1)])])),
        ("is_valid_last_index", _join(header, [*segs[:3], _list([_int(n - 1)])])),
        ("is_valid_duplicate", _join(header, [*segs[:3], _list([_int(0), _int(0)])])),
        ("is_valid_indefinite_empty", _join(header, [*segs[:3], b"\x9f\xff"])),
        ("is_valid_not_a_list", _join(header, [*segs[:3], b"\xa0"])),
        ("is_valid_uint64_max", _join(header, [*segs[:3], _list([b"\x1b" + b"\xff" * 8])])),
        ("is_valid_missing", _join(header, segs[:3], _head(4, 5))),
        ("is_valid_missing_short_list", _join(header, segs[:3])),
        (
            "count_mismatch_and_bad_is_valid",
            _join(header, [segs[0], _list(wits[:-1]), segs[2], _list([_int(n)])]),
        ),
    ]
    if n >= 2:
        rows += [
            ("is_valid_unsorted", _join(header, [*segs[:3], _list([_int(1), _int(0)])])),
            ("is_valid_two_sorted", _join(header, [*segs[:3], _list([_int(0), _int(n - 1)])])),
        ]
    assert is_valid  # the base's own IsValid segment is the control's
    return rows


def cases() -> list[dict]:
    """The rows to ask Haskell about: ``{id, era, cbor}``.

    The bytes are rebuilt from the vendored goldens and the fixture every
    time; the frozen rows keep only their SHA-256 (``cbor_sha256``), so a
    multi-megabyte table is not committed and a changed base is caught.
    """
    rows = []
    for label, era, blk in bases():
        for name, data in _mutations(era, blk):
            rows.append({"id": f"{label}/{name}", "era": era, "cbor": data.hex()})
    ids = [r["id"] for r in rows]
    assert len(ids) == len(set(ids)), "duplicate case id"
    return rows


def _frozen(row: dict) -> dict:
    """A row as frozen: the bytes replaced by their SHA-256."""
    out = {k: v for k, v in row.items() if k != "cbor"}
    out["cbor_sha256"] = hashlib.sha256(bytes.fromhex(row["cbor"])).hexdigest()
    return out


#: How the oracle reports a Haskell exception thrown while it forces the decoded
#: block (``LedgerOracle.Rpc``): not a decoder failure, a crash.
_EXCEPTION_PREFIX = "oracle rejected the request: exception: "


def _ask(oracle: SubprocessLedgerOracle, row: dict) -> dict:
    """Haskell's verdict: ``ok`` with ``error``, or ``ok = None`` and ``exception``.

    The ``exception`` rows are bodies whose decode succeeds but whose
    transactions cannot be built: ``alignedValidFlags`` asks ``Seq.replicate``
    for a negative count (``error "replicate takes a nonnegative integer
    argument"``), which the oracle meets when it forces the block.
    """
    try:
        answer = oracle.decode_detailed(
            "block", bytes.fromhex(row["cbor"]), era=row["era"].lower()
        )
    except LedgerOracleError as e:
        text = str(e)
        if not text.startswith(_EXCEPTION_PREFIX):
            raise
        return {
            **row,
            "ok": None,
            "decoder_version": None,
            "error": None,
            "exception": text.removeprefix(_EXCEPTION_PREFIX).split("\n", 1)[0],
        }
    return {
        **row,
        "ok": answer.ok,
        "decoder_version": answer.decoder_version,
        "error": None if answer.ok else answer.error,
    }


def _dumps(rows: list[dict]) -> str:
    return "".join(json.dumps(_frozen(r), sort_keys=True) + "\n" for r in rows)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--check", action="store_true", help="compare the frozen rows with the oracle")
    args = p.parse_args(argv)
    corpus = cases()
    with SubprocessLedgerOracle() as oracle:
        answers = [_ask(oracle, r) for r in corpus]
    if args.check:
        if OUT.read_text() != _dumps(answers):
            print("frozen block-body vectors differ from the oracle's answers", file=sys.stderr)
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
                "generator": "python -m vibe.tools.oracle.block_body_vectors",
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
    print(f"wrote {len(answers)} rows to {OUT.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except LedgerOracleError as e:
        print(e, file=sys.stderr)
        sys.exit(2)
