"""Harness for the devnet-lock tests (m7.0.6b): stub programs and a fake lock directory.

``infra/devnet/lib/host-run.sh`` runs here against a temporary lock directory,
with stubs first on PATH:

* ``docker`` keeps its containers, volumes, networks and images in plain files
  under ``STUB_DOCKER_STATE`` (one exclusive file lock per call, since two
  runs call it at once) and appends every call's argv to ``calls.jsonl``, and
  to ``fds.jsonl`` whether descriptors 7 and 9 (the two lock descriptors) and
  8 (a QUEUE.lock) were open in it, and which of its open descriptors, at any
  number, is one of the lock files under ``STUB_LOCK_DIR`` (``LOCK`` and
  ``QUEUE.lock`` of either slot; read from ``/proc/self/fd``, else
  ``/dev/fd``). ``compose up``/``create`` make the project's container, volume
  and network; ``compose down`` removes every name the project owns; ``run
  -d`` and ``create`` with ``--name`` make that container. ``compose build``
  of a repo-built service (vibe-node, vibe-relay, devnet-tests,
  vibe-uv-standin) makes a new image under ``<repo>:$VIBE_DEVNET_IMAGE_TAG``
  (default ``local``) labelled with ``$VIBE_DEVNET_REVISION``, as the compose
  file's ``build.labels`` does, and so does ``compose build devnet-init``,
  under its one tag ``vibe-devnet-init:11.2.4``. With the chaos override
  (``-f ...docker-compose.chaos.yml``) ``vibe-relay`` builds
  ``vibe-devnet-chaos-vibe:$VIBE_DEVNET_IMAGE_TAG`` and ``haskell-relay``
  ``vibe-devnet-chaos-haskell:11.2.4``, each also labelled with its
  repository (``dev.vibe-node.devnet.repository``), as the override's
  ``build.labels`` do (m7.0.14). Other builds and ``buildx`` are only
  recorded. ``tag``, ``image ls REPO`` and ``image rm`` work on the image
  file; ``image inspect -f`` fills in ``{{.Id}}``, ``{{.Created}}``,
  ``{{json .Metadata.LastTagTime}}`` and the revision label
  (``image-meta.json`` holds each image ID's creation time, label and last
  tag time; a build or ``tag`` sets the tag time to now). ``image inspect``
  resolves ``docker.io/library/NAME`` and ``NAME@DIGEST`` to ``NAME``, as
  docker does; ``image rm`` refuses the names in ``STUB_RM_REFUSE`` with
  docker's conflict error (an image a stopped container uses), and
  ``STUB_REPO_REF`` (a format with ``{repo}`` and ``{tag}``) is how a compose
  file names the repo-built images (default ``{repo}:{tag}``).
  Containers, volumes and networks carry a compose project label
  (``objects.json``: kind -> name -> ID and project, none for unlabelled):
  ``compose up``/``create`` label theirs with the project, ``run``/``create
  --name`` with its ``--label com.docker.compose.project=P``, and
  ``container``/``volume``/``network inspect -f`` resolve a name, or an ID
  prefix (containers and networks; volumes have no ID), and render that label
  (follow-ups part 3). Dangling images (``image-meta.json`` entries marked
  ``dangling``, with their labels) are listed by ``image ls -q --no-trunc
  --filter dangling=true`` and read by ``image inspect -f FMT ID...``.
  ``compose config`` (no ``--images``) prints the normalised model's
  top-level volumes from ``compose-volumes.json`` ([key, name, external]
  each, a null name printed without one; by default the project's own
  ``<project>_env``), as compose prints them, with a decoy ``name:`` label
  under each, and ``compose config --volumes`` their keys. ``volume create``
  and ``network create`` make the object under its name (a volume with none
  gets a random one, as docker gives it), labelled with the last ``--label
  com.docker.compose.project=P``; ``run``/``create`` make the named volume
  of each ``-v NAME:PATH`` or ``--mount`` (type volume) ``source=NAME`` that
  does not exist yet, unlabelled, as docker does (follow-ups part 4), and an
  anonymous volume (a random name) for each ``-v PATH`` or ``--mount`` with
  no source of a container they keep, which ``rm -v`` removes with it.
  docker's own options before the subcommand (``-D``, ``--debug``, ``-l X``,
  ``--log-level=X``) are recorded and skipped.
  The label sweep (follow-ups part 4, last item): ``ps``, ``volume ls`` and
  ``network ls`` take ``--filter label=K`` (the label present) or
  ``label=K=V`` (that value), as docker's filters do, and render
  ``{{.Names}}``, ``{{.Name}}``, ``{{.ID}}`` and ``{{json (.Label "K")}}`` (a
  missing label as ``""``) one object per line. ``rm`` and ``network rm``
  find an object by name or ID prefix, ``volume rm`` by name; a missing one
  is reported on stderr and the rest still go (exit 1, but 0 for ``rm -f``,
  as docker 28 does), and ``volume rm`` of a volume a container still uses
  is refused (``objects.json``'s ``uses``). An object marked ``vanish`` is
  listed once, by the first list with a label filter, although it is gone (another client removed it between the
  list and the removal). ``compose up``/``create`` also make the objects of
  ``compose-extra.json`` ([kind, name] each) under the project's label, as a
  compose file's ``name:`` and ``container_name:`` make them.
* ``ssh`` records its argv and how many bytes it read (for ``devnet-run``).
* fd probes (``Host.probe()``, for the tests that ask): a wrapper in front of
  each program host-run.sh starts (``PROBED``, docker aside) that appends
  its name, which of descriptors 7, 8 and 9 are open in it, and its
  arguments to ``probes.tsv``, then runs the program.
* ``flock`` and ``timeout``, only where the machine lacks them (CI has the
  util-linux and coreutils programs the devnet host has), with the same
  semantics: ``flock [-n] FD`` locks the inherited descriptor, ``timeout -k G
  N CMD`` signals its whole process group with TERM at N seconds and KILL G
  seconds later.

Nothing here needs Docker, SSH or the devnet host.
"""

