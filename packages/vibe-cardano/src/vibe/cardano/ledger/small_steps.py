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

The interpreter is implemented by m7.4.1-sts-basetypes; in this contract PR
the entry points are stubs.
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

#: ``type Label = String`` (Extended.hs:359-361).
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
    """The clauses available inside a rule (``Rule sts rtype a``, Extended.hs:310-357).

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

    def check_either(self, cond: E | None, on_fail: Callable[[E], Any]) -> None:
        """``cond ?!: onFail`` where ``cond`` is the ``Left`` value or ``None`` for ``Right ()``."""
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

    def tell_event(self, event: Any) -> None:
        """``tellEvent``."""
        ...

    def tell_events(self, events: Sequence[Any]) -> None:
        """``tellEvents``."""
        ...


# ---------------------------------------------------------------------------
# Interpreter entry points
# ---------------------------------------------------------------------------

_STUB = "the STS interpreter lands in m7.4.1-sts-basetypes"


def apply_sts_opts(
    sts: type[STS], opts: ApplySTSOpts, ctx: TRC[Any, Any, Any] | IRC[Any], base: Any = None
) -> Any:
    """``applySTSOpts``: ``(state, failures)``, or ``((state, failures), events)``
    under ``EVENT_POLICY_RETURN`` (Extended.hs:586-602).
    """
    raise NotImplementedError(_STUB)


def apply_sts_opts_result(
    sts: type[STS], opts: ApplySTSOpts, ctx: TRC[Any, Any, Any] | IRC[Any], base: Any = None
) -> STSResult[Any]:
    """``applySTSOptsResult`` (Extended.hs:561-584)."""
    raise NotImplementedError(_STUB)


def apply_sts_opts_either(
    sts: type[STS], opts: ApplySTSOpts, ctx: TRC[Any, Any, Any] | IRC[Any], base: Any = None
) -> Any:
    """``applySTSOptsEither``: :class:`STSFailures` (``Left``) or the state,
    or ``(state, events)`` under ``EVENT_POLICY_RETURN`` (Extended.hs:604-620).
    """
    raise NotImplementedError(_STUB)


def apply_sts(sts: type[STS], ctx: TRC[Any, Any, Any] | IRC[Any], base: Any = None) -> Any:
    """``applySTS``: ``applySTSOptsEither`` with ``ValidateAll``, events discarded (Extended.hs:622-634)."""
    raise NotImplementedError(_STUB)


def reapply_sts(sts: type[STS], ctx: TRC[Any, Any, Any] | IRC[Any], base: Any = None) -> Any:
    """``reapplySTS``: ``ValidateNone``, assertions off; returns the state (Extended.hs:644-661)."""
    raise NotImplementedError(_STUB)


def apply_sts_indifferently(
    sts: type[STS], ctx: TRC[Any, Any, Any] | IRC[Any], base: Any = None
) -> tuple[Any, tuple[Any, ...]]:
    """``applySTSIndifferently``: state and failures, all assertions on (Extended.hs:663-674)."""
    raise NotImplementedError(_STUB)


def run_rule(
    sts: type[STS],
    ctx: TRC[Any, Any, Any] | IRC[Any],
    rule: Callable[[Rule], T],
    base: Any = None,
) -> tuple[T, tuple[Any, ...]]:
    """``runRule``: run one rule under ``ValidateAll``, events discarded (Extended.hs:894-910)."""
    raise NotImplementedError(_STUB)
