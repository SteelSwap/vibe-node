#!/usr/bin/env python3
"""n2c_c1_cases.py: M7.8.1's C1 handshake gate (N2C-15) in a running devnet (M7.8.1e).

cardano-cli 11.7.0.0 (the 11.2.4 release) runs the M7.8.1c handshake cases,
``CASES`` of infra/ledger-oracle/scripts/n2c_cli_capture.py, against
vibe-relay's N2C socket while the devnet runs. ``submit-wrong-magic`` is left
out: it needs a transaction file in the cli container, and its handshake
refusal is the one ``query-tip-wrong-magic`` checks. The expected outcome of
each case is the frozen Haskell half, tests/conformance/vectors/network/
n2c_cli_haskell.json (the same cli against a peerless 11.2.4 node at magic 42),
not a live Haskell node: wrong-magic cases against haskell-node-1 would put
handshake refusals in its log, which a concurrent soak counts.

A case passes when vibe's exit code, stdout and stderr equal the Haskell
half's, after scrubbing only round-trip times, GHC unit ids and the socket path
(the scrub of tests/conformance/test_n2c_cli_handshake_vectors.py), and
vibe-relay's log over the case shows the matching line of inbound_server.py
(``N2C handshake refused`` / ``version query answered`` / ``accepted``).
``query-tip`` is handshake-only, as in that test: LocalStateQuery on the
legacy path fails closed (M7.6.9). If vibe does answer it, the tip must be in
the same era as haskell-node-1's live ``query tip`` (right magic, an accepted
handshake) and within TIP_SLACK_SLOTS slots of it.

Read-only: ``docker compose ps``/``exec``/``logs``/``config``, and the cli in
one throwaway container, started detached (``sleep infinity``) and removed when
the driver ends: ``run -d --rm`` of the CLI_SERVICE service when the compose
set has it, the vibe-cli service of n2n_both_ways.sh's override; otherwise
``docker run -d --rm --network none`` of CLI_IMAGE with the relay volume
mounted read-only. Each case runs in it by ``docker exec``, not by a one-shot
``docker compose run``: compose's ``run`` writes a newline of its own to stderr
when the command exits non-zero (measured: a stub server sending 11.2.4's
frozen ``MsgRefuse``, through ``compose run -T``, gives the cli's stderr one
more trailing newline than through ``docker exec`` or ``docker run``), so every
refused handshake differed from the frozen half by that newline. No service is
started, stopped or restarted. Writes cases.json and
summary.json to $DEVNET_LOG_DIR; exit 0 pass, 1 fail, 2 void (a service not
running, the devnet's magic not the frozen one, a docker error, a cli timeout
on the Haskell side of query-tip).

Delayed start (for a step that runs beside the soak that starts vibe-relay):
START_ANCHOR=<step>:<MARK> (e.g. n2n-soak:SOAK_START) takes the anchor from
$BATTERY_DIR/NN-<step>/marks.json, polled until the mark appears; without it
the anchor is this driver's start. START_AFTER_S waits that many seconds past
the anchor. With either set, the driver then polls every READY_POLL_S (10 s)
until HASKELL_SERVICE and VIBE_SERVICE run and a right-magic ``ping --mode
query`` on the relay's socket exits 0, and is void if that has not happened
READY_TIMEOUT_S (900 s) after the start time (or the mark is still missing
READY_TIMEOUT_S after the driver started). With neither set, a service not
running is void at once, as before.
"""

import json
import os
import re
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "infra/ledger-oracle/scripts"))
import n2c_cli_capture as capture  # noqa: E402  (CASES, MAGIC, SOCKET)

