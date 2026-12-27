"""Plutus integers written as chunked bignums: script integrity and TxInfo (m7.1.10, m7.5.9a).

plutus-core's ``encodeInteger`` writes an integer above 64 bytes as tag 2 (or 3) over an
indefinite byte string (``c2 5f 58 40 … ff``). Haskell decodes witness sets with typed
decoders (``TxDats``, Alonzo/TxWits.hs:344-379; ``Redeemers``, 566-615; the
``AlonzoTxWitsRaw`` map, 620-721), whose ``Data`` is plutus-core's ``decodeData``, and that
accepts it; cborg's ``decodeTerm`` refuses it. vibe used to frame the witness-set values
with ``skip_term`` (``decodeTerm``'s rules), so ``witness_script_data`` and ``_map_spans``
raised on exactly the transactions Haskell hashes and runs.

Evidence, all Haskell's or the chain's own, frozen under ``../../golden/chunked_bignum/``
(``python -m vibe.tools.oracle.chunked_bignum_vectors --run``, pinned 11.2.4 ledger oracle):

* ``preview-01850-126.block.cbor``: preview block ``89340fd7…`` (Babbage, slot 7995211),
  as the ImmutableDB holds it. Its second transaction's redeemer holds a 256-byte
  integer. The oracle's ``disk-block``, ``block``, ``tx`` and ``witnesses`` decoders accept
  it; the block's header hash, body hash and transaction ids are what its own bytes
  commit to; and ``hashScriptIntegrity`` over the redeemer bytes vibe slices and
  preview's PlutusV2 cost model (``preview-plutusv2-cost-model.json``, from the chain's
  own update proposal) is the ``script_data_hash`` in the body.
* ``cases.jsonl``: Conway transactions with a chunked-bignum redeemer and witness datum,
  one-chunk and ``encodeInteger``-sized, under PlutusV2 and PlutusV3, on a PV 10 devnet
  state (``pre.nes.cbor``). With a zero ``script_data_hash`` Haskell names the hash it
  computed; with vibe's it accepts the transaction (phase 1 and phase 2).
* ``framing.jsonl`` (``--run --framing``): the same transaction with the witness arrays
  vibe re-reads after the transaction decoder written indefinite where Haskell's record
  decoders take that (a ``WitVKey``, a redeemer-map key, a list-form redeemer entry), and
  two that Haskell's decoder refuses below version 12 (indefinite ex units and an
  indefinite ``(Data, ExUnits)`` map value).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import cbor2
import pytest

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import DecoderError, Version, decode_full_decoder
from vibe.cardano.binary.reader import CborReader
from vibe.cardano.core_types import PlutusConstr, PlutusInteger, Tx, TxId, TxIn, TxWits
from vibe.cardano.ledger.core.plutus.cost_models import (
    get_language_view,
    mk_cost_model,
    mk_cost_models,
)
from vibe.cardano.ledger.core.plutus.language import Language
from vibe.cardano.ledger.eras.alonzo import script_integrity as si
from vibe.cardano.ledger.eras.alonzo.plutus import tx_info as alonzo
from vibe.cardano.ledger.eras.babbage import tx_info as babbage
from vibe.cardano.ledger.eras.conway.tx_info_v1v2 import CONWAY_ERA

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

ROOT = Path(__file__).resolve().parents[6]
VECTORS = Path(__file__).resolve().parents[2] / "golden" / "chunked_bignum"
META = json.loads((VECTORS / "meta.json").read_text())
LINES = [json.loads(x) for x in (VECTORS / "cases.jsonl").read_text().splitlines() if x]
PREVIEW = LINES[0]["preview"]
CASES = LINES[1:]
FRAMING_META = json.loads((VECTORS / "framing.meta.json").read_text())
FRAMING = [json.loads(x) for x in (VECTORS / "framing.jsonl").read_text().splitlines() if x]
FRAMING_OK = [r for r in FRAMING if r["tx_ok"]]
BLOCK = (VECTORS / "preview-01850-126.block.cbor").read_bytes()
COST_MODEL = json.loads((VECTORS / "preview-plutusv2-cost-model.json").read_text())

BABBAGE, CONWAY = Version(7), Version(9)
BLOCK_HASH = "89340fd7f80d2224b020495a8f34c88985e196e9a34159832c8c110de4d5a416"
#: The preview block's transaction ids (blake2b-256 of each body's bytes).
TX_IDS = (
    "d06f8c4f872d51df786d633f7af417b3d766013a0f6418d5c4b28c297a2567ea",
    "2977beac931e5f9d851ff421e70b0d7681aa056842d366ce003080c53e5e1bf9",
)
#: The mempool's slot of the frozen PV 10 state (the devnet snapshot's tip + 1).
SLOT = 1350
FUND_TXID = b"\xf0" * 32


# --- the preview block -----------------------------------------------------------------


@dataclass(frozen=True)
class _Block:
    header: bytes
    segments: tuple[bytes, bytes, bytes, bytes]
    bodies: tuple[bytes, ...]
    wits: tuple[bytes, ...]


def _slice(d: VersionedDecoder) -> bytes:
    return d.with_slice(lambda d: d.skip_well_formed())[1]


def _block() -> _Block:
    """``[6, [header, bodies, wits, aux, invalid]]`` cut into its items' original bytes."""

    def walk(d: VersionedDecoder) -> _Block:
        d.decode_list_len_of(2)
        assert d.decode_word() == 6  # Babbage's index in CardanoEras
        d.decode_list_len_of(5)
        header = _slice(d)
        segs = []
        items: list[tuple[bytes, ...]] = []
        for i in range(4):
            start = d.offset()
            if i < 2:
                n = d.decode_list_len()
                items.append(tuple(_slice(d) for _ in range(n)))
            else:
                d.skip_well_formed()
            segs.append(BLOCK[start : d.offset()])
        return _Block(header, tuple(segs), *items)  # type: ignore[arg-type]

    return decode_full_decoder(BABBAGE, "Block", walk, BLOCK)


