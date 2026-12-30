"""Freeze Haskell's own Genesis components and Genesis tests as JSONL vectors (M7.0.16).

The ``genesis-traces`` image (``infra/ledger-oracle/genesis-traces/``,
README.md "Genesis traces") links ouroboros-consensus 5.5.0.0,
ouroboros-network 2.1.1.0 and cardano-diffusion 1.4.1.0 from the
cardano-node 11.2.4 build plan, and compiles Haskell's own Genesis test
modules (the consensus-diffusion-test suite and the leaky bucket's tests)
next to an exporter. Each subcommand answers one family of vectors:

=================  =======================================================================
family             Haskell code that answers
=================  =======================================================================
config             ``mkGenesisConfig`` after cardano-node's own ``LowLevelGenesisOptions``
                   parser and ``ConsensusMode`` default (``Orphans.hs:49-59``,
                   ``POM.hs:398/410/835/839/957-963``)
leaky-bucket-*     ``Ouroboros.Consensus.Util.LeakyBucket`` under IOSim, the test's own
                   actions, generator and model (``LeakyBucket/Tests.hs``)
gsm-*              ``Ouroboros.Consensus.Node.GSM`` under IOSim, driven by the GSM test's
                   own model, generator and ``perform`` (``Test/Consensus/GSM.hs``)
gdd-*              ``sharedCandidatePrefix`` and ``densityDisconnect``
                   (``Genesis/Governor.hs``); ``gdd-static`` draws with the GDD test's
                   ``prop_densityDisconnectStatic`` generator
outbound-state     ``readAssociationMode`` and ``outboundConnectionsState``
                   (cardano-diffusion ``Governor/Types.hs``), the trusted-state rule
fetch-genesis      ``fetchDecisionsGenesisM`` (``BlockFetch/Decision/Genesis.hs``)
peer-sim           every scenario of the Genesis ``TestSuite`` (Uniform, CSJ, GDD,
                   LongRangeAttack, LoE, LoP) through the peer simulator, with the CSJ
                   roles and events of every run
=================  =======================================================================

The ``*-gen``, ``gdd-static`` and ``peer-sim`` families draw their inputs with
Haskell's own generators from fixed seeds (the exporter writes the inputs it
drew). The other families read inputs that this module generates, from fixed
seeds or as enumerations (:func:`inputs`). The JSON forms are in
``tests/conformance/vectors/genesis/README.md``.

Only a build whose ID is in :data:`PINNED_IMAGES` answers (the image is
built on the devnet host by ``infra/ledger-oracle/scripts/build_genesis_traces.sh``).

Usage (needs a pinned ``vibe-node/genesis-traces:11.2.4-m7016`` image)::

    python -m vibe.tools.oracle.genesis_traces           # write the vectors
    python -m vibe.tools.oracle.genesis_traces --check   # regenerate, compare bytes
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import os
import random
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vibe.tools.oracle.ledger import image_id
from vibe.tools.oracle.toolbox import ImagePin

__all__ = [
    "ALLOW_UNPINNED_ENV",
    "CARDANO_NODE_SOURCES",
    "DEFAULT_IMAGE",
    "EXPORTER_DIR",
    "FAMILIES",
    "OUT_DIR",
    "PEER_SIM",
    "PINNED_IMAGES",
    "Family",
    "PeerSim",
    "config_cases",
    "fetch_genesis_cases",
    "gdd_cases",
    "gsm_cases",
    "haskell_sources",
    "is_pinned",
    "leaky_bucket_cases",
    "load",
    "main",
    "outbound_cases",
    "tarball_to_vendor",
]

REPO = Path(__file__).resolve().parents[6]
OUT_DIR = REPO / "tests/conformance/vectors/genesis"
EXPORTER_DIR = REPO / "infra/ledger-oracle/genesis-traces"
DEFAULT_IMAGE = "vibe-node/genesis-traces:11.2.4-m7016"
ALLOW_UNPINNED_ENV = "VIBE_GENESIS_TRACES_ALLOW_UNPINNED"

PINNED_IMAGES: tuple[ImagePin, ...] = (
    ImagePin(
        arch="amd64",
        # Built on the classic (overlay2) store only: no containerd-store build
        # exists, so there is no manifest digest to pin.
        manifest_digest="",
        config_digest="sha256:9aca8e8099e7124d50c4b7a4a622301dcd478a43fe8f946f76f9e382b3f83b73",
    ),
)
"""Reproducible builds of ``infra/ledger-oracle/genesis-traces/Dockerfile``.

