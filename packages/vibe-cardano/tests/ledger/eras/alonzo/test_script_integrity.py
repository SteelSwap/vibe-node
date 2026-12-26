"""``hashScriptIntegrity`` over the original redeemer and datum bytes (m7.1.10a, SER-11).

Evidence, all of it Haskell's (cardano-node 11.2.4 package set, cardano-ledger 8af7a3a9):

* ``../../golden/cost_models.oracle.jsonl`` (m7.5.8): seven Conway minting
  transactions whose ``PPViewHashesDontMatch`` names the hash Haskell computed.
* ``../../golden/script_integrity.oracle.jsonl`` (this module, written by
  ``python -m vibe.tools.oracle.script_integrity_vectors``): redeemers and datums
  in the canonical map form, the list form, empty, repeated, unsorted, mixed,
  indefinite and with widened heads, in Conway and Babbage witness sets. For
  each, the ``witnesses`` and ``tx`` decode verdicts; for each Conway
  transaction Haskell decodes, the hash ``ppViewHashesMatch`` expected, and
  Haskell's answer to the same transaction carrying vibe's hash. Three rows
  carry the whole witness set of cardano-ledger's Alonzo, Babbage and Conway
  ``golden/tx.cbor``.

``apply_tx.jsonl`` holds no Plutus transaction (every one of its 500 rows has
no witness key 3-7 and no body key 11), so the golden witness sets stand in for
it (acceptance 3 of VNODE-682).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import DecoderError, Version
from vibe.cardano.binary.encoder import encode_term, serialize_encoding
from vibe.cardano.core_types import Tx
from vibe.cardano.ledger.core.plutus.cost_models import CostModels, get_language_view
from vibe.cardano.ledger.core.plutus.language import Language
from vibe.cardano.ledger.eras.alonzo import script_integrity as si_mod
from vibe.cardano.ledger.eras.alonzo.script_integrity import (
    ScriptIntegrity,
    WitnessScriptData,
    empty_redeemers_bytes,
    hash_script_integrity,
    mk_script_integrity,
    tx_witness_set_bytes,
    witness_script_data,
)
from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams

pytestmark = [pytest.mark.golden, pytest.mark.oracle]

ROOT = Path(__file__).resolve().parents[6]
GOLDEN = Path(__file__).resolve().parents[2] / "golden"
COST_MODEL_ROWS = [json.loads(line) for line in (GOLDEN / "cost_models.oracle.jsonl").open()]
ROWS = [json.loads(line) for line in (GOLDEN / "script_integrity.oracle.jsonl").open()]
APPLY_TX = ROOT / "tests/conformance/vectors/ledger/apply_tx.jsonl"
APPLY_TX_META = ROOT / "tests/conformance/vectors/ledger/apply_tx.meta.json"

CONWAY = Version(9)
VERSION = {"Conway": Version(9), "Babbage": Version(7)}


def _snapshot() -> tuple[int, CostModels]:
    """``pvMajor`` and the cost models of the devnet snapshot the oracle applied the rows to."""
    meta = json.loads(APPLY_TX_META.read_text())
    pp = ConwayPParams.from_cbor(bytes.fromhex(meta["snapshot_digests"]["pparams_cbor"]), 10)
    return pp.cpp_protocol_version.major, pp.cpp_cost_models


PV, CMS = _snapshot()


def _spans(tx_hex: str, version: Version = CONWAY) -> WitnessScriptData:
    return witness_script_data(tx_witness_set_bytes(bytes.fromhex(tx_hex), version), version)


def _vibe_hash(row: dict) -> str | None:
    """The hash of vibe's ``mkScriptIntegrity`` of the row's transaction (``None`` = ``SNothing``).

    Reads the module's attributes at call time, so the mutation tests can swap them.
    """
    raw = bytes.fromhex(row["tx_cbor"])
    w = si_mod.witness_script_data(si_mod.tx_witness_set_bytes(raw, CONWAY), CONWAY)
    langs = {Language(x) for x in row["languages"]}
    si = si_mod.mk_script_integrity(PV, CMS, langs, w.redeemers, w.datums, era_version=CONWAY)
    return None if si is None else bytes(si_mod.hash_annotated(si)).hex()


def _body_integrity(tx_hex: str) -> bytes | None:
    """Key 11 of a transaction body built by the vector writer (definite map, one-byte keys)."""

    def walk(d) -> bytes | None:
        d.decode_list_len()
        found = None
        for _ in range(d.decode_map_len()):
            if d.decode_word() == 11:
                found = d.decode_bytes()
            else:
                d.skip_term()
        while d.peek_available():
            d.skip_term()
        return found

    return decode_full(CONWAY, "Tx", walk, bytes.fromhex(tx_hex))


# --- acceptance 1: the seven m7.5.8 rows -----------------------------------------------


INTEGRITY = [r for r in COST_MODEL_ROWS if r["group"] == "script_integrity"]


def test_seven_cost_model_rows() -> None:
    assert len(INTEGRITY) == 7


@pytest.mark.parametrize("row", INTEGRITY, ids=lambda r: r["name"])
def test_haskell_hash_of_the_cost_model_rows(row: dict) -> None:
    """The spans taken from the transaction are the recorded ones and hash to Haskell's value."""
    w = _spans(row["tx_cbor"])
    assert w.redeemers is not None and w.redeemers.hex() == row["redeemers_cbor"]
    assert (w.datums or b"").hex() == row["datums_cbor"]
    views = {get_language_view(PV, CMS, Language(s["language"])) for s in row["scripts"]}
    h = hash_script_integrity(w.redeemers, w.datums, views, era_version=CONWAY)
    assert bytes(h).hex() == row["expected_hash"]


