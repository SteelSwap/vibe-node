"""Freeze Haskell's own Praos block-fetch decision as JSONL vectors (m7.7.10).

The ``fetch-decision-traces`` image (``infra/ledger-oracle/fetch-decision-traces/``,
README.md "Fetch-decision traces") links ouroboros-network 2.1.1.0 and
ouroboros-consensus 5.5.0.0 from the cardano-node 11.2.4 build plan. It reads
decision inputs as JSON lines and answers, for each, what the library's
``fetchDecisions`` decides and what each of its exported stages
(``filterPlausibleCandidates``, ``selectForkSuffixes``,
``filterNotAlreadyFetched``, ``filterNotAlreadyInFlightWithPeer``,
``prioritisePeerChains``, ``filterNotAlreadyInFlightWithOtherPeers``,
``fetchRequestDecisions``) returns, together with the DeltaQ helpers
(``calculatePeerFetchInFlightLimits``, ``comparePeerGSV``, ``comparePeerGSV'``,
the two response estimates), ``hashWithSalt`` and the consensus chain
comparison (``compareAnchoredFragments``, ``preferAnchoredCandidate``).

The inputs come from :func:`generate_case` (this module, seeded): a block
tree, a current chain, and one to six peers with candidate chains, fetch
statuses, in-flight state and GSVs, drawn so that every decline and every
guard of the decision is reached (the meta records the coverage). A second
batch, :func:`generate_gsv_case`, gives 6 to 12 ready peers whose G values lie
within 5% of each other: there ``comparePeerGSV`` is not transitive, and the
order of the peers pins GHC's ``sortBy`` (a different stable sort gives a
different decision on some cases).

The replay is ``tests/conformance/network/test_fetch_decision_vectors.py``.

Usage (needs the pinned ``vibe-node/fetch-decision-traces:11.2.4-m7710`` image)::

    python -m vibe.tools.oracle.fetch_decision_traces           # write the vectors
    python -m vibe.tools.oracle.fetch_decision_traces --check   # regenerate, compare bytes
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vibe.tools.oracle.ledger import image_id
from vibe.tools.oracle.toolbox import ImagePin

__all__ = [
    "BATCHES",
    "DEFAULT_IMAGE",
    "HASKELL_SOURCES",
    "OUT_DIR",
    "PINNED_IMAGES",
    "Batch",
    "coverage",
    "generate_case",
    "generate_gsv_case",
    "is_pinned",
    "load",
    "main",
]

REPO = Path(__file__).resolve().parents[6]
OUT_DIR = REPO / "tests/conformance/vectors/network/fetch-decision"
DEFAULT_IMAGE = "vibe-node/fetch-decision-traces:11.2.4-m7710"
ALLOW_UNPINNED_ENV = "VIBE_FETCH_DECISION_TRACES_ALLOW_UNPINNED"

PINNED_IMAGES: tuple[ImagePin, ...] = (
    ImagePin(
        arch="arm64",
        manifest_digest="sha256:f6a484489275c02dca110300b435c7a761eb5b37963e0b0ac1fdcaf8b056144d",
        config_digest="sha256:309021971da03fef700ab9853b53a4af8b3f40bdeb85f8abfa5b8c7f9b6625c6",
    ),
)
"""Reproducible builds of ``infra/ledger-oracle/fetch-decision-traces/Dockerfile``.

