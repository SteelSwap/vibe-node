"""The LedgerDB V2 state-machine traces exported from Haskell load and are self-consistent.

Plan module 0.10b, pass 2, exports Haskell's own LedgerDB V2 state machine
(ouroboros-consensus 5.5.0.0 storage-test
``Test.Ouroboros.Storage.LedgerDB.StateMachine``, in-memory backend) as
command/response traces (``vibe.tools.oracle.ledgerdb_v2_traces``;
``infra/ledger-oracle/README.md``, "Storage-model traces"):
``tests/conformance/vectors/storage/ledgerdb-v2/`` and
``ledgerdb-v2-invalid/``.

These tests need no Docker and run in the default selection. They check
that the files are what their batch metas say (seeds, hashes, counts,
coverage, the pinned exporter image), that every command line has the
documented form, that Haskell's property and postconditions held on every
case, and that Haskell's answers are consistent with the commands (each
``GetState`` agrees with the chain the trace implies; refused commands
change nothing). They do not run vibe's code: the replay against vibe's V2
LedgerDB belongs to the consumer, PR #209 (module 6.3).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from vibe.tools.oracle.ledgerdb_v2_traces import (
    BATCHES,
    LIBRARY_MODULES,
    SM_TEST,
    SM_TEST_SHA256,
    TB_TEST,
    TB_TEST_SHA256,
    Batch,
    Trace,
    batch_files,
    coverage,
    meta_for,
    meta_path,
    parse_base_point,
    point_of,
)
from vibe.tools.oracle.storage_traces import DEFAULT_IMAGE, PINNED_IMAGES, is_pinned

ROOT = Path(__file__).resolve().parents[3]
CONSENSUS = ROOT / "vendor" / "ouroboros-consensus"
IDS = [b.name for b in BATCHES]
COMMANDS = {
    "Init": {"secParam", "salt"},
    "ValidateAndCommit": {"rollback", "blocks", "resp"},
    "GetState": {"resp"},
    "DropAndRestore": {"n", "salt"},
    "OpenAndCloseForker": set(),
    "ForceTakeSnapshot": set(),
    "TruncateSnapshots": set(),
    "WipeLedgerDB": set(),
}
FS_COMMANDS = {"Init", "DropAndRestore", "ForceTakeSnapshot", "TruncateSnapshots", "WipeLedgerDB"}
COMMON = {"cmd", "polarity", "post", "precondition", "handles"}


def _meta(batch: Batch) -> dict[str, Any]:
    return json.loads(meta_path(batch).read_text())


def _traces(batch: Batch) -> list[Trace]:
    """Rebuild the exporter's per-case output from the meta (headers) and the files."""
    meta = _meta(batch)
    by_case = {f["case"]: f for f in meta["files"]}
    out = []
    for case in range(meta["cases"]):
        f = by_case.get(case)
        if f is None:
            assert case in meta["empty_cases"]
            header = {"case": case, "steps": 0}
            out.append(Trace(header, b""))
            continue
        out.append(Trace(f, (batch.out_dir / f["file"]).read_bytes()))
    return out


# --------------------------------------------------------------------------
# Files and metas
# --------------------------------------------------------------------------


