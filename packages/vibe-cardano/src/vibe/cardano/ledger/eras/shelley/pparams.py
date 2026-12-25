"""Cardano.Ledger.Shelley.PParams -- the Shelley-to-Mary protocol parameters and their updates.

``PParams ShelleyEra``, ``PParams AllegraEra`` and ``PParams MaryEra`` are one
record, ``ShelleyPParams Identity era``; the update, ``PParamsUpdate era``, is
``ShelleyPParams StrictMaybe era``. Allegra and Mary upgrade with ``coerce``
(``UpgradePParams f AllegraEra = ()``,
vendor/cardano-ledger/eras/allegra/impl/src/Cardano/Ledger/Allegra/PParams.hs).
The era decides only the protocol-version bounds of ``emptyPParams`` and of
the update's ``decodeProtVer @era``.

This module also holds the era-generic machinery the pre-Conway records
(this one, ``AlonzoPParams`` and ``BabbagePParams``) share: one table per era,
the port of ``eraPParams``, drives the CBOR codecs of the record
(``encodeListLen n`` then each field; ``decodeRecordNamed``) and of the
update (``encodeMapLen`` of the set fields, ``tag ↦ value``; ``SparseKeyed``
decode), as ``Cardano.Ledger.Core.PParams`` does
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core/PParams.hs:204-300,
``Core/PParams.hs`` below). The per-field codecs are the Conway module's
(:mod:`vibe.cardano.ledger.eras.conway.pparams`), the same ``EncCBOR`` and
``DecCBOR`` instances.

Haskell: ``Cardano.Ledger.Shelley.PParams``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/PParams.hs,
``PParams.hs`` below): the record (:100-136), ``emptyShelleyPParams``
(:205-225), ``ProposedPPUpdates`` (:290-313), the ``PParam`` table
``shelleyPParams`` (:371-552).

Created by plan module 3.15 (m7.3.15-hfc-era-translations): the ledger-side
``translateEra`` needs typed pre-Conway parameters. It supersedes the
genesis-only ``ShelleyGenesisPParams``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields
from types import MappingProxyType
from typing import Any, ClassVar, NamedTuple, Self

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.ledger.core.base_types import (
    NEUTRAL_NONCE,
    EpochInterval,
    Nonce,
    NonNegativeInterval,
    ProtVer,
    UnitInterval,
    _Encoder,
    _full,
    _serialize,
    decode_prot_ver,
)
from vibe.cardano.ledger.core.coin import CoinPerByte, CompactCoin
from vibe.cardano.ledger.core.keys import KeyHash
from vibe.cardano.ledger.eras.conway.pparams import _Codec, _decode_record, _typed, _word

__all__ = [
    "SHELLEY_PPARAMS",
    "EraPParam",
    "PParamsRecord",
    "PParamsUpdateRecord",
    "ProposedPPUpdates",
    "ShelleyPParams",
    "ShelleyPParamsUpdate",
    "decode_proposed_pp_updates",
    "encode_proposed_pp_updates",
    "pv_can_follow",
    "succ_version",
]


class EraPParam(NamedTuple):
    """One entry of ``eraPParams``: ``PParam {ppName, ppLens, ppUpdate}`` (Core/PParams.hs:828-848).

    ``attr`` is the record field, ``tag`` the ``PParamUpdate`` tag, ``codec``
    its ``EncCBOR``/``DecCBOR``. ``prot_ver`` marks ``ppProtocolVersion``,
    whose update decoder is ``decodeProtVer @era`` (``ppuEraCodec``,
    PParams.hs:487-501).
    """

    attr: str
    tag: int
    codec: _Codec
    prot_ver: bool = False


class PParamsRecord:
    """``EncCBOR``/``DecCBOR (PParams era)`` driven by ``ERA_PPARAMS`` (Core/PParams.hs:204-219)."""

    __slots__ = ()
    ERA_PPARAMS: ClassVar[tuple[EraPParam, ...]]
    #: ``show (typeRep (Proxy @(PParams era)))``: the ``decodeRecordNamed`` label.
    TYPE_NAME: ClassVar[str]
    #: ``eraProtVerLow @era``: the version the era's state is encoded at.
    PROT_VER_LOW: ClassVar[int]

    def enc_cbor(self, e: _Encoder) -> None:
        """``encodeListLen n``, then ``encCBOR`` of each field in ``eraPParams`` order."""
        e.encode_list_len(len(self.ERA_PPARAMS))
        for p in self.ERA_PPARAMS:
            p.codec.enc(e, getattr(self, p.attr))

    def to_cbor(self) -> bytes:
        """``serialize'`` at ``eraProtVerLow``."""
        return _serialize(self.enc_cbor, self.PROT_VER_LOW)

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        return _full(data, version, cls.decode, cls.__name__)

    @classmethod
    def decode(cls, d: Decoder) -> Self:
        """``decodeRecordNamed name (const n)``, then ``decCBOR`` of each field."""
        table = cls.ERA_PPARAMS
        return _decode_record(
            d, cls.TYPE_NAME, len(table), lambda d: cls(**{p.attr: p.codec.dec(d) for p in table})
        )


