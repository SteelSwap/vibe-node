"""``protocolInfoCardano``: the Cardano ``TopLevelConfig`` and the genesis ``ExtLedgerState``.

Haskell:

* ``Ouroboros.Consensus.Node.ProtocolInfo`` — ``ProtocolInfo { pInfoConfig,
  pInfoInitLedger }``
  (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
  Ouroboros/Consensus/Node/ProtocolInfo.hs:35-40);
* ``Ouroboros.Consensus.Cardano.Node``
  (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/
  ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs) —
  ``protocolInfoCardano`` (:495-1052), its ``shape`` and ``ledgerConfig``
  (:793-822), ``mkPartialLedgerConfigShelley`` (:1077-1092),
  ``partialLedgerConfigForLastKnownEra`` (:1099-1106),
  ``seedInitialStakeSnapshots`` (:398-411).

The initial ledger state is the Byron genesis state at era 0, and the
initial ``HeaderState`` is ``genesisHeaderState`` of the initial
``HardForkChainDepState``; Shelley-and-later initial states come from
crossing the boundaries (``extendToSlot``, ``TestXHardForkAtEpoch 0``
skips Byron as on devnets).

Contract module (rework plan §2.2, S3b row). Implementation: plan module 3.16
(m7.3.16-cardano-initial-state); :func:`cardano_ledger_config` (the
``HardForkLedgerConfig`` half of ``protocolInfoCardano``) by plan module 3.12
(m7.3.12-hfc-telescope), which needs it for the summary.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    ERA_PROT_VER_LOW,
    CardanoProtocolParams,
    TriggerHardFork,
    TriggerHardForkNotDuringThisExecution,
    to_trigger_hard_fork,
)
from vibe.cardano.consensus.hardfork.combinator.state import HardForkLedgerConfig
from vibe.cardano.consensus.hardfork.history.summary import Shape
from vibe.cardano.consensus.ledger.extended import (
    DEFAULT_PERAS_STATE,
    ExtLedgerState,
    TopLevelConfig,
)
from vibe.cardano.ledger.eras.shelley.ledger_state import NewEpochState
from vibe.cardano.storage.fs.api import HasFS

__haskell_api__ = "Ouroboros.Consensus.Cardano.Node"

__all__ = [
    "ProtocolInfo",
    "cardano_block_config",
    "cardano_consensus_config",
    "cardano_ledger_config",
    "cardano_top_level_config",
    "init_byron_ext_ledger_state",
    "initial_leios_max_key_age",
    "inject_initial_ext_ledger_state",
    "mk_init_ext_ledger_state_cardano",
    "protocol_info_cardano",
    "seed_initial_stake_snapshots",
]


@dataclass(frozen=True, slots=True)
class ProtocolInfo:
    """Data required to run the protocol: the static config and the genesis ledger state.

    Haskell: ``ProtocolInfo { pInfoConfig :: TopLevelConfig b, pInfoInitLedger
    :: ExtLedgerState b ValuesMK }`` (Node/ProtocolInfo.hs:35-40).
    """

    pinfo_config: TopLevelConfig
    pinfo_init_ledger: ExtLedgerState[Any]


def cardano_ledger_config(params: CardanoProtocolParams) -> HardForkLedgerConfig:
    """The Cardano ``HardForkLedgerConfig``: the eight-era ``Shape`` and the partial configs.

    ``shape``: ``byronEraParams`` of the Byron genesis, then ``shelleyEraParams``
    of the Shelley genesis for Shelley..Dijkstra. ``per_era``: Byron's config
    with the trigger into Shelley; each Shelley-based era's
    ``mkPartialLedgerConfigShelley`` with its transition config and the trigger
    *into the next era* (``toTriggerHardFork``); Dijkstra, the last known era,
    with ``TriggerHardForkNotDuringThisExecution``
    (``partialLedgerConfigForLastKnownEra``). The ledger configs carry
    ``dummyEpochInfo`` (``completeLedgerConfig`` replaces it).

    vibe's transition config chain stops at Conway (no Dijkstra genesis), so
    Dijkstra's partial config reads the Conway link's Shelley genesis and has
    no translation context; nothing reads it (Dijkstra is ``UnsupportedEra``).

    Haskell: ``shape`` and ``ledgerConfig`` of ``protocolInfoCardano`` (Node.hs:654-822,
    :1077-1106), over the ``transitionConfigShelley`` to ``transitionConfigDijkstra`` chain
    (Node.hs:577-583).
    """
    from vibe.cardano.consensus.byron.ledger import ByronPartialLedgerConfig, byron_era_params
    from vibe.cardano.consensus.hardfork.history.epoch_info import dummy_epoch_info
    from vibe.cardano.consensus.shelley.ledger import (
        ShelleyPartialLedgerConfig,
        mk_shelley_ledger_config,
        shelley_era_params,
    )

    byron = params.byron_protocol_params.byron_genesis
    triggers = params.cardano_hard_fork_triggers
    tc_conway = params.cardano_ledger_transition_config
    tc_babbage = tc_conway.ctc_babbage_transition_config
    tc_alonzo = tc_babbage.btc_alonzo_transition_config
    tc_mary = tc_alonzo.atc_mary_transition_config
    tc_allegra = tc_mary.mtc_allegra_transition_config
    tc_shelley = tc_allegra.atc_shelley_transition_config
    genesis = tc_conway.shelley_genesis
    epoch_info = dummy_epoch_info()

    def trig(name: str) -> TriggerHardFork:
        return to_trigger_hard_fork(ERA_PROT_VER_LOW[name], getattr(triggers, name))

    # (era index, transition config, TranslationContext era, trigger out of the era)
    shelley_based = (
        (1, tc_shelley, None, trig("allegra")),
        (2, tc_allegra, None, trig("mary")),
        (3, tc_mary, None, trig("alonzo")),
        (4, tc_alonzo, tc_alonzo.atc_alonzo_genesis, trig("babbage")),
        (5, tc_babbage, None, trig("conway")),
        (6, tc_conway, tc_conway.ctc_conway_genesis, trig("dijkstra")),
        (7, tc_conway, None, TriggerHardForkNotDuringThisExecution()),
    )
    per_era: list[object] = [ByronPartialLedgerConfig(byron, trig("shelley"))]
    for era, tc, context, trigger in shelley_based:
        per_era.append(
            ShelleyPartialLedgerConfig(
                era, mk_shelley_ledger_config(tc.shelley_genesis, context, epoch_info), trigger
            )
        )
    shape = Shape(
        (byron_era_params(byron), *(shelley_era_params(genesis, era) for era in range(1, 8)))
    )
    return HardForkLedgerConfig(shape=shape, per_era=tuple(per_era))


# ---------------------------------------------------------------------------
# The TopLevelConfig
# ---------------------------------------------------------------------------


def _security_param(params: CardanoProtocolParams) -> int:
    """``k = assert (kByron == kShelley) kByron``; the assertion is compiled out of release
    builds, so Byron's ``k`` is used.

    Haskell: the ``where`` clause of ``protocolInfoCardano`` (Node.hs:517-791, its lines
    790-791).
    """
    return params.byron_protocol_params.byron_genesis.k


def cardano_consensus_config(params: CardanoProtocolParams) -> Any:
    """The ``HardForkConsensusConfig``: ``k``, the shape and each era's partial consensus config.

    The Praos eras (Babbage, Conway, Dijkstra) carry their ``PraosParams``
    (:func:`vibe.cardano.consensus.protocol.praos.mk_praos_params`; Babbage with
    the 3k/f window, ``partialConsensusConfigBabbage``). Byron's ``PBftConfig``
    and the TPraos eras' ``TPraosParams`` are not ported here: Byron is
    DEFER-LOW (M7.4.27) and the TPraos params are plan module 3.18's, so those
    entries are ``None``. The genesis ``ChainDepState`` does not read them:
    :func:`mk_init_ext_ledger_state_cardano` aligns it with
    ``shelleyBasedInitialNonce``, which is ``tpraosInitialNonce``
    (``mkTPraosParams``, shelley/Ouroboros/Consensus/Shelley/Node/TPraos.hs).

    Haskell: ``topLevelConfigProtocol`` of ``cfg`` (Node.hs:824-843),
    ``praosParams`` (:627-641), ``partialConsensusConfigBabbage`` (:731-741).
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import DIJKSTRA_ERA_INDEX
    from vibe.cardano.consensus.hardfork.cardano.protocol_params import max_major_prot_ver
    from vibe.cardano.consensus.hardfork.combinator.protocol import HardForkConsensusConfig
    from vibe.cardano.consensus.protocol.praos import mk_praos_params
    from vibe.cardano.consensus.protocol.praos_common import MaxMajorProtVer
    from vibe.cardano.ledger.core.base_types import mk_active_slot_coeff

    sg = params.cardano_ledger_transition_config.shelley_genesis
    ledger = cardano_ledger_config(params)

    def praos(era: int) -> Any:
        return mk_praos_params(
            era,
            slots_per_kes_period=sg.sg_slots_per_kes_period,
            active_slots_coeff=mk_active_slot_coeff(sg.sg_active_slots_coeff),
            security_param=sg.sg_security_param,
            max_kes_evolutions=sg.sg_max_kes_evolutions,
            max_major_pv=MaxMajorProtVer(max_major_prot_ver(params)),
        )

    per_era = (
        None,  # Byron PBftConfig (M7.4.27)
        None,  # Shelley..Alonzo TPraosParams (M7.3.18)
        None,
        None,
        None,
        praos(CardanoEra.BABBAGE),
        praos(CardanoEra.CONWAY),
        praos(DIJKSTRA_ERA_INDEX),
    )
    return HardForkConsensusConfig(_security_param(params), ledger.shape, per_era)


