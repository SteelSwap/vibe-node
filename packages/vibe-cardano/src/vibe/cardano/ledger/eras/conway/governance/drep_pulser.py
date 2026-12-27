"""The DRep pulser: the DRep and SPO voting stake, computed a chunk of accounts per tick.

``DRepPulsingState`` is either a running pulser (``DRPulsing``) or its result
(``DRComplete``). At each epoch boundary EPOCH builds a fresh pulser over that boundary's
accounts, instant stake, registered DReps, proposals and pool distribution
(``setFreshDRepPulsingState``); every tick of the epoch that is not a boundary pulses it
once (NEWEPOCH, ``pulseDRepPulsingState``), folding ``computeDRepDistr`` over the next
``dpPulseSize`` accounts in key order; when the last chunk is done the pulser runs RATIFY
on its snapshot and becomes ``DRComplete``. Whoever needs the result before then finishes
it (``finishDRepPulser``: the remaining accounts in one fold, then RATIFY), and the
encoder always writes the finished form: Haskell never serialises a running pulser.

**Every exposed value equals Haskell's at every tick.** ``computeDRepDistr`` is a strict
left fold over the accounts in ``Ord``; a pulse folds the next chunk into the partial
result and ``finishDRepPulser`` folds the rest, so the result after any number of pulses
is the one fold over all accounts (a left fold over a concatenation is the fold of the
second part started from the fold of the first). Haskell exposes the pulser only through
``finishDRepPulser`` (queries, ``psDRepDistrG``, ``extractDRepPulsingState``, ``Eq``,
``EncCBOR``), so the pulse size and the tick count change nothing observable; this port
keeps them anyway (``dpPulseSize = floor (max 1 (numAccounts % 4k))``, one pulse per
tick) because they decide *when* the work is done, which is how Haskell spreads the
boundary's DRep-distribution work over the epoch.

**Paging by key (Elder, Q24, 2026-12-24).** This module is the first long-reading
consumer of frozen snapshots: a pulser reads its boundary copy of the accounts for a
whole epoch. ``Map.take n (Map.drop i dpAccounts)`` becomes, over the store's frozen
``drep_pulser`` group, ``WHERE key > cursor ORDER BY key LIMIT n`` with the chunk's
instant stake joined in (``snapshots.drep_pulser_page``): the cursor is the last key the
previous chunks consumed, which is the ``i``-th key in ``Ord`` because the group never
changes. ``dp_index`` is still kept (``done`` is ``dpIndex >= size``). An in-memory
pulser takes a sorted copy of the accounts (``OrderedAccounts``), as Haskell's ``Map``
is a sorted snapshot.

**RATIFY is the pulser's dictionary.** The ``DRepPulser`` GADT constructor carries a
``RunConwayRatify era`` dictionary (DRepPulser.hs:250-284, the class :365-386); its only
Conway instance is ``applySTS @(RATIFY ConwayEra)``. ``dp_ratify`` holds it here and is
always ``rules.ratify.ratify_transition`` (M7.4.17), the full RATIFY rule (Ratify.hs:309-361),
unless a test passes another; ``finishDRepPulser`` runs it over the finished
distributions (M7.4.16b, VNODE-662), so the ``RatifyState`` half of ``DRComplete``, and
the bytes the encoder writes for a running pulser, are Haskell's. Haskell's
``finishDRepPulser`` result is a lazy pair: the snapshot (``psDRepDistrG``, the stake
queries) never forces RATIFY. ``finish_pulsing_snapshot`` is that first component on its
own; ``finish_drep_pulser`` gives both.

Haskell: Cardano.Ledger.Conway.Governance.DRepPulser
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/DRepPulser.hs,
cardano-ledger 8af7a3a9), ``setFreshDRepPulsingState``/``forceDRepPulsingState``/
``conwayGovStateDRepDistrG`` in Cardano.Ledger.Conway.Governance
(.../Conway/Governance.hs:292-298, 462-527), the pulse in NEWEPOCH
(.../Conway/Rules/NewEpoch.hs:161-166), and ``Data.Pulse``
(vendor/cardano-ledger/libs/cardano-data/src/Data/Pulse.hs:115-116).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from math import floor
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from vibe.cardano.binary import decoder as bd
from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.core_types import Credential, KeyHash
from vibe.cardano.ledger.core.base_types import unsafe_non_zero
from vibe.cardano.ledger.core.coin import Coin, CompactCoin, add_compact_coin
from vibe.cardano.ledger.core.credential import (
    cred_ord,
    decode_credential,
    key_hash_obj,
    script_hash_obj,
)
from vibe.cardano.ledger.eras.conway.governance import _wire as w
from vibe.cardano.ledger.eras.conway.governance.proposals import (
    GovActionState,
    decode_gov_action_state,
    encode_gov_action_state,
)
from vibe.cardano.ledger.eras.conway.rules.ratify import ratify_transition
from vibe.cardano.ledger.eras.conway.tx_cert import (
    DRep,
    DRepAlwaysAbstain,
    DRepAlwaysNoConfidence,
    DRepKeyHash,
    DRepScriptHash,
)

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import Globals
    from vibe.cardano.ledger.core.state.cert_state import CommitteeState
    from vibe.cardano.ledger.core.state.pool_distr import PoolDistr
    from vibe.cardano.ledger.core.state.stake_pool import StakePoolState
    from vibe.cardano.ledger.eras.conway.governance.enact import (
        EnactState,
        RatifyEnv,
        RatifySignal,
        RatifyState,
        VotingStakePoolDistr,
    )
    from vibe.cardano.ledger.eras.conway.state.stake import ConwayInstantStake
    from vibe.cardano.ledger.eras.shelley.ledger_state import EpochState

__all__ = [
    "DRComplete",
    "DRPulsing",
    "DRepPulser",
    "DRepPulsingState",
    "OrderedAccounts",
    "PulsingSnapshot",
    "RatifyRule",
    "complete_drep_pulsing_state",
    "compute_drep_distr",
    "decode_drep_pulsing_state",
    "done",
    "drep_pulse_size",
    "encode_drep_pulsing_state",
    "extract_drep_pulsing_state",
    "finish_drep_pulser",
    "finish_pulsing_snapshot",
    "fresh_drep_pulser",
    "ps_drep_distr_g",
    "pulse",
    "pulse_drep_pulsing_state",
    "run_conway_ratify",
    "set_fresh_drep_pulsing_state",
]

_FINISH_PAGE = 4096
"""Accounts per store read when ``finishDRepPulser`` folds the rest (a memory bound only)."""


@dataclass(frozen=True, slots=True)
class PulsingSnapshot:
    """The previous epoch's data the pulser works from, kept for queries after it completes.

    Encoded as a 4-element list in field order.

    Haskell: Cardano.Ledger.Conway.Governance.DRepPulser.PulsingSnapshot
    (DRepPulser.hs:98-104, codec :147-172; ``def = PulsingSnapshot mempty def def def``
    :144-145).
    """

    ps_proposals: Sequence[GovActionState] = ()
    ps_drep_distr: Mapping[DRep, CompactCoin] = field(default_factory=lambda: MappingProxyType({}))
    ps_drep_state: Mapping[Credential, Any] = field(default_factory=lambda: MappingProxyType({}))
    ps_pool_distr: Mapping[KeyHash, CompactCoin] = field(
        default_factory=lambda: MappingProxyType({})
    )


@dataclass(frozen=True, slots=True)
class DRComplete:
    """A finished pulser: its snapshot and the ratification result.

    Haskell: ``DRComplete !(PulsingSnapshot era) !(RatifyState era)``
    (DRepPulser.hs:436-440).
    """

    snapshot: PulsingSnapshot
    ratify_state: RatifyState


# ---------------------------------------------------------------------------
# RunConwayRatify (DRepPulser.hs:365-386)
# ---------------------------------------------------------------------------

type RatifyRule = Callable[[Globals, RatifyEnv, RatifyState, RatifySignal], RatifyState]
"""``applySTS @(RATIFY era)`` run in ``Reader Globals``; its failure type is ``Void``.

