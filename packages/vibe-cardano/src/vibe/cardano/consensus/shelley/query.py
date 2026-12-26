"""The Shelley-based ``BlockQuery`` and its node-to-client codec (parts a, b and c).

Haskell, ``S`` =
vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Query.hs
at ouroboros-consensus 88ae3dbc (cardano-node 11.2.4):

* ``data instance BlockQuery (ShelleyBlock proto era) fp result`` (S:123-330),
  one frozen dataclass per constructor, with the footprint index reified as
  the class attribute ``footprint`` (``EraBlockQuery``);
* ``encodeShelleyQuery`` (S:721-808) and ``decodeShelleyQuery`` (S:810-889);
* ``blockQueryIsSupportedOnVersion`` (S:476-513);
* the N2C instance ``SerialiseNodeToClient (ShelleyBlock proto era)
  (SomeBlockQuery ...)`` with ``ShelleyEncoderUnsupportedQuery``
  (Shelley/Node/Serialisation.hs:238-246, 407-417).

Part a (m7.8.6a) has the constructors without a ledger-typed argument (tags 0,
1, 3, 7, 8, 9 ``GetCBOR``, 11-14, 16, 18, 23, 24, 29, 32, 33, 34
``GetLedgerPeerSnapshot``, 37, 38). Part b (m7.8.6b) adds the constructors
whose argument is an M7.1.4 type (tags 2, 6, 10, 15, 17, 19, 20, 22, 28, 30,
35, 36). Part c (m7.8.6c) adds the Conway governance constructors whose
argument is a governance type (tags 25, 26, 27, 31, 39: sets of governance-role
credentials, ``DRep``, ``MemberStatus`` and ``GovActionId``). The decoder takes
Haskell's branch for every ``(len, tag)`` of S:838-889, including the
``requireCG`` gate of the Conway-only queries, which runs before any argument
is read, and fails with Haskell's exact text for the rest.

The arguments are read the two ways Haskell reads them:

* ``fromCBOR`` (cardano-binary's plain ``FromCBOR``; tags 2, 17, 19, 20, 22,
  25, 36 and the two credential sets of 27): a ``Set`` is tag 258 and a
  *definite* array in strictly ascending ``Ord`` (``decodeSetSkel``), a ``Maybe`` is ``[]``/``[x]``, an ``Either`` is
  ``[0, a]``/``[1, b]``; a credential inside is ``decCBOR`` at
  ``shelleyProtVer`` (``toPlainDecoder Nothing shelleyProtVer decCBOR``);
* ``LC.fromEraCBOR @era`` (tags 6, 10, 15, 26, 28, 30, 31, 35, 39 and the
  statuses of 27): ``decCBOR`` at the
  era's ``eraProtVerLow``, so a ``Set`` follows ``decodeSet``'s version rules
  (no tag and duplicates collapse below 9; tag allowed and duplicates fail
  from 9) and is encoded by ``encodeSet`` at the same version.

The era is therefore a parameter of the encoder too (Haskell's is the
``era`` type index). It is the ``CardanoEras`` position (Shelley = 1 ...
Conway = 6); ``requireCG`` and the ``eraProtVerLow`` of ``fromEraCBOR`` depend
on it: ``getConwayEraGovDict`` is ``Just`` for Conway and Dijkstra and
``Nothing`` before (Shelley/Eras.hs:176-225).

Argument leaves: credentials go through the ledger-state codec's
``dec_credential``/``enc_credential``/``cred_ord`` (the interim credential
codec until m7.1.4's ``decode_credential`` lands); ``TxIn`` and ``Addr`` go
through m7.1.4's ``decode_tx_in``, ``from_cbor_both_addr`` and
``serialise_addr``, which are still stubs on ``main``, so tags 6 and 15 raise
their ``NotImplementedError`` once an element is read. Pool key hashes are
held as their 28 bytes. ``DRep`` and ``GovActionId`` go through the governance
leaf codecs (``ledger/eras/conway/governance/_wire.py``: ``dec_drep``,
``enc_drep``, ``drep_key``, ``dec_gov_action_id``, ``enc_gov_action_id``), the
one place the governance-state codecs reach them too, so the owners' codecs
(m7.1.0b ``DRep``, M7.1.9 procedure types) swap in there for both.
"""

from __future__ import annotations

import enum
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, ClassVar, TypeVar

from vibe.cardano.binary.decoder import decode_set, decode_set_tag
from vibe.cardano.binary.decoding import (
    ERA_PROT_VER_LOW,
    MIN_VERSION,
    Decoder,
    DecoderErrorCanonicityViolation,
    DecoderErrorUnknownTag,
    Version,
)
from vibe.cardano.binary.encoder import SET_TAG, Encoder, encode_maybe, encode_set
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, era_name
from vibe.cardano.consensus.ledger.query import QueryFootprint
from vibe.cardano.consensus.shelley.network_protocol_version import ShelleyNodeToClientVersion
from vibe.cardano.ledger.api.state_query import MemberStatus
from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.address import (
    Addr,
    AddrBootstrap,
    ShelleyAddr,
    from_cbor_both_addr,
    serialise_addr,
)
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.credential import (
    Credential,
    StakeRefBase,
    StakeReference,
    StakeRefPtr,
)
from vibe.cardano.ledger.core.state_codec import cred_ord, dec_credential, enc_credential
from vibe.cardano.ledger.core.tx_in import TxIn, decode_tx_in
from vibe.cardano.ledger.eras.conway.governance._wire import (
    dec_drep,
    dec_gov_action_id,
    drep_key,
    enc_drep,
    enc_gov_action_id,
)
from vibe.cardano.ledger.eras.conway.governance.procedures import GovActionId
from vibe.cardano.ledger.eras.conway.tx_cert import DRep

