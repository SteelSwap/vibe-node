"""M7.0.6b follow-ups part 3 (VNODE-642), checked without Docker or the host.

* The short-slot docker removes and controls only the run's own compose
  project: each container, volume or network a restricted command names must
  carry ``com.docker.compose.project=$PROJECT``, read through the real docker
  with ``inspect`` (by name or by ID prefix); another project's object, an
  unlabelled one and a missing one are refused, naming the object.
* Before the subcommand it accepts only the options on its allowlists
  (docker's and compose's), and refuses any other, naming it; the short-run
  examples of ``infra/devnet/README.md`` and ``docs/reference/testing.md``
  pass through it.
* A long run's teardown prints how many untagged images built from the tree
  are on the host, read-only; a short run's does not.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
from pathlib import Path

import pytest
from devnet_lock.harness import REPO, SHIM, Host

pytestmark = pytest.mark.unit

OWN = "vibe-devshort-x"
OTHER = "vibe-devnet-other"
P = ["-p", OWN]


def shim(host: Host, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    e = host.short_env(OWN, **env)
    return subprocess.run(["bash", str(SHIM), *args], env=e, capture_output=True, text=True)


def reached(host: Host) -> list[list[str]]:
    """The calls that got past the wrapper's own reads (inspects)."""
    return [c for c in host.calls() if "inspect" not in c[:3]]


# -- decision 2: only the run's own project ------------------------------------

# docker's options before the subcommand that the wrapper allows, cycled
# through the cases so that each restricted command meets some of them.
GLOBALS = [[], ["-D"], ["--log-level=debug"], ["-l", "debug"], ["--debug"]]

# (command words and options, kind of the object it names, arguments after it)
CONTAINER_CMDS = [
    (["rm"], []),
    (["rm", "-f", "-v"], []),
    (["container", "rm"], []),
    (["container", "remove", "-f"], []),
    (["stop"], []),
    (["stop", "-t", "5"], []),
    (["container", "stop", "--time=3"], []),
    (["kill"], []),
    (["kill", "-s", "KILL"], []),
    (["container", "kill", "--signal", "TERM"], []),
    (["restart"], []),
    (["container", "restart", "-t", "1"], []),
    (["pause"], []),
    (["unpause"], []),
    (["container", "pause"], []),
    (["container", "unpause"], []),
    (["start"], []),
    (["container", "start", "-a"], []),
    (["update", "--memory", "1g"], []),
    (["container", "update", "--restart=no"], []),
    (["rename"], [f"{OWN}-new-name"]),
    (["container", "rename"], [f"{OWN}-new-name"]),
    (["exec", "-e", "A=1"], ["true"]),
    (["container", "exec", "-u", "root"], ["sh", "-c", "kill 1"]),
    (["attach", "--detach-keys", "ctrl-x"], []),
    (["container", "attach"], []),
]
VOLUME_CMDS = [["volume", "rm"], ["volume", "remove"], ["volume", "rm", "-f"]]
NETWORK_CMDS = [["network", "rm"], ["network", "remove"]]

CASES = (
    [("containers", cmd, tail) for cmd, tail in CONTAINER_CMDS]
    + [("volumes", cmd, []) for cmd in VOLUME_CMDS]
    + [("networks", cmd, []) for cmd in NETWORK_CMDS]
)
OWNERS = ["own", "other", "unlabelled", "missing"]


def name_of(kind: str) -> str:
    return {"containers": "c-1", "volumes": "v-1", "networks": "n-1"}[kind]


def make(host: Host, kind: str, owner: str, name: str) -> str | None:
    """The object as ``owner`` says; its ID (None if missing)."""
    if owner == "missing":
        return None
    project = {"own": OWN, "other": OTHER, "unlabelled": None}[owner]
    return host.add_object(kind, name, project)


def expect_refusal(r: subprocess.CompletedProcess[str], ref: str, owner: str) -> None:
    assert r.returncode == 3, (r.stdout, r.stderr)
    assert ref in r.stderr, r.stderr
    phrase = {
        "other": f"belongs to project {OTHER}",
        "unlabelled": "has no compose project label",
        "missing": "does not exist",
    }[owner]
    assert phrase in r.stderr, r.stderr
    assert f"only the run's own project {OWN}" in r.stderr, r.stderr


