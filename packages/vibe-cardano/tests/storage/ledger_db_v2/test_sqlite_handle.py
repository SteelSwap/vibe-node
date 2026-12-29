"""The sqlite store backend under the LedgerDB: the layered handle and ``SqliteArgs`` (M7.6.9d).

Evidence:

* the kit's handle checks
  (:func:`~vibe.cardano.testing.table_backend_kit.run_handle_kit`): one
  random script over :class:`~vibe.cardano.storage.ledger_db.v2.sqlite_handle.SqliteResources`
  and the in-memory backend (Haskell's V2InMemory, the reference), every
  open handle answering ``read``, ``read_range``, ``read_all`` and
  ``tables_size`` alike after every push, duplicate, fold (some skipped on a
  busy store), close and leaked handle;
* ``initialize`` through ``SqliteArgs`` over the 11.2.4 devnet chain and
  db-analyser's snapshots (the ChainDB opened as the node opens it): the
  same snapshot choice, Haskell's header state at 1812 byte for byte, and
  the same ``GetUTxOWhole`` answer (SHA-256 of the encoded result) as the
  in-memory backend;
* a damaged temporary snapshot is skipped and deleted, and the next one
  restored, as with the in-memory backend (``tryNewestFirst``,
  API.hs:586-653);
* an exception inside a restore leaves the store as it was;
* a snapshot taken from a restored handle is db-analyser's ``tables`` and
  ``state`` byte for byte;
* the store's file name never parses as a snapshot (``snapshotFromPath``,
  Snapshots.hs:305-315).

Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LSM`` (LSM.hs:214-742),
the on-disk backend this one stands for.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import shutil
import tempfile
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.cardano.node import ProtocolInfo, protocol_info_cardano
from vibe.cardano.consensus.hardfork.cardano.protocol_params import protocol_params_from_files
from vibe.cardano.consensus.hardfork.combinator import ledger as hfl
from vibe.cardano.consensus.ledger import query as q
from vibe.cardano.consensus.ledger.extended import ExtLedgerCfg, TopLevelConfig
from vibe.cardano.consensus.ledger.snapshot import (
    cardano_snapshot_codec,
    cardano_store_snapshot_codec,
    decode_ext_ledger_state,
    encode_header_state,
)
from vibe.cardano.consensus.miniprotocol.local_state_query.server import chain_db_get_view
from vibe.cardano.consensus.shelley import query as sq
from vibe.cardano.consensus.shelley.network_protocol_version import ShelleyNodeToClientVersion
from vibe.cardano.consensus.shelley.query_result import encode_shelley_result
from vibe.cardano.ledger.core.state.utxo import UTxO
from vibe.cardano.ledger.state_store.store import FILE_NAME, STAGING_SUFFIX
from vibe.cardano.network.node_to_client.local_state_query.type import VolatileTip
from vibe.cardano.node import chain_db_open as cdo
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.cardano.node.protocol.cardano import read_genesis_files
from vibe.cardano.storage.chain_db.args import RelativeMountPoint, default_args
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.ledger_db import open_db as open_db_module
from vibe.cardano.storage.ledger_db import snapshots as sn
from vibe.cardano.storage.ledger_db.api import (
    DiskSnapshot,
    InitFailure,
    InitFailureRead,
    InitFromSnapshot,
    PointNotOnChain,
    PointTooOld,
    ReadSnapshotDataCorruption,
)
from vibe.cardano.storage.ledger_db.v2.in_memory import InMemoryArgs
from vibe.cardano.storage.ledger_db.v2.sqlite_backend import SqliteTableBackend
from vibe.cardano.storage.ledger_db.v2.sqlite_handle import SqliteArgs, SqliteResources
from vibe.cardano.testing import table_backend_kit as kit
from vibe.cardano.testing.fakes.era_ledger import EnvelopeOnlyEraLedger
from vibe.cardano.testing.fakes.fs import SimHasFS
from vibe.cardano.testing.fakes.read_only_fs import ReadOnlyHasFS
from vibe.core.resource_registry import with_registry

ROOT = Path(__file__).resolve().parents[5]
CHAIN = ROOT / "tests/conformance/vectors/block/devnet-conway-chain"
SNAPS = ("0_db-analyser", "671_db-analyser", "1293_db-analyser", "1812_db-analyser")
NO_CFG = ExtLedgerCfg(TopLevelConfig(None, None, None, None, None, {}))
V15 = ShelleyNodeToClientVersion.ShelleyNodeToClientVersion15


# ---------------------------------------------------------------------------
# The kit's handle checks
# ---------------------------------------------------------------------------


def _kit_args() -> SqliteArgs:
    return SqliteArgs(
        encode_key=kit.kit_key_bytes,
        decode_key=kit.kit_key_from_bytes,
        encode_value=kit.kit_value_bytes,
        decode_value=kit.kit_value_from_bytes,
        get_tip=lambda _st: None,
    )


def _kit_factory(tmp_path: Path) -> tuple[list[SqliteResources], Any]:
    made: list[SqliteResources] = []

    def make(tracer: Any) -> SqliteResources:
        res = _kit_args().mk_resources(tracer, Path(tempfile.mkdtemp(dir=tmp_path)))
        made.append(res)
        return res

    return made, make


_KIT_STEPS = 40


@pytest.mark.parametrize("seed", range(24))
def test_handle_kit_against_the_in_memory_reference(tmp_path: Path, seed: int) -> None:
    """Every open sqlite handle answers as its in-memory twin, through folds, skipped folds and leaks.

    One short seed of :func:`~vibe.cardano.testing.table_backend_kit.run_handle_kit`
    per test: 24 seeds of 40 steps, the 960 steps that 8 seeds of 120 ran,
    at under 0.5 s each here. A loaded CI runner ran the 120-step seeds about
    20 times slower than that, and one passed the 60 s per-test limit. Every
    seed folds; seed 0 also skips a fold on a busy store.
    """
    made, make = _kit_factory(tmp_path)
    kit.check_handles_against_reference(make, seed=seed, steps=_KIT_STEPS)
    assert sum(r.folds for r in made) > 0
    if seed == 0:
        assert sum(r.skipped_folds for r in made) > 0


def test_a_held_handle_survives_folds(tmp_path: Path) -> None:
    """The kit's held-handle check (the rest of ``run_handle_kit``)."""
    _made, make = _kit_factory(tmp_path)
    kit.check_held_handle_survives_folds(make)