E = os.environ.get
HASKELL, VIBE = E("HASKELL_SERVICE", "haskell-node-1"), E("VIBE_SERVICE", "vibe-relay")
CLI_SERVICE, CLI_IMAGE = E("CLI_SERVICE", "vibe-cli"), E("CLI_IMAGE", capture.IMAGE)
TIMEOUT, SLACK = E("CASE_TIMEOUT", "60"), int(E("TIP_SLACK_SLOTS", "2160"))
SOCK = E("CLI_SOCKET", "/vibe/node.socket")  # where the cli container sees the relay volume
HASKELL_SOCK = "/data/node.socket"  # docker-compose.yml, haskell-node-1's --socket-path
SETTLE = float(E("LOG_SETTLE_S", "1"))
ANCHOR, AFTER = E("START_ANCHOR", ""), float(E("START_AFTER_S", "0") or 0)
WAIT = bool(ANCHOR or E("START_AFTER_S"))
READY_TIMEOUT, READY_POLL = float(E("READY_TIMEOUT_S", "900")), float(E("READY_POLL_S", "10"))
DC = ["docker", "compose", "--profile", E("VIBE_PROFILE", "vibe-relay")]
FROZEN = ROOT / "tests/conformance/vectors/network/n2c_cli_haskell.json"
CLI_CONTAINER: list[str] = []  # the cli container cli_argv started, for remove_cli
SCRUB = [
    (re.compile(r'("(?:network_rtt|handshake rtt)":)[-+0-9.eE]+'), r"\1<rtt>"),
    (re.compile(r"((?:network|handshake) rtt:\s*)[0-9.]+s"), r"\1<rtt>s"),
    (re.compile(r"\b([A-Za-z][A-Za-z0-9-]*?-\d+(?:\.\d+)+)-[A-Za-z0-9]{22}\b"), r"\1-<unit>"),
    (re.compile(r"<socket>,\s+"), "<socket>, "),
]


class Void(Exception):
    """The step cannot judge (exit 2)."""


def sh(argv: list[str], check: bool = True) -> subprocess.CompletedProcess:
    p = subprocess.run(argv, capture_output=True, text=True, cwd=ROOT, timeout=int(TIMEOUT) + 60)
    if check and p.returncode != 0:
        raise Void(f"{' '.join(argv[:4])} ... exit {p.returncode}: {p.stderr.strip()[:200]}")
    return p


def scrub(text: str, socket: str) -> str:
    text = text.replace(socket, "<socket>")
    for pat, rep in SCRUB:
        text = pat.sub(rep, text)
    return text


def flag(args: list[str], name: str) -> str | None:
    return args[args.index(name) + 1] if name in args else None


def expected_line(args: list[str], magic: int) -> str:
    """The inbound_server.py line the case's handshake gives on vibe-relay."""
    if (flag(args, "-m") or flag(args, "--testnet-magic")) != str(magic):
        return "N2C handshake refused"
    if flag(args, "--mode") == "query":
        return "N2C handshake version query answered"
    return "N2C handshake accepted"


def judge(label: str, vibe: dict, want: dict, log: str, tip: dict | None) -> str:
    """'' for pass, else why the case fails."""
    if vibe["expected_line"] not in log:
        return f"vibe-relay log has no {vibe['expected_line']!r} for the case"
    if label == "query-tip":
        if "HandshakeError" in vibe["stderr"]:
            return "HandshakeError against vibe"
        if vibe["exit_code"] != 0:
            return ""  # handshake-only: protocol 7 fails closed on the legacy path
        try:
            mine = json.loads(vibe["stdout"])
        except ValueError:
            return f"vibe's query tip printed no JSON: {vibe['stdout'][:200]!r}"
        if tip is None or set(mine) != set(tip) or mine.get("era") != tip.get("era"):
            return f"vibe's tip {mine} does not match haskell's {tip}"
        return "" if abs(mine["slot"] - tip["slot"]) <= SLACK else f"tip slots {mine} vs {tip}"
    for key in ("exit_code", "stdout", "stderr"):
        got, exp = vibe[key], want[key]
        if key != "exit_code":
            got, exp = scrub(got, vibe["socket"]), scrub(exp, capture.SOCKET)
        if got != exp:
            return f"{key}: vibe {got!r} != haskell {exp!r}"
    return ""


