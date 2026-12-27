"""The Cardano ``SnapshotCodec`` through ``loadSnapshot`` and ``takeSnapshot`` (m7.6.4c).

Evidence, all written by Haskell: the ten LedgerDB snapshots db-analyser
11.2.4 wrote for the committed devnet chains (``storeLedgerStateAt`` calls
``takeSnapshotNOW internal TakeAtVolatileTip (Just "db-analyser")``,
ouroboros-consensus-cardano/src/unstable-cardano-tools/Cardano/Tools/DBAnalyser/Analysis.hs:431-500,
the call at :496). Each loads through
:func:`~vibe.cardano.storage.ledger_db.snapshots.load_snapshot` with
:func:`~vibe.cardano.consensus.ledger.snapshot.cardano_snapshot_codec` and is
written back by :func:`~vibe.cardano.storage.ledger_db.snapshots.take_snapshot`
byte for byte, ``meta`` checksum included. Ledger-level damage
(:mod:`vibe.cardano.testing.ledger_snapshot_cases`, checksums recomputed so
only the decoders decide) fails where Haskell's ``loadSnapshot`` fails
(V2/InMemory.hs:227-275); the expectations are transcribed from the Haskell
decoders and confirmed against the pinned ledger oracle in
``tests/conformance/storage/test_ledger_snapshot_container.py``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.consensus.ledger.snapshot import (
    cardano_snapshot_codec,
    decode_disk_ext_ledger_state,
)
from vibe.cardano.consensus.shelley.snapshot_codec import (
    decode_snapshot_tables,
    encode_tables_with_hint,
    read_tables_with_hint,
)
from vibe.cardano.core_types import TxIn
from vibe.cardano.ledger.core.tx_out import CompactTxOut
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.ledger_db import snapshots as sn
from vibe.cardano.storage.ledger_db.api import DiskSnapshot, InitFailureRead, ReadSnapshotFailed
from vibe.cardano.testing.ledger_snapshot_cases import (
    L12,
    LEDGER_CASES,
    l11_cbor_tx_out,
    l12_corrupted_tx_out,
    write_case,
)

pytestmark = pytest.mark.golden

ROOT = Path(__file__).resolve().parents[5]
VECTORS = ROOT / "tests/conformance/vectors"
SNAPSHOTS = {
    "devnet-conway/1349": VECTORS / "ledger/devnet-conway/snapshot/1349_db-analyser",
    "devnet-conway-n2c/1358": VECTORS / "ledger/devnet-conway-n2c/snapshot/1358_db-analyser",
    **{
        f"epoch-boundary/{s}": VECTORS / f"ledger/epoch-boundary/chain/snapshot/{s}_db-analyser"
        for s in (873, 1348, 1898)
    },
    **{
        f"devnet-conway-chain/{s}": VECTORS / f"block/devnet-conway-chain/snapshot/{s}_db-analyser"
        for s in (0, 671, 1293, 1812)
    },
}
CODEC = cardano_snapshot_codec()
SOURCE = SNAPSHOTS["devnet-conway/1349"]
"""The snapshot the damage cases start from (the one the container oracle test uses)."""


def _ds(path: Path) -> DiskSnapshot:
    ds = sn.snapshot_from_path(path.name)
    assert ds is not None, path
    return ds


def _tip_hash(path: Path) -> bytes | None:
    """The tip hash the fixture's ``chain.json`` records, if it records one."""
    chain = json.loads((path.parents[1] / "chain.json").read_text())
    return bytes.fromhex(chain["tip_hash"]) if "tip_hash" in chain else None


def _load(path: Path) -> Any:
    return sn.load_snapshot(io_has_fs(MountPoint(str(path.parent))), CODEC, _ds(path))


# ---------------------------------------------------------------------------
# Every Haskell snapshot loads and is written back byte for byte
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(SNAPSHOTS))
def test_every_haskell_snapshot_loads(name: str) -> None:
    """``loadSnapshot`` with the Cardano codec: the point is the directory's slot and the
    state's tip (``chain.json``'s hash where it records one), the tables the UTxO map.
    """
    path = SNAPSHOTS[name]
    got = _load(path)
    assert isinstance(got, sn.LoadedSnapshot), got
    ann = got.state.header_state.header_state_tip
    assert got.point.slot == _ds(path).ds_number == ann.ann_tip_slot_no
    want = _tip_hash(path)
    assert got.point.hash == (ann.ann_tip_info.tip_info if want is None else want)
    tables = (path / "tables").read_bytes()
    assert type(got.tables) is dict
    assert len(got.tables) == decode_snapshot_tables(got.state.ledger_state, tables).tables_size
    assert all(isinstance(k, TxIn) and isinstance(v, CompactTxOut) for k, v in got.tables.items())


@pytest.mark.parametrize("name", sorted(SNAPSHOTS))
def test_every_haskell_snapshot_is_rewritten_byte_for_byte(name: str, tmp_path: Path) -> None:
    """``implTakeSnapshot`` of the loaded state and tables with suffix ``db-analyser``
    writes db-analyser's three files exactly (V2/InMemory.hs:154-227; the golden is
    ``takeSnapshotNOW … (Just "db-analyser")``, Analysis.hs:496).
    """
    path = SNAPSHOTS[name]
    got = _load(path)
    assert isinstance(got, sn.LoadedSnapshot), got
    fs = io_has_fs(MountPoint(str(tmp_path)))
    events: list[Any] = []
    took = sn.take_snapshot(
        fs,
        CODEC,
        events.append,
        "db-analyser",
        got.state,
        sn.in_memory_take_handle_snapshot(fs, CODEC, got.tables),
    )
    assert took == (_ds(path), got.point)
    for f in ("state", "tables", "meta"):
        assert (tmp_path / path.name / f).read_bytes() == (path / f).read_bytes(), f
    assert [type(e.edge).__name__ for e in events] == ["RisingEdge", "FallingEdgeWith"]