def _h(b: bytes) -> bytes:
    return hashlib.blake2b(b, digest_size=32).digest()


def test_the_vectors_were_frozen_by_a_pinned_11_2_4_oracle() -> None:
    from vibe.tools.oracle.ledger import is_pinned

    assert is_pinned(META["oracle"]["image_id"])
    assert META["oracle"]["target"] == "cardano-node 11.2.4"
    for name in ("pre.nes.cbor", "cases.jsonl", "preview-01850-126.block.cbor"):
        assert hashlib.sha256((VECTORS / name).read_bytes()).hexdigest() == META["sha256"][name]


def test_haskell_decodes_the_preview_block_and_its_transaction() -> None:
    """``disk-block`` / ``block`` / Babbage ``tx`` and ``witnesses``: all accepted."""
    assert all(PREVIEW[k]["ok"] for k in ("disk_block", "block", "tx1", "tx1_witnesses"))
    assert PREVIEW["disk_block"]["hash"] == PREVIEW["block"]["hash"] == BLOCK_HASH
    assert PREVIEW["tx1"]["hash"] == TX_IDS[1]


def test_the_block_commits_to_its_own_bytes() -> None:
    """Header hash, body hash (``hashAlonzoSegWits``) and the transaction ids."""
    b = _block()
    assert _h(b.header).hex() == BLOCK_HASH
    header_body = cbor2.loads(b.header)[0]
    assert header_body[1] == 7995211
    assert header_body[7] == _h(b"".join(_h(s) for s in b.segments))
    assert tuple(_h(x).hex() for x in b.bodies) == TX_IDS


def _tx1() -> tuple[bytes, bytes]:
    b = _block()
    return b.bodies[1], b.wits[1]


def _preview_cost_models() -> Any:
    cm = mk_cost_model(Language.PlutusV2, COST_MODEL["params"])
    return mk_cost_models({Language.PlutusV2: cm})


def test_witness_script_data_slices_the_preview_redeemers() -> None:
    """Key 5's original bytes: the chunked bignum is inside, at the raw slice."""
    _, wits = _tx1()
    got = si.witness_script_data(wits, BABBAGE)
    assert got.datums is None
    assert got.redeemers is not None and b"\xc2\x5f\x58\x40" in got.redeemers
    start = wits.index(got.redeemers)
    assert wits[start - 1] == 0x05  # the key
    assert wits[start + len(got.redeemers)] == 0x06  # the next key (PlutusV2 scripts)
    assert wits.count(got.redeemers) == 1