def anchor_time(t0: float) -> float:
    """START_ANCHOR's mark as epoch seconds; the driver's start without one."""
    if not ANCHOR:
        return t0
    step, _, mark = ANCHOR.partition(":")
    battery = Path(E("BATTERY_DIR") or "/nonexistent")
    if not step or not mark:
        raise Void(f"START_ANCHOR={ANCHOR!r}: want <step>:<MARK>")
    while True:
        dirs = battery.is_dir() and [
            d for d in battery.iterdir() if re.fullmatch(rf"\d+-{re.escape(step)}", d.name)
        ]
        for d in dirs or []:
            try:
                value = json.loads((d / "marks.json").read_text()).get(mark)
            except (OSError, ValueError):
                continue
            if value:
                return datetime.fromisoformat(value).timestamp()
        if time.time() - t0 >= READY_TIMEOUT:
            raise Void(f"no {mark} mark from step {step} in {battery} after {READY_TIMEOUT:.0f}s")
        time.sleep(READY_POLL)


def running_services() -> list[str]:
    return sh(DC + ["ps", "--status", "running", "--services"]).stdout.split()


def devnet_magic() -> int:
    env = json.loads(sh(DC + ["exec", "-T", HASKELL, "cat", "/env/devnet.json"]).stdout)
    return env["testnet_magic"]


def wait_ready(cli: list[str], t0: float) -> int:
    """Sleep to the start time, then poll until both services run and vibe answers; the magic."""
    start = anchor_time(t0) + AFTER
    time.sleep(max(0.0, start - time.time()))
    deadline, magic, why = max(time.time(), start) + READY_TIMEOUT, None, ""
    while True:
        running = running_services()
        if HASKELL in running and magic is None:
            magic = devnet_magic()
            if magic != capture.MAGIC:
                return magic  # main() voids on it at once
        if magic is not None and VIBE in running:
            ping = ["ping", "--mode", "query", "-m", str(magic), "-j", "-q", SOCK]
            p = sh(cli + [TIMEOUT, "cardano-cli", *ping], check=False)
            if p.returncode == 0:
                return magic
            why = f"ping --mode query on {SOCK} exit {p.returncode}"
        else:
            why = f"not running: {sorted({HASKELL, VIBE} - set(running))}"
        if time.time() >= deadline:
            raise Void(f"not ready {READY_TIMEOUT:.0f}s after the start time: {why}")
        time.sleep(READY_POLL)


def cli_argv() -> list[str]:
    """Start the cli container; the ``docker exec`` argv prefix (ends with ``timeout``)."""
    if CLI_SERVICE in sh(DC + ["--profile", CLI_SERVICE, "config", "--services"]).stdout.split():
        start = DC + ["--profile", CLI_SERVICE, "run", "-d", "--rm", "--no-deps"]
        start += ["--entrypoint", "sleep", CLI_SERVICE, "infinity"]
    else:
        vols = json.loads(sh(DC + ["config", "--format", "json"]).stdout).get("volumes", {})
        vol = vols.get("relay", {}).get("name") or f"{os.environ['COMPOSE_PROJECT_NAME']}_relay"
        start = ["docker", "run", "-d", "--rm", "--network", "none"]
        start += ["-v", f"{vol}:{Path(SOCK).parent}:ro", "--entrypoint", "sleep", CLI_IMAGE]
        start += ["infinity"]
    lines = sh(start).stdout.split()
    if not lines:
        raise Void(f"{' '.join(start[:4])} ... printed no container")
    CLI_CONTAINER.append(lines[-1])
    return ["docker", "exec", lines[-1], "timeout"]


def remove_cli() -> None:
    """Remove the cli container ``cli_argv`` started (``--rm`` would only on its exit)."""
    while CLI_CONTAINER:
        subprocess.run(
            ["docker", "rm", "-f", CLI_CONTAINER.pop()], capture_output=True, check=False
        )


