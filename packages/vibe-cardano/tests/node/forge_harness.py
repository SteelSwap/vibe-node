"""Shared harness of the forge loop tests (M7.6.9d): the ChainDB the loop reads.

Haskell's ``forge`` (vendor/ouroboros-consensus/ouroboros-consensus-diffusion/
src/ouroboros-consensus-diffusion/Ouroboros/Consensus/NodeKernel/Forge.hs:72-149
at 88ae3dbc) reads the chain only through the ChainDB API: ``getCurrentChain``
(``getBlockContext``), ``withReadOnlyForkerAtPoint (SpecificPoint
bcPrevPoint)`` and ``addBlockAsync`` / ``blockProcessed`` /
``getIsInvalidBlock`` (``addBlockToChainDB``). Two ChainDBs serve the tests:

* :class:`FakeChainDb`: that API over a two-header chain whose tip trails the
  loop's slot (:class:`SlotTicks`), with a ledger state the loop only passes
  to :func:`vibe.cardano.node.forge_loop.get_ledger_view` and
  :func:`~vibe.cardano.node.forge_loop.get_ticked_chain_dep_state`, which
  :func:`run_loop` replaces with a Conway-era ticked state holding the case's
  ledger view and epoch nonce; the leader check is the real hard fork
  ``check`` (:class:`vibe.cardano.node.forge.HardForkLeaderCheck`);
* :func:`with_devnet_chain_db`: the node's own ported ChainDB, opened by
  ``run_with`` over the frozen 11.2.4 devnet database (the ImmutableDB Haskell
  wrote, db-analyser's ledger snapshots; tip at slot 1812), as
  ``test_node_boot.py`` boots it.
"""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import hashlib
import shutil
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from vibe.cardano.consensus.blockchain_time import CURRENT_SLOT_UNKNOWN, CurrentSlot
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.cardano.node import protocol_info_cardano
from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    protocol_params_from_files,
    read_cardano_protocol_params,
)
from vibe.cardano.consensus.hardfork.combinator.protocol import (
    HardForkConsensusConfig,
    TickedHardForkChainDepState,
)
from vibe.cardano.consensus.hardfork.combinator.state import Current, HardForkState
from vibe.cardano.consensus.protocol.praos import (
    PraosLedgerView,
    PraosParams,
    PraosState,
    TickedPraosState,
)
from vibe.cardano.forge.trace import TraceLedgerView
from vibe.cardano.ledger.core.base_types import (
    NEUTRAL_NONCE,
    Nonce,
    PositiveUnitInterval,
    ProtVer,
    mk_active_slot_coeff,
    unsafe_non_zero,
)
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.state.pool_distr import IndividualPoolStake, PoolDistr
from vibe.cardano.network.anchored_fragment import Anchor, AnchoredFragment
from vibe.cardano.network.block import HeaderFields, Point
from vibe.cardano.network.blockfetch.consensus_interface import Fingerprint, WithFingerprint
from vibe.cardano.node import forge_loop as forge_loop_mod
from vibe.cardano.node import run as node_run
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.cardano.node.config import NodeConfig, PoolKeys
from vibe.cardano.node.protocol.cardano import read_genesis_files
from vibe.cardano.storage.chain_db.api import SuccesfullyAddedBlock
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.ledger_db.api import PointNotOnChain

REPO = Path(__file__).resolve().parents[4]
#: The devnet configuration whose eras all start at epoch 0 (Conway's protocol version).
DEVNET = REPO / "tests/conformance/vectors/ledger/devnet-conway/env/configuration.yaml"
#: The frozen 11.2.4 devnet database: ImmutableDB to slot 1812, snapshots 0, 671, 1293, 1812.
DEVNET_CHAIN = REPO / "tests/conformance/vectors/block/devnet-conway-chain"
DEVNET_MAGIC = 42
#: The devnet chain's ImmutableDB tip (db-analyser's last snapshot).
DEVNET_TIP_SLOT = 1812

PARENT = b"\x10" * 32
TIP = b"\x11" * 32


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


@functools.cache
def devnet_params() -> Any:
    """``CardanoProtocolParams`` of the devnet configuration (every era at epoch 0)."""
    npc = build_node_configuration(["run", "--config", str(DEVNET)]).protocol_config
    return read_cardano_protocol_params(npc)


