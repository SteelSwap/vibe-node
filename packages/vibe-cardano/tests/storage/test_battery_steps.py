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
  power-loss mode only;
* ``tx_load.py``: payments chained on change outputs (no input spent twice,
  a resync after a reject skips what the run already spent), failures
  counted, the rate paced round robin over the targets, its summary line;
* ``tx_load.sh``: the gov-runner command, summary.json from that line
  (pass, the fail rules, void on a target that is down), and its dry run.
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
#: from STUB_OK / STUB_UNLINKED, exits STUB_RC. STUB_NO_REPORT=1 writes none.
STUB_KILLCYCLE = r"""#!/usr/bin/env bash
env | grep -E '^(KILLCYCLE_COMPOSE_FILE|SERVICE|MODE|SEED|CYCLES)=' | sort >"$STATE/killcycle.env"
rm -f "$STATE/up-$SERVICE"
if [ "$MODE" = power-loss ]; then out="$DEVNET_LOG_DIR/$PROJECT.powerloss-$SERVICE"; else out="$DEVNET_LOG_DIR/$PROJECT.killcycle"; fi
mkdir -p "$out"
if [ "${STUB_NO_REPORT:-0}" != 1 ]; then
    printf '{"ok": %s, "seed": 7, "counts": {"cycles_run": 2}, "failures": []}\n' "$STUB_OK" >"$out/report.json"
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
        f = self.state / "calls.log"
        if not f.exists():
            return []
        return [line.rstrip("\t").split("\t") for line in f.read_text().splitlines() if line]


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
    return bench.run(STEPS / "killcycle_step.sh", KILLCYCLE=str(stub), **env)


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


class FakeCli:
    """The ledger as ``query utxo`` shows it, and payments as tagged bytes."""

    def __init__(self, utxo: dict[str, int], fail_build: bool = False) -> None:
        self.ledger = dict(utxo)
        self.fail_build = fail_build
        self.built: list[tuple[str, int]] = []

    def utxo(self, _address: str) -> dict[str, int]:
        return dict(self.ledger)

    def payment(self, txin, _addr, change, amount, fee, skey) -> bytes:
        if self.fail_build:
            raise tx_load.CliError(f"transaction build-raw (1): cannot read {skey}")
        self.built.append((txin, change))
        return f"tx{len(self.built)}:{txin}".encode()


def _txid(tx: bytes) -> str:
    return tx.decode().split(":")[0]


def _chain(cli: FakeCli, node: str = "haskell-node-1") -> object:
    return tx_load.Chain(node, cli, "addr_test1", Path("/env/utxo-keys/utxo1/utxo.skey"))


def test_tx_load_chains_change_outputs_and_never_spends_twice() -> None:
    cli = FakeCli({"genesis#0": 1000 * ADA})
    chain = _chain(cli)
    rows = [tx_load.step(chain, 2 * ADA, ADA // 2, lambda _tx: {"outcome": "MsgAcceptTx"}, _txid)
            for _ in range(3)]  # fmt: skip
    assert [r["spends"] for r in rows] == ["genesis#0", "tx1#0", "tx2#0"]
    assert [c for _, c in cli.built] == [1000 * ADA - 5 * ADA // 2 * k for k in (1, 2, 3)]
    assert chain.counts == {
        "submitted": 3,
        "accepted": 3,
        "rejected": 0,
        "errors": 0,
        "starved": 0,
    }
    assert chain.resyncs == 1  # the first payment only reads the ledger


def test_tx_load_resyncs_after_a_reject_without_reusing_a_spent_input() -> None:
    cli = FakeCli({"genesis#0": 1000 * ADA, "small#1": 10 * ADA})
    chain = _chain(cli)
    answers = iter([{"outcome": "MsgAcceptTx"}, {"outcome": "MsgRejectTx", "reason_hex": "8201"},
                    {"outcome": "MsgAcceptTx"}])  # fmt: skip
    rows = [tx_load.step(chain, 2 * ADA, ADA // 2, lambda _tx: next(answers), _txid)
            for _ in range(3)]  # fmt: skip
    assert rows[1]["outcome"] == "MsgRejectTx" and rows[1]["reason_hex"] == "8201"
    # After the reject the ledger still shows genesis#0 (tx1 is in the
    # mempool, spending it) and small#1: only small#1 is free.
    assert rows[2]["spends"] == "small#1"
    assert chain.counts["rejected"] == 1 and chain.counts["accepted"] == 2
    spent = [r["spends"] for r in rows]
    assert len(spent) == len(set(spent))


def test_tx_load_counts_transport_and_build_failures_and_starvation() -> None:
    chain = _chain(FakeCli({"genesis#0": 1000 * ADA}))

    def boom(_tx: bytes) -> dict:
        raise ConnectionRefusedError("no socket")

    row = tx_load.step(chain, 2 * ADA, ADA // 2, boom, _txid)
    assert row["outcome"] == "transport_error" and "ConnectionRefusedError" in row["closed_by"]
    # Its input stays spent: the only UTxO is gone, so the chain starves.
    row = tx_load.step(chain, 2 * ADA, ADA // 2, boom, _txid)
    assert row["outcome"] == "starved"
    assert chain.counts == {
        "submitted": 1,
        "accepted": 0,
        "rejected": 0,
        "errors": 1,
        "starved": 1,
    }
    broken = _chain(FakeCli({"genesis#0": 1000 * ADA}, fail_build=True))
    row = tx_load.step(broken, 2 * ADA, ADA // 2, boom, _txid)
    assert row["outcome"] == "build_failed" and broken.counts["errors"] == 1
    assert "utxo.skey" not in row["error"] and "<skey>" in row["error"]


def test_tx_load_paces_round_robin_and_prints_its_summary(capsys: pytest.CaptureFixture) -> None:
    now = [100.0]
    chains = [_chain(FakeCli({"g1#0": 1000 * ADA}), "haskell-node-1"),
              _chain(FakeCli({"g2#0": 1000 * ADA}), "haskell-node-2")]  # fmt: skip
    args = argparse.Namespace(rate=2.0, duration=3.0, amount=2 * ADA, fee=ADA // 2)
    seen: list[str] = []

    def submit(chain: object, _tx: bytes) -> dict:
        seen.append(chain.node)
        return {"outcome": "MsgAcceptTx", "elapsed_ms": 3}

    def sleep(s: float) -> None:
        now[0] += s

    summary = tx_load.run(chains, args, submit, _txid, clock=lambda: now[0], sleep=sleep)
    assert seen == ["haskell-node-1", "haskell-node-2"] * 3  # 2/s for 3 s
    assert now[0] == pytest.approx(102.5)  # the last one is due at t0 + 5/2
    assert summary["submitted"] == summary["accepted"] == 6
    assert summary["per_node"]["haskell-node-2"]["accepted"] == 3
    out = capsys.readouterr().out.splitlines()
    assert sum(line.startswith("TXLOAD {") for line in out) == 6
    assert json.loads(out[-1].removeprefix("TXLOAD-SUMMARY "))["accepted"] == 6


def _tx_load_output(accepted: int, rejected: int = 0, errors: int = 0) -> str:
    total = {"submitted": accepted + rejected, "accepted": accepted, "rejected": rejected,
             "errors": errors, "starved": 0}  # fmt: skip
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
    destructive = [s["name"] for s in plan["steps"] if s["kind"] == "destructive"]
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
    assert plan["init_args"] == ["--ledger-snapshots", "100,0"]
    assert plan["up"] == ["haskell-node-1", "haskell-node-2"] and plan["build"] == []
    assert steps["scenarios-seed-7"]["argv"][1:] == ["scenario.sh", "--all", "--seed", "7"]
    # The placeholders other lanes fill are comments, not steps.
    text = (REPO / "infra/devnet/batteries/c2.toml").read_text()
    for owner in ("the coordinator, M7.8.9", "Owner: the coordinator. The crafted header",
                  "Owner: S6"):  # fmt: skip
        assert owner in text
    assert not {"submit-to-vibe", "inject-blocks", "fork-switch-after-restart"} & set(steps)
