"""The prepared-chain injector: an N2N peer that serves prepared chains to a victim node (M7.3.8, M7.3.8c, M7.3.9b(b), M7.3.13c).

A test peer for the devnet (VNODE-645, VNODE-646, VNODE-683, VNODE-516,
VNODE-570; findings CPH-2, CPH-15, BHFC-M3). It answers a victim node's
outbound N2N connection as the responder and serves one *case*: a pool of
blocks (the first blocks of the M7.0.11c re-signing chain,
``tests/conformance/vectors/block/devnet-resign-chain``, then the case's
crafted blocks) arranged in one or more *phases*. A phase is a whole chain
from genesis (indices into the pool); the injector serves phase 0, and moves
to the next phase once the victim has fetched the phase's last block (or a
time-out passes), rolling the victim back to where the two chains meet. With
one phase this is the M7.3.8 crafted-header injector; with several it
expresses forks (deeper than 1, or deeper than ``k``), a re-served chain,
and with a pool index repeated in a phase a duplicate header. Each crafted
block is re-signed with the chain's own throwaway pool keys
(:mod:`vibe.tools.conformance.injector_cases` builds and freezes them), so its
KES and VRF signatures hold and only the field under test is wrong. A block
may also carry another era's index in its chain-sync envelope (a wrong-era
header) or another era's tag on disk (a wrong-era block).

The victim, booted on the chain's genesis with an empty database and the
injector as its only local root, is a Haskell node (``cardano-node run``) or
vibe-node (``python -m vibe.cardano.node run``): the same case is run against
each in its own container, and :func:`judge` sets vibe's verdict against
Haskell's, the oracle.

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
  ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/ChainSync/Codec.hs;
  cardano-diffusion/protocols/cddl/specs/chain-sync.cddl:11-18):
  after ``MsgIntersectFound`` the first ``MsgRequestNext`` is answered with
  ``MsgRollBackward`` to the intersection, as the consensus server's
  follower does (``chainSyncServerForFollower``,
  ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Server.hs:98-157);
  a phase change is a ``MsgRollBackward`` to the last block the served chains
  share; a header goes out as the HFC's ``[era, tag24(header)]``
  (``encodeNodeToNode`` of ``SerialisedHeader``,
  ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Serialisation/SerialiseNodeToNode.hs:143-148);
* block-fetch server (``codecBlockFetch``,
  ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/BlockFetch/Codec.hs;
  block-fetch.cddl:11-23): ``MsgBlock [4, tag24(disk block)]`` (``Serialised``,
  SerialiseNodeToNode.hs:136-141), ``MsgNoBlocks`` for a range it does not hold
  (``blockFetchServer``,
  ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/BlockFetch/Server.hs:72-130);
* keep-alive (``codecKeepAlive_v2``, KeepAlive/Codec.hs): the cookie echoed;
* tx-submission (``codecTxSubmission2``, TxSubmission2/Codec.hs): ``MsgInit``
  is read and nothing is requested.

**Holds.** A held position of a phase is answered ``MsgAwaitReply`` until the
victim has fetched the block before it, plus ``reveal_delay`` seconds. By
default a phase's first invalid block is held, so the victim's tip is
exactly its parent when it meets the crafted header, and a rejection leaves
it there; a case may hold more (the repeated header of a duplicate).

**A case run** (:func:`run_case`, ``run --victim haskell|vibe``): the injector
on the container's loopback and a fresh victim. Haskell's tip is polled with
``cardano-cli query tip`` and its log scanned for the cases' error
constructors; vibe's tip is the last ``TraceAddBlockEvent`` its ChainDB
tracer logs (``VIBE_TRACE_ADD_BLOCK=1``) and its rejections the
``InvalidBlock``/``IgnoreInvalidBlock`` lines of the same tracer, plus the
warnings with which it drops a peer. Each run gets a *check* against the
case's frozen Haskell expectation (:func:`decide`) and an *outcome*
(:func:`outcome`): ``adopted`` (the served chain's tip, nothing rejected),
``rejected`` (a rejection logged, or another tip kept) or ``stalled`` (no
tip), with the tip and the reasons.

**The battery step** (``infra/devnet/scripts/battery_steps/injector.sh``,
infra/devnet/README.md "Prepared-chain injector"): every case in one one-off
container per victim, then :func:`judge` writes ``summary.json`` and
``marks.json`` into ``$DEVNET_LOG_DIR`` and exits 0 pass, 1 fail, 2 void.
A case passes when Haskell's check passes and vibe's outcome (verdict and tip)
is Haskell's; a vibe ``adopted`` where Haskell ``rejected`` in a case of the
``header`` stage is ``expected-before-C2`` (vibe validates headers on its
live path only after the C2 train), not a failure of the step. A case may
name a ``pending`` module (M7.3.8g): the module whose landing makes Haskell's
rejection a must-pass. Until ``judge --landed`` names it, a vibe adoption of
what Haskell rejects in that case is ``expected-pending`` (with or without
``--after-c2``), also not a failure. Any other disagreement fails, before C2
too. A case may expect a *disconnect* (``expect.disconnect``, M7.3.8h): the
victim must close the injector's connection after the case's trigger header
went out on it, the header on top of the invalid block (the injector counts
those closes, ``observed.drops``, before the run ends; Haskell must also log
the named needle), and never over the invalid block itself, before the
trigger (``observed.early_drops``: Haskell's pipelining forgives an invalid
candidate tip). vibe's disconnect is compared with Haskell's along with the
verdict and tip. An agreement is
void, not a pass, when the run did not cover the case:
it ended before the last phase, or vibe was never served the crafted header
Haskell was (:func:`reach`, :func:`compare`).

**Live cases** (M7.3.8i, VNODE-805: the ChainSync client's in-future check,
``InFutureCheck``). A frozen chain's slots lie days in the past, so no header
of it can be from the future. A live case file (``live-cases``) is written at
the battery step's start from a chain Haskell forges then
(``infra/devnet/scripts/block_chain.py --slots N --no-snapshots``:
``cardano-testnet create-env`` stamps a fresh ``systemStart`` and
``db-synthesizer`` forges every slot a pool leads, an hour ahead). Its blocks
are the whole pool; when a live case starts (:func:`resolve_live`) the
injector picks the *target*: the first block whose slot onset is more than
``warmup_s`` + ``lead_s`` away and at least ``min_gap_s`` after its parent's.
Every earlier header goes out no sooner than its slot's onset (a live
replay), the target's ``lead_s`` seconds before it. ``far_future_header``
(5 s early: past ``defaultClockSkew``, 2 s, InFutureCheck.hs:206-207) must
be refused with ``FarFutureHeaderException`` (InFutureCheck.hs:115, thrown at
168, inside the client's ``InFutureHeaderExceedsClockSkew``, ChainSync/Client.hs:1781)
and the connection dropped; a reconnecting victim is not served the target
again (it would be on time by then). ``near_future_header`` (1 s early,
inside the skew) must be adopted, but not fetched before its slot's onset:
the client holds a near-future header until then (``handleHeaderArrival``),
so block-fetch cannot ask for it earlier (``expect.wait``; the injector
records the fetch time). The lead stays inside the hard-fork time horizon:
11.2.4's ``CardanoEras`` ends with Dijkstra, so Conway's safe zone, 3k/f
slots rounded up to an epoch boundary (Shelley/Ledger/Ledger.hs:173), bounds
what ``judgeHeaderArrival`` can translate, counted from the victim's ledger
tip; beyond it ``checkTime`` waits (``PastHorizon``, Client.hs:1765-1771)
until the selection advances, which it never does with the injector as the
only peer. Each victim picks its own target, so the two victims' tips compare
by role (:func:`tip_role`), not by hash; a run whose target went out short of
its lead (a victim still catching up asks late) is void (:func:`short_lead`).

**The KES-end case** (M7.3.9d, VNODE-683). A chain forged with short KES
knobs (``block_chain.py --slots-per-kes-period 20 --max-kes-evolutions 4
--slots 80``: db-synthesizer forges slots 0-79, KES periods 0-3, and never
past the opcerts' end) carries one more case in its live case file,
``kes_period_past_max`` (:func:`kes_after_end_case`): the last block's
header copied into the first slot of KES period 4. Haskell's
``doValidateKESSignature`` refuses it with ``KESAfterEndOCERT (KESPeriod 4)
(KESPeriod 0) 4`` (Praos.hs:637). It is a plain case served at once, but no
sooner than ``not_before``, a second after the crafted slot's onset.

Standard library only (Python 3.10 or later): it runs in the toolbox image
(``vibe-devnet-init``: the pinned Haskell image plus python3), in the
vibe-node image, and on the devnet host's own python3 for the judge.

    python3 -m vibe.tools.devnet.injector serve --cases FILE --case NAME [--port P]
    python3 -m vibe.tools.devnet.injector run --cases FILE --env DIR --out DIR [--victim V] [--only NAME ...]
    python3 -m vibe.tools.devnet.injector judge --out DIR [--expect NAME ...] [--victims haskell vibe]
        [--after-c2] [--landed MODULE ...] [--cases FILE]
    python3 -m vibe.tools.devnet.injector live-cases --chain DIR --out FILE
    python3 -m vibe.tools.devnet.injector run-scenario --chains DIR --scenario FILE --out DIR [--port P]
    python3 -m vibe.tools.devnet.injector judge-scenario --run DIR --scenario FILE
    python3 -m vibe.tools.devnet.injector check-scenario --scenario FILE [--chains DIR]

The last three serve time-scheduled peers, several at once, to one Haskell
victim in GenesisMode (M7.0.16b): :mod:`vibe.tools.devnet.scenario`.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import os
import re
import signal
import struct
import sys
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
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
#: The HFC era index of Conway in ``CardanoEras`` (Byron 0 ... Babbage 5, Conway 6,
#: Dijkstra 7; ouroboros-consensus-cardano Cardano/Block.hs ``CardanoEras``).
CONWAY_ERA_INDEX = 6
#: Babbage's HFC era index: the wrong-era cases (M7.3.13c) wrap a Conway header in it.
BABBAGE_ERA_INDEX = 5
#: Haskell's N2N SDU payload limit (``sduSize`` of the socket bearer, 12,288 bytes).
SDU_MAX = 12288
_RESPONDER = 0x8000
#: How long before its slot's onset a live target may be fetched and still count
#: as on time (the victim and the injector share the host's clock).
EARLY_TOLERANCE_S = 0.05
#: How much of a live target's lead (``lead_s``) the replay may miss before the
#: run is void: a victim still catching up asks for the target only after its
#: release, so the header reaches it later than the case meant (a far-future
#: header arriving on time would be adopted, a near one could not be early).
LEAD_TOLERANCE_S = 0.3
#: The part of a live run's timeout kept for the victim's answer after its
#: target goes out (a drop, or the fetch at the onset and a settle).
LIVE_ANSWER_S = 30.0
#: What a case may expect of the victim: adopt the served chain, reject it, or
#: (a measurement, Haskell's answer not yet frozen) whatever Haskell does.
VERDICTS = ("accept", "reject", "observe")


@dataclass(frozen=True)
class Block:
    """One served block: its disk bytes (``[era tag, block]``) and the header inside them.

    ``header_era`` is the HFC era index the chain-sync envelope carries
    (Conway's unless the case is a wrong-era header).
    """

    raw: bytes
    header_offset: int
    header_size: int
    hash: bytes
    slot: int
    block_no: int
    valid: bool = True
    header_era: int = CONWAY_ERA_INDEX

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
            int(d.get("header_era", CONWAY_ERA_INDEX)),
        )
        if hashlib.blake2b(b.header, digest_size=32).digest() != b.hash:
            raise ValueError(f"block {d['hash'][:16]}: the hash is not the header's Blake2b-256")
        return b


@dataclass(frozen=True)
class Case:
    """A prepared chain: a pool of blocks served in one or more phases.

    ``blocks`` is the pool (the fixture's first ``prefix`` blocks, then the
    case's own); ``phases`` the chains served in turn, each a tuple of pool
    indices from genesis; ``holds`` the ``(phase, position)`` pairs held back
    until the block before them is fetched; ``tip_index`` the pool index of
    the tip Haskell must end on (for ``observe``, of none); ``pending`` the
    module whose landing makes the case's rejection a must-pass for vibe
    (empty: judged as soon as the C2 rule allows); ``disconnect`` the needle
    of the exception with which the victim must drop the injector's
    connection (empty: a disconnect is not judged). A live case
    (M7.3.8i) holds the whole forged chain until :func:`resolve_live` picks
    its target, phase and tip.
    """

    name: str
    module: str
    findings: tuple[str, ...]
    what: str
    blocks: tuple[Block, ...]
    verdict: str
    stage: str
    needles: tuple[str, ...]
    haskell: str
    phases: tuple[tuple[int, ...], ...] = ()
    holds: frozenset[tuple[int, int]] = frozenset()
    tip_index: int | None = None
    pending: str = ""
    disconnect: str = ""
    #: A live case (M7.3.8i): ``(system_start, slot_length, lead_s, min_gap_s,
    #: warmup_s)``, the first two the chain's (epoch seconds, seconds).
    live: tuple[float, float, float, float, float] | None = None
    #: The victim must not fetch the target before its slot's onset (``expect.wait``).
    wait: bool = False
    #: Resolved live cases: the target's pool index and when each position goes out.
    target: int | None = None
    release: frozenset[tuple[int, int, float]] = frozenset()
    #: A plain case of a live case file (``kes_period_past_max``, M7.3.9d): no
    #: header goes out before this time (epoch seconds), so the crafted slot
    #: is not from the future when the victim meets it.
    not_before: float | None = None

    def onset(self, i: int) -> float:
        """Block ``i``'s slot onset, in epoch seconds (a live case's chain)."""
        if self.live is None:
            raise ValueError(f"{self.name}: not a live case")
        return self.live[0] + self.blocks[i].slot * self.live[1]

    @property
    def first_invalid(self) -> int | None:
        """The pool index of the first block the victim must reject, if any."""
        for i, b in enumerate(self.blocks):
            if not b.valid:
                return i
        return None

    @property
    def expect_tip(self) -> Block | None:
        """The tip Haskell must end on (``None`` for an ``observe`` case)."""
        return None if self.tip_index is None else self.blocks[self.tip_index]

    @property
    def served_tip(self) -> Block:
        """The last block of the last phase: the tip of a victim that takes everything."""
        return self.blocks[self.phases[-1][-1]]

    @property
    def scripted(self) -> bool:
        """More than the plain chain: several phases, a repeated block or an extra hold."""
        return len(self.phases) > 1 or self.phases[0] != tuple(range(len(self.blocks)))


#: A plan module ID, as a case's ``pending`` names it (``M7.7.13``, ``M7.3.8c``).
_MODULE_ID = re.compile(r"M\d+(\.\d+[a-z]*)+")


def _default_holds(
    blocks: tuple[Block, ...], phases: tuple[tuple[int, ...], ...]
) -> set[tuple[int, int]]:
    """Each phase's first invalid block is held until its parent is fetched."""
    out = set()
    for p, chain in enumerate(phases):
        for pos, i in enumerate(chain):
            if not blocks[i].valid:
                out.add((p, pos))
                break
    return out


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
            name = c["name"]
            if "live" in c:
                cases[name] = _live_case(c, doc, tuple(chain))
                continue
            own = tuple(Block.of_json(b) for b in c["blocks"])
            served = tuple(chain[: int(c["prefix"])]) + own
            n = len(served)
            phases = tuple(tuple(int(i) for i in ph) for ph in c.get("phases", [range(n)]))
            if not phases or any(not ph for ph in phases):
                raise ValueError(f"{name}: every phase needs a block")
            if any(not 0 <= i < n for ph in phases for i in ph):
                raise ValueError(f"{name}: a phase names a block the pool does not hold")
            holds = _default_holds(served, phases) | {
                (int(p), int(pos)) for p, pos in c.get("holds", [])
            }
            if any(not (0 <= p < len(phases) and 1 <= pos < len(phases[p])) for p, pos in holds):
                raise ValueError(f"{name}: a hold must name a phase position after the first")
            exp = c["expect"]
            verdict = exp["verdict"]
            if verdict not in VERDICTS:
                raise ValueError(f"{name}: verdict {verdict!r}")
            if "tip" in exp:
                tip: int | None = int(exp["tip"])
                if not 0 <= tip < n:
                    raise ValueError(f"{name}: the expected tip is not in the pool")
            elif verdict == "observe":
                tip = None
            elif "phases" in c:
                raise ValueError(f"{name}: a phased case names its expected tip")
            else:
                bad = next((i for i, b in enumerate(served) if not b.valid), None)
                if (verdict == "reject") != (bad is not None):
                    raise ValueError(f"{name}: a reject case needs an invalid block, and only it")
                if bad == 0:
                    raise ValueError(f"{name}: the first served block cannot be the invalid one")
                tip = n - 1 if bad is None else bad - 1
            needles = tuple(exp.get("needles", ()))
            if verdict == "reject" and not needles:
                raise ValueError(f"{name}: a reject case names the constructors it expects")
            pending = str(c.get("pending", ""))
            if pending and (verdict != "reject" or not _MODULE_ID.fullmatch(pending)):
                raise ValueError(
                    f"{name}: pending {pending!r} needs a reject case and a module ID"
                )
            disconnect = str(exp.get("disconnect", ""))
            if disconnect and (verdict != "reject" or disconnect not in needles):
                raise ValueError(
                    f"{name}: disconnect {disconnect!r} needs a reject case and one of its needles"
                )
            not_before = c.get("not_before")
            if not_before is not None and not doc.get("live"):
                raise ValueError(f"{name}: not_before needs the file's live chain (system_start)")
            cases[name] = Case(
                name,
                c["module"],
                tuple(c["findings"]),
                c["what"],
                served,
                verdict,
                exp.get("stage", ""),
                needles,
                c.get("haskell", ""),
                phases,
                frozenset(holds),
                tip,
                pending,
                disconnect,
                not_before=None if not_before is None else float(not_before),
            )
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


def _live_case(c: dict[str, Any], doc: dict[str, Any], chain: tuple[Block, ...]) -> Case:
    """A live case of a live case file (M7.3.8i): the whole chain, unresolved."""
    name = c["name"]
    lv, chain_live = c["live"], doc.get("live")
    if not chain_live:
        raise ValueError(f"{name}: a live case needs the file's live chain (system_start)")
    exp = c["expect"]
    verdict = exp["verdict"]
    needles = tuple(exp.get("needles", ()))
    if verdict not in ("accept", "reject") or (verdict == "reject") != bool(needles):
        raise ValueError(f"{name}: a live case accepts, or rejects with named constructors")
    disconnect = str(exp.get("disconnect", ""))
    if disconnect and (verdict != "reject" or disconnect not in needles):
        raise ValueError(f"{name}: disconnect {disconnect!r} needs one of the case's needles")
    wait = bool(exp.get("wait", False))
    if wait and verdict != "accept":
        raise ValueError(f"{name}: wait is for a case whose target is adopted")
    pending = str(c.get("pending", ""))
    if pending and not _MODULE_ID.fullmatch(pending):
        raise ValueError(f"{name}: pending {pending!r} needs a module ID")
    params = (
        float(chain_live["system_start"]),
        float(chain_live["slot_length"]),
        float(lv["lead_s"]),
        float(lv["min_gap_s"]),
        float(lv["warmup_s"]),
    )
    if not (0 < params[2] < params[3]):
        raise ValueError(f"{name}: a live case needs 0 < lead_s < min_gap_s")
    return Case(
        name,
        c["module"],
        tuple(c["findings"]),
        c["what"],
        chain,
        verdict,
        exp.get("stage", ""),
        needles,
        c.get("haskell", ""),
        (tuple(range(len(chain))),),
        frozenset(),
        None,
        pending,
        disconnect,
        params,
        wait,
    )


def resolve_live(case: Case, now: float, within: float | None = None) -> Case:
    """A live case at ``now`` (epoch seconds): its target, its one phase, its tip and releases.

    The target ``p`` is the first block with ``onset(p) - lead_s >= now + warmup_s``
    and ``onset(p) - onset(p - 1) >= min_gap_s`` (its parent goes out before it
    does). ``within``: the target must also go out within that many seconds
    of ``now`` (the run's time budget), else no target (``ValueError``): a
    rare gap must not run the case into its timeout. Blocks ``0 .. p-1`` go out no sooner than their slot's onset, ``p``
    ``lead_s`` early. A reject case's target is the crafted (invalid) block and
    its tip the parent; an accept case's tip is the target.
    """
    if case.live is None:
        return case
    _ss, _sl, lead, gap, warm = case.live
    on = [case.onset(i) for i in range(len(case.blocks))]
    p = next(
        (i for i in range(1, len(on)) if on[i] - lead >= now + warm and on[i] - on[i - 1] >= gap),
        None,
    )
    if p is None:
        raise ValueError(
            f"{case.name}: no block of the forged chain is {warm:g} s + {lead:g} s ahead "
            f"with a {gap:g} s gap before it (the chain ends at slot {case.blocks[-1].slot})"
        )
    if within is not None and on[p] - lead > now + within:
        raise ValueError(
            f"{case.name}: the first block {warm:g} s + {lead:g} s ahead with a {gap:g} s "
            f"gap before it goes out {on[p] - lead - now:.0f} s from now, past the run's "
            f"{within:g} s"
        )
    blocks = list(case.blocks[: p + 1])
    if case.verdict == "reject":
        blocks[p] = replace(blocks[p], valid=False)
    release = {(0, i, on[i]) for i in range(p) if on[i] > now}
    release.add((0, p, on[p] - lead))
    return replace(
        case,
        blocks=tuple(blocks),
        phases=(tuple(range(p + 1)),),
        tip_index=p - 1 if case.verdict == "reject" else p,
        target=p,
        release=frozenset(release),
    )


def chunk_blocks(chunk: bytes) -> list[Block]:
    """The blocks of an ImmutableDB chunk file: back-to-back disk blocks ``[era tag, block]``.

    The header is the block's first item (``[header, bodies, witnesses, aux,
    invalid]``); its hash is the header's Blake2b-256, its block number and
    slot the header body's first two fields.
    """
    out, off = [], 0
    while off < len(chunk):
        _, end = cbor_decode(chunk, off)
        raw = chunk[off:end]
        _, tag_end = cbor_decode(raw, 1)  # after the outer array head: the era tag
        head = tag_end + _array_head_size(raw, tag_end)
        hdr_val, hdr_end = cbor_decode(raw, head)
        header = raw[head:hdr_end]
        out.append(
            Block(
                raw,
                head,
                len(header),
                hashlib.blake2b(header, digest_size=32).digest(),
                int(hdr_val[0][1]),
                int(hdr_val[0][0]),
            )
        )
        off = end
    return out


def _array_head_size(raw: bytes, off: int) -> int:
    """The length of the definite array head at ``off`` (1, 2, 3, 5 or 9 bytes)."""
    b = raw[off]
    if b >> 5 != 4 or (b & 0x1F) > 27:
        raise ValueError(f"no definite array head at byte {off}")
    return {24: 2, 25: 3, 26: 5, 27: 9}.get(b & 0x1F, 1)


#: The live cases (M7.3.8i, VNODE-805), for M7.7.13's acceptance (VNODE-574).
_IFC = (
    "ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Client"
)
LIVE_CASES: tuple[dict[str, Any], ...] = (
    {
        "name": "far_future_header",
        "module": "M7.3.8i",
        "findings": ["VNODE-805", "VNODE-574"],
        "what": "a forged block's header 5 s before its slot's onset (past the 2 s clock "
        "skew, inside the time horizon): the victim drops the connection",
        "live": {"lead_s": 5.0, "min_gap_s": 6.0, "warmup_s": 30.0},
        "expect": {
            "verdict": "reject",
            "stage": "header",
            "needles": ["FarFutureHeaderException"],
            "disconnect": "FarFutureHeaderException",
        },
        "haskell": f"{_IFC}/InFutureCheck.hs:115,168 FarFutureHeaderException, 206-207 "
        f"defaultClockSkew; {_IFC}.hs:1781 InFutureHeaderExceedsClockSkew",
        "pending": "M7.7.13",
    },
    {
        "name": "near_future_header",
        "module": "M7.3.8i",
        "findings": ["VNODE-805", "VNODE-574"],
        "what": "a forged block's header 1 s before its slot's onset (inside the 2 s clock "
        "skew): the victim adopts it, but does not fetch it before the onset",
        "live": {"lead_s": 1.0, "min_gap_s": 2.0, "warmup_s": 30.0},
        "expect": {"verdict": "accept", "wait": True},
        "haskell": f"{_IFC}/InFutureCheck.hs handleHeaderArrival (waits for the onset), "
        "206-207 defaultClockSkew",
        "pending": "M7.7.13",
    },
)


_PRAOS = (
    "ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/"
    "Ouroboros/Consensus/Protocol/Praos.hs"
)
#: How long after the crafted slot's onset ``kes_period_past_max`` goes out
#: (``not_before``): by then the header is not from the future at all, so
#: ``InFutureCheck`` lets it through to the Praos checks.
KES_AFTER_END_MARGIN_S = 1.0


def kes_after_end_case(
    blocks: list[Block], sg: dict[str, Any], system_start: float
) -> dict[str, Any]:
    """``kes_period_past_max`` (M7.3.9d, VNODE-683): a header in the first KES
    period past its opcert's last one, on the chain it was forged with.

    The chain's last block is copied: its slot becomes the first slot of KES
    period ``c0 + maxKESEvolutions`` (``c0`` the copy's opcert start period),
    its block number and previous hash follow that block, and the body stays
    its own, so ``validateEnvelope`` (HeaderValidation.hs:368-387) and the
    block-fetch body check both hold. The signatures are left stale on
    purpose: ``doValidateKESSignature`` (Praos.hs:634-671), which
    ``updateChainDepState`` runs before the VRF checks (Praos.hs:489-492),
    checks the period window first, ``kp < c0 + maxKESEvo`` (Praos.hs:637),
    and fails with ``KESAfterEndOCERT kp c0 maxKESEvo`` before any signature
    is looked at. A plain case (not a timed live one): it goes out
    ``KES_AFTER_END_MARGIN_S`` after the crafted slot's onset (``not_before``).
    """
    last = blocks[-1]
    body, end = cbor_decode(last.header)
    if end != len(last.header) or cbor_encode(body) != last.header:
        raise ValueError(f"block {last.hash.hex()[:16]}: its header does not re-encode as is")
    hb = body[0]
    spkp, max_evo = int(sg["slotsPerKESPeriod"]), int(sg["maxKESEvolutions"])
    c0 = int(hb[8][2])  # the opcert [vk_hot, n, c0, sigma]
    slot = spkp * (c0 + max_evo)
    if slot <= last.slot:
        raise ValueError(
            f"the chain forged past its KES end: block at slot {last.slot}, "
            f"KES period {c0 + max_evo} starts at slot {slot}"
        )
    hb = [last.block_no + 1, slot, last.hash, *hb[3:]]
    header = cbor_encode([hb, body[1]])
    raw = (
        last.raw[: last.header_offset] + header + last.raw[last.header_offset + last.header_size :]
    )
    kp = slot // spkp
    return {
        "name": "kes_period_past_max",
        "module": "M7.3.9d",
        "findings": ["VNODE-683"],
        "what": (
            f"block {last.block_no}'s header copied as block {last.block_no + 1} at slot {slot}, "
            f"the first slot of KES period {kp} (opcert start {c0}, maxKESEvolutions "
            f"{max_evo}, {spkp} slots a period), its own body kept and its signatures left "
            "stale: the period window is checked first"
        ),
        "prefix": len(blocks),
        "blocks": [
            {
                "raw": raw.hex(),
                "header_offset": last.header_offset,
                "header_size": len(header),
                "hash": hashlib.blake2b(header, digest_size=32).hexdigest(),
                "block_no": last.block_no + 1,
                "slot": slot,
                "valid": False,
            }
        ],
        "expect": {"verdict": "reject", "stage": "header", "needles": ["KESAfterEndOCERT"]},
        "haskell": (
            f"{_PRAOS}:637 doValidateKESSignature: KESAfterEndOCERT (KESPeriod {kp}) "
            f"(KESPeriod {c0}) {max_evo} (the constructor, Praos.hs:360-363)"
        ),
        "not_before": system_start + slot * float(sg["slotLength"]) + KES_AFTER_END_MARGIN_S,
    }


def live_case_file(chain_dir: Path) -> dict[str, Any]:
    """The live case file of a chain ``block_chain.py`` forged: its blocks and :data:`LIVE_CASES`.

    When the chain was forged up to its KES end (``chain.json``'s
    ``chain_slots`` reaches the first slot past the last block's opcert,
    the ``--slots-per-kes-period``/``--max-kes-evolutions`` chain of M7.3.9d),
    the file also holds :func:`kes_after_end_case`.
    """
    sg = json.loads((chain_dir / "env" / "shelley-genesis.json").read_text())
    start = _utc_seconds(sg["systemStart"])
    blocks: list[Block] = []
    for chunk in sorted((chain_dir / "immutable").glob("*.chunk")):
        blocks.extend(chunk_blocks(chunk.read_bytes()))
    if not blocks:
        raise ValueError(f"{chain_dir}: the ImmutableDB holds no block")
    cases = [json.loads(json.dumps(c)) for c in LIVE_CASES]
    meta = chain_dir / "chain.json"
    forged = json.loads(meta.read_text()).get("chain_slots") if meta.is_file() else None
    # The opcert's start period c0 is a natural number, so the KES end
    # slotsPerKESPeriod * (c0 + maxKESEvolutions) is at least the product of
    # the two genesis knobs: a chain forged short of that cannot reach it, and
    # its headers are not read (the devnet profile's 129,600 * 60 never is).
    if forged is not None and int(forged) >= int(sg["slotsPerKESPeriod"]) * int(
        sg["maxKESEvolutions"]
    ):
        hb = cbor_decode(blocks[-1].header)[0][0]
        kes_end = int(sg["slotsPerKESPeriod"]) * (int(hb[8][2]) + int(sg["maxKESEvolutions"]))
        if kes_end <= int(forged):
            cases.append(kes_after_end_case(blocks, sg, start))
    return {
        "what": "the injector's live cases (M7.3.8i): a chain forged at the step's start",
        "network_magic": int(sg["networkMagic"]),
        "live": {"system_start": start, "slot_length": float(sg["slotLength"])},
        "chain": [
            {
                "raw": b.raw.hex(),
                "header_offset": b.header_offset,
                "header_size": b.header_size,
                "hash": b.hash.hex(),
                "block_no": b.block_no,
                "slot": b.slot,
            }
            for b in blocks
        ],
        "cases": cases,
    }


def _utc_seconds(iso: str) -> float:
    """A genesis ``systemStart`` (``2026-12-30T07:00:00Z``) in epoch seconds."""
    return (
        datetime.strptime(iso.rstrip("Z"), "%Y-%m-%dT%H:%M:%S")
        .replace(tzinfo=timezone.utc)
        .timestamp()
    )


class _Gate:
    """A hold: open ``delay`` seconds after the victim fetches ``need``.

    Or ``fallback`` seconds after the injector sent ``need``'s header (a
    victim that already holds the block, or never fetches it).
    """

    def __init__(self, need: bytes) -> None:
        self.need = need
        self.event = asyncio.Event()
        self.task: asyncio.Task[None] | None = None
        self.fallback: asyncio.Task[None] | None = None
        self.armed = False

    def cancel(self) -> None:
        for t in (self.task, self.fallback):
            if t is not None:
                t.cancel()


def _trigger(case: Case) -> bytes | None:
    """The header whose sending makes a victim's drop the case's disconnect:
    the child of the first invalid block a phase serves (``checkKnownInvalid``
    refuses a header on top of a known-invalid block, Client.hs:1687-1692,
    while ``invalidBlockRejector`` forgives the invalid candidate tip itself,
    Client.hs:2145-2152), or the invalid block itself when nothing is served on
    top of it.
    """
    for chain in case.phases:
        for pos, i in enumerate(chain):
            if not case.blocks[i].valid:
                j = chain[pos + 1] if pos + 1 < len(chain) else i
                return case.blocks[j].hash
    return None


class Injector:
    """Serves one :class:`Case` to every connection (a victim reconnects after a punishment).

    ``reveal_delay``: seconds between the victim's fetch of the block before a
    held position (or of a phase's last block) and the injector moving on.
    ``phase_timeout``: seconds after the injector sent a held position's
    parent (or a phase's end) after which it moves on without a fetch.
    """

    def __init__(
        self,
        case: Case,
        network_magic: int,
        events: Events,
        reveal_delay: float = 2.0,
        phase_timeout: float = 20.0,
    ) -> None:
        self.case = case
        self.magic = network_magic
        self.events = events
        self.reveal_delay = reveal_delay
        self.phase_timeout = phase_timeout
        self.phase = 0
        self.fetched: set[bytes] = set()
        self.sent_headers: set[bytes] = set()
        self.connections = 0
        #: Connections the victim closed after the case's trigger header went
        #: out on them (``trigger``), and those it closed after an invalid
        #: header but before the trigger (a drop Haskell does not make).
        self.drops = 0
        self.early_drops = 0
        self.other_drops = 0
        self._invalid = frozenset(b.hash for b in case.blocks if not b.valid)
        self.trigger = _trigger(case)
        #: When each block was first fetched (epoch seconds): a live case's wait.
        self.fetched_at: dict[bytes, float] = {}
        #: When each header first went out (epoch seconds): a live case's lead.
        self.sent_at: dict[bytes, float] = {}
        #: A resolved live case's release times, by (phase, position).
        self.release = {(p, pos): t for p, pos, t in case.release}
        self._conn_ids = 0
        self.activity = time.monotonic()
        self.phase_events = [asyncio.Event() for _ in case.phases]
        self.phase_events[0].set()
        b = case.blocks
        self.gates: dict[tuple[int, int], _Gate] = {
            (p, pos): _Gate(b[case.phases[p][pos - 1]].hash) for p, pos in case.holds
        }
        #: The gate that ends each phase but the last: its last block fetched.
        self.ends: dict[int, _Gate] = {
            p: _Gate(b[ph[-1]].hash) for p, ph in enumerate(case.phases[:-1])
        }
        self._index = [
            {b[i].hash: pos for pos, i in reversed(list(enumerate(ph)))} for ph in case.phases
        ]

    # -- chain helpers ------------------------------------------------------

    def chain(self, phase: int | None = None) -> tuple[int, ...]:
        """The pool indices served in ``phase`` (default: the current one)."""
        return self.case.phases[self.phase if phase is None else phase]

    def tip_of(self, phase: int) -> list[Any]:
        """``encodeTip``: ``[point, blockNo]`` of a phase's last block (Block.hs:302-313)."""
        last = self.case.blocks[self.case.phases[phase][-1]]
        return [last.point, last.block_no]

    @property
    def tip(self) -> list[Any]:
        """The served chain's tip now."""
        return self.tip_of(self.phase)

    def find(self, point: Any, phase: int | None = None) -> int | None:
        """The position of ``point`` on a phase's chain (-1 for Origin), or ``None``."""
        if point == []:
            return -1
        p = self.phase if phase is None else phase
        if isinstance(point, list) and len(point) == 2 and isinstance(point[1], bytes):
            pos = self._index[p].get(bytes(point[1]))
            if pos is not None and self.case.blocks[self.chain(p)[pos]].slot == point[0]:
                return pos
        return None

    def _find_range(self, lo: Any, hi: Any) -> list[int] | None:
        """The pool indices of a requested range, on the current chain or else any phase's."""
        for p in (self.phase, *range(len(self.case.phases))):
            a, z = self.find(lo, p), self.find(hi, p)
            if a is not None and z is not None and 0 <= a <= z:
                return list(self.chain(p)[a : z + 1])
        return None

    def touch(self) -> None:
        """Something new happened: a first header or block sent, a phase change.

        The quiet rule of :func:`run_case` waits ``quiet_s`` after the last one.
        """
        self.activity = time.monotonic()

    @property
    def last_phase(self) -> bool:
        return self.phase == len(self.case.phases) - 1

    def pending(self) -> bool:
        """Some armed gate is still closed, or a live header is still to go out."""
        gates = [*self.gates.values(), *(g for p, g in self.ends.items() if p >= self.phase)]
        if any(g.armed and not g.event.is_set() for g in gates):
            return True
        return not self.withheld() and any(t > time.time() for t in self.release.values())

    def withheld(self) -> bool:
        """A live reject case after the victim dropped the connection: its target
        is not served again (by now it may be on time, and would be adopted).
        """
        return self.case.target is not None and self.case.verdict == "reject" and self.drops > 0

    def _open(self, g: _Gate, delay: float, on_open: Any) -> asyncio.Task[None]:
        async def run() -> None:
            await asyncio.sleep(delay)
            if not g.event.is_set():
                g.event.set()
                on_open()

        return asyncio.get_running_loop().create_task(run())

    def _note_fetch(self, i: int) -> None:
        h = self.case.blocks[i].hash
        self.fetched.add(h)
        self.fetched_at.setdefault(h, time.time())
        for key, g in self.gates.items():
            if g.need == h and g.task is None:
                g.task = self._open(g, self.reveal_delay, lambda k=key: self._revealed(k))
        self._arm_end(self.phase)

    def _revealed(self, key: tuple[int, int]) -> None:
        self.events.add("reveal", phase=key[0], position=key[1])

    def _sent(self, phase: int, pos: int) -> None:
        """The header at ``pos`` of ``phase`` went out: arm what waits on it."""
        h = self.case.blocks[self.chain(phase)[pos]].hash
        self.sent_headers.add(h)
        self.sent_at.setdefault(h, time.time())
        g = self.gates.get((phase, pos + 1))
        if g is not None and not g.armed:
            g.armed = True
            g.fallback = self._open(
                g, self.phase_timeout, lambda: self._revealed((phase, pos + 1))
            )
            if h in self.fetched and g.task is None:
                g.task = self._open(g, self.reveal_delay, lambda: self._revealed((phase, pos + 1)))

    def at_end(self, phase: int) -> None:
        """A connection has been served the whole of ``phase``."""
        g = self.ends.get(phase)
        if g is None or g.armed:
            return
        g.armed = True
        g.fallback = self._open(g, self.phase_timeout, lambda: self._advance(phase))
        self._arm_end(phase)

    def _arm_end(self, phase: int) -> None:
        g = self.ends.get(phase)
        if g is not None and g.armed and g.task is None and g.need in self.fetched:
            g.task = self._open(g, self.reveal_delay, lambda: self._advance(phase))

    def _advance(self, phase: int) -> None:
        if self.phase != phase:
            return
        self.phase = phase + 1
        self.touch()
        self.events.add("phase", phase=self.phase, tip=self.tip[1])
        self.phase_events[self.phase].set()

    def close(self) -> None:
        for g in (*self.gates.values(), *self.ends.values()):
            g.cancel()

    # -- connection ---------------------------------------------------------

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._conn_ids += 1
        conn = _Conn(self, self._conn_ids, reader, writer)
        self.connections += 1
        self.events.add("connect", conn=conn.cid, peer=str(writer.get_extra_info("peername")))
        try:
            await conn.run()
        except (asyncio.IncompleteReadError, ConnectionError) as exc:
            # Only this connection's headers say what the victim dropped it over.
            after = self.trigger is not None and self.trigger in conn.headers
            early = not after and not self._invalid.isdisjoint(conn.headers)
            self.drops += after
            self.early_drops += early
            # Neither: a case with no invalid block (an accept case, a deep
            # fork, a repeated header), or a drop before any invalid header.
            self.other_drops += not after and not early
            self.events.add(
                "disconnect",
                conn=conn.cid,
                reason=type(exc).__name__,
                after_trigger=after,
                before_trigger=early,
            )
        except Exception as exc:  # a malformed message from the victim: record and drop
            self.events.add("error", conn=conn.cid, reason=f"{type(exc).__name__}: {exc}")
        finally:
            conn.stop()
            with contextlib.suppress(Exception):
                writer.close()


def common_prefix(a: tuple[int, ...] | list[int], b: tuple[int, ...] | list[int]) -> int:
    """How many leading pool indices two chains share."""
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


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
        #: The headers this connection was sent.
        self.headers: set[bytes] = set()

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

    async def _wait_any(self, *events: asyncio.Event) -> None:
        tasks = [asyncio.ensure_future(e.wait()) for e in events]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in tasks:
                t.cancel()

    async def _chain_sync(self) -> None:
        """The chain-sync server over the case's phases (``chainSyncServerForFollower``)."""
        inj = self.inj
        blocks = inj.case.blocks
        q = self.queues[CHAIN_SYNC]
        phase = inj.phase
        sent: list[int] = []  # the pool indices this connection's client holds, oldest first
        rollback: list[Any] | None = None
        forever = asyncio.Event()
        while True:
            msg = await q.get()
            tag = msg[0] if isinstance(msg, list) and msg else None
            if tag == 4:  # MsgFindIntersect points
                phase = inj.phase
                found = None
                for p in msg[1]:
                    found = inj.find(p, phase)
                    if found is not None:
                        await self.send(CHAIN_SYNC, [5, p, inj.tip])
                        sent, rollback = list(inj.chain(phase)[: found + 1]), p
                        break
                if found is None:
                    await self.send(CHAIN_SYNC, [6, inj.tip])
                inj.events.add("intersect", conn=self.cid, found=found, phase=phase)
            elif tag == 0:  # MsgRequestNext
                if rollback is not None:
                    await self.send(CHAIN_SYNC, [3, rollback, inj.tip])
                    rollback = None
                    continue
                awaited = False
                while True:
                    if phase != inj.phase:
                        phase = inj.phase
                        keep = common_prefix(sent, inj.chain(phase))
                        if keep < len(sent):
                            sent = sent[:keep]
                            point = blocks[sent[-1]].point if sent else []
                            await self.send(CHAIN_SYNC, [3, point, inj.tip])
                            inj.touch()
                            inj.events.add(
                                "roll_backward", conn=self.cid, phase=phase, to=keep - 1
                            )
                            break
                    chain = inj.chain(phase)
                    nxt = len(sent)
                    end = len(chain) - 1 if inj.withheld() else len(chain)
                    if nxt >= end:
                        inj.at_end(phase)
                        if not awaited:
                            await self.send(CHAIN_SYNC, [1])  # MsgAwaitReply
                            awaited = True
                        later = phase + 1 < len(inj.phase_events)
                        await (inj.phase_events[phase + 1] if later else forever).wait()
                        continue
                    gate = inj.gates.get((phase, nxt))
                    if gate is not None and not gate.event.is_set():
                        if not awaited:
                            await self.send(CHAIN_SYNC, [1])
                            awaited = True
                        later = (
                            inj.phase_events[phase + 1]
                            if phase + 1 < len(inj.phase_events)
                            else forever
                        )
                        await self._wait_any(gate.event, later)
                        continue
                    at = inj.release.get((phase, nxt))
                    if at is not None and time.time() < at:
                        if not awaited:
                            await self.send(CHAIN_SYNC, [1])
                            awaited = True
                        await asyncio.sleep(at - time.time())
                        continue
                    b = blocks[chain[nxt]]
                    await self.send(CHAIN_SYNC, [2, [b.header_era, Tag(24, b.header)], inj.tip])
                    sent.append(chain[nxt])
                    self.headers.add(b.hash)
                    if b.hash not in inj.sent_headers:
                        inj.touch()  # news: a reconnecting victim's replay is not
                    inj._sent(phase, nxt)
                    inj.events.add(
                        "roll_forward",
                        conn=self.cid,
                        phase=phase,
                        position=nxt,
                        index=chain[nxt],
                        hash=b.hash.hex(),
                    )
                    break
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
                rng = inj._find_range(msg[1], msg[2]) if msg[1] != [] else None
                if not rng:
                    await self.send(BLOCK_FETCH, [3])  # MsgNoBlocks
                    inj.events.add("no_blocks", conn=self.cid)
                    continue
                await self.send(BLOCK_FETCH, [2])  # MsgStartBatch
                if any(inj.case.blocks[i].hash not in inj.fetched for i in rng):
                    inj.touch()
                for i in rng:
                    await self.send(BLOCK_FETCH, [4, Tag(24, inj.case.blocks[i].raw)])
                    inj._note_fetch(i)
                await self.send(BLOCK_FETCH, [5])  # MsgBatchDone
                inj.events.add("fetched", conn=self.cid, indices=rng)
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
    phase_timeout: float = 20.0,
) -> tuple[Injector, asyncio.AbstractServer]:
    """Start the responder for ``case``; the caller closes the returned server (and the injector)."""
    inj = Injector(case, magic, events, reveal_delay, phase_timeout)
    server = await asyncio.start_server(inj.handle, host, port)
    events.add("listen", case=case.name, host=host, port=port)
    return inj, server