``config_digest`` is the image ID under Docker's classic store. Built on the
devnet host by ``infra/ledger-oracle/scripts/build_genesis_traces.sh``, twice
(the second time with ``gt-build`` uncached), with the same ID both times, on
``vibe-node/ledger-oracle-deps:11.2.4-m7010`` image
``sha256:414a83719408ee94749e869bd8e2edb9ffd9ca98a10aca147c995b9e52423592``.
README.md, "Genesis traces", records the same IDs and the ``--version`` JSON.
"""

#: ouroboros-consensus commit of the 5.5.0.0 release (vendor/ouroboros-consensus).
CONSENSUS_COMMIT = "88ae3dbc203891130b77247d9efd0f5606da1533"
#: ouroboros-network commit of ouroboros-network 2.1.1.0 and cardano-diffusion 1.4.1.0.
NETWORK_COMMIT = "f4bf3dd066553e48695800a4df0c5b0870060400"
#: cardano-node 11.2.4 (vendor/cardano-node).
NODE_COMMIT = "206291115de9cc2c6661827e60748468062f421b"

#: cardano-node sources the ``config`` family copies from (path under
#: vendor/cardano-node): the ``FromJSON GenesisConfigFlags`` instance
#: (Orphans.hs:49-59, copied verbatim into GenesisTraces/Config.hs) and the
#: configuration parser whose Genesis steps the exporter repeats (POM.hs).
CARDANO_NODE_SOURCES: dict[str, str] = {
    "cardano-node/src/Cardano/Node/Orphans.hs": (
        "37c13873c20962c815d249fea1b5af672bc2919d0e65d511d5224882dff404cb"
    ),
    "cardano-node/src/Cardano/Node/Configuration/POM.hs": (
        "66c3b47938cf48367ac2c19e23199ee384f5fdbe9d9c381b5723ad0fe6006ec3"
    ),
}

_TARBALL_ROOTS = {
    "ouroboros-consensus-5.5.0.0": "ouroboros-consensus",
    "ouroboros-network-2.1.1.0": "ouroboros-network/ouroboros-network",
    "cardano-diffusion-1.4.1.0": "ouroboros-network/cardano-diffusion",
}


def tarball_to_vendor(path: str) -> str:
    """A release-tarball path of the manifests as a path under ``vendor/``."""
    top, rest = path.split("/", 1)
    return f"{_TARBALL_ROOTS[top]}/{rest}"


def _manifest(name: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in (EXPORTER_DIR / name).read_text().splitlines():
        if line.strip():
            sha, path = line.split("  ", 1)
            out[path] = sha
    return out


def haskell_sources() -> dict[str, str]:
    """Every Haskell source the image compiles or whose behaviour it records.

    Keys are paths under ``vendor/`` and values their SHA-256: the test modules
    the exporter compiles (``upstream-copy.sha256``) and the library modules
    the vectors exercise (``upstream-check.sha256``), both of which the
    Dockerfile checks on the release tarballs and the offline test on
    ``vendor/`` at the 11.2.4 pins.
    """
    out = {}
    for name in ("upstream-copy.sha256", "upstream-check.sha256"):
        for path, sha in _manifest(name).items():
            out[tarball_to_vendor(path)] = sha
    return dict(sorted(out.items()))


# ---------------------------------------------------------------------------
# Families
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Family:
    """One vector file: an exporter command and, for stdin commands, its inputs."""

    name: str
    command: tuple[str, ...]
    #: The haskell function(s) that answer, for the meta file.
    function: str
    #: Input cases (each with an ``"id"``), or None when the exporter draws them.
    inputs: Callable[[], list[dict[str, Any]]] | None = None
    #: The generation rule, for the meta file.
    rule: str = ""

    @property
    def path(self) -> Path:
        return OUT_DIR / f"{self.name}.jsonl"

    @property
    def meta_path(self) -> Path:
        return OUT_DIR / f"{self.name}.meta.json"


@dataclass(frozen=True, slots=True)
class PeerSim:
    """The peer-simulator family: every Genesis TestSuite key, ``count`` cases each."""

    seed0: int = 801_600_000
    count: int = 10
    #: Key ``k`` draws its cases from seeds ``seed0 + k * stride + i``.
    stride: int = 10_000
    #: The Haskell code that answers, for the meta file.
    function: str = (
        "the Genesis TestSuite's ConformanceTests through runGenesisTest, "
        "ctProperty .&&. hasOnlyExpectedExceptions"
    )

    def seed_for(self, key: int) -> int:
        return self.seed0 + key * self.stride

    @staticmethod
    def key_path(key: int) -> Path:
        return OUT_DIR / f"peer-sim_{key:02d}.jsonl"

    @property
    def keys_path(self) -> Path:
        return OUT_DIR / "peer-sim-keys.jsonl"

    @property
    def meta_path(self) -> Path:
        return OUT_DIR / "peer-sim.meta.json"

    @property
    def command(self) -> list[str]:
        """The exporter command the meta records (``KEY`` stands for each key)."""
        return ["peer-sim", "run", "KEY", f"{self.seed0} + KEY * {self.stride}", str(self.count)]

    @property
    def rule(self) -> str:
        """The generation rule, for the meta file."""
        return (
            f"key k (peer-sim list order): {self.count} cases, seeds {self.seed0} + k * "
            f"{self.stride} + i, size (i * max_size) // (count - 1) with the test's adjusted max size"
        )


PEER_SIM = PeerSim()

_PS = 10**12


def _rat(n: int, d: int = 1) -> list[int]:
    return [n, d]


# --- config (T9) ------------------------------------------------------------


def config_cases() -> list[dict[str, Any]]:
    """Configuration files' Genesis keys: defaults, each flag, each value, bad values.

    Each case is the top-level object of a legacy (flat) cardano-node
    configuration file; only ``ConsensusMode`` and ``LowLevelGenesisOptions``
    are read (POM.hs:398, :410).
    """
    flags_off = [{"EnableCSJ": False}, {"EnableLoEAndGDD": False}, {"EnableLoP": False}]
    values: list[dict[str, Any]] = [
        {"BlockFetchGracePeriod": 0},
        {"BlockFetchGracePeriod": 7},
        {"BlockFetchGracePeriod": 2.5},
        {"BucketCapacity": 0},
        {"BucketCapacity": 50000},
        {"BucketRate": 0},
        {"BucketRate": 1},
        {"BucketRate": 2000},
        {"CSJJumpSize": 0},
        {"CSJJumpSize": 1},
        {"CSJJumpSize": 1000},
        {"GDDRateLimit": 0},
        {"GDDRateLimit": 0.5},
        {"GDDRateLimit": 3},
        {
            "EnableCSJ": True,
            "EnableLoEAndGDD": True,
            "EnableLoP": True,
            "BlockFetchGracePeriod": 9,
            "BucketCapacity": 1000,
            "BucketRate": 5,
            "CSJJumpSize": 864,
            "GDDRateLimit": 2,
        },
    ]
    bad: list[Any] = [
        {"BucketCapacity": "100"},
        {"BucketRate": 1.5},
        {"CSJJumpSize": -1},
        {"EnableCSJ": "yes"},
        {"GDDRateLimit": "1s"},
        [],
        "GenesisMode",
        None,
    ]
    configs: list[dict[str, Any]] = [
        {},
        {"ConsensusMode": "PraosMode"},
        {"ConsensusMode": "GenesisMode"},
        {"ConsensusMode": "Genesis"},
        {"ConsensusMode": None},
        {"LowLevelGenesisOptions": {}},
        {"LowLevelGenesisOptions": None},
        {"ConsensusMode": "PraosMode", "LowLevelGenesisOptions": {"EnableLoP": False}},
        {"ConsensusMode": "GenesisMode", "LowLevelGenesisOptions": {}},
        {"ConsensusMode": "GenesisMode", "LowLevelGenesisOptions": None},
        {"ConsensusMode": "GenesisMode", "LowLevelGenesisOptions": {"Unknown": 1}},
    ]
    for opts in flags_off + values + bad:
        configs.append({"ConsensusMode": "GenesisMode", "LowLevelGenesisOptions": opts})
    for a, b in itertools.combinations(flags_off, 2):
        configs.append({"ConsensusMode": "GenesisMode", "LowLevelGenesisOptions": {**a, **b}})
    configs.append(
        {
            "ConsensusMode": "GenesisMode",
            "LowLevelGenesisOptions": {
                "EnableCSJ": False,
                "EnableLoEAndGDD": False,
                "EnableLoP": False,
            },
        }
    )
    return [{"id": i, "config": c} for i, c in enumerate(configs)]


# --- leaky bucket (T1(b)) -----------------------------------------------------


def _bucket(capacity: list[int], rate: list[int], throw: bool = True) -> dict[str, Any]:
    return {"capacity": capacity, "rate": rate, "throw_on_empty": throw}


def leaky_bucket_cases() -> list[dict[str, Any]]:
    """Hand-picked leaky-bucket runs at the edges the generator rarely hits.

    Times are picoseconds, tokens and rates ``[num, den]``. Each run starts
    full (``evalAgainstBucket`` initial level = capacity).
    """
    s = _PS
    c11 = _bucket(_rat(1), _rat(1))
    cases: list[tuple[dict[str, Any], list[dict[str, Any]]]] = [
        # Empties exactly at capacity / rate seconds.
        (c11, [{"tag": "Wait", "delay": s}]),
        (c11, [{"tag": "Wait", "delay": s - 1}]),
        (c11, [{"tag": "Wait", "delay": s + 1}]),
        # Without a throw: the bucket stays at 0 and the run continues.
        (
            _bucket(_rat(1), _rat(1), throw=False),
            [{"tag": "Wait", "delay": 3 * s}, {"tag": "Fill", "tokens": _rat(1, 2)}],
        ),
        # Overflow: fill above capacity clamps (fillOnOverflow = True).
        (
            _bucket(_rat(10), _rat(1)),
            [{"tag": "Wait", "delay": 2 * s}, {"tag": "Fill", "tokens": _rat(100)}],
        ),
        # Paused: no leak while paused, leak again after.
        (
            c11,
            [
                {"tag": "SetPaused", "paused": True},
                {"tag": "Wait", "delay": 5 * s},
                {"tag": "SetPaused", "paused": False},
                {"tag": "Wait", "delay": s // 2},
            ],
        ),
        # Pausing twice and resuming twice.
        (
            c11,
            [
                {"tag": "SetPaused", "paused": True},
                {"tag": "SetPaused", "paused": True},
                {"tag": "Wait", "delay": 2 * s},
                {"tag": "SetPaused", "paused": False},
                {"tag": "SetPaused", "paused": False},
                {"tag": "Wait", "delay": s // 4},
            ],
        ),
        # Rate 0: never leaks.
        (_bucket(_rat(1), _rat(0)), [{"tag": "Wait", "delay": 100 * s}]),
        # Capacity 0: empty from the start.
        (_bucket(_rat(0), _rat(1)), [{"tag": "Wait", "delay": 1}]),
        # Config change lowers capacity below the level, then waits.
        (
            _bucket(_rat(10), _rat(1)),
            [{"tag": "SetConfigWait", "config": _bucket(_rat(2), _rat(1)), "delay": s}],
        ),
        # Config change while paused.
        (
            c11,
            [
                {"tag": "SetPaused", "paused": True},
                {"tag": "SetConfigWait", "config": _bucket(_rat(5), _rat(2)), "delay": s},
                {"tag": "SetPaused", "paused": False},
                {"tag": "Wait", "delay": s // 3},
            ],
        ),
        # The node's LoP defaults (Node/Genesis.hs:174-175: capacity 100_000 tokens,
        # rate 500 tokens/s): empties after 200 s, one token buys 2 ms.
        (
            _bucket(_rat(100_000), _rat(500)),
            [
                {"tag": "Wait", "delay": 199 * s},
                {"tag": "Fill", "tokens": _rat(1)},
                {"tag": "Wait", "delay": s + 2 * s // 1000},
            ],
        ),
        # A larger rate than capacity: empties in 5 s.
        (
            _bucket(_rat(5000), _rat(1000)),
            [
                {"tag": "Wait", "delay": 4 * s},
                {"tag": "Fill", "tokens": _rat(1)},
                {"tag": "Wait", "delay": s},
            ],
        ),
        (
            _bucket(_rat(7, 3), _rat(2, 3)),
            [
                {"tag": "Wait", "delay": 3 * s},
                {"tag": "Fill", "tokens": _rat(1, 3)},
                {"tag": "Wait", "delay": s},
            ],
        ),
        # Zero-length waits and fills.
        (
            c11,
            [
                {"tag": "Wait", "delay": 0},
                {"tag": "Fill", "tokens": _rat(0)},
                {"tag": "Wait", "delay": 0},
            ],
        ),
    ]
    return [{"id": i, "config": c, "actions": a} for i, (c, a) in enumerate(cases)]


# --- GSM (T1(c)) ---------------------------------------------------------------

_PEERS = ("Amara", "Bao", "Cait", "Dhani", "Eric")


def _all_peer_sets() -> list[list[str]]:
    return [list(c) for r in range(len(_PEERS) + 1) for c in itertools.combinations(_PEERS, r)]


def gsm_cases() -> list[dict[str, Any]]:
    """Hand-written GSM action sequences (the GSM test's actions; preconditions hold).

    Case 0 is the test's own ``prop_yield_regression`` sequence (GSM.hs:96-117).
    ``haa_satisfied`` lists the peer sets for which the Honest Availability
    Assumption holds (all 32 sets for "always").
    """
    always = _all_peer_sets()
    never: list[list[str]] = []
    two_or_more = [s for s in always if len(s) >= 2]
    a = "Amara"
    b = "Bao"

    def act(tag: str, **kw: Any) -> dict[str, Any]:
        return {"tag": tag, **kw}

    cases: list[tuple[str | None, str, list[list[str]], list[dict[str, Any]]]] = [
        (
            None,
            "YoungEnough",
            always,
            [
                act("NewCandidate", peer=a, blocks=1),
                act("StartIdling", peer=a),
                act("TimePasses", tenths=61),
                act("ExtendSelection", slots=-4),
                act("ReadMarker"),
            ],
        ),
        # TooOld, HAA holds: Syncing at once; candidate idles, selection young enough: CaughtUp.
        (
            "Bao",
            "TooOld",
            always,
            [
                act("NewCandidate", peer=a, blocks=2),
                act("ReadGsmState"),
                act("ExtendSelection", slots=10),
                act("ExtendSelection", slots=1),
                act("StartIdling", peer=a),
                act("ReadGsmState"),
                act("ReadMarker"),
            ],
        ),
        # TooOld, HAA never holds: stays PreSyncing whatever the peers do.
        (
            "Bao",
            "TooOld",
            never,
            [
                act("NewCandidate", peer=a, blocks=0),
                act("NewCandidate", peer=b, blocks=1),
                act("StartIdling", peer=a),
                act("TimePasses", tenths=30),
                act("ReadGsmState"),
            ],
        ),
        # HAA needs two peers: Syncing after the second connects, PreSyncing after a disconnect.
        (
            "Cait",
            "TooOld",
            two_or_more,
            [
                act("NewCandidate", peer=a, blocks=3),
                act("ReadGsmState"),
                act("NewCandidate", peer=b, blocks=3),
                act("ReadGsmState"),
                act("Disconnect", peer=b),
                act("ReadGsmState"),
            ],
        ),
        # CaughtUp, the selection gets old: falls behind after the anti-thrashing limit.
        (
            "Amara",
            "YoungEnough",
            always,
            [
                act("TimePasses", tenths=95),
                act("ReadGsmState"),
                act("NewCandidate", peer=a, blocks=1),
                act("TimePasses", tenths=11),
                act("ReadGsmState"),
                act("ReadMarker"),
            ],
        ),
        # A big TimePasses while CaughtUp.
        (
            "Amara",
            "YoungEnough",
            always,
            [act("TimePasses", tenths=450), act("ReadGsmState"), act("ReadMarker")],
        ),
        # A candidate cut back to the selection's length (ModifyCandidate) is no
        # better: once it idles the node is caught up without extending its
        # selection. (An ExtendSelection here would fail the test's
        # precondition, GSM.hs:617-621: the selection is not behind.)
        (
            "Bao",
            "TooOld",
            always,
            [
                act("NewCandidate", peer=a, blocks=2),
                act("ModifyCandidate", peer=a, blocks=-2),
                act("ReadGsmState"),
                act("StartIdling", peer=a),
                act("ReadGsmState"),
            ],
        ),
    ]
    return [
        {
            "id": i,
            "upstream_peer_bound": bound,
            "initial_judgement": judgement,
            "haa_satisfied": haa,
            "actions": actions,
        }
        for i, (bound, judgement, haa, actions) in enumerate(cases)
    ]


# --- GDD (T1(a)) ---------------------------------------------------------------


def _chain(slots: list[int]) -> list[dict[str, Any]]:
    """The trunk: TestBlock hashes are paths of fork numbers, ``[0] * n`` for block n."""
    return [{"hash": [0] * (n + 1), "slot": slot} for n, slot in enumerate(slots)]


def _fork(prefix: list[dict[str, Any]], fork: int, slots: list[int]) -> list[dict[str, Any]]:
    """A branch after ``prefix``: fork number ``fork`` on its first block, 0 after."""
    path = list(prefix[-1]["hash"]) if prefix else []
    out = []
    for n, slot in enumerate(slots):
        path = [*path, fork if n == 0 else 0]
        out.append({"hash": list(path), "slot": slot})
    return out


def _frag(blocks: list[dict[str, Any]], anchor: Any = "genesis") -> dict[str, Any]:
    return {"anchor": anchor, "blocks": blocks}


def gdd_cases() -> list[dict[str, Any]]:
    """Hand-written GDD inputs: idling peers, peers without headers, ties, k edges.

    ``states`` gives each peer's ``csLatestSlot`` (null = SNothing, "origin",
    or a slot) and ``csIdling``; a peer missing from ``states`` has no
    ChainSyncState (Governor.hs:394).
    """
    trunk = _chain([1, 2, 3, 4, 5, 6, 7, 8, 9, 10])
    sparse = _fork(trunk[:2], 1, [8, 15])
    dense = _fork(trunk[:2], 2, [3, 4, 5, 6])
    cases: list[dict[str, Any]] = []
    at_genesis = _frag(trunk[:2])
    # A selection whose anchor (the immutable tip) is block 2 of the trunk.
    at_block2 = _frag(trunk[2:4], {"slot": 2, "hash": [0, 0], "block_no": 2})

    def add(
        k: int,
        sgen: int,
        cur: dict[str, Any],
        cands: dict[str, list[dict[str, Any]]],
        states: dict[str, tuple[Any, bool]],
    ) -> None:
        cases.append(
            {
                "id": len(cases),
                "k": k,
                "genesis_window": sgen,
                "cur_chain": cur,
                "candidates": [{"peer": p, "fragment": _frag(c)} for p, c in cands.items()],
                "states": [
                    {"peer": p, "latest_slot": s[0], "idling": s[1]} for p, s in states.items()
                ],
            }
        )

    full = {"honest": trunk, "sparse": trunk[:2] + sparse, "dense": trunk[:2] + dense}
    tips: dict[str, Any] = {p: c[-1]["slot"] for p, c in full.items()}
    for sgen in (3, 5, 10):
        for k in (1, 2, 4):
            add(k, sgen, at_genesis, full, {p: (tips[p], False) for p in full})
    # The sparse peer is idling (it says it has nothing more).
    add(2, 5, at_genesis, full, {"honest": (10, False), "sparse": (15, True), "dense": (6, False)})
    # The sparse peer sent no header yet (no ChainSyncState).
    add(2, 5, at_genesis, full, {"honest": (10, False), "dense": (6, False)})
    # Latest slot SNothing and Origin.
    add(
        2,
        5,
        at_genesis,
        full,
        {"honest": (10, False), "sparse": (None, False), "dense": ("origin", False)},
    )
    # Two identical candidates (ties never disconnect each other).
    add(2, 5, at_genesis, {"a": trunk, "b": trunk}, {"a": (10, False), "b": (10, False)})
    # The selection's anchor is block 2: the forks after block 2 and a chain
    # that does not contain block 2 (its suffix is empty, Governor.hs:306-312).
    other = _fork([], 7, [1, 2, 3])
    late = _fork(trunk[:3], 3, [9, 20])
    add(
        2,
        5,
        at_block2,
        {"honest": trunk, "other": other, "late": trunk[:3] + late},
        {"honest": (10, False), "other": (3, False), "late": (20, False)},
    )
    # The honest peer idles behind the adversary.
    add(
        2,
        5,
        at_genesis,
        {"honest": trunk[:4], "dense": trunk[:2] + dense},
        {"honest": (4, True), "dense": (6, False)},
    )
    return cases


# --- trusted-state rule (T1(d)) --------------------------------------------------


def outbound_cases() -> list[dict[str, Any]]:
    """An enumeration over the inputs ``readAssociationMode`` and ``outboundConnectionsState`` read."""
    groups_options: list[list[dict[str, Any]]] = [
        [],
        [{"hot": 1, "warm": 1, "peers": [{"addr": 1, "trustable": True}]}],
        [
            {
                "hot": 1,
                "warm": 2,
                "peers": [{"addr": 1, "trustable": True}, {"addr": 2, "trustable": False}],
            }
        ],
        [
            {"hot": 1, "warm": 1, "peers": [{"addr": 1, "trustable": True}]},
            {"hot": 1, "warm": 1, "peers": [{"addr": 2, "trustable": False}]},
        ],
    ]
    established_options = [[], [1], [1, 2], [1, 10], [10, 11]]
    bootstrap_sets = [([], []), ([10], []), ([10], [10]), ([10, 11], [11])]
    every = list(
        itertools.product(
            (False, True),
            (False, True),
            (None, 0, 2),
            ("PraosMode", "GenesisMode"),
            groups_options,
            established_options,
            bootstrap_sets,
            ((0, 0), (5, 4), (5, 5), (5, 6)),
        )
    )
    # 1200 of the 7680 combinations, the same ones every time.
    picked = sorted(random.Random("genesis-traces/outbound").sample(range(len(every)), 1200))
    cases = []
    for j in picked:
        ledger, sharing, boot, mode, groups, est, (eb, ab), (minbig, activebig) = every[j]
        cases.append(
            {
                "id": len(cases),
                "use_ledger_peers": ledger,
                "peer_sharing": sharing,
                "bootstrap_peers": boot,
                "consensus_mode": mode,
                "min_big_ledger_peers": minbig,
                "local_roots": groups,
                "established": est,
                "active_big_ledger": activebig,
                "established_bootstrap": eb,
                "active_bootstrap": ab,
            }
        )
    return cases


# --- Genesis block-fetch decision (T8) ------------------------------------------


def fetch_genesis_cases(seed0: int = 801_500_000, count: int = 200) -> list[dict[str, Any]]:
    """Seeded Genesis fetch-decision rounds.

    The chains, statuses, in-flight state and GSVs are the fetch-decision
    generator's (:func:`vibe.tools.oracle.fetch_decision_traces.generate_case`,
    the M7.7.10 vectors' inputs); this adds the Genesis fields from the same
    seed: the grace period, the round's time, the chain-selection starvation
    and the peers order (a current peer or none, an order over the peers, a
    start time).
    """
    from vibe.tools.oracle.fetch_decision_traces import generate_case

    out = []
    for i in range(count):
        case = generate_case(seed0 + i, i)
        rng = random.Random(f"genesis-fetch/{seed0 + i}")
        peers = [p["peer"] for p in case["peers"]]
        order = list(peers)
        rng.shuffle(order)
        # Some orders name peers that are gone and miss some that are there
        # (alignPeersOrderWithActualPeers handles both).
        if order and rng.random() < 0.2:
            order.pop(rng.randrange(len(order)))
        if rng.random() < 0.2:
            order.append(max(peers, default=0) + 1 + rng.randrange(3))
        current = order[0] if order and rng.random() < 0.6 else None
        grace = rng.choice([0, 1, 10, 30]) * _PS
        now = rng.choice([0, 5, 10, 11, 60]) * _PS + rng.randrange(_PS)
        start = max(0, now - rng.choice([0, 1, 9, 10, 11, 40]) * _PS)
        starvation: Any = (
            "ongoing"
            if rng.random() < 0.3
            else {"ended_at": max(0, now - rng.randrange(20) * _PS)}
        )
        case["policy"]["grace_period"] = grace
        # The Genesis decision has no fetch mode and the exporter always uses
        # the Praos comparison (GenesisTraces/FetchGenesis.hs, parseCase): say
        # so in the input instead of carrying the Praos generator's draws.
        case.pop("mode", None)
        case["comparison"] = "praos"
        case.update(
            {
                "now": now,
                "starvation": starvation,
                "peers_order": {"current": current, "all": order, "start": start},
            }
        )
        out.append(case)
    return out


# ---------------------------------------------------------------------------
# The families
# ---------------------------------------------------------------------------

FAMILIES: tuple[Family, ...] = (
    Family(
        "config",
        ("config",),
        "mkGenesisConfig (Node/Genesis.hs) after cardano-node's FromJSON GenesisConfigFlags "
        "(Orphans.hs:49-59) and POM.hs's ConsensusMode/LowLevelGenesisOptions steps",
        config_cases,
        "config_cases()",
    ),
    Family(
        "leaky-bucket-gen",
        ("leaky-bucket", "gen", "801000000", "200", "60"),
        "LeakyBucket.evalAgainstBucket under IOSim, prop_random's generator and modelActions",
        None,
        "case i: liftArbitrary2 arbitrary (listOf1 genAction) at seed 801000000 + i, size (i * 60) // 199",
    ),
    Family(
        "leaky-bucket-run",
        ("leaky-bucket", "run"),
        "LeakyBucket.evalAgainstBucket under IOSim and the test's modelActions",
        leaky_bucket_cases,
        "leaky_bucket_cases()",
    ),
    Family(
        "gsm-gen",
        ("gsm", "gen", "801100000", "300", "30"),
        "GSM.realGsmEntryPoints under IOSim with the GSM test's model, generator and perform",
        None,
        "case i: the bound cycles over 6, judgement and HAA arbitrary, choose (0, size) actions "
        "from the test's generator, seed 801100000 + i, size (i * 30) // 299",
    ),
    Family(
        "gsm-run",
        ("gsm", "run"),
        "GSM.realGsmEntryPoints under IOSim with the GSM test's model and perform",
        gsm_cases,
        "gsm_cases()",
    ),
    Family(
        "gdd-static",
        ("gdd", "static", "801200000", "150", "50"),
        "sharedCandidatePrefix and densityDisconnect on prop_densityDisconnectStatic's inputs",
        None,
        "case i: genChains (choose (1, 4)) and elements over the branches, seed 801200000 + i, "
        "size (i * 50) // 149",
    ),
    Family(
        "gdd-run",
        ("gdd", "run"),
        "sharedCandidatePrefix and densityDisconnect",
        gdd_cases,
        "gdd_cases()",
    ),
    Family(
        "outbound-state",
        ("outbound-state",),
        "readAssociationMode and outboundConnectionsState (cardano-diffusion Governor/Types.hs)",
        outbound_cases,
        "outbound_cases()",
    ),
    Family(
        "fetch-genesis",
        ("fetch-genesis",),
        "fetchDecisionsGenesisM (BlockFetch/Decision/Genesis.hs) in IOSim",
        fetch_genesis_cases,
        "fetch_genesis_cases(801500000, 200)",
    ),
)


# ---------------------------------------------------------------------------
# Running the image
# ---------------------------------------------------------------------------


def is_pinned(iid: str | None) -> bool:
    """True if ``iid`` is one of :data:`PINNED_IMAGES` (either store's ID)."""
    return bool(iid) and any(iid in (p.manifest_digest, p.config_digest) for p in PINNED_IMAGES)


def _docker(iid: str, args: list[str], stdin: bytes = b"") -> bytes:
    proc = subprocess.run(
        ["docker", "run", "--rm", "-i", "--network", "none", iid, *args],
        input=stdin,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"genesis-traces {' '.join(args)} failed: {proc.stderr.decode()}")
    return proc.stdout


def _line(obj: Any) -> bytes:
    return json.dumps(obj, separators=(",", ":"), sort_keys=True).encode() + b"\n"


def load(data: bytes) -> list[dict[str, Any]]:
    """The records of one vector file, one JSON object per line.

    Stdin families' lines are ``{"case": input, "haskell": answer}``; the
    exporter-drawn families' (``*-gen``, ``gdd-static``, ``peer-sim_*``) are
    the exporter's own lines, inputs included.
    """
    return [json.loads(line) for line in data.splitlines() if line.strip()]


def _run_family(iid: str, fam: Family) -> bytes:
    if fam.inputs is None:
        return b"".join(_line(r) for r in load(_docker(iid, list(fam.command))))
    cases = fam.inputs()
    answers = load(_docker(iid, list(fam.command), b"".join(_line(c) for c in cases)))
    assert len(answers) == len(cases), (fam.name, len(answers), len(cases))
    out = []
    for c, a in zip(cases, answers, strict=True):
        assert a["id"] == c["id"], (fam.name, a["id"], c["id"])
        out.append(_line({"case": c, "haskell": a}))
    return b"".join(out)


def _run_peer_sim(iid: str) -> dict[str, bytes]:
    keys = load(_docker(iid, ["peer-sim", "list"]))
    files = {PEER_SIM.keys_path.name: b"".join(_line(k) for k in keys)}
    for k in keys:
        key = k["key"]
        out = _docker(
            iid, ["peer-sim", "run", str(key), str(PEER_SIM.seed_for(key)), str(PEER_SIM.count)]
        )
        files[PEER_SIM.key_path(key).name] = b"".join(_line(r) for r in load(out))
    return files


JSON_FORM = {
    "rational": "[numerator, denominator] (Haskell's normal form)",
    "time": "integer picoseconds (DiffTime, NominalDiffTime, and monotonic Time since the run's start)",
    "block": (
        '{"hash": [fork numbers, oldest first], "slot": n, "valid": bool} '
        "(TestBlock; the block number is the hash path's length)"
    ),
    "point": '"origin" or {"slot", "hash"}',
    "anchor": '"genesis" or {"slot", "hash", "block_no"}',
    "fragment": '{"anchor": anchor, "blocks": [block, ...]} (oldest first)',
    "peer": "Haskell's show of the peer (UpstreamPeer, PeerId) or the input's own name",
    "readme": "tests/conformance/vectors/genesis/README.md documents every family's fields",
}


def meta_for(
    name: str,
    command: list[str],
    files: dict[str, bytes],
    iid: str,
    version: dict[str, Any],
    function: str,
    rule: str,
) -> dict[str, Any]:
    """The ``.meta.json`` of one family."""
    return {
        "exporter": {
            "image": DEFAULT_IMAGE,
            "image_id": iid,
            "dockerfile": "infra/ledger-oracle/genesis-traces/Dockerfile",
            "compiler": version["compiler"],
            "packages": version["linked"],
            "freeze": "infra/ledger-oracle/cabal.project.freeze (cardano-node 11.2.4)",
            "command": command,
        },
        "haskell": {
            "target": "cardano-node 11.2.4",
            "packages": [
                "ouroboros-consensus-5.5.0.0",
                "ouroboros-network-2.1.1.0",
                "cardano-diffusion-1.4.1.0",
            ],
            "ouroboros_consensus_commit": CONSENSUS_COMMIT,
            "ouroboros_network_commit": NETWORK_COMMIT,
            "cardano_node_commit": NODE_COMMIT,
            "sources": haskell_sources(),
            "cardano_node_sources": CARDANO_NODE_SOURCES,
            "function": function,
        },
        "generation": {"rule": rule},
        "files": {n: hashlib.sha256(d).hexdigest() for n, d in sorted(files.items())},
        "json_form": JSON_FORM,
        "replay": "tests/conformance/genesis/test_genesis_traces_vectors.py",
        "regenerate": "python -m vibe.tools.oracle.genesis_traces",
    }


def _dump(meta: dict[str, Any]) -> str:
    return json.dumps(meta, indent=2, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    p.add_argument("--check", action="store_true", help="regenerate and compare with the files")
    p.add_argument("--image", default=DEFAULT_IMAGE)
    p.add_argument("--family", action="append", help="only these families (peer-sim included)")
    args = p.parse_args(argv)

    iid = image_id(args.image)
    if iid is None:
        print(
            f"{args.image} is not built (infra/ledger-oracle/README.md, Genesis traces)",
            file=sys.stderr,
        )
        return 2
    pinned = is_pinned(iid)
    if not pinned and os.environ.get(ALLOW_UNPINNED_ENV) != "1":
        print(f"{args.image} is {iid}, not a pinned build; nothing is run", file=sys.stderr)
        return 2
    version = json.loads(_docker(iid, ["--version"]))
    wanted = set(args.family) if args.family else None

    jobs: list[tuple[str, list[str], Path, Callable[[], dict[str, bytes]], str, str]] = []
    for fam in FAMILIES:
        jobs.append(
            (
                fam.name,
                list(fam.command),
                fam.meta_path,
                lambda fam=fam: {fam.path.name: _run_family(iid, fam)},
                fam.function,
                fam.rule,
            )
        )
    jobs.append(
        (
            "peer-sim",
            PEER_SIM.command,
            PEER_SIM.meta_path,
            lambda: _run_peer_sim(iid),
            PEER_SIM.function,
            PEER_SIM.rule,
        )
    )
    status = 0
    for name, command, meta_path, run, function, rule in jobs:
        if wanted is not None and name not in wanted:
            continue
        want = run()
        meta = _dump(meta_for(name, command, want, iid, version, function, rule))
        if args.check:
            have = {n: (OUT_DIR / n).read_bytes() for n in want if (OUT_DIR / n).is_file()}
            same = have == want and meta_path.is_file() and meta_path.read_text() == meta
            print(f"{name}: " + ("identical" if same else "DIFFERENT"))
            status |= 0 if same else 1
            continue
        if not pinned:
            print(f"{name}: unpinned image, not written", file=sys.stderr)
            status = 2
            continue
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        for n, data in want.items():
            (OUT_DIR / n).write_bytes(data)
        meta_path.write_text(meta)
        print(f"{name}: {len(want)} file(s) written to {OUT_DIR.relative_to(REPO)}")
    return status


if __name__ == "__main__":
    sys.exit(main())
