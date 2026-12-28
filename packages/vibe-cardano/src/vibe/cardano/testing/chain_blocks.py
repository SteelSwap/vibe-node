"""Synthetic Cardano disk blocks and the ImmutableDB and VolatileDB to put
them in, for the tests of the pre-M7 ChainDB (``vibe.cardano.storage.chaindb``).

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

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.block import ORIGIN
from vibe.cardano.serialization import legacy_cbor
from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block
from vibe.cardano.storage.fs.api import AllowExisting, MountPoint, mk_fs_path
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.immutable_db.api import BlockComponent
from vibe.cardano.storage.immutable_db.cardano_codec import CardanoImmutableCodec
from vibe.cardano.storage.immutable_db.chunks import simple_chunk_info
from vibe.cardano.storage.immutable_db.impl import (
    DEFAULT_CACHE_CONFIG,
    ImmutableDbArgs,
    ImmutableDBImpl,
    integrity_unavailable,
)
from vibe.cardano.storage.immutable_db.impl import open_db as open_imm_db
from vibe.cardano.storage.immutable_db.index import cached_index
from vibe.cardano.storage.immutable_db.state import DbOpen, ImmutableDBEnv, mk_open_state
from vibe.cardano.storage.immutable_db.types import ValidationPolicy
from vibe.cardano.storage.immutable_db.util import db_files_on_disk
from vibe.cardano.storage.volatile_db.cardano_codec import CardanoVolatileCodec
from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs, VolatileDBImpl, open_db
from vibe.cardano.storage.volatile_db.types import BlocksPerFile, mk_blocks_per_file
from vibe.cardano.testing.fakes.fs import SimHasFS

__all__ = [
    "ZERO_HASH",
    "SynthBlock",
    "add",
    "add_inline",
    "immutable_raw_block",
    "open_immutable_db",
    "open_volatile_db",
    "filler_body_items",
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


def filler_body_items(filler: int) -> list[Any]:
    """The four body items of a Conway block that Haskell's era decoder reads,
    with about ``filler`` bytes in them: ``[tx_bodies, witnesses, auxiliary_data,
    invalid_txs]``.

    With ``filler`` 0 the block has no transactions. Otherwise it has one
    minimal transaction body (one input, no outputs, fee 0) whose metadata
    (label 0) is a list of byte strings of at most 64 bytes holding the
    filler, so the block decodes as the stores now decode it: in full, by
    ``decodeDiskHfcBlock`` (VNODE-763). It is not valid for the ledger, and
    the header's body hash does not match it.
    """
    if not filler:
        return [[], [], {}, []]
    chunks = [b"\x00" * 64] * (filler // 64)
    if filler % 64:
        chunks.append(b"\x00" * (filler % 64))
    tx = {0: [[b"\x00" * 32, 0]], 1: [], 2: 0}
    return [[tx], [{}], {0: {0: chunks}}, []]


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
    ``b""`` writes an empty output, a header with no usable VRF output that
    Haskell's decoder still reads (``OutputVRF`` is any byte string).
    ``salt`` makes otherwise equal blocks (siblings at one slot) distinct;
    ``filler`` adds about that many bytes to the body
    (:func:`filler_body_items`).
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
        [vrf, _bytes(80, "proof", slot, block_no, prev, salt)],
        filler,
        _bytes(32, "body", slot, block_no, salt),
        [_bytes(32, "hot", salt), 0, 0, _bytes(64, "sigma", salt)],
        [10, 0],
    ]
    header = [body, _bytes(448, "kes", slot, block_no, prev, salt)]
    raw = legacy_cbor.dumps([7, [header, *filler_body_items(filler)]])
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


def open_immutable_db(
    directory: Path | None = None,
    *,
    chunk_size: int = 100,
    first_chunk: int | None = None,
    validation_policy: ValidationPolicy = ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK,
    tracer: Callable[[Any], None] | None = None,
) -> ImmutableDBImpl[Any, Any]:
    """The Haskell-format ImmutableDB with the Cardano codec, opened (and
    validated) in ``directory`` on the real file system, or in memory
    (:class:`SimHasFS`) when ``None``.

    Chunks of ``chunk_size`` slots (``simpleChunkInfo``; a node uses 10·k),
    the default fail-closed integrity check (validation keeps the blocks
    whose CRC matches) and no cache-expiry thread.

    ``first_chunk``: when the directory holds no chunk file yet, start the
    empty DB writing chunk ``first_chunk`` instead of chunk 0, as
    ``validateAndReopen``'s last step does for a tip in that chunk
    (Impl/Validation.hs:96-123), without validation. A test that appends
    preview blocks (slot 131 million, chunk 30380) to an empty DB then does
    not create the 30,380 empty chunk triples before them, which the first
    append would write (``startNewChunk`` per skipped chunk, Impl.hs:533-539)
    and which a real, Mithril-restored database already has. Once the
    directory holds a chunk file, the DB is opened with :func:`open_db` and
    validated as usual.
    """
    has_fs: Any = SimHasFS() if directory is None else io_has_fs(MountPoint(str(directory)))
    chunk_info = simple_chunk_info(chunk_size)
    codec = CardanoImmutableCodec()
    if first_chunk is not None:
        has_fs.create_directory_if_missing(True, mk_fs_path([]))
        chunk_files, _, _ = db_files_on_disk(has_fs.list_directory(mk_fs_path([])))
        if not chunk_files:
            index = cached_index(has_fs, None, DEFAULT_CACHE_CONFIG, chunk_info, first_chunk)
            ost = mk_open_state(has_fs, index, first_chunk, ORIGIN, AllowExisting.MUST_BE_NEW)
            return ImmutableDBImpl(
                ImmutableDBEnv(
                    has_fs=has_fs,
                    internal_state=DbOpen(ost),
                    check_integrity=integrity_unavailable,
                    chunk_info=chunk_info,
                    tracer=tracer,
                    cache_config=DEFAULT_CACHE_CONFIG,
                    codec_config=codec,
                )
            )
    return open_imm_db(
        ImmutableDbArgs(
            has_fs=has_fs,
            chunk_info=chunk_info,
            codec_config=codec,
            tracer=tracer,
            validation_policy=validation_policy,
            spawn=None,
        )
    )


def immutable_raw_block(immutable_db: Any, slot: int, block_hash: bytes) -> bytes | None:
    """The bytes of the ImmutableDB block at ``(slot, block_hash)``, or ``None``."""
    got = immutable_db.get_block_component(
        BlockComponent.GET_RAW_BLOCK, RealPoint(slot, block_hash)
    )
    return got if isinstance(got, bytes) else None