# ---------------------------------------------------------------------------
# A case run: the injector and a fresh victim in one container
# ---------------------------------------------------------------------------

#: Trace severities the Haskell victim needs: the chain-sync client's exception,
#: the block-fetch client's, the ChainDB's invalid-block event and the mux exit.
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
#: The victims: Haskell's ``cardano-node`` and vibe-node.
VICTIMS = ("haskell", "vibe")
#: vibe's ChainDB tracer switch (``vibe.cardano.node.chain_db_trace``).
VIBE_TRACE_ENV = {"VIBE_TRACE_ADD_BLOCK": "1"}


#: The ``LowLevelGenesisOptions`` keys 11.2.4 reads (``FromJSON GenesisConfigFlags``,
#: cardano-node 20629111 cardano-node/src/Cardano/Node/Orphans.hs:49-59).
GENESIS_FLAG_KEYS = (
    "EnableCSJ",
    "EnableLoEAndGDD",
    "EnableLoP",
    "BlockFetchGracePeriod",
    "BucketCapacity",
    "BucketRate",
    "CSJJumpSize",
    "GDDRateLimit",
)
#: The Genesis components' traces, on top of :data:`VICTIM_TRACES`, at the
#: severities their events are traced at (ouroboros-consensus 88ae3dbc
#: tracing/Ouroboros/Consensus/Tracing/Consensus.hs and .../Tracing/ChainDB.hs):
#: ``Consensus.GDD`` (``TraceGDDEvent``, Debug, :1043-1050), ``Consensus.CSJ``
#: (every event Debug, :2254-2289), ``Consensus.GSM`` (transitions Notice,
#: ``LeaveCaughtUp`` Warning, :2149-2166), ``Consensus.DevotedBlockFetch``
#: (``RotatedDynamo`` Info, :2312-2320), ``ChainSync.Client`` at Debug for the
#: jump results and the LoP tokens (:379-430), and the LoE fragment
#: (``ChainSelectionLoEDebug``, Debug, ChainDB.hs:898-899, :934).
GENESIS_TRACES = {
    "ChainSync.Client": {"severity": "Debug"},
    "Consensus.GDD": {"severity": "Debug"},
    "Consensus.CSJ": {"severity": "Debug"},
    "Consensus.GSM": {"severity": "Info"},
    "Consensus.DevotedBlockFetch": {"severity": "Info"},
    "ChainDB.AddBlockEvent.ChainSelectionLoEDebug": {"severity": "Debug"},
}


