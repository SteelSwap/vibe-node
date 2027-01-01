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
* a default long run is unchanged apart from the image tags: the same docker
  calls and HOLDER as the m7.0.6 host-run.sh, and the same ssh commands from
  devnet-run, once the revision lines, the image reads and
  VIBE_DEVNET_REVISION are left out;
* follow-ups: an exclusive run's command and host-run.sh's docker clients do
  not inherit the short lock (fd 7); a long build tags ``<repo>:<commit12>``
  and labels the revision; ``--require-image-commit`` refuses a short run
  whose images do not carry the shipped commit; retention keeps the 5 newest
  per-commit tags and nothing else is touched;
* adversarial review: the label check follows a repo-built image however it
  is named and through plain ``docker run``; the short slot cannot tag, load,
  import or commit; a queued run is always named in QUEUE or HOLDER; a
  refused untag changes nothing else; docker clients hold no QUEUE.lock;
* follow-ups part 2: no long-slot command, docker client or other program
  host-run.sh starts holds a lock descriptor (only its own shell does), so a
  process a long command leaves behind does not keep the long slot; the
  init image is labelled, tagged ``:<commit12>`` and trimmed like the other
  two, keeping ``:11.2.4``; the short slot cannot remove images, prune or
  scale.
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
    env = host.short_env("vibe-devshort-x")
    return subprocess.run(["bash", str(SHIM), *args], env=env, capture_output=True, text=True)