def test_preview_script_data_hash_is_what_the_body_commits_to() -> None:
    """``hashScriptIntegrity`` (Alonzo/Tx.hs:444-476) over the original redeemer bytes and
    preview's PlutusV2 language view equals body key 11; Babbage's UTXOW compares exactly
    these (``ppViewHashesMatch``, Babbage/Rules/Utxow.hs:402).
    """
    body, wits = _tx1()
    w = si.witness_script_data(wits, BABBAGE)
    for pv in (7, 8):  # Babbage's two majors; the V2 view does not depend on them
        integrity = si.mk_script_integrity(
            pv,
            _preview_cost_models(),
            {Language.PlutusV2},
            w.redeemers,
            w.datums,
            era_version=BABBAGE,
        )
        assert integrity is not None
        got = si.hash_script_integrity(
            integrity.redeemers, integrity.datums, integrity.lang_views, era_version=BABBAGE
        )
        assert bytes(got) == cbor2.loads(body)[11]


def test_tx_witness_set_bytes_frames_a_chunked_bignum() -> None:
    body, wits = _tx1()
    tx = b"\x84" + body + wits + b"\xf5\xf6"
    assert si.tx_witness_set_bytes(tx, BABBAGE) == wits


@dataclass
class _Tx:
    transaction_witness_set: object


def test_preview_redeemer_decodes_to_the_integers() -> None:
    """``rdmrs_tx_wits``: the ``Data`` ``decodeData`` read, then the ex units after it."""
    _, wits = _tx1()
    tx = _Tx(TxWits.from_cbor(wits, protocol_version=7))
    (purpose, (data, units)), *rest = alonzo.rdmrs_tx_wits(tx, babbage.BABBAGE_ERA)
    assert rest == []
    assert (int(purpose.tag), purpose.index) == (1, 0)
    assert units == (553908, 171972406)
    expected = cbor2.loads(wits)[5][0][2]  # cbor2 reads the RFC 8949 bignum
    assert isinstance(data, PlutusConstr) and data.constructor == 0  # tag 121
    assert [x.value for x in data.fields] == list(expected.value)
    assert all(x.value.bit_length() > 64 * 8 for x in data.fields)


def test_preview_wits_and_body_map_spans() -> None:
    body, wits = _tx1()
    assert sorted(alonzo._map_spans(wits, BABBAGE)) == [0, 5, 6]
    assert sorted(alonzo._map_spans(body, BABBAGE)) == [0, 1, 2, 9, 11, 13, 16, 17]


# --- the synthetic Conway transactions --------------------------------------------------


def _pre() -> Any:
    from vibe.cardano.ledger.eras.shelley.ledger_state import decode_new_epoch_state

    return decode_new_epoch_state((VECTORS / "pre.nes.cbor").read_bytes())


def _pp() -> Any:
    from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state

    return cur_pparams_epoch_state(_pre().nes_es)


def _wits(row: dict) -> bytes:
    return si.tx_witness_set_bytes(bytes.fromhex(row["tx"]), CONWAY)


def _redeemers(row: dict) -> bytes:
    """``{[1, 0]: [data, [1000000, 500000000]]}``, spelled out (``bf … ff`` when indefinite)."""
    entry = "820100" + "82" + row["redeemer"] + "821a000f42401a1dcd6500"
    return bytes.fromhex("bf" + entry + "ff" if row["indefinite"] else "a1" + entry)


def _datums(row: dict) -> bytes:
    """``258([datum])`` (``258([_ datum])`` when indefinite)."""
    d = row["datum"]
    return bytes.fromhex("d90102" + ("9f" + d + "ff" if row["indefinite"] else "81" + d))


def test_the_cases_are_haskells_verdicts() -> None:
    """Every case decodes; zero hashes are ``PPViewHashesDontMatch`` alone; vibe's are accepted."""
    assert len(CASES) == 12
    assert sum(r["indefinite"] for r in CASES) == 4
    for r in CASES:
        assert r["witnesses_ok"] and r["tx_ok"], r["name"]
        if r["name"].endswith("_zero"):
            assert not r["accepted"] and r["stage"] == "applyTx", r["name"]
            assert r["era_err_text"].count("Failure") == 1, r["name"]
            assert "PPViewHashesDontMatch" in r["era_err_text"], r["name"]
        else:
            assert r["accepted"], r["name"]


