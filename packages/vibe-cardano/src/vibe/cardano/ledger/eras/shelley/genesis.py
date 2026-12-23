"""The Shelley genesis: the typed ``ShelleyGenesis`` record and its JSON decoder.

Haskell: ``Cardano.Ledger.Shelley.Genesis``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Genesis.hs,
cited as ``Genesis.hs``): ``ShelleyGenesis`` (:304-325), its ``FromJSON``
instance (:494-517), the legacy JSON form of the Shelley protocol parameters
(``LegacyJSONPParams``, :400-436), ``ShelleyGenesisStaking`` (:170-188,
526-531), ``ShelleyExtraConfig`` (:212-260) and ``NominalDiffTimeMicro``
(:262-298). ``validateGenesis`` (:718-761) is not ported: cardano-node's
Cardano protocol never calls it (Protocol/Cardano.hs reads the genesis files
and builds the protocol without validating them), so a node that did would
refuse files Haskell accepts.

:func:`shelley_genesis_from_json` mirrors the ``FromJSON`` instance field by
field, in the same order, with the same aeson messages and paths, so a file
Haskell refuses is refused here with the text cardano-node 11.2.4 prints
(goldens: tests/conformance/vectors/node/genesis/). Two parts are kept as
JSON values, not decoded, until their owners land (gap "Genesis files:
injection payloads are not schema-checked", docs/specs/gap-analysis.md):
the address keys of ``initialFunds`` are checked as hex only (``decodeAddr``
is m7.1.4's) and the stake-pool parameters of ``staking.pools`` and
``extraConfig.stakePools`` stay raw (``StakePoolParams`` JSON, m7.4.18).

Created by plan module m7.3.7 (rework plan §2.3 #10); m7.4.18 owns it
afterwards and adds the injection into the initial ledger state.
"""

from __future__ import annotations

import calendar
import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from fractions import Fraction

from vibe.cardano.ledger.core import _aeson as a
from vibe.cardano.ledger.core.base_types import (
    ActiveSlotCoeff,
    EpochInterval,
    Network,
    Nonce,
    NonNegativeInterval,
    NonZero,
    PositiveUnitInterval,
    ProtVer,
    UnitInterval,
    mk_active_slot_coeff,
)
from vibe.cardano.ledger.core.coin import Coin, CoinPerByte, CompactCoin
from vibe.cardano.ledger.core.genesis_json import (
    InjectionData,
    NoInjection,
    parse_hash,
    parse_hash_key,
    parse_injection_data,
    parse_list_map,
    parse_map,
    parse_word,
)

__haskell_api__ = "Cardano.Ledger.Shelley.Genesis"

__all__ = [
    "GenDelegPair",
    "NominalDiffTimeMicro",
    "ShelleyExtraConfig",
    "ShelleyGenesis",
    "ShelleyGenesisPParams",
    "ShelleyGenesisStaking",
    "parse_utc_time",
    "shelley_genesis_from_json",
]

_KEY_HASH = 28
_VRF_KEY_HASH = 32
_WORD64 = parse_word(64)
_WORD32 = parse_word(32)
_WORD16 = parse_word(16)


# ---------------------------------------------------------------------------
# Field types
# ---------------------------------------------------------------------------


@dataclass(frozen=True, order=True, slots=True)
class NominalDiffTimeMicro:
    """A duration with microsecond resolution: ``newtype NominalDiffTimeMicro Micro``.

    ``micro`` is the ``Micro`` (``Fixed E6``) as an integer count of
    microseconds. JSON: aeson's ``Fixed`` instance, ``withScientific "Fixed"
    (pure . realToFrac)``: ``fromRational`` on ``Fixed`` floors, so
    ``0.0000001`` is 0 µs (Genesis.hs:262-268).
    """

    micro: int

    @property
    def seconds(self) -> Fraction:
        """``nominalDiffTimeMicroToSeconds`` as an exact rational."""
        return Fraction(self.micro, 1_000_000)

    @classmethod
    def from_json(cls, v: object) -> NominalDiffTimeMicro:
        if not a._is_number(v):
            raise a.JsonParseError(
                f"parsing Fixed failed, expected Number, but encountered {a._kind(v)}"
            )
        c, e = a.scientific(v)
        r = Fraction(c) * Fraction(10) ** e
        return cls(math.floor(r * 1_000_000))


class _DateError(Exception):
    pass


