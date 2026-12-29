"""Control.State.Transition.Extended -- the small-steps STS framework.

Contract module (M7 rework plan §2.2, S4a row). Every ledger rule (UTXO,
UTXOW, LEDGER, BBODY, TICK, EPOCH, …) is an :class:`STS` subclass whose
transition rules are Python functions over a :class:`Rule` handle. The
handle offers the Haskell clauses (``judgmentContext``, ``?!``,
``failOnNonEmpty``, ``trans``, ``whenFailureFree``, ``labeled``,
``liftSTS``, ``tellEvent``) and the interpreter (``applySTSOpts`` and
friends) runs them with Haskell's failure-accumulation semantics.

Haskell: ``Control.State.Transition.Extended``
(vendor/cardano-ledger/libs/small-steps/src/Control/State/Transition/Extended.hs).

Mapping of the Haskell free-monad ``Rule`` onto Python:

* A Haskell ``Rule sts rtype a`` is a Python callable that takes a
  :class:`Rule` handle and returns ``a``. Clauses run in program order, as
  ``foldF runClause`` interprets them (Extended.hs:695-742).
* ``Validation (NonEmpty e) ()`` is a sequence of ``e``; empty means
  ``Success ()``.
* ``BaseM`` is the reader environment passed to the interpreter as ``base``
  (``Globals`` for ``ShelleyBase`` rules, ``None`` for ``Identity``);
  :meth:`Rule.lift_sts` gives rules access to it.
* ``Embed sub super`` is :meth:`STS.wrap_failed` / :meth:`STS.wrap_event` on
  the *super* rule, keyed by the sub rule's class.

Failure order is Haskell's exactly: ``applyRuleInternal`` keeps failures in
a list and *prepends* — a failing predicate prepends ``reverse errs``, a
sub-rule prepends its failures one by one — so the returned list is newest
first. Events are appended (oldest first). Both orders are observable on the
wire (``ApplyTxError`` CBOR) and are ported unchanged.
"""

from __future__ import annotations

import enum
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, Generic, Protocol, TypeVar

__haskell_api__ = "Control.State.Transition.Extended"

__all__ = [
    "GLOBAL_ASSERTION_POLICY",
    "IRC",
    "TRC",
    "VALIDATE_ALL",
    "VALIDATE_NONE",
    "ApplySTSOpts",
    "Assertion",
    "AssertionException",
    "AssertionPolicy",
    "AssertionViolation",
    "EventPolicy",
    "Label",
    "PostCondition",
    "PreCondition",
    "Rule",
    "STS",
    "STSFailures",
    "STSResult",
    "ValidateAll",
    "ValidateNone",
    "ValidateSuchThat",
    "ValidationPolicy",
    "apply_sts",
    "apply_sts_indifferently",
    "apply_sts_opts",
    "apply_sts_opts_either",
    "apply_sts_opts_result",
    "reapply_sts",
    "run_rule",
]

Env = TypeVar("Env")
St = TypeVar("St")
Sig = TypeVar("Sig")
T = TypeVar("T")
E = TypeVar("E")

#: ``type Label = String`` (Extended.hs:362-364).
Label = str


# ---------------------------------------------------------------------------
# Judgment contexts
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class IRC(Generic[Env]):
    """``newtype IRC sts = IRC (Environment sts)``: context of initial rules (Extended.hs:153-154)."""

    env: Env


@dataclass(frozen=True, slots=True)
class TRC(Generic[Env, St, Sig]):
    """``newtype TRC sts = TRC (Environment sts, State sts, Signal sts)`` (Extended.hs:156-157)."""

    env: Env
    state: St
    signal: Sig


# ---------------------------------------------------------------------------
# Policies and options
# ---------------------------------------------------------------------------


class AssertionPolicy(enum.Enum):
    """``AssertionPolicy`` (Extended.hs:515-524)."""

    ASSERTIONS_ALL = "AssertionsAll"
    ASSERTIONS_PRE = "AssertionsPre"
    ASSERTIONS_POST = "AssertionsPost"
    ASSERTIONS_OFF = "AssertionsOff"


#: ``globalAssertionPolicy``: ``AssertionsOff`` unless the ``STS_ASSERT`` CPP flag
#: is set, which release builds of cardano-node never set (Extended.hs:636-642).
GLOBAL_ASSERTION_POLICY = AssertionPolicy.ASSERTIONS_OFF


