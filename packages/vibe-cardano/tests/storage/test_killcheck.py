"""The devnet kill-cycle checker (``vibe.tools.devnet.killcheck``) on real data.

Invariant under check (``--mode process-kill``): every adopted block survives
a process kill; data written before chain selection stays in the page cache.
NOT the power-loss invariant.

The database comes from the SIGKILL child of ``test_chaindb_sigkill.py``
(real preview Conway blocks through ``ChainDB.add_block``), started with
``VIBE_TRACE_ADD_BLOCK=1`` so that its stderr carries the adoption trace the
node logs; the checker reads that trace as the harness does. Then:

* a child killed part-way, and the one after it that resumes to the end of
  the chain, both pass, and every block the child reported adopted is in the
  trace;
* a copy with the VolatileDB file cut in half fails, naming blocks of the
  selected chain;
* a block adopted before a restart and lost fails, even when the replay has
  to restart its chain (it is not excused as a fork block); a block a fork
  switch cut off is excused only below the ImmutableDB tip slot;
* a run whose last trace line was lost (killed after ``put_block``, before
  the line) is joined to the next run through the copy's VolatileDB parent
  links, and passes;
* an empty trace fails: nothing would have been checked;
* (m7.2.6c) the copy opens as the node's restart after a kill: the
  VolatileDB with ``ValidateAll`` (a flipped KES-signature byte truncates
  the file at its block), the ImmutableDB with the Byron genesis's chunk
  size, and both with its Byron codec and ``BlockConfig`` (Haskell's preprod
  Byron chunks); a run joined through untraced blocks that are in the
  ImmutableDB only (Haskell's preview chunks) is not left unlinked;
* the checker never writes to its input: a read-only tree, unchanged (names,
  sizes, modes, mtimes and SHA-256) after the check.

``--mode power-loss`` (m7.0.14) on the same data: a killed database passes; a
VolatileDB file whose tail a power cut took passes with the lost blocks
counted (``lost_adopted``), not failed; a clean-shutdown marker that
survived the cut fails; a copy the storage code cannot open fails; no trace
is fine, no database fails; the input is never written.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from vibe.cardano.storage.immutable_db.types import ValidationPolicy
from vibe.cardano.storage.volatile_db.types import BlockValidationPolicy
from vibe.tools.devnet import killcheck
from vibe.tools.devnet.killcheck import StorageParams, check_power_loss, check_process_kill
from vibe.tools.devnet.killcycle import GENESIS_PREV, read_events, replay

from .test_chaindb_sigkill import (
    CHILD,
    EPOCH_LENGTH,
    K,
    _hash,
    _seed_immutable,
    decode_cardano_disk_block,
    fixture_chain,
)

#: Preview's slotsPerKESPeriod (the child's SLOTS_PER_KES_PERIOD).
SLOTS_PER_KES_PERIOD = 129_600
#: The child's ImmutableDB starts at chunk 30380 (IMM_FIRST_CHUNK) without
#: the chunks before it: starting it at chunk 0 would mean 30,380 empty chunk
#: triples per fixture DB (preview slots near 131 million, 10·k = 4320-slot
#: chunks). ValidateAllChunks, the checker's default (as after a kill), reads
#: that as a missing chunk 0, so these tests open with ValidateMostRecentChunk;
#: test_validate_all_chunks_on_a_database_from_chunk_0 covers the default.
PARAMS = StorageParams(
    EPOCH_LENGTH,
    SLOTS_PER_KES_PERIOD,
    K,
    imm_validation_policy=ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK,
)
#: The first child is killed after it reported this many blocks.
KILL_AFTER = 120


def _slot_of(raw: bytes) -> int:
    return decode_cardano_disk_block(raw).get_header().slot


def _run_child(base: Path, chain_file: Path, err: Path, kill_after: int | None) -> list[str]:
    """Run the child until it is done, or SIGKILL it after ``kill_after`` reports.

    Returns the hashes (hex) it reported as added.
    """
    env = {**os.environ, "VIBE_TRACE_ADD_BLOCK": "1"}
    with err.open("ab") as fh:
        proc = subprocess.Popen(
            [sys.executable, str(CHILD), str(base), str(chain_file), str(K), "run"],
            stdout=subprocess.PIPE,
            stderr=fh,
            env=env,
        )
        assert proc.stdout is not None
        reported: list[str] = []
        for raw in proc.stdout:
            line = raw.decode().strip()
            if len(line) == 64:
                reported.append(line)
                if kill_after is not None and len(reported) >= kill_after:
                    proc.kill()
                    break
        proc.stdout.close()
        rc = proc.wait(timeout=120)
    assert rc == (-9 if kill_after is not None else 0), err.read_text()[-2000:]
    return reported


@pytest.fixture(scope="module")
def killed_db(tmp_path_factory: pytest.TempPathFactory) -> dict:
    """A database after one SIGKILLed child, and a copy after the resumed child."""
    tmp = tmp_path_factory.mktemp("killcheck")
    chain = fixture_chain()
    chain_file = tmp / "chain.bin"
    chain_file.write_bytes(b"".join(len(r).to_bytes(4, "big") + r for r in chain))
    base = tmp / "db"
    _seed_immutable(base, chain[0])
    err = tmp / "child.err"
    first = _run_child(base, chain_file, err, KILL_AFTER)
    killed = tmp / "killed"
    shutil.copytree(base, killed)
    shutil.copy(err, tmp / "killed.err")
    second = _run_child(base, chain_file, err, None)
    _seed_immutable(tmp / "seed-only", chain[0])
    return {
        "seed_only": tmp / "seed-only",
        "chain_first_slot": _slot_of(chain[0]),
        "chain": chain,
        "killed": killed,
        "killed_events": tmp / "killed.err",
        "first": first,
        "done": base,
        "done_events": err,
        "reported": first + second,
    }


def test_killed_database_passes(killed_db: dict) -> None:
    result = check_process_kill(killed_db["killed"], killed_db["killed_events"], PARAMS)
    assert result["verdict"] == "pass", result["problems"]
    trace = replay(read_events(killed_db["killed_events"]))
    assert set(killed_db["first"]) <= set(trace.adopted)
    assert result["counts"]["missing"] == 0
    assert result["counts"]["volatile"] + result["counts"]["immutable"] == len(trace.adopted)
    assert result["trace"]["adopted"] >= KILL_AFTER
    # The kill can land after the in-flight block's put_block and before its
    # trace line: then the restored tip is that block, one past the trace.
    assert result["restored_behind_trace_tip_by"] in (0, -1)


def test_resumed_database_passes_over_both_runs(killed_db: dict) -> None:
    result = check_process_kill(killed_db["done"], killed_db["done_events"], PARAMS)
    assert result["verdict"] == "pass", result["problems"]
    chain = killed_db["chain"]
    # The second run's first block follows the restored tip, which is the
    # trace's tip, or the one untraced block after it (see above): then the
    # rebuilt chain restarts once.
    assert result["trace"]["resets"] in (0, 1)
    # ... and the replay joins the runs (through the VolatileDB's parent link
    # of the untraced block when there is one): nothing is left unlinked.
    assert result["trace"]["unlinked"] == 0
    # chain[0] was seeded immutable; the one untraced block, if any, came back
    # with the restored chain and was never traced.
    assert result["trace"]["adopted"] in (len(chain) - 1, len(chain) - 2)
    assert result["trace"]["tip"]["hash"] == _hash(chain[-1]).hex()
    assert set(killed_db["reported"]) <= set(replay(read_events(killed_db["done_events"])).adopted)


def test_lost_blocks_fail_with_detail(killed_db: dict, tmp_path: Path) -> None:
    bad = tmp_path / "bad"
    shutil.copytree(killed_db["done"], bad)
    blocks = max((bad / "volatile").glob("blocks-*.dat"), key=lambda p: p.stat().st_size)
    with blocks.open("r+b") as fh:
        fh.truncate(blocks.stat().st_size // 2)
    result = check_process_kill(bad, killed_db["done_events"], PARAMS)
    assert result["verdict"] == "fail"
    assert result["counts"]["missing"] > 0
    assert result["volatile_truncations"], "the torn block is truncated and reported"
    assert result["missing"][0]["why"] == "on the selected chain at the kill"
    assert any("neither volatile/ nor immutable/" in p for p in result["problems"])


def _listing(root: Path) -> list:
    out = []
    for p in sorted(root.rglob("*")):
        st = p.lstat()
        digest = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None
        out.append((str(p.relative_to(root)), st.st_mode, st.st_size, st.st_mtime_ns, digest))
    return out


def test_checker_never_writes_its_input(killed_db: dict, tmp_path: Path) -> None:
    ro = tmp_path / "ro"
    shutil.copytree(killed_db["killed"], ro)
    paths = [ro, *ro.rglob("*")]
    for p in paths:
        mode = p.stat().st_mode
        p.chmod(mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    try:
        before = _listing(ro)
        result = check_process_kill(ro, killed_db["killed_events"], PARAMS)
        assert result["verdict"] == "pass", result["problems"]
        assert _listing(ro) == before
    finally:
        for p in paths:
            p.chmod(p.stat().st_mode | stat.S_IWUSR)


def test_cli(killed_db: dict, capsys: pytest.CaptureFixture[str]) -> None:
    args = [
        "--db",
        str(killed_db["killed"]),
        "--events",
        str(killed_db["killed_events"]),
        "--epoch-length",
        str(EPOCH_LENGTH),
        "--slots-per-kes-period",
        str(SLOTS_PER_KES_PERIOD),
        "--security-param",
        str(K),
    ]
    assert killcheck.main(["--mode", "process-kill", *args]) == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "pass"
    assert killcheck.main(["--mode", "power-loss", *args]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["verdict"] == "pass" and out["mode"] == "power-loss"


# ---- --mode power-loss (m7.0.14) ------------------------------------------


def test_power_loss_passes_a_killed_database(killed_db: dict) -> None:
    result = check_power_loss(killed_db["killed"], killed_db["killed_events"], PARAMS)
    assert result["verdict"] == "pass", result["problems"]
    assert result["lost_adopted"] == 0 and result["census"]["clean_marker"] is False
    assert result["census"]["classes"]["volatile-block"]["files"] >= 1
    assert result["restored_tip"] is not None


def test_power_loss_counts_lost_blocks_without_failing(killed_db: dict, tmp_path: Path) -> None:
    """A power cut that took the tail of the VolatileDB file (LazyFS had not
    written it back): the torn block is truncated on open, the blocks after it
    are lost, and that is counted, not failed.
    """
    cut = tmp_path / "cut"
    shutil.copytree(killed_db["done"], cut)
    blocks = max((cut / "volatile").glob("blocks-*.dat"), key=lambda p: p.stat().st_size)
    with blocks.open("r+b") as fh:
        fh.truncate(blocks.stat().st_size // 2)
    result = check_power_loss(cut, killed_db["done_events"], PARAMS)
    assert result["verdict"] == "pass", result["problems"]
    assert result["lost_adopted"] > 0 and result["lost"]
    assert result["volatile_truncations"], "the torn block is truncated and reported"
    assert result["restored_behind_trace_tip_by"] > 0


def test_power_loss_fails_a_surviving_clean_marker(killed_db: dict, tmp_path: Path) -> None:
    db = tmp_path / "db"
    shutil.copytree(killed_db["killed"], db)
    (db / "clean").write_bytes(b"")
    result = check_power_loss(db, killed_db["killed_events"], PARAMS)
    assert result["verdict"] == "fail"
    assert any("clean-shutdown marker" in p for p in result["problems"])


def test_power_loss_fails_a_copy_that_does_not_open(killed_db: dict, tmp_path: Path) -> None:
    """A database the node's storage code cannot open fails (the restart could not recover)."""
    db = tmp_path / "db"
    shutil.copytree(killed_db["killed"], db)
    shutil.rmtree(db / "volatile")
    (db / "volatile").write_bytes(b"not a directory")
    result = check_power_loss(db, killed_db["killed_events"], PARAMS)
    assert result["verdict"] == "fail"
    assert any("the copy does not open" in p for p in result["problems"]), result["problems"]


