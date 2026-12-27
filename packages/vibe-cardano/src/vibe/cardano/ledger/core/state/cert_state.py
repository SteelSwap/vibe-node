"""Delegation, pool and committee state: contract for ``Cardano.Ledger.State.CertState``.

``CertState era`` is an associated type of the ``EraCertState`` class; it is a
Protocol here. The Conway record (``ConwayCertState``: ``VState``, ``PState``,
``DState``; Conway/State/CertState.hs) and ``VState`` (Conway/State/VState.hs) are
m7.4.4's, in ``ledger.eras.conway.state``.

Haskell: Cardano.Ledger.State.CertState
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/CertState.hs).

Python representation: ``Map`` is ``Mapping``, ``Set`` is ``AbstractSet``,
``StrictMaybe a`` is ``a | None``, ``SlotNo``/``EpochNo``/``Word64`` are ``int``.

Forward references (contracts not on ``main`` yet; named in annotations only, never
imported): ``Coin``, ``DeltaCoin`` (m7.4.0a ``ledger.core.coin``); ``NonZero``
(m7.4.0a ``ledger.core.base_types``); ``KeyHash``, ``VRFVerKeyHash``, ``GenDelegs``,
``GenDelegPair`` (m7.1.0 ``ledger.core.keys``); ``Credential`` (m7.1.0
``ledger.core.credential``); ``Anchor`` (m7.1.0
``ledger.eras.conway.governance.procedures``).
"""

# ruff: noqa: F821

from __future__ import annotations

from collections.abc import Mapping, Set
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.state.account import Accounts
    from vibe.cardano.ledger.core.state.stake_pool import StakePoolParams, StakePoolState

__haskell_api__ = "Cardano.Ledger.State.CertState"


@dataclass(frozen=True, slots=True, order=True)
class FutureGenDeleg:
    """A genesis delegation that takes effect at ``f_gen_deleg_slot``.

    Haskell: Cardano.Ledger.State.CertState.FutureGenDeleg
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/CertState.hs:106-110).
    """

    f_gen_deleg_slot: int
    f_gen_deleg_gen_key_hash: KeyHash


@dataclass(frozen=True, slots=True)
class InstantaneousRewards:
    """Pending MIR transfers (always empty from Conway on, but still encoded).

    Haskell: Cardano.Ledger.State.CertState.InstantaneousRewards
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/CertState.hs:140-147).
    """

    ir_reserves: Mapping[Credential, Coin]
    ir_treasury: Mapping[Credential, Coin]
    delta_reserves: DeltaCoin
    delta_treasury: DeltaCoin


@dataclass(frozen=True, slots=True)
class DState:
    """Delegation state: accounts, genesis delegations and MIR rewards.

    Haskell: Cardano.Ledger.State.CertState.DState
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/CertState.hs:163-173).
    """

    ds_accounts: Accounts
    ds_future_gen_delegs: Mapping[FutureGenDeleg, GenDelegPair]
    ds_gen_delegs: GenDelegs
    ds_i_rewards: InstantaneousRewards


@dataclass(frozen=True, slots=True)
class PState:
    """Pool state: VRF key hash use counts, registered, future and retiring pools.

    Haskell: Cardano.Ledger.State.CertState.PState
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/CertState.hs:238-253).
    """

    ps_vrf_key_hashes: Mapping[VRFVerKeyHash, NonZero[int]]
    ps_stake_pools: Mapping[KeyHash, StakePoolState]
    ps_future_stake_pool_params: Mapping[KeyHash, StakePoolParams]
    ps_retiring: Mapping[KeyHash, int]


@dataclass(frozen=True, slots=True, order=True)
class CommitteeHotCredential:
    """Cold credential authorized a hot credential (CBOR ``[0, cred]``).

    Haskell: Cardano.Ledger.State.CertState.CommitteeHotCredential
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/CertState.hs:308-313).
    """

    hot_credential: Credential


@dataclass(frozen=True, slots=True, order=True)
class CommitteeMemberResigned:
    """Member resigned, with an optional anchor (CBOR ``[1, [] / [anchor]]``).

    Haskell: Cardano.Ledger.State.CertState.CommitteeMemberResigned
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/CertState.hs:308-313).
    """

    anchor: Anchor | None


type CommitteeAuthorization = CommitteeHotCredential | CommitteeMemberResigned
"""A committee member's hot-key authorization; union order is the Haskell constructor order.

Haskell: Cardano.Ledger.State.CertState.CommitteeAuthorization
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/CertState.hs:308-332).
"""


