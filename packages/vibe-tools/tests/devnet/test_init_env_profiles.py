"""The ``conway-k10`` devnet profile (M7.0.6d profile P2, VNODE-809) and its guards.

``conway-k10`` is the ``conway`` patch set on an environment made with k = 10
and f = 0.1 (500-slot epochs of 0.1 s): create-env gets the genesis options
(``pGenesisOptions``, cardano-testnet Parsers/Cardano.hs:319-350; defaults
Testnet/Start/Types.hs:303-309), and k goes into both genesis files with both
hashes recomputed (consensus takes k from the Byron genesis and asserts it
equals the Shelley one, ouroboros-consensus-cardano
Ouroboros/Consensus/Cardano/Node.hs:790-791; ``ByronGenesisHash`` is over the
canonical JSON rendering, cardano-ledger Cardano/Chain/Genesis/Data.hs:165-181).
The ``conway`` profile must stay byte for byte what the committed vectors
hold, and every script or battery built for k = 5, f = 0.05 must refuse the
new profile instead of running on it.

``cardano-testnet create-env`` is replaced by a stand-in that lays down the
11.2.4 devnet's files (the ``devnet-conway`` vectors, with the Dijkstra test
fork the real tool sets put back) and applies the genesis options it is given.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import shutil
import subprocess
from pathlib import Path
from types import ModuleType

import pytest

from vibe.tools.devnet.battery import env_mismatch, load_manifest

ROOT = Path(__file__).resolve().parents[4]
SCRIPTS = ROOT / "infra/devnet/scripts"
FIXTURE_ENV = ROOT / "tests/conformance/vectors/ledger/devnet-conway/env"
GENESIS_FILES = (
    "shelley-genesis.json",
    "byron-genesis.json",
    "alonzo-genesis.json",
    "conway-genesis.json",
)
P2 = "conway-k10"
#: create-env's genesis option flags, by ``init_env.py`` argparse dest.
CREATE_ENV_FLAGS = {
    "epoch_length": ("--epoch-length", "epochLength"),
    "slot_length": ("--slot-length", "slotLength"),
    "active_slots_coeff": ("--active-slots-coeff", "activeSlotsCoeff"),
}


def _load(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def init_env(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """init_env with create-env replaced by a stand-in that honours the genesis options."""
    module = _load(SCRIPTS / "init_env.py", "devnet_init_env_profiles")

    def fake_create_env(out: Path, args: argparse.Namespace) -> None:
        out.mkdir(parents=True)
        for name in GENESIS_FILES:
            shutil.copy(FIXTURE_ENV / name, out / name)
        given = {
            field: getattr(args, dest)
            for dest, (_flag, field) in CREATE_ENV_FLAGS.items()
            if getattr(args, dest) is not None
        }
        if given:
            sg = json.loads((out / "shelley-genesis.json").read_text())
            sg.update(given)
            (out / "shelley-genesis.json").write_text(json.dumps(sg, indent=4) + "\n")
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


def _env(init_env: ModuleType, out: Path, *argv: str) -> Path:
    assert init_env.main(["--out", str(out), *argv]) == 0
    return out


def _json(path: Path) -> dict:
    return json.loads(path.read_text())


def _protocol(out: Path) -> dict:
    return _json(out / "configuration.yaml")["Configuration"]["Protocol"]


# ---- the create-env command ---------------------------------------------------


def _create_env_cmd(monkeypatch: pytest.MonkeyPatch, *argv: str) -> list[str]:
    """The ``cardano-testnet create-env`` argv the real ``create_env`` runs."""
    module = _load(SCRIPTS / "init_env.py", "devnet_init_env_cmd")
    seen: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **_kw: seen.append(cmd))
    parser_args = argparse.Namespace(
        testnet_magic=42, epoch_length=None, slot_length=None, active_slots_coeff=None,
        num_dreps=None, profile="conway", security_param=None,
    )  # fmt: skip
    for flag, value in zip(argv[::2], argv[1::2], strict=True):
        setattr(parser_args, flag.lstrip("-").replace("-", "_"), value)
    assert module.apply_profile_params(parser_args) is None
    module.create_env(Path("/env/generated"), parser_args)
    (cmd,) = seen
    return cmd


def test_conway_create_env_command_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    """The conway profile passes no genesis option: create-env's defaults, as before the new profile."""
    assert _create_env_cmd(monkeypatch, "--profile", "conway") == [
        "cardano-testnet", "create-env", "--num-pool-nodes", "3",
        "--testnet-magic", "42", "--output", "/env/generated",
    ]  # fmt: skip