def test_a_fold_moves_the_anchors_descendants_and_leaves_held_ancestors(tmp_path: Path) -> None:
    """The anchor's descendants move onto the new version; an older handle keeps its pin and answers."""
    from vibe.cardano.storage.ledger_db.api import Insert, StateRef
    from vibe.cardano.storage.ledger_db.diff import DELETE

    res = _kit_args().mk_resources(lambda _e: None, tmp_path)
    try:
        g = res.create_and_populate_state_ref_from_genesis("st", {1: 10, 2: 20}).tables
        a = g.duplicate_with_diffs("st", "st", {3: Insert(30), 1: DELETE})
        b = a.duplicate_with_diffs("st", "st", {4: Insert(40)})
        res.compact_to(StateRef("st", a))
        assert res.folds == 1
        assert a._slot.layers == () and len(b._slot.layers) == 1
        assert a._slot.base is b._slot.base is not g._slot.base
        assert g.read("st", [1, 2, 3, 4]) == {1: 10, 2: 20}
        assert b.read("st", [1, 2, 3, 4]) == {2: 20, 3: 30, 4: 40}
        assert (a.tables_size, b.tables_size, g.tables_size) == (2, 3, 2)
        assert res.backend is not None
        assert res.backend.committed().gen_label.gen_no == 1  # type: ignore[union-attr]
        for h in (g, a, b):
            h.close()
        assert res.open_handles == 0
    finally:
        res.release_resources()


