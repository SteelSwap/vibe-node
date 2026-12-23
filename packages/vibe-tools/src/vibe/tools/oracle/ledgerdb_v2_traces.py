"""Freeze Haskell's own LedgerDB V2 state machine as command/response traces (m7.0.10b, pass 2).

Plan module 0.10b, "Haskell storage-model traces", pass 2. The
``storage-traces`` image (``infra/ledger-oracle``, ``--target
storage-traces``; README.md, "Storage-model traces") compiles
ouroboros-consensus 5.5.0.0's storage-test
``Test.Ouroboros.Storage.LedgerDB.StateMachine`` and its ``TestBlock``. Its
``ledgerdb-v2`` mode generates the command list with quickcheck-dynamic's own
generator over Haskell's ``StateModel Model`` instance, runs each command
through Haskell's ``perform`` against the in-memory V2 LedgerDB (fs-sim's
simulated file system), checks Haskell's postconditions, and prints the
commands with their responses. It also runs Haskell's property
``prop_sequential`` on the same command list. The LSM backend is not run.

This module runs it with fixed seeds and writes one JSONL file per trace
(the V2 replayer of PR #209 replays a file as one run from ``Init``) and one
``.meta.json`` per batch:

* ``state_machine``: Haskell's generator and property unchanged;
* ``negative``: the same generator, but the ``ValidateAndCommit`` commands
  with a rollback past the limit, which Haskell's generator makes and its
  precondition then drops, run as quickcheck-dynamic negative actions
  (``ValidateExceededRollBack``, checked by Haskell's
  ``postconditionOnFailure``);
* ``forks``: ``negative`` plus fork blocks (fork number 1-3; Haskell's
  ``genBlocks`` only makes fork 0, so its runs never switch to a different
  block);
* ``invalid`` (in ``ledgerdb-v2-invalid/``: a ``"valid": false`` block and
  an ``"invalid"`` response, which the #209 replayer does not read yet):
  ``forks`` plus a block marked ``Invalid`` appended to half of the
  ``ValidateAndCommit`` commands.

The replay against vibe's V2 LedgerDB belongs to the consumer (PR #209,
module 6.3). The offline loader test
(``tests/conformance/storage/test_ledger_db_v2_vectors.py``) only checks that
the files are well formed, agree with their metas and are consistent with
themselves.

Usage: ``python -m vibe.tools.oracle.storage_traces`` writes both passes.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "BATCHES",
    "Batch",
    "Trace",
    "batch_files",
    "coverage",
    "meta_for",
    "parse_base_point",
    "point_of",
    "split",
]

REPO = Path(__file__).resolve().parents[6]
VECTORS = REPO / "tests/conformance/vectors/storage"

CONSENSUS_COMMIT = "88ae3dbc203891130b77247d9efd0f5606da1533"
_TEST = "ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage/LedgerDB"
_LIB = "ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB"
SM_TEST = f"{_TEST}/StateMachine.hs"
SM_TEST_SHA256 = "2adfb89e2aa8863b007a21a944f97606fe81ee69c8c76d93f8467cc662ba91d3"
TB_TEST = f"{_TEST}/StateMachine/TestBlock.hs"
TB_TEST_SHA256 = "6b1a1ccd2cc87df9112d120c01693149d09b66da7587c5ef44ad906fb0c8059e"

#: The library modules the traces exercise, as the Dockerfile checks them in
#: the tarball and the loader test in vendor/ouroboros-consensus.
LIBRARY_MODULES: dict[str, str] = {
    f"{_LIB}/V2.hs": "6f53489865ca71208ea4026ab9616cf239730bbd4c08ba9fd56e3f2346268566",
    f"{_LIB}/Forker.hs": "e6af651976528029385a352ce9da4abcba10dd9903e54afaaf8064d82ca0a03a",
    f"{_LIB}/API.hs": "143e89b36c91007bc7f802f70992f60739f5d8792b25a7baa7696302cf600319",
    f"{_LIB}/V2/InMemory.hs": "5dd051f1a35694df26b121faa12b9949726372880f2df0a29963b08b51b13b99",
    f"{_LIB}/V2/LedgerSeq.hs": "6ab6fd3554b06c7632f739aeee8a8b8db7f234c78c498ba3e02285eea6eda253",
    f"{_LIB}/V2/Forker.hs": "562fb49a78c8ff7309369487cbe53c3ea02a562e149fa05a40ab6ff73c051c6d",
    "ouroboros-consensus/src/unstable-consensus-testlib/Test/Util/TestBlock.hs": (
        "757eb5ee20402606e696adbf8f548b85533664c51edd875fed0b266dc1637d74"
    ),
}

_GEN = (
    f"quickcheck-dynamic 4.0.1 generateActionsWithOptions defaultOptions (= arbitrary :: "
    f"Gen (Actions Model)) over storage-test's instance StateModel Model ({SM_TEST}:288-423)"
)


@dataclass(frozen=True, slots=True)
class Batch:
    """One batch of traces: which mode, which seeds, where the files go."""

    name: str
    kind: str
    seed0: int
    count: int
    sizes: int
    directory: str
    generator: str
    property: str

    @property
    def out_dir(self) -> Path:
        return VECTORS / self.directory


BATCHES: tuple[Batch, ...] = (
    Batch(
        name="state_machine",
        kind="state-machine",
        seed0=545_300_000,
        count=200,
        sizes=100,
        directory="ledgerdb-v2",
        generator=_GEN,
        property=f"prop_sequential 1 inMemV2TestArguments noFilePath simulatedFS ({SM_TEST}:94-126)",
    ),
    Batch(
        name="negative",
        kind="negative",
        seed0=545_310_000,
        count=100,
        sizes=100,
        directory="ledgerdb-v2",
        generator=(
            f"{_GEN}, through storage-traces XModel (infra/ledger-oracle/storage-traces/app/"
            "LedgerDBV2.hs): every method is Haskell's, except validFailingAction holds for "
            "ValidateAndCommit, so the commands arbitraryAction makes with a rollback past the "
            f"limit ({SM_TEST}:326-330) run as negative actions instead of being dropped"
        ),
        property=(
            f"prop_sequential's runner ({SM_TEST}:101-126: initChainDB, initialEnvironment, "
            "checkNoLeakedHandles) over XModel: Haskell's postcondition and "
            f"postconditionOnFailure ({SM_TEST}:673-700)"
        ),
    ),
    Batch(
        name="forks",
        kind="forks",
        seed0=545_320_000,
        count=100,
        sizes=100,
        directory="ledgerdb-v2",
        generator=(
            "as negative, and in half of the ValidateAndCommit commands with blocks the first "
            "block is a fork: fork number 1-3 by modifyFork's rule (Test/Util/TestBlock.hs:"
            f"888-892), producing the token of its own point as genBlock does ({TB_TEST}:"
            "321-340), the rest genBlocks from it"
        ),
        property="as negative",
    ),
    Batch(
        name="invalid",
        kind="invalid",
        seed0=545_330_000,
        count=100,
        sizes=100,
        directory="ledgerdb-v2-invalid",
        generator=(
            "as forks, and half of the ValidateAndCommit commands get one more block, genBlock "
            "of the last block (or of the tip after the rollback), fork number 7 and marked "
            "Invalid (Test/Util/TestBlock.hs:584-585 rejects it); such a command is negative: "
            "Haskell's model keeps its state on a ledger error (modelUpdateLedger, "
            f"{SM_TEST}:264-266)"
        ),
        property=(
            "as negative; a command with an Invalid block must be refused (perform's error on "
            f"ValidateLedgerError, {SM_TEST}:647, is the response)"
        ),
    ),
)

#: The trace form, repeated in every meta (README.md, "Storage-model traces").
JSON_FORM = {
    "point": (
        '"origin" or {"slot", "hash"}: hash is the TestHash path (unTestHash), newest first, '
        "Word64 fork numbers"
    ),
    "block": (
        '{"slot", "hash", "valid": tbValid == Valid, "tx": {"consumed": point, "produced": '
        "point}}: the storage-test TestBlock (TestBlockWith Tx); tx is its single transaction "
        "(Token = Point TestBlock, TValue = ())"
    ),
    "line": (
        'one command per line, in order: {"cmd", the command\'s arguments, "resp" when the '
        'command answers, "polarity": "+" or "-" (quickcheck-dynamic negative action), '
        '"post": the postcondition (postconditionOnFailure for "-"), "precondition": '
        'computePrecondition, "handles": {"ledgerdb": getNumLedgerTablesHandles, "traced": '
        'TraceLedgerTablesHandleCreate - Close} after the command, "fs" after commands that '
        "touch the file system}"
    ),
    "fs": (
        '{"<path>": size}: every file of the simulated file system (fs-sim MockFS) after '
        "Init, DropAndRestore, ForceTakeSnapshot, TruncateSnapshots and WipeLedgerDB"
    ),
    "keys": "every object's keys are sorted (aeson, ordered-keymap); one object per line",
}

COMMANDS = {
    "Init": '{"secParam": k, "salt"}: Init (SecurityParam k) salt (the salt is the LSM salt, '
    "unused by the in-memory backend)",
    "ValidateAndCommit": '{"rollback": n, "blocks": [block], "resp": "ok" | "exceeded" | '
    '"invalid", "error": perform\'s error message (invalid only)}; "haskell_model_unchanged": '
    "Haskell's nextState on a refused Invalid command equals the model (invalid only)",
    "GetState": '{"resp": {"imm": point, "vol": point}}: the immutable and volatile tips',
    "DropAndRestore": '{"n", "salt"}: drop n blocks of the mocked ChainDB, close and reopen',
    "OpenAndCloseForker": "{}: withTipForker that does nothing",
    "ForceTakeSnapshot": "{}: takeSnapshotNOW TakeAtImmutableTip Nothing",
    "TruncateSnapshots": "{}",
    "WipeLedgerDB": "{}: destroySnapshots",
}


@dataclass(frozen=True, slots=True)
class Trace:
    """One case of a batch: the header Haskell printed and the command lines."""

    header: dict[str, Any]
    data: bytes

    @property
    def lines(self) -> list[dict[str, Any]]:
        return [json.loads(x) for x in self.data.decode().splitlines()]


def split(data: bytes) -> list[Trace]:
    """The exporter's output: a header line (``"case"``) and its ``steps`` command lines, per case."""
    raw = data.splitlines(keepends=True)
    out: list[Trace] = []
    i = 0
    while i < len(raw):
        header = json.loads(raw[i])
        n = header["steps"]
        out.append(Trace(header, b"".join(raw[i + 1 : i + 1 + n])))
        i += 1 + n
    return out