def _days_in_month(y: int, mo: int) -> int:
    """``gregorianMonthLength`` (proleptic Gregorian, any year)."""
    if mo == 2:
        return 29 if calendar.isleap(y) else 28
    return 30 if mo in (4, 6, 9, 11) else 31


class _UtcTimeParser:
    """``Data.Time.FromText.parseUTCTime`` (text-iso8601, used by aeson's ``FromJSON UTCTime``).

    Grammar, from the 11.2.4 node's behaviour (goldens in
    tests/conformance/vectors/node/genesis/errors.json): a year with an
    optional sign and at least four digits, ``-MM-DD``, ``T`` or a space,
    ``HH:MM`` with optional ``:SS`` and fraction, then a zone (``Z`` or
    ``±HH``, ``±HHMM``, ``±HH:MM``) and the end of the text. The day is
    checked with ``fromGregorianValid`` and the time with
    ``makeTimeOfDayValid`` (seconds up to 60.999…, a leap second).
    """

    def __init__(self, text: str) -> None:
        self.t = text
        self.i = 0

    def peek(self) -> str | None:
        return self.t[self.i] if self.i < len(self.t) else None

    def unexpected(self, expecting: str) -> _DateError:
        c = self.peek()
        got = "end-of-input" if c is None else f"'{c}'"
        return _DateError(f"Unexpected {got}, expecting {expecting}")

    def digit(self) -> int:
        c = self.peek()
        if c is None or not c.isascii() or not c.isdigit():
            raise self.unexpected("a digit")
        self.i += 1
        return int(c)

    def two(self) -> int:
        return self.digit() * 10 + self.digit()

    def char(self, c: str) -> None:
        if self.peek() != c:
            raise self.unexpected(c)
        self.i += 1

    def year(self) -> int:
        c = self.peek()
        if c is None:
            raise _DateError("Unexpected end-of-input, expecting -, +, or a digit")
        sign = 1
        if c in "+-":
            sign = -1 if c == "-" else 1
            self.i += 1
        elif not (c.isascii() and c.isdigit()):
            # This one message shows the character with ``show`` after a quote.
            raise _DateError(f"Unexpected ''{c}', expecting -, +, or a digit")
        start = self.i
        while (d := self.peek()) is not None and d.isascii() and d.isdigit():
            self.i += 1
        if self.i - start < 4:
            raise _DateError("expected year with at least 4 digits")
        return sign * int(self.t[start : self.i])

    def parse(self) -> datetime:
        y = self.year()
        self.char("-")
        mo = self.two()
        self.char("-")
        d = self.two()
        if not (1 <= mo <= 12 and 1 <= d <= _days_in_month(y, mo)):
            raise _DateError(f"invalid day:({y},{mo},{d})")
        if self.peek() not in ("T", " "):
            raise self.unexpected("a day separator, T or space")
        self.i += 1
        h = self.two()
        self.char(":")
        mi = self.two()
        sec = Fraction(0)
        if self.peek() == ":":
            self.i += 1
            sec = Fraction(self.two())
            if self.peek() == ".":
                self.i += 1
                start = self.i
                while (c := self.peek()) is not None and c.isascii() and c.isdigit():
                    self.i += 1
                if self.i == start:
                    raise _DateError("Expecting at least one decimal after a dot")
                frac = self.t[start : self.i][:12]
                sec += Fraction(int(frac), 10 ** len(frac))
        if not (h < 24 and mi < 60 and sec < 61):
            pico = math.floor(sec * 10**12)
            raise _DateError(
                f"Invalid time of day:({h},{mi},{pico // 10**12}.{pico % 10**12:012d})"
            )
        offset = self.zone()
        if self.peek() is not None:
            raise self.unexpected("end-of-input")
        if not 1 <= y <= 9999:
            raise _DateError(f"year {y} is outside the supported range")  # Python's limit (gap)
        micro = math.floor((sec - math.floor(sec)) * 1_000_000)
        local = datetime(y, mo, d, h, mi, tzinfo=UTC) + timedelta(
            seconds=math.floor(sec), microseconds=micro
        )
        return local - offset

    def zone(self) -> timedelta:
        c = self.peek()
        if c == "Z":
            self.i += 1
            return timedelta(0)
        if c not in ("+", "-"):
            raise self.unexpected("timezone")
        self.i += 1
        hh = self.two()
        mm = 0
        if self.peek() == ":":
            self.i += 1
            mm = self.two()
        elif (n := self.peek()) is not None and n.isascii() and n.isdigit():
            mm = self.two()
        off = timedelta(hours=hh, minutes=mm)
        return -off if c == "-" else off


