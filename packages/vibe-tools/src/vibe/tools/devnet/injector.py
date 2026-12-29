"""The crafted-header injector: an N2N peer that serves crafted headers and blocks (M7.3.8, M7.3.9b(b)).

A test peer for the devnet (VNODE-645, VNODE-646, VNODE-683; findings CPH-2,
CPH-15, BHFC-M3). It answers a victim node's outbound N2N connection as the
responder and serves one *case*: the first blocks of the M7.0.11c re-signing
chain (``tests/conformance/vectors/block/devnet-resign-chain``), then the
case's crafted blocks. Each crafted block is re-signed with the chain's own
throwaway pool keys (:mod:`vibe.tools.conformance.injector_cases` builds and
freezes them), so its KES and VRF signatures hold and only the field under
test is wrong. The victim, a Haskell node booted on the chain's genesis with
an empty database, fetches the prefix, then meets the crafted header: it
adopts it (the controls) or disconnects with the error the case is aimed at.

The mini-protocols are the Haskell node's, at the 11.2.4 pins:

* the mux SDU (``encodeSDU``, network-mux/src/Network/Mux/Codec.hs:39-53):
  a 32-bit timestamp, the mini-protocol number with the responder bit
  ``0x8000``, a 16-bit length;
* handshake (``codecHandshake``,
  ouroboros-network/framework/lib/Ouroboros/Network/Protocol/Handshake/Codec.hs:108-150):
  ``MsgAcceptVersion [1, v, data]`` with N2N version data
  ``[magic, initiatorOnly, peerSharing, query]`` (``nodeToNodeCodecCBORTerm``,
  cardano-diffusion/api/lib/Cardano/Network/NodeToNode/Version.hs:171-188;
  ``perasSupport`` appended from V_16). The injector says initiator-only, so
  the victim runs only its initiator side on the connection;
* chain-sync server (``codecChainSync``,
  ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/ChainSync/Codec.hs):
  after ``MsgIntersectFound`` the first ``MsgRequestNext`` is answered with
  ``MsgRollBackward`` to the intersection, as the consensus server's
  follower does (``chainSyncServerForFollower``,
  ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Server.hs:98-157);
  a header goes out as the HFC's ``[era, tag24(header)]``
  (``encodeNodeToNode`` of ``SerialisedHeader``,
  ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Serialisation/SerialiseNodeToNode.hs:143-148);
* block-fetch server (``codecBlockFetch``,
  ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/BlockFetch/Codec.hs):
  ``MsgBlock [4, tag24(disk block)]`` (``Serialised``, SerialiseNodeToNode.hs:136-141),
  ``MsgNoBlocks`` for a range it does not hold (``blockFetchServer``,
  ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/BlockFetch/Server.hs:72-130);
* keep-alive (``codecKeepAlive_v2``, KeepAlive/Codec.hs): the cookie echoed;
* tx-submission (``codecTxSubmission2``, TxSubmission2/Codec.hs): ``MsgInit``
  is read and nothing is requested.

**The reveal gate.** A case's first invalid block is held back (``MsgAwaitReply``)
until the victim has fetched the block before it, plus ``reveal_delay``
seconds, so the victim's tip is exactly that block when it meets the
crafted one, and a rejection leaves it there.

**A case run** (:func:`run_case`, ``run``): the injector on the container's
loopback, a fresh ``cardano-node run`` on the chain's genesis (empty
database, the injector its only local root), the victim's log watched for
the case's error constructor and its tip polled with ``cardano-cli query
tip``. The case passes when the victim's tip is the expected block (the last
one for a control, the block before the invalid one for a mutant) and the
log names the expected constructor and no other rejection. A victim that
never connects, or exits, makes the case void.

**The battery step** (``infra/devnet/scripts/battery_steps/injector.sh``,
infra/devnet/README.md "Crafted-header injector"): every case in one
one-off container, then :func:`judge` writes ``summary.json`` and
``marks.json`` into ``$DEVNET_LOG_DIR`` and exits 0 pass, 1 fail, 2 void.

Standard library only (Python 3.10 or later): it runs in the toolbox image
(``vibe-devnet-init``: the pinned Haskell image plus python3) and on the
devnet host's own python3 for the judge.

    python3 -m vibe.tools.devnet.injector serve --cases FILE --case NAME [--port P]
    python3 -m vibe.tools.devnet.injector run --cases FILE --out DIR [--only NAME ...]
    python3 -m vibe.tools.devnet.injector judge --out DIR
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import signal
import struct
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# A minimal CBOR codec (RFC 8949): the items the N2N messages use
# ---------------------------------------------------------------------------


class Incomplete(ValueError):
    """The buffer ends inside a CBOR item: wait for more bytes."""


@dataclass(frozen=True)
class Tag:
    """A tagged item (``tag 24`` wraps CBOR-in-CBOR)."""

    tag: int
    value: Any


_BREAK = object()


def _head(major: int, arg: int) -> bytes:
    if arg < 24:
        return bytes([(major << 5) | arg])
    for ai, fmt in ((24, ">B"), (25, ">H"), (26, ">I"), (27, ">Q")):
        if arg < 1 << (8 * struct.calcsize(fmt)):
            return bytes([(major << 5) | ai]) + struct.pack(fmt, arg)
    raise ValueError(f"integer too large for CBOR: {arg}")


def cbor_encode(v: Any) -> bytes:
    """Encode ``v`` canonically: ints, bytes, str, list, dict, bool, None, :class:`Tag`."""
    if v is True:
        return b"\xf5"
    if v is False:
        return b"\xf4"
    if v is None:
        return b"\xf6"
    if isinstance(v, int):
        return _head(0, v) if v >= 0 else _head(1, -1 - v)
    if isinstance(v, bytes | bytearray):
        return _head(2, len(v)) + bytes(v)
    if isinstance(v, str):
        b = v.encode()
        return _head(3, len(b)) + b
    if isinstance(v, list | tuple):
        return _head(4, len(v)) + b"".join(cbor_encode(x) for x in v)
    if isinstance(v, dict):
        return _head(5, len(v)) + b"".join(cbor_encode(k) + cbor_encode(x) for k, x in v.items())
    if isinstance(v, Tag):
        return _head(6, v.tag) + cbor_encode(v.value)
    raise TypeError(f"cannot CBOR-encode {type(v).__name__}")


def cbor_decode(buf: bytes, off: int = 0) -> tuple[Any, int]:
    """One item from ``buf[off:]``: ``(value, end offset)``. Raises :class:`Incomplete`."""
    if off >= len(buf):
        raise Incomplete("no bytes")
    ib = buf[off]
    major, ai = ib >> 5, ib & 0x1F
    off += 1
    if major == 7:
        simple = {20: False, 21: True, 22: None, 23: None}
        if ai in simple:
            return simple[ai], off
        if ai == 31:
            return _BREAK, off
        size = {24: 1, 25: 2, 26: 4, 27: 8}.get(ai)
        if size is None:
            return ai, off
        if off + size > len(buf):
            raise Incomplete("float")
        raw = buf[off : off + size]
        val = struct.unpack({2: ">e", 4: ">f", 8: ">d"}[size], raw)[0] if size > 1 else raw[0]
        return val, off + size
    if ai < 24:
        arg = ai
    elif ai in (24, 25, 26, 27):
        size = 1 << (ai - 24)
        if off + size > len(buf):
            raise Incomplete("head")
        arg = int.from_bytes(buf[off : off + size], "big")
        off += size
    elif ai == 31 and major in (2, 3, 4, 5):
        arg = -1
    else:
        raise ValueError(f"unsupported CBOR initial byte {ib:#04x}")
    if major == 0:
        return arg, off
    if major == 1:
        return -1 - arg, off
    if major in (2, 3):
        if arg < 0:  # indefinite string: definite chunks until break
            chunks = []
            while True:
                item, off = cbor_decode(buf, off)
                if item is _BREAK:
                    break
                chunks.append(item)
            joined = b"".join(chunks) if major == 2 else "".join(chunks)
            return joined, off
        if off + arg > len(buf):
            raise Incomplete("string")
        raw = bytes(buf[off : off + arg])
        return (raw if major == 2 else raw.decode()), off + arg
    if major == 4:
        out = []
        while arg < 0 or len(out) < arg:
            item, off = cbor_decode(buf, off)
            if item is _BREAK:
                break
            out.append(item)
        return out, off
    if major == 5:
        m: dict[Any, Any] = {}
        n = 0
        while arg < 0 or n < arg:
            k, off = cbor_decode(buf, off)
            if k is _BREAK:
                break
            m[k], off = cbor_decode(buf, off)
            n += 1
        return m, off
    item, off = cbor_decode(buf, off)
    return Tag(arg, item), off


# ---------------------------------------------------------------------------
# Cases
# ---------------------------------------------------------------------------

#: The N2N mini-protocol numbers: ``chainSyncMiniProtocolNum`` to ``peerSharingMiniProtocolNum``
#: (cardano-diffusion/lib/Cardano/Network/NodeToNode.hs:541-554).
HANDSHAKE, CHAIN_SYNC, BLOCK_FETCH, TX_SUBMISSION, KEEP_ALIVE, PEER_SHARING = 0, 2, 3, 4, 8, 10
#: The N2N versions an 11.2.4 node knows (``NodeToNodeVersion``, Version.hs:84-111).
N2N_VERSIONS = (14, 15, 16)
#: The HFC era index of Conway in ``CardanoEras`` (Byron 0 ... Conway 6).
CONWAY_ERA_INDEX = 6
#: Haskell's N2N SDU payload limit (``sduSize`` of the socket bearer, 12,288 bytes).
SDU_MAX = 12288
_RESPONDER = 0x8000


@dataclass(frozen=True)
class Block:
    """One served block: its disk bytes (``[era, block]``) and the header inside them."""

    raw: bytes
    header_offset: int
    header_size: int
    hash: bytes
    slot: int
    block_no: int
    valid: bool = True

    @property
    def header(self) -> bytes:
        return self.raw[self.header_offset : self.header_offset + self.header_size]

    @property
    def point(self) -> list[Any]:
        """``encodePoint``'s ``[slot, hash]`` (ouroboros-network/api/lib/Ouroboros/Network/Block.hs:408-414)."""
        return [self.slot, self.hash]

    @classmethod
    def of_json(cls, d: dict[str, Any]) -> Block:
        b = cls(
            bytes.fromhex(d["raw"]),
            int(d["header_offset"]),
            int(d["header_size"]),
            bytes.fromhex(d["hash"]),
            int(d["slot"]),
            int(d["block_no"]),
            bool(d.get("valid", True)),
        )
        if hashlib.blake2b(b.header, digest_size=32).digest() != b.hash:
            raise ValueError(f"block {d['hash'][:16]}: the hash is not the header's Blake2b-256")
        return b


