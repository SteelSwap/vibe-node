"""M7.2.7: the node opens a Mithril-restored (Haskell-layout) database in
place.

``--database-path`` is the Mithril download directory, laid out as the
Haskell node's ChainDB: ``immutable/``, ``volatile/``, ``ledger/``
(``ChainDB.Impl.Args``, Args.hs:214-244; opened by ``openChainDB``,
Node.hs:869-879). These tests copy fixture chunks of the preview
ImmutableDB into a temporary ``<db>/immutable`` and boot the node's storage
path (``run._legacy_async_init``) on it:

* nothing is copied or converted: the chunk files the boot leaves are the
  fixture's own (the most recent chunk's primary index unfinalised, as
  Haskell's validation leaves it) and no other store appears;
* the boot tip is the ImmutableDB tip, with its real block number;
* ``stream_all`` yields exactly the blocks of the secondary indexes, the
  same count and last ``(slot, hash)`` the removed copy-and-convert import
  read (432 for chunks 0-1, 460 for chunks 30380-30382);
* the Mithril boot reads the ledger snapshot through the ImmutableDB it opened
  (M7.3.14b; the snapshot read and header replay are tested on Haskell data in
  ``tests/node/test_boot_snapshot_header_state.py``), and a ``ledger/`` with no
  usable snapshot stops the boot (the fixture's preview chunks have no
  matching snapshot, so their in-place test stubs the read);
* ``VALIDATE_ALL_CHUNKS`` (after an unclean stop) keeps every block of an
  intact database, and the boot opens with the policy the run shell picked:
  a corrupt block in an older chunk is truncated after an unclean stop only.
  Byron chunks on the node path, and the integrity check for blocks without a
  CRC, are in ``test_node_integrity.py``.
"""

from __future__ import annotations

import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.block import Origin
from vibe.cardano.node.config import NodeConfig
from vibe.cardano.node.run import (
    ChainDbArgs,
    _is_mithril_restored_db,
    _legacy_async_init,
    _open_immutable_db,
    _restore_selected_chain,
)
from vibe.cardano.storage.chaindb import ChainDB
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
from vibe.cardano.storage.ledger import LedgerDB
from vibe.cardano.sync.mithril import read_mithril_anchor
from vibe.cardano.testing.chain_blocks import add, open_volatile_db, synth_block

from .db_analyser import (
    compare,
    db_analyser_open,
    open_validated,
    our_rows,
    parse_show_slot_block_no,
)
from .haskell_db import FIXTURE_DIR, entries_of
from .test_node_integrity import kes_signature_offset

PREVIEW_GENESIS_HASH = bytes.fromhex(
    "363498d1024f84bb39d3fa9593ce391483cb40d479b87233f868d6e57c3a400d"
)
K = 432
EPOCH_LENGTH = 86_400
F = 0.05
#: preview's ``slotsPerKESPeriod`` (shelley-genesis.json).
SPKP = 129_600
CHUNK_INFO = cardano_chunk_info(K)

#: Per fixture run: the number of blocks and the last (slot, hash), recorded
#: from the pre-M7.2.7 code on these chunks.
RUNS = {
    (0, 1): {
        "count": 432,
        "last": (8620, "2221ae9de50b014d1a97ed566c48463a077e0da7aa70980af37f30ce292a4d58"),
    },
    (30380, 30381, 30382): {
        "count": 460,
        "last": (131_254_555, "4615ecc61045fa73ca89cf7e53cb4a3a5a06cdc9b382da02f14c0e0d6eaf36d0"),
    },
}


