"""M7.0.6b follow-ups part 4 (VNODE-642), checked without Docker or the host.

Elder's decisions of 2026-12-24:

* 1, creation leaks. In the short slot ``docker volume create`` and ``docker
  network create`` give a name the teardown's sweep removes (the run's
  project and ``-`` or ``_``, as compose names its own) and carry
  ``com.docker.compose.project=<the run's project>``, stamped last so it
  wins. An unnamed ``volume create`` gets a generated ``<project>-vol-...``
  name. A named volume that ``docker run``/``create`` would make (``-v
  NAME:PATH``, ``--mount`` of type volume) must carry the prefix when it does
  not exist yet; bind mounts and anonymous volumes are not affected. The
  short teardown removes every object these allow.
* 4, the project. The wrapper takes the run's project from
  ``VIBE_SHORT_SLOT_PROJECT``, which host-run.sh exports for the short slot,
  never from ``PROJECT`` or ``COMPOSE_PROJECT_NAME`` (compose's project, from
  ``-p`` or ``COMPOSE_PROJECT_NAME``, is still checked against it; a
  sub-project ``<project>-<suffix>``, as tipmon-check's ``TIPMON_SUFFIX``
  makes, counts as the run's own). host-run.sh records ``DOCKER_HOST``,
  ``DOCKER_CONTEXT`` and ``DOCKER_CONFIG`` at slot start and the wrapper
  refuses to run if any differs, naming the variable, never its value.
"""

from __future__ import annotations

import re
import subprocess

import pytest
from devnet_lock.harness import DOCKER_VARS, SHIM, Host

pytestmark = pytest.mark.unit

OWN = "vibe-devshort-x"
OTHER = "vibe-devnet-other"
LABEL = "com.docker.compose.project"
IMAGE = "vibe-devnet-init:11.2.4"


def shim(host: Host, *args: str, **env: str | None) -> subprocess.CompletedProcess[str]:
    e = host.short_env(OWN, **env)
    return subprocess.run(["bash", str(SHIM), *args], env=e, capture_output=True, text=True)


def reached(host: Host) -> list[list[str]]:
    """The calls that got past the wrapper's own reads (inspects)."""
    return [c for c in host.calls() if "inspect" not in c[:3]]


def labels_of(call: list[str]) -> list[str]:
    """The ``--label`` values of a call, in order."""
    out = []
    for i, a in enumerate(call):
        if a == "--label" and i + 1 < len(call):
            out.append(call[i + 1])
        elif a.startswith("--label="):
            out.append(a.partition("=")[2])
    return out


def refused(r: subprocess.CompletedProcess[str], *words: str) -> None:
    assert r.returncode == 3, (r.stdout, r.stderr)
    for w in words:
        assert w in r.stderr, r.stderr


# -- decision 1: volume create and network create -------------------------------


@pytest.mark.parametrize("kind", ["volume", "network"])
@pytest.mark.parametrize(
    "args",
    [
        [f"{OWN}-data"],
        [f"{OWN}_data"],
        ["-d", "local", f"{OWN}-data"],
        ["--label", "a=b", "-o", "x=y", f"{OWN}-data"],
        ["--label=a=b", f"{OWN}-data"],
        ["--", f"{OWN}-data"],
        [f"{OWN}-sub-p_default"],
    ],
)
def test_create_with_the_run_s_prefix_passes_and_is_stamped_last(
    host: Host, kind: str, args: list[str]
):
    r = shim(host, "-D", kind, "create", *args)
    assert r.returncode == 0, r.stderr
    (call,) = reached(host)
    assert call[:3] == ["-D", kind, "create"], call
    # The run's own project label is the last label docker reads, so it wins.
    assert labels_of(call)[-1] == f"{LABEL}={OWN}", call
    if "--" in call:
        assert call.index(f"{LABEL}={OWN}") < call.index("--"), call
    name = args[-1]
    assert name in host.names(kind + "s")
    # So the run can remove it again (decision 2 of part 3 reads the label).
    assert shim(host, kind, "rm", name).returncode == 0
    assert name not in host.names(kind + "s")


