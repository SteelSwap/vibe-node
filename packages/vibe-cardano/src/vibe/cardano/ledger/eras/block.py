"""The ledger block of a Shelley-based era: ``Cardano.Ledger.Block`` and the per-era ``Block`` codecs.

A ledger block is a header and a body, written as one list: ``[header,
segment, segment, segment]`` for Shelley, Allegra and Mary (four items) and
``[header, segment, segment, segment, segment]`` from Alonzo (five). The body
is a "group": its segments sit inline in the block's list
(``encCBORGroup``), see :mod:`vibe.cardano.ledger.eras.shelley.block_body`
and :mod:`vibe.cardano.ledger.eras.alonzo.block_body`.

Haskell (11.2.4 pins, under ``vendor/cardano-ledger/``):

* :class:`Block`: ``data Block h era = Block {blockHeader, blockBody}``
  (libs/cardano-ledger-core/src/Cardano/Ledger/Block.hs:51-55);
* :func:`decode_block`: ``decodeRecordNamed "Block" (const 4)`` for
  Shelley/Allegra/Mary (eras/shelley/impl/src/Cardano/Ledger/Shelley/Block.hs:37-45,
  Allegra/BlockBody.hs:54-62, Mary/BlockBody.hs:54-62) and ``(const 5)``
  from Alonzo (eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Block.hs:37-45,
  Babbage/BlockBody.hs:48-56, Conway/BlockBody.hs:48-56): the header's
  ``DecCBOR (Annotator h)``, then the body's; a definite list's length is
  checked after both (``matchSize "Record Block"``);
* :func:`encode_block`: ``encodeListLen 4|5 <> encCBOR h <> encCBORGroup txns``
  (the same files);
* :func:`needed_tx_ins_for_block`: ``neededTxInsForBlock``
  (libs/cardano-ledger-core/src/Cardano/Ledger/Block.hs:90-109), the inputs the
  LedgerDB reads before applying the block;
* :func:`hash_block_body`, :func:`block_body_size`: ``hashBlockBody`` and
  ``blockBodySize`` of ``class EraBlockBody`` (libs/cardano-ledger-core/src/Cardano/Ledger/Core.hs);
* :func:`block_issuer_block_header`, :func:`block_header_size_block_header`,
  :func:`block_body_size_block_header`, :func:`block_body_hash_block_header`,
  :func:`slot_no_block_header`, :func:`prot_ver_block_header`: the getters of
  ``class EraBlockHeader`` and ``class PraosEraBlockHeader``
  (libs/cardano-ledger-core/src/Cardano/Ledger/Block.hs:120-131), whose instances
  for the Praos ``Header`` (libs/cardano-protocol/src/Cardano/Protocol/Praos/BlockHeader.hs:241-255)
  and the TPraos ``BHeader`` read the same header-body fields.

The header is ``ShelleyProtocolHeader proto``: TPraos ``BHeader`` (module
1.5b) for Shelley to Alonzo and Praos ``Header`` (module 1.5) for Babbage and
Conway (ouroboros-consensus-cardano ``Ouroboros/Consensus/Shelley/Eras.hs``,
``Protocol/{TPraos,Praos}.hs``).

**Strict codec registration (m7.1.7).** :func:`register_block_decoders`
installs :func:`decode_block` for every Shelley-based block tag in
:mod:`vibe.cardano.serialization.cardano_block`, where the HFC envelope runs
it at the era's ``eraProtVerLow``. Inside a strict decode each transaction
part goes through the era's :class:`~vibe.cardano.ledger.eras.shelley.block_body.TxPartDecoders`.
Shelley to Babbage are registered at import from m7.1.15a's era decoders
(:func:`vibe.cardano.ledger.eras.shelley.tx.era_tx_part_decoders`).
:func:`register_block_decoders` also installs the part decoders of every era
whose owner has landed them as a module (:data:`_TX_PARTS_MODULE`; Conway's
``TX_PARTS`` since m7.1.12b, :mod:`vibe.cardano.ledger.eras.conway.block_body`).
An era with no part decoders registered raises ``NotImplementedError`` naming
the owner at its first part, so the strict codec never accepts a transaction
Haskell would reject. A body with no transactions decodes in full.
:func:`decode_block` with the default ``RAW_TX_PARTS`` keeps parts as
raw slices (the body hash and size need nothing else).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from vibe.cardano.binary.decoder import decode_record_named
from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW, Decoder, Version
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.ledger.eras.alonzo.block_body import AlonzoBlockBody, decode_alonzo_block_body
from vibe.cardano.ledger.eras.shelley.block_body import (
    RAW_TX_PARTS,
    ShelleyBlockBody,
    TxPartDecoders,
    decode_shelley_block_body,
)
from vibe.core.resource_registry import MaskedLock

__all__ = [
    "SHELLEY_BASED_ERAS",
    "Block",
    "BlockBody",
    "PraosBbodySignal",
    "TPraosBbodySignal",
    "block_body_hash_block_header",
    "block_body_size",
    "block_body_size_block_header",
    "block_header_size_block_header",
    "block_issuer_block_header",
    "block_list_len",
    "decode_block",
    "decoders_registered",
    "encode_block",
    "hash_block_body",
    "needed_tx_ins_for_block",
    "prot_ver_block_header",
    "register_block_decoders",
    "register_header_decoders",
    "register_tx_part_decoders",
    "slot_no_block_header",
]

BlockBody = ShelleyBlockBody | AlonzoBlockBody
"""``BlockBody era``: ``ShelleyBlockBody`` to Mary, ``AlonzoBlockBody`` from Alonzo."""

SHELLEY_BASED_ERAS: tuple[str, ...] = ("Shelley", "Allegra", "Mary", "Alonzo", "Babbage", "Conway")
"""The eras with a ledger ``Block`` here (Dijkstra is upgrade track)."""

_SHELLEY_BODY_ERAS = frozenset({"Shelley", "Allegra", "Mary"})
_TPRAOS_ERAS = frozenset({"Shelley", "Allegra", "Mary", "Alonzo"})


@dataclass(frozen=True, slots=True)
class Block:
    """``data Block h era = Block {blockHeader :: !h, blockBody :: !(BlockBody era)}``.

    Attributes:
        block_header: the protocol header, a TPraos ``BHeader`` (Shelley to
            Alonzo) or a Praos ``Header`` (Babbage, Conway), memoized over
            its original bytes.
        block_body: the era's block body.
    """

    block_header: Any
    block_body: BlockBody


@dataclass(frozen=True, slots=True)
class TPraosBbodySignal:
    """``data TPraosBbodySignal era = TPraosBbodySignal (Block h era)``: BBODY's signal, Shelley to Alonzo.

    Haskell: Block.hs:111-112 (``h`` a TPraos header).
    """

    block: Block


@dataclass(frozen=True, slots=True)
class PraosBbodySignal:
    """``data PraosBbodySignal era = PraosBbodySignal (Block h era)``: BBODY's signal, Babbage and Conway.

    Haskell: Block.hs:114-115 (``h`` a Praos header, ``PraosEraBlockHeader``).
    """

    block: Block


def _check_era(era: str) -> None:
    if era not in SHELLEY_BASED_ERAS:
        raise ValueError(f"no Shelley-based ledger block for era {era!r}")


def block_list_len(era: str) -> int:
    """``1 + listLen`` of the era's body: 4 to Mary, 5 from Alonzo."""
    _check_era(era)
    return 4 if era in _SHELLEY_BODY_ERAS else 5


