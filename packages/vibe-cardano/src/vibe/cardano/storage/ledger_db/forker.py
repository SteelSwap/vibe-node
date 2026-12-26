"""Validating a fork through a forker: ``validate``, ``switch``, ``applyBlock`` and friends.

Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs,
pin ``release-ouroboros-consensus-5.5.0.0``; line numbers below refer to that file).
The record and value types are in the contract
:mod:`vibe.cardano.storage.ledger_db.api`; this module holds the functions and
the forker trace types.

**The ``ApplyBlock`` dictionary.** Haskell resolves ``ApplyBlock l blk`` and
``GetTip l`` by type class. Here the ledger configuration passed as
``LedgerDbCfg.ledger_db_cfg`` (and so ``ValidateArgs.validate_config``) *is*
the dictionary: an object satisfying :class:`ApplyBlock`, closing over the
real ``LedgerCfg``. Haskell's ``Except (LedgerErr l blk)`` is an exception of
type ``ledger_error``; any other exception is a bug and propagates.

Blocks and headers satisfy :class:`vibe.cardano.network.block.HasHeader`.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from vibe.cardano.consensus.block.real_point import (
    RealPoint,
    block_real_point,
    header_real_point,
)
from vibe.cardano.core_types import TxIn
from vibe.cardano.network.block import HasHeader, PointOrOrigin
from vibe.cardano.storage.ledger_db.api import (
    AnnLedgerError,
    ComputeLedgerEvents,
    Diff,
    Forker,
    PointTooOld,
    ResolveBlock,
    StartedPushingBlockToTheLedgerDb,
    SuccessForkerAction,
    TraceValidateEvent,
    ValidateArgs,
    ValidateExceededRollBack,
    ValidateLedgerError,
    ValidateResult,
    ValidateSuccessful,
)

__all__ = [
    "Ap",
    "ApplyBlock",
    "ApplyRef",
    "ApplyVal",
    "ForkerClose",
    "ForkerKey",
    "ForkerOpen",
    "ForkerPush",
    "ForkerRangeReadTables",
    "ForkerReadStatistics",
    "ForkerReadTables",
    "ForkerWasCommitted",
    "ReapplyRef",
    "ReapplyVal",
    "TraceForkerEvent",
    "TraceForkerEventWithKey",
    "apply_block",
    "apply_then_push",
    "apply_then_push_many",
    "switch",
    "to_real_point",
    "validate",
]


# --- The ApplyBlock / GetTip dictionary ---------------------------------------------


class ApplyBlock[L, Blk](Protocol):
    """``ApplyBlock l blk`` plus ``GetTip l`` and ``GetBlockKeySets blk``, as one object.

    ``values`` is the restriction of the tables to the block's keys
    (``l blk ValuesMK``); the result is the new state without tables and its
    diffs (``l blk DiffMK``), the tick's diffs prepended (``prependDiffs``).

    Haskell: ``Ouroboros.Consensus.Ledger.Abstract.ApplyBlock`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Ledger/Abstract.hs:87-144).
    """

    @property
    def ledger_error(self) -> type[Exception]:
        """The exception type of ``LedgerErr l blk``.

        Haskell: ``Ouroboros.Consensus.Ledger.Basics.LedgerErr`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Ledger/Basics.hs:174), as raised.
        """
        ...

    def get_tip(self, state: L) -> PointOrOrigin:
        """Haskell: ``Ouroboros.Consensus.Ledger.Basics.getTip`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Ledger/Basics.hs:60-64)."""
        ...

    def get_block_key_sets(self, blk: Blk) -> Collection[TxIn]:
        """Haskell: ``Ouroboros.Consensus.Ledger.Abstract.getBlockKeySets`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Ledger/Abstract.hs:146-149)."""
        ...

    def tick_then_apply(
        self, evs: ComputeLedgerEvents, blk: Blk, state: L, values: Mapping[TxIn, Any]
    ) -> tuple[L, Diff]:
        """Tick to the block's slot and apply it with full validation; raises ``ledger_error``.

        Haskell: ``Ouroboros.Consensus.Ledger.Abstract.tickThenApply`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Ledger/Abstract.hs:244-252).
        """
        ...

    def tick_then_reapply(
        self, evs: ComputeLedgerEvents, blk: Blk, state: L, values: Mapping[TxIn, Any]
    ) -> tuple[L, Diff]:
        """Tick and reapply a block known to be valid on this state; never raises.

        Haskell: ``Ouroboros.Consensus.Ledger.Abstract.tickThenReapply`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Ledger/Abstract.hs:254-262).
        """
        ...


# --- Forker trace events ---------------------------------------------------------


@dataclass(frozen=True, slots=True, order=True)
class ForkerKey:
    """Identifier of a forker in the trace; a ``Word16`` that wraps.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.ForkerKey`` (Forker.hs:138-142).
    """

    key: int


class ForkerWasCommitted:
    """Whether a closed forker had been committed.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.ForkerWasCommitted`` (Forker.hs:597-600).
    """

    COMMITTED = "ForkerWasCommitted"
    UNCOMMITTED = "ForkerWasUncommitted"


@dataclass(frozen=True, slots=True)
class ForkerOpen:
    """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.ForkerOpen`` (Forker.hs:588-589)."""


@dataclass(frozen=True, slots=True)
class ForkerReadTables:
    """Timing is not ported. Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.ForkerReadTables`` (Forker.hs:590)."""


@dataclass(frozen=True, slots=True)
class ForkerRangeReadTables:
    """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.ForkerRangeReadTables`` (Forker.hs:591)."""


@dataclass(frozen=True, slots=True)
class ForkerReadStatistics:
    """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.ForkerReadStatistics`` (Forker.hs:592)."""


@dataclass(frozen=True, slots=True)
class ForkerPush:
    """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.ForkerPush`` (Forker.hs:593)."""


@dataclass(frozen=True, slots=True)
class ForkerClose:
    """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.ForkerClose`` (Forker.hs:594)."""

    was_committed: str


type TraceForkerEvent = (
    ForkerOpen
    | ForkerReadTables
    | ForkerRangeReadTables
    | ForkerReadStatistics
    | ForkerPush
    | ForkerClose
)
"""Haskell: ``TraceForkerEvent`` (Forker.hs:588-595)."""


@dataclass(frozen=True, slots=True)
class TraceForkerEventWithKey:
    """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.TraceForkerEventWithKey`` (Forker.hs:584-586)."""

    key: ForkerKey
    event: TraceForkerEvent


# --- Ap --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ReapplyVal[Blk]:
    """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.ReapplyVal`` (Forker.hs:410-415)."""

    blk: Blk


@dataclass(frozen=True, slots=True)
class ApplyVal[Blk]:
    """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.ApplyVal`` (Forker.hs:410-415)."""

    blk: Blk


@dataclass(frozen=True, slots=True)
class ReapplyRef:
    """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.ReapplyRef`` (Forker.hs:410-415)."""

    point: RealPoint


@dataclass(frozen=True, slots=True)
class ApplyRef:
    """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.ApplyRef`` (Forker.hs:410-415)."""

    point: RealPoint


type Ap[Blk] = ReapplyVal[Blk] | ApplyVal[Blk] | ReapplyRef | ApplyRef
"""A block passed by value or by reference, to apply or to reapply. Haskell: ``Ap`` (Forker.hs:410-415)."""


def to_real_point(ap: Ap[Any]) -> RealPoint:
    """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.toRealPoint`` (Forker.hs:417-421)."""
    if isinstance(ap, (ReapplyVal, ApplyVal)):
        return block_real_point(ap.blk)
    return ap.point


# --- Applying blocks ---------------------------------------------------------------


def apply_block[L, Blk: HasHeader](
    evs: ComputeLedgerEvents,
    cfg: ApplyBlock[L, Blk],
    ap: Ap[Blk],
    fo: Forker[L],
    resolve: ResolveBlock[Blk],
) -> AnnLedgerError | tuple[L, Diff]:
    """Apply (or reapply) one block on the forker's tip; the error is annotated.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.applyBlock`` (Forker.hs:424-458).
    """
    if isinstance(ap, ReapplyRef):
        return apply_block(evs, cfg, ReapplyVal(resolve(ap.point)), fo, resolve)
    if isinstance(ap, ApplyRef):
        return apply_block(evs, cfg, ApplyVal(resolve(ap.point)), fo, resolve)
    b = ap.blk
    st = fo.forker_get_ledger_state()
    vals = fo.forker_read_tables(cfg.get_block_key_sets(b))
    if isinstance(ap, ReapplyVal):
        return cfg.tick_then_reapply(evs, b, st, vals)
    try:
        return cfg.tick_then_apply(evs, b, st, vals)
    except cfg.ledger_error as lerr:
        return AnnLedgerError(
            ann_ledger_base_ref=cfg.get_tip(st),
            ann_ledger_err_ref=block_real_point(b),
            ann_ledger_err=lerr,
        )


def apply_then_push[L, Blk: HasHeader](
    evs: ComputeLedgerEvents,
    cfg: ApplyBlock[L, Blk],
    ap: Ap[Blk],
    fo: Forker[L],
    resolve: ResolveBlock[Blk],
) -> AnnLedgerError | None:
    """Apply a block and, if it is valid, push the result to the forker.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.applyThenPush`` (Forker.hs:462-474).
    """
    res = apply_block(evs, cfg, ap, fo, resolve)
    if isinstance(res, AnnLedgerError):
        return res
    fo.forker_push(*res)
    return None


def apply_then_push_many[L, Blk: HasHeader](
    trace: Callable[[RealPoint], None],
    evs: ComputeLedgerEvents,
    cfg: ApplyBlock[L, Blk],
    aps: Sequence[Ap[Blk]],
    fo: Forker[L],
    resolve: ResolveBlock[Blk],
) -> AnnLedgerError | None:
    """Apply and push the blocks oldest first, stopping at the first invalid one.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.applyThenPushMany`` (Forker.hs:477-494).
    """
    for ap in aps:
        trace(to_real_point(ap))
        err = apply_then_push(evs, cfg, ap, fo, resolve)
        if err is not None:
            return err
    return None


# --- Validation ----------------------------------------------------------------------


def switch[L, Blk: HasHeader](
    with_forker_at_from_tip: Callable[[int, Callable[[Forker[L]], Any]], Any],
    evs: ComputeLedgerEvents,
    cfg: ApplyBlock[L, Blk],
    num_rollbacks: int,
    trace: Callable[[TraceValidateEvent], None],
    new_blocks: Sequence[Ap[Blk]],
    resolve: ResolveBlock[Blk],
    on_success: SuccessForkerAction[L],
) -> Any:
    """Roll back ``num_rollbacks`` blocks, push ``new_blocks``, run ``on_success`` if all are valid.

    Returns what ``with_forker_at_from_tip`` returns: a ``GetForkerError``,
    or the inner result (an :class:`AnnLedgerError` or ``None``).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.switch`` (Forker.hs:370-397).
    """

    def body(fo: Forker[L]) -> AnnLedgerError | None:
        start = to_real_point(new_blocks[0])
        goal = to_real_point(new_blocks[-1])
        err = apply_then_push_many(
            lambda pushing: trace(StartedPushingBlockToTheLedgerDb(start, goal, pushing)),
            evs,
            cfg,
            new_blocks,
            fo,
            resolve,
        )
        if err is not None:
            return err
        on_success(fo)
        return None

    return with_forker_at_from_tip(num_rollbacks, body)


def validate[L](evs: ComputeLedgerEvents, args: ValidateArgs[L, Any, Any]) -> ValidateResult:
    """Validate ``args.hdrs`` after rolling back ``args.num_rollbacks`` blocks.

    Blocks already in ``prev_applied`` are reapplied, those in ``block_cache``
    are used by value; afterwards the points of the valid prefix are added to
    the previously-applied set.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.validate`` (Forker.hs:299-366).
    """
    hdrs = list(args.hdrs)
    if not hdrs:
        raise ValueError("validate needs a non-empty list of headers (NonEmpty)")
    prev = args.prev_applied()
    aps: list[Ap[Any]] = []
    for hdr in hdrs:
        rp = header_real_point(hdr)
        blk = args.block_cache.get(hdr.get_header_fields().hash)
        if rp in prev:
            aps.append(ReapplyRef(rp) if blk is None else ReapplyVal(blk))
        else:
            aps.append(ApplyRef(rp) if blk is None else ApplyVal(blk))
    out = switch(
        args.with_forker_at_from_tip,
        evs,
        args.validate_config,
        args.num_rollbacks,
        args.trace,
        aps,
        args.resolve,
        args.on_success,
    )
    res: ValidateResult
    if isinstance(out, AnnLedgerError):
        res = ValidateLedgerError(out)
    elif isinstance(out, PointTooOld) and out.exceeded is not None:
        res = ValidateExceededRollBack(out.exceeded)
    elif out is None:
        res = ValidateSuccessful()
    else:
        raise AssertionError("Unreachable, validating will always rollback from the tip")
    points = [header_real_point(h) for h in hdrs]
    if isinstance(res, ValidateExceededRollBack):
        valid: list[RealPoint] = []
    elif isinstance(res, ValidateSuccessful):
        valid = points
    else:
        valid = []
        for p in points:
            if p == res.error.ann_ledger_err_ref:
                break
            valid.append(p)
    args.add_prev_applied(valid)
    return res
