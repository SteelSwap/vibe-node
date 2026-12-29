"""A Haskell snapshot restored into the sqlite ledger store, and written back (m7.6.4e).

Evidence, all written by Haskell: the ten LedgerDB snapshots db-analyser
11.2.4 wrote for the committed devnet chains (the m7.6.4c set). Each is
restored by :func:`~vibe.cardano.storage.ledger_db.v2.sqlite_snapshot.restore_snapshot_into_store`
into a :class:`~vibe.cardano.ledger.state_store.store.StateStore`; the
``utxo`` table the sqlite backend then reads equals the in-memory restore's
table (``loadSnapshot``, V2/InMemory.hs:227-275), and the store version is
written back by :func:`~vibe.cardano.storage.ledger_db.v2.sqlite_snapshot.sqlite_take_snapshot`
as db-analyser's three files, byte for byte.

Every damaged snapshot here answers what the in-memory
``load_snapshot`` answers, the same ``SnapshotFailure`` (or the same
``FsError``), and leaves the store as it was: the container's failures, the
ledger damage L1-L12, a checksum mismatch found after the last row, and
``Origin``, and damage inside the Conway gov state, which both restores decode
as Haskell does (M7.4.3b). A restore of a large synthetic table holds a fraction
of the in-memory restore's Python memory.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import shutil
import tracemalloc
import zlib
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.ledger.snapshot import (
    cardano_snapshot_codec,
    cardano_store_snapshot_codec,
)
from vibe.cardano.ledger.state_store import store as store_mod
from vibe.cardano.ledger.state_store.rows import ACCOUNTS
from vibe.cardano.ledger.state_store.store import STAGING_SUFFIX, StateStore
from vibe.cardano.storage.fs.api import FsError, MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.ledger_db import snapshots as sn
from vibe.cardano.storage.ledger_db.api import (
    DiskSnapshot,
    InitFailureGenesis,
    InitFailureRead,
    ReadSnapshotDataCorruption,
    ReadSnapshotFailed,
)
from vibe.cardano.storage.ledger_db.v2.backend import GenLabel
from vibe.cardano.storage.ledger_db.v2.in_memory import InMemoryResources
from vibe.cardano.storage.ledger_db.v2.sqlite_backend import (
    SqliteTableBackend,
    StoreMismatchError,
    from_tx_out_bytes,
    to_tx_in_bytes,
    to_tx_out_bytes,
)
from vibe.cardano.storage.ledger_db.v2.sqlite_snapshot import (
    RestoredSnapshot,
    restore_snapshot_into_store,
    sqlite_take_snapshot,
)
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
STORE_CODEC = cardano_store_snapshot_codec()
SOURCE = SNAPSHOTS["devnet-conway/1349"]
"""The snapshot the damage cases start from (the m7.6.4c damage source)."""
OTHER = SNAPSHOTS["devnet-conway-n2c/1358"]
"""What the store holds before a damaged restore, so an unchanged store is visible."""


def _ds(path: Path) -> DiskSnapshot:
    ds = sn.snapshot_from_path(path.name)
    assert ds is not None, path
    return ds


def _ledger_dir(tmp_path: Path, *snapshots: Path) -> Path:
    ledger = tmp_path / "ledger"
    ledger.mkdir()
    for s in snapshots:
        shutil.copytree(s, ledger / s.name)
    return ledger


def _restore(ledger: Path, ds: DiskSnapshot, store: StateStore, **kw: Any) -> Any:
    return restore_snapshot_into_store(
        io_has_fs(MountPoint(str(ledger))), kw.pop("codec", STORE_CODEC), ds, store, **kw
    )


def _in_memory(ledger: Path, ds: DiskSnapshot, codec: Any = CODEC) -> Any:
    return sn.load_snapshot(io_has_fs(MountPoint(str(ledger))), codec, ds)


def _rows(base: Any) -> list[tuple[bytes, bytes]]:
    return [row for batch in base.iter_all("utxo") for row in batch]


def _store_view(store: StateStore) -> tuple[Any, ...]:
    """Everything a restore writes: the label, the UTxO rows (through a new backend) and the accounts."""
    be = SqliteTableBackend(store)
    try:
        base = be.committed()
        rows = None if base is None else (dict(base.rows), _rows(base))
    finally:
        be.close()
    return store.label, rows, sorted(store.anchor_map(ACCOUNTS).items())


# ---------------------------------------------------------------------------
# Every Haskell snapshot restores into the store and is written back byte for byte
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(SNAPSHOTS))
def test_the_store_restore_equals_the_in_memory_restore(name: str, tmp_path: Path) -> None:
    """The restored store holds the in-memory restore's table (``toTxInBytes`` keys,
    ``toTxOutBytes`` values, ``Ord TxIn`` order; LSM.hs:139-173), the label of the
    snapshot's point, and a state equal to the in-memory one (its encoding is the
    ``state`` file's ``ExtLedgerState``, its maps read from the store).
    """
    path = SNAPSHOTS[name]
    ledger = _ledger_dir(tmp_path, path)
    mem = _in_memory(ledger, _ds(path))
    assert isinstance(mem, sn.LoadedSnapshot), mem
    with StateStore.open(ledger) as store:
        got = _restore(ledger, _ds(path), store, gen_no=7)
        assert isinstance(got, RestoredSnapshot), got
        try:
            assert got.point == mem.point
            assert got.base.gen_label == GenLabel(int(mem.point.slot), bytes(mem.point.hash), 7)
            assert store.label == got.base.gen_label.encode()
            want = sorted(
                (to_tx_in_bytes(k), to_tx_out_bytes(mem.state, v)) for k, v in mem.tables.items()
            )
            assert _rows(got.base) == want
            assert got.base.rows == {"utxo": len(mem.tables)}
            # the read-era decode gives back the in-memory restore's values
            for k, v in mem.tables.items():
                raw = got.base.get_many("utxo", [to_tx_in_bytes(k)])[to_tx_in_bytes(k)]
                assert from_tx_out_bytes(got.state, raw) == v
            assert CODEC.encode_ext_ledger_state(got.state) == CODEC.encode_ext_ledger_state(
                mem.state
            )
            assert not Path(f"{store.path}{STAGING_SUFFIX}").exists()
        finally:
            got.backend.close()


@pytest.mark.parametrize("name", sorted(SNAPSHOTS))
def test_the_store_version_is_written_back_byte_for_byte(name: str, tmp_path: Path) -> None:
    """``implTakeSnapshot`` of the restored state over the store's ``utxo`` table, with
    suffix ``db-analyser``, writes db-analyser's three files exactly (V2/InMemory.hs:154-227;
    the golden is ``takeSnapshotNOW … (Just "db-analyser")``, Analysis.hs:496).
    """
    path = SNAPSHOTS[name]
    ledger = _ledger_dir(tmp_path, path)
    out = tmp_path / "out"
    out.mkdir()
    with StateStore.open(ledger) as store:
        got = _restore(ledger, _ds(path), store)
        assert isinstance(got, RestoredSnapshot), got
        events: list[Any] = []
        try:
            took = sqlite_take_snapshot(
                io_has_fs(MountPoint(str(out))),
                STORE_CODEC,
                events.append,
                "db-analyser",
                got.state,
                got.base,
            )
        finally:
            got.backend.close()
    assert took == (_ds(path), got.point)
    for f in ("state", "tables", "meta"):
        assert (out / path.name / f).read_bytes() == (path / f).read_bytes(), f
    assert [type(e.edge).__name__ for e in events] == ["RisingEdge", "FallingEdgeWith"]


def test_a_restore_replaces_what_the_store_held(tmp_path: Path) -> None:
    """A store holding 1358 restored from 1349 holds 1349 only: no row, account or label
    of 1358 is left (the staging file is swapped in whole). A backend opened before the
    restore sees the file replaced and fails closed; one opened after reads 1349.
    """
    ledger = _ledger_dir(tmp_path, OTHER, SOURCE)
    with StateStore.open(ledger) as store:
        first = _restore(ledger, _ds(OTHER), store)
        assert isinstance(first, RestoredSnapshot)
        second = _restore(ledger, _ds(SOURCE), store)
        assert isinstance(second, RestoredSnapshot)
        try:
            with pytest.raises(StoreMismatchError):
                _rows(first.base)
            only = tmp_path / "only"
            only.mkdir()
            with StateStore.open(_ledger_dir(only, SOURCE)) as fresh:
                alone = _restore(only / "ledger", _ds(SOURCE), fresh)
                assert isinstance(alone, RestoredSnapshot)
                try:
                    assert _store_view(store) == _store_view(fresh)
                finally:
                    alone.backend.close()
        finally:
            first.backend.close()
            second.backend.close()


# ---------------------------------------------------------------------------
# Damaged snapshots: the in-memory restore's answer, and the store untouched
# ---------------------------------------------------------------------------


def _write(tmp_path: Path, state: bytes, tables: bytes, **kw: Any) -> Path:
    ledger = tmp_path / "ledger"
    write_case(ledger / SOURCE.name, state, tables, **kw)
    shutil.copytree(OTHER, ledger / OTHER.name)
    return ledger


def _check_same_answer_and_store_unchanged(
    ledger: Path, *, mem_codec: Any = CODEC, store_codec: Any = STORE_CODEC
) -> Any:
    """Restore ``SOURCE``'s name over a store holding ``OTHER``: the answer is ``load_snapshot``'s;
    on a failure the store is as it was and no staging file is left.
    """
    ds = _ds(SOURCE)
    want = _in_memory(ledger, ds, mem_codec)
    with StateStore.open(ledger) as store:
        held = _restore(ledger, _ds(OTHER), store)
        assert isinstance(held, RestoredSnapshot)
        held.backend.close()
        before = _store_view(store)
        got = _restore(ledger, ds, store, codec=store_codec)
        if isinstance(want, sn.LoadedSnapshot):
            assert isinstance(got, RestoredSnapshot), got
            try:
                assert got.point == want.point
                assert _rows(got.base) == sorted(
                    (to_tx_in_bytes(k), bytes(v.mempack())) for k, v in want.tables.items()
                )
            finally:
                got.backend.close()
        else:
            assert got == want
            assert _store_view(store) == before
        assert not Path(f"{store.path}{STAGING_SUFFIX}").exists()
    return got


@pytest.mark.parametrize("case", sorted(LEDGER_CASES))
def test_ledger_level_damage_restores_as_haskell_loads(case: str, tmp_path: Path) -> None:
    """L1-L8 are ``ReadSnapshotFailed (ReadFailed _)`` with the in-memory restore's text;
    L9 and L10 restore the source's UTxO (m7.6.4c's table of Haskell decoders, confirmed
    by the ledger oracle). L1-L3 fail in the ``tables`` file, after rows were staged.
    """
    damage, loads = LEDGER_CASES[case]
    state, tables = damage((SOURCE / "state").read_bytes(), (SOURCE / "tables").read_bytes())
    got = _check_same_answer_and_store_unchanged(_write(tmp_path, state, tables))
    assert isinstance(got, RestoredSnapshot) == loads, got


def test_a_cbor_tx_out_restores(tmp_path: Path) -> None:
    """L11: a CBOR ``TxOut`` in the tables loads in Haskell (``decShareCBOR``); the store
    holds its MemPack bytes, as the in-memory restore's ``CompactTxOut``.
    """
    state, tables = l11_cbor_tx_out(
        (SOURCE / "state").read_bytes(), (SOURCE / "tables").read_bytes()
    )
    got = _check_same_answer_and_store_unchanged(_write(tmp_path, state, tables))
    assert isinstance(got, RestoredSnapshot)


@pytest.mark.parametrize("name", sorted(L12))
def test_a_corrupted_table_value_is_read_failed(name: str, tmp_path: Path) -> None:
    """L12: a table value that is neither MemPack bytes nor a ``TxOut`` is ``ReadFailed``."""
    state, tables = l12_corrupted_tx_out(name)(
        (SOURCE / "state").read_bytes(), (SOURCE / "tables").read_bytes()
    )
    got = _check_same_answer_and_store_unchanged(_write(tmp_path, state, tables))
    assert isinstance(got, InitFailureRead) and isinstance(got.error, ReadSnapshotFailed), got


STATE = (SOURCE / "state").read_bytes()
TABLES = (SOURCE / "tables").read_bytes()


def _first_key_flipped(tables: bytes) -> bytes:
    """A byte of the first ``TxId`` changed: still nine distinct well-formed keys."""
    assert tables[:4] == b"\x81\xa9\x58\x22"  # [ {9 entries: bytes(34) ...
    return tables[:4] + bytes([tables[4] ^ 0x01]) + tables[5:]


CONTAINER_CASES: dict[str, Any] = {
    "tables-key-flipped-crc-mismatch": lambda: (
        STATE,
        _first_key_flipped(TABLES),
        {"checksum": sn.crc_of_concat(zlib.crc32(STATE), zlib.crc32(TABLES))},
    ),
    "meta-checksum-off-by-one": lambda: (
        STATE,
        TABLES,
        {"checksum": sn.crc_of_concat(zlib.crc32(STATE), zlib.crc32(TABLES)) ^ 1},
    ),
    "tables-truncated": lambda: (STATE, TABLES[:-1], {}),
    "tables-trailing-byte": lambda: (STATE, TABLES + b"\x00", {}),
    "tables-empty": lambda: (STATE, b"", {}),
    "state-truncated": lambda: (STATE[:-1], TABLES, {}),
    "state-trailing-byte": lambda: (STATE + b"\x00", TABLES, {}),
}


@pytest.mark.parametrize("case", sorted(CONTAINER_CASES))
def test_container_damage_restores_as_haskell_loads(case: str, tmp_path: Path) -> None:
    """``ReadSnapshotDataCorruption`` for a checksum mismatch (found after every row was
    staged), ``ReadSnapshotFailed`` with ``readIncremental``'s text for a decoder failure
    or trailing bytes in the chunk (Util/CBOR.hs:198-232; V2/InMemory.hs:231-275).
    """
    state, tables, kw = CONTAINER_CASES[case]()
    got = _check_same_answer_and_store_unchanged(_write(tmp_path, state, tables, **kw))
    assert isinstance(got, InitFailureRead), got
    if "crc" in case or "checksum" in case:
        assert got.error == ReadSnapshotDataCorruption()


def test_origin_is_init_failure_genesis(tmp_path: Path) -> None:
    """A state at ``Origin`` is ``InitFailureGenesis``, before the ``tables`` file is read
    (V2/InMemory.hs:248-252); the maps the state decode staged are discarded.
    """
    origin = {"get_tip": lambda _st: None}
    got = _check_same_answer_and_store_unchanged(
        _write(tmp_path, STATE, b"not read"),
        mem_codec=dataclasses.replace(CODEC, **origin),
        store_codec=dataclasses.replace(
            STORE_CODEC, snapshot=dataclasses.replace(CODEC, **origin)
        ),
    )
    assert got == InitFailureGenesis()


GOV_SET_TAGS = {
    5466: "psDRepState, a DRepState's drepDelegs",
    5544: "psDRepState, a DRepState's drepDelegs",
    5622: "psDRepState, a DRepState's drepDelegs",
    9424: "the RatifyState's rsExpired",
}
"""Offsets in ``SOURCE``'s ``state`` of every set tag (258) inside the Conway gov state
(bytes 1648-9429 of the file): the three ``drepDelegs`` sets of the completed pulser's
``psDRepState`` and the ``rsExpired`` set of its ``RatifyState``.
"""


def _tag_259_state(i: int) -> bytes:
    """``STATE`` with the set at ``i`` tagged 259 instead of 258: well-formed CBOR."""
    if i == 9424:
        # rsExpired (empty), then rsDelayed False: the last two RatifyState fields
        assert STATE[i : i + 5] == bytes.fromhex("d9010280f4")
    else:
        # [expiry 1000, SNothing, deposit 1000000, tag 258 [KeyHash credential]]
        assert STATE[i - 10 : i + 8] == bytes.fromhex("841903e8801a000f4240d90102818200581c")
    return STATE[: i + 2] + b"\x03" + STATE[i + 3 :]


@pytest.mark.parametrize("offset", sorted(GOV_SET_TAGS))
def test_a_bad_set_tag_in_the_gov_state_fails_both_restores(offset: int, tmp_path: Path) -> None:
    """Haskell decodes the Conway gov state structurally in place (``decShareCBOR`` of
    ``UTxOState``, Shelley LedgerState/Types.hs:268-284; ``decodeRecordNamedT
    "ConwayGovState"``, Conway Governance.hs:341-358; ``RecD RatifyState``,
    Governance/Internal.hs:686-687), and every set there is read with ``allowTag 258``
    (cardano-ledger-binary ``Decoding/Decoder.hs:1338-1345``,
    ``decodeSetLikeEnforceNoDuplicates`` :1057-1074). So tag 259 on any of them is a
    decoder failure at the file offset just past the tag: ``ReadSnapshotFailed`` with
    Haskell's text (read from that source, and observed from 11.2.4 on every set tag
    of two snapshots: :func:`test_every_set_tag_mutant_gets_haskells_answer`). The
    in-memory ``load_snapshot`` (the gov state typed at load, M7.4.3b) and the store
    restore (``dec_gov_state_into_store``, its fields decoded with the typed decoders)
    both answer it, the store untouched.
    """
    ledger = _write(tmp_path, _tag_259_state(offset), TABLES)
    want = _in_memory(ledger, _ds(SOURCE))
    got = _check_same_answer_and_store_unchanged(ledger)
    text = f'DeserialiseFailure {offset + 3} "Expecteg tag 258 but got tag 259"'
    for answer in (want, got):
        assert isinstance(answer, InitFailureRead), answer
        assert isinstance(answer.error, ReadSnapshotFailed), answer
        assert text in answer.error.reason, answer.error.reason


SET_TAG = VECTORS / "ledger/set-tag-mutants"
SET_TAG_META = json.loads((SET_TAG / "meta.json").read_text())
SET_TAG_ROWS = [json.loads(ln) for ln in (SET_TAG / "haskell.jsonl").read_text().splitlines()]
SET_TAG_SOURCES = {
    "devnet-conway-1349": SOURCE,
    "devnet-conway-tx-chain-1462": VECTORS
    / "block/devnet-conway-tx-chain/snapshot/1462_db-analyser",
}
E7_AMD64 = "sha256:b6c7702c35b4dc253ff974958ed79f6a4be684693264bb46e2522add2fc8c173"


def test_set_tag_vectors_are_what_the_meta_says() -> None:
    """The frozen Haskell answers (M7.4.3b): the pinned e7 ledger oracle's ``load_snapshot``
    (the LedgerDB V2 in-memory loader, ``openStateRefFromSnapshot``) on both committed
    snapshots unchanged and with every tag-258 head retagged 259, the sources' bytes and
    the counts.
    """
    body = (SET_TAG / "haskell.jsonl").read_bytes()
    assert hashlib.sha256(body).hexdigest() == SET_TAG_META["rows_sha256"]
    assert SET_TAG_META["oracle"]["image_id"] == E7_AMD64
    for name, src in SET_TAG_META["sources"].items():
        state = (SET_TAG_SOURCES[name] / "state").read_bytes()
        assert hashlib.sha256(state).hexdigest() == src["state_sha256"], name
        tags = [i for i in range(len(state)) if state[i : i + 3] == bytes.fromhex("d90102")]
        assert (
            sorted(
                r["offset"]
                for r in SET_TAG_ROWS
                if r["source"] == name and r["offset"] is not None
            )
            == tags
        )
    assert len(SET_TAG_ROWS) == SET_TAG_META["cases"] == 54
    assert SET_TAG_META["refused"] == 52 and SET_TAG_META["loaded"] == 2


@pytest.mark.parametrize(
    "row", SET_TAG_ROWS, ids=[f"{r['source']}-{r['offset'] or 'control'}" for r in SET_TAG_ROWS]
)
def test_every_set_tag_mutant_gets_haskells_answer(row: dict, tmp_path: Path) -> None:
    """Every committed snapshot with one set tag retagged 259 gets the answer Haskell 11.2.4
    gave (``haskell.jsonl``): refused with ``ReadSnapshotFailed`` and the same
    ``DeserialiseFailure`` offset and text, or loaded. The 1349 cases go through both
    restores (the in-memory load and the store restore, the store untouched on a
    failure); the 1462 ones through the in-memory load. The ``meta`` is the source's, so
    the checksum is Haskell's input too (the decoder fails before the CRC is compared).

    Haskell renders the error as ``ReadFailed (DecoderErrorDeserialiseFailure ""
    (DeserialiseFailure N "..."))``; the ``DeserialiseFailure`` is compared.
    """
    src = SET_TAG_SOURCES[row["source"]]
    state = (src / "state").read_bytes()
    if (i := row["offset"]) is not None:
        state = state[: i + 2] + b"\x03" + state[i + 3 :]
    checksum = json.loads((src / "meta").read_text())["checksum"]
    tables = (src / "tables").read_bytes()
    if src == SOURCE:
        answer = _check_same_answer_and_store_unchanged(
            _write(tmp_path, state, tables, checksum=checksum)
        )
    else:
        ledger = tmp_path / "ledger"
        write_case(ledger / src.name, state, tables, checksum=checksum)
        answer = _in_memory(ledger, _ds(src))
    if row["loads"]:
        assert isinstance(answer, (sn.LoadedSnapshot, RestoredSnapshot)), answer
        if isinstance(answer, RestoredSnapshot):
            answer.backend.close()
        return
    n, text = row["deserialise_failure"]
    assert isinstance(answer, InitFailureRead), answer
    assert isinstance(answer.error, ReadSnapshotFailed), answer
    assert f'DeserialiseFailure {n} "{text}"' in answer.error.reason, answer.error.reason


def test_metadata_failures_are_the_in_memory_ones(tmp_path: Path) -> None:
    """A missing ``meta``, another backend's ``meta`` and a file in place of the directory
    fail before anything is read, as ``load_snapshot`` fails.
    """
    ledger = _write(tmp_path, STATE, TABLES)
    snap = ledger / SOURCE.name
    meta = (snap / "meta").read_bytes()
    (snap / "meta").write_bytes(meta.replace(b"utxohd-mem", b"utxohd-lsm"))
    _check_same_answer_and_store_unchanged(ledger)
    (snap / "meta").unlink()
    _check_same_answer_and_store_unchanged(ledger)
    shutil.rmtree(snap)
    snap.write_bytes(b"legacy")
    _check_same_answer_and_store_unchanged(ledger)


def test_a_missing_tables_file_raises_as_the_in_memory_restore(tmp_path: Path) -> None:
    """``withFile``'s ``FsError`` after the state was staged; the store is unchanged."""
    ledger = _write(tmp_path, STATE, TABLES)
    (ledger / SOURCE.name / "tables").unlink()
    with pytest.raises(FsError):
        _in_memory(ledger, _ds(SOURCE))
    with StateStore.open(ledger) as store:
        held = _restore(ledger, _ds(OTHER), store)
        held.backend.close()
        before = _store_view(store)
        with pytest.raises(FsError):
            _restore(ledger, _ds(SOURCE), store)
        assert _store_view(store) == before
        assert not Path(f"{store.path}{STAGING_SUFFIX}").exists()


