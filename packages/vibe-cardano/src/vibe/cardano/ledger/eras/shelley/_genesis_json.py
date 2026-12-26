"""The JSON decoders of :mod:`vibe.cardano.ledger.eras.shelley.genesis` (its ``FromJSON`` instances).

Kept out of the contract module, which may import only the standard library
and other contracts (rework plan §2.1); the contract's ``from_json`` methods
import these lazily. Haskell references are in the contract's docstring.
"""

from __future__ import annotations

import calendar
import math
import re
from datetime import UTC, datetime, timedelta
from fractions import Fraction

from vibe.cardano.ledger.core import _aeson as a
from vibe.cardano.ledger.core._ledger_json import (
    parse_key_hash,
    parse_key_hash_key,
    parse_network,
    parse_stake_pool_params,
    parse_vrf_key_hash,
)
from vibe.cardano.ledger.core.base_types import (
    EpochInterval,
    Nonce,
    NonNegativeInterval,
    NonZero,
    PositiveUnitInterval,
    ProtVer,
    UnitInterval,
)
from vibe.cardano.ledger.core.coin import Coin, CoinPerByte, CompactCoin
from vibe.cardano.ledger.core.genesis_json import (
    base16_decode,
    parse_hash,
    parse_injection_data,
    parse_list_map,
    parse_map,
    parse_word,
)
from vibe.cardano.ledger.core.keys import GenDelegPair
from vibe.cardano.ledger.eras.shelley.genesis import (
    NoInjection,
    NominalDiffTimeMicro,
    ShelleyExtraConfig,
    ShelleyGenesis,
    ShelleyGenesisPParams,
    ShelleyGenesisStaking,
)

_WORD64 = parse_word(64)


_WORD32 = parse_word(32)


_WORD16 = parse_word(16)


def nominal_diff_time_micro_from_json(v: object) -> NominalDiffTimeMicro:
    if not a._is_number(v):
        raise a.JsonParseError(
            f"parsing Fixed failed, expected Number, but encountered {a._kind(v)}"
        )
    c, e = a.scientific(v)
    r = Fraction(c) * Fraction(10) ** e
    return NominalDiffTimeMicro(math.floor(r * 1_000_000))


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


def shelley_genesis_p_params_from_json(v: object) -> ShelleyGenesisPParams:
    """``parseJSON :: LegacyJSONPParams`` (Genesis.hs:403-422), fields in this order.

    ``minUTxOValue`` and ``minPoolCost`` are ``.:? ... .!= mempty`` (0).
    """
    o = a.with_object("ShelleyPParams", v)
    f = a.field
    zero = CompactCoin(0)
    return ShelleyGenesisPParams(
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


def gen_deleg_pair_from_json(v: object) -> GenDelegPair:
    """``parseJSON :: GenDelegPair``: ``delegate``, then ``vrf`` (Hashes.hs:267-272)."""
    o = a.with_object("GenDelegPair", v)
    return GenDelegPair(
        key_hash=a.field(o, "delegate", parse_key_hash),
        vrf_hash=a.field(o, "vrf", parse_vrf_key_hash),
    )


def parse_addr_key(text: str) -> bytes:
    """``FromJSONKey Addr`` = ``parseAddr`` (Address.hs:244-262): hex, then ``decodeAddr``.

    The address is kept as ``serialiseAddr`` of the decoded value (the compact
    bytes the UTxO holds, normalised as Haskell's re-serialisation is: a pointer
    written with a non-minimal varint comes back minimal); a ``decodeAddr``
    failure is the parser's ``fail`` text.
    """
    from vibe.cardano.binary.decoding import DecoderErrorCustom
    from vibe.cardano.ledger.core.address import decode_addr, serialise_addr

    if not re.fullmatch(r"(?:[0-9a-fA-F]{2})*", text):
        raise a.JsonParseError(
            "Addresses are expected in hex encoding for now: " + a.show_text(_b16_error(text))
        )
    try:
        addr = decode_addr(bytes.fromhex(text))
    except DecoderErrorCustom as e:
        raise a.JsonParseError(e.message) from e
    return serialise_addr(addr)


def _b16_error(text: str) -> str:
    """``Base16.decode``'s ``Left`` text (base16-bytestring 1.0.2.0, on the UTF-8 bytes).

    :func:`vibe.cardano.ledger.core.genesis_json.base16_decode`: the size is
    checked before the characters, and the offset counts bytes.
    """
    try:
        base16_decode(text)
    except a.JsonParseError as e:
        return e.message
    raise AssertionError(f"{text!r} is valid base16")


_KEY_HASH_KEY = parse_key_hash_key


def shelley_genesis_staking_from_json(v: object) -> ShelleyGenesisStaking:
    o = a.with_object("ShelleyGenesisStaking", v)
    return ShelleyGenesisStaking(
        sgs_pools=a.field(o, "pools", parse_list_map(_KEY_HASH_KEY, parse_stake_pool_params)),
        sgs_stake=a.field(o, "stake", parse_list_map(_KEY_HASH_KEY, parse_key_hash)),
    )


def shelley_extra_config_from_json(v: object) -> ShelleyExtraConfig:
    o = a.with_object("ShelleyExtraConfig", v)
    funds = parse_injection_data(parse_addr_key, Coin.from_json)
    pools = parse_injection_data(_KEY_HASH_KEY, parse_stake_pool_params)
    creds = parse_injection_data(_KEY_HASH_KEY, parse_key_hash)
    return ShelleyExtraConfig(
        sec_initial_funds=_or(a.field_maybe(o, "initialFunds", funds), NoInjection()),
        sec_stake_pools=_or(a.field_maybe(o, "stakePools", pools), NoInjection()),
        sec_stake_credentials=_or(a.field_maybe(o, "stakeCredentials", creds), NoInjection()),
    )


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
        sg_network_id=f(o, "networkId", parse_network),
        sg_active_slots_coeff=f(o, "activeSlotsCoeff", PositiveUnitInterval.from_json),
        sg_security_param=f(o, "securityParam", _non_zero_word64),
        sg_epoch_length=f(o, "epochLength", _WORD64),
        sg_slots_per_kes_period=f(o, "slotsPerKESPeriod", _WORD64),
        sg_max_kes_evolutions=f(o, "maxKESEvolutions", _WORD64),
        sg_slot_length=f(o, "slotLength", NominalDiffTimeMicro.from_json),
        sg_update_quorum=f(o, "updateQuorum", _WORD64),
        sg_max_lovelace_supply=f(o, "maxLovelaceSupply", _WORD64),
        sg_protocol_params=f(o, "protocolParams", ShelleyGenesisPParams.from_json),
        sg_gen_delegs=f(o, "genDelegs", parse_map(_KEY_HASH_KEY, gen_deleg_pair_from_json)),
        sg_initial_funds=f(o, "initialFunds", parse_list_map(parse_addr_key, Coin.from_json)),
        sg_staking=_or(
            a.field_maybe(o, "staking", ShelleyGenesisStaking.from_json),
            ShelleyGenesisStaking((), ()),
        ),
        sg_extra_config=a.field_maybe(o, "extraConfig", ShelleyExtraConfig.from_json),
    )
