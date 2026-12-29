"""NodeKernel -- the ledger view, delegation and protocol parameter tracking.

ChainDB is the source of truth for the selected chain and Praos nonce state
(via LedgerSeq). NodeKernel holds the remaining protocol-level state:
- the tip's ``ExtLedgerState`` and the ledger view the forge loop's leader
  check reads (:meth:`NodeKernel.ledger_view`, ``getLedgerView``);
- the legacy delegation and stake copy the epoch-boundary hook reads;
- protocol parameters.

The epoch nonce TVar is wired to ChainDB.praos_nonce_tvar so that the forge
loop can read the nonce atomically via STM.

Haskell reference:
    Ouroboros.Consensus.NodeKernel (initNodeKernel, NodeKernel);
    Ouroboros.Consensus.NodeKernel.Forge (getLedgerView).
"""

from __future__ import annotations

import dataclasses
import logging
import threading
from collections import deque
from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.epoch_boundary import StakeSnapshot
from vibe.cardano.consensus.forecast import (
    OutsideForecastRange,
    ledger_view_forecast_at,
    protocol_ledger_view,
)
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.journal import StakeJournalEntry
from vibe.cardano.consensus.nonce import EpochNonce
from vibe.cardano.consensus.protocol.praos import PraosLedgerView, forecast_to_praos_ledger_view
from vibe.cardano.consensus.snap import (
    SnapShots,
    mark_pool_distr,
    take_mark_snapshot,
)
from vibe.cardano.consensus.snap import (
    rotate_snapshots as _rotate_snapshots_pure,
)
from vibe.cardano.ledger.core.state.pool_distr import PoolDistr
from vibe.cardano.ledger.delegation import (
    DelegationState,
    apply_block_certs,
)
from vibe.cardano.ledger.eras.shelley.api.forecast import future_forecast
from vibe.cardano.ledger.shelley_delegation import promote_future_pools
from vibe.cardano.network.block import Origin

logger = logging.getLogger(__name__)


def _empty_snapshot() -> StakeSnapshot:
    """Construct an empty bootstrap snapshot.

    Used to seed the ``SnapShots`` ring on a fresh kernel; the three
    bootstrap snapshots stay in place until two real epoch boundaries
    fire and the ring rotates them out (interlock).
    """
    return StakeSnapshot(pool_stakes={}, total_stake=0, pool_params={})


__all__ = [
    "NoHeldLedgerView",
    "NodeKernel",
    "OutsideForecastRange",
    "StakeJournalEntry",
    "UnprovenLeaderStake",
]

#: The eras whose ledger view is Praos's (``LedgerSupportsProtocol (ShelleyBlock
#: (Praos c) era)``, SupportsProtocol.hs:79-127). The TPraos eras are M7.3.18's.
_PRAOS_ERAS = frozenset({CardanoEra.BABBAGE, CardanoEra.CONWAY})


class NoHeldLedgerView(Exception):
    """The kernel holds no ledger view for the slot (an interim exit, decision D-I2).

    Haskell's only exit from ``getLedgerView`` is ``OutsideForecastRange``
    (``TraceNoLedgerView``). vibe-node's held ledger state is not yet advanced by
    block application (M7.4.25, M7.6.9), so it also stops here when it has no
    state, when the state is not in a Praos era, when the slot is before the held
    tip, or when no exact pool distribution is known for the slot's epoch. The
    forge loop treats it as ``TraceNoLedgerView``: it forges nothing in the slot.
    """

    def __init__(self, slot: int, reason: str) -> None:
        super().__init__(f"no ledger view for slot {slot}: {reason}")
        self.slot = slot
        self.reason = reason


@dataclass(frozen=True, slots=True)
class UnprovenLeaderStake:
    """The forge's fail-closed verdict for a slot (M7.3.16c, a deliberate divergence).

    The pool distribution :meth:`NodeKernel.ledger_view` would give the leader
    check for ``slot`` (in ``epoch``) is not provably Haskell's ``nesPd``, so the
    forge treats the slot as not ours. ``reason`` says why. Haskell has no such
    verdict: its forge reads ``nesPd`` from the ledger state at ``bcPrevPoint``
    (``getLedgerView``, NodeKernel/Forge.hs:325-352). Deleted at C2 with the
    legacy stake copy's seed (``docs/specs/gaps/consensus.md``, "the forge fails
    closed when its leader-check stake is not the ledger's").
    """

    slot: int
    epoch: int
    reason: str


