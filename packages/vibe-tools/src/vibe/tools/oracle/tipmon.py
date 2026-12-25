"""Devnet tip monitor: acceptance criterion 7, measured fail-closed (m7.0.7, m7.0.7b).

Implements :class:`vibe.tools.oracle.types.TipMonitor`. Criterion 7 asks that
vibe "agrees on tip selection to within a generous 2160 slots for the
entirety of that 10 days" with the Haskell node. The monitor watches every
node and scores each round (every ``interval`` seconds, default 1) for each
pair of nodes. How it reads the nodes gives the round rule: the ancestry rule
(every node followed over chain-sync) or the sampled rule (m7.0.7 tips).
Under the ancestry rule each round gets two judgements, the window judgement
(criterion 7's own wording) and the strict one (exact ancestry, a
diagnostic); ``--rule`` picks the one that decides the verdict ("Verdict").

The tip monitor judges tip selection only. Block and transaction validity
are judged by the 0.9 and 0.11 differentials against the Haskell oracle, not
here.

The ancestry rule (m7.0.7b, VNODE-643; the default)
---------------------------------------------------

Every node, Haskell and vibe alike, is followed over node-to-node chain-sync
by a :class:`~vibe.tools.oracle.tipmon_follow.Follower` (``NAME=KIND:n2n:HOST:PORT``):
handshake (versions 14 and 15, initiator-only), ``MsgFindIntersect``, then
``MsgRequestNext`` with ``MsgRollForward``, ``MsgRollBackward`` and
``MsgAwaitReply``, plus the keep-alive client, as a Haskell chain-sync client
does. Each follower keeps that node's chain as headers (point = slot and
header hash, the hash computed by the monitor as Blake2b-256 of the header
bytes), bounded to the 2160-slot window, and checks that each header extends
it (prev hash, block number, slot) and that every rollback lands on it. The
wire formats and their Haskell sources are in that module's docstring.

A round snapshots every follower at once: its head (the tip of the followed
chain) or its failure, and the headers it added since the last round.
``samples.jsonl`` stores both (``"format": 2`` lines with ``"headers"``), so
``replay`` rebuilds the same chains.

The window judgement (criterion 7; ``--rule window``, the default)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

For a pair of nodes A and B with heads ``a`` and ``b``, walk both heads'
parents (prev hashes) down to the point where the two followed chains meet,
their most recent common ancestor (:meth:`AncestryEvaluator.common_ancestor`).
The pair is **within the window** when both heads are at most
``window_slots`` (2160) slots above that ancestor, inclusive. One head may
descend from the other, or the two may be on two chains: a slot battle (two
blocks at one height) or a partition whose two sides each forged agrees for
as long as both sides stay within 2160 slots of the fork point, and fails as
``outside_window`` once a head is more than 2160 slots above it. Genesis is a
common ancestor of everything (slot 0): a node still at genesis agrees with
a head up to 2160 slots up, and is ``outside_window`` beyond. A walk that
meets a header no follower delivered fails closed (``unknown_ancestry``).
The walk never goes more than the window below the higher head.

Start-up: each node is judged from its first reachable round: the first in
which it has a head, or fails with anything but a node not up yet
(``STARTUP_KINDS``: ``unreachable``, ``timeout``, ``syncing``). A node that
answers wrongly (``invalid_header``, ``protocol``, ``handshake``,
``no_intersection``, ...) has been reached, so that round is judged, its
failure. Earlier rounds of its pairs are ``not_started`` and are
not judged, until ``--startup-timeout`` (default 120 s) has passed since the
first round; from then on a node not yet reachable is judged, each round its
failure. A node that is never reachable, or first reachable only after the
timeout, fails the run (the verdict's ``startup:`` reasons). After a node's
first reachable round every failure counts as under the strict judgement
(``unreachable``, ``timeout``, ...). ``unconfirmed`` (below) is reported as a
diagnostic count: a vibe head on top of the Haskell chain that no Haskell
node adopted is within the window, and whether that block was valid is the
0.9/0.11 differentials' question. But a vibe tip no Haskell node adopts is a
tip disagreement, allowed to last at most the window: per vibe node, an
unconfirmed episode runs from its first round with an unconfirmed head
through every later round until one whose head is confirmed (a round with
no vibe head neither begins nor ends it), and its length is the latest
Haskell tip slot (the highest Haskell head of the round) minus that slot
when the episode began. While an episode is longer than ``window_slots``
(2160 still within) every pair of that vibe node fails as
``unconfirmed_too_long``, so a vibe node that keeps one block the Haskell
nodes rejected on top of their tip fails once their chain has grown 2160
slots past it.

The strict judgement (``--rule strict``; a diagnostic)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Every round is judged, start-up included. For a pair of nodes A and B with
heads ``a`` and ``b``:

* ``a`` and ``b`` are the same block, or one is genesis: the pair is on one
  chain;
* otherwise the head in the lower slot must be an ancestor of the other: walk
  the higher head's parents (prev hashes) down to the lower head's slot. Two
  different heads in one slot, or a walk that passes the lower slot without
  meeting the lower head, are two chains: ``diverged``. So is a walk that
  meets a header the monitor never received (no follower delivered it);
* ``|slot(a) - slot(b)| > window_slots`` (2160) with no proof of two chains
  is ``slot_distance``;
* each ``diverged`` pair records its proof, ``evidence``: ``same_slot``,
  ``fork`` (the walk passed the lower slot) or ``unknown`` (a header on the
  walk never arrived), counted as ``diverged_evidence``;
* vibe is the node under test, so a vibe head must also be on a Haskell
  node's followed chain: some Haskell node's head, in a round up to ``grace``
  seconds after this one (default 10 s), is that block or descends from it.
  Otherwise the round is ``unconfirmed``: without the check a vibe head that
  extends the Haskell tip with blocks no Haskell node ever adopted (a block
  the Haskell nodes rejected, or garbage) would be on one chain with every
  Haskell node. The lookahead lets a block vibe forged reach the Haskell
  nodes;
* else the pair agrees.

This is exact ancestry of the followed chains: one node a few blocks behind
another is on its chain (agreement), a burst of blocks is never a
divergence (each follower holds every header, whatever the round timing),
and a fork (two blocks at one height, or a partition) is ``diverged`` for as
long as each node's head is not on the other's chain. Rounds see heads, so
a fork settled between two rounds (a slot battle resolved within a second)
diverges no round; the summary's ``forks`` lists every block number at which
the monitor received two headers, whether a round saw the fork or not. A follower lags its
node only by the time a header takes to arrive; one whose node announces a
tip that is not on the followed chain for longer than ``--probe-timeout`` is
``lagging``. A Haskell node's head may run one pipelined (tentative) header
ahead of the tip it announces; that is at the tip (``tipmon_follow``).

The sampled rule (m7.0.7, ``format`` 1 samples)
-----------------------------------------------

Kept for nodes read with ``cli`` or ``ping`` and for replaying the stored
m7.0.7 runs (``infra/devnet/results/m7.0.7``, samples without ``"format"``).
Every ``interval`` seconds it reads the tip of every node, all nodes at once:

* a Haskell node with ``cardano-cli query tip`` over its N2C socket
  (cardano-cli 11.7.0.0, the 11.2.4 release; output shape recorded in
  ``tests/conformance/toolbox/recorded/query-tip*.json``);
* vibe-node with ``cardano-cli ping --mode tip`` over N2N chain-sync. Ping's
  tip mode sends ``MsgFindIntersect []`` and reports the ``Tip`` of the
  ``MsgIntersectNotFound`` answer (``chainSyncClient``,
  vendor/ouroboros-network/cardano-diffusion/ping/Cardano/Network/
  Ping.hs:790-826; genesis is reported as slot 0, empty hash, block 0 at
  :813).

Ping prints hashes with ``hexStr`` (Ping.hs:530-531), which does not zero-pad
bytes, so every tip is compared in that rendering (``ping_hex_str`` of the
cli's hash) together with its slot and block number.

Sampled agreement
~~~~~~~~~~~~~~~~~

Each node has a history of the distinct tips it reported: (slot, blockNo,
hash) and when it was first seen. It is bounded to the window: entries more
than ``window_slots`` slots below the node's own tip are dropped, because no
pair within the slot window can match them. For a round at time ``t`` and a
pair of nodes A and B, the pair **agrees** when

* A's tip is in B's history or B's tip is in A's history (or they are the
  same tip, or one of them is genesis, the ancestor of every chain), and
* ``|slot(A) - slot(B)| <= window_slots`` (2160).

The history includes tips first seen up to ``grace`` seconds after ``t``
(default 10 s). Nodes are sampled one after the other within a round and a
devnet block arrives every few seconds, so a node that is one block behind
may be sampled at a block its peer passed between two rounds; it reports
the peer's tip a moment later. Without the lookahead those rounds would be
false divergences. Agreement found only through the lookahead is counted
separately (``match.lookahead``).

A match in the history or the lookahead is void when there is fork
evidence: up to the round, the other node's latest report at the tip's block
number is a different block. Two blocks at one height are two chains. This
matters when a short fork resolves within the lookahead: the node that loses
switches to the winner's chain and then reports the winner's tip, which
would otherwise score the forked rounds as agreement (devnet run B, the
partition: four such rounds). Only reports up to the round count as
evidence, so a node that is merely behind is not judged by the block it
forges later.

vibe is the node under test, so a match of a vibe tip also needs the tip
vouched for: some Haskell node reported it (history or lookahead), or vibe
is behind and reaches the Haskell tip after the round, within the lookahead
(a relay sampled at a block the Haskell nodes passed between two samples).
Otherwise "the Haskell tip is in vibe's history" would accept any vibe tip,
garbage included, at a height the Haskell nodes did not report: ahead of
them, or a fall back to an unseen old block. A ping tip with an empty hash
but a non-zero slot or block, or a hash that cannot be 32 bytes, is a
``parse`` failure, not genesis. Round times come from a monotonic clock
(``steady_clock``) and never go back, so a wall-clock step cannot reorder
the evidence.

The rule sees sampled tips, not chains. A node that passes its peer's tip
between two samples, while the peer passes its own (a burst of blocks), is
reported as diverged although there is one chain: a false divergence. It
cannot see a fork whose other block at the same height it never sampled.
Two cases follow, both bounded by the slot window (and, for a stuck node,
the watchdog): a node left on a tip its peer reported and then abandoned
for a longer fork whose block at that height was never sampled (the peer
went X, then Y at the next height with a parent other than X) still
matches through the history; and a vibe tip that a Haskell node skipped
between samples, reached by vibe on a short fork it then leaves for the
Haskell tip within the lookahead, matches as catching up. Exact ancestry
needs headers: the ancestry rule above.

Pairs (both rules)
------------------

vibe against each Haskell node, and the two Haskell nodes against each other
(the control). A round agrees for vibe only if vibe agrees with every
Haskell node.

Fail closed
-----------

A node that cannot be read is a failure, never agreement. Under the ancestry
rule a node's failure is its follower's (``tipmon_follow``): ``unreachable``,
``timeout`` (no handshake, intersection, chain-sync or keep-alive answer in
time; keep-alive every second with ``--probe-timeout`` to answer, so a paused
node is a timeout within seconds), ``handshake``, ``protocol``,
``invalid_header``, ``rollback``, ``no_intersection``, ``syncing`` and
``lagging``; a pair of read heads fails as ``diverged``, ``slot_distance`` or
``unconfirmed`` (strict) and as ``outside_window``, ``unknown_ancestry`` or
``unconfirmed_too_long`` (window). vibe is the node under test and may fail chain-sync in any
of these ways: each is a classified failure of its rounds, and the follower
reconnects, so it never stops the monitor. ``missing`` (below) applies too.
Under the sampled rule the kinds are:

* ``unreachable``: cardano-cli could not run or exited non-zero (no socket,
  connection refused, handshake refused, DNS failure of a stopped container);
* ``timeout``: no answer within ``--probe-timeout`` (default 5 s, the
  watchdog's ``queryTimeoutMicros``, ChainWatchdog.hs:166-169), e.g. a
  paused node that accepts the connection and never answers;
* ``parse``: the output has no tip;
* ``missing``: the monitor itself fell behind (a gap between rounds of more
  than ``2 x interval + probe timeout``; each skipped round is a failure), or
  a configured node has no sample in a round;
* ``diverged``: both tips read, neither in the other's history;
* ``slot_distance``: in history, but more than ``window_slots`` apart.

Verdict
-------

``summary.json``'s ``verdict`` judges the run under ``verdict_rule``, and it
needs vibe to have produced something. A run with nothing to disagree with
is not agreement. ``--rule window`` (the default, pending Elder's
confirmation) lets the window judgement decide: it is criterion 7's own
wording ("to within a generous 2160 slots"). ``--rule strict`` lets the
strict judgement decide; no honest devnet passes it (a 15-minute Haskell-only
soak failed it on start-up rounds and slot battles), so it is a diagnostic.
``verdicts`` holds the verdict under each judgement whichever decides, and a
sampled run (format 1, no headers) has only the strict one (``verdict_rule``
is then ``strict`` and ``window`` is ``null``). The fields:

* ``run``: ``"vibe"`` (the default, vibe is under test) or
  ``"haskell-control"``, a Haskell-only control run declared with
  ``--haskell-control``. A control run monitors no vibe node (one is refused);
* ``vibe_observed``: every monitored vibe node reported a tip past genesis in
  a judged round. A vibe node that only ever reports genesis agrees with
  every Haskell tip within the slot window (genesis is the ancestor of every
  chain), so agreement alone does not show that vibe followed the chain;
* ``vibe_agreed``, ``control_agreed``: every judged round of the class agreed
  under the verdict rule (``None``: the class has no pair; under the window
  rule a round is judged once one of its class's pairs has started);
* ``watchdog_ok``: no stall trip;
* ``ok``: for a vibe run, a vibe node is monitored, ``vibe_observed`` and
  ``vibe_agreed`` are true and neither the control nor the watchdog failed.
  A run with no vibe node, no judged vibe round or no vibe tip past genesis
  fails closed. For a control run, ``control_agreed`` and ``watchdog_ok``
  are true; it says nothing about vibe. In both kinds of run every Haskell
  node must also report a tip past genesis in a judged round (two nodes at
  genesis agree with each other, and without a horizon no watchdog runs).
  Under the window rule every node must also have been reachable within
  the start-up timeout;
* ``reasons``: why ``ok`` is false, one line per failed condition (empty when
  ``ok``).

Stall watchdog (``Testnet.ChainWatchdog``)
------------------------------------------

Per node, a port of ``chainStallWatchdog``
(vendor/cardano-node/cardano-testnet/src/Testnet/ChainWatchdog.hs:93-169):

* the horizon is ``chainForecastHorizon`` (:63-70): the stability window
  ``computeStabilityWindow k f = ceiling (3k / f)`` slots
  (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/
  StabilityWindow.hs:18-21) times the genesis slot length. Nodes can forge
  only while the wall-clock slot is at most that far past the chain tip;
* the stall timeout is ``chainStallTimeoutFromHorizon``: ``max 60 (2 x
  horizon)`` seconds (:75-76). ``Testnet.Status.Run`` uses the same number
  (cardano-testnet/src/Testnet/Status/Run.hs:111);
* the clock starts at ``max systemStart now`` (:102) and restarts only when
  the block number changes (any change, not only an increase; :113-121); a
  failed query or a genesis tip is no observation and keeps the clock running
  (:130-146). A trip is recorded when the clock reaches the stall timeout;
  it is re-armed by the next height change.

The devnet's ``k``, ``f`` and slot length come from its
``shelley-genesis.json`` (``--genesis``). Under the ancestry rule the
watchdog observes each round's followed head, so it trips on a chain that
stops growing; a failed follower is no observation, as a failed query is.

Output
------

``<out>/samples.jsonl``: one line per round, every node's tip or failure
(and, under the ancestry rule, ``"format": 2`` and the round's new headers,
``[hash, slot, block, prev hash]``).
``<out>/summary.json``: per pair, per class (``vibe``, ``control``) and per
time window: rounds, agreed, ratio, max slot distance, failures by kind,
divergence spans and watchdog trips (rewritten every minute, so a stopped
monitor leaves a summary). Summary ``format`` 2 (m7.0.7b) adds ``rule``
(``ancestry`` or ``sampled``) and, under the ancestry rule, each node's
``head_moves`` (rounds whose head advanced one block, several blocks at once,
or switched to a block that does not descend from the previous head).
``format`` 3 adds ``verdict_rule``, ``verdicts`` and ``window``: the window
judgement's ``startup`` (first round, timeout, each node's first reachable
round in seconds after it), ``classes``, ``pairs`` (each with
``not_started``, ``unconfirmed`` and ``max_depth``, the deepest common
ancestor in slots below a head), ``failures_by_kind``,
``unconfirmed_episodes`` (per vibe node: ``count``, ``max_slots`` and
``max_seconds`` of its unconfirmed episodes), ``spans`` and ``windows``. The top-level ``classes``, ``pairs``, ``spans``, ``windows``,
``forks`` and ``diverged_evidence`` stay the strict judgement's counts.
``replay`` recomputes a summary from a ``samples.jsonl``, optionally for a
time range, with the rule its lines were written for (``format`` 1 lines:
the sampled rule) and either verdict rule (``--rule``). The m7.0.13 soak report
embeds the summary (``memsampler report --tip-summary``).

This module, the follower and its CBOR module (``tipmon_cbor``) need only
the Python standard library (3.10 or later) and import no vibe-node code, so
the monitor runs in the devnet's toolbox image (``vibe-devnet-init``, python3 plus the
11.2.4 binaries) with ``PYTHONPATH`` at ``packages/vibe-tools/src``.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import signal
import socket
import subprocess
import sys
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from typing import Literal

from vibe.tools.oracle import tipmon_follow
from vibe.tools.oracle.toolbox import parse_ping_tip, parse_query_tip, ping_hex_str
from vibe.tools.oracle.types import PingTip, QueryTipOutput, TipAgreementReport

__all__ = [
    "DEFAULT_GRACE_S",
    "DEFAULT_INTERVAL_S",
    "DEFAULT_STARTUP_TIMEOUT_S",
    "FAILURE_KINDS",
    "GENESIS_TIP",
    "NOT_STARTED",
    "PROBE_TIMEOUT_S",
    "RUN_HASKELL_CONTROL",
    "RULE_ANCESTRY",
    "RULE_SAMPLED",
    "RULE_STRICT",
    "RULE_WINDOW",
    "RUN_VIBE",
    "STARTUP_KINDS",
    "SUMMARY_FORMAT",
    "VERDICT_RULES",
    "WINDOW_SLOTS",
    "AncestryEvaluator",
    "CliProbe",
    "Evaluated",
    "Evaluator",
    "FollowerPool",
    "Horizon",
    "NodeSample",
    "NodeSpec",
    "PairResult",
    "Round",
    "StallWatchdog",
    "Summary",
    "Tip",
    "TipMon",
    "Trip",
    "chain_forecast_horizon",
    "chain_stall_timeout",
    "compute_stability_window",
    "load_horizon",
    "main",
    "read_rounds",
    "replay",
    "steady_clock",
]

#: Acceptance criterion 7: tip selection agrees "to within a generous 2160 slots".
WINDOW_SLOTS = 2160
DEFAULT_INTERVAL_S = 1.0
DEFAULT_GRACE_S = 10.0
#: ``queryTimeoutMicros = 5_000_000`` (ChainWatchdog.hs:166-169).
PROBE_TIMEOUT_S = 5.0
#: Failure kinds of a pair or class round (see the module docstring).
FAILURE_KINDS = (
    "unreachable",
    "timeout",
    "parse",
    "missing",
    "diverged",
    "slot_distance",
    # m7.0.7b: the follower's own kinds and the ancestry rule's ``unconfirmed``.
    "handshake",
    "protocol",
    "invalid_header",
    "rollback",
    "no_intersection",
    "syncing",
    "lagging",
    "unconfirmed",
    # The window rule: the common ancestor is more than ``window_slots`` below
    # a head (or the walk passed that depth without meeting the other chain),
    # or a header on the walk never reached the monitor.
    "outside_window",
    "unknown_ancestry",
    # The window rule: a vibe node's head has been unconfirmed for longer than
    # ``window_slots`` slots of the Haskell tip (one unconfirmed episode).
    "unconfirmed_too_long",
)
#: A pair of the window judgement whose node has not had its first reachable
#: round yet (before the start-up timeout): not judged, never a failure kind.
NOT_STARTED = "not_started"
#: summary.json ``format``: 2 adds ``rule`` and ``nodes.*.head_moves`` (m7.0.7b);
#: 3 adds ``verdict_rule``, ``verdicts`` and the ``window`` judgement.
SUMMARY_FORMAT = 3
#: The agreement rules (module docstring).
RULE_ANCESTRY = "ancestry"
RULE_SAMPLED = "sampled"
#: The verdict rules (``--rule``; module docstring, "Verdict"): ``window`` is
#: criterion 7's own wording, ``strict`` (every judged round on one chain) is a
#: diagnostic. The default is ``window``, pending Elder's confirmation.
RULE_WINDOW = "window"
RULE_STRICT = "strict"
VERDICT_RULES = (RULE_WINDOW, RULE_STRICT)
#: A node not reachable this long after the first round fails the run (window rule).
DEFAULT_STARTUP_TIMEOUT_S = 120.0
#: The follower failures of a node not up yet (not listening, not answering,
#: not yet at its tip): the only failures before a node's first reachable
#: round that the window rule's start-up does not judge. Any other failure
#: is a node that answered wrongly, so it is its first reachable round.
STARTUP_KINDS = ("unreachable", "timeout", "syncing")
#: Keep-alive interval of the followers (seconds).
DEFAULT_KEEPALIVE_S = 1.0
#: Bounded lists in the summary (spans, trips).
_MAX_LISTED = 500
#: ``verdict.run`` of a normal run (vibe under test) and of a declared
#: Haskell-only control run (``--haskell-control``).
RUN_VIBE = "vibe"
RUN_HASKELL_CONTROL = "haskell-control"

NodeKind = Literal["haskell", "vibe"]
Method = Literal["cli", "ping", "n2n"]


# ---------------------------------------------------------------------------
# Tips and samples
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Tip:
    """A chain tip: slot, block number and the hash as ``hexStr`` renders it.

    ``hash == "0x"`` is genesis (Ping.hs:813; ``query tip`` omits slot, hash
    and block at genesis).
    """

    slot: int
    block: int
    hash: str

    @property
    def origin(self) -> bool:
        return self.hash == "0x"

    @property
    def key(self) -> tuple[int, int, str]:
        return (self.slot, self.block, self.hash)

    @classmethod
    def from_ping(cls, tip: PingTip) -> Tip:
        """Ping's tip; anything that is neither genesis nor a 32-byte hash is a parse failure.

        Ping decodes the hash as any ``ByteString`` (``HeaderHash
        ChainSyncBlock = ByteString``, Ping.hs:782) and prints genesis as
        slot 0, empty hash, block 0 (:813). An empty hash with a non-zero slot
        or block is therefore a malformed tip, not genesis, and a header hash
        (32 bytes) prints as 32 to 64 digits (``hexStr`` drops leading zeros
        of each byte, :530-531).
        """
        digits = tip.hash_hex[2:] if tip.hash_hex.startswith("0x") else None
        if digits == "":
            if tip.slot_no != 0 or tip.block_no != 0:
                raise ValueError(
                    f"ping tip has an empty hash at slot {tip.slot_no}, block {tip.block_no}"
                )
            return GENESIS_TIP
        if digits is None or not 32 <= len(digits) <= 64 or not _is_hex(digits):
            raise ValueError(f"ping hash {tip.hash_hex!r} is not a 32-byte hash")
        return cls(tip.slot_no, tip.block_no, tip.hash_hex)

    @classmethod
    def from_query(cls, out: QueryTipOutput) -> Tip:
        """``query tip``'s tip: genesis only when slot, hash and block are all absent."""
        if out.hash is None:
            if out.slot is not None or out.block is not None:
                raise ValueError("query tip has a slot or block but no hash")
            return GENESIS_TIP
        if out.slot is None or out.block is None:
            raise ValueError("query tip has a hash but no slot or block")
        if len(out.hash) != 32:
            raise ValueError(f"query tip hash has {len(out.hash)} bytes, not 32")
        return cls(out.slot, out.block, ping_hex_str(out.hash))

    def to_ping(self, rtt_s: float = 0.0) -> PingTip:
        digits = self.hash[2:]
        raw = b"" if self.origin else (bytes.fromhex(digits) if len(digits) == 64 else None)
        return PingTip(self.slot, self.hash, raw, self.block, rtt_s)