def _header_decoder(era: str) -> Callable[[Decoder], Any]:
    if era in _TPRAOS_ERAS:
        from vibe.cardano.protocol.tpraos.header import decode_bheader

        return decode_bheader
    from vibe.cardano.protocol.praos.header import decode_header

    return decode_header


def decode_block(d: Decoder, era: str, parts: TxPartDecoders = RAW_TX_PARTS) -> Block:
    """The era's ledger block: ``decodeRecordNamed "Block" (const 4|5)`` over header and body.

    Runs at ``d``'s current version (the caller's ``eraDecoder``); the HFC
    envelope sets it to the era's ``eraProtVerLow``. ``parts`` decodes each
    transaction part (raw slices by default).

    Raises:
        DecoderError: Haskell's failures, in its order: the header's, the
            body's (see the body decoders), then ``DecoderErrorSizeMismatch
            "Record Block"`` for a definite list of the wrong length, or
            ``"Excess terms in array"`` for an indefinite one.
    """
    n = block_list_len(era)
    header_dec = _header_decoder(era)
    body_dec = decode_shelley_block_body if era in _SHELLEY_BODY_ERAS else decode_alonzo_block_body

    def fields(d: Decoder) -> Block:
        header = header_dec(d)
        return Block(header, body_dec(d, parts))

    return decode_record_named(d, "Block", lambda _b: n, fields)


