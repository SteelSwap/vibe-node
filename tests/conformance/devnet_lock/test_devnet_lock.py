"""The devnet lock's two slots (m7.0.6b, VNODE-642), checked without Docker or the host.

``infra/devnet/lib/host-run.sh`` runs against a temporary lock directory with
the stubs of ``conftest.py`` (docker, ssh, and flock and timeout where the
machine has none). Checked:

* a long and a short run hold their locks at once; a second run in the same
  slot queues (or gives up with ``--no-wait``);
* ``--exclusive`` takes the long lock, then the short lock, holds both, and
  a short run arriving meanwhile queues;
* the short slot refuses a ``--duration`` over its limit and a raised
  ``VIBE_DEVNET_SHORT_MAX``, and stops a command that overruns (TERM, then
  KILL), then tears down as after any exit;
* each slot's sweep and teardown leave the other slot's containers, volumes,
  networks and run directories alone, and so does the m7.0.6 host-run.sh
  (``recorded/host-run.m7.0.6.sh``, what other branches ship for weeks);
* the short slot never builds or pulls: a missing image fails fast;
* ``VIBE_DEVNET_PREFLIGHT`` refuses a run with its message and frees the lock;
* a default long run is unchanged: the same docker calls and HOLDER as the
  m7.0.6 host-run.sh, and the same ssh commands from devnet-run.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from devnet_lock.harness import (
    HOST_RUN,
    LEGACY_DEVNET_RUN,
    LEGACY_HOST_RUN,
    REPO,
    SHIM,
    Host,
    install_stubs,
    wait_for,
)

pytestmark = pytest.mark.unit

# git blob IDs of infra/devnet/lib/host-run.sh and infra/devnet/devnet-run on
# main before the short slot (main at 7ed5554b), as `git rev-parse
# <commit>:<path>` prints them. The recorded copies must be exactly those.
LEGACY_HOST_RUN_BLOB = "7891e51252b66534c4e175cd389a8fcdcd267215"
LEGACY_DEVNET_RUN_BLOB = "fff3a4f42f0d74fec1ae63d760d9a9425eb60106"


def blob_id(path: Path) -> str:
    return subprocess.run(
        ["git", "hash-object", "--no-filters", str(path)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def held(host: Host, slot: str, project: str) -> bool:
    return f"project={project}" in host.holder(slot)


def queued(host: Host, slot: str, project: str) -> bool:
    return f" project={project}\n" in host.queue(slot)


def old(path: Path, minutes: int = 30) -> None:
    t = time.time() - minutes * 60
    os.utime(path, (t, t))


# -- the recorded m7.0.6 scripts ----------------------------------------------


def test_recorded_scripts_are_main_before_the_short_slot():
    assert blob_id(LEGACY_HOST_RUN) == LEGACY_HOST_RUN_BLOB
    assert blob_id(LEGACY_DEVNET_RUN) == LEGACY_DEVNET_RUN_BLOB


def test_scripts_parse():
    for script in (HOST_RUN, SHIM, REPO / "infra/devnet/devnet-run"):
        subprocess.run(["bash", "-n", str(script)], check=True)
        if shutil.which("shellcheck"):
            subprocess.run(["shellcheck", "-S", "warning", str(script)], check=True)


def test_slot_prefixes_do_not_overlap():
    """Neither prefix is a prefix of the other, and the short one does not match
    the m7.0.6 sweep pattern '^vibe-devnet-'.
    """
    text = HOST_RUN.read_text()
    long_p = re.search(r'^LONG_PREFIX="([^"]+)"', text, re.M).group(1)
    short_p = re.search(r'^SHORT_PREFIX="([^"]+)"', text, re.M).group(1)
    assert long_p == "vibe-devnet-"
    assert not short_p.startswith(long_p) and not long_p.startswith(short_p)
    assert "grep '^vibe-devnet-'" in LEGACY_HOST_RUN.read_text()
    assert not re.match("^vibe-devnet-", short_p + "x")


# -- two slots, queueing ------------------------------------------------------


def test_long_and_short_run_at_once(host: Host):
    long_run = host.start("long")
    long_run.wait_started()
    short_run = host.start("short")
    short_run.wait_started()
    assert held(host, "long", long_run.project)
    assert held(host, "short", short_run.project)
    assert "slot=short" in host.holder("short") and "slot=" not in host.holder("long")
    short_run.release()
    out = short_run.finish()
    assert short_run.rc == 0, out
    assert host.owns(short_run.project) == {"containers": [], "volumes": [], "networks": []}
    assert not short_run.run_dir.exists()
    # The long run and its devnet are untouched by the short run's sweeps.
    assert long_run.proc.poll() is None
    assert all(host.owns(long_run.project).values())
    assert long_run.run_dir.exists()
    long_run.release()
    assert long_run.finish() and long_run.rc == 0
    assert host.holder("long") == "" and host.holder("short") == ""


@pytest.mark.parametrize("slot", ["long", "short"])
def test_same_slot_queues(host: Host, slot: str):
    first = host.start(slot)
    first.wait_started()
    second = host.start(slot)
    wait_for(lambda: queued(host, slot, second.project), "the second run to queue")
    assert not second.started()
    first.release()
    second.wait_started()
    assert held(host, slot, second.project)
    assert not queued(host, slot, second.project)
    second.release()
    assert "queued; waiting for the lock" in second.finish() and second.rc == 0
    assert first.finish() and first.rc == 0


@pytest.mark.parametrize("slot", ["long", "short"])
def test_no_wait_gives_up(host: Host, slot: str):
    first = host.start(slot)
    first.wait_started()
    second = host.start(slot, nowait=True)
    out = second.finish()
    assert second.rc == 75, out
    assert "--no-wait: giving up" in out
    assert not second.run_dir.exists()
    assert held(host, slot, first.project)


# -- --exclusive --------------------------------------------------------------


def test_exclusive_takes_long_then_short_and_holds_both(host: Host):
    short_run = host.start("short")
    short_run.wait_started()
    excl = host.start("long", exclusive=True)
    # It has the long lock and waits for the short one.
    wait_for(
        lambda: queued(host, "short", excl.project), "the exclusive run to queue on the short slot"
    )
    assert held(host, "long", excl.project) and "slot=exclusive" in host.holder("long")
    assert not excl.started()
    # Meanwhile a long run queues on the long lock.
    long_run = host.start("long")
    wait_for(lambda: queued(host, "long", long_run.project), "the long run to queue")
    short_run.release()
    excl.wait_started()
    assert held(host, "long", excl.project) and held(host, "short", excl.project)
    # A short run arriving now queues too.
    late = host.start("short")
    wait_for(lambda: queued(host, "short", late.project), "the late short run to queue")
    assert not late.started() and not long_run.started()
    excl.release()
    out = excl.finish()
    assert excl.rc == 0, out
    assert out.index("devnet lock acquired") < out.index("devnet short-slot lock acquired")
    late.wait_started()
    long_run.wait_started()
    late.release()
    long_run.release()
    assert late.finish() and late.rc == 0
    assert long_run.finish() and long_run.rc == 0


def test_exclusive_refused_on_the_short_slot(host: Host):
    run = host.start("short", exclusive=True)
    out = run.finish()
    assert run.rc == 2 and "--exclusive is a long-slot run" in out
    assert not (host.dir / "short" / "LOCK").exists()


# -- the short slot's limit ---------------------------------------------------


@pytest.mark.parametrize(
    ("duration", "env", "message"),
    [
        ("16m", {}, "over the short slot's limit of 900s"),
        ("901s", {}, "over the short slot's limit of 900s"),
        ("1h", {}, "over the short slot's limit of 900s"),
        ("2m", {"VIBE_DEVNET_SHORT_MAX": "60"}, "over the short slot's limit of 60s"),
        ("10m", {"VIBE_DEVNET_SHORT_MAX": "1000"}, "at most 900"),
        ("soon", {}, "is not a duration"),
    ],
)
def test_short_slot_refuses_long_durations(
    host: Host, duration: str, env: dict[str, str], message: str
):
    run = host.start("short", duration=duration, env=env)
    out = run.finish()
    assert run.rc == 2, out
    assert message in out
    assert not run.run_dir.exists()
    # Refused before any lock was touched.
    assert not (host.dir / "short" / "LOCK").exists() and host.calls() == []


@pytest.mark.parametrize("duration", ["15m", "900s", "900", "14m59s"])
def test_short_slot_accepts_up_to_the_limit(host: Host, duration: str):
    run = host.start("short", duration=duration, command=["true"])
    out = run.finish()
    assert run.rc == 0, out
    assert "limit 900s" in out


def test_short_slot_overrun_is_killed_and_torn_down(host: Host):
    long_run = host.start("long")
    long_run.wait_started()
    # The command ignores TERM, so only the KILL after the grace stops it.
    stubborn = [
        "sh",
        "-c",
        'trap "" TERM; docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT" up -d haskell-node-1'
        ' && touch "$SIGNALS/$PROJECT.started" && while :; do sleep 0.05; done',
    ]
    t0 = time.monotonic()
    run = host.start(
        "short",
        duration="2s",
        command=stubborn,
        env={"VIBE_DEVNET_SHORT_MAX": "2", "VIBE_DEVNET_SHORT_GRACE": "1"},
    )
    run.wait_started()
    assert all(host.owns(run.project).values())
    out = run.finish(timeout=20)
    elapsed = time.monotonic() - t0
    assert run.rc not in (0, None), out
    assert "limit of 2s was reached" in out
    assert f"tearing down {run.project}" in out
    assert 2 <= elapsed < 15
    assert host.owns(run.project) == {"containers": [], "volumes": [], "networks": []}
    assert not run.run_dir.exists() and host.holder("short") == ""
    # The long run goes on, devnet intact.
    assert long_run.proc.poll() is None and all(host.owns(long_run.project).values())
    # The slot is free again.
    again = host.start("short", command=["true"], nowait=True)
    assert again.finish() and again.rc == 0


# -- slot-scoped sweeps -------------------------------------------------------


def stale(host: Host) -> dict[str, tuple[str, Path]]:
    """A dead run of each slot: resources and an old, unqueued run directory."""
    out = {}
    for slot in ("long", "short"):
        project = host.project(slot, "dead")
        host.add_resources(project)
        run_dir = host.ship(slot, project)
        old(run_dir)
        out[slot] = (project, run_dir)
    return out


@pytest.mark.parametrize(("slot", "other"), [("long", "short"), ("short", "long")])
def test_each_slot_sweeps_only_its_own(host: Host, slot: str, other: str):
    dead = stale(host)
    run = host.start(slot, command=["true"])
    assert run.finish() and run.rc == 0
    mine, theirs = dead[slot], dead[other]
    assert host.owns(mine[0]) == {"containers": [], "volumes": [], "networks": []}
    assert not mine[1].exists()
    assert all(host.owns(theirs[0]).values()) and theirs[1].exists()


def test_exclusive_sweeps_both(host: Host):
    dead = stale(host)
    run = host.start("long", exclusive=True, command=["true"])
    assert run.finish() and run.rc == 0
    for project, run_dir in dead.values():
        assert not any(host.owns(project).values()) and not run_dir.exists()


def test_m7_0_6_host_run_spares_a_running_short_devnet(host: Host):
    """The m7.0.6 host-run.sh (what branches made before the short slot ship):
    its start sweep and teardown must not touch a short run in progress, nor a
    short-slot run directory, even an old one.
    """
    short_run = host.start("short")
    short_run.wait_started()
    parked = host.ship("short", host.project("short", "parked"))
    old(parked)
    host.add_resources(parked.name)
    legacy = host.start("long", host_run=LEGACY_HOST_RUN, legacy=True)
    legacy.wait_started()
    legacy.release()
    out = legacy.finish()
    assert legacy.rc == 0, out
    assert "released the lock" in out
    for project, run_dir in ((short_run.project, short_run.run_dir), (parked.name, parked)):
        assert all(host.owns(project).values()), project
        assert run_dir.exists()
    assert held(host, "short", short_run.project) and short_run.proc.poll() is None
    short_run.release()
    assert short_run.finish() and short_run.rc == 0


def test_short_sweep_spares_a_running_long_devnet(host: Host):
    long_run = host.start("long")
    long_run.wait_started()
    run = host.start("short", command=["true"])
    assert run.finish() and run.rc == 0
    assert all(host.owns(long_run.project).values()) and long_run.run_dir.exists()
    assert long_run.proc.poll() is None


# -- no builds in the short slot ----------------------------------------------


def test_short_slot_fails_fast_without_the_pinned_image(host: Host):
    host.put("images", [])
    run = host.start("short", command=["true"])
    out = run.finish()
    assert run.rc == 1 and "the short slot never builds" in out, out
    assert not any(c[:1] == ["buildx"] for c in host.calls())
    assert host.holder("short") == ""
    # The long slot builds (here: tries to, and then stops on the missing pin).
    long_run = host.start("long", command=["true"])
    assert long_run.finish() and long_run.rc == 1
    assert any(c[:1] == ["buildx"] for c in host.calls())


def shim(host: Host, *args: str) -> subprocess.CompletedProcess[str]:
    env = host.env(
        VIBE_DEVNET_REAL_DOCKER=str(host.bin / "docker"),
        PROJECT="vibe-devshort-x",
        COMPOSE_PROJECT_NAME="vibe-devshort-x",
    )
    return subprocess.run(["bash", str(SHIM), *args], env=env, capture_output=True, text=True)


@pytest.mark.parametrize(
    "args",
    [
        ["build", "."],
        ["buildx", "build", "."],
        ["builder", "prune"],
        ["pull", "busybox"],
        ["image", "pull", "busybox"],
        ["image", "build", "."],
        ["run", "--pull", "always", "busybox"],
        ["compose", "-p", "vibe-devshort-x", "pull"],
        ["compose", "-p", "vibe-devshort-x", "up", "--build", "-d"],
        ["compose", "-p", "vibe-devshort-x", "up", "--pull", "always", "-d"],
        ["compose", "-p", "vibe-devshort-x", "build", "vibe-node"],
        ["compose", "-p", "vibe-devshort-x", "up", "-d", "vibe-node"],
    ],
)
def test_short_slot_docker_refuses_builds_and_pulls(host: Host, args: list[str]):
    r = shim(host, *args)
    assert r.returncode == 3, (r.stdout, r.stderr)
    assert "builds and pulls go through a long-slot run" in r.stderr
    # At most the image checks reached docker: no build, pull, up or run.
    assert all(c[:2] == ["image", "inspect"] or "config" in c for c in host.calls()), host.calls()


def test_short_slot_docker_uses_present_images_only(host: Host):
    assert shim(host, "compose", "-p", "vibe-devshort-x", "build", "devnet-init").returncode == 0
    r = shim(host, "compose", "-p", "vibe-devshort-x", "up", "-d", "haskell-node-1")
    assert r.returncode == 0, r.stderr
    assert f"= sha256:{'ab' * 32}" in r.stderr and "not rebuilt" in r.stderr
    assert (
        shim(
            host,
            "compose",
            "-p",
            "vibe-devshort-x",
            "run",
            "--rm",
            "--no-deps",
            "--entrypoint",
            "cat",
            "probe",
            "/x",
        ).returncode
        == 0
    )
    assert (
        shim(
            host, "run", "--rm", "--name", "vibe-devshort-x-a", "vibe-devnet-init:11.2.4", "true"
        ).returncode
        == 0
    )
    assert shim(host, "ps").returncode == 0
    calls = host.calls()
    assert [
        "compose",
        "-p",
        "vibe-devshort-x",
        "up",
        "--no-build",
        "--pull",
        "never",
        "-d",
        "haskell-node-1",
    ] in calls
    assert [
        "compose",
        "-p",
        "vibe-devshort-x",
        "run",
        "--pull",
        "never",
        "--rm",
        "--no-deps",
        "--entrypoint",
        "cat",
        "probe",
        "/x",
    ] in calls
    assert [
        "run",
        "--pull=never",
        "--rm",
        "--name",
        "vibe-devshort-x-a",
        "vibe-devnet-init:11.2.4",
        "true",
    ] in calls
    assert not any(c[:1] in (["build"], ["buildx"]) or c[2:3] == ["build"] for c in calls)


# -- the preflight hook -------------------------------------------------------


def test_failing_preflight_refuses_and_frees_the_lock(host: Host):
    run = host.start("short", env={"VIBE_DEVNET_PREFLIGHT": "echo host is busy; exit 4"})
    out = run.finish()
    assert run.rc == 1, out
    assert "preflight refused the run: host is busy" in out
    assert not run.started() and host.holder("short") == "" and not run.run_dir.exists()
    ok = host.start(
        "short", command=["true"], nowait=True, env={"VIBE_DEVNET_PREFLIGHT": "echo fine"}
    )
    out = ok.finish()
    assert ok.rc == 0 and "devnet-run: preflight ok" in out and "fine" not in out, out


def test_preflight_sees_the_slot(host: Host):
    run = host.start(
        "long", command=["true"], env={"VIBE_DEVNET_PREFLIGHT": 'test "$VIBE_DEVNET_SLOT" = long'}
    )
    assert run.finish() and run.rc == 0


# -- the long slot, unchanged -------------------------------------------------


def normalise(text: str, project: str, root: Path) -> str:
    text = text.replace(project, "<project>").replace(str(root), "<dir>")
    return re.sub(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", "<utc>", text)


def test_default_long_run_matches_m7_0_6(tmp_path: Path):
    """The same docker calls, HOLDER and QUEUE lines as main's host-run.sh."""
    seen = []
    for name, script, legacy in (("legacy", LEGACY_HOST_RUN, True), ("new", HOST_RUN, False)):
        host = Host(tmp_path / name)
        first = host.start("long", host_run=script, legacy=legacy)
        first.wait_started()
        holder = normalise(host.holder("long"), first.project, host.root)
        second = host.start("long", host_run=script, legacy=legacy, command=["true"])
        wait_for(lambda h=host, p=second.project: queued(h, "long", p), "queue")
        queue = normalise(host.queue("long"), second.project, host.root)
        calls_before = len(host.calls())
        first.release()
        out1, out2 = first.finish(), second.finish()
        assert first.rc == 0 and second.rc == 0, (out1, out2)
        calls = [
            normalise(json.dumps(c), first.project, host.root) for c in host.calls()[:calls_before]
        ]
        assert not (host.dir / "short").exists()
        seen.append((holder, queue, calls, normalise(out1, first.project, host.root)))
    assert seen[0] == seen[1]


