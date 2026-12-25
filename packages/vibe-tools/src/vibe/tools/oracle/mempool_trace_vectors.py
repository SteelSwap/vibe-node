"""Freeze Haskell's own mempool answers over the mock UTxO ledger as JSONL vectors (m7.8.7a).

Plan module 8.7a (``m7.8.7a-mempool-impl``, Plane VNODE-673): vibe's generic
mempool (:mod:`vibe.cardano.mempool.init` and the modules behind it) is
checked against what Haskell's mempool answers, step by step, over the same
ledger. The ``mempool-traces`` image (``infra/ledger-oracle/mempool-traces``,
README.md "Mempool traces") opens the ouroboros-consensus 5.5.0.0 mempool
(``openMempoolWithoutSyncThread``) over the ``unstable-mock-block`` UTxO
ledger exactly as consensus-test's ``withTestMempoolWithTimeoutConfig``
does, runs each script in ``IOSim`` and prints every answer: the result of
each step, every trace event, the LedgerDB tip, and every field of every
snapshot.

This module writes the scripts (seeded, deterministic: :func:`scripts`),
runs the image on them and writes
``tests/conformance/vectors/mempool/traces.jsonl`` (one script and its
answers per line) with ``traces.meta.json``. The replay is
``tests/conformance/test_mempool_traces.py``; it needs no Docker.

Usage (needs the pinned ``vibe-node/mempool-traces:11.2.4-m787a`` image)::

    python -m vibe.tools.oracle.mempool_trace_vectors           # write the vectors
    python -m vibe.tools.oracle.mempool_trace_vectors --check   # regenerate, compare bytes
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
from pathlib import Path
from typing import Any

from vibe.tools.oracle.ledger import image_id
from vibe.tools.oracle.toolbox import ImagePin

__all__ = [
    "DEFAULT_IMAGE",
    "OUT_DIR",
    "PINNED_IMAGES",
    "UTIL_HS",
    "UTIL_HS_SHA256",
    "coverage",
    "is_pinned",
    "scripts",
]

REPO = Path(__file__).resolve().parents[6]
OUT_DIR = REPO / "tests/conformance/vectors/mempool"
JSONL = OUT_DIR / "traces.jsonl"
META = OUT_DIR / "traces.meta.json"
DEFAULT_IMAGE = "vibe-node/mempool-traces:11.2.4-m787a"
ALLOW_UNPINNED_ENV = "VIBE_MEMPOOL_TRACES_ALLOW_UNPINNED"

PINNED_IMAGES: tuple[ImagePin, ...] = (
    ImagePin(
        arch="arm64",
        manifest_digest="sha256:c68645a3a051fea2e2969a0e1f0656354041e7f0ce3891549efbcfd0d1f716c5",
        config_digest="sha256:c1275feea3139ec9acb8a73ef3b923f2bd262ca9429a28ebad7140a93484d425",
    ),
)
"""Reproducible builds of ``infra/ledger-oracle/mempool-traces/Dockerfile``.