__all__ = [
    "DebugChainDepState",
    "DebugEpochState",
    "DebugNewEpochState",
    "GetAccountState",
    "GetCBOR",
    "GetCommitteeMembersState",
    "GetConstitution",
    "GetCurrentPParams",
    "GetDRepDelegations",
    "GetDRepStakeDistr",
    "GetDRepState",
    "GetEpochNo",
    "GetFilteredDelegationsAndRewardAccounts",
    "GetFilteredVoteDelegatees",
    "GetFuturePParams",
    "GetGenesisConfig",
    "GetGovState",
    "GetLedgerPeerSnapshot",
    "GetLedgerTip",
    "GetMaxMajorProtocolVersion",
    "GetNonMyopicMemberRewards",
    "GetPoolDistr2",
    "GetPoolState",
    "GetProposals",
    "GetRatifyState",
    "GetRewardInfoPools",
    "GetRewardProvenance",
    "GetSPOStakeDistr",
    "GetStakeDelegDeposits",
    "GetStakeDistribution2",
    "GetStakePoolParams",
    "GetStakePools",
    "GetStakeSnapshots",
    "GetUTxOByAddress",
    "GetUTxOByTxIn",
    "GetUTxOWhole",
    "LedgerPeersKind",
    "PoolKeyHash",
    "QueryStakePoolDefaultVote",
    "ShelleyBlockQuery",
    "ShelleyEncoderUnsupportedQuery",
    "block_query_is_supported_on_version",
    "decode_shelley_query",
    "encode_shelley_query",
    "encode_shelley_query_node_to_client",
    "encode_shelley_query_node_to_client_into",
]


class LedgerPeersKind(enum.Enum):
    """Which ledger peers a ``GetLedgerPeerSnapshot`` asks for.

    Haskell: ``type data LedgerPeersKind = AllLedgerPeers | BigLedgerPeers``
    and its singletons ``SingAllLedgerPeers``/``SingBigLedgerPeers``
    (vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/PeerSelection/LedgerPeers/Type.hs:84-91).
    The wire tag (0, 1) is the codec's (S:795-799, 878-883), not this value's.
    """

    AllLedgerPeers = "all"
    BigLedgerPeers = "big"


PoolKeyHash = bytes
"""``KeyHash StakePool``: the 28 bytes of the Blake2b-224 hash.

Held as plain ``bytes``, which compare and order as Haskell's ``Ord (Hash h a)``
(the hash bytes); vibe holds standalone hashes as exact bytes.
"""

# ---------------------------------------------------------------------------
# Constructors (S:123-330), in Haskell's order
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GetLedgerTip:
    """Result ``Point (ShelleyBlock proto era)``. Haskell: ``GetLedgerTip`` (S:124)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetEpochNo:
    """Result ``EpochNo``. Haskell: ``GetEpochNo`` (S:125)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetNonMyopicMemberRewards:
    """Result ``NonMyopicMemberRewards``. Haskell: ``GetNonMyopicMemberRewards`` (S:128-130).

    ``credentials`` is ``Set (Either Coin (Credential Staking))``: a ``Coin``
    is a ``Left``, a credential a ``Right``.
    """

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables
    credentials: frozenset[Coin | Credential]


@dataclass(frozen=True, slots=True)
class GetCurrentPParams:
    """Result ``PParams era``. Haskell: ``GetCurrentPParams`` (S:131-132)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetUTxOByAddress:
    """Result ``UTxO era`` filtered by address. Haskell: ``GetUTxOByAddress`` (S:138-140)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFTraverseTables
    addresses: frozenset[Addr]


@dataclass(frozen=True, slots=True)
class GetUTxOWhole:
    """Result the whole ``UTxO era`` (debug only). Haskell: ``GetUTxOWhole`` (S:141-144)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFTraverseTables


@dataclass(frozen=True, slots=True)
class DebugEpochState:
    """Result ``EpochState era``. Haskell: ``DebugEpochState`` (S:145-148)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetCBOR:
    """Wrap ``query``'s result in CBOR-in-CBOR; result ``Serialised result``.

    The footprint is the wrapped query's (``BlockQuery blk fp result ->
    BlockQuery blk fp (Serialised result)``). Haskell: ``GetCBOR`` (S:149-164).
    """

    query: ShelleyBlockQuery

    @property
    def footprint(self) -> QueryFootprint:
        """The wrapped query's footprint."""
        return self.query.footprint


@dataclass(frozen=True, slots=True)
class GetFilteredDelegationsAndRewardAccounts:
    """Result ``(Delegations, Map (Credential Staking) Coin)``.

    Haskell: ``GetFilteredDelegationsAndRewardAccounts`` (S:165-170).
    """

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables
    credentials: frozenset[Credential]


