"""The ``state`` and ``tables`` files of a cardano-node 11.2.4 LedgerDB snapshot.

Plan module 4.19 (m7.4.19-nes-mithril-decode): decode a real 11.2.4
(Mithril or LedgerDB V2 in-memory) snapshot into our ``NewEpochState`` and
UTxO table, detect the snapshot encoding version, and re-encode both files
byte for byte. Codec and check only: the snapshot directory, ``meta``, CRC,
naming and restore order are the LedgerDB's (plan module 6.4), the boot wiring
is 6.4/6.9.

Haskell (paths under ``vendor/ouroboros-consensus/`` at 88ae3dbc; ``OC`` is
``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus``, ``OCC`` is
``ouroboros-consensus-cardano/src``):

* the ``state`` file: ``writeExtLedgerState`` writes ``encodeL
  (encodeDiskExtLedgerState ccfg)`` and ``readExtLedgerState`` reads it with
  ``decodeLBackwardsCompatible`` (OC/Storage/LedgerDB/Snapshots.hs:383-414,
  :461-512): ``encodeVersion snapshotEncodingVersion1`` = ``[1, ExtLedgerState]``;
  the pre-versioned ``[tip, chainLength, ExtLedgerState]`` is still accepted
  (``decodeOldFormat (Just 3)``); any other version fails with ``UnknownVersion``
  (``decodeVersionWithHook``, OC/Util/Versioned.hs:134-162);
* ``ExtLedgerState``: ``encodeExtLedgerState``/``decodeExtLedgerState``
  (OC/Ledger/Extended.hs:411-505): ``[ledger, headerState, perasState]``, a
  2-field (pre-Peras) state read with ``defaultPerasState``;
  ``HeaderState`` is ``[WithOrigin AnnTip, chainDepState]``
  (OC/HeaderValidation.hs:728-750);
* the ledger part is the Cardano HFC telescope of per-era
  ``ShelleyLedgerState`` (m7.3.12, ``hardfork.combinator.serialise_disk`` and
  ``consensus.shelley.ledger``), whose ``NewEpochState`` is the ledger's codec
  (m7.4.4, ``ledger.eras.shelley.ledger_state_codec``);
* the ``tables`` file: ``implTakeHandleSnapshot`` writes ``valuesMKEncoder``
  and ``loadSnapshot`` reads it with ``valuesMKDecoder``
  (OC/Storage/LedgerDB/V2/InMemory.hs:154-167, :231-275; OC/Ledger/Tables.hs:276-292):
  ``[UTxO map]``, the map written by the Cardano instance of
  ``SerializeTablesWithHint`` (OCC/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Ledger.hs:187-255;
  the single-era one is OCC/shelley/Ouroboros/Consensus/Shelley/Ledger/Ledger.hs:369-385):
  at the current era's ``eraProtVerLow``, ``encodeMap encodeMemPack
  encodeMemPack``; for a Byron tip an empty map.

**The ExtLedgerState strip.** The ``ExtLedgerState`` disk codec and the typed
``HeaderState`` are plan module 3.14's (``consensus.ledger.extended``, still
stubs). Until 3.14 merges, this module reads the envelope itself, as the card
allows: the ledger telescope is fully decoded, the ``HeaderState``'s
``ChainDepState`` telescope is decoded with 3.12's codec, and the two parts
3.14 types (the ``WithOrigin AnnTip`` and the ``PerasState``) are kept as their
exact bytes. It rejects what Haskell rejects in the envelope, the telescope, the
``ChainDepState`` and the ``ExtLedgerState`` length (including the order of the
length check: the ledger and header state are read before a bad length fails).
One known gap: in the ``AnnTip`` and ``PerasState`` positions it accepts any
well-formed CBOR term, where Haskell checks their structure (the HFC ``decodeNS``
of ``defaultDecodeAnnTip``/``decodeAnnTipIsEBB``, HeaderValidation.hs:684-727, and
``decodePerasState``, Ledger/Peras.hs:90-101); 3.14's typed decoders close it
(docs/specs/gaps/storage.md; strict xfails in
tests/conformance/divergences/ledger-state.toml). The codec is not on the
live accept/reject path.
When 3.14 lands, :func:`decode_snapshot_state` calls its
``decode_disk_ext_ledger_state`` and :class:`SnapshotExtLedgerState` goes.

**Typed governance state.** ``ledger_state_codec`` keeps the ``GovState`` as one
undecoded term. With ``typed_gov=True`` the Conway ``ConwayGovState`` is decoded
into m7.4.3's types after the ``NewEpochState`` is read, and written back with
m7.4.3's encoder. Its credentials decode for real (m7.1.4); its DRep-state and
proposal-procedure leaves are still stubs of m7.1.0b and m7.1.9
(``governance._wire``), so a real snapshot's typed decode raises
``NotImplementedError`` until they land; the tests run it with stand-ins for those
leaves. The default stays undecoded.
"""

