"""The running forge loop's leadership step is Haskell's (M7.8.15a).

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
* ``checkIsLeader`` reads sigma from the pool distribution in every slot, ``0``
  for an absent pool (``meetsLeaderThreshold``, Praos.hs:541-561), so a pool
  that leaves the distribution stops forging at once (EPOCH-M4), except with
  ``f = 1``, where ``checkLeaderNatValue`` leads without reading sigma.

The loop runs for real on short slots against a fake ChainDB whose tip trails
the wall clock, as in ``test_forge_loop_gates.py``.
"""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.cardano.protocol_params import read_cardano_protocol_params
from vibe.cardano.consensus.protocol import hotkey as hotkey_mod
from vibe.cardano.consensus.slot_arithmetic import SlotConfig, wall_clock_to_slot
from vibe.cardano.crypto.dsign import SignKeyDSIGN, ed25519_derive_vk, ed25519_sign, gen_key_dsign
from vibe.cardano.crypto.kes import CARDANO_KES_DEPTH, kes_derive_vk, kes_keygen, kes_verify
from vibe.cardano.forge import block as block_mod
from vibe.cardano.network.block import ORIGIN
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.cardano.node.config import NodeConfig, PoolKeys
from vibe.cardano.node.forge_loop import forge_loop
from vibe.cardano.protocol.praos.header import OCert, ocert_signable
from vibe.cardano.serialization import legacy_cbor
from vibe.cardano.storage.chaindb import FragmentEntry

SLOT = 0.05
K = 1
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


class _Trailing:
    """A tip one slot behind the wall clock, its parent a slot before; re-read each time."""

    def __init__(self, sc: SlotConfig) -> None:
        self._sc = sc

    def _slot(self) -> int:
        return wall_clock_to_slot(datetime.now(UTC), self._sc) - 1

    @property
    def tip(self) -> SimpleNamespace:
        return SimpleNamespace(
            value=SimpleNamespace(slot=self._slot(), block_hash=b"\x11" * 32, block_number=7)
        )

    @property
    def fragment(self) -> SimpleNamespace:
        s = self._slot()
        entries = [
            FragmentEntry(s - 1, b"\x10" * 32, 6, b"\x0f" * 32, None),
            FragmentEntry(s, b"\x11" * 32, 7, b"\x10" * 32, None),
        ]
        return SimpleNamespace(value=(entries, {}))