def encode_block(e: Encoder, blk: Block) -> None:
    """``encodeListLen n <> encCBOR h <> encCBORGroup txns``: the header's and the body's original bytes."""
    e.encode_list_len(1 + blk.block_body.list_len())
    blk.block_header.enc_cbor(e)
    blk.block_body.enc_cbor_group(e)


def hash_block_body(body: BlockBody) -> bytes:
    """``hashBlockBody``: ``sbbHash`` / ``abbHash``, the segments' hash."""
    return body.hash


def block_body_size(body: BlockBody, version: Version | None = None) -> int:
    """``blockBodySize (ProtVer v _)``: the length of the body's segments (``v`` changes nothing)."""
    return body.size


def needed_tx_ins_for_block(blk: Block, era: str) -> frozenset[Any]:
    """``neededTxInsForBlock``: every input of the block's transactions that an earlier
    block created.

    The union of each transaction's ``allInputsTxBodyF`` (spending, collateral and
    reference inputs), less those whose transaction id is one of this block's own
    transactions (an output created and spent in the same block is not read from the
    UTxO). The consensus layer reads these keys from the LedgerDB tables and hands
    only their values to the ledger (``getBlockKeySets``).

    Only Conway's transactions are decoded here (``txSeqBlockBodyL`` through
    :func:`~vibe.cardano.ledger.eras.conway.rules.bbody.tx_seq_block_body`); a block of
    an earlier era with transactions raises ``NotImplementedError`` naming the owner
    of its transaction decoders. A block without transactions needs nothing.

    Haskell: ``neededTxInsForBlock`` (libs/cardano-ledger-core/src/Cardano/Ledger/Block.hs:90-109).
    """
    _check_era(era)
    body = blk.block_body
    n_txs = len(body.sbb_txs) if isinstance(body, ShelleyBlockBody) else len(body.abb_tx_bodies)
    if n_txs == 0:
        return frozenset()
    if era != "Conway":
        raise NotImplementedError(
            f"neededTxInsForBlock of a {era} block: its transaction decoders are "
            f"{_TX_PARTS_OWNER[era]}"
        )
    from vibe.cardano.ledger.eras.conway.rules.bbody import tx_seq_block_body
    from vibe.cardano.ledger.eras.conway.tx_body import all_inputs_tx_body

    bodies = [tx.body for tx in tx_seq_block_body(body)]
    new_tx_ids = {bytes(b.tx_id()) for b in bodies}
    all_tx_ins: set[Any] = set()
    for b in bodies:
        all_tx_ins |= all_inputs_tx_body(b)
    return frozenset(i for i in all_tx_ins if bytes(i.transaction_id) not in new_tx_ids)


# ---------------------------------------------------------------------------
# EraBlockHeader / PraosEraBlockHeader getters (Block.hs:120-131)
# ---------------------------------------------------------------------------
#
# The Praos ``Header`` (Babbage, Conway) and the TPraos ``BHeader`` (Shelley to
# Alonzo) both expose their signed part as ``.body`` with the same field names,
# and their original bytes as ``.memo``, so one getter serves both instances.


def block_issuer_block_header(blk: Block) -> bytes:
    """``blockIssuerBlockHeaderG``: ``hashKey`` of the header's cold key (a 28-byte ``KeyHash``).

    Haskell: ``to (hashKey . hbVk)`` (Praos/BlockHeader.hs:244-245); TPraos reads
    ``bheaderVk``.
    """
    from vibe.cardano.ledger.core.keys import hash_key

    return hash_key(blk.block_header.body.issuer_vk)


def block_header_size_block_header(blk: Block) -> int:
    """``blockHeaderSizeBlockHeaderG``: ``originalBytesSize`` of the header (Praos/BlockHeader.hs:242-243)."""
    return blk.block_header.memo.original_bytes_size()


def block_body_size_block_header(blk: Block) -> int:
    """``blockBodySizeBlockHeaderL``: the body size the header claims, ``hbBodySize`` (a ``Word32``)."""
    return blk.block_header.body.body_size


def block_body_hash_block_header(blk: Block) -> bytes:
    """``blockBodyHashBlockHeaderL``: the body hash the header claims, ``hbBodyHash``."""
    return bytes(blk.block_header.body.body_hash)