from __future__ import annotations

import mmap
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from vibe.cardano.binary.decoder import VersionedDecoder, decode_full, enforce_size
from vibe.cardano.binary.decoding import (
    Decoder,
    DecoderError,
    DecoderErrorCustom,
    DecoderErrorDeserialiseFailure,
    DecoderErrorLeftover,
    DecoderErrorUnknownTag,
    TokenType,
    Version,
)
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.combinator.serialise_disk import (
    BYRON_OWNER,
    decode_disk_chain_dep_state_from,
    encode_disk_chain_dep_state_into,
    encode_disk_ledger_state_into,
)
from vibe.cardano.consensus.hardfork.combinator.state import (
    Current,
    HardForkChainDepState,
    HardForkLedgerState,
    HardForkState,
    decode_telescope_from,
)
from vibe.cardano.consensus.ledger.tables import InMemoryUTxOTables
from vibe.cardano.consensus.shelley.ledger import (
    GovStateNotDecoded,
    ShelleyLedgerState,
    decode_shelley_ledger_state_from,
    era_codec,
)
from vibe.cardano.core_types import TxIn
from vibe.cardano.ledger.core.state_codec import UndecodedTerm
from vibe.cardano.ledger.core.tx_in import tx_in_id_bytes
from vibe.cardano.ledger.core.tx_out import CompactTxOut, MemPackError, TxOutEra, unpack_tx_in
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec

if TYPE_CHECKING:
    from vibe.cardano.consensus.ledger.tables import UTxOTables
    from vibe.cardano.ledger.eras.shelley.ledger_state import NewEpochState

__all__ = [
    "SNAPSHOT_ENCODING_VERSION1",
    "InvalidSnapshotStart",
    "SnapshotExtLedgerState",
    "SnapshotHeaderState",
    "UnknownSnapshotEncodingVersion",
    "current_shelley_ledger_state",
    "decode_snapshot_state",
    "decode_snapshot_tables",
    "encode_snapshot_state",
    "encode_snapshot_tables",
    "snapshot_encoding_version",
    "with_typed_gov_state",
    "with_undecoded_gov_state",
]

SNAPSHOT_ENCODING_VERSION1 = 1
"""``snapshotEncodingVersion1`` (Snapshots.hs:461-464): the only version 11.2.4 writes and reads."""

_DISK_VERSION = Version(2)
"""The consensus envelopes are plain cborg (``Serialise``); the version only matters to
the ``NewEpochState`` inside, which is read at its era's ``eraProtVerLow``."""

_DEFAULT_PERAS_STATE_CBOR = bytes.fromhex("828301808080")
"""``encodePerasState defaultPerasState`` (``consensus.ledger.extended.DEFAULT_PERAS_STATE_CBOR``):
what Haskell writes for a state it read without a ``PerasState``."""


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class UnknownSnapshotEncodingVersion(DecoderErrorDeserialiseFailure):
    """The ``state`` file is versioned with a version 11.2.4 does not read.

    11.3's snapshot encoding v2 lands here: decoding never guesses at a layout
    it does not know (rework plan R6). The message is Haskell's
    (``fail $ show $ UnknownVersion vn``, Versioned.hs:156-162, with the
    newtype-derived ``Show`` of ``VersionNumber``, :32-33), at the offset
    after the version byte, as cborg reports a ``fail``.
    """

    def __init__(self, offset: int, version: int) -> None:
        super().__init__("", offset, f"UnknownVersion {version}")
        self.version = version


