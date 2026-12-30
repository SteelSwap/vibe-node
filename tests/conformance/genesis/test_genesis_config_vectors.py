"""vibe's Genesis configuration against Haskell's own ``mkGenesisConfig . parseJSON`` (T9).

The frozen answers come from M7.0.16 (VNODE-801), the ``genesis-traces`` oracle
image: a small exporter runs cardano-node 11.2.4's ``FromJSON GenesisConfigFlags``
(``cardano-node/src/Cardano/Node/Orphans.hs:49-59``, copied in because
cardano-node is not on CHaP) and ouroboros-consensus 88ae3dbc's
``mkGenesisConfig`` (``Ouroboros/Consensus/Node/Genesis.hs:108-190``) over a list
of ``LowLevelGenesisOptions`` objects, and writes one JSON line per case to
``tests/conformance/vectors/genesis/genesis_config.jsonl``. Until that file is
frozen, the test below skips as pending evidence; once it exists the
``require_frozen`` call fails and the freezing PR replaces it with a direct read.

The line format this consumer expects (the exporter may rename keys; the
freezing PR then updates :func:`_haskell`):

* ``"mode"``: ``"GenesisMode"`` (``mkGenesisConfig (Just flags)``) or
  ``"PraosMode"`` (``mkGenesisConfig Nothing``, ``"input"`` ignored);
* ``"input"``: the ``LowLevelGenesisOptions`` JSON value, or ``null`` for absent;
* either ``"error": true`` (aeson rejected the object) or ``"output"``::

    {"gbfcGracePeriod": <picoseconds>,
     "lop": null | {"csbcCapacity": <int>, "csbcRate": [<num>, <den>]},
     "csj": null | {"csjcJumpSize": <int>},
     "loeAndGdd": null | {"lgpGDDRateLimit": <picoseconds>},
     "historicityCutoff": null | <picoseconds>}

  where ``null`` is the ``*Disabled`` constructor or ``Nothing``.

Pass: every field equal on every case, including the rate as an exact
``Rational`` and the grace period nothing in the node reads (design page §5,
``docs/development/genesis-mode.md``).
"""

from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.node import pom
from vibe.cardano.node.genesis_config import (
    ChainSyncLoPBucketEnabled,
    CSJEnabled,
    GenesisConfig,
    LoEAndGDDEnabled,
    mk_genesis_config,
)
from vibe.tools.conformance.divergences import require_frozen

pytestmark = [pytest.mark.conformance]

VECTORS = Path(__file__).resolve().parents[1] / "vectors" / "genesis" / "genesis_config.jsonl"
PENDING = "VNODE-801 (M7.0.16): the genesis-traces image's T9 config vectors are not frozen"


def _vibe(case: dict[str, Any]) -> dict[str, Any] | None:
    """The vibe answer in the vectors' shape; ``None`` when the parse fails."""
    if case["mode"] == "PraosMode":
        cfg = mk_genesis_config(None)
    else:
        raw = case["input"]
        try:
            flags = (
                pom.DEFAULT_PARTIAL["genesis_config_flags"]
                if raw is None
                else pom.genesis_config_flags("LowLevelGenesisOptions", raw)
            )
        except pom.ConfigParseError:
            return None
        cfg = mk_genesis_config(flags)
    return _shape(cfg)


def _shape(cfg: GenesisConfig) -> dict[str, Any]:
    lop = cfg.chain_sync_lop_bucket_config
    csj = cfg.csj_config
    loe = cfg.loe_and_gdd_config
    return {
        "gbfcGracePeriod": cfg.block_fetch_config.grace_period,
        "lop": {
            "csbcCapacity": lop.config.capacity,
            "csbcRate": [lop.config.rate.numerator, lop.config.rate.denominator],
        }
        if isinstance(lop, ChainSyncLoPBucketEnabled)
        else None,
        "csj": {"csjcJumpSize": csj.config.jump_size} if isinstance(csj, CSJEnabled) else None,
        "loeAndGdd": {"lgpGDDRateLimit": loe.value.gdd_rate_limit}
        if isinstance(loe, LoEAndGDDEnabled)
        else None,
        "historicityCutoff": None
        if cfg.historicity_cutoff is None
        else cfg.historicity_cutoff.cutoff,
    }


def _haskell(case: dict[str, Any]) -> dict[str, Any] | None:
    if case.get("error"):
        return None
    out = dict(case["output"])
    if out["lop"] is not None:
        num, den = out["lop"]["csbcRate"]
        rate = Fraction(num, den)
        out["lop"] = {**out["lop"], "csbcRate": [rate.numerator, rate.denominator]}
    return out


def test_vibe_matches_haskell_mk_genesis_config() -> None:
    lines = require_frozen(VECTORS, PENDING).read_text().splitlines()
    cases = [json.loads(line) for line in lines if line.strip()]
    assert cases, "the frozen vectors file has no cases"
    mismatches = [(c, _vibe(c), _haskell(c)) for c in cases if _vibe(c) != _haskell(c)]
    assert not mismatches, mismatches[:5]
