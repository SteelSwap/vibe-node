"""The devnet KES knobs of ``infra/devnet/scripts/init_env.py`` (M7.3.10, CPH-14/FORGE-5 prep).

``--slots-per-kes-period`` and ``--max-kes-evolutions`` set the Shelley genesis
``slotsPerKESPeriod``/``maxKESEvolutions`` (the ``ShelleyGenesis`` fields read by
``instance FromJSON ShelleyGenesis``, cardano-ledger
eras/shelley/impl/src/Cardano/Ledger/Shelley/Genesis.hs:494-505), the
configuration's ``ShelleyGenesisHash`` follows the patched bytes, and
``/env/devnet.json`` carries both values under the battery runner's
``requires`` key names. The guards are the Haskell node's own:
``validateGenesis``'s ``checkKesEvolutions`` (Genesis.hs:718-756, the 64 periods
of ``Sum6KES``) and ``doValidateKESSignature``'s refusal of a zero period
length (ouroboros-consensus-protocol Ouroboros/Consensus/Protocol/Praos.hs:626-662).

``cardano-testnet create-env`` is replaced by a stand-in that lays down the
11.2.4 devnet's genesis and configuration (the ``devnet-conway`` fixture, with
the Dijkstra test fork the real tool sets put back), so this runs anywhere.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[4]
INIT_ENV = ROOT / "infra/devnet/scripts/init_env.py"
FIXTURE_ENV = ROOT / "tests/conformance/vectors/ledger/devnet-conway/env"

#: The battery runner's ``requires`` keys for the two knobs (branch
#: off-plan-devnet-battery, vibe.tools.devnet.battery.ENV_KEYS) and the genesis
#: fields it reads them from.
GUARD_KEYS = {
    "slots_per_kes_period": "slotsPerKESPeriod",
    "max_kes_evolutions": "maxKESEvolutions",
}


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("devnet_init_env", INIT_ENV)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def init_env(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """init_env with create-env replaced by the fixture stand-in."""
    module = _load()

    def fake_create_env(out: Path, args: object) -> None:
        out.mkdir(parents=True)
        for name in ("shelley-genesis.json", "byron-genesis.json", "alonzo-genesis.json"):
            shutil.copy(FIXTURE_ENV / name, out / name)
        (out / "conway-genesis.json").write_text("{}\n")
        (out / "dijkstra-genesis.json").write_text("{}\n")
        cfg = json.loads((FIXTURE_ENV / "configuration.yaml").read_text())
        testing = cfg["Configuration"]["Testing"]
        testing["ExperimentalHardForksEnabled"] = True
        testing["TestDijkstraHardForkAtEpoch"] = 0
        (out / "configuration.yaml").write_text(json.dumps(cfg, indent=4) + "\n")
        for i in module.SERVICES:
            node = out / "node-data" / f"node{i}"
            node.mkdir(parents=True)
            topo = {"localRoots": [{"accessPoints": [], "hotValency": 0, "warmValency": 0}]}
            (node / "topology.json").write_text(json.dumps(topo) + "\n")

    monkeypatch.setattr(module, "create_env", fake_create_env)
    return module


def _genesis(out: Path) -> dict:
    return json.loads((out / "shelley-genesis.json").read_text())


def _env_mismatch(requires: dict, devnet: dict) -> list[str]:
    """The guard's comparison: each wanted value against /env (numbers as numbers)."""
    return [
        k
        for k, want in requires.items()
        if devnet.get(k) is None or float(devnet[k]) != float(want)
    ]


@pytest.mark.parametrize("profile", ["conway", "conway-experimental", "testnet-default"])
def test_knobs_land_in_the_genesis_and_its_hash(
    init_env: ModuleType, tmp_path: Path, profile: str
) -> None:
    argv = ["--profile", profile, "--out", str(tmp_path)]
    assert init_env.main([*argv, "--slots-per-kes-period", "20", "--max-kes-evolutions", "4"]) == 0

    sg = _genesis(tmp_path)
    assert sg["slotsPerKESPeriod"] == 20
    assert sg["maxKESEvolutions"] == 4
    # Every other genesis field is the one create-env wrote (profiles aside).
    fixture = json.loads((FIXTURE_ENV / "shelley-genesis.json").read_text())
    rest = {
        k for k in fixture if k not in ("slotsPerKESPeriod", "maxKESEvolutions", "protocolParams")
    }
    assert {k: sg[k] for k in rest} == {k: fixture[k] for k in rest}

    cfg = json.loads((tmp_path / "configuration.yaml").read_text())
    digest = hashlib.blake2b(
        (tmp_path / "shelley-genesis.json").read_bytes(), digest_size=32
    ).hexdigest()
    assert cfg["Configuration"]["Protocol"]["ShelleyGenesisHash"] == digest


def test_devnet_json_carries_the_knobs_for_the_require_env_guard(
    init_env: ModuleType, tmp_path: Path
) -> None:
    argv = ["--out", str(tmp_path), "--slots-per-kes-period", "20", "--max-kes-evolutions", "4"]
    assert init_env.main(argv) == 0
    devnet = json.loads((tmp_path / "devnet.json").read_text())
    sg = _genesis(tmp_path)

    for key, field in GUARD_KEYS.items():
        assert devnet[key] == sg[field]
    assert _env_mismatch({"slots_per_kes_period": 20, "max_kes_evolutions": 4}, devnet) == []
    assert _env_mismatch({"slots_per_kes_period": 129600, "max_kes_evolutions": 62}, devnet) == [
        "slots_per_kes_period",
        "max_kes_evolutions",
    ]


