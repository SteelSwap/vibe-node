"""Orderly shutdown of the run shell's threads and storage.

Covers, in-process (the process-level signal and marker behaviour is in
``test_run_shell.py``):

    - a linked thread's failure ends the shell's wait with
      ``ExceptionInLinkedThread``, after the other threads saw the shutdown
      event and stopped, and after the registry freed the ChainDB's
      ``closeDB`` (allocated before the threads, so freed after them);
    - a thread that ignores the shutdown event is cancelled by the registry;
    - ``ensure_validate_all`` sets Haskell's two policies;
    - ``chain_db.close()`` leaves the legacy storage reopenable.

Haskell reference:
    ``Ouroboros.Consensus.Node.runWith`` (Node.hs:467-547): ``withRegistry``
    around the node; ``ChainDB.Impl.Args.ensureValidateAll`` (Args.hs:162-175).
"""

from __future__ import annotations

import re
import threading
import time
from pathlib import Path

import pytest

from vibe.cardano.node.run import NodeThreads, _run_threads_until_exception
from vibe.cardano.storage.chain_db.args import default_args, ensure_validate_all
from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs
from vibe.cardano.storage.immutable_db.types import ValidationPolicy
from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs
from vibe.cardano.storage.volatile_db.types import BlockValidationPolicy
from vibe.core.resource_registry import ExceptionInLinkedThread, with_registry


def _run_on_registry(log: list[str], start: object) -> None:
    """``_run_threads_until_exception`` on a registry holding a stand-in ``closeDB``."""
    first_box: list[BaseException] = []
    with with_registry() as registry:
        # ``openDBInternal`` allocates closeDB in the registry before the node threads.
        registry.allocate(lambda _rid: None, lambda _db: log.append("closeDB"))
        _run_threads_until_exception(registry, start, first_box)  # type: ignore[arg-type]


def test_linked_failure_stops_threads_then_closes_chain_db() -> None:
    log: list[str] = []

    def start(threads: NodeThreads) -> None:
        def idle() -> None:
            threads.shutdown.wait()
            log.append("idle stopped")

        def crash() -> None:
            time.sleep(0.05)
            raise ValueError("boom")

        threads.fork_linked_thread("idle", idle)
        threads.fork_linked_thread("crash", crash)

    started = time.monotonic()
    with pytest.raises(ExceptionInLinkedThread) as info:
        _run_on_registry(log, start)
    assert time.monotonic() - started < 2.0
    assert info.value.label == "crash"
    assert isinstance(info.value.exception, ValueError)
    assert log == ["idle stopped", "closeDB"]


def test_thread_ignoring_shutdown_is_cancelled() -> None:
    log: list[str] = []
    release = threading.Event()

    def start(threads: NodeThreads) -> None:
        def stubborn() -> None:
            while not release.is_set():
                time.sleep(0.01)

        def crash() -> None:
            raise ValueError("boom")

        threads.fork_linked_thread("stubborn", stubborn)
        threads.fork_linked_thread("crash", crash)

    started = time.monotonic()
    try:
        with pytest.raises(ExceptionInLinkedThread):
            _run_on_registry(log, start)
    finally:
        release.set()
    # 1 s orderly grace, then the registry's cancel (at most 1 s more).
    assert time.monotonic() - started < 3.0
    assert log == ["closeDB"]


def test_ensure_validate_all() -> None:
    default = default_args()
    # The stores' defaults: ImmutableDB/Impl.hs:178, VolatileDB/Impl.hs:188.
    assert "validation_policy" not in default.imm_overrides
    assert "validation_policy" not in default.vol_overrides
    imm_default = ImmutableDbArgs.__dataclass_fields__["validation_policy"].default
    vol_default = VolatileDbArgs.__dataclass_fields__["validation_policy"].default
    assert imm_default is ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK
    assert vol_default is BlockValidationPolicy.NO_VALIDATION
    full = ensure_validate_all(default)
    assert full.imm_overrides["validation_policy"] is ValidationPolicy.VALIDATE_ALL_CHUNKS
    assert full.vol_overrides["validation_policy"] is BlockValidationPolicy.VALIDATE_ALL
    assert ensure_validate_all(full) == full
    assert [p.value for p in ValidationPolicy] == _constructors(
        "ImmutableDB/Impl/Types.hs", "ValidationPolicy"
    )
    assert [p.value for p in BlockValidationPolicy] == _constructors(
        "VolatileDB/Impl/Types.hs", "BlockValidationPolicy"
    )


