"""vibe's Genesis configuration against Haskell's own ``mkGenesisConfig`` after the POM parse (T9).

The frozen answers are M7.0.16's (VNODE-801) ``config`` family,
``tests/conformance/vectors/genesis/config.jsonl``: the ``genesis-traces``
image runs cardano-node 11.2.4's ``FromJSON GenesisConfigFlags``
(``cardano-node/src/Cardano/Node/Orphans.hs:49-59``, copied verbatim because
cardano-node is not on CHaP), the ``POM.hs`` steps that touch the two keys
(the parse, :398 and :410; the defaults, :835 and :839;
``makeNodeConfiguration``, :957-963) and ouroboros-consensus 88ae3dbc's
``mkGenesisConfig`` (``Ouroboros/Consensus/Node/Genesis.hs:108-190``), linked,
over the top level of a flat configuration file
(``infra/ledger-oracle/genesis-traces/app/GenesisTraces/Config.hs``).

A line is ``{"case": {"id", "config"}, "haskell": <answer>}``; the answer is
``{"id", "consensus_mode", "flags", "genesis_config"}`` or ``{"id", "error"}``
(the README of the vectors directory gives the forms). vibe's side goes
through the node's own entry point: each case's keys are laid over
cardano-node 11.2.4's own legacy test configuration
(``cardano-node/test/cardano-config-compare/config/config.json``, which sets
neither key) and resolved with
:func:`vibe.cardano.node.cardano_config.build_node_configuration`, the
``cardano-node run --config`` path. The flags are the ones that resolution
hands to ``mk_genesis_config``: :func:`vibe.cardano.node.pom.parse_partial`
over :data:`vibe.cardano.node.pom.DEFAULT_PARTIAL`, kept only in GenesisMode
(POM.hs:957-963), and the test checks that they rebuild the resolved
``GenesisConfig``.

Compared exactly, on every row:

* accepted rows: ``consensus_mode``; every field of ``flags`` (``null`` in
  PraosMode) and of ``genesis_config`` (durations in picoseconds, the bucket
  rate as Haskell's normal-form ``[numerator, denominator]``). The
  ``genesis_config.show`` field is Haskell's ``Show`` rendering of the same
  record; vibe has no counterpart, so it is not compared.
* rejected rows: vibe rejects too, and at the same JSON path (aeson's
  ``Error in $.<path>:`` prefix against the key vibe's error names).
* rejected rows, the message after the path: a separate test, one case per
  refused row, each a registered strict xfail
  (``tests/conformance/divergences/consensus.toml``, gap "Consensus — Genesis
  configuration: aeson's decode-error texts are not ported" in
  ``docs/specs/gaps/consensus.md``), so a row whose text is fixed shows as
  XPASS and its entry must go.
"""

from __future__ import annotations

import json
import re
import shutil
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.node import pom
from vibe.cardano.node.cardano_config import NodeConfigurationError, build_node_configuration
from vibe.cardano.node.configuration import ConsensusMode
from vibe.cardano.node.genesis_config import (
    ChainSyncLoPBucketEnabled,
    CSJEnabled,
    GenesisConfig,
    GenesisConfigFlags,
    LoEAndGDDEnabled,
    mk_genesis_config,
)

pytestmark = [pytest.mark.conformance]

ROOT = Path(__file__).resolve().parents[3]
VECTORS = ROOT / "tests" / "conformance" / "vectors" / "genesis" / "config.jsonl"
COMPARE = ROOT / "vendor/cardano-node/cardano-node/test/cardano-config-compare/config"
"""cardano-node 11.2.4's own legacy test configuration and its genesis files."""

_AESON_ERROR = re.compile(r"Error in (\$(?:\.[A-Za-z]+)*): (.*)", re.S)
"""aeson's ``formatError``: the JSON path, then the parser's message."""


def _rows() -> list[dict[str, Any]]:
    rows = [json.loads(line) for line in VECTORS.read_text().splitlines() if line.strip()]
    assert [r["case"]["id"] for r in rows] == list(range(len(rows)))
    assert all(r["haskell"]["id"] == r["case"]["id"] for r in rows)
    return rows


ROWS = _rows()
REJECTED = [row for row in ROWS if "error" in row["haskell"]]


@pytest.fixture(scope="module")
def config_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    d = tmp_path_factory.mktemp("genesis-config-vectors")
    for f in COMPARE.iterdir():
        shutil.copy(f, d / f.name)
    base = json.loads((d / "config.json").read_text())
    assert "ConsensusMode" not in base and "LowLevelGenesisOptions" not in base
    return d


