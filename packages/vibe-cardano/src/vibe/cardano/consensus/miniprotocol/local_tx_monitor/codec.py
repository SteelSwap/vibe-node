"""The node's LocalTxMonitor codec for the Cardano block: ``GenTxId`` in, ``GenTx`` and ``SlotNo`` out.

Haskell: the ``cTxMonitorCodec`` field of
``Ouroboros.Consensus.Network.NodeToClient.defaultCodecs``
(vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/
Ouroboros/Consensus/Network/NodeToClient.hs:224-233, 241-245):
``codecLocalTxMonitor networkVersion enc dec enc dec enc dec`` with ``enc =
encodeNodeToClient ccfg version`` and ``dec = decodeNodeToClient ccfg version``
of ``GenTxId blk``, ``GenTx blk`` and ``SlotNo`` at the block's
node-to-client version (``CardanoNodeToClientVersion19`` for
``NodeToClientV_23``, the only version 11.2.4 offers,
ouroboros-consensus-cardano Ouroboros/Consensus/Cardano/Node.hs:303-317, 346).
The ``codecLocalTxMonitor`` imported there (NodeToClient.hs:48) is
``Cardano.Network.Protocol.LocalTxMonitor.Codec``'s, which ignores the
network version and always uses ``LocalTxMonitor_V2``
(:func:`~vibe.cardano.network.node_to_client.local_tx_monitor.codec.cardano_codec_local_tx_monitor`).

The payloads, all eight eras ``EraNodeToClientEnabled`` at V19:

* ``GenTxId`` (``MsgHasTx``): ``dispatchDecoder`` (SerialiseNodeToClient.hs:369-374),
  per era ``fromEraCBOR @era`` of the hash with its 32-byte guard
  (Shelley/Node/Serialisation.hs:391-396) or ``decodeByronGenTxId``
  (Byron/Node/Serialisation.hs:181-183). These are the instances the N2N
  codec uses at ``CardanoNodeToNodeVersion2`` (Serialisation.hs:228-233,
  Byron :148-150), the same bytes, so the defaults are
  :func:`~vibe.cardano.serialization.gentx.decode_gentxid` /
  ``encode_gentxid`` (Byron's ``[tag, hash]`` included). A txid that does not
  decode is a codec failure: the run ends with no ``MsgReplyHasTx``.
* ``GenTx`` (``MsgReplyNextTx``): SerialiseNodeToClient.hs:362-367; Shelley's
  ``toCBOR`` is ``wrapCBORinCBOR`` of the era's re-encoding
  (Serialisation.hs:384-389), Byron's ``encodeByronGenTx`` (Byron
  Serialisation.hs:177-179); the defaults are
  :func:`~vibe.cardano.serialization.gentx.encode_gentx` /
  ``decode_gentx``, the codecs of the ``GenTx`` the node's mempool holds
  (:mod:`vibe.cardano.mempool.node_ledger`, m7.8.7d).
* ``SlotNo`` (``MsgAcquired``): SerialiseNodeToClient.hs:376-381,
  :func:`~vibe.cardano.consensus.hardfork.combinator.serialise_node_to_client.encode_slot_no`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.consensus.hardfork.combinator.network_version import (
    HardForkNodeToClientVersion,
)
from vibe.cardano.consensus.hardfork.combinator.serialise_node_to_client import (
    decode_slot_no,
    encode_slot_no,
)
from vibe.cardano.network.node_to_client.local_tx_monitor.codec import (
    LocalTxMonitorCodec,
    cardano_codec_local_tx_monitor,
)
from vibe.cardano.network.node_to_client.version import NodeToClientVersion
from vibe.cardano.serialization.gentx import (
    decode_gentx,
    decode_gentxid,
    encode_gentx,
    encode_gentxid,
)

# Haskell: Ouroboros.Consensus.Network.NodeToClient (defaultCodecs)

__all__ = ["default_codec_local_tx_monitor"]


def default_codec_local_tx_monitor(
    version: HardForkNodeToClientVersion,
    network_version: NodeToClientVersion = NodeToClientVersion.NodeToClientV_23,
    *,
    encode_txid: Callable[[Any], bytes] = encode_gentxid,
    decode_txid: Callable[[Decoder], Any] = decode_gentxid,
    encode_tx: Callable[[Any], bytes] = encode_gentx,
    decode_tx: Callable[[Decoder], Any] = decode_gentx,
) -> LocalTxMonitorCodec[Any, Any, int]:
    """``cTxMonitorCodec = codecLocalTxMonitor networkVersion enc dec enc dec enc dec`` (NodeToClient.hs:224-233).

    ``version`` is the block's node-to-client version
    (:data:`~vibe.cardano.consensus.hardfork.cardano.node_to_client_versions.CARDANO_NODE_TO_CLIENT_VERSION_19`);
    ``network_version`` the negotiated one, which the Cardano wrapper ignores.
    The ``GenTx`` payload codecs do not depend on ``version``: at V19
    every era is enabled, so ``dispatchEncoder``/``dispatchDecoder`` are
    ``encodeNS``/``decodeNS`` (module docstring).
    """
    return cardano_codec_local_tx_monitor(
        network_version,
        encode_txid,
        decode_txid,
        encode_tx,
        decode_tx,
        lambda slot: encode_slot_no(slot, version),
        lambda d: decode_slot_no(d, version),
    )