def victim_config(env_dir: Path, genesis: dict[str, Any] | None = None) -> dict[str, Any]:
    """The chain's ``configuration.yaml`` (JSON) with absolute genesis paths and
    :data:`VICTIM_TRACES` (the genesis hashes are kept, so it is the same network).

    With ``genesis`` (a dict of ``LowLevelGenesisOptions`` overrides, maybe empty)
    the victim runs ``ConsensusMode: GenesisMode`` with those options,
    ``PeerSharing: false`` and :data:`GENESIS_TRACES` too. Peer sharing off is
    what lets a node whose peers are all trustable local roots count as trusted
    and leave PreSyncing (``LocalRootsOnly``; docs/development/genesis-mode.md
    section 2.2); its default would be on for a node with no forging keys
    (cardano-node 20629111 cardano-node/src/Cardano/Node/Configuration/POM.hs:949-955).

    The keys go where the file's dialect has them: under ``Configuration``
    (``Consensus.ConsensusMode``, ``Consensus.LowLevelGenesisOptions``,
    ``Network.PeerSharing``, ``HermodTracing.TraceOptions``) in a file with a
    top-level ``Configuration`` key, the cardano-config envelope
    (``classifyConfigurationFile``,
    cardano-node/src/Cardano/Node/Configuration/CardanoConfigResolve.hs:143-147),
    else at the top level, the legacy flat file (POM.hs:398, :407, :410).
    """
    cfg = json.loads((env_dir / "configuration.yaml").read_text())
    if "Configuration" in cfg:
        top = cfg["Configuration"]
        proto = top["Protocol"]
        opts = top.setdefault("HermodTracing", {}).setdefault("TraceOptions", {})
    else:
        top = proto = cfg
        opts = cfg.setdefault("TraceOptions", {})
    for k in _GENESIS_KEYS:
        if k in proto:
            proto[k] = str(env_dir / proto[k])
    opts.update(json.loads(json.dumps(VICTIM_TRACES)))
    if genesis is None:
        return cfg
    bad = sorted(set(genesis) - set(GENESIS_FLAG_KEYS))
    if bad:
        raise ValueError(f"unknown LowLevelGenesisOptions {bad}")
    opts.update(json.loads(json.dumps(GENESIS_TRACES)))
    if "Configuration" in cfg:
        cons = top.setdefault("Consensus", {})
        cons["ConsensusMode"] = "GenesisMode"
        if genesis:
            cons["LowLevelGenesisOptions"] = dict(genesis)
        top.setdefault("Network", {})["PeerSharing"] = False
    else:
        cfg["ConsensusMode"] = "GenesisMode"
        if genesis:
            cfg["LowLevelGenesisOptions"] = dict(genesis)
        cfg["PeerSharing"] = False
    return cfg


