"""``mkBlockFetchConsensusInterface`` and the block-fetch ``ChainDbView`` (m7.7.12b).

Haskell: ``Ouroboros.Consensus.MiniProtocol.BlockFetch.ClientInterface``
(ouroboros-consensus 88ae3dbc,
``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/BlockFetch/ClientInterface.hs``,
CI below), ``viewChainSyncState`` (``.../MiniProtocol/ChainSync/Client.hs:255-263``),
``rotateDynamo`` (``.../MiniProtocol/ChainSync/Client/Jumping.hs:908-947``) and
``mkPunishThisThread`` (``.../Storage/ChainDB/API/Types/InvalidBlockPunishment.hs:48-53``).

Each reader is checked against a hand-built view and handle collection: the
expectation is the Haskell binding at the cited line (which ChainDB field it
reads, what it does with the result). The punishment branches of
``mkAddFetchedBlock_`` (CI:194-230) are checked on a real thread, the
fetching one, which an enacted ``disconnect`` must kill.
"""

from __future__ import annotations

import asyncio
import dataclasses
import threading
import time
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.consensus.blockchain_time import RelativeTime, SystemStart
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, block_tag_of_era
from vibe.cardano.consensus.hardfork.combinator.block import HardForkHeader
from vibe.cardano.consensus.hardfork.combinator.block import (
    block_matches_header as hfc_block_matches_header,
)
from vibe.cardano.consensus.header_validation import HeaderWithTime
from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import (
    EMPTY_PERAS_WEIGHT_SNAPSHOT,
    BlockFetchChainDbView,
    DiffusionPipeliningSupport,
    default_chain_db_view,
    mk_block_fetch_consensus_interface,
)
from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, AnchoredFragment
from vibe.cardano.network.block import HeaderFields, Point, block_point
from vibe.cardano.network.blockfetch.consensus_interface import (
    ChainSelStarvationEndedAt,
    Fingerprint,
    PraosFetchMode,
    WithFingerprint,
)
from vibe.cardano.network.blockfetch_client import read_cardano_block
from vibe.cardano.network.chainsync_client import read_cardano_header
from vibe.cardano.network.chainsync_client_state import (
    ChainSyncClientHandle,
    Disengaged,
    DisengagedInitState,
    initial_chain_sync_state,
    new_chain_sync_client_handle_collection,
    view_chain_sync_state,
)
from vibe.cardano.storage.chain_db.api import Invalidity, PeerSentAnInvalidBlockException
from vibe.core.resource_registry import with_registry
from vibe.core.stm import TVar, atomically

pytestmark = pytest.mark.unit


@dataclasses.dataclass(frozen=True)
class Hdr:
    slot: int
    n: int
    body: int = 0

    def get_header_fields(self) -> HeaderFields:
        return HeaderFields(slot=self.slot, block_no=self.n, hash=bytes([self.n]) * 32)


@dataclasses.dataclass(frozen=True)
class Blk:
    header: Hdr
    body: int

    def get_header(self) -> Hdr:
        return self.header


def hwt(h: Hdr, t: Fraction | None) -> HeaderWithTime[Hdr]:
    return HeaderWithTime(h, None if t is None else RelativeTime(t))  # type: ignore[arg-type]


def frag(*hs: Any) -> AnchoredFragment[Any]:
    return AnchoredFragment.from_oldest_first(ANCHOR_GENESIS, list(hs))


class Promise:
    """An ``AddBlockPromise`` whose promises never resolve."""

    async def block_written_to_disk(self) -> bool:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async def block_processed(self) -> Any:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


class View:
    """A hand-built ``ChainDbView``: one ``TVar`` per field, and a record of ``addBlockAsync``."""

    def __init__(self) -> None:
        self.chain = TVar(frag(Hdr(1, 0)))
        self.chain_with_time = TVar(frag(hwt(Hdr(1, 0), Fraction(1))))
        self.fetched = TVar(frozenset())
        self.max_slot = TVar(7)
        self.starvation = TVar(ChainSelStarvationEndedAt(3.0))
        self.weights = TVar(WithFingerprint({}, Fingerprint(41)))
        self.added: list[tuple[Any, Any]] = []

    async def add_block_async(self, punish: Any, blk: Any) -> Promise:
        self.added.append((punish, blk))
        return Promise()

    def record(self) -> BlockFetchChainDbView:
        return BlockFetchChainDbView(
            get_current_chain=lambda tx: tx.read(self.chain),
            get_current_chain_with_time=lambda tx: tx.read(self.chain_with_time),
            get_is_fetched=lambda tx: tx.read(self.fetched).__contains__,
            get_max_slot_no=lambda tx: tx.read(self.max_slot),
            add_block_async=self.add_block_async,
            get_chain_sel_starvation=lambda tx: tx.read(self.starvation),
            get_peras_weight_snapshot=lambda tx: tx.read(self.weights),
        )


