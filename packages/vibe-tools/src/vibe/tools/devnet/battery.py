"""The battery runner behind ``infra/devnet/scripts/battery.sh``.

A battery is one TOML manifest of ordered steps run on ONE devnet inside one
``devnet-run`` long slot (infra/devnet/README.md, "Battery runner", which
also gives the step interface). This module reads and checks the manifest,
brings the network up, runs each step (consecutive steps of one group run
concurrently: passive and read-only only), and writes the records:
``images.json``, ``steps.json``, ``battery.json`` and each step's
``NN-<name>/record.json``.

A step is void, and not run, when the network env does not match its
``requires`` (``/env/devnet.json`` and the KES knobs of
``/env/shelley-genesis.json``: ``init_env.py`` keeps an existing env without
a word), when a service it needs is not running, or when an earlier step broke
that service ("voided by <step>"). A passive or read-only step is void after
the fact if a container (re)started during it or a service it needed stopped.
Any step is void if haskell-node-1 was running but its tip did not advance for
``stall_s`` seconds.

Standard library only: it runs on the devnet host's own python3 (3.11 or
later, for tomllib), outside the containers. Nothing written names the host.

    python3 -m vibe.tools.devnet.battery check --manifest M [--root R]
    python3 -m vibe.tools.devnet.battery run --manifest M --root R --out DIR
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

KINDS = ("passive", "read-only", "state-changing", "destructive")
QUIET = ("passive", "read-only")
NAME_RE = re.compile(r"[a-z0-9-]+\Z")
BATTERY_KEYS = {"name", "compose_files", "requires", "build", "up", "init_args", "stall_s"}
STEP_KEYS = {
    "name",
    "run",
    "args",
    "kind",
    "group",
    "timeout_s",
    "needs_services",
    "requires",
    "needles",
    "needle_services",
    "wipe_volumes",
    "env",
}
#: ``requires`` key -> (file, field) in the running env.
ENV_KEYS = {
    "profile": ("devnet", "profile"),
    "f": ("devnet", "active_slots_coeff"),
    "slot_length": ("devnet", "slot_length"),
    "epoch_length": ("devnet", "epoch_length"),
    "security_param": ("devnet", "security_param"),
    "testnet_magic": ("devnet", "testnet_magic"),
    "slots_per_kes_period": ("shelley", "slotsPerKESPeriod"),
    "max_kes_evolutions": ("shelley", "maxKESEvolutions"),
    "genesis_protocol_version": ("devnet", "genesis_protocol_version"),
}
STRING_KEYS = ("profile", "genesis_protocol_version")
RANK = {"pass": 0, "void": 1, "fail": 2, "error": 3}
EXIT_VERDICT = {0: "pass", 1: "fail", 2: "void"}
TIP_SERVICE = "haskell-node-1"


class ManifestError(ValueError):
    """The manifest is not a valid battery; the message lists every problem."""


def _num(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool)


def _strs(v: Any) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) for x in v)


def _path_errors(p: str, root: Path | None, what: str, executable: bool) -> list[str]:
    parts = Path(p).parts
    if Path(p).is_absolute() or ".." in parts or parts[:2] != ("infra", "devnet"):
        return [f"{what} {p!r} must be a relative path under infra/devnet/"]
    if root is not None:
        f = root / p
        if not f.is_file():
            return [f"{what} {p!r} does not exist"]
        if executable and not os.access(f, os.X_OK):
            return [f"{what} {p!r} is not executable"]
    return []


def _requires_errors(req: Any, where: str) -> list[str]:
    if not isinstance(req, dict):
        return [f"{where}: requires must be a table"]
    errs = []
    for k, v in req.items():
        if k not in ENV_KEYS:
            errs.append(f"{where}: unknown requires key {k!r} (known: {', '.join(ENV_KEYS)})")
        elif not (isinstance(v, str) if k in STRING_KEYS else _num(v)):
            errs.append(f"{where}: requires.{k} has the wrong type ({v!r})")
    return errs


def load_manifest(text: str, root: Path | None = None) -> dict[str, Any]:
    """Check a manifest and return the plan; raise :class:`ManifestError` listing every problem."""
    try:
        doc = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ManifestError(f"not TOML: {exc}") from None
    bat = doc.get("battery")
    if not isinstance(bat, dict):
        raise ManifestError("no [battery] table")
    errs = [f"unknown top-level key {k!r}" for k in doc if k not in ("battery", "step")]
    errs += [f"[battery]: unknown key {k!r}" for k in bat if k not in BATTERY_KEYS]
    name = bat.get("name")
    if not (isinstance(name, str) and NAME_RE.match(name)):
        errs.append(f"[battery]: name {name!r} must match [a-z0-9-]+")
    files = bat.get("compose_files")
    if not (_strs(files) and files):
        errs.append("[battery]: compose_files must be a non-empty list of paths")
        files = []
    for f in files:
        errs += _path_errors(f, root, "compose file", executable=False)
    for key in ("build", "up", "init_args"):
        if not _strs(bat.get(key, [])):
            errs.append(f"[battery]: {key} must be a list of strings")
    stall_s = bat.get("stall_s", 120)
    if not (_num(stall_s) and stall_s > 0):
        errs.append("[battery]: stall_s must be a positive number")
    base_req = bat.get("requires", {})
    errs += _requires_errors(base_req, "[battery]")
    raw = doc.get("step", [])
    if not (isinstance(raw, list) and raw):
        errs.append("no [[step]]")
        raw = []
    steps: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, s in enumerate(raw, 1):
        n = s.get("name") if isinstance(s, dict) else None
        where = f"step {i}" if not isinstance(n, str) else f"step {n!r}"
        if not isinstance(s, dict):
            errs.append(f"{where}: not a table")
            continue
        if not (isinstance(n, str) and NAME_RE.match(n)):
            errs.append(f"{where}: name must match [a-z0-9-]+")
        elif n in seen:
            errs.append(f"{where}: duplicate step name")
        seen.add(str(n))
        errs += [f"{where}: unknown key {k!r}" for k in s if k not in STEP_KEYS]
        kind = s.get("kind")
        if kind not in KINDS:
            errs.append(f"{where}: kind {kind!r} must be one of {', '.join(KINDS)}")
        run, argv = s.get("run"), []
        if isinstance(run, str):
            argv = [run]
            errs += _path_errors(run, root, f"{where}: run", executable=True)
        elif _strs(run) and run:
            argv = list(run)
        else:
            errs.append(f"{where}: run must be an executable under infra/devnet/ or an argv list")
        for key in ("args", "needs_services", "needles", "needle_services", "wipe_volumes"):
            if not _strs(s.get(key, [])):
                errs.append(f"{where}: {key} must be a list of strings")
        if s.get("needles") and not s.get("needle_services"):
            errs.append(f"{where}: needles need needle_services")
        if s.get("wipe_volumes") and kind != "destructive":
            errs.append(f"{where}: wipe_volumes is for destructive steps only")
        if not isinstance(s.get("group", ""), str):
            errs.append(f"{where}: group must be a string")
        timeout_s = s.get("timeout_s", 600)
        if not (_num(timeout_s) and timeout_s > 0):
            errs.append(f"{where}: timeout_s must be a positive number")
        env = s.get("env", {})
        if not (isinstance(env, dict) and all(isinstance(v, str) for v in env.values())):
            errs.append(f"{where}: env must be a table of strings")
        req = s.get("requires", {})
        errs += _requires_errors(req, where)
        merged = (
            {**base_req, **req} if isinstance(base_req, dict) and isinstance(req, dict) else {}
        )
        steps.append(
            {
                "index": i,
                "name": n,
                "dir": f"{i:02d}-{n}",
                "kind": kind,
                "group": s.get("group", ""),
                "argv": argv + list(s.get("args", [])),
                "timeout_s": timeout_s,
                "requires": merged,
                "env": env,
                **{
                    k: list(s.get(k, []))
                    for k in ("needs_services", "needles", "needle_services", "wipe_volumes")
                },
            }
        )
    batches: list[list[dict[str, Any]]] = []
    closed: set[str] = set()
    for st in steps:
        g = st["group"]
        if g and batches and batches[-1][0]["group"] == g:
            batches[-1].append(st)
            continue
        if g in closed:
            errs.append(f"group {g!r} is split: its steps must be consecutive")
        if g:
            closed.add(g)
        batches.append([st])
    for st in steps:
        if st["group"] and st["kind"] not in QUIET:
            errs.append(
                f"group {st['group']!r} mixes kinds: {st['name']} is {st['kind']}; "
                "a group runs passive and read-only steps only"
            )
    if errs:
        raise ManifestError("\n".join(errs))
    return {
        "name": name,
        "compose_files": files,
        "build": bat.get("build", []),
        "up": bat.get("up", ["haskell-node-1", "haskell-node-2"]),
        "init_args": bat.get("init_args", []),
        "stall_s": stall_s,
        "steps": steps,
        "batches": batches,
    }


# ---- the env guard, verdicts, voiding (pure) --------------------------------


def env_value(key: str, devnet: dict, shelley: dict) -> Any:
    """The running env's value for a ``requires`` key (None if absent)."""
    src, field = ENV_KEYS[key]
    v = (devnet if src == "devnet" else shelley).get(field)
    if key == "genesis_protocol_version" and isinstance(v, dict):
        v = f"{v.get('major')}.{v.get('minor')}"
    elif key == "genesis_protocol_version" and isinstance(v, list):
        v = ".".join(str(x) for x in v)
    return v


