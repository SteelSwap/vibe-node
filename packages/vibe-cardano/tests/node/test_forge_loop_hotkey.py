"""The running forge loop's leadership step is Haskell's (M7.8.15a, M7.6.9d).

Haskell's ``forge`` (vendor/ouroboros-consensus/ouroboros-consensus-diffusion/
src/ouroboros-consensus-diffusion/Ouroboros/Consensus/NodeKernel/Forge.hs:72-149
at 88ae3dbc) runs ``getIsLeaderProof`` (Forge.hs:377-413) in every slot, which
runs ``checkShouldForge`` (Block/Forging.hs:163-209) on the Praos
``BlockForging`` of ``praosSharedBlockForging`` (Shelley/Node/Praos.hs:64-92):

* ``updateForgeState`` evolves the ``HotKey`` to ``slot `div`
  slotsPerKESPeriod``; past ``kesEndPeriod = start + maxKESEvolutions`` the key
  is poisoned and the slot traces ``TraceForgeStateUpdateError``
  (``KESCouldNotEvolve``, then ``KESKeyAlreadyPoisoned``; HotKey.hs:385-418).
  The node keeps running and never forges again with that key;
* ``checkCanForge = praosCheckCanForge``: before the opcert's start period the
  slot traces ``TraceNodeCannotForge`` (``PraosCannotForgeKeyNotUsableYet``,
  Praos.hs:697-717) and forges nothing;
* ``checkIsLeader`` (the hard fork ``check``, Protocol.hs:258-306) reads sigma
  from the slot's ledger view in every slot, ``0`` for an absent pool
  (``meetsLeaderThreshold``, Praos.hs:541-561), so a pool that leaves the
  distribution stops forging at once (EPOCH-M4), except with ``f = 1``, where
  ``checkLeaderNatValue`` leads without reading sigma.

The loop runs for real over :class:`.forge_harness.FakeChainDb`, its clock
ticked one slot at a time, the tip a slot behind.
"""

from __future__ import annotations

import dataclasses
import functools
import logging
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.cardano.protocol_params import read_cardano_protocol_params
from vibe.cardano.consensus.protocol import hotkey as hotkey_mod
from vibe.cardano.crypto.dsign import SignKeyDSIGN, ed25519_derive_vk, ed25519_sign, gen_key_dsign
from vibe.cardano.crypto.kes import CARDANO_KES_DEPTH, kes_derive_vk, kes_keygen, kes_verify
from vibe.cardano.forge.trace import (
    TraceAdoptedBlock,
    TraceBlockContext,
    TraceDidntAdoptBlock,
    TraceForgedBlock,
    TraceForgeStateUpdateError,
    TraceLedgerState,
    TraceLedgerView,
    TraceNodeCannotForge,
    TraceNodeIsLeader,
    TraceNodeNotLeader,
    TraceStartLeadershipCheck,
)
from vibe.cardano.network.block import Point
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.cardano.node.config import PoolKeys
from vibe.cardano.protocol.praos.header import OCert, ocert_signable
from vibe.cardano.serialization import legacy_cbor
from vibe.cardano.storage.chain_db.api import SuccesfullyAddedBlock

from .forge_harness import TIP, LoopRun, run_loop, sole_pool_view

DEVNET = (
    Path(__file__).resolve().parents[4]
    / "tests/conformance/vectors/ledger/devnet-conway/env/configuration.yaml"
)


def _pool_keys(kes_period: int) -> PoolKeys:
    """Decoded credentials whose opcert starts at ``kes_period``."""
    import os

    cold_sk = gen_key_dsign(os.urandom(32))
    kes_sk = kes_keygen(CARDANO_KES_DEPTH)
    kes_vk = kes_derive_vk(kes_sk)
    sig = ed25519_sign(SignKeyDSIGN(cold_sk), ocert_signable(kes_vk, 0, kes_period))
    return PoolKeys(
        cold_vk=ed25519_derive_vk(cold_sk),
        kes_sk=kes_sk,
        ocert=OCert(vk_hot=kes_vk, n=0, kes_period=kes_period, sigma=sig),
        vrf_sk=b"\x05" * 64,
        vrf_vk=b"\x05" * 32,
    )


