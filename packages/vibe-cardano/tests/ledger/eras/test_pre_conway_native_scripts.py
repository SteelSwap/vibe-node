"""Shelley to Babbage native scripts decode as the 11.2.4 node decodes them (wave K review).

The pinned pycardano fork's ``NativeScript`` takes a ``RequireMOf`` count outside ``Int``
and a slot outside ``Word64``; Haskell's ``Timelock`` (Allegra Scripts.hs:246-287) and
Shelley's ``MultiSig`` (Shelley Scripts.hs:271-285) refuse them. The era walkers of
``vibe.cardano.ledger.eras.shelley.tx`` (M7.1.15a) run vibe's ``dec_timelock`` (M7.1.6)
over every native script a pre-Conway transaction carries: witness key 1, the
``[metadata, scripts]`` and tag-259 auxiliary data, and Babbage's reference scripts, whose
tag 24 is read at any head width and whose bytes are definite below version 12
(``decodeNestedCborBytes``). M7.1.10b does the same for Conway.

Evidence: ``golden/pre_conway_native_script.oracle.jsonl``, the pinned 11.2.4 ledger
oracle's ``tx`` (at the era's ``eraProtVerLow``) and ``gentx`` answers, frozen with
``python -m vibe.tools.oracle.pre_conway_tx_vectors --group native``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import MIN_VERSION, DecoderError
from vibe.cardano.ledger.eras.alonzo import tx as alonzo_tx
from vibe.cardano.ledger.eras.babbage import tx as babbage_tx
from vibe.cardano.ledger.eras.shelley import tx as shelley_tx
from vibe.cardano.serialization import gentx as gt
from vibe.tools.oracle import pre_conway_tx_vectors as vectors

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

GOLDEN = Path(__file__).resolve().parent / "golden"
META = json.loads((GOLDEN / "pre_conway_native_script.oracle.meta.json").read_text())
ROWS = [
    json.loads(x)
    for x in (GOLDEN / "pre_conway_native_script.oracle.jsonl").read_text().splitlines()
    if x
]
PINNED_IMAGE = "sha256:0d75268a21b0d6b1be8c1976c1e2716e454c3d78e5931f2dcd16845bba9ab30f"


def _gentx_verdict(row: dict) -> bool:
    frame = vectors.gentx_of(row["era"], bytes.fromhex(row["cbor"]))
    try:
        decode_full(MIN_VERSION, "GenTx", gt.decode_gentx, frame)
    except DecoderError:
        return False
    return True


def _disagreements() -> list[str]:
    return [
        f"{r['era']}:{r['name']}" for r in ROWS if _gentx_verdict(r) != r["haskell"]["gentx"]["ok"]
    ]


def test_the_rows_are_the_pinned_oracles_and_the_generators() -> None:
    assert META["oracle"]["image_id"] == PINNED_IMAGE
    assert META["rows"] == len(ROWS)
    assert [(r["era"], r["name"], r["cbor"]) for r in ROWS] == [
        (e, n, raw.hex()) for e, n, raw in vectors.native_script_cases()
    ]


def test_the_rows_hold_haskells_bounds() -> None:
    """Both verdicts in every era, and the out-of-range rows refused everywhere."""
    for era in vectors.ERAS:
        oks = {r["haskell"]["tx"]["ok"] for r in ROWS if r["era"] == era}
        assert oks == {True, False}, era
    expected = {n: ok for n, _, ok in vectors.native_script_bounds()}
    for r in ROWS:
        name = r["name"].split(", ")[0]
        if name in expected:
            assert r["haskell"]["tx"]["ok"] is expected[name], r["name"]
        assert r["haskell"]["tx"]["ok"] == r["haskell"]["gentx"]["ok"], r["name"]
    ref = {r["name"]: r["haskell"]["tx"]["ok"] for r in ROWS if r["name"].startswith("script ref")}
    assert ref["script ref signature, tag 24 with an 8-byte head, output"] is True
    assert ref["script ref out of range, tag 24 with an 8-byte head, output"] is False
    assert ref["script ref signature, tag 24 around indefinite-length bytes, output"] is False


@pytest.mark.parametrize("row", ROWS, ids=lambda r: f"{r['era']}:{r['name']}")
def test_native_script_verdict_is_haskells(row: dict) -> None:
    ok = _gentx_verdict(row)
    want = row["haskell"]["gentx"]
    assert ok == want["ok"], (
        "vibe accepts, Haskell refuses: " + str(want.get("error"))
        if ok
        else "vibe refuses, Haskell accepts"
    )
    if ok:
        frame = vectors.gentx_of(row["era"], bytes.fromhex(row["cbor"]))
        g = decode_full(MIN_VERSION, "GenTx", gt.decode_gentx, frame)
        assert (g.era_index, bytes(g.tx_id).hex()) == (want["era_index"], want["txid"])


def _skip_list(d: Any) -> None:
    d.skip_well_formed()


@pytest.mark.parametrize(
    ("mutant", "row"),
    [
        ("native scripts skipped", "shelley:mof int max + 1, witness key 1"),
        ("native scripts skipped", "babbage:start negative, aux allegra"),
        ("native scripts skipped", "alonzo:mof bignum, aux alonzo"),
        ("reference scripts skipped", "babbage:script ref out of range, tag 24, output"),
        (
            "reference scripts skipped",
            "babbage:script ref out of range, tag 24, collateral return",
        ),
        (
            "8-byte tag head skipped",
            "babbage:script ref out of range, tag 24 with an 8-byte head, output",
        ),
    ],
)
def test_the_fork_now_refuses_native_scripts_too(
    mutant: str, row: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With vibe's native-script check off, the repinned fork (main 796d8a8, pycardano
    PR #22: ``NativeScript`` decodes with Haskell's ``Int`` and ``Word64`` bounds) still
    refuses the row as Haskell does, so the check is a second layer now (milestones.md
    S1/S3/S5, the VNODE-686 cleanup row). These mutants caught the rows before the repin.
    """
    assert not _disagreements()
    assert row in {f"{r['era']}:{r['name']}" for r in ROWS}
    _mutate(mutant, monkeypatch)
    assert row not in _disagreements()


