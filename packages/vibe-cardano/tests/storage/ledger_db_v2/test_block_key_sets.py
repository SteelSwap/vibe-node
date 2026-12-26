"""``getBlockKeySets`` of a ``HardForkBlock`` (m7.6.9b): the empty set for a body with no transactions.

The LedgerDB forker reads the block's keys before it applies the block
(``getBlockKeySets``; ``applyDiffForKeys`` over them). For the hard fork block
the HFC dispatches on the era (``GetBlockKeySets (HardForkBlock xs)``,
ouroboros-consensus ``HardFork/Combinator/Ledger.hs:286-296`` at ``88ae3dbc``),
and a Shelley-based era's keys are ``neededTxInsForBlock . shelleyBlockRaw``
(ouroboros-consensus-cardano ``src/shelley/Ouroboros/Consensus/Shelley/Ledger/Ledger.hs:620-628``):
the inputs of the body's transactions minus those the block itself creates
(cardano-ledger ``libs/cardano-ledger-core/src/Cardano/Ledger/Block.hs:99-109``
at ``8af7a3a9``). Over an empty ``txSeqBlockBodyL`` that is ``Set.empty``.

Evidence: the 109 blocks of the frozen 11.2.4 devnet chain
(``tests/conformance/vectors/block/devnet-conway-chain``), all Conway blocks
with an empty body, written by Haskell's db-synthesizer; and the M7.0.11a
``foreign-body.cbor``, a body with transactions from a Haskell node, grafted
onto a chain block's header, whose keys need the era transaction decoders of
M7.4.25.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import hard_fork_block
from vibe.cardano.ledger.eras.block import decode_block
from vibe.cardano.serialization.cardano_block import MIN_VERSION, decode_disk_block
from vibe.cardano.storage.ledger_db import ext_ledger as xl
from vibe.cardano.storage.volatile_db.hard_fork_codec import HardForkVolatileCodec
from vibe.tools.conformance.blockdiff import foreign_body, read_immutable

pytestmark = pytest.mark.golden

ROOT = Path(__file__).resolve().parents[5]
CHAIN = ROOT / "tests/conformance/vectors/block/devnet-conway-chain"


@pytest.fixture(scope="module")
def chain() -> list:
    return read_immutable(CHAIN / "immutable")


def _lenient_hard_fork_block(raw: bytes):  # noqa: ANN202
    """A ``HardForkBlock`` whose transaction parts stay raw slices (``RAW_TX_PARTS``).

    The strict codec refuses a body with transactions until the Conway
    transaction decoders are registered (m7.1.12b); ``neededTxInsForBlock``
    runs on a decoded block, so this builds one with the parts undecoded.
    """
    env = decode_full(MIN_VERSION, "CardanoBlock", decode_disk_block, raw)
    assert env.era_index == CardanoEra.CONWAY
    value = decode_full(
        ERA_PROT_VER_LOW["Conway"], "Block", lambda d: decode_block(d, "Conway"), env.raw
    )
    return hard_fork_block(env.era_index, value, env)


def test_every_devnet_block_reads_no_keys(chain: list) -> None:
    """``neededTxInsForBlock`` of an empty body is the empty set, for each of the 109 blocks."""
    codec = HardForkVolatileCodec()
    assert len(chain) == 109
    for b in chain:
        blk = codec.decode_disk(b.raw)
        assert blk.era_index == CardanoEra.CONWAY
        assert xl.get_block_key_sets(blk) == frozenset(), b.index
        assert xl.ExtLedgerApplyBlock(None).get_block_key_sets(blk) == frozenset()  # type: ignore[arg-type]
        # The same block as block fetch builds it (no getHeader method) reads no keys either.
        assert xl.get_block_key_sets(_lenient_hard_fork_block(b.raw)) == frozenset()


def test_a_body_with_transactions_still_needs_m7_4_25(chain: list) -> None:
    """A body with transactions needs the era's transaction decoders (``allInputsTxBodyF``)."""
    foreign = (CHAIN / "foreign-body.cbor").read_bytes()
    blk = _lenient_hard_fork_block(foreign_body(chain[9], foreign))
    assert len(blk.block.shelley_block_raw.block_body.abb_tx_bodies) > 0
    with pytest.raises(NotImplementedError, match="M7.4.25"):
        xl.get_block_key_sets(blk)


def test_a_raw_cardano_block_still_needs_m7_4_25(chain: list) -> None:
    """The envelope alone (``CardanoBlock``, era block as bytes) is unchanged: it raises."""
    env = decode_full(MIN_VERSION, "CardanoBlock", decode_disk_block, chain[1].raw)
    with pytest.raises(NotImplementedError, match="M7.4.25"):
        xl.get_block_key_sets(env)
