"""Stake pool state and parameters: contract for ``Cardano.Ledger.State.StakePool``.

Haskell defines the pool registration parameters (``StakePoolParams``, relays and
metadata) in this ledger-state module, not in the certificate module, so the
certificate decoder (m7.1.4/m7.1.9) imports them from here.

Haskell: Cardano.Ledger.State.StakePool
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/StakePool.hs).

Python representation: ``Set`` is ``AbstractSet`` (a ``frozenset``), ``StrictSeq`` is
``Sequence`` (a ``tuple``), ``StrictMaybe a`` is ``a | None``, ``EpochNo`` is ``int``.

Forward references (contracts not on ``main`` yet; named in annotations only, never
imported): ``Coin``, ``CompactCoin`` (``CompactForm Coin``; m7.4.0a ``ledger.core.coin``);
``UnitInterval``, ``Url``, ``DnsName``, ``Port``, ``Network`` (m7.4.0a
``ledger.core.base_types``); ``KeyHash``,
``VRFVerKeyHash`` (m7.1.0 ``ledger.core.keys``); ``Credential`` (m7.1.0
``ledger.core.credential``); ``AccountId``, ``AccountAddress`` (m7.1.0
``ledger.core.address``).
"""

# ruff: noqa: F821

from __future__ import annotations

from collections.abc import Sequence, Set
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv6Address

__haskell_api__ = "Cardano.Ledger.State.StakePool"


@dataclass(frozen=True, slots=True)
class BlsKey:
    """A pool's BLS12-381 MinSig verification key and proof of possession (CIP-0164).

    Pre-Dijkstra pools never carry one. Both fields are the raw fixed-size bytes.

    Haskell: Cardano.Ledger.State.StakePool.BlsKey
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/StakePool.hs:475-479).
    """

    bls_pub_key: bytes
    bls_possession_proof: bytes


@dataclass(frozen=True, slots=True)
class BlsKeyState:
    """A registered BLS key with the epoch its registration took effect in.

    Haskell: Cardano.Ledger.State.StakePool.BlsKeyState
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/StakePool.hs:532-536).
    """

    bks_key: BlsKey
    bks_registered_in: int


@dataclass(frozen=True, slots=True)
class PoolMetadata:
    """Pool metadata URL and the hash of the metadata document.

    Haskell: Cardano.Ledger.State.StakePool.PoolMetadata
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/StakePool.hs:330-336).
    """

    pm_url: Url
    pm_hash: bytes


@dataclass(frozen=True, slots=True)
class SingleHostAddr:
    """Relay given by IPv4 and/or IPv6 address (CBOR ``[0, port, ipv4, ipv6]``).

    Haskell: Cardano.Ledger.State.StakePool.SingleHostAddr
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/StakePool.hs:365-372).
    """

    port: Port | None
    ipv4: IPv4Address | None
    ipv6: IPv6Address | None


@dataclass(frozen=True, slots=True)
class SingleHostName:
    """Relay given by an ``A``/``AAAA`` DNS name (CBOR ``[1, port, dns_name]``).

    Haskell: Cardano.Ledger.State.StakePool.SingleHostName
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/StakePool.hs:365-372).
    """

    port: Port | None
    dns_name: DnsName


@dataclass(frozen=True, slots=True)
class MultiHostName:
    """Relay given by a ``SRV`` DNS name (CBOR ``[2, dns_name]``).

    Haskell: Cardano.Ledger.State.StakePool.MultiHostName
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/StakePool.hs:365-372).
    """

    dns_name: DnsName


type StakePoolRelay = SingleHostAddr | SingleHostName | MultiHostName
"""A pool relay; the union order is the Haskell constructor order (CBOR tags 0, 1, 2).

Haskell: Cardano.Ledger.State.StakePool.StakePoolRelay
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/StakePool.hs:365-372,
codec :426-458).
"""


@dataclass(frozen=True, slots=True)
class StakePoolParams:
    """Pool registration parameters, as carried by a pool registration certificate.

    Haskell: Cardano.Ledger.State.StakePool.StakePoolParams
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/StakePool.hs:461-473).
    """

    spp_id: KeyHash
    spp_vrf: VRFVerKeyHash
    spp_bls_key: BlsKey | None
    spp_pledge: Coin
    spp_cost: Coin
    spp_margin: UnitInterval
    spp_account_address: AccountAddress
    spp_owners: Set[KeyHash]
    spp_relays: Sequence[StakePoolRelay]
    spp_metadata: PoolMetadata | None


@dataclass(frozen=True, slots=True)
class StakePoolState:
    """A registered pool's state: its parameters minus the id, plus deposit and delegators.

    The pool id is the key of ``PState.ps_stake_pools``.

    Haskell: Cardano.Ledger.State.StakePool.StakePoolState
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/StakePool.hs:162-185).
    """

    sps_vrf: VRFVerKeyHash
    sps_bls_key: BlsKeyState | None
    sps_pledge: Coin
    sps_cost: Coin
    sps_margin: UnitInterval
    sps_account_id: AccountId
    sps_owners: Set[KeyHash]
    sps_relays: Sequence[StakePoolRelay]
    sps_metadata: PoolMetadata | None
    sps_deposit: CompactCoin
    sps_delegators: Set[Credential]


def mk_stake_pool_state(
    epoch_no: int,
    deposit: CompactCoin,
    delegators: Set[Credential],
    spp: StakePoolParams,
) -> StakePoolState:
    """Build the state of a pool registered (or re-registered) with ``spp``.

    Haskell: Cardano.Ledger.State.StakePool.mkStakePoolState
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/StakePool.hs:290-305).
    """
    return StakePoolState(
        sps_vrf=spp.spp_vrf,
        sps_bls_key=None if spp.spp_bls_key is None else BlsKeyState(spp.spp_bls_key, epoch_no),
        sps_pledge=spp.spp_pledge,
        sps_cost=spp.spp_cost,
        sps_margin=spp.spp_margin,
        sps_account_id=spp.spp_account_address.account_id,
        sps_owners=spp.spp_owners,
        sps_relays=spp.spp_relays,
        sps_metadata=spp.spp_metadata,
        sps_deposit=deposit,
        sps_delegators=delegators,
    )


def stake_pool_state_to_stake_pool_params(
    network_id: Network, pool_id: KeyHash, sps: StakePoolState
) -> StakePoolParams:
    """Rebuild a pool's registration parameters from its state and id.

    Haskell: Cardano.Ledger.State.StakePool.stakePoolStateToStakePoolParams
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/StakePool.hs:310-328).
    """
    from vibe.cardano.ledger.core.address import AccountAddress

    return StakePoolParams(
        spp_id=pool_id,
        spp_vrf=sps.sps_vrf,
        spp_bls_key=None if sps.sps_bls_key is None else sps.sps_bls_key.bks_key,
        spp_pledge=sps.sps_pledge,
        spp_cost=sps.sps_cost,
        spp_margin=sps.sps_margin,
        spp_account_address=AccountAddress(int(network_id), sps.sps_account_id),
        spp_owners=sps.sps_owners,
        spp_relays=sps.sps_relays,
        spp_metadata=sps.sps_metadata,
    )