@dataclass(frozen=True, slots=True)
class GetGenesisConfig:
    """Result ``CompactGenesis``. Haskell: ``GetGenesisConfig`` (S:171-172)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class DebugNewEpochState:
    """Result ``NewEpochState era``. Haskell: ``DebugNewEpochState`` (S:173-176)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class DebugChainDepState:
    """Result ``ChainDepState proto``. Haskell: ``DebugChainDepState`` (S:177-180)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetRewardProvenance:
    """Result ``RewardProvenance``. Haskell: ``GetRewardProvenance`` (S:181-182)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetUTxOByTxIn:
    """Result ``UTxO era`` restricted to the inputs. Haskell: ``GetUTxOByTxIn`` (S:185-187)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFLookupTables
    tx_ins: frozenset[TxIn]


@dataclass(frozen=True, slots=True)
class GetStakePools:
    """Result ``Set (KeyHash StakePool)``. Haskell: ``GetStakePools`` (S:188-192)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetStakePoolParams:
    """Result ``Map (KeyHash StakePool) (StakePoolParams era)``. Haskell: ``GetStakePoolParams`` (S:193-198)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables
    pool_ids: frozenset[PoolKeyHash]


@dataclass(frozen=True, slots=True)
class GetRewardInfoPools:
    """Result ``(RewardParams, Map (KeyHash StakePool) RewardInfoPool)``.

    Haskell: ``GetRewardInfoPools`` (S:199-207).
    """

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetPoolState:
    """Result ``QueryPoolStateResult era``; ``None`` is ``Nothing`` (all pools).

    Haskell: ``GetPoolState`` (S:208-213).
    """

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables
    pool_ids: frozenset[PoolKeyHash] | None


@dataclass(frozen=True, slots=True)
class GetStakeSnapshots:
    """Result ``StakeSnapshots``; ``None`` is ``Nothing`` (all pools).

    Haskell: ``GetStakeSnapshots`` (S:214-220). Its ``SL.EraGov era``
    constraint holds in every Shelley-based era, so it is not gated.
    """

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables
    pool_ids: frozenset[PoolKeyHash] | None


@dataclass(frozen=True, slots=True)
class GetStakeDelegDeposits:
    """Result ``Map (Credential Staking) Coin``. Haskell: ``GetStakeDelegDeposits`` (S:221-226)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables
    credentials: frozenset[Credential]


@dataclass(frozen=True, slots=True)
class GetConstitution:
    """Result ``Constitution era``; Conway only. Haskell: ``GetConstitution`` (S:227-230)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetGovState:
    """Result ``GovState era``; every era (not gated). Haskell: ``GetGovState`` (S:231-234)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetDRepState:
    """Result ``Map (Credential DRepRole) DRepState``; Conway only. Haskell: ``GetDRepState`` (S:235-248).

    ``credentials`` is ``Set (Credential DRepRole)``; the empty set asks for
    every DRep.
    """

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables
    credentials: frozenset[Credential]


@dataclass(frozen=True, slots=True)
class GetDRepStakeDistr:
    """Result ``Map DRep Coin``; Conway only. Haskell: ``GetDRepStakeDistr`` (S:249-260).

    ``dreps`` is ``Set DRep``; the empty set asks for every DRep.
    """

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables
    dreps: frozenset[DRep]


@dataclass(frozen=True, slots=True)
class GetCommitteeMembersState:
    """Result ``CommitteeMembersState``; Conway only. Haskell: ``GetCommitteeMembersState`` (S:261-269).

    ``cold_credentials`` is ``Set (Credential ColdCommitteeRole)``,
    ``hot_credentials`` ``Set (Credential HotCommitteeRole)`` and ``statuses``
    ``Set MemberStatus``.
    """

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables
    cold_credentials: frozenset[Credential]
    hot_credentials: frozenset[Credential]
    statuses: frozenset[MemberStatus]


@dataclass(frozen=True, slots=True)
class GetFilteredVoteDelegatees:
    """Result ``Map (Credential Staking) DRep``; Conway only. Haskell: ``GetFilteredVoteDelegatees`` (S:275-278)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables
    credentials: frozenset[Credential]


@dataclass(frozen=True, slots=True)
class GetAccountState:
    """Result ``ChainAccountState``. Haskell: ``GetAccountState`` (S:279-280)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetSPOStakeDistr:
    """Result ``Map (KeyHash StakePool) Coin``; Conway only. Haskell: ``GetSPOStakeDistr`` (S:287-290)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables
    pool_ids: frozenset[PoolKeyHash]


@dataclass(frozen=True, slots=True)
class GetProposals:
    """Result ``Seq (GovActionState era)``; Conway only. Haskell: ``GetProposals`` (S:291-294).

    ``gov_action_ids`` is ``Set GovActionId``; the empty set asks for every
    proposal.
    """

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables
    gov_action_ids: frozenset[GovActionId]


@dataclass(frozen=True, slots=True)
class GetRatifyState:
    """Result ``RatifyState era``; Conway only. Haskell: ``GetRatifyState`` (S:295-297)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetFuturePParams:
    """Result ``Maybe (PParams era)``. Haskell: ``GetFuturePParams`` (S:298-299).

    The constructor has no ``ConwayEraGov`` constraint, but the decoder gates
    it with ``requireCG`` (S:874), so it only decodes from Conway on.
    """

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetLedgerPeerSnapshot:
    """Result ``LedgerPeerSnapshot kind``. Haskell: ``GetLedgerPeerSnapshot`` (S:300-304)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables
    kind: LedgerPeersKind


@dataclass(frozen=True, slots=True)
class QueryStakePoolDefaultVote:
    """Result ``DefaultVote``; Conway only. Haskell: ``QueryStakePoolDefaultVote`` (S:305-308)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables
    pool_id: PoolKeyHash


@dataclass(frozen=True, slots=True)
class GetPoolDistr2:
    """Result ``QueryResultPoolDistr``; ``None`` is ``Nothing`` (all pools).

    Haskell: ``GetPoolDistr2`` (S:309-314).
    """

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables
    pool_ids: frozenset[PoolKeyHash] | None


