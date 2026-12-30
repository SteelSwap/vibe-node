"""Per-era configs of the hard fork block: complete the partial configs, ``distribTopLevelConfig``.

Haskell: ``Ouroboros.Consensus.HardFork.Combinator.Basics``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/HardFork/Combinator/Basics.hs): ``completeLedgerConfig'``
(:217-225), ``completeConsensusConfig'`` (:238-246) and
``distribTopLevelConfig`` (:270-307); the ``HasPartialConsensusConfig`` and
``HasPartialLedgerConfig`` classes are ``HardFork/Combinator/PartialConfig.hs``
(:37-106), with the Praos instance in ouroboros-consensus-cardano
``Shelley/ShelleyHFC.hs:258-263``, the Shelley ledger instance in
``Shelley/Ledger/Ledger.hs:238-251`` and the Byron ledger instance in
``Byron/ByronHFC.hs:269-278``.

Inside the HFC every era keeps a *partial* config: the Praos eras hold
``PraosParams`` (a ``PraosConfig`` without its ``EpochInfo``), the
Shelley-based eras a ``ShelleyPartialLedgerConfig`` whose ``Globals`` carry
``dummyEpochInfo``. ``distribTopLevelConfig`` completes them with the
``EpochInfo`` of the moment, the one the ledger view or ledger state implies.

Implementation module (plan module 3.8b, ``m7.3.8b-envelope-checks``): the
first consumer is the hard fork block's ``additionalEnvelopeChecks``
(``combinator/ledger.py``). TPraos (Shelley to Alonzo) has no
``PartialConsensusConfig`` in vibe yet (plan module 3.18, DEFER-LOW).
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from vibe.cardano.consensus.hardfork.history.epoch_info import EpochInfo
from vibe.cardano.consensus.ledger.extended import TopLevelConfig

__all__ = [
    "complete_consensus_config",
    "complete_ledger_config",
    "distrib_top_level_config",
]


def complete_consensus_config(partial: Any, ei: EpochInfo) -> Any:
    """``completeConsensusConfig'``: an era's consensus config with the HFC's ``EpochInfo``.

    Praos: ``completeConsensusConfig _ praosEpochInfo praosParams =
    PraosConfig{..}`` (ShelleyHFC.hs:258-263); TPraos:
    ``completeConsensusConfig _ tpraosEpochInfo tpraosParams = TPraosConfig{..}``
    (ShelleyHFC.hs:265-270, m7.8.8b). Any other protocol uses the
    class default, ``PartialConsensusConfig p = ConsensusConfig p`` and
    ``completeConsensusConfig _ _ = id`` (PartialConfig.hs:37-61; Byron's
    ``PBft``, ByronHFC.hs:260).

    Haskell: ``completeConsensusConfig'`` (Basics.hs:238-246).
    """
    from vibe.cardano.consensus.protocol.praos import PraosConfig, PraosParams
    from vibe.cardano.consensus.protocol.tpraos import TPraosConfig, TPraosParams

    if isinstance(partial, PraosParams):
        return PraosConfig(praos_params=partial, praos_epoch_info=ei)
    if isinstance(partial, TPraosParams):
        return TPraosConfig(tpraos_params=partial, tpraos_epoch_info=ei)
    return partial


def complete_ledger_config(partial: Any, ei: EpochInfo) -> Any:
    """``completeLedgerConfig'``: an era's ledger config with the HFC's ``EpochInfo``.

    Shelley-based: the cached ``ShelleyLedgerConfig`` with ``SL.epochInfo``
    of its ``Globals`` replaced (Ledger.hs:238-251). Haskell hoists the
    ``EpochInfo`` from ``Except PastHorizonException`` into ``Either Text``
    (``withExceptT (T.pack . show)``); vibe's ``EpochInfo`` raises
    ``PastHorizonException`` either way, so the hoist has no Python
    counterpart. Byron: ``byronLedgerConfig`` (ByronHFC.hs:269-278). Any
    other block uses the class default, ``completeLedgerConfig _ _ = id``
    (PartialConfig.hs:79-106).

    Haskell: ``completeLedgerConfig'`` (Basics.hs:217-225).
    """
    from vibe.cardano.consensus.byron.ledger import ByronPartialLedgerConfig
    from vibe.cardano.consensus.shelley.ledger import ShelleyPartialLedgerConfig

    if isinstance(partial, ShelleyPartialLedgerConfig):
        cfg = partial.shelley_ledger_config
        return replace(
            cfg, shelley_ledger_globals=replace(cfg.shelley_ledger_globals, epoch_info=ei)
        )
    if isinstance(partial, ByronPartialLedgerConfig):
        return partial.byron_ledger_config
    return partial


def _era(per_era: Any, i: int) -> Any:
    """Item ``i`` of a per-era tuple; ``None`` (no per-era configs recorded) stays ``None``."""
    return None if per_era is None else per_era[i]


def distrib_top_level_config(ei: EpochInfo, tlc: TopLevelConfig) -> tuple[TopLevelConfig, ...]:
    """``distribTopLevelConfig``: one ``TopLevelConfig`` per era of the hard fork block.

    Each era gets its completed consensus and ledger configs
    (:func:`complete_consensus_config`, :func:`complete_ledger_config`), its
    own block, codec and storage configs, and an **empty** checkpoints map:
    checkpoints are only read by ``validateEnvelope``, from the hard fork
    block's own ``TopLevelConfig`` (Basics.hs:282-287). ``tlc.protocol`` is a
    ``HardForkConsensusConfig`` and ``tlc.ledger`` a ``HardForkLedgerConfig``;
    ``tlc.block``, ``tlc.codec`` and ``tlc.storage`` are per-era tuples in era
    order, or ``None`` when no era's config is recorded.

    Haskell: ``distribTopLevelConfig`` (Basics.hs:270-307).
    """
    consensus = tlc.protocol.per_era
    ledger = tlc.ledger.per_era
    if len(consensus) != len(ledger):
        raise ValueError(
            f"distribTopLevelConfig: {len(consensus)} consensus configs, {len(ledger)} ledger configs"
        )
    return tuple(
        TopLevelConfig(
            protocol=complete_consensus_config(consensus[i], ei),
            ledger=complete_ledger_config(ledger[i], ei),
            block=_era(tlc.block, i),
            codec=_era(tlc.codec, i),
            storage=_era(tlc.storage, i),
            checkpoints={},
        )
        for i in range(len(consensus))
    )
