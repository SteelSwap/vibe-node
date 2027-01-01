"""The battery step drivers of M7.0.6c, checked without Docker.

``infra/devnet/scripts/battery_steps/`` holds the drivers a battery manifest
runs (infra/devnet/README.md, "Battery runner"). Here every driver runs under
bash with a fake ``docker`` first on PATH that logs its argv and answers from
a small state directory, as ``test_killcycle_harness.py`` does:

* ``killcycle_step.sh``: summary.json from killcycle's report.json on success
  and on failure (and a missing report), the ``unlinked`` limit of the
  M7.2.6c re-check, the driven service brought back when it ran before, and
  the battery's compose files passed to killcycle.sh, which takes them
  (``KILLCYCLE_COMPOSE_FILE``) in its dry run, the chaos override in
  power-loss mode only, and no restore after a TERM;
* ``tx_load.py``, against a fake node with one genesis UTxO, a mempool and
  forks: payments chained on change outputs (no input spent twice), the chain
  picked up from the node after a reject, a transport error or starvation,
  a reject after a fork counted as orphaned, the rate paced round robin over
  the targets and stopped at the duration, its summary line;
* ``tx_load.sh``: the gov-runner command, summary.json from that line
  (pass, the fail rules, orphaned rejects not held against it, void on a
  target that is down), and its dry run;
* ``script_step.sh``: pass on exit 0 with the reports, the script kept to
  infra/devnet/scripts, and the battery's DEVNET_INIT_ARGS not passed on.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
STEPS = REPO / "infra/devnet/scripts/battery_steps"
KILLCYCLE = REPO / "infra/devnet/scripts/killcycle.sh"
PROJECT = "vibe-devnet-test"

#: The fake docker: every argv to calls.log (one line, words joined by a tab);
#: ``compose ... ps -q --status running SVC`` prints an id when $STATE/up-SVC
#: exists, ``compose ... up -d --no-deps SVC`` creates it, ``compose ... run``
#: prints $STATE/run.out when there is one. Anything else succeeds silently.
FAKE_DOCKER = r"""#!/usr/bin/env bash
printf '%s\t' "$@" >>"$STATE/calls.log"; echo >>"$STATE/calls.log"
[ "$1" = compose ] || exit 0
last="${!#}"
case " $* " in
    *" ps -q --status running "*) [ -e "$STATE/up-$last" ] && echo "cid-$last"; exit 0 ;;
    *" up -d --no-deps "*) touch "$STATE/up-$last"; exit 0 ;;
    *" run "*) [ -e "$STATE/run.out" ] && cat "$STATE/run.out"; exit "$(cat "$STATE/run.rc" 2>/dev/null || echo 0)" ;;
esac
exit 0
"""

#: A stand-in for killcycle.sh: records the env it got, removes the service
#: (as its exit trap's docker rm -f does), writes report.json and cycles.jsonl
#: from STUB_OK / STUB_UNLINKED / STUB_CYCLES_RUN (default 2), exits STUB_RC. STUB_NO_REPORT=1 writes none;
#: STUB_TERM=1 sends the step a TERM first (the runner's timeout).
STUB_KILLCYCLE = r"""#!/usr/bin/env bash
env | grep -E '^(KILLCYCLE_COMPOSE_FILE|SERVICE|MODE|SEED|CYCLES)=' | sort >"$STATE/killcycle.env"
rm -f "$STATE/up-$SERVICE"
[ "${STUB_TERM:-0}" != 1 ] || kill -TERM "$PPID"
if [ "$MODE" = power-loss ]; then out="$DEVNET_LOG_DIR/$PROJECT.powerloss-$SERVICE"; else out="$DEVNET_LOG_DIR/$PROJECT.killcycle"; fi
mkdir -p "$out"
if [ "${STUB_NO_REPORT:-0}" != 1 ]; then
    printf '{"ok": %s, "seed": 7, "counts": {"cycles_planned": 2, "cycles_run": %s}, "failures": []}\n' \
        "$STUB_OK" "${STUB_CYCLES_RUN:-2}" >"$out/report.json"
    : >"$out/cycles.jsonl"
    for n in ${STUB_UNLINKED:-}; do
        printf '{"cycle": 1, "check": {"verdict": "pass", "details": {"trace": {"unlinked": %s}}}}\n' "$n" >>"$out/cycles.jsonl"
    done
fi
exit "${STUB_RC:-0}"
"""


class Bench:
    """A step's world: fake docker on PATH, a state dir, the step's log dir."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.bin = tmp / "bin"
        self.bin.mkdir()
        self.state = tmp / "state"
        self.state.mkdir()
        self.log = tmp / "step"
        self.log.mkdir()
        _exe(self.bin / "docker", FAKE_DOCKER)
        # The fakes append to these; created here, so a step that calls nothing reads empty.
        (self.state / "calls.log").touch()
        (self.state / "compose_files.log").touch()
        # python3 for the drivers' helpers: the interpreter running the tests.
        (self.bin / "python3").symlink_to(sys.executable)
        self.compose_file = f"{REPO}/infra/devnet/docker-compose.yml:{REPO}/infra/devnet/chaos/docker-compose.chaos.yml"

    def env(self, **extra: str) -> dict[str, str]:
        return {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "STATE": str(self.state),
            "DEVNET_LOG_DIR": str(self.log),
            "COMPOSE_FILE": self.compose_file,
            "COMPOSE_PROJECT_NAME": PROJECT,
            "PROJECT": PROJECT,
            "PROFILE": "conway",
            **extra,
        }

    def run(self, script: Path, *args: str, **extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(script), *args],
            env=self.env(**extra),
            capture_output=True,
            text=True,
            timeout=60,
            cwd=REPO,
        )

    def summary(self) -> dict:
        return json.loads((self.log / "summary.json").read_text())

    def calls(self) -> list[list[str]]:
        text = (self.state / "calls.log").read_text()
        return [line.rstrip("\t").split("\t") for line in text.splitlines() if line]


def _exe(path: Path, text: str) -> Path:
    path.write_text(text)
    path.chmod(0o755)
    return path


@pytest.fixture
def bench(tmp_path: Path) -> Bench:
    return Bench(tmp_path)