@dataclass(frozen=True, slots=True)
class CommitteeState:
    """Hot-key authorizations by cold committee credential.

    Haskell: Cardano.Ledger.State.CertState.CommitteeState
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/CertState.hs:334-337).
    """

    cs_committee_creds: Mapping[Credential, CommitteeAuthorization]


@dataclass(frozen=True, slots=True, order=True)
class Obligations:
    """Deposits the system must eventually pay back, by kind.

    Haskell: Cardano.Ledger.State.CertState.Obligations
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/CertState.hs:433-439).
    """

    obl_stake: Coin
    obl_pool: Coin
    obl_drep: Coin
    obl_proposal: Coin


class CertState(Protocol):
    """The era's certificate state (``CertState era``) with its ``EraCertState`` operations.

    Haskell: Cardano.Ledger.State.CertState.EraCertState
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/CertState.hs:364-407).
    """

    @property
    def dstate(self) -> DState:
        """``certDStateL`` (CertState.hs:385)."""
        ...

    @property
    def pstate(self) -> PState:
        """``certPStateL`` (CertState.hs:387)."""
        ...

    def obligation_cert_state(self) -> Obligations:
        """Deposits held for certificates (``obligationCertState``, CertState.hs:389-394)."""
        ...


def sum_obligation(obligations: Obligations) -> Coin:
    """Total of all obligations.

    Haskell: Cardano.Ledger.State.CertState.sumObligation
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/CertState.hs:443-444).
    """
    from vibe.cardano.ledger.core.coin import Coin

    return Coin(
        obligations.obl_stake.un_coin
        + obligations.obl_pool.un_coin
        + obligations.obl_drep.un_coin
        + obligations.obl_proposal.un_coin
    )


def authorized_hot_committee_credentials(committee_state: CommitteeState) -> Set[Credential]:
    """All hot credentials currently authorized by some cold credential.

    Haskell: Cardano.Ledger.State.CertState.authorizedHotCommitteeCredentials
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/CertState.hs:341-349).
    """
    return frozenset(
        a.hot_credential
        for a in committee_state.cs_committee_creds.values()
        if isinstance(a, CommitteeHotCredential)
    )


_WORD64_MAX = 2**64 - 1


def add_vrf_key_hash_occurrence(
    vrf_key_hash: VRFVerKeyHash, vrfs: dict[VRFVerKeyHash, NonZero[int]]
) -> None:
    """Record one more reference to a VRF key hash in ``psVRFKeyHashes``, in place.

    ``Map.insertWith combine vrfKeyHash 1``: a new key starts at 1; an existing count
    rises by one and saturates at ``maxBound :: Word64`` (``mapNonZero (+ 1)`` wraps
    to 0, which is ``Nothing``, so ``fromMaybe oldVal`` keeps the old count). ``vrfs``
    is updated in place, the shape of a ``Map.foldr'`` that threads one map.

    Haskell: Cardano.Ledger.State.CertState.addVRFKeyHashOccurrence
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/CertState.hs:501-511).
    """
    from vibe.cardano.ledger.core.base_types import unsafe_non_zero

    n = vrfs.get(vrf_key_hash)
    if n is None:
        vrfs[vrf_key_hash] = unsafe_non_zero(1)
    elif n.un_non_zero < _WORD64_MAX:
        vrfs[vrf_key_hash] = unsafe_non_zero(n.un_non_zero + 1)


def remove_vrf_key_hash_occurrence(
    vrf_key_hash: VRFVerKeyHash, vrfs: Mapping[VRFVerKeyHash, NonZero[int]]
) -> dict[VRFVerKeyHash, NonZero[int]]:
    """Drop one reference to a VRF key hash from ``psVRFKeyHashes``; the key goes at zero.

    ``Map.update (mapNonZero (subtract 1))``: a missing key is a no-op.

    Haskell: Cardano.Ledger.State.CertState.removeVRFKeyHashOccurrence
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/CertState.hs:513-519).
    """
    from vibe.cardano.ledger.core.base_types import unsafe_non_zero

    out = dict(vrfs)
    n = out.get(vrf_key_hash)
    if n is not None:
        left = n.un_non_zero - 1
        if left == 0:
            del out[vrf_key_hash]
        else:
            out[vrf_key_hash] = unsafe_non_zero(left)
    return out
