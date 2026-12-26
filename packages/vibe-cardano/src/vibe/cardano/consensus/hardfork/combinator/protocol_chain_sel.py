"""Chain selection across eras: ``acrossEraSelection`` and the ``HardForkTiebreakerView`` order.

Haskell sources (ouroboros-consensus 5.5.0.0, 88ae3dbc):

* ``CS`` = vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Protocol/ChainSel.hs:
  ``AcrossEraTiebreaker`` (CS:35-47), ``AcrossEraMode`` (CS:57-59),
  ``OneEraReasonForSwitch`` (CS:61), the ``AcrossEraOutput`` lifts
  (CS:65-107), ``applyAcrossEraMode`` (CS:109-122), ``acrossEras``
  (CS:124-162) and ``acrossEraSelection`` (CS:164-215);
* ``P`` = vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Protocol.hs:
  ``HardForkTiebreakerView`` with its ``Ord`` and ``ChainOrder`` instances
  (P:74-106) and the ``tiebreakerView`` / ``projectChainOrderConfig`` of
  ``BlockSupportsProtocol (HardForkBlock xs)`` (P:161-183).

Haskell keeps ``HardForkTiebreakerView`` in ``Protocol.hs``; it lives here so
that :mod:`vibe.cardano.consensus.hardfork.combinator.protocol` (the S3b
``tick``/``update`` contract) stays untouched (gap entry
"``HardForkTiebreakerView`` lives in ``protocol_chain_sel.py``",
``docs/specs/gaps/storage.md``).

Python representation (plan module 6.6b):

* ``NS WrapTiebreakerView xs`` is ``(era_index, view)``
  (:class:`HardForkTiebreakerView`); ``NP cfg xs`` is a sequence indexed by
  era (:class:`PerEraChainOrderConfig` for ``WrapChainOrderConfig``, nothing
  for ``Proxy``).
* ``Tails AcrossEraTiebreaker xs`` is a function ``(i, j) ->
  AcrossEraTiebreaker`` defined for ``i < j``.
* The ``SingleEraBlock`` dictionaries an era contributes (its tiebreaker
  ``Ord``, ``ChainOrder``, ``tiebreakerView``, ``projectChainOrderConfig``)
  are one :class:`SingleEraChainSel` object per era.
* The ``NS`` recursion of ``goBoth``/``goOne`` and its ``liftHead``,
  ``liftTail`` and ``liftSkip`` re-tagging is flattened: a same-era pair is
  answered by that era and tagged with it; a pair across eras ``i < j`` is
  answered by the tiebreaker ``tails(i, j)`` with the config of era ``j``
  (``goOne`` passes the later era's ``cfg``, CS:212-213) and tagged with
  ``j`` (``liftTail . liftHead`` under ``liftSkip``\\ s, CS:213-215). Both
  give exactly the index Haskell's lifts compute.
"""

# Haskell counterpart: Ouroboros.Consensus.HardFork.Combinator.Protocol.ChainSel
# (and the ChainSelection section of ...HardFork.Combinator.Protocol). An
# implementation module, not a plan §2.2 contract, so no ``__haskell_api__`` marker.

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol

from vibe.cardano.consensus.protocol.abstract import (
    ShouldNotSwitch,
    ShouldSwitch,
    ShouldSwitchOutcome,
)

__all__ = [
    "NO_TIEBREAKER_ACROSS_ERAS",
    "SAME_TIEBREAKER_ACROSS_ERAS",
    "AcrossEraMode",
    "AcrossEraTiebreaker",
    "HardForkChainOrder",
    "HardForkTiebreakerView",
    "NoTiebreakerAcrossEras",
    "OneEraReasonForSwitch",
    "PerEraChainOrderConfig",
    "SameTiebreakerAcrossEras",
    "SingleEraChainSel",
    "Tails",
    "across_era_selection",
    "project_chain_order_config",
    "tiebreaker_view",
]


