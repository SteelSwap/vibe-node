"""Power loss at any time: every block ``add_block`` returned is on disk.

Haskell's ChainDB writes a block to the VolatileDB before chain selection
looks at it (``chainSelSync``,
vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/ChainSel.hs:450-457),
and ``putBlock`` is one unbuffered write
(VolatileDB/Impl.hs:376-397). So a block the ChainDB acknowledged survives a
SIGKILL of the process, and the next start selects the chain again from the
files.

A child process (``chaindb_sigkill_child.py``) opens the node's storage on a
temporary directory and adds a 460-block chain of real preview Conway blocks
(ImmutableDB fixture chunks 30380-30382) one by one, reporting each hash after
``add_block`` returns. It is SIGKILLed after a random delay, at least
``KILLS`` times with fixed seeds. After every kill, every reported block must
be in ``volatile/`` (byte-identical) or ``immutable/``. Once a child gets to
the end of the chain, a clean restart must select the chain's last block as
the tip; the next cycle starts on a fresh directory.

The first fixture block is put in the ImmutableDB first, so the chain hangs
off the immutable tip as after a Mithril import, with ``praos_state.cache.json``
holding the nonce state after that block, as the Mithril bootstrap leaves it.
``k`` is preview's 432, so the last blocks of each run also copy blocks to the
ImmutableDB.

The nonce state survives the kills too: the ChainDB writes the cache after the
block (and renames it into place), so a kill leaves it at most a few blocks
behind the blocks on disk, and the next start applies those blocks to it
(``node/run.py`` ``_reconcile_praos_cache``). After each complete chain the
cache must equal the state of a run without kills, and no cache may have been
set aside as stale.
"""

from __future__ import annotations

import random
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import era_of_block_tag
from vibe.cardano.consensus.praos_state import PraosState, genesis_praos_state
from vibe.cardano.network.block import BlockHash
from vibe.cardano.node.run import STALE_PRAOS_CACHE_SUFFIX
from vibe.cardano.serialization import legacy_cbor
from vibe.cardano.serialization.block import decode_block_header_from_array
from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block
from vibe.cardano.storage.immutable_db.api import BlockComponent
from vibe.cardano.storage.ledger_seq import LedgerSeq
from vibe.cardano.storage.volatile_db.types import Truncate
from vibe.cardano.testing.chain_blocks import (
    immutable_raw_block,
    open_immutable_db,
    open_volatile_db,
)

from .immutable_db.haskell_db import entries_of, fixture_bytes

CHILD = Path(__file__).with_name("chaindb_sigkill_child.py")
CHAIN_CHUNKS = (30380, 30381, 30382)
#: The child's IMM_CHUNK_SIZE: preview's 10k.
IMM_CHUNK_SIZE = 4320
KILLS = 100
K = 432
EPOCH_LENGTH = 86_400
#: The child's ACTIVE_SLOT_COEFF and GENESIS_SEED.
ACTIVE_SLOT_COEFF = 0.05
GENESIS_SEED = bytes(range(32))
#: The kill delay after the child is ready, uniform in [0, MAX_DELAY) seconds.
MAX_DELAY = 0.25
#: The bound on one child's start, from the spawn to its ``ready`` line.
#: A start is mostly the interpreter and its imports: measured at about
#: 1.2 s on the local machine and 3.4 s (at most 3.7 s) on a devnet host
#: sharing its CPUs with a full suite. A child that is not ready by then hangs.
READY_S = 30.0
#: The test's own pytest-timeout, a backstop only. The test runs about 150
#: children (``KILLS`` kills plus the runs that reach the chain's end), so a
#: total bound would measure the host's load, not the node: under two suites
#: the 150 starts went past the 600 s total it had. Each start has its own
#: bound (``READY_S``) and each run is killed within ``MAX_DELAY`` of it.
TOTAL_TIMEOUT_S = 3600


def fixture_chain() -> list[bytes]:
    out = []
    for chunk in CHAIN_CHUNKS:
        data = fixture_bytes(chunk, "chunk")
        offsets = [e.block_offset for e in entries_of(chunk)] + [len(data)]
        out.extend(data[a:b] for a, b in zip(offsets, offsets[1:], strict=False))
    return out


def _hash(raw: bytes) -> bytes:
    return decode_cardano_disk_block(raw).get_header().hash


def nonce_state(blocks: list[bytes]) -> PraosState:
    """The Praos state after ``blocks`` from the child's genesis state, with
    the VRF output the child passes to ``add_block``.
    """
    seq = LedgerSeq(
        genesis_praos_state(GENESIS_SEED, EPOCH_LENGTH, K, ACTIVE_SLOT_COEFF),
        GENESIS_SEED,
        max_rollback=len(blocks) + 1,
    )
    for raw in blocks:
        hdr = decode_cardano_disk_block(raw).get_header()
        prev = hdr.prev_hash.hash if isinstance(hdr.prev_hash, BlockHash) else b"\x00" * 32
        era_tag, block = legacy_cbor.loads(raw)
        vrf = decode_block_header_from_array(block, era_of_block_tag(era_tag)[0]).vrf_output
        seq = seq.extend(slot=hdr.slot, block_hash=hdr.hash, prev_hash=prev, vrf_output=vrf)
    return seq.tip_state()


