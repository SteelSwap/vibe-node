"""The ``ExtLedgerState`` of a ledger snapshot: ``decodeDiskExtLedgerState`` and ``decodeHeaderState``.

A LedgerDB V2 snapshot directory ``<slot>[_<suffix>]/`` holds a ``state`` file,
a ``tables`` file and ``meta``. The ``state`` file is the extended ledger state
of the snapshot's tip, written by ``writeExtLedgerState`` as ``encodeL
(encodeDiskExtLedgerState ccfg)``. This module reads and writes that value:

* the envelope: ``encodeVersion snapshotEncodingVersion1`` = ``[1, ext]``, or
  the pre-versioned ``[tip, chainLength, ext]`` that ``decodeLBackwardsCompatible``
  still accepts; any other version, a later encoding (v2) included, fails with
  ``UnknownVersion`` (the LedgerDB's envelope codec,
  :func:`vibe.cardano.storage.ledger_db.snapshots.decode_l_envelope`, plan
  module 6.4, reused here);
* the ``ExtLedgerState`` ``[ledgerState, headerState, perasState]`` (a
  2-element state reads with ``defaultPerasState``), through the generic codec of
  :mod:`vibe.cardano.consensus.ledger.extended` (plan module 3.13b) with the
  Cardano disk codecs:

  - the ledger state: the HFC telescope of per-era ``ShelleyLedgerState``
    (:func:`~vibe.cardano.consensus.hardfork.combinator.serialise_disk.decode_disk_ledger_state_from`,
    plan module 3.12), whose ``NewEpochState`` is the ledger's codec (plan
    modules 4.4 and 4.19), optionally streamed into a ``StateStore``;
  - the ``HeaderState``: ``[WithOrigin AnnTip, ChainDepState]``, the tip an
    ``NS`` of the era's ``AnnTip`` and the ``ChainDepState`` the HFC telescope
    of ``PBftState``/``TPraosState``/``PraosState`` (``decodeHeaderState``);
  - the ``PerasState`` (plan module 3.13a).

So a node started from a Haskell or Mithril snapshot gets the snapshot's
``PraosState`` (nonces, last slot, OCert counters) and the protocol
parameters, protocol version included, of its ``NewEpochState``. The ``tables``
file (the UTxO), ``meta``, the CRC, naming and the choice of snapshot are the
LedgerDB's (plan modules 4.19 and 6.4).

Haskell (ouroboros-consensus 88ae3dbc,
``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/``):
``Ledger/Extended.hs`` ``encodeDiskExtLedgerState`` (:440-453),
``decodeExtLedgerState`` (:455-505), ``decodeDiskExtLedgerState`` (:507-520);
``HeaderValidation.hs`` ``encodeHeaderState``/``decodeHeaderState``
(:728-750); ``HardFork/Combinator/Serialisation/SerialiseDisk.hs`` (:100-160);
``Storage/LedgerDB/Snapshots.hs`` ``writeExtLedgerState``/``readExtLedgerState``
(:383-414), ``encodeL``/``decodeLBackwardsCompatible`` (:461-512);
``Util/Versioned.hs`` (:96-162); ``Util/CBOR.hs`` ``readIncremental`` (:198-232).

Plan module 3.14a (m7.3.14a-decode-ext-ledger-state): a library. Plan module
6.4, part c (m7.6.4c) adds :func:`cardano_snapshot_codec`, the
``CodecConfig (CardanoBlock c)`` snapshot codecs the LedgerDB's
``loadSnapshot``/``takeSnapshot`` take: this module's ``state`` decoder and
encoder, the Cardano header hash, ``getTip`` and the Cardano tables codec of
:mod:`vibe.cardano.consensus.shelley.snapshot_codec`. The node starts from it:
since the M7.6.9d ChainDB cutover the LedgerDB's ``initialize`` loads the
snapshot's ``ExtLedgerState`` through these codecs, and M7.3.14b deleted the
block-replay nonce bootstrap, so the boot's ``PraosState`` is the snapshot
``HeaderState``'s ``ChainDepState``.
"""

from __future__ import annotations

