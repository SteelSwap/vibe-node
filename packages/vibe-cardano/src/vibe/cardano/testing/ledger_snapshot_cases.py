"""Test-only: ledger-level damage to a Haskell-written LedgerDB snapshot (plan module 6.4, part c).

Each case is a pure function ``(state, tables) -> (state', tables')`` over the
bytes of an 11.2.4 db-analyser snapshot of a Conway chain. Every result is
well-formed CBOR of the right overall shape (a field dropped or added together
with its list header), so a codec that only checks the shape (the LedgerDB's
opaque codec) loads the ``state`` cases; only the ledger decoders reject them.
It finds its position by walking the CBOR with :class:`~vibe.cardano.binary.reader.CborReader`
(no hard-coded offsets), so it works on any committed snapshot whose tip is a
Shelley-based era. :func:`write_case` writes the three files with ``meta`` in
Haskell's form and, by default, a checksum recomputed over the new bytes, so
that the CRC check passes and only the ledger decoders decide.

Expected ``loadSnapshot`` answers, transcribed from the Haskell decoders (and
confirmed by the pinned ledger oracle in
``tests/conformance/storage/test_ledger_snapshot_container.py``):

====  =================================================================  ==========
case  damage                                                             Haskell
====  =================================================================  ==========
L1    a table key of 33 bytes (``BigEndianTxIn`` ``unpackM``)            ReadFailed
L2    a table ``TxOut`` with MemPack tag 6 (Babbage tags 0-5)            ReadFailed
L3    a repeated table key, definite map, Conway                         ReadFailed
L4    the Conway ``PraosState``, last field dropped (``enforceSize`` 8)  ReadFailed
L5    the ``AnnTip``, block number dropped (``enforceSize "AnnTip" 3``)  ReadFailed
L6    the ``PerasState`` with a field added (``decodeListLenOf 2``)      ReadFailed
L7    the ``ExtLedgerState`` a 4-list (``cborError``)                    ReadFailed
L8    the ``NewEpochState``, last field dropped (``DecCBOR``, 7 fields)  ReadFailed
L9    the table map indefinite-length (``decodeMap``)                    ok
L10   two table entries out of ``Ord TxIn`` order (``decodeMap``)        ok
L11   a table ``TxOut`` as CBOR ``[addr, coin]`` (``decShareCBOR``)      ok
L12   a table value that is neither bytes nor a ``TxOut`` (:data:`L12`)  ReadFailed
====  =================================================================  ==========

L12 is transcribed from the Haskell decoders only (``decShareCBOR`` hands any
non-bytes token to ``decodeBabbageTxOut``, Babbage/TxOut.hs:534-541 and :555-583,
``decodeTxOut`` :618-651); the oracle container test does not run it yet.

Haskell (paths at the pins): ouroboros-consensus-cardano
``Ouroboros/Consensus/Shelley/Ledger/Ledger.hs:341-354`` (``BigEndianTxIn``),
``Ouroboros/Consensus/Cardano/Ledger.hs:213-255`` (``decodeTablesWithHint``);
cardano-ledger ``eras/babbage/impl/src/Cardano/Ledger/Babbage/TxOut.hs:207-216``
(``unpackM``), :531-541 (``decShareCBOR``),
``libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Decoder.hs:791-816``
(``decodeMapLikeEnforceNoDuplicates``); ouroboros-consensus-protocol
``Ouroboros/Consensus/Protocol/Praos.hs:327-337`` (``decodePraosState``);
ouroboros-consensus ``Ouroboros/Consensus/HeaderValidation.hs:684-727``
(``defaultDecodeAnnTip``), ``Ouroboros/Consensus/Ledger/Peras.hs:90-101``
(``decodePerasState``), ``Ouroboros/Consensus/Ledger/Extended.hs:455-505``
(``decodeExtLedgerState``).
"""

from __future__ import annotations

import zlib
from collections.abc import Callable
from pathlib import Path

from vibe.cardano.binary.decoding import TokenType
from vibe.cardano.binary.reader import CborReader
from vibe.cardano.ledger.core.tx_out import CompactTxOut
from vibe.cardano.storage.ledger_db.snapshots import (
    SnapshotBackend,
    SnapshotMetadata,
    TablesCodecVersion,
    crc_of_concat,
    encode_snapshot_metadata,
)

