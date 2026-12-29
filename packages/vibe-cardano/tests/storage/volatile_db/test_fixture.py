"""Opening a Haskell-written ``blocks-N.dat`` (cardano-node 11.2.4, preview).

Every block the parser finds must match an independent decode of the bytes
(:func:`.fixture.independent_blocks`: a minimal CBOR item scanner plus
``cbor2``): hash, slot, block number, previous hash, header offset and size,
block offset and size. The parse must follow ``Impl/Parser.hs``: contiguous
blocks from offset 0 to the end of the file, nothing truncated, nothing
traced, and the file left as it was.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

import cbor2
import pytest

from vibe.cardano.network.block import MaxSlotNo
from vibe.cardano.storage.fs.api import MountPoint, mk_fs_path
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.immutable_db.api import BlockComponent
from vibe.cardano.storage.volatile_db.cardano_codec import (
    CardanoNestedCtxt,
    cardano_check_integrity,
)
from vibe.cardano.storage.volatile_db.parser import parse_block_file
from vibe.cardano.storage.volatile_db.types import BlockValidationPolicy

from .fixture import (
    CODEC,
    EXPECTED_NAME,
    FIXTURE_DIR,
    FIXTURE_FILE,
    FIXTURE_SHA256,
    FIXTURE_SIZE,
    accept_all,
    copy_fixture,
    fixture_bytes,
    independent_blocks,
    open_dir,
    sha256,
)
from .synthetic_block import synthetic_block

pytestmark = pytest.mark.golden

EXPECTED, END = independent_blocks(fixture_bytes())


def test_fixture_is_the_haskell_file() -> None:
    assert FIXTURE_FILE.stat().st_size == FIXTURE_SIZE
    assert sha256(FIXTURE_FILE) == FIXTURE_SHA256
    assert FIXTURE_SHA256 in (FIXTURE_DIR / "README.md").read_text()


def test_fixture_tail_is_not_torn() -> None:
    """The live copy ended on a block boundary: 774 complete blocks, the last
    ending exactly at the end of the file.
    """
    assert len(EXPECTED) == 774
    assert END == FIXTURE_SIZE
    last = EXPECTED[-1]
    assert last.offset + last.size == FIXTURE_SIZE
    assert {b.disk_tag for b in EXPECTED} == {7}


def test_parse_block_file_follows_parser_hs() -> None:
    """``parseBlockFile`` returns one entry per block, contiguous from 0, and
    no error: the file ends cleanly (CBOR.hs:302-305).
    """
    has_fs = io_has_fs(MountPoint(str(FIXTURE_DIR)))
    for policy in BlockValidationPolicy:
        parsed, err = parse_block_file(
            CODEC, has_fs, accept_all, policy, mk_fs_path(["blocks-6.dat"])
        )
        assert err is None
        assert [(p.block_offset, p.block_size) for p in parsed] == [
            (b.offset, b.size) for b in EXPECTED
        ]
        for p, b in zip(parsed, EXPECTED, strict=True):
            bi = p.block_info
            assert (bi.hash, bi.slot_no, bi.block_no, bi.prev_hash) == (
                b.hash,
                b.slot,
                b.block_no,
                b.prev_hash,
            )
            assert (bi.header_offset, bi.header_size, bi.is_ebb) == (
                b.header_offset,
                b.header_size,
                False,
            )
            assert p.nested_ctxt == CardanoNestedCtxt(7, b.size)
            # Haskell's constant for a Shelley-based block: shelleyBinaryBlockInfo's
            # headerOffset 1 (Shelley/Ledger/Block.hs:329-338) shifted by the
            # 2-byte envelope (Cardano/Node.hs:224-248).
            assert bi.header_offset == 3


def test_open_indexes_every_block(tmp_path: Path) -> None:
    path = copy_fixture(tmp_path)
    events: list[object] = []
    db = open_dir(tmp_path, tracer=events.append)
    assert events == []  # no Truncate, no InvalidFileNames
    assert sha256(path) == FIXTURE_SHA256

    st = db._env.state
    assert len(st.rev_map) == 774
    assert (st.write_id, st.write_offset) == (6, FIXTURE_SIZE)  # 774 < 1000: append here
    assert db.get_max_slot_no() == MaxSlotNo(max(b.slot for b in EXPECTED))

    info = db.get_block_info()
    data = fixture_bytes()
    for b in EXPECTED:
        bi = info(b.hash)
        assert bi is not None
        assert (bi.slot_no, bi.block_no, bi.prev_hash, bi.header_offset, bi.header_size) == (
            b.slot,
            b.block_no,
            b.prev_hash,
            b.header_offset,
            b.header_size,
        )
        ibi = st.rev_map[b.hash]
        assert (ibi.file, ibi.block_offset, ibi.block_size) == (
            mk_fs_path(["blocks-6.dat"]),
            b.offset,
            b.size,
        )
        raw = db.get_block_component(BlockComponent.GET_RAW_BLOCK, b.hash)
        assert raw == data[b.offset : b.offset + b.size]
        raw_header = db.get_block_component(BlockComponent.GET_RAW_HEADER, b.hash)
        start = b.offset + b.header_offset
        assert raw_header == data[start : start + b.header_size]
        assert db.get_block_component(BlockComponent.GET_HEADER, b.hash).hash == b.hash
        assert db.get_block_component(BlockComponent.GET_BLOCK, b.hash).raw == raw
        assert db.get_block_component(BlockComponent.GET_BLOCK_SIZE, b.hash) == b.size
        assert db.get_block_component(BlockComponent.GET_HEADER_SIZE, b.hash) == b.header_size
        assert db.get_block_component(BlockComponent.GET_SLOT, b.hash) == b.slot
        assert db.get_block_component(BlockComponent.GET_IS_EBB, b.hash) is False
    db.close_db()


def test_successors_index_matches(tmp_path: Path) -> None:
    copy_fixture(tmp_path)
    db = open_dir(tmp_path)
    expected: dict[object, set[bytes]] = defaultdict(set)
    for b in EXPECTED:
        expected[b.prev_hash].add(b.hash)
    succ = db.filter_by_predecessor()
    assert {k: set(succ(k)) for k in expected} == expected
    assert sum(1 for v in expected.values() if len(v) > 1) == 12  # forks in the file
    hashes = {b.hash for b in EXPECTED}
    assert sum(1 for b in EXPECTED if b.prev_hash.hash not in hashes) == 1
    db.close_db()


def test_validate_all_accepts_the_file(tmp_path: Path) -> None:
    path = copy_fixture(tmp_path)
    seen: list[bytes] = []

    def check(blk: object) -> bool:
        seen.append(CODEC.block_hash(blk))
        return True

    db = open_dir(tmp_path, check_integrity=check, policy=BlockValidationPolicy.VALIDATE_ALL)
    assert seen == [b.hash for b in EXPECTED]
    assert len(db._env.state.rev_map) == 774
    assert sha256(path) == FIXTURE_SHA256
    db.close_db()


#: preview's ``slotsPerKESPeriod`` (shelley-genesis.json), the value the
#: relay that wrote the fixture verified these headers with.
PREVIEW_SLOTS_PER_KES_PERIOD = 129_600


def kes_signature_span(raw: bytes) -> tuple[int, int]:
    """The ``(start, end)`` of the header's KES signature in the disk block
    ``raw``, found by decoding: the header is ``[header_body, signature]``
    (Praos ``Header``, cardano-ledger BlockHeader.hs:92-104; TPraos ``BHeader``),
    so the signature's bytes end the header's bytes.
    """
    from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block

    blk = decode_cardano_disk_block(raw)
    header_raw = bytes(blk.header.raw)
    _body, sig = cbor2.loads(header_raw)
    assert isinstance(sig, bytes) and header_raw.endswith(sig)
    end = blk.header_offset + len(header_raw)
    assert raw[end - len(sig) : end] == sig
    return end - len(sig), end


def test_cardano_integrity_validate_all_keeps_the_haskell_file(tmp_path: Path) -> None:
    """``ValidateAll`` with ``nodeCheckIntegrity`` keeps every block of the
    file: an 11.2.4 relay validated and adopted all 774 (header validation
    checks the KES signature, block-fetch ``blockMatchesHeader``), so
    ``verifyBlockIntegrity`` (Shelley/Ledger/Integrity.hs:15-22) holds for
    each and ``parseBlockFile`` (VolatileDB/Impl/Parser.hs:96-107) truncates
    nothing. ``GetVerifiedBlock`` returns the block (VolatileDB/Impl.hs:308-314).
    """
    path = copy_fixture(tmp_path)
    events: list[object] = []
    db = open_dir(
        tmp_path,
        check_integrity=cardano_check_integrity(PREVIEW_SLOTS_PER_KES_PERIOD),
        policy=BlockValidationPolicy.VALIDATE_ALL,
        tracer=events.append,
    )
    try:
        assert events == []
        assert sha256(path) == FIXTURE_SHA256
        st = db._env.state
        assert sorted(st.rev_map) == sorted(b.hash for b in EXPECTED)
        assert [st.rev_map[b.hash].block_offset for b in EXPECTED] == [b.offset for b in EXPECTED]
        verified = db.get_block_component(BlockComponent.GET_VERIFIED_BLOCK, EXPECTED[0].hash)
        assert (
            verified.raw
            == fixture_bytes()[EXPECTED[0].offset : EXPECTED[0].offset + EXPECTED[0].size]
        )
    finally:
        db.close_db()


@pytest.mark.parametrize("i", [0, 386, 773])
def test_cardano_integrity_truncates_at_a_bad_signature(tmp_path: Path, i: int) -> None:
    """One KES-signature byte of block ``i`` flipped: ``verifyBlockIntegrity``
    is ``False`` for it (the ledger oracle's ``fixture/k/bad_sig`` cases,
    tests/conformance/consensus/test_block_integrity_oracle.py), so
    ``ValidateAll`` stops there with ``BlockCorruptedErr`` and truncates the
    file at the block's offset, keeping blocks ``0..i-1``
    (VolatileDB/Impl/Parser.hs:96-107; State.hs:440-450 ``Truncate``).
    """
    from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block
    from vibe.cardano.storage.fs.api import mk_fs_path
    from vibe.cardano.storage.volatile_db.types import BlockCorruptedErr, Truncate

    path = copy_fixture(tmp_path)
    data = bytearray(fixture_bytes())
    b = EXPECTED[i]
    start, end = kes_signature_span(bytes(data[b.offset : b.offset + b.size]))
    data[b.offset + (start + end) // 2] ^= 0x01
    path.write_bytes(bytes(data))
    bad_hash = decode_cardano_disk_block(bytes(data[b.offset : b.offset + b.size])).header.hash
    events: list[object] = []
    db = open_dir(
        tmp_path,
        check_integrity=cardano_check_integrity(PREVIEW_SLOTS_PER_KES_PERIOD),
        policy=BlockValidationPolicy.VALIDATE_ALL,
        tracer=events.append,
    )
    try:
        assert events == [
            Truncate(BlockCorruptedErr(bad_hash), mk_fs_path([EXPECTED_NAME]), b.offset)
        ]
        assert path.read_bytes() == fixture_bytes()[: b.offset]
        assert sorted(db._env.state.rev_map) == sorted(x.hash for x in EXPECTED[:i])
    finally:
        db.close_db()


def test_put_after_open_appends_to_the_current_file(tmp_path: Path) -> None:
    path = copy_fixture(tmp_path)
    db = open_dir(tmp_path)
    blk = synthetic_block(EXPECTED[-1].slot + 1, EXPECTED[-1].block_no + 1, EXPECTED[-1].hash)
    db.put_block(blk)
    assert path.read_bytes() == fixture_bytes() + blk.raw
    ibi = db._env.state.rev_map[blk.header.hash]
    assert (ibi.file, ibi.block_offset, ibi.block_size) == (
        mk_fs_path(["blocks-6.dat"]),
        FIXTURE_SIZE,
        len(blk.raw),
    )
    db.close_db()


#: The block of the Haskell-written file whose KES signature is flipped on
#: the node-path test below.
NODE_PATH_CORRUPT = 386


@pytest.mark.parametrize("unclean", [False, True], ids=["clean-stop", "unclean-stop"])
async def test_boot_applies_the_volatile_validation_policy(tmp_path: Path, unclean: bool) -> None:
    """The policy the run shell picks reaches the VolatileDB the boot opens
    (``run._legacy_async_init`` → ``_open_volatile_db``).

    ``<db>/volatile/blocks-6.dat`` is the Haskell-written file with one
    KES-signature byte of block 386 flipped, so ``verifyBlockIntegrity`` is
    ``False`` for it (the ledger oracle's ``fixture/k/bad_sig`` cases).

    * After a clean stop (``ChainDbArgs()``, ``volValidationPolicy =
      NoValidation``, VolatileDB/Impl.hs:188) ``parseBlockFile`` does not
      call the check (Parser.hs:96-107): the file and all 774 blocks are kept.
    * After an unclean stop (``ensureValidateAll``, ChainDB/Impl/Args.hs:
      162-175, ``ValidateAll``) the parse stops at block 386 with
      ``BlockCorruptedErr`` and the file is truncated at its offset
      (State.hs:440-450 ``Truncate``), keeping blocks 0-385.
    """
    from vibe.cardano.node.config import NodeConfig
    from vibe.cardano.node.run import ChainDbArgs, _legacy_async_init
    from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block

    db_dir = tmp_path / "db"
    path = copy_fixture(db_dir / "volatile")
    data = bytearray(fixture_bytes())
    b = EXPECTED[NODE_PATH_CORRUPT]
    start, end = kes_signature_span(bytes(data[b.offset : b.offset + b.size]))
    data[b.offset + (start + end) // 2] ^= 0x01
    path.write_bytes(bytes(data))
    # The header hash covers the signature, so the flipped block has a new one.
    bad_hash = decode_cardano_disk_block(bytes(data[b.offset : b.offset + b.size])).header.hash

    config = NodeConfig(
        network_magic=2,
        security_param=432,
        db_path=db_dir,
        # preview's Shelley genesis hash (the network the file is from).
        shelley_genesis_hash=bytes.fromhex(
            "363498d1024f84bb39d3fa9593ce391483cb40d479b87233f868d6e57c3a400d"
        ),
    )
    assert config.slots_per_kes_period == PREVIEW_SLOTS_PER_KES_PERIOD
    args = ChainDbArgs().ensure_validate_all() if unclean else ChainDbArgs()
    comps = await _legacy_async_init(config, args)
    try:
        kept = sorted(comps["chain_db"].volatile_db._env.state.rev_map)
    finally:
        comps["chain_db"].close()

    if not unclean:
        assert path.read_bytes() == bytes(data)
        hashes = [x.hash for x in EXPECTED]
        hashes[NODE_PATH_CORRUPT] = bad_hash
        assert kept == sorted(hashes)
        return
    assert path.read_bytes() == fixture_bytes()[: b.offset]
    assert kept == sorted(x.hash for x in EXPECTED[:NODE_PATH_CORRUPT])


def test_run_shell_logs_a_corrupted_block_hash_in_hex(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The run shell's ``Truncate`` log line names a ``BlockCorruptedErr``
    block by its hash in hex, as Haskell's trace shows a ``HeaderHash``
    (VolatileDB/Impl/Types.hs:80-82), not as a Python bytes repr.
    """
    import logging

    from vibe.cardano.node.run import _open_volatile_db
    from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block

    path = copy_fixture(tmp_path)
    data = bytearray(fixture_bytes())
    b = EXPECTED[386]
    start, end = kes_signature_span(bytes(data[b.offset : b.offset + b.size]))
    data[b.offset + (start + end) // 2] ^= 0x01
    path.write_bytes(bytes(data))
    bad_hash = decode_cardano_disk_block(bytes(data[b.offset : b.offset + b.size])).header.hash
    with caplog.at_level(logging.WARNING, logger="vibe.cardano.node.run"):
        db = _open_volatile_db(
            tmp_path, PREVIEW_SLOTS_PER_KES_PERIOD, BlockValidationPolicy.VALIDATE_ALL
        )
    try:
        (line,) = [r.getMessage() for r in caplog.records if "truncated" in r.getMessage()]
        assert f"(BlockCorruptedErr {bad_hash.hex()})" in line
        assert f"offset {b.offset} " in line
        assert "b'" not in line
    finally:
        db.close_db()