@dataclass(frozen=True, slots=True)
class GetStakeDistribution2:
    """Result ``PoolDistr`` (total, not active, stake). Haskell: ``GetStakeDistribution2`` (S:315-322)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetMaxMajorProtocolVersion:
    """Result ``MaxMajorProtVer``. Haskell: ``GetMaxMajorProtocolVersion`` (S:323-324)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetDRepDelegations:
    """Result ``Map DRep (Set (Credential Staking))``; Conway only. Haskell: ``GetDRepDelegations`` (S:325-331)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables
    dreps: frozenset[DRep]


type ShelleyBlockQuery = (
    GetLedgerTip
    | GetEpochNo
    | GetNonMyopicMemberRewards
    | GetCurrentPParams
    | GetUTxOByAddress
    | GetUTxOWhole
    | DebugEpochState
    | GetCBOR
    | GetFilteredDelegationsAndRewardAccounts
    | GetGenesisConfig
    | DebugNewEpochState
    | DebugChainDepState
    | GetRewardProvenance
    | GetUTxOByTxIn
    | GetStakePools
    | GetStakePoolParams
    | GetRewardInfoPools
    | GetPoolState
    | GetStakeSnapshots
    | GetStakeDelegDeposits
    | GetConstitution
    | GetGovState
    | GetDRepState
    | GetDRepStakeDistr
    | GetCommitteeMembersState
    | GetFilteredVoteDelegatees
    | GetAccountState
    | GetSPOStakeDistr
    | GetProposals
    | GetRatifyState
    | GetFuturePParams
    | GetLedgerPeerSnapshot
    | QueryStakePoolDefaultVote
    | GetPoolDistr2
    | GetStakeDistribution2
    | GetMaxMajorProtocolVersion
    | GetDRepDelegations
)
"""The constructors of ``BlockQuery (ShelleyBlock proto era)`` (S:123-330)."""


_NULLARY_TAGS: dict[type, int] = {
    GetLedgerTip: 0,
    GetEpochNo: 1,
    GetCurrentPParams: 3,
    GetUTxOWhole: 7,
    DebugEpochState: 8,
    GetGenesisConfig: 11,
    DebugNewEpochState: 12,
    DebugChainDepState: 13,
    GetRewardProvenance: 14,
    GetStakePools: 16,
    GetRewardInfoPools: 18,
    GetConstitution: 23,
    GetGovState: 24,
    GetAccountState: 29,
    GetRatifyState: 32,
    GetFuturePParams: 33,
    GetStakeDistribution2: 37,
    GetMaxMajorProtocolVersion: 38,
}
"""``encodeListLen 1 <> encodeWord8 tag`` of each argument-free constructor (S:725-808)."""

_NULLARY_BY_TAG: dict[int, type] = {tag: cls for cls, tag in _NULLARY_TAGS.items()}

_CONWAY_GOV_NULLARY = frozenset({23, 32, 33})
"""Argument-free tags the decoder wraps in ``requireCG`` (S:859, 873, 874)."""

_PEER_KIND_TAGS = {LedgerPeersKind.AllLedgerPeers: 0, LedgerPeersKind.BigLedgerPeers: 1}
"""``peerKindTag`` (S:795-799)."""

# ---------------------------------------------------------------------------
# Argument codecs: cardano-binary's plain FromCBOR/ToCBOR and the era codecs
# ---------------------------------------------------------------------------

A = TypeVar("A")

_PLAIN = MIN_VERSION
"""cardano-binary's ``FromCBOR``/``ToCBOR`` are plain cborg codecs; cborg's tokens are
cardano-ledger-binary's below version 2 (definite byte and text strings)."""

_SHELLEY_PROT_VER = Version(2)
"""``shelleyProtVer = natVersion @2`` (cardano-ledger-binary Version.hs:166-167), at which
``FromCBOR (Credential kr)`` runs ``decCBOR``
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Credential.hs:346-351)."""

_HASH28 = 28


def _era_prot_ver_low(era: CardanoEra) -> Version:
    """``eraProtVerLow @era``, the version of ``LC.fromEraCBOR``/``LC.toEraCBOR``.

    ``fromEraCBOR = eraDecoder @era decCBOR`` with ``eraDecoder = toPlainDecoder
    Nothing (eraProtVerLow @era)``, and ``toEraCBOR = toPlainEncoding
    (eraProtVerLow @era) . encCBOR``
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core/Era.hs:232-242, 259-260).
    """
    return ERA_PROT_VER_LOW[era_name(era)]


def _at_version(d: Decoder, version: Version, f: Callable[[Decoder], A]) -> A:
    """``toPlainDecoder``/``enforceDecoderVersion``: run ``f`` at ``version`` (Decoder.hs:349-351)."""
    return d.enforce_decoder_version(version, f)  # type: ignore[attr-defined, no-any-return]


def _dec_pool_key_hash(d: Decoder) -> PoolKeyHash:
    """A ``KeyHash StakePool``: exactly 28 bytes either way.

    ``fromCBOR`` is ``decodeFixedSized`` (newtype-derived through ``Hash`` to
    ``PackedBytes``, vendor/cardano-base/cardano-crypto-class/src/Cardano/Crypto/PackedBytes/Internal.hs:172-173);
    ``decCBOR`` is ``hashFromPackedBytes <$> decCBOR`` with ``packByteString``'s
    size guard (cardano-ledger-binary Decoding/DecCBOR.hs:555-561).
    """
    return d.decode_fixed_sized(_HASH28)


def _enc_pool_key_hash(e: Encoder, h: PoolKeyHash) -> None:
    """``toCBOR``/``encCBOR (KeyHash r)``: ``encodeBytes`` of the hash."""
    e.encode_bytes(h)


def _dec_credential_plain(d: Decoder) -> Credential:
    """``FromCBOR (Credential kr) = toPlainDecoder Nothing shelleyProtVer decCBOR`` (Credential.hs:349-351)."""
    return _at_version(d, _SHELLEY_PROT_VER, lambda d: dec_credential(d))  # type: ignore[arg-type]


def _dec_credential_era(d: Decoder) -> Credential:
    """``decCBOR @(Credential kr)`` at the version of the enclosing ``fromEraCBOR`` (Credential.hs:327-344)."""
    return dec_credential(d)  # type: ignore[arg-type]