``manifest_digest`` is the image ID under Docker's containerd image store,
``config_digest`` under the classic store. README.md, "Mempool traces",
records the same IDs, the deps image it builds from and the build command.
"""

#: ouroboros-consensus commit of the 5.5.0.0 release (vendor/pins.toml).
CONSENSUS_COMMIT = "88ae3dbc203891130b77247d9efd0f5606da1533"
#: consensus-test's mempool test utilities, compiled unchanged into the exporter.
UTIL_HS = "ouroboros-consensus/test/consensus-test/Test/Consensus/Mempool/Util.hs"
#: Checked by the Dockerfile against the tarball and by the replay test against
#: vendor/ouroboros-consensus.
UTIL_HS_SHA256 = "b91ce9f8fbf699f3c302f4e08505836f6ead48dbde63d12bf2a9e681f8556d43"

#: The block limits every snapshot is partitioned at (Main.hs partitionLimits).
PARTITION_LIMITS = (0, 50, 100, 200, 300, 512, 1024, 4096)

SEED = 878_700_000
RANDOM_SCRIPTS = 48

# --------------------------------------------------------------------------
# Scripts
# --------------------------------------------------------------------------


def _txid(tx: dict[str, Any]) -> str:
    """The mock tx id of a script tx (only to name its outputs; the replay checks it)."""
    from vibe.cardano.testing import mock_ledger as m

    expiry = m.DO_NOT_EXPIRE if tx["expiry"] is None else m.ExpireAtOnsetOf(tx["expiry"])
    ins = frozenset((bytes.fromhex(h), ix) for h, ix in tx["ins"])
    outs = tuple((a, n) for a, n in tx["outs"])
    return m.mock_tx_id(m.MockTx(expiry, ins, outs)).hex()


def _genesis_outputs() -> list[tuple[list[Any], int]]:
    from vibe.cardano.testing import mock_ledger as m

    gtx = m.genesis_tx(m.mk_addr_dist(5))
    gid = m.mock_tx_id(gtx).hex()
    return [([gid, ix], amount) for ix, (_addr, amount) in enumerate(gtx.outs)]


def _tx(expiry: int | None, ins: list[list[Any]], outs: list[list[Any]]) -> dict[str, Any]:
    return {"expiry": expiry, "ins": ins, "outs": outs}


class _Gen:
    """A seeded random walk over the mock UTxO: txs spending earlier outputs.

    ``unspent`` models the outputs the walk's own valid-looking txs left
    unspent, so most txs are valid at the time they are drawn; some are
    drawn invalid on purpose (a spent or unknown input, unbalanced sums), and
    capacity, timeouts, expiry, removals and the ledger moves decide the rest.
    The model only steers the walk: every answer comes from Haskell.
    """

    ADDRS = ("a", "b", "c", "d", "e")

    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)
        self.outputs: list[tuple[list[Any], int]] = _genesis_outputs()
        self.unspent: list[tuple[list[Any], int]] = list(self.outputs)
        self.txs: list[dict[str, Any]] = []

    def new_tx(self) -> dict[str, Any]:
        rng = self.rng
        kind = rng.random()
        if kind < 0.04:
            return _tx(None, [], [])
        invalid = kind > 0.85
        pool = self.outputs if invalid or not self.unspent else self.unspent
        n_in = 1 if rng.random() < 0.7 else 2
        r = rng.random()
        recent = pool[-4:] if r < 0.5 else pool[-12:] if r < 0.85 else pool
        picked = rng.sample(recent, min(n_in, len(recent)))
        ins = [list(i) for i, _ in picked]
        total = sum(a for _, a in picked)
        if invalid and rng.random() < 0.3:  # an input nobody produced
            ins.append([hashlib.sha256(rng.randbytes(8)).hexdigest(), rng.randrange(3)])
        n_out = rng.choice((1, 1, 2, 2, 3))
        cuts = sorted(rng.randrange(total + 1) for _ in range(n_out - 1))
        amounts = [b - a for a, b in zip([0, *cuts], [*cuts, total], strict=True)]
        if invalid and rng.random() < 0.4:  # unbalanced
            amounts[0] += rng.choice((-1, 1)) if amounts[0] > 0 else 1
        outs = [[rng.choice(self.ADDRS), amt] for amt in amounts]
        expiry = None if rng.random() < 0.8 else rng.randrange(0, 8)
        tx = _tx(expiry, ins, outs)
        h = _txid(tx)
        new = [([h, ix], amt) for ix, (_a, amt) in enumerate(outs)]
        self.outputs.extend(new)
        if not invalid:
            spent = {tuple(i) for i in ins}
            self.unspent = [o for o in self.unspent if tuple(o[0]) not in spent] + new
        self.txs.append(tx)
        return tx

    def some_tx(self) -> dict[str, Any]:
        if self.txs and self.rng.random() < 0.15:
            return self.rng.choice(self.txs)
        return self.new_tx()

    def some_ids(self) -> list[str]:
        rng = self.rng
        ids = [_txid(t) for t in rng.sample(self.txs, min(len(self.txs), rng.choice((1, 1, 2))))]
        if not ids or rng.random() < 0.1:
            ids.append(hashlib.sha256(rng.randbytes(8)).hexdigest())
        return ids


def _random_script(i: int) -> dict[str, Any]:
    g = _Gen(SEED + i)
    rng = g.rng
    timeouts = None
    if i % 3 == 1:
        # Durations below are multiples of 40 ms, thresholds k*40 + 20 ms: never a tie.
        soft = rng.choice((100, 140, 180))
        timeouts = [soft, soft + rng.choice((60, 100)), rng.choice((300, 460, 620))]
    max_tx_size = rng.choice((None, None, None, 70, 90))
    override = rng.choice((None, None, 100, 600, 1500))
    steps: list[dict[str, Any]] = []
    weights = {
        "add": 26,
        "try_add": 26,
        "remove": 6,
        "apply_to_ledger": 7,
        "bump_tip": 5,
        "sync": 9,
        "snapshot": 5,
        "snapshot_for": 5,
        "capacity": 2,
    }
    ops = list(weights)
    for _ in range(rng.randrange(30, 60)):
        op = rng.choices(ops, weights=[weights[o] for o in ops])[0]
        who = rng.choice(("local", "remote"))
        if op == "add":
            # A production add that does not fit blocks; keep them to roomy mempools.
            steps.append({"op": "add", "who": who, "tx": g.some_tx()})
        elif op == "try_add":
            dt = 40 * rng.choice((0, 0, 1, 2, 3, 4, 5, 6, 8)) if timeouts else 0
            steps.append({"op": "try_add", "dt_ms": dt, "who": who, "tx": g.some_tx()})
        elif op == "remove":
            if g.txs:
                steps.append({"op": "remove", "txids": g.some_ids()})
        elif op == "apply_to_ledger":
            steps.append({"op": "apply_to_ledger", "tx": g.some_tx()})
        elif op == "snapshot_for":
            steps.append({"op": "snapshot_for", "slot_offset": rng.choice((0, 0, 1, 3))})
        else:
            steps.append({"op": op})
    steps.append({"op": "sync"})
    return {
        "name": f"random_{i:03d}",
        "max_tx_size": max_tx_size,
        "capacity_override": override,
        "timeouts_ms": timeouts,
        "steps": steps,
    }


def _chain(g: _Gen, n: int) -> list[dict[str, Any]]:
    """``n`` txs, each spending the previous one's single output (all valid in order)."""
    first = g.outputs[0]
    prev = (first[0], first[1])
    txs = []
    for _ in range(n):
        tx = _tx(None, [prev[0]], [["a", prev[1]]])
        txs.append(tx)
        prev = ([_txid(tx), 0], prev[1])
    return txs


