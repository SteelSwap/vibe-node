"""Time-scheduled injector peers: N peers, one Haskell victim in GenesisMode (M7.0.16b, VNODE-802).

The prepared-chain injector (:mod:`vibe.tools.devnet.injector`) serves one
case on one port. A *scenario* serves several peers at once, each on its own
port with its own chain and its own *point schedule*, to one victim node
(``cardano-node run`` 11.2.4) booted with ``ConsensusMode: GenesisMode``. It
is how the Genesis components a lone peer cannot reach are exercised on a real
node: the Limit on Eagerness (LoE) and the Genesis Density Disconnector (GDD),
the Limit on Patience (LoP), ChainSync Jumping (CSJ), the historicity check
and the GSM that switches them on and off.

**The model** is upstream's point schedules (ouroboros-consensus 88ae3dbc,
consensus-diffusion test library ``Test/Consensus/PointSchedule.hs:208-219``,
``PointSchedule/SinglePeer.hs:41-46, :117-121``, ``PointSchedule/NodeState.hs:24-29``):
each peer has a list of ``(time, point)`` entries that move its *tip point*
(the tip it advertises), its *header point* (the newest header it may send)
and its *block point* (the newest block it may send), tip >= header >= block.
Before its first entry a peer is offline: it answers nothing
(``peerStates`` drops the all-Origin start state, PointSchedule.hs:176-178;
``awaitOnlineState``, PeerSimulator/ScheduledServer.hs:44-51). Times are
seconds of a run clock ``t0`` that every peer shares; they are real seconds,
not IOSim's. Unlike upstream's, a schedule here refers to blocks of real
chains: block numbers, ``tip``, ``tip-N``, ``fork:N`` (N blocks past the
chain's fork point), another chain's point as ``<chain>:<ref>``, and
``ramp`` entries that release a range of blocks at an even pace.

**The servers** port upstream's scheduled handlers
(``PeerSimulator/Handlers.hs``) to a real connection, reusing the injector's
mux, CBOR and handshake code (:class:`vibe.tools.devnet.injector._Conn`):

* chain-sync ``MsgRequestNext`` (``handlerRequestNext``, Handlers.hs:100-167):
  served up to the header point and the header point at or past the tip
  point: ``MsgAwaitReply`` (134-136); header point below the tip point:
  *nothing* until the schedule moves (137-139), so the victim waits in
  ``StNext CanAwait``, whose time limit is 10 s; header point behind what was
  served: nothing (148-159); header point on another branch:
  ``MsgRollBackward`` to where the branches meet (162-165); else the next
  header (142-145). A second ``MsgAwaitReply`` for the same request is never
  sent (ScheduledChainSyncServer.hs:112-122);
* ``MsgFindIntersect`` (``handlerFindIntersection``, Handlers.hs:73-89): the
  first client point on the chain up to the tip point. As the node's own
  server does (and the injector's ``_Conn``), the next ``MsgRequestNext`` is
  answered ``MsgRollBackward`` to the intersection
  (``chainSyncServerForFollower``, MiniProtocol/ChainSync/Server.hs:98-157);
  a rollback of depth zero is never historical (HistoricityCheck.hs:56-57).
  Upstream's PeerSimulator does not send that rollback (its
  ``handlerFindIntersection`` only records the intersection, Handlers.hs:73-89,
  and the next ``MsgRequestNext`` rolls forward), so here the victim sees
  what it sees from a real node, with two effects upstream's tests do not
  have: the client sets the peer's ``csLatestSlot`` to the intersection's
  slot (ChainSync/Client.hs:1620), which the GDD reads, and calls
  ``jgOnRollBackward`` (Client.hs:1622), which disengages an objector
  rolled back below its bad point and a dynamo rolled back below its last
  jump (``onRollBackward``, ChainSync/Client/Jumping.hs:527-539). After a CSJ
  jump (a ``MsgFindIntersect`` on the dynamo's tip, Client.hs:1324-1345) the
  rollback is to the jump point itself, so a jumper is untouched; no
  scenario here has an objector yet;
* block-fetch (``handlerBlockFetch`` and ``handlerSendBlocks``,
  Handlers.hs:186-215, :296-345): ``MsgStartBatch`` for a range of the
  chains, then each block once it is at or behind the block point (or the
  block point has left its branch, ``compensateForScheduleRollback``,
  341-344): a block scheduled later is waited for, not refused.
  ``MsgNoBlocks`` only for a range no chain holds (upstream stalls there; a
  real node refuses what it does not have, BlockFetch/Server.hs:72-130).

Real chains have real slot times, so every point is also clamped to the
newest block whose slot has begun (a node cannot serve a block from the
future): a chain forged ahead of the wall clock is replayed at its slots'
onsets, and its honest peer then idles the way a caught-up node does.

**A run** (:func:`run_scenario`, ``injector run-scenario``) opens every port,
boots the victim on the chains' genesis with a topology of one trustable
local-root group naming every port, waits ``min_end_s`` after ``t0``, and
judges each peer from what the servers saw and the victim's trace log
(:func:`judge_run`, ``injector judge-scenario`` on a saved run): its
disconnects and the exceptions the victim traced for it, the GDD, CSJ, GSM
and LoE events, and the final tip. A verdict is ``pass`` only when the
victim did what upstream asserts, for the expected reason, under the
scenario's settings; whenever the log shows the run did not test that
(Genesis not judging, an option not honoured, a crash, stale chains, a tool
error) it is ``void``, never ``pass`` or ``fail``. Nothing is forged here: the chains come
from ``infra/devnet/scripts/block_chain.py`` (``--chains <out>``,
``<out>/chains.json`` and ``<out>/<name>/{env,immutable}``).

Standard library only (Python 3.11 or later, for ``tomllib``), like the
injector: it runs in the toolbox image.
"""

from __future__ import annotations

import asyncio
import bisect
import contextlib
import json
import math
import re
import signal
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from vibe.tools.devnet import injector as I

# ---------------------------------------------------------------------------
# Haskell numbers (each cited at its pin)
# ---------------------------------------------------------------------------

#: The chain-sync client's limit in ``StNext StCanAwait`` and ``StIntersect``:
#: ``shortWait`` = 10 s (ouroboros-network f4bf3dd0
#: ``ouroboros-network/api/lib/Ouroboros/Network/Protocol/Limits.hs:111-112``;
#: ``timeLimitsChainSync``,
#: ``cardano-diffusion/protocols/lib/Cardano/Network/Protocol/ChainSync/Codec/TimeLimits.hs:63-64``).
#: ``StNext StMustReply`` (after ``MsgAwaitReply``) never times out for a
#: trustable peer (TimeLimits.hs:65-67), and every local root here is trustable.
CAN_AWAIT_S = 10.0
#: How far below :data:`CAN_AWAIT_S` an honest peer's silences must stay.
CAN_AWAIT_MARGIN_S = 2.0
#: Block-fetch ``StBusy``/``StStreaming``: ``longWait`` = 60 s (Limits.hs:114-115;
#: ``timeLimitsBlockFetch``, ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/BlockFetch/Codec.hs:65-67).
BLOCK_FETCH_WAIT_S = 60.0
#: ``gcHistoricityCutoff``: 3 * 2160 * 20 + 3600 = 133 200 s, set whenever
#: Genesis is on and not configurable (ouroboros-consensus 88ae3dbc
#: ``ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Node/Genesis.hs:148-151``).
HISTORICITY_CUTOFF_S = 3 * 2160 * 20 + 3600
#: LoP defaults: capacity 100 000 tokens, leak 500 tokens/s (Genesis.hs:174-175, :187-188).
DEFAULT_BUCKET_CAPACITY = 100_000
DEFAULT_BUCKET_RATE = 500
#: CSJ's default jump: 2 * 2160 = 4320 slots, era- and k-independent (Genesis.hs:182, :189).
DEFAULT_CSJ_JUMP_SIZE = 2 * 2160
#: GDD's default rate limit, 1 s (Genesis.hs:185, :190).
DEFAULT_GDD_RATE_LIMIT_S = 1.0
#: The chain-sync client's exception constructors (``ChainSyncClientException``,
#: ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Client.hs:2290-2325
#: for the Genesis ones) and the driver's time and size limits
#: (``ProtocolLimitFailure``, ouroboros-network Limits.hs:44-56): the reasons a
#: scenario may expect a victim to drop a peer over.
EXCEPTIONS = (
    "ExceededTimeLimit",
    "ExceededSizeLimit",
    "EmptyBucket",
    "DensityTooLow",
    "CandidateTooSparse",
    "HistoricityError",
    "InvalidJumpResponse",
    "InFutureHeaderExceedsClockSkew",
)
ROLES = ("honest", "adversary")
#: A scenario's ``requires`` keys (:func:`preflight`).
REQUIREMENTS = ("tip_age_s", "gdd", "forecast_from_origin")
CLOCKS = ("handshake", "start")
FIELDS = ("tip", "header", "block")
#: Our tolerance, not Haskell's: a victim traces an exception before it closes
#: the connection, and its log's clock and the run clock are both the host's
#: wall clock, so an exception that ends a connection is at most this far after
#: the close the server saw.
DROP_SLACK_S = 1.0
#: The GSM state each event leaves the GSM in (``GsmEvent``, ouroboros-consensus
#: 88ae3dbc ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Node/GSM.hs:439-456;
#: their namespaces, tracing/Ouroboros/Consensus/Tracing/Consensus.hs:2150-2157).
GSM_STATES = {
    "InitializedInPreSyncing": "PreSyncing",
    "InitializedInCaughtUp": "CaughtUp",
    "EnterCaughtUp": "CaughtUp",
    "LeaveCaughtUp": "PreSyncing",
    "PreSyncingToSyncing": "Syncing",
    "SyncingToPreSyncing": "PreSyncing",
}
#: The GSM states in which a reason's mechanism runs: the historicity check in
#: PreSyncing and Syncing (``mkCheck``, ChainSync/Client/HistoricityCheck.hs:153-160);
#: the LoP bucket (Client.hs:482-497), the GDD (Genesis/Governor.hs:129-134,
#: :167-171) and CSJ only in Syncing. A reason not listed needs Syncing.
ACTIVE_STATES = {"HistoricityError": ("PreSyncing", "Syncing")}
#: The rendering of a disabled LoE in ``ChainSelectionLoEDebug``
#: (tracing/Ouroboros/Consensus/Tracing/ChainDB.hs:795-808); an enabled one is
#: an object (the fragment's head and anchor).
LOE_DISABLED = "LoE is disabled"
#: Trace namespaces only a victim with CSJ on emits: the CSJ context's events
#: (``Consensus.CSJ``, a ``Jumping.tracer`` that exists only under
#: ``CSJEnabled``, ChainSync/Client.hs:436-472), a jump's offer and result
#: (``offerJump``, Client.hs:1324-1345, reached only from a ``JumpInstruction``,
#: which ``noJumping`` never gives, Jumping.hs:275-284) and dynamo rotation
#: (``rotateDynamo`` acts only on a dynamo, Jumping.hs:908-946).
#: ``JumpingWaitingForNextInstruction`` and ``JumpingInstructionIs`` are traced
#: with CSJ off too (Client.hs:1268-1271), so they are not evidence.
CSJ_ONLY_NS = (
    "Consensus.CSJ.",
    "ChainSync.Client.OfferJump",
    "ChainSync.Client.JumpResult",
    "Consensus.DevotedBlockFetch.",
)


# ---------------------------------------------------------------------------
# The chains: block_chain.py's output, as one block tree
# ---------------------------------------------------------------------------


@dataclass
class Chain:
    """One forged chain, from genesis: its blocks, its parent and where it leaves it.

    ``fork_pos`` is the position (0-based, in ``blocks``) of the last block it
    shares with its parent, -1 when it forks at Origin, ``None`` for a chain
    with no parent.
    """

    name: str
    blocks: list[I.Block]
    parent: str | None = None
    fork_pos: int | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    def by_no(self, n: int) -> I.Block:
        for b in self.blocks:
            if b.block_no == n:
                return b
        raise ValueError(f"chain {self.name}: no block #{n} (blocks #{self._span()})")

    def _span(self) -> str:
        if not self.blocks:
            return "none"
        return f"{self.blocks[0].block_no}..{self.blocks[-1].block_no}"


def _block_no(b: I.Block | None) -> int:
    return -1 if b is None else b.block_no


def _recorded_fork(info: dict[str, Any]) -> tuple[bool, dict[str, Any] | None]:
    """A manifest entry's fork point: ``(recorded?, point or None for Origin)``."""
    fork = info.get("fork")
    if isinstance(fork, dict) and "point" in fork:
        return True, fork["point"]
    if "fork_point" in info:
        return True, info["fork_point"]
    return False, None