class Comparison:
    def plausible_candidate_chain(self, current: Any, candidate: Any) -> bool:
        return True

    def compare_candidate_chains(self, a: Any, b: Any) -> int:
        return 0


SYSTEM_START = SystemStart(datetime(2026, 1, 1, tzinfo=UTC))
BCFG = object()


class Pipelining:
    """The stand-in for ``mkForDiffusionPipelining``: records allocations and calls."""

    def __init__(self, forgive: bool) -> None:
        self.allocations = 0
        self.calls: list[tuple[Any, Any, Any]] = []
        self.forgive = forgive
        self.enacted: list[Invalidity] = []

    def allocate(self, tx: Any) -> Any:
        self.allocations += 1

        def punishment(bcfg: Any, header: Any, disconnect: Any) -> Any:
            self.calls.append((bcfg, header, disconnect))
            outer = self

            class P:
                async def enact(self, invalidity: Invalidity) -> None:
                    outer.enacted.append(invalidity)
                    if not outer.forgive:
                        await disconnect.enact(invalidity)

            return P()

        return punishment


def make(
    view: View | None = None,
    pipelining: DiffusionPipeliningSupport = DiffusionPipeliningSupport.DIFFUSION_PIPELINING_OFF,
    stand_in: Pipelining | None = None,
) -> tuple[Any, View, Any, Pipelining]:
    view = view or View()
    stand_in = stand_in or Pipelining(forgive=True)
    handles = new_chain_sync_client_handle_collection()
    mode = TVar(PraosFetchMode.FetchModeBulkSync)
    iface = mk_block_fetch_consensus_interface(
        BCFG,
        view.record(),
        handles,
        lambda h: 1000 + h.n,
        lambda tx: tx.read(mode),
        pipelining,
        mk_pipelining_punishment=stand_in.allocate,
        chain_comparison=Comparison(),
        system_start=SYSTEM_START,
        header_matches_block=lambda h, b: b.header == h,
    )
    return iface, view, handles, stand_in


def add_handle(handles: Any, peer: Any, jumping: Any = None) -> ChainSyncClientHandle:
    h = ChainSyncClientHandle(
        csch_gdd_kill=lambda: None,
        csch_on_gsm_state_changed=lambda _tx, _g, _t: None,
        csch_state=TVar(initial_chain_sync_state()),
        csch_jumping=TVar(jumping or Disengaged(DisengagedInitState.DISENGAGED_DONE)),
        csch_jump_info=TVar(None),
    )
    atomically(lambda tx: handles.cschc_add_handle(tx, peer, h))
    return h


# ---------------------------------------------------------------------------
# The readers (CI:157-300)
# ---------------------------------------------------------------------------


def test_read_candidate_chains_follows_cs_candidate() -> None:
    """``readCandidateChains = viewChainSyncState (cschcMap csHandlesCol) csCandidate`` (CI:158-167)."""
    iface, _view, handles, _ = make()
    assert atomically(iface.read_candidate_chains) == {}
    ha = add_handle(handles, "a")
    add_handle(handles, "b")
    cand = frag(hwt(Hdr(1, 0), Fraction(1)), hwt(Hdr(2, 1), Fraction(2)))
    atomically(
        lambda tx: tx.write(
            ha.csch_state, dataclasses.replace(tx.read(ha.csch_state), cs_candidate=cand)
        )
    )
    got = atomically(iface.read_candidate_chains)
    assert set(got) == {"a", "b"}
    assert got["a"] == cand
    assert got["b"].null()
    atomically(lambda tx: handles.cschc_remove_handle(tx, "b"))
    assert set(atomically(iface.read_candidate_chains)) == {"a"}


def test_view_chain_sync_state_maps_every_handle() -> None:
    """``viewChainSyncState``: ``Map.map f`` of every handle's ``cschState`` (Client.hs:255-263)."""
    handles = new_chain_sync_client_handle_collection()
    add_handle(handles, 1)
    add_handle(handles, 2)
    got = atomically(
        lambda tx: view_chain_sync_state(tx, handles.cschc_map, lambda s: s.cs_idling)
    )
    assert got == {1: False, 2: False}


