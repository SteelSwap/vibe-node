"""M7.2.7: the node opens a Mithril-restored (Haskell-layout) database in
place.

``--database-path`` is the Mithril download directory, laid out as the
Haskell node's ChainDB: ``immutable/``, ``volatile/``, ``ledger/``
(``ChainDB.Impl.Args``, Args.hs:214-244; opened by ``openChainDB``,
Node.hs:869-879). These tests copy fixture chunks of the preview
ImmutableDB into a temporary ``<db>/immutable`` and open it with the
ImmutableDB arguments ``open_chain_db`` gives (``completeChainDbArgs``: the
HFC codec and ``node_check_integrity``, ``open_imm`` of
``test_node_integrity.py``):

* nothing is copied or converted: the chunk files the open leaves are the
  fixture's own;
* ``stream_all`` yields exactly the blocks of the secondary indexes, the
  same count and last ``(slot, hash)`` the removed copy-and-convert import
  read (432 for chunks 0-1, 460 for chunks 30380-30382);
* the nonce bootstrap over ``stream`` (``sync/mithril.py``, no longer called
  by the boot) equals the removed chunk-walking and vibe-ImmutableDB
  variants on the same chunks (values recorded from the old code before it
  was deleted);
* ``VALIDATE_ALL_CHUNKS`` (after an unclean stop) keeps every block of an
  intact database, and ``maybe_validate_all`` of the last shutdown picks the
  policy: a corrupt block in an older chunk is truncated after an unclean
  stop only.

The boot itself (``_open_node``: ``std_with_checked_db``, the registry,
``open_chain_db``) is tested over the frozen 11.2.4 devnet database in
``tests/node/test_node_boot.py``; the cases of the removed legacy boot
(``_legacy_async_init``: the Mithril seeding, the pre-M7.2.7 layout refusal,
``_is_mithril_restored_db``) went with it in M7.6.9d. Byron chunks on the node
path, and the integrity check for blocks without a CRC, are in
``test_node_integrity.py``.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.block import Origin
from vibe.cardano.node.chain_db_open import NodeStorageConfig, maybe_validate_all
from vibe.cardano.storage.chain_db.args import default_args
from vibe.cardano.storage.immutable_db.api import (
    BlockComponent,
    StreamFromExclusive,
    StreamFromInclusive,
    iterator_to_list,
    stream_all,
    tuple_component,
)
from vibe.cardano.storage.immutable_db.chunks import cardano_chunk_info
from vibe.cardano.storage.immutable_db.types import ValidationPolicy
from vibe.cardano.sync.mithril import bootstrap_praos_nonce
from vibe.cardano.testing.chain_blocks import synth_block

from .db_analyser import (
    compare,
    db_analyser_open,
    open_validated,
    our_rows,
    parse_show_slot_block_no,
)
from .haskell_db import FIXTURE_DIR, entries_of
from .test_node_integrity import PREVIEW_STORAGE, kes_signature_offset, open_imm

PREVIEW_GENESIS_HASH = bytes.fromhex(
    "363498d1024f84bb39d3fa9593ce391483cb40d479b87233f868d6e57c3a400d"
)
K = 432
EPOCH_LENGTH = 86_400
F = 0.05
CHUNK_INFO = cardano_chunk_info(K)
#: The node's storage config for preview: ``10 * k`` slot chunks.
STORAGE = NodeStorageConfig(chunk_info=CHUNK_INFO, integrity=PREVIEW_STORAGE.integrity)


def open_node_imm(imm_dir: Path, policy: ValidationPolicy) -> Any:
    """The ImmutableDB with ``open_chain_db``'s arguments for preview."""
    return open_imm(imm_dir, policy, STORAGE)


#: Per fixture run: the number of blocks, the last (slot, hash), and the
#: Praos state the removed bootstraps computed (both agreed), recorded from
#: the pre-M7.2.7 code on these chunks.
RUNS = {
    (0, 1): {
        "count": 432,
        "last": (8620, "2221ae9de50b014d1a97ed566c48463a077e0da7aa70980af37f30ce292a4d58"),
        "evolving": "cb7d7ce66e7dcba88be9c36f6f4521db27d3591da0d113f5a7ff504a681d13f9",
        "lab": "a9ad76dd1b1cd02ee57037e02bbbeceee671c96c93c6a99f24545792d290a516",
        "epoch": 0,
        "window": 25_920,
    },
    (30380, 30381, 30382): {
        "count": 460,
        "last": (131_254_555, "4615ecc61045fa73ca89cf7e53cb4a3a5a06cdc9b382da02f14c0e0d6eaf36d0"),
        "evolving": "c4b795ed8eb0e2b8ef23d0e868c6f8d3566327640a89d72fbd8d05a47dfd47e0",
        "lab": "6afc4c7b9fa56e913796d1625464e33585f74c850130f9bcafbb6075734053b3",
        "epoch": 1519,
        "window": 34_560,
    },
}