def _numbered(directory: Path, glob: str) -> list[Path]:
    """Files in their number's order (``00010.chunk`` after ``00009.chunk``)."""
    if not directory.is_dir():
        return []
    return sorted(directory.glob(glob), key=lambda p: int(re.sub(r"\D", "", p.stem) or "0"))


def _prev_hash(b: I.Block) -> bytes | None:
    """The header body's previous hash (its third field; ``null`` at genesis)."""
    hdr, _ = I.cbor_decode(b.header)
    prev = hdr[0][2]
    return bytes(prev) if isinstance(prev, bytes | bytearray) else None


def chain_db_blocks(db: Path) -> list[I.Block]:
    """A ChainDB directory's selected chain: ``immutable/*.chunk`` extended by
    the longest ``volatile/blocks-*.dat`` path from its tip.

    Ported from ``chain_of`` and ``selected_chain`` of
    ``infra/devnet/scripts/block_chain.py`` (that script runs in the toolbox
    image outside this package): db-synthesizer forges one chain, and the
    ChainDB copies a block to the ImmutableDB only once ``k`` blocks follow
    it (``copyToImmutableDB``, ouroboros-consensus 88ae3dbc
    ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Background.hs:161-200),
    so the last blocks stay in the VolatileDB (``blocks-<n>.dat``,
    Storage/VolatileDB/Impl/Util.hs:74). Two longest volatile paths are refused.
    """
    imm = [
        b for c in _numbered(db / "immutable", "*.chunk") for b in I.chunk_blocks(c.read_bytes())
    ]
    for a, b in zip(imm, imm[1:], strict=False):
        if _prev_hash(b) != a.hash:
            raise ValueError(f"{db}/immutable: block #{b.block_no} does not follow #{a.block_no}")
    vol = [
        b
        for f in _numbered(db / "volatile", "blocks-*.dat")
        for b in I.chunk_blocks(f.read_bytes())
    ]
    children: dict[bytes | None, list[I.Block]] = {}
    for b in {b.hash: b for b in vol}.values():
        children.setdefault(_prev_hash(b), []).append(b)

    def longest(parent: bytes | None) -> list[I.Block]:
        paths = [[c, *longest(c.hash)] for c in children.get(parent, [])]
        if not paths:
            return []
        best = max(len(p) for p in paths)
        top = [p for p in paths if len(p) == best]
        if len(top) > 1:
            raise ValueError(f"{db}: two VolatileDB chains of {best} blocks")
        return top[0]

    return [*imm, *longest(imm[-1].hash if imm else None)]


class Chains:
    """Every chain of a ``block_chain.py`` output directory, as one block tree.

    All chains start at genesis and share their genesis, so a block's position
    is the same on every chain that holds it, and two chains share a prefix.
    """

    def __init__(
        self, chains: dict[str, Chain], genesis: dict[str, Any], root: Path | None = None
    ):
        if not chains:
            raise ValueError("no chain")
        self.chains = chains
        self.root = root
        self.genesis = genesis
        self.network_magic = int(genesis.get("networkMagic", 42))
        self.system_start = (
            I._utc_seconds(genesis["systemStart"]) if genesis.get("systemStart") else 0.0
        )
        self.slot_length = float(genesis.get("slotLength", 1.0))
        self.k = int(genesis.get("securityParam", 2160))
        self.f = float(genesis.get("activeSlotsCoeff", 0.05))
        self.loc: dict[bytes, tuple[str, int]] = {}
        for c in chains.values():
            for p, b in enumerate(c.blocks):
                self.loc.setdefault(b.hash, (c.name, p))
        self._slots = {n: [b.slot for b in c.blocks] for n, c in chains.items()}

    # -- loading -------------------------------------------------------------

    @classmethod
    def load(cls, root: Path) -> Chains:
        """``<root>/chains.json`` and ``<root>/<name>/{env,immutable,volatile}``:
        ``infra/devnet/scripts/block_chain.py``'s fresh-chain output (M7.0.16b).

        Each chain is its ChainDB's selected chain, the ImmutableDB extended by
        the VolatileDB (:func:`chain_db_blocks`): db-synthesizer leaves the
        last blocks in ``volatile/``, and a fork's own blocks may all be there.
        The manifest is ``{"chains": [...]}`` (a bare list or a name-keyed
        object also load); per chain only ``name`` is needed. ``parent`` and
        the fork point (``fork.point``, block_chain.py ``chain_record``; or
        ``fork_point``; ``null`` is Origin) are optional: a recorded point must
        be the last block the chain shares with its parent, a missing one is
        computed. Without a manifest every subdirectory with an
        ``immutable/`` is a chain. Every chain must have the same ``systemStart``.
        """
        manifest = root / "chains.json"
        infos: list[dict[str, Any]] = []
        if manifest.is_file():
            doc = json.loads(manifest.read_text())
            raw = doc.get("chains", doc) if isinstance(doc, dict) else doc
            if isinstance(raw, dict):
                raw = [{"name": k, **(v if isinstance(v, dict) else {})} for k, v in raw.items()]
            infos = [dict(x) for x in raw]
        else:
            infos = [
                {"name": p.name} for p in sorted(root.iterdir()) if (p / "immutable").is_dir()
            ]
        if not infos:
            raise ValueError(f"{root}: no chain (no chains.json and no <name>/immutable)")
        chains: dict[str, Chain] = {}
        genesis: dict[str, Any] | None = None
        for info in infos:
            name = str(info["name"])
            d = root / str(info.get("dir", name))
            blocks = chain_db_blocks(d)
            if not blocks:
                raise ValueError(f"chain {name}: {d} holds no block")
            sg_path = d / "env" / "shelley-genesis.json"
            if not sg_path.is_file():
                sg_path = root / "env" / "shelley-genesis.json"
            if sg_path.is_file():
                sg = json.loads(sg_path.read_text())
                if genesis is None:
                    genesis = sg
                elif sg.get("systemStart") != genesis.get("systemStart"):
                    raise ValueError(
                        f"chain {name}: systemStart {sg.get('systemStart')} is not the other "
                        f"chains' {genesis.get('systemStart')}"
                    )
            chains[name] = Chain(name, blocks, info.get("parent") or None, None, info)
        if genesis is None:
            raise ValueError(f"{root}: no chain has env/shelley-genesis.json")
        for c in chains.values():
            if c.parent is None:
                continue
            if c.parent not in chains:
                raise ValueError(f"chain {c.name}: parent {c.parent!r} is not in the manifest")
            par = chains[c.parent]
            shared = I.common_prefix([b.hash for b in c.blocks], [b.hash for b in par.blocks])
            c.fork_pos = shared - 1
            known, point = _recorded_fork(c.meta)
            if known:
                want = None if point is None else str(point.get("hash"))
                got = None if shared == 0 else c.blocks[shared - 1].hash.hex()
                if want != got:
                    raise ValueError(
                        f"chain {c.name}: the manifest's fork point {str(want)[:16]} is not the "
                        f"last block it shares with {c.parent} ({str(got)[:16]})"
                    )
        return cls(chains, genesis, root)

    # -- the tree ------------------------------------------------------------

    @property
    def stability_window(self) -> int:
        """3k/f slots, rounded up: the forecast range and Genesis window of a
        Shelley-based era (``computeStabilityWindow``, cardano-ledger 8af7a3a9
        ``eras/shelley/impl/src/Cardano/Ledger/Shelley/StabilityWindow.hs:18-21``;
        ``eraGenesisWin``, ouroboros-consensus 88ae3dbc
        ``ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Ledger.hs:173-181``).
        """
        return math.ceil(3 * self.k / self.f - 1e-9)

    def chain(self, name: str) -> Chain:
        if name not in self.chains:
            raise ValueError(f"no chain {name!r} (chains: {', '.join(self.chains)})")
        return self.chains[name]

    def pos(self, b: I.Block | None) -> int:
        return -1 if b is None else self.loc[b.hash][1]

    def chain_of(self, b: I.Block) -> Chain:
        return self.chains[self.loc[b.hash][0]]

    def is_ancestor(self, a: I.Block | None, b: I.Block | None) -> bool:
        """``a`` is ``b`` or one of its ancestors (Origin is everyone's)."""
        if a is None:
            return True
        if b is None:
            return False
        pa, pb = self.pos(a), self.pos(b)
        return pa <= pb and self.chain_of(b).blocks[pa].hash == a.hash

    def common(self, a: I.Block | None, b: I.Block | None) -> I.Block | None:
        """The newest block ``a`` and ``b`` both descend from (``None``: Origin)."""
        if a is None or b is None:
            return None
        ca, cb = self.chain_of(a).blocks, self.chain_of(b).blocks
        lo, hi = -1, min(self.pos(a), self.pos(b))
        while lo < hi:  # the shared part of two chains from genesis is a prefix
            mid = (lo + hi + 1) // 2
            if ca[mid].hash == cb[mid].hash:
                lo = mid
            else:
                hi = mid - 1
        return None if lo < 0 else ca[lo]

    def after(self, anchor: I.Block | None, b: I.Block | None) -> list[I.Block]:
        """The blocks after ``anchor`` up to ``b`` (``anchor`` an ancestor of ``b``)."""
        if b is None:
            return []
        return self.chain_of(b).blocks[self.pos(anchor) + 1 : self.pos(b) + 1]

    def find_point(self, point: Any) -> tuple[bool, I.Block | None]:
        """A wire point (``[]`` or ``[slot, hash]``): whether the tree holds it, and its block."""
        if point == []:
            return True, None
        if isinstance(point, list) and len(point) == 2 and isinstance(point[1], bytes | bytearray):
            where = self.loc.get(bytes(point[1]))
            if where is not None:
                b = self.chains[where[0]].blocks[where[1]]
                if b.slot == point[0]:
                    return True, b
        return False, None

    def onset(self, b: I.Block) -> float:
        """Block ``b``'s slot onset, in epoch seconds."""
        return self.system_start + b.slot * self.slot_length

    def clamp(self, b: I.Block | None, wall: float) -> I.Block | None:
        """The newest ancestor of ``b`` whose slot has begun by ``wall`` (epoch seconds)."""
        if b is None or self.onset(b) <= wall:
            return b
        c = self.chain_of(b)
        last = math.floor((wall - self.system_start) / self.slot_length + 1e-9)
        p = min(bisect.bisect_right(self._slots[c.name], last) - 1, self.pos(b))
        return None if p < 0 else c.blocks[p]

    def next_onset(self, b: I.Block | None, wall: float) -> float | None:
        """When ``clamp(b)`` next moves towards ``b`` (``None``: it is ``b`` already)."""
        if b is None:
            return None
        c = self.clamp(b, wall)
        if c is not None and c.hash == b.hash:
            return None
        return self.onset(self.chain_of(b).blocks[self.pos(c) + 1])

    # -- references ------------------------------------------------------------

    def ref(self, chain: str, ref: Any) -> I.Block | None:
        """A schedule point on ``chain``: ``origin``/``never``, a block number,
        ``tip``, ``tip-N``, ``fork:N`` or ``<chain>:<ref>``.
        """
        if isinstance(ref, bool):
            raise ValueError(f"point {ref!r}: not a point")
        if isinstance(ref, int):
            return self.chain(chain).by_no(ref)
        s = str(ref).strip()
        if s in ("origin", "never"):
            return None
        if re.fullmatch(r"\d+", s):
            return self.chain(chain).by_no(int(s))
        if ":" in s and not s.startswith("fork:"):
            other, rest = s.split(":", 1)
            return self.ref(other, rest)
        ch = self.chain(chain)
        if s == "tip":
            return ch.blocks[-1]
        m = re.fullmatch(r"tip-(\d+)", s)
        if m:
            n = int(m.group(1))
            if n >= len(ch.blocks):
                raise ValueError(f"point {s!r}: chain {chain} has {len(ch.blocks)} blocks")
            return ch.blocks[-1 - n]
        m = re.fullmatch(r"fork:(\d+)", s)
        if m:
            if ch.fork_pos is None:
                raise ValueError(f"point {s!r}: chain {chain} has no parent, so no fork point")
            p = ch.fork_pos + int(m.group(1))
            if p >= len(ch.blocks):
                raise ValueError(f"point {s!r}: chain {chain} has {len(ch.blocks)} blocks")
            return None if p < 0 else ch.blocks[p]
        raise ValueError(
            f"point {ref!r}: not origin, never, N, tip, tip-N, fork:N or <chain>:<ref>"
        )


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class NodeState:
    """A peer's points at one time (``NodeState``, PointSchedule/NodeState.hs:24-29)."""

    tip: I.Block | None
    header: I.Block | None
    block: I.Block | None

    def names(self) -> dict[str, Any]:
        return {f: None if getattr(self, f) is None else getattr(self, f).block_no for f in FIELDS}


