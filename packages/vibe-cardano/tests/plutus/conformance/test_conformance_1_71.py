"""The plutus 1.71.0.0 conformance corpus, run as Haskell's runner runs it.

The corpus is ``vendor/plutus/plutus-conformance/test-cases/uplc/evaluation``
at the plutus pin (tag ``1.71.0.0``, the plutus that cardano-node 11.2.4
links). The evaluator is the CEK machine of the uplc fork at the
``vendor/uplc`` pin, which vibe reaches through ``vibe.cardano.core_types``;
tests may import ``uplc`` directly.

Haskell counterpart (plutus-conformance 1.71.0.0):

* ``haskell/Spec.hs``: ``runUplcEvalTests (mkCekEvaluator runCekNoEmit)``
  with ``failingEvaluationTests = []`` and ``failingBudgetTests = []``. No
  case may fail, so this file has no skips and no expected failures: a
  disagreement goes in ``tests/conformance/divergences/plutus.toml`` as a
  strict xfail with its ``raises``.
* ``src/PlutusConformance/CekEvaluator.hs`` (``mkCekEvaluator``): counting
  mode (no budget limit), the parameters of ``def :: BuiltinSemanticsVariant
  DefaultFun`` = ``maxBound`` = variant G (``Builtins.hs:2564-2565``) built
  from ``defaultCostModelParamsForTesting`` = cost model E
  (``ExBudgetingDefaults.hs:159``), and ``defaultCaserBuiltinFor newestPV``.
  A free variable is a ``DecodeError`` ("for consistency with the flat
  decoder"), checked before evaluating.
* ``src/PlutusConformance/Common.hs``: ``discoverTests`` (one input file per
  leaf directory, named after it; ``.flat`` may be missing only under
  ``dirsWithNoFlatFiles``), ``getInputProg`` (``looksLikeUplcProgram``, an
  empty ``.flat`` is a parse error), ``getTestedValue``, ``expectedToProg``,
  ``decodeFlatExpected``, ``compareAlphaEq`` (failure markers must be equal,
  programs alpha-equivalent) and ``testForBudget`` (the pretty-printed budget,
  or the failure marker, equals ``.budget.expected``).

Haskell runs the tree once per ``--format`` (textual and flat), each with an
evaluation and a budget test. The tiers here:

* ``eval`` and ``budget``: the ``.uplc`` input (``--format=textual``);
* ``flat`` and ``flat_budget``: the ``.flat`` input (``--format=flat``),
  compared with ``.flat.expected`` and ``.budget.expected``;
* ``flat_codec``: vibe's own check of the encoder: the decoded ``.flat`` is
  alpha-equivalent to the ``.uplc`` text, and both ``.flat`` and a program
  ``.flat.expected`` re-encode to the identical bytes (``encodeFlatProg``).

Only the exceptions the pinned uplc raises for a rejected input
(``SyntaxError`` from the parser, ``FreeVariableError``,
``FlatDecodeError``) count as a parse/decode error; any other exception is a
bug and fails the test. Likewise only the machine's own ``RuntimeError``
failures count as an evaluation failure: another exception class, or a
``NotImplementedError``, ``RecursionError`` or ``MemoryError`` anywhere in the
cause chain, fails the test (``_check_evaluation_failure``).
"""

from __future__ import annotations

from copy import copy
from pathlib import Path
from typing import NamedTuple

import pytest
from uplc.ast import Lambda, Program
from uplc.cost_model import (
    default_builtin_cost_model_for_testing,
    default_cek_machine_cost_model_for_testing,
)
from uplc.flat_decoder import FlatDecodeError, decode_program
from uplc.flat_encoder import encode_program
from uplc.semantics import NEWEST_SEMANTICS_VARIANT
from uplc.tools import dumps, parse
from uplc.tools import eval as uplc_eval
from uplc.transformer.debrujin_variables import (
    DeBrujinVariableTransformer,
    FreeVariableError,
)
from uplc.util import NodeTransformer

from vibe.cardano.core_types import Budget

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