@dataclass(frozen=True)
class Case:
    """A served chain: the fixture's first ``prefix`` blocks, then the case's own blocks."""

    name: str
    module: str
    findings: tuple[str, ...]
    what: str
    blocks: tuple[Block, ...]
    verdict: str
    stage: str
    needles: tuple[str, ...]
    haskell: str

    @property
    def first_invalid(self) -> int | None:
        """The index of the first block the victim must reject, if any."""
        for i, b in enumerate(self.blocks):
            if not b.valid:
                return i
        return None

    @property
    def expect_tip(self) -> Block:
        """The victim's tip at the end: the last block, or the one before the first invalid one."""
        i = self.first_invalid
        return self.blocks[-1] if i is None else self.blocks[i - 1]


@dataclass(frozen=True)
class CaseFile:
    """``cases.json``: the network magic, the shared prefix chain and the cases."""

    network_magic: int
    cases: dict[str, Case]

    @classmethod
    def load(cls, path: Path) -> CaseFile:
        doc = json.loads(path.read_text())
        chain = [Block.of_json(b) for b in doc["chain"]]
        cases: dict[str, Case] = {}
        for c in doc["cases"]:
            own = tuple(Block.of_json(b) for b in c["blocks"])
            served = tuple(chain[: int(c["prefix"])]) + own
            exp = c["expect"]
            case = Case(
                c["name"],
                c["module"],
                tuple(c["findings"]),
                c["what"],
                served,
                exp["verdict"],
                exp.get("stage", ""),
                tuple(exp.get("needles", ())),
                c.get("haskell", ""),
            )
            if case.verdict not in ("accept", "reject"):
                raise ValueError(f"{case.name}: verdict {case.verdict!r}")
            if (case.verdict == "reject") != (case.first_invalid is not None):
                raise ValueError(f"{case.name}: a reject case needs an invalid block, and only it")
            if case.first_invalid == 0:
                raise ValueError(f"{case.name}: the first served block cannot be the invalid one")
            cases[case.name] = case
        return cls(int(doc["network_magic"]), cases)

    def rejection_needles(self) -> tuple[str, ...]:
        """Every case's error constructors: none may appear in a control's log."""
        out: list[str] = []
        for c in self.cases.values():
            out.extend(n for n in c.needles if n not in out)
        return tuple(out)