def test_the_store_file_never_parses_as_a_snapshot(tmp_path: Path) -> None:
    """``<db>/ledger/ledger-state-maps.sqlite`` and its siblings are not snapshot names."""
    for name in (
        FILE_NAME,
        f"{FILE_NAME}-wal",
        f"{FILE_NAME}-shm",
        f"{FILE_NAME}{STAGING_SUFFIX}",
    ):
        assert sn.snapshot_from_path(name) is None
    shutil.copytree(CHAIN / "snapshot" / SNAPS[-1], tmp_path / SNAPS[-1])
    res = SqliteArgs().mk_resources(lambda _e: None, tmp_path)
    try:
        assert (tmp_path / FILE_NAME).exists()
        assert sn.default_list_snapshots(io_has_fs(MountPoint(str(tmp_path)))) == [
            DiskSnapshot(1812, "db-analyser")
        ]
    finally:
        res.release_resources()


# ---------------------------------------------------------------------------
# initialize through SqliteArgs over the devnet chain
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def pinfo_and_storage() -> tuple[ProtocolInfo, cdo.NodeStorageConfig]:
    nc = build_node_configuration(["run", "--config", str(CHAIN / "env/configuration.yaml")])
    files = read_genesis_files(nc.protocol_config, nc.protocol_files)
    params = protocol_params_from_files(nc.protocol_config, files)
    genesis_dir = Path(nc.protocol_config.shelley.genesis_file).parent
    pinfo = protocol_info_cardano(io_has_fs(MountPoint(str(genesis_dir))), params)
    return pinfo, cdo.cardano_storage_config(params)


def _haskell(slot: int) -> Any:
    return decode_ext_ledger_state((CHAIN / "snapshot" / f"{slot}_db-analyser/state").read_bytes())


