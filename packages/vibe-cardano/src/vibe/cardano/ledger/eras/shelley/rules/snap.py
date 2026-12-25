"""The SNAP rule: take the new mark snapshot and rotate mark -> set -> go.

At every epoch boundary the EPOCH rule runs SNAP first, on the ledger state as it
is after the reward update has been applied (Conway Epoch.hs:289-290). The new mark
is the instant stake resolved against the registered accounts and every registered
pool (``snapShotFromInstantStake``); the previous mark becomes the set snapshot (its
``PoolDistr`` computed now), the previous set becomes the go snapshot, and the fee
pot is recorded. ``ssStakeMarkPoolDistr`` is the new mark's ``PoolDistr``: NEWEPOCH
installs it as ``nesPd`` at the next boundary (ADR-7, ``new_epoch_pool_distr``).

Pre-Dijkstra marks carry a Leios committee size of 0, so the committee that rotates
into the set position is always empty.

Haskell (cardano-ledger 8af7a3a9): ``Cardano.Ledger.Shelley.Rules.Snap``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Snap.hs):
``SnapEvent`` :46-49, ``SnapEnv`` :56, the ``STS`` instance :58-66,
``snapTransition`` :75-104. Conway uses it unchanged
(``type instance EraRule "SNAP" ConwayEra = Shelley.SNAP ConwayEra``,
eras/conway/impl/src/Cardano/Ledger/Conway/Era.hs:249).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.credential import Credential
from vibe.cardano.ledger.core.keys import KeyHash
from vibe.cardano.ledger.core.state.snapshots import (
    MarkSnapShot,
    SnapShots,
    calculate_pool_distr,
    empty_snap_shots,
    mk_go_snap_shot,
    mk_set_snap_shot,
    snap_shot_from_instant_stake,
)
from vibe.cardano.ledger.core.state.stake import ActiveStake
from vibe.cardano.ledger.small_steps import STS, Rule

__all__ = ["SNAP", "SnapEnv", "StakeDistEvent", "snap_transition"]


@dataclass(frozen=True, slots=True)
class SnapEnv:
    """``data SnapEnv era = SnapEnv (LedgerState era) (PParams era)`` (Snap.hs:56).

    ``ledger_state`` is a :class:`~vibe.cardano.ledger.eras.shelley.ledger_state.LedgerState`;
    ``pparams`` (the current protocol parameters) is not read by ``snapTransition``.
    """

    ledger_state: Any
    pparams: Any


@dataclass(frozen=True, slots=True)
class StakeDistEvent:
    """``StakeDistEvent (Map (Credential Staking) (Coin, KeyHash StakePool))`` (Snap.hs:46-49).

    Holds the new mark's active stake; :attr:`stake_map` builds the event's map on
    demand, as the Haskell event is a lazy thunk that ``EPDiscard`` never forces.
    """

    active_stake: ActiveStake

    @property
    def stake_map(self) -> Mapping[Credential, tuple[Coin, KeyHash]]:
        """Each credential's stake (``fromCompact . unNonZero . swdStake``) and pool."""
        return {
            cred: (Coin(swd.swd_stake.un_non_zero.un_compact_coin), swd.swd_delegation)
            for cred, swd in self.active_stake.un_active_stake.items()
        }


def snap_transition(r: Rule) -> SnapShots:
    """``snapTransition`` (Snap.hs:75-104).

    Environment :class:`SnapEnv`, state the previous ``SnapShots``, signal the
    epoch being entered (stamped on the new mark).
    """
    ctx = r.judgment_context()
    env, s, e_no = ctx.env, ctx.state, ctx.signal
    ls = env.ledger_state
    utxo_state = ls.ls_utxo_state
    cert_state = ls.ls_cert_state
    # per the spec: stakeSnap = stakeDistr @era utxo dstate pstate
    istake_snap = snap_shot_from_instant_stake(
        utxo_state.utxos_instant_stake, cert_state.dstate, cert_state.pstate
    )
    r.tell_event(StakeDistEvent(istake_snap.ss_active_stake))
    return SnapShots(
        # Pre-Dijkstra eras have no Leios committee: size 0, empty when rotated.
        ss_stake_mark=MarkSnapShot(istake_snap, e_no, 0),
        # ssStakeMarkPoolDistr exists for performance reasons, see ADR-7
        ss_stake_mark_pool_distr=calculate_pool_distr(istake_snap),
        ss_stake_set=mk_set_snap_shot(s.ss_stake_mark, 0),
        ss_stake_go=mk_go_snap_shot(s.ss_stake_set),
        ss_fee=utxo_state.utxos_fees,
    )


class SNAP(STS):
    """``instance STS (SNAP era)`` (Snap.hs:58-66).

    Environment :class:`SnapEnv`; state ``SnapShots``; signal ``EpochNo``;
    ``PredicateFailure`` is ``Void`` (the rule never fails); event
    :class:`StakeDistEvent`; ``BaseM`` is ``ShelleyBase`` (unused).
    """

    name = "SNAP"

    @classmethod
    def initial_rules(cls) -> Sequence[Callable[[Rule], Any]]:
        """``initialRules = [pure emptySnapShots]``."""
        return (lambda _r: empty_snap_shots(),)

    @classmethod
    def transition_rules(cls) -> Sequence[Callable[[Rule], Any]]:
        """``transitionRules = [snapTransition]``."""
        return (snap_transition,)