@pytest.mark.parametrize("row", CASES, ids=[r["name"] for r in CASES])
def test_witness_script_data_slices_the_original_bytes(row: dict) -> None:
    w = si.witness_script_data(_wits(row), CONWAY)
    assert w.redeemers == _redeemers(row)
    assert w.datums == _datums(row)


@pytest.mark.parametrize(
    "row", [r for r in CASES if r["name"].endswith("_zero")], ids=lambda r: r["name"]
)
def test_vibe_script_data_hash_is_haskells(row: dict) -> None:
    """Vibe's ``mkScriptIntegrity`` hash is the one Haskell expected, and the hash in the
    accepted twin's body.
    """
    pp = _pp()
    w = si.witness_script_data(_wits(row), CONWAY)
    lang = Language(row["language"])
    integrity = si.mk_script_integrity(
        pp.cpp_protocol_version.major,
        pp.cpp_cost_models,
        {lang},
        w.redeemers,
        w.datums,
        era_version=CONWAY,
    )
    assert integrity is not None
    view = get_language_view(pp.cpp_protocol_version.major, pp.cpp_cost_models, lang)
    got = si.hash_script_integrity(w.redeemers, w.datums, [view], era_version=CONWAY)
    assert bytes(got).hex() == row["expected_hash"]
    twin = next(r for r in CASES if r["name"] == row["name"].replace("_zero", "_vibe"))
    body = cbor2.loads(bytes.fromhex(twin["tx"]))[0]
    assert body[11].hex() == row["expected_hash"]


@pytest.mark.parametrize("row", CASES, ids=[r["name"] for r in CASES])
def test_tx_wits_decode_to_the_integers(row: dict) -> None:
    """``rdmrs_tx_wits`` / ``dats_tx_wits``: the integers, the datum keyed by ``hashData``
    of its original bytes (TxWits.hs:344-364).
    """
    rdmr, datum = (int(x) for x in row["integers"])
    tx = _Tx(TxWits.from_cbor(_wits(row), protocol_version=9))
    [(purpose, (data, units))] = alonzo.rdmrs_tx_wits(tx, CONWAY_ERA)
    assert (int(purpose.tag), purpose.index, units) == (1, 0, (1_000_000, 500_000_000))
    assert data == PlutusInteger(rdmr)
    [(h, d)] = alonzo.dats_tx_wits(tx, CONWAY_ERA)
    assert d == PlutusInteger(datum)
    assert h == _h(bytes.fromhex(row["datum"]))


def _lti(row: dict) -> Any:
    from vibe.cardano.consensus.blockchain_time import slot_length_from_sec
    from vibe.cardano.consensus.hardfork.history.epoch_info import fixed_epoch_info
    from vibe.cardano.ledger.core.base_types import ProtVer
    from vibe.cardano.ledger.eras.conway.tx_info import LedgerTxInfo
    from vibe.cardano.ledger.eras.conway.tx_out import decode_tx_out_bytes

    tx = Tx.from_cbor(bytes.fromhex(row["tx"]), protocol_version=10)
    pay = cbor2.loads(bytes.fromhex(row["tx"]))[0][1][0][0]
    fund = decode_tx_out_bytes(cbor2.dumps([pay, 1_000_000_000_000]), 10)
    return LedgerTxInfo(
        prot_ver=ProtVer(10, 0),
        epoch_info=fixed_epoch_info(500, slot_length_from_sec(1)),
        system_start=0,
        utxo={TxIn(TxId(FUND_TXID), 0): fund},
        tx=tx,
        scripts_used={},
    )


