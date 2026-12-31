"""Freeze Haskell's ``RealPoint`` CBOR for the Cardano block (VNODE-637, m7.3.0a follow-up).

Three ledger-oracle ops (``LedgerOracle.RealPoint``; infra/ledger-oracle/README.md,
"RealPoint endpoints"), first in the pinned e4 image:

* ``encode_real_point``: ``encodeRealPoint encode`` for ``CardanoBlock
  StandardCrypto`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Block/RealPoint.hs:78-86),
  or ``encodeWithOrigin`` of it (Ouroboros/Consensus/Util/CBOR.hs:344-345);
* ``decode_real_point``: ``decodeRealPoint decode`` (RealPoint.hs:88-93) with
  cborg's ``deserialiseFromBytes``: the verdict, the point and the bytes read;
* ``decode_snapshot_envelope``: ``decodeLBackwardsCompatible`` with ``pure ()``
  as the ledger decoder (Ouroboros/Consensus/Storage/LedgerDB/Snapshots.hs:486-511):
  the envelope of a LedgerDB ``state`` file, whose old format starts with the
  tip as ``decodeWithOrigin (decodeRealPoint decodeHash)``.

The hash codec is the Cardano block's ``Serialise (HeaderHash blk)``
(``OneEraHash``, i.e. ``ShortByteString``'s), the one the LedgerDB passes.
The bytes asked about are spelled out here; no vibe encoder makes them.
Usage (needs a pinned oracle image with the three ops; on the devnet host,
``RP_FREEZE=1 infra/ledger-oracle/scripts/oracle_checks_devnet.sh`` through
``infra/devnet/devnet-run``)::

    python -m vibe.tools.oracle.real_point_vectors          # write the vectors
    python -m vibe.tools.oracle.real_point_vectors --check  # compare with the oracle
"""

from __future__ import annotations

import argparse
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
OUT_DIR = REPO / "packages/vibe-cardano/tests/consensus/golden"
OUT = OUT_DIR / "real_point.oracle.jsonl"
META = OUT_DIR / "real_point.oracle.meta.json"
OPS = ("encode_real_point", "decode_real_point", "decode_snapshot_envelope")

H0 = bytes(32)
H1 = bytes(range(32))
HFF = b"\xff" * 32


def _head(major: int, value: int, width: int | None = None) -> bytes:
    """A CBOR head; ``width`` forces a non-shortest argument size (1, 2, 4 or 8 bytes)."""
    if width is None:
        if value < 24:
            return bytes([major << 5 | value])
        width = 1 if value < 2**8 else 2 if value < 2**16 else 4 if value < 2**32 else 8
    ai = {1: 24, 2: 25, 4: 26, 8: 27}[width]
    return bytes([major << 5 | ai]) + value.to_bytes(width, "big")


def _uint(v: int, width: int | None = None) -> bytes:
    return _head(0, v, width)


def _bstr(b: bytes, width: int | None = None) -> bytes:
    return _head(2, len(b), width) + b


def _rp(slot: int, h: bytes) -> bytes:
    """``[slot, hash]`` in the shortest form."""
    return b"\x82" + _uint(slot) + _bstr(h)


_SLOTS = (0, 23, 24, 255, 256, 65535, 65536, 2**32 - 1, 2**32, 2**64 - 1)
_HASHES = {"h0": H0, "h1": H1, "hff": HFF, "short3": b"\xaa\xbb\xcc", "empty": b""}


def _encode_cases() -> list[dict]:
    rows = []
    for slot in _SLOTS:
        for hname, h in _HASHES.items():
            point = {"slot": slot, "hash": h.hex()}
            for wo in (False, True):
                name = f"encode/{'wo/' if wo else ''}{slot}/{hname}"
                rows.append(
                    {"id": name, "op": "encode_real_point", "point": point, "with_origin": wo}
                )
    rows.append(
        {"id": "encode/wo/origin", "op": "encode_real_point", "point": None, "with_origin": True}
    )
    return rows