def test_p2_create_env_command_fixes_the_genesis_options(monkeypatch: pytest.MonkeyPatch) -> None:
    cmd = _create_env_cmd(monkeypatch, "--profile", P2)
    assert cmd[-6:] == ["--epoch-length", "500", "--slot-length", "0.1",
                        "--active-slots-coeff", "0.1"]  # fmt: skip


# ---- the generated environment ------------------------------------------------


def test_p2_genesis_values(init_env: ModuleType, tmp_path: Path) -> None:
    out = _env(init_env, tmp_path, "--profile", P2)
    sg = _json(out / "shelley-genesis.json")
    bg = _json(out / "byron-genesis.json")
    assert sg["securityParam"] == 10 and bg["protocolConsts"]["k"] == 10
    assert sg["activeSlotsCoeff"] == 0.1
    assert sg["epochLength"] == 500 and sg["slotLength"] == 0.1
    # 3k/f (the forecast horizon) and 4k/f stay the conway profile's 300 and 400.
    k, f = sg["securityParam"], sg["activeSlotsCoeff"]
    assert round(3 * k / f) == 300 and round(4 * k / f) == 400
    # The conway patches: Conway ledger, no Dijkstra, header PV 11.6.
    assert sg["protocolParams"]["protocolVersion"] == {"major": 10, "minor": 0}
    testing = _json(out / "configuration.yaml")["Configuration"]["Testing"]
    assert testing["ExperimentalHardForksEnabled"] is False
    assert "TestDijkstraHardForkAtEpoch" not in testing
    assert "DijkstraGenesisFile" not in testing
    assert not (out / "dijkstra-genesis.json").exists()
    meta = _json(out / "devnet.json")
    assert meta["profile"] == P2
    assert meta["security_param"] == meta["byron_security_param"] == 10
    assert meta["active_slots_coeff"] == 0.1 and meta["epoch_length"] == 500
    assert meta["expected_header_protocol_version"] == [11, 6]


def test_p2_hashes_are_recomputed_and_self_consistent(
    init_env: ModuleType, tmp_path: Path
) -> None:
    p2 = _env(init_env, tmp_path / "p2", "--profile", P2)
    conway = _env(init_env, tmp_path / "conway", "--profile", "conway")
    proto, conway_proto = _protocol(p2), _protocol(conway)
    sg_bytes = (p2 / "shelley-genesis.json").read_bytes()
    assert proto["ShelleyGenesisHash"] == hashlib.blake2b(sg_bytes, digest_size=32).hexdigest()
    assert proto["ByronGenesisHash"] == init_env.byron_genesis_hash(p2 / "byron-genesis.json")
    assert proto["ShelleyGenesisHash"] != conway_proto["ShelleyGenesisHash"]
    assert proto["ByronGenesisHash"] != conway_proto["ByronGenesisHash"]
    # Nothing but k moved in the Byron genesis; the other hashes are conway's.
    bg = _json(p2 / "byron-genesis.json")
    bg["protocolConsts"]["k"] = 5
    assert bg == _json(FIXTURE_ENV / "byron-genesis.json")
    for key in ("AlonzoGenesisHash", "ConwayGenesisHash"):
        assert proto[key] == conway_proto[key]


def test_p2_is_the_measured_candidate(init_env: ModuleType, tmp_path: Path) -> None:
    """The named profile gives what the stall soaks ran as conway plus two knobs."""
    p2 = _env(init_env, tmp_path / "p2", "--profile", P2)
    knobs = _env(
        init_env, tmp_path / "knobs", "--profile", "conway",
        "--security-param", "10", "--active-slots-coeff", "0.1",
    )  # fmt: skip
    for name in (*GENESIS_FILES, "configuration.yaml"):
        assert (p2 / name).read_bytes() == (knobs / name).read_bytes(), name
    p2_meta, knobs_meta = _json(p2 / "devnet.json"), _json(knobs / "devnet.json")
    assert p2_meta.pop("profile") == P2 and knobs_meta.pop("profile") == "conway"
    assert p2_meta == knobs_meta


def test_conway_is_unchanged(init_env: ModuleType, tmp_path: Path) -> None:
    """The conway profile is the committed vectors' environment, byte for byte (k = 5, f = 0.05)."""
    out = _env(init_env, tmp_path, "--profile", "conway")
    for name in (*GENESIS_FILES, "configuration.yaml"):
        assert (out / name).read_bytes() == (FIXTURE_ENV / name).read_bytes(), name
    meta = _json(out / "devnet.json")
    assert (meta["security_param"], meta["active_slots_coeff"]) == (5, 0.05)
    assert meta["expected_header_protocol_version"] == [11, 6]


