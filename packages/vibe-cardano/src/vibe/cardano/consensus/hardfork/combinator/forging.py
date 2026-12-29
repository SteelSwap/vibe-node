"""Hard fork dispatch of block forging, and the Cardano forging assembly.

Implementation module (plan module 8.8, m7.8.8a; FORGE-8). Haskell:

* ``Ouroboros.Consensus.HardFork.Combinator.Forging`` (``F.hs`` =
  vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
  Ouroboros/Consensus/HardFork/Combinator/Forging.hs at 88ae3dbc):
  ``HardForkForgeStateInfo`` (:52-66), ``hardForkBlockForging`` (:79-97),
  ``hardForkCanBeLeader`` (:99-104), ``hardForkFinalize`` (:106-110),
  ``hardForkUpdateForgeState`` (:112-210), ``hardForkCheckCanForge``
  (:212-300) and ``hardForkForgeBlock`` (:302-431);
* the Cardano assembly of ``protocolInfoCardano`` (``N.hs`` =
  vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/
  Ouroboros/Consensus/Cardano/Node.hs): ``mkBlockForgings`` (:975-998) and
  ``blockForgingShelleyBased`` (:1005-1050).

**Python shapes.** Haskell's ``OptNP`` of per-era ``BlockForging`` records is a
tuple indexed by ``CardanoEras`` position, ``None`` where an era has none (the
``OptSkip``); a ``NonEmptyOptNP`` has at least one record. The ``NS`` values
(``OneEraIsLeader``, ``OneEraForgeStateInfo``, ``OneEraCannotForge``,
``OneEraForgeStateUpdateError``, ``OneEraValidatedGenTx``) are an era index
with the era's value. The current era is the telescope's (``State.tip``,
``HardForkState.era``). A Haskell ``error`` is a ``RuntimeError`` with its
text; ``Match.mustMatchNS lbl`` is
:class:`~vibe.cardano.consensus.hardfork.combinator.query_answer.MustMatchNSError`
(``lbl <> " from wrong era"``), raised in the order Haskell forces them.

**Eras.** The Cardano tuple has seven entries, Byron..Conway: Dijkstra (the
eighth ``CardanoEras`` era, whose record Haskell builds with
``praosSharedBlockForging``) is ``UnsupportedEra`` on the 11.2.4 repair target
and is never the current era here. Byron has no record (``OptSkip``; Byron
credentials are DEFER-LOW). Shelley..Alonzo get TPraos records whose
``check_can_forge`` and ``forge_block`` raise ``NotImplementedError`` until
m7.8.8b, so the dispatch never answers ``CurrentEraLacksBlockForging`` where
Haskell has a forging.

**Transactions.** ``hardForkForgeBlock`` re-matches the validated transactions
to the ledger's era (``rematchValidatedTxs``, HardFork/Combinator/InjectTxs.hs:75-213)
and calls ``error`` unless all of them are already in it. A transaction of
another era is forgotten, serialised in its own era and decoded again in the
ledger's with the real ``GenTx`` codecs; across the Byron/Shelley boundary
that decode always fails (untranslatable). Either outcome is a Haskell
``error``: no block is forged (:func:`_inject_validated_txs`).
``HardForkValidatedGenTx`` is defined with the hard fork mempool
(``combinator/mempool.py``, Mempool.hs:87-91) and re-exported here.
``fbPerasCert`` is absent (``forge.api.ForgeBlockArgs``).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, era_name
from vibe.cardano.consensus.hardfork.combinator.basics import distrib_top_level_config
from vibe.cardano.consensus.hardfork.combinator.mempool import HardForkValidatedGenTx
from vibe.cardano.consensus.hardfork.combinator.query_answer import MustMatchNSError
from vibe.cardano.consensus.hardfork.combinator.state import (
    HardForkState,
    epoch_info_precomputed_transition_info,
)
from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import HardForkBlock
from vibe.cardano.consensus.protocol.praos_common import instantiate_praos_credentials
from vibe.cardano.forge.api import (
    ForgeBlockArgs,
    ForgeStateUpdated,
    ForgeStateUpdateFailed,
    ForgeStateUpdateInfo,
    ForgeStateUpdateSuppressed,
    MkBlockForging,
)
from vibe.cardano.forge.block import (
    era_block_envelope,
    praos_shared_block_forging,
    shelley_shared_block_forging,
    slot_to_kes_period,
)

__all__ = [
    "APPLY_TXS_IMPOSSIBLE",
    "UNTRANSLATABLE_IMPOSSIBLE",
    "CurrentEraForgeStateUpdated",
    "CurrentEraLacksBlockForging",
    "HardForkBlockForging",
    "HardForkValidatedGenTx",
    "OneEraCannotForge",
    "OneEraForgeStateUpdateError",
    "OneEraIsLeader",
    "SomeErasCanBeLeader",
    "cardano_block_forgings",
    "hard_fork_block_forging",
    "missing_block_forging_impossible",
]

UNTRANSLATABLE_IMPOSSIBLE = (
    "Impossible! some transactions were rejected as untranslatable by rematchValidatedTxs "
    "but all of them have been translated and applied just now."
)
"""``hardForkForgeBlock``'s ``error`` for a rejected transaction (F.hs:364-366)."""

