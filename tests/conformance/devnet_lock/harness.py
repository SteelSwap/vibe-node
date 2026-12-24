"""Harness for the devnet-lock tests (m7.0.6b): stub programs and a fake lock directory.

``infra/devnet/lib/host-run.sh`` runs here against a temporary lock directory,
with stubs first on PATH:

* ``docker`` keeps its containers, volumes, networks and images in plain files
  under ``STUB_DOCKER_STATE`` (one exclusive file lock per call, since two
  runs call it at once) and appends every call's argv to ``calls.jsonl``.
  ``compose up``/``create`` make the project's container, volume and network;
  ``compose down`` removes every name the project owns; ``run -d`` and
  ``create`` with ``--name`` make that container; ``compose build`` and
  ``buildx`` are only recorded.
* ``ssh`` records its argv and how many bytes it read (for ``devnet-run``).
* ``flock`` and ``timeout``, only where the machine lacks them (CI has the
  util-linux and coreutils programs the devnet host has), with the same
  semantics: ``flock [-n] FD`` locks the inherited descriptor, ``timeout -k G
  N CMD`` signals its whole process group with TERM at N seconds and KILL G
  seconds later.

Nothing here needs Docker, SSH or the devnet host.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
HOST_RUN = REPO / "infra/devnet/lib/host-run.sh"
SHIM = REPO / "infra/devnet/lib/short-slot-bin/docker"
RECORDED = Path(__file__).resolve().parent / "recorded"
LEGACY_HOST_RUN = RECORDED / "host-run.m7.0.6.sh"
LEGACY_DEVNET_RUN = RECORDED / "devnet-run.m7.0.6"
ORACLE_ID = "sha256:" + "ab" * 32
ORACLE_IMAGE = "vibe-node/haskell-oracle:11.2.4"

DOCKER = r"""
import fcntl, json, os, sys
from pathlib import Path

state = Path(os.environ["STUB_DOCKER_STATE"])
argv = sys.argv[1:]
lock = open(state / ".lock", "a")
fcntl.flock(lock, fcntl.LOCK_EX)
with open(state / "calls.jsonl", "a") as fh:
    fh.write(json.dumps(argv) + "\n")

def names(kind):
    p = state / kind
    return [l for l in p.read_text().splitlines() if l] if p.exists() else []

def put(kind, items):
    (state / kind).write_text("".join(f"{i}\n" for i in items))

def images():
    out = {}
    for line in names("images"):
        name, _, ident = line.partition(" ")
        out[name] = ident
    return out

IMAGES = {
    "devnet-init": "vibe-devnet-init:11.2.4",
    "probe": "vibe-devnet-init:11.2.4",
    "haskell-node-1": "vibe-node/haskell-oracle:11.2.4",
    "haskell-node-2": "vibe-node/haskell-oracle:11.2.4",
    "vibe-node": "vibe-devnet-vibe-node:local",
    "devnet-tests": "vibe-devnet-tests:local",
}
VALUED = {"-f", "--file", "-p", "--project-name", "--profile", "--env-file", "--project-directory"}

def compose(args):
    project, i = None, 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] in ("-p", "--project-name"):
            project = args[i + 1]
        i += 2 if args[i] in VALUED else 1
    project = project or os.environ.get("COMPOSE_PROJECT_NAME")
    sub, rest = (args[i], args[i + 1:]) if i < len(args) else ("", [])
    services, skip = [], False
    for a in rest:
        if skip:
            skip = False
        elif a in ("--pull", "--entrypoint", "-e", "--env", "--name", "-u", "-w"):
            skip = True
        elif not a.startswith("-"):
            services.append(a)
    if sub == "config" and "--images" in rest:
        svcs = services or ["devnet-init", "haskell-node-1", "haskell-node-2"]
        print("\n".join(sorted({IMAGES[s] for s in svcs})))
    elif sub in ("up", "create"):
        svcs = services or ["haskell-node-1"]
        put("containers", names("containers") + [f"{project}-{s}-1" for s in svcs])
        put("volumes", names("volumes") + [f"{project}_env"])
        put("networks", names("networks") + [f"{project}_default"])
    elif sub == "down":
        own = lambda n: n.startswith(project + "-") or n.startswith(project + "_")
        for kind in ("containers", "volumes", "networks"):
            put(kind, [n for n in names(kind) if not own(n)])
    elif sub == "logs":
        print("stub logs")

if not argv:
    sys.exit(0)
cmd = argv[0]
if cmd == "ps":
    print("\n".join(names("containers")))
elif cmd in ("volume", "network") and argv[1] == "ls":
    print("\n".join(names(cmd + "s")))
elif cmd == "rm":
    gone = set(a for a in argv[1:] if not a.startswith("-"))
    put("containers", [n for n in names("containers") if n not in gone])
elif cmd in ("volume", "network") and argv[1] == "rm":
    gone = set(argv[2:])
    put(cmd + "s", [n for n in names(cmd + "s") if n not in gone])
