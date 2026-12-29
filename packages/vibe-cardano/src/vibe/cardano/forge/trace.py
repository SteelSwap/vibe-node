"""``TraceForgeEvent``: the forge's trace events, their texts, severities and namespaces.

Implementation module (M7.8.15a, the ``TraceForgeEvent`` half of TRACE-1).

Haskell modules (ouroboros-consensus 5.5.0.0 at 88ae3dbc):

* ``Ouroboros.Consensus.Node.Tracers`` (``Tracers.hs`` = vendor/ouroboros-consensus/
  ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/
  Consensus/Node/Tracers.hs): ``data TraceForgeEvent`` (Tracers.hs:291-423) and
  ``TraceLabelCreds`` (Tracers.hs:454);
* ``Ouroboros.Consensus.Tracing.Consensus`` (``C`` = vendor/ouroboros-consensus/
  tracing/Ouroboros/Consensus/Tracing/Consensus.hs): ``forHuman``
  (C:1560-1644), ``namespaceFor`` (C:1699-1737), ``severityFor``
  (C:1739-1758), ``privacyFor`` (C:1760-1761), and the ``TraceLabelCreds``
  instances (C:116-136);
* ``Ouroboros.Consensus.Tracing.Render`` (``R`` = .../Tracing/Render.hs):
  ``renderPointAsPhrase`` (R:119-126), ``renderHeaderHash`` (R:137-139).

Only the constructors the forge loop can emit before the mempool is wired are
here; ``TraceForgeTickedLedgerState``, ``TraceForgingMempoolSnapshot`` and
``TraceAdoptionThreadDied`` are not (gap entry
"Forging — TraceForgeEvent is logged through stdlib logging" in
docs/specs/gaps/block_production.md). ``TraceSlotIsImmutable`` and
``TraceBlockFromFuture`` stay in the contract :mod:`vibe.cardano.forge.api`
(``mkCurrentBlockContext`` returns them) and are re-exported here.

The reason texts are GHC's derived ``Show`` of the Cardano hard fork values in
the Conway era, transcribed by hand (see :func:`show_forge_state_update_error`).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.protocol.hotkey import (
    KESCouldNotEvolve,
    KESInfo,
    KESKeyAlreadyPoisoned,
)
from vibe.cardano.consensus.protocol.praos import PraosCannotForgeKeyNotUsableYet
from vibe.cardano.forge.api import TraceBlockFromFuture, TraceSlotIsImmutable
from vibe.cardano.network.block import Point

__all__ = [
    "TraceAdoptedBlock",
    "TraceBlockContext",
    "TraceBlockFromFuture",
    "TraceDidntAdoptBlock",
    "TraceForgeStateUpdateError",
    "TraceForgedBlock",
    "TraceForgedInvalidBlock",
    "TraceLedgerState",
    "TraceLedgerView",
    "TraceNoLedgerState",
    "TraceNoLedgerView",
    "TraceNodeCannotForge",
    "TraceNodeIsLeader",
    "TraceNodeNotLeader",
    "TraceSlotIsImmutable",
    "TraceStartLeadershipCheck",
    "for_human",
    "for_human_label_creds",
    "namespace_for",
    "privacy_for",
    "render_header_hash",
    "render_point_as_phrase",
    "severity_for",
    "show_cannot_forge",
    "show_forge_state_update_error",
    "trace_forge_event",
]


# ---------------------------------------------------------------------------
# The constructors (Tracers.hs:291-423)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TraceStartLeadershipCheck:
    """``TraceStartLeadershipCheck SlotNo`` (Tracers.hs:292-295)."""

    slot: int


@dataclass(frozen=True, slots=True)
class TraceBlockContext:
    """``TraceBlockContext SlotNo BlockNo (Point blk)`` (Tracers.hs:324-332)."""

    slot: int
    block_no: int
    point: Any


@dataclass(frozen=True, slots=True)
class TraceNoLedgerState:
    """``TraceNoLedgerState SlotNo (Point blk)`` (Tracers.hs:333-344).

    No ledger state at ``point`` (``bcPrevPoint``): the chain switched away from
    it between ``getBlockContext`` and the forker (``forge``, NodeKernel/Forge.hs:72-93).
    """

    slot: int
    point: Any


@dataclass(frozen=True, slots=True)
class TraceLedgerState:
    """``TraceLedgerState SlotNo (Point blk)`` (Tracers.hs:345-351)."""

    slot: int
    point: Any


@dataclass(frozen=True, slots=True)
class TraceNoLedgerView:
    """``TraceNoLedgerView SlotNo OutsideForecastRange`` (Tracers.hs:351-358).

    ``err`` is :class:`vibe.cardano.consensus.forecast.OutsideForecastRange`.
    """

    slot: int
    err: Any


@dataclass(frozen=True, slots=True)
class TraceLedgerView:
    """``TraceLedgerView SlotNo`` (Tracers.hs:359-362)."""

    slot: int


@dataclass(frozen=True, slots=True)
class TraceForgeStateUpdateError:
    """``TraceForgeStateUpdateError SlotNo (ForgeStateUpdateError blk)`` (Tracers.hs:363-368).

    ``reason`` is the era's ``KESEvolutionError`` (``KESCouldNotEvolve`` or
    ``KESKeyAlreadyPoisoned``); its text is the Cardano hard fork value's.
    """

    slot: int
    reason: Any


@dataclass(frozen=True, slots=True)
class TraceNodeCannotForge:
    """``TraceNodeCannotForge SlotNo (CannotForge blk)`` (Tracers.hs:369-375).

    ``reason`` is the era's ``PraosCannotForge``.
    """

    slot: int
    reason: Any


@dataclass(frozen=True, slots=True)
class TraceNodeNotLeader:
    """``TraceNodeNotLeader SlotNo`` (Tracers.hs:376-379)."""

    slot: int


@dataclass(frozen=True, slots=True)
class TraceNodeIsLeader:
    """``TraceNodeIsLeader SlotNo`` (Tracers.hs:380-384)."""

    slot: int


@dataclass(frozen=True, slots=True)
class TraceForgedBlock:
    """``TraceForgedBlock SlotNo (Point blk) blk MempoolSize (MempoolMeasure blk)``
    (Tracers.hs:395-407).

    ``prev_point`` is the tip of the ledger state the block was forged on.
    The mempool size and measure are left out until the forge reads the
    mempool (MEMP-5); ``forHuman`` does not show them.
    """

    slot: int
    prev_point: Any
    block: Any


@dataclass(frozen=True, slots=True)
class TraceDidntAdoptBlock:
    """``TraceDidntAdoptBlock SlotNo blk`` (Tracers.hs:408-412)."""

    slot: int
    block: Any


@dataclass(frozen=True, slots=True)
class TraceForgedInvalidBlock:
    """``TraceForgedInvalidBlock SlotNo blk (ExtValidationError blk)`` (Tracers.hs:413-420).

    ``reason`` is the ``ExtValidationError`` ``getIsInvalidBlock`` gives for the
    block's hash (``addBlockToChainDB``, NodeKernel/Forge.hs:274-299).
    """

    slot: int
    block: Any
    reason: Any


@dataclass(frozen=True, slots=True)
class TraceAdoptedBlock:
    """``TraceAdoptedBlock SlotNo blk [Validated (GenTx blk)]`` (Tracers.hs:420-423)."""

    slot: int
    block: Any
    txs: tuple[Any, ...]


# ---------------------------------------------------------------------------
# Rendering (Render.hs)
# ---------------------------------------------------------------------------


def render_header_hash(header_hash: bytes) -> str:
    """Lower-case hex of the raw hash (``renderHeaderHash``, R:137-139)."""
    return header_hash.hex()


def render_point_as_phrase(point: Any) -> str:
    """``"genesis (origin)"`` or ``"<hash> at slot <n>"`` (``renderPointAsPhrase``, R:119-126)."""
    if isinstance(point, Point):
        return f"{render_header_hash(point.hash)} at slot {point.slot}"
    return "genesis (origin)"


def _block_hash(block: Any) -> bytes:
    """``blockHash blk`` of a forged block (:class:`vibe.cardano.forge.block.ForgedBlock`)."""
    inner = getattr(block, "block", block)
    return inner.block_hash


# ---------------------------------------------------------------------------
# GHC's derived Show of the reasons, as the Cardano hard fork block shows them
# ---------------------------------------------------------------------------

#: ``CardanoEras``: Byron, Shelley, Allegra, Mary, Alonzo, Babbage, Conway, ...
#: (ouroboros-consensus-cardano Cardano/Block.hs:246-257); vibe forges Conway.
_CONWAY_ERA_INDEX = 6


def _show_kes_period(p: int) -> str:
    """``KESPeriod`` shows through ``Quiet`` as ``KESPeriod n`` (cardano-ledger
    libs/cardano-protocol/src/Cardano/Protocol/TPraos/OCert.hs:80-82); as an
    argument (precedence 11) it is parenthesised.
    """
    return f"(KESPeriod {p})"


def _show_kes_info(i: KESInfo) -> str:
    """Derived record ``Show`` of ``KESInfo`` (HotKey.hs:61-72), at precedence 11."""
    return (
        f"(KESInfo {{kesStartPeriod = KESPeriod {i.kes_start_period}, "
        f"kesEndPeriod = KESPeriod {i.kes_end_period}, kesEvolution = {i.kes_evolution}}})"
    )


def _show_ns(wrapper: str, field: str, inner: str, era_index: int) -> str:
    """``show`` of an ``NS Wrap... xs`` in era ``era_index``: ``S (... (Z (Wrap {f = x})))``.

    ``OneEra*`` show their ``NS`` through ``LiftNS`` (HardFork/Combinator/
    Lifting.hs:85-91; AcrossEras.hs:666-668, 723); ``NS``'s derived ``Show`` gives
    ``S x`` and ``Z x`` with the argument at precedence 11; the ``Wrap*``
    newtypes derive record ``Show`` (TypeFamilyWrappers.hs:315-317), shown in
    parentheses at precedence 11, with the field at precedence 0.
    """
    text = f"Z ({wrapper} {{{field} = {inner}}})"
    for _ in range(era_index):
        text = f"S ({text})"
    return text


def show_forge_state_update_error(err: Any, era_index: int = _CONWAY_ERA_INDEX) -> str:
    """``show`` of ``ForgeStateUpdateError (CardanoBlock c)`` holding ``err``.

    ``ForgeStateUpdateError (HardForkBlock xs) = OneEraForgeStateUpdateError xs``
    (HardFork/Combinator/Forging.hs:73-77); the era's error is the derived
    positional ``Show`` of ``KESEvolutionError`` (HotKey.hs:125-138).
    """
    if isinstance(err, KESCouldNotEvolve | KESKeyAlreadyPoisoned):
        ctor = type(err).__name__
        inner = f"{ctor} {_show_kes_info(err.info)} {_show_kes_period(err.target_period)}"
    else:
        inner = repr(err)
    return _show_ns("WrapForgeStateUpdateError", "unwrapForgeStateUpdateError", inner, era_index)


def show_cannot_forge(reason: Any, era_index: int = _CONWAY_ERA_INDEX) -> str:
    """``show`` of ``CannotForge (CardanoBlock c)`` holding ``reason``.

    ``CannotForge (HardForkBlock xs) = OneEraCannotForge xs``
    (HardFork/Combinator/Forging.hs:44-47); the era's reason is the derived
    positional ``Show`` of ``PraosCannotForge`` (Protocol/Praos.hs:679-695).
    """
    if isinstance(reason, PraosCannotForgeKeyNotUsableYet):
        inner = (
            "PraosCannotForgeKeyNotUsableYet "
            f"{_show_kes_period(reason.current_kes_period)} "
            f"{_show_kes_period(reason.start_kes_period)}"
        )
    else:
        inner = repr(reason)
    return _show_ns("WrapCannotForge", "unwrapCannotForge", inner, era_index)


# ---------------------------------------------------------------------------
# LogFormatting / MetaTrace (Consensus.hs)
# ---------------------------------------------------------------------------

#: ``namespaceFor`` (C:1699-1737) and ``severityFor`` (C:1739-1758).
_META: dict[type, tuple[str, str]] = {
    TraceStartLeadershipCheck: ("StartLeadershipCheck", "Info"),
    TraceSlotIsImmutable: ("SlotIsImmutable", "Error"),
    TraceBlockFromFuture: ("BlockFromFuture", "Error"),
    TraceBlockContext: ("BlockContext", "Debug"),
    TraceNoLedgerState: ("NoLedgerState", "Error"),
    TraceLedgerState: ("LedgerState", "Debug"),
    TraceNoLedgerView: ("NoLedgerView", "Error"),
    TraceLedgerView: ("LedgerView", "Debug"),
    TraceForgeStateUpdateError: ("ForgeStateUpdateError", "Critical"),
    TraceNodeCannotForge: ("NodeCannotForge", "Error"),
    TraceNodeNotLeader: ("NodeNotLeader", "Info"),
    TraceNodeIsLeader: ("NodeIsLeader", "Info"),
    TraceForgedBlock: ("ForgedBlock", "Info"),
    TraceDidntAdoptBlock: ("DidntAdoptBlock", "Error"),
    TraceForgedInvalidBlock: ("ForgedInvalidBlock", "Error"),
    TraceAdoptedBlock: ("AdoptedBlock", "Info"),
}

_LEVELS = {
    "Debug": logging.DEBUG,
    "Info": logging.INFO,
    "Error": logging.ERROR,
    "Critical": logging.CRITICAL,
}


def namespace_for(ev: Any) -> tuple[str, ...]:
    """``namespaceFor``: ``Namespace [] [<name>]`` (C:1699-1737)."""
    return (_META[type(ev)][0],)


def severity_for(ev: Any) -> str:
    """``severityFor`` (C:1739-1758)."""
    return _META[type(ev)][1]


def privacy_for(ev: Any) -> str:
    """``privacyFor``: ``ForgeStateUpdateError`` is ``Confidential``, the rest ``Public`` (C:1760-1761)."""
    return "Confidential" if isinstance(ev, TraceForgeStateUpdateError) else "Public"


def for_human(ev: Any) -> str:
    """``forHuman`` of ``TraceForgeEvent`` (C:1560-1644)."""
    match ev:
        case TraceStartLeadershipCheck(slot):
            return f"Checking for leadership in slot {slot}"
        case TraceSlotIsImmutable(slot, point, block_no):
            return (
                "Couldn't forge block because current slot is immutable: immutable tip: "
                f"{render_point_as_phrase(point)}, immutable tip block no: {block_no}, "
                f"current slot: {slot}"
            )
        case TraceBlockFromFuture(current_slot, tip_slot):
            return (
                "Couldn't forge block because current tip is in the future: "
                f"current tip slot: {tip_slot}, current slot: {current_slot}"
            )
        case TraceBlockContext(slot, block_no, point):
            return (
                f"New block will fit onto: tip: {render_point_as_phrase(point)}, "
                f"tip block no: {block_no}, current slot: {slot}"
            )
        case TraceNoLedgerState(slot, point):
            return (
                f"Could not obtain ledger state for point {render_point_as_phrase(point)}, "
                f"current slot: {slot}"
            )
        case TraceLedgerState(slot, point):
            return (
                f"Obtained a ledger state for point {render_point_as_phrase(point)}, "
                f"current slot: {slot}"
            )
        case TraceNoLedgerView(slot, _err):
            return f"Could not obtain ledger view for slot {slot}"
        case TraceLedgerView(slot):
            return f"Obtained a ledger view for slot {slot}"
        case TraceForgeStateUpdateError(slot, reason):
            return (
                f"Updating the forge state in slot {slot} failed because: "
                f"{show_forge_state_update_error(reason)}"
            )
        case TraceNodeCannotForge(slot, reason):
            return (
                f"We are the leader in slot {slot}, but we cannot forge because: "
                f"{show_cannot_forge(reason)}"
            )
        case TraceNodeNotLeader(slot):
            return f"Not leading slot {slot}"
        case TraceNodeIsLeader(slot):
            return f"Leading slot {slot}"
        case TraceForgedBlock(slot, _prev, _block):
            return f"Forged block in slot {slot}"
        case TraceDidntAdoptBlock(slot, _block):
            return f"Didn't adopt forged block in slot {slot}"
        case TraceForgedInvalidBlock(slot, _block, reason):
            return f"Forged invalid block in slot {slot}, reason: {reason!r}"
        case TraceAdoptedBlock(slot, block, _txs):
            return f"Adopted block forged in slot {slot}: {render_header_hash(_block_hash(block))}"
    raise TypeError(f"not a TraceForgeEvent: {ev!r}")


def for_human_label_creds(label: str, ev: Any) -> str:
    """``forHuman (TraceLabelCreds creds a) = "With label " <> show creds <> ", " <> forHuman a``
    (C:120-121); ``show`` of a ``Text`` is double-quoted.
    """
    escaped = label.replace("\\", "\\\\").replace('"', '\\"')
    return f'With label "{escaped}", {for_human(ev)}'


def _slot_of(ev: Any) -> int:
    slot = getattr(ev, "slot", None)
    return ev.current_slot if slot is None else slot


def trace_forge_event(logger: logging.Logger, label: str, ev: Any) -> None:
    """``traceWith forgeEventTracer (TraceLabelCreds label ev)`` through stdlib logging.

    The message is ``forHuman`` of the ``TraceLabelCreds`` value; the level is
    ``severityFor`` (Debug, Info, Error, Critical map to the ``logging`` levels
    of the same name). ``extra`` carries the namespace (``event``), the slot and
    the label (``creds``, the ``"credentials"`` field of ``forMachine``,
    C:117-118).

    Haskell: the ``trace`` of ``forge`` (Forge.hs:72-76).
    """
    level = _LEVELS[severity_for(ev)]
    if not logger.isEnabledFor(level):
        return
    extra: dict[str, Any] = {"event": namespace_for(ev)[0], "slot": _slot_of(ev), "creds": label}
    if isinstance(ev, TraceNoLedgerView):
        # Haskell's forMachine and forHuman both drop the reason (C:1454-1458,
        # C:1594-1595); vibe keeps the OutsideForecastRange in ``err`` for the
        # log readers (vibe-only, an extra field).
        extra["err"] = ev.err
    logger.log(level, "%s", for_human_label_creds(label, ev), extra=extra)