def test_without_knobs_the_genesis_keeps_the_create_env_values(
    init_env: ModuleType, tmp_path: Path
) -> None:
    """No knob: create-env's 129600/60 stay, the profile's bytes are untouched."""
    assert init_env.main(["--out", str(tmp_path)]) == 0
    sg = _genesis(tmp_path)
    assert (sg["slotsPerKESPeriod"], sg["maxKESEvolutions"]) == (129600, 60)
    devnet = json.loads((tmp_path / "devnet.json").read_text())
    assert (devnet["slots_per_kes_period"], devnet["max_kes_evolutions"]) == (129600, 60)

    before = {
        n: (tmp_path / n).read_bytes() for n in ("shelley-genesis.json", "configuration.yaml")
    }
    init_env.apply_kes_knobs(tmp_path, None, None)
    assert {n: (tmp_path / n).read_bytes() for n in before} == before


def test_one_knob_leaves_the_other(init_env: ModuleType, tmp_path: Path) -> None:
    assert init_env.main(["--out", str(tmp_path), "--max-kes-evolutions", "64"]) == 0
    sg = _genesis(tmp_path)
    assert (sg["slotsPerKESPeriod"], sg["maxKESEvolutions"]) == (129600, 64)


@pytest.mark.parametrize(
    ("flag", "value", "message"),
    [
        # checkKesEvolutions / describeValidationErr (Genesis.hs:696-703, 752-756).
        (
            "--max-kes-evolutions",
            "65",
            "You requested 65 but the algorithm supports a maximum of 64",
        ),
        ("--max-kes-evolutions", "-1", "maxKESEvolutions is a Word64"),
        # doValidateKESSignature's kesPeriod (Praos.hs:626-662).
        ("--slots-per-kes-period", "0", "slots per KES period was set to zero"),
        ("--slots-per-kes-period", str(2**64), "slotsPerKESPeriod is a Word64"),
    ],
)
def test_values_the_haskell_node_refuses_are_refused_before_create_env(
    init_env: ModuleType,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    flag: str,
    value: str,
    message: str,
) -> None:
    with pytest.raises(SystemExit) as exc:
        init_env.main(["--out", str(tmp_path), flag, value])
    assert exc.value.code == 2
    assert message in capsys.readouterr().err
    assert not (tmp_path / "generated").exists()
    assert not (tmp_path / "devnet.json").exists()


# ---- block_chain.py passes the knobs and f through (M7.3.9d, VNODE-683) ----

BLOCK_CHAIN = ROOT / "infra/devnet/scripts/block_chain.py"


class _Stop(Exception):
    pass


@pytest.mark.parametrize(
    ("extra", "knobs"),
    [
        ([], []),
        (
            ["--slots-per-kes-period", "20", "--max-kes-evolutions", "4"],
            ["--slots-per-kes-period", "20", "--max-kes-evolutions", "4"],
        ),
        (["--max-kes-evolutions", "4"], ["--max-kes-evolutions", "4"]),
        (
            ["--active-slots-coeff", "0.5", "--slots-per-kes-period", "20"],
            ["--slots-per-kes-period", "20", "--active-slots-coeff", "0.5"],
        ),
    ],
    ids=["none", "both", "one", "f"],
)
def test_block_chain_passes_the_kes_knobs_to_init_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, extra: list[str], knobs: list[str]
) -> None:
    """The live KES-end chain (``--slots 80``, the knobs 20/4 and f 0.5) gets its
    genesis from init_env.py with them; without them the call is the one before.
    """
    spec = importlib.util.spec_from_file_location("devnet_block_chain", BLOCK_CHAIN)
    assert spec and spec.loader
    bc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bc)
    calls: list[tuple[str, ...]] = []

    def fake_run(*argv: str) -> str:
        calls.append(argv)
        raise _Stop

    monkeypatch.setattr(bc, "run", fake_run)
    with pytest.raises(_Stop):
        bc.main(["--out", str(tmp_path), "--no-snapshots", "--slots", "80", *extra])
    env = str(tmp_path / "env")
    assert calls == [("python3", bc.INIT_ENV, "--profile", "conway", "--out", env, *knobs)]


@pytest.mark.parametrize(
    "knob",
    [
        ["--slots-per-kes-period", "20"],
        ["--max-kes-evolutions", "4"],
        ["--active-slots-coeff", "0.5"],
    ],
    ids=["period", "evolutions", "f"],
)
def test_block_chain_fresh_mode_refuses_the_kes_knobs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    knob: list[str],
) -> None:
    """The knobs are the one-chain mode's (M7.3.9d); the fresh-chain mode
    (M7.0.16b) re-stamps and re-hashes a genesis it has not been tested with
    them on, so it refuses them at the command line, before anything runs.
    """
    spec = importlib.util.spec_from_file_location("devnet_block_chain", BLOCK_CHAIN)
    assert spec and spec.loader
    bc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bc)

    def fake_run(*argv: str) -> str:
        raise AssertionError(f"ran {argv}")

    monkeypatch.setattr(bc, "run", fake_run)
    with pytest.raises(SystemExit) as exc:
        bc.main(["--out", str(tmp_path), "--system-start-ago", "60", *knob])
    assert exc.value.code == 2
    assert "apply to the one-chain mode only" in capsys.readouterr().err
