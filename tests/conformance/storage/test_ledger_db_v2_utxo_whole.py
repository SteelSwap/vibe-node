"""The whole UTxO read from the sqlite backend is Haskell's ``UTxO`` (m7.6.3b, CDB-17 content).

``GetUTxOWhole`` answers with the ledger's ``UTxO`` map, which a V2 node reads
from its tables (``readAll``, in key order) and encodes with ``EncCBOR (UTxO
era)``. This test runs that path on the sqlite UTxO backend: the ``tables``
file of an 11.2.4 devnet snapshot (slot 1349, written by ``db-analyser``) is
decoded with the M7.4.19 ``valuesMK`` codec and stored in the backend; the
whole table is read back in ``Ord TxIn`` order with ``fromTxOutBytes`` of the
snapshot's Conway state and encoded as the ledger's ``UTxO`` map. Its SHA-256
and size equal the 11.2.4 oracle's ``utxo_sha256`` and ``utxo_size`` of the
same snapshot (``tests/conformance/vectors/ledger/apply_tx.meta.json``,
``digestNes``: ``sha256 (serialize' eraProtVerLow (nes ^. utxoL))``,
infra/ledger-oracle/src/LedgerOracle/Ledger.hs:527-545).

The encoder here is the test's: ``encodeMap`` (definite up to 23 entries,
cardano-ledger-binary Encoder.hs:397-443) of ``EncCBOR TxIn`` (``[txid, ix]``,
TxIn.hs:124-128) and ``EncCBOR (BabbageTxOut era)`` (Babbage/TxOut.hs:514-519)
for the ``TxOutCompact`` pattern with an ada-only value (``[addr, coin]``:
``CompactAddr`` as its bytes, Address.hs:957-959; an ada-only ``CompactValue``
as its ``Coin``, Mary/Value.hs:354-358, 437-438). That is every output of this
snapshot (tags 0 and 2); the full ``EncCBOR TxOut`` is plan module 1.8's, and
the live ``GetUTxOWhole`` answer is M7.8.12b's.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.consensus.shelley import snapshot_codec as sc
from vibe.cardano.core_types import TxIn
from vibe.cardano.ledger.core.tx_out import CompactTxOut
from vibe.cardano.ledger.state_store.store import StateStore
from vibe.cardano.storage.ledger_db.v2.backend import GenLabel
from vibe.cardano.storage.ledger_db.v2.sqlite_backend import (
    UTXO,
    SqliteTableBackend,
    from_tx_in_bytes,
    from_tx_out_bytes,
    to_tx_in_bytes,
    to_tx_out_bytes,
)

ROOT = Path(__file__).resolve().parents[3]
LEDGER_VECTORS = ROOT / "tests/conformance/vectors/ledger"
ORACLE_META = LEDGER_VECTORS / "apply_tx.meta.json"
SNAPSHOT = LEDGER_VECTORS / "devnet-conway/snapshot/1349_db-analyser"
CONWAY_PROT_VER_LOW = 9


def _files() -> tuple[bytes, bytes]:
    state, tables = SNAPSHOT / "state", SNAPSHOT / "tables"
    if not (state.is_file() and tables.is_file()):
        pytest.skip("the devnet snapshot vectors are missing")
    return state.read_bytes(), tables.read_bytes()


def _enc_ada_only_tx_out(e: Encoder, v: CompactTxOut) -> None:
    """``encCBOR`` of ``TxOutCompact addr cv`` with an ada-only ``cv``: ``[addr, coin]``."""
    if v.tag == 0:
        lo = 2 + v.packed[1]  # tag, VarLen address length (< 128), address
        if v.packed[1] >= 0x80 or v.packed[lo] != 0:  # not an ada-only CompactValue
            raise NotImplementedError("m7.1.8-value-txout: EncCBOR of a multi-asset TxOut")
    elif v.tag != 2:
        raise NotImplementedError(f"m7.1.8-value-txout: EncCBOR of a tag-{v.tag} TxOut")
    e.encode_list_len(2)
    e.encode_bytes(v.compact_addr())
    e.encode_word64(v.coin())


def _enc_utxo(entries: list[tuple[TxIn, CompactTxOut]]) -> bytes:
    """``serialize' eraProtVerLow (UTxO m)``: ``encodeMap`` of ``[txid, ix]`` to ``TxOut``."""
    e = Encoder(Version(CONWAY_PROT_VER_LOW))
    if len(entries) <= 23:
        e.encode_map_len(len(entries))
    else:
        e.encode_map_len_indef()
    for k, v in entries:
        e.encode_list_len(2)
        e.encode_bytes(bytes(k.transaction_id))
        e.encode_word16(k.index)
        _enc_ada_only_tx_out(e, v)
    if len(entries) > 23:
        e.encode_break()
    return e.result()


def _whole_utxo(tmp_path: Path) -> tuple[Any, list[tuple[TxIn, CompactTxOut]], Any]:
    state, tables = _files()
    ext = sc.decode_snapshot_state(state)
    conway = ext.ledger_state
    decoded = sc.decode_snapshot_tables(conway, tables)
    from vibe.cardano.consensus.ledger.tables import iter_tables

    values = dict(iter_tables(decoded))
    store = StateStore.open(tmp_path)
    be = SqliteTableBackend(store, batch_rows=4)  # several ``readAll`` batches
    try:
        entries = [
            (UTXO.name, to_tx_in_bytes(k), to_tx_out_bytes(conway, v)) for k, v in values.items()
        ]
        base = be.create_and_populate_from_genesis(conway, entries, GenLabel(-1, b"", 0))
        read = [
            (from_tx_in_bytes(k), from_tx_out_bytes(conway, raw))
            for batch in base.iter_all(UTXO.name)
            for k, raw in batch
        ]
    finally:
        be.close()
        store.close()
    return conway, read, values


def test_get_utxo_whole_content_is_the_haskell_utxo(tmp_path: Path) -> None:
    if not ORACLE_META.is_file():
        pytest.skip("the ledger oracle answers are missing")
    meta = json.loads(ORACLE_META.read_text())
    assert meta["chain"]["snapshot"] == SNAPSHOT.name
    want = meta["snapshot_digests"]
    _conway, read, values = _whole_utxo(tmp_path)
    keys = [k for k, _ in read]
    assert keys == sorted(keys, key=lambda t: (bytes(t.transaction_id), t.index))  # Ord TxIn
    assert dict(read) == values
    assert {v.tag for _, v in read} <= {0, 2}
    enc = _enc_utxo(read)
    assert len(read) == want["utxo_size"] == 9
    assert hashlib.sha256(enc).hexdigest() == want["utxo_sha256"]


def test_the_encoder_refuses_what_it_does_not_cover() -> None:
    """A multi-asset or datum output is m7.1.8's ``EncCBOR TxOut``, never guessed here."""
    multi = CompactTxOut(bytes([0, 29, 0x60]) + bytes(28) + bytes([1, 0, 1, 0]))
    with pytest.raises(NotImplementedError, match="m7.1.8"):
        _enc_ada_only_tx_out(Encoder(Version(9)), multi)
    with pytest.raises(NotImplementedError, match="tag-1"):
        _enc_ada_only_tx_out(Encoder(Version(9)), CompactTxOut(bytes([1]) + bytes(40)))