@dataclass(frozen=True)
class Ramp:
    """Release ``fields`` block by block from just after ``start`` to ``end``,
    evenly over ``(t0, t1]`` (or one block every ``every`` seconds after ``t0``).
    """

    t0: float
    start: Any
    end: Any
    fields: tuple[str, ...]
    t1: float | None = None
    every: float | None = None


@dataclass(frozen=True)
class Entry:
    """One schedule entry: at ``t``, set the named points (``ScheduleTipPoint``,
    ``ScheduleHeaderPoint``, ``ScheduleBlockPoint``, SinglePeer.hs:117-121), or a ramp.
    """

    t: float
    points: tuple[tuple[str, Any], ...] = ()
    ramp: Ramp | None = None


@dataclass(frozen=True)
class PeerExpect:
    """What the victim must do with a peer: drop it (over one of ``reasons``,
    by ``by_s`` seconds of the run clock) or keep it for the whole run.

    ``protocol`` and ``state`` pin an ``ExceededTimeLimit`` or
    ``ExceededSizeLimit`` to the mini-protocol and state token that ``show``
    renders (``ExceededTimeLimit (ChainSync) ServerAgency (SingNext SingCanAwait)``,
    ouroboros-network f4bf3dd0 ouroboros-network/api/lib/Ouroboros/Network/Protocol/Limits.hs:58-78):
    a limit hit in another protocol or state is another reason.
    """

    disconnect: bool = False
    reasons: tuple[str, ...] = ()
    by_s: float | None = None
    protocol: str | None = None
    state: str | None = None


@dataclass(frozen=True)
class PeerSpec:
    """One scheduled peer: its chain, its role and its point schedule.

    ``start_s``: its port opens ``start_s`` seconds after ``t0`` (upstream's
    ``psStartOrder``, PointSchedule.hs:211-215; a real victim retries a
    refused local root with its own back-off, so the real start is later).
    """

    name: str
    chain: str
    role: str
    schedule: tuple[Entry, ...]
    start_s: float = 0.0
    expect: PeerExpect = PeerExpect()
    #: ``False``: once the victim has dropped it, the peer closes every new
    #: connection at once. Upstream's simulated peers stay gone once killed
    #: (``startNode``, consensus-diffusion test PeerSimulator/Run.hs:416-417);
    #: a real victim re-dials its local roots. A scenario file's adversaries
    #: default to ``False``, its honest peers to ``True`` (:func:`_peer`).
    reconnect: bool = True


@dataclass(frozen=True)
class Scenario:
    """A scenario file: the peers, the victim's Genesis settings, the run's
    length and what Haskell must do.

    ``genesis``: the victim's ``LowLevelGenesisOptions`` overrides (keys of
    :data:`vibe.tools.devnet.injector.GENESIS_FLAG_KEYS`). ``min_end_s``: the
    run lasts that long after ``t0`` (``psMinEndTime``, PointSchedule.hs:216-219).
    ``judge_by_s``: by then every adversary has been judged; no honest peer may
    idle (``MsgAwaitReply``) before it, or the victim's GSM could go CaughtUp
    (all peers idling, Node/GSM.hs:377-405) and switch LoE, GDD, LoP and CSJ off.
    ``expect_tip``: the victim's final tip, a point (``<chain>:<ref>``), or empty.
    ``csj``: the CSJ checks (``dynamo``, ``jumps``, ``headers_once``).
    ``requires``: run-time premises checked on the chains (:func:`preflight`).
    """

    name: str
    what: str
    module: str
    findings: tuple[str, ...]
    haskell: str
    peers: tuple[PeerSpec, ...]
    min_end_s: float
    judge_by_s: float = 0.0
    genesis: dict[str, Any] = field(default_factory=dict)
    clock: str = "handshake"
    expect_tip: str = ""
    csj: dict[str, Any] = field(default_factory=dict)
    requires: dict[str, Any] = field(default_factory=dict)
    boot_timeout_s: float = 120.0

    @property
    def csj_on(self) -> bool:
        return bool(self.genesis.get("EnableCSJ", True))

    @property
    def jump_size(self) -> int:
        return int(self.genesis.get("CSJJumpSize", DEFAULT_CSJ_JUMP_SIZE))

    def peer(self, name: str) -> PeerSpec:
        for p in self.peers:
            if p.name == name:
                return p
        raise ValueError(f"{self.name}: no peer {name!r}")

    # -- loading -------------------------------------------------------------

    @classmethod
    def load(cls, path: Path) -> Scenario:
        """A scenario file: TOML (``.toml``) or JSON."""
        text = path.read_text()
        if path.suffix == ".toml":
            import tomllib

            doc = tomllib.loads(text)
        else:
            doc = json.loads(text)
        return cls.of_doc(doc, str(path))

    @classmethod
    def of_doc(cls, doc: dict[str, Any], where: str = "<scenario>") -> Scenario:
        name = str(doc.get("name") or "")
        if not name:
            raise ValueError(f"{where}: a scenario needs a name")
        victim = doc.get("victim") or {}
        genesis = dict(victim.get("genesis") or {})
        bad = sorted(set(genesis) - set(I.GENESIS_FLAG_KEYS))
        if bad:
            raise ValueError(
                f"{name}: unknown LowLevelGenesisOptions {bad} (Orphans.hs:49-59 knows "
                f"{', '.join(I.GENESIS_FLAG_KEYS)})"
            )
        peers = tuple(_peer(name, p) for p in doc.get("peer") or doc.get("peers") or [])
        exp = doc.get("expect") or {}
        sc = cls(
            name=name,
            what=str(doc.get("what", "")),
            module=str(doc.get("module", "")),
            findings=tuple(doc.get("findings") or ()),
            haskell=str(doc.get("haskell", "")),
            peers=peers,
            min_end_s=float(doc["min_end_s"]),
            judge_by_s=float(doc.get("judge_by_s", 0.0)),
            genesis=genesis,
            clock=str(doc.get("clock", "handshake")),
            expect_tip=str(exp.get("tip", "")),
            csj=dict(exp.get("csj") or {}),
            requires=dict(doc.get("requires") or {}),
            boot_timeout_s=float(victim.get("boot_timeout_s", 120.0)),
        )
        sc.validate()
        return sc

    def validate(self) -> None:
        """The checks that need no chain: names, roles, an honest peer, CSJ's peers."""
        n = self.name
        if not self.peers:
            raise ValueError(f"{n}: a scenario needs peers")
        names = [p.name for p in self.peers]
        if len(set(names)) != len(names):
            raise ValueError(f"{n}: peer names repeat: {names}")
        if not any(p.role == "honest" for p in self.peers):
            raise ValueError(f"{n}: a scenario needs an honest peer")
        if self.clock not in CLOCKS:
            raise ValueError(f"{n}: clock {self.clock!r} (one of {', '.join(CLOCKS)})")
        if self.clock == "handshake" and not any(p.start_s == 0 for p in self.peers):
            raise ValueError(f"{n}: the handshake clock needs a peer that starts at 0")
        if self.min_end_s <= 0 or self.judge_by_s > self.min_end_s:
            raise ValueError(f"{n}: needs 0 < min_end_s and judge_by_s <= min_end_s")
        if self.csj and not self.csj_on:
            raise ValueError(f"{n}: CSJ checks with EnableCSJ = false")
        if self.csj and len(self.peers) < 3:
            # CSJ.hs:143-148: the dynamo, and jumpers beside it (one of them an objector).
            raise ValueError(f"{n}: a CSJ scenario needs at least 3 peers (a dynamo and jumpers)")
        for p in self.peers:
            if p.expect.disconnect and p.role == "honest":
                raise ValueError(f"{n}: honest peer {p.name} cannot be expected to be dropped")
            for r in p.expect.reasons:
                if r not in EXCEPTIONS:
                    raise ValueError(
                        f"{n}: peer {p.name}: reason {r!r} (one of {', '.join(EXCEPTIONS)})"
                    )
        for k in self.requires:
            if k not in REQUIREMENTS:
                raise ValueError(f"{n}: unknown requirement {k!r} ({', '.join(REQUIREMENTS)})")
        for name in self.requires.get("forecast_from_origin") or ():
            self.peer(name)

    # -- resolving against the chains ------------------------------------------

    def resolve(self, chains: Chains) -> dict[str, list[tuple[float, NodeState]]]:
        """Every peer's timeline on ``chains``: validated ``(t, NodeState)`` steps.

        Checks tip >= header >= block at every step (SinglePeer.hs:44-46) and,
        for honest peers, that none idles before ``judge_by_s`` and none stays
        silent (header below tip, no new header) for more than
        ``CAN_AWAIT_S - CAN_AWAIT_MARGIN_S`` within the run.
        """
        out: dict[str, list[tuple[float, NodeState]]] = {}
        for p in self.peers:
            chains.chain(p.chain)
            tl = timeline(p, chains)
            if not tl:
                raise ValueError(f"{self.name}: peer {p.name} has an empty schedule")
            for t, st in tl:
                tb, hb, bb = _block_no(st.tip), _block_no(st.header), _block_no(st.block)
                if not tb >= hb >= bb:
                    raise ValueError(
                        f"{self.name}: peer {p.name} at {t:g} s: tip {_nm(st.tip)} >= header "
                        f"{_nm(st.header)} >= block {_nm(st.block)} does not hold (SinglePeer.hs:44-46)"
                    )
            if p.role == "honest":
                self._check_honest(p, tl, chains)
            out[p.name] = tl
        if self.expect_tip:
            self.tip_block(chains)
        if self.csj_on:
            # Also the default, 2 * 2160: a jump past the forecast range blocks
            # syncing (Node/Genesis.hs:177-182), which a devnet's small k
            # reaches at once.
            sw = chains.stability_window
            if self.jump_size > sw:
                raise ValueError(
                    f"{self.name}: CSJJumpSize {self.jump_size}"
                    + ("" if "CSJJumpSize" in self.genesis else " (the default)")
                    + f" is past the chain's 3k/f = {sw} slots (Genesis.hs:177-182): set "
                    "CSJJumpSize or EnableCSJ = false"
                )
        return out

    def _check_honest(
        self, p: PeerSpec, tl: list[tuple[float, NodeState]], chains: Chains
    ) -> None:
        idle_at = next(
            (t for t, st in tl if st.header is not None and chains.is_ancestor(st.tip, st.header)),
            None,
        )
        if idle_at is not None and idle_at < self.judge_by_s:
            raise ValueError(
                f"{self.name}: honest peer {p.name} has served its tip at {idle_at:g} s, before "
                f"judge_by_s {self.judge_by_s:g} s: it would idle and let the GSM go CaughtUp "
                "(GSM.hs:377-405)"
            )
        limit = CAN_AWAIT_S - CAN_AWAIT_MARGIN_S
        if tl[0][0] > limit:  # offline: the victim's MsgFindIntersect waits in StIntersect
            raise ValueError(
                f"{self.name}: honest peer {p.name} is offline until {tl[0][0]:g} s: past the "
                f"{CAN_AWAIT_S:g} s StIntersect limit less {CAN_AWAIT_MARGIN_S:g} s (Limits.hs:111-112)"
            )
        since: float | None = None  # when the current silence began
        prev: Any = object()
        for i, (t, st) in enumerate(tl):
            if t >= self.min_end_s:
                break
            end = min(tl[i + 1][0] if i + 1 < len(tl) else self.min_end_s, self.min_end_s)
            behind = st.header is None or not chains.is_ancestor(st.tip, st.header)
            if not behind:
                since = None
            else:
                if since is None or _hash(st.header) != prev:
                    since = t
                if end - since > limit:
                    raise ValueError(
                        f"{self.name}: honest peer {p.name} serves no new header from "
                        f"{since:g} s to {end:g} s while behind its tip: past the "
                        f"{CAN_AWAIT_S:g} s CanAwait limit less {CAN_AWAIT_MARGIN_S:g} s "
                        "(Limits.hs:111-112)"
                    )
            prev = _hash(st.header)

    def tip_block(self, chains: Chains) -> I.Block | None:
        """The expected final tip's block (``expect.tip``, a ``<chain>:<ref>``)."""
        if ":" not in self.expect_tip:
            raise ValueError(f"{self.name}: expect.tip {self.expect_tip!r} needs <chain>:<ref>")
        chain, ref = self.expect_tip.split(":", 1)
        return chains.ref(chain, ref)


def _at_tip(chains: Chains, st: NodeState) -> bool:
    """The header point is at or past the tip point: a ``MsgRequestNext``
    served up to it is answered ``MsgAwaitReply`` (Handlers.hs:134-136).
    """
    return st.header is not None and chains.is_ancestor(st.tip, st.header)