@pytest.mark.parametrize("batch", BATCHES, ids=IDS)
def test_meta_describes_the_files(batch: Batch) -> None:
    meta = _meta(batch)
    files = batch_files(batch)
    assert [f.name for f in files] == [x["file"] for x in meta["files"]]
    assert len(meta["files"]) + len(meta["empty_cases"]) == batch.count == meta["cases"]
    cases = sorted([x["case"] for x in meta["files"]] + meta["empty_cases"])
    assert cases == list(range(batch.count))
    for x in meta["files"]:
        data = (batch.out_dir / x["file"]).read_bytes()
        assert x["sha256"] == hashlib.sha256(data).hexdigest()
        assert x["seed"] == batch.seed0 + x["case"] and x["size"] == x["case"] % batch.sizes
        assert data.endswith(b"\n") and data.count(b"\n") == x["steps"] > 0
    assert is_pinned(meta["exporter"]["image_id"]), "exported by a pinned storage-traces build"
    version = {"compiler": meta["exporter"]["compiler"], "packages": meta["exporter"]["packages"]}
    traces = [
        Trace({k: v for k, v in t.header.items() if k not in {"file", "sha256"}}, t.data)
        for t in _traces(batch)
    ]
    # The whole meta is a function of the files, the batch and the exporter
    # (empty cases only contribute their index).
    rebuilt = meta_for(batch, traces, meta["exporter"]["image_id"], version, DEFAULT_IMAGE)
    assert rebuilt == meta
    pk = meta["exporter"]["packages"]
    assert meta["exporter"]["compiler"] == "ghc 9.6.7"
    assert pk["ouroboros-consensus"] == "5.5.0.0" and pk["quickcheck-dynamic"] == "4.0.1"
    assert pk["fs-sim"] == "0.5.0.1" and pk["QuickCheck"] == "2.18.0.0"


@pytest.mark.parametrize("batch", BATCHES, ids=IDS)
def test_one_compact_sorted_object_per_line(batch: Batch) -> None:
    for f in batch_files(batch):
        for line in f.read_text().splitlines():
            assert json.dumps(json.loads(line), separators=(",", ":"), sort_keys=True) == line


def test_vendored_haskell_sources_match_the_exported_build() -> None:
    """The exporter compiled the 5.5.0.0 tarball's modules; vendor/ at the pin has the same bytes."""
    want = {SM_TEST: SM_TEST_SHA256, TB_TEST: TB_TEST_SHA256, **LIBRARY_MODULES}
    for rel, sha in want.items():
        path = CONSENSUS / rel
        assert path.exists(), (
            f"{path} missing: git submodule update --init vendor/ouroboros-consensus"
        )
        assert hashlib.sha256(path.read_bytes()).hexdigest() == sha, rel


def test_dockerfile_and_readme_carry_the_same_pins() -> None:
    oracle = ROOT / "infra" / "ledger-oracle"
    dockerfile = (oracle / "Dockerfile").read_text()
    assert f"ARG LDB_SM_TEST_SHA256={SM_TEST_SHA256}\n" in dockerfile
    assert f"ARG LDB_TB_TEST_SHA256={TB_TEST_SHA256}\n" in dockerfile
    for rel, sha in LIBRARY_MODULES.items():
        assert f"'{sha}  {rel.split('/src/', 1)[1]}'" in dockerfile, rel
    assert (
        "constraints: quickcheck-dynamic ==4.0.1\n"
        in (oracle / "storage-traces.project").read_text()
    )
    readme = (oracle / "README.md").read_text()
    for pin in PINNED_IMAGES:
        assert pin.manifest_digest in readme and pin.config_digest in readme
    for b in BATCHES:
        assert f"`{b.name}`" in readme and str(b.seed0) in readme


# --------------------------------------------------------------------------
# The command lines and Haskell's verdicts
# --------------------------------------------------------------------------


def _nat(x: Any) -> int:
    assert isinstance(x, int) and not isinstance(x, bool) and 0 <= x < 2**64, x
    return x


def _point(p: Any) -> None:
    if p == "origin":
        return
    assert isinstance(p, dict) and set(p) == {"slot", "hash"}, p
    _nat(p["slot"])
    assert isinstance(p["hash"], list) and p["hash"], p
    for w in p["hash"]:
        _nat(w)


