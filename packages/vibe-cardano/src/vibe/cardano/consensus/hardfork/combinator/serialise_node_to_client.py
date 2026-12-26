"""Node-to-client codec of the hard fork ``BlockQuery`` (``QueryIfCurrent``/``QueryAnytime``/``QueryHardFork``).

Haskell, at ouroboros-consensus 88ae3dbc (cardano-node 11.2.4), ``C`` =
vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator:

* ``SerialiseNodeToClient (HardForkBlock xs) (SomeBlockQuery (BlockQuery
  (HardForkBlock xs)))`` (C/Serialisation/SerialiseNodeToClient.hs:419-488),
  with ``encodeQueryHardFork``/``decodeQueryHardFork`` (:394-417) and the
  per-era ``dispatchEncoder``/``dispatchDecoder`` (:224-291);
* ``Serialise (Some QueryAnytime)`` (C/Ledger/Query.hs:557-569) and
  ``Serialise (EraIndex xs)`` (C/Abstract/SingleEraBlock.hs:177-183);
* ``blockQueryIsSupportedOnVersion`` of ``HardForkBlock xs``
  (C/Ledger/Query.hs:250-266);
* ``HardForkEncoderException`` (C/Serialisation/Common.hs:326-361);
* the generic ``dispatchEncoder``/``dispatchDecoder`` and
  ``dispatchEncoderErr``/``dispatchDecoderErr`` (:224-322) and the
  ``HardForkApplyTxErr xs`` instance (:380-388), the LocalTxSubmission
  ``MsgRejectTx`` payload (m7.8.10a), at the end of this module;
* ``SerialiseNodeToClient (HardForkBlock xs) SlotNo`` (:376-381), the
  LocalTxMonitor ``MsgAcquired`` payload (m7.8.11a): :func:`encode_slot_no`
  and :func:`decode_slot_no`, the very end of this module.

With the HFC enabled (``CardanoNodeToClientVersion19``) the wire forms are
``[0, NS]`` for ``QueryIfCurrent`` (the ``NS`` is ``[era_index, era query]``,
:mod:`vibe.cardano.serialization.ns`), ``[1, [0], era_index]`` for
``QueryAnytime GetEraStart`` and ``[2, [0 | 1]]`` for ``QueryHardFork
GetInterpreter | GetCurrentEra``. With it disabled only the first era's own
query encoding is sent.

The per-era query codecs of ``CardanoEras``: Byron's ``decodeByronQuery``
(Byron/Ledger/Ledger.hs:556-565) is DEFER-LOW (m7.4.27) and raises
``ByronBlockNotSupported``; Shelley through Conway are
:mod:`vibe.cardano.consensus.shelley.query`; Dijkstra raises
``UnsupportedEra`` (upgrade track), although Haskell's V19 enables it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from vibe.cardano.binary.decoder import enforce_size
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
    EraNodeToClientVersion,
    HardForkNodeToClientDisabled,
    HardForkNodeToClientEnabled,
    HardForkNodeToClientVersion,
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
    QueryHardFork,
    QueryHardForkQuery,
    QueryIfCurrent,
)
from vibe.cardano.consensus.shelley import query as shelley_query
from vibe.cardano.serialization.ns import NS_ERA_COUNT

if TYPE_CHECKING:
    from vibe.cardano.consensus.hardfork.combinator.mempool import HardForkApplyTxErr

__all__ = [
    "HardForkEncoderDisabledEra",
    "HardForkEncoderException",
    "HardForkEncoderFutureEra",
    "HardForkEncoderQueryHfcDisabled",
    "block_query_is_supported_on_version",
    "decode_era_apply_tx_err",
    "decode_era_index",
    "decode_hard_fork_apply_tx_err",
    "decode_hard_fork_block_query",
    "decode_query_anytime",
    "decode_query_hard_fork",
    "decode_slot_no",
    "dispatch_decoder",
    "dispatch_decoder_err",
    "dispatch_encoder",
    "dispatch_encoder_err",
    "encode_era_apply_tx_err",
    "encode_era_index",
    "encode_hard_fork_apply_tx_err",
    "encode_hard_fork_block_query",
    "encode_hard_fork_block_query_into",
    "encode_query_anytime",
    "encode_query_hard_fork",
    "encode_slot_no",
]


# ---------------------------------------------------------------------------
# Exceptions (Common.hs:326-361)
# ---------------------------------------------------------------------------


class HardForkEncoderException(Exception):
    """Haskell: ``data HardForkEncoderException`` (Common.hs:326-348), thrown by the HFC encoders."""


class HardForkEncoderFutureEra(HardForkEncoderException):
    """HFC disabled, but the value is from an era other than the first.

    Haskell: ``HardForkEncoderFutureEra :: SingleEraInfo blk -> ...``
    (Common.hs:329), via ``futureEraException`` (Common.hs:350-354).
    """

    def __init__(self, era_name: str) -> None:
        """``era_name`` is the ``singleEraName`` of the value's era."""
        super().__init__(f"HardForkEncoderFutureEra {era_name}")
        self.era_name = era_name


