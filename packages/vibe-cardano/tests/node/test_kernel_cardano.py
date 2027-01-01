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
block Haskell's node wrote, added through the kernel, is adopted; a
selection started between the two reads of ``findIntersection`` waits for
both), the vendored Haskell golden Conway block, and fakes for the
punishment race and the gate-1 feed.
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
    HeaderStateHistory,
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
from vibe.cardano.network.block import block_point
from vibe.cardano.network.blockfetch_client import read_cardano_block
from vibe.cardano.network.chainsync_client_state import (
    ChainSyncClientHandle,
    ChainSyncState,
    new_chain_sync_client_handle_collection,
)
from vibe.cardano.network.chainsync_header_checks import ChainSyncHeaderChecks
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
            system_time=None,
            get_current_slot=lambda _tx: None,
        )
        iface = kernel.block_fetch_interface
        assert kernel.security_param == tlc.protocol.k
        assert kernel.get_chain_db is chain_db
        assert isinstance(kernel.header_checks, ChainSyncHeaderChecks)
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


_N2N_GOLDEN = (
    REPO
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/CardanoNodeToNodeVersion2"
)


@pytest.mark.golden
def test_haskells_msg_block_is_what_the_client_reads_and_the_server_sends() -> None:
    """A ``MsgBlock`` as Haskell sends it, ``[4, tag24(Block_Conway)]``, is a Conway
    block to the client codec, and vibe's server sends those same bytes.

    ``codecBlockFetch`` reads the block with ``decodeNodeToNode``, which is
    ``unwrapCBORinCBOR (decodeDiskHfcBlock ccfg)``
    (``HardFork/Combinator/Serialisation/SerialiseNodeToNode.hs:118-123``). The
    golden ``Block_Conway`` is that item, the tag-24 wrapping of the disk block.

    Main's legacy fetch path (M7.8.9's live check, fixed on main by fc9def37)
    read the queued tag-24 item as the bytes inside it, so no Haskell block
    decoded. 12c's codec reads the item itself, so it cannot make that
    mistake.

    The server half ties the two-node loopback to Haskell's wire format. That
    loopback is the real-connection check: it syncs Haskell-written devnet
    blocks through vibe's server, a TCP connection and the kernel's client
    into a fresh ChainDB. Its server's ``MsgBlock`` bytes are the same bytes
    as this golden's.
    """
    import cbor2

    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.network.blockfetch.codec import encode_block
    from vibe.cardano.network.blockfetch_client import BlockFetchClientCodec
    from vibe.cardano.network.blockfetch_protocol import BfMsgBlock
    from vibe.cardano.serialization.cardano_block import encode_disk_block
    from vibe.core.protocols.codec import CodecError

    n2n_apps._cardano_codecs(None)
    wire = (_N2N_GOLDEN / "Block_Conway").read_bytes()
    inner = cbor2.loads(wire).value
    msg = BlockFetchClientCodec().decode(b"\x82\x04" + wire)
    assert isinstance(msg, BfMsgBlock)
    blk = msg.block_cbor
    assert isinstance(blk, HardForkBlock)
    assert blk.era_index == CardanoEra.CONWAY
    assert encode_disk_block(blk.envelope) == inner
    assert encode_block(inner) == b"\x82\x04" + wire
    with pytest.raises(CodecError):  # the bytes inside tag 24, unwrapped: not a block item
        BlockFetchClientCodec().decode(b"\x82\x04" + inner)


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

    def get_current_chain(self, _tx: object = None) -> AnchoredFragment[Any]:
        return AnchoredFragment.from_oldest_first(ANCHOR_GENESIS, [])

    def get_tip_point(self, _tx: object = None) -> Any:
        return self.get_current_chain().head_point()

    def chain_lock(self) -> Any:
        return threading.RLock()

    def get_is_invalid_block(self) -> Any:
        from vibe.cardano.network.blockfetch.consensus_interface import initial_with_fingerprint

        return initial_with_fingerprint(lambda _h: None)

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
        db, tlc, system_start=None, system_time=None, get_current_slot=lambda _tx: None
    )
    iface = kernel.block_fetch_interface
    stop = threading.Event()
    added_good = threading.Event()

    def client(blk: HardForkBlock) -> str:
        async def run() -> str:
            add = atomically(iface.mk_add_fetched_block)
            await add(block_point(blk), blk)
            if blk is good:
                added_good.set()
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
        # B's add can come after A's punishment: nothing orders the two threads.
        assert added_good.wait(10), "client B never added its block"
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
# Fakes: headers and their header states
# ---------------------------------------------------------------------------