def victim_topology(port: int | Sequence[int]) -> dict[str, Any]:
    """The injector's ports as the victim's only peers: trustable local roots;
    no public roots, no ledger peers, no bootstrap peers.

    One port: one root with ``valency`` 1 (as M7.3.8 always had). Several: one
    group naming every port, ``hotValency`` = ``warmValency`` = the count, so
    the victim keeps every peer hot (``valency`` is read first when present,
    ouroboros-network f4bf3dd0
    ouroboros-network/orphan-instances/Ouroboros/Network/OrphanInstances.hs:147-161;
    ``trustable``, cardano-diffusion/orphan-instances/Cardano/Network/OrphanInstances.hs:105).
    """
    if isinstance(port, int):
        group: dict[str, Any] = {
            "accessPoints": [{"address": "127.0.0.1", "port": port}],
            "advertise": False,
            "trustable": True,
            "valency": 1,
        }
    else:
        ports = list(port)
        if not ports or len(set(ports)) != len(ports):
            raise ValueError(f"victim_topology: distinct ports, at least one: {ports}")
        n = len(ports)
        group = {
            "accessPoints": [{"address": "127.0.0.1", "port": p} for p in ports],
            "advertise": False,
            "trustable": True,
            "hotValency": n,
            "warmValency": n,
            "valency": n,
        }
    return {
        "bootstrapPeers": None,
        "localRoots": [group],
        "publicRoots": [],
        "useLedgerAfterSlot": -1,
    }


