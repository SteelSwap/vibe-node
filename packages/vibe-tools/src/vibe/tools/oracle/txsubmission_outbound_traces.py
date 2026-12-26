"""Freeze Haskell's own tx-submission outbound side as JSONL vectors (m7.7.11a).

The ``txsubmission-outbound-traces`` image
(``infra/ledger-oracle/txsubmission-outbound-traces/``, README.md
"Tx-submission outbound traces") links ouroboros-network 2.1.1.0 from the
cardano-node 11.2.4 build plan. It reads cases as JSON lines (a mempool, a
window ``max_unacked`` and a script of the inbound's ``MsgRequestTxIds`` and
``MsgRequestTxs`` with mempool changes between them) and runs, for each,
the library's ``txSubmissionOutbound`` over ``Mempool.Simple`` in io-sim,
writing every answer: the announced ``(txid, size)`` pairs, ``MsgDone``, the
txs sent, or the ``TxSubmissionProtocolError`` with its ``show`` and
``displayException``.

The cases are :data:`HAND_CASES` (one for every check and branch of
``recvMsgRequestTxIds`` and ``recvMsgRequestTxs``, Outbound.hs:107-255) and
:data:`RANDOM_COUNT` seeded cases of :func:`generate_case`: windows of 0 to
12, 0 to 15 txs, 1 to 15 steps, about a third of the requests breaking a
rule, duplicate and unknown txids, removes and re-adds between steps, and
blocking requests that wait until a forked thread changes the mempool or
sets ``Terminate``. A small model of the outbound (:class:`_Model`) only
steers the generator (which requests are valid, which would wait); the
answers are Haskell's.

The replay is ``tests/conformance/network/test_txsubmission_outbound_vectors.py``.

Usage (needs the pinned ``vibe-node/txsubmission-outbound-traces:11.2.4-m7711a`` image)::

    python -m vibe.tools.oracle.txsubmission_outbound_traces           # write the vectors
    python -m vibe.tools.oracle.txsubmission_outbound_traces --check   # regenerate, compare bytes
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
    "CASES_FILE",
    "DEFAULT_IMAGE",
    "HAND_CASES",
    "HASKELL_SOURCES",
    "META_FILE",
    "OUT_DIR",
    "PINNED_IMAGES",
    "RANDOM_COUNT",
    "all_cases",
    "coverage",
    "generate_case",
    "is_pinned",
    "load",
    "main",
]

REPO = Path(__file__).resolve().parents[6]
OUT_DIR = REPO / "tests/conformance/vectors/network/txsubmission-outbound"
CASES_FILE = OUT_DIR / "cases.jsonl"
META_FILE = OUT_DIR / "meta.json"
DEFAULT_IMAGE = "vibe-node/txsubmission-outbound-traces:11.2.4-m7711a"
ALLOW_UNPINNED_ENV = "VIBE_TXSUBMISSION_OUTBOUND_TRACES_ALLOW_UNPINNED"

PINNED_IMAGES: tuple[ImagePin, ...] = (
    ImagePin(
        arch="arm64",
        manifest_digest="sha256:6bff9f64784df5a317b63585a76d0b213ab3873e2db9833e33cc8820458c676d",
        config_digest="sha256:7a9565a93963423abf71e8cc5e1e5809731d12915c12c3375a110917f4c4202b",
    ),
)
"""Reproducible builds of ``infra/ledger-oracle/txsubmission-outbound-traces/Dockerfile``.

