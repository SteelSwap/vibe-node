"""Copying to the ImmutableDB from Origin keeps the chain's first block.

A chain synced from genesis starts at block number 0. While the ImmutableDB
is empty (its tip is Origin), the first block ``copyToImmutableDB`` copies is
that block: Haskell copies the oldest blocks of the selected chain beyond
``k``, starting right after the ImmutableDB tip, and the block after Origin
is the chain's first (ChainDB/Impl/Background.hs:171-205). The VolatileDB is
then garbage-collected below the new ImmutableDB tip's slot
(Background.hs:453-460), so a block that was not copied is lost.

Found by the M7.2.6 devnet kill cycles: the devnet chain's block 0 was never
copied, and was gone once its VolatileDB file was collected.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from vibe.cardano.storage.chaindb import ChainDB
from vibe.cardano.storage.immutable import ImmutableDB
from vibe.cardano.storage.immutable_db.api import BlockComponent
from vibe.cardano.storage.ledger import LedgerDB
from vibe.cardano.testing.chain_blocks import add_inline, open_volatile_db, synth_block

K = 2
N_BLOCKS = 30


def test_first_block_of_a_chain_from_genesis_reaches_the_immutable_db(tmp_path: Path) -> None:
    imm = ImmutableDB(base_dir=tmp_path / "immutable", epoch_size=432_000)
    # One block per file: a copied block's file is collected at once, so a
    # block found nowhere was not copied.
    vol = open_volatile_db(tmp_path / "volatile", max_blocks_per_file=1)
    chain_db = ChainDB(imm, vol, LedgerDB(k=K), k=K)

    blocks = []
    prev = None
    for i in range(N_BLOCKS):  # block numbers 0.., slots 1..
        blk = synth_block(i + 1, i, prev, salt="origin")
        assert add_inline(chain_db, blk).adopted
        blocks.append(blk)
        prev = blk.hash

    async def in_immutable(h: bytes) -> bool:
        return await imm.get_block(h) is not None

    def in_volatile(h: bytes) -> bool:
        return vol.get_block_component(BlockComponent.GET_RAW_BLOCK, h) is not None

    first = blocks[0]
    assert asyncio.run(in_immutable(first.hash)), "block 0 was never copied to the ImmutableDB"
    lost = [
        b.block_no
        for b in blocks
        if not asyncio.run(in_immutable(b.hash)) and not in_volatile(b.hash)
    ]
    assert lost == []
    # Everything but the newest k blocks is in the ImmutableDB.
    copied = [b.block_no for b in blocks if asyncio.run(in_immutable(b.hash))]
    assert copied == list(range(N_BLOCKS - K))
    chain_db.close()