class HardForkEncoderDisabledEra(HardForkEncoderException):
    """HFC enabled, but the value is from an era disabled at this version.

    Haskell: ``HardForkEncoderDisabledEra :: SingleEraInfo blk -> ...``
    (Common.hs:330-340), via ``disabledEraException`` (Common.hs:356-361).
    """

    def __init__(self, era_name: str) -> None:
        """``era_name`` is the ``singleEraName`` of the disabled era."""
        super().__init__(f"HardForkEncoderDisabledEra {era_name}")
        self.era_name = era_name

    def haskell_show(self) -> str:
        """``show`` of the exception: what ``dispatchDecoder`` ``fail``s with (SerialiseNodeToClient.hs:288-291).

        The derived ``Show`` of ``SingleEraInfo``'s record (Info.hs:22-25).
        """
        return f'HardForkEncoderDisabledEra (SingleEraInfo {{singleEraName = "{self.era_name}"}})'


class HardForkEncoderQueryHfcDisabled(HardForkEncoderException):
    """HFC disabled, but the query exists only with the HFC (``QueryAnytime``, ``QueryHardFork``).

    Haskell: ``HardForkEncoderQueryHfcDisabled`` (Common.hs:342).
    """


# ---------------------------------------------------------------------------
# The eras' own query codecs (CardanoEras)
# ---------------------------------------------------------------------------


def _encode_era_query(e: Encoder, era_index: int, version: object, query: EraBlockQuery) -> None:
    """``encodeNodeToClient`` of the era's ``SomeBlockQuery`` at its block version."""
    if era_index == CardanoEra.BYRON:
        raise ByronBlockNotSupported("query")  # encodeByronQuery (Byron/Ledger/Ledger.hs:556-558)
    if era_index == DIJKSTRA_ERA_INDEX:
        raise UnsupportedEra(era_name(DIJKSTRA_ERA_INDEX))
    shelley_query.encode_shelley_query_node_to_client_into(  # type: ignore[arg-type]
        e, query, version, era=CardanoEra(era_index)
    )


def _decode_era_query(d: Decoder, era_index: int, version: object) -> EraBlockQuery:
    """``decodeNodeToClient`` of the era's ``SomeBlockQuery`` (the version is unused by every era)."""
    if era_index == CardanoEra.BYRON:
        raise ByronBlockNotSupported("query")  # decodeByronQuery (Byron/Ledger/Ledger.hs:560-565)
    if era_index == DIJKSTRA_ERA_INDEX:
        raise UnsupportedEra(era_name(DIJKSTRA_ERA_INDEX))
    return shelley_query.decode_shelley_query(d, CardanoEra(era_index))


def _era_query_supported(era_index: int, query: EraBlockQuery, version: object) -> bool:
    """The era's ``blockQueryIsSupportedOnVersion``."""
    if era_index == CardanoEra.BYRON:
        raise ByronBlockNotSupported(
            "query"
        )  # GetUpdateInterfaceState -> const True (Ledger.hs:252)
    if era_index == DIJKSTRA_ERA_INDEX:
        raise UnsupportedEra(era_name(DIJKSTRA_ERA_INDEX))
    return shelley_query.block_query_is_supported_on_version(query, version)  # type: ignore[arg-type]


