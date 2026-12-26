"""Maps and sets keyed by a cborg ``Term``: the order and collapse Haskell gives them.

Each case runs ``decodeMap decodeTerm decodeTerm`` (``map_term``) or
``decodeSet decodeTerm`` (``set_term``) with ``decodeFullDecoder`` at the
listed protocol versions
(vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Decoder.hs:791-821,
942-965). The expected result is the ``Map``/``Set`` in ascending order,
written as ``[key_cbor, value_cbor]`` pairs (``[element_cbor]`` for a set),
each the cborg ``encodeTerm`` of the surviving key or value, or ``FAIL``.

Every expectation is read from the Haskell source, never from running vibe:

* the order is cborg-0.2.10.0's ``deriving (Eq, Ord, Show, Read)`` on
  ``data Term`` (``src/Codec/CBOR/Term.hs:64-82``): constructors by
  declaration order, then the fields left to right; lists and maps
  lexicographically (``instance Ord [a]``); a lazy ``ByteString`` / ``Text``
  by content, whatever the chunking; ``Text`` by code point (text-2.0
  compares UTF-8 bytes); ``Float``/``Double`` by ``compare``, which answers
  ``GT`` whenever either side is NaN (GHC.Classes). GHC derives only
  ``compare`` for a type of more than three constructors, so ``>`` is
  ``compare``-based too (GHC 9.6 ``GHC.Tc.Deriv.Generate.gen_Ord_binds``);
* ``2 .. 8``: ``Map.fromList`` / ``Set.fromList``, the later of two equal
  keys (key and value) wins (``Data.Map.Strict.insert``, ``Data.Set.insert``);
* ``>= 9``: a duplicate fails (``decodeMapLikeEnforceNoDuplicates``,
  ``decodeSetEnforceNoDuplicates``);
* ``< 2``: definite length, each key ``> `` the previous one
  (``decodeMapSkel``/``decodeSetSkel``, Decoder.hs:726-756, 902-928), else a
  canonicity violation; the map keeps the wire order
  (``Map.fromDistinctDescList`` of the reversed list).

A NaN key at versions 2 and above is left out: ``compare`` is then not a total
order, and the order and the duplicate collapse depend on ``Data.Map``'s tree
shape, where vibe differs (gap entry "a Term-keyed map with a NaN key",
docs/specs/gaps/serialization.md).

``to_jsonl()`` is the input of the oracle run
(``python -m vibe.tools.oracle.primitive_table --corpus ... --out ...``); the
answers go in ``golden/term_ord.oracle.jsonl``. The e4 oracle image carries the
``map_term`` / ``set_term`` decoders (VNODE-624); the table is held off
(docs/development/milestones.md, S0/S4).
"""

from __future__ import annotations

import json
from dataclasses import dataclass

FAIL = "FAIL"
ALL = (1, 2, 8, 9, 12)
V2_UP = (2, 8, 9, 12)
V2_8 = (2, 8)
V9_UP = (9, 12)

D = "Decoder.hs"
ORD = "cborg Term.hs:64-82 derived Ord"


@dataclass(frozen=True)
class Case:
    """``decoder`` at each of ``versions`` on ``hex`` gives ``expect``."""

    id: str
    decoder: str
    versions: tuple[int, ...]
    hex: str
    expect: object
    why: str

    @property
    def data(self) -> bytes:
        return bytes.fromhex(self.hex.replace(" ", ""))


def _map(pairs: list[tuple[str, str]]) -> str:
    """A definite map header (fewer than 24 entries) and the pairs, as hex."""
    assert len(pairs) < 24
    return f"{0xA0 + len(pairs):02x}" + "".join(k + v for k, v in pairs)


def _v(i: int) -> str:
    """The value ``i`` (below 24) as one CBOR byte."""
    return f"{i:02x}"


# One key per constructor, in declaration order (Term.hs:64-81).
_BY_CONSTRUCTOR = [
    "00",  # TInt 0
    "1bffffffffffffffff",  # TInteger (2^64 - 1 > maxBound :: Int)
    "40",  # TBytes ""
    "5fff",  # TBytesI ""
    "60",  # TString ""
    "7fff",  # TStringI ""
    "80",  # TList []
    "9fff",  # TListI []
    "a0",  # TMap []
    "bfff",  # TMapI []
    "c100",  # TTagged 1 (TInt 0)
    "f5",  # TBool True
    "f6",  # TNull
    "e0",  # TSimple 0
    "f93c00",  # THalf 1.0
    "fa3f800000",  # TFloat 1.0
    "fb3ff0000000000000",  # TDouble 1.0
]
_ASC = [(k, _v(i)) for i, k in enumerate(_BY_CONSTRUCTOR)]
_DESC = list(reversed(_ASC))

