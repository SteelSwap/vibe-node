"""The node's LocalTxSubmission codec for the Cardano block: ``GenTx`` in, ``HardForkApplyTxErr`` out.

Haskell: the ``cTxSubmissionCodec`` field of
``Ouroboros.Consensus.Network.NodeToClient.defaultCodecs``
(vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/
Ouroboros/Consensus/Network/NodeToClient.hs:183-213): ``codecLocalTxSubmission
enc dec enc dec`` with ``enc = encodeNodeToClient ccfg version`` and ``dec =
decodeNodeToClient ccfg version`` of ``GenTx blk`` and ``ApplyTxErr blk`` at
the block's node-to-client version (``CardanoNodeToClientVersion19`` for
``NodeToClientV_23``).

* ``GenTx``: the hard fork ``NS`` and the tag-24 envelope of each era's
  transaction (SerialiseNodeToClient.hs:358-367; Shelley/Ledger/Mempool.hs:280-290)
  are plan module 1.13's :mod:`vibe.cardano.serialization.gentx` (stubs until
  then; injectable here, for tests). A transaction its
  decoder rejects is a codec failure: the server's run ends, no ``MsgRejectTx``.
* ``ApplyTxErr``: :func:`~vibe.cardano.consensus.hardfork.combinator.serialise_node_to_client.encode_hard_fork_apply_tx_err`
  (``dispatchEncoderErr``, SerialiseNodeToClient.hs:380-388).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.consensus.hardfork.combinator.mempool import HardForkApplyTxErr
from vibe.cardano.consensus.hardfork.combinator.network_version import (
    HardForkNodeToClientVersion,
)
from vibe.cardano.consensus.hardfork.combinator.serialise_node_to_client import (
    decode_hard_fork_apply_tx_err,
    encode_hard_fork_apply_tx_err,
)
from vibe.cardano.network.node_to_client.local_tx_submission.codec import (
    LocalTxSubmissionCodec,
    codec_local_tx_submission,
)
from vibe.cardano.serialization import gentx

# Haskell: Ouroboros.Consensus.Network.NodeToClient (defaultCodecs)

__all__ = ["default_codec_local_tx_submission"]


def default_codec_local_tx_submission(
    version: HardForkNodeToClientVersion,
    *,
    encode_gentx: Callable[[Any], bytes] = gentx.encode_gentx,
    decode_gentx: Callable[[Decoder], Any] = gentx.decode_gentx,
    encode_apply_tx_err: Callable[[Any], bytes] | None = None,
) -> LocalTxSubmissionCodec[Any, HardForkApplyTxErr]:
    """``cTxSubmissionCodec = codecLocalTxSubmission enc dec enc dec`` (NodeToClient.hs:209-213).

    ``version`` is the block's node-to-client version
    (:data:`~vibe.cardano.consensus.hardfork.cardano.node_to_client_versions.CARDANO_NODE_TO_CLIENT_VERSION_19`).
    ``encode_apply_tx_err`` replaces the reject encoder; it defaults to
    ``encodeNodeToClient`` of the ``HardForkApplyTxErr``
    (:func:`~vibe.cardano.consensus.hardfork.combinator.serialise_node_to_client.encode_hard_fork_apply_tx_err`).
    The node passes one that refuses its vibe-only fail-closed error
    (:func:`vibe.cardano.mempool.node_ledger.node_codec_local_tx_submission`).
    """
    if encode_apply_tx_err is None:

        def encode_apply_tx_err(err: Any) -> bytes:
            return encode_hard_fork_apply_tx_err(err, version)

    return codec_local_tx_submission(
        encode_gentx,
        decode_gentx,
        encode_apply_tx_err,
        lambda d: decode_hard_fork_apply_tx_err(d, version),
    )