def _era_version(version: HardForkNodeToClientEnabled, era_index: int) -> EraNodeToClientVersion:
    return version.era_versions[era_index]


# ---------------------------------------------------------------------------
# EraIndex, QueryAnytime, QueryHardFork
# ---------------------------------------------------------------------------


def encode_era_index(e: Encoder, era_index: int) -> None:
    """``encode . nsToIndex . getEraIndex``: a ``Word8`` (SingleEraBlock.hs:177-178)."""
    if not 0 <= era_index < NS_ERA_COUNT:
        raise ValueError(f"EraIndex: no era at index {era_index}")
    e.encode_word8(era_index)


def decode_era_index(d: Decoder) -> int:
    """``decode`` a ``Word8``, then ``nsFromIndex`` (SingleEraBlock.hs:179-183).

    An index at or beyond the eras fails ``EraIndex: invalid index <i>``. The
    Dijkstra position (7) is a valid index: no Dijkstra data is read.
    """
    idx = d.decode_word8()
    if idx >= NS_ERA_COUNT:
        d.fail(f"EraIndex: invalid index {idx}")
    return idx


def encode_query_anytime(e: Encoder, query: QueryAnytimeQuery) -> None:
    """``encode (Some GetEraStart) = [0]`` (C/Ledger/Query.hs:557-562)."""
    match query:
        case GetEraStart():
            e.encode_list_len(1)
            e.encode_word8(0)
        case _:
            raise TypeError(f"not a QueryAnytime: {query!r}")


def decode_query_anytime(d: Decoder) -> QueryAnytimeQuery:
    """``enforceSize "QueryAnytime" 1``, then tag 0 is ``GetEraStart`` (C/Ledger/Query.hs:564-569)."""
    enforce_size(d, "QueryAnytime", 1)
    tag = d.decode_word8()
    if tag == 0:
        return GetEraStart()
    d.fail(f"QueryAnytime: invalid tag {tag}")


def encode_query_hard_fork(e: Encoder, query: QueryHardForkQuery) -> None:
    """``encodeQueryHardFork``: ``[0]`` ``GetInterpreter``, ``[1]`` ``GetCurrentEra``
    (SerialiseNodeToClient.hs:394-408). The HFC-specific version is unused.
    """
    match query:
        case GetInterpreter():
            tag = 0
        case GetCurrentEra():
            tag = 1
        case _:
            raise TypeError(f"not a QueryHardFork: {query!r}")
    e.encode_list_len(1)
    e.encode_word8(tag)


def decode_query_hard_fork(d: Decoder) -> QueryHardForkQuery:
    """``decodeQueryHardFork`` (SerialiseNodeToClient.hs:410-417)."""
    enforce_size(d, "QueryHardFork", 1)
    tag = d.decode_word8()
    match tag:
        case 0:
            return GetInterpreter()
        case 1:
            return GetCurrentEra()
    d.fail(f"QueryHardFork: invalid tag {tag}")


# ---------------------------------------------------------------------------
# The hard fork BlockQuery (SerialiseNodeToClient.hs:419-488)
# ---------------------------------------------------------------------------


