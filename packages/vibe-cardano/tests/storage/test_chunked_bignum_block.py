"""VNODE-763 (M7.2.7b): a block whose Plutus datum holds a bignum over a chunked
byte string is a valid block for the ImmutableDB, the VolatileDB and ChainDB.

plutus-core's ``encodeInteger`` writes every integer longer than 64 bytes as
tag 2 or 3 over an indefinite byte string of 64-byte chunks (plutus-core
``PlutusCore/Data.hs:145-198``); its ``decodeData`` reads it back. cborg's
``decodeTerm`` refuses that form ("expected integer", checked with the pinned
ledger oracle: ``decode_primitive("term", ...)`` on ``c25f4101ff`` at versions
2, 7 and 9, and on this block's era payload at its byte 1828). Haskell never
runs ``decodeTerm`` over a stored block: ``decodeDiskHfcBlock``
(ouroboros-consensus-cardano ``Ouroboros/Consensus/Cardano/Node.hs:181-207``)
runs the era's own decoder. Before this fix the storage disk adapter skipped
the block body with a ``decodeTerm``-style skip, so the m7.int.c1 check's
``ValidateAllChunks`` truncated preview at this block, which db-analyser
11.2.4 ``validate-all-blocks`` accepts.

The fixture is preview chunk ``01850`` as the Haskell node wrote it
(``tests/fixtures/haskell-db/preview/immutable-01850/README.md``).
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.term import decode_term
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.immutable_db import secondary
from vibe.cardano.storage.immutable_db.api import BlockComponent
from vibe.cardano.storage.immutable_db.cardano_codec import CardanoImmutableCodec
from vibe.cardano.storage.immutable_db.parser import parse_chunk_file
from vibe.cardano.storage.immutable_db.types import Block
from vibe.cardano.storage.immutable_db.util import fs_path_chunk_file
from vibe.cardano.storage.volatile_db.cardano_codec import (
    CardanoVolatileCodec,
    cardano_check_integrity,
)
from vibe.cardano.storage.volatile_db.types import BlockValidationPolicy

from .volatile_db.fixture import open_dir

pytestmark = pytest.mark.golden

TESTS = Path(__file__).resolve().parents[1]
FIXTURE_DIR = TESTS / "fixtures/haskell-db/preview/immutable-01850"
CHUNK = 1850

#: Block 126 of the chunk: the one with the chunked bignum (README).
BIG_INDEX = 126
BIG_HASH = bytes.fromhex("89340fd7f80d2224b020495a8f34c88985e196e9a34159832c8c110de4d5a416")
BIG_SLOT = 7995211
BIG_OFFSET = 747928
BIG_SIZE = 4476
#: The bignum's tag, inside the disk bytes of the block: ``c2 5f`` (tag 2, then
#: an indefinite byte string).
BIG_AT = 1830

#: Preview's ``slotsPerKESPeriod`` (shelley-genesis.json).
SPKP = 129600


def _readme_sha256() -> dict[str, str]:
    out: dict[str, str] = {}
    for line in (FIXTURE_DIR / "README.md").read_text().splitlines():
        parts = line.split()
        if len(parts) == 2 and len(parts[0]) == 64 and "." in parts[1]:
            out[parts[1]] = parts[0]
    return out


def _entries() -> list[secondary.Entry]:
    """Haskell's secondary entries, read field by field (not by the module under test)."""
    data = (FIXTURE_DIR / f"{CHUNK:05d}.secondary").read_bytes()
    assert len(data) % 56 == 0
    return [
        secondary.Entry(
            block_offset=int.from_bytes(data[i : i + 8]),
            header_offset=int.from_bytes(data[i + 8 : i + 10]),
            header_size=int.from_bytes(data[i + 10 : i + 12]),
            checksum=int.from_bytes(data[i + 12 : i + 16]),
            header_hash=data[i + 16 : i + 48],
            block_or_ebb=Block(int.from_bytes(data[i + 48 : i + 56])),
        )
        for i in range(0, len(data), 56)
    ]


CHUNK_BYTES = (FIXTURE_DIR / f"{CHUNK:05d}.chunk").read_bytes()
ENTRIES = _entries()
BIG = CHUNK_BYTES[BIG_OFFSET : BIG_OFFSET + BIG_SIZE]