def hard_fork_consensus_config(f: float) -> HardForkConsensusConfig:
    """A hard fork consensus config whose Conway partial config has ``f``.

    The leader check reads ``praosLeaderF`` from the current era's config
    (``meetsLeaderThreshold``, Praos.hs:541-561); nothing else is read.
    """
    asc = PositiveUnitInterval.bound_rational(Fraction(str(f)))
    assert asc is not None
    params = PraosParams(
        praos_slots_per_kes_period=129600,
        praos_leader_f=mk_active_slot_coeff(asc),
        praos_security_param=1,  # type: ignore[arg-type]
        praos_max_kes_evo=62,
        praos_max_major_pv=None,  # type: ignore[arg-type]
        praos_randomness_stabilisation_window=0,
    )
    per_era: list[Any] = [None] * (int(CardanoEra.CONWAY) + 1)
    per_era[CardanoEra.CONWAY] = params
    return HardForkConsensusConfig(k=1, shape=None, per_era=tuple(per_era))  # type: ignore[arg-type]


def sole_pool_view(pool_id: bytes) -> PraosLedgerView:
    """A ledger view whose ``plvPoolDistr`` holds only ``pool_id``, at sigma 1."""
    entry = IndividualPoolStake(Fraction(1), CompactCoin(1), b"\x00" * 32, None)
    return PraosLedgerView(
        PoolDistr({pool_id: entry}, unsafe_non_zero(Coin(1))), 1100, 65536, ProtVer(10, 0)
    )


def ticked_conway(view: PraosLedgerView, epoch_nonce: Nonce) -> TickedHardForkChainDepState:
    """A Conway-era ticked telescope holding ``view`` and ``epoch_nonce``."""
    st = PraosState(
        praos_state_last_slot=None,  # type: ignore[arg-type]
        praos_state_ocert_counters={},
        praos_state_evolving_nonce=NEUTRAL_NONCE,
        praos_state_candidate_nonce=NEUTRAL_NONCE,
        praos_state_epoch_nonce=epoch_nonce,
        praos_state_previous_epoch_nonce=NEUTRAL_NONCE,
        praos_state_lab_nonce=NEUTRAL_NONCE,
        praos_state_last_epoch_block_nonce=NEUTRAL_NONCE,
    )
    ticked = TickedPraosState(
        ticked_praos_state_chain_dep_state=st, ticked_praos_state_ledger_view=view
    )
    return TickedHardForkChainDepState(
        per_era=HardForkState((None,) * int(CardanoEra.CONWAY), Current(None, ticked)),  # type: ignore[arg-type]
        epoch_info=None,  # type: ignore[arg-type]
    )


# ---------------------------------------------------------------------------
# The loop's clock
# ---------------------------------------------------------------------------


