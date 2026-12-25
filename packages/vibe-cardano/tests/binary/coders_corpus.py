"""The encoder and Coders corpus of module m7.1.3, as the ledger oracle reads it.

Two tables:

* ``ENCODE_CASES``: one cardano-ledger-binary encoder, a JSON value and the
  protocol versions to write it at. The oracle's ``encode_primitive`` endpoint
  answers with ``serialize' version`` of the encoding (cborg 0.2.10.0's bytes);
  vibe's ``vibe.cardano.binary.encoder`` must write the same bytes.
* ``DECODE_CASES``: one Coders decoder, input bytes and versions. The oracle's
  ``decode_primitive`` endpoint runs ``decodeFullDecoder`` with it; vibe's
  ``vibe.cardano.binary.coders`` must give the same verdict, failing at the
  same offset.
* ``MEMO_CASES``: Conway transactions and bodies written non-canonically
  (widened heads, indefinite maps, an untagged set). The oracle's ``decode``
  endpoint answers with ``hash_from_original_bytes``, the ``TxId`` Haskell
  computes over the bytes as received (``MemoBytes``); vibe's
  ``decode_memoized`` must memoize exactly those bytes and hash them the same.

The encoder and decoder names are the oracle's (infra/ledger-oracle
``LedgerOracle.Coders``). The ``coders_*`` types are those of the ledger-binary
test suite (vendor/cardano-ledger/libs/cardano-ledger-binary/test/Test/Cardano/Ledger/Binary/Vintage/Coders.hs:
``Two``, ``Test``, ``Three``, ``Big``, ``Bigger``, ``M``) plus ``G`` (guarded and
optional sparse fields), ``Wrap`` (``Summands`` and ``D`` as fields), ``P3``
(``FromGroup``), ``tagged`` (``TagD``/``Tag``), ``non_negative`` (``ApplyErr``)
and ``succ`` (``Map``). The expected answers are not written here: they are
the oracle's, frozen in ``golden/coders.oracle.jsonl`` by
``python -m vibe.tools.oracle.coders_table``; ``test_encoder_oracle.py`` and
``test_coders_oracle.py`` check vibe against that table offline.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

V9 = (9,)
ALL = (1, 2, 8, 9, 12)
SET_VERSIONS = (1, 2, 8, 9)


@dataclass(frozen=True)
class EncodeCase:
    id: str
    encoder: str
    value: object
    versions: tuple[int, ...] = V9


@dataclass(frozen=True)
class DecodeCase:
    id: str
    decoder: str
    cbor: str
    versions: tuple[int, ...] = V9
    why: str = ""

    @property
    def data(self) -> bytes:
        return bytes.fromhex(self.cbor)


# ---------------------------------------------------------------------------
# Encoders
# ---------------------------------------------------------------------------

_INT_BOUNDARIES = [
    0,
    1,
    23,
    24,
    255,
    256,
    65535,
    65536,
    2**32 - 1,
    2**32,
    2**63 - 1,
    2**63,
    2**64 - 1,
    2**64,
    2**100,
    -1,
    -24,
    -25,
    -256,
    -257,
    -65536,
    -65537,
    -(2**32),
    -(2**32) - 1,
    -(2**63),
    -(2**64),
    -(2**64) - 1,
    -(2**100),
]


def _bounded(name: str, lo: int, hi: int) -> list[EncodeCase]:
    vals = sorted({v for v in _INT_BOUNDARIES if lo <= v <= hi} | {lo, hi})
    return [EncodeCase(f"{name}-{v}", name, v) for v in vals]


def _encode_cases() -> list[EncodeCase]:
    cs: list[EncodeCase] = []
    cs += [EncodeCase(f"integer-{v}", "integer", v) for v in _INT_BOUNDARIES]
    cs += [EncodeCase(f"natural-{v}", "natural", v) for v in (0, 24, 2**64 - 1, 2**64, 2**70)]
    cs += _bounded("word", 0, 2**64 - 1)
    cs += _bounded("word8", 0, 2**8 - 1)
    cs += _bounded("word16", 0, 2**16 - 1)
    cs += _bounded("word32", 0, 2**32 - 1)
    cs += _bounded("word64", 0, 2**64 - 1)
    cs += _bounded("int", -(2**63), 2**63 - 1)
    cs += _bounded("int8", -(2**7), 2**7 - 1)
    cs += _bounded("int16", -(2**15), 2**15 - 1)
    cs += _bounded("int32", -(2**31), 2**31 - 1)
    cs += _bounded("int64", -(2**63), 2**63 - 1)
    for n in (0, 1, 23, 24, 255, 256):
        cs.append(EncodeCase(f"bytes-{n}", "bytes", ("ab" * n)))
    for s in ("", "a", "h\u00e9llo", "x" * 23, "x" * 24, "\u2603" * 100):
        cs.append(EncodeCase(f"string-{len(s.encode())}", "string", s))
    cs += [EncodeCase("bool-true", "bool", True), EncodeCase("bool-false", "bool", False)]
    cs += [EncodeCase("null", "null", None), EncodeCase("undef", "undef", None)]
    cs += [EncodeCase(f"simple-{w}", "simple", w) for w in (0, 19, 23, 24, 32, 255)]
    floats: list[object] = [
        0.0,
        "-0",  # JSON numbers lose the sign of zero; the oracle reads "-0" as -0.0
        1.0,
        -2.5,
        1.1,
        65504.0,
        65520.0,
        1e-8,
        5.960464477539063e-08,
        3.4028234663852886e38,
        1e308,
        "nan",
        "inf",
        "-inf",
    ]
    for kind in ("half", "float", "double"):
        cs += [EncodeCase(f"{kind}-{i}", kind, f) for i, f in enumerate(floats)]
    # encodeFloat16 takes a Float: the oracle rounds double -> Float -> half
    # (GHC.Float.double2Float, then cborg's floatToWord16). Each double below
    # sits just off a half-way point between two halves, so rounding it to
    # half directly gives the other neighbour.
    half_double_rounding = [
        1.0 + 2.0**-11 + 2.0**-40,  # float: the tie 1 + 2^-11, even -> 1.0
        1.0 + 3 * 2.0**-11 - 2.0**-40,  # float: the tie, even -> 1 + 2^-9
        -(1.0 + 2.0**-11 + 2.0**-40),
        2.0**-25 + 2.0**-60,  # subnormal: float is the tie 2^-25, even -> 0
        65520.0 - 2.0**-30,  # float: 65520, which overflows half to Infinity
    ]
    cs += [EncodeCase(f"half-dr-{i}", "half", f) for i, f in enumerate(half_double_rounding)]
    cs += [
        EncodeCase(f"tag-{t}", "tag", [t, 1])
        for t in (0, 23, 24, 255, 256, 65536, 2**32, 2**64 - 1)
    ]
    for n in (0, 23, 24, 2**32):
        cs.append(EncodeCase(f"list_len-{n}", "list_len", n))
        cs.append(EncodeCase(f"map_len-{n}", "map_len", n))
    cs.append(EncodeCase("pre_encoded", "pre_encoded", "8201a10203"))
    for i, t in enumerate(
        [
            "00",
            "1817",  # 23 in a one-byte argument: Term keeps the value, the bytes are canonical
            "190001",
            "3bffffffffffffffff",
            "c249010000000000000000",
            "c24100",  # a small bignum: TInteger 0
            "c34100",
            "5f4101ff",
            "5f41014102ff",
            "7f6161ff",
            "9f01ff",
            "bf0102ff",
            "a201020304",
            "d81e820103",
            "f90000",
            "fa3f800000",
            "fb3ff0000000000000",
            "f97e00",
            "f4",
            "f6",
            "f7",
            "f0",
            "f820",
            "83010203",
            "9f9f01ff8202039fffff",
            # VNODE-624: indefinite strings keep their chunks, empty ones dropped
            # (LBS.fromChunks / LT.fromChunks in decodeTerm, Term.hs:203-217).
            "5f410140ff",
            "5f40ff",
            "5fff",
            "7f616160626262ff",
            "7f60ff",
            "825f41014102ff7f61616162ff",
        ]
    ):
        cs.append(EncodeCase(f"term-{i}-{t[:12]}", "term", t, (2, 9)))
    lists = {"empty": [], "three": [1, 2, 3], "23": list(range(23)), "24": list(range(24))}
    for name, xs in lists.items():
        cs.append(EncodeCase(f"list-{name}", "list", xs, ALL))
        cs.append(EncodeCase(f"seq-{name}", "seq", xs, ALL))
        cs.append(EncodeCase(f"set-{name}", "set", list(reversed(xs)), SET_VERSIONS))
        cs.append(EncodeCase(f"foldable_encoder-{name}", "foldable_encoder", xs))
        cs.append(EncodeCase(f"def_len_list-{name}", "def_len_list", xs))
        cs.append(EncodeCase(f"indef_len_list-{name}", "indef_len_list", xs))
    cs.append(EncodeCase("set-negative-bignum", "set", [2**70, -1, 0, -(2**70)], SET_VERSIONS))
    cs.append(EncodeCase("nested_list", "nested_list", [[1], [], [2, 3]], ALL))
    maps = {
        "empty": [],
        "two": [[2, 1], [1, 2]],
        "negative": [[-1, 0], [5, 0], [-(2**70), 1]],
        "23": [[k, k] for k in range(23)],
        "24": [[k, k] for k in range(24)],
    }
    for name, kvs in maps.items():
        cs.append(EncodeCase(f"map-{name}", "map", kvs, ALL))
    cs.append(EncodeCase("map_of_sets", "map_of_sets", [[1, [3, 2]], [0, []]], SET_VERSIONS))
    cs.append(EncodeCase("foldable_map_encoder-some", "foldable_map_encoder", [5, None, 7], ALL))
    cs.append(EncodeCase("foldable_map_encoder-none", "foldable_map_encoder", [None, None]))
    cs.append(
        EncodeCase("foldable_map_encoder-24", "foldable_map_encoder", list(range(24)), (1, 2, 9))
    )
    for kind in ("maybe", "strict_maybe", "null_maybe", "null_strict_maybe"):
        cs.append(EncodeCase(f"{kind}-nothing", kind, None))
        cs.append(EncodeCase(f"{kind}-just", kind, 5))
        cs.append(EncodeCase(f"{kind}-just-big", kind, 2**64))
    cs.append(EncodeCase("tuple", "tuple", [1, -1]))
    for n, d in ((1, 3), (-1, 2), (0, 1), (2**70, 3), (6, 4)):
        for kind in ("rational", "ratio_no_tag", "ratio_with_tag"):
            cs.append(EncodeCase(f"{kind}-{n}-{d}", kind, [n, d], (2, 8, 9)))
    cs += [EncodeCase(f"version-{v}", "version", v) for v in (0, 1, 9, 12, 13)]
    cs += [EncodeCase(f"ipv4-{a}", "ipv4", a) for a in ("0.0.0.0", "1.2.3.4", "255.255.255.255")]
    cs += [
        EncodeCase(f"ipv6-{a}", "ipv6", a)
        for a in (
            "::",
            "::1",
            "2001:db8::1",
            "fe80::1:2:3:4",
            "ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff",
        )
    ]
    cs += [EncodeCase(f"nested_cbor-{v}", "nested_cbor", v) for v in (5, -1, 2**64)]
    # Coders (Encoding/Coders.hs) on the ledger-binary test types.
    cs += [
        EncodeCase("coders_two", "coders_two", [1, True]),
        EncodeCase("coders_test", "coders_test", [1, [2, False], 3]),
        EncodeCase("coders_three-in", "coders_three", {"In": 5}),
        EncodeCase("coders_three-n", "coders_three", {"N": [True, -(2**70)]}),
        EncodeCase("coders_three-f", "coders_three", {"F": [1, False]}),
        EncodeCase(
            "coders_bigger", "coders_bigger", [[1, [2, True], 3], [4, False], [5, True, 6]]
        ),
        EncodeCase("coders_g-min", "coders_g", [1, None, None]),
        EncodeCase("coders_g-all", "coders_g", [1, [2, 3], 5]),
        EncodeCase("coders_g-empty-list", "coders_g", [0, [], None]),
        EncodeCase("coders_wrap", "coders_wrap", [{"N": [False, 3]}, 6]),
        EncodeCase("coders_p3", "coders_p3", [[1, 2], 3]),
        EncodeCase("coders_group", "coders_group", [1, 2]),
        EncodeCase("coders_tagged", "coders_tagged", [1, True]),
    ]
    for i, m in enumerate(([0, [], "a"], [0, [True], "b"], [5, [], "c"], [5, [True, False], "d"])):
        cs.append(EncodeCase(f"coders_m_virtual-{i}", "coders_m_virtual", m))
        cs.append(EncodeCase(f"coders_m_sparse-{i}", "coders_m_sparse", m))
    return cs


ENCODE_CASES = _encode_cases()

# ---------------------------------------------------------------------------
# Coders decoders
# ---------------------------------------------------------------------------

DECODE_CASES = [
    DecodeCase("two-ok", "coders_two", "8201f5", (2, 9)),
    DecodeCase("two-indef", "coders_two", "9f01f5ff", why="RecD reads its header first"),
    DecodeCase("two-long", "coders_two", "8301f5f5"),
    DecodeCase("two-short", "coders_two", "8101"),
    DecodeCase("two-not-bool", "coders_two", "820101"),
    DecodeCase("two-leftover", "coders_two", "8201f500"),
    DecodeCase("test-inlined", "coders_test", "840102f403", why="a nested RecD is inlined"),
    DecodeCase("test-nested-list", "coders_test", "83018202f403"),
    DecodeCase("three-in", "coders_three", "820005"),
    DecodeCase("three-in-indef", "coders_three", "9f0005ff", why="Summands may be indefinite"),
    DecodeCase("three-n", "coders_three", "8301f520"),
    DecodeCase("three-f", "coders_three", "830201f4"),
    DecodeCase("three-invalid", "coders_three", "820900"),
    DecodeCase("three-short", "coders_three", "8200"),
    DecodeCase("three-long", "coders_three", "83000506"),
    DecodeCase("three-empty", "coders_three", "80"),
    DecodeCase("three-indef-long", "coders_three", "9f000506ff"),
    DecodeCase("bigger", "coders_bigger", "890102f50304f405f506"),
    DecodeCase("bigger-wrong", "coders_bigger", "8901f503f504f405f506"),
    DecodeCase("m-virtual-0", "coders_m_virtual", "82006161"),
    DecodeCase("m-virtual-1", "coders_m_virtual", "830181f56161"),
    DecodeCase("m-virtual-2", "coders_m_virtual", "8302056161"),
    DecodeCase("m-virtual-3", "coders_m_virtual", "84030581f56161"),
    DecodeCase("m-virtual-4", "coders_m_virtual", "82046161"),
    DecodeCase("m-virtual-0-long", "coders_m_virtual", "8300006161"),
    DecodeCase("m-sparse-min", "coders_m_sparse", "a1026161"),
    DecodeCase("m-sparse-empty", "coders_m_sparse", "a0"),
    DecodeCase("m-sparse-all", "coders_m_sparse", "a300050181f5026161"),
    DecodeCase("m-sparse-unordered", "coders_m_sparse", "a30261610181f50005"),
    DecodeCase("m-sparse-indef", "coders_m_sparse", "bf0261610005ff"),
    DecodeCase("m-sparse-duplicate", "coders_m_sparse", "a2026161026162"),
    DecodeCase("m-sparse-duplicate-optional", "coders_m_sparse", "a300010001026161"),
    DecodeCase("m-sparse-invalid", "coders_m_sparse", "a2026161036161"),
    DecodeCase("m-sparse-explicit-zero", "coders_m_sparse", "a20000026161"),
    DecodeCase("m-sparse-key-not-word", "coders_m_sparse", "a1206161"),
    DecodeCase("m-sparse-indef-missing", "coders_m_sparse", "bf0005ff"),
    DecodeCase("g-min", "coders_g", "a10001"),
    DecodeCase("g-empty-list", "coders_g", "a200010180", why="fieldGuarded"),
    DecodeCase("g-list", "coders_g", "a2000101820203"),
    DecodeCase("g-all", "coders_g", "a30001018107021903e8"),
    DecodeCase("g-missing-required", "coders_g", "a10101"),
    DecodeCase("g-invalid", "coders_g", "a200010400"),
    DecodeCase("g-empty", "coders_g", "a0"),
    DecodeCase("g-indef-list", "coders_g", "a20001019f07ff", (2, 9)),
    DecodeCase("wrap", "coders_wrap", "8282000506"),
    DecodeCase("wrap-indef-sum", "coders_wrap", "829f0005ff06"),
    DecodeCase("wrap-inlined-sum", "coders_wrap", "83000506"),
    DecodeCase("p3", "coders_p3", "83010203"),
    DecodeCase("p3-nested", "coders_p3", "8282010203"),
    DecodeCase("group", "coders_group", "820102"),
    DecodeCase("group-indef", "coders_group", "9f0102ff", why="groupRecord checks after"),
    DecodeCase("group-long", "coders_group", "83010203"),
    DecodeCase("group-indef-long", "coders_group", "9f010203ff"),
    DecodeCase("tagged", "coders_tagged", "d81e8201f5"),
    DecodeCase("tagged-untagged", "coders_tagged", "8201f5"),
    DecodeCase("tagged-wrong-tag", "coders_tagged", "d81f8201f5"),
    DecodeCase("non-negative", "coders_non_negative", "8105"),
    DecodeCase("non-negative-refused", "coders_non_negative", "8120", why="ApplyErr Left"),
    DecodeCase("non-negative-indef", "coders_non_negative", "9f05ff"),
    DecodeCase("succ", "coders_succ", "8105"),
    DecodeCase("succ-empty", "coders_succ", "80"),
]


# ---------------------------------------------------------------------------
# MemoBytes: hashes over the original bytes
# ---------------------------------------------------------------------------

_GENTX_CONWAY = (
    Path(__file__).resolve().parents[4]
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
    / "CardanoNodeToNodeVersion2/GenTx_Conway"
)


@dataclass(frozen=True)
class MemoCase:
    id: str
    kind: str  # the oracle's decode kind: "tx" or "txbody"
    cbor: str
    body: str  # the body bytes inside ``cbor``, as written

    @property
    def data(self) -> bytes:
        return bytes.fromhex(self.cbor)


def _memo_cases() -> list[MemoCase]:
    # The Conway GenTx golden: NS [6, 24(tx)], tx = [body, wits, true, null] with
    # body {0: 258([]), 1: [], 2: 0} (canonical, as Haskell wrote it).
    gentx = _GENTX_CONWAY.read_bytes()
    tx = gentx[gentx.index(bytes.fromhex("84a3")) :]
    assert tx == bytes.fromhex("84a300d901028001800200a0f5f6"), tx.hex()
    bodies = {
        "canonical": "a300d901028001800200",
        "wide-map-head": "b9000300d901028001800200",
        "indef-map": "bf00d901028001800200ff",
        "wide-fee": "a300d90102800180021800",
        "wide-set-head": "a300d90102980001800200",
        "untagged-set": "a3008001800200",
        "reordered": "a30200018000d9010280",
    }
    cases = []
    for name, body in bodies.items():
        cases.append(MemoCase(f"txbody-{name}", "txbody", body, body))
        cases.append(MemoCase(f"tx-{name}", "tx", "84" + body + "a0f5f6", body))
    cases.append(
        MemoCase("tx-indef-wits", "tx", "84a300d901028001800200bffff5f6", "a300d901028001800200")
    )
    return cases


MEMO_CASES = _memo_cases()


def to_jsonl() -> str:
    """Both tables as oracle requests, one ``(case, version)`` per line."""
    lines = []
    for c in ENCODE_CASES:
        for v in c.versions:
            lines.append(
                json.dumps(
                    {
                        "op": "encode_primitive",
                        "id": c.id,
                        "encoder": c.encoder,
                        "version": v,
                        "value": c.value,
                    }
                )
            )
    for d in DECODE_CASES:
        for v in d.versions:
            lines.append(
                json.dumps(
                    {
                        "op": "decode_primitive",
                        "id": d.id,
                        "decoder": d.decoder,
                        "version": v,
                        "cbor": d.cbor,
                    }
                )
            )
    for m in MEMO_CASES:
        lines.append(
            json.dumps(
                {"op": "decode", "id": m.id, "kind": m.kind, "era": "conway", "cbor": m.cbor}
            )
        )
    return "\n".join(lines) + "\n"