def mithril_like_db(base: Path, chunks: tuple[int, ...]) -> Path:
    """A Mithril-download-shaped directory: ``immutable/`` with the fixture
    ``chunks``, a ``ledger/`` with an (empty) snapshot directory named like
    Haskell's (``snapshotFromPath``) and ``protocolMagicId``.
    """
    db = base / "db"
    imm = db / "immutable"
    imm.mkdir(parents=True)
    for c in chunks:
        for ext in ("chunk", "primary", "secondary"):
            shutil.copyfile(FIXTURE_DIR / f"{c:05d}.{ext}", imm / f"{c:05d}.{ext}")
    (db / "ledger" / "8620").mkdir(parents=True)
    (db / "protocolMagicId").write_text("2")
    return db


def secondary_points(chunks: tuple[int, ...]) -> list[tuple[int, bytes]]:
    """Every block's (slot, hash) from the fixture's secondary indexes."""
    out = []
    for c in chunks:
        for e in entries_of(c):
            out.append((e.block_or_ebb.slot, e.header_hash))
    return out


class _FromFirstFixtureBlock:
    """The ImmutableDB, with streams "from genesis" started at the first
    block of the fixture run instead.

    A real database holds every chunk from 0 (empty ones too), so streaming
    from genesis finds the first block by reading the chunks in order
    (``streamImpl``, Impl/Iterator.hs). The fixture's chunks 30380-30382
    have no chunks 0-30379 on disk, and the stream would fail reading
    ``00000.primary``; starting at the run's first point streams the same
    blocks.
    """

    def __init__(self, db, first: RealPoint) -> None:
        self._db = db
        self._first = first

    def stream(self, component, start, end):
        if isinstance(start, StreamFromExclusive) and isinstance(start.point, Origin):
            start = StreamFromInclusive(self._first)
        return self._db.stream(component, start, end)

    def __getattr__(self, name):
        return getattr(self._db, name)


def from_fixture_start(db, chunks: tuple[int, ...]):
    if chunks[0] == 0:
        return db
    first = entries_of(chunks[0])[0]
    return _FromFirstFixtureBlock(db, RealPoint(first.block_or_ebb.slot, first.header_hash))


@pytest.fixture(params=list(RUNS), ids=["chunks-0-1", "chunks-30380-30382"])
def run(request):
    return request.param


def test_the_mithril_db_opens_in_place(tmp_path: Path, run) -> None:
    db = mithril_like_db(tmp_path, run)
    chunk_bytes = {p.name: p.read_bytes() for p in (db / "immutable").glob("*.chunk")}
    secondaries = {p.name: p.read_bytes() for p in (db / "immutable").glob("*.secondary")}

    imm = open_node_imm(db / "immutable", ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK)
    try:
        tip = imm.get_tip()
        expected = RUNS[run]
        assert not isinstance(tip, Origin)
        assert (tip.slot_no, tip.hash.hex()) == expected["last"]
        # Every block, in the secondary indexes' order.
        rows = iterator_to_list(
            stream_all(
                from_fixture_start(imm, run),
                tuple_component(BlockComponent.GET_SLOT, BlockComponent.GET_HASH),
            )
        )
        assert len(rows) == expected["count"]
        assert rows == secondary_points(run)
    finally:
        imm.close_db()

    # Opened in place: the chunk files and secondary indexes are untouched,
    # and no copy of the blocks was made anywhere under the database.
    assert {p.name: p.read_bytes() for p in (db / "immutable").glob("*.chunk")} == chunk_bytes
    assert {p.name: p.read_bytes() for p in (db / "immutable").glob("*.secondary")} == secondaries
    total = sum(p.stat().st_size for p in db.rglob("*") if p.is_file())
    imm_total = sum(p.stat().st_size for p in (db / "immutable").glob("*") if p.is_file())
    assert total - imm_total < 64 * 1024, "the open copied block data out of immutable/"


def test_nonce_bootstrap_over_stream_equals_the_old_bootstraps(tmp_path: Path, run) -> None:
    db = mithril_like_db(tmp_path, run)
    imm = open_legacy_imm(db / "immutable", ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK)
    try:
        # Chunks 30380-30382 hang off a chain the fixture does not hold; the
        # removed bootstraps read only these chunks from the genesis state,
        # and so does this one.
        state = bootstrap_praos_nonce(
            from_fixture_start(imm, run), PREVIEW_GENESIS_HASH, EPOCH_LENGTH, K, F
        )
    finally:
        imm.close_db()
    expected = RUNS[run]
    assert state.epoch_nonce == PREVIEW_GENESIS_HASH
    assert state.evolving_nonce.hex() == expected["evolving"]
    assert state.candidate_nonce.hex() == expected["evolving"]
    assert state.lab_nonce.hex() == expected["lab"]
    assert state.last_epoch_block_nonce == b"\x00" * 32
    assert state.current_epoch == expected["epoch"]
    assert state.randomness_stabilisation_window == expected["window"]