class InvalidSnapshotStart(DecoderErrorDeserialiseFailure):
    """The ``state`` file starts with neither a 2-list (versioned) nor a 3-list (old format).

    Haskell: ``decodeOldFormat`` for any other start, ``fail $
    "decodeSnapshotBackwardsCompatible: invalid start " <> show mbListLen``
    (Snapshots.hs:508-511); ``mbListLen`` is ``Nothing`` when the first token
    is not a definite list header.
    """

    def __init__(self, offset: int, list_len: int | None) -> None:
        shown = "Nothing" if list_len is None else f"Just {list_len}"
        super().__init__("", offset, f"decodeSnapshotBackwardsCompatible: invalid start {shown}")
        self.list_len = list_len


# ---------------------------------------------------------------------------
# The ExtLedgerState strip (plan module 3.14 replaces it)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SnapshotHeaderState:
    """``HeaderState``: the tip's ``WithOrigin AnnTip`` (kept as bytes) and the ChainDepState.

    Haskell: ``HeaderState { headerStateTip, headerStateChainDep }``, codec
    ``[encodeWithOrigin annTip, chainDepState]`` (HeaderValidation.hs:728-750).
    """

    header_state_tip: bytes
    header_state_chain_dep: HardForkChainDepState


@dataclass(frozen=True, slots=True)
class SnapshotExtLedgerState:
    """The ``ExtLedgerState`` of a snapshot ``state`` file, as the strip reads it.

    ``peras_state`` is the ``PerasState``'s bytes, or ``None`` for a 2-field
    (pre-Peras) state, which Haskell reads as ``defaultPerasState`` and writes
    back as a 3-field state.

    Haskell: ``ExtLedgerState { ledgerState, headerState, perasState }``
    (Extended.hs:120-125) with ``EmptyMK`` tables.
    """

    ledger_state: HardForkLedgerState
    header_state: SnapshotHeaderState
    peras_state: bytes | None


def current_shelley_ledger_state(st: HardForkLedgerState) -> ShelleyLedgerState:
    """The current era's ``ShelleyLedgerState``; ``ValueError`` for a Byron tip."""
    cur = st.current.current_state
    if not isinstance(cur, ShelleyLedgerState):
        raise ValueError(f"the current era is {st.era.name}: no ShelleyLedgerState")
    return cur


# ---------------------------------------------------------------------------
# Typed governance state (a view over ledger_state_codec's undecoded term)
# ---------------------------------------------------------------------------


_GOV_OWNER = "m7.4.3-conway-gov-types"
"""The owner ``ledger_state_codec`` names on its undecoded ``GovState`` term."""


def _with_gov(nes: NewEpochState, gov: Any) -> NewEpochState:
    """``nesEsL . esLStateL . lsUTxOStateL . utxosGovStateL`` set to ``gov``."""
    es = nes.nes_es
    ls = es.es_l_state
    us = replace(ls.ls_utxo_state, utxos_gov_state=gov)
    return replace(nes, nes_es=replace(es, es_l_state=replace(ls, ls_utxo_state=us)))


def with_typed_gov_state(era: CardanoEra, st: ShelleyLedgerState) -> ShelleyLedgerState:
    """``st`` with its undecoded ``GovState`` decoded into ``ConwayGovState``.

    The term is read with ``decode_conway_gov_state`` (``DecCBOR
    (ConwayGovState era)``, Governance.hs:341-356) at Conway's ``eraProtVerLow``,
    the version the ``NewEpochState`` around it is read at (Haskell decodes it
    there with ``decShareCBOR``, Types.hs:263-284, which shares memory and
    accepts the same bytes). Only Conway's ``GovState`` has types
    (``GovStateNotDecoded`` otherwise). Raises ``NotImplementedError`` from the
    stub leaves named in the module docstring until their owners land. A decode
    failure's offset is within the ``GovState`` term, not the file (the term's
    position is not kept; docs/specs/gaps/storage.md).
    """
    if era != CardanoEra.CONWAY:
        raise GovStateNotDecoded(era)
    from vibe.cardano.ledger.eras.conway.governance.state import decode_conway_gov_state

    nes = st.shelley_ledger_state
    gov = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    if not isinstance(gov, UndecodedTerm):
        return st
    typed = decode_full(
        Version(era_codec(era).version), "ConwayGovState", decode_conway_gov_state, gov.raw
    )
    return replace(st, shelley_ledger_state=_with_gov(nes, typed))


