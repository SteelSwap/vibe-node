"""The binary-decoder corpus: crafted byte strings with the Haskell 11.2.4 verdict.

Each case names a ledger-binary decoder, the protocol versions it is run at,
the input bytes and the expected outcome of
``decodeFullDecoder version label decoder bytes``
(vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding.hs:109-127):
a value, ``FAIL`` (``DecoderErrorDeserialiseFailure``) or ``LEFTOVER``
(``DecoderErrorLeftover``).

Every expectation is taken from the Haskell source, never from running vibe:
``why`` cites the line (ledger-binary ``Decoder.hs``, the ledger-binary test
suite, or the cborg behaviour the wrapper lifts). The cases citing
``CBORG_SRC`` depend on cborg internals that are not vendored (cborg is a
Hackage dependency; the 11.2.4 build plan resolves it to cborg-0.2.10.0):
bignum canonicity, half-float NaN, two-byte simple values. They were the
``oracle_pending`` questions the brief leaves to the 11.2.4 oracle; their
verdicts were read from cborg-0.2.10.0 ``src/Codec/CBOR/Read.hs`` and the
oracle run (module m7.0.10) confirmed every one of them, so none is pending
any more (``oracle_pending`` stays as a field for future questions).

The same table is the input of the oracle run (rework plan §4.4 / brief
module 1 verification item 2): ``to_jsonl()`` writes it in a language-neutral
form for the Haskell side, ``vibe.tools.oracle.primitive_table`` sends it to
the ledger oracle's ``decode_primitive`` endpoint, and the oracle's verdicts
are frozen in ``golden/primitive_decoders.oracle.jsonl``
(``test_decoder_oracle.py`` checks the corpus and vibe against them offline).

Decoder names (``decoder`` field) and their Haskell counterparts:

========================  =====================================================
``word`` .. ``word64``    ``decodeWord``, ``decodeWord8/16/32/64``
``word_canonical``        ``decodeWordCanonical``
``int``, ``int8``         ``decodeInt``, ``decodeInt8``
``integer``, ``natural``  ``decodeInteger``, ``decodeNatural``
``double``, ``float``     ``decodeDouble``, ``decodeFloat``
``bool``, ``null``        ``decodeBool``, ``decodeNull``
``simple``                ``decodeSimple``
``bytes``, ``string``     ``decodeBytes``, ``decodeString`` (version-gated)
``fixed2``                ``decodeFixedSized`` for a 2-byte value
``list_len`` ...          ``decodeListLen``, ``decodeListLenOrIndef``,
                          ``decodeMapLenOrIndef``, ``decodeTag``
``set_int``               ``decodeSet decodeInt``
``map_int``               ``decodeMap decodeInt decodeInt``
``list_int``              ``decodeList decodeInt``
``nonempty_int``          ``decodeNonEmptyList decodeInt``
``maybe_int``             ``decodeMaybe decodeInt``
``smaybe_int``            ``decodeStrictMaybe decodeInt``
``either_int``            ``decodeEither decodeInt decodeInt``
``rational``              ``decodeRational``
``record2``               ``decodeRecordNamed "R" (const 2) ((,) <$> decodeInt <*> decodeInt)``
``sum01``                 ``decodeRecordSum "S"``: tag 0 = size 1, tag 1 = size 2 + ``decodeInt``
``sparse``                ``decodeSparseKeyed "R" [(0, "a")]`` with keys 0, 1 = ``decodeInt``
``nested_int``            ``decodeNestedCbor`` of ``decodeInt``
``term``                  ``decodeTerm``
========================  =====================================================
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from fractions import Fraction

from vibe.cardano.binary.term import Term, TermKind

FAIL = "FAIL"
LEFTOVER = "LEFTOVER"
ALL = (1, 2, 8, 9, 12)
PRE_V2 = (1,)
V2_8 = (2, 8)
V9_UP = (9, 12)
PRE_V12 = (1, 2, 8, 9)

D = "Decoder.hs"  # vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Decoder.hs
CBORG = "cborg (lifted by Decoder.hs)"
CBORG_SRC = "cborg-0.2.10.0 Read.hs"


@dataclass(frozen=True)
class Case:
    """One corpus row: ``decoder`` at each of ``versions`` on ``hex`` gives ``expect``."""

    id: str
    decoder: str
    versions: tuple[int, ...]
    hex: str
    expect: object
    why: str
    oracle_pending: bool = field(default=False)

    @property
    def data(self) -> bytes:
        return bytes.fromhex(self.hex.replace(" ", ""))


def _t(kind: TermKind, value: object) -> Term:
    return Term(kind, value)


_1 = _t(TermKind.INT, 1)

CASES: list[Case] = [
    # --- unsigned integers: any argument width is accepted (non-canonical OK) ---
    Case("word-0", "word", ALL, "00", 0, f"{CBORG}: decodeWord"),
    Case("word-23", "word", ALL, "17", 23, f"{CBORG}: decodeWord"),
    Case("word-nonmin-8", "word", ALL, "1801", 1, f"{CBORG}: decodeWord accepts non-canonical"),
    Case("word-nonmin-16", "word", ALL, "190001", 1, f"{CBORG}: decodeWord accepts non-canonical"),
    Case(
        "word-nonmin-32",
        "word",
        ALL,
        "1a00000001",
        1,
        f"{CBORG}: decodeWord accepts non-canonical",
    ),
    Case("word-nonmin-64", "word", ALL, "1b0000000000000001", 1, f"{CBORG}: non-canonical"),
    Case("word-max", "word", ALL, "1bffffffffffffffff", 2**64 - 1, f"{CBORG}: Word is 64-bit"),
    Case("word-ai28", "word", ALL, "1c", FAIL, f"{CBORG}: additional info 28-30 reserved"),
    Case("word-ai29", "word", ALL, "1d", FAIL, f"{CBORG}: additional info 28-30 reserved"),
    Case("word-ai30", "word", ALL, "1e", FAIL, f"{CBORG}: additional info 28-30 reserved"),
    Case("word-ai31", "word", ALL, "1f", FAIL, f"{CBORG}: no indefinite unsigned"),
    Case("word-neg", "word", ALL, "20", FAIL, f"{CBORG}: decodeWord is major type 0 only"),
    Case("word-truncated", "word", ALL, "19 00", FAIL, f"{CBORG}: end of input"),
    Case("word-empty", "word", ALL, "", FAIL, f"{CBORG}: end of input"),
    Case("word-leftover", "word", ALL, "01 02", LEFTOVER, "Decoding.hs:120-126 leftover"),
    Case("word8-ok", "word8", ALL, "18ff", 255, f"{CBORG}: decodeWord8"),
    Case("word8-nonmin", "word8", ALL, "1900ff", 255, f"{CBORG}: width irrelevant"),
    Case("word8-range", "word8", ALL, "190100", FAIL, f"{CBORG}: decodeWord8 range check"),
    Case("word16-range", "word16", ALL, "1a00010000", FAIL, f"{CBORG}: decodeWord16 range"),
    Case("word32-max", "word32", ALL, "1affffffff", 2**32 - 1, f"{CBORG}: decodeWord32"),
    Case("word32-range", "word32", ALL, "1b0000000100000000", FAIL, f"{CBORG}: range"),
    Case("word64-max", "word64", ALL, "1bffffffffffffffff", 2**64 - 1, f"{CBORG}: decodeWord64"),
    Case("wordc-ok", "word_canonical", ALL, "1818", 24, f"{CBORG}: decodeWordCanonical"),
    Case("wordc-nonmin", "word_canonical", ALL, "1817", FAIL, f"{CBORG}: canonical form required"),
    Case("wordc-nonmin16", "word_canonical", ALL, "1900ff", FAIL, f"{CBORG}: canonical"),
    Case(
        "wordc-nonmin64", "word_canonical", ALL, "1b00000000ffffffff", FAIL, f"{CBORG}: canonical"
    ),
    # --- signed integers ---
    Case("int-neg1", "int", ALL, "20", -1, f"{CBORG}: decodeInt"),
    Case("int-neg1-nonmin", "int", ALL, "3800", -1, f"{CBORG}: non-canonical accepted"),
    Case("int-min", "int", ALL, "3b7fffffffffffffff", -(2**63), f"{CBORG}: Int is 64-bit"),
    Case("int-below-min", "int", ALL, "3b8000000000000000", FAIL, f"{CBORG}: Int range"),
    Case("int-max", "int", ALL, "1b7fffffffffffffff", 2**63 - 1, f"{CBORG}: Int is 64-bit"),
    Case("int-above-max", "int", ALL, "1b8000000000000000", FAIL, f"{CBORG}: Int range"),
    Case("int8-min", "int8", ALL, "387f", -128, f"{CBORG}: decodeInt8"),
    Case("int8-below", "int8", ALL, "3880", FAIL, f"{CBORG}: decodeInt8 range"),
    Case("int8-above", "int8", ALL, "1880", FAIL, f"{CBORG}: decodeInt8 range"),
    # --- integers and bignums ---
    Case("integer-big", "integer", ALL, "c249010000000000000000", 2**64, f"{CBORG}: tag 2 bignum"),
    Case(
        "integer-neg-big", "integer", ALL, "c349010000000000000000", -1 - 2**64, f"{CBORG}: tag 3"
    ),
    Case("integer-nint64", "integer", ALL, "3bffffffffffffffff", -(2**64), f"{CBORG}: major 1"),
    Case(
        "integer-empty-bignum",
        "integer",
        ALL,
        "c240",
        0,
        f'{CBORG_SRC}:2667-2683 readBigUInt; Magic.hs:582-590 uintegerFromBytes "" = 0',
    ),
    Case(
        "integer-leading-zero",
        "integer",
        ALL,
        "c2420001",
        1,
        f"{CBORG_SRC}:1030-1037 ConsumeInteger ignores isBigIntRepCanonical (2706-2707)",
    ),
    Case(
        "integer-small-bignum",
        "integer",
        ALL,
        "c24101",
        1,
        f"{CBORG_SRC}:1030-1037 ConsumeInteger ignores isBigIntRepCanonical (2706-2707)",
    ),
    Case(
        "integer-indef-bignum",
        "integer",
        ALL,
        "c25f4101ff",
        FAIL,
        f"{CBORG_SRC}:2667-2683 readBigUInt -> tryConsumeBytes 0x5f = DecodeFailure (1885)",
    ),
    Case(
        "integer-wide-tag",
        "integer",
        ALL,
        "d8024101",
        FAIL,
        f"{CBORG_SRC}:1758-1849 tryConsumeInteger matches 0xc2/0xc3 only",
    ),
    Case("integer-tag-not-bytes", "integer", ALL, "c201", FAIL, f"{CBORG}: bignum needs bytes"),
    Case("natural-neg", "natural", ALL, "20", FAIL, f"{D}:1463-1468 negative Natural"),
    Case(
        "natural-neg-big",
        "natural",
        ALL,
        "c34100",
        FAIL,
        "Vintage/Failure.hs prop_shouldFailNegativeNatural",
    ),
    Case("natural-big", "natural", ALL, "c249010000000000000000", 2**64, f"{D}:1463-1468"),
    # --- floats ---
    Case("double-half", "double", ALL, "f93c00", 1.0, f"{CBORG}: decodeDouble widens half"),
    Case("double-single", "double", ALL, "fa3f800000", 1.0, f"{CBORG}: widens single"),
    Case("double-double", "double", ALL, "fb3ff0000000000000", 1.0, f"{CBORG}: double"),
    Case("double-half-inf", "double", ALL, "f97c00", float("inf"), f"{CBORG}: half infinity"),
    Case(
        "double-half-nan",
        "double",
        ALL,
        "f97e00",
        "nan",
        f"{CBORG_SRC}:2412-2418 tryConsumeDouble 0xf9 (Magic.hs:322-327 wordToFloat16)",
    ),
    Case("double-not-float", "double", ALL, "f4", FAIL, f"{CBORG}: expected double"),
    Case(
        "float-double",
        "float",
        ALL,
        "fb3ff0000000000000",
        FAIL,
        f"{CBORG}: decodeFloat takes half/single only",
    ),
    Case("float-half", "float", ALL, "f93c00", 1.0, f"{CBORG}: decodeFloat"),
    # --- simple values ---
    Case("bool-true", "bool", ALL, "f5", True, f"{CBORG}: decodeBool"),
    Case("bool-false", "bool", ALL, "f4", False, f"{CBORG}: decodeBool"),
    Case("bool-null", "bool", ALL, "f6", FAIL, f"{CBORG}: decodeBool"),
    Case("null-ok", "null", ALL, "f6", None, f"{CBORG}: decodeNull"),
    Case("null-undef", "null", ALL, "f7", FAIL, f"{CBORG}: decodeNull is 0xf6 only"),
    Case("simple-0", "simple", ALL, "e0", 0, f"{CBORG}: decodeSimple"),
    Case("simple-undef", "simple", ALL, "f7", 23, f"{CBORG}: decodeSimple"),
    Case("simple-two-byte", "simple", ALL, "f8ff", 255, f"{CBORG}: decodeSimple 0xf8"),
    Case(
        "simple-two-byte-low",
        "simple",
        ALL,
        "f810",
        16,
        f"{CBORG_SRC}:2457 tryConsumeSimple 0xf8 takes any byte",
    ),
    # --- byte strings: definite only below version 12 (Decoder.hs:358-363) ---
    Case("bytes-def", "bytes", ALL, "43010203", b"\x01\x02\x03", f"{D}:358-363"),
    Case(
        "bytes-def-nonmin-len", "bytes", ALL, "5a0000000101", b"\x01", f"{CBORG}: any length width"
    ),
    Case(
        "bytes-indef-old", "bytes", PRE_V12, "5f41014102ff", FAIL, f"{D}:358-363 definite below 12"
    ),
    Case(
        "bytes-indef-v12", "bytes", (12,), "5f41014102ff", b"\x01\x02", f"{D}:358-363, 1594-1610"
    ),
    Case("bytes-indef-empty-v12", "bytes", (12,), "5fff", b"", f"{D}:1594-1601"),
    Case(
        "bytes-indef-nested",
        "bytes",
        (12,),
        "5f5f4101ffff",
        FAIL,
        f"{D}:1594-1601 chunks are definite bytes",
    ),
    Case("bytes-indef-text-chunk", "bytes", (12,), "5f6161ff", FAIL, f"{D}:1594-1601"),
    Case("bytes-truncated", "bytes", ALL, "440102", FAIL, f"{CBORG}: end of input"),
    Case("bytes-not-bytes", "bytes", ALL, "6161", FAIL, f"{CBORG}: expected bytes"),
    Case("string-def", "string", ALL, "6161", "a", f"{D}:1555-1560"),
    Case("string-indef-old", "string", PRE_V12, "7f6161ff", FAIL, f"{D}:1555-1560"),
    Case("string-indef-v12", "string", (12,), "7f61616162ff", "ab", f"{D}:1555-1560, 1573-1589"),
    Case("string-bad-utf8", "string", ALL, "62c328", FAIL, f"{CBORG}: invalid UTF-8"),
    Case("string-surrogate", "string", ALL, "63eda080", FAIL, f"{CBORG}: invalid UTF-8"),
    Case("fixed2-ok", "fixed2", ALL, "420102", b"\x01\x02", f"{D}:365-366 decodeFixedSized"),
    Case("fixed2-short", "fixed2", ALL, "4101", FAIL, f"{D}:365-366 rawDecodeFixedSized size"),
    Case("fixed2-long", "fixed2", ALL, "43010203", FAIL, f"{D}:365-366"),
    Case("fixed2-indef-old", "fixed2", PRE_V12, "5f41014102ff", FAIL, f"{D}:358-366"),
    Case("fixed2-indef-v12", "fixed2", (12,), "5f41014102ff", b"\x01\x02", f"{D}:358-366"),
    # --- container headers and tags ---
    Case("list-len", "list_len", ALL, "83", 3, f"{CBORG}: decodeListLen"),
    Case("list-len-nonmin", "list_len", ALL, "9803", 3, f"{CBORG}: any width"),
    Case("list-len-indef", "list_len", ALL, "9f", FAIL, f"{CBORG}: decodeListLen is definite"),
    Case("list-len-or-indef", "list_len_or_indef", ALL, "9f", None, f"{CBORG}: Nothing"),
    Case("map-len-or-indef", "map_len_or_indef", ALL, "bf", None, f"{CBORG}: Nothing"),
    Case("map-len-or-indef-def", "map_len_or_indef", ALL, "a2", 2, f"{CBORG}"),
    Case("tag-24", "tag", ALL, "d818", 24, f"{CBORG}: decodeTag"),
    Case("tag-bignum-header", "tag", ALL, "c2", 2, f"{CBORG}: decodeTag accepts 0xc2"),
    Case("tag-258-wide", "tag", ALL, "db0000000000000102", 258, f"{CBORG}: any width"),
    # --- decodeSet (Decoder.hs:942-965, 902-940, 1057-1077) ---
    Case("set-v1-ok", "set_int", PRE_V2, "d90102820102", frozenset({1, 2}), f"{D}:902-940"),
    Case("set-v1-no-tag", "set_int", PRE_V2, "820102", FAIL, f"{D}:896-899 tag required"),
    Case(
        "set-v1-unsorted",
        "set_int",
        PRE_V2,
        "d90102820201",
        FAIL,
        "Vintage/Failure.hs prop_shouldFailSet; Decoder.hs:902-928",
    ),
    Case("set-v1-dup", "set_int", PRE_V2, "d90102820101", FAIL, f"{D}:902-928 strictly ascending"),
    Case("set-v1-indef", "set_int", PRE_V2, "d901029f0102ff", FAIL, f"{D}:912 decodeListLen"),
    Case(
        "set-v1-tag266",
        "set_int",
        PRE_V2,
        "d9010a820102",
        FAIL,
        "Vintage/Failure.hs prop_shouldFailSetTag",
    ),
    Case("set-v2-ok", "set_int", V2_8, "820102", frozenset({1, 2}), f"{D}:942-952"),
    Case("set-v2-dup", "set_int", V2_8, "820101", frozenset({1}), f"{D}:942-952 dups collapse"),
    Case("set-v2-unsorted", "set_int", V2_8, "9f0201ff", frozenset({1, 2}), f"{D}:942-952"),
    Case(
        "set-v2-tag",
        "set_int",
        V2_8,
        "d90102820102",
        FAIL,
        f"{D}:936-937, 942-952 tag not permitted",
    ),
    Case("set-v9-ok", "set_int", V9_UP, "820102", frozenset({1, 2}), "Success.hs"),
    Case("set-v9-tag", "set_int", V9_UP, "d90102820102", frozenset({1, 2}), "Success.hs"),
    Case("set-v9-indef", "set_int", V9_UP, "9f0102ff", frozenset({1, 2}), "Success.hs"),
    Case("set-v9-tag-indef", "set_int", V9_UP, "d901029f0102ff", frozenset({1, 2}), "Success.hs"),
    Case("set-v9-empty", "set_int", V9_UP, "80", frozenset(), f"{D}:1057-1077"),
    Case("set-v9-unsorted", "set_int", V9_UP, "820201", frozenset({1, 2}), f"{D}:954-965"),
    Case(
        "set-v9-dup", "set_int", V9_UP, "820101", FAIL, "Failure.hs prop_shouldFailSetWithDupKeys"
    ),
    Case("set-v9-dup-tag", "set_int", V9_UP, "d90102820101", FAIL, "Failure.hs"),
    Case("set-v9-dup-indef", "set_int", V9_UP, "9f0101ff", FAIL, "Failure.hs"),
    Case(
        "set-v9-dup-by-value",
        "set_int",
        V9_UP,
        "82011801",
        FAIL,
        f"{D}:1033-1052 duplicates compared on decoded values",
    ),
    Case("set-v9-tag266", "set_int", V9_UP, "d9010a820102", FAIL, f"{D}:1338-1345 allowTag"),
    # --- decodeMap (Decoder.hs:726-821) ---
    Case("map-v1-ok", "map_int", PRE_V2, "a201010202", {1: 1, 2: 2}, "Decoder.hs:785-786 doctest"),
    Case("map-v1-indef", "map_int", PRE_V2, "bf01010202ff", FAIL, "Decoder.hs:787-788 doctest"),
    Case("map-v1-unsorted", "map_int", PRE_V2, "a202020101", FAIL, f"{D}:753-755"),
    Case("map-v1-dup", "map_int", PRE_V2, "a201010102", FAIL, f"{D}:753-755"),
    Case(
        "map-v2-indef", "map_int", V2_8, "bf01010202ff", {1: 1, 2: 2}, "Decoder.hs:789-790 doctest"
    ),
    Case("map-v2-dup", "map_int", V2_8, "a201010102", {1: 2}, f"{D}:800-821 Map.fromList"),
    Case("map-v2-unsorted", "map_int", V2_8, "a202020101", {1: 1, 2: 2}, f"{D}:800-821"),
    Case("map-v9-ok", "map_int", V9_UP, "bf01010202ff", {1: 1, 2: 2}, f"{D}:800-821"),
    Case("map-v9-unsorted", "map_int", V9_UP, "a202020101", {1: 1, 2: 2}, f"{D}:824-846"),
    Case(
        "map-v9-dup",
        "map_int",
        V9_UP,
        "a201010102",
        FAIL,
        "Failure.hs prop_shouldFailMapWithDupKeys",
    ),
    Case("map-v9-dup-indef", "map_int", V9_UP, "bf01010102ff", FAIL, "Failure.hs"),
    Case("map-v9-dup-by-value", "map_int", V9_UP, "a20101180102", FAIL, f"{D}:824-846"),
    # --- decodeList / decodeNonEmptyList (Decoder.hs:537-557) ---
    Case("list-v1-def", "list_int", PRE_V2, "820102", FAIL, f"{D}:554-557 indefinite only"),
    Case("list-v1-indef", "list_int", PRE_V2, "9f0102ff", [1, 2], f"{D}:554-557"),
    Case("list-v2-def", "list_int", (2, 8, 9, 12), "820102", [1, 2], f"{D}:537-543"),
    Case("list-v2-indef", "list_int", (2, 8, 9, 12), "9f0102ff", [1, 2], f"{D}:537-543"),
    Case("list-excess", "list_int", (2, 8, 9, 12), "8101 02", LEFTOVER, "Decoding.hs:120-126"),
    Case(
        "nonempty-empty",
        "nonempty_int",
        (2, 8, 9, 12),
        "80",
        FAIL,
        "Vintage/Failure.hs prop_shouldFailNonEmpty; Decoder.hs:545-551",
    ),
    Case("nonempty-v1-empty", "nonempty_int", PRE_V2, "9fff", FAIL, f"{D}:545-551"),
    Case("nonempty-ok", "nonempty_int", (2, 9), "8101", [1], f"{D}:545-551"),
    # --- decodeMaybe / decodeStrictMaybe (Decoder.hs:565-619) ---
    Case("maybe-v1-nothing", "maybe_int", PRE_V2, "80", None, f"{D}:573-581"),
    Case("maybe-v1-just", "maybe_int", PRE_V2, "8101", 1, f"{D}:573-581"),
    Case("maybe-v1-indef", "maybe_int", PRE_V2, "9fff", FAIL, f"{D}:573-581 exact length"),
    Case(
        "maybe-v1-two",
        "maybe_int",
        PRE_V2,
        "820301",
        FAIL,
        "Vintage/Failure.hs prop_shouldFailMaybe",
    ),
    Case("maybe-v2-indef-nothing", "maybe_int", (2, 9), "9fff", None, f"{D}:584-602"),
    Case("maybe-v2-indef-just", "maybe_int", (2, 9), "9f01ff", 1, f"{D}:584-602"),
    Case("maybe-v2-indef-two", "maybe_int", (2, 9), "9f0102ff", FAIL, f"{D}:598-600"),
    Case("maybe-v2-def-two", "maybe_int", (2, 9), "820102", FAIL, f"{D}:590"),
    Case("smaybe-v1-indef", "smaybe_int", PRE_V2, "9f01ff", 1, f"{D}:617-619 all versions"),
    # --- decodeEither (Decoder.hs:634-641) ---
    Case("either-left", "either_int", ALL, "820001", (False, 1), f"{D}:634-641"),
    Case("either-right", "either_int", ALL, "820101", (True, 1), f"{D}:634-641"),
    Case(
        "either-bad-tag",
        "either_int",
        ALL,
        "820301",
        FAIL,
        "Vintage/Failure.hs prop_shouldFailEither",
    ),
    Case("either-indef", "either_int", ALL, "9f0001ff", FAIL, f"{D}:636 decodeListLenOf 2"),
    # --- decodeRational (Decoder.hs:464-526) ---
    Case("rational-v1", "rational", PRE_V2, "820102", Fraction(1, 2), f"{D}:475-481"),
    Case("rational-v1-zero-den", "rational", PRE_V2, "820100", FAIL, f"{D}:479-480"),
    Case("rational-v1-neg-den", "rational", PRE_V2, "820120", FAIL, f"{D}:479 d <= 0"),
    Case("rational-v1-indef", "rational", PRE_V2, "9f0102ff", FAIL, f"{D}:476 enforceSize"),
    Case("rational-v1-tag", "rational", PRE_V2, "d81e820102", FAIL, f"{D}:476 enforceSize"),
    Case("rational-v2-indef", "rational", V2_8, "9f0102ff", Fraction(1, 2), f"{D}:518-526"),
    Case("rational-v2-neg-den", "rational", V2_8, "820120", Fraction(-1), f"{D}:518-526 n % d"),
    Case("rational-v2-zero-den", "rational", V2_8 + V9_UP, "820100", FAIL, f"{D}:523"),
    Case("rational-v2-tag", "rational", V2_8, "d81e820102", FAIL, f"{D}:470-474 no tag before 9"),
    Case("rational-three", "rational", V2_8 + V9_UP, "83010203", FAIL, f"{D}:525 size mismatch"),
    Case("rational-one", "rational", V2_8 + V9_UP, "8101", FAIL, f"{D}:525 size mismatch"),
    Case(
        "rational-v9-tag", "rational", V9_UP, "d81e820102", Fraction(1, 2), f"{D}:470 allowTag 30"
    ),
    Case("rational-v9-no-tag", "rational", V9_UP, "820102", Fraction(1, 2), f"{D}:470"),
    Case("rational-v9-wrong-tag", "rational", V9_UP, "d819820102", FAIL, f"{D}:1338-1345"),
    Case(
        "rational-v9-bignum",
        "rational",
        V9_UP,
        "82c24901000000000000000002",
        Fraction(2**64, 2),
        f"{D}:518-526 decodeInteger elements",
    ),
    # --- decodeRecordNamed / decodeRecordSum (Decoder.hs:644-698) ---
    Case("record-ok", "record2", ALL, "820102", (1, 2), f"{D}:644-658"),
    Case("record-indef", "record2", ALL, "9f0102ff", (1, 2), f"{D}:681-698"),
    Case("record-wrong-len", "record2", ALL, "830102", FAIL, f"{D}:644-658 matchSize"),
    Case("record-indef-excess", "record2", ALL, "9f010203ff", FAIL, f"{D}:695-697 excess terms"),
    Case("sum-tag0", "sum01", ALL, "8100", "C0", f"{D}:660-666"),
    Case("sum-tag1", "sum01", ALL, "820105", ("C1", 5), f"{D}:660-666"),
    Case("sum-size-mismatch", "sum01", ALL, "810105", FAIL, f"{D}:663-664 matchSize"),
    Case("sum-indef", "sum01", ALL, "9f0105ff", ("C1", 5), f"{D}:681-698"),
    # --- decodeSparseKeyed (Decoder.hs:1219-1280) ---
    Case("sparse-required", "sparse", ALL, "a10001", {0: 1}, f"{D}:1219-1280"),
    Case("sparse-both", "sparse", ALL, "a201020001", {0: 1, 1: 2}, f"{D}:1219-1280 any order"),
    Case("sparse-indef", "sparse", ALL, "bf0001ff", {0: 1}, f"{D}:1236-1237 indefinite map"),
    Case("sparse-key-nonmin", "sparse", ALL, "a1180001", {0: 1}, f"{D}:1269 decodeWord"),
    Case("sparse-missing", "sparse", ALL, "a10101", FAIL, f"{D}:1239-1247 missing required"),
    Case("sparse-dup", "sparse", ALL, "a200010002", FAIL, f"{D}:1270-1271 duplicate key"),
    Case("sparse-unknown", "sparse", ALL, "a20001 0201", FAIL, f"{D}:1273 unknown key"),
    Case("sparse-neg-key", "sparse", ALL, "a12001", FAIL, f"{D}:1269 decodeWord"),
    # --- decodeNestedCbor (Decoding.hs:213-239) ---
    Case("nested-ok", "nested_int", ALL, "d8184101", 1, "Decoding.hs:222-226"),
    Case("nested-leftover", "nested_int", ALL, "d818420102", FAIL, "Decoding.hs:225 decodeFull'"),
    Case("nested-wrong-tag", "nested_int", ALL, "d8194101", FAIL, "Decoding.hs:213-217"),
    Case("nested-indef-old", "nested_int", PRE_V12, "d8185f4101ff", FAIL, "Decoding.hs:238-239"),
    Case("nested-indef-v12", "nested_int", (12,), "d8185f4101ff", 1, "Decoding.hs:238-239"),
    # --- decodeTerm (Decoder.hs:1708-1709 = cborg decodeTerm) ---
    Case(
        "term-uint64-big",
        "term",
        ALL,
        "1bffffffffffffffff",
        _t(TermKind.INTEGER, 2**64 - 1),
        f"{CBORG}: TInteger when above maxBound Int",
    ),
    Case(
        "term-uint64-int",
        "term",
        ALL,
        "1b7fffffffffffffff",
        _t(TermKind.INT, 2**63 - 1),
        f"{CBORG}: TInt",
    ),
    Case(
        "term-nint-big",
        "term",
        ALL,
        "3b8000000000000000",
        _t(TermKind.INTEGER, -(2**63) - 1),
        f"{CBORG}: TInteger",
    ),
    Case(
        "term-bignum",
        "term",
        ALL,
        "c249010000000000000000",
        _t(TermKind.INTEGER, 2**64),
        f"{CBORG}: TypeInteger",
    ),
    Case(
        "term-wide-tag2",
        "term",
        ALL,
        "d8024101",
        _t(TermKind.TAGGED, (2, _t(TermKind.BYTES, b"\x01"))),
        f"{CBORG}: TypeTag, not a bignum",
    ),
    Case(
        "term-bytes-indef",
        "term",
        ALL,
        "5f41014102ff",
        _t(TermKind.BYTES_I, (b"\x01", b"\x02")),
        f"{CBORG}: TBytesI keeps the chunks (the oracle's JSON shows their content)",
    ),
    Case("term-list-indef", "term", ALL, "9f01ff", _t(TermKind.LIST_I, (_1,)), f"{CBORG}: TListI"),
    Case(
        "term-map-indef",
        "term",
        ALL,
        "bf0101ff",
        _t(TermKind.MAP_I, ((_1, _1),)),
        f"{CBORG}: TMapI",
    ),
    Case(
        "term-map-dup",
        "term",
        ALL,
        "a201010101",
        _t(TermKind.MAP, ((_1, _1), (_1, _1))),
        f"{CBORG}: TMap keeps duplicates",
    ),
    Case("term-half", "term", ALL, "f97c00", _t(TermKind.HALF, float("inf")), f"{CBORG}: THalf"),
    Case("term-simple", "term", ALL, "f8ff", _t(TermKind.SIMPLE, 255), f"{CBORG}: TSimple"),
    Case("term-stray-break", "term", ALL, "ff", FAIL, f"{CBORG}: unexpected break"),
    Case("term-break-in-def", "term", ALL, "82ff", FAIL, f"{CBORG}: unexpected break"),
    Case("term-break-map-value", "term", ALL, "bf01ff", FAIL, f"{CBORG}: break in value position"),
    Case("term-unterminated", "term", ALL, "9f01", FAIL, f"{CBORG}: end of input"),
    Case("term-reserved", "term", ALL, "1c", FAIL, f"{CBORG}: TypeInvalid"),
    Case("term-reserved-tag", "term", ALL, "dc", FAIL, f"{CBORG}: TypeInvalid"),
    Case("term-indef-chunk-mismatch", "term", ALL, "5f6161ff", FAIL, f"{CBORG}: chunks same type"),
    Case("term-leftover", "term", ALL, "8101ff", LEFTOVER, "Decoding.hs:120-126"),
    # --- failure offsets (m7.1.1c fix): the golden table keeps cborg's text,
    # ``DeserialiseFailure <offset> "<message>"``, and ``test_decoder_oracle``
    # compares it. A definite string cut short in its payload fails at the
    # offset after its head (tryConsumeBytes/tryConsumeString); a head cut
    # short fails at the token's start, before the type check; range and
    # length failures are at the token's start.
    Case(
        "term-bytes-payload-short", "term", ALL, "4261", FAIL, f"{CBORG}: end of input after head"
    ),
    Case(
        "term-bytes-payload-short-wide",
        "term",
        ALL,
        "5a0000000561",
        FAIL,
        f"{CBORG}: end of input after a 5-byte head",
    ),
    Case(
        "term-string-payload-short",
        "term",
        ALL,
        "dbf83047ae8a53fcf643db",
        FAIL,
        f"{CBORG}: tag 64-bit, then text cut short (fails at 10)",
    ),
    Case("term-string-payload-short-24", "term", ALL, "7861", FAIL, f"{CBORG}: end of input at 2"),
    Case("term-string-head-short", "term", ALL, "7a0000", FAIL, f"{CBORG}: end of input at 0"),
    Case("term-chunk-payload-short", "term", ALL, "5f4201", FAIL, f"{CBORG}: chunk cut short"),
    Case("term-text-chunk-short", "term", ALL, "7f6261", FAIL, f"{CBORG}: chunk cut short"),
    Case("term-bignum-payload-short", "term", ALL, "c34201", FAIL, f"{CBORG}: bignum bytes short"),
    Case("term-bignum-head-short", "term", ALL, "c21b", FAIL, f"{CBORG}: end of input at 1"),
    Case("term-bignum-not-bytes", "term", ALL, "c2f6", FAIL, f"{CBORG}: expected integer at 0"),
    Case(
        "term-bignum-len-too-big",
        "term",
        ALL,
        "c25b8000000000000000",
        FAIL,
        f"{CBORG}: length beyond Int, expected integer at 0",
    ),
    Case(
        "term-bytes-len-too-big",
        "term",
        ALL,
        "5b8000000000000000",
        FAIL,
        f"{CBORG}: length beyond Int, expected bytes at 0",
    ),
    Case(
        "term-list-len-too-big",
        "term",
        ALL,
        "9b8000000000000000",
        FAIL,
        f"{CBORG}: expected list len at 0",
    ),
    Case("term-bad-utf8-chunk", "term", ALL, "7f62c328ff", FAIL, f"{CBORG}: invalid UTF8 at 1"),
    Case(
        "term-nested-indef-chunk",
        "term",
        ALL,
        "5f5f4101ffff",
        FAIL,
        f"{CBORG}: decodeTerm chunks are definite at every version",
    ),
    Case(
        "term-nested-indef-text-chunk",
        "term",
        ALL,
        "7f7f6161ffff",
        FAIL,
        f"{CBORG}: decodeTerm chunks are definite at every version",
    ),
    Case("term-chunk-head-short", "term", ALL, "5ff8", FAIL, f"{CBORG}: end of input at 1"),
    Case("bytes-payload-short", "bytes", ALL, "4201", FAIL, f"{CBORG}: end of input at 1"),
    Case("string-payload-short", "string", ALL, "6261", FAIL, f"{CBORG}: end of input at 1"),
    Case(
        "string-len-too-big",
        "string",
        ALL,
        "7b8000000000000000",
        FAIL,
        f"{CBORG}: expected string at 0",
    ),
    Case("word-head-short-wrong-type", "word", ALL, "3a00", FAIL, f"{CBORG}: end of input at 0"),
    Case("int-head-short-wrong-type", "int", ALL, "5b00", FAIL, f"{CBORG}: end of input at 0"),
    Case("integer-head-short", "integer", ALL, "fb", FAIL, f"{CBORG}: end of input at 0"),
    Case("integer-bignum-not-bytes", "integer", ALL, "c201", FAIL, f"{CBORG}: at the tag (0)"),
    Case("tag-head-short-wrong-type", "tag", ALL, "1b00", FAIL, f"{CBORG}: end of input at 0"),
    Case("list-len-too-big", "list_len", ALL, "9b8000000000000000", FAIL, f"{CBORG}: at 0"),
    Case("simple-head-short", "simple", ALL, "f8", FAIL, f"{CBORG}: end of input at 0"),
]


def _json_value(v: object) -> object:
    if isinstance(v, bytes):
        return {"bytes": v.hex()}
    if isinstance(v, frozenset):
        return {"set": sorted(v)}
    if isinstance(v, dict):
        return {"map": [[_json_value(k), _json_value(x)] for k, x in v.items()]}
    if isinstance(v, Fraction):
        return {"rational": [v.numerator, v.denominator]}
    if isinstance(v, Term):
        value = v.value
        if v.kind is TermKind.BYTES_I or v.kind is TermKind.STRING_I:
            # The oracle's termJson shows a lazy string's content (BSL.toStrict).
            value = (b"" if v.kind is TermKind.BYTES_I else "").join(value)  # type: ignore[arg-type]
        return {"term": v.kind.value, "value": _json_value(value)}
    if isinstance(v, tuple | list):
        return [_json_value(x) for x in v]
    if isinstance(v, float) and v in (float("inf"), float("-inf")):
        return {"float": repr(v)}
    return v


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
                        "expect": _json_value(c.expect),
                        "why": c.why,
                        "oracle_pending": c.oracle_pending,
                    }
                )
            )
    return "\n".join(lines) + "\n"
