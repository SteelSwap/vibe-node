"""Crash and corruption corpus over the Haskell-written file.

Each case derives a damaged copy of ``blocks-6.dat`` in a temporary
directory and opens it. The expected outcome is computed from the
independent block boundaries (:func:`.fixture.independent_blocks`) and the
rules of ``parseBlockFile``/``withStreamIncrementalOffsets``
(Impl/Parser.hs:48-107, Util/CBOR.hs:245-308) and ``mkOpenStateHelper``
(Impl/State.hs:352-450):

* a file cut at a block boundary parses cleanly, with no truncation;
* a file cut inside a block (a torn last block, ``DropLastBytes``) is
  truncated to the start of that block, traced as ``Truncate (BlockReadErr
  (ReadFailed _))``;
* a byte that makes a block undecodable truncates at that block and drops
  everything after it;
* a byte flipped inside the KES signature still decodes: ``NoValidation``
  keeps the block (under its new hash), ``ValidateAll`` with the Cardano
  integrity check (:func:`~vibe.cardano.storage.volatile_db.cardano_codec.cardano_check_integrity`)
  truncates at it with ``BlockCorruptedErr``;
* a block already seen earlier truncates at the duplicate with
  ``DuplicatedBlock``, within one file or across files;
* trailing bytes that do not decode as a block are truncated.

Both policies behave alike unless the integrity check is involved. The
same corpus is what the corruption differential against the 11.2.4 node
(``test_haskell_reverse_oracle.py``) will compare.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from vibe.cardano.storage.fs.api import mk_fs_path
from vibe.cardano.storage.volatile_db.cardano_codec import cardano_check_integrity
from vibe.cardano.storage.volatile_db.types import (
    BlockCorruptedErr,
    BlockReadErr,
    BlockValidationPolicy,
    DuplicatedBlock,
    InvalidFileNames,
    ReadFailed,
    Truncate,
)

from .fixture import EXPECTED_NAME, fixture_bytes, independent_blocks, open_dir
from .synthetic_block import synthetic_block

pytestmark = pytest.mark.golden

DATA = fixture_bytes()
EXPECTED, _ = independent_blocks(DATA)
BOUNDARIES = [0] + [b.offset + b.size for b in EXPECTED]
ORIGINAL_HASHES = frozenset(b.hash for b in EXPECTED)
PATH = mk_fs_path([EXPECTED_NAME])
PREVIEW_SLOTS_PER_KES_PERIOD = 129600
"""Preview's ``slotsPerKESPeriod`` (shelley-genesis.json)."""

SLICES = 8


def _slice(seq: list, k: int) -> list:
    return seq[k::SLICES]


def _open(tmp: Path, data: bytes, policy: BlockValidationPolicy, check=None):
    tmp.mkdir(parents=True, exist_ok=True)
    (tmp / EXPECTED_NAME).write_bytes(data)
    events: list[object] = []
    kwargs = {} if check is None else {"check_integrity": check}
    db = open_dir(tmp, policy=policy, tracer=events.append, **kwargs)
    return db, events, (tmp / EXPECTED_NAME).read_bytes()


def _hashes(db) -> set[bytes]:
    return set(db._env.state.rev_map)


@pytest.mark.parametrize("k", range(SLICES))
@pytest.mark.parametrize("policy", list(BlockValidationPolicy))
def test_cut_at_every_boundary(tmp_path: Path, k: int, policy: BlockValidationPolicy) -> None:
    for i in _slice(list(range(len(BOUNDARIES))), k):
        cut = BOUNDARIES[i]
        db, events, after = _open(tmp_path / str(i), DATA[:cut], policy)
        assert events == [], i
        assert after == DATA[:cut]
        assert _hashes(db) == {b.hash for b in EXPECTED[:i]}
        assert db._env.state.write_offset == cut
        db.close_db()


