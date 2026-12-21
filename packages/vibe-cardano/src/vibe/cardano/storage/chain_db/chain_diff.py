"""``ChainDiff`` contract: a candidate chain as "roll back n, then add this suffix".

Haskell: ``Ouroboros.Consensus.Fragment.Diff`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:9-30).
Chain selection builds one ``ChainDiff`` per candidate from the true
intersection with the current chain (review finding CDB-08, closed by 6.2).

The functions other than :func:`extend` operate on ``AnchoredFragment``
(network contract m7.7.0) and are stubs here; plan module 6.2 fills them in.
The ``b`` parameter is ``B`` (a header or block type).

Contract module: imports only the standard library and other contract modules.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

__haskell_api__ = "Ouroboros.Consensus.Fragment.Diff"

# --- Consumed contract types (see ledger_db/api.py for the convention) -------
type Point = Any  # vibe.cardano.network.block.Point (m7.7.0)
type AnchoredFragment[B] = Any  # vibe.cardano.network.anchored_fragment (m7.7.0)

__all__ = [
    "ChainDiff",
    "append",
    "apply",
    "diff",
    "extend",
    "get_anchor_point",
    "get_tip",
    "map",
    "map_m",
    "rollback_exceeds_suffix",
    "take_while_oldest",
    "truncate",
]


@dataclass(frozen=True, slots=True)
class ChainDiff[B]:
    """Roll back ``get_rollback`` blocks of the current chain, then add ``get_suffix``.

    The suffix may be shorter than the rollback.

    Haskell: ``Ouroboros.Consensus.Fragment.Diff.ChainDiff`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:52-57).
    """

    get_rollback: int
    get_suffix: AnchoredFragment[B]


def get_tip[B](d: ChainDiff[B]) -> Point:
    """The head point of the new suffix.

    Haskell: ``Ouroboros.Consensus.Fragment.Diff.getTip`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:67-68).
    """
    raise NotImplementedError("plan module 6.2 (m7.6.2-fragment-diff-paths)")


def get_anchor_point[B](d: ChainDiff[B]) -> Point:
    """The anchor point of the new suffix (the intersection with the current chain).

    Haskell: ``Ouroboros.Consensus.Fragment.Diff.getAnchorPoint`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:71-72).
    """
    raise NotImplementedError("plan module 6.2 (m7.6.2-fragment-diff-paths)")


def rollback_exceeds_suffix[B](cur_chain: AnchoredFragment[Any], d: ChainDiff[B]) -> bool:
    """True iff the rolled-back part of ``cur_chain`` outweighs the new suffix.

    Haskell also passes a ``PerasWeightSnapshot``. In 11.2.4 that snapshot is
    empty on every network, so a fragment's weight is its length
    (``totalWeightOfFragment``, Peras/Weight.hs:307-317); the parameter is left
    out until Peras (NEW, plan §7.2).

    Haskell: ``Ouroboros.Consensus.Fragment.Diff.rollbackExceedsSuffix`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:77-98).
    """
    raise NotImplementedError("plan module 6.2 (m7.6.2-fragment-diff-paths)")


def extend[B](suffix: AnchoredFragment[B]) -> ChainDiff[B]:
    """An extension-only diff (no rollback).

    Haskell: ``Ouroboros.Consensus.Fragment.Diff.extend`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:105-106).
    """
    return ChainDiff(0, suffix)


def diff[B](cur_chain: AnchoredFragment[Any], cand_chain: AnchoredFragment[B]) -> ChainDiff[B]:
    """Diff a candidate against the current chain at their intersection.

    PRECONDITION: the two fragments intersect (Haskell calls ``error``
    otherwise).

    Haskell: ``Ouroboros.Consensus.Fragment.Diff.diff`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:115-129).
    """
    raise NotImplementedError("plan module 6.2 (m7.6.2-fragment-diff-paths)")


def apply[B](cur_chain: AnchoredFragment[B], d: ChainDiff[B]) -> AnchoredFragment[B] | None:
    """Roll ``cur_chain`` back and append the suffix; ``None`` if the anchor does not fit.

    Haskell: ``Ouroboros.Consensus.Fragment.Diff.apply`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:145-151).
    """
    raise NotImplementedError("plan module 6.2 (m7.6.2-fragment-diff-paths)")


def append[B](d: ChainDiff[B], b: B) -> ChainDiff[B]:
    """Append ``b`` to the suffix (PRECONDITION: it fits onto the suffix's head).

    Haskell: ``Ouroboros.Consensus.Fragment.Diff.append`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:160-161).
    """
    raise NotImplementedError("plan module 6.2 (m7.6.2-fragment-diff-paths)")


def truncate[B](pt: Point, d: ChainDiff[B]) -> ChainDiff[B]:
    """Roll the suffix back to ``pt`` (PRECONDITION: ``pt`` is within the suffix).

    Haskell: ``Ouroboros.Consensus.Fragment.Diff.truncate`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:171-180).
    """
    raise NotImplementedError("plan module 6.2 (m7.6.2-fragment-diff-paths)")


def take_while_oldest[B](accept: Callable[[B], bool], d: ChainDiff[B]) -> ChainDiff[B]:
    """Keep the longest oldest-first prefix of the suffix that satisfies ``accept``.

    Haskell: ``Ouroboros.Consensus.Fragment.Diff.takeWhileOldest`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:186-192).
    """
    raise NotImplementedError("plan module 6.2 (m7.6.2-fragment-diff-paths)")


def map[A, B](f: Callable[[A], B], d: ChainDiff[A]) -> ChainDiff[B]:
    """Map ``f`` over the suffix (same hashes).

    Haskell: ``Ouroboros.Consensus.Fragment.Diff.map`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:194-204).
    """
    raise NotImplementedError("plan module 6.2 (m7.6.2-fragment-diff-paths)")


async def map_m[A, B](f: Callable[[A], Awaitable[B]], d: ChainDiff[A]) -> ChainDiff[B]:
    """Map an effectful ``f`` over the suffix, oldest first.

    Haskell: ``Ouroboros.Consensus.Fragment.Diff.mapM`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:206-218).
    """
    raise NotImplementedError("plan module 6.2 (m7.6.2-fragment-diff-paths)")