@pytest.mark.parametrize("kind", ["volume", "network"])
@pytest.mark.parametrize(
    "name",
    [
        "data",
        "vibe-devshort-y-data",
        f"{OWN}",
        f"{OWN}x-data",
        "vibe-devnet-other_default",
        f"x-{OWN}-data",
    ],
)
def test_create_without_the_run_s_prefix_is_refused(host: Host, kind: str, name: str):
    r = shim(host, kind, "create", "--label", "a=b", name)
    refused(r, f"docker {kind} create", name, f"{OWN}-", f"{OWN}_")
    assert reached(host) == []
    assert name not in host.names(kind + "s")


def test_create_of_a_volume_by_its_hidden_name_option(host: Host):
    for args in (["--name", f"{OWN}-a"], [f"--name={OWN}-b"]):
        assert shim(host, "volume", "create", *args).returncode == 0
    assert {f"{OWN}-a", f"{OWN}-b"} <= set(host.names("volumes"))
    r = shim(host, "volume", "create", "--name", "free")
    refused(r, "free")


@pytest.mark.parametrize("args", [[], ["-d", "local"], ["--label", "a=b", "-o", "type=tmpfs"]])
def test_an_unnamed_volume_gets_a_name_the_sweep_removes(host: Host, args: list[str]):
    """Docker gives an unnamed volume a random name, which no name-prefix
    sweep matches: the wrapper names it ``<project>-vol-...`` instead.
    """
    r = shim(host, "volume", "create", *args)
    assert r.returncode == 0, r.stderr
    (call,) = reached(host)
    name = call[-1]
    assert re.fullmatch(rf"{OWN}-vol-\d+-\d+", name), call
    assert call[2:-1] == [*args, "--label", f"{LABEL}={OWN}"], call
    assert host.names("volumes") == [name]
    assert r.stdout.strip() == name


def test_a_network_needs_a_name(host: Host):
    refused(shim(host, "network", "create"), "network create", "a name")
    refused(shim(host, "network", "create", "-d", "bridge"), "network create")
    assert reached(host) == []


@pytest.mark.parametrize("kind", ["volume", "network"])
@pytest.mark.parametrize(
    "label",
    [["--label", f"{LABEL}={OTHER}"], [f"--label={LABEL}={OTHER}"]],
)
def test_create_cannot_claim_another_project(host: Host, kind: str, label: list[str]):
    r = shim(host, kind, "create", *label, f"{OWN}-a")
    refused(r, LABEL, OWN)
    assert reached(host) == []


@pytest.mark.parametrize(
    ("args", "bad"),
    [
        (["volume", "create", "--future", f"{OWN}-a", "free"], "--future"),
        (["volume", "create", "-X", f"{OWN}-a"], "-X"),
        (["network", "create", "--future", f"{OWN}-a", "free"], "--future"),
    ],
)
def test_create_refuses_an_option_it_does_not_know(host: Host, args: list[str], bad: str):
    # One positional is the name: an unknown option that took a value would
    # make the next argument the name.
    r = shim(host, *args)
    refused(r, bad, "not one the wrapper knows")
    assert reached(host) == []


@pytest.mark.parametrize(
    "args",
    [
        ["network", "create", "--internal", "--ipv6", "--subnet", "198.51.100.0/24", f"{OWN}-n"],
        ["network", "create", "--attachable=true", "-d", "bridge", "-o", "a=b", f"{OWN}-n"],
        ["network", "create", "--config-only", "--ipam-opt", "a=b", f"{OWN}_n"],
        ["volume", "create", "--driver=local", "--opt", "type=tmpfs", "-o", "device=tmpfs"],
    ],
)
def test_create_passes_the_options_it_knows(host: Host, args: list[str]):
    r = shim(host, *args)
    assert r.returncode == 0, (args, r.stderr)
    (call,) = reached(host)
    assert call[: len(args)] == args
    assert labels_of(call)[-1] == f"{LABEL}={OWN}"


# -- decision 1: named volumes docker run/create would create --------------------