def mithril_like_db(base: Path, chunks: tuple[int, ...]) -> Path:
    """A Mithril-download-shaped directory: ``immutable/`` with the fixture
    ``chunks``, a ``ledger/`` with an (empty, so unusable) snapshot directory
    named like Haskell's (``snapshotFromPath``) and ``protocolMagicId``.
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


def config_for(db: Path) -> NodeConfig:
    return NodeConfig(
        network_magic=2,
        epoch_length=EPOCH_LENGTH,
        security_param=K,
        active_slot_coeff=F,
        db_path=db,
        shelley_genesis_hash=PREVIEW_GENESIS_HASH,
    )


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


async def test_boot_opens_the_mithril_db_in_place(
    tmp_path: Path, run, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = mithril_like_db(tmp_path, run)
    # The preview fixture chunks have no matching ledger snapshot: the snapshot
    # read (M7.3.14b) is stubbed; it gets the ImmutableDB the boot opened.
    from vibe.cardano.sync import mithril

    seen: list[tuple[object, object]] = []

    def no_snapshot(snapshot_dir, immutable_db, params):
        seen.append((snapshot_dir, immutable_db))

    monkeypatch.setattr(mithril, "bootstrap_ext_ledger_state", no_snapshot)
    chunk_bytes = {p.name: p.read_bytes() for p in (db / "immutable").glob("*.chunk")}
    secondaries = {p.name: p.read_bytes() for p in (db / "immutable").glob("*.secondary")}

    comps = await _legacy_async_init(config_for(db))
    chain_db = comps["chain_db"]
    imm = chain_db.immutable_db
    try:
        tip = imm.get_tip()
        expected = RUNS[run]
        assert not isinstance(tip, Origin)
        assert (tip.slot_no, tip.hash.hex()) == expected["last"]

        # The boot tip is the ImmutableDB tip, with its real block number.
        assert await chain_db.get_tip() == (tip.slot_no, tip.hash, tip.block_no)

        # Every block, in the secondary indexes' order.
        rows = iterator_to_list(
            stream_all(
                from_fixture_start(imm, run),
                tuple_component(BlockComponent.GET_SLOT, BlockComponent.GET_HASH),
            )
        )
        assert len(rows) == expected["count"]
        assert rows == secondary_points(run)

        # The Mithril boot read the ledger snapshot through this ImmutableDB.
        assert seen == [(db, imm)]

        # The replay anchor is derived from the ImmutableDB tip.
        anchor = read_mithril_anchor(db / "mithril_anchor.json")
        assert anchor is not None
        assert (anchor["anchor_slot"], anchor["anchor_hash"]) == (tip.slot_no, tip.hash)
    finally:
        chain_db.close()

    # Opened in place: the chunk files and secondary indexes are untouched,
    # and no copy of the blocks was made anywhere under the database.
    assert {p.name: p.read_bytes() for p in (db / "immutable").glob("*.chunk")} == chunk_bytes
    assert {p.name: p.read_bytes() for p in (db / "immutable").glob("*.secondary")} == secondaries
    total = sum(p.stat().st_size for p in db.rglob("*") if p.is_file())
    imm_total = sum(p.stat().st_size for p in (db / "immutable").glob("*") if p.is_file())
    assert total - imm_total < 64 * 1024, "the boot copied block data out of immutable/"


async def test_no_usable_ledger_snapshot_stops_the_boot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fixture's ``ledger/8620`` has no ``meta`` or ``state``: no snapshot is
    usable, and the boot stops with ``NoUsableLedgerSnapshot`` naming it
    (Elder's option (a); Haskell would replay from genesis,
    LedgerDB/API.hs:590-606). Nothing is seeded from ``ledger/`` and no
    genesis nonce stands in for the snapshot's.
    """
    from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
        read_cardano_protocol_params,
    )
    from vibe.cardano.consensus.ledger.header_replay import NoUsableLedgerSnapshot
    from vibe.cardano.node.cardano_config import build_node_configuration
    from vibe.cardano.sync import mithril

    db = mithril_like_db(tmp_path, (0, 1))
    calls: list[str] = []
    monkeypatch.setattr(
        mithril, "bootstrap_delegation_state", lambda **kw: calls.append("delegations")
    )
    params = read_cardano_protocol_params(
        build_node_configuration(["run", "--config", str(PREVIEW_CONFIG)]).protocol_config
    )
    config = replace(config_for(db), cardano_protocol_params=params)
    with pytest.raises(NoUsableLedgerSnapshot, match="8620: .*MetadataFileDoesNotExist"):
        await _legacy_async_init(config)
    assert calls == []