def _with_shelley_genesis(tc: Any, genesis: Any) -> Any:
    """The transition config chain ``tc`` with its Shelley genesis replaced."""
    if hasattr(tc, "stc_shelley_genesis"):
        return dataclasses.replace(tc, stc_shelley_genesis=genesis)
    (prev,) = (f.name for f in dataclasses.fields(tc) if f.name.endswith("_transition_config"))
    return dataclasses.replace(tc, **{prev: _with_shelley_genesis(getattr(tc, prev), genesis)})


@functools.cache
def _devnet_params(slots_per_kes_period: int, max_kes_evolutions: int) -> Any:
    """The devnet ``CardanoProtocolParams`` (every era at epoch 0, Conway's
    ``cardanoProtocolVersion``), whose Shelley genesis has this run's
    ``slotsPerKESPeriod`` and ``maxKESEvolutions``: the node reads both the
    ``NodeConfig`` values and the forge's block config from the one genesis
    (``node/__main__.py``; Cardano/Node.hs:627-641), and ``forgeShelleyBlock``'s
    ``verifyBlockIntegrity`` assert reads the genesis value (m7.8.8a).
    """
    params = read_cardano_protocol_params(
        build_node_configuration(["run", "--config", str(DEVNET)]).protocol_config
    )
    tc = params.cardano_ledger_transition_config
    genesis = dataclasses.replace(
        tc.shelley_genesis,
        sg_slots_per_kes_period=slots_per_kes_period,
        sg_max_kes_evolutions=max_kes_evolutions,
    )
    return dataclasses.replace(
        params, cardano_ledger_transition_config=_with_shelley_genesis(tc, genesis)
    )


@functools.cache
def _devnet_params(slots_per_kes_period: int, max_kes_evolutions: int) -> Any:
    """The devnet ``CardanoProtocolParams`` whose Shelley genesis has this run's
    ``slotsPerKESPeriod`` and ``maxKESEvolutions``: the node reads both the
    ``NodeConfig`` values and the forge's block config from the one genesis
    (``node/__main__.py``; ``praosParams``, Cardano/Node.hs:627-641), and ``forgeShelleyBlock``'s
    ``verifyBlockIntegrity`` assert reads the genesis value (m7.8.8a).
    """
    params = read_cardano_protocol_params(
        build_node_configuration(["run", "--config", str(DEVNET)]).protocol_config
    )
    tc = params.cardano_ledger_transition_config
    genesis = dataclasses.replace(
        tc.shelley_genesis,
        sg_slots_per_kes_period=slots_per_kes_period,
        sg_max_kes_evolutions=max_kes_evolutions,
    )
    return dataclasses.replace(
        params, cardano_ledger_transition_config=_with_shelley_genesis(tc, genesis)
    )


def _run(
    *,
    ocert_period: int = 0,
    slots_per_kes_period: int = 10**6,
    max_kes_evolutions: int = 62,
    start_slot: int = 100,
    slots: int = 12,
    **kw: Any,
) -> tuple[LoopRun, PoolKeys]:
    """The real forge loop with keys whose opcert starts at ``ocert_period``."""
    keys = _pool_keys(ocert_period)
    run = run_loop(
        keys,
        start_slot=start_slot,
        slots=slots,
        config_changes={
            "slots_per_kes_period": slots_per_kes_period,
            "max_kes_evolutions": max_kes_evolutions,
            "cardano_protocol_params": _devnet_params(slots_per_kes_period, max_kes_evolutions),
        },
        **kw,
    )
    return run, keys