@pytest.mark.parametrize("head", [["run", "-d"], ["create"], ["container", "run", "--rm"]])
@pytest.mark.parametrize(
    "mount",
    [
        ["-v", "fresh:/data"],
        ["--volume", "fresh:/data:ro"],
        ["--volume=fresh:/data"],
        ["-vfresh:/data"],
        ["-itv", "fresh:/data"],
        ["-dv=fresh:/data"],
        ["--mount", "type=volume,source=fresh,target=/data"],
        ["--mount", "source=fresh,target=/data"],
        ["--mount=type=volume,src=fresh,dst=/data"],
        ["--mount", 'Type=Volume,"Source=fresh",Target=/data'],
    ],
)
def test_run_with_a_new_unprefixed_named_volume_is_refused(
    host: Host, head: list[str], mount: list[str]
):
    r = shim(host, *head, *mount, IMAGE, "true")
    refused(r, "volume fresh", f"{OWN}-")
    assert reached(host) == []
    assert "fresh" not in host.names("volumes")


@pytest.mark.parametrize("head", [["run", "-d"], ["create"]])
@pytest.mark.parametrize(
    "mount",
    [
        ["-v", f"{OWN}-data:/data"],
        ["-v", f"{OWN}_data:/data:ro"],
        ["--mount", f"type=volume,source={OWN}-data,target=/data"],
        ["--mount", f"src={OWN}_data,dst=/data"],
    ],
)
def test_run_with_a_new_prefixed_named_volume_passes(
    host: Host, head: list[str], mount: list[str]
):
    r = shim(host, *head, *mount, IMAGE, "true")
    assert r.returncode == 0, r.stderr
    assert len(reached(host)) == 1
    assert any(v.startswith(OWN) for v in host.names("volumes"))


@pytest.mark.parametrize(
    "mount",
    [
        # An existing volume: the run's own, or (a documented limit, Elder's
        # decision 2) another run's; docker creates nothing.
        ["-v", "own-existing:/data"],
        ["-v", "foreign-existing:/data"],
        ["--mount", "type=volume,source=own-existing,target=/data"],
        # Bind mounts and anonymous volumes are not named volumes.
        ["-v", "/srv/x:/data"],
        ["-v", "./x:/data"],
        ["-v", "../x:/data:ro"],
        ["-v", "/data"],
        ["--mount", "type=bind,source=/srv/x,target=/data"],
        ["--mount", "type=tmpfs,target=/data"],
        ["--mount", "type=volume,target=/data"],
        ["--mount=target=/data"],
    ],
)
def test_run_with_existing_volumes_bind_mounts_and_anonymous_volumes_passes(
    host: Host, mount: list[str]
):
    host.add_object("volumes", "own-existing", OWN)
    host.add_object("volumes", "foreign-existing", OTHER)
    before = set(host.names("volumes"))
    r = shim(host, "run", "--rm", *mount, IMAGE, "true")
    assert r.returncode == 0, (mount, r.stderr)
    assert len(reached(host)) == 1
    assert set(host.names("volumes")) == before


# -- decision 1: the short teardown removes everything these allow -------------