def parse_utc_time(v: object) -> datetime:
    """``parseJSON :: UTCTime`` (``withText "UTCTime"`` and text-iso8601's ``utcTime``).

    The grammar and messages are :class:`_UtcTimeParser`'s. The fraction is
    kept to the microsecond (Python's resolution; Haskell keeps picoseconds:
    gap "Genesis files: systemStart below a microsecond",
    docs/specs/gap-analysis.md).
    """
    if not isinstance(v, str):
        raise a.JsonParseError(
            f"parsing UTCTime failed, expected String, but encountered {a._kind(v)}"
        )
    try:
        return _UtcTimeParser(v).parse()
    except _DateError as exc:
        raise a.JsonParseError(f"could not parse date: {exc}") from None


def _network(v: object) -> Network:
    """``parseJSON :: Network``: the generic instance over ``Testnet | Mainnet``.

    All-nullary constructors are string tags (aeson ``allNullaryToStringTag``).
    """
    name = "Cardano.Ledger.BaseTypes.Network"
    if not isinstance(v, str):
        raise a.JsonParseError(
            f"parsing {name} failed, expected String, but encountered {a._kind(v)}"
        )
    if v == "Testnet":
        return Network.TESTNET
    if v == "Mainnet":
        return Network.MAINNET
    raise a.JsonParseError(
        f'parsing {name} failed, expected one of the tags ["Testnet","Mainnet"], but found tag '
        f"{a.show_text(v)}"
    )


def _non_zero_word64(v: object) -> int:
    """``parseJSON :: NonZero Word64`` (NonZero.hs:108-109): zero is refused."""
    return NonZero.from_json(v, _WORD64).un_non_zero


def _value(v: object) -> object:
    """``parseJSON :: Value``: any JSON value."""
    return v


def _nonce(v: object) -> Nonce:
    """``parseNonce`` of the legacy pparams (Genesis.hs:424-436).

    It runs on the value ``obj .: "extraEntropy"`` returned, outside that
    key, so its failures are reported at the ``protocolParams`` path.
    """
    o = a.with_object("Nonce", v)
    tag = a.field(o, "tag", _text)
    if tag == "Nonce":
        return Nonce(a.field(o, "contents", parse_hash(32)))
    if tag == "NeutralNonce":
        return Nonce(None)
    raise a.JsonParseError("expected Nonce, but encountered Object")


def _text(v: object) -> str:
    if not isinstance(v, str):
        raise a.JsonParseError(
            f"parsing Text failed, expected String, but encountered {a._kind(v)}"
        )
    return v


# ---------------------------------------------------------------------------
# Protocol parameters (legacy JSON)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ShelleyGenesisPParams:
    """The Shelley protocol parameters as the genesis file gives them.

    Haskell: ``PParams ShelleyEra`` = ``ShelleyPParams Identity ShelleyEra``
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/PParams.hs:100-136),
    read through ``LegacyJSONPParams`` (Genesis.hs:400-422). Field names are
    the ``spp*`` record fields in snake_case.
    """

    tx_fee_per_byte: CoinPerByte
    tx_fee_fixed: CompactCoin
    max_bb_size: int
    max_tx_size: int
    max_bh_size: int
    key_deposit: CompactCoin
    pool_deposit: CompactCoin
    e_max: EpochInterval
    n_opt: int
    a0: NonNegativeInterval
    rho: UnitInterval
    tau: UnitInterval
    d: UnitInterval
    extra_entropy: Nonce
    protocol_version: ProtVer
    min_utxo_value: CompactCoin
    min_pool_cost: CompactCoin

    @classmethod
    def from_json(cls, v: object) -> ShelleyGenesisPParams:
        """``parseJSON :: LegacyJSONPParams`` (Genesis.hs:403-422), fields in this order.

        ``minUTxOValue`` and ``minPoolCost`` are ``.:? ... .!= mempty`` (0).
        """
        o = a.with_object("ShelleyPParams", v)
        f = a.field
        zero = CompactCoin(0)
        return cls(
            tx_fee_per_byte=f(o, "minFeeA", CoinPerByte.from_json),
            tx_fee_fixed=f(o, "minFeeB", CompactCoin.from_json),
            max_bb_size=f(o, "maxBlockBodySize", _WORD32),
            max_tx_size=f(o, "maxTxSize", _WORD32),
            max_bh_size=f(o, "maxBlockHeaderSize", _WORD16),
            key_deposit=f(o, "keyDeposit", CompactCoin.from_json),
            pool_deposit=f(o, "poolDeposit", CompactCoin.from_json),
            e_max=f(o, "eMax", EpochInterval.from_json),
            n_opt=f(o, "nOpt", _WORD16),
            a0=f(o, "a0", NonNegativeInterval.from_json),
            rho=f(o, "rho", UnitInterval.from_json),
            tau=f(o, "tau", UnitInterval.from_json),
            d=f(o, "decentralisationParam", UnitInterval.from_json),
            extra_entropy=_nonce(f(o, "extraEntropy", _value)),
            protocol_version=f(o, "protocolVersion", ProtVer.from_json),
            min_utxo_value=_or(a.field_maybe(o, "minUTxOValue", CompactCoin.from_json), zero),
            min_pool_cost=_or(a.field_maybe(o, "minPoolCost", CompactCoin.from_json), zero),
        )


