"""``LedgerPeerSnapshot`` and its CBOR: ``Ouroboros.Network.PeerSelection.LedgerPeers.Type``.

Haskell, ouroboros-network f4bf3dd0, ``T`` =
vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/PeerSelection/LedgerPeers/Type.hs:

* ``data LedgerPeerSnapshot (a :: LedgerPeersKind)`` with
  ``LedgerBigPeerSnapshotV23``/``LedgerAllPeerSnapshotV23`` (T:108-121);
* ``newtype PoolStake``/``AccPoolStake`` over ``Rational`` (T:401-415);
* ``encodeLedgerPeerSnapshot``/``decodeLedgerPeerSnapshot`` (T:252-289),
  ``encodeLedgerPeerSnapshotPoint``/``decodeLedgerPeerSnapshotPoint``
  (T:309-328), ``encodeBigStakePools``/``decodeBigStakePools`` and
  ``encodeAllStakePools``/``decodeAllStakePools`` (T:331-381).

This is the codec only, for the ``GetLedgerPeerSnapshot`` LocalStateQuery
result (``encodeShelleyResult``, ouroboros-consensus 88ae3dbc
Shelley/Ledger/Query.hs:932, 978); vibe's ledger peer selection is not ported
here. ``LedgerPeersKind`` (T:84-91) is defined with the query, in
:mod:`vibe.cardano.consensus.shelley.query` (m7.8.6a), and re-exported.

The leaves are cardano-binary's (cardano-base c42ce806,
vendor/cardano-base/cardano-binary/src/Cardano/Binary): ``Rational`` is an
untagged ``[n, d]`` of ``Integer``s with a positive denominator
(ToCBOR.hs:499-501, FromCBOR.hs:257-264); ``NonEmpty a`` goes through ``[a]``,
an indefinite list, and an empty one fails ``DecoderErrorEmptyList
"NonEmpty"`` (ToCBOR.hs:684-698, FromCBOR.hs:204-208, 415-436); the
``RawBlockHash`` is a ``ShortByteString`` of any length (``encodeByteArray``,
cborg ``decodeByteArray``, definite only).

Python representation: ``Point RawBlockHash`` is the
:class:`vibe.cardano.network.block.Point` (``hash`` any ``bytes``) or
:data:`~vibe.cardano.network.block.ORIGIN`; ``NetworkMagic`` is its
``Word32``; a ``NonEmpty`` is a non-empty ``tuple``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from typing import TypeVar

from vibe.cardano.binary.decoder import decode_list, decode_rational
from vibe.cardano.binary.decoding import MIN_VERSION, Decoder, DecoderErrorEmptyList
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.consensus.shelley.query import LedgerPeersKind
from vibe.cardano.network.block import ORIGIN, Origin, Point, PointOrOrigin
from vibe.cardano.network.peer_selection.relay_access_point import (
    LedgerRelayAccessPoint,
    decode_ledger_relay_access_point,
    encode_ledger_relay_access_point,
)

__all__ = [
    "AccPoolStake",
    "LedgerAllPeerSnapshotV23",
    "LedgerBigPeerSnapshotV23",
    "LedgerPeerSnapshot",
    "LedgerPeersKind",
    "PoolStake",
    "decode_all_stake_pools",
    "decode_big_stake_pools",
    "decode_ledger_peer_snapshot",
    "decode_ledger_peer_snapshot_point",
    "encode_all_stake_pools",
    "encode_big_stake_pools",
    "encode_ledger_peer_snapshot",
    "encode_ledger_peer_snapshot_point",
]

A = TypeVar("A")


@dataclass(frozen=True, slots=True, order=True)
class PoolStake:
    """``newtype PoolStake = PoolStake {unPoolStake :: Rational}``: relative stake in ``[0, 1]`` (T:401-406).

    The range is documentation only: the codec does not check it.
    """

    un_pool_stake: Fraction


@dataclass(frozen=True, slots=True, order=True)
class AccPoolStake:
    """``newtype AccPoolStake = AccPoolStake {unAccPoolStake :: Rational}`` (T:409-415)."""

    un_acc_pool_stake: Fraction


type Relays = tuple[LedgerRelayAccessPoint, ...]
"""``NonEmpty LedgerRelayAccessPoint``: at least one element."""


@dataclass(frozen=True, slots=True)
class LedgerBigPeerSnapshotV23:
    """``LedgerBigPeerSnapshotV23 !(Point RawBlockHash) !NetworkMagic ![(AccPoolStake, (PoolStake, NonEmpty LedgerRelayAccessPoint))]`` (T:109-113)."""

    point: PointOrOrigin
    magic: int
    pools: tuple[tuple[AccPoolStake, tuple[PoolStake, Relays]], ...]


@dataclass(frozen=True, slots=True)
class LedgerAllPeerSnapshotV23:
    """``LedgerAllPeerSnapshotV23 !(Point RawBlockHash) !NetworkMagic ![(PoolStake, NonEmpty LedgerRelayAccessPoint)]`` (T:114-118)."""

    point: PointOrOrigin
    magic: int
    pools: tuple[tuple[PoolStake, Relays], ...]


type LedgerPeerSnapshot = LedgerBigPeerSnapshotV23 | LedgerAllPeerSnapshotV23
"""Haskell ``LedgerPeerSnapshot a`` (T:108-121); the constructor fixes the kind."""


# ---------------------------------------------------------------------------
# cardano-binary leaves
# ---------------------------------------------------------------------------


def _encode_rational(e: Encoder, r: Fraction) -> None:
    """cardano-binary ``toCBOR :: Rational``: ``encodeListLen 2``, numerator, denominator (ToCBOR.hs:499-501)."""
    e.encode_list_len(2)
    e.encode_integer(r.numerator)
    e.encode_integer(r.denominator)


def _decode_rational(d: Decoder) -> Fraction:
    """cardano-binary ``fromCBOR :: Rational`` (FromCBOR.hs:257-264): ``decodeRational`` below version 2."""
    return d.enforce_decoder_version(MIN_VERSION, decode_rational)  # type: ignore[attr-defined, no-any-return]


def _encode_relays(e: Encoder, relays: Relays) -> None:
    """``toCBOR (NonEmpty a) = toCBOR . toList``: an indefinite list (ToCBOR.hs:684-698)."""
    if not relays:
        raise ValueError("NonEmpty LedgerRelayAccessPoint: no relay")
    e.encode_list_len_indef()
    for r in relays:
        encode_ledger_relay_access_point(e, r)
    e.encode_break()


def _decode_relays(d: Decoder) -> Relays:
    """``fromCBOR (NonEmpty a)``: ``[a]`` (indefinite only), then ``DecoderErrorEmptyList "NonEmpty"`` if empty."""
    relays = d.enforce_decoder_version(  # type: ignore[attr-defined]
        MIN_VERSION, lambda d: decode_list(d, decode_ledger_relay_access_point)
    )
    if not relays:
        raise DecoderErrorEmptyList("NonEmpty")
    return tuple(relays)


def _decode_indef_sequence(d: Decoder, element: Callable[[Decoder], A]) -> tuple[A, ...]:
    """``decodeListLenIndef`` then ``decodeSequenceLenIndef (flip (:)) [] reverse`` (T:347-349, 373-375)."""
    d.decode_list_len_indef()
    items: list[A] = []
    while not d.decode_break_or():
        items.append(element(d))
    return tuple(items)


# ---------------------------------------------------------------------------
# The point (T:309-328)
# ---------------------------------------------------------------------------


def encode_ledger_peer_snapshot_point(e: Encoder, point: PointOrOrigin) -> None:
    """``encodeLedgerPeerSnapshotPoint`` (T:309-315): ``[0]`` for genesis, ``[1, slot, hash]``."""
    if isinstance(point, Origin):
        e.encode_list_len(1)
        e.encode_word8(0)
        return
    e.encode_list_len(3)
    e.encode_word8(1)
    e.encode_word64(point.slot)
    e.encode_bytes(point.hash)


def decode_ledger_peer_snapshot_point(d: Decoder) -> PointOrOrigin:
    """``decodeLedgerPeerSnapshotPoint`` (T:318-328): a case on ``(tag, listLen)``, Haskell's texts."""
    list_len = d.decode_list_len()
    tag = d.decode_word8()
    match (tag, list_len):
        case (0, 1):
            return ORIGIN
        case (0, n):
            d.fail(f"LedgerPeers.Type: invalid listLen for Origin tag, expected 1 got {n}")
        case (1, 3):
            slot = d.decode_word64()
            return Point(slot=slot, hash=d.decode_byte_array())
        case (1, n):
            d.fail(f"LedgerPeers.Type: invalid listLen for At tag, expected 3 got {n}")
    d.fail("LedgerPeers.Type: Unrecognized CBOR encoding of Point for LedgerPeerSnapshot")