from __future__ import annotations

import hashlib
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
# The docker client settings host-run.sh records for the short slot.
DOCKER_VARS = ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG")

DOCKER = r"""
import datetime, fcntl, hashlib, json, os, re, sys, time
from pathlib import Path

state = Path(os.environ["STUB_DOCKER_STATE"])
argv = sys.argv[1:]

def is_open(fd):
    try:
        os.fstat(fd)
        return True
    except OSError:
        return False

def lock_fds():
    # Every open descriptor, at any number, that is one of the lock files.
    root = os.environ.get("STUB_LOCK_DIR")
    if not root:
        return []
    keys = {}
    for rel in ("LOCK", "QUEUE.lock", "short/LOCK", "short/QUEUE.lock"):
        try:
            st = os.stat(os.path.join(root, rel))
        except OSError:
            continue
        keys[(st.st_dev, st.st_ino)] = rel
    fd_dir = "/proc/self/fd" if os.path.isdir("/proc/self/fd") else "/dev/fd"
    held = []
    for name in os.listdir(fd_dir):
        try:
            st = os.fstat(int(name))
        except (OSError, ValueError):
            continue
        rel = keys.get((st.st_dev, st.st_ino))
        if rel:
            held.append(f"{name}:{rel}")
    return sorted(held)

fds = {str(fd): is_open(fd) for fd in (7, 8, 9)}
locks = lock_fds()
lock = open(state / ".lock", "a")
fcntl.flock(lock, fcntl.LOCK_EX)
with open(state / "calls.jsonl", "a") as fh:
    fh.write(json.dumps(argv) + "\n")
with open(state / "fds.jsonl", "a") as fh:
    fh.write(json.dumps({"argv": argv, "fds": fds, "locks": locks}) + "\n")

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

def put_images(table):
    put("images", [f"{n} {i}" for n, i in table.items()])

def meta():
    p = state / "image-meta.json"
    return json.loads(p.read_text()) if p.exists() else {}

KINDS = {"container": "containers", "volume": "volumes", "network": "networks"}
PROJECT_LABEL = "com.docker.compose.project"

def objects():
    p = state / "objects.json"
    return json.loads(p.read_text()) if p.exists() else {}

def ident_of(kind, name):
    return (objects().get(kind, {}).get(name) or {}).get("id") or hashlib.sha256(
        f"{kind}:{name}".encode()
    ).hexdigest()

def label_object(kind, name, project, uses=()):
    o = objects()
    ident = hashlib.sha256(f"{kind}:{name}".encode()).hexdigest()
    o.setdefault(kind, {})[name] = {"id": ident, "project": project, "uses": list(uses)}
    (state / "objects.json").write_text(json.dumps(o))

def resolve_ref(kind, ref):
    # The name docker finds for REF: an exact name, else a unique ID prefix
    # (a volume is known by its name only); None if there is none.
    known = names(kind)
    ref = ref.removeprefix("/") if kind == "containers" else ref
    if ref in known:
        return ref
    if kind == "volumes" or not ref:
        return None
    hits = [n for n in known if ident_of(kind, n).startswith(ref)]
    return hits[0] if len(hits) == 1 else None

LS_LABEL = re.compile(r"\{\{json \(\.Label \"([^\"]+)\"\)\}\}")

def listing(kind, args):
    # ps -a / volume ls / network ls: docker's label filters and the format.
    fmt = args[args.index("--format") + 1] if "--format" in args else "{{.Name}}"
    filters = [args[i + 1] for i, a in enumerate(args[:-1]) if a == "--filter"]
    filters += [a.partition("=")[2] for a in args if a.startswith("--filter=")]
    o = objects()
    info = o.get(kind, {})
    # A vanished object shows up once, in a list by label (the label sweep's).
    labelled = any(f.startswith("label=") for f in filters)
    rows = names(kind) + [
        n for n, i in info.items() if labelled and i.get("vanish") and n not in names(kind)
    ]
    out = []
    for n in rows:
        entry = info.get(n) or {}
        labels = {PROJECT_LABEL: entry["project"]} if entry.get("project") is not None else {}
        keep = True
        for f in filters:
            key, _, rest = f.partition("=")
            if key == "label":
                k, eq, v = rest.partition("=")
                keep = keep and k in labels and (not eq or labels[k] == v)
        if not keep:
            continue
        line = fmt.replace("{{.Names}}", n).replace("{{.Name}}", n).replace("{{.ID}}", ident_of(kind, n))
        out.append(LS_LABEL.sub(lambda mo: json.dumps(labels.get(mo.group(1), "")), line))
        if labelled and entry.get("vanish"):
            entry.pop("vanish")
    (state / "objects.json").write_text(json.dumps(o))
    print("\n".join(out))

def remove(kind, refs, force=False):
    # docker's rm, volume rm, network rm: each REF on its own; a missing one
    # is reported and the rest still go.
    rc, gone = 0, []
    for ref in refs:
        n = resolve_ref(kind, ref)
        if n is None:
            what = {"containers": "container", "volumes": "volume", "networks": "network"}[kind]
            print(f"Error response from daemon: No such {what}: {ref}", file=sys.stderr)
            rc = rc if force else 1
            continue
        if kind == "volumes":
            users = [c for c in names("containers") if n in (objects().get("containers", {}).get(c) or {}).get("uses", [])]
            if users:
                print(f"Error response from daemon: remove {n}: volume is in use - [{ident_of('containers', users[0])}]", file=sys.stderr)
                rc = 1
                continue
        gone.append(n)
    put(kind, [n for n in names(kind) if n not in gone])
    return rc, gone

def find_object(kind, ref):
    # docker's lookup: an exact name, else a unique ID prefix (a volume is
    # known by its name only).
    known = names(kind)
    ref = ref.removeprefix("/") if kind == "containers" else ref
    info = objects().get(kind, {})
    if ref in known:
        return info.get(ref, {"id": hashlib.sha256(f"{kind}:{ref}".encode()).hexdigest(), "project": None})
    if kind == "volumes" or not ref:
        return None
    hits = [info.get(n) for n in known if (info.get(n) or {}).get("id", "").startswith(ref)]
    return hits[0] if len(hits) == 1 else None

LABEL = "org.opencontainers.image.revision"
TAG = os.environ.get("VIBE_DEVNET_IMAGE_TAG") or "local"
# The compose file's repo-built services and their repositories.
REPO_SERVICES = {
    "vibe-node": "vibe-devnet-vibe-node",
    "vibe-relay": "vibe-devnet-vibe-node",
    "devnet-tests": "vibe-devnet-tests",
    "vibe-uv-standin": "vibe-devnet-tests",
}
IMAGES = {
    "devnet-init": "vibe-devnet-init:11.2.4",
    "probe": "vibe-devnet-init:11.2.4",
    "haskell-node-1": "vibe-node/haskell-oracle:11.2.4",
    "haskell-node-2": "vibe-node/haskell-oracle:11.2.4",
    # The m7.0.12 scenario override (infra/devnet/scenarios/docker-compose.scenarios.yml).
    "haskell-subject": "vibe-node/haskell-oracle:11.2.4",
    "tipmon": "vibe-devnet-init:11.2.4",
    **{
        svc: os.environ.get("STUB_REPO_REF", "{repo}:{tag}").format(repo=repo, tag=TAG)
        for svc, repo in REPO_SERVICES.items()
    },
}

def resolve(name):
    # docker's own normalisation: the default registry and namespace, and a
    # digest after the name, name the same image.
    name = name.removeprefix("docker.io/").removeprefix("library/")
    return name.split("@", 1)[0]

def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

# The services built from the tree under a fixed tag (labelled as well).
FIXED_SERVICES = {"devnet-init": "vibe-devnet-init:11.2.4"}
# With the chaos override (m7.0.14) named by -f: its two LazyFS images, each
# build labelled with its repository (the override's build.labels).
CHAOS_OVERRIDE = "docker-compose.chaos.yml"
CHAOS_SERVICES = {
    "vibe-relay": f"vibe-devnet-chaos-vibe:{TAG}",
    "haskell-relay": "vibe-devnet-chaos-haskell:11.2.4",
}
REPO_LABEL = "dev.vibe-node.devnet.repository"

def build(services, files=()):
    table, m = images(), meta()
    chaos = any(f.endswith(CHAOS_OVERRIDE) for f in files)
    for svc in services:
        repo = REPO_SERVICES.get(svc)
        name = FIXED_SERVICES.get(svc) or (repo and f"{repo}:{TAG}")
        if chaos and svc in CHAOS_SERVICES:
            name = CHAOS_SERVICES[svc]
        if name is None:
            continue
        revision = os.environ.get("VIBE_DEVNET_REVISION", "")
        ident = "sha256:" + hashlib.sha256(f"{name} {revision} {time.time_ns()}".encode()).hexdigest()
        # A build from the cache keeps the cached build's creation time, as
        # BuildKit does; STUB_BUILD_CREATED stands for that.
        created = os.environ.get("STUB_BUILD_CREATED") or now()
        table[name] = ident
        m[ident] = {"created": created, "revision": revision, "tagged": now()}
        if chaos and svc in CHAOS_SERVICES:
            m[ident]["labels"] = {REPO_LABEL: name.rpartition(":")[0]}
    put_images(table)
    (state / "image-meta.json").write_text(json.dumps(m))

# The subset of Go templates host-run.sh and the short-slot docker use, as
# docker renders them: an image with no revision (empty here) has no such
# label, and a bare index of a missing label prints "<no value>", while the
# same inside {{with index ...}} prints nothing.
BARE_LABEL = re.compile(r"\{\{with \.Config\}\}\{\{with \.Labels\}\}\{\{index \. \"([^\"]+)\"\}\}\{\{end\}\}\{\{end\}\}")
WITH_LABEL = re.compile(r"\{\{with \.Config\}\}\{\{with \.Labels\}\}\{\{with index \. \"([^\"]+)\"\}\}\{\{\.\}\}\{\{end\}\}\{\{end\}\}\{\{end\}\}")
# A volume's or network's labels are .Labels, not .Config.Labels.
TOP_LABEL = re.compile(r"\{\{with \.Labels\}\}\{\{with index \. \"([^\"]+)\"\}\}\{\{\.\}\}\{\{end\}\}\{\{end\}\}")

def render_object(fmt, info):
    labels = {PROJECT_LABEL: info["project"]} if info.get("project") else {}
    out = fmt.replace("{{.Id}}", info["id"])
    out = WITH_LABEL.sub(lambda mo: labels.get(mo.group(1), ""), out)
    return TOP_LABEL.sub(lambda mo: labels.get(mo.group(1), ""), out)

def render(fmt, ident):
    info = meta().get(ident, {})
    rev = info.get("revision", "")
    out = fmt.replace("{{.Id}}", ident).replace("{{.Created}}", info.get("created", "2026-12-23T00:00:00Z"))
    out = out.replace("{{json .Metadata.LastTagTime}}", json.dumps(info.get("tagged") or "0001-01-01T00:00:00Z"))
    labels = {**info.get("labels", {}), **({LABEL: rev} if rev else {})}
    out = BARE_LABEL.sub(lambda mo: labels.get(mo.group(1)) or "<no value>", out)
    return WITH_LABEL.sub(lambda mo: labels.get(mo.group(1), ""), out)
VALUED = {"-f", "--file", "-p", "--project-name", "--profile", "--env-file", "--project-directory"}

def compose(args):
    project, i, files = None, 0, []
    while i < len(args) and args[i].startswith("-"):
        if args[i] in ("-p", "--project-name"):
            project = args[i + 1]
        if args[i] in ("-f", "--file"):
            files.append(args[i + 1])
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
    if sub == "build":
        build(services, files)
    elif sub == "config" and "--images" in rest:
        svcs = services or ["devnet-init", "haskell-node-1", "haskell-node-2"]
        print("\n".join(sorted({IMAGES[s] for s in svcs})))
    elif sub == "config" and "--volumes" in rest:
        p = state / "compose-volumes.json"
        vols = json.loads(p.read_text()) if p.exists() else [["env", f"{project}_env", False]]
        print("\n".join(key for key, _, _ in vols))
    elif sub == "config":
        # The normalised model, as compose prints it: only the top-level
        # volumes matter here. compose-volumes.json lists [key, name,
        # external] (a null name: printed without one); by default the
        # project's own env volume.
        p = state / "compose-volumes.json"
        vols = json.loads(p.read_text()) if p.exists() else [["env", f"{project}_env", False]]
        print(f"name: {project}\nservices:\n  x:\n    volumes:\n      - type: volume\n        source: env")
        print("networks:\n  default:\n    name: " + f"{project}_default")
        if vols:
            print("volumes:")
        for key, name, external in vols:
            print(f"  {key}:" + (f"\n    name: {name}" if name else "") + "\n    labels:\n      name: decoy")
            if external:
                print("    external: true")
    elif sub in ("up", "create"):
        svcs = services or ["haskell-node-1"]
        put("containers", names("containers") + [f"{project}-{s}-1" for s in svcs])
        put("volumes", names("volumes") + [f"{project}_env"])
        put("networks", names("networks") + [f"{project}_default"])
        for s in svcs:
            label_object("containers", f"{project}-{s}-1", project)
        label_object("volumes", f"{project}_env", project)
        label_object("networks", f"{project}_default", project)
        # A compose file's name: and container_name: (compose-extra.json).
        p = state / "compose-extra.json"
        for kind, name in json.loads(p.read_text()) if p.exists() else []:
            if name not in names(kind):
                put(kind, names(kind) + [name])
            label_object(kind, name, project)
    elif sub == "down":
        own = lambda n: n.startswith(project + "-") or n.startswith(project + "_")
        # compose removes its own containers (they carry a service label), not
        # a docker run container that only carries the project label.
        plain = set(names("plain-containers"))
        put("containers", [n for n in names("containers") if not own(n) or n in plain])
        # Its volumes and networks are the compose file's, <project>_<key>:
        # not a volume docker run made under the run's prefix (follow-ups
        # part 4, last item).
        for kind in ("volumes", "networks"):
            put(kind, [n for n in names(kind) if not n.startswith(project + "_")])
    elif sub == "logs":
        print("stub logs")

# The options of volume and network create that take a value.
CREATE_VALUED = {
    "-d", "--driver", "--label", "-o", "--opt", "--name", "--scope", "--subnet", "--gateway",
    "--ip-range", "--ipam-driver", "--ipam-opt", "--aux-address", "--config-from",
}

def auto_volumes(args):
    # docker run/create makes a named volume of -v NAME:PATH or --mount
    # (type volume, the default) source=NAME that does not exist, unlabelled.
    specs, i = [], 0
    while i < len(args):
        a = args[i]
        if a in ("-v", "--volume", "--mount") and i + 1 < len(args):
            specs.append((a, args[i + 1]))
            i += 2
            continue
        if a.startswith("--volume="):
            specs.append(("-v", a.partition("=")[2]))
        elif a.startswith("--mount="):
            specs.append(("--mount", a.partition("=")[2]))
        i += 1
    anonymous, named = 0, []
    for flag, spec in specs:
        if flag == "--mount":
            f = dict(p.strip('"').split("=", 1) for p in spec.split(",") if "=" in p)
            if f.get("type", "volume") != "volume":
                continue
            src = f.get("source") or f.get("src")
            anonymous += not src
        else:
            parts = spec.split(":")
            src = parts[0] if len(parts) > 1 else None
            anonymous += src is None
            if src and ("/" in src or src.startswith(".")):
                src = None
        if src and src not in names("volumes"):
            put("volumes", names("volumes") + [src])
            label_object("volumes", src, None)
        if src:
            named.append(src)
    return anonymous, named

def add_anonymous(container, count):
    # An anonymous volume: a random 64-hex name, unlabelled, tied to its
    # container (docker rm -v, or a --rm container's exit, removes it).
    if not count:
        return
    made = [hashlib.sha256(f"{container} {i} {time.time_ns()}".encode()).hexdigest() for i in range(count)]
    put("volumes", names("volumes") + made)
    p = state / "anonymous.json"
    table = json.loads(p.read_text()) if p.exists() else {}
    table.setdefault(container, []).extend(made)
    p.write_text(json.dumps(table))

def remove_anonymous(containers):
    p = state / "anonymous.json"
    table = json.loads(p.read_text()) if p.exists() else {}
    gone = [v for c in containers for v in table.pop(c, [])]
    p.write_text(json.dumps(table))
    put("volumes", [v for v in names("volumes") if v not in gone])

# docker's own options before the subcommand (the short slot allows these).
while argv and argv[0] in ("-D", "--debug", "-l", "--log-level") or (
    argv and argv[0].startswith(("--log-level=", "-l"))
):
    argv = argv[2:] if argv[0] in ("-l", "--log-level") else argv[1:]
if not argv:
    sys.exit(0)
cmd = argv[0]
if cmd == "ps":
    listing("containers", argv[1:])
elif cmd in ("volume", "network") and argv[1] == "ls":
    listing(cmd + "s", argv[2:])
elif cmd == "rm" or argv[:2] in (["container", "rm"], ["container", "remove"]):
    rest = argv[1:] if cmd == "rm" else argv[2:]
    short = [a for a in rest if a.startswith("-") and not a.startswith("--")]
    force = "--force" in rest or any("f" in a for a in short)
    rc, gone = remove("containers", [a for a in rest if not a.startswith("-")], force)
    # -v (--volumes): the containers' anonymous volumes go too.
    if "--volumes" in rest or any("v" in a for a in short):
        remove_anonymous(gone)
    sys.exit(rc)
elif cmd in ("volume", "network") and argv[1] in ("rm", "remove"):
    rc, _ = remove(cmd + "s", [a for a in argv[2:] if not a.startswith("-")])
    sys.exit(rc)
elif cmd in KINDS and len(argv) > 1 and argv[1] == "inspect":
    info = find_object(KINDS[cmd], argv[-1])
    if info is None:
        print(f"Error: No such {cmd}: {argv[-1]}", file=sys.stderr)
        sys.exit(1)
    print(render_object(argv[3], info) if argv[2] == "-f" else info["id"])
elif cmd == "image" and argv[1] in ("ls", "list") and "dangling=true" in argv:
    print("\n".join(i for i, m in meta().items() if m.get("dangling")))
elif cmd == "image" and argv[1] == "inspect" and argv[2] == "-f" and argv[4:] and all(
    a.startswith("sha256:") and a in meta() for a in argv[4:]
):
    # Images by ID, several at once (the dangling count).
    for ident in argv[4:]:
        print(render(argv[3], ident))
elif cmd == "image" and argv[1] == "inspect":
    img = images().get(resolve(argv[-1]))
    if img is None:
        print(f"Error: No such image: {argv[-1]}", file=sys.stderr)
        sys.exit(1)
    print(render(argv[3], img) if argv[2] == "-f" else img)
elif cmd == "tag":
    table = images()
    if argv[1] not in table:
        print(f"Error: No such image: {argv[1]}", file=sys.stderr)
        sys.exit(1)
    table[argv[2]] = table[argv[1]]
    put_images(table)
    m = meta()
    m.setdefault(table[argv[1]], {})["tagged"] = now()
    (state / "image-meta.json").write_text(json.dumps(m))
elif cmd == "image" and argv[1] in ("ls", "list"):
    repo = argv[-1]
    fmt = argv[argv.index("--format") + 1]
    for name in images():
        r, _, t = name.rpartition(":")
        if r == repo:
            print(fmt.replace("{{.Repository}}", r).replace("{{.Tag}}", t))
elif cmd == "image" and argv[1] == "rm":
    table = images()
    gone = [a for a in argv[2:] if not a.startswith("-")]
    refuse = set(os.environ.get("STUB_RM_REFUSE", "").split())
    held = [g for g in gone if g in refuse]
    if held:
        print(
            f'Error response from daemon: conflict: unable to remove repository reference "{held[0]}"'
            " (must force) - container 0123456789ab is using its referenced image",
            file=sys.stderr,
        )
        sys.exit(1)
    missing = [g for g in gone if g not in table]
    for g in gone:
        table.pop(g, None)
    put_images(table)
    if missing:
        print(f"Error: No such image: {missing[0]}", file=sys.stderr)
        sys.exit(1)
elif cmd in ("volume", "network") and argv[1:2] == ["create"]:
    # A name (positional or the volume's hidden --name), else a random one as
    # docker gives an unnamed volume; the last project label wins.
    kind, rest, pos, name, labels, i, end = cmd + "s", argv[2:], [], None, [], 0, False
    while i < len(rest):
        a = rest[i]
        if not end and a == "--":
            end = True
        elif not end and a.startswith("-"):
            key, eq, val = a.partition("=")
            if key in CREATE_VALUED and not eq:
                i += 1
                val = rest[i]
            if key == "--name":
                name = val
            elif key == "--label":
                labels.append(val)
        else:
            pos.append(a)
        i += 1
    name = name or (pos[-1] if pos else hashlib.sha256(str(time.time_ns()).encode()).hexdigest())
    if cmd == "network" and name in names(kind):
        print(f"Error response from daemon: network with name {name} already exists", file=sys.stderr)
        sys.exit(1)
    if name not in names(kind):
        put(kind, names(kind) + [name])
        marks = [v for v in labels if v.startswith(PROJECT_LABEL + "=")]
        label_object(kind, name, marks[-1].partition("=")[2] if marks else None)
    print(name)
elif cmd == "compose":
    compose(argv[1:])
elif cmd in ("run", "create"):
    anonymous, named = auto_volumes(argv[1:])
    if "--name" in argv and ("-d" in argv or cmd == "create"):
        name = argv[argv.index("--name") + 1]
        put("containers", names("containers") + [name])
        marks = [a for a in argv if a.startswith(PROJECT_LABEL + "=")]
        label_object("containers", name, marks[-1].partition("=")[2] if marks else None, named)
        add_anonymous(name, anonymous)
        put("plain-containers", names("plain-containers") + [name])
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


# The programs host-run.sh starts, docker aside (the docker stub records its
# own descriptors).
PROBED = (
    "cat", "cut", "date", "find", "flock", "grep", "head", "mkdir", "mv", "rm",
    "sed", "sort", "tee", "timeout", "touch", "tr",
)  # fmt: skip

PROBE = """#!/bin/bash
o=""
for fd in 7 8 9; do
    if {{ true >&"$fd"; }} 2>/dev/null; then o="$o $fd"; fi