# ---------------------------------------------------------------------------
# Configuration (CS:35-47)
# ---------------------------------------------------------------------------


class NoTiebreakerAcrossEras:
    """No preference between equally long chains of the two eras.

    Haskell: constructor ``NoTiebreakerAcrossEras`` of ``AcrossEraTiebreaker`` (CS:36-37).
    """

    __slots__ = ()

    def __repr__(self) -> str:
        return "NoTiebreakerAcrossEras"


class SameTiebreakerAcrossEras:
    """The two eras share a ``TiebreakerView``: use it, with the newer era's ``ChainOrderConfig``.

    Haskell: constructor ``SameTiebreakerAcrossEras`` of ``AcrossEraTiebreaker`` (CS:38-47).
    """

    __slots__ = ()

    def __repr__(self) -> str:
        return "SameTiebreakerAcrossEras"


NO_TIEBREAKER_ACROSS_ERAS = NoTiebreakerAcrossEras()
SAME_TIEBREAKER_ACROSS_ERAS = SameTiebreakerAcrossEras()

type AcrossEraTiebreaker = NoTiebreakerAcrossEras | SameTiebreakerAcrossEras
"""Haskell: ``data AcrossEraTiebreaker x y`` (CS:35-47)."""

type Tails = Callable[[int, int], AcrossEraTiebreaker]
"""``Tails AcrossEraTiebreaker xs``: the tiebreaker of eras ``i < j`` (Data.SOP.Tails)."""


# ---------------------------------------------------------------------------
# Modes, reasons and the per-era dictionaries
# ---------------------------------------------------------------------------


class AcrossEraMode(Enum):
    """Whether ``compare`` (``Ordering``) or ``preferCandidate`` (``ShouldSwitch``) is lifted.

    Haskell: ``data AcrossEraMode cfg f`` (CS:57-59): ``AcrossEraCompare``
    (config ``Proxy``, output ``ConstOutput Ordering``) and
    ``AcrossEraPreferCandidate`` (config ``WrapChainOrderConfig``, output
    ``SwitchOutput``).
    """

    ACROSS_ERA_COMPARE = "AcrossEraCompare"
    ACROSS_ERA_PREFER_CANDIDATE = "AcrossEraPreferCandidate"


@dataclass(frozen=True, slots=True)
class OneEraReasonForSwitch:
    """The era's ``ReasonForSwitch``, tagged with the era: ``NS WrapReasonForSwitch xs``.

    Haskell: ``newtype OneEraReasonForSwitch xs`` (CS:61).

    Attributes:
        era_index: the ``NS`` index.
        reason: the era's reason (``PraosReasonForSwitch``; ``()`` for PBFT).
    """

    era_index: int
    reason: Any


@dataclass(frozen=True, slots=True)
class HardForkTiebreakerView:
    """The tiebreaker view of one era: ``HardForkTiebreakerView (OneEraTiebreakerView xs)``.

    Haskell: ``newtype HardForkTiebreakerView xs`` (P:74-78); ``OneEraTiebreakerView
    xs = NS WrapTiebreakerView xs`` (AcrossEras.hs).

    Attributes:
        era_index: the ``NS`` index.
        view: the era's ``TiebreakerView`` (``PraosTiebreakerView``, ``PBftTiebreakerView``).
    """

    era_index: int
    view: Any


@dataclass(frozen=True, slots=True)
class PerEraChainOrderConfig:
    """``PerEraChainOrderConfig xs``: the ``ChainOrderConfig`` of every era, in era order.

    Haskell: ``ChainOrderConfig (HardForkTiebreakerView xs) = PerEraChainOrderConfig xs`` (P:90-92).
    """

    per_era: tuple[Any, ...]


