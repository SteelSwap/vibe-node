"""Shelley to Babbage transactions decode as the 11.2.4 node decodes them (m7.1.15a).

The decoders under test are the era modules' ``decode_<era>_era_tx``
(``eras/{shelley,allegra,mary,alonzo,babbage}/tx.py``), the same decoders registered in
the ``GenTx`` registry (``serialization/gentx.py``, indices 1-5) and as the eras' block
``TxPartDecoders`` (``eras/block.py``). Each one is the pycardano fork's part decoders at
the era's ``eraProtVerLow`` (design D-I1), with the era's own rules where the fork's
shared, version-gated decoders allow more (``EraTxRules``).

Evidence:

* ``golden/pre_conway_tx.oracle.jsonl`` (``python -m vibe.tools.oracle.pre_conway_tx_vectors``,
  ``--check`` compares): per era, the probes and 1000 seeded mutations (drawn by
  ``random.Random`` from a fixed seed, so a fresh process draws the frozen corpus), each
  asked of the pinned oracle as ``tx`` at ``eraProtVerLow`` and as ``gentx``; the two Alonzo
  transactions of the preview chunks 00000-00001;
* ``golden/pre_conway_apply_tx.oracle.jsonl``: ``matchTx`` end to end, Babbage ``GenTx``s
  applied to the Conway devnet ledger (2398 rows);
* the pycardano fork's frozen pre-Conway verdicts (``conway_tx_vectors.FORK_VECTORS``);
* the preview fixture's Alonzo blocks through the strict block codec;
* the preview history (M7.1.15's full-history gate, VNODE-561): the Alonzo and Babbage
  rows of ``tests/conformance/vectors/serialization/preview-history/summary.json``
  (every block, transaction and output of those eras walked by
  :mod:`vibe.tools.oracle.preview_history`, against db-analyser 11.2.4) and the
  ``preview-history`` group, ``pre_conway_tx.oracle.jsonl`` there: the pre-Conway rows
  of the history's oracle sample asked as ``tx`` and ``gentx``.

An accepted row must give Haskell's TxId, its re-encoding and ``sizeTxF``. A refused row
must be refused; the offset and text are the fork's (held off, text only). Genesis
delegation and MIR certificates and protocol-parameter updates are the fork's decoders
since the repin onto its main (pycardano PR #18, M7.1.4e). The rows the pinned fork
still gets wrong (VNODE-686) are strict xfails in
``tests/conformance/divergences/serialization.toml``.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
from collections.abc import Callable, Iterator
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import MIN_VERSION, DecoderError, Version
from vibe.cardano.ledger.eras import block as lb
from vibe.cardano.ledger.eras.allegra import tx as allegra_tx
from vibe.cardano.ledger.eras.alonzo import tx as alonzo_tx
from vibe.cardano.ledger.eras.babbage import tx as babbage_tx
from vibe.cardano.ledger.eras.mary import tx as mary_tx
from vibe.cardano.ledger.eras.shelley import tx as shelley_tx
from vibe.cardano.ledger.eras.shelley.tx import EraTxRules, era_tx_part_decoders
from vibe.cardano.serialization import cardano_block as cb
from vibe.cardano.serialization import gentx as gt
from vibe.tools.conformance.divergences import PendingEvidence
from vibe.tools.oracle import conway_tx_vectors as conway_vectors
from vibe.tools.oracle import pre_conway_tx_vectors as vectors
from vibe.tools.oracle.certs_governance_vectors import arr, bstr, cmap, tag, uint
from vibe.tools.testing import lazy_jsonl
from vibe.tools.testing.lazy_jsonl import RowRef

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

GOLDEN = Path(__file__).resolve().parent / "golden"
META = json.loads((GOLDEN / "pre_conway_tx.oracle.meta.json").read_text())
ROWS_FILE = GOLDEN / "pre_conway_tx.oracle.jsonl"
APPLY_FILE = GOLDEN / "pre_conway_apply_tx.oracle.jsonl"
#: The rows as parametrize values: a :class:`RowRef` per line with the fields the ids
#: read (:mod:`vibe.tools.testing.lazy_jsonl`). Each parametrized test parses its own
#: line (the ``row`` fixture), so no xdist worker keeps the decoded files for the session.
ROW_REFS = lazy_jsonl.index(ROWS_FILE, ("era", "group", "name", "case"))
APPLY_REFS = lazy_jsonl.index(APPLY_FILE, ("n", "name"))
#: The amd64 e7 build (its decode op is e4's), which wrote the M7.1.15 re-freeze.
PINNED_IMAGE = "sha256:b6c7702c35b4dc253ff974958ed79f6a4be684693264bb46e2522add2fc8c173"
#: The arm64 e4 build, which wrote the preview history's pre-Conway sample (wave R).
HISTORY_PINNED_IMAGE = "sha256:0d75268a21b0d6b1be8c1976c1e2716e454c3d78e5931f2dcd16845bba9ab30f"
ERAS = ("shelley", "allegra", "mary", "alonzo", "babbage")
RULES: dict[str, EraTxRules] = {
    "shelley": shelley_tx.SHELLEY,
    "allegra": allegra_tx.ALLEGRA,
    "mary": mary_tx.MARY,
    "alonzo": alonzo_tx.ALONZO,
    "babbage": babbage_tx.BABBAGE,
}
FLAGGED = frozenset({"alonzo", "babbage"})
#: The oracle op ``apply_tx`` takes Babbage, Conway and Dijkstra transactions only.
APPLY_TX_OP_CARD = "VNODE-721"


@cache
def _rows() -> list[dict]:
    """Every row, for the tests that read the whole file (dropped at the module's end)."""
    return [json.loads(x) for x in ROWS_FILE.read_text().splitlines() if x]


@cache
def _apply_rows() -> list[dict]:
    """Every ``apply_tx`` row, for the tests that read the whole file."""
    return [json.loads(x) for x in APPLY_FILE.read_text().splitlines() if x]


@pytest.fixture(autouse=True, scope="module")
def _release_rows() -> Iterator[None]:
    """The whole files are kept while the module runs and released after it."""
    yield
    _rows.cache_clear()
    _apply_rows.cache_clear()


@pytest.fixture
def row(request: pytest.FixtureRequest) -> dict:
    """The parametrized row: a fresh parse of its line, for this test alone."""
    ref: RowRef = request.param
    return ref.load()


def _row_id(r: RowRef) -> str:
    return f"{r['era']}:{r['name'] if r['group'] != 'mutation' else 'case' + str(r['case'])}"


def _decoder(era: str, rules: EraTxRules | None = None) -> Callable[[Any], Any]:
    rules = rules or RULES[era]
    if era in FLAGGED:
        return lambda d: alonzo_tx.decode_alonzo_tx(rules, d)
    return lambda d: shelley_tx.decode_shelley_tx(rules, d)


def _decode(era: str, raw: bytes, rules: EraTxRules | None = None) -> Any:
    version = (rules or RULES[era]).version
    return decode_full(version, "Tx", _decoder(era, rules), raw)


def _verdict(era: str, raw: bytes, rules: EraTxRules | None = None) -> tuple[bool, Any]:
    try:
        return True, _decode(era, raw, rules)
    except DecoderError as e:
        return False, e
    except RecursionError as e:  # the fork's deep-data defect (VNODE-686)
        return False, e


def _b2b(raw: bytes) -> str:
    return hashlib.blake2b(raw, digest_size=32).hexdigest()


def _check_tx(era: str, raw: bytes, want: dict) -> None:
    ok, got = _verdict(era, raw)
    if ok != want["ok"]:
        raise AssertionError(
            f"vibe refuses, Haskell accepts: {got}"
            if want["ok"]
            else f"vibe accepts, Haskell refuses: {want['error']}"
        )
    if not ok:
        return
    reencode = got.to_cbor()
    have = {
        "txid": got.tx_id().hex(),
        "reencode": (len(reencode), _b2b(reencode)),
        # ``toCBORForSizeComputation``: Alonzo and Babbage drop the flag byte.
        "size": got.size(),
    }
    expected = {
        "txid": want["txid"],
        "reencode": (want["reencode_len"], want["reencode_blake2b"]),
        "size": want["reencode_len"] - (1 if era in FLAGGED else 0),
    }
    if have != expected:
        diff = {k: (have[k], expected[k]) for k in have if have[k] != expected[k]}
        raise AssertionError(f"differs from Haskell (vibe, haskell): {diff}")


def _check_gentx(era: str, raw: bytes, want: dict) -> None:
    try:
        g = decode_full(MIN_VERSION, "GenTx", gt.decode_gentx, vectors.gentx_of(era, raw))
        ok = True
    except DecoderError as e:
        ok, g = False, e
    except RecursionError as e:
        ok, g = False, e
    if ok != want["ok"]:
        raise AssertionError(
            f"vibe refuses, Haskell accepts: {g}"
            if want["ok"]
            else f"vibe accepts, Haskell refuses: {want['error']}"
        )
    if ok:
        assert (g.era_index, bytes(g.tx_id).hex()) == (want["era_index"], want["txid"])
        # ``toCBOR`` of the GenTx writes the era transaction Haskell re-encodes.
        assert gt.encode_gentx_payload(g)[:1] == b"\xd8"


@cache
def _bases() -> dict[str, list[tuple[str, bytes]]]:
    bases = {era: vectors.mutation_bases(era) for era in ERAS}
    assert {e: [[n, _b2b(r)] for n, r in b] for e, b in bases.items()} == META["mutation_bases"]
    return bases


def _raw(r: dict) -> bytes:
    return vectors.row_bytes(r, _bases() if r["group"] == "mutation" else {})


# --- 1. the frozen rows -----------------------------------------------------------------


def test_the_vectors_are_the_pinned_oracles() -> None:
    assert META["oracle"]["image_id"] == PINNED_IMAGE
    assert META["oracle"]["target"] == "cardano-node 11.2.4"
    rows = _rows()
    assert len(rows) == len(ROW_REFS) == META["rows"]  # the parametrized refs are every row
    assert [r["case"] for r in rows] == list(range(len(rows)))
    for era in ERAS:
        per = META["per_era"][era]
        mine = [r for r in rows if r["era"] == era]
        assert len(mine) == per["rows"] >= 1000
        assert per["mutations"] == vectors.MUTATIONS
        assert {r["version"] for r in mine} == {int(RULES[era].version)}
        assert 100 < per["accepted"] < per["rows"] - 100, (era, per)
    assert META["apply_tx"]["rows"] == len(_apply_rows()) == len(APPLY_REFS) == 2398


def test_the_frozen_probes_are_the_generators() -> None:
    """The probes are what the generator builds today (mutations are read from patches)."""
    for era in ERAS:
        probes = [
            (r["name"], r["cbor"]) for r in _rows() if r["era"] == era and r["group"] == "probe"
        ]
        assert probes == [(n, raw.hex()) for n, raw in vectors.probe_cases(era)]
        assert len({n for n, _ in probes}) == len(probes)


def test_the_frozen_mutations_are_the_generators() -> None:
    """The mutation rows are the draw the generator makes today, in this process.

    ``mutations`` is ``random.Random`` from the era's fixed seed (M7.1.15): its corpus does
    not depend on what else is loaded, unlike the Hypothesis draw it replaced, which mixed
    in constants from the loaded local modules. So the frozen names, bases and patches
    are checked here, not only by ``pre_conway_tx_vectors --check`` against the oracle.
    """
    for era in ERAS:
        bases = _bases()[era]
        frozen = [
            (r["name"], r["base"], r["patch"])
            for r in _rows()
            if r["era"] == era and r["group"] == "mutation"
        ]
        drawn = [
            (n, b, conway_vectors.patch_of(bases[b][1], raw))
            for n, b, raw in vectors.mutations(era, bases)
        ]
        assert frozen == drawn, era


@pytest.mark.oracle
def test_frozen_vectors_are_the_live_oracles() -> None:
    """The live pinned oracle still gives every frozen answer (skips without the image)."""
    from vibe.tools.oracle.ledger import (
        DEFAULT_IMAGE,
        SubprocessLedgerOracle,
        image_available,
        image_id,
        is_pinned,
    )

    if not image_available(DEFAULT_IMAGE) or not is_pinned(image_id(DEFAULT_IMAGE)):
        pytest.skip(f"pinned ledger oracle image {DEFAULT_IMAGE} is not available")
    rows = _rows()
    with SubprocessLedgerOracle(mounts=[str(vectors.FIXTURE.resolve())]) as oracle:
        answers = [vectors.ask(oracle, r["era"], _raw(r)) for r in rows]
        apply_rows = vectors.run_apply(oracle)
    assert answers == [r["haskell"] for r in rows]
    assert apply_rows == _apply_rows()


def test_the_probes_cover_the_brief() -> None:
    """The era-defining probes are there, with Haskell's verdicts."""
    verdict = {
        (r["era"], r["name"]): r["haskell"]["tx"]["ok"] for r in _rows() if r["group"] == "probe"
    }
    expect = {
        ("shelley", "base"): True,
        ("shelley", "missing ttl"): False,
        ("allegra", "missing ttl"): True,
        ("shelley", "4-element tx, flag true"): False,
        ("mary", "4-element tx, flag true"): False,
        ("alonzo", "3-element tx"): True,
        ("babbage", "4-element tx, flag true"): True,
        ("shelley", "body key 9"): False,
        ("allegra", "body key 9 null"): True,
        ("mary", "body key 9 null"): False,
        ("shelley", "output multi-asset value"): False,
        ("allegra", "output multi-asset value"): False,
        ("mary", "output multi-asset value"): True,
        ("shelley", "aux list form with a timelock"): False,
        ("allegra", "aux list form with a timelock"): True,
        ("mary", "body key 11"): False,
        ("alonzo", "body key 11"): True,
        ("alonzo", "body key 16"): False,
        ("babbage", "body key 16"): True,
        ("babbage", "body key 19"): False,
        ("alonzo", "plutus v2 script (6)"): False,
        ("babbage", "plutus v2 script (6)"): True,
        ("babbage", "plutus v3 script (7)"): False,
        ("babbage", "witness key 7 empty"): True,
    }
    missing = [k for k in expect if k not in verdict]
    assert not missing, missing
    assert {k: verdict[k] for k in expect} == expect


PROBE_ROWS = [r for r in ROW_REFS if r["group"] != "mutation"]
MUTATION_ROWS = [r for r in ROW_REFS if r["group"] == "mutation"]


@pytest.mark.parametrize("row", PROBE_ROWS, ids=_row_id, indirect=True)
def test_probe_tx_verdict_is_haskells(row: dict) -> None:
    _check_tx(row["era"], bytes.fromhex(row["cbor"]), row["haskell"]["tx"])


@pytest.mark.parametrize("row", PROBE_ROWS, ids=_row_id, indirect=True)
def test_probe_gentx_verdict_is_haskells(row: dict) -> None:
    _check_gentx(row["era"], bytes.fromhex(row["cbor"]), row["haskell"]["gentx"])


@pytest.mark.parametrize("row", MUTATION_ROWS, ids=_row_id, indirect=True)
def test_mutation_verdict_is_haskells(row: dict) -> None:
    """1000 seeded mutations per era, as ``tx`` and as ``gentx``."""
    raw = _raw(row)
    _check_tx(row["era"], raw, row["haskell"]["tx"])
    _check_gentx(row["era"], raw, row["haskell"]["gentx"])


def test_the_mutation_corpus_has_both_verdicts() -> None:
    for era in ERAS:
        mine = [r for r in _rows() if r["group"] == "mutation" and r["era"] == era]
        accepted = sum(r["haskell"]["tx"]["ok"] for r in mine)
        assert 50 < accepted < 900, (era, accepted)
        assert {r["base"] for r in mine} == set(range(len(_bases()[era])))


#: The state codecs whose CBOR ``TxOut`` is the era's transaction-body output (M7.1.15).
_STATE_TX_OUT_ERAS = ("shelley", "allegra", "mary", "alonzo")
#: What the corpus walk below reached at the freeze: outputs of accepted rows, and refused
#: rows whose Haskell failure lies inside one output of body key 1.
STATE_TX_OUT_COUNTS = {"accepted_outputs": 2909, "refused_inside_an_output": 58}


def _key1_outputs(raw: bytes) -> list[tuple[int, int]]:
    """``(start, end)`` of each well-formed output of body key 1, or ``[]``."""
    from vibe.cardano.testing.tx_walk import _items, _pairs, _skip, _uint

    try:
        parts, _ = _items(raw, 0)
        for k, v in _pairs(raw, parts[0]):
            if raw[k] >> 5 == 0 and _uint(raw, k) == 1:
                outs, _ = _items(raw, v)
                return [(o, _skip(raw, o)) for o in outs]
    except AssertionError, IndexError, ValueError:
        pass
    return []


def _state_tx_out(era: str, item: bytes) -> Any:
    """``item`` as a UTxO value of the era's ledger state (``decShareCBOR``)."""
    from vibe.cardano.ledger.core.tx_out import TxOutEra
    from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec

    tx_out_era = TxOutEra(int(RULES[era].version))
    return decode_full(
        RULES[era].version, "TxOut", lambda d: nes_codec.dec_share_tx_out(d, tx_out_era), item
    )


def test_the_state_tx_out_decoder_is_the_body_outputs() -> None:
    """A CBOR ``TxOut`` in a pre-Babbage ledger state is the era's body output (M7.1.15).

    ``decShareCBOR`` of ``ShelleyTxOut`` (Shelley/TxOut.hs:165-177) and of ``AlonzoTxOut``
    (Alonzo/TxOut.hs:415-424) fall back to ``decCBOR``, the decoder the era's body runs on
    key 1 (Shelley/TxBody.hs:196, Allegra/TxBody.hs:200, Alonzo/TxBody.hs:474) at the
    same version. Over the frozen Shelley to Alonzo rows: every output of a transaction
    Haskell accepts decodes in ``ledger_state_codec.dec_share_tx_out`` to the output the
    transaction decoder gives (``tx_out_from_wire``), and an output inside which
    Haskell's decoder failed is refused there too.
    """
    from vibe.cardano.ledger.core.tx_out import TxOutEra, tx_out_from_wire

    counts = dict.fromkeys(STATE_TX_OUT_COUNTS, 0)
    bases = _bases()
    for r in _rows():
        if r["era"] not in _STATE_TX_OUT_ERAS:
            continue
        raw = vectors.row_bytes(r, bases if r["group"] == "mutation" else {})
        spans = _key1_outputs(raw)
        want = r["haskell"]["tx"]
        tx_out_era = TxOutEra(int(RULES[r["era"]].version))
        if want["ok"]:
            tx = _decode(r["era"], raw)
            wire = list(tx.body.tx_body.outputs)
            assert len(wire) == len(spans), r["case"]
            for (a, b), out in zip(spans, wire, strict=True):
                assert _state_tx_out(r["era"], raw[a:b]) == tx_out_from_wire(out, tx_out_era)
                counts["accepted_outputs"] += 1
            continue
        offset = want.get("offset")
        if offset is None:
            continue
        inside = [(a, b) for a, b in spans if a < offset < b]
        if not inside:
            continue
        ((a, b),) = inside
        with pytest.raises(DecoderError):
            _state_tx_out(r["era"], raw[a:b])
        counts["refused_inside_an_output"] += 1
    assert counts == STATE_TX_OUT_COUNTS, counts


def test_the_fork_verdicts_agree() -> None:
    """The pycardano fork's frozen 11.2.4 pre-Conway verdicts: all 1207 agree.

    177 rows to the fork's PR #16 (8 of them, genesis delegation and MIR certificates
    at Babbage, had no verdict before the repin); PRs #18 and #19 (M7.1.4e, M7.1.4d)
    added 1030, the pre-Conway certificates and update proposals at every era's
    version among them.
    """
    rows = json.loads(conway_vectors.FORK_VECTORS.read_text())["vectors"]
    by_version = {
        2: "shelley",
        3: "allegra",
        4: "mary",
        5: "alonzo",
        6: "alonzo",
        7: "babbage",
        8: "babbage",
    }
    seen = {"accepted": 0, "refused": 0}
    for v in rows:
        pv = v.get("protocol_version", 10)
        if pv >= 9:
            continue
        era = by_version[pv]
        try:
            t = decode_full(Version(pv), "Tx", _decoder(era), bytes.fromhex(v["cbor"]))
            ok = True
        except DecoderError:
            ok = False
        assert ok == (v["haskell_ok"] in (True, "True")), v["name"]
        if ok:
            assert t.tx_id().hex() == v["haskell_txid"], v["name"]
        seen["accepted" if ok else "refused"] += 1
    assert seen == {"accepted": 536, "refused": 671}, seen


#: The fork's pre-Conway rows by what they carry (their names, M7.1.4e's stages).
_FORK_KINDS: dict[str, Callable[[str], bool]] = {
    "update": lambda n: "update" in n or "pparam" in n,
    "mir": lambda n: "mir" in n,
    "genesis": lambda n: "genesis" in n,
}
_FORK_ERAS = {
    2: "shelley",
    3: "allegra",
    4: "mary",
    5: "alonzo",
    6: "alonzo",
    7: "babbage",
    8: "babbage",
}


@pytest.mark.parametrize(
    ("kind", "version", "wrong"),
    [
        ("update", 2, 4),  # Shelley's proposals at Mary's version (decodeProtVer's bound)
        ("update", 4, 5),  # Mary's at Alonzo's (Alonzo's eraPParams)
        ("update", 6, 7),  # Alonzo's at Babbage's (Babbage's eraPParams)
        ("update", 7, 5),  # Babbage's at Alonzo's
        ("update", 8, 9),  # Conway: key 6 is an unknown body key
        ("mir", 2, 9),  # Conway: tags 5 and 6 are refused
        ("genesis", 7, 9),
    ],
)
def test_the_era_version_gates_its_update_and_certificates(
    kind: str, version: int, wrong: int
) -> None:
    """Mutation check of M7.1.4e's decoders through the era decoders: each ``PParamsUpdate``
    is the era's own ``eraPParams`` table (``Shelley/PParams.hs``, ``Alonzo/PParams.hs``,
    ``Babbage/PParams.hs``) and Conway refuses key 6 and tags 5 and 6, all chosen by the
    decoding version. Decoding the fork's frozen rows at another era's version gets
    some of Haskell's verdicts wrong (at their own version all agree, above).
    """
    rules = dataclasses.replace(RULES[_FORK_ERAS[version]], version=Version(wrong))
    rows = json.loads(conway_vectors.FORK_VECTORS.read_text())["vectors"]
    rows = [
        v
        for v in rows
        if v.get("protocol_version", 10) == version and _FORK_KINDS[kind](v["name"].lower())
    ]
    assert rows
    wrong_verdicts = sum(
        _verdict(_FORK_ERAS[version], bytes.fromhex(v["cbor"]), rules)[0]
        != (v["haskell_ok"] in (True, "True"))
        for v in rows
    )
    assert wrong_verdicts > 0, (kind, version, wrong)


# --- 2. each era rule is load-bearing --------------------------------------------------


def _probe_rows(era: str) -> list[dict]:
    return [r for r in _rows() if r["era"] == era and r["group"] == "probe"]


def _disagreements(era: str, rules: EraTxRules) -> int:
    n = 0
    for r in _probe_rows(era):
        ok, _ = _verdict(era, bytes.fromhex(r["cbor"]), rules)
        n += ok != r["haskell"]["tx"]["ok"]
    return n


def _base_disagreements(era: str) -> int:
    return _disagreements(era, RULES[era])


MUTANTS: list[tuple[str, str, dict]] = [
    ("shelley", "ttl not required", {"required": shelley_tx.SHELLEY.required[:3]}),
    ("shelley", "Mary's body keys", {"body_keys": frozenset(range(10))}),
    ("shelley", "multi-asset outputs", {"coin_only": False}),
    ("shelley", "Allegra's aux forms", {"aux_forms": allegra_tx.ALLEGRA_AUX_FORMS}),
    ("allegra", "ttl required", {"required": shelley_tx.SHELLEY.required}),
    ("allegra", "key 9 a multi-asset", {"unit_mint": False}),
    ("allegra", "multi-asset outputs", {"coin_only": False}),
    ("allegra", "Shelley's aux forms", {"aux_forms": shelley_tx.SHELLEY.aux_forms}),
    ("mary", "key 9 unit", {"unit_mint": True}),
    ("mary", "Alonzo's body keys", {"body_keys": alonzo_tx.ALONZO.body_keys}),
    ("mary", "Alonzo's witness keys", {"wits_keys": alonzo_tx.ALONZO.wits_keys}),
    ("alonzo", "Babbage's body keys", {"body_keys": babbage_tx.BABBAGE.body_keys}),
    ("alonzo", "Mary's witness keys", {"wits_keys": mary_tx.MARY.wits_keys}),
    ("alonzo", "PlutusV2 witnesses", {"unsupported_plutus_wits": ((7, "PlutusV3"),)}),
    ("alonzo", "version 7", {"version": Version(7)}),
    ("babbage", "Alonzo's body keys", {"body_keys": alonzo_tx.ALONZO.body_keys}),
    ("babbage", "PlutusV3 witnesses", {"unsupported_plutus_wits": ()}),
    ("babbage", "version 9", {"version": Version(9)}),
]


@pytest.mark.parametrize(
    ("era", "name", "change"), MUTANTS, ids=lambda x: x if isinstance(x, str) else ""
)
def test_an_era_rule_mutant_disagrees_with_haskell(era: str, name: str, change: dict) -> None:
    """Change one of the era's rules and some frozen probe gets the wrong verdict."""
    mutant = dataclasses.replace(RULES[era], **change)
    assert _disagreements(era, mutant) > _base_disagreements(era), name


def test_a_plutus_guard_mutant_disagrees_with_haskell(monkeypatch: pytest.MonkeyPatch) -> None:
    """``guardPlutus`` (Alonzo TxAuxData.hs:261-300): with no version check, Babbage takes a
    PlutusV3 script in tag-259 auxiliary data, which Haskell refuses.
    """
    before = _base_disagreements("babbage")
    monkeypatch.setattr(shelley_tx, "AUX_PLUTUS_KEYS", {})
    assert _disagreements("babbage", RULES["babbage"]) > before


def test_the_transaction_writes_haskells_bytes() -> None:
    """``toCBORForMempoolSubmission`` writes four items, the flag included; ``sizeTxF`` drops
    the flag; the TxId hashes the body's own bytes, never a re-encoding.
    """
    golden = vectors._gentx_tx("alonzo")
    tx = _decode("alonzo", golden)
    assert tx.to_cbor() == golden
    assert tx.size() == len(golden) - 1
    three = vectors._three(golden)
    tx3 = _decode("alonzo", three)
    assert tx3.to_cbor() == golden  # the flag (True) is written back
    assert tx3.tx_id() == tx.tx_id()
    body = tx.body.original_bytes()
    assert tx.tx_id().hex() == hashlib.blake2b(body, digest_size=32).hexdigest()
    shelley = vectors._gentx_tx("shelley")
    stx = _decode("shelley", shelley)
    assert stx.to_cbor() == shelley
    assert stx.size() == len(shelley)


# --- 3. the GenTx registry and the block-side parts -----------------------------------


def test_the_gentx_registry_has_every_shelley_based_era() -> None:
    for index, era in enumerate(ERAS, start=1):
        raw = vectors._gentx_tx(era)
        g = decode_full(MIN_VERSION, "GenTx", gt.decode_gentx, vectors.gentx_of(era, raw))
        assert g.era_index == index
        assert gt.encode_gentx(g) == vectors.gentx_of(era, raw)
        assert bytes(g.tx_id) == _decode(era, raw).tx_id()


def test_the_block_tx_parts_are_the_era_decoders() -> None:
    """Shelley to Babbage are registered at import; Conway's (m7.1.12b) by ``register_block_decoders``."""
    for era, rules in RULES.items():
        parts = lb._TX_PARTS[rules.era]
        assert parts is not lb._DEFAULT_TX_PARTS[rules.era], era
        raw = vectors._gentx_tx(era)
        tx = _decode(era, raw)
        body = decode_full(rules.version, "TxBody", parts.body, tx.body.original_bytes())
        assert body.tx_id() == tx.tx_id()
        with pytest.raises(ValueError, match="already registered"):
            lb.register_tx_part_decoders(rules.era, era_tx_part_decoders(rules))
    from importlib import import_module

    lb.register_block_decoders()
    assert lb._TX_PARTS["Conway"] is import_module(lb._TX_PARTS_MODULE["Conway"]).TX_PARTS


@pytest.fixture(scope="module")
def preview_blocks() -> list[tuple[bytes, Any]]:
    """The Alonzo blocks of the preview chunks 00000-00001, through the strict codec."""
    lb.register_block_decoders()
    out = []
    for chunk in vectors.ALONZO_CHUNKS:
        data = (vectors.IMMUTABLE / f"{chunk:05d}.chunk").read_bytes()
        sec = (vectors.IMMUTABLE / f"{chunk:05d}.secondary").read_bytes()
        offs = [int.from_bytes(sec[i : i + 8]) for i in range(0, len(sec), 56)] + [len(data)]
        for i in range(len(offs) - 1):
            raw = data[offs[i] : offs[i + 1]]
            blk, value = decode_full(Version(0), "CardanoBlock", cb.decode_disk_block_strict, raw)
            if blk.era_index == 5 - 1:  # Alonzo
                out.append((blk.raw, value))
    return out


def test_the_preview_alonzo_blocks_decode_with_haskells_txids(preview_blocks: list) -> None:
    """Every Alonzo block decodes with typed parts; the TxIds are the oracle's; integrity holds."""
    from vibe.cardano.consensus.shelley.block import mk_shelley_block
    from vibe.cardano.consensus.shelley.integrity import verify_block_integrity

    preview = [r for r in _rows() if r["group"] == "preview"]
    assert len(preview) == 2 and all(r["haskell"]["tx"]["ok"] for r in preview)
    assert len(preview_blocks) == 432
    txids = []
    for raw, value in preview_blocks:
        for t in value.block_body.txs():
            body = decode_full(
                alonzo_tx.ALONZO.version,
                "TxBody",
                lambda d: shelley_tx.decode_era_tx_body(alonzo_tx.ALONZO, d),
                t.body,
            )
            txids.append(body.tx_id().hex())
        assert verify_block_integrity(129600, mk_shelley_block(value))
    assert txids == [r["haskell"]["tx"]["txid"] for r in preview]
    for r in preview:
        _check_tx("alonzo", bytes.fromhex(r["cbor"]), r["haskell"]["tx"])


# --- 4. matchTx end to end ------------------------------------------------------------


@cache
def _apply_variants(n: int) -> dict[str, bytes]:
    vec = next(
        json.loads(x)
        for x in vectors.APPLY_TX.read_text().splitlines()
        if x and json.loads(x)["n"] == n
    )
    return dict(vectors.babbage_variants(bytes.fromhex(vec["cbor"])))


def _apply_raw(n: int, name: str) -> bytes:
    return _apply_variants(n)[name]


def test_the_apply_rows_rebuild() -> None:
    """Each ``apply_tx`` row's transaction is the generator's (the file keeps no bytes)."""
    apply_rows = _apply_rows()
    assert vectors.apply_row_bytes(apply_rows[0]) == _apply_raw(
        apply_rows[0]["n"], apply_rows[0]["name"]
    )
    assert all(r["name"] in _apply_variants(r["n"]) for r in apply_rows)


@pytest.mark.parametrize(
    "row", APPLY_REFS, ids=lambda r: f"babbage:{r['n']}:{r['name']}", indirect=True
)
def test_match_tx_is_haskells(row: dict) -> None:
    """A Babbage ``GenTx`` on the Conway ledger: Haskell's ``decode`` refusal iff vibe's
    Babbage decoder refuses; ``WrongEra`` iff ``rematch_gentx(tx, 6)`` (re-serialise, decode
    as Conway) is ``None``; otherwise the Conway rules ran on the same TxId.
    """
    h = row["haskell"]
    raw = _apply_raw(row["n"], row["name"])
    try:
        g = decode_full(MIN_VERSION, "GenTx", gt.decode_gentx, vectors.gentx_of("babbage", raw))
    except DecoderError:
        assert h["stage"] == "decode"
        return
    assert h["stage"] != "decode"
    matched = gt.rematch_gentx(g, 6)
    assert (matched is None) == h["wrong_era"]
    assert h["err_cbor"] or h["accepted"]
    if matched is not None:
        assert matched.era_index == 6 and matched.tx_id == g.tx_id
        if h["accepted"]:
            assert bytes(matched.tx_id).hex() == h["txid"]


@pytest.mark.parametrize("era", ["shelley", "allegra", "mary", "alonzo"])
def test_match_tx_other_eras_need_the_oracle_op(era: str) -> None:
    raise PendingEvidence(
        f"the ledger oracle's apply_tx takes no {era} GenTx (LedgerOracle/Ledger.hs decodeGenTx);"
        f" the op is {APPLY_TX_OP_CARD}'s"
    )


# --- 5. the preview history (M7.1.15's full-history gate, VNODE-561) -----------------

HISTORY_SUMMARY = json.loads((vectors.HISTORY_DIR / "summary.json").read_text())
PREVIEW_IMMUTABLE = os.environ.get("VIBE_PREVIEW_IMMUTABLE")
needs_preview_db = pytest.mark.skipif(
    not PREVIEW_IMMUTABLE,
    reason="VNODE-561 (m7.1.15 full-history gate): set VIBE_PREVIEW_IMMUTABLE to the "
    "immutable/ directory of the preview ImmutableDB the frozen summary was taken from "
    "(chunks 00000-30474, ImmutableDB tip slot 131,648,911, past the PV 11 hard fork)",
)
#: Preview hard-forks through Alonzo at epoch 0: its pre-Conway history is Alonzo and Babbage.
PREVIEW_PRE_CONWAY = ("Alonzo", "Babbage")


def _frozen_pre_conway_walk() -> dict:
    """The frozen summary's pre-Conway rows as :func:`walk` with ``tags`` would return them."""
    from vibe.tools.oracle import preview_history as ph

    v = HISTORY_SUMMARY["vibe"]
    eras = {e: v["eras"][e] for e in PREVIEW_PRE_CONWAY}
    blocks = sum(e["blocks"] for e in eras.values())
    checks = dict.fromkeys((*ph.PER_BLOCK_CHECKS, "link"), blocks)
    checks["tx"] = sum(e["txs"] for e in eras.values())
    checks["txout"] = v["checks"]["txout"]
    pv = {m: {"eras": e} for m, e in ph.pre_conway_by_major(v).items()}
    return {"eras": eras, "checks": checks, "link_breaks": [], "protocol_versions": pv}


def test_preview_pre_conway_rows_are_db_analysers() -> None:
    """Every Alonzo and Babbage block, transaction and output of the preview history.

    Offline: the frozen walk's rows equal db-analyser 11.2.4's on every counter and
    digest (blocks, slots, hashes, per-block tx count, ``sizeTxF`` sum, output count,
    header and block size), with no failure; every output and collateral return was
    checked against its slice (``txout``), and the output count is db-analyser's
    ``--count-tx-outputs`` (``outputsTxBodyL``, Block/Shelley.hs:52-61).
    """
    from vibe.tools.oracle import preview_history as ph

    v, h = HISTORY_SUMMARY["vibe"], HISTORY_SUMMARY["haskell"]
    pre = sorted(e for e in v["eras"] if e in ph.PRE_CONWAY_ERAS)
    assert pre == list(PREVIEW_PRE_CONWAY)
    assert ph.pre_conway_differences(_frozen_pre_conway_walk(), HISTORY_SUMMARY) == []
    alonzo, babbage = (v["eras"][e] for e in PREVIEW_PRE_CONWAY)
    assert alonzo["first_block_no"] == 0 and alonzo["first_slot"] == 0
    assert alonzo["last_block_no"] + 1 == babbage["first_block_no"]
    for era in PREVIEW_PRE_CONWAY:
        row, txo = v["eras"][era], v["eras"][era]["txouts"]
        for key in ph.COMPARED:
            assert row[key] == h["eras"][era][key], (era, key)
        assert row["decode_failures"] == 0 and row["failures"] == []
        assert txo["outputs"] == row["outputs"] == h["eras"][era]["outputs"]
        assert txo["array_form"] + txo["map_form"] == txo["outputs"] + txo["collateral_returns"]
        assert txo["datum_hashes"] + txo["inline_datums"] <= txo["array_form"] + txo["map_form"]
    # ``AlonzoTxOut`` is the array form only, and an Alonzo body has no collateral return.
    a = alonzo["txouts"]
    assert (a["map_form"], a["collateral_returns"], a["inline_datums"], a["ref_scripts"]) == (
        0,
        0,
        0,
        0,
    )
    # Babbage's outputs use every form: map and array, datum hashes, inline datums and
    # reference scripts.
    b = babbage["txouts"]
    assert min(b[k] for k in ph.TXOUT_COUNTS) > 0, b
    assert v["checks"]["txout"] == sum(
        v["eras"][e]["txouts"]["outputs"] + v["eras"][e]["txouts"]["collateral_returns"]
        for e in PREVIEW_PRE_CONWAY
    )


def test_preview_pre_conway_history_is_below_pv_11() -> None:
    """The PV 11 preview tail holds no pre-Conway block.

    Offline: in the frozen full walk (whose per-major rows equal db-analyser's rows
    bucketed by the walk's majors; db-analyser prints no protocol version), every
    Alonzo and Babbage block announces a major of at most 10, majors 11 and 12 are
    Conway only, the last Babbage block precedes the first major-11 block, and the first
    Conway chunk is 12920 (Conway's own tag from there to the tip, chunk 30474).
    """
    from vibe.tools.oracle import preview_history as ph

    v = HISTORY_SUMMARY["vibe"]
    by_major = ph.pre_conway_by_major(v)
    assert max(int(m) for m in by_major) <= 10
    for era in PREVIEW_PRE_CONWAY:
        assert sum(e.get(era, 0) for e in by_major.values()) == v["eras"][era]["blocks"], era
    for m in ("11", "12"):
        assert set(v["protocol_versions"][m]["eras"]) == {"Conway"}, m
    first_11 = v["protocol_versions"]["11"]
    assert first_11["first_slot"] == 109_853_590 and first_11["first_block_no"] == 4_200_964
    assert v["eras"]["Babbage"]["last_slot"] < first_11["first_slot"]
    assert HISTORY_SUMMARY["era_change_chunks"] == [60, 12920]
    assert HISTORY_SUMMARY["chunks"] == {"count": 30475, "first": 0, "last": 30474}


def test_preview_pre_conway_gate_catches_a_difference() -> None:
    """Mutation: one changed digest, counter, output row or check count is a difference."""
    import copy

    from vibe.tools.oracle import preview_history as ph

    for path in (
        ("eras", "Babbage", "txouts", "sha256"),
        ("eras", "Babbage", "txouts", "inline_datums"),
        ("eras", "Alonzo", "tuples_sha256"),
        ("eras", "Babbage", "txids_sha256"),
        ("eras", "Babbage", "outputs"),
        ("checks", "txout"),
        ("checks", "integrity"),
    ):
        walk = copy.deepcopy(_frozen_pre_conway_walk())
        d = walk
        for k in path[:-1]:
            d = d[k]
        d[path[-1]] = d[path[-1]] + 1 if isinstance(d[path[-1]], int) else "00" * 32
        assert ph.pre_conway_differences(walk, HISTORY_SUMMARY), path
    walk = copy.deepcopy(_frozen_pre_conway_walk())
    walk["eras"]["Babbage"]["failures"] = [{"kind": "txout"}]
    assert ph.pre_conway_differences(walk, HISTORY_SUMMARY)
    # A pre-Conway block under another major (here one in the PV 11 tail), a block of no
    # major, or a moved era change is a difference too.
    walk = copy.deepcopy(_frozen_pre_conway_walk())
    walk["protocol_versions"]["10"]["eras"]["Babbage"] -= 1
    walk["protocol_versions"]["11"] = {"eras": {"Babbage": 1}}
    assert ph.pre_conway_differences(walk, HISTORY_SUMMARY)
    # A block moved between two majors that both hold Babbage blocks (same majors, same
    # era totals) is one too.
    walk = copy.deepcopy(_frozen_pre_conway_walk())
    walk["protocol_versions"]["9"]["eras"]["Babbage"] -= 1
    walk["protocol_versions"]["10"]["eras"]["Babbage"] += 1
    assert ph.pre_conway_differences(walk, HISTORY_SUMMARY)
    walk = copy.deepcopy(_frozen_pre_conway_walk())
    walk["protocol_versions"]["unknown"] = {"decode_failures": 1}
    assert ph.pre_conway_differences(walk, HISTORY_SUMMARY)
    walk = _frozen_pre_conway_walk()
    assert ph.pre_conway_differences(walk, HISTORY_SUMMARY, [60, 12920]) == []
    assert ph.pre_conway_differences(walk, HISTORY_SUMMARY, [60, 12921])


@pytest.mark.parametrize(("changes", "rc"), [([60, 12920], 0), ([60, 12921], 1)])
def test_preview_pre_conway_cli_checks_the_era_changes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, changes: list[int], rc: int
) -> None:
    """``--pre-conway --check`` holds the DB's era-change chunks to the frozen ones.

    Offline: the walk and the DB are stubbed with the frozen pre-Conway rows, so only the
    era-change chunks the CLI finds decide its exit code; ``--check`` writes nothing.
    """
    from vibe.tools.oracle import preview_history as ph

    frozen = (vectors.HISTORY_DIR / "summary.json").read_bytes()
    monkeypatch.setattr(
        ph, "walk", lambda *a, **k: ({"vibe": _frozen_pre_conway_walk(), "timing": {}}, [])
    )
    monkeypatch.setattr(ph, "chunk_numbers", lambda immutable: [0, 30474])
    monkeypatch.setattr(ph, "era_change_chunks", lambda immutable, numbers: changes)
    assert ph._main_pre_conway(tmp_path, 1, True, lambda msg: None) == rc
    assert (vectors.HISTORY_DIR / "summary.json").read_bytes() == frozen


