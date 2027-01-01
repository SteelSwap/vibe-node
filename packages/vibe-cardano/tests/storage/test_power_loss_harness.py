"""The m7.0.14 power-loss chaos lane, checked locally (no devnet, no FUSE).

``infra/devnet/scripts/killcycle.sh MODE=power-loss`` runs on the devnet host
through ``devnet-run``, over LazyFS (``infra/devnet/chaos/``). Here only what
runs without a devnet is checked:

* the seeded power-loss schedule (``vibe.tools.oracle.chaos``) is
  deterministic, pinned, and draws classes by weight; the weights parse;
* each cut target's pattern, as LazyFS matches it (``.*`` + pattern + ``.*``
  over the backing path), hits the writes it names in both the Haskell
  11.2.4 layout and vibe-node's, and nothing else;
* the census classifies both layouts, counts empty files and fails a
  surviving clean-shutdown marker or a missing database;
* LazyFS's own log lines (recorded from the pinned build: a fault armed,
  fired, its un-fsynced report, a checkpoint) are read into the cycle's
  summary, and the script's line filter keeps exactly them;
* the report's rules: lost blocks never fail; a node that died before its
  cut, a failed or missing check, a restart that did not trace
  ``LastShutdownUnclean``, a resync timeout, no final convergence or an abort
  all fail;
* the dry run (``DRY_RUN=1``) prints exactly the seeded schedule, the
  chaos override and the per-class LazyFS fault, without calling docker;
  only the keyless relays may be cut, and only with KILL;
* the compose override keeps both relays keyless, their volume at /data and
  their database on the LazyFS mount, with /dev/fuse, CAP_SYS_ADMIN and the
  narrow vibe-devnet-lazyfs AppArmor profile (never unconfined);
  ``docker compose config`` accepts it;
* the harness's ``LastShutdownUnclean`` matches Haskell's trace and vibe's.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from vibe.tools.oracle import chaos
from vibe.tools.oracle.chaos import (
    DEFAULT_WEIGHTS,
    FILE_CLASSES,
    build_report,
    census,
    classify,
    lazyfs_summary,
    parse_weights,
    power_loss_schedule,
)

REPO = Path(__file__).resolve().parents[4]
DEVNET = REPO / "infra/devnet"
SCRIPT = DEVNET / "scripts/killcycle.sh"
CHAOS = DEVNET / "chaos"

# ---- schedule -------------------------------------------------------------


def test_schedule_is_deterministic_and_pinned() -> None:
    a = power_loss_schedule(1234, 200, 10, 60)
    assert a == power_loss_schedule(1234, 200, 10, 60)
    assert a != power_loss_schedule(1235, 200, 10, 60)
    assert all(10 <= s <= 60 and c in FILE_CLASSES for s, c in a)
    # Pinned: a change of the generator or the draw would change every run.
    assert power_loss_schedule(42, 4, 10, 60) == [
        (42.0, "immutable-chunk"),
        (23.8, "immutable-chunk"),
        (46.8, "ledger-snapshot"),
        (54.6, "immutable-chunk"),
    ]
    with pytest.raises(ValueError):
        power_loss_schedule(1, 3, 60, 10)


def test_schedule_draws_by_weight() -> None:
    only = power_loss_schedule(7, 50, 1, 2, parse_weights("ledger-snapshot=1"))
    assert {c for _, c in only} == {"ledger-snapshot"}
    many = power_loss_schedule(7, 4000, 1, 2)
    total = sum(DEFAULT_WEIGHTS.values())
    for name, w in DEFAULT_WEIGHTS.items():
        share = sum(c == name for _, c in many) / len(many)
        assert abs(share - w / total) < 0.03, (name, share)


@pytest.mark.parametrize(
    "text", ["nope=1", "timed", "timed=-1", "timed=0,immutable-chunk=0", "timed=x"]
)
def test_bad_weights_are_refused(text: str) -> None:
    with pytest.raises(ValueError):
        parse_weights(text)


def test_default_weights_cover_every_class() -> None:
    assert parse_weights(None) == DEFAULT_WEIGHTS == parse_weights("")
    assert set(DEFAULT_WEIGHTS) == set(FILE_CLASSES)


# ---- cut targets ----------------------------------------------------------

# Backing paths as LazyFS sees them in the chaos images (root /data).
HASKELL_WRITES = {
    "/data/db/immutable/00012.chunk": "immutable-chunk",
    "/data/db/immutable/00012.primary": None,
    "/data/db/immutable/00012.secondary": None,
    "/data/db/volatile/blocks-7.dat": "volatile-block",
    "/data/db/ledger/1200/state": "ledger-snapshot",
    "/data/db/ledger/1200/meta": "ledger-snapshot",
    "/data/db/protocolMagicId": None,
    "/data/db/lock": None,
}
VIBE_WRITES = {
    "/data/db/immutable/chunks/chunk-000003.dat": "immutable-chunk",
    "/data/db/immutable/primary/chunk-000003.idx": None,
    "/data/db/volatile/blocks-0.dat": "volatile-block",
    "/data/db/ledger/1200/state": "ledger-snapshot",
    "/data/db/ledger/1200/tables": "ledger-snapshot",
}


def _lazyfs_matches(pattern: str, path: str) -> bool:
    """LazyFS's match: ``std::regex_match(path, std::regex(".*" + p + ".*"))``
    (lazyfs.cpp ``add_crash_fault``); the patterns use only syntax ECMAScript
    and Python share.
    """
    return re.fullmatch(".*" + pattern + ".*", path) is not None


@pytest.mark.parametrize("writes", [HASKELL_WRITES, VIBE_WRITES], ids=["haskell", "vibe"])
def test_each_target_hits_its_writes_only(writes: dict) -> None:
    for path, expected in writes.items():
        hits = [c.name for c in FILE_CLASSES.values() if c.op and _lazyfs_matches(c.pattern, path)]
        assert hits == ([expected] if expected else []), path
    for c in FILE_CLASSES.values():
        assert "::" not in c.pattern


def test_fault_command(capsys: pytest.CaptureFixture[str]) -> None:
    assert chaos.main(["fault", "--class", "volatile-block"]) == 0
    assert capsys.readouterr().out.split() == ["write", "/db/volatile/blocks-[0-9]+[.]dat"]
    assert chaos.main(["fault", "--class", "timed"]) == 2


# ---- census ---------------------------------------------------------------


def _tree(root: Path, files: dict) -> Path:
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root


def test_census_of_both_layouts(tmp_path: Path) -> None:
    h = census(
        _tree(
            tmp_path / "h",
            {
                "immutable/00000.chunk": b"x" * 10,
                "immutable/00000.primary": b"p",
                "immutable/00000.secondary": b"",
                "volatile/blocks-0.dat": b"",
                "ledger/100/state": b"s",
                "protocolMagicId": b"",
                "lock": b"",
            },
        )
    )
    assert h["verdict"] == "pass" and h["clean_marker"] is False
    assert h["classes"]["immutable-chunk"] == {"files": 1, "bytes": 10, "empty": 0}
    assert h["classes"]["volatile-block"]["empty"] == 1
    assert h["classes"]["db-marker"]["empty"] == 1  # created, its bytes never written back
    v = census(
        _tree(
            tmp_path / "v",
            {
                "immutable/chunks/chunk-000000.dat": b"c",
                "immutable/secondary/chunk-000000.idx": b"i",
                "ledger/1200/state": b"a",
                "something-else": b"",
            },
        )
    )
    assert set(v["classes"]) == {
        "immutable-chunk",
        "immutable-secondary",
        "ledger-snapshot",
        "other",
    }
    assert classify("clean") == "clean-marker"


def test_census_fails_a_surviving_marker_or_no_database(tmp_path: Path) -> None:
    r = census(_tree(tmp_path / "db", {"clean": b"", "volatile/blocks-0.dat": b"x"}))
    assert r["verdict"] == "fail" and r["clean_marker"] is True
    assert "survived" in r["problems"][0]
    assert census(tmp_path / "nope")["verdict"] == "fail"


def test_census_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = _tree(tmp_path / "db", {"volatile/blocks-0.dat": b"x"})
    assert chaos.main(["census", "--db", str(db)]) == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "pass"
    (db / "clean").write_bytes(b"")
    assert chaos.main(["census", "--db", str(db)]) == 1


# ---- LazyFS's log ---------------------------------------------------------

# Lines of the pinned LazyFS build (infra/devnet/chaos/Dockerfile), as a
# chaos container logs them: a mount, a checkpoint, a crash fault armed on
# the VolatileDB, its un-fsynced report, the kill.
LAZYFS_LOG = """\
[2026-12-25 19:21:15.042] [console] [info] [lazyfs.fifo]: running LazyFS...
[2026-12-25 19:21:15.057] [console] [info] [lazyfs.faults.worker]: waiting for fault commands...
lazyfs-run: LazyFS on /lazy over /data (pid 13, writeback 30s); starting the node
2026-12-25 19:21:16,000 vibe.cardano.node.run INFO Node started: receive, serve and chainsel threads
[2026-12-25 19:21:45.100] [console] [warning] [lazyfs.cmds]: cache checkpoint request submitted...
[2026-12-25 19:21:45.101] [console] [warning] [lazyfs.cmds]: checkpoint is done.
[2026-12-25 19:22:01.000] [console] [critical] [lazyfs.faults.worker]: received: VALID crash fault:
[2026-12-25 19:22:01.000] [console] [critical] [lazyfs.faults.worker]: => crash: timing = before
[2026-12-25 19:22:02.277] [console] [critical] Triggered fault condition (op=write,timing=before)
[2026-12-25 19:22:02.277] [console] [warning] [lazyfs.cmds]: report request submitted...
[2026-12-25 19:22:02.277] [console] [info] [lazyfs.cmds]: report: [inode 283095] is not fully synced, info:
[2026-12-25 19:22:02.277] [console] [info] [lazyfs.cmds]: report: [inode 283095] => file: '/data/db/volatile/blocks-0.dat'
[2026-12-25 19:22:02.277] [console] [info] [lazyfs.cmds]: report: [inode 283096] => file: '/data/db/immutable/00001.chunk'
[2026-12-25 19:22:02.277] [console] [info] [lazyfs.cmds]: report: total number of bytes un-fsynced: 8123 bytes.
[2026-12-25 19:22:02.277] [console] [critical] Killing LazyFS pid 13!
"""


def test_lazyfs_summary_reads_the_cut() -> None:
    s = lazyfs_summary(LAZYFS_LOG.splitlines())
    assert s["mounted"] is True and s["writeback_s"] == 30
    assert s["armed"] == 1 and s["invalid"] == 0 and s["checkpoints"] == 1
    assert s["fired"] == {"op": "write", "timing": "before"} and s["killed"] is True
    assert s["unsynced_bytes"] == 8123
    assert s["unsynced_files"] == {
        "immutable-chunk": ["immutable/00001.chunk"],
        "volatile-block": ["volatile/blocks-0.dat"],
    }
    synced = lazyfs_summary(
        [
            "[2026-12-25 19:22:02.277] [console] [info] [lazyfs.cmds]: report: all data blocks are synced!"
        ]
    )
    assert synced["unsynced_bytes"] == 0 and synced["fired"] is None


def test_the_script_keeps_exactly_lazyfs_lines(tmp_path: Path) -> None:
    pattern = re.search(r"^LAZYFS_LINES='([^']*)'$", SCRIPT.read_text(), re.M)
    assert pattern is not None
    log = tmp_path / "log"
    log.write_text(LAZYFS_LOG + '{"message": "[x] [console]"}\n')
    kept = subprocess.run(
        ["grep", "-E", pattern.group(1), str(log)], capture_output=True, text=True, check=True
    ).stdout.splitlines()
    assert len(kept) == len(LAZYFS_LOG.splitlines()) - 1  # all but vibe's own line
    assert not any("Node started" in line for line in kept)


# ---- report ---------------------------------------------------------------


def _cycle(n: int, **change: object) -> dict:
    c = {
        "cycle": n,
        "cut": "fault",
        "cut_class": "volatile-block",
        "running_at_cut": True,
        "exit_code": 137,
        "check": {"verdict": "pass", "details": {"lost_adopted": 2}},
        "unclean_traced": True,
        "restart_to_resync_s": 12.5,
        "lazyfs": {"unsynced_bytes": 4096},
    }
    c.update(change)
    return c


FINAL_OK = {"converged": True, "running_at_end": True}


def test_report_ok_counts_lost_blocks_without_failing() -> None:
    r = build_report(
        [_cycle(1), _cycle(2, cut="timed", cut_class="timed")], FINAL_OK, {"cycles": 2}
    )
    assert r["ok"] is True and r["failures"] == []
    assert r["counts"]["lost_adopted_blocks"] == 4
    assert r["counts"]["cuts_dropping_data"] == 2
    assert r["cuts"]["by_kind"]["fault"] == 1 and r["cuts"]["by_kind"]["timed"] == 1
    assert r["mode"] == "power-loss" and "blocks may be lost" in r["invariant"]


def test_report_counts_unique_lost_hashes_and_the_restored_gap() -> None:
    lost = {"verdict": "pass", "details": {"lost_adopted": 2, "lost_hashes": ["aa", "bb"]}}
    again = {"verdict": "pass", "details": {"lost_adopted": 3, "lost_hashes": ["aa", "bb", "cc"]}}
    r = build_report(
        [
            _cycle(1, check=lost, restored_behind_cut_by=4),
            _cycle(2, check=again, restored_behind_cut_by=0),
            _cycle(3, check=again),
        ],
        FINAL_OK,
        {"cycles": 3},
    )
    c = r["counts"]
    # A block lost once and never fetched again counts in every later cycle.
    assert c["lost_adopted_blocks"] == 8 and c["lost_adopted_unique"] == 3
    assert c["restored_behind_cut_blocks"] == 4 and c["restored_behind_cut_unknown"] == 1
    assert r["restored_behind_cut_by"]["max"] == 4


def test_report_of_a_node_the_killcheck_does_not_open() -> None:
    # The Haskell control's census has no lost_adopted: not measured, not 0.
    census = {"verdict": "pass", "details": {"classes": {}, "clean_marker": False}}
    r = build_report([_cycle(1, check=census, restored_behind_cut_by=2)], FINAL_OK, {"cycles": 1})
    assert r["counts"]["lost_adopted_blocks"] is None
    assert r["counts"]["lost_adopted_unique"] is None
    assert r["counts"]["restored_behind_cut_blocks"] == 2


TIP_H = "9c5927d39c466675207e5bde0c792fd906159056f0ecd1bc3dacb725d440bd2d"


def _hs(ns: str, data: dict) -> str:
    # cardano-node 11.2.4's JSON trace line (trimmed to the fields read).
    data = {"at": "2026-12-30T06:30:00.00Z", "ns": ns, "data": data}
    return json.dumps(data, separators=(",", ":"))


HS_ADOPTIONS = [
    _hs(
        "ChainDB.AddBlockEvent.AddedToCurrentChain",
        {"kind": "AddedToCurrentChain", "newSuffixSelectView": {"blockNo": 312},
         "newtip": f"{'11' * 32}@9100"},
    ),
    _hs(
        "ChainDB.AddBlockEvent.SwitchedToAFork",
        {"kind": "TraceAddBlockEvent.SwitchedToAFork", "newSuffixSelectView": {"blockNo": 313},
         "newtip": f"{TIP_H}@9126"},
    ),
    "not json at all",
]  # fmt: skip


def test_haskell_reopened_tip_numbers_its_block() -> None:
    opened = _hs(
        "ChainDB.OpenEvent.OpenedDB",
        {"kind": "OpenedDB", "immtip": {"kind": "BlockPoint", "slot": 9000},
         "tip": {"headerHash": TIP_H, "kind": "BlockPoint", "slot": 9126}},
    )  # fmt: skip
    assert chaos.haskell_block_numbers(HS_ADOPTIONS) == {"11" * 32: 312, TIP_H: 313}
    tip = chaos.haskell_reopened_tip([opened], HS_ADOPTIONS)
    assert tip == {"slot": 9126, "hash": TIP_H, "block_no": 313}
    # A tip no adoption line names has no number; genesis is -1; no line, None.
    assert chaos.haskell_reopened_tip([opened], [])["block_no"] is None
    genesis = _hs(
        "ChainDB.OpenEvent.OpenedDB", {"kind": "OpenedDB", "tip": {"kind": "GenesisPoint"}}
    )
    assert chaos.haskell_reopened_tip([genesis], [])["block_no"] == -1
    assert chaos.haskell_reopened_tip([], HS_ADOPTIONS) is None
    # A block in the middle of a catch-up batch is not a newtip of the node's
    # own lines; a producer that added it on its own names it (VNODE-806).
    assert chaos.haskell_reopened_tip([opened], [], HS_ADOPTIONS)["block_no"] == 313
    assert chaos.haskell_reopened_tip([opened], HS_ADOPTIONS[:1], HS_ADOPTIONS)["block_no"] == 313


def test_haskell_log_tip_is_the_last_adoption() -> None:
    assert chaos.haskell_log_tip(HS_ADOPTIONS) == {"slot": 9126, "hash": TIP_H, "block_no": 313}
    assert chaos.haskell_log_tip(HS_ADOPTIONS[:1])["block_no"] == 312
    assert chaos.haskell_log_tip(["not json at all"]) is None


def test_the_script_keeps_both_nodes_adoption_lines(tmp_path: Path) -> None:
    script = REPO / "infra" / "devnet" / "scripts" / "killcycle.sh"
    m = re.search(r"^ADOPTION_LINES='([^']*)'", script.read_text(), re.M)
    assert m is not None
    rx = re.compile(m.group(1))
    vibe = '{"kind": "TraceAddBlockEvent.AddedToCurrentChain", "hash": "aa"}'
    other = _hs("ChainDB.AddBlockEvent.AddedBlockToQueue", {"kind": "AddedBlockToQueue"})
    assert [bool(rx.search(x)) for x in [vibe, *HS_ADOPTIONS[:2], other]] == [True] * 3 + [False]


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"cut": "died"}, "died before the cut"),
        ({"running_at_cut": False}, "not running"),
        ({"check": {"verdict": "fail", "details": {}}}, "check failed"),
        ({"check": {"verdict": "error"}}, "checker error"),
        ({"unclean_traced": False}, "LastShutdownUnclean"),
        ({"restart_to_resync_s": None}, "no resync"),
    ],
)
def test_report_fails_each_cycle_rule(change: dict, reason: str) -> None:
    r = build_report([_cycle(1, **change)], FINAL_OK, {"cycles": 1})
    assert r["ok"] is False
    assert any(reason in f["reason"] for f in r["failures"]), r["failures"]


def test_report_fails_the_run_rules() -> None:
    assert build_report([_cycle(1)], FINAL_OK, {"cycles": 2})["ok"] is False  # one cycle short
    not_conv = build_report(
        [_cycle(1)], {"converged": False, "running_at_end": True}, {"cycles": 1}
    )
    assert not_conv["ok"] is False
    stopped = build_report(
        [_cycle(1)], {"converged": True, "running_at_end": False}, {"cycles": 1}
    )
    assert stopped["ok"] is False
    aborted = build_report(
        [_cycle(1)], FINAL_OK, {"cycles": 1, "aborted_exit": 1, "abort_reason": "x"}
    )
    assert aborted["ok"] is False and any("aborted" in f["reason"] for f in aborted["failures"])


def test_cycle_and_report_commands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    check = tmp_path / "check.json"
    check.write_text(json.dumps({"verdict": "pass", "lost_adopted": 1}))
    lz = tmp_path / "lazyfs.log"
    lz.write_text(LAZYFS_LOG)
    resync = tmp_path / "resync.json"
    resync.write_text(
        json.dumps({"vibe_tip": {"slot": 9, "hash": "aa", "block_no": 3}, "via": "probe"})
    )
    tip = json.dumps({"slot": 5, "hash": "bb", "block_no": 2})
    args = [
        "cycle", "--cycle", "1", "--sleep", "12.5", "--cut-class", "volatile-block",
        "--cut", "fault", "--kill-at", "2026-12-25T00:00:00.000Z", "--exit-code", "137",
        "--running-at-cut", "1", "--tip-before", tip, "--resync-bar", tip,
        "--lazyfs-log", str(lz), "--check", str(check), "--check-rc", "0",
        "--unclean-traced", "1", "--resync-s", "8.0", "--resync", str(resync),
    ]  # fmt: skip
    assert chaos.main(args) == 0
    line = json.loads(capsys.readouterr().out)
    assert line["lazyfs"]["unsynced_bytes"] == 8123 and line["unclean_traced"] is True
    assert line["check"]["details"]["lost_adopted"] == 1
    assert line["tip_before_cut"]["block_no"] == 2 and line["restart_to_resync_s"] == 8.0
    assert line["reopened_tip"] is None and line["restored_behind_cut_by"] is None
    # vibe: the killcheck's restored tip; Haskell: its own OpenedDB line.
    check.write_text(
        json.dumps({"verdict": "pass", "restored_tip": {"slot": 4, "hash": "cc", "block_no": 1}})
    )
    assert chaos.main(args) == 0
    assert json.loads(capsys.readouterr().out)["restored_behind_cut_by"] == 1
    opened, adopted = tmp_path / "opened.log", tmp_path / "adoptions.log"
    opened.write_text(
        _hs(
            "ChainDB.OpenEvent.OpenedDB",
            {"tip": {"kind": "BlockPoint", "headerHash": TIP_H, "slot": 9126}},
        )
        + "\n"
    )
    adopted.write_text("\n".join(HS_ADOPTIONS) + "\n")
    hs_tip = json.dumps({"slot": 9130, "hash": "dd", "block_no": 316})
    hs_args = [*args, "--opened", str(opened), "--adoptions", str(adopted)]
    hs_args[hs_args.index(tip)] = hs_tip
    assert chaos.main(hs_args) == 0
    hs = json.loads(capsys.readouterr().out)
    assert hs["reopened_tip"]["block_no"] == 313 and hs["restored_behind_cut_by"] == 3
    assert hs["behind_from"] == "probe" and hs["tip_at_kill"] is None
    # The tip the trace ended on at the kill wins over the probe taken before
    # arming: two blocks adopted while the fault waited count (VNODE-806).
    at_kill = json.dumps({"slot": 9170, "hash": "ee", "block_no": 318})
    assert chaos.main([*hs_args, "--tip-at-kill", at_kill]) == 0
    hs = json.loads(capsys.readouterr().out)
    assert hs["behind_from"] == "kill" and hs["restored_behind_cut_by"] == 5
    assert hs["tip_before_cut"]["block_no"] == 316
    assert chaos.main([*hs_args, "--tip-at-kill", "null"]) == 0
    assert json.loads(capsys.readouterr().out)["restored_behind_cut_by"] == 3
    # The other nodes' lines number a reopened tip the node's own do not.
    adopted.write_text(HS_ADOPTIONS[0] + "\n")
    chain = tmp_path / "chain.log"
    chain.write_text("\n".join(HS_ADOPTIONS) + "\n")
    assert chaos.main([*hs_args, "--chain-lines", str(chain)]) == 0
    assert json.loads(capsys.readouterr().out)["reopened_tip"]["block_no"] == 313
    cycles = tmp_path / "cycles.jsonl"
    cycles.write_text(json.dumps(line) + "\n")
    final = tmp_path / "final.json"
    final.write_text(json.dumps(FINAL_OK))
    out = tmp_path / "report.json"
    rc = chaos.main(
        ["report", "--cycles", str(cycles), "--final", str(final), "--out", str(out)]
        + ["--param", "cycles=1", "--param", "seed=5"]
    )
    capsys.readouterr()
    assert rc == 0 and json.loads(out.read_text())["seed"] == 5


def test_node_tip_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    probe = tmp_path / "probe.json"
    tip = {"slot": 10, "hash": "cd" * 32, "block_no": 4}
    probe.write_text(json.dumps({"tips": {"haskell-relay": tip, "haskell-node-1": None}}))
    assert chaos.main(["node-tip", "--probe", str(probe), "--node", "haskell-relay"]) == 0
    assert json.loads(capsys.readouterr().out) == tip
    assert chaos.main(["node-tip", "--probe", str(probe), "--node", "haskell-node-1"]) == 0
    assert json.loads(capsys.readouterr().out) is None


# ---- the script, dry run --------------------------------------------------


def _dry_run(tmp_path: Path, **env: str) -> subprocess.CompletedProcess[str]:
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    marker = tmp_path / "docker-was-called"
    (fake / "docker").write_text(f"#!/bin/sh\ntouch {marker}\nexit 1\n")
    (fake / "docker").chmod(0o755)
    full = {"PATH": f"{fake}:/usr/bin:/bin", "DRY_RUN": "1", "PYTHON": sys.executable, **env}
    proc = subprocess.run(
        ["bash", str(SCRIPT)], env=full, capture_output=True, text=True, timeout=60, cwd="/"
    )
    assert not marker.exists(), "the dry run called docker"
    return proc


@pytest.mark.parametrize("service", ["haskell-relay", "vibe-relay"])
def test_dry_run_prints_the_power_loss_schedule(tmp_path: Path, service: str) -> None:
    proc = _dry_run(tmp_path, MODE="power-loss", SERVICE=service, SEED="11", CYCLES="6")
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    got = [
        (float(m.group(1)), m.group(2))
        for m in re.finditer(r"^cycle \d+ sleep (\S+) class (\S+)$", out, re.M)
    ]
    assert got == power_loss_schedule(11, 6, 10, 60)
    assert "-f infra/devnet/chaos/docker-compose.chaos.yml" in out and "--profile chaos" in out
    assert f".powerloss-{service}/" in out
    assert out.count("docker kill --signal=KILL") == 6
    targeted = sum(c != "timed" for _, c in got)
    assert out.count("lazyfs-ctl crash write ") == targeted
    assert out.count("lazyfs-ctl report") == 6 - targeted
    if service == "vibe-relay":
        assert "-m vibe.tools.devnet.killcheck --mode power-loss" in out
        assert "Node started: receive, serve and chainsel threads" in out
        # the base image first: the chaos vibe image is built FROM it
        base_build = "docker compose -f infra/devnet/docker-compose.yml -p"
        assert out.index(base_build) < out.index("chaos/docker-compose.chaos.yml")
    else:
        assert "vibe-devnet-init:11.2.4 -m vibe.tools.oracle.chaos census --db /vol/db" in out
        assert "Node started" not in out  # no vibe startup guard for Haskell
    assert again_equal(tmp_path, out, service)


def again_equal(tmp_path: Path, out: str, service: str) -> bool:
    again = _dry_run(tmp_path, MODE="power-loss", SERVICE=service, SEED="11", CYCLES="6")
    return again.stdout == out


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"MODE": "power-loss", "SERVICE": "vibe-uv-standin"}, "not allowed in power-loss"),
        ({"MODE": "power-loss", "SERVICE": "haskell-node-1"}, "not allowed"),
        ({"MODE": "process-kill", "SERVICE": "haskell-relay"}, "not allowed in process-kill"),
        ({"MODE": "power-loss", "SIGNAL": "TERM"}, "KILL only"),
        ({"MODE": "power-cut"}, "MODE must be"),
        ({"MODE": "power-loss", "WEIGHTS": "bogus=1"}, "bad power-loss schedule"),
    ],
)
def test_dry_run_refusals(tmp_path: Path, env: dict, message: str) -> None:
    proc = _dry_run(tmp_path, SEED="1", CYCLES="2", **env)
    assert proc.returncode == 2 and message in proc.stderr, proc.stderr


def test_process_kill_dry_run_is_unchanged(tmp_path: Path) -> None:
    proc = _dry_run(tmp_path, SEED="9001", CYCLES="3")
    assert proc.returncode == 0, proc.stderr
    assert "chaos" not in proc.stdout and ".killcycle/" in proc.stdout


# ---- compose override -----------------------------------------------------


def _merged() -> dict:
    base = yaml.safe_load((DEVNET / "docker-compose.yml").read_text())
    over = yaml.safe_load((CHAOS / "docker-compose.chaos.yml").read_text())
    return {"base": base["services"], "over": over["services"], "volumes": over["volumes"]}


def test_override_keeps_both_relays_keyless_on_lazyfs() -> None:
    m = _merged()
    base_relay = m["base"]["vibe-relay"]
    for name in ("vibe-relay", "haskell-relay"):
        s = m["over"][name]
        argv = [*s["entrypoint"], *s["command"]]
        assert not any(str(a).startswith(("--shelley-", "--byron-", "--bulk-")) for a in argv)
        assert not any("pools-keys" in str(a) or ".skey" in str(a) for a in argv)
        assert s["entrypoint"][0] == "/usr/local/bin/lazyfs-run"
        assert s["command"][s["command"].index("--database-path") + 1] == "/lazy/db"
        assert s["command"][s["command"].index("--socket-path") + 1] == "/data/node.socket"
        assert s["command"][s["command"].index("--topology") + 1] == (
            "/env/node-data/node3/topology.json"
        )
        assert s["devices"] == ["/dev/fuse:/dev/fuse"] and s["cap_add"] == ["SYS_ADMIN"]
        assert s["security_opt"] == ["apparmor=vibe-devnet-lazyfs"]
        assert "privileged" not in s
        assert s["environment"]["LAZYFS_ROOT"] == "/data"
        assert s["environment"]["LAZYFS_MOUNT"] == "/lazy"
    vibe = m["over"]["vibe-relay"]
    # The base relay's flags with only the database path moved; its volume kept.
    assert [a if a != "/lazy/db" else "/data/db" for a in vibe["command"]] == base_relay["command"]
    assert "volumes" not in vibe and "relay:/data" in base_relay["volumes"]
    assert vibe["environment"]["VIBE_TRACE_ADD_BLOCK"] == "1"
    assert vibe["build"]["target"] == "vibe"
    hs = m["over"]["haskell-relay"]
    assert hs["profiles"] == ["chaos"] and hs["restart"] == "no"
    assert hs["volumes"] == ["env:/env:ro", "haskell-relay:/data"]
    assert hs["build"]["target"] == "haskell" and "haskell-relay" in m["volumes"]
    assert hs["command"] == vibe["command"]  # the same role and flags as vibe-relay


def test_chaos_image_pins_its_sources() -> None:
    text = (CHAOS / "Dockerfile").read_text()
    for pin in (
        "3edad01aa936b81fed9bd64e47e725fc5ef6c977",  # LazyFS
        "dcfe39a783a94e8d52c885e5883a6fbb21529019",  # toml11 v3.7.1
        "76fb40d95455f249bd70824ecfcae7a8f0930fa3",  # spdlog v1.10.0
        "debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979",
    ):
        assert pin in text
    assert "FETCHCONTENT_FULLY_DISCONNECTED=ON" in text
    # the base digest is the Haskell oracle's
    assert (
        text.count("faa19aad") == 1
        and "faa19aad" in (REPO / "infra/haskell-oracle/Dockerfile").read_text()
    )


def test_chaos_scripts_syntax() -> None:
    for script in ("lazyfs-run", "lazyfs-ctl"):
        subprocess.run(["sh", "-n", str(CHAOS / script)], check=True)
        if shutil.which("shellcheck"):
            subprocess.run(["shellcheck", str(CHAOS / script)], check=True)
    assert "@FIFO@" in (CHAOS / "lazyfs.toml").read_text()
    assert "apply_eviction=false" in (CHAOS / "lazyfs.toml").read_text()


def test_compose_override_validates() -> None:
    if shutil.which("docker") is None:
        pytest.skip("docker is not installed")
    probe = subprocess.run(["docker", "compose", "version"], capture_output=True, timeout=30)
    if probe.returncode != 0:
        pytest.skip("docker compose is not available")
    subprocess.run(
        ["docker", "compose", "-f", str(DEVNET / "docker-compose.yml")]
        + ["-f", str(CHAOS / "docker-compose.chaos.yml"), "-p", "vibe-pl-check"]
        + ["--profile", "vibe-relay", "--profile", "chaos", "config", "-q"],
        check=True,
        timeout=60,
    )


def test_last_shutdown_unclean_is_traced_by_both_nodes() -> None:
    """The harness greps ``LastShutdownUnclean``: Haskell's machine form is
    ``"kind": "LastShutdownUnclean"`` (namespace ChainDB.LastShutdownUnclean),
    vibe's warning names ``TraceLastShutdownUnclean``.
    """
    assert "'LastShutdownUnclean'" in SCRIPT.read_text()
    hs = REPO / "vendor/ouroboros-consensus/tracing/Ouroboros/Consensus/Tracing/ChainDB.hs"
    if hs.exists():
        assert '"kind" .= String "LastShutdownUnclean"' in hs.read_text()
    vibe = REPO / "packages/vibe-cardano/src/vibe/cardano/node/recovery.py"
    assert "TraceLastShutdownUnclean" in vibe.read_text()


def test_the_apparmor_profile_allows_only_the_lazyfs_mount() -> None:
    """The narrow profile the chaos relays run under (Elder, 2026-12-25;
    installed 2026-12-26) is docker-default minus its blanket ``deny mount``: every mount
    rule it has is a FUSE mount on the compose file's ``LAZYFS_MOUNT``.
    """
    text = (CHAOS / "apparmor" / "vibe-devnet-lazyfs").read_text()
    rules = [
        ln.strip() for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")
    ]
    assert "profile vibe-devnet-lazyfs flags=(attach_disconnected,mediate_deleted) {" in rules
    over = yaml.safe_load((CHAOS / "docker-compose.chaos.yml").read_text())
    target = over["x-lazyfs"]["environment"]["LAZYFS_MOUNT"].rstrip("/") + "/"
    mounts = [r for r in rules if r.split()[0].rstrip(",") == "mount"]
    assert len(mounts) == 2
    for rule in mounts:
        assert rule.startswith(("mount fstype=fuse.lazyfs ", "mount fstype=fuse ")), rule
        assert "options in (rw, nosuid, nodev)" in rule, rule
        assert rule.endswith(f"-> {target},"), rule
    assert "deny mount," not in rules
    assert not any(
        r.split()[0].rstrip(",") in ("pivot_root", "remount", "change_profile") for r in rules
    )
    # docker-default's /proc and /sys write denials are all still there.
    assert sum(r.startswith("deny @{PROC}") for r in rules) == 6
    assert sum(r.startswith("deny /sys/") for r in rules) == 8


def test_no_devnet_compose_file_runs_unconfined() -> None:
    """There is no unconfined fallback (Elder, 2026-12-26): the chaos relays run
    under the installed vibe-devnet-lazyfs profile, and no compose file in the
    devnet tree names ``apparmor=unconfined`` or ``privileged``.
    """
    files = sorted((REPO / "infra/devnet").rglob("docker-compose*.yml"))
    assert CHAOS / "docker-compose.chaos.yml" in files
    for f in files:
        doc = yaml.safe_load(f.read_text()) or {}
        blocks = [doc.get("x-lazyfs") or {}, *(doc.get("services") or {}).values()]
        for svc in blocks:
            opts = [str(o).replace(" ", "") for o in svc.get("security_opt") or []]
            assert not any(o in ("apparmor=unconfined", "apparmor:unconfined") for o in opts), f
            assert not svc.get("privileged"), f
