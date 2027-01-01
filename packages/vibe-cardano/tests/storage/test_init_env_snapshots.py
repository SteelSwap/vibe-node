"""``init_env.py --ledgerdb-snapshots``: the devnet's LedgerDB snapshot policy (M7.0.6c).

The power-loss lane's ``ledger-snapshot`` cuts never fired on the devnet
(infra/devnet/results/m7.0.14/README.md): the default policy writes a snapshot
5 minutes to 6 hours after it is due. ``--ledgerdb-snapshots INTERVAL[,RATE]``
writes ``Configuration.Storage.LedgerDB.Snapshots`` with no write delay.
Checked here without cardano-testnet: the parse, the written object (the keys
of the 11.2.4 release's own configuration), the refusal of a rate limit
Haskell would trace as ``ImplausibleSnapshotPolicy``, the default (no
option: the configuration as generated), and that vibe's configuration
reader takes the object as the policy it states.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path

import pytest

from vibe.cardano.node.cardano_config import _snapshot_policy

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
_spec = importlib.util.spec_from_file_location(
    "devnet_init_env", REPO / "infra/devnet/scripts/init_env.py"
)
assert _spec is not None and _spec.loader is not None
init_env = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(init_env)


def _fake_create_env(out: Path, _args: argparse.Namespace) -> None:
    """What the profile patches read of cardano-testnet's output."""
    (out / "node-data").mkdir(parents=True)
    for i in (1, 2, 3):
        d = out / "node-data" / f"node{i}"
        d.mkdir()
        (d / "topology.json").write_text(json.dumps({"localRoots": [{"accessPoints": []}]}))
    cfg = {"Configuration": {"Testing": {"TestDijkstraHardForkAtEpoch": 0}, "Protocol": {}}}
    (out / "configuration.yaml").write_text(json.dumps(cfg))
    sg = {
        "protocolParams": {"protocolVersion": {"major": 12, "minor": 0}},
        "epochLength": 500,
        "slotLength": 0.1,
        "activeSlotsCoeff": 0.05,
        "systemStart": "2026-12-29T00:00:00Z",
        "securityParam": 5,
        # cardano-testnet 11.2.4's defaults; init_env records both (M7.3.10).
        "slotsPerKESPeriod": 129600,
        "maxKESEvolutions": 60,
    }
    (out / "shelley-genesis.json").write_text(json.dumps(sg))
    # init_env records the Byron k beside the Shelley one (M7.0.6d's
    # byron_security_param), so the stub writes the field it reads.
    (out / "byron-genesis.json").write_text(json.dumps({"protocolConsts": {"k": 5}}))


@pytest.fixture
def generate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(init_env, "create_env", _fake_create_env)

    def run(*argv: str) -> tuple[dict, dict]:
        out = tmp_path / "env"
        out.mkdir()
        assert init_env.main(["--out", str(out), *argv]) == 0
        cfg = json.loads((out / "configuration.yaml").read_text())
        meta = json.loads((out / "devnet.json").read_text())
        return cfg, meta

    return run


@pytest.mark.parametrize(
    ("text", "want"), [("100", (100, 0)), ("100,5", (100, 5)), ("1,0", (1, 0))]
)
def test_parse(text: str, want: tuple[int, int]) -> None:
    assert init_env.parse_ledger_snapshots(text) == want


@pytest.mark.parametrize("text", ["", "0", "-5", "100,", "a", "100,5,7", "1.5"])
def test_parse_refuses(text: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError):
        init_env.parse_ledger_snapshots(text)


def test_the_option_writes_the_policy(generate) -> None:
    cfg, meta = generate("--ledgerdb-snapshots", "100,0")
    want = {"Interval": 100, "RateLimit": 0, "MinDelay": 0, "MaxDelay": 0}
    assert cfg["Configuration"]["Storage"]["LedgerDB"]["Snapshots"] == want
    assert meta["ledger_snapshots"] == want


def test_the_keys_are_the_release_configuration_s(generate) -> None:
    """The release's own envelope (mainnet-config.json) spells the policy the
    same way, under the same path.
    """
    release = json.loads(
        (REPO / "vendor/cardano-node/configuration/cardano/mainnet-config.json").read_text()
    )
    theirs = release["Configuration"]["Storage"]["LedgerDB"]["Snapshots"]
    cfg, _ = generate("--ledgerdb-snapshots", "100")
    ours = cfg["Configuration"]["Storage"]["LedgerDB"]["Snapshots"]
    # RateLimit is not in the release file; vibe's port of cardano-config
    # (mithrilSnapshotOptions) and the adapter (snapshotRateLimit) name it.
    assert set(ours) - {"RateLimit"} <= set(theirs)


def test_vibe_reads_the_policy_it_states(generate) -> None:
    cfg, _ = generate("--ledgerdb-snapshots", "100,3")
    ledger_db = cfg["Configuration"]["Storage"]["LedgerDB"]
    assert _snapshot_policy("LedgerDB", ledger_db) == {
        "interval": 100,
        "offset": 0,
        "rate_limit": 3.0,
        "delay_range": (0.0, 0.0),
        "num_of_disk_snapshots": 2,
    }


def test_no_option_leaves_the_configuration_as_generated(generate) -> None:
    cfg, meta = generate()
    assert "Storage" not in cfg["Configuration"]
    assert "ledger_snapshots" not in meta


def test_a_rate_limit_haskell_calls_implausible_is_refused(generate) -> None:
    # 100 slots of 0.1 s = 10 s: a 10 s rate limit is RateLimitExceedsInterval.
    with pytest.raises(SystemExit, match="ImplausibleSnapshotPolicy"):
        generate("--ledgerdb-snapshots", "100,10")


def test_an_existing_env_is_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(init_env, "create_env", _fake_create_env)
    out = tmp_path / "env"
    out.mkdir()
    assert init_env.main(["--out", str(out)]) == 0
    before = (out / "configuration.yaml").read_text()
    assert init_env.main(["--out", str(out), "--ledgerdb-snapshots", "100"]) == 0
    assert (out / "configuration.yaml").read_text() == before