def _block(b: Any, parent: Any) -> None:
    assert isinstance(b, dict) and set(b) == {"slot", "hash", "valid", "tx"}, b
    _point(point_of(b))
    assert isinstance(b["valid"], bool)
    assert set(b["tx"]) == {"consumed", "produced"}
    # TestBlock.hs:321-340: a block consumes its parent's token and produces
    # its own point's; its hash extends the parent's path by one fork number.
    assert b["tx"]["consumed"] == parent and b["tx"]["produced"] == point_of(b)
    want_prev = [] if parent == "origin" else parent["hash"]
    assert b["hash"][1:] == want_prev
    assert b["slot"] == (1 if parent == "origin" else parent["slot"] + 1)


def _check_line(ln: dict[str, Any], batch: Batch) -> None:
    cmd = ln["cmd"]
    keys = COMMON | COMMANDS[cmd] | ({"fs"} if cmd in FS_COMMANDS else set())
    extra = set(ln) - keys
    assert extra <= {"error", "haskell_model_unchanged"}, (cmd, extra)
    assert ln["post"] is True and ln["precondition"] is True, ln
    assert ln["handles"]["ledgerdb"] == ln["handles"]["traced"], ln
    if cmd == "Init":
        assert (
            1 <= ln["secParam"] <= 6
        )  # Arbitrary SecurityParam (Test/Util/Orphans/Arbitrary.hs:515)
    if "fs" in ln:
        for path, size in ln["fs"].items():
            assert path.split("/")[0].isdigit() and path.split("/")[1] in {
                "meta",
                "state",
                "tables",
            }
            _nat(size)
    if cmd == "GetState":
        assert set(ln["resp"]) == {"imm", "vol"}
        _point(ln["resp"]["imm"])
        _point(ln["resp"]["vol"])
    if cmd == "ValidateAndCommit":
        resp = ln["resp"]
        assert resp in {"ok", "exceeded", "invalid"}
        assert (ln["polarity"] == "-") == (resp != "ok"), ln
        assert ("error" in ln) == (resp == "invalid")
        invalid = [b for b in ln["blocks"] if not b["valid"]]
        if batch.name != "invalid":
            assert not invalid
        # An Invalid block is the last one, fork number 7, and it makes the
        # command negative; Haskell's nextState keeps the model.
        if invalid:
            assert invalid == ln["blocks"][-1:] and invalid[0]["hash"][0] == 7
            assert ln["polarity"] == "-" and resp in {"exceeded", "invalid"}
            assert ln["haskell_model_unchanged"] is True
        else:
            assert "haskell_model_unchanged" not in ln
    else:
        assert ln["polarity"] == "+"


@pytest.mark.parametrize("batch", BATCHES, ids=IDS)
def test_haskell_property_and_postconditions_held(batch: Batch) -> None:
    for t in _traces(batch):
        if t.header["steps"]:
            h = t.header
            assert h["property_holds"] and h["postconditions_held"] and h["handles_balanced"], h


@pytest.mark.parametrize("batch", BATCHES, ids=IDS)
def test_trace_lines(batch: Batch) -> None:
    for t in _traces(batch):
        lines = t.lines
        if not lines:
            continue
        assert lines[0]["cmd"] == "Init" and all(x["cmd"] != "Init" for x in lines[1:])
        chain: list[Any] = []
        for ln in lines:
            assert ln["cmd"] in COMMANDS, ln
            _check_line(ln, batch)
            if ln["cmd"] == "ValidateAndCommit":
                n = ln["rollback"]
                # The tip after Haskell's modelRollback n (StateMachine.hs:333-339).
                tip = point_of(chain[len(chain) - n - 1]) if len(chain) > n else "origin"
                parent = tip
                for b in ln["blocks"]:
                    _block(b, parent)
                    parent = point_of(b)
                if ln["resp"] == "invalid":
                    # perform's message names annLedgerBaseRef: the block
                    # before the Invalid one (Forker.hs:543-545).
                    blocks = ln["blocks"]
                    base = point_of(blocks[-2]) if len(blocks) > 1 else tip
                    assert ln["error"].startswith(
                        "Unexpected ledger errorExtValidationErrorLedger InvalidBlock"
                    )
                    assert parse_base_point(ln["error"]) == base
                if ln["resp"] == "ok":
                    chain = chain[: len(chain) - n] + ln["blocks"]
            elif ln["cmd"] == "DropAndRestore":
                chain = chain[: len(chain) - ln["n"]]


