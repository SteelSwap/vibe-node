"""M7.0.6b follow-ups part 4, last item (VNODE-642): the sweep by compose
project label, checked without Docker or the host.

Elder's decisions of 2026-12-24 (the lane's four picks):

1. The teardown also removes, after the name sweep, every container (with
   its anonymous volumes), network and volume whose
   ``com.docker.compose.project`` label is the run's project or a sub-project
   ``<project>-<suffix>``, read with docker's own label filter and format,
   never from the name. So a compose file's ``name:`` and
   ``container_name:``, compose's one-off containers and objects the run
   stamped with its label through the real docker go too. It never touches
   another project's object or one without the label, and never prunes.
2. ``<project>-<suffix>`` sub-projects count as the run's own.
3. The sweep's rules (one name per line, ``rm -f -v``) hold in both slots,
   and the long slot sweeps its own project's label the same way.
4. Pre-created labelled run volumes, ``HOME`` and the other ``DOCKER_*`` and
   ``COMPOSE_*`` variables, and ``compose rm -v`` stay documented limits
   (infra/devnet/README.md).
"""

from __future__ import annotations

import json
import subprocess

import pytest
from devnet_lock.harness import SHIM, Host

pytestmark = pytest.mark.unit

LABEL = "com.docker.compose.project"
IMAGE = "vibe-devnet-init:11.2.4"
OTHER = "vibe-devnet-other"
KINDS = ("containers", "volumes", "networks")
# What a short or long command stamps through the real docker, under its
# run's project label ("$P", which the commands set), names without the
# run's prefix.
REAL = '"${VIBE_DEVNET_REAL_DOCKER:-docker}"'


def stamp(label: str, suffix: str) -> str:
    """Shell: a volume, a network and a detached container named
    ``free-<suffix>-*``, labelled ``com.docker.compose.project=<label>``
    (``label`` is shell text, such as ``$P``), through the real docker.
    """
    lab = f'--label "{LABEL}={label}"'
    return (
        f"{REAL} volume create {lab} free-{suffix}-v >/dev/null; "
        f"{REAL} network create {lab} free-{suffix}-n >/dev/null; "
        f"{REAL} run -d --name free-{suffix}-c {lab} {IMAGE} sleep 1 >/dev/null; "
    )


def everything(host: Host) -> dict[str, list[str]]:
    return {k: sorted(host.names(k)) for k in KINDS}


def outsiders(host: Host) -> None:
    """Objects the sweep must leave: another project's (long and short), an
    unlabelled one, and labels that only look like the run's.
    """
    for kind in KINDS:
        host.add_object(kind, f"keep-other-{kind}", OTHER)
        host.add_object(kind, f"keep-short-{kind}", "vibe-devshort-someone-else")
        host.add_object(kind, f"keep-bare-{kind}")


def kept(host: Host, *extra: str) -> None:
    left = {n for k in KINDS for n in host.names(k)}
    want = {f"keep-{w}-{k}" for w in ("other", "short", "bare") for k in KINDS} | set(extra)
    assert left == want, (left ^ want, everything(host))


# -- decision 1: the short teardown sweeps the run's own label ------------------


def test_the_short_teardown_removes_the_run_s_labelled_objects_whatever_their_names(
    host: Host,
):
    """Compose's ``name:`` and ``container_name:`` (the stub's compose-extra),
    objects stamped with the run's label through the real docker, and a
    sub-project's: none carries the run's prefix, and none is left.
    """
    outsiders(host)
    (host.state / "compose-extra.json").write_text(
        json.dumps([["volumes", "free-cv"], ["networks", "free-cn"], ["containers", "free-cc"]])
    )
    cmd = (
        'P="$VIBE_SHORT_SLOT_PROJECT"; '
        'docker compose -f infra/devnet/docker-compose.yml -p "$P" up -d haskell-node-1; '
        + stamp("$P", "own")
        + stamp("$P-tipmon", "sub")
        + 'docker ps -a --format "{{.Names}}" >"$SIGNALS/made.containers"; '
        'docker volume ls --format "{{.Name}}" >"$SIGNALS/made.volumes"'
    )
    run = host.start("short", command=["sh", "-c", cmd])
    out = run.finish()
    assert run.rc == 0, out
    made = (host.signals / "made.containers").read_text().split()
    assert {"free-cc", "free-own-c", "free-sub-c"} <= set(made), made
    assert {"free-cv", "free-own-v", "free-sub-v"} <= set(
        (host.signals / "made.volumes").read_text().split()
    )
    kept(host)
    assert "No such" not in out and "Error" not in out, out
    assert "removed by the run's compose project label" in out, out


