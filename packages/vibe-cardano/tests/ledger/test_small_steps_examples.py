"""The small-steps ``Examples`` test suite, ported (M7.4.1).

cardano-ledger 8af7a3a9 ``libs/small-steps/test``: ``Main.hs`` runs three example
systems. Their fixed cases are ported here against vibe's interpreter
(``vibe.cardano.ledger.small_steps``, Control.State.Transition.Extended):

* ``Examples/GlobalSum.hs`` (``GSUM``, the hspec ``spec`` at :54-91): a sum whose
  ``+`` comes from the ``BaseM`` reader (``liftSTS``), with one labeled and one
  unlabeled ``?!`` on ``sum xs /= 56`` and a lazy event that must never be forced.
  These are the suite's only fixed vectors, and they pin failure accumulation (both
  predicates report, in order) and the validation policies (``ValidateSuchThat``
  drops the labeled clause, ``ValidateNone`` skips both and returns the state).
* ``Examples/Sum.hs`` (``SUM``, :20-37): ``initialRules = [pure 0]`` and
  ``st + sum xs``. Its three properties (``prop_qc_Bounded``,
  ``prop_qc_Classified``, ``prop_qc_onlyValidSignalsAreGenerated``) exercise the
  QuickCheck trace generators of ``small-steps:testlib``, which vibe does not port;
  the rule's own answers are checked on fixed signals.
* ``Examples/CommitReveal.hs``: both properties are ``expectFailure`` checks of the
  same trace generators (that a counterexample is found), so there is nothing of
  the interpreter to port from them.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import reduce

import pytest

from vibe.cardano.ledger.small_steps import (
    IRC,
    STS,
    TRC,
    VALIDATE_ALL,
    VALIDATE_NONE,
    ApplySTSOpts,
    AssertionPolicy,
    EventPolicy,
    STSFailures,
    ValidateSuchThat,
    apply_sts,
    apply_sts_opts_either,
)

pytestmark = pytest.mark.unit

NO_FAILURE = "NoFailure"  # data NoFailure = NoFailure (GlobalSum.hs:27)


@dataclass(frozen=True)
class Ops:
    """``newtype Ops = Ops {opSum :: [Int] -> Int}`` (GlobalSum.hs:19-21): the ``BaseM`` reader."""

    op_sum: Callable[[list[int]], int]


class _ForcedEvent(Exception):
    pass


class LazyErrorEvent:
    """``ErrorEvent (error "Event has been evaluated!")`` (GlobalSum.hs:48).

    Haskell's event is a thunk that crashes when forced. Here any look at it
    (equality, hashing, text) raises, so a test passes only if the interpreter
    stores the event without inspecting it.
    """

    def _forced(self, *_args: object) -> None:
        raise _ForcedEvent("Event has been evaluated!")

    __eq__ = __hash__ = __repr__ = __str__ = __bool__ = _forced  # type: ignore[assignment]


class GSUM(STS):
    """``instance STS GSUM`` (GlobalSum.hs:29-52)."""

    name = "GSUM"

    @classmethod
    def initial_rules(cls):
        return (lambda _r: 0,)

    @classmethod
    def transition_rules(cls):
        def rule(r):
            ctx = r.judgment_context()
            xs = ctx.signal
            total = r.lift_sts(lambda ops: ops.op_sum(xs))
            r.tell_event(LazyErrorEvent())
            r.labeled(["testLabel"], lambda: r.check(total != 56, NO_FAILURE))
            r.check(total != 56, NO_FAILURE)
            return ctx.state + total

        return (rule,)


def _fold(op: Callable[[int, int], int], start: int) -> Ops:
    """``Ops (F.foldl' op start)``."""
    return Ops(lambda xs: reduce(op, xs, start))


INPUTS = list(range(1, 11))  # inputs = [1 .. 10] (GlobalSum.hs:68)
CTX = TRC((), 0, INPUTS)  # ctx = TRC ((), 0, inputs)


def _with_lbl_sum(vp: object) -> object:
    """``withLblSum vp`` (GlobalSum.hs:71-80): ``right fst``, base ``Ops (foldl' (+) 1)``."""
    opts = ApplySTSOpts(AssertionPolicy.ASSERTIONS_OFF, vp, EventPolicy.EVENT_POLICY_RETURN)
    result = apply_sts_opts_either(GSUM, opts, CTX, _fold(lambda a, b: a + b, 1))
    if isinstance(result, STSFailures):
        return list(result.failures)
    state, _events = result
    return state


def test_gsum_sum():
    """``it "Sum" $ withSum `shouldBe` Right 55`` (GlobalSum.hs:57)."""
    assert apply_sts(GSUM, CTX, _fold(lambda a, b: a + b, 0)) == 55


def test_gsum_product():
    """``it "Product" $ withProduct `shouldBe` Right 3628800`` (GlobalSum.hs:58, 82)."""
    assert apply_sts(GSUM, CTX, _fold(lambda a, b: a * b, 1)) == 3628800


def test_gsum_lazy_events_sum():
    """``it "Sum/Lazy Events"``: ``EPReturn`` keeps the event unforced, ``Right 55`` (:59, 83-91)."""
    opts = ApplySTSOpts(
        AssertionPolicy.ASSERTIONS_OFF, VALIDATE_ALL, EventPolicy.EVENT_POLICY_RETURN
    )
    state, events = apply_sts_opts_either(GSUM, opts, CTX, _fold(lambda a, b: a + b, 0))
    assert state == 55
    assert len(events) == 1 and type(events[0]) is LazyErrorEvent


def test_gsum_validate_filtered():
    """``Sum/Validate`` "Filtered": the labeled clause is skipped, ``Left [NoFailure]`` (:61-62)."""
    assert _with_lbl_sum(ValidateSuchThat(lambda lbls: "testLabel" not in lbls)) == [NO_FAILURE]


def test_gsum_validate_unfiltered():
    """``Sum/Validate`` "Unfiltered": both predicates fail, ``Left [NoFailure, NoFailure]`` (:63-64)."""
    assert _with_lbl_sum(ValidateSuchThat(lambda _lbls: True)) == [NO_FAILURE, NO_FAILURE]


def test_gsum_validate_none():
    """``Sum/Validate`` "None": no predicate runs, ``Right 56`` (:65-66)."""
    assert _with_lbl_sum(VALIDATE_NONE) == 56


class SUM(STS):
    """``instance STS SUM`` (Sum.hs:22-37): no predicate, ``st + sum xs``."""

    name = "SUM"

    @classmethod
    def initial_rules(cls):
        return (lambda _r: 0,)

    @classmethod
    def transition_rules(cls):
        def rule(r):
            ctx = r.judgment_context()
            return ctx.state + sum(ctx.signal)

        return (rule,)


@pytest.mark.parametrize(
    ("state", "signal", "expected"),
    [(0, [], 0), (0, [1, -3, 3], 1), (7, [-3, -3, -3], -2), (-5, [3] * 100, 295)],
)
def test_sum_rule(state, signal, expected):
    """``SUM``'s transition ``st + sum xs`` on fixed signals (Sum.hs:33-37).

    The elements are in ``sigGen``'s ``-3 .. 3`` (Sum.hs:39-43); the empty signal is
    outside its ``1 .. 100`` lengths and checks only the rule's arithmetic.
    """
    assert apply_sts(SUM, TRC((), state, signal)) == expected


def test_sum_initial_state():
    """``initialRules = [pure 0]`` (Sum.hs:31)."""
    assert apply_sts(SUM, IRC(())) == 0