GENESIS_TIP = Tip(0, 0, "0x")
_HEX_DIGITS = frozenset("0123456789abcdef")


def _is_hex(digits: str) -> bool:
    return _HEX_DIGITS.issuperset(digits)


@dataclass(frozen=True, slots=True)
class NodeSpec:
    """One monitored node: ``NAME=KIND:METHOD:TARGET``.

    ``cli`` targets are an N2C socket path, ``ping`` and ``n2n`` (the
    chain-sync follower) targets ``HOST:PORT``.
    """

    name: str
    kind: NodeKind
    method: Method
    target: str

    @classmethod
    def parse(cls, spec: str) -> NodeSpec:
        name, sep, rest = spec.partition("=")
        parts = rest.split(":", 2)
        if not sep or not name or len(parts) != 3 or not parts[2]:
            raise ValueError(f"node spec {spec!r} is not NAME=KIND:METHOD:TARGET")
        kind, method, target = parts
        if kind not in ("haskell", "vibe"):
            raise ValueError(f"node {name}: kind must be haskell or vibe, not {kind!r}")
        if method not in ("cli", "ping", "n2n"):
            raise ValueError(f"node {name}: method must be cli, ping or n2n, not {method!r}")
        if method in ("ping", "n2n") and not target.rpartition(":")[2].isdigit():
            raise ValueError(f"node {name}: {method} target must be HOST:PORT, not {target!r}")
        return cls(name, kind, method, target)  # type: ignore[arg-type]


@dataclass(frozen=True, slots=True)
class NodeSample:
    """One node's answer in one round: a tip, or a failure kind and detail."""

    tip: Tip | None
    error: str | None = None
    detail: str | None = None
    latency_s: float = 0.0
    #: Followers only: blocks between the followed head and the node's announced tip.
    lag: int | None = None

    def to_dict(self) -> dict[str, object]:
        d: dict[str, object] = {"latency_s": round(self.latency_s, 4)}
        if self.tip is not None:
            d.update(slot=self.tip.slot, block=self.tip.block, hash=self.tip.hash)
        else:
            d.update(error=self.error or "missing", detail=self.detail)
        if self.lag:
            d["lag"] = self.lag
        return d

    @classmethod
    def from_dict(cls, d: Mapping[str, object]) -> NodeSample:
        lat = float(d.get("latency_s", 0.0))  # type: ignore[arg-type]
        lag = d.get("lag")
        lag_i = int(lag) if lag is not None else None  # type: ignore[call-overload]
        if d.get("hash") is not None:
            tip = Tip(int(d["slot"]), int(d["block"]), str(d["hash"]))  # type: ignore[call-overload]
            return cls(tip, latency_s=lat, lag=lag_i)
        return cls(None, str(d.get("error") or "missing"), d.get("detail"), lat, lag_i)  # type: ignore[arg-type]