@pytest.mark.parametrize(
    "args",
    [
        ["build", "."],
        ["buildx", "build", "."],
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
        "--label",
        "com.docker.compose.project=vibe-devshort-x",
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


# What the image tags (m7.0.6b follow-up) add to every run: a revision line per
# repo-built image, and the image reads behind it.
IMAGE_LINE = re.compile(
    r"^devnet-run: vibe-devnet-(?:vibe-node|tests):\S+ (?:=|is not on the host).*\n", re.M
)


# What follow-ups part 3 adds to a long run's teardown: the dangling count.
DANGLING_LINE = re.compile(
    r"^devnet-run: \d+ untagged vibe-devnet-\* images on the host .*\n", re.M
)


def image_read(call: list[str]) -> bool:
    return call[:2] == ["image", "inspect"] and call[-1].startswith(
        ("vibe-devnet-vibe-node:", "vibe-devnet-tests:")
    )


def test_default_long_run_matches_m7_0_6(tmp_path: Path):
    """The same docker calls, HOLDER and QUEUE lines as main's host-run.sh."""
    seen, fd9 = [], {}
    # The command notes, off the console and outside docker, whether it got
    # the long lock's descriptor.
    command = [
        "sh",
        "-c",
        'if { true >&9; } 2>/dev/null; then touch "$SIGNALS/$PROJECT.fd9"; fi'
        ' && docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT" up -d haskell-node-1'
        ' && touch "$SIGNALS/$PROJECT.started"'
        ' && while [ ! -e "$SIGNALS/$PROJECT.release" ]; do sleep 0.05; done',
    ]
    for name, script, legacy in (("legacy", LEGACY_HOST_RUN, True), ("new", HOST_RUN, False)):
        host = Host(tmp_path / name)
        first = host.start("long", host_run=script, legacy=legacy, command=command)
        first.wait_started()
        fd9[name] = (host.signals / f"{first.project}.fd9").exists()
        holder = normalise(host.holder("long"), first.project, host.root)
        second = host.start("long", host_run=script, legacy=legacy, command=["true"])
        wait_for(lambda h=host, p=second.project: queued(h, "long", p), "queue")
        queue = normalise(host.queue("long"), second.project, host.root)
        calls_before = len(host.calls())
        first.release()
        out1, out2 = first.finish(), second.finish()
        assert first.rc == 0 and second.rc == 0, (out1, out2)
        calls = [
            normalise(json.dumps(c), first.project, host.root)
            for c in host.calls()[:calls_before]
            if not image_read(c)
        ]
        assert not (host.dir / "short").exists()
        out1 = DANGLING_LINE.sub("", IMAGE_LINE.sub("", out1))
        # The other documented change: the log path is shown under
        # $VIBE_DEVNET_DIR, not as the expanded lock directory.
        out1 = out1.replace("logs in $VIBE_DEVNET_DIR/", f"logs in {host.dir}/")
        seen.append((holder, queue, calls, normalise(out1, first.project, host.root)))
    assert seen[0] == seen[1]
    # The one change in what the command gets (follow-ups part 2, decision A):
    # main's long command inherits the long lock (fd 9); this one does not.
    assert fd9 == {"legacy": True, "new": False}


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
    # The two additions: the shipped commit, for the image labels and tags, and
    # ssh's LogLevel=ERROR (no "Connection to <host> closed." on the console).
    revision = re.compile(r"env VIBE_DEVNET_REVISION=[0-9a-f]{40} (?=bash )")
    assert revision.search(new_calls[1]["argv"][-1]), new_calls[1]
    quiet = '"-o", "LogLevel=ERROR", '
    assert all(quiet in json.dumps(c["argv"]) for c in new_calls), new_calls
    strip = lambda calls: [  # noqa: E731
        RUN_ID.sub("<id>", revision.sub("", json.dumps(c["argv"]).replace(quiet, "")))
        for c in calls
    ]
    assert strip(old_calls) == strip(new_calls)
    assert RUN_ID.sub("<id>", out_old) == RUN_ID.sub("<id>", out_new)


def test_devnet_run_keeps_the_host_name_off_the_console(tmp_path: Path):
    """``ssh -tt`` prints "Connection to <host> closed." at log level INFO
    (OpenSSH clientloop). Both ssh calls run at LogLevel=ERROR, which drops that
    line and keeps real errors, so a pasted console never names the host.
    """
    rc, out, calls = devnet_run(
        tmp_path, REPO / "infra/devnet/devnet-run", "--purpose", "smoke", "--duration", "5m"
    )
    assert rc == 0, out
    assert len(calls) == 2
    for c in calls:
        argv = c["argv"]
        assert "LogLevel=ERROR" in argv and argv[argv.index("LogLevel=ERROR") - 1] == "-o", argv


@pytest.mark.parametrize("profile", ["conway-k10", "conway-k5"])
def test_devnet_run_profiles(tmp_path: Path, profile: str):
    """M7.0.6d: ``conway-k10`` (k = 10, f = 0.1) is a named profile like
    ``conway``; it reaches the host as host-run.sh's PROFILE argument. A name
    init_env.py does not know is refused before anything is shipped.
    """
    rc, out, calls = devnet_run(
        tmp_path, REPO / "infra/devnet/devnet-run",
        "--purpose", "p2", "--duration", "5m", "--profile", profile,
    )  # fmt: skip
    if profile == "conway-k10":
        assert rc == 0, out
        assert len(calls) == 2 and f" {profile} " in calls[1]["argv"][-1], calls
    else:
        assert rc == 2 and f"bad --profile {profile}" in out and calls == [], out


@pytest.mark.parametrize("slot", ["long", "short"])
def test_the_log_path_is_printed_under_the_lock_dir_setting(host: Host, slot: str):
    """The teardown names the log as ``$VIBE_DEVNET_DIR/...``, never the expanded
    lock directory, which on a real host is under a home directory.
    """
    if slot == "short":
        other = host.start("long")
        other.wait_started()
    run = host.start(slot, command=["true"])
    out = run.finish()
    assert run.rc == 0, out
    rel = "/logs/" if slot == "long" else "/short/logs/"
    assert f"logs in $VIBE_DEVNET_DIR{rel}{run.project}.log" in out, out
    assert str(host.dir) not in out.split("released the lock")[-1]
    if slot == "short":
        other.release()
        assert other.finish() and other.rc == 0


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
    assert re.search(
        r"env VIBE_DEVNET_REVISION=[0-9a-f]{40} VIBE_DEVNET_SLOT=short VIBE_DEVNET_EXCLUSIVE=0 bash",
        run,
    ), run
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
    assert "VIBE_DEVNET_SLOT=long VIBE_DEVNET_EXCLUSIVE=1 bash" in calls[1]["argv"][-1]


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
    e = host.short_env("vibe-devshort-x", **env)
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
        # compose's hidden --workdir takes a value: past it, the subcommand
        # and the project are still found.
        (["compose", "--workdir", ".", "up", "--build", "-d"], {}),
        (["compose", "--workdir", ".", "-p", "other", "up", "-d", "haskell-node-1"], {}),
        (["compose", "--workdir", ".", "watch"], {}),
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


# -- m7.0.6b follow-up: an exclusive run's descriptors --------------------------


def spawn_daemon(pid_file: Path) -> list[str]:
    """A command that leaves a process outside its process group, with every
    descriptor the command inherited (close_fds=False), and records its PID.
    """
    daemon = (
        "import subprocess, sys\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'],"
        " start_new_session=True, close_fds=False, stdin=subprocess.DEVNULL,"
        " stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        f"open({str(pid_file)!r}, 'w').write(str(p.pid))\n"
    )
    return [sys.executable, "-c", daemon]


def kill_pid_file(pid_file: Path) -> None:
    if pid_file.exists():
        try:
            os.kill(int(pid_file.read_text()), signal.SIGKILL)
        except ProcessLookupError:
            pass


def test_a_daemon_left_by_an_exclusive_run_does_not_keep_the_short_slot(
    host: Host, tmp_path: Path
):
    """An exclusive run holds the short lock on fd 7; its command must not
    inherit it, or a process that outlives the run blocks every short run
    after it.
    """
    pid_file = tmp_path / "daemon.pid"
    run = host.start("long", exclusive=True, command=spawn_daemon(pid_file))
    try:
        out = run.finish()
        assert run.rc == 0, out
        assert pid_file.exists()
        nxt = host.start("short", command=["true"], nowait=True)
        out = nxt.finish()
        assert nxt.rc == 0, out
        assert "--no-wait: giving up" not in out
    finally:
        kill_pid_file(pid_file)


@pytest.mark.parametrize("exclusive", [False, True])
def test_a_long_command_inherits_no_lock_descriptor(host: Host, exclusive: bool):
    """Neither the long lock (fd 9) nor the short lock (fd 7) nor a QUEUE.lock
    (fd 8) reaches a long-slot command, plain or exclusive (decision A of the
    follow-ups, part 2; on main the command still inherits fd 9).
    """
    probe = "; ".join(
        f'if {{ true >&{fd}; }} 2>/dev/null; then echo "fd {fd} open"; else echo "fd {fd} closed"; fi'
        for fd in (7, 8, 9)
    )
    run = host.start("long", exclusive=exclusive, command=["bash", "-c", probe])
    out = run.finish()
    assert run.rc == 0, out
    assert "fd 7 closed" in out and "fd 8 closed" in out and "fd 9 closed" in out, out


@pytest.mark.parametrize("slot", ["exclusive", "short"])
def test_host_run_docker_calls_do_not_hold_the_short_lock(host: Host, slot: str):
    """Every docker call host-run.sh makes while it holds the short lock (the
    sweeps, the image checks, the teardown) runs without fd 7, so a docker
    client left behind by a killed run cannot keep the short slot locked.
    """
    run = host.start(
        "long" if slot == "exclusive" else "short",
        exclusive=slot == "exclusive",
        command=["true"],
    )
    out = run.finish()
    assert run.rc == 0, out
    seen = host.fds()
    assert seen and all(not c["fds"]["7"] for c in seen), [c for c in seen if c["fds"]["7"]]


# -- m7.0.6b follow-up: per-commit image tags -----------------------------------

REV = "0123456789abcdef0123456789abcdef01234567"
REV12 = REV[:12]
OTHER_REV = "fedcba9876543210fedcba9876543210fedcba98"
REPOS = ("vibe-devnet-vibe-node", "vibe-devnet-tests")
BUILD = [
    "docker",
    "compose",
    "-f",
    "infra/devnet/docker-compose.yml",
    "--profile",
    "vibe",
    "--profile",
    "tests",
    "build",
    "vibe-node",
    "devnet-tests",
]


def ident(n: int) -> str:
    return f"sha256:{n:064x}"


def created(n: int) -> str:
    return f"2026-12-{n:02d}T10:00:00.5Z"


def test_compose_labels_and_tags_the_repo_built_images():
    """Every compose service that builds one of the two repo-built images
    labels it with the shipped revision and takes its tag from
    VIBE_DEVNET_IMAGE_TAG (default local), so the short slot can run the
    per-commit tag.
    """
    text = (REPO / "infra/devnet/docker-compose.yml").read_text()
    services = re.split(r"\n  (?=[a-z][a-z0-9-]*:\n)", text.split("\nservices:\n", 1)[1])
    seen = {}
    for block in services:
        name = block.split(":", 1)[0].strip()
        m = re.search(r"\n    image: (vibe-devnet-(?:vibe-node|tests)):(\S+)", block)
        if not m:
            continue
        seen[name] = m.group(1)
        assert m.group(2) == "${VIBE_DEVNET_IMAGE_TAG:-local}", name
        if "\n    build:" in block:
            assert (
                "\n      labels:\n        org.opencontainers.image.revision:"
                " ${VIBE_DEVNET_REVISION:-}\n" in block
            ), name
    assert seen == {
        "vibe-node": "vibe-devnet-vibe-node",
        "devnet-tests": "vibe-devnet-tests",
        "vibe-uv-standin": "vibe-devnet-tests",
        "vibe-relay": "vibe-devnet-vibe-node",
    }


def test_a_long_build_tags_the_commit_and_labels_the_revision(host: Host):
    run = host.start("long", command=BUILD, env={"VIBE_DEVNET_REVISION": REV})
    out = run.finish()
    assert run.rc == 0, out
    images, meta = host.images(), host.meta()
    for repo in REPOS:
        local = images[f"{repo}:local"]
        assert images[f"{repo}:{REV12}"] == local
        assert meta[local]["revision"] == REV
        assert ["tag", f"{repo}:local", f"{repo}:{REV12}"] in host.calls()
        assert f"{repo}:local is not on the host" in out
        assert f"tagged {repo}:{REV12} (revision {REV})" in out
    # The tags come after the command, in the teardown, under the long lock.
    assert out.index(f"tagged {REPOS[0]}") < out.index("released the lock")


def test_a_long_run_without_a_build_tags_nothing(host: Host):
    host.add_image("vibe-devnet-vibe-node:local", ident(1), created(1), OTHER_REV)
    run = host.start("long", command=["true"], env={"VIBE_DEVNET_REVISION": REV})
    out = run.finish()
    assert run.rc == 0, out
    assert not any(c[:1] == ["tag"] for c in host.calls())
    assert (
        f"vibe-devnet-vibe-node:local = {ident(1)[:19]} revision {OTHER_REV}"
        f" (not the shipped commit {REV12})" in out
    )
    assert "vibe-devnet-tests:local is not on the host" in out


def test_every_run_prints_the_revision_of_its_images(host: Host):
    host.add_image("vibe-devnet-vibe-node:local", ident(1), created(1), REV)
    host.add_image("vibe-devnet-tests:local", ident(2), created(2), "")
    run = host.start("short", command=["true"], env={"VIBE_DEVNET_REVISION": REV})
    out = run.finish()
    assert run.rc == 0, out
    lines = out.splitlines()
    pinned = next(i for i, line in enumerate(lines) if "(pinned)" in line)
    assert lines[pinned + 1] == (
        f"devnet-run: vibe-devnet-vibe-node:local = {ident(1)[:19]} revision {REV}"
        " (the shipped commit)"
    )
    assert lines[pinned + 2] == (
        f"devnet-run: vibe-devnet-tests:local = {ident(2)[:19]} revision unlabelled"
        f" (not the shipped commit {REV12})"
    )
    assert "<no value>" not in out


REQUIRE = {"VIBE_DEVNET_REVISION": REV, "VIBE_DEVNET_REQUIRE_IMAGE_COMMIT": "1"}
# A short command that shows which images compose resolves, through the wrapper.
SHOW_IMAGES = [
    "sh",
    "-c",
    'docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT" --profile vibe'
    " --profile tests config --images vibe-node devnet-tests"
    ' && docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT" --profile vibe'
    " up -d vibe-node",
]


@pytest.mark.parametrize(
    ("images", "message"),
    [
        ({}, f"vibe-devnet-vibe-node:{REV12} is not on the host"),
        (
            {"vibe-devnet-vibe-node": OTHER_REV, "vibe-devnet-tests": REV},
            f"vibe-devnet-vibe-node:{REV12} carries revision {OTHER_REV}",
        ),
        (
            {"vibe-devnet-vibe-node": REV, "vibe-devnet-tests": ""},
            f"vibe-devnet-tests:{REV12} carries revision unlabelled",
        ),
    ],
)
def test_require_image_commit_refuses_a_mismatch_at_once(
    host: Host, images: dict[str, str], message: str
):
    for n, (repo, rev) in enumerate(images.items(), 1):
        host.add_image(f"{repo}:{REV12}", ident(n), created(n), rev)
    # Also a :local of the right revision: the check is on the tag that runs.
    host.add_image("vibe-devnet-vibe-node:local", ident(9), created(9), REV)
    t0 = time.monotonic()
    run = host.start("short", command=SHOW_IMAGES, env=REQUIRE)
    out = run.finish()
    assert run.rc == 2, out
    assert message in out
    assert f"run a long-slot build of commit {REV12} first" in out
    assert time.monotonic() - t0 < 20  # a bound for loaded machines; no lock is the real check
    # Refused before any lock, sweep or command.
    assert not (host.dir / "short" / "LOCK").exists()
    assert not run.run_dir.exists() and not run.started()
    assert all(c[:2] == ["image", "inspect"] for c in host.calls()), host.calls()


def test_require_image_commit_runs_on_a_match(host: Host):
    for n, repo in enumerate(REPOS, 1):
        host.add_image(f"{repo}:{REV12}", ident(n), created(n), REV)
    host.add_image("vibe-devnet-vibe-node:local", ident(9), created(9), OTHER_REV)
    command = [
        "sh",
        "-c",
        f'cat "{host.dir}/short/HOLDER" > "$SIGNALS/$PROJECT.holder"; ' + SHOW_IMAGES[2],
    ]
    run = host.start("short", command=command, env=REQUIRE)
    out = run.finish()
    assert run.rc == 0, out
    holder = (host.signals / f"{run.project}.holder").read_text()
    assert f" image={REV12} project={run.project}" in holder
    # compose resolved the per-commit tags, and the wrapper checked their label.
    assert f"vibe-devnet-tests:{REV12}\nvibe-devnet-vibe-node:{REV12}" in out
    assert f"vibe-devnet-vibe-node:{REV12} = {ident(1)} created" in out
    assert f"revision {REV} (the shipped commit)" in out
    assert "vibe-devnet-vibe-node:local" not in out


def test_without_the_opt_in_a_short_run_is_unchanged(host: Host):
    """The default: a short run uses :local, whatever revision it carries."""
    host.add_image("vibe-devnet-vibe-node:local", ident(9), created(9), OTHER_REV)
    host.add_image("vibe-devnet-tests:local", ident(8), created(8), OTHER_REV)
    run = host.start("short", command=SHOW_IMAGES, env={"VIBE_DEVNET_REVISION": REV})
    out = run.finish()
    assert run.rc == 0, out
    assert "vibe-devnet-tests:local\nvibe-devnet-vibe-node:local" in out
    assert f"(not the shipped commit {REV12})" in out
    assert " image=" not in host.holder("short")


def test_the_wrapper_checks_the_image_that_runs(host: Host):
    """With the opt-in, a command that points compose at another tag of a
    repo-built image is refused by the short-slot docker.
    """
    for n, repo in enumerate(REPOS, 1):
        host.add_image(f"{repo}:{REV12}", ident(n), created(n), REV)
    host.add_image("vibe-devnet-vibe-node:local", ident(9), created(9), OTHER_REV)
    command = ["sh", "-c", "VIBE_DEVNET_IMAGE_TAG=local " + SHOW_IMAGES[2].split(" && ")[1]]
    run = host.start("short", command=command, env=REQUIRE)
    out = run.finish()
    assert run.rc == 3, out
    assert f"vibe-devnet-vibe-node:local carries revision {OTHER_REV}" in out
    assert not any(c[:2] == ["compose", "-f"] and "up" in c for c in host.calls())


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"VIBE_DEVNET_REQUIRE_IMAGE_COMMIT": "1"}, "needs the shipped commit"),
        ({"VIBE_DEVNET_REQUIRE_IMAGE_COMMIT": "yes", "VIBE_DEVNET_REVISION": REV}, "0 or 1"),
        ({"VIBE_DEVNET_REVISION": "not-a-commit"}, "not a commit ID"),
    ],
)
def test_require_image_commit_refuses_bad_settings(host: Host, env: dict[str, str], message: str):
    run = host.start("short", command=["true"], env=env)
    out = run.finish()
    assert run.rc == 2 and message in out, out
    assert host.calls() == []


