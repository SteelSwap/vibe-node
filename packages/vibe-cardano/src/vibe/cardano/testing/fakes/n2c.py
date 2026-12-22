"""Node-to-client fakes for consumer unit tests (owner: m7.8.0a-contracts-n2c).

* :class:`FakeQueryAnswerer` — answers LocalStateQuery ``Query`` values from a
  table of recorded results (for example results captured from the 11.2.4
  oracle) and fails closed on everything else, as the real answerer must
  (plan §2.4; brief risk 4: never fabricate an answer).

**A test that uses this fake never counts as verified against Haskell.**
"""

from __future__ import annotations

from collections.abc import Mapping

from vibe.cardano.consensus.ledger.query import Query


class UnsupportedQuery(LookupError):
    """The fake has no recorded answer for this query (fail closed)."""


class FakeQueryAnswerer:
    """Stand-in for :func:`vibe.cardano.consensus.ledger.query.answer_query`.

    ``recorded`` maps a ``Query`` value to the result Haskell gave for it.
    ``answer_query`` has the contract's signature and ignores ``config`` and
    ``forker``.
    """

    def __init__(self, recorded: Mapping[Query, object]) -> None:
        """Answer from ``recorded``."""
        self._recorded = dict(recorded)
        self.asked: list[Query] = []

    def answer_query(self, config: object, forker: object, query: Query) -> object:
        """Return the recorded result, or raise :class:`UnsupportedQuery`."""
        self.asked.append(query)
        try:
            return self._recorded[query]
        except KeyError:
            raise UnsupportedQuery(query) from None
