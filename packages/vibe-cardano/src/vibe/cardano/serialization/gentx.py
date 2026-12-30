"""Mempool transactions on the wire: the Cardano ``GenTx`` / ``GenTxId`` codecs.

A Shelley-based ``GenTx`` is the ledger transaction plus its TxId. On the wire
it is the transaction wrapped in CBOR-in-CBOR (tag 24), decoded at the era's
``eraProtVerLow``; the TxId is recomputed from the decoded body's original
bytes, never sent. Across the hard-fork combinator each value is an ``NS``
(see ``vibe.cardano.serialization.ns``): ``[era_index, tag24(tx)]`` and
``[era_index, txid32]``. The same codecs serve node-to-node tx-submission
(``CardanoNodeToNodeVersion2``) and node-to-client local tx-submission
(``CardanoNodeToClientVersion19``): every era is enabled at both, Dijkstra
included (``N``:288-316).

Per-era registry (m7.1.13a). Each Shelley-based era's transaction codec is
registered once by the module that owns it (:func:`register_gentx_era`):
Conway (index 6) here, from m7.1.11's ``decode_conway_tx`` and
``ConwayTx.to_cbor``; Shelley to Babbage (1-5) here too, from m7.1.15a's era
decoders (``ledger/eras/<era>/tx.py``, each at its ``eraProtVerLow``) and
``ShelleyTx.to_cbor`` / ``AlonzoTx.to_cbor``; Dijkstra (7) here too, from m7.1.13b's
decode-only ``decode_dijkstra_tx`` and ``DijkstraTx.to_cbor`` (Dijkstra's envelope and
refusals over Conway's decoder: a transaction of Dijkstra-only content is a decode
failure, where Haskell decodes it and its Conway mempool answers ``WrongEra``). Pre-Conway
genesis delegation and MIR certificates and protocol-parameter updates are the pycardano
fork's decoders (M7.1.4e). Byron (index 0) is a different codec (a
``MempoolPayload`` list, not tag 24): its ``GenTx`` raises ``ByronBlockNotSupported``
after its one structural check (M7.4.27 / M7.2.13); node-to-node tx-submission
builds its Byron ``GenTx`` itself (``vibe.cardano.network.txsubmission.cardano_codec``,
m7.8.7d). Byron's ``GenTxId`` (``[tag, hash]``) needs no ledger codec and is
decoded and encoded here (m7.8.7d).

What Haskell *writes* is not what it read: ``toCBOR (ShelleyTx _ tx) =
wrapCBORinCBOR toCBOR tx`` re-encodes the era transaction
(``toCBORForMempoolSubmission`` for Alonzo onwards: always four items, each
memoized part as its original bytes). A three-item transaction therefore
comes back with the is-valid flag. The TxId does not change (the body keeps
its bytes). ``txWireSize`` is the length of that re-encoding plus the tag-24
overhead (``M``:549), so no received bytes are kept: Haskell's ``GenTx`` holds
none (``ShelleyTx !TxId !(Tx TopTx era)``).

``matchTx`` and ``rematchValidatedTxs`` support (``InjectTxs.hs:75-247``; the
HFC's ``consensus/hardfork/combinator/inject_txs.py`` calls it): a transaction of
another era than the ledger's is re-serialised with its own era's ``toCBOR``
(:func:`encode_gentx_payload`) and decoded with the ledger era's ``fromCBOR``
(:func:`decode_gentx_in_era`), all bytes consumed; failure is
``MismatchEraInfo`` (:func:`rematch_gentx` returns ``None``).

Wired (m7.8.7d): the node's mempool holds these ``GenTx`` values and keys them by
:func:`gentx_id` (``vibe.cardano.mempool.node_ledger``), node-to-node TxSubmission2
and LocalTxMonitor carry them, and N2C LocalTxSubmission decodes with
:func:`decode_gentx` (m7.8.10b). ``rematch_gentx`` is M7.8.9's.

Haskell counterparts (11.2.4 pins, ``M`` =
vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Mempool.hs,
``S`` =
vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Node/Serialisation.hs,
``N`` =
vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs,
``IT`` =
vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/InjectTxs.hs,
``NB`` = vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/Block.hs,
``BM`` = vendor/cardano-ledger/eras/byron/ledger/impl/src/Cardano/Chain/MempoolPayload.hs).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import total_ordering
from typing import Any, Protocol

from vibe.cardano.binary.decoding import (
    ERA_PROT_VER_LOW,
    MIN_VERSION,
    Decoder,
    DecoderError,
    DecoderErrorCustom,
    DecoderErrorLeftover,
    DecoderErrorUnknownTag,
    Version,
)
from vibe.cardano.consensus.hardfork.cardano.eras import (
    DIJKSTRA_ERA_INDEX,
    ByronBlockNotSupported,
    CardanoEra,
    era_name,
)
from vibe.cardano.core_types import TxId
from vibe.cardano.serialization.cardano_block import decode_serialised, encode_serialised
from vibe.cardano.serialization.ns import NS_ERA_COUNT, decode_ns, encode_ns

__haskell_api__ = "Ouroboros.Consensus.Shelley.Ledger.Mempool"

__all__ = [
    "EraTx",
    "GenTx",
    "GenTxId",
    "crosses_byron_boundary",
    "decode_gentx",
    "decode_gentx_in_era",
    "decode_gentxid",
    "encode_gentx",
    "encode_gentx_payload",
    "encode_gentxid",
    "gentx_id",
    "register_gentx_era",
    "rematch_gentx",
    "wire_size_tx",
]

_BYRON_MAX_TAG = 3  # the four ``MempoolPayload`` / Byron ``GenTxId`` constructors
_HASH_SIZE = 32  # Blake2b-256, every era's TxId


class EraTx(Protocol):
    """What the registry needs of an era transaction: ``txIdTx`` over the body's
    original bytes (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core.hs:671-672).
    """

    def tx_id(self) -> TxId: ...


@dataclass(frozen=True, slots=True)
class GenTx:
    """A transaction as the mempool and tx-submission carry it.

    Haskell: ``data instance GenTx (ShelleyBlock proto era) = ShelleyTx !SL.TxId
    !(Tx TopTx era)`` (M:135); built by ``mkShelleyTx tx = ShelleyTx (txIdTx tx) tx``
    (M:228-230). Wrapped in the hard-fork ``NS`` with ``era_index``.

    Attributes:
        era_index: The ``NS`` index (0 = Byron, 1 = Shelley ... 6 = Conway,
            7 = Dijkstra).
        tx_id: The TxId of ``tx``'s body.
        tx: The ledger transaction (that era's ``Tx`` contract, e.g.
            ``vibe.cardano.ledger.eras.conway.tx.ConwayTx``). For Byron, until
            its codecs land (M7.4.27), the Byron ``GenTx``'s own encoding as
            ``bytes`` (``encCBOR`` of ``AMempoolPayload ByteString``: ``[tag,
            recoverBytes payload]``, BM:71-79, the list head ``0x82`` and the
            ``Word8`` tag first); :func:`encode_gentx_payload` writes it and
            :func:`gentx_id` reads its tag.
    """

    era_index: int
    tx_id: TxId
    tx: object

    def __post_init__(self) -> None:
        if not 0 <= self.era_index < NS_ERA_COUNT:
            raise ValueError(f"GenTx: no era at index {self.era_index}")


@total_ordering
@dataclass(frozen=True, slots=True, eq=False)
class GenTxId:
    """Haskell: ``newtype instance TxId (GenTx (ShelleyBlock proto era)) = ShelleyTxId
    SL.TxId`` (M:241), wrapped in the hard-fork ``NS`` (``HardForkGenTxId
    (OneEraGenTxId xs)``, HardFork/Combinator/Mempool.hs:559-575).

    Equality, ordering and hashing use the 32-byte hash only, ignoring the era
    and Byron's constructor, as ``Eq``/``Ord (OneEraGenTxId xs)`` do
    (``hardForkEqGenTxId``/``hardForkCompareGenTxId``, AcrossEras.hs:449-463);
    for Cardano that is ``compareCardanoGenTxId``, the hash read as four
    big-endian ``Word64``s, which is the byte order of the hash
    (Cardano/CanHardFork/OptimizedTxIdComparison.hs:56-133). The mempool's
    ``TxSeq`` lookups and tx-submission's maps of txids follow it.

    Attributes:
        era_index: The ``NS`` index (0 = Byron ... 7 = Dijkstra).
        tx_id: The TxId hash (``toRawTxIdHash``).
        byron_tag: Byron's ``TxId (GenTx ByronBlock)`` constructor (0
            ``ByronTxId``, 1 ``ByronDlgId``, 2 ``ByronUpdateProposalId``, 3
            ``ByronUpdateVoteId``, the tags of ``encodeByronGenTxId`` and
            ``decodeByronGenTxId``, Byron/Ledger/Mempool.hs:365-386); ``None``
            for a Shelley-based era.
    """

    era_index: int
    tx_id: TxId
    byron_tag: int | None = None

    def __post_init__(self) -> None:
        if not 0 <= self.era_index < NS_ERA_COUNT:
            raise ValueError(f"GenTxId: no era at index {self.era_index}")
        if (self.era_index == CardanoEra.BYRON) != (self.byron_tag is not None):
            raise ValueError("GenTxId: a Byron id has a constructor tag, no other era's has")
        if self.byron_tag is not None and not 0 <= self.byron_tag <= _BYRON_MAX_TAG:
            raise ValueError(f"GenTxId: no Byron constructor {self.byron_tag}")

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, GenTxId):
            return NotImplemented
        return bytes(self.tx_id) == bytes(other.tx_id)

    def __lt__(self, other: GenTxId) -> bool:
        if not isinstance(other, GenTxId):
            return NotImplemented
        return bytes(self.tx_id) < bytes(other.tx_id)

    def __hash__(self) -> int:
        return hash(bytes(self.tx_id))


# ---------------------------------------------------------------------------
# The per-era registry
# ---------------------------------------------------------------------------

TxPayloadDecoder = Callable[[Decoder], Any]
"""Decode one era transaction from ``d``.

