"""The forge loop's block context (M7.8.5b): ``getBlockContext`` over the ChainDB.

Haskell's ``forge`` takes the block number and predecessor of the block it
forges from ``getBlockContext`` (vendor/ouroboros-consensus/
ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/
Consensus/NodeKernel/Forge.hs:162-182 at 88ae3dbc): ``mkCurrentBlockContext
currentSlot <$> ChainDB.getCurrentChain``, and on a ``Left`` it traces the
event and exits early, so no block is forged in that slot.

Evidence, strongest first:

* **Haskell-written chain through the node's ChainDB**: the 460 Conway blocks
  an 11.2.4 node wrote to the ImmutableDB fixture chunks 30380-30382. The
  first is the ImmutableDB tip (as after a Mithril import) and the rest are
  added one at a time to the ChainDB the node runs. Before each block ``B``
  (parent ``P``) is added, forging in ``slot(B)`` gives ``B``'s block number
  and previous hash, and the header ``forge_block`` makes from that context
  decodes to ``B``'s slot, block number and previous hash. After ``B`` is
  added, ``slot(B)`` gives the same context (a sibling of ``B``, the EQ branch,
  Forge.hs:251-261) and ``slot(B) - 1`` gives ``TraceBlockFromFuture``
  (Forge.hs:226-250). The ImmutableDB tip's own slot gives
  ``TraceSlotIsImmutable`` (Forge.hs:216-220). Run at preview's ``k = 432``
  and at ``k = 1``, where the fragment holds only the tip and its predecessor
  comes from the ImmutableDB or VolatileDB.
* **Genesis**: an empty ChainDB gives ``BlockContext (expectedFirstBlockNo)
  GenesisPoint`` (Forge.hs:213-215), and a lone first block in the forge slot
  gives its sibling on genesis, the corner case ``prop_simple_real_pbft_convergence``
  exercises (vendor/ouroboros-consensus/ouroboros-consensus-cardano/test/
  byron-test/Test/ThreadNet/Byron.hs:366-373).
* **The running forge loop**: with the tip in the forge slot every block the
  loop hands to the ChainDB is a sibling (the tip's block number, on the tip's
  predecessor); with the tip in a later slot it forges nothing.
"""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import hashlib
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW
from vibe.cardano.consensus import slot_arithmetic
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, era_of_block_tag
from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    CardanoTriggerHardForkAtDefaultVersion,
    CardanoTriggerHardForkAtEpoch,
    read_cardano_protocol_params,
)
from vibe.cardano.consensus.protocol.hotkey import HotKey, mk_hot_key_at_evolution
from vibe.cardano.consensus.protocol.praos import PraosIsLeader
from vibe.cardano.consensus.protocol.praos_common import (
    PraosCanBeLeader,
    PraosCredentialsUnsound,
)
from vibe.cardano.consensus.shelley.block import (
    header_block_no,
    header_prev_hash,
    mk_shelley_header,
)
from vibe.cardano.consensus.slot_arithmetic import SlotConfig
from vibe.cardano.crypto.kes import CARDANO_KES_DEPTH, kes_derive_vk, kes_keygen, kes_update
from vibe.cardano.crypto.vrf import VRF_OUTPUT_SIZE, VRF_PROOF_SIZE, CertifiedVRF
from vibe.cardano.forge.api import BlockContext, TraceBlockFromFuture, TraceSlotIsImmutable
from vibe.cardano.forge.block import forge_block
from vibe.cardano.ledger.core.keys import VKey
from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, Anchor
from vibe.cardano.network.block import ORIGIN, BlockHash, Point
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.cardano.node.config import NodeConfig
from vibe.cardano.node.forge_loop import current_chain, forge_era, forge_loop, get_block_context
from vibe.cardano.protocol.praos.header import OCert, decode_header
from vibe.cardano.serialization import legacy_cbor
from vibe.cardano.serialization.block import decode_block_header_from_array
from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block
from vibe.cardano.storage.chaindb import ChainDB, FragmentEntry
from vibe.cardano.storage.immutable_db.api import Tip
from vibe.cardano.storage.ledger import LedgerDB
from vibe.cardano.testing.chain_blocks import (
    add_inline,
    open_immutable_db,
    open_volatile_db,
    synth_block,
)

from .test_node import _make_pool_keys

