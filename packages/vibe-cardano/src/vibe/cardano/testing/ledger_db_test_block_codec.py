"""Test-only: the snapshot codec of Haskell's LedgerDB state-machine ``TestBlock``.

The ``state`` and ``tables`` files Haskell's LedgerDB state machine writes
(``Test.Ouroboros.Storage.LedgerDB.StateMachine``) hold an ``ExtLedgerState
TestBlock`` and its ``Token -> TValue`` table. This module encodes the vibe
``TestBlock`` ledger (:mod:`vibe.cardano.testing.ledger_db_test_block`) the
same way, so the snapshot files vibe writes have the sizes (and, through
``meta``'s checksum, the bytes) of Haskell's. Sources, paths under
``vendor/ouroboros-consensus/ouroboros-consensus/`` at 88ae3dbc:

* ``state``: ``encodeDiskExtLedgerState`` (src/ouroboros-consensus/Ouroboros/Consensus/Ledger/Extended.hs:411-453)
  = ``[ledgerState, headerState, perasState]``, each part through its
  ``EncodeDisk`` instance, i.e. ``Serialise`` (Storage/Serialisation.hs:98-105):

  * ``ledgerState``: the ``Generic`` ``Serialise`` of ``TestLedger
    {lastAppliedPoint, payloadDependentState}`` (src/unstable-consensus-testlib/Test/Util/TestBlock.hs:613-629),
    with ``payloadDependentState = UTxTok {utxtoktables, utxhist}``
    (test/storage-test/Test/Ouroboros/Storage/LedgerDB/StateMachine/TestBlock.hs:113-123),
    whose ``EmptyMK`` tables are CBOR ``null`` (StateMachine/TestBlock.hs:233-236);
    the ``serialise`` library's generic record encoding is the list of the
    constructor index and the fields;
  * ``headerState``: ``encodeHeaderState`` (src/ouroboros-consensus/Ouroboros/Consensus/HeaderValidation.hs:728-740)
    = ``[WithOrigin AnnTip, chainDepState]``; ``WithOrigin`` is
    ``encodeMaybe`` (Util/CBOR.hs:344-345: ``[]`` or ``[x]``), the ``AnnTip``
    is ``defaultEncodeAnnTip`` (HeaderValidation.hs:672-682, TestBlock.hs:1028-1030)
    = ``[slot, hash, blockNo]``, and BFT's ``ChainDepState`` is ``()`` (CBOR ``null``);
  * ``perasState``: the default ``PerasState``
    (:data:`vibe.cardano.consensus.ledger.extended.DEFAULT_PERAS_STATE_CBOR`);

* ``tables``: ``defaultEncodeTablesWithHint`` (src/ouroboros-consensus/Ouroboros/Consensus/Ledger/Tables.hs:315-330)
  = a definite map of ``encodeBytes (packByteString k)`` to
  ``encodeBytes (packByteString v)`` in ``Map`` key order. ``MemPack Token =
  packM . serialize'`` (StateMachine/TestBlock.hs:244-247): a ``MemPack``
  ``ByteString`` is its ``VarLen`` length then its bytes; ``TValue ()`` packs
  to zero bytes;
* ``Point`` is ``encodePoint`` (ouroboros-network Block.hs:408-415): ``[]`` for
  ``Origin``, ``[slot, hash]`` otherwise; ``TestHash`` is a ``NonEmpty
  Word64`` (TestBlock.hs:218-222), encoded by ``serialise`` as an
  indefinite-length list; ``Set`` is a definite list in ascending order.

**Test-only divergence.** vibe's trace harness runs the bare ``TestBlock``
ledger, not ``ExtLedgerState TestBlock``
(``tests/conformance/storage/test_ledger_db_v2_haskell_traces.py``), so the
header state is **derived** from ``last_applied_point``: the tip is that
point, with block number ``len(path)`` (``getHeaderFields``,
:mod:`~vibe.cardano.testing.ledger_db_test_block`). The decoder checks the
header state it reads against that derivation. Nothing on the node path uses
this module.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import Decoder, DecoderErrorDeserialiseFailure, Version
from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.consensus.ledger.extended import DEFAULT_PERAS_STATE_CBOR
from vibe.cardano.network.block import ORIGIN, Origin, Point, PointOrOrigin
from vibe.cardano.storage.ledger_db.snapshots import SnapshotCodec
from vibe.cardano.testing.ledger_db_test_block import TestLedger, Token

__haskell_module__ = "Test.Ouroboros.Storage.LedgerDB.StateMachine.TestBlock"

__all__ = [
    "decode_test_block_state",
    "encode_point",
    "encode_test_block_state",
    "pack_token",
    "test_block_snapshot_codec",
    "unpack_token",
]


def _head(major: int, n: int) -> bytes:
    """A CBOR head in its shortest form (cborg's encoding)."""
    if n < 24:
        return bytes([major << 5 | n])
    for ai, size in ((24, 1), (25, 2), (26, 4), (27, 8)):
        if n < 1 << (8 * size):
            return bytes([major << 5 | ai]) + n.to_bytes(size, "big")
    raise ValueError("CBOR head too large")


def _path(h: bytes) -> tuple[int, ...]:
    return tuple(int.from_bytes(h[i : i + 8], "big") for i in range(0, len(h), 8))


def _hash_bytes(path: tuple[int, ...]) -> bytes:
    return b"".join(w.to_bytes(8, "big") for w in path)


def _encode_test_hash(h: bytes) -> bytes:
    """``Serialise (NonEmpty Word64)``: ``encodeListLenIndef``, the words, ``encodeBreak``."""
    return b"\x9f" + b"".join(_head(0, w) for w in _path(h)) + b"\xff"


def _decode_test_hash(d: Decoder) -> bytes:
    """``decode @(NonEmpty Word64)``: a definite or indefinite list, never empty."""
    n = d.decode_list_len_or_indef()
    words: list[int] = []
    if n is None:
        while not d.decode_break_or():
            words.append(d.decode_word64())
    else:
        words = [d.decode_word64() for _ in range(n)]
    if not words:
        raise DecoderErrorDeserialiseFailure("", d.offset(), "Expected a NonEmpty list")
    return _hash_bytes(tuple(words))


def encode_point(p: PointOrOrigin) -> bytes:
    """``encodePoint encode``: ``[]`` or ``[slot, TestHash]`` (Block.hs:408-415)."""
    if isinstance(p, Origin):
        return b"\x80"
    return b"\x82" + _head(0, p.slot) + _encode_test_hash(p.hash)


def _decode_point(d: Decoder) -> PointOrOrigin:
    """``decodePoint decode`` (Block.hs:417-428)."""
    n = d.decode_list_len()
    if n == 0:
        return ORIGIN
    if n != 2:
        raise DecoderErrorDeserialiseFailure("", d.offset(), f"decodePoint: invalid tag {n}")
    slot = d.decode_word64()
    return Point(slot, _decode_test_hash(d))


def _var_len(n: int) -> bytes:
    """``MemPack``'s ``VarLen Word``: 7-bit groups, most significant first, high bit on all but the last."""
    groups = [n & 0x7F]
    n >>= 7
    while n:
        groups.append(n & 0x7F | 0x80)
        n >>= 7
    return bytes(reversed(groups))


def _read_var_len(b: bytes) -> tuple[int, int]:
    n = 0
    for i, byte in enumerate(b):
        n = n << 7 | (byte & 0x7F)
        if not byte & 0x80:
            return n, i + 1
    raise ValueError("unterminated VarLen")


def pack_token(tok: Token) -> bytes:
    """``packByteString`` of a ``Token``: ``packM (serialize' pt)`` (StateMachine/TestBlock.hs:244-247)."""
    ser = encode_point(tok.point)
    return _var_len(len(ser)) + ser


def unpack_token(b: bytes) -> Token:
    """``unpackMonadFail`` of a ``Token``: the whole buffer must be consumed."""
    n, off = _read_var_len(b)
    ser = b[off:]
    if len(ser) != n:
        raise DecoderErrorDeserialiseFailure("", 0, "MemPack Token: wrong length")
    d = VersionedDecoder(ser, Version(2))
    pt = _decode_point(d)
    if d.offset() != len(ser):
        raise DecoderErrorDeserialiseFailure("", d.offset(), "MemPack Token: trailing bytes")
    return Token(pt)


def _ann_tip(p: PointOrOrigin) -> bytes:
    """The header state's ``WithOrigin AnnTip``, derived from the ledger tip (see the module docstring)."""
    if isinstance(p, Origin):
        return b"\x80"
    path = _path(p.hash)
    return b"\x81\x83" + _head(0, p.slot) + _encode_test_hash(p.hash) + _head(0, len(path))


def encode_test_block_state(st: TestLedger) -> bytes:
    """``encodeDiskExtLedgerState`` of ``ExtLedgerState TestBlock EmptyMK``."""
    toks = sorted(st.utxhist)
    utxhist = _head(4, len(toks)) + b"".join(encode_point(t.point) for t in toks)
    # UTxTok {utxtoktables = EmptyMK (null), utxhist}: [0, null, set]
    pds = b"\x83\x00\xf6" + utxhist
    # TestLedger {lastAppliedPoint, payloadDependentState}: [0, point, pds]
    ledger = b"\x83\x00" + encode_point(st.last_applied_point) + pds
    header = b"\x82" + _ann_tip(st.last_applied_point) + b"\xf6"
    return b"\x83" + ledger + header + DEFAULT_PERAS_STATE_CBOR


def _expect(d: Decoder, want: bytes, what: str) -> None:
    _, raw = d.with_slice(lambda d: d.skip_term())  # type: ignore[attr-defined]
    got = bytes(raw)
    if got != want:
        raise DecoderErrorDeserialiseFailure("", d.offset(), f"{what}: unexpected {got.hex()}")


def decode_test_block_state(d: Decoder) -> TestLedger:
    """The decoder of :func:`encode_test_block_state` (``decodeDiskExtLedgerState``)."""
    n = d.decode_list_len()
    if n != 3:
        raise DecoderErrorDeserialiseFailure("", d.offset(), f"ExtLedgerState: list length {n}")
    d.decode_list_len_of(3)
    if d.decode_word() != 0:
        raise DecoderErrorDeserialiseFailure("", d.offset(), "TestLedger: constructor")
    tip = _decode_point(d)
    d.decode_list_len_of(3)
    if d.decode_word() != 0:
        raise DecoderErrorDeserialiseFailure("", d.offset(), "UTxTok: constructor")
    d.decode_null()
    m = d.decode_list_len()
    hist = frozenset(Token(_decode_point(d)) for _ in range(m))
    d.decode_list_len_of(2)
    _expect(d, _ann_tip(tip), "HeaderState tip (derived from the ledger tip)")
    d.decode_null()
    _expect(d, DEFAULT_PERAS_STATE_CBOR, "PerasState")
    return TestLedger(tip, hist)


def _get_tip(st: TestLedger) -> RealPoint | None:
    p = st.last_applied_point
    return None if isinstance(p, Origin) else RealPoint(p.slot, p.hash)


def _encode_tables(_st: TestLedger, tables: Mapping[Token, Any]) -> bytes:
    """``defaultEncodeTablesWithHint``: ``encodeMapLen n``, then the packed pairs in key order."""
    out = [_head(5, len(tables))]
    for k in sorted(tables):
        key = pack_token(k)
        out.append(_head(2, len(key)) + key + b"\x40")  # TValue () packs to b""
    return b"".join(out)


def _decode_tables(_st: TestLedger, d: Decoder) -> dict[Token, Any]:
    """``defaultDecodeTablesWithHint`` (Tables.hs:332-344): ``decodeMapLen``, then ``n`` pairs."""
    n = d.decode_map_len()
    out: dict[Token, Any] = {}
    for _ in range(n):
        k = unpack_token(d.decode_bytes())
        if d.decode_bytes() != b"":
            raise DecoderErrorDeserialiseFailure("", d.offset(), "MemPack TValue: trailing bytes")
        out[k] = ()
    return out


def test_block_snapshot_codec() -> SnapshotCodec[TestLedger, dict[Token, Any]]:
    """The ``SnapshotCodec`` of the ``TestBlock`` ledger (``TestBlockCodecConfig``)."""
    return SnapshotCodec(
        decode_ext_ledger_state=decode_test_block_state,
        encode_ext_ledger_state=encode_test_block_state,
        decode_header_hash=_decode_test_hash,
        get_tip=_get_tip,
        decode_tables_with_hint=_decode_tables,
        encode_tables_with_hint=_encode_tables,
    )


test_block_snapshot_codec.__test__ = False  # type: ignore[attr-defined]