def test_read_current_chain_is_the_chain_with_time() -> None:
    """``readCurrentChain = getCurrentChainWithTime chainDB``, not ``getCurrentChain`` (CI:169-170)."""
    iface, view, _h, _ = make()
    assert atomically(iface.read_current_chain) is view.chain_with_time.value
    new = frag(hwt(Hdr(5, 0), Fraction(5)))
    atomically(lambda tx: tx.write(view.chain_with_time, new))
    assert atomically(iface.read_current_chain) is new


def test_pass_through_readers() -> None:
    """``readFetchedBlocks`` (CI:172-173), ``readFetchedMaxSlotNo`` (CI:232-233),
    ``readChainSelStarvation`` (CI:300) and ``readFetchMode`` (the argument, CI:144-145).
    """
    iface, view, _h, _ = make()
    p = Point(slot=3, hash=b"\x03" * 32)
    assert not atomically(iface.read_fetched_blocks)(p)
    atomically(lambda tx: tx.write(view.fetched, frozenset({p})))
    assert atomically(iface.read_fetched_blocks)(p)
    assert atomically(iface.read_fetched_max_slot_no) == 7
    assert atomically(iface.read_chain_sel_starvation) == ChainSelStarvationEndedAt(3.0)
    assert atomically(iface.read_fetch_mode) is PraosFetchMode.FetchModeBulkSync


def test_read_chain_comparison_carries_the_weight_snapshot_fingerprint() -> None:
    """``fmap mkChainComparison <$> getPerasWeightSnapshot chainDB`` (CI:235-243):
    the fingerprint is the snapshot's; with the snapshot unchanged it stays put.
    """
    iface, view, _h, _ = make()
    c1 = atomically(iface.read_chain_comparison)
    c2 = atomically(iface.read_chain_comparison)
    assert c1.get_fingerprint == c2.get_fingerprint == 41
    assert c1.forget_fingerprint is c2.forget_fingerprint
    atomically(lambda tx: tx.write(view.weights, WithFingerprint({}, Fingerprint(42))))
    assert atomically(iface.read_chain_comparison).get_fingerprint == 42


def test_header_forge_utc_time() -> None:
    """``fromRelativeTime (getSystemStart bcfg) . hwtSlotRelativeTime`` (CI:295-298);
    a header without a slot time (the stand-in chain-sync checks) raises.
    """
    iface, _v, _h, _ = make()
    assert iface.header_forge_utc_time(hwt(Hdr(9, 1), Fraction(45, 2))) == datetime(
        2026, 1, 1, tzinfo=UTC
    ) + timedelta(seconds=22.5)
    with pytest.raises(ValueError, match="no slot time"):
        iface.header_forge_utc_time(hwt(Hdr(9, 1), None))


def test_block_fetch_size_and_block_matches_header_use_hwt_header() -> None:
    """``blockFetchSize . hwtHeader`` (CI:156) and ``blockMatchesHeader`` (CI:161-164)."""
    iface, _v, _h, _ = make()
    h = Hdr(4, 2)
    assert iface.block_fetch_size(hwt(h, Fraction(4))) == 1002
    good, bad = Blk(h, 0), Blk(Hdr(4, 2, body=1), 0)
    assert iface.block_matches_header(hwt(h, Fraction(4)), good) is good
    assert iface.block_matches_header(hwt(h, Fraction(4)), bad) is None