@dataclass(frozen=True, slots=True)
class _HeldLedgerState:
    """The ledger state the kernel answers :meth:`NodeKernel.ledger_view` from.

    ``cfg`` is the era's ``ShelleyLedgerConfig``, completed with the HFC summary's
    ``EpochInfo`` for a Praos era (``completeLedgerConfig'``, as the HFC's forecast
    does); ``state`` the current era's ``ShelleyLedgerState`` of the held
    ``ExtLedgerState``; ``era_start`` and ``epoch_size`` the current era's start
    ``Bound`` and ``EraParams`` epoch size, which give the epoch of a slot while no
    era transition is known. ``interim_globals`` are ``cfg``'s ``Globals`` with an
    ``EpochInfo`` whose current era never ends, for the interim views past the
    forecast range (decision D-I2); ``None`` outside the Praos eras.
    """

    cfg: Any
    state: Any
    era: CardanoEra
    era_start_slot: int
    era_start_epoch: int
    epoch_size: int
    interim_globals: Any = None

    @property
    def epoch(self) -> int:
        """``nesEL``: the epoch of the held ``NewEpochState``."""
        return self.state.shelley_ledger_state.nes_el

    def epoch_of(self, slot: int) -> int:
        """The epoch of ``slot`` in the current era (``slotToEpoch`` of its ``EraSummary``).

        Haskell: ``slotToEpoch'`` over the era's ``EraParams``
        (HardFork/History/Qry.hs, ``slotToEpoch``), with no later era.
        """
        return self.era_start_epoch + (slot - self.era_start_slot) // self.epoch_size


def _held_configs(ledger_cfg: Any, hfs: Any, era: CardanoEra) -> tuple[Any, Any]:
    """The completed config of a Praos era's held state, and the interim ``Globals``.

    The config is the era's partial config with ``SL.epochInfo`` replaced by the
    ``EpochInfo`` of the held state's summary (``completeLedgerConfig'
    (epochInfoLedger cfg st)``), the config the HFC's ``ledgerViewForecastAt``
    forecasts each era with, so ``futureForecast`` (TICKF) runs where the partial config's ``dummyEpochInfo``
    cannot. The interim ``Globals`` replace that ``EpochInfo`` with one whose current
    era is unbounded (the summary's past eras, then the current era with no end):
    the assumption :meth:`_HeldLedgerState.epoch_of` already makes, used only past
    the forecast range, where Haskell has no view (decision D-I2).

    Haskell: ``completeLedgerConfig'`` (ouroboros-consensus
    Ouroboros/Consensus/HardFork/Combinator/Basics.hs:217-225); the hard-fork
    ``ledgerViewForecastAt`` (HardFork/Combinator/Ledger.hs:475-520, ``cfg'`` at
    :519-520); ``epochInfoLedger`` (HardFork/Combinator/State.hs:161-168).
    """
    from vibe.cardano.consensus.hardfork.combinator.basics import complete_ledger_config
    from vibe.cardano.consensus.hardfork.combinator.ledger import hard_fork_summary
    from vibe.cardano.consensus.hardfork.history.epoch_info import summary_to_epoch_info
    from vibe.cardano.consensus.hardfork.history.summary import Summary

    summary = hard_fork_summary(ledger_cfg, hfs)
    cfg = complete_ledger_config(ledger_cfg.per_era[era], summary_to_epoch_info(summary))
    i = int(era)
    unbounded = Summary((*summary.eras[:i], dataclasses.replace(summary.eras[i], era_end=None)))
    interim = dataclasses.replace(
        cfg.shelley_ledger_globals, epoch_info=summary_to_epoch_info(unbounded)
    )
    return cfg, interim


