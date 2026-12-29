"""The POOL rule: stake pool registration, re-registration and retirement certificates.

Conway uses Shelley's POOL unchanged (``type instance EraRule "POOL" ConwayEra =
Shelley.POOL ConwayEra``, eras/conway/impl/src/Cardano/Ledger/Conway/Era.hs). A new
pool is registered at once with the current pool deposit and no delegators; a
re-registration is staged in ``psFutureStakePoolParams`` (SNAP adopts it at the next
boundary) and cancels a scheduled retirement; a retirement is scheduled in
``psRetiring`` for POOLREAP. From PV 11 (``hardforkConwayDisallowDuplicatedVRFKeys``) a
VRF key hash may belong to one pool only, kept as the reference counts of
``psVRFKeyHashes``.

Haskell (cardano-ledger 8af7a3a9): ``Cardano.Ledger.Shelley.Rules.Pool``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Pool.hs):
``PoolEnv`` :74-76, ``ShelleyPoolPredFailure`` :91-114, the ``STS`` instance :125-144,
``PoolEvent`` :146-149, its ``EncCBOR`` :153-170 (tag 2, ``WrongCertificateTypePOOL``,
was removed), ``poolTransition`` :208-324. ``restrictPoolMetadataHash`` is
eras/shelley/impl/src/Cardano/Ledger/Shelley/SoftForks.hs:11-14.

Every state change is a point update of one key (``Map.insert`` / ``Map.delete``).
The live path reaches this rule since the M7.6.9d ChainDB cutover: ChainSel's
``validateFork`` applies blocks through BBODY, LEDGERS, LEDGER and CERTS. The
legacy lenient certificate path (``ledger/delegation.py``) was deleted by M7.4.26.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.core_types import KeyHash, VRFVerKeyHash
from vibe.cardano.ledger.core.base_types import Mismatch, Network, unsafe_non_zero
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.state.cert_state import PState
from vibe.cardano.ledger.core.state.stake_pool import mk_stake_pool_state
from vibe.cardano.ledger.core.state_codec import enc_coin
from vibe.cardano.ledger.eras.conway.era import (
    hardfork_alonzo_validate_pool_account_address_net_id,
    hardfork_conway_disallow_duplicated_vrf_keys,
    restrict_pool_metadata_hash,
)
from vibe.cardano.ledger.eras.conway.tx_cert import RegPool, RetirePool
from vibe.cardano.ledger.small_steps import STS, Rule

__all__ = [
    "POOL",
    "PoolEnv",
    "PoolEvent",
    "PoolMedataHashTooBig",
    "RegisterPool",
    "ReregisterPool",
    "ShelleyPoolPredFailure",
    "StakePoolCostTooLowPOOL",
    "StakePoolNotRegisteredOnKeyPOOL",
    "StakePoolRetirementWrongEpochPOOL",
    "VRFKeyHashAlreadyRegistered",
    "WrongNetworkPOOL",
    "enc_shelley_pool_pred_failure",
    "pool_transition",
]

#: ``hashSize ([] @HASH)``: Blake2b-256, 32 bytes (Pool.hs:250).
_HASH_SIZE = 32


@dataclass(frozen=True, slots=True)
class PoolEnv:
    """``data PoolEnv era = PoolEnv EpochNo (PParams era)`` (Pool.hs:74-76)."""

    epoch: int
    pparams: Any


# -- ShelleyPoolPredFailure (Pool.hs:91-114), in constructor order --------------------


@dataclass(frozen=True, slots=True)
class StakePoolNotRegisteredOnKeyPOOL:
    """``StakePoolNotRegisteredOnKeyPOOL (KeyHash StakePool)``: retiring an unknown pool."""

    pool: KeyHash


@dataclass(frozen=True, slots=True)
class StakePoolRetirementWrongEpochPOOL:
    """``StakePoolRetirementWrongEpochPOOL (Mismatch RelGT EpochNo) (Mismatch RelLTEQ EpochNo)``.

    ``gt``: the supplied epoch must be greater than the current one; ``lteq``: at most
    ``eMax`` after it. Both carry the same supplied epoch.
    """

    gt: Mismatch[int]
    lteq: Mismatch[int]


@dataclass(frozen=True, slots=True)
class StakePoolCostTooLowPOOL:
    """``StakePoolCostTooLowPOOL (Mismatch RelGTEQ Coin)``: the cost against ``ppMinPoolCost``."""

    mismatch: Mismatch[Coin]


@dataclass(frozen=True, slots=True)
class WrongNetworkPOOL:
    """``WrongNetworkPOOL (Mismatch RelEQ Network) (KeyHash StakePool)``: the reward account's network."""

    mismatch: Mismatch[Network]
    pool: KeyHash


