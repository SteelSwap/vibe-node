"""``CardanoProtocolParams`` as ``mkSomeConsensusProtocolCardano`` builds it (M7.3.7).

What cardano-node 11.2.4 prints and reports for the same configurations is
checked in tests/conformance/test_genesis_oracle_goldens.py; these tests pin the
parts no startup output shows: the hard-fork triggers, the declared protocol
version and ``maxMajorProtVer``.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    CARDANO_PROTOCOL_VERSION,
    CARDANO_PROTOCOL_VERSION_EXPERIMENTAL,
    ERA_PROT_VER_LOW,
    ByronSecurityParamZero,
    CardanoTriggerHardForkAtDefaultVersion,
    CardanoTriggerHardForkAtEpoch,
    TriggerHardForkAtEpoch,
    TriggerHardForkAtVersion,
    max_major_prot_ver,
    protocol_params_from_files,
    read_cardano_protocol_params,
    to_trigger_hard_fork,
)
from vibe.cardano.ledger.core.base_types import ProtVer
from vibe.cardano.node.cardano_config import build_node_configuration

ROOT = Path(__file__).resolve().parents[4]
PREVIEW = ROOT / "infra/preview-deploy/haskell-preview/config/config.json"
DEVNET = ROOT / "tests/conformance/vectors/ledger/devnet-conway/env/configuration.yaml"


def _npc(path: Path):
    if not path.exists():
        pytest.skip(f"{path.name} not present")
    return build_node_configuration(["run", "--config", str(path)]).protocol_config


def test_declared_protocol_version() -> None:
    """Protocol/Cardano.hs:192-194: ``ProtVer 11 6``, or ``ProtVer 12 0`` with
    ``ExperimentalHardForksEnabled``; ``maxMajorProtVer`` is its major (Node.hs:588).
    """
    assert CARDANO_PROTOCOL_VERSION == ProtVer(11, 6)
    assert CARDANO_PROTOCOL_VERSION_EXPERIMENTAL == ProtVer(12, 0)
    npc = _npc(PREVIEW)
    params = read_cardano_protocol_params(npc)
    assert params.cardano_protocol_version == ProtVer(11, 6)
    assert max_major_prot_ver(params) == 11
    hf = dataclasses.replace(npc.hard_fork, experimental_hard_forks_enabled=True)
    experimental = read_cardano_protocol_params(dataclasses.replace(npc, hard_fork=hf))
    assert experimental.cardano_protocol_version == ProtVer(12, 0)
    assert max_major_prot_ver(experimental) == 12


def test_triggers_default_and_at_epoch() -> None:
    """Every era defaults to its ``eraProtVerLow``; ``TestXHardForkAtEpoch`` gives an
    epoch trigger (Protocol/Cardano.hs:202-260, ``toTriggerHardFork`` Node.hs:366-376).
    """
    preview = read_cardano_protocol_params(_npc(PREVIEW)).cardano_hard_fork_triggers
    # Preview's configuration forks Shelley..Alonzo at epoch 0.
    assert preview.shelley == CardanoTriggerHardForkAtEpoch(0)
    assert preview.alonzo == CardanoTriggerHardForkAtEpoch(0)
    assert preview.babbage == CardanoTriggerHardForkAtDefaultVersion()
    assert preview.conway == CardanoTriggerHardForkAtDefaultVersion()
    assert to_trigger_hard_fork(ERA_PROT_VER_LOW["babbage"], preview.babbage) == (
        TriggerHardForkAtVersion(7)
    )
    assert to_trigger_hard_fork(ERA_PROT_VER_LOW["conway"], preview.conway) == (
        TriggerHardForkAtVersion(9)
    )
    assert to_trigger_hard_fork(2, CardanoTriggerHardForkAtEpoch(3)) == TriggerHardForkAtEpoch(3)
    assert ERA_PROT_VER_LOW == {
        "shelley": 2, "allegra": 3, "mary": 4, "alonzo": 5,
        "babbage": 7, "conway": 9, "dijkstra": 12,
    }  # fmt: skip


def test_transition_config_and_nonce() -> None:
    from vibe.cardano.node.protocol.cardano import read_genesis_files

    npc = _npc(DEVNET)
    files = read_genesis_files(npc, None)
    params = protocol_params_from_files(npc, files)
    tc = params.cardano_ledger_transition_config
    assert tc.ctc_conway_genesis is files.conway
    assert tc.alonzo_genesis is files.alonzo
    assert tc.shelley_genesis is files.shelley
    assert params.shelley_based_protocol_params.shelley_based_initial_nonce.hash == (
        files.shelley_hash
    )
    assert params.byron_protocol_params.byron_genesis is files.byron


def test_byron_k_zero_fails_after_every_file_is_read() -> None:
    """``fromByronBlockCount`` errors when the config is forced, not while reading
    (golden: errors.json ``*/byron_k0``).
    """
    from vibe.cardano.node.protocol.cardano import read_genesis_files

    npc = _npc(DEVNET)
    files = read_genesis_files(npc, None)
    files = dataclasses.replace(files, byron=dataclasses.replace(files.byron, k=0))
    with pytest.raises(ByronSecurityParamZero, match="^Zero found while trying to construct"):
        protocol_params_from_files(npc, files)