def file_name(batch: Batch, case: int) -> str:
    return f"{batch.name}-{case:04d}.jsonl"


def batch_files(batch: Batch) -> list[Path]:
    """The trace files of ``batch`` on disk, in case order."""
    return sorted(batch.out_dir.glob(f"{batch.name}-*.jsonl"))


def meta_path(batch: Batch) -> Path:
    return batch.out_dir / f"{batch.name}.meta.json"


# --------------------------------------------------------------------------
# Self-consistency and coverage (also recomputed by the loader test)
# --------------------------------------------------------------------------


def point_of(block: dict[str, Any]) -> dict[str, Any]:
    return {"slot": block["slot"], "hash": block["hash"]}


_POINT_RE = re.compile(
    r" on point Point (?:Origin|\(At \(Block \{blockPointSlot = SlotNo (\d+), "
    r"blockPointHash = \(testHashFromList \[([0-9,]*)\]\)\}\)\))$"
)


def parse_base_point(error: str) -> Any:
    """The ``annLedgerBaseRef`` in perform's error message (``Show (Point TestBlock)``).

    ``testHashFromList`` lists the path oldest first; the result is a
    trace point (newest first).
    """
    m = _POINT_RE.search(error)
    if m is None:
        raise ValueError(error)
    if m.group(1) is None:
        return "origin"
    return {"slot": int(m.group(1)), "hash": [int(x) for x in m.group(2).split(",")][::-1]}


