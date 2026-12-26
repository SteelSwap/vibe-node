"""ChainDB over the Haskell-format VolatileDB (M7.2.6 cutover).

* The VRF output the tiebreak uses is read from the stored header. Over every
  Shelley-based block of the Haskell-written fixtures it equals the value the
  callers used to store next to the block (``hdr.vrf_output`` of the legacy
  header decoder), also after the blocks are read back from disk.
* Praos fork tiebreaks (``comparePraos``,
  vendor/ouroboros-consensus/ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Praos/Common.hs:125-168)
  give the same result against a tip restored from disk after a restart as
  against the tip the running node selected.
* A database in the legacy ``<hash>.block`` layout opens as an empty
  VolatileDB and its files stay where they are.
* Boot (``node/run.py``): with no volatile chain the tip is the ImmutableDB
  tip with the block number from its header (``_restore_selected_chain``);
  ``praos_state.cache.json`` is kept when it is at the restored tip, caught up
  when it lags behind it, and set aside when it belongs to another tip, such
  as the old tip of a pre-cutover database (``_reconcile_praos_cache``).
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import era_of_block_tag
from vibe.cardano.consensus.praos_state import PraosState
from vibe.cardano.node.run import (
    STALE_PRAOS_CACHE_SUFFIX,
    _open_volatile_db,
    _reconcile_praos_cache,
    _restore_selected_chain,
)
from vibe.cardano.serialization import legacy_cbor
from vibe.cardano.serialization.block import decode_block_header_from_array
from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block
from vibe.cardano.storage.chaindb import ChainDB, header_vrf_output
from vibe.cardano.storage.immutable_db.api import BlockComponent, tuple_component
from vibe.cardano.storage.ledger import LedgerDB
from vibe.cardano.testing.chain_blocks import (
    ZERO_HASH,
    add,
    open_immutable_db,
    open_volatile_db,
    synth_block,
)

from .immutable_db.haskell_db import CHUNKS, entries_of, fixture_bytes
from .test_chaindb_sigkill import fixture_chain, nonce_state
from .volatile_db.fixture import fixture_bytes as volatile_fixture_bytes
from .volatile_db.fixture import independent_blocks

#: Preview's slotsPerKESPeriod (shelley-genesis.json).
SLOTS_PER_KES_PERIOD = 129_600


def immutable_fixture_blocks() -> list[bytes]:
    """Every block of the ImmutableDB fixture chunks, cut at the secondary
    index offsets.
    """
    out = []
    for chunk in CHUNKS:
        data = fixture_bytes(chunk, "chunk")
        offsets = [e.block_offset for e in entries_of(chunk)] + [len(data)]
        out.extend(data[a:b] for a, b in zip(offsets, offsets[1:], strict=False))
    return out


def volatile_fixture_blocks() -> list[bytes]:
    data = volatile_fixture_bytes()
    blocks, _ = independent_blocks(data)
    return [data[b.offset : b.offset + b.size] for b in blocks]


def stored_vrf_output(raw: bytes) -> bytes:
    """The value callers passed as ``vrf_output`` before the cutover: the
    legacy header decoder's ``vrf_output`` (Shelley-Alonzo ``nonce_vrf[0]``,
    Babbage-Conway ``vrf_result[0]``).
    """
    era_tag, block = legacy_cbor.loads(raw)
    return decode_block_header_from_array(block, era_of_block_tag(era_tag)[0]).vrf_output


def _chain_db(vol, tmp_path: Path, k: int = 2160) -> ChainDB:
    imm = open_immutable_db(tmp_path / "immutable")
    return ChainDB(imm, vol, LedgerDB(k=k), k=k)


class TestVrfFromHeader:
    """The tiebreak's VRF output read from the stored header equals the old
    stored value on every Shelley-based fixture block.
    """

    def test_equals_stored_value_after_reload(self, tmp_path: Path) -> None:
        raws = immutable_fixture_blocks() + volatile_fixture_blocks()
        eras = {legacy_cbor.loads(r)[0] for r in raws}
        # Alonzo (5) from chunks 0-1, Conway (7) from the rest.
        assert eras == {5, 7}

        vol_dir = tmp_path / "volatile"
        vol = open_volatile_db(vol_dir)
        expected: dict[bytes, bytes] = {}
        for raw in raws:
            blk = decode_cardano_disk_block(raw)
            vol.put_block(blk)
            expected[blk.get_header_fields().hash] = stored_vrf_output(raw)
        vol.close_db()

        # Read back from the files, as after a restart.
        db = _chain_db(open_volatile_db(vol_dir), tmp_path)
        view = tuple_component(BlockComponent.GET_NESTED_CTXT, BlockComponent.GET_RAW_HEADER)
        checked = 0
        for block_hash, old in expected.items():
            assert len(old) == 64
            assert db._header_vrf_output(block_hash) == old
            ctxt, raw_header = db.volatile_db.get_block_component(view, block_hash)
            assert header_vrf_output(ctxt, raw_header) == old
            checked += 1
        assert checked == len(raws) > 774


class TestPraosTiebreakAfterRestart:
    """``comparePraos`` cases against a tip restored by initial chain selection.

    Chain A is genesis -> a1 -> a2. The node is closed and reopened, so the
    tip a2 comes back from the VolatileDB files, then a fork block b2 (or b2,
    b3) on a1 arrives.
    """

    TIP_VRF = b"\x50" * 64

    async def _restored(self, tmp_path: Path, *, live: bool) -> tuple[ChainDB, bytes]:
        vol_dir = tmp_path / "volatile"
        db = _chain_db(open_volatile_db(vol_dir), tmp_path)
        a1 = synth_block(1, 1, ZERO_HASH)
        a2 = synth_block(2, 2, a1.hash, vrf_output=self.TIP_VRF)
        db.start_chain_sel_runner()
        add(db, a1)
        add(db, a2)
        if live:
            return db, a1.hash
        db.stop_chain_sel_runner()
        db.close()

        db = _chain_db(open_volatile_db(vol_dir), tmp_path)
        assert await db.initial_chain_selection() == 2
        assert db._tip.block_hash == a2.hash
        # VRF on reload: the restored tip carries a2's VRF output.
        assert db._tip.vrf_output == self.TIP_VRF
        db.start_chain_sel_runner()
        return db, a1.hash

    @pytest.mark.parametrize("live", [True, False], ids=["live", "restored"])
    @pytest.mark.parametrize(
        ("fork_vrf", "switches"),
        [
            (b"\x10" * 64, True),  # lower VRF output wins
            (b"\x90" * 64, False),  # higher VRF output loses
            (TIP_VRF, False),  # equal: ShouldNotSwitch EQ, keep the tip
        ],
        ids=["lower-switches", "higher-stays", "equal-stays"],
    )
    async def test_same_block_number(
        self, tmp_path: Path, live: bool, fork_vrf: bytes, switches: bool
    ) -> None:
        db, a1 = await self._restored(tmp_path, live=live)
        try:
            b2 = synth_block(3, 2, a1, vrf_output=fork_vrf)
            before = db._tip.block_hash
            result = add(db, b2)
            assert result.adopted is switches
            assert db._tip.block_hash == (b2.hash if switches else before)
        finally:
            db.stop_chain_sel_runner()

    @pytest.mark.parametrize("live", [True, False], ids=["live", "restored"])
    async def test_longer_chain_wins_over_lower_vrf(self, tmp_path: Path, live: bool) -> None:
        db, a1 = await self._restored(tmp_path, live=live)
        try:
            b2 = synth_block(3, 2, a1, vrf_output=b"\x90" * 64)
            b3 = synth_block(4, 3, b2.hash, vrf_output=b"\xf0" * 64)
            assert add(db, b2).adopted is False
            assert add(db, b3).adopted is True
            assert db._tip.block_hash == b3.hash
            assert db._tip.vrf_output == b"\xf0" * 64
        finally:
            db.stop_chain_sel_runner()


class TestLegacyLayoutBoot:
    """The legacy VolatileDB wrote one ``<64-hex hash>.block`` file per block.

    Their names carry no file id, so ``parseFd`` rejects them and the
    VolatileDB opens empty (VolatileDB/Impl/State.hs:303-343 traces them as
    ``InvalidFileNames``); garbage collection only deletes ``blocks-N.dat``
    files, so they are never touched.
    """

    async def test_old_block_files_are_ignored_and_kept(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        vol_dir = tmp_path / "volatile"
        vol_dir.mkdir()
        old_files = []
        for raw in volatile_fixture_blocks()[:5]:
            h = decode_cardano_disk_block(raw).get_header_fields().hash
            path = vol_dir / f"{h.hex()}.block"
            path.write_bytes(raw)
            old_files.append((path, raw))

        with caplog.at_level(logging.WARNING, logger="vibe.cardano.node.run"):
            vol = _open_volatile_db(vol_dir, SLOTS_PER_KES_PERIOD)
        assert any("ignoring 5 files without a file id" in r.getMessage() for r in caplog.records)
        db = _chain_db(vol, tmp_path)
        assert await db.initial_chain_selection() == 0
        assert db._tip is None

        b1 = synth_block(1, 1, ZERO_HASH)
        db.start_chain_sel_runner()
        try:
            assert add(db, b1).adopted
        finally:
            db.stop_chain_sel_runner()
        vol.garbage_collect(10**9)
        db.close()

        assert sorted(p.name for p in vol_dir.iterdir()) == sorted(
            [p.name for p, _ in old_files] + ["blocks-0.dat"]
        )
        for path, raw in old_files:
            assert path.read_bytes() == raw


class TestBootNonceCache:
    """The boot helpers of ``node/run.py`` on real preview blocks (a
    contiguous Conway chain, ImmutableDB fixture chunks 30380-30382).

    ``praos_state.cache.json`` is the nonce state after the last adopted
    block; its ``lab_nonce`` is that block's predecessor
    (``praosStateLabNonce``, ouroboros-consensus-protocol Praos.hs:505-516).
    """

    CHAIN = fixture_chain()[:8]

    @staticmethod
    def _header(raw: bytes):
        return decode_cardano_disk_block(raw).get_header()

    async def _open(self, base: Path, imm_blocks: list[bytes], vol_blocks: list[bytes]):
        # Preview's chunk size (10k), starting at the first block's chunk.
        first_slot = self._header(imm_blocks[0]).slot
        imm = open_immutable_db(
            base / "immutable", chunk_size=4320, first_chunk=first_slot // 4320
        )
        for raw in imm_blocks:
            imm.append_block(decode_cardano_disk_block(raw))
        vol = _open_volatile_db(base / "volatile", SLOTS_PER_KES_PERIOD)
        for raw in vol_blocks:
            vol.put_block(decode_cardano_disk_block(raw))
        db = ChainDB(imm, vol, LedgerDB(k=2160), k=2160, db_path=base)
        restored = await _restore_selected_chain(db, imm)
        return db, imm, restored

    async def test_immutable_tip_takes_its_header_block_number(self, tmp_path: Path) -> None:
        imm_blocks = self.CHAIN[:3]
        db, imm, restored = await self._open(tmp_path, imm_blocks, [])
        assert restored == 0
        tip_hdr = self._header(imm_blocks[-1])
        # The index-count estimate would be 2; the real number is far above.
        assert tip_hdr.block_no > 2
        assert db._tip is not None
        assert (db._tip.block_hash, db._tip.block_number) == (tip_hdr.hash, tip_hdr.block_no)

        # The next block extends the tip instead of being ignored as at or
        # below the immutable tip.
        nxt = self._header(self.CHAIN[3])
        db.start_chain_sel_runner()
        try:
            stored = stored_vrf_output(self.CHAIN[3])
            res = db.add_block(
                nxt.slot, nxt.hash, tip_hdr.hash, nxt.block_no, self.CHAIN[3], vrf_output=stored
            )
        finally:
            db.stop_chain_sel_runner()
        assert res.adopted
        assert db._tip.block_hash == nxt.hash
        db.close()

    async def test_cache_at_immutable_tip_is_kept(self, tmp_path: Path) -> None:
        cache = tmp_path / PraosState.PERSIST_FILENAME
        nonce_state(self.CHAIN[:3]).save(cache)
        before = cache.read_bytes()
        db, imm, restored = await self._open(tmp_path, self.CHAIN[:3], [])
        await _reconcile_praos_cache(db, imm, cache, restored, can_rebuild=True)
        assert cache.read_bytes() == before
        db.close()

    async def test_pre_cutover_cache_ahead_of_immutable_tip_is_set_aside(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        # The old store kept blocks 3-5 as <hash>.block files and the cache
        # at block 5; the ImmutableDB ends at block 2.
        vol_dir = tmp_path / "volatile"
        vol_dir.mkdir()
        for raw in self.CHAIN[3:6]:
            (vol_dir / f"{self._header(raw).hash.hex()}.block").write_bytes(raw)
        cache = tmp_path / PraosState.PERSIST_FILENAME
        nonce_state(self.CHAIN[:6]).save(cache)
        before = cache.read_bytes()

        db, imm, restored = await self._open(tmp_path, self.CHAIN[:3], [])
        assert restored == 0
        with caplog.at_level(logging.WARNING, logger="vibe.cardano.node.run"):
            await _reconcile_praos_cache(db, imm, cache, restored, can_rebuild=True)
        assert not cache.exists()
        stale = cache.with_name(cache.name + STALE_PRAOS_CACHE_SUFFIX)
        assert stale.read_bytes() == before
        assert any("does not match the restored chain" in r.getMessage() for r in caplog.records)
        db.close()

    @pytest.mark.parametrize("cached_blocks", [1, 3, 5])
    async def test_lagging_cache_catches_up_with_restored_tip(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture, cached_blocks: int
    ) -> None:
        # ImmutableDB: block 0; VolatileDB: blocks 1-5; the cache stopped
        # after block ``cached_blocks - 1`` (1: at the anchor, the ImmutableDB
        # tip).
        cache = tmp_path / PraosState.PERSIST_FILENAME
        nonce_state(self.CHAIN[:cached_blocks]).save(cache)
        db, imm, restored = await self._open(tmp_path, self.CHAIN[:1], self.CHAIN[1:6])
        assert restored == 5
        with caplog.at_level(logging.WARNING, logger="vibe.cardano.node.run"):
            await _reconcile_praos_cache(db, imm, cache, restored, can_rebuild=True)
        assert PraosState.load(cache) == nonce_state(self.CHAIN[:6])
        behind = 6 - cached_blocks
        assert any(f"was {behind} block(s) behind" in r.getMessage() for r in caplog.records)
        db.close()

    async def test_cache_at_restored_tip_is_kept(self, tmp_path: Path) -> None:
        cache = tmp_path / PraosState.PERSIST_FILENAME
        nonce_state(self.CHAIN[:6]).save(cache)
        before = cache.read_bytes()
        db, imm, restored = await self._open(tmp_path, self.CHAIN[:1], self.CHAIN[1:6])
        await _reconcile_praos_cache(db, imm, cache, restored, can_rebuild=True)
        assert cache.read_bytes() == before
        db.close()

    async def test_unmatched_cache_without_mithril_is_kept_and_reported(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        cache = tmp_path / PraosState.PERSIST_FILENAME
        nonce_state(self.CHAIN[:8]).save(cache)
        before = cache.read_bytes()
        db, imm, restored = await self._open(tmp_path, self.CHAIN[:1], self.CHAIN[1:6])
        with caplog.at_level(logging.ERROR, logger="vibe.cardano.node.run"):
            await _reconcile_praos_cache(db, imm, cache, restored, can_rebuild=False)
        assert cache.read_bytes() == before
        assert any(r.levelno == logging.ERROR for r in caplog.records)
        db.close()


class TestCopyToImmutableFailure:
    """An ``UnexpectedFailure`` from ``append_block`` closes the ImmutableDB
    (``withOpenState``, ImmutableDB/Impl/State.hs:228-280), and
    ``copyToImmutableDB`` (ChainDB/Impl/Background.hs:171-205) lets it end the
    ChainDB: both copy paths re-raise it instead of logging and going on with
    a closed ImmutableDB.
    """

    async def _db_with_failing_append(self, tmp_path: Path) -> tuple[ChainDB, list]:
        from vibe.cardano.storage.immutable_db.api import FileSystemError
        from vibe.cardano.testing.chain_blocks import synth_chain

        db = _chain_db(open_volatile_db(), tmp_path, k=10)
        blocks = synth_chain(4)
        db.start_chain_sel_runner()
        for b in blocks:
            assert add(db, b).adopted is True

        def failing_append(_blk):
            raise FileSystemError(OSError("disk gone"))

        db.immutable_db.append_block = failing_append
        return db, blocks

    async def test_advance_immutable_reraises(self, tmp_path: Path) -> None:
        from vibe.cardano.storage.immutable_db.api import UnexpectedFailure

        db, blocks = await self._db_with_failing_append(tmp_path)
        try:
            with pytest.raises(UnexpectedFailure):
                await db.advance_immutable(blocks[1].slot)
        finally:
            db.stop_chain_sel_runner()

    async def test_maybe_advance_immutable_reraises(self, tmp_path: Path) -> None:
        from vibe.cardano.storage.immutable_db.api import UnexpectedFailure

        db, _blocks = await self._db_with_failing_append(tmp_path)
        try:
            # The state of a k=1 ChainDB whose copy has not run yet: the
            # fragment holds the newest k blocks (the fast path's trim in
            # add_block), so the older ones are below it and due for the
            # ImmutableDB. Lowering k alone leaves all 4 in the fragment and
            # nothing to copy.
            db._k = 1
            db._chain_fragment = db._chain_fragment[-1:]
            db._fragment_index = {e.block_hash: i for i, e in enumerate(db._chain_fragment)}
            assert [b.block_no for b in db._selected_chain_below_fragment(0)] == [1, 2, 3]
            with pytest.raises(UnexpectedFailure):
                await db._maybe_advance_immutable()
        finally:
            db.stop_chain_sel_runner()