# ---------------------------------------------------------------------------
# A large table: streamed in chunks, not held twice
# ---------------------------------------------------------------------------

N_LARGE = 60_000


def _large_tables(n: int) -> bytes:
    """``valuesMKEncoder`` of ``n`` entries as 11.2.4 writes them (keys ascending, an
    indefinite map past 23 entries), the values cycled from the 1349 table's.
    """
    mem = _in_memory(SOURCE.parent, _ds(SOURCE))
    values = [bytes(v.mempack()) for v in mem.tables.values()]
    out = bytearray(b"\x81\xbf")
    for i in range(n):
        key = i.to_bytes(32, "big") + (i % 3).to_bytes(2, "big")
        val = values[i % len(values)]
        out += b"\x58\x22" + key
        out += (bytes([0x40 + len(val)]) if len(val) < 24 else b"\x58" + bytes([len(val)])) + val
    out += b"\xff"
    return bytes(out)


def _peak(f: Any) -> tuple[Any, int]:
    tracemalloc.start()
    try:
        result = f()
        return result, tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_a_large_table_streams_and_is_written_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """60,000 entries: the rows equal the in-memory restore's and the written ``tables``
    file is the input's bytes. Memory: both restores hold the file's bytes once, because
    cbor2's ``CBORTokenReader`` copies a mapped input onto the heap (a finding of its own,
    outside this module); beyond that, the store restore's peak Python allocation is a
    fifth of the in-memory restore's (``loadSnapshot``'s ``dict`` and the handle's copy,
    about 560 bytes an entry here, against one batch of rows; measured 4.2 MB against
    33.5 MB). Commits every 5,000 staged rows (``LOAD_CHUNK_ROWS`` lowered), so a checksum
    mismatch found at the end discards a staging file that already holds committed chunks.
    """
    monkeypatch.setattr(store_mod, "LOAD_CHUNK_ROWS", 5_000)
    tables = _large_tables(N_LARGE)
    ledger = _write(tmp_path, STATE, tables)
    ds = _ds(SOURCE)
    res = InMemoryResources(lambda _ev: None, None)
    fs = io_has_fs(MountPoint(str(ledger)))
    loaded, mem_peak = _peak(lambda: res.open_state_ref_from_snapshot(None, CODEC, fs, ds))
    ref, _pt = loaded
    mem_rows = sorted(
        (to_tx_in_bytes(k), bytes(v.mempack())) for k, v in ref.tables.read_all(None)
    )
    ref.tables.close()
    del ref, loaded
    with StateStore.open(ledger) as store:
        got, store_peak = _peak(lambda: _restore(ledger, ds, store))
        assert isinstance(got, RestoredSnapshot), got
        try:
            held = len(tables)  # the token reader's copy of the input, on both sides
            assert (store_peak - held) * 5 < mem_peak - held, (store_peak, mem_peak, held)
            assert got.base.rows == {"utxo": N_LARGE}
            assert _rows(got.base) == mem_rows
            out = tmp_path / "out"
            out.mkdir()
            sqlite_take_snapshot(
                io_has_fs(MountPoint(str(out))),
                STORE_CODEC,
                lambda _e: None,
                None,
                got.state,
                got.base,
            )
            assert (out / str(ds.ds_number) / "tables").read_bytes() == tables
        finally:
            got.backend.close()
        before = _store_view(store)
        bad = tmp_path / "bad"
        bad_ledger = bad / "ledger"
        write_case(
            bad_ledger / SOURCE.name,
            STATE,
            tables,
            checksum=sn.crc_of_concat(zlib.crc32(STATE), zlib.crc32(tables)) ^ 1,
        )
        failed = restore_snapshot_into_store(
            io_has_fs(MountPoint(str(bad_ledger))), STORE_CODEC, ds, store
        )
        assert failed == InitFailureRead(ReadSnapshotDataCorruption())
        assert _store_view(store) == before
        assert not Path(f"{store.path}{STAGING_SUFFIX}").exists()
