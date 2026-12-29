"""M7.7.12c: the node's Cardano block-fetch kernel, codecs, chain-sync view and gate-1 feed.

Haskell (ouroboros-consensus 88ae3dbc unless noted):

* ``initInternalState`` (``NodeKernel.hs:463-532``) builds the block-fetch
  interface over ``defaultChainDbView chainDB`` with ``blockFetchSize =
  estimateBlockSize`` (``mkNodeKernelArgs``, ``Node.hs:910-977``);
  ``mkAddFetchedBlock`` hands each fetched block to ``addBlockAsync`` with
  ``mkPunishThisThread`` (``MiniProtocol/BlockFetch/ClientInterface.hs:176-230``,
  ``Storage/ChainDB/API/Types/InvalidBlockPunishment.hs:48-53``);
* ``defaultCodecs`` decode the block with the era's strict decoder
  (``decodeShelleyBlock``, ``Shelley/Ledger/Block.hs:320-327``);
* ``findIntersection`` reads ``getCurrentChain`` and ``getHeaderStateHistory``
  in one transaction (``MiniProtocol/ChainSync/Client.hs:1050-1056``);
* ``csIdling`` (``Client/State.hs:60``) is set on ``MsgAwaitReply``.

Evidence: the node's own ChainDB over the frozen 11.2.4 devnet database (a
block Haskell's node wrote, added through the kernel, is adopted), the
vendored Haskell golden Conway block, and fakes for the races.
"""

from __future__ import annotations

import asyncio
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.consensus.blockchain_time import SystemStart
from vibe.cardano.consensus.hardfork.cardano import chain_sel
from vibe.cardano.consensus.header_validation import (
    AnnTip,
    HeaderState,
    HeaderStateHistory,
    HeaderStateWithTime,
)
from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import (
    HardForkBlock,
    PraosChainComparison,
    estimate_block_size,
)
from vibe.cardano.network.anchored_fragment import (
    ANCHOR_GENESIS,
    Anchor,
    AnchoredFragment,
)
from vibe.cardano.network.block import ORIGIN, block_point
from vibe.cardano.network.blockfetch_client import read_cardano_block
from vibe.cardano.network.chainsync_client import ChainSyncClientException
from vibe.cardano.network.chainsync_client_state import (
    ChainSyncClientHandle,
    ChainSyncState,
    new_chain_sync_client_handle_collection,
)
from vibe.cardano.network.chainsync_slot_time import SlotTimeHeaderChecks
from vibe.cardano.node import n2n_apps
from vibe.cardano.node.kernel_fetch import (
    CandidatePeerTip,
    any_peer_idling,
    cardano_chain_comparison,
    init_cardano_block_fetch_kernel,
)
from vibe.cardano.storage.chain_db.api import Invalidity, PeerSentAnInvalidBlockException
from vibe.core.resource_registry import asyncio_run, with_registry
from vibe.core.stm import TVar, atomically

from .forge_harness import DEVNET_CHAIN, with_devnet_chain_db

REPO = Path(__file__).resolve().parents[4]
GOLDEN_CONWAY = (
    REPO
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
    / "CardanoNodeToNodeVersion2/Block_Conway"
)

#: A secondary-index ``Entry`` (ImmutableDB ``Index/Secondary.hs:97-104``): ``blockOffset``
#: Word64, ``headerOffset`` Word16, ``headerSize`` Word16, ``checksum`` Word32,
#: ``headerHash`` 32 bytes, ``blockOrEBB`` Word64; big-endian.
_ENTRY = struct.Struct(">QHHI32sQ")


def _devnet_disk_blocks(n: int) -> list[bytes]:
    """The first ``n`` blocks of the devnet ImmutableDB, as the 11.2.4 node wrote them (disk encoding)."""
    out: list[bytes] = []
    for sec in sorted((DEVNET_CHAIN / "immutable").glob("*.secondary")):
        index = sec.read_bytes()
        chunk = sec.with_suffix(".chunk").read_bytes()
        offsets = [_ENTRY.unpack_from(index, i)[0] for i in range(0, len(index), _ENTRY.size)]
        for j, off in enumerate(offsets):
            end = offsets[j + 1] if j + 1 < len(offsets) else len(chunk)
            out.append(chunk[off:end])
            if len(out) == n:
                return out
    raise AssertionError("the devnet ImmutableDB has fewer blocks than asked for")


