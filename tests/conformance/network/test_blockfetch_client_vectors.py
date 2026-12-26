"""Replay Haskell's own block-fetch client and block/header checks (m7.7.9b).

The vectors (``tests/conformance/vectors/network/blockfetch-client/``) hold
what the ``blockfetch-client-traces`` exporter
(:mod:`vibe.tools.oracle.blockfetch_client_traces`, infra/ledger-oracle/README.md
"Block-fetch client traces") recorded:

* ``client.jsonl``: ouroboros-network 2.1.1.0's ``blockFetchClient``
  (Client.hs:72-296) and its ``ClientState`` actions, run in io-sim against
  scripted servers (honest, ``MsgNoBlocks``, wrong order, wrong block, too
  few, too many, swapped body, merged and late requests, watermark
  crossings, ``Word32`` wrap), every ``TraceFetchClientState`` event with the
  state it carries, every ``addFetchedBlock`` call, the outcome and the
  final state. This test runs :func:`vibe.cardano.network.blockfetch_client.block_fetch_client`
  on the same inputs, over its real codec and protocol runner, against the
  same scripted server.
* ``golden.jsonl``: ouroboros-consensus 5.5.0.0's ``blockPoint``,
  ``blockMatchesHeader`` (the hard fork combinator's) and
  ``estimateBlockSize`` on Cardano N2N header/block pairs: the vendored
  ``CardanoNodeToNodeVersion2`` goldens, every cross-era pair, and pairs
  from the preview ImmutableDB fixture (own block, next block, next block's
  body under the header, IsValid lists made non-ascending). This test
  decodes the same bytes with the strict codecs and compares.

What is compared, and why not more (``docs/specs/gaps/networking.md``,
"block-fetch client: the sender takes requests at once"): Haskell's run is ``connectPipelined []``, which
collects every reply before the sender takes the next request; vibe's sender
takes a request as soon as it is posted, as Haskell's does under the real
runtime. So the receiver-side events (``AddedFetchRequest``,
``StartedFetchBatch``, ``CompletedBlockFetch``, ``CompletedFetchBatch``,
``RejectedFetchBatch``), the stored blocks, the outcome and the final state
must be equal; the sender's ``AcknowledgedFetchRequest`` and
``SendFetchRequest`` sequences must start with Haskell's and equal them when
the run ends normally; ``ClientTerminating`` must close a normal run.

Byron pairs: ``blockMatchesHeader`` and the block's point answer as Haskell
does (Byron's ``abobMatchesBody``, m7.3.8d); the receive path still refuses a
Byron block (``read_cardano_block``) and ``estimateBlockSize`` of a Byron
header raises ``ByronBlockNotSupported`` (M7.7.9; gaps/networking.md, "Byron
and Dijkstra pairs fail closed"). It skips when the vectors are absent.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.consensus.hardfork.cardano.eras import (
    ByronBlockNotSupported,
    CardanoEra,
    block_tag_of_era,
)
from vibe.cardano.consensus.hardfork.combinator.block import block_matches_header
from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import (
    HardForkBlock,
    estimate_block_size,
)
from vibe.cardano.ledger.eras.alonzo.block_body import AlignedValidFlagsError
from vibe.cardano.network.anchored_fragment import Anchor, AnchoredFragment, AnchorGenesis
from vibe.cardano.network.block import NO_MAX_SLOT_NO, HeaderFields, Origin, Point
from vibe.cardano.network.blockfetch_client import (
    BlockFetchProtocolFailure,
    block_fetch_client,
    read_cardano_block,
)
from vibe.cardano.network.blockfetch_client_state import (
    AcknowledgedFetchRequest,
    AddedFetchRequest,
    ClientTerminating,
    CompletedBlockFetch,
    CompletedFetchBatch,
    FetchClientContext,
    FetchClientPolicy,
    FetchRequest,
    IsIdle,
    PeerFetchInFlight,
    PeerFetchStatusReady,
    RejectedFetchBatch,
    SendFetchRequest,
    StartedFetchBatch,
    add_new_fetch_request,
    new_fetch_client_state_vars,
    read_fetch_client_state,
)
from vibe.cardano.network.chainsync_client import ControlMessage, read_cardano_header
from vibe.cardano.network.peer_gsv import GSV, PeerGSV
from vibe.cardano.serialization.cardano_block import decode_n2n_block_strict
from vibe.core.stm import atomically
from vibe.tools.oracle import blockfetch_client_traces as bct

REPO = Path(__file__).resolve().parents[3]
VECTORS = REPO / "tests/conformance/vectors/network/blockfetch-client"
META = VECTORS / "blockfetch-client.meta.json"

pytestmark = pytest.mark.skipif(
    not META.exists(),
    reason="blockfetch-client vectors absent (python -m vibe.tools.oracle.blockfetch_client_traces)",
)


def _load(name: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (VECTORS / name).read_text().splitlines() if line]


# ---------------------------------------------------------------------------
# The exporter's header and block types
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class H:
    """``data H = H {hHash, hSlot, hNo, hPrev, hSize, hBody}`` (Main.hs)."""

    hash: int
    slot: int
    block_no: int
    prev: int | None
    size: int
    body: int

    def get_header_fields(self) -> HeaderFields:
        return HeaderFields(slot=self.slot, block_no=self.block_no, hash=_hash(self.hash))


def _hash(n: int) -> bytes:
    """The ``Int`` hash as header-hash bytes (32, big-endian: the same order).

    The strict point codec needs bytes; Haskell's run has no codec at all.
    """
    return n.to_bytes(32, "big")


@dataclass(frozen=True, slots=True)
class B:
    """``data B = B {bHeader, bBody}`` (Main.hs)."""

    header: H
    body: int

    def get_header_fields(self) -> HeaderFields:
        return self.header.get_header_fields()


def _cbor_uint(n: int) -> bytes:
    if n < 24:
        return bytes([n])
    if n < 256:
        return bytes([24, n])
    if n < 65536:
        return b"\x19" + n.to_bytes(2)
    if n < 2**32:
        return b"\x1a" + n.to_bytes(4)
    return b"\x1b" + n.to_bytes(8)


def _encode_block(b: B) -> bytes:
    """``[header hash, body]``: the test codec of ``B`` (any codec does; Haskell's run has none)."""
    return b"\x82" + _cbor_uint(b.header.hash) + _cbor_uint(b.body)


# ---------------------------------------------------------------------------
# The scripted server: Main.hs serverIdle / serverReply
# ---------------------------------------------------------------------------


class Channel:
    """The client's end of the mux channel; the server reads ``sent``, writes ``inbox``."""

    def __init__(self) -> None:
        self.inbox: asyncio.Queue[bytes] = asyncio.Queue()
        self.sent: asyncio.Queue[bytes] = asyncio.Queue()

    async def send(self, payload: bytes) -> None:
        await self.sent.put(payload)

    async def recv(self) -> bytes:
        return await self.inbox.get()


async def _server(ch: Channel, headers: dict[int, H], replies: list[dict[str, Any]]) -> None:
    """Each ``MsgRequestRange`` gets the next reply (``MsgNoBlocks`` once used up);
    ``MsgClientDone`` ends it.
    """
    replies = list(replies)
    while True:
        msg = await ch.sent.get()
        if msg == b"\x81\x01":
            return
        assert msg[:2] == b"\x83\x00", msg.hex()
        r = replies.pop(0) if replies else {"tag": "noblocks"}
        if r["tag"] == "noblocks":
            await ch.inbox.put(b"\x81\x03")
            continue
        await ch.inbox.put(b"\x81\x02")
        for h, body in r["blocks"]:
            await ch.inbox.put(b"\x82\x04" + _encode_block(B(headers[h], body)))
        await ch.inbox.put(b"\x81\x05")


def _read_block(headers: dict[int, H]) -> Any:
    def read(d: Any) -> B:
        n = d.decode_list_len()
        assert n == 2
        h = d.decode_word()
        return B(headers[h], d.decode_word())

    return read


# ---------------------------------------------------------------------------
# JSON forms of vibe's values (the exporter's eventJ and friends)
# ---------------------------------------------------------------------------


def _point(p: Point | Origin) -> Any:
    return None if isinstance(p, Origin) else [p.slot, int.from_bytes(p.hash)]


def _points(ps: frozenset[Point]) -> list[Any]:
    return [_point(p) for p in sorted(ps)]


def _inflight(i: PeerFetchInFlight) -> dict[str, Any]:
    ms = i.max_slot_no
    return {
        "reqs": i.reqs_in_flight,
        "bytes": i.bytes_in_flight,
        "blocks": _points(i.blocks_in_flight),
        "max_slot": None if ms == NO_MAX_SLOT_NO else ms.slot,  # type: ignore[union-attr]
    }


def _status(s: Any) -> dict[str, Any]:
    if isinstance(s, PeerFetchStatusReady):
        return {
            "tag": "ready",
            "blocks": _points(s.blocks_in_flight),
            "idle": s.is_idle is IsIdle.IS_IDLE,
        }
    name = type(s).__name__.removeprefix("PeerFetchStatus").lower()
    return {"tag": name}


def _anchor(a: Any) -> Any:
    return None if isinstance(a, AnchorGenesis) else [a.slot, int.from_bytes(a.hash), a.block_no]


def _frag(f: AnchoredFragment[H]) -> dict[str, Any]:
    return {"anchor": _anchor(f.anchor), "blocks": [h.hash for h in f.to_oldest_first()]}


def _limits(lim: Any) -> list[int]:
    return [lim.in_flight_bytes_low_watermark, lim.in_flight_bytes_high_watermark]


def _range(r: Any) -> list[Any]:
    return [_point(r.lower), _point(r.upper)]


def _event(e: Any) -> dict[str, Any]:
    if isinstance(e, AddedFetchRequest):
        return {
            "ev": "added",
            "request": [_frag(f) for f in e.request.fragments],
            "inflight": _inflight(e.inflight),
            "limits": _limits(e.limits),
            "status": _status(e.status),
        }
    if isinstance(e, AcknowledgedFetchRequest):
        return {"ev": "acknowledged", "request": [_frag(f) for f in e.request.fragments]}
    if isinstance(e, SendFetchRequest):
        return {"ev": "send", "fragment": _frag(e.fragment)}
    if isinstance(e, ClientTerminating):
        return {"ev": "terminating", "outstanding": e.outstanding}
    tag = {
        StartedFetchBatch: "started",
        CompletedBlockFetch: "completed_block",
        CompletedFetchBatch: "completed_batch",
        RejectedFetchBatch: "rejected",
    }[type(e)]
    out: dict[str, Any] = {
        "ev": tag,
        "inflight": _inflight(e.inflight),
        "limits": _limits(e.limits),
        "status": _status(e.status),
    }
    if isinstance(e, CompletedBlockFetch):
        out["point"] = _point(e.point)
        out["size"] = e.size
    else:
        out["range"] = _range(e.range)
    return out


RECEIVER = {"started", "completed_block", "completed_batch", "rejected"}
SENDER = {"acknowledged", "send"}


# ---------------------------------------------------------------------------
# Running one case through vibe's client
# ---------------------------------------------------------------------------


def _anchor_in(a: list[int] | None) -> Any:
    return AnchorGenesis() if a is None else Anchor(slot=a[0], hash=_hash(a[1]), block_no=a[2])


def _fragment_in(f: dict[str, Any], headers: dict[int, H]) -> AnchoredFragment[H]:
    return AnchoredFragment.from_oldest_first(
        _anchor_in(f["anchor"]), [headers[h] for h in f["blocks"]]
    )


def _gsv(g: list[int]) -> PeerGSV:
    return PeerGSV(0, GSV(g[0], g[1], g[2]), GSV(g[3], g[4], g[5]))


async def _run_vibe(case: dict[str, Any]) -> dict[str, Any]:
    headers = {r[0]: H(*r) for r in case["headers"]}
    gsv = _gsv(case["gsv"])
    vars_ = new_fetch_client_state_vars()
    ctrl = [ControlMessage.CONTINUE]
    events: list[dict[str, Any]] = []
    stored: list[Any] = []
    received = [0]
    pending = [r for r in case["requests"] if r["after"] is not None]

    def request(r: dict[str, Any]) -> FetchRequest[H]:
        return FetchRequest(tuple(_fragment_in(f, headers) for f in r["fragments"]))

    def size(h: H) -> int:
        return h.size

    def tracer(e: Any) -> None:
        j = _event(e)
        events.append(j)
        if j["ev"] in RECEIVER:
            n = received[0]
            received[0] += 1
            due = [r for r in pending if r["after"] == n]
            pending[:] = [r for r in pending if r["after"] != n]
            for r in due:
                add_new_fetch_request(tracer, size, request(r), gsv, vars_)
        if j["ev"] == "acknowledged" and not pending:
            ctrl[0] = ControlMessage.TERMINATE

    async def add_fetched_block(p: Point, _b: Any) -> None:
        stored.append(_point(p))

    policy = FetchClientPolicy(
        block_fetch_size=size,
        block_matches_header=lambda h, b: b if h.body == b.body else None,
        add_fetched_block=add_fetched_block,
        header_forge_utc_time=lambda _h: datetime(2026, 1, 1, tzinfo=UTC),
    )
    ctx = FetchClientContext(policy=policy, state_vars=vars_, tracer=tracer)
    for r in case["requests"]:
        if r["after"] is None:
            add_new_fetch_request(tracer, size, request(r), gsv, vars_)
    ch = Channel()
    server = asyncio.ensure_future(_server(ch, headers, case["replies"]))
    try:
        await asyncio.wait_for(
            block_fetch_client(
                ctx, ch, control_message=lambda: ctrl[0], read_block=_read_block(headers)
            ),
            timeout=30,
        )
        outcome = "done"
    except BlockFetchProtocolFailure as exc:
        outcome = type(exc).__name__
    finally:
        server.cancel()
    status, inflight, _ = atomically(lambda tx: read_fetch_client_state(tx, vars_))
    return {
        "events": events,
        "stored": stored,
        "outcome": outcome,
        "final": {"status": _status(status), "inflight": _inflight(inflight)},
    }


CLIENT = _load("client.jsonl") if META.exists() else []
CLIENT_CASES = bct.client_cases() if META.exists() else []


@pytest.mark.parametrize(
    "v", CLIENT, ids=[f"{v['case']['id']}-{v['case']['name']}" for v in CLIENT]
)
def test_client_matches_haskell(v: dict[str, Any]) -> None:
    """``blockFetchClient`` against Haskell's run of the same scripted server."""
    case, h = v["case"], v["haskell"]
    assert CLIENT_CASES[case["id"]] == case
    mine = asyncio.run(_run_vibe(case))
    assert mine["outcome"] == h["outcome"]
    assert mine["stored"] == h["stored"]
    assert mine["final"] == h["final"]

    def receiver_side(evs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [e for e in evs if e["ev"] in RECEIVER or e["ev"] == "added"]

    assert receiver_side(mine["events"]) == receiver_side(h["events"])
    for ev in SENDER:
        theirs = [e for e in h["events"] if e["ev"] == ev]
        ours = [e for e in mine["events"] if e["ev"] == ev]
        assert ours[: len(theirs)] == theirs, ev
        if h["outcome"] == "done":
            assert ours == theirs, ev
    if h["outcome"] == "done":
        assert h["events"][-1]["ev"] == "terminating"
        assert [e["ev"] for e in mine["events"]].count("terminating") == 1


def test_client_coverage() -> None:
    """Every receive branch and every status the meta claims is in the vectors."""
    meta = json.loads(META.read_text())
    golden = _load("golden.jsonl")
    assert bct.coverage(CLIENT, golden) == meta["coverage"]
    outcomes = Counter(v["haskell"]["outcome"] for v in CLIENT)
    for o in (
        "done",
        "BlockFetchProtocolFailureTooFewBlocks",
        "BlockFetchProtocolFailureTooManyBlocks",
        "BlockFetchProtocolFailureWrongBlock",
        "BlockFetchProtocolFailureInvalidBody",
    ):
        assert outcomes[o] > 0, o
    statuses = meta["coverage"]["statuses"]
    for s in ("added busy", "completed_block ready", "completed_batch busy", "rejected busy"):
        assert statuses.get(s, 0) > 0, s


def test_vectors_and_sources_are_pinned() -> None:
    """The files are the meta's, made by a pinned image from the vendored sources."""
    meta = json.loads(META.read_text())
    for name, digest in meta["files"].items():
        assert hashlib.sha256((VECTORS / name).read_bytes()).hexdigest() == digest, name
    assert bct.is_pinned(meta["exporter"]["image_id"])
    assert meta["haskell"]["sources"] == bct.HASKELL_SOURCES
    for rel, digest in bct.HASKELL_SOURCES.items():
        path = REPO / "vendor" / rel
        assert hashlib.sha256(path.read_bytes()).hexdigest() == digest, rel


# ---------------------------------------------------------------------------
# Golden pairs
# ---------------------------------------------------------------------------


@pytest.fixture
def cardano_decoders(monkeypatch: pytest.MonkeyPatch) -> None:
    """The strict header and block decoders of every era, in a private registry.

    The node's own registration is m7.1.12 / m7.3.9's; the transaction parts
    stay raw (``RAW_TX_PARTS``: the bytes Haskell hashes), and Byron uses the
    goldens' epoch size, 100.
    """
    from vibe.cardano.consensus.byron import serialisation as bs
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
    for era in ("Shelley", "Allegra", "Mary", "Alonzo", "Babbage", "Conway"):
        cb.register_block_decoder(
            block_tag_of_era(CardanoEra[era.upper()]),
            lambda d, _e=era: decode_block(d, _e, RAW_TX_PARTS),
        )
    bs.register_byron_codecs(bs.ByronCodecConfig(100))


def _forced(f: Any) -> dict[str, Any]:
    try:
        return {"ok": True, "value": f()}
    except (ByronBlockNotSupported, AlignedValidFlagsError) as exc:
        return {"ok": False, "error": type(exc).__name__}


def _pt(p: Point | Origin) -> Any:
    return None if isinstance(p, Origin) else [p.slot, p.hash.hex()]


GOLDEN = _load("golden.jsonl") if META.exists() else []
GOLDEN_CASES = bct.golden_cases() if META.exists() else []


@pytest.mark.parametrize("v", GOLDEN, ids=[v["case"]["name"] for v in GOLDEN])
def test_golden_pair_matches_haskell(v: dict[str, Any], cardano_decoders: None) -> None:
    """Points, ``blockMatchesHeader`` and ``estimateBlockSize`` of one pair, as Haskell answers."""
    from vibe.cardano.network.block import block_point

    case, h = v["case"], v["haskell"]
    full = GOLDEN_CASES[case["id"]]
    assert bct.stored_case(full) == case
    header_bytes, block_bytes = bytes.fromhex(full["header"]), bytes.fromhex(full["block"])
    hdr = decode_full(0, "Header", read_cardano_header, header_bytes)
    byron = "Byron" in case["name"]
    if "block_decode" in h:
        # Haskell's decode is bottom (alignedValidFlags: an ErrorCall).
        assert h["block_decode"]["error_call"]
        with pytest.raises(Exception, match="alignedValidFlags"):
            decode_full(0, "Block", read_cardano_block, block_bytes)
        return
    if byron and h["block_era"] == 0:
        # The receive path still fails closed on a Byron block (M7.7.9's
        # hard_fork_block; gaps/networking.md); the pair itself is checked on
        # the decoded Byron block (m7.3.8d).
        with pytest.raises(Exception, match="Byron"):
            decode_full(0, "Block", read_cardano_block, block_bytes)
        envelope, value = decode_full(0, "Block", decode_n2n_block_strict, block_bytes)
        blk = HardForkBlock(envelope.era_index, value, envelope)
        point = block_point(value)
    else:
        blk = decode_full(0, "Block", read_cardano_block, block_bytes)
        point = block_point(blk)
    assert blk.era_index == h["block_era"]
    assert hdr.era_index == h["header_era"]
    if h["header_era"] != 0:
        assert {"ok": True, "value": _pt(block_point(hdr))} == h["header_point"]
    assert {"ok": True, "value": _pt(point)} == h["block_point"]
    assert _forced(lambda: block_matches_header(hdr, blk)) == h["matches"]
    if h["header_era"] == 0:
        assert _forced(lambda: estimate_block_size(hdr)) == {
            "ok": False,
            "error": "ByronBlockNotSupported",
        }
    else:
        assert _forced(lambda: estimate_block_size(hdr)) == h["size"]


def test_golden_verdicts_cover_every_case() -> None:
    """The goldens of every Shelley-based era match; every cross-era pair does not;
    a header over the next block's body does not (Conway); empty Alonzo bodies
    share their hash, so there the next block matches.
    """
    by_name = {v["case"]["name"]: v["haskell"] for v in GOLDEN}
    for era in bct.SHELLEY_BASED:
        assert by_name[f"golden/{era}"]["matches"] == {"ok": True, "value": True}
        for other in bct.SHELLEY_BASED:
            if other != era:
                assert by_name[f"golden/cross/{era}-{other}"]["matches"]["value"] is False
    assert by_name["fixture/7/0/next-body"]["matches"]["value"] is False
    assert by_name["fixture/5/0/next-block"]["matches"]["value"] is True
    assert "block_decode" in by_name["fixture/7/is-valid-unsorted"]


# ---------------------------------------------------------------------------
# Devnet captures (deferred: written by capture_blockfetch_client.py)
# ---------------------------------------------------------------------------


def _capture_module() -> Any:
    import sys

    sys.path.insert(0, str(REPO / "tests/conformance/network_oracle"))
    import capture_blockfetch_client

    return capture_blockfetch_client


DEVNET = sorted(VECTORS.glob("devnet_*.jsonl"))


def test_capture_checker_on_codec_bytes() -> None:
    """The devnet checker accepts an honest exchange and rejects a broken one."""
    cap = _capture_module()
    a, b = Point(slot=1, hash=b"\x01" * 32), Point(slot=300, hash=b"\x02" * 32)
    from vibe.cardano.network.blockfetch_client import BlockFetchClientCodec
    from vibe.cardano.network.blockfetch_protocol import BfMsgClientDone, BfMsgRequestRange

    codec = BlockFetchClientCodec()
    req = codec.encode(BfMsgRequestRange(a, b)).hex()
    rows = [
        {"kind": "block-fetch", "dir": "client", "hex": req},
        {"kind": "block-fetch", "dir": "client", "hex": req},
        {"kind": "block-fetch", "dir": "server", "hex": "8102"},
        {"kind": "block-fetch", "dir": "server", "tag": 4, "block": {}},
        {"kind": "block-fetch", "dir": "server", "hex": "8105"},
        {"kind": "block-fetch", "dir": "server", "hex": "8103"},
        {"kind": "block-fetch", "dir": "client", "hex": codec.encode(BfMsgClientDone()).hex()},
    ]
    assert cap.check(rows) == {
        "ranges": 2,
        "blocks": 1,
        "no_blocks": 1,
        "client_done": True,
        "unanswered": 0,
    }
    with pytest.raises(AssertionError):
        cap.check([rows[2]])  # a reply with nothing outstanding
    backwards = codec.encode(BfMsgRequestRange(b, a)).hex()
    with pytest.raises(AssertionError):
        cap.check([{"kind": "block-fetch", "dir": "client", "hex": backwards}])


@pytest.mark.skipif(
    not DEVNET, reason="no devnet block-fetch captures (deferred to the devnet run)"
)
@pytest.mark.parametrize("path", DEVNET, ids=[p.name for p in DEVNET])
def test_devnet_capture(path: Path) -> None:
    """A captured connection to a Haskell 11.2.4 peer follows the protocol and fetched blocks."""
    cap = _capture_module()
    rows = _load(path.name)
    meta = rows[0]
    assert meta["kind"] == "meta" and meta["haskell_node_version"] == "11.2.4"
    summary = cap.check(rows)
    assert summary["blocks"] > 0