def _decode_bytes() -> list[tuple[str, bytes]]:
    good = [(f"{s}/{n}", _rp(s, h)) for s in _SLOTS for n, h in _HASHES.items()]
    odd = [
        ("listlen_1byte", b"\x98\x02" + _uint(1) + _bstr(H0)),
        ("listlen_8byte", b"\x9b" + (2).to_bytes(8, "big") + _uint(1) + _bstr(H0)),
        ("slot_1byte", b"\x82" + _uint(5, 1) + _bstr(H0)),
        ("slot_8byte", b"\x82" + _uint(5, 8) + _bstr(H0)),
        ("hash_len_2byte", b"\x82" + _uint(1) + _bstr(H0, 2)),
        ("hash_len_8byte", b"\x82" + _uint(1) + _bstr(H0, 8)),
        ("hash_indefinite", b"\x82\x01\x5f" + _bstr(H0[:16]) + _bstr(H0[16:]) + b"\xff"),
        ("hash_text", b"\x82\x01" + _head(3, 32) + H0),
        ("list_0", b"\x80"),
        ("list_1", b"\x81\x01"),
        ("list_3", b"\x83\x01" + _bstr(H0) + b"\x00"),
        ("list_indefinite", b"\x9f\x01" + _bstr(H0) + b"\xff"),
        ("listlen_over_int", b"\x9b" + b"\xff" * 8),
        ("map", b"\xa2\x01\x02"),
        ("slot_negative", b"\x82\x20" + _bstr(H0)),
        ("slot_bignum", b"\x82\xc2\x41\x01" + _bstr(H0)),
        ("slot_float", b"\x82\xf9\x7c\x00" + _bstr(H0)),
        ("slot_tagged", b"\x82\xd8\x18\x01" + _bstr(H0)),
        ("empty", b""),
        ("truncated_slot", b"\x82\x1a\x00\x00"),
        ("truncated_hash", b"\x82\x01\x58\x20" + H0[:31]),
        ("missing_hash", b"\x82\x01"),
        ("trailing_byte", _rp(1, H0) + b"\x00"),
        ("two_points", _rp(1, H0) + _rp(2, H1)),
    ]
    return good + odd


def _envelope_bytes() -> list[tuple[str, bytes]]:
    rp = _rp(1000, H1)
    return [
        ("v1", b"\x82\x01"),
        ("v1_with_ledger", b"\x82\x01\x00"),
        ("v2_unknown", b"\x82\x02"),
        ("v1_nonshortest", b"\x82\x18\x01"),
        ("old_origin", b"\x83\x80\x00"),
        ("old_point", b"\x83\x81" + rp + _uint(42)),
        ("old_point_slot_max", b"\x83\x81" + _rp(2**64 - 1, H0) + _uint(2**64 - 1)),
        ("old_point_short_hash", b"\x83\x81" + _rp(7, b"\x01\x02") + _uint(0)),
        ("old_maybe_len2", b"\x83\x82" + rp + rp + _uint(0)),
        ("old_maybe_indefinite", b"\x83\x9f" + rp + b"\xff" + _uint(0)),
        ("old_maybe_nonshortest", b"\x83\x98\x01" + rp + _uint(0)),
        ("old_point_list_3", b"\x83\x81\x83\x01" + _bstr(H0) + b"\x00" + _uint(0)),
        ("old_point_hash_indefinite", b"\x83\x81\x82\x01\x5f" + _bstr(H0) + b"\xff" + _uint(0)),
        ("old_chain_length_8byte", b"\x83\x80" + _uint(42, 8)),
        ("old_chain_length_negative", b"\x83\x80\x20"),
        ("old_chain_length_missing", b"\x83\x80"),
        ("old_list_indefinite", b"\x9f\x80\x00\xff"),
        ("start_list_1", b"\x81\x00"),
        ("start_list_4", b"\x84\x80\x00\x00\x00"),
        ("start_list_nonshortest_3", b"\x98\x03\x80\x00"),
        ("start_map", b"\xa0"),
        ("start_uint", b"\x00"),
        ("empty", b""),
    ]


def cases() -> list[dict]:
    """The rows to ask Haskell about: ``{id, op, ...request}``."""
    rows = _encode_cases()
    rows += [
        {"id": f"decode/{n}", "op": "decode_real_point", "cbor": b.hex()}
        for n, b in _decode_bytes()
    ]
    rows += [
        {"id": f"envelope/{n}", "op": "decode_snapshot_envelope", "cbor": b.hex()}
        for n, b in _envelope_bytes()
    ]
    ids = [r["id"] for r in rows]
    assert len(ids) == len(set(ids)), "duplicate case id"
    return rows


def _ask(oracle: SubprocessLedgerOracle, row: dict) -> dict:
    request = {k: v for k, v in row.items() if k != "id"}
    answer = oracle.request(request)
    if answer.get("ok") is not True:
        raise LedgerOracleError(f"{row['id']}: {answer.get('error_text')}")
    return {**row, "answer": {k: v for k, v in answer.items() if k not in ("id", "ok")}}


def _dumps(rows: list[dict]) -> str:
    return "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--check", action="store_true", help="compare the frozen rows with the oracle")
    args = p.parse_args(argv)
    corpus = cases()
    with SubprocessLedgerOracle() as oracle:
        ops = oracle.version().get("ops", [])
        missing = [op for op in OPS if op not in ops]  # type: ignore[operator]
        if missing:
            raise LedgerOracleError(f"{DEFAULT_IMAGE} has no {'/'.join(missing)} op")
        answers = [_ask(oracle, r) for r in corpus]
    if args.check:
        if OUT.read_text() != _dumps(answers):
            print("frozen RealPoint vectors differ from the oracle's answers", file=sys.stderr)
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
                "ops": list(OPS),
                "rows": len(answers),
                "generator": "python -m vibe.tools.oracle.real_point_vectors",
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
