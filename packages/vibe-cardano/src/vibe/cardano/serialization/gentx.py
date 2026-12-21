"""Mempool transactions on the wire: the contract for Shelley-family ``GenTx`` / ``GenTxId``.

A Shelley-based ``GenTx`` is the ledger transaction plus its TxId. On the
wire it is the transaction wrapped in CBOR-in-CBOR (tag 24), decoded at the
era's ``eraProtVerLow``; the TxId is recomputed from the decoded body's
original bytes, never sent. Across the hard-fork combinator each value is an
``NS`` (see ``vibe.cardano.serialization.ns``). Module m7.1.13 (gentx-codecs) fills
the stubs.

Haskell counterparts (11.2.4 pins, ``M`` =
vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Mempool.hs,
``S`` =
vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Node/Serialisation.hs).

The ledger transaction is typed ``object`` here: per era it is that era's
``Tx`` contract (``vibe.cardano.ledger.eras.conway.tx.ConwayTx`` for Conway).
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.ledger.core.tx_in import TxId

__haskell_api__ = "Ouroboros.Consensus.Shelley.Ledger.Mempool"


@dataclass(frozen=True, slots=True)
class GenTx:
    """A transaction as the mempool and tx-submission carry it.

    Haskell: ``data instance GenTx (ShelleyBlock proto era) = ShelleyTx !SL.TxId
    !(Tx TopTx era)`` (M:135); built by ``mkShelleyTx tx = ShelleyTx (txIdTx tx) tx``
    (M:228-230). Wrapped in the hard-fork ``NS`` with ``era_index``.

    Attributes:
        era_index: The ``NS`` index (1 = Shelley ... 6 = Conway).
        tx_id: The TxId of ``tx``'s body.
        tx: The ledger transaction (that era's ``Tx`` contract).
    """

    era_index: int
    tx_id: TxId
    tx: object


@dataclass(frozen=True, slots=True)
class GenTxId:
    """Haskell: ``newtype instance TxId (GenTx (ShelleyBlock proto era)) = ShelleyTxId
    SL.TxId`` (M:241), wrapped in the hard-fork ``NS``.
    """

    era_index: int
    tx_id: TxId


def gentx_id(tx: GenTx) -> GenTxId:
    """Haskell: ``txId (ShelleyTx i _) = ShelleyTxId i`` (M:256)."""
    raise NotImplementedError("m7.1.13 gentx-codecs")


def encode_gentx(tx: GenTx) -> bytes:
    """``NS`` of ``tag24(original tx bytes)``.

    Haskell: ``toCBOR (ShelleyTx _txid tx) = wrapCBORinCBOR toCBOR tx`` (M:280-283),
    used for both N2N (S:222-226) and N2C (S:385-389); the hard-fork layer adds
    the ``NS`` (``dispatchEncoder``).
    """
    raise NotImplementedError("m7.1.13 gentx-codecs")


def decode_gentx(d: Decoder) -> GenTx:
    """Decode ``NS`` of ``tag24(tx bytes)``, the inner bytes at ``eraProtVerLow``.

    The inner decode must consume the whole byte string (``decodeFullAnnotator``
    semantics of ``unwrapCBORinCBOR``).

    Haskell: ``fromCBOR`` for ``GenTx (ShelleyBlock proto era)`` (M:285-290);
    ``unwrapCBORinCBOR``
    (vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/Block.hs:465-467).
    """
    raise NotImplementedError("m7.1.13 gentx-codecs")


def encode_gentxid(txid: GenTxId) -> bytes:
    """Haskell: ``encodeNodeToNode _ _ = toEraCBOR @era`` (S:229-233; N2C S:392-396)."""
    raise NotImplementedError("m7.1.13 gentx-codecs")


def decode_gentxid(d: Decoder) -> GenTxId:
    """Haskell: ``decodeNodeToNode _ _ = fromEraCBOR @era`` (S:229-233; N2C S:392-396)."""
    raise NotImplementedError("m7.1.13 gentx-codecs")
