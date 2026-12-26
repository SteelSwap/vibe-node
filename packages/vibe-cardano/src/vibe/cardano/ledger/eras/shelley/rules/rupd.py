"""The RUPD rule: the reward update's place in the epoch (``Cardano.Ledger.Shelley.Rules.Rupd``).

TICK runs RUPD once per tick, after NEWEPOCH (``bheadTransition``, Tick.hs:244-278), with
``RupdEnv nesBprev nesEs`` of the state *before* the tick and the ``nesRu`` NEWEPOCH
left. With ``e`` the tick slot's epoch, ``slot = epochInfoFirst e + sr`` and
``slotForce = slot + sr`` (``sr`` the randomness stabilisation window, ``4k/f``):

* at or before ``slot`` (``RewardsTooEarly``): no update (``SNothing``), whatever was
  there (the boundary already applied and cleared it);
* after ``slot``, up to ``slotForce`` (``RewardsJustRight``): start the pulser
  (``startStep``) the first time, then one pulse per tick (``pulseStep``), keep a
  ``Complete`` update;
* after ``slotForce`` (``RewardsTooLate``): complete it now (``completeStep``, after a
  ``startStep`` if nothing was started), so tools see the update before the boundary.

The pulsing branches tell a ``RupdEvent (succ e) rewards`` when the rewards found are
not empty (``tellRupd``). The phases are ``ledger.eras.shelley.pulsing_reward``. Conway
uses this rule unchanged (``type instance EraRule "RUPD" ConwayEra = Shelley.RUPD
ConwayEra``, Conway/Era.hs:247). Nothing on the live node's accept/reject path calls
this module before checkpoint C2.

Haskell: vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Rupd.hs
at cardano-ledger 8af7a3a9: ``RupdEnv`` :65-66, the ``STS`` instance :68-83,
``RupdEvent`` :85-89, ``tellRupd`` :93-96, ``RewardTiming``/``determineRewardTiming``
:98-105, ``rupdTransition`` :107-152.
"""

from __future__ import annotations

import enum
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.small_steps import STS, Rule

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import BlocksMade, Globals
    from vibe.cardano.ledger.eras.shelley.ledger_state import EpochState

__all__ = [
    "RUPD",
    "RewardTiming",
    "RupdEnv",
    "RupdEvent",
    "determine_reward_timing",
    "rupd_transition",
]


@dataclass(frozen=True, slots=True)
class RupdEnv:
    """``data RupdEnv era = RupdEnv BlocksMade (EpochState era)`` (Rupd.hs:65-66).

    TICK passes the *pre-tick* ``nesBprev`` and ``nesEs`` (``bheadTransition`` binds
    them from ``nes0``, Tick.hs:260 and :275).
    """

    blocks_made: BlocksMade
    epoch_state: EpochState


@dataclass(frozen=True, slots=True)
class RupdEvent:
    """``RupdEvent EpochNo (Map (Credential Staking) (Set Reward))`` (Rupd.hs:85-89).

    Told only for a non-empty map (``tellRupd``, Rupd.hs:93-96), by the pulsing
    branches; the epoch is ``succ e``, the epoch the rewards are paid in.
    """

    epoch: int
    rewards: Mapping[Any, Any]


class RewardTiming(enum.Enum):
    """``data RewardTiming = RewardsTooEarly | RewardsJustRight | RewardsTooLate`` (Rupd.hs:99)."""

    TOO_EARLY = "RewardsTooEarly"
    JUST_RIGHT = "RewardsJustRight"
    TOO_LATE = "RewardsTooLate"


def determine_reward_timing(
    current_slot: int, start_after_slot: int, end_slot: int
) -> RewardTiming:
    """``determineRewardTiming`` (Rupd.hs:101-105): too late past ``end_slot``, too early
    at or before ``start_after_slot``, just right between (the late test comes first).
    """
    if current_slot > end_slot:
        return RewardTiming.TOO_LATE
    if current_slot <= start_after_slot:
        return RewardTiming.TOO_EARLY
    return RewardTiming.JUST_RIGHT