TESTS = Path(__file__).resolve().parents[1]
IMMUTABLE = TESTS / "fixtures/haskell-db/preview/immutable"
CHUNKS = (30380, 30381, 30382)
REPO = Path(__file__).resolve().parents[4]
DEVNET = REPO / "tests/conformance/vectors/ledger/devnet-conway/env/configuration.yaml"
PREVIEW_CHUNK_SIZE = 4320  # 10k slots, k = 432 (the fixture chunks are numbered in it)


# ---------------------------------------------------------------------------
# The Haskell-written chain
# ---------------------------------------------------------------------------


def _fixture_blocks() -> list[bytes]:
    """Every block of the three Conway chunks, cut at the secondary index's
    block offsets (``Secondary.Entry`` is 56 bytes, blockOffset first,
    ImmutableDB/Impl/Index/Secondary.hs:60-104).
    """
    out = []
    for chunk in CHUNKS:
        data = (IMMUTABLE / f"{chunk:05d}.chunk").read_bytes()
        sec = (IMMUTABLE / f"{chunk:05d}.secondary").read_bytes()
        offsets = [int.from_bytes(sec[i : i + 8]) for i in range(0, len(sec), 56)] + [len(data)]
        out.extend(data[a:b] for a, b in zip(offsets, offsets[1:], strict=False))
    assert len(out) == 460
    return out


def hot_key_at(ocert: OCert, kes_sk: Any, evolution: int) -> HotKey:
    """A ``HotKey`` at ``evolution`` (``mkHotKeyAtEvolution``, ouroboros-consensus-protocol
    Ouroboros/Consensus/Protocol/Ledger/HotKey.hs:229-243): the key is evolved with
    ``updateKES`` first, as that function expects.
    """
    for t in range(evolution):
        evolved = kes_update(kes_sk, t)
        assert evolved is not None
        kes_sk = evolved
    return mk_hot_key_at_evolution(evolution, ocert, kes_sk, ocert.kes_period, 62)


def _is_leader() -> PraosIsLeader:
    return PraosIsLeader(
        CertifiedVRF(output=b"\x22" * VRF_OUTPUT_SIZE, proof=b"\x11" * VRF_PROOF_SIZE)
    )


@functools.cache
def _devnet_params() -> Any:
    """``CardanoProtocolParams`` of the devnet configuration (every era at epoch 0)."""
    npc = build_node_configuration(["run", "--config", str(DEVNET)]).protocol_config
    return read_cardano_protocol_params(npc)