def _intact(fs: dict[str, int]) -> bool:
    return any(p.endswith("/state") and size > 0 for p, size in fs.items())


def _snapshots(fs: dict[str, int]) -> set[str]:
    return {p.split("/")[0] for p in fs}


def trace_coverage(lines: list[dict[str, Any]]) -> Counter[str]:
    """Classify the commands of one trace by the LedgerDB branch they take.

    A small tracker follows the chain the trace implies (the blocks, the
    rollbacks, ``immutable = max(immutable, k blocks back)``) only to
    classify commands; every ``GetState`` checks it against Haskell's answer
    (``tracker_mismatch`` must stay 0). It is not a model of the LedgerDB.
    """
    c: Counter[str] = Counter()
    k = 0
    chain: list[dict[str, Any]] = []
    imm = 0  # blocks of `chain` at or before the immutable tip
    fs: dict[str, int] = {}
    seen: set[tuple[int, tuple[int, ...]]] = set()  # points on the chain since the last open

    def at(i: int) -> Any:
        return "origin" if i == 0 else point_of(chain[i - 1])

    for ln in lines:
        cmd = ln["cmd"]
        c[f"cmd_{cmd}"] += 1
        vol = len(chain) - imm
        if cmd == "Init":
            k = ln["secParam"]
            c[f"k_{k}"] += 1
            seen = {(b["slot"], tuple(b["hash"])) for b in chain[imm:]}
        elif cmd == "ValidateAndCommit":
            n, blocks, resp = ln["rollback"], ln["blocks"], ln["resp"]
            c[f"vac_{resp}"] += 1
            invalid = [b for b in blocks if not b["valid"]]
            if resp == "exceeded":
                c["exceeded_beyond_k" if n > k else "exceeded_past_immutable_tip"] += 1
                c["exceeded_with_invalid_block"] += bool(invalid)
                c["exceeded_beyond_chain"] += n > len(chain)
            elif resp == "invalid":
                c["invalid_only_block" if len(blocks) == 1 else "invalid_after_valid_blocks"] += 1
                c["invalid_with_rollback"] += n > 0
                # validate's validBlockPoints (Forker.hs:321, 362-366): the blocks
                # before the Invalid one join prevApplied, so a later push of
                # them is a ReapplyRef (Forker.hs:345-356).
                prefix = blocks[: blocks.index(invalid[0])]
                seen |= {(b["slot"], tuple(b["hash"])) for b in prefix}
            elif not blocks:
                c["vac_no_blocks"] += 1
            else:
                if n == 0:
                    c["rollback_zero"] += 1
                elif n < vol:
                    c["rollback_inside_volatile"] += 1
                else:
                    c["rollback_to_immutable_tip"] += 1
                c["rollback_k"] += n == k
                old = chain[len(chain) - n :]
                if n and old[0]["hash"] != blocks[0]["hash"]:
                    c["switch_to_other_blocks"] += 1
                elif n:
                    c["switch_to_same_blocks"] += 1
                c["blocks_seen_before"] += sum(
                    (b["slot"], tuple(b["hash"])) in seen for b in blocks
                )
                c["blocks_new"] += sum((b["slot"], tuple(b["hash"])) not in seen for b in blocks)
                chain = chain[: len(chain) - n] + blocks
                seen |= {(b["slot"], tuple(b["hash"])) for b in blocks}
                new_imm = max(imm, len(chain) - k)
                c["immutable_tip_advances"] += new_imm > imm
                imm = new_imm
        elif cmd == "GetState":
            if ln["resp"] != {"imm": at(imm), "vol": at(len(chain))}:
                c["tracker_mismatch"] += 1
            c["get_state_imm_origin" if imm == 0 else "get_state_imm_block"] += 1
        elif cmd == "DropAndRestore":
            n = ln["n"]
            if n == 0:
                c["dar_zero"] += 1
            elif n < vol:
                c["dar_inside_volatile"] += 1
            else:
                c["dar_to_immutable_tip"] += 1
            c[
                "dar_with_intact_snapshot"
                if _intact(fs)
                else ("dar_with_truncated_snapshot_only" if fs else "dar_without_snapshot")
            ] += 1
            chain = chain[: len(chain) - n]
            seen = {(b["slot"], tuple(b["hash"])) for b in chain[imm:]}
        elif cmd == "ForceTakeSnapshot":
            new = _snapshots(ln["fs"]) - _snapshots(fs)
            if new:
                c["snapshot_written"] += 1
            else:
                c["snapshot_none_at_origin" if imm == 0 else "snapshot_already_there"] += 1
        elif cmd == "TruncateSnapshots":
            c["truncate_with_snapshots" if fs else "truncate_without_snapshots"] += 1
        elif cmd == "WipeLedgerDB":
            c["wipe_with_snapshots" if fs else "wipe_without_snapshots"] += 1
        if "fs" in ln:
            fs = ln["fs"]
        c["max_handles"] = max(c["max_handles"], ln["handles"]["ledgerdb"])
        c["max_chain"] = max(c["max_chain"], len(chain))
    return c