def _nm(b: I.Block | None) -> str:
    return "origin" if b is None else f"#{b.block_no}"


def _hash(b: I.Block | None) -> bytes | None:
    return None if b is None else b.hash


def _num(v: Any, what: str) -> float:
    if isinstance(v, bool) or not isinstance(v, int | float):
        raise ValueError(f"{what}: {v!r} is not a number")
    return float(v)


def _peer(sc: str, d: dict[str, Any]) -> PeerSpec:
    name = str(d.get("name") or "")
    if not name:
        raise ValueError(f"{sc}: a peer needs a name")
    role = str(d.get("role", ""))
    if role not in ROLES:
        raise ValueError(f"{sc}: peer {name}: role {role!r} (one of {', '.join(ROLES)})")
    entries: list[Entry] = []
    for e in d.get("schedule") or []:
        if "ramp" in e:
            r = e["ramp"]
            fields = tuple(r.get("fields") or e.get("fields") or ("header", "block"))
            if any(f not in FIELDS for f in fields):
                raise ValueError(f"{sc}: peer {name}: ramp fields {fields}")
            t1, every = r.get("t1"), r.get("every")
            if (t1 is None) == (every is None):
                raise ValueError(f"{sc}: peer {name}: a ramp has t1 or every")
            ramp = Ramp(
                _num(r["t0"], f"{sc}: {name}: ramp t0"),
                r["from"],
                r["to"],
                fields,
                None if t1 is None else _num(t1, f"{sc}: {name}: ramp t1"),
                None if every is None else _num(every, f"{sc}: {name}: ramp every"),
            )
            if (ramp.t1 is not None and ramp.t1 < ramp.t0) or (
                ramp.every is not None and ramp.every <= 0
            ):
                raise ValueError(f"{sc}: peer {name}: a ramp runs forward in time")
            entries.append(Entry(ramp.t0, (), ramp))
            continue
        pts = tuple((f, e[f]) for f in FIELDS if f in e)
        if not pts:
            raise ValueError(f"{sc}: peer {name}: an entry sets tip, header or block, or ramps")
        entries.append(Entry(_num(e.get("t", 0), f"{sc}: {name}: t"), pts))
    if not entries:
        raise ValueError(f"{sc}: peer {name}: an empty schedule")
    if any(e.t < 0 for e in entries):
        raise ValueError(f"{sc}: peer {name}: times are >= 0")
    x = d.get("expect") or {}
    expect = PeerExpect(
        bool(x.get("disconnect", False)),
        tuple(x.get("reasons") or ()),
        None if x.get("by_s") is None else float(x["by_s"]),
        None if x.get("protocol") is None else str(x["protocol"]),
        None if x.get("state") is None else str(x["state"]),
    )
    if expect.reasons and not expect.disconnect:
        raise ValueError(f"{sc}: peer {name}: reasons are for an expected disconnect")
    if (expect.protocol or expect.state) and not any(
        r.startswith("Exceeded") for r in expect.reasons
    ):
        raise ValueError(
            f"{sc}: peer {name}: protocol and state pin an ExceededTimeLimit or ExceededSizeLimit"
        )
    return PeerSpec(
        name,
        str(d.get("chain") or ""),
        role,
        tuple(entries),
        float(d.get("start_s", 0.0)),
        expect,
        # An adversary dropped once stays gone, as upstream's do (Run.hs:416-417).
        bool(d.get("reconnect", role != "adversary")),
    )


def timeline(p: PeerSpec, chains: Chains) -> list[tuple[float, NodeState]]:
    """A peer's schedule as ``(t, NodeState)`` steps: points accumulate from
    all-Origin (PointSchedule.hs:176-185); steps at one time are merged.
    """
    steps: list[tuple[float, int, str, I.Block | None]] = []
    seq = 0
    for e in p.schedule:
        if e.ramp is None:
            for f, ref in e.points:
                steps.append((e.t, seq, f, chains.ref(p.chain, ref)))
                seq += 1
            continue
        r = e.ramp
        a, z = chains.ref(p.chain, r.start), chains.ref(p.chain, r.end)
        if not chains.is_ancestor(a, z):
            raise ValueError(f"peer {p.name}: a ramp's from is not an ancestor of its to")
        path = chains.after(a, z)
        for i, b in enumerate(path, 1):
            t = r.t0 + i * r.every if r.every is not None else r.t0 + (r.t1 - r.t0) * i / len(path)
            for f in r.fields:
                steps.append((t, seq, f, b))
                seq += 1
    steps.sort(key=lambda s: (s[0], s[1]))
    out: list[tuple[float, NodeState]] = []
    cur = {f: None for f in FIELDS}
    for t, _seq, f, b in steps:
        cur[f] = b
        st = NodeState(cur["tip"], cur["header"], cur["block"])
        if out and out[-1][0] == t:
            out[-1] = (t, st)
        else:
            out.append((t, st))
    return out


# ---------------------------------------------------------------------------
# The Handlers port (pure)
# ---------------------------------------------------------------------------


def request_next(
    chains: Chains, intersection: I.Block | None, st: NodeState
) -> tuple[str, I.Block | None]:
    """``handlerRequestNext`` (Handlers.hs:100-167): ``("forward", header)``,
    ``("backward", point)``, ``("await", None)`` or ``("wait", None)``.

    ``intersection`` is the last point this connection's client holds.
    """
    hp = st.header
    anchor = chains.common(intersection, hp)
    at_source = _hash(anchor) == _hash(intersection)
    ahead = chains.after(anchor, hp)
    if at_source and not ahead:
        # Served up to the header point: wait for the client if the header
        # point is at or past the tip point (134-136), else say nothing (137-139).
        return ("await", None) if chains.is_ancestor(st.tip, hp) else ("wait", None)
    if at_source:
        return "forward", ahead[0]  # 142-145
    if not ahead:
        return "wait", None  # the header point is behind the intersection (148-159)
    return "backward", anchor  # the header point is on another branch (162-165)


def servable(chains: Chains, b: I.Block, st: NodeState) -> bool:
    """``handlerSendBlocks``'s test (Handlers.hs:313-344): ``b`` is at or behind the
    block point, or the block point has left ``b``'s branch with the header point.
    """
    if chains.is_ancestor(b, st.block):
        return True
    return (
        not chains.is_ancestor(b, st.header)
        and chains.is_ancestor(st.block, st.header)
        and not chains.is_ancestor(st.block, b)
    )


def _tip(b: I.Block | None) -> list[Any]:
    """``encodeTip`` (ouroboros-network api/lib/Ouroboros/Network/Block.hs:302-314):
    ``[point, blockNo]``, ``[[], 0]`` for Origin.
    """
    return [[], 0] if b is None else [b.point, b.block_no]


def _point(b: I.Block | None) -> list[Any]:
    return [] if b is None else b.point


# ---------------------------------------------------------------------------
# The run clock
# ---------------------------------------------------------------------------


class RunClock:
    """The run clock every peer shares: ``now()`` is seconds since ``t0``
    (``None`` before it starts), ``wall()`` epoch seconds.
    """

    def __init__(self) -> None:
        self.t0: float | None = None
        self.t0_wall: float | None = None
        self._started: asyncio.Event | None = None

    def _event(self) -> asyncio.Event:
        if self._started is None:
            self._started = asyncio.Event()
        return self._started

    def start(self) -> None:
        if self.t0 is None:
            self.t0, self.t0_wall = time.monotonic(), time.time()
            self._event().set()

    def now(self) -> float | None:
        return None if self.t0 is None else time.monotonic() - self.t0

    def wall(self) -> float:
        return time.time()

    async def sleep_until(self, t: float | None, wall: float | None = None) -> None:
        """Until run time ``t`` or epoch time ``wall`` (forever if neither); may
        return early (callers re-check).
        """
        if self.t0 is None:
            await self._event().wait()
            return
        delays = []
        if t is not None:
            delays.append(t - (self.now() or 0.0))
        if wall is not None:
            delays.append(wall - self.wall())
        if not delays:
            await asyncio.Event().wait()
        elif min(delays) > 0:
            await asyncio.sleep(min(delays))


class ManualClock(RunClock):
    """A clock the caller moves (tests): ``advance`` wakes every sleeper."""

    def __init__(self, wall: float = 0.0) -> None:
        super().__init__()
        self.t: float | None = None
        self.w = wall
        self._tick: asyncio.Event | None = None

    def _poke(self) -> None:
        if self._tick is not None:
            self._tick.set()
        self._tick = asyncio.Event()

    def start(self) -> None:
        if self.t is None:
            self.t, self.t0, self.t0_wall = 0.0, 0.0, self.w
            self._poke()

    def now(self) -> float | None:
        return self.t

    def wall(self) -> float:
        return self.w

    def advance(self, dt: float) -> None:
        if self.t is None:
            self.start()
        self.t = (self.t or 0.0) + dt
        self.w += dt
        self._poke()

    async def sleep_until(self, t: float | None, wall: float | None = None) -> None:
        if self.t is not None and (
            (t is not None and self.t >= t) or (wall is not None and self.w >= wall)
        ):
            return
        if self._tick is None:
            self._tick = asyncio.Event()
        await self._tick.wait()


# ---------------------------------------------------------------------------
# The scheduled peer: one port, one schedule, its own counters
# ---------------------------------------------------------------------------


class ScheduledPeer:
    """Serves one :class:`PeerSpec` on every connection to its port.

    ``gate_onsets``: clamp every point to the newest block whose slot has
    begun (:meth:`Chains.clamp`).
    """

    def __init__(
        self,
        spec: PeerSpec,
        tl: list[tuple[float, NodeState]],
        chains: Chains,
        clock: RunClock,
        events: I.Events,
        magic: int,
        gate_onsets: bool = True,
        start_clock_on_handshake: bool = True,
    ) -> None:
        self.spec = spec
        self.name = spec.name
        self.timeline = tl
        self._times = [t for t, _ in tl]
        self.chains = chains
        self.clock = clock
        self.events = events
        self.magic = magic
        self.gate_onsets = gate_onsets
        self.start_clock_on_handshake = start_clock_on_handshake
        self.connections = 0
        self.handshakes = 0
        self.refused = 0
        self._conn_ids = 0
        #: Connections the victim closed, before the run started stopping it.
        self.disconnects: list[dict[str, Any]] = []
        #: Every connection served (not refused): its id and run time.
        self.connects: list[dict[str, Any]] = []
        self.sent_headers: set[bytes] = set()
        self.fetched: set[bytes] = set()
        #: What the servers answered, and ``find_intersect`` / ``request_next``:
        #: the chain-sync requests the victim sent (none: it never synced from it).
        self.counts = {
            k: 0
            for k in ("forward", "backward", "await", "silent", "no_blocks", "find_intersect",
                      "request_next")
        }  # fmt: skip
        #: Set when the run stops the victim: its closes are not the victim's verdict.
        self.stopping = False

    # -- state -------------------------------------------------------------

    def rt(self) -> float | None:
        t = self.clock.now()
        return None if t is None else round(t, 3)

    def raw_state(self, t: float | None = None) -> NodeState | None:
        if t is None:
            t = self.clock.now()
            if t is None:  # before t0 every peer is offline
                return None
        i = bisect.bisect_right(self._times, t + 1e-9) - 1
        return None if i < 0 else self.timeline[i][1]

    def state(self) -> NodeState | None:
        st = self.raw_state()
        if st is None or not self.gate_onsets:
            return st
        w = self.clock.wall()
        c = self.chains.clamp
        return NodeState(c(st.tip, w), c(st.header, w), c(st.block, w))

    def next_change(self) -> tuple[float | None, float | None]:
        t = self.clock.now()
        nt = None
        if t is not None:
            i = bisect.bisect_right(self._times, t + 1e-9)
            nt = self._times[i] if i < len(self._times) else None
        nw = None
        st = self.raw_state()
        if st is not None and self.gate_onsets:
            w = self.clock.wall()
            ons = [self.chains.next_onset(b, w) for b in (st.tip, st.header, st.block)]
            ons = [o for o in ons if o is not None]
            nw = min(ons) if ons else None
        return nt, nw

    async def wait_change(self) -> None:
        await self.clock.sleep_until(*self.next_change())

    # -- connections ---------------------------------------------------------

    def on_handshake(self, cid: int) -> None:
        self.handshakes += 1
        if self.start_clock_on_handshake:
            self.clock.start()
        self.events.add("handshake_ok", conn=cid, rt=self.rt())

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._conn_ids += 1
        if self.disconnects and not self.spec.reconnect:
            self.refused += 1
            self.events.add("refused", conn=self._conn_ids, rt=self.rt())
            with contextlib.suppress(Exception):
                writer.close()
            return
        conn = _ScheduledConn(self, self._conn_ids, reader, writer)
        self.connections += 1
        self.connects.append({"conn": conn.cid, "rt": self.rt()})
        self.events.add(
            "connect", conn=conn.cid, rt=self.rt(), peer=str(writer.get_extra_info("peername"))
        )
        try:
            await conn.run()
        except (asyncio.IncompleteReadError, ConnectionError) as exc:
            d = {
                "conn": conn.cid,
                "rt": self.rt(),
                "reason": type(exc).__name__,
                "headers": len(conn.headers),
                "at_stop": self.stopping,
            }
            if not self.stopping:
                self.disconnects.append(d)
            self.events.add("disconnect", **d)
        except Exception as exc:  # a malformed message from the victim: record and drop
            self.events.add(
                "error", conn=conn.cid, rt=self.rt(), reason=f"{type(exc).__name__}: {exc}"
            )
        finally:
            conn.stop()
            with contextlib.suppress(Exception):
                writer.close()

    def summary(self) -> dict[str, Any]:
        return {
            "connections": self.connections,
            "handshakes": self.handshakes,
            "refused": self.refused,
            "connects": self.connects,
            "disconnects": self.disconnects,
            "headers_sent": len(self.sent_headers),
            "blocks_fetched": len(self.fetched),
            "counts": dict(self.counts),
        }


