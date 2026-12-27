"""``checkShouldForge``, one case per branch, transcribed from Haskell.

Haskell: ``checkShouldForge`` (vendor/ouroboros-consensus/ouroboros-consensus/
src/ouroboros-consensus/Ouroboros/Consensus/Block/Forging.hs:163-209 at
88ae3dbc):

* ``updateForgeState`` runs first (Forging.hs:181).
* ``ForgeStateUpdated info``: ``traceWith forgeStateInfoTracer info`` once
  (Forging.hs:203), then ``mbIsLeader`` is evaluated. ``Nothing`` gives
  ``NotLeader`` (Forging.hs:205); ``Just isLeader`` runs ``checkCanForge cfg
  slot tickedChainDepState isLeader info``: ``Left`` gives ``CannotForge``,
  ``Right ()`` gives ``ShouldForge isLeader`` (Forging.hs:206-209).
* ``ForgeStateUpdateFailed err`` gives ``ForgeStateUpdateError err``
  (Forging.hs:184); ``mbIsLeader`` is a lazy ``where`` binding, so the
  protocol's ``checkIsLeader`` is never evaluated, and the tracer is not
  called.
* ``ForgeStateUpdateSuppressed`` gives ``NotLeader`` (Forging.hs:185), again
  with no leader check and no trace.

``checkIsLeader`` is the consensus protocol's, applied to ``configConsensus
cfg`` and the record's ``canBeLeader`` (Forging.hs:187-198), never a field of
the ``BlockForging`` record.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from vibe.cardano.forge import api
from vibe.cardano.forge.api import (
    CannotForge,
    ForgeStateUpdated,
    ForgeStateUpdateError,
    ForgeStateUpdateFailed,
    ForgeStateUpdateSuppressed,
    NotLeader,
    ShouldForge,
)
from vibe.cardano.forge.forging import check_should_forge

CFG = SimpleNamespace(protocol="consensus-config")
SLOT = 42
TICKED = "ticked-chain-dep-state"
CAN_BE_LEADER = "can-be-leader"
INFO = "forge-state-info"
PROOF = "is-leader-proof"


class _Forging:
    """A ``BlockForging`` record that records the calls made to it."""

    forge_label = "test"
    can_be_leader = CAN_BE_LEADER

    def __init__(self, update: Any, cannot_forge: Any = None) -> None:
        self._update = update
        self._cannot_forge = cannot_forge
        self.calls: list[tuple[Any, ...]] = []

    def update_forge_state(self, cfg: Any, slot: int, ticked: Any) -> Any:
        self.calls.append(("update_forge_state", cfg, slot, ticked))
        return self._update

    def check_can_forge(self, cfg: Any, slot: int, ticked: Any, is_leader: Any, info: Any) -> Any:
        self.calls.append(("check_can_forge", cfg, slot, ticked, is_leader, info))
        return self._cannot_forge

    def forge_block(self, args: Any) -> Any:
        raise AssertionError("checkShouldForge never forges")

    def finalize(self) -> None:
        raise AssertionError("checkShouldForge never finalizes")


class _Protocol:
    """The consensus protocol: ``checkIsLeader`` returns ``answer``."""

    def __init__(self, answer: Any) -> None:
        self._answer = answer
        self.calls: list[tuple[Any, ...]] = []

    def check_is_leader(self, cfg: Any, can_be_leader: Any, slot: int, ticked: Any) -> Any:
        self.calls.append((cfg, can_be_leader, slot, ticked))
        return self._answer


def _run(forging: _Forging, protocol: _Protocol, fn: Any = check_should_forge) -> Any:
    traced: list[Any] = []
    out = fn(forging, traced.append, CFG, SLOT, TICKED, protocol=protocol)
    return out, traced


@pytest.mark.parametrize("fn", [check_should_forge, api.check_should_forge])
def test_updated_and_not_leader_is_not_leader(fn: Any) -> None:
    """Forging.hs:202-205: traced once, then ``Nothing`` -> ``NotLeader``."""
    forging, protocol = _Forging(ForgeStateUpdated(INFO)), _Protocol(None)
    out, traced = _run(forging, protocol, fn)
    assert out == NotLeader()
    assert traced == [INFO]
    assert protocol.calls == [("consensus-config", CAN_BE_LEADER, SLOT, TICKED)]
    assert [c[0] for c in forging.calls] == ["update_forge_state"]


@pytest.mark.parametrize("fn", [check_should_forge, api.check_should_forge])
def test_updated_leader_with_a_reason_cannot_forge(fn: Any) -> None:
    """Forging.hs:206-208: ``Left cannotForge`` -> ``CannotForge cannotForge``."""
    forging, protocol = (
        _Forging(ForgeStateUpdated(INFO), cannot_forge="key-not-usable"),
        _Protocol(PROOF),
    )
    out, traced = _run(forging, protocol, fn)
    assert out == CannotForge("key-not-usable")
    assert traced == [INFO]
    assert forging.calls == [
        ("update_forge_state", CFG, SLOT, TICKED),
        ("check_can_forge", CFG, SLOT, TICKED, PROOF, INFO),
    ]


@pytest.mark.parametrize("fn", [check_should_forge, api.check_should_forge])
def test_updated_leader_and_able_should_forge(fn: Any) -> None:
    """Forging.hs:209: ``Right ()`` -> ``ShouldForge isLeader``."""
    forging, protocol = _Forging(ForgeStateUpdated(INFO)), _Protocol(PROOF)
    out, traced = _run(forging, protocol, fn)
    assert out == ShouldForge(PROOF)
    assert traced == [INFO]


@pytest.mark.parametrize("fn", [check_should_forge, api.check_should_forge])
def test_failed_update_skips_the_leader_check_and_the_trace(fn: Any) -> None:
    """Forging.hs:184: ``ForgeStateUpdateError err``; ``mbIsLeader`` stays unevaluated."""
    forging, protocol = _Forging(ForgeStateUpdateFailed("kes-could-not-evolve")), _Protocol(PROOF)
    out, traced = _run(forging, protocol, fn)
    assert out == ForgeStateUpdateError("kes-could-not-evolve")
    assert traced == []
    assert protocol.calls == []
    assert [c[0] for c in forging.calls] == ["update_forge_state"]


@pytest.mark.parametrize("fn", [check_should_forge, api.check_should_forge])
def test_suppressed_update_is_not_leader_without_a_check(fn: Any) -> None:
    """Forging.hs:185: ``ForgeStateUpdateSuppressed`` -> ``NotLeader``."""
    forging, protocol = _Forging(ForgeStateUpdateSuppressed()), _Protocol(PROOF)
    out, traced = _run(forging, protocol, fn)
    assert out == NotLeader()
    assert traced == []
    assert protocol.calls == []
    assert [c[0] for c in forging.calls] == ["update_forge_state"]
