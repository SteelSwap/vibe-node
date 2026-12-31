"""The frozen M7.0.16b runs re-judge to their committed results (VNODE-802).

Each directory under ``infra/devnet/results/m7.0.16b/`` is one scenario run
against a Haskell 11.2.4 victim on the devnet host: the forged chains'
``chains.json`` and genesis files, the run's ``run.json``, the injector peers'
event logs, and the victim's trace log (gzipped). These tests read the
committed files, not a fresh run: every scenario file has a frozen run, the run
re-judges with the judge at this commit to exactly the committed
``result.json``, and that result is Haskell's expected answer (``pass``: every
peer dropped, or kept, as the scenario expects, the expected tip selected).
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import shutil
from pathlib import Path

import pytest

from vibe.tools.devnet import scenario as S

ROOT = Path(__file__).resolve().parents[4]
RESULTS = ROOT / "infra" / "devnet" / "results" / "m7.0.16b"
SCENARIOS = ROOT / "infra" / "devnet" / "scenarios" / "m7.0.16b"
NAMES = sorted(p.stem for p in SCENARIOS.glob("*.toml"))


def test_every_scenario_has_a_frozen_run() -> None:
    assert NAMES, SCENARIOS
    assert sorted(p.name for p in RESULTS.iterdir() if p.is_dir()) == NAMES


@pytest.mark.parametrize("name", NAMES)
def test_frozen_run_rejudges_to_its_committed_result(name: str, tmp_path: Path) -> None:
    src = RESULTS / name / "run"
    committed = json.loads((src / "result.json").read_text())
    d = tmp_path / name
    shutil.copytree(src, d, ignore=shutil.ignore_patterns("result.json", "victim.log.gz"))
    (d / "victim.log").write_bytes(gzip.decompress((src / "victim.log.gz").read_bytes()))
    got = S.judge_run(S.Scenario.load(SCENARIOS / f"{name}.toml"), d)
    assert got == committed
    assert got["verdict"] == "pass", got["reason"]
    assert got["victim"] == "haskell" and got["module"] == "M7.0.16b"


@pytest.mark.parametrize("name", NAMES)
def test_frozen_run_records_its_genesis(name: str) -> None:
    """The committed genesis files are the forged chains' (the chain databases
    are not committed): the Shelley, Alonzo and Conway files hash over their
    bytes to what ``chains.json`` and the node's ``configuration.yaml`` record
    (Byron's hash is over canonical JSON and is checked by the forge), and the
    restamped start times agree.
    """
    d = RESULTS / name
    meta = json.loads((d / "chains.json").read_text())
    config = (d / "env" / "configuration.yaml").read_text()
    for era, h in meta["genesis"]["hashes"].items():
        assert h["recorded"] == h["blake2b_256"], era
        assert re.search(rf'"{era}GenesisHash": "{h["recorded"]}"', config), era
        if era != "Byron":
            raw = (d / "env" / h["file"]).read_bytes()
            assert hashlib.blake2b(raw, digest_size=32).hexdigest() == h["recorded"], era
    shelley = json.loads((d / "env" / "shelley-genesis.json").read_text())
    byron = json.loads((d / "env" / "byron-genesis.json").read_text())
    assert shelley["systemStart"] == meta["system_start"]["shelley_system_start"]
    assert byron["startTime"] == meta["system_start"]["byron_start_time"]
    assert meta["binaries"]["cardano-node"]["version"].startswith("cardano-node 11.2.4 ")