def with_rm_v(args: list[str]) -> list[str]:
    """``args`` as the wrapper passes them on: docker rm (and container rm or
    remove) of the run's own container gets ``-v``, so the container's
    anonymous volumes go with it (adversarial review of follow-ups part 4).
    """
    for i, a in enumerate(args):
        if a == "rm" or (a in ("rm", "remove") and i and args[i - 1] == "container"):
            return [*args[: i + 1], "-v", *args[i + 1 :]]
        if a == "container" and i + 1 < len(args) and args[i + 1] == "remove":
            return [*args[: i + 2], "-v", *args[i + 2 :]]
        if not a.startswith("-") and a not in ("debug", "container"):
            return args
    return args


@pytest.mark.parametrize("by", ["name", "id"])
@pytest.mark.parametrize("owner", OWNERS)
@pytest.mark.parametrize(("i", "case"), list(enumerate(CASES)), ids=lambda v: str(v))
def test_restricted_commands_reach_only_the_own_project(
    host: Host, i: int, case: tuple, owner: str, by: str
):
    kind, cmd, tail = case
    if by == "id" and kind == "volumes":
        pytest.skip("docker knows a volume by its name only")
    name = f"{OWN}-{name_of(kind)}" if owner == "own" else name_of(kind)
    ident = make(host, kind, owner, name)
    ref = name if by == "name" or ident is None else ident[:12]
    if by == "id" and ident is None:
        ref = "0123456789ab"
    glob = GLOBALS[i % len(GLOBALS)]
    args = [*glob, *cmd, ref, *tail]
    r = shim(host, *args)
    if owner == "own":
        assert r.returncode == 0, (args, r.stderr)
        assert reached(host) == [with_rm_v(args)], host.calls()
    else:
        expect_refusal(r, ref, owner)
        assert reached(host) == [], host.calls()


@pytest.mark.parametrize("owner", ["other", "unlabelled", "missing"])
def test_one_foreign_object_refuses_the_whole_command(host: Host, owner: str):
    host.add_object("containers", f"{OWN}-a", OWN)
    make(host, "containers", owner, "b")
    r = shim(host, "rm", "-f", f"{OWN}-a", "b")
    expect_refusal(r, "b", owner)
    assert f"{OWN}-a" in host.names("containers")
    assert reached(host) == []


@pytest.mark.parametrize(
    ("net", "ctr", "refused"),
    [
        ("own", "own", None),
        ("other", "own", "n-1"),
        ("own", "other", "c-1"),
        ("unlabelled", "own", "n-1"),
        ("own", "missing", "c-1"),
    ],
)
@pytest.mark.parametrize(
    "cmd",
    [
        ["network", "disconnect"],
        ["network", "disconnect", "-f"],
        ["network", "connect", "--alias", "x"],
    ],
)
def test_network_connect_and_disconnect_need_both_own(
    host: Host, net: str, ctr: str, refused: str | None, cmd: list[str]
):
    n = f"{OWN}-n-1" if net == "own" else "n-1"
    c = f"{OWN}-c-1" if ctr == "own" else "c-1"
    make(host, "networks", net, n)
    make(host, "containers", ctr, c)
    r = shim(host, "-D", *cmd, n, c)
    if refused is None:
        assert r.returncode == 0, r.stderr
        assert reached(host) == [["-D", *cmd, n, c]]
    else:
        expect_refusal(r, refused, net if refused == "n-1" else ctr)
        assert reached(host) == []


@pytest.mark.parametrize("owner", OWNERS)
@pytest.mark.parametrize("head", [["cp"], ["container", "cp"]])
def test_cp_checks_the_container_side(host: Host, owner: str, head: list[str]):
    name = f"{OWN}-c-1" if owner == "own" else "c-1"
    make(host, "containers", owner, name)
    for args in (
        [*head, "./local.txt", f"{name}:/tmp/x"],
        [*head, "-a", f"{name}:/etc/hosts", "-"],
    ):
        host.put("calls.jsonl", [])
        r = shim(host, *args)
        if owner == "own":
            assert r.returncode == 0, r.stderr
            assert reached(host) == [args]
        else:
            expect_refusal(r, name, owner)
            assert reached(host) == []