def _forged_slots(run: LoopRun) -> list[int]:
    return [b.block.slot for b in run.forged]


# ---------------------------------------------------------------------------
# (a) Before the opcert's start period: praosCheckCanForge
# ---------------------------------------------------------------------------


def test_kes_key_not_yet_valid_forges_nothing(caplog: pytest.LogCaptureFixture) -> None:
    """KES period 0, opcert start 2: every elected slot traces
    ``TraceNodeCannotForge (PraosCannotForgeKeyNotUsableYet 0 2)`` at Error and
    nothing is forged.
    """
    with caplog.at_level(logging.DEBUG, logger="vibe.cardano.node.forge_loop"):
        run, _keys = _run(ocert_period=2)
    assert run.blocks == []
    assert run.forged == []
    cannot = [r for r in caplog.records if getattr(r, "event", None) == "NodeCannotForge"]
    assert len(cannot) == 12
    for r in cannot:
        assert r.levelname == "ERROR"
        assert ", but we cannot forge because: " in r.getMessage()
        assert "PraosCannotForgeKeyNotUsableYet (KESPeriod 0) (KESPeriod 2)" in r.getMessage()
    assert len(run.slots_of(TraceNodeCannotForge)) == 12


# ---------------------------------------------------------------------------
# (b, c) Past maxKESEvolutions: the HotKey is poisoned, the loop keeps running
# ---------------------------------------------------------------------------