def cardano_block_config(params: CardanoProtocolParams) -> tuple[Any, ...]:
    """``CardanoBlockConfig``: the eight eras' block configs, Byron's first.

    Byron's is the genesis ``startTime`` and protocol magic
    (:class:`~vibe.cardano.consensus.config.supports_node.ByronBlockConfig`,
    the two fields of ``mkByronConfig``'s ``ByronConfig`` that vibe reads).
    Each Shelley-based era's is ``mkShelleyBlockConfig cardanoProtocolVersion
    genesisShelley (shelleyBlockIssuerVKey <$> credssShelleyBased)``, the
    issuer keys being the cold keys of the node's leader credentials (none on
    a node that does not forge). ``getSystemStart`` of the tuple is Byron's
    (``getSameConfigValue``).

    Haskell: ``CardanoBlockConfig`` (Cardano/Block.hs:1184-1196), as ``cfg``
    of ``protocolInfoCardano`` fills it (Cardano/Node.hs:824-875).

    Haskell: ``blockConfigShelley`` (Cardano/Node.hs:645-650); the later
    eras' configs are built the same way.
    """
    from vibe.cardano.consensus.config.supports_node import (
        byron_block_config,
        mk_shelley_block_config,
    )
    from vibe.cardano.consensus.hardfork.cardano.eras import DIJKSTRA_ERA_INDEX
    from vibe.cardano.ledger.core.keys import hash_key

    byron = params.byron_protocol_params.byron_genesis
    genesis = params.cardano_ledger_transition_config.shelley_genesis
    cold_keys = [
        c.can_be_leader.praos_can_be_leader_cold_ver_key
        for c in params.shelley_based_protocol_params.shelley_based_leader_credentials
    ]
    issuers = {bytes(hash_key(vk)): bytes(vk) for vk in cold_keys}
    return (
        byron_block_config(byron.start_time, byron.protocol_magic),
        *(
            mk_shelley_block_config(
                params.cardano_protocol_version,
                genesis,
                issuers,
                is_before_conway=era < CardanoEra.CONWAY,
            )
            for era in range(CardanoEra.SHELLEY, DIJKSTRA_ERA_INDEX + 1)
        ),
    )