def _history_rows() -> list[dict]:
    """The frozen ``preview-history`` oracle rows, read by the tests that use them."""
    return [json.loads(x) for x in vectors.HISTORY_OUT.read_text().splitlines() if x]


def _history_row_problems(rows: list[dict], sample: list[dict]) -> list[str]:
    """What the frozen ``preview-history`` rows get wrong, offline (empty: nothing)."""
    out = []
    if [(r["id"], r["era"]) for r in rows] != [(r["id"], r["era"]) for r in sample]:
        out.append("the rows are not the sample's pre-Conway rows")
    for r, s in zip(rows, sample, strict=False):
        tx, g = r["haskell"]["tx"], r["haskell"]["gentx"]
        if r["version"] != int(RULES[r["era"]].version):
            out.append(f"{r['id']}: version {r['version']}")
        if not (tx["ok"] and g["ok"]):
            out.append(f"{r['id']}: Haskell refuses a transaction of a block it accepted")
            continue
        # The TxId is the sample's (vibe's and the oracle's), as tx and as GenTx; the
        # canonical re-encoding is the transaction's own bytes.
        if not (tx["txid"] == g["txid"] == s["txid"]):
            out.append(f"{r['id']}: TxId")
        if g["era_index"] != vectors.ERAS[r["era"]][1]:
            out.append(f"{r['id']}: era index {g['era_index']}")
        if (tx["reencode_len"], tx["reencode_blake2b"]) != (r["tx_len"], r["tx_blake2b"]):
            out.append(f"{r['id']}: re-encoding")
    return out