def _dirs(fs: dict[str, int]) -> set[str]:
    return {p.split("/")[0] for p in fs}


@pytest.mark.parametrize("batch", BATCHES, ids=IDS)
def test_responses_follow_from_the_trace(batch: Batch) -> None:
    """The traces are lossless enough to replay: each response follows from the lines before it.

    Haskell's answers are not recomputed from a model; this checks that a
    replayer holding only the trace (the chain it implies, k, the
    immutable tip and the file listing) can tell what Haskell answered:

    * ``ValidateAndCommit`` with blocks is ``exceeded`` exactly when the
      rollback is longer than the volatile part (V2's ``rollbackN`` against
      ``maxRollback`` of the LedgerSeq, V2.hs:656-665, LedgerSeq.hs:352-358),
      otherwise ``invalid`` when it has an Invalid block and ``ok`` when not;
      without blocks perform answers ``ok`` without validating
      (StateMachine.hs:624-626);
    * ``GetState`` is the immutable and the volatile tip of that chain;
    * ``ForceTakeSnapshot`` (``takeSnapshotNOW TakeAtImmutableTip``) adds
      the snapshot named after the immutable tip's slot unless it is there
      already, none at origin, and removes none;
    * ``TruncateSnapshots`` empties every snapshot's ``state`` file and
      keeps the rest (V2.hs:257-261); ``WipeLedgerDB`` leaves no file.
    """
    for t in _traces(batch):
        chain: list[Any] = []
        imm, k = 0, 0
        fs: dict[str, int] = {}
        for i, ln in enumerate(t.lines, 1):
            where = (t.header["case"], i)
            cmd = ln["cmd"]
            if cmd == "Init":
                k = ln["secParam"]
            elif cmd == "ValidateAndCommit":
                n, blocks, resp = ln["rollback"], ln["blocks"], ln["resp"]
                if not blocks:
                    assert resp == "ok", where
                elif n > len(chain) - imm:
                    assert resp == "exceeded", where
                elif any(not b["valid"] for b in blocks):
                    assert resp == "invalid", where
                else:
                    assert resp == "ok", where
                    chain = chain[: len(chain) - n] + blocks
                    imm = max(imm, len(chain) - k)
            elif cmd == "GetState":
                want = {
                    "imm": "origin" if imm == 0 else point_of(chain[imm - 1]),
                    "vol": "origin" if not chain else point_of(chain[-1]),
                }
                assert ln["resp"] == want, where
            elif cmd == "DropAndRestore":
                assert ln["n"] <= len(chain) - imm, where
                chain = chain[: len(chain) - ln["n"]]
            elif cmd == "ForceTakeSnapshot":
                added = _dirs(ln["fs"]) - _dirs(fs)
                if imm == 0:
                    assert not added, where
                else:
                    name = str(chain[imm - 1]["slot"])
                    assert added == (set() if name in _dirs(fs) else {name}), where
                assert _dirs(fs) <= _dirs(ln["fs"]), where
            elif cmd == "TruncateSnapshots":
                want_fs = {p: 0 if p.endswith("/state") else s for p, s in fs.items()}
                assert ln["fs"] == want_fs, where
            elif cmd == "WipeLedgerDB":
                assert ln["fs"] == {}, where
            if "fs" in ln:
                fs = ln["fs"]


# --------------------------------------------------------------------------
# Coverage: the meta's summary is recomputed, and the branches are there
# --------------------------------------------------------------------------


def _tblock(path: list[int], valid: bool = True) -> dict[str, Any]:
    parent = "origin" if len(path) == 1 else {"slot": len(path) - 1, "hash": path[1:]}
    me = {"slot": len(path), "hash": path}
    return {
        "slot": len(path),
        "hash": path,
        "valid": valid,
        "tx": {"consumed": parent, "produced": me},
    }


