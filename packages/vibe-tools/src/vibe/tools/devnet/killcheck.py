"""The kill-cycle checker: does a killed node's database hold what it adopted?

Invariant (``--mode process-kill``): **every adopted block survives a process
kill.** vibe-node's ChainDB writes each block to the VolatileDB before chain
selection looks at it (``put_block`` before chain selection, as Haskell's
``chainSelSync``, ChainSel.hs:450-457), so a block the node traced as adopted
(``TraceAddBlockEvent`` ``AddedToCurrentChain`` / ``SwitchedToAFork``,
``VIBE_TRACE_ADD_BLOCK=1``) has been handed to the kernel. Data written before
chain selection stays in the page cache when the process is killed, so after
the kill every such block must be in ``volatile/`` or ``immutable/``, and the
database must open without error. This is NOT the power-loss invariant: a
process kill never loses the page cache, a power loss does.

What it checks, on a copy (it never writes to its input):

1. The database directory is copied to a temporary directory, and the copy is
   opened with the node's own storage code, as the node's restart after a
   kill opens it (the last shutdown was not clean, so ``ensureValidateAll``,
   ChainDB/Impl/Args.hs:162-175): the ImmutableDB with
   ``ValidateAllChunks`` and the node's chunk size
   (``run.immutable_db_chunk_info``, the function behind
   ``node_immutable_db_chunk_info``: the Byron genesis's ``10 * k`` slots,
   HardFork/Combinator/Node/InitStorage.hs:21-28), the Haskell-format
   VolatileDB with ``ValidateAll`` and the node's other arguments
   (``node/run.py`` ``_open_volatile_db``: Haskell's ``defaultArgs``, a torn
   last block truncated and traced), both with ``nodeCheckIntegrity`` and
   its Byron ``BlockConfig`` from the Byron genesis (as
   ``node_byron_block_config``), the ChainDB, and the node's initial chain
   selection (``_restore_selected_chain``). Any exception there fails.
   Without ``--byron-genesis`` the chunk size is Shelley's ``10 * k`` (the
   same number on every Cardano network and the devnet) and a Byron block
   raises ``NoByronStorageConfig``.
2. The adoption trace is replayed (``vibe.tools.devnet.killcycle.replay``)
   into every block ever adopted, the selected chain at the kill, and the
   blocks known to have left the selected chain. Where a run's first event
   follows a block the trace never carried (a kill after that block's
   ``put_block`` and before its trace line), the block's parent is read from
   the copy, so the replay can join the runs: from the VolatileDB
   (``BlockInfo.biPrevHash``: the header's own predecessor hash, bound to
   the block's hash), else from the ImmutableDB, where the restart may have
   copied the block and garbage-collected its VolatileDB file (its header's
   predecessor hash, read at the block's point; the ImmutableDB is looked up
   by point, so its index is streamed once, on the first such block, from
   the oldest traced block it holds to its tip, into a map from hash to
   slot: see :func:`_parent_of`). ``parent_links`` counts the links read
   from each. An empty trace fails: nothing would have been checked.
3. Every adopted block must be in the VolatileDB (``get_block_info`` and the
   raw block) or the ImmutableDB (``get_block``). The one allowed absence is a
   block the replay saw *leave* the selected chain (cut off by a later event
   that follows an older block: a fork switch, traced or joined through the
   parent links) whose slot is below the ImmutableDB tip's slot: the
   VolatileDB garbage-collects those files (``garbageCollect``, as Haskell;
   ChainDB invariant 4). A block of the selected chain at the kill, or one the
   replay cannot show left it (two runs it cannot join), is never allowed to
   be absent.
4. ``praos_state.cache.json``, when present, must load (it is renamed into
   place, so a kill never leaves it torn).

The restored tip and how far it is behind the tip the trace ends on are
reported, not judged: the resync and the final comparison with the Haskell
nodes judge the chain the node selects.

``--mode power-loss`` (m7.0.14; ``infra/devnet/scripts/killcycle.sh
MODE=power-loss``, the database on LazyFS): the invariant is that the node
opens its database after a power cut and recovers with no intervention, and
blocks MAY be lost (neither Haskell nor vibe-node fsyncs block data, so a cut
takes what LazyFS had not yet written back). :func:`check_power_loss` reads
what the cut left on the volume (:func:`vibe.tools.oracle.chaos.census`:
files per class, empty files, and the clean-shutdown marker, which must be
gone: Recovery.hs:28-113 removes it once the ChainDB is open, so a running
node has none and the next start validates everything), then opens a copy
with the node's storage code as above and replays the trace. An exception on
open fails; adopted blocks the copy no longer holds are counted as
``lost_adopted`` and listed, not failed; the trace may be empty (nothing to
count). The restart that follows judges the rest: it must trace
``LastShutdownUnclean`` and re-converge on the Haskell tip.

The node's ImmutableDB is Haskell's own layout (``NNNNN.chunk``,
``.primary``, ``.secondary``, opened in place since the M7.2.7 cutover), so
the Haskell ``db-analyser`` reads the same directory
(``tests/fixtures/haskell-db/preview/db-analyser``). This checker does not
run it: the vibe-node image it runs in has no Haskell binaries.

Usage (inside the vibe-node image, the stopped node's volume mounted
read-only; ``infra/devnet/scripts/killcycle.sh`` does this)::

    python -m vibe.tools.devnet.killcheck --mode process-kill --db /vol/db \\
        --events /in/adoptions.log --shelley-genesis /env/shelley-genesis.json \\
        --byron-genesis /env/byron-genesis.json

It prints one JSON object (``verdict`` ``pass`` or ``fail``, and the details)
and exits 0 on pass, 1 on fail, 2 on a usage error.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import stat
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vibe.cardano.storage.immutable_db.types import ValidationPolicy
from vibe.cardano.storage.volatile_db.types import BlockValidationPolicy
from vibe.tools.devnet.killcycle import (
    GENESIS_PREV,
    INVARIANT,
    Adoptions,
    Point,
    read_events,
    replay,
)

__all__ = [
    "MODES",
    "POWER_LOSS_INVARIANT",
    "StorageParams",
    "check_power_loss",
    "check_process_kill",
    "main",
]

MODES = ("process-kill", "power-loss")

#: At most this many missing blocks are listed in the details.
MAX_LISTED = 20


@dataclass(frozen=True)
class StorageParams:
    """The genesis values the node opens its storage with (``node/__main__.py``):
    ``epochLength``, ``slotsPerKESPeriod`` (the integrity check) and
    ``securityParam`` (``k``) from the Shelley genesis, and ``byron_genesis``,
    the parsed Byron genesis
    (:class:`vibe.cardano.node.protocol.byron.ByronGenesisData`), from which
    the node takes the ImmutableDB's chunk size (``10 * k`` of the Byron
    genesis), the Byron codec's epoch size and the integrity check's Byron
    ``BlockConfig``. ``None`` (no ``--byron-genesis``): Shelley's ``10 * k``
    chunks and no Byron config, as the node's own test configs.

    ``imm_validation_policy``: the ImmutableDB's ``ValidationPolicy``
    (ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ImmutableDB/Impl/Types.hs:65-85
    at the vendored 88ae3dbc pin). The default
    is ``ValidateAllChunks``, what the node's restart after a kill uses: the
    last shutdown was not clean, so ``maybeValidateAll`` applies
    ``ChainDB.ensureValidateAll`` (Node.hs:516-522). Only tests whose fixture
    database starts at a high chunk without the chunks before it pass
    ``ValidateMostRecentChunk``; a node's database always starts at chunk 0.

    ``vol_validation_policy``: the VolatileDB's ``BlockValidationPolicy``,
    ``ValidateAll`` by the same ``ensureValidateAll``: every block is checked
    with ``nodeCheckIntegrity`` and a file is truncated at the first block
    that fails it (VolatileDB/Impl/Parser.hs:96-107). Only tests of
    synthetic blocks (no valid KES signature) pass ``NoValidation``.
    """

    epoch_length: int
    slots_per_kes_period: int
    security_param: int
    imm_validation_policy: ValidationPolicy = ValidationPolicy.VALIDATE_ALL_CHUNKS
    vol_validation_policy: BlockValidationPolicy = BlockValidationPolicy.VALIDATE_ALL
    byron_genesis: Any = None

    @classmethod
    def from_shelley_genesis(cls, path: Path, byron_genesis: Path | None = None) -> StorageParams:
        sg = json.loads(path.read_text())
        return cls(
            int(sg["epochLength"]),
            int(sg["slotsPerKESPeriod"]),
            int(sg["securityParam"]),
            byron_genesis=read_byron_genesis(byron_genesis) if byron_genesis else None,
        )

    @property
    def byron_block_config(self) -> Any:
        """The integrity check's Byron entry, as ``run.node_byron_block_config``
        builds it from the same genesis (Byron/Node.hs:236, 255-257).
        """
        from vibe.cardano.consensus.byron.integrity import byron_block_config

        return None if self.byron_genesis is None else byron_block_config(self.byron_genesis)

    @property
    def byron_epoch_slots(self) -> int | None:
        """The Byron codec's epoch size (``mkByronCodecConfig``,
        Byron/Ledger/Config.hs:72-81), the value ``run_node`` registers.
        """
        return None if self.byron_genesis is None else self.byron_genesis.epoch_slots


def read_byron_genesis(path: Path) -> Any:
    """The node's Byron genesis reader (``node.protocol.byron.read_genesis``),
    without the configuration's hash check (the checker gets no
    configuration file).
    """
    from vibe.cardano.node.protocol.byron import read_genesis

    return read_genesis(str(path), None)[0]


def _open_volatile(volatile_dir: Path, params: StorageParams, events: list) -> Any:
    """The node's VolatileDB open (``node/run.py`` ``_open_volatile_db``: the
    same arguments, ``params.vol_validation_policy`` as the policy), with a
    tracer that keeps the trace events and the Byron codec's epoch size passed
    explicitly (the node registers it once per process instead).
    """
    from vibe.cardano.storage.fs.api import MountPoint
    from vibe.cardano.storage.fs.io import io_has_fs
    from vibe.cardano.storage.volatile_db.cardano_codec import (
        CardanoVolatileCodec,
        cardano_check_integrity,
    )
    from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs, open_db

    return open_db(
        VolatileDbArgs(
            check_integrity=cardano_check_integrity(
                params.slots_per_kes_period, params.byron_block_config
            ),
            codec=CardanoVolatileCodec(params.byron_epoch_slots),
            has_fs=io_has_fs(MountPoint(str(volatile_dir))),
            tracer=events.append,
            validation_policy=params.vol_validation_policy,
        )
    )


def _point(slot: int, block_hash: bytes, block_no: int) -> dict:
    return Point(slot, block_hash.hex(), block_no).to_json()


def _parent_of(info_of: Any, immutable_db: Any, events: list, sources: dict) -> Any:
    """``replay``'s ``parent_of`` over the copy: (predecessor hex, point) of a
    stored block the trace does not carry, from the VolatileDB's
    ``get_block_info``, else from the ImmutableDB. ``sources`` counts the
    links read from each.

    The ImmutableDB has no index by hash (``getBlockComponent`` takes a
    point, ImmutableDB/Impl.hs:447-496), so on the first block the VolatileDB
    does not hold, the ImmutableDB is streamed once (``stream``,
    ImmutableDB/Impl/Iterator.hs:119-267, reading ``GetHash`` and ``GetSlot``
    only: the secondary index, no block) into a map from hash to slot, and the
    block's header is then read at its point. The stream starts at the oldest
    block of the trace (``events``) that the ImmutableDB holds and ends at its
    tip: a walk stops at the first block of the rebuilt chain, which is a
    traced block or one an earlier walk found, and the ImmutableDB holds one
    chain, so every block of it a walk needs lies after that traced block. A
    walk that would go back past every traced block (to genesis) stops
    unlinked instead, which keeps the earlier run's blocks required: the
    bound never excuses a block. When the ImmutableDB holds no traced block,
    no link is read from it.
    """
    from vibe.cardano.consensus.block.real_point import RealPoint
    from vibe.cardano.network.block import BlockHash, Origin
    from vibe.cardano.storage.immutable_db.api import (
        BlockComponent,
        StreamFromInclusive,
        StreamToInclusive,
        has_block,
        iterator_to_list,
        tuple_component,
    )

    imm_slots: dict | None = None

    def imm_index() -> dict:
        tip = immutable_db.get_tip()
        if isinstance(tip, Origin):
            return {}
        traced = sorted(
            (p.slot, p.hash) for ev in events for p in ev.headers if p.slot <= tip.slot_no
        )
        for slot, h_hex in traced:
            try:
                start = RealPoint(slot, bytes.fromhex(h_hex))
            except ValueError:
                continue
            if has_block(immutable_db, start):
                spec = tuple_component(BlockComponent.GET_HASH, BlockComponent.GET_SLOT)
                end = StreamToInclusive(RealPoint(tip.slot_no, tip.hash))
                it = immutable_db.stream(spec, StreamFromInclusive(start), end)
                return dict(iterator_to_list(it))
        return {}

    def link(prev: Any, slot: int, h_hex: str, block_no: int) -> tuple:
        prev_hex = prev.hash.hex() if isinstance(prev, BlockHash) else GENESIS_PREV
        return prev_hex, Point(slot, h_hex, block_no)

    def parent_of(h_hex: str) -> tuple | None:
        nonlocal imm_slots
        try:
            h = bytes.fromhex(h_hex)
        except ValueError:
            return None
        info = info_of(h)
        if info is not None:
            sources["volatile"] += 1
            return link(info.prev_hash, info.slot_no, h_hex, info.block_no)
        if imm_slots is None:
            imm_slots = imm_index()
        slot = imm_slots.get(h)
        if slot is None:
            return None
        hdr = immutable_db.get_block_component(BlockComponent.GET_HEADER, RealPoint(slot, h))
        sources["immutable"] += 1
        return link(hdr.prev_hash, slot, h_hex, hdr.block_no)

    return parent_of


async def _check_copy(db: Path, params: StorageParams, events: list) -> tuple[Adoptions, dict]:
    """Open the copy ``db`` as the node does, replay the trace and look up
    every adopted block.
    """
    from vibe.cardano.consensus.block.real_point import RealPoint
    from vibe.cardano.network.block import Origin
    from vibe.cardano.node.run import (
        _open_immutable_db,
        _restore_selected_chain,
        immutable_db_chunk_info,
    )
    from vibe.cardano.storage.chaindb import ChainDB
    from vibe.cardano.storage.immutable_db.api import (
        BlockComponent,
        EmptySlot,
        NewerThanTip,
        WrongHash,
    )
    from vibe.cardano.storage.ledger import LedgerDB
    from vibe.cardano.storage.volatile_db.types import InvalidFileNames, Truncate

    vol_events: list = []
    # Opened in place as the node's restart after a kill opens it (run.py
    # run_node, _legacy_async_init): the node's chunk size
    # (nodeImmutableDbChunkInfo), the Cardano codec, nodeCheckIntegrity with
    # the Byron BlockConfig, and params.imm_validation_policy
    # (ValidateAllChunks unless a test says otherwise), on the writable copy.
    immutable_db = _open_immutable_db(
        db / "immutable",
        immutable_db_chunk_info(params.byron_genesis, params.security_param),
        params.imm_validation_policy,
        params.slots_per_kes_period,
        params.byron_block_config,
        params.byron_epoch_slots,
    )
    volatile_db = _open_volatile(db / "volatile", params, vol_events)
    chain_db = ChainDB(
        immutable_db, volatile_db, LedgerDB(k=params.security_param), k=params.security_param
    )
    try:
        imm_tip = immutable_db.get_tip()
        imm_tip_slot = None if isinstance(imm_tip, Origin) else imm_tip.slot_no
        imm_tip_hash = None if isinstance(imm_tip, Origin) else imm_tip.hash
        info_of = volatile_db.get_block_info()
        parent_links = {"volatile": 0, "immutable": 0}
        adoptions = replay(
            events, parent_of=_parent_of(info_of, immutable_db, events, parent_links)
        )
        selected = adoptions.selected_hashes()
        counts = {"volatile": 0, "immutable": 0, "collected_fork_blocks": 0, "missing": 0}
        missing: list = []
        for h_hex, p in sorted(adoptions.adopted.items(), key=lambda kv: kv[1].slot):
            h = bytes.fromhex(h_hex)
            info = info_of(h)
            if info is not None and (
                volatile_db.get_block_component(BlockComponent.GET_RAW_BLOCK, h) is not None
            ):
                counts["volatile"] += 1
                if info.slot_no != p.slot or info.block_no != p.block_no:
                    missing.append({**p.to_json(), "why": "stored with another slot/number"})
                    counts["missing"] += 1
                continue
            # The ImmutableDB is looked up by point (getBlockComponent,
            # Impl.hs:447-496); the trace gives each block's slot.
            got = immutable_db.get_block_component(
                BlockComponent.GET_RAW_BLOCK, RealPoint(p.slot, h)
            )
            if not isinstance(got, EmptySlot | WrongHash | NewerThanTip):
                counts["immutable"] += 1
                continue
            dropped = h_hex in adoptions.dropped
            if dropped and imm_tip_slot is not None and p.slot < imm_tip_slot:
                counts["collected_fork_blocks"] += 1
                continue
            counts["missing"] += 1
            if h_hex in selected:
                why = "on the selected chain at the kill"
            elif dropped:
                why = "left the selected chain, at or above the ImmutableDB tip slot"
            else:
                why = "adopted in an earlier run; the trace never shows it leaving the selected chain"
            missing.append({**p.to_json(), "why": why})
        restored = await _restore_selected_chain(chain_db, immutable_db)
        tip = await chain_db.get_tip()  # (slot, hash, block number)
    finally:
        chain_db.close()  # closes the VolatileDB
        immutable_db.close_db()

    restored_tip = _point(tip[0], tip[1], tip[2]) if tip is not None else None
    trace_tip = adoptions.tip
    return adoptions, {
        "counts": counts,
        "missing": missing[:MAX_LISTED],
        "immutable_tip": {"slot": imm_tip_slot, "hash": imm_tip_hash.hex()}
        if imm_tip_hash is not None
        else None,
        "parent_links": parent_links,
        "restored_blocks": restored,
        "restored_tip": restored_tip,
        "restored_behind_trace_tip_by": (
            trace_tip.block_no - restored_tip["block_no"]
            if trace_tip is not None and restored_tip is not None
            else None
        ),
        "volatile_truncations": [
            {"path": str(e.path), "offset": e.offset, "error": str(e.error)}
            for e in vol_events
            if isinstance(e, Truncate)
        ],
        "volatile_invalid_file_names": sum(
            len(e.paths) for e in vol_events if isinstance(e, InvalidFileNames)
        ),
    }


def _check_praos_cache(db: Path) -> tuple[str, str | None]:
    from vibe.cardano.consensus.praos_state import PraosState

    path = db / PraosState.PERSIST_FILENAME
    if not path.exists():
        return "absent", None
    try:
        state = PraosState.load(path)
    except Exception as exc:  # noqa: BLE001 - any failure to load is the finding
        return "unreadable", f"{type(exc).__name__}: {exc}"
    return ("loaded" if state is not None else "older version"), None


def check_process_kill(db: Path, events_file: Path, params: StorageParams) -> dict:
    """The ``process-kill`` verdict for the database directory ``db`` (the one
    holding ``immutable/`` and ``volatile/``), after the adoption trace in
    ``events_file``. ``db`` is only read: the checks run on a copy.
    """
    events = read_events(events_file)
    adoptions = replay(events)  # without the copy's parent links; replaced below
    result: dict = {"mode": "process-kill", "invariant": INVARIANT}
    problems: list = []
    if not db.is_dir():
        problems.append(f"no database directory at {db}")
    else:
        with tempfile.TemporaryDirectory(prefix="killcheck-") as tmp:
            copy = Path(tmp) / "db"
            shutil.copytree(db, copy, symlinks=True)
            # The copy keeps the input's modes (a read-only input gives a
            # read-only copy); the node opens its files for writing.
            for p in (copy, *copy.rglob("*")):
                if not p.is_symlink():
                    p.chmod(p.stat().st_mode | stat.S_IWUSR)
            try:
                adoptions, found = asyncio.run(_check_copy(copy, params, events))
                result.update(found)
            except Exception as exc:  # noqa: BLE001 - the copy must open
                problems.append(f"the copy does not open: {type(exc).__name__}: {exc}")
            praos, why = _check_praos_cache(copy)
            result["praos_cache"] = praos
            if praos == "unreadable":
                problems.append(f"praos_state.cache.json does not load: {why}")
        missing = result.get("counts", {}).get("missing", 0)
        if missing:
            problems.append(f"{missing} adopted blocks are in neither volatile/ nor immutable/")
    if not adoptions.adopted:
        problems.append(
            "the adoption trace holds no adopted block: nothing was checked "
            "(is VIBE_TRACE_ADD_BLOCK=1 set on the service, and its log readable?)"
        )
    result["trace"] = {
        "events": adoptions.events,
        "fork_switches": adoptions.fork_switches,
        "resets": adoptions.resets,
        "unlinked": adoptions.unlinked,
        "adopted": len(adoptions.adopted),
        "dropped": len(adoptions.dropped),
        "selected": len(adoptions.selected),
        "tip": adoptions.tip.to_json() if adoptions.tip is not None else None,
    }
    result["problems"] = problems
    result["verdict"] = "fail" if problems else "pass"
    return result


POWER_LOSS_INVARIANT = (
    "the database opens after a power cut (un-fsynced writes dropped) and the "
    "clean-shutdown marker is gone; adopted blocks may be lost"
)


def check_power_loss(db: Path, events_file: Path, params: StorageParams) -> dict:
    """The ``power-loss`` verdict for the database directory ``db`` after a
    LazyFS power cut (m7.0.14). ``db`` is only read: the open runs on a copy.

    Fails when there is no database, when the clean-shutdown marker survived
    the cut (:func:`vibe.tools.oracle.chaos.census`), or when the copy does
    not open with the node's storage code. Adopted blocks (from the trace in
    ``events_file``, which may be empty or missing) that the copy no longer
    holds are counted in ``lost_adopted``, not failed: a power cut may take
    them, as it may on a Haskell node (nothing is fsynced; Snapshots.hs:548).
    """
    from vibe.tools.oracle.chaos import census

    events = read_events(events_file)
    result: dict = {"mode": "power-loss", "invariant": POWER_LOSS_INVARIANT}
    cen = census(db)
    result["census"] = {"classes": cen["classes"], "clean_marker": cen["clean_marker"]}
    problems: list = list(cen["problems"])
    lost = 0
    if db.is_dir():
        with tempfile.TemporaryDirectory(prefix="killcheck-") as tmp:
            copy = Path(tmp) / "db"
            shutil.copytree(db, copy, symlinks=True)
            for p in (copy, *copy.rglob("*")):
                if not p.is_symlink():
                    p.chmod(p.stat().st_mode | stat.S_IWUSR)
            try:
                _adoptions, found = asyncio.run(_check_copy(copy, params, events))
                counts = found.pop("counts")
                lost = counts.pop("missing")
                result["lost"] = found.pop("missing")  # the listed ones, with why
                result["counts"] = counts
                result.update(found)
            except Exception as exc:  # noqa: BLE001 - the copy must open
                problems.append(f"the copy does not open: {type(exc).__name__}: {exc}")
            praos, why = _check_praos_cache(copy)
            result["praos_cache"] = praos
            if why is not None:
                result["praos_cache_error"] = why
    result["lost_adopted"] = lost
    result["trace_events"] = len(events)
    result["problems"] = problems
    result["verdict"] = "fail" if problems else "pass"
    return result


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="killcheck", description=__doc__.splitlines()[0])
    ap.add_argument("--mode", choices=MODES, default="process-kill")
    ap.add_argument("--db", required=True, type=Path, help="the node's database directory")
    ap.add_argument("--events", required=True, type=Path, help="the adoption trace (log lines)")
    ap.add_argument("--shelley-genesis", type=Path, help="epochLength, slotsPerKESPeriod, k")
    ap.add_argument(
        "--byron-genesis",
        type=Path,
        help="the chunk size, the Byron codec and the Byron integrity check, as the node",
    )
    ap.add_argument("--epoch-length", type=int)
    ap.add_argument("--slots-per-kes-period", type=int)
    ap.add_argument("--security-param", type=int)
    a = ap.parse_args(argv)

    if a.shelley_genesis is not None:
        params = StorageParams.from_shelley_genesis(a.shelley_genesis, a.byron_genesis)
    elif None not in (a.epoch_length, a.slots_per_kes_period, a.security_param):
        params = StorageParams(
            a.epoch_length,
            a.slots_per_kes_period,
            a.security_param,
            byron_genesis=read_byron_genesis(a.byron_genesis) if a.byron_genesis else None,
        )
    else:
        ap.error(
            "give --shelley-genesis, or all of --epoch-length, --slots-per-kes-period, --security-param"
        )

    if a.mode == "power-loss":
        result = check_power_loss(a.db, a.events, params)
    else:
        result = check_process_kill(a.db, a.events, params)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["verdict"] == "pass" else 1


if __name__ == "__main__":
    import logging

    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    sys.exit(main())