_INTS = [("01", "00"), ("20", "01"), ("00", "02")]
_BYTES = [("4102", "00"), ("420102", "01"), ("4101", "02"), ("40", "03")]
_TEXT = [
    ("6162", "00"),  # "b"
    ("6161", "01"),  # "a"
    ("63ee8080", "02"),  # U+E000
    ("64f0908080", "03"),  # U+10000: after U+E000 by code point (not by UTF-16)
    ("626162", "04"),  # "ab"
]
_LISTS = [("8101", "00"), ("820000", "01"), ("80", "02"), ("8100", "03")]
_TAGS = [("c105", "00"), ("c600", "01"), ("c100", "02")]
_MAPS = [("a10001", "00"), ("a10000", "01"), ("a0", "02")]


def _sorted(pairs: list[tuple[str, str]], order: list[str]) -> list[list[str]]:
    by_key = dict(pairs)
    return [[k, by_key[k]] for k in order]


CASES: list[Case] = [
    Case(
        "constructor-order",
        "map_term",
        V2_UP,
        _map(_DESC),
        [[k, v] for k, v in _ASC],
        f"{ORD}: constructors compare by declaration order",
    ),
    Case(
        "constructor-order-v1-desc",
        "map_term",
        (1,),
        _map(_DESC),
        FAIL,
        f"{D}:726-756 decodeMapSkel: TDouble then TFloat is not ascending",
    ),
    Case(
        "constructor-order-asc",
        "map_term",
        ALL,
        _map(_ASC),
        [[k, v] for k, v in _ASC],
        f"{ORD}; {D}:726-756 strictly ascending at v1",
    ),
    Case(
        "int-keys",
        "map_term",
        V2_UP,
        _map(_INTS),
        _sorted(_INTS, ["20", "00", "01"]),
        f"{ORD}: TInt by Int",
    ),
    Case(
        "bytes-keys",
        "map_term",
        V2_UP,
        _map(_BYTES),
        _sorted(_BYTES, ["40", "4101", "420102", "4102"]),
        f"{ORD}: TBytes by ByteString (memcmp, a prefix first)",
    ),
    Case(
        "text-keys",
        "map_term",
        V2_UP,
        _map(_TEXT),
        _sorted(_TEXT, ["6161", "626162", "6162", "63ee8080", "64f0908080"]),
        f"{ORD}: TString by Text, code point order (text-2.0 UTF-8 compare)",
    ),
    Case(
        "list-keys",
        "map_term",
        V2_UP,
        _map(_LISTS),
        _sorted(_LISTS, ["80", "8100", "820000", "8101"]),
        f"{ORD}: TList lexicographic (instance Ord [a])",
    ),
    Case(
        "tagged-keys",
        "map_term",
        V2_UP,
        _map(_TAGS),
        _sorted(_TAGS, ["c100", "c105", "c600"]),
        f"{ORD}: TTagged by tag, then term",
    ),
    Case(
        "map-keys",
        "map_term",
        V2_UP,
        _map(_MAPS),
        _sorted(_MAPS, ["a0", "a10000", "a10001"]),
        f"{ORD}: TMap lexicographic over (key, value) pairs",
    ),
    Case(
        "int-vs-integer-zero",
        "map_term",
        V2_UP,
        _map([("c24100", "00"), ("00", "01")]),
        [["00", "01"], ["00", "00"]],
        f"{ORD}: TInt 0 < TInteger 0 (two keys; both encode as 00)",
    ),
    Case(
        "bytes-chunks-dup",
        "map_term",
        V2_8,
        _map([("5f41014102ff", "00"), ("5f420102ff", "01")]),
        [["5f420102ff", "01"]],
        f"{ORD}: TBytesI by content; Map.fromList keeps the later key and value",
    ),
    Case(
        "bytes-chunks-dup-v9",
        "map_term",
        V9_UP,
        _map([("5f41014102ff", "00"), ("5f420102ff", "01")]),
        FAIL,
        f"{D}:824-846 duplicate key",
    ),
    Case(
        "bytes-chunks-dup-v1",
        "map_term",
        (1,),
        _map([("5f41014102ff", "00"), ("5f420102ff", "01")]),
        FAIL,
        f"{D}:726-756 an equal key is not >",
    ),
    Case(
        "text-chunks-dup",
        "map_term",
        V2_8,
        _map([("7f61616162ff", "00"), ("7f626162ff", "01")]),
        [["7f626162ff", "01"]],
        f"{ORD}: TStringI by content; the later key wins",
    ),
    Case(
        "bytes-definite-vs-chunked",
        "map_term",
        V2_UP,
        _map([("5f41014102ff", "00"), ("420102", "01")]),
        [["420102", "01"], ["5f41014102ff", "00"]],
        f"{ORD}: TBytes < TBytesI, equal content or not",
    ),
    Case(
        "half-zero-dup",
        "map_term",
        V2_8,
        _map([("f98000", "00"), ("f90000", "01")]),
        [["f90000", "01"]],
        f"{ORD}: compare (-0.0) 0.0 = EQ; the later key wins",
    ),
    Case(
        "half-zero-dup-v9",
        "map_term",
        V9_UP,
        _map([("f98000", "00"), ("f90000", "01")]),
        FAIL,
        f"{D}:824-846 duplicate key",
    ),
    Case(
        "nan-after-one-v1",
        "map_term",
        (1,),
        _map([("f93c00", "00"), ("f97e00", "01")]),
        [["f93c00", "00"], ["f97e00", "01"]],
        f"{ORD}: NaN > 1.0 (compare gives GT); {D}:726-756",
    ),
    Case(
        "one-after-nan-v1",
        "map_term",
        (1,),
        _map([("f97e00", "00"), ("f93c00", "01")]),
        [["f97e00", "00"], ["f93c00", "01"]],
        f"{ORD}: 1.0 > NaN too (compare 1.0 NaN = GT); wire order kept",
    ),
    Case(
        "nan-after-nan-v1",
        "map_term",
        (1,),
        _map([("f97e00", "00"), ("f97e00", "01")]),
        [["f97e00", "00"], ["f97e00", "01"]],
        f"{ORD}: NaN > NaN (GT), so both keys stay",
    ),
    Case(
        "set-ints",
        "set_term",
        V2_UP,
        "83012000",
        [["20"], ["00"], ["01"]],
        f"{ORD}; Set.fromList ({D}:942-965)",
    ),
    Case(
        "set-ints-v1",
        "set_term",
        (1,),
        "d9010283200001",
        [["20"], ["00"], ["01"]],
        f"{D}:902-928 decodeSetSkel, tag 258, ascending",
    ),
    Case(
        "set-ints-v1-unsorted",
        "set_term",
        (1,),
        "d9010283012000",
        FAIL,
        f"{D}:902-928 1 then -1 is not ascending",
    ),
    Case(
        "set-chunks-dup",
        "set_term",
        V2_8,
        "825f41014102ff5f420102ff",
        [["5f420102ff"]],
        f"{ORD}: equal by content; Set.insert keeps the later element",
    ),
    Case(
        "set-chunks-dup-v9",
        "set_term",
        V9_UP,
        "825f41014102ff5f420102ff",
        FAIL,
        f"{D}:954-965 duplicate element",
    ),
]


def project_value(value: object) -> object:
    """The oracle's ``map_term``/``set_term`` value as the corpus writes ``expect``.

    ``{"map": [[{"term", "cbor"}, {"term", "cbor"}], ...]}`` becomes
    ``[[key_cbor, value_cbor], ...]``; ``{"set": [{"term", "cbor"}, ...]}``
    becomes ``[[cbor], ...]``. A failure (``FAIL``) is unchanged.
    """
    if isinstance(value, dict) and "map" in value:
        return [[k["cbor"], v["cbor"]] for k, v in value["map"]]
    if isinstance(value, dict) and "set" in value:
        return [[x["cbor"]] for x in value["set"]]
    return value


def to_jsonl() -> str:
    """The corpus as JSON lines, one ``(case, version)`` per line, for the oracle run."""
    lines = []
    for c in CASES:
        for v in c.versions:
            lines.append(
                json.dumps(
                    {
                        "id": c.id,
                        "decoder": c.decoder,
                        "version": v,
                        "cbor": c.data.hex(),
                        "expect": c.expect,
                        "why": c.why,
                        "oracle_pending": True,
                    }
                )
            )
    return "\n".join(lines) + "\n"
