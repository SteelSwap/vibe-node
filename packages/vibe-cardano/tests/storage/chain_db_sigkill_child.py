"""Child process of ``test_killcheck.py``: the node's ChainDB under SIGKILL.

Usage::

    python chain_db_sigkill_child.py <db dir> <node configuration> <chain file> \
        run|finish|tip [<VolatileDB blocks per file>]

It opens the ChainDB as the node's boot does since M7.6.9d
(``node/run.py`` ``_open_node``): ``openChainDB`` (``open_chain_db``) with
``protocolInfoCardano`` of the node configuration, ``stdMkChainDbHasFS`` of
the database path, the node's ChainDB tracer (``node/chain_db_trace.py``) and
``maybeValidateAll False`` (every start here follows a kill, so the
ImmutableDB and the VolatileDB are validated in full, Node.hs:516-522). The
ChainDB's background threads (``addBlockRunner``, copy to the ImmutableDB,
garbage collection, the snapshot runner) run on the registry, as in the node.

``tip`` prints ``tip <hash hex>`` (``-`` at genesis) and exits. ``run`` prints
``ready <index>``, then gives the chain file's blocks from the one after the
restored tip to ``addBlockAsync`` one at a time (decoded with the node's HFC
disk codec, ``noPunishment``), and writes each block's hash on its own line
only after ``blockProcessed`` returned. After the last block it closes the
ChainDB (the registry runs ``closeDB``) and prints ``done <tip hash hex>``.

``finish`` runs as ``run``, then, before the close, waits (at most
``SETTLE_TIMEOUT_S``) until the background threads have copied the chain's
immutable blocks and garbage-collected the VolatileDB for them
(:func:`wait_for_copy_and_gc`). ``test_killcheck.py`` gives it to the child
it lets finish, never to one it SIGKILLs (that one runs ``run``, unchanged).
This follows the discipline of Haskell's ChainDB tests, not a fix of the
node: the q-s-m test opens the ChainDB without its background tasks
(``openDBInternal args False``, Test/Ouroboros/Storage/ChainDB/StateMachine.hs:448,
which then starts only the add-block runner, ``intAddBlockRunner``, :449-450)
and copies and collects as explicit commands (``persistBlks``, :553-559), so
no ``closeDB`` there ever cancels a copy or a GC in the middle of a write. Here the
threads run, and a ``closeDB`` that cancels the GC runner inside
``garbageCollect`` poisons the VolatileDB's lock with ``AsyncCancelled``
(``modifyOpenState``'s ``putSt`` poisons on any exception but ``ApiMisuse``,
Storage/VolatileDB/Impl/State.hs:160-197), so ``closeDBImpl``'s
``withWriteAccess`` throws ``ClosedDBError`` (Storage/VolatileDB/Impl.hs:245-257)
and the child exits 1, as cardano-node would; a snapshot runner cancelled in
an ImmutableDB append leaves a partial chunk. Both are what Haskell does on
such a close (the SIGKILL test accepts the first as an unclean stop); the
wait only keeps them out of the run the fixture needs to end clean. When the wait
times out the child names the unmet condition on stderr and exits 3 at once,
without the close (the database is left as after a kill).

``finish`` needs the last argument: with Haskell's default ``cdbsGcDelay`` of
60 s no GC would run within the wait.

The chain file is a sequence of ``[4-byte big-endian length][disk block]``.
The optional last argument sets ``volMaxBlocksPerFile`` (default Haskell's
1000, ``defaultArgs``, VolatileDB/Impl.hs:179-189) and, with it, ``cdbsGcDelay``
0 and ``cdbsGcInterval`` 10 ms (defaults 60 s and 10 s, ``defaultSpecificArgs``,
ChainDB/Impl/Args.hs:105-139),
so that the garbage collection removes the files whose blocks were copied to
the ImmutableDB within the short chain, as the Haskell storage tests shorten
them.

With ``VIBE_TRACE_ADD_BLOCK=1`` in the environment the tracer logs every
change of the selected chain to stderr in the node's line format, which
``test_killcheck.py`` reads as the devnet harness reads the node's log.

Haskell: ``openChainDB`` (ouroboros-consensus-diffusion
``Ouroboros/Consensus/Node.hs:850-883``), ``addBlockAsync`` and
``blockProcessed`` (Storage/ChainDB/API.hs:180-204, 556-573).
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
import random
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import CodeType
from typing import Any

#: The bound of ``finish``'s wait for the copy and the GC: they take a few
#: milliseconds once the last block is added, seconds on a loaded host.
SETTLE_TIMEOUT_S = 60.0
#: The name of ``copyToImmutableDBRunner``'s thread (its label in ``launch_bg_tasks``).
COPY_RUNNER_THREAD = "ChainDB.copyToImmutableDBRunner"
_CONDITION_WAIT = threading.Condition.wait.__code__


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


class GcLog:
    """The slots of the ``ScheduledGC`` and ``PerformedGC`` events the ChainDB traced, in order.

    The background threads append through :meth:`tracer`; the main thread
    only reads. Appending to a list takes no lock a thread could keep: a
    ``closeDB`` cancels the threads with ``PyThreadState_SetAsyncExc``
    (``vibe.core.resource_registry``), which can land just after a lock's
    ``acquire`` and leave it held, and a thread waiting for that lock would
    then not be cancelled. So no ``threading.Condition``: the main thread
    polls (:func:`wait_for_copy_and_gc`).
    """

    def __init__(self) -> None:
        self.scheduled: list[int] = []
        self.performed: list[int] = []

    def tracer(self, inner: Callable[[object], None]) -> Callable[[object], None]:
        """``inner``, then record a ``TraceGCEvent``'s slot.

        After ``inner``, so that once the main thread sees a ``PerformedGC``
        the GC thread is past its tracer (``garbageCollectBlocks`` traces
        ``PerformedGC`` last, Storage/ChainDB/Impl/Background.hs:453-458;
        :func:`~vibe.cardano.storage.chain_db.background.garbage_collect_blocks`).
        """
        from vibe.cardano.storage.chain_db.types import PerformedGC, ScheduledGC, TraceGCEvent

        def trace(ev: object) -> None:
            inner(ev)
            if isinstance(ev, TraceGCEvent):
                if isinstance(ev.event, PerformedGC):
                    self.performed.append(ev.event.slot)
                elif isinstance(ev.event, ScheduledGC):
                    self.scheduled.append(ev.event.slot)

        return trace


def thread_waits_in(name: str, caller: CodeType) -> bool:
    """Whether a live thread called ``name`` is blocked in ``threading.Condition.wait`` called from ``caller``.

    Read from the thread's current stack (``sys._current_frames``): the
    ``Condition.wait`` frame must be directly below a frame of ``caller``. A
    thread about to wait, or just woken and past the wait, is not waiting.
    """
    frames = sys._current_frames()
    for thread in threading.enumerate():
        if thread.name != name or thread.ident is None:
            continue
        frame = frames.get(thread.ident)
        while frame is not None:
            back = frame.f_back
            if frame.f_code is _CONDITION_WAIT and back is not None and back.f_code is caller:
                return True
            frame = back
    return False


def copy_runner_parked(cdb: Any) -> bool:
    """Whether ``copyToImmutableDBRunner`` waits for blocks to copy and none are there.

    Under ``cdbChain``'s lock: ``cdbChain`` is no longer than its volatile
    suffix (the runner's ``check $ AF.length curChain > AF.length
    curChainVolSuffix`` is false, Background.hs:273-276), and the runner's
    thread is in the ``Condition.wait`` of that wait (``ChainVar.wait``). The
    runner checks under the same lock, so holding it, the runner is either in
    that wait (it released the lock there and will check again) or somewhere
    else in its round; only the first counts. Once the last block is added
    nothing but a copy changes ``cdbChain``, so its next check fails too and
    it schedules no further GC.
    """
    from vibe.cardano.storage.chain_db.chain_sel_types import ChainVar
    from vibe.cardano.storage.chain_db.query import get_current_chain

    with cdb.cdb_chain.lock:
        if cdb.cdb_chain.read().ic_without_time.length() > get_current_chain(cdb).length():
            return False
        return thread_waits_in(COPY_RUNNER_THREAD, ChainVar.wait.__code__)


def wait_for_copy_and_gc(
    imm_tip: Callable[[], Any],
    anchor: Callable[[], Any],
    slot_of: Callable[[Any], int | None],
    log: GcLog,
    parked: Callable[[], bool],
    *,
    timeout: float = SETTLE_TIMEOUT_S,
    poll: float = 0.01,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> str | None:
    """Wait until the copy to the ImmutableDB and its GC are done; ``None``, or why not.

    Done when (a) the ImmutableDB tip (``imm_tip``) is the anchor of the
    current chain (``anchor``, ``getCurrentChain``'s anchor: every block
    older than the ``k`` newest is copied, so ``copyToImmutableDBRunner``
    has nothing left, Background.hs:271-285), and (b) the tip is Origin
    (``scheduleGC' Origin = return ()``, :288) or a ``PerformedGC`` slot is
    at least the tip's slot (``slot_of``; the GC for the copy's tip,
    ``scheduleGC' gcSlotNo``, :285, has run). The copy runner's rounds
    schedule strictly increasing slots, each the ImmutableDB tip slot after
    its copy, so no GC can be pending after the one for the tip.

    Also done when (a) holds, the copy runner is parked (``parked``, see
    :func:`copy_runner_parked`) and then the last ``ScheduledGC`` slot is the
    last ``PerformedGC`` slot (or neither was traced): no GC is pending and
    none will be scheduled. That happens when the snapshot runner copied the
    last blocks: ``snapshotRunner`` runs ``void $ copyToImmutableDB cdb``
    (:380) and schedules no GC, and the copy runner may never see them to
    copy. (When it does see them, its round copies nothing and schedules the
    GC for the tip, and (b) waits for it.) The VolatileDB then keeps blocks
    below the tip slot until the next GC.

    Polls every ``poll`` seconds; after ``timeout`` it returns a message that
    names the unmet condition with both values.
    """
    deadline = clock() + timeout
    while True:
        now = clock()
        tip, anc = imm_tip(), anchor()
        copied = tip == anc
        tip_slot = slot_of(tip)
        performed = max(log.performed, default=None)
        collected = tip_slot is None or (performed is not None and performed >= tip_slot)
        if copied and collected:
            return None
        is_parked = copied and parked()
        # Read after ``parked``: a parked runner's last ScheduledGC is already traced.
        last_scheduled = log.scheduled[-1] if log.scheduled else None
        last_performed = log.performed[-1] if log.performed else None
        if is_parked and last_scheduled == last_performed:
            return None
        if now >= deadline:
            unmet = []
            if not copied:
                unmet.append(f"ImmutableDB tip {tip!r} is not the current chain's anchor {anc!r}")
            if not collected:
                unmet.append(
                    f"PerformedGC slot {performed} is below the ImmutableDB tip slot {tip_slot}"
                    f" (last ScheduledGC slot {last_scheduled}, last PerformedGC slot"
                    f" {last_performed}, copy runner parked: {is_parked})"
                )
            return f"copy and GC not done within {timeout} s: " + "; ".join(unmet)
        sleep(poll)


def main() -> None:
    db, config, chain_file, mode = (
        Path(sys.argv[1]),
        Path(sys.argv[2]),
        Path(sys.argv[3]),
        sys.argv[4],
    )
    blocks_per_file = int(sys.argv[5]) if len(sys.argv) > 5 else None
    if mode == "finish" and blocks_per_file is None:
        sys.exit("finish needs <VolatileDB blocks per file>: it sets cdbsGcDelay 0")
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    # The node logs at INFO (node/__main__.py); the trace is an INFO line.
    logging.getLogger("vibe.cardano.node.chain_db_trace").setLevel(logging.INFO)

    from vibe.cardano.network.block import Origin
    from vibe.cardano.node import chain_db_open as cdo
    from vibe.cardano.node.chain_db_trace import node_chain_db_tracer
    from vibe.cardano.storage.chain_db.api import no_punishment
    from vibe.cardano.storage.chain_db.args import default_args
    from vibe.cardano.storage.chain_db.types import get_env
    from vibe.cardano.storage.immutable_db.api import get_tip_point as imm_get_tip_point
    from vibe.cardano.storage.volatile_db.hard_fork_codec import HardForkVolatileCodec
    from vibe.cardano.storage.volatile_db.types import mk_blocks_per_file
    from vibe.core.resource_registry import with_registry
    from vibe.tools.conformance.blockdiff import devnet_protocol_info

    chain = read_chain(chain_file)
    codec = HardForkVolatileCodec()
    blocks = [codec.decode_disk(raw) for raw in chain]
    index = {bytes(b.get_header_fields().hash): i for i, b in enumerate(blocks)}
    pinfo, storage = devnet_protocol_info(config)
    db.mkdir(parents=True, exist_ok=True)
    mk_has_fs = cdo.std_mk_chain_db_has_fs(db)
    defaults = default_args()
    if blocks_per_file is not None:
        defaults = dataclasses.replace(
            defaults,
            specific=dataclasses.replace(defaults.specific, gc_delay=0, gc_interval=10**10),
            vol_overrides={
                **defaults.vol_overrides,
                "max_blocks_per_file": mk_blocks_per_file(blocks_per_file),
            },
        )

    gc_log = GcLog()
    # Only ``finish`` records the GC events: ``run`` keeps the node's tracer alone.
    tracer = node_chain_db_tracer()
    if mode == "finish":
        tracer = gc_log.tracer(tracer)
    with with_registry() as reg:
        chain_db, _args = cdo.open_chain_db(
            reg,
            pinfo.pinfo_config,
            pinfo.pinfo_init_ledger,
            mk_has_fs,
            mk_has_fs,
            storage,
            snapshot_delay_rng=random.Random(0),
            def_args=cdo.update_chain_db_defaults(defaults, tracer=tracer),
            customise=cdo.maybe_validate_all(False),
        )
        tip = chain_db.get_tip_point()
        tip_hash = getattr(tip, "hash", None)
        if mode == "tip":
            say(f"tip {bytes(tip_hash).hex() if tip_hash is not None else '-'}")
            return
        start = index[bytes(tip_hash)] + 1 if tip_hash is not None else 0
        say(f"ready {start}")

        async def add_all() -> None:
            for blk in blocks[start:]:
                promise = await chain_db.add_block_async(no_punishment(), blk)
                await promise.block_processed()
                say(bytes(blk.get_header_fields().hash).hex())

        asyncio.run(add_all())
        if mode == "finish":
            cdb = get_env(chain_db.handle, lambda env: env)
            unmet = wait_for_copy_and_gc(
                lambda: imm_get_tip_point(cdb.cdb_immutable_db),
                lambda: chain_db.get_current_chain().anchor_point(),
                lambda pt: None if isinstance(pt, Origin) else pt.slot,
                gc_log,
                lambda: copy_runner_parked(cdb),
            )
            if unmet is not None:
                os.write(2, (unmet + "\n").encode())
                os._exit(3)
        tip = chain_db.get_tip_point()
    say(f"done {bytes(tip.hash).hex()}")


if __name__ == "__main__":
    main()