def test_cp_between_local_paths_names_no_container(host: Host):
    # A path with a slash before its colon is local, as docker reads it.
    r = shim(host, "cp", "./a:b", "/tmp/c")
    assert r.returncode == 0, r.stderr


def test_an_id_prefix_resolves_like_a_name(host: Host):
    ident = host.add_object("containers", f"{OWN}-node", OWN)
    other = host.add_object("containers", "vibe-devnet-other-node", OTHER)
    assert shim(host, "stop", ident[:8]).returncode == 0
    r = shim(host, "kill", other[:8])
    expect_refusal(r, other[:8], "other")
    assert "vibe-devnet-other" in r.stderr


def test_after_double_dash_every_argument_is_an_object(host: Host):
    host.add_object("containers", f"{OWN}-a", OWN)
    r = shim(host, "rm", "--", f"{OWN}-a", "-x")
    expect_refusal(r, "-x", "missing")


def test_the_wrapper_labels_its_docker_run_containers_with_the_project(host: Host):
    r = shim(host, "run", "-d", "vibe-devnet-init:11.2.4", "sleep", "1d")
    assert r.returncode == 0, r.stderr
    run = next(c for c in host.calls() if c[:1] == ["run"])
    assert f"com.docker.compose.project={OWN}" in run
    name = run[run.index("--name") + 1]
    # So the run can stop and remove its own detached container.
    assert shim(host, "stop", name).returncode == 0
    assert shim(host, "rm", "-f", name).returncode == 0
    assert name not in host.names("containers")


@pytest.mark.parametrize(
    "label",
    [
        ["--label", f"com.docker.compose.project={OTHER}"],
        ["-l", f"com.docker.compose.project={OTHER}"],
        [f"--label=com.docker.compose.project={OTHER}"],
    ],
)
def test_docker_run_cannot_claim_another_project(host: Host, label: list[str]):
    r = shim(host, "run", "-d", *label, "vibe-devnet-init:11.2.4", "true")
    assert r.returncode == 3, r.stderr
    assert "com.docker.compose.project" in r.stderr
    assert reached(host) == []


def test_compose_of_the_own_project_still_removes_and_controls(host: Host):
    for sub in (["down", "-v", "--remove-orphans"], ["rm", "-f"], ["stop"], ["kill"]):
        r = shim(host, "compose", *P, *sub)
        assert r.returncode == 0, (sub, r.stderr)
        assert ["compose", *P, *sub] in host.calls()
    for args in (["compose", "-p", OTHER, "down"], ["compose", "-p", OTHER, "kill"]):
        assert shim(host, *args).returncode == 3


def test_read_only_commands_are_not_restricted(host: Host):
    host.add_object("containers", "vibe-devnet-other-node", OTHER)
    for args in (
        ["ps", "-a"],
        ["logs", "vibe-devnet-other-node"],
        ["inspect", "vibe-devnet-other-node"],
        ["container", "inspect", "vibe-devnet-other-node"],
        ["volume", "ls"],
        ["network", "ls"],
    ):
        assert shim(host, *args).returncode == 0, args


# -- decision 5: an allowlist of options before the subcommand -----------------


@pytest.mark.parametrize(
    ("args", "option"),
    [
        (["--context", "other", "ps"], "--context"),
        (["--context=other", "ps"], "--context"),
        (["-c", "other", "ps"], "-c"),
        (["-H", "unix:///x.sock", "ps"], "-H"),
        (["--host=tcp://x:2375", "ps"], "--host"),
        (["--config", "/x", "ps"], "--config"),
        (["--tls", "ps"], "--tls"),
        (["--tlsverify", "ps"], "--tlsverify"),
        (["--tlscacert", "x", "ps"], "--tlscacert"),
        (["--whatever", "ps"], "--whatever"),
        # A short option's attached text is never printed (it may be a
        # host or a path, adversarial review of follow-ups part 4).
        (["-Dx", "ps"], "-D"),
        (["--", "ps"], "--"),
        (["-D", "--context", "x", "rmi", "busybox"], "--context"),
        (["--context", "other", "rmi", "busybox"], "--context"),
        (["-H", "unix:///x.sock", "image", "prune"], "-H"),
        (["-D", "--config", "/x", "volume", "prune"], "--config"),
        (["--context", "x", "compose", *P, "up", "--scale", "x=2"], "--context"),
        # Compose's own options before its subcommand.
        (["compose", "--env-file", "x.env", *P, "ps"], "--env-file"),
        (["compose", "--env-file=x.env", "ps"], "--env-file"),
        (["compose", "--compatibility", "ps"], "--compatibility"),
        (["compose", "--all-resources", *P, "down"], "--all-resources"),
        (["compose", "--verbose", "ps"], "--verbose"),
        (["compose", "-x", "ps"], "-x"),
        (["compose", "-f", "f.yml", "--unknown", "v", "up", "-d"], "--unknown"),
        (["-l", "debug", "compose", "--host", "x", "ps"], "--host"),
    ],
)
def test_options_off_the_allowlist_are_refused(host: Host, args: list[str], option: str):
    r = shim(host, *args)
    assert r.returncode == 3, (r.stdout, r.stderr)
    assert f"option {option} is not allowed before the subcommand" in r.stderr, r.stderr
    assert host.calls() == []