__all__ = [
    "LEDGER_CASES",
    "LedgerCase",
    "write_case",
]

type Files = tuple[bytes, bytes]
"""The ``state`` and ``tables`` file contents."""


# ---------------------------------------------------------------------------
# CBOR positions
# ---------------------------------------------------------------------------


def _head(n: int, major: int) -> bytes:
    """The shortest CBOR head of major type ``major`` with argument ``n``."""
    m = major << 5
    if n < 24:
        return bytes([m | n])
    for ai, width in ((24, 1), (25, 2), (26, 4), (27, 8)):
        if n < 1 << (8 * width):
            return bytes([m | ai]) + n.to_bytes(width, "big")
    raise ValueError(n)


def _item(data: bytes, path: list[int]) -> tuple[int, int]:
    """The ``[start, end)`` byte span of the item at ``path`` (list indices; ``-1`` the last)."""
    r = CborReader(data)
    for i in path:
        n = r.decode_list_len()
        for _ in range(n - 1 if i == -1 else i):
            r.skip_term()
    start = r.offset()
    r.skip_term()
    return start, r.offset()


def _with_list_len(data: bytes, path: list[int], new_len: int) -> bytes:
    """``data`` with the list header at ``path`` replaced by one of length ``new_len``."""
    start, _ = _item(data, path)
    r = CborReader(data[start:])
    r.decode_list_len()
    return data[:start] + _head(new_len, 4) + data[start + r.offset() :]


def _drop_last(data: bytes, path: list[int]) -> bytes:
    """The list at ``path`` without its last item (still well-formed CBOR)."""
    n = CborReader(data[_item(data, path)[0] :]).decode_list_len()
    last_start, last_end = _item(data, [*path, -1])
    return _with_list_len(data[:last_start] + data[last_end:], path, n - 1)


def _append(data: bytes, path: list[int], extra: bytes) -> bytes:
    """The list at ``path`` with the item ``extra`` appended (still well-formed CBOR)."""
    start, end = _item(data, path)
    n = CborReader(data[start:]).decode_list_len()
    grown = data[:end] + extra + data[end:]
    return _with_list_len(grown, path, n + 1)


def _entries(tables: bytes) -> tuple[int, list[tuple[int, int, int]]]:
    """The map of a ``tables`` file: its first entry's offset and each entry's
    ``(key start, value start, value end)``.
    """
    r = CborReader(tables)
    r.decode_list_len_of(1)
    n = r.decode_map_len()
    body = r.offset()
    out = []
    for _ in range(n):
        k = r.offset()
        r.skip_term()
        v = r.offset()
        r.skip_term()
        out.append((k, v, r.offset()))
    return body, out


def _replace(data: bytes, start: int, end: int, new: bytes) -> bytes:
    return data[:start] + new + data[end:]


# The ``state`` file is ``[1, [ledger, headerState, perasState]]`` (``encodeL``).
_EXT = [1]
_LEDGER_CURRENT_NES = [1, 0, -1, 1, 1, 1]
"""The telescope's current era, ``[start, [2, [tip, NewEpochState, transition]]]``."""
_ANN_TIP = [1, 1, 0, 0, 1]
"""``WithOrigin`` (a 1-list), then the ``NS`` ``[eraIndex, AnnTip]``."""
_PRAOS_STATE = [1, 1, 1, -1, 1, 1]
"""The ``ChainDepState`` telescope's current era, ``[start, [0, PraosState]]``."""
_PERAS_STATE = [1, 2]


# ---------------------------------------------------------------------------
# The cases
# ---------------------------------------------------------------------------


def l1_short_key(state: bytes, tables: bytes) -> Files:
    """L1: the first table key is 33 bytes, not 34 (``unpackM`` of a ``BigEndianTxIn``)."""
    _, ents = _entries(tables)
    k, v, _ = ents[0]
    key = CborReader(tables[k:v]).decode_bytes()
    return state, _replace(tables, k, v, _head(33, 2) + key[:33])