import mmap
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from vibe.cardano.binary.decoder import VersionedDecoder, decode_full
from vibe.cardano.binary.decoding import (
    Decoder,
    DecoderError,
    DecoderErrorDeserialiseFailure,
    DecoderErrorLeftover,
    Version,
)
from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.consensus.hardfork.combinator.serialise_disk import (
    decode_disk_ann_tip_from,
    decode_disk_chain_dep_state_from,
    decode_disk_ledger_state_from,
    encode_disk_ann_tip,
    encode_disk_chain_dep_state,
    encode_disk_ledger_state,
)
from vibe.cardano.consensus.hardfork.combinator.state import (
    HardForkChainDepState,
    HardForkLedgerState,
)
from vibe.cardano.consensus.header_validation import HeaderState
from vibe.cardano.consensus.header_validation import (
    encode_header_state as _encode_header_state,
)
from vibe.cardano.consensus.header_validation import (
    read_header_state as _read_header_state,
)
from vibe.cardano.consensus.ledger.extended import (
    ExtLedgerState,
    encode_ext_ledger_state,
    encode_peras_state,
    read_ext_ledger_state,
)
from vibe.cardano.consensus.ledger.tables import InMemoryUTxOTables
from vibe.cardano.network.block import Origin, Point
from vibe.cardano.storage.ledger_db.snapshots import (
    SNAPSHOT_ENCODING_VERSION1,
    InvalidSnapshotStart,
    SnapshotCodec,
    UnknownSnapshotEncodingVersion,
    decode_l_envelope,
    encode_l,
)

if TYPE_CHECKING:
    from vibe.cardano.core_types import TxIn
    from vibe.cardano.ledger.core.tx_out import CompactTxOut
    from vibe.cardano.storage.ledger_db.v2.sqlite_snapshot import StoreSnapshotCodec

__all__ = [
    "SNAPSHOT_ENCODING_VERSION1",
    "CardanoExtLedgerState",
    "CardanoHeaderState",
    "InvalidSnapshotStart",
    "UnknownSnapshotEncodingVersion",
    "cardano_snapshot_codec",
    "cardano_snapshot_get_tip",
    "cardano_store_snapshot_codec",
    "decode_disk_ext_ledger_state",
    "decode_ext_ledger_state",
    "decode_header_state",
    "encode_disk_ext_ledger_state",
    "encode_ext_ledger_state_file",
    "encode_header_state",
    "read_disk_ext_ledger_state",
    "read_header_state",
]

type CardanoHeaderState = HeaderState[HardForkChainDepState]
"""``HeaderState (CardanoBlock c)``: an ``NS`` ``AnnTip`` and the protocol telescope."""

type CardanoExtLedgerState = ExtLedgerState[HardForkLedgerState]
"""``ExtLedgerState (CardanoBlock c) EmptyMK``."""

_DISK_VERSION = Version(2)
"""The consensus envelopes are plain cborg (``Serialise``); only the ``NewEpochState``
inside reads at a ledger version, its era's ``eraProtVerLow``."""


# ---------------------------------------------------------------------------
# HeaderState (HeaderValidation.hs:728-750)
# ---------------------------------------------------------------------------


def read_header_state(d: Decoder) -> CardanoHeaderState:
    """``decodeHeaderState (decodeDisk ccfg) (decodeDisk ccfg)`` from an open decoder.

    ``enforceSize "HeaderState" 2``; the ``WithOrigin`` tip (cardano-binary
    ``decodeMaybe``: a list of 0 is ``Origin``, of 1 the tip, else
    ``DecoderErrorUnknownTag "Maybe"``) as the HFC ``AnnTip`` (``decodeNS`` of
    the era's ``defaultDecodeAnnTip``: ``enforceSize "AnnTip" 3``, slot, a
    32-byte hash, block number; Byron's ``TipInfoIsEBB`` tip is DEFER-LOW and
    raises ``ByronBlockNotSupported``); then the ``ChainDepState`` telescope.

    Haskell: ``decodeHeaderState`` (HeaderValidation.hs:742-750); the disk
    instances (SerialiseDisk.hs:100-131).
    """
    return _read_header_state(d, decode_disk_chain_dep_state_from, decode_disk_ann_tip_from)


def decode_header_state(data: bytes) -> CardanoHeaderState:
    """:func:`read_header_state` over all of ``data``; leftovers are ``DecoderErrorLeftover``."""
    return decode_full(_DISK_VERSION, "HeaderState", read_header_state, data)


