"""Child process of ``test_chaindb_sigkill.py``: a node's storage under SIGKILL.

Usage::

    python chaindb_sigkill_child.py <db dir> <chain file> <k> run|tip

It opens the storage the way the node does (``node/run.py``
``_legacy_async_init``): the ImmutableDB, the Haskell-format VolatileDB from
``_open_volatile_db``, the ChainDB, ``_restore_selected_chain``
(``initial_chain_selection``, and the ImmutableDB tip as the chain tip when no
volatile block extends it), the Praos state from genesis, and
``_reconcile_praos_cache`` on ``praos_state.cache.json``, which is then loaded
as the state at the tip (the cache load of ``_legacy_async_init``, without its
epoch-freshness check). A Mithril snapshot counts as configured, so a cache
that does not match the restored chain is renamed to ``.stale``.

``tip`` prints ``tip <hash hex>`` and exits. ``run`` prints ``ready <index>``,
then adds the chain file's blocks from the one after the restored tip, one at a
time through ``ChainDB.add_block`` (the chain-selection runner thread, as for a
fetched block), and writes each block's hash on its own line only after
``add_block`` returned. After the last block it closes the ChainDB and prints
``done <tip hash hex>``.

The chain file is a sequence of ``[4-byte big-endian length][disk block]``.

With ``VIBE_TRACE_ADD_BLOCK=1`` in the environment the ChainDB gets the node's
adoption tracer (``node/run.py``), which logs every change of the selected
chain to stderr, as the node does; ``test_killcheck.py`` reads those lines.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path

#: Preview's slotsPerKESPeriod, epochLength and activeSlotsCoeff
#: (shelley-genesis.json).
SLOTS_PER_KES_PERIOD = 129_600
EPOCH_LENGTH = 86_400
ACTIVE_SLOT_COEFF = 0.05
#: The ImmutableDB's chunk size (preview's 10k) and the fixture chain's first chunk.
IMM_CHUNK_SIZE = 4320
IMM_FIRST_CHUNK = 30380
#: The initial nonce of the test chain (any 32 bytes).
GENESIS_SEED = bytes(range(32))


def read_chain(path: Path) -> list[bytes]:
    data = path.read_bytes()
    out, pos = [], 0
    while pos < len(data):
        n = int.from_bytes(data[pos : pos + 4], "big")
        out.append(data[pos + 4 : pos + 4 + n])
        pos += 4 + n
    return out


def say(line: str) -> None:
    """One write per line, so a kill never leaves half a line behind."""
    os.write(1, (line + "\n").encode())


async def open_storage(base: Path, k: int):
    from vibe.cardano.consensus.praos_state import PraosState
    from vibe.cardano.node.run import (
        _open_volatile_db,
        _reconcile_praos_cache,
        _restore_selected_chain,
    )
    from vibe.cardano.storage.chaindb import ADD_BLOCK_TRACE_ENV, ChainDB, log_add_block_event
    from vibe.cardano.storage.ledger import LedgerDB
    from vibe.cardano.testing.chain_blocks import open_immutable_db

    # Preview's chunk size (10k); an empty DB starts at the fixture's first
    # chunk, as a Mithril-restored one already holds the chunks before it.
    immutable_db = open_immutable_db(
        base / "immutable", chunk_size=IMM_CHUNK_SIZE, first_chunk=IMM_FIRST_CHUNK
    )
    volatile_db = _open_volatile_db(base / "volatile", SLOTS_PER_KES_PERIOD)
    tracer = log_add_block_event if os.environ.get(ADD_BLOCK_TRACE_ENV) == "1" else None
    chain_db = ChainDB(
        immutable_db, volatile_db, LedgerDB(k=k), k=k, db_path=base, add_block_tracer=tracer
    )
    restored = await _restore_selected_chain(chain_db, immutable_db)
    chain_db.init_praos_state(GENESIS_SEED, EPOCH_LENGTH, k, ACTIVE_SLOT_COEFF)
    cache = base / PraosState.PERSIST_FILENAME
    await _reconcile_praos_cache(chain_db, immutable_db, cache, restored, can_rebuild=True)
    if cache.exists():
        cached = PraosState.load(cache)
        assert cached is not None
        chain_db._ledger_seq._anchor_state = cached
        chain_db._ledger_seq._checkpoints.clear()
    return chain_db


def main() -> None:
    base, chain_file, k, mode = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    # The node logs at INFO (node/__main__.py); the trace is an INFO line.
    logging.getLogger("vibe.cardano.storage.chaindb.trace").setLevel(logging.INFO)

    from vibe.cardano.consensus.hardfork.cardano.eras import era_of_block_tag
    from vibe.cardano.network.block import BlockHash
    from vibe.cardano.serialization import legacy_cbor
    from vibe.cardano.serialization.block import decode_block_header_from_array
    from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block

    chain = read_chain(chain_file)
    chain_db = asyncio.run(open_storage(base, k))
    tip = chain_db._tip

    if mode == "tip":
        chain_db.close()
        say(f"tip {tip.block_hash.hex() if tip else '-'}")
        return

    index = {decode_cardano_disk_block(raw).get_header().hash: i for i, raw in enumerate(chain)}
    start = index[tip.block_hash] + 1 if tip is not None else 0
    say(f"ready {start}")
    chain_db.start_chain_sel_runner()
    for raw in chain[start:]:
        hdr = decode_cardano_disk_block(raw).get_header()
        prev = hdr.prev_hash.hash if isinstance(hdr.prev_hash, BlockHash) else b"\x00" * 32
        era_tag, block = legacy_cbor.loads(raw)
        vrf = decode_block_header_from_array(block, era_of_block_tag(era_tag)[0]).vrf_output
        chain_db.add_block(hdr.slot, hdr.hash, prev, hdr.block_no, raw, vrf_output=vrf)
        say(hdr.hash.hex())
    chain_db.stop_chain_sel_runner()
    tip = chain_db._tip
    chain_db.close()
    say(f"done {tip.block_hash.hex()}")


if __name__ == "__main__":
    main()