def _flags_json(f: GenesisConfigFlags | None) -> dict[str, Any] | None:
    if f is None:
        return None
    return {
        "enable_csj": f.enable_csj,
        "enable_loe_and_gdd": f.enable_loe_and_gdd,
        "enable_lop": f.enable_lop,
        "block_fetch_grace_period": f.block_fetch_grace_period,
        "bucket_capacity": f.bucket_capacity,
        "bucket_rate": f.bucket_rate,
        "csj_jump_size": f.csj_jump_size,
        "gdd_rate_limit": f.gdd_rate_limit,
    }


def _genesis_config_json(cfg: GenesisConfig) -> dict[str, Any]:
    lop = cfg.chain_sync_lop_bucket_config
    csj = cfg.csj_config
    loe = cfg.loe_and_gdd_config
    return {
        "block_fetch_grace_period": cfg.block_fetch_config.grace_period,
        "lop": {
            "capacity": lop.config.capacity,
            "rate": [lop.config.rate.numerator, lop.config.rate.denominator],
        }
        if isinstance(lop, ChainSyncLoPBucketEnabled)
        else None,
        "csj": {"jump_size": csj.config.jump_size} if isinstance(csj, CSJEnabled) else None,
        "loe_and_gdd": {"gdd_rate_limit": loe.value.gdd_rate_limit}
        if isinstance(loe, LoEAndGDDEnabled)
        else None,
        "historicity_cutoff": None
        if cfg.historicity_cutoff is None
        else cfg.historicity_cutoff.cutoff,
    }


def _vibe(case: dict[str, Any], d: Path) -> dict[str, Any]:
    """Compute vibe's answer: the resolved configuration, or the path and message of the rejection."""
    base = json.loads((d / "config.json").read_text())
    path = d / f"case-{case['id']}.json"
    path.write_text(json.dumps({**base, **case["config"]}))
    try:
        nc = build_node_configuration(["run", "--config", str(path)])
    except NodeConfigurationError as exc:
        cause = exc.__cause__
        assert isinstance(cause, pom.ConfigParseError), f"not a parse refusal: {exc}"
        key, _, message = str(cause).partition(": ")
        return {"id": case["id"], "error_path": f"$.{key}", "error_message": message}
    file_partial = pom.parse_partial(json.loads(path.read_text()), str(path))
    combined = {**pom.DEFAULT_PARTIAL, **file_partial}
    flags = (
        combined["genesis_config_flags"]
        if combined["consensus_mode"] is ConsensusMode.GENESIS_MODE
        else None
    )
    # The flags reported are the ones the resolution used.
    assert mk_genesis_config(flags) == nc.genesis_config
    assert nc.consensus_mode is combined["consensus_mode"]
    return {
        "id": case["id"],
        "consensus_mode": nc.consensus_mode.value,
        "flags": _flags_json(flags),
        "genesis_config": _genesis_config_json(nc.genesis_config),
    }


def _haskell(answer: dict[str, Any]) -> dict[str, Any]:
    """Haskell's answer in the compared form: ``show`` dropped, the error split at the path."""
    if "error" in answer:
        m = _AESON_ERROR.fullmatch(answer["error"])
        assert m is not None, answer
        return {"id": answer["id"], "error_path": m[1], "error_message": m[2]}
    out = {**answer, "genesis_config": dict(answer["genesis_config"])}
    del out["genesis_config"]["show"]
    lop = out["genesis_config"]["lop"]
    if lop is not None:
        rate = Fraction(*lop["rate"])
        assert [rate.numerator, rate.denominator] == lop["rate"], "not Haskell's normal form"
    return out


def _without_message(answer: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in answer.items() if k != "error_message"}


def test_vibe_matches_haskell_genesis_config(config_dir: Path) -> None:
    """Every row: the accept/reject verdict, the rejection's path, every resolved field."""
    assert len(ROWS) == 41
    assert [row["case"]["id"] for row in REJECTED] == [3, 29, 30, 31, 32, 33, 34, 35]
    mismatches = []
    for row in ROWS:
        vibe = _without_message(_vibe(row["case"], config_dir))
        haskell = _without_message(_haskell(row["haskell"]))
        if vibe != haskell:
            mismatches.append({"case": row["case"], "vibe": vibe, "haskell": haskell})
    assert not mismatches, mismatches


@pytest.mark.parametrize("row", REJECTED, ids=lambda row: f"row{row['case']['id']}")
def test_vibe_rejection_texts_match_haskell(row: dict[str, Any], config_dir: Path) -> None:
    """One rejected row: the message after the path, character for character."""
    vibe = _vibe(row["case"], config_dir)
    haskell = _haskell(row["haskell"])
    assert vibe.get("error_message") == haskell["error_message"], (
        f"rejection error text differs from aeson's: row {row['case']['id']}: "
        f"vibe {vibe.get('error_message')!r}, Haskell {haskell['error_message']!r}"
    )