def _named_scripts() -> list[dict[str, Any]]:
    g = _Gen(SEED - 1)
    gen = _genesis_outputs()
    out: list[dict[str, Any]] = []

    def script(name: str, steps: list[dict[str, Any]], **kw: Any) -> None:
        out.append(
            {
                "name": name,
                "max_tx_size": kw.get("max_tx_size"),
                "capacity_override": kw.get("capacity_override"),
                "timeouts_ms": kw.get("timeouts_ms"),
                "steps": steps,
            }
        )

    chain = _chain(g, 24)
    # Fill to capacity (1024 bytes: two 512-byte blocks), then a production
    # add that does not fit blocks; removing one frees room.
    script(
        "fill_then_block",
        [{"op": "capacity"}]
        + [{"op": "add", "who": "remote", "tx": t} for t in chain[:20]]
        + [{"op": "try_add", "dt_ms": 0, "who": "local", "tx": chain[20]}]
        + [{"op": "add", "who": "remote", "tx": chain[20]}]
        + [{"op": "add", "who": "local", "tx": chain[20]}]
        + [{"op": "snapshot"}, {"op": "remove", "txids": [_txid(chain[19])]}, {"op": "snapshot"}]
        + [
            {"op": "add", "who": "local", "tx": chain[19]},
            {"op": "add", "who": "local", "tx": chain[20]},
        ]
        + [{"op": "snapshot"}, {"op": "remove", "txids": [_txid(chain[0])]}, {"op": "snapshot"}],
    )
    # The override rounds up to whole blocks (Capacity.hs:71-90).
    for ov in (1, 512, 513, 2000):
        script(
            f"override_{ov}",
            [{"op": "capacity"}]
            + [{"op": "try_add", "dt_ms": 0, "who": "remote", "tx": t} for t in chain[:20]]
            + [{"op": "snapshot"}],
            capacity_override=ov,
        )
    # Phase-1 measure rejects (MockTxSizeTooBig) never wait for space.
    big = _tx(None, [gen[1][0]], [[a, 200] for a in "abcde"])
    script(
        "phase1_too_big",
        [
            {"op": "add", "who": "local", "tx": big},
            {"op": "try_add", "dt_ms": 0, "who": "remote", "tx": big},
        ]
        + [{"op": "add", "who": "remote", "tx": chain[0]}, {"op": "snapshot"}],
        max_tx_size=60,
    )
    # Timeouts: soft 100, hard 200, capacity 300 (ms).
    t = _chain(_Gen(SEED - 2), 12)
    script(
        "timeouts",
        [
            {"op": "try_add", "dt_ms": 40, "who": "remote", "tx": t[0]},
            {"op": "try_add", "dt_ms": 120, "who": "remote", "tx": t[1]},
            {"op": "try_add", "dt_ms": 120, "who": "local", "tx": t[1]},
            {"op": "try_add", "dt_ms": 240, "who": "local", "tx": t[1]},
            {"op": "try_add", "dt_ms": 240, "who": "remote", "tx": t[1]},
            {"op": "try_add", "dt_ms": 80, "who": "local", "tx": t[1]},
            {"op": "try_add", "dt_ms": 80, "who": "remote", "tx": t[2]},
            {"op": "try_add", "dt_ms": 80, "who": "remote", "tx": t[3]},
            {"op": "try_add", "dt_ms": 80, "who": "remote", "tx": t[4]},
            {"op": "try_add", "dt_ms": 80, "who": "local", "tx": t[5]},
            {"op": "try_add", "dt_ms": 0, "who": "local", "tx": t[5]},
            {"op": "snapshot"},
            {"op": "remove", "txids": [_txid(t[4])]},
            {"op": "try_add", "dt_ms": 0, "who": "local", "tx": t[4]},
            {"op": "add", "who": "remote", "tx": t[5]},
            {"op": "snapshot"},
        ],
        timeouts_ms=[100, 200, 300],
    )
    # Sync: the ledger adopts a tx that double-spends a mempool tx's input;
    # it and its dependants leave.
    c = _chain(_Gen(SEED - 3), 4)
    rival = _tx(None, [c[0]["ins"][0]], [["e", 1000]])
    script(
        "conflict_sync",
        [{"op": "add", "who": "remote", "tx": x} for x in c]
        + [
            {"op": "sync"},
            {"op": "apply_to_ledger", "tx": rival},
            {"op": "snapshot_for", "slot_offset": 0},
            {"op": "snapshot"},
            {"op": "sync"},
            {"op": "sync"},
        ],
    )
    # The ledger adopts the mempool's own first tx: the rest stays.
    c = _chain(_Gen(SEED - 4), 4)
    script(
        "adopted_sync",
        [{"op": "add", "who": "local", "tx": x} for x in c]
        + [
            {"op": "apply_to_ledger", "tx": c[0]},
            {"op": "sync"},
            {"op": "snapshot_for", "slot_offset": 2},
        ],
    )
    # Expiry: ExpireAtOnsetOf s fails once the validation slot reaches s.
    e = [_tx(s, [gen[i][0]], [["b", 1000]]) for i, s in enumerate((0, 1, 2, 3, 6))]
    script(
        "expiry_sync",
        [{"op": "add", "who": "remote", "tx": x} for x in e]
        + [
            {"op": "bump_tip"},
            {"op": "sync"},
            {"op": "bump_tip"},
            {"op": "bump_tip"},
            {"op": "sync"},
        ]
        + [{"op": "snapshot_for", "slot_offset": 4}, {"op": "bump_tip"}, {"op": "sync"}],
    )
    # Manual removal of a tx whose output a later tx spends.
    c = _chain(_Gen(SEED - 5), 5)
    script(
        "remove_with_dependants",
        [{"op": "add", "who": "remote", "tx": x} for x in c]
        + [
            {"op": "remove", "txids": [_txid(c[1])]},
            {"op": "snapshot"},
            {"op": "remove", "txids": [_txid(c[0]), "00" * 32]},
            {"op": "remove", "txids": ["11" * 32]},
            {"op": "snapshot"},
        ],
    )
    # Txs with no inputs are always valid: the same id twice in the mempool.
    empty = _tx(None, [], [])
    script(
        "empty_tx_twice",
        [
            {"op": "add", "who": "remote", "tx": empty},
            {"op": "add", "who": "local", "tx": empty},
            {"op": "snapshot"},
            {"op": "remove", "txids": [_txid(empty)]},
            {"op": "snapshot"},
        ],
    )
    return out