def test_power_loss_without_a_trace_or_a_database(killed_db: dict, tmp_path: Path) -> None:
    no_trace = check_power_loss(killed_db["killed"], tmp_path / "absent.log", PARAMS)
    assert no_trace["verdict"] == "pass" and no_trace["trace_events"] == 0
    missing = check_power_loss(tmp_path / "nope", tmp_path / "absent.log", PARAMS)
    assert missing["verdict"] == "fail" and "no database directory" in missing["problems"][0]


def test_power_loss_never_writes_its_input(killed_db: dict, tmp_path: Path) -> None:
    ro = tmp_path / "ro"
    shutil.copytree(killed_db["killed"], ro)
    before = _listing(ro)
    result = check_power_loss(ro, killed_db["killed_events"], PARAMS)
    assert result["verdict"] == "pass", result["problems"]
    assert _listing(ro) == before


def test_missing_database_fails(tmp_path: Path) -> None:
    events = tmp_path / "events.log"
    events.write_text("")
    result = check_process_kill(tmp_path / "nope", events, PARAMS)
    assert result["verdict"] == "fail" and "no database directory" in result["problems"][0]


def _line(headers: list, prev: str, kind: str = "AddedToCurrentChain", rollback: int = 0) -> str:
    body = {
        "kind": kind,
        "newtip": headers[-1],
        "headers": headers,
        "prev": prev,
        "rollback": rollback,
        "intersection": None,
    }
    return f"t vibe INFO TraceAddBlockEvent.{kind} {json.dumps(body)}\n"