def victim_argv(node: str, vdir: Path, socket: Path, host: str, port: int) -> list[str]:
    """``<node> run`` on ``vdir``'s config, topology and database."""
    return [
        *node.split(),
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
        host,
        "--port",
        str(port),
    ]


def scan_log(text: str, needles: tuple[str, ...]) -> dict[str, int]:
    """How many log lines name each needle (a whole-word match of the constructor)."""
    out = {}
    for n in needles:
        rx = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(n) + r"(?![A-Za-z0-9_])")
        out[n] = sum(1 for line in text.splitlines() if rx.search(line))
    return out


#: vibe's ChainDB tracer lines (``vibe.cardano.node.chain_db_trace``): adoptions and rejections.
_VIBE_ADD = re.compile(r"TraceAddBlockEvent\.(AddedToCurrentChain|SwitchedToAFork) (\{.*\})\s*$")
_VIBE_REJECT = re.compile(
    r"TraceAddBlockEvent\.(AddBlockValidation\.InvalidBlock|IgnoreInvalidBlock) (\{.*\})\s*$"
)
#: vibe's warning when it drops a peer over a mini-protocol failure (``miniprotocol_bundle``).
_VIBE_DROP = re.compile(r" (?:WARNING|ERROR) .*(closing the connection|exception|Error)")


def vibe_tip(text: str) -> dict[str, Any] | None:
    """The vibe victim's tip: the ``newtip`` of the last adoption its ChainDB tracer logged."""
    tip = None
    for line in text.splitlines():
        m = _VIBE_ADD.search(line)
        if m:
            with contextlib.suppress(ValueError, KeyError, TypeError, IndexError):
                slot, h, no = json.loads(m.group(2))["newtip"]
                tip = {"hash": h, "slot": slot, "block": no}
    return tip


def vibe_rejections(text: str, limit: int = 6) -> list[str]:
    """The vibe victim's rejection reasons, each once, at most ``limit``.

    Its ``InvalidBlock``/``IgnoreInvalidBlock`` lines, then the warnings with
    which it dropped the injector.
    """
    out: list[str] = []
    for line in text.splitlines():
        m = _VIBE_REJECT.search(line)
        if m:
            with contextlib.suppress(ValueError, KeyError):
                d = json.loads(m.group(2))
                out.append(f"{d['kind']}: {d.get('error') or d.get('reason')}")
                continue
        d = _VIBE_DROP.search(line)
        if d:
            out.append(line[d.start() + 1 :].strip()[:400])
    seen: list[str] = []
    for r in out:
        if r not in seen:
            seen.append(r)
    return seen[:limit]


def decide(
    case: Case,
    tip_hash: str | None,
    seen: dict[str, int],
    connected: bool,
    alive: bool,
    drops: int = 0,
    victim: str = "haskell",
    early_drops: int = 0,
    early: float | None = None,
) -> tuple[str, str]:
    """The check of a run against the case's frozen Haskell expectation: ``(pass|fail|void, reason)``.

    A disconnect case also needs the victim to have dropped the injector's
    connection after the trigger header (``drops``, :func:`_trigger`), never
    before it (``early_drops``), and, for Haskell, the disconnect's needle in
    its log (vibe names its exceptions its own way).
    A ``wait`` case (M7.3.8i) needs the target fetched no sooner than its
    slot's onset: ``early`` is how many seconds before the onset it was
    fetched (``None``: not fetched).
    """
    others = sorted(n for n, k in seen.items() if k and n not in case.needles)
    if not connected:
        return "void", "the victim never completed a handshake with the injector"
    if case.verdict == "observe":
        hits = [n for n in case.needles if seen.get(n)]
        state = "exited" if not alive else f"tip {tip_hash}"
        return "pass", f"observed: {state}" + (f", logged {', '.join(hits)}" if hits else "")
    want = case.expect_tip.hash.hex() if case.expect_tip is not None else None
    if case.verdict == "accept":
        if others:
            return "fail", f"the victim logged {', '.join(others)} on a chain it must accept"
        if tip_hash != want:
            why = "exited" if not alive else "did not end there"
            return "fail", f"tip {tip_hash} is not the expected tip {want} (the victim {why})"
        if case.wait and early is not None and early > EARLY_TOLERANCE_S:
            return "fail", f"fetched the target {early:.2f} s before its slot's onset"
        return "pass", f"ended on the expected tip {str(want)[:16]} with no rejection logged"
    hits = [n for n in case.needles if seen.get(n)]
    if not hits:
        return "fail", f"no {' / '.join(case.needles)} in the victim's log"
    if others:
        return "fail", f"logged {', '.join(hits)} but also {', '.join(others)}"
    if tip_hash != want:
        return "fail", f"logged {hits[0]}, but the tip is {tip_hash}, not {str(want)[:16]}"
    if case.disconnect:
        if early_drops:
            return "fail", (
                f"logged {hits[0]}, but dropped the connection before the trigger "
                "header (over the invalid block itself)"
            )
        if not drops:
            return "fail", f"logged {hits[0]}, but never dropped the injector's connection"
        if victim == "haskell" and not seen.get(case.disconnect):
            return "fail", f"dropped the connection, but no {case.disconnect} in its log"
        return (
            "pass",
            f"rejected with {hits[0]} and dropped the connection; tip stays at {str(want)[:16]}",
        )
    return "pass", f"rejected with {hits[0]}; tip stays at {str(want)[:16]}"