done
printf '%s\\t%s\\t%s\\n' {name} "${{o# }}" "$*" >>"$STUB_PROBE_LOG"
exec {real} "$@"
"""


def install_probes(probe_dir: Path, next_path: str) -> None:
    """A probe in ``probe_dir`` for each of ``PROBED`` found on ``next_path``."""
    probe_dir.mkdir(parents=True, exist_ok=True)
    for name in PROBED:
        real = shutil.which(name, path=next_path)
        if real is None:
            continue
        path = probe_dir / name
        path.write_text(PROBE.format(name=name, real=real))
        path.chmod(0o755)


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
    probes: Path | None = None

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

    def images(self) -> dict[str, str]:
        """Image name -> image ID."""
        out = {}
        for line in self.names("images"):
            name, _, ident = line.partition(" ")
            out[name] = ident
        return out

    def meta(self) -> dict[str, dict[str, str]]:
        p = self.state / "image-meta.json"
        return json.loads(p.read_text()) if p.exists() else {}

    def add_image(
        self, name: str, ident: str, created: str, revision: str = "", tagged: str = ""
    ) -> None:
        """An image under ``name`` with a creation time, a revision label
        (empty: unlabelled) and a last tag time (empty: none recorded).
        """
        table = self.images()
        table[name] = ident
        self.put("images", [f"{n} {i}" for n, i in table.items()])
        m = self.meta()
        m[ident] = {"created": created, "revision": revision, "tagged": tagged}
        (self.state / "image-meta.json").write_text(json.dumps(m))

    def add_object(
        self,
        kind: str,
        name: str,
        project: str | None = None,
        *,
        uses: list[str] | None = None,
        vanish: bool = False,
    ) -> str:
        """A container, volume or network (``kind`` plural) named ``name``,
        labelled ``com.docker.compose.project=project`` (None: unlabelled).
        A container ``uses`` the named volumes listed (``volume rm`` refuses
        them while it exists). With ``vanish`` the object is already gone but
        listed once (removed between a list and a removal). Returns its ID (a
        volume's is never used: docker knows it by name).
        """
        if not vanish:
            self.put(kind, self.names(kind) + [name])
        p = self.state / "objects.json"
        o = json.loads(p.read_text()) if p.exists() else {}
        ident = hashlib.sha256(f"{kind}:{name}".encode()).hexdigest()
        entry = {"id": ident, "project": project, "uses": list(uses or [])}
        if vanish:
            entry["vanish"] = True
        o.setdefault(kind, {})[name] = entry
        p.write_text(json.dumps(o))
        return ident

    def add_dangling(self, ident: str, labels: dict[str, str]) -> None:
        """An untagged image: in no name's table entry, with ``labels``."""
        m = self.meta()
        m[ident] = {"created": "2026-12-23T00:00:00Z", "labels": labels, "dangling": True}
        (self.state / "image-meta.json").write_text(json.dumps(m))

    def probe(self) -> None:
        """Put the fd probes in front of every program host-run.sh starts."""
        self.probes = self.root / "probe-bin"
        install_probes(self.probes, f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}")

    def probed(self) -> list[tuple[str, set[int], str]]:
        """(program, lock descriptors open in it, its arguments), per call."""
        p = self.root / "probes.tsv"
        out = []
        for line in p.read_text().splitlines() if p.exists() else []:
            name, fds, args = line.split("\t", 2)
            out.append((name, {int(f) for f in fds.split()}, args))
        return out

    def fds(self) -> list[dict]:
        p = self.state / "fds.jsonl"
        return [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []

    def calls(self) -> list[list[str]]:
        p = self.state / "calls.jsonl"
        return [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []

    def env(self, **extra: str) -> dict[str, str]:
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("VIBE_DEVNET_", "VIBE_SHORT_SLOT_")) and k not in DOCKER_VARS
        }
        path = f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}"
        if self.probes is not None:
            path = f"{self.probes}{os.pathsep}{path}"
        env.update(
            PATH=path,
            STUB_DOCKER_STATE=str(self.state),
            STUB_LOCK_DIR=str(self.dir),
            STUB_PROBE_LOG=str(self.root / "probes.tsv"),
            STUB_SSH_LOG=str(self.root / "ssh.jsonl"),
            SIGNALS=str(self.signals),
        )
        env.update(extra)
        return env

    def short_env(self, project: str, **extra: str | None) -> dict[str, str]:
        """The environment host-run.sh gives a short-slot command, for calling
        the wrapper directly: the real docker, ``PROJECT`` and
        ``COMPOSE_PROJECT_NAME``, the wrapper's own ``VIBE_SHORT_SLOT_PROJECT``
        and the record of ``DOCKER_HOST``, ``DOCKER_CONTEXT`` and
        ``DOCKER_CONFIG`` (``set:VALUE`` or ``unset``) as they are here. Then
        ``extra``, applied after the record (None: unset the variable).
        """
        e = self.env(
            VIBE_DEVNET_REAL_DOCKER=str(self.bin / "docker"),
            PROJECT=project,
            COMPOSE_PROJECT_NAME=project,
            VIBE_SHORT_SLOT_PROJECT=project,
        )
        for v in DOCKER_VARS:
            e[f"VIBE_SHORT_SLOT_{v}"] = f"set:{e[v]}" if v in e else "unset"
        for k, v in extra.items():
            if v is None:
                e.pop(k, None)
            else:
                e[k] = v
        return e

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