# ---------------------------------------------------------------------------
# The responder
# ---------------------------------------------------------------------------


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Events:
    """``events.jsonl``: one line per thing the injector saw or did."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.items: list[dict[str, Any]] = []
        self._fh = path.open("a") if path is not None else None

    def add(self, kind: str, **kw: Any) -> None:
        ev = {"t": _utc(), "kind": kind, **kw}
        self.items.append(ev)
        if self._fh is not None:
            self._fh.write(json.dumps(ev, sort_keys=True) + "\n")
            self._fh.flush()

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None


class Injector:
    """Serves one :class:`Case` to every connection (a victim reconnects after a punishment).

    ``reveal_delay``: seconds between the victim's fetch of the block before
    the first invalid one and the invalid header going out.
    """

    def __init__(
        self, case: Case, network_magic: int, events: Events, reveal_delay: float = 2.0
    ) -> None:
        self.case = case
        self.magic = network_magic
        self.events = events
        self.reveal_delay = reveal_delay
        self.gate = asyncio.Event()
        self.fetched: set[bytes] = set()
        self.sent_headers: set[bytes] = set()
        self.connections = 0
        self._conn_ids = 0
        self._gate_task: asyncio.Task[None] | None = None
        if case.first_invalid is None:
            self.gate.set()
        self._index = {b.hash: i for i, b in enumerate(case.blocks)}

    # -- chain helpers ------------------------------------------------------

    @property
    def tip(self) -> list[Any]:
        """``encodeTip``: ``[point, blockNo]`` of the served chain's last block (Block.hs:302-313)."""
        last = self.case.blocks[-1]
        return [last.point, last.block_no]

    def _find(self, point: Any) -> int | None:
        """The served index of ``point`` (-1 for Origin), or ``None``."""
        if point == []:
            return -1
        if isinstance(point, list) and len(point) == 2:
            i = self._index.get(bytes(point[1]))
            if i is not None and self.case.blocks[i].slot == point[0]:
                return i
        return None

    def _note_fetch(self, i: int) -> None:
        self.fetched.add(self.case.blocks[i].hash)
        r = self.case.first_invalid
        if r is not None and i == r - 1 and self._gate_task is None and not self.gate.is_set():
            self._gate_task = asyncio.get_running_loop().create_task(self._open_gate())

    async def _open_gate(self) -> None:
        await asyncio.sleep(self.reveal_delay)
        self.events.add("reveal", index=self.case.first_invalid)
        self.gate.set()

    # -- connection ---------------------------------------------------------

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._conn_ids += 1
        conn = _Conn(self, self._conn_ids, reader, writer)
        self.connections += 1
        self.events.add("connect", conn=conn.cid, peer=str(writer.get_extra_info("peername")))
        try:
            await conn.run()
        except (asyncio.IncompleteReadError, ConnectionError) as exc:
            self.events.add("disconnect", conn=conn.cid, reason=type(exc).__name__)
        except Exception as exc:  # a malformed message from the victim: record and drop
            self.events.add("error", conn=conn.cid, reason=f"{type(exc).__name__}: {exc}")
        finally:
            conn.stop()
            with contextlib.suppress(Exception):
                writer.close()


