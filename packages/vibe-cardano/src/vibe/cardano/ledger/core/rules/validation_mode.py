"""``Cardano.Ledger.Rules.ValidationMode``: the ``Test`` type and how a rule runs one.

Ports, at the cardano-node 11.2.4 pins (cardano-ledger 8af7a3a9),
vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Rules/ValidationMode.hs
(``ValidationMode.hs`` below):

* ``type Test failure = Validation (NonEmpty failure) ()`` (ValidationMode.hs:98): a
  validator's result. Here a list: empty is ``Success ()``, otherwise the failures in the
  order ``sequenceA_`` collects them.
* ``lblStatic = "static"`` (ValidationMode.hs:71-72): the label of a check that depends
  only on the signal, which ``ValidateSuchThat (notElem lblStatic)`` skips (a block's
  transactions are re-applied without their static checks).
* ``runTest = validateTrans injectFailure`` (ValidationMode.hs:100-101) and
  ``runTestOnSignal = validateTransLabeled injectFailure (lblStatic :| [])``
  (ValidationMode.hs:103-104), over :mod:`vibe.cardano.ledger.small_steps`.

Nothing on the live path calls this module before checkpoint C2.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from vibe.cardano.ledger.small_steps import Rule

__all__ = ["LBL_STATIC", "Test", "run_test", "run_test_on_signal"]

LBL_STATIC = "static"
"""``lblStatic`` (ValidationMode.hs:71-72)."""

Test = list
"""``Test failure``: ``[]`` is ``Success ()``; otherwise the failures, in order."""


def run_test(r: Rule, inject: Callable[[Any], Any], test: Sequence[Any]) -> None:
    """``runTest = validateTrans injectFailure`` (ValidationMode.hs:100-101)."""
    r.validate_trans(inject, test)


def run_test_on_signal(
    r: Rule, inject: Callable[[Any], Any], test: Callable[[], Sequence[Any]]
) -> None:
    """``runTestOnSignal`` (ValidationMode.hs:103-104): a ``"static"``-labelled ``runTest``.

    ``test`` is a thunk: Haskell's ``Test`` is lazy, so a skipped static check (a
    signature verification, when a block is re-applied) is never computed; the thunk
    keeps that. ``validateTransLabeled`` is a ``Label`` clause around the ``Predicate``
    (vendor/cardano-ledger/libs/small-steps/src/Control/State/Transition/Extended.hs:381-389).
    """
    r.labeled([LBL_STATIC], lambda: r.validate_trans(inject, test()))