def _enc_credential(e: Encoder, c: Credential) -> None:
    """``EncCBOR (Credential kr)``: ``[0, keyhash]`` / ``[1, scripthash]`` at every version.

    ``ToCBOR`` is ``toPlainEncoding shelleyProtVer . encCBOR`` (Credential.hs:318-325, 346-347).
    """
    out = Enc(_SHELLEY_PROT_VER)
    enc_credential(out, c)
    e.encode_pre_encoded(out.result())


def _dec_either_coin_credential(d: Decoder) -> Coin | Credential:
    """``FromCBOR (Either Coin (Credential Staking))`` (vendor/cardano-base/cardano-binary/src/Cardano/Binary/FromCBOR.hs:418-429).

    ``decodeListLenOf 2``, ``decodeWord``, then ``Left`` (0) of ``FromCBOR Coin =
    Coin . toInteger <$> decodeWord64`` (Coin.hs:108-109) or ``Right`` (1) of a
    credential; any other word is ``DecoderErrorUnknownTag "Either"``.
    """
    d.decode_list_len_of(2)
    t = d.decode_word()
    if t == 0:
        return Coin.decode(d)
    if t == 1:
        return _dec_credential_plain(d)
    raise DecoderErrorUnknownTag("Either", t)


def _enc_either_coin_credential(e: Encoder, x: Coin | Credential) -> None:
    """``ToCBOR (Either a b)``: ``[0, a]`` / ``[1, b]`` (cardano-binary ToCBOR.hs:688-690).

    ``ToCBOR Coin`` is the newtype-derived ``encodeInteger`` (Coin.hs:106).
    """
    e.encode_list_len(2)
    if isinstance(x, Coin):
        e.encode_word(0)
        x.enc_cbor(e)
    else:
        e.encode_word(1)
        _enc_credential(e, x)


def _either_ord(x: Coin | Credential) -> tuple[int, Any]:
    """The derived ``Ord (Either Coin Credential)``: every ``Left`` first, coins by amount."""
    if isinstance(x, Coin):
        return (0, x.un_coin)
    return (1, cred_ord(x))


def _identity(x: A) -> A:
    return x


def _from_cbor_set(
    d: Decoder, decode_element: Callable[[Decoder], A], key: Callable[[A], Any]
) -> frozenset[A]:
    """cardano-binary ``FromCBOR (Set a) = decodeSetSkel`` (FromCBOR.hs:546-578).

    ``decodeSetTag`` (tag 258, else ``DecoderErrorUnknownTag "Set"``), cborg's
    ``decodeListLen`` (definite arrays only), then each element strictly greater
    than the one before in ``Ord`` (``key``), else
    ``DecoderErrorCanonicityViolation "Set"``. So no duplicates and no other order.
    """
    decode_set_tag(d)
    n = d.decode_list_len()
    items: list[A] = []
    previous: Any = None
    for i in range(n):
        x = decode_element(d)
        k = key(x)
        if i and not k > previous:
            raise DecoderErrorCanonicityViolation("Set")
        previous = k
        items.append(x)
    return frozenset(items)


def _to_cbor_set(
    e: Encoder,
    enc_element: Callable[[Encoder, A], None],
    xs: frozenset[A],
    key: Callable[[A], Any],
) -> None:
    """cardano-binary ``ToCBOR (Set a) = encodeSetSkel``: tag 258, a definite array, ascending.

    vendor/cardano-base/cardano-binary/src/Cardano/Binary/ToCBOR.hs:779-808.
    """
    items = sorted(xs, key=key)
    e.encode_tag(SET_TAG)
    e.encode_list_len(len(items))
    for x in items:
        enc_element(e, x)


def _from_cbor_maybe(d: Decoder, decode_value: Callable[[Decoder], A]) -> A | None:
    """cardano-binary ``FromCBOR (Maybe a) = decodeMaybe`` (FromCBOR.hs:438-453).

    cborg's ``decodeListLen``: ``[]`` is ``Nothing``, ``[x]`` is ``Just x``, any
    other length is ``DecoderErrorUnknownTag "Maybe" n``.
    """
    n = d.decode_list_len()
    if n == 0:
        return None
    if n == 1:
        return decode_value(d)
    raise DecoderErrorUnknownTag("Maybe", n)


def _from_cbor_pool_set(d: Decoder) -> frozenset[PoolKeyHash]:
    return _from_cbor_set(d, _dec_pool_key_hash, _identity)


def _from_cbor_credential_set(d: Decoder) -> frozenset[Credential]:
    """``fromCBOR @(Set (Credential kr))``: ``decodeSetSkel`` of plain credentials (tags 25, 27)."""
    return _from_cbor_set(d, _dec_credential_plain, cred_ord)


def _from_cbor_maybe_pool_set(d: Decoder) -> frozenset[PoolKeyHash] | None:
    return _from_cbor_maybe(d, _from_cbor_pool_set)


def _to_cbor_maybe_pool_set(e: Encoder, pools: frozenset[PoolKeyHash] | None) -> None:
    """``ToCBOR (Maybe a) = encodeMaybe``: ``[]`` or ``[x]`` (cardano-binary ToCBOR.hs:700-701, 734-737)."""
    encode_maybe(e, lambda e, s: _to_cbor_set(e, _enc_pool_key_hash, s, _identity), pools)


def _from_era_cbor_set(
    d: Decoder, era: CardanoEra, decode_element: Callable[[Decoder], A]
) -> frozenset[A]:
    """``LC.fromEraCBOR @era`` of a ``Set``: ``decodeSet`` at ``eraProtVerLow``.

    From version 2 to 8 no tag 258, a definite or indefinite array in any order,
    duplicates collapsing; from 9 an optional tag 258 and duplicates fail
    (cardano-ledger-binary Decoding/Decoder.hs:942-965, 1057-1077).
    """
    return _at_version(d, _era_prot_ver_low(era), lambda d: decode_set(d, decode_element))


