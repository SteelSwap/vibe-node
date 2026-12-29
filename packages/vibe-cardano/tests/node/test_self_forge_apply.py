"""M7.6.9d: a forged block goes to the ChainDB through ``addBlockAsync``.

Haskell's ``addBlockToChainDB`` (ouroboros-consensus-diffusion
NodeKernel/Forge.hs:274-323 at 88ae3dbc): the forged block goes to
``addBlockAsync chainDB noPunish newBlock`` ("there's no way to punish
yourself") and the forge thread waits for ``blockProcessed``. Unless the result
is ``SuccesfullyAddedBlock (blockPoint newBlock)``, ``getIsInvalidBlock`` of its
hash decides: no reason traces ``TraceDidntAdoptBlock``, a reason
``TraceForgedInvalidBlock slot newBlock reason``; otherwise
``TraceAdoptedBlock``. No post-adoption bookkeeping runs anywhere else: the
ledger state, the stake and the nonces are ChainSel's (the 5 s barrier and the
apply on the receive thread are gone).

Evidence: the node's own ported ChainDB over the frozen 11.2.4 devnet database
rejects a block whose issuer no ledger elects, and the forge thread, on its own
event loop, gets ``TraceForgedInvalidBlock`` with the ChainDB's reason while
the tip stays at 1812; a fake ChainDB answers the three other outcomes.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import HardForkBlock
from vibe.cardano.crypto.kes import CARDANO_KES_DEPTH, kes_keygen
from vibe.cardano.forge.api import BlockContext
from vibe.cardano.forge.block import era_block_envelope
from vibe.cardano.forge.trace import (
    TraceAdoptedBlock,
    TraceDidntAdoptBlock,
    TraceForgedInvalidBlock,
)
from vibe.cardano.network.block import Point
from vibe.cardano.node.forge_loop import add_block_to_chain_db, get_block_context
from vibe.cardano.storage.chain_db.api import FailedToAddBlock, SuccesfullyAddedBlock

from .forge_harness import DEVNET_TIP_SLOT, FakeChainDb, forge_on, with_devnet_chain_db

SLOT = 120


def _forged(slot: int = SLOT) -> Any:
    ctx = BlockContext(8, Point(slot=slot - 1, hash=b"\x11" * 32))
    return forge_on(slot, ctx, kes_keygen(CARDANO_KES_DEPTH))


def _add(chain_db: Any, forged: Any) -> tuple[bool, list[Any]]:
    traces: list[Any] = []
    loop = asyncio.new_event_loop()
    try:
        ok = add_block_to_chain_db(traces.append, chain_db, loop, SLOT, forged)
    finally:
        loop.close()
    return ok, traces


@pytest.mark.golden
def test_the_nodes_chain_db_rejects_a_block_no_ledger_elects(tmp_path: Path) -> None:
    """``addBlockAsync`` on the ported ChainDB, from a loop that is not ChainSel's:
    ChainSel marks the block invalid, the forge traces ``TraceForgedInvalidBlock``
    with that reason, and the tip does not move.
    """

    def body(_config: Any, chain_db: Any) -> Any:
        slot = DEVNET_TIP_SLOT + 3
        ctx = get_block_context(chain_db, slot)
        assert isinstance(ctx, BlockContext)
        forged = forge_on(slot, ctx, kes_keygen(CARDANO_KES_DEPTH))
        traces: list[Any] = []
        loop = asyncio.new_event_loop()
        try:
            ok = add_block_to_chain_db(traces.append, chain_db, loop, slot, forged)
        finally:
            loop.close()
        reason = chain_db.get_is_invalid_block().forget_fingerprint(forged.block.block_hash)
        return ok, traces, chain_db.get_tip_point(), reason, forged

    ok, traces, tip, reason, forged = with_devnet_chain_db(tmp_path, body)
    assert ok is False
    assert reason is not None
    assert traces == [TraceForgedInvalidBlock(DEVNET_TIP_SLOT + 3, forged, reason)]
    assert tip.slot == DEVNET_TIP_SLOT


def test_the_block_is_the_hard_fork_block_of_its_era_with_no_punishment() -> None:
    forged = _forged()
    cdb = FakeChainDb(lambda: SLOT)
    ok, traces = _add(cdb, forged)
    assert ok is True
    ((punish, blk),) = cdb.added
    assert asyncio.run(punish.enact(None)) is None  # noPunishment
    assert isinstance(blk, HardForkBlock)
    assert blk.era_index == CardanoEra.CONWAY
    assert blk.block is forged.shelley_block
    assert blk.envelope == era_block_envelope(forged.era, forged.shelley_block)
    assert traces == [TraceAdoptedBlock(SLOT, forged, ())]


def test_another_tip_is_didnt_adopt() -> None:
    """``SuccesfullyAddedBlock`` of another point (the block lost chain selection)."""
    forged = _forged()
    cdb = FakeChainDb(
        lambda: SLOT, result=lambda _b: SuccesfullyAddedBlock(Point(slot=SLOT, hash=b"\x99" * 32))
    )
    ok, traces = _add(cdb, forged)
    assert ok is False
    assert traces == [TraceDidntAdoptBlock(SLOT, forged)]


def test_failed_to_add_without_a_reason_is_didnt_adopt() -> None:
    cdb = FakeChainDb(lambda: SLOT, result=lambda _b: FailedToAddBlock("closed"))
    forged = _forged()
    ok, traces = _add(cdb, forged)
    assert ok is False
    assert traces == [TraceDidntAdoptBlock(SLOT, forged)]


def test_an_invalid_block_is_forged_invalid_with_the_chain_dbs_reason() -> None:
    forged = _forged()
    h = (
        HardForkBlock(
            int(forged.era),
            forged.shelley_block,
            era_block_envelope(forged.era, forged.shelley_block),
        )
        .get_header_fields()
        .hash
    )
    cdb = FakeChainDb(
        lambda: SLOT,
        result=lambda _b: SuccesfullyAddedBlock(Point(slot=SLOT - 1, hash=b"\x11" * 32)),
    )
    cdb.invalid[h] = "the reason"
    ok, traces = _add(cdb, forged)
    assert ok is False
    assert traces == [TraceForgedInvalidBlock(SLOT, forged, "the reason")]