def _tell_rupd(tell: Callable[[Any], None] | None, ev: RupdEvent) -> None:
    """``tellRupd``: tell the event only if its map is non-empty (Rupd.hs:93-96)."""
    if tell is not None and len(ev.rewards) != 0:
        tell(ev)


def rupd_transition(
    globals_: Globals,
    env: RupdEnv,
    ru: Any,
    s: int,
    tell: Callable[[Any], None] | None = None,
) -> Any:
    """RUPD's new ``nesRu`` (``StrictMaybe PulsingRewUpdate``; ``None`` is ``SNothing``).

    ``e = epochInfoEpoch ei s``; ``slotsPerEpoch = epochInfoSize ei e``; ``slot =
    epochInfoFirst ei e +* sr`` and ``slotForce = slot +* sr``; ``maxsupply = Coin
    maxLovelaceSupply``; then the branch of :func:`determine_reward_timing` (module
    docstring). ``tell`` receives the :class:`RupdEvent` s.

    Haskell: Cardano.Ledger.Shelley.Rules.Rupd.rupdTransition (Rupd.hs:107-152).
    """
    from vibe.cardano.ledger.eras.shelley.pulsing_reward import (
        complete_step,
        pulse_step,
        start_step,
    )
    from vibe.cardano.ledger.eras.shelley.reward_update import Complete, Pulsing

    ei = globals_.epoch_info
    sr = globals_.randomness_stabilisation_window
    e = ei.epoch_info_epoch(s)
    slots_per_epoch = ei.epoch_info_size(e)
    slot = ei.epoch_info_first(e) + sr
    slot_force = slot + sr
    max_supply = Coin(globals_.max_lovelace_supply)
    asc, k = globals_.active_slot_coeff, globals_.security_parameter
    timing = determine_reward_timing(s, slot, slot_force)
    if timing is RewardTiming.TOO_EARLY:  # waiting for the stability point
        return None
    if isinstance(ru, Complete):  # SJust p@(Complete _) -> pure (SJust p), both branches
        return ru
    if ru is not None and not isinstance(ru, Pulsing):
        raise TypeError(f"nesRu: not a PulsingRewUpdate: {type(ru).__name__}")
    b, es = env.blocks_made, env.epoch_state
    if timing is RewardTiming.JUST_RIGHT:
        if ru is None:  # the first opportunity to pulse: start pulsing (no event)
            return start_step(slots_per_epoch, b, es, max_supply, asc, k)
        ans, event = pulse_step(ru)  # we began pulsing earlier: another pulse
        _tell_rupd(tell, RupdEvent(e + 1, event))
        return ans
    # RewardsTooLate: complete now so that downstream tools see the update in time
    pulser = start_step(slots_per_epoch, b, es, max_supply, asc, k) if ru is None else ru
    reward, event = complete_step(pulser)
    _tell_rupd(tell, RupdEvent(e + 1, event))
    return reward


def _rupd_rule(r: Rule) -> Any:
    ctx = r.judgment_context()
    return rupd_transition(r.lift_sts(lambda g: g), ctx.env, ctx.state, ctx.signal, r.tell_event)


class RUPD(STS):
    """``instance STS (RUPD era)`` (Rupd.hs:68-83).

    Environment :class:`RupdEnv`; state ``StrictMaybe PulsingRewUpdate``; signal
    ``SlotNo``; ``BaseM`` ``ShelleyBase``; ``PredicateFailure`` ``Void``; events
    :class:`RupdEvent`. ``initialRules = [pure SNothing]`` is not ported (no caller
    starts a chain from it).
    """

    name = "RUPD"

    @classmethod
    def transition_rules(cls) -> Sequence[Callable[[Rule], Any]]:
        """``transitionRules = [rupdTransition]``."""
        return (_rupd_rule,)