The ``RunConwayRatify ConwayEra`` instance is ``rules.ratify.ratify_transition``
(DRepPulser.hs:365-386; Ratify.hs:309-361), every pulser's default.
"""


def run_conway_ratify(
    rule: RatifyRule,
    globals_: Globals,
    env: RatifyEnv,
    state: RatifyState,
    signal: RatifySignal,
) -> RatifyState:
    """``runConwayRatify``: RATIFY on the signal in ratification priority order.

    Haskell: ``RunConwayRatify.runConwayRatify`` (DRepPulser.hs:375-386): ``applySTS``
    of ``TRC (env, state, RatifySignal (reorderActions sig))``; ``PredicateFailure
    RATIFY`` is ``Void``, so it never fails.
    """
    from vibe.cardano.ledger.eras.conway.governance.enact import RatifySignal, reorder_actions

    return rule(globals_, env, state, RatifySignal(reorder_actions(signal.un_ratify_signal)))


# ---------------------------------------------------------------------------
# The accounts a pulser reads
# ---------------------------------------------------------------------------


class OrderedAccounts(Mapping[Credential, Any]):
    """An in-memory ``dpAccounts``: a copy of the boundary's accounts, sorted in ``Ord``.

    Each value is the ``DRepPulserAccount`` projection (balance, pool and DRep delegation),
    the fields the pulser and ``defaultStakePoolVote`` read (Q26, 2026-12-23), as the
    store's ``drep_pulser`` group keeps them. ``page(i, n)`` is ``Map.take n (Map.drop i m)``.
    """

    __slots__ = ("_keys", "_map")

    def __init__(self, accounts: Mapping[Credential, Any]) -> None:
        from vibe.cardano.ledger.state_store.snapshots import DRepPulserAccount

        self._map = {
            c: DRepPulserAccount(s.balance, s.stake_pool_delegation, s.drep_delegation)
            for c, s in accounts.items()
        }
        self._keys = tuple(sorted(self._map, key=cred_ord))

    def __getitem__(self, k: Credential) -> Any:
        return self._map[k]

    def __len__(self) -> int:
        return len(self._keys)

    def __iter__(self) -> Iterator[Credential]:
        return iter(self._keys)

    def page(self, index: int, n: int) -> list[tuple[Credential, Any]]:
        m = self._map
        return [(k, m[k]) for k in self._keys[index : index + n]]

    def __repr__(self) -> str:
        return f"OrderedAccounts({len(self._keys)} accounts)"


# ---------------------------------------------------------------------------
# DRepPulser (DRepPulser.hs:250-316)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, eq=False)
class DRepPulser:
    """A running DRep pulser; field names and order are Haskell's ``DRepPulser``.

    ``dp_ratify`` is the ``RunConwayRatify era`` dictionary the constructor carries:
    ``rules.ratify.ratify_transition`` (the only Conway instance) unless a test passes
    another.
    ``dp_cursor`` is not Haskell state: over a store group it is the key of the last
    account consumed (``None`` before the first), so the next chunk is read by key; it is
    always the ``dp_index``-th key in ``Ord``.

    ``Eq`` is Haskell's: two pulsers are equal when their finished results are
    (DRepPulser.hs:286-290), which runs RATIFY.

    Haskell: Cardano.Ledger.Conway.Governance.DRepPulser.DRepPulser (DRepPulser.hs:250-284).
    """

    dp_pulse_size: int
    dp_accounts: Mapping[Credential, Any]
    dp_index: int
    dp_instant_stake: ConwayInstantStake
    dp_voting_stake_pool_distr: VotingStakePoolDistr
    dp_drep_distr: Mapping[DRep, CompactCoin]
    dp_drep_state: Mapping[Credential, Any]
    dp_current_epoch: int
    dp_committee_state: CommitteeState
    dp_enact_state: EnactState
    dp_proposals: Sequence[GovActionState]
    dp_proposal_deposits: Mapping[Credential, CompactCoin]
    dp_globals: Globals
    dp_stake_pools: Mapping[KeyHash, StakePoolState]
    dp_ratify: RatifyRule = ratify_transition
    dp_cursor: bytes | None = None

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, DRepPulser):
            return NotImplemented
        return _finished_eq(DRPulsing(self), DRPulsing(other))

    __hash__ = None  # type: ignore[assignment]


@dataclass(frozen=True, slots=True, eq=False)
class DRPulsing:
    """``DRPulsing !(DRepPulser era Identity (RatifyState era))`` (DRepPulser.hs:436-437).

    ``Eq (DRepPulsingState era)`` compares the finished forms (DRepPulser.hs:461-462).
    """

    pulser: DRepPulser

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, (DRPulsing, DRComplete)):
            return NotImplemented
        return _finished_eq(self, other)

    __hash__ = None  # type: ignore[assignment]


type DRepPulsingState = DRPulsing | DRComplete
"""``DRepPulsingState era`` (DRepPulser.hs:436-441)."""


def _finished_eq(x: DRepPulsingState, y: DRepPulsingState) -> bool:
    return finish_drep_pulser(x) == finish_drep_pulser(y)


def done(p: DRepPulser) -> bool:
    """``Pulsable.done``: ``dpIndex >= Map.size (dpAccounts ^. accountsMapL)`` (DRepPulser.hs:293)."""
    return p.dp_index >= len(p.dp_accounts)


def _chunk(
    p: DRepPulser, n: int
) -> tuple[list[tuple[Credential, Any]], Mapping[Credential, CompactCoin], bytes | None]:
    """``Map.take n (Map.drop dpIndex accounts)``, the instant stake to look its keys up
    in, and the cursor after it (DRepPulser.hs:300, 402).
    """
    from vibe.cardano.ledger.state_store.snapshots import FrozenMap, drep_pulser_page

    acc = p.dp_accounts
    stake = p.dp_instant_stake.cis_credential_stake
    if isinstance(acc, FrozenMap):
        if isinstance(stake, FrozenMap) and stake.group is acc.group:
            return drep_pulser_page(acc, stake, p.dp_cursor, n)
        items, _, cursor = drep_pulser_page(acc, None, p.dp_cursor, n)
        return items, stake, cursor
    if isinstance(acc, OrderedAccounts):
        return acc.page(p.dp_index, n), stake, None
    raise TypeError(f"dpAccounts must be OrderedAccounts or a frozen store map, not {type(acc)}")


# ---------------------------------------------------------------------------
# computeDRepDistr (DRepPulser.hs:175-242)
# ---------------------------------------------------------------------------


def _drep_credential(d: DRepKeyHash | DRepScriptHash) -> Credential:
    if type(d) is DRepKeyHash:
        return key_hash_obj(d.key_hash)
    return script_hash_obj(d.script_hash)  # type: ignore[union-attr]


def compute_drep_distr(
    instant_stake: Mapping[Credential, CompactCoin],
    reg_dreps: Mapping[Credential, Any],
    proposal_deposits: Mapping[Credential, CompactCoin],
    vp_distr: VotingStakePoolDistr,
    drep_distr: Mapping[DRep, CompactCoin],
    accounts: Iterable[tuple[Credential, Any]],
) -> tuple[dict[DRep, CompactCoin], VotingStakePoolDistr]:
    """Fold a chunk of accounts (in ``Ord``) into the DRep and SPO voting distributions.

    For each account delegated to a DRep: add its instant stake, its proposal deposits
    and its balance to that DRep, when the DRep is ``AlwaysAbstain``, ``AlwaysNoConfidence``
    or a *registered* credential (an unregistered one is skipped: ledger #4772); the entry
    is inserted even when the sum is 0. For each account delegated to a pool that is in
    the voting distribution and that has proposal deposits: add only the deposits to that
    pool (SNAP already counted its stake and balance) and to the total. ``CompactCoin``
    sums wrap at 2^64 (``Semigroup`` via ``Sum Word64``); the total is a ``Coin``.

    Pure: ``drep_distr`` and ``vp_distr`` are not changed; the results are new values (the
    pool map is copied only if a deposit lands in it).

    Haskell: ``computeDRepDistr`` (DRepPulser.hs:200-242).
    """
    from vibe.cardano.ledger.eras.conway.governance.enact import VotingStakePoolDistr

    drep_acc: dict[DRep, CompactCoin] = dict(drep_distr)
    pools: Mapping[KeyHash, CompactCoin] = vp_distr.vspd_individual_stake
    pools_copy: dict[KeyHash, CompactCoin] | None = None
    total = vp_distr.vspd_total_voting_stake.un_non_zero.un_coin
    registered: dict[Credential, bool] = {}
    zero = CompactCoin(0)
    for cred, account in accounts:
        m_stake = instant_stake.get(cred)
        m_deposit = proposal_deposits.get(cred)
        # fold (mInstantStake <> mProposalDeposit): Maybe's Semigroup, mempty if both absent
        if m_stake is None:
            stake_and_deposits = zero if m_deposit is None else m_deposit
        elif m_deposit is None:
            stake_and_deposits = m_stake
        else:
            stake_and_deposits = add_compact_coin(m_stake, m_deposit)
        # addToDRepDistr
        drep = account.drep_delegation
        if drep is not None:
            t = type(drep)
            if t is DRepAlwaysAbstain or t is DRepAlwaysNoConfidence:
                ok = True
            else:
                c = _drep_credential(drep)
                known = registered.get(c)
                if known is None:
                    known = registered[c] = c in reg_dreps
                ok = known
            if ok:
                new = add_compact_coin(stake_and_deposits, account.balance)
                old = drep_acc.get(drep)
                drep_acc[drep] = new if old is None else add_compact_coin(new, old)
        # addToPoolDistr
        pool = account.stake_pool_delegation
        if pool is not None and m_deposit is not None:
            src = pools if pools_copy is None else pools_copy
            ips = src.get(pool)
            if ips is not None:
                if pools_copy is None:
                    pools_copy = dict(pools)
                pools_copy[pool] = add_compact_coin(ips, m_deposit)
                total += m_deposit.un_compact_coin
    if pools_copy is None:
        return drep_acc, vp_distr
    return drep_acc, VotingStakePoolDistr(pools_copy, unsafe_non_zero(Coin(total)))


# ---------------------------------------------------------------------------
# Pulsable (DRepPulser.hs:292-316) and the high-level operations (:494-517)
# ---------------------------------------------------------------------------


def pulse(p: DRepPulser) -> DRepPulser:
    """``pulse`` (``runIdentity . pulseM``): fold the next ``dpPulseSize`` accounts.

    A finished pulser is returned with ``dpIndex = 0`` (as Haskell's ``pulseM`` does;
    ``pulseDRepPulsingState`` never pulses one).

    Haskell: ``Pulsable (DRepPulser era)`` ``pulseM`` (DRepPulser.hs:297-314),
    ``Data.Pulse.pulse`` (Pulse.hs:115-116).
    """
    if done(p):
        return dataclasses.replace(p, dp_index=0, dp_cursor=None)
    chunk, stake, cursor = _chunk(p, p.dp_pulse_size)
    drep_distr, pool_distr = compute_drep_distr(
        stake,
        p.dp_drep_state,
        p.dp_proposal_deposits,
        p.dp_voting_stake_pool_distr,
        p.dp_drep_distr,
        chunk,
    )
    return dataclasses.replace(
        p,
        dp_index=p.dp_index + p.dp_pulse_size,
        dp_cursor=cursor,
        dp_drep_distr=drep_distr,
        dp_voting_stake_pool_distr=pool_distr,
    )


def _final_distributions(
    p: DRepPulser,
) -> tuple[dict[DRep, CompactCoin], VotingStakePoolDistr]:
    """``computeDRepDistr`` over ``leftOver = Map.drop dpIndex accounts`` (DRepPulser.hs:402-410).

    Read in pages of ``_FINISH_PAGE`` accounts; one fold, as the pages are consecutive.
    """
    drep_distr: Mapping[DRep, CompactCoin] = p.dp_drep_distr
    pool_distr = p.dp_voting_stake_pool_distr
    q = p
    while not done(q):
        chunk, stake, cursor = _chunk(q, _FINISH_PAGE)
        if not chunk:
            break
        drep_distr, pool_distr = compute_drep_distr(
            stake, q.dp_drep_state, q.dp_proposal_deposits, pool_distr, drep_distr, chunk
        )
        q = dataclasses.replace(q, dp_index=q.dp_index + len(chunk), dp_cursor=cursor)
    return dict(drep_distr), pool_distr


def _snapshot_and_env(p: DRepPulser) -> tuple[PulsingSnapshot, RatifyEnv]:
    from vibe.cardano.ledger.eras.conway.governance.enact import RatifyEnv

    final_drep_distr, final_pool_distr = _final_distributions(p)
    snap = PulsingSnapshot(
        p.dp_proposals,
        final_drep_distr,
        p.dp_drep_state,
        final_pool_distr.vspd_individual_stake,
    )
    env = RatifyEnv(
        re_instant_stake=p.dp_instant_stake,
        re_voting_stake_pool_distr=final_pool_distr,
        re_drep_distr=final_drep_distr,
        re_drep_state=p.dp_drep_state,
        re_current_epoch=p.dp_current_epoch,
        re_committee_state=p.dp_committee_state,
        re_accounts=p.dp_accounts,
        re_stake_pools=p.dp_stake_pools,
    )
    return snap, env


def finish_pulsing_snapshot(state: DRepPulsingState) -> PulsingSnapshot:
    """``fst . finishDRepPulser``: the snapshot only; RATIFY is not run.

    Haskell's pair is lazy, so ``psDRepDistrG``, the DRep/SPO stake queries and
    ``conwayGovStateDRepDistrG`` never force the ratify state.
    """
    if isinstance(state, DRComplete):
        return state.snapshot
    return _snapshot_and_env(state.pulser)[0]


def finish_drep_pulser(state: DRepPulsingState) -> tuple[PulsingSnapshot, RatifyState]:
    """``finishDRepPulser``: fold the remaining accounts, then run RATIFY.

    RATIFY's environment is built from the final distributions; its state is the
    pulser's ``EnactState`` with nothing enacted, nothing expired and no delay; its
    signal is the snapshot's proposals.

    Haskell: ``finishDRepPulser`` (DRepPulser.hs:388-430).
    """
    if isinstance(state, DRComplete):
        return state.snapshot, state.ratify_state
    from vibe.cardano.ledger.eras.conway.governance.enact import RatifySignal, RatifyState

    p = state.pulser
    snap, env = _snapshot_and_env(p)
    ratify_state = RatifyState(
        rs_enact_state=p.dp_enact_state, rs_enacted=(), rs_expired=frozenset(), rs_delayed=False
    )
    return snap, run_conway_ratify(
        p.dp_ratify, p.dp_globals, env, ratify_state, RatifySignal(p.dp_proposals)
    )


def pulse_drep_pulsing_state(state: DRepPulsingState) -> DRepPulsingState:
    """One pulse; completes (runs RATIFY) when it consumes the last account.

    Haskell: ``pulseDRepPulsingState`` (DRepPulser.hs:494-503).
    """
    if isinstance(state, DRComplete):
        return state
    x2 = pulse(state.pulser)
    if done(x2):
        return DRComplete(*finish_drep_pulser(DRPulsing(x2)))
    return DRPulsing(x2)


def complete_drep_pulsing_state(state: DRepPulsingState) -> DRepPulsingState:
    """``completeDRepPulsingState`` (DRepPulser.hs:505-510), used by ``forceDRepPulsingState``."""
    if isinstance(state, DRPulsing):
        return DRComplete(*finish_drep_pulser(state))
    return state


def extract_drep_pulsing_state(state: DRepPulsingState) -> RatifyState:
    """``extractDRepPulsingState``: the ratify state (DRepPulser.hs:512-517)."""
    if isinstance(state, DRPulsing):
        return finish_drep_pulser(state)[1]
    return state.ratify_state


def ps_drep_distr_g(state: DRepPulsingState) -> Mapping[DRep, CompactCoin]:
    """``psDRepDistrG``: the DRep distribution, finishing the pulse if needed (no RATIFY).

    Haskell: DRepPulser.hs:451-459 ("potentially an expensive getter").
    """
    return finish_pulsing_snapshot(state).ps_drep_distr


# ---------------------------------------------------------------------------
# setFreshDRepPulsingState (Governance.hs:462-520)
# ---------------------------------------------------------------------------


def drep_pulse_size(num_accounts: int, security_parameter: int) -> int:
    """``floor (max 1 (fromIntegral numAccounts %. (4 * k)))`` (Governance.hs:495, 502).

    About ``4k`` blocks are made in the ``4k/f`` slots Haskell spreads the work over
    (Governance.hs:474-482); on mainnet (k = 2160) the accounts are covered in about
    ``8640`` pulses, one per block.
    """
    return floor(max(Fraction(1), Fraction(num_accounts, 4 * security_parameter)))


def _voting_stake_pool_distr(pd: PoolDistr) -> VotingStakePoolDistr:
    """``toVotingStakePoolDistr`` (Governance/Internal.hs:741-746)."""
    from vibe.cardano.ledger.eras.conway.governance.enact import VotingStakePoolDistr

    return VotingStakePoolDistr(
        {k: v.individual_total_pool_stake for k, v in pd.un_pool_distr.items()},
        pd.pd_total_active_stake,
    )


def fresh_drep_pulser(
    epoch_no: int,
    stake_pool_distr: PoolDistr,
    epoch_state: EpochState,
    globals_: Globals,
    ratify: RatifyRule = ratify_transition,
) -> DRepPulser:
    """The ``DRepPulser`` ``setFreshDRepPulsingState`` builds (Governance.hs:484-519).

    Snapshots of the epoch state after EPOCH's other steps: the accounts
    (``dpAccounts``), the instant stake, the registered DReps, the committee state, the
    enact state (``mkEnactState`` with the treasury), the proposals and their deposits per
    return credential, the pool parameters, and the pool distribution of the new mark
    snapshot as the voting distribution. Store-backed accounts are copied into a frozen
    ``drep_pulser`` group (``freeze_drep_pulser_inputs``) the pulser pages by key; in-memory
    ones into an ``OrderedAccounts``.
    """
    from vibe.cardano.ledger.eras.conway.governance.proposals import (
        proposals_actions,
        proposals_deposits,
    )
    from vibe.cardano.ledger.eras.conway.governance.state import mk_enact_state
    from vibe.cardano.ledger.eras.conway.state.stake import ConwayInstantStake
    from vibe.cardano.ledger.state_store.views import SqliteStateMap

    ledger_state = epoch_state.es_l_state
    instant_stake = ledger_state.ls_utxo_state.utxos_instant_stake
    cert_state = ledger_state.ls_cert_state
    accounts = cert_state.dstate.ds_accounts.accounts_map
    v_state = cert_state.vstate
    gov_state = ledger_state.ls_utxo_state.utxos_gov_state
    props = gov_state.cgs_proposals
    dp_accounts: Mapping[Credential, Any]
    dp_drep_state: Mapping[Credential, Any]
    if isinstance(accounts, SqliteStateMap):
        from vibe.cardano.ledger.state_store.snapshots import freeze_drep_pulser_inputs

        store = accounts.node.lineage.store
        frozen = freeze_drep_pulser_inputs(
            store, accounts, instant_stake.cis_credential_stake, v_state.vs_dreps
        )
        dp_accounts = frozen.dp_accounts
        dp_instant_stake = ConwayInstantStake(frozen.dp_instant_stake)
        dp_drep_state = frozen.dp_drep_state
    else:
        dp_accounts = OrderedAccounts(accounts)
        dp_instant_stake = ConwayInstantStake(dict(instant_stake.cis_credential_stake))
        dp_drep_state = dict(v_state.vs_dreps)
    return DRepPulser(
        dp_pulse_size=drep_pulse_size(len(accounts), globals_.security_parameter),
        dp_accounts=dp_accounts,
        dp_index=0,
        dp_instant_stake=dp_instant_stake,
        dp_voting_stake_pool_distr=_voting_stake_pool_distr(stake_pool_distr),
        dp_drep_distr={},
        dp_drep_state=dp_drep_state,
        dp_current_epoch=epoch_no,
        dp_committee_state=v_state.vs_committee_state,
        dp_enact_state=dataclasses.replace(
            mk_enact_state(gov_state),
            ens_treasury=epoch_state.es_chain_account_state.cas_treasury,
        ),
        dp_proposals=proposals_actions(props),
        dp_proposal_deposits=proposals_deposits(props),
        dp_globals=globals_,
        dp_stake_pools=cert_state.pstate.ps_stake_pools,
        dp_ratify=ratify,
    )


def set_fresh_drep_pulsing_state(
    epoch_no: int,
    stake_pool_distr: PoolDistr,
    epoch_state: EpochState,
    globals_: Globals,
    ratify: RatifyRule = ratify_transition,
) -> EpochState:
    """``setFreshDRepPulsingState``: the epoch state with a fresh pulser in its gov state.

    The new gov state is ``predictFuturePParams`` of the old one with the fresh pulser in
    place (Governance.hs:496-497): a ``PotentialPParamsUpdate`` becomes a thunk over the
    fresh pulser's ratify result (``eras.conway.governance.state.predict_future_pparams``),
    which nothing forces before ``solidifyFuturePParams`` or the encoder; a ``No`` or
    ``Definite`` update is kept.

    Haskell: Governance.hs:462-520; called last in EPOCH (Conway/Rules/Epoch.hs:376).
    """
    from vibe.cardano.ledger.eras.conway.governance.state import predict_future_pparams

    ls = epoch_state.es_l_state
    us = ls.ls_utxo_state
    gov = predict_future_pparams(
        dataclasses.replace(
            us.utxos_gov_state,
            cgs_drep_pulsing_state=DRPulsing(
                fresh_drep_pulser(epoch_no, stake_pool_distr, epoch_state, globals_, ratify)
            ),
        )
    )
    return dataclasses.replace(
        epoch_state,
        es_l_state=dataclasses.replace(
            ls, ls_utxo_state=dataclasses.replace(us, utxos_gov_state=gov)
        ),
    )


# ---------------------------------------------------------------------------
# CBOR
# ---------------------------------------------------------------------------


def encode_pulsing_snapshot(ps: PulsingSnapshot) -> bytes:
    """``EncCBOR (PulsingSnapshot era)``: ``Rec`` of the 4 fields (DRepPulser.hs:147-154)."""
    return (
        b"\x84"
        + w.enc_seq(ps.ps_proposals, encode_gov_action_state)
        + w.enc_map(ps.ps_drep_distr, w.enc_drep, w.enc_compact_coin, w.drep_key)
        + w.enc_map(ps.ps_drep_state, w.enc_credential, w.enc_drep_state, cred_ord)
        + w.enc_map(ps.ps_pool_distr, w.enc_hash, w.enc_compact_coin)
    )


def decode_pulsing_snapshot(d: Decoder) -> PulsingSnapshot:
    """``DecShareCBOR (PulsingSnapshot era)`` (``decCBOR = decNoShareCBOR``).

    ``RecD PulsingSnapshot`` (a 4-element record) of ``decodeStrictSeq`` and three
    ``decodeMap``s (DRepPulser.hs:156-172).
    """

    def body(d: Decoder) -> PulsingSnapshot:
        proposals = dec_ps_proposals(d)
        drep_distr = dec_ps_drep_distr(d)
        drep_state = bd.decode_map(d, decode_credential, w.dec_drep_state, cred_ord)
        pool_distr = dec_ps_pool_distr(d)
        return PulsingSnapshot(proposals, drep_distr, drep_state, pool_distr)

    return w.rec_d(d, 4, body)


def dec_ps_proposals(d: Decoder) -> tuple[GovActionState, ...]:
    """``psProposals``: ``decodeStrictSeq`` of ``GovActionState`` (DRepPulser.hs:167)."""
    return tuple(bd.decode_seq(d, decode_gov_action_state))


def dec_ps_drep_distr(d: Decoder) -> Mapping[DRep, CompactCoin]:
    """``psDRepDistr``: ``decodeMap`` of ``DRep`` to ``CompactCoin`` (DRepPulser.hs:168)."""
    return bd.decode_map(d, w.dec_drep, w.dec_compact_coin, w.drep_key)


def dec_ps_pool_distr(d: Decoder) -> Mapping[KeyHash, CompactCoin]:
    """``psPoolDistr``: ``decodeMap`` of pool ``KeyHash`` to ``CompactCoin`` (DRepPulser.hs:170)."""
    return bd.decode_map(d, w.dec_key_hash, w.dec_compact_coin)


def encode_drep_pulsing_state(state: DRepPulsingState) -> bytes:
    """``EncCBOR (DRepPulsingState era)``: ``Rec DRComplete !> To snap !> To ratifyState``;
    a running pulser is finished first and written as ``DRComplete``.

    Haskell: DRepPulser.hs:468-472.
    """
    from vibe.cardano.ledger.eras.conway.governance.enact import encode_ratify_state

    snap, ratify_state = finish_drep_pulser(state)
    return b"\x82" + encode_pulsing_snapshot(snap) + encode_ratify_state(ratify_state)


def decode_drep_pulsing_state(d: Decoder) -> DRepPulsingState:
    """``DecCBOR (DRepPulsingState era)``: ``RecD DRComplete <! From <! From``.

    Haskell: DRepPulser.hs:474-489 (the share and no-share decoders read the same
    bytes).
    """
    from vibe.cardano.ledger.eras.conway.governance.enact import decode_ratify_state

    def body(d: Decoder) -> DRComplete:
        snap = decode_pulsing_snapshot(d)
        return DRComplete(snap, decode_ratify_state(d))

    return w.rec_d(d, 2, body)