def _tickf_view(globals_: Any, slot: int, nes: Any) -> PraosLedgerView:
    """``forecastToPraosLedgerView (SL.futureForecast globals slot nes)``: the ledger's
    TICKF to ``slot``, then the view, with no forecast-range check.

    Haskell: ``futureLedgerView`` of the Praos ``ledgerViewForecastAt``
    (ouroboros-consensus-cardano Shelley/Ledger/SupportsProtocol.hs:120-123), here
    called past ``maxFor`` by the interim of decision D-I2.
    """
    return forecast_to_praos_ledger_view(future_forecast(globals_, slot, nes))


class NodeKernel:
    """The ledger view, delegation and protocol parameter tracking.

    ChainDB owns the Praos nonce state via LedgerSeq. NodeKernel holds:
    - nonce_tvar (read by the forge loop)
    - the tip's ``ExtLedgerState`` and :meth:`ledger_view` (``getLedgerView``)
    - the legacy delegation state and stake copy (the epoch-boundary hook's input)
    - Protocol parameters

    Haskell reference:
        Ouroboros.Consensus.NodeKernel -- owns ChainDB and protocol state.
    """

    def __init__(self, chain_db: Any = None, lock: Any = None) -> None:
        self._chain_db = chain_db

        # Thread-safety: RWLock for concurrent reads / exclusive writes
        if lock is None:
            from vibe.core.rwlock import RWLock

            lock = RWLock()
        self._lock = lock

        # STM TVars for forge loop reads
        from vibe.core.stm import TVar

        self.nonce_tvar: TVar = TVar(b"\x00" * 32)
        # praos_state_tvar publishes the FULL PraosState (epoch_nonce +
        # candidate_nonce + evolving_nonce + bookkeeping) so consumers can
        # observe per-block candidate motion across the epoch boundary.
        # Wired to ChainDB.praos_state_tvar by ``init_nonce`` when chain_db
        # is provided.
        self.praos_state_tvar: TVar = TVar(None)

        # The ledger state the ledger view is read from (set_ext_ledger_state),
        # and the exact pool distributions of the epochs after it.
        self._ext_ledger_state: Any = None
        self._held: _HeldLedgerState | None = None
        self._pool_distrs: dict[int, PoolDistr] = {}
        """Epoch -> ``PoolDistr`` for the epochs after the held ``NewEpochState``."""

        # Delegation state tracking
        self._delegation_state: DelegationState = DelegationState()

        # Protocol parameters
        self._protocol_params: dict[str, Any] = {}
        self._pending_param_updates: list[dict[str, Any]] = []

        # ------------------------------------------------------------------
        # Phase 2B: SnapShots ring, journal, opcert counters, forge interlock
        # ------------------------------------------------------------------

        self._cred_stakes: dict[bytes, int] = {}
        """Mutable per-credential lovelace balance (incremental UTxO mirror)."""

        self._snapshots: SnapShots = SnapShots(
            mark=_empty_snapshot(),
            set=_empty_snapshot(),
            go=_empty_snapshot(),
        )
        """Mark/Set/Go ring rotated at each epoch boundary (Haskell SNAP)."""

        self._opcert_counters: dict[bytes, int] = {}
        """Pool ID -> current on-chain opcert issue number (zero-based)."""

        self._replay_complete: bool = False
        """True after initial immutable DB replay finishes."""

        self._snapshots_rotated_since_bootstrap: int = 0
        """Count of rotations since bootstrap."""

        self._compact_counter: int = 0
        """Throttle LedgerDB.compact() — every 21,600 blocks on live path."""

        self._stake_journal: deque[StakeJournalEntry] = deque(maxlen=2160)
        """Bounded journal of per-block ledger mutations (reversible)."""

        self._journal_lock: threading.RLock = threading.RLock()
        """Serialises access to _stake_journal and associated state mutations."""

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def epoch_nonce(self) -> EpochNonce:
        """Read the epoch nonce from the TVar (source of truth is ChainDB)."""
        val = self.nonce_tvar.value
        if val is None:
            val = b"\x00" * 32
        return EpochNonce(value=val)

    @property
    def delegation_state(self) -> DelegationState:
        return self._delegation_state

    @property
    def protocol_params(self) -> dict[str, Any]:
        return self._protocol_params

    # ------------------------------------------------------------------
    # Nonce initialisation (wires TVar to ChainDB)
    # ------------------------------------------------------------------

    def init_nonce(
        self,
        genesis_hash: bytes | None = None,
        epoch_length: int = 0,
        security_param: int = 2160,
        active_slot_coeff: float = 0.05,
        *,
        chain_db: Any = None,
    ) -> None:
        """Wire nonce TVar to ChainDB's praos_nonce_tvar.

        Accepts legacy positional args for backward compatibility but
        the only meaningful parameter is chain_db. If chain_db is provided
        (and has praos_nonce_tvar), the kernel's nonce_tvar is pointed at it.
        Otherwise falls back to setting the TVar from genesis_hash.
        """
        if chain_db is not None and hasattr(chain_db, "praos_nonce_tvar"):
            self.nonce_tvar = chain_db.praos_nonce_tvar
            # Also wire the new full-state TVar so consumers that need the
            # candidate / evolving nonce (e.g. forge loop across an epoch
            # boundary) read from the same source of truth as ChainDB.
            if hasattr(chain_db, "praos_state_tvar"):
                self.praos_state_tvar = chain_db.praos_state_tvar
                logger.info(
                    "NodeKernel nonce TVars wired to "
                    "ChainDB.praos_nonce_tvar + ChainDB.praos_state_tvar",
                )
            else:
                logger.info(
                    "NodeKernel nonce TVar wired to ChainDB.praos_nonce_tvar",
                )
            return

        # Legacy fallback: seed TVar directly from genesis_hash
        if genesis_hash is not None:
            self.nonce_tvar._write(genesis_hash)
            logger.info(
                "Epoch nonce initialised from genesis_hash (legacy path)",
            )

    # ------------------------------------------------------------------
    # Delegation and stake
    # ------------------------------------------------------------------

    def apply_delegation_certs(self, transactions: list[Any], current_epoch: int) -> None:
        """Apply delegation certificates from a block's transactions."""
        self._delegation_state = apply_block_certs(
            self._delegation_state,
            transactions,
            current_epoch,
        )

    # ------------------------------------------------------------------
    # The ledger view (getLedgerView)
    # ------------------------------------------------------------------

    @property
    def ext_ledger_state(self) -> Any:
        """The held ``ExtLedgerState`` (``None`` until :meth:`set_ext_ledger_state`)."""
        return self._ext_ledger_state

    def set_ext_ledger_state(self, ledger_cfg: Any, ext: Any) -> None:
        """Hold ``ext`` as the tip's ``ExtLedgerState``, the source of :meth:`ledger_view`.

        ``ledger_cfg`` is the Cardano ``HardForkLedgerConfig``
        (``cardano_ledger_config``); ``ext`` an ``ExtLedgerState`` whose ledger
        state is the HFC telescope (a Mithril or LedgerDB snapshot's,
        ``decode_ext_ledger_state``, or the genesis state, M7.3.16). The current
        era's ``ShelleyLedgerConfig``, start bound and epoch size are kept with it.

        Besides the held epoch's ``nesPd``, the next epoch's pool distribution is
        exact from the held state alone: it is ``ssStakeMarkPoolDistr`` of the held
        snapshots, which NEWEPOCH installs as the next ``nesPd`` and TICKF forecasts
        (Conway Rules/NewEpoch.hs:178, Rules/Tickf.hs:47). It replaces any earlier
        per-epoch pool distributions.

        A Praos era's config is completed with the summary's ``EpochInfo``
        (:func:`_held_configs`), so the forecast's future branch (TICKF) runs.

        Haskell: the state ``getLedgerView`` reads is the forker's at ``bcPrevPoint``
        (NodeKernel/Forge.hs:91-100); vibe-node holds one state until per-block
        application lands (M7.4.25, M7.6.9).
        """
        from vibe.cardano.ledger.eras.conway.rules.new_epoch import new_epoch_pool_distr

        hfs = ext.ledger_state
        era = hfs.era
        current = hfs.current
        cfg = interim = None
        if era in _PRAOS_ERAS:
            cfg, interim = _held_configs(ledger_cfg, hfs, era)
        elif era != CardanoEra.BYRON:
            cfg = ledger_cfg.per_era[era].shelley_ledger_config
        held = _HeldLedgerState(
            cfg=cfg,
            state=current.current_state,
            era=era,
            era_start_slot=current.current_start.bound_slot,
            era_start_epoch=current.current_start.bound_epoch,
            epoch_size=ledger_cfg.shape.eras[era].era_epoch_size,
            interim_globals=interim,
        )
        pool_distrs: dict[int, PoolDistr] = {}
        if era in _PRAOS_ERAS:
            nes = held.state.shelley_ledger_state
            pool_distrs[nes.nes_el + 1] = new_epoch_pool_distr(nes.nes_es)
        with self._journal_lock:
            self._ext_ledger_state = ext
            self._held = held
            self._pool_distrs = pool_distrs
        logger.info(
            "Ledger view source: %s ledger state at epoch %s, tip slot %s",
            era.name,
            held.epoch if era in _PRAOS_ERAS else "-",
            held.state.ledger_tip_slot() if era in _PRAOS_ERAS else "-",
            extra={"event": "kernel.ledger_state", "era": era.name},
        )

    def ledger_view(self, slot: int) -> PraosLedgerView:
        """The Praos ledger view for ``slot``: ``getLedgerView``'s ``forecastFor``.

        From the held state's tip slot up to (excluding) ``maxFor``, the stability
        window after it, this is exactly ``forecastFor (ledgerViewForecastAt cfg
        (ledgerState unticked)) slot`` under the HFC-completed config: the
        ``currentForecast`` at the tip, and ``futureForecast`` (the ledger's TICKF)
        after it, which in the next epoch installs the mark's pool distribution and
        the next epoch's protocol parameters.

        TICKF: ``transitionRules`` of ``STS (TICKF era)`` (cardano-ledger Conway
        Rules/Tickf.hs:22-66).

        Past ``maxFor`` Haskell exits with ``OutsideForecastRange``; vibe-node follows
        the interim of decision D-I2 instead, because the held state is not advanced
        by block application (M7.4.25, M7.6.9) and the caller still applies the
        range bound of the chain's tip, as the forge loop does with ``bcPrevPoint``:

        * a slot of the held epoch or the next one: the same TICKF view, run with
          the interim ``Globals`` (the current era unbounded), so the pool
          distribution and the TICKF parameters of that epoch;
        * a slot of a later epoch: the held state's view with the exact pool
          distribution recorded for that epoch by the epoch-boundary hook
          (:meth:`rotate_snapshots`); the size limits and protocol version stay the
          held state's (no ledger rule forecasts them that far).

        Raises:
            OutsideForecastRange: never (the interim answers past ``maxFor``); kept
                in the module's API for callers of the library forecast.
            NoHeldLedgerView: no held state, a non-Praos era, a slot before the
                held tip, or no pool distribution for a later epoch.

        Haskell: ``getLedgerView`` (ouroboros-consensus-diffusion
        Ouroboros/Consensus/NodeKernel/Forge.hs:325-352); ``ledgerViewForecastAt``
        and ``protocolLedgerView`` of the Praos instance
        (ouroboros-consensus-cardano Shelley/Ledger/SupportsProtocol.hs:79-127).
        """
        from vibe.cardano.consensus.shelley.ledger import TickedShelleyLedgerState

        with self._journal_lock:
            held = self._held
            pool_distrs = self._pool_distrs
        if held is None:
            raise NoHeldLedgerView(slot, "no ledger state is held")
        if held.era not in _PRAOS_ERAS:
            raise NoHeldLedgerView(
                slot, f"the held state is in {held.era.name}, not a Praos era (M7.3.18)"
            )
        st = held.state
        forecast = ledger_view_forecast_at(held.cfg, st)
        at = forecast.forecast_at
        if not isinstance(at, Origin) and slot < at:
            raise NoHeldLedgerView(slot, f"before the held ledger tip at slot {at}")
        try:
            return forecast.forecast_for(slot)
        except OutsideForecastRange:
            pass  # the interim of decision D-I2
        epoch = held.epoch_of(slot)
        if epoch <= held.epoch + 1:
            return _tickf_view(held.interim_globals, slot, st.shelley_ledger_state)
        pool_distr = pool_distrs.get(epoch)
        if pool_distr is None:
            raise NoHeldLedgerView(slot, f"no pool distribution is known for epoch {epoch}")
        ticked = TickedShelleyLedgerState(
            st.shelley_ledger_tip, st.shelley_ledger_transition, st.shelley_ledger_state
        )
        view = protocol_ledger_view(held.cfg, ticked)
        return dataclasses.replace(view, plv_pool_distr=pool_distr)

    def leader_stake_unproven(self, slot: int) -> UnprovenLeaderStake | None:
        """The forge's fail-closed gate: ``None`` when the slot's leader-check stake is Haskell's.

        DELIBERATE DIVERGENCE (M7.3.16c, Elder's decision of 2026-12-26: skip a slot
        whenever its stake cannot come straight from the ledger state the node holds;
        liveness only, deleted at C2 with the genesis seed, M7.8.18 deleting the
        legacy copy). Haskell's forge reads ``plvPoolDistr`` of the ledger view
        forecast from the ledger state at ``bcPrevPoint`` (``getLedgerView``,
        NodeKernel/Forge.hs:325-352; ``checkIsLeader``, Protocol/Praos.hs:408-430,
        541-561), which is always the ledger's ``nesPd``. vibe-node's
        :meth:`ledger_view` reads it from the held ``ExtLedgerState`` for the held
        epoch and the next one, and from the epoch-boundary hook's pool distribution,
        built from the legacy stake copy, after that. So the gate passes exactly:

        * a slot of a Praos era whose epoch is at most one after the held state's:
          the held state's ``nesPd``, or its ``ssStakeMarkPoolDistr``, which NEWEPOCH
          installs as the next ``nesPd`` (Conway Rules/NewEpoch.hs:178) and which no
          block of the held epoch can change;

        and refuses every other slot (no held state, a non-Praos held state, any
        epoch whose distribution would come from the legacy copy). The copy is never
        provably Haskell's, not even epoch 2 of a genesis start: it has no reward
        accounting (rewards reach the mark from epoch 3 of a genesis start), the
        Arrow LedgerDB of an empty start holds no genesis UTxO so a spent genesis
        output is never debited from it, and the boundary hook rotates after the
        new epoch's first block is applied where Haskell's SNAP runs in TICK before
        it (``docs/specs/gaps/consensus.md``, "the forge fails closed when its
        leader-check stake is not the ledger's").

        Never raises: an error while deciding is itself unproven. Read by the forge
        loop only; chain-sync and validation do not read the ledger view.
        """
        try:
            with self._journal_lock:
                held = self._held
            if held is None:
                return UnprovenLeaderStake(slot, -1, "no ledger state is held")
            epoch = held.epoch_of(slot)
            if held.era in _PRAOS_ERAS and epoch <= held.epoch + 1:
                return None
            return UnprovenLeaderStake(
                slot,
                epoch,
                f"the leader-check stake of epoch {epoch} would come from the legacy stake "
                "copy, not from the held ledger state (held epoch "
                f"{held.epoch if held.era in _PRAOS_ERAS else '-'}, era {held.era.name})",
            )
        except Exception as exc:  # never raise: an undecidable slot is not ours
            return UnprovenLeaderStake(slot, -1, f"the gate could not decide: {exc!r}")

    # ------------------------------------------------------------------
    # Protocol parameters
    # ------------------------------------------------------------------

    def init_protocol_params(self, params: dict[str, Any]) -> None:
        self._protocol_params = dict(params)

    def queue_param_update(self, update: dict[str, Any]) -> None:
        self._pending_param_updates.append(update)

    def apply_pending_updates(self) -> None:
        for update in self._pending_param_updates:
            self._protocol_params.update(update)
        count = len(self._pending_param_updates)
        self._pending_param_updates.clear()
        if count:
            logger.info(
                "Applied %d protocol parameter updates",
                count,
                extra={"event": "params.updated", "update_count": count},
            )

    # ------------------------------------------------------------------
    # Phase 2B: snapshot rotation and rollback unwind
    # ------------------------------------------------------------------

    async def rotate_snapshots(self, epoch: int) -> None:
        """Rotate the SnapShots ring at an epoch boundary, and record the next epoch's stake.

        Implements the two-epoch-lag: ``mark -> set -> go``. Promotes
        ``future_pools`` BEFORE taking the mark snapshot (Haskell SNAP
        semantics), calls :func:`take_mark_snapshot` and
        :func:`~vibe.cardano.consensus.snap.mark_pool_distr` off the asyncio
        main loop via ``run_in_executor`` (10-50 ms on mainnet delegation set
        sizes) and pure-rotates the ring.

        The mark's exact ``PoolDistr`` (``calculatePoolDistr``, SnapShots.hs:647-667)
        is the ``nesPd`` NEWEPOCH installs at the *next* boundary
        (``ssStakeMarkPoolDistr``, Conway Rules/NewEpoch.hs:178), so it is recorded
        for ``epoch + 1`` in the per-epoch pool distributions :meth:`ledger_view`
        reads. An epoch whose distribution is already held (the one after the held
        ``NewEpochState``, exact from it) keeps it. This is the interim source of
        decision D-I2: its input is the legacy stake copy, exact only as far as
        that copy is (M7.4.23a, M7.4.15b, M7.4.25 / M7.6.9).

        A synthetic :class:`StakeJournalEntry` is appended (slot=epoch*
        ``epoch_length``, virtual) recording the PRE-rotation ring and the
        PRE-rotation pool distributions so a rollback that crosses the
        boundary can restore both.

        Args:
            epoch: The epoch number that just started.
        """
        import asyncio

        loop = asyncio.get_event_loop()

        # 1) Promote future_pools BEFORE taking the mark snapshot so the
        #    snapshot sees the POST-promotion pool_params (Haskell SNAP).
        promote_future_pools(self._delegation_state)

        # 2) Heavy compute off-loaded to executor (~10-50 ms on mainnet).
        try:
            new_mark = await loop.run_in_executor(
                None,
                take_mark_snapshot,
                self._cred_stakes,
                self._delegation_state,
            )
            new_mark_pool_distr = await loop.run_in_executor(
                None,
                mark_pool_distr,
                self._cred_stakes,
                self._delegation_state,
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.error("take_mark_snapshot failed: %s", exc)
            return

        # Mutation + journal append serialised by _journal_lock so a
        # concurrent unwind_journal cannot interleave with the ring +
        # pool-distribution publication.
        with self._journal_lock:
            # 3) Capture the PRE-rotation ring + pool distributions --
            #    these are what we need to restore on rollback.
            prev_ring = self._snapshots
            prev_pool_distrs = self._pool_distrs

            # 4) Pure rotation: new ring is (new_mark, prev.mark, prev.set).
            new_ring = _rotate_snapshots_pure(prev_ring, new_mark)

            # 5) Assign the NEW ring as-is (object identity matters --
            #    tests assert ``kernel._snapshots is post_ring``).
            self._snapshots = new_ring

            # 6) The next epoch's exact pool distribution (one new dict,
            #    published with a single assignment). Epochs before this one
            #    are no longer read.
            pool_distrs = {e: pd for e, pd in prev_pool_distrs.items() if e >= epoch}
            pool_distrs.setdefault(epoch + 1, new_mark_pool_distr)
            self._pool_distrs = pool_distrs

            # Diagnostic: the totals per epoch boundary, so boot-time replay
            # can be cross-checked against Haskell's stake snapshot queries.
            next_pd = pool_distrs[epoch + 1]
            logger.info(
                "rotate_snapshots epoch=%d: next-epoch pools=%d total_active=%d "
                "ring(mark_total=%d, set_total=%d, go_total=%d)",
                epoch,
                len(next_pd.un_pool_distr),
                next_pd.pd_total_active_stake.un_non_zero.un_coin,
                new_ring.mark.total_stake,
                new_ring.set.total_stake,
                new_ring.go.total_stake,
            )

            # 8) Advance rotation counter and append journal entry.
            self._snapshots_rotated_since_bootstrap += 1

            # Determine the slot for the synthetic boundary entry. The
            # epoch_length protocol parameter may not always be set on
            # bootstrap; fall back to 0 if missing.
            epoch_length = int(self._protocol_params.get("epoch_length", 0) or 0)
            entry = StakeJournalEntry(
                slot=epoch * epoch_length if epoch_length else -1,
                block_hash=b"",
                epoch=epoch,
                consumed_deltas=[],
                created_deltas=[],
                cert_delta=None,
                rotated_snapshot=prev_ring,
                prev_pool_distrs=prev_pool_distrs,
            )
            self._stake_journal.append(entry)

    async def unwind_journal(self, depth: int) -> None:
        """Reverse the last ``depth`` ledger mutations recorded in the journal.

        Pops up to ``depth`` entries from ``_stake_journal`` and applies
        their inverse deltas to ``_cred_stakes``, ``_delegation_state``,
        ``_snapshots``, and the per-epoch pool distributions. Operates under
        ``_journal_lock`` to serialise with concurrent appends.

        The journal protects ONLY the in-memory kernel state. The
        underlying ``LedgerDB`` rollback (Arrow table truncation) is
        the caller's responsibility.

        Args:
            depth: Number of entries to pop and invert. Clamped to the
                current journal size.
        """
        with self._journal_lock:
            actual = min(depth, len(self._stake_journal))
            for _ in range(actual):
                entry = self._stake_journal.pop()

                # 1) Reverse UTxO deltas: swap consumed <-> created.
                #    Forward apply credited created_deltas and debited
                #    consumed_deltas, so the inverse credits the
                #    consumed and debits the created.
                for cred, value in entry.created_deltas:
                    if cred is None:
                        continue
                    cur = self._cred_stakes.get(cred, 0)
                    new = cur - int(value)
                    if new <= 0:
                        self._cred_stakes.pop(cred, None)
                    else:
                        self._cred_stakes[cred] = new
                for cred, value in entry.consumed_deltas:
                    if cred is None:
                        continue
                    self._cred_stakes[cred] = self._cred_stakes.get(cred, 0) + int(value)

                # 2) Reverse cert delta (swap added <-> removed,
                #    negate reward_changes, drop future_pool_writes).
                if entry.cert_delta is not None:
                    delta = entry.cert_delta
                    for cred in delta.added_delegations:
                        self._delegation_state.delegations.pop(cred, None)
                    for cred, pool in delta.removed_delegations.items():
                        self._delegation_state.delegations[cred] = pool
                    for cred, reward_delta in delta.reward_changes.items():
                        cur = self._delegation_state.rewards.get(cred, 0)
                        self._delegation_state.rewards[cred] = cur - int(reward_delta)
                    for pool_id in delta.added_pools:
                        self._delegation_state.pools.pop(pool_id, None)
                    for pool_id, params in delta.removed_pools.items():
                        self._delegation_state.pools[pool_id] = params  # type: ignore[assignment]
                    # future_pool_writes were queued but never promoted
                    # (promote_future_pools runs at the next boundary),
                    # so drop them.
                    if hasattr(self._delegation_state, "future_pools"):
                        for pool_id in delta.future_pool_writes:
                            self._delegation_state.future_pools.pop(pool_id, None)

                # 3) Restore snapshot ring (object identity preserved
                #    -- tests assert ``kernel._snapshots is pre_ring``).
                if entry.rotated_snapshot is not None:
                    self._snapshots = entry.rotated_snapshot
                    self._snapshots_rotated_since_bootstrap = max(
                        0,
                        self._snapshots_rotated_since_bootstrap - 1,
                    )

                # 4) Restore the per-epoch pool distributions (one assignment).
                if entry.prev_pool_distrs is not None:
                    self._pool_distrs = entry.prev_pool_distrs
