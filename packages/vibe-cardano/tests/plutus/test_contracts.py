"""Plutus contract modules (m7.5.0): the implemented parts agree with the vendored Haskell.

The enum orders, tags and protocol-version thresholds are read from the
vendored cardano-ledger sources (pinned to the cardano-node 11.2.4 package
set), not restated here, so a submodule bump that changes them fails this test.
The remaining tests pin structural guarantees of the contract types (deep
``Data`` equality without recursion, the ``ScriptResult`` monoid) and the
``FakePlutusEvaluator`` that consumer unit tests use.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

from vibe.cardano.ledger.core.plutus.cost_models import CostModel, CostModels, ExUnits
from vibe.cardano.ledger.core.plutus.evaluate import (
    Fails,
    NoCostModel,
    Passes,
    PlutusWithContext,
    ScriptFailure,
    script_fail,
    script_pass,
    script_result_append,
    script_results_concat,
)
from vibe.cardano.ledger.core.plutus.language import (
    Language,
    Plutus,
    PlutusBinary,
    PlutusLanguageNotSupported,
    PlutusRunnable,
    PlutusV3Args,
    guard_plutus,
    language_from_text,
    language_to_text,
    non_native_languages,
    plutus_language_tag,
)
from vibe.cardano.ledger.eras.conway import tx_info
from vibe.cardano.plutus.core.data import B, Constr, I, List, Map
from vibe.cardano.testing.fakes.plutus import (
    FakePlutusEvaluator,
    GoldenScriptVerdict,
    GoldenTxVerdict,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
LEDGER = ROOT / "vendor/cardano-ledger"
LANGUAGE_HS = LEDGER / "libs/cardano-ledger-core/src/Cardano/Ledger/Plutus/Language.hs"
CONWAY_TXINFO_HS = LEDGER / "eras/conway/impl/src/Cardano/Ledger/Conway/TxInfo.hs"
VERSION_HS = LEDGER / "libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Version.hs"

needs_vendor = pytest.mark.skipif(
    not LANGUAGE_HS.exists(), reason="vendor/cardano-ledger submodule not checked out"
)


# --- Cardano.Ledger.Plutus.Language, against the vendored source ------------------


@needs_vendor
def test_language_constructors_match_haskell():
    """``data Language`` constructor order is ``fromEnum`` (CBOR tag, cost-model key)."""
    src = LANGUAGE_HS.read_text()
    m = re.search(r"^data Language\s*\n((?:\s+[=|]\s*\w+\s*\n)+)", src, re.M)
    assert m, "data Language not found"
    names = re.findall(r"[=|]\s*(\w+)", m.group(1))
    assert names == [lang.name for lang in Language]
    assert [int(lang) for lang in Language] == list(range(len(names)))
    assert non_native_languages() == tuple(Language)


@needs_vendor
def test_language_text_matches_haskell():
    src = LANGUAGE_HS.read_text()
    to_text = dict(re.findall(r'^languageToText (\w+) = "(\w+)"', src, re.M))
    from_text = dict(re.findall(r'^languageFromText "(\w+)" = pure (\w+)', src, re.M))
    assert to_text == {lang.name: language_to_text(lang) for lang in Language}
    assert {t: language_from_text(t).name for t in from_text} == from_text
    fail = re.search(r'^languageFromText \w+ = fail \$ "([^"]+)"', src, re.M)
    assert fail
    with pytest.raises(ValueError, match=re.escape(f'{fail.group(1)}"PlutusV9"')):
        language_from_text("PlutusV9")


@needs_vendor
def test_plutus_language_tag_matches_haskell():
    src = LANGUAGE_HS.read_text()
    tags = dict(
        re.findall(
            r"^instance PlutusLanguage '(\w+) where\n(?:.*\n)*?\s+plutusLanguageTag _ = (0x[0-9a-fA-F]+)",
            src,
            re.M,
        )
    )
    assert {k: int(v, 16) for k, v in tags.items()} == {
        lang.name: plutus_language_tag(lang) for lang in Language
    }


@needs_vendor
def test_guard_plutus_matches_haskell():
    src = LANGUAGE_HS.read_text()
    body = src[src.index("guardPlutus lang =") :]
    body = body[: body.index("in unlessDecoderVersionAtLeast")]
    introduced = {k: int(v) for k, v in re.findall(r"(\w+) -> natVersion @(\d+)", body)}
    assert set(introduced) == {lang.name for lang in Language}
    # The failure message is `show lang <> "<mid>" <> show v <> "<tail>"`, and
    # `v :: Version` uses the derived Show of `newtype Version = Version Word32`,
    # so `show v` is "Version <n>".
    msg = re.search(
        r'fail \(show lang <> "([^"]*)" <> show v <> "([^"]*)"\)',
        src[src.index("guardPlutus ::") :],
    )
    assert msg, "guardPlutus failure message not found"
    assert re.search(
        r"^newtype Version = Version Word32\n\s+deriving \([^)]*\bShow\b",
        VERSION_HS.read_text(),
        re.M,
    ), "Show Version is no longer the derived newtype instance"
    for lang in Language:
        pv = introduced[lang.name]
        guard_plutus(lang, pv)
        guard_plutus(lang, pv + 1)
        expected = f"{lang.name}{msg.group(1)}Version {pv}{msg.group(2)}"
        with pytest.raises(PlutusLanguageNotSupported, match=f"^{re.escape(expected)}$"):
            guard_plutus(lang, pv - 1)


# --- Cardano.Ledger.Conway.TxInfo ------------------------------------------------


@needs_vendor
def test_conway_context_error_tags_match_haskell():
    """``EncCBOR ConwayContextError``'s ``Sum`` tags (TxInfo.hs:255-269)."""
    src = CONWAY_TXINFO_HS.read_text()
    haskell = {k: int(v) for k, v in re.findall(r"encode \$ Sum (\w+) (\d+) !>", src)}
    ours = {cls.__name__: tag for cls, tag in tx_info.CONWAY_CONTEXT_ERROR_TAGS.items()}
    assert ours == haskell