``d`` is a decoder over the whole tag-24 contents at the era's
``eraProtVerLow``; the registry checks that the decoder consumed them all.
The value must keep its original bytes (``tx_id()`` is over the body's).
Haskell: the ``fromCBOR`` of ``FromCBOR (GenTx (ShelleyBlock proto era))``,
``eraDecoder @era ((. Full) . runAnnotator <$> decCBOR)`` under ``unwrapCBORinCBOR``
(M:285-290).
"""

TxEncoder = Callable[[Any], bytes]
"""The era's ``toCBOR`` of ``Tx TopTx era``, the bytes Haskell writes back
(``toEraCBOR @era``; for Alonzo onwards ``toCBORForMempoolSubmission``,
vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Tx.hs:540-574).
"""


@dataclass(frozen=True, slots=True)
class _EraCodec:
    decode_payload: TxPayloadDecoder
    encode_tx: TxEncoder


# Which module registers each Shelley-based era (the error raised until it does; every
# era, Shelley to Dijkstra, is registered at import, below).
_OWNER = {
    CardanoEra.SHELLEY: "m7.1.15a pre-conway-tx-decoders",
    CardanoEra.ALLEGRA: "m7.1.15a pre-conway-tx-decoders",
    CardanoEra.MARY: "m7.1.15a pre-conway-tx-decoders",
    CardanoEra.ALONZO: "m7.1.15a pre-conway-tx-decoders",
    CardanoEra.BABBAGE: "m7.1.15a pre-conway-tx-decoders",
    CardanoEra.CONWAY: "m7.1.13a gentx-codecs",
    DIJKSTRA_ERA_INDEX: "m7.1.13b dijkstra-gentx",
}

_ERAS: dict[int, _EraCodec] = {}


def register_gentx_era(
    era_index: int, decode_payload: TxPayloadDecoder, encode_tx: TxEncoder
) -> None:
    """Install the transaction codec of Shelley-based era ``era_index`` (1-7).

    Called once per era by the module that owns its transaction codec; a
    second registration is a ``ValueError`` (one owner per codec). Byron (0)
    is not a Shelley-based era and cannot be registered here.

    Haskell: the per-era ``FromCBOR``/``ToCBOR (GenTx (ShelleyBlock proto era))``
    instances (M:280-290) that the hard-fork ``dispatchDecoder`` selects by
    ``NS`` index (SerialiseNodeToNode.hs:80-109, SerialiseNodeToClient.hs:258-290).
    """
    if era_index not in _OWNER:
        raise ValueError(f"no Shelley-based era at index {era_index}")
    if era_index in _ERAS:
        raise ValueError(f"a GenTx codec for era {era_index} is already registered")
    _ERAS[era_index] = _EraCodec(decode_payload, encode_tx)


def _codec(era_index: int) -> _EraCodec:
    codec = _ERAS.get(era_index)
    if codec is None:
        raise NotImplementedError(
            f"no {era_name(era_index)} GenTx codec registered yet ({_OWNER[era_index]})"
        )
    return codec


def _era_version(era_index: int) -> Version:
    return ERA_PROT_VER_LOW[era_name(era_index)]


# ---------------------------------------------------------------------------
# One era's GenTx
# ---------------------------------------------------------------------------


def _byron_gentx(d: Decoder) -> GenTx:
    """Byron's ``GenTx`` decoder, as far as it goes without Byron's ledger codecs.

    ``decodeByronGenTx`` (Byron/Ledger/Mempool.hs:346-347) is ``fromByronCBOR``
    of ``AMempoolPayload``, which starts with ``enforceSize "MempoolPayload" 2``
    (BM:84-93): anything but a definite 2-item list is a decode failure, as in
    Haskell. A 2-item list may be a real Byron transaction:
    ``ByronBlockNotSupported`` (no verdict; M7.4.27 / M7.2.13).
    """
    from vibe.cardano.binary.decoder import enforce_size

    enforce_size(d, "MempoolPayload", 2)
    raise ByronBlockNotSupported("GenTx")


def _from_serialised(d: Decoder, era_index: int, dec: TxPayloadDecoder, payload: bytes) -> Any:
    """Run ``dec`` over all of ``payload`` at the era's ``eraProtVerLow``; any failure
    fails ``d`` here, after the tag-24 item (where cborg's outer decoder stands).

    Haskell: ``fromSerialised`` (NB:475-486): ``deserialiseFromBytes``, ``fail
    reason`` on its failure, ``fail "trailing bytes in CBOR-in-CBOR"`` on input
    left over, ``fail (show err)`` if the annotator fails.
    """
    from vibe.cardano.binary.decoder import decode_full

    try:
        return decode_full(_era_version(era_index), "GenTx", dec, payload)
    except DecoderErrorLeftover as e:
        reason, inner = "trailing bytes in CBOR-in-CBOR", e
    except DecoderError as e:
        reason, inner = getattr(e, "message", str(e)), e
    try:
        d.fail(reason)
    except DecoderError as outer:
        raise outer from inner  # the inner error stays reachable as the cause


def decode_gentx_in_era(era_index: int, d: Decoder) -> GenTx:
    """The era's ``FromCBOR (GenTx blk)``: ``tag24(tx bytes)``, the transaction decoded
    from all of the bytes at the era's ``eraProtVerLow``.

    The tag-24 envelope is plain cborg (any encoding of tag 24, a definite
    byte string) and is read before the era is looked up, so a broken
    envelope is a decode failure in every Shelley-based era. A well-formed
    envelope of an era with no registered codec raises ``NotImplementedError``
    naming its owner. Byron (0): :func:`_byron_gentx`.

    Haskell: ``fromCBOR = fmap mkShelleyTx $ unwrapCBORinCBOR $ eraDecoder @era $
    (. Full) . runAnnotator <$> decCBOR`` (M:285-290); ``unwrapCBORinCBOR``
    (NB:465-467); ``mkShelleyTx`` (M:228-230).
    """
    if era_index == CardanoEra.BYRON:
        return _byron_gentx(d)
    if era_index not in _OWNER:
        raise ValueError(f"no era at index {era_index}")
    payload = decode_serialised(d)
    codec = _codec(era_index)
    tx = _from_serialised(d, era_index, codec.decode_payload, payload)
    return GenTx(era_index, tx.tx_id(), tx)


def encode_gentx_payload(tx: GenTx) -> bytes:
    """The era ``GenTx``'s ``toCBOR``: ``tag24(encode_tx(tx))``, Haskell's re-encoding.

    This is ``ser`` of ``matchTx`` (IT:239). For Byron it is the stored Byron
    encoding (:class:`GenTx`), ``[tag, payload]``, never tag 24.

    Haskell: ``toCBOR (ShelleyTx _txid tx) = wrapCBORinCBOR toCBOR tx`` (M:280-283);
    ``wrapCBORinCBOR`` (NB:454-455); Byron ``encodeByronGenTx`` (Byron/Ledger/Mempool.hs:330-331).
    """
    if tx.era_index == CardanoEra.BYRON:
        if not isinstance(tx.tx, bytes):
            raise ByronBlockNotSupported("GenTx")
        return tx.tx
    return encode_serialised(_codec(tx.era_index).encode_tx(tx.tx))


# ---------------------------------------------------------------------------
# The hard-fork GenTx and GenTxId
# ---------------------------------------------------------------------------


def gentx_id(tx: GenTx) -> GenTxId:
    """``txId`` of the hard-fork ``GenTx``: the era's ``txId`` in the same ``NS``.

    Haskell: ``txId = HardForkGenTxId . OneEraGenTxId . hcmap proxySingle
    (WrapGenTxId . txId) . getOneEraGenTx . getHardForkGenTx``
    (HardFork/Combinator/Mempool.hs:567-573); per era ``txId (ShelleyTx i _) =
    ShelleyTxId i`` (M:255-256). Byron's ``txId`` keeps the payload's
    constructor (``ByronTx`` gives ``ByronTxId``, ``ByronDlg`` ``ByronDlgId``, and so
    on, in the ``HasTxId (GenTx ByronBlock)`` instance, Byron/Ledger/Mempool.hs:212-216): the tag of the stored ``[tag,
    payload]`` encoding (:class:`GenTx`).
    """
    if tx.era_index == CardanoEra.BYRON:
        if not isinstance(tx.tx, bytes | bytearray) or len(tx.tx) < 2 or tx.tx[0] != 0x82:
            raise ByronBlockNotSupported("GenTxId")
        return GenTxId(tx.era_index, tx.tx_id, tx.tx[1])
    return GenTxId(tx.era_index, tx.tx_id)


def wire_size_tx(tx: GenTx) -> int:
    """``wireSizeTxF`` of a Shelley-based era's transaction: the length of its re-encoding.

    ``wireSizeTxF = to $ checkedFromIntegral . LBS.length . serialize
    (eraProtVerLow @era) . encCBOR`` (cardano-ledger 8af7a3a9,
    libs/cardano-ledger-core/src/Cardano/Ledger/Core.hs:677-690): the bytes
    Haskell would write (the era's ``toCBOR``, for Alonzo onwards
    ``toCBORForMempoolSubmission``, four items whatever was received), never
    the received bytes. Byron is not a Shelley-based era (``ValueError``).
    """
    if tx.era_index == CardanoEra.BYRON:
        raise ValueError(
            "wireSizeTxF is a Shelley-based era's (Byron: Byron/Ledger/Mempool.hs:150-157)"
        )
    return len(_codec(tx.era_index).encode_tx(tx.tx))


def encode_gentx(tx: GenTx) -> bytes:
    """``NS`` of the era ``GenTx``: ``[era_index, tag24(encode_tx(tx))]``.

    Haskell: ``encodeNodeToNode = dispatchEncoder `after` (getOneEraGenTx .
    getHardForkGenTx)`` (SerialiseNodeToNode.hs:154-158; N2C ``encodeNodeToClient``,
    SerialiseNodeToClient.hs:362-367) over ``toCBOR`` (S:222-226, N2C S:385-389).
    """
    return encode_ns(tx.era_index, encode_gentx_payload(tx))


def decode_gentx(d: Decoder) -> GenTx:
    """Decode ``NS`` of the era ``GenTx`` (:func:`decode_gentx_in_era`).

    Haskell: ``decodeNodeToNode = fmap (HardForkGenTx . OneEraGenTx) .:
    dispatchDecoder`` (SerialiseNodeToNode.hs:154-159; N2C ``decodeNodeToClient``,
    SerialiseNodeToClient.hs:362-367), ``decodeNS`` (AcrossEras.hs:140-158).
    """
    _, tx = decode_ns(d, decode_gentx_in_era)
    return tx


def _encode_tx_id(tx_id: TxId) -> bytes:
    from vibe.cardano.binary.encoder import Encoder

    e = Encoder(MIN_VERSION)
    e.encode_bytes(bytes(tx_id))
    return e.result()


def encode_gentxid(txid: GenTxId) -> bytes:
    """``[era_index, bytes(32)]``; Byron ``[0, [tag, bytes(32)]]``.

    Haskell: ``encodeNodeToNode _ _ = toEraCBOR @era`` (S:229-233; N2C
    ``encodeNodeToClient``, S:392-396);
    ``EncCBOR TxId`` is the hash's bytes. Byron: ``encodeByronGenTxId``
    (Byron/Ledger/Mempool.hs:365-374; Byron/Node/Serialisation.hs:148-150, N2C
    :181-183), ``encodeListLen 2``, the constructor's ``Word8`` and the
    ``AbstractHash``'s bytes.
    """
    if txid.era_index == CardanoEra.BYRON:
        from vibe.cardano.binary.encoder import Encoder

        e = Encoder(MIN_VERSION)
        e.encode_list_len(2)
        e.encode_word8(txid.byron_tag)  # type: ignore[arg-type]
        e.encode_bytes(bytes(txid.tx_id))
        return encode_ns(txid.era_index, e.result())
    return encode_ns(txid.era_index, _encode_tx_id(txid.tx_id))


def _byron_gentxid(d: Decoder) -> GenTxId:
    """``decodeByronGenTxId`` (Byron/Ledger/Mempool.hs:376-386): ``enforceSize "GenTxId
    (ByronBlock cfg)" 2``, a ``Word8`` constructor tag (anything above 3 is
    ``DecoderErrorUnknownTag``) and ``fromByronCBOR`` of the ``AbstractHash``:
    cborg's ``decodeBytes`` (a definite string) and the 32-byte check
    ``"Bytes not expected length"`` (cardano-ledger 8af7a3a9,
    eras/byron/crypto/src/Cardano/Crypto/Hashing.hs:155-167). It needs none of
    Byron's ledger codecs.
    """
    from vibe.cardano.binary.decoder import enforce_size
    from vibe.cardano.binary.reader import CborReader

    enforce_size(d, "GenTxId (ByronBlock cfg)", 2)
    tag = d.decode_word8()
    if tag > _BYRON_MAX_TAG:
        raise DecoderErrorUnknownTag("GenTxId (ByronBlock cfg)", tag)
    assert isinstance(d, CborReader)
    raw = CborReader.decode_bytes(d)
    if len(raw) != _HASH_SIZE:
        raise DecoderErrorCustom("AbstractHash", "Bytes not expected length")
    return GenTxId(CardanoEra.BYRON, TxId(raw), tag)


def _decode_era_gentxid(era_index: int, d: Decoder) -> GenTxId:
    if era_index == CardanoEra.BYRON:
        return _byron_gentxid(d)
    from vibe.cardano.ledger.eras.conway.tx import decode_conway_gen_tx_id_payload

    enforce = getattr(d, "enforce_decoder_version", None)
    if enforce is None:
        raise TypeError("the GenTxId codec needs a VersionedDecoder (decode_full)")
    # ``DecCBOR TxId`` (``decodeFixedSized``, version-gated: indefinite bytes from
    # 12) at the era's ``eraProtVerLow``; the same decoder in every Shelley-based era.
    return GenTxId(era_index, enforce(_era_version(era_index), decode_conway_gen_tx_id_payload))


def decode_gentxid(d: Decoder) -> GenTxId:
    """Decode ``NS`` of a 32-byte TxId, at the era's ``eraProtVerLow``.

    Every Shelley-based era (Dijkstra too) decodes its ``GenTxId`` with the
    same ``DecCBOR TxId``; Byron with ``decodeByronGenTxId`` (:func:`_byron_gentxid`).

    Haskell: ``decodeNodeToNode _ _ = fromEraCBOR @era`` (S:229-233; N2C
    ``decodeNodeToClient``, S:392-396);
    Byron's ``decodeNodeToNode _ _ = decodeByronGenTxId``, Byron/Node/Serialisation.hs:148-150
    (N2C :181-183).
    """
    _, txid = decode_ns(d, _decode_era_gentxid)
    return txid


# ---------------------------------------------------------------------------
# matchTx
# ---------------------------------------------------------------------------


def crosses_byron_boundary(era_index: int, other_era_index: int) -> bool:
    """Whether exactly one of the two eras is Byron: then ``de`` of ``matchTx`` always fails.

    A Byron ``ser`` is ``[tag, payload]`` (``encodeByronGenTx``, not tag 24),
    which every Shelley-based ``fromCBOR`` refuses at its first token
    (``decodeTag``); a Shelley-based ``ser`` is tag 24, which Byron's refuses
    at its first token (``enforceSize "MempoolPayload" 2``; Byron/Ledger/Mempool.hs:330-347,
    BM:63-93, M:280-290). So Byron and the Shelley-based eras never match
    each other, whatever the Byron payload holds, and no codec (nor Byron's
    DEFER-LOW ``txForgetValidated``) needs to run to know it. The one copy of
    this rule: :func:`rematch_gentx` and ``rematchValidatedTxs``
    (``consensus/hardfork/combinator/inject_txs.py``) both use it.
    """
    return (era_index == CardanoEra.BYRON) != (other_era_index == CardanoEra.BYRON)


def rematch_gentx(tx: GenTx, target_era_index: int) -> GenTx | None:
    """The transaction as a ``GenTx`` of the ledger's era, or ``None`` (``MismatchEraInfo``).

    Same era: ``tx`` itself (``matchTelescope`` matches, no re-serialisation).
    Another era: ``de`` of ``matchTx``: ``deserialiseFromBytes fromCBOR ser``
    with ``ser`` = :func:`encode_gentx_payload` of ``tx`` and ``fromCBOR`` the
    target era's (:func:`decode_gentx_in_era`); ``None`` if it fails or leaves
    bytes. ``NotImplementedError`` (an unregistered Shelley-based era) is no
    verdict and propagates.

    When exactly one of the two eras is Byron the answer is ``None`` without
    re-serialising (:func:`crosses_byron_boundary`), so a Byron ``GenTx``
    vibe cannot re-encode yet (M7.4.27) does not raise
    ``ByronBlockNotSupported`` here.

    Haskell: ``matchTx`` (IT:216-246); callers ``HardFork/Combinator/Mempool.hs``
    :361, :401, :496, through ``matchTx``
    (``consensus/hardfork/combinator/inject_txs.py``), and ``rematchValidatedTxs``
    (IT:75-193) there too, whose ``go'`` re-decodes (IT:163-181).
    """
    if not 0 <= target_era_index < NS_ERA_COUNT:
        raise ValueError(f"no era at index {target_era_index}")
    if tx.era_index == target_era_index:
        return tx
    if crosses_byron_boundary(tx.era_index, target_era_index):
        return None  # ``de`` fails at the first token (IT:243-247)
    from vibe.cardano.binary.decoder import decode_full

    ser = encode_gentx_payload(tx)
    try:
        return decode_full(
            MIN_VERSION, "GenTx", lambda d: decode_gentx_in_era(target_era_index, d), ser
        )
    except DecoderError:
        return None


# ---------------------------------------------------------------------------
# Conway (index 6)
# ---------------------------------------------------------------------------


def _register_conway() -> None:
    """Conway's ``GenTx``: m7.1.11's ``decode_conway_tx`` and ``ConwayTx.to_cbor``.

    Haskell: ``Tx TopTx ConwayEra`` = ``MkConwayTx (AlonzoTx ...)``; decoder
    ``DecCBOR (Annotator (AlonzoTx l era))`` (Alonzo/Tx.hs:577-604), encoder
    ``toCBORForMempoolSubmission`` (Alonzo/Tx.hs:540-564).
    """
    from vibe.cardano.ledger.eras.conway.tx import ConwayTx, decode_conway_tx

    register_gentx_era(CardanoEra.CONWAY, decode_conway_tx, ConwayTx.to_cbor)


def _register_pre_conway() -> None:
    """Shelley to Babbage (indices 1-5): m7.1.15a's era decoders and Haskell's re-encodings.

    Haskell: ``Tx TopTx era`` is ``ShelleyTx`` for Shelley, Allegra and Mary (decoder
    ``DecCBOR (Annotator (ShelleyTx l era))``, Shelley/Tx.hs:185-197; encoder
    ``EncCBOR (ShelleyTx l era)``, :294-303) and ``AlonzoTx`` for Alonzo and Babbage
    (Alonzo/Tx.hs:577-604; ``toCBORForMempoolSubmission``, :540-564), each decoded at
    the era's ``eraProtVerLow``.
    """
    from vibe.cardano.ledger.eras.allegra.tx import decode_allegra_era_tx
    from vibe.cardano.ledger.eras.alonzo.tx import AlonzoTx, decode_alonzo_era_tx
    from vibe.cardano.ledger.eras.babbage.tx import decode_babbage_era_tx
    from vibe.cardano.ledger.eras.mary.tx import decode_mary_era_tx
    from vibe.cardano.ledger.eras.shelley.tx import ShelleyTx, decode_shelley_era_tx

    register_gentx_era(CardanoEra.SHELLEY, decode_shelley_era_tx, ShelleyTx.to_cbor)
    register_gentx_era(CardanoEra.ALLEGRA, decode_allegra_era_tx, ShelleyTx.to_cbor)
    register_gentx_era(CardanoEra.MARY, decode_mary_era_tx, ShelleyTx.to_cbor)
    register_gentx_era(CardanoEra.ALONZO, decode_alonzo_era_tx, AlonzoTx.to_cbor)
    register_gentx_era(CardanoEra.BABBAGE, decode_babbage_era_tx, AlonzoTx.to_cbor)


_register_conway()
_register_pre_conway()

# ---------------------------------------------------------------------------
# Dijkstra (index 7)
# ---------------------------------------------------------------------------


def _register_dijkstra() -> None:
    """Dijkstra's ``GenTx``, decode-only (m7.1.13b): ``decode_dijkstra_tx`` and
    ``DijkstraTx.to_cbor``.

    Haskell: ``DecCBOR (Annotator (DijkstraTx l era))`` (``decodeDijkstraTopTx``,
    vendor/cardano-ledger/eras/dijkstra/impl/src/Cardano/Ledger/Dijkstra/Tx.hs:152-175)
    and ``toCBORForMempoolSubmission`` (Tx.hs:500-514). Blocks and headers of the era
    stay ``UnsupportedEra`` (upgrade track, VNODE-598).
    """
    from vibe.cardano.ledger.eras.dijkstra.tx import DijkstraTx, decode_dijkstra_tx

    register_gentx_era(DIJKSTRA_ERA_INDEX, decode_dijkstra_tx, DijkstraTx.to_cbor)


_register_dijkstra()
