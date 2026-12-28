"""Synthetic Conway-shaped disk blocks for tests that need many blocks.

``[7, [header, tx_bodies, witnesses, auxiliary_data, invalid_txs]]`` with a
real ten-field Babbage/Conway header body and a body Haskell's era decoder
reads, with filler bytes in one transaction's metadata to set the block size
(:func:`vibe.cardano.testing.chain_blocks.filler_body_items`). The VolatileDB
codec decodes the whole block, as ``decodeDisk`` does (VNODE-763); these
blocks are not valid for the ledger.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator

import cbor2

from vibe.cardano.storage.volatile_db.cardano_codec import (
    CardanoDiskBlock,
    decode_cardano_disk_block,
)
from vibe.cardano.testing.chain_blocks import filler_body_items


def _h(n: int, size: int, salt: bytes) -> bytes:
    out = b""
    i = 0
    while len(out) < size:
        out += hashlib.blake2b(salt + n.to_bytes(8) + i.to_bytes(2), digest_size=32).digest()
        i += 1
    return out[:size]


def synthetic_raw(
    slot: int, block_no: int, prev: bytes | None, filler: int = 0, salt: bytes = b""
) -> bytes:
    """The disk bytes of one synthetic Conway block."""
    body = [
        block_no,
        slot,
        prev,
        _h(slot, 32, b"issuer" + salt),
        _h(slot, 32, b"vrf" + salt),
        [_h(slot, 64, b"out" + salt), _h(slot, 80, b"proof" + salt)],
        filler,
        _h(slot, 32, b"bodyhash" + salt),
        [_h(slot, 32, b"hot" + salt), 0, 0, _h(slot, 64, b"sigma" + salt)],
        [10, 0],
    ]
    header = [body, _h(slot, 448, b"kes" + salt)]
    return cbor2.dumps([7, [header, *filler_body_items(filler)]])


def synthetic_block(
    slot: int, block_no: int, prev: bytes | None, filler: int = 0, salt: bytes = b""
) -> CardanoDiskBlock:
    return decode_cardano_disk_block(synthetic_raw(slot, block_no, prev, filler, salt))


def synthetic_chain(
    n: int, start_slot: int = 1, filler: int = 0, salt: bytes = b""
) -> Iterator[CardanoDiskBlock]:
    """``n`` chained blocks, one every other slot from ``start_slot``,
    generated lazily so the caller never holds them all.
    """
    prev: bytes | None = None
    for i in range(n):
        blk = synthetic_block(start_slot + 2 * i, i, prev, filler, salt)
        prev = blk.header.hash
        yield blk