def test_block_lost_before_a_restart_is_not_excused(killed_db: dict, tmp_path: Path) -> None:
    """A run adopted F (never stored here: lost) and was killed; the next run's
    first event follows a block the trace cannot join to F's chain, so the
    replay restarts its chain. F must still count as required, not as a block
    a fork switch dropped, whatever the ImmutableDB tip.
    """
    real = killed_db["done_events"].read_text()
    # Below the ImmutableDB tip slot, inside the fixture DB's first chunk: the
    # DB starts at chunk 30380 without the chunks before it, so a lookup at a
    # slot of chunk 0 would read a primary index that a node's DB always has.
    lost = [killed_db["chain_first_slot"] - 1, "ee" * 32, 1]
    events = tmp_path / "events.log"
    events.write_text(_line([lost], GENESIS_PREV) + real)
    result = check_process_kill(killed_db["done"], events, PARAMS)
    assert result["verdict"] == "fail", result
    assert result["trace"]["unlinked"] == 1
    assert result["counts"]["missing"] == 1 and result["counts"]["collected_fork_blocks"] == 0
    assert result["missing"][0]["hash"] == "ee" * 32
    assert "never shows it leaving the selected chain" in result["missing"][0]["why"]
    # Control: F at the end, still the selected tip at the kill.
    events.write_text(real + _line([lost], replay(read_events(killed_db["done_events"])).tip.hash))
    result = check_process_kill(killed_db["done"], events, PARAMS)
    assert result["verdict"] == "fail"
    assert result["missing"][0]["why"] == "on the selected chain at the kill"


