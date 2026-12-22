"""Shared access to the Haskell-written ImmutableDB fixtures and goldens.

* ``tests/fixtures/haskell-db/preview/immutable``: preview chunk triples (see
  the README there for their origin and SHA-256 list).
* ``vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk``:
  Haskell's golden disk blocks (``Block_*``) and header hashes
  (``HeaderHash_*``).

Plus a minimal CBOR reader (item boundaries and unsigned/bytes heads only),
enough to find a header's extent and read a Shelley-era header body's block
number, slot and previous hash. It deliberately shares no code with the
implementation under test.
"""

from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass
from pathlib import Path

from vibe.cardano.storage.immutable_db import secondary
from vibe.cardano.storage.immutable_db.chunks import cardano_chunk_info
from vibe.cardano.storage.immutable_db.types import Block

TESTS = Path(__file__).resolve().parents[2]
REPO = TESTS.parents[2]
FIXTURE_DIR = TESTS / "fixtures/haskell-db/preview/immutable"
GOLDEN_DISK = REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"

PREVIEW_K = 432
"""Preview's security parameter (Byron and Shelley genesis)."""

PREVIEW_CHUNK_INFO = cardano_chunk_info(PREVIEW_K)

CHUNKS = (0, 1, 30380, 30381, 30382)
"""Every fixture chunk."""

CONSECUTIVE_RUNS = ((0, 1), (30380, 30381, 30382))
"""Runs of fixture chunks with no chunk between them (chain-linked)."""


def fixture_path(chunk: int, ext: str) -> Path:
    return FIXTURE_DIR / f"{chunk:05d}.{ext}"


def fixture_bytes(chunk: int, ext: str) -> bytes:
    return fixture_path(chunk, ext).read_bytes()


def readme_sha256() -> dict[str, str]:
    """The SHA-256 list in the fixture README."""
    out: dict[str, str] = {}
    for line in (FIXTURE_DIR / "README.md").read_text().splitlines():
        parts = line.split()
        if len(parts) == 2 and len(parts[0]) == 64 and "." in parts[1]:
            out[parts[1]] = parts[0]
    return out


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def copy_fixtures(dest: Path, chunks: tuple[int, ...] = CHUNKS) -> Path:
    """Copy the fixture triples of ``chunks`` into ``dest`` (for tests that write)."""
    dest.mkdir(parents=True, exist_ok=True)
    for chunk in chunks:
        for ext in ("chunk", "primary", "secondary"):
            shutil.copyfile(fixture_path(chunk, ext), dest / f"{chunk:05d}.{ext}")
    return dest


def entries_of(chunk: int) -> list[secondary.Entry]:
    """Every secondary entry of a fixture chunk, decoded field by field with
    ``int.from_bytes`` (independently of the module under test).
    """
    data = fixture_bytes(chunk, "secondary")
    assert len(data) % 56 == 0
    out = []
    for i in range(0, len(data), 56):
        e = data[i : i + 56]
        out.append(
            secondary.Entry(
                block_offset=int.from_bytes(e[0:8]),
                header_offset=int.from_bytes(e[8:10]),
                header_size=int.from_bytes(e[10:12]),
                checksum=int.from_bytes(e[12:16]),
                header_hash=e[16:48],
                # Preview has no EBBs: every entry is a regular block.
                block_or_ebb=Block(int.from_bytes(e[48:56])),
            )
        )
    return out


# ---------------------------------------------------------------------------
# Minimal CBOR reading
# ---------------------------------------------------------------------------


def cbor_head(b: bytes, i: int) -> tuple[int, int | None, int]:
    """``(major type, argument, next offset)``; argument ``None`` for indefinite."""
    ib = b[i]
    major, ai = ib >> 5, ib & 0x1F
    i += 1
    if ai < 24:
        return major, ai, i
    if ai == 31:
        return major, None, i
    n = {24: 1, 25: 2, 26: 4, 27: 8}[ai]
    return major, int.from_bytes(b[i : i + n]), i + n


def cbor_skip(b: bytes, i: int) -> int:
    """The offset just past the CBOR item starting at ``i``."""
    major, arg, i = cbor_head(b, i)
    if arg is None:  # indefinite length: items until the break byte
        while b[i] != 0xFF:
            i = cbor_skip(b, i)
        return i + 1
    if major in (0, 1, 7):
        return i
    if major in (2, 3):
        return i + arg
    if major == 4:
        for _ in range(arg):
            i = cbor_skip(b, i)
        return i
    if major == 5:
        for _ in range(2 * arg):
            i = cbor_skip(b, i)
        return i
    return cbor_skip(b, i)  # major 6: a tag and its item


@dataclass(frozen=True)
class HeaderFields:
    block_no: int
    slot: int
    prev_hash: bytes | None


def shelley_header_fields(header: bytes) -> HeaderFields:
    """Block number, slot and previous hash of a Shelley-era header
    ``[header_body, signature]`` (all eras put them first in the body).
    """
    major, n, i = cbor_head(header, 0)
    assert (major, n) == (4, 2), "header is [body, signature]"
    major, _, i = cbor_head(header, i)
    assert major == 4, "header body is a list"
    _, block_no, i = cbor_head(header, i)
    _, slot, i = cbor_head(header, i)
    major, arg, j = cbor_head(header, i)
    prev = None if (major, arg) == (7, 22) else header[j : j + arg]
    assert block_no is not None and slot is not None
    return HeaderFields(block_no, slot, prev)