def _open_imm(base: Path):
    """The ImmutableDB as the child opens it."""
    return open_immutable_db(
        base / "immutable", chunk_size=IMM_CHUNK_SIZE, first_chunk=CHAIN_CHUNKS[0]
    )


def _seed_immutable(base: Path, raw: bytes) -> None:
    imm = _open_imm(base)
    imm.append_block(decode_cardano_disk_block(raw))
    imm.close_db()
    nonce_state([raw]).save(base / PraosState.PERSIST_FILENAME)


def _child(base: Path, chain_file: Path, mode: str, stderr) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [sys.executable, str(CHILD), str(base), str(chain_file), str(K), mode],
        stdout=subprocess.PIPE,
        stderr=stderr,
    )


def _assert_durable(base: Path, reported: dict[bytes, bytes]) -> int:
    """Every reported block is in the VolatileDB (same bytes) or the ImmutableDB.

    Returns how many torn blocks the VolatileDB truncated when it opened.
    """
    truncated: list[Truncate] = []
    vol = open_volatile_db(
        base / "volatile",
        tracer=lambda ev: truncated.append(ev) if isinstance(ev, Truncate) else None,
    )
    imm = _open_imm(base)
    try:
        for block_hash, raw in reported.items():
            got = vol.get_block_component(BlockComponent.GET_RAW_BLOCK, block_hash)
            if got is None:
                slot = decode_cardano_disk_block(raw).get_header().slot
                got = immutable_raw_block(imm, slot, block_hash)
            assert got == raw, f"acknowledged block {block_hash.hex()} lost after SIGKILL"
    finally:
        vol.close_db()
        imm.close_db()
    return len(truncated)


@pytest.mark.slow
@pytest.mark.timeout(TOTAL_TIMEOUT_S)
def test_sigkill_never_loses_an_added_block(tmp_path: Path) -> None:
    chain = fixture_chain()
    assert len(chain) == 460
    expected_nonce_state = nonce_state(chain)
    by_hash = {_hash(raw): raw for raw in chain}
    chain_file = tmp_path / "chain.bin"
    chain_file.write_bytes(b"".join(len(r).to_bytes(4, "big") + r for r in chain))
    stderr = (tmp_path / "child.err").open("wb")

    kills = completed_runs = cycle = 0
    blocks_acknowledged = torn = 0
    while kills < KILLS:
        base = tmp_path / f"db{completed_runs}"
        _seed_immutable(base, chain[0])
        reported: dict[bytes, bytes] = {}
        done = False
        while not done:
            delay = random.Random(cycle).uniform(0, MAX_DELAY)
            cycle += 1
            proc = _child(base, chain_file, "run", stderr)
            assert proc.stdout is not None
            watchdog = threading.Timer(READY_S, proc.kill)
            watchdog.start()
            ready = proc.stdout.readline().decode()
            watchdog.cancel()
            assert ready.startswith("ready "), (
                f"child {cycle} not ready within {READY_S} s" if not ready else ready,
                (tmp_path / "child.err").read_text(),
            )
            timer = threading.Timer(delay, proc.kill)
            timer.start()
            lines = proc.stdout.read().decode().splitlines()
            timer.cancel()
            rc = proc.wait()
            for line in lines:
                if len(line) == 64:
                    h = bytes.fromhex(line)
                    reported[h] = by_hash[h]
                    blocks_acknowledged += 1
                elif line.startswith("done "):
                    done = True
            if rc == -9:
                kills += 1
            else:
                assert rc == 0 and done, (rc, (tmp_path / "child.err").read_text())
            torn += _assert_durable(base, reported)

        # The whole chain is on disk (a block added just before a kill is
        # not reported, and the next child resumes after it), and a clean
        # restart selects it.
        _assert_durable(base, {_hash(raw): raw for raw in chain[1:]})
        proc = _child(base, chain_file, "tip", stderr)
        out, _ = proc.communicate(timeout=60)
        assert proc.returncode == 0
        assert out.decode().strip() == f"tip {_hash(chain[-1]).hex()}"
        cache = base / PraosState.PERSIST_FILENAME
        assert not cache.with_name(cache.name + STALE_PRAOS_CACHE_SUFFIX).exists()
        assert PraosState.load(cache) == expected_nonce_state
        completed_runs += 1

    stderr.close()
    assert completed_runs >= 1
    caught_up = (tmp_path / "child.err").read_text().count("behind the restored tip")
    print(
        f"\n  {kills} SIGKILLs over {cycle} child runs, {completed_runs} complete chains, "
        f"{blocks_acknowledged} acknowledged adds, none lost; {torn} torn tails truncated; "
        f"nonce cache caught up after {caught_up} restarts and equal to the kill-free run"
    )