``manifest_digest`` is the image ID under Docker's containerd image store,
``config_digest`` under the classic store. README.md, "Fetch-decision
traces", records the same IDs and the build command.
"""

#: ouroboros-network commit of the 2.1.1.0 sources (vendor/ouroboros-network).
NETWORK_COMMIT = "f4bf3dd066553e48695800a4df0c5b0870060400"
#: ouroboros-consensus commit of the 5.5.0.0 release (vendor/ouroboros-consensus).
CONSENSUS_COMMIT = "88ae3dbc203891130b77247d9efd0f5606da1533"

_N = "ouroboros-network"
_C = "ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus"

#: The Haskell sources whose behaviour the vectors record, with their SHA-256
#: (path under vendor/<repo>; the Dockerfile checks the CHaP tarballs' copies,
#: the replay test the vendored ones).
HASKELL_SOURCES: dict[str, str] = {
    f"ouroboros-network/{_N}/lib/Ouroboros/Network/BlockFetch/Decision.hs": (
        "1fb7a99478c86e72edbbd60f597dc6aa5288987d9e7f1ddc0e41742f90a848de"
    ),
    f"ouroboros-network/{_N}/lib/Ouroboros/Network/BlockFetch/DeltaQ.hs": (
        "c1ba7cd4e63d87ba4b9fb77ff028e9bf742ba9a457b95524e78663ad22dc773e"
    ),
    f"ouroboros-network/{_N}/lib/Ouroboros/Network/BlockFetch/ClientState.hs": (
        "b21e39a34757392ac5cacdefd7f44af55bd037408f00496293c9184f8d323e94"
    ),
    f"ouroboros-network/{_N}/lib/Ouroboros/Network/DeltaQ.hs": (
        "ba0a6d659c2f086a3706a178296cfc40ffcc3e5afe46fbe8c2d9d915e713f1a3"
    ),
    f"ouroboros-network/{_N}/framework/lib/Ouroboros/Network/Hashable.hs": (
        "5a2331719be6263c93d3e43413be29cb62597060ce50a05cad881c0f7bfe1b54"
    ),
    f"ouroboros-network/{_N}/api/lib/Ouroboros/Network/BlockFetch/ConsensusInterface.hs": (
        "396f794b8d905c4828728b38ed7c48ac5676f57c14cbddb5b80de981ac83c0b1"
    ),
    f"ouroboros-network/{_N}/api/lib/Ouroboros/Network/AnchoredSeq.hs": (
        "5836b1269ac408e9356bb5fd85746f188f23b4472297a9913795864582cd04e6"
    ),
    f"ouroboros-network/{_N}/api/lib/Ouroboros/Network/AnchoredFragment.hs": (
        "6f748601705b69b7016d136637426f57e0992a2f0754b11d417f146d752c1195"
    ),
    f"ouroboros-consensus/{_C}/Util/AnchoredFragment.hs": (
        "15441f4201ad3285133e52cfd302959eda88815ac3617ed744d5dd8493409d15"
    ),
    f"ouroboros-consensus/{_C}/MiniProtocol/BlockFetch/ClientInterface.hs": (
        "91203183efd98c2e8ddc66a0eea55fb675a92ced46f698d72bb1243e18482acb"
    ),
}

#: hashable 1.5.1.0 (Hackage), whose Int instance gives the peer tiebreak's
#: hashWithSalt; the Dockerfile prints these files' hashes and the functions.
HASHABLE_SOURCES: dict[str, str] = {
    "hashable-1.5.1.0/src/Data/Hashable/LowLevel.hs": (
        "6881edc7706771c8de6ed2ad2241963bae08608065364bfbea508645e8b44556"
    ),
    "hashable-1.5.1.0/src/Data/Hashable/Class.hs": (
        "00b27734d2fa5c2b57b67860ca08a38a1c5638510e49f9508277b9c9009af880"
    ),
    "hashable-1.5.1.0/src/Data/Hashable/Mix.hs": (
        "4a9bcdbd9d28446585af4aec95c4cc0a4c1c2eb73bfeccf29f7bd9556080412f"
    ),
}


@dataclass(frozen=True, slots=True)
class Batch:
    """One batch of generated cases."""

    name: str
    seed0: int
    count: int
    #: Cases ``[i * part, (i + 1) * part)`` go to part file ``i``.
    part: int
    #: ``"mixed"``: :func:`generate_case`; ``"gsv-order"``: :func:`generate_gsv_case`.
    kind: str = "mixed"

    def generate(self, i: int) -> dict[str, Any]:
        """Case ``i`` of the batch."""
        gen = generate_gsv_case if self.kind == "gsv-order" else generate_case
        return gen(self.seed0 + i, i)

    @property
    def meta_path(self) -> Path:
        return OUT_DIR / f"{self.name}.meta.json"

    def file_name(self, part_no: int) -> str:
        return f"{self.name}_{part_no:02d}.jsonl"


BATCHES: tuple[Batch, ...] = (
    Batch(name="decisions", seed0=771_000_000, count=600, part=150),
    Batch(name="gsv-order", seed0=771_100_000, count=120, part=120, kind="gsv-order"),
)

_PS = 10**12
_MS = 10**9
_S_DEFAULT = 2 * 10**6  # 2e-6 s per byte, in picoseconds


# ---------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class _Block:
    hash: int
    slot: int
    block_no: int
    prev: int | None
    issuer: int
    issue_no: int
    vrf: int
    size: int

    def row(self) -> list[Any]:
        return [
            self.hash,
            self.slot,
            self.block_no,
            self.prev,
            self.issuer,
            self.issue_no,
            self.vrf,
            self.size,
        ]


def _anchor_of(b: _Block | None) -> list[int] | None:
    return None if b is None else [b.slot, b.hash, b.block_no]


def _fragment(anchor: _Block | None, path: list[_Block]) -> dict[str, Any]:
    return {"anchor": _anchor_of(anchor), "blocks": [b.hash for b in path]}


def generate_case(seed: int, case_id: int) -> dict[str, Any]:
    """One decision input, a pure function of ``seed``."""
    rng = random.Random(seed)
    blocks: dict[int, _Block] = {}
    parent: dict[int, int | None] = {}
    next_hash = [rng.randrange(1, 1 << 40)]

    def new_block(prev: _Block | None) -> _Block:
        h = next_hash[0]
        next_hash[0] += rng.randrange(1, 1000)
        slot = (prev.slot if prev else -1) + rng.choice((1, 1, 1, 2, 3, 6))
        if prev is None and rng.random() < 0.3:
            slot = rng.randrange(0, 5)
        size = rng.choice(
            (
                rng.randrange(500, 5000),
                rng.randrange(5000, 90_000),
                rng.randrange(60_000, 90_113),
                rng.randrange(300_000, 900_000),
            )
        )
        b = _Block(
            hash=h,
            slot=slot,
            block_no=(prev.block_no + 1) if prev else 0,
            prev=prev.hash if prev else None,
            issuer=rng.randrange(1, 4),
            issue_no=rng.randrange(0, 3),
            vrf=rng.randrange(0, 12),
            size=size,
        )
        blocks[h] = b
        parent[h] = prev.hash if prev else None
        return b

    # The main chain from genesis.
    main_len = rng.randrange(2, 28)
    main: list[_Block] = []
    prev: _Block | None = None
    for _ in range(main_len):
        prev = new_block(prev)
        main.append(prev)

    # Forks off the main chain (and off forks).
    tips: list[_Block] = [main[-1]]
    for _ in range(rng.randrange(0, 5)):
        base_choices: list[_Block | None] = [None, *main, *tips]
        base = rng.choice(base_choices)
        cur = base
        for _ in range(rng.randrange(1, 9)):
            cur = new_block(cur)
        assert cur is not None
        tips.append(cur)

    def path_to(b: _Block | None) -> list[_Block]:
        out: list[_Block] = []
        while b is not None:
            out.append(b)
            p = parent[b.hash]
            b = blocks[p] if p is not None else None
        out.reverse()
        return out

    # The current chain: a stretch of the main chain (or of a fork).
    # Usually behind the candidates' tips, so that several candidates are
    # plausible and the prioritisation and request limits are reached.
    cur_tip_src = rng.choice([main[-1], main[-1], *tips])
    cur_path = path_to(cur_tip_src)
    if rng.random() < 0.75:
        cur_path = cur_path[: rng.randrange(0, (2 * len(cur_path)) // 3 + 1)]
    anchor_idx = rng.randrange(-1, max(0, len(cur_path) - 1)) if cur_path else -1
    if rng.random() < 0.35:
        anchor_idx = -1
    cur_anchor = cur_path[anchor_idx] if anchor_idx >= 0 else None
    current = _fragment(cur_anchor, cur_path[anchor_idx + 1 :])

    all_blocks = list(blocks.values())
    mode = rng.choice(("bulk", "deadline"))
    comparison = "const-true" if rng.random() < 0.12 else "praos"
    flavor = rng.choice((None, None, 5, 5, 0, 2))
    max_reqs = rng.choice((100, 100, 1, 2, 3))
    max_bulk = rng.choice((1, 1, 1, 2, 3))
    max_deadline = rng.choice((1, 1, 1, 2, 3))
    salt = rng.randrange(-(1 << 63), 1 << 63)

    fetched_p = rng.choice((0.0, 0.2, 0.5, 0.9))
    fetched = [b.hash for b in all_blocks if rng.random() < fetched_p]
    fetched_slots = [blocks[h].slot for h in fetched]
    fm = rng.random()
    if fm < 0.5:
        fetched_max: int | None = max(fetched_slots) if fetched_slots else None
    elif fm < 0.7:
        fetched_max = None
    else:
        fetched_max = rng.randrange(0, max(b.slot for b in all_blocks) + 3)

    # GSVs: a cluster (within the 5% band) or spread out.
    cluster_g = rng.choice((10 * _MS, 50 * _MS, 250 * _MS, 900 * _MS))
    spread = rng.random() < 0.5

    def gsv() -> list[int]:
        def g() -> int:
            if spread:
                return rng.choice(
                    (
                        rng.randrange(_MS, 400 * _MS),
                        rng.randrange(400 * _MS, 1100 * _MS),
                        rng.randrange(1, 3) * _PS,
                    )
                )
            return cluster_g + rng.randrange(0, max(1, cluster_g // 25))

        s_choices = (_S_DEFAULT, _S_DEFAULT, _S_DEFAULT, 10**6, 8 * 10**6, 123_457)
        v_choices = (0, 0, 0, rng.randrange(0, 50 * _MS))
        return [g(), rng.choice(s_choices), rng.choice(v_choices), g(), rng.choice(s_choices), 0]

    n_peers = rng.randrange(1, 7)
    peer_ids = rng.sample(range(-50, 10_000), n_peers)
    if rng.random() < 0.2:
        peer_ids[0] = rng.randrange(-(1 << 63), 1 << 63)
    shared_tip = rng.choice(tips)
    peers: list[dict[str, Any]] = []
    for pid in peer_ids:
        # The candidate: a path to a tip (often a shared one, so several
        # peers serve the same chain), anchored at our anchor, at an older
        # ancestor, or at a later block (a fork that may not intersect).
        tip = shared_tip if rng.random() < 0.5 else rng.choice([*tips, *tips, *all_blocks])
        cpath = path_to(tip)
        if rng.random() < 0.15 and cpath:
            cpath = cpath[: rng.randrange(0, len(cpath) + 1)]
        r = rng.random()
        if r < 0.55 and cur_anchor is not None and cur_anchor in cpath:
            ai = cpath.index(cur_anchor)
        elif r < 0.55 and cur_anchor is None:
            ai = -1
        else:
            ai = rng.randrange(-1, len(cpath)) if cpath else -1
        c_anchor = cpath[ai] if ai >= 0 else None
        chain = _fragment(c_anchor, cpath[ai + 1 :])

        status_tag = rng.choice(
            ("ready", "ready", "ready", "ready", "busy", "shutdown", "starting", "aberrant")
        )
        inflight_p = rng.choice((0.0, 0.0, 0.2, 0.6))
        inflight = [b.hash for b in all_blocks if rng.random() < inflight_p]
        if inflight:
            reqs = rng.randrange(1, max_reqs + 2)
        else:
            reqs = rng.choice((0, 0, 0, 1, max_reqs))
        im = rng.random()
        if im < 0.6:
            inflight_max: int | None = max(blocks[h].slot for h in inflight) if inflight else None
        elif im < 0.8:
            inflight_max = None
        else:
            inflight_max = rng.randrange(0, max(b.slot for b in all_blocks) + 3)
        nbytes = rng.choice((0, 0, rng.randrange(0, 200_000), rng.randrange(190_000, 800_000)))
        status: dict[str, Any] = {"tag": status_tag}
        if status_tag == "ready":
            status["blocks"] = [h for h in inflight if rng.random() < 0.5]
            status["idle"] = rng.random() < 0.5
        peers.append(
            {
                "peer": pid,
                "chain": chain,
                "status": status,
                "reqs": reqs,
                "bytes": nbytes,
                "inflight": inflight,
                "inflight_max_slot": inflight_max,
                "gsv": gsv(),
            }
        )
    return {
        "id": case_id,
        "seed": seed,
        "mode": mode,
        "comparison": comparison,
        "flavor": flavor,
        "policy": {
            "max_reqs": max_reqs,
            "max_bulk": max_bulk,
            "max_deadline": max_deadline,
            "salt": salt,
        },
        "blocks": [b.row() for b in sorted(all_blocks, key=lambda b: b.hash)],
        "current": current,
        "fetched": sorted(fetched),
        "fetched_max_slot": fetched_max,
        "peers": peers,
    }


def generate_gsv_case(seed: int, case_id: int) -> dict[str, Any]:
    """A case that stresses the peer order: 6 to 12 ready peers, G in 3.5% steps.

    ``comparePeerGSV`` calls two G values within 5% equal and lets the salted
    peer hash decide, so it is not transitive, and the result of ``sortBy``
    depends on GHC's merge order. Most peers serve the same one or two
    chains, so the order decides who is asked first and who reaches the
    concurrency limit.
    """
    rng = random.Random(seed)
    h0 = rng.randrange(1, 1 << 40)
    blocks: list[_Block] = []
    prev: _Block | None = None
    for i in range(rng.randrange(3, 12)):
        prev = _Block(
            hash=h0 + i,
            slot=(prev.slot if prev else 0) + rng.randrange(1, 3),
            block_no=i,
            prev=prev.hash if prev else None,
            issuer=1,
            issue_no=0,
            vrf=rng.randrange(0, 4),
            size=rng.choice((2000, 30_000, 70_000, 400_000)),
        )
        blocks.append(prev)
    main = blocks[:]
    fork_base = rng.randrange(0, len(main) - 1)
    fork: list[_Block] = main[: fork_base + 1]
    for j in range(rng.randrange(1, 6)):
        last = fork[-1]
        b = _Block(
            hash=h0 + 1000 + j,
            slot=last.slot + rng.randrange(1, 3),
            block_no=last.block_no + 1,
            prev=last.hash,
            issuer=2,
            issue_no=0,
            vrf=rng.randrange(0, 4),
            size=rng.choice((2000, 30_000, 70_000)),
        )
        blocks.append(b)
        fork.append(b)
    cut = rng.randrange(0, fork_base + 1)
    current = _fragment(None, main[:cut])
    base_g = rng.choice((5, 20, 60, 200, 450)) * _MS
    peers: list[dict[str, Any]] = []
    for pid in rng.sample(range(-1000, 1_000_000), rng.randrange(6, 13)):
        g = int(base_g * (1.035 ** rng.randrange(0, 9)))
        gs = [g, _S_DEFAULT, 0, g, _S_DEFAULT, 0]
        path = main if rng.random() < 0.6 else fork
        reqs = rng.choice((0, 0, 0, 1, 2))
        inflight = [b.hash for b in path[cut:] if reqs and rng.random() < 0.3]
        peers.append(
            {
                "peer": pid,
                "chain": _fragment(None, path),
                "status": {"tag": "ready", "blocks": inflight, "idle": not inflight},
                "reqs": reqs,
                "bytes": rng.choice((0, 0, 50_000)) if reqs else 0,
                "inflight": inflight,
                "inflight_max_slot": max(
                    (b.slot for b in path if b.hash in inflight), default=None
                ),
                "gsv": gs,
            }
        )
    return {
        "id": case_id,
        "seed": seed,
        "mode": rng.choice(("bulk", "deadline")),
        "comparison": "praos",
        "flavor": None,
        "policy": {
            "max_reqs": 100,
            "max_bulk": rng.choice((1, 1, 2, 3)),
            "max_deadline": rng.choice((1, 1, 2, 3)),
            "salt": rng.randrange(-(1 << 63), 1 << 63),
        },
        "blocks": [b.row() for b in sorted(blocks, key=lambda b: b.hash)],
        "current": current,
        "fetched": [],
        "fetched_max_slot": None,
        "peers": peers,
    }


# ---------------------------------------------------------------------------
# Running the image
# ---------------------------------------------------------------------------


def is_pinned(iid: str | None) -> bool:
    """True if ``iid`` is one of :data:`PINNED_IMAGES` (either store's ID)."""
    return iid is not None and any(
        iid in (p.manifest_digest, p.config_digest) for p in PINNED_IMAGES
    )


def _docker(iid: str, args: list[str], stdin: bytes = b"") -> bytes:
    proc = subprocess.run(
        ["docker", "run", "--rm", "-i", "--network", "none", iid, *args],
        input=stdin,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"fetch-decision-traces {' '.join(args)} failed: {proc.stderr.decode()}"
        )
    return proc.stdout


def _line(obj: dict[str, Any]) -> bytes:
    return json.dumps(obj, separators=(",", ":"), sort_keys=True).encode() + b"\n"


def load(data: bytes) -> list[dict[str, Any]]:
    """The vectors of one part file: ``{"case": input, "haskell": output}`` per line."""
    return [json.loads(line) for line in data.splitlines() if line.strip()]


def _decision_tag(d: dict[str, Any]) -> str:
    return d["decline"] if "decline" in d else "request"


def coverage(vectors: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts of decisions and stage outcomes (also recomputed by the replay test)."""
    final: Counter[str] = Counter()
    staged: Counter[str] = Counter()
    modes: Counter[str] = Counter()
    plausible: Counter[str] = Counter()
    bands: Counter[str] = Counter()
    gsv_ties = 0
    for v in vectors:
        c, h = v["case"], v["haskell"]
        modes[f"{c['mode']}/{c['comparison']}"] += 1
        for d in h["decisions"]:
            final[f"{c['mode']} {_decision_tag(d['decision'])}"] += 1
        for stage in ("suffixes", "not_fetched", "not_in_flight_peer"):
            for d in h[stage]:
                staged[f"{stage} {_decision_tag(d)}"] += 1
        for stage in ("prioritised", "not_in_flight_other"):
            for d in h[stage]:
                staged[f"{stage} {_decision_tag(d['result'])}"] += 1
        for p in h["plausible"]:
            plausible[str(p)] += 1
        for row in h["estimates"]:
            for e in row:
                bands[str(e["probability"])] += 1
        n = len(c["peers"])
        for i in range(n):
            for j in range(n):
                if i == j:
                    continue
                gi, gj = c["peers"][i]["gsv"], c["peers"][j]["gsv"]
                a, b = gi[0] + gi[3], gj[0] + gj[3]
                if abs(a - b) * 20 < max(a, b):
                    gsv_ties += 1
    return {
        "cases": len(vectors),
        "peers": sum(len(v["case"]["peers"]) for v in vectors),
        "modes": dict(sorted(modes.items())),
        "plausible": dict(sorted(plausible.items())),
        "final_decisions": dict(sorted(final.items())),
        "stages": dict(sorted(staged.items())),
        "deadline_probabilities": dict(sorted(bands.items())),
        "gsv_pairs_within_5_percent": gsv_ties,
    }


JSON_FORM = {
    "block row": "[hash, slot, block_no, prev hash or null, issuer, issue_no, vrf, size]",
    "anchor": "null (AnchorGenesis) or [slot, hash, block_no]",
    "fragment": '{"anchor": anchor, "blocks": [hash, ...]} (oldest first)',
    "gsv": (
        "[g_out, s_out, v_out, g_in, s_in, v_in] in picoseconds (s per byte): "
        "ballisticGSV g s (degenerateDistribution v), sampleTime = Time 0"
    ),
    "status": (
        '{"tag": "shutdown" | "starting" | "aberrant" | "busy"} or '
        '{"tag": "ready", "blocks": [hash], "idle": bool}'
    ),
    "issuer": "the Ed25519 key of seed replicate 32 issuer (only equality matters)",
    "vrf": "mkTestOutputVRF vrf (64 bytes, big-endian)",
    "flavor": "null = UnrestrictedVRFTiebreaker, n = RestrictedVRFTiebreaker n",
    "comparison": (
        '"praos": readChainComparison with an empty Peras snapshot; "const-true": the same '
        "but plausibleCandidateChain always True (to reach FetchDeclineChainIntersectionTooDeep)"
    ),
    "decision": (
        '{"decline": constructor, "args": [...]} or {"fragments": [fragment, ...]}; '
        "ConcurrencyLimit's first argument is the FetchMode constructor name"
    ),
    "stages": (
        "suffixes / not_fetched / not_in_flight_peer: per input peer, decline or "
        "{suffix, full[, fragments]}; prioritised / not_in_flight_other / staged / "
        "decisions: in priority order, {peer, result|decision}"
    ),
    "estimates": (
        "per peer, for requested 0, 65536, 1000000 bytes: duration "
        "(estimateExpectedResponseDuration, ps) and probability "
        "(estimateResponseDeadlineProbability, deadline 2 s)"
    ),
    "matrices": (
        "gsv_compare[i][j] = comparePeerGSV' salt (i) (j); gsv_compare_active the same "
        "with the peers that have requests in flight active; chain_compare / chain_prefer: "
        "compareCandidateChains / shouldSwitch . preferAnchoredCandidate of the input "
        "chains i and j, null when they do not intersect"
    ),
}


def meta_for(
    batch: Batch,
    vectors: list[dict[str, Any]],
    files: dict[str, bytes],
    iid: str,
    version: dict[str, Any],
    image: str,
) -> dict[str, Any]:
    """The ``.meta.json`` of one batch."""
    return {
        "exporter": {
            "image": image,
            "image_id": iid,
            "dockerfile": "infra/ledger-oracle/fetch-decision-traces/Dockerfile",
            "compiler": version["compiler"],
            "packages": version["linked"],
            "freeze": "infra/ledger-oracle/cabal.project.freeze (cardano-node 11.2.4)",
            "command": ["decide"],
        },
        "haskell": {
            "target": "cardano-node 11.2.4",
            "packages": ["ouroboros-network-2.1.1.0", "ouroboros-consensus-5.5.0.0"],
            "ouroboros_network_commit": NETWORK_COMMIT,
            "ouroboros_consensus_commit": CONSENSUS_COMMIT,
            "sources": HASKELL_SOURCES,
            "hashable": HASHABLE_SOURCES,
            "function": (
                "fetchDecisions (Decision.hs:251-318) and its exported stages, "
                "each through the library's own function"
            ),
        },
        "generation": {
            "seed0": batch.seed0,
            "count": batch.count,
            "rule": (
                f"case i (from 0): Batch(kind={batch.kind!r}).generate(i), that is "
                + ("generate_gsv_case" if batch.kind == "gsv-order" else "generate_case")
                + "(seed0 + i, i) of vibe.tools.oracle.fetch_decision_traces"
            ),
            "part_files": f"case i goes to part i // {batch.part}",
        },
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in sorted(files.items())},
        "coverage": coverage(vectors),
        "json_form": JSON_FORM,
        "replay": "tests/conformance/network/test_fetch_decision_vectors.py",
        "regenerate": "python -m vibe.tools.oracle.fetch_decision_traces",
    }


def dump(meta: dict[str, Any]) -> str:
    return json.dumps(meta, indent=2, sort_keys=True) + "\n"


def batch_files(batch: Batch) -> list[Path]:
    return sorted(OUT_DIR.glob(f"{batch.name}_*.jsonl"))


def _build(iid: str, batch: Batch) -> tuple[list[dict[str, Any]], dict[str, bytes]]:
    cases = [batch.generate(i) for i in range(batch.count)]
    out = _docker(iid, ["decide"], b"".join(_line(c) for c in cases))
    answers = [json.loads(line) for line in out.splitlines() if line.strip()]
    assert len(answers) == len(cases), (len(answers), len(cases))
    vectors: list[dict[str, Any]] = []
    parts: dict[str, list[bytes]] = {}
    for c, a in zip(cases, answers, strict=True):
        assert a["id"] == c["id"]
        v = {"case": c, "haskell": a}
        vectors.append(v)
        parts.setdefault(batch.file_name(c["id"] // batch.part), []).append(_line(v))
    return vectors, {name: b"".join(p) for name, p in parts.items()}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--check", action="store_true", help="regenerate and compare with the files")
    p.add_argument("--image", default=DEFAULT_IMAGE)
    args = p.parse_args(argv)

    iid = image_id(args.image)
    if iid is None:
        print(f"{args.image} is not built (infra/ledger-oracle/README.md)", file=sys.stderr)
        return 2
    pinned = is_pinned(iid)
    if not pinned and os.environ.get(ALLOW_UNPINNED_ENV) != "1":
        print(f"{args.image} is {iid}, not a pinned build; nothing is run", file=sys.stderr)
        return 2
    version = json.loads(_docker(iid, ["--version"]))
    status = 0
    for batch in BATCHES:
        vectors, want = _build(iid, batch)
        meta = dump(meta_for(batch, vectors, want, iid, version, DEFAULT_IMAGE))
        if args.check:
            have = {f.name: f.read_bytes() for f in batch_files(batch)}
            same = (
                have == want and batch.meta_path.exists() and batch.meta_path.read_text() == meta
            )
            print(f"{batch.name}: {len(vectors)} cases; " + ("identical" if same else "DIFFERENT"))
            status |= 0 if same else 1
            continue
        if not pinned:
            print(f"{batch.name}: unpinned image, not written", file=sys.stderr)
            status = 2
            continue
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        for f in batch_files(batch):
            if f.name not in want:
                f.unlink()
        for name, data in want.items():
            (OUT_DIR / name).write_bytes(data)
        batch.meta_path.write_text(meta)
        print(f"{batch.name}: {len(vectors)} cases written to {OUT_DIR.relative_to(REPO)}")
    return status


if __name__ == "__main__":
    sys.exit(main())