@dataclass(frozen=True, slots=True)
class ValidateAll:
    """``ValidateAll``: run every predicate (Extended.hs:526-529)."""


@dataclass(frozen=True, slots=True)
class ValidateNone:
    """``ValidateNone``: skip every predicate and every labeled clause."""


@dataclass(frozen=True, slots=True)
class ValidateSuchThat:
    """``ValidateSuchThat ([Label] -> Bool)``: run labeled clauses whose labels pass."""

    predicate: Callable[[Sequence[Label]], bool]


#: ``data ValidationPolicy = ValidateAll | ValidateNone | ValidateSuchThat ([Label] -> Bool)``.
ValidationPolicy = ValidateAll | ValidateNone | ValidateSuchThat

VALIDATE_ALL = ValidateAll()
VALIDATE_NONE = ValidateNone()


class EventPolicy(enum.Enum):
    """``EventPolicy`` / ``SingEP``: return or discard rule events (Extended.hs:282-284)."""

    EVENT_POLICY_RETURN = "EPReturn"
    EVENT_POLICY_DISCARD = "EPDiscard"


@dataclass(frozen=True, slots=True)
class ApplySTSOpts:
    """``ApplySTSOpts ep`` (Extended.hs:531-540)."""

    aso_assertions: AssertionPolicy
    aso_validation: ValidationPolicy
    aso_events: EventPolicy


@dataclass(frozen=True, slots=True)
class STSResult(Generic[St]):
    """``STSResult s`` (Extended.hs:555-559).

    ``failures`` is in the order the Haskell interpreter returns them.
    """

    state: St
    failures: tuple[Any, ...]
    events: tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class STSFailures:
    """The ``Left (NonEmpty (PredicateFailure s))`` of ``applySTSOptsEither``.

    ``failures`` is non-empty and in Haskell's order.
    """

    failures: tuple[Any, ...]

    def __post_init__(self) -> None:
        if not self.failures:
            raise ValueError("STSFailures holds a NonEmpty list")


# ---------------------------------------------------------------------------
# Assertions
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PreCondition:
    """``PreCondition String (TRC sts -> Bool)``: checked before the rule fires."""

    message: str
    condition: Callable[[TRC[Any, Any, Any]], bool]


@dataclass(frozen=True, slots=True)
class PostCondition:
    """``PostCondition String (TRC sts -> State sts -> Bool)``: checked on success."""

    message: str
    condition: Callable[[TRC[Any, Any, Any], Any], bool]


#: ``data Assertion sts`` (Extended.hs:184-189).
Assertion = PreCondition | PostCondition


@dataclass(frozen=True, slots=True)
class AssertionViolation:
    """``AssertionViolation sts`` (Extended.hs:191-196)."""

    sts: str
    msg: str
    ctx: TRC[Any, Any, Any]
    state: Any | None


class AssertionException(Exception):
    """``AssertionException``: thrown by ``applySTSOpts`` on a violated assertion."""

    def __init__(self, violation: AssertionViolation) -> None:
        super().__init__(f"AssertionViolation ({violation.sts}): {violation.msg}")
        self.violation = violation


# ---------------------------------------------------------------------------
# STS class
# ---------------------------------------------------------------------------


class STS:
    """``class STS a``: a state transition system (Extended.hs:210-269).

    Subclasses set :attr:`name` (the rule name, e.g. ``"LEDGER"``) and
    override :meth:`transition_rules`; :meth:`initial_rules` and
    :attr:`assertions` default to none. ``Environment``, ``State``,
    ``Signal``, ``PredicateFailure``, ``Event`` and ``BaseM`` are documented
    on each subclass.

    ``Embed sub super`` (Extended.hs:271-279) is expressed on the super rule:
    :meth:`wrap_failed` and :meth:`wrap_event` receive the sub rule's class.
    The default implements only ``instance Embed sts sts`` (identity).
    """

    name: ClassVar[str]
    assertions: ClassVar[Sequence[Assertion]] = ()

    @classmethod
    def initial_rules(cls) -> Sequence[Callable[[Rule], Any]]:
        """``initialRules``: functions of a :class:`Rule` over an :class:`IRC`."""
        return ()

    @classmethod
    def transition_rules(cls) -> Sequence[Callable[[Rule], Any]]:
        """``transitionRules``: functions of a :class:`Rule` over a :class:`TRC`."""
        raise NotImplementedError(f"{cls.__name__}.transition_rules")

    @classmethod
    def wrap_failed(cls, sub: type[STS], failure: Any) -> Any:
        """``wrapFailed @sub @cls``: lift a sub-rule predicate failure."""
        if sub is cls:
            return failure
        raise TypeError(f"no Embed {sub.__name__} {cls.__name__} instance")

    @classmethod
    def wrap_event(cls, sub: type[STS], event: Any) -> Any:
        """``wrapEvent @sub @cls``: lift a sub-rule event."""
        if sub is cls:
            return event
        raise TypeError(f"no Embed {sub.__name__} {cls.__name__} instance")