@dataclass(frozen=True, slots=True)
class PoolMedataHashTooBig:
    """``PoolMedataHashTooBig (KeyHash StakePool) Int``: the metadata hash's size in bytes."""

    pool: KeyHash
    size: int


@dataclass(frozen=True, slots=True)
class VRFKeyHashAlreadyRegistered:
    """``VRFKeyHashAlreadyRegistered (KeyHash StakePool) (VRFVerKeyHash StakePoolVRF)``: PV 11 on."""

    pool: KeyHash
    vrf: VRFVerKeyHash


ShelleyPoolPredFailure = (
    StakePoolNotRegisteredOnKeyPOOL
    | StakePoolRetirementWrongEpochPOOL
    | StakePoolCostTooLowPOOL
    | WrongNetworkPOOL
    | PoolMedataHashTooBig
    | VRFKeyHashAlreadyRegistered
)
"""``data ShelleyPoolPredFailure era`` (Pool.hs:91-114), in constructor order."""


@dataclass(frozen=True, slots=True)
class RegisterPool:
    """``RegisterPool (KeyHash StakePool)`` (Pool.hs:147)."""

    pool: KeyHash


@dataclass(frozen=True, slots=True)
class ReregisterPool:
    """``ReregisterPool (KeyHash StakePool)`` (Pool.hs:148)."""

    pool: KeyHash


PoolEvent = RegisterPool | ReregisterPool
"""``data PoolEvent era`` (Pool.hs:146-149)."""


def enc_shelley_pool_pred_failure(e: Encoder, f: ShelleyPoolPredFailure) -> None:
    """``EncCBOR (ShelleyPoolPredFailure era)`` (Pool.hs:153-170).

    Hand-written, not ``Sum``: the wrong-epoch failure writes the current epoch, the
    supplied epoch and the limit (the supplied epoch once); the network failure writes
    the expected network before the supplied one.
    """
    match f:
        case StakePoolNotRegisteredOnKeyPOOL(pool):
            e.encode_list_len(2)
            e.encode_word(0)
            e.encode_bytes(pool)
        case StakePoolRetirementWrongEpochPOOL(gt, lteq):
            e.encode_list_len(4)
            e.encode_word(1)
            e.encode_word(gt.expected)
            e.encode_word(lteq.supplied)
            e.encode_word(lteq.expected)
        case StakePoolCostTooLowPOOL(mm):
            e.encode_list_len(3)
            e.encode_word(3)
            enc_coin(e, mm.supplied)
            enc_coin(e, mm.expected)
        case WrongNetworkPOOL(mm, pool):
            e.encode_list_len(4)
            e.encode_word(4)
            e.encode_word(int(mm.expected))  # networkToWord8
            e.encode_word(int(mm.supplied))
            e.encode_bytes(pool)
        case PoolMedataHashTooBig(pool, size):
            e.encode_list_len(3)
            e.encode_word(5)
            e.encode_bytes(pool)
            e.encode_integer(size)
        case VRFKeyHashAlreadyRegistered(pool, vrf):
            e.encode_list_len(3)
            e.encode_word(6)
            e.encode_bytes(pool)
            e.encode_bytes(vrf)
        case _:
            raise TypeError(f"not a ShelleyPoolPredFailure: {f!r}")


def _insert[K, V](m: Any, k: K, v: V) -> dict[K, V]:
    out = dict(m)
    out[k] = v
    return out


def _delete[K, V](m: Any, k: K) -> Any:
    if k not in m:
        return m
    out = dict(m)
    del out[k]
    return out