@pytest.mark.parametrize(
    "args",
    [
        ["-D", "ps"],
        ["--debug", "ps"],
        ["-l", "debug", "ps"],
        ["--log-level", "info", "ps"],
        ["--log-level=debug", "ps"],
        ["-ldebug", "ps"],
        ["-D", "-l", "warn", "volume", "ls"],
        ["--version"],
        ["-v"],
        ["--help"],
        ["-h"],
        [],
        ["compose", "-f", "f.yml", *P, "ps"],
        ["compose", "--file=f.yml", f"--project-name={OWN}", "ps"],
        ["compose", "-ff.yml", f"-p{OWN}", "ps"],
        ["compose", "-f", "a.yml", "-f", "b.yml", f"-p={OWN}", "ps"],
        ["compose", "--profile", "vibe", "--profile=tests", *P, "ps"],
        ["compose", "--project-directory", ".", *P, "ps"],
        ["compose", "--project-directory=.", "--workdir", ".", *P, "ps"],
        [
            "compose",
            "--ansi",
            "never",
            "--progress=plain",
            "--parallel",
            "2",
            "--dry-run",
            *P,
            "ps",
        ],
        ["-D", "compose", "-f", "f.yml", *P, "logs", "--no-color"],
        ["--log-level=debug", "compose", *P, "down", "-v", "--remove-orphans"],
    ],
)
def test_allowlisted_options_pass_unchanged(host: Host, args: list[str]):
    r = shim(host, *args)
    assert r.returncode == 0, (args, r.stderr)
    if args:
        assert host.calls()[-1] == args, host.calls()


def test_global_options_stay_in_front_of_a_rewritten_command(host: Host):
    assert shim(host, "-D", "compose", *P, "up", "-d", "haskell-node-1").returncode == 0
    assert [
        "-D",
        "compose",
        *P,
        "up",
        "--no-build",
        "--pull",
        "never",
        "-d",
        "haskell-node-1",
    ] in (host.calls())
    assert (
        shim(host, "-l", "debug", "run", "--rm", "vibe-devnet-init:11.2.4", "true").returncode == 0
    )
    run = host.calls()[-1]
    assert run[:4] == ["-l", "debug", "run", "--pull=never"], run


@pytest.mark.parametrize(
    ("args", "named"),
    [
        (["-D", "rmi", "busybox"], "rmi"),
        (["-l", "debug", "image", "prune"], "image prune"),
        (["--log-level=debug", "system", "prune"], "system prune"),
        (["--debug", "-D", "volume", "prune"], "volume prune"),
        (["-l", "info", "compose", *P, "up", "--scale", "x=2"], "compose up --scale"),
        (["compose", "--profile", "vibe", "-f", "f.yml", "scale", "x=2"], "compose scale"),
        (["compose", "--project-directory=.", "down", "--rmi", "all"], "compose down --rmi"),
        (["compose", "--ansi", "never", "-p", OWN, "up", "--build"], None),
        (["-D", "build", "."], None),
    ],
)
def test_subcommand_checks_still_apply_past_allowlisted_options(
    host: Host, args: list[str], named: str | None
):
    r = shim(host, *args)
    assert r.returncode == 3, (r.stdout, r.stderr)
    if named:
        assert f"docker {named}:" in r.stderr, r.stderr
    assert reached(host) == [] or all("config" in c for c in reached(host)), host.calls()