# ---- killcycle_step.sh ------------------------------------------------------


def _killcycle_step(bench: Bench, **env: str) -> subprocess.CompletedProcess[str]:
    stub = _exe(bench.tmp / "killcycle-stub.sh", STUB_KILLCYCLE)
    # The power-loss AppArmor preflight reads the host; here it reads the bench
    # (no AppArmor unless a test says otherwise).
    env.setdefault("APPARMOR_SYS", str(bench.tmp / "no-apparmor"))
    return bench.run(STEPS / "killcycle_step.sh", KILLCYCLE=str(stub), **env)


def test_killcycle_step_is_void_when_no_cycle_ran(bench: Bench) -> None:
    # The C2 battery's power-loss steps: the relay never started (runc could not
    # apply the AppArmor profile), killcycle aborted with 0 of 50 cycles run.
    r = _killcycle_step(
        bench,
        MODE="power-loss",
        SERVICE="haskell-relay",
        STUB_OK="false",
        STUB_RC="1",
        STUB_CYCLES_RUN="0",
    )
    assert r.returncode == 2, r.stdout + r.stderr
    s = bench.summary()
    assert s["verdict"] == "void", s
    assert s["reason"].startswith("killcycle power-loss of haskell-relay ran 0 of 2 cycles: ")
    assert "report.json is not ok" in s["reason"] and s["detail"]["void"] is True


@pytest.mark.parametrize(("installed", "verdict"), [(False, "void"), (True, "pass")])
def test_killcycle_step_power_loss_preflight_needs_the_apparmor_profile(
    bench: Bench, installed: bool, verdict: str
) -> None:
    sys_dir, prof_dir = bench.tmp / "apparmor-sys", bench.tmp / "apparmor.d"
    sys_dir.mkdir()
    prof_dir.mkdir()
    if installed:
        (prof_dir / "vibe-devnet-lazyfs").write_text("profile vibe-devnet-lazyfs {}\n")
    r = _killcycle_step(
        bench,
        MODE="power-loss",
        SERVICE="haskell-relay",
        STUB_OK="true",
        APPARMOR_SYS=str(sys_dir),
        APPARMOR_DIR=str(prof_dir),
    )
    s = bench.summary()
    assert s["verdict"] == verdict, s
    if not installed:
        assert r.returncode == 2 and "vibe-devnet-lazyfs" in s["reason"]
        # Void before killcycle ran.
        assert not (bench.state / "killcycle.env").exists()
    # A process-kill step needs no profile.
    r = _killcycle_step(
        bench,
        SERVICE="vibe-relay",
        STUB_OK="true",
        APPARMOR_SYS=str(sys_dir),
        APPARMOR_DIR=str(prof_dir),
    )
    assert r.returncode == 0, r.stdout + r.stderr


def test_killcycle_step_passes_on_an_ok_report_and_restores_the_service(bench: Bench) -> None:
    (bench.state / "up-vibe-relay").touch()  # vibe-relay ran before the step
    r = _killcycle_step(bench, SERVICE="vibe-relay", SEED="26", CYCLES="2", STUB_OK="true")
    assert r.returncode == 0, r.stdout + r.stderr
    s = bench.summary()
    assert s["verdict"] == "pass", s
    assert s["detail"]["report"] == f"{bench.log}/{PROJECT}.killcycle/report.json"
    assert s["detail"]["restored"] is True and s["detail"]["killcycle_exit"] == 0
    # killcycle removed it; the step brought it back with the battery's files.
    assert (bench.state / "up-vibe-relay").exists()
    ups = [c for c in bench.calls() if "up" in c]
    assert ups == [["compose", "--profile", "vibe-relay", "up", "-d", "--no-deps", "vibe-relay"]]


def test_killcycle_step_fails_on_a_failed_report_and_still_restores(bench: Bench) -> None:
    (bench.state / "up-vibe-relay").touch()
    r = _killcycle_step(bench, SERVICE="vibe-relay", STUB_OK="false", STUB_RC="1")
    assert r.returncode == 1
    s = bench.summary()
    assert s["verdict"] == "fail"
    assert "report.json is not ok" in s["reason"] and "killcycle.sh exit 1" in s["reason"]
    assert s["detail"]["ok"] is False and s["detail"]["restored"] is True
    assert (bench.state / "up-vibe-relay").exists()


def test_killcycle_step_fails_without_a_report(bench: Bench) -> None:
    r = _killcycle_step(bench, SERVICE="vibe-relay", STUB_NO_REPORT="1", STUB_RC="1")
    assert r.returncode == 1
    assert "no readable report.json" in bench.summary()["reason"]


def test_killcycle_step_does_not_start_a_service_that_was_not_running(bench: Bench) -> None:
    r = _killcycle_step(bench, SERVICE="vibe-relay", STUB_OK="true")
    assert r.returncode == 0, r.stdout + r.stderr
    assert bench.summary()["detail"]["restored"] is None
    assert not any("up" in c for c in bench.calls())
    # RESTORE=1 brings it up even so.
    r = _killcycle_step(bench, SERVICE="vibe-relay", STUB_OK="true", RESTORE="1")
    assert r.returncode == 0 and bench.summary()["detail"]["restored"] is True


def test_killcycle_step_fails_when_the_restore_does_not_bring_it_back(bench: Bench) -> None:
    (bench.state / "up-vibe-relay").touch()
    # A docker whose `up` does nothing: the service stays down.
    _exe(
        bench.bin / "docker",
        FAKE_DOCKER.replace('touch "$STATE/up-$last"; exit 0', "exit 0"),
    )
    r = _killcycle_step(bench, SERVICE="vibe-relay", STUB_OK="true")
    assert r.returncode == 1
    assert "was not running again after the restore" in bench.summary()["reason"]