class _H:
    """A header with its fields (the gate-1 feed tests)."""

    def __init__(self, slot: int, block_no: int) -> None:
        self._f = SimpleNamespace(slot=slot, block_no=block_no, hash=bytes([block_no]) * 32)

    def get_header_fields(self) -> Any:
        return self._f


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


# ---------------------------------------------------------------------------
# 5. findIntersection's chain and header-state history are of one selection
# ---------------------------------------------------------------------------


def _add_and_wait(chain_db: Any, disk: bytes, timeout: float = 30) -> Any:
    """Add the devnet block through ``addBlockAsync`` and wait until ChainSel has selected it."""
    from vibe.cardano.storage.chain_db.api import no_punishment

    blk = _fetched(disk)
    point = block_point(blk)
    asyncio_run(chain_db.add_block_async(no_punishment(), blk))
    deadline = time.monotonic() + timeout
    while chain_db.get_tip_point() != point and time.monotonic() < deadline:
        time.sleep(0.01)
    assert chain_db.get_tip_point() == point
    return point


def _pairs(frag: AnchoredFragment[Any], history: HeaderStateHistory[Any]) -> list[tuple[Any, Any]]:
    """``withTime``'s pairing: each header of ``frag`` with the history state in its position."""
    from vibe.cardano.consensus.header_validation import header_state_point

    return [
        (block_point(h), header_state_point(st.hswt_header_state))
        for h, st in zip(frag.to_oldest_first(), history.states, strict=False)
    ]


@pytest.mark.golden
def test_find_intersection_reads_chain_and_history_of_one_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A selection that arrives between the two reads of ``findIntersection`` waits for both:
    ``getCurrentChain`` and ``getHeaderStateHistory`` are of one selection, as in Haskell's one
    ``atomically`` (``MiniProtocol/ChainSync/Client.hs:1050-1056``), so no header is paired with
    another block's header state and slot time.

    The selection of the next devnet block is started between the two reads of the joint read
    and of the two plain reads. In the plain order the history is already the new selection's
    (every header paired with the next block's state); in the joint read the selection waits on
    the ``cdbChain`` lock until both reads are taken.
    """
    from vibe.cardano.storage.ledger_db.v2.impl import V2LedgerDB

    disks = _devnet_disk_blocks(8)

    def body(_config: Any, chain_db: Any) -> Any:
        for disk in disks[:6]:
            _add_and_wait(chain_db, disk)
        tip_before = chain_db.get_tip_point()
        seen: dict[str, Any] = {}
        original = V2LedgerDB.header_state_history_reader

        def select_meanwhile(disk: bytes) -> None:
            t = threading.Thread(target=_add_and_wait, args=(chain_db, disk))
            t.start()
            t.join(timeout=1.0)
            seen["tip_while_reading"] = chain_db.get_tip_point()
            seen["thread"] = t

        def reader(self: Any) -> Any:
            if "disk" in seen:
                select_meanwhile(seen.pop("disk"))
            return original(self)

        monkeypatch.setattr(V2LedgerDB, "header_state_history_reader", reader)

        # The joint read: the selection started inside it cannot publish until it returns.
        seen["disk"] = disks[6]
        frag, history = chain_db.get_current_chain_and_header_state_history()
        joint_tip_while_reading = seen["tip_while_reading"]
        seen["thread"].join(timeout=30)
        joint = (frag, history)

        # The plain order, as the pre-fix client read them: the same selection in between.
        frag2 = chain_db.get_current_chain()
        select_meanwhile(disks[7])
        seen["thread"].join(timeout=30)
        history2 = chain_db.get_header_state_history()
        return tip_before, joint_tip_while_reading, joint, (frag2, history2)

    tip_before, tip_while, (frag, history), (frag2, history2) = with_devnet_chain_db(
        tmp_path, body, empty=True
    )
    assert tip_while == tip_before, "the selection published while the joint read held the lock"
    assert frag.head_point() == tip_before
    assert len(history.states) == frag.length()
    assert all(h == s for h, s in _pairs(frag, history))
    # The race the joint read closes: the plain reads pair every header with another block's state.
    assert any(h != s for h, s in _pairs(frag2, history2))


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