def with_undecoded_gov_state(st: ShelleyLedgerState) -> ShelleyLedgerState:
    """``st`` with a typed ``ConwayGovState`` written back into one undecoded term.

    The bytes are ``encode_conway_gov_state`` (``EncCBOR (ConwayGovState era)``,
    Governance.hs:358-373), the term ``ledger_state_codec`` writes verbatim.

    Haskell has one ``ConwayGovState`` and one ``EncCBOR`` for it. Here it has three
    forms, and only the typed one needs writing back: an undecoded term is already
    its bytes, and a ``StoredPulserGovState`` (a state decoded into the
    ``StateStore``, whose pulser's ``psDRepState`` lives in the store) is written by
    ``ledger_state_codec``'s own ``GovState`` encoder (``enc_stored_gov_state``:
    the record's bytes around ``psDRepState``, streamed from the store), which
    writes the same ``EncCBOR`` bytes. Any other form is left to that encoder,
    which refuses it.
    """
    from vibe.cardano.ledger.eras.conway.governance.state import (
        ConwayGovState,
        encode_conway_gov_state,
    )

    nes = st.shelley_ledger_state
    gov = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    if not isinstance(gov, ConwayGovState):
        return st
    raw = encode_conway_gov_state(gov)
    return replace(
        st, shelley_ledger_state=_with_gov(nes, nes_codec.UndecodedGovState(_GOV_OWNER, raw))
    )


# ---------------------------------------------------------------------------
# The state file
# ---------------------------------------------------------------------------


def _envelope(d: Decoder) -> int | None:
    """``decodeVersionWithHook decodeOldFormat [(1, …)]`` up to the ledger state.

    Returns 1 (``[1, l]``, the reader now at ``l``) or ``None`` (the old
    ``[tip, chainLength, l]``, tip and chain length read and dropped, as Haskell
    does). Raises :class:`UnknownSnapshotEncodingVersion` or
    :class:`InvalidSnapshotStart`.

    Haskell: Versioned.hs:134-162, Snapshots.hs:486-511.
    """
    if d.peek_token_type() not in (TokenType.LIST_LEN, TokenType.LIST_LEN64):
        raise InvalidSnapshotStart(d.offset(), None)
    n = d.decode_list_len()
    if n == 2:
        version = d.decode_word8()  # Serialise VersionNumber = decodeWord8 (Versioned.hs:35-37)
        if version != SNAPSHOT_ENCODING_VERSION1:
            raise UnknownSnapshotEncodingVersion(d.offset(), version)
        return SNAPSHOT_ENCODING_VERSION1
    if n != 3:
        raise InvalidSnapshotStart(d.offset(), n)
    # decodeOldFormat (Just 3): WithOrigin (RealPoint blk), then a Word64 (Snapshots.hs:502-507).
    # decodeWithOrigin = cardano-binary decodeMaybe: a definite [] or [x] (Util/CBOR.hs:347-348).
    n = d.decode_list_len()
    if n == 1:
        enforce_size(d, "RealPoint", 2)  # decodeRealPoint (Block/RealPoint.hs:88-93)
        d.decode_word64()  # SlotNo
        d.decode_bytes()  # HeaderHash (CardanoBlock c) = OneEraHash, a ShortByteString
    elif n != 0:
        raise DecoderErrorUnknownTag("Maybe", n)
    d.decode_word64()  # the chain length
    return None