class SlotTicks:
    """The forge loop's ``BlockchainTime``, which the test moves on one slot at a time.

    The slot is a ``TVar``, as ``hardForkBlockchainTime``'s ``slotVar``
    (HardFork.hs:81-92): it starts ``CurrentSlotUnknown`` and each
    :meth:`tick` publishes the next slot, ``start + 1`` first. The loop reads
    it in its ``knownSlotWatcher`` transaction (:meth:`get_current_slot`
    with a ``tx``) and blocks until it changes, so it decides every ticked
    slot exactly once, on the chain as it is in that slot, however late its
    thread runs: Haskell's ``forkBlockForging``, which runs ``forge`` once per
    change of ``knownSlotWatcher`` (NodeKernel.hs:545-560,
    BlockchainTime/API.hs:57-77).

    The loop has decided the published slot when its reader comes back to
    it (a second read of the same slot, before it ``retry`` s) or reads an
    unknown slot. The object is also the loop's ``block_received_event``: the
    FORGE-6 gate 1 waits on it, and that wait returns at the next tick.
    ``slot`` is the slot the fake ChainDB's tip trails.
    """

    def __init__(self, slot: int) -> None:
        from vibe.core.stm import TVar

        self.slot = slot
        self.slot_var = TVar(CURRENT_SLOT_UNKNOWN)
        self._published: CurrentSlot = CURRENT_SLOT_UNKNOWN
        self._cond = threading.Condition()
        self._reads = 0
        self._idle = False
        self._gen = 0
        self._released = False
        self._exited = False

    # BlockchainTime ------------------------------------------------------

    def get_current_slot(self, tx: Any = None) -> CurrentSlot:
        if tx is None:
            from vibe.core.stm import atomically

            return atomically(lambda t: t.read(self.slot_var))  # type: ignore[no-any-return]
        v = tx.read(self.slot_var)
        with self._cond:
            if v is self._published or v == self._published:
                self._reads += 1
                if v is CURRENT_SLOT_UNKNOWN or self._reads >= 2:
                    self._idle = True
                    self._cond.notify_all()
        return v  # type: ignore[no-any-return]

    # block_received_event (FORGE-6 gate 1) ---------------------------------

    def wait(self, timeout: float | None = None) -> bool:
        with self._cond:
            self._idle = True
            self._cond.notify_all()
            gen = self._gen
            self._cond.wait_for(lambda: self._gen != gen or self._released)
        return True

    def clear(self) -> None:
        return None

    # The test's side -------------------------------------------------------

    def exited(self) -> None:
        with self._cond:
            self._exited = True
            self._cond.notify_all()

    def await_decided(self) -> bool:
        """Block until the loop has decided its slot; ``False`` if the loop ended.

        The 60 s bound only catches a hung loop; nothing is decided by it.
        """
        with self._cond:
            done = self._cond.wait_for(lambda: self._idle or self._exited, timeout=60)
            assert done, "the forge loop never came back to wait for the next slot"
            return not self._exited

    def publish(self, slot: CurrentSlot) -> None:
        """Publish ``slot`` as the current slot (a commit wakes the loop's ``retry``)."""
        from vibe.core.stm import atomically

        with self._cond:
            if isinstance(slot, int):
                self.slot = slot
            self._published = slot
            self._idle = False
            self._reads = 0
            self._gen += 1
            # Under the condition, so that a read of the old value is never
            # counted for the new one.
            atomically(lambda tx: tx.write(self.slot_var, slot))
            self._cond.notify_all()

    def tick(self, by: int = 1) -> bool:
        """Move the clock ``by`` slots once the loop has decided this one."""
        if not self.await_decided():
            return False
        self.publish(self.slot + by)
        return True

    def release(self) -> None:
        from vibe.core.stm import wake_retrying

        with self._cond:
            self._released = True
            self._cond.notify_all()
        wake_retrying()


# ---------------------------------------------------------------------------
# The fake ChainDB
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Hdr:
    """A header with ``HasHeader`` fields; ``headerIsEBB`` is ``Nothing``."""

    slot: int
    hash: bytes
    block_no: int

    def get_header_fields(self) -> HeaderFields:
        return HeaderFields(slot=self.slot, block_no=self.block_no, hash=self.hash)

    def header_is_ebb(self) -> int | None:
        return None


class FakeChainDb:
    """The ChainDB API the forge loop reads, over a tip trailing ``slot_of()`` by ``lag``.

    The chain is the anchor, the tip's parent (``parent_gap`` slots before the
    tip, block 6) and the tip (block 7). The forker at a point on the chain
    gives ``ledger_state``; ``lost`` points give ``PointNotOnChain``.
    ``add_block_async`` records each block and answers ``result(blk)``
    (default: ``SuccesfullyAddedBlock`` of the block's own point); ``invalid``
    is ``getIsInvalidBlock``'s map.
    """

    def __init__(
        self,
        slot_of: Callable[[], int],
        lag: int = 1,
        parent_gap: int = 1,
        *,
        result: Callable[[Any], Any] | None = None,
        ledger_state: Any = None,
    ) -> None:
        self._slot_of = slot_of
        self.lag = lag
        self.parent_gap = parent_gap
        self._result = result
        self.ledger_state = (
            ledger_state
            if ledger_state is not None
            else SimpleNamespace(
                ledger_state=SimpleNamespace(era=CardanoEra.CONWAY), header_state=None
            )
        )
        self.added: list[tuple[Any, Any]] = []
        self.forker_points: list[Point] = []
        self.lost: set[Point] = set()
        self.invalid: dict[bytes, Any] = {}

    def _tip_slot(self) -> int:
        return self._slot_of() - self.lag

    def get_current_chain(self) -> AnchoredFragment[Hdr]:
        s = self._tip_slot()
        anchor = Anchor(s - self.parent_gap - 1, b"\x0f" * 32, 5)
        return AnchoredFragment(anchor, [Hdr(s - self.parent_gap, PARENT, 6), Hdr(s, TIP, 7)])

    def get_tip_point(self) -> Point:
        return Point(slot=self._tip_slot(), hash=TIP)

    @contextlib.contextmanager
    def with_read_only_forker_at_point(self, target: Any) -> Iterator[Any]:
        point = target.point
        self.forker_points.append(point)
        if point in self.lost:
            yield PointNotOnChain()
            return
        yield SimpleNamespace(roforker_get_ledger_state=lambda: self.ledger_state)

    async def add_block_async(self, punish: Any, blk: Any) -> Any:
        self.added.append((punish, blk))
        f = blk.get_header_fields()
        res = (
            self._result(blk)
            if self._result is not None
            else SuccesfullyAddedBlock(Point(slot=f.slot, hash=f.hash))
        )

        class _Promise:
            async def block_processed(self) -> Any:
                return res

        return _Promise()

    def get_is_invalid_block(self) -> WithFingerprint[Any]:
        return WithFingerprint(self.invalid.get, Fingerprint(0))