def env_mismatch(requires: dict, devnet: dict, shelley: dict) -> str | None:
    """``"env mismatch: f wants 1, /env has 0.05"``, or None when every key matches."""
    bad = []
    for k, want in requires.items():
        have = env_value(k, devnet, shelley)
        same = have is not None and (
            float(want) == float(have) if _num(want) and _num(have) else str(want) == str(have)
        )
        if not same:
            bad.append(f"{k} wants {want}, /env has {'none' if have is None else have}")
    return "env mismatch: " + "; ".join(bad) if bad else None


def combine(
    exit_code: int | None, summary: Any, timed_out: float | None = None
) -> tuple[str, str]:
    """The step verdict from its exit code and summary.json: the worse one wins."""
    if timed_out is not None:
        return "error", f"timeout after {timed_out:g}s"
    by_exit = EXIT_VERDICT.get(exit_code, "error") if exit_code is not None else "error"
    if not isinstance(summary, dict) or summary.get("verdict") not in ("pass", "fail", "void"):
        return "error", f"no valid summary.json (exit {exit_code})"
    said, reason = summary["verdict"], str(summary.get("reason", ""))
    if said == by_exit:
        return said, reason
    worse = max(said, by_exit, key=RANK.__getitem__)
    return worse, f"{reason} (summary says {said}, exit {exit_code} says {by_exit})"