elif cmd == "image" and argv[1] == "inspect":
    img = images().get(argv[-1])
    if img is None:
        print(f"Error: No such image: {argv[-1]}", file=sys.stderr)
        sys.exit(1)
    print(f"{img} created 2026-12-23T00:00:00Z" if "Created" in argv[3] else img)
elif cmd == "compose":
    compose(argv[1:])
elif cmd in ("run", "create") and "--name" in argv and ("-d" in argv or cmd == "create"):
    put("containers", names("containers") + [argv[argv.index("--name") + 1]])
"""

SSH = r"""
import json, os, sys
from pathlib import Path

log = Path(os.environ["STUB_SSH_LOG"])
data = b"" if sys.stdin.isatty() else sys.stdin.buffer.read()
with open(log, "a") as fh:
    fh.write(json.dumps({"argv": sys.argv[1:], "stdin_bytes": len(data)}) + "\n")
"""

FLOCK = r"""
import fcntl, sys

args = sys.argv[1:]
fd = int(next(a for a in args if not a.startswith("-")))
try:
    fcntl.flock(fd, fcntl.LOCK_EX | (fcntl.LOCK_NB if "-n" in args else 0))
except BlockingIOError:
    sys.exit(1)
"""

TIMEOUT = r"""
import os, signal, subprocess, sys

args = sys.argv[1:]
kill_after = None
if args[0] == "-k":
    kill_after, args = float(args[1]), args[2:]
limit, cmd = float(args[0]), args[1:]
try:
    os.setpgid(0, 0)
except OSError:
    pass
# GNU timeout passes every descriptor on to the command; so does this stub.
child = subprocess.Popen(cmd, close_fds=False)
try:
    rc = child.wait(timeout=limit)
    sys.exit(rc if rc >= 0 else 128 - rc)
except subprocess.TimeoutExpired:
    pass
signal.signal(signal.SIGTERM, signal.SIG_IGN)
os.killpg(os.getpgrp(), signal.SIGTERM)
try:
    child.wait(timeout=kill_after)
    sys.exit(124)
except subprocess.TimeoutExpired:
    os.killpg(os.getpgrp(), signal.SIGKILL)
"""


def _write(bin_dir: Path, name: str, body: str) -> None:
    path = bin_dir / name
    path.write_text(f"#!{sys.executable}\n{body}")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


# The m7.0.6 host-run.sh edits QUEUE with GNU ``sed -i`` (no suffix); where
# sed is BSD sed, this wrapper gives it the empty suffix BSD sed needs.
SED = """#!/bin/sh
if [ "$1" = -i ]; then shift; exec {sed} -i '' "$@"; fi
exec {sed} "$@"
"""


def install_stubs(bin_dir: Path) -> None:
    """Write the stubs into ``bin_dir``; flock and timeout only where missing."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    _write(bin_dir, "docker", DOCKER)
    _write(bin_dir, "ssh", SSH)
    for name, body in (("flock", FLOCK), ("timeout", TIMEOUT)):
        if shutil.which(name) is None:
            _write(bin_dir, name, body)
    sed = shutil.which("sed")
    gnu = sed and subprocess.run([sed, "--version"], capture_output=True).returncode == 0
    if sed and not gnu:
        path = bin_dir / "sed"
        path.write_text(SED.format(sed=sed))
        path.chmod(0o755)


def wait_for(cond: Callable[[], bool], what: str, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.05)


@dataclass
class Run:
    """One host-run.sh process."""

    proc: subprocess.Popen[str]
    project: str
    run_dir: Path
    signals: Path
    out: str = ""

    def release(self) -> None:
        (self.signals / f"{self.project}.release").touch()

    def started(self) -> bool:
        return (self.signals / f"{self.project}.started").exists()

    def wait_started(self) -> None:
        wait_for(
            lambda: self.started() or self.proc.poll() is not None, f"{self.project} to start"
        )
        assert self.started(), self.finish()

    def finish(self, timeout: float = 30.0) -> str:
        if self.proc.returncode is None or not self.out:
            out, _ = self.proc.communicate(timeout=timeout)
            self.out = out
        return self.out

    @property
    def rc(self) -> int | None:
        return self.proc.returncode