# The documented short-run examples: every `devnet-run --slot short` command
# in the two docs, the script it runs, and each docker call of that script.
DOCS = [REPO / "infra/devnet/README.md", REPO / "docs/reference/testing.md"]


def doc_short_commands() -> list[tuple[str, list[str]]]:
    out = []
    for doc in DOCS:
        blocks = re.findall(r"```bash\n(.*?)```", doc.read_text(), re.S)
        for block in blocks:
            for cmd in block.replace("\\\n", " ").splitlines():
                cmd = cmd.strip()
                if cmd.startswith("infra/devnet/devnet-run") and "--slot short" in cmd:
                    words = shlex.split(cmd)
                    tail = words[words.index("--") + 1 :]
                    if tail[:1] == ["env"]:
                        tail = tail[1:]
                    while tail and re.fullmatch(r"[A-Z_]+=.*", tail[0]):
                        tail = tail[1:]
                    out.append((f"{doc.name}: {cmd}", tail))
    return out


def cut(text: str) -> str:
    """``text`` up to its first unquoted ``)``, ``|``, ``;``, ``&``, ``<`` or
    ``>`` (a redirection's file descriptor digit dropped too).
    """
    quote = ""
    for i, ch in enumerate(text):
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
        elif ch in ")|;&<>":
            head = text[:i]
            if ch in "<>":
                head = re.sub(r"\s\d$", "", head)
            return head
    return text


def script_docker_calls(script: Path, project: str) -> list[list[str]]:
    """Each docker call of ``script``, read statically: ``NAME=(docker ...)``
    arrays, each ``"${NAME[@]}" ...`` call of one, and plain ``docker ...``
    lines, with ``$PROJECT`` filled in.
    """
    text = script.read_text().replace("\\\n", " ")
    arrays = {
        m.group(1): shlex.split(m.group(2).replace('"$PROJECT"', project))
        for m in re.finditer(r"^\s*(\w+)=\((docker [^)]*)\)\s*$", text, re.M)
    }
    calls = []
    for line in text.splitlines():
        if re.match(r"^\s*(\w+)=\(docker ", line) or line.lstrip().startswith("#"):
            continue
        for name, words in arrays.items():
            for m in re.finditer(r'"\$\{' + name + r'\[@\]\}"', line):
                calls.append(words[1:] + shlex.split(cut(line[m.end() :])))
        for m in re.finditer(r"(?:^|[\s;(&|])docker\s", line):
            calls.append(shlex.split(cut(line[m.end() :])))
    return calls


SCENARIO_SH = REPO / "infra/devnet/scripts/scenario.sh"


def scenario_docker_calls(argv: list[str], project: str) -> list[list[str]]:
    """The docker calls of ``scenario.sh ARGV``, which hands off to the Python
    scenario runner: its dry run, with ``$PROJECT`` set, lists them (each
    ``docker ...`` command it would run, container IDs as ``<service>``).
    """
    import argparse

    from vibe.tools.oracle import scenarios as sc

    ap = argparse.ArgumentParser()
    ap.add_argument("scenario")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--subject", default="both")
    ap.add_argument("--duration", type=int, default=None)
    a, _ = ap.parse_known_args(argv)
    subjects = {"both": ["haskell", "vibe"], "haskell": ["haskell"], "vibe": ["vibe"]}[a.subject]
    said: list[str] = []
    import tempfile

    with tempfile.TemporaryDirectory() as out:
        sc.run_scenario(
            sc.make_plan(a.scenario, a.seed, a.duration),
            subjects,
            project,
            Path(out),
            dry_run=True,
            say=said.append,
        )
    return [shlex.split(line[2:])[1:] for line in said if line.startswith("+ docker ")]


SHORT_COMMANDS = doc_short_commands()

#: Documented scripts with fewer docker calls than the smoke runs' four or more, by
#: their exact count: the tcp lane (m7.0.15b) is one ``compose run`` of devnet-tests.
EXACT_CALLS = {REPO / "infra/devnet/scripts/run_tcp_tests.sh": 1}