class PParamsUpdateRecord:
    """``EncCBOR``/``DecCBOR (PParamsUpdate era)`` driven by ``ERA_PPARAMS`` (Core/PParams.hs:250-300)."""

    __slots__ = ()
    ERA_PPARAMS: ClassVar[tuple[EraPParam, ...]]
    TYPE_NAME: ClassVar[str]
    PROT_VER_LOW: ClassVar[int]
    #: ``eraProtVerHigh @era``, for ``decodeProtVer @era``.
    PROT_VER_HIGH: ClassVar[int]

    def is_empty(self) -> bool:
        """``ppu == emptyPParamsUpdate``."""
        return all(getattr(self, f.name) is None for f in fields(self))  # type: ignore[arg-type]

    def enc_cbor(self, e: _Encoder) -> None:
        """``encodeMapLen count``, then ``encodeWord tag <> encCBOR v`` per set field, in table order."""
        entries = [p for p in self.ERA_PPARAMS if getattr(self, p.attr) is not None]
        e.encode_map_len(len(entries))
        for p in entries:
            e.encode_word(p.tag)
            p.codec.enc(e, getattr(self, p.attr))

    def to_cbor(self) -> bytes:
        return _serialize(self.enc_cbor, self.PROT_VER_LOW)

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        return _full(data, version, cls.decode, cls.__name__)

    @classmethod
    def decode(cls, d: Decoder, prot_ver_high: int | None = None) -> Self:
        """``decode (SparseKeyed name emptyPParamsUpdate updateField [])`` (versions below 12).

        A definite or indefinite map; a key seen twice fails ("Duplicate
        key"), a key that is no update tag of the era fails
        (``invalidField``). The protocol version uses ``decodeProtVer @era``
        (``prot_ver_high``: ``eraProtVerHigh @era``, default the class's);
        every other field ``decCBOR``.
        """
        high = cls.PROT_VER_HIGH if prot_ver_high is None else prot_ver_high
        by_tag = {p.tag: p for p in cls.ERA_PPARAMS}
        n = d.decode_map_len_or_indef()  # type: ignore[attr-defined]
        seen: set[int] = set()
        vals: dict[str, Any] = {}

        def field() -> None:
            tag = d.decode_word()
            if tag in seen:
                d.fail(f"Duplicate key: {tag} while decoding type {cls.TYPE_NAME}")
            p = by_tag.get(tag)
            if p is None:
                d.fail(f"Invalid field: {tag}")
            seen.add(tag)
            vals[p.attr] = decode_prot_ver(d, high) if p.prot_ver else p.codec.dec(d)

        if n is None:
            while not d.decode_break_or():  # type: ignore[attr-defined]
                field()
        else:
            for _ in range(n):
                field()
        return cls(**vals)


# ---------------------------------------------------------------------------
# Field codecs
# ---------------------------------------------------------------------------


def _no_json(_v: Any) -> Any:
    raise NotImplementedError("JSON of a pre-Conway protocol parameter")


_COIN_PER_BYTE = _typed(CoinPerByte)
_COMPACT = _typed(CompactCoin)
_EPOCHS = _typed(EpochInterval)
_NON_NEG = _typed(NonNegativeInterval)
_UNIT = _typed(UnitInterval)
# ``Nonce`` has no JSON instance here (the genesis reads ``extraEntropy`` itself).
_NONCE = _Codec(lambda e, v: v.enc_cbor(e), Nonce.decode, _no_json, _no_json)
_PROT_VER = _typed(ProtVer)
_W16, _W32 = _word(16), _word(32)