def battery_exit(verdicts: list[str]) -> int:
    """0 every step pass, 1 any fail or error, 2 no fail but some void."""
    if any(v in ("fail", "error") for v in verdicts):
        return 1
    return 2 if "void" in verdicts else 0


def pre_void(
    step: dict, running: set[str], broken_by: dict[str, str], mismatch: str | None
) -> tuple[str, str | None] | None:
    """Why a step is void before it runs, and the step that broke it (or None)."""
    if mismatch:
        return mismatch, None
    for svc in step["needs_services"]:
        if svc in broken_by:
            return f"voided by {broken_by[svc]}: {svc} broke there", broken_by[svc]
    missing = [s for s in step["needs_services"] if s not in running]
    return (f"needed service not running: {', '.join(missing)}", None) if missing else None


def quiet_change(before: dict, after: dict, needs: list[str]) -> str | None:
    """Why a passive/read-only window is void: a container (re)started, or a needed service stopped."""
    for svc, a in sorted(after.items()):
        b = before.get(svc)
        if a["running"] and not (
            b and b["running"] and (b["id"], b["started_at"]) == (a["id"], a["started_at"])
        ):
            return f"container restarted during a passive step: {svc}"
    stopped = [
        s
        for s in needs
        if before.get(s, {}).get("running") and not after.get(s, {}).get("running")
    ]
    return f"needed service stopped during the step: {', '.join(stopped)}" if stopped else None


def newly_down(before: dict, after: dict) -> list[str]:
    """Services running before a window and not after it."""
    return sorted(
        s for s, b in before.items() if b["running"] and not after.get(s, {}).get("running")
    )