def test_the_docs_have_short_run_examples():
    # Both docs show the plain short smoke and the --require-image-commit run.
    assert len(SHORT_COMMANDS) >= 4, SHORT_COMMANDS


@pytest.mark.parametrize(("where", "command"), SHORT_COMMANDS, ids=[w for w, _ in SHORT_COMMANDS])
def test_documented_short_run_examples_pass_the_wrapper(
    host: Host, where: str, command: list[str]
):
    script = REPO / command[0]
    assert script.is_file(), where
    if script == SCENARIO_SH:
        calls = scenario_docker_calls(command[1:], OWN)
    else:
        calls = script_docker_calls(script, OWN)
    if script in EXACT_CALLS:
        assert len(calls) == EXACT_CALLS[script], (where, calls)
    else:
        assert len(calls) >= 4, (where, calls)
    for repo in ("vibe-devnet-vibe-node", "vibe-devnet-tests"):
        host.add_image(
            f"{repo}:local",
            "sha256:" + repo.encode().hex()[:64].ljust(64, "0"),
            "2026-12-23T00:00:00Z",
        )
    for args in calls:
        if script == SCENARIO_SH and args[0] != "compose":
            # The dry run names containers as <service> (each resolved by the
            # runner's own `compose -p PROJECT-h|-v ps -q SERVICE`), so the
            # fake host cannot replay these. Check what they reach instead: only
            # the run's own sub-projects' networks and containers.
            assert_own_object_call(args, OWN, where)
            continue
        r = shim(host, *args)
        assert r.returncode == 0, (where, args, r.stderr)


def assert_own_object_call(args: list[str], project: str, where: str) -> None:
    """A dry-run docker call of the scenario runner reaches only its own sub-projects."""
    refs = [a for a in args[1:] if not a.startswith("-") and a not in ("disconnect", "connect")]
    for ref in refs:
        if args[0] == "network" and "_" in ref:
            assert re.fullmatch(rf"{re.escape(project)}-[hv]_[\w-]+", ref), (where, args)
        elif ref.startswith("<"):
            assert re.fullmatch(r"<[\w-]+>(:/out/[\w./-]*)?", ref), (where, args)


# -- decision 3: the dangling count in a long teardown -------------------------

COMPOSE_LABELS = "com.docker.compose.project", "com.docker.compose.service"


def dangling(host: Host) -> None:
    """Untagged images: four of the tree's builds and five that are not."""

    def add(n: int, project: str | None, service: str | None) -> None:
        labels = {}
        if project:
            labels[COMPOSE_LABELS[0]] = project
        if service:
            labels[COMPOSE_LABELS[1]] = service
        host.add_dangling("sha256:" + f"{n:02x}" * 32, labels)

    add(1, "vibe-devnet-a-0001", "vibe-node")
    add(2, "vibe-devnet-b-0002", "devnet-tests")
    add(3, "vibe-devnet-b-0002", "vibe-uv-standin")
    add(4, "vibe-devnet-c-0003", "devnet-init")
    add(5, None, None)  # unlabelled (a plain docker build)
    add(6, "other-project", "vibe-node")  # another workload's compose build
    add(7, "vibe-devnet-c-0003", "haskell-node-1")  # not a tree-built service
    add(8, "vibe-devshort-d-0004", "vibe-node")  # the short slot never builds
    add(9, None, "vibe-node")


def test_a_long_teardown_prints_the_dangling_count(host: Host):
    dangling(host)
    run = host.start("long", command=["true"])
    out = run.finish()
    assert run.rc == 0, out
    line = "devnet-run: 4 untagged vibe-devnet-* images on the host (not pruned)"
    assert line in out, out
    assert "vibe-devnet-vibe-node 1, vibe-devnet-tests 2, vibe-devnet-init 1" in out, out
    # Read-only: listed and inspected, never removed or pruned.
    for c in host.calls():
        assert "prune" not in c and c[:2] not in (["image", "rm"], ["rmi"]), c


def test_the_dangling_count_is_printed_with_none(host: Host):
    run = host.start("long", command=["true"])
    out = run.finish()
    assert "devnet-run: 0 untagged vibe-devnet-* images on the host (not pruned)" in out, out