def encode_header_state(st: CardanoHeaderState) -> bytes:
    """``encodeHeaderState (encodeDisk ccfg) (encodeDisk ccfg)``: ``[WithOrigin annTip, chainDepState]``.

    Haskell: ``encodeHeaderState`` (HeaderValidation.hs:728-740).
    """
    return _encode_header_state(
        encode_disk_chain_dep_state, st, encode_ann_tip=encode_disk_ann_tip
    )


# ---------------------------------------------------------------------------
# ExtLedgerState with the disk codecs (Extended.hs:440-453, 507-520)
# ---------------------------------------------------------------------------


def read_disk_ext_ledger_state(d: Decoder, store: Any = None) -> CardanoExtLedgerState:
    """``decodeDiskExtLedgerState ccfg`` from an open decoder.

    ``store`` streams the current era's large ``NewEpochState`` maps into that
    ``StateStore`` (decision A3) instead of memory. The ``CodecConfig`` of the
    Cardano block is not read by any of these disk decoders except Byron's
    ledger state (epoch slots), which vibe keeps undecoded (DEFER-LOW), so it
    is not a parameter.

    Haskell: ``decodeDiskExtLedgerState`` (Extended.hs:507-520) =
    ``decodeExtLedgerState`` (:455-505) with ``decodeDisk ccfg``.
    """
    return read_ext_ledger_state(
        d,
        lambda d_: decode_disk_ledger_state_from(d_, store),
        decode_disk_chain_dep_state_from,
        decode_disk_ann_tip_from,
    )


def decode_disk_ext_ledger_state(data: bytes, store: Any = None) -> CardanoExtLedgerState:
    """:func:`read_disk_ext_ledger_state` over all of ``data``.

    A decoder failure is ``DecoderErrorDeserialiseFailure "ExtLedgerState"``;
    unconsumed bytes ``DecoderErrorLeftover``.
    """
    return decode_full(
        _DISK_VERSION, "ExtLedgerState", lambda d: read_disk_ext_ledger_state(d, store), data
    )


def encode_disk_ext_ledger_state(st: CardanoExtLedgerState) -> bytes:
    """``encodeDiskExtLedgerState ccfg``: ``[ledgerState, headerState, perasState]``.

    Always three fields: a state read from a 2-element list is written with its
    default ``PerasState``, as Haskell does.

    Haskell: ``encodeDiskExtLedgerState`` (Extended.hs:440-453) =
    ``encodeExtLedgerState`` (:411-438) with ``encodeDisk ccfg``.
    """
    return encode_ext_ledger_state(
        encode_disk_ledger_state,
        encode_disk_chain_dep_state,
        encode_disk_ann_tip,
        encode_peras_state,
        st,
    )


# ---------------------------------------------------------------------------
# The snapshot ``state`` file (Snapshots.hs:383-414, 461-512)
# ---------------------------------------------------------------------------


def _envelope(d: Decoder) -> int | None:
    """``decodeVersionWithHook decodeOldFormat [(1, …)]`` up to the ``ExtLedgerState``.

    The LedgerDB's envelope with the Cardano header hash: ``HeaderHash
    (CardanoBlock c)`` is ``OneEraHash``, a ``ShortByteString`` (``decodeBytes``).
    """
    return decode_l_envelope(d, lambda d_: d_.decode_bytes())


def _as_read_failure[A](d: VersionedDecoder, f: Callable[[Decoder], A]) -> A:
    """``readIncremental``'s ``ReadFailed``: a decoder failure with the empty label and
    the file's offset. The two typed envelope errors pass through as they are.
    """
    try:
        return f(d)
    except UnknownSnapshotEncodingVersion, InvalidSnapshotStart:
        raise
    except DecoderErrorDeserialiseFailure as e:
        raise DecoderErrorDeserialiseFailure("", e.offset, e.message) from e
    except DecoderError as e:
        raise DecoderErrorDeserialiseFailure("", d.offset(), str(e)) from e


def _decode_file(d: VersionedDecoder, store: Any) -> CardanoExtLedgerState:
    ext = _as_read_failure(d, lambda d_: read_disk_ext_ledger_state(d_, store))
    if not d.at_end():
        raise DecoderErrorLeftover("", bytes(d._data[d.offset() :]))
    return ext