def short_lead(case: Case, lead: float | None) -> str | None:
    """Why a live run did not test its case: the target went out with less
    than its lead, or not at all (``None`` for a run that did).
    """
    if case.target is None or case.live is None:
        return None
    want = case.live[2]
    if lead is None:
        return "the live target's header never went out (the victim lagged or stopped)"
    if lead < want - LEAD_TOLERANCE_S:
        return (
            f"the live target's header went out {lead:.2f} s before its slot's onset, "
            f"not {want:g} s (the victim asked for it late)"
        )
    return None


def _last_line(text: str) -> str:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return lines[-1][:400] if lines else ""


def tip_name(case: Case, tip_hash: str | None) -> str | None:
    """A tip as ``pool[i] #blockNo`` when the pool holds it (``None`` for no tip)."""
    if tip_hash is None:
        return None
    for i, b in enumerate(case.blocks):
        if b.hash.hex() == tip_hash:
            return f"pool[{i}] #{b.block_no}"
    return f"unknown {tip_hash[:16]}"


def tip_role(case: Case, tip_hash: str | None) -> str | None:
    """A live case's tip by its place in the replay: ``target``, ``parent``
    (the block before it) or ``other``. Each victim's target is picked when
    its run starts, so two victims' targets are different blocks of the same
    chain, and their tips compare by role, not by hash.
    """
    if tip_hash is None or case.target is None:
        return None
    if tip_hash == case.blocks[case.target].hash.hex():
        return "target"
    if tip_hash == case.blocks[case.target - 1].hash.hex():
        return "parent"
    return "other"


def outcome(
    case: Case,
    tip_hash: str | None,
    rejections: list[str],
    connected: bool,
    alive: bool,
    exit_line: str = "",
    drops: int = 0,
    early_drops: int = 0,
    other_drops: int = 0,
    early: float | None = None,
) -> dict[str, Any]:
    """What the victim did, in the terms vibe and Haskell are compared on.

    ``adopted``: it ended on the served chain's tip and logged no rejection;
    ``rejected``: it logged a rejection, or ended on another tip; ``stalled``:
    it has no tip; ``exited``: the victim process ended by itself (its last log
    line is the reason); ``void``: it never connected.
    """
    if not connected:
        verdict, reason = "void", "never completed a handshake"
    elif not alive:
        verdict, reason = "exited", "the victim exited" + (f": {exit_line}" if exit_line else "")
    elif rejections:
        verdict, reason = "rejected", "; ".join(rejections)
    elif tip_hash is None:
        verdict, reason = "stalled", "no tip"
    elif tip_hash == case.served_tip.hash.hex():
        verdict, reason = "adopted", "the served chain's tip, no rejection logged"
    else:
        verdict, reason = "rejected", f"kept {tip_name(case, tip_hash)}, no rejection logged"
    return {
        "verdict": verdict,
        "reason": reason,
        "tip": tip_hash,
        "tip_name": tip_name(case, tip_hash),
        "exited": not alive,
        "disconnected": drops > 0,
        "dropped_early": early_drops > 0,
        "dropped_other": other_drops > 0,
        **({} if case.target is None else {"tip_role": tip_role(case, tip_hash)}),
        "early_fetch": None if early is None else early > EARLY_TOLERANCE_S,
    }


def finished(case: Case, inj: Injector, tip_hash: str | None, seen: dict[str, int]) -> bool:
    """Whether a run may start its settle window: the victim is on the expected
    tip (with one of the case's constructors logged, for a reject case), the
    last phase is being served and nothing is held back.

    The last-phase rule matters when the expected tip is an earlier phase's
    tip (a fork the victim must keep, a re-served chain): without it a run
    settled on phase 0's tip and stopped before the victim had weighed the
    fork, so "kept the first chain" could mean "never saw the second".
    """
    want = case.expect_tip.hash.hex() if case.expect_tip is not None else None
    if want is None or tip_hash != want or not inj.last_phase or inj.pending():
        return False
    if case.disconnect and not inj.drops:
        return False
    return case.verdict == "accept" or any(seen.get(n) for n in case.needles)


def reach(r: dict[str, Any]) -> str | None:
    """Why a victim's result does not cover its whole case, or ``None``.

    A run that ended before the last phase was served did not test what the
    case tests: its outcome is void, whatever tip it kept (:func:`compare`).
    """
    obs = r.get("observed") or {}
    phases = (r.get("expect") or {}).get("phases")
    if isinstance(phases, int) and isinstance(obs.get("phase"), int) and obs["phase"] < phases - 1:
        return f"ended in phase {obs['phase']} of 0-{phases - 1}: the last phase was never served"
    return None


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
    """Which victim, where its programs and the chain's genesis are, and the time budget.

    ``node`` is the victim's command up to ``run`` (split on whitespace):
    ``cardano-node`` for Haskell, ``python3 -m vibe.cardano.node`` for vibe.
    """

    env_dir: Path
    victim: str = "haskell"
    node: str = "cardano-node"
    cli: str = "cardano-cli"
    port: int = 3001
    timeout_s: float = 150.0
    settle_s: float = 3.0
    quiet_s: float = 8.0
    reveal_delay: float = 2.0
    phase_timeout: float = 20.0
    poll_s: float = 1.0
    extra: dict[str, Any] = field(default_factory=dict)


def _void_result(
    d: Path, name: str, victim: str, case: Case, start: str, reason: str
) -> dict[str, Any]:
    """The result of a case that could not run (a live case with no target left)."""
    result = {
        "case": name,
        "victim": victim,
        "module": case.module,
        "findings": list(case.findings),
        "what": case.what,
        "haskell": case.haskell,
        "expect": {"verdict": case.verdict, "pending": case.pending or None},
        "observed": {},
        "outcome": {"verdict": "void", "reason": reason, "tip": None, "tip_name": None},
        "verdict": "void",
        "reason": reason,
        "start": start,
        "end": _utc(),
    }
    (d / "result.json").write_text(json.dumps(result, indent=1, sort_keys=True) + "\n")
    return result


async def run_case(cf: CaseFile, name: str, out: Path, rc: RunConfig) -> dict[str, Any]:
    """Serve case ``name`` to a fresh victim; write ``out/<name>/result.json``."""
    case = cf.cases[name]
    d = out / name
    d.mkdir(parents=True, exist_ok=True)
    events = Events(d / "events.jsonl")
    start = _utc()
    t0 = time.monotonic()
    if case.live is not None:
        try:
            # The target must go out early enough to see the victim's answer.
            case = resolve_live(case, time.time(), rc.timeout_s - LIVE_ANSWER_S)
        except ValueError as exc:
            return _void_result(d, name, rc.victim, case, start, str(exc))
        events.add(
            "live_target", index=case.target, slot=case.blocks[case.target].slot,
            onset=case.onset(case.target), release=max(t for *_, t in case.release),
        )  # fmt: skip
    if case.not_before is not None:
        wait = case.not_before - time.time()
        if wait > rc.timeout_s - LIVE_ANSWER_S:
            return _void_result(
                d, name, rc.victim, case, start,
                f"the case may go out only {wait:.0f} s from now, past the run's "
                f"{rc.timeout_s - LIVE_ANSWER_S:g} s",
            )  # fmt: skip
        events.add("not_before", at=case.not_before, wait_s=max(0.0, wait))
        if wait > 0:
            await asyncio.sleep(wait)
        t0 = time.monotonic()
    inj, server = await serve(
        case, cf.network_magic, "127.0.0.1", rc.port, events, rc.reveal_delay, rc.phase_timeout
    )
    vdir = d / "victim"
    vdir.mkdir(exist_ok=True)
    (vdir / "config.json").write_text(json.dumps(victim_config(rc.env_dir), indent=1))
    (vdir / "topology.json").write_text(json.dumps(victim_topology(rc.port), indent=1))
    socket = vdir / "node.socket"
    if len(str(socket)) > 100:  # a Unix socket path is at most 104-108 bytes
        socket = Path(tempfile.mkdtemp(prefix="inj-")) / "node.socket"
    log_path = d / "victim.log"
    vibe = rc.victim == "vibe"
    env = {**os.environ, **VIBE_TRACE_ENV} if vibe else None
    with log_path.open("wb") as log:
        proc = await asyncio.create_subprocess_exec(
            *victim_argv(rc.node, vdir, socket, "127.0.0.1", rc.port + 1),
            stdout=log,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
        )

    async def probe() -> dict[str, Any] | None:
        if vibe:
            return vibe_tip(log_path.read_text(errors="replace"))
        return await _tip(rc.cli, socket, cf.network_magic)

    all_needles = cf.rejection_needles()
    text = ""
    tip: dict[str, Any] | None = None
    seen: dict[str, int] = {}
    settled_at: float | None = None
    last_tip: tuple[Any, float] = (None, time.monotonic())
    want = case.expect_tip.hash.hex() if case.expect_tip is not None else None
    drops = early_drops = other_drops = (
        0  # read before the victim is stopped: stopping it closes the connection too
    )
    early: float | None = None
    lead: float | None = None
    try:
        while time.monotonic() - t0 < rc.timeout_s:
            await asyncio.sleep(rc.poll_s)
            if proc.returncode is not None:
                break
            tip = await probe() or tip
            seen = scan_log(log_path.read_text(errors="replace"), all_needles)
            now = time.monotonic()
            h = tip.get("hash") if tip else None
            if h != last_tip[0]:
                last_tip = (h, now)
            done = finished(case, inj, h, seen)
            if done and settled_at is None:
                settled_at = now
            if settled_at is not None and now - settled_at >= rc.settle_s:
                break
            # Quiet: the last phase is served, nothing is held back, and neither
            # the injector nor the victim's tip has moved for quiet_s.
            connected = any(e["kind"] == "handshake" for e in events.items)
            if (
                connected
                and inj.last_phase
                and not inj.pending()
                and now - inj.activity >= rc.quiet_s
                and now - last_tip[1] >= rc.quiet_s
            ):
                break
        drops, early_drops, other_drops = inj.drops, inj.early_drops, inj.other_drops
        if case.target is not None:
            got = inj.fetched_at.get(case.blocks[case.target].hash)
            early = None if got is None else case.onset(case.target) - got
            out = inj.sent_at.get(case.blocks[case.target].hash)
            lead = None if out is None else case.onset(case.target) - out
        tip = await probe() or tip
        text = log_path.read_text(errors="replace")
        seen = scan_log(text, all_needles)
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
        inj.close()
    connected = any(e["kind"] == "handshake" for e in events.items)
    tip_hash = tip.get("hash") if tip else None
    verdict, reason = decide(
        case, tip_hash, seen, connected, alive, drops, rc.victim, early_drops, early
    )
    hits = sorted(n for n, k in seen.items() if k)
    rejections = vibe_rejections(text) if vibe else []
    rejections += [n for n in hits if n not in " ".join(rejections)]
    invalid = [b.hash for b in case.blocks if not b.valid]
    result = {
        "case": name,
        "victim": rc.victim,
        "module": case.module,
        "findings": list(case.findings),
        "what": case.what,
        "haskell": case.haskell,
        "expect": {
            "verdict": case.verdict,
            "stage": case.stage,
            "needles": list(case.needles),
            "tip": want,
            "tip_block_no": case.expect_tip.block_no if case.expect_tip is not None else None,
            "served_tip": case.served_tip.hash.hex(),
            "phases": len(case.phases),
            "pending": case.pending or None,
            "disconnect": case.disconnect or None,
            "wait": case.wait or None,
        },
        "observed": {
            "tip": tip,
            "needles": {k: v for k, v in seen.items() if v},
            "equivalents": (
                scan_log(text, (NEEDLE_EQUIVALENTS[case.name][0],))
                if case.name in NEEDLE_EQUIVALENTS
                else {}
            ),
            "connections": inj.connections,
            "headers_sent": len(inj.sent_headers),
            "phase": inj.phase,
            "invalid_header_sent": any(h in inj.sent_headers for h in invalid),
            "invalid_block_fetched": any(h in inj.fetched for h in invalid),
            "drops": drops,
            "early_drops": early_drops,
            "other_drops": other_drops,
            "victim_exit": proc.returncode if not alive else None,
            "not_before": case.not_before,
            "live": None
            if case.target is None
            else {
                "target": case.target,
                "slot": case.blocks[case.target].slot,
                "onset": case.onset(case.target),
                "hash": case.blocks[case.target].hash.hex(),
                "parent": case.blocks[case.target - 1].hash.hex(),
                "lead_s": lead,
                "fetched_before_onset_s": early,
            },
        },
        "outcome": outcome(
            case,
            tip_hash,
            rejections,
            connected,
            alive,
            _last_line(text),
            drops,
            early_drops,
            other_drops,
            early,
        ),
        "verdict": verdict,
        "reason": reason,
        "start": start,
        "end": _utc(),
    }
    short = short_lead(case, lead)
    if short:
        result["verdict"] = result["outcome"]["verdict"] = "void"
        result["reason"] = result["outcome"]["reason"] = short
        verdict, reason = "void", short
    events.add("verdict", verdict=verdict, reason=reason, outcome=result["outcome"]["verdict"])
    events.close()
    (d / "result.json").write_text(json.dumps(result, indent=1, sort_keys=True) + "\n")
    return result


