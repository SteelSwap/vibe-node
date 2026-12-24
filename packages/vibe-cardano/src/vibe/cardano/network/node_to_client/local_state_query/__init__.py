"""LocalStateQuery (N2C mini-protocol 7): the protocol type (``type``) and its codec (``codec``).

Haskell: ``Ouroboros.Network.Protocol.LocalStateQuery.{Type,Codec}``
(vendor/ouroboros-network/ouroboros-network/protocols/lib/Ouroboros/Network/
Protocol/LocalStateQuery/) and the node's wrapper
``Cardano.Network.Protocol.LocalStateQuery.Codec``
(vendor/ouroboros-network/cardano-diffusion/protocols/lib/Cardano/Network/
Protocol/LocalStateQuery/Codec.hs). The query and result payloads are
parameters; their codecs are the consensus query layer's (m7.8.6). This
``__init__`` re-exports nothing.
"""
