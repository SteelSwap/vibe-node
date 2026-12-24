"""Mark/set/go stake snapshots: contract for ``Cardano.Ledger.State.SnapShots``.

This is the ledger-core 1.23 layout (core CHANGELOG, "Differentiate stake snapshots
by phase"): ``SnapShots`` holds one ``MarkSnapShot``, one ``SetSnapShot`` (with the
seated Leios committee) and one ``GoSnapShot``. Redundant fields that Haskell does not
serialize (``ssStakeMarkPoolDistr``, ``ssTotalActiveStake``, ``ssPoolDistr``) are
still record fields; the codec (m7.4.4) recomputes them on decode as Haskell does.

Haskell: Cardano.Ledger.State.SnapShots
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs).

Python representation: ``Map``/``VMap`` are ``Mapping``, ``Set`` is ``AbstractSet``,
``StrictMaybe a`` is ``a | None``, ``Rational`` is ``fractions.Fraction``,
``EpochNo``/``Word16``/``Int`` are ``int``.

Forward references (contracts not on ``main`` yet; named in annotations only, never
imported): ``Coin``, ``CompactCoin`` (``CompactForm Coin``; m7.4.0a
``ledger.core.coin``); ``NonZero``, ``UnitInterval`` (m7.4.0a
``ledger.core.base_types``); ``KeyHash``, ``VRFVerKeyHash`` (m7.1.0
``ledger.core.keys``); ``AccountId`` (m7.1.0 ``ledger.core.address``); ``Credential``
(m7.1.0 ``ledger.core.credential``).
"""

# ruff: noqa: F821

from __future__ import annotations

from collections.abc import Callable, Mapping, Set
from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING

from vibe.cardano.ledger.core.state.leios_committee import LeiosCommittee
from vibe.cardano.ledger.core.state.pool_distr import PoolDistr
from vibe.cardano.ledger.core.state.stake import ActiveStake
from vibe.cardano.ledger.core.state.stake_pool import BlsKeyState

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.state.cert_state import DState, PState
    from vibe.cardano.ledger.core.state.stake import InstantStake, Stake
    from vibe.cardano.ledger.core.state.stake_pool import StakePoolState

__haskell_api__ = "Cardano.Ledger.State.SnapShots"

_OWNER = "m7.4.13-snap-poolreap"


@dataclass(frozen=True, slots=True)
class StakePoolSnapShot:
    """Per-pool data the reward calculation needs, frozen at snapshot time.

    Haskell: Cardano.Ledger.State.SnapShots.StakePoolSnapShot
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:184-215,
    codec :280-321).
    """

    spss_stake: CompactCoin
    spss_stake_ratio: Fraction
    spss_self_delegated_owners: Set[KeyHash]
    spss_self_delegated_owners_stake: Coin
    spss_vrf: VRFVerKeyHash
    spss_bls_key: BlsKeyState | None
    spss_pledge: Coin
    spss_cost: Coin
    spss_margin: UnitInterval
    spss_num_delegators: int
    spss_account_id: AccountId


@dataclass(frozen=True, slots=True)
class SnapShot:
    """One stake distribution snapshot; encoded as ``[active_stake, stake_pools]``.

    ``ss_total_active_stake`` is not encoded; the decoder recomputes it (``mkSnapShot``).
    The decoder also accepts the pre-1.23 3-element form.

    Haskell: Cardano.Ledger.State.SnapShots.SnapShot
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:316-327,
    codec :333-369).
    """

    ss_active_stake: ActiveStake
    ss_total_active_stake: NonZero[Coin]
    ss_stake_pools_snap_shot: Mapping[KeyHash, StakePoolSnapShot]


@dataclass(frozen=True, slots=True)
class MarkSnapShot:
    """The freshest snapshot, the epoch it was taken at, and the Leios committee size.

    Haskell: Cardano.Ledger.State.SnapShots.MarkSnapShot
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:381-391,
    codec :397-411).
    """

    ms_snap_shot: SnapShot
    ms_epoch_no: int
    ms_leios_committee_size: int


@dataclass(frozen=True, slots=True)
class SetSnapShot:
    """The leader-election snapshot; encoded as ``[snapshot, leios_committee]``.

    ``ss_pool_distr`` is not encoded; the decoder recomputes it with
    ``calculatePoolDistr``.

    Haskell: Cardano.Ledger.State.SnapShots.SetSnapShot
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:424-433,
    codec :439-459).
    """

    ss_snap_shot: SnapShot
    ss_pool_distr: PoolDistr
    ss_leios_committee: LeiosCommittee


@dataclass(frozen=True, slots=True)
class GoSnapShot:
    """The oldest snapshot, consumed by the reward calculation; encoded as ``[snapshot]``.

    Haskell: Cardano.Ledger.State.SnapShots.GoSnapShot
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:469-473,
    codec :479-489).
    """

    gs_snap_shot: SnapShot


@dataclass(frozen=True, slots=True)
class SnapShots:
    """The three snapshots and the fee pot; encoded as ``[mark, set, go, fee]``.

    ``ss_stake_mark_pool_distr`` is not encoded (and is lazy in Haskell).

    Haskell: Cardano.Ledger.State.SnapShots.SnapShots
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:529-539,
    codec :543-563).
    """

    ss_stake_mark: MarkSnapShot
    ss_stake_mark_pool_distr: PoolDistr
    ss_stake_set: SetSnapShot
    ss_stake_go: GoSnapShot
    ss_fee: Coin