def _or[T](x: T | None, default: T) -> T:
    return default if x is None else x


# ---------------------------------------------------------------------------
# Genesis delegates, staking, extra config
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GenDelegPair:
    """``GenDelegPair {genDelegKeyHash, genDelegVrfHash}``: a genesis delegate.

    Haskell: ``Cardano.Ledger.Hashes.GenDelegPair``; JSON ``delegate`` and
    ``vrf`` (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Hashes.hs:267-272).
    """

    delegate: bytes
    vrf: bytes

    @classmethod
    def from_json(cls, v: object) -> GenDelegPair:
        o = a.with_object("GenDelegPair", v)
        return cls(
            delegate=a.field(o, "delegate", parse_hash(_KEY_HASH)),
            vrf=a.field(o, "vrf", parse_hash(_VRF_KEY_HASH)),
        )


def _addr_key(text: str) -> bytes:
    """``FromJSONKey Addr`` = ``parseAddr`` (Address.hs:244-262): hex, then ``decodeAddr``.

    Only the hex step is checked here; ``decodeAddr`` is m7.1.4's (see the
    module docstring).
    """
    if not re.fullmatch(r"(?:[0-9a-fA-F]{2})*", text):
        raise a.JsonParseError(
            "Addresses are expected in hex encoding for now: " + a.show_text(_b16_error(text))
        )
    return bytes.fromhex(text)


def _b16_error(text: str) -> str:
    """``Base16.decode``'s ``Left`` text (base16-bytestring 1.0)."""
    for i, ch in enumerate(text):
        if ch not in "0123456789abcdefABCDEF":
            return f"invalid character at offset: {i}"
    return "invalid bytestring size"


def _raw(v: object) -> object:
    """A JSON value kept undecoded (see the module docstring)."""
    return v


_KEY_HASH_KEY = parse_hash_key(_KEY_HASH)


@dataclass(frozen=True, slots=True)
class ShelleyGenesisStaking:
    """Genesis stake pools and delegations (test networks).

    ``pools`` maps the pool key hash to its ``StakePoolParams`` (kept as JSON),
    ``stake`` a staking key hash to the pool key hash; both in key order.

    Haskell: ``ShelleyGenesisStaking`` (Genesis.hs:170-188, 526-531).
    """

    pools: tuple[tuple[bytes, object], ...]
    stake: tuple[tuple[bytes, bytes], ...]

    @classmethod
    def from_json(cls, v: object) -> ShelleyGenesisStaking:
        o = a.with_object("ShelleyGenesisStaking", v)
        return cls(
            pools=a.field(o, "pools", parse_list_map(_KEY_HASH_KEY, _raw)),
            stake=a.field(o, "stake", parse_list_map(_KEY_HASH_KEY, parse_hash(_KEY_HASH))),
        )