@pytest.mark.parametrize("k", range(SLICES))
@pytest.mark.parametrize("where", ["first-byte", "middle", "last-byte"])
def test_cut_inside_every_block(tmp_path: Path, k: int, where: str) -> None:
    """A torn last block: cut 1 byte in, halfway, or 1 byte short."""
    for i in _slice(list(range(len(EXPECTED))), k):
        b = EXPECTED[i]
        cut = {"first-byte": 1, "middle": b.size // 2, "last-byte": b.size - 1}[where]
        db, events, after = _open(
            tmp_path / str(i), DATA[: b.offset + cut], BlockValidationPolicy.NO_VALIDATION
        )
        assert len(events) == 1, i
        (ev,) = events
        assert isinstance(ev, Truncate) and ev.path == PATH and ev.offset == b.offset
        assert isinstance(ev.error, BlockReadErr) and isinstance(ev.error.error, ReadFailed)
        assert after == DATA[: b.offset]
        assert _hashes(db) == {x.hash for x in EXPECTED[:i]}
        assert db._env.state.write_offset == b.offset
        db.close_db()


@pytest.mark.parametrize("k", range(SLICES))
def test_undecodable_block_truncates_the_rest(tmp_path: Path, k: int) -> None:
    """The block's list head replaced by a CBOR break byte (0xff), which no
    decoder accepts as the start of an item.
    """
    for i in _slice(list(range(len(EXPECTED))), k):
        b = EXPECTED[i]
        data = DATA[: b.offset] + b"\xff" + DATA[b.offset + 1 :]
        db, events, after = _open(tmp_path / str(i), data, BlockValidationPolicy.NO_VALIDATION)
        assert [type(e) for e in events] == [Truncate]
        assert events[0].offset == b.offset
        assert after == DATA[: b.offset]
        assert _hashes(db) == {x.hash for x in EXPECTED[:i]}
        db.close_db()


@pytest.mark.parametrize("tag", [0x00, 0x01])
@pytest.mark.parametrize("i", [0, 5, 386, 773])
def test_byron_tag_on_a_conway_block_truncates(tmp_path: Path, tag: int, i: int) -> None:
    """The disk tag byte set to Byron's 0 (boundary) or 1 (regular). Haskell
    runs the Byron decoder (Cardano/Node.hs:194-196), whose ``enforceSize
    "BoundaryBlock" 3`` / ``enforceSize "Block" 3`` (Byron Block.hs:486, 329)
    fails on the 5-item Conway era block: ``ReadFailed`` carrying the size
    mismatch (raised through ``cborError``, so it surfaces as the
    deserialise failure of the whole block), truncating at that block.
    """
    b = EXPECTED[i]
    data = DATA[: b.offset + 1] + bytes([tag]) + DATA[b.offset + 2 :]
    db, events, after = _open(tmp_path, data, BlockValidationPolicy.NO_VALIDATION)
    assert len(events) == 1
    (ev,) = events
    assert isinstance(ev, Truncate) and ev.path == PATH and ev.offset == b.offset
    assert isinstance(ev.error, BlockReadErr) and isinstance(ev.error.error, ReadFailed)
    label = "BoundaryBlock" if tag == 0 else "Block"
    err = ev.error.error.error
    assert err.message == f"Size mismatch when decoding {label}.\nExpected 3, but found 5."
    assert after == DATA[: b.offset]
    assert _hashes(db) == {x.hash for x in EXPECTED[:i]}
    db.close_db()


@pytest.mark.parametrize("tag", [0x00, 0x01])
def test_byron_shaped_block_is_not_implemented(tmp_path: Path, tag: int) -> None:
    """A 3-item list behind a Byron tag may be a real Byron block, which needs
    the Byron decoder (M7.1.7): opening stops instead of guessing.
    """
    with pytest.raises(NotImplementedError, match="Byron"):
        _open(
            tmp_path,
            bytes([0x82, tag, 0x83, 0x80, 0x80, 0x80]),
            BlockValidationPolicy.NO_VALIDATION,
        )


def _flip_signature_byte(i: int) -> tuple[bytes, bytes]:
    """Flip the last byte of block ``i``'s header (inside the KES signature
    byte string): the file still decodes, the block gets another hash.
    """
    b = EXPECTED[i]
    pos = b.offset + b.header_offset + b.header_size - 1
    data = DATA[:pos] + bytes([DATA[pos] ^ 0x01]) + DATA[pos + 1 :]
    header = data[b.offset + b.header_offset : b.offset + b.header_offset + b.header_size]
    return data, hashlib.blake2b(header, digest_size=32).digest()


@pytest.mark.parametrize("i", [0, 1, 386, 772, 773])
def test_flipped_signature_byte(tmp_path: Path, i: int) -> None:
    data, new_hash = _flip_signature_byte(i)
    b = EXPECTED[i]

    # NoValidation: nothing checks the signature, the block stays.
    db, events, after = _open(tmp_path / "nv", data, BlockValidationPolicy.NO_VALIDATION)
    assert events == [] and after == data
    assert _hashes(db) == (ORIGINAL_HASHES - {b.hash}) | {new_hash}
    db.close_db()

    # ValidateAll: the Cardano integrity check (verifyBlockIntegrity, whose
    # KES signature check fails on the changed byte) stops the parse there
    # (BlockCorruptedErr, Parser.hs:102-107).
    db, events, after = _open(
        tmp_path / "va",
        data,
        BlockValidationPolicy.VALIDATE_ALL,
        check=cardano_check_integrity(PREVIEW_SLOTS_PER_KES_PERIOD),
    )
    assert events == [Truncate(BlockCorruptedErr(new_hash), PATH, b.offset)]
    assert after == DATA[: b.offset]
    assert _hashes(db) == {x.hash for x in EXPECTED[:i]}
    db.close_db()


@pytest.mark.parametrize("dup", [0, 500, 773])
def test_duplicate_in_the_same_file(tmp_path: Path, dup: int) -> None:
    b = EXPECTED[dup]
    data = DATA + DATA[b.offset : b.offset + b.size] + DATA[: EXPECTED[1].offset]
    db, events, after = _open(tmp_path, data, BlockValidationPolicy.NO_VALIDATION)
    assert events == [Truncate(DuplicatedBlock(b.hash, PATH, PATH), PATH, len(DATA))]
    assert after == DATA
    assert _hashes(db) == ORIGINAL_HASHES
    db.close_db()


def test_duplicate_across_files(tmp_path: Path) -> None:
    """``blocks-7.dat`` repeats the first blocks of ``blocks-6.dat``: file 7
    (parsed after file 6) is truncated at its first block, and becomes the
    file to append to.
    """
    (tmp_path / "blocks-6.dat").write_bytes(DATA)
    new = synthetic_block(EXPECTED[-1].slot + 1, EXPECTED[-1].block_no + 1, EXPECTED[-1].hash)
    (tmp_path / "blocks-7.dat").write_bytes(DATA[: EXPECTED[3].offset] + new.raw)
    events: list[object] = []
    db = open_dir(tmp_path, tracer=events.append)
    seven = mk_fs_path(["blocks-7.dat"])
    assert events == [Truncate(DuplicatedBlock(EXPECTED[0].hash, PATH, seven), seven, 0)]
    assert (tmp_path / "blocks-7.dat").read_bytes() == b""
    assert (tmp_path / "blocks-6.dat").read_bytes() == DATA
    st = db._env.state
    assert (st.write_id, st.write_offset) == (7, 0)
    assert _hashes(db) == ORIGINAL_HASHES
    db.close_db()


@pytest.mark.parametrize("tail", [b"\x00", b"\x00" * 7, b"\xff", b"\x82\x07", b"\x80", DATA[:100]])
def test_trailing_garbage(tmp_path: Path, tail: bytes) -> None:
    """Bytes after the last block that are not a block: a complete CBOR item
    that is not ``[tag, block]`` (``0x00``, ``0x80``), an invalid item, or a
    torn one; all truncated at the end of the last good block.
    """
    db, events, after = _open(tmp_path, DATA + tail, BlockValidationPolicy.NO_VALIDATION)
    assert len(events) == 1 and isinstance(events[0], Truncate)
    assert events[0].offset == len(DATA)
    assert isinstance(events[0].error, BlockReadErr)
    assert after == DATA
    assert _hashes(db) == ORIGINAL_HASHES
    db.close_db()


def test_other_files_are_ignored_and_traced(tmp_path: Path) -> None:
    (tmp_path / "blocks-6.dat").write_bytes(DATA)
    (tmp_path / "notes.txt").write_bytes(b"\xff\xff")
    (tmp_path / "blocks-x.dat").write_bytes(b"\xff\xff")
    events: list[object] = []
    db = open_dir(tmp_path, tracer=events.append)
    assert events == [InvalidFileNames((mk_fs_path(["blocks-x.dat"]), mk_fs_path(["notes.txt"])))]
    assert (tmp_path / "notes.txt").read_bytes() == b"\xff\xff"
    assert _hashes(db) == ORIGINAL_HASHES
    db.close_db()


def test_highest_file_id_is_appended_to(tmp_path: Path) -> None:
    """Ids order numerically (``blocks-20.dat`` < ``blocks-100.dat``); the
    highest is the current file when not full, even if empty.
    """
    (tmp_path / "blocks-20.dat").write_bytes(DATA[: EXPECTED[10].offset])
    (tmp_path / "blocks-100.dat").write_bytes(b"")
    db = open_dir(tmp_path)
    st = db._env.state
    assert (st.write_id, st.write_offset) == (100, 0)
    db.close_db()
