"""vibe.cardano.consensus.protocol — consensus protocols (``Ouroboros.Consensus.Protocol.*``).

Mirrors ``Ouroboros.Consensus.Protocol.Abstract`` (ouroboros-consensus) and the
Praos modules of ``ouroboros-consensus-protocol``:

* :mod:`~vibe.cardano.consensus.protocol.abstract`: ``ConsensusProtocol``,
  ``ChainOrder``, ``SelectView``, ``ShouldSwitch``;
* :mod:`~vibe.cardano.consensus.protocol.praos`: ``PraosState``, the Praos
  instance of ``ConsensusProtocol``, ``PraosValidationErr`` and the Praos views;
* :mod:`~vibe.cardano.consensus.protocol.praos_common`: ``comparePraos`` and the
  Praos chain order, ``PraosCanBeLeader``, ``MaxMajorProtVer``;
* :mod:`~vibe.cardano.consensus.protocol.leader`: ``checkIsLeader`` and
  ``checkLeaderNatValue`` (exact ``FixedPoint`` arithmetic);
* :mod:`~vibe.cardano.consensus.protocol.hotkey`: ``HotKey`` and ``KESInfo``.

This ``__init__`` re-exports nothing (contract-layering guard, rework plan §2.2).
"""