def snapshot_encoding_version(data: bytes | mmap.mmap) -> int | None:
    """The snapshot encoding of a ``state`` file: 1, or ``None`` for the pre-versioned format.

    Reads only the envelope. A versioned file of any other version raises
    :class:`UnknownSnapshotEncodingVersion` (an 11.3 v2 snapshot does); a file
    that starts otherwise raises :class:`InvalidSnapshotStart`.
    """
    d = VersionedDecoder(data, _DISK_VERSION)
    return _as_read_failure(d, _envelope)


def _decode_ledger_telescope(d: Decoder, store: Any, typed_gov: bool) -> HardForkLedgerState:
    """``decodeDisk`` of the Cardano ``LedgerState`` (SerialiseDisk.hs:149-160), as m7.3.12 reads it."""

    def current(d: Decoder, era: CardanoEra) -> Any:
        if era == CardanoEra.BYRON:
            _, raw = d.with_slice(lambda d: d.skip_term())  # type: ignore[attr-defined]
            return UndecodedTerm(BYRON_OWNER, bytes(raw))
        st = decode_shelley_ledger_state_from(d, era, store)
        return with_typed_gov_state(era, st) if typed_gov else st

    return decode_telescope_from(d, current)


def _decode_ext_ledger_state(d: Decoder, store: Any, typed_gov: bool) -> SnapshotExtLedgerState:
    """``decodeExtLedgerState`` with the disk codecs (Extended.hs:455-505, :507-520)."""
    n = d.decode_list_len()
    ledger = _decode_ledger_telescope(d, store, typed_gov)
    enforce_size(d, "HeaderState", 2)
    _, tip = d.with_slice(lambda d: d.skip_term())  # type: ignore[attr-defined]
    chain_dep = decode_disk_chain_dep_state_from(d)
    header = SnapshotHeaderState(bytes(tip), chain_dep)
    if n == 2:
        return SnapshotExtLedgerState(ledger, header, None)
    if n == 3:
        _, peras = d.with_slice(lambda d: d.skip_term())  # type: ignore[attr-defined]
        return SnapshotExtLedgerState(ledger, header, bytes(peras))
    raise DecoderErrorCustom("ExtLedgerState", f"unexpected list length: {n}")


def decode_snapshot_state(
    data: bytes | mmap.mmap, *, store: Any = None, typed_gov: bool = False
) -> SnapshotExtLedgerState:
    """``readExtLedgerState``'s decoder over a whole ``state`` file (trailing bytes are an error).

    ``store``: stream the current era's large ``NewEpochState`` maps into this
    ``StateStore`` (decision A3; the default keeps them in memory).
    ``typed_gov``: decode the Conway ``GovState`` (see :func:`with_typed_gov_state`).

    The envelope is checked first, so an unknown encoding version raises its
    typed error before anything else is read. Any other failure is a
    ``DecoderErrorDeserialiseFailure`` (``ReadSnapshotFailed``), a leftover a
    ``DecoderErrorLeftover`` (``TrailingBytes``, Util/CBOR.hs:198-226).
    """
    d = VersionedDecoder(data, _DISK_VERSION)
    _as_read_failure(d, _envelope)
    if store is None:
        return _decode_rest(d, store, typed_gov)
    # One atomic load: a failure after the NewEpochState (header state, Peras
    # state, trailing bytes) leaves the store as it was; the NES's own load joins it.
    with store.loading(fresh=True):
        return _decode_rest(d, store, typed_gov)


def _decode_rest(d: VersionedDecoder, store: Any, typed_gov: bool) -> SnapshotExtLedgerState:
    """The ``ExtLedgerState`` after the envelope, to the end of the input.

    ``decode_full``'s failure mapping (Decoding.hs:109-127) on the same reader, so
    every offset is the file's, and with ``readIncremental``'s empty label
    (``ReadFailed (DecoderErrorDeserialiseFailure "" err)``, Util/CBOR.hs:198-226).
    """
    ext = _as_read_failure(d, lambda d: _decode_ext_ledger_state(d, store, typed_gov))
    if not d.at_end():
        raise DecoderErrorLeftover("", bytes(d._data[d.offset() :]))
    return ext