# ---------------------------------------------------------------------------
# The stake pool lists (T:331-381)
# ---------------------------------------------------------------------------


def encode_big_stake_pools(
    e: Encoder, pools: tuple[tuple[AccPoolStake, tuple[PoolStake, Relays]], ...]
) -> None:
    """``encodeBigStakePools`` (T:331-342): an indefinite list of ``[acc, stake, relays]``."""
    e.encode_list_len_indef()
    for acc, (stake, relays) in pools:
        e.encode_list_len(3)
        _encode_rational(e, acc.un_acc_pool_stake)
        _encode_rational(e, stake.un_pool_stake)
        _encode_relays(e, relays)
    e.encode_break()


def decode_big_stake_pools(
    d: Decoder,
) -> tuple[tuple[AccPoolStake, tuple[PoolStake, Relays]], ...]:
    """``decodeBigStakePools`` (T:345-355): each element ``decodeListLenOf 3``."""

    def pool(d: Decoder) -> tuple[AccPoolStake, tuple[PoolStake, Relays]]:
        d.decode_list_len_of(3)
        acc = AccPoolStake(_decode_rational(d))
        stake = PoolStake(_decode_rational(d))
        return acc, (stake, _decode_relays(d))

    return _decode_indef_sequence(d, pool)


def encode_all_stake_pools(e: Encoder, pools: tuple[tuple[PoolStake, Relays], ...]) -> None:
    """``encodeAllStakePools`` (T:358-368): an indefinite list of ``[stake, relays]``."""
    e.encode_list_len_indef()
    for stake, relays in pools:
        e.encode_list_len(2)
        _encode_rational(e, stake.un_pool_stake)
        _encode_relays(e, relays)
    e.encode_break()