# --- acceptance 2: the oracle differential ---------------------------------------------


def _vibe_accepts(row: dict) -> bool:
    """The vibe verdict on the row's transaction: the pycardano fork's decoder, then the spans."""
    version = VERSION[row["era"]]
    raw = bytes.fromhex(row["tx_cbor"])
    try:
        Tx.from_cbor(raw, protocol_version=version)
    except Exception:  # the fork refuses with DeserializeException (and TypeError, held off)
        return False
    witness_script_data(tx_witness_set_bytes(raw, version), version)
    return True


def test_differential_covers_the_cases() -> None:
    names = {r["name"] for r in ROWS}
    for case in (
        "empty_map",
        "dup_key_map",
        "dup_key_list",
        "datum_dup",
        "list_form",
        "map_canonical",
        "mixed_list_holding_map_entry",
        "mixed_list_and_map_keys",
        "indef_map",
        "wide_map_head",
        "wide_index_and_ex_units",
        "no_redeemers_with_datum",
        "golden_alonzo_witness_set",
        "golden_babbage_witness_set",
        "golden_conway_witness_set",
    ):
        assert case in names
    assert len(ROWS) == 52
    assert sum(r["tx_ok"] for r in ROWS) == 38
    assert sum(1 for r in ROWS if r.get("expected_hash")) == 30


@pytest.mark.parametrize("row", ROWS, ids=lambda r: r["name"])
def test_accept_reject_matches_haskell(row: dict) -> None:
    if "witnesses_ok" in row:
        assert row["witnesses_ok"] == row["tx_ok"]
    assert _vibe_accepts(row) == row["tx_ok"], row.get("tx_error")


ACCEPTED_CONWAY = [r for r in ROWS if r["era"] == "Conway" and r["tx_ok"]]


@pytest.mark.parametrize("row", ACCEPTED_CONWAY, ids=lambda r: r["name"])
def test_hash_matches_haskell(row: dict) -> None:
    """Haskell's ``mkScriptIntegrity`` hash (``SNothing`` as ``None``) is vibe's."""
    assert row["stage"] == "applyTx" and row["reported"], "the zero hash must be refused"
    assert _vibe_hash(row) == row["expected_hash"]


CONFIRMED = [r for r in ACCEPTED_CONWAY if "confirm_tx_cbor" in r]


@pytest.mark.parametrize("row", CONFIRMED, ids=lambda r: r["name"])
def test_haskell_accepts_vibes_hash(row: dict) -> None:
    """The body's ``script_data_hash`` set to vibe's recomputation passes ``ppViewHashesMatch``."""
    ours = _vibe_hash(row)
    assert _body_integrity(row["confirm_tx_cbor"]) == (
        None if ours is None else bytes.fromhex(ours)
    )
    assert row["confirm_stage"] == "applyTx"
    assert not row["confirm_reported"], row["confirm_err_text"]


@pytest.mark.parametrize("row", [r for r in ROWS if r["tx_ok"]], ids=lambda r: r["name"])
def test_spans_are_the_forks_memo_bytes(row: dict) -> None:
    """The byte spans equal the original bytes the pycardano fork memoized for keys 5 and 4."""
    version = VERSION[row["era"]]
    raw = bytes.fromhex(row["tx_cbor"])
    ws = Tx.from_cbor(raw, protocol_version=version).transaction_witness_set
    w = witness_script_data(tx_witness_set_bytes(raw, version), version)

    def memo(value: object) -> bytes | None:
        return None if value is None else value._cbor_memo.raw  # type: ignore[attr-defined]

    assert memo(ws.redeemer) == w.redeemers
    assert memo(ws.plutus_data) == w.datums


def test_non_canonical_bytes_change_the_hash() -> None:
    """Haskell hashes the bytes, not the value: every re-encoding of one redeemer differs."""
    by_name = {r["name"]: r["expected_hash"] for r in ACCEPTED_CONWAY}
    forms = ("map_canonical", "indef_map", "wide_map_head", "wide_index_and_ex_units")
    assert len({by_name[n] for n in forms}) == len(forms)
    assert by_name["datum"] == by_name["datum_after_redeemers"]  # key order of the set is free
    assert by_name["datum"] != by_name["datum_dup"]


# --- acceptance 3: Plutus transactions Haskell accepted ---------------------------------