def test_fork_dropped_block_is_excused_only_below_the_immutable_tip(
    killed_db: dict, tmp_path: Path
) -> None:
    """G joins the chain after the first adopted block A1 and a later event
    follows A1 again: G was cut off by a fork switch. Absent from the copy, it
    is excused only if its slot is below the ImmutableDB tip slot (the
    VolatileDB garbage-collects those), else it fails.
    """
    real = killed_db["done_events"].read_text().splitlines(keepends=True)
    lines = [ln for ln in real if "TraceAddBlockEvent." in ln]
    first = read_events_from(lines[:1])[0]
    a1 = first.headers[-1]

    def check(slot: int) -> dict:
        g = [slot, "dd" * 32, a1.block_no + 1]
        events = tmp_path / f"events-{slot}.log"
        events.write_text(lines[0] + _line([g], a1.hash) + "".join(lines[1:]))
        result = check_process_kill(killed_db["done"], events, PARAMS)
        assert result["trace"]["dropped"] == 1 and result["trace"]["unlinked"] == 0
        return result

    below = check(killed_db["chain_first_slot"] - 1)
    assert below["verdict"] == "pass", below["problems"]
    assert below["counts"]["collected_fork_blocks"] == 1
    # At the ImmutableDB tip slot: the VolatileDB never collects it (strictly
    # below only), so its absence is a loss.
    at = check(below["immutable_tip"]["slot"])
    assert at["verdict"] == "fail"
    assert at["missing"][0]["why"].startswith("left the selected chain")


