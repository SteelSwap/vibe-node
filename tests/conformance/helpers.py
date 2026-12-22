"""Shared helpers for conformance tests: repo paths and Haskell golden inputs.

The Haskell oracle is the 11.2.4 toolbox (``infra/haskell-oracle``, client
:class:`vibe.tools.oracle.toolbox.DockerOracleToolbox`); ``conftest.py`` turns
it into the ``oracle_toolbox`` fixture. Golden inputs come from the vendored
Haskell repos at the 11.2.4 pins (``vendor/pins.toml``).
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
VENDOR = REPO_ROOT / "vendor"

#: cardano-ledger's Conway golden tx: ``exampleTx @ConwayEra`` encoded at
#: ``eraProtVerLow`` (vendor/cardano-ledger/libs/cardano-ledger-core/testlib/
#: Test/Cardano/Ledger/Era.hs:164-169, ``cborAnnGoldenSpec``).
CONWAY_GOLDEN_TX = VENDOR / "cardano-ledger/eras/conway/impl/golden/tx.cbor"

#: The 11.2.4 release identity every toolbox binary must report.
NODE_VERSION = "11.2.4"
NODE_GIT_REV = "206291115de9cc2c6661827e60748468062f421b"
#: cardano-cli has its own version; 11.7.0.0 ships with cardano-node 11.2.4
#: (release notes, "Package changelogs").
CLI_VERSION = "11.7.0.0"


def golden_bytes(path: Path) -> bytes:
    """Read a vendored golden file, failing with a hint if the submodule is absent."""
    if not path.is_file():
        raise FileNotFoundError(
            f"{path.relative_to(REPO_ROOT)} missing: run "
            f"git submodule update --init {path.relative_to(REPO_ROOT).parts[0]}/"
            f"{path.relative_to(REPO_ROOT).parts[1]}"
        )
    return path.read_bytes()