def cardano_top_level_config(params: CardanoProtocolParams) -> TopLevelConfig:
    """``cfg`` of ``protocolInfoCardano``: consensus, ledger, block config, checkpoints.

    The codec and storage configs of ``cfg`` (Node.hs:824-877) are not built:
    vibe's block decoding (3.8c) and storage take their parameters directly,
    so those fields are ``None``. The block config (:func:`cardano_block_config`)
    is what the system start and network magic are read from, for
    LocalStateQuery and for the node's blockchain time.

    Haskell: ``cfg`` (Cardano/Node.hs:824-875).
    """
    return TopLevelConfig(
        protocol=cardano_consensus_config(params),
        ledger=cardano_ledger_config(params),
        block=cardano_block_config(params),
        codec=None,
        storage=None,
        checkpoints=params.cardano_checkpoints,
    )


# ---------------------------------------------------------------------------
# The genesis ExtLedgerState
# ---------------------------------------------------------------------------


def init_byron_ext_ledger_state(byron_params: Any) -> ExtLedgerState[Any]:
    """``pInfoInitLedger`` of ``protocolInfoByron``: the Byron genesis ``ExtLedgerState``.

    ``initByronLedgerState genesisConfig Nothing``: tip ``Origin``,
    ``initialChainValidationState`` (last slot 0, previous hash the genesis
    hash, the UTxO ``genesisUtxo``, an update state with no proposal); the
    header state ``genesisHeaderState
    S.empty`` (an empty PBFT window); ``initPerasState`` at ``Origin`` is the
    ``NoPerasEnabled`` resolver (``initPerasEpochContextResolver``,
    Peras/Context.hs:686-697), which is
    :data:`DEFAULT_PERAS_STATE`.

    Haskell: ``protocolInfoByron`` (byron/Ouroboros/Consensus/Byron/Node.hs:216-252),
    ``initByronLedgerState`` (byron/Ouroboros/Consensus/Byron/Ledger/Ledger.hs:131-153),
    ``initialChainValidationState`` (cardano-ledger Byron
    ``Cardano.Chain.Block.Validation``), ``genesisUtxo``
    (:mod:`vibe.cardano.ledger.eras.byron.chain.genesis_utxo`).
    """
    from vibe.cardano.consensus.byron.ledger import ByronLedgerState
    from vibe.cardano.consensus.header_validation import genesis_header_state
    from vibe.cardano.consensus.protocol.pbft_state import empty_pbft_state
    from vibe.cardano.ledger.eras.byron.chain.genesis_utxo import genesis_utxo

    ledger = ByronLedgerState(
        byron_ledger_tip_block_no=None,
        cvs_last_slot=0,
        cvs_previous_hash=None,
        cvs_utxo=genesis_utxo(byron_params.byron_genesis.document),
        protocol_updates=(),
    )
    return ExtLedgerState(ledger, genesis_header_state(empty_pbft_state()), DEFAULT_PERAS_STATE)