@pytest.mark.parametrize(
    "row", [r for r in CASES if r["name"].endswith("_vibe")], ids=lambda r: r["name"]
)
def test_tx_info_carries_the_integers(row: dict) -> None:
    """``toPlutusTxInfo`` (Conway/TxInfo.hs:419-494, 520-559) of an accepted case: the
    redeemer and the witness datum are the decoded integers (``transTxRedeemers``,
    Babbage/TxInfo.hs:192-225; ``transTxWitsDatums``, Alonzo/Plutus/TxInfo.hs:368-372).
    """
    from vibe.cardano.ledger.eras.conway import tx_info as conway

    rdmr, datum = (int(x) for x in row["integers"])
    info = conway.to_plutus_tx_info(Language(row["language"]), _lti(row))
    assert type(info).__name__ == "TxInfo", info
    redeemers = [r.get_redeemer for _, r in info.tx_info_redeemers.un_map]  # type: ignore[attr-defined]
    assert redeemers == [PlutusInteger(rdmr)]
    data = info.tx_info_data  # type: ignore[attr-defined]
    datums = [(h.get_datum_hash, d.get_datum) for h, d in data.un_map]
    assert datums == [(_h(bytes.fromhex(row["datum"])), PlutusInteger(datum))]


def _devnet_globals() -> Any:
    """``mkShelleyGlobals`` of the devnet fixture (fixed 500-slot epochs)."""
    from vibe.cardano.consensus.blockchain_time import SlotLength
    from vibe.cardano.consensus.hardfork.history.epoch_info import fixed_epoch_info
    from vibe.cardano.ledger.core.base_types import (
        Network,
        PositiveUnitInterval,
        mk_active_slot_coeff,
        mk_shelley_globals,
    )

    env = ROOT / "tests/conformance/vectors/ledger/devnet-conway/env/shelley-genesis.json"
    g = json.loads(env.read_text())
    asc = PositiveUnitInterval.bound_rational(Fraction(str(g["activeSlotsCoeff"])))
    assert asc is not None
    source = SimpleNamespace(
        sg_security_param=g["securityParam"],
        sg_active_slot_coeff=mk_active_slot_coeff(asc),
        sg_slots_per_kes_period=g["slotsPerKESPeriod"],
        sg_max_kes_evolutions=g["maxKESEvolutions"],
        sg_update_quorum=g["updateQuorum"],
        sg_max_lovelace_supply=g["maxLovelaceSupply"],
        sg_network_id=Network.TESTNET if g["networkId"] == "Testnet" else Network.MAINNET,
        sg_system_start=datetime.fromisoformat(g["systemStart"]),
    )
    ei = fixed_epoch_info(g["epochLength"], SlotLength(Fraction(str(g["slotLength"]))))
    return mk_shelley_globals(source, epoch_info=ei)


def _era_local(err_cbor: str) -> bytes:
    """The Conway ``ApplyTxError`` inside the N2C ``[[6, err]]`` envelope."""

    def inner(d: VersionedDecoder) -> bytes:
        d.decode_list_len_of(1)
        d.decode_list_len_of(2)
        assert d.decode_word8() == 6
        return _slice(d)

    return decode_full_decoder(CONWAY, "ApplyTxErr", inner, bytes.fromhex(err_cbor))