def test_require_image_commit_is_a_short_slot_setting(host: Host):
    run = host.start("long", command=["true"], env=REQUIRE)
    out = run.finish()
    assert run.rc == 2 and "short runs only" in out, out


# -- retention of the per-commit tags --------------------------------------------


def tag_of(n: int) -> str:
    return f"{n:012x}"


def rev_of(n: int) -> str:
    """A commit ID whose first 12 digits are tag_of(n)."""
    return tag_of(n) + "0" * 28


def test_retention_keeps_the_five_newest_per_commit_tags(host: Host):
    """Six older per-commit tags plus the new build: seven become the five
    newest, except a tag a queued or running short run uses. :local, other
    tags of the repo, and every other repository are left alone; no --force,
    no prune.
    """
    repo = "vibe-devnet-vibe-node"
    for n in range(1, 7):
        host.add_image(f"{repo}:{tag_of(n)}", ident(n), created(n), rev_of(n))
    host.add_image(f"{repo}:debug", ident(20), created(1))
    host.add_image(f"vibe-devnet-init:{tag_of(1)}", ident(21), created(1))
    host.add_image(f"vibe-devnet-vibe-node-x:{tag_of(1)}", ident(22), created(1))
    host.add_image(f"vibe-devnet-tests:{tag_of(1)}", ident(23), created(1))
    # The oldest tag is named by a queued short run.
    (host.dir / "short").mkdir()
    (host.dir / "short" / "QUEUE").write_text(
        f'session=s branch=b@x purpose="p" start=t duration=5m slot=short'
        f" image={tag_of(1)} project=vibe-devshort-s-1\n"
    )
    command = [*BUILD[:-1]]  # vibe-node only
    run = host.start("long", command=command, env={"VIBE_DEVNET_REVISION": REV})
    out = run.finish()
    assert run.rc == 0, out
    images = host.images()
    kept = sorted(t.rpartition(":")[2] for t in images if t.startswith(f"{repo}:"))
    assert kept == sorted([REV12, "local", "debug", *(tag_of(n) for n in (1, 4, 5, 6, 3))])
    # Tag 2 (the oldest not in use) was the one removed: 7 tags, 5 newest kept,
    # plus tag 1, in use.
    assert f"{repo}:{tag_of(2)}" not in images
    removes = [c for c in host.calls() if c[:2] == ["image", "rm"]]
    assert removes == [["image", "rm", f"{repo}:{tag_of(2)}"]]
    assert f"kept {repo}:{tag_of(1)} (in use" in out
    for other in (
        f"vibe-devnet-init:{tag_of(1)}",
        f"vibe-devnet-vibe-node-x:{tag_of(1)}",
        f"vibe-devnet-tests:{tag_of(1)}",
    ):
        assert other in images
    flat = [a for c in host.calls() for a in c]
    assert "--force" not in flat and "-f" not in [a for c in removes for a in c]
    assert not any("prune" in a for a in flat)