# ---------------------------------------------------------------------------
# The Rule handle (the clauses of the free monad)
# ---------------------------------------------------------------------------


class Rule(Protocol):
    """The clauses available inside a rule (``Rule sts rtype a``, Extended.hs:324-360).

    Transition rules are written as ``def rule(r: Rule) -> State``. Each
    method below is one Haskell combinator; the interpreter decides, as
    ``applyRuleInternal`` does, whether predicates and labeled clauses run.
    Conditions passed as callables are evaluated only when the predicate is
    actually checked (Haskell builds them lazily).
    """

    def judgment_context(self) -> Any:
        """``judgmentContext``: the :class:`TRC` (or :class:`IRC`) of this rule."""
        ...

    def lift_sts(self, f: Callable[[Any], T]) -> T:
        """``liftSTS``: run a ``BaseM`` action, i.e. ``f(base)``."""
        ...

    def check(self, cond: bool | Callable[[], bool], on_fail: Any) -> None:
        """``cond ?! onFail``."""
        ...

    def check_either(
        self, cond: E | None | Callable[[], E | None], on_fail: Callable[[E], Any]
    ) -> None:
        """``cond ?!: onFail`` where ``cond`` is the ``Left`` value or ``None`` for ``Right ()``.

        ``cond`` may be a thunk: like Haskell's lazy ``Either``, it is forced only when the
        predicate runs (never under ``ValidateNone``: the ``Predicate`` equation of
        ``runClause``, Extended.hs:715-717).
        """
        ...

    def fail_because(self, failure: Any) -> None:
        """``failBecause``."""
        ...

    def fail_on_just(self, cond: T | None, on_just: Callable[[T], Any]) -> None:
        """``failOnJust``."""
        ...

    def fail_on_non_empty(
        self, cond: Sequence[T], on_non_empty: Callable[[tuple[T, ...]], Any]
    ) -> None:
        """``failOnNonEmpty``: ``on_non_empty`` gets the elements in fold order."""
        ...

    def fail_on_non_empty_set(
        self, cond: Sequence[T] | frozenset[T], on_non_empty: Callable[[frozenset[T]], Any]
    ) -> None:
        """``failOnNonEmptySet``."""
        ...

    def fail_on_non_empty_map(
        self, cond: Mapping[Any, Any], on_non_empty: Callable[[Mapping[Any, Any]], Any]
    ) -> None:
        """``failOnNonEmptyMap``."""
        ...

    def validate(self, failures: Sequence[Any]) -> None:
        """``validate``: an empty sequence is ``Success ()``."""
        ...

    def validate_trans(self, t: Callable[[Any], Any], errors: Sequence[Any]) -> None:
        """``validateTrans``."""
        ...

    def validate_trans_labeled(
        self, t: Callable[[Any], Any], labels: Sequence[Label], errors: Sequence[Any]
    ) -> None:
        """``validateTransLabeled``."""
        ...

    def labeled(self, labels: Sequence[Label], subrule: Callable[[], None]) -> None:
        """``labeled``: run ``subrule`` only if the validation policy admits ``labels``."""
        ...

    def labeled_pred(self, labels: Sequence[Label], cond: bool, on_fail: Any) -> None:
        """``labeledPred``."""
        ...

    def labeled_pred_e(
        self, labels: Sequence[Label], cond: E | None, on_fail: Callable[[E], Any]
    ) -> None:
        """``labeledPredE``."""
        ...

    def if_failure_free(self, if_free: Callable[[], T], if_failing: Callable[[], T]) -> T:
        """``ifFailureFree``: branch on whether any predicate failure is recorded."""
        ...

    def when_failure_free(self, action: Callable[[], None]) -> None:
        """``whenFailureFree``."""
        ...

    def when_failure_free_default(self, default: T, action: Callable[[], T]) -> T:
        """``whenFailureFreeDefault``."""
        ...

    def trans(self, sub: type[STS], ctx: TRC[Any, Any, Any] | IRC[Any]) -> Any:
        """``trans``: run sub rule ``sub`` and embed its failures and events."""
        ...

    def trans_snoc_fold(
        self,
        self_sts: type[STS],
        step: type[STS],
        env: Any,
        state: Any,
        signals: Sequence[Any],
        step_ctx: Callable[[Any, Any, Any], TRC[Any, Any, Any]],
    ) -> Any:
        """The left-recursive self-``trans`` over a ``Seq``, run without Python recursion.

        Exactly what this rule body does, failure for failure and event for event::

            case signals of
              Empty -> pure state
              gamma :|> x -> do
                state' <- trans @self_sts $ TRC (env, state, gamma)
                trans @step $ step_ctx env state' x

        when ``self_sts``'s only transition rule is that body (Conway
        ``conwayCertsTransition``, Certs.hs:212-225). See :meth:`_RuleRunner.trans_snoc_fold`.
        """
        ...

    def tell_event(self, event: Any) -> None:
        """``tellEvent``."""
        ...

    def tell_events(self, events: Sequence[Any]) -> None:
        """``tellEvents``."""
        ...


