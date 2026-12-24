"""Synthetic Cardano disk blocks and a VolatileDB to put them in, for the
tests of the pre-M7 ChainDB (``vibe.cardano.storage.chaindb``).

The ChainDB stores what it is given in the Haskell-format VolatileDB
(:mod:`vibe.cardano.storage.volatile_db`), which decodes every block and
indexes it by the hash of its header bytes. A test block must therefore be a
real disk encoding: :func:`synth_block` builds
``[7, [header, tx_bodies, witnesses, auxiliary_data, invalid_txs]]`` with a
ten-field Babbage/Conway header body whose ``vrf_result`` carries the VRF
output the test chooses, so the ChainDB's tiebreak and nonce read it back
from the stored header exactly as they do for a block from the network.
These blocks are not valid for the ledger or for header validation.

Chains are built by passing the previous block's :attr:`SynthBlock.hash` as
``prev_hash``; ``None`` (or 32 zero bytes, the ChainDB's convention) makes
the first block of the chain, whose predecessor is genesis.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vibe.cardano.serialization import legacy_cbor
from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.volatile_db.cardano_codec import CardanoVolatileCodec
from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs, VolatileDBImpl, open_db
from vibe.cardano.storage.volatile_db.types import BlocksPerFile, mk_blocks_per_file
from vibe.cardano.testing.fakes.fs import SimHasFS

__all__ = [
    "ZERO_HASH",
    "SynthBlock",
    "add",
    "add_inline",
    "open_volatile_db",
    "synth_block",
    "synth_chain",
]

ZERO_HASH = b"\x00" * 32
"""The predecessor the ChainDB uses for the first block of a chain."""


def _bytes(n: int, *parts: object) -> bytes:
    seed = repr(parts).encode()
    out = b""
    i = 0
    while len(out) < n:
        out += hashlib.blake2b(seed + i.to_bytes(2), digest_size=64).digest()
        i += 1
    return out[:n]


@dataclass(frozen=True, slots=True)
class SynthBlock:
    """One synthetic block and what ``ChainDB.add_block`` takes for it.

    Attributes:
        hash: Blake2b-256 of the header bytes (the block's hash).
        slot: Its slot.
        block_no: Its block number.
        prev_hash: Its predecessor's hash, ``ZERO_HASH`` for the first block.
        raw: The disk encoding ``[7, block]``.
        raw_header: The header's bytes inside ``raw``.
        vrf_output: The 64-byte VRF output in the header's ``vrf_result``.
    """

    hash: bytes
    slot: int
    block_no: int
    prev_hash: bytes
    raw: bytes
    raw_header: bytes
    vrf_output: bytes

    @property
    def header_cbor(self) -> list[Any]:
        """The wrapped header the block-fetch path passes: ``[6, #6.24(header)]``."""
        return [6, legacy_cbor.CBORTag(24, self.raw_header)]

    def add_kwargs(self) -> dict[str, Any]:
        """The keyword arguments of ``ChainDB.add_block`` for this block."""
        return {
            "slot": self.slot,
            "block_hash": self.hash,
            "predecessor_hash": self.prev_hash,
            "block_number": self.block_no,
            "cbor_bytes": self.raw,
            "header_cbor": self.header_cbor,
            "vrf_output": self.vrf_output,
        }


def synth_block(
    slot: int,
    block_no: int,
    prev_hash: bytes | None,
    *,
    vrf_output: bytes | None = None,
    salt: bytes | int = b"",
    filler: int = 0,
) -> SynthBlock:
    """A Conway-shaped disk block at ``slot`` with ``block_no`` after ``prev_hash``.

    ``vrf_output`` defaults to 64 bytes derived from the other arguments;
    ``b""`` writes ``null`` in its place, a header with no usable VRF output.
    ``salt`` makes otherwise equal blocks (siblings at one slot) distinct;
    ``filler`` adds that many bytes to the transaction bodies.
    """
    prev = None if prev_hash is None or prev_hash == ZERO_HASH else prev_hash
    vrf = vrf_output if vrf_output is not None else _bytes(64, "vrf", slot, block_no, prev, salt)
    if len(vrf) not in (0, 64):
        raise ValueError(f"vrf_output must be 64 bytes (or empty), got {len(vrf)}")
    body = [
        block_no,
        slot,
        prev,
        _bytes(32, "issuer", salt),
        _bytes(32, "vrf_vkey", salt),
        [vrf or None, _bytes(80, "proof", slot, block_no, prev, salt)],
        filler,
        _bytes(32, "body", slot, block_no, salt),
        [_bytes(32, "hot", salt), 0, 0, _bytes(64, "sigma", salt)],
        [10, 0],
    ]
    header = [body, _bytes(448, "kes", slot, block_no, prev, salt)]
    raw = legacy_cbor.dumps([7, [header, [b"\x00" * filler] if filler else [], [], {}, []]])
    blk = decode_cardano_disk_block(raw)
    return SynthBlock(
        hash=blk.header.hash,
        slot=slot,
        block_no=block_no,
        prev_hash=prev if prev is not None else ZERO_HASH,
        raw=raw,
        raw_header=blk.header.raw,
        vrf_output=vrf,
    )


def synth_chain(
    count: int,
    *,
    start_slot: int = 1,
    start_block_no: int = 1,
    prev_hash: bytes | None = None,
    slot_step: int = 1,
    salt: bytes | int = b"",
) -> list[SynthBlock]:
    """``count`` chained blocks, one every ``slot_step`` slots from
    ``start_slot``, numbered from ``start_block_no``, after ``prev_hash``.
    """
    out: list[SynthBlock] = []
    prev = prev_hash
    for i in range(count):
        b = synth_block(start_slot + i * slot_step, start_block_no + i, prev, salt=salt)
        out.append(b)
        prev = b.hash
    return out


def add(chain_db: Any, blk: SynthBlock) -> Any:
    """``chain_db.add_block`` for ``blk`` (through the chain selection queue)."""
    return chain_db.add_block(**blk.add_kwargs())


def add_inline(chain_db: Any, blk: SynthBlock) -> Any:
    """``chain_db.add_block_inline`` for ``blk`` (on the caller's thread)."""
    return chain_db.add_block_inline(**blk.add_kwargs())


def open_volatile_db(
    directory: Path | None = None,
    *,
    max_blocks_per_file: int | BlocksPerFile | None = None,
    tracer: Callable[[Any], None] | None = None,
) -> VolatileDBImpl[Any, Any]:
    """The Haskell-format VolatileDB with the Cardano codec, in ``directory``
    on the real file system, or in memory (:class:`SimHasFS`) when ``None``.

    The integrity check accepts every block (``NoValidation`` never calls it).
    ``tracer`` receives the VolatileDB's trace events.
    """
    kwargs: dict[str, Any] = {}
    if tracer is not None:
        kwargs["tracer"] = tracer
    if max_blocks_per_file is not None:
        kwargs["max_blocks_per_file"] = (
            max_blocks_per_file
            if isinstance(max_blocks_per_file, BlocksPerFile)
            else mk_blocks_per_file(max_blocks_per_file)
        )
    has_fs: Any = SimHasFS() if directory is None else io_has_fs(MountPoint(str(directory)))
    return open_db(
        VolatileDbArgs(
            check_integrity=lambda _blk: True,
            codec=CardanoVolatileCodec(),
            has_fs=has_fs,
            **kwargs,
        )
    )