class _Conn:
    def __init__(
        self,
        inj: Injector,
        cid: int,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        self.inj = inj
        self.cid = cid
        self.reader = reader
        self.writer = writer
        self.bufs: dict[int, bytearray] = {}
        self.queues: dict[int, asyncio.Queue[Any]] = {
            CHAIN_SYNC: asyncio.Queue(),
            BLOCK_FETCH: asyncio.Queue(),
        }
        self.tasks: list[asyncio.Task[None]] = []
        self.wlock = asyncio.Lock()
        self.t0 = time.monotonic()

    def stop(self) -> None:
        for t in self.tasks:
            t.cancel()

    async def send(self, proto: int, msg: Any) -> None:
        payload = cbor_encode(msg)
        async with self.wlock:
            for i in range(0, len(payload), SDU_MAX):
                chunk = payload[i : i + SDU_MAX]
                ts = int((time.monotonic() - self.t0) * 1e6) & 0xFFFFFFFF
                self.writer.write(struct.pack(">IHH", ts, proto | _RESPONDER, len(chunk)) + chunk)
            await self.writer.drain()

    async def run(self) -> None:
        """Read until the victim closes; a protocol error in any mini-protocol ends the connection."""
        loop = asyncio.get_running_loop()
        reader = loop.create_task(self._read())
        self.tasks = [
            reader,
            loop.create_task(self._chain_sync()),
            loop.create_task(self._block_fetch()),
        ]
        pending: set[asyncio.Task[None]] = set(self.tasks)
        while reader in pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                exc = t.exception()
                if exc is not None:
                    raise exc

    async def _read(self) -> None:
        while True:
            _ts, num, length = struct.unpack(">IHH", await self.reader.readexactly(8))
            payload = await self.reader.readexactly(length)
            proto = num & 0x7FFF
            buf = self.bufs.setdefault(proto, bytearray())
            buf += payload
            while buf:
                try:
                    msg, end = cbor_decode(bytes(buf))
                except Incomplete:
                    break
                del buf[:end]
                await self._dispatch(proto, msg)

    async def _dispatch(self, proto: int, msg: Any) -> None:
        if proto == HANDSHAKE:
            await self._handshake(msg)
        elif proto in self.queues:
            await self.queues[proto].put(msg)
        elif proto == KEEP_ALIVE:
            if isinstance(msg, list) and msg[:1] == [0]:
                await self.send(KEEP_ALIVE, [1, msg[1]])
        elif proto == TX_SUBMISSION:
            if msg == [6]:
                self.inj.events.add("tx_init", conn=self.cid)
        else:
            self.inj.events.add("ignored", conn=self.cid, proto=proto)

    async def _handshake(self, msg: Any) -> None:
        """``MsgProposeVersions [0, {v: data}]`` -> ``MsgAcceptVersion [1, v, data]`` or ``MsgRefuse``."""
        if not (isinstance(msg, list) and msg and msg[0] == 0 and isinstance(msg[1], dict)):
            raise ValueError(f"not a version proposal: {msg!r}")
        offered = msg[1]
        common = [v for v in offered if v in N2N_VERSIONS]
        if not common:
            # MsgRefuse (VersionMismatch ourVersions): Handshake/Codec.hs:244-250
            await self.send(HANDSHAKE, [2, [0, list(N2N_VERSIONS)]])
            self.inj.events.add("handshake_refused", conn=self.cid, offered=sorted(offered))
            return
        v = max(common)
        theirs = offered[v]
        magic = theirs[0] if isinstance(theirs, list) and theirs else self.inj.magic
        data: list[Any] = [magic, True, 0, False]  # initiator-only, no peer sharing, no query
        if v >= 16:
            data.append(False)  # PerasUnsupported
        await self.send(HANDSHAKE, [1, v, data])
        self.inj.events.add("handshake", conn=self.cid, version=v, magic=magic)

    async def _chain_sync(self) -> None:
        inj = self.inj
        blocks = inj.case.blocks
        q = self.queues[CHAIN_SYNC]
        cursor = -1
        rollback: list[Any] | None = None
        while True:
            msg = await q.get()
            tag = msg[0] if isinstance(msg, list) and msg else None
            if tag == 4:  # MsgFindIntersect points
                found = None
                for p in msg[1]:
                    found = inj._find(p)
                    if found is not None:
                        await self.send(CHAIN_SYNC, [5, p, inj.tip])
                        cursor, rollback = found, p
                        break
                if found is None:
                    await self.send(CHAIN_SYNC, [6, inj.tip])
                inj.events.add("intersect", conn=self.cid, found=found)
            elif tag == 0:  # MsgRequestNext
                if rollback is not None:
                    await self.send(CHAIN_SYNC, [3, rollback, inj.tip])
                    rollback = None
                    continue
                nxt = cursor + 1
                if nxt >= len(blocks):
                    await self.send(CHAIN_SYNC, [1])  # MsgAwaitReply; nothing more is ever served
                    await asyncio.Event().wait()
                if inj.case.first_invalid is not None and nxt >= inj.case.first_invalid:
                    if not inj.gate.is_set():
                        await self.send(CHAIN_SYNC, [1])
                        await inj.gate.wait()
                b = blocks[nxt]
                await self.send(CHAIN_SYNC, [2, [CONWAY_ERA_INDEX, Tag(24, b.header)], inj.tip])
                inj.sent_headers.add(b.hash)
                inj.events.add("roll_forward", conn=self.cid, index=nxt, hash=b.hash.hex())
                cursor = nxt
            elif tag == 7:  # MsgDone
                inj.events.add("chain_sync_done", conn=self.cid)
                return
            else:
                raise ValueError(f"chain-sync: unexpected {msg!r}")

    async def _block_fetch(self) -> None:
        inj = self.inj
        q = self.queues[BLOCK_FETCH]
        while True:
            msg = await q.get()
            tag = msg[0] if isinstance(msg, list) and msg else None
            if tag == 0:  # MsgRequestRange from to
                lo, hi = inj._find(msg[1]), inj._find(msg[2])
                if lo is None or hi is None or lo < 0 or hi < lo:
                    await self.send(BLOCK_FETCH, [3])  # MsgNoBlocks
                    inj.events.add("no_blocks", conn=self.cid)
                    continue
                await self.send(BLOCK_FETCH, [2])  # MsgStartBatch
                for i in range(lo, hi + 1):
                    await self.send(BLOCK_FETCH, [4, Tag(24, inj.case.blocks[i].raw)])
                    inj._note_fetch(i)
                await self.send(BLOCK_FETCH, [5])  # MsgBatchDone
                inj.events.add("fetched", conn=self.cid, lo=lo, hi=hi)
            elif tag == 1:  # MsgClientDone
                return
            else:
                raise ValueError(f"block-fetch: unexpected {msg!r}")


async def serve(
    case: Case,
    magic: int,
    host: str,
    port: int,
    events: Events,
    reveal_delay: float = 2.0,
) -> tuple[Injector, asyncio.AbstractServer]:
    """Start the responder for ``case``; the caller closes the returned server."""
    inj = Injector(case, magic, events, reveal_delay)
    server = await asyncio.start_server(inj.handle, host, port)
    events.add("listen", case=case.name, host=host, port=port)
    return inj, server


# ---------------------------------------------------------------------------
# A case run: the injector and a fresh Haskell victim in one container
# ---------------------------------------------------------------------------

#: Trace severities the victim needs: the chain-sync client's exception, the
#: block-fetch client's, the ChainDB's invalid-block event and the mux exit.
VICTIM_TRACES = {
    "": {"backends": ["Stdout MachineFormat"], "detail": "DDetailed", "severity": "Notice"},
    "ChainSync.Client": {"severity": "Info"},
    "BlockFetch.Client": {"severity": "Info"},
    "ChainDB": {"severity": "Info"},
    "ChainDB.AddBlockEvent.AddBlockValidation": {"severity": "Info"},
    "Net.Mux.Remote": {"severity": "Info"},
    "Net.ConnectionManager.Remote": {"severity": "Info"},
    "Net.PeerSelection": {"severity": "Info"},
}
_GENESIS_KEYS = (
    "AlonzoGenesisFile",
    "ByronGenesisFile",
    "ConwayGenesisFile",
    "ShelleyGenesisFile",
)


def victim_config(env_dir: Path) -> dict[str, Any]:
    """The chain's ``configuration.yaml`` (JSON, config schema v2) with absolute genesis
    paths and :data:`VICTIM_TRACES` (the genesis hashes are kept, so it is the same network).
    """
    cfg = json.loads((env_dir / "configuration.yaml").read_text())
    proto = cfg["Configuration"]["Protocol"]
    for k in _GENESIS_KEYS:
        proto[k] = str(env_dir / proto[k])
    opts = cfg["Configuration"].setdefault("HermodTracing", {}).setdefault("TraceOptions", {})
    opts.update(json.loads(json.dumps(VICTIM_TRACES)))
    return cfg


def victim_topology(port: int) -> dict[str, Any]:
    """One trusted local root, the injector; no public roots, no ledger peers, no bootstrap peers."""
    return {
        "bootstrapPeers": None,
        "localRoots": [
            {
                "accessPoints": [{"address": "127.0.0.1", "port": port}],
                "advertise": False,
                "trustable": True,
                "valency": 1,
            }
        ],
        "publicRoots": [],
        "useLedgerAfterSlot": -1,
    }


def scan_log(text: str, needles: tuple[str, ...]) -> dict[str, int]:
    """How many log lines name each needle (a whole-word match of the constructor)."""
    import re

    out = {}
    for n in needles:
        rx = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(n) + r"(?![A-Za-z0-9_])")
        out[n] = sum(1 for line in text.splitlines() if rx.search(line))
    return out