#: The fields every pre-Conway record starts with (tags 0-11 of PParams.hs:371-468).
COMMON_HEAD: tuple[tuple[str, int, _Codec], ...] = (
    ("tx_fee_per_byte", 0, _COIN_PER_BYTE),
    ("tx_fee_fixed", 1, _COMPACT),
    ("max_b_b_size", 2, _W32),
    ("max_tx_size", 3, _W32),
    ("max_b_h_size", 4, _W16),
    ("key_deposit", 5, _COMPACT),
    ("pool_deposit", 6, _COMPACT),
    ("e_max", 7, _EPOCHS),
    ("n_opt", 8, _W16),
    ("a0", 9, _NON_NEG),
    ("rho", 10, _UNIT),
    ("tau", 11, _UNIT),
)
D_FIELD = ("d", 12, _UNIT)
EXTRA_ENTROPY_FIELD = ("extra_entropy", 13, _NONCE)
MIN_POOL_COST_FIELD = ("min_pool_cost", 16, _COMPACT)


def era_pparams(prefix: str, spec: tuple[tuple[str, int, _Codec], ...]) -> tuple[EraPParam, ...]:
    """A table of ``spec`` entries with ``prefix`` on each field (``protocol_version`` is tag 14)."""
    return tuple(
        EraPParam(prefix + attr, tag, codec, attr == "protocol_version")
        for attr, tag, codec in spec
    )


#: ``shelleyPParams`` (PParams.hs:526-552).
SHELLEY_PPARAMS = era_pparams(
    "spp_",
    (
        *COMMON_HEAD,
        D_FIELD,
        EXTRA_ENTROPY_FIELD,
        ("protocol_version", 14, _PROT_VER),
        ("min_u_tx_o_value", 15, _COMPACT),
        MIN_POOL_COST_FIELD,
    ),
)

#: ``eraProtVerLow``/``eraProtVerHigh`` of Shelley, Allegra and Mary
#: (libs/cardano-ledger-core/internal/Cardano/Ledger/Internal/Definition/Era.hs:95-132).
PROT_VER_BOUNDS: Mapping[str, tuple[int, int]] = MappingProxyType(
    {"Shelley": (2, 2), "Allegra": (3, 3), "Mary": (4, 4)}
)


@dataclass(frozen=True, slots=True)
class ShelleyPParams(PParamsRecord):
    """``PParams era`` for Shelley, Allegra and Mary: ``ShelleyPParams Identity era`` (PParams.hs:100-136).

    Fields are the ``spp*`` record fields in snake_case. The CBOR is the same
    in the three eras (each is ``toEraCBOR`` at its own ``eraProtVerLow``,
    which no field's codec depends on between 2 and 4).
    """

    spp_tx_fee_per_byte: CoinPerByte
    spp_tx_fee_fixed: CompactCoin
    spp_max_b_b_size: int  # Word32
    spp_max_tx_size: int  # Word32
    spp_max_b_h_size: int  # Word16
    spp_key_deposit: CompactCoin
    spp_pool_deposit: CompactCoin
    spp_e_max: EpochInterval
    spp_n_opt: int  # Word16
    spp_a0: NonNegativeInterval
    spp_rho: UnitInterval
    spp_tau: UnitInterval
    spp_d: UnitInterval
    spp_extra_entropy: Nonce
    spp_protocol_version: ProtVer
    spp_min_u_tx_o_value: CompactCoin
    spp_min_pool_cost: CompactCoin

    ERA_PPARAMS: ClassVar[tuple[EraPParam, ...]] = SHELLEY_PPARAMS
    TYPE_NAME: ClassVar[str] = "PParams ShelleyEra"
    PROT_VER_LOW: ClassVar[int] = 2

    @classmethod
    def empty(cls, prot_ver_low: int = 2) -> ShelleyPParams:
        """``emptyShelleyPParams @era`` (PParams.hs:205-225); ``prot_ver_low`` is ``eraProtVerLow @era``."""
        z = CompactCoin(0)
        return cls(
            spp_tx_fee_per_byte=CoinPerByte(z),
            spp_tx_fee_fixed=z,
            spp_max_b_b_size=0,
            spp_max_tx_size=2048,
            spp_max_b_h_size=0,
            spp_key_deposit=z,
            spp_pool_deposit=z,
            spp_e_max=EpochInterval(0),
            spp_n_opt=100,
            spp_a0=NonNegativeInterval.min_bound(),
            spp_rho=UnitInterval.min_bound(),
            spp_tau=UnitInterval.min_bound(),
            spp_d=UnitInterval.min_bound(),
            spp_extra_entropy=NEUTRAL_NONCE,
            spp_protocol_version=ProtVer(prot_ver_low, 0),
            spp_min_u_tx_o_value=z,
            spp_min_pool_cost=z,
        )