def test_validate_all_chunks_keeps_every_block(tmp_path: Path) -> None:
    """After an unclean stop the ImmutableDB validates every chunk; an
    intact Mithril DB loses nothing.
    """
    db = mithril_like_db(tmp_path, (0, 1))
    imm = open_node_imm(db / "immutable", ValidationPolicy.VALIDATE_ALL_CHUNKS)
    try:
        rows = iterator_to_list(stream_all(imm, BlockComponent.GET_SLOT))
    finally:
        imm.close_db()
    assert len(rows) == 432


#: The block of chunk 00000 whose KES signature is flipped.
CORRUPT_IN_CHUNK_0 = 7


@pytest.mark.parametrize("unclean", [False, True], ids=["clean-stop", "unclean-stop"])
def test_maybe_validate_all_picks_the_immutable_validation_policy(
    tmp_path: Path, unclean: bool
) -> None:
    """The policy ``maybe_validate_all`` of the last shutdown gives (Node.hs:516-522)
    is the one the ImmutableDB opens with.

    One KES-signature byte of block 7 of the older chunk 00000 is flipped;
    its ``.secondary`` (Haskell-written) is kept, so its CRC no longer
    matches and ``checkEntries`` calls ``verifyBlockIntegrity``, which is
    ``False`` for it (Parser.hs:145-157).

    * After a clean stop (the default ``ValidateMostRecentChunk``)
      only chunk 00001 is read (``validateMostRecentChunk``,
      Validation.hs:271-305): nothing changes and the tip is slot 8620.
    * After an unclean stop (``ensureValidateAll``, ChainDB/Impl/Args.hs:
      162-175, ``ValidateAllChunks``) chunk 00000 is truncated at block 7;
      chunk 00001 no longer fits onto it (``ChunkFileDoesntFit``), so
      ``cleanup`` removes its files and unfinalises chunk 00000
      (``validateAllChunks``, Validation.hs:188-265, 424-432). The tip is block 6.
    """
    db = mithril_like_db(tmp_path, (0, 1))
    imm_dir = db / "immutable"
    entries = entries_of(0)
    bad = entries[CORRUPT_IN_CHUNK_0]
    data = bytearray((imm_dir / "00000.chunk").read_bytes())
    data[
        kes_signature_offset(bytes(data), bad.block_offset, bad.header_offset, bad.header_size)
    ] ^= 0x01
    (imm_dir / "00000.chunk").write_bytes(bytes(data))
    before = {p.name: p.read_bytes() for p in imm_dir.iterdir() if p.suffix != ".primary"}

    args = maybe_validate_all(not unclean)(default_args())
    policy = args.imm_overrides.get(
        "validation_policy", ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK
    )
    imm = open_node_imm(imm_dir, policy)
    try:
        tip = imm.get_tip()
    finally:
        imm.close_db()

    assert not isinstance(tip, Origin)
    if not unclean:
        assert (tip.slot_no, tip.hash.hex()) == RUNS[(0, 1)]["last"]
        after = {p.name: p.read_bytes() for p in imm_dir.iterdir() if p.suffix != ".primary"}
        assert after == before
        return
    kept = entries[CORRUPT_IN_CHUNK_0 - 1]
    assert (tip.slot_no, tip.hash) == (kept.block_or_ebb.slot, kept.header_hash)
    assert sorted(p.name for p in imm_dir.iterdir()) == [
        "00000.chunk",
        "00000.primary",
        "00000.secondary",
    ]
    assert (imm_dir / "00000.chunk").read_bytes() == bytes(data[: bad.block_offset])
    assert (imm_dir / "00000.secondary").read_bytes() == before["00000.secondary"][
        : 56 * CORRUPT_IN_CHUNK_0
    ]


# ---------------------------------------------------------------------------
# The reverse direction: db-analyser 11.2.4 reads what the node appended
# ---------------------------------------------------------------------------

AFTER_APPEND = FIXTURE_DIR.parent / "db-analyser" / "show-slot-block-no-after-append.txt"
PREVIEW_CONFIG = (
    Path(__file__).resolve().parents[5] / "infra/preview-deploy/haskell-preview/config/config.json"
)