def test_default_chain_db_view_reads_the_chain_db() -> None:
    """``defaultChainDbView`` (CI:74-84): each field is the ChainDB's; the Peras snapshot is empty.

    The three ``cdbChain`` readers get the decision loop's own transaction (m7.6.9c's
    ``TVar`` readers); ``getIsFetched`` and ``getChainSelStarvation`` take none.
    """

    class FakeChainDb:
        def __init__(self) -> None:
            self.calls: list[str] = []
            self.txs: list[Any] = []

        def get_current_chain(self, tx: Any) -> str:
            self.calls.append("get_current_chain")
            self.txs.append(tx)
            return "chain"

        def get_current_chain_with_time(self, tx: Any) -> str:
            self.calls.append("get_current_chain_with_time")
            self.txs.append(tx)
            return "chain_with_time"

        def get_is_fetched(self) -> str:
            self.calls.append("get_is_fetched")
            return "is_fetched"

        def get_max_slot_no(self, tx: Any) -> int:
            self.calls.append("get_max_slot_no")
            self.txs.append(tx)
            return 9

        async def add_block_async(self, punish: Any, blk: Any) -> str:
            return "promise"

        def get_chain_sel_starvation(self) -> str:
            self.calls.append("get_chain_sel_starvation")
            return "starvation"

    db = FakeChainDb()
    v = default_chain_db_view(db)
    seen: list[Any] = []
    got = atomically(
        lambda tx: (
            seen.append(tx),
            v.get_current_chain(tx),
            v.get_current_chain_with_time(tx),
            v.get_is_fetched(tx),
            v.get_max_slot_no(tx),
            v.get_chain_sel_starvation(tx),
            v.get_peras_weight_snapshot(tx),
        )
    )[1:]
    assert got[:5] == ("chain", "chain_with_time", "is_fetched", 9, "starvation")
    assert len(db.txs) == 3 and all(t is seen[-1] for t in db.txs)
    assert got[5] is EMPTY_PERAS_WEIGHT_SNAPSHOT
    assert dict(got[5].forget_fingerprint) == {} and got[5].get_fingerprint == 0
    assert v.add_block_async == db.add_block_async
    assert asyncio.run(v.add_block_async(None, None)) == "promise"


# ---------------------------------------------------------------------------
# mkAddFetchedBlock_ (CI:176-230)
# ---------------------------------------------------------------------------


class Fetcher:
    """A fetch-client thread: calls ``addFetchedBlock`` on its loop, then idles to be punished.

    A registry thread, as the node's fetch client is: ``mkPunishThisThread``
    pins the calling registry thread (M7.7.12f core-A) and refuses any other.
    """

    def __init__(self, add_fetched_block: Any, blk: Blk) -> None:
        self.error: BaseException | None = None
        self.added = threading.Event()
        self.stop = threading.Event()

        def run() -> None:
            try:
                asyncio.run(add_fetched_block(Point(slot=blk.header.slot, hash=b"\0" * 32), blk))
                self.added.set()
                while not self.stop.wait(0.005):
                    pass
            except BaseException as exc:
                self.error = exc

        self._registry = with_registry()
        self.thread = self._registry.__enter__().fork_thread("BlockFetchClient test-peer", run)
        assert self.added.wait(5)

    def alive(self) -> bool:
        return not self.thread._done.is_set()  # type: ignore[attr-defined]

    def join(self) -> None:
        deadline = time.monotonic() + 5
        while self.alive() and time.monotonic() < deadline:
            time.sleep(0.005)
        assert not self.alive()
        self._registry.__exit__(None, None, None)


def _punishment_of(view: View) -> Any:
    assert len(view.added) == 1
    return view.added[0][0]


def test_mk_add_fetched_block_allocates_the_pipelining_punishment_per_client() -> None:
    """``mkAddFetchedBlock = do pipeliningPunishment <- mkForDiffusionPipelining; pure ...`` (CI:176-180):
    one allocation per call, in the caller's transaction.
    """
    iface, _v, _h, stand_in = make()
    atomically(iface.mk_add_fetched_block)
    atomically(iface.mk_add_fetched_block)
    assert stand_in.allocations == 2


def test_add_fetched_block_hands_the_block_over_without_waiting() -> None:
    """``void $ ... addBlockAsync chainDB punishment blk`` (CI:194, :227-230): the block reaches
    ``addBlockAsync`` and ``addFetchedBlock`` returns although neither promise ever resolves.
    """
    iface, view, _h, _ = make()
    add = atomically(iface.mk_add_fetched_block)
    blk = Blk(Hdr(3, 1), 7)
    with with_registry() as reg:  # the fetch client runs on a registry thread (core-A)
        reg.fork_thread(
            "BlockFetchClient test-peer",
            lambda: asyncio.run(asyncio.wait_for(add(Point(slot=3, hash=b"\0" * 32), blk), 5)),
        ).wait_thread()
    assert view.added[0][1] is blk