class _Records(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []
        self._lock_ = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        with self._lock_:
            self.records.append(record)

    def events(self) -> list[logging.LogRecord]:
        """The ``TraceLabelCreds (TraceForgeEvent blk)`` records, in order."""
        with self._lock_:
            # The forge-state-info tracer is a separate tracer (Forge.hs:391-394).
            return [r for r in self.records if hasattr(r, "creds") and r.event != "ForgeStateInfo"]


class _Run:
    def __init__(self) -> None:
        self.added: list[dict[str, Any]] = []
        self.forge_calls: list[int] = []
        self.alive_at_end = False
        self.log = _Records()
        self.keys: PoolKeys | None = None
        self.spkp = 0


def _run(
    monkeypatch: pytest.MonkeyPatch,
    *,
    ocert_period: int = 0,
    slots_per_kes_period: int = 10**6,
    max_kes_evolutions: int = 62,
    f: float = 0.999,
    start_slot: int = 100,
    seconds: float = 0.6,
    stake: Callable[[bytes], dict[str, Any]] | None = None,
    during: Callable[[_Run, Any, bytes, SlotConfig], None] | None = None,
    adopted: bool = False,
) -> _Run:
    run = _Run()
    keys = _pool_keys(ocert_period)
    run.keys, run.spkp = keys, slots_per_kes_period
    start = datetime.now(UTC) - timedelta(seconds=start_slot * SLOT)
    config = NodeConfig(
        network_magic=42,
        pool_keys=keys,
        slot_length=SLOT,
        epoch_length=10_000,
        security_param=K,
        active_slot_coeff=f,
        system_start=start,
        slots_per_kes_period=slots_per_kes_period,
        max_kes_evolutions=max_kes_evolutions,
        cardano_protocol_params=_devnet_params(slots_per_kes_period, max_kes_evolutions),
    )
    sc = SlotConfig(system_start=start, slot_length=SLOT, epoch_length=10_000)
    pool_id = hashlib.blake2b(keys.cold_vk, digest_size=28).digest()
    sources = (
        stake(pool_id)
        if stake is not None
        else {"stake_tvar": {}, "stake_distribution": {pool_id: 1}}
    )
    kernel = SimpleNamespace(
        epoch_nonce=SimpleNamespace(value=b"\x00" * 32),
        stake_distribution=sources["stake_distribution"],
        stake_tvar=SimpleNamespace(value=sources["stake_tvar"]),
    )

    def _add_block_inline(**kw: Any) -> SimpleNamespace:
        run.added.append(kw)
        return SimpleNamespace(adopted=adopted, rollback_depth=0)

    real_forge = block_mod.forge_block

    def _forge_block(**kw: Any) -> Any:
        run.forge_calls.append(kw["slot"])
        return real_forge(**kw)

    monkeypatch.setattr(block_mod, "forge_block", _forge_block)
    trailing = _Trailing(sc)

    class _ChainDB:
        praos_nonce_tvar = SimpleNamespace(value=b"\x00" * 32)
        praos_state_tvar = None
        immutable_db = SimpleNamespace(get_tip=lambda: ORIGIN)
        ledger_db = None
        add_block_inline = staticmethod(_add_block_inline)

        @property
        def tip_tvar(self) -> SimpleNamespace:
            return trailing.tip

        @property
        def fragment_tvar(self) -> SimpleNamespace:
            return trailing.fragment

    logger = logging.getLogger("vibe.cardano.node.forge_loop")
    old_level = logger.level
    logger.setLevel(logging.DEBUG)
    logger.addHandler(run.log)
    shutdown = threading.Event()
    t = threading.Thread(
        target=forge_loop,
        args=(config, sc, shutdown, threading.Event()),
        kwargs={"chain_db": _ChainDB(), "node_kernel": kernel},
        daemon=True,
    )
    try:
        t.start()
        if during is not None:
            during(run, kernel, pool_id, sc)
        else:
            time.sleep(seconds)
        run.alive_at_end = t.is_alive()
        shutdown.set()
        t.join(5)
        assert not t.is_alive()
    finally:
        logger.removeHandler(run.log)
        logger.setLevel(old_level)
    return run


def _slots(run: _Run, event: str) -> list[int]:
    return [r.slot for r in run.log.events() if r.event == event]  # type: ignore[attr-defined]


def _messages(run: _Run, event: str) -> list[str]:
    return [r.getMessage() for r in run.log.events() if r.event == event]  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# (a) Before the opcert's start period: praosCheckCanForge
# ---------------------------------------------------------------------------


def test_kes_key_not_yet_valid_forges_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Wall-clock KES period 0, opcert start 2: every elected slot traces
    ``TraceNodeCannotForge (PraosCannotForgeKeyNotUsableYet 0 2)`` at Error and
    nothing is forged. Before M7.8.15a the loop clamped the period to 0 and forged.
    """
    run = _run(monkeypatch, ocert_period=2)
    assert run.added == []
    assert run.forge_calls == []
    msgs = _messages(run, "NodeCannotForge")
    assert msgs
    for m in msgs:
        assert ", but we cannot forge because: " in m
        assert "PraosCannotForgeKeyNotUsableYet (KESPeriod 0) (KESPeriod 2)" in m
    levels = {r.levelname for r in run.log.events() if r.event == "NodeCannotForge"}  # type: ignore[attr-defined]
    assert levels == {"ERROR"}
    assert run.alive_at_end


# ---------------------------------------------------------------------------
# (b, c) Past maxKESEvolutions: the HotKey is poisoned, the loop keeps running
# ---------------------------------------------------------------------------


def test_past_max_kes_evolutions_traces_and_keeps_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``maxKESEvolutions`` 2, 6 slots per KES period, opcert at period 0: the key
    is valid in periods 0 and 1 (``kesEndPeriod`` 2). From period 2 on, the first
    checked slot traces ``KESCouldNotEvolve`` and every later one
    ``KESKeyAlreadyPoisoned``, at Critical; nothing more is forged and the thread
    is still alive. Before M7.8.15a the loop forged up to relative period 63 and
    then returned.
    """
    run = _run(
        monkeypatch,
        slots_per_kes_period=6,
        max_kes_evolutions=2,
        start_slot=2,
        seconds=1.0,
    )
    assert run.alive_at_end, "the forge thread must not end because of the KES key"
    assert run.added, "the key is valid in periods 0 and 1"
    assert {s // 6 for s in run.forge_calls} <= {0, 1}
    assert {kw["slot"] // 6 for kw in run.added} <= {0, 1}

    errors = [r for r in run.log.events() if r.event == "ForgeStateUpdateError"]  # type: ignore[attr-defined]
    assert errors, "the run reaches period 2"
    assert {r.levelname for r in errors} == {"CRITICAL"}
    first, *rest = (r.getMessage() for r in errors)
    assert "Updating the forge state in slot " in first
    assert (
        "KESCouldNotEvolve (KESInfo {kesStartPeriod = KESPeriod 0, kesEndPeriod = KESPeriod 2"
        in first
    )
    assert rest, "slots after the first poisoned one"
    assert all("KESKeyAlreadyPoisoned" in m for m in rest)
    assert all(r.slot // 6 >= 2 for r in errors)  # type: ignore[attr-defined]
    # After the key is poisoned, the loop never reaches forgeBlock, and the
    # key cannot sign (HotKey.hs:336-343; vector lifecycle_max62).
    poisoned_from = min(r.slot for r in errors)  # type: ignore[attr-defined]
    assert all(s < poisoned_from for s in run.forge_calls)


def test_forged_headers_are_signed_by_the_hot_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each forged header carries the opcert and a KES signature that verifies at
    ``slot div slotsPerKESPeriod - ocertKESPeriod`` (``forgePraosFields``,
    Praos.hs:172-205), and at no other evolution.
    """
    run = _run(monkeypatch, slots_per_kes_period=4, start_slot=2, seconds=0.7)
    assert run.added
    assert run.keys is not None
    ocert = run.keys.ocert
    evolutions = set()
    for kw in run.added:
        header_body, sig = legacy_cbor.loads(kw["header_cbor"][1].value)
        assert header_body[8] == [ocert.vk_hot, ocert.n, ocert.kes_period, ocert.sigma]
        msg = legacy_cbor.dumps(header_body)
        evo = kw["slot"] // run.spkp - ocert.kes_period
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
    _run(monkeypatch, seconds=0.2)
    assert calls == [1]


# ---------------------------------------------------------------------------
# (d, e, f) EPOCH-M4: sigma is read afresh every slot, 0 for an absent pool
# ---------------------------------------------------------------------------


def _drop_pool_after_first_block(source: str) -> Callable[[_Run, Any, bytes, SlotConfig], None]:
    def during(run: _Run, kernel: Any, pool_id: bytes, sc: SlotConfig) -> None:
        deadline = time.monotonic() + 3
        while not run.added and time.monotonic() < deadline:
            time.sleep(0.005)
        assert run.added, "never elected with all the stake"
        other = b"\xee" * 28
        if source == "stake_tvar":
            kernel.stake_tvar.value = {other: SimpleNamespace(relative_stake=1.0)}
        else:
            kernel.stake_distribution = {other: 1}
        run.switch_slot = wall_clock_to_slot(datetime.now(UTC), sc)  # type: ignore[attr-defined]
        time.sleep(0.6)

    return during


@pytest.mark.parametrize("source", ["stake_tvar", "stake_distribution"])
def test_a_pool_that_leaves_the_distribution_stops_forging(
    monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    """F = 1/2 with all the stake, then a distribution without our pool: from the
    next slot on every check is ``TraceNodeNotLeader``. Before M7.8.15a the loop
    kept its last sigma (``stake_tvar``) or read ``stake_distribution`` only at
    start, and kept forging.
    """

    def stake(pool_id: bytes) -> dict[str, Any]:
        if source == "stake_tvar":
            return {
                "stake_tvar": {pool_id: SimpleNamespace(relative_stake=1.0)},
                "stake_distribution": {},
            }
        return {"stake_tvar": {}, "stake_distribution": {pool_id: 1}}

    run = _run(monkeypatch, f=0.5, stake=stake, during=_drop_pool_after_first_block(source))
    switch = run.switch_slot  # type: ignore[attr-defined]
    assert all(kw["slot"] <= switch for kw in run.added)
    checked = [s for s in _slots(run, "StartLeadershipCheck") if s > switch]
    assert checked, "the loop kept checking after the switch"
    assert set(checked) <= set(_slots(run, "NodeNotLeader"))
    assert run.alive_at_end


def test_f_one_leads_with_our_pool_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    """``checkLeaderNatValue`` with ``activeSlotVal f == maxBound`` leads without
    reading sigma (cardano-protocol BlockHeader.hs:377-406), so Haskell forges
    with sigma 0 at f = 1, and so does vibe.
    """

    def stake(_pool_id: bytes) -> dict[str, Any]:
        return {"stake_tvar": {}, "stake_distribution": {b"\xee" * 28: 1}}

    run = _run(monkeypatch, f=1.0, stake=stake)
    assert run.added
    assert _slots(run, "NodeNotLeader") == []


# ---------------------------------------------------------------------------
# (g) Trace order of one forged slot
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("adopted", "last"), [(False, "DidntAdoptBlock"), (True, "AdoptedBlock")])
def test_trace_order_of_a_forged_slot(
    monkeypatch: pytest.MonkeyPatch, adopted: bool, last: str
) -> None:
    """``forge`` (Forge.hs:79-149) and ``addBlockToChainDB`` (Forge.hs:288-323),
    with the forker's ``TraceLedgerState`` not emitted (FORGE-1).
    """
    run = _run(monkeypatch, adopted=adopted)
    assert run.added
    slot = run.added[0]["slot"]
    seq = [r.event for r in run.log.events() if r.slot == slot]  # type: ignore[attr-defined]
    assert seq == [
        "StartLeadershipCheck",
        "BlockContext",
        "LedgerView",
        "NodeIsLeader",
        "ForgedBlock",
        last,
    ]
    by_event = {r.event: r for r in run.log.events() if r.slot == slot}  # type: ignore[attr-defined]
    assert by_event["StartLeadershipCheck"].getMessage() == (
        f'With label "Cardano", Checking for leadership in slot {slot}'
    )
    assert by_event["NodeIsLeader"].getMessage() == f'With label "Cardano", Leading slot {slot}'
    assert by_event["BlockContext"].levelname == "DEBUG"
    assert by_event["ForgedBlock"].levelname == "INFO"
    if adopted:
        block_hash = run.added[0]["block_hash"].hex()
        assert (
            by_event[last]
            .getMessage()
            .endswith(f"Adopted block forged in slot {slot}: {block_hash}")
        )
    else:
        assert by_event[last].levelname == "ERROR"
