"""M7.3.14b: a Mithril boot starts from the ledger snapshot's ``HeaderState`` (CPH-10, LIVE-8).

Since the M7.6.9d ChainDB cutover the node's boot is ``open_chain_db``
(``openChainDB``, Node.hs:850-883) over ``openDBInternal``
(Storage/ChainDB/Impl.hs:141-390), whose LedgerDB ``initialize``
(Storage/LedgerDB/API.hs:532-662) loads the newest usable ``ledger/``
snapshot, ``ExtLedgerState`` and its ``HeaderState`` included
(``loadSnapshot``, V2/InMemory.hs:227-275), and replays the ImmutableDB blocks
after it (``replayStartingWith``, API.hs:664-707; ``reapplyBlockLedgerResult``,
Ledger/Extended.hs:386-400, whose header half is ``tickHeaderState`` and
``revalidateHeader``, HeaderValidation.hs:232-245, 544-560). The nonces the
node holds after boot are that replayed ``HeaderState``'s; nothing folds the
nonces over the whole ImmutableDB any more (the fold, ``bootstrap_praos_nonce``,
is deleted, CPH-10).

The database is the db-synthesizer 11.2.4 devnet chain
``tests/conformance/vectors/block/devnet-conway-chain``: 37 ImmutableDB chunks,
109 Conway blocks up to slot 1812, and the four LedgerDB snapshots
db-analyser 11.2.4 wrote at slots 0, 671, 1293 and 1812. ``env/`` is its node
configuration (k = 5, 500-slot epochs, every era from epoch 0). Each test lays
it out as a node's ``db/`` (``immutable/`` and ``ledger/<n>_db-analyser``) and
opens it with the node's own ``open_chain_db_internal`` arguments
(``protocol_info_cardano`` of ``env/``, ``std_mk_chain_db_has_fs`` of the
directory, the node's ChainDB defaults), the era ledgers the node runs unless
a test says otherwise.

The oracle is Haskell's own: the ``PraosState`` inside the header state of
``snapshot/1812_db-analyser/state``, which db-analyser wrote at the chain's
tip. Booting from 0, 671 or 1293 replays the ImmutableDB blocks after the
snapshot and must reach those bytes exactly; mutants of the header half of the
replay (a skipped epoch tick, a wrong ``EpochInfo``, a start one block off the
snapshot's tip) must not.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.consensus.blockchain_time import RelativeTime, SlotLength
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.cardano.node import ProtocolInfo, protocol_info_cardano
from vibe.cardano.consensus.hardfork.cardano.protocol_params import protocol_params_from_files
from vibe.cardano.consensus.hardfork.combinator import ledger as hfl
from vibe.cardano.consensus.hardfork.combinator import protocol as hfp
from vibe.cardano.consensus.hardfork.combinator.state import Current, HardForkState, Past
from vibe.cardano.consensus.hardfork.history.epoch_info import fixed_epoch_info
from vibe.cardano.consensus.hardfork.history.summary import INIT_BOUND, Bound
from vibe.cardano.consensus.ledger import snapshot as snapshot_codec
from vibe.cardano.consensus.ledger.snapshot import decode_ext_ledger_state
from vibe.cardano.consensus.protocol import praos
from vibe.cardano.consensus.protocol.praos import TickedPraosState, encode_praos_state
from vibe.cardano.consensus.shelley.ledger import get_pparams
from vibe.cardano.node import chain_db_open as cdo
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.cardano.node.protocol.cardano import read_genesis_files
from vibe.cardano.storage.chain_db.args import default_args
from vibe.cardano.storage.chain_db.types import TraceLedgerDBEvent
from vibe.cardano.storage.fs.api import FsError, MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.immutable_db.api import (
    BlockComponent,
    iterator_to_list,
    stream_all,
    tuple_component,
)
from vibe.cardano.storage.ledger_db import open_db as open_db_module
from vibe.cardano.storage.ledger_db.api import (
    DiskSnapshot,
    InitFailure,
    InitFailureRead,
    InitFailureTooRecent,
    InitFromGenesis,
    InitFromSnapshot,
    ReadMetadataError,
    ReadSnapshotDataCorruption,
    ReadSnapshotFailed,
    ReplayedBlock,
    StreamCorruptedError,
    TraceReplayProgressEvent,
)
from vibe.cardano.storage.ledger_db.open_db import LedgerDBSnapshotEvent, LedgerReplayEvent
from vibe.cardano.storage.ledger_db.snapshots import InvalidSnapshot
from vibe.cardano.storage.ledger_db.v2.impl import V2InitDB
from vibe.cardano.testing.fakes.era_ledger import EnvelopeOnlyEraLedger
from vibe.core.resource_registry import with_registry

pytestmark = pytest.mark.golden

ROOT = Path(__file__).resolve().parents[4]
CHAIN = ROOT / "tests/conformance/vectors/block/devnet-conway-chain"
#: A db-analyser snapshot of another devnet chain, at a slot this chain leaves empty.
FOREIGN_1349 = ROOT / "tests/conformance/vectors/ledger/devnet-conway/snapshot/1349_db-analyser"
EPOCH_LENGTH = 500
#: The blocks after each snapshot up to the chain's tip (109 blocks, slots 0..1812).
REPLAYED = {0: 108, 671: 57, 1293: 24, 1812: 0}


def _protocol_info(config: Path) -> tuple[ProtocolInfo, cdo.NodeStorageConfig]:
    """``protocolInfoCardano`` and the storage config of a node configuration, as the boot builds them."""
    nc = build_node_configuration(["run", "--config", str(config)])
    files = read_genesis_files(nc.protocol_config, nc.protocol_files)
    params = protocol_params_from_files(nc.protocol_config, files)
    genesis_dir = Path(nc.protocol_config.shelley.genesis_file).parent
    pinfo = protocol_info_cardano(io_has_fs(MountPoint(str(genesis_dir))), params)
    return pinfo, cdo.cardano_storage_config(params)


DEVNET = _protocol_info(CHAIN / "env/configuration.yaml")


def _haskell(slot: int) -> Any:
    return decode_ext_ledger_state((CHAIN / f"snapshot/{slot}_db-analyser/state").read_bytes())


HASKELL_1812 = _haskell(1812)
HASKELL_TIP = HASKELL_1812.header_state


def _praos_bytes(header_state: Any) -> bytes:
    return encode_praos_state(header_state.header_state_chain_dep.current.current_state)


HASKELL_PRAOS_BYTES = _praos_bytes(HASKELL_TIP)
BLOCKS = [
    (b["slot"], b["block_no"]) for b in json.loads((CHAIN / "chain.json").read_text())["blocks"]
]


def lay_out(base: Path, snapshots: tuple[int, ...], *, chunks: int | None = None) -> Path:
    """``<base>/db`` with the chain's ``immutable/`` (its first ``chunks`` chunks
    if given) and ``ledger/<n>_db-analyser`` for each of ``snapshots``.
    """
    db = base / "db"
    imm = db / "immutable"
    imm.mkdir(parents=True)
    for p in sorted((CHAIN / "immutable").iterdir()):
        if chunks is None or int(p.stem) < chunks:
            shutil.copyfile(p, imm / p.name)
    for n in snapshots:
        shutil.copytree(CHAIN / f"snapshot/{n}_db-analyser", db / "ledger" / f"{n}_db-analyser")
    (db / "protocolMagicId").write_text("42")
    return db


@dataclass
class Boot:
    """What one ``open_chain_db`` over a database gave: the LedgerDB's state at the
    ImmutableDB tip, the ``InitLog`` and the snapshot and replay traces.
    """

    ext: Any = None
    init_log: Any = None
    invalid: list[InvalidSnapshot] = field(default_factory=list)
    replayed: list[int] = field(default_factory=list)

    @property
    def header_state(self) -> Any:
        return self.ext.header_state

    @property
    def loaded(self) -> DiskSnapshot | None:
        """The snapshot ``initialize`` started from (``None``: genesis)."""
        log = self.init_log
        while isinstance(log, InitFailure):
            log = log.log
        return log.snapshot if isinstance(log, InitFromSnapshot) else None


@contextmanager
def opened(
    db: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    pinfo_and_storage: tuple[ProtocolInfo, cdo.NodeStorageConfig] = DEVNET,
    era_ledgers: dict[CardanoEra, Any] | None = None,
) -> Iterator[tuple[Any, Boot]]:
    """The node's ``open_chain_db_internal`` over ``db`` (no background threads)."""
    pinfo, storage = pinfo_and_storage
    boot = Boot()
    initialize = open_db_module.initialize

    def spy(*a: Any, **kw: Any) -> Any:
        # ``openDBInternal`` drops the ``InitLog``; keep it for the test.
        log, db0 = initialize(*a, **kw)
        boot.init_log = log
        return log, db0

    def trace(ev: Any) -> None:
        if not isinstance(ev, TraceLedgerDBEvent):
            return
        inner = ev.event
        if isinstance(inner, LedgerDBSnapshotEvent) and isinstance(inner.event, InvalidSnapshot):
            boot.invalid.append(inner.event)
        if (
            isinstance(inner, LedgerReplayEvent)
            and isinstance(inner.event, TraceReplayProgressEvent)
            and isinstance(inner.event.event, ReplayedBlock)
        ):
            boot.replayed.append(inner.event.event.point.slot)

    monkeypatch.setattr(open_db_module, "initialize", spy)
    mk = cdo.std_mk_chain_db_has_fs(db)
    defaults = cdo.update_chain_db_defaults(default_args(), tracer=trace)

    def open_it(reg: Any) -> Any:
        return cdo.open_chain_db_internal(
            reg,
            pinfo.pinfo_config,
            pinfo.pinfo_init_ledger,
            mk,
            mk,
            storage,
            def_args=defaults,
            launch_bg_tasks=False,
        )[0]

    with with_registry() as reg:
        if era_ledgers is None:
            chain_db = open_it(reg)
        else:
            with hfl.with_era_ledgers(era_ledgers):
                chain_db = open_it(reg)
        try:
            boot.ext = chain_db.get_current_ledger()
            yield chain_db, boot
        finally:
            asyncio.run(chain_db.close_db())