def slot_no_block_header(blk: Block) -> int:
    """``slotNoBlockHeaderL``: ``hbSlotNo``."""
    return blk.block_header.body.slot_no


def prot_ver_block_header(blk: Block) -> Any:
    """``protVerBlockHeaderL`` (``PraosEraBlockHeader``, Praos/BlockHeader.hs:253-255): ``hbProtVer``."""
    return blk.block_header.body.prot_ver


# ---------------------------------------------------------------------------
# Strict codec registration (m7.1.7's per-era registry)
# ---------------------------------------------------------------------------

#: Which module owns each era's transaction part decoders.
_TX_PARTS_OWNER = {
    "Shelley": "m7.1.15a pre-conway-tx-decoders",
    "Allegra": "m7.1.15a pre-conway-tx-decoders",
    "Mary": "m7.1.15a pre-conway-tx-decoders",
    "Alonzo": "m7.1.15a pre-conway-tx-decoders",
    "Babbage": "m7.1.15a pre-conway-tx-decoders",
    "Conway": "m7.1.12b conway-tx-in-block (landed, see _TX_PARTS_MODULE)",
}


#: The eras whose owner has landed its part decoders as a module: the module whose
#: ``TX_PARTS`` :func:`register_block_decoders` installs (Shelley to Babbage are
#: registered at import instead, by :func:`_register_pre_conway_tx_parts`).
_TX_PARTS_MODULE = {
    "Conway": "vibe.cardano.ledger.eras.conway.block_body",
}


def _unregistered(era: str, part: str) -> Callable[[Decoder], Any]:
    def dec(_d: Decoder) -> Any:
        raise NotImplementedError(
            f"no strict {era} {part} decoder registered yet ({_TX_PARTS_OWNER[era]})"
        )

    return dec


def _default_tx_parts(era: str) -> TxPartDecoders:
    return TxPartDecoders(
        _unregistered(era, "tx body"),
        _unregistered(era, "tx witness set"),
        _unregistered(era, "tx auxiliary data"),
    )


_DEFAULT_TX_PARTS: dict[str, TxPartDecoders] = {
    e: _default_tx_parts(e) for e in SHELLEY_BASED_ERAS
}
_TX_PARTS: dict[str, TxPartDecoders] = dict(_DEFAULT_TX_PARTS)


def register_tx_part_decoders(era: str, parts: TxPartDecoders) -> None:
    """Install the era's strict transaction part decoders, once (m7.1.12b Conway, m7.1.15a the rest).

    Raises:
        ValueError: not a Shelley-based era, or already registered.
    """
    _check_era(era)
    if _TX_PARTS[era] is not _DEFAULT_TX_PARTS[era]:
        raise ValueError(f"tx part decoders for {era} are already registered")
    _TX_PARTS[era] = parts


def _strict_block_decoder(era: str) -> Callable[[Decoder], Block]:
    def dec(d: Decoder) -> Block:
        return decode_block(d, era, _TX_PARTS[era])

    return dec