APPLY_TXS_IMPOSSIBLE = (
    "Impossible! we have translated the txs to the current era, but they should "
    "already be in this era!"
)
"""``hardForkForgeBlock``'s ``error`` for an upgraded transaction (F.hs:358-360).

Reached when every transaction is of another Shelley-based era and decodes
again in the ledger's (``ApplyTxs``, InjectTxs.hs:163-181).
"""


def missing_block_forging_impossible(era_index: int) -> str:
    """``missingBlockForgingImpossible eraIndex`` (F.hs:253-256, 336-339).

    ``show (EraIndex xs)`` is ``"<EraIndex " <> singleEraName <> ">"``
    (HardFork/Combinator/Abstract/SingleEraBlock.hs:150-161).
    """
    return (
        "impossible: current era lacks block forging but we have an IsLeader proof "
        f"<EraIndex {era_name(era_index)}>"
    )


# ---------------------------------------------------------------------------
# The NS values
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OneEraIsLeader:
    """``IsLeader (HardForkProtocol xs) = OneEraIsLeader xs``: one era's leader proof.

    Haskell: ``newtype OneEraIsLeader xs = OneEraIsLeader (NS WrapIsLeader xs)``
    (HardFork/Combinator/AcrossEras.hs).
    """

    era_index: int
    is_leader: Any


@dataclass(frozen=True, slots=True)
class CurrentEraLacksBlockForging:
    """There is no ``BlockForging`` record for the current era (F.hs:58-61).

    Only for a hard fork block of two or more eras.
    """

    era_index: int


@dataclass(frozen=True, slots=True)
class CurrentEraForgeStateUpdated:
    """The current era's forge state was updated: ``info`` is its ``ForgeStateInfo`` (F.hs:62-65).

    Haskell: ``CurrentEraForgeStateUpdated (OneEraForgeStateInfo xs)``.
    """

    era_index: int
    info: Any


#: ``data HardForkForgeStateInfo xs`` (F.hs:57-65).
type HardForkForgeStateInfo = CurrentEraLacksBlockForging | CurrentEraForgeStateUpdated


@dataclass(frozen=True, slots=True)
class OneEraForgeStateUpdateError:
    """``HardForkForgeStateUpdateError xs = OneEraForgeStateUpdateError xs`` (F.hs:73-77)."""

    era_index: int
    error: Any


@dataclass(frozen=True, slots=True)
class OneEraCannotForge:
    """``HardForkCannotForge xs = OneEraCannotForge xs`` (F.hs:45-47)."""

    era_index: int
    reason: Any


