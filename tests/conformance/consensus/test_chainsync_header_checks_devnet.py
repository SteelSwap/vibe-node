"""The chain-sync client's header checks over Haskell-forged Conway headers (M7.7.13, NET-5, CPH-19).

The node's checks
(:func:`~vibe.cardano.network.chainsync_header_checks.cardano_chain_sync_header_checks`:
``realHeaderInFutureCheck defaultClockSkew``, the hard fork ``ledgerViewForecastAt`` and
``validateHeader cfg``) run inside the real client
(:func:`~vibe.cardano.network.chainsync_client.chain_sync_client`), which reads the
headers off the wire with the strict N2N codec, against the six-epoch 11.2.4 Conway
devnet chain of ``tests/conformance/vectors/consensus/praos-header-replay/`` (161
headers forged by Haskell's ``db-synthesizer``; ``db-analyser --store-ledger``
snapshots at slots 2, 508, 1064, 1549, 2022, 2504 and 2773; k = 5, f = 1/20, so the
stability window 3k/f is 300 slots).

The replay gate (every header Haskell accepted is accepted, zero false rejections):

* **Gate A, the full hooks.** Our selection is a snapshot's block (and ``Origin``,
  with ``pInfoInitLedger``); the peer serves the headers after it. ``checkTime`` reads
  that ledger at the intersection, so a header gets through only within its forecast
  range (``maxFor = succ tip + 3k/f``, Shelley ``SupportsProtocol.hs:55-77``); every
  header in range must be accepted, and the first one past it must make the client
  wait (``TraceWaitingBeyondForecastHorizon``), not reject. Across every epoch
  boundary: the ledgers after each block whose forecast range reaches the next epoch's
  first block (``tickThenReapply`` of the corpus's blocks from the slot-2 snapshot,
  landing on every later snapshot) serve the headers in their range, so the forecast
  into epochs 1 to 5 runs through the full hooks too.
* **Gate B, ``validateHeader`` for every header.** The checks' ``validate_header`` for
  all 161 headers in chain order, each against its epoch's ledger view
  (:class:`~vibe.tools.oracle.praos_header_replay.EpochLedgerViews`, whose views
  ``test_praos_header_replay.py`` checks against the pinned oracle's).

Gate A starts from eight ledgers of the corpus (``Origin`` and the seven snapshots),
which reach 107 headers, and from the replayed ledgers before each boundary; together
they reach all 161 headers through the full hooks. The tests count what each gate
covered.

The audit rows with Cardano headers: ``dup_header_repeat`` (G19 headers-praos-56,
chainsel-48, wire-37: blocks 0-5 then block 5's header again is
``HeaderError (HeaderEnvelopeError (UnexpectedBlockNo 6 5))``) and a Praos failure (a
flipped KES signature byte is ``HeaderError (HeaderProtocolError
(HardForkValidationErrFromEra (InvalidKesSignatureOCERT ...)))``).
"""

from __future__ import annotations

import asyncio
from fractions import Fraction
from pathlib import Path
from typing import Any

import cbor2
import pytest

from vibe.cardano.consensus.blockchain_time import RelativeTime
from vibe.cardano.consensus.hardfork.combinator.ledger import hard_fork_summary
from vibe.cardano.consensus.hardfork.combinator.protocol import HardForkValidationErrFromEra
from vibe.cardano.consensus.header_validation import (
    HeaderEnvelopeFailure,
    HeaderProtocolError,
    HeaderStateHistory,
    HeaderStateWithTime,
    UnexpectedBlockNo,
    mk_header_state_with_time_from_summary,
)
from vibe.cardano.consensus.protocol import praos as P
from vibe.cardano.network import chainsync_client as csc
from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, Anchor, AnchoredFragment
from vibe.cardano.network.block import ORIGIN, Point, Tip, encode_tip
from vibe.cardano.network.blockfetch.consensus_interface import Fingerprint, WithFingerprint
from vibe.cardano.network.chainsync import (
    MsgDone,
    MsgFindIntersect,
    decode_client_message,
    encode_await_reply,
    encode_intersect_found,
    encode_intersect_not_found,
)
from vibe.cardano.network.chainsync_header_checks import cardano_chain_sync_header_checks
from vibe.cardano.testing.fakes.clock import FakeClock
from vibe.core.stm import TVar
from vibe.tools.oracle import praos_header_replay as R

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

