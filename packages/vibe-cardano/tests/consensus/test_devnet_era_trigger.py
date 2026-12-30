"""The devnet's era-trigger knob (``infra/devnet/scripts/init_env.py --era-trigger``).

M7.3.12 (AtEpoch half, CPH-5/BHFC-4), M7.3.15 (BHFC-9), M7.8.13: a devnet that
starts in an earlier era and forks into each later one at a given epoch, via
the ``TestXHardForkAtEpoch`` keys cardano-node 11.2.4 reads
(``hardforkConfig``, Configuration/CardanoConfigAdapter.hs:421-438).

The environment is built from the frozen ``devnet-conway`` genesis files, put
back into the shape ``cardano-testnet create-env`` writes (Dijkstra from epoch
0, protocol version 12.0), then run through ``init_env.main`` with
``create_env`` replaced by that copy. The generated configuration is read back
with vibe's own configuration reader, which checks every genesis hash, so the
recomputed Shelley genesis hash and the triggers are what a node would see.
No Docker.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import sys
from pathlib import Path

import pytest

from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config
from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    CardanoTriggerHardForkAtEpoch,
    TriggerHardForkAtEpoch,
    read_cardano_protocol_params,
)
from vibe.cardano.ledger.core.base_types import ProtVer
from vibe.cardano.node.cardano_config import build_node_configuration

ROOT = Path(__file__).resolve().parents[4]
INIT_ENV = ROOT / "infra/devnet/scripts/init_env.py"
FROZEN_ENV = ROOT / "tests/conformance/vectors/ledger/devnet-conway/env"


def _load_init_env():
    spec = importlib.util.spec_from_file_location("_devnet_init_env", INIT_ENV)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(spec.name, mod)
    spec.loader.exec_module(mod)
    return mod


ie = _load_init_env()


def _testnet_output(out: Path) -> None:
    """What ``cardano-testnet create-env`` writes, rebuilt from the frozen env."""
    out.mkdir(parents=True)
    for f in FROZEN_ENV.iterdir():
        shutil.copy(f, out / f.name)
    (out / "dijkstra-genesis.json").write_text("{}\n")
    sg_path = out / "shelley-genesis.json"
    sg = json.loads(sg_path.read_text())
    sg["protocolParams"]["protocolVersion"] = {"major": 12, "minor": 0}
    sg_path.write_text(json.dumps(sg, indent=4) + "\n")
    cfg_path = out / "configuration.yaml"
    cfg = json.loads(cfg_path.read_text())
    cfg["Configuration"]["Protocol"]["ShelleyGenesisHash"] = ie.blake2b_256(sg_path)
    cfg["Configuration"]["Testing"].update(
        {
            "ExperimentalHardForksEnabled": True,
            "TestDijkstraHardForkAtEpoch": 0,
            "DijkstraGenesisFile": "dijkstra-genesis.json",
            "DijkstraGenesisHash": ie.blake2b_256(out / "dijkstra-genesis.json"),
        }
    )
    cfg_path.write_text(json.dumps(cfg, indent=4) + "\n")
    for i in ie.SERVICES:
        node = out / "node-data" / f"node{i}"
        node.mkdir(parents=True)
        topo = {"localRoots": [{"accessPoints": [], "advertise": False, "valency": 1}]}
        (node / "topology.json").write_text(json.dumps(topo))


@pytest.fixture
def generate(tmp_path, monkeypatch):
    """Run ``init_env.main`` on the rebuilt create-env output; return the env dir."""
    monkeypatch.setattr(ie, "create_env", lambda out, _args: _testnet_output(out))

    def run(*argv: str) -> Path:
        out = tmp_path / "env"
        out.mkdir()
        assert ie.main(["--out", str(out), *argv]) == 0
        return out

    return run


def _testing(env: Path) -> dict:
    return json.loads((env / "configuration.yaml").read_text())["Configuration"]["Testing"]


def _npc(env: Path):
    return build_node_configuration(
        ["run", "--config", str(env / "configuration.yaml")]
    ).protocol_config


# -- the schedule ------------------------------------------------------------


def test_schedule_default_is_conway_from_epoch_zero() -> None:
    assert ie.era_schedule([]) == dict.fromkeys(ie.ERAS, 0)
    assert ie.start_era(ie.era_schedule([])) == "conway"


def test_schedule_single_babbage_to_conway_trigger() -> None:
    schedule = ie.era_schedule([("conway", 2)])
    assert schedule == {**dict.fromkeys(ie.ERAS, 0), "conway": 2}
    assert ie.start_era(schedule) == "babbage"


def test_schedule_several_triggers() -> None:
    triggers = [("mary", 1), ("alonzo", 2), ("babbage", 3), ("conway", 4)]
    schedule = ie.era_schedule(triggers)
    assert schedule == {
        "shelley": 0,
        "allegra": 0,
        "mary": 1,
        "alonzo": 2,
        "babbage": 3,
        "conway": 4,
    }
    assert ie.start_era(schedule) == "allegra"
    # Naming an epoch-0 era explicitly changes nothing.
    assert ie.era_schedule([("allegra", 0), *triggers]) == schedule


@pytest.mark.parametrize(
    ("triggers", "reason"),
    [
        (
            [
                ("shelley", 1),
                ("allegra", 2),
                ("mary", 3),
                ("alonzo", 4),
                ("babbage", 5),
                ("conway", 6),
            ],
            "Byron",
        ),
        ([("babbage", 2)], "missing: conway"),
        ([("alonzo", 1), ("conway", 3)], "missing: babbage"),
        ([("babbage", 3), ("conway", 2)], "forks before babbage"),
        ([("babbage", 2), ("conway", 2)], "empty era"),
        ([("conway", 2), ("conway", 3)], "given twice"),
    ],
)
def test_schedule_refusals(triggers, reason) -> None:
    with pytest.raises(ValueError, match=reason):
        ie.era_schedule(triggers)


@pytest.mark.parametrize("text", ["conway", "dijkstra=1", "byron=0", "conway=x", "conway=-1"])
def test_parse_refusals(text) -> None:
    import argparse

    with pytest.raises(argparse.ArgumentTypeError):
        ie.parse_era_trigger(text)


def test_parse() -> None:
    assert ie.parse_era_trigger("Conway=2") == ("conway", 2)


def test_testnet_default_refuses_the_knob(generate) -> None:
    with pytest.raises(SystemExit):
        generate("--profile", "testnet-default", "--era-trigger", "conway=2")


# -- the generated configuration and genesis ---------------------------------


def test_babbage_start_config_and_genesis(generate) -> None:
    env = generate("--profile", "conway", "--era-trigger", "conway=2")
    testing = _testing(env)
    assert testing == {
        "ExperimentalHardForksEnabled": False,
        "TestShelleyHardForkAtEpoch": 0,
        "TestAllegraHardForkAtEpoch": 0,
        "TestMaryHardForkAtEpoch": 0,
        "TestAlonzoHardForkAtEpoch": 0,
        "TestBabbageHardForkAtEpoch": 0,
        "TestConwayHardForkAtEpoch": 2,
    }
    assert not (env / "dijkstra-genesis.json").exists()

    sg = json.loads((env / "shelley-genesis.json").read_text())
    # The PV rule: 10.0 whatever the starting era (eraToProtocolVersion's Conway value).
    assert sg["protocolParams"]["protocolVersion"] == {"major": 10, "minor": 0}
    assert sg["networkId"] == "Testnet"  # Conway's HeaderProtVerTooHigh check is Mainnet-only
    cfg = json.loads((env / "configuration.yaml").read_text())
    digest = hashlib.blake2b(
        (env / "shelley-genesis.json").read_bytes(), digest_size=32
    ).hexdigest()
    assert cfg["Configuration"]["Protocol"]["ShelleyGenesisHash"] == digest

    meta = json.loads((env / "devnet.json").read_text())
    assert meta["start_era"] == "babbage"
    assert meta["era_triggers"]["conway"] == 2 and meta["era_triggers"]["babbage"] == 0
    assert meta["era_fork_slots"] == {"conway": 2 * sg["epochLength"]}
    assert meta["genesis_protocol_version"] == {"major": 10, "minor": 0}
    assert meta["expected_header_protocol_version"] == [11, 6]


def test_vibe_reads_the_triggers(generate) -> None:
    """The triggers as vibe reads them, genesis hashes checked.

    They are the epoch triggers ``mkSomeConsensusProtocolCardano`` builds, and
    the HFC partial configs carry them out of each era (``toTriggerHardFork``).
    """
    env = generate("--profile", "conway", "--era-trigger", "conway=2")
    params = read_cardano_protocol_params(_npc(env))
    t = params.cardano_hard_fork_triggers
    assert [getattr(t, e) for e in ie.ERAS] == [CardanoTriggerHardForkAtEpoch(0)] * 5 + [
        CardanoTriggerHardForkAtEpoch(2)
    ]
    assert params.cardano_protocol_version == ProtVer(11, 6)
    per_era = cardano_ledger_config(params).per_era
    # per_era[5] is Babbage: its trigger out is the trigger into Conway.
    assert per_era[4].shelley_trigger_hard_fork == TriggerHardForkAtEpoch(0)
    assert per_era[5].shelley_trigger_hard_fork == TriggerHardForkAtEpoch(2)


def test_pre_babbage_staging(generate) -> None:
    env = generate(
        "--era-trigger", "mary=1", "--era-trigger", "alonzo=2",
        "--era-trigger", "babbage=3", "--era-trigger", "conway=4",
    )  # fmt: skip
    testing = _testing(env)
    assert [testing[ie.trigger_key(e)] for e in ie.ERAS] == [0, 0, 1, 2, 3, 4]
    meta = json.loads((env / "devnet.json").read_text())
    assert meta["start_era"] == "allegra"
    n = meta["epoch_length"]
    assert meta["era_fork_slots"] == {
        "mary": n,
        "alonzo": 2 * n,
        "babbage": 3 * n,
        "conway": 4 * n,
    }
    t = read_cardano_protocol_params(_npc(env)).cardano_hard_fork_triggers
    assert t.mary == CardanoTriggerHardForkAtEpoch(
        1
    ) and t.conway == CardanoTriggerHardForkAtEpoch(4)


def test_experimental_profile_keeps_dijkstra_genesis_and_drops_its_trigger(generate) -> None:
    env = generate("--profile", "conway-experimental", "--era-trigger", "conway=2")
    testing = _testing(env)
    assert testing["ExperimentalHardForksEnabled"] is True
    assert "TestDijkstraHardForkAtEpoch" not in testing
    assert testing["DijkstraGenesisFile"] == "dijkstra-genesis.json"
    assert testing["TestConwayHardForkAtEpoch"] == 2
    meta = json.loads((env / "devnet.json").read_text())
    assert meta["expected_header_protocol_version"] == [12, 0]


def test_default_run_is_unchanged(generate) -> None:
    """No ``--era-trigger``: the Conway-from-epoch-0 configuration of before."""
    env = generate()
    assert (
        _testing(env)
        == json.loads((FROZEN_ENV / "configuration.yaml").read_text())["Configuration"]["Testing"]
    )
    assert json.loads((env / "devnet.json").read_text())["start_era"] == "conway"