def scripts() -> list[dict[str, Any]]:
    """Every script, in file order: the named ones, then the seeded random walks."""
    return _named_scripts() + [_random_script(i) for i in range(RANDOM_SCRIPTS)]


# --------------------------------------------------------------------------
# Running and summarising
# --------------------------------------------------------------------------


def is_pinned(iid: str | None) -> bool:
    """True if ``iid`` is one of :data:`PINNED_IMAGES` (either store's ID)."""
    return iid is not None and any(
        iid in (p.manifest_digest, p.config_digest) for p in PINNED_IMAGES
    )


def _docker(iid: str, *args: str, stdin: bytes | None = None) -> bytes:
    cmd = ["docker", "run", "--rm", "--network", "none"]
    if stdin is not None:
        cmd.append("-i")
    proc = subprocess.run([*cmd, iid, *args], input=stdin, capture_output=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"mempool-traces {' '.join(args)} failed: {proc.stderr.decode()}")
    return proc.stdout


def _result_kind(step: dict[str, Any], res: Any) -> str:
    op = step["op"]
    if isinstance(res, str):
        return f"{op}:{res}"
    if isinstance(res, dict):
        for k in ("added", "rejected", "exn_mempool_timeout", "ledger_error"):
            if k in res:
                if k == "rejected":
                    return f"{op}:rejected:{next(iter(res['err']))}"
                if k == "ledger_error":
                    return f"{op}:ledger_error:{next(iter(res['ledger_error']))}"
                return f"{op}:{k}"
    return op