def decide(
    case: Case,
    tip_hash: str | None,
    seen: dict[str, int],
    connected: bool,
    alive: bool,
) -> tuple[str, str]:
    """The case's verdict from what the run observed: ``(pass|fail|void, reason)``."""
    want = case.expect_tip.hash.hex()
    others = sorted(n for n, k in seen.items() if k and n not in case.needles)
    if not connected:
        return "void", "the victim never completed a handshake with the injector"
    if case.verdict == "accept":
        if others:
            return "fail", f"the victim logged {', '.join(others)} on a block it must accept"
        if tip_hash != want:
            why = "exited" if not alive else "did not reach it"
            return "fail", f"tip {tip_hash} is not the served tip {want} (the victim {why})"
        return "pass", f"adopted the served tip {want[:16]} with no rejection logged"
    hits = [n for n in case.needles if seen.get(n)]
    if not hits:
        return "fail", f"no {' / '.join(case.needles)} in the victim's log"
    if others:
        return "fail", f"logged {', '.join(hits)} but also {', '.join(others)}"
    if tip_hash != want:
        return "fail", f"logged {hits[0]}, but the tip is {tip_hash}, not {want[:16]}"
    return "pass", f"rejected with {hits[0]}; tip stays at {want[:16]}"


async def _tip(cli: str, socket: Path, magic: int) -> dict[str, Any] | None:
    if not socket.exists():
        return None
    proc = await asyncio.create_subprocess_exec(
        cli,
        "query",
        "tip",
        "--testnet-magic",
        str(magic),
        "--socket-path",
        str(socket),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), 15)
    except asyncio.TimeoutError:
        proc.kill()
        return None
    if proc.returncode != 0:
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