def test_labels_that_only_look_like_the_run_s_are_left(host: Host):
    """``<project>x`` is another project, ``<project>-`` with no suffix is not
    a sub-project, and a label that holds the run's project after a newline
    or a quote is read whole (docker's json of the label, one per line).
    """
    cmd = (
        'P="$VIBE_SHORT_SLOT_PROJECT"; '
        + stamp("${P}x", "x")
        + stamp("$P-", "dash")
        + stamp("other\n$P", "nl")
        + stamp(r"other\" \"$P", "q")
        + stamp("$P", "own")
    )
    run = host.start("short", command=["bash", "-c", cmd])
    out = run.finish()
    assert run.rc == 0, out
    left = {n for k in KINDS for n in host.names(k)}
    assert left == {f"free-{w}-{k}" for w in ("x", "dash", "nl", "q") for k in "vnc"}, left


def test_the_label_is_read_with_docker_s_filter_and_never_from_a_name(host: Host):
    run = host.start("short", command=["true"])
    out = run.finish()
    assert run.rc == 0, out
    lists = [c for c in host.calls() if c[:1] == ["ps"] or c[1:2] == ["ls"]]
    filtered = [c for c in lists if f"label={LABEL}" in c]
    # One filtered list per kind, at the teardown.
    assert sorted(c[0] for c in filtered) == ["network", "ps", "volume"], lists
    for c in filtered:
        fmt = c[c.index("--format") + 1]
        assert f'{{{{json (.Label "{LABEL}")}}}}' in fmt, c
    assert not [c for c in host.calls() if "prune" in c], host.calls()


def test_containers_go_before_volumes_and_networks(host: Host):
    """A labelled container with an unprefixed name that uses a volume named
    with the run's prefix (made by docker run, so unlabelled): the volume is
    in use until the container is gone, so containers must go first.
    """
    cmd = (
        'P="$VIBE_SHORT_SLOT_PROJECT"; '
        f'{REAL} run -d --name free-c --label "{LABEL}=$P" -v "$P-data:/x" {IMAGE} sleep 1; '
        f'{REAL} network create --label "{LABEL}=$P" free-n >/dev/null'
    )
    run = host.start("short", command=["sh", "-c", cmd])
    out = run.finish()
    assert run.rc == 0, out
    assert everything(host) == {k: [] for k in KINDS}, (everything(host), out)
    rms = [c for c in host.calls() if c[:1] == ["rm"] or c[1:2] in (["rm"],)]
    kinds = [c[0] if c[0] != "rm" else "container" for c in rms]
    last_container = max(i for i, k in enumerate(kinds) if k == "container")
    first_other = min(i for i, k in enumerate(kinds) if k != "container")
    assert last_container < first_other, rms
    # Containers by ID, with their anonymous volumes (-v), forced.
    for c in rms:
        if c[0] == "rm":
            assert c[1:3] == ["-f", "-v"], c


def test_an_object_docker_will_not_remove_is_reported_and_left(host: Host):
    """The run's labelled volume, used by another project's container: no
    force, so it stays, and the teardown says how many (never which).
    """
    host.add_object("containers", "keep-other-c", OTHER, uses=["free-v"])
    cmd = f'{REAL} volume create --label "{LABEL}=$VIBE_SHORT_SLOT_PROJECT" free-v >/dev/null'
    run = host.start("short", command=["sh", "-c", cmd])
    out = run.finish()
    assert run.rc == 0, out
    assert host.names("volumes") == ["free-v"]
    assert host.names("containers") == ["keep-other-c"]
    assert "1 object with the run's compose project label is left" in out, out
    assert "free-v" not in out and "keep-other-c" not in out, out


def test_the_teardown_keeps_the_command_s_exit_code(host: Host):
    cmd = f'{REAL} volume create --label "{LABEL}=$VIBE_SHORT_SLOT_PROJECT" free-v >/dev/null; exit 7'
    run = host.start("short", command=["sh", "-c", cmd])
    out = run.finish()
    assert run.rc == 7, out
    assert host.names("volumes") == [], out