async def test_option_b_starts_with_no_ledger_view(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``EXIT_ON_NO_USABLE_LEDGER_SNAPSHOT = False`` (option (b), the one-line
    switch): the same database boots, the delegation seeding from ``ledger/``
    still runs, and the kernel holds no ledger view.
    """
    from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
        read_cardano_protocol_params,
    )
    from vibe.cardano.node import run
    from vibe.cardano.node.cardano_config import build_node_configuration
    from vibe.cardano.sync import mithril

    db = mithril_like_db(tmp_path, (0, 1))
    calls: list[str] = []
    monkeypatch.setattr(run, "EXIT_ON_NO_USABLE_LEDGER_SNAPSHOT", False)
    monkeypatch.setattr(
        mithril, "bootstrap_delegation_state", lambda **kw: calls.append("delegations")
    )
    params = read_cardano_protocol_params(
        build_node_configuration(["run", "--config", str(PREVIEW_CONFIG)]).protocol_config
    )
    comps = await _legacy_async_init(replace(config_for(db), cardano_protocol_params=params))
    try:
        assert calls == ["delegations"]
        assert comps["node_kernel"].ext_ledger_state is None
    finally:
        comps["chain_db"].close()


def test_validate_all_chunks_keeps_every_block(tmp_path: Path) -> None:
    """After an unclean stop the ImmutableDB validates every chunk; an
    intact Mithril DB loses nothing.
    """
    db = mithril_like_db(tmp_path, (0, 1))
    imm = _open_immutable_db(
        db / "immutable", CHUNK_INFO, ValidationPolicy.VALIDATE_ALL_CHUNKS, SPKP
    )
    try:
        rows = iterator_to_list(stream_all(imm, BlockComponent.GET_SLOT))
    finally:
        imm.close_db()
    assert len(rows) == 432


#: The block of chunk 00000 whose KES signature is flipped.
CORRUPT_IN_CHUNK_0 = 7


@pytest.mark.parametrize("unclean", [False, True], ids=["clean-stop", "unclean-stop"])
async def test_boot_applies_the_immutable_validation_policy(
    tmp_path: Path, unclean: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The policy the run shell picks reaches the ImmutableDB the boot opens.

    One KES-signature byte of block 7 of the older chunk 00000 is flipped;
    its ``.secondary`` (Haskell-written) is kept, so its CRC no longer
    matches and ``checkEntries`` calls ``verifyBlockIntegrity``, which is
    ``False`` for it (Parser.hs:145-157).

    * After a clean stop (``ChainDbArgs()``, ``ValidateMostRecentChunk``)
      only chunk 00001 is read (``validateMostRecentChunk``,
      Validation.hs:271-305): nothing changes and the tip is slot 8620.
    * After an unclean stop (``ensureValidateAll``, ChainDB/Impl/Args.hs:
      162-175, ``ValidateAllChunks``) chunk 00000 is truncated at block 7;
      chunk 00001 no longer fits onto it (``ChunkFileDoesntFit``), so
      ``cleanup`` removes its files and unfinalises chunk 00000
      (``validateAllChunks``, Validation.hs:188-265, 424-432). The tip is block 6.
    """
    from vibe.cardano.sync import mithril

    # The fixture chunks have no matching ledger snapshot (see the in-place test).
    monkeypatch.setattr(mithril, "bootstrap_ext_ledger_state", lambda *a, **kw: None)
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

    args = ChainDbArgs().ensure_validate_all() if unclean else ChainDbArgs()
    comps = await _legacy_async_init(config_for(db), args)
    try:
        tip = comps["chain_db"].immutable_db.get_tip()
    finally:
        comps["chain_db"].close()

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


async def test_pre_cutover_vibe_layout_db_is_refused(tmp_path: Path) -> None:
    """A database written by the pre-M7.2.7 node (``immutable/chunks/``,
    ``primary/``, ``secondary/``) is refused at boot, naming the migration,
    instead of being opened as an empty ImmutableDB next to the old store.
    """
    db = tmp_path / "db"
    for sub in ("chunks", "primary", "secondary"):
        (db / "immutable" / sub).mkdir(parents=True)
    (db / "immutable" / "chunks" / "00000.dat").write_bytes(b"legacy")
    (db / "protocolMagicId").write_text("2")
    with pytest.raises(RuntimeError, match="migrate-mithril-db.sh"):
        await _legacy_async_init(config_for(db))
    assert sorted(p.name for p in (db / "immutable").iterdir()) == [
        "chunks",
        "primary",
        "secondary",
    ]
    assert not (db / "volatile").exists()


@pytest.mark.parametrize(
    ("entries", "expected"),
    [
        (None, False),
        ((), False),
        (("state_store",), False),
        (("131241600",), True),
        (("131241600_db-analyser",), True),
    ],
)
def test_mithril_restored_db_needs_a_ledger_snapshot(tmp_path: Path, entries, expected) -> None:
    """Only a ``ledger/`` entry named like a Haskell snapshot
    (``snapshotFromPath``, LedgerDB/Snapshots.hs:305-315) marks a
    Mithril-restored database; an empty or foreign ``ledger/`` does not.
    """
    db = tmp_path / "db"
    db.mkdir()
    if entries is not None:
        (db / "ledger").mkdir()
        for name in entries:
            (db / "ledger" / name).mkdir()
    assert _is_mithril_restored_db(db) is expected


async def test_empty_db_path_boots_from_origin(tmp_path: Path) -> None:
    """A fresh ``--database-path`` (no Mithril download): an empty
    ImmutableDB, no replay anchor, a chain from genesis.
    """
    db = tmp_path / "db"
    comps = await _legacy_async_init(config_for(db))
    try:
        assert isinstance(comps["chain_db"].immutable_db.get_tip(), Origin)
        assert await comps["chain_db"].get_tip() is None
        assert not (db / "mithril_anchor.json").exists()
    finally:
        comps["chain_db"].close()


# ---------------------------------------------------------------------------
# The reverse direction: db-analyser 11.2.4 reads what the node appended
# ---------------------------------------------------------------------------

AFTER_APPEND = FIXTURE_DIR.parent / "db-analyser" / "show-slot-block-no-after-append.txt"
PREVIEW_CONFIG = (
    Path(__file__).resolve().parents[5] / "infra/preview-deploy/haskell-preview/config/config.json"
)


async def node_appends(base: Path) -> Path:
    """Chunks 00000-00001 opened in place; the node's ChainDB (k = 3) adds 10
    synthetic Conway blocks on the tip and copies 7 to the ImmutableDB
    (``copyToImmutableDB`` → ``appendBlock``), starting chunk 00002. Returns
    the database directory.
    """
    db_dir = mithril_like_db(base, (0, 1))
    imm = _open_immutable_db(
        db_dir / "immutable", CHUNK_INFO, ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK, SPKP
    )
    chain_db = ChainDB(imm, open_volatile_db(db_dir / "volatile"), LedgerDB(k=3), k=3)
    await _restore_selected_chain(chain_db, imm)
    tip = imm.get_tip()
    assert not isinstance(tip, Origin)
    chain_db.start_chain_sel_runner()
    try:
        prev, block_no = tip.hash, tip.block_no
        for i in range(10):
            blk = synth_block(8641 + 20 * i, block_no + 1, prev, salt=i)
            add(chain_db, blk)
            prev, block_no = blk.hash, block_no + 1
    finally:
        chain_db.stop_chain_sel_runner()
        chain_db.close()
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