REPO = Path(__file__).resolve().parents[3]
CHAIN = REPO / "tests/conformance/vectors/consensus/praos-header-replay"
#: 3k/f of the devnet (k = 5, f = 1/20).
STABILITY_WINDOW = 300
#: A clock past every onset of the chain: no header is in the future.
LATE = RelativeTime(Fraction(10**9))


@pytest.fixture(autouse=True)
def _assertions(monkeypatch: pytest.MonkeyPatch) -> None:
    """``ENABLE_ASSERTIONS``: every ``KnownIntersectionState`` is checked."""
    monkeypatch.setattr(csc, "ASSERTIONS", True)


@pytest.fixture(scope="module")
def inputs() -> R.ReplayInputs:
    from vibe.cardano.node.n2n_apps import _cardano_codecs

    _cardano_codecs(None)  # the strict Shelley-era N2N header decoders
    return R.load_replay_dir(CHAIN)


@pytest.fixture(scope="module")
def origin_ext() -> Any:
    """``pInfoInitLedger``: the ledger at ``Origin`` (``protocolInfoCardano``)."""
    from vibe.cardano.consensus.hardfork.cardano.node import protocol_info_cardano
    from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
        protocol_params_from_files,
    )
    from vibe.cardano.node.cardano_config import build_node_configuration
    from vibe.cardano.node.protocol.cardano import read_genesis_files
    from vibe.cardano.storage.fs.api import MountPoint
    from vibe.cardano.storage.fs.io import io_has_fs

    nc = build_node_configuration(["run", "--config", str(CHAIN / "env/configuration.yaml")])
    params = protocol_params_from_files(
        nc.protocol_config, read_genesis_files(nc.protocol_config, nc.protocol_files)
    )
    genesis_dir = Path(nc.protocol_config.shelley.genesis_file).parent
    return protocol_info_cardano(io_has_fs(MountPoint(str(genesis_dir))), params).pinfo_init_ledger


# ---------------------------------------------------------------------------
# The wire, our node, the peer
# ---------------------------------------------------------------------------


def wire_header(h: R.ChainHeader, raw: bytes | None = None) -> bytes:
    """``encodeNodeToNode`` of the hard fork header: ``[era index, tag24(header bytes)]``."""
    return cbor2.dumps([int(h.era), cbor2.CBORTag(24, raw if raw is not None else h.raw)])


def pt(h: R.ChainHeader) -> Point:
    return Point(h.slot, h.hash)


class Channel:
    def __init__(self) -> None:
        self.inbox: asyncio.Queue[bytes] = asyncio.Queue()
        self.sent: asyncio.Queue[bytes] = asyncio.Queue()

    async def send(self, payload: bytes) -> None:
        await self.sent.put(payload)

    async def recv(self) -> bytes:
        return await self.inbox.get()


class Peer:
    """Intersects at the first point it knows, then rolls forward ``script`` in order."""

    def __init__(self, known: list[Any], script: list[tuple[R.ChainHeader, bytes]]) -> None:
        self.known = known
        self.script = script
        last = script[-1][0]
        self.tip = Tip(pt(last), last.block_no)

    async def run(self, ch: Channel) -> None:
        i = 0
        while True:
            msg = decode_client_message(await ch.sent.get())
            if isinstance(msg, MsgDone):
                return
            if isinstance(msg, MsgFindIntersect):
                found = next((p for p in msg.points if p in self.known), None)
                if found is None:
                    await ch.inbox.put(encode_intersect_not_found(self.tip))
                else:
                    await ch.inbox.put(encode_intersect_found(found, self.tip))
                continue
            if i < len(self.script):
                h, wire = self.script[i]
                i += 1
                await ch.inbox.put(b"\x83\x02" + wire + encode_tip(self.tip))
            else:
                await ch.inbox.put(encode_await_reply())