# -- idempotent: objects already gone ------------------------------------------


def test_objects_gone_before_the_removal_are_no_error(host: Host):
    """Listed by the label sweep, then removed by another client before its
    ``rm``: the sweep goes on with the rest, prints no docker error, and the
    run's exit stays 0.
    """
    project = f"vibe-devshort-test-{host.counter + 1:04d}"
    for kind in KINDS:
        host.add_object(kind, f"gone-{kind}", project, vanish=True)
        host.add_object(kind, f"free-{kind}", project)
    run = host.start("short", command=["true"])
    assert run.project == project
    out = run.finish()
    assert run.rc == 0, out
    assert everything(host) == {k: [] for k in KINDS}, everything(host)
    assert "No such" not in out and "Error" not in out, out


def test_a_run_that_removed_its_own_objects_tears_down_cleanly(host: Host):
    cmd = (
        'P="$VIBE_SHORT_SLOT_PROJECT"; '
        + stamp("$P", "own")
        + f"{REAL} rm -f free-own-c >/dev/null; "
        f"{REAL} volume rm free-own-v >/dev/null; {REAL} network rm free-own-n >/dev/null"
    )
    run = host.start("short", command=["sh", "-c", cmd])
    out = run.finish()
    assert run.rc == 0, out
    assert everything(host) == {k: [] for k in KINDS}
    assert "Error" not in out and "removed by the run's compose project label" not in out, out


# -- decision 3: the long slot sweeps its own label too --------------------------


@pytest.mark.parametrize("exclusive", [False, True])
def test_the_long_teardown_sweeps_its_own_project_s_label(host: Host, exclusive: bool):
    """A long run (plain or exclusive) removes its own project's and
    sub-projects' labelled objects, and leaves a short run's, another long
    project's and unlabelled ones.
    """
    outsiders(host)
    cmd = 'P="$PROJECT"; ' + stamp("$P", "own") + stamp("$P-p", "sub")
    run = host.start("long", command=["sh", "-c", cmd], exclusive=exclusive)
    out = run.finish()
    assert run.rc == 0, out
    kept(host)
    assert "removed by the run's compose project label: 6 object(s)" in out, out
    # The label sweep runs once, for the run's own project, in an exclusive
    # run too: one list per kind to remove, and one more to count what is left.
    lists = [c[0] for c in host.calls() if f"label={LABEL}" in c]
    assert sorted(lists) == sorted(["ps", "network", "volume"] * 2), lists


def test_a_long_teardown_leaves_a_short_run_s_labelled_objects(host: Host):
    """Both slots at once: the long teardown, while a short run holds labelled
    objects with unprefixed names, leaves every one of them; the short run's
    own teardown then removes them.
    """
    short = host.start(
        "short",
        command=[
            "sh",
            "-c",
            'P="$VIBE_SHORT_SLOT_PROJECT"; '
            + stamp("$P", "short")
            + 'touch "$SIGNALS/$PROJECT.started"; '
            'while [ ! -e "$SIGNALS/$PROJECT.release" ]; do sleep 0.05; done',
        ],
    )
    short.wait_started()
    long = host.start("long", command=["sh", "-c", stamp("$PROJECT", "long")])
    out = long.finish()
    assert long.rc == 0, out
    assert {n for k in KINDS for n in host.names(k)} == {f"free-short-{k}" for k in "vnc"}
    short.release()
    out = short.finish()
    assert short.rc == 0, out
    assert everything(host) == {k: [] for k in KINDS}


def test_the_start_of_a_run_does_not_sweep_by_label(host: Host):
    """Only the run's own teardown sweeps its label; the start's sweep is by
    the slot's name prefix, as before.
    """
    project = f"vibe-devshort-test-{host.counter + 1:04d}"
    host.add_object("volumes", "free-early", project)
    run = host.start(
        "short",
        command=["sh", "-c", 'docker volume ls --format "{{.Name}}" >"$SIGNALS/seen"'],
    )
    out = run.finish()
    assert run.rc == 0, out
    assert (host.signals / "seen").read_text().split() == ["free-early"]
    assert host.names("volumes") == []


# -- compose run -v: a new named volume keeps the run's prefix ------------------


def shim(host: Host, *args: str) -> subprocess.CompletedProcess[str]:
    e = host.short_env(OWN)
    return subprocess.run(["bash", str(SHIM), *args], env=e, capture_output=True, text=True)