def read_events_from(lines: list) -> list:
    from vibe.tools.devnet.killcycle import parse_event

    return [ev for ev in (parse_event(ln) for ln in lines) if ev is not None]


def test_untraced_block_joins_the_runs(killed_db: dict, tmp_path: Path) -> None:
    """The first run's last trace line is lost (as when the kill lands after
    the block's put_block and before its line): the second run's first event
    follows a block the trace does not carry. The checker reads that block's
    parent from the copy's VolatileDB and joins the runs.
    """
    n1 = len(read_events(killed_db["killed_events"]))
    lines = killed_db["done_events"].read_text().splitlines(keepends=True)
    trace = [i for i, ln in enumerate(lines) if "TraceAddBlockEvent." in ln]
    del lines[trace[n1 - 1]]
    events = tmp_path / "events.log"
    events.write_text("".join(lines))
    result = check_process_kill(killed_db["done"], events, PARAMS)
    assert result["verdict"] == "pass", result["problems"]
    assert result["trace"]["resets"] >= 1 and result["trace"]["unlinked"] == 0
    assert result["trace"]["dropped"] == 0


def test_empty_trace_fails(killed_db: dict, tmp_path: Path) -> None:
    """No adoption traced (no VIBE_TRACE_ADD_BLOCK, an unreadable log): the
    check would be blind, so it fails rather than pass with nothing checked.
    """
    events = tmp_path / "events.log"
    events.write_text("t vibe INFO something else\n")
    result = check_process_kill(killed_db["seed_only"], events, PARAMS)
    assert result["verdict"] == "fail"
    assert result["trace"]["adopted"] == 0
    assert any("no adopted block" in p for p in result["problems"])


def test_validate_all_chunks_on_a_database_from_chunk_0(tmp_path: Path) -> None:
    """The checker's default open (ValidateAllChunks, as the restart after a
    kill) on a database that starts at chunk 0, as a node's does: a synthetic
    chain long enough that the ChainDB copies its oldest blocks to the
    ImmutableDB across several 10·k-slot chunks. Every traced block is found
    in immutable/ or volatile/.
    """
    from vibe.cardano.storage.chaindb import ChainDB, render_add_block_event
    from vibe.cardano.storage.ledger import LedgerDB
    from vibe.cardano.testing.chain_blocks import (
        add_inline,
        open_immutable_db,
        open_volatile_db,
        synth_block,
    )

    k = 2
    db = tmp_path / "db"
    events: list = []
    imm = open_immutable_db(db / "immutable", chunk_size=10 * k)
    # One block per file, so the garbage collection removes the copied blocks
    # and they can be found in immutable/ only.
    vol = open_volatile_db(db / "volatile", max_blocks_per_file=1)
    chain_db = ChainDB(imm, vol, LedgerDB(k=k), k=k, db_path=db, add_block_tracer=events.append)
    prev = None
    for i in range(60):  # slots 1..60: chunks 0, 1 and 2
        blk = synth_block(i + 1, i + 1, prev, salt="c0")
        assert add_inline(chain_db, blk).adopted
        prev = blk.hash
    chain_db.close()
    imm.close_db()
    log = tmp_path / "adoptions.log"
    log.write_text("".join(f"x INFO {render_add_block_event(ev)}\n" for ev in events))

    # Synthetic blocks carry no valid KES signature, so the VolatileDB opens
    # with NoValidation here (ValidateAll, the default, would truncate them);
    # the ImmutableDB keeps its default: its blocks match their CRCs.
    params = StorageParams(
        EPOCH_LENGTH,
        SLOTS_PER_KES_PERIOD,
        k,
        vol_validation_policy=BlockValidationPolicy.NO_VALIDATION,
    )
    assert params.imm_validation_policy is ValidationPolicy.VALIDATE_ALL_CHUNKS
    result = check_process_kill(db, log, params)
    assert result["verdict"] == "pass", result["problems"]
    counts = result["counts"]
    assert counts["missing"] == 0
    assert counts["immutable"] >= 2 * 10 * k and counts["volatile"] > 0
    assert result["immutable_tip"]["slot"] >= 2 * 10 * k