@dataclass
class RunConfig:
    """Where the victim's programs and the chain's genesis are, and the time budget."""

    env_dir: Path
    node: str = "cardano-node"
    cli: str = "cardano-cli"
    port: int = 3001
    timeout_s: float = 150.0
    settle_s: float = 3.0
    reveal_delay: float = 2.0
    poll_s: float = 1.0
    extra: dict[str, Any] = field(default_factory=dict)


async def run_case(cf: CaseFile, name: str, out: Path, rc: RunConfig) -> dict[str, Any]:
    """Serve case ``name`` to a fresh Haskell victim; write ``out/<name>/result.json``."""
    case = cf.cases[name]
    d = out / name
    d.mkdir(parents=True, exist_ok=True)
    events = Events(d / "events.jsonl")
    start = _utc()
    t0 = time.monotonic()
    inj, server = await serve(
        case, cf.network_magic, "127.0.0.1", rc.port, events, rc.reveal_delay
    )
    vdir = d / "victim"
    vdir.mkdir(exist_ok=True)
    (vdir / "config.json").write_text(json.dumps(victim_config(rc.env_dir), indent=1))
    (vdir / "topology.json").write_text(json.dumps(victim_topology(rc.port), indent=1))
    socket = vdir / "node.socket"
    log_path = d / "victim.log"
    with log_path.open("wb") as log:
        proc = await asyncio.create_subprocess_exec(
            rc.node,
            "run",
            "--config",
            str(vdir / "config.json"),
            "--topology",
            str(vdir / "topology.json"),
            "--database-path",
            str(vdir / "db"),
            "--socket-path",
            str(socket),
            "--host-addr",
            "127.0.0.1",
            "--port",
            str(rc.port + 1),
            stdout=log,
            stderr=asyncio.subprocess.STDOUT,
        )
    all_needles = cf.rejection_needles()
    tip: dict[str, Any] | None = None
    seen: dict[str, int] = {}
    settled_at: float | None = None
    want = case.expect_tip.hash.hex()
    try:
        while time.monotonic() - t0 < rc.timeout_s:
            await asyncio.sleep(rc.poll_s)
            if proc.returncode is not None:
                break
            tip = await _tip(rc.cli, socket, cf.network_magic) or tip
            seen = scan_log(log_path.read_text(errors="replace"), all_needles)
            at_tip = tip is not None and tip.get("hash") == want
            done = at_tip and (case.verdict == "accept" or any(seen.get(n) for n in case.needles))
            if done and settled_at is None:
                settled_at = time.monotonic()
            if settled_at is not None and time.monotonic() - settled_at >= rc.settle_s:
                break
        tip = await _tip(rc.cli, socket, cf.network_magic) or tip
        seen = scan_log(log_path.read_text(errors="replace"), all_needles)
    finally:
        alive = proc.returncode is None
        if alive:
            proc.send_signal(signal.SIGINT)
            try:
                await asyncio.wait_for(proc.wait(), 20)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
        server.close()
        await server.wait_closed()
    connected = any(e["kind"] == "handshake" for e in events.items)
    tip_hash = tip.get("hash") if tip else None
    verdict, reason = decide(case, tip_hash, seen, connected, alive)
    invalid = [b.hash.hex() for b in case.blocks if not b.valid]
    result = {
        "case": name,
        "module": case.module,
        "findings": list(case.findings),
        "what": case.what,
        "haskell": case.haskell,
        "expect": {
            "verdict": case.verdict,
            "stage": case.stage,
            "needles": list(case.needles),
            "tip": want,
            "tip_block_no": case.expect_tip.block_no,
        },
        "observed": {
            "tip": tip,
            "needles": {k: v for k, v in seen.items() if v},
            "connections": inj.connections,
            "headers_sent": len(inj.sent_headers),
            "invalid_header_sent": any(h in inj.sent_headers for h in map(bytes.fromhex, invalid)),
            "invalid_block_fetched": any(h in inj.fetched for h in map(bytes.fromhex, invalid)),
            "victim_exit": proc.returncode if not alive else None,
        },
        "verdict": verdict,
        "reason": reason,
        "start": start,
        "end": _utc(),
    }
    events.add("verdict", verdict=verdict, reason=reason)
    events.close()
    (d / "result.json").write_text(json.dumps(result, indent=1, sort_keys=True) + "\n")
    return result