@dataclass(frozen=True, slots=True)
class ShelleyExtraConfig:
    """``ShelleyExtraConfig``: streamed or embedded initial funds, pools, delegations.

    Haskell: Genesis.hs:212-260 (each field ``.:? ... .!= NoInjection``).
    """

    initial_funds: InjectionData
    stake_pools: InjectionData
    stake_credentials: InjectionData

    @classmethod
    def from_json(cls, v: object) -> ShelleyExtraConfig:
        o = a.with_object("ShelleyExtraConfig", v)
        funds = parse_injection_data(_addr_key, Coin.from_json)
        pools = parse_injection_data(_KEY_HASH_KEY, _raw)
        creds = parse_injection_data(_KEY_HASH_KEY, parse_hash(_KEY_HASH))
        return cls(
            initial_funds=_or(a.field_maybe(o, "initialFunds", funds), NoInjection()),
            stake_pools=_or(a.field_maybe(o, "stakePools", pools), NoInjection()),
            stake_credentials=_or(a.field_maybe(o, "stakeCredentials", creds), NoInjection()),
        )


# ---------------------------------------------------------------------------
# ShelleyGenesis
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ShelleyGenesis:
    """The Shelley genesis file, typed.

    Field names are the Haskell ``sg*`` record fields in snake_case
    (Genesis.hs:304-325). ``sg_security_param`` is the ``NonZero Word64`` as an
    ``int`` (never 0: the decoder refuses it), as ``Globals`` keeps it
    (``vibe.cardano.ledger.core.base_types.Globals``). ``sg_initial_funds`` maps
    address bytes to coins, in key order (``ListMap Addr Coin``).
    """

    sg_system_start: datetime
    sg_network_magic: int
    sg_network_id: Network
    sg_active_slots_coeff: PositiveUnitInterval
    sg_security_param: int
    sg_epoch_length: int
    sg_slots_per_kes_period: int
    sg_max_kes_evolutions: int
    sg_slot_length: NominalDiffTimeMicro
    sg_update_quorum: int
    sg_max_lovelace_supply: int
    sg_protocol_params: ShelleyGenesisPParams
    sg_gen_delegs: dict[bytes, GenDelegPair]
    sg_initial_funds: tuple[tuple[bytes, Coin], ...]
    sg_staking: ShelleyGenesisStaking
    sg_extra_config: ShelleyExtraConfig | None

    @property
    def sg_active_slot_coeff(self) -> ActiveSlotCoeff:
        """``sgActiveSlotCoeff = mkActiveSlotCoeff . sgActiveSlotsCoeff`` (Genesis.hs:342-343)."""
        return mk_active_slot_coeff(self.sg_active_slots_coeff)

    @classmethod
    def from_json(cls, v: object) -> ShelleyGenesis:
        return shelley_genesis_from_json(v)


def shelley_genesis_from_json(v: object) -> ShelleyGenesis:
    """``parseJSON :: ShelleyGenesis`` (Genesis.hs:494-517), every field in Haskell's order.

    Raises :class:`vibe.cardano.ledger.core._aeson.JsonParseError` with aeson's
    message and path (``eitherDecodeStrict'`` renders it with
    :func:`vibe.cardano.ledger.core._aeson.format_error`).
    """
    o = a.with_object("ShelleyGenesis", v)
    f = a.field
    return ShelleyGenesis(
        sg_system_start=f(o, "systemStart", parse_utc_time),
        sg_network_magic=f(o, "networkMagic", _WORD32),
        sg_network_id=f(o, "networkId", _network),
        sg_active_slots_coeff=f(o, "activeSlotsCoeff", PositiveUnitInterval.from_json),
        sg_security_param=f(o, "securityParam", _non_zero_word64),
        sg_epoch_length=f(o, "epochLength", _WORD64),
        sg_slots_per_kes_period=f(o, "slotsPerKESPeriod", _WORD64),
        sg_max_kes_evolutions=f(o, "maxKESEvolutions", _WORD64),
        sg_slot_length=f(o, "slotLength", NominalDiffTimeMicro.from_json),
        sg_update_quorum=f(o, "updateQuorum", _WORD64),
        sg_max_lovelace_supply=f(o, "maxLovelaceSupply", _WORD64),
        sg_protocol_params=f(o, "protocolParams", ShelleyGenesisPParams.from_json),
        sg_gen_delegs=f(o, "genDelegs", parse_map(_KEY_HASH_KEY, GenDelegPair.from_json)),
        sg_initial_funds=f(o, "initialFunds", parse_list_map(_addr_key, Coin.from_json)),
        sg_staking=_or(
            a.field_maybe(o, "staking", ShelleyGenesisStaking.from_json),
            ShelleyGenesisStaking((), ()),
        ),
        sg_extra_config=a.field_maybe(o, "extraConfig", ShelleyExtraConfig.from_json),
    )