@dataclass(frozen=True, slots=True)
class SomeErasCanBeLeader:
    """``HardForkCanBeLeader xs = SomeErasCanBeLeader (NonEmptyOptNP WrapCanBeLeader xs)``.

    ``per_era[i]`` is era ``i``'s ``canBeLeader``, ``None`` where it has no record.
    Haskell: ``hardForkCanBeLeader`` (F.hs:99-104).
    """

    per_era: tuple[Any, ...]


# ---------------------------------------------------------------------------
# The hard fork BlockForging record (F.hs:79-431)
# ---------------------------------------------------------------------------


def _era_record(forgings: Sequence[Any], era: int) -> Any:
    return forgings[era] if 0 <= era < len(forgings) else None


def _inject_update(era: int, update: ForgeStateUpdateInfo) -> ForgeStateUpdateInfo:
    """``injectSingle`` / ``inj`` of ``hardForkUpdateForgeState`` (F.hs:144-155, 198-210)."""
    if isinstance(update, ForgeStateUpdated):
        return ForgeStateUpdated(CurrentEraForgeStateUpdated(era, update.info))
    if isinstance(update, ForgeStateUpdateFailed):
        return ForgeStateUpdateFailed(OneEraForgeStateUpdateError(era, update.error))
    return ForgeStateUpdateSuppressed()


def _inject_validated_txs(
    per_era: HardForkState[Any], txs: Sequence[HardForkValidatedGenTx]
) -> list[Any]:
    """``injectValidatedTxs``: every transaction must already be in the ledger's era (F.hs:341-366).

    ``rematchValidatedTxs getHardForkValidatedGenTx st`` over the forge's
    transactions (:func:`~vibe.cardano.consensus.hardfork.combinator.inject_txs.rematch_validated_txs`):
    the mempool snapshot was revalidated against this very ticked state, so
    Haskell treats anything but "all kept, nothing rejected" as a bug and
    calls ``error``, never forging:

    * a rejected (untranslatable) transaction: :data:`UNTRANSLATABLE_IMPOSSIBLE`
      (F.hs:364-366), checked first, before the batch is folded (the ``case``
      on the rejection list, F.hs:354);
    * a batch whose transactions all decode again in the ledger's era
      (``ApplyTxs``): :data:`APPLY_TXS_IMPOSSIBLE` (F.hs:358-360);
    * a batch mixing kept and upgraded transactions:
      ``rematchValidatedTxs``'s own ``error``
      (:data:`~vibe.cardano.consensus.hardfork.combinator.inject_txs.BATCH_SPANS_ERAS`,
      InjectTxs.hs:192-193), forced by the ``case`` on the tip's constructor.

    Each is a ``RuntimeError``. A transaction of another Shelley-based era is
    forgotten by its era's ``txForgetValidated`` and re-encoded with the real
    ``GenTx`` codecs; across the Byron boundary nothing is decoded.
    Otherwise: the era's validated transactions, in order (``ReapplyTxs b``,
    F.hs:361).
    """
    from vibe.cardano.consensus.hardfork.combinator.inject_txs import (
        ApplyTxs,
        rematch_validated_txs,
    )
    from vibe.cardano.consensus.hardfork.combinator.mempool import tx_forget_validated

    rematched = rematch_validated_txs(per_era, [(tx, (), ()) for tx in txs], tx_forget_validated)
    if rematched.rejected:
        raise RuntimeError(UNTRANSLATABLE_IMPOSSIBLE)
    to_apply = rematched.txs_to_apply()
    if isinstance(to_apply, ApplyTxs):
        raise RuntimeError(APPLY_TXS_IMPOSSIBLE)
    return [tx.validated for tx, _, _ in to_apply.txs]