def _fetched(disk: bytes) -> HardForkBlock:
    """The block as block fetch reads it: ``tag24(disk bytes)`` through ``read_cardano_block``."""
    import cbor2

    n2n_apps._cardano_codecs(None)
    blk = decode_full(0, "Block", read_cardano_block, cbor2.dumps(cbor2.CBORTag(24, disk)))
    assert isinstance(blk, HardForkBlock)
    return blk


# ---------------------------------------------------------------------------
# 1. The kernel over the node's ChainDB
# ---------------------------------------------------------------------------


@pytest.mark.golden
def test_kernel_adds_a_fetched_block_that_chain_sel_adopts(tmp_path: Path) -> None:
    """``init_cardano_block_fetch_kernel`` over the devnet ``protocolInfo``: the Cardano
    instances are in place, and the interface's ``addFetchedBlock`` hands the devnet's first
    block (written by Haskell's node) to the ChainDB of an empty database, whose ChainSel
    adopts it.
    """
    disk = _devnet_disk_blocks(1)[0]

    def body(config: Any, chain_db: Any) -> Any:
        tlc = config.protocol_info.pinfo_config
        kernel = init_cardano_block_fetch_kernel(
            chain_db,
            tlc,
            system_start=SystemStart(config.system_start),
            get_current_slot=lambda _tx: None,
        )
        iface = kernel.block_fetch_interface
        assert kernel.security_param == tlc.protocol.k
        assert kernel.get_chain_db is chain_db
        assert isinstance(kernel.header_checks, SlotTimeHeaderChecks)
        assert iface.header_block_fetch_size is estimate_block_size
        assert iface.get_header is chain_sel.get_header
        cmp = iface.chain_comparison
        assert isinstance(cmp, PraosChainComparison)
        assert cmp.tiebreaker_order is chain_sel.CARDANO_CHAIN_ORDER
        assert cmp.chain_order_config == chain_sel.project_chain_order_config(tlc.block)

        blk = _fetched(disk)
        point = block_point(blk)

        def fetch_client() -> None:
            async def run() -> None:
                add = atomically(iface.mk_add_fetched_block)
                await add(point, blk)

            asyncio_run(run())

        with with_registry() as reg:
            reg.fork_thread("fetch client", fetch_client).wait_thread()
        deadline = time.monotonic() + 30
        while chain_db.get_tip_point() != point and time.monotonic() < deadline:
            time.sleep(0.02)
        return chain_db.get_tip_point(), point

    tip, point = with_devnet_chain_db(tmp_path, body, empty=True)
    assert tip == point


# ---------------------------------------------------------------------------
# 2. An invalid block punishes the fetching thread only
# ---------------------------------------------------------------------------


class _PunishingChainDb:
    """``addBlockAsync`` that enacts ``BlockPrefix`` for one block, on another thread (ChainSel's)."""

    def __init__(self, bad: object) -> None:
        self.bad = bad
        self.added: list[Any] = []

    def get_past_ledger(self, _point: object) -> None:
        return None

    async def add_block_async(self, punish: Any, blk: Any) -> Any:
        self.added.append(blk)
        if blk is self.bad:
            t = threading.Thread(target=lambda: asyncio.run(punish.enact(Invalidity.BlockPrefix)))
            t.start()
            t.join()
        return SimpleNamespace()