class _Capture:
    """Backend args that keep the resources they make."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.made: list[Any] = []

    def mk_resources(self, tracer: Any, ledger_dir: Path | None) -> Any:
        res = self.inner.mk_resources(tracer, ledger_dir)
        self.made.append(res)
        return res


def _ledger_dir(tmp: Path, visible: tuple[str, ...]) -> Path:
    d = tmp / "ledger"
    d.mkdir(parents=True)
    for s in visible:
        shutil.copytree(CHAIN / "snapshot" / s, d / s)
    return d


def _open_and_read(
    pinfo_and_storage: tuple[ProtocolInfo, cdo.NodeStorageConfig],
    ledger: Path,
    flavor: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, Any]:
    """Open the ChainDB over the frozen chain and ``ledger``; the init log, header state and UTxO digest."""
    pinfo, storage = pinfo_and_storage
    logs: list[Any] = []
    initialize = open_db_module.initialize

    def spy(*a: Any, **kw: Any) -> Any:
        log, db0 = initialize(*a, **kw)
        logs.append(log)
        return log, db0

    imm = ReadOnlyHasFS(io_has_fs(MountPoint(str(CHAIN / "immutable"))))
    vol, gsm = SimHasFS(), SimHasFS()
    lgr = io_has_fs(MountPoint(str(ledger)))

    def mk_imm(_rel: RelativeMountPoint) -> Any:
        return imm

    def mk_vol(rel: RelativeMountPoint) -> Any:
        return {"volatile": vol, "ledger": lgr, "gsm": gsm}[rel.path]

    out: dict[str, Any] = {}
    with (
        monkeypatch.context() as m,
        with_registry() as reg,
        hfl.with_era_ledgers({CardanoEra.CONWAY: EnvelopeOnlyEraLedger("Conway")}),
    ):
        m.setattr(open_db_module, "initialize", spy)
        db, _args, _internal = cdo.open_chain_db_internal(
            reg,
            pinfo.pinfo_config,
            pinfo.pinfo_init_ledger,
            mk_imm,
            mk_vol,
            storage,
            flavor_args=flavor,
            def_args=default_args(),
            launch_bg_tasks=False,
        )
        try:
            out["logs"] = logs
            out["header"] = encode_header_state(db.get_current_ledger().header_state)
            with with_registry() as rr:
                got = chain_db_get_view(db, rr)(VolatileTip())
                assert not isinstance(got, PointTooOld | PointNotOnChain)
                whole = q.BlockQuery(q.QueryIfCurrent(CardanoEra.CONWAY, sq.GetUTxOWhole()))
                utxo = q.answer_query(NO_CFG, got[1], whole)
            assert isinstance(utxo, UTxO)
            out["utxo_size"] = len(utxo.un_utxo)
            data = encode_shelley_result(V15, CardanoEra.CONWAY, sq.GetUTxOWhole(), utxo)
            out["utxo_sha256"] = hashlib.sha256(data).hexdigest()
        finally:
            asyncio.run(db.close_db())
    out["listing"] = sorted(p.name for p in ledger.iterdir() if sn.snapshot_from_path(p.name))
    return out


@pytest.mark.parametrize("visible", [SNAPS, SNAPS[:3]], ids=["at-1812", "replay-from-1293"])
def test_initialize_through_sqlite_args_matches_in_memory(
    pinfo_and_storage: tuple[ProtocolInfo, cdo.NodeStorageConfig],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    visible: tuple[str, ...],
) -> None:
    """Same snapshot, Haskell's 1812 header state, and an identical ``GetUTxOWhole`` digest."""
    from vibe.cardano.storage.ledger_db import ext_ledger as xl

    mem = _open_and_read(
        pinfo_and_storage,
        _ledger_dir(tmp_path / "mem", visible),
        InMemoryArgs(upgrade=xl.upgrade_tables),
        monkeypatch,
    )
    cap = _Capture(SqliteArgs())
    sql = _open_and_read(
        pinfo_and_storage,
        _ledger_dir(tmp_path / "sql", visible),
        cap,
        monkeypatch,
    )
    want_snap = DiskSnapshot(int(visible[-1].split("_")[0]), "db-analyser")
    for got in (mem, sql):
        assert [type(x) for x in got["logs"]] == [InitFromSnapshot]
        assert got["logs"][0].snapshot == want_snap
        assert got["header"] == encode_header_state(_haskell(1812).header_state)
    assert sql["utxo_sha256"] == mem["utxo_sha256"]
    assert sql["utxo_size"] == mem["utxo_size"] > 0
    assert sql["listing"] == mem["listing"]
    (res,) = cap.made
    assert isinstance(res, SqliteResources) and res.released
    # The replay folds the LedgerSeq anchor into the store as it moves (none at 1812).
    assert (res.folds > 0) == (visible != SNAPS)
    assert (tmp_path / "sql" / "ledger" / FILE_NAME).exists()