def boot(db: Path, monkeypatch: pytest.MonkeyPatch, **kw: Any) -> Boot:
    with opened(db, monkeypatch, **kw) as (_chain_db, b):
        return b


#: The header half only: the era ledger moves the tip and never runs the rules,
#: as the deleted header-only replay did, for the checks that bend the epoch
#: structure (a ledger tick under a moved telescope is not a chain Haskell has).
ENVELOPE_ONLY = {CardanoEra.CONWAY: EnvelopeOnlyEraLedger("Conway")}


# ---------------------------------------------------------------------------
# The node's boot reaches Haskell's header state at the tip
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("start", sorted(REPLAYED))
def test_boot_replays_the_snapshot_header_state_to_haskells_tip(
    tmp_path: Path, start: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``open_chain_db`` from snapshot ``start``: ``initialize`` loads it, replays
    the blocks after it, and the LedgerDB tip's ``PraosState`` is the one
    db-analyser wrote at 1812, byte for byte, with its ``AnnTip``. The ledger's
    protocol version is the snapshot ledger's (LIVE-8: no positional parse).
    """
    b = boot(lay_out(tmp_path, (start,)), monkeypatch)
    assert isinstance(b.init_log, InitFromSnapshot)
    assert b.loaded == DiskSnapshot(start, "db-analyser")
    assert b.init_log.point.slot == start
    assert b.replayed == [slot for slot, _ in BLOCKS if slot > start]
    assert len(b.replayed) == REPLAYED[start]
    assert _praos_bytes(b.header_state) == HASKELL_PRAOS_BYTES
    assert b.header_state.header_state_tip == HASKELL_TIP.header_state_tip

    def pv(ext: Any) -> Any:
        cur = ext.ledger_state.current.current_state
        return get_pparams(cur.shelley_ledger_state).cpp_protocol_version

    assert pv(b.ext) == pv(HASKELL_1812)


# ---------------------------------------------------------------------------
# Mutants of the replay: each must miss Haskell's bytes
# ---------------------------------------------------------------------------


def test_mutant_skipped_epoch_tick_misses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A tick that never rotates the nonces (from 0 the replay crosses epochs 1-3)."""
    monkeypatch.setattr(
        praos, "tick_chain_dep_state", lambda _cfg, lv, _slot, st: TickedPraosState(st, lv)
    )
    b = boot(lay_out(tmp_path, (0,)), monkeypatch)
    assert _praos_bytes(b.header_state) != HASKELL_PRAOS_BYTES


def test_mutant_wrong_epoch_info_misses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A 400-slot ``EpochInfo`` in the protocol tick in place of the HFC's 500-slot one."""
    wrong = fixed_epoch_info(400, SlotLength(Fraction(1)))
    monkeypatch.setattr(hfp, "epoch_info_precomputed_transition_info", lambda *_a: wrong)
    b = boot(lay_out(tmp_path, (0,)), monkeypatch)
    assert _praos_bytes(b.header_state) != HASKELL_PRAOS_BYTES


def _open_imm(imm_dir: Path) -> Any:
    """The ImmutableDB as ``completeChainDbArgs`` builds it for this chain (Args.hs:177-247)."""
    import functools

    from vibe.cardano.consensus.hardfork.combinator.init_storage import node_check_integrity
    from vibe.cardano.storage.immutable_db import impl as imm_impl
    from vibe.cardano.storage.immutable_db.types import ValidationPolicy
    from vibe.cardano.storage.volatile_db.hard_fork_codec import HardForkImmutableCodec

    _pinfo, storage = DEVNET
    return imm_impl.open_db(
        imm_impl.ImmutableDbArgs(
            has_fs=io_has_fs(MountPoint(str(imm_dir))),
            chunk_info=storage.chunk_info,
            codec_config=HardForkImmutableCodec(),
            check_integrity=functools.partial(node_check_integrity, storage.integrity),
            validation_policy=ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK,
        )
    )


def _chain_points(db: Path) -> list[tuple[int, bytes]]:
    imm = _open_imm(db / "immutable")
    try:
        return iterator_to_list(
            stream_all(imm, tuple_component(BlockComponent.GET_SLOT, BlockComponent.GET_HASH))
        )
    finally:
        imm.close_db()


@pytest.mark.parametrize("off", (-1, +1), ids=("one-early", "one-late"))
def test_mutant_off_by_one_start_misses(
    tmp_path: Path, off: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The replay starts one block before (re-applies the snapshot's tip block again)
    or after (skips the first block) the snapshot's tip.
    """
    db = lay_out(tmp_path, (671,))
    points = _chain_points(db)
    real = V2InitDB.init_from_snapshot

    def shifted(self: Any, ds: Any) -> Any:
        res = real(self, ds)
        seq, pt = res
        i = next(i for i, (slot, _) in enumerate(points) if slot == pt.slot) + off
        return seq, RealPoint(*points[i])

    monkeypatch.setattr(V2InitDB, "init_from_snapshot", shifted)
    b = boot(db, monkeypatch)
    assert len(b.replayed) == REPLAYED[671] - off
    assert _praos_bytes(b.header_state) != HASKELL_PRAOS_BYTES


# ---------------------------------------------------------------------------
# tryNewestFirst (API.hs:586-639): which snapshot the boot starts from
# ---------------------------------------------------------------------------


def _v2(db: Path, n: int) -> None:
    """Snapshot ``n``'s ``state`` as a snapshot encoding v2 file: ``[2, []]``."""
    (db / "ledger" / f"{n}_db-analyser" / "state").write_bytes(bytes([0x82, 0x02, 0x80]))


def test_a_v2_snapshot_is_skipped_for_the_next_newest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The v2 1812 (cardano-node 11.3's encoding) does not decode under 11.2.4
    (``UnknownVersion 2``): ``InvalidSnapshot`` is traced and 671 loads and replays.
    """
    db = lay_out(tmp_path, (671, 1812))
    _v2(db, 1812)
    b = boot(db, monkeypatch)
    assert b.loaded == DiskSnapshot(671, "db-analyser")
    (skip,) = b.invalid
    assert skip.snapshot == DiskSnapshot(1812, "db-analyser")
    assert isinstance(skip.failure, InitFailureRead)
    assert isinstance(skip.failure.error, ReadSnapshotFailed)
    assert "UnknownVersion 2" in skip.failure.error.reason
    assert _praos_bytes(b.header_state) == HASKELL_PRAOS_BYTES


def test_a_snapshot_without_meta_is_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = lay_out(tmp_path, (671, 1293))
    (db / "ledger" / "1293_db-analyser" / "meta").unlink()
    b = boot(db, monkeypatch)
    assert b.loaded == DiskSnapshot(671, "db-analyser")
    (skip,) = b.invalid
    assert isinstance(skip.failure.error, ReadMetadataError)
    assert _praos_bytes(b.header_state) == HASKELL_PRAOS_BYTES


def test_a_corrupt_tables_crc_is_skipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """1293's ``meta`` checksum off by one: ``crcOfConcat`` of the files differs
    (``ReadSnapshotDataCorruption``, V2/InMemory.hs:268-273) and 671 loads.
    """
    db = lay_out(tmp_path, (671, 1293))
    meta_file = db / "ledger" / "1293_db-analyser" / "meta"
    meta = json.loads(meta_file.read_text())
    meta["checksum"] = (meta["checksum"] + 1) % 2**32
    meta_file.write_text(json.dumps(meta, separators=(",", ":")))
    b = boot(db, monkeypatch)
    assert b.loaded == DiskSnapshot(671, "db-analyser")
    (skip,) = b.invalid
    assert isinstance(skip.failure.error, ReadSnapshotDataCorruption)
    assert _praos_bytes(b.header_state) == HASKELL_PRAOS_BYTES


def test_a_too_recent_snapshot_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The ImmutableDB holds chunks 0-27 (tip slot 1399): 1812 is past it
    (``InitFailureTooRecent``, API.hs:579-584, 607-612) and 1293 loads, replaying to 1399.
    """
    db = lay_out(tmp_path, (1293, 1812), chunks=28)
    b = boot(db, monkeypatch)
    assert b.loaded == DiskSnapshot(1293, "db-analyser")
    (skip,) = b.invalid
    assert isinstance(skip.failure, InitFailureTooRecent)
    assert b.header_state.header_state_tip.ann_tip_slot_no == 1399
    assert b.replayed == [slot for slot, _ in BLOCKS if 1293 < slot <= 1399]


def test_no_usable_snapshot_replays_from_genesis_to_haskells_tip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every snapshot unusable (the only one is v2): ``initFromGenesis`` and a replay
    of the whole ImmutableDB (API.hs:590-606), as Haskell does. On this chain
    (Conway from epoch 0) the replay reaches db-analyser's 1812 header state; a
    chain with Byron or TPraos blocks stops at the first one (their era ledgers
    raise ``NotImplementedError``, DEFER-LOW: M7.4.27 / M7.3.18), see
    ``docs/specs/gaps/consensus.md``.
    """
    db = lay_out(tmp_path, (1812,))
    _v2(db, 1812)
    b = boot(db, monkeypatch)
    assert isinstance(b.init_log, InitFailure)
    assert isinstance(b.init_log.log, InitFromGenesis)
    assert b.loaded is None
    assert [s.snapshot for s in b.invalid] == [DiskSnapshot(1812, "db-analyser")]
    assert len(b.replayed) == len(BLOCKS)
    assert _praos_bytes(b.header_state) == HASKELL_PRAOS_BYTES
    assert b.header_state.header_state_tip == HASKELL_TIP.header_state_tip


def test_only_too_recent_snapshots_start_from_genesis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With 1812 past the ImmutableDB tip (1399) the replay starts at genesis and
    reaches the header state a start from 1293 reaches.
    """
    from_genesis = boot(lay_out(tmp_path / "g", (1812,), chunks=28), monkeypatch)
    assert isinstance(from_genesis.init_log.log, InitFromGenesis)
    assert isinstance(from_genesis.invalid[0].failure, InitFailureTooRecent)
    from_1293 = boot(lay_out(tmp_path / "s", (1293,), chunks=28), monkeypatch)
    assert from_1293.loaded == DiskSnapshot(1293, "db-analyser")
    assert _praos_bytes(from_genesis.header_state) == _praos_bytes(from_1293.header_state)
    assert from_genesis.header_state.header_state_tip == from_1293.header_state.header_state_tip


def test_a_snapshot_point_missing_from_the_immutable_db_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A snapshot whose point (slot 1349) this ImmutableDB does not hold:
    ``replayStartingWith``'s critical invariant violation (API.hs:687-692).
    """
    db = lay_out(tmp_path, ())
    shutil.copytree(FOREIGN_1349, db / "ledger" / "1349_db-analyser")
    with pytest.raises(StreamCorruptedError, match="Critical invariant violation"):
        boot(db, monkeypatch)


@pytest.mark.parametrize("missing", ("state", "tables"))
def test_a_missing_snapshot_file_stops_the_boot(
    tmp_path: Path, missing: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``readIncremental`` opens the file with ``withFile`` (Util/CBOR.hs:206-207):
    a missing one throws ``FsError`` outside ``loadSnapshot``'s ``ExceptT``, so
    ``initialize`` stops (V2.hs:97-106) instead of trying the older 671.
    """
    db = lay_out(tmp_path, (671, 1293))
    (db / "ledger" / "1293_db-analyser" / missing).unlink()
    with pytest.raises(FsError):
        boot(db, monkeypatch)


# ---------------------------------------------------------------------------
# The epoch structure: the HFC's, and one rotation per isNewEpoch
# ---------------------------------------------------------------------------

#: Where Conway starts in the Byron-offset telescope: after two 50-slot,
#: 1-second Byron epochs (this devnet's Byron era parameters), as preprod's
#: Shelley starts after four 21600-slot Byron epochs.
_OFFSET_START = Bound(RelativeTime(Fraction(100)), 100, 2)


def _byron_offset_telescope(tel: Any) -> Any:
    """The snapshot's ledger telescope with Byron lasting two epochs (slots 0-99)
    and every later era starting at slot 100, epoch 2. Conway's epochs are then
    ``2 + (slot - 100) // 500``: boundaries at 600, 1100, 1600, where the
    arithmetic ``slot // 500`` puts them at 500, 1000, 1500.
    """
    past = (Past(INIT_BOUND, _OFFSET_START),) + tuple(
        Past(_OFFSET_START, _OFFSET_START) for _ in tel.past[1:]
    )
    return HardForkState(past, Current(_OFFSET_START, tel.current.current_state))


def _rotation_slots(db: Path, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Boot from 671 with the snapshot's telescope Byron-offset; the slots whose tick rotated."""
    import dataclasses

    real_read = snapshot_codec.read_disk_ext_ledger_state

    def offset(*a: Any, **kw: Any) -> Any:
        ext = real_read(*a, **kw)
        return dataclasses.replace(ext, ledger_state=_byron_offset_telescope(ext.ledger_state))

    real_tick = praos.tick_chain_dep_state
    rotated: list[int] = []

    def spy(cfg: Any, lv: Any, slot: int, st: Any) -> Any:
        out = real_tick(cfg, lv, slot, st)
        if out.ticked_praos_state_chain_dep_state != st:
            rotated.append(slot)
        return out

    monkeypatch.setattr(snapshot_codec, "read_disk_ext_ledger_state", offset)
    monkeypatch.setattr(praos, "tick_chain_dep_state", spy)
    boot(db, monkeypatch, era_ledgers=ENVELOPE_ONLY)
    return rotated


def test_the_rotation_follows_the_hfc_epoch_boundaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BHFC-3: the replay's ``EpochInfo`` is the HFC telescope's, never ``slot //
    epoch_length``. Every devnet and preview vector starts every era at epoch 0,
    where the two agree; with a Byron offset (preprod's shape) the nonces rotate
    at the first block of Conway epochs 4 and 5 (slots 1105 and 1604), not at
    the arithmetic boundaries' first blocks (1023 and 1519).
    """
    assert _rotation_slots(lay_out(tmp_path, (671,)), monkeypatch) == [1105, 1604]


def test_mutant_arithmetic_epoch_info_rotates_at_the_wrong_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same boot with a fixed 500-slot ``EpochInfo`` (the arithmetic): the
    test above tells the two apart.
    """
    arithmetic = fixed_epoch_info(EPOCH_LENGTH, SlotLength(Fraction(1, 10)))
    monkeypatch.setattr(hfp, "epoch_info_precomputed_transition_info", lambda *_a: arithmetic)
    assert _rotation_slots(lay_out(tmp_path, (671,)), monkeypatch) == [1023, 1519]


def test_a_skipped_epoch_rotates_the_nonces_once() -> None:
    """CPH-10: a header two epochs after the last one rotates once (``isNewEpoch``,
    Praos.hs:442-468), not once per epoch crossed as the deleted fold did.

    The protocol half of the replay (the hard fork ``tick`` and ``reupdate``
    ``tickHeaderState`` and ``revalidateHeader`` call) on snapshot 671's
    chain-dependent state (epoch 1), for the chain's block at 1519 (epoch 3).
    The ledger tip is put at 1499 so the horizon covers it, as a chain whose
    safe zone is at least an epoch allows (3k/f >= epoch length). One rotation:
    epoch nonce := candidate ⭒ last-epoch-block nonce, previous := the old
    epoch nonce, last-epoch-block := the LAB nonce; the reupdate leaves those
    three alone.
    """
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW, Version
    from vibe.cardano.consensus.hardfork.cardano.eras import era_name
    from vibe.cardano.consensus.hardfork.cardano.node import cardano_consensus_config
    from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
        read_cardano_protocol_params,
    )
    from vibe.cardano.consensus.hardfork.combinator.state import TransitionUnknown
    from vibe.cardano.consensus.shelley.block import protocol_header_view
    from vibe.cardano.ledger.core.base_types import nonce_combine
    from vibe.cardano.protocol.praos.header import decode_header

    imm = _open_imm(CHAIN / "immutable")
    try:
        (raw,) = [
            r
            for slot, r in iterator_to_list(
                stream_all(
                    imm, tuple_component(BlockComponent.GET_SLOT, BlockComponent.GET_RAW_HEADER)
                )
            )
            if slot == 1519
        ]
    finally:
        imm.close_db()
    conway = CardanoEra.CONWAY
    header = decode_full(Version(ERA_PROT_VER_LOW[era_name(conway)]), "Header", decode_header, raw)
    consensus_cfg = cardano_consensus_config(
        read_cardano_protocol_params(
            build_node_configuration(
                ["run", "--config", str(CHAIN / "env/configuration.yaml")]
            ).protocol_config
        )
    )
    ext = _haskell(671)
    lst = ext.ledger_state
    telescope = HardForkState(lst.past, Current(lst.current.current_start, None))
    chain_dep = ext.header_state.header_state_chain_dep
    before = chain_dep.current.current_state
    assert before.praos_state_last_slot // EPOCH_LENGTH == 1

    view = hfp.HardForkLedgerView(TransitionUnknown(1499), telescope)
    ticked = hfp.tick(consensus_cfg, view, 1519, chain_dep)
    out = hfp.reupdate(consensus_cfg, (conway, protocol_header_view(header)), 1519, ticked)
    after = out.current.current_state
    assert after.praos_state_epoch_nonce == nonce_combine(
        before.praos_state_candidate_nonce, before.praos_state_last_epoch_block_nonce
    )
    assert after.praos_state_previous_epoch_nonce == before.praos_state_epoch_nonce
    assert after.praos_state_last_epoch_block_nonce == before.praos_state_lab_nonce
    assert after.praos_state_last_slot == 1519


# ---------------------------------------------------------------------------
# Preview: Haskell snapshot A replayed to Haskell snapshot B (env-gated)
# ---------------------------------------------------------------------------

#: A directory with ``ledger/<A>_db-analyser`` and ``ledger/<B>_db-analyser``,
#: two LedgerDB snapshots a Haskell 11.2.4 db-analyser wrote on preview.
PREVIEW_AB_ENV = "VIBE_PREVIEW_AB_DIR"
#: A Haskell preview ImmutableDB whose tip is snapshot B's ``AnnTip``. It is
#: cloned into the test's directory, never opened in place.
PREVIEW_IMMUTABLE_ENV = "VIBE_PREVIEW_IMMUTABLE_DIR"
PREVIEW_CONFIG = ROOT / "infra/preview-deploy/haskell-preview/config/config.json"


def _clone_tree(src: Path, dst: Path) -> None:
    """Copy ``src`` to ``dst`` by copy-on-write clones where the file system has them."""
    flags = ["-c", "-R"] if sys.platform == "darwin" else ["-R", "--reflink=auto"]
    subprocess.run(["cp", *flags, str(src), str(dst)], check=True)
    for p in (dst, *dst.rglob("*")):
        p.chmod(p.stat().st_mode | 0o200)


@pytest.mark.slow
# Reads Haskell databases outside the repository, so it may skip (m7.0.15:
# "live oracles may be absent"; --require-oracles fails the skip).
@pytest.mark.oracle
def test_preview_snapshot_a_replays_to_snapshot_b(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Booting from Haskell's preview snapshot A over the ImmutableDB up to
    snapshot B reaches B's header state byte for byte.

    Haskell's own answer is B's ``state`` file: the same node's LedgerDB after
    reapplying every block from A to B. The test also reports the gap between
    A's ``AnnTip`` and the ImmutableDB tip, the suffix a Mithril boot replays.
    """
    ab = os.environ.get(PREVIEW_AB_ENV)
    immutable = os.environ.get(PREVIEW_IMMUTABLE_ENV)
    if not ab or not immutable:
        pytest.skip(
            f"set {PREVIEW_AB_ENV} and {PREVIEW_IMMUTABLE_ENV} to run the preview A->B replay"
        )
    snaps = sorted((Path(ab) / "ledger").iterdir(), key=lambda p: int(p.name.split("_")[0]))
    assert len(snaps) == 2, snaps
    snap_a, snap_b = snaps
    a_tip = decode_ext_ledger_state((snap_a / "state").read_bytes()).header_state.header_state_tip
    b_hs = decode_ext_ledger_state((snap_b / "state").read_bytes()).header_state

    db = tmp_path / "db"
    db.mkdir()
    _clone_tree(Path(immutable), db / "immutable")
    (db / "ledger").mkdir()
    _clone_tree(snap_a, db / "ledger" / snap_a.name)

    b = boot(db, monkeypatch, pinfo_and_storage=_protocol_info(PREVIEW_CONFIG))
    gap_blocks = b_hs.header_state_tip.ann_tip_block_no - a_tip.ann_tip_block_no
    print(f"AnnTip to ImmutableDB tip: {gap_blocks} blocks")
    assert b.loaded is not None and b.loaded.ds_number == a_tip.ann_tip_slot_no
    assert len(b.replayed) == gap_blocks
    assert b.header_state.header_state_tip == b_hs.header_state_tip
    assert _praos_bytes(b.header_state) == _praos_bytes(b_hs)