def test_coverage_counts_the_valid_prefix_of_a_refused_command_as_applied() -> None:
    """Haskell's validate adds the blocks before an Invalid one to prevApplied.

    validBlockPoints (Forker.hs:321, 362-366) keeps them, so the next command
    that pushes them reapplies them (``ReapplyRef``, Forker.hs:345-356): the
    tracker must count them as seen before.
    """
    h = {"handles": {"ledgerdb": 1, "traced": 1}, "polarity": "+"}
    b1 = _tblock([0])
    lines = [
        {"cmd": "Init", "secParam": 6, **h},
        {
            "cmd": "ValidateAndCommit",
            "rollback": 0,
            "blocks": [b1, _tblock([7, 0], valid=False)],
            "resp": "invalid",
            **h,
            "polarity": "-",
        },
        {"cmd": "ValidateAndCommit", "rollback": 0, "blocks": [b1], "resp": "ok", **h},
    ]
    c = coverage([lines])
    assert c["blocks_seen_before"] == 1 and c.get("blocks_new", 0) == 0


@pytest.mark.parametrize("batch", BATCHES, ids=IDS)
def test_coverage_matches_meta(batch: Batch) -> None:
    assert _meta(batch)["coverage"] == coverage([t.lines for t in _traces(batch)])


def test_branches_are_covered() -> None:
    cov = {b.name: _meta(b)["coverage"] for b in BATCHES}
    for name, c in cov.items():
        assert c["tracker_mismatch"] == 0, name
    sm = cov["state_machine"]
    # Haskell's own runs: every command, rollbacks of 0, inside the volatile
    # part, to the immutable tip and of exactly k, the immutable tip moving,
    # reopening with an intact, a truncated or no snapshot, snapshots written
    # or not (at origin, already there), each k of Arbitrary SecurityParam.
    for key in (
        *(f"cmd_{c}" for c in COMMANDS),
        "vac_no_blocks",
        "rollback_zero",
        "rollback_inside_volatile",
        "rollback_to_immutable_tip",
        "rollback_k",
        "switch_to_same_blocks",
        "blocks_seen_before",
        "immutable_tip_advances",
        "dar_zero",
        "dar_inside_volatile",
        "dar_to_immutable_tip",
        "dar_with_intact_snapshot",
        "dar_with_truncated_snapshot_only",
        "dar_without_snapshot",
        "snapshot_written",
        "snapshot_none_at_origin",
        "snapshot_already_there",
        "truncate_with_snapshots",
        "truncate_without_snapshots",
        "wipe_with_snapshots",
        "wipe_without_snapshots",
        "get_state_imm_origin",
        "get_state_imm_block",
        *(f"k_{k}" for k in range(1, 7)),
    ):
        assert sm.get(key, 0) > 0, key
    # What Haskell's own runs never do (the reason for the supplementary
    # batches): ValidateExceededRollBack (its precondition drops those
    # commands) and a switch to different blocks (genBlocks: fork 0 only).
    assert "vac_exceeded" not in sm and "switch_to_other_blocks" not in sm
    assert sm["negative_actions"] == 0
    for name in ("negative", "forks", "invalid"):
        c = cov[name]
        for key in ("exceeded_beyond_k", "exceeded_past_immutable_tip", "exceeded_beyond_chain"):
            assert c[key] > 0, (name, key)
    assert cov["forks"]["switch_to_other_blocks"] > 0
    inv = cov["invalid"]
    for key in (
        "vac_invalid",
        "invalid_only_block",
        "invalid_after_valid_blocks",
        "invalid_with_rollback",
        "exceeded_with_invalid_block",
    ):
        assert inv[key] > 0, key
    total = sum(_meta(b)["bytes"] for b in BATCHES)
    assert total < 6_000_000, total
