"""``Cardano.Ledger.Shelley.RewardUpdate``: the reward update ``nesRu`` holds, and its CBOR (M7.4.15a).

``NewEpochState.nesRu`` is a ``StrictMaybe PulsingRewUpdate``. While the reward
calculation is spread over the epoch it is ``Pulsing`` (the epoch-state snapshot
the calculation reads and the pulser with the work still to do); once done it is
``Complete`` with the ``RewardUpdate`` the epoch boundary applies.

This module holds the data types and their ``EncCBOR``/``DecCBOR`` only. The
pulsing itself (``startStep``, ``pulseStep``, ``completeStep``, ``RewardPulser``'s
``Pulsable`` instance) is M7.4.15b.

**Versions.** Every codec runs at the version of the ``Enc``/decoder it is given,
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

from collections.abc import Mapping
from dataclasses import dataclass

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
from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.base_types import ProtVer
from vibe.cardano.ledger.core.coin import Coin, DeltaCoin
from vibe.cardano.ledger.core.credential import Credential
from vibe.cardano.ledger.core.keys import KeyHash
from vibe.cardano.ledger.core.rewards import (
    Reward,
    RewardSet,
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
)

__all__ = [
    "Complete",
    "FreeVars",
    "Pulser",
    "Pulsing",
    "PulsingRewUpdate",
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
]

D = VersionedDecoder


# ---------------------------------------------------------------------------
# Shared field codecs
# ---------------------------------------------------------------------------


def _ix(ix: Interns | None) -> Interns:
    # A fresh table is ``decNoShareCBOR``'s; sharing one (the NewEpochState's) only
    # shares equal credential and hash objects, which no byte depends on.
    return ix if ix is not None else Interns()


def _enc_reward_event(e: Enc, m: Mapping[Credential, RewardSet]) -> None:
    """``EncCBOR (Map (Credential Staking) (Set Reward))``: ``encodeMap``, ascending ``Ord``."""
    e.map_(m, enc_credential, enc_reward_set, key=cred_ord)


def _dec_reward_event(d: D, ix: Interns) -> dict[Credential, RewardSet]:
    return decode_map(d, lambda d: dec_credential(d, ix), dec_reward_set, key=cred_ord)


def _enc_prot_ver(e: Enc, pv: ProtVer) -> None:
    """``EncCBOR ProtVer`` (``CBORGroup``: ``[major, minor]``, BaseTypes.hs:214-245)."""
    e.list_len(2)
    e.word(pv.major)
    e.word(pv.minor)


def _enc_likelihood(e: Enc, lk: Likelihood) -> None:
    """``EncCBOR Likelihood``: its ``StrictSeq LogWeight``, each an ``encodeFloat``."""
    e.seq(lk, lambda e, x: e.float32(x))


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


def enc_reward_ans(e: Enc, a: RewardAns) -> None:
    """``encodeListLen 2 <> encCBOR accum <> encCBOR recent`` (:96-97)."""
    e.list_len(2)
    e.map_(a.accum_reward_ans, enc_credential, enc_reward, key=cred_ord)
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


def enc_reward_update(e: Enc, u: RewardUpdate) -> None:
    """``encodeListLen 5``, then ``dt``, ``invert dr``, ``rs``, ``invert df``, ``nm`` (:126-133)."""
    e.list_len(5)
    e.integer(u.delta_t.delta)
    e.integer(-u.delta_r.delta)
    _enc_reward_event(e, u.rs)
    e.integer(-u.delta_f.delta)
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


def enc_reward_snap_shot(e: Enc, s: RewardSnapShot) -> None:
    """``Rec RewardSnapShot`` of 8 fields (:174-187)."""
    e.list_len(8)
    enc_coin(e, s.rew_fees)
    _enc_prot_ver(e, s.rew_protocol_version)
    enc_non_myopic(e, s.rew_non_myopic)
    enc_coin(e, s.rew_delta_r1)
    enc_coin(e, s.rew_r)
    enc_coin(e, s.rew_delta_t1)
    e.map_(s.rew_likelihoods, enc_bytes, _enc_likelihood)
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


def enc_free_vars(e: Enc, f: FreeVars) -> None:
    """``Rec FreeVars`` of 4 fields (:224-236); ``fvAddrsRew`` is an ``encodeSet``."""
    e.list_len(4)
    e.set_(f.fv_addrs_rew, enc_credential, key=cred_ord)
    enc_coin(e, f.fv_total_stake)
    _enc_prot_ver(e, f.fv_prot_ver)
    e.map_(f.fv_pool_reward_info, enc_bytes, enc_pool_reward_info)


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


def enc_pulser(e: Enc, p: RewardPulser) -> None:
    """``Rec RSLP !> To n !> To free !> To balance !> To ans`` (:332-334)."""
    e.list_len(4)
    e.integer(p.pulse_size)
    enc_free_vars(e, p.free_vars)
    e.map_(p.balance, enc_credential, enc_stake_with_delegation, key=cred_ord)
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


def enc_pulsing_rew_update(e: Enc, u: PulsingRewUpdate) -> None:
    """``Sum Pulsing 0 !> To s !> To p`` / ``Sum Complete 1 !> To r`` (:347-349)."""
    if isinstance(u, Pulsing):
        e.list_len(3)
        e.word(0)
        enc_reward_snap_shot(e, u.snapshot)
        enc_pulser(e, u.pulser)
    else:
        e.list_len(2)
        e.word(1)
        enc_reward_update(e, u.reward_update)


def dec_pulsing_rew_update(d: D, ix: Interns | None = None) -> PulsingRewUpdate:
    """``Summands "PulsingRewUpdate"``: tag 0 is ``Pulsing`` (3 terms), 1 ``Complete`` (2) (:351-355).

    Any other tag is ``Invalid n``, ``invalidKey`` at the type ``(Int, PulsingRewUpdate)``.
    """
    interns = _ix(ix)

    def body(d: D, tag: int) -> tuple[int, PulsingRewUpdate]:
        if tag == 0:
            snap = dec_reward_snap_shot(d, interns)
            return 3, Pulsing(snap, dec_pulser(d, interns))
        if tag == 1:
            return 2, Complete(dec_reward_update(d, interns))
        invalid_key(tag, "(Int,PulsingRewUpdate)")

    return decode_record_sum(d, "PulsingRewUpdate", body)