def l2_unknown_tx_out_tag(state: bytes, tables: bytes) -> Files:
    """L2: the first table value's MemPack tag is 6 (Babbage ``unpackM`` knows 0-5)."""
    _, ents = _entries(tables)
    _, v, end = ents[0]
    raw = CborReader(tables[v:end]).decode_bytes()
    return state, _replace(tables, v, end, _head(len(raw), 2) + b"\x06" + raw[1:])


def l3_repeated_key(state: bytes, tables: bytes) -> Files:
    """L3: the second table key is the first one again (definite map, Conway)."""
    _, ents = _entries(tables)
    k0, v0, _ = ents[0]
    k1, v1, _ = ents[1]
    return state, _replace(tables, k1, v1, tables[k0:v0])


def l4_praos_state_short(state: bytes, tables: bytes) -> Files:
    """L4: the current era's ``PraosState`` without its last field (7, not 8)."""
    return _drop_last(state, _PRAOS_STATE), tables


def l5_ann_tip_short(state: bytes, tables: bytes) -> Files:
    """L5: the ``AnnTip`` without its block number (2 fields, not 3)."""
    return _drop_last(state, _ANN_TIP), tables


def l6_peras_state_not_a_2_list(state: bytes, tables: bytes) -> Files:
    """L6: the ``PerasState`` with a ``0`` appended (a 3-list, not a 2-list)."""
    return _append(state, _PERAS_STATE, b"\x00"), tables


def l7_ext_ledger_state_of_4(state: bytes, tables: bytes) -> Files:
    """L7: the ``ExtLedgerState`` is a 4-list (a ``0`` appended after the ``PerasState``)."""
    return _append(state, _EXT, b"\x00"), tables


def l8_new_epoch_state_of_6(state: bytes, tables: bytes) -> Files:
    """L8: the current era's ``NewEpochState`` without its last field (6, not 7)."""
    return _drop_last(state, _LEDGER_CURRENT_NES), tables


def l9_indefinite_map(state: bytes, tables: bytes) -> Files:
    """L9: the table map is indefinite-length (``0xbf`` ... ``0xff``)."""
    body, _ = _entries(tables)
    return state, b"\x81\xbf" + tables[body:] + b"\xff"


def l10_out_of_order(state: bytes, tables: bytes) -> Files:
    """L10: the first two table entries are swapped, so the keys are out of ``Ord TxIn`` order."""
    _, ents = _entries(tables)
    k0, _, e0 = ents[0]
    k1, _, e1 = ents[1]
    assert e0 == k1
    return state, tables[:k0] + tables[k1:e1] + tables[k0:e0] + tables[e1:]


def l11_cbor_tx_out(state: bytes, tables: bytes) -> Files:
    """L11: the first table value is the CBOR ``TxOut`` ``[address, coin]``, not MemPack bytes."""
    _, ents = _entries(tables)
    _, v, end = ents[0]
    r = CborReader(tables[v:end])
    assert r.peek_token_type() is TokenType.BYTES
    out = CompactTxOut.from_mempack(r.decode_bytes())
    addr = out.compact_addr()
    cbor = _head(2, 4) + _head(len(addr), 2) + addr + _head(out.coin(), 0)
    return state, _replace(tables, v, end, cbor)


_HASH32 = _head(32, 2) + bytes(32)

