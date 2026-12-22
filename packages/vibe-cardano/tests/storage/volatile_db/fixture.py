"""Shared access to the Haskell-written VolatileDB fixture and helpers to open
a VolatileDB over a directory.

``tests/fixtures/haskell-db/preview/volatile/blocks-6.dat`` is a file exactly
as a cardano-node 11.2.4 preview relay wrote it (see the README there).

:func:`independent_blocks` splits it into blocks with the minimal CBOR item
scanner of the ImmutableDB fixture helpers and decodes each block with
``cbor2``, so the expected values share no code with the module under test.
"""

from __future__ import annotations

import hashlib
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cbor2

from vibe.cardano.network.block import GENESIS_HASH, BlockHash, ChainHash
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.volatile_db.cardano_codec import CardanoVolatileCodec
from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs, VolatileDBImpl, open_db
from vibe.cardano.storage.volatile_db.types import (
    BlocksPerFile,
    BlockValidationPolicy,
    TraceEvent,
)

from ..immutable_db.haskell_db import cbor_skip

TESTS = Path(__file__).resolve().parents[2]
FIXTURE_DIR = TESTS / "fixtures/haskell-db/preview/volatile"
EXPECTED_NAME = "blocks-6.dat"
FIXTURE_FILE = FIXTURE_DIR / EXPECTED_NAME
FIXTURE_SIZE = 1_073_606
FIXTURE_SHA256 = "fd36ee4d01e8a36bd5d8856ea126fd1af871662a158cea87d9ff153476d23986"

CODEC = CardanoVolatileCodec()


def fixture_bytes() -> bytes:
    return FIXTURE_FILE.read_bytes()


@dataclass(frozen=True)
class ExpectedBlock:
    """One block of a ``blocks-N.dat`` file as decoded independently."""

    offset: int
    size: int
    hash: bytes
    slot: int
    block_no: int
    prev_hash: ChainHash
    header_offset: int
    header_size: int
    disk_tag: int


def independent_blocks(data: bytes) -> tuple[list[ExpectedBlock], int]:
    """The complete blocks at the front of ``data`` and the offset where the
    first incomplete or undecodable one starts (``len(data)`` if none).
    """
    out: list[ExpectedBlock] = []
    pos = 0
    while pos < len(data):
        try:
            end = cbor_skip(data, pos)
        except IndexError, KeyError:
            break
        if end > len(data):
            break
        try:
            tag, era_block = cbor2.loads(data[pos:end])
        except Exception:
            break
        header = cbor2.dumps(era_block[0])
        # [tag, [header, ...]]: 1 byte for the outer list head, 1 for the
        # tag, then the era block's list head (1 byte for <24 items).
        header_offset = 3
        assert data[pos + header_offset : pos + header_offset + len(header)] == header
        body = era_block[0][0]
        prev = GENESIS_HASH if body[2] is None else BlockHash(body[2])
        out.append(
            ExpectedBlock(
                offset=pos,
                size=end - pos,
                hash=hashlib.blake2b(header, digest_size=32).digest(),
                slot=body[1],
                block_no=body[0],
                prev_hash=prev,
                header_offset=header_offset,
                header_size=len(header),
                disk_tag=tag,
            )
        )
        pos = end
    return out, pos


def copy_fixture(dest: Path, name: str = "blocks-6.dat") -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / name
    shutil.copyfile(FIXTURE_FILE, target)
    target.chmod(0o644)
    return target


def accept_all(_blk: Any) -> bool:
    return True


def open_dir(
    directory: Path,
    *,
    check_integrity: Callable[[Any], bool] = accept_all,
    policy: BlockValidationPolicy = BlockValidationPolicy.NO_VALIDATION,
    max_blocks_per_file: BlocksPerFile | None = None,
    tracer: Callable[[TraceEvent], None] | None = None,
) -> VolatileDBImpl[Any, Any]:
    """Open a VolatileDB on ``directory`` with the real file system."""
    kwargs: dict[str, Any] = {}
    if max_blocks_per_file is not None:
        kwargs["max_blocks_per_file"] = max_blocks_per_file
    return open_db(
        VolatileDbArgs(
            check_integrity=check_integrity,
            codec=CODEC,
            has_fs=io_has_fs(MountPoint(str(directory))),
            tracer=tracer,
            validation_policy=policy,
            **kwargs,
        )
    )


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()