MISSING = NodeSample(None, "missing", "no sample for this node in the round")


@dataclass(frozen=True, slots=True)
class Round:
    """All nodes' samples taken at ``ts`` (epoch seconds, the round's start).

    ``format`` 2 rounds (the ancestry rule) also carry ``headers``: the
    headers the followers added since the previous round, each
    ``(hash, slot, block, prev hash or None)`` with hashes as ``0x`` and 64
    hex digits.
    """

    index: int
    ts: float
    samples: Mapping[str, NodeSample]
    tail: bool = False
    format: int = 1
    headers: tuple[tuple[str, int, int, str | None], ...] = ()

    def to_json(self) -> str:
        d: dict[str, object] = {
            "round": self.index,
            "ts": round(self.ts, 3),
            "nodes": {n: s.to_dict() for n, s in self.samples.items()},
        }
        if self.tail:
            d["tail"] = True
        if self.format != 1:
            d["format"] = self.format
            d["headers"] = [list(h) for h in self.headers]
        return json.dumps(d, sort_keys=True)

    @classmethod
    def from_dict(cls, d: Mapping[str, object]) -> Round:
        nodes = d["nodes"]
        assert isinstance(nodes, Mapping)
        fmt = int(d.get("format", 1))  # type: ignore[call-overload]
        if fmt not in (1, 2):
            raise ValueError(f"round {d.get('round')}: unknown samples format {fmt}")
        rows = d.get("headers") or []
        headers = tuple(
            (str(h), int(slot), int(block), None if prev is None else str(prev))
            for h, slot, block, prev in rows  # type: ignore[misc, attr-defined]
        )
        return cls(
            int(d["round"]),  # type: ignore[call-overload]
            float(d["ts"]),  # type: ignore[arg-type]
            {n: NodeSample.from_dict(s) for n, s in nodes.items()},
            bool(d.get("tail", False)),
            fmt,
            headers,
        )


def read_rounds(lines: Iterable[str]) -> list[Round]:
    """Parse ``samples.jsonl`` lines (blank lines skipped)."""
    return [Round.from_dict(json.loads(line)) for line in lines if line.strip()]


# ---------------------------------------------------------------------------
# Probes: cardano-cli query tip (N2C) and cardano-cli ping --mode tip (N2N)
# ---------------------------------------------------------------------------


def _brief(text: str) -> str:
    """Non-empty lines of a tool's output joined, at most 300 characters."""
    return " | ".join(x.strip() for x in text.splitlines() if x.strip())[:300]


def _resolve(host: str, port: int) -> str:
    """``HOST:PORT`` as an address literal ping accepts (``a.b.c.d:p`` or ``[v6]:p``)."""
    info = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    family, _, _, _, sockaddr = sorted(info, key=lambda i: i[0] != socket.AF_INET)[0]
    ip = sockaddr[0]
    return f"[{ip}]:{port}" if family == socket.AF_INET6 else f"{ip}:{port}"