class _ScheduledConn(I._Conn):
    """A connection to a :class:`ScheduledPeer`: the injector's mux, codec and
    handshake, with the scheduled chain-sync and block-fetch servers.
    """

    inj: Any

    async def _handshake(self, msg: Any) -> None:
        await super()._handshake(msg)
        last = self.inj.events.items[-1] if self.inj.events.items else {}
        if last.get("kind") == "handshake" and last.get("conn") == self.cid:
            self.inj.on_handshake(self.cid)

    async def _online(self) -> NodeState:
        while True:
            st = self.inj.state()
            if st is not None:
                return st
            await self.inj.wait_change()

    async def _chain_sync(self) -> None:
        peer: ScheduledPeer = self.inj
        chains = peer.chains
        q = self.queues[I.CHAIN_SYNC]
        intersection: I.Block | None = None
        rollback: list[Any] | None = None
        while True:
            msg = await q.get()
            tag = msg[0] if isinstance(msg, list) and msg else None
            if tag == 4:  # MsgFindIntersect points (handlerFindIntersection)
                peer.counts["find_intersect"] += 1
                st = await self._online()
                found = None
                for p in msg[1]:
                    known, b = chains.find_point(p)
                    if known and chains.is_ancestor(b, st.tip):
                        found = (p, b)
                        break
                if found is None:
                    await self.send(I.CHAIN_SYNC, [6, _tip(st.tip)])
                else:
                    intersection, rollback = found[1], found[0]
                    await self.send(I.CHAIN_SYNC, [5, found[0], _tip(st.tip)])
                peer.events.add(
                    "intersect",
                    conn=self.cid,
                    rt=peer.rt(),
                    found=None if found is None else _block_no(found[1]),
                )
            elif tag == 0:  # MsgRequestNext
                peer.counts["request_next"] += 1
                if rollback is not None:
                    st = await self._online()
                    await self.send(I.CHAIN_SYNC, [3, rollback, _tip(st.tip)])
                    rollback = None
                    continue
                awaited = silent = False
                while True:
                    st = peer.state()
                    if st is None:
                        await peer.wait_change()
                        continue
                    kind, b = request_next(chains, intersection, st)
                    if kind == "forward":
                        assert b is not None
                        await self.send(
                            I.CHAIN_SYNC, [2, [b.header_era, I.Tag(24, b.header)], _tip(st.tip)]
                        )
                        intersection = b
                        self.headers.add(b.hash)
                        peer.sent_headers.add(b.hash)
                        peer.counts["forward"] += 1
                        peer.events.add(
                            "roll_forward", conn=self.cid, rt=peer.rt(), block_no=b.block_no,
                            slot=b.slot, hash=b.hash.hex(),
                        )  # fmt: skip
                        break
                    if kind == "backward":
                        await self.send(I.CHAIN_SYNC, [3, _point(b), _tip(st.tip)])
                        intersection = b
                        peer.counts["backward"] += 1
                        peer.events.add(
                            "roll_backward", conn=self.cid, rt=peer.rt(), to=_block_no(b)
                        )
                        break
                    if kind == "await" and not awaited:
                        await self.send(I.CHAIN_SYNC, [1])  # MsgAwaitReply
                        awaited = True
                        peer.counts["await"] += 1
                        peer.events.add(
                            "await_reply", conn=self.cid, rt=peer.rt(), at=_block_no(st.header)
                        )
                    elif kind == "wait" and not silent and not awaited:
                        silent = True
                        peer.counts["silent"] += 1
                        peer.events.add(
                            "silent", conn=self.cid, rt=peer.rt(), header=_block_no(st.header),
                            tip=_block_no(st.tip),
                        )  # fmt: skip
                    await peer.wait_change()
            elif tag == 7:  # MsgDone
                peer.events.add("chain_sync_done", conn=self.cid, rt=peer.rt())
                return
            else:
                raise ValueError(f"chain-sync: unexpected {msg!r}")

    async def _block_fetch(self) -> None:
        peer: ScheduledPeer = self.inj
        chains = peer.chains
        q = self.queues[I.BLOCK_FETCH]
        while True:
            msg = await q.get()
            tag = msg[0] if isinstance(msg, list) and msg else None
            if tag == 0:  # MsgRequestRange from to
                kf, lo = chains.find_point(msg[1])
                kt, hi = chains.find_point(msg[2])
                if not (kf and kt) or lo is None or hi is None or not chains.is_ancestor(lo, hi):
                    await self.send(I.BLOCK_FETCH, [3])  # MsgNoBlocks: no chain holds it
                    peer.counts["no_blocks"] += 1
                    peer.events.add("no_blocks", conn=self.cid, rt=peer.rt())
                    continue
                await self._online()
                await self.send(I.BLOCK_FETCH, [2])  # MsgStartBatch
                rng = [lo, *chains.after(lo, hi)]
                for b in rng:
                    waited = False
                    while True:
                        st = peer.state()
                        if st is not None and servable(chains, b, st):
                            break
                        if not waited:
                            waited = True
                            peer.events.add(
                                "block_wait", conn=self.cid, rt=peer.rt(), block_no=b.block_no
                            )
                        await peer.wait_change()
                    await self.send(I.BLOCK_FETCH, [4, I.Tag(24, b.raw)])
                    peer.fetched.add(b.hash)
                await self.send(I.BLOCK_FETCH, [5])  # MsgBatchDone
                peer.events.add(
                    "fetched", conn=self.cid, rt=peer.rt(), block_nos=[b.block_no for b in rng]
                )
            elif tag == 1:  # MsgClientDone
                return
            else:
                raise ValueError(f"block-fetch: unexpected {msg!r}")


async def serve_peers(
    sc: Scenario,
    chains: Chains,
    tls: dict[str, list[tuple[float, NodeState]]],
    clock: RunClock,
    out: Path | None,
    host: str,
    ports: dict[str, int],
    gate_onsets: bool = True,
) -> tuple[dict[str, ScheduledPeer], list[asyncio.Task[Any]]]:
    """One :class:`ScheduledPeer` per peer, each listening on its port once
    ``start_s`` has passed on ``clock``. The tasks hold the servers; cancel them to close.
    """
    peers: dict[str, ScheduledPeer] = {}
    tasks: list[asyncio.Task[Any]] = []
    ready: list[asyncio.Future[None]] = []
    loop = asyncio.get_running_loop()
    for spec in sc.peers:
        ev = I.Events(None if out is None else out / f"{spec.name}.events.jsonl")
        peer = ScheduledPeer(
            spec, tls[spec.name], chains, clock, ev, chains.network_magic, gate_onsets,
            start_clock_on_handshake=sc.clock == "handshake",
        )  # fmt: skip
        peers[spec.name] = peer
        fut: asyncio.Future[None] = loop.create_future()
        ready.append(fut)

        async def listen(peer: ScheduledPeer = peer, fut: asyncio.Future[None] = fut) -> None:
            try:
                if peer.spec.start_s > 0:
                    while (clock.now() or 0.0) < peer.spec.start_s:
                        await clock.sleep_until(peer.spec.start_s)
                server = await asyncio.start_server(peer.handle, host, ports[peer.name])
            except BaseException as exc:
                if not fut.done():
                    fut.set_exception(exc)
                raise
            peer.events.add("listen", rt=peer.rt(), host=host, port=ports[peer.name])
            if not fut.done():
                fut.set_result(None)
            try:
                async with server:
                    await server.serve_forever()
            finally:
                server.close()

        tasks.append(loop.create_task(listen()))
    # The peers that start at once are listening before the victim starts.
    await asyncio.gather(*(f for f, s in zip(ready, sc.peers, strict=True) if s.start_s == 0))
    return peers, tasks


# ---------------------------------------------------------------------------
# Preflight: the premises a run needs from its chains
# ---------------------------------------------------------------------------


def preflight(
    sc: Scenario,
    chains: Chains,
    tls: dict[str, list[tuple[float, NodeState]]],
    wall: float,
) -> tuple[str | None, list[str]]:
    """``(void reason or None, notes)``: the scenario's ``requires`` on these chains at ``wall``.

    * ``tip_age_s = {peer = S}``: the peer's final tip slot began at least
      ``S`` seconds before ``wall`` (a historicity case needs a candidate older
      than the 133 200 s cutoff, Genesis.hs:151, HistoricityCheck.hs:168-180);
    * ``gdd = {dense = "<peer>", sparse = "<peer>"}``: past the two chains'
      intersection, the dense chain has more blocks in the Genesis window
      (3k/f slots, Ledger.hs:174) than the sparse one, and more than ``k``;
      the sparse one has a block after the window, so its density is known
      exactly (``densityDisconnect``, Genesis/Governor.hs:399-433, :465-486);
    * ``forecast_from_origin = ["<peer>", ...]``: every header the peer's
      schedule serves has a slot below 3k/f, so the victim validates it with
      the genesis ledger's forecast whatever its selection (the forecast from
      a ledger at Origin ends at slot 3k/f, exclusive: ``maxFor``,
      ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/SupportsProtocol.hs:126-127,
      and across the Byron-to-Shelley boundary at slot 0,
      Ouroboros/Consensus/Cardano/CanHardFork.hs:476-477); past it the client
      waits for the selection to move (ChainSync/Client.hs:1865-1884).

    Every scenario without ``tip_age_s`` is also checked for the opposite:
    no tip it may idle at (a ``MsgAwaitReply``'s candidate tip) may be older
    than the historicity cutoff before the run ends, or an honest peer could
    be dropped over ``HistoricityError`` because the chains are stale
    (Node/Genesis.hs:148-151, HistoricityCheck.hs:164-180).

    The notes say which scheduled blocks are still ahead of the wall clock
    (they are served at their slots' onsets).
    """
    notes: list[str] = []
    if not sc.requires.get("tip_age_s"):
        idle: list[tuple[float, str, I.Block]] = []
        for p in sc.peers:
            tl = tls[p.name]
            tips = [st.tip for _t, st in tl if _at_tip(chains, st)]
            if p.role == "honest":
                tips.append(tl[-1][1].tip)
            idle += [(chains.onset(b), p.name, b) for b in tips if b is not None]
        if idle:
            onset, who, b = min(idle, key=lambda x: x[0])
            age = wall - onset + sc.min_end_s
            if age >= HISTORICITY_CUTOFF_S:
                return (
                    f"{who}: its tip #{b.block_no} (slot {b.slot}) would be {age:.0f} s old by "
                    f"the run's end, past the {HISTORICITY_CUTOFF_S} s historicity cutoff "
                    "(Genesis.hs:148-151): the chains are stale, forge fresh ones"
                ), notes
            notes.append(
                f"oldest idle tip: {who} #{b.block_no}, {age:.0f} s old at the run's end "
                f"(cutoff {HISTORICITY_CUTOFF_S} s)"
            )
    for name in sc.requires.get("forecast_from_origin") or ():
        sw = chains.stability_window
        late = [
            st.header for _t, st in tls[name] if st.header is not None and st.header.slot >= sw
        ]
        if late:
            b = late[0]
            return (
                f"{name}: it serves header #{b.block_no} at slot {b.slot}, not below 3k/f = {sw}: "
                "the victim would wait for its selection to move before validating it "
                "(SupportsProtocol.hs:126-127, Client.hs:1865-1884)"
            ), notes
        notes.append(f"{name}: every header it serves is below slot 3k/f = {sw}")
    for name, need in (sc.requires.get("tip_age_s") or {}).items():
        tip = tls[sc.peer(name).name][-1][1].tip
        if tip is None:
            return f"{name}: its schedule's final tip is Origin, it has no age", notes
        age = wall - chains.onset(tip)
        if age < float(need):
            return (
                f"{name}: its final tip #{tip.block_no} (slot {tip.slot}) is {age:.0f} s old, "
                f"the scenario needs {float(need):.0f} s (a chain forged with an older systemStart)"
            ), notes
        notes.append(f"{name}: final tip {age:.0f} s old (needs {float(need):.0f} s)")
    gdd = sc.requires.get("gdd")
    if gdd:
        dense = chains.chain(sc.peer(gdd["dense"]).chain)
        sparse = chains.chain(sc.peer(gdd["sparse"]).chain)
        meet = chains.common(dense.blocks[-1], sparse.blocks[-1])
        lo = -1 if meet is None else meet.slot
        sgen = chains.stability_window
        hi = lo + 1 + sgen  # firstSlotAfterGenesisWindow (Governor.hs:509-510)
        nd = sum(1 for b in dense.blocks if lo < b.slot < hi)
        ns = sum(1 for b in sparse.blocks if lo < b.slot < hi)
        after = any(b.slot >= hi for b in sparse.blocks)
        notes.append(
            f"gdd: past slot {lo}, window {sgen} slots: {dense.name} {nd} blocks, "
            f"{sparse.name} {ns}, {sparse.name} past the window: {after}"
        )
        if not (nd > ns and nd > chains.k and after):
            return (
                f"gdd premise fails: {dense.name} needs more blocks than {sparse.name} "
                f"({nd} vs {ns}) and more than k = {chains.k} in the {sgen}-slot window after "
                f"slot {lo}, and {sparse.name} a block after it ({after})"
            ), notes
    ahead = 0
    for tl in tls.values():
        for _t, st in tl:
            for b in (st.tip, st.header, st.block):
                if b is not None and chains.onset(b) > wall:
                    ahead = max(ahead, b.slot)
    if ahead:
        notes.append(
            f"scheduled blocks up to slot {ahead} are ahead of the wall clock: they go out at "
            "their slots' onsets"
        )
    return None, notes