def decode_ext_ledger_state(
    data: bytes | mmap.mmap, *, store: Any = None
) -> CardanoExtLedgerState:
    """``readExtLedgerState``'s decoder over a whole snapshot ``state`` file.

    The envelope is read first: snapshot encoding v1 (``[1, ext]``) or the
    pre-versioned ``[tip, chainLength, ext]`` (its tip and length are read and
    dropped, as Haskell does). Any other version, a later snapshot encoding (v2)
    included, raises :class:`UnknownSnapshotEncodingVersion` (``UnknownVersion
    v``) before anything else is read; a file that starts with neither list
    raises :class:`InvalidSnapshotStart`. Then the ``ExtLedgerState`` with the
    disk codecs (:func:`read_disk_ext_ledger_state`). Any other failure is a
    ``DecoderErrorDeserialiseFailure`` with ``readIncremental``'s empty label
    (``ReadSnapshotFailed (ReadFailed err)``); bytes after the value are
    ``DecoderErrorLeftover`` (``TrailingBytes``).

    ``store``: stream the current era's ``NewEpochState`` maps into this
    ``StateStore``, as one atomic load (a failure anywhere leaves the store as
    it was).

    Haskell: ``readExtLedgerState`` (Storage/LedgerDB/Snapshots.hs:400-414) with
    ``decodeLBackwardsCompatible`` (:486-511) and ``decodeDiskExtLedgerState``
    (Ledger/Extended.hs:507-520).
    """
    d = VersionedDecoder(data, _DISK_VERSION)
    _as_read_failure(d, _envelope)
    if store is None:
        return _decode_file(d, None)
    return store.loading(lambda: _decode_file(d, store), fresh=True)


def encode_ext_ledger_state_file(st: CardanoExtLedgerState) -> bytes:
    """``encodeL (encodeDiskExtLedgerState ccfg)``: the ``state`` file, ``[1, ext]``.

    Haskell: ``writeExtLedgerState`` (Storage/LedgerDB/Snapshots.hs:383-398),
    ``encodeL`` (:465-469).
    """
    return encode_l(encode_disk_ext_ledger_state(st))


# ---------------------------------------------------------------------------
# The LedgerDB's snapshot codec (CodecConfig (CardanoBlock c))
# ---------------------------------------------------------------------------


def cardano_snapshot_get_tip(st: CardanoExtLedgerState) -> RealPoint | None:
    """``pointToWithOriginRealPoint . castPoint . getTip``: ``None`` at ``Origin``.

    ``getTip`` of an ``ExtLedgerState`` is its ledger state's, the tip era's
    ``getTip`` with the hash kept as raw bytes (``OneEraHash``). ``Origin`` is
    matched by type, so a tip of any other shape raises instead of reading as
    ``Origin``.

    Haskell: ``implTakeSnapshot``/``loadSnapshot`` (V2/InMemory.hs:195-200,
    :248-252); ``GetTip (ExtLedgerState blk)`` (Ledger/Extended.hs:164-165) over
    ``GetTip (LedgerState (HardForkBlock xs))`` (HardFork/Combinator/Ledger.hs:136-141).
    """
    from vibe.cardano.storage.ledger_db.ext_ledger import ext_get_tip

    pt = ext_get_tip(st)
    if isinstance(pt, Origin):
        return None
    if not isinstance(pt, Point):
        raise TypeError(f"getTip returned {pt!r}, neither Origin nor a block point")
    return RealPoint(pt.slot, pt.hash)


def _decode_tables(st: CardanoExtLedgerState, d: Decoder) -> dict[TxIn, CompactTxOut]:
    from vibe.cardano.consensus.shelley.snapshot_codec import read_tables_with_hint

    return read_tables_with_hint(st.ledger_state, d)


def _encode_tables(st: CardanoExtLedgerState, tables: Mapping[TxIn, CompactTxOut]) -> bytes:
    from vibe.cardano.consensus.shelley.snapshot_codec import encode_tables_with_hint

    t = tables if isinstance(tables, InMemoryUTxOTables) else InMemoryUTxOTables(tables)
    return encode_tables_with_hint(st.ledger_state, t)