def test_killcycle_step_does_not_restore_after_a_term(bench: Bench) -> None:
    # The runner KILLs a step 10 s after its TERM: no time for an `up`.
    (bench.state / "up-vibe-relay").touch()
    r = _killcycle_step(bench, SERVICE="vibe-relay", STUB_OK="true", STUB_TERM="1")
    assert r.returncode == 1, r.stdout + r.stderr
    s = bench.summary()
    assert s["verdict"] == "fail" and "stopped by SIGTERM" in s["reason"]
    assert s["detail"]["restored"] is None and s["detail"]["restore_skipped"] is True
    assert not any("up" in c for c in bench.calls())
    assert not (bench.state / "up-vibe-relay").exists()


@pytest.mark.parametrize(
    ("unlinked", "verdict", "why"),
    [
        ("0 0 0", "pass", None),
        ("0 3 0", "fail", "unlinked reached 3 (limit 0)"),
        ("", "fail", "no cycle recorded an unlinked count"),
    ],
)
def test_killcycle_step_unlinked_limit(
    bench: Bench, unlinked: str, verdict: str, why: str | None
) -> None:
    r = _killcycle_step(
        bench, SERVICE="vibe-relay", STUB_OK="true", STUB_UNLINKED=unlinked, MAX_UNLINKED="0"
    )
    s = bench.summary()
    assert s["verdict"] == verdict and r.returncode == (0 if verdict == "pass" else 1)
    if why:
        assert why in s["reason"]
    else:
        assert s["detail"]["unlinked"] == {"limit": 0, "cycles_counted": 3, "max": 0, "last": 0}


def test_killcycle_step_passes_the_battery_compose_files_and_settings(bench: Bench) -> None:
    r = _killcycle_step(
        bench, MODE="power-loss", SERVICE="haskell-relay", SEED="1414", CYCLES="50", STUB_OK="true"
    )
    assert r.returncode == 0, r.stdout + r.stderr
    got = dict(
        line.split("=", 1) for line in (bench.state / "killcycle.env").read_text().splitlines()
    )
    assert got == {
        "KILLCYCLE_COMPOSE_FILE": bench.compose_file,
        "MODE": "power-loss",
        "SERVICE": "haskell-relay",
        "SEED": "1414",
        "CYCLES": "50",
    }
    assert bench.summary()["detail"]["report"].endswith(
        f"{PROJECT}.powerloss-haskell-relay/report.json"
    )
    # The before-check names the chaos profile, which haskell-relay belongs to.
    assert ["compose", "--profile", "vibe-relay", "--profile", "chaos", "ps", "-q", "--status",
            "running", "haskell-relay"] in bench.calls()  # fmt: skip


@pytest.mark.parametrize(
    ("env", "why"),
    [
        ({"SERVICE": "vibe-node"}, "SERVICE=vibe-node is not one killcycle.sh may drive"),
        (
            {"MODE": "power-loss", "SERVICE": "vibe-uv-standin"},
            "is not one killcycle.sh may drive",
        ),
        ({"RESTORE": "yes"}, "RESTORE must be auto, 0 or 1"),
        ({"MAX_UNLINKED": "none"}, "MAX_UNLINKED must be a count"),
        ({"COMPOSE_PROJECT_NAME": "other"}, "killcycle drives project"),
    ],
)
def test_killcycle_step_refuses_bad_settings_before_killcycle(
    bench: Bench, env: dict[str, str], why: str
) -> None:
    r = _killcycle_step(bench, **env)
    assert r.returncode == 1 and why in bench.summary()["reason"]
    assert not (bench.state / "killcycle.env").exists()


def _killcycle_dry_run(tmp: Path, **env: str) -> str:
    fake = tmp / "dry-bin"
    fake.mkdir(exist_ok=True)
    _exe(fake / "docker", "#!/bin/sh\nexit 1\n")
    full = {"PATH": f"{fake}:/usr/bin:/bin", "DRY_RUN": "1", "PYTHON": sys.executable, **env}
    r = subprocess.run(
        ["bash", str(KILLCYCLE)], env=full, capture_output=True, text=True, timeout=60, cwd="/"
    )
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_killcycle_takes_the_compose_files_from_killcycle_compose_file(tmp_path: Path) -> None:
    files = "/x/docker-compose.yml:/x/chaos/docker-compose.chaos.yml:/x/battery.override.yml"
    kill = _killcycle_dry_run(tmp_path, SEED="1", CYCLES="1", KILLCYCLE_COMPOSE_FILE=files)
    base = (
        "docker compose -f /x/docker-compose.yml -f /x/battery.override.yml -p vibe-devnet-dryrun"
    )
    # process-kill: the battery's files, the chaos override dropped.
    assert f"+ {base} --profile vibe-relay up --no-start --no-deps vibe-relay" in kill
    assert "chaos" not in kill
    power = _killcycle_dry_run(
        tmp_path, SEED="1", CYCLES="1", MODE="power-loss", SERVICE="vibe-relay",
        KILLCYCLE_COMPOSE_FILE=files,
    )  # fmt: skip
    chaos = (
        "docker compose -f /x/docker-compose.yml -f /x/battery.override.yml"
        " -f infra/devnet/chaos/docker-compose.chaos.yml -p vibe-devnet-dryrun"
        " --profile vibe-relay --profile chaos"
    )
    # power-loss: the base image from the base files first, then the chaos set.
    assert f"+ {base} --profile vibe-relay build devnet-init vibe-relay" in power
    assert f"+ {chaos} build devnet-init vibe-relay" in power
    assert f"+ {chaos} up --no-start --no-deps vibe-relay" in power


def test_killcycle_without_the_variable_is_unchanged(tmp_path: Path) -> None:
    out = _killcycle_dry_run(tmp_path, SEED="1", CYCLES="1")
    assert (
        "+ docker compose -f infra/devnet/docker-compose.yml -p vibe-devnet-dryrun"
        " --profile vibe-relay up --no-start --no-deps vibe-relay"
    ) in out
    r = subprocess.run(
        ["bash", str(KILLCYCLE)],
        env={"PATH": "/usr/bin:/bin", "DRY_RUN": "1", "PYTHON": sys.executable,
             "SEED": "1", "CYCLES": "1",
             "KILLCYCLE_COMPOSE_FILE": "/x/chaos/docker-compose.chaos.yml"},
        capture_output=True, text=True, timeout=60, cwd="/",
    )  # fmt: skip
    assert r.returncode == 2 and "names no base compose file" in r.stderr