@dataclass(frozen=True, slots=True)
class ShelleyPParamsUpdate(PParamsUpdateRecord):
    """``PParamsUpdate era`` for Shelley..Mary: ``ShelleyPParams StrictMaybe era``.

    ``None`` is ``SNothing``; ``ShelleyPParamsUpdate()`` is
    ``emptyShelleyPParamsUpdate`` (PParams.hs:227-247). The class-level
    ``PROT_VER_HIGH`` is Shelley's; Allegra and Mary updates pass theirs to
    :meth:`decode`.
    """

    spp_tx_fee_per_byte: CoinPerByte | None = None
    spp_tx_fee_fixed: CompactCoin | None = None
    spp_max_b_b_size: int | None = None
    spp_max_tx_size: int | None = None
    spp_max_b_h_size: int | None = None
    spp_key_deposit: CompactCoin | None = None
    spp_pool_deposit: CompactCoin | None = None
    spp_e_max: EpochInterval | None = None
    spp_n_opt: int | None = None
    spp_a0: NonNegativeInterval | None = None
    spp_rho: UnitInterval | None = None
    spp_tau: UnitInterval | None = None
    spp_d: UnitInterval | None = None
    spp_extra_entropy: Nonce | None = None
    spp_protocol_version: ProtVer | None = None
    spp_min_u_tx_o_value: CompactCoin | None = None
    spp_min_pool_cost: CompactCoin | None = None

    ERA_PPARAMS: ClassVar[tuple[EraPParam, ...]] = SHELLEY_PPARAMS
    TYPE_NAME: ClassVar[str] = "PParamsUpdate ShelleyEra"
    PROT_VER_LOW: ClassVar[int] = 2
    PROT_VER_HIGH: ClassVar[int] = 2


# ---------------------------------------------------------------------------
# ProposedPPUpdates
# ---------------------------------------------------------------------------

type ProposedPPUpdates = Mapping[KeyHash, Any]
"""``newtype ProposedPPUpdates era = ProposedPPUpdates (Map (KeyHash GenesisRole)
(PParamsUpdate era))`` (PParams.hs:290-313): the genesis key's proposed update."""


def encode_proposed_pp_updates(e: _Encoder, ppus: ProposedPPUpdates) -> None:
    """``encCBOR`` (newtype-derived ``encodeMap``): ascending keys, definite up to 23 entries."""
    from vibe.cardano.binary.encoder import encode_map

    encode_map(e, lambda e, k: e.encode_bytes(bytes(k)), lambda e, v: v.enc_cbor(e), ppus)


def decode_proposed_pp_updates(
    d: Decoder, dec_update: Callable[[Decoder], PParamsUpdateRecord]
) -> ProposedPPUpdates:
    """``decCBOR`` (newtype-derived ``decodeMap``) of 28-byte genesis key hashes to updates."""
    from vibe.cardano.binary.decoder import decode_map

    return MappingProxyType(
        decode_map(
            d,
            lambda d: KeyHash(d.decode_fixed_sized(28)),  # type: ignore[attr-defined]
            dec_update,
        )
    )


# ---------------------------------------------------------------------------
# Protocol-version succession
# ---------------------------------------------------------------------------


def succ_version(major: int) -> int | None:
    """``succVersion``: the next major version, ``None`` (``fail``) above ``MaxVersion``.

    Haskell: Cardano.Ledger.Binary.Version.succVersion
    (vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Version.hs:153-157):
    ``mkVersion32 (v32 + 1)``, which fails above ``MaxVersion`` (13, Version.hs:63).
    """
    from vibe.cardano.ledger.core.base_types import MAX_VERSION

    nxt = major + 1
    return nxt if nxt <= MAX_VERSION else None


def pv_can_follow(prev: ProtVer, new: ProtVer) -> bool:
    """Whether ``new`` is a legitimate bump of ``prev``: the next major with minor 0,
    or the same major with the next minor.

    Haskell: Cardano.Ledger.Shelley.PParams.pvCanFollow
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/PParams.hs:332-345):
    ``(succVersion curMajor, 0) == (Just newMajor, newMinor) || (curMajor, curMinor + 1)
    == (newMajor, newMinor)``. ``pvMinor`` is a ``Word32`` (BaseTypes.hs:212), so
    ``curMinor + 1`` wraps: ``(M, 2^32 - 1)`` can be followed by ``(M, 0)``.
    The Conway GOV rule calls it for a ``HardForkInitiation`` (Conway Rules/Gov.hs:492).
    """
    nxt = succ_version(prev.major)
    return (nxt is not None and (nxt, 0) == (new.major, new.minor)) or (
        prev.major,
        (prev.minor + 1) & 0xFFFFFFFF,
    ) == (new.major, new.minor)