def test_an_invalid_block_kills_only_the_thread_that_fetched_it() -> None:
    """``mkPunishThisThread`` (the kernel's default ``disconnect``) throws
    ``PeerSentAnInvalidBlockException`` into the fetch-client thread that added the block;
    another peer's fetch client, on its own thread, keeps running.
    """
    blocks = [_fetched(b) for b in _devnet_disk_blocks(2)]
    bad, good = blocks
    db = _PunishingChainDb(bad)
    tlc = SimpleNamespace(block=None, protocol=SimpleNamespace(k=5), ledger=None)
    kernel = init_cardano_block_fetch_kernel(
        db, tlc, system_start=None, get_current_slot=lambda _tx: None
    )
    iface = kernel.block_fetch_interface
    stop = threading.Event()

    def client(blk: HardForkBlock) -> str:
        async def run() -> str:
            add = atomically(iface.mk_add_fetched_block)
            await add(block_point(blk), blk)
            for _ in range(200):
                if stop.is_set():
                    return "done"
                await asyncio.sleep(0.01)
            return "timeout"

        return asyncio_run(run())

    with with_registry() as reg:
        a = reg.fork_thread("fetch client A", lambda: client(bad))
        b = reg.fork_thread("fetch client B", lambda: client(good))
        with pytest.raises(PeerSentAnInvalidBlockException):
            a.wait_thread()
        assert db.added.count(good) == 1
        stop.set()
        assert b.wait_thread() == "done"


# ---------------------------------------------------------------------------
# 3. The codecs register the strict block decoders
# ---------------------------------------------------------------------------

_FRESH_PROCESS = """
import sys
from pathlib import Path
from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.network.blockfetch_client import read_cardano_block
from vibe.cardano.serialization import cardano_block as cb

data = Path(sys.argv[1]).read_bytes()
strict = lambda: [getattr(cb._BLOCK_DECODERS[t], "__vibe_ledger_block__", False) for t in range(2, 8)]
assert strict() == [False] * 6, strict()
try:
    decode_full(0, "Block", read_cardano_block, data)
except NotImplementedError:
    pass
else:
    raise AssertionError("decoded with no strict decoder registered")

from vibe.cardano.node.n2n_apps import _cardano_codecs

_cardano_codecs(None)
assert strict() == [True] * 6, strict()
blk = decode_full(0, "Block", read_cardano_block, data)
body = blk.block.shelley_block_raw.block_body
assert blk.era_index == 6
assert len(body.abb_tx_bodies) >= 1
assert all(v[0] is not None for v in body.abb_tx_values), "tx parts not decoded"
print("OK", len(body.abb_tx_bodies))
"""