@pytest.mark.parametrize(
    "pipelining",
    [
        DiffusionPipeliningSupport.DIFFUSION_PIPELINING_OFF,
        DiffusionPipeliningSupport.DIFFUSION_PIPELINING_ON,
    ],
)
def test_block_prefix_always_disconnects(pipelining: DiffusionPipeliningSupport) -> None:
    """``BlockPrefix -> disconnect`` (CI:219-220), whatever the pipelining: the fetching thread
    gets ``PeerSentAnInvalidBlockException`` and the pipelining punishment is not consulted.
    """
    iface, view, _h, stand_in = make(pipelining=pipelining)
    f = Fetcher(atomically(iface.mk_add_fetched_block), Blk(Hdr(3, 1), 7))
    asyncio.run(_punishment_of(view).enact(Invalidity.BlockPrefix))
    f.join()
    assert isinstance(f.error, PeerSentAnInvalidBlockException)
    assert stand_in.calls == []


def test_block_itself_disconnects_with_pipelining_off() -> None:
    """``BlockItself`` with ``DiffusionPipeliningOff -> disconnect`` (CI:223-224)."""
    iface, view, _h, stand_in = make()
    f = Fetcher(atomically(iface.mk_add_fetched_block), Blk(Hdr(3, 1), 7))
    asyncio.run(_punishment_of(view).enact(Invalidity.BlockItself))
    f.join()
    assert isinstance(f.error, PeerSentAnInvalidBlockException)
    assert stand_in.calls == []


def test_block_itself_defers_to_the_pipelining_punishment_with_pipelining_on() -> None:
    """``DiffusionPipeliningOn -> pipeliningPunishment bcfg (getHeader blk) disconnect`` (CI:225-226):
    called once with the block's header; a forgiving punishment leaves the thread running, and the
    ``disconnect`` it was given still kills the fetching thread, not the enacting one.
    """
    stand_in = Pipelining(forgive=True)
    iface, view, _h, _ = make(
        pipelining=DiffusionPipeliningSupport.DIFFUSION_PIPELINING_ON, stand_in=stand_in
    )
    blk = Blk(Hdr(3, 1), 7)
    f = Fetcher(atomically(iface.mk_add_fetched_block), blk)
    asyncio.run(_punishment_of(view).enact(Invalidity.BlockItself))
    time.sleep(0.05)
    assert f.alive() and f.error is None
    assert len(stand_in.calls) == 1
    bcfg, header, disconnect = stand_in.calls[0]
    assert bcfg is BCFG and header == blk.header
    assert stand_in.enacted == [Invalidity.BlockItself]
    asyncio.run(disconnect.enact(Invalidity.BlockItself))
    f.join()
    assert isinstance(f.error, PeerSentAnInvalidBlockException)


# ---------------------------------------------------------------------------
# demoteChainSyncJumpingDynamo = rotateDynamo (Jumping.hs:908-947)
# ---------------------------------------------------------------------------


def test_rotate_dynamo_of_an_unknown_peer_is_a_no_op() -> None:
    """``handles Map.!? peer`` is ``Nothing``: do nothing (Jumping.hs:920-923)."""
    iface, _v, handles, _ = make()
    add_handle(handles, "a")
    asyncio.run(iface.demote_chain_sync_jumping_dynamo("zz"))
    assert [p for p, _ in atomically(handles.cschc_seq)] == ["a"]


def test_rotate_dynamo_of_a_disengaged_peer_is_a_no_op() -> None:
    """A peer that is not the dynamo: do nothing, the sequence is not rotated (Jumping.hs:944-946)."""
    iface, _v, handles, _ = make()
    add_handle(handles, "a")
    add_handle(handles, "b")
    asyncio.run(iface.demote_chain_sync_jumping_dynamo("a"))
    assert [p for p, _ in atomically(handles.cschc_seq)] == ["a", "b"]


def test_rotate_dynamo_of_a_dynamo_is_not_ported() -> None:
    """The ``Dynamo{}`` branch (Jumping.hs:925-943) exists only with CSJ enabled; it raises."""
    iface, _v, handles, _ = make()
    add_handle(handles, "a", jumping=object())
    with pytest.raises(NotImplementedError, match="rotateDynamo"):
        asyncio.run(iface.demote_chain_sync_jumping_dynamo("a"))


# ---------------------------------------------------------------------------
# The Cardano defaults: getHeader and blockMatchesHeader of the hard fork block
# ---------------------------------------------------------------------------

GOLDEN = (
    Path(__file__).resolve().parents[4]
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/CardanoNodeToNodeVersion2"
)
SHELLEY_BASED = ("Shelley", "Allegra", "Mary", "Alonzo", "Babbage", "Conway")