def test_apply_tx_vectors_hold_no_plutus_transaction() -> None:
    """Recorded fact: acceptance 3 falls back to the golden witness sets."""
    for line in APPLY_TX.open():
        raw = bytes.fromhex(json.loads(line)["cbor"])
        try:
            w = witness_script_data(tx_witness_set_bytes(raw, CONWAY), CONWAY)
        except DecoderError:
            continue
        assert w.redeemers is None and w.datums is None


# --- version rules ---------------------------------------------------------------------


def test_empty_redeemers_follow_the_era() -> None:
    """``emptyRedeemers``: the list form below 9, the map form from 9."""
    assert empty_redeemers_bytes(Version(5)) == b"\x80"
    assert empty_redeemers_bytes(Version(7)) == b"\x80"
    assert empty_redeemers_bytes(Version(9)) == b"\xa0"


def test_empty_datum_list_is_omitted() -> None:
    """``null datums`` is the map: an empty list (Babbage accepts it) adds no bytes."""
    views: set = set()
    for empty in (b"\x80", b"\x9f\xff", b"\x98\x00"):
        assert hash_script_integrity(b"\x80", empty, views, era_version=Version(7)) == (
            hash_script_integrity(b"\x80", None, views, era_version=Version(7))
        )
    si = ScriptIntegrity(b"\x80", None, frozenset())
    assert si.original_bytes == b"\x80\xa0"


def test_mk_script_integrity_nothing_to_bind() -> None:
    """``SNothing`` exactly when redeemers, language views and datums are all empty."""
    assert mk_script_integrity(PV, CMS, set(), None, None, era_version=CONWAY) is None
    assert mk_script_integrity(PV, CMS, set(), b"\x80", b"\x80", era_version=Version(7)) is None
    only_datum = mk_script_integrity(PV, CMS, set(), None, b"\x81\x00", era_version=CONWAY)
    assert only_datum == ScriptIntegrity(b"\xa0", b"\x81\x00", frozenset())
    only_view = mk_script_integrity(PV, CMS, {Language.PlutusV3}, None, None, era_version=CONWAY)
    assert only_view is not None and only_view.redeemers == b"\xa0"


@pytest.mark.parametrize(
    ("wits", "version", "ok"),
    [
        (b"\xa1\x05\x80", CONWAY, True),
        (b"\xbf\x05\x80\xff", CONWAY, True),
        (b"\xa2\x05\x80\x05\x80", CONWAY, False),  # duplicateKey
        (b"\xa2\x04\x80\x04\x80", CONWAY, False),
        (b"\xa1\x08\x80", Version(11), False),  # invalidField below 12
        (b"\xa1\x08\x80", Version(12), True),  # PlutusV4 scripts from 12
        (b"\xa1\x09\x80", Version(12), False),
        (b"\xa1\x05\x80\x00", CONWAY, False),  # leftover
    ],
)
def test_witness_map_keys(wits: bytes, version: Version, ok: bool) -> None:
    if ok:
        assert witness_script_data(wits, version).redeemers in (b"\x80", None)
    else:
        with pytest.raises(DecoderError):
            witness_script_data(wits, version)


# --- mutations: each one must break agreement with Haskell -------------------------------


def _canonical(raw: bytes | None) -> bytes | None:
    """A re-encoding of ``raw`` (what the old helper hashed): decode then encode the term."""
    if raw is None:
        return None
    term = decode_full(CONWAY, "term", lambda d: d.decode_term(), raw)
    return serialize_encoding(CONWAY, lambda e: encode_term(e, term))


def _agreements() -> int:
    return sum(_vibe_hash(r) == r["expected_hash"] for r in ACCEPTED_CONWAY)


def test_unmutated_agrees_everywhere() -> None:
    assert _agreements() == len(ACCEPTED_CONWAY)


MUTANTS = {
    "re-encode the spans": lambda m: m.setattr(
        si_mod,
        "witness_script_data",
        lambda b, v, f=witness_script_data: WitnessScriptData(
            _canonical(f(b, v).redeemers), _canonical(f(b, v).datums)
        ),
    ),
    "empty redeemers in the list form": lambda m: m.setattr(
        si_mod, "empty_redeemers_bytes", lambda v: b"\x80"
    ),
    "drop the datums": lambda m: m.setattr(si_mod, "_collection_size", lambda v, label, raw: 0),
    "no language views": lambda m: m.setattr(si_mod, "encode_lang_views", lambda views: b"\xa0"),
    "never SNothing": lambda m: m.setattr(
        si_mod,
        "mk_script_integrity",
        lambda pv, cms, langs, r, d, era_version: si_mod._script_integrity(
            r, d, {get_language_view(pv, cms, x) for x in langs}, era_version
        ),
    ),
}


@pytest.mark.parametrize("name", sorted(MUTANTS))
def test_mutant_is_caught(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    MUTANTS[name](monkeypatch)
    assert _agreements() < len(ACCEPTED_CONWAY)
