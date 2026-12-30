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
   opened as the node's restart after a kill opens it (M7.6.9d):
   ``openChainDB`` with ``protocolInfoCardano`` of the node configuration,
   ``maybeValidateAll False`` (``ValidateAllChunks`` and ``ValidateAll``:
   the last shutdown was not clean, Node.hs:516-522), ``openDBInternal``
   without the background threads (Storage/ChainDB/Impl.hs:141-381): the
   ImmutableDB, the VolatileDB (a torn last block truncated and traced), the
   LedgerDB's ``initialize`` (the newest usable snapshot in ``ledger/``, then
   the ImmutableDB replayed on it) and ``initialChainSelection``. Any
   exception there fails. The copy is opened, not the input in place: the
   validation truncates torn files, which a read-only view refuses.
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
4. The LedgerDB's ``ledger/`` listing and how ``initialize`` started (the
   snapshot it replayed from, or genesis; the snapshots it skipped as
   invalid, which it deletes; the number of blocks replayed) are reported,
   not judged: Haskell skips a snapshot it cannot read and goes on
   (``tryNewestFirst``, Storage/LedgerDB/API.hs:586-639). The nonces are the
   ``ChainDepState`` of that ledger state; there is no separate nonce file.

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
        --events /in/adoptions.log --config /env/configuration.yaml

It prints one JSON object (``verdict`` ``pass`` or ``fail``, and the details)
and exits 0 on pass, 1 on fail, 2 on a usage error.
"""

from __future__ import annotations

import argparse
import json
import shutil
import stat
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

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
    "check_power_loss",
    "check_process_kill",
    "main",
]

MODES = ("process-kill", "power-loss")

#: At most this many missing blocks are listed in the details.
MAX_LISTED = 20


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
                end = StreamToInclusive(RealPoint(tip.slot_no, bytes(tip.hash)))
                it = immutable_db.stream(spec, StreamFromInclusive(start), end)
                return dict(iterator_to_list(it))
        return {}

    def link(prev: Any, slot: int, h_hex: str, block_no: int) -> tuple:
        prev_hex = bytes(prev.hash).hex() if isinstance(prev, BlockHash) else GENESIS_PREV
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
        return link(hdr.header_prev_hash(), slot, h_hex, hdr.get_header_fields().block_no)

    return parent_of


def _unwrap(ev: Any) -> Any:
    """The innermost event of a ChainDB trace event (``TraceLedgerDBEvent (LedgerReplayEvent e)``
    and the like: each constructor keeps its payload in ``event``).
    """
    while hasattr(ev, "event"):
        ev = ev.event
    return ev


def _ledger_init(trace: list) -> dict:
    """How the LedgerDB's ``initialize`` started, from the trace events of its
    ``tryNewestFirst`` (API.hs:586-653): ``ReplayFromSnapshot``/``ReplayFromGenesis``,
    the ``InvalidSnapshot`` skips and the ``ReplayedBlock`` count.
    """
    from vibe.cardano.storage.ledger_db.api import (
        ReplayedBlock,
        ReplayFromGenesis,
        ReplayFromSnapshot,
    )
    from vibe.cardano.storage.ledger_db.snapshots import InvalidSnapshot, snapshot_to_dir_name

    out: dict = {"replay_from": None, "invalid_snapshots": [], "replayed_blocks": 0}
    for ev in trace:
        e = ev
        while hasattr(e, "event") and not isinstance(e, InvalidSnapshot | ReplayedBlock):
            e = e.event
        if isinstance(e, ReplayFromGenesis):
            out["replay_from"] = "genesis"
        elif isinstance(e, ReplayFromSnapshot):
            out["replay_from"] = snapshot_to_dir_name(e.snapshot)
        elif isinstance(e, InvalidSnapshot):
            out["invalid_snapshots"].append(
                [snapshot_to_dir_name(e.snapshot), type(e.failure).__name__]
            )
        elif isinstance(e, ReplayedBlock):
            out["replayed_blocks"] += 1
    return out


def _open_copy(db: Path, config: Path, trace: list, registry: Any) -> Any:
    """``openChainDB`` of the copy ``db`` as the node's restart after a kill (no background threads)."""
    from vibe.cardano.node import chain_db_open as cdo
    from vibe.cardano.storage.chain_db.args import default_args
    from vibe.tools.conformance.blockdiff import devnet_protocol_info

    pinfo, storage = devnet_protocol_info(config)
    mk_has_fs = cdo.std_mk_chain_db_has_fs(db)
    chain_db, _args, _internal = cdo.open_chain_db_internal(
        registry,
        pinfo.pinfo_config,
        pinfo.pinfo_init_ledger,
        mk_has_fs,
        mk_has_fs,
        storage,
        def_args=cdo.update_chain_db_defaults(default_args(), tracer=trace.append),
        customise=cdo.maybe_validate_all(False),
        launch_bg_tasks=False,
    )
    return chain_db