class SingleEraChainSel(Protocol):
    """The chain-selection dictionaries of one era (its part of ``SingleEraBlock``).

    Haskell: the ``Ord`` and ``ChainOrder`` instances of the era's
    ``TiebreakerView`` and the era's ``BlockSupportsProtocol``
    ``tiebreakerView`` and ``projectChainOrderConfig``.
    """

    def compare_tiebreaker_views(self, a: Any, b: Any) -> int:
        """``compare`` on the era's ``TiebreakerView``."""
        ...

    def prefer_candidate(self, cfg: Any, ours: Any, cand: Any) -> ShouldSwitchOutcome[Any]:
        """``preferCandidate`` of the era's ``ChainOrder``."""
        ...

    def tiebreaker_view(self, bcfg: Any, hdr: Any) -> Any:
        """``tiebreakerView`` of the era's header."""
        ...

    def project_chain_order_config(self, bcfg: Any) -> Any:
        """``projectChainOrderConfig`` of the era's block config."""
        ...


# ---------------------------------------------------------------------------
# acrossEraSelection (CS:109-215)
# ---------------------------------------------------------------------------


def _apply_across_era_mode(
    mode: AcrossEraMode, era: SingleEraChainSel, cfg: Any, ours: Any, cand: Any
) -> Any:
    """``compare`` or ``preferCandidate`` of one era (the reason not yet tagged).

    Haskell: ``applyAcrossEraMode`` (CS:109-122).
    """
    if mode is AcrossEraMode.ACROSS_ERA_COMPARE:
        return era.compare_tiebreaker_views(ours, cand)
    return era.prefer_candidate(cfg, ours, cand)


def _lift(mode: AcrossEraMode, out: Any, era_index: int) -> Any:
    """Tag a ``ShouldSwitch`` reason with ``era_index``; an ``Ordering`` is unchanged.

    Haskell: ``liftHead`` of ``SwitchOutput`` (CS:94-96) and of ``ConstOutput``
    (CS:81), at the index the ``liftTail``/``liftSkip`` chain gives.
    """
    if mode is AcrossEraMode.ACROSS_ERA_PREFER_CANDIDATE and isinstance(out, ShouldSwitch):
        return ShouldSwitch(OneEraReasonForSwitch(era_index, out.reason))
    return out


def across_era_selection(
    mode: AcrossEraMode,
    cfgs: Sequence[Any] | None,
    eras: Sequence[SingleEraChainSel],
    tails: Tails,
    ours: HardForkTiebreakerView,
    cand: HardForkTiebreakerView,
) -> Any:
    """``compare`` (an ``int``) or ``preferCandidate`` (``ShouldSwitchOutcome[OneEraReasonForSwitch]``)
    of two tiebreaker views of any eras.

    * Same era ``i`` (``(Z a, Z b)``, CS:185-187): era ``i``'s own answer with
      era ``i``'s config, the reason tagged ``i``.
    * Eras ``i < j`` (``(Z a, S b)`` is ``KeepArgs``, ``(S a, Z b)`` is
      ``FlipArgs``, CS:188-189, 192-215): ``tails(i, j)`` decides.
      ``NoTiebreakerAcrossEras`` is ``EQ`` / ``ShouldNotSwitch EQ`` (CS:144-149);
      ``SameTiebreakerAcrossEras`` is the **later** era ``j``'s order with
      era ``j``'s config, always on ``(ours, cand)`` (``maybeFlip``, CS:150, 158-162),
      the reason tagged ``j``.

    ``cfgs`` is the per-era ``ChainOrderConfig`` (``None`` for
    ``AcrossEraCompare``, Haskell's ``hpure Proxy``).

    Haskell: ``acrossEraSelection`` (CS:164-215) with ``acrossEras`` (CS:124-162).
    """
    i, j = ours.era_index, cand.era_index
    if i == j:
        cfg = None if cfgs is None else cfgs[i]
        return _lift(mode, _apply_across_era_mode(mode, eras[i], cfg, ours.view, cand.view), i)
    later = max(i, j)
    tiebreaker = tails(min(i, j), later)
    if isinstance(tiebreaker, NoTiebreakerAcrossEras):
        return 0 if mode is AcrossEraMode.ACROSS_ERA_COMPARE else ShouldNotSwitch(0)
    if not isinstance(tiebreaker, SameTiebreakerAcrossEras):
        raise TypeError(f"not an AcrossEraTiebreaker: {tiebreaker!r}")
    cfg = None if cfgs is None else cfgs[later]
    out = _apply_across_era_mode(mode, eras[later], cfg, ours.view, cand.view)
    return _lift(mode, out, later)


