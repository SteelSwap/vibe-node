"""``Cardano.Ledger.Shelley.LedgerState.PulsingReward``: the reward update, spread over an epoch (M7.4.15b).

Haskell computes the reward update in three phases so that no single block pays for
the whole calculation (PulsingReward.hs:81-87):

1. :func:`start_step` (``startStep``), at the first slot past the randomness
   stabilisation window: everything fixed at that point (the pots, every pool's
   ``PoolRewardInfo`` and likelihood, the leader rewards) and a pulser over the go
   snapshot's delegators;
2. :func:`pulse_step` (``pulseStep``), once per block after that: the next
   ``pulseSize`` delegators' member rewards (``pulseM``);
3. :func:`complete_step` / :func:`complete_rupd` (``completeStep``,
   ``completeRupd``): the rest of the delegators (``completeM``) and the
   ``RewardUpdate`` itself, when the pulser has run dry, when RUPD runs out of time,
   or at the epoch boundary (Conway's NEWEPOCH).

The pulser's own step (``rewardStakePoolMember``, the ``Pulsable`` instance) is in
``ledger.eras.shelley.reward_update``. The pulser's balance *is* the go snapshot's
``ActiveStake`` map, so with a store-backed snapshot the delegators are read from
SQLite one pulse at a time and never held whole; ``fvAddrsRew`` (``Map.keysSet`` of the
accounts, which the encoding carries even after Babbage, where nothing reads it) is
frozen into the store too (``state_store.snapshots.freeze_account_keys``) when the
accounts are store-backed.

**PParams.** Python has no era-polymorphic ``PParams``. :func:`reward_pparams_view`
reads the getters ``startStep`` uses (``ppRhoL``, ``ppTauL``, ``ppDG``,
``ppProtocolVersionL``, and through :class:`~ledger.eras.shelley.rewards.RewardPParams`
``ppA0L``, ``ppNOptL``) from the Shelley, Alonzo, Babbage and Conway records, with
Babbage's and Conway's ``ppDG = const minBound``.

**Strictness.** ``startStep`` builds a ``Pulsing`` value whose fields are strict
(``Pulsing !RewardSnapShot !Pulser``, RewardUpdate.hs:341-345), and the ledger state
holding it is forced, so every value here is computed eagerly. A zero
``expectedBlocks`` (``d < 0.8`` and a zero ``(1 - d) * f * slotsPerEpoch``: Haskell's
"unsafe division", PulsingReward.hs:136-138) raises ``ZeroDivisionError`` where Haskell
raises "Ratio has zero denominator".

Haskell: vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/LedgerState/
PulsingReward.hs at cardano-ledger 8af7a3a9: ``startStep`` :89-212, ``pulseStep``
:217-225, ``completeStep`` :229-235, ``completeRupd`` :242-280, ``createRUpd``
:284-299, ``circulation`` :304-306, ``decayFactor`` :308-309, ``updateNonMyopic``
:311-329.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING, Any

from vibe.cardano.core_types import Credential, KeyHash
from vibe.cardano.ledger.core.base_types import (
    ActiveSlotCoeff,
    BlocksMade,
    ProtVer,
    UnitInterval,
)
from vibe.cardano.ledger.core.coin import Coin, DeltaCoin, rational_to_coin_via_floor
from vibe.cardano.ledger.core.rewards import RewardSet, reward_set_union
from vibe.cardano.ledger.core.state_codec import cred_ord
from vibe.cardano.ledger.eras.conway.era import hardfork_babbage_forgo_reward_prefilter
from vibe.cardano.ledger.eras.shelley.pool_rank import (
    Likelihood,
    NonMyopic,
    apply_decay,
    float32_from_rational,
    leader_probability,
    likelihood,
    likelihood_append,
    likelihood_mempty,
)
from vibe.cardano.ledger.eras.shelley.reward_update import (
    Complete,
    FreeVars,
    Pulsing,
    PulsingRewUpdate,
    RewardAns,
    RewardPulser,
    RewardSnapShot,
    RewardUpdate,
    pulser_complete_m,
    pulser_done,
    pulser_pulse_m,
)
from vibe.cardano.ledger.eras.shelley.rewards import (
    PoolRewardInfo,
    RewardPParams,
    leader_reward_to_general,
    mk_pool_reward_info,
    sum_rewards,
)

if TYPE_CHECKING:
    from vibe.cardano.ledger.eras.shelley.ledger_state import EpochState

__all__ = [
    "DECAY_FACTOR",
    "RewardEvent",
    "RewardPParamsView",
    "circulation",
    "complete_rupd",
    "complete_step",
    "create_rupd",
    "pulse_size",
    "pulse_step",
    "reward_pparams_view",
    "start_step",
    "update_non_myopic",
]

#: ``type RewardEvent = Map (Credential Staking) (Set Reward)`` (RewardUpdate.hs:85).
RewardEvent = Mapping[Credential, RewardSet]

#: ``decayFactor :: Float; decayFactor = 0.9`` (PulsingReward.hs:308-309): the single
#: nearest 9/10 (``fromRational``).
DECAY_FACTOR: float = float32_from_rational(Fraction(9, 10))

#: The literal ``0.8 :: Rational`` of ``d >= 0.8`` (PulsingReward.hs:134).
_EIGHT_TENTHS = Fraction(4, 5)

# ---------------------------------------------------------------------------
# PParams getters
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RewardPParamsView:
    """The previous epoch's parameters ``startStep`` reads (``pr = es ^. prevPParamsEpochStateL``).

    ``rho``/``tau``: ``ppRhoL``/``ppTauL``; ``d``: ``ppDG``; ``protocol_version``:
    ``ppProtocolVersionL``; ``reward``: what ``mkPoolRewardInfo pr`` reads.
    """

    rho: UnitInterval
    tau: UnitInterval
    d: UnitInterval
    protocol_version: ProtVer
    reward: RewardPParams


def reward_pparams_view(pp: Any) -> RewardPParamsView:
    """:class:`RewardPParamsView` of a Shelley, Alonzo, Babbage or Conway ``PParams``.

    ``ppDG`` is the record's ``d`` through Alonzo and ``const minBound`` from Babbage
    (Babbage/PParams.hs, Conway/PParams.hs:857); ``ppMaxPledgeLeverageG`` is
    ``SNothing`` before Dijkstra (Core/PParams.hs:511-514).
    """
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams

    if isinstance(pp, ConwayPParams):
        return RewardPParamsView(
            pp.cpp_rho,
            pp.cpp_tau,
            UnitInterval.min_bound(),
            pp.cpp_protocol_version,
            RewardPParams.of_conway(pp),
        )
    for prefix, has_d in (("bpp_", False), ("app_", True), ("spp_", True)):
        if hasattr(pp, prefix + "rho"):
            d = getattr(pp, prefix + "d") if has_d else UnitInterval.min_bound()
            return RewardPParamsView(
                getattr(pp, prefix + "rho"),
                getattr(pp, prefix + "tau"),
                d,
                getattr(pp, prefix + "protocol_version"),
                RewardPParams(d, getattr(pp, prefix + "a0"), getattr(pp, prefix + "n_opt")),
            )
    raise TypeError(f"not an era's PParams: {type(pp).__name__}")


def _prev_pparams(es: EpochState) -> Any:
    """``es ^. prevPParamsEpochStateL`` (``epochStateGovStateL . prevPParamsGovStateL``,
    LedgerState/Types.hs:616-617): a typed gov state's ``prev_pparams``.

    An undecoded or store-held gov state (``UndecodedGovState``, ``StoredPulserGovState``)
    is read through its typed Conway view (``typed_conway_gov_state``, M7.4.3), as the
    epoch state's other parameter accessors (``cur_pparams_epoch_state``,
    ``future_pparams_epoch_state``) read such a term as Conway's.

    Checked (M7.4.15b): the edited ``devnet-conway`` tick vectors
    (tests/conformance/vectors/ledger/tick/, ``prev-pparams`` and ``cur-pparams``) have
    previous and current parameters that differ in ``rho``, ``tau``, ``a0``, ``nOpt``
    and the protocol version; reading the current ones instead, whole or field by field,
    misses Haskell's ``Pulsing`` update on both (``conway/test_tick_vectors.py``).
    """
    gov = es.es_l_state.ls_utxo_state.utxos_gov_state
    if getattr(type(gov), "prev_pparams", None) is None:
        from vibe.cardano.ledger.eras.conway.governance.state import typed_conway_gov_state

        gov = typed_conway_gov_state(gov)
    return gov.prev_pparams


# ---------------------------------------------------------------------------
# Phase 1: startStep
# ---------------------------------------------------------------------------


def circulation(es: EpochState, supply: Coin) -> Coin:
    """``circulation (EpochState acnt _ _ _) supply = supply <-> casReserves acnt`` (:304-306)."""
    return supply - es.es_chain_account_state.cas_reserves


def pulse_size(num_stake_creds: int, security_param: int) -> int:
    """``max 1 (ceiling (numStakeCreds %. (knownNonZero @4 `mulNonZero` k)))`` (:114).

    The calculation should finish within the ``4k`` blocks expected between the start
    (``4k/f`` slots in) and the forced completion (``2k/f`` slots before the end).
    """
    return max(1, math.ceil(Fraction(num_stake_creds, 4 * security_param)))


def _account_keys(accounts_map: Mapping[Credential, Any]) -> Any:
    """``Map.keysSet (accounts ^. accountsMapL)`` (:201), a copy as of now.

    A store-backed accounts map is frozen into a ``rupd`` group of the store
    (``state_store.snapshots.freeze_account_keys``: an ``INSERT ... SELECT`` of the
    anchor's keys and the version's diff), so the set the pulser carries all epoch is
    not in memory; an in-memory map gives a ``frozenset``.
    """
    from vibe.cardano.ledger.state_store.snapshots import freeze_account_keys

    frozen = freeze_account_keys(accounts_map)
    return frozen if frozen is not None else frozenset(accounts_map)


def start_step(
    slots_per_epoch: int,
    b: BlocksMade,
    es: EpochState,
    max_supply: Coin,
    asc: ActiveSlotCoeff,
    secparam: int,
) -> Pulsing:
    """``startStep slotsPerEpoch b es maxSupply asc secparam`` (PulsingReward.hs:89-212).

    ``b`` is the blocks made in the epoch being rewarded (RUPD's ``nesBprev``), ``es``
    the epoch state (its go snapshot, reserves, accounts, previous parameters, fee pot
    ``ssFee`` and ``NonMyopic``). Returns ``Pulsing rewsnap (RSLP pulseSize free
    (unActiveStake activeStake) (RewardAns Map.empty Map.empty))``:

    * ``deltaR1 = floor (min 1 eta * rho * reserves)``, ``eta = 1`` when ``d >= 0.8``,
      else ``blocksMade % expectedBlocks`` with ``expectedBlocks = floor ((1 - d) * f *
      slotsPerEpoch)``;
    * ``rPot = ssFee + deltaR1``; ``deltaT1 = floor (tau * rPot)``; ``_R = rPot -
      deltaT1``; ``totalStake = circulation es maxSupply``;
    * ``mkPoolRewardInfo`` of every go-snapshot pool; the likelihoods of all of them
      (``Left sigma``: no blocks), the leader rewards of the block producers whose
      account is registered (or every one from Babbage,
      ``hardforkBabbageForgoRewardPrefilter``), folded in ascending pool order with
      ``Map.insertWith Set.union``.
    """
    go = es.es_snapshots.ss_stake_go.gs_snap_shot
    active_stake = go.ss_active_stake.un_active_stake
    total_active_stake = go.ss_total_active_stake
    stake_pool_snap_shots = go.ss_stake_pools_snap_shot
    num_stake_creds = len(active_stake)
    size = pulse_size(num_stake_creds, secparam)
    reserves = es.es_chain_account_state.cas_reserves.un_coin
    accounts_map = es.es_l_state.ls_cert_state.dstate.ds_accounts.accounts_map
    pr = reward_pparams_view(_prev_pparams(es))
    d = pr.d.unbound_rational()
    expected_blocks = math.floor((1 - d) * asc.val.unbound_rational() * Fraction(slots_per_epoch))
    blocks_made = sum(b.un_blocks_made.values())
    # eta | d >= 0.8 = 1 | otherwise = blocksMade % expectedBlocks (unsafe division)
    eta = Fraction(1) if d >= _EIGHT_TENTHS else Fraction(blocks_made, expected_blocks)
    delta_r1 = rational_to_coin_via_floor(
        min(Fraction(1), eta) * pr.rho.unbound_rational() * reserves
    )
    fees = es.es_snapshots.ss_fee
    r_pot = fees.un_coin + delta_r1.un_coin
    delta_t1 = math.floor(pr.tau.unbound_rational() * r_pot)
    r = Coin(r_pot - delta_t1)
    total_stake = circulation(es, max_supply)
    # allPoolInfo = VMap.mapWithKey mkPoolRewardInfoCurry stakePoolSnapShots (ascending)
    pool_ids = sorted(stake_pool_snap_shots, key=bytes)
    all_pool_info = {
        pid: mk_pool_reward_info(
            pr.reward,
            r,
            b,
            blocks_made,
            total_stake,
            total_active_stake,
            pid,
            stake_pool_snap_shots[pid],
        )
        for pid in pool_ids
    }
    block_producing: dict[KeyHash, PoolRewardInfo] = {
        pid: info for pid, info in all_pool_info.items() if isinstance(info, PoolRewardInfo)
    }
    new_likelihoods: dict[KeyHash, Likelihood] = {}
    for pid, info in all_pool_info.items():
        if isinstance(info, PoolRewardInfo):
            n, sigma = info.pool_blocks, info.pool_relative_stake
        else:  # Left (StakeShare sigma): this pool produced no blocks this epoch
            n, sigma = 0, info
        new_likelihoods[pid] = likelihood(n, leader_probability(asc, sigma, pr.d), slots_per_epoch)
    prefilter_gone = hardfork_babbage_forgo_reward_prefilter(pr.protocol_version)
    leaders: dict[Credential, RewardSet] = {}
    for info in block_producing.values():  # VMap.foldl collectLRs mempty, ascending pools
        account = info.pool_ps.spss_account_id.credential
        if prefilter_gone or account in accounts_map:  # isAccountRegistered
            lr = (leader_reward_to_general(info.pool_leader_reward),)
            old = leaders.get(account)
            # Map.insertWith Set.union k new: f new_value old_value = Set.union new old
            leaders[account] = lr if old is None else reward_set_union(lr, old)
    rewsnap = RewardSnapShot(
        rew_fees=fees,
        rew_protocol_version=pr.protocol_version,
        rew_non_myopic=es.es_non_myopic,
        rew_delta_r1=delta_r1,
        rew_r=r,
        rew_delta_t1=Coin(delta_t1),
        rew_likelihoods=new_likelihoods,
        rew_leaders=dict(sorted(leaders.items(), key=lambda kv: cred_ord(kv[0]))),
    )
    free = FreeVars(
        fv_addrs_rew=_account_keys(accounts_map),
        fv_total_stake=total_stake,
        fv_prot_ver=pr.protocol_version,
        fv_pool_reward_info=block_producing,
    )
    pulser = RewardPulser(size, free, active_stake, RewardAns({}, {}))
    return Pulsing(rewsnap, pulser)


# ---------------------------------------------------------------------------
# Phases 2 and 3
# ---------------------------------------------------------------------------


def pulse_step(p: PulsingRewUpdate) -> tuple[PulsingRewUpdate, RewardEvent]:
    """``pulseStep`` (PulsingReward.hs:217-225): one pulse, or the completion.

    ``Complete`` stays (no event); a ``Pulsing`` whose pulser is ``done`` is completed
    (:func:`complete_step`); otherwise ``pulseM`` and the pulse's ``recentRewardAns``
    as the event.
    """
    if isinstance(p, Complete):
        return p, {}
    if pulser_done(p.pulser):
        return complete_step(p)
    p2 = pulser_pulse_m(p.pulser)
    return Pulsing(p.snapshot, p2), p2.ans.recent_reward_ans


def complete_step(p: PulsingRewUpdate) -> tuple[PulsingRewUpdate, RewardEvent]:
    """``completeStep`` (PulsingReward.hs:229-235): ``Complete`` of :func:`complete_rupd`."""
    if isinstance(p, Complete):
        return p, {}
    ru, event = complete_rupd(p)
    return Complete(ru), event


def _union_with_union(
    a: Mapping[Credential, RewardSet], b: Mapping[Credential, RewardSet]
) -> dict[Credential, RewardSet]:
    """``Map.unionWith Set.union a b`` (left-biased in both maps), in ascending ``Ord``."""
    out = dict(a)
    for k, v in b.items():
        old = out.get(k)
        out[k] = v if old is None else reward_set_union(old, v)
    return dict(sorted(out.items(), key=lambda kv: cred_ord(kv[0])))


def complete_rupd(p: PulsingRewUpdate) -> tuple[RewardUpdate, RewardEvent]:
    """``completeRupd`` (PulsingReward.hs:242-280): finish the pulser, build the update.

    ``RewardAns rs_ events <- completeM pulser``; ``rs' = Map.map Set.singleton rs_``;
    ``rs'' = Map.unionWith Set.union rs' lrewards``; ``events' = Map.unionWith
    Set.union events lrewards``; ``deltaR2 = oldr <-> sumRewards protVer rs''``. The
    event is ``Map.unionWith Set.union rs' events'`` if the pulser never pulsed (its
    ``accumRewardAns`` was empty before ``completeM``), else ``events'``. The update:
    ``deltaT = deltaT1``, ``deltaR = invert deltaR1 <> deltaR2``, ``rs = rs''``,
    ``deltaF = invert ssFee``, ``nonMyopic = updateNonMyopic nm oldr newLikelihoods``.
    """
    if isinstance(p, Complete):
        return p.reward_update, {}
    snap, pulser = p.snapshot, p.pulser
    never_pulsed = len(pulser.ans.accum_reward_ans) == 0  # Map.null prev
    done = pulser_complete_m(pulser)
    rs1 = {c: (r,) for c, r in done.accum_reward_ans.items()}  # Map.map Set.singleton
    lrewards = snap.rew_leaders
    rs2 = _union_with_union(rs1, lrewards)
    events2 = _union_with_union(done.recent_reward_ans, lrewards)
    delta_r2 = snap.rew_r.un_coin - sum_rewards(snap.rew_protocol_version, rs2).un_coin
    new_event = _union_with_union(rs1, events2) if never_pulsed else events2
    ru = RewardUpdate(
        delta_t=DeltaCoin(snap.rew_delta_t1.un_coin),
        delta_r=DeltaCoin(-snap.rew_delta_r1.un_coin + delta_r2),
        rs=rs2,
        delta_f=DeltaCoin(-snap.rew_fees.un_coin),
        non_myopic=update_non_myopic(snap.rew_non_myopic, snap.rew_r, snap.rew_likelihoods),
    )
    return ru, new_event


def create_rupd(
    slots_per_epoch: int,
    blocks_made: BlocksMade,
    es: EpochState,
    max_supply: Coin,
    asc: ActiveSlotCoeff,
    secparam: int,
) -> RewardUpdate:
    """``createRUpd`` (PulsingReward.hs:284-299): all three phases at once, events dropped.

    ``startStep``, one ``pulseStep``, then ``completeRupd`` of a still-pulsing result.
    Not used by the rules (Haskell's tests and tools call it).
    """
    step1 = start_step(slots_per_epoch, blocks_made, es, max_supply, asc, secparam)
    step2, _event = pulse_step(step1)
    if isinstance(step2, Complete):
        return step2.reward_update
    return complete_rupd(step2)[0]


def update_non_myopic(
    nm: NonMyopic, r_pot: Coin, new_likelihoods: Mapping[KeyHash, Likelihood]
) -> NonMyopic:
    """``updateNonMyopic nm rPot_ newLikelihoods`` (PulsingReward.hs:311-329).

    Every pool of ``newLikelihoods`` (the go snapshot's): its previous likelihood
    decayed (``applyDecay decayFactor``; ``mempty`` for a pool with no history) ``<>``
    the new one; pools only in the history are dropped. ``rewardPotNM = rPot_``.
    """
    history = nm.likelihoods_nm
    updated: dict[KeyHash, Likelihood] = {}
    for kh in sorted(new_likelihoods, key=bytes):
        old = history.get(kh)
        prior = likelihood_mempty() if old is None else apply_decay(DECAY_FACTOR, tuple(old))
        updated[kh] = likelihood_append(prior, new_likelihoods[kh])
    return NonMyopic(updated, r_pot)
