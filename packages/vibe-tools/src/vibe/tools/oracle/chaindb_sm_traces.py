"""Freeze Haskell's own ChainDB state machine as JSONL traces (m7.0.10b pass 3, m7.6.5b).

Pass 3 of the storage-model traces (:mod:`vibe.tools.oracle.storage_traces`
is passes 1 and 2). The ``chaindb-sm-traces`` image
(``infra/ledger-oracle/storage-traces/chaindb-sm/``, README.md
"Storage-model traces, pass 3") compiles ouroboros-consensus 5.5.0.0's
``Test.Ouroboros.Storage.ChainDB.StateMachine`` and ``.Model`` (storage-test)
unchanged but for the export list, generates command sequences with
Haskell's own generator (``generateCommands`` of ``smUnused``,
StateMachine.hs:1118-1494, :2364-2378) from fixed seeds, and prints for every command
the model's response (the response the real ChainDB must give, checked by
the q-s-m postcondition) and the model after it: its selected chain, its
ImmutableDB and the tip of its immutable prefix. Each case is also run
against the real ChainDB as ``prop_sequential`` does (``real_ok``).

Choices (the meta records them):

* LoE disabled and no Peras commands (``AddPerasCert``, ``AddPerasVote``,
  ``GetLatestPerasCertOnChainRound`` are dropped from the generator with
  ``suchThat``): 11.2.4 runs neither. Block bodies still carry the mock
  Peras certificates ``genBody`` puts in a fifth of them; with no cert in
  the Peras DB they weigh nothing.
* Two batches: ``all`` keeps every non-empty case of 200, for the chain
  selection and ChainDB consumers (plan modules 6.6, 6.7); ``followers``
  keeps, of 3000 cases, those with a ``FollowerInstruction`` or
  ``FollowerForward`` that does not fail, since Haskell's generator rarely
  reaches a follower (plan module 6.5b).

The replay is ``tests/conformance/storage/test_chaindb_follower_traces.py``.

Usage (needs the pinned ``vibe-node/chaindb-sm-traces:11.2.4-m765b`` image)::

    python -m vibe.tools.oracle.chaindb_sm_traces           # write the traces
    python -m vibe.tools.oracle.chaindb_sm_traces --check   # regenerate, compare bytes
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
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
    "HASKELL_MODULES",
    "OUT_DIR",
    "PINNED_IMAGES",
    "Batch",
    "coverage",
    "is_pinned",
    "load",
    "main",
    "split",
]

REPO = Path(__file__).resolve().parents[6]
OUT_DIR = REPO / "tests/conformance/vectors/storage/chaindb-sm"
DEFAULT_IMAGE = "vibe-node/chaindb-sm-traces:11.2.4-m765b"
ALLOW_UNPINNED_ENV = "VIBE_STORAGE_TRACES_ALLOW_UNPINNED"

PINNED_IMAGES: tuple[ImagePin, ...] = (
    ImagePin(
        arch="arm64",
        manifest_digest="sha256:e87cc6327c697ec498fea74e7d451ca67cf942788c4fd66cd478bfa331856172",
        config_digest="sha256:afc5d0cc3dea7704e7a4a94290484149a3a99051789949954678c7d9d5680765",
    ),
)
"""Reproducible builds of ``infra/ledger-oracle/storage-traces/chaindb-sm/Dockerfile``.

