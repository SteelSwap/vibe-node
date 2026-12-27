"""Conway witness sets and native scripts decode as the 11.2.4 node decodes them (M7.1.10b).

Design D-I3: the witness set is the pycardano fork's (``WitVKey``'s fixed 32-byte key and
64-byte signature, ``BootstrapWitness``, the version 9 non-empty gates, the redeemer and
datum forms). ``decode_conway_tx`` adds vibe's own decoders over the original bytes for
what the pinned fork gets wrong (LTX-3): every native script the transaction carries goes
through ``dec_timelock`` (M7.1.6), at witness key 1 (``tx_wits.check_tx_wits``), in the
Allegra and Alonzo auxiliary-data forms (``tx._check_aux_native_scripts``) and in every
reference script, the collateral return's included (``tx_out.check_native_script_ref``),
and the ``WitVKey`` and ``BootstrapWitness`` records go through Haskell's record and
``decodeFixedSized`` decoders, which refuse indefinite-length bytes.

Evidence, every row decoded at Conway's ``eraProtVerLow`` (9):

* the ``witness`` group of ``../../golden/conway_tx.oracle.jsonl`` (119 rows, the pinned
  11.2.4 ledger oracle, op ``decode``, kind ``tx``; frozen with ``python -m
  vibe.tools.oracle.conway_tx_vectors --group witness``): the witness-set differential,
  13 native scripts in each of the 5 places, and the heads around a reference script
  (tag 24 with an 8-byte head, indefinite-length script bytes; wave K review);
* the M7.1.11 probes of the same file that already cover the witness set (63- and
  65-byte signatures, the 31-byte key, the empty and duplicate vkey sets);
* M7.1.10a's 40 Conway rows (``script_integrity.oracle.jsonl``: empty, mixed, duplicate
  and non-canonical redeemer and datum forms), now through ``decode_conway_tx``;
* the 184 Plutus transactions of the preview chunks 30380-30382 (epoch 1519, PV 11):
  their witness sets decode, the redeemer and datum spans are the fork's memoized bytes,
  and the ``script_data_hash`` vibe's ``mk_script_integrity_tx`` computes equals the
  body's on all 184 (wave R2 sweep). The languages come from ``st_ann_tx_fields`` over
  Haskell's UTxO (228 outputs read from a db-analyser 11.2.4 snapshot's ``tables``, the
  whole read equal to the oracle's ``utxo_sha256``), the cost models from the oracle's
  ``pparams_cbor`` of epoch 1519 (``tests/conformance/vectors/ledger/
  preview-epoch-1519-script-data-hash``, ``python -m
  vibe.tools.oracle.script_data_hash_sweep``).

The 2000- and 15,000-deep native scripts are strict xfails
(``tests/conformance/divergences/serialization.toml``): the pinned fork refuses them
before any vibe code runs (cbor2's depth bound, then ``NativeScript.from_primitive``'s
recursion), so the fix is the fork's.
"""

from __future__ import annotations

import hashlib
import json
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import DecoderError, Version
from vibe.cardano.ledger.eras.alonzo.script_integrity import (
    tx_witness_set_bytes,
    witness_script_data,
)
from vibe.cardano.ledger.eras.conway import tx as conway_tx
from vibe.cardano.ledger.eras.conway import tx_out as conway_tx_out
from vibe.cardano.ledger.eras.conway import tx_wits as conway_tx_wits
from vibe.cardano.ledger.eras.conway.tx import ConwayTx, decode_conway_tx
from vibe.tools.oracle import conway_tx_vectors as vectors
from vibe.tools.oracle import script_data_hash_sweep as sweep_tool

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

GOLDEN = Path(__file__).resolve().parents[2] / "golden"
ROWS = [json.loads(x) for x in (GOLDEN / "conway_tx.oracle.jsonl").read_text().splitlines() if x]
WITNESS = [r for r in ROWS if r["group"] == "witness"]
PROBES = {r["name"]: r for r in ROWS if r["group"] == "probe"}
INTEGRITY_ROWS = [
    r
    for r in (json.loads(x) for x in (GOLDEN / "script_integrity.oracle.jsonl").open())
    if r["era"] == "Conway"
]
CONWAY = Version(9)
DEEP = ("nested 2000", "nested 15000")


