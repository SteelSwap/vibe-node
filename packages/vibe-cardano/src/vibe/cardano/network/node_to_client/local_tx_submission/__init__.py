"""LocalTxSubmission (N2C mini-protocol 6): the protocol type (``type``) and its codec (``codec``).

Haskell: ``Ouroboros.Network.Protocol.LocalTxSubmission.{Type,Codec}``
(vendor/ouroboros-network/ouroboros-network/protocols/lib/Ouroboros/Network/
Protocol/LocalTxSubmission/). The codec is parametric in the transaction and
rejection payloads, exactly as Haskell's; consensus instantiates them with
``GenTx``/``ApplyTxErr`` (``defaultCodecs``). This ``__init__`` re-exports
nothing.
"""