# ---------------------------------------------------------------------------
# The judge: summary.json and marks.json for the battery step
# ---------------------------------------------------------------------------

_RANK = {"pass": 0, "void": 1, "fail": 2}
#: A case's status in the summary: the step passes with expected-before-C2 and
#: expected-pending rows.
STATUSES = ("pass", "tip-only", "expected-before-C2", "expected-pending", "void", "fail")


#: A Haskell class vibe's log can only state in its own words, per case
#: (M7.3.8; coordinator ruling 2026-12-30): ``case: (vibe's text, Haskell's
#: needle)``. aligned_valid_flags_dup's IsValid indices make
#: cardano-ledger's ``alignedValidFlags`` call ``Seq.replicate`` with a
#: negative count (eras/alonzo/impl/src/Cardano/Ledger/Alonzo/BlockBody/
#: Internal.hs:284-291, Seq.replicate at 287 and 289, called from the decoder
#: at 233; cardano-ledger at the vendored pin 8af7a3a9), and
#: GHC's ErrorCall text is Haskell's only trace of it; vibe's port logs
#: ``alignedValidFlags: Seq.replicate -1``. The gap entry is
#: docs/specs/gaps/networking.md, "IsValid indices are not ascending". The
#: mapping applies to that case only, and only where the tip and the drops
#: agree too (:func:`_tip_status`).
NEEDLE_EQUIVALENTS: dict[str, tuple[str, str]] = {
    "aligned_valid_flags_dup": (
        "alignedValidFlags: Seq.replicate",
        "replicate takes a nonnegative integer argument",
    ),
}


def _equivalent(h: dict[str, Any], v: dict[str, Any]) -> tuple[str, str] | None:
    """The case's :data:`NEEDLE_EQUIVALENTS` entry, when vibe's log showed its
    text and Haskell's showed the needle it stands for.
    """
    eq = NEEDLE_EQUIVALENTS.get(str(h.get("case")))
    if eq is None or h.get("case") != v.get("case"):
        return None
    said = ((v.get("observed") or {}).get("equivalents") or {}).get(eq[0])
    return eq if said and eq[1] in rejection_classes(h) else None


def _rescan_equivalent(v: dict[str, Any], log: Path, name: str) -> None:
    """Count the case's :data:`NEEDLE_EQUIVALENTS` text in a vibe record that
    predates ``observed.equivalents`` (from its victim.log, when kept).
    """
    obs = v.setdefault("observed", {})
    if obs.get("equivalents") is None and log.is_file():
        obs["equivalents"] = scan_log(
            log.read_text(errors="replace"), (NEEDLE_EQUIVALENTS[name][0],)
        )


def rejection_classes(r: dict[str, Any]) -> list[str]:
    """The case's needles a victim's log showed, but the disconnect needle:
    the class of its rejection. The disconnect needle is Haskell's trace
    form of the ChainSync client's exception, which vibe logs its own way
    (the drop itself is compared).
    """
    disc = (r.get("expect") or {}).get("disconnect")
    seen = (r.get("observed") or {}).get("needles") or {}
    return sorted(k for k, n in seen.items() if n and k != disc)


def _results(d: Path) -> dict[str, dict[str, Any]]:
    out = {}
    for p in sorted((d / "cases").glob("*/result.json")):
        r = json.loads(p.read_text())
        out[r["case"]] = r
    return out


def compare(
    h: dict[str, Any] | None,
    v: dict[str, Any] | None,
    vibe_ran: bool,
    before_c2: bool,
    pending: str = "",
    landed: frozenset[str] | set[str] = frozenset(),
) -> tuple[str, str]:
    """A case's status from Haskell's result and vibe's: ``(status, reason)``.

    ``pending`` is the case's pending module (``Case.pending``); ``landed`` the
    modules the judge is told have landed. A pending module not landed turns
    a vibe adoption of what Haskell rejects into ``expected-pending``; once
    landed, the case is judged by the rules below it.
    """
    if h is None:
        return "void", "haskell: no result (the case did not run)"
    if h.get("verdict") != "pass":
        return h.get("verdict", "void"), f"haskell: {h.get('reason')}"
    short = reach(h)
    if short:
        return "void", f"haskell: {short}"
    ho = h.get("outcome") or {}
    if not vibe_ran:
        return "pass", f"haskell: {h.get('reason')}"
    if v is None:
        return "void", "vibe: no result (the case did not run)"
    vo = v.get("outcome") or {}
    if vo.get("verdict") == "void":
        return "void", f"vibe: {vo.get('reason')}"
    # A wait case (M7.3.8i) compares whether each victim fetched the target
    # before its slot's onset: Haskell's client holds a near-future header.
    wait = bool((h.get("expect") or {}).get("wait"))
    hurried = wait and ho.get("early_fetch") is False and bool(vo.get("early_fetch"))
    # A live case's tips compare by role (each victim had its own target).
    tk = "tip_role" if "tip_role" in ho and "tip_role" in vo else "tip"
    same = (
        vo.get("verdict") == ho.get("verdict")
        and vo.get(tk) == ho.get(tk)
        and (not wait or bool(vo.get("early_fetch")) == bool(ho.get("early_fetch")))
    )
    says = (
        f"haskell {ho.get('verdict')} at {ho.get('tip_name')}, "
        f"vibe {vo.get('verdict')} at {vo.get('tip_name')}"
    )
    # A dropped connection is something a peer sees, so it is compared on
    # every case, beside the tip (M7.3.8h).
    hd, vd = _drops(ho), _drops(vo)
    if any(hd) or any(vd):
        says += "; " + _drops_said("haskell", hd) + ", " + _drops_said("vibe", vd)
    if wait:
        says += (
            f"; haskell fetched the target {'early' if ho.get('early_fetch') else 'on time'}, "
            f"vibe {'early' if vo.get('early_fetch') else 'on time'}"
        )
    dropped = _drop_status(hd, vd, (h.get("expect") or {}).get("stage", ""), landed)
    if dropped is not None and dropped[0] == "fail":
        return "fail", f"{says} ({dropped[1]})"
    status, why = _tip_status(
        h,
        v,
        ho,
        vo,
        same,
        says,
        before_c2,
        pending,
        landed,
        hurried,
        drops_agree=dropped is None,
    )
    if dropped is not None and status in ("pass", "tip-only"):
        return dropped[0], f"{says} ({dropped[1]})"
    return status, why


#: The pending module of a drop Haskell's ChainSync client makes and vibe
#: does not (VNODE-574): the client's header validation, and its
#: checkKnownInvalid and invalidBlockRejector (Client.hs:1652-1692,
#: 2103-2150), which refuse a peer that serves an invalid block.
DISCONNECT_MODULE = "M7.7.13"
#: The case stages where that client check is what drops the peer. A
#: decode-stage drop is the codec's (a malformed message), not the client's.
CLIENT_DROP_STAGES = frozenset({"header", "fetch", "ledger"})


def _drops(o: dict[str, Any]) -> tuple[bool, bool, bool]:
    """Whether a victim dropped the injector: after the trigger header, over
    the invalid block before it, and with no invalid header to tie it to.
    """
    return (
        bool(o.get("disconnected")),
        bool(o.get("dropped_early")),
        bool(o.get("dropped_other")),
    )


def _drops_said(who: str, d: tuple[bool, bool, bool]) -> str:
    when = [
        w
        for w, x in zip(
            ("after the trigger header", "over the invalid tip itself", "with no invalid header"),
            d,
            strict=True,
        )
        if x
    ]
    return f"{who} dropped the connection {' and '.join(when)}" if when else f"{who} kept it"


def _drop_status(
    hd: tuple[bool, bool, bool], vd: tuple[bool, bool, bool], stage: str, landed: Any
) -> tuple[str, str] | None:
    """The disconnect part of a comparison: ``None`` when both victims did the
    same. vibe dropping where Haskell kept the connection fails (Haskell's
    pipelining forgives an invalid candidate tip, Client.hs:2145-2152); vibe
    keeping what Haskell's ChainSync client drops is pending
    :data:`DISCONNECT_MODULE` until it lands, and fails otherwise.
    """
    if hd == vd:
        return None
    if any(v and not h for h, v in zip(hd, vd, strict=True)):
        return "fail", "vibe dropped the connection where haskell did not"
    if stage in CLIENT_DROP_STAGES and DISCONNECT_MODULE not in landed:
        return "expected-pending", (
            f"haskell's chain-sync client dropped the peer; pending {DISCONNECT_MODULE}: "
            "must pass once it lands"
        )
    if stage in CLIENT_DROP_STAGES:
        return (
            "fail",
            f"haskell dropped the peer and vibe kept it, with {DISCONNECT_MODULE} landed",
        )
    return "fail", f"haskell dropped the peer at the {stage or 'chain'} stage and vibe kept it"