def test_an_exclusive_teardown_prints_it_and_a_short_one_does_not(host: Host):
    dangling(host)
    run = host.start("long", exclusive=True, command=["true"])
    assert "4 untagged vibe-devnet-* images" in run.finish(), run.out
    run = host.start("short", command=["true"])
    out = run.finish()
    assert run.rc == 0, out
    assert "untagged" not in out, out


@pytest.mark.parametrize("head", [["rename"], ["container", "rename"]])
def test_rename_keeps_the_container_in_the_slot_s_sweep(host: Host, head: list[str]):
    """An own container renamed out of ``$PROJECT-`` would escape the
    teardown's sweep (by name prefix) and outlive the run.
    """
    host.add_object("containers", f"{OWN}-a", OWN)
    r = shim(host, *head, f"{OWN}-a", "free-name")
    assert r.returncode == 3, r.stderr
    assert "free-name" in r.stderr and f"starts with {OWN}-" in r.stderr, r.stderr
    assert reached(host) == []
    assert shim(host, *head, f"{OWN}-a", f"{OWN}-b").returncode == 0


# -- adversarial review of part 3: holes found and closed ----------------------


def own_and_foreign_containers(host: Host) -> None:
    host.add_object("containers", f"{OWN}-c-1", OWN)
    host.add_object("containers", "c-1", OTHER)


@pytest.mark.parametrize(
    "args",
    [
        # docker's flag parser reads a cluster of short options as each of
        # them; the last one that takes a value takes the next argument. So
        # these name the own container as -e's, -u's or -w's value and exec
        # in the foreign one.
        ["exec", "-ie", f"{OWN}-c-1", "c-1", "sh"],
        ["exec", "-de", f"{OWN}-c-1", "c-1", "true"],
        ["container", "exec", "-itu", f"{OWN}-c-1", "c-1", "true"],
        ["-D", "exec", "-iw", f"{OWN}-c-1", "c-1", "true"],
    ],
)
def test_exec_finds_its_container_past_a_cluster_of_short_options(host: Host, args: list[str]):
    own_and_foreign_containers(host)
    r = shim(host, *args)
    expect_refusal(r, "c-1", "other")
    assert reached(host) == []


@pytest.mark.parametrize(
    "args",
    [
        # An option the wrapper does not know might take a value, and then
        # the container is the argument after it: refused, naming it.
        ["exec", "--future-opt", f"{OWN}-c-1", "c-1", "true"],
        ["exec", "-iX", f"{OWN}-c-1", "c-1", "true"],
        ["attach", "--future-opt", f"{OWN}-c-1", "c-1"],
        ["rename", "--future-opt", f"{OWN}-c-1", "c-1", f"{OWN}-new"],
        ["network", "connect", "--future-opt", f"{OWN}-n-1", f"{OWN}-n-1", "c-1"],
        ["network", "disconnect", "--future-opt", f"{OWN}-n-1", f"{OWN}-c-1", "c-1"],
    ],
)
def test_commands_with_a_positional_role_refuse_unknown_options(host: Host, args: list[str]):
    own_and_foreign_containers(host)
    host.add_object("networks", f"{OWN}-n-1", OWN)
    bad = next(a for a in args if a.startswith("-") and a != "-D")
    r = shim(host, *args)
    assert r.returncode == 3, (r.stdout, r.stderr)
    assert bad in r.stderr and "not one the wrapper knows" in r.stderr, r.stderr
    assert reached(host) == []


@pytest.mark.parametrize(
    "args",
    [
        ["exec", "-it", f"{OWN}-c-1", "sh", "-c", "kill -0 1"],
        ["exec", "-ie", "A=1", f"{OWN}-c-1", "true"],
        ["exec", "-eA=1", "-u", "root", "-w", "/x", f"{OWN}-c-1", "ls", "-l", "c-1"],
        ["exec", "--env=A=1", "--detach-keys", "ctrl-x", f"{OWN}-c-1", "true"],
        ["exec", "-i=true", f"{OWN}-c-1", "true"],
        ["container", "exec", "--privileged", "--", f"{OWN}-c-1", "true"],
        ["attach", "--no-stdin", "--sig-proxy=false", f"{OWN}-c-1"],
        [
            "network",
            "connect",
            "--gw-priority",
            "5",
            "--ip",
            "10.0.0.2",
            f"{OWN}-n-1",
            f"{OWN}-c-1",
        ],
        ["network", "disconnect", "-f", f"{OWN}-n-1", f"{OWN}-c-1"],
    ],
)
def test_known_options_of_those_commands_still_pass(host: Host, args: list[str]):
    own_and_foreign_containers(host)
    host.add_object("networks", f"{OWN}-n-1", OWN)
    r = shim(host, *args)
    assert r.returncode == 0, (args, r.stderr)
    assert reached(host) == [args]