class StallWatch:
    """haskell-node-1's tip must advance within ``stall_s`` while the node runs."""

    def __init__(self, stall_s: float, now: float) -> None:
        self.stall_s, self.since, self.block = stall_s, now, None

    def reset(self, now: float) -> None:
        self.since, self.block = now, None

    def observe(self, block: int | None, now: float) -> bool:
        """Record a tip (None: unknown, counts as not advancing); True once stalled."""
        if block is not None and block != self.block:
            self.since, self.block = now, block
        return now - self.since >= self.stall_s


# ---- docker and the run -----------------------------------------------------


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _sh(*cmd: str, check: bool = True, log: Any = None) -> str:
    r = subprocess.run(
        cmd, check=False, text=True, stdout=subprocess.PIPE, stderr=log or subprocess.STDOUT
    )
    if check and r.returncode:
        raise RuntimeError(
            f"{' '.join(cmd[:4])} ... exit {r.returncode}: {r.stdout[-300:].strip()}"
        )
    return r.stdout


def snapshot(project: str) -> dict[str, dict]:
    """The project's service containers (one-off runs excluded), running ones first."""
    ids = _sh(
        "docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={project}"
    ).split()
    out: dict[str, dict] = {}
    for c in json.loads(_sh("docker", "inspect", *ids)) if ids else []:
        labels = c["Config"]["Labels"] or {}
        svc = labels.get("com.docker.compose.service")
        if (
            not svc
            or labels.get("com.docker.compose.oneoff") == "True"
            or out.get(svc, {}).get("running")
        ):
            continue
        out[svc] = {
            "id": c["Id"][:12],
            "running": c["State"]["Running"],
            "started_at": c["State"]["StartedAt"],
            "image": c["Config"]["Image"],
            "image_id": c["Image"],
        }
    return out


def tip_block(snap: dict, magic: Any) -> int | None:
    cid = snap[TIP_SERVICE]["id"]
    try:
        cmd = (
            "docker",
            "exec",
            cid,
            "cardano-cli",
            "query",
            "tip",
            "--testnet-magic",
            str(magic),
            "--socket-path",
            "/data/node.socket",
        )
        return int(json.loads(_sh(*cmd, log=subprocess.DEVNULL))["block"])
    except (RuntimeError, ValueError, KeyError, TypeError):
        return None


def images_of(snap: dict) -> dict[str, dict]:
    out = {}
    for svc, c in sorted(snap.items()):
        try:
            digests = json.loads(_sh("docker", "image", "inspect", c["image_id"]))[0].get(
                "RepoDigests"
            )
        except (RuntimeError, ValueError, IndexError):
            digests = None
        out[svc] = {"image": c["image"], "id": c["image_id"], "repo_digests": digests}
    return out


def needle_counts(
    step: dict, snap: dict, start: str, end: str
) -> dict[str, dict[str, int] | None]:
    counts: dict[str, dict[str, int] | None] = {}
    for svc in step["needle_services"]:
        if svc not in snap:
            counts[svc] = None
            continue
        text = _sh(
            "docker", "logs", "--since", start, "--until", end, snap[svc]["id"], check=False
        )
        counts[svc] = {n: sum(n in line for line in text.splitlines()) for n in step["needles"]}
    return counts


def wipe(project: str, volume: str) -> None:
    """Remove every container using the compose volume (stopped first), then the volume."""
    names = _sh(
        "docker",
        "volume",
        "ls",
        "-q",
        "--filter",
        f"label=com.docker.compose.project={project}",
        "--filter",
        f"label=com.docker.compose.volume={volume}",
    ).split()
    for vol in names:
        users = _sh("docker", "ps", "-aq", "--filter", f"volume={vol}").split()
        if users:
            _sh("docker", "stop", "-t", "30", *users)
            _sh("docker", "rm", *users)
        _sh("docker", "volume", "rm", vol)


def _write(path: Path, data: Any) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    tmp.replace(path)


def _read(path: Path) -> Any:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


