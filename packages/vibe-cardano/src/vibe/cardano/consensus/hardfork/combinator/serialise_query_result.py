"""Node-to-client codec of the hard fork ``BlockQuery`` *results* (m7.8.12a; era results m7.8.13a).

Haskell, at ouroboros-consensus 88ae3dbc (cardano-node 11.2.4), ``C`` =
vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator:

* ``SerialiseBlockQueryResult (HardForkBlock xs) BlockQuery``
  (C/Serialisation/SerialiseNodeToClient.hs:494-524) with
  ``encodeQueryIfCurrentResult``/``decodeQueryIfCurrentResult`` (:526-560);
* ``encodeEitherMismatch``/``decodeEitherMismatch``
  (C/Serialisation/Common.hs:534-584; the HFC-enabled branches are
  :func:`vibe.cardano.consensus.hardfork.combinator.state.encode_either_mismatch_into`);
* ``encodeQueryAnytimeResult``/``decodeQueryAnytimeResult`` and
  ``encodeQueryHardForkResult``/``decodeQueryHardForkResult``
  (C/Ledger/Query.hs:571-590);
* ``mismatchFutureEra`` (C/AcrossEras.hs:480-487), ``futureEraException`` and
  ``disabledEraException`` (C/Serialisation/Common.hs:350-361).

The wire forms, with the HFC enabled (``CardanoNodeToClientVersion19``, the
only Cardano N2C version of 11.2.4):

* ``QueryIfCurrent``: ``[result]`` when the query's era is the ledger's,
  ``[[era, "Name"], [era, "Name"]]`` (query side, then ledger side) when not;
* ``QueryAnytime GetEraStart``: ``Serialise (Maybe Bound)``, ``[]`` or ``[bound]``;
* ``QueryHardFork GetInterpreter``: the ``Summary`` list;
  ``GetCurrentEra``: the ``EraIndex`` as a ``Word8``.

The era results inside a ``[result]``: Byron's ``encodeByronResult``
(Byron/Ledger/Ledger.hs:567-576) is DEFER-LOW and raises
``ByronBlockNotSupported``; Shelley through Conway are ``encodeShelleyResult``/
``decodeShelleyResult`` (Shelley/Ledger/Query.hs:891-981, through
``SerialiseBlockQueryResult (ShelleyBlock proto era)``,
Shelley/Node/Serialisation.hs), :mod:`vibe.cardano.consensus.shelley.query_result`
(m7.8.13a; the constructors a later m7.8.13 part ports raise
``NotImplementedError`` there); Dijkstra raises ``UnsupportedEra``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from vibe.cardano.binary.decoding import MIN_VERSION, Decoder
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.consensus.hardfork.cardano.eras import (
    DIJKSTRA_ERA_INDEX,
    ByronBlockNotSupported,
    CardanoEra,
    UnsupportedEra,
    era_name,
)
from vibe.cardano.consensus.hardfork.combinator.network_version import (
    EraNodeToClientDisabled,
    EraNodeToClientEnabled,
    HardForkNodeToClientDisabled,
    HardForkNodeToClientEnabled,
    HardForkNodeToClientVersion,
)
from vibe.cardano.consensus.hardfork.combinator.serialise_node_to_client import (
    HardForkEncoderDisabledEra,
    HardForkEncoderFutureEra,
    decode_era_index,
    encode_era_index,
)
from vibe.cardano.consensus.hardfork.combinator.state import (
    decode_either_mismatch_from,
    encode_either_mismatch_into,
)
from vibe.cardano.consensus.hardfork.history.qry import Interpreter
from vibe.cardano.consensus.hardfork.history.summary import (
    Bound,
    decode_bound_from,
    decode_summary_from,
    encode_bound_into,
    encode_summary_into,
)
from vibe.cardano.consensus.ledger.query import (
    EraBlockQuery,
    GetCurrentEra,
    GetEraStart,
    GetInterpreter,
    HardForkBlockQuery,
    MismatchEraInfo,
    QueryAnytime,
    QueryAnytimeQuery,
    QueryFootprint,
    QueryHardFork,
    QueryHardForkQuery,
    QueryIfCurrent,
    SingleEraInfo,
)
from vibe.cardano.consensus.shelley.query_result import (
    decode_shelley_result,
    encode_shelley_result_into,
)
from vibe.cardano.serialization.ns import NS_ERA_COUNT

__all__ = [
    "BYRON_GET_UPDATE_INTERFACE_STATE",
    "ByronGetUpdateInterfaceState",
    "CARDANO_ERA_COUNT",
    "decode_block_query_result",
    "decode_era_block_query_result",
    "decode_query_anytime_result",
    "decode_query_hard_fork_result",
    "encode_block_query_result",
    "encode_block_query_result_into",
    "encode_era_block_query_result_into",
    "encode_query_anytime_result_into",
    "encode_query_hard_fork_result_into",
    "mismatch_future_era",
]

CARDANO_ERA_COUNT = NS_ERA_COUNT
"""``lengthSList (Proxy @(CardanoEras c))``: 8 in 11.2.4, Dijkstra included.

