"""The hard fork history: era parameters, era summaries, time queries and ``EpochInfo``.

Haskell: ``Ouroboros.Consensus.HardFork.History``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/HardFork/History.hs), which re-exports ``EraParams``,
``Summary``, ``Qry``, ``EpochInfo``, ``Caching`` and ``Util``. This package
re-exports the same names from its submodules (all of them contract modules),
so ``from vibe.cardano.consensus.hardfork.history import EpochInfo`` works as
``History.EpochInfo`` does in Haskell. ``Caching`` (``RunWithCachedSummary``)
is ported by plan module 3.17 (part 3.17a); ``Util`` (``addSlots``,
``countEpochs`` …) is internal to plan module 3.4.

Contract module (rework plan §2.2, S3b row). Implementation: plan module 3.4
(m7.3.4-hfc-history).
"""

from vibe.cardano.consensus.hardfork.history.caching import (
    RunWithCachedSummary,
    run_with_cached_summary,
)
from vibe.cardano.consensus.hardfork.history.epoch_info import (
    EpochInfo,
    FixedEpochInfo,
    dummy_epoch_info,
    epoch_info_range,
    fixed_epoch_info,
    interpreter_to_epoch_info,
    summary_to_epoch_info,
)
from vibe.cardano.consensus.hardfork.history.era_params import (
    UNSAFE_INDEFINITE_SAFE_ZONE,
    EraParams,
    SafeZone,
    StandardSafeZone,
    UnsafeIndefiniteSafeZone,
    default_era_params,
)
from vibe.cardano.consensus.hardfork.history.qry import (
    Interpreter,
    PastHorizonException,
    Qry,
    epoch_to_size,
    epoch_to_slot,
    epoch_to_slot_,
    interpret_query,
    mk_interpreter,
    run_query,
    run_query_era_indexed,
    slot_to_epoch,
    slot_to_epoch_,
    slot_to_genesis_window,
    slot_to_slot_length,
    slot_to_wallclock,
    unsafe_extend_safe_zone,
    wallclock_to_slot,
)
from vibe.cardano.consensus.hardfork.history.summary import (
    INIT_BOUND,
    Bound,
    EraEnd,
    EraSummary,
    Shape,
    Summary,
    Transitions,
    invariant_summary,
    mk_era_end,
    mk_upper_bound,
    never_forks_summary,
    slot_to_epoch_bound,
    summarize,
    summary_bounds,
)

__haskell_api__ = "Ouroboros.Consensus.HardFork.History"

__all__ = [
    "INIT_BOUND",
    "UNSAFE_INDEFINITE_SAFE_ZONE",
    "Bound",
    "EpochInfo",
    "EraEnd",
    "EraParams",
    "EraSummary",
    "FixedEpochInfo",
    "Interpreter",
    "PastHorizonException",
    "Qry",
    "RunWithCachedSummary",
    "SafeZone",
    "Shape",
    "StandardSafeZone",
    "Summary",
    "Transitions",
    "UnsafeIndefiniteSafeZone",
    "default_era_params",
    "dummy_epoch_info",
    "epoch_info_range",
    "epoch_to_size",
    "epoch_to_slot",
    "epoch_to_slot_",
    "fixed_epoch_info",
    "interpret_query",
    "interpreter_to_epoch_info",
    "invariant_summary",
    "mk_era_end",
    "mk_interpreter",
    "mk_upper_bound",
    "never_forks_summary",
    "run_query",
    "run_query_era_indexed",
    "run_with_cached_summary",
    "slot_to_epoch",
    "slot_to_epoch_",
    "slot_to_epoch_bound",
    "slot_to_genesis_window",
    "slot_to_slot_length",
    "slot_to_wallclock",
    "summarize",
    "summary_bounds",
    "summary_to_epoch_info",
    "unsafe_extend_safe_zone",
    "wallclock_to_slot",
]
