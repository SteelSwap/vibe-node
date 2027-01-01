"""``UnvalidatedHeaderChecks``: chain-sync header checks that check nothing (tests only).

The ChainSync client's state-machine tests (``tests/network/test_chainsync_client.py``
and the driver-limit and parity tests) run it over hand-made headers that no
ledger can validate: what they check is ``rollForward``'s and
``rollBackward``'s bookkeeping (C:1483-1625 of ouroboros-consensus 88ae3dbc
``MiniProtocol/ChainSync/Client.hs``), not the header checks. Haskell's
client tests do the same with their test block's trivial checks.

No node path uses it: the node runs
:class:`vibe.cardano.network.chainsync_header_checks.ChainSyncHeaderChecks`
(M7.7.13), and :class:`vibe.cardano.network.chainsync_client.ConfigEnv` has
no default checks, so a caller has to name this one.

It imports the client's intersection-state types (an implementation module),
as ``era_ledger.py`` and ``mempool_ledger.py`` import theirs.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from vibe.cardano.consensus.header_validation import (
    AnnTip,
    HeaderState,
    HeaderStateHistory,
    HeaderStateWithTime,
)

__all__ = ["UnvalidatedHeaderChecks"]


class UnvalidatedHeaderChecks:
    """:class:`~vibe.cardano.network.chainsync_client.HeaderChecks` that reject nothing.

    ``check_time`` keeps only the part of ``checkTime`` that is not about
    time: ``intersectsWithCurrentChain`` (its ``readLedgerStateHelper``, C:1800-1806),
    with no ledger view and no slot time. ``validate_header`` appends the
    header's annotated tip as a new header state carrying the previous chain-
    dependent state forward, unvalidated, so the history keeps the candidate's
    tips (the ``theirHeaderStateHistory`` invariant, C:701-725).
    """

    async def record_header_arrival(self, hdr: Any) -> None:
        return None

    def check_known_invalid(self, hdr: Any) -> None:
        return None

    async def check_time(
        self,
        kis: Any,
        arrival: Any,
        slot: int,
        intersects_with_current_chain: Callable[[Any], Any],
        tracer: Callable[[object], None],
    ) -> Any:
        from vibe.cardano.network.chainsync_client import NoLongerIntersects, StillIntersects

        r = intersects_with_current_chain(kis)
        if isinstance(r, NoLongerIntersects):
            return r
        return StillIntersects((None, None), r.kis)

    def validate_header(
        self, ledger_view: Any, hdr: Any, slot_time: Any, history: HeaderStateHistory[Any]
    ) -> HeaderStateHistory[Any]:
        f = hdr.get_header_fields()
        chain_dep = history.current().hswt_header_state.header_state_chain_dep
        state = HeaderState(AnnTip(f.slot, f.block_no, f.hash), chain_dep)
        return history.append(HeaderStateWithTime(state, slot_time))