def decode_all_stake_pools(d: Decoder) -> tuple[tuple[PoolStake, Relays], ...]:
    """``decodeAllStakePools`` (T:371-381): each element ``decodeListLenOf 2``."""

    def pool(d: Decoder) -> tuple[PoolStake, Relays]:
        d.decode_list_len_of(2)
        stake = PoolStake(_decode_rational(d))
        return stake, _decode_relays(d)

    return _decode_indef_sequence(d, pool)


# ---------------------------------------------------------------------------
# The snapshot (T:252-289)
# ---------------------------------------------------------------------------


def encode_ledger_peer_snapshot(e: Encoder, snapshot: LedgerPeerSnapshot) -> None:
    """``encodeLedgerPeerSnapshot`` (T:252-268): ``[2, [point, magic, pools]]`` (Big) or ``[3, ...]`` (All).

    The ``2``/``3`` is the internal version, an ``encodeWord8``; the magic an
    ``encodeWord32``.
    """
    match snapshot:
        case LedgerBigPeerSnapshotV23(point, magic, pools):
            internal, write_pools = 2, lambda e: encode_big_stake_pools(e, pools)
        case LedgerAllPeerSnapshotV23(point, magic, pools):
            internal, write_pools = 3, lambda e: encode_all_stake_pools(e, pools)
        case _:
            raise TypeError(f"not a LedgerPeerSnapshot: {snapshot!r}")
    e.encode_list_len(2)
    e.encode_word8(internal)
    e.encode_list_len(3)
    encode_ledger_peer_snapshot_point(e, point)
    e.encode_word32(magic)
    write_pools(e)


def decode_ledger_peer_snapshot(d: Decoder, kind: LedgerPeersKind) -> LedgerPeerSnapshot:
    """``decodeLedgerPeerSnapshot kind`` (T:272-289).

    ``decodeListLenOf 2``, the internal version (``decodeWord8``), then a case
    on ``(kind, version)``: ``(Big, 2)`` and ``(All, 3)`` read ``decodeListLenOf
    3`` and the three fields; anything else fails ``"LedgerPeers.Type: no
    decoder could be found for version " <> show version``.
    """
    d.decode_list_len_of(2)
    version = d.decode_word8()
    match (kind, version):
        case (LedgerPeersKind.BigLedgerPeers, 2):
            d.decode_list_len_of(3)
            point = decode_ledger_peer_snapshot_point(d)
            magic = d.decode_word32()
            return LedgerBigPeerSnapshotV23(point, magic, decode_big_stake_pools(d))
        case (LedgerPeersKind.AllLedgerPeers, 3):
            d.decode_list_len_of(3)
            point = decode_ledger_peer_snapshot_point(d)
            magic = d.decode_word32()
            return LedgerAllPeerSnapshotV23(point, magic, decode_all_stake_pools(d))
    d.fail(f"LedgerPeers.Type: no decoder could be found for version {version}")
