"""Tx-submission (v2): wire codec (``codec``) and mempool reader/writer contract (``mempool``).

Haskell: ``Ouroboros.Network.Protocol.TxSubmission2`` and
``Ouroboros.Network.TxSubmission``. This ``__init__`` stays empty so that
importing the contract module does not import the codec (layering rule,
packages/vibe-cardano/CONVENTIONS.md).
"""