def test_drivers_pass_shellcheck() -> None:
    if shutil.which("shellcheck") is None:
        pytest.skip("shellcheck not installed (CI installs it)")
    scripts = sorted(str(p) for p in STEPS.glob("*.sh")) + [str(KILLCYCLE)]
    r = subprocess.run(
        ["shellcheck", "-S", "warning", "-x", *scripts], capture_output=True, text=True, cwd=STEPS
    )
    assert r.returncode == 0, r.stdout


def test_drivers_are_executable() -> None:
    for p in STEPS.glob("*.sh"):
        assert os.access(p, os.X_OK) == (p.name != "lib.sh"), p


# ---- tx_load.py and tx_load.sh ----------------------------------------------

_spec = importlib.util.spec_from_file_location(
    "devnet_tx_load", REPO / "infra/devnet/scripts/tx_load.py"
)
assert _spec is not None and _spec.loader is not None
tx_load = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tx_load)
ADA = tx_load.ADA


class FakeNode:
    """One node's ledger and mempool, through the calls tx_load.py makes.

    ``query utxo`` shows the ledger, ``tx-exists`` the mempool. A payment is
    tagged bytes (``txid|txin|change|amount``); ``submit`` applies it on top of
    the mempool as the Haskell mempool does (its input must be a ledger or
    mempool output that no mempool transaction spends), else ``MsgRejectTx``.
    ``forge`` moves mempool transactions into a block, ``rollback`` takes a
    block back out: its transactions are not re-added, and the mempool keeps
    only what still applies (``implSyncWithLedger`` revalidates ``isTxs``).
    A real devnet key has one genesis UTxO, so the tests start from one.
    """

    def __init__(self, utxo: dict[str, int], fail_build: bool = False) -> None:
        self.ledger = dict(utxo)
        #: (txid, its input, the input's value, its outputs)
        self.mempool: list[tuple[str, str, int, dict[str, int]]] = []
        self.fail_build = fail_build
        self.mempool_down = False
        self.built: list[tuple[str, int]] = []

    # cardano-cli
    def utxo(self, _address: str) -> dict[str, int]:
        return dict(self.ledger)

    def in_mempool(self, txid: str) -> bool:
        if self.mempool_down:
            raise tx_load.CliError("query tx-mempool (1): no socket")
        return any(t == txid for t, _, _, _ in self.mempool)

    def payment(self, txin, _addr, change, amount, fee, skey) -> bytes:
        if self.fail_build:
            raise tx_load.CliError(f"transaction build-raw (1): cannot read {skey}")
        self.built.append((txin, change))
        return f"tx{len(self.built)}|{txin}|{change}|{amount}".encode()

    # LocalTxSubmission
    def available(self) -> dict[str, int]:
        avail = dict(self.ledger)
        for _, txin, _, outs in self.mempool:
            avail.pop(txin, None)
            avail.update(outs)
        return avail

    def submit(self, tx: bytes) -> dict:
        txid, txin, change, amount = tx.decode().split("|")
        avail = self.available()
        if txin not in avail:
            return {"outcome": "MsgRejectTx", "reason_hex": "8201"}
        outs = {f"{txid}#0": int(change), f"{txid}#1": int(amount)}
        self.mempool.append((txid, txin, avail[txin], outs))
        return {"outcome": "MsgAcceptTx", "elapsed_ms": 3}

    # the chain
    def forge(self, n: int | None = None) -> list:
        block, self.mempool = self.mempool[:n], self.mempool[len(self.mempool[:n]) :]
        for _, txin, _, outs in block:
            del self.ledger[txin]
            self.ledger.update(outs)
        return block

    def rollback(self, block: list) -> None:
        for _, txin, value, outs in reversed(block):
            for out in outs:
                del self.ledger[out]
            self.ledger[txin] = value
        kept, self.mempool = self.mempool, []
        for entry in kept:
            if entry[1] in self.available():
                self.mempool.append(entry)


def _txid(tx: bytes) -> str:
    return tx.decode().split("|")[0]


def _chain(node: FakeNode, name: str = "haskell-node-1") -> object:
    return tx_load.Chain(name, node, "addr_test1", Path("/env/utxo-keys/utxo1/utxo.skey"))