@dataclass(frozen=True, slots=True)
class HardForkBlockForging:
    """The ``BlockForging`` record of the hard fork block (``forge.api.BlockForging``).

    Attributes:
        label: ``forgeLabel = labelF blockForgings`` (F.hs:91).
        block_forgings: The per-era records (``NonEmptyOptNP (BlockForging m) xs``).

    Haskell: the record ``hardForkBlockForging`` builds (F.hs:87-97).
    """

    label: str
    block_forgings: tuple[Any, ...]

    @property
    def forge_label(self) -> str:
        """``labelF blockForgings``; the per-era labels are ignored (F.hs:82-84, 91)."""
        return self.label

    @property
    def can_be_leader(self) -> SomeErasCanBeLeader:
        """``hardForkCanBeLeader`` (F.hs:99-104)."""
        return SomeErasCanBeLeader(
            tuple(None if f is None else f.can_be_leader for f in self.block_forgings)
        )

    def update_forge_state(
        self, cfg: Any, slot: int, ticked_chain_dep_state: Any
    ) -> ForgeStateUpdateInfo:
        """``hardForkUpdateForgeState``: update the current era's forge state (F.hs:112-210).

        ``ticked_chain_dep_state`` is a ``TickedHardForkChainDepState``; its
        ``EpochInfo`` completes the per-era configs (``distribTopLevelConfig``).
        One era (``OptNP_ExactlyOne``): that era's update, injected. Two or
        more: the current era's record updates its state, or, with no record,
        ``ForgeStateUpdated (CurrentEraLacksBlockForging era)``. Postcondition:
        the result is from the ticked state's era.
        """
        st = ticked_chain_dep_state.per_era
        if len(self.block_forgings) == 1:
            era = 0
        else:
            era = int(st.era)
            if _era_record(self.block_forgings, era) is None:
                return ForgeStateUpdated(CurrentEraLacksBlockForging(era))
        cfg_era = distrib_top_level_config(ticked_chain_dep_state.epoch_info, cfg)[era]
        update = self.block_forgings[era].update_forge_state(
            cfg_era, slot, st.current.current_state
        )
        return _inject_update(era, update)

    def check_can_forge(
        self,
        cfg: Any,
        slot: int,
        ticked_chain_dep_state: Any,
        is_leader: OneEraIsLeader,
        forge_state_info: HardForkForgeStateInfo,
    ) -> OneEraCannotForge | None:
        """``hardForkCheckCanForge``: the current era's ``checkCanForge`` (F.hs:212-300).

        Precondition: the ticked state, the ``IsLeader`` proof and the forge
        state info are from the same era and that era has a record. Haskell
        forces, in order: the forge state info (``CurrentEraLacksBlockForging``
        is ``error missingBlockForgingImpossible``), ``mustMatchNS "IsLeader"``
        against the ticked state, ``mustMatchNS "ForgeStateInfo"``, then the
        era's record (``fromMaybe (error ...)``). ``None`` is ``Right ()``.

        Raises:
            RuntimeError: the current era lacks a record.
            MustMatchNSError: ``"IsLeader from wrong era"``,
                ``"ForgeStateInfo from wrong era"``.
        """
        if isinstance(forge_state_info, CurrentEraLacksBlockForging):
            raise RuntimeError(missing_block_forging_impossible(forge_state_info.era_index))
        st = ticked_chain_dep_state.per_era
        era = int(st.era)
        if is_leader.era_index != era:
            raise MustMatchNSError("IsLeader")
        if forge_state_info.era_index != era:
            raise MustMatchNSError("ForgeStateInfo")
        record = _era_record(self.block_forgings, era)
        if record is None:
            raise RuntimeError(missing_block_forging_impossible(era))
        cfg_era = distrib_top_level_config(ticked_chain_dep_state.epoch_info, cfg)[era]
        reason = record.check_can_forge(
            cfg_era, slot, st.current.current_state, is_leader.is_leader, forge_state_info.info
        )
        return None if reason is None else OneEraCannotForge(era, reason)

    def forge_block(self, args: ForgeBlockArgs) -> Any:
        """``hardForkForgeBlock``: the current era's ``forgeBlock`` (F.hs:302-431).

        ``fbCurrentTickedLedgerState`` is a ``TickedHardForkLedgerState``: its
        era picks the record; ``ei = epochInfoPrecomputedTransitionInfo shape
        transition ledgerState`` and ``cfgs = distribTopLevelConfig ei
        fbConfig`` (F.hs:328-334). Haskell forces, in order: the transactions'
        era match (:func:`_inject_validated_txs`), ``mustMatchNS "IsLeader"``
        against the ledger's era, then the era's record. The era's
        ``forgeBlock`` gets ``ForgeBlockArgs {fbConfig = cfg', fbCurrentBlockNo,
        fbCurrentSlotNo, fbCurrentTickedLedgerState = the era's ticked state,
        fbTxs = map unwrapValidatedGenTx txs', fbIsLeader = isLeader'}``
        (F.hs:418-431).

        Returns:
            ``HardForkBlock (OneEraBlock ...)`` (F.hs:314): a
            :class:`~vibe.cardano.consensus.miniprotocol.blockfetch.client_interface.HardForkBlock`
            whose envelope is the era block's bytes
            (:func:`vibe.cardano.forge.block.era_block_envelope`: ``encCBOR`` of the
            ``ShelleyBlock`` over its memoised header and body, at the era's
            ``eraProtVerLow``), so the ChainDB's codec writes it
            (``encodeDiskHfcBlock``, Cardano/Node.hs:159-180) and finds its header
            (``getHfcBinaryBlockInfo``, Cardano/Node.hs:224-248) as for a block
            decoded from bytes (m7.6.9c). Haskell's ``ShelleyBlock`` carries those
            bytes through its memoised parts; here the envelope holds them.

        Raises:
            RuntimeError: a transaction of another era (untranslatable or
                upgraded, :func:`_inject_validated_txs`), or no record for the era.
            MustMatchNSError: ``"IsLeader from wrong era"``.
        """
        ticked = args.fb_current_ticked_ledger_state
        st = ticked.per_era
        era = int(st.era)
        ei = epoch_info_precomputed_transition_info(
            args.fb_config.ledger.shape, ticked.transition, st
        )
        cfgs = distrib_top_level_config(ei, args.fb_config)
        txs = _inject_validated_txs(st, args.fb_txs)
        if args.fb_is_leader.era_index != era:
            raise MustMatchNSError("IsLeader")
        record = _era_record(self.block_forgings, era)
        if record is None:
            raise RuntimeError(missing_block_forging_impossible(era))
        blk = record.forge_block(
            ForgeBlockArgs(
                fb_config=cfgs[era],
                fb_current_block_no=args.fb_current_block_no,
                fb_current_slot_no=args.fb_current_slot_no,
                fb_current_ticked_ledger_state=st.current.current_state,
                fb_txs=tuple(txs),
                fb_is_leader=args.fb_is_leader.is_leader,
            )
        )
        return HardForkBlock(era, blk, era_block_envelope(CardanoEra(era), blk))

    def finalize(self) -> None:
        """``hardForkFinalize``: every era's ``finalize``, in era order (F.hs:106-110)."""
        for f in self.block_forgings:
            if f is not None:
                f.finalize()