``manifest_digest`` is the image ID under Docker's containerd image store,
``config_digest`` under the classic store. README.md, "Tx-submission
outbound traces", records the same IDs and the build command.
"""

#: ouroboros-network commit of the 2.1.1.0 sources (vendor/ouroboros-network).
NETWORK_COMMIT = "f4bf3dd066553e48695800a4df0c5b0870060400"

_N = "ouroboros-network/ouroboros-network"

#: The Haskell sources whose behaviour the vectors record, with their SHA-256
#: (path under vendor/; the Dockerfile checks the CHaP tarball's copies, the
#: replay test the vendored ones).
HASKELL_SOURCES: dict[str, str] = {
    f"{_N}/lib/Ouroboros/Network/TxSubmission/Outbound.hs": (
        "ac5951b768a05f4bdb576cf1f93c08998c321b0d1317c44867f77244ad4d6890"
    ),
    f"{_N}/lib/Ouroboros/Network/TxSubmission/Mempool/Simple.hs": (
        "1607a49c2c054bacafc64559a42cac443bbc4b00bca2ec96a13d173594478ea5"
    ),
    f"{_N}/lib/Ouroboros/Network/TxSubmission/Mempool/Reader.hs": (
        "91827366784cecbdc97b78099f8fd092f7d626fa83dbdef9e78595dc90f6fa89"
    ),
    f"{_N}/api/lib/Ouroboros/Network/ControlMessage.hs": (
        "6b54968d8f42ae9b7ba9e2a9789582d895a2947362b976f197288d05fdef46fe"
    ),
    f"{_N}/protocols/lib/Ouroboros/Network/Protocol/TxSubmission2/Client.hs": (
        "62cde9e54785f901026587062b646303f1f95cdffdcc866beeaeadfc4b6c60ba"
    ),
    f"{_N}/protocols/lib/Ouroboros/Network/Protocol/TxSubmission2/Type.hs": (
        "f64cf37640cef9f87dfe1ca1c21a6885366a3cfb3277cbab33b85e50453a17a1"
    ),
}

#: Seeded random cases after the hand-written ones.
RANDOM_COUNT = 600
SEED0 = 7711_0000


def is_pinned(iid: str | None) -> bool:
    """True if ``iid`` is one of :data:`PINNED_IMAGES` (either store's ID)."""
    return iid is not None and any(
        iid in (p.manifest_digest, p.config_digest) for p in PINNED_IMAGES
    )


# ---------------------------------------------------------------------------
# Hand-written cases: every check and branch (Outbound.hs:107-255)
# ---------------------------------------------------------------------------


def _ids(blocking: bool, ack: int, req: int, then: list[dict[str, Any]] | None = None) -> dict:
    step: dict[str, Any] = {"op": "ids", "blocking": blocking, "ack": ack, "req": req}
    if then is not None:
        step["then"] = then
    return step


def _txs(*txids: int) -> dict[str, Any]:
    return {"op": "txs", "txids": list(txids)}


def _add(*txs: tuple[int, int]) -> dict[str, Any]:
    return {"op": "add", "txs": [list(t) for t in txs]}


def _remove(*txids: int) -> dict[str, Any]:
    return {"op": "remove", "txids": list(txids)}


def _readd(*txids: int) -> dict[str, Any]:
    return {"op": "readd", "txids": list(txids)}


_TERMINATE: dict[str, Any] = {"op": "terminate"}


def _mp(*txids: int, size: int = 100) -> list[list[int]]:
    return [[t, size + t] for t in txids]


HAND_CASES: list[tuple[str, int, list[list[int]], list[dict[str, Any]]]] = [
    # recvMsgRequestTxIds: the two window checks (:113-122)
    ("acked-too-many", 10, _mp(1, 2), [_ids(True, 1, 1)]),
    ("acked-too-many-wins-over-window", 1, _mp(1, 2), [_ids(True, 2, 100)]),
    ("too-many-zero-window", 0, _mp(1), [_ids(True, 0, 1)]),
    ("too-many-10-10-10", 10, _mp(*range(1, 11)), [_ids(True, 0, 10), _ids(False, 0, 10)]),
    ("window-exact-fit", 3, _mp(1, 2, 3, 4), [_ids(True, 0, 3), _ids(False, 1, 1)]),
    (
        "window-ack-frees-room",
        3,
        _mp(*range(1, 8)),
        [_ids(True, 0, 3), _ids(False, 2, 2), _ids(False, 0, 1)],
    ),
    # blocking (:158-180)
    ("blocking-req-zero", 10, _mp(1), [_ids(True, 0, 0)]),
    ("blocking-req-zero-before-non-empty", 10, _mp(1, 2), [_ids(True, 0, 1), _ids(True, 0, 0)]),
    ("blocking-with-unacked", 10, _mp(1, 2), [_ids(True, 0, 1), _ids(True, 0, 1)]),
    ("blocking-after-acking-all", 10, _mp(1, 2), [_ids(True, 0, 1), _ids(True, 1, 1)]),
    ("blocking-take-req", 10, _mp(1, 2, 3, 4), [_ids(True, 0, 2)]),
    ("blocking-waits-then-add", 10, [], [_ids(True, 0, 2, [_add((5, 7))])]),
    (
        "blocking-waits-then-add-two",
        10,
        [],
        [_ids(True, 0, 1, [_add((5, 7), (6, 8))]), _ids(False, 0, 1)],
    ),
    ("blocking-waits-then-terminate", 10, [], [_ids(True, 0, 2, [_TERMINATE])]),
    (
        "blocking-waits-then-remove-and-add",
        10,
        _mp(1),
        [
            _ids(True, 0, 1),
            _ids(True, 1, 1, [_remove(1), _add((9, 1))]),
        ],
    ),
    (
        "blocking-waits-then-readd",
        10,
        _mp(1, 2),
        [
            _ids(True, 0, 2),
            _ids(True, 2, 2, [_readd(1)]),
        ],
    ),
    (
        "blocking-terminate-and-add-together",
        10,
        [],
        [_ids(True, 0, 2, [_add((5, 1)), _TERMINATE])],
    ),
    ("terminate-wins-over-txs", 10, _mp(1, 2), [_TERMINATE, _ids(True, 0, 2)]),
    (
        "terminate-ignored-by-non-blocking",
        10,
        _mp(1, 2, 3),
        [
            _ids(True, 0, 1),
            _TERMINATE,
            _ids(False, 0, 1),
            _ids(False, 2, 0),
            _ids(True, 0, 1),
        ],
    ),
    ("done-after-all-acked", 10, _mp(1), [_ids(True, 0, 1), _ids(True, 1, 1, [_TERMINATE])]),
    # non-blocking (:182-194)
    ("non-blocking-ack0-req0", 10, _mp(1), [_ids(False, 0, 0)]),
    ("non-blocking-ack0-req0-with-unacked", 10, _mp(1), [_ids(True, 0, 1), _ids(False, 0, 0)]),
    ("non-blocking-empty-window", 10, _mp(1), [_ids(False, 0, 1)]),
    ("non-blocking-ack-all-req0", 10, _mp(1), [_ids(True, 0, 1), _ids(False, 1, 0)]),
    ("non-blocking-ack-some-req0", 10, _mp(1, 2), [_ids(True, 0, 2), _ids(False, 1, 0)]),
    ("non-blocking-empty-reply", 10, _mp(1), [_ids(True, 0, 1), _ids(False, 0, 3)]),
    (
        "non-blocking-sees-new-txs",
        10,
        _mp(1),
        [_ids(True, 0, 1), _add((2, 5), (3, 6)), _ids(False, 0, 1), _ids(False, 0, 5)],
    ),
    # recvMsgRequestTxs (:196-255)
    ("txs-empty-request", 10, _mp(1), [_ids(True, 0, 1), _txs()]),
    ("txs-order-kept", 10, _mp(1, 2, 3), [_ids(True, 0, 3), _txs(3, 1, 2)]),
    ("txs-unknown", 10, _mp(1), [_ids(True, 0, 1), _txs(9)]),
    ("txs-duplicate-in-request", 10, _mp(1, 2), [_ids(True, 0, 2), _txs(1, 2, 1)]),
    ("txs-foldr-duplicate-wins", 10, _mp(1), [_ids(True, 0, 1), _txs(9, 1, 1)]),
    ("txs-foldr-unavailable-wins", 10, _mp(1), [_ids(True, 0, 1), _txs(1, 9)]),
    ("txs-foldr-unknown-left-dup-right", 10, _mp(1, 2), [_ids(True, 0, 2), _txs(9, 2, 1, 2)]),
    ("txs-requested-twice", 10, _mp(1, 2), [_ids(True, 0, 2), _txs(1), _txs(1)]),
    ("txs-removed-omitted", 10, _mp(1, 2), [_ids(True, 0, 2), _remove(1), _txs(1, 2), _txs(1)]),
    (
        "txs-removed-then-acked",
        10,
        _mp(1, 2),
        [_ids(True, 0, 2), _remove(1), _txs(1), _ids(False, 1, 0), _txs(1)],
    ),
    ("txs-after-ack-unavailable", 10, _mp(1, 2), [_ids(True, 0, 2), _ids(False, 1, 0), _txs(1)]),
    (
        "txs-ack-releases-requested",
        10,
        _mp(1, 2),
        [_ids(True, 0, 2), _txs(1), _ids(False, 1, 0), _txs(2), _txs(2)],
    ),
    (
        "txs-readd-two-entries",
        10,
        _mp(1, 2),
        [
            _ids(True, 0, 2),
            _readd(1),
            _ids(False, 0, 1),
            _txs(1),
            _txs(1),
            _txs(1),
        ],
    ),
    (
        "txs-readd-ack-older",
        10,
        _mp(1, 2),
        [
            _ids(True, 0, 1),
            _readd(1),
            _ids(False, 0, 2),
            _txs(1),
            _txs(1),
            _ids(False, 1, 0),
            _txs(1),
        ],
    ),
    (
        "txs-readd-ack-older-unrequested-newer",
        10,
        _mp(1),
        [
            _ids(True, 0, 1),
            _readd(1),
            _ids(False, 0, 1),
            _txs(1),
            _ids(False, 1, 0),
            _txs(1),
            _txs(1),
        ],
    ),
    (
        "txs-duplicate-entries-same-request",
        10,
        _mp(1),
        [
            _ids(True, 0, 1),
            _readd(1),
            _ids(False, 0, 1),
            _txs(1, 1),
        ],
    ),
]


# ---------------------------------------------------------------------------
# Seeded random cases
# ---------------------------------------------------------------------------


class _Model:
    """A sketch of the outbound used only to steer the generator (validity, waits)."""

    def __init__(self, max_unacked: int, mempool: list[list[int]]) -> None:
        self.max_unacked = max_unacked
        self.seq: list[tuple[int, int]] = [(i, t) for i, (t, _s) in enumerate(mempool)]
        self.next_idx = len(mempool)
        self.unacked: list[tuple[int, int]] = []
        self.requested: set[int] = set()
        self.last_idx = -1
        self.terminated = False
        self.ended = False

    def after(self, idx: int) -> list[tuple[int, int]]:
        return [(i, t) for i, t in self.seq if i > idx]

    def mutate(self, m: dict[str, Any]) -> None:
        op = m["op"]
        if op == "add":
            for t, _s in m["txs"]:
                self.seq.append((self.next_idx, t))
                self.next_idx += 1
        elif op == "remove":
            self.seq = [(i, t) for i, t in self.seq if t not in m["txids"]]
        elif op == "readd":
            moved = [t for _i, t in self.seq if t in m["txids"]]
            self.seq = [(i, t) for i, t in self.seq if t not in m["txids"]]
            for t in moved:
                self.seq.append((self.next_idx, t))
                self.next_idx += 1
        else:
            self.terminated = True

    def ids(self, blocking: bool, ack: int, req: int, then: list[dict[str, Any]]) -> None:
        n = len(self.unacked)
        rest = n - ack
        bad = (
            ack > n
            or rest + req > self.max_unacked
            or (blocking and (req == 0 or rest != 0))
            or (not blocking and ((req == 0 and ack == 0) or rest == 0))
        )
        if bad:
            self.ended = True
            return
        waits = blocking and (self.terminated or not self.after(self.last_idx))
        if waits:  # the forked thread's mutations wake the wait (or not)
            for m in then:
                self.mutate(m)
            if self.terminated or not self.after(self.last_idx):
                self.ended = True  # MsgDone (or a wait nothing wakes)
                return
        new = self.after(self.last_idx)[:req]
        dropped, self.unacked = self.unacked[:ack], self.unacked[ack:]
        self.requested -= {i for _t, i in dropped}
        self.unacked += [(t, i) for i, t in new]
        if new:
            self.last_idx = new[-1][0]
        if blocking and not waits:  # applied after a reply that did not wait
            for m in then:
                self.mutate(m)

    def txs(self, txids: list[int]) -> None:
        seen: set[int] = set()
        idxs: list[int] = []
        for t in reversed(txids):
            if t in seen:
                self.ended = True
                return
            r = next((i for u, i in self.unacked if u == t and i not in self.requested), None)
            if r is None:
                self.ended = True
                return
            idxs.append(r)
            seen.add(t)
        self.requested |= set(idxs)


def _ids_step(rng: random.Random, model: _Model, pool: list[int], sizes: dict[int, int]) -> dict:
    n = len(model.unacked)
    if n == 0 or rng.random() < 0.25:  # a blocking request acknowledges everything
        blocking, ack = True, n
    else:  # a non-blocking one keeps at least one entry
        blocking, ack = False, rng.randint(0, n - 1)
    room = model.max_unacked - (n - ack)
    if room <= 0:
        req = 0
    else:
        req = rng.randint(1 if blocking or ack == 0 else 0, room)
    if rng.random() < 0.1:  # break a rule (about a third of the cases end on one)
        kind = rng.choice(["ack", "window", "nothing", "style"])
        if kind == "ack":
            ack = n + rng.randint(1, 3)
        elif kind == "window":
            req = room + rng.randint(1, 3)
        elif kind == "nothing":
            req = 0
            ack = 0 if not blocking else ack
        else:
            blocking = not blocking
    step = _ids(blocking, ack, req)
    if blocking:
        would_wait = model.terminated or not model.after(model.last_idx)
        if would_wait or rng.random() < 0.2:
            then: list[dict[str, Any]] = []
            if rng.random() < 0.3 and model.seq:
                then.append(_remove(rng.choice(model.seq)[1]))
            r = rng.random()
            if r < 0.2:
                then.append(_TERMINATE)
            elif r < 0.35 and model.seq:
                then.append(_readd(rng.choice(model.seq)[1]))
            else:
                t = rng.choice(pool)
                then.append(_add((t, sizes.setdefault(t, rng.randint(0, 65536)))))
            step["then"] = then
    return step


def _txs_step(rng: random.Random, model: _Model, pool: list[int]) -> dict:
    known = [t for t, _i in model.unacked]
    k = rng.randint(0, min(4, len(known) + 1))
    txids = rng.sample(known, min(k, len(known))) if known else []
    r = rng.random()
    if r < 0.06:
        txids.insert(rng.randint(0, len(txids)), rng.choice(pool + [999]))  # maybe unknown
    elif r < 0.12 and txids:
        txids.insert(rng.randint(0, len(txids)), rng.choice(txids))  # a duplicate
    return _txs(*txids)


def _mut_step(rng: random.Random, model: _Model, pool: list[int], sizes: dict[int, int]) -> dict:
    r = rng.random()
    present = [t for _i, t in model.seq]
    if r < 0.35 or not present:
        k = rng.randint(1, 3)
        return _add(
            *[(t, sizes.setdefault(t, rng.randint(0, 65536))) for t in rng.sample(pool, k)]
        )
    if r < 0.65:
        return _remove(*rng.sample(present, rng.randint(1, min(2, len(present)))))
    if r < 0.95:
        return _readd(*rng.sample(present, rng.randint(1, min(2, len(present)))))
    return _TERMINATE


def generate_case(seed: int) -> dict[str, Any]:
    """One seeded case (without its ``id``)."""
    rng = random.Random(seed)
    max_unacked = rng.randint(0, 12)
    pool = list(range(1, 21))
    sizes: dict[int, int] = {}
    n = rng.randint(0, 15)
    mempool = []
    for t in rng.sample(pool, n):
        sizes[t] = rng.randint(0, 65536)
        mempool.append([t, sizes[t]])
    model = _Model(max_unacked, mempool)
    steps: list[dict[str, Any]] = []
    for _ in range(rng.randint(1, 15)):
        if model.ended:
            break
        r = rng.random()
        if r < 0.45:
            step = _ids_step(rng, model, pool, sizes)
            model.ids(step["blocking"], step["ack"], step["req"], step.get("then", []))
        elif r < 0.8:
            step = _txs_step(rng, model, pool)
            model.txs(step["txids"])
        else:
            step = _mut_step(rng, model, pool, sizes)
            model.mutate(step)
        steps.append(step)
    return {"max_unacked": max_unacked, "mempool": mempool, "steps": steps}


def all_cases() -> list[dict[str, Any]]:
    """Every case, with ``id`` (from 0) and ``name``: the hand-written ones, then the seeded ones."""
    cases: list[dict[str, Any]] = []
    for name, w, mempool, steps in HAND_CASES:
        cases.append({"name": name, "max_unacked": w, "mempool": mempool, "steps": steps})
    for i in range(RANDOM_COUNT):
        cases.append({"name": f"random-{i}", **generate_case(SEED0 + i)})
    return [{"id": i, **c} for i, c in enumerate(cases)]


# ---------------------------------------------------------------------------
# Coverage, files, main
# ---------------------------------------------------------------------------


def coverage(vectors: list[dict[str, Any]]) -> dict[str, Any]:
    """How often each answer occurs in Haskell's outputs."""
    kinds: Counter[str] = Counter()
    for v in vectors:
        steps = v["case"]["steps"]
        for step, out in zip(steps, v["haskell"]["outputs"], strict=False):
            if "error" in out:
                kinds[out["error"]] += 1
            elif "done" in out:
                kinds["done-waited" if out["waited"] else "done"] += 1
            elif "ids" in out:
                kinds["ids-waited" if out["waited"] else "ids"] += 1
                if not out["ids"]:
                    kinds["ids-empty"] += 1
            elif "txs" in out:
                kinds["txs"] += 1
                if len(out["txs"]) < len(step["txids"]):
                    kinds["txs-omitted-removed"] += 1
            else:
                kinds["mutation"] += 1
    return dict(sorted(kinds.items()))


def load() -> list[dict[str, Any]]:
    """The frozen vectors: ``[{"case": ..., "haskell": ...}]``."""
    return [json.loads(x) for x in CASES_FILE.read_text().splitlines() if x.strip()]


def _docker(iid: str, args: list[str], stdin: bytes = b"") -> bytes:
    proc = subprocess.run(
        ["docker", "run", "--rm", "-i", "--network", "none", iid, *args],
        input=stdin,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"txsubmission-outbound-traces {' '.join(args)} failed: {proc.stderr.decode()}"
        )
    return proc.stdout


def _line(obj: dict[str, Any]) -> bytes:
    return json.dumps(obj, separators=(",", ":"), sort_keys=True).encode() + b"\n"


JSON_FORM = {
    "case": (
        '{"id", "name", "max_unacked", "mempool": [[txid, size]] (indices 0..n-1), '
        '"steps": [step]}'
    ),
    "steps": (
        '{"op": "ids", "blocking", "ack", "req", "then"?: [mutation]} | {"op": "txs", "txids"} '
        '| mutation; mutation = {"op": "add", "txs": [[txid, size]]} | {"op": "remove", '
        '"txids"} | {"op": "readd", "txids"} | {"op": "terminate"}'
    ),
    "then": (
        "applied in one STM transaction by a thread forked before the request, after "
        "threadDelay 1 (simulated); the next step runs after it"
    ),
    "outputs": (
        'one per step until the first error or done: {"ids": [[txid, size]], "waited"} | '
        '{"done": true, "waited"} | {"txs": [[txid, size]]} | {"ok": true} | '
        '{"error": constructor, "show", "display"}'
    ),
}


def meta_for(
    vectors: list[dict[str, Any]], data: bytes, iid: str, version: dict[str, Any], image: str
) -> dict[str, Any]:
    return {
        "exporter": {
            "image": image,
            "image_id": iid,
            "dockerfile": "infra/ledger-oracle/txsubmission-outbound-traces/Dockerfile",
            "compiler": version["compiler"],
            "packages": version["linked"],
            "freeze": "infra/ledger-oracle/cabal.project.freeze (cardano-node 11.2.4)",
            "command": ["outbound"],
        },
        "haskell": {
            "target": "cardano-node 11.2.4",
            "packages": ["ouroboros-network-2.1.1.0"],
            "ouroboros_network_commit": NETWORK_COMMIT,
            "sources": HASKELL_SOURCES,
            "function": (
                "txSubmissionOutbound (Outbound.hs:85-255) over Mempool.Simple.getReader fst snd "
                "(Simple.hs:89-125), control message readTVar, under runSim"
            ),
        },
        "generation": {
            "hand_cases": len(HAND_CASES),
            "random_seed0": SEED0,
            "random_count": RANDOM_COUNT,
            "rule": (
                "all_cases() of vibe.tools.oracle.txsubmission_outbound_traces: HAND_CASES, "
                "then generate_case(seed0 + i) for i in range(random_count)"
            ),
        },
        "files": {CASES_FILE.name: hashlib.sha256(data).hexdigest()},
        "coverage": coverage(vectors),
        "json_form": JSON_FORM,
        "replay": "tests/conformance/network/test_txsubmission_outbound_vectors.py",
        "regenerate": "python -m vibe.tools.oracle.txsubmission_outbound_traces",
    }


def _build(iid: str) -> tuple[list[dict[str, Any]], bytes]:
    cases = all_cases()
    out = _docker(iid, ["outbound"], b"".join(_line(c) for c in cases))
    answers = [json.loads(line) for line in out.splitlines() if line.strip()]
    assert len(answers) == len(cases), (len(answers), len(cases))
    vectors = []
    for c, a in zip(cases, answers, strict=True):
        assert a["id"] == c["id"], (a["id"], c["id"])
        assert "sim_failure" not in a, (c["name"], a["sim_failure"])
        vectors.append({"case": c, "haskell": a})
    return vectors, b"".join(_line(v) for v in vectors)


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
    vectors, data = _build(iid)
    meta = (
        json.dumps(meta_for(vectors, data, iid, version, DEFAULT_IMAGE), indent=2, sort_keys=True)
        + "\n"
    )
    if args.check:
        same = (
            CASES_FILE.exists()
            and CASES_FILE.read_bytes() == data
            and META_FILE.exists()
            and META_FILE.read_text() == meta
        )
        print(f"{len(vectors)} cases; " + ("identical" if same else "DIFFERENT"))
        return 0 if same else 1
    if not pinned:
        print("unpinned image, not written", file=sys.stderr)
        return 2
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    CASES_FILE.write_bytes(data)
    META_FILE.write_text(meta)
    print(f"{len(vectors)} cases written to {OUT_DIR.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