OWN = "vibe-devshort-x"
COMPOSE = ["compose", "-f", "infra/devnet/docker-compose.yml", "-p", OWN, "run", "--rm"]


@pytest.mark.parametrize(
    "opts", [["-v", "free:/x"], ["--volume", "free:/x"], ["--volume=free:/x"], ["-dv", "free:/x"]]
)
def test_compose_run_with_a_new_unprefixed_named_volume_is_refused(host: Host, opts: list[str]):
    """``compose run -v NAME:PATH`` makes the volume ``NAME`` through docker,
    without compose's project label, so neither sweep would find it: a new
    one keeps the run's prefix, as ``docker run -v`` does.
    """
    r = shim(host, *COMPOSE, *opts, "devnet-init", "true")
    assert r.returncode == 3, (r.stdout, r.stderr)
    assert "volume free does not exist" in r.stderr, r.stderr
    assert [c for c in host.calls() if c[:1] == ["compose"] and "run" in c] == []


@pytest.mark.parametrize(
    "opts", [["-v", f"{OWN}-data:/x"], ["-v", "/host/path:/x"], ["-v", "/x"], ["-v", "kept:/x"]]
)
def test_compose_run_with_a_prefixed_existing_bind_or_anonymous_volume_passes(
    host: Host, opts: list[str]
):
    host.add_object("volumes", "kept", "vibe-devnet-other")
    r = shim(host, *COMPOSE, *opts, "devnet-init", "true")
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("opts", [["-Tv", "free:/x"], ["-Tdv", "free:/x"], ["-Tv=free:/x"]])
def test_compose_run_s_no_tty_flag_in_a_cluster_does_not_hide_a_volume(
    host: Host, opts: list[str]
):
    """Adversarial review: ``-T`` (``--no-TTY``) is one of compose run's
    flags without a value, so ``-Tv NAME:PATH`` is ``-T -v NAME:PATH``; the
    wrapper read the ``T`` as taking the rest and let the volume through.
    """
    r = shim(host, *COMPOSE, *opts, "devnet-init", "true")
    assert r.returncode == 3, (r.stdout, r.stderr)
    assert "volume free does not exist" in r.stderr, r.stderr
    assert [c for c in host.calls() if c[:1] == ["compose"] and "run" in c] == []


@pytest.mark.parametrize(
    "opts",
    [
        ["-l", f"{LABEL}=vibe-devnet-other"],
        ["--label", f"{LABEL}=vibe-devnet-other"],
        [f"--label={LABEL}=vibe-devnet-other"],
        ["-l", f"{LABEL}={OWN}x"],
    ],
)
def test_compose_run_cannot_label_its_one_off_with_another_project(host: Host, opts: list[str]):
    """Adversarial review: ``compose run -l`` adds or overrides a label, so a
    one-off could carry another run's project label and be removed by that
    run's label sweep. Refused, as ``docker run --label`` is.
    """
    r = shim(host, *COMPOSE, *opts, "devnet-init", "true")
    assert r.returncode == 3, (r.stdout, r.stderr)
    assert f"{LABEL} is the run's own project" in r.stderr, r.stderr
    assert [c for c in host.calls() if c[:1] == ["compose"] and "run" in c] == []


@pytest.mark.parametrize(
    "opts", [["-l", f"{LABEL}={OWN}"], ["-l", f"{LABEL}={OWN}-sub"], ["-l", "x=y"]]
)
def test_compose_run_may_label_its_one_off_with_its_own_project(host: Host, opts: list[str]):
    r = shim(host, *COMPOSE, *opts, "devnet-init", "true")
    assert r.returncode == 0, r.stderr


def test_compose_run_names_a_compose_volume_key_in_its_refusal(host: Host):
    """A compose file's volume key (``env``) is not a volume's name: the
    refusal says to give the full name ``<project>_<key>``.
    """
    r = shim(host, *COMPOSE, "-v", "env:/x", "devnet-init", "true")
    assert r.returncode == 3, (r.stdout, r.stderr)
    assert f"give its full name, {OWN}_<key>" in r.stderr, r.stderr
    r = shim(host, *COMPOSE, "-v", f"{OWN}_env:/x", "devnet-init", "true")
    assert r.returncode == 0, r.stderr
