"""plutus-ledger-api ``ParamName`` (m7.5.3) against Haskell.

* **golden**: the four ``ParamName`` enums are re-parsed from the vendored
  plutus 1.71.0.0 sources (``vendor/plutus/plutus-ledger-api/src/PlutusLedgerApi/V{1,2,3,4}/ParamName.hs``)
  and rendered with ``showParamName``'s rule; our tables must equal them in
  order. The cost-model-name golden file of plutus's own test suite
  (``CostModel/Params/CostModelParams/costModelParamNames.golden.txt``) must be
  a prefix of the PlutusV3 names.
* **unit**: the assertions of ``vendor/plutus/plutus-ledger-api/test/Spec/CostModelParams.hs``
  ported verbatim, and ``tagWithParamNames``'s three cases
  (``Common/ParamName.hs:86-112``). The ``mkEvaluationContext`` halves of the
  "context length" cases need the evaluation context (module 5.7).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from vibe.cardano.ledger.core.plutus.cost_models import CostModelApplyWarn
from vibe.cardano.ledger.core.plutus.language import Language
from vibe.cardano.plutus.ledger_api.param_name import (
    INT64_MAX_BOUND,
    param_names,
    read_param_name,
    show_param_name,
    tag_with_param_names,
    to_cost_model_params,
)

ROOT = Path(__file__).resolve().parents[5]
PLA = ROOT / "vendor/plutus/plutus-ledger-api"
PARAM_NAME_HS = {n: PLA / f"src/PlutusLedgerApi/V{n}/ParamName.hs" for n in (1, 2, 3, 4)}
COMMON_PARAM_NAME_HS = PLA / "src/PlutusLedgerApi/Common/ParamName.hs"
GOLDEN_NAMES = PLA / "CostModel/Params/CostModelParams/costModelParamNames.golden.txt"
COST_MODEL_INTERFACE_HS = (
    ROOT / "vendor/plutus/plutus-core/plutus-core/src/PlutusCore/Evaluation/Machine/"
    "CostModelInterface.hs"
)

needs_vendor = pytest.mark.skipif(
    not PARAM_NAME_HS[1].exists(), reason="vendor/plutus submodule not checked out"
)

pytestmark = pytest.mark.unit

V1, V2, V3, V4 = Language.PlutusV1, Language.PlutusV2, Language.PlutusV3, Language.PlutusV4
LANGS = {1: V1, 2: V2, 3: V3, 4: V4}


def _haskell_constructors(n: int) -> list[str]:
    src = PARAM_NAME_HS[n].read_text()
    body = re.search(r"^data ParamName\s*\n(.*?)^\s*deriving", src, re.M | re.S).group(1)
    body = re.sub(r"--[^\n]*", "", body)
    return re.findall(r"[=|]\s*([A-Za-z][\w']*)", body)


def _lower_kebab(con: str) -> str:
    """``gshowParamName`` for a nullary constructor (Common/ParamName.hs:67-75)."""
    return con[0].lower() + con[1:].replace("'", "-")


# --- golden ----------------------------------------------------------------------


@pytest.mark.golden
@needs_vendor
@pytest.mark.parametrize("n", [1, 2, 3, 4])
def test_param_names_equal_vendored_enum(n):
    """Our names, in order, are ``showParamName <$> enumerate @V<n>.ParamName``."""
    assert param_names(LANGS[n]) == tuple(_lower_kebab(c) for c in _haskell_constructors(n))


@pytest.mark.golden
@needs_vendor
def test_show_param_name_rule_matches_haskell():
    """The kebab rule we applied is the one in ``GIsParamName`` (lower head, ``'`` to ``-``)."""
    src = COMMON_PARAM_NAME_HS.read_text()
    assert "lowerKebab (h : t) = toLower h : fmap maybeKebab t" in src
    assert "maybeKebab '\\'' = '-'" in src
    assert "maybeKebab c = c" in src


@pytest.mark.golden
@needs_vendor
def test_cost_model_param_names_golden_is_prefix_of_v3():
    """``nestedGoldenVsTextPredM "costModelParamNames" ... Text.isPrefixOf`` (Spec/CostModelParams.hs:121-125).

    New parameter names may only be appended: the frozen golden must be a
    prefix of ``Text.unlines (map showParamName v3_ParamNames)``.
    """
    golden = GOLDEN_NAMES.read_text()
    current = "".join(f"{name}\n" for name in param_names(V3))
    assert golden
    assert current.startswith(golden)


@pytest.mark.golden
@needs_vendor
def test_cost_model_apply_warn_matches_haskell():
    """``CostModelApplyWarn`` constructors and ``Pretty`` text (CostModelInterface.hs:255-286)."""
    src = COST_MODEL_INTERFACE_HS.read_text()
    body = re.search(r"^data CostModelApplyWarn(.*?)^\S", src, re.M | re.S).group(1)
    assert re.findall(r"(CM\w+Warn) \{cmExpected :: !Int, cmActual :: !Int\}", body) == [
        "CMTooManyParamsWarn",
        "CMTooFewParamsWarn",
    ]
    assert 'preamble = "applyParams warn:"' in src
    for kind, what in (("CMTooManyParamsWarn", "Too many"), ("CMTooFewParamsWarn", "Too few")):
        assert f'"{what} cost model parameters passed, expected"' in src
        assert str(CostModelApplyWarn(kind, 3, 4)) == (
            f"applyParams warn: {what} cost model parameters passed, expected 3 but got 4"
        )


# --- unit: Spec/CostModelParams.hs, ported ------------------------------------------


def test_length():
    """``length`` (Spec/CostModelParams.hs:43-47)."""
    assert len(param_names(V1)) == 351
    assert len(param_names(V2)) == 351
    assert len(param_names(V3)) == 369
    assert len(param_names(V4)) == 369


@pytest.mark.parametrize("ll", [V1, V2, V3, V4])
def test_tripping_param_name(ll):
    """``tripping paramname``: ``readParamName (showParamName p) == Just p`` (:48-60)."""
    for i, name in enumerate(param_names(ll)):
        assert show_param_name(ll, i) == name
        assert read_param_name(ll, show_param_name(ll, i)) == i
    assert read_param_name(ll, "nonExistent-cpu-arguments") is None
    # ``toEnum`` outside ``[minBound .. maxBound]`` is an error in Haskell.
    with pytest.raises(IndexError):
        show_param_name(ll, len(param_names(ll)))
    with pytest.raises(IndexError):
        show_param_name(ll, -1)


def test_cost_model_parameters():
    """``cost model parameters`` (Spec/CostModelParams.hs:104-119)."""

    def subset(a, b):
        return set(param_names(a)) <= set(param_names(b))

    def equal(a, b):
        return subset(a, b) and subset(b, a)

    assert equal(V1, V2), "v1 params is not equal to v2 params"
    assert not subset(V1, V3) and not subset(V3, V1), "v1 params and v3 params are comparable"
    assert not subset(V2, V3) and not subset(V3, V2), "v2 params and v3 params are comparable"
    assert equal(V3, V4), "v3 params is not equal to v4 params"


@pytest.mark.parametrize("ll", [V3, V4])
def test_more_params_warns(ll):
    """``larger number of params did not warn`` (:81-88, :96-103), at ``tagWithParamNames``.

    ``mkEvaluationContext`` reports exactly ``[CMTooManyParamsWarn n (n + 1)]``
    for ``n + 1`` values; that warning comes from ``tagWithParamNames``, and the
    extra value is dropped.
    """
    n = len(param_names(ll))
    values = list(range(n)) + [1]
    tagged, warns = tag_with_param_names(ll, values)
    assert warns == [CostModelApplyWarn("CMTooManyParamsWarn", n, n + 1)]
    assert tagged == list(zip(param_names(ll), range(n), strict=True))


@pytest.mark.parametrize("ll", [V1, V2, V3, V4])
def test_exact_params_no_warning(ll):
    """``EQ -> pure (zip paramNames ledgerParams)`` (Common/ParamName.hs:100-102)."""
    values = [7 * i for i in range(len(param_names(ll)))]
    tagged, warns = tag_with_param_names(ll, values)
    assert warns == []
    assert [v for _, v in tagged] == values
    assert to_cost_model_params(tagged) == dict(zip(param_names(ll), values, strict=True))


def test_too_few_params_padded_with_int64_max():
    """``GT ->`` warn and pad with ``maxBound :: Int64`` (Common/ParamName.hs:108-112).

    The ledger's initial PlutusV3 cost model has 251 values against 369
    names, so this branch is live on every Conway chain.
    """
    tagged, warns = tag_with_param_names(V3, list(range(251)))
    assert warns == [CostModelApplyWarn("CMTooFewParamsWarn", 369, 251)]
    assert len(tagged) == 369
    assert [v for _, v in tagged[:251]] == list(range(251))
    assert all(v == INT64_MAX_BOUND == 2**63 - 1 for _, v in tagged[251:])
