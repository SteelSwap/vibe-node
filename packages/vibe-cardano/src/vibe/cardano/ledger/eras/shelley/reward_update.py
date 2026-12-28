"""``Cardano.Ledger.Shelley.RewardUpdate``: the reward update ``nesRu`` holds, and its CBOR (M7.4.15a).

``NewEpochState.nesRu`` is a ``StrictMaybe PulsingRewUpdate``. While the reward
calculation is spread over the epoch it is ``Pulsing`` (the epoch-state snapshot
the calculation reads and the pulser with the work still to do); once done it is
``Complete`` with the ``RewardUpdate`` the epoch boundary applies.

This module holds the data types and their ``EncCBOR``/``DecCBOR`` (M7.4.15a), and the
pulser's own step (M7.4.15b): ``rewardStakePoolMember`` and ``RewardPulser``'s
``Pulsable`` instance (``done``, ``current``, ``pulseM``, ``completeM``). The phases that
drive it (``startStep``, ``pulseStep``, ``completeStep``, ``completeRupd``) are
``ledger.eras.shelley.pulsing_reward``.

**The pulser's balance streams.** ``startStep`` hands the pulser the go snapshot's
``ActiveStake`` map itself (``unActiveStake activeStake``, no copy), and ``pulseM``
takes ``VMap.splitAt n`` of it. A snapshot in the state store is a ``FrozenMap``
(``state_store.snapshots``): its ``split_at`` reads the first ``n`` rows from SQLite and
leaves a view of the same group after the last key taken, so the delegators are never
all in memory. An in-memory map (tests, a decode without a store) is split in ``Ord``.

**``accumRewardAns`` is persistent.** Haskell's ``Map.insert`` shares the old map; a
LedgerDB version from before a pulse keeps its own answer. :class:`RewardAccum` is that
map as a tuple of chunks, one per pulse: a pulse appends one chunk (the credentials of
one ``splitAt``, all above the previous chunk's in ``Ord``), never copies the earlier
ones, and iterates in ascending ``Ord``.

**Versions.** Every codec runs at the version of the ``Encoder``/decoder it is given,
which for ``nesRu`` is the era's ``eraProtVerLow`` (``toEraCBOR``). The encodings
that change with the version are the generic ones: a ``Set`` gets tag 258 from
version 9 (``encodeSet``), a decoded ``Set``/``Map`` rejects duplicates from
version 9 and keeps the last one below. So a Babbage state's empty
``fvAddrsRew`` is ``80`` and the same value in a Conway state is ``d9 0102 80``.

**Haskell types to Python.** ``Map``/``VMap`` are ``Mapping`` (iterated and
encoded in ascending Haskell ``Ord``: ``cred_ord`` for credentials, bytes for key
hashes), ``Set (Credential Staking)`` a ``frozenset``, ``Set Reward`` a
``RewardSet`` (``ledger.core.rewards``: ``Ord Reward`` ignores the amount),
``Likelihood`` a tuple of single-precision floats (``ledger.eras.shelley.pool_rank``).
``Coin`` is written with ``encodeInteger`` and read with ``decodeWord64``,
``DeltaCoin`` both ways as an ``Integer``, ``Int`` with ``encodeInt``/``decodeInt``.

Haskell: vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/RewardUpdate.hs
at cardano-ledger 8af7a3a9: ``RewardAns`` :89-102, ``RewardUpdate`` :111-142,
``RewardSnapShot`` :161-203, ``FreeVars`` :210-245, ``RewardPulser``/``Pulser``
:284-338, ``PulsingRewUpdate`` :341-355 (``Pulsing`` tag 0, ``Complete`` tag 1).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from vibe.cardano.binary.coders import invalid_key
from vibe.cardano.binary.decoder import (
    VersionedDecoder,
    decode_map,
    decode_rec_d,
    decode_record_named,
    decode_record_sum,
    decode_seq,
    decode_set,
    decode_vmap,
)
from vibe.cardano.binary.encoder import Encoder, encode_map, encode_seq, encode_set
from vibe.cardano.core_types import Credential, KeyHash
from vibe.cardano.ledger.core.base_types import ProtVer
from vibe.cardano.ledger.core.coin import Coin, DeltaCoin
from vibe.cardano.ledger.core.rewards import (
    Reward,
    RewardSet,
    RewardType,
    dec_reward,
    dec_reward_set,
    enc_reward,
    enc_reward_set,
)
from vibe.cardano.ledger.core.state.stake import StakeWithDelegation
from vibe.cardano.ledger.core.state_codec import (
    Interns,
    cred_ord,
    dec_coin,
    dec_credential,
    dec_delta_coin,
    dec_key_hash,
    dec_stake_with_delegation,
    enc_bytes,
    enc_coin,
    enc_credential,
    enc_stake_with_delegation,
)
from vibe.cardano.ledger.eras.shelley.pool_rank import (
    Likelihood,
    NonMyopic,
    dec_non_myopic,
    enc_non_myopic,
)
from vibe.cardano.ledger.eras.shelley.rewards import (
    PoolRewardInfo,
    dec_pool_reward_info,
    enc_pool_reward_info,
    reward_one_pool_member,
)

__all__ = [
    "Complete",
    "FreeVars",
    "Pulser",
    "Pulsing",
    "PulsingRewUpdate",
    "AscendingBalance",
    "RewardAccum",
    "RewardAns",
    "RewardPulser",
    "RewardSnapShot",
    "RewardUpdate",
    "dec_free_vars",
    "dec_pulser",
    "dec_pulsing_rew_update",
    "dec_reward_ans",
    "dec_reward_snap_shot",
    "dec_reward_update",
    "enc_free_vars",
    "enc_pulser",
    "enc_pulsing_rew_update",
    "enc_reward_ans",
    "enc_reward_snap_shot",
    "enc_reward_update",
    "pulser_complete_m",
    "pulser_current",
    "pulser_done",
    "pulser_pulse_m",
    "reward_stake_pool_member",
]

D = VersionedDecoder


# ---------------------------------------------------------------------------
# Shared field codecs
# ---------------------------------------------------------------------------


def _ix(ix: Interns | None) -> Interns:
    # A fresh table is ``decNoShareCBOR``'s; sharing one (the NewEpochState's) only
    # shares equal credential and hash objects, which no byte depends on.
    return ix if ix is not None else Interns()


def _enc_reward_event(e: Encoder, m: Mapping[Credential, RewardSet]) -> None:
    """``EncCBOR (Map (Credential Staking) (Set Reward))``: ``encodeMap``, ascending ``Ord``."""
    encode_map(e, enc_credential, enc_reward_set, m, key=cred_ord)


def _dec_reward_event(d: D, ix: Interns) -> dict[Credential, RewardSet]:
    return decode_map(d, lambda d: dec_credential(d, ix), dec_reward_set, key=cred_ord)


def _enc_prot_ver(e: Encoder, pv: ProtVer) -> None:
    """``EncCBOR ProtVer`` (``CBORGroup``: ``[major, minor]``, BaseTypes.hs:214-245)."""
    e.encode_list_len(2)
    e.encode_word(pv.major)
    e.encode_word(pv.minor)


def _enc_likelihood(e: Encoder, lk: Likelihood) -> None:
    """``EncCBOR Likelihood``: its ``StrictSeq LogWeight``, each an ``encodeFloat``."""
    encode_seq(e, lambda e, x: e.encode_float(x), lk)


def _dec_likelihood(d: D) -> Likelihood:
    return tuple(decode_seq(d, lambda d: d.decode_float()))


# ---------------------------------------------------------------------------
# RewardAns (RewardUpdate.hs:89-102)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RewardAns:
    """``RewardAns {accumRewardAns, recentRewardAns}``: the member rewards found so far.

    ``accum_reward_ans`` is every credential's member reward up to now;
    ``recent_reward_ans`` the ones of the last pulse (a ``RewardEvent``).
    """

    accum_reward_ans: Mapping[Credential, Reward]
    recent_reward_ans: Mapping[Credential, RewardSet]


def enc_reward_ans(e: Encoder, a: RewardAns) -> None:
    """``encodeListLen 2 <> encCBOR accum <> encCBOR recent`` (:96-97)."""
    e.encode_list_len(2)
    encode_map(e, enc_credential, enc_reward, a.accum_reward_ans, key=cred_ord)
    _enc_reward_event(e, a.recent_reward_ans)


def dec_reward_ans(d: D, ix: Interns | None = None) -> RewardAns:
    """``decodeRecordNamed "RewardAns" (const 2)`` (:99-100)."""
    interns = _ix(ix)

    def body(d: D) -> RewardAns:
        accum = decode_map(d, lambda d: dec_credential(d, interns), dec_reward, key=cred_ord)
        return RewardAns(accum, _dec_reward_event(d, interns))

    return decode_record_named(d, "RewardAns", lambda _a: 2, body)


# ---------------------------------------------------------------------------
# RewardUpdate (RewardUpdate.hs:111-142)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RewardUpdate:
    """``RewardUpdate {deltaT, deltaR, rs, deltaF, nonMyopic}``: what the boundary applies.

    The values are the in-memory ones; ``deltaR`` and ``deltaF`` are written negated
    (``encCBOR (invert dr)``) and negated back on decoding (:126-142).
    """

    delta_t: DeltaCoin
    delta_r: DeltaCoin
    rs: Mapping[Credential, RewardSet]
    delta_f: DeltaCoin
    non_myopic: NonMyopic


def enc_reward_update(e: Encoder, u: RewardUpdate) -> None:
    """``encodeListLen 5``, then ``dt``, ``invert dr``, ``rs``, ``invert df``, ``nm`` (:126-133)."""
    e.encode_list_len(5)
    e.encode_integer(u.delta_t.delta)
    e.encode_integer(-u.delta_r.delta)
    _enc_reward_event(e, u.rs)
    e.encode_integer(-u.delta_f.delta)
    enc_non_myopic(e, u.non_myopic)


def dec_reward_update(d: D, ix: Interns | None = None) -> RewardUpdate:
    """``decodeRecordNamed "RewardUpdate" (const 5)``, ``nonMyopic`` by ``decNoShareCBOR`` (:135-142)."""
    interns = _ix(ix)

    def body(d: D) -> RewardUpdate:
        dt = dec_delta_coin(d)
        dr = dec_delta_coin(d)
        rw = _dec_reward_event(d, interns)
        df = dec_delta_coin(d)
        nm = dec_non_myopic(d, Interns())
        return RewardUpdate(dt, -dr, rw, -df, nm)

    return decode_record_named(d, "RewardUpdate", lambda _u: 5, body)


# ---------------------------------------------------------------------------
# RewardSnapShot (RewardUpdate.hs:161-203)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RewardSnapShot:
    """The epoch-state values the reward calculation reads (``startStep`` takes them).

    ``rew_delta_r1``, ``rew_r`` and ``rew_delta_t1`` are ``deltaR1``, ``r`` and
    ``deltaT1`` of the reward calculation; ``rew_likelihoods`` every pool's
    likelihood of the epoch, ``rew_leaders`` the leader rewards.
    """

    rew_fees: Coin
    rew_protocol_version: ProtVer
    rew_non_myopic: NonMyopic
    rew_delta_r1: Coin
    rew_r: Coin
    rew_delta_t1: Coin
    rew_likelihoods: Mapping[KeyHash, Likelihood]
    rew_leaders: Mapping[Credential, RewardSet]


def enc_reward_snap_shot(e: Encoder, s: RewardSnapShot) -> None:
    """``Rec RewardSnapShot`` of 8 fields (:174-187)."""
    e.encode_list_len(8)
    enc_coin(e, s.rew_fees)
    _enc_prot_ver(e, s.rew_protocol_version)
    enc_non_myopic(e, s.rew_non_myopic)
    enc_coin(e, s.rew_delta_r1)
    enc_coin(e, s.rew_r)
    enc_coin(e, s.rew_delta_t1)
    encode_map(e, enc_bytes, _enc_likelihood, s.rew_likelihoods)
    _enc_reward_event(e, s.rew_leaders)


def dec_reward_snap_shot(d: D, ix: Interns | None = None) -> RewardSnapShot:
    """``RecD RewardSnapShot``, ``rewNonMyopic`` by ``decNoShareCBOR`` (:189-203)."""
    interns = _ix(ix)

    def body(d: D) -> RewardSnapShot:
        return RewardSnapShot(
            rew_fees=dec_coin(d),
            rew_protocol_version=ProtVer.decode(d),
            rew_non_myopic=dec_non_myopic(d, Interns()),
            rew_delta_r1=dec_coin(d),
            rew_r=dec_coin(d),
            rew_delta_t1=dec_coin(d),
            rew_likelihoods=decode_vmap(d, lambda d: dec_key_hash(d, interns), _dec_likelihood),
            rew_leaders=_dec_reward_event(d, interns),
        )

    return decode_rec_d(d, 8, body)


# ---------------------------------------------------------------------------
# FreeVars (RewardUpdate.hs:210-245)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FreeVars:
    """What ``rewardStakePoolMember`` reads besides the delegator: ``FreeVars``.

    ``fv_addrs_rew`` the registered reward accounts (empty from Babbage, where the
    prefilter is gone), ``fv_total_stake`` the circulation, ``fv_pool_reward_info``
    the block-producing pools' ``PoolRewardInfo``.
    """

    fv_addrs_rew: frozenset[Credential]
    fv_total_stake: Coin
    fv_prot_ver: ProtVer
    fv_pool_reward_info: Mapping[KeyHash, PoolRewardInfo]


def enc_free_vars(e: Encoder, f: FreeVars) -> None:
    """``Rec FreeVars`` of 4 fields (:224-236); ``fvAddrsRew`` is an ``encodeSet``."""
    e.encode_list_len(4)
    encode_set(e, enc_credential, f.fv_addrs_rew, key=cred_ord)
    enc_coin(e, f.fv_total_stake)
    _enc_prot_ver(e, f.fv_prot_ver)
    encode_map(e, enc_bytes, enc_pool_reward_info, f.fv_pool_reward_info)


def dec_free_vars(d: D, ix: Interns | None = None) -> FreeVars:
    """``RecD FreeVars`` of 4 ``From`` fields (:238-245)."""
    interns = _ix(ix)

    def body(d: D) -> FreeVars:
        return FreeVars(
            fv_addrs_rew=decode_set(d, lambda d: dec_credential(d, interns), key=cred_ord),
            fv_total_stake=dec_coin(d),
            fv_prot_ver=ProtVer.decode(d),
            fv_pool_reward_info=decode_vmap(
                d, lambda d: dec_key_hash(d, interns), dec_pool_reward_info
            ),
        )

    return decode_rec_d(d, 4, body)


# ---------------------------------------------------------------------------
# RewardPulser / Pulser (RewardUpdate.hs:284-338)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RewardPulser:
    """``RSLP n free balance ans``, the one inhabited ``RewardPulser`` (``Pulser``).

    ``pulse_size`` is how many delegators one pulse rewards, ``balance`` the
    delegators not yet rewarded (a ``VMap VB VS``, ascending ``Ord``), ``ans`` the
    answer so far.
    """

    pulse_size: int
    free_vars: FreeVars
    balance: Mapping[Credential, StakeWithDelegation]
    ans: RewardAns


#: ``type Pulser = RewardPulser ShelleyBase RewardAns`` (:104-105).
Pulser = RewardPulser


def enc_pulser(e: Encoder, p: RewardPulser) -> None:
    """``Rec RSLP !> To n !> To free !> To balance !> To ans`` (:332-334)."""
    e.encode_list_len(4)
    e.encode_integer(p.pulse_size)
    enc_free_vars(e, p.free_vars)
    encode_map(e, enc_credential, enc_stake_with_delegation, p.balance, key=cred_ord)
    enc_reward_ans(e, p.ans)


def dec_pulser(d: D, ix: Interns | None = None) -> RewardPulser:
    """``RecD RSLP <! From <! From <! From <! From`` (:336-338); ``n`` is ``decodeInt``."""
    interns = _ix(ix)

    def body(d: D) -> RewardPulser:
        n = d.decode_int()
        free = dec_free_vars(d, interns)
        balance = decode_vmap(
            d,
            lambda d: dec_credential(d, interns),
            lambda d: dec_stake_with_delegation(d, interns),
            key=cred_ord,
        )
        return RewardPulser(n, free, balance, dec_reward_ans(d, interns))

    return decode_rec_d(d, 4, body)


# ---------------------------------------------------------------------------
# PulsingRewUpdate (RewardUpdate.hs:341-355)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Pulsing:
    """``Pulsing !RewardSnapShot !Pulser``: pulsing work still to do."""

    snapshot: RewardSnapShot
    pulser: RewardPulser


@dataclass(frozen=True, slots=True)
class Complete:
    """``Complete !RewardUpdate``: pulsing done, the reward update is known."""

    reward_update: RewardUpdate


#: ``data PulsingRewUpdate = Pulsing .. | Complete ..`` (:341-345).
PulsingRewUpdate = Pulsing | Complete


def enc_pulsing_rew_update(e: Encoder, u: PulsingRewUpdate) -> None:
    """``Sum Pulsing 0 !> To s !> To p`` / ``Sum Complete 1 !> To r`` (:347-349)."""
    if isinstance(u, Pulsing):
        e.encode_list_len(3)
        e.encode_word(0)
        enc_reward_snap_shot(e, u.snapshot)
        enc_pulser(e, u.pulser)
    else:
        e.encode_list_len(2)
        e.encode_word(1)
        enc_reward_update(e, u.reward_update)


def dec_pulsing_rew_update(d: D, ix: Interns | None = None) -> PulsingRewUpdate:
    """``Summands "PulsingRewUpdate"``: tag 0 is ``Pulsing`` (3 terms), 1 ``Complete`` (2) (:351-355).

    Any other tag is ``Invalid n``, ``invalidKey`` at the type ``(Int, PulsingRewUpdate)``.
    """
    interns = _ix(ix)

    def body(d: D, tag: int) -> tuple[int, PulsingRewUpdate]:
        if tag == 0:
            snap = dec_reward_snap_shot(d, interns)
            if interns.store is not None:
                # a load into the state store: the pulser's balance and fvAddrsRew go to
                # a ``rupd`` group (M7.4.15b), the bytes accepted are the same
                from vibe.cardano.ledger.state_store.snapshots import dec_pulser_into_store

                return 3, Pulsing(snap, dec_pulser_into_store(d, interns))
            return 3, Pulsing(snap, dec_pulser(d, interns))
        if tag == 1:
            return 2, Complete(dec_reward_update(d, interns))
        invalid_key(tag, "(Int,PulsingRewUpdate)")

    return decode_record_sum(d, "PulsingRewUpdate", body)


# ---------------------------------------------------------------------------
# The pulser's step (M7.4.15b): rewardStakePoolMember and the Pulsable instance
# (RewardUpdate.hs:250-311)
# ---------------------------------------------------------------------------


class RewardAccum(Mapping[Credential, Reward]):
    """``accumRewardAns :: Map (Credential Staking) Reward`` as a persistent map.

    A tuple of chunks, each a ``dict`` in ascending ``Ord``, every key of a chunk above
    every key of the chunks before it, so iteration is ascending and a lookup is the
    one chunk holding the key. :meth:`inserted` is ``Map.insert`` of each entry of a
    pulse: it appends one chunk and leaves this map (an older LedgerDB version's) as it
    was. Keys that would break the order (only a hand-made answer has them) are merged
    into one new chunk with ``Map.insert``'s replacement, the slow but exact path.

    Held in RAM, as Haskell's ``Map`` is: by the end of the epoch it holds every
    rewarded delegator (and a ``Complete`` update's ``rs`` the same again). Keeping it
    in the store is a memory item, not a verdict: owner VNODE-699 (M7.4.23, S4b store
    card), with the reward-balance apply that reads it.
    """

    __slots__ = ("_chunks", "_last", "_n")

    def __init__(self, chunks: tuple[Mapping[Credential, Reward], ...] = ()) -> None:
        self._chunks = tuple(c for c in chunks if c)
        self._n = sum(len(c) for c in self._chunks)
        self._last: Credential | None = (
            max(self._chunks[-1], key=cred_ord) if self._chunks else None
        )

    @classmethod
    def of(cls, m: Mapping[Credential, Reward]) -> RewardAccum:
        """The answer ``m`` (a decoded ``Map``) as one chunk, in ascending ``Ord``."""
        if isinstance(m, RewardAccum):
            return m
        return cls((dict(sorted(m.items(), key=lambda kv: cred_ord(kv[0]))),))

    def inserted(self, new: Mapping[Credential, Reward]) -> RewardAccum:
        """``foldl (\\m (k, v) -> Map.insert k v m) self new`` without touching ``self``."""
        if not new:
            return self
        first = min(new, key=cred_ord)
        if self._last is None or cred_ord(first) > cred_ord(self._last):
            chunk = dict(sorted(new.items(), key=lambda kv: cred_ord(kv[0])))
            out = RewardAccum.__new__(RewardAccum)
            out._chunks = (*self._chunks, chunk)
            out._n = self._n + len(chunk)
            out._last = max(chunk, key=cred_ord)
            return out
        merged = dict(self.items())
        merged.update(new)  # Map.insert replaces an existing key's value
        return RewardAccum.of(merged)

    def __getitem__(self, k: Credential) -> Reward:
        for c in reversed(self._chunks):
            if k in c:
                return c[k]
        raise KeyError(k)

    def __contains__(self, k: object) -> bool:
        return any(k in c for c in self._chunks)

    def __iter__(self) -> Iterator[Credential]:
        for c in self._chunks:
            yield from c

    def __len__(self) -> int:
        return self._n

    def __repr__(self) -> str:
        return f"RewardAccum({len(self._chunks)} chunks, {self._n} rewards)"


def reward_stake_pool_member(
    free: FreeVars,
    accum: dict[Credential, Reward],
    recent: dict[Credential, RewardSet],
    cred: Credential,
    swd: StakeWithDelegation,
) -> None:
    """``rewardStakePoolMember`` (RewardUpdate.hs:250-275), into this pulse's new entries.

    ``poolId = swdDelegation swd``; ``Nothing`` (no change) when the pool made no
    blocks (not in ``fvPoolRewardInfo``) or ``rewardOnePoolMember`` gives ``Nothing``;
    otherwise ``Map.insert cred (Reward MemberReward poolId r)`` into ``accum`` and the
    singleton set into ``recent``. ``accum``/``recent`` are the pulse's own dicts (its
    new chunk and its ``RewardEvent``); the caller adds the chunk to the answer.
    """
    pool_id = swd.swd_delegation
    pool_ri = free.fv_pool_reward_info.get(pool_id)
    if pool_ri is None:
        return
    r = reward_one_pool_member(
        free.fv_prot_ver,
        free.fv_total_stake,
        free.fv_addrs_rew,
        pool_ri,
        cred,
        Coin(swd.swd_stake.un_non_zero.un_compact_coin),
    )
    if r is None:
        return
    ans = Reward(RewardType.MEMBER_REWARD, pool_id, r)
    accum[cred] = ans
    recent[cred] = (ans,)  # Set.singleton: there is only ever one member reward


def _is_empty(m: Mapping[Any, Any]) -> bool:
    return len(m) == 0


class AscendingBalance(Mapping[Credential, StakeWithDelegation]):
    """An in-memory balance in ascending ``Ord``: a shared tuple of entries and a start.

    ``VMap.splitAt`` on a ``VMap`` (a sorted array) shares the array; so does
    :meth:`split_at` here (a new start index), so the pulses of an in-memory balance
    cost what they read. A store-backed snapshot is a ``FrozenMap`` instead.
    """

    __slots__ = ("_index", "_items", "_start")

    def __init__(
        self, items: tuple[tuple[Credential, StakeWithDelegation], ...], start: int = 0
    ) -> None:
        self._items = items
        self._start = start
        self._index: dict[Credential, StakeWithDelegation] | None = None

    @classmethod
    def of(cls, m: Mapping[Credential, StakeWithDelegation]) -> AscendingBalance:
        if isinstance(m, AscendingBalance):
            return m
        return cls(tuple(sorted(m.items(), key=lambda kv: cred_ord(kv[0]))))

    @property
    def key_order(self) -> Any:
        return cred_ord

    def ordered_items(self) -> Iterator[tuple[Credential, StakeWithDelegation]]:
        return iter(self._items[self._start :])

    def split_at(
        self, n: int
    ) -> tuple[list[tuple[Credential, StakeWithDelegation]], AscendingBalance]:
        cut = min(self._start + max(n, 0), len(self._items))
        return list(self._items[self._start : cut]), AscendingBalance(self._items, cut)

    def __getitem__(self, k: Credential) -> StakeWithDelegation:
        if self._index is None:
            self._index = dict(self._items[self._start :])
        return self._index[k]

    def __iter__(self) -> Iterator[Credential]:
        return (k for k, _v in self._items[self._start :])

    def __len__(self) -> int:
        return len(self._items) - self._start

    def __repr__(self) -> str:
        return f"AscendingBalance({len(self)} delegators)"


def _split_at(
    m: Mapping[Credential, StakeWithDelegation], n: int
) -> tuple[list[tuple[Credential, StakeWithDelegation]], Mapping[Credential, StakeWithDelegation]]:
    """``VMap.splitAt n``: the first ``n`` entries in ``Ord``, and the map of the rest.

    A store-backed snapshot (``state_store.snapshots.FrozenMap``) reads the ``n`` rows
    and returns a view after the last key; an in-memory map becomes an
    :class:`AscendingBalance`, whose splits share its entries. ``n <= 0`` takes nothing
    (``VMap.splitAt`` is ``Data.Vector``'s ``splitAt``, which clamps).
    """
    split_at = getattr(m, "split_at", None)
    if split_at is None:
        m = AscendingBalance.of(m)
        split_at = m.split_at
    head, rest = split_at(max(n, 0))
    return head, rest


def _ordered(
    m: Mapping[Credential, StakeWithDelegation],
) -> Iterator[tuple[Credential, StakeWithDelegation]]:
    """``VMap.foldlWithKey``'s order: ascending ``Ord``, streamed for a stored map."""
    ordered_items = getattr(m, "ordered_items", None)
    if ordered_items is not None and getattr(m, "key_order", None) is cred_ord:
        return iter(ordered_items())
    return iter(sorted(m.items(), key=lambda kv: cred_ord(kv[0])))


def pulser_done(p: RewardPulser) -> bool:
    """``done (RSLP _n _free zs _ans) = VMap.null zs`` (RewardUpdate.hs:301)."""
    return _is_empty(p.balance)


def pulser_current(p: RewardPulser) -> RewardAns:
    """``current (RSLP _ _ _ ans) = ans`` (RewardUpdate.hs:302)."""
    return p.ans


def pulser_pulse_m(p: RewardPulser) -> RewardPulser:
    """``pulseM`` (RewardUpdate.hs:303-309): reward the next ``n`` delegators.

    ``pulseM p@(RSLP n free balance (clearRecent -> ans))``: an empty balance returns
    ``p`` itself (its ``recentRewardAns`` *not* cleared); otherwise ``(steps, balance')
    = VMap.splitAt n balance`` and ``ans' = VMap.foldlWithKey (rewardStakePoolMember
    free) ans steps`` with ``ans``'s recent rewards cleared first (``clearRecent``,
    :297-298), so the new ``recentRewardAns`` holds exactly this pulse's rewards.
    """
    if _is_empty(p.balance):
        return p
    steps, balance2 = _split_at(p.balance, p.pulse_size)
    accum: dict[Credential, Reward] = {}
    recent: dict[Credential, RewardSet] = {}
    for cred, swd in steps:
        reward_stake_pool_member(p.free_vars, accum, recent, cred, swd)
    ans2 = RewardAns(RewardAccum.of(p.ans.accum_reward_ans).inserted(accum), recent)
    return RewardPulser(p.pulse_size, p.free_vars, balance2, ans2)


def pulser_complete_m(p: RewardPulser) -> RewardAns:
    """``completeM`` (RewardUpdate.hs:310-311): reward every delegator left.

    ``completeM (RSLP _ free balance (clearRecent -> ans)) = pure $ VMap.foldlWithKey
    (rewardStakePoolMember free) ans balance``: the recent rewards are cleared, then
    the whole remaining balance is folded in ``Ord`` (streamed for a stored snapshot).
    """
    accum: dict[Credential, Reward] = {}
    recent: dict[Credential, RewardSet] = {}
    for cred, swd in _ordered(p.balance):
        reward_stake_pool_member(p.free_vars, accum, recent, cred, swd)
    return RewardAns(RewardAccum.of(p.ans.accum_reward_ans).inserted(accum), recent)