def test_preview_pre_conway_oracle_rows_are_vibes() -> None:
    """The pinned oracle's answers on every pre-Conway transaction of the history's sample.

    Offline: Haskell accepts each one as ``tx`` at ``eraProtVerLow`` and as ``gentx``,
    with the TxId vibe's walk gave (the sample) and a re-encoding that is the bytes.
    """
    from vibe.tools.oracle.ledger import is_pinned
    from vibe.tools.oracle.preview_history import SAMPLE

    history_rows = _history_rows()
    history_meta = json.loads(vectors.HISTORY_META.read_text())
    assert history_meta["oracle"]["image_id"] == HISTORY_PINNED_IMAGE
    assert is_pinned(HISTORY_PINNED_IMAGE)
    assert history_meta["oracle"]["image"].endswith(":11.2.4-e4")
    assert history_meta["oracle"]["target"] == "cardano-node 11.2.4"
    sample = [json.loads(x) for x in SAMPLE.read_text().splitlines() if x]
    pre = [r for r in sample if r["era"] in ("alonzo", "babbage")]
    assert pre == vectors.history_sample_rows()
    assert history_meta["rows"] == len(history_rows) == len(pre)
    assert history_meta["per_era"]["alonzo"]["rows"] == 4  # every preview Alonzo transaction
    assert history_meta["per_era"]["babbage"]["rows"] > 5000
    assert _history_row_problems(history_rows, pre) == []
    # The fixture chunks' two Alonzo transactions (the ``preview`` group) are the first two.
    preview = [r["haskell"]["tx"]["txid"] for r in _rows() if r["group"] == "preview"]
    assert preview == [r["haskell"]["tx"]["txid"] for r in history_rows[:2]]
    # Mutation: a wrong TxId, re-encoding or refusal is caught.
    for edit in (
        lambda r: r["haskell"]["tx"].update(txid="00" * 32),
        lambda r: r["haskell"]["gentx"].update(txid="00" * 32),
        lambda r: r["haskell"]["tx"].update(reencode_blake2b="00" * 32),
        lambda r: r["haskell"]["gentx"].update(ok=False),
        lambda r: r.update(version=7),
    ):
        bad = json.loads(json.dumps(history_rows[0]))
        edit(bad)
        assert _history_row_problems([bad, *history_rows[1:]], pre)