def inject_initial_ext_ledger_state(
    ledger_cfg: HardForkLedgerConfig,
    chain_dep_translations: Any,
    ext0: ExtLedgerState[Any],
) -> ExtLedgerState[Any]:
    """``injectInitialExtLedgerState``: the first era's genesis state, moved to slot 0.

    The first era's ledger state becomes a one-era telescope and is extended to
    slot 0 (``extendToSlot``), crossing every era whose transition is at epoch
    0 (``TestXHardForkAtEpoch 0``). The ``ChainDepState`` is aligned with the
    ledger telescope (``State.align`` with ``translateChainDepState``), the
    header state is ``genesisHeaderState`` of it, and the Peras resolver is
    ``initPerasEpochContextResolver`` at ``Origin`` (``NoPerasEnabled``); the
    latest certificate round is the first era's.

    ``applyDiffs st st'`` folds the translation's table diffs (the Byron UTxO
    becoming Shelley insertions) into the first era's values, which are
    empty (Byron has no tables): the values are the diffs' insertions, the
    tables the Byron/Shelley translation returns. ``chain_dep_translations`` is
    ``translateChainDepState hardForkEraTranslation`` with the consensus configs
    (``InPairs.requiringBoth``).

    Haskell: ``injectInitialExtLedgerState``
    (ouroboros-consensus Ouroboros/Consensus/HardFork/Combinator/Embed/Nary.hs:290-360).
    """
    from dataclasses import replace

    from vibe.cardano.consensus.hardfork.combinator.protocol import align
    from vibe.cardano.consensus.hardfork.combinator.state import (
        Current,
        HardForkState,
        extend_to_slot,
    )
    from vibe.cardano.consensus.hardfork.history.summary import INIT_BOUND
    from vibe.cardano.consensus.header_validation import genesis_header_state

    st = HardForkState((), Current(INIT_BOUND, ext0.ledger_state))
    target = extend_to_slot(ledger_cfg, 0, st)
    first_cds = HardForkState((), Current(INIT_BOUND, ext0.header_state.header_state_chain_dep))
    target_cds = align(chain_dep_translations, target, first_cds)
    peras = replace(
        DEFAULT_PERAS_STATE,
        latest_peras_cert_on_chain_round=ext0.peras_state.latest_peras_cert_on_chain_round,
    )
    return ExtLedgerState(target, genesis_header_state(target_cds), peras)