# ---------------------------------------------------------------------------
# Running the loop
# ---------------------------------------------------------------------------


@dataclass
class LoopRun:
    """What a :func:`run_loop` saw: the ChainDB, the forged blocks, the traces."""

    chain_db: FakeChainDb
    keys: PoolKeys
    pool_id: bytes
    traces: list[Any] = dataclasses.field(default_factory=list)
    eta0s: list[Nonce] = dataclasses.field(default_factory=list)
    raised: BaseException | None = None

    @property
    def forged(self) -> list[Any]:
        """The ``ForgedBlock`` s of the ``TraceForgedBlock`` events, in order."""
        from vibe.cardano.forge.trace import TraceForgedBlock

        return [ev.block for ev in self.traces if isinstance(ev, TraceForgedBlock)]

    def slots_of(self, event: type) -> list[int]:
        """The slots of the traced events of type ``event``."""
        return [ev.slot for ev in self.traces if isinstance(ev, event)]

    @property
    def blocks(self) -> list[Any]:
        """The ``HardForkBlock`` s the loop handed to ``addBlockAsync``."""
        return [blk for _p, blk in self.chain_db.added]


def loop_config(
    keys: PoolKeys, *, f: float = 0.999, start_slot: int = 100, **changes: Any
) -> NodeConfig:
    """A block producer's ``NodeConfig`` for the forge loop over :class:`FakeChainDb`.

    A system start ``start_slot`` 0.05 s slots ago, ``k = 1``; the devnet
    ``CardanoProtocolParams`` (the forge's block config) and a ``pInfoConfig``
    whose consensus config is :func:`hard_fork_consensus_config`.
    """
    fields: dict[str, Any] = {
        "network_magic": DEVNET_MAGIC,
        "pool_keys": keys,
        "security_param": 1,
        "active_slot_coeff": f,
        "system_start": datetime.now(UTC) - timedelta(seconds=start_slot * 0.05),
        "cardano_protocol_params": devnet_params(),
        "protocol_info": SimpleNamespace(
            pinfo_config=SimpleNamespace(protocol=hard_fork_consensus_config(f), ledger=None)
        ),
    }
    fields.update(changes)
    return NodeConfig(**fields)


