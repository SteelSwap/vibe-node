"""The ``--security-param`` knob of ``infra/devnet/scripts/init_env.py`` (M7.0.6d, VNODE-809).

cardano-testnet 11.2.4 hard-codes k = 5. Consensus takes k from the Byron
genesis and asserts it equals the Shelley one (ouroboros-consensus-cardano
Ouroboros/Consensus/Cardano/Node.hs:790-791), so the knob patches both files
and recomputes both hashes: ``ShelleyGenesisHash`` over the file bytes,
``ByronGenesisHash`` over the canonical JSON rendering (cardano-ledger
eras/byron/ledger/impl/src/Cardano/Chain/Genesis/Data.hs:165-181).
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from types import ModuleType

import pytest

from .test_init_env_kes_knobs import FIXTURE_ENV, init_env  # noqa: F401  (fixture)


def test_canonical_hash_matches_the_11_2_4_configuration(init_env: ModuleType) -> None:  # noqa: F811
    """The canonical rendering reproduces create-env's own ByronGenesisHash."""
    cfg = json.loads((FIXTURE_ENV / "configuration.yaml").read_text())
    want = cfg["Configuration"]["Protocol"]["ByronGenesisHash"]
    assert init_env.byron_genesis_hash(FIXTURE_ENV / "byron-genesis.json") == want


def test_canonical_json_rules(init_env: ModuleType) -> None:  # noqa: F811
    render = init_env.canonical_json
    assert render({"b": 1, "a": [True, None, "x"]}) == b'{"a":[true,null,"x"],"b":1}'
    assert render('q"\\') == b'"q\\"\\\\"'
    with pytest.raises(TypeError):
        render(0.5)


@pytest.mark.parametrize("profile", ["conway", "conway-experimental", "testnet-default"])
def test_k_lands_in_both_genesis_files_and_hashes(
    init_env: ModuleType,  # noqa: F811
    tmp_path: Path,
    profile: str,
) -> None:
    argv = ["--profile", profile, "--out", str(tmp_path), "--security-param", "10"]
    assert init_env.main(argv) == 0

    sg = json.loads((tmp_path / "shelley-genesis.json").read_text())
    bg = json.loads((tmp_path / "byron-genesis.json").read_text())
    assert sg["securityParam"] == 10
    assert bg["protocolConsts"] == {"k": 10, "protocolMagic": 42}

    fixture_bg = json.loads((FIXTURE_ENV / "byron-genesis.json").read_text())
    fixture_bg["protocolConsts"]["k"] = 10
    assert bg == fixture_bg  # nothing else in the Byron genesis moved

    proto = json.loads((tmp_path / "configuration.yaml").read_text())["Configuration"]["Protocol"]
    sg_hash = hashlib.blake2b((tmp_path / "shelley-genesis.json").read_bytes(), digest_size=32)
    assert proto["ShelleyGenesisHash"] == sg_hash.hexdigest()
    assert proto["ByronGenesisHash"] == init_env.byron_genesis_hash(
        tmp_path / "byron-genesis.json"
    )
    assert (
        proto["ByronGenesisHash"]
        != json.loads((FIXTURE_ENV / "configuration.yaml").read_text())["Configuration"][
            "Protocol"
        ]["ByronGenesisHash"]
    )

    devnet = json.loads((tmp_path / "devnet.json").read_text())
    assert devnet["security_param"] == devnet["byron_security_param"] == 10


def test_without_the_knob_both_files_keep_k_5(init_env: ModuleType, tmp_path: Path) -> None:  # noqa: F811
    assert init_env.main(["--out", str(tmp_path)]) == 0
    assert (tmp_path / "byron-genesis.json").read_bytes() == (
        FIXTURE_ENV / "byron-genesis.json"
    ).read_bytes()
    devnet = json.loads((tmp_path / "devnet.json").read_text())
    assert devnet["security_param"] == devnet["byron_security_param"] == 5


@pytest.mark.parametrize("text", ["0", "-1", str(2**53)])
def test_bad_k_is_refused(init_env: ModuleType, text: str) -> None:  # noqa: F811
    with pytest.raises(argparse.ArgumentTypeError):
        init_env.security_param(text)