def hard_fork_block_forging(
    label_f: Callable[[tuple[Any, ...]], str], mk_block_forgings: Sequence[MkBlockForging | None]
) -> MkBlockForging:
    """``hardForkBlockForging labelF mkBlockForgings`` (F.hs:79-97).

    Running the result runs every era's ``MkBlockForging`` in era order
    (``htraverse' mkBlockForging``) and builds the record; ``labelF`` sees the
    per-era records.

    Raises:
        ValueError: no era has a record (Haskell's ``NonEmptyOptNP`` cannot be empty).
    """
    mks = tuple(mk_block_forgings)
    if all(mk is None for mk in mks):
        raise ValueError("hardForkBlockForging: a NonEmptyOptNP needs at least one era")

    def mk() -> HardForkBlockForging:
        forgings = tuple(None if m is None else m.mk_block_forging() for m in mks)
        return HardForkBlockForging(label_f(forgings), forgings)

    return MkBlockForging(mk)


# ---------------------------------------------------------------------------
# The Cardano assembly (N.hs:975-1050)
# ---------------------------------------------------------------------------


def _block_forging_shelley_based(
    credentials: Any, slots_per_kes_period: int, max_kes_evo: int
) -> tuple[Any, ...]:
    """``blockForgingShelleyBased``: one HotKey shared by every Shelley-based era (N.hs:1005-1050).

    ``hotKey <- instantiatePraosCredentials maxKESEvo (praosCanBeLeaderCredentialsSource
    canBeLeader)``, ``slotToPeriod`` from ``praosSlotsPerKESPeriod``, then
    ``OptSkip`` (Byron) ``:*`` TPraos x4 (Shelley, Allegra, Mary, Alonzo) ``:*``
    Praos (Babbage, Conway); Dijkstra's Praos record is not built (module
    docstring). Haskell asserts ``tpraosSlotsPerKESPeriod ==
    praosSlotsPerKESPeriod`` and ``tpraosMaxKESEvo == praosMaxKESEvo``: both
    come from the one Shelley genesis, so one value of each is passed.
    """
    can_be_leader = credentials.can_be_leader
    hot_key = instantiate_praos_credentials(
        max_kes_evo, can_be_leader.praos_can_be_leader_credentials_source
    )
    slot_to_period = slot_to_kes_period(slots_per_kes_period)
    tpraos = tuple(
        shelley_shared_block_forging(hot_key, slot_to_period, credentials, era)
        for era in (CardanoEra.SHELLEY, CardanoEra.ALLEGRA, CardanoEra.MARY, CardanoEra.ALONZO)
    )
    praos = tuple(
        praos_shared_block_forging(hot_key, slot_to_period, credentials, era)
        for era in (CardanoEra.BABBAGE, CardanoEra.CONWAY)
    )
    return (None, *tpraos, *praos)