# ---------------------------------------------------------------------------
# The victim's trace log
# ---------------------------------------------------------------------------

_CONN_ID = re.compile(r'"connectionId"\s*:\s*"([^"]*)"')
_ADDR_PORT = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}:(\d{1,5})(?!\d)")
_EXC = re.compile(r"(?<![A-Za-z0-9_])(" + "|".join(EXCEPTIONS) + r")(?![A-Za-z0-9_])")
_EMPTY_BUCKET = re.compile(r"(?<![A-Za-z0-9_])EmptyBucket(?![A-Za-z0-9_])")
_LIMIT_HEAD = re.compile(r"Exceeded(?:Time|Size)Limit \(")
_WORD = re.compile(r"\w+")


def _balanced(text: str, i: int) -> tuple[str, int] | None:
    """The text inside the parenthesis opening at ``text[i]``, and the index
    just past its closing one; ``None`` if it does not close.
    """
    if i >= len(text) or text[i] != "(":
        return None
    depth = 0
    for j in range(i, len(text)):
        if text[j] == "(":
            depth += 1
        elif text[j] == ")":
            depth -= 1
            if depth == 0:
                return text[i + 1 : j], j + 1
    return None


def limit_failure(text: str) -> tuple[str, str | None, str | None] | None:
    """Protocol, agency and state of the ``show`` of a ``ProtocolLimitFailure``
    at the start of ``text``, or ``None`` if it is not one.

    The ``show`` is ``ExceededTimeLimit (<showProxy ps>) <show activeAgency>
    (<show stok>)`` (ouroboros-network f4bf3dd0
    ouroboros-network/api/lib/Ouroboros/Network/Protocol/Limits.hs:58-78), and
    ``showProxy`` of a protocol with type arguments carries them, nested:
    11.2.4 traces ``ExceededTimeLimit (ChainSync (Header (HardForkBlock ...))
    (Tip HardForkBlock ...)) ServerHasAgency (SingNext SingCanAwait)``
    (measured on the devnet, M7.0.16b smoke). The protocol is the proxy's
    first word.
    """
    m = _LIMIT_HEAD.match(text)
    if m is None:
        return None
    got = _balanced(text, m.end() - 1)
    if got is None:
        return None
    proxy, k = got
    w = _WORD.match(proxy)
    if w is None:
        return None
    agency = state = None
    a = re.compile(r" (\w+)").match(text, k)
    if a is not None:
        agency = a.group(1)
        st = _balanced(text, a.end() + 1) if text[a.end() : a.end() + 2] == " (" else None
        if st is not None:
            state = st[0]
    return w.group(0), agency, state


def _epoch(at: Any) -> float | None:
    if not isinstance(at, str):
        return None
    with contextlib.suppress(ValueError):
        return datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp()
    return None


def _ports_of(line: str, ports: set[int]) -> set[int]:
    """The scheduled peers a trace line is about: the remote port of each
    ``connectionId`` (``"<local> <remote>"``, ouroboros-network
    tracing/Ouroboros/Network/Tracing/ConnectionId.hs:15-20), else any
    ``address:port`` naming a peer's port.
    """
    out: set[int] = set()
    for cid in _CONN_ID.findall(line):
        addrs = _ADDR_PORT.findall(cid)
        if addrs:
            out.add(int(addrs[-1]))
    if not out:
        out = {int(p) for p in _ADDR_PORT.findall(line)}
    return out & ports


def parse_trace(text: str, ports: dict[str, int], t0_wall: float | None = None) -> dict[str, Any]:
    """What the victim's machine-format log says, per peer and overall.

    Per peer: the :data:`EXCEPTIONS` its lines name (with the namespace that
    carried each: ``ChainSync.Client.Exception`` at Warning, ouroboros-consensus
    tracing/Ouroboros/Consensus/Tracing/Consensus.hs:415-416, and the mux's
    ``Net.Mux.Remote.ExceptionExit`` at Notice, ouroboros-network
    tracing/Network/Mux/Tracing.hs:383-389, :495-496, :520), its downloaded
    headers (``ChainSync.Client.DownloadedHeader``), its CSJ events
    (``Consensus.CSJ.*``) and jump results. Overall: the GSM's transitions, the
    GDD's disconnections, the LoE debug lines (``loe_enabled``/``loe_disabled``:
    how many render the LoE fragment, how many :data:`LOE_DISABLED`), the
    last adoption's tip, and ``option_lines``: how many lines only a victim
    with an option on emits (``csj``: :data:`CSJ_ONLY_NS`; ``gdd``:
    ``Consensus.GDD``, whose watcher runs only under ``LoEAndGDDEnabled``,
    ouroboros-consensus-diffusion NodeKernel.hs:347-362; ``lop``: an
    ``EmptyBucket``, the only LoP-specific trace: ``GaveLoPToken`` is traced
    for every new best header whether the bucket is on or a dummy,
    ChainSync/Client.hs:1986-1994, :482-497).
    """
    by_port = {p: n for n, p in ports.items()}
    pset = set(by_port)
    peers: dict[str, dict[str, Any]] = {
        n: {
            "exceptions": [],
            "downloaded": [],
            "csj": {},
            "jump_results": {},
            "gdd_disconnected": 0,
        }
        for n in ports
    }
    facts: dict[str, Any] = {
        "peers": peers,
        "gsm": [],
        "gdd_disconnected": [],
        "loe_debug": 0,
        "loe_enabled": 0,
        "loe_disabled": 0,
        "loe_last": None,
        "option_lines": {"csj": 0, "gdd": 0, "lop": 0},
        "dbf_rotations": 0,
        "tip": None,
        "namespaces": {},
        "lines": 0,
    }

    def rel(at: Any) -> float | None:
        e = _epoch(at)
        return None if e is None or t0_wall is None else round(e - t0_wall, 3)

    for line in text.splitlines():
        i = line.find("{")
        if i < 0:
            continue
        try:
            obj = json.loads(line[i:])
        except ValueError:
            continue
        if not isinstance(obj, dict) or "ns" not in obj:
            continue
        facts["lines"] += 1
        ns = str(obj.get("ns"))
        facts["namespaces"][ns] = facts["namespaces"].get(ns, 0) + 1
        data = obj.get("data") if isinstance(obj.get("data"), dict) else {}
        raw = line[i:]
        who = [by_port[p] for p in sorted(_ports_of(raw, pset))]
        rt = rel(obj.get("at"))
        if ns.startswith("Consensus.GSM."):
            facts["gsm"].append({"rt": rt, "event": ns.rsplit(".", 1)[1]})
        elif ns == "ChainDB.AddBlockEvent.ChainSelectionLoEDebug":
            facts["loe_debug"] += 1
            frag = data.get("loeFrag")
            facts["loe_last"] = frag
            if frag == LOE_DISABLED:
                facts["loe_disabled"] += 1
            elif isinstance(frag, dict):
                facts["loe_enabled"] += 1
        elif ns.startswith("Consensus.DevotedBlockFetch."):
            facts["dbf_rotations"] += 1
        elif ns.startswith("ChainDB.AddBlockEvent.") and ns.rsplit(".", 1)[1] in (
            "AddedToCurrentChain",
            "SwitchedToAFork",
        ):
            if data.get("newtip") is not None:
                facts["tip"] = str(data.get("newtip"))
        if ns.startswith(CSJ_ONLY_NS):
            facts["option_lines"]["csj"] += 1
        if ns.startswith("Consensus.GDD."):
            facts["option_lines"]["gdd"] += 1
        if _EMPTY_BUCKET.search(raw):
            facts["option_lines"]["lop"] += 1
        if ns.startswith("Consensus.GDD.") and data.get("kind") == "TraceGDDDisconnected":
            facts["gdd_disconnected"].append({"rt": rt, "peers": who})
            for n in who:
                peers[n]["gdd_disconnected"] += 1
        for n in who:
            pr = peers[n]
            if ns == "ChainSync.Client.DownloadedHeader":
                pr["downloaded"].append([data.get("slot"), data.get("block")])
            elif ns == "ChainSync.Client.JumpResult":
                r = str(data.get("result"))
                pr["jump_results"][r] = pr["jump_results"].get(r, 0) + 1
            elif ns.startswith("Consensus.CSJ."):
                k = ns.rsplit(".", 1)[1]
                pr["csj"][k] = pr["csj"].get(k, 0) + 1
            for m in _EXC.finditer(raw):
                proto = (
                    limit_failure(raw[m.start() :]) if m.group(1).startswith("Exceeded") else None
                )
                pr["exceptions"].append(
                    {"rt": rt, "ns": ns, "name": m.group(1),
                     "protocol": proto[0] if proto else None,
                     "agency": proto[1] if proto else None,
                     "state": proto[2] if proto else None, "text": raw[:400]}
                )  # fmt: skip
                break
    return facts


# ---------------------------------------------------------------------------
# The judge
# ---------------------------------------------------------------------------

_RANK = {"pass": 0, "void": 1, "fail": 2}


def _worst(vs: Sequence[str]) -> str:
    return max(vs, key=lambda v: _RANK[v]) if vs else "pass"


def _label(e: dict[str, Any]) -> str:
    """An exception as a reason: its name, and for a protocol limit where it hit."""
    if e.get("protocol"):
        return f"{e['name']} ({e['protocol']}) {e.get('agency') or ''} ({e.get('state') or ''})"
    return str(e["name"])


def _matches(x: PeerExpect, e: dict[str, Any]) -> bool:
    """``e`` is one of the expected reasons, in the pinned protocol and state if any."""
    if e["name"] not in x.reasons:
        return False
    if e["name"].startswith("Exceeded"):
        if x.protocol is not None and e.get("protocol") != x.protocol:
            return False
        if x.state is not None and e.get("state") != x.state:
            return False
    return True