``decode`` of an ``Interpreter (CardanoEras c)`` keeps at most this many era
summaries (``Serialise (Summary xs)``, History/Summary.hs:669-679)."""


# ---------------------------------------------------------------------------
# Byron's one BlockQuery (DEFER-LOW)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ByronGetUpdateInterfaceState:
    """Byron's only ``BlockQuery``; result ``UPI.State``.

    Haskell: ``GetUpdateInterfaceState :: BlockQuery ByronBlock QFNoTables
    UPI.State`` (ouroboros-consensus-cardano Byron/Ledger/Ledger.hs:242-243).
    Byron's query and result codecs are DEFER-LOW (m7.4.27): this constructor
    exists so a ``QueryIfCurrent`` of era 0 can be named, e.g. the
    ``Result_EraMismatchShelley`` example (Cardano/Examples.hs:425-427,
    489-493), whose ``Left`` never reads it.
    """

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


BYRON_GET_UPDATE_INTERFACE_STATE = ByronGetUpdateInterfaceState()


# ---------------------------------------------------------------------------
# The eras' own result codecs (CardanoEras)
# ---------------------------------------------------------------------------


def encode_era_block_query_result_into(
    e: Encoder, era_index: int, version: object, query: EraBlockQuery, result: object
) -> None:
    """``encodeBlockQueryResult`` of the era at ``era_index``, at its block version.

    Byron (``encodeByronResult``, Byron/Ledger/Ledger.hs:567-569) is DEFER-LOW;
    Shelley through Conway are ``encodeShelleyResult v`` at the era's
    ``ShelleyNodeToClientVersion`` (Shelley/Ledger/Query.hs:891-935, via
    Shelley/Node/Serialisation.hs): :func:`encode_shelley_result_into`;
    Dijkstra is the upgrade track.
    """
    if era_index == CardanoEra.BYRON:
        raise ByronBlockNotSupported("query result")
    if era_index == DIJKSTRA_ERA_INDEX:
        raise UnsupportedEra(era_name(DIJKSTRA_ERA_INDEX))
    encode_shelley_result_into(e, version, CardanoEra(era_index), query, result)  # type: ignore[arg-type]


def decode_era_block_query_result(
    d: Decoder, era_index: int, version: object, query: EraBlockQuery
) -> object:
    """``decodeBlockQueryResult`` of the era at ``era_index``; see :func:`encode_era_block_query_result_into`.

    Byron's is ``decodeByronResult`` (Byron/Ledger/Ledger.hs:571-576); Shelley
    through Conway ``decodeShelleyResult v`` (Shelley/Ledger/Query.hs:937-981):
    :func:`decode_shelley_result`.
    """
    if era_index == CardanoEra.BYRON:
        raise ByronBlockNotSupported("query result")
    if era_index == DIJKSTRA_ERA_INDEX:
        raise UnsupportedEra(era_name(DIJKSTRA_ERA_INDEX))
    return decode_shelley_result(d, version, CardanoEra(era_index), query)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# QueryAnytime and QueryHardFork results (C/Ledger/Query.hs:571-590)
# ---------------------------------------------------------------------------


def encode_query_anytime_result_into(
    e: Encoder, query: QueryAnytimeQuery, result: Bound | None
) -> None:
    """``encodeQueryAnytimeResult GetEraStart = encode`` (C/Ledger/Query.hs:571-572).

    The result is ``Maybe Bound`` through ``Codec.Serialise``: ``Nothing`` is
    ``encodeListLen 0``, ``Just b`` is ``encodeListLen 1`` then ``b``
    (``Serialise (Maybe a)``, serialise Codec/Serialise/Class.hs); the
    ``Bound`` is its 4-field ``[time, slot, epoch, nextPerasRound]``
    (History/Summary.hs:573-581).
    """
    match query:
        case GetEraStart():
            if result is None:
                e.encode_list_len(0)
                return
            e.encode_list_len(1)
            buf = bytearray()
            encode_bound_into(buf, result)
            e.encode_pre_encoded(bytes(buf))
        case _:
            raise TypeError(f"not a QueryAnytime: {query!r}")


def decode_query_anytime_result(d: Decoder, query: QueryAnytimeQuery) -> Bound | None:
    """``decodeQueryAnytimeResult GetEraStart = decode`` (C/Ledger/Query.hs:574-575).

    ``Serialise (Maybe a)`` decode: ``decodeListLen``, 0 is ``Nothing``, 1 is
    ``Just`` and the ``Bound`` (3 or 4 fields, History/Summary.hs:583-601),
    anything else fails ``unknown tag``.
    """
    match query:
        case GetEraStart():
            n = d.decode_list_len()
            if n == 0:
                return None
            if n == 1:
                return decode_bound_from(d)
            d.fail("unknown tag")
    raise TypeError(f"not a QueryAnytime: {query!r}")


def encode_query_hard_fork_result_into(
    e: Encoder, query: QueryHardForkQuery, result: object
) -> None:
    """``encodeQueryHardForkResult``: ``encode`` of the ``Interpreter`` or the ``EraIndex``.

    ``GetInterpreter`` is the ``Summary``'s list of era summaries
    (``Serialise (Interpreter xs)``, History/Qry.hs:558; Summary.hs:630-631);
    ``GetCurrentEra`` is the era's position as a ``Word8``
    (Abstract/SingleEraBlock.hs:177-178). Haskell: C/Ledger/Query.hs:577-582.
    """
    match query:
        case GetInterpreter():
            if not isinstance(result, Interpreter):
                raise TypeError(f"GetInterpreter result must be an Interpreter: {result!r}")
            buf = bytearray()
            encode_summary_into(buf, result.summary)
            e.encode_pre_encoded(bytes(buf))
        case GetCurrentEra():
            encode_era_index(e, result)  # type: ignore[arg-type]
        case _:
            raise TypeError(f"not a QueryHardFork: {query!r}")


def decode_query_hard_fork_result(d: Decoder, query: QueryHardForkQuery) -> object:
    """``decodeQueryHardForkResult``: ``decode`` of the ``Interpreter`` or the ``EraIndex``.

    The ``Interpreter`` keeps at most :data:`CARDANO_ERA_COUNT` summaries; an
    ``EraIndex`` at or past it fails ``EraIndex: invalid index <i>``
    (SingleEraBlock.hs:179-183). Haskell: C/Ledger/Query.hs:584-590.
    """
    match query:
        case GetInterpreter():
            return Interpreter(decode_summary_from(d, CARDANO_ERA_COUNT))
        case GetCurrentEra():
            return decode_era_index(d)
    raise TypeError(f"not a QueryHardFork: {query!r}")


# ---------------------------------------------------------------------------
# The hard fork BlockQuery result (SerialiseNodeToClient.hs:494-560)
# ---------------------------------------------------------------------------


def mismatch_future_era(mismatch: MismatchEraInfo) -> SingleEraInfo:
    """``mismatchFutureEra``: the side of a mismatch that is not in the first era.

    Haskell: ``mismatchFutureEra = either id (hmap getLedgerEraInfo) .
    Match.mismatchNotFirst . getMismatchEraInfo`` (C/AcrossEras.hs:480-487).
    ``mismatchNotFirst`` walks the eras until one side sits at the current
    one (``ML``: the query side, so the ledger side is returned; ``MR``: the
    ledger side, so the query side is returned; ``MS``: both later, recurse;
    sop-extras Data/SOP/Match.hs:240-247 as it stood in the ouroboros-consensus
    tree before 61cf7744c extracted it). That is the side with the larger era
    index.
    """
    if mismatch.other_era_index > mismatch.ledger_era_index:
        return mismatch.other_era
    return mismatch.ledger_era


def _query_if_current_era(query: QueryIfCurrent) -> int:
    if not 0 <= query.era_index < NS_ERA_COUNT:
        raise ValueError(f"QueryIfCurrent: no era at index {query.era_index}")
    return query.era_index


def encode_block_query_result_into(
    e: Encoder,
    query: HardForkBlockQuery,
    result: object,
    version: HardForkNodeToClientVersion,
) -> None:
    """``encodeBlockQueryResult`` of ``HardForkBlock xs`` (SerialiseNodeToClient.hs:498-512).

    ``QueryIfCurrent``: ``encodeEitherMismatch version`` (Common.hs:534-560)
    around the era's result; a :class:`MismatchEraInfo` ``result`` is the
    ``Left``.

    * HFC enabled: ``[result]`` with ``encodeQueryIfCurrentResult`` (:526-545):
      an era disabled at this version throws
      :class:`HardForkEncoderDisabledEra` (``qryDisabledEra``); a ``Left`` is
      ``[NS query side, NS ledger side]`` and never runs the era encoder.
    * HFC disabled: the first era's result unwrapped (``QZ``); a later era's
      query throws :class:`HardForkEncoderFutureEra` for the query's era
      (``hardForkQueryInfo``, C/Ledger/Query.hs:608-617); a ``Left`` throws it
      for :func:`mismatch_future_era` (Common.hs:544-545).

    ``QueryAnytime`` and ``QueryHardFork`` results carry no envelope and
    ignore the version (:511-512).
    """
    match query:
        case QueryIfCurrent(_, era_query):
            era_index = _query_if_current_era(query)
            match version:
                case HardForkNodeToClientDisabled(v0):
                    if isinstance(result, MismatchEraInfo):
                        raise HardForkEncoderFutureEra(mismatch_future_era(result).single_era_name)
                    if era_index != 0:
                        raise HardForkEncoderFutureEra(era_name(era_index))
                    encode_era_block_query_result_into(e, 0, v0, era_query, result)
                case HardForkNodeToClientEnabled(_, era_versions):

                    def enc(buf: bytearray, a: object) -> None:
                        match era_versions[era_index]:
                            case EraNodeToClientEnabled(v):
                                inner = Encoder(MIN_VERSION)
                                encode_era_block_query_result_into(
                                    inner, era_index, v, era_query, a
                                )
                                buf += inner.result()
                            case EraNodeToClientDisabled():
                                raise HardForkEncoderDisabledEra(era_name(era_index))

                    buf = bytearray()
                    encode_either_mismatch_into(buf, enc, result)
                    e.encode_pre_encoded(bytes(buf))
                case _:
                    raise TypeError(f"not a HardForkNodeToClientVersion: {version!r}")
        case QueryAnytime(anytime, _):
            encode_query_anytime_result_into(e, anytime, result)  # type: ignore[arg-type]
        case QueryHardFork(hard_fork):
            encode_query_hard_fork_result_into(e, hard_fork, result)
        case _:
            raise TypeError(f"not a hard fork BlockQuery: {query!r}")


def encode_block_query_result(
    query: HardForkBlockQuery, result: object, version: HardForkNodeToClientVersion
) -> bytes:
    """The bytes of :func:`encode_block_query_result_into`."""
    e = Encoder(MIN_VERSION)
    encode_block_query_result_into(e, query, result, version)
    return e.result()


def decode_block_query_result(
    d: Decoder, query: HardForkBlockQuery, version: HardForkNodeToClientVersion
) -> object:
    """``decodeBlockQueryResult`` of ``HardForkBlock xs`` (SerialiseNodeToClient.hs:514-524).

    ``QueryIfCurrent``: ``decodeEitherMismatch version`` (Common.hs:562-584).

    * HFC enabled: ``decodeListLen``; 1 is the era's result
      (``decodeQueryIfCurrentResult``, :547-560: an era disabled at this
      version fails with ``show`` of :class:`HardForkEncoderDisabledEra`); 2 is
      the two era names (``dispatchDecoderErr: unexpected match`` for the same
      era twice); anything else fails ``dispatchDecoderErr: invalid tag <n>``.
    * HFC disabled: the first era's result decoder on the bare bytes; a later
      era's query throws :class:`HardForkEncoderFutureEra` (a Haskell
      ``throw``, not a decoder ``fail``).

    ``QueryAnytime`` and ``QueryHardFork`` ignore the version.
    """
    match query:
        case QueryIfCurrent(_, era_query):
            era_index = _query_if_current_era(query)
            match version:
                case HardForkNodeToClientDisabled(v0):
                    if era_index != 0:
                        raise HardForkEncoderFutureEra(era_name(era_index))
                    return decode_era_block_query_result(d, 0, v0, era_query)
                case HardForkNodeToClientEnabled(_, era_versions):

                    def dec(d_: Decoder) -> object:
                        match era_versions[era_index]:
                            case EraNodeToClientEnabled(v):
                                return decode_era_block_query_result(d_, era_index, v, era_query)
                            case EraNodeToClientDisabled():
                                d_.fail(
                                    HardForkEncoderDisabledEra(era_name(era_index)).haskell_show()
                                )
                        raise TypeError(f"not an EraNodeToClientVersion at era {era_index}")

                    return decode_either_mismatch_from(d, dec)
            raise TypeError(f"not a HardForkNodeToClientVersion: {version!r}")
        case QueryAnytime(anytime, _):
            return decode_query_anytime_result(d, anytime)
        case QueryHardFork(hard_fork):
            return decode_query_hard_fork_result(d, hard_fork)
    raise TypeError(f"not a hard fork BlockQuery: {query!r}")