@pytest.mark.oracle  # the preview ImmutableDB is outside the repository (m7.0.15)
@needs_preview_db
def test_preview_pre_conway_oracle_rows_rebuilt_from_the_db() -> None:
    """With the DB: each row's transaction, and vibe's verdict, TxId, re-encoding and
    ``sizeTxF`` equal Haskell's, as ``tx`` at ``eraProtVerLow`` and as ``gentx``.
    """
    from vibe.tools.oracle.preview_history import sample_bytes

    history_rows = _history_rows()
    by_id = {r["id"]: r for r in history_rows}
    n = 0
    for s, raw in sample_bytes(Path(str(PREVIEW_IMMUTABLE)), vectors.history_sample_rows()):
        r = by_id[s["id"]]
        assert (len(raw), _b2b(raw)) == (r["tx_len"], r["tx_blake2b"]), r["id"]
        _check_tx(r["era"], raw, r["haskell"]["tx"])
        _check_gentx(r["era"], raw, r["haskell"]["gentx"])
        n += 1
    assert n == len(history_rows)


@pytest.mark.devnet
@pytest.mark.timeout(1800)  # a walk of the history takes minutes
@needs_preview_db
def test_preview_pre_conway_history() -> None:
    """Every Alonzo and Babbage block of the preview history, walked again, is the frozen walk.

    The walker (:mod:`vibe.tools.oracle.preview_history`) restricted to the pre-Conway disk
    tags: per block the index, CRC, strict decode with the era's part decoders at its
    ``eraProtVerLow``, header, integrity and re-encoding; per transaction the TxId, the
    part slices and ``sizeTxF``; per output its slice, its standalone decode and its
    datum and script (:func:`check_tx_outs`). Its blocks per header protocol-version
    major and the DB's era-change chunks are the frozen ones too (no pre-Conway block in
    the PV 11 tail; the first Conway chunk is 12920).
    """
    from vibe.tools.oracle import preview_history as ph

    db = Path(str(PREVIEW_IMMUTABLE))
    result, _ = ph.walk(db, jobs=os.cpu_count() or 1, tags=ph.PRE_CONWAY_TAGS)
    changes = ph.era_change_chunks(db, ph.chunk_numbers(db))
    assert ph.pre_conway_differences(result["vibe"], HISTORY_SUMMARY, changes) == []