@dataclass
class Host:
    """A fake devnet host: the lock directory DIR and a stub docker."""

    root: Path
    bin: Path = field(init=False)
    dir: Path = field(init=False)
    state: Path = field(init=False)
    signals: Path = field(init=False)
    counter: int = 0
    runs: list[Run] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.bin = self.root / "bin"
        self.dir = self.root / "devnet"
        self.state = self.root / "docker-state"
        self.signals = self.root / "signals"
        for p in (self.dir, self.state, self.signals):
            p.mkdir(parents=True)
        install_stubs(self.bin)
        self.put(
            "images",
            [f"{ORACLE_IMAGE} {ORACLE_ID}", "vibe-devnet-init:11.2.4 sha256:" + "cd" * 32],
        )

    # -- stub docker state -------------------------------------------------
    def names(self, kind: str) -> list[str]:
        p = self.state / kind
        return [line for line in p.read_text().splitlines() if line] if p.exists() else []

    def put(self, kind: str, items: list[str]) -> None:
        (self.state / kind).write_text("".join(f"{i}\n" for i in items))

    def add_resources(self, project: str) -> None:
        """A project's container, volume and network, as compose up makes them."""
        self.put("containers", self.names("containers") + [f"{project}-haskell-node-1-1"])
        self.put("volumes", self.names("volumes") + [f"{project}_env"])
        self.put("networks", self.names("networks") + [f"{project}_default"])

    def owns(self, project: str) -> dict[str, list[str]]:
        return {
            k: [
                n
                for n in self.names(k)
                if n.startswith(project + "-") or n.startswith(project + "_")
            ]
            for k in ("containers", "volumes", "networks")
        }

    def calls(self) -> list[list[str]]:
        p = self.state / "calls.jsonl"
        return [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []

    def env(self, **extra: str) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("VIBE_DEVNET_")}
        env.update(
            PATH=f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}",
            STUB_DOCKER_STATE=str(self.state),
            STUB_SSH_LOG=str(self.root / "ssh.jsonl"),
            SIGNALS=str(self.signals),
        )
        env.update(extra)
        return env

    # -- runs --------------------------------------------------------------
    def slot_dir(self, slot: str) -> Path:
        return self.dir / "short" if slot == "short" else self.dir

    def project(self, slot: str, name: str | None = None) -> str:
        self.counter += 1
        prefix = "vibe-devshort-" if slot == "short" else "vibe-devnet-"
        return f"{prefix}{name or 'test'}-{self.counter:04d}"

    def ship(self, slot: str, project: str, host_run: Path = HOST_RUN) -> Path:
        """What devnet-run's ship step leaves on the host: the run directory."""
        run_dir = self.slot_dir(slot) / "runs" / project
        lib = run_dir / "infra/devnet/lib"
        (lib / "short-slot-bin").mkdir(parents=True)
        shutil.copy(host_run, lib / "host-run.sh")
        shutil.copy(SHIM, lib / "short-slot-bin/docker")
        shutil.copy(
            REPO / "infra/devnet/docker-compose.yml", run_dir / "infra/devnet/docker-compose.yml"
        )
        oracle = run_dir / "infra/haskell-oracle"
        oracle.mkdir(parents=True)
        (oracle / "Dockerfile").write_text("FROM scratch\n")
        (oracle / "README.md").write_text("SOURCE_DATE_EPOCH=1797288911\n")
        pins = run_dir / "packages/vibe-tools/src/vibe/tools/oracle"
        pins.mkdir(parents=True)
        (pins / "toolbox.py").write_text(f'PINNED = "{ORACLE_ID.removeprefix("sha256:")}"\n')
        return run_dir

    def start(
        self,
        slot: str = "long",
        *,
        command: list[str] | None = None,
        duration: str = "10m",
        nowait: bool = False,
        exclusive: bool = False,
        host_run: Path = HOST_RUN,
        name: str | None = None,
        env: dict[str, str] | None = None,
        legacy: bool = False,
    ) -> Run:
        """Start host-run.sh. The default command brings up a stub devnet,
        marks the run started and waits for its release file.
        """
        project = self.project(slot, name)
        run_dir = self.ship(slot, project, host_run)
        if command is None:
            command = [
                "sh",
                "-c",
                'docker compose -f infra/devnet/docker-compose.yml -p "$PROJECT" up -d haskell-node-1'
                ' && touch "$SIGNALS/$PROJECT.started"'
                ' && while [ ! -e "$SIGNALS/$PROJECT.release" ]; do sleep 0.05; done',
            ]
        extra = dict(env or {})
        if not legacy and (slot == "short" or exclusive):
            extra["VIBE_DEVNET_SLOT"] = slot
            extra["VIBE_DEVNET_EXCLUSIVE"] = "1" if exclusive else "0"
        args = [
            "bash",
            str(run_dir / "infra/devnet/lib/host-run.sh"),
            str(self.dir),
            project,
            "conway",
            "test",
            "branch@0123456789ab",
            "devnet-lock test",
            duration,
            "1" if nowait else "0",
            *command,
        ]
        proc = subprocess.Popen(
            args,
            env=self.env(**extra),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        run = Run(proc, project, run_dir, self.signals)
        self.runs.append(run)
        return run

    def holder(self, slot: str) -> str:
        p = self.slot_dir(slot) / "HOLDER"
        return p.read_text() if p.exists() else ""

    def queue(self, slot: str) -> str:
        p = self.slot_dir(slot) / "QUEUE"
        return p.read_text() if p.exists() else ""