def coverage(traces: list[list[dict[str, Any]]]) -> dict[str, Any]:
    """The coverage summary of a batch (the meta's ``coverage``)."""
    total: Counter[str] = Counter()
    for lines in traces:
        c = trace_coverage(lines)
        for key, v in c.items():
            if key.startswith("max_"):
                total[key] = max(total[key], v)
            else:
                total[key] += v
        total["steps"] += len(lines)
        total["negative_actions"] += sum(ln["polarity"] == "-" for ln in lines)
    total["traces"] = len(traces)
    total.setdefault("tracker_mismatch", 0)
    return dict(sorted(total.items()))


# --------------------------------------------------------------------------
# Meta
# --------------------------------------------------------------------------


def meta_for(
    batch: Batch,
    traces: list[Trace],
    iid: str,
    version: dict[str, Any],
    image: str,
) -> dict[str, Any]:
    """The ``.meta.json`` of one batch: Haskell's per-case verdicts and every file's SHA-256."""
    files = [
        {
            "file": file_name(batch, t.header["case"]),
            "sha256": hashlib.sha256(t.data).hexdigest(),
            **{k: t.header[k] for k in sorted(t.header)},
        }
        for t in traces
        if t.header["steps"] > 0
    ]
    return {
        "exporter": {
            "image": image,
            "image_id": iid,
            "dockerfile": "infra/ledger-oracle/Dockerfile (--target storage-traces)",
            "compiler": version["compiler"],
            "packages": version["packages"],
            "freeze": (
                "infra/ledger-oracle/cabal.project.freeze (cardano-node 11.2.4); quickcheck-"
                "dynamic, which the freeze does not pin, ==4.0.1 in storage-traces.project"
            ),
            "command": [
                "ledgerdb-v2",
                batch.kind,
                str(batch.seed0),
                str(batch.count),
                str(batch.sizes),
            ],
        },
        "haskell": {
            "target": "cardano-node 11.2.4",
            "package": "ouroboros-consensus-5.5.0.0",
            "ouroboros_consensus_commit": CONSENSUS_COMMIT,
            "backend": (
                "in-memory V2 (LedgerDbBackendArgsV2 (SomeBackendArgs V2.InMemory.InMemArgs), "
                f"inMemV2TestArguments, {SM_TEST}:197-206) on fs-sim's simulated file system; "
                "the LSM backend (lsm-tree, blockio, liburing) is linked because the module "
                "imports it, and never run"
            ),
            "generator": batch.generator,
            "property": batch.property,
            "perform": f"{SM_TEST}:601-662",
            "test_modules": {SM_TEST: SM_TEST_SHA256, TB_TEST: TB_TEST_SHA256},
            "library_modules": LIBRARY_MODULES,
        },
        "generation": {
            "seed0": batch.seed0,
            "count": batch.count,
            "sizes": batch.sizes,
            "rule": (
                "case i: seed = seed0 + i, size = i mod sizes, actions = unGen gen (mkQCGen "
                "seed) size; the property runs with quickCheckWithResult (replay (mkQCGen seed, "
                f"size), maxSuccess 1); file {batch.name}-<i>.jsonl; cases with no command "
                "have no file"
            ),
        },
        "cases": batch.count,
        "empty_cases": [t.header["case"] for t in traces if t.header["steps"] == 0],
        "files": files,
        "bytes": sum(len(t.data) for t in traces),
        "coverage": coverage([t.lines for t in traces]),
        "json_form": JSON_FORM,
        "commands": COMMANDS,
        "replay": (
            "consumer PR #209 (module 6.3) replays the ledgerdb-v2/ traces against vibe's V2 "
            "LedgerDB; ledgerdb-v2-invalid/ needs the replayer to read valid/invalid; these "
            "files are Haskell's answers only"
        ),
        "regenerate": "python -m vibe.tools.oracle.storage_traces",
    }


def dump(meta: dict[str, Any]) -> str:
    return json.dumps(meta, indent=2, sort_keys=True) + "\n"