def test_preview_pre_conway_every_txid_is_haskells() -> None:
    """Haskell's TxIds over every Alonzo and Babbage block equal vibe's ``txids_sha256``."""
    if "oracle_full" not in HISTORY_SUMMARY:  # pending evidence (m7.0.15): runs once frozen
        raise PendingEvidence(
            "VNODE-561: Haskell's TxId for every pre-Conway transaction of the history needs "
            "the block_txids oracle op (specified for VNODE-534, not built); the frozen sample "
            "covers the preview-history rows"
        )
    oracle_full = HISTORY_SUMMARY["oracle_full"]
    for era in PREVIEW_PRE_CONWAY:
        d = HISTORY_SUMMARY["vibe"]["eras"][era]
        assert oracle_full["eras"][era]["txids_sha256"] == d["txids_sha256"]


# --- the walker's output check, on the fixture's Alonzo chunk and its mutants --------


def _walk_fixture(chunk: int = 0):  # type: ignore[no-untyped-def]
    from vibe.tools.oracle import preview_history as ph

    spkp, k = ph.genesis_params()
    return ph.walk_chunk(vectors.IMMUTABLE, chunk, spkp, k, "none", ph.PRE_CONWAY_TAGS)


def test_the_walker_checks_every_alonzo_output() -> None:
    """Fixture chunk 00000: every output of its Alonzo transactions is checked and counted;
    the Conway fixture chunk has no pre-Conway block to walk.
    """
    res = _walk_fixture()
    assert res.failures == []
    counts, raw = res.txouts[5]
    assert counts["outputs"] == res.checks["txout"] == sum(r.outputs for r in res.rows) > 0
    assert counts["bytes"] == len(raw) and counts["array_form"] == counts["outputs"]
    assert _walk_fixture(30380).rows == []