@pytest.fixture
def cardano_decoders(monkeypatch: pytest.MonkeyPatch) -> None:
    """The strict decoders of the Shelley-based eras in a private registry
    (as ``test_blockfetch_client.py`` registers them; the node's registration is m7.1.12's).
    """
    from vibe.cardano.ledger.eras.block import decode_block
    from vibe.cardano.ledger.eras.shelley.block_body import RAW_TX_PARTS
    from vibe.cardano.protocol.praos.header import decode_header
    from vibe.cardano.protocol.tpraos.header import decode_bheader
    from vibe.cardano.serialization import cardano_block as cb

    monkeypatch.setattr(cb, "_HEADER_DECODERS", dict(cb._DEFAULT_HEADER_DECODERS))
    monkeypatch.setattr(cb, "_BLOCK_DECODERS", dict(cb._DEFAULT_BLOCK_DECODERS))
    for era in ("SHELLEY", "ALLEGRA", "MARY", "ALONZO"):
        cb.register_header_decoder(CardanoEra[era], lambda d, _c: decode_bheader(d))
    for era in ("BABBAGE", "CONWAY"):
        cb.register_header_decoder(CardanoEra[era], lambda d, _c: decode_header(d))
    for era in SHELLEY_BASED:
        cb.register_block_decoder(
            block_tag_of_era(CardanoEra[era.upper()]),
            lambda d, _e=era: decode_block(d, _e, RAW_TX_PARTS),
        )


def _golden(kind: str, era: str) -> Any:
    data = (GOLDEN / f"{kind}_{era}").read_bytes()
    reader = read_cardano_header if kind == "Header" else read_cardano_block
    return decode_full(0, kind, reader, data)


@pytest.mark.parametrize("era", SHELLEY_BASED)
def test_cardano_get_header_is_the_golden_header(era: str, cardano_decoders: None) -> None:
    """The default ``getHeader`` of a hard fork block (HardFork/Combinator/Block.hs:62-71) over
    Haskell's ``Block_<Era>`` golden gives the header of the same example block (``Header_<Era>``):
    the same era and point; and the default ``blockMatchesHeader`` is the hard fork
    combinator's, which accepts the pair.
    """
    iface = mk_block_fetch_consensus_interface(
        BCFG,
        View().record(),
        new_chain_sync_client_handle_collection(),
        lambda h: 0,
        lambda tx: PraosFetchMode.FetchModeBulkSync,
        DiffusionPipeliningSupport.DIFFUSION_PIPELINING_ON,
        mk_pipelining_punishment=Pipelining(forgive=True).allocate,
        chain_comparison=Comparison(),
        system_start=SYSTEM_START,
    )
    blk, golden_hdr = _golden("Block", era), _golden("Header", era)
    hdr = iface.get_header(blk)
    assert isinstance(hdr, HardForkHeader) and hdr.era_index == golden_hdr.era_index
    assert block_point(hdr) == block_point(golden_hdr)
    assert iface.header_matches_block is hfc_block_matches_header
    assert iface.block_matches_header(HeaderWithTime(golden_hdr, None), blk) is blk


# ---------------------------------------------------------------------------
# initInternalState's readFetchMode (NK:509-515)
# ---------------------------------------------------------------------------


def test_kernel_read_fetch_mode_is_read_fetch_mode_default() -> None:
    """``readFetchModeDefault consensusMode btime (getCurrentChain chainDB) ...`` (NK:509-515,
    CI:102-129): Praos mode, deadline within 1000 slots of the current chain's head, bulk sync
    when the slot is unknown or farther behind.
    """
    from vibe.cardano.node.kernel_fetch import init_block_fetch_kernel
    from vibe.cardano.testing.fakes.chainsync_header_checks import UnvalidatedHeaderChecks

    view = View()
    slot = TVar(None)
    kernel = init_block_fetch_kernel(
        None,
        BCFG,
        security_param=2,
        block_fetch_size=lambda h: 0,
        mk_pipelining_punishment=Pipelining(forgive=True).allocate,
        chain_comparison=Comparison(),
        system_start=SYSTEM_START,
        get_current_slot=lambda tx: tx.read(slot),
        header_checks=UnvalidatedHeaderChecks(),
        block_fetch_chain_db_view=view.record(),
    )
    read = kernel.block_fetch_interface.read_fetch_mode
    assert atomically(read) is PraosFetchMode.FetchModeBulkSync  # CurrentSlotUnknown
    atomically(lambda tx: tx.write(slot, 1 + 999))  # head slot 1: 999 behind
    assert atomically(read) is PraosFetchMode.FetchModeDeadline
    atomically(lambda tx: tx.write(slot, 1 + 1000))
    assert atomically(read) is PraosFetchMode.FetchModeBulkSync
    assert (
        kernel.get_diffusion_pipelining_support
        is DiffusionPipeliningSupport.DIFFUSION_PIPELINING_ON
    )