ROOT = Path(__file__).resolve().parents[5]
PLUTUS = ROOT / "vendor" / "plutus"
CONFORMANCE = PLUTUS / "plutus-conformance"
CORPUS = CONFORMANCE / "test-cases" / "uplc" / "evaluation"
PLUTUS_VERSION = "1.71.0.0"

# shownParseError / shownEvaluationFailure (Common.hs:74-80).
PARSE_ERROR = "parse/decode error"
EVALUATION_FAILURE = "evaluation failure"

# dirsWithNoFlatFiles (Common.hs:149-153), relative to the corpus root.
DIRS_WITH_NO_FLAT_FILES = ("builtin/parser", "term/parser")

#: Counting mode: the runner sets no budget limit (CekEvaluator.hs:62-70), so
#: this budget is never exhausted.
UNLIMITED_BUDGET = Budget(cpu=1 << 256, memory=1 << 256)


def _leaf_dirs() -> list[Path]:
    """Test-case directories: those with no subdirectory (``discoverTests``)."""
    if not CORPUS.is_dir():
        return []
    return sorted(
        d for d in CORPUS.rglob("*") if d.is_dir() and not any(c.is_dir() for c in d.iterdir())
    )


CASES = _leaf_dirs()


def case_id(case: Path) -> str:
    return case.relative_to(CORPUS).as_posix()


def _file(case: Path, suffix: str) -> Path:
    return case / f"{case.name}{suffix}"


FLAT_CASES = [c for c in CASES if _file(c, ".flat").exists()]


def _params(cases: list[Path]) -> list:
    return [pytest.param(c, id=case_id(c)) for c in cases]


# --- Programs and alpha-equivalence --------------------------------------


class _BlankBinders(NodeTransformer):
    """Erase lambda binder names, which de Bruijn indices make irrelevant."""

    def visit_Lambda(self, node: Lambda) -> Lambda:
        nc = copy(node)
        nc.var_name = "_"
        nc.term = self.visit(node.term)
        return nc


def _alpha_key(program: Program) -> str:
    """A text that two programs share iff they are alpha-equivalent.

    Haskell's ``Eq (Program Name ...)`` compares the version and the terms up
    to renaming. The key is the program with de Bruijn indices for variables
    and blank binders, printed by uplc's deterministic printer: constants,
    their types and the version are compared as printed, with no layout
    normalisation.
    """
    return dumps(_BlankBinders().visit(DeBrujinVariableTransformer().visit(program)))


def _looks_like_uplc_program(text: str) -> bool:
    """``looksLikeUplcProgram`` (Common.hs:276-304)."""

    def drop(s: str) -> str:
        while True:
            s = s.lstrip()
            if s.startswith("--"):
                nl = s.find("\n")
                s = "" if nl < 0 else s[nl:]
            elif s.startswith("{-"):
                s = _drop_block_comment(s[2:])
            else:
                return s

    rest = drop(text)
    return rest.startswith("(") and drop(rest[1:]).startswith("program")


def _drop_block_comment(s: str) -> str:
    """Skip past an open nested ``{- -}`` comment (``Lex.skipBlockCommentNested``)."""
    depth, i = 1, 0
    while depth and i < len(s):
        if s.startswith("{-", i):
            depth, i = depth + 1, i + 2
        elif s.startswith("-}", i):
            depth, i = depth - 1, i + 2
        else:
            i += 1
    return s[i:]


# --- getInputProg / getTestedValue ----------------------------------------


class _Outcome(NamedTuple):
    """``Either Text (UplcProg, ExBudget)``: a failure marker, or result and budget."""

    failure: str | None
    program: Program | None = None
    cpu: int = 0
    mem: int = 0


def _input_textual(case: Path) -> Program | str:
    """``getInputProg Textual``: the program, or ``shownParseError``."""
    text = _file(case, ".uplc").read_text(encoding="utf-8")
    if not _looks_like_uplc_program(text):
        return PARSE_ERROR
    try:
        return parse(text)
    except SyntaxError:
        return PARSE_ERROR


def _decode_flat(raw: bytes) -> Program:
    """``decodeFlatProg``: ``unflat`` of an ``UnrestrictedProgram``, named.

    Strict (nothing after the final filler) and un-de-Bruijned, so a free
    variable raises ``FreeVariableError`` (a ``FlatDecodeError``).
    """
    return decode_program(raw)


