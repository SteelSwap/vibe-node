"""A ``GenTx`` under the Dijkstra index decodes as the 11.2.4 node decodes it (m7.1.13b).

The codec under test is ``vibe.cardano.ledger.eras.dijkstra.tx`` registered at era
index 7 of the ``GenTx`` registry: Dijkstra's envelope at version 12, Conway's decoder
(m7.1.11) on Dijkstra's re-encoding (``matchTx``'s ``de``), and the refusals Dijkstra
adds to Conway's decoder (D1-D10, ``docs/specs/gaps/serialization.md``).

Evidence, all Haskell's (``python -m vibe.tools.oracle.dijkstra_gentx_vectors``):

* ``golden/dijkstra_gentx.oracle.jsonl``: per transaction, the pinned 11.2.4 ledger
  oracle's Dijkstra decode (kind ``tx``, version 12), its ``GenTx`` decodes at index 7
  (N2N V2 and N2C V19), and Conway's decode of Dijkstra's re-encoding. Rows: the rule
  probes and their controls in both forms, several refusals at once, the envelope at
  version 12, every transaction Haskell's Conway decoder accepts in
  ``conway_tx.oracle.jsonl`` in the four-item and the three-item form, and each rule
  planted in up to 40 of them;
* ``golden/dijkstra_apply_tx.oracle.jsonl``: the devnet's 500 transactions applied
  under index 7 to the Conway devnet snapshot, with a ``WrongEra`` and a decode-refused
  variant every 10, beside Haskell's answer for its own re-encoding applied as Conway;
* the ``GenTx_Dijkstra``/``GenTxId_Dijkstra`` consensus goldens (N2N V2, N2C V19) and
  cardano-ledger's Dijkstra ``golden/tx.cbor``.

vibe must give Haskell's verdict on every row; where Conway's decoder accepts the
re-encoding, also Haskell's TxId, re-encoding and offset. Rows where vibe's Conway
decoder already disagrees with Haskell's (strict xfails of ``test_conway_tx.py``, the
VNODE-686 repin) are counted and must stay at none.

The residual is compared case by case (M7.1.13c, gap G5 of the conformance audit): on a
row where Haskell's Dijkstra decoder accepts Dijkstra-only content that Conway's refuses
(selected from Haskell's answers alone), Haskell's outcome is a decoded ``GenTx`` that
its Conway mempool answers ``HardForkApplyTxErrWrongEra``
(``HardFork/Combinator/Mempool.hs:357-362``, ``matchTx`` failing in ``txMeasurePhase1``).
Each such row is its own case asserting that outcome; vibe's decode refuses them today,
so each is a registered strict xfail (``tests/conformance/divergences/serialization.toml``,
BHFC-13, upgrade track VNODE-598) and any change, in vibe or in the frozen answers, is
noticed.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW, DecoderError, DecoderErrorLeftover
from vibe.cardano.core_types import TxId
from vibe.cardano.ledger.eras.conway.tx import ConwayTx, decode_conway_tx
from vibe.cardano.ledger.eras.dijkstra import tx as dtx
from vibe.cardano.serialization import gentx as g
from vibe.cardano.serialization.cardano_block import encode_serialised
from vibe.cardano.serialization.ns import encode_ns
from vibe.tools.oracle import dijkstra_gentx_vectors as vectors

pytestmark = [pytest.mark.serialization, pytest.mark.golden, pytest.mark.conformance]

TESTS = Path(__file__).resolve().parents[1]
REPO = TESTS.parents[2]
GOLDEN_DIR = TESTS / "serialization/golden"
ROWS = [
    json.loads(x)
    for x in (GOLDEN_DIR / "dijkstra_gentx.oracle.jsonl").read_text().splitlines()
    if x
]
APPLY_ROWS = [
    json.loads(x)
    for x in (GOLDEN_DIR / "dijkstra_apply_tx.oracle.jsonl").read_text().splitlines()
    if x
]
META = json.loads((GOLDEN_DIR / "dijkstra_gentx.oracle.meta.json").read_text())
PROBES = [r for r in ROWS if r["group"] == "probe"]
CONSENSUS = REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
N2N = CONSENSUS / "CardanoNodeToNodeVersion2"
N2C = CONSENSUS / "QueryVersion3/CardanoNodeToClientVersion19"
LEDGER_TX = REPO / "vendor/cardano-ledger/eras/dijkstra/impl/golden/tx.cbor"
#: ``vibe-node/ledger-oracle:11.2.4-e4`` (infra/ledger-oracle/README.md, "Pinned image").
PINNED_IMAGE = "sha256:0d75268a21b0d6b1be8c1976c1e2716e454c3d78e5931f2dcd16845bba9ab30f"
V12 = ERA_PROT_VER_LOW["Dijkstra"]
V9 = ERA_PROT_VER_LOW["Conway"]
#: ``HardForkApplyTxErrWrongEra`` (Dijkstra transaction, Conway ledger), as the oracle encodes it.
WRONG_ERA = "8282076844696a6b73747261820666436f6e776179"
ANNOTATOR = "Duplicates found, expected no duplicates"
#: The message of the residual's strict xfails (the registry's ``match``).
REFUSES_WRONG_ERA = "vibe refuses at decode where Haskell decodes and answers WrongEra"


def _haskell_wrong_era(row: dict) -> bool:
    """Haskell decodes the ``GenTx`` (version 12) but Conway's decoder refuses its
    re-encoding, so ``matchTx`` fails and the Conway mempool answers ``WrongEra``
    (``HardFork/Combinator/Mempool.hs:357-362``). Read from Haskell's answers only.
    """
    hs = row["haskell"]
    conway = hs.get("conway")
    return bool(hs["tx"]["ok"] and conway is not None and not conway["ok"])


#: The decode rows on which Haskell answers ``WrongEra`` (the residual), one case each.
WRONG_ERA_ROWS = [r for r in ROWS if _haskell_wrong_era(r)]
#: The devnet ``apply_tx`` rows Haskell answers with ``WrongEra``, one case each.
APPLY_WRONG_ERA = [
    i for i, r in enumerate(APPLY_ROWS) if r["haskell"].get("err_cbor") == WRONG_ERA
]


def _require(path: Path) -> Path:
    if not path.exists():
        pytest.fail(f"{path.relative_to(REPO)} is missing: run `git submodule update --init`")
    return path


def _b2b(raw: bytes) -> str:
    return hashlib.blake2b(raw, digest_size=32).hexdigest()


@cache
def _cases() -> list[dict]:
    return vectors.cases()


def _row_bytes(row: dict) -> bytes:
    raw: bytes = _cases()[row["case"]]["raw"]
    return raw


def _decode_tx(raw: bytes) -> dtx.DijkstraTx:
    return decode_full(V12, "Tx", dtx.decode_dijkstra_tx, raw)


def _decode_gentx(raw: bytes) -> g.GenTx:
    return decode_full(0, "GenTx", g.decode_gentx, raw)


def _outcome(f: Any, raw: bytes) -> tuple[Any, DecoderError | None]:
    try:
        return f(raw), None
    except DecoderError as e:
        return None, e


def _conway_ok(raw: bytes) -> bool:
    return _outcome(lambda r: decode_full(V9, "Tx", decode_conway_tx, r), raw)[1] is None


def _same_failure(e: DecoderError, want: dict) -> bool:
    """Haskell's offset when it has one; the annotator's text when it has none."""
    if "offset" in want:
        return getattr(e, "offset", None) == want["offset"]
    if ANNOTATOR in (want.get("error") or ""):
        return ANNOTATOR in str(e)
    return "Leftover" in (want.get("error") or "") and isinstance(e, DecoderErrorLeftover)


def _check(raw: bytes, row: dict) -> str:
    """Check vibe against Haskell on ``raw`` (``row``); returns the outcome class."""
    hs = row["haskell"]
    tx, err = _outcome(_decode_tx, raw)
    gtx, gerr = _outcome(_decode_gentx, vectors.gentx(raw, 7))
    if (tx is None) != (gtx is None):
        raise AssertionError(f"kind tx and GenTx disagree: {err} / {gerr}")
    conway = hs.get("conway")
    if conway is not None and _conway_ok(vectors.reencoded(raw)) != conway["ok"]:
        return "inherited"
    if hs["tx"]["ok"] and (conway is None or conway["ok"]):
        if tx is None or gtx is None:
            raise AssertionError(f"vibe refuses, Haskell accepts: {err}")
        if tx.tx_id().hex() != hs["tx"]["txid"] or gtx.tx_id.hex() != hs["n2n"]["txid"]:
            raise AssertionError("TxId differs from Haskell's")
        if (
            gtx.era_index != hs["n2n"]["era_index"]
            or _b2b(tx.to_cbor()) != hs["tx"]["reencode_blake2b"]
        ):
            raise AssertionError("era or re-encoding differs from Haskell's")
        if g.encode_gentx(gtx) != encode_ns(7, encode_serialised(tx.to_cbor())):
            raise AssertionError("encode_gentx is not [7, tag24(toCBOR tx)]")
        conway_tx = g.rematch_gentx(gtx, 6)
        if conway_tx is None or conway_tx.tx_id != gtx.tx_id or conway_tx.era_index != 6:
            raise AssertionError("matchTx to Conway fails where Haskell's Conway decode accepts")
        return "accepted"
    if hs["tx"]["ok"]:
        # Haskell's outcome: the GenTx decodes, matchTx's Conway decode of the
        # re-encoding fails, the mempool answers WrongEra (Mempool.hs:357-362).
        if tx is None or gtx is None:
            raise AssertionError(f"{REFUSES_WRONG_ERA}: {err}")
        if tx.tx_id().hex() != hs["tx"]["txid"] or gtx.tx_id.hex() != hs["n2n"]["txid"]:
            raise AssertionError("TxId differs from Haskell's")
        if (
            gtx.era_index != hs["n2n"]["era_index"]
            or _b2b(tx.to_cbor()) != hs["tx"]["reencode_blake2b"]
        ):
            raise AssertionError("era or re-encoding differs from Haskell's")
        if g.rematch_gentx(gtx, 6) is not None:
            raise AssertionError("matchTx to Conway succeeds where Haskell answers WrongEra")
        return "wrong era"
    if tx is not None:
        raise AssertionError(f"vibe accepts, Haskell refuses: {hs['tx'].get('error')}")
    assert err is not None and gerr is not None
    if conway is None or conway["ok"]:
        if not _same_failure(err, hs["tx"]):
            raise AssertionError(f"refused as {err}, Haskell as {hs['tx']}")
        if "offset" in hs["n2n"] and getattr(gerr, "offset", None) != hs["n2n"]["offset"]:
            raise AssertionError(f"GenTx refused at {gerr}, Haskell at {hs['n2n']}")
        return "refused here"
    return "refused by Conway"


# --- 1. the frozen rows ---------------------------------------------------------------


def test_the_vectors_are_the_pinned_oracles() -> None:
    assert META["oracle"]["image_id"] == META["apply_tx"]["oracle"]["image_id"] == PINNED_IMAGE
    assert META["oracle"]["target"] == "cardano-node 11.2.4"
    assert len(ROWS) == META["rows"] and len(APPLY_ROWS) == META["apply_tx"]["rows"]
    assert [r["case"] for r in ROWS] == list(range(len(ROWS)))
    assert META["groups"] == {"probe": 139, "corpus": 1906, "mutation": 480}


def test_the_frozen_rows_are_the_generators() -> None:
    """Names, groups and bytes (by digest) are what the generator builds today."""
    cases = _cases()
    assert [(c["group"], c["name"]) for c in cases] == [(r["group"], r["name"]) for r in ROWS]
    assert [_b2b(c["raw"]) for c in cases] == [r["cbor_blake2b"] for r in ROWS]
    assert [r["cbor"] for r in PROBES] == [c["raw"].hex() for c in cases if c["group"] == "probe"]


def test_haskell_decodes_a_gentx_as_its_transaction() -> None:
    """N2N V2 and N2C V19 run the same decoder, and a ``GenTx`` at index 7 is its
    transaction's Dijkstra decode (SerialiseNodeToNode.hs:153-158,
    SerialiseNodeToClient.hs:363-367; Shelley/Ledger/Mempool.hs:285-290).
    """
    for r in ROWS:
        hs = r["haskell"]
        assert hs["n2n"] == hs["n2c"], r["name"]
        assert hs["n2n"]["ok"] == hs["tx"]["ok"], r["name"]
        if hs["tx"]["ok"]:
            assert hs["n2n"]["txid"] == hs["tx"]["txid"] and hs["n2n"]["era_index"] == 7


def test_every_rule_is_exercised_both_ways() -> None:
    """Each D-rule refuses at least once where Conway accepts, in both forms."""
    refused = Counter()
    for r in ROWS:
        hs = r["haskell"]
        if not hs["tx"]["ok"] and hs.get("conway", {}).get("ok"):
            refused[(r["name"].split(" ", 1)[0], r["name"][-2])] += 1
    for rule in ("D2", "D3", "D4", "D5", "D6", "D7", "D8", "D9", "D10"):
        assert refused[(rule, "4")] and refused[(rule, "3")], rule
    assert refused[("D1", "4")]


@pytest.mark.parametrize(
    "row", [r for r in PROBES if not _haskell_wrong_era(r)], ids=lambda r: r["name"]
)
def test_probe_outcome_is_haskells(row: dict) -> None:
    _check(_row_bytes(row), row)


def test_the_wrong_era_rows_are_the_residual() -> None:
    """The residual, from Haskell's answers: 8 probes and 37 planted rows (A1, A2 and the
    indefinite-length vkey and native-script tag 6 probes; empty guards planted).
    """
    assert Counter(r["group"] for r in WRONG_ERA_ROWS) == {"probe": 8, "mutation": 37}
    assert len(APPLY_WRONG_ERA) == 49
    assert all(
        r["haskell"]["n2n"]["ok"] and r["haskell"]["n2n"]["era_index"] == 7 for r in WRONG_ERA_ROWS
    )


@pytest.mark.parametrize("row", WRONG_ERA_ROWS, ids=lambda r: r["name"])
def test_wrong_era_row_outcome_is_haskells(row: dict) -> None:
    """Haskell decodes it and its Conway mempool answers ``WrongEra``; vibe must too.
    Each case is a registered strict xfail (BHFC-13) until the upgrade track's Dijkstra
    decoder (VNODE-598) lands.
    """
    assert _check(_row_bytes(row), row) == "wrong era"


def test_every_row_outcome_is_haskells() -> None:
    """All 2525 rows but the residual (probes, the corpus in both forms, the planted
    rules); the residual is compared one case each above.
    """
    seen: Counter[tuple[str, str]] = Counter()
    bad = []
    for r in ROWS:
        if _haskell_wrong_era(r):
            continue
        try:
            seen[(r["group"], _check(_row_bytes(r), r))] += 1
        except AssertionError as e:
            bad.append(f"{r['case']} {r['name']}: {e}")
    assert not bad, bad[:20]
    # Rows whose Conway decode is already wrong in vibe: counted, not judged. None since
    # the repin onto pycardano fork main 796d8a8: the 50 rows with Plutus data nested
    # past 400 levels decode as Haskell's do (fork PR #21), and the 2 indefinite-length
    # vkey rows agree since PR #19 (M7.1.4e; M7.1.10b's ``tx_wits.check_tx_wits``
    # refuses them too).
    inherited = sum(n for (_, cls), n in seen.items() if cls == "inherited")
    assert inherited == 0, seen
    assert seen[("corpus", "accepted")] > 1400 and seen[("corpus", "refused here")] > 400, seen
    assert seen[("mutation", "refused here")] > 350, seen


# --- 2. apply_tx on the Conway devnet snapshot ----------------------------------------


def test_apply_tx_rows_are_the_generators() -> None:
    got = [(c["n"], c["variant"], _b2b(c["raw"])) for c in vectors.apply_cases()]
    assert got == [(r["n"], r["variant"], r["cbor_blake2b"]) for r in APPLY_ROWS]
    assert META["apply_tx"]["final_digests_equal"]


@cache
def _apply_cases() -> list[dict]:
    return list(vectors.apply_cases())


def test_apply_tx_is_matchtx_of_vibes_decode() -> None:
    """Haskell's mempool answer for a ``GenTx`` at index 7 is vibe's decode, then
    ``matchTx``: a decode failure (stage ``decode``), ``WrongEra`` when the Conway decode
    of the re-encoding fails, else exactly the answer for vibe's Conway transaction
    (Haskell's answer for the same bytes as Conway; ``err_cbor`` included). The rows
    Haskell answers with ``WrongEra`` are compared one case each below.
    """
    seen: Counter[str] = Counter()
    for i, (c, r) in enumerate(zip(_apply_cases(), APPLY_ROWS, strict=True)):
        if i in APPLY_WRONG_ERA:
            continue
        hs = r["haskell"]
        gtx, err = _outcome(_decode_gentx, vectors.gentx(c["raw"], 7))
        if gtx is None:
            assert hs["stage"] == "decode" and not hs["accepted"], (r["n"], r["variant"], err)
            seen["decode"] += 1
            continue
        conway = g.rematch_gentx(gtx, 6)
        assert conway is not None, ("matchTx fails, Haskell's answer is not WrongEra", r["n"])
        assert isinstance(conway.tx, ConwayTx)
        assert _b2b(gtx.tx.to_cbor()) == r["reencode_blake2b"]
        assert hs["txid"] in (None, conway.tx_id.hex()) and hs["txid"] == r["conway"]["txid"]
        assert {k: hs.get(k) for k in ("accepted", "stage", "err_cbor")} == {
            k: r["conway"].get(k) for k in ("accepted", "stage", "err_cbor")
        }, (r["n"], r["variant"])
        seen["accepted" if hs["accepted"] else "refused by the ledger"] += 1
    assert seen["decode"] >= 50, seen
    assert seen["accepted"] >= 200 and seen["refused by the ledger"] >= 250, seen


@pytest.mark.parametrize(
    "i", APPLY_WRONG_ERA, ids=lambda i: f"n{APPLY_ROWS[i]['n']} {APPLY_ROWS[i]['variant']}"
)
def test_apply_tx_wrong_era_is_haskells(i: int) -> None:
    """Haskell decodes the ``GenTx``, Conway's decoder refuses its re-encoding (the
    oracle's ``conway`` stage ``decode``), and the mempool answers ``WrongEra`` in
    ``txMeasurePhase1`` (``HardFork/Combinator/Mempool.hs:357-362``). vibe must decode
    it with Haskell's re-encoding and fail ``matchTx``. Each case is a registered strict
    xfail (BHFC-13) until the upgrade track's Dijkstra decoder (VNODE-598) lands.
    """
    r = APPLY_ROWS[i]
    hs = r["haskell"]
    assert hs["stage"] == "txMeasurePhase1" and not hs["accepted"]
    assert r["conway"]["stage"] == "decode" and "reencode_blake2b" in r
    gtx, err = _outcome(_decode_gentx, vectors.gentx(_apply_cases()[i]["raw"], 7))
    if gtx is None:
        raise AssertionError(f"{REFUSES_WRONG_ERA}: {err}")
    assert gtx.era_index == 7 and _b2b(gtx.tx.to_cbor()) == r["reencode_blake2b"]
    assert g.rematch_gentx(gtx, 6) is None, (
        "matchTx to Conway succeeds where Haskell answers WrongEra"
    )


# --- 3. the goldens ---------------------------------------------------------------------


@pytest.mark.parametrize("directory", [N2N, N2C], ids=["n2n", "n2c"])
def test_the_dijkstra_goldens_round_trip(directory: Path) -> None:
    """``GenTx_Dijkstra`` decodes, writes back byte for byte, its ``gentx_id`` is
    ``GenTxId_Dijkstra``, and ``matchTx`` takes it to Conway with the same TxId.
    """
    raw = _require(directory / "GenTx_Dijkstra").read_bytes()
    raw_id = _require(directory / "GenTxId_Dijkstra").read_bytes()
    tx = _decode_gentx(raw)
    txid = decode_full(0, "GenTxId", g.decode_gentxid, raw_id)
    assert tx.era_index == txid.era_index == 7 and isinstance(tx.tx, dtx.DijkstraTx)
    assert g.encode_gentx(tx) == raw and g.encode_gentxid(txid) == raw_id
    assert g.gentx_id(tx) == txid
    assert tx.tx_id == TxId(hashlib.blake2b(tx.tx.body, digest_size=32).digest())
    conway = g.rematch_gentx(tx, 6)
    assert conway is not None and conway.tx_id == tx.tx_id


def test_the_ledger_golden_is_dijkstra_only_content() -> None:
    """cardano-ledger's Dijkstra ``golden/tx.cbor`` holds Dijkstra-only content (23 body
    keys, a PlutusV4 script): Conway's decoder refuses it, so the decode-only codec does
    too (the residual; the full Dijkstra decoder is the upgrade track's, VNODE-598).
    """
    raw = _require(LEDGER_TX).read_bytes()
    with pytest.raises(DecoderError):
        _decode_tx(raw)
    assert not _conway_ok(vectors.reencoded(raw))


def test_a_four_item_tx_is_written_back_in_three() -> None:
    """``OmitC`` drops the flag (Dijkstra Tx.hs:500-514); the TxId does not change."""
    (row,) = [r for r in PROBES if r["name"] == "base [4]"]
    raw = _row_bytes(row)
    tx = _decode_tx(raw)
    assert raw[0] == 0x84 and tx.to_cbor() == vectors.form(raw, "3")
    assert _decode_tx(tx.to_cbor()).tx_id() == tx.tx_id()


# --- 4. mutation checks: each rule, broken on purpose -----------------------------------


def _failures(rows: list[dict]) -> int:
    bad = 0
    for r in rows:
        try:
            _check(_row_bytes(r), r)
        except AssertionError, DecoderError, TypeError, ValueError:
            bad += 1
    return bad


def _skip(w: Any, *_: Any) -> None:
    w.skip_well_formed()


def _fields_any_flag(self: Any, d: Any) -> int:
    self.body_at = d.offset()
    self.body = dtx._slice(d)
    self.wits = dtx._slice(d)
    supplied = d.peek_token_type() is dtx.TokenType.BOOL and (d.decode_bool() or True)
    if d.peek_token_type() is dtx.TokenType.NULL:
        d.decode_null()
    else:
        self.aux = dtx._slice(d)
    return 4 if supplied else 3


def _wits_first(d: Any) -> dtx.DijkstraTx:
    env = dtx._Envelope()
    try:
        dtx._record_named(d, "DijkstraTx", env.fields)
    except dtx._FlagFalse as e:
        raise dtx.DecoderErrorDeserialiseFailure("", e.offset, dtx.FLAG_FALSE) from e
    conway = dtx._conway(env.body, env.wits, env.aux, 0, env.body_at)
    dtx._check_wits(dtx._Walk(env.wits, env.body_at + len(env.body)))
    dtx._check_body(dtx._Walk(env.body, env.body_at))
    return dtx.DijkstraTx(env.body, env.wits, env.aux, conway)


_TO_CBOR = dtx.DijkstraTx.to_cbor

MUTANTS: dict[str, tuple[str, Any]] = {
    "D1 flag false accepted": ("_Envelope.fields", _fields_any_flag),
    "D2 list redeemers accepted": ("_check_redeemers", _skip),
    "D3/D4 duplicates accepted": ("_check_no_duplicates", _skip),
    "D5/D6 annotator duplicates accepted": ("_has_duplicate_items", lambda w: _skip(w) or False),
    "D7 chain code length unchecked": (
        "_bootstrap_witness",
        lambda w: (w.skip_well_formed(), object())[1],
    ),
    "D8 certificates unchecked": ("_check_cert", _skip),
    "D9 values unchecked": ("_check_value", _skip),
    "D10 rationals unchecked": ("_check_ratio", _skip),
    "Conway's decode skipped": ("_conway", lambda *a: None),
    "written back with the flag": (
        "DijkstraTx.to_cbor",
        lambda self: b"\x84" + _TO_CBOR(self)[1:],
    ),
    "the witnesses before the body": ("decode_dijkstra_tx", _wits_first),
}


@pytest.mark.parametrize("mutant", list(MUTANTS))
def test_mutants_are_caught(mutant: str, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [r for r in PROBES if not _haskell_wrong_era(r)]
    rows += [r for r in ROWS if r["group"] == "mutation" and not _haskell_wrong_era(r)][::4]
    assert _failures(rows) == 0
    name, replacement = MUTANTS[mutant]
    owner: Any = dtx
    if "." in name:
        cls, name = name.split(".")
        owner = getattr(dtx, cls)
    monkeypatch.setattr(owner, name, replacement)
    if name == "decode_dijkstra_tx":
        monkeypatch.setitem(g._ERAS, 7, g._EraCodec(replacement, dtx.DijkstraTx.to_cbor))
    assert _failures(rows) > 0, mutant


# --- 5. the live oracle -------------------------------------------------------------------


@pytest.mark.oracle
def test_frozen_vectors_are_the_live_oracles() -> None:
    """The live pinned oracle still gives every frozen decode answer (skips without the image)."""
    from vibe.tools.oracle.ledger import (
        DEFAULT_IMAGE,
        SubprocessLedgerOracle,
        image_available,
        image_id,
        is_pinned,
    )

    if not image_available(DEFAULT_IMAGE) or image_id(DEFAULT_IMAGE) != PINNED_IMAGE:
        pytest.skip(f"the e4 ledger oracle image is not {DEFAULT_IMAGE}")
    assert is_pinned(PINNED_IMAGE)
    with SubprocessLedgerOracle() as oracle:
        answers = [vectors.ask(oracle, _row_bytes(r)) for r in ROWS]
    assert answers == [r["haskell"] for r in ROWS]