def test_retention_spares_the_tag_of_a_running_short_run(host: Host):
    repo = "vibe-devnet-vibe-node"
    for n in range(1, 7):
        host.add_image(f"{repo}:{tag_of(n)}", ident(n), created(n), rev_of(n))
    host.add_image(f"vibe-devnet-tests:{tag_of(1)}", ident(30), created(1), rev_of(1))
    old_rev = rev_of(1)
    short_run = host.start(
        "short",
        env={"VIBE_DEVNET_REVISION": old_rev, "VIBE_DEVNET_REQUIRE_IMAGE_COMMIT": "1"},
    )
    short_run.wait_started()
    assert f" image={tag_of(1)} " in host.holder("short")
    run = host.start("long", command=BUILD[:-1], env={"VIBE_DEVNET_REVISION": REV})
    out = run.finish()
    assert run.rc == 0, out
    images = host.images()
    assert f"{repo}:{tag_of(1)}" in images and f"{repo}:{tag_of(2)}" not in images
    short_run.release()
    assert short_run.finish() and short_run.rc == 0


def test_retention_orders_creation_times_with_offsets(host: Host):
    """Docker prints .Created with the host's local offset or in UTC (both seen
    live); the order is by the instant, not by the string.
    """
    repo = "vibe-devnet-vibe-node"
    times = {
        1: "2026-12-10T09:00:00+05:00",  # 04:00Z, the oldest
        2: "2026-12-10T04:30:00.25Z",
        3: "2026-12-10T01:45:00.5-03:00",  # 04:45:00.5Z
        4: "2026-12-10T05:00:00Z",
        5: "2026-12-10T03:00:00.123456789-03:00",  # 06:00Z
        6: "2026-12-10T06:30:00Z",
    }
    for n, t in times.items():
        host.add_image(f"{repo}:{tag_of(n)}", ident(n), t, rev_of(n))
    run = host.start("long", command=BUILD[:-1], env={"VIBE_DEVNET_REVISION": REV})
    out = run.finish()
    assert run.rc == 0, out
    removes = sorted(c[2] for c in host.calls() if c[:2] == ["image", "rm"])
    assert removes == [f"{repo}:{tag_of(1)}", f"{repo}:{tag_of(2)}"], out


def test_retention_orders_by_last_tag_time_when_creation_times_tie(host: Host):
    """Seen live: two commits whose images came from the build cache had the
    same creation time. Retention then orders by docker's last tag time.
    """
    repo = "vibe-devnet-vibe-node"
    same = "2026-12-10T05:00:00.5Z"
    # Tag times in the opposite order of the tags' names.
    for n in range(1, 7):
        host.add_image(
            f"{repo}:{tag_of(n)}",
            ident(n),
            same,
            rev_of(n),
            tagged=f"2026-12-{20 - n:02d}T00:00:00Z",
        )
    run = host.start(
        "long",
        command=BUILD[:-1],
        env={"VIBE_DEVNET_REVISION": REV, "STUB_BUILD_CREATED": same},
    )
    out = run.finish()
    assert run.rc == 0, out
    removes = sorted(c[2] for c in host.calls() if c[:2] == ["image", "rm"])
    # Tags 6 and 5 were tagged first; the new build is the newest.
    assert removes == [f"{repo}:{tag_of(5)}", f"{repo}:{tag_of(6)}"], out
    assert f"{repo}:{REV12}" in host.images()


def test_sortable_matches_the_epoch():
    """host-run.sh's sortable() against Python's own reading of the same times."""
    import datetime

    text = HOST_RUN.read_text()
    fn = text[text.index("RFC3339=") : text.index("# The per-commit tags named by a HOLDER")]
    samples = [
        "1970-01-01T00:00:00Z",
        "2000-02-29T23:59:59.999999999Z",
        "2026-12-24T03:06:01.824178845-03:00",
        "2026-12-24T06:05:16Z",
        "2027-03-01T00:00:00+14:00",
        "2100-12-31T12:00:00.5-09:30",
    ]
    script = fn + "".join(f"sortable {t}\n" for t in samples)
    out = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
    for t, line in zip(samples, out.stdout.split(), strict=True):
        whole, frac = t.split("."), ""
        base = t
        if len(whole) == 2:
            frac = re.match(r"\d+", whole[1]).group(0)
            base = whole[0] + whole[1][len(frac) :]
        epoch = int(datetime.datetime.fromisoformat(base.replace("Z", "+00:00")).timestamp())
        assert line == f"{epoch:012d}.{(frac + '0' * 9)[:9]}", (t, line)
    bad = subprocess.run(
        ["bash", "-c", fn + "sortable 'yesterday' || echo refused"],
        capture_output=True,
        text=True,
    )
    assert bad.stdout.strip() == "refused"