class Runner:
    def __init__(self, plan: dict, root: Path, out: Path) -> None:
        self.plan, self.root, self.out = plan, root, out
        self.project = os.environ["COMPOSE_PROJECT_NAME"]
        self.commit = os.environ.get("VIBE_DEVNET_REVISION", "")
        self.start = utc_now()
        self.rows: list[dict] = []
        self.broken_by: dict[str, str] = {}
        self.devnet: dict = {}
        self.shelley: dict = {}

    def setup(self) -> None:
        """Build (long slot only), generate the env, start the network, read the env."""
        c = ("docker", "compose")
        with open(self.out / "setup.log", "w") as log:
            if os.environ.get("VIBE_DEVNET_SLOT", "long") != "short":
                print(_sh(*c, "build", "devnet-init", *self.plan["build"], log=log), file=log)
            os.environ["DEVNET_INIT_ARGS"] = " ".join(self.plan["init_args"])
            print(_sh(*c, "run", "--rm", "-T", "devnet-init", log=log), file=log)
            cat = (*c, "run", "--rm", "-T", "--no-deps", "--entrypoint", "cat", "probe")
            self.devnet = json.loads(_sh(*cat, "/env/devnet.json", log=log))
            sg = json.loads(_sh(*cat, "/env/shelley-genesis.json", log=log))
            self.shelley = {k: sg.get(k) for k in ("slotsPerKESPeriod", "maxKESEvolutions")}
            print(_sh(*c, "up", "-d", "--no-deps", *self.plan["up"], log=log), file=log)
        _write(self.out / "env.json", {"devnet": self.devnet, "shelley_kes": self.shelley})

    def record(self, st: dict, row: dict, summary: Any, snap: dict) -> None:
        self.rows.append(row)
        rec = {
            **row,
            "summary": summary,
            "commit": self.commit,
            "env": self.devnet,
            "argv": st["argv"],
            "images": {s: c["image_id"] for s, c in snap.items()},
        }
        (self.out / st["dir"]).mkdir(exist_ok=True)
        _write(self.out / st["dir"] / "record.json", rec)
        _write(self.out / "steps.json", self.rows)

    def row(self, st: dict, verdict: str, reason: str, **kw: Any) -> dict:
        now = utc_now()
        return {
            "name": st["name"],
            "index": st["index"],
            "kind": st["kind"],
            "group": st["group"],
            "started_utc": kw.get("started", now),
            "ended_utc": kw.get("ended", now),
            "exit": kw.get("exit"),
            "verdict": verdict,
            "reason": reason,
            "needles": kw.get("needles", {}),
            "marks": kw.get("marks", {}),
            "voided_by": kw.get("voided_by"),
        }

    def batch(self, batch: list[dict]) -> None:
        before = snapshot(self.project)
        running = {s for s, c in before.items() if c["running"]}
        todo = []
        for st in batch:
            why = pre_void(
                st,
                running,
                self.broken_by,
                env_mismatch(st["requires"], self.devnet, self.shelley),
            )
            try:
                for vol in [] if why else st["wipe_volumes"]:
                    wipe(self.project, vol)
            except RuntimeError as exc:
                why = (f"volume wipe failed: {exc}", None)
            if why:
                self.record(st, self.row(st, "void", why[0], voided_by=why[1]), None, before)
            else:
                todo.append(st)
        if not todo:
            return
        procs, started = {}, utc_now()
        for st in todo:
            d = self.out / st["dir"]
            d.mkdir(exist_ok=True)
            env = {
                **os.environ,
                **st["env"],
                "DEVNET_LOG_DIR": str(d),
                "BATTERY_DIR": str(self.out),
                "STEP_NAME": st["name"],
                "STEP_INDEX": str(st["index"]),
                "STEP_START": started,
                "BATTERY_START": self.start,
            }
            with open(d / "output.log", "w") as log:
                p = subprocess.Popen(
                    st["argv"],
                    cwd=self.root,
                    env=env,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    start_new_session=True,
                )
            procs[st["name"]] = [p, time.monotonic() + st["timeout_s"], None]
        watch, stalled, next_tip = StallWatch(self.plan["stall_s"], time.monotonic()), False, 0.0
        while any(p.poll() is None for p, _, _ in procs.values()):
            now = time.monotonic()
            for entry in procs.values():
                p, deadline, killed = entry
                if p.poll() is None and now > deadline:
                    try:
                        os.killpg(p.pid, signal.SIGTERM if killed is None else signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    entry[2], entry[1] = now, now + 10
            if now >= next_tip:
                snap, next_tip = snapshot(self.project), now + 10
                if snap.get(TIP_SERVICE, {}).get("running"):
                    stalled |= watch.observe(
                        tip_block(snap, self.devnet.get("testnet_magic")), now
                    )
                else:
                    watch.reset(now)
            time.sleep(1)
        ended, after = utc_now(), snapshot(self.project)
        for st in todo:
            p, _, killed = procs[st["name"]]
            d = self.out / st["dir"]
            summary = _read(d / "summary.json")
            verdict, reason = combine(
                p.returncode, summary, st["timeout_s"] if killed is not None else None
            )
            why = (
                quiet_change(before, after, st["needs_services"]) if st["kind"] in QUIET else None
            )
            if stalled:
                why = f"network stalled: {TIP_SERVICE}'s tip did not advance for {self.plan['stall_s']}s"
            if why:
                verdict, reason = "void", f"{why} (the step said {verdict}: {reason})"
            marks = _read(d / "marks.json")
            row = self.row(
                st,
                verdict,
                reason,
                started=started,
                ended=ended,
                exit=p.returncode,
                needles=needle_counts(st, after, started, ended),
                marks=marks if isinstance(marks, dict) else {},
            )
            self.record(st, row, summary, after)
        for svc in newly_down(before, after) + ([TIP_SERVICE] if stalled else []):
            culprit = next(
                (s["name"] for s in todo if svc in s["needs_services"]), todo[0]["name"]
            )
            self.broken_by.setdefault(svc, culprit)
        # A service a later step started again (down before, or a new container) is whole again.
        for svc in list(self.broken_by):
            a, b = after.get(svc, {}), before.get(svc, {})
            if a.get("running") and (not b.get("running") or a["id"] != b["id"]):
                del self.broken_by[svc]

    def run(self) -> int:
        files = [
            {"path": f, "sha256": hashlib.sha256((self.root / f).read_bytes()).hexdigest()}
            for f in self.plan["compose_files"]
        ]
        setup_error = None
        try:
            self.setup()
            first = images_of(snapshot(self.project))
            images: dict[str, Any] = {
                "commit": self.commit,
                "start": {"utc": utc_now(), "images": first},
            }
            _write(self.out / "images.json", images)
            for batch in self.plan["batches"]:
                self.batch(batch)
            last = images_of(snapshot(self.project))
            if {s: i["id"] for s, i in last.items()} != {s: i["id"] for s, i in first.items()}:
                images["end"] = {"utc": utc_now(), "images": last}
                _write(self.out / "images.json", images)
        except (RuntimeError, ValueError, OSError) as exc:
            setup_error = str(exc)
            done = {r["name"] for r in self.rows}
            for st in (s for s in self.plan["steps"] if s["name"] not in done):
                self.record(st, self.row(st, "void", f"battery stopped: {exc}"), None, {})
        code = battery_exit([r["verdict"] for r in self.rows])
        table = [
            {k: r[k] for k in ("name", "kind", "verdict", "reason", "voided_by")}
            for r in self.rows
        ]
        _write(
            self.out / "battery.json",
            {
                "name": self.plan["name"],
                "commit": self.commit,
                "exit": code,
                "started_utc": self.start,
                "ended_utc": utc_now(),
                "compose_files": files,
                "setup_error": setup_error,
                "steps": table,
            },
        )
        for r in table:
            print(f"battery: {r['name']:<24} {r['verdict']:<5} {r['reason']}")
        print(f"battery: exit {code}")
        return code


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="battery", description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=("check", "run", "compose-file"))
    ap.add_argument("--manifest", type=Path, required=True)
    ap.add_argument("--root", type=Path, default=Path.cwd())
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    try:
        plan = load_manifest(a.manifest.read_text(), a.root)
    except (ManifestError, OSError) as exc:
        print(f"battery: manifest error in {a.manifest}:\n{exc}", file=sys.stderr)
        return 2
    if a.command == "compose-file":
        print(":".join(str(a.root.resolve() / f) for f in plan["compose_files"]))
    elif a.command == "check":
        for b in plan["batches"]:
            print(" | ".join(f"{s['dir']} ({s['kind']})" for s in b))
    else:
        if a.out is None:
            ap.error("run needs --out")
        a.out.mkdir(parents=True, exist_ok=True)
        return Runner(plan, a.root.resolve(), a.out).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
