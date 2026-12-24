"""Find the datums and scripts inside Haskell-written transactions, as byte slices.

A test helper (module m7.1.6), not a decoder: it reads CBOR heads only to
find where each item starts and ends, and never decides validity. The
ledger decoders under test then decode the slices it returns. It walks raw
heads rather than terms because vibe's term reader (``skip_term``) refuses a
bignum over indefinite byte chunks, which plutus-core's ``decodeData``
accepts and preview redeemers contain.

Layouts (Conway CDDL, ``eras/conway/impl/cddl``; Alonzo and Babbage alike):

* block on disk = ``[era tag, [header, [tx body], [tx witness set], aux map,
  [invalid tx index]]]`` (the HFC disk envelope over the era block);
* tx = ``[body, witness set, is valid, aux | null]``;
* witness set keys 1 (native scripts), 3/6/7 (PlutusV1/V2/V3 scripts), 4
  (datums), each an array or a tag-258 set;
* output = legacy ``[address, value, ? datum hash]`` or the map ``{0:
  address, 1: value, ? 2: datum option, ? 3: #6.24(bytes .cbor script)}``;
  body key 1 holds the outputs and key 16 the collateral return.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class TxItems:
    """The datum and script slices of one transaction, and the 28-byte hashes its body names."""

    native_scripts: list[bytes] = field(default_factory=list)
    plutus_scripts: list[tuple[int, bytes]] = field(default_factory=list)  # (language, bstr item)
    datums: list[bytes] = field(default_factory=list)
    datum_options: list[bytes] = field(default_factory=list)
    output_datum_hashes: list[bytes] = field(default_factory=list)
    script_refs: list[bytes] = field(default_factory=list)  # the tag-24 contents
    body_hashes: dict[bytes, str] = field(default_factory=dict)  # 28-byte value -> where


_PLUTUS_KEYS = {3: 0, 6: 1, 7: 2}
# Where a tx body names a script hash: as an address credential (outputs,
# collateral return), a reward account (withdrawals), a mint policy, a
# certificate, a voter or a proposal's policy (Conway CDDL keys).
_BODY_KEY_NAMES = {
    1: "output",
    4: "certificate",
    5: "withdrawal",
    9: "mint",
    14: "required signer",
    16: "collateral return",
    19: "voter",
    20: "proposal",
}
# Shelley address header types (CDDL ``address``): base 0-3, pointer 4-5,
# enterprise 6-7, reward 14-15.
_SHELLEY_ADDRESS_TYPES = frozenset((*range(8), 14, 15))
# HFC disk era tags of the eras whose blocks are ``[header, bodies, witnesses,
# aux, invalid]``.
DISK_ERAS = {5: "Alonzo", 6: "Babbage", 7: "Conway"}


# --- raw CBOR heads -----------------------------------------------------------------


def _head(buf: bytes, pos: int) -> tuple[int, int | None, int]:
    """``(major type, argument or None if indefinite, offset after the head)``."""
    ib = buf[pos]
    major, ai = ib >> 5, ib & 0x1F
    if ai < 24:
        return major, ai, pos + 1
    if ai == 31:
        return major, None, pos + 1
    n = 1 << (ai - 24)
    return major, int.from_bytes(buf[pos + 1 : pos + 1 + n]), pos + 1 + n


def _skip(buf: bytes, pos: int) -> int:
    """Offset just past the item at ``pos``."""
    pending = [1]  # items left per open container; -1 = indefinite (until a break)
    while pending:
        if pending[-1] == 0:
            pending.pop()
            continue
        if pending[-1] < 0 and buf[pos] == 0xFF:
            pos += 1
            pending.pop()
            continue
        if pending[-1] > 0:
            pending[-1] -= 1
        major, arg, pos = _head(buf, pos)
        if major in (2, 3):
            if arg is None:
                pending.append(-1)
            else:
                pos += arg
        elif major == 4:
            pending.append(-1 if arg is None else arg)
        elif major == 5:
            pending.append(-1 if arg is None else 2 * arg)
        elif major == 6:
            pending.append(1)
    return pos


def _items(buf: bytes, pos: int, per: int = 1) -> tuple[list[int], int]:
    """Start offsets of a list's items (``per=2``: a map's keys and values) and its end."""
    if buf[pos : pos + 3] == b"\xd9\x01\x02":  # tag 258 (a set)
        pos += 3
    _, n, pos = _head(buf, pos)
    out: list[int] = []
    while (buf[pos] != 0xFF) if n is None else (len(out) < per * n):
        out.append(pos)
        pos = _skip(buf, pos)
    return out, pos + (n is None)


def _pairs(buf: bytes, pos: int) -> list[tuple[int, int]]:
    items, _ = _items(buf, pos, 2)
    return list(zip(items[::2], items[1::2], strict=True))


def _uint(buf: bytes, pos: int) -> int:
    major, arg, _ = _head(buf, pos)
    assert major == 0 and arg is not None
    return arg


def _bytes(buf: bytes, pos: int) -> bytes:
    major, n, start = _head(buf, pos)
    assert major == 2 and n is not None
    return buf[start : start + n]


def _slice(buf: bytes, pos: int) -> bytes:
    return buf[pos : _skip(buf, pos)]


# --- transactions -------------------------------------------------------------------


def _collect_hashes(buf: bytes, start: int, end: int, where: str, into: dict[bytes, str]) -> None:
    """Every 28-byte credential the item spells: bare, or inside an address."""
    pos = start
    while pos < end:
        major, arg, nxt = _head(buf, pos)
        if major == 2 and arg is not None:
            b = buf[nxt : nxt + arg]
            if len(b) == 28:
                into.setdefault(b, where)
            elif len(b) in (29, 57) and b[0] >> 4 in _SHELLEY_ADDRESS_TYPES:
                into.setdefault(b[1:29], where)
                if len(b) == 57:
                    into.setdefault(b[29:57], where)
            nxt += arg
        elif major == 3 and arg is not None:
            nxt += arg
        pos = nxt


def _output(buf: bytes, pos: int, tx: TxItems) -> None:
    if buf[pos] >> 5 == 4:  # legacy [address, value, ? datum hash]
        fields, _ = _items(buf, pos)
        if len(fields) == 3:
            tx.output_datum_hashes.append(_bytes(buf, fields[2]))
        return
    for k, v in _pairs(buf, pos):
        key = _uint(buf, k)
        if key == 2:
            tx.datum_options.append(_slice(buf, v))
        elif key == 3:
            major, t, inner = _head(buf, v)
            assert (major, t) == (6, 24)
            tx.script_refs.append(_bytes(buf, inner))


def tx_items(buf: bytes, body: int, witnesses: int) -> TxItems:
    """The items of the tx whose body and witness set start at the given offsets of ``buf``."""
    tx = TxItems()
    for k, v in _pairs(buf, body):
        key = _uint(buf, k)
        if key == 1:
            for o in _items(buf, v)[0]:
                _output(buf, o, tx)
        elif key == 16:
            _output(buf, v, tx)
        if key in _BODY_KEY_NAMES:
            _collect_hashes(buf, v, _skip(buf, v), _BODY_KEY_NAMES[key], tx.body_hashes)
    for k, v in _pairs(buf, witnesses):
        key = _uint(buf, k)
        if key == 1:
            tx.native_scripts += [_slice(buf, p) for p in _items(buf, v)[0]]
        elif key in _PLUTUS_KEYS:
            tx.plutus_scripts += [(_PLUTUS_KEYS[key], _slice(buf, p)) for p in _items(buf, v)[0]]
        elif key == 4:
            tx.datums += [_slice(buf, p) for p in _items(buf, v)[0]]
    return tx


def golden_tx_items(path: Path) -> TxItems:
    """The items of a cardano-ledger ``golden/tx.cbor`` (``[body, wits, valid, aux]``)."""
    buf = path.read_bytes()
    fields, _ = _items(buf, 0)
    assert len(fields) in (3, 4)
    return tx_items(buf, fields[0], fields[1])


def chunk_txs(immutable: Path, chunk: int) -> Iterator[tuple[str, str, TxItems]]:
    """``(chunk/block/tx id, era, items)`` of each Alonzo-to-Conway transaction of a chunk.

    Blocks are located through the secondary index (``Secondary.Entry``,
    ouroboros-consensus ImmutableDB/Impl/Index/Secondary.hs:60-104): 56 bytes
    per block, the block's offset in its first 8. Blocks of other eras are
    skipped.
    """
    data = (immutable / f"{chunk:05d}.chunk").read_bytes()
    sec = (immutable / f"{chunk:05d}.secondary").read_bytes()
    assert len(sec) % 56 == 0
    for b, i in enumerate(range(0, len(sec), 56)):
        off = int.from_bytes(sec[i : i + 8])
        if data[off] != 0x82 or data[off + 1] not in DISK_ERAS:
            continue
        era = DISK_ERAS[data[off + 1]]
        parts, _ = _items(data, off + 2)
        assert len(parts) == 5
        bodies, _ = _items(data, parts[1])
        wits, _ = _items(data, parts[2])
        assert len(bodies) == len(wits)
        for t, (body, w) in enumerate(zip(bodies, wits, strict=True)):
            yield f"{chunk}/{b}/{t}", era, tx_items(data, body, w)