def _decode(raw: bytes) -> ConwayTx:
    return decode_full(CONWAY, "Tx", decode_conway_tx, raw)


def _verdict(raw: bytes) -> tuple[bool, Any]:
    try:
        return True, _decode(raw)
    except DecoderError as e:
        return False, e
    except RecursionError as e:  # the fork's NativeScript on a deep script (held off)
        return False, e


def _b2b(raw: bytes) -> str:
    return hashlib.blake2b(raw, digest_size=32).hexdigest()


def _check(raw: bytes, want: dict) -> None:
    """Haskell's verdict; for an accepted row also its TxId, re-encoding, size and aux hash."""
    ok, got = _verdict(raw)
    if ok != want["ok"]:
        raise AssertionError(
            f"vibe refuses, Haskell accepts: {got!r}"
            if want["ok"]
            else f"vibe accepts, Haskell refuses: {want['error']}"
        )
    if not ok:
        return
    reencode = got.to_cbor()
    aux = got.aux_data_hash()
    assert got.tx_id().hex() == want["txid"]
    assert (len(reencode), _b2b(reencode)) == (want["reencode_len"], want["reencode_blake2b"])
    assert got.size() == want["reencode_len"] - 1
    assert (None if aux is None else bytes(aux).hex()) == want.get("aux_hash")


# --- 1. the oracle's witness group ------------------------------------------------------


def test_the_witness_rows_are_the_generators() -> None:
    cases = vectors.witness_group_cases()
    assert [(r["name"], r["cbor"]) for r in WITNESS] == [(n, raw.hex()) for n, raw in cases]
    assert len({r["name"] for r in WITNESS}) == len(WITNESS) == 119
    assert len(vectors.NATIVE_SCRIPT_PLACES) * len(vectors.native_script_cases()) == 65


def test_the_witness_rows_cover_the_brief() -> None:
    """The acceptance list of M7.1.10b, with Haskell's verdicts (and the reused probes)."""
    verdict = {r["name"]: r["haskell"]["ok"] for r in WITNESS}
    verdict.update({n: r["haskell"]["ok"] for n, r in PROBES.items()})
    for name, ok in {
        # M7.1.11's probes, reused.
        "vkey witness 63-byte signature": False,
        "vkey witness 65-byte signature": False,
        "vkey witness 31-byte key": False,
        "vkey witnesses empty": False,
        "vkey witness duplicate": True,
        "native script witness": True,
        # The witness-set differential.
        "wit vkey 3 elements": False,
        "wit vkey 1 element": False,
        "wit vkey 33-byte key": False,
        "wit vkey signature in chunks": False,
        "wit vkey key in chunks": False,
        "boot 31-byte key": False,
        "boot 63-byte signature": False,
        "boot 31-byte chain code": True,  # the 32-byte check starts at version 12
        "boot chain code in chunks": False,
        "boot attributes as text": False,
        "boot attributes as an int": False,
        "boot attributes not cbor": True,  # a ByteArray, never decoded
        "boot 3 elements": False,
        "boot 5 elements": False,
        "boot witnesses empty": False,
        "redeemers empty map": False,
        "redeemers empty list": False,
        "redeemers list holding a map entry": False,
        "redeemers map holding a list entry": False,
        "datums duplicate": True,
        "datums empty": False,
        "aux metadata map under tag 28": False,
        # The heads around a reference script (wave K review): cborg's ``decodeTag``
        # reads tag 24 at any width, ``decodeBytes`` is definite-only below 12.
        "script ref tag 24 with an 8-byte head, script out of range, output ref": False,
        "script ref tag 24 with an 8-byte head, output ref": True,
        "script ref tag 24 around indefinite-length bytes, output ref": False,
        "script ref tag 24 with an 8-byte head, script out of range, collateral ref": False,
        "script ref tag 24 with an 8-byte head, collateral ref": True,
        "script ref tag 24 around indefinite-length bytes, collateral ref": False,
    }.items():
        assert verdict[name] is ok, name
    for name, _, _ in vectors.native_script_cases():
        oks = {verdict[f"native script {name}, {p}"] for p in vectors.NATIVE_SCRIPT_PLACES}
        assert len(oks) == 1, name  # the same verdict in every place