def test_the_1349_meta_checksum() -> None:
    """``crcOfConcat crcState crcTables`` of the 1349 snapshot is what 11.2.4 wrote."""
    meta = json.loads((SOURCE / "meta").read_text())
    assert meta["checksum"] == 3018017333
    got = _load(SOURCE)
    assert isinstance(got, sn.LoadedSnapshot)


# ---------------------------------------------------------------------------
# The tables hint functions (Cardano/Ledger.hs:187-255, Tables.hs:276-292)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(SNAPSHOTS))
def test_tables_with_hint_round_trip_haskells_map(name: str) -> None:
    """``decodeTablesWithHint``/``encodeTablesWithHint`` on the map inside ``valuesMK``'s
    1-list (the file minus its ``0x81``), and ``valuesMKDecoder`` with the codec equals the
    whole-file decoder.
    """
    path = SNAPSHOTS[name]
    state = decode_disk_ext_ledger_state((path / "state").read_bytes()[2:])
    data = (path / "tables").read_bytes()
    assert data[0] == 0x81
    d = VersionedDecoder(data[1:], 2)
    m = read_tables_with_hint(state.ledger_state, d)
    assert d.at_end()
    assert type(m) is dict
    whole = decode_snapshot_tables(state.ledger_state, data)
    assert encode_tables_with_hint(state.ledger_state, whole) == data[1:]
    via_codec = sn.values_mk_decoder(CODEC, state, VersionedDecoder(data, 2))
    assert via_codec == dict(whole.read_range(None, len(m))[0]) == m
    assert sn.values_mk_encoder(CODEC, state, m) == data


# ---------------------------------------------------------------------------
# Ledger-level damage: loadSnapshot answers as Haskell's decoders do
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("case", sorted(LEDGER_CASES))
def test_ledger_level_damage_loads_as_haskell_loads(case: str, tmp_path: Path) -> None:
    """L1-L8 are ``InitFailureRead (ReadSnapshotFailed (ReadFailed _))``; L9 and L10 load with
    the source's UTxO. The table in :mod:`vibe.cardano.testing.ledger_snapshot_cases` names
    the Haskell decoder of each; the ledger oracle confirms them.
    """
    damage, loads = LEDGER_CASES[case]
    state, tables = damage((SOURCE / "state").read_bytes(), (SOURCE / "tables").read_bytes())
    path = write_case(tmp_path / SOURCE.name, state, tables)
    got = _load(path)
    if loads:
        assert isinstance(got, sn.LoadedSnapshot), got
        assert len(got.tables) == 9
        assert got.tables == _load(SOURCE).tables
    else:
        assert isinstance(got, InitFailureRead), got
        assert isinstance(got.error, ReadSnapshotFailed), got
        assert got.error.reason.startswith("ReadFailed "), got


def test_a_cbor_tx_out_in_the_tables_is_accepted_by_haskell(tmp_path: Path) -> None:
    """L11: a table value as the CBOR ``TxOut`` ``[address, coin]``. Haskell's
    ``decShareCBOR`` decodes a non-bytes token with ``decodeBabbageTxOut``
    (Babbage/TxOut.hs:531-541, called from Cardano/Ledger.hs:244-255), so it loads with
    the same UTxO. vibe's table decoder does the same since m7.1.8
    (``ledger_state_codec.dec_share_tx_out``). 11.2.4 writes MemPack.
    """
    state, tables = l11_cbor_tx_out(
        (SOURCE / "state").read_bytes(), (SOURCE / "tables").read_bytes()
    )
    got = _load(write_case(tmp_path / SOURCE.name, state, tables))
    assert isinstance(got, sn.LoadedSnapshot), got
    assert got.tables == _load(SOURCE).tables


@pytest.mark.parametrize("name", sorted(L12))
def test_a_corrupted_table_value_is_read_failed(name: str, tmp_path: Path) -> None:
    """L12: a table value that is neither MemPack bytes nor a ``TxOut``. Haskell's
    ``decShareCBOR`` hands it to ``decodeBabbageTxOut`` (Babbage/TxOut.hs:534-541),
    which refuses it, so ``readIncremental`` answers ``ReadFailed`` (Util/CBOR.hs:198-232)
    and ``loadSnapshot`` ``InitFailureRead (ReadSnapshotFailed _)`` (V2/InMemory.hs:260-266).
    vibe's CBOR ``TxOut`` decoder (``ledger_state_codec.dec_share_tx_out``) must raise a
    ``DecoderError`` for it, the only exception ``read_incremental`` maps to ``ReadFailed``.
    """
    state, tables = l12_corrupted_tx_out(name)(
        (SOURCE / "state").read_bytes(), (SOURCE / "tables").read_bytes()
    )
    got = _load(write_case(tmp_path / SOURCE.name, state, tables))
    assert isinstance(got, InitFailureRead), got
    assert isinstance(got.error, ReadSnapshotFailed), got
    assert got.error.reason.startswith("ReadFailed "), got