def main() -> int:
    t0 = time.time()
    out = Path(os.environ["DEVNET_LOG_DIR"])
    os.environ.setdefault("COMPOSE_FILE", "infra/devnet/docker-compose.yml")
    if E("PROJECT"):
        os.environ.setdefault("COMPOSE_PROJECT_NAME", E("PROJECT"))
    if WAIT:
        cli = cli_argv()
        magic = wait_ready(cli, t0)
    else:
        running = running_services()
        if HASKELL not in running or VIBE not in running:
            raise Void(f"not running: {sorted({HASKELL, VIBE} - set(running))}")
        magic = devnet_magic()
    if magic != capture.MAGIC:
        raise Void(f"devnet magic {magic}, the frozen Haskell half is at {capture.MAGIC}")
    if not WAIT:
        cli = cli_argv()
    frozen = {c["label"]: c for c in json.loads(FROZEN.read_text())["cases"]}
    rows, failed = [], []
    for label, case in capture.CASES.items():
        if label == "submit-wrong-magic":
            continue
        args = [SOCK if a == capture.SOCKET else a for a in case]
        since = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        p = sh(cli + [TIMEOUT, "cardano-cli", *args], check=False)
        if p.returncode in (125, 126, 127):
            raise Void(f"{label}: cli container exit {p.returncode}: {p.stderr.strip()[:200]}")
        time.sleep(SETTLE)  # the relay's log line can land after the client exits
        log = sh(DC + ["logs", "--no-color", "--no-log-prefix", "--since", since, VIBE]).stdout
        tip = None
        if label == "query-tip":
            q = ["query", "tip", "--testnet-magic", str(magic), "--socket-path", HASKELL_SOCK]
            h = sh(DC + ["exec", "-T", HASKELL, "timeout", TIMEOUT, "cardano-cli", *q], False)
            if h.returncode != 0:
                raise Void(f"haskell query tip exit {h.returncode}: {h.stderr.strip()[:200]}")
            tip = json.loads(h.stdout)
        vibe = {"socket": SOCK, "exit_code": p.returncode, "stdout": p.stdout, "stderr": p.stderr}
        vibe["expected_line"] = expected_line(args, magic)
        why = judge(label, vibe, frozen[label], log, tip)
        n2c = [x for x in log.splitlines() if "N2C " in x]
        row = {"label": label, "args": args, "vibe": vibe, "haskell_tip": tip, "n2c_log": n2c}
        row["verdict"], row["why"] = ("fail", why) if why else ("pass", "")
        rows.append(row)
        failed += [f"{label}: {why}"] if why else []
    record = {"magic": magic, "cli": cli, "cases": rows}
    (out / "cases.json").write_text(json.dumps(record, indent=1) + "\n")
    verdict = "fail" if failed else "pass"
    reason = "; ".join(failed) or f"{len(rows)} C1 cases agree with the frozen Haskell half"
    cases = {r["label"]: r["verdict"] for r in rows}
    summary = {"verdict": verdict, "reason": reason, "magic": magic, "cases": cases}
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    print(f"n2c_c1_cases: {verdict}: {reason}")
    return 1 if failed else 0


if __name__ == "__main__":
    if not E("DEVNET_LOG_DIR"):
        print("n2c_c1_cases: DEVNET_LOG_DIR is not set", file=sys.stderr)
        sys.exit(2)
    try:
        try:
            code = main()
        finally:
            remove_cli()
        sys.exit(code)
    except (Void, subprocess.TimeoutExpired, KeyError, ValueError) as e:
        summary = {"verdict": "void", "reason": f"{type(e).__name__}: {e}"}
        Path(E("DEVNET_LOG_DIR"), "summary.json").write_text(json.dumps(summary) + "\n")
        print(f"n2c_c1_cases: void: {e}", file=sys.stderr)
        sys.exit(2)