@pytest.mark.parametrize(
    "argv",
    [
        ["--security-param", "5"],
        ["--active-slots-coeff", "0.05"],
        ["--epoch-length", "1000"],
        ["--slot-length", "0.2"],
    ],
)
def test_p2_refuses_a_changed_value(
    init_env: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        init_env.main(["--out", str(tmp_path), "--profile", P2, *argv])
    assert exc.value.code == 2
    assert f"--profile {P2} fixes {argv[0]}" in capsys.readouterr().err
    assert not (tmp_path / "devnet.json").exists()


def test_p2_accepts_its_own_values_repeated(init_env: ModuleType, tmp_path: Path) -> None:
    out = _env(
        init_env, tmp_path, "--profile", P2, "--security-param", "10",
        "--active-slots-coeff", "0.1", "--epoch-length", "500", "--slot-length", "0.1",
    )  # fmt: skip
    assert _json(out / "devnet.json")["security_param"] == 10


# ---- the guards: k5/f0.05 scripts and batteries refuse P2 ---------------------


@pytest.fixture
def envs(init_env: ModuleType, tmp_path: Path) -> dict[str, Path]:
    return {
        "conway": _env(init_env, tmp_path / "conway", "--profile", "conway"),
        P2: _env(init_env, tmp_path / "p2", "--profile", P2),
        "conway-k10-knob": _env(
            init_env, tmp_path / "knob", "--profile", "conway", "--security-param", "10"
        ),
    }


def test_require_env(init_env: ModuleType, envs: dict[str, Path]) -> None:
    want = {"profile": "conway", "security_param": 5, "active_slots_coeff": 0.05}
    init_env.require_env(envs["conway"], want, "t")
    with pytest.raises(SystemExit) as exc:
        init_env.require_env(envs[P2], want, "t")
    msg = str(exc.value)
    assert msg.startswith("t: refused, built for")
    assert "profile wants conway, the environment has conway-k10" in msg
    assert "security_param wants 5, the environment has 10" in msg
    assert "active_slots_coeff wants 0.05, the environment has 0.1" in msg
    with pytest.raises(SystemExit, match="nope wants 1, the environment has none"):
        init_env.require_env(envs["conway"], {"nope": 1}, "t")


@pytest.mark.parametrize("script", ["fork_chains", "genesis_staking_chain", "tx_block_chain"])
def test_fixture_scripts_refuse_anything_but_conway(envs: dict[str, Path], script: str) -> None:
    module = _load(SCRIPTS / f"{script}.py", f"devnet_{script}")
    assert module.CONWAY_ENV["security_param"] == 5
    assert module.CONWAY_ENV["active_slots_coeff"] == 0.05
    if script == "tx_block_chain":
        assert module.K == module.CONWAY_ENV["security_param"]
    module.require_conway_env(envs["conway"])
    for other in (P2, "conway-k10-knob"):
        with pytest.raises(SystemExit, match=f"{script}: refused"):
            module.require_conway_env(envs[other])


@pytest.mark.parametrize("battery", ["smoke", "n1", "m789-submit"])
def test_k5_batteries_void_every_step_on_p2(envs: dict[str, Path], battery: str) -> None:
    plan = load_manifest((ROOT / f"infra/devnet/batteries/{battery}.toml").read_text(), ROOT)

    def mismatches(env: Path) -> list[str | None]:
        devnet, shelley = _json(env / "devnet.json"), _json(env / "shelley-genesis.json")
        return [env_mismatch(s["requires"], devnet, shelley) for s in plan["steps"]]

    assert all(s["requires"]["security_param"] == 5 for s in plan["steps"])
    on_p2 = mismatches(envs[P2])
    assert all(m and "security_param wants 5, /env has 10" in m for m in on_p2), on_p2
    assert all("profile wants conway, /env has conway-k10" in m for m in on_p2 if m)
    # conway with only the k knob still is refused, by k alone.
    assert all(m and "security_param wants 5" in m for m in mismatches(envs["conway-k10-knob"]))
    # On conway the battery runs: only a step's own extra requirement (smoke's
    # deliberate f = 1 step) can void it.
    on_conway = [m for m in mismatches(envs["conway"]) if m]
    assert on_conway == (["env mismatch: f wants 1, /env has 0.05"] if battery == "smoke" else [])


def test_chaindb_capture_refuses_p2(tmp_path: Path) -> None:
    env = {
        "PATH": "/usr/bin:/bin",
        "PROJECT": "p",
        "PROFILE": P2,
        "DEVNET_LOG_DIR": str(tmp_path),
        "HASKELL_IMAGE": "img",
    }
    r = subprocess.run(
        ["bash", str(SCRIPTS / "chaindb_capture.sh")],
        env=env, capture_output=True, text=True, check=False, cwd=tmp_path,
    )  # fmt: skip
    assert r.returncode == 2
    assert f"needs --profile conway (k = 5, f = 0.05), not {P2}" in r.stderr
    assert list(tmp_path.iterdir()) == []  # refused before anything ran