# ---- m7.2.6c: the node's VolatileDB policy, chunk size, Byron config and
# ---- parent links from the ImmutableDB -------------------------------------


def test_volatile_db_opens_with_validate_all(killed_db: dict, tmp_path: Path) -> None:
    """The copy's VolatileDB opens with ``ValidateAll``, as the node's restart
    after a kill (``ensureValidateAll``, ChainDB/Impl/Args.hs:162-175): a
    block whose KES signature no longer verifies truncates its file at the
    block (``BlockCorruptedErr``, VolatileDB/Impl/Parser.hs:96-107), so the
    blocks from it on are reported missing. Control: with ``NoValidation``
    the same file is kept whole.
    """
    from .volatile_db.test_fixture import kes_signature_span

    bad = tmp_path / "bad"
    shutil.copytree(killed_db["done"], bad)
    blocks = max((bad / "volatile").glob("blocks-*.dat"), key=lambda p: p.stat().st_size)
    data = bytearray(blocks.read_bytes())
    raw = killed_db["chain"][-50]
    offset = bytes(data).find(raw)
    assert offset > 0
    start, end = kes_signature_span(raw)
    data[offset + (start + end) // 2] ^= 0x01
    blocks.write_bytes(bytes(data))

    result = check_process_kill(bad, killed_db["done_events"], PARAMS)
    assert result["verdict"] == "fail"
    (cut,) = result["volatile_truncations"]
    assert cut["offset"] == offset and "BlockCorruptedErr" in cut["error"]
    assert result["counts"]["missing"] >= 50

    lenient = StorageParams(
        EPOCH_LENGTH,
        SLOTS_PER_KES_PERIOD,
        K,
        imm_validation_policy=ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK,
        vol_validation_policy=BlockValidationPolicy.NO_VALIDATION,
    )
    kept = check_process_kill(bad, killed_db["done_events"], lenient)
    assert kept["volatile_truncations"] == []
    # Only the flipped block (a new hash) is missing.
    assert kept["counts"]["missing"] == 1


#: The db-analyser 11.2.4 rows of the Haskell-written preview chunks 00000
#: and 00001 (``BlockNo <n> TAB SlotNo <s> TAB <hash>``, see the README there).
PREVIEW_ROWS = (
    Path(__file__).resolve().parents[1]
    / "fixtures/haskell-db/preview/db-analyser/show-slot-block-no.txt"
)
#: The same for the preprod Byron chunks 00000-00003 (the EBB and 45 blocks).
PREPROD_ROWS = (
    Path(__file__).resolve().parents[1]
    / "fixtures/haskell-db/preprod/db-analyser-show-slot-block-no.txt"
)


def _rows(path: Path) -> list:
    """``[slot, hash hex, block number]`` per db-analyser row."""
    out = []
    for line in path.read_text().splitlines():
        if "BlockNo " not in line:
            continue
        block_no, slot, block_hash = line[line.index("BlockNo ") :].split("\t")
        out.append([int(slot.split()[1]), block_hash.strip(), int(block_no.split()[1])])
    return out


def test_parent_of_reads_the_immutable_db(tmp_path: Path) -> None:
    """A run's first event follows a block the trace never carried, and that
    block (and the four before it) is in the ImmutableDB only, as after a
    restart that copied it there and garbage-collected its VolatileDB file
    (#218's 35 unlinked restarts). The checker reads the parent links from
    the ImmutableDB copy (the Haskell-written preview chunks 00000-00001) and
    joins the runs; reading the VolatileDB alone leaves them unlinked.
    """
    from .immutable_db.haskell_db import copy_fixtures

    rows = _rows(PREVIEW_ROWS)
    assert len(rows) == 432
    db = tmp_path / "db"
    copy_fixtures(db / "immutable", chunks=(0, 1))
    (db / "volatile").mkdir()
    events = tmp_path / "events.log"
    events.write_text(_line(rows[:200], GENESIS_PREV) + _line(rows[205:], rows[204][1]))

    params = StorageParams(EPOCH_LENGTH, SLOTS_PER_KES_PERIOD, K)
    result = check_process_kill(db, events, params)
    assert result["verdict"] == "pass", result["problems"]
    trace = result["trace"]
    assert (trace["resets"], trace["unlinked"], trace["dropped"]) == (1, 0, 0)
    assert result["parent_links"] == {"volatile": 0, "immutable": 5}
    assert trace["selected"] == 432 and trace["tip"]["hash"] == rows[-1][1]
    assert result["counts"]["immutable"] == 427 == trace["adopted"]


def test_byron_genesis_gives_the_node_chunk_size_and_byron_config(tmp_path: Path) -> None:
    """With the Byron genesis the copy opens as the node opens it: chunks of
    the Byron genesis's ``10 * k`` slots (``nodeImmutableDbChunkInfo``,
    HardFork/Combinator/Node/InitStorage.hs:21-28), Byron blocks decoded with
    its epoch size and checked with its ``BlockConfig``. The database is
    Haskell's preprod Byron chunks 00000-00002 without their secondary
    indexes, so ``ValidateAllChunks`` checks every block (Parser.hs:118-150,
    as cardano-node 11.2.4 does on the ``imm-no-secondary`` case), and chunk
    00003's 11 blocks as a VolatileDB file, each checked by ``ValidateAll``
    (the capture's ``vol-chunk3``, all kept by 11.2.4). The Shelley
    ``k`` here (7) is not the Byron genesis's 2160: the chunk size must come
    from the Byron genesis. Without it the copy does not open.
    """
    from vibe.tools.devnet.killcheck import read_byron_genesis

    from .immutable_db.byron_corpus import CHUNKS, FIXTURE_DIR, PREPROD_CONFIG, name

    rows = _rows(PREPROD_ROWS)
    assert len(rows) == 46
    db = tmp_path / "db"
    (db / "immutable").mkdir(parents=True)
    (db / "volatile").mkdir()
    for chunk in CHUNKS[:-1]:
        for ext in ("chunk", "primary"):
            shutil.copyfile(FIXTURE_DIR / name(chunk, ext), db / "immutable" / name(chunk, ext))
    # The last chunk's 11 blocks in the VolatileDB (the capture's vol-chunk3).
    shutil.copyfile(FIXTURE_DIR / name(CHUNKS[-1], "chunk"), db / "volatile" / "blocks-0.dat")
    events = tmp_path / "events.log"
    events.write_text(_line(rows, GENESIS_PREV))
    byron_genesis = PREPROD_CONFIG.with_name("byron-genesis.json")
    preprod_epoch_length = 432_000

    params = StorageParams(
        preprod_epoch_length,
        SLOTS_PER_KES_PERIOD,
        7,
        byron_genesis=read_byron_genesis(byron_genesis),
    )
    result = check_process_kill(db, events, params)
    assert result["verdict"] == "pass", result["problems"]
    counts = result["counts"]
    assert (counts["immutable"], counts["volatile"], counts["missing"]) == (35, 11, 0)
    assert result["immutable_tip"] == {"slot": rows[34][0], "hash": rows[34][1]}
    assert result["volatile_truncations"] == []

    no_byron = check_process_kill(
        db, events, StorageParams(preprod_epoch_length, SLOTS_PER_KES_PERIOD, 7)
    )
    assert no_byron["verdict"] == "fail"
    assert any("the copy does not open" in p for p in no_byron["problems"]), no_byron["problems"]

    # The CLI: the preprod Shelley genesis, with and without --byron-genesis.
    args = ["--db", str(db), "--events", str(events)]
    shelley = ["--shelley-genesis", str(PREPROD_CONFIG.with_name("shelley-genesis.json"))]
    assert killcheck.main([*args, *shelley, "--byron-genesis", str(byron_genesis)]) == 0
    assert killcheck.main([*args, *shelley]) == 1