# ---------------------------------------------------------------------------
# The judge: summary.json and marks.json for the battery step
# ---------------------------------------------------------------------------

_RANK = {"pass": 0, "void": 1, "fail": 2}


def judge(out: Path, expected: list[str] | None = None) -> tuple[int, dict[str, Any]]:
    """Read every ``out/cases/<case>/result.json``; write ``summary.json`` and ``marks.json``.

    Returns ``(exit code, summary)``: 0 every case passed, 1 any failed, 2
    none failed but some are void (a case listed in ``expected`` with no
    result is void).
    """
    results: dict[str, dict[str, Any]] = {}
    for p in sorted((out / "cases").glob("*/result.json")):
        r = json.loads(p.read_text())
        results[r["case"]] = r
    for name in expected or []:
        results.setdefault(
            name, {"case": name, "verdict": "void", "reason": "no result (the case did not run)"}
        )
    if not results:
        doc = {"verdict": "void", "reason": "no case ran"}
    else:
        worst = max((r["verdict"] for r in results.values()), key=_RANK.__getitem__)
        counts = {k: sum(r["verdict"] == k for r in results.values()) for k in _RANK}
        bad = [f"{n}: {r['reason']}" for n, r in results.items() if r["verdict"] != "pass"]
        doc = {
            "verdict": worst,
            "reason": f"{counts['pass']} pass, {counts['fail']} fail, {counts['void']} void"
            + (f" ({'; '.join(bad)})" if bad else ""),
            "detail": {
                n: {
                    k: r.get(k)
                    for k in ("module", "findings", "verdict", "reason", "expect", "observed")
                }
                for n, r in results.items()
            },
        }
    marks = {
        n: {"start": r.get("start"), "end": r.get("end"), "verdict": r["verdict"]}
        for n, r in results.items()
    }
    (out / "summary.json").write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    (out / "marks.json").write_text(json.dumps(marks, indent=1, sort_keys=True) + "\n")
    return {"pass": 0, "fail": 1, "void": 2}[doc["verdict"]], doc


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m vibe.tools.devnet.injector")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="serve one case until interrupted")
    s.add_argument("--cases", type=Path, required=True)
    s.add_argument("--case", required=True)
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=3001)
    s.add_argument("--events", type=Path)
    r = sub.add_parser("run", help="run cases against fresh Haskell victims")
    r.add_argument("--cases", type=Path, required=True)
    r.add_argument("--env", type=Path, required=True, help="the chain's genesis directory")
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--only", nargs="*", default=[])
    r.add_argument("--timeout", type=float, default=150.0)
    j = sub.add_parser("judge", help="write summary.json and marks.json; exit 0/1/2")
    j.add_argument("--out", type=Path, required=True)
    j.add_argument("--expect", nargs="*", default=[])
    ls = sub.add_parser("list", help="print the case names")
    ls.add_argument("--cases", type=Path, required=True)
    a = ap.parse_args(argv)

    if a.cmd == "list":
        print("\n".join(CaseFile.load(a.cases).cases))
        return 0
    if a.cmd == "judge":
        code, doc = judge(a.out, a.expect)
        print(doc["verdict"], doc["reason"])
        return code
    cf = CaseFile.load(a.cases)
    if a.cmd == "serve":

        async def _serve() -> None:
            ev = Events(a.events)
            _inj, server = await serve(cf.cases[a.case], cf.network_magic, a.host, a.port, ev)
            async with server:
                await server.serve_forever()

        with contextlib.suppress(KeyboardInterrupt):
            asyncio.run(_serve())
        return 0
    names = a.only or list(cf.cases)
    unknown = [n for n in names if n not in cf.cases]
    if unknown:
        print(f"unknown cases: {unknown}", file=sys.stderr)
        return 2
    rc = RunConfig(env_dir=a.env, timeout_s=a.timeout)

    async def _run() -> None:
        for i, n in enumerate(names):
            rc.port = 3001 + 2 * i  # a fresh port pair per case: no TIME_WAIT reuse
            res = await run_case(cf, n, a.out / "cases", rc)
            print(f"{n}: {res['verdict']}: {res['reason']}", flush=True)

    asyncio.run(_run())
    return 0


if __name__ == "__main__":
    sys.exit(main())
