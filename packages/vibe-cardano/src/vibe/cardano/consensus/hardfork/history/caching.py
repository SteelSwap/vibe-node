"""``RunWithCachedSummary``: run time queries against a cached ``Summary``, refreshing on a miss.

Haskell: ``Ouroboros.Consensus.HardFork.History.Caching``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/HardFork/History/Caching.hs): ``RunWithCachedSummary``
(:21-31) and ``runWithCachedSummary`` (:37-58). ``hardForkBlockchainTime``
uses it to turn the wall clock into a slot without recomputing the
``Summary`` from the tip's ledger state every slot.

A query that fails with :class:`PastHorizonException` against the cached
summary is retried once against a freshly computed summary, which replaces
the cached one; if it still fails, the exception reaches the caller.

Haskell's ``cachedRunQuery`` is an ``STM`` action returning ``Either
PastHorizonException a``. Here it is a plain method that returns the answer
or raises, as :func:`run_query` does. The cached summary is one attribute,
replaced by a single assignment (atomic in CPython), so concurrent readers
always see a whole ``Summary``.

Implemented by plan module 3.17 (part 3.17a, m7.3.17a-hardfork-time-library).
"""

from __future__ import annotations

from collections.abc import Callable

from vibe.cardano.consensus.hardfork.history.qry import PastHorizonException, Qry, run_query
from vibe.cardano.consensus.hardfork.history.summary import Summary

__haskell_api__ = "Ouroboros.Consensus.HardFork.History.Caching"

__all__ = ["RunWithCachedSummary", "run_with_cached_summary"]


class RunWithCachedSummary:
    """Stateful query runner over a cached :class:`Summary`.

    Haskell: ``data RunWithCachedSummary xs m = RunWithCachedSummary
    { cachedRunQuery }`` (Caching.hs:21-31).
    """

    __slots__ = ("_get_latest_summary", "_summary")

    def __init__(self, get_latest_summary: Callable[[], Summary], initial: Summary) -> None:
        self._get_latest_summary = get_latest_summary
        self._summary = initial

    def cached_run_query[T](self, qry: Qry[T]) -> T:
        """``cachedRunQuery``: run ``qry``; on ``PastHorizon`` refresh the summary and retry once.

        Raises :class:`PastHorizonException` if the fresh summary cannot answer
        either. The fresh summary is kept even then, as Haskell writes the
        ``TVar`` before rerunning (``runWithCachedSummary``'s ``go``, Caching.hs:47-58).
        """
        try:
            return run_query(qry, self._summary)
        except PastHorizonException:
            fresh = self._get_latest_summary()
            self._summary = fresh
            return run_query(qry, fresh)


def run_with_cached_summary(get_latest_summary: Callable[[], Summary]) -> RunWithCachedSummary:
    """``runWithCachedSummary``: compute the first summary now and cache it.

    Haskell: ``runWithCachedSummary`` (Caching.hs:37-58).
    """
    return RunWithCachedSummary(get_latest_summary, get_latest_summary())