def pool_transition(r: Rule) -> PState:
    """``poolTransition`` (Pool.hs:208-324).

    Environment :class:`PoolEnv`; state ``PState``; signal ``RegPool`` / ``RetirePool``.
    Every check accumulates and the state is updated whether or not one failed.
    """
    ctx = r.judgment_context()
    env, ps, cert = ctx.env, ctx.state, ctx.signal
    c_epoch, pp = env.epoch, env.pparams
    match cert:
        case RegPool(spp):
            pv = pp.cpp_protocol_version
            pool, vrf = spp.spp_id, spp.spp_vrf
            if hardfork_alonzo_validate_pool_account_address_net_id(pv):
                actual = Network(r.lift_sts(lambda g: g.network_id))
                supplied = Network(spp.spp_account_address.network_id)
                r.check(actual == supplied, WrongNetworkPOOL(Mismatch(supplied, actual), pool))
            if restrict_pool_metadata_hash(pv) and spp.spp_metadata is not None:
                s = len(spp.spp_metadata.pm_hash)
                r.check(s <= _HASH_SIZE, PoolMedataHashTooBig(pool, s))
            min_pool_cost = Coin(pp.cpp_min_pool_cost.un_compact_coin)
            r.check(
                spp.spp_cost >= min_pool_cost,
                StakePoolCostTooLowPOOL(Mismatch(spp.spp_cost, min_pool_cost)),
            )
            vrf_gate = hardfork_conway_disallow_duplicated_vrf_keys(pv)
            current = ps.ps_stake_pools.get(pool)
            if current is None:  # register new, Pool-Reg
                if vrf_gate:
                    r.check(
                        vrf not in ps.ps_vrf_key_hashes, VRFKeyHashAlreadyRegistered(pool, vrf)
                    )
                r.tell_event(RegisterPool(pool))
                sps = mk_stake_pool_state(c_epoch, pp.cpp_pool_deposit, frozenset(), spp)
                vrfs = ps.ps_vrf_key_hashes
                if vrf_gate:
                    vrfs = _insert(vrfs, vrf, unsafe_non_zero(1))
                return dataclasses.replace(
                    ps,
                    ps_stake_pools=_insert(ps.ps_stake_pools, pool, sps),
                    ps_vrf_key_hashes=vrfs,
                )
            # re-register Pool
            if vrf_gate:
                r.check(
                    vrf == current.sps_vrf or vrf not in ps.ps_vrf_key_hashes,
                    VRFKeyHashAlreadyRegistered(pool, vrf),
                )
            vrfs = ps.ps_vrf_key_hashes
            if vrf_gate:
                # A fresh VRF is recorded; one staged by an earlier re-registration in
                # this epoch is dropped (Pool.hs:282-293).
                future = ps.ps_future_stake_pool_params.get(pool)
                if future is None:
                    vrfs = _insert(vrfs, vrf, unsafe_non_zero(1))
                elif future.spp_vrf != vrf:
                    vrfs = _insert(_delete(vrfs, future.spp_vrf), vrf, unsafe_non_zero(1))
            r.tell_event(ReregisterPool(pool))
            # The deposit does not change.
            return dataclasses.replace(
                ps,
                ps_future_stake_pool_params=_insert(ps.ps_future_stake_pool_params, pool, spp),
                ps_retiring=_delete(ps.ps_retiring, pool),
                ps_vrf_key_hashes=vrfs,
            )
        case RetirePool(pool, e):
            r.check(pool in ps.ps_stake_pools, StakePoolNotRegisteredOnKeyPOOL(pool))
            limit = c_epoch + pp.cpp_e_max.un_epoch_interval  # addEpochInterval
            r.check(
                c_epoch < e <= limit,
                StakePoolRetirementWrongEpochPOOL(Mismatch(e, c_epoch), Mismatch(e, limit)),
            )
            # Scheduled only; POOLREAP refunds the deposit.
            return dataclasses.replace(ps, ps_retiring=_insert(ps.ps_retiring, pool, e))
    raise TypeError(f"POOL signal is a PoolCert, not {type(cert).__name__}")


class POOL(STS):
    """``instance STS (POOL era)`` (Pool.hs:125-144).

    Environment :class:`PoolEnv`; state ``PState``; signal ``PoolCert``;
    ``PredicateFailure`` :data:`ShelleyPoolPredFailure`; ``Event`` :data:`PoolEvent`;
    ``BaseM`` ``ShelleyBase`` (``Globals``, read for ``networkId``).
    """

    name = "POOL"

    @classmethod
    def transition_rules(cls) -> Sequence[Callable[[Rule], Any]]:
        """``transitionRules = [poolTransition]``."""
        return (pool_transition,)
