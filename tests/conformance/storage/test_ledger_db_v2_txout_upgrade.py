"""A ``TxOut`` written in era E and read in era E+1 equals Haskell's ``upgradeTables`` (m7.6.3b).

Evidence, all written by Haskell:

* The golden ``LedgerState_<Era>`` files of ouroboros-consensus-cardano at the
  11.2.4 pin (``golden/cardano/disk``), whose UTxO holds the era's MemPack
  ``TxOut`` bytes. Each decodes and re-encodes byte for byte, so the values
  stored below are the Haskell era-E bytes.
* The 11.2.4 oracle's ``translate_era`` of each of those states into the next
  era (``tests/conformance/vectors/consensus/era-translation/vectors.json``,
  image ``sha256:04ad95cf``): ``hardForkEraTranslation``'s
  ``translateLedgerState``, whose ``UTxO`` is ``upgradeTxOut <$> utxo``
  (cardano-ledger ``TranslateEra era UTxO``). The UTxO inside each translated
  state is the expected answer, except for Shelley to Allegra: there the HFC
  translation replaces the ledger state's UTxO with the stowed AVVM stash
  (``translateLedgerStateShelleyToAllegraWrapper``, Cardano/CanHardFork.hs:483-545,
  the stash being empty in the golden), and the tables are upgraded by
  ``translateTxOutWith = SL.upgradeTxOut`` (:547-554). Its expected answer is
  the ``LedgerState_Allegra`` golden, which Haskell wrote for the same output
  (``Test.Consensus.Shelley.Examples`` uses one example UTxO in every era).

Two backends, two Haskell paths: the sqlite UTxO backend stores the bytes as
written and decodes them for the reading state's era (LSM's
``toTxOutBytes``/``fromTxOutBytes``, LSM.hs:141-156; it has no
``upgradeTables``), and the in-memory backend's ``duplicateWithDiffs`` runs the
HFC ``upgradeTables`` (InMemory.hs:131-152; HardFork/Combinator/Ledger.hs:1254-1286).
Both must give the Haskell era-(E+1) UTxO.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
from vibe.cardano.consensus.hardfork.combinator.state import Current, HardForkState, Past
from vibe.cardano.consensus.ledger.tables import iter_tables
from vibe.cardano.consensus.shelley import snapshot_codec as sc
from vibe.cardano.consensus.shelley.ledger import decode_shelley_ledger_state
from vibe.cardano.ledger.state_store.store import StateStore
from vibe.cardano.storage.ledger_db import ext_ledger as xl
from vibe.cardano.storage.ledger_db.v2.backend import GenLabel
from vibe.cardano.storage.ledger_db.v2.in_memory import (
    InMemoryArgs,
    new_in_memory_ledger_tables_handle,
)
from vibe.cardano.storage.ledger_db.v2.sqlite_backend import (
    UTXO,
    SqliteTableBackend,
    TxOutBytesDecodeError,
    from_tx_in_bytes,
    from_tx_out_bytes,
    to_tx_in_bytes,
    to_tx_out_bytes,
)

ROOT = Path(__file__).resolve().parents[3]
VECTORS = ROOT / "tests/conformance/vectors/consensus/era-translation/vectors.json"
DISK = ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"
SNAPSHOT = ROOT / "tests/conformance/vectors/ledger/devnet-conway/snapshot/1349_db-analyser"
ORIGIN_LABEL = GenLabel(-1, b"", 0)


def _rows() -> list[dict[str, Any]]:
    if not VECTORS.exists():
        pytest.skip("translate_era oracle vectors not frozen")
    return [r for r in json.loads(VECTORS.read_text())["rows"] if r["op"] == "translate_era"]


def _golden(name: str) -> bytes:
    path = DISK / name
    if not path.is_file():
        pytest.skip(f"{name} not checked out (git submodule update)")
    return path.read_bytes()


def _utxo(st: Any) -> dict[Any, Any]:
    """The ``UTxO`` map of a Shelley-based era state (HFC or per-era)."""
    if isinstance(st, HardForkState):
        st = st.current.current_state
    return dict(st.shelley_ledger_state.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo)


def _next_era(st_e: Any, translated: Any) -> Any:
    """``st_e``'s telescope extended by one era (the era E state as the new past
    era) around ``translated``: the state ``translateLedgerState`` gives at E+1.
    """
    start = st_e.current.current_start
    return HardForkState((*st_e.past, Past(start, start)), Current(start, translated))


def _row_states(row: dict[str, Any]) -> tuple[bytes, Any, Any, dict[Any, Any]]:
    """The golden bytes, the era-E state, the era-(E+1) state and the expected UTxO."""
    data = _golden(row["golden"])
    st_e = sd.decode_disk_ledger_state(data)
    to_era = CardanoEra[row["to_era"].upper()]
    translated = decode_shelley_ledger_state(to_era, bytes.fromhex(row["ledger_state_cbor"]))
    st_e1 = _next_era(st_e, translated)
    if row["from_era"] == "shelley":
        # The translated ledger state holds the stowed AVVM stash (empty), not the UTxO.
        assert _utxo(translated) == {}
        want = _utxo(sd.decode_disk_ledger_state(_golden("LedgerState_Allegra")))
    else:
        want = _utxo(translated)
    return data, st_e, st_e1, want


def _ids(row: dict[str, Any]) -> str:
    return f"{row['from_era']}-to-{row['to_era']}"


def _params() -> list[Any]:
    try:
        return [pytest.param(r, id=_ids(r)) for r in _rows()]
    except pytest.skip.Exception:
        return []


@pytest.mark.parametrize("row", _params())
def test_the_golden_values_are_haskells_era_e_bytes(row: dict[str, Any]) -> None:
    """The era-E state re-encodes to the golden, so its ``TxOut`` MemPack bytes are Haskell's."""
    data, st_e, st_e1, want = _row_states(row)
    assert sd.encode_disk_ledger_state(st_e) == data
    assert st_e1.era == st_e.era + 1
    utxo = _utxo(st_e)
    assert utxo and want and set(utxo) == set(want)
    for v in utxo.values():
        assert v.mempack() in data