def test_the_short_teardown_removes_every_object_the_wrapper_lets_a_run_create(host: Host):
    cmd = (
        'set -e; P="$VIBE_SHORT_SLOT_PROJECT"; '
        'docker volume create "$P-a" >/dev/null; '
        'docker volume create "${P}_b" >/dev/null; '
        "docker volume create >/dev/null; "
        "docker volume create -d local >/dev/null; "
        'docker network create "$P-n" >/dev/null; '
        'docker network create "${P}_m" >/dev/null; '
        f'docker run -d -v "$P-c:/x" --mount "type=volume,source=${{P}}_d,target=/y" {IMAGE} sleep 1; '
        f'docker create -v "$P-e:/z" {IMAGE} true; '
        'docker volume ls --format "{{.Name}}" >"$SIGNALS/made.volumes"; '
        'docker network ls --format "{{.Name}}" >"$SIGNALS/made.networks"; '
        'docker ps -a --format "{{.Names}}" >"$SIGNALS/made.containers"'
    )
    run = host.start("short", command=["sh", "-c", cmd])
    out = run.finish()
    assert run.rc == 0, out
    made = {k: (host.signals / f"made.{k}").read_text().split() for k in ("volumes", "networks")}
    made["containers"] = (host.signals / "made.containers").read_text().split()
    p = run.project
    assert {f"{p}-a", f"{p}_b", f"{p}-c", f"{p}_d", f"{p}-e"} <= set(made["volumes"]), made
    assert len([v for v in made["volumes"] if v.startswith(f"{p}-vol-")]) == 2, made
    assert {f"{p}-n", f"{p}_m"} <= set(made["networks"]), made
    assert len(made["containers"]) == 2, made
    # Every object the run made carries the run's prefix, and none is left.
    for kind, names in made.items():
        assert names and all(n.startswith(p) for n in names), (kind, names)
        assert host.names(kind) == [], (kind, host.names(kind))


# -- decision 4: the project comes from the wrapper's own variable --------------


def test_a_changed_project_or_compose_project_name_does_not_redirect_the_checks(host: Host):
    host.add_object("containers", f"{OTHER}-c", OTHER)
    host.add_object("containers", f"{OWN}-c", OWN)
    env = {"PROJECT": OTHER, "COMPOSE_PROJECT_NAME": OTHER}
    refused(shim(host, "stop", f"{OTHER}-c", **env), f"belongs to project {OTHER}")
    assert shim(host, "stop", f"{OWN}-c", **env).returncode == 0
    refused(shim(host, "compose", "-p", OTHER, "down", **env), "the short slot runs only")
    # compose reads COMPOSE_PROJECT_NAME when no -p is given: still checked.
    refused(shim(host, "compose", "down", **env), f"project '{OTHER}'")
    assert shim(host, "compose", "-p", OWN, "ps", **env).returncode == 0
    refused(shim(host, "volume", "create", f"{OTHER}-v", **env), f"{OWN}-")
    refused(shim(host, "run", "-d", "--name", f"{OTHER}-r", IMAGE, "true", **env), f"{OWN}-")
    host.put("calls.jsonl", [])
    assert shim(host, "run", "-d", IMAGE, "true", **env).returncode == 0
    (call,) = reached(host)
    assert f"{LABEL}={OWN}" in call
    assert call[call.index("--name") + 1].startswith(f"{OWN}-run-")


@pytest.mark.parametrize(
    "env",
    [
        {"VIBE_SHORT_SLOT_PROJECT": None},
        {"VIBE_SHORT_SLOT_PROJECT": ""},
        {"VIBE_SHORT_SLOT_PROJECT": OTHER},
        {"VIBE_SHORT_SLOT_PROJECT": "vibe-devshort-"},
    ],
)
def test_the_wrapper_needs_its_own_short_slot_project(host: Host, env: dict):
    r = shim(host, "ps", **env)
    assert r.returncode != 0, r.stderr
    assert "VIBE_SHORT_SLOT_PROJECT" in r.stderr or "devnet-run" in r.stderr, r.stderr
    assert host.calls() == []


def test_tipmon_check_s_suffix_is_a_sub_project_of_the_run(host: Host):
    """tipmon-check.sh with ``TIPMON_SUFFIX=p`` runs compose as
    ``$PROJECT-p``: its names start with the run's prefix (the sweep removes
    them) and it belongs to no other run, so it is the run's own.
    """
    sub = f"{OWN}-p"
    env = {"PROJECT": sub}
    f = ["-f", "infra/devnet/docker-compose.yml", "-p", sub]
    assert shim(host, "compose", *f, "up", "-d", "haskell-node-1", **env).returncode == 0
    node = f"{sub}-haskell-node-1-1"
    for args in (
        ["network", "disconnect", f"{sub}_default", node],
        ["network", "connect", "--alias", "haskell-node-1", f"{sub}_default", node],
        ["pause", node],
        ["unpause", node],
        ["stop", node],
        ["compose", *f, "--profile", "standin", "down", "-v", "--remove-orphans"],
    ):
        r = shim(host, *args, **env)
        assert r.returncode == 0, (args, r.stderr)
    # A project that only starts with the run's name is not a sub-project.
    refused(shim(host, "compose", "-p", f"{OWN}x", "ps"), "the short slot runs only")