class CliProbe:
    """Reads one node's tip with the 11.2.4 ``cardano-cli`` binary."""

    def __init__(
        self,
        magic: int,
        *,
        cardano_cli: str = "cardano-cli",
        timeout_s: float = PROBE_TIMEOUT_S,
        run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
        resolve: Callable[[str, int], str] | None = None,
    ) -> None:
        self.magic = magic
        self.cardano_cli = cardano_cli
        self.timeout_s = timeout_s
        self._run = run
        self._resolve = resolve or _resolve

    def argv(self, node: NodeSpec, address: str | None = None) -> list[str]:
        if node.method == "cli":
            return [
                self.cardano_cli,
                "query",
                "tip",
                "--socket-path",
                node.target,
                "--testnet-magic",
                str(self.magic),
            ]
        return [
            self.cardano_cli,
            "ping",
            "--mode",
            "tip",
            "--json",
            "--quiet",
            "--count",
            "1",
            "--network-magic",
            str(self.magic),
            address or node.target,
        ]

    def __call__(self, node: NodeSpec) -> NodeSample:
        t0 = time.monotonic()
        address = None
        if node.method == "ping":
            # Resolve the name here, with the libc resolver: ping's own DNS
            # client did not resolve compose service names (devnet shakedown,
            # 'file path "vibe-uv-standin:3001" does not exist').
            host, _, port = node.target.rpartition(":")
            try:
                address = self._resolve(host.strip("[]"), int(port))
            except OSError as e:
                return NodeSample(None, "unreachable", f"cannot resolve {host}: {e}")
        try:
            r = self._run(
                self.argv(node, address),
                capture_output=True,
                text=True,
                timeout=self.timeout_s,
                stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired:
            return NodeSample(
                None, "timeout", f"no answer in {self.timeout_s:g} s", self.timeout_s
            )
        except OSError as e:
            return NodeSample(None, "unreachable", f"cannot run {self.cardano_cli}: {e}")
        lat = time.monotonic() - t0
        if r.returncode != 0:
            detail = _brief(r.stderr) or _brief(r.stdout) or f"exit {r.returncode}"
            return NodeSample(None, "unreachable", detail, lat)
        try:
            if node.method == "cli":
                tip = Tip.from_query(parse_query_tip(r.stdout))
            else:
                tip = Tip.from_ping(parse_ping_tip(r.stdout))
        except (ValueError, KeyError, TypeError) as e:
            # cardano-cli ping exits 0 and prints no tip when the node answers
            # MsgFindIntersect [] with MsgIntersectFound (Ping.hs:803-808).
            err = _brief(r.stderr)
            detail = f"{type(e).__name__}: {str(e)[:150]}" + (f" | stderr: {err}" if err else "")
            return NodeSample(None, "parse", detail[:300], lat)
        return NodeSample(tip, latency_s=lat)


# ---------------------------------------------------------------------------
# The ChainWatchdog horizon and the stall watchdog
# ---------------------------------------------------------------------------


def compute_stability_window(k: int, f: Fraction) -> int:
    """``computeStabilityWindow k f = ceiling (3k / f)`` (StabilityWindow.hs:18-21)."""
    if not 0 < f <= 1:
        raise ValueError(f"active slot coefficient {f} is not in (0, 1]")
    return math.ceil(Fraction(3 * k) / f)


def chain_forecast_horizon(k: int, f: Fraction, slot_length_s: Fraction) -> Fraction:
    """``chainForecastHorizon``: stability window x slot length, in seconds (ChainWatchdog.hs:63-70)."""
    return compute_stability_window(k, f) * slot_length_s


def chain_stall_timeout(horizon_s: Fraction | float) -> float:
    """``chainStallTimeoutFromHorizon horizon = max 60 (2 * horizon)`` (ChainWatchdog.hs:75-76)."""
    return float(max(Fraction(60), 2 * Fraction(horizon_s)))


def _parse_utc(text: str) -> float:
    t = text.strip()
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    dt = datetime.fromisoformat(t)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


@dataclass(frozen=True, slots=True)
class Horizon:
    """The stall-watchdog numbers of one genesis."""

    security_param: int
    active_slots_coeff: str
    slot_length_s: str
    system_start: float
    stability_window_slots: int
    horizon_s: float
    stall_timeout_s: float

    @classmethod
    def from_genesis(cls, genesis: Mapping[str, object]) -> Horizon:
        """From a parsed ``shelley-genesis.json`` (decimals parsed as :class:`Fraction`)."""
        k = int(genesis["securityParam"])  # type: ignore[call-overload]
        f = Fraction(str(genesis["activeSlotsCoeff"]))
        # sgSlotLength is a NominalDiffTimeMicro: microsecond precision.
        sl = Fraction(round(Fraction(str(genesis["slotLength"])) * 1_000_000), 1_000_000)
        horizon = chain_forecast_horizon(k, f, sl)
        return cls(
            security_param=k,
            active_slots_coeff=str(f),
            slot_length_s=str(sl),
            system_start=_parse_utc(str(genesis["systemStart"])),
            stability_window_slots=compute_stability_window(k, f),
            horizon_s=float(horizon),
            stall_timeout_s=chain_stall_timeout(horizon),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "security_param": self.security_param,
            "active_slots_coeff": self.active_slots_coeff,
            "slot_length_s": self.slot_length_s,
            "system_start": self.system_start,
            "stability_window_slots": self.stability_window_slots,
            "horizon_s": self.horizon_s,
            "stall_timeout_s": self.stall_timeout_s,
        }


def load_horizon(path: Path) -> Horizon:
    """Read a ``shelley-genesis.json`` with exact decimals (as Haskell's ``Rational``)."""
    return Horizon.from_genesis(json.loads(path.read_text(), parse_float=Fraction))


@dataclass(frozen=True, slots=True)
class Trip:
    """The watchdog found no height change on ``node`` for the stall timeout."""

    node: str
    at: float
    last_advance: float
    elapsed_s: float
    stall_timeout_s: float
    last_slot: int | None
    last_block: int | None

    def to_dict(self) -> dict[str, object]:
        return {
            "node": self.node,
            "at": round(self.at, 3),
            "last_advance": round(self.last_advance, 3),
            "elapsed_s": round(self.elapsed_s, 3),
            "stall_timeout_s": self.stall_timeout_s,
            "last_slot": self.last_slot,
            "last_block": self.last_block,
        }


class StallWatchdog:
    """One node's ``chainStallWatchdog`` loop (ChainWatchdog.hs:100-128), fed by samples."""

    __slots__ = ("node", "stall_timeout_s", "last_advance", "last", "tripped", "max_quiet_s")

    def __init__(self, node: str, stall_timeout_s: float, start: float) -> None:
        self.node = node
        self.stall_timeout_s = stall_timeout_s
        self.last_advance = start
        self.last: tuple[int, int] | None = None
        self.tripped = False
        self.max_quiet_s = 0.0

    def observe(self, ts: float, tip: Tip | None) -> Trip | None:
        # queryTip: a failure or a genesis tip is no observation (:139-146).
        obs = None if tip is None or tip.origin else (tip.slot, tip.block)
        if obs is not None and self.last is not None and obs[1] != self.last[1]:
            # Restart the clock only when the height changes (:113-121).
            self.max_quiet_s = max(self.max_quiet_s, ts - self.last_advance)
            self.last_advance, self.last, self.tripped = ts, obs, False
            return None
        if self.last is None:
            self.last = obs  # mLastTip <|> mTip (:128)
        quiet = ts - self.last_advance
        self.max_quiet_s = max(self.max_quiet_s, quiet)
        if quiet >= self.stall_timeout_s and not self.tripped:
            self.tripped = True
            slot, block = self.last if self.last is not None else (None, None)
            return Trip(self.node, ts, self.last_advance, quiet, self.stall_timeout_s, slot, block)
        return None


# ---------------------------------------------------------------------------
# Agreement
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PairResult:
    ok: bool
    kind: str  # "agree" or a FAILURE_KINDS entry
    slot_distance: int | None = None
    match: str | None = None  # same | history | lookahead | origin | ancestor
    #: The ancestry rule's proof of a ``diverged`` pair: ``same_slot`` (two
    #: heads in one slot), ``fork`` (the walk down the higher head's parents
    #: passed the lower head's slot) or ``unknown`` (a header on the walk never
    #: reached the monitor, so no ancestry is shown).
    evidence: str | None = None
    #: The window rule: slots from the pair's common ancestor up to the higher head.
    depth: int | None = None
    #: The window rule's diagnostic: a vibe head no Haskell node's followed
    #: chain held by the lookahead (a failure, ``unconfirmed``, only under strict).
    unconfirmed: bool = False


@dataclass(frozen=True, slots=True)
class _Episode:
    """A vibe node's unconfirmed episode (window rule; module docstring).

    ``base_slot`` is the latest Haskell tip slot of the round it began in;
    ``slots`` and ``seconds`` are its length so far (the largest latest
    Haskell tip slot minus ``base_slot``, and seconds since ``start_ts``).
    """

    start_ts: float
    base_slot: int
    slots: int = 0
    seconds: float = 0.0


@dataclass(frozen=True, slots=True)
class Evaluated:
    """A round with its pair verdicts. ``missing_before`` rounds were skipped just before it.

    ``pairs`` is the strict judgement (the sampled rule's, or the ancestry
    rule's exact ancestry); ``window`` is the window judgement, which only
    the ancestry rule has (``None`` under the sampled rule).
    """

    round: Round
    pairs: Mapping[tuple[str, str], PairResult]
    missing_before: int = 0
    window: Mapping[tuple[str, str], PairResult] | None = None


class Evaluator:
    """Streams rounds and decides each pair's agreement once its lookahead has passed.

    This is the sampled rule (m7.0.7); :class:`AncestryEvaluator` is the
    ancestry rule on followed chains (m7.0.7b).
    """

    rule = RULE_SAMPLED

    def __init__(
        self,
        nodes: Sequence[NodeSpec],
        *,
        window_slots: int = WINDOW_SLOTS,
        grace_s: float = DEFAULT_GRACE_S,
        interval_s: float = DEFAULT_INTERVAL_S,
        probe_timeout_s: float = PROBE_TIMEOUT_S,
    ) -> None:
        if len(nodes) < 2:
            raise ValueError("need at least two nodes")
        names = [n.name for n in nodes]
        if len(set(names)) != len(names):
            raise ValueError(f"duplicate node names in {names}")
        self.nodes = list(nodes)
        self.kinds = {n.name: n.kind for n in nodes}
        self.haskell = [n.name for n in nodes if n.kind == "haskell"]
        self.pairs: list[tuple[str, str]] = [
            (a, b)
            for i, a in enumerate(names)
            for b in names[i + 1 :]
            if "haskell" in (self.kinds[a], self.kinds[b])
        ]
        self.window_slots = window_slots
        self.grace_s = grace_s
        self.interval_s = interval_s
        self.max_gap_s = 2 * interval_s + probe_timeout_s
        # node -> tip key -> (first seen, slot)
        self.seen: dict[str, dict[tuple[int, int, str], tuple[float, int]]] = {
            n: {} for n in names
        }
        # node -> block number -> [(seen, tip key)], a new entry each time the
        # node reports a different block at that height: the fork evidence.
        self.at_height: dict[str, dict[int, list[tuple[float, tuple[int, int, str]]]]] = {
            n: {} for n in names
        }
        self.pending: deque[tuple[Round, int]] = deque()
        self.last_ts: float | None = None
        self.last_slot: dict[str, int] = {}
        self.max_history = 4 * window_slots + 64

    def pair_class(self, pair: tuple[str, str]) -> str:
        return "control" if all(self.kinds[n] == "haskell" for n in pair) else "vibe"

    def _normalise(self, rnd: Round) -> Round:
        samples = {n.name: rnd.samples.get(n.name, MISSING) for n in self.nodes}
        return replace(rnd, samples=samples)

    def ingest(self, rnd: Round) -> list[Evaluated]:
        """Add a round; return the rounds whose lookahead is now complete."""
        rnd = self._normalise(rnd)
        if self.last_ts is not None and rnd.ts < self.last_ts:
            # Round times must not go back: the fork-evidence scan and the
            # lookahead rely on reports being in time order. The live clock is
            # monotonic (steady_clock); this guards recorded or injected times.
            rnd = replace(rnd, ts=self.last_ts)
        missing = 0
        if self.last_ts is not None:
            gap = rnd.ts - self.last_ts
            if gap > self.max_gap_s:
                missing = max(1, int(gap // self.interval_s) - 1)
        self.last_ts = rnd.ts
        self._record(rnd)
        self.pending.append((rnd, missing))
        out = []
        while self.pending and self.pending[0][0].ts + self.grace_s <= rnd.ts:
            done = self._pop()
            if done is not None:
                out.append(done)
        self._prune()
        return out

    def _record(self, rnd: Round) -> None:
        """Add a round's reports to the evidence (history and fork evidence)."""
        for name, s in rnd.samples.items():
            if s.tip is not None:
                self.seen[name].setdefault(s.tip.key, (rnd.ts, s.tip.slot))
                self.last_slot[name] = s.tip.slot
                if not s.tip.origin:
                    at = self.at_height[name].setdefault(s.tip.block, [])
                    if not at or at[-1][1] != s.tip.key:
                        at.append((rnd.ts, s.tip.key))

    def finish(self) -> list[Evaluated]:
        """Decide the remaining rounds with the lookahead there is (fail closed)."""
        out = []
        while self.pending:
            done = self._pop()
            if done is not None:
                out.append(done)
        return out

    def _pop(self) -> Evaluated | None:
        rnd, missing = self.pending.popleft()
        if rnd.tail:
            return None  # tail rounds only provide lookahead
        return Evaluated(rnd, self.decide(rnd, rnd.ts + self.grace_s), missing)

    def decide(
        self, rnd: Round, limit: float, window_slots: int | None = None
    ) -> dict[tuple[str, str], PairResult]:
        """Pair verdicts of ``rnd`` with history first seen up to ``limit``."""
        window = self.window_slots if window_slots is None else window_slots
        out = {}
        for a, b in self.pairs:
            sa, sb = rnd.samples[a], rnd.samples[b]
            if sa.tip is None or sb.tip is None:
                failed = sa if sa.tip is None else sb
                out[(a, b)] = PairResult(False, failed.error or "missing")
                continue
            ta, tb = sa.tip, sb.tip
            dist = abs(ta.slot - tb.slot)
            match = None
            if ta.key == tb.key:
                match = "same"
            elif ta.origin or tb.origin:
                match = "origin"
            else:
                found = []
                for tip, other in ((ta, b), (tb, a)):
                    e = self.seen[other].get(tip.key)
                    if e is not None and e[0] <= limit:
                        found.append("history" if e[0] <= rnd.ts else "lookahead")
                if found and not (
                    self._contradicted(ta, b, rnd.ts) or self._contradicted(tb, a, rnd.ts)
                ):
                    match = "history" if "history" in found else "lookahead"
            if match is not None and not (
                self._vouched(ta, a, tb, rnd.ts, limit) and self._vouched(tb, b, ta, rnd.ts, limit)
            ):
                match = None
            if match is None:
                out[(a, b)] = PairResult(False, "diverged", dist)
            elif dist > window:
                out[(a, b)] = PairResult(False, "slot_distance", dist, match)
            else:
                out[(a, b)] = PairResult(True, "agree", dist, match)
        return out

    def _vouched(self, tip: Tip, node: str, other: Tip, t: float, limit: float) -> bool:
        """A vibe tip counts only when a Haskell node was seen at it, or vibe is catching up.

        vibe is the node under test, so "the Haskell tip is in vibe's history"
        proves nothing about vibe's current tip: on its own it accepts any
        vibe tip, garbage included, at a height the Haskell nodes did not
        report (ahead of them, or a fall back to an unseen old block). So a
        vibe tip must be in some Haskell node's history or lookahead (up to
        ``limit``), unless vibe is behind (a lower block number) and reaches
        the Haskell tip after the round, within the lookahead: a relay sampled
        at a block the Haskell nodes passed between two samples (the skipped
        block). A Haskell tip and genesis need nothing more.
        """
        if self.kinds[node] == "haskell" or tip.origin:
            return True
        if any(
            e is not None and e[0] <= limit
            for e in (self.seen[n].get(tip.key) for n in self.haskell)
        ):
            return True
        e = self.seen[node].get(other.key)
        return not other.origin and tip.block < other.block and e is not None and t < e[0] <= limit

    def _contradicted(self, tip: Tip, node: str, t: float) -> bool:
        """``node``'s latest report, up to ``t``, at ``tip``'s block number is another block.

        Two blocks at one height are two chains: ``node`` was not on ``tip``'s
        chain at ``t`` (or had left it). Only reports up to the round count,
        so a node that is merely behind is not judged by the block it forges
        later.
        """
        latest = None
        for ts, key in self.at_height[node].get(tip.block, ()):
            if ts > t:
                break
            latest = key
        return latest is not None and latest != tip.key

    def _prune(self) -> None:
        for name, seen in self.seen.items():
            # A pair can only match an entry within the window below this
            # node's own tip in a round still to be decided (or its latest).
            slots = [r.samples[name].tip.slot for r, _ in self.pending if r.samples[name].tip]  # type: ignore[union-attr]
            if name in self.last_slot:
                slots.append(self.last_slot[name])
            if slots:
                floor = min(slots) - self.window_slots
                for key in [k for k, (_, slot) in seen.items() if slot < floor]:
                    del seen[key]
            if len(seen) > self.max_history:
                oldest = sorted(seen.items(), key=lambda kv: kv[1][0])
                for key, _ in oldest[: len(seen) - self.max_history]:
                    del seen[key]
            heights = self.at_height[name]
            if slots:
                for h in [h for h, at in heights.items() if at[-1][1][0] < floor]:
                    del heights[h]
            if len(heights) > self.max_history:
                for h in sorted(heights)[: len(heights) - self.max_history]:
                    del heights[h]


class AncestryEvaluator(Evaluator):
    """The ancestry rule on followed chains (m7.0.7b; module docstring).

    The rounds carry each follower's head and the headers it added, so the
    evaluator holds the union of the followed chains as a map from header
    hash to (slot, block, prev hash), bounded to twice the slot window below
    the lowest head still to be judged. Ancestry is a property of blocks: a
    header's hash covers its prev hash, so "``a`` is an ancestor of ``b``"
    is the same fact whichever follower delivered the headers between them.

    Each round gets two judgements: :meth:`decide` (strict: exact ancestry,
    every round) and :meth:`decide_window` (criterion 7: the common ancestor
    within ``window_slots`` of both heads, each node judged from its first
    reachable round).
    """

    rule = RULE_ANCESTRY

    def __init__(
        self,
        nodes: Sequence[NodeSpec],
        *,
        startup_timeout_s: float = DEFAULT_STARTUP_TIMEOUT_S,
        **kw: float,
    ) -> None:
        super().__init__(nodes, **kw)  # type: ignore[arg-type]
        self.startup_timeout_s = startup_timeout_s
        #: The time of the first round the evaluator received (context included).
        self.first_ts: float | None = None
        #: node -> the time of its first reachable round: a head, or a failure
        #: not in ``STARTUP_KINDS`` (a node that answered wrongly).
        self.first_reachable: dict[str, float] = {}
        # hash -> (slot, block, prev hash or None)
        self.headers: dict[str, tuple[int, int, str | None]] = {}
        # hash -> (first round time it was on a Haskell node's followed chain, slot)
        self.on_haskell: dict[str, tuple[float, int]] = {}
        self.last_head: dict[str, Tip] = {}
        self.head_moves: dict[str, dict[str, int]] = {
            n.name: {"advance": 0, "advance_multi": 0, "switch": 0, "max_advance": 0}
            for n in nodes
        }
        #: A bound on memory: a devnet adds a few headers a minute.
        self.max_headers = 64 * max(64, self.window_slots)
        self._rounds_since_prune = 0
        # block number -> the header hashes the monitor received at it; two
        # or more are a fork, whether or not a round ever saw it (a slot
        # battle can resolve between two rounds).
        self.by_height: dict[int, set[str]] = {}
        self.forks: list[dict[str, object]] = []
        self.fork_count = 0
        self.vibe = [n.name for n in nodes if n.kind != "haskell"]
        #: The window rule's unconfirmed episodes, as of the last judged round:
        #: vibe node -> its open episode, and the latest Haskell tip slot
        #: (carried over a round with no Haskell head; genesis before any).
        self.episodes: dict[str, _Episode] = {}
        self.haskell_tip_slot = 0
        self.episode_stats: dict[str, dict[str, float]] = {
            v: {"count": 0, "max_slots": 0, "max_seconds": 0.0} for v in self.vibe
        }

    def _record(self, rnd: Round) -> None:
        if self.first_ts is None:
            self.first_ts = rnd.ts
        for name, s in rnd.samples.items():
            if s.tip is not None or s.error not in STARTUP_KINDS:
                self.first_reachable.setdefault(name, rnd.ts)
        for h, slot, block, prev in rnd.headers:
            if h in self.headers:
                continue
            self.headers[h] = (slot, block, prev)
            at = self.by_height.setdefault(block, set())
            at.add(h)
            if len(at) == 2:
                self.fork_count += 1
                if len(self.forks) < _MAX_LISTED:
                    self.forks.append({"block": block, "ts": round(rnd.ts, 3), "hashes": at})
        for name, s in rnd.samples.items():
            t = s.tip
            if t is None:
                continue
            self.last_slot[name] = t.slot
            prev_head = self.last_head.get(name)
            if prev_head is not None and prev_head.key != t.key and not rnd.tail:
                moves = self.head_moves[name]
                if t.block > prev_head.block and self.is_ancestor(prev_head, t):
                    moves["advance"] += 1
                    step = t.block - prev_head.block
                    if step > 1:
                        moves["advance_multi"] += 1
                    moves["max_advance"] = max(moves["max_advance"], step)
                else:
                    moves["switch"] += 1
            self.last_head[name] = t
            if self.kinds[name] == "haskell" and not t.origin:
                self._mark_haskell(t.hash, rnd.ts)

    def _mark_haskell(self, head: str, ts: float) -> None:
        """Record ``head`` and its ancestors as on a Haskell node's followed chain at ``ts``."""
        cur: str | None = head
        while cur is not None and cur not in self.on_haskell:
            e = self.headers.get(cur)
            if e is None:
                return
            self.on_haskell[cur] = (ts, e[0])
            cur = e[2]

    def is_ancestor(self, lo: Tip, hi: Tip) -> bool | None:
        """Is ``lo`` ``hi`` or one of its ancestors? ``None``: a header on the way is unknown."""
        if lo.origin:
            return True
        cur: str | None = hi.hash
        while cur is not None:
            if cur == lo.hash:
                return True
            e = self.headers.get(cur)
            if e is None:
                return None
            if e[0] <= lo.slot:
                return False
            cur = e[2]
        return False

    def common_ancestor(self, a: Tip, b: Tip, floor: int) -> tuple[str, int | None, str | None]:
        """The common ancestor of heads ``a`` and ``b``: ``(status, slot, hash)``.

        Walks both heads' parents (prev hashes), always stepping the cursor in
        the higher slot (both on a tie), until they meet. Slots fall strictly
        along a chain, so the meeting point is the most recent common
        ancestor. Genesis is a common ancestor of everything (slot 0, hash
        ``None``): a cursor that reaches it (a header whose prev hash is
        genesis), or a head at genesis, ends the walk there. ``status`` is

        * ``found``: the walk met (``slot``, ``hash``);
        * ``below``: both cursors are still apart and one is below ``floor``;
          the common ancestor is at or below that cursor, so below ``floor``
          (the walk stops: it never needs more than the window);
        * ``unknown``: a header on the walk never reached the monitor (no
          follower delivered it): no ancestry is shown, which fails closed.
        """
        if a.origin or b.origin:
            return "found", 0, None
        x: str | None = a.hash
        y: str | None = b.hash
        sx, sy = a.slot, b.slot
        while x != y:
            if x is None or y is None:
                return "found", 0, None
            if min(sx, sy) < floor:
                return "below", None, None
            move_x, move_y = sx >= sy, sy >= sx
            if move_x:
                step = self._parent(x)
                if step is None:
                    return "unknown", None, None
                x, sx = step
            if move_y:
                step = self._parent(y)  # type: ignore[arg-type]
                if step is None:
                    return "unknown", None, None
                y, sy = step
        if x is None:
            return "found", 0, None
        return "found", sx, x

    def _parent(self, h: str) -> tuple[str | None, int] | None:
        """``h``'s parent and its slot (genesis: ``None``, -1); ``None`` if a header is unknown."""
        e = self.headers.get(h)
        if e is None:
            return None
        prev = e[2]
        if prev is None:
            return None, -1
        pe = self.headers.get(prev)
        if pe is None:
            return None
        return prev, pe[0]

    def started(self, node: str, ts: float) -> bool:
        """Is ``node`` judged in the round at ``ts`` (window rule)?

        From its first reachable round on; before it only until the start-up
        timeout has passed since the first round. After that a node not yet
        reachable is judged, so each of its rounds is its failure.
        """
        first = self.first_reachable.get(node)
        if first is not None and first <= ts:
            return True
        return self.first_ts is not None and ts >= self.first_ts + self.startup_timeout_s

    def decide_window(
        self,
        rnd: Round,
        limit: float,
        window_slots: int | None = None,
        episodes: Mapping[str, _Episode] | None = None,
    ) -> dict[tuple[str, str], PairResult]:
        """The window judgement of ``rnd`` (criterion 7; module docstring).

        A pair agrees when both heads are at most ``window_slots`` slots above
        their common ancestor, whether one head descends from the other or
        they are on two chains (a slot battle, a short partition). A pair with
        a node not started yet is ``not_started`` (not judged); a failed node
        fails its pairs as under the strict judgement; a walk that meets an
        unknown header is ``unknown_ancestry``; a common ancestor deeper than
        the window is ``outside_window``. ``unconfirmed`` is kept as a
        diagnostic, but a vibe node whose unconfirmed episode is longer than
        the window fails its pairs as ``unconfirmed_too_long``. ``episodes``
        are the episodes as of ``rnd`` (:meth:`_episode_step`); without them
        they are stepped from the last judged round's, without recording.
        """
        window = self.window_slots if window_slots is None else window_slots
        if episodes is None:
            episodes = self._episode_step(rnd, limit)[1]
        out = {}
        for a, b in self.pairs:
            if not (self.started(a, rnd.ts) and self.started(b, rnd.ts)):
                out[(a, b)] = PairResult(False, NOT_STARTED)
                continue
            sa, sb = rnd.samples[a], rnd.samples[b]
            if sa.tip is None or sb.tip is None:
                failed = sa if sa.tip is None else sb
                out[(a, b)] = PairResult(False, failed.error or "missing")
                continue
            ta, tb = sa.tip, sb.tip
            dist = abs(ta.slot - tb.slot)
            top = max(ta.slot, tb.slot)
            unconfirmed = not (self._confirmed(ta, a, limit) and self._confirmed(tb, b, limit))
            status, anc_slot, anc_hash = self.common_ancestor(ta, tb, top - window)
            if status == "unknown":
                out[(a, b)] = PairResult(
                    False, "unknown_ancestry", dist, evidence="unknown", unconfirmed=unconfirmed
                )
                continue
            depth = None if anc_slot is None else top - anc_slot
            if depth is None or depth > window:
                out[(a, b)] = PairResult(
                    False, "outside_window", dist, depth=depth, unconfirmed=unconfirmed
                )
                continue
            if ta.key == tb.key:
                match = "same"
            elif ta.origin or tb.origin:
                match = "origin"
            elif anc_hash in (ta.hash, tb.hash):
                match = "ancestor"
            else:
                match = "fork"  # two chains, both within the window of their ancestor
            if any(n in episodes and episodes[n].slots > window for n in (a, b)):
                out[(a, b)] = PairResult(
                    False, "unconfirmed_too_long", dist, match, depth=depth, unconfirmed=True
                )
                continue
            out[(a, b)] = PairResult(
                True, "agree", dist, match, depth=depth, unconfirmed=unconfirmed
            )
        return out

    def _pop(self) -> Evaluated | None:
        rnd, missing = self.pending.popleft()
        if rnd.tail:
            return None  # tail rounds only provide lookahead
        limit = rnd.ts + self.grace_s
        hs, episodes = self._episode_step(rnd, limit)
        for v, ep in episodes.items():
            st = self.episode_stats[v]
            if v not in self.episodes:
                st["count"] += 1
            st["max_slots"] = max(st["max_slots"], ep.slots)
            st["max_seconds"] = max(st["max_seconds"], round(ep.seconds, 3))
        self.episodes, self.haskell_tip_slot = episodes, hs
        return Evaluated(
            rnd, self.decide(rnd, limit), missing, self.decide_window(rnd, limit, None, episodes)
        )

    def _episode_step(self, rnd: Round, limit: float) -> tuple[int, dict[str, _Episode]]:
        """The latest Haskell tip slot and the vibe nodes' open episodes after ``rnd``.

        Pure: steps the episodes of the last judged round (rounds are judged
        in order, so ``replay`` steps them as the live monitor did). A vibe
        head that is not confirmed (:meth:`_confirmed`) begins an episode or
        continues the open one; a confirmed head ends it. A round with no
        vibe head (a failure, judged as such) neither begins nor ends one,
        so a vibe node cannot leave an episode by dropping its connection.
        The latest Haskell tip slot is the highest Haskell head of the round.
        """
        slots = [rnd.samples[n].tip.slot for n in self.haskell if rnd.samples[n].tip is not None]  # type: ignore[union-attr]
        hs = max(slots) if slots else self.haskell_tip_slot
        out: dict[str, _Episode] = {}
        for v in self.vibe:
            tip = rnd.samples[v].tip
            if tip is not None and self._confirmed(tip, v, limit):
                continue  # the episode, if any, ends here
            ep = self.episodes.get(v)
            if ep is None:
                if tip is None:
                    continue
                ep = _Episode(rnd.ts, hs)
            out[v] = _Episode(
                ep.start_ts,
                ep.base_slot,
                max(ep.slots, hs - ep.base_slot),
                max(ep.seconds, rnd.ts - ep.start_ts),
            )
        return hs, out

    def _confirmed(self, tip: Tip, node: str, limit: float) -> bool:
        """A vibe head counts only once it is on a Haskell node's followed chain (by ``limit``)."""
        if self.kinds[node] == "haskell" or tip.origin:
            return True
        e = self.on_haskell.get(tip.hash)
        return e is not None and e[0] <= limit

    def decide(
        self, rnd: Round, limit: float, window_slots: int | None = None
    ) -> dict[tuple[str, str], PairResult]:
        window = self.window_slots if window_slots is None else window_slots
        out = {}
        for a, b in self.pairs:
            sa, sb = rnd.samples[a], rnd.samples[b]
            if sa.tip is None or sb.tip is None:
                failed = sa if sa.tip is None else sb
                out[(a, b)] = PairResult(False, failed.error or "missing")
                continue
            ta, tb = sa.tip, sb.tip
            dist = abs(ta.slot - tb.slot)
            rel: bool | None
            evidence = None
            if ta.key == tb.key:
                rel, match = True, "same"
            elif ta.origin or tb.origin:
                rel, match = True, "origin"
            elif ta.slot == tb.slot:
                rel, match, evidence = False, None, "same_slot"  # two blocks in one slot
            else:
                lo, hi = (ta, tb) if ta.slot < tb.slot else (tb, ta)
                rel, match = self.is_ancestor(lo, hi), "ancestor"
                evidence = {False: "fork", None: "unknown"}.get(rel)  # type: ignore[arg-type]
            if rel is not True and dist <= window:
                out[(a, b)] = PairResult(False, "diverged", dist, evidence=evidence)
            elif rel is False:
                out[(a, b)] = PairResult(False, "diverged", dist, evidence=evidence)
            elif dist > window:
                out[(a, b)] = PairResult(False, "slot_distance", dist, match)
            elif not (self._confirmed(ta, a, limit) and self._confirmed(tb, b, limit)):
                out[(a, b)] = PairResult(False, "unconfirmed", dist, match)
            else:
                out[(a, b)] = PairResult(True, "agree", dist, match)
        return out

    def _prune(self) -> None:
        self._rounds_since_prune += 1
        if self._rounds_since_prune < 64 and len(self.headers) <= self.max_headers:
            return
        self._rounds_since_prune = 0
        slots = [
            s.tip.slot for r, _ in self.pending for s in r.samples.values() if s.tip is not None
        ]
        slots.extend(self.last_slot.values())
        if not slots:
            return
        # Twice the window: a pair more than the window apart can still be
        # shown to be on two chains (diverged rather than slot_distance).
        floor = min(slots) - 2 * self.window_slots
        self.headers = {h: v for h, v in self.headers.items() if v[0] >= floor}
        if len(self.headers) > self.max_headers:
            keep = sorted(self.headers.items(), key=lambda kv: kv[1][0])[-self.max_headers :]
            self.headers = dict(keep)
        self.on_haskell = {h: v for h, v in self.on_haskell.items() if h in self.headers}
        heights = {v[1] for v in self.headers.values()}
        self.by_height = {b: at for b, at in self.by_height.items() if b in heights}


def make_evaluator(
    nodes: Sequence[NodeSpec],
    rule: str,
    *,
    startup_timeout_s: float = DEFAULT_STARTUP_TIMEOUT_S,
    **kw: float,
) -> Evaluator:
    """The evaluator of ``rule`` (``RULE_ANCESTRY`` or ``RULE_SAMPLED``)."""
    if rule == RULE_ANCESTRY:
        return AncestryEvaluator(nodes, startup_timeout_s=startup_timeout_s, **kw)
    if rule == RULE_SAMPLED:
        return Evaluator(nodes, **kw)  # type: ignore[arg-type]
    raise ValueError(f"unknown rule {rule!r}")


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------


def _ratio(agreed: int, rounds: int) -> float | None:
    return agreed / rounds if rounds else None


@dataclass(slots=True)
class _Tally:
    rounds: int = 0
    agreed: int = 0
    max_slot_distance: int | None = None
    failures: dict[str, int] = field(default_factory=dict)
    match: dict[str, int] = field(default_factory=dict)
    evidence: dict[str, int] = field(default_factory=dict)

    def add_evidence(self, evidence: Iterable[str]) -> None:
        for k in set(evidence):
            self.evidence[k] = self.evidence.get(k, 0) + 1

    def add(self, ok: bool, kinds: Iterable[str], dist: int | None, match: str | None) -> None:
        self.rounds += 1
        if ok:
            self.agreed += 1
        else:
            for k in set(kinds):
                self.failures[k] = self.failures.get(k, 0) + 1
        if dist is not None and (self.max_slot_distance is None or dist > self.max_slot_distance):
            self.max_slot_distance = dist
        if match is not None:
            self.match[match] = self.match.get(match, 0) + 1

    def to_dict(self) -> dict[str, object]:
        d: dict[str, object] = {
            "rounds": self.rounds,
            "agreed": self.agreed,
            "ratio": _ratio(self.agreed, self.rounds),
            "max_slot_distance": self.max_slot_distance,
            "failures": dict(sorted(self.failures.items())),
            "match": dict(sorted(self.match.items())),
        }
        if self.evidence:
            # The ancestry rule: what proved each diverged round (PairResult).
            d["diverged_evidence"] = dict(sorted(self.evidence.items()))
        return d


@dataclass(slots=True)
class _Span:
    start: float
    end: float
    rounds: int = 0
    kinds: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "duration_s": round(self.end - self.start, 3),
            "rounds": self.rounds,
            "kinds": dict(sorted(self.kinds.items())),
        }


class _WindowBook:
    """The window judgement's counts: per pair, per class, per time window, spans.

    Rounds whose pairs are all ``not_started`` are not judged: they are
    counted as ``not_started`` and nothing else. ``unconfirmed`` counts the
    judged rounds with a vibe head no Haskell node's chain held (a diagnostic
    under this rule; its episodes are the evaluator's ``episode_stats``),
    ``max_depth`` the deepest common ancestor seen.
    """

    def __init__(
        self, ev: AncestryEvaluator, classes: Sequence[str], started: float, window_seconds: float
    ) -> None:
        self.ev = ev
        self.started = started
        self.window_seconds = window_seconds
        self.pair_tally = {p: _Tally() for p in ev.pairs}
        self.class_tally = {c: _Tally() for c in classes}
        self.pair_extra = {p: {"not_started": 0, "unconfirmed": 0} for p in ev.pairs}
        self.class_extra = {c: {"not_started": 0, "unconfirmed": 0} for c in classes}
        self.pair_depth: dict[tuple[str, str], int | None] = {p: None for p in ev.pairs}
        self.class_depth: dict[str, int | None] = {c: None for c in classes}
        self.windows: dict[int, dict[str, _Tally]] = {}
        self.spans: dict[str, list[_Span]] = {c: [] for c in classes}
        self.spans_dropped: dict[str, int] = {c: 0 for c in classes}
        self._open: dict[str, _Span | None] = {c: None for c in classes}

    def _hour(self, ts: float) -> dict[str, _Tally]:
        i = max(0, int((ts - self.started) // self.window_seconds))
        return self.windows.setdefault(i, {c: _Tally() for c in self.class_tally})

    def add(self, e: Evaluated) -> None:
        assert e.window is not None
        ts = e.round.ts
        w = self._hour(ts)
        for _ in range(e.missing_before):
            for p in self.ev.pairs:
                self.pair_tally[p].add(False, ["missing"], None, None)
            for c in self.class_tally:
                self._class_round(c, w, ts, False, ["missing"], None)
        per_class: dict[str, list[PairResult]] = {c: [] for c in self.class_tally}
        for p, r in e.window.items():
            if r.kind == NOT_STARTED:
                self.pair_extra[p]["not_started"] += 1
                continue
            self.pair_tally[p].add(r.ok, [r.kind], r.slot_distance, r.match)
            if r.evidence is not None:
                self.pair_tally[p].add_evidence([r.evidence])
            if r.unconfirmed:
                self.pair_extra[p]["unconfirmed"] += 1
            if r.depth is not None:
                self.pair_depth[p] = max(self.pair_depth[p] or 0, r.depth)
            per_class[self.ev.pair_class(p)].append(r)
        for c, results in per_class.items():
            if not results:
                self.class_extra[c]["not_started"] += 1
                continue
            ok = all(r.ok for r in results)
            kinds = [r.kind for r in results if not r.ok]
            dists = [r.slot_distance for r in results if r.slot_distance is not None]
            self._class_round(c, w, ts, ok, kinds, max(dists) if dists else None)
            self.class_tally[c].add_evidence(r.evidence for r in results if r.evidence)
            if any(r.unconfirmed for r in results):
                self.class_extra[c]["unconfirmed"] += 1
            depths = [r.depth for r in results if r.depth is not None]
            if depths:
                self.class_depth[c] = max(self.class_depth[c] or 0, max(depths))

    def _class_round(
        self, c: str, w: dict[str, _Tally], ts: float, ok: bool, kinds: list[str], dist: int | None
    ) -> None:
        self.class_tally[c].add(ok, kinds, dist, None)
        w[c].add(ok, kinds, dist, None)
        span = self._open[c]
        if ok:
            self._open[c] = None
            return
        if span is None:
            span = _Span(ts, ts)
            self._open[c] = span
            if len(self.spans[c]) < _MAX_LISTED:
                self.spans[c].append(span)
            else:
                self.spans_dropped[c] += 1
        span.end = ts
        span.rounds += 1
        for k in set(kinds):
            span.kinds[k] = span.kinds.get(k, 0) + 1

    def startup(self) -> dict[str, object]:
        ev = self.ev
        first = ev.first_ts
        return {
            "first_round": first,
            "startup_timeout_s": ev.startup_timeout_s,
            "first_reachable": {
                n.name: (
                    None
                    if n.name not in ev.first_reachable or first is None
                    else round(ev.first_reachable[n.name] - first, 3)
                )
                for n in ev.nodes
            },
        }

    def to_dict(self) -> dict[str, object]:
        failures: dict[str, int] = {}
        for t in self.class_tally.values():
            for k, n in t.failures.items():
                failures[k] = failures.get(k, 0) + n
        return {
            "startup": self.startup(),
            "pairs": {
                f"{a}|{b}": {
                    "class": self.ev.pair_class((a, b)),
                    **self.pair_tally[(a, b)].to_dict(),
                    **self.pair_extra[(a, b)],
                    "max_depth": self.pair_depth[(a, b)],
                }
                for a, b in self.ev.pairs
            },
            "classes": {
                c: {**t.to_dict(), **self.class_extra[c], "max_depth": self.class_depth[c]}
                for c, t in self.class_tally.items()
            },
            "failures_by_kind": dict(sorted(failures.items())),
            "unconfirmed_episodes": {v: dict(st) for v, st in self.ev.episode_stats.items()},
            "spans": {c: [s.to_dict() for s in spans] for c, spans in self.spans.items()},
            "spans_dropped": self.spans_dropped,
            "windows": [
                {
                    "start": round(self.started + i * self.window_seconds, 3),
                    "end": round(self.started + (i + 1) * self.window_seconds, 3),
                    "classes": {c: t.to_dict() for c, t in w.items()},
                }
                for i, w in sorted(self.windows.items())
            ],
        }


@dataclass(slots=True)
class _NodeTally:
    samples: int = 0
    ok: int = 0
    past_genesis: int = 0  # judged samples with a tip past genesis
    failures: dict[str, int] = field(default_factory=dict)
    first_tip: Tip | None = None
    last_tip: Tip | None = None


def _tip_dict(t: Tip | None) -> dict[str, object] | None:
    return None if t is None else {"slot": t.slot, "block": t.block, "hash": t.hash}


class Summary:
    """Aggregates evaluated rounds and watchdog trips into the summary JSON."""

    def __init__(
        self,
        evaluator: Evaluator,
        *,
        horizon: Horizon | None,
        window_seconds: float = 3600.0,
        started: float,
        probe_timeout_s: float = PROBE_TIMEOUT_S,
        haskell_control: bool = False,
        verdict_rule: str = RULE_WINDOW,
    ) -> None:
        if verdict_rule not in VERDICT_RULES:
            raise ValueError(f"unknown verdict rule {verdict_rule!r}, not one of {VERDICT_RULES}")
        vibe_nodes = [n.name for n in evaluator.nodes if n.kind != "haskell"]
        if haskell_control and vibe_nodes:
            raise ValueError(f"a Haskell-only control run monitors no vibe node, got {vibe_nodes}")
        self.run = RUN_HASKELL_CONTROL if haskell_control else RUN_VIBE
        self.vibe_nodes = vibe_nodes
        self.ev = evaluator
        self.horizon = horizon
        self.window_seconds = window_seconds
        self.started = started
        self.probe_timeout_s = probe_timeout_s
        self.pair_tally = {p: _Tally() for p in evaluator.pairs}
        classes = sorted({evaluator.pair_class(p) for p in evaluator.pairs})
        self.class_tally = {c: _Tally() for c in classes}
        self.node_tally = {n.name: _NodeTally() for n in evaluator.nodes}
        self.windows: dict[int, dict[str, object]] = {}
        self.spans: dict[str, list[_Span]] = {c: [] for c in classes}
        self.spans_dropped: dict[str, int] = {c: 0 for c in classes}
        self._open: dict[str, _Span | None] = {c: None for c in classes}
        self.trips: list[Trip] = []
        self.trip_count = 0
        self.first_ts: float | None = None
        self.last_ts: float | None = None
        self.watchdogs: dict[str, StallWatchdog] = {}
        # The window judgement needs the followed chains' headers (the
        # ancestry rule). The sampled rule has one judgement, judged strict.
        self.window: _WindowBook | None = None
        if isinstance(evaluator, AncestryEvaluator):
            self.window = _WindowBook(evaluator, classes, started, window_seconds)
        self.verdict_rule = verdict_rule if self.window is not None else RULE_STRICT

    # -- inputs ---------------------------------------------------------------

    def add_sample_round(self, rnd: Round) -> None:
        for name, s in rnd.samples.items():
            t = self.node_tally.get(name)
            if t is None or rnd.tail:
                continue
            t.samples += 1
            if s.tip is not None:
                t.ok += 1
                if not s.tip.origin:
                    t.past_genesis += 1
                t.first_tip = t.first_tip or s.tip
                t.last_tip = s.tip
            else:
                k = s.error or "missing"
                t.failures[k] = t.failures.get(k, 0) + 1

    def add_trip(self, trip: Trip) -> None:
        self.trip_count += 1
        if len(self.trips) < _MAX_LISTED:
            self.trips.append(trip)
        self._window(trip.at)["watchdog_trips"] += 1  # type: ignore[operator]

    def add(self, e: Evaluated) -> None:
        ts = e.round.ts
        self.first_ts = ts if self.first_ts is None else self.first_ts
        self.last_ts = ts
        w = self._window(ts)
        for _ in range(e.missing_before):
            for p in self.ev.pairs:
                self.pair_tally[p].add(False, ["missing"], None, None)
            for c in self.class_tally:
                self._class_round(c, w, ts, False, ["missing"], None)
        per_class: dict[str, list[tuple[tuple[str, str], PairResult]]] = {}
        for p, r in e.pairs.items():
            self.pair_tally[p].add(r.ok, [r.kind], r.slot_distance, r.match)
            if r.evidence is not None:
                self.pair_tally[p].add_evidence([r.evidence])
            per_class.setdefault(self.ev.pair_class(p), []).append((p, r))
        for c, results in per_class.items():
            ok = all(r.ok for _, r in results)
            kinds = [r.kind for _, r in results if not r.ok]
            dists = [r.slot_distance for _, r in results if r.slot_distance is not None]
            self._class_round(c, w, ts, ok, kinds, max(dists) if dists else None)
            self.class_tally[c].add_evidence(r.evidence for _, r in results if r.evidence)
        if self.window is not None and e.window is not None:
            self.window.add(e)

    def _class_round(
        self, c: str, w: dict[str, object], ts: float, ok: bool, kinds: list[str], dist: int | None
    ) -> None:
        self.class_tally[c].add(ok, kinds, dist, None)
        wt = w["classes"][c]  # type: ignore[index]
        wt.add(ok, kinds, dist, None)
        span = self._open[c]
        if ok:
            self._open[c] = None
            return
        if span is None:
            span = _Span(ts, ts)
            self._open[c] = span
            if len(self.spans[c]) < _MAX_LISTED:
                self.spans[c].append(span)
            else:
                self.spans_dropped[c] += 1
        span.end = ts
        span.rounds += 1
        for k in set(kinds):
            span.kinds[k] = span.kinds.get(k, 0) + 1

    def _window(self, ts: float) -> dict[str, object]:
        i = max(0, int((ts - self.started) // self.window_seconds))
        w = self.windows.get(i)
        if w is None:
            start = self.started + i * self.window_seconds
            w = {
                "start": round(start, 3),
                "end": round(start + self.window_seconds, 3),
                "classes": {c: _Tally() for c in self.class_tally},
                "watchdog_trips": 0,
            }
            self.windows[i] = w
        return w

    # -- output ---------------------------------------------------------------

    def verdict(self, rule: str | None = None) -> dict[str, object]:
        """The run's verdict under ``rule`` (default: ``verdict_rule``; module docstring, "Verdict").

        Fails closed when vibe produced nothing: a vibe run (the default) with
        no vibe node, no vibe pair, no judged vibe round or no vibe tip past
        genesis is not ok, because "nothing disagreed" is not agreement. Only
        a run declared a Haskell-only control (``haskell_control``) is judged
        without vibe, and its verdict says so (``run``). Under the window rule
        a node that was never reachable, or first reachable only after the
        start-up timeout, fails the run too.
        """
        rule = self.verdict_rule if rule is None else rule
        if rule == RULE_STRICT:
            tallies = self.class_tally
        elif rule == RULE_WINDOW and self.window is not None:
            tallies = self.window.class_tally
        else:
            raise ValueError(f"no {rule!r} judgement under the {self.ev.rule} rule")
        agreed: dict[str, bool | None] = {}
        reasons: list[str] = []
        if rule == RULE_WINDOW:
            assert self.window is not None
            ev = self.window.ev
            for n in ev.nodes:
                first = ev.first_reachable.get(n.name)
                if first is None:
                    reasons.append(f"startup: {n.name} was never reachable")
                elif ev.first_ts is not None and first - ev.first_ts > ev.startup_timeout_s:
                    reasons.append(
                        f"startup: {n.name} was first reachable {first - ev.first_ts:.1f} s"
                        f" after the first round, past the {ev.startup_timeout_s:g} s"
                        " start-up timeout"
                    )
        for c in ("vibe", "control"):
            t = tallies.get(c)
            agreed[c] = None if t is None else (t.rounds > 0 and t.agreed == t.rounds)
            if t is not None and t.rounds == 0:
                reasons.append(f"{c}: no round was judged")
            elif t is not None and t.agreed < t.rounds:
                reasons.append(f"{c}: {t.rounds - t.agreed} of {t.rounds} rounds did not agree")
        watchdog_ok = self.trip_count == 0
        if not watchdog_ok:
            reasons.append(f"watchdog: {self.trip_count} stall trip(s)")
        # A Haskell node that never left genesis agrees with every tip through
        # genesis, so agreement alone does not show the devnet produced a chain;
        # without a horizon no watchdog catches it either. Every Haskell node
        # must report a tip past genesis, in a control run and a vibe run alike.
        haskell_silent = [
            n.name
            for n in self.ev.nodes
            if n.kind == "haskell" and self.node_tally[n.name].past_genesis == 0
        ]
        if haskell_silent:
            reasons.append(
                f"control: {', '.join(haskell_silent)} reported no tip past genesis in a judged round"
            )
        observed: bool | None
        if self.run == RUN_HASKELL_CONTROL:
            observed = None
            if agreed["control"] is None:
                reasons.append("control: no pair of Haskell nodes to compare")
        else:
            # Every monitored vibe node must have produced something: one that
            # only reported genesis beside another that followed the chain is
            # still a vibe node that produced nothing.
            silent = [n for n in self.vibe_nodes if self.node_tally[n].past_genesis == 0]
            observed = bool(self.vibe_nodes) and not silent
            if not self.vibe_nodes:
                reasons.append(
                    "vibe: no vibe node is monitored; a run without vibe is judged only"
                    " when declared a Haskell-only control (--haskell-control)"
                )
            elif agreed["vibe"] is None:
                reasons.append("vibe: no Haskell node to compare vibe with")
            elif len(silent) == len(self.vibe_nodes):
                reasons.append("vibe: no vibe node reported a tip past genesis in a judged round")
            elif silent:
                reasons.append(
                    f"vibe: {', '.join(silent)} reported no tip past genesis in a judged round"
                )
        return {
            "run": self.run,
            "vibe_observed": observed,
            "vibe_agreed": agreed["vibe"],
            "control_agreed": agreed["control"],
            "watchdog_ok": watchdog_ok,
            "ok": not reasons,
            "reasons": reasons,
        }

    def to_dict(
        self, ended: float | None = None, *, interrupted: bool = False
    ) -> dict[str, object]:
        ev = self.ev
        classes = {c: t.to_dict() for c, t in self.class_tally.items()}
        failures: dict[str, int] = {}
        for t in self.class_tally.values():
            for k, n in t.failures.items():
                failures[k] = failures.get(k, 0) + n
        if self.trip_count:
            failures["stall"] = self.trip_count
        verdict = self.verdict()
        verdicts = {RULE_STRICT: self.verdict(RULE_STRICT)}
        if self.window is not None:
            verdicts[RULE_WINDOW] = self.verdict(RULE_WINDOW)
        return {
            "tool": "vibe.tools.oracle.tipmon",
            "format": SUMMARY_FORMAT,
            "rule": ev.rule,
            "verdict_rule": self.verdict_rule,
            "run": self.run,
            "started": round(self.started, 3),
            "ended": round(ended, 3) if ended is not None else None,
            "first_round": self.first_ts,
            "last_round": self.last_ts,
            "interrupted": interrupted,
            "interval_s": ev.interval_s,
            "grace_s": ev.grace_s,
            "probe_timeout_s": self.probe_timeout_s,
            "window_slots": ev.window_slots,
            "window_seconds": self.window_seconds,
            "nodes": {
                n.name: {
                    "kind": n.kind,
                    "method": n.method,
                    "target": n.target,
                    "samples": self.node_tally[n.name].samples,
                    "ok": self.node_tally[n.name].ok,
                    "past_genesis": self.node_tally[n.name].past_genesis,
                    "failures": dict(sorted(self.node_tally[n.name].failures.items())),
                    "first_tip": _tip_dict(self.node_tally[n.name].first_tip),
                    "last_tip": _tip_dict(self.node_tally[n.name].last_tip),
                    "max_quiet_s": (
                        round(self.watchdogs[n.name].max_quiet_s, 3)
                        if n.name in self.watchdogs
                        else None
                    ),
                    **(
                        {"head_moves": dict(ev.head_moves[n.name])}
                        if isinstance(ev, AncestryEvaluator)
                        else {}
                    ),
                }
                for n in ev.nodes
            },
            "pairs": {
                f"{a}|{b}": {"class": ev.pair_class((a, b)), **self.pair_tally[(a, b)].to_dict()}
                for a, b in ev.pairs
            },
            "classes": classes,
            "failures_by_kind": dict(sorted(failures.items())),
            "spans": {c: [s.to_dict() for s in spans] for c, spans in self.spans.items()},
            "spans_dropped": self.spans_dropped,
            "windows": [
                {
                    "start": w["start"],
                    "end": w["end"],
                    "classes": {c: t.to_dict() for c, t in w["classes"].items()},  # type: ignore[attr-defined]
                    "watchdog_trips": w["watchdog_trips"],
                }
                for _, w in sorted(self.windows.items())
            ],
            **(
                {
                    "forks": {
                        "count": ev.fork_count,
                        "listed": [
                            {**f, "hashes": sorted(f["hashes"])}  # type: ignore[call-overload]
                            for f in ev.forks
                        ],
                    }
                }
                if isinstance(ev, AncestryEvaluator)
                else {}
            ),
            "watchdog": {
                "horizon": None if self.horizon is None else self.horizon.to_dict(),
                "trip_count": self.trip_count,
                "trips": [t.to_dict() for t in self.trips],
            },
            "window": None if self.window is None else self.window.to_dict(),
            "verdicts": verdicts,
            "verdict": verdict,
        }


# ---------------------------------------------------------------------------
# The monitor
# ---------------------------------------------------------------------------


def steady_clock(
    wall: Callable[[], float] = time.time, mono: Callable[[], float] = time.monotonic
) -> Callable[[], float]:
    """Epoch seconds that never step: the wall clock read once, then the monotonic clock.

    Round times order the evidence (history, lookahead, fork evidence) and
    run the stall clocks, so a wall-clock step (an NTP correction) must not
    reach them. ``ChainWatchdog`` reads ``getCurrentTime`` (ChainWatchdog.hs:
    102, :109); over a run the two differ only by such steps.
    """
    offset = wall() - mono()
    return lambda: offset + mono()


def rule_for(nodes: Sequence[NodeSpec]) -> str:
    """The ancestry rule when every node is followed (``n2n``), else the sampled rule."""
    methods = {n.method for n in nodes}
    if "n2n" in methods and methods != {"n2n"}:
        raise ValueError(
            "the chain-sync follower (n2n) judges every node by ancestry: do not mix it"
            f" with cli or ping nodes ({sorted(methods)})"
        )
    return RULE_ANCESTRY if methods == {"n2n"} else RULE_SAMPLED


class FollowerPool:
    """One :class:`~vibe.tools.oracle.tipmon_follow.Follower` per ``n2n`` node; a round source."""

    def __init__(
        self,
        nodes: Sequence[NodeSpec],
        magic: int,
        *,
        window_slots: int = WINDOW_SLOTS,
        probe_timeout_s: float = PROBE_TIMEOUT_S,
        keepalive_s: float = DEFAULT_KEEPALIVE_S,
        reconnect_s: float = 1.0,
        connect: Callable[[NodeSpec], Callable[[], socket.socket]] | None = None,
        recorders: Mapping[str, Callable[[str, bytes], None]] | None = None,
    ) -> None:
        def tcp(node: NodeSpec) -> Callable[[], socket.socket]:
            host, _, port = node.target.rpartition(":")
            return tipmon_follow.tcp_connect(host.strip("[]"), int(port), probe_timeout_s)

        connect = connect or tcp
        self.followers = {
            n.name: tipmon_follow.Follower(
                n.name,
                connect(n),
                magic,
                window_slots=window_slots,
                liveness_timeout=probe_timeout_s,
                keepalive_interval=keepalive_s,
                reconnect_delay=reconnect_s,
                recorder=(recorders or {}).get(n.name),
            )
            for n in nodes
        }

    def start(self) -> FollowerPool:
        for f in self.followers.values():
            f.start()
        return self

    def stop(self) -> None:
        for f in self.followers.values():
            f.stop()

    def snapshot(
        self,
    ) -> tuple[dict[str, NodeSample], tuple[tuple[str, int, int, str | None], ...]]:
        """Every follower's head or failure, and the new headers (each once)."""
        samples: dict[str, NodeSample] = {}
        headers: dict[str, tuple[str, int, int, str | None]] = {}
        for name, f in self.followers.items():
            try:
                s = f.snapshot()
            except Exception as e:  # noqa: BLE001 - a follower bug is a failure, never agreement
                samples[name] = NodeSample(None, "protocol", f"follower error: {e!r}"[:300])
                continue
            for h in s.new_headers:
                key = "0x" + h.hash.hex()
                headers.setdefault(
                    key, (key, h.slot, h.block, None if h.prev is None else "0x" + h.prev.hex())
                )
            if not s.ok:
                samples[name] = NodeSample(None, s.error, s.detail, s.rtt_s)
                continue
            head = s.head
            tip = (
                GENESIS_TIP if head is None else Tip(head.slot, head.block, "0x" + head.hash.hex())
            )
            lag = None if s.tip_block is None else max(0, s.tip_block - tip.block)
            samples[name] = NodeSample(tip, latency_s=s.rtt_s, lag=lag)
        return samples, tuple(headers.values())


class TipMon:
    """Samples every node, keeps the histories, judges agreement and runs the watchdogs.

    Implements :class:`vibe.tools.oracle.types.TipMonitor`. With a ``source``
    (a :class:`FollowerPool`) the rounds are follower snapshots judged by the
    ancestry rule; otherwise ``probe`` reads each node's tip (the sampled
    rule).
    """

    def __init__(
        self,
        nodes: Sequence[NodeSpec],
        probe: Callable[[NodeSpec], NodeSample],
        *,
        source: FollowerPool | None = None,
        rule: str | None = None,
        horizon: Horizon | None = None,
        window_slots: int = WINDOW_SLOTS,
        grace_s: float = DEFAULT_GRACE_S,
        interval_s: float = DEFAULT_INTERVAL_S,
        probe_timeout_s: float = PROBE_TIMEOUT_S,
        window_seconds: float = 3600.0,
        clock: Callable[[], float] | None = None,
        sink: Callable[[Round], None] | None = None,
        started: float | None = None,
        haskell_control: bool = False,
        verdict_rule: str = RULE_WINDOW,
        startup_timeout_s: float = DEFAULT_STARTUP_TIMEOUT_S,
    ) -> None:
        self.nodes = list(nodes)
        self.probe = probe
        self.source = source
        self.rule = rule if rule is not None else rule_for(nodes)
        if source is not None and self.rule != RULE_ANCESTRY:
            raise ValueError("a follower source is judged by the ancestry rule")
        self.clock = steady_clock() if clock is None else clock
        self.sink = sink
        self.evaluator = make_evaluator(
            nodes,
            self.rule,
            window_slots=window_slots,
            grace_s=grace_s,
            interval_s=interval_s,
            probe_timeout_s=probe_timeout_s,
            startup_timeout_s=startup_timeout_s,
        )
        self.started = self.clock() if started is None else started
        self.summary = Summary(
            self.evaluator,
            horizon=horizon,
            window_seconds=window_seconds,
            started=self.started,
            probe_timeout_s=probe_timeout_s,
            haskell_control=haskell_control,
            verdict_rule=verdict_rule,
        )
        if horizon is not None:
            # "no block can appear before genesis start" (ChainWatchdog.hs:101-102)
            start = max(horizon.system_start, self.started)
            self.summary.watchdogs = {
                n.name: StallWatchdog(n.name, horizon.stall_timeout_s, start) for n in nodes
            }
        self._next_index = 0
        self.latest: Round | None = None
        self._pool: ThreadPoolExecutor | None = None

    # -- feeding ----------------------------------------------------------------

    def ingest(self, rnd: Round) -> None:
        """Record one round (live or replayed)."""
        if self.latest is not None and rnd.ts < self.latest.ts:
            rnd = replace(rnd, ts=self.latest.ts)  # never back
        self.latest = rnd
        self._next_index = rnd.index + 1
        if self.sink is not None:
            self.sink(rnd)
        self.summary.add_sample_round(rnd)
        if not rnd.tail:
            for name, wd in self.summary.watchdogs.items():
                s = rnd.samples.get(name, MISSING)
                trip = wd.observe(rnd.ts, s.tip)
                if trip is not None:
                    self.summary.add_trip(trip)
        for e in self.evaluator.ingest(rnd):
            self.summary.add(e)

    def poll(self, tail: bool = False) -> Round:
        """Probe every node at once (or snapshot every follower) and ingest the round."""
        if self.source is not None:
            ts = self.clock()
            try:
                samples, headers = self.source.snapshot()
            except Exception as e:  # noqa: BLE001 - a source bug is a failure, never agreement
                samples = {
                    n.name: NodeSample(None, "protocol", f"follower error: {e!r}"[:300])
                    for n in self.nodes
                }
                headers = ()
            rnd = Round(self._next_index, ts, samples, tail, 2, headers)
            self.ingest(rnd)
            return rnd
        if self._pool is None:
            self._pool = ThreadPoolExecutor(max_workers=len(self.nodes))
        ts = self.clock()
        futures = {n.name: self._pool.submit(self.probe, n) for n in self.nodes}
        samples = {}
        for name, fut in futures.items():
            try:
                samples[name] = fut.result()
            except Exception as e:  # noqa: BLE001 - a probe bug is a failure, never agreement
                samples[name] = NodeSample(None, "unreachable", f"probe error: {e!r}"[:300])
        rnd = Round(self._next_index, ts, samples, tail)
        self.ingest(rnd)
        return rnd

    def finish(self) -> None:
        for e in self.evaluator.finish():
            self.summary.add(e)
        if self.source is not None:
            self.source.stop()
        if self._pool is not None:
            self._pool.shutdown(wait=False)
            self._pool = None

    # -- TipMonitor -------------------------------------------------------------

    def sample(self) -> dict[str, PingTip | None]:
        rnd = self.poll()
        return {
            n: (s.tip.to_ping(s.latency_s) if s.tip is not None else None)
            for n, s in rnd.samples.items()
        }

    def agreement(self, window_slots: int = WINDOW_SLOTS) -> TipAgreementReport:
        """The latest round's verdict under the verdict rule, no lookahead; fails closed.

        A pair whose node has not started yet (window rule) is not agreement
        either; unconfirmed episodes are stepped from the last judged round's.
        """
        rnd = self.latest
        if rnd is None:
            return TipAgreementReport(window_slots, False, {}, "no sample yet")
        tips = {
            n: (s.tip.to_ping(s.latency_s) if s.tip is not None else None)
            for n, s in rnd.samples.items()
        }
        ev = self.evaluator
        if self.summary.verdict_rule == RULE_WINDOW and isinstance(ev, AncestryEvaluator):
            verdicts = ev.decide_window(rnd, rnd.ts, window_slots)
        else:
            verdicts = ev.decide(rnd, rnd.ts, window_slots)
        bad = [f"{a}|{b}: {r.kind}" for (a, b), r in verdicts.items() if not r.ok]
        return TipAgreementReport(
            window_slots, not bad, tips, "; ".join(bad) if bad else "all pairs agree"
        )


def replay(
    rounds: Iterable[Round],
    nodes: Sequence[NodeSpec],
    *,
    horizon: Horizon | None = None,
    since: float | None = None,
    until: float | None = None,
    haskell_control: bool = False,
    verdict_rule: str = RULE_WINDOW,
    startup_timeout_s: float = DEFAULT_STARTUP_TIMEOUT_S,
    **kw: float,
) -> dict[str, object]:
    """Recompute a summary from recorded rounds.

    Only rounds in ``[since, until]`` are judged and counted; the rounds
    before and after are context (history before, lookahead after), like the
    live monitor's tail. ``haskell_control`` judges the rounds as a declared
    Haskell-only control run (``verdict.run``). ``verdict_rule`` picks the
    judgement that decides ``verdict`` (both are in ``verdicts``); the start-up
    timeout counts from the first recorded round, context included.
    """
    sel = list(rounds)
    formats = {r.format for r in sel}
    if len(formats) > 1:
        raise ValueError(f"samples mix formats {sorted(formats)}")
    rule = RULE_ANCESTRY if formats == {2} else RULE_SAMPLED
    counted = [
        r
        for r in sel
        if not r.tail and (since is None or r.ts >= since) and (until is None or r.ts <= until)
    ]
    if not counted:
        raise ValueError("no rounds in the range")
    started = since if since is not None else counted[0].ts
    mon = TipMon(
        nodes,
        lambda n: MISSING,
        horizon=horizon,
        started=started,
        clock=lambda: started,
        haskell_control=haskell_control,
        rule=rule,
        verdict_rule=verdict_rule,
        startup_timeout_s=startup_timeout_s,
        **kw,
    )
    if horizon is not None:
        # The watchdog clocks run from the first recorded round, so a stall
        # that began before ``since`` trips at the right time.
        start = max(horizon.system_start, sel[0].ts)
        for wd in mon.summary.watchdogs.values():
            wd.last_advance = start
    for r in sel:
        before = since is not None and r.ts < since
        if before:
            for name, wd in mon.summary.watchdogs.items():
                wd.observe(
                    r.ts, r.samples.get(name, MISSING).tip
                )  # trips before the range are dropped
        context = r.tail or before or (until is not None and r.ts > until)
        mon.ingest(replace(r, tail=context))
    mon.finish()
    return mon.summary.to_dict(until if until is not None else counted[-1].ts)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _nodes(args: argparse.Namespace) -> list[NodeSpec]:
    specs = list(args.node or [])
    if not specs and os.environ.get("TIPMON_NODES"):
        specs = [s for s in os.environ["TIPMON_NODES"].split(",") if s.strip()]
    nodes = [NodeSpec.parse(s.strip()) for s in specs]
    vibe = [n.name for n in nodes if n.kind != "haskell"]
    if getattr(args, "haskell_control", False) and vibe:
        raise SystemExit(
            f"--haskell-control: a Haskell-only control run monitors no vibe node, got {vibe}"
        )
    return nodes


def _write_json(path: Path, obj: object) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n")
    tmp.replace(path)


def _cmd_run(args: argparse.Namespace) -> int:
    nodes = _nodes(args)
    horizon = load_horizon(args.genesis) if args.genesis else None
    args.out.mkdir(parents=True, exist_ok=True)
    samples_path = args.out / "samples.jsonl"
    summary_path = args.out / "summary.json"
    fh = samples_path.open("a")

    def sink(rnd: Round) -> None:
        fh.write(rnd.to_json() + "\n")
        fh.flush()

    try:
        rule = rule_for(nodes)
    except ValueError as e:
        raise SystemExit(str(e)) from None
    probe = CliProbe(args.magic, cardano_cli=args.cardano_cli, timeout_s=args.probe_timeout)
    source = None
    if rule == RULE_ANCESTRY:
        source = FollowerPool(
            nodes,
            args.magic,
            window_slots=args.window_slots,
            probe_timeout_s=args.probe_timeout,
            keepalive_s=args.keepalive,
        ).start()
    mon = TipMon(
        nodes,
        probe,
        source=source,
        horizon=horizon,
        window_slots=args.window_slots,
        grace_s=args.grace,
        interval_s=args.interval,
        probe_timeout_s=args.probe_timeout,
        window_seconds=args.window_seconds,
        sink=sink,
        haskell_control=args.haskell_control,
        verdict_rule=args.rule,
        startup_timeout_s=args.startup_timeout,
    )

    # PID 1 in a container ignores SIGTERM unless it handles it.
    def stop(signum: int, _frame: object) -> None:
        raise KeyboardInterrupt(signum)

    signal.signal(signal.SIGTERM, stop)
    duration = args.duration
    end = None if duration is None else mon.started + duration
    tail_end = None if end is None else end + args.grace
    interrupted = False
    last_write = 0.0
    print(
        json.dumps(
            {
                "tipmon": "start",
                "nodes": [n.name for n in nodes],
                "rule": mon.rule,
                "verdict_rule": mon.summary.verdict_rule,
                "run": mon.summary.run,
                "horizon": horizon.to_dict() if horizon else None,
            }
        ),
        flush=True,
    )
    try:
        while tail_end is None or mon.clock() < tail_end:
            tick = time.monotonic()
            rnd = mon.poll(tail=end is not None and mon.clock() > end)
            if args.verbose:
                print(rnd.to_json(), flush=True)
            if time.monotonic() - last_write >= 60:
                _write_json(summary_path, mon.summary.to_dict(mon.clock()))
                last_write = time.monotonic()
            time.sleep(max(0.0, args.interval - (time.monotonic() - tick)))
    except KeyboardInterrupt:
        interrupted = True
    mon.finish()
    fh.close()
    summary = mon.summary.to_dict(mon.clock(), interrupted=interrupted)
    _write_json(summary_path, summary)
    print(json.dumps({"tipmon": "end", "verdict": summary["verdict"]}), flush=True)
    return 0 if summary["verdict"]["ok"] else 1  # type: ignore[index]


def _cmd_replay(args: argparse.Namespace) -> int:
    nodes = _nodes(args)
    rounds = read_rounds(args.samples.read_text().splitlines())
    if not nodes:
        raise SystemExit("replay needs --node (or TIPMON_NODES) to know each node's kind")
    horizon = load_horizon(args.genesis) if args.genesis else None
    summary = replay(
        rounds,
        nodes,
        horizon=horizon,
        since=args.since,
        until=args.until,
        haskell_control=args.haskell_control,
        verdict_rule=args.rule,
        startup_timeout_s=args.startup_timeout,
        window_slots=args.window_slots,
        grace_s=args.grace,
        interval_s=args.interval,
        probe_timeout_s=args.probe_timeout,
        window_seconds=args.window_seconds,
    )
    text = json.dumps(summary, indent=2, sort_keys=True)
    if args.out:
        args.out.write_text(text + "\n")
    print(text)
    return 0 if summary["verdict"]["ok"] else 1  # type: ignore[index]


def _cmd_follow(args: argparse.Namespace) -> int:
    """Follow nodes for a while and print their state each interval (capture and smoke)."""
    nodes = _nodes(args)
    if not nodes or any(n.method != "n2n" for n in nodes):
        raise SystemExit("follow needs --node NAME=KIND:n2n:HOST:PORT (or TIPMON_NODES)")
    recorders: dict[str, tipmon_follow.TranscriptRecorder] = {}
    if args.record:
        args.record.mkdir(parents=True, exist_ok=True)
        for n in nodes:
            recorders[n.name] = tipmon_follow.TranscriptRecorder(
                args.record / f"{n.name}.jsonl",
                {
                    "node": n.name,
                    "kind": n.kind,
                    "magic": args.magic,
                    "versions": list(tipmon_follow.N2N_VERSIONS),
                },
            )
    pool = FollowerPool(
        nodes,
        args.magic,
        window_slots=args.window_slots,
        probe_timeout_s=args.probe_timeout,
        keepalive_s=args.keepalive,
        recorders=recorders,
    ).start()
    end = time.monotonic() + args.duration
    try:
        while time.monotonic() < end:
            time.sleep(args.interval)
            samples, headers = pool.snapshot()
            row = {n: s.to_dict() for n, s in samples.items()}
            print(
                json.dumps(
                    {"t": round(time.time(), 3), "new_headers": len(headers), "nodes": row},
                    sort_keys=True,
                ),
                flush=True,
            )
    except KeyboardInterrupt:
        pass
    pool.stop()
    for r in recorders.values():
        r.close()
    stats = {
        name: {
            "version": f.version,
            "stats": f.stats,
            "followed": len(f.chain()),
            "last_failure": f.last_failure,
        }
        for name, f in pool.followers.items()
    }
    print(json.dumps({"follow": "end", "followers": stats}, sort_keys=True), flush=True)
    return 0


def _cmd_horizon(args: argparse.Namespace) -> int:
    print(json.dumps(load_horizon(args.genesis).to_dict(), indent=2, sort_keys=True))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m vibe.tools.oracle.tipmon", description=__doc__.split("\n")[0]
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--node",
            action="append",
            help="NAME=haskell|vibe:n2n|cli|ping:TARGET (repeatable; default $TIPMON_NODES)",
        )
        p.add_argument("--genesis", type=Path, help="shelley-genesis.json (enables the watchdog)")
        p.add_argument("--window-slots", type=int, default=WINDOW_SLOTS)
        p.add_argument("--grace", type=float, default=DEFAULT_GRACE_S, help="lookahead seconds")
        p.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_S)
        p.add_argument("--probe-timeout", type=float, default=PROBE_TIMEOUT_S)
        p.add_argument("--window-seconds", type=float, default=3600.0)
        p.add_argument(
            "--rule",
            choices=VERDICT_RULES,
            default=RULE_WINDOW,
            help="the judgement that decides the verdict: window (criterion 7, the default"
            " pending Elder's confirmation) or strict (every round on one chain); both are"
            " reported. Sampled (cli/ping) runs have only the strict judgement",
        )
        p.add_argument(
            "--startup-timeout",
            type=float,
            default=DEFAULT_STARTUP_TIMEOUT_S,
            help="seconds from the first round within which every node must be reachable"
            " (window rule: rounds before a node's first reachable round are not judged)",
        )
        p.add_argument(
            "--haskell-control",
            action="store_true",
            help="judge a Haskell-only control run (no vibe node); without it a run"
            " in which vibe produced nothing fails closed",
        )

    p = sub.add_parser("run", help="sample the nodes and write samples.jsonl and summary.json")
    common(p)
    p.add_argument("--magic", type=int, default=int(os.environ.get("TIPMON_MAGIC", "42")))
    env_duration = os.environ.get("TIPMON_DURATION")
    p.add_argument(
        "--duration",
        type=float,
        default=float(env_duration) if env_duration else None,
        help="seconds (default $TIPMON_DURATION, else until stopped)",
    )
    p.add_argument("--cardano-cli", default="cardano-cli")
    p.add_argument(
        "--keepalive",
        type=float,
        default=DEFAULT_KEEPALIVE_S,
        help="seconds between the followers' keep-alive requests",
    )
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--verbose", action="store_true", help="print every round")
    p.set_defaults(func=_cmd_run)

    p = sub.add_parser("replay", help="recompute a summary from samples.jsonl")
    common(p)
    p.add_argument("--samples", type=Path, required=True)
    p.add_argument("--since", type=float)
    p.add_argument("--until", type=float)
    p.add_argument("--out", type=Path)
    p.set_defaults(func=_cmd_replay)

    p = sub.add_parser(
        "follow", help="follow n2n nodes and print their state (capture with --record)"
    )
    p.add_argument("--node", action="append", help="NAME=haskell|vibe:n2n:HOST:PORT (repeatable)")
    p.add_argument("--magic", type=int, default=int(os.environ.get("TIPMON_MAGIC", "42")))
    p.add_argument("--duration", type=float, default=60.0)
    p.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_S)
    p.add_argument("--window-slots", type=int, default=WINDOW_SLOTS)
    p.add_argument("--probe-timeout", type=float, default=PROBE_TIMEOUT_S)
    p.add_argument("--keepalive", type=float, default=DEFAULT_KEEPALIVE_S)
    p.add_argument("--record", type=Path, help="write each node's SDU transcript here")
    p.set_defaults(func=_cmd_follow)

    p = sub.add_parser("horizon", help="print the ChainWatchdog horizon of a genesis")
    p.add_argument("--genesis", type=Path, required=True)
    p.set_defaults(func=_cmd_horizon)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