@pytest.mark.parametrize("row", _params())
def test_sqlite_written_in_era_e_and_read_in_era_e1_is_haskells(
    row: dict[str, Any], tmp_path: Path
) -> None:
    """Stored with ``toTxOutBytes`` of the era-E state, read back with ``fromTxOutBytes``
    of the era-(E+1) state: the UTxO equals the one in Haskell's translated state.
    """
    data, st_e, st_e1, want = _row_states(row)
    utxo = _utxo(st_e)
    store = StateStore.open(tmp_path)
    be = SqliteTableBackend(store)
    try:
        entries = [
            (UTXO.name, to_tx_in_bytes(k), to_tx_out_bytes(st_e, v)) for k, v in utxo.items()
        ]
        assert all(raw in data for _t, _k, raw in entries)  # stored as Haskell's era-E bytes
        base = be.create_and_populate_from_genesis(st_e, entries, ORIGIN_LABEL)
        read = {
            from_tx_in_bytes(k): from_tx_out_bytes(st_e1, raw)
            for batch in base.iter_all(UTXO.name)
            for k, raw in batch
        }
    finally:
        be.close()
        store.close()
    assert read == want
    assert {k: v.mempack() for k, v in read.items()} == {k: v.mempack() for k, v in want.items()}


@pytest.mark.parametrize("row", _params())
def test_in_memory_duplicate_with_diffs_across_the_era_is_haskells(row: dict[str, Any]) -> None:
    """``duplicateWithDiffs`` from the era-E state to the era-(E+1) one (no diffs) runs the
    HFC ``upgradeTables`` (the eras mismatch); the child's tables are Haskell's era-(E+1) UTxO,
    the parent's unchanged. In one era ``upgradeTables`` is ``orig``.
    """
    _data, st_e, st_e1, want = _row_states(row)
    utxo = _utxo(st_e)
    assert xl.upgrade_tables(st_e, st_e) is None
    assert xl.upgrade_tables(st_e, st_e1) is not None
    res = InMemoryArgs(upgrade=xl.upgrade_tables).mk_resources(lambda _e: None, None)
    h = new_in_memory_ledger_tables_handle(res, utxo)
    child = h.duplicate_with_diffs(st_e, st_e1, {})
    assert dict(child.read_all(st_e1)) == want
    assert child.tables_size == len(want)
    assert dict(h.read_all(st_e)) == utxo


# ---------------------------------------------------------------------------
# fromTxOutBytes: the eras that refuse a value
# ---------------------------------------------------------------------------


def _snapshot_values() -> tuple[Any, dict[Any, Any]]:
    state, tables = SNAPSHOT / "state", SNAPSHOT / "tables"
    if not (state.is_file() and tables.is_file()):
        pytest.skip("the devnet snapshot vectors are missing")
    ext = sc.decode_snapshot_state(state.read_bytes())
    utxo = sc.decode_snapshot_tables(ext.ledger_state, tables.read_bytes())
    return ext.ledger_state, dict(iter_tables(utxo))


def test_a_babbage_form_read_in_mary_is_an_error_and_in_conway_is_the_value() -> None:
    """A ``TxOut_AddrHash28_AdaOnly`` (tag 2) that an 11.2.4 node wrote in its Conway
    ``tables`` file: Conway's ``unpackM`` reads it, Mary's (``ShelleyTxOut``, tag 0 only,
    Shelley/TxOut.hs:65-78) refuses it, and ``fromTxOutBytes`` turns that into its error.
    """
    conway, values = _snapshot_values()
    tag2 = next(v for v in values.values() if v.tag == 2)
    raw = to_tx_out_bytes(conway, tag2)
    assert from_tx_out_bytes(conway, raw) == tag2
    mary = HardForkState(conway.past[: int(CardanoEra.MARY)], conway.current)
    with pytest.raises(TxOutBytesDecodeError, match="deserializing a TxOut from the LSM backend"):
        from_tx_out_bytes(mary, raw)


def test_a_value_read_with_a_byron_state_is_haskells_error() -> None:
    """``indexedUnpackM`` of a Byron telescope tip is ``error "unpacking a byron txout"``
    (Cardano/Ledger.hs:170-185).
    """
    conway, values = _snapshot_values()
    raw = next(iter(values.values())).mempack()
    byron = HardForkState((), replace(conway.current))
    with pytest.raises(TxOutBytesDecodeError) as ei:
        from_tx_out_bytes(byron, raw)
    assert isinstance(ei.value.__cause__, xl.ByronTxOutUnpackError)
    assert "unpacking a byron txout" in str(ei.value)


def test_utxo_keys_are_big_endian_tx_ins() -> None:
    """``toTxInBytes``/``fromTxInBytes`` of the ``BigEndianTxIn`` (Shelley/Ledger/Ledger.hs:329-356):
    the 34-byte key of the snapshot's ``tables`` file, and nothing else.
    """
    _conway, values = _snapshot_values()
    for k in values:
        raw = to_tx_in_bytes(k)
        assert raw == sc._pack_big_endian_tx_in(k)
        assert from_tx_in_bytes(raw) == k
    with pytest.raises(ValueError, match="34 bytes"):
        from_tx_in_bytes(b"\x00" * 33)