def encode_hard_fork_block_query_into(
    e: Encoder, query: HardForkBlockQuery, version: HardForkNodeToClientVersion
) -> None:
    """``encodeNodeToClient`` of ``SomeBlockQuery (BlockQuery (HardForkBlock xs))``.

    Haskell: SerialiseNodeToClient.hs:423-454. HFC disabled: a
    ``QueryIfCurrent`` of the first era is that era's encoding, a later era
    throws :class:`HardForkEncoderFutureEra`, and ``QueryAnytime``/``QueryHardFork``
    throw :class:`HardForkEncoderQueryHfcDisabled`. HFC enabled:
    ``[0, NS]``, ``[1, [0], era_index]`` or ``[2, [tag]]``; a ``QueryIfCurrent``
    of a disabled era throws :class:`HardForkEncoderDisabledEra`
    (``dispatchEncoder``'s ``aux``, :254-256).
    """
    match version:
        case HardForkNodeToClientDisabled(v0):
            match query:
                case QueryIfCurrent(era_index, era_query):
                    if era_index != 0:
                        raise HardForkEncoderFutureEra(era_name(era_index))
                    _encode_era_query(e, 0, v0, era_query)
                case QueryAnytime() | QueryHardFork():
                    raise HardForkEncoderQueryHfcDisabled()
                case _:
                    raise TypeError(f"not a hard fork BlockQuery: {query!r}")
        case HardForkNodeToClientEnabled():
            match query:
                case QueryIfCurrent(era_index, era_query):
                    e.encode_list_len(2)
                    e.encode_word8(0)
                    # dispatchEncoder: encodeNS of the era's encoding (AcrossEras.hs:128-138).
                    if not 0 <= era_index < NS_ERA_COUNT:
                        raise ValueError(f"encodeNS: no era at index {era_index}")
                    match _era_version(version, era_index):
                        case EraNodeToClientEnabled(v):
                            e.encode_list_len(2)
                            e.encode_word8(era_index)
                            _encode_era_query(e, era_index, v, era_query)
                        case EraNodeToClientDisabled():
                            raise HardForkEncoderDisabledEra(era_name(era_index))
                case QueryAnytime(anytime, era_index):
                    e.encode_list_len(3)
                    e.encode_word8(1)
                    encode_query_anytime(e, anytime)
                    encode_era_index(e, era_index)
                case QueryHardFork(hard_fork):
                    e.encode_list_len(2)
                    e.encode_word8(2)
                    encode_query_hard_fork(e, hard_fork)
                case _:
                    raise TypeError(f"not a hard fork BlockQuery: {query!r}")
        case _:
            raise TypeError(f"not a HardForkNodeToClientVersion: {version!r}")


def encode_hard_fork_block_query(
    query: HardForkBlockQuery, version: HardForkNodeToClientVersion
) -> bytes:
    """The bytes of :func:`encode_hard_fork_block_query_into`."""
    e = Encoder(MIN_VERSION)
    encode_hard_fork_block_query_into(e, query, version)
    return e.result()


def decode_hard_fork_block_query(
    d: Decoder, version: HardForkNodeToClientVersion
) -> HardForkBlockQuery:
    """``decodeNodeToClient`` of ``SomeBlockQuery (BlockQuery (HardForkBlock xs))``.

    Haskell: SerialiseNodeToClient.hs:456-488. HFC disabled: the first era's
    query decoder (``injQueryIfCurrent . Z``). HFC enabled: ``decodeListLen``,
    ``decodeWord8``, then ``(2, 0)`` is ``QueryIfCurrent`` of an ``NS``
    (``dispatchDecoder``, :258-291, its aux at :287-291: an era disabled at this version fails with
    ``show`` of :class:`HardForkEncoderDisabledEra`), ``(3, 1)`` is
    ``QueryAnytime`` and an ``EraIndex``, ``(2, 2)`` is ``QueryHardFork``, and
    anything else fails ``HardForkQuery: invalid size and tag(<size>,<tag>)``.
    ``CardanoEras`` has more than one era, so the ``checkIsNonEmpty`` failures
    ("requires multiple era") cannot happen.
    """
    match version:
        case HardForkNodeToClientDisabled(v0):
            return QueryIfCurrent(0, _decode_era_query(d, 0, v0))
        case HardForkNodeToClientEnabled():
            size = d.decode_list_len()
            tag = d.decode_word8()
            match (size, tag):
                case (2, 0):
                    return _decode_query_if_current_ns(d, version)
                case (3, 1):
                    anytime = decode_query_anytime(d)
                    return QueryAnytime(anytime, decode_era_index(d))
                case (2, 2):
                    return QueryHardFork(decode_query_hard_fork(d))
            # Haskell's show of an (Int, Word8) pair: no space after the comma.
            d.fail(f"HardForkQuery: invalid size and tag({size},{tag})")
    raise TypeError(f"not a HardForkNodeToClientVersion: {version!r}")


