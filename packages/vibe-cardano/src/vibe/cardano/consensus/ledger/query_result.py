"""LocalStateQuery top-level ``Query`` *results*: ``encodeResult``/``decodeResult`` (m7.8.12a).

Haskell, at the cardano-node 11.2.4 pins:

* ``instance SerialiseResult blk Query`` (ouroboros-consensus 88ae3dbc,
  vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
  Ouroboros/Consensus/Ledger/Query.hs:511-538): ``BlockQuery`` results go to
  ``encodeBlockQueryResult`` (for the Cardano block the hard fork one,
  :mod:`vibe.cardano.consensus.hardfork.combinator.serialise_query_result`),
  ``GetSystemStart`` and ``GetChainBlockNo`` to ``toCBOR``, ``GetChainPoint``
  to ``encodePoint encode``, ``DebugLedgerConfig`` to ``encodeNodeToClient``
  of the ``LedgerConfig``;
* ``ToCBOR``/``FromCBOR UTCTime`` (cardano-base c42ce806,
  vendor/cardano-base/cardano-binary/src/Cardano/Binary/ToCBOR.hs:831-839,
  FromCBOR.hs:622-632), behind ``newtype SystemStart`` (``deriving newtype
  ToCBOR``, cardano-slotting Cardano/Slotting/Time.hs:61-66);
* ``ToCBOR (WithOrigin t) = encode``, the GHC-generic ``Serialise`` of ``data
  WithOrigin t = Origin | At !t`` (cardano-slotting Cardano/Slotting/Slot.hs:53-71),
  over ``BlockNo``'s ``Serialise Word64`` (Cardano/Slotting/Block.hs:22-32);
* ``encodePoint``/``decodePoint`` (ouroboros-network f4bf3dd0,
  ouroboros-network/api/lib/Ouroboros/Network/Block.hs:408-427) with
  ``OneEraHash``'s ``Serialise ShortByteString`` (any length;
  HardFork/Combinator/AcrossEras.hs:436-437).

``DebugLedgerConfig``'s result needs the per-era ``LedgerConfig`` encoders and
is part b (m7.8.12b).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from vibe.cardano.binary.decoder import enforce_size
from vibe.cardano.binary.decoding import MIN_VERSION, Decoder
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.consensus.blockchain_time import SystemStart
from vibe.cardano.consensus.ledger.query import (
    BlockQuery,
    DebugLedgerConfig,
    GetChainBlockNo,
    GetChainPoint,
    GetSystemStart,
    Query,
)
from vibe.cardano.network.block import ORIGIN, Origin, PointOrOrigin, encode_point, read_point

__all__ = [
    "UTCTime",
    "decode_result",
    "decode_utc_time",
    "decode_with_origin_block_no",
    "encode_result",
    "encode_result_into",
    "encode_utc_time_into",
    "encode_with_origin_block_no_into",
    "from_ordinal_date",
    "is_leap_year",
    "system_start_of_utc_time",
    "utc_time_of_system_start",
]

_PICO = 10**12
_MICRO_PS = 10**6
_SECONDS_PER_DAY = 86_400


# ---------------------------------------------------------------------------
# UTCTime (the time library, as cardano-binary writes it)
# ---------------------------------------------------------------------------


def is_leap_year(year: int) -> bool:
    """``isLeapYear`` of the proleptic Gregorian calendar (time, Data.Time.Calendar.OrdinalDate).

    ``mod`` is Haskell's (floored), as Python's ``%`` is, so negative years
    follow the same rule.
    """
    return year % 4 == 0 and (year % 400 == 0 or year % 100 != 0)


def _days_in_year(year: int) -> int:
    return 366 if is_leap_year(year) else 365


@dataclass(frozen=True, slots=True)
class UTCTime:
    """A ``Data.Time.UTCTime``: a ``Day`` and a ``DiffTime`` since midnight.

    The ``Day`` is held as its ISO 8601 ordinal date (``toOrdinalDate``),
    ``day_of_year`` in ``1 .. 365`` (``366`` in a leap year), which maps one to
    one onto Haskell's ``ModifiedJulianDay``; ``day_time_ps`` is the
    ``DiffTime`` in picoseconds (``diffTimeToPicoseconds``), any ``Integer``,
    as ``picosecondsToDiffTime`` does not range-check. Equality is Haskell's
    derived ``Eq`` on the two fields.
    """

    year: int
    day_of_year: int
    day_time_ps: int

    def __post_init__(self) -> None:
        if not 1 <= self.day_of_year <= _days_in_year(self.year):
            raise ValueError(
                f"UTCTime: day {self.day_of_year} is not in year {self.year}; "
                "use from_ordinal_date to clip it as Haskell does"
            )


def from_ordinal_date(year: int, day_of_year: int, day_time_ps: int) -> UTCTime:
    """``UTCTime (fromOrdinalDate year dayOfYear) (picosecondsToDiffTime ps)``.

    ``fromOrdinalDate`` clips an invalid day number to ``1 .. 365`` (or
    ``366``), as the time library documents it.
    """
    day = min(max(day_of_year, 1), _days_in_year(year))
    return UTCTime(year, day, day_time_ps)


def encode_utc_time_into(e: Encoder, t: UTCTime) -> None:
    """``toCBOR (UTCTime day timeOfDay)``: ``[encodeInteger year, encodeInt dayOfYear, encodeInteger ps]``.

    Haskell: cardano-binary ToCBOR.hs:831-839.
    """
    e.encode_list_len(3)
    e.encode_integer(t.year)
    e.encode_int(t.day_of_year)
    e.encode_integer(t.day_time_ps)


def decode_utc_time(d: Decoder) -> UTCTime:
    """``fromCBOR :: UTCTime``: ``enforceSize "UTCTime" 3``, ``decodeInteger``, ``decodeInt``, ``decodeInteger``.

    The day is clipped by ``fromOrdinalDate``. Haskell: cardano-binary
    FromCBOR.hs:622-632.
    """
    enforce_size(d, "UTCTime", 3)
    year = d.decode_integer()
    day = d.decode_int()
    ps = d.decode_integer()
    return from_ordinal_date(year, day, ps)


def utc_time_of_system_start(start: SystemStart) -> UTCTime:
    """The ``UTCTime`` inside a :class:`SystemStart` (``getSystemStart``, Time.hs:61).

    Exact: a ``datetime`` holds microseconds, a ``DiffTime`` picoseconds.
    """
    t = start.utc.astimezone(UTC)
    seconds = (t.hour * 60 + t.minute) * 60 + t.second
    return UTCTime(t.year, t.timetuple().tm_yday, seconds * _PICO + t.microsecond * _MICRO_PS)


def system_start_of_utc_time(t: UTCTime) -> SystemStart:
    """The :class:`SystemStart` of ``t``, when a ``datetime`` can hold it exactly.

    Raises ``ValueError`` (never rounds) for a year outside ``1 .. 9999``, a
    time of day that is negative, not under 24 hours (a leap second) or not a
    whole number of microseconds.
    """
    if not 1 <= t.year <= 9999:
        raise ValueError(f"UTCTime year {t.year} does not fit a datetime")
    if not 0 <= t.day_time_ps < _SECONDS_PER_DAY * _PICO or t.day_time_ps % _MICRO_PS:
        raise ValueError(f"UTCTime time of day {t.day_time_ps} ps does not fit a datetime")
    midnight = datetime(t.year, 1, 1, tzinfo=UTC) + timedelta(days=t.day_of_year - 1)
    return SystemStart(midnight + timedelta(microseconds=t.day_time_ps // _MICRO_PS))


# ---------------------------------------------------------------------------
# WithOrigin BlockNo (GHC-generic Serialise)
# ---------------------------------------------------------------------------


def encode_with_origin_block_no_into(e: Encoder, value: Origin | int) -> None:
    """``encode :: WithOrigin BlockNo``: ``[0]`` for ``Origin``, ``[1, blockNo]`` for ``At``.

    GHC-generic ``Serialise`` of a sum: ``encodeListLen (fields + 1)``, the
    constructor index as a ``Word``, then the fields; ``BlockNo`` is
    ``encodeWord64`` (cardano-slotting Slot.hs:53-71, Block.hs:22-32).
    """
    if isinstance(value, Origin):
        e.encode_list_len(1)
        e.encode_word(0)
        return
    e.encode_list_len(2)
    e.encode_word(1)
    e.encode_word64(value)


def decode_with_origin_block_no(d: Decoder) -> Origin | int:
    """``decode :: WithOrigin BlockNo`` by GHC-generic ``Serialise``.

    ``decodeListLen`` (0 fails ``Empty list encountered for sum type``), the
    constructor index as a ``Word`` (past ``At`` fails), then the length must
    be the field count plus one (``Number of fields mismatch:
    expected=<fields> got=<length>``) and ``At`` reads a ``Word64``. The same
    port, and the same texts, as ``WithOrigin SlotNo`` in
    ``vibe.cardano.consensus.protocol.praos``. Haskell: serialise 0.2.6.1's
    generic sum decoder, ``gdecode`` of ``GSerialiseDecode (f :+: g)``
    (vendor/serialise/serialise/src/Codec/Serialise/Class.hs:1631-1641), and
    ``fieldsForCon`` (Class.hs:1733-1734); see the gap entry.
    """
    n = d.decode_list_len()
    if n == 0:
        d.fail("Empty list encountered for sum type")
    tag = d.decode_word()
    if tag == 0:
        fields = 0
    elif tag == 1:
        fields = 1
    else:
        d.fail(f"WithOrigin: bad constructor number {tag}")
    if n - 1 != fields:
        d.fail(f"Number of fields mismatch: expected={fields} got={n}")
    if tag == 0:
        return ORIGIN
    return d.decode_word64()


# ---------------------------------------------------------------------------
# SerialiseResult blk Query (Ledger/Query.hs:511-538)
# ---------------------------------------------------------------------------


def _debug_ledger_config() -> NotImplementedError:
    return NotImplementedError(
        "m7.8.12b implements the DebugLedgerConfig result (encodeNodeToClient of the "
        "HardForkLedgerConfig: the per-era PerEraLedgerConfig encoders)"
    )


def encode_result_into(e: Encoder, query: Query, result: object, block_version: object) -> None:
    """``encodeResult codecConfig blockVersion query result`` (Ledger/Query.hs:518-527).

    ``block_version`` is the Cardano block's ``HardForkNodeToClientVersion``.
    ``GetSystemStart`` takes a :class:`UTCTime` (see
    :func:`utc_time_of_system_start`), ``GetChainBlockNo`` ``ORIGIN`` or a
    block number, ``GetChainPoint`` a point.
    """
    from vibe.cardano.consensus.hardfork.combinator.serialise_query_result import (
        encode_block_query_result_into,
    )

    match query:
        case BlockQuery(block_query):
            encode_block_query_result_into(e, block_query, result, block_version)  # type: ignore[arg-type]
        case GetSystemStart():
            if not isinstance(result, UTCTime):
                raise TypeError(f"GetSystemStart result must be a UTCTime: {result!r}")
            encode_utc_time_into(e, result)
        case GetChainBlockNo():
            encode_with_origin_block_no_into(e, result)  # type: ignore[arg-type]
        case GetChainPoint():
            e.encode_pre_encoded(encode_point(result))  # type: ignore[arg-type]
        case DebugLedgerConfig():
            raise _debug_ledger_config()
        case _:
            raise TypeError(f"not a Query: {query!r}")


def encode_result(query: Query, result: object, block_version: object) -> bytes:
    """The bytes of :func:`encode_result_into`."""
    e = Encoder(MIN_VERSION)
    encode_result_into(e, query, result, block_version)
    return e.result()


def decode_result(d: Decoder, query: Query, block_version: object) -> object:
    """``decodeResult codecConfig blockVersion query`` (Ledger/Query.hs:529-538).

    ``GetChainPoint`` is ``decodePoint decode``: ``[]`` or ``[slot, hash]``,
    any other length ``decodePoint: invalid tag``, and the hash a definite
    byte string of any length (``OneEraHash``).
    """
    from vibe.cardano.consensus.hardfork.combinator.serialise_query_result import (
        decode_block_query_result,
    )

    match query:
        case BlockQuery(block_query):
            return decode_block_query_result(d, block_query, block_version)  # type: ignore[arg-type]
        case GetSystemStart():
            return decode_utc_time(d)
        case GetChainBlockNo():
            return decode_with_origin_block_no(d)
        case GetChainPoint():
            point: PointOrOrigin = read_point(d, hash_size=None)
            return point
        case DebugLedgerConfig():
            raise _debug_ledger_config()
    raise TypeError(f"not a Query: {query!r}")