class Node:
    """Our selection: an empty fragment anchored at one block whose ledger we have."""

    def __init__(self, inputs: R.ReplayInputs, anchor: R.ChainHeader | None, ext: Any) -> None:
        self.cfg = inputs.cfg
        self.ext = ext
        if anchor is None:
            self.anchor_point: Any = ORIGIN
            frag_anchor: Any = ANCHOR_GENESIS
        else:
            self.anchor_point = pt(anchor)
            frag_anchor = Anchor(slot=anchor.slot, hash=anchor.hash, block_no=anchor.block_no)
        self.frag: AnchoredFragment[Any] = AnchoredFragment.from_oldest_first(frag_anchor, [])
        self.chain = TVar(self.frag)
        summary = hard_fork_summary(self.cfg.ledger, ext.ledger_state)
        self.history = HeaderStateHistory(
            mk_header_state_with_time_from_summary(summary, ext.header_state), ()
        )
        if anchor is None:
            self.history = HeaderStateHistory(
                HeaderStateWithTime(ext.header_state, RelativeTime(Fraction(0))), ()
            )

    def get_past_ledger(self, point: Any) -> Any:
        return self.ext if point == self.anchor_point else None

    def view(self) -> csc.ChainDbView:
        return csc.ChainDbView(
            get_current_chain=lambda: self.frag,
            get_header_state_history=lambda: self.history,
            get_is_invalid_block=lambda: WithFingerprint(lambda _h: None, Fingerprint(0)),
        )

    def checks(self) -> Any:
        return cardano_chain_sync_header_checks(
            self.cfg,
            FakeClock(LATE),
            get_past_ledger=self.get_past_ledger,
            get_is_invalid_block=lambda: WithFingerprint(lambda _h: None, Fingerprint(0)),
            get_current_chain=lambda tx: tx.read(self.chain),
            prefer_theirs=lambda _ours, _theirs: True,
        )


async def run_client(
    node: Node,
    script: list[tuple[R.ChainHeader, bytes]],
    *,
    stop_at: R.ChainHeader | None = None,
    timeout: float = 120,
    traces: list[object] | None = None,
) -> tuple[Any, list[object], AnchoredFragment[Any] | None]:
    """The client against a peer serving ``script`` after our anchor; stops at ``stop_at``."""
    traces = [] if traces is None else traces
    seen: list[AnchoredFragment[Any]] = []
    cfg = csc.ConfigEnv(
        security_param=node.cfg.protocol.k,
        chain_db_view=node.view(),
        header_checks=node.checks(),
        tracer=traces.append,
    )

    def control() -> csc.ControlMessage:
        if stop_at is not None and seen and seen[-1].head_point() == pt(stop_at):
            return csc.ControlMessage.TERMINATE
        return csc.ControlMessage.CONTINUE

    dyn = csc.DynamicEnv(
        set_candidate=seen.append,
        set_latest_slot=lambda _s: None,
        idling=csc.Idling(lambda: None, lambda: None),
        control_message=control,
    )
    ch = Channel()
    peer = Peer([node.anchor_point], script)
    srv = asyncio.create_task(peer.run(ch))
    try:
        result = await asyncio.wait_for(csc.chain_sync_client(cfg, dyn, ch), timeout)
    finally:
        srv.cancel()
    return result, traces, seen[-1] if seen else None


def _starts(inputs: R.ReplayInputs, origin_ext: Any) -> list[tuple[R.ChainHeader | None, Any]]:
    """``Origin`` and every snapshot's block, with the ledger there."""
    by_slot = {h.slot: h for h in inputs.headers}
    out: list[tuple[R.ChainHeader | None, Any]] = [(None, origin_ext)]
    for snap in inputs.snapshots:
        out.append((by_slot[snap.tip_slot], snap.ext))
    return out


def _in_range(anchor: R.ChainHeader | None, h: R.ChainHeader) -> bool:
    """``maxFor = succWithOrigin at + 3k/f`` (Shelley SupportsProtocol.hs:55-77), exclusive."""
    at = -1 if anchor is None else anchor.slot
    return h.slot < at + 1 + STABILITY_WINDOW


# ---------------------------------------------------------------------------
# The replay gate
# ---------------------------------------------------------------------------


