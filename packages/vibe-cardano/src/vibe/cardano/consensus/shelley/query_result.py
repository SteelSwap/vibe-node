"""The Shelley-based ``BlockQuery`` *results*: ``encodeShelleyResult``/``decodeShelleyResult`` (m7.8.13a, b).

Haskell, ouroboros-consensus 88ae3dbc (cardano-node 11.2.4), ``S`` =
vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Query.hs:

* ``encodeShelleyResult`` (S:891-935) and ``decodeShelleyResult`` (S:937-981):
  one case per ``BlockQuery (ShelleyBlock proto era)`` constructor, in that
  order, here one ``match``;
* ``genesisConfigEnDecoding`` (S:983-999), with
  :mod:`vibe.cardano.consensus.shelley.legacy_shelley_genesis`;
* ``newtype NonMyopicMemberRewards`` (S:110-117), newtype-derived
  ``ToCBOR``/``FromCBOR``.

Part a ports the results the vendored goldens cover
(``Test.Consensus.Shelley.Examples``, ouroboros-consensus-cardano/src/unstable-shelley-testlib/Test/Consensus/Shelley/Examples.hs:137-191):

========================== ================================ =======================================
Query                      Result                           Codec (S)
========================== ================================ =======================================
``GetLedgerTip``           ``Point (ShelleyBlock proto era)`` ``encodePoint encode`` (:899, :945)
``GetEpochNo``             ``EpochNo``                      ``toCBOR``: ``Word64`` (:900, :946)
``GetNonMyopicMemberRewards`` ``NonMyopicMemberRewards``    ``toCBOR``: plain ``Map`` (:901, :947)
``GetCurrentPParams``      ``PParams era``                  ``toCBOR = toEraCBOR @era`` (:902, :948)
``GetGenesisConfig``       ``CompactGenesis``               ``genesisConfigEnDecoding v`` (:908, :954)
``GetLedgerPeerSnapshot``  ``LedgerPeerSnapshot kind``      ``encodeLedgerPeerSnapshot`` (:930, :976)
``GetStakeDistribution2``  ``PoolDistr``                    ``LC.toEraCBOR @era`` (:933, :979)
``GetMaxMajorProtocolVersion`` ``MaxMajorProtVer``          ``toCBOR``: ``Word32`` version (:934, :980)
========================== ================================ =======================================

Part b (m7.8.13b) ports the other 29 constructors, so the codec is total over
the GADT as Haskell's is. Every result is one of three encoders:

* ``LC.toEraCBOR @era`` / ``LC.fromEraCBOR @era`` (and the ledger ``toCBOR``s
  that are ``toEraCBOR @era``): the ledger codec at the era's ``eraProtVerLow``
  (:func:`_era_enc`). The leaves are the ledger's own:
  ``ledger.api.query_codec`` (the cardano-ledger-api result records and maps,
  checked against the 24 ``ledger-api`` CBOR goldens), ``enc_utxo_cbor`` and the
  ``EpochState``/``NewEpochState`` codecs of ``ledger.eras.shelley.ledger_state_codec``,
  ``RewardProvenance`` (``ledger.eras.shelley.reward_provenance``) and
  ``RewardParams``/``RewardInfoPool`` (``ledger.eras.shelley.api.wallet``);
* plain ``toCBOR``/``fromCBOR`` at version 0: ``GetStakePools``' ``Set``
  (cardano-binary ``encodeSetSkel``, tag 258);
* ``Serialise``: ``GetCBOR``'s ``Serialised`` (tag 24 and the wrapped result's
  bytes, never decoded further) and ``DebugChainDepState``'s ``PraosState``
  (Babbage, Conway) or ``TPraosState`` (Shelley to Alonzo).

``blockQueryIsSupportedOnVersion`` is ``const True`` for every constructor
(S:474-513) and ``ShelleyNodeToClientVersion15`` is the only version
(Shelley/Ledger/NetworkProtocolVersion.hs:16-38), so no result is version-gated;
only ``genesisConfigEnDecoding`` matches on the version. The ten Conway-only
constructors (``CG.ConwayEraGov era``: ``GetConstitution``, ``GetDRepState``,
``GetDRepStakeDistr``, ``GetCommitteeMembersState``, ``GetFilteredVoteDelegatees``,
``GetSPOStakeDistr``, ``GetProposals``, ``GetRatifyState``,
``QueryStakePoolDefaultVote``, ``GetDRepDelegations``) cannot exist before
Conway in Haskell; here they raise ``TypeError`` for an earlier ``era``
(:func:`_conway_gov`). A value outside the union is ``TypeError`` too.

``era`` plays the role of Haskell's ``era`` type index: it picks
``eraProtVerLow`` for ``toEraCBOR``/``fromEraCBOR`` (Shelley 2, Allegra 3, Mary
4, Alonzo 5, Babbage 7, Conway 9) and the ``PParams`` record. A plain
``toCBOR``/``fromCBOR`` result runs at version 0, cborg's own codec, with any
ledger ``EncCBOR`` under it at ``shelleyProtVer`` (the credential of
``ToCBOR (Credential kr)``, Credential.hs:346-351).

The result values: a :data:`~vibe.cardano.network.block.PointOrOrigin` with
a 32-byte hash, an ``int`` epoch, :class:`NonMyopicMemberRewards`, the era's
``PParams`` record, a :class:`~.legacy_shelley_genesis.CompactGenesis`, a
:data:`~vibe.cardano.network.peer_selection.ledger_peers.type.LedgerPeerSnapshot`,
a :class:`~vibe.cardano.ledger.core.state.pool_distr.PoolDistr` and a
:class:`~vibe.cardano.consensus.protocol.praos_common.MaxMajorProtVer`; from
part b a :class:`~vibe.cardano.ledger.core.state.utxo.UTxO` of compact outputs,
the era's ``EpochState``/``NewEpochState``, ``bytes`` for ``Serialised``, the
protocol's chain-dependent state, a ``frozenset`` of 28-byte pool ids,
``tuple`` pairs, ``Mapping``s, ``None``/``PParams`` for a ``Maybe``, and the
ledger records (``QueryPoolStateResult``, ``StakeSnapshots``,
``QueryResultPoolDistr``, ``CommitteeMembersState``, ``ChainAccountState``, the
gov state, ``Constitution``, ``RatifyState``, ``DefaultVote``,
``RewardProvenance``, ``RewardParams``/``RewardInfoPool``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, TypeVar

from vibe.cardano.binary.decoder import (
    decode_map,
    decode_maybe,
    decode_record_named,
    decode_version,
)
from vibe.cardano.binary.decoding import (
    MIN_VERSION,
    Decoder,
    DecoderErrorCanonicityViolation,
)
from vibe.cardano.binary.encoder import Encoder, encode_map, encode_maybe
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, era_name
from vibe.cardano.consensus.protocol.praos import (
    PraosState,
    decode_praos_state_cbor,
    encode_praos_state,
)
from vibe.cardano.consensus.protocol.praos_common import MaxMajorProtVer
from vibe.cardano.consensus.protocol.tpraos_state import (
    TPraosState,
    decode_tpraos_state_cbor,
    encode_tpraos_state_into,
)
from vibe.cardano.consensus.shelley.legacy_shelley_genesis import (
    CompactGenesis,
    decode_shelley_genesis_no_extra_config,
    encode_shelley_genesis_no_extra_config,
)
from vibe.cardano.consensus.shelley.network_protocol_version import ShelleyNodeToClientVersion
from vibe.cardano.consensus.shelley.query import (
    DebugChainDepState,
    DebugEpochState,
    DebugNewEpochState,
    GetAccountState,
    GetCBOR,
    GetCommitteeMembersState,
    GetConstitution,
    GetCurrentPParams,
    GetDRepDelegations,
    GetDRepStakeDistr,
    GetDRepState,
    GetEpochNo,
    GetFilteredDelegationsAndRewardAccounts,
    GetFilteredVoteDelegatees,
    GetFuturePParams,
    GetGenesisConfig,
    GetGovState,
    GetLedgerPeerSnapshot,
    GetLedgerTip,
    GetMaxMajorProtocolVersion,
    GetNonMyopicMemberRewards,
    GetPoolDistr2,
    GetPoolState,
    GetProposals,
    GetRatifyState,
    GetRewardInfoPools,
    GetRewardProvenance,
    GetSPOStakeDistr,
    GetStakeDelegDeposits,
    GetStakeDistribution2,
    GetStakePoolParams,
    GetStakePools,
    GetStakeSnapshots,
    GetUTxOByAddress,
    GetUTxOByTxIn,
    GetUTxOWhole,
    PoolKeyHash,
    QueryStakePoolDefaultVote,
    ShelleyBlockQuery,
    _dec_either_coin_credential,
    _dec_pool_key_hash,
    _either_ord,
    _enc_either_coin_credential,
    _enc_pool_key_hash,
    _era_prot_ver_low,
    _from_cbor_set,
    _to_cbor_set,
)
from vibe.cardano.core_types import Credential
from vibe.cardano.ledger.api.query_codec import (
    dec_accounts_deposits,
    dec_committee_members_state,
    dec_constitution,
    dec_default_vote,
    dec_drep_delegatees,
    dec_drep_delegations,
    dec_drep_stake_distr,
    dec_drep_state_map,
    dec_gov_state,
    dec_pool_parameters,
    dec_proposals,
    dec_query_pool_state_result,
    dec_query_result_pool_distr,
    dec_ratify_state,
    dec_spo_stake_distr,
    dec_stake_pool_delegs_and_rewards,
    dec_stake_snapshots,
    enc_accounts_deposits,
    enc_committee_members_state,
    enc_constitution,
    enc_default_vote,
    enc_drep_delegatees,
    enc_drep_delegations,
    enc_drep_stake_distr,
    enc_drep_state_map,
    enc_gov_state,
    enc_pool_parameters,
    enc_proposals,
    enc_query_pool_state_result,
    enc_query_result_pool_distr,
    enc_ratify_state,
    enc_spo_stake_distr,
    enc_stake_pool_delegs_and_rewards,
    enc_stake_snapshots,
)
from vibe.cardano.ledger.api.state_query import (
    CommitteeMembersState,
    QueryPoolStateResult,
    QueryResultPoolDistr,
    StakeSnapshots,
)
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.state.chain_account import ChainAccountState
from vibe.cardano.ledger.core.state.pool_distr import PoolDistr
from vibe.cardano.ledger.core.state.utxo import UTxO
from vibe.cardano.ledger.core.state_codec import (
    dec_chain_account_state,
    dec_key_hash,
    dec_pool_distr,
    enc_bytes,
    enc_chain_account_state,
    enc_pool_distr,
)
from vibe.cardano.ledger.eras.conway.governance.enact import RatifyState
from vibe.cardano.ledger.eras.conway.governance.procedures import Constitution
from vibe.cardano.ledger.eras.conway.governance.state import DefaultVote
from vibe.cardano.ledger.eras.shelley.api.wallet import (
    RewardInfoPool,
    RewardParams,
    dec_reward_info_pool,
    dec_reward_params,
    enc_reward_info_pool,
    enc_reward_params,
)
from vibe.cardano.ledger.eras.shelley.governance import ShelleyGovState, dec_shelley_gov_state
from vibe.cardano.ledger.eras.shelley.ledger_state import EpochState, NewEpochState
from vibe.cardano.ledger.eras.shelley.ledger_state_codec import (
    ERA_CODECS,
    dec_epoch_state,
    dec_new_epoch_state,
    dec_utxo_mempack,
    enc_epoch_state,
    enc_new_epoch_state,
    enc_utxo_cbor,
)
from vibe.cardano.ledger.eras.shelley.reward_provenance import (
    RewardProvenance,
    dec_reward_provenance,
    enc_reward_provenance,
)
from vibe.cardano.network.block import ORIGIN, Origin, Point, PointOrOrigin, encode_point
from vibe.cardano.network.peer_selection.ledger_peers.type import (
    LedgerAllPeerSnapshotV23,
    LedgerBigPeerSnapshotV23,
    decode_ledger_peer_snapshot,
    encode_ledger_peer_snapshot,
)

__all__ = [
    "NonMyopicMemberRewards",
    "decode_shelley_result",
    "encode_shelley_result",
    "encode_shelley_result_into",
]

A = TypeVar("A")
K = TypeVar("K")
V = TypeVar("V")

_SHELLEY_HASH_SIZE = 32
"""``ShelleyHash = Hash HASH EraIndependentBlockHeader``: Blake2b-256 (Shelley/Protocol/Abstract.hs:74-86)."""


@dataclass(frozen=True, slots=True)
class NonMyopicMemberRewards:
    """``newtype NonMyopicMemberRewards`` (S:110-117).

    ``Map (Either Coin (Credential Staking)) (Map (KeyHash StakePool) Coin)``:
    a ``Coin`` key is a ``Left`` (an amount of stake), a credential a
    ``Right``; the inner keys are the pools' 28-byte key hashes.
    """

    un_non_myopic_member_rewards: Mapping[Coin | Credential, Mapping[PoolKeyHash, Coin]]


def _check(result: object, kind: type | tuple[type, ...], query: ShelleyBlockQuery) -> None:
    if not isinstance(result, kind):
        raise TypeError(f"{type(query).__name__} result must be {kind}: {result!r}")


# ---------------------------------------------------------------------------
# cardano-binary Map (decodeMapSkel / encodeMapSkel)
# ---------------------------------------------------------------------------


def _to_cbor_map(
    e: Encoder,
    m: Mapping[K, V],
    enc_k: Callable[[Encoder, K], None],
    enc_v: Callable[[Encoder, V], None],
    key: Callable[[K], Any],
) -> None:
    """cardano-binary ``toCBOR (Map k v) = encodeMapSkel``: a definite map, keys ascending by ``Ord``.

    vendor/cardano-base/cardano-binary/src/Cardano/Binary/ToCBOR.hs:751-777.
    """
    items = sorted(m.items(), key=lambda kv: key(kv[0]))
    e.encode_map_len(len(items))
    for k, v in items:
        enc_k(e, k)
        enc_v(e, v)


def _from_cbor_map(
    d: Decoder,
    dec_k: Callable[[Decoder], K],
    dec_v: Callable[[Decoder], V],
    key: Callable[[K], Any],
) -> dict[K, V]:
    """cardano-binary ``fromCBOR (Map k v) = decodeMapSkel M.fromDistinctAscList`` (FromCBOR.hs:503-538).

    cborg's ``decodeMapLen`` (definite only), then each entry, key and value,
    before the key is compared: every key strictly above the one before in
    ``Ord`` (``key``), else ``DecoderErrorCanonicityViolation "Map"``.
    """
    n = d.decode_map_len()
    out: dict[K, V] = {}
    previous: Any = None
    for i in range(n):
        k = dec_k(d)
        v = dec_v(d)
        ordinal = key(k)
        if i and not ordinal > previous:
            raise DecoderErrorCanonicityViolation("Map")
        previous = ordinal
        out[k] = v
    return out


def _identity(x: A) -> A:
    return x


def _enc_coin(e: Encoder, c: Coin) -> None:
    """``ToCBOR Coin``: newtype-derived ``encodeInteger`` (Coin.hs:106)."""
    c.enc_cbor(e)


def _enc_pool_rewards(e: Encoder, m: Mapping[PoolKeyHash, Coin]) -> None:
    _to_cbor_map(e, m, lambda e, h: e.encode_bytes(h), _enc_coin, _identity)


def _dec_pool_rewards(d: Decoder) -> dict[PoolKeyHash, Coin]:
    # FromCBOR Coin = Coin . toInteger <$> decodeWord64 (Coin.hs:108-109).
    return _from_cbor_map(d, _dec_pool_key_hash, Coin.decode, _identity)


def _encode_non_myopic(e: Encoder, r: NonMyopicMemberRewards) -> None:
    _to_cbor_map(
        e,
        r.un_non_myopic_member_rewards,
        _enc_either_coin_credential,
        _enc_pool_rewards,
        _either_ord,
    )


def _decode_non_myopic(d: Decoder) -> NonMyopicMemberRewards:
    return NonMyopicMemberRewards(
        _from_cbor_map(d, _dec_either_coin_credential, _dec_pool_rewards, _either_ord)
    )


# ---------------------------------------------------------------------------
# The leaves
# ---------------------------------------------------------------------------


def _decode_ledger_tip(d: Decoder) -> PointOrOrigin:
    """``decodePoint decode`` (ouroboros-network Block.hs:417-427) over ``ShelleyHash``.

    ``decodeListLen``: 0 is genesis, 2 is a ``Word64`` slot and the hash,
    anything else ``decodePoint: invalid tag``. ``decode :: ShelleyHash`` is
    ``fromCBOR`` of a ``Hash``: exactly 32 bytes (Shelley/Protocol/Abstract.hs:81-86).
    """
    n = d.decode_list_len()
    if n == 0:
        return ORIGIN
    if n == 2:
        slot = d.decode_word64()
        return Point(slot=slot, hash=d.decode_fixed_sized(_SHELLEY_HASH_SIZE))
    d.fail("decodePoint: invalid tag")


def _encode_ledger_tip(e: Encoder, point: PointOrOrigin) -> None:
    """``encodePoint encode`` (Block.hs:408-415): ``[]`` or ``[slot, hash]``."""
    if isinstance(point, Point) and len(point.hash) != _SHELLEY_HASH_SIZE:
        raise ValueError(f"GetLedgerTip: a ShelleyHash is 32 bytes, got {len(point.hash)}")
    e.encode_pre_encoded(encode_point(point))


def _pparams_type(era: CardanoEra) -> type:
    """The era's ``PParams era`` record (``ERA_GOV``; Conway's own record)."""
    if era == CardanoEra.CONWAY:
        from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams

        return ConwayPParams
    from vibe.cardano.ledger.eras.shelley.governance import ERA_GOV

    return ERA_GOV[era_name(era)].pparams


def _encode_pool_distr(e: Encoder, era: CardanoEra, p: PoolDistr) -> None:
    """``LC.toEraCBOR @era`` of the ``PoolDistr`` (S:933): ``encCBOR`` at ``eraProtVerLow``.

    The pool's relative stake is a ``Rational``: untagged below version 9,
    tag 30 from 9 (``encodeRational``).
    """
    out = Encoder(_era_prot_ver_low(era))
    enc_pool_distr(out, p)
    e.encode_pre_encoded(out.result())


def _version_15(version: ShelleyNodeToClientVersion) -> None:
    """``genesisConfigEnDecoding ShelleyNodeToClientVersion15`` is its only equation (S:996)."""
    if version is not ShelleyNodeToClientVersion.ShelleyNodeToClientVersion15:
        raise TypeError(f"not a ShelleyNodeToClientVersion: {version!r}")


# ---------------------------------------------------------------------------
# The m7.8.13b leaves: era-CBOR results and the plain-CBOR ones
# ---------------------------------------------------------------------------


def _era_enc(
    e: Encoder, era: CardanoEra, leaf: Callable[[Encoder, Any], None], value: object
) -> None:
    """``LC.toEraCBOR @era``: the ledger ``encCBOR`` of ``value`` at ``eraProtVerLow``.

    ``toEraCBOR = toPlainEncoding (eraProtVerLow @era) . encCBOR``
    (libs/cardano-ledger-core/src/Cardano/Ledger/Core/Era.hs:259-260). A ledger
    ``ToCBOR`` that is ``toEraCBOR @era`` (``UTxO``, ``EpochState``,
    ``NewEpochState``, ``Constitution``, the gov states) is the same bytes.
    """
    out = Encoder(_era_prot_ver_low(era))
    leaf(out, value)
    e.encode_pre_encoded(out.result())


def _conway_gov(era: CardanoEra, query: ShelleyBlockQuery) -> None:
    """The ``CG.ConwayEraGov era`` constraint of a Conway-only constructor (S:227-331).

    Haskell cannot build the query before Conway (``getConwayEraGovDict`` is
    ``Nothing``, Shelley/Eras.hs:176-225), so there is no pre-Conway result to
    encode or decode: a programming error here.
    """
    if era < CardanoEra.CONWAY:
        raise TypeError(f"{type(query).__name__} is Conway-only, not a {era_name(era)} query")


def _praos(era: CardanoEra) -> bool:
    """``ChainDepState proto``: ``Praos`` from Babbage, ``TPraos`` before.

    ``CardanoShelleyEras``: Shelley to Alonzo are ``ShelleyBlock (TPraos c)``,
    Babbage and Conway ``ShelleyBlock (Praos c)``
    (ouroboros-consensus-cardano src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Block.hs).
    """
    return era >= CardanoEra.BABBAGE


def _tx_out_era(era: CardanoEra) -> Any:
    return ERA_CODECS[era].tx_out_era


def _encode_serialised(e: Encoder, payload: bytes) -> None:
    """``encode (Serialised bs) = encodeTag 24 <> encodeBytes bs``.

    ouroboros-network api/lib/Ouroboros/Network/Block.hs:495-499.
    """
    e.encode_tag(24)
    e.encode_bytes(payload)


def _decode_serialised(d: Decoder) -> bytes:
    """``decode @(Serialised a)`` (Block.hs:501-504): ``decodeTag``, 24 or fail, ``decodeBytes``.

    The payload stays bytes: ``Serialised result`` is what ``GetCBOR`` returns.
    """
    if d.decode_tag() != 24:
        d.fail("expected tag 24 (CBOR-in-CBOR)")
    return d.decode_bytes()


def _enc_reward_info_pools(
    e: Encoder, r: tuple[RewardParams, Mapping[PoolKeyHash, RewardInfoPool]]
) -> None:
    """``encCBOR (RewardParams, Map (KeyHash StakePool) RewardInfoPool)``: ``[params, map]``."""
    params, pools = r
    e.encode_list_len(2)
    enc_reward_params(e, params)
    encode_map(e, enc_bytes, enc_reward_info_pool, pools)


def _decode_tuple(d: Decoder, n: int, body: Callable[[Decoder], A]) -> A:
    """``decodeTuple n body`` (DecCBOR.hs:297-303).

    From version 12, ``decodeRecordNamed "Tuple" (const n) body`` (a definite or an
    indefinite array); below it, ``decodeListLenOf n *> body``: a definite array of
    exactly ``n`` only, so an indefinite one is refused.
    """
    if d.version >= 12:
        return decode_record_named(d, "Tuple", lambda _r: n, body)  # type: ignore[arg-type]
    d.decode_list_len_of(n)
    return body(d)


def _dec_reward_info_pools(d: Decoder) -> tuple[RewardParams, dict[PoolKeyHash, RewardInfoPool]]:
    """``decCBOR (a, b)``: ``decodeTuple 2`` (DecCBOR.hs:305-309)."""

    def body(d: Decoder) -> tuple[RewardParams, dict[PoolKeyHash, RewardInfoPool]]:
        params = dec_reward_params(d)  # type: ignore[arg-type]
        return params, decode_map(d, dec_key_hash, dec_reward_info_pool)  # type: ignore[arg-type]

    return _decode_tuple(d, 2, body)


def _enc_gov_state(era: CardanoEra) -> Callable[[Encoder, Any], None]:
    """``toCBOR (GovState era)``: ``ConwayGovState`` from Conway, ``ShelleyGovState`` before.

    Both are ``toEraCBOR @era`` (Conway/Governance.hs:375-376, Shelley/Governance.hs:167-169).
    """
    if era >= CardanoEra.CONWAY:
        return enc_gov_state
    return lambda e, g: e.encode_pre_encoded(g.to_cbor(e.version))


def _gov_state_type(era: CardanoEra) -> type:
    if era >= CardanoEra.CONWAY:
        from vibe.cardano.ledger.eras.conway.governance.state import ConwayGovState

        return ConwayGovState
    return ShelleyGovState


def _chain_dep_state_type(era: CardanoEra) -> type:
    return PraosState if _praos(era) else TPraosState


# ---------------------------------------------------------------------------
# encodeShelleyResult / decodeShelleyResult (S:891-981)
# ---------------------------------------------------------------------------


def encode_shelley_result_into(
    e: Encoder,
    version: ShelleyNodeToClientVersion,
    era: CardanoEra,
    query: ShelleyBlockQuery,
    result: object,
) -> None:
    """``encodeShelleyResult v query result`` of the Shelley-based ``era`` (S:891-935).

    Raises ``TypeError`` for a result of the wrong type, a Conway-only query in
    an earlier era, or a non-Shelley query.
    """

    def plain(f: Callable[[Encoder], None]) -> None:
        e.enforce_encoding_version(MIN_VERSION, f)

    def era_cbor(leaf: Callable[[Encoder, Any], None]) -> None:
        _era_enc(e, era, leaf, result)

    match query:
        case GetLedgerTip():
            _check(result, (Point, Origin), query)
            plain(lambda e: _encode_ledger_tip(e, result))  # type: ignore[arg-type]
        case GetEpochNo():
            _check(result, int, query)
            plain(lambda e: e.encode_word64(result))  # type: ignore[arg-type]
        case GetNonMyopicMemberRewards():
            _check(result, NonMyopicMemberRewards, query)
            plain(lambda e: _encode_non_myopic(e, result))  # type: ignore[arg-type]
        case GetCurrentPParams():
            _check(result, _pparams_type(era), query)
            e.enforce_encoding_version(_era_prot_ver_low(era), result.enc_cbor)  # type: ignore[attr-defined]
        case GetUTxOByAddress() | GetUTxOWhole() | GetUTxOByTxIn():
            # toCBOR (UTxO era) = toEraCBOR @era (S:903-904, 912; UTxO.hs:95-96).
            _check(result, UTxO, query)
            era_cbor(lambda e, u: enc_utxo_cbor(e, u, _tx_out_era(era)))
        case DebugEpochState():
            _check(result, EpochState, query)
            era_cbor(lambda e, s: enc_epoch_state(e, s, ERA_CODECS[era]))
        case GetCBOR():
            # encode @(Serialised result): the wrapped result's bytes in tag 24 (S:906).
            _check(result, bytes, query)
            plain(lambda e: _encode_serialised(e, result))  # type: ignore[arg-type]
        case GetFilteredDelegationsAndRewardAccounts():
            _check(result, tuple, query)
            era_cbor(enc_stake_pool_delegs_and_rewards)
        case GetGenesisConfig():
            _version_15(version)
            _check(result, CompactGenesis, query)
            encode_shelley_genesis_no_extra_config(e, result)  # type: ignore[arg-type]
        case DebugNewEpochState():
            _check(result, NewEpochState, query)
            era_cbor(lambda e, s: enc_new_epoch_state(e, s, ERA_CODECS[era]))
        case DebugChainDepState():
            # encode @(ChainDepState proto): Serialise PraosState / TPraosState (S:910).
            _check(result, _chain_dep_state_type(era), query)
            if _praos(era):
                plain(lambda e: e.encode_pre_encoded(encode_praos_state(result)))  # type: ignore[arg-type]
            else:
                plain(lambda e: encode_tpraos_state_into(e, result))  # type: ignore[arg-type]
        case GetRewardProvenance():
            _check(result, RewardProvenance, query)
            era_cbor(enc_reward_provenance)
        case GetStakePools():
            # toCBOR (Set (KeyHash StakePool)): cardano-binary encodeSetSkel (S:913).
            _check(result, (set, frozenset), query)
            plain(lambda e: _to_cbor_set(e, _enc_pool_key_hash, result, bytes))  # type: ignore[arg-type]
        case GetStakePoolParams():
            _check(result, Mapping, query)
            era_cbor(enc_pool_parameters)
        case GetRewardInfoPools():
            _check(result, tuple, query)
            era_cbor(_enc_reward_info_pools)
        case GetPoolState():
            _check(result, QueryPoolStateResult, query)
            era_cbor(enc_query_pool_state_result)
        case GetStakeSnapshots():
            _check(result, StakeSnapshots, query)
            era_cbor(enc_stake_snapshots)
        case GetStakeDelegDeposits():
            _check(result, Mapping, query)
            era_cbor(enc_accounts_deposits)
        case GetConstitution():
            _conway_gov(era, query)
            _check(result, Constitution, query)
            era_cbor(enc_constitution)
        case GetGovState():
            _check(result, _gov_state_type(era), query)
            era_cbor(_enc_gov_state(era))
        case GetDRepState():
            _conway_gov(era, query)
            _check(result, Mapping, query)
            era_cbor(enc_drep_state_map)
        case GetDRepStakeDistr():
            _conway_gov(era, query)
            _check(result, Mapping, query)
            era_cbor(enc_drep_stake_distr)
        case GetCommitteeMembersState():
            _conway_gov(era, query)
            _check(result, CommitteeMembersState, query)
            era_cbor(enc_committee_members_state)
        case GetFilteredVoteDelegatees():
            _conway_gov(era, query)
            _check(result, Mapping, query)
            era_cbor(enc_drep_delegatees)
        case GetAccountState():
            _check(result, ChainAccountState, query)
            era_cbor(enc_chain_account_state)
        case GetSPOStakeDistr():
            _conway_gov(era, query)
            _check(result, Mapping, query)
            era_cbor(enc_spo_stake_distr)
        case GetProposals():
            _conway_gov(era, query)
            _check(result, (list, tuple), query)
            era_cbor(enc_proposals)
        case GetRatifyState():
            _conway_gov(era, query)
            _check(result, RatifyState, query)
            era_cbor(enc_ratify_state)
        case GetFuturePParams():
            # encCBOR (Maybe (PParams era)) = encodeMaybe: [] / [pp] (EncCBOR.hs:312-313).
            if result is not None:
                _check(result, _pparams_type(era), query)
            e.enforce_encoding_version(
                _era_prot_ver_low(era),
                lambda e: encode_maybe(e, lambda e, pp: pp.enc_cbor(e), result),
            )
        case GetLedgerPeerSnapshot():
            _check(result, (LedgerBigPeerSnapshotV23, LedgerAllPeerSnapshotV23), query)
            plain(lambda e: encode_ledger_peer_snapshot(e, result))  # type: ignore[arg-type]
        case QueryStakePoolDefaultVote():
            _conway_gov(era, query)
            _check(result, DefaultVote, query)
            era_cbor(enc_default_vote)
        case GetPoolDistr2():
            _check(result, QueryResultPoolDistr, query)
            era_cbor(enc_query_result_pool_distr)
        case GetStakeDistribution2():
            _check(result, PoolDistr, query)
            _encode_pool_distr(e, era, result)  # type: ignore[arg-type]
        case GetMaxMajorProtocolVersion():
            _check(result, MaxMajorProtVer, query)
            # newtype-derived ToCBOR of Version: encodeWord32 (Version.hs:55-56).
            plain(lambda e: e.encode_word32(result.get_max_major_prot_ver))  # type: ignore[attr-defined]
        case GetDRepDelegations():
            _conway_gov(era, query)
            _check(result, Mapping, query)
            era_cbor(enc_drep_delegations)
        case _:
            raise TypeError(f"not a Shelley BlockQuery: {query!r}")


def encode_shelley_result(
    version: ShelleyNodeToClientVersion,
    era: CardanoEra,
    query: ShelleyBlockQuery,
    result: object,
) -> bytes:
    """The bytes of :func:`encode_shelley_result_into`."""
    e = Encoder(MIN_VERSION)
    encode_shelley_result_into(e, version, era, query, result)
    return e.result()


def decode_shelley_result(
    d: Decoder,
    version: ShelleyNodeToClientVersion,
    era: CardanoEra,
    query: ShelleyBlockQuery,
) -> object:
    """``decodeShelleyResult v query`` of the Shelley-based ``era`` (S:937-981).

    The decoder each constructor's result type picks: ``fromCBOR`` at version
    0, ``LC.fromEraCBOR @era`` at ``eraProtVerLow``, or the result's own
    ``Serialise`` decoder. A Conway-only query in an earlier era, or a
    non-Shelley query, raises ``TypeError`` before reading.
    """

    def plain(f: Callable[[Decoder], A]) -> A:
        return d.enforce_decoder_version(MIN_VERSION, f)  # type: ignore[attr-defined, no-any-return]

    def era_cbor(f: Callable[[Decoder], A]) -> A:
        return d.enforce_decoder_version(_era_prot_ver_low(era), f)  # type: ignore[attr-defined, no-any-return]

    match query:
        case GetLedgerTip():
            return plain(_decode_ledger_tip)
        case GetEpochNo():
            return plain(lambda d: d.decode_word64())
        case GetNonMyopicMemberRewards():
            return plain(_decode_non_myopic)
        case GetCurrentPParams():
            # fromCBOR = fromEraCBOR @era (libs/cardano-ledger-core Core/PParams.hs:224-225).
            return era_cbor(_pparams_type(era).decode)  # type: ignore[attr-defined]
        case GetUTxOByAddress() | GetUTxOWhole() | GetUTxOByTxIn():
            # fromCBOR (UTxO era) = fromEraCBOR @era: decodeMap of DecShareCBOR TxOut
            # (UTxO.hs:97-101, 114-128): MemPack bytes or the era's CBOR TxOut.
            tx_out_era = _tx_out_era(era)
            return era_cbor(lambda d: dec_utxo_mempack(d, tx_out_era))  # type: ignore[arg-type]
        case DebugEpochState():
            return era_cbor(lambda d: dec_epoch_state(d, ERA_CODECS[era]))  # type: ignore[arg-type]
        case GetCBOR():
            return plain(_decode_serialised)
        case GetFilteredDelegationsAndRewardAccounts():
            return era_cbor(dec_stake_pool_delegs_and_rewards)  # type: ignore[arg-type]
        case GetGenesisConfig():
            _version_15(version)
            return decode_shelley_genesis_no_extra_config(d)
        case DebugNewEpochState():
            return era_cbor(lambda d: dec_new_epoch_state(d, ERA_CODECS[era]))  # type: ignore[arg-type]
        case DebugChainDepState():
            return plain(decode_praos_state_cbor if _praos(era) else decode_tpraos_state_cbor)
        case GetRewardProvenance():
            return era_cbor(dec_reward_provenance)  # type: ignore[arg-type]
        case GetStakePools():
            return plain(lambda d: _from_cbor_set(d, _dec_pool_key_hash, bytes))
        case GetStakePoolParams():
            return era_cbor(dec_pool_parameters)  # type: ignore[arg-type]
        case GetRewardInfoPools():
            return era_cbor(_dec_reward_info_pools)
        case GetPoolState():
            return era_cbor(dec_query_pool_state_result)  # type: ignore[arg-type]
        case GetStakeSnapshots():
            return era_cbor(dec_stake_snapshots)  # type: ignore[arg-type]
        case GetStakeDelegDeposits():
            return era_cbor(dec_accounts_deposits)  # type: ignore[arg-type]
        case GetConstitution():
            _conway_gov(era, query)
            return era_cbor(dec_constitution)  # type: ignore[arg-type]
        case GetGovState():
            if era >= CardanoEra.CONWAY:
                return era_cbor(dec_gov_state)  # type: ignore[arg-type]
            return era_cbor(lambda d: dec_shelley_gov_state(d, era_name(era)))
        case GetDRepState():
            _conway_gov(era, query)
            return era_cbor(dec_drep_state_map)  # type: ignore[arg-type]
        case GetDRepStakeDistr():
            _conway_gov(era, query)
            return era_cbor(dec_drep_stake_distr)  # type: ignore[arg-type]
        case GetCommitteeMembersState():
            _conway_gov(era, query)
            return era_cbor(dec_committee_members_state)  # type: ignore[arg-type]
        case GetFilteredVoteDelegatees():
            _conway_gov(era, query)
            return era_cbor(dec_drep_delegatees)  # type: ignore[arg-type]
        case GetAccountState():
            return era_cbor(dec_chain_account_state)  # type: ignore[arg-type]
        case GetSPOStakeDistr():
            _conway_gov(era, query)
            return era_cbor(dec_spo_stake_distr)  # type: ignore[arg-type]
        case GetProposals():
            _conway_gov(era, query)
            return era_cbor(dec_proposals)  # type: ignore[arg-type]
        case GetRatifyState():
            _conway_gov(era, query)
            return era_cbor(dec_ratify_state)  # type: ignore[arg-type]
        case GetFuturePParams():
            # decCBOR (Maybe a) = decodeMaybe (DecCBOR.hs).
            pparams = _pparams_type(era)
            return era_cbor(lambda d: decode_maybe(d, pparams.decode))  # type: ignore[attr-defined]
        case GetLedgerPeerSnapshot(kind):
            return plain(lambda d: decode_ledger_peer_snapshot(d, kind))
        case QueryStakePoolDefaultVote():
            _conway_gov(era, query)
            return era_cbor(dec_default_vote)  # type: ignore[arg-type]
        case GetPoolDistr2():
            return era_cbor(dec_query_result_pool_distr)  # type: ignore[arg-type]
        case GetStakeDistribution2():
            return era_cbor(lambda d: dec_pool_distr(d))  # type: ignore[arg-type]
        case GetMaxMajorProtocolVersion():
            # fromCBOR @Version = fromCBOR >>= mkVersion32 (Version.hs:82-84).
            return MaxMajorProtVer(plain(decode_version))
        case GetDRepDelegations():
            _conway_gov(era, query)
            return era_cbor(dec_drep_delegations)  # type: ignore[arg-type]
    raise TypeError(f"not a Shelley BlockQuery: {query!r}")