def _decode_query_if_current_ns(
    d: Decoder, version: HardForkNodeToClientEnabled
) -> QueryIfCurrent:
    """``dispatchDecoder`` with ``HardForkNodeToClientEnabled``: ``decodeNS`` of the eras' decoders.

    ``decodeNS`` (AcrossEras.hs:140-158): ``enforceSize "decodeNS" 2``, a
    ``Word8`` index (``decodeNS: invalid index <i>`` past the eras), then the
    era's decoder, which for a disabled era is ``fail . show $
    disabledEraException`` (SerialiseNodeToClient.hs:288-291).
    """
    enforce_size(d, "decodeNS", 2)
    i = d.decode_word8()
    if i >= NS_ERA_COUNT:
        d.fail(f"decodeNS: invalid index {i}")
    match _era_version(version, i):
        case EraNodeToClientEnabled(v):
            return QueryIfCurrent(i, _decode_era_query(d, i, v))
        case EraNodeToClientDisabled():
            d.fail(HardForkEncoderDisabledEra(era_name(i)).haskell_show())
    raise TypeError(f"not an EraNodeToClientVersion at era {i}")


def block_query_is_supported_on_version(
    query: HardForkBlockQuery, version: HardForkNodeToClientVersion
) -> bool:
    """Haskell: ``blockQueryIsSupportedOnVersion`` of ``HardForkBlock xs`` (C/Ledger/Query.hs:250-266).

    HFC disabled: only a ``QueryIfCurrent`` of the first era, as that era
    decides; ``QueryAnytime`` and ``QueryHardFork`` are not. HFC enabled: a
    ``QueryIfCurrent`` is supported when its era is enabled and the era
    supports the query at its own version; ``QueryAnytime`` and
    ``QueryHardFork`` always are.
    """
    match version:
        case HardForkNodeToClientDisabled(v0):
            match query:
                case QueryIfCurrent(0, era_query):
                    return _era_query_supported(0, era_query, v0)
            return False
        case HardForkNodeToClientEnabled():
            match query:
                case QueryIfCurrent(era_index, era_query):
                    match _era_version(version, era_index):
                        case EraNodeToClientEnabled(v):
                            return _era_query_supported(era_index, era_query, v)
                    return False
                case QueryAnytime() | QueryHardFork():
                    return True
            raise TypeError(f"not a hard fork BlockQuery: {query!r}")
    raise TypeError(f"not a HardForkNodeToClientVersion: {version!r}")


# ---------------------------------------------------------------------------
# ApplyTxErr: dispatchEncoderErr / dispatchDecoderErr (m7.8.10a)
# (SerialiseNodeToClient.hs:224-322, 380-388; Common.hs:534-584)
# ---------------------------------------------------------------------------

#: An era's ``encodeNodeToClient``: ``(era_index, era_version, value) -> bytes``.
type EraEncoder = Callable[[int, object, object], bytes]
#: An era's ``decodeNodeToClient``: ``(decoder, era_index, era_version) -> value``.
type EraDecoder = Callable[[Decoder, int, object], object]


def encode_era_apply_tx_err(era_index: int, version: object, err: object) -> bytes:
    """``encodeNodeToClient`` of the era's ``ApplyTxErr`` (the era payload hook).

    * Byron: ``encodeByronApplyTxError`` (Byron/Node/Serialisation.hs:189-192),
      DEFER-LOW: :class:`ByronBlockNotSupported`.
    * Shelley through Conway: ``toEraCBOR @era`` of ``SL.ApplyTxError era``
      (Shelley/Node/Serialisation.hs:398-401), the ledger's
      :meth:`~vibe.cardano.ledger.api.mempool.ApplyTxError.to_cbor` (plan
      module 4.21; a stub until then). The era version is unused, as in Haskell.
    * Dijkstra: :class:`UnsupportedEra` (upgrade track).
    """
    del version
    if era_index == CardanoEra.BYRON:
        raise ByronBlockNotSupported("ApplyTxErr")
    if era_index == DIJKSTRA_ERA_INDEX:
        raise UnsupportedEra(era_name(DIJKSTRA_ERA_INDEX))
    from vibe.cardano.ledger.api.mempool import ApplyTxError

    if not isinstance(err, ApplyTxError):
        raise TypeError(f"not an ApplyTxError of {era_name(era_index)}: {err!r}")
    return err.to_cbor()