def _to_era_cbor_set(
    e: Encoder,
    era: CardanoEra,
    enc_element: Callable[[Encoder, A], None],
    xs: frozenset[A],
    key: Callable[[A], Any] | None,
) -> None:
    """``LC.toEraCBOR @era`` of a ``Set``: ``encodeSet`` at ``eraProtVerLow``.

    Ascending; tag 258 from version 9; an indefinite array past 23 elements
    (cardano-ledger-binary Encoding/Encoder.hs:479-491).
    """
    e.enforce_encoding_version(
        _era_prot_ver_low(era), lambda e: encode_set(e, enc_element, xs, key)
    )


def _dec_addr(d: Decoder) -> Addr:
    """``DecCBOR Addr = fromCborAddr`` (Address.hs:379-381): m7.1.4's ``from_cbor_both_addr``."""
    return from_cbor_both_addr(d)[0]


def _enc_addr(e: Encoder, a: Addr) -> None:
    """``EncCBOR Addr = encCBOR . runPut . putAddr`` (Address.hs:375-377): the address bytes."""
    e.encode_bytes(serialise_addr(a))


def _stake_ref_ord(r: StakeReference) -> tuple[int, Any]:
    """The derived ``Ord StakeReference``: ``StakeRefBase`` < ``StakeRefPtr`` < ``StakeRefNull``.

    ``Ptr`` orders by slot, transaction index, then certificate index
    (Credential.hs:219-223, 258-260).
    """
    if isinstance(r, StakeRefBase):
        return (0, cred_ord(r.credential))
    if isinstance(r, StakeRefPtr):
        return (1, (r.ptr.slot_no, r.ptr.tx_ix, r.ptr.cert_ix))
    return (2, ())


def _addr_ord(a: Addr) -> tuple[int, Any]:
    """The derived ``Ord Addr`` (Address.hs:167-170) for the Shelley constructor.

    ``Addr network payment stake`` sorts before every ``AddrBootstrap``; within
    it, ``Network`` (``Testnet`` < ``Mainnet``), the payment credential, then the
    stake reference.
    """
    if isinstance(a, ShelleyAddr):
        return (0, (int(a.network), cred_ord(a.payment), _stake_ref_ord(a.stake)))
    return (1, ())


def _enc_addr_set(e: Encoder, era: CardanoEra, addrs: frozenset[Addr]) -> None:
    """``LC.toEraCBOR @era addrs`` (S:734-735).

    Two Byron addresses compare by ``Ord Byron.Address`` (root, attributes,
    type; cardano-ledger Byron Chain/Common/Address.hs:141-151), which needs
    the Byron address structure: that is Byron ledger's (DEFER-LOW, m7.4.27),
    so such a set is not encoded.
    """
    if sum(isinstance(a, AddrBootstrap) for a in addrs) > 1:
        raise NotImplementedError(
            "m7.4.27 (DEFER-LOW): ordering two Byron addresses needs Ord Byron.Address"
        )
    _to_era_cbor_set(e, era, _enc_addr, addrs, _addr_ord)


def _enc_tx_in(e: Encoder, txin: TxIn) -> None:
    """``EncCBOR TxIn``: ``[txid, ix]``, the ``TxIx`` a ``Word16`` (TxIn.hs:124-128)."""
    e.encode_list_len(2)
    e.encode_bytes(bytes(txin.tx_id))
    e.encode_word16(txin.index)


def _enc_drep(e: Encoder, drep: DRep) -> None:
    """``EncCBOR DRep``: the governance leaf codec's bytes (DRep.hs:74-88)."""
    e.encode_pre_encoded(enc_drep(drep))


def _enc_gov_action_id(e: Encoder, g: GovActionId) -> None:
    """``EncCBOR GovActionId``: the governance leaf codec's bytes (Procedures.hs:189-194)."""
    e.encode_pre_encoded(enc_gov_action_id(g))


def _gov_action_id_ord(g: GovActionId) -> tuple[bytes, int]:
    """The derived ``Ord GovActionId``: the transaction id, then the index (Procedures.hs:174-178)."""
    return (bytes(g.tx_id), g.gov_action_ix)


def _dec_member_status(d: Decoder) -> MemberStatus:
    """``DecCBOR MemberStatus = decodeEnumBounded`` (Query/Governance.hs:47-48).

    ``decodeInt``, then ``fromEnum minBound <= n <= fromEnum maxBound`` (0..2),
    else ``fail`` with the ``TypeRep``
    (vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Decoder.hs:701-708).
    """
    n = d.decode_int()
    if not MemberStatus.ACTIVE <= n <= MemberStatus.UNRECOGNIZED:
        d.fail(f"Failed to decode an Enum: {n} for TypeRep: MemberStatus")
    return MemberStatus(n)


def _enc_member_status(e: Encoder, s: MemberStatus) -> None:
    """``EncCBOR MemberStatus = encodeEnum``: ``encodeInt . fromEnum`` (Query/Governance.hs:44-45)."""
    e.encode_int(int(s))


# ---------------------------------------------------------------------------
# Codec (S:721-889)
# ---------------------------------------------------------------------------