class HardForkChainOrder:
    """The ``Ord`` and ``ChainOrder`` instances of ``HardForkTiebreakerView xs``.

    ``eras`` and ``tails`` are the ``CanHardFork xs`` dictionaries: every era's
    :class:`SingleEraChainSel` and ``hardForkChainSel``.

    Haskell: ``instance CanHardFork xs => Ord (HardForkTiebreakerView xs)``
    (P:80-88) and ``ChainOrder (HardForkTiebreakerView xs)`` (P:90-106).
    """

    __slots__ = ("eras", "tails")

    def __init__(self, eras: Sequence[SingleEraChainSel], tails: Tails) -> None:
        self.eras = eras
        self.tails = tails

    def compare(self, a: HardForkTiebreakerView, b: HardForkTiebreakerView) -> int:
        """``acrossEraSelection AcrossEraCompare (hpure Proxy) hardForkChainSel`` (P:80-88)."""
        return across_era_selection(  # type: ignore[no-any-return]
            AcrossEraMode.ACROSS_ERA_COMPARE, None, self.eras, self.tails, a, b
        )

    def prefer_candidate(
        self,
        cfg: PerEraChainOrderConfig,
        ours: HardForkTiebreakerView,
        cand: HardForkTiebreakerView,
    ) -> ShouldSwitchOutcome[OneEraReasonForSwitch]:
        """``acrossEraSelection AcrossEraPreferCandidate cfg hardForkChainSel`` (P:94-106)."""
        return across_era_selection(  # type: ignore[no-any-return]
            AcrossEraMode.ACROSS_ERA_PREFER_CANDIDATE,
            cfg.per_era,
            self.eras,
            self.tails,
            ours,
            cand,
        )


# ---------------------------------------------------------------------------
# BlockSupportsProtocol (HardForkBlock xs) (P:161-183)
# ---------------------------------------------------------------------------


def _era_bcfg(bcfg: Sequence[Any] | None, era_index: int) -> Any:
    """The era's ``BlockConfig`` from ``getPerEraBlockConfig``, or ``None`` when none is held."""
    return None if bcfg is None else bcfg[era_index]


def tiebreaker_view(
    eras: Sequence[SingleEraChainSel], bcfg: Sequence[Any] | None, hdr: Any
) -> HardForkTiebreakerView:
    """``HardForkTiebreakerView`` of the era header's ``tiebreakerView``.

    ``hdr`` is a ``HardForkHeader`` (``era_index`` and the era's ``header``);
    ``bcfg`` the per-era block configs (``None`` when no era reads one).

    Haskell: ``tiebreakerView`` of ``BlockSupportsProtocol (HardForkBlock xs)`` (P:170-177).
    """
    i = hdr.era_index
    return HardForkTiebreakerView(i, eras[i].tiebreaker_view(_era_bcfg(bcfg, i), hdr.header))


def project_chain_order_config(
    eras: Sequence[SingleEraChainSel], bcfg: Sequence[Any] | None
) -> PerEraChainOrderConfig:
    """``PerEraChainOrderConfig`` of every era's ``projectChainOrderConfig``.

    Haskell: ``projectChainOrderConfig`` of ``BlockSupportsProtocol (HardForkBlock xs)`` (P:179-183).
    """
    return PerEraChainOrderConfig(
        tuple(eras[i].project_chain_order_config(_era_bcfg(bcfg, i)) for i in range(len(eras)))
    )