def decode_era_apply_tx_err(d: Decoder, era_index: int, version: object) -> object:
    """``decodeNodeToClient`` of the era's ``ApplyTxErr``; see :func:`encode_era_apply_tx_err`.

    Shelley-based eras: ``fromEraCBOR @era`` (Shelley/Node/Serialisation.hs:398-401),
    the ledger's ``ApplyTxError.from_cbor`` at the era's ``eraProtVerLow`` on
    the bytes of the one CBOR term that follows (plan module 4.21). Byron's
    ``decodeByronApplyTxError`` is DEFER-LOW.
    """
    del version
    if era_index == CardanoEra.BYRON:
        raise ByronBlockNotSupported("ApplyTxErr")
    if era_index == DIJKSTRA_ERA_INDEX:
        raise UnsupportedEra(era_name(DIJKSTRA_ERA_INDEX))
    from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW
    from vibe.cardano.ledger.api.mempool import ApplyTxError

    _, raw = d.with_slice(lambda d_: d_.skip_term())  # type: ignore[attr-defined]
    return ApplyTxError.from_cbor(bytes(raw), ERA_PROT_VER_LOW[era_name(era_index)])


def dispatch_encoder(
    version: HardForkNodeToClientVersion, era_index: int, value: object, encode_era: EraEncoder
) -> bytes:
    """``dispatchEncoder``: the era's encoding, alone or in an ``NS`` (SerialiseNodeToClient.hs:224-256).

    * HFC disabled: ``Z x0`` is the first era's encoding at ``v0``; ``S later``
      throws :class:`HardForkEncoderFutureEra` (``notFirstEra``).
    * HFC enabled: ``encodeNS`` (AcrossEras.hs:128-138), ``[era_index,
      encoding]``; an era disabled at this version throws
      :class:`HardForkEncoderDisabledEra` (``aux``, :254-256).
    """
    match version:
        case HardForkNodeToClientDisabled(v0):
            if era_index != 0:
                raise HardForkEncoderFutureEra(era_name(era_index))
            return encode_era(0, v0, value)
        case HardForkNodeToClientEnabled():
            if not 0 <= era_index < NS_ERA_COUNT:
                raise ValueError(f"encodeNS: no era at index {era_index}")
            match _era_version(version, era_index):
                case EraNodeToClientEnabled(v):
                    from vibe.cardano.serialization.ns import encode_ns

                    return encode_ns(era_index, encode_era(era_index, v, value))
                case EraNodeToClientDisabled():
                    raise HardForkEncoderDisabledEra(era_name(era_index))
            raise TypeError(f"not an EraNodeToClientVersion at era {era_index}")
    raise TypeError(f"not a HardForkNodeToClientVersion: {version!r}")


def dispatch_decoder(
    d: Decoder, version: HardForkNodeToClientVersion, decode_era: EraDecoder
) -> tuple[int, object]:
    """``dispatchDecoder``: ``(era_index, value)`` (SerialiseNodeToClient.hs:258-291).

    * HFC disabled: ``Z <$> decodeNodeToClient c0 v0``, the first era's decoder.
    * HFC enabled: ``decodeNS`` (AcrossEras.hs:140-158): ``enforceSize
      "decodeNS" 2``, a ``Word8`` index (``decodeNS: invalid index <i>`` past
      the eras), then the era's decoder at its version; an era disabled at
      this version fails with ``show`` of :class:`HardForkEncoderDisabledEra`
      (``aux``, :287-291).
    """
    match version:
        case HardForkNodeToClientDisabled(v0):
            return 0, decode_era(d, 0, v0)
        case HardForkNodeToClientEnabled():
            from vibe.cardano.serialization.ns import decode_ns

            def era(i: int, d_: Decoder) -> object:
                match _era_version(version, i):
                    case EraNodeToClientEnabled(v):
                        return decode_era(d_, i, v)
                    case EraNodeToClientDisabled():
                        d_.fail(HardForkEncoderDisabledEra(era_name(i)).haskell_show())
                raise TypeError(f"not an EraNodeToClientVersion at era {i}")

            return decode_ns(d, era)
    raise TypeError(f"not a HardForkNodeToClientVersion: {version!r}")