def encode_shelley_query(e: Encoder, query: ShelleyBlockQuery, era: CardanoEra) -> None:
    """Write ``query`` of the Shelley-based ``era``. Haskell: ``encodeShelleyQuery`` (S:721-808).

    Argument-free constructors are ``[tag]``; ``GetCBOR q`` is ``[9, q]``;
    ``GetLedgerPeerSnapshot k`` is ``[34, 0 | 1]``; a constructor with an
    argument is ``[tag, argument]``, the argument through ``toCBOR`` (tags 2,
    17, 19, 20, 22, 25, 36) or ``LC.toEraCBOR @era`` (tags 6, 10, 15, 26, 28,
    30, 31, 35, 39); ``GetCommitteeMembersState`` is ``[27, cold, hot,
    statuses]``, the credential sets through ``toCBOR`` and the statuses
    through ``LC.toEraCBOR @era`` (S:774-779). Like Haskell's, it does not
    check the era of the Conway-only constructors, which Haskell cannot build
    outside ``ConwayEraGov``.
    """

    def head(tag: int) -> None:
        e.encode_list_len(2)
        e.encode_word8(tag)

    match query:
        case GetCBOR(inner):
            head(9)
            encode_shelley_query(e, inner, era)
        case GetLedgerPeerSnapshot(kind):
            head(34)
            e.encode_word8(_PEER_KIND_TAGS[kind])
        case GetNonMyopicMemberRewards(creds):
            head(2)
            _to_cbor_set(e, _enc_either_coin_credential, creds, _either_ord)
        case GetUTxOByAddress(addrs):
            head(6)
            _enc_addr_set(e, era, addrs)
        case GetFilteredDelegationsAndRewardAccounts(creds):
            head(10)
            _to_era_cbor_set(e, era, _enc_credential, creds, cred_ord)
        case GetUTxOByTxIn(txins):
            head(15)
            _to_era_cbor_set(e, era, _enc_tx_in, txins, None)
        case GetStakePoolParams(pools):
            head(17)
            _to_cbor_set(e, _enc_pool_key_hash, pools, _identity)
        case GetPoolState(pools):
            head(19)
            _to_cbor_maybe_pool_set(e, pools)
        case GetStakeSnapshots(pools):
            head(20)
            _to_cbor_maybe_pool_set(e, pools)
        case GetStakeDelegDeposits(creds):
            head(22)
            _to_cbor_set(e, _enc_credential, creds, cred_ord)
        case GetDRepState(creds):  # S:770-771
            head(25)
            _to_cbor_set(e, _enc_credential, creds, cred_ord)
        case GetDRepStakeDistr(dreps):  # S:772-773
            head(26)
            _to_era_cbor_set(e, era, _enc_drep, dreps, drep_key)
        case GetCommitteeMembersState(cold, hot, statuses):  # S:774-779
            e.encode_list_len(4)
            e.encode_word8(27)
            _to_cbor_set(e, _enc_credential, cold, cred_ord)
            _to_cbor_set(e, _enc_credential, hot, cred_ord)
            _to_era_cbor_set(e, era, _enc_member_status, statuses, int)
        case GetFilteredVoteDelegatees(creds):
            head(28)
            _to_era_cbor_set(e, era, _enc_credential, creds, cred_ord)
        case GetSPOStakeDistr(pools):
            head(30)
            _to_era_cbor_set(e, era, _enc_pool_key_hash, pools, None)
        case GetProposals(gids):  # S:786-787
            head(31)
            _to_era_cbor_set(e, era, _enc_gov_action_id, gids, _gov_action_id_ord)
        case QueryStakePoolDefaultVote(pool):
            head(35)
            _enc_pool_key_hash(e, pool)
        case GetPoolDistr2(pools):
            head(36)
            _to_cbor_maybe_pool_set(e, pools)
        case GetDRepDelegations(dreps):  # S:807-808
            head(39)
            _to_era_cbor_set(e, era, _enc_drep, dreps, drep_key)
        case _:
            tag = _NULLARY_TAGS.get(type(query))
            if tag is None:
                raise TypeError(f"not a Shelley BlockQuery: {query!r}")
            e.encode_list_len(1)
            e.encode_word8(tag)


def _has_conway_era_gov(era: CardanoEra) -> bool:
    """``getConwayEraGovDict`` is ``Just`` from Conway on (Shelley/Eras.hs:176-225)."""
    return era >= CardanoEra.CONWAY