def _as_read_failure[A](d: VersionedDecoder, f: Callable[[Decoder], A]) -> A:
    """Run ``f``; any decoder failure becomes a ``DecoderErrorDeserialiseFailure``.

    The label is ``readIncremental``'s empty one and the offset the reader's, the
    file's. The typed envelope errors pass through as they are.
    """
    try:
        return f(d)
    except UnknownSnapshotEncodingVersion, InvalidSnapshotStart:
        raise
    except DecoderErrorDeserialiseFailure as e:
        raise DecoderErrorDeserialiseFailure("", e.offset, e.message) from e
    except DecoderError as e:
        raise DecoderErrorDeserialiseFailure("", d.offset(), str(e)) from e


def _encode_ledger_telescope(buf: bytearray, st: HardForkLedgerState) -> None:
    cur = st.current.current_state
    if isinstance(cur, ShelleyLedgerState):
        st = HardForkState(
            st.past, Current(st.current.current_start, with_undecoded_gov_state(cur))
        )
    encode_disk_ledger_state_into(buf, st)


def encode_snapshot_state(st: SnapshotExtLedgerState) -> bytes:
    """``encodeL (encodeDiskExtLedgerState ccfg)``: ``[1, [ledger, headerState, perasState]]``.

    Always the 3-field ``ExtLedgerState`` (``encodeExtLedgerState``,
    Extended.hs:411-438); a state read without a ``PerasState`` gets
    ``defaultPerasState``'s bytes, as Haskell writes it. The version is
    ``encodeWord8`` (Versioned.hs:35-37, :96-103).
    """
    e = Encoder(_DISK_VERSION)
    e.encode_list_len(2)
    e.encode_word8(SNAPSHOT_ENCODING_VERSION1)
    e.encode_list_len(3)
    buf = bytearray(e.result())
    _encode_ledger_telescope(buf, st.ledger_state)
    buf += b"\x82" + st.header_state.header_state_tip  # encodeListLen 2
    encode_disk_chain_dep_state_into(buf, st.header_state.header_state_chain_dep)
    buf += _DEFAULT_PERAS_STATE_CBOR if st.peras_state is None else st.peras_state
    return bytes(buf)


# ---------------------------------------------------------------------------
# The tables file
# ---------------------------------------------------------------------------


def _swap16(ix: int) -> int:
    """``byteSwap16``."""
    return ((ix & 0xFF) << 8) | (ix >> 8)


def _pack_big_endian_tx_in(txin: TxIn) -> bytes:
    """``packM`` of a ``BigEndianTxIn``: the 32 hash bytes, then the index big-endian.

    The table key is consensus's ``BigEndianTxIn`` (``type instance TxIn
    (ShelleyBlock proto era) = BigEndianTxIn``), whose ``BigEndianTxIx`` packs
    ``byteSwap16`` of the ``Word16`` so that the packed bytes sort as ``Ord TxIn``
    does (ouroboros-consensus-cardano Shelley/Ledger/Ledger.hs:329-356). It is not
    the ledger's ``MemPack TxIn`` (``tx_out.pack_tx_in``, little-endian).
    """
    return tx_in_id_bytes(txin) + txin.index.to_bytes(2, "big")


def _dec_mem_pack_tx_in(d: Decoder) -> TxIn:
    """``decodeMemPack`` of a ``BigEndianTxIn``: ``unpackMonadFail`` of a byte string.

    The bytes are the ledger's ``TxIn`` layout (34 bytes, checked by
    ``unpack_tx_in`` exactly as ``unpackM`` checks them) with the index read through
    ``byteSwap16`` (Shelley/Ledger/Ledger.hs:341-354; Decoding.hs:275-276). Only
    MemPack: unlike ``DecShareCBOR TxIn`` inside ``UTxOState``, the table decoder has
    no CBOR ``[txid, ix]`` alternative.
    """
    raw = d.decode_byte_array()  # type: ignore[attr-defined]
    try:
        le = unpack_tx_in(raw)
    except MemPackError as err:
        d.fail(f"TxIn: {err}")
    return TxIn(tx_in_id_bytes(le), _swap16(le.index))