_SHELLEY_BASED_TRIGGER_NAMES = ("shelley", "allegra", "mary", "alonzo", "babbage", "conway")
"""The ``CardanoHardForkTriggers`` field of each Shelley-based era (``perEraTriggers``)."""


def _per_era_trigger(params: CardanoProtocolParams, era: int) -> TriggerHardFork:
    """``perEraTriggers``: the trigger *into* Shelley-based era ``era`` (Node.hs:918-927)."""
    name = _SHELLEY_BASED_TRIGGER_NAMES[era - 1]
    return to_trigger_hard_fork(
        ERA_PROT_VER_LOW[name], getattr(params.cardano_hard_fork_triggers, name)
    )


def _per_era_transition_config(params: CardanoProtocolParams, era: int) -> Any:
    """``shelleyTcfgs``: Shelley-based era ``era``'s ``TransitionConfig`` (Node.hs:946-955)."""
    tc = params.cardano_ledger_transition_config
    chain = [tc]
    chain.append(tc.ctc_babbage_transition_config)
    chain.append(chain[-1].btc_alonzo_transition_config)
    chain.append(chain[-1].atc_mary_transition_config)
    chain.append(chain[-1].mtc_allegra_transition_config)
    chain.append(chain[-1].atc_shelley_transition_config)
    # chain = [Conway, Babbage, Alonzo, Mary, Allegra, Shelley]
    return chain[CardanoEra.CONWAY - era]