def cardano_snapshot_codec() -> SnapshotCodec[CardanoExtLedgerState, dict[TxIn, CompactTxOut]]:
    """The snapshot codecs of ``CodecConfig (CardanoBlock c)``, for the LedgerDB.

    * ``decode_ext_ledger_state``/``encode_ext_ledger_state``:
      ``decodeDiskExtLedgerState``/``encodeDiskExtLedgerState``
      (:func:`read_disk_ext_ledger_state`, :func:`encode_disk_ext_ledger_state`),
      read into memory (no ``StateStore``: the in-memory backend);
    * ``decode_header_hash``: ``decode @(HeaderHash (CardanoBlock c))``,
      ``OneEraHash``, a ``ShortByteString`` (``decodeBytes``;
      HardFork/Combinator/AcrossEras.hs:436-437), read only by the
      pre-versioned envelope;
    * ``get_tip``: :func:`cardano_snapshot_get_tip`;
    * ``decode_tables_with_hint``/``encode_tables_with_hint``: the Cardano
      ``SerializeTablesWithHint`` with the state's ledger state as the hint
      (:func:`~vibe.cardano.consensus.shelley.snapshot_codec.read_tables_with_hint`,
      :func:`~vibe.cardano.consensus.shelley.snapshot_codec.encode_tables_with_hint`;
      the ``valuesMK*`` 1-list is the LedgerDB's).

    The tables value is a plain ``dict[TxIn, CompactTxOut]``: the decoder returns
    the dict it built and the in-memory handle (``newInMemoryLedgerTablesHandle``)
    takes it as its base table, so after loading only the handle holds the UTxO.
    The encoder takes any ``Mapping`` (the handle passes a plain dict) and wraps it
    in an :class:`~vibe.cardano.consensus.ledger.tables.InMemoryUTxOTables`
    without copying it.

    Haskell: the ``CodecConfig blk`` argument of ``loadSnapshot`` and
    ``implTakeSnapshot`` (Storage/LedgerDB/V2/InMemory.hs:189-275), taken from
    ``configCodec`` by ``snapshotManager`` (V2/InMemory.hs:173-190, V2/Backend.hs:79-86).
    """
    return SnapshotCodec(
        decode_ext_ledger_state=read_disk_ext_ledger_state,
        encode_ext_ledger_state=encode_disk_ext_ledger_state,
        decode_header_hash=lambda d: d.decode_bytes(),
        get_tip=cardano_snapshot_get_tip,
        decode_tables_with_hint=_decode_tables,
        encode_tables_with_hint=_encode_tables,
    )


def cardano_store_snapshot_codec() -> StoreSnapshotCodec[CardanoExtLedgerState]:
    """The Cardano codecs of the sqlite store restore and write (m7.6.4e).

    * ``snapshot``: :func:`cardano_snapshot_codec` (the ``state`` encoder, the
      header hash, ``getTip``);
    * ``decode_ext_ledger_state_into``: :func:`read_disk_ext_ledger_state` with
      the store, so the current era's large ``NewEpochState`` maps stream into
      it (decision A3);
    * ``stream_tables_with_hint``/``encode_tables_with_hint_chunks``: the Cardano
      ``SerializeTablesWithHint`` entry by entry and in pieces, with the state's
      ledger state as the hint
      (:func:`~vibe.cardano.consensus.shelley.snapshot_codec.stream_tables_with_hint`,
      :func:`~vibe.cardano.consensus.shelley.snapshot_codec.encode_tables_with_hint_chunks`).

    Haskell: the ``CodecConfig blk`` of ``loadSnapshot``/``implTakeSnapshot``
    (Storage/LedgerDB/V2/InMemory.hs:189-275) and the Cardano
    ``SerializeTablesWithHint`` (ouroboros-consensus-cardano Cardano/Ledger.hs:187-255).
    """
    from vibe.cardano.consensus.shelley.snapshot_codec import (
        encode_tables_with_hint_chunks,
        stream_tables_with_hint,
    )
    from vibe.cardano.storage.ledger_db.v2.sqlite_snapshot import StoreSnapshotCodec

    return StoreSnapshotCodec(
        snapshot=cardano_snapshot_codec(),
        decode_ext_ledger_state_into=read_disk_ext_ledger_state,
        stream_tables_with_hint=lambda st, d, sink: stream_tables_with_hint(
            st.ledger_state, d, sink
        ),
        encode_tables_with_hint_chunks=lambda st, n, batches: encode_tables_with_hint_chunks(
            st.ledger_state, n, batches
        ),
    )