@pytest.mark.parametrize("row", CASES, ids=[r["name"] for r in CASES])
def test_vibe_mempool_gives_haskells_verdict(row: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """``applyTxWithFullValidation`` on the frozen state: the zero-hash case fails with
    Haskell's ``ApplyTxError`` bytes, vibe's hash is accepted.

    The script verdict (phase 2) is Haskell's, replayed through ``FakePlutusEvaluator``
    until module 4.9b fills the seam; UTXOW's ``mkScriptIntegrity`` (conway/rules/utxow.py,
    reached from babbage/rules/utxow.py) runs for real.
    """
    _assert_mempool_verdict(row, monkeypatch)


def _assert_mempool_verdict(row: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    from vibe.cardano.ledger.api import mempool
    from vibe.cardano.ledger.core.plutus.ex_units import ExUnits
    from vibe.cardano.ledger.eras.alonzo.plutus import evaluate as seam
    from vibe.cardano.ledger.eras.conway.tx import decode_conway_tx
    from vibe.cardano.testing.fakes.plutus import (
        FakePlutusEvaluator,
        GoldenScriptVerdict,
        GoldenTxVerdict,
    )

    tx = decode_full_decoder(CONWAY, "Tx", decode_conway_tx, bytes.fromhex(row["tx"]))
    lang = Language(row["language"])
    (script,) = cbor2.loads(_wits(row))[6 if lang is Language.PlutusV2 else 7]
    sh = hashlib.blake2b(bytes([int(lang)]) + script, digest_size=28).digest()
    verdict = GoldenScriptVerdict(sh, lang, ExUnits(1_000_000, 500_000_000), passes=True)
    fake = FakePlutusEvaluator(
        {bytes(tx.tx_id()): GoldenTxVerdict(scripts=(verdict,))},
        tx_id=lambda t: bytes(t.tx_id()),  # type: ignore[attr-defined]
    )
    monkeypatch.setattr(seam, "PHASE2", fake)
    nes = _pre()
    got = mempool.apply_tx_with_full_validation(
        _devnet_globals(), mempool.mk_mempool_env(nes, SLOT), mempool.mk_mempool_state(nes), tx
    )
    if row["accepted"]:
        assert not isinstance(got, mempool.ApplyTxError), got
    else:
        assert isinstance(got, mempool.ApplyTxError)
        assert got.to_cbor() == _era_local(row["err_cbor"])


# --- the framing of the witness arrays vibe re-reads -------------------------------------


def test_the_framing_vectors_were_frozen_by_a_pinned_11_2_4_oracle() -> None:
    from vibe.tools.oracle.chunked_bignum_vectors import FRAMINGS
    from vibe.tools.oracle.ledger import is_pinned

    assert is_pinned(FRAMING_META["oracle"]["image_id"])
    assert FRAMING_META["oracle"]["target"] == "cardano-node 11.2.4"
    assert FRAMING_META["state"] == "pre.nes.cbor"
    raw = (VECTORS / "framing.jsonl").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == FRAMING_META["sha256"]["framing.jsonl"]
    assert [r["name"] for r in FRAMING] == FRAMING_META["cases"]
    decodes = {f"{name}_{z}": ok for name, _, _, ok in FRAMINGS for z in ("zero", "vibe")}
    assert {r["name"]: r["tx_ok"] for r in FRAMING} == decodes


def test_the_framing_cases_are_haskells_verdicts() -> None:
    """Haskell decodes the five record framings and refuses the two others at decode."""
    assert len(FRAMING) == 14 and len(FRAMING_OK) == 10
    for r in FRAMING:
        if not r["tx_ok"]:
            assert not r["accepted"] and r["stage"] == "decode", r["name"]
        elif r["name"].endswith("_zero"):
            assert not r["accepted"] and r["stage"] == "applyTx", r["name"]
            assert r["era_err_text"].count("Failure") == 1, r["name"]
            assert "PPViewHashesDontMatch" in r["era_err_text"], r["name"]
        else:
            assert r["accepted"], r["name"]


@pytest.mark.parametrize("row", FRAMING_OK, ids=[r["name"] for r in FRAMING_OK])
def test_framing_vibe_reads_the_fields_haskell_reads(row: dict) -> None:
    """``alonzo_tx_wits_fields`` (UTXOW's witness fields), ``rdmrs_tx_wits`` (the
    ``TxInfo`` and the script collection) and the integrity hash over each record
    framing: one ``WitVKey``, the purpose ``(1, 0)`` with its ``Data`` and ex units, and
    the hash Haskell computed.
    """
    from vibe.cardano.ledger.eras.alonzo.tx_wits import alonzo_tx_wits_fields

    wits = _wits(row)
    fields = alonzo_tx_wits_fields(wits, CONWAY)
    assert len(fields.addr_tx_wits) == 1
    assert fields.rdmrs_keys == ((1, 0),)
    tx = _Tx(TxWits.from_cbor(wits, protocol_version=9))
    [(purpose, (data, units))] = alonzo.rdmrs_tx_wits(tx, CONWAY_ERA)
    assert (int(purpose.tag), purpose.index, units) == (1, 0, (1_000_000, 500_000_000))
    assert data == PlutusInteger(5)
    if row["name"].endswith("_zero"):
        pp = _pp()
        w = si.witness_script_data(wits, CONWAY)
        view = get_language_view(
            pp.cpp_protocol_version.major, pp.cpp_cost_models, Language(row["language"])
        )
        got = si.hash_script_integrity(w.redeemers, w.datums, [view], era_version=CONWAY)
        assert bytes(got).hex() == row["expected_hash"]


@pytest.mark.parametrize("row", FRAMING_OK, ids=[r["name"] for r in FRAMING_OK])
def test_framing_vibe_mempool_gives_haskells_verdict(
    row: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    _assert_mempool_verdict(row, monkeypatch)


@pytest.mark.parametrize("row", [r for r in FRAMING if not r["tx_ok"]], ids=lambda r: r["name"])
def test_framing_vibe_refuses_what_haskell_refuses(row: dict) -> None:
    from vibe.cardano.ledger.eras.conway.tx import decode_conway_tx

    with pytest.raises(DecoderError):
        decode_full_decoder(CONWAY, "Tx", decode_conway_tx, bytes.fromhex(row["tx"]))


@pytest.mark.parametrize("version", [7, 9])
def test_rdmrs_tx_wits_reads_past_an_indefinite_entry(version: int) -> None:
    """A list-form redeemer entry written indefinite (``decodeRecordNamed "Redeemer"``,
    TxWits.hs:604-612; Haskell accepts one, ``rdmr_list_entry_indef``) is followed by
    another: its break is read, so the second entry is the second purpose, and the same
    for an indefinite map key before a second key.
    """
    ex = "821a000f42401a1dcd6500"
    first = "9f" + "0100" + "c25f4105ff" + ex + "ff"
    second = "84" + "0101" + "c35f4101ff" + ex
    forms = {"list": "82" + first + second}
    if version >= 9:
        forms["map"] = "a2" + "9f0100ff" + "82c25f4105ff" + ex + "820101" + "82c35f4101ff" + ex
    era = babbage.BABBAGE_ERA if version < 9 else CONWAY_ERA
    for form, rdmrs in forms.items():
        wits = bytes.fromhex("a105" + rdmrs)
        tx = _Tx(TxWits.from_cbor(wits, protocol_version=version))
        got = [(p.index, d, u) for p, (d, u) in alonzo.rdmrs_tx_wits(tx, era)]
        units = (1_000_000, 500_000_000)
        assert got == [(0, PlutusInteger(5), units), (1, PlutusInteger(-2), units)], form


def test_bootstrap_witness_reads_an_indefinite_array() -> None:
    """``decodeRecordNamed "BootstrapWitness" (const 4)`` (Bootstrap.hs:110-113) takes an
    indefinite array as the ``WitVKey`` row above shows for its own record.
    """
    from vibe.cardano.ledger.eras.alonzo.tx_wits import _bootstrap_wit

    fields = cbor2.dumps(b"\x01" * 32) + cbor2.dumps(b"\x02" * 64)
    fields += cbor2.dumps(b"\x03" * 32) + cbor2.dumps(b"\xa0")
    assert _bootstrap_wit(CONWAY, b"\x9f" + fields + b"\xff") == _bootstrap_wit(
        CONWAY, b"\x84" + fields
    )


# --- the fix is load-bearing -------------------------------------------------------------


def test_decode_term_rules_refuse_what_haskell_hashes(monkeypatch: pytest.MonkeyPatch) -> None:
    """With ``decodeTerm``'s rules back in place of the well-formed skip, every fixed path
    refuses the preview witness set and the crafted ones, as before the fix.
    """
    body, wits = _tx1()
    crafted = [(_wits(r), _Tx(TxWits.from_cbor(_wits(r), protocol_version=9))) for r in CASES]
    preview = _Tx(TxWits.from_cbor(wits, protocol_version=7))
    monkeypatch.setattr(CborReader, "skip_well_formed", CborReader.skip_term)
    with pytest.raises(DecoderError):
        si.witness_script_data(wits, BABBAGE)
    with pytest.raises(DecoderError):
        alonzo._map_spans(wits, BABBAGE)
    with pytest.raises(DecoderError):
        si.tx_witness_set_bytes(b"\x84" + body + wits + b"\xf5\xf6", BABBAGE)
    with pytest.raises(DecoderError):
        alonzo.rdmrs_tx_wits(preview, babbage.BABBAGE_ERA)
    for raw, tx in crafted:
        with pytest.raises(DecoderError):
            si.witness_script_data(raw, CONWAY)
        with pytest.raises(DecoderError):
            alonzo.dats_tx_wits(tx, CONWAY_ERA)