def test_retention_skips_a_repo_whose_times_it_cannot_read(host: Host):
    repo = "vibe-devnet-vibe-node"
    for n in range(1, 7):
        host.add_image(f"{repo}:{tag_of(n)}", ident(n), created(n), rev_of(n))
    host.add_image(f"{repo}:{tag_of(7)}", ident(7), "yesterday", rev_of(7))
    run = host.start("long", command=BUILD[:-1], env={"VIBE_DEVNET_REVISION": REV})
    out = run.finish()
    assert run.rc == 0, out
    assert "retention skipped" in out
    assert not any(c[:2] == ["image", "rm"] for c in host.calls())


# -- the short-slot docker and image reads ---------------------------------------


def test_short_slot_docker_allows_image_inspect_and_the_label_read(host: Host):
    host.add_image("vibe-devnet-tests:local", ident(5), created(5), REV)
    host.add_image("vibe-devnet-tests:bare", ident(6), created(6))
    fmt = (
        "{{.Id}} {{with .Config}}{{with .Labels}}"
        '{{with index . "org.opencontainers.image.revision"}}{{.}}{{end}}{{end}}{{end}}'
    )
    r = shim(host, "image", "inspect", "-f", fmt, "vibe-devnet-tests:local")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == f"{ident(5)} {REV}"
    r = shim(host, "image", "inspect", "-f", fmt, "vibe-devnet-tests:bare")
    assert r.returncode == 0 and r.stdout.strip() == ident(6), (r.stdout, r.stderr)
    r = shim(host, "image", "inspect", "vibe-devnet-tests:local")
    assert r.returncode == 0, r.stderr
    for args in (["build", "."], ["pull", "x"], ["image", "build", "."], ["image", "pull", "x"]):
        assert shim(host, *args).returncode == 3, args


# -- devnet-run's opt-in ----------------------------------------------------------


def test_devnet_run_passes_the_revision_and_the_opt_in(tmp_path: Path):
    rc, out, calls = devnet_run(
        tmp_path,
        REPO / "infra/devnet/devnet-run",
        "--slot",
        "short",
        "--require-image-commit",
        "--purpose",
        "q",
        "--duration",
        "5m",
    )
    assert rc == 0, out
    run = calls[1]["argv"][-1]
    assert re.search(r"VIBE_DEVNET_REVISION=[0-9a-f]{40} ", run), run
    assert "VIBE_DEVNET_REQUIRE_IMAGE_COMMIT=1 " in run
    assert "requires the images of commit" in out


def test_devnet_run_opt_in_from_the_environment(tmp_path: Path):
    """VIBE_DEVNET_REQUIRE_IMAGE_COMMIT=1 sets the opt-in for short runs and is
    ignored by long runs (a long run builds its images).
    """
    root = tmp_path / "e"
    root.mkdir()
    repo = make_repo(root, REPO / "infra/devnet/devnet-run")
    bin_dir = root / "bin"
    install_stubs(bin_dir)
    env = {k: v for k, v in os.environ.items() if not k.startswith("VIBE_DEVNET_")}
    env.update(
        PATH=f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        STUB_SSH_LOG=str(root / "ssh.jsonl"),
        VIBE_DEVNET_CONFIG=str(root / "absent.env"),
        VIBE_DEVNET_HOST="devnet-host",
        VIBE_DEVNET_REQUIRE_IMAGE_COMMIT="1",
    )
    for slot, expect in (("short", True), ("long", False)):
        (root / "ssh.jsonl").unlink(missing_ok=True)
        r = subprocess.run(
            [
                str(repo / "infra/devnet/devnet-run"),
                "--slot",
                slot,
                "--purpose",
                "x",
                "--duration",
                "5m",
            ],
            env=env,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
        )
        assert r.returncode == 0, r.stderr
        last = json.loads((root / "ssh.jsonl").read_text().splitlines()[-1])["argv"][-1]
        assert ("VIBE_DEVNET_REQUIRE_IMAGE_COMMIT=1" in last) is expect, last


def test_devnet_run_refuses_the_opt_in_for_a_long_run(tmp_path: Path):
    rc, out, calls = devnet_run(
        tmp_path,
        REPO / "infra/devnet/devnet-run",
        "--require-image-commit",
        "--purpose",
        "x",
        "--duration",
        "5m",
    )
    assert rc == 2 and "--require-image-commit is for short runs" in out and calls == []


@pytest.mark.parametrize(
    "args",
    [
        ("--slot", "short"),
        ("--slot", "short", "--require-image-commit"),
        ("--exclusive",),
    ],
)
def test_devnet_run_reads_a_large_host_run_whole(tmp_path: Path, args: tuple[str, ...]):
    """devnet-run's checks of the shipped host-run.sh must not fail on a
    SIGPIPE: `git show | grep -q` under pipefail did, intermittently, once
    host-run.sh outgrew the pipe buffer (seen in the full suite). A file
    padded far past any pipe buffer makes it certain.
    """
    root = tmp_path / "big"
    root.mkdir()
    repo = make_repo(root, REPO / "infra/devnet/devnet-run")
    big = repo / "infra/devnet/lib/host-run.sh"
    big.write_text(big.read_text() + "# padding\n" * 300_000)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qam", "b"],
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
        [str(repo / "infra/devnet/devnet-run"), *args, "--purpose", "x", "--duration", "5m"],
        env=env,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    assert r.returncode == 0, r.stderr