# ---------------------------------------------------------------------------
# Interpreter (applyRuleInternal / applySTSInternal, Extended.hs:680-850)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Opts:
    assertions: AssertionPolicy
    validation: ValidationPolicy
    events: EventPolicy


class _RuleRunner:
    """One ``applyRuleInternal`` run: the ``StateT ([PredicateFailure], [Event])`` state.

    Haskell: Extended.hs:680-742. ``failures`` is the Haskell list (head at
    index 0); ``events`` accumulates in emission order.
    """

    __slots__ = ("_already_failing", "_base", "_ctx", "_opts", "_sts", "events", "failures")

    def __init__(
        self,
        sts: type[STS],
        ctx: TRC[Any, Any, Any] | IRC[Any],
        base: Any,
        opts: _Opts,
        already_failing: bool,
    ) -> None:
        self._sts = sts
        self._ctx = ctx
        self._base = base
        self._opts = opts
        self._already_failing = already_failing
        self.failures: list[Any] = []
        self.events: list[Any] = []

    # isFailing (Extended.hs:697-704)
    def _is_failing(self) -> bool:
        return self._already_failing or bool(self.failures)

    # validateIf (Extended.hs:738-742)
    def _validate_if(self, labels: Sequence[Label]) -> bool:
        vp = self._opts.validation
        if isinstance(vp, ValidateAll):
            return True
        if isinstance(vp, ValidateNone):
            return False
        return vp.predicate(list(labels))

    # runClause (Predicate ...) (Extended.hs:711-716)
    def _predicate(self, errs: Callable[[], Sequence[Any]], or_else: Callable[[Any], Any]) -> None:
        if isinstance(self._opts.validation, ValidateNone):
            return
        es = list(errs())
        if es:
            self.failures[:0] = [or_else(e) for e in reversed(es)]

    # -- clauses ------------------------------------------------------------

    def judgment_context(self) -> Any:
        return self._ctx

    def lift_sts(self, f: Callable[[Any], T]) -> T:
        return f(self._base)

    def check(self, cond: bool | Callable[[], bool], on_fail: Any) -> None:
        def errs() -> list[Any]:
            ok = cond() if callable(cond) else cond
            return [] if ok else [on_fail]

        self._predicate(errs, _identity)

    def check_either(self, cond: Any, on_fail: Callable[[Any], Any]) -> None:
        def errs() -> list[Any]:
            c = cond() if callable(cond) else cond
            return [] if c is None else [c]

        self._predicate(errs, on_fail)

    def fail_because(self, failure: Any) -> None:
        self.check(False, failure)

    def fail_on_just(self, cond: Any, on_just: Callable[[Any], Any]) -> None:
        self._predicate(lambda: [] if cond is None else [on_just(cond)], _identity)

    def fail_on_non_empty(self, cond: Sequence[Any], on_non_empty: Callable[..., Any]) -> None:
        def errs() -> list[Any]:
            xs = tuple(cond)
            return [on_non_empty(xs)] if xs else []

        self._predicate(errs, _identity)

    def fail_on_non_empty_set(self, cond: Any, on_non_empty: Callable[..., Any]) -> None:
        def errs() -> list[Any]:
            xs = frozenset(cond)
            return [on_non_empty(xs)] if xs else []

        self._predicate(errs, _identity)

    def fail_on_non_empty_map(
        self, cond: Mapping[Any, Any], on_non_empty: Callable[..., Any]
    ) -> None:
        self._predicate(lambda: [on_non_empty(cond)] if cond else [], _identity)

    def validate(self, failures: Sequence[Any]) -> None:
        self._predicate(lambda: failures, _identity)

    def validate_trans(self, t: Callable[[Any], Any], errors: Sequence[Any]) -> None:
        self._predicate(lambda: errors, t)

    def validate_trans_labeled(
        self, t: Callable[[Any], Any], labels: Sequence[Label], errors: Sequence[Any]
    ) -> None:
        self.labeled(labels, lambda: self.validate_trans(t, errors))

    def labeled(self, labels: Sequence[Label], subrule: Callable[[], None]) -> None:
        if not labels:
            raise ValueError("labels is a NonEmpty Label list")
        if self._validate_if(labels):
            subrule()

    def labeled_pred(self, labels: Sequence[Label], cond: bool, on_fail: Any) -> None:
        self.labeled(labels, lambda: self.check(cond, on_fail))

    def labeled_pred_e(
        self, labels: Sequence[Label], cond: Any, on_fail: Callable[[Any], Any]
    ) -> None:
        self.labeled(labels, lambda: self.check_either(cond, on_fail))

    def if_failure_free(self, if_free: Callable[[], T], if_failing: Callable[[], T]) -> T:
        return if_failing() if self._is_failing() else if_free()

    def when_failure_free(self, action: Callable[[], None]) -> None:
        self.if_failure_free(action, lambda: None)

    def when_failure_free_default(self, default: T, action: Callable[[], T]) -> T:
        return self.if_failure_free(action, lambda: default)

    # runClause (SubTrans ...) (Extended.hs:721-731)
    def trans(self, sub: type[STS], ctx: TRC[Any, Any, Any] | IRC[Any]) -> Any:
        failing_now = self._is_failing()
        state, sub_failures, sub_events = _apply_sts_internal(
            sub, ctx, self._base, self._opts, failing_now
        )
        for f in sub_failures:
            self.failures.insert(0, self._sts.wrap_failed(sub, f))
        if self._opts.events is EventPolicy.EVENT_POLICY_RETURN:
            self.events.extend(self._sts.wrap_event(sub, e) for e in sub_events)
        return state

    def trans_snoc_fold(
        self,
        self_sts: type[STS],
        step: type[STS],
        env: Any,
        state: Any,
        signals: Sequence[Any],
        step_ctx: Callable[[Any, Any, Any], TRC[Any, Any, Any]],
    ) -> Any:
        """The recursion of :meth:`Rule.trans_snoc_fold`, unrolled into a loop.

        A Haskell rule that recurses on itself (``trans @self`` of all but the last
        signal, then ``trans @step`` of the last) nests one interpreter level per
        signal. Each level prepends its sub-rule's failures one by one
        (``runClause (SubTrans ...)``, Extended.hs:721-731), so with ``F(k)`` the
        failures (newest first) of the level over the first ``k`` signals and
        ``G(k)`` those of ``step`` on signal ``k``::

            F(0) = []
            F(k) = reverse (map wrap G(k)) ++ reverse F(k - 1)

        (``instance Embed sts sts``, Extended.hs:279, makes the self-embedding the
        identity). Every inner level starts with no failures, so it passes its own
        ``already_failing`` down unchanged, and ``step`` on signal ``k`` runs with
        ``already_failing or F(k - 1) != []``. Events are appended in signal order.
        This computes the same ``F`` with a deque and an orientation flag, one level
        per loop turn, so a transaction of a few hundred certificates does not hit
        Python's recursion limit. The outermost level is this runner: it embeds
        ``F(n - 1)`` as ``trans @self_sts`` would, then runs ``step`` on the last
        signal through :meth:`trans`.

        ``self_sts`` must have no assertions (none of the rules using this has any).
        """
        from collections import deque

        if self_sts.assertions:
            raise TypeError(f"trans_snoc_fold: {self_sts.__name__} has assertions")
        if not signals:
            return state
        failing = self._is_failing()
        keep_events = self._opts.events is EventPolicy.EVENT_POLICY_RETURN
        # The inner levels over signals[:1] ... signals[:n-1]. ``acc`` holds F(k):
        # ``acc`` in order when ``flipped`` is false, reversed when it is true.
        acc: deque[Any] = deque()
        flipped = False
        events: list[Any] = []
        st = state
        for x in signals[:-1]:
            st, sub_failures, sub_events = _apply_sts_internal(
                step, step_ctx(env, st, x), self._base, self._opts, failing or bool(acc)
            )
            wrapped = [self_sts.wrap_failed(step, f) for f in sub_failures]
            flipped = not flipped  # reverse F(k - 1)
            if flipped:
                acc.extend(wrapped)  # logical front gains reverse wrapped
            else:
                acc.extendleft(wrapped)
            if keep_events:
                events.extend(self_sts.wrap_event(step, e) for e in sub_events)
        inner = list(reversed(acc)) if flipped else list(acc)
        # ``trans @self_sts`` of the first n - 1 signals in this runner.
        self.failures[:0] = [self._sts.wrap_failed(self_sts, f) for f in reversed(inner)]
        if keep_events:
            self.events.extend(self._sts.wrap_event(self_sts, e) for e in events)
        return self.trans(step, step_ctx(env, st, signals[-1]))

    # runClause (Writer ...) (Extended.hs:732-734)
    def tell_event(self, event: Any) -> None:
        self.tell_events([event])

    def tell_events(self, events: Sequence[Any]) -> None:
        if self._opts.events is EventPolicy.EVENT_POLICY_RETURN:
            self.events.extend(events)