def test_fixture_is_haskells() -> None:
    listed = _readme_sha256()
    on_disk = {p.name for p in FIXTURE_DIR.iterdir() if p.suffix != ".md"}
    assert set(listed) == on_disk == {f"01850.{e}" for e in ("chunk", "primary", "secondary")}
    for name, digest in listed.items():
        assert hashlib.sha256((FIXTURE_DIR / name).read_bytes()).hexdigest() == digest, name


def test_the_fixture_block_is_the_chunked_bignum() -> None:
    """Haskell's entry for block 126, and the bytes that make it the case:
    every block of the chunk is Babbage (disk tag 6).
    """
    e = ENTRIES[BIG_INDEX]
    assert (e.block_offset, e.header_hash, e.block_or_ebb) == (
        BIG_OFFSET,
        BIG_HASH,
        Block(BIG_SLOT),
    )
    assert ENTRIES[BIG_INDEX + 1].block_offset - BIG_OFFSET == BIG_SIZE
    assert BIG[BIG_AT : BIG_AT + 2] == bytes.fromhex("c25f")
    assert {CHUNK_BYTES[x.block_offset + 1] for x in ENTRIES} == {6}
    assert len(ENTRIES) == 170


def test_decode_term_refuses_it_as_cborg_does() -> None:
    """The reason a ``decodeTerm`` skip is not the stored-block decoder: cborg's
    ``decodeTerm`` refuses this block ("expected integer" at the bignum), and
    so does vibe's, which is cborg's.
    """
    from vibe.cardano.binary.decoding import DecoderErrorDeserialiseFailure

    with pytest.raises(DecoderErrorDeserialiseFailure) as e:
        decode_full(Version(7), "Term", lambda d: decode_term(d), BIG[2:])
    assert (e.value.offset, e.value.message) == (BIG_AT - 2, "expected integer")


@pytest.mark.parametrize("codec_cls", [CardanoImmutableCodec, CardanoVolatileCodec])
def test_the_store_codecs_decode_it(codec_cls: type) -> None:
    """``decodeDisk``: both stores' codecs give the block, with Haskell's header hash and slot."""
    blk = codec_cls().decode_disk(BIG)
    assert blk.raw == BIG
    assert bytes(blk.header.hash) == BIG_HASH
    assert blk.get_header_fields().slot == BIG_SLOT


def test_validate_all_chunks_keeps_the_whole_chunk(tmp_path: Path) -> None:
    """``parseChunkFile`` over Haskell's chunk, with the integrity check that
    rejects everything, so the CRCs must decide: every block parses, every
    entry is Haskell's, no error (db-analyser 11.2.4 ``validate-all-blocks``
    accepts the chunk; the c1 check truncated it at block 126).
    """
    for name in ("chunk", "primary", "secondary"):
        (tmp_path / f"01850.{name}").write_bytes((FIXTURE_DIR / f"01850.{name}").read_bytes())
    parsed, err = parse_chunk_file(
        CardanoImmutableCodec(),
        io_has_fs(MountPoint(str(tmp_path))),
        lambda _b: False,
        fs_path_chunk_file(CHUNK),
        [e.checksum for e in ENTRIES],
    )
    assert err is None
    assert [s.entry for s, _ in parsed] == ENTRIES


def test_a_received_block_is_put_and_read_back(tmp_path: Path) -> None:
    """A block that arrives with the chunked bignum: decoded as received, put
    in the VolatileDB, read back, and kept by a ``ValidateAll`` reopen with the
    real integrity check (Haskell adopted it, so its ``verifyBlockIntegrity``
    is true).
    """
    blk = CardanoVolatileCodec().decode_disk(BIG)
    db = open_dir(tmp_path)
    key = blk.header.hash
    db.put_block(blk)
    assert db.get_block_component(BlockComponent.GET_RAW_BLOCK, key) == BIG
    db.close_db()
    events: list[object] = []
    db = open_dir(
        tmp_path,
        check_integrity=cardano_check_integrity(SPKP),
        policy=BlockValidationPolicy.VALIDATE_ALL,
        tracer=events.append,
    )
    assert events == []
    assert db.get_block_component(BlockComponent.GET_RAW_BLOCK, key) == BIG
    assert db.get_block_component(BlockComponent.GET_VERIFIED_BLOCK, key) is not None
    db.close_db()