def _forge(slot: int, ctx: BlockContext, kes_sk: Any) -> Any:
    # verifyBlockIntegrity checks the header's KES period: the fresh key's
    # opcert starts at the slot's period (evolution 0).
    params = _devnet_params()
    genesis = params.cardano_ledger_transition_config.shelley_genesis
    period = slot // genesis.sg_slots_per_kes_period
    ocert = OCert(vk_hot=kes_derive_vk(kes_sk), n=0, kes_period=period, sigma=b"\x44" * 64)
    return forge_block(
        slot=slot,
        is_leader=_is_leader(),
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


def _chain_db(tmp_path: Path, k: int, first_chunk: int = 0) -> tuple[ChainDB, Any]:
    # The Haskell-format ImmutableDB with preview's chunk size (10k, k = 432).
    # The fixture chain starts it at its own first chunk, so no empty chunk is
    # written before it.
    imm = open_immutable_db(
        tmp_path / "immutable", chunk_size=PREVIEW_CHUNK_SIZE, first_chunk=first_chunk
    )
    return ChainDB(imm, open_volatile_db(), LedgerDB(k=k), k=k), imm


@pytest.mark.golden
@pytest.mark.parametrize("k", [432, 1])
def test_haskell_chain_replayed_through_the_chaindb(tmp_path: Path, k: int) -> None:
    """Forging on the node's ChainDB as it adopts the Haskell-forged chain gives
    each next block's own block number and previous hash; the block's own slot
    after it is adopted gives its sibling; an earlier slot gives no block.
    """
    raws = _fixture_blocks()
    chain_db, imm = _chain_db(tmp_path, k, first_chunk=CHUNKS[0])
    first = decode_cardano_disk_block(raws[0]).get_header()
    imm.append_block(decode_cardano_disk_block(raws[0]))
    # The legacy initial chain selection: no volatile candidate, so the tip is
    # the ImmutableDB's (``curChain = Empty``, ChainSel.hs:166-169).
    assert asyncio.run(chain_db.initial_chain_selection()) == 0
    imm_tip = imm.get_tip()
    chain_db.set_immutable_tip(imm_tip.slot_no, imm_tip.hash, block_number=imm_tip.block_no)

    # Only the ImmutableDB tip: the chain is Empty (Anchor tip), and the tip's
    # slot, or any before it, is immutable.
    imm_point = Point(first.slot, first.hash)
    assert current_chain(chain_db).null()
    assert current_chain(chain_db).anchor == Anchor(first.slot, first.hash, first.block_no)
    for slot in (first.slot, first.slot - 1):
        assert get_block_context(chain_db, slot) == TraceSlotIsImmutable(
            slot, imm_point, first.block_no
        )

    kes_sk = kes_keygen(CARDANO_KES_DEPTH)
    parent = first
    for raw in raws[1:]:
        hdr = decode_cardano_disk_block(raw).get_header()
        assert hdr.prev_hash == BlockHash(parent.hash)
        expected = BlockContext(hdr.block_no, Point(parent.slot, parent.hash))

        ctx = get_block_context(chain_db, hdr.slot)
        assert ctx == expected
        forged = mk_shelley_header(
            decode_full(
                ERA_PROT_VER_LOW["Conway"],
                "Header",
                decode_header,
                _forge(hdr.slot, ctx, kes_sk).block.header_cbor,
            )
        )
        assert forged.get_header_fields().slot == hdr.slot
        assert header_block_no(forged) == hdr.block_no
        assert header_prev_hash(forged) == hdr.prev_hash

        era_tag, block = legacy_cbor.loads(raw)
        vrf = decode_block_header_from_array(block, era_of_block_tag(era_tag)[0]).vrf_output
        res = chain_db.add_block_inline(
            hdr.slot, hdr.hash, parent.hash, hdr.block_no, raw, vrf_output=vrf
        )
        assert res.adopted

        # B is the tip, in the forge slot: a sibling of B, on B's parent.
        assert get_block_context(chain_db, hdr.slot) == expected
        assert get_block_context(chain_db, hdr.slot - 1) == TraceBlockFromFuture(
            hdr.slot - 1, hdr.slot
        )
        parent = hdr
    chain_db.close()


def test_genesis_and_a_lone_first_block(tmp_path: Path) -> None:
    """An empty ChainDB is ``Empty AnchorGenesis``: block 0 on ``GenesisPoint``
    in any slot (Forge.hs:213-215; Cardano's ``expectedFirstBlockNo`` is Byron's
    ``BlockNo 0``, Byron/Ledger/HeaderValidation.hs:39). With the first block
    ``a`` in slot 5, slot 5 forges a sibling of ``a`` on genesis
    (Byron.hs:366-373), slot 6 builds on ``a``, slot 4 is from the future.
    A second block, with ``k = 1``, leaves only itself in the fragment, so
    its sibling's predecessor comes from storage.
    """
    chain_db, _ = _chain_db(tmp_path, 1)
    assert current_chain(chain_db).anchor == ANCHOR_GENESIS
    for slot in (0, 5, 10**6):
        assert get_block_context(chain_db, slot) == BlockContext(0, ORIGIN)

    a = synth_block(5, 0, None)
    assert add_inline(chain_db, a).adopted
    assert get_block_context(chain_db, 5) == BlockContext(0, ORIGIN)
    assert get_block_context(chain_db, 6) == BlockContext(1, Point(5, a.hash))
    assert get_block_context(chain_db, 4) == TraceBlockFromFuture(4, 5)

    b = synth_block(7, 1, a.hash)
    assert add_inline(chain_db, b).adopted
    assert get_block_context(chain_db, 7) == BlockContext(1, Point(5, a.hash))
    assert get_block_context(chain_db, 8) == BlockContext(2, Point(7, b.hash))
    chain_db.close()


def test_no_chain_db_is_genesis() -> None:
    """Without a ChainDB the chain is ``Empty AnchorGenesis``."""
    assert get_block_context(None, 9) == BlockContext(0, ORIGIN)


# ---------------------------------------------------------------------------
# The running forge loop
# ---------------------------------------------------------------------------

SLOT = 0.05
K = 1
F = 0.999  # elected in almost every slot; swindow = ceiling(3 * K / F) = 4

PARENT = b"\x10" * 32
TIP = b"\x11" * 32

#: The slot the loop's clock is in when a run starts; each run ticks it ``slots`` times.
START_SLOT = 100


class _Lock:
    def read(self) -> _Lock:
        return self

    def __enter__(self) -> None:
        return None

    def __exit__(self, *_exc: object) -> None:
        return None


class _SlotTicks:
    """The forge loop's clock, which the test moves on one slot at a time.

    The loop reads the current slot with ``wall_clock_to_slot`` (``_run_loop``
    makes that read ``slot``) and waits for the next slot on its
    ``block_received_event``, which is this object: ``wait`` returns only when
    the test ticks. So the loop decides every ticked slot exactly once, on the
    chain as it is in that slot, however late its thread runs. That is the
    shape of Haskell's forge loop, which runs ``forge`` once per change of
    ``knownSlotWatcher`` (NodeKernel.hs:545-560, BlockchainTime/API.hs:57-70 at
    88ae3dbc); ThreadNet drives it from a mock clock as well (``OracularClock``,
    Test/ThreadNet/Network.hs:352-362).

    The test used to run the loop for 0.6 s of wall time against a tip that
    followed the wall clock. A forge thread held up for that long forged
    nothing, and one held up between reading its slot and reading the chain saw
    the tip a slot ahead (``TraceBlockFromFuture``).
    """

    def __init__(self, slot: int) -> None:
        self.slot = slot
        self._cond = threading.Condition()
        self._waiting = False  # the loop has decided its slot and waits for the next
        self._ticked = False
        self._released = False
        self._exited = False

    # The loop's side: its block_received_event.
    def wait(self, timeout: float | None = None) -> bool:
        with self._cond:
            self._waiting = True
            self._cond.notify_all()
            self._cond.wait_for(lambda: self._ticked or self._released)
            self._ticked = False
            self._waiting = False
        return True

    def clear(self) -> None:
        return None

    def exited(self) -> None:
        with self._cond:
            self._exited = True
            self._cond.notify_all()

    # The test's side.
    def await_decided(self) -> None:
        """Block until the loop has decided its slot and waits for the next one.

        The 60 s bound only catches a hung loop; nothing is decided by it.
        """
        with self._cond:
            done = self._cond.wait_for(
                lambda: (self._waiting and not self._ticked) or self._exited, timeout=60
            )
            assert done, "the forge loop never came back to wait for the next slot"
            assert not self._exited, "the forge loop ended before shutdown"

    def tick(self) -> None:
        """Move the clock to the next slot once the loop has decided this one."""
        self.await_decided()
        with self._cond:
            self.slot += 1
            self._ticked = True
            self._cond.notify_all()

    def release(self) -> None:
        with self._cond:
            self._released = True
            self._cond.notify_all()


class _Trailing:
    """The chain's tip ``lag`` slots behind the loop's slot (negative: ahead), its
    parent ``parent_gap`` slots before it; re-read on every access.
    """

    def __init__(self, ticks: _SlotTicks, lag: int, parent_gap: int = 1) -> None:
        self._ticks = ticks
        self._lag = lag
        self._parent_gap = parent_gap

    def _tip_slot(self) -> int:
        return self._ticks.slot - self._lag

    @property
    def tip(self) -> SimpleNamespace:
        return SimpleNamespace(
            value=SimpleNamespace(slot=self._tip_slot(), block_hash=TIP, block_number=7)
        )

    @property
    def fragment(self) -> SimpleNamespace:
        s = self._tip_slot()
        entries = [
            FragmentEntry(s - self._parent_gap, PARENT, 6, b"\x0f" * 32, None),
            FragmentEntry(s, TIP, 7, PARENT, None),
        ]
        return SimpleNamespace(value=(entries, {}))


def _sole_pool_view(pool_id: bytes) -> Any:
    """A ledger view whose ``plvPoolDistr`` holds only ``pool_id``, at sigma 1."""
    from fractions import Fraction as _F

    from vibe.cardano.consensus.protocol.praos import PraosLedgerView
    from vibe.cardano.ledger.core.base_types import ProtVer, unsafe_non_zero
    from vibe.cardano.ledger.core.coin import Coin, CompactCoin
    from vibe.cardano.ledger.core.state.pool_distr import IndividualPoolStake, PoolDistr

    entry = IndividualPoolStake(_F(1), CompactCoin(1), b"\x00" * 32, None)
    return PraosLedgerView(
        PoolDistr({pool_id: entry}, unsafe_non_zero(Coin(1))), 1100, 65536, ProtVer(10, 0)
    )


def _run_loop(
    lag: int,
    slots: int = 12,
    *,
    result: Any = None,
    receive_loop: asyncio.AbstractEventLoop | None = None,
    parent_gap: int = 1,
    params: Any = True,
) -> list[dict[str, Any]]:
    """Run the forge loop through ``slots`` slots, ticked one at a time
    (:class:`_SlotTicks`), against a ChainDB whose tip trails the loop's slot by
    ``lag`` slots, its parent ``parent_gap`` slots before the tip; every block it
    forges is recorded and answered with ``result`` (default: not adopted).
    ``receive_loop`` is the kernel's receive-thread loop, where the
    adopted-block apply runs. ``params`` is the config's ``CardanoProtocolParams``
    (default: the devnet configuration's).
    """
    keys = _make_pool_keys()
    start = datetime.now(UTC) - timedelta(seconds=START_SLOT * SLOT)
    config = NodeConfig(
        network_magic=42,
        pool_keys=keys,
        slot_length=SLOT,
        epoch_length=10_000,
        security_param=K,
        active_slot_coeff=F,
        system_start=start,
        cardano_protocol_params=_devnet_params() if params is True else params,
    )
    sc = SlotConfig(system_start=start, slot_length=SLOT, epoch_length=10_000)
    pool_id = hashlib.blake2b(keys.cold_vk, digest_size=28).digest()
    view = _sole_pool_view(pool_id)
    kernel = SimpleNamespace(
        epoch_nonce=SimpleNamespace(value=b"\x00" * 32),
        ledger_view=lambda _slot: view,
        leader_stake_unproven=lambda _slot: None,
    )
    if receive_loop is not None:
        kernel._receive_loop = receive_loop
    added: list[dict[str, Any]] = []

    def _add_block_inline(**kw: Any) -> Any:
        added.append(kw)
        return SimpleNamespace(adopted=False) if result is None else result

    ticks = _SlotTicks(START_SLOT)
    trailing = _Trailing(ticks, lag, parent_gap)

    class _ChainDB:
        praos_nonce_tvar = SimpleNamespace(value=b"\x00" * 32)
        praos_state_tvar = None
        immutable_db = SimpleNamespace(get_tip=lambda: ORIGIN)
        _lock = _Lock()
        _tip = None
        ledger_db = None
        add_block_inline = staticmethod(_add_block_inline)

        @property
        def tip_tvar(self) -> SimpleNamespace:
            return trailing.tip

        @property
        def fragment_tvar(self) -> SimpleNamespace:
            return trailing.fragment

    shutdown = threading.Event()

    def _forge_thread() -> None:
        try:
            forge_loop(config, sc, shutdown, ticks, chain_db=_ChainDB(), node_kernel=kernel)
        finally:
            ticks.exited()

    with pytest.MonkeyPatch.context() as mp:
        # The loop imports wall_clock_to_slot from slot_arithmetic when it starts.
        mp.setattr(slot_arithmetic, "wall_clock_to_slot", lambda _t, _sc: ticks.slot)
        t = threading.Thread(target=_forge_thread, daemon=True)
        t.start()
        try:
            for _ in range(slots):
                ticks.tick()
            ticks.await_decided()  # the last ticked slot is decided too
        finally:
            shutdown.set()
            ticks.release()
            t.join(5)
    assert not t.is_alive()
    return added


def _header_body(kw: dict[str, Any]) -> list[Any]:
    return legacy_cbor.loads(kw["header_cbor"][1].value)[0]


def test_loop_tip_in_the_forge_slot_forges_a_sibling() -> None:
    """EQ branch (Forge.hs:251-261): the tip's own block number on the tip's
    predecessor, where a child (``blockNo + 1`` in its parent's slot) would be
    rejected by Haskell's envelope check.
    """
    added = _run_loop(0)
    assert added
    for kw in added:
        assert kw["block_number"] == 7
        assert kw["predecessor_hash"] == PARENT
        body = _header_body(kw)
        assert body[0] == 7
        assert body[1] == kw["slot"]
        assert body[2] == PARENT


def test_loop_header_has_the_nodes_protocol_version_and_era() -> None:
    """The forged header's ``protVer`` is the block config's
    ``shelleyProtocolVersion`` (Shelley/Ledger/Forge.hs:69), which
    ``protocolInfoCardano`` sets to ``cardanoProtocolVersion`` (Cardano/Node.hs:627-641):
    ``ProtVer 11 6`` for cardano-node 11.2.4 (Protocol/Cardano.hs:192-194), not
    the old fixed ``(11, 0)``. The fragment entry is tagged with the block's era
    (Conway, era index 6), and the stored block is ``encodeDiskHfcBlock`` with
    Conway's tag 7 (Cardano/Node.hs:159-180).
    """
    added = _run_loop(1)
    assert added
    for kw in added:
        assert _header_body(kw)[9] == [11, 6]
        assert kw["header_cbor"][0] == CardanoEra.CONWAY
        assert kw["cbor_bytes"][:2] == b"\x82\x07"


def test_loop_without_protocol_params_forges_nothing(caplog: pytest.LogCaptureFixture) -> None:
    """A config with no ``CardanoProtocolParams`` (only hand-built test configs)
    has no block config: the forge is logged as failed and nothing is stored.
    """
    with caplog.at_level("ERROR", logger="vibe.cardano.node.forge_loop"):
        assert _run_loop(1, params=None) == []
    assert any("no CardanoProtocolParams" in r.getMessage() for r in caplog.records)


def test_loop_tip_before_the_forge_slot_builds_on_it() -> None:
    """LT branch (Forge.hs:221-225): ``succ (blockNo tip)`` on the tip."""
    added = _run_loop(1)
    assert added
    for kw in added:
        assert kw["block_number"] == 8
        assert kw["predecessor_hash"] == TIP
        assert _header_body(kw)[2] == TIP


def test_loop_tip_from_the_future_forges_nothing() -> None:
    """GT branch (Forge.hs:226-250): ``TraceBlockFromFuture``, exit early."""
    assert _run_loop(-1) == []


#: ``swindow = ceiling(3k / f)`` (computeStabilityWindow, cardano-ledger
#: Shelley/StabilityWindow.hs:18-21) at the loop's ``K`` and ``F``.
SWINDOW = 4


def test_loop_sibling_forecasts_from_the_tips_parent(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The ledger view comes from the ledger state at ``bcPrevPoint``
    (``withReadOnlyForkerAtPoint chainDB (SpecificPoint bcPrevPoint)`` then
    ``getLedgerView``, NodeKernel/Forge.hs:91-100, 327-356 at 88ae3dbc), and
    Shelley's ``ledgerViewForecastAt`` answers only slots below ``maxFor =
    swindow + succWithOrigin at``, ``at`` being that state's tip slot
    (Shelley/Ledger/SupportsProtocol.hs:55-77); otherwise ``TraceNoLedgerView``
    and exit early.

    For a sibling (the EQ branch) ``bcPrevPoint`` is the tip's parent, not the
    tip. With the tip in the forge slot and its parent ``swindow + 1`` slots
    before it, ``maxFor = parent + 1 + swindow`` is the forge slot itself, so
    nothing is forged, though the tip's own state (``maxFor = slot + 1 +
    swindow``) would forecast it. The loop does reach the block context first.
    """
    with caplog.at_level("DEBUG", logger="vibe.cardano.node.forge_loop"):
        added = _run_loop(0, parent_gap=SWINDOW + 1)
    contexts = [r for r in caplog.records if getattr(r, "event", None) == "BlockContext"]
    assert contexts, "the loop never reached getBlockContext"
    assert added == []


def test_loop_sibling_inside_the_parents_forecast_range_is_forged() -> None:
    """The other side of the edge: the parent ``swindow`` slots before the tip
    gives ``maxFor = forge slot + 1``, inside the range, so the loop forges the
    sibling on the parent (Forge.hs:251-261; SupportsProtocol.hs:55-56).
    """
    added = _run_loop(0, parent_gap=SWINDOW)
    assert added
    for kw in added:
        assert kw["block_number"] == 7
        assert kw["predecessor_hash"] == PARENT


def test_chaindb_adopting_a_forged_sibling_is_a_depth_one_switch(tmp_path: Path) -> None:
    """A sibling forged in the tip's slot (the EQ branch) that wins the Praos
    tiebreak is a fork switch: chain selection rolls the tip back and adopts the
    sibling, ``getRollback chainDiff == 1``. Haskell validates the candidate on
    a LedgerDB fork rolled back by that much (``validateCandidate`` passes
    ``rollback`` to ``LedgerDB.validateFork``, ChainDB/Impl/ChainSel.hs:1303-1309
    at 88ae3dbc) and commits it in ``switchTo`` (ChainSel.hs:903-958), so no
    ledger state of the old tip survives.
    """
    chain_db, _ = _chain_db(tmp_path, 432)
    parent = synth_block(10, 1, None, salt="p")
    tip = synth_block(11, 2, parent.hash, salt="t", vrf_output=b"\xff" * 64)
    assert add_inline(chain_db, parent).adopted
    assert add_inline(chain_db, tip).adopted
    assert get_block_context(chain_db, 11) == BlockContext(2, Point(10, parent.hash))

    # The lowest VRF output wins the tiebreak against the tip's highest one.
    sibling = synth_block(11, 2, parent.hash, salt="s", vrf_output=b"\x00" * 64)
    res = add_inline(chain_db, sibling)
    assert res.adopted
    assert res.new_tip == (11, sibling.hash, 2)
    assert res.rollback_depth == 1
    assert res.removed_hashes == {tip.hash}
    chain_db.close()


def test_loop_applies_an_adopted_sibling_with_the_switchs_rollback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The forged block goes through chain selection like any other
    (``addBlockToChainDB`` -> ``ChainDB.addBlockAsync``, NodeKernel/Forge.hs:
    149, 274-286), so when adopting the sibling switches forks, the ledger
    bookkeeping of the adopted block unwinds the rolled-back tip first, as the
    peer path does with ``result.rollback_depth``. Before the fix the forge
    passed ``rollback_depth=0`` and the old tip's journal entry stayed applied.
    """
    from vibe.cardano.node import ledger_updater
    from vibe.cardano.storage.chaindb import ChainSelectionResult

    applied: list[dict[str, Any]] = []

    async def _record(**kw: Any) -> None:
        applied.append(kw)

    monkeypatch.setattr(ledger_updater, "apply_adopted_block", _record)

    loop = asyncio.new_event_loop()
    runner = threading.Thread(target=loop.run_forever, daemon=True)
    runner.start()
    try:
        switch = ChainSelectionResult(
            adopted=True,
            new_tip=(0, b"\x12" * 32, 7),
            rollback_depth=1,
            removed_hashes={TIP},
            intersection_hash=PARENT,
        )
        added = _run_loop(0, result=switch, receive_loop=loop)
    finally:
        loop.call_soon_threadsafe(loop.stop)
        runner.join(5)
        loop.close()

    assert added
    assert len(applied) == len(added)
    for kw, blk in zip(applied, added, strict=True):
        assert kw["path_label"] == "forge_self"
        assert kw["require_block_on_chain_hash"] == blk["block_hash"]
        assert kw["slot"] == blk["slot"]
        assert kw["rollback_depth"] == 1


# ---------------------------------------------------------------------------
# Every branch of the fragment adapter (``current_chain``)
# ---------------------------------------------------------------------------


def _entry(slot: int, n: int, h: bytes, pred: bytes, era: int = 7) -> FragmentEntry:
    return FragmentEntry(slot, h, n, pred, [era, legacy_cbor.CBORTag(24, b"")])


class _Store:
    """A ChainDB with a fixed fragment, tip, ImmutableDB tip and VolatileDB index."""

    def __init__(
        self,
        entries: list[FragmentEntry],
        *,
        tip: Any = None,
        imm: tuple[int, bytes, int] | None = None,
        volatile: dict[bytes, Any] | None = None,
    ) -> None:
        self.fragment_tvar = SimpleNamespace(value=(entries, {}))
        self.tip_tvar = SimpleNamespace(value=tip)
        # ImmutableDB.getTip: the (slot, hash, block number) tip, or Origin.
        tip_ = ORIGIN if imm is None else Tip(imm[0], False, imm[2], imm[1])
        self.immutable_db = SimpleNamespace(get_tip=lambda: tip_)
        vol = volatile or {}
        self.volatile_db = SimpleNamespace(get_block_info=lambda: vol.get)


H = [bytes([0xA0 + i]) * 32 for i in range(8)]


def test_adapter_empty_fragment_is_anchored_at_the_tip() -> None:
    """No entries but a tip (the ImmutableDB tip): ``Empty (Anchor tip)``, so its
    slot is immutable and the next slot builds on it (Forge.hs:216-220).
    """
    db = _Store([], tip=SimpleNamespace(slot=50, block_hash=H[1], block_number=9))
    assert current_chain(db).anchor == Anchor(50, H[1], 9)
    assert get_block_context(db, 50) == TraceSlotIsImmutable(50, Point(50, H[1]), 9)
    assert get_block_context(db, 51) == BlockContext(10, Point(50, H[1]))


def test_adapter_newest_entry_at_the_immutable_tip_is_the_anchor() -> None:
    """The ChainDB keeps the ImmutableDB tip as a fragment entry; Haskell's current
    chain never holds it as a header, so it is the anchor.
    """
    db = _Store([_entry(40, 8, H[0], H[7]), _entry(50, 9, H[1], H[0])], imm=(50, H[1], 9))
    assert current_chain(db).null()
    assert get_block_context(db, 50) == TraceSlotIsImmutable(50, Point(50, H[1]), 9)


def test_adapter_lone_entry_on_the_immutable_tip() -> None:
    db = _Store([_entry(50, 9, H[1], H[0])], imm=(40, H[0], 8))
    assert get_block_context(db, 50) == BlockContext(9, Point(40, H[0]))


def test_adapter_lone_entry_on_a_volatile_block() -> None:
    info = SimpleNamespace(slot_no=45, block_no=8)
    db = _Store([_entry(50, 9, H[1], H[0])], imm=(30, H[5], 7), volatile={H[0]: info})
    assert get_block_context(db, 50) == BlockContext(9, Point(45, H[0]))


def test_adapter_lone_entry_with_an_unknown_predecessor_forges_nothing_in_its_slot() -> None:
    """With no store holding the predecessor, the entry is the anchor: its slot
    traces ``TraceSlotIsImmutable`` instead of guessing the predecessor's slot.
    """
    db = _Store([_entry(50, 9, H[1], H[0])], imm=(30, H[5], 7))
    assert current_chain(db).anchor == Anchor(50, H[1], 9)
    assert get_block_context(db, 50) == TraceSlotIsImmutable(50, Point(50, H[1]), 9)
    assert get_block_context(db, 51) == BlockContext(10, Point(50, H[1]))


def test_adapter_byron_tip_in_the_forge_slot_is_not_supported() -> None:
    """``headerIsEBB`` of a Byron header (era tag 0) is DEFER-LOW, as in 8.5a;
    other slots never ask it.
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import ByronBlockNotSupported

    db = _Store([_entry(40, 8, H[0], H[7], era=0), _entry(50, 9, H[1], H[0], era=0)])
    with pytest.raises(ByronBlockNotSupported):
        get_block_context(db, 50)
    assert get_block_context(db, 51) == BlockContext(10, Point(50, H[1]))


# ---------------------------------------------------------------------------
# forge_era: the interim era of the forged block
# ---------------------------------------------------------------------------


def _with_triggers(**changes: Any) -> Any:
    params = _devnet_params()
    triggers = dataclasses.replace(params.cardano_hard_fork_triggers, **changes)
    return dataclasses.replace(params, cardano_hard_fork_triggers=triggers)


def _db_with(*entries: FragmentEntry) -> Any:
    return SimpleNamespace(fragment_tvar=SimpleNamespace(value=(list(entries), {})))


def test_forge_era_is_the_tips_era() -> None:
    """With a tagged tip, its era (``[era, tag24]``), whatever the triggers say."""
    tip = FragmentEntry(10, TIP, 7, PARENT, [CardanoEra.BABBAGE, None])
    old = _with_triggers(babbage=CardanoTriggerHardForkAtDefaultVersion())
    assert forge_era(_db_with(tip), old, 11, 500) is CardanoEra.BABBAGE
    untagged = FragmentEntry(11, b"\x01" * 32, 8, TIP, None)
    assert forge_era(_db_with(tip, untagged), old, 12, 500) is CardanoEra.BABBAGE


def test_forge_era_of_a_byron_tip_is_none() -> None:
    """Byron forging is DEFER-LOW: the Cardano forging has no Byron record."""
    tip = FragmentEntry(10, TIP, 7, PARENT, [CardanoEra.BYRON, None])
    assert forge_era(_db_with(tip), _devnet_params(), 11, 500) is None


def test_forge_era_on_an_empty_chain_follows_the_epoch_zero_triggers() -> None:
    """``TestXHardForkAtEpoch 0`` for every era: the genesis ledger is Conway's
    (the devnet); a later era's trigger elsewhere stops the walk, which answers
    only inside epoch 0 of a Shelley-based era; Byron at genesis is ``None``.
    """
    assert forge_era(None, _devnet_params(), 10_000, 500) is CardanoEra.CONWAY
    assert forge_era(_db_with(), _devnet_params(), 10_000, 500) is CardanoEra.CONWAY
    alonzo = _with_triggers(babbage=CardanoTriggerHardForkAtEpoch(3))
    assert forge_era(None, alonzo, 499, 500) is CardanoEra.ALONZO
    assert forge_era(None, alonzo, 500, 500) is None
    byron = _with_triggers(shelley=CardanoTriggerHardForkAtDefaultVersion())
    assert forge_era(None, byron, 0, 500) is None