def _identity(x: Any) -> Any:
    return x


def _apply_rule_internal(
    sts: type[STS],
    ctx: TRC[Any, Any, Any] | IRC[Any],
    rule: Callable[[Rule], T],
    base: Any,
    opts: _Opts,
    already_failing: bool,
) -> tuple[T, tuple[Any, ...], tuple[Any, ...]]:
    runner = _RuleRunner(sts, ctx, base, opts, already_failing)
    result = rule(runner)  # type: ignore[arg-type]
    return result, tuple(runner.failures), tuple(runner.events)


def _assert_pre(ap: AssertionPolicy) -> bool:
    return ap in (AssertionPolicy.ASSERTIONS_ALL, AssertionPolicy.ASSERTIONS_PRE)


def _assert_post(ap: AssertionPolicy) -> bool:
    return ap in (AssertionPolicy.ASSERTIONS_ALL, AssertionPolicy.ASSERTIONS_POST)


def _success_or_first_failure(
    results: Sequence[tuple[Any, tuple[Any, ...], tuple[Any, ...]]],
) -> tuple[Any, tuple[Any, ...], tuple[Any, ...]]:
    # successOrFirstFailure (Extended.hs:756-770): the first rule without
    # failures wins; otherwise the first rule's state with every rule's failures.
    for state, failures, events in results:
        if not failures:
            return state, (), events
    if not results:
        raise RuntimeError("applySTSInternal was called with an empty set of rules")
    first_state, _, first_events = results[0]
    all_failures = tuple(f for _, fs, _ in results for f in fs)
    return first_state, all_failures, first_events