As for :data:`vibe.tools.oracle.storage_traces.PINNED_IMAGES`:
``manifest_digest`` is the image ID under Docker's containerd image store,
``config_digest`` under the classic store. README.md, "Storage-model traces,
pass 3", records the same IDs and the build command.
"""

#: ouroboros-consensus commit of the 5.5.0.0 release (vendor/pins.toml).
CONSENSUS_COMMIT = "88ae3dbc203891130b77247d9efd0f5606da1533"
_T = "ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage"
_S = "ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl"

#: The Haskell modules the image compiles or whose behaviour the traces
#: record, with their SHA-256 (path under vendor/ouroboros-consensus and in
#: the 5.5.0.0 tarball). The Dockerfile checks the tarball's copies; the
#: replay test checks the vendored ones.
HASKELL_MODULES: dict[str, str] = {
    f"{_T}/ChainDB/Model.hs": "649c62b2b6be0ced9672ef1a0a3358bf05d2339baf2458552b411247f02b3690",
    f"{_T}/ChainDB/StateMachine.hs": "1992655d3782307408c4e2dce93c19549f718ef2d52701c85857387f9b05a8d6",
    f"{_T}/Orphans.hs": "7f57f36a96e7a1fd73907bc4bffaf6fd4fe2f184977217de80ef38139c0c72ea",
    f"{_T}/PerasCertDB/Model.hs": "25887e6352670c7184aded2d8f69566949788d543617aa670117da242a2b3a83",
    f"{_T}/PerasVoteDB/Model.hs": "5cf30a9373b297a73818d1b22b3e39826b93c1366d7460c8e37ecf00a8b7c81e",
    f"{_T}/PerasVoteDB/StateMachine.hs": "9fc0556c8ed03d10bc826dacabaa78e75eb2566108d26e520033065aadad9391",
    f"{_S}/Follower.hs": "377eff8c211d3e27af9d9da279fbc01d000eebf18dacd2645c2a2e4e3150c14a",
    f"{_S}/ChainSel.hs": "c8eeaae892a1e81b0b93b30851c3427717f178b79090565b707df8c576e6e915",
    f"{_S}/Background.hs": "7d8616901bc6df82ed1e300e83585dad2998f5055ac1e1d8adf7f8286b2478f3",
    "ouroboros-consensus/src/unstable-consensus-testlib/Test/Ouroboros/Storage/TestBlock.hs": (
        "7dc1e7f8fa350704f58363649ac0af5f7ba19a165f28c9e96d98be62ae0db9da"
    ),
}

#: Follower commands; a case is follower-relevant if one of the first two
#: succeeds.
FOLLOWER_QUERIES = ("FollowerInstruction", "FollowerForward")


@dataclass(frozen=True, slots=True)
class Batch:
    """One batch of cases: seeds, and which cases are kept."""

    name: str
    seed0: int
    count: int
    sizes: int
    keep: str  # "non-empty" or "followers"
    #: Cases ``[i * part, (i + 1) * part)`` go to part file ``i``.
    part: int

    @property
    def meta_path(self) -> Path:
        return OUT_DIR / f"{self.name}.meta.json"

    def file_name(self, part_no: int) -> str:
        return f"{self.name}_{part_no:02d}.jsonl"


BATCHES: tuple[Batch, ...] = (
    Batch(name="all", seed0=545_400_000, count=200, sizes=100, keep="non-empty", part=100),
    Batch(name="followers", seed0=545_410_000, count=3000, sizes=100, keep="followers", part=500),
)


def is_pinned(iid: str | None) -> bool:
    """True if ``iid`` is one of :data:`PINNED_IMAGES` (either store's ID)."""
    return iid is not None and any(
        iid in (p.manifest_digest, p.config_digest) for p in PINNED_IMAGES
    )


def _docker(iid: str, *args: str) -> bytes:
    proc = subprocess.run(
        ["docker", "run", "--rm", "--network", "none", iid, *args],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"chaindb-sm-traces {' '.join(args)} failed: {proc.stderr.decode()}")
    return proc.stdout


@dataclass(frozen=True, slots=True)
class Case:
    """One case: its header line and its step lines, as bytes and parsed."""

    header: dict[str, Any]
    steps: list[dict[str, Any]]
    data: bytes


def split(out: bytes) -> list[Case]:
    """The exporter's output, one :class:`Case` per header line."""
    cases: list[Case] = []
    head: dict[str, Any] | None = None
    steps: list[dict[str, Any]] = []
    lines: list[bytes] = []
    for line in out.splitlines(keepends=True):
        obj = json.loads(line)
        if "case" in obj:
            if head is not None:
                cases.append(Case(head, steps, b"".join(lines)))
            head, steps, lines = obj, [], [line]
        else:
            steps.append(obj)
            lines.append(line)
    if head is not None:
        cases.append(Case(head, steps, b"".join(lines)))
    return cases


def load(data: bytes) -> list[Case]:
    """The cases of one part file."""
    return split(data)


def follower_relevant(case: Case) -> bool:
    """A ``FollowerInstruction`` or ``FollowerForward`` that does not fail."""
    return any(
        s["cmd"]["cmd"] in FOLLOWER_QUERIES and "error" not in s["resp"] for s in case.steps
    )


def kept(batch: Batch, case: Case) -> bool:
    if not case.steps:
        return False
    return batch.keep == "non-empty" or follower_relevant(case)


def _resp_tag(step: dict[str, Any]) -> str:
    r = step["resp"]
    if "error" in r:
        return r["error"]
    tag = r["tag"]
    if tag == "MbChainUpdate":
        return tag + "/" + (r["update"]["tag"] if r["update"] else "Nothing")
    if tag == "MbPoint":
        return tag + "/" + ("Nothing" if r["point"] is None else "Just")
    return tag


def coverage(cases: list[Case]) -> dict[str, Any]:
    """Counts of commands and response kinds (also recomputed by the replay test)."""
    cmds: Counter[str] = Counter()
    resps: Counter[str] = Counter()
    for c in cases:
        for s in c.steps:
            cmd = s["cmd"]["cmd"]
            cmds[cmd] += 1
            resps[f"{cmd} {_resp_tag(s)}"] += 1
    return {
        "cases": len(cases),
        "steps": sum(len(c.steps) for c in cases),
        "real_ok": sum(bool(c.header["real_ok"]) for c in cases),
        "k": dict(sorted(Counter(str(c.header["k"]) for c in cases).items())),
        "chunk_can_contain_ebb": sum(bool(c.header["chunk_can_contain_ebb"]) for c in cases),
        "commands": dict(sorted(cmds.items())),
        "responses": dict(sorted(resps.items())),
    }


JSON_FORM = {
    "hash": "int: TestHeaderHash (an Int; its raw form is the 8-byte big-endian Binary encoding)",
    "point": '"origin" or {"slot": int, "hash": hash}',
    "block": (
        '{hash, prev (hash or "genesis"), body_hash, slot, block_no, chain_length, '
        "ebb (epoch or null), fork_no, is_valid, has_peras_cert, raw (hex of "
        "testBlockToLazyByteString, the EncodeDisk bytes), header_offset (2), "
        "header_size (length of serialise testHeader)}"
    ),
    "components": (
        "AllComponents (StateMachine.hs:347-378): {verified_block, block, header (hashes), "
        "raw_block, raw_header (hex), hash, slot, is_ebb, block_size, header_size}; "
        "the nested context is CtxtTestBlock and is left out"
    ),
    "chain_update": '{"tag": "AddBlock", "value": components} or {"tag": "RollBack", "point": point}',
    "error": '{"error": "ClosedDBError" | "ClosedFollowerError" | "InvalidIteratorRange"}',
}

FIELDS = {
    "header line": (
        "case, seed, size, k, chunk_size, chunk_can_contain_ebb, loe, steps, "
        "real_ok (the real ChainDB passed prop_sequential's checks), reason"
    ),
    "step line": (
        "step, cmd {cmd, ...}, resp (the model's response; every follower response "
        "is {tag: Flr, follower} | {tag: MbChainUpdate, update} | {tag: MbPoint, point} | "
        "{tag: Unit} or an error), chain (the model's currentChain, oldest first, "
        "null if unchanged), imm_db (immutableDbChain, null if unchanged), "
        "immutable_tip (head of immutableChain k), open"
    ),
    "follower ids": "the model's CPS FollowerIds (never reused, ProducerState.hs:136-147)",
}


def meta_for(
    batch: Batch,
    kept_cases: list[Case],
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
            "dockerfile": "infra/ledger-oracle/storage-traces/chaindb-sm/Dockerfile",
            "compiler": version["compiler"],
            "packages": version["packages"],
            "freeze": "infra/ledger-oracle/cabal.project.freeze (cardano-node 11.2.4)",
            "command": ["chaindb-sm", str(batch.seed0), str(batch.count), str(batch.sizes)],
        },
        "haskell": {
            "target": "cardano-node 11.2.4",
            "package": "ouroboros-consensus-5.5.0.0",
            "ouroboros_consensus_commit": CONSENSUS_COMMIT,
            "modules": HASKELL_MODULES,
            "generator": (
                "generateCommands (smUnused LoEDisabled k chunkInfo) Nothing "
                f"({_T}/ChainDB/StateMachine.hs:1118-1494, :2364-2378), "
                "k = genSecurityParam (:2345-2351), chunkInfo = arbitrary SmallChunkInfo"
            ),
            "responses": "the model's (lockstep / toMock, StateMachine.hs:985-1103)",
            "real": "prop_sequential's run (StateMachine.hs:2380-2512) on the same commands",
        },
        "generation": {
            "seed0": batch.seed0,
            "count": batch.count,
            "sizes": batch.sizes,
            "rule": (
                "case i (from 0): seed = seed0 + i, size = i mod sizes, "
                "(k, chunkInfo, cmds) = unGen genCase (mkQCGen seed) size"
            ),
            "keep": (
                "every case with at least one command"
                if batch.keep == "non-empty"
                else "cases with a FollowerInstruction or FollowerForward that does not fail"
            ),
            "part_files": f"case i goes to part i // {batch.part}",
            "deviations": [
                "LoE disabled (LoEDisabled), as 11.2.4 runs",
                "AddPerasCert, AddPerasVote and GetLatestPerasCertOnChainRound removed "
                "from the generator with suchThat (no Peras in 11.2.4); block bodies "
                "may still carry a mock Peras certificate (genBody)",
            ],
        },
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in sorted(files.items())},
        "coverage": coverage(kept_cases),
        "json_form": JSON_FORM,
        "fields": FIELDS,
        "replay": "tests/conformance/storage/test_chaindb_follower_traces.py",
        "regenerate": "python -m vibe.tools.oracle.chaindb_sm_traces",
    }