def _tip_status(
    h: dict[str, Any],
    v: dict[str, Any],
    ho: dict[str, Any],
    vo: dict[str, Any],
    same: bool,
    says: str,
    before_c2: bool,
    pending: str,
    landed: Any,
    hurried: bool = False,
    drops_agree: bool = True,
) -> tuple[str, str]:
    """The tip and rejection part of :func:`compare` (``hurried``: vibe
    fetched a wait case's target before the onset Haskell waited for).
    """
    if same:
        # Haskell's tip is only vibe's answer if vibe met the whole case: a
        # run that stopped before the last phase, or before the crafted
        # header went out, kept the parent without being asked (void, not
        # pass). A disagreement is judged below whatever vibe was served.
        short = reach(v)
        if short:
            return "void", f"vibe: {short} ({says})"
        hob, vob = h.get("observed") or {}, v.get("observed") or {}
        if hob.get("invalid_header_sent") and vob.get("invalid_header_sent") is False:
            return "void", f"vibe: never served the case's invalid header ({says})"
        # The class of a rejection is compared too: both victims must name the
        # same constructors (vibe's errors carry Haskell's constructor names).
        # Where vibe's log names none, the agreement is on verdict and tip only,
        # and the status says so instead of passing.
        if ho.get("verdict") == "rejected":
            hc, vc = rejection_classes(h), rejection_classes(v)
            eq = _equivalent(h, v) if hc and vc != hc and drops_agree else None
            if eq is not None:
                vc = sorted({*vc, eq[1]})
                says += f"; vibe's {eq[0]!r} stands for haskell's {eq[1]!r} (NEEDLE_EQUIVALENTS)"
            if hc and vc != hc:
                if not vc:
                    return "tip-only", (
                        f"{says}; haskell rejected with {', '.join(hc)}, "
                        "vibe's log names no rejection class"
                    )
                return "fail", (
                    f"{says}, but haskell rejected with {', '.join(hc)}, vibe with {', '.join(vc)}"
                )
        return "pass", says
    adopted_rejected = vo.get("verdict") == "adopted" and ho.get("verdict") == "rejected"
    # Fetching a block Haskell waits for is excused like an adoption of what
    # Haskell rejects, and only while the case's pending module has not landed.
    if hurried and pending and pending not in landed:
        return "expected-pending", says + f" (pending {pending}: must pass once it lands)"
    # A case with a pending module: its rejection is must-pass only once that
    # module lands (Case.pending; dup_header_repeat waits for M7.7.13, the
    # chain-sync client's header validation, which comes after the C2 train).
    if pending and pending not in landed and adopted_rejected:
        return "expected-pending", says + f" (pending {pending}: must pass once it lands)"
    # Only a header-stage case is excused: C2 brings chain-sync header validation
    # to vibe's live path (milestones.md, the M7.7.13 row). An adoption at the
    # fetch, decode or ledger stage, or a chain-selection difference on an
    # accept case, is a real disagreement before C2 too.
    stage = (h.get("expect") or {}).get("stage")
    if before_c2 and stage == "header" and adopted_rejected:
        return "expected-before-C2", says + " (vibe validates headers live only after C2)"
    return "fail", says + (f" (vibe: {vo.get('reason')})" if vo.get("reason") else "")


def _brief(r: dict[str, Any] | None) -> dict[str, Any] | None:
    if r is None:
        return None
    return {k: r.get(k) for k in ("verdict", "reason", "outcome", "observed", "start", "end")}


def judge(
    out: Path,
    expected: list[str] | None = None,
    victims: list[str] | None = None,
    before_c2: bool = True,
    landed: list[str] | None = None,
    pending: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Read every victim's ``out/<victim>/cases/<case>/result.json`` (a bare
    ``out/cases`` is Haskell's, the M7.3.8 layout); write ``summary.json`` and
    ``marks.json``.

    ``victims`` are the victims that should have run (default: those with a
    directory). ``landed`` names the modules that have landed (``--landed``);
    ``pending`` maps case names to their pending module (from the case file,
    ``--cases``); a case it does not name takes the ``pending`` its results
    recorded. Returns ``(exit code, summary)``: 0 every case passed or is
    tip-only, expected-before-C2 or expected-pending, 1 any failed, 2 none failed but
    some are void (a case listed in ``expected`` with no result is void).
    """
    done = frozenset(landed or ())
    hdir = out / "haskell" if (out / "haskell").is_dir() else out
    haskell = _results(hdir)
    vibe_ran = (out / "vibe").is_dir() or "vibe" in (victims or [])
    vibe = _results(out / "vibe") if (out / "vibe").is_dir() else {}
    names = list(dict.fromkeys([*(expected or []), *haskell, *vibe]))
    if not names:
        doc: dict[str, Any] = {"verdict": "void", "reason": "no case ran"}
        (out / "summary.json").write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
        (out / "marks.json").write_text("{}\n")
        return 2, doc
    cases: dict[str, Any] = {}
    for n in names:
        h, v = haskell.get(n), vibe.get(n)
        if v is not None and n in NEEDLE_EQUIVALENTS:
            _rescan_equivalent(v, out / "vibe" / "cases" / n / "victim.log", n)
        src = h or v or {}
        if pending is not None and n in pending:
            pend = pending[n] or ""
        else:
            pend = (src.get("expect") or {}).get("pending") or ""
        status, reason = compare(h, v, vibe_ran, before_c2, pend, done)
        cases[n] = {
            "module": src.get("module"),
            "findings": src.get("findings"),
            "what": src.get("what"),
            "expect": src.get("expect"),
            "pending": pend or None,
            "status": status,
            "pass": status == "pass",
            "reason": reason,
            "haskell": _brief(h),
            "vibe": _brief(v),
        }
    counts = {k: sum(c["status"] == k for c in cases.values()) for k in STATUSES}
    worst = "fail" if counts["fail"] else "void" if counts["void"] else "pass"
    bad = [f"{n}: {c['reason']}" for n, c in cases.items() if c["status"] in ("fail", "void")]
    doc = {
        "verdict": worst,
        "reason": ", ".join(f"{counts[k]} {k}" for k in STATUSES)
        + (f" ({'; '.join(bad)})" if bad else ""),
        "counts": counts,
        "victims": ["haskell", *(["vibe"] if vibe_ran else [])],
        "before_c2": before_c2,
        "landed": sorted(done),
        "oracle": "haskell",
        "detail": cases,
    }
    marks = {}
    for n, c in cases.items():
        runs = [r for r in (c["haskell"], c["vibe"]) if r]
        marks[n] = {
            "start": min((r["start"] for r in runs if r.get("start")), default=None),
            "end": max((r["end"] for r in runs if r.get("end")), default=None),
            "verdict": c["status"],
        }
    (out / "summary.json").write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
    (out / "marks.json").write_text(json.dumps(marks, indent=1, sort_keys=True) + "\n")
    return {"pass": 0, "fail": 1, "void": 2}[worst], doc


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _module_id(s: str) -> str:
    """``--landed``'s value: a plan module ID exactly as a case's ``pending``
    spells it. A misspelt one (``m7.7.13``, ``M7.7.13,``) would match no case
    and silently keep its rejection expected-pending, so it is refused.
    """
    if not _MODULE_ID.fullmatch(s):
        raise argparse.ArgumentTypeError(f"{s!r} is not a module ID such as M7.7.13")
    return s


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m vibe.tools.devnet.injector")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="serve one case until interrupted")
    s.add_argument("--cases", type=Path, required=True)
    s.add_argument("--case", required=True)
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=3001)
    s.add_argument("--events", type=Path)
    r = sub.add_parser("run", help="run cases against fresh victims of one kind")
    r.add_argument("--cases", type=Path, required=True)
    r.add_argument("--env", type=Path, required=True, help="the chain's genesis directory")
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--only", nargs="*", default=[])
    r.add_argument("--timeout", type=float, default=150.0)
    r.add_argument("--victim", choices=VICTIMS, default="haskell")
    r.add_argument(
        "--node",
        help="the victim's command up to `run` (default: cardano-node, or this "
        "interpreter's -m vibe.cardano.node for vibe)",
    )
    j = sub.add_parser("judge", help="write summary.json and marks.json; exit 0/1/2")
    j.add_argument("--out", type=Path, required=True)
    j.add_argument("--expect", nargs="*", default=[])
    j.add_argument("--victims", nargs="*", default=[], choices=VICTIMS)
    j.add_argument(
        "--after-c2",
        action="store_true",
        help="no expected-before-C2: a vibe that adopts what Haskell rejects fails",
    )
    j.add_argument(
        "--landed",
        action="append",
        default=[],
        type=_module_id,
        metavar="MODULE",
        help="a pending module that has landed (repeatable): its cases are judged, "
        "not expected-pending",
    )
    j.add_argument(
        "--cases",
        type=Path,
        help="the case file whose pending modules the judge uses (default: those "
        "the results recorded)",
    )
    ls = sub.add_parser("list", help="print the case names")
    ls.add_argument("--cases", type=Path, required=True)
    lc = sub.add_parser("live-cases", help="write the live case file of a forged chain")
    lc.add_argument("--chain", type=Path, required=True, help="block_chain.py's --out")
    lc.add_argument("--out", type=Path, required=True)
    rs = sub.add_parser("run-scenario", help="serve a scheduled-peer scenario to a Haskell victim")
    rs.add_argument("--chains", type=Path, required=True, help="block_chain.py's output")
    rs.add_argument("--scenario", type=Path, required=True)
    rs.add_argument("--out", type=Path, required=True)
    rs.add_argument("--port", type=int, default=3101, help="the first peer's port")
    rs.add_argument("--node", help="the victim's command up to `run` (default: cardano-node)")
    rs.add_argument("--cli", help="cardano-cli (default: cardano-cli)")
    js = sub.add_parser("judge-scenario", help="re-judge a saved scenario run; exit 0/1/2")
    js.add_argument("--run", type=Path, required=True, help="the run's directory (run.json)")
    js.add_argument("--scenario", type=Path, required=True)
    cs = sub.add_parser("check-scenario", help="load a scenario and print its plan on chains")
    cs.add_argument("--scenario", type=Path, required=True)
    cs.add_argument("--chains", type=Path)
    a = ap.parse_args(argv)

    if a.cmd in ("run-scenario", "judge-scenario", "check-scenario"):
        from vibe.tools.devnet import scenario

        run = {"run-scenario": scenario.main_run, "judge-scenario": scenario.main_judge}
        return run.get(a.cmd, scenario.main_check)(a)
    if a.cmd == "live-cases":
        doc = live_case_file(a.chain)
        a.out.write_text(json.dumps(doc, indent=1) + "\n")
        CaseFile.load(a.out)  # refuse a file the run would refuse
        print(f"{len(doc['chain'])} blocks, cases {[c['name'] for c in doc['cases']]}")
        return 0

    if a.cmd == "list":
        print("\n".join(CaseFile.load(a.cases).cases))
        return 0
    if a.cmd == "judge":
        pend = None
        if a.cases is not None:
            pend = {n: c.pending for n, c in CaseFile.load(a.cases).cases.items()}
        code, doc = judge(
            a.out, a.expect, a.victims, before_c2=not a.after_c2, landed=a.landed, pending=pend
        )
        print(doc["verdict"], doc["reason"])
        return code
    cf = CaseFile.load(a.cases)
    if a.cmd == "serve":

        async def _serve() -> None:
            ev = Events(a.events)
            case = resolve_live(cf.cases[a.case], time.time())
            _inj, server = await serve(case, cf.network_magic, a.host, a.port, ev)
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
    node = a.node or (
        f"{sys.executable} -m vibe.cardano.node" if a.victim == "vibe" else "cardano-node"
    )
    rc = RunConfig(env_dir=a.env.resolve(), victim=a.victim, node=node, timeout_s=a.timeout)

    async def _run() -> None:
        for i, n in enumerate(names):
            rc.port = 3001 + 2 * i  # a fresh port pair per case: no TIME_WAIT reuse
            res = await run_case(cf, n, a.out / "cases", rc)
            o = res["outcome"]
            print(
                f"{a.victim} {n}: {o['verdict']} at {o['tip_name']} "
                f"(check {res['verdict']}: {res['reason']})",
                flush=True,
            )

    asyncio.run(_run())
    return 0


if __name__ == "__main__":
    sys.exit(main())