def _apply_sts_internal(
    sts: type[STS],
    ctx: TRC[Any, Any, Any] | IRC[Any],
    base: Any,
    opts: _Opts,
    already_failing: bool,
) -> tuple[Any, tuple[Any, ...], tuple[Any, ...]]:
    """``applySTSInternal`` (Extended.hs:744-850) with ``goRule``/``goSTS`` of ``applySTSOpts``."""
    if isinstance(ctx, IRC):
        results = [
            _apply_rule_internal(sts, ctx, r, base, opts, already_failing)
            for r in sts.initial_rules()
        ]
        return _success_or_first_failure(results)

    if _assert_pre(opts.assertions):
        for a in sts.assertions:
            if isinstance(a, PreCondition) and not a.condition(ctx):
                raise AssertionException(AssertionViolation(sts.name, a.message, ctx, None))
    results = [
        _apply_rule_internal(sts, ctx, r, base, opts, already_failing)
        for r in sts.transition_rules()
    ]
    out = _success_or_first_failure(results)
    if _assert_post(opts.assertions) and not out[1]:
        for a in sts.assertions:
            if isinstance(a, PostCondition) and not a.condition(ctx, out[0]):
                raise AssertionException(AssertionViolation(sts.name, a.message, ctx, out[0]))
    return out