# --- PlutusCore.Data -------------------------------------------------------------


def test_data_equality_and_hash_are_structural():
    a = Constr(0, (I(1), B(b"x"), List((I(2),)), Map(((I(3), B(b"")),))))
    b = Constr(0, (I(1), B(b"x"), List((I(2),)), Map(((I(3), B(b"")),))))
    assert a == b and hash(a) == hash(b)
    assert a != Constr(1, a.fields)
    assert I(1) != B(b"\x01")
    assert List((I(1),)) != Constr(0, (I(1),))
    assert Map(((I(1), I(2)),)) != Map(((I(2), I(1)),))  # Map keeps order, as Haskell's [(k, v)]


def test_data_deep_nesting_does_not_recurse():
    """CBOR allows Data nested far beyond Python's recursion limit; eq/hash stay iterative."""
    depth = sys.getrecursionlimit() * 20

    def nest(leaf: int):
        d = I(leaf)
        for _ in range(depth):
            d = List((d,))
        return d

    x, y, z = nest(7), nest(7), nest(8)
    assert x == y
    assert hash(x) == hash(y)
    assert x != z


# --- Cardano.Ledger.Plutus.CostModels --------------------------------------------


def test_cost_model_equality_ignores_evaluation_context():
    """``Eq CostModel`` compares language and parameters only (CostModels.hs)."""
    assert CostModel(Language.PlutusV3, (1, 2), evaluation_context=object()) == CostModel(
        Language.PlutusV3, (1, 2)
    )


def test_cost_models_are_immutable_and_hashable():
    src = {Language.PlutusV1: CostModel(Language.PlutusV1, (1,))}
    cms = CostModels(valid=src, unknown={9: (4, 5)})
    src.clear()
    assert dict(cms.valid) == {Language.PlutusV1: CostModel(Language.PlutusV1, (1,))}
    assert hash(cms) == hash(CostModels(valid=dict(cms.valid), unknown={9: (4, 5)}))


# --- Cardano.Ledger.Plutus.Evaluate: the ScriptResult monoid ----------------------