def make_repo(root: Path, devnet_run: Path) -> Path:
    """A minimal repo with the files devnet-run reads and its two shipped submodules."""

    def git(cwd: Path, *args: str) -> str:
        env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
        }
        return subprocess.run(
            ["git", "-c", "init.defaultBranch=work", *args],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    repo = root / "repo"
    (repo / "infra/devnet/lib").mkdir(parents=True)
    git(repo, "init", "-q")
    shutil.copy(devnet_run, repo / "infra/devnet/devnet-run")
    (repo / "infra/devnet/devnet-run").chmod(0o755)
    shutil.copy(HOST_RUN, repo / "infra/devnet/lib/host-run.sh")
    git(repo, "add", "infra")
    for sub in ("vendor/libsodium-iog", "vendor/uplc"):
        (repo / sub).mkdir(parents=True)
        git(repo / sub, "init", "-q")
        (repo / sub / "README").write_text(sub)
        git(repo / sub, "add", "README")
        git(repo / sub, "commit", "-q", "-m", "sub")
        sha = git(repo / sub, "rev-parse", "HEAD")
        git(repo, "update-index", "--add", "--cacheinfo", f"160000,{sha},{sub}")
    git(repo, "commit", "-q", "-m", "tree")
    return repo


def devnet_run(
    tmp_path: Path, script: Path, *args: str, name: str = "repo"
) -> tuple[int, str, list[dict]]:
    root = tmp_path / name
    root.mkdir()
    repo = make_repo(root, script)
    bin_dir = root / "bin"
    install_stubs(bin_dir)
    log = root / "ssh.jsonl"
    env = {k: v for k, v in os.environ.items() if not k.startswith("VIBE_DEVNET_")}
    env.update(
        PATH=f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        STUB_SSH_LOG=str(log),
        VIBE_DEVNET_CONFIG=str(root / "absent.env"),
        VIBE_DEVNET_HOST="devnet-host",
        VIBE_DEVNET_SESSION="lane-x",
    )
    r = subprocess.run(
        [str(repo / "infra/devnet/devnet-run"), *args],
        env=env,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return r.returncode, r.stdout + r.stderr, calls


RUN_ID = re.compile(r"\d{8}t\d{6}-[0-9a-f]{4}|(?<=work@)[0-9a-f]{12}|(?<=commit )[0-9a-f]{12}")


def test_devnet_run_default_is_unchanged(tmp_path: Path):
    args = ("--purpose", "smoke", "--duration", "25m")
    rc_old, out_old, old_calls = devnet_run(tmp_path, LEGACY_DEVNET_RUN, *args, name="old")
    rc_new, out_new, new_calls = devnet_run(
        tmp_path, REPO / "infra/devnet/devnet-run", *args, name="new"
    )
    assert rc_old == rc_new == 0, (out_old, out_new)
    assert len(new_calls) == 2 and new_calls[0]["stdin_bytes"] > 0
    strip = lambda calls: [RUN_ID.sub("<id>", json.dumps(c["argv"])) for c in calls]  # noqa: E731
    assert strip(old_calls) == strip(new_calls)
    assert RUN_ID.sub("<id>", out_old) == RUN_ID.sub("<id>", out_new)


def test_devnet_run_short_slot(tmp_path: Path):
    rc, out, calls = devnet_run(
        tmp_path,
        REPO / "infra/devnet/devnet-run",
        "--slot",
        "short",
        "--purpose",
        "quick",
        "--duration",
        "10m",
    )
    assert rc == 0, out
    assert "project vibe-devshort-lane-x-" in out and "short slot" in out
    ship, run = (c["argv"][-1] for c in calls)
    assert '"$d/short/runs/vibe-devshort-lane-x-' in ship
    assert "env VIBE_DEVNET_SLOT=short VIBE_DEVNET_EXCLUSIVE=0 bash" in run
    assert "/short/runs/vibe-devshort-lane-x-" in run


def test_devnet_run_exclusive(tmp_path: Path):
    rc, out, calls = devnet_run(
        tmp_path,
        REPO / "infra/devnet/devnet-run",
        "--exclusive",
        "--purpose",
        "soak",
        "--duration",
        "6h",
    )
    assert rc == 0, out
    assert "project vibe-devnet-lane-x-" in out and "exclusive (both slots)" in out
    assert "env VIBE_DEVNET_SLOT=long VIBE_DEVNET_EXCLUSIVE=1 bash" in calls[1]["argv"][-1]


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (("--slot", "short", "--exclusive"), "--exclusive takes both slots"),
        (("--slot", "medium"), "bad --slot medium"),
    ],
)
def test_devnet_run_refuses(tmp_path: Path, args: tuple[str, ...], message: str):
    rc, out, calls = devnet_run(
        tmp_path, REPO / "infra/devnet/devnet-run", *args, "--purpose", "x", "--duration", "5m"
    )
    assert rc == 2 and message in out and calls == []