def run_loop(
    keys: PoolKeys,
    *,
    lag: int = 1,
    slots: int = 12,
    start_slot: int = 100,
    parent_gap: int = 1,
    f: float = 0.999,
    view: Callable[[bytes, int], Any] | None = None,
    epoch_nonce: Nonce = Nonce(b"\x00" * 32),
    result: Callable[[Any], Any] | None = None,
    config_changes: dict[str, Any] | None = None,
    chain_db: Callable[[Callable[[], int]], FakeChainDb] | None = None,
    peer_tip_block_no: int | None = None,
    epoch_length: int = 10_000,
    epochs: Callable[[int, int], tuple[int, int] | None] | None = None,
    drive: Callable[[SlotTicks, LoopRun], bool] | None = None,
    start_known: bool = False,
) -> LoopRun:
    """Run the real forge loop through ``slots`` ticked slots over a :class:`FakeChainDb`.

    ``view(pool_id, slot)`` is the slot's ledger view (``None``: no ledger view,
    ``TraceNoLedgerView``); default our pool alone at sigma 1. The FORGE-6
    gates 3 and 4 see single-era epochs of ``epoch_length`` slots (the
    fake has no ledger state for ``tip_and_slot_epochs``); ``epochs(tip_slot,
    slot)`` replaces them (``test_forge_loop_epochs.py`` runs the real
    ``tip_and_slot_epochs`` over the preprod genesis ledger). ``drive(ticks,
    run)`` replaces the default ``slots`` ticks (it returns ``False`` when the
    loop ended). ``start_known``: the clock already knows ``start_slot``
    when the loop starts (otherwise it starts ``CurrentSlotUnknown``). An
    exception the
    loop raises ends the run early and is kept in ``raised``; a loop that ends
    without one before shutdown fails the run.
    """
    from vibe.cardano.forge.trace import TraceNoLedgerView

    ticks = SlotTicks(start_slot)
    if start_known:
        ticks.publish(start_slot)
    cdb = (
        chain_db(lambda: ticks.slot)
        if chain_db is not None
        else FakeChainDb(lambda: ticks.slot, lag, parent_gap, result=result)
    )
    pool_id = hashlib.blake2b(keys.cold_vk, digest_size=28).digest()
    run = LoopRun(cdb, keys, pool_id)
    config = loop_config(keys, f=f, start_slot=start_slot, **(config_changes or {}))

    def _view(trace: Any, _cfg: Any, slot: int, _unticked: Any) -> Any:
        v = view(pool_id, slot) if view is not None else sole_pool_view(pool_id)
        if v is None:
            trace(TraceNoLedgerView(slot, None))
            return None
        trace(TraceLedgerView(slot))
        return v

    def _tick(_cfg: Any, _slot: int, _unticked: Any, v: Any) -> Any:
        run.eta0s.append(epoch_nonce)
        return ticked_conway(v, epoch_nonce)

    from vibe.cardano.forge import trace as trace_mod

    real_trace = trace_mod.trace_forge_event

    def _trace(logger: Any, label: str, ev: Any) -> None:
        run.traces.append(ev)
        real_trace(logger, label, ev)

    shutdown = threading.Event()

    def _forge_thread() -> None:
        try:
            forge_loop_mod.forge_loop(
                config,
                ticks,
                shutdown,
                ticks,
                chain_db=cdb,
                peer_tip_tvar=(
                    None if peer_tip_block_no is None else SimpleNamespace(value=peer_tip_block_no)
                ),
            )
        except BaseException as exc:  # noqa: BLE001 -- the test inspects it
            run.raised = exc
        finally:
            ticks.exited()

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            forge_loop_mod,
            "tip_and_slot_epochs",
            (
                (lambda _cfg, _cdb, tip, slot: (tip // epoch_length, slot // epoch_length))
                if epochs is None
                else (lambda _cfg, _cdb, tip, slot: epochs(tip, slot))
            ),
        )
        mp.setattr(forge_loop_mod, "get_ledger_view", _view)
        mp.setattr(forge_loop_mod, "get_ticked_chain_dep_state", _tick)
        mp.setattr(trace_mod, "trace_forge_event", _trace)
        t = threading.Thread(target=_forge_thread, daemon=True)
        t.start()
        try:
            driven = (
                drive(ticks, run) if drive is not None else all(ticks.tick() for _ in range(slots))
            )
            ended = not driven or not ticks.await_decided()
        finally:
            shutdown.set()
            ticks.release()
            t.join(10)
    assert not t.is_alive()
    assert run.raised is not None or not ended, "the forge loop ended before shutdown"
    return run


# ---------------------------------------------------------------------------
# The node's ported ChainDB over the devnet database
# ---------------------------------------------------------------------------


class _Done(Exception):  # noqa: N818 -- a control-flow signal, not an error
    pass


def devnet_config(db: Path, **changes: Any) -> NodeConfig:
    """The node's ``NodeConfig`` for the devnet database (``protocolInfoCardano``)."""
    nc = build_node_configuration(
        ["run", "--config", str(DEVNET_CHAIN / "env/configuration.yaml")]
    )
    files = read_genesis_files(nc.protocol_config, nc.protocol_files)
    params = protocol_params_from_files(nc.protocol_config, files)
    genesis_dir = Path(nc.protocol_config.shelley.genesis_file).parent
    pinfo = protocol_info_cardano(io_has_fs(MountPoint(str(genesis_dir))), params)
    return NodeConfig(
        network_magic=DEVNET_MAGIC,
        db_path=db,
        cardano_protocol_params=params,
        protocol_info=pinfo,
        security_param=5,
        active_slot_coeff=0.05,
        **changes,
    )


def with_devnet_chain_db[T](
    tmp_path: Path,
    body: Callable[[NodeConfig, Any], T],
    monkeypatch: pytest.MonkeyPatch | None = None,
    *,
    empty: bool = False,
    snapshot: str = "1293_db-analyser",
    **config_changes: Any,
) -> T:
    """Open the node's ChainDB over a copy of the devnet database and run ``body`` on it.

    ``run_with`` and the production ``_open_node`` open it (``openChainDB``,
    the LedgerDB replayed from db-analyser's ``snapshot``, by default 1293, to
    1812; ``empty``: a fresh database, from genesis); ``body`` runs where
    the node starts its threads, and the registry closes the ChainDB after it.
    """
    db = tmp_path / "db"
    if empty:
        db.mkdir()
    else:
        shutil.copytree(DEVNET_CHAIN / "immutable", db / "immutable")
        shutil.copytree(DEVNET_CHAIN / "snapshot" / snapshot, db / "ledger" / snapshot)
        (db / "protocolMagicId").write_text(str(DEVNET_MAGIC))
    config = devnet_config(db, **config_changes)
    out: list[T] = []

    def start_threads(cfg: NodeConfig, chain_db: Any, _threads: Any) -> None:
        out.append(body(cfg, chain_db))
        raise _Done

    with contextlib.ExitStack() as stack:
        mp = (
            monkeypatch
            if monkeypatch is not None
            else stack.enter_context(pytest.MonkeyPatch.context())
        )
        mp.setattr(node_run._SHUTDOWN_MASK, "masked", False)
        with pytest.raises(_Done):
            node_run.run_with(
                db,
                DEVNET_MAGIC,
                lambda reg, clean: node_run._open_node(
                    config, reg, clean, start_threads=start_threads
                ),
            )
    return out[0]


# ---------------------------------------------------------------------------
# Forging a block directly
# ---------------------------------------------------------------------------


def hot_key_at(ocert: Any, kes_sk: Any, evolution: int) -> Any:
    """A ``HotKey`` at ``evolution`` (``mkHotKeyAtEvolution``, ouroboros-consensus-protocol
    Ouroboros/Consensus/Protocol/Ledger/HotKey.hs:229-243), the key evolved first.
    """
    from vibe.cardano.consensus.protocol.hotkey import mk_hot_key_at_evolution
    from vibe.cardano.crypto.kes import kes_update

    for t in range(evolution):
        evolved = kes_update(kes_sk, t)
        assert evolved is not None
        kes_sk = evolved
    return mk_hot_key_at_evolution(evolution, ocert, kes_sk, ocert.kes_period, 62)


def forge_on(slot: int, ctx: Any, kes_sk: Any, params: Any = None) -> Any:
    """``forge_block`` a Conway block in ``slot`` on ``ctx`` with a fresh KES key.

    ``verifyBlockIntegrity`` checks the header's KES period, so the opcert
    starts at the slot's period (evolution 0). The VRF proof is a placeholder:
    the block is well formed but no ledger elects its issuer.
    """
    from vibe.cardano.consensus.protocol.praos import PraosIsLeader
    from vibe.cardano.consensus.protocol.praos_common import (
        PraosCanBeLeader,
        PraosCredentialsUnsound,
    )
    from vibe.cardano.crypto.kes import kes_derive_vk
    from vibe.cardano.crypto.vrf import VRF_OUTPUT_SIZE, VRF_PROOF_SIZE, CertifiedVRF
    from vibe.cardano.forge.block import forge_block
    from vibe.cardano.ledger.core.keys import VKey
    from vibe.cardano.protocol.praos.header import OCert

    params = params if params is not None else devnet_params()
    genesis = params.cardano_ledger_transition_config.shelley_genesis
    period = slot // genesis.sg_slots_per_kes_period
    ocert = OCert(vk_hot=kes_derive_vk(kes_sk), n=0, kes_period=period, sigma=b"\x44" * 64)
    return forge_block(
        slot=slot,
        is_leader=PraosIsLeader(
            CertifiedVRF(output=b"\x22" * VRF_OUTPUT_SIZE, proof=b"\x11" * VRF_PROOF_SIZE)
        ),
        block_context=ctx,
        mempool_txs=[],
        hot_key=hot_key_at(ocert, kes_sk, 0),
        can_be_leader=PraosCanBeLeader(
            praos_can_be_leader_cold_ver_key=VKey(b"\xbb" * 32),
            praos_can_be_leader_sign_key_vrf=b"\x00" * 32 + b"\xcc" * 32,
            praos_can_be_leader_credentials_source=PraosCredentialsUnsound(ocert, kes_sk),
        ),
        protocol_version=params.cardano_protocol_version,
        era=CardanoEra.CONWAY,
        shelley_genesis=genesis,
    )