def _check_copy(db: Path, config: Path, events: list) -> tuple[Adoptions, dict]:
    """Open the copy ``db`` as the node does, replay the trace and look up
    every adopted block.
    """
    from vibe.cardano.consensus.block.real_point import RealPoint
    from vibe.cardano.network.block import Origin
    from vibe.cardano.storage.immutable_db.api import (
        BlockComponent,
        EmptySlot,
        NewerThanTip,
        WrongHash,
    )
    from vibe.cardano.storage.volatile_db.types import InvalidFileNames, Truncate
    from vibe.core.resource_registry import with_registry

    trace: list = []
    ledger = db / "ledger"
    snapshots = sorted(p.name for p in ledger.iterdir()) if ledger.is_dir() else []
    with with_registry() as reg:
        chain_db = _open_copy(db, config, trace, reg)
        cdb = chain_db._get_env()
        immutable_db, volatile_db = cdb.cdb_immutable_db, cdb.cdb_volatile_db
        imm_tip = immutable_db.get_tip()
        imm_tip_slot = None if isinstance(imm_tip, Origin) else imm_tip.slot_no
        imm_tip_hash = None if isinstance(imm_tip, Origin) else bytes(imm_tip.hash)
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
        # ``initialChainSelection`` ran in the open (ChainSel.hs:115-180): the
        # current chain is the best candidate over the VolatileDB, anchored at
        # the ImmutableDB tip (empty when no volatile block extends it).
        frag = chain_db.get_current_chain()
        restored = frag.length()
        if frag.null():
            restored_tip = (
                {"slot": imm_tip_slot, "hash": imm_tip_hash.hex(), "block_no": imm_tip.block_no}
                if imm_tip_hash is not None
                else None
            )
        else:
            hf = frag.head().get_header_fields()
            restored_tip = _point(hf.slot, bytes(hf.hash), hf.block_no)
    vol_events = [_unwrap(e) for e in trace]
    trace_tip = adoptions.tip
    return adoptions, {
        "counts": counts,
        "missing": missing[:MAX_LISTED],
        "missing_hashes": [m["hash"] for m in missing],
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
        "ledger_snapshots": snapshots,
        "ledger_init": _ledger_init(trace),
    }


def _copy(db: Path, tmp: str) -> Path:
    """A writable copy of ``db`` under ``tmp`` (a read-only input gives a read-only copy
    otherwise; the node opens its files for writing).
    """
    copy = Path(tmp) / "db"
    shutil.copytree(db, copy, symlinks=True)
    for p in (copy, *copy.rglob("*")):
        if not p.is_symlink():
            p.chmod(p.stat().st_mode | stat.S_IWUSR)
    return copy


def check_process_kill(db: Path, events_file: Path, config: Path) -> dict:
    """The ``process-kill`` verdict for the database directory ``db`` (the one
    holding ``immutable/`` and ``volatile/``), after the adoption trace in
    ``events_file``, with the node configuration ``config`` (the node's
    ``--config``). ``db`` is only read: the checks run on a copy.
    """
    events = read_events(events_file)
    adoptions = replay(events)  # without the copy's parent links; replaced below
    result: dict = {"mode": "process-kill", "invariant": INVARIANT}
    problems: list = []
    if not db.is_dir():
        problems.append(f"no database directory at {db}")
    else:
        with tempfile.TemporaryDirectory(prefix="killcheck-") as tmp:
            try:
                adoptions, found = _check_copy(_copy(db, tmp), config, events)
                result.update(found)
            except Exception as exc:  # noqa: BLE001 - the copy must open
                problems.append(f"the copy does not open: {type(exc).__name__}: {exc}")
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


def check_power_loss(db: Path, events_file: Path, config: Path) -> dict:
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
            try:
                _adoptions, found = _check_copy(_copy(db, tmp), config, events)
                counts = found.pop("counts")
                lost = counts.pop("missing")
                result["lost"] = found.pop("missing")  # the listed ones, with why
                result["lost_hashes"] = found.pop("missing_hashes")  # all of them
                result["counts"] = counts
                result.update(found)
            except Exception as exc:  # noqa: BLE001 - the copy must open
                problems.append(f"the copy does not open: {type(exc).__name__}: {exc}")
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
    ap.add_argument(
        "--config", required=True, type=Path, help="the node configuration (the node's --config)"
    )
    a = ap.parse_args(argv)

    if a.mode == "power-loss":
        result = check_power_loss(a.db, a.events, a.config)
    else:
        result = check_process_kill(a.db, a.events, a.config)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["verdict"] == "pass" else 1


if __name__ == "__main__":
    import logging

    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    sys.exit(main())
