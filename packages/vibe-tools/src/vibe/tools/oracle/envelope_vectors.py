"""Freeze Haskell's verdicts on mutated HFC envelopes (plan module m7.1.7).

The consensus goldens show only well-formed envelopes. These vectors show
which malformed or non-canonical *envelopes* cardano-node 11.2.4 accepts, by
letting the ledger oracle (infra/ledger-oracle, ``LedgerOracle.Decode``) run
the hard fork combinator's own decoders over them:

* ``disk-block``: ``decodeDiskHfcBlock`` (``[tag, era_block]``,
  ouroboros-consensus-cardano Cardano/Node.hs:181-207);
* ``n2n-block``: ``decodeNodeToNode`` of ``CardanoBlock`` at
  ``CardanoNodeToNodeVersion2`` (``unwrapCBORinCBOR``, SerialiseNodeToNode.hs:118-123);
* ``n2n-header``: ``decodeNodeToNode`` of ``Header CardanoBlock``
  (``dispatchDecoder``/``decodeNS``, SerialiseNodeToNode.hs:80-130).

Every mutation changes only the envelope and keeps a golden's era payload
intact, so Haskell's verdict is the envelope's (``layer = "envelope"``). The
exceptions are labelled ``layer = "era"``: their bytes differ inside the
era's own value (a Byron block that is not a 3-item list, bytes after a
Shelley header inside its tag 24), which vibe's envelope does not read and
the era's registered decoder must judge.

Each row records the bytes, the kind, Haskell's verdict, era index and error
text; the meta records the pinned oracle image ID. Usage (needs the pinned
image ``vibe-node/ledger-oracle:11.2.4``)::

    python -m vibe.tools.oracle.envelope_vectors          # write the vectors
    python -m vibe.tools.oracle.envelope_vectors --check  # compare with the oracle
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
GOLDEN = REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
OUT_DIR = REPO / "packages/vibe-cardano/tests/serialization/golden"
OUT = OUT_DIR / "envelopes.oracle.jsonl"
META = OUT_DIR / "envelopes.oracle.meta.json"


# ---------------------------------------------------------------------------
# Byte-level helpers (no vibe decoder involved: the mutations are spelled out)
# ---------------------------------------------------------------------------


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


def _tag24(b: bytes, tag: bytes = b"\xd8\x18") -> bytes:
    return tag + _bstr(b)


def _split_pair(data: bytes) -> tuple[int, bytes]:
    """``0x82`` + a one-byte uint + rest: ``(uint, rest)``."""
    assert data[0] == 0x82 and data[1] < 0x18, data[:4].hex()
    return data[1], data[2:]


def _untag24(data: bytes) -> bytes:
    """The contents of a ``0xd8 0x18`` + definite-bytes item spanning all of ``data``."""
    assert data[:2] == b"\xd8\x18"
    info = data[2] & 0x1F
    start = 3 if info < 24 else 3 + (1 << (info - 24))
    n = info if info < 24 else int.from_bytes(data[3:start])
    assert start + n == len(data)
    return data[start:]


def _golden(rel: str) -> bytes:
    return (GOLDEN / rel).read_bytes()


# ---------------------------------------------------------------------------
# The corpus
# ---------------------------------------------------------------------------


def _disk_cases(label: str, data: bytes) -> list[tuple[str, str, bytes]]:
    tag, payload = _split_pair(data)
    rows = [
        ("envelope", "control", data),
        ("envelope", "list_3", b"\x83" + _uint(tag) + payload + b"\x00"),
        ("envelope", "list_1", b"\x81" + _uint(tag)),
        ("envelope", "list_indefinite", b"\x9f" + _uint(tag) + payload + b"\xff"),
        ("envelope", "list_len_nonshortest", b"\x98\x02" + _uint(tag) + payload),
        ("envelope", "tag_nonshortest_1", b"\x82" + _uint(tag, 1) + payload),
        ("envelope", "tag_nonshortest_8", b"\x82" + _uint(tag, 8) + payload),
        ("envelope", "tag_9", b"\x82" + _uint(9) + payload),
        ("envelope", "tag_255", b"\x82" + _uint(255) + payload),
        ("envelope", "tag_negative", b"\x82\x20" + payload),
        ("envelope", "tag_bytes", b"\x82\x41" + bytes([tag]) + payload),
        ("envelope", "trailing_byte", data + b"\x00"),
        ("envelope", "truncated", data[:-1]),
        ("envelope", "payload_missing", b"\x82" + _uint(tag)),
    ]
    if label.startswith("Byron"):
        # Byron's block decoder starts with enforceSize 3; the envelope keeps
        # the payload as bytes, the era layer (vibe's Byron default) checks it.
        rows.append(("era", "byron_list_2", b"\x82" + _uint(tag) + b"\x82\x00\x00"))
    return [(f"disk/{label}/{n}", layer, b) for layer, n, b in rows]


def _n2n_block_cases(label: str, data: bytes) -> list[tuple[str, str, bytes]]:
    disk = _untag24(data)
    tag, payload = _split_pair(disk)
    half = len(disk) // 2
    rows = [
        ("control", data),
        ("trailing_inside_tag24", _tag24(disk + b"\x00")),
        ("trailing_after_tag24", data + b"\x00"),
        ("tag_25", _tag24(disk, b"\xd8\x19")),
        ("tag24_nonshortest", _tag24(disk, b"\xd9\x00\x18")),
        ("tag24_nonshortest_8", _tag24(disk, b"\xdb" + (24).to_bytes(8, "big"))),
        ("bytes_len_nonshortest", b"\xd8\x18" + _bstr(disk, 8)),
        (
            "bytes_indefinite",
            b"\xd8\x18\x5f" + _bstr(disk[:half]) + _bstr(disk[half:]) + b"\xff",
        ),
        ("no_tag24", disk),
        ("inner_list_3", _tag24(b"\x83" + _uint(tag) + payload + b"\x00")),
        ("inner_tag_9", _tag24(b"\x82" + _uint(9) + payload)),
        ("inner_truncated", _tag24(disk[:-1])),
        ("text_not_bytes", b"\xd8\x18" + _head(3, len(disk)) + disk),
    ]
    return [(f"n2n-block/{label}/{n}", "envelope", b) for n, b in rows]


def _n2n_header_cases(label: str, data: bytes) -> list[tuple[str, str, bytes]]:
    index, payload = _split_pair(data)
    rows: list[tuple[str, str, bytes]] = [
        ("envelope", "control", data),
        ("envelope", "ns_list_3", b"\x83" + _uint(index) + payload + b"\x00"),
        ("envelope", "ns_list_1", b"\x81" + _uint(index)),
        ("envelope", "ns_indefinite", b"\x9f" + _uint(index) + payload + b"\xff"),
        ("envelope", "index_nonshortest_1", b"\x82" + _uint(index, 1) + payload),
        ("envelope", "index_nonshortest_2", b"\x82" + _uint(index, 2) + payload),
        ("envelope", "index_8", b"\x82" + _uint(8) + payload),
        ("envelope", "index_255", b"\x82" + _uint(255) + payload),
        ("envelope", "index_256", b"\x82" + _uint(256) + payload),
        ("envelope", "trailing_byte", data + b"\x00"),
        ("envelope", "truncated", data[:-1]),
    ]
    if index == 0:
        # [[0|1, size], tag24(header)]  (ByronNodeToNodeVersion2, encodeDisk of
        # the GenDepPair; Byron/Node/Serialisation.hs:216-254).
        assert payload[:2] == b"\x82\x82", payload[:4].hex()
        ctxt_tag = payload[2]
        info = payload[3] & 0x1F  # the size head (a uint)
        size_len = 1 if info < 24 else 1 + (1 << (info - 24))
        size = info if info < 24 else int.from_bytes(payload[4 : 3 + size_len])
        inner = payload[3 + size_len :]
        header = _untag24(inner)

        def byron(
            outer: bytes = b"\x82",
            ctxt: bytes = b"\x82",
            t: bytes = bytes([ctxt_tag]),
            sz: bytes | None = None,
            rest: bytes = inner,
        ) -> bytes:
            return b"\x82\x00" + outer + ctxt + t + (_uint(size) if sz is None else sz) + rest

        rows += [
            ("envelope", "byron_pair_list_3", byron(outer=b"\x83", rest=inner + b"\x00")),
            ("envelope", "byron_pair_indefinite", byron(outer=b"\x9f", rest=inner + b"\xff")),
            ("envelope", "byron_ctxt_list_3", byron(ctxt=b"\x83", sz=_uint(size) + b"\x00")),
            ("envelope", "byron_ctxt_list_1", b"\x82\x00\x82\x81" + bytes([ctxt_tag]) + inner),
            ("envelope", "byron_ctxt_tag_2", byron(t=b"\x02")),
            ("envelope", "byron_ctxt_tag_nonshortest", byron(t=_uint(ctxt_tag, 1))),
            ("envelope", "byron_ctxt_tag_256", byron(t=_uint(256))),
            ("envelope", "byron_size_0", byron(sz=_uint(0))),
            ("envelope", "byron_size_max_word32", byron(sz=_uint(2**32 - 1))),
            ("envelope", "byron_size_word32_overflow", byron(sz=_uint(2**32))),
            ("envelope", "byron_size_nonshortest", byron(sz=_uint(size, 8))),
            ("envelope", "byron_size_negative", byron(sz=b"\x20")),
            ("envelope", "byron_tag_25", byron(rest=_tag24(header, b"\xd8\x19"))),
            ("envelope", "byron_no_tag24", byron(rest=_bstr(header))),
            ("era", "byron_trailing_inside_tag24", byron(rest=_tag24(header + b"\x00"))),
        ]
    else:
        header = _untag24(payload)
        half = len(header) // 2

        def shelley(rest: bytes) -> bytes:
            return b"\x82" + _uint(index) + rest

        rows += [
            ("envelope", "tag_25", shelley(_tag24(header, b"\xd8\x19"))),
            ("envelope", "tag24_nonshortest", shelley(_tag24(header, b"\xd9\x00\x18"))),
            ("envelope", "bytes_len_nonshortest", shelley(b"\xd8\x18" + _bstr(header, 8))),
            (
                "envelope",
                "bytes_indefinite",
                shelley(b"\xd8\x18\x5f" + _bstr(header[:half]) + _bstr(header[half:]) + b"\xff"),
            ),
            ("envelope", "no_tag24", shelley(_bstr(header))),
            ("envelope", "raw_header_no_bytes", shelley(header)),
        ]
        if index != 7:
            # Dijkstra's era layer is UnsupportedEra in the repair target.
            rows.append(("era", "trailing_inside_tag24", shelley(_tag24(header + b"\x00"))))
    return [(f"n2n-header/{label}/{n}", layer, b) for layer, n, b in rows]


_DISK = ("Shelley", "Conway", "Byron_EBB", "Byron_regular")
_N2N_BLOCKS = ("Conway", "Byron_regular")
_N2N_HEADERS = ("Shelley", "Conway", "Dijkstra", "Byron_EBB", "Byron_regular")


def cases() -> list[dict]:
    """The rows to ask Haskell about: ``{id, kind, layer, cbor}``."""
    rows: list[tuple[str, str, str, bytes]] = []
    for label in _DISK:
        rows += [
            ("disk-block", i, layer, b)
            for i, layer, b in _disk_cases(label, _golden(f"disk/Block_{label}"))
        ]
    for label in _N2N_BLOCKS:
        data = _golden(f"CardanoNodeToNodeVersion2/Block_{label}")
        rows += [("n2n-block", i, layer, b) for i, layer, b in _n2n_block_cases(label, data)]
    for label in _N2N_HEADERS:
        data = _golden(f"CardanoNodeToNodeVersion2/Header_{label}")
        rows += [("n2n-header", i, layer, b) for i, layer, b in _n2n_header_cases(label, data)]
    ids = [r[1] for r in rows]
    assert len(ids) == len(set(ids)), "duplicate case id"
    return [{"id": i, "kind": k, "layer": layer, "cbor": b.hex()} for k, i, layer, b in rows]


def _ask(oracle: SubprocessLedgerOracle, row: dict) -> dict:
    answer = oracle.decode_detailed(row["kind"], bytes.fromhex(row["cbor"]))
    return {
        **row,
        "ok": answer.ok,
        "era_index": answer.era_index if answer.ok else None,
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
        frozen = OUT.read_text()
        if frozen != _dumps(answers):
            print("frozen envelope vectors differ from the oracle's answers", file=sys.stderr)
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
                "generator": "python -m vibe.tools.oracle.envelope_vectors",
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