async def test_gate_a_every_header_in_range_passes_the_full_hooks(
    inputs: R.ReplayInputs, origin_ext: Any
) -> None:
    """From ``Origin`` and from every snapshot's block: every header within the forecast
    range of that ledger is accepted by the client (record arrival, known-invalid,
    ``checkTime``, ``validateHeader``), and the candidate ends at the last of them.
    """
    covered: set[bytes] = set()
    for anchor, ext in _starts(inputs, origin_ext):
        after = [h for h in inputs.headers if anchor is None or h.block_no > anchor.block_no]
        window = [h for h in after if _in_range(anchor, h)]
        if not window:
            continue
        node = Node(inputs, anchor, ext)
        result, traces, cand = await run_client(
            node, [(h, wire_header(h)) for h in window], stop_at=window[-1]
        )
        assert result == csc.AskedToTerminate(), (anchor and anchor.slot, result)
        assert cand is not None and cand.head_point() == pt(window[-1])
        validated = [
            ev.header.get_header_fields().hash
            for ev in traces
            if isinstance(ev, csc.TraceValidatedHeader)
        ]
        assert validated == [h.hash for h in window]
        assert not [ev for ev in traces if isinstance(ev, csc.TraceException)]
        covered |= set(validated)
    # 161 headers; what the eight starting ledgers (Origin and the seven snapshots) reach.
    assert len(inputs.headers) == 161
    assert len(covered) == GATE_A_COVERED, len(covered)


#: Headers Gate A reaches from the corpus's eight ledgers (Origin and the seven snapshots).
GATE_A_COVERED = 107


@pytest.fixture(scope="module")
def replayed(inputs: R.ReplayInputs) -> list[tuple[R.ChainHeader, Any]]:
    """The ledger after each block from the first snapshot's (slot 2) to the chain's tip:
    ``tickThenReapply`` of the corpus's own blocks (``blocks.chunk``), with the UTxO
    table, as the LedgerDB's replay runs it
    (:class:`~vibe.tools.conformance.blockdiff.LibraryExtLedgerSink`; Ledger/Abstract.hs
    ``tickThenReapply``, Storage/LedgerDB/Forker.hs). The corpus has one snapshot per
    epoch, so this is how Gate A gets ledgers near the end of every epoch. The replay
    lands on each later snapshot (``db-analyser --store-ledger``): the same
    ``HeaderState`` and the same Praos view there.
    """
    from vibe.tools.conformance.blockdiff import LibraryExtLedgerSink, cbor_item_end

    data = (CHAIN / "blocks.chunk").read_bytes()
    raws: list[bytes] = []
    at = 0
    while at < len(data):
        end = cbor_item_end(data, at)
        raws.append(data[at:end])
        at = end
    assert len(raws) == len(inputs.headers)
    first = inputs.snapshots[0]
    assert first.tip_slot == inputs.headers[0].slot
    sink = LibraryExtLedgerSink(CHAIN / "env/configuration.yaml")
    st = sink.load_state(CHAIN / "snapshot" / first.name)
    out = [(inputs.headers[0], st.ext)]
    for h, raw in zip(inputs.headers[1:], raws[1:], strict=True):
        verdict = sink.apply(st, raw, "reapply")
        assert verdict.accepted, (h.slot, verdict.err_text)
        st = verdict.state
        out.append((h, st.ext))
    from vibe.cardano.consensus.hardfork.combinator.ledger import ledger_view_forecast_at

    by_slot = {h.slot: ext for h, ext in out}
    lcfg = inputs.cfg.ledger
    for snap in inputs.snapshots[1:]:
        ext = by_slot[snap.tip_slot]
        assert ext.header_state == snap.ext.header_state, snap.tip_slot
        ours = ledger_view_forecast_at(lcfg, ext.ledger_state).forecast_for(snap.tip_slot)
        theirs = ledger_view_forecast_at(lcfg, snap.ext.ledger_state).forecast_for(snap.tip_slot)
        assert ours.per_era.current.current_state == theirs.per_era.current.current_state
    assert len(out) == len(inputs.headers)
    return out


