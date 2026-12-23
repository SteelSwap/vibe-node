"""``ChainDiff``: a candidate chain as "roll back n, then add this suffix".

Haskell: ``Ouroboros.Consensus.Fragment.Diff`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:9-30).
Chain selection builds one ``ChainDiff`` per candidate from the true
intersection with the current chain (review finding CDB-08, closed by
m7.6.2): :func:`diff` takes it from ``AnchoredFragment.intersect``, and
:func:`vibe.cardano.storage.chain_db.paths.is_reachable` from the
predecessor walk through the VolatileDB.

Every function is the Haskell definition over the network
:class:`~vibe.cardano.network.anchored_fragment.AnchoredFragment` (m7.7.1).
The ``B`` parameter is the element type: a block, a header or
:class:`~vibe.cardano.network.block.HeaderFields` (``Paths`` builds diffs of
``HeaderFields``). Haskell's ``error`` on a violated precondition raises
:class:`ValueError` with the same message text; ``truncate`` appends the
point's Python ``repr`` where Haskell appends ``show pt``.

Contract module: imports only the standard library and other contract modules.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from vibe.cardano.network.anchored_fragment import AnchoredFragment
from vibe.cardano.network.block import HasHeader, PointOrOrigin

__haskell_api__ = "Ouroboros.Consensus.Fragment.Diff"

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

_WORD64 = 1 << 64


def _int_of_word64(n: int) -> int:
    """GHC's ``fromIntegral :: Word64 -> Int`` (two's complement wrap at 2^63)."""
    return n - _WORD64 if n >= 1 << 63 else n


@dataclass(frozen=True, slots=True)
class ChainDiff[B: HasHeader]:
    """Roll back ``get_rollback`` blocks of the current chain, then add ``get_suffix``.

    The suffix may be shorter than the rollback, so applying a diff can give a
    shorter chain. ``get_rollback`` is a ``Word64``. Equality is the derived
    one (rollback and suffix); like the fragment, a diff is unhashable.

    Haskell: ``Ouroboros.Consensus.Fragment.Diff.ChainDiff`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:52-57).
    """

    get_rollback: int
    get_suffix: AnchoredFragment[B]

    def __post_init__(self) -> None:
        if not 0 <= self.get_rollback < _WORD64:
            raise ValueError(f"ChainDiff: rollback {self.get_rollback} is not a Word64")


def get_tip[B: HasHeader](d: ChainDiff[B]) -> PointOrOrigin:
    """The head point of the new suffix (its anchor point when the suffix is empty).

    Haskell: ``Ouroboros.Consensus.Fragment.Diff.getTip`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:67-68).
    """
    return d.get_suffix.head_point()


def get_anchor_point[B: HasHeader](d: ChainDiff[B]) -> PointOrOrigin:
    """The anchor point of the new suffix (the intersection with the current chain).

    Haskell: ``Ouroboros.Consensus.Fragment.Diff.getAnchorPoint`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:71-72).
    """
    return d.get_suffix.anchor_point()


def rollback_exceeds_suffix[B: HasHeader](
    cur_chain: AnchoredFragment[Any], d: ChainDiff[B]
) -> bool:
    """True iff the rolled-back part of ``cur_chain`` outweighs the new suffix.

    The rolled-back part is ``anchorNewest rollback curChain``. Haskell also
    passes a ``PerasWeightSnapshot``. In 11.2.4 that snapshot is empty on
    every network, so ``weightBoostOfFragment`` is ``mempty`` and a fragment's
    weight is its length (``totalWeightOfFragment``, Peras/Weight.hs:307-317);
    the parameter is left out until Peras (NEW, plan §7.2).

    Haskell: ``Ouroboros.Consensus.Fragment.Diff.rollbackExceedsSuffix`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:77-98).
    """
    suffix_to_roll_back = cur_chain.anchor_newest(d.get_rollback)
    return suffix_to_roll_back.length() > d.get_suffix.length()


def extend[B: HasHeader](suffix: AnchoredFragment[B]) -> ChainDiff[B]:
    """An extension-only diff (no rollback).

    Haskell: ``Ouroboros.Consensus.Fragment.Diff.extend`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:105-106).
    """
    return ChainDiff(0, suffix)


def diff[B: HasHeader](
    cur_chain: AnchoredFragment[Any], cand_chain: AnchoredFragment[B]
) -> ChainDiff[B]:
    """Diff a candidate against the current chain at their most recent intersection.

    The rollback is the length of the current chain after the intersection
    and the suffix is the candidate after it (``AF.intersect``).

    PRECONDITION: the two fragments intersect. Haskell calls ``error``
    otherwise; this raises :class:`ValueError`.

    Haskell: ``Ouroboros.Consensus.Fragment.Diff.diff`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:115-129).
    """
    found = cur_chain.intersect(cand_chain)
    if found is None:
        raise ValueError("candidate fragment doesn't intersect with current chain")
    _cur_prefix, _cand_prefix, cur_suffix, cand_suffix = found
    return ChainDiff(cur_suffix.length(), cand_suffix)


def apply[B: HasHeader](
    cur_chain: AnchoredFragment[B], d: ChainDiff[B]
) -> AnchoredFragment[B] | None:
    """Roll ``cur_chain`` back and append the suffix; ``None`` if the anchor does not fit.

    The result keeps ``cur_chain``'s anchor. The rollback is converted to
    ``Int`` with ``fromIntegral`` as in Haskell.

    Haskell: ``Ouroboros.Consensus.Fragment.Diff.apply`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:145-151).
    """
    return cur_chain.drop_newest(_int_of_word64(d.get_rollback)).join(d.get_suffix)


def append[B: HasHeader](d: ChainDiff[B], b: B) -> ChainDiff[B]:
    """Append ``b`` to the suffix (PRECONDITION: it fits onto the suffix's head).

    As in Haskell (``suffix :> b``), the precondition is not checked.

    Haskell: ``Ouroboros.Consensus.Fragment.Diff.append`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:160-161).
    """
    return ChainDiff(d.get_rollback, d.get_suffix.add_block(b))


def truncate[B: HasHeader](pt: PointOrOrigin, d: ChainDiff[B]) -> ChainDiff[B]:
    """Roll the suffix back to ``pt``.

    PRECONDITION: ``pt`` is a point of the suffix or its anchor
    (``withinFragmentBounds``). Haskell calls ``error`` otherwise; this raises
    :class:`ValueError`.

    Haskell: ``Ouroboros.Consensus.Fragment.Diff.truncate`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:171-180).
    """
    suffix = d.get_suffix.rollback(pt)
    if suffix is None:
        raise ValueError(f"rollback point not on the candidate suffix: {pt!r}")
    return ChainDiff(d.get_rollback, suffix)


def take_while_oldest[B: HasHeader](accept: Callable[[B], bool], d: ChainDiff[B]) -> ChainDiff[B]:
    """Keep the longest oldest-first prefix of the suffix that satisfies ``accept``.

    Haskell: ``Ouroboros.Consensus.Fragment.Diff.takeWhileOldest`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:186-192).
    """
    return ChainDiff(d.get_rollback, d.get_suffix.take_while_oldest(accept))


def map[A: HasHeader, B: HasHeader](f: Callable[[A], B], d: ChainDiff[A]) -> ChainDiff[B]:
    """Map ``f`` over the suffix; ``f`` must keep every element's point.

    Haskell: ``Ouroboros.Consensus.Fragment.Diff.map`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:194-204).
    """
    return ChainDiff(d.get_rollback, d.get_suffix.map_anchored_fragment(f))


async def map_m[A: HasHeader, B: HasHeader](
    f: Callable[[A], Awaitable[B]], d: ChainDiff[A]
) -> ChainDiff[B]:
    """Map an effectful ``f`` over the suffix, oldest first, keeping its anchor.

    Haskell: ``Ouroboros.Consensus.Fragment.Diff.mapM`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs:206-218).
    """
    suffix = d.get_suffix
    mapped = [await f(a) for a in suffix.to_oldest_first()]
    return ChainDiff(d.get_rollback, AnchoredFragment.from_oldest_first(suffix.anchor, mapped))