def first_drop_exceptions(
    seen: dict[str, Any], excs: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The exceptions the victim traced for a peer that end its first dropped
    connection: no later than :data:`DROP_SLACK_S` after the close the server
    saw, and before the peer's next connection opened (a reconnection's own
    drop is not the first one's reason).
    """
    drops = seen.get("disconnects") or []
    if not drops or drops[0].get("rt") is None:
        return []
    first = drops[0]
    hi = float(first["rt"]) + DROP_SLACK_S
    later = [
        c["rt"]
        for c in seen.get("connects") or []
        if c.get("rt") is not None and c.get("conn", 0) > first.get("conn", 0)
    ]
    if later:
        hi = min(hi, min(later))
    return [e for e in excs if e.get("rt") is not None and e["rt"] <= hi]


def judge_peer(spec: PeerSpec, seen: dict[str, Any], facts: dict[str, Any]) -> dict[str, Any]:
    """A peer's verdict: ``pass``/``fail``/``void`` and why.

    An expected reason counts only if it ends the peer's first drop
    (:func:`first_drop_exceptions`), and a protocol limit only in the
    protocol and state the scenario pins (:class:`PeerExpect`). An adversary
    the victim shook hands with but never asked for headers was not tested:
    ``void``.
    """
    drops = seen.get("disconnects") or []
    excs = facts.get("exceptions") or []
    names = sorted({e["name"] for e in excs})
    where = sorted({e["ns"] for e in excs})
    firsts = first_drop_exceptions(seen, excs)
    first_labels = sorted({_label(e) for e in firsts})
    counts = seen.get("counts") or {}
    synced = int(counts.get("find_intersect", 0)) + int(counts.get("request_next", 0))
    out: dict[str, Any] = {
        "role": spec.role,
        "expect": {
            "disconnect": spec.expect.disconnect,
            "reasons": list(spec.expect.reasons),
            "by_s": spec.expect.by_s,
            "protocol": spec.expect.protocol,
            "state": spec.expect.state,
        },
        "observed": {
            "connections": seen.get("connections", 0),
            "handshakes": seen.get("handshakes", 0),
            "chain_sync_requests": synced,
            "disconnects": len(drops),
            "first_disconnect_rt": drops[0].get("rt") if drops else None,
            "first_drop_reasons": first_labels,
            "first_drop_exception_rt": min((e["rt"] for e in firsts), default=None),
            "reasons": names,
            "reason_namespaces": where,
            "gdd_disconnected": facts.get("gdd_disconnected", 0),
            "headers_sent": seen.get("headers_sent"),
            "blocks_fetched": seen.get("blocks_fetched"),
            "counts": seen.get("counts"),
        },
    }
    if not seen.get("handshakes"):
        out.update(verdict="void", reason="the victim never completed a handshake with this peer")
        return out
    if spec.role == "adversary" and not synced:
        out.update(
            verdict="void",
            reason="the victim shook hands but never sent it a chain-sync request: not tested",
        )
        return out
    x = spec.expect
    if not x.disconnect:
        if drops:
            out.update(
                verdict="fail",
                reason=f"the victim dropped it at {drops[0].get('rt')} s"
                + (f" ({', '.join(first_labels)})" if first_labels else ""),
            )
        else:
            out.update(verdict="pass", reason="kept for the whole run")
        return out
    if not drops:
        out.update(verdict="fail", reason="never dropped")
        return out
    first = drops[0].get("rt")
    if x.by_s is not None and first is not None and first > x.by_s:
        out.update(verdict="fail", reason=f"dropped at {first} s, after by_s {x.by_s:g} s")
        return out
    hit = [e for e in firsts if _matches(x, e)]
    want = " / ".join(x.reasons)
    if x.protocol or x.state:
        want += f" in {x.protocol or '*'} {x.state or '*'}"
    if x.reasons and hit:
        out.update(
            verdict="pass",
            reason=f"dropped at {first} s over {_label(hit[0])} ({hit[0]['ns']})",
        )
    elif x.reasons and firsts:
        out.update(
            verdict="fail",
            reason=f"dropped at {first} s over {', '.join(first_labels)}, not {want}",
        )
    elif x.reasons:
        later = sorted({_label(e) for e in excs} - set(first_labels))
        out.update(
            verdict="void",
            reason=f"dropped at {first} s, but no {want} in its trace lines for that drop"
            + (f" (later drops: {', '.join(later)})" if later else "")
            + " (where 11.2.4 traces it is to be measured)",
        )
    else:
        out.update(verdict="pass", reason=f"dropped at {first} s")
    return out


def gsm_state_at(gsm: list[dict[str, Any]], t: float) -> str | None:
    """The GSM's state at run time ``t``: the last transition at or before it."""
    state = None
    for e in gsm:
        if e.get("rt") is not None and e["rt"] > t:
            break
        state = GSM_STATES.get(e["event"], state)
    return state


def judge_genesis(
    sc: Scenario, facts: dict[str, Any], peers: dict[str, dict[str, Any]]
) -> tuple[list[str], dict[str, Any]]:
    """Whether the run tested Genesis at all: ``(void reasons, record)``.

    * The GSM must be where each adversary's mechanism runs
      (:data:`ACTIVE_STATES`; Syncing, or PreSyncing too for the historicity
      check) at that adversary's drop (its first-drop exception, else the
      close; never dropped: ``by_s``, else ``judge_by_s``, else
      ``min_end_s``); with no adversary, it must reach Syncing.
    * The GSM must not be CaughtUp before ``judge_by_s``: CaughtUp switches
      the LoE, GDD, LoP and CSJ off (Node/GSM.hs:377-405).
    * With ``EnableLoEAndGDD`` on, a ``ChainSelectionLoEDebug`` line must
      render an LoE fragment: a victim in PraosMode (or with the option
      ignored) renders :data:`LOE_DISABLED` (ChainDB.hs:795-808,
      ChainSel.hs:733).
    """
    gsm = facts.get("gsm") or []
    voids: list[str] = []
    syncing = [e["rt"] for e in gsm if e["event"] == "PreSyncingToSyncing"]
    rec: dict[str, Any] = {
        "first_syncing_rt": syncing[0] if syncing else None,
        "caught_up_rts": [e["rt"] for e in gsm if GSM_STATES.get(e["event"]) == "CaughtUp"],
        "loe_enabled_lines": facts.get("loe_enabled", 0),
        "loe_disabled_lines": facts.get("loe_disabled", 0),
        "at_drop": {},
    }
    advs = [p for p in sc.peers if p.role == "adversary" and p.expect.disconnect]
    for p in advs:
        obs = peers[p.name]["observed"]
        t = obs.get("first_drop_exception_rt")
        if t is None:
            t = obs.get("first_disconnect_rt")
        if t is None:
            t = p.expect.by_s or sc.judge_by_s or sc.min_end_s
        reasons = p.expect.reasons or ("",)
        active = set.intersection(*(set(ACTIVE_STATES.get(r, ("Syncing",))) for r in reasons))
        state = gsm_state_at(gsm, float(t))
        rec["at_drop"][p.name] = {"rt": t, "gsm": state, "needs": sorted(active)}
        if state not in active:
            voids.append(
                f"{p.name}: the GSM was {state or 'not traced'} at {t} s, not "
                f"{' or '.join(sorted(active))}: Genesis was not judging it"
            )
    if not advs:
        by = sc.judge_by_s or sc.min_end_s
        if not syncing or (syncing[0] is not None and syncing[0] > by):
            voids.append(f"the GSM did not reach Syncing by {by:g} s")
    early = [t for t in rec["caught_up_rts"] if t is None or t < sc.judge_by_s]
    if early:
        voids.append(
            f"the GSM went CaughtUp at {early[0]} s, before judge_by_s {sc.judge_by_s:g} s "
            "(GSM.hs:377-405: LoE, GDD, LoP and CSJ off)"
        )
    if sc.genesis.get("EnableLoEAndGDD", True) and not facts.get("loe_enabled"):
        voids.append(
            "no ChainSelectionLoEDebug line renders an LoE fragment "
            f"({facts.get('loe_disabled', 0)} say {LOE_DISABLED!r}): the victim was not in "
            "GenesisMode with the LoE on"
        )
    return voids, rec


def judge_options(sc: Scenario, facts: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
    """Whether the log contradicts the scenario's ``LowLevelGenesisOptions``:
    ``(void reasons, record)``. The record says, per option, what was set and
    what evidence the log holds (open question Q7: whether the envelope's
    ``Configuration.Consensus.LowLevelGenesisOptions`` is honoured).
    """
    lines = facts.get("option_lines") or {}
    g = sc.genesis
    csj_on = bool(g.get("EnableCSJ", True))
    loe_on = bool(g.get("EnableLoEAndGDD", True))
    lop_on = bool(g.get("EnableLoP", True))
    rec: dict[str, Any] = {
        "configured": dict(g),
        "EnableCSJ": {"on": csj_on, "csj_only_lines": lines.get("csj", 0)},
        "EnableLoEAndGDD": {
            "on": loe_on,
            "gdd_lines": lines.get("gdd", 0),
            "loe_enabled_lines": facts.get("loe_enabled", 0),
            "loe_disabled_lines": facts.get("loe_disabled", 0),
        },
        "EnableLoP": {
            "on": lop_on,
            "empty_bucket_lines": lines.get("lop", 0),
            "note": "no LoP-only trace but EmptyBucket: GaveLoPToken is traced either way "
            "(ChainSync/Client.hs:1986-1994)",
        },
    }
    voids: list[str] = []
    if not csj_on and lines.get("csj"):
        voids.append(f"EnableCSJ = false, but {lines['csj']} CSJ-only trace lines: not honoured")
    if not loe_on and (lines.get("gdd") or facts.get("loe_enabled")):
        voids.append(
            f"EnableLoEAndGDD = false, but {lines.get('gdd', 0)} Consensus.GDD lines and "
            f"{facts.get('loe_enabled', 0)} LoE fragments: not honoured"
        )
    if not lop_on and lines.get("lop"):
        voids.append(f"EnableLoP = false, but {lines['lop']} EmptyBucket lines: not honoured")
    for k, v in rec.items():
        if isinstance(v, dict) and "on" in v:
            v["contradicted"] = any(r.startswith(k) for r in voids)
    return voids, rec


def judge_csj(sc: Scenario, facts: dict[str, Any], tip_slot: int | None) -> dict[str, Any]:
    """The CSJ checks (CSJ.hs:166-208): a dynamo, accepted jumps, and honest
    headers downloaded at most once each outside the last ``jumpSize`` slots
    of the honest chain (the bound of CSJ.hs:187-190; ``tip_slot`` is the
    honest trunk's tip, ``btTrunk``, CSJ.hs:226-232, not any fork's).

    ``per_peer`` is a stricter diagnostic, recorded and not judged: each
    honest peer's downloads of those headers and how many of them another
    honest peer also sent.
    """
    peers = facts["peers"]
    honest = [p.name for p in sc.peers if p.role == "honest"]
    # Counted once per trace line: a line names every peer it mentions (a
    # NoLongerDynamo also names its newDynamo), so a sum over peers would
    # count it twice.
    ns_count = facts.get("namespaces") or {}
    csj = {k: int(ns_count.get(f"Consensus.CSJ.{k}", 0)) for k in
           ("InitializedAsDynamo", "SentJumpInstruction", "BecomingObjector", "NoLongerDynamo")}  # fmt: skip
    accepted = sum(peers[n]["jump_results"].get("AcceptedJump", 0) for n in peers)
    js = sc.jump_size
    events: list[Any] = []
    mine: dict[str, list[Any]] = {}
    for n in honest:
        mine[n] = []
        for slot, h in peers[n]["downloaded"]:
            newer = tip_slot is not None and isinstance(slot, int) and slot + js >= tip_slot + 1
            if not newer:  # isNewerThanJumpSizeFromTip, CSJ.hs:226-232
                events.append(h)
                mine[n].append(h)
    distinct = len(set(events))
    per_peer = {
        n: {
            "downloads": len(hs),
            "distinct": len(set(hs)),
            "also_from_another": len(set(hs) & {h for m in honest if m != n for h in mine[m]}),
        }
        for n, hs in mine.items()
    }
    checks: dict[str, bool] = {}
    if sc.csj.get("dynamo"):
        checks["dynamo"] = csj["InitializedAsDynamo"] >= 1
    if sc.csj.get("jumps"):
        checks["jumps"] = csj["SentJumpInstruction"] >= 1 or accepted >= 1
    if sc.csj.get("headers_once"):
        checks["headers_once"] = len(events) <= distinct + js
    seen_any = sum(csj.values()) + accepted > 0 or any(peers[n]["downloaded"] for n in peers)
    verdict = "void" if not seen_any else ("pass" if all(checks.values()) else "fail")
    return {
        "verdict": verdict,
        "reason": (
            "no CSJ or DownloadedHeader line in the log (Consensus.CSJ and ChainSync.Client at Debug?)"
            if not seen_any
            else ", ".join(f"{k} {'ok' if v else 'FAILED'}" for k, v in checks.items())
        ),
        "events": csj,
        "accepted_jumps": accepted,
        "downloads": len(events),
        "distinct": distinct,
        "jump_size": js,
        "tip_slot": tip_slot,
        "checks": checks,
        "per_peer": per_peer,
    }


def judge_run(sc: Scenario, d: Path) -> dict[str, Any]:
    """Judge a run directory (``run.json``, ``victim.log``, ``peers/*.events.jsonl``);
    writes and returns ``result.json``.

    ``void`` (exit 2) whenever the run did not test its claim, whatever the
    peers' verdicts: a failed preflight, the victim exiting before the run
    stopped it, no trace, Genesis not judging (:func:`judge_genesis`), or a
    contradicted option (:func:`judge_options`). Otherwise the worst of the
    peers' and checks' verdicts.
    """
    run = json.loads((d / "run.json").read_text())
    if run.get("void"):
        result = _result(sc, run, {}, "void", run["void"])
        (d / "result.json").write_text(json.dumps(result, indent=1, sort_keys=True) + "\n")
        return result
    ports = {k: int(v) for k, v in run["ports"].items()}
    log = d / "victim.log"
    text = log.read_text(errors="replace") if log.is_file() else ""
    facts = parse_trace(text, ports, run.get("t0_wall"))
    seen = run.get("peers") or {}
    peers = {p.name: judge_peer(p, seen.get(p.name, {}), facts["peers"][p.name]) for p in sc.peers}
    verdicts = [r["verdict"] for r in peers.values()]
    reasons = [f"{n}: {r['reason']}" for n, r in peers.items() if r["verdict"] != "pass"]
    checks: dict[str, Any] = {}
    want = run.get("expect_tip")
    tip = (run.get("tip") or {}).get("hash") or facts["tip"]
    if want:
        ok = bool(tip) and want["hash"] in str(tip)  # a hash, or "hash@slot"
        checks["tip"] = {
            "verdict": "pass" if ok else "fail",
            "want": want,
            "got": tip,
        }
        verdicts.append(checks["tip"]["verdict"])
        if not ok:
            reasons.append(f"tip {str(tip)[:24]} is not #{want['block_no']} {want['hash'][:16]}")
    if sc.csj:
        checks["csj"] = judge_csj(sc, facts, run.get("tip_slot"))
        verdicts.append(checks["csj"]["verdict"])
        if checks["csj"]["verdict"] != "pass":
            reasons.append(f"csj: {checks['csj']['reason']}")
    voids: list[str] = []
    if run.get("victim_exit") is not None:
        voids.append(f"the victim exited ({run['victim_exit']}) before the run stopped it")
    if not facts["lines"]:
        voids.append("no machine-format trace line in victim.log")
    gvoid, genesis = judge_genesis(sc, facts, peers)
    ovoid, options = judge_options(sc, facts)
    if facts["lines"]:
        voids += gvoid + ovoid
    verdict = "void" if voids else _worst(verdicts)
    if voids:
        reasons = [f"not tested: {v}" for v in voids] + reasons
    observed = {
        "peers": peers,
        "checks": checks,
        "genesis": genesis,
        "options": options,
        "gsm": facts["gsm"],
        "gdd_disconnected": facts["gdd_disconnected"],
        "loe_debug_lines": facts["loe_debug"],
        "loe_last": facts["loe_last"],
        "dbf_rotations": facts["dbf_rotations"],
        "tip": tip,
        "trace_lines": facts["lines"],
        "namespaces": facts["namespaces"],
    }
    result = _result(
        sc, run, observed, verdict, "; ".join(reasons) or "every peer and check passed"
    )
    (d / "result.json").write_text(json.dumps(result, indent=1, sort_keys=True) + "\n")
    return result


def _result(
    sc: Scenario, run: dict[str, Any], observed: dict[str, Any], verdict: str, reason: str
) -> dict[str, Any]:
    return {
        "scenario": sc.name,
        "module": sc.module,
        "findings": list(sc.findings),
        "what": sc.what,
        "haskell": sc.haskell,
        "victim": "haskell",
        "genesis": sc.genesis,
        "expect": {
            "tip": sc.expect_tip or None,
            "csj": sc.csj or None,
            "peers": {
                p.name: {
                    "role": p.role,
                    "disconnect": p.expect.disconnect,
                    "reasons": list(p.expect.reasons),
                    "by_s": p.expect.by_s,
                    "protocol": p.expect.protocol,
                    "state": p.expect.state,
                }
                for p in sc.peers
            },
        },  # fmt: skip
        "run": {
            k: run.get(k) for k in ("ports", "victim_port", "t0_wall", "start", "end", "notes")
        },
        "observed": observed,
        "verdict": verdict,
        "reason": reason,
    }


# ---------------------------------------------------------------------------
# A run: the peers and a fresh Haskell victim
# ---------------------------------------------------------------------------


@dataclass
class ScenarioRunConfig:
    """Where the chains and the victim's programs are, and the ports.

    The peers listen on ``base_port``, ``base_port + 1``, ...; the victim on
    ``base_port + len(peers)``.
    """

    chains_dir: Path
    node: str = "cardano-node"
    cli: str = "cardano-cli"
    host: str = "127.0.0.1"
    base_port: int = 3101
    poll_s: float = 1.0
    env_chain: str | None = None
    gate_onsets: bool = True


async def run_scenario(sc: Scenario, out: Path, rc: ScenarioRunConfig) -> dict[str, Any]:
    """Serve ``sc`` to a fresh Haskell victim; write ``out/<name>/{run,result}.json``."""
    d = out / sc.name
    d.mkdir(parents=True, exist_ok=True)
    start = I._utc()
    chains = Chains.load(rc.chains_dir)
    tls = sc.resolve(chains)
    ports = {p.name: rc.base_port + i for i, p in enumerate(sc.peers)}
    vport = rc.base_port + len(sc.peers)
    run: dict[str, Any] = {"ports": ports, "victim_port": vport, "start": start}
    want = sc.tip_block(chains) if sc.expect_tip else None
    if want is not None:
        run["expect_tip"] = {"hash": want.hash.hex(), "slot": want.slot, "block_no": want.block_no}
    if sc.csj:
        run["tip_slot"] = csj_tip_slot(sc, chains)
    void, notes = preflight(sc, chains, tls, time.time())
    run["notes"] = notes
    if void is not None:
        run.update(void=void, end=I._utc())
        (d / "run.json").write_text(json.dumps(run, indent=1, sort_keys=True) + "\n")
        return judge_run(sc, d)
    clock = RunClock()
    pdir = d / "peers"
    pdir.mkdir(exist_ok=True)
    peers, tasks = await serve_peers(sc, chains, tls, clock, pdir, rc.host, ports, rc.gate_onsets)
    env = chains.root / (rc.env_chain or sc.peers[0].chain) / "env"  # type: ignore[operator]
    vdir = d / "victim"
    vdir.mkdir(exist_ok=True)
    (vdir / "config.json").write_text(
        json.dumps(I.victim_config(env, genesis=sc.genesis), indent=1)
    )
    (vdir / "topology.json").write_text(
        json.dumps(I.victim_topology(list(ports.values())), indent=1)
    )
    socket = vdir / "node.socket"
    if len(str(socket)) > 100:  # a Unix socket path is at most 104-108 bytes
        socket = Path(tempfile.mkdtemp(prefix="scn-")) / "node.socket"
    log_path = d / "victim.log"
    with log_path.open("wb") as log:
        proc = await asyncio.create_subprocess_exec(
            *I.victim_argv(rc.node, vdir, socket, "127.0.0.1", vport),
            stdout=log,
            stderr=asyncio.subprocess.STDOUT,
        )
    launched = time.monotonic()
    if sc.clock == "start":
        clock.start()
    tip: dict[str, Any] | None = None
    try:
        while True:
            await asyncio.sleep(rc.poll_s)
            if proc.returncode is not None:
                break
            now = clock.now()
            if now is None and time.monotonic() - launched > sc.boot_timeout_s:
                run["void"] = f"no handshake within {sc.boot_timeout_s:g} s of the victim's start"
                break
            if now is not None and now >= sc.min_end_s:
                break
        tip = await I._tip(rc.cli, socket, chains.network_magic)
        for p in peers.values():
            p.stopping = True  # stopping the victim closes its connections too
    finally:
        alive = proc.returncode is None
        if alive:
            proc.send_signal(signal.SIGINT)
            try:
                await asyncio.wait_for(proc.wait(), 20)
            except TimeoutError:
                proc.kill()
                await proc.wait()
        for t in tasks:
            t.cancel()
        for t in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        for p in peers.values():
            p.events.close()
    run.update(
        t0_wall=clock.t0_wall,
        tip=tip,
        victim_exit=None if alive else proc.returncode,
        peers={n: p.summary() for n, p in peers.items()},
        end=I._utc(),
    )
    (d / "run.json").write_text(json.dumps(run, indent=1, sort_keys=True) + "\n")
    return judge_run(sc, d)


def csj_tip_slot(sc: Scenario, chains: Chains) -> int:
    """The slot CSJ's bound counts back from: the honest trunk's tip
    (``AF.headSlot $ btTrunk``, CSJ.hs:226-232). The expected tip's slot when
    the scenario names one, else the tip of the first honest peer's chain;
    never a fork's, which may end later.
    """
    if sc.expect_tip:
        want = sc.tip_block(chains)
        if want is not None:
            return want.slot
    honest = next(p for p in sc.peers if p.role == "honest")
    return chains.chain(honest.chain).blocks[-1].slot


def plan(sc: Scenario, chains: Chains) -> dict[str, Any]:
    """A scenario resolved on chains, for ``check-scenario``: every peer's steps."""
    tls = sc.resolve(chains)
    void, notes = preflight(sc, chains, tls, time.time())
    return {
        "scenario": sc.name,
        "stability_window": chains.stability_window,
        "k": chains.k,
        "f": chains.f,
        "void": void,
        "notes": notes,
        "peers": {n: [{"t": round(t, 3), **st.names()} for t, st in tl] for n, tl in tls.items()},
    }


def _tool_error(exc: BaseException) -> str:
    return f"tool error: {type(exc).__name__}: {exc}"


def _write_void(d: Path, name: str, error: str, tb: str, *, run_json: bool) -> dict[str, Any]:
    """A tool error's records: ``result.json`` (verdict ``void``) and, for a
    run, ``run.json`` (kept and annotated if the run wrote one).
    """
    d.mkdir(parents=True, exist_ok=True)
    if run_json:
        rp = d / "run.json"
        run: dict[str, Any] = {}
        with contextlib.suppress(Exception):
            run = json.loads(rp.read_text())
        run.update(tool_error=error, traceback=tb)
        run.setdefault("void", error)
        rp.write_text(json.dumps(run, indent=1, sort_keys=True) + "\n")
    result = {"scenario": name, "verdict": "void", "reason": error, "traceback": tb}
    (d / "result.json").write_text(json.dumps(result, indent=1, sort_keys=True) + "\n")
    return result


def main_run(a: Any) -> int:
    """``injector run-scenario``: exit 0 pass, 1 fail, 2 void. A tool error
    (a scenario or chain that does not load, a crash of this program) is
    ``void`` with the error in ``run.json`` and ``result.json``: it says
    nothing about the victim.
    """
    name = Path(a.scenario).stem
    try:
        sc = Scenario.load(a.scenario)
        name = sc.name
        rc = ScenarioRunConfig(chains_dir=a.chains.resolve(), node=a.node or "cardano-node",
                               cli=a.cli or "cardano-cli", base_port=a.port)  # fmt: skip
        res = asyncio.run(run_scenario(sc, a.out, rc))
    except Exception as exc:
        import traceback

        res = _write_void(a.out / name, name, _tool_error(exc), traceback.format_exc(),
                          run_json=True)  # fmt: skip
    print(f"{name}: {res['verdict']}: {res['reason']}", flush=True)
    return {"pass": 0, "fail": 1, "void": 2}[res["verdict"]]


def main_judge(a: Any) -> int:
    """``injector judge-scenario``: re-judge a saved run directory (a tool
    error is ``void``, written to its ``result.json``; ``run.json`` is left alone).
    """
    name = Path(a.scenario).stem
    try:
        sc = Scenario.load(a.scenario)
        name = sc.name
        res = judge_run(sc, a.run)
    except Exception as exc:
        import traceback

        res = _write_void(a.run, name, _tool_error(exc), traceback.format_exc(), run_json=False)
    print(f"{name}: {res['verdict']}: {res['reason']}", flush=True)
    return {"pass": 0, "fail": 1, "void": 2}[res["verdict"]]


def main_check(a: Any) -> int:
    """``injector check-scenario``: load, resolve on chains and print the plan."""
    sc = Scenario.load(a.scenario)
    if a.chains is None:
        print(f"{sc.name}: {len(sc.peers)} peers, loads")
        return 0
    doc = plan(sc, Chains.load(a.chains))
    print(json.dumps(doc, indent=1))
    return 2 if doc["void"] else 0


__all__ = [
    "CAN_AWAIT_S",
    "Chains",
    "ManualClock",
    "NodeState",
    "PeerSpec",
    "RunClock",
    "Scenario",
    "ScheduledPeer",
    "judge_run",
    "parse_trace",
    "preflight",
    "request_next",
    "run_scenario",
    "servable",
    "timeline",
]
