"""``TraceForgeEvent``: texts, severities, namespaces, privacy, transcribed from Haskell.

``C`` = vendor/ouroboros-consensus/tracing/Ouroboros/Consensus/Tracing/Consensus.hs
at 88ae3dbc: ``forHuman`` (C:1560-1644), ``namespaceFor`` (C:1699-1737),
``severityFor`` (C:1739-1758), ``privacyFor`` (C:1760-1761), and the
``TraceLabelCreds`` instance (C:116-132), which prefixes ``With label <show
label>, `` and casts the namespace. ``R`` = .../Tracing/Render.hs:
``renderPointAsPhrase`` (R:119-126) and ``renderHeaderHash`` (R:137-139, lower
case hex).

The reason texts are GHC's derived ``Show`` of the Cardano hard fork value in
the Conway era (``CardanoEras`` index 6, ouroboros-consensus-cardano
Cardano/Block.hs:246-257): ``OneEraForgeStateUpdateError`` and
``OneEraCannotForge`` show their ``NS`` (``LiftNS``, HardFork/Combinator/
Lifting.hs:85-91; AcrossEras.hs:197-200, 666-668, 723), the ``Wrap*``
newtypes are derived records (TypeFamilyWrappers.hs:84-87, 315-317),
``KESInfo`` a derived record and ``KESEvolutionError`` derived positional
(Protocol/Ledger/HotKey.hs:61-72, 125-138), ``PraosCannotForge`` derived
positional (Protocol/Praos.hs:679-695) and ``KESPeriod`` shown through
``Quiet`` as ``KESPeriod n`` (cardano-ledger libs/cardano-protocol/src/Cardano/
Protocol/TPraos/OCert.hs:80-82). These strings are transcribed by hand, not
produced by an oracle (gap entry "Forging — TraceForgeEvent is logged through
stdlib logging").
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from vibe.cardano.consensus.forecast import OutsideForecastRange
from vibe.cardano.consensus.protocol.hotkey import (
    KESCouldNotEvolve,
    KESInfo,
    KESKeyAlreadyPoisoned,
)
from vibe.cardano.consensus.protocol.praos import PraosCannotForgeKeyNotUsableYet
from vibe.cardano.forge.trace import (
    TraceAdoptedBlock,
    TraceBlockContext,
    TraceBlockFromFuture,
    TraceDidntAdoptBlock,
    TraceForgedBlock,
    TraceForgedInvalidBlock,
    TraceForgeStateUpdateError,
    TraceLedgerState,
    TraceLedgerView,
    TraceNodeCannotForge,
    TraceNodeIsLeader,
    TraceNodeNotLeader,
    TraceNoLedgerState,
    TraceNoLedgerView,
    TraceSlotIsImmutable,
    TraceStartLeadershipCheck,
    for_human,
    namespace_for,
    privacy_for,
    render_point_as_phrase,
    severity_for,
    show_cannot_forge,
    show_forge_state_update_error,
    trace_forge_event,
)
from vibe.cardano.network.block import ORIGIN, Point

H = bytes(range(32))
HEX = H.hex()
BLOCK = SimpleNamespace(block=SimpleNamespace(block_hash=b"\xab" * 32))

COULD_NOT = KESCouldNotEvolve(KESInfo(9, 71, 61), 71)
SHOW_COULD_NOT = (
    "S (S (S (S (S (S (Z (WrapForgeStateUpdateError {unwrapForgeStateUpdateError = "
    "KESCouldNotEvolve (KESInfo {kesStartPeriod = KESPeriod 9, kesEndPeriod = KESPeriod 71, "
    "kesEvolution = 61}) (KESPeriod 71)})))))))"
)
NOT_YET = PraosCannotForgeKeyNotUsableYet(8, 9)
SHOW_NOT_YET = (
    "S (S (S (S (S (S (Z (WrapCannotForge {unwrapCannotForge = "
    "PraosCannotForgeKeyNotUsableYet (KESPeriod 8) (KESPeriod 9)})))))))"
)

# (event, forHuman, namespace, severity, the Consensus.hs lines)
CASES = [
    (
        TraceStartLeadershipCheck(5),
        "Checking for leadership in slot 5",
        "StartLeadershipCheck",
        "Info",
        "C:1560-1561, 1700-1701, 1739",
    ),
    (
        TraceSlotIsImmutable(50, Point(50, H), 9),
        "Couldn't forge block because current slot is immutable: immutable tip: "
        f"{HEX} at slot 50, immutable tip block no: 9, current slot: 50",
        "SlotIsImmutable",
        "Error",
        "C:1562-1569, 1702-1703, 1740",
    ),
    (
        TraceBlockFromFuture(49, 50),
        "Couldn't forge block because current tip is in the future: "
        "current tip slot: 50, current slot: 49",
        "BlockFromFuture",
        "Error",
        "C:1570-1575, 1704-1705, 1741",
    ),
    (
        TraceBlockContext(12, 7, Point(11, H)),
        f"New block will fit onto: tip: {HEX} at slot 11, tip block no: 7, current slot: 12",
        "BlockContext",
        "Debug",
        "C:1576-1583, 1706-1707, 1742",
    ),
    (
        TraceNoLedgerState(12, Point(11, H)),
        f"Could not obtain ledger state for point {HEX} at slot 11, current slot: 12",
        "NoLedgerState",
        "Error",
        "C:1584-1588, 1708-1709, 1743",
    ),
    (
        TraceLedgerState(12, Point(11, H)),
        f"Obtained a ledger state for point {HEX} at slot 11, current slot: 12",
        "LedgerState",
        "Debug",
        "C:1589-1593, 1710-1711, 1744",
    ),
    (
        TraceNoLedgerView(20, OutsideForecastRange(10, 15, 20)),
        "Could not obtain ledger view for slot 20",
        "NoLedgerView",
        "Error",
        "C:1594-1595, 1712-1713, 1745",
    ),
    (
        TraceLedgerView(20),
        "Obtained a ledger view for slot 20",
        "LedgerView",
        "Debug",
        "C:1596-1597, 1714-1715, 1746",
    ),
    (
        TraceForgeStateUpdateError(7100, COULD_NOT),
        f"Updating the forge state in slot 7100 failed because: {SHOW_COULD_NOT}",
        "ForgeStateUpdateError",
        "Critical",
        "C:1598-1602, 1716-1717, 1747",
    ),
    (
        TraceNodeCannotForge(899, NOT_YET),
        f"We are the leader in slot 899, but we cannot forge because: {SHOW_NOT_YET}",
        "NodeCannotForge",
        "Error",
        "C:1603-1607, 1718-1719, 1748",
    ),
    (
        TraceNodeNotLeader(3),
        "Not leading slot 3",
        "NodeNotLeader",
        "Info",
        "C:1608-1609, 1720-1721, 1749",
    ),
    (
        TraceNodeIsLeader(4),
        "Leading slot 4",
        "NodeIsLeader",
        "Info",
        "C:1610-1611, 1722-1723, 1750",
    ),
    (
        TraceForgedBlock(4, Point(3, H), BLOCK),
        "Forged block in slot 4",
        "ForgedBlock",
        "Info",
        "C:1626-1627, 1728-1729, 1753",
    ),
    (
        TraceDidntAdoptBlock(4, BLOCK),
        "Didn't adopt forged block in slot 4",
        "DidntAdoptBlock",
        "Error",
        "C:1628-1629, 1730-1731, 1754",
    ),
    (
        TraceForgedInvalidBlock(4, BLOCK, "reason"),
        "Forged invalid block in slot 4, reason: 'reason'",
        "ForgedInvalidBlock",
        "Error",
        "C:1630-1634, 1732-1733, 1755",
    ),
    (
        TraceAdoptedBlock(4, BLOCK, ()),
        "Adopted block forged in slot 4: " + "ab" * 32,
        "AdoptedBlock",
        "Info",
        "C:1635-1639, 1734-1735, 1756",
    ),
]


@pytest.mark.parametrize(
    ("event", "text", "namespace", "severity", "lines"),
    CASES,
    ids=[c[2] for c in CASES],
)
def test_event_text_namespace_and_severity(
    event: object, text: str, namespace: str, severity: str, lines: str
) -> None:
    assert for_human(event) == text, lines
    assert namespace_for(event) == (namespace,), lines
    assert severity_for(event) == severity, lines


def test_only_forge_state_update_error_is_confidential() -> None:
    """``privacyFor`` (C:1760-1761)."""
    for event, _t, namespace, _s, _l in CASES:
        expected = "Confidential" if namespace == "ForgeStateUpdateError" else "Public"
        assert privacy_for(event) == expected


def test_hard_fork_reason_texts() -> None:
    assert show_forge_state_update_error(COULD_NOT) == SHOW_COULD_NOT
    assert show_cannot_forge(NOT_YET) == SHOW_NOT_YET
    assert show_forge_state_update_error(KESKeyAlreadyPoisoned(KESInfo(9, 71, 61), 72)) == (
        "S (S (S (S (S (S (Z (WrapForgeStateUpdateError {unwrapForgeStateUpdateError = "
        "KESKeyAlreadyPoisoned (KESInfo {kesStartPeriod = KESPeriod 9, kesEndPeriod = "
        "KESPeriod 71, kesEvolution = 61}) (KESPeriod 72)})))))))"
    )


def test_render_point_as_phrase() -> None:
    """R:119-126: ``GenesisPoint`` and a block point."""
    assert render_point_as_phrase(ORIGIN) == "genesis (origin)"
    assert render_point_as_phrase(Point(39920, H)) == f"{HEX} at slot 39920"


def test_logged_with_the_label_and_the_mapped_level(caplog: pytest.LogCaptureFixture) -> None:
    """``TraceLabelCreds label ev``: ``With label "<label>", `` then ``forHuman ev``
    (C:120-121), at the event's severity; Critical maps to CRITICAL.
    """
    log = logging.getLogger("test.forge.trace")
    with caplog.at_level(logging.DEBUG, logger="test.forge.trace"):
        for event, *_rest in CASES:
            trace_forge_event(log, "Cardano", event)
    levels = {"Debug": "DEBUG", "Info": "INFO", "Error": "ERROR", "Critical": "CRITICAL"}
    assert len(caplog.records) == len(CASES)
    for rec, (event, text, namespace, severity, _l) in zip(caplog.records, CASES, strict=True):
        assert rec.getMessage() == f'With label "Cardano", {text}'
        assert rec.levelname == levels[severity]
        assert rec.event == namespace  # type: ignore[attr-defined]
        slot = getattr(event, "slot", None)
        assert rec.slot == (event.current_slot if slot is None else slot)  # type: ignore[attr-defined]
        assert rec.creds == "Cardano"  # type: ignore[attr-defined]
