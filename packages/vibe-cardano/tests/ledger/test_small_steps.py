"""Interpreter semantics of the STS framework (Control.State.Transition.Extended).

Each test pins one clause of ``applyRuleInternal``/``applySTSInternal``
(vendor/cardano-ledger/libs/small-steps/src/Control/State/Transition/Extended.hs,
lines cited per test). These are regression pins of our port: small-steps'
own fixed cases (the ``GlobalSum`` spec: failure accumulation and the
validation policies) are ported in ``test_small_steps_examples.py`` (M7.4.1),
and the end-to-end Haskell evidence for failure order is the ApplyTxErr golden
and oracle comparison in m7.4.21.
"""

from __future__ import annotations

import pytest

from vibe.cardano.ledger.small_steps import (
    IRC,
    STS,
    TRC,
    VALIDATE_ALL,
    VALIDATE_NONE,
    ApplySTSOpts,
    AssertionException,
    AssertionPolicy,
    EventPolicy,
    PostCondition,
    PreCondition,
    STSFailures,
    ValidateSuchThat,
    apply_sts,
    apply_sts_opts,
    apply_sts_opts_result,
    reapply_sts,
    run_rule,
)

RETURN = EventPolicy.EVENT_POLICY_RETURN
OFF = AssertionPolicy.ASSERTIONS_OFF


class Sub(STS):
    name = "SUB"

    @classmethod
    def transition_rules(cls):
        def rule(r):
            ctx = r.judgment_context()
            r.check(ctx.signal >= 0, ("neg", ctx.signal))
            r.check(ctx.signal < 100, ("big", ctx.signal))
            r.tell_event(("sub-ev", ctx.signal))
            r.when_failure_free(lambda: r.tell_event("sub-free"))
            return ctx.state + ctx.signal

        return (rule,)


class Top(STS):
    name = "TOP"

    @classmethod
    def wrap_failed(cls, sub, failure):
        if sub is Sub:
            return ("SubFailure", failure)
        return super().wrap_failed(sub, failure)

    @classmethod
    def wrap_event(cls, sub, event):
        if sub is Sub:
            return ("SubEvent", event)
        return super().wrap_event(sub, event)

    @classmethod
    def transition_rules(cls):
        def rule(r):
            env, st, sig = (
                r.judgment_context().env,
                r.judgment_context().state,
                r.judgment_context().signal,
            )
            r.validate(["v1", "v2"] if env == "multi" else [])
            r.labeled(["static"], lambda: r.check(sig != 13, "unlucky"))
            r.tell_event("top-ev")
            st = r.trans(Sub, TRC(env, st, sig))
            r.check(st < 1000, "too-big")
            return r.if_failure_free(lambda: st, lambda: -1)

        return (rule,)


def test_success_and_events_in_emission_order():
    opts = ApplySTSOpts(OFF, VALIDATE_ALL, RETURN)
    (state, failures), events = apply_sts_opts(Top, opts, TRC("ok", 1, 2))
    assert (state, failures) == (3, ())
    # Writer appends (Extended.hs:732-734); sub events wrapped (Extended.hs:730).
    assert events == ("top-ev", ("SubEvent", ("sub-ev", 2)), ("SubEvent", "sub-free"))


def test_failures_are_prepended_newest_first():
    # Predicate: map orElse (reverse errs) <> fails (Extended.hs:711-716);
    # SubTrans: each wrapped sub failure prepended in order (Extended.hs:727-728).
    result = apply_sts(Top, TRC("multi", 1, -200))
    assert isinstance(result, STSFailures)
    assert result.failures == (("SubFailure", ("neg", -200)), "v2", "v1")


def test_sub_rule_sees_parent_failing():
    # SubTrans passes isFailingNow down (Extended.hs:722-723): whenFailureFree in
    # the sub rule is skipped once the parent has failed.
    opts = ApplySTSOpts(OFF, VALIDATE_ALL, RETURN)
    res = apply_sts_opts_result(Top, opts, TRC("multi", 1, 2))
    assert res.failures == ("v2", "v1")
    assert ("SubEvent", "sub-free") not in res.events
    assert res.state == -1  # ifFailureFree took the failing branch


def test_validate_none_skips_predicates_and_labels():
    # ValidateNone: Predicate -> pure val, Label -> pure val (Extended.hs:711-720, 738-742).
    assert reapply_sts(Top, TRC("multi", 1, 13)) == 14


def test_validate_such_that_filters_labels_only():
    # ValidateSuchThat runs Label subrules whose labels pass; plain predicates
    # still run (only ValidateNone skips them).
    not_static = ValidateSuchThat(lambda lbls: "static" not in lbls)
    state, failures = apply_sts_opts(
        Top, ApplySTSOpts(OFF, not_static, EventPolicy.EVENT_POLICY_DISCARD), TRC("ok", 1, 13)
    )
    assert (state, failures) == (14, ())
    state, failures = apply_sts_opts(
        Top, ApplySTSOpts(OFF, not_static, EventPolicy.EVENT_POLICY_DISCARD), TRC("multi", 1, 13)
    )
    assert failures == ("v2", "v1")


class TwoRules(STS):
    name = "TWO"

    @classmethod
    def transition_rules(cls):
        def first(r):
            r.fail_because("a")
            return "first"

        def second(r):
            r.check(r.judgment_context().signal, "b")
            return "second"

        return (first, second)


def test_success_or_first_failure():
    # successOrFirstFailure (Extended.hs:756-770).
    assert apply_sts(TwoRules, TRC(None, None, True)) == "second"
    s, f = apply_sts_opts(
        TwoRules,
        ApplySTSOpts(OFF, VALIDATE_ALL, EventPolicy.EVENT_POLICY_DISCARD),
        TRC(None, None, False),
    )
    assert (s, f) == ("first", ("a", "b"))


class Asserted(STS):
    name = "ASSERTED"
    assertions = (
        PreCondition("signal positive", lambda trc: trc.signal > 0),
        PostCondition("state even", lambda trc, st: st % 2 == 0),
    )

    @classmethod
    def transition_rules(cls):
        return (lambda r: r.judgment_context().signal,)

    @classmethod
    def initial_rules(cls):
        return (lambda r: r.judgment_context().env,)


def test_assertions_follow_policy():
    # globalAssertionPolicy = AssertionsOff in release builds (Extended.hs:636-642).
    assert apply_sts(Asserted, TRC(None, None, -1)) == -1
    every = ApplySTSOpts(
        AssertionPolicy.ASSERTIONS_ALL, VALIDATE_ALL, EventPolicy.EVENT_POLICY_DISCARD
    )
    with pytest.raises(AssertionException, match="signal positive"):
        apply_sts_opts(Asserted, every, TRC(None, None, -1))
    with pytest.raises(AssertionException, match="state even"):
        apply_sts_opts(Asserted, every, TRC(None, None, 3))
    assert apply_sts_opts(Asserted, every, TRC(None, None, 4)) == (4, ())


def test_initial_rules_and_run_rule():
    assert apply_sts(Asserted, IRC("genesis")) == "genesis"
    result, failures = run_rule(Top, TRC("ok", 0, 0), lambda r: r.fail_because("x") or 7)
    assert (result, failures) == (7, ("x",))


def test_validate_none_does_not_force_lazy_conditions():
    calls = []

    def rule(r):
        r.check(lambda: calls.append(1) or False, "never")
        return 0

    class Lazy(STS):
        name = "LAZY"

        @classmethod
        def transition_rules(cls):
            return (rule,)

    assert reapply_sts(Lazy, TRC(None, None, None)) == 0
    assert calls == []
    _ = VALIDATE_NONE