def test_host_run_gives_the_command_the_wrapper_s_variables(host: Host):
    cmd = (
        'printf "%s\\n" "$VIBE_SHORT_SLOT_PROJECT" "$VIBE_SHORT_SLOT_DOCKER_HOST" '
        '"$VIBE_SHORT_SLOT_DOCKER_CONTEXT" "$VIBE_SHORT_SLOT_DOCKER_CONFIG" >"$SIGNALS/vars"'
    )
    run = host.start(
        "short", command=["sh", "-c", cmd], env={"DOCKER_CONFIG": "/cfg", "DOCKER_HOST": ""}
    )
    out = run.finish()
    assert run.rc == 0, out
    vals = (host.signals / "vars").read_text().splitlines()
    assert vals == [run.project, "set:", "unset", "set:/cfg"], vals


def test_a_short_run_s_script_that_reassigns_project_stays_in_the_run(host: Host):
    """As tipmon-check does with its suffix, or any script by mistake."""
    host.add_object("containers", f"{OTHER}-c", OTHER)
    cmd = (
        'PROJECT=vibe-devnet-other; export PROJECT; COMPOSE_PROJECT_NAME="$PROJECT"; '
        "export COMPOSE_PROJECT_NAME; "
        f'docker stop {OTHER}-c; echo "stop=$?" >"$SIGNALS/rc"; '
        'docker compose down; echo "down=$?" >>"$SIGNALS/rc"'
    )
    run = host.start("short", command=["sh", "-c", cmd])
    out = run.finish()
    assert run.rc == 0, out
    assert (host.signals / "rc").read_text().split() == ["stop=3", "down=3"], out
    assert f"{OTHER}-c" in host.names("containers")


# -- decision 4: DOCKER_HOST, DOCKER_CONTEXT and DOCKER_CONFIG ---------------------

SECRET = "/opt/secret-place/host-x"


@pytest.mark.parametrize("var", DOCKER_VARS)
@pytest.mark.parametrize(
    ("record", "now", "phrase"),
    [
        ("unset", SECRET, "is set, and was unset when the slot started"),
        ("unset", "", "is set, and was unset when the slot started"),
        (f"set:{SECRET}", None, "is unset, and was set when the slot started"),
        ("set:", None, "is unset, and was set when the slot started"),
        (f"set:{SECRET}", "/elsewhere", "differs from the slot's"),
        ("set:", "x", "differs from the slot's"),
    ],
)
def test_a_changed_docker_client_setting_is_refused(
    host: Host, var: str, record: str, now: str | None, phrase: str
):
    for args in (["ps"], ["compose", "-p", OWN, "ps"], ["--version"]):
        r = shim(host, *args, **{f"VIBE_SHORT_SLOT_{var}": record, var: now})
        refused(r, var, phrase)
        assert SECRET not in r.stderr and "/elsewhere" not in r.stderr, r.stderr
    assert host.calls() == []


@pytest.mark.parametrize("var", DOCKER_VARS)
@pytest.mark.parametrize(
    ("record", "now"), [("unset", None), ("set:", ""), (f"set:{SECRET}", SECRET)]
)
def test_an_unchanged_docker_client_setting_passes(
    host: Host, var: str, record: str, now: str | None
):
    r = shim(host, "ps", **{f"VIBE_SHORT_SLOT_{var}": record, var: now})
    assert r.returncode == 0, r.stderr
    assert host.calls() == [["ps"]]


@pytest.mark.parametrize("var", DOCKER_VARS)
def test_a_missing_record_is_refused(host: Host, var: str):
    r = shim(host, "ps", **{f"VIBE_SHORT_SLOT_{var}": None})
    assert r.returncode == 3, r.stderr
    assert f"VIBE_SHORT_SLOT_{var}" in r.stderr, r.stderr
    assert host.calls() == []