def initial_leios_max_key_age(genesis: Any) -> int:
    """``initialLeiosMaxKeyAge``: ``maxKeyAgeEpochs`` of the genesis ``Globals`` at epoch 0.

    ``ceiling (maxKESEvo * slotsPerKESPeriod % slotsPerEpoch) + 2`` with the
    ``Globals`` of ``mkShelleyGlobals genesisShelley (fixedEpochInfo
    (sgEpochLength) ...)``: ``maxKESEvo = sgMaxKESEvolutions``,
    ``slotsPerKESPeriod = sgSlotsPerKESPeriod`` and every epoch
    ``sgEpochLength`` slots long.

    Haskell: ``initialLeiosMaxKeyAge`` (Node.hs:554-566); ``maxKeyAgeEpochs``
    (cardano-ledger eras/dijkstra/impl/src/Cardano/Ledger/Dijkstra/Rules/Snap.hs:137-146).
    """
    num = genesis.sg_max_kes_evolutions * genesis.sg_slots_per_kes_period
    return -(-num // genesis.sg_epoch_length) + 2


def seed_initial_stake_snapshots(
    max_key_age: int, trigger: TriggerHardFork, nes: NewEpochState
) -> NewEpochState:
    """Warm the stake snapshots when a test network forks into the era at epoch 0 or 1.

    ``ssStakeMark`` is already the genesis staking (the injection's
    ``resetStakeDistribution``). A fork at epoch 0 sets ``set`` then ``go``
    from it (``seedGo . seedSet``), a fork at epoch 1 only ``set``; any other
    trigger (``AtVersion`` on real networks, a later epoch) leaves ``nes``
    unchanged. The rotations are the SNAP rule's ``mkSetSnapShot`` (with
    ``max_key_age``, :func:`initial_leios_max_key_age`) and ``mkGoSnapShot``.

    Haskell: ``seedInitialStakeSnapshots`` (Node.hs:378-411).
    """
    from dataclasses import replace

    from vibe.cardano.consensus.hardfork.cardano.protocol_params import TriggerHardForkAtEpoch
    from vibe.cardano.ledger.core.state.snapshots import mk_go_snap_shot, mk_set_snap_shot

    if not isinstance(trigger, TriggerHardForkAtEpoch) or trigger.epoch not in (0, 1):
        return nes
    ss = nes.nes_es.es_snapshots
    ss = replace(ss, ss_stake_set=mk_set_snap_shot(ss.ss_stake_mark, max_key_age))
    if trigger.epoch == 0:
        ss = replace(ss, ss_stake_go=mk_go_snap_shot(ss.ss_stake_set))
    return replace(nes, nes_es=replace(nes.nes_es, es_snapshots=ss))


def _inject_into_test_state(has_fs: HasFS, era: int, tc: Any, nes: NewEpochState) -> NewEpochState:
    """``L.injectIntoTestState hasFS tcfg``, the era's ``EraTransition`` method.

    Conway: ``conwayInjectIntoTestState`` (plan module 4.18). Shelley to
    Babbage: ``shelleyRegisterInitialFundsThenStaking`` (Alonzo and Babbage
    after ``alonzoInjectCostModels``),
    :func:`vibe.cardano.ledger.eras.shelley.pre_conway_transition.inject_into_test_state`.
    """
    if era == CardanoEra.CONWAY:
        from vibe.cardano.ledger.eras.conway.transition import inject_into_test_state

        return inject_into_test_state(has_fs, tc, nes)
    from vibe.cardano.ledger.eras.shelley.pre_conway_transition import (
        inject_into_test_state as pre_conway,
    )

    return pre_conway(era, has_fs, tc, nes)


def mk_init_ext_ledger_state_cardano(
    has_fs: HasFS, params: CardanoProtocolParams, cfg: TopLevelConfig
) -> ExtLedgerState[Any]:
    """``mkInitExtLedgerStateCardano``: the genesis ``ExtLedgerState`` of the Cardano block.

    The Byron genesis state (:func:`init_byron_ext_ledger_state`) is moved to
    slot 0 (:func:`inject_initial_ext_ledger_state`). Then the *current* era of
    the telescope only (``hap perEraInjections``) gets the genesis test data:
    nothing in Byron (``fn (Comp . pure)``); in a Shelley-based era
    ``shelleyInjection``: the tables are stowed, the era's
    ``injectIntoTestState`` runs on the ``NewEpochState`` (initial funds,
    pools, stake credentials; in Conway DReps and delegations too), the stake
    snapshots are seeded (:func:`seed_initial_stake_snapshots` with the era's
    own trigger) and the tables are unstowed (the UTxO becomes the
    ``ValuesMK`` table). The Peras state is ``initPerasState`` at ``Origin``.

    Haskell: ``mkInitExtLedgerStateCardano``, ``perEraInjections``,
    ``shelleyInjection`` (Node.hs:880-960).
    """
    from dataclasses import replace

    from vibe.cardano.consensus.hardfork.cardano.can_hard_fork import (
        cardano_chain_dep_state_translations,
    )
    from vibe.cardano.consensus.hardfork.combinator.state import Current, HardForkState
    from vibe.cardano.consensus.ledger.tables import stow_ledger_tables, unstow_ledger_tables

    nonce = params.shelley_based_protocol_params.shelley_based_initial_nonce
    ext0 = init_byron_ext_ledger_state(params.byron_protocol_params)
    ext = inject_initial_ext_ledger_state(
        cfg.ledger, cardano_chain_dep_state_translations(nonce), ext0
    )
    hfs = ext.ledger_state
    era = len(hfs.past)
    if era == CardanoEra.BYRON:
        return ext
    st = hfs.current.current_state
    tc = _per_era_transition_config(params, era)
    stowed = st.shelley_ledger_state
    if st.shelley_ledger_tables is not None:
        stowed = stow_ledger_tables(stowed, st.shelley_ledger_tables)
    nes = _inject_into_test_state(has_fs, era, tc, stowed)
    # ``initialLeiosMaxKeyAge`` is a lazy binding: only a Leios committee selection
    # of non-zero size reads it (``selectLeiosCommittee``, LeiosCommittee.hs:67), and
    # no era before Dijkstra has one. It divides by the epoch length, which 11.2.4
    # lets be 0 until the HFC's time arithmetic forces it (``divide by zero`` after
    # the database opens, the start-up goldens ``shelley_epoch_length_zero``).
    mark = nes.nes_es.es_snapshots.ss_stake_mark
    max_key_age = (
        initial_leios_max_key_age(params.cardano_ledger_transition_config.shelley_genesis)
        if mark.ms_leios_committee_size != 0
        else 0
    )
    nes = seed_initial_stake_snapshots(max_key_age, _per_era_trigger(params, era), nes)
    nes_empty, tables = unstow_ledger_tables(nes)
    st2 = replace(st, shelley_ledger_state=nes_empty, shelley_ledger_tables=tables)
    ledger_state = HardForkState(hfs.past, Current(hfs.current.current_start, st2))
    return replace(ext, ledger_state=ledger_state, peras_state=DEFAULT_PERAS_STATE)


def protocol_info_cardano(has_fs: HasFS, params: CardanoProtocolParams) -> ProtocolInfo:
    """``protocolInfoCardano``: the Cardano ``ProtocolInfo`` (block forging is plan system 10).

    ``has_fs`` is Haskell's ``SomeHasFS m`` argument, the Shelley genesis
    file's directory (``shelleyGenesisFS``, cardano-node
    Protocol/Cardano.hs:156): the ledger's ``injectIntoTestState`` streams
    initial funds and staking from files the genesis refers to (``shelleyInjection``,
    Node.hs:929-947; cardano-ledger ``Shelley/Transition.hs:133``).

    Mainnet allows one set of Shelley credentials (the first guard of
    ``protocolInfoCardano``, Node.hs:517-520).
    ``validateGenesis`` is an ``assertWithMsg``, compiled out of release builds
    (Util/Assert.hs:9-13), so it is not run.

    Haskell: ``protocolInfoCardano`` (Node.hs:495-1052); only the
    ``ProtocolInfo`` half of its result.
    """
    from vibe.cardano.ledger.core.base_types import Network

    sg = params.cardano_ledger_transition_config.shelley_genesis
    creds = params.shelley_based_protocol_params.shelley_based_leader_credentials
    if sg.sg_network_id == Network.MAINNET and len(creds) > 1:
        raise RuntimeError("Multiple Shelley-based credentials not allowed for mainnet")
    cfg = cardano_top_level_config(params)
    return ProtocolInfo(cfg, mk_init_ext_ledger_state_cardano(has_fs, params, cfg))