def test_devnet_run_short_slot_needs_a_tree_that_has_it(tmp_path: Path):
    """--slot short with --ref of a tree whose host-run.sh predates the slots."""
    root = tmp_path / "r"
    root.mkdir()
    repo = make_repo(root, REPO / "infra/devnet/devnet-run")
    shutil.copy(LEGACY_HOST_RUN, repo / "infra/devnet/lib/host-run.sh")
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "commit",
            "-qam",
            "old",
        ],
        cwd=repo,
        check=True,
    )
    bin_dir = root / "bin"
    install_stubs(bin_dir)
    env = {k: v for k, v in os.environ.items() if not k.startswith("VIBE_DEVNET_")}
    env.update(
        PATH=f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        STUB_SSH_LOG=str(root / "ssh.jsonl"),
        VIBE_DEVNET_CONFIG=str(root / "absent.env"),
        VIBE_DEVNET_HOST="devnet-host",
    )
    r = subprocess.run(
        [
            str(repo / "infra/devnet/devnet-run"),
            "--slot",
            "short",
            "--purpose",
            "x",
            "--duration",
            "5m",
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    assert r.returncode == 2 and "predates the short slot" in r.stderr
    assert not (root / "ssh.jsonl").exists()


# -- adversarial review (m7.0.6b) ---------------------------------------------


def test_short_slot_grace_cannot_stretch_the_limit(host: Host):
    """A long VIBE_DEVNET_SHORT_GRACE would let a command that ignores TERM run
    far past the limit; the grace has a ceiling too.
    """
    run = host.start("short", command=["true"], env={"VIBE_DEVNET_SHORT_GRACE": "86400"})
    out = run.finish()
    assert run.rc == 2 and "VIBE_DEVNET_SHORT_GRACE=86400" in out, out
    assert host.calls() == []


FD_OPEN = 'if {{ true >&{fd}; }} 2>/dev/null; then echo "fd {fd} open"; exit 9; fi'


@pytest.mark.parametrize("slot", ["long", "short"])
def test_preflight_and_short_command_do_not_hold_a_lock(host: Host, slot: str):
    """The preflight never inherits a lock descriptor, nor does a short-slot
    command: a process that leaves the command's process group must not keep
    the short slot locked once the run is over.
    """
    check = f"{FD_OPEN.format(fd=7)}; {FD_OPEN.format(fd=9)}"
    env = {"VIBE_DEVNET_PREFLIGHT": check}
    command = ["true"] if slot == "long" else ["bash", "-c", check]
    run = host.start(slot, command=command, env=env)
    out = run.finish()
    assert run.rc == 0 and "fd 7 open" not in out and "fd 9 open" not in out, out


def test_a_daemon_left_by_a_short_run_does_not_keep_the_slot(host: Host, tmp_path: Path):
    pid_file = tmp_path / "daemon.pid"
    daemon = (
        "import os, subprocess, sys\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'],"
        " start_new_session=True, close_fds=False, stdin=subprocess.DEVNULL,"
        " stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        f"open({str(pid_file)!r}, 'w').write(str(p.pid))\n"
    )
    run = host.start("short", command=[sys.executable, "-c", daemon])
    try:
        assert run.finish() and run.rc == 0, run.out
        nxt = host.start("short", command=["true"], nowait=True)
        out = nxt.finish()
        assert nxt.rc == 0, out
    finally:
        if pid_file.exists():
            try:
                os.kill(int(pid_file.read_text()), 9)
            except ProcessLookupError:
                pass


def test_preflight_output_stays_off_the_console_on_success(host: Host):
    """The console is what results files are excerpted from; a private hook's
    output must not reach it unless it refuses the run.
    """
    run = host.start(
        "short", command=["true"], env={"VIBE_DEVNET_PREFLIGHT": "echo private-host-detail"}
    )
    out = run.finish()
    assert run.rc == 0 and "devnet-run: preflight ok" in out, out
    assert "private-host-detail" not in out


def test_short_slot_preflight_is_bounded(host: Host):
    t0 = time.monotonic()
    run = host.start(
        "short",
        command=["true"],
        duration="2s",
        env={
            "VIBE_DEVNET_PREFLIGHT": "sleep 60",
            "VIBE_DEVNET_SHORT_MAX": "2",
            "VIBE_DEVNET_SHORT_GRACE": "1",
        },
    )
    out = run.finish(timeout=30)
    assert run.rc == 1 and "preflight refused the run" in out, out
    assert time.monotonic() - t0 < 20
    assert host.holder("short") == ""


def test_devnet_run_preflight_needs_a_tree_that_has_it(tmp_path: Path):
    """A preflight set in the private config must not be skipped silently by
    a --ref whose host-run.sh predates the hook.
    """
    root = tmp_path / "r"
    root.mkdir()
    repo = make_repo(root, REPO / "infra/devnet/devnet-run")
    shutil.copy(LEGACY_HOST_RUN, repo / "infra/devnet/lib/host-run.sh")
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qam", "o"],
        cwd=repo,
        check=True,
    )
    bin_dir = root / "bin"
    install_stubs(bin_dir)
    env = {k: v for k, v in os.environ.items() if not k.startswith("VIBE_DEVNET_")}
    env.update(
        PATH=f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        STUB_SSH_LOG=str(root / "ssh.jsonl"),
        VIBE_DEVNET_CONFIG=str(root / "absent.env"),
        VIBE_DEVNET_HOST="devnet-host",
        VIBE_DEVNET_PREFLIGHT="true",
    )
    r = subprocess.run(
        [str(repo / "infra/devnet/devnet-run"), "--purpose", "x", "--duration", "5m"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert r.returncode == 2 and "predates VIBE_DEVNET_PREFLIGHT" in r.stderr, r.stderr
    assert not (root / "ssh.jsonl").exists()


def project_shim(host: Host, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    e = host.env(
        VIBE_DEVNET_REAL_DOCKER=str(host.bin / "docker"),
        PROJECT="vibe-devshort-x",
        COMPOSE_PROJECT_NAME="vibe-devshort-x",
    )
    e.update(env)
    return subprocess.run(["bash", str(SHIM), *args], env=e, capture_output=True, text=True)


@pytest.mark.parametrize(
    ("args", "env"),
    [
        (["--context", "other", "build", "."], {}),
        (["-H", "unix:///x.sock", "pull", "busybox"], {}),
        (["--log-level", "debug", "buildx", "build", "."], {}),
        (["compose", "watch"], {}),
        (["compose", "up", "--watch"], {}),
        (["compose", "up", "-w", "-d"], {}),
        # Another compose project escapes the run's teardown.
        (["compose", "-p", "vibe-devnet-other", "up", "-d", "haskell-node-1"], {}),
        (["compose", "--project-name=other", "up", "-d", "haskell-node-1"], {}),
        (["compose", "up", "-d", "haskell-node-1"], {"COMPOSE_PROJECT_NAME": "other"}),
        # A container outside the project outlives the limit and the teardown.
        (["run", "-d", "--name", "free", "vibe-devnet-init:11.2.4", "sleep", "1d"], {}),
        (["run", "-d", "--name=vibe-devnet-x", "vibe-devnet-init:11.2.4", "true"], {}),
        (["container", "create", "--name", "free", "vibe-devnet-init:11.2.4"], {}),
    ],
)
def test_short_slot_docker_refuses_escapes(host: Host, args: list[str], env: dict[str, str]):
    r = project_shim(host, *args, **env)
    assert r.returncode == 3, (r.stdout, r.stderr)
    assert all(c[:2] == ["image", "inspect"] or "config" in c for c in host.calls()), host.calls()


def test_short_slot_docker_names_its_containers_after_the_project(host: Host):
    assert project_shim(host, "run", "-d", "vibe-devnet-init:11.2.4", "sleep", "1").returncode == 0
    assert (
        project_shim(
            host, "run", "--rm", "--name", "vibe-devshort-x-check", "vibe-devnet-init:11.2.4"
        ).returncode
        == 0
    )
    assert project_shim(host, "compose", "-p", "vibe-devshort-x", "ps").returncode == 0
    assert project_shim(host, "--version").returncode == 0
    runs = [c for c in host.calls() if c[:1] == ["run"]]
    assert re.fullmatch(r"vibe-devshort-x-run-\d+-\d+", runs[0][runs[0].index("--name") + 1])
    assert runs[1][runs[1].index("--name") + 1] == "vibe-devshort-x-check"


def test_sweeps_with_overlapping_names(host: Host):
    """Names that look like the other slot's, and run directories filed under
    the wrong slot: each sweep removes only its own prefix, never prunes.
    """
    foreign = ["vibe-devnetx-1", "xvibe-devnet-1", "vibe-devshortx-1", "other-vibe-devshort-1"]
    long_like = ["vibe-devnet-short-1-svc-1", "vibe-devnet-devshort-1-svc-1"]
    short_like = ["vibe-devshort-devnet-1-svc-1", "vibe-devshort-vibe-devnet-1-svc-1"]
    for kind in ("containers", "volumes", "networks"):
        host.put(kind, foreign + long_like + short_like)
    misfiled = [
        host.dir / "runs" / "vibe-devshort-old",
        host.dir / "short" / "runs" / "vibe-devnet-old",
        host.dir / "runs" / "other-old",
    ]
    for d in misfiled:
        d.mkdir(parents=True)
        old(d)
    run = host.start("short", command=["true"])
    assert run.finish() and run.rc == 0, run.out
    for kind in ("containers", "volumes", "networks"):
        assert host.names(kind) == foreign + long_like, kind
    run = host.start("long", command=["true"])
    assert run.finish() and run.rc == 0, run.out
    for kind in ("containers", "volumes", "networks"):
        assert host.names(kind) == foreign, kind
    assert all(d.exists() for d in misfiled)
    assert not any("prune" in c for c in host.calls())


def waiting_flock(run) -> bool:
    """The run's queued flock has started (exec'd, not just forked)."""
    out = subprocess.run(
        ["ps", "-ww", "-o", "args=", "-g", str(run.proc.pid)], capture_output=True, text=True
    ).stdout
    return any(re.search(r"flock 7$", line.strip()) for line in out.splitlines())


@pytest.mark.parametrize(
    ("sig", "group"),
    [
        (signal.SIGTERM, False),
        (signal.SIGTERM, True),
        (signal.SIGKILL, False),
        (signal.SIGKILL, True),
    ],
)
def test_exclusive_dying_while_it_waits_frees_the_long_lock(host: Host, sig: int, group: bool):
    """An exclusive run holds the long lock and waits for the short one. If it
    dies there, the long lock is free at once: no deadlock, and nobody waits on
    a dead run. A TERM to the run alone (not its process group) must act at
    once, not when the short lock comes; on TERM the run also leaves the short
    queue and clears the long HOLDER. A KILL cannot be trapped, so a stale
    QUEUE line is all it leaves.
    """
    short_run = host.start("short")
    short_run.wait_started()
    excl = host.start("long", exclusive=True)
    wait_for(lambda: queued(host, "short", excl.project), "the exclusive run to queue")
    wait_for(lambda: waiting_flock(excl), "the exclusive run to wait on the short lock")
    time.sleep(0.3)  # into bash's wait, past the fork
    if group:
        os.killpg(excl.proc.pid, sig)
    else:
        os.kill(excl.proc.pid, sig)
    # wait, not finish: after a KILL of the run alone its waiting flock still
    # has the console pipe open until it gets the short lock.
    excl.proc.wait(timeout=10)
    nxt = host.start("long", command=["true"], nowait=True)
    out = nxt.finish()
    assert nxt.rc == 0, out
    if sig == signal.SIGTERM:
        assert not queued(host, "short", excl.project)
        assert not excl.run_dir.exists()
        assert excl.rc == 130
    assert held(host, "short", short_run.project)
    short_run.release()
    assert short_run.finish() and short_run.rc == 0


def test_a_signal_after_the_waiting_flock_died_still_leaves_the_queue(host: Host):
    """A TERM to the whole process group can kill the waiting flock before bash
    acts on its own TERM. ``leave_queue`` then finds that job already dead, and
    its ``kill`` fails. Under ``set -e`` that failure must not end the run
    before it leaves the queue, frees the long lock and removes its run dir.
    (CI hit this through ``killpg``; here the order is forced: the run is
    stopped, its flock killed, then TERM and CONT.)
    """
    short_run = host.start("short")
    short_run.wait_started()
    excl = host.start("long", exclusive=True)
    wait_for(lambda: queued(host, "short", excl.project), "the exclusive run to queue")
    wait_for(lambda: waiting_flock(excl), "the exclusive run to wait on the short lock")
    time.sleep(0.3)  # into bash's wait, past the fork
    out = subprocess.run(
        ["ps", "-ww", "-o", "pid=,args=", "-g", str(excl.proc.pid)], capture_output=True, text=True
    ).stdout
    flock_pid = next(
        int(line.split()[0]) for line in out.splitlines() if re.search(r"flock 7$", line.strip())
    )
    os.kill(excl.proc.pid, signal.SIGSTOP)
    try:
        os.kill(flock_pid, signal.SIGKILL)
        time.sleep(0.2)
        os.kill(excl.proc.pid, signal.SIGTERM)
    finally:
        os.kill(excl.proc.pid, signal.SIGCONT)
    excl.proc.wait(timeout=10)
    nxt = host.start("long", command=["true"], nowait=True)
    out = nxt.finish()
    assert nxt.rc == 0, out
    assert excl.proc.returncode == 130
    assert not queued(host, "short", excl.project)
    assert not excl.run_dir.exists()
    assert held(host, "short", short_run.project)
    short_run.release()
    assert short_run.finish() and short_run.rc == 0


def test_a_detached_container_of_a_short_run_is_torn_down(host: Host):
    """A `docker run -d` from a short-slot command: the wrapper names it after the
    project, so the teardown's sweep removes it with the run's devnet.
    """
    long_run = host.start("long")
    long_run.wait_started()
    run = host.start(
        "short",
        command=["sh", "-c", "docker run -d vibe-devnet-init:11.2.4 sleep 1d"],
    )
    out = run.finish()
    assert run.rc == 0, out
    started = [c for c in host.calls() if c[:1] == ["run"]]
    assert started and started[0][started[0].index("--name") + 1].startswith(run.project + "-")
    assert not any(n.startswith("vibe-devshort-") for n in host.names("containers"))
    assert all(host.owns(long_run.project).values())