def _pay(chain, node: FakeNode, submit=None) -> dict:
    return tx_load.step(chain, 2 * ADA, ADA // 2, submit or node.submit, _txid)


def test_tx_load_chains_change_outputs_and_never_spends_twice() -> None:
    node = FakeNode({"genesis#0": 1000 * ADA})
    chain = _chain(node)
    rows = [_pay(chain, node) for _ in range(3)]
    node.forge()  # the three go into a block; the chain goes on without a look
    rows += [_pay(chain, node) for _ in range(2)]
    assert [r["spends"] for r in rows] == ["genesis#0", "tx1#0", "tx2#0", "tx3#0", "tx4#0"]
    assert [c for _, c in node.built] == [1000 * ADA - 5 * ADA // 2 * k for k in range(1, 6)]
    assert chain.counts == {
        "submitted": 5,
        "accepted": 5,
        "rejected": 0,
        "orphaned": 0,
        "errors": 0,
        "starved": 0,
    }
    assert chain.resyncs == 1  # the first payment only reads the ledger
    assert chain.confirmed() == 3


@pytest.mark.parametrize("confirmed", [False, True], ids=["in-mempool", "in-a-block"])
def test_tx_load_goes_on_after_a_reject_on_one_utxo(confirmed: bool) -> None:
    # One genesis UTxO, as a real devnet key has: after a reject the chain is
    # picked up from the node, never starved by outputs it spent itself.
    node = FakeNode({"genesis#0": 1000 * ADA})
    chain = _chain(node)
    answers = iter([None, {"outcome": "MsgRejectTx", "reason_hex": "8201"}, None, None])

    def submit(tx: bytes) -> dict:
        return next(answers) or node.submit(tx)

    rows = [_pay(chain, node, submit)]
    if confirmed:
        node.forge()  # tx1 is in a block: its change is a ledger UTxO
    rows += [_pay(chain, node, submit) for _ in range(3)]
    assert rows[1]["outcome"] == "MsgRejectTx" and rows[1]["counted_as"] == "rejected"
    assert rows[1]["reason_hex"] == "8201"
    # The reject held nothing: the next payment spends tx1's change again.
    assert [r["spends"] for r in rows] == ["genesis#0", "tx1#0", "tx1#0", "tx3#0"]
    assert chain.counts["accepted"] == 3 and chain.counts["rejected"] == 1
    assert chain.counts["starved"] == 0 and chain.resyncs == 2


def test_tx_load_counts_a_reject_after_a_fork_as_orphaned_and_starts_again() -> None:
    node = FakeNode({"genesis#0": 1000 * ADA})
    chain = _chain(node)
    rows = [_pay(chain, node) for _ in range(3)]
    block = node.forge(2)  # tx1 and tx2 in a block, tx3 on top in the mempool
    node.rollback(block)  # a fork without that block: tx1..tx3 are gone
    assert node.mempool == [] and node.ledger == {"genesis#0": 1000 * ADA}
    rows += [_pay(chain, node) for _ in range(2)]
    assert rows[3]["spends"] == "tx3#0" and rows[3]["outcome"] == "MsgRejectTx"
    assert rows[3]["counted_as"] == "orphaned"
    # Nothing of ours is left in the mempool: genesis#0 is free again.
    assert rows[4]["spends"] == "genesis#0" and rows[4]["outcome"] == "MsgAcceptTx"
    assert chain.counts["orphaned"] == 1 and chain.counts["rejected"] == 0
    assert chain.counts["starved"] == 0


def test_tx_load_counts_real_rejects_as_rejected() -> None:
    # A fresh ledger input rejected, and a payment rejected while its parent
    # is still in the mempool: rejects that say something about the payment.
    node = FakeNode({"genesis#0": 1000 * ADA})
    chain = _chain(node)

    def refuse(_tx: bytes) -> dict:
        return {"outcome": "MsgRejectTx", "reason_hex": "82"}

    assert _pay(chain, node, refuse)["counted_as"] == "rejected"
    assert _pay(chain, node)["outcome"] == "MsgAcceptTx"  # genesis#0, from the ledger
    # tx3 spends tx2's change while tx2 is still in the mempool.
    assert _pay(chain, node, refuse)["counted_as"] == "rejected"
    assert chain.counts["rejected"] == 2 and chain.counts["orphaned"] == 0


def test_tx_load_counts_transport_and_build_failures_and_starvation() -> None:
    node = FakeNode({"genesis#0": 1000 * ADA})
    chain = _chain(node)

    def boom(_tx: bytes) -> dict:
        raise ConnectionRefusedError("no socket")

    row = _pay(chain, node, boom)
    assert row["outcome"] == "transport_error" and "ConnectionRefusedError" in row["closed_by"]
    # It never reached the mempool, so its input is free again.
    assert _pay(chain, node)["spends"] == "genesis#0"

    def lost_answer(tx: bytes) -> dict:
        node.submit(tx)
        raise TimeoutError("no answer")

    # This one reached the mempool though the answer was lost: the chain goes on from it.
    assert _pay(chain, node, lost_answer)["outcome"] == "transport_error"
    assert _pay(chain, node)["spends"] == "tx3#0"
    assert chain.counts == {
        "submitted": 4,
        "accepted": 2,
        "rejected": 0,
        "orphaned": 0,
        "errors": 2,
        "starved": 0,
    }

    broken = _chain(FakeNode({"genesis#0": 1000 * ADA}, fail_build=True))
    row = tx_load.step(broken, 2 * ADA, ADA // 2, boom, _txid)
    assert row["outcome"] == "build_failed" and broken.counts["errors"] == 1
    assert "utxo.skey" not in row["error"] and "<skey>" in row["error"]


def test_tx_load_starved_reads_the_node_again_next_tick() -> None:
    node = FakeNode({"dust#0": 2 * ADA})
    chain = _chain(node)
    assert _pay(chain, node)["outcome"] == "starved"
    node.ledger["funds#0"] = 100 * ADA  # the key is funded
    assert _pay(chain, node)["spends"] == "funds#0"
    assert chain.counts["starved"] == 1 and chain.resyncs == 2


def test_tx_load_starves_a_tick_when_the_mempool_does_not_answer() -> None:
    node = FakeNode({"genesis#0": 1000 * ADA})
    chain = _chain(node)

    def refuse(_tx: bytes) -> dict:
        return {"outcome": "MsgRejectTx"}

    _pay(chain, node)
    node.mempool_down = True
    assert _pay(chain, node, refuse)["counted_as"] == "rejected"  # no answer: not orphaned
    assert _pay(chain, node)["outcome"] == "starved"
    node.mempool_down = False
    assert _pay(chain, node)["spends"] == "tx1#0"


def test_tx_load_paces_round_robin_and_prints_its_summary(capsys: pytest.CaptureFixture) -> None:
    now = [100.0]
    nodes = {"haskell-node-1": FakeNode({"g1#0": 1000 * ADA}),
             "haskell-node-2": FakeNode({"g2#0": 1000 * ADA})}  # fmt: skip
    chains = [_chain(n, name) for name, n in nodes.items()]
    args = argparse.Namespace(rate=2.0, duration=3.0, amount=2 * ADA, fee=ADA // 2)
    seen: list[str] = []

    def submit(chain: object, tx: bytes) -> dict:
        seen.append(chain.node)
        return nodes[chain.node].submit(tx)

    def sleep(s: float) -> None:
        now[0] += s

    summary = tx_load.run(chains, args, submit, _txid, clock=lambda: now[0], sleep=sleep)
    assert seen == ["haskell-node-1", "haskell-node-2"] * 3  # 2/s for 3 s
    assert now[0] == pytest.approx(102.5)  # the last one is due at t0 + 5/2
    assert summary["submitted"] == summary["accepted"] == 6
    assert summary["per_node"]["haskell-node-2"]["accepted"] == 3
    assert summary["confirmed"] == 0  # accepted into the mempools, no block yet
    out = capsys.readouterr().out.splitlines()
    assert sum(line.startswith("TXLOAD {") for line in out) == 6
    assert json.loads(out[-1].removeprefix("TXLOAD-SUMMARY "))["accepted"] == 6


def test_tx_load_stops_at_the_duration_when_payments_fall_behind() -> None:
    now = [0.0]
    node = FakeNode({"g#0": 1000 * ADA})
    args = argparse.Namespace(rate=2.0, duration=3.0, amount=2 * ADA, fee=ADA // 2)

    def slow(_chain: object, tx: bytes) -> dict:
        now[0] += 1.0  # a payment takes 1 s, twice the 0.5 s the rate allows
        return node.submit(tx)

    def sleep(s: float) -> None:
        now[0] += s

    summary = tx_load.run([_chain(node)], args, slow, _txid, clock=lambda: now[0], sleep=sleep)
    assert summary["submitted"] == 3 and summary["elapsed_s"] == 3.0


def _tx_load_output(accepted: int, rejected: int = 0, errors: int = 0, orphaned: int = 0) -> str:
    total = {"submitted": accepted + rejected + orphaned, "accepted": accepted,
             "rejected": rejected, "orphaned": orphaned, "errors": errors, "starved": 0,
             "confirmed": accepted}  # fmt: skip
    return 'TXLOAD {"n":0}\nTXLOAD-SUMMARY ' + json.dumps({**total, "per_node": {}}) + "\n"


def test_tx_load_step_passes_when_every_payment_is_accepted(bench: Bench) -> None:
    for svc in ("haskell-node-1", "haskell-node-2"):
        (bench.state / f"up-{svc}").touch()
    (bench.state / "run.out").write_text(_tx_load_output(20))
    r = bench.run(STEPS / "tx_load.sh", TX_LOAD_NODES="haskell-node-1,haskell-node-2",
                  TX_LOAD_RATE="2", TX_LOAD_DURATION="10")  # fmt: skip
    assert r.returncode == 0, r.stdout + r.stderr
    s = bench.summary()
    assert s["verdict"] == "pass" and "accepted 20" in s["reason"]
    (run,) = [c for c in bench.calls() if "run" in c]
    assert run == ["compose", "--profile", "governance", "run", "--rm", "-T", "--no-deps",
                   "--entrypoint", "python3", "gov-runner", "/opt/gov/tx_load.py", "--nodes",
                   "haskell-node-1,haskell-node-2", "--rate", "2", "--duration", "10"]  # fmt: skip
    assert (bench.log / "tx_load.log").read_text().startswith("TXLOAD ")


def test_tx_load_step_does_not_hold_orphaned_rejects_against_it(bench: Bench) -> None:
    (bench.state / "up-haskell-node-1").touch()
    (bench.state / "run.out").write_text(_tx_load_output(18, orphaned=2))
    r = bench.run(STEPS / "tx_load.sh")
    assert r.returncode == 0, r.stdout + r.stderr
    reason = bench.summary()["reason"]
    assert "orphaned 2" in reason and "rejected 0" in reason and "confirmed 18" in reason


@pytest.mark.parametrize(
    ("output", "rc", "env", "why"),
    [
        (_tx_load_output(19, rejected=1), "0", {}, "1 rejected and 0 errors, more than 0"),
        (_tx_load_output(0, errors=3), "0", {"TX_LOAD_MAX_REJECTED": "5"}, "0 accepted"),
        ("TXLOAD {}\n", "1", {}, "no TXLOAD-SUMMARY line"),
        (_tx_load_output(5), "1", {}, "tx_load.py exit 1"),
    ],
)
def test_tx_load_step_fails(bench: Bench, output: str, rc: str, env: dict, why: str) -> None:
    (bench.state / "up-haskell-node-1").touch()
    (bench.state / "run.out").write_text(output)
    (bench.state / "run.rc").write_text(rc)
    r = bench.run(STEPS / "tx_load.sh", **env)
    assert r.returncode == 1
    assert bench.summary()["verdict"] == "fail" and why in bench.summary()["reason"]


def test_tx_load_step_is_void_when_a_target_is_down(bench: Bench) -> None:
    r = bench.run(STEPS / "tx_load.sh")
    assert r.returncode == 2 and "haskell-node-1 is not running" in bench.summary()["reason"]
    assert not any("run" in c for c in bench.calls())


def test_tx_load_dry_run_needs_no_docker_and_no_battery(tmp_path: Path) -> None:
    r = subprocess.run(
        ["bash", str(STEPS / "tx_load.sh")],
        env={"PATH": "/usr/bin:/bin", "TX_LOAD_DRY_RUN": "1", "TX_LOAD_FEE": "400000"},
        capture_output=True, text=True, timeout=30,
    )  # fmt: skip
    assert r.returncode == 0, r.stderr
    assert "+ docker compose --profile governance run" in r.stdout
    assert "--fee 400000" in r.stdout


# ---- script_step.sh ---------------------------------------------------------


def _script_tree(bench: Bench, body: str) -> Path:
    """A tree with the step drivers and one stand-alone script, fake.sh."""
    steps = bench.tmp / "root/infra/devnet/scripts/battery_steps"
    steps.mkdir(parents=True)
    for name in ("lib.sh", "script_step.sh"):
        shutil.copy2(STEPS / name, steps / name)
    _exe(steps.parent / "fake.sh", body)
    _exe(steps.parent / "not-exec.sh", "#!/bin/sh\n").chmod(0o644)
    return steps / "script_step.sh"


SCENARIO_LIKE = r"""#!/usr/bin/env bash
echo "args: $*"
echo "init args: ${DEVNET_INIT_ARGS-unset}"
mkdir -p "$DEVNET_LOG_DIR/$PROJECT.scenario-a-7"
echo '{"ok": true}' >"$DEVNET_LOG_DIR/$PROJECT.scenario-a-7/report.json"
echo 'SCENARIO-REPORT {"scenario": "a", "ok": true}'
echo 'SCENARIO-REPORT not json'
exit "${FAKE_RC:-0}"
"""


def test_script_step_passes_on_exit_0_with_the_reports(bench: Bench) -> None:
    step = _script_tree(bench, SCENARIO_LIKE)
    r = bench.run(step, "fake.sh", "--all", "--seed", "7", REPORT_PREFIX="SCENARIO-REPORT ")
    assert r.returncode == 0, r.stdout + r.stderr
    s = bench.summary()
    assert s["verdict"] == "pass" and s["reason"] == "fake.sh --all --seed 7 exited 0"
    assert s["detail"]["reports"] == {f"{PROJECT}.scenario-a-7/report.json": True}
    assert s["detail"]["report_lines"] == [
        {"scenario": "a", "ok": True},
        {"unparsed": "not json"},
    ]
    assert "args: --all --seed 7" in (bench.log / "script.log").read_text()


@pytest.mark.parametrize(
    ("env", "got"),
    [
        ({}, None),
        ({"SCRIPT_INIT_ARGS": "--epoch-length 2000"}, "--epoch-length 2000"),
        ({"SCRIPT_INIT_ARGS": ""}, ""),
    ],
)
def test_script_step_does_not_pass_the_battery_init_args_on(
    bench: Bench, env: dict, got: str | None
) -> None:
    # The runner puts the battery's init_args in every step's env; a script's
    # own devnets (scenario.sh's) do not get them unless the step says so.
    step = _script_tree(bench, SCENARIO_LIKE)
    r = bench.run(step, "fake.sh", DEVNET_INIT_ARGS="--ledgerdb-snapshots 100,0", **env)
    assert r.returncode == 0, r.stdout + r.stderr
    log = (bench.log / "script.log").read_text()
    assert f"init args: {'unset' if got is None else got}\n" in log
    assert bench.summary()["detail"]["devnet_init_args"] == got


def test_script_step_fails_on_any_other_exit(bench: Bench) -> None:
    step = _script_tree(bench, SCENARIO_LIKE)
    r = bench.run(step, "fake.sh", FAKE_RC="3")
    assert r.returncode == 1 and bench.summary()["reason"] == "fake.sh  exited 3"


@pytest.mark.parametrize(
    ("script", "why"),
    [
        ("../fake.sh", "must be a file name"),
        (".hidden", "must be a file name"),
        ("missing.sh", "is not an executable script"),
        ("not-exec.sh", "is not an executable script"),
    ],
)
def test_script_step_refuses_a_script_outside_scripts(bench: Bench, script: str, why: str) -> None:
    step = _script_tree(bench, SCENARIO_LIKE)
    r = bench.run(step, script)
    assert r.returncode == 1 and why in bench.summary()["reason"]


# ---- the C2 rehearsal manifest ----------------------------------------------


def test_c2_manifest_plan() -> None:
    from vibe.tools.devnet.battery import load_manifest

    plan = load_manifest((REPO / "infra/devnet/batteries/c2.toml").read_text(), REPO)
    steps = {s["name"]: s for s in plan["steps"]}
    order = [s["name"] for s in plan["steps"]]
    destructive = [s["name"] for s in plan["steps"] if s["kind"] == "destructive"][1:]
    # vibe-relay must sync from the Haskell nodes first; it wipes and uses only "relay".
    first = plan["steps"][0]
    assert first["name"] == "vibe-follows" and first["kind"] == "destructive"
    assert first["argv"][0].endswith("battery_steps/vibe_follows.sh")
    assert first["wipe_volumes"] == ["relay"]
    # The kill and power-loss steps run last, the control before vibe.
    assert destructive == order[-3:] == ["kill-218-rerun", "power-loss-control", "power-loss-vibe"]
    assert order.index("tx-load") < order.index("scenarios-seed-7")
    assert all(s["argv"][0].endswith("battery_steps/killcycle_step.sh") for s in
               (steps[n] for n in destructive))  # fmt: skip
    kill = steps["kill-218-rerun"]
    assert kill["env"] == {"SERVICE": "vibe-relay", "SEED": "2117046936", "CYCLES": "100",
                           "MAX_UNLINKED": "0"}  # fmt: skip
    assert kill["wipe_volumes"] == ["relay"]
    for name, service, wipe in (("power-loss-control", "haskell-relay", "haskell-relay"),
                                ("power-loss-vibe", "vibe-relay", "relay")):  # fmt: skip
        env = steps[name]["env"]
        assert (env["MODE"], env["SERVICE"], env["SEED"], env["CYCLES"]) == (
            "power-loss", service, "1414", "50",
        )  # fmt: skip
        assert steps[name]["wipe_volumes"] == [wipe]
    # The power-loss services and volumes come from the chaos override.
    assert "infra/devnet/chaos/docker-compose.chaos.yml" in plan["compose_files"]
    assert plan["init_args"] == ["--ledgerdb-snapshots", "100,0"]
    assert plan["up"] == ["haskell-node-1", "haskell-node-2"] and plan["build"] == []
    assert steps["scenarios-seed-7"]["argv"][1:] == ["scenario.sh", "--all", "--seed", "7"]
    # The placeholders other lanes fill are comments, not steps.
    text = (REPO / "infra/devnet/batteries/c2.toml").read_text()
    for owner in ("the coordinator, M7.8.9", "Owner: the coordinator. The crafted header",
                  "Owner: S6"):  # fmt: skip
        assert owner in text
    assert not {"submit-to-vibe", "inject-blocks", "fork-switch-after-restart"} & set(steps)


# ---- vibe_follows.sh --------------------------------------------------------

#: FAKE_DOCKER plus: each compose call's COMPOSE_FILE to compose_files.log,
#: ``logs`` prints $STATE/logs.out, ``rm -sf SVC`` removes the service.
FAKE_DOCKER_FOLLOWS = FAKE_DOCKER.replace(
    '[ "$1" = compose ] || exit 0\n',
    '[ "$1" = compose ] || exit 0\n'
    'printf \'%s\\t%s\\n\' "$COMPOSE_FILE" "$*" >>"$STATE/compose_files.log"\n'
    'case " $* " in\n'
    '    *" logs "*) [ -e "$STATE/logs.out" ] && cat "$STATE/logs.out"; exit 0 ;;\n'
    '    *" rm -sf "*) rm -f "$STATE/up-${!#}"; exit 0 ;;\n'
    "esac\n",
)
BASE = f"{REPO}/infra/devnet/docker-compose.yml"
HASH = "ab" * 32


def _follows(bench: Bench, tips: dict, logs: str = "", *args: str, **env: str):
    _exe(bench.bin / "docker", FAKE_DOCKER_FOLLOWS)
    # magic() and probe_tip.py both read `compose run`: one document answers both.
    (bench.state / "run.out").write_text(json.dumps({"testnet_magic": 42, "tips": tips}))
    if logs:
        (bench.state / "logs.out").write_text(logs)
    return bench.run(STEPS / "vibe_follows.sh", *(args or ("20", "5")), **env)


def _compose_files(bench: Bench) -> list[tuple[str, str]]:
    f = bench.state / "compose_files.log"
    return [tuple(line.split("\t", 1)) for line in f.read_text().splitlines()]  # type: ignore[misc]


def test_vibe_follows_passes_at_a_haskell_tip_and_removes_the_relay(bench: Bench) -> None:
    tip = {"hash": HASH, "block_no": 25}
    r = _follows(bench, {"haskell-node-1": tip, "haskell-node-2": {"hash": "cd" * 32, "block_no": 26},
                         "vibe-relay": tip})  # fmt: skip
    assert r.returncode == 0, r.stderr
    s = bench.summary()
    assert s["verdict"] == "pass" and s["detail"]["tips"]["vibe-relay"]["hash"] == HASH
    assert not (bench.state / "up-vibe-relay").exists()
    assert (bench.log / "vibe-relay.log").exists()
    calls = _compose_files(bench)
    # The relay is built, started, logged and removed from the base file only.
    relay = [f for f, argv in calls if "vibe-relay" in argv.split() and " run " not in f" {argv} "]
    assert relay and set(relay) == {BASE}
    assert any(
        a.startswith("compose --profile vibe-relay build vibe-relay")
        for f, a in calls
        if f == BASE
    )
    # The tip question goes to all three nodes through the battery's own files.
    assert any("probe_tip.py" in a and "vibe-relay:3001" in a and f == bench.compose_file
               for f, a in calls)  # fmt: skip


def test_vibe_follows_fails_at_once_on_an_undecodable_block(bench: Bench) -> None:
    tip = {"hash": HASH, "block_no": 25}
    line = 'block-fetch: DeserialiseFailure 0 "expected list len"; peer dropped\n'
    r = _follows(bench, {"haskell-node-1": tip, "vibe-relay": tip}, line)
    assert r.returncode == 1
    assert "could not decode" in bench.summary()["reason"]
    assert "expected list len" in bench.summary()["reason"]
    assert not (bench.state / "up-vibe-relay").exists()


@pytest.mark.parametrize(
    "vibe",
    [
        {"error": "connect: refused"},
        {"hash": "ee" * 32, "block_no": 25},
        {"hash": HASH, "block_no": 5},
    ],
    ids=["no-tip", "other-chain", "below-min"],
)
def test_vibe_follows_fails_when_vibe_is_not_at_a_haskell_tip_in_time(
    bench: Bench, vibe: dict
) -> None:
    tip = {"hash": HASH, "block_no": 25}
    r = _follows(
        bench, {"haskell-node-1": tip, "haskell-node-2": tip, "vibe-relay": vibe}, "", "20", "3"
    )
    assert r.returncode == 1
    assert "did not reach a Haskell node's tip" in bench.summary()["reason"]
    assert not (bench.state / "up-vibe-relay").exists()


def test_vibe_follows_keep_leaves_the_relay_running_after_a_pass(bench: Bench) -> None:
    tip = {"hash": HASH, "block_no": 25}
    r = _follows(
        bench, {"haskell-node-1": tip, "vibe-relay": tip}, "", "20", "5", VIBE_FOLLOWS_KEEP="1"
    )
    assert r.returncode == 0, r.stderr
    assert bench.summary()["reason"].endswith("left running")
    assert (bench.state / "up-vibe-relay").exists()
    assert (bench.log / "vibe-relay.log").exists()
    assert not any(" rm -sf " in f" {a} " for _, a in _compose_files(bench))


def test_vibe_follows_keep_still_removes_the_relay_on_a_fail(bench: Bench) -> None:
    tip = {"hash": HASH, "block_no": 25}
    line = 'DeserialiseFailure 0 "expected list len"\n'
    r = _follows(bench, {"haskell-node-1": tip, "vibe-relay": tip}, line, VIBE_FOLLOWS_KEEP="1")
    assert r.returncode == 1
    assert not (bench.state / "up-vibe-relay").exists()


def test_vibe_follows_starts_the_relay_from_relay_compose_file(bench: Bench) -> None:
    files = "infra/devnet/docker-compose.yml:infra/devnet/docker-compose.relay-alias.yml"
    tip = {"hash": HASH, "block_no": 25}
    r = _follows(bench, {"haskell-node-1": tip, "vibe-relay": tip}, "", RELAY_COMPOSE_FILE=files)
    assert r.returncode == 0, r.stderr
    relay = {
        f
        for f, a in _compose_files(bench)
        if "vibe-relay" in a.split() and " run " not in f" {a} "
    }
    assert relay == {files}


def test_vibe_follows_refuses_a_chaos_relay(bench: Bench) -> None:
    files = f"{BASE}:{REPO}/infra/devnet/chaos/docker-compose.chaos.yml"
    r = _follows(bench, {}, "", RELAY_COMPOSE_FILE=files)
    assert r.returncode == 1 and "chaos" in bench.summary()["reason"]
    assert not any(" up -d " in f" {a} " for _, a in _compose_files(bench))


def test_vibe_follows_is_void_when_the_relay_already_runs_or_in_the_short_slot(
    bench: Bench,
) -> None:
    (bench.state / "up-vibe-relay").touch()
    r = _follows(bench, {})
    assert r.returncode == 2 and "already runs" in bench.summary()["reason"]
    (bench.state / "up-vibe-relay").unlink()
    r = _follows(bench, {}, "", "20", "5", VIBE_DEVNET_SLOT="short")
    assert r.returncode == 2 and "long slot" in bench.summary()["reason"]
    assert not any("up -d" in a for _, a in _compose_files(bench))