L12: dict[str, Callable[[bytes, int], bytes]] = {
    # ``oldTxOut``'s ``decodeListLenOrIndef`` on a token that is not a list
    "uint": lambda a, c: b"\x07",
    "text": lambda a, c: b"\x63abc",
    "null": lambda a, c: b"\xf6",
    "tag-24": lambda a, c: b"\xd8\x18\x41\x00",
    # ``oldTxOut``: "Wrong number of terms in TxOut", "Excess terms in TxOut"
    "list-of-0": lambda a, c: b"\x80",
    "list-of-1": lambda a, c: b"\x81" + a,
    "list-of-4": lambda a, c: b"\x84" + a + _head(c, 0) + _HASH32 + b"\x00",
    "indef-list-of-4": lambda a, c: b"\x9f" + a + _head(c, 0) + _HASH32 + b"\x00\xff",
    # the address (``decodeAddrStateLenientT``) or the value (``decCBOR``) refuses
    "list-address-text": lambda a, c: b"\x82\x61x" + _head(c, 0),
    "list-address-1-byte": lambda a, c: b"\x82\x41\x00" + _head(c, 0),
    "list-value-text": lambda a, c: b"\x82" + a + b"\x61x",
    # ``decodeTxOut``: a required key missing, a key outside 0-3
    "map-empty": lambda a, c: b"\xa0",
    "map-without-value": lambda a, c: b"\xa1\x00" + a,
    "map-key-7": lambda a, c: b"\xa3\x00" + a + b"\x01" + _head(c, 0) + b"\x07\x00",
}
"""L12: a first table value that is neither MemPack bytes nor a ``TxOut``, by name; each
maps the source value's CBOR address item and coin to the corrupted value. Haskell's
``decShareCBOR`` decodes any non-bytes token with ``decodeBabbageTxOut
fromCborBackwardsBothAddr`` (Babbage/TxOut.hs:534-541), which refuses each, so
``readIncremental`` answers ``ReadFailed`` (Util/CBOR.hs:198-232) and ``initialize``
deletes a temporary snapshot and tries the next (API.hs:634-639)."""


def l12_corrupted_tx_out(name: str) -> LedgerCase:
    """L12: the first table value replaced by the corrupted value :data:`L12` names."""

    def damage(state: bytes, tables: bytes) -> Files:
        _, ents = _entries(tables)
        _, v, end = ents[0]
        r = CborReader(tables[v:end])
        assert r.peek_token_type() is TokenType.BYTES
        out = CompactTxOut.from_mempack(r.decode_bytes())
        addr = out.compact_addr()
        value = L12[name](_head(len(addr), 2) + addr, out.coin())
        return state, _replace(tables, v, end, value)

    return damage


type LedgerCase = Callable[[bytes, bytes], Files]

LEDGER_CASES: dict[str, tuple[LedgerCase, bool]] = {
    "L1-tables-key-33-bytes": (l1_short_key, False),
    "L2-tables-tx-out-tag-6": (l2_unknown_tx_out_tag, False),
    "L3-tables-repeated-key": (l3_repeated_key, False),
    "L4-state-praos-state-7-fields": (l4_praos_state_short, False),
    "L5-state-ann-tip-2-fields": (l5_ann_tip_short, False),
    "L6-state-peras-state-3-list": (l6_peras_state_not_a_2_list, False),
    "L7-state-ext-ledger-state-4-list": (l7_ext_ledger_state_of_4, False),
    "L8-state-new-epoch-state-6-list": (l8_new_epoch_state_of_6, False),
    "L9-tables-indefinite-map": (l9_indefinite_map, True),
    "L10-tables-keys-out-of-order": (l10_out_of_order, True),
}
"""L1-L10: each case and whether Haskell's ``loadSnapshot`` loads it (``True``) or
answers ``ReadSnapshotFailed (ReadFailed _)`` (``False``). L11 is separate:
:func:`l11_cbor_tx_out`, which Haskell and vibe (since m7.1.8) both load."""


# ---------------------------------------------------------------------------
# Writing a case
# ---------------------------------------------------------------------------


def write_case(
    snapshot_dir: Path, state: bytes, tables: bytes, *, checksum: int | None = None
) -> Path:
    """Write ``snapshot_dir/{state,tables,meta}``; ``meta`` as Haskell writes it.

    ``checksum`` defaults to ``crcOfConcat (crc state) (crc tables)`` of the
    bytes written, so the CRC check passes (V2/InMemory.hs:265-272).
    The directory's name is the snapshot's (``<slot>[_<suffix>]``).
    """
    snapshot_dir.mkdir(parents=True)
    (snapshot_dir / "state").write_bytes(state)
    (snapshot_dir / "tables").write_bytes(tables)
    crc = crc_of_concat(zlib.crc32(state), zlib.crc32(tables)) if checksum is None else checksum
    meta = SnapshotMetadata(
        SnapshotBackend.UTXOHD_MEM, crc, TablesCodecVersion.TABLES_CODEC_VERSION1
    )
    (snapshot_dir / "meta").write_bytes(encode_snapshot_metadata(meta))
    return snapshot_dir