def _pwc(h: bytes) -> PlutusWithContext:
    plutus = Plutus(Language.PlutusV3, PlutusBinary(b""))
    return PlutusWithContext(
        protocol_version=10,
        script=PlutusRunnable(plutus, h, decoded=None),
        args=PlutusV3Args(Constr(0, ())),
        ex_units=ExUnits(1, 1),
        cost_model=CostModel(Language.PlutusV3, ()),
    )


def test_script_result_monoid_follows_haskell_instance():
    """``Semigroup ScriptResult`` (Evaluate.hs:174-181), case by case."""
    p, q = _pwc(b"p"), _pwc(b"q")
    fx, fy = ScriptFailure("x", p), ScriptFailure("y", q)
    assert script_result_append(Passes((p,)), Passes((q,))) == Passes((p, q))
    assert script_result_append(Passes((p,)), Fails((q,), (fx,))) == Fails((p, q), (fx,))
    assert script_result_append(Fails((p,), (fx,)), Passes((q,))) == Fails((p, q), (fx,))
    assert script_result_append(Fails((p,), (fx,)), Fails((q,), (fy,))) == Fails((p, q), (fx, fy))
    assert script_results_concat([]) == Passes(())
    # A failing script contributes no pwc: scriptFail sf = Fails [] (pure sf).
    assert script_results_concat([script_pass(p), script_fail(fy)]) == Fails((p,), (fy,))
    with pytest.raises(ValueError):
        Fails((p,), ())


# --- FakePlutusEvaluator ---------------------------------------------------------


def _fake() -> FakePlutusEvaluator:
    ok = GoldenScriptVerdict(b"\x01" * 28, Language.PlutusV3, ExUnits(10, 20), passes=True)
    bad = GoldenScriptVerdict(
        b"\x02" * 28, Language.PlutusV2, ExUnits(1, 2), passes=False, failure_message="boom"
    )
    return FakePlutusEvaluator(
        {
            b"tx-ok": GoldenTxVerdict(scripts=(ok,)),
            b"tx-mixed": GoldenTxVerdict(scripts=(ok, bad)),
            b"tx-collect": GoldenTxVerdict(collect_errors=(NoCostModel(Language.PlutusV1),)),
        },
        tx_id=lambda tx: tx,
    )


def test_fake_replays_recorded_verdicts():
    fake = _fake()
    pwcs = fake.collect_plutus_scripts_with_context(None, None, None, b"tx-ok", None)
    assert isinstance(fake.eval_plutus_scripts(pwcs), Passes)

    pwcs = fake.collect_plutus_scripts_with_context(None, None, None, b"tx-mixed", None)
    assert [p.script_hash for p in pwcs] == [b"\x01" * 28, b"\x02" * 28]
    res = fake.eval_plutus_scripts(pwcs)
    assert isinstance(res, Fails)
    assert [p.script_hash for p in res.pwcs] == [b"\x01" * 28]
    assert [f.message for f in res.failures] == ["boom"]

    errs = fake.collect_plutus_scripts_with_context(None, None, None, b"tx-collect", None)
    assert errs.errors == (NoCostModel(Language.PlutusV1),)


def test_fake_rejects_unknown_and_conflicting_entries():
    fake = _fake()
    with pytest.raises(KeyError):
        fake.collect_plutus_scripts_with_context(None, None, None, b"unknown", None)
    h = b"\x03" * 28
    with pytest.raises(ValueError, match="conflicting"):
        FakePlutusEvaluator(
            {
                b"a": GoldenTxVerdict(
                    scripts=(GoldenScriptVerdict(h, Language.PlutusV3, ExUnits(1, 1), True),)
                ),
                b"b": GoldenTxVerdict(
                    scripts=(GoldenScriptVerdict(h, Language.PlutusV3, ExUnits(1, 1), False),)
                ),
            },
            tx_id=lambda tx: tx,
        )
    with pytest.raises(ValueError):
        GoldenTxVerdict(
            scripts=(GoldenScriptVerdict(h, Language.PlutusV3, ExUnits(1, 1), True),),
            collect_errors=(NoCostModel(Language.PlutusV1),),
        )
