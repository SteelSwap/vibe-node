"""The Shelley-based ``BlockQuery`` *results*: ``encodeShelleyResult``/``decodeShelleyResult`` (m7.8.13a).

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

Every other constructor raises ``NotImplementedError`` naming a later m7.8.13
part (:func:`_later`), on both sides, before any byte is read or written.
The five part-c constructors (m7.8.6c: ``GetDRepState``, ``GetDRepStakeDistr``,
``GetCommitteeMembersState``, ``GetProposals``, ``GetDRepDelegations``,
S:921-923, 927, 935 and S:967-969, 973, 981) get the same error through the
fallback (:func:`_no_case`): any member of the ``ShelleyBlockQuery`` union
without its own case is a later part's, so the codec stays total over the
union whichever of m7.8.6c and this part reaches main first. Only a value
outside the union is ``TypeError``.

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
:class:`~vibe.cardano.consensus.protocol.praos_common.MaxMajorProtVer`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, TypeVar

from vibe.cardano.binary.decoder import decode_version
from vibe.cardano.binary.decoding import (
    MIN_VERSION,
    Decoder,
    DecoderErrorCanonicityViolation,
)
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, era_name
from vibe.cardano.consensus.protocol.praos_common import MaxMajorProtVer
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
    GetConstitution,
    GetCurrentPParams,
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
    _era_prot_ver_low,
)
from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.credential import Credential
from vibe.cardano.ledger.core.state.pool_distr import PoolDistr
from vibe.cardano.ledger.core.state_codec import dec_pool_distr, enc_pool_distr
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


def _later(query: ShelleyBlockQuery) -> NotImplementedError:
    """The one helper a later part replaces, constructor by constructor."""
    return NotImplementedError(
        f"m7.8.13 (later part) implements the {type(query).__name__} result "
        "(encodeShelleyResult/decodeShelleyResult, Shelley/Ledger/Query.hs:891-981)"
    )


# The union's constructors, read at import (a PEP 695 alias evaluates lazily).
_SHELLEY_BLOCK_QUERIES: tuple[type, ...] = ShelleyBlockQuery.__value__.__args__


def _no_case(query: object) -> Exception:
    """The error for a ``query`` no case matched.

    Haskell's ``encodeShelleyResult``/``decodeShelleyResult`` are total over
    the ``BlockQuery`` GADT (S:891-981), so a union member with no case here
    is one a later part ports (:func:`_later`), never "not a query". Only a
    value outside the union is a ``TypeError``.
    """
    if isinstance(query, _SHELLEY_BLOCK_QUERIES):
        return _later(query)  # type: ignore[arg-type]
    return TypeError(f"not a Shelley BlockQuery: {query!r}")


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
    out = Enc(_era_prot_ver_low(era))
    enc_pool_distr(out, p)
    e.encode_pre_encoded(out.result())


def _version_15(version: ShelleyNodeToClientVersion) -> None:
    """``genesisConfigEnDecoding ShelleyNodeToClientVersion15`` is its only equation (S:996)."""
    if version is not ShelleyNodeToClientVersion.ShelleyNodeToClientVersion15:
        raise TypeError(f"not a ShelleyNodeToClientVersion: {version!r}")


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

    Raises ``NotImplementedError`` for a constructor a later part ports,
    ``TypeError`` for a result of the wrong type or a non-Shelley query.
    """

    def plain(f: Callable[[Encoder], None]) -> None:
        e.enforce_encoding_version(MIN_VERSION, f)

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
        case GetUTxOByAddress():
            raise _later(query)
        case GetUTxOWhole():
            raise _later(query)
        case DebugEpochState():
            raise _later(query)
        case GetCBOR():
            raise _later(query)
        case GetFilteredDelegationsAndRewardAccounts():
            raise _later(query)
        case GetGenesisConfig():
            _version_15(version)
            _check(result, CompactGenesis, query)
            encode_shelley_genesis_no_extra_config(e, result)  # type: ignore[arg-type]
        case DebugNewEpochState():
            raise _later(query)
        case DebugChainDepState():
            raise _later(query)
        case GetRewardProvenance():
            raise _later(query)
        case GetUTxOByTxIn():
            raise _later(query)
        case GetStakePools():
            raise _later(query)
        case GetStakePoolParams():
            raise _later(query)
        case GetRewardInfoPools():
            raise _later(query)
        case GetPoolState():
            raise _later(query)
        case GetStakeSnapshots():
            raise _later(query)
        case GetStakeDelegDeposits():
            raise _later(query)
        case GetConstitution():
            raise _later(query)
        case GetGovState():
            raise _later(query)
        # GetDRepState, GetDRepStakeDistr, GetCommitteeMembersState (S:921-923): m7.8.6c (_no_case).
        case GetFilteredVoteDelegatees():
            raise _later(query)
        case GetAccountState():
            raise _later(query)
        case GetSPOStakeDistr():
            raise _later(query)
        # GetProposals (S:927): m7.8.6c (_no_case).
        case GetRatifyState():
            raise _later(query)
        case GetFuturePParams():
            raise _later(query)
        case GetLedgerPeerSnapshot():
            _check(result, (LedgerBigPeerSnapshotV23, LedgerAllPeerSnapshotV23), query)
            plain(lambda e: encode_ledger_peer_snapshot(e, result))  # type: ignore[arg-type]
        case QueryStakePoolDefaultVote():
            raise _later(query)
        case GetPoolDistr2():
            raise _later(query)
        case GetStakeDistribution2():
            _check(result, PoolDistr, query)
            _encode_pool_distr(e, era, result)  # type: ignore[arg-type]
        case GetMaxMajorProtocolVersion():
            _check(result, MaxMajorProtVer, query)
            # newtype-derived ToCBOR of Version: encodeWord32 (Version.hs:55-56).
            plain(lambda e: e.encode_word32(result.get_max_major_prot_ver))  # type: ignore[attr-defined]
        # GetDRepDelegations (S:935): m7.8.6c (_no_case).
        case _:
            raise _no_case(query)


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
    decoder. A later part's constructor raises ``NotImplementedError`` before
    reading.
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
        case GetUTxOByAddress():
            raise _later(query)
        case GetUTxOWhole():
            raise _later(query)
        case DebugEpochState():
            raise _later(query)
        case GetCBOR():
            raise _later(query)
        case GetFilteredDelegationsAndRewardAccounts():
            raise _later(query)
        case GetGenesisConfig():
            _version_15(version)
            return decode_shelley_genesis_no_extra_config(d)
        case DebugNewEpochState():
            raise _later(query)
        case DebugChainDepState():
            raise _later(query)
        case GetRewardProvenance():
            raise _later(query)
        case GetUTxOByTxIn():
            raise _later(query)
        case GetStakePools():
            raise _later(query)
        case GetStakePoolParams():
            raise _later(query)
        case GetRewardInfoPools():
            raise _later(query)
        case GetPoolState():
            raise _later(query)
        case GetStakeSnapshots():
            raise _later(query)
        case GetStakeDelegDeposits():
            raise _later(query)
        case GetConstitution():
            raise _later(query)
        case GetGovState():
            raise _later(query)
        # GetDRepState, GetDRepStakeDistr, GetCommitteeMembersState (S:967-969): m7.8.6c (_no_case).
        case GetFilteredVoteDelegatees():
            raise _later(query)
        case GetAccountState():
            raise _later(query)
        case GetSPOStakeDistr():
            raise _later(query)
        # GetProposals (S:973): m7.8.6c (_no_case).
        case GetRatifyState():
            raise _later(query)
        case GetFuturePParams():
            raise _later(query)
        case GetLedgerPeerSnapshot(kind):
            return plain(lambda d: decode_ledger_peer_snapshot(d, kind))
        case QueryStakePoolDefaultVote():
            raise _later(query)
        case GetPoolDistr2():
            raise _later(query)
        case GetStakeDistribution2():
            return era_cbor(lambda d: dec_pool_distr(d))  # type: ignore[arg-type]
        case GetMaxMajorProtocolVersion():
            # fromCBOR @Version = fromCBOR >>= mkVersion32 (Version.hs:82-84).
            return MaxMajorProtVer(plain(decode_version))
        # GetDRepDelegations (S:981): m7.8.6c (_no_case).
    raise _no_case(query)