def test_host_run_records_the_settings_and_the_wrapper_holds_the_run_to_them(host: Host):
    cmd = (
        'docker ps >/dev/null; echo "same=$?" >"$SIGNALS/rc"; '
        'DOCKER_CONTEXT=other docker ps 2>"$SIGNALS/err1"; echo "context=$?" >>"$SIGNALS/rc"; '
        '(unset DOCKER_CONFIG; docker ps 2>"$SIGNALS/err2"); echo "config=$?" >>"$SIGNALS/rc"; '
        'DOCKER_HOST=tcp://elsewhere:2375 docker ps 2>/dev/null; echo "host=$?" >>"$SIGNALS/rc"'
    )
    run = host.start("short", command=["sh", "-c", cmd], env={"DOCKER_CONFIG": "/cfg"})
    out = run.finish()
    assert run.rc == 0, out
    rc = (host.signals / "rc").read_text().split()
    assert rc == ["same=0", "context=3", "config=3", "host=3"], (rc, out)
    assert "DOCKER_CONTEXT is set" in (host.signals / "err1").read_text()
    err2 = (host.signals / "err2").read_text()
    assert "DOCKER_CONFIG is unset" in err2 and "/cfg" not in err2


# -- adversarial review of part 4 -----------------------------------------------
# Holes the review found, each closed by the wrapper or the sweep.


@pytest.mark.parametrize("kind", ["volume", "network"])
@pytest.mark.parametrize("suffix", ["a b", "a\tb", "a\nb", "a/b", "a$b", "a:b", "a,b"])
def test_a_new_name_uses_only_docker_s_name_characters(host: Host, kind: str, suffix: str):
    """A new name has only the characters docker allows in a volume's name.
    A network named ``<project>-a b`` passed the prefix check, and the sweep,
    which split ``network ls`` into words, then removed ``<project>-a`` (not
    there) and ``b`` (anyone's).
    """
    name = f"{OWN}-{suffix}"
    r = shim(host, kind, "create", name)
    refused(r, f"docker {kind} create", "[A-Za-z0-9_.-]")
    assert reached(host) == []
    r = shim(host, kind, "create", "--name" if kind == "volume" else "--label", "a=b", name)
    assert r.returncode == 3, r.stderr


def test_the_sweep_removes_a_name_whole_and_nothing_else(host: Host):
    """A stale short-slot network with a space in its name (made before the
    wrapper checked names, or by the real docker): the sweep removes it as
    one name, and leaves a network called by its second word alone.
    """
    host.add_object("networks", "vibe-devshort-old-a b")
    host.add_object("networks", "b")
    host.add_object("networks", "vibe-devshort-old-a")
    run = host.start("short", command=["true"])
    out = run.finish()
    assert run.rc == 0, out
    assert host.names("networks") == ["b"], host.names("networks")


@pytest.mark.parametrize(
    "mount",
    [
        # docker reads --mount as one CSV record: a quoted field keeps its
        # commas, so "type=bind" here is inside the target, or a label.
        'src=fresh,"dst=/x,type=bind"',
        '"volume-label=a,type=bind",source=fresh,target=/d',
        'source=fresh,target=/d,"volume-opt=o=x,type=bind"',
        # A quote docker would reject is refused before docker sees it.
        'type=volume,src=fr"esh,dst=/x',
        '"type=volume,src=fresh,dst=/x',
    ],
)
def test_run_reads_a_mount_as_docker_s_csv_does(host: Host, mount: str):
    r = shim(host, "run", "-d", "--mount", mount, IMAGE, "true")
    assert r.returncode == 3, (mount, r.stderr)
    assert "fresh" in r.stderr or "stray quote" in r.stderr, r.stderr
    assert reached(host) == []
    assert "fresh" not in host.names("volumes")


