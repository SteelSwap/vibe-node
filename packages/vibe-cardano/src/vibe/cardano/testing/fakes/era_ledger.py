"""``EnvelopeOnlyEraLedger``: a fake era ledger that applies every block without the ledger rules.

**Tests only; never on a live path** (rework plan §2.4). Conway's real era
ledger (:data:`vibe.cardano.consensus.shelley.ledger.CONWAY_LEDGER`, plan module
4.25) needs a block with its body and a real ``NewEpochState``. A test whose
blocks are headers only (the preview header fixtures) or whose state is a
golden of another chain, and which exercises only the HFC and ``ExtLedgerState``
dispatch, ordering and envelope, installs this fake with
:func:`~vibe.cardano.consensus.hardfork.combinator.ledger.with_era_ledgers`. No
module under ``src`` outside ``vibe.cardano.testing`` imports it
(``tests/consensus/test_ext_ledger_tick_apply.py`` checks it). It replaces the
``ReapplyOnlyEraLedger`` placeholder that plan module 3.13b put in the HFC
package; 4.25 moved it here when the real rules replaced it as a whole.

What it keeps from Haskell is the consensus envelope of the Shelley-based
``IsLedger``/``ApplyBlock`` instances; what it drops is the ledger rules:

* tick: ``untickedShelleyLedgerTip`` is the state's tip, and
  ``shelleyAfterVoting`` resets to 0 when ``slot`` is in a later epoch than the
  tip (``isNewEpoch``); the ``NewEpochState`` is **not** run through ``TICK``
  (``SL.applyTick``), so no epoch boundary work happens; the ticked tables are
  ``emptyLedgerTables`` (``None``), as Haskell's;
* apply: the new tip is the block's slot, block number and hash, and
  ``shelleyAfterVoting`` counts the block when its slot is at or after the
  voting deadline (``startOfNextEpoch - 2 * stabilityWindow``); the
  ``NewEpochState`` is **not** run through ``BBODY`` (``SL.applyBlockEither``),
  so nothing is validated and nothing in the ledger state changes; the tables
  handed in come back unchanged. It never returns a ``LedgerErr``.

Its results are therefore not Haskell's for any block that changes the ledger
state. A test that uses it is not verified against Haskell (see the package
docstring).

Haskell: ``IsLedger LedgerState (ShelleyBlock proto era)``
``applyChainTickLedgerResult`` and ``ApplyBlock``'s ``applyHelper``
(vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Ledger.hs:538-577,
:586-721).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.ledger.extended import ComputeLedgerEvents, LedgerResult
from vibe.cardano.consensus.protocol.praos import is_new_epoch
from vibe.cardano.consensus.shelley.ledger import (
    ShelleyLedgerConfig,
    ShelleyLedgerState,
    ShelleyTip,
    ShelleyTransitionInfo,
    TickedShelleyLedgerState,
)
from vibe.cardano.ledger.small_steps import ValidationPolicy
from vibe.cardano.network.block import ORIGIN

__all__ = ["EnvelopeOnlyEraLedger"]

_log = logging.getLogger(__name__)
_WORD64_MAX = (1 << 64) - 1
_WARNED: set[str] = set()


def _header_fields(blk: Any) -> Any:
    """``blockSlot``, ``blockNo`` and ``blockHash`` of the block, through its header."""
    return blk.get_header().get_header_fields()


@dataclass(frozen=True, slots=True)
class EnvelopeOnlyEraLedger:
    """An :class:`~vibe.cardano.consensus.hardfork.combinator.ledger.EraLedger` that never
    rejects and never changes the ``NewEpochState`` (see the module docstring).

    ``name`` names the era in the warning logged once per name, on first use.
    """

    name: str

    def _warn(self) -> None:
        if self.name in _WARNED:
            return
        _WARNED.add(self.name)
        _log.warning(
            "EnvelopeOnlyEraLedger(%s): applying blocks without the ledger rules "
            "(test fake; never live)",
            self.name,
        )

    def apply_chain_tick_ledger_result(
        self, evs: ComputeLedgerEvents, cfg: ShelleyLedgerConfig, slot: int, st: ShelleyLedgerState
    ) -> LedgerResult[TickedShelleyLedgerState]:
        """The tick envelope (LL:541-577) around an unticked ``NewEpochState``."""
        self._warn()
        tip = st.shelley_ledger_tip
        reference = ORIGIN if tip is None else tip.shelley_tip_slot_no
        ei = cfg.shelley_ledger_globals.epoch_info
        transition = (
            ShelleyTransitionInfo(0)
            if is_new_epoch(ei, reference, slot)  # type: ignore[arg-type]
            else st.shelley_ledger_transition
        )
        return LedgerResult(
            (),
            TickedShelleyLedgerState(
                unticked_shelley_ledger_tip=tip,
                ticked_shelley_ledger_transition=transition,
                ticked_shelley_ledger_state=st.shelley_ledger_state,
                ticked_shelley_ledger_tables=None,
            ),
        )

    def apply_block_ledger_result_with_validation(
        self,
        policy: ValidationPolicy,
        evs: ComputeLedgerEvents,
        cfg: ShelleyLedgerConfig,
        blk: Any,
        st: TickedShelleyLedgerState,
    ) -> LedgerResult[ShelleyLedgerState]:
        """``applyHelper``'s envelope (LL:639-721) around an unchanged ``NewEpochState``."""
        self._warn()
        fields = _header_fields(blk)
        globals_ = cfg.shelley_ledger_globals
        ei = globals_.epoch_info
        start_of_next_epoch = ei.epoch_info_first(ei.epoch_info_epoch(fields.slot) + 1)  # type: ignore[attr-defined]
        # subSlots: ``assert (x >= n)`` is compiled out of release builds, so a
        # negative difference wraps as Word64 (History/Util.hs:25-26).
        voting_deadline = (start_of_next_epoch - 2 * globals_.stability_window) & _WORD64_MAX
        after = st.ticked_shelley_ledger_transition.shelley_after_voting
        if fields.slot >= voting_deadline:
            after += 1
        return LedgerResult(
            (),
            ShelleyLedgerState(
                shelley_ledger_tip=ShelleyTip(fields.slot, fields.block_no, bytes(fields.hash)),
                shelley_ledger_state=st.ticked_shelley_ledger_state,
                shelley_ledger_transition=ShelleyTransitionInfo(after),
                shelley_ledger_tables=st.ticked_shelley_ledger_tables,
            ),
        )