def dispatch_encoder_err(
    version: HardForkNodeToClientVersion,
    value: MismatchEraInfo | tuple[int, object],
    encode_era: EraEncoder,
) -> bytes:
    """``dispatchEncoderErr = encodeEitherMismatch version . dispatchEncoder``
    (SerialiseNodeToClient.hs:293-306; Common.hs:534-560).

    ``value`` is the ``Left`` (a :class:`MismatchEraInfo`) or the ``Right``
    ``(era_index, era value)``.

    * HFC disabled: ``Right`` is :func:`dispatch_encoder`, unwrapped; ``Left``
      throws :class:`HardForkEncoderFutureEra` for ``mismatchFutureEra``, the
      later of the two eras (AcrossEras.hs:480-487).
    * HFC enabled: ``Right`` is ``[NS]``; ``Left`` is ``[[i, name], [j, name]]``
      (tx side, then ledger side), written without running any era encoder,
      so even for an era disabled at this version.
    """
    match version:
        case HardForkNodeToClientDisabled():
            if isinstance(value, MismatchEraInfo):
                from vibe.cardano.consensus.hardfork.combinator.serialise_query_result import (
                    mismatch_future_era,
                )

                raise HardForkEncoderFutureEra(mismatch_future_era(value).single_era_name)
            era_index, x = value
            return dispatch_encoder(version, era_index, x, encode_era)
        case HardForkNodeToClientEnabled():
            from vibe.cardano.consensus.hardfork.combinator.state import encode_either_mismatch

            def right(a: tuple[int, object]) -> bytes:
                return dispatch_encoder(version, a[0], a[1], encode_era)

            return encode_either_mismatch(right, value)
    raise TypeError(f"not a HardForkNodeToClientVersion: {version!r}")


def dispatch_decoder_err(
    d: Decoder, version: HardForkNodeToClientVersion, decode_era: EraDecoder
) -> MismatchEraInfo | tuple[int, object]:
    """``dispatchDecoderErr = decodeEitherMismatch version . dispatchDecoder``
    (SerialiseNodeToClient.hs:308-322; Common.hs:562-584).

    * HFC disabled: ``Right <$> dispatchDecoder``.
    * HFC enabled: ``decodeListLen``; 1 is ``Right`` (an ``NS``), 2 is the two
      era names as sent (``dispatchDecoderErr: unexpected match`` if they name
      the same era), anything else fails ``dispatchDecoderErr: invalid tag <n>``.
    """
    match version:
        case HardForkNodeToClientDisabled():
            return dispatch_decoder(d, version, decode_era)
        case HardForkNodeToClientEnabled():
            from vibe.cardano.consensus.hardfork.combinator.state import (
                decode_either_mismatch_from,
            )

            return decode_either_mismatch_from(
                d, lambda d_: dispatch_decoder(d_, version, decode_era)
            )
    raise TypeError(f"not a HardForkNodeToClientVersion: {version!r}")