def test_the_fork_now_refuses_indefinite_script_bytes_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With vibe's definite-bytes read of a reference script off, the repinned fork
    (main, pycardano PR #19: ``decodeBytes`` is definite below version 12) still refuses
    the row as Haskell does; the check is a second layer now (milestones.md S1/S3/S5,
    the VNODE-686 cleanup row).
    """
    row = "babbage:script ref signature, tag 24 around indefinite-length bytes, output"
    assert row in {f"{r['era']}:{r['name']}" for r in ROWS}
    _mutate("indefinite script bytes taken", monkeypatch)
    assert row not in _disagreements()


def _mutate(mutant: str, monkeypatch: pytest.MonkeyPatch) -> None:
    if mutant == "native scripts skipped":
        monkeypatch.setattr(shelley_tx, "_native_scripts", _skip_list)
    elif mutant == "reference scripts skipped":
        monkeypatch.setattr(shelley_tx, "_check_ref_script", _skip_list)
    elif mutant == "8-byte tag head skipped":
        from vibe.cardano.binary.decoding import TokenType

        monkeypatch.setattr(shelley_tx, "_TAGS", frozenset({TokenType.TAG}))
    elif mutant == "indefinite script bytes taken":
        import cbor2

        # The version-12 reading (either form) at every version.
        monkeypatch.setattr(
            shelley_tx,
            "_decode_ref_script_bytes",
            lambda d: cbor2.loads(d.with_slice(lambda d: d.skip_well_formed())[1]),
        )


@pytest.mark.oracle
def test_frozen_rows_are_the_live_oracles() -> None:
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
    with SubprocessLedgerOracle() as oracle:
        assert vectors.native_script_rows(oracle) == ROWS


def test_the_rules_carry_reference_scripts_in_babbage_only() -> None:
    assert babbage_tx.BABBAGE.ref_scripts
    assert not alonzo_tx.ALONZO.ref_scripts