def test_past_max_kes_evolutions_traces_and_keeps_running(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """``maxKESEvolutions`` 2, 6 slots per KES period, opcert at period 0: the key
    is valid in periods 0 and 1 (``kesEndPeriod`` 2). From period 2 (slot 12) on,
    the first checked slot traces ``KESCouldNotEvolve`` and every later one
    ``KESKeyAlreadyPoisoned``, at Critical; nothing more is forged and the
    loop goes on deciding slots.
    """
    with caplog.at_level(logging.DEBUG, logger="vibe.cardano.node.forge_loop"):
        run, _keys = _run(slots_per_kes_period=6, max_kes_evolutions=2, start_slot=2, slots=16)
    forged = _forged_slots(run)
    assert forged, "the key is valid in periods 0 and 1"
    assert {s // 6 for s in forged} <= {0, 1}
    assert run.slots_of(TraceForgeStateUpdateError) == list(range(12, 19))
    errors = [r for r in caplog.records if getattr(r, "event", None) == "ForgeStateUpdateError"]
    assert {r.levelname for r in errors} == {"CRITICAL"}
    first, *rest = (r.getMessage() for r in errors)
    assert "Updating the forge state in slot 12" in first
    assert (
        "KESCouldNotEvolve (KESInfo {kesStartPeriod = KESPeriod 0, kesEndPeriod = KESPeriod 2"
        in first
    )
    assert rest
    assert all("KESKeyAlreadyPoisoned" in m for m in rest)


def test_forged_headers_are_signed_by_the_hot_key() -> None:
    """Each forged header carries the opcert and a KES signature that verifies at
    ``slot div slotsPerKESPeriod - ocertKESPeriod`` (``forgePraosFields``,
    Praos.hs:172-205), and at no other evolution.
    """
    run, keys = _run(slots_per_kes_period=4, start_slot=2, slots=10)
    assert run.forged
    ocert = keys.ocert
    evolutions = set()
    for fb in run.forged:
        header_body, sig = legacy_cbor.loads(fb.block.header_cbor)
        assert header_body[8] == [ocert.vk_hot, ocert.n, ocert.kes_period, ocert.sigma]
        msg = legacy_cbor.dumps(header_body)
        evo = fb.block.slot // 4 - ocert.kes_period
        evolutions.add(evo)
        assert kes_verify(ocert.vk_hot, CARDANO_KES_DEPTH, evo, sig, msg)
        assert not kes_verify(ocert.vk_hot, CARDANO_KES_DEPTH, evo + 1, sig, msg)
    assert len(evolutions) >= 2, "the run spans a KES period boundary"


def test_the_hot_key_is_finalized_once_when_the_thread_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``forkLinkedWatcherAllocate ... finalize`` (NodeKernel.hs:539-570)."""
    calls: list[int] = []
    monkeypatch.setattr(hotkey_mod._HotKey, "finalize", lambda self: calls.append(1))
    _run(slots=2)
    assert calls == [1]


# ---------------------------------------------------------------------------
# (d, e, f) EPOCH-M4: sigma is read afresh every slot, 0 for an absent pool
# ---------------------------------------------------------------------------


def test_a_pool_that_leaves_the_distribution_stops_forging() -> None:
    """F = 0.999 with all the stake until slot 106, then a ledger view without our
    pool: from that slot on every check is ``TraceNodeNotLeader``.
    """
    switch = 106
    run, _keys = _run(
        view=lambda pool, slot: sole_pool_view(pool if slot < switch else b"\xee" * 28)
    )
    forged = _forged_slots(run)
    assert forged
    assert all(s < switch for s in forged)
    assert run.slots_of(TraceNodeNotLeader) == list(range(switch, 113))


def test_f_one_leads_with_our_pool_absent() -> None:
    """``checkLeaderNatValue`` with ``activeSlotVal f == maxBound`` leads without
    reading sigma (cardano-protocol BlockHeader.hs:377-406), so Haskell forges
    with sigma 0 at f = 1, and so does vibe.
    """
    run, _keys = _run(f=1.0, view=lambda _pool, _slot: sole_pool_view(b"\xee" * 28))
    assert len(run.forged) == 12
    assert run.slots_of(TraceNodeNotLeader) == []


# ---------------------------------------------------------------------------
# (g) Trace order of one forged slot
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("adopted", "last"), [(False, TraceDidntAdoptBlock), (True, TraceAdoptedBlock)]
)
def test_trace_order_of_a_forged_slot(
    caplog: pytest.LogCaptureFixture, adopted: bool, last: type
) -> None:
    """``forge`` (Forge.hs:79-149) and ``addBlockToChainDB`` (Forge.hs:288-323)."""

    def result(blk: Any) -> Any:
        if adopted:
            f = blk.get_header_fields()
            return SuccesfullyAddedBlock(Point(slot=f.slot, hash=f.hash))
        return SuccesfullyAddedBlock(Point(slot=0, hash=TIP))

    with caplog.at_level(logging.DEBUG, logger="vibe.cardano.node.forge_loop"):
        run, _keys = _run(result=result, slots=3)
    slot = run.forged[0].block.slot
    seq = [type(ev) for ev in run.traces if ev.slot == slot]
    assert seq == [
        TraceStartLeadershipCheck,
        TraceBlockContext,
        TraceLedgerState,
        TraceLedgerView,
        TraceNodeIsLeader,
        TraceForgedBlock,
        last,
    ]
    by_event = {
        r.event: r  # type: ignore[attr-defined]
        for r in caplog.records
        if getattr(r, "slot", None) == slot and hasattr(r, "creds")
    }
    assert by_event["StartLeadershipCheck"].getMessage() == (
        f'With label "Cardano", Checking for leadership in slot {slot}'
    )
    assert by_event["NodeIsLeader"].getMessage() == f'With label "Cardano", Leading slot {slot}'
    assert by_event["BlockContext"].levelname == "DEBUG"
    assert by_event["LedgerState"].levelname == "DEBUG"
    assert by_event["ForgedBlock"].levelname == "INFO"
    if adopted:
        block_hash = run.forged[0].block.block_hash.hex()
        assert (
            by_event["AdoptedBlock"]
            .getMessage()
            .endswith(f"Adopted block forged in slot {slot}: {block_hash}")
        )
    else:
        assert by_event["DidntAdoptBlock"].levelname == "ERROR"