def test_a_damaged_snapshot_is_skipped_and_deleted_as_in_memory(
    pinfo_and_storage: tuple[ProtocolInfo, cdo.NodeStorageConfig],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A temporary 1812 whose checksum is wrong: ``ReadSnapshotDataCorruption``, deleted; 1293 restores."""
    from vibe.cardano.storage.ledger_db import ext_ledger as xl

    results = []
    for name, flavor in (
        ("mem", InMemoryArgs(upgrade=xl.upgrade_tables)),
        ("sql", SqliteArgs()),
    ):
        ledger = _ledger_dir(tmp_path / name, SNAPS[:3])
        shutil.copytree(CHAIN / "snapshot" / SNAPS[3], ledger / "1812")
        meta = (ledger / "1812" / "meta").read_text()
        (ledger / "1812" / "meta").write_text(meta.replace('"checksum":', '"checksum":1'))
        results.append(_open_and_read(pinfo_and_storage, ledger, flavor, monkeypatch))
    mem, sql = results
    for got in (mem, sql):
        (log,) = got["logs"]
        assert isinstance(log, InitFailure) and log.snapshot == DiskSnapshot(1812, None)
        assert log.failure == InitFailureRead(ReadSnapshotDataCorruption())
        assert isinstance(log.log, InitFromSnapshot)
        assert log.log.snapshot == DiskSnapshot(1293, "db-analyser")
        assert "1812" not in got["listing"]
    assert sql["listing"] == mem["listing"]
    assert sql["header"] == mem["header"]
    assert sql["utxo_sha256"] == mem["utxo_sha256"]


# ---------------------------------------------------------------------------
# The restore and the snapshot writer at the resources' level
# ---------------------------------------------------------------------------


def test_an_exception_during_a_restore_leaves_the_store_unchanged(tmp_path: Path) -> None:
    """A decoder that raises half way through the ``tables`` file: the store keeps the 1812 version."""
    ledger = tmp_path / "ledger"
    ledger.mkdir()
    for s in (SNAPS[2], SNAPS[3]):
        shutil.copytree(CHAIN / "snapshot" / s, ledger / s)
    fs = io_has_fs(MountPoint(str(ledger)))
    store_codec = cardano_store_snapshot_codec()
    boom = {"on": False}

    def stream(st: Any, d: Any, sink: Any) -> int:
        if boom["on"]:

            def broken(entries: Any) -> int:
                for i, _e in enumerate(entries):
                    if i == 1:
                        raise RuntimeError("stub: the decoder dies half way")
                return 0

            return store_codec.stream_tables_with_hint(st, d, broken)
        return store_codec.stream_tables_with_hint(st, d, sink)

    args = SqliteArgs(store_codec=dataclasses.replace(store_codec, stream_tables_with_hint=stream))
    res = args.mk_resources(lambda _e: None, ledger)
    try:
        got = res.open_state_ref_from_snapshot(
            None, cardano_snapshot_codec(), fs, DiskSnapshot(1812, "db-analyser")
        )
        assert isinstance(got, tuple), got
        ref, _pt = got
        before = dict(ref.tables.read_all(ref.state))
        label = res.store.label
        ref.tables.close()
        boom["on"] = True
        with pytest.raises(RuntimeError, match="half way"):
            res.open_state_ref_from_snapshot(
                None, cardano_snapshot_codec(), fs, DiskSnapshot(1293, "db-analyser")
            )
        assert res.store.label == label
        be = SqliteTableBackend(res.store)
        try:
            base = be.committed()
            assert base is not None and base.gen_label.slot == 1812
            rows = {k: v for batch in base.iter_all("utxo") for k, v in batch}
        finally:
            be.close()
        assert len(rows) == len(before) == base.rows["utxo"]
    finally:
        res.release_resources()


def test_a_snapshot_of_a_restored_handle_is_db_analysers(tmp_path: Path) -> None:
    """``takeSnapshot`` from the sqlite handle writes db-analyser's ``state`` and ``tables`` byte for byte."""
    ledger = tmp_path / "ledger"
    ledger.mkdir()
    shutil.copytree(CHAIN / "snapshot" / SNAPS[3], ledger / SNAPS[3])
    fs = io_has_fs(MountPoint(str(ledger)))
    res = SqliteArgs().mk_resources(lambda _e: None, ledger)
    try:
        codec = cardano_snapshot_codec()
        got = res.open_state_ref_from_snapshot(None, codec, fs, DiskSnapshot(1812, "db-analyser"))
        ref, pt = got  # type: ignore[misc]
        assert pt.slot == 1812
        mgr = res.snapshot_manager(codec, lambda _e: None, fs)
        taken = mgr.take_snapshot("copy", ref)
        assert taken is not None and taken[0] == DiskSnapshot(1812, "copy")
        for f in ("state", "tables"):
            assert (ledger / "1812_copy" / f).read_bytes() == (
                ledger / SNAPS[3] / f
            ).read_bytes(), f
        ref.tables.close()
    finally:
        res.release_resources()