def _input_flat(case: Path) -> Program | str:
    """``getInputProg Flat``: an empty file or a failed decode is a parse error."""
    raw = _file(case, ".flat").read_bytes()
    if not raw:
        return PARSE_ERROR
    try:
        return _decode_flat(raw)
    except FlatDecodeError:
        return PARSE_ERROR


#: Exceptions that are a defect of the Python machine, never a
#: ``CekEvaluationException``, wherever they appear in the cause chain.
_MACHINE_DEFECTS = (NotImplementedError, RecursionError, MemoryError)


def _check_evaluation_failure(error: Exception) -> None:
    """Fail the test unless ``error`` is one of the machine's evaluation failures.

    The machine at the ``vendor/uplc`` pin catches every exception and returns
    it as the result (PLU-13, fixed on fork master by uplc#16). Its own
    failures (``error``, a stuck term, a failing builtin, budget exhaustion)
    are all ``RuntimeError``, the builtins' wrapped with the cause; an
    exception of any other class escaped from the machine's code, and
    counting it as Haskell's ``EvalFailure`` would hide a bug behind an
    expected ``evaluation failure``.
    """
    chain: list[BaseException] = []
    e: BaseException | None = error
    while e is not None and e not in chain:
        chain.append(e)
        e = e.__cause__
    if not isinstance(error, RuntimeError) or any(isinstance(x, _MACHINE_DEFECTS) for x in chain):
        pytest.fail(f"uplc machine defect, not an evaluation failure: {error!r}")


def _evaluate(program: Program) -> _Outcome:
    """``mkCekEvaluator runCekNoEmit`` at variant G with cost model E."""
    try:
        DeBrujinVariableTransformer().visit(program)
    except FreeVariableError:
        # UPLC.deBruijnTerm fails: DecodeError, shown as shownParseError.
        return _Outcome(PARSE_ERROR)
    computed = uplc_eval(
        program,
        budget=UNLIMITED_BUDGET,
        cek_machine_cost_model=default_cek_machine_cost_model_for_testing(),
        builtin_cost_model=default_builtin_cost_model_for_testing(),
        semantics_variant=NEWEST_SEMANTICS_VARIANT,
        # builtin_caser=None: defaultCaserBuiltinFor newestPV (program version).
    )
    result = computed.result
    if isinstance(result, Exception):
        _check_evaluation_failure(result)
        return _Outcome(EVALUATION_FAILURE)
    # The machine returns values with their environments; the printer
    # discharges them, so the result is re-read from its printed form.
    discharged = parse(dumps(Program(program.version, result)))
    return _Outcome(None, discharged, computed.cost.cpu, computed.cost.memory)


def _tested(program: Program | str) -> _Outcome:
    """``getTestedValue``."""
    if isinstance(program, str):
        return _Outcome(program)
    return _evaluate(program)


# --- Golden values --------------------------------------------------------


def _expected_textual(case: Path) -> Program | str:
    """``expectedToProg``: a program, or the file's text as the failure."""
    text = _file(case, ".uplc.expected").read_text(encoding="utf-8")
    if not _looks_like_uplc_program(text):
        return text
    try:
        return parse(text)
    except SyntaxError:
        return text


def _expected_flat(case: Path) -> Program | str:
    """``decodeFlatExpected``: a failure marker, or the decoded program."""
    raw = _file(case, ".flat.expected").read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = None
    if text in (PARSE_ERROR, EVALUATION_FAILURE):
        return text
    try:
        return _decode_flat(raw)
    except FlatDecodeError as e:
        return str(e)


def _compare_alpha_eq(expected: Program | str, tested: _Outcome) -> None:
    """``compareAlphaEq``: equal failure texts, or alpha-equivalent programs."""
    if isinstance(expected, str):
        # (Left, Left) must be the same text. (Left, Right) passes in Haskell
        # only when the text is the program as Haskell prints it, which
        # happens when Haskell's parser cannot read its own output; uplc's
        # printer differs, so here it is always a mismatch.
        assert tested.failure == expected, f"expected {expected!r}, got " + (
            tested.failure if tested.failure else dumps(tested.program)
        )
        return
    assert tested.failure is None, f"failed with {tested.failure!r}, expected {dumps(expected)}"
    assert _alpha_key(tested.program) == _alpha_key(expected), (
        f"result mismatch\n  expected: {dumps(expected)}\n  actual:   {dumps(tested.program)}"
    )