@pytest.mark.parametrize(
    "mount",
    [
        'type=bind,"source=/srv/a,b",target=/x',
        '"type=bind","src=/srv/a",dst=/x',
        f'"type=volume","source={OWN}-q",target=/x',
        "type=tmpfs,dst=/x",
    ],
)
def test_run_with_a_quoted_mount_docker_reads_as_allowed_passes(host: Host, mount: str):
    r = shim(host, "run", "-d", "--mount", mount, IMAGE, "true")
    assert r.returncode == 0, (mount, r.stderr)


@pytest.mark.parametrize(
    "args",
    [
        ["--name", "free"],
        ["--name=free"],
        ["--name", f"{OWN}x-free"],
        ["-T", "--name", "vibe-devnet-other-capture"],
    ],
)
def test_compose_run_names_its_container_with_the_run_s_prefix(host: Host, args: list[str]):
    """A compose run --name X names the one-off container X, which the sweep
    (by name) would not remove: under a sub-project the teardown's compose
    down does not see it either, so it outlived the run.
    """
    for p in (OWN, f"{OWN}-p"):
        r = shim(host, "compose", "-p", p, "run", "--rm", *args, "devnet-init", "true")
        refused(r, "compose run --name", f"{OWN}-")
    assert [c for c in reached(host) if "run" in c] == []


@pytest.mark.parametrize("p", [OWN, f"{OWN}-p"])
def test_compose_run_with_a_prefixed_name_passes(host: Host, p: str):
    # As tipmon-capture.sh does: --name "$PROJECT-capture".
    args = ["-T", "--no-deps", "--name", f"{p}-capture", "--entrypoint", "python3", "devnet-init"]
    r = shim(host, "compose", "-p", p, "run", *args, "-m", "x")
    assert r.returncode == 0, r.stderr
    r = shim(host, "compose", "-p", p, "run", "--rm", "devnet-init", "true")
    assert r.returncode == 0, r.stderr


def test_the_run_s_own_rm_takes_the_container_s_anonymous_volumes_too(host: Host):
    """An anonymous volume (``-v /path``, a ``--mount`` with no source, an
    image's VOLUME) has a random name, so no name sweep finds it once its
    container is gone: the wrapper's docker rm removes it with the container.
    """
    for i, mount in enumerate((["-v", "/data"], ["--mount", "type=volume,target=/y"])):
        name = f"{OWN}-anon-{i}"
        assert shim(host, "create", "--name", name, *mount, IMAGE, "true").returncode == 0
        assert len(host.names("volumes")) == 1, host.names("volumes")
        rm = ["rm", "-f", name] if i == 0 else ["container", "rm", name]
        r = shim(host, *rm)
        assert r.returncode == 0, r.stderr
        assert host.names("volumes") == [], (rm, host.names("volumes"))


def test_the_short_teardown_removes_anonymous_volumes_of_the_run_s_containers(host: Host):
    cmd = (
        f"docker run -d -v /data {IMAGE} sleep 1; "
        f"docker create --mount type=volume,target=/y {IMAGE} true; "
        'docker volume ls --format "{{.Name}}" >"$SIGNALS/made.volumes"'
    )
    run = host.start("short", command=["sh", "-c", cmd])
    out = run.finish()
    assert run.rc == 0, out
    assert len((host.signals / "made.volumes").read_text().split()) == 2, out
    assert host.names("volumes") == [], host.names("volumes")
    assert host.names("containers") == []


@pytest.mark.parametrize(
    "args",
    [
        ["-Hssh://someone@secret-host", "ps"],
        ["-csecret-host", "ps"],
        ["--host=ssh://someone@secret-host", "ps"],
        ["compose", "-Esecret-host", "ps"],
        ["compose", "--env-file=/opt/secret-host/env", "ps"],
    ],
)
def test_a_refused_option_s_value_is_not_printed(host: Host, args: list[str]):
    """The value of a refused option may be a host or a path: the message
    names the option only.
    """
    r = shim(host, *args)
    assert r.returncode == 3, r.stderr
    assert "secret-host" not in r.stderr, r.stderr
    assert "not allowed before the subcommand" in r.stderr, r.stderr
