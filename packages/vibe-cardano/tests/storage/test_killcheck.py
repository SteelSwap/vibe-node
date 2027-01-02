"""The devnet kill-cycle checker (``vibe.tools.devnet.killcheck``) on real data.

Invariant under check (``--mode process-kill``): every adopted block survives
a process kill; data written before chain selection stays in the page cache.
NOT the power-loss invariant.

The database comes from a SIGKILL child (``chain_db_sigkill_child.py``) that
opens the node's ChainDB as the boot does since M7.6.9d (``openChainDB`` with
the background threads, ``maybeValidateAll False``) on an empty directory and
gives it the frozen 11.2.4 devnet chain (``devnet-conway-chain``: 109 Conway
blocks to slot 1812, k = 5, so the copy to the ImmutableDB and the garbage
collection run along the way) through ``addBlockAsync``, with
``VIBE_TRACE_ADD_BLOCK=1`` so that its stderr carries the adoption trace the
node logs; the checker reads that trace as the harness does. Then:

* a child killed part-way, and the one after it that resumes to the end of
  the chain, both pass, and every block the child reported adopted is in the
  trace; the checker reports how the LedgerDB initialised (genesis, nothing
  else on this database) and its ``ledger/`` listing;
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
  the file at its block); a run joined through untraced blocks that are in
  the ImmutableDB only is not left unlinked. m7.2.6c's preprod Byron case is
  not here: since M7.6.9d the copy opens through ``openChainDB``, whose
  LedgerDB replays the ImmutableDB, and the Byron ledger is m7.4.27
  (VNODE-584), so a Byron chain opens in neither the node nor the checker yet;
* the checker never writes to its input: a read-only tree, unchanged (names,
  sizes, modes, mtimes and SHA-256) after the check;
* (slow) seeded SIGKILLs at random moments never lose an acknowledged block,
  and a clean restart after the last block selects the chain's tip.

``--mode power-loss`` (m7.0.14) on the same data: a killed database passes; a
VolatileDB file whose tail a power cut took passes with the lost blocks
counted (``lost_adopted``), not failed; a clean-shutdown marker that
survived the cut fails; a copy the storage code cannot open fails; no trace
is fine, no database fails; the input is never written.

Haskell: ``chainSelSync`` writes the block before chain selection
(Storage/ChainDB/Impl/ChainSel.hs:419-457), ``putBlock`` (``putBlockImpl``) is
one unbuffered write (Storage/VolatileDB/Impl.hs:376-397); the restart validates everything
after an unclean stop (``maybeValidateAll``, ouroboros-consensus-diffusion
Ouroboros/Consensus/Node.hs:516-522).
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import shutil
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from vibe.tools.conformance.blockdiff import read_immutable
from vibe.tools.devnet import killcheck
from vibe.tools.devnet.killcheck import check_power_loss, check_process_kill
from vibe.tools.devnet.killcycle import GENESIS_PREV, read_events, replay

CHILD = Path(__file__).with_name("chain_db_sigkill_child.py")
ROOT = Path(__file__).resolve().parents[4]
CHAIN = ROOT / "tests/conformance/vectors/block/devnet-conway-chain"
CONFIG = CHAIN / "env/configuration.yaml"
#: The first child is killed after it reported this many blocks: near the end of
#: the 109-block chain, so the block in flight at the kill is still in the
#: VolatileDB (not yet copied and collected) when the resumed child is done.
#: Not a multiple of ``BLOCKS_PER_FILE``: the killed run's last traced block
#: (block 100, or 101 when the child got ahead of the kill) is then in
#: ``blocks-10.dat``, which the resumed run keeps appending to (the last file,
#: not full: ``mkOpenStateHelper``, VolatileDB/Impl/State.hs:355) up to block 108,
#: so its highest slot is above the resumed ImmutableDB tip (block 103 at most,
#: k = 5) and the garbage collection keeps it. At 100 the last traced block
#: was usually block 99, the end of ``blocks-9.dat``, which the resumed run
#: collects, and ``test_untraced_block_joins_the_runs`` could not join the runs.
KILL_AFTER = 101
#: ``volMaxBlocksPerFile`` of the child, which also sets ``gcDelay`` 0: with
#: k = 5 the garbage collection removes the files whose blocks were all
#: copied, so most adopted blocks are found in ``immutable/`` only.
BLOCKS_PER_FILE = 10


def _chain() -> list[bytes]:
    return [b.raw for b in read_immutable(CHAIN / "immutable")]


def _hash(raw: bytes) -> str:
    from vibe.cardano.storage.volatile_db.hard_fork_codec import HardForkVolatileCodec

    return bytes(HardForkVolatileCodec().decode_disk(raw).get_header_fields().hash).hex()


def _child(base: Path, chain_file: Path, mode: str, stderr) -> subprocess.Popen[bytes]:  # noqa: ANN001
    env = {**os.environ, "VIBE_TRACE_ADD_BLOCK": "1"}
    return subprocess.Popen(
        [
            sys.executable,
            str(CHILD),
            str(base),
            str(CONFIG),
            str(chain_file),
            mode,
            str(BLOCKS_PER_FILE),
        ],
        stdout=subprocess.PIPE,
        stderr=stderr,
        env=env,
    )


def _run_child(base: Path, chain_file: Path, err: Path, kill_after: int | None) -> list[str]:
    """Run the child until it is done, or SIGKILL it after ``kill_after`` reports.

    Returns the hashes (hex) it reported as added.
    """
    with err.open("ab") as fh:
        # The child that runs to the end waits for the copy and the GC before its
        # close (``finish``); the one to be killed runs as before.
        proc = _child(base, chain_file, "run" if kill_after is not None else "finish", fh)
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


def _collect_volatile(db: Path) -> None:
    """Garbage-collect ``db``'s VolatileDB up to its ImmutableDB tip slot, as the
    ChainDB's background GC does after a copy.

    The child runs with ``cdbsGcDelay`` 0, so the collection is scheduled right
    after each copy, and the child that runs to the end (``finish``) waits for
    the copy and the GC before its ``closeDB``
    (``chain_db_sigkill_child.wait_for_copy_and_gc``). That follows the
    discipline of Haskell's ChainDB tests, which copy and collect as explicit
    commands with no background threads (``openDBInternal args False`` and
    ``persistBlks``, Test/Ouroboros/Storage/ChainDB/StateMachine.hs:448,
    553-559), so that the close never cancels the GC runner inside
    ``garbageCollect``: that poisons the VolatileDB's lock
    (Storage/VolatileDB/Impl/State.hs:160-197) and ``closeDBImpl`` then throws
    ``ClosedDBError`` (Storage/VolatileDB/Impl.hs:245-257), as in Haskell; it
    is not a node bug the wait hides. One GC the wait cannot see: when the
    snapshot runner copied the last blocks it scheduled none
    (``void $ copyToImmutableDB``, Storage/ChainDB/Impl/Background.hs:380), and
    the VolatileDB keeps blocks below the tip slot. This runs the same collection,
    ``garbageCollect`` with the slot of the newest copied block
    (``garbageCollectImpl``, VolatileDB/Impl.hs:453-516; scheduled with that
    slot by ``copyToImmutableDBRunner``, Storage/ChainDB/Impl/Background.hs:258-295),
    on the VolatileDB alone, so that no other file of the database changes.
    """
    from vibe.cardano.storage.fs.api import MountPoint
    from vibe.cardano.storage.fs.io import io_has_fs
    from vibe.cardano.storage.volatile_db import impl as vol_impl
    from vibe.cardano.storage.volatile_db.hard_fork_codec import HardForkVolatileCodec
    from vibe.cardano.storage.volatile_db.types import mk_blocks_per_file

    tip_slot = read_immutable(db / "immutable")[-1].slot
    vol = vol_impl.open_db(
        vol_impl.VolatileDbArgs(
            check_integrity=lambda _blk: True,
            codec=HardForkVolatileCodec(),
            has_fs=io_has_fs(MountPoint(str(db / "volatile"))),
            max_blocks_per_file=mk_blocks_per_file(BLOCKS_PER_FILE),
        )
    )
    try:
        vol.garbage_collect(tip_slot)
    finally:
        vol.close_db()


@pytest.fixture(scope="module")
def killed_db(tmp_path_factory: pytest.TempPathFactory) -> dict:
    """A database after one SIGKILLed child, and a copy after the resumed child."""
    tmp = tmp_path_factory.mktemp("killcheck")
    chain = _chain()
    chain_file = tmp / "chain.bin"
    chain_file.write_bytes(b"".join(len(r).to_bytes(4, "big") + r for r in chain))
    base = tmp / "db"
    err = tmp / "child.err"
    first = _run_child(base, chain_file, err, KILL_AFTER)
    killed = tmp / "killed"
    shutil.copytree(base, killed)
    shutil.copy(err, tmp / "killed.err")
    second = _run_child(base, chain_file, err, None)
    _collect_volatile(base)
    slots = {b.slot for b in read_immutable(CHAIN / "immutable")}
    return {
        "chain": chain,
        "chain_file": chain_file,
        # A slot of the chain's first chunk that holds no block.
        "free_slot": min(s for s in range(1, 50) if s not in slots),
        "killed": killed,
        "killed_events": tmp / "killed.err",
        "first": first,
        "done": base,
        "done_events": err,
        "reported": first + second,
    }


def test_killed_database_passes(killed_db: dict) -> None:
    result = check_process_kill(killed_db["killed"], killed_db["killed_events"], CONFIG)
    assert result["verdict"] == "pass", result["problems"]
    trace = replay(read_events(killed_db["killed_events"]))
    assert set(killed_db["first"]) <= set(trace.adopted)
    assert result["counts"]["missing"] == 0
    assert result["counts"]["volatile"] + result["counts"]["immutable"] == len(trace.adopted)
    # The copy to the ImmutableDB is a background thread, here as in Haskell, so
    # how far it got when the kill landed depends on the machine (on a loaded CI
    # runner: 20 immutable, 81 volatile; locally 90 and 11, and 100 and 9 when
    # the kill waits 5 s). What it guarantees: it copies only the blocks of
    # cdbChain older than getCurrentChain, the newest k (copyToImmutableDB,
    # Storage/ChainDB/Impl/Background.hs:161-230; getCurrentChainLike,
    # Storage/ChainDB/Impl/Query.hs:170-185), so at least k = 5 adopted blocks
    # are still in the VolatileDB only.
    assert result["counts"]["volatile"] >= 5
    assert result["trace"]["adopted"] >= KILL_AFTER
    # The kill can land after the in-flight block's put_block and before its
    # trace line: then the restored tip is that block, one past the trace.
    assert result["restored_behind_trace_tip_by"] in (0, -1)
    # No snapshot was taken yet (the snapshot runner waits its random delay):
    # initialize replays the ImmutableDB from genesis (API.hs:586-639).
    assert result["ledger_init"]["replay_from"] == "genesis"
    assert result["ledger_init"]["invalid_snapshots"] == []
    assert result["ledger_init"]["replayed_blocks"] >= result["counts"]["immutable"]
    assert "praos_cache" not in result


def test_resumed_database_passes_over_both_runs(killed_db: dict) -> None:
    result = check_process_kill(killed_db["done"], killed_db["done_events"], CONFIG)
    assert result["verdict"] == "pass", result["problems"]
    chain = killed_db["chain"]
    # The second run's first block follows the restored tip, which is the
    # trace's tip, or the one untraced block after it (see above): then the
    # rebuilt chain restarts once.
    assert result["trace"]["resets"] in (0, 1)
    # ... and the replay joins the runs (through the VolatileDB's parent link
    # of the untraced block when there is one): nothing is left unlinked.
    assert result["trace"]["unlinked"] == 0
    # The one untraced block, if any, came back with the restored chain and
    # was never traced.
    assert result["trace"]["adopted"] in (len(chain), len(chain) - 1)
    assert result["trace"]["tip"]["hash"] == _hash(chain[-1])
    assert set(killed_db["reported"]) <= set(replay(read_events(killed_db["done_events"])).adopted)
    # The ImmutableDB spans several 10·k-slot chunks from chunk 0, opened with
    # ValidateAllChunks (the restart after a kill). How far the background copy
    # got when the child closed depends on the machine: closeDB stops it wherever
    # it is (990 of the chain's slots on a loaded runner, about 1000 when idle),
    # so the floor is three chunks, not a slot near the tip. What the copy does
    # guarantee: it never takes the newest k blocks of the selected chain
    # (copyToImmutableDB, Storage/ChainDB/Impl/Background.hs:161-230).
    k = 5
    assert result["immutable_tip"]["slot"] >= 2 * 10 * k
    hashes = [_hash(r) for r in chain]
    assert hashes.index(result["immutable_tip"]["hash"]) <= len(chain) - 1 - k


def test_lost_blocks_fail_with_detail(killed_db: dict, tmp_path: Path) -> None:
    bad = tmp_path / "bad"
    shutil.copytree(killed_db["done"], bad)
    blocks = _newest_volatile_file(bad)
    with blocks.open("r+b") as fh:
        fh.truncate(blocks.stat().st_size // 2)
    result = check_process_kill(bad, killed_db["done_events"], CONFIG)
    assert result["verdict"] == "fail"
    assert result["counts"]["missing"] > 0
    assert result["volatile_truncations"], "the torn block is truncated and reported"
    assert result["missing"][0]["why"] == "on the selected chain at the kill"
    assert any("neither volatile/ nor immutable/" in p for p in result["problems"])


def _newest_volatile_file(db: Path) -> Path:
    """The VolatileDB file the newest blocks (the chain's tip, not yet copied) are in."""
    return max((db / "volatile").glob("blocks-*.dat"), key=lambda p: int(p.stem.split("-")[1]))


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
        result = check_process_kill(ro, killed_db["killed_events"], CONFIG)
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
        "--config",
        str(CONFIG),
    ]
    assert killcheck.main(["--mode", "process-kill", *args]) == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "pass"
    assert killcheck.main(["--mode", "power-loss", *args]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["verdict"] == "pass" and out["mode"] == "power-loss"
    with pytest.raises(SystemExit) as exc:
        killcheck.main(args[:4])  # no --config
    assert exc.value.code == 2


# ---- --mode power-loss (m7.0.14) ------------------------------------------


def test_power_loss_passes_a_killed_database(killed_db: dict) -> None:
    result = check_power_loss(killed_db["killed"], killed_db["killed_events"], CONFIG)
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
    blocks = _newest_volatile_file(cut)
    with blocks.open("r+b") as fh:
        fh.truncate(blocks.stat().st_size // 2)
    result = check_power_loss(cut, killed_db["done_events"], CONFIG)
    assert result["verdict"] == "pass", result["problems"]
    assert result["lost_adopted"] > 0 and result["lost"]
    assert result["volatile_truncations"], "the torn block is truncated and reported"
    assert result["restored_behind_trace_tip_by"] > 0


def test_power_loss_fails_a_surviving_clean_marker(killed_db: dict, tmp_path: Path) -> None:
    db = tmp_path / "db"
    shutil.copytree(killed_db["killed"], db)
    (db / "clean").write_bytes(b"")
    result = check_power_loss(db, killed_db["killed_events"], CONFIG)
    assert result["verdict"] == "fail"
    assert any("clean-shutdown marker" in p for p in result["problems"])


def test_power_loss_fails_a_copy_that_does_not_open(killed_db: dict, tmp_path: Path) -> None:
    """A database the node's storage code cannot open fails (the restart could not recover)."""
    db = tmp_path / "db"
    shutil.copytree(killed_db["killed"], db)
    shutil.rmtree(db / "volatile")
    (db / "volatile").write_bytes(b"not a directory")
    result = check_power_loss(db, killed_db["killed_events"], CONFIG)
    assert result["verdict"] == "fail"
    assert any("the copy does not open" in p for p in result["problems"]), result["problems"]


def test_power_loss_without_a_trace_or_a_database(killed_db: dict, tmp_path: Path) -> None:
    no_trace = check_power_loss(killed_db["killed"], tmp_path / "absent.log", CONFIG)
    assert no_trace["verdict"] == "pass" and no_trace["trace_events"] == 0
    missing = check_power_loss(tmp_path / "nope", tmp_path / "absent.log", CONFIG)
    assert missing["verdict"] == "fail" and "no database directory" in missing["problems"][0]


def test_power_loss_never_writes_its_input(killed_db: dict, tmp_path: Path) -> None:
    ro = tmp_path / "ro"
    shutil.copytree(killed_db["killed"], ro)
    before = _listing(ro)
    result = check_power_loss(ro, killed_db["killed_events"], CONFIG)
    assert result["verdict"] == "pass", result["problems"]
    assert _listing(ro) == before


def test_missing_database_fails(tmp_path: Path) -> None:
    events = tmp_path / "events.log"
    events.write_text("")
    result = check_process_kill(tmp_path / "nope", events, CONFIG)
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
    lines = killed_db["done_events"].read_text().splitlines(keepends=True)
    first = next(i for i, ln in enumerate(lines) if "TraceAddBlockEvent." in ln)
    # Without block 0's line the next event follows a block the trace never
    # carried and the VolatileDB no longer holds (copied and collected): the
    # replay cannot join it to F's chain.
    real = "".join(lines[:first] + lines[first + 1 :])
    # Below the ImmutableDB tip slot, at a slot of chunk 0 that holds no block.
    lost = [killed_db["free_slot"], "ee" * 32, 0]
    events = tmp_path / "events.log"
    events.write_text(_line([lost], GENESIS_PREV) + real)
    result = check_process_kill(killed_db["done"], events, CONFIG)
    assert result["verdict"] == "fail", result
    assert result["trace"]["unlinked"] == 1
    assert result["counts"]["missing"] == 1 and result["counts"]["collected_fork_blocks"] == 0
    assert result["missing"][0]["hash"] == "ee" * 32
    assert "never shows it leaving the selected chain" in result["missing"][0]["why"]
    # Control: F at the end, still the selected tip at the kill.
    tip = replay(read_events(killed_db["done_events"])).tip
    events.write_text(real + _line([[lost[0], lost[1], tip.block_no + 1]], tip.hash))
    result = check_process_kill(killed_db["done"], events, CONFIG)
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
        result = check_process_kill(killed_db["done"], events, CONFIG)
        assert result["trace"]["dropped"] == 1 and result["trace"]["unlinked"] == 0
        return result

    below = check(killed_db["free_slot"])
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
    killed_events = read_events(killed_db["killed_events"])
    n1 = len(killed_events)
    # The premise: the untraced block is still in the VolatileDB of the
    # database checked (see KILL_AFTER), or no parent link can join the runs.
    untraced = killed_events[-1].headers[-1].hash
    raw = next(r for r in killed_db["chain"] if _hash(r) == untraced)
    volatile = b"".join(p.read_bytes() for p in (killed_db["done"] / "volatile").glob("*.dat"))
    assert raw in volatile, "the untraced block was garbage-collected: KILL_AFTER"
    lines = killed_db["done_events"].read_text().splitlines(keepends=True)
    trace = [i for i, ln in enumerate(lines) if "TraceAddBlockEvent." in ln]
    del lines[trace[n1 - 1]]
    events = tmp_path / "events.log"
    events.write_text("".join(lines))
    result = check_process_kill(killed_db["done"], events, CONFIG)
    assert result["verdict"] == "pass", result["problems"]
    assert result["trace"]["resets"] >= 1 and result["trace"]["unlinked"] == 0
    assert result["trace"]["dropped"] == 0


def test_parent_of_reads_the_immutable_db(killed_db: dict, tmp_path: Path) -> None:
    """A run's first event follows blocks the trace never carried, and those
    blocks are in the ImmutableDB only, as after a restart that copied them
    there and garbage-collected their VolatileDB files (#218's 35 unlinked
    restarts). The checker reads the parent links from the ImmutableDB copy
    and joins the runs; the VolatileDB alone would leave them unlinked.
    """
    lines = killed_db["done_events"].read_text().splitlines(keepends=True)
    trace = [i for i, ln in enumerate(lines) if "TraceAddBlockEvent." in ln]
    dropped = trace[10:15]
    gone = [h.hash for ev in read_events_from([lines[i] for i in dropped]) for h in ev.headers]
    # The premise: the untraced blocks left the VolatileDB (k = 5, copied
    # and collected long before the end of the chain).
    volatile = b"".join(p.read_bytes() for p in (killed_db["done"] / "volatile").glob("*.dat"))
    raws = {_hash(r): r for r in killed_db["chain"]}
    assert not any(raws[h] in volatile for h in gone)
    events = tmp_path / "events.log"
    events.write_text("".join(ln for i, ln in enumerate(lines) if i not in dropped))
    result = check_process_kill(killed_db["done"], events, CONFIG)
    assert result["verdict"] == "pass", result["problems"]
    assert result["trace"]["unlinked"] == 0 and result["trace"]["dropped"] == 0
    # Each dropped block's link is read from the ImmutableDB. The whole trace
    # may need one link of its own: the killed run's block whose put_block
    # landed before the kill but whose trace line did not (resets == 1 in
    # test_resumed_database_passes_over_both_runs), read from the VolatileDB.
    # Whether the kill landed there depends on the machine, so compare with
    # the undropped trace's links instead of a fixed count.
    base = check_process_kill(killed_db["done"], killed_db["done_events"], CONFIG)
    assert result["parent_links"] == {
        "volatile": base["parent_links"]["volatile"],
        "immutable": base["parent_links"]["immutable"] + len(gone),
    }


def test_volatile_db_opens_with_validate_all(killed_db: dict, tmp_path: Path) -> None:
    """The copy's VolatileDB opens with ``ValidateAll``, as the node's restart
    after a kill (``ensureValidateAll``, ChainDB/Impl/Args.hs:162-175): a
    block whose KES signature no longer verifies truncates its file at the
    block (``parseBlockFile``, VolatileDB/Impl/Parser.hs:52-108, returns
    ``BlockCorruptedErr``, VolatileDB/Impl/Types.hs:77-90), so it and the
    blocks after it in that file are reported missing.
    """
    from .volatile_db.test_fixture import kes_signature_span

    bad = tmp_path / "bad"
    shutil.copytree(killed_db["done"], bad)
    blocks = _newest_volatile_file(bad)
    data = bytearray(blocks.read_bytes())
    raw = next(r for r in reversed(killed_db["chain"]) if bytes(data).find(r) > 0)
    offset = bytes(data).find(raw)
    start, end = kes_signature_span(raw)
    data[offset + (start + end) // 2] ^= 0x01
    blocks.write_bytes(bytes(data))

    result = check_process_kill(bad, killed_db["done_events"], CONFIG)
    assert result["verdict"] == "fail"
    (cut,) = result["volatile_truncations"]
    assert cut["offset"] == offset and "BlockCorruptedErr" in cut["error"]
    assert result["counts"]["missing"] >= 1


def test_empty_trace_fails(killed_db: dict, tmp_path: Path) -> None:
    """No adoption traced (no VIBE_TRACE_ADD_BLOCK, an unreadable log): the
    check would be blind, so it fails rather than pass with nothing checked.
    """
    events = tmp_path / "events.log"
    events.write_text("t vibe INFO something else\n")
    result = check_process_kill(killed_db["killed"], events, CONFIG)
    assert result["verdict"] == "fail"
    assert result["trace"]["adopted"] == 0
    assert any("no adopted block" in p for p in result["problems"])


# ---- SIGKILL at random moments ---------------------------------------------

#: The kills of the slow test, and the kill delay after the child is ready,
#: uniform in [0, MAX_DELAY) seconds (the chain takes about two seconds).
KILLS = 20
MAX_DELAY = 2.0
#: The bound on one child's start, from the spawn to its ``ready`` line (M7.2.6d). A
#: start is mostly the interpreter, its imports and the ChainDB open: a few seconds
#: even on a loaded host. A child that is not ready by then hangs.
READY_S = 30.0
#: The test's own pytest-timeout, a backstop only (M7.2.6d). It runs a few dozen
#: children and a ChainDB check after each, so a total bound measures the host's load,
#: not the node: the earlier SIGKILL test it replaced went past a 600 s total under two
#: full suites. Each start has its own bound (``READY_S``) and each run is killed within
#: ``MAX_DELAY`` of it.
TOTAL_TIMEOUT_S = 3600
#: Consecutive void cycles (a kill before the chain's first adoption) after which the
#: test fails: a child that never adopts a block in that many tries is a node fault (a
#: regression that stops adoption), not a loaded host, and must not pass quietly.
MAX_VOID_RUN = 50


def _cycle_result(base: Path, events: Path, reported: list[str]) -> dict | None:
    """The cycle's :func:`check_process_kill` verdict, or ``None`` when the cycle is void.

    A kill that lands before the chain's first adoption leaves a trace with no adopted
    block, so the check has nothing to compare (it fails such a trace, as it must for a
    real run whose trace is unreadable). Here that only says the kill came early, so the
    cycle is void: neither a pass nor a fail, and another delay is drawn. A child that
    reported an added block while the trace holds none is not void: the check runs, and
    fails.
    """
    if not reported and not replay(read_events(events)).adopted:
        return None
    return check_process_kill(base, events, CONFIG)


#: The last stderr line of a child whose ImmutableDB writer found the ImmutableDB closed
#: under it by the other writer's cancel (:func:`_closed_during_a_write`, M7.6.9g).
IMMUTABLE_WRITER_CLOSED = tuple(
    f"ExceptionInLinkedThread '{label}' ClosedDBError()"
    for label in ("ChainDB.copyToImmutableDBRunner", "ChainDB.snapshotRunner")
)


def _closed_during_a_write(err: Path, start: int) -> bool:
    """The child's run ended in ``ClosedDBError`` because the close cancelled a thread mid-write.

    ChainDB's ``closeDB`` kills the background threads before it closes the
    VolatileDB (ChainDB/Impl.hs:437-457). A thread killed inside a VolatileDB
    write, which the child's ``gcDelay`` of 0 makes frequent (a garbage
    collection after every copy), closes the VolatileDB with that exception
    (``modifyOpenState``'s ``putSt``, VolatileDB/Impl/State.hs:126-196), and
    ``closeDBImpl`` (VolatileDB/Impl.hs:248-257) then takes the poisoned lock and
    throws ``ClosedDBError``. The child then exits with status 1, as cardano-node
    would: an unclean stop, not a lost block.

    The ImmutableDB has two writers, both linked threads that take
    ``cdbImmutableDBLock``: ``copyToImmutableDBRunner``, and ``snapshotRunner``,
    whose serve copies first (``void $ copyToImmutableDB cdb``, ChainDB/Impl/Background.hs:171,
    380 at 88ae3dbc). The close cancels them one at a time. One cancelled inside
    ``appendBlock`` closes the ImmutableDB (``modifyOpenState``'s ``putSt``,
    ImmutableDB/Impl/State.hs:191-226, whose NOTE covers a background thread killed
    with an async exception) and lets go of the lock; the other, not yet cancelled,
    takes it, and its ``getTipSlot`` (Background.hs:194) throws ``ClosedDBError``,
    which its link delivers as ``ExceptionInLinkedThread`` (M7.6.9g, first seen on
    CI, where the copy lags). Haskell has the same race, and it too is an unclean
    stop, not a lost block.
    """
    with err.open("rb") as fh:
        fh.seek(start)
        tail = fh.read().decode(errors="replace")
    last = tail.rstrip().rsplit("\n", 1)[-1].strip()
    if last in IMMUTABLE_WRITER_CLOSED:
        return True
    return "in close_db" in tail and tail.rstrip().endswith("ClosedDBError: AsyncCancelled")


@pytest.mark.parametrize(
    ("tail", "closed"),
    [
        # CI, the copy runner after the snapshot runner's cancel closed the ImmutableDB.
        (
            "INFO:x:AddedToCurrentChain {}\n"
            "ExceptionInLinkedThread 'ChainDB.copyToImmutableDBRunner' ClosedDBError()\n",
            True,
        ),
        ("INFO:x\nExceptionInLinkedThread 'ChainDB.snapshotRunner' ClosedDBError()\n", True),
        ("Traceback\n  in close_db\nClosedDBError: AsyncCancelled\n", True),
        # Any other linked-thread failure, or a closed DB with a cause, is a real failure.
        ("ExceptionInLinkedThread 'ChainDB.copyToImmutableDBRunner' ValueError()\n", False),
        ("ExceptionInLinkedThread 'ChainDB.addBlockRunner' ClosedDBError()\n", False),
        (
            "ExceptionInLinkedThread 'ChainDB.copyToImmutableDBRunner' ClosedDBError()\nmore\n",
            False,
        ),
    ],
)
def test_closed_during_a_write_reads_the_last_line(
    tmp_path: Path, tail: str, closed: bool
) -> None:
    """The classifier of an unclean stop: the VolatileDB-poison form and, since M7.6.9g, an
    ImmutableDB writer that found the ImmutableDB closed by the other's cancel.
    """
    err = tmp_path / "child.err"
    err.write_bytes(b"an earlier child's stderr\n" + tail.encode())
    assert _closed_during_a_write(err, len(b"an earlier child's stderr\n")) is closed


@pytest.mark.slow
@pytest.mark.timeout(TOTAL_TIMEOUT_S)
def test_sigkill_never_loses_an_added_block(killed_db: dict, tmp_path: Path) -> None:
    """Power loss at any time, the process-kill half: every block ``blockProcessed``
    acknowledged is on disk after a SIGKILL at a random moment (seeded), and a clean
    restart after the last block selects the chain's tip.

    Each child resumes after the restored tip; after each kill the accumulated
    trace is checked with :func:`check_process_kill` (every adopted block in
    ``volatile/`` or ``immutable/``, the copy opens), and every block the
    children reported is among the trace's adopted blocks.
    """
    chain = killed_db["chain"]
    chain_file = killed_db["chain_file"]
    err = tmp_path / "child.err"
    kills = cycle = completed = void_run = 0
    while kills < KILLS:
        base = tmp_path / f"db{completed}"
        reported: list[str] = []
        done = False
        while not done:
            delay = random.Random(cycle).uniform(0, MAX_DELAY)
            cycle += 1
            err_start = err.stat().st_size if err.exists() else 0
            with err.open("ab") as fh:
                proc = _child(base, chain_file, "run", fh)
                assert proc.stdout is not None
                watchdog = threading.Timer(READY_S, proc.kill)
                watchdog.start()
                ready = proc.stdout.readline().decode()
                watchdog.cancel()
                assert ready.startswith("ready "), (
                    f"child {cycle} not ready within {READY_S} s" if not ready else ready,
                    err.read_text()[-2000:],
                )
                timer = threading.Timer(delay, proc.kill)
                timer.start()
                lines = proc.stdout.read().decode().splitlines()
                timer.cancel()
                rc = proc.wait()
            reported += [ln for ln in lines if len(ln) == 64]
            done = any(ln.startswith("done ") for ln in lines)
            if rc == -9:
                kills += 1
            elif rc != 0 and _closed_during_a_write(err, err_start):
                # The close cancelled a background thread mid-write: an unclean stop,
                # checked like a kill below, and the next child resumes.
                pass
            else:
                assert rc == 0 and done, (rc, err.read_text()[-2000:])
            result = _cycle_result(base, err, reported)
            if result is None:  # killed before the chain's first adoption
                assert not done, (cycle, "a finished child adopted nothing")
                kills -= rc == -9
                void_run += 1
                assert void_run < MAX_VOID_RUN, (
                    f"no block adopted before the kill in {MAX_VOID_RUN} consecutive cycles"
                )
                continue
            void_run = 0
            assert result["verdict"] == "pass", (cycle, result["problems"])
            assert set(reported) <= set(replay(read_events(err)).adopted)
        with err.open("ab") as fh:
            proc = _child(base, chain_file, "tip", fh)
            out, _ = proc.communicate(timeout=120)
        assert proc.returncode == 0
        assert out.decode().strip() == f"tip {_hash(chain[-1])}"
        err.write_text("")  # the next chain starts a new trace
        completed += 1
    assert completed >= 1


def test_a_kill_before_the_first_adoption_is_void(killed_db: dict, tmp_path: Path) -> None:
    """A SIGKILL that lands before the chain's first adoption voids the cycle (VNODE-698).

    The child is killed as soon as it is spawned, so nothing can have been adopted: the
    trace holds no adopted block. :func:`check_process_kill` fails such a trace (it cannot
    tell it from an unreadable log), so the SIGKILL test treats the cycle as void and
    draws another. A child that reported a block with no trace is still checked and fails.
    """
    base = tmp_path / "db"
    err = tmp_path / "child.err"
    with err.open("ab") as fh:
        proc = _child(base, killed_db["chain_file"], "run", fh)
        proc.kill()
        assert proc.stdout is not None
        lines = proc.stdout.read().decode().splitlines()
        assert proc.wait(timeout=120) == -9
    reported = [ln for ln in lines if len(ln) == 64]
    assert reported == []
    assert not replay(read_events(err)).adopted
    assert _cycle_result(base, err, reported) is None
    assert check_process_kill(base, err, CONFIG)["verdict"] == "fail"
    # Not void: blocks were reported but the trace holds none.
    empty = tmp_path / "empty.log"
    empty.write_text("t vibe INFO something else\n")
    result = _cycle_result(killed_db["killed"], empty, killed_db["first"])
    assert result is not None and result["verdict"] == "fail"
