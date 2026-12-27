"""M7.3.14b: a Mithril boot starts from the ledger snapshot's ``HeaderState`` (CPH-10, LIVE-8).

The database is the db-synthesizer 11.2.4 devnet chain
``tests/conformance/vectors/block/devnet-conway-chain``: 37 ImmutableDB chunks,
109 Conway blocks up to slot 1812, and the four LedgerDB snapshots
db-analyser 11.2.4 wrote at slots 0, 671, 1293 and 1812. ``env/`` is its node
configuration (k = 5, 500-slot epochs, every era from epoch 0). Each test lays
it out as a node's ``db/`` (``immutable/`` and ``ledger/<n>_db-analyser``) and
boots the node's storage path (``run._legacy_async_init``) or the boot's
:func:`~vibe.cardano.consensus.ledger.header_replay.boot_header_state` on it.

The oracle is Haskell's own: the ``PraosState`` inside the header state of
``snapshot/1812_db-analyser/state``, which db-analyser wrote at the chain's
tip. Booting from 0, 671 or 1293 re-applies the ImmutableDB headers after the
snapshot (Haskell's ``initialize`` / ``replayStartingWith``,
Storage/LedgerDB/API.hs:532-700, header half of ``reapplyBlockLedgerResult``,
Ledger/Extended.hs:386-400) and must reach those bytes exactly; three mutants
of the replay (a skipped epoch tick, a wrong ``EpochInfo``, a start one block
off the ``AnnTip``) must not. 6.4c's ``open_db`` reaches the same header state
through whole-block replay (tests/storage/ledger_db_v2/test_open_in_place.py on
its branch), which cross-checks this header-only shortcut.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.blockchain_time import RelativeTime, SlotLength
from vibe.cardano.consensus.hardfork.cardano.node import (
    cardano_consensus_config,
    cardano_ledger_config,
)
from vibe.cardano.consensus.hardfork.cardano.protocol_params import read_cardano_protocol_params
from vibe.cardano.consensus.hardfork.combinator import protocol as hfp
from vibe.cardano.consensus.hardfork.combinator.state import Current, HardForkState, Past
from vibe.cardano.consensus.hardfork.history.epoch_info import fixed_epoch_info
from vibe.cardano.consensus.hardfork.history.summary import INIT_BOUND, Bound
from vibe.cardano.consensus.ledger import header_replay
from vibe.cardano.consensus.ledger.header_replay import (
    NonConwayHeaderInReplay,
    NoUsableLedgerSnapshot,
    boot_header_state,
    legacy_praos_state_of,
)
from vibe.cardano.consensus.ledger.snapshot import decode_ext_ledger_state
from vibe.cardano.consensus.praos_state import NEUTRAL
from vibe.cardano.consensus.protocol import praos
from vibe.cardano.consensus.protocol.praos import TickedPraosState, encode_praos_state
from vibe.cardano.consensus.shelley.ledger import get_pparams
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.cardano.node.config import NodeConfig
from vibe.cardano.node.run import _legacy_async_init, _open_immutable_db
from vibe.cardano.storage.cardano_disk import CardanoDiskHeader
from vibe.cardano.storage.immutable_db.chunks import simple_chunk_info
from vibe.cardano.storage.immutable_db.types import ValidationPolicy
from vibe.cardano.storage.ledger_db.api import (
    InitFailureRead,
    InitFailureTooRecent,
    ReadMetadataError,
    StreamCorruptedError,
)
from vibe.cardano.storage.ledger_db.snapshots import UnknownSnapshotEncodingVersion
from vibe.cardano.sync import mithril

pytestmark = pytest.mark.golden

ROOT = Path(__file__).resolve().parents[4]
CHAIN = ROOT / "tests/conformance/vectors/block/devnet-conway-chain"
CONFIG = CHAIN / "env/configuration.yaml"
#: A db-analyser snapshot of another devnet chain, at a slot this chain leaves empty.
FOREIGN_1349 = ROOT / "tests/conformance/vectors/ledger/devnet-conway/snapshot/1349_db-analyser"
K = 5
EPOCH_LENGTH = 500
F = 0.05
SLOTS_PER_KES_PERIOD = 129_600
#: The headers after each snapshot up to the chain's tip (109 blocks, slots 0..1812).
REPLAYED = {0: 108, 671: 57, 1293: 24, 1812: 0}
BLOCKS = json.loads((CHAIN / "chain.json").read_text())["blocks"]

PARAMS = read_cardano_protocol_params(
    build_node_configuration(["run", "--config", str(CONFIG)]).protocol_config
)
CONSENSUS_CFG = cardano_consensus_config(PARAMS)
LEDGER_CFG = cardano_ledger_config(PARAMS)


def _haskell_tip_header_state() -> Any:
    return decode_ext_ledger_state(
        (CHAIN / "snapshot/1812_db-analyser/state").read_bytes()
    ).header_state


HASKELL_TIP = _haskell_tip_header_state()
HASKELL_PRAOS = HASKELL_TIP.header_state_chain_dep.current.current_state
HASKELL_PRAOS_BYTES = encode_praos_state(HASKELL_PRAOS)


def _praos_bytes(header_state: Any) -> bytes:
    return encode_praos_state(header_state.header_state_chain_dep.current.current_state)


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


def open_imm(db: Path) -> Any:
    epoch_slots = PARAMS.byron_protocol_params.byron_genesis.epoch_slots
    return _open_immutable_db(
        db / "immutable",
        simple_chunk_info(epoch_slots),
        ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK,
        SLOTS_PER_KES_PERIOD,
    )


def boot(db: Path) -> Any:
    imm = open_imm(db)
    try:
        return boot_header_state(db / "ledger", imm, CONSENSUS_CFG, LEDGER_CFG)
    finally:
        imm.close_db()


def node_config(db: Path) -> NodeConfig:
    genesis = (CHAIN / "env/shelley-genesis.json").read_bytes()
    return NodeConfig(
        network_magic=42,
        epoch_length=EPOCH_LENGTH,
        security_param=K,
        active_slot_coeff=F,
        db_path=db,
        shelley_genesis_hash=hashlib.blake2b(genesis, digest_size=32).digest(),
        protocol_params=json.loads(genesis)["protocolParams"],
        slots_per_kes_period=SLOTS_PER_KES_PERIOD,
        cardano_protocol_params=PARAMS,
    )


# ---------------------------------------------------------------------------
# The node's boot reaches Haskell's header state at the tip
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("start", sorted(REPLAYED))
async def test_boot_replays_the_snapshot_header_state_to_haskells_tip(
    tmp_path: Path, start: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``_legacy_async_init`` from snapshot ``start``: the replayed ``PraosState`` is
    the one db-analyser wrote at 1812, byte for byte; the legacy state the
    ChainDB runs holds its nonces; the reported protocol version is the
    ledger's (LIVE-8).
    """
    db = lay_out(tmp_path, (start,))
    seen: list[Any] = []
    real = mithril.bootstrap_ext_ledger_state

    def spy(*args: Any, **kw: Any) -> Any:
        out = real(*args, **kw)
        seen.append(out)
        return out

    monkeypatch.setattr(mithril, "bootstrap_ext_ledger_state", spy)
    comps = await _legacy_async_init(node_config(db))
    chain_db = comps["chain_db"]
    try:
        (sb,) = seen
        assert sb.replayed == REPLAYED[start]
        assert sb.snapshot.ds_number == start
        assert _praos_bytes(sb.header_state) == HASKELL_PRAOS_BYTES
        assert sb.header_state.header_state_tip == HASKELL_TIP.header_state_tip

        legacy = chain_db.praos_state_tvar.value
        h = HASKELL_PRAOS
        assert legacy.epoch_nonce == h.praos_state_epoch_nonce.hash
        assert legacy.evolving_nonce == h.praos_state_evolving_nonce.hash
        assert legacy.candidate_nonce == h.praos_state_candidate_nonce.hash
        assert legacy.lab_nonce == h.praos_state_lab_nonce.hash
        assert legacy.last_epoch_block_nonce == (
            h.praos_state_last_epoch_block_nonce.hash or NEUTRAL
        )
        assert legacy.current_epoch == 1812 // EPOCH_LENGTH
        assert legacy.randomness_stabilisation_window == 400  # ceiling (4k/f) = 4*5/0.05
        assert chain_db.praos_nonce_tvar.value == h.praos_state_epoch_nonce.hash

        # LIVE-8: the ledger's protocol version, not the positional parse's.
        pv = get_pparams(
            sb.ext_ledger_state.ledger_state.current.current_state.shelley_ledger_state
        ).cpp_protocol_version
        reported = comps["node_kernel"]._protocol_params["protocolVersion"]
        assert reported == {"major": pv.major, "minor": pv.minor}
    finally:
        chain_db.close()