def register_block_decoders() -> None:
    """Install :func:`decode_block` as the strict block decoder of every Shelley-based tag (2 to 7).

    Also installs the landed eras' transaction part decoders (:data:`_TX_PARTS_MODULE`).
    Idempotent: a tag that already has this module's decoder, and an era whose
    part decoders are already registered, are left alone.
    Haskell: the Shelley-based ``decodeDisk`` entries of ``CardanoCodecConfig``
    (``decodeShelleyBlock = eraDecoder @era (runAnnotator <$> decCBOR)``,
    ouroboros-consensus-cardano Shelley/Ledger/Block.hs:320-327).
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, block_tag_of_era
    from vibe.cardano.serialization import cardano_block as cb

    for era in SHELLEY_BASED_ERAS:
        tag = block_tag_of_era(CardanoEra[era.upper()])
        current = cb._BLOCK_DECODERS[tag]
        if getattr(current, "__vibe_ledger_block__", False):
            continue
        dec = _strict_block_decoder(era)
        dec.__vibe_ledger_block__ = True  # type: ignore[attr-defined]
        cb.register_block_decoder(tag, dec)
    _register_landed_tx_parts()


def _register_landed_tx_parts() -> None:
    from importlib import import_module

    for era, module in _TX_PARTS_MODULE.items():
        if _TX_PARTS[era] is _DEFAULT_TX_PARTS[era]:
            register_tx_part_decoders(era, import_module(module).TX_PARTS)


def register_header_decoders() -> None:
    """Install the strict header decoder of every Shelley-based era (NS indices 1 to 6).

    TPraos ``BHeader`` for Shelley to Alonzo, Praos ``Header`` for Babbage and
    Conway (:func:`_header_decoder`), run by the HFC's N2N header codec at the
    era's ``eraProtVerLow`` over the tag-24 contents. Idempotent: an era that
    already has this module's decoder is left alone. Byron's is
    ``consensus.byron.serialisation.register_byron_codecs`` (it needs the
    node's epoch slots). Called by the N2N initiator codecs
    (``node.n2n_apps``, m7.7.12d).

    Haskell: the Shelley-based ``decodeNodeToNode`` of ``Header`` (``Header
    (ShelleyBlock proto era)``: ``unwrapCBORinCBOR decodeShelleyHeader``,
    ``decodeShelleyHeader = eraDecoder @era (... <$> decCBOR)``,
    ouroboros-consensus-cardano ``Shelley/Ledger/Block.hs:347-357`` and
    ``Shelley/Node/Serialisation.hs:206-212``).
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.serialization import cardano_block as cb

    # One lock over check-then-register: the initiator runner forks the
    # chain-sync and block-fetch apps on their own threads and each builds its
    # codecs, so two threads can reach here at once. Haskell's codecs are
    # pure values with no registration, hence no race to mirror. Held masked
    # (``withMVarMasked``, M7.7.12f row 3): with a bare lock, a cancel that
    # landed right after the acquire left it held for good, and every later
    # app on every connection blocked here.
    with _HEADER_REGISTRATION_LOCK.masked():
        for era in SHELLEY_BASED_ERAS:
            index = int(CardanoEra[era.upper()])
            if getattr(cb._HEADER_DECODERS[index], "__vibe_ledger_header__", False):
                continue
            decode = _header_decoder(era)

            def dec(d: Decoder, _ctxt: object, _decode: Callable[[Decoder], Any] = decode) -> Any:
                return _decode(d)

            dec.__vibe_ledger_header__ = True  # type: ignore[attr-defined]
            cb.register_header_decoder(index, dec)


_HEADER_REGISTRATION_LOCK = MaskedLock()


def decoders_registered() -> bool:
    """Whether :func:`register_header_decoders` and :func:`register_block_decoders` have nothing left to do.

    Takes no lock (reads of module dictionaries only), so the N2N codecs can
    skip the registration lock once the node has registered at start
    (M7.7.12f row 3). A ``False`` only sends the caller to the locked,
    idempotent registration.
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, block_tag_of_era
    from vibe.cardano.serialization import cardano_block as cb

    for era in SHELLEY_BASED_ERAS:
        cardano_era = CardanoEra[era.upper()]
        if not getattr(cb._HEADER_DECODERS[int(cardano_era)], "__vibe_ledger_header__", False):
            return False
        if not getattr(
            cb._BLOCK_DECODERS[block_tag_of_era(cardano_era)], "__vibe_ledger_block__", False
        ):
            return False
    return all(_TX_PARTS[era] is not _DEFAULT_TX_PARTS[era] for era in _TX_PARTS_MODULE)


def era_version(era: str) -> Version:
    """The era's ``eraProtVerLow`` (``eraDecoder``'s version)."""
    _check_era(era)
    return ERA_PROT_VER_LOW[era]


def _register_pre_conway_tx_parts() -> None:
    """Shelley to Babbage: each element of a body's segments through the era's own part
    decoders at its ``eraProtVerLow`` (m7.1.15a; Shelley/BlockBody/Internal.hs:254-262,
    Alonzo/BlockBody/Internal.hs:212-224).
    """
    from vibe.cardano.ledger.eras.allegra.tx import ALLEGRA
    from vibe.cardano.ledger.eras.alonzo.tx import ALONZO
    from vibe.cardano.ledger.eras.babbage.tx import BABBAGE
    from vibe.cardano.ledger.eras.mary.tx import MARY
    from vibe.cardano.ledger.eras.shelley.tx import SHELLEY, era_tx_part_decoders

    for rules in (SHELLEY, ALLEGRA, MARY, ALONZO, BABBAGE):
        register_tx_part_decoders(rules.era, era_tx_part_decoders(rules))


_register_pre_conway_tx_parts()