async def test_gate_a_across_the_epoch_boundaries_passes_the_full_hooks(
    inputs: R.ReplayInputs, origin_ext: Any, replayed: list[tuple[R.ChainHeader, Any]]
) -> None:
    """At every epoch boundary (slots 500, 1000, 1500, 2000, 2500), from every block of the
    epoch before whose forecast range reaches the next epoch's first block (the range
    ``maxFor = succ tip + 3k/f``): every header in range is accepted by the client, the
    next epoch's included, each checked against the earlier epoch's ledger at the
    intersection.

    ``checkTime`` (Client.hs, C:1712-1888) reads that ledger and ``projectLedgerView``
    (C:1867-1884) asks the hard fork ``ledgerViewForecastAt`` (HardFork/Combinator/
    Ledger.hs:475-520; the Praos Shelley era's at SupportsProtocol.hs:100-127,
    ``futureLedgerView`` for a later slot: ``futureForecast``, TICKF across the epoch
    boundary, Shelley/API/Forecast.hs:84-95, Conway/Rules/Tickf.hs) for a slot of the next
    epoch; ``validateHeader`` then ticks the header state into it (``tickChainDepState``'s
    nonce rotation, Praos.hs:442-468) and checks the VRF against the new epoch nonce. The
    live node runs this every epoch; the snapshot windows of the test above never cross a
    boundary. Each earlier-epoch ledger's forecast for the next epoch's first block is also
    Haskell's own view there (that block's snapshot).

    What fails here is a forecast that will not cross a boundary (the client waits), a
    TICKF that fails across one, a forecast that differs from Haskell's view once rewards
    and stake snapshots rotate (epoch 2 on), or a header state that does not rotate the
    epoch nonce (``VRFKeyBadProof`` at the first block of the epoch). With the snapshot
    windows of the test above, the full hooks reach all 161 headers.
    """
    from vibe.cardano.consensus.hardfork.combinator.ledger import ledger_view_forecast_at

    epoch_length = inputs.meta["epoch_length"]
    lcfg = inputs.cfg.ledger
    first_of_epoch: dict[int, Any] = {}
    for snap in sorted(inputs.snapshots, key=lambda sn: sn.tip_slot):
        first_of_epoch.setdefault(snap.tip_slot // epoch_length, snap)
    boundaries = range(epoch_length, inputs.headers[-1].slot + 1, epoch_length)
    assert list(boundaries) == [500, 1000, 1500, 2000, 2500]
    crossed: set[bytes] = set()
    covered: set[bytes] = set()
    for boundary in boundaries:
        epoch = boundary // epoch_length
        snap = first_of_epoch[epoch]
        assert snap.tip_slot == next(h.slot for h in inputs.headers if h.slot >= boundary)
        theirs = (
            ledger_view_forecast_at(lcfg, snap.ext.ledger_state)
            .forecast_for(snap.tip_slot)
            .per_era.current.current_state
        )
        starts = [
            (a, ext)
            for a, ext in replayed
            if a.slot < boundary and a.slot + 1 + STABILITY_WINDOW > snap.tip_slot
        ]
        assert starts, boundary
        for anchor, ext in starts:
            tip = ext.header_state.header_state_tip
            assert int(tip.ann_tip_slot_no) == anchor.slot  # a ledger of the earlier epoch
            ours = ledger_view_forecast_at(lcfg, ext.ledger_state).forecast_for(snap.tip_slot)
            assert ours.per_era.current.current_state == theirs, anchor.slot
            window = [
                h for h in inputs.headers if h.block_no > anchor.block_no and _in_range(anchor, h)
            ]
            node = Node(inputs, anchor, ext)
            served: list[Any] = []

            def past_ledger(point: Any, node: Node = node, served: list[Any] = served) -> Any:
                got = Node.get_past_ledger(node, point)
                served.append(got)
                return got

            node.get_past_ledger = past_ledger  # type: ignore[method-assign]
            result, traces, cand = await run_client(
                node, [(h, wire_header(h)) for h in window], stop_at=window[-1], timeout=60
            )
            assert result == csc.AskedToTerminate(), (anchor.slot, result)
            assert cand is not None and cand.head_point() == pt(window[-1])
            assert not [ev for ev in traces if isinstance(ev, csc.TraceException)]
            validated = [
                ev.header.get_header_fields().hash
                for ev in traces
                if isinstance(ev, csc.TraceValidatedHeader)
            ]
            assert validated == [h.hash for h in window], anchor.slot
            # checkTime read the earlier epoch's ledger, and no other, for every header.
            assert served and all(s is ext for s in served)
            later = [h for h in window if h.slot // epoch_length == epoch]
            assert later and later[0].slot == snap.tip_slot, anchor.slot
            crossed |= {h.hash for h in later}
            covered |= set(validated)
    # Headers checked from the previous epoch's ledger, every boundary.
    assert len(crossed) == GATE_A_CROSSED, len(crossed)
    # With the snapshot windows (Gate A above, the same rule): every header of the corpus.
    for anchor, _ext in _starts(inputs, origin_ext):
        covered |= {
            h.hash
            for h in inputs.headers
            if (anchor is None or h.block_no > anchor.block_no) and _in_range(anchor, h)
        }
    assert len(covered) == len(inputs.headers) == 161, len(covered)


#: Headers of a new epoch Gate A reaches from the replayed ledgers of the epoch before.
GATE_A_CROSSED = 81


async def test_gate_a_past_the_forecast_range_the_client_waits(
    inputs: R.ReplayInputs, origin_ext: Any
) -> None:
    """The first header past ``Origin``'s forecast range makes the client wait
    (``TraceWaitingBeyondForecastHorizon``), not reject: G19 headers-praos-42.
    """
    window = [h for h in inputs.headers if _in_range(None, h)]
    beyond = next(h for h in inputs.headers if not _in_range(None, h))
    node = Node(inputs, None, origin_ext)
    script = [(h, wire_header(h)) for h in [*window, beyond]]
    traces: list[object] = []
    with pytest.raises(TimeoutError):
        await run_client(node, script, timeout=10, traces=traces)
    # The run is cancelled while it waits for our selection to move.
    assert csc.TraceWaitingBeyondForecastHorizon(beyond.slot) in traces
    assert not [ev for ev in traces if isinstance(ev, csc.TraceException)]
    validated = [
        ev.header.get_header_fields().hash
        for ev in traces
        if isinstance(ev, csc.TraceValidatedHeader)
    ]
    assert validated == [h.hash for h in window]


async def test_gate_b_validate_header_accepts_every_header(inputs: R.ReplayInputs) -> None:
    """``validateHeader cfg`` of the node's checks over all 161 headers, each with its
    epoch's ledger view: zero rejections, and the history's tip is the last header's.
    """
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.network.chainsync_client import read_cardano_header

    views = R.EpochLedgerViews(inputs.cfg.ledger, inputs.snapshots)
    checks = cardano_chain_sync_header_checks(
        inputs.cfg,
        FakeClock(LATE),
        get_past_ledger=lambda _p: pytest.fail("validateHeader reads no ledger"),
        get_is_invalid_block=lambda: pytest.fail("not checked here"),
        get_current_chain=lambda _tx: pytest.fail("not waited on here"),
        prefer_theirs=lambda _o, _t: True,
    )
    history = HeaderStateHistory(HeaderStateWithTime(inputs.start, RelativeTime(Fraction(0))), ())
    for h in inputs.headers:
        hdr = decode_full(0, "Header", read_cardano_header, wire_header(h))
        assert hdr.get_header_fields().hash == h.hash
        history = checks.validate_header(
            views.at(h.slot), hdr, RelativeTime(Fraction(h.slot)), history
        )
    assert len(history.states) == len(inputs.headers)
    tip = history.current().hswt_header_state.header_state_tip
    assert (tip.ann_tip_slot_no, tip.ann_tip_block_no) == (
        inputs.headers[-1].slot,
        inputs.headers[-1].block_no,
    )


# ---------------------------------------------------------------------------
# The audit rows with Cardano headers
# ---------------------------------------------------------------------------


async def test_dup_header_repeat_is_unexpected_block_no(
    inputs: R.ReplayInputs, origin_ext: Any
) -> None:
    """G19 ``dup_header_repeat``: blocks 0-5 then block 5's header again is
    ``HeaderError (point 5) (HeaderEnvelopeError (UnexpectedBlockNo 6 5)) ourTip theirTip``
    (``validateEnvelope``, HeaderValidation.hs:377-389; C:1926-1932), and the client ends
    with it. Fails without M7.7.13: the stand-in validated nothing.
    """
    first = inputs.headers[:6]
    assert [h.block_no for h in first] == list(range(6))
    node = Node(inputs, None, origin_ext)
    script = [(h, wire_header(h)) for h in [*first, first[5]]]
    with pytest.raises(csc.HeaderError) as info:
        await run_client(node, script)
    exc = info.value
    assert exc.point == pt(first[5])
    assert isinstance(exc.error, HeaderEnvelopeFailure)
    assert exc.error.error == UnexpectedBlockNo(expected=6, actual=5)
    assert exc.our_tip == Tip(ORIGIN, 0)
    assert exc.their_tip == Tip(pt(first[5]), 5)


async def test_a_bad_kes_signature_is_a_header_protocol_error(
    inputs: R.ReplayInputs, origin_ext: Any
) -> None:
    """One flipped byte of block 6's KES signature (the header's last bytes): ``HeaderError
    (HeaderProtocolError (HardForkValidationErrFromEra (InvalidKesSignatureOCERT ...)))``
    (Praos.hs:645-646). Fails without M7.7.13: the stand-in validated nothing.
    """
    first = inputs.headers[:7]
    target = first[6]
    raw = bytearray(target.raw)
    raw[-1] ^= 0x01
    node = Node(inputs, None, origin_ext)
    script = [(h, wire_header(h)) for h in first[:6]] + [(target, wire_header(target, bytes(raw)))]
    with pytest.raises(csc.HeaderError) as info:
        await run_client(node, script)
    err = info.value.error
    assert isinstance(err, HeaderProtocolError)
    assert isinstance(err.error, HardForkValidationErrFromEra)
    assert isinstance(err.error.error, P.InvalidKesSignatureOCERT)


#: Haskell's golden Byron main header in its N2N wrapping (``CardanoNodeToNodeVersion2``),
#: forged for ``kEpochSlots dummyK`` = 100 slots per epoch.
BYRON_GOLDEN = (
    REPO
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
    / "CardanoNodeToNodeVersion2/Header_Byron_regular"
)


@pytest.fixture
def byron_decoders(monkeypatch: pytest.MonkeyPatch) -> None:
    """Byron's N2N header decoder as the node registers it (node/run.py,
    ``register_byron_codecs``), for this test only.
    """
    from vibe.cardano.consensus.byron import serialisation as bs
    from vibe.cardano.consensus.hardfork.cardano.eras import (
        BLOCK_TAG_BYRON_EBB,
        BLOCK_TAG_BYRON_MAIN,
        CardanoEra,
    )
    from vibe.cardano.serialization import cardano_block as cb

    headers = dict(cb._HEADER_DECODERS)
    headers[int(CardanoEra.BYRON)] = cb._DEFAULT_HEADER_DECODERS[int(CardanoEra.BYRON)]
    blocks = dict(cb._BLOCK_DECODERS)
    for tag in (BLOCK_TAG_BYRON_EBB, BLOCK_TAG_BYRON_MAIN):
        blocks[tag] = cb._DEFAULT_BLOCK_DECODERS[tag]
    monkeypatch.setattr(cb, "_HEADER_DECODERS", headers)
    monkeypatch.setattr(cb, "_BLOCK_DECODERS", blocks)
    bs.register_byron_codecs(bs.ByronCodecConfig(100))


async def test_a_byron_header_after_conway_headers_is_a_header_error(
    inputs: R.ReplayInputs, origin_ext: Any, byron_decoders: None
) -> None:
    """Blocks 0-5, then Haskell's golden Byron main header: ``validateEnvelope`` takes
    Byron's ``getTipInfo`` (``TipInfoIsEBB``, Byron/Ledger/HeaderValidation.hs:29-32),
    the HFC's ``expectedNextBlockNo`` across eras is ``succ 5`` (Block.hs:246-278), so
    ``HeaderError (HeaderEnvelopeError (UnexpectedBlockNo 6 1))`` (C:1926-1932), traced
    as ``TraceException``. Failed before the fix with an ``AttributeError`` (no Byron
    ``get_tip_info``), outside ``HeaderError`` and untraced.
    """
    first = inputs.headers[:6]
    node = Node(inputs, None, origin_ext)
    script = [(h, wire_header(h)) for h in first] + [(first[5], BYRON_GOLDEN.read_bytes())]
    traces: list[object] = []
    with pytest.raises(csc.HeaderError) as info:
        await run_client(node, script, traces=traces)
    exc = info.value
    assert exc.point.slot != first[5].slot  # the Byron header's point, not block 5's
    assert isinstance(exc.error, HeaderEnvelopeFailure)
    assert exc.error.error == UnexpectedBlockNo(expected=6, actual=1)
    assert [ev for ev in traces if isinstance(ev, csc.TraceException)]