_STORAGE = (
    Path(__file__).resolve().parents[4]
    / "vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus"
    / "Ouroboros/Consensus/Storage"
)


def _constructors(path: str, data: str) -> list[str]:
    """The constructors of a plain enumeration ``data`` in a vendored module."""
    src = (_STORAGE / path).read_text()
    m = re.search(rf"^data {data}\n(.*?)^  deriving", src, re.M | re.S)
    assert m, data
    body = re.sub(r"--.*", "", m.group(1))
    return re.findall(r"^\s*[=|]\s*(\w+)", body, re.M)


@pytest.mark.asyncio
async def test_chaindb_not_corrupted_after_shutdown(tmp_path: Path) -> None:
    """Write blocks to ChainDB, trigger shutdown, verify ChainDB reopens with valid tip.

    This tests that chain_db.close() leaves the storage in a consistent
    state that can be reopened and queried.

    Haskell reference:
        Ouroboros.Consensus.Storage.ChainDB.API.closeDB
    """
    from vibe.cardano.network.block import ORIGIN
    from vibe.cardano.storage.chaindb import ChainDB
    from vibe.cardano.storage.ledger import LedgerDB
    from vibe.cardano.testing.chain_blocks import (
        add,
        open_immutable_db,
        open_volatile_db,
        synth_chain,
    )

    # Create real storage instances in tmp_path
    immutable_db = open_immutable_db(tmp_path / "immutable")
    volatile_db = open_volatile_db(tmp_path / "volatile")
    ledger_db = LedgerDB(k=2160, snapshot_dir=tmp_path / "ledger-snapshots")

    chain_db = ChainDB(
        immutable_db=immutable_db,
        volatile_db=volatile_db,
        ledger_db=ledger_db,
        k=2160,
    )
    chain_db.start_chain_sel_runner()

    # Add a few blocks
    blocks = synth_chain(5, start_slot=10, slot_step=10)
    for b in blocks:
        add(chain_db, b)

    # Verify tip before shutdown
    tip = await chain_db.get_tip()
    assert tip is not None, "ChainDB should have a tip after adding blocks"
    tip_slot, tip_hash, tip_block_number = tip
    assert tip_slot == 50
    assert tip_block_number == 5

    # Simulate shutdown: stop chain sel runner and close ChainDB
    chain_db.stop_chain_sel_runner()
    chain_db.close()
    assert chain_db.is_closed, "ChainDB should report as closed"

    # Reopen with fresh instances pointing to the same directories
    immutable_db_2 = open_immutable_db(tmp_path / "immutable")
    volatile_db_2 = open_volatile_db(tmp_path / "volatile")
    ledger_db_2 = LedgerDB(k=2160, snapshot_dir=tmp_path / "ledger-snapshots")

    chain_db_2 = ChainDB(
        immutable_db=immutable_db_2,
        volatile_db=volatile_db_2,
        ledger_db=ledger_db_2,
        k=2160,
    )

    # The VolatileDB wrote every block before add_block returned, so the
    # reopened ChainDB restores the same tip from disk.
    assert not chain_db_2.is_closed, "Reopened ChainDB should not be closed"
    assert await chain_db_2.initial_chain_selection() == 5
    assert await chain_db_2.get_tip() == (50, blocks[-1].hash, 5)

    # Verify the immutable DB is still functional (not corrupted)
    # Even if there are no immutable blocks yet (k=2160 >> 5 blocks added),
    # the DB should open without errors.
    # With only 5 blocks and k=2160, nothing is immutable yet. The key
    # assertion: no exception was raised opening the DB after shutdown.
    assert immutable_db_2.get_tip() is ORIGIN

    chain_db_2.close()