def test_the_walker_catches_a_wrong_output(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mutations of vibe's side: a standalone output decode that differs, a datum the
    bytes do not spell, or a decoded output whose original bytes are not its slice, is a
    ``txout`` failure.
    """
    from vibe.cardano.ledger.eras.conway import tx_out
    from vibe.tools.oracle import preview_history as ph

    real = tx_out.decode_tx_out_bytes
    other = bytes.fromhex("82581d60" + "e1" * 28 + "1a004c4b40")  # [enterprise addr, 5 ADA]
    real_slices = ph.body_tx_out_slices

    def respelled_slices(body: bytes) -> tuple[list[bytes], bytes | None]:
        # Each array-form output spelled with an indefinite-length head: it decodes alone
        # to an equal output (equality ignores the bytes) whose bytes are the slice, but
        # the body's decoded output keeps the bytes Haskell wrote, which are not.
        outs, ret = real_slices(body)
        return [b"\x9f" + o[1:] + b"\xff" if o[0] in (0x82, 0x83) else o for o in outs], ret

    for target, name, value in (
        (tx_out, "decode_tx_out_bytes", lambda _raw, v, *a: real(other, v)),
        (ph, "tx_out_shape", lambda raw: (False, True, False, False)),
        (ph, "body_tx_out_slices", respelled_slices),
    ):
        with monkeypatch.context() as m:
            m.setattr(target, name, value)
            res = _walk_fixture()
            assert {f["kind"] for f in res.failures} == {"txout"}, name


def test_tx_out_shape_reads_the_forms() -> None:
    """The array and map forms, datum hash, inline datum and reference script, from bytes."""
    from vibe.tools.oracle.preview_history import tx_out_shape

    addr = bstr(b"\x60" + b"\xe1" * 28)
    dh = bstr(b"\xd0" * 32)
    assert tx_out_shape(arr(addr, uint(1))) == (False, False, False, False)
    assert tx_out_shape(arr(addr, uint(1), dh)) == (False, True, False, False)
    assert tx_out_shape(cmap((uint(0), addr), (uint(1), uint(1)))) == (True, False, False, False)
    inline = arr(uint(1), tag(24, bstr(uint(7))))
    ref = tag(24, bstr(arr(uint(0), arr(uint(0), bstr(b"\xc1" * 28)))))
    assert tx_out_shape(
        cmap((uint(0), addr), (uint(1), uint(1)), (uint(2), arr(uint(0), dh)))
    ) == (
        True,
        True,
        False,
        False,
    )
    assert tx_out_shape(
        cmap((uint(0), addr), (uint(1), uint(1)), (uint(2), inline), (uint(3), ref))
    ) == (True, False, True, True)