def down_calls(host: Host) -> list[list[str]]:
    return [c for c in host.calls() if "down" in c]


@pytest.mark.parametrize("flag", [["-v"], ["--volumes"], ["--volumes=true"], ["-v", "-t", "1"]])
@pytest.mark.parametrize("owner", ["other", "unlabelled"])
def test_compose_down_volumes_removes_no_foreign_volume_a_compose_file_names(
    host: Host, flag: list[str], owner: str
):
    """``compose down -v`` removes each non-external volume of the compose file
    by its name, whatever its project label (checked against compose v2.38
    on the local machine): a file that names another run's volume must not
    remove it.
    """
    host.add_object("volumes", "v-1", OTHER if owner == "other" else None)
    (host.state / "compose-volumes.json").write_text(
        json.dumps([["env", f"{OWN}_env", False], ["data", "v-1", False]])
    )
    host.add_object("volumes", f"{OWN}_env", OWN)
    r = shim(host, "compose", "-f", "f.yml", *P, "down", *flag)
    expect_refusal(r, "v-1", owner)
    assert down_calls(host) == []


def test_compose_down_volumes_passes_for_own_missing_and_external_volumes(host: Host):
    host.add_object("volumes", f"{OWN}_env", OWN)
    host.add_object("volumes", "v-ext", OTHER)
    (host.state / "compose-volumes.json").write_text(
        json.dumps(
            [["env", f"{OWN}_env", False], ["gone", f"{OWN}_gone", False], ["ext", "v-ext", True]]
        )
    )
    args = ["compose", "-f", "f.yml", *P, "down", "-v", "--remove-orphans"]
    r = shim(host, *args)
    assert r.returncode == 0, r.stderr
    assert down_calls(host) == [args]


def test_compose_down_without_volumes_reads_no_config(host: Host):
    (host.state / "compose-volumes.json").write_text(json.dumps([["data", "v-1", False]]))
    host.add_object("volumes", "v-1", OTHER)
    for args in (["compose", *P, "down"], ["compose", *P, "down", "--remove-orphans", "-t", "1"]):
        host.put("calls.jsonl", [])
        assert shim(host, *args).returncode == 0
        assert host.calls() == [args]


@pytest.mark.parametrize(
    "args",
    [
        ["context", "use", "other"],
        ["context", "create", "other", "--docker", "host=tcp://x:2375"],
        ["context", "rm", "other"],
        ["context", "remove", "other"],
        ["context", "update", "default", "--docker", "host=tcp://x:2375"],
        ["context", "import", "other", "f.tar"],
        ["-D", "context", "use", "default"],
    ],
)
def test_the_short_slot_does_not_change_docker_s_contexts(host: Host, args: list[str]):
    """``docker context use`` changes where every later docker command of
    every run goes (the teardowns' included); it is --context made lasting.
    """
    r = shim(host, *args)
    assert r.returncode == 3, (r.stdout, r.stderr)
    assert "docker context" in r.stderr, r.stderr
    assert host.calls() == []


@pytest.mark.parametrize("args", [["context", "ls"], ["context", "inspect"], ["context", "show"]])
def test_context_reads_pass(host: Host, args: list[str]):
    assert shim(host, *args).returncode == 0
    assert host.calls() == [args]


def test_compose_down_volumes_refuses_a_model_it_cannot_read(host: Host):
    # A volume printed without its name (another compose's format): fail closed.
    (host.state / "compose-volumes.json").write_text(
        json.dumps([["env", f"{OWN}_env", False], ["data", None, False]])
    )
    r = shim(host, "compose", *P, "down", "-v")
    assert r.returncode == 3, r.stderr
    assert "cannot read the compose file's volume names" in r.stderr, r.stderr
    assert down_calls(host) == []