@pytest.mark.parametrize("start", (0, 671, 1293))
def test_boot_header_state_matches_haskell(tmp_path: Path, start: int) -> None:
    sb = boot(lay_out(tmp_path, (start,)))
    assert sb.replayed == REPLAYED[start]
    assert _praos_bytes(sb.header_state) == HASKELL_PRAOS_BYTES


# ---------------------------------------------------------------------------
# Mutants of the replay: each must miss Haskell's bytes
# ---------------------------------------------------------------------------


def test_mutant_skipped_epoch_tick_misses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A tick that never rotates the nonces (from 0 the replay crosses epochs 1-3)."""
    monkeypatch.setattr(
        praos, "tick_chain_dep_state", lambda _cfg, lv, _slot, st: TickedPraosState(st, lv)
    )
    sb = boot(lay_out(tmp_path, (0,)))
    assert _praos_bytes(sb.header_state) != HASKELL_PRAOS_BYTES


def test_mutant_wrong_epoch_info_misses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A 400-slot ``EpochInfo`` in place of the HFC's 500-slot one."""
    wrong = fixed_epoch_info(400, SlotLength(Fraction(1)))
    monkeypatch.setattr(hfp, "epoch_info_precomputed_transition_info", lambda *_a: wrong)
    sb = boot(lay_out(tmp_path, (0,)))
    assert _praos_bytes(sb.header_state) != HASKELL_PRAOS_BYTES