def open_legacy_imm(imm_dir: Path, policy: ValidationPolicy) -> Any:
    """The ImmutableDB with the legacy disk-block codec ``bootstrap_praos_nonce``
    reads; ``nodeCheckIntegrity`` through the adapter.
    """
    from vibe.cardano.storage.fs.api import MountPoint
    from vibe.cardano.storage.fs.io import io_has_fs
    from vibe.cardano.storage.immutable_db.cardano_codec import CardanoImmutableCodec
    from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs, open_db
    from vibe.cardano.storage.volatile_db.cardano_codec import cardano_check_integrity

    return open_db(
        ImmutableDbArgs(
            has_fs=io_has_fs(MountPoint(str(imm_dir))),
            chunk_info=CHUNK_INFO,
            check_integrity=cardano_check_integrity(STORAGE.integrity.slots_per_kes_period),
            codec_config=CardanoImmutableCodec(),
            validation_policy=policy,
        )
    )


#: The blocks ``node_appends`` adds on the fixture tip, and how many of them it
#: copies: the ChainDB keeps the last k = 3 in the VolatileDB.
APPENDED, COPIED = 10, 7


async def node_appends(base: Path) -> Path:
    """Chunks 00000-00001 opened in place with the node's ImmutableDB
    arguments; 10 synthetic Conway blocks after the tip, of which the first 7
    (k = 3) are appended the way the ChainDB's ``copyToImmutableDB`` appends
    them (``appendBlock`` of the block the VolatileDB holds, Background.hs:
    184-224; the ImmutableDB's ``appendBlockImpl``, ImmutableDB/Impl.hs:498-623),
    starting chunk 00002. Returns the
    database directory.

    The synthetic blocks are not ledger-valid, so they are appended directly
    instead of through ``addBlockAsync`` (M7.6.9d: the pre-port ChainDB that
    added them without validation is deleted); the files are what the
    ImmutableDB writes either way.
    """
    from vibe.cardano.storage.volatile_db.hard_fork_codec import HardForkVolatileCodec

    db_dir = mithril_like_db(base, (0, 1))
    imm = open_node_imm(db_dir / "immutable", ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK)
    codec = HardForkVolatileCodec()
    try:
        tip = imm.get_tip()
        assert not isinstance(tip, Origin)
        prev, block_no = tip.hash, tip.block_no
        for i in range(APPENDED):
            blk = synth_block(8641 + 20 * i, block_no + 1, prev, salt=i)
            if i < COPIED:
                imm.append_block(codec.decode_disk(blk.raw))
            prev, block_no = blk.hash, block_no + 1
    finally:
        imm.close_db()
    return db_dir


async def test_appended_files_give_the_rows_db_analyser_printed(tmp_path: Path) -> None:
    """The rows of the files the node wrote equal the rows db-analyser 11.2.4
    printed for the same files (recorded with ``validate-all-blocks``).
    """
    db_dir = await node_appends(tmp_path)
    expected = parse_show_slot_block_no(AFTER_APPEND.read_text())
    assert len(expected) == 439
    db = open_validated(db_dir / "immutable", cardano_chunk_info(K))
    try:
        assert compare(expected, our_rows(db)) == []
        tip = db.get_tip()
        assert (tip.slot_no, tip.block_no) == (8761, 438)
    finally:
        db.close_db()


@pytest.mark.oracle
@pytest.mark.parametrize("validate_all", [False, True], ids=["most-recent", "validate-all"])
async def test_db_analyser_opens_what_the_node_appended(
    tmp_path: Path, validate_all: bool
) -> None:
    """db-analyser 11.2.4 opens the database the node appended to, with
    either validation policy, reports the node's tip and every row, and
    truncates nothing (no file changes).
    """
    import os

    from vibe.tools.oracle.toolbox import IMAGE_ENV, DockerOracleToolbox

    if not os.environ.get(IMAGE_ENV):
        pytest.skip(
            f"needs the Haskell oracle image (set {IMAGE_ENV}; build or docker load "
            "infra/haskell-oracle): db-analyser 11.2.4 opens the node's database"
        )
    toolbox = DockerOracleToolbox()
    if not toolbox.available():
        pytest.skip(f"Haskell oracle image {toolbox.image!r} not available")

    db_dir = await node_appends(tmp_path)
    before = {p.name: p.read_bytes() for p in (db_dir / "immutable").iterdir()}
    db = open_validated(db_dir / "immutable", cardano_chunk_info(K))
    try:
        ours = our_rows(db)
        tip = db.get_tip()
    finally:
        db.close_db()
    assert {p.name: p.read_bytes() for p in (db_dir / "immutable").iterdir()} == before

    their_tip, rows = db_analyser_open(toolbox, db_dir, PREVIEW_CONFIG, validate_all)
    assert their_tip == (tip.slot_no, tip.hash.hex())
    assert compare(rows, ours) == []
    assert {p.name: p.read_bytes() for p in (db_dir / "immutable").iterdir()} == before