def test_devnet_run_opt_in_needs_a_tree_that_has_it(tmp_path: Path):
    root = tmp_path / "r"
    root.mkdir()
    repo = make_repo(root, REPO / "infra/devnet/devnet-run")
    text = (repo / "infra/devnet/lib/host-run.sh").read_text()
    (repo / "infra/devnet/lib/host-run.sh").write_text(
        text.replace("VIBE_DEVNET_REQUIRE_IMAGE_COMMIT", "VIBE_DEVNET_OLDER_SETTING")
    )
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
    )
    r = subprocess.run(
        [
            str(repo / "infra/devnet/devnet-run"),
            "--slot",
            "short",
            "--require-image-commit",
            "--purpose",
            "x",
            "--duration",
            "5m",
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    assert r.returncode == 2 and "predates --require-image-commit" in r.stderr, r.stderr
    assert not (root / "ssh.jsonl").exists()


# -- adversarial review of the follow-ups ------------------------------------------


@pytest.mark.parametrize(
    "ref",
    ["docker.io/library/{repo}:local", "{repo}:local@sha256:" + "ee" * 32],
    ids=["qualified", "digest"],
)
def test_the_wrapper_checks_a_repo_built_image_however_it_is_named(host: Host, ref: str):
    """A compose file may name a repo-built image with docker's default
    registry and namespace, or with a digest after the tag: it is still that
    image, and with the opt-in its label is checked.
    """
    for n, repo in enumerate(REPOS, 1):
        host.add_image(f"{repo}:{REV12}", ident(n), created(n), REV)
    host.add_image("vibe-devnet-vibe-node:local", ident(9), created(9), OTHER_REV)
    command = ["sh", "-c", SHOW_IMAGES[2].split(" && ")[1]]
    run = host.start("short", command=command, env={**REQUIRE, "STUB_REPO_REF": ref})
    out = run.finish()
    assert run.rc == 3, out
    assert f"carries revision {OTHER_REV}" in out
    assert not any(c[:1] == ["compose"] and "up" in c for c in host.calls())


@pytest.mark.parametrize(
    ("image", "rc"),
    [("vibe-devnet-vibe-node:local", 3), (f"vibe-devnet-vibe-node:{REV12}", 0)],
)
@pytest.mark.parametrize("head", [["run"], ["create"], ["container", "run"]])
def test_the_wrapper_checks_a_repo_built_image_of_docker_run(
    host: Host, image: str, rc: int, head: list[str]
):
    """A plain docker run/create of a repo-built image, not only compose, runs
    only the shipped commit's image when the run requires it.
    """
    for n, repo in enumerate(REPOS, 1):
        host.add_image(f"{repo}:{REV12}", ident(n), created(n), REV)
    host.add_image("vibe-devnet-vibe-node:local", ident(9), created(9), OTHER_REV)
    command = ["docker", *head, "--rm", "-e", "X=1", image, "true"]
    run = host.start("short", command=command, env=REQUIRE)
    out = run.finish()
    assert run.rc == rc, out
    ran = [c for c in host.calls() if c[: len(head)] == head]
    if rc:
        assert f"{image} carries revision {OTHER_REV}" in out
        assert ran == []
    else:
        assert len(ran) == 1


def test_without_the_opt_in_docker_run_is_unchanged(host: Host):
    host.add_image("vibe-devnet-vibe-node:local", ident(9), created(9), OTHER_REV)
    run = host.start(
        "short",
        command=["docker", "run", "--rm", "vibe-devnet-vibe-node:local", "true"],
        env={"VIBE_DEVNET_REVISION": REV},
    )
    out = run.finish()
    assert run.rc == 0, out
    assert [c for c in host.calls() if c[:1] == ["run"]][0][-2:] == [
        "vibe-devnet-vibe-node:local",
        "true",
    ]


@pytest.mark.parametrize(
    "args",
    [
        ["tag", "vibe-devnet-vibe-node:local", f"vibe-devnet-vibe-node:{REV12}"],
        ["image", "tag", "busybox", "vibe-devnet-tests:local"],
        ["load", "-i", "x.tar"],
        ["image", "load", "-i", "x.tar"],
        ["import", "x.tar", "vibe-devnet-tests:local"],
        ["image", "import", "x.tar"],
        ["commit", "c", "vibe-devnet-tests:local"],
        ["container", "commit", "c", "vibe-devnet-tests:local"],
    ],
)
def test_short_slot_docker_refuses_making_or_renaming_images(host: Host, args: list[str]):
    """The short slot uses images as they are: no tag, load, import or
    commit, which would make or rename an image (a per-commit tag, or :local,
    that another run then trusts).
    """
    r = shim(host, *args)
    assert r.returncode == 3, (r.stdout, r.stderr)
    assert (
        f"docker {' '.join(args[:2] if args[0] in ('image', 'container') else args[:1])}"
        in r.stderr
    )
    assert host.calls() == []


def test_a_queued_run_s_tag_is_never_unnamed_while_it_takes_the_lock(host: Host):
    """Retention reads QUEUE and HOLDER under the short QUEUE.lock. A queued
    run that requires its images must be named in one of them at every
    moment: leaving the queue and writing HOLDER are one edit, or retention
    could untag its images in between and the run would be refused after
    its wait.
    """
    import fcntl
    import threading

    for n, repo in enumerate(REPOS, 1):
        host.add_image(f"{repo}:{REV12}", ident(n), created(n), REV)
    first = host.start("short")
    first.wait_started()
    queued = host.start("short", env=REQUIRE)
    sd = host.dir / "short"
    wait_for(lambda: f" image={REV12} " in host.queue("short"), "the queued line")
    seen: list[bool] = []
    stop = threading.Event()

    def poll() -> None:
        with open(sd / "QUEUE.lock", "a") as lock:
            while not stop.is_set():
                fcntl.flock(lock, fcntl.LOCK_EX)
                try:
                    text = host.queue("short") + host.holder("short")
                finally:
                    fcntl.flock(lock, fcntl.LOCK_UN)
                seen.append(f" image={REV12} project={queued.project}" in text)
                time.sleep(0.001)

    t = threading.Thread(target=poll)
    t.start()
    try:
        first.release()
        assert first.finish() and first.rc == 0
        queued.wait_started()
    finally:
        stop.set()
        t.join()
    queued.release()
    out = queued.finish()
    assert queued.rc == 0, out
    assert seen and all(seen), f"{seen.count(False)} of {len(seen)} reads named neither"


def test_a_refused_untag_is_reported_and_changes_nothing_else(host: Host):
    """When docker image rm refuses a tag whose image a stopped container uses, the
    tag is kept and reported, the other old tags still go, and the run's exit
    status and lock release are as without retention.
    """
    repo = "vibe-devnet-vibe-node"
    for n in range(1, 7):
        host.add_image(f"{repo}:{tag_of(n)}", ident(n), created(n), rev_of(n))
    command = ["sh", "-c", " ".join(BUILD[:-1]) + "; exit 3"]
    run = host.start(
        "long",
        command=command,
        env={"VIBE_DEVNET_REVISION": REV, "STUB_RM_REFUSE": f"{repo}:{tag_of(1)}"},
    )
    out = run.finish()
    assert run.rc == 3, out
    assert f"kept {repo}:{tag_of(1)} (docker image rm refused: Error response from daemon:" in out
    images = host.images()
    assert f"{repo}:{tag_of(1)}" in images and f"{repo}:{tag_of(2)}" not in images
    assert "released the lock" in out and host.holder("long").strip() == ""
    nxt = host.start("long", command=["true"], nowait=True)
    assert nxt.finish() and nxt.rc == 0


@pytest.mark.parametrize("slot", ["long", "short"])
def test_host_run_docker_calls_do_not_hold_a_queue_lock(host: Host, slot: str):
    """The image checks and retention run under the short QUEUE.lock (fd 8);
    the docker clients they start do not inherit it, so one left behind by a
    killed run cannot stop every short run from queueing.
    """
    for n, repo in enumerate(REPOS, 1):
        host.add_image(f"{repo}:{REV12}", ident(n), created(n), REV)
    for n in range(1, 7):
        host.add_image(f"vibe-devnet-vibe-node:{tag_of(n)}", ident(10 + n), created(n), rev_of(n))
    if slot == "long":
        run = host.start("long", command=BUILD, env={"VIBE_DEVNET_REVISION": REV})
    else:
        run = host.start("short", command=["true"], env=REQUIRE)
    out = run.finish()
    assert run.rc == 0, out
    if slot == "long":
        assert "untagged" in out
    seen = host.fds()
    assert seen and all(not c["fds"]["8"] for c in seen), [c for c in seen if c["fds"]["8"]]


# -- follow-ups part 2: no child keeps a lock -----------------------------------


def test_a_process_left_by_a_long_run_does_not_keep_the_long_slot(host: Host, tmp_path: Path):
    """A long command that leaves a process outside its process group, with
    every descriptor the command got: once the run is over, the next long run
    takes the long lock at once (on main that process keeps it locked until
    it exits).
    """
    pid_file = tmp_path / "daemon.pid"
    run = host.start("long", command=spawn_daemon(pid_file))
    try:
        out = run.finish()
        assert run.rc == 0, out
        assert pid_file.exists()
        nxt = host.start("long", command=["true"], nowait=True)
        out = nxt.finish()
        assert nxt.rc == 0, out
        assert "--no-wait: giving up" not in out
    finally:
        kill_pid_file(pid_file)


def old_tags(host: Host, repo: str, base: int) -> None:
    """Six older per-commit tags of ``repo`` (retention then has work to do)."""
    for n in range(1, 7):
        host.add_image(f"{repo}:{tag_of(n)}", ident(base + n), created(n), rev_of(n))


INIT_BUILD = [
    "sh",
    "-c",
    "docker compose -f infra/devnet/docker-compose.yml build devnet-init && " + " ".join(BUILD),
]


@pytest.mark.parametrize("slot", ["long", "exclusive", "short"])
def test_host_run_docker_clients_hold_no_lock_descriptor(host: Host, slot: str):
    """Every docker client host-run.sh starts (sweeps, image checks and reads,
    tags, retention, the teardown) holds none of the lock files, on fds 7, 8
    and 9 or at any other number (on main a long run's clients hold fd 9).
    """
    for n, repo in enumerate(REPOS, 1):
        host.add_image(f"{repo}:{REV12}", ident(n), created(n), REV)
    for base, repo in enumerate((*REPOS, "vibe-devnet-init"), 1):
        old_tags(host, repo, 10 * base)
    if slot == "short":
        run = host.start("short", command=["true"], env=REQUIRE)
    else:
        run = host.start(
            "long",
            exclusive=slot == "exclusive",
            command=INIT_BUILD,
            env={"VIBE_DEVNET_REVISION": REV},
        )
    out = run.finish()
    assert run.rc == 0, out
    if slot != "short":
        assert "untagged" in out
    seen = host.fds()
    assert seen
    bad = [c for c in seen if any(c["fds"].values()) or c["locks"]]
    assert not bad, bad


@pytest.mark.parametrize("slot", ["long", "exclusive", "short"])
def test_no_program_host_run_starts_holds_a_lock_descriptor(host: Host, slot: str):
    """Only host-run.sh's own shell keeps the lock descriptors. Every program
    it starts, through a queued wait, the preflight, the command, the image
    tags, retention and the teardown, holds none of fds 7, 8 and 9, except
    flock, which holds exactly the one descriptor it locks.
    """
    host.probe()
    for base, repo in enumerate((*REPOS, "vibe-devnet-init"), 1):
        old_tags(host, repo, 10 * base)
    first = host.start("short" if slot == "short" else "long")
    first.wait_started()
    env = {"VIBE_DEVNET_REVISION": REV, "VIBE_DEVNET_PREFLIGHT": "date >/dev/null"}
    if slot == "short":
        second = host.start("short", command=["sh", "-c", "date; touch x"], env=env)
        sd = host.dir / "short"
    else:
        second = host.start("long", exclusive=slot == "exclusive", command=INIT_BUILD, env=env)
        sd = host.dir
    wait_for(lambda: f" project={second.project}\n" in (sd / "QUEUE").read_text(), "the queue")
    first.release()
    out1, out2 = first.finish(), second.finish()
    assert first.rc == 0 and second.rc == 0, (out1, out2)
    if slot != "short":
        assert "untagged" in out2
    seen = host.probed()
    names = {name for name, _, _ in seen}
    assert {"flock", "date", "grep", "mv", "cat"} <= names, names
    if slot != "short":
        assert {"sort", "cut", "tr", "sed", "mkdir"} <= names, names
    bad = []
    for name, fds, args in seen:
        allowed = (
            {int(a) for a in args.split() if a in ("7", "8", "9")} if name == "flock" else set()
        )
        if fds - allowed:
            bad.append((name, sorted(fds), args))
    assert not bad, bad
    # The waits really happened through flock on the lock's own descriptor.
    waited = "7" if slot == "short" else "9"
    assert any(n == "flock" and a == waited for n, _, a in seen), seen


# -- follow-ups part 2: the init image's label and per-commit tag ----------------

INIT = "vibe-devnet-init"


def compose_services() -> dict[str, str]:
    text = (REPO / "infra/devnet/docker-compose.yml").read_text()
    blocks = re.split(r"\n  (?=[a-z][a-z0-9-]*:\n)", text.split("\nservices:\n", 1)[1])
    return {b.split(":", 1)[0].strip(): b for b in blocks}


def test_compose_labels_the_init_image_and_keeps_its_tag():
    """devnet-init's build carries the revision label; the image keeps its one
    name vibe-devnet-init:11.2.4 for every service that uses it, so every
    caller, and main's host-run.sh, finds it where it always was.
    """
    services = compose_services()
    init = services["devnet-init"]
    assert (
        "\n      labels:\n        org.opencontainers.image.revision:"
        " ${VIBE_DEVNET_REVISION:-}\n" in init
    ), init
    users = {
        name: m.group(1)
        for name, block in services.items()
        if (m := re.search(rf"\n    image: ({INIT}:\S+)", block))
    }
    assert set(users.values()) == {f"{INIT}:11.2.4"}, users
    assert {"devnet-init", "probe"} <= set(users), users


def test_a_long_build_labels_and_tags_the_init_image(host: Host):
    run = host.start("long", command=INIT_BUILD, env={"VIBE_DEVNET_REVISION": REV})
    out = run.finish()
    assert run.rc == 0, out
    images, meta = host.images(), host.meta()
    init = images[f"{INIT}:11.2.4"]
    assert meta[init]["revision"] == REV
    assert images[f"{INIT}:{REV12}"] == init
    assert ["tag", f"{INIT}:11.2.4", f"{INIT}:{REV12}"] in host.calls()
    assert f"tagged {INIT}:{REV12} (revision {REV})" in out
    for repo in REPOS:
        assert images[f"{repo}:{REV12}"] == images[f"{repo}:local"]
    assert out.index(f"tagged {INIT}") < out.index("released the lock")


@pytest.mark.parametrize("revision", ["", OTHER_REV])
def test_an_init_image_of_another_commit_is_not_tagged(host: Host, revision: str):
    """Only an init image that carries the shipped commit gets its tag, as for
    the other two: a run that did not build it leaves the tags alone.
    """
    host.add_image(f"{INIT}:11.2.4", ident(5), created(5), revision)
    run = host.start("long", command=["true"], env={"VIBE_DEVNET_REVISION": REV})
    out = run.finish()
    assert run.rc == 0, out
    assert not any(c[:1] == ["tag"] for c in host.calls())
    assert host.images()[f"{INIT}:11.2.4"] == ident(5)


def test_retention_covers_the_init_image(host: Host):
    """Six older init tags plus the new build: the five newest stay, plus a
    tag a queued run names; :11.2.4 and every other tag stay; a plain image rm.
    """
    old_tags(host, INIT, 0)
    host.add_image(f"{INIT}:debug", ident(20), created(1))
    (host.dir / "short").mkdir()
    (host.dir / "short" / "QUEUE").write_text(
        f'session=s branch=b@x purpose="p" start=t duration=5m slot=short'
        f" image={tag_of(1)} project=vibe-devshort-s-1\n"
    )
    command = [
        "docker",
        "compose",
        "-f",
        "infra/devnet/docker-compose.yml",
        "build",
        "devnet-init",
    ]
    run = host.start("long", command=command, env={"VIBE_DEVNET_REVISION": REV})
    out = run.finish()
    assert run.rc == 0, out
    images = host.images()
    kept = sorted(t.rpartition(":")[2] for t in images if t.startswith(f"{INIT}:"))
    assert kept == sorted([REV12, "11.2.4", "debug", *(tag_of(n) for n in (1, 3, 4, 5, 6))])
    removes = [c for c in host.calls() if c[:2] == ["image", "rm"]]
    assert removes == [["image", "rm", f"{INIT}:{tag_of(2)}"]]
    assert f"kept {INIT}:{tag_of(1)} (in use" in out
    flat = [a for c in host.calls() for a in c]
    assert "--force" not in flat and not any("prune" in a for a in flat)


def test_require_image_commit_still_checks_the_two_images_only(host: Host):
    """The init image is not part of --require-image-commit: an unlabelled
    vibe-devnet-init:11.2.4 does not refuse a run whose two images match.
    """
    for n, repo in enumerate(REPOS, 1):
        host.add_image(f"{repo}:{REV12}", ident(n), created(n), REV)
    run = host.start("short", command=["docker", "compose", "build", "devnet-init"], env=REQUIRE)
    out = run.finish()
    assert run.rc == 0, out
    assert f"{INIT}:11.2.4 = sha256:{'cd' * 32}" in out


# -- follow-ups part 2: the short slot cannot remove, prune or scale ------------

P = ["-p", "vibe-devshort-x"]


@pytest.mark.parametrize(
    ("args", "named"),
    [
        (["rmi", "busybox"], "rmi"),
        (["rmi", "-f", "vibe-devnet-tests:local"], "rmi"),
        (["image", "rm", "vibe-devnet-tests:local"], "image rm"),
        (["image", "remove", "vibe-devnet-tests:local"], "image remove"),
        # docker image rm's third alias (docker image rmi), as docker's own
        # help lists it: "docker image rm, docker image remove, docker rmi".
        (["image", "rmi", "vibe-devnet-tests:local"], "image rmi"),
        (["image", "prune", "-af"], "image prune"),
        (["system", "prune", "-f"], "system prune"),
        (["container", "prune", "-f"], "container prune"),
        (["volume", "prune", "-f"], "volume prune"),
        (["network", "prune", "-f"], "network prune"),
        (["builder", "prune", "-af"], "builder prune"),
        (["buildx", "prune", "-f"], "buildx prune"),
        # docker's global options before the subcommand (since part 3 only
        # the allowlisted ones; --context, -H and --config are refused as
        # options, test_short_slot_own_project.py).
        (["-D", "rmi", "busybox"], "rmi"),
        (["-l", "debug", "image", "prune"], "image prune"),
        (["--log-level=debug", "system", "prune"], "system prune"),
        (["-D", "--debug", "volume", "prune"], "volume prune"),
        # Compose scaling, and compose down's image removal.
        (["compose", *P, "scale", "haskell-node-1=2"], "compose scale"),
        (["compose", *P, "up", "-d", "--scale", "haskell-node-1=2"], "compose up --scale"),
        (["compose", *P, "up", "--scale=haskell-node-1=2", "-d"], "compose up --scale"),
        (["compose", *P, "create", "--scale", "haskell-node-1=2"], "compose create --scale"),
        (
            ["compose", "-f", "f.yml", "-p", "p", "up", "--scale", "x=2", "-d"],
            "compose up --scale",
        ),
        (["compose", "--profile", "vibe", "up", "--scale", "x=2"], "compose up --scale"),
        (["compose", *P, "down", "--rmi", "all"], "compose down --rmi"),
        (["compose", "down", "-v", "--rmi=local"], "compose down --rmi"),
        (["-l", "info", "compose", *P, "up", "--scale", "x=2"], "compose up --scale"),
        # compose's hidden, deprecated --workdir (an alias of
        # --project-directory) takes a value too.
        (["compose", "--workdir", ".", "up", "--scale", "x=2"], "compose up --scale"),
        (["compose", "--workdir", ".", *P, "scale", "x=2"], "compose scale"),
        (["compose", "--workdir", ".", "down", "--rmi", "all"], "compose down --rmi"),
    ],
)
def test_short_slot_docker_refuses_removals_prunes_and_scaling(
    host: Host, args: list[str], named: str
):
    r = shim(host, *args)
    assert r.returncode == 3, (r.stdout, r.stderr)
    assert f"docker {named}:" in r.stderr, r.stderr
    assert "the short slot cannot remove, prune or scale" in r.stderr, r.stderr
    assert host.calls() == []


def test_short_slot_docker_still_tears_down_and_reads(host: Host):
    """What the wrapper still passes: compose up/down/ps/logs/exec of the
    run's own project, container removal, image reads and a checked docker run.
    Since part 3 a removed container must carry the run's project label.
    """
    host.add_object("containers", "vibe-devshort-x-a", "vibe-devshort-x")
    host.add_object("containers", "vibe-devshort-x-b", "vibe-devshort-x")
    ok = [
        # Before compose down, which removes every object of the project.
        ["rm", "-f", "vibe-devshort-x-a"],
        ["container", "rm", "vibe-devshort-x-b"],
        ["compose", *P, "up", "-d", "haskell-node-1"],
        ["compose", *P, "ps"],
        ["compose", *P, "logs", "--no-color"],
        ["compose", *P, "exec", "-T", "haskell-node-1", "true"],
        ["compose", *P, "rm", "-f"],
        ["compose", *P, "down", "-v", "--remove-orphans"],
        ["compose", "--workdir", ".", *P, "down", "-v"],
        ["image", "inspect", "vibe-devnet-init:11.2.4"],
        ["image", "ls", "--format", "{{.Repository}}", "vibe-devnet-tests"],
        ["volume", "ls"],
        ["run", "--rm", "vibe-devnet-init:11.2.4", "true"],
    ]
    for args in ok:
        r = shim(host, *args)
        assert r.returncode == 0, (args, r.stderr)
    calls = host.calls()
    # docker rm takes the container's anonymous volumes too (-v, adversarial
    # review of follow-ups part 4).
    for args in (
        ["compose", *P, "down", "-v", "--remove-orphans"],
        ["rm", "-v", "-f", "vibe-devshort-x-a"],
    ):
        assert args in calls, calls
    assert ["container", "rm", "-v", "vibe-devshort-x-b"] in calls