def coverage(lines: list[dict[str, Any]]) -> dict[str, Any]:
    """The coverage summary the meta file records (also recomputed by the replay test)."""
    kinds: Counter[str] = Counter()
    events: Counter[str] = Counter()
    details: Counter[str] = Counter()
    for line in lines:
        for step, ans in zip(line["script"]["steps"], line["answer"]["steps"], strict=True):
            kinds[_result_kind(step, ans["result"])] += 1
            for ev in ans["trace"]:
                events[ev["ev"]] += 1
                if ev["ev"] == "rejected":
                    det = ev["details"]
                    details["ledger" if det == "ledger" else "timeout_soft"] += 1
    return {
        "scripts": len(lines),
        "steps": sum(kinds.values()),
        "results": dict(sorted(kinds.items())),
        "events": dict(sorted(events.items())),
        "rejection_details": dict(sorted(details.items())),
    }


def _build(iid: str) -> bytes:
    ss = scripts()
    stdin = "".join(json.dumps(s, sort_keys=True) + "\n" for s in ss).encode()
    answers = _docker(iid, "run", stdin=stdin).decode().splitlines()
    if len(answers) != len(ss):
        raise RuntimeError(f"{len(answers)} answers for {len(ss)} scripts")
    out = []
    for s, a in zip(ss, answers, strict=True):
        ans = json.loads(a)
        if ans["name"] != s["name"]:
            raise RuntimeError(f"answer {ans['name']} for script {s['name']}")
        out.append(json.dumps({"script": s, "answer": ans}, sort_keys=True) + "\n")
    return "".join(out).encode()


def meta_for(data: bytes, iid: str, version: dict[str, Any]) -> dict[str, Any]:
    """The ``traces.meta.json`` of the vectors."""
    lines = [json.loads(x) for x in data.decode().splitlines()]
    return {
        "exporter": {
            "image": DEFAULT_IMAGE,
            "image_id": iid,
            "dockerfile": "infra/ledger-oracle/mempool-traces/Dockerfile",
            "packages": version,
            "freeze": "infra/ledger-oracle/cabal.project.freeze (cardano-node 11.2.4)",
            "command": ["run"],
        },
        "haskell": {
            "target": "cardano-node 11.2.4",
            "package": "ouroboros-consensus-5.5.0.0",
            "ouroboros_consensus_commit": CONSENSUS_COMMIT,
            "mempool": (
                "openMempoolWithoutSyncThread (Mempool/Init.hs:88-102) over a mocked "
                "LedgerInterface as in withTestMempoolWithTimeoutConfig "
                "(test/consensus-test/Test/Consensus/Mempool.hs:780-817), run in IOSim"
            ),
            "ledger": "unstable-mock-block SimpleBftBlock SimpleMockCrypto BftMockCrypto",
            "test_module": UTIL_HS,
            "test_module_sha256": UTIL_HS_SHA256,
        },
        "generation": {
            "seed": SEED,
            "random_scripts": RANDOM_SCRIPTS,
            "rule": (
                "vibe.tools.oracle.mempool_trace_vectors.scripts(): named scripts, then "
                "random walk i with random.Random(seed + i)"
            ),
        },
        "sha256": hashlib.sha256(data).hexdigest(),
        "coverage": coverage(lines),
        "json_form": {
            "line": '{"script": script, "answer": {"name", "steps": [step answer], "txs": [[txid, cbor hex]]}}',
            "step answer": '{"result", "trace": [event], "ledger_tip": "origin" | [slot, hash hex]}',
            "keys": "sorted; one script per line; see infra/ledger-oracle/mempool-traces/app/Main.hs",
        },
    }


def _dump(meta: dict[str, Any]) -> str:
    return json.dumps(meta, indent=2, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    """Write (or with ``--check`` compare) the vectors."""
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
    version = json.loads(_docker(iid, "version", "--json"))
    data = _build(iid)
    meta = _dump(meta_for(data, iid, version))
    if args.check:
        same = JSONL.read_bytes() == data and META.read_text() == meta
        print("mempool traces: " + ("identical" if same else "DIFFERENT"))
        return 0 if same else 1
    if not pinned:
        print("unpinned image, not written", file=sys.stderr)
        return 2
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    JSONL.write_bytes(data)
    META.write_text(meta)
    print(f"{len(data.splitlines())} scripts written to {JSONL.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