def cardano_block_forgings(
    credentials: Sequence[Any], slots_per_kes_period: int, max_kes_evo: int
) -> list[MkBlockForging]:
    """``mkBlockForgings``: one ``MkBlockForging (CardanoBlock c)`` per Shelley credential (N.hs:975-998).

    Each is ``MkBlockForging $ do bfs <- blockForgingShelleyBased credentials;
    mkBlockForging $ hardForkBlockForging (const "Cardano") (hmap (MkBlockForging .
    pure) bfs)``: running it instantiates the credential's HotKey. No
    credentials, no forgings. Byron credentials (merged with the first Shelley
    credential in Haskell) are DEFER-LOW and not taken.

    ``slots_per_kes_period`` and ``max_kes_evo`` are ``praosSlotsPerKESPeriod``
    and ``praosMaxKESEvo``: the Shelley genesis ``slotsPerKESPeriod`` and
    ``maxKESEvolutions`` (Node.hs:627-641).
    """

    def mk_hard_fork_block_forgings(cred: Any) -> MkBlockForging:
        def run() -> HardForkBlockForging:
            bfs = _block_forging_shelley_based(cred, slots_per_kes_period, max_kes_evo)
            mks = tuple(None if bf is None else MkBlockForging(lambda bf=bf: bf) for bf in bfs)
            record: HardForkBlockForging = hard_fork_block_forging(
                lambda _forgings: "Cardano", mks
            ).mk_block_forging()  # type: ignore[assignment]
            return record

        return MkBlockForging(run)

    return [mk_hard_fork_block_forgings(c) for c in credentials]
