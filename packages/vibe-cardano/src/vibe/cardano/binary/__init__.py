"""vibe.cardano.binary: the cardano-ledger-binary layer (M7 rework, system m7.1).

Mirrors the Haskell package ``cardano-ledger-binary``
(vendor/cardano-ledger/libs/cardano-ledger-binary) plus ``Cardano.Ledger.MemoBytes``
from cardano-ledger-core. Contract modules:

* ``decoding``: ``Cardano.Ledger.Binary.Decoding`` (``Version``, ``Decoder``,
  ``decode_full*``, the ``DecoderError`` hierarchy);
* ``memo_bytes``: ``Cardano.Ledger.MemoBytes`` (``MemoBytes``, ``Memoized``,
  ``SafeHash``).

This ``__init__`` re-exports nothing: import from the submodules (contract
layering, rework plan §2.2).
"""