def _opts(opts: ApplySTSOpts) -> _Opts:
    return _Opts(opts.aso_assertions, opts.aso_validation, opts.aso_events)


# ---------------------------------------------------------------------------
# Interpreter entry points
# ---------------------------------------------------------------------------


def apply_sts_opts(
    sts: type[STS], opts: ApplySTSOpts, ctx: TRC[Any, Any, Any] | IRC[Any], base: Any = None
) -> Any:
    """``applySTSOpts``: ``(state, failures)``, or ``((state, failures), events)``
    under ``EVENT_POLICY_RETURN`` (Extended.hs:588-602).

    Raises :class:`AssertionException` on a violated assertion.
    """
    state, failures, events = _apply_sts_internal(sts, ctx, base, _opts(opts), False)
    if opts.aso_events is EventPolicy.EVENT_POLICY_RETURN:
        return (state, failures), events
    return state, failures


def apply_sts_opts_result(
    sts: type[STS], opts: ApplySTSOpts, ctx: TRC[Any, Any, Any] | IRC[Any], base: Any = None
) -> STSResult[Any]:
    """``applySTSOptsResult`` (Extended.hs:561-586)."""
    state, failures, events = _apply_sts_internal(sts, ctx, base, _opts(opts), False)
    if opts.aso_events is EventPolicy.EVENT_POLICY_DISCARD:
        events = ()
    return STSResult(state, failures, events)


def apply_sts_opts_either(
    sts: type[STS], opts: ApplySTSOpts, ctx: TRC[Any, Any, Any] | IRC[Any], base: Any = None
) -> Any:
    """``applySTSOptsEither``: :class:`STSFailures` (``Left``) or the state,
    or ``(state, events)`` under ``EVENT_POLICY_RETURN`` (Extended.hs:604-620).
    """
    state, failures, events = _apply_sts_internal(sts, ctx, base, _opts(opts), False)
    if failures:
        return STSFailures(failures)
    if opts.aso_events is EventPolicy.EVENT_POLICY_RETURN:
        return state, events
    return state


def apply_sts(sts: type[STS], ctx: TRC[Any, Any, Any] | IRC[Any], base: Any = None) -> Any:
    """``applySTS``: ``applySTSOptsEither`` with ``ValidateAll``, events discarded (Extended.hs:622-634)."""
    opts = ApplySTSOpts(GLOBAL_ASSERTION_POLICY, VALIDATE_ALL, EventPolicy.EVENT_POLICY_DISCARD)
    return apply_sts_opts_either(sts, opts, ctx, base)


def reapply_sts(sts: type[STS], ctx: TRC[Any, Any, Any] | IRC[Any], base: Any = None) -> Any:
    """``reapplySTS``: ``ValidateNone``, assertions off; returns the state (Extended.hs:649-661)."""
    opts = ApplySTSOpts(
        AssertionPolicy.ASSERTIONS_OFF, VALIDATE_NONE, EventPolicy.EVENT_POLICY_DISCARD
    )
    return apply_sts_opts(sts, opts, ctx, base)[0]


def apply_sts_indifferently(
    sts: type[STS], ctx: TRC[Any, Any, Any] | IRC[Any], base: Any = None
) -> tuple[Any, tuple[Any, ...]]:
    """``applySTSIndifferently``: state and failures, all assertions on (Extended.hs:663-674)."""
    opts = ApplySTSOpts(
        AssertionPolicy.ASSERTIONS_ALL, VALIDATE_ALL, EventPolicy.EVENT_POLICY_DISCARD
    )
    return apply_sts_opts(sts, opts, ctx, base)


def run_rule(
    sts: type[STS],
    ctx: TRC[Any, Any, Any] | IRC[Any],
    rule: Callable[[Rule], T],
    base: Any = None,
) -> tuple[T, tuple[Any, ...]]:
    """``runRule``: run one rule under ``ValidateAll``, events discarded,
    assertions off in sub-rules (Extended.hs:898-910).
    """
    opts = _Opts(AssertionPolicy.ASSERTIONS_OFF, VALIDATE_ALL, EventPolicy.EVENT_POLICY_DISCARD)
    result, failures, _ = _apply_rule_internal(sts, ctx, rule, base, opts, False)
    return result, failures