@pytest.mark.parametrize("off", (-1, +1), ids=("one-early", "one-late"))
def test_mutant_off_by_one_ann_tip_misses(
    tmp_path: Path, off: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The replay starts one block before (re-applies the snapshot's tip again) or
    after (skips the first header) the snapshot's ``AnnTip``.
    """
    from vibe.cardano.consensus.block.real_point import RealPoint
    from vibe.cardano.storage.immutable_db.api import (
        BlockComponent,
        iterator_to_list,
        stream_all,
        tuple_component,
    )

    db = lay_out(tmp_path, (671,))
    imm = open_imm(db)
    try:
        points = iterator_to_list(
            stream_all(imm, tuple_component(BlockComponent.GET_SLOT, BlockComponent.GET_HASH))
        )
    finally:
        imm.close_db()
    real = header_replay._HeaderReplayInit.init_from_snapshot

    def shifted(self: Any, ds: Any) -> Any:
        replay, pt = real(self, ds)
        i = next(i for i, (slot, _) in enumerate(points) if slot == pt.slot) + off
        return replay, RealPoint(*points[i])

    monkeypatch.setattr(header_replay._HeaderReplayInit, "init_from_snapshot", shifted)
    sb = boot(db)
    assert sb.replayed == REPLAYED[671] - off
    assert _praos_bytes(sb.header_state) != HASKELL_PRAOS_BYTES


# ---------------------------------------------------------------------------
# tryNewestFirst and the failure contract (stop with a clear error)
# ---------------------------------------------------------------------------


def _v2(db: Path, n: int) -> None:
    """Snapshot ``n``'s ``state`` as a snapshot encoding v2 file: ``[2, []]``."""
    (db / "ledger" / f"{n}_db-analyser" / "state").write_bytes(bytes([0x82, 0x02, 0x80]))


async def test_a_v2_snapshot_stops_the_boot_with_unknown_encoding_version(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The only snapshot is encoding v2 (cardano-node 11.3): the node does not start,
    and the error is ``UnknownSnapshotEncodingVersion``, not a silent ``None``.
    """
    db = lay_out(tmp_path, (1812,))
    _v2(db, 1812)
    with (
        caplog.at_level(logging.WARNING, logger=header_replay.__name__),
        pytest.raises(NoUsableLedgerSnapshot) as err,
    ):
        await _legacy_async_init(node_config(db))
    assert isinstance(err.value.__cause__, UnknownSnapshotEncodingVersion)
    (skip,) = err.value.skipped
    assert isinstance(skip.failure, InitFailureRead)
    assert isinstance(skip.error, UnknownSnapshotEncodingVersion)
    assert "UnknownSnapshotEncodingVersion" in str(err.value)
    assert "1812_db-analyser skipped" in caplog.text


def test_a_v2_snapshot_is_skipped_for_the_next_newest(tmp_path: Path) -> None:
    """``tryNewestFirst``: the v2 1812 is skipped and 671 loads and replays."""
    db = lay_out(tmp_path, (671, 1812))
    _v2(db, 1812)
    sb = boot(db)
    assert sb.snapshot.ds_number == 671
    assert [s.snapshot.ds_number for s in sb.skipped] == [1812]
    assert isinstance(sb.skipped[0].error, UnknownSnapshotEncodingVersion)
    assert _praos_bytes(sb.header_state) == HASKELL_PRAOS_BYTES


def test_a_snapshot_without_meta_is_skipped(tmp_path: Path) -> None:
    db = lay_out(tmp_path, (671, 1293))
    (db / "ledger" / "1293_db-analyser" / "meta").unlink()
    sb = boot(db)
    assert sb.snapshot.ds_number == 671
    (skip,) = sb.skipped
    assert isinstance(skip.failure.error, ReadMetadataError)


def test_a_corrupt_tables_crc_is_skipped(tmp_path: Path) -> None:
    db = lay_out(tmp_path, (671, 1293))
    tables = db / "ledger" / "1293_db-analyser" / "tables"
    tables.write_bytes(tables.read_bytes() + b"\x00")
    sb = boot(db)
    assert sb.snapshot.ds_number == 671
    assert "ReadSnapshotDataCorruption" in sb.skipped[0].reason()


def test_a_too_recent_snapshot_is_refused(tmp_path: Path) -> None:
    """The ImmutableDB holds chunks 0-27 (tip slot 1399): 1812 is past it
    (``InitFailureTooRecent``, API.hs:607-612) and 1293 loads, replaying to 1399.
    """
    db = lay_out(tmp_path, (1293, 1812), chunks=28)
    sb = boot(db)
    assert sb.snapshot.ds_number == 1293
    (skip,) = sb.skipped
    assert isinstance(skip.failure, InitFailureTooRecent)
    assert sb.header_state.header_state_tip.ann_tip_slot_no == 1399
    assert sb.replayed == sum(1 for b in BLOCKS if 1293 < b["slot"] <= 1399)


def test_only_too_recent_snapshots_stop_the_boot(tmp_path: Path) -> None:
    db = lay_out(tmp_path, (1812,), chunks=28)
    with pytest.raises(NoUsableLedgerSnapshot, match="InitFailureTooRecent"):
        boot(db)


def test_an_ann_tip_missing_from_the_immutable_db_fails_closed(tmp_path: Path) -> None:
    """A snapshot whose point (slot 1349) this ImmutableDB does not hold:
    ``replayStartingWith``'s critical invariant violation (API.hs:687-692).
    """
    db = lay_out(tmp_path, ())
    shutil.copytree(FOREIGN_1349, db / "ledger" / "1349_db-analyser")
    with pytest.raises(StreamCorruptedError, match="Critical invariant violation"):
        boot(db)


def test_a_non_conway_header_in_the_suffix_fails_closed() -> None:
    sb_state = HASKELL_TIP
    babbage = CardanoDiskHeader(6, b"", 1813, 109, b"\x00" * 32, None)  # type: ignore[arg-type]
    replay = header_replay._Replay(sb_state, None, None, 0)  # type: ignore[arg-type]
    with pytest.raises(NonConwayHeaderInReplay, match="disk tag 6"):
        header_replay._reapply_header(CONSENSUS_CFG, babbage, replay)


def test_legacy_conversion_maps_the_neutral_nonce() -> None:
    """``NeutralNonce`` becomes the legacy 32 zero bytes; the epoch is ``slot // epoch_length``."""
    from dataclasses import replace

    from vibe.cardano.consensus.header_validation import HeaderState
    from vibe.cardano.ledger.core.base_types import NEUTRAL_NONCE

    cd = HASKELL_TIP.header_state_chain_dep
    st = replace(cd.current.current_state, praos_state_lab_nonce=NEUTRAL_NONCE)
    hs = HeaderState(
        HASKELL_TIP.header_state_tip,
        HardForkState(cd.past, Current(cd.current.current_start, st)),
    )
    legacy = legacy_praos_state_of(hs, epoch_length=432, security_param=K, active_slot_coeff=F)
    assert legacy.lab_nonce == NEUTRAL
    assert legacy.current_epoch == 1812 // 432
    assert legacy.randomness_stabilisation_window == 400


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
    """Boot from 671 over the Byron-offset telescope; the slots whose tick rotated."""
    real_init = header_replay._HeaderReplayInit.init_from_snapshot

    def offset(self: Any, ds: Any) -> Any:
        replay, pt = real_init(self, ds)
        tel = _byron_offset_telescope(replay.ledger_telescope)
        return dataclasses.replace(replay, ledger_telescope=tel), pt

    real_tick = praos.tick_chain_dep_state
    rotated: list[int] = []

    def spy(cfg: Any, lv: Any, slot: int, st: Any) -> Any:
        out = real_tick(cfg, lv, slot, st)
        if out.ticked_praos_state_chain_dep_state != st:
            rotated.append(slot)
        return out

    monkeypatch.setattr(header_replay._HeaderReplayInit, "init_from_snapshot", offset)
    monkeypatch.setattr(praos, "tick_chain_dep_state", spy)
    boot(db)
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


def test_a_skipped_epoch_rotates_the_nonces_once(tmp_path: Path) -> None:
    """CPH-10: a header two epochs after the last one rotates once (``isNewEpoch``,
    Praos.hs:442-468), not once per epoch crossed as the deleted fold did.

    The state is snapshot 671's (epoch 1); the header is the chain's block at
    1519 (epoch 3). The ledger tip is put at 1499 so the horizon covers it, as
    a chain whose safe zone is at least an epoch allows (3k/f >= epoch length).
    One rotation: epoch nonce := candidate ⭒ last-epoch-block nonce, previous
    := the old epoch nonce, last-epoch-block := the LAB nonce; the reupdate
    leaves those three alone.
    """
    from vibe.cardano.consensus.hardfork.combinator.state import TransitionUnknown
    from vibe.cardano.ledger.core.base_types import nonce_combine
    from vibe.cardano.storage.immutable_db.api import BlockComponent, iterator_to_list, stream_all

    db = lay_out(tmp_path, (671,))
    imm = open_imm(db)
    try:
        (hdr,) = [
            h
            for h in iterator_to_list(stream_all(imm, BlockComponent.GET_HEADER))
            if h.slot == 1519
        ]
    finally:
        imm.close_db()
    ext = decode_ext_ledger_state((CHAIN / "snapshot/671_db-analyser/state").read_bytes())
    lst = ext.ledger_state
    telescope = HardForkState(lst.past, Current(lst.current.current_start, None))
    replay = header_replay._Replay(ext.header_state, TransitionUnknown(1499), telescope, 0)
    before = ext.header_state.header_state_chain_dep.current.current_state
    assert before.praos_state_last_slot // EPOCH_LENGTH == 1

    out = header_replay._reapply_header(CONSENSUS_CFG, hdr, replay)
    after = out.header_state.header_state_chain_dep.current.current_state
    assert after.praos_state_epoch_nonce == nonce_combine(
        before.praos_state_candidate_nonce, before.praos_state_last_epoch_block_nonce
    )
    assert after.praos_state_previous_epoch_nonce == before.praos_state_epoch_nonce
    assert after.praos_state_last_epoch_block_nonce == before.praos_state_lab_nonce
    assert after.praos_state_last_slot == 1519


# ---------------------------------------------------------------------------
# A missing snapshot file stops the boot (Haskell's withFile FsError)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("missing", ("state", "tables"))
def test_a_missing_snapshot_file_stops_the_boot(tmp_path: Path, missing: str) -> None:
    """``readIncremental`` opens the file with ``withFile`` (Util/CBOR.hs:206-207):
    a missing one throws ``FsError`` outside ``loadSnapshot``'s ``ExceptT``, so
    ``initialize`` stops (V2.hs:97-106) instead of trying the older 671.
    """
    db = lay_out(tmp_path, (671, 1293))
    (db / "ledger" / "1293_db-analyser" / missing).unlink()
    with pytest.raises(FileNotFoundError):
        boot(db)


@pytest.mark.parametrize(
    "failure", ("no-usable-snapshot", "missing-state", "non-conway-chain-dep-state")
)
async def test_a_boot_failure_closes_the_chain_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """The node's boot closes the ChainDB before re-raising: when no snapshot
    is usable (the only one is encoding v2), for a missing snapshot file, and
    for a chain-dependent state the legacy conversion refuses (a non-Conway
    snapshot with no header to replay).
    """
    from vibe.cardano.storage.chaindb import ChainDB

    db = lay_out(tmp_path, (1812,))
    expected: type[BaseException]
    if failure == "no-usable-snapshot":
        _v2(db, 1812)
        expected = NoUsableLedgerSnapshot
    elif failure == "missing-state":
        (db / "ledger" / "1812_db-analyser" / "state").unlink()
        expected = FileNotFoundError
    else:

        def refuse(*_a: Any, **_kw: Any) -> Any:
            raise NonConwayHeaderInReplay("the chain-dependent state is in era 5")

        monkeypatch.setattr(header_replay, "legacy_praos_state_of", refuse)
        expected = NonConwayHeaderInReplay
    closed: list[bool] = []
    real_close = ChainDB.close

    def close(self: Any) -> Any:
        closed.append(True)
        return real_close(self)

    monkeypatch.setattr(ChainDB, "close", close)
    with pytest.raises(expected):
        await _legacy_async_init(node_config(db))
    assert closed == [True]


# ---------------------------------------------------------------------------
# PERSIST_VERSION 5: only a Mithril database's v4 cache is discarded
# ---------------------------------------------------------------------------


def _write_v4_cache(db: Path, epoch_nonce: bytes) -> None:
    from vibe.cardano.consensus.praos_state import PraosState

    (db / PraosState.PERSIST_FILENAME).write_text(
        json.dumps(
            {
                "version": 4,
                "source": "computed",
                "epoch_nonce": epoch_nonce.hex(),
                "evolving_nonce": "22" * 32,
                "candidate_nonce": "33" * 32,
                "lab_nonce": "44" * 32,
                "last_epoch_block_nonce": "55" * 32,
                "current_epoch": 1812 // EPOCH_LENGTH,
                "epoch_length": EPOCH_LENGTH,
                "security_param": K,
                "active_slot_coeff": F,
                "randomness_stabilisation_window": 400,
            }
        )
    )


@pytest.mark.parametrize("mithril", (False, True), ids=("synced-from-genesis", "mithril"))
async def test_a_v4_nonce_cache_is_kept_only_without_a_snapshot(
    tmp_path: Path, mithril: bool
) -> None:
    """A database with no ledger snapshot (synced from genesis) has no other nonce
    source and its v4 cache never came from the deleted fold: it is kept. A
    Mithril database's v4 cache is discarded and the snapshot's nonces win.
    """
    cached = bytes.fromhex("11" * 32)
    db = lay_out(tmp_path, (1812,) if mithril else ())
    _write_v4_cache(db, cached)
    comps = await _legacy_async_init(node_config(db))
    chain_db = comps["chain_db"]
    try:
        nonce = chain_db.praos_state_tvar.value.epoch_nonce
        if mithril:
            assert nonce == HASKELL_PRAOS.praos_state_epoch_nonce.hash
        else:
            assert nonce == cached
    finally:
        chain_db.close()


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
def test_preview_snapshot_a_replays_to_snapshot_b(tmp_path: Path) -> None:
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

    params = read_cardano_protocol_params(
        build_node_configuration(["run", "--config", str(PREVIEW_CONFIG)]).protocol_config
    )
    imm = _open_immutable_db(
        db / "immutable",
        simple_chunk_info(params.byron_protocol_params.byron_genesis.epoch_slots),
        ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK,
        SLOTS_PER_KES_PERIOD,
    )
    try:
        tip = imm.get_tip()
        assert (tip.slot_no, tip.block_no) == (
            b_hs.header_state_tip.ann_tip_slot_no,
            b_hs.header_state_tip.ann_tip_block_no,
        ), "the ImmutableDB must end at snapshot B's AnnTip"
        gap_slots = tip.slot_no - a_tip.ann_tip_slot_no
        gap_blocks = tip.block_no - a_tip.ann_tip_block_no
        sb = boot_header_state(
            db / "ledger", imm, cardano_consensus_config(params), cardano_ledger_config(params)
        )
    finally:
        imm.close_db()

    print(f"AnnTip to ImmutableDB tip: {gap_slots} slots, {gap_blocks} blocks")
    assert sb.snapshot.ds_number == a_tip.ann_tip_slot_no
    assert sb.replayed == gap_blocks
    assert sb.header_state.header_state_tip == b_hs.header_state_tip
    assert _praos_bytes(sb.header_state) == _praos_bytes(b_hs)