def _pretty_budget(tested: _Outcome) -> str:
    """``prettyEither`` in ``testForBudget``: ``pretty ExBudget`` or the marker."""
    if tested.failure is not None:
        return tested.failure
    return f"({{cpu: {tested.cpu}\n| mem: {tested.mem}}})"


# --- Corpus shape (discoverTests) -----------------------------------------


def test_plutus_pin_is_1_71():
    """The corpus is plutus 1.71.0.0's, as cardano-node 11.2.4 links."""
    cabal = (PLUTUS / "plutus-core" / "plutus-core.cabal").read_text()
    version = next(
        line.split(":", 1)[1].strip() for line in cabal.splitlines() if line.startswith("version:")
    )
    assert version == PLUTUS_VERSION


def test_corpus_is_present():
    assert len(CASES) >= 1000, f"{CORPUS} has {len(CASES)} cases"


def test_corpus_shape():
    """``discoverTests``: one input per case, named after its directory."""
    problems = []
    for case in CASES:
        cid = case_id(case)
        for ext in (".uplc", ".flat"):
            inputs = [p.name for p in case.iterdir() if p.suffix == ext]
            if len(inputs) > 1:
                problems.append(f"{cid}: more than one {ext} file")
            elif inputs and inputs[0] != f"{case.name}{ext}":
                problems.append(f"{cid}: found {inputs[0]}")
            elif not inputs and (
                ext == ".uplc"
                or not any(cid == d or cid.startswith(d + "/") for d in DIRS_WITH_NO_FLAT_FILES)
            ):
                problems.append(f"{cid}: input file {case.name}{ext} missing")
    assert not problems, "\n".join(problems)


# --- --format=textual -----------------------------------------------------


@pytest.mark.parametrize("case", _params(CASES))
def test_eval(case: Path):
    """``testForEval Textual``: the result against ``.uplc.expected``."""
    _compare_alpha_eq(_expected_textual(case), _tested(_input_textual(case)))


@pytest.mark.parametrize("case", _params(CASES))
def test_budget(case: Path):
    """``testForBudget Textual``: the budget (or failure) against ``.budget.expected``."""
    expected = _file(case, ".budget.expected").read_text(encoding="utf-8")
    assert _pretty_budget(_tested(_input_textual(case))) == expected


# --- --format=flat --------------------------------------------------------


@pytest.mark.parametrize("case", _params(FLAT_CASES))
def test_flat(case: Path):
    """``testForEval Flat``: the result against ``.flat.expected``."""
    _compare_alpha_eq(_expected_flat(case), _tested(_input_flat(case)))


@pytest.mark.parametrize("case", _params(FLAT_CASES))
def test_flat_budget(case: Path):
    """``testForBudget Flat``: the budget (or failure) against ``.budget.expected``."""
    expected = _file(case, ".budget.expected").read_text(encoding="utf-8")
    assert _pretty_budget(_tested(_input_flat(case))) == expected


@pytest.mark.parametrize("case", _params(FLAT_CASES))
def test_flat_codec(case: Path):
    """The flat codec: decode agrees with the text, encode gives Haskell's bytes."""
    program = _input_flat(case)
    if isinstance(program, Program):
        source = _input_textual(case)
        assert isinstance(source, Program), "flat decodes, the text does not parse"
        assert _alpha_key(program) == _alpha_key(source)
        assert encode_program(program) == _file(case, ".flat").read_bytes()
    else:
        # Haskell rejects it too, or the flat tier fails: nothing to re-encode.
        assert _file(case, ".flat.expected").read_bytes() == PARSE_ERROR.encode()
    expected = _expected_flat(case)
    if isinstance(expected, Program):
        assert encode_program(expected) == _file(case, ".flat.expected").read_bytes()
        source_expected = _expected_textual(case)
        assert isinstance(source_expected, Program)
        assert _alpha_key(expected) == _alpha_key(source_expected)