def test_the_native_script_rows_are_haskells_bounds() -> None:
    """The Timelock bounds: Int for the MOf count, Word64 for a slot, any depth."""
    for name, _, expected in vectors.native_script_cases():
        got = {
            r["haskell"]["ok"] for r in WITNESS if r["name"].startswith(f"native script {name},")
        }
        assert got == {expected}, name


@pytest.mark.parametrize("row", WITNESS, ids=lambda r: r["name"])
def test_witness_verdict_is_haskells(row: dict) -> None:
    _check(bytes.fromhex(row["cbor"]), row["haskell"])


#: Refused witness rows that ``check_tx_wits`` (keys 0, 1 and 2) judges itself.
OWN_WITNESS_REFUSALS = 29


def test_vibes_own_witness_decoders_give_haskells_text_and_offset() -> None:
    """Where vibe's own decoders refuse a witness set, they do so as Haskell does (m7.1.1b).

    ``check_tx_wits`` over the bytes of the oracle's ``witness`` rows: every refusal it
    makes has Haskell's offset and whole text (``PinnedSizedBytes 32: wrong length, ...``,
    the record sizes, cborg's ``expected bytes``). ``decode_conway_tx`` itself still
    reports the fork's offset and text, which judges the witness set first (held off:
    the fork's decoders carry no offsets).
    """
    import re

    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.binary.decoding import DecoderErrorDeserialiseFailure

    failure = re.compile(r'DeserialiseFailure (\d+) (".*")\)$', re.DOTALL)
    checked = 0
    for row in WITNESS:
        if row["haskell"]["ok"]:
            continue
        d = VersionedDecoder(bytes.fromhex(row["cbor"]), CONWAY)
        d.decode_list_len_or_indef()
        d.skip_well_formed()  # the body
        try:
            conway_tx_wits.check_tx_wits(d)
        except DecoderErrorDeserialiseFailure as e:
            got = (e.offset, e.message)
        except DecoderError as e:
            got = (d.offset(), str(e))
        else:
            continue  # refused elsewhere (redeemers, datums, auxiliary data, outputs)
        m = failure.search(row["haskell"]["error"])
        assert m, row["haskell"]["error"]
        assert got == (int(m.group(1)), json.loads(m.group(2))), row["name"]
        checked += 1
    assert checked == OWN_WITNESS_REFUSALS


# --- 2. M7.1.10a's witness sets, through the transaction decoder ------------------------


@pytest.mark.parametrize("row", INTEGRITY_ROWS, ids=lambda r: r["name"])
def test_script_integrity_rows_decode_as_haskell(row: dict) -> None:
    """M7.1.10a's oracle table: ``decode_conway_tx`` gives each row's tx verdict."""
    ok, got = _verdict(bytes.fromhex(row["tx_cbor"]))
    assert ok == row["tx_ok"], (got, row.get("tx_error"))


def test_the_script_integrity_rows_are_reused() -> None:
    names = {r["name"] for r in INTEGRITY_ROWS}
    assert len(INTEGRITY_ROWS) == 43
    for name in (
        "empty_map",
        "datum_dup",
        "mixed_list_holding_map_entry",
        "mixed_list_and_map_keys",
    ):
        assert name in names


# --- 3. the mutants: each vibe-side check is a second layer since the repin -------------


def _skip_item(d: Any) -> None:
    d.skip_well_formed()


def _bytes_any_form(d: Any) -> bytes:
    """The mutant's ``decodeBytesDefOrIndef`` (the version-12 reading) at every version."""
    import cbor2

    return cbor2.loads(d.with_slice(lambda d: d.skip_well_formed())[1])


def _disagreements() -> list[str]:
    return [
        r["name"]
        for r in WITNESS + list(PROBES.values())
        if not any(x in r["name"] for x in DEEP) and _verdict(_raw(r))[0] != r["haskell"]["ok"]
    ]


def _raw(r: dict) -> bytes:
    return bytes.fromhex(r["cbor"])


@cache
def _baseline() -> tuple[str, ...]:
    return tuple(_disagreements())