def encode_hard_fork_apply_tx_err(
    err: HardForkApplyTxErr,
    version: HardForkNodeToClientVersion,
    *,
    encode_era: EraEncoder = encode_era_apply_tx_err,
) -> bytes:
    """``encodeNodeToClient`` of ``HardForkApplyTxErr xs``: the ``MsgRejectTx`` payload.

    Haskell: ``encodeNodeToClient = dispatchEncoderErr `after` (fmap
    getOneEraApplyTxErr . hardForkApplyTxErrToEither)``
    (SerialiseNodeToClient.hs:380-388; Mempool.hs:65-69). ``WrongEra`` is the
    ``Left``, ``FromEra`` the ``Right``. ``encode_era`` is the era payload
    (:func:`encode_era_apply_tx_err`).
    """
    from vibe.cardano.consensus.hardfork.combinator.mempool import (
        hard_fork_apply_tx_err_to_either,
    )

    mismatch, from_era = hard_fork_apply_tx_err_to_either(err)
    if mismatch is not None:
        return dispatch_encoder_err(version, mismatch, encode_era)
    assert from_era is not None
    era, error = from_era
    return dispatch_encoder_err(version, (int(era), error), encode_era)


def decode_hard_fork_apply_tx_err(
    d: Decoder,
    version: HardForkNodeToClientVersion,
    *,
    decode_era: EraDecoder = decode_era_apply_tx_err,
) -> HardForkApplyTxErr:
    """``decodeNodeToClient`` of ``HardForkApplyTxErr xs``; see :func:`encode_hard_fork_apply_tx_err`.

    Haskell: ``fmap (hardForkApplyTxErrFromEither . fmap OneEraApplyTxErr) .:
    dispatchDecoderErr`` (SerialiseNodeToClient.hs:388; Mempool.hs:71-75).
    """
    from vibe.cardano.consensus.hardfork.combinator.mempool import (
        HardForkApplyTxErrFromEra,
        HardForkApplyTxErrWrongEra,
    )

    got = dispatch_decoder_err(d, version, decode_era)
    if isinstance(got, MismatchEraInfo):
        return HardForkApplyTxErrWrongEra(got)
    era_index, error = got
    if era_index == DIJKSTRA_ERA_INDEX:  # an era decoder that read a Dijkstra payload
        raise UnsupportedEra(era_name(DIJKSTRA_ERA_INDEX))
    return HardForkApplyTxErrFromEra(CardanoEra(era_index), error)


# ---------------------------------------------------------------------------
# SlotNo (SerialiseNodeToClient.hs:376-381; m7.8.11a)
# ---------------------------------------------------------------------------


def encode_slot_no(slot: int, version: object = None) -> bytes:
    """``encodeNodeToClient`` of ``SlotNo`` for the hard fork block: a CBOR ``Word64``.

    Haskell: ``encodeNodeToClient _ _ = Serialise.encode``
    (SerialiseNodeToClient.hs:376-381), not dispatched to an era: the bytes
    are the same at every era and version (the ``SlotNo_<Era>`` goldens of
    ``CardanoNodeToClientVersion19`` are all ``182a``). ``SlotNo``'s
    ``Serialise`` is the ``Word64`` one (cardano-slotting, not vendored):
    ``encodeWord64``, the shortest head. ``ByronBlock``'s instance
    (``toByronCBOR``, Byron/Node/Serialisation.hs:185-187) and
    ``ShelleyBlock``'s (``toCBOR``, Shelley/Node/Serialisation.hs:423-425)
    write the same bytes. ``version`` is ignored, as Haskell ignores it.

    Raises:
        ValueError: ``slot`` is not a ``Word64``.
    """
    del version
    e = Encoder(MIN_VERSION)
    e.encode_word64(slot)
    return e.result()


def decode_slot_no(d: Decoder, version: object = None) -> int:
    """``decodeNodeToClient`` of ``SlotNo`` for the hard fork block: cborg's ``decodeWord64``.

    Haskell: ``decodeNodeToClient _ _ = Serialise.decode``
    (SerialiseNodeToClient.hs:376-381): any unsigned head up to ``2^64 - 1``,
    a non-canonical (longer than needed) head included; a negative integer,
    a bignum or any other major type fails. ``fromByronCBOR``
    (``DecCBOR SlotNo = fromPlainDecoder Serialise.decode``, cardano-ledger
    ``libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/DecCBOR.hs:659-661``)
    and ``fromCBOR`` read the same. ``version`` is ignored.
    """
    del version
    return d.decode_word64()