def dump(meta: dict[str, Any]) -> str:
    return json.dumps(meta, indent=2, sort_keys=True) + "\n"


def batch_files(batch: Batch) -> list[Path]:
    return sorted(OUT_DIR.glob(f"{batch.name}_*.jsonl"))


def _build(batch: Batch, out: bytes) -> tuple[list[Case], dict[str, bytes]]:
    cases = split(out)
    assert len(cases) == batch.count, (batch.name, len(cases))
    keep = [c for c in cases if kept(batch, c)]
    files: dict[str, list[bytes]] = {}
    for c in keep:
        files.setdefault(batch.file_name(c.header["case"] // batch.part), []).append(c.data)
    return keep, {name: b"".join(parts) for name, parts in files.items()}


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
    version = json.loads(_docker(iid, "version", "--json"))
    status = 0
    for batch in BATCHES:
        out = _docker(iid, "chaindb-sm", str(batch.seed0), str(batch.count), str(batch.sizes))
        keep, want = _build(batch, out)
        meta = dump(meta_for(batch, keep, want, iid, version, DEFAULT_IMAGE))
        if args.check:
            have = {f.name: f.read_bytes() for f in batch_files(batch)}
            same = (
                have == want and batch.meta_path.exists() and batch.meta_path.read_text() == meta
            )
            print(f"{batch.name}: {len(keep)} cases; " + ("identical" if same else "DIFFERENT"))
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
        print(f"{batch.name}: {len(keep)} cases written to {OUT_DIR.relative_to(REPO)}")
    return status


if __name__ == "__main__":
    sys.exit(main())