def decode_shelley_query(d: Decoder, era: CardanoEra) -> ShelleyBlockQuery:
    """Read a query of the Shelley-based ``era``. Haskell: ``decodeShelleyQuery`` (S:810-889).

    ``decodeListLen`` then ``decodeWord8``, then a case on ``(len, tag)``:

    * an argument-free case returns its constructor (``requireCG`` first for
      23, 32 and 33);
    * ``(2, 9)`` decodes the wrapped query recursively (``GetCBOR``);
    * ``(1, 34)`` fails, telling the client to send a peer kind; ``(2, 34)``
      reads a ``Word8`` peer kind, 0 or 1, else fails ``invalid peer kind``;
    * a case with an argument reads it with ``fromCBOR`` (2, 17, 19, 20, 22,
      25, 36) or ``LC.fromEraCBOR @era`` (6, 10, 15, 26, 28, 30, 31, 35, 39),
      the Conway-only ones (25-28, 30, 31, 35, 39) after ``requireCG``;
    * ``(4, 27)`` reads, after ``requireCG``, the cold and the hot credential
      sets with ``fromCBOR`` and then the statuses with ``LC.fromEraCBOR @era``;
    * anything else fails ``invalid``.

    Every ``failmsg`` is ``fail`` with Haskell's text, ``"decodeShelleyQuery:
    <msg> (len, tag) = (<len>, <tag>)"`` (S:819-828); an argument decoder's own
    failure surfaces unchanged.
    """
    length = d.decode_list_len()
    tag = d.decode_word8()

    def failmsg(msg: str) -> None:
        d.fail(f"decodeShelleyQuery: {msg} (len, tag) = ({length}, {tag})")

    def require_cg() -> None:
        # requireCG (S:830-836)
        if not _has_conway_era_gov(era):
            failmsg("that query is not supported before Conway,")

    def plain(f: Callable[[Decoder], A]) -> A:
        return _at_version(d, _PLAIN, f)

    if length == 1 and tag in _NULLARY_BY_TAG:
        if tag in _CONWAY_GOV_NULLARY:
            require_cg()
        return _NULLARY_BY_TAG[tag]()
    match (length, tag):
        case (2, 2):  # S:841
            return GetNonMyopicMemberRewards(
                plain(lambda d: _from_cbor_set(d, _dec_either_coin_credential, _either_ord))
            )
        case (2, 6):  # S:843
            return GetUTxOByAddress(_from_era_cbor_set(d, era, _dec_addr))
        case (2, 9):  # S:846
            return GetCBOR(decode_shelley_query(d, era))
        case (2, 10):  # S:847
            return GetFilteredDelegationsAndRewardAccounts(
                _from_era_cbor_set(d, era, _dec_credential_era)
            )
        case (2, 15):  # S:852
            return GetUTxOByTxIn(_from_era_cbor_set(d, era, decode_tx_in))
        case (2, 17):  # S:854
            return GetStakePoolParams(plain(_from_cbor_pool_set))
        case (2, 19):  # S:856
            return GetPoolState(plain(_from_cbor_maybe_pool_set))
        case (2, 20):  # S:857
            return GetStakeSnapshots(plain(_from_cbor_maybe_pool_set))
        case (2, 22):  # S:858
            return GetStakeDelegDeposits(
                plain(lambda d: _from_cbor_set(d, _dec_credential_plain, cred_ord))
            )
        case (2, 25):  # S:861
            require_cg()
            return GetDRepState(plain(_from_cbor_credential_set))
        case (2, 26):  # S:862
            require_cg()
            return GetDRepStakeDistr(_from_era_cbor_set(d, era, dec_drep))
        case (4, 27):  # S:863-867
            require_cg()
            cold = plain(_from_cbor_credential_set)
            hot = plain(_from_cbor_credential_set)
            statuses = _from_era_cbor_set(d, era, _dec_member_status)
            return GetCommitteeMembersState(cold, hot, statuses)
        case (2, 28):  # S:868-869
            require_cg()
            return GetFilteredVoteDelegatees(_from_era_cbor_set(d, era, _dec_credential_era))
        case (2, 30):  # S:871
            require_cg()
            return GetSPOStakeDistr(_from_era_cbor_set(d, era, _dec_pool_key_hash))
        case (2, 31):  # S:872
            require_cg()
            return GetProposals(_from_era_cbor_set(d, era, dec_gov_action_id))
        case (1, 34):  # S:875-877
            failmsg(
                "GetLedgerPeerSnapshot takes a peer kind: send [34, 0] for all peers "
                "or [34, 1] for big peers,"
            )
        case (2, 34):  # S:878-883
            peer_kind = d.decode_word8()
            match peer_kind:
                case 0:
                    return GetLedgerPeerSnapshot(LedgerPeersKind.AllLedgerPeers)
                case 1:
                    return GetLedgerPeerSnapshot(LedgerPeersKind.BigLedgerPeers)
            failmsg(f"invalid peer kind {peer_kind}")
        case (2, 35):  # S:884
            require_cg()
            return QueryStakePoolDefaultVote(
                _at_version(d, _era_prot_ver_low(era), _dec_pool_key_hash)
            )
        case (2, 36):  # S:885
            return GetPoolDistr2(plain(_from_cbor_maybe_pool_set))
        case (2, 39):  # S:888
            require_cg()
            return GetDRepDelegations(_from_era_cbor_set(d, era, dec_drep))
    failmsg("invalid")
    raise AssertionError("unreachable")  # failmsg always raises


def block_query_is_supported_on_version(
    query: ShelleyBlockQuery, version: ShelleyNodeToClientVersion
) -> bool:
    """Haskell: ``blockQueryIsSupportedOnVersion`` of the Shelley block (S:476-513).

    Every constructor is ``const True`` at ``ShelleyNodeToClientVersion15``;
    ``GetCBOR q`` asks ``q``.
    """
    match query:
        case GetCBOR(inner):
            return block_query_is_supported_on_version(inner, version)
    return True


class ShelleyEncoderUnsupportedQuery(Exception):
    """A query the ``ShelleyNodeToClientVersion`` does not support was encoded.

    Haskell: ``ShelleyEncoderException.ShelleyEncoderUnsupportedQuery``
    (Shelley/Node/Serialisation.hs:238-246).
    """

    def __init__(self, query: ShelleyBlockQuery, version: ShelleyNodeToClientVersion) -> None:
        """Record the query and the version it was checked against."""
        super().__init__(query, version)
        self.query = query
        self.version = version


def encode_shelley_query_node_to_client_into(
    e: Encoder, query: ShelleyBlockQuery, version: ShelleyNodeToClientVersion, *, era: CardanoEra
) -> None:
    """``encodeNodeToClient`` of a Shelley ``SomeBlockQuery`` (Shelley/Node/Serialisation.hs:407-416).

    ``encodeShelleyQuery`` when ``blockQueryIsSupportedOnVersion``, else
    :class:`ShelleyEncoderUnsupportedQuery`. ``era`` is the block's era (the
    ``era`` index of ``ShelleyBlock proto era``), which ``LC.toEraCBOR`` needs.
    """
    if not block_query_is_supported_on_version(query, version):
        raise ShelleyEncoderUnsupportedQuery(query, version)
    encode_shelley_query(e, query, era)


def encode_shelley_query_node_to_client(
    query: ShelleyBlockQuery, version: ShelleyNodeToClientVersion, *, era: CardanoEra
) -> bytes:
    """The bytes of :func:`encode_shelley_query_node_to_client_into`."""
    e = Encoder(MIN_VERSION)
    encode_shelley_query_node_to_client_into(e, query, version, era=era)
    return e.result()
