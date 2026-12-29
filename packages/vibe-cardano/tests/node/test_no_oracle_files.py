"""RUN-14 (m7.8.18a): no file outside the ChainDB/LedgerDB sets stake or nonce.

In the Haskell node the ledger state and the chain-dependent ``PraosState``
come only from ``LedgerDB.initialize``: the newest usable on-disk snapshot,
else genesis, then a replay of the ImmutableDB
(ouroboros-consensus 88ae3dbc,
``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs``:
``initialize`` at :532, ``listSnapshots snapManager >>= tryNewestFirst id`` at
:559, ``InitLog`` = ``InitFromGenesis`` :480 | ``InitFromSnapshot`` :482).
There is no third, file-oracle source.

The leader check reads its stake and nonce from those states only:
``checkIsLeader`` (``ouroboros-consensus-protocol/.../Protocol/Praos.hs:408``)
takes ``eta0 = praosStateEpochNonce chainState`` (:426) from the ticked
chain-dependent state, and ``meetsLeaderThreshold`` (:541) takes ``sigma``
from ``plvPoolDistr`` via ``individualPoolStake`` (:560). The pool
distribution is the ledger's ``nesPd``
(``ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Ledger.hs:879``,
``getPoolDistr = nesPd . shelleyLedgerState``).

cardano-node 20629111 names neither oracle file:
``git grep -n "praos_state\\|stake_oracle" 20629111`` has no match (exit 1),
and neither does ouroboros-consensus 88ae3dbc for ``stake_oracle``.

These tests are guards for an absence; there are no Haskell goldens for
"reads no file", so the evidence is the source citations above.
"""

from __future__ import annotations

import json
import pathlib
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import yaml

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.node.forge_loop import leader_sigma
from vibe.cardano.node.kernel import NodeKernel

from .test_kernel_ledger_view import _fake_ext, fake_held_configs

# Repo root: tests/node -> tests -> vibe-cardano -> packages -> root.
_REPO_ROOT = Path(__file__).resolve().parents[4]

# Assembled from parts so this file never contains the literal needles
# itself (it does not live under src/, but keep the guard self-evidently
# independent of its own text).
_STAKE_FILE = "stake_oracle" + ".json"
_NEEDLES = (
    _STAKE_FILE,
    "VIBE_USE_LEGACY_" + "PRAOS_ORACLE",
    "load_legacy" + "_v2",
    "LEGACY_" + "FILENAME",
)

_POOL = bytes.fromhex("aa" * 28)


def test_ledger_view_ignores_stake_oracle_file(monkeypatch) -> None:
    """A stake file at the old oracle path does not change the leader-check stake.

    Haskell basis: ``meetsLeaderThreshold`` reads ``sigma`` from
    ``plvPoolDistr`` (Praos.hs:541-560), which is ``nesPd`` of the ledger
    state (Ledger.hs:879); no file can supply it. So the sigma of the
    kernel's ledger view must be the held ``ExtLedgerState``'s (M7.3.11b: the
    Mithril snapshot's or the genesis state today, the LedgerDB after M7.6.9).
    """
    oracle_path = "/data/" + _STAKE_FILE
    body = json.dumps({"pool_stakes": {_POOL.hex(): 999}})
    read_calls: list[str] = []

    orig_exists = pathlib.Path.exists
    orig_read_text = pathlib.Path.read_text

    def fake_exists(self: pathlib.Path, *args, **kwargs) -> bool:
        if str(self) == oracle_path:
            return True
        return orig_exists(self, *args, **kwargs)

    def fake_read_text(self: pathlib.Path, *args, **kwargs) -> str:
        if str(self) == oracle_path:
            read_calls.append(str(self))
            return body
        return orig_read_text(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "exists", fake_exists)
    monkeypatch.setattr(pathlib.Path, "read_text", fake_read_text)

    import vibe.cardano.node.kernel as k
    from vibe.cardano.consensus.forecast import OutsideForecastRange
    from vibe.cardano.consensus.protocol.praos import PraosLedgerView
    from vibe.cardano.ledger.core.base_types import ProtVer

    # Only the config completion, the library forecast and TICKF are stubbed: the
    # held state is test_kernel_ledger_view's minimal Conway ExtLedgerState.
    def outside(at: int) -> Any:
        def forecast_for(s: int) -> Any:
            raise OutsideForecastRange(at, at + 1, s)

        return forecast_for

    fake_held_configs(monkeypatch)
    monkeypatch.setattr(
        k,
        "ledger_view_forecast_at",
        lambda _cfg, st: SimpleNamespace(
            forecast_at=st.ledger_tip_slot(), forecast_for=outside(st.ledger_tip_slot())
        ),
    )
    monkeypatch.setattr(
        k,
        "_tickf_view",
        lambda _g, _slot, nes: PraosLedgerView(nes.nes_pd, 1100, 65536, ProtVer(10, 0)),
    )
    kernel = NodeKernel()
    kernel.set_ext_ledger_state(*_fake_ext(CardanoEra.CONWAY, 150, 1))
    view = kernel.ledger_view(199)

    assert leader_sigma(view, b"\x0a" * 28) == Fraction(1, 2)
    assert leader_sigma(view, _POOL) == 0
    assert read_calls == [], f"kernel read the stake oracle file: {read_calls}"


def test_node_source_reads_no_oracle_file() -> None:
    """No node source names an oracle file, its env flag or its loader.

    Haskell basis: neither name exists at the cardano-node pin (module
    docstring); ``LedgerDB.initialize`` (API.hs:532-653) is the only boot
    source of ledger and chain-dependent state.
    """
    src_files = sorted(_REPO_ROOT.glob("packages/*/src/**/*.py"))
    assert src_files, f"no sources found under {_REPO_ROOT / 'packages'}"
    hits: list[str] = []
    for path in src_files:
        text = path.read_text(encoding="utf-8")
        for needle in _NEEDLES:
            if needle in text:
                hits.append(f"{path.relative_to(_REPO_ROOT)}: {needle}")
    assert hits == [], "oracle-file names in node sources:\n" + "\n".join(hits)


def test_preview_compose_sets_no_oracle_env() -> None:
    """The preview compose file neither enables nor mounts an oracle file."""
    compose_path = _REPO_ROOT / "infra/preview-sync/docker-compose.preview-sync.yml"
    doc = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    services = doc.get("services") or {}
    assert services, "preview compose has no services"
    flag = "VIBE_USE_LEGACY_" + "PRAOS_ORACLE"
    for name, svc in services.items():
        env = svc.get("environment") or {}
        keys = set(env) if isinstance(env, dict) else {str(item).split("=", 1)[0] for item in env}
        assert flag not in keys, f"service {name} sets {flag}"
        for vol in svc.get("volumes") or []:
            spec = vol if isinstance(vol, str) else json.dumps(vol)
            assert "stake_oracle" not in spec, f"service {name} mounts {spec}"