def test_the_gsm_judgement_reaches_the_kernel_fetch_mode() -> None:
    """``readFetchModeDefault ... getUseBootstrapPeers (gsmStateToLedgerJudgement <$> readTVar
    varGsmState)`` (NK:511-517) and ``getFetchMode = readFetchMode blockFetchInterface`` (NK:400).

    With bootstrap peers on, a ``TooOld`` judgement (``PreSyncing``, ``Syncing``) is bulk sync
    even at the current chain's head (``requiresBootstrapPeers``, CI:102-129); ``CaughtUp``
    (``YoungEnough``) is the slot rule again. In Genesis mode (``toConsensusMode
    (LoEAndGDDEnabled _)``, NK:534-537) ``TooOld`` is ``GenesisFetchMode`` and ``YoungEnough``
    is deadline (``mkReadFetchMode``, FetchMode.hs:19-32).
    """
    from vibe.cardano.network.blockfetch.consensus_interface import (
        GENESIS_FETCH_MODE,
        LedgerStateJudgement,
    )
    from vibe.cardano.node.configuration import ConsensusMode
    from vibe.cardano.node.genesis_config import LoEAndGDDDisabled, LoEAndGDDEnabled
    from vibe.cardano.node.gsm import GsmState
    from vibe.cardano.node.kernel_api import to_consensus_mode
    from vibe.cardano.node.kernel_fetch import init_block_fetch_kernel
    from vibe.cardano.testing.fakes.chainsync_header_checks import UnvalidatedHeaderChecks

    assert to_consensus_mode(LoEAndGDDDisabled()) is ConsensusMode.PRAOS_MODE
    assert to_consensus_mode(LoEAndGDDEnabled(None)) is ConsensusMode.GENESIS_MODE

    def kernel(mode: ConsensusMode, bootstrap: TVar) -> Any:
        return init_block_fetch_kernel(
            None,
            BCFG,
            security_param=2,
            block_fetch_size=lambda h: 0,
            mk_pipelining_punishment=Pipelining(forgive=True).allocate,
            chain_comparison=Comparison(),
            system_start=SYSTEM_START,
            get_current_slot=lambda _tx: 1,  # at the current chain's head (slot 1)
            consensus_mode=mode,
            get_use_bootstrap_peers=lambda tx: tx.read(bootstrap),
            header_checks=UnvalidatedHeaderChecks(),
            block_fetch_chain_db_view=View().record(),
        )

    def set_state(k: Any, st: GsmState) -> None:
        atomically(lambda tx: tx.write(k.var_gsm_state, st))

    bootstrap = TVar(True)
    k = kernel(ConsensusMode.PRAOS_MODE, bootstrap)
    seen = {}
    for st in GsmState:
        set_state(k, st)
        seen[st] = (atomically(k.get_fetch_mode), atomically(k.get_ledger_state_judgement))
    assert seen == {
        GsmState.PRE_SYNCING: (PraosFetchMode.FetchModeBulkSync, LedgerStateJudgement.TOO_OLD),
        GsmState.SYNCING: (PraosFetchMode.FetchModeBulkSync, LedgerStateJudgement.TOO_OLD),
        GsmState.CAUGHT_UP: (PraosFetchMode.FetchModeDeadline, LedgerStateJudgement.YOUNG_ENOUGH),
    }
    atomically(lambda tx: tx.write(bootstrap, False))
    set_state(k, GsmState.PRE_SYNCING)
    assert atomically(k.get_fetch_mode) is PraosFetchMode.FetchModeDeadline

    g = kernel(ConsensusMode.GENESIS_MODE, TVar(False))
    assert atomically(g.get_fetch_mode) is GENESIS_FETCH_MODE  # PreSyncing: TooOld
    set_state(g, GsmState.CAUGHT_UP)
    assert atomically(g.get_fetch_mode) is PraosFetchMode.FetchModeDeadline