def test_unmutated_agrees_on_every_shallow_row() -> None:
    """The baseline of the mutants: no disagreement outside the held-off deep rows and the
    pinned fork's own (the M7.1.11 strict xfails, which these checks do not touch).
    """
    held = {n for n in _baseline() if n in PROBES}
    assert not [n for n in _baseline() if n not in PROBES]
    assert all(not n.startswith(("native script", "wit ", "boot ")) for n in held)


@pytest.mark.parametrize(
    ("mutant", "row"),
    [
        ("witness vkeys skipped", "wit vkey key in chunks"),
        ("bootstrap witnesses skipped", "boot chain code in chunks"),
        (
            "indefinite script bytes taken",
            "script ref tag 24 around indefinite-length bytes, output ref",
        ),
        ("witness native scripts skipped", "native script mof int max + 1, witness key 1"),
        ("aux scripts skipped", "native script start negative, aux alonzo"),
        ("allegra aux scripts skipped", "native script mof bignum, aux allegra"),
        ("aux tag not checked", "aux metadata map under tag 28"),
        ("reference scripts skipped", "native script expire negative, output ref"),
        ("collateral return skipped", "native script mof int min - 1, collateral ref"),
        (
            "8-byte tag head skipped",
            "script ref tag 24 with an 8-byte head, script out of range, output ref",
        ),
    ],
)
def test_the_fork_now_refuses_these_too(
    mutant: str, row: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With vibe's check off, the repinned fork still refuses the row as Haskell does, so
    these checks are a second layer now; dropping them is the held cleanup row
    (milestones.md S1/S3/S5, VNODE-686). Fork main since pycardano PR #19 reads bytes
    definite below version 12; since PRs #21 and #22 (the repin onto 796d8a8) it
    refuses tag 28 around the auxiliary data and decodes ``NativeScript`` with
    Haskell's ``Int`` and ``Word64`` bounds, so the seven native-script and tag mutants
    that caught these rows before (wave K) catch nothing now.
    """
    _mutate(mutant, monkeypatch)
    assert row in {r["name"] for r in WITNESS + list(PROBES.values())}
    assert row not in set(_disagreements()) - set(_baseline())


def _mutate(mutant: str, monkeypatch: pytest.MonkeyPatch) -> None:
    fields = dict(conway_tx_wits._WIT_FIELDS)
    if mutant == "witness native scripts skipped":
        fields[1] = _skip_item
    elif mutant == "witness vkeys skipped":
        fields[0] = _skip_item
    elif mutant == "bootstrap witnesses skipped":
        fields[2] = _skip_item
    elif mutant == "aux scripts skipped":
        monkeypatch.setattr(conway_tx, "_check_aux_native_scripts", _skip_item)
    elif mutant == "allegra aux scripts skipped":
        real = conway_tx._check_aux_native_scripts

        def no_allegra(d: Any) -> None:
            if d.peek_token_type().name.startswith("LIST"):
                return _skip_item(d)
            return real(d)

        monkeypatch.setattr(conway_tx, "_check_aux_native_scripts", no_allegra)
    elif mutant == "aux tag not checked":
        from vibe.cardano.binary import decoder

        monkeypatch.setattr(decoder, "assert_tag", lambda d, tag: d.decode_tag())
    elif mutant == "reference scripts skipped":
        monkeypatch.setattr(conway_tx_out, "_check_script_bytes", lambda inner, version: None)
    elif mutant == "8-byte tag head skipped":
        from vibe.cardano.binary.decoding import TokenType

        monkeypatch.setattr(conway_tx_out, "_REF_TAG_TOKENS", (TokenType.TAG,))
    elif mutant == "indefinite script bytes taken":
        monkeypatch.setattr(conway_tx_out, "_decode_script_ref_bytes", _bytes_any_form)
    elif mutant == "collateral return skipped":
        monkeypatch.setattr(
            "vibe.cardano.ledger.eras.conway.tx_body._COLLATERAL_RETURN", -1, raising=True
        )
    monkeypatch.setattr(conway_tx_wits, "_WIT_FIELDS", fields)


# --- 4. a standalone output decodes its native reference script too ----------------------


def test_a_standalone_output_checks_its_reference_script() -> None:
    """``decode_tx_out_bytes`` (UTxO entries, ``SizedTxOut``) refuses as the tx decoder does.

    Since the repin onto fork main 796d8a8 the fork's ``NativeScript`` refuses first, with
    its own text (``expected int``); Haskell's wraps it in ``Script: ...`` (text only, the
    held row "Text only, script references", VNODE-686).
    """
    from vibe.cardano.binary.decoding import DecoderErrorDeserialiseFailure

    bad = vectors._script_ref_out(vectors.native_script_cases()[1][1])  # mof int max + 1
    good = vectors._script_ref_out(vectors.native_script_cases()[0][1])  # mof int max
    conway_tx_out.decode_tx_out_bytes(good, 9)
    with pytest.raises(DecoderErrorDeserialiseFailure, match="expected int"):
        conway_tx_out.decode_tx_out_bytes(bad, 9, offset=100)


# --- 5. the preview Plutus transactions ---------------------------------------------------


def test_preview_plutus_witness_sets() -> None:
    """Every Plutus tx of the preview chunks 30380-30382: the witness set decodes with
    vibe's checks, the redeemer and datum spans are the fork's memoized bytes, and the
    body carries a ``script_data_hash`` (recomputed in
    :func:`test_preview_plutus_script_data_hash`).
    """
    seen = 0
    for raw in vectors._chunk_txs():
        wits = witness_script_data(tx_witness_set_bytes(raw, CONWAY), CONWAY)
        if wits.redeemers is None:
            continue
        tx = _decode(raw)
        ws = tx.tx.transaction_witness_set
        assert ws.redeemer._cbor_memo.raw == wits.redeemers  # type: ignore[attr-defined]
        if wits.datums is not None:
            assert ws.plutus_data._cbor_memo.raw == wits.datums  # type: ignore[attr-defined]
        assert tx.body.raw.script_integrity_hash is not None
        seen += 1
    assert seen == PREVIEW_PLUTUS_TXS


PREVIEW_PLUTUS_TXS = 184  # of the 418 Conway txs; none carries witness datums
PREVIEW_LEDGER_PV = (11, 0)  # epoch 1519's PParams protocol version
PREVIEW_HEADER_MAJORS = {11: 184}  # in 138 blocks; PV 10: none (the chunks are post-fork)
PREVIEW_LANGUAGE_SETS = {(1,): 69, (2,): 104, (1, 2): 11}  # Language: 1 = PlutusV2, 2 = V3
PREVIEW_NEEDS_UTXO = 113  # mismatches with no frozen UTxO (reference scripts, script inputs)
PREVIEW_NEEDS_V3_COST_MODEL = 115  # mismatches with PlutusV3's cost model dropped


# --- 6. the preview script_data_hash sweep (Haskell's pparams and UTxO, frozen) -----------


@cache
def _sweep() -> tuple[Any, list[sweep_tool.SweepRow]]:
    pp = sweep_tool.frozen_pparams()
    return pp, sweep_tool.sweep(sweep_tool.frozen_utxo(), pp)


def test_preview_plutus_script_data_hash() -> None:
    """Every Plutus tx of the preview chunks 30380-30382 carries the ``script_data_hash``
    vibe's ``mk_script_integrity_tx`` computes, and ``checkScriptIntegrityHash`` passes.

    The languages are ``st_ann_tx_fields``' (the needed scripts, the reference scripts of
    the frozen UTxO among them), the cost models and protocol version epoch 1519's
    ``PParams`` as the 11.2.4 oracle encoded them. Haskell accepted every one in a block.
    """
    pp, rows = _sweep()
    assert (pp.cpp_protocol_version.major, pp.cpp_protocol_version.minor) == PREVIEW_LEDGER_PV
    assert len(rows) == PREVIEW_PLUTUS_TXS
    bad = [(r.txid, r.supplied, r.computed) for r in rows if r.supplied != r.computed]
    assert bad == []
    assert all(r.failures == () for r in rows)
    majors: dict[int, int] = {}
    for r in rows:
        majors[r.tx.header_pv[0]] = majors.get(r.tx.header_pv[0], 0) + 1
    assert majors == PREVIEW_HEADER_MAJORS  # no PV 10 header: the chunks are post-fork


def test_preview_sweep_languages() -> None:
    """The language sets the sweep binds, so a change in ``st_ann_tx_fields`` shows here."""
    _, rows = _sweep()
    counts: dict[tuple[int, ...], int] = {}
    for r in rows:
        counts[r.languages] = counts.get(r.languages, 0) + 1
    assert counts == PREVIEW_LANGUAGE_SETS


def test_preview_sweep_needs_the_frozen_utxo() -> None:
    """Mutant: without the frozen outputs the reference scripts' languages are lost and
    the hash no longer matches, so the sweep depends on Haskell's UTxO.
    """
    pp = sweep_tool.frozen_pparams()
    rows = sweep_tool.sweep({}, pp)
    assert sum(r.supplied != r.computed for r in rows) == PREVIEW_NEEDS_UTXO


def test_preview_sweep_needs_the_frozen_cost_models() -> None:
    """Mutant: without PlutusV3's cost model the language views change and every
    transaction that runs a V3 script disagrees, so the sweep depends on Haskell's pparams.
    """
    import dataclasses
    from types import MappingProxyType

    from vibe.cardano.ledger.core.plutus.language import Language

    pp = sweep_tool.frozen_pparams()
    cm = pp.cpp_cost_models
    valid = {k: v for k, v in cm.valid.items() if k != Language.PlutusV3}
    pp = dataclasses.replace(
        pp, cpp_cost_models=dataclasses.replace(cm, valid=MappingProxyType(valid))
    )
    rows = sweep_tool.sweep(sweep_tool.frozen_utxo(), pp)
    assert sum(r.supplied != r.computed for r in rows) == PREVIEW_NEEDS_V3_COST_MODEL


def test_preview_sweep_vectors_are_consistent() -> None:
    """``summary.json`` names what was frozen: one row per input the chunks do not create."""
    summary = json.loads((sweep_tool.VECTORS / "summary.json").read_text())
    pp_raw = (sweep_tool.VECTORS / "pparams.cbor").read_bytes()
    assert summary["pparams_snapshot"]["pparams_sha256"] == hashlib.sha256(pp_raw).hexdigest()
    assert summary["utxo_snapshot"]["utxo_sha256"] == summary["utxo_snapshot"]["vibe_utxo_sha256"]
    assert summary["plutus_txs"] == PREVIEW_PLUTUS_TXS
    wanted, plutus = sweep_tool.wanted_inputs(sweep_tool.chunk_txs())
    assert plutus == PREVIEW_PLUTUS_TXS
    assert set(sweep_tool.frozen_utxo()) == wanted
    assert summary["frozen_tx_outs"] == len(wanted)


@pytest.mark.oracle  # the preview ledger snapshot is outside the repository (m7.0.15)
@pytest.mark.slow
def test_preview_sweep_utxo_is_the_snapshots() -> None:
    """Live: the frozen outputs are the db-analyser snapshot's, and the whole decoded UTxO
    hashes to the oracle's ``utxo_sha256``. ``VIBE_PREVIEW_SDH_UTXO_SNAPSHOT`` names the
    snapshot directory (``<slot>_db-analyser``) of ``summary.json``.
    """
    import os

    path = os.environ.get("VIBE_PREVIEW_SDH_UTXO_SNAPSHOT")
    if not path:
        pytest.skip("VIBE_PREVIEW_SDH_UTXO_SNAPSHOT is unset (VNODE-715: the preview snapshot)")
    snap = Path(path)
    summary = json.loads((sweep_tool.VECTORS / "summary.json").read_text())["utxo_snapshot"]
    assert snap.name == summary["name"]
    utxo = sweep_tool.read_snapshot_utxo(snap)
    keys = sorted(utxo, key=lambda t: (bytes(t.transaction_id), t.index))
    assert len(keys) == summary["utxo_size"]
    assert (
        sweep_tool.utxo_digest(((k, utxo[k]) for k in keys), len(keys)) == summary["utxo_sha256"]
    )
    assert all(utxo[k] == v for k, v in sweep_tool.frozen_utxo().items())