def _dec_tx_out(d: Decoder, era: TxOutEra) -> CompactTxOut:
    """``decShareCBOR`` of the era's ``TxOut`` in a table: MemPack bytes.

    Haskell's instance also takes a CBOR ``TxOut`` (Babbage/TxOut.hs:526-541,
    Shelley/TxOut.hs:169-177); that alternative needs m7.1.8's wire decoder, as
    inside ``UTxOState`` (``ledger_state_codec._dec_tx_out``). 11.2.4 writes MemPack.
    """
    if d.peek_token_type() not in (TokenType.BYTES, TokenType.BYTES_INDEF):
        raise NotImplementedError("m7.1.8-value-txout: CBOR-encoded TxOut in a LedgerDB table")
    raw = d.decode_byte_array()  # type: ignore[attr-defined]
    try:
        return CompactTxOut.from_mempack(raw, era)
    except MemPackError as err:
        d.fail(f"TxOut: {err}")


def decode_snapshot_tables(ledger: HardForkLedgerState, data: bytes | mmap.mmap) -> UTxOTables:
    """``valuesMKDecoder`` of a ``tables`` file, with the decoded ``state`` as the hint.

    ``decodeListLenOf 1``, then the current era's ``decodeTablesWithHint``:
    Byron reads a map header and returns no entries; a Shelley-based era reads
    ``decodeMap decodeMemPack (decShareCBOR certInterns)`` at its
    ``eraProtVerLow`` (``eraDecoder``), each value the era's ``TxOut`` (MemPack
    bytes; the CBOR ``TxOut`` alternative is m7.1.8's). Interning the credentials
    of the accounts map only shares memory in Haskell; it accepts the same bytes.

    Haskell: Tables.hs:286-292; Cardano/Ledger.hs:213-255.
    """
    from vibe.cardano.binary.decoder import decode_map

    era = ledger.era

    def body(d: Decoder) -> InMemoryUTxOTables:
        d.decode_list_len_of(1)
        if era == CardanoEra.BYRON:
            d.decode_map_len()
            return InMemoryUTxOTables({})
        codec = era_codec(era)

        def entries(d: Decoder) -> dict[TxIn, CompactTxOut]:
            return decode_map(
                d,
                _dec_mem_pack_tx_in,
                lambda d: _dec_tx_out(d, codec.tx_out_era),
            )

        return InMemoryUTxOTables(
            d.enforce_decoder_version(Version(codec.version), entries)  # type: ignore[attr-defined]
        )

    return decode_full(_DISK_VERSION, "", body, data)  # readIncremental's empty label


def encode_snapshot_tables(ledger: HardForkLedgerState, tables: UTxOTables) -> bytes:
    """``valuesMKEncoder``: ``[map]``, streamed from ``tables`` in ``TxIn`` order.

    A Byron tip writes ``encodeMapLen 0`` whatever the tables hold; a
    Shelley-based era ``toPlainEncoding (eraProtVerLow @era) (encodeMap
    encodeMemPack encodeMemPack tbs)``: ``encodeMap`` is
    ``variableMapLenEncoding`` from version 2 (definite up to 23 entries,
    Encoder.hs:397-408, :436-443), each key (a ``BigEndianTxIn``) and value
    ``encodeMemPack`` (a byte string of the packed bytes, Encoding.hs:109-110).

    Haskell: Tables.hs:276-282; Cardano/Ledger.hs:191-211.
    """
    from vibe.cardano.binary.encoder import variable_map_len_encoding
    from vibe.cardano.consensus.ledger.tables import iter_tables

    era = ledger.era
    e = Encoder(_DISK_VERSION if era == CardanoEra.BYRON else Version(era_codec(era).version))
    e.encode_list_len(1)
    if era == CardanoEra.BYRON:
        e.encode_map_len(0)
        return e.result()
    n = tables.tables_size

    def contents(e: Encoder) -> None:
        count = 0
        for k, v in iter_tables(tables):
            e.encode_bytes(_pack_big_endian_tx_in(k))
            e.encode_bytes(v.mempack())
            count += 1
        if count != n:
            raise ValueError(f"UTxO table: tables_size {n}, but {count} entries read")

    variable_map_len_encoding(e, n, contents)
    return e.result()