@pytest.mark.golden
def test_cardano_codecs_register_the_strict_block_decoders_in_a_fresh_process() -> None:
    """In a process where nothing else registered them, a Conway block (Haskell's golden
    ``Block_Conway``) does not decode until ``_cardano_codecs`` runs; then it decodes with the
    strict block decoder and the era's typed transaction parts.
    """
    proc = subprocess.run(
        [sys.executable, "-c", _FRESH_PROCESS, str(GOLDEN_CONWAY)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr[-4000:]
    assert proc.stdout.strip().startswith("OK")


def test_cardano_codecs_from_two_threads_at_once() -> None:
    """Each connection's chain-sync and block-fetch apps build their codecs on their own
    threads: registration from many threads at once raises nothing.
    """
    errors: list[BaseException] = []
    barrier = threading.Barrier(8)

    def build() -> None:
        try:
            barrier.wait()
            n2n_apps._cardano_codecs(None)
        except BaseException as e:  # noqa: BLE001 -- collected for the assertion
            errors.append(e)

    threads = [threading.Thread(target=build) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []


# ---------------------------------------------------------------------------
# 5. The chain-sync ChainDbView's two reads agree
# ---------------------------------------------------------------------------


class _H:
    """A header with its fields."""

    def __init__(self, slot: int, block_no: int) -> None:
        self._f = SimpleNamespace(slot=slot, block_no=block_no, hash=bytes([block_no]) * 32)

    def get_header_fields(self) -> Any:
        return self._f


def _state(h: _H | None) -> HeaderStateWithTime[Any]:
    tip: Any
    if h is None:
        tip = ORIGIN
    else:
        f = h.get_header_fields()
        tip = AnnTip(f.slot, f.block_no, f.hash)
    return HeaderStateWithTime(HeaderState(tip, None), float(0 if h is None else h._f.slot))


def _chain(n: int) -> list[_H]:
    return [_H(10 * (i + 1), i) for i in range(n)]


def _frag(hs: list[_H], start: int, stop: int) -> AnchoredFragment[Any]:
    """Headers ``start .. stop - 1``, anchored at header ``start - 1`` (genesis if none)."""
    if start == 0:
        anchor: Any = ANCHOR_GENESIS
    else:
        f = hs[start - 1].get_header_fields()
        anchor = Anchor(f.slot, f.hash, f.block_no)
    return AnchoredFragment.from_oldest_first(anchor, hs[start:stop])


def _history(hs: list[_H], start: int, stop: int) -> HeaderStateHistory[Any]:
    anchor = _state(hs[start - 1] if start else None)
    return HeaderStateHistory(anchor, tuple(_state(h) for h in hs[start:stop]))


class _RacingChainDb:
    """``getCurrentChain`` and ``getHeaderStateHistory`` as separate reads, with scripted histories."""

    def __init__(self, frag: AnchoredFragment[Any], histories: list[Any]) -> None:
        self.frag = frag
        self.histories = histories
        self.history_reads = 0

    def get_current_chain(self) -> AnchoredFragment[Any]:
        return self.frag

    def get_header_state_history(self) -> Any:
        self.history_reads += 1
        return self.histories.pop(0) if len(self.histories) > 1 else self.histories[0]

    def get_past_ledger(self, _point: object) -> None:
        return None

    def get_is_invalid_block(self) -> None:
        return None


def _agrees(frag: AnchoredFragment[Any], history: HeaderStateHistory[Any]) -> bool:
    return [s.hswt_header_state.header_state_tip for s in history.states] == [
        AnnTip(h.get_header_fields().slot, h.get_header_fields().block_no, h._f.hash)
        for h in frag.to_oldest_first()
    ]


def test_consistent_view_returns_an_agreeing_history_as_it_is() -> None:
    hs = _chain(5)
    frag, history = _frag(hs, 0, 5), _history(hs, 0, 5)
    db = _RacingChainDb(frag, [history])
    view = n2n_apps.consistent_chain_db_view(db)
    assert view.get_current_chain() is frag
    assert view.get_header_state_history() is history
    assert db.history_reads == 1


def test_consistent_view_rolls_a_newer_history_back_to_the_fragment() -> None:
    """A selection that extends the chain between the two reads: the history holds the
    fragment's blocks, so it is rolled back to the fragment's head and trimmed to its length.
    """
    hs = _chain(8)
    frag = _frag(hs, 1, 5)
    db = _RacingChainDb(frag, [_history(hs, 0, 7)])
    view = n2n_apps.consistent_chain_db_view(db)
    got_frag = view.get_current_chain()
    got = view.get_header_state_history()
    assert got_frag is frag
    assert len(got.states) == frag.length() and _agrees(frag, got)
    assert got.anchor.hswt_header_state.header_state_tip.ann_tip_block_no == 0
    assert db.history_reads == 1


def test_consistent_view_fails_when_the_anchor_moved() -> None:
    """The steady state once the chain is ``k`` long: a selection extends it by one block between
    the two reads, so the history (the newest ``k`` states) no longer holds the fragment's oldest
    block. The view raises after one read instead of handing over a history that ``withTime``
    would pair with the next block's slot times.
    """
    hs = _chain(10)
    frag = _frag(hs, 3, 8)  # k = 5: blocks 3..7, anchored at 2
    newer = _history(hs, 4, 9)  # one selection later: blocks 4..8, anchored at 3
    db = _RacingChainDb(frag, [newer])
    view = n2n_apps.consistent_chain_db_view(db)
    view.get_current_chain()
    with pytest.raises(n2n_apps.InconsistentChainDbReads) as info:
        view.get_header_state_history()
    assert isinstance(info.value, ChainSyncClientException)
    assert info.value.fragment_head == frag.head_point()
    assert db.history_reads == 1


def test_consistent_view_fails_after_a_fork_switch() -> None:
    """A history of another chain (the fragment's head is no longer selected) is not re-read."""
    hs = _chain(8)
    other = [_H(10 * (i + 1) + 1, i) for i in range(8)]  # another chain: other hashes
    db = _RacingChainDb(_frag(hs, 0, 5), [_history(other, 0, 6)])
    view = n2n_apps.consistent_chain_db_view(db)
    view.get_current_chain()
    with pytest.raises(n2n_apps.InconsistentChainDbReads):
        view.get_header_state_history()
    assert db.history_reads == 1


def test_consistent_view_pins_the_fragment_per_thread() -> None:
    """The history matches the fragment the calling thread read last."""
    hs = _chain(6)
    db = _RacingChainDb(_frag(hs, 0, 3), [_history(hs, 0, 6)])
    view = n2n_apps.consistent_chain_db_view(db)
    view.get_current_chain()
    db.frag = _frag(hs, 0, 6)
    seen: list[Any] = []
    t = threading.Thread(target=lambda: seen.append(view.get_current_chain()))
    t.start()
    t.join()
    got = view.get_header_state_history()
    assert len(got.states) == 3 and seen[0].length() == 6


# ---------------------------------------------------------------------------
# 6. Forge gate 1's feed waits for an idle peer
# ---------------------------------------------------------------------------


def _handle(frag: AnchoredFragment[Any], *, idling: bool) -> ChainSyncClientHandle:
    return ChainSyncClientHandle(
        csch_gdd_kill=lambda: None,
        csch_on_gsm_state_changed=lambda *_a: None,
        csch_state=TVar(ChainSyncState(cs_candidate=frag, cs_idling=idling, cs_latest_slot=None)),
        csch_jumping=TVar(None),
        csch_jump_info=TVar(None),
    )


def _set_idling(handle: ChainSyncClientHandle, idling: bool) -> None:
    import dataclasses

    atomically(
        lambda tx: tx.write(
            handle.csch_state, dataclasses.replace(tx.read(handle.csch_state), cs_idling=idling)
        )
    )


def test_candidate_peer_tip_is_zero_until_a_peer_idles() -> None:
    """A restarted node's candidates sit at the intersection until the peer's headers
    arrive: the gate's value stays 0 until some peer's client has received
    ``MsgAwaitReply``, then it is the largest candidate head, over every peer.
    """
    hs = _chain(9)
    handles = new_chain_sync_client_handle_collection()
    tip = CandidatePeerTip(handles)
    a = _handle(_frag(hs, 0, 3), idling=False)
    b = _handle(_frag(hs, 0, 9), idling=False)
    atomically(lambda tx: handles.cschc_add_handle(tx, "a", a))
    atomically(lambda tx: handles.cschc_add_handle(tx, "b", b))
    assert tip.value == 0
    assert not atomically(lambda tx: any_peer_idling(handles, tx))
    _set_idling(a, True)
    assert tip.value == 8  # b's candidate head, block 8, though only a is idle
    _set_idling(a, False)  # a sends again: no peer is known to have sent everything
    assert tip.value == 0
    _set_idling(b, True)
    assert tip.value == 8
    atomically(lambda tx: handles.cschc_remove_handle(tx, "b"))
    assert tip.value == 0


def test_cardano_chain_comparison_is_the_hard_fork_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Cardano comparison uses ChainSel's hard fork select view and chain order."""
    cmp = cardano_chain_comparison(None)
    assert cmp.tiebreaker_order is chain_sel.CARDANO_CHAIN_ORDER
    assert cmp.compare_tiebreaker == chain_sel.CARDANO_CHAIN_ORDER.compare
    assert cmp.chain_order_config == chain_sel.project_chain_order_config(None)
    hwt = SimpleNamespace(hwt_header=object())
    seen: list[Any] = []
    monkeypatch.setattr(chain_sel, "select_view", lambda bcfg, hdr: seen.append((bcfg, hdr)))
    cmp.select_view(hwt)
    assert seen == [(None, hwt.hwt_header)]