def sum_stake_per_pool(
    delegs: Mapping[Credential, KeyHash], stake: Stake
) -> Mapping[KeyHash, Coin]:
    """Stake per pool; pools without stake are absent.

    Haskell: Cardano.Ledger.State.SnapShots.sumStakePerPool
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:126-138).
    """
    raise NotImplementedError(_OWNER)


def max_pool_(
    a0: NonNegativeInterval,
    n_opt: NonZero[int],
    r: Coin,
    sigma: Fraction,
    p_r: Fraction,
    max_pledge_leverage: NonNegativeInterval | None,
) -> Coin:
    """The most a pool can earn: ``maxPool'`` (m7.4.14), exact, floored once at the end.

    ``floor (r / (1 + a0) * (sigma' + p' * a0 * (sigma' - p' * (z0 - sigma') / z0) / z0))``
    with ``z0 = 1 / nOpt``, ``sigma' = min sigma z0`` (and, with CIP-50's
    ``maxPledgeLeverage = SJust l``, also at most ``l * pR``) and ``p' = min pR z0``.

    Haskell: Cardano.Ledger.State.SnapShots.maxPool'
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:140-165).
    """
    import math

    from vibe.cardano.ledger.core.coin import Coin as _Coin

    z0 = 1 / Fraction(n_opt.un_non_zero)  # recipNonZero . toRatioNonZero
    sigma_ = min(sigma, z0)
    if max_pledge_leverage is not None:
        sigma_ = min(max_pledge_leverage.unbound_rational() * p_r, sigma_)
    p_ = min(p_r, z0)
    a = a0.unbound_rational()
    factor1 = Fraction(r.un_coin) / (1 + a)
    factor4 = (z0 - sigma_) / z0
    factor3 = (sigma_ - p_ * factor4) / z0
    factor2 = sigma_ + p_ * a * factor3
    return _Coin(math.floor(factor1 * factor2))


def max_pool(pp: object, r: Coin, sigma: Fraction, p_r: Fraction) -> Coin:
    """``maxPool``: :func:`max_pool_` with ``ppA0L``, ``ppNOptL`` (0 read as 1) and
    ``ppMaxPledgeLeverageG`` of ``pp`` (m7.4.14).

    ``pp`` is a ``vibe.cardano.ledger.eras.shelley.rewards.RewardPParams`` (its fields
    are the getters; Python has no era-polymorphic ``PParams``).

    Haskell: Cardano.Ledger.State.SnapShots.maxPool
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:167-179).
    """
    from vibe.cardano.ledger.core.base_types import NonZero as _NonZero

    n_opt = pp.pp_n_opt  # type: ignore[attr-defined]
    nz = _NonZero(n_opt if n_opt != 0 else 1)  # nonZeroOr knownNonZeroBounded @1
    return max_pool_(pp.pp_a0, nz, r, sigma, p_r, pp.pp_max_pledge_leverage)  # type: ignore[attr-defined]


def mk_stake_pool_snap_shot(
    active_stake: ActiveStake, total_active_stake: NonZero[Coin], state: StakePoolState
) -> StakePoolSnapShot:
    """Project a pool's state onto its snapshot entry.

    Haskell: Cardano.Ledger.State.SnapShots.mkStakePoolSnapShot
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:217-258).
    """
    raise NotImplementedError(_OWNER)


def mk_snap_shot(
    active_stake: ActiveStake, stake_pools: Mapping[KeyHash, StakePoolSnapShot]
) -> SnapShot:
    """Build a snapshot, computing its total active stake.

    Haskell: Cardano.Ledger.State.SnapShots.mkSnapShot
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:589-596).
    """
    from vibe.cardano.ledger.core.state_codec import mk_snap_shot as impl

    return impl(active_stake, stake_pools)


def mk_set_snap_shot(mark: MarkSnapShot, max_key_age: int) -> SetSnapShot:
    """Rotate a mark snapshot into the set position (pool distribution, Leios committee).

    Haskell: Cardano.Ledger.State.SnapShots.mkSetSnapShot
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:496-516).
    """
    raise NotImplementedError(_OWNER)


def mk_go_snap_shot(set_snap_shot: SetSnapShot) -> GoSnapShot:
    """Rotate a set snapshot into the go position.

    Haskell: Cardano.Ledger.State.SnapShots.mkGoSnapShot
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:518-521).
    """
    raise NotImplementedError(_OWNER)


def empty_snap_shots() -> SnapShots:
    """The snapshots of a fresh ledger state.

    Haskell: Cardano.Ledger.State.SnapShots.emptySnapShots
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:581-587).
    """
    raise NotImplementedError(_OWNER)


def snap_shot_from_instant_stake(
    instant_stake: InstantStake, dstate: DState, pstate: PState
) -> SnapShot:
    """Resolve the instant stake against registrations and pools into a snapshot.

    Haskell: Cardano.Ledger.State.SnapShots.snapShotFromInstantStake
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:619-631).
    """
    raise NotImplementedError(_OWNER)


def calculate_pool_stake(
    include_hash: Callable[[KeyHash], bool], active_stake: ActiveStake
) -> Mapping[KeyHash, CompactCoin]:
    """Stake per pool for the pools ``include_hash`` accepts.

    Haskell: Cardano.Ledger.State.SnapShots.calculatePoolStake
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:635-645).
    """
    raise NotImplementedError(_OWNER)


def calculate_pool_distr(snap_shot: SnapShot) -> PoolDistr:
    """The leader-election distribution of a snapshot.

    Haskell: Cardano.Ledger.State.SnapShots.calculatePoolDistr
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:647-648).
    """
    from vibe.cardano.ledger.core.state_codec import calculate_pool_distr as impl

    return impl(snap_shot)
