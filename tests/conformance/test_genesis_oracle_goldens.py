"""Genesis loading and protocol configuration against cardano-node 11.2.4 goldens (M7.3.7).

The goldens (tests/conformance/vectors/node/genesis/) were recorded by
``python -m vibe.tools.oracle.genesis_oracle all`` from the 11.2.4 release
binary:

* ``errors.json``: for every case of :data:`vibe.tools.oracle.genesis_oracle.CASES`
  in both configuration dialects, what ``cardano-node run`` printed when it
  stopped, or ``"running"``. Each case directory is rebuilt here with
  :func:`~vibe.tools.oracle.genesis_oracle.build_case` and vibe's startup path
  (configuration, genesis files, ``CardanoProtocolParams``, runtime config)
  runs on it: it must stop with the same lines (``vibe-node:`` for
  ``cardano-node:``) or start.
* ``startup.json``: the ``Startup.*`` trace values of the official
  configurations (mainnet, preview, preprod, a devnet, the legacy compare
  configuration): vibe's typed genesis records give the same values.
* ``queries.json``: ``query protocol-state`` (the initial nonce is the
  Shelley genesis hash) and ``query protocol-parameters`` (the parameters the
  genesis files set) on freshly started nodes.
* ``read_natural.json``: GHC 9.6.7's ``readEither @Natural`` (base 4.18.3.0,
  the ``Read`` the Byron genesis ``FromJSON m Natural`` uses) on the
  ``slotDuration`` strings and 3000 seeded strings; vibe's port gives the same
  value or error for each.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.tools.oracle.genesis_oracle import OFFICIAL, VECTORS, build_case

pytestmark = [pytest.mark.golden, pytest.mark.conformance]


def _load(name: str) -> dict[str, Any]:
    path = VECTORS / f"{name}.json"
    if not path.exists():
        pytest.skip(f"{path.name} not recorded")
    return json.loads(path.read_text())


ERRORS = (
    json.loads((VECTORS / "errors.json").read_text())["cases"]
    if (VECTORS / "errors.json").exists()
    else {}
)


def vibe_startup(config: Path) -> list[str] | None:
    """Run vibe's startup path on ``config`` up to the runtime config; the lines it
    prints if it stops (``main``'s ``_describe``), or ``None`` if it would start.

    ``check_supported`` (vibe's own refusals of configurations it cannot run
    yet, such as Genesis mode) is left out: the question is what the genesis
    files and the protocol configuration do.
    """
    from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
        protocol_params_from_files,
    )
    from vibe.cardano.node import __main__ as entry
    from vibe.cardano.node.cardano_config import build_node_configuration
    from vibe.cardano.node.protocol.cardano import read_genesis_files

    try:
        nc = build_node_configuration(["run", "--config", str(config)])
        files = read_genesis_files(nc.protocol_config, nc.protocol_files)
        params = protocol_params_from_files(nc.protocol_config, files)
        entry.runtime_config(nc, files, params)
    except Exception as exc:  # noqa: BLE001 - every startup failure is the result
        return entry._describe(exc).replace(str(config.parent), "<cfg>").splitlines()
    return None


def _haskell_lines(case: dict[str, Any]) -> list[str] | None:
    if case["exit"] == "running":
        return None
    lines = [line.replace("cardano-node: ", "vibe-node: ", 1) for line in case["lines"]]
    # A Haskell ``error`` call also prints GHC's CallStack, which names the
    # build (package unit id); vibe prints the message line only.
    if any(line.startswith("CallStack") for line in lines):
        lines = lines[:1]
    return lines


@pytest.mark.parametrize("case_id", sorted(ERRORS))
def test_startup_matches_haskell(case_id: str, tmp_path: Path) -> None:
    dialect, name = case_id.split("/")
    config = build_case(dialect, name, tmp_path / "cfg")
    assert vibe_startup(config) == _haskell_lines(ERRORS[case_id])


def test_every_case_was_recorded() -> None:
    from vibe.tools.oracle.genesis_oracle import BASES, CASES

    if not ERRORS:
        pytest.skip("errors.json not recorded")
    assert set(ERRORS) == {f"{d}/{n}" for d in BASES for n in CASES}


def test_read_natural_matches_ghc() -> None:
    from vibe.cardano.node.protocol._ghc_read import read_either_natural
    from vibe.tools.oracle.genesis_oracle import read_natural_inputs

    recorded = _load("read_natural")
    assert (recorded["ghc"], recorded["base"]) == ("9.6.7", "4.18.3.0")
    cases = recorded["cases"]
    assert [c["input"] for c in cases] == read_natural_inputs()
    got = [read_either_natural(c["input"]) for c in cases]
    want = [c["value"] if "value" in c else c["error"] for c in cases]
    mismatches = [(c["input"], g, w) for c, g, w in zip(cases, got, want, strict=True) if g != w]
    assert not mismatches, mismatches[:10]


# ---------------------------------------------------------------------------
# Startup values of the official configurations
# ---------------------------------------------------------------------------


def _show_diff_time(seconds: Fraction) -> str:
    """``show :: NominalDiffTime``: the ``Pico`` with trailing zeros dropped, then ``s``."""
    whole, frac = divmod(seconds * 10**12, 10**12)
    text = str(int(whole))
    if frac:
        text += "." + f"{int(frac):012d}".rstrip("0")
    return text + "s"


def _show_utc(t: datetime) -> str:
    """``show :: UTCTime``: ``YYYY-MM-DD HH:MM:SS[.frac] UTC``."""
    text = t.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")
    if t.microsecond:
        text += f".{t.microsecond:06d}".rstrip("0")
    return text + " UTC"


@pytest.mark.parametrize("name", sorted(OFFICIAL))
def test_official_startup_values(name: str) -> None:
    from vibe.cardano.node.cardano_config import build_node_configuration
    from vibe.cardano.node.protocol.cardano import read_genesis_files

    recorded = _load("startup")["configs"][name]
    src, config_name = OFFICIAL[name]
    nc = build_node_configuration(["run", "--config", str(src / config_name)])
    files = read_genesis_files(nc.protocol_config, None)
    byron, sg = files.byron, files.shelley
    by_ns: dict[str, list[dict[str, Any]]] = {}
    for entry in recorded:
        by_ns.setdefault(entry["ns"], []).append(entry["data"])

    (common,) = by_ns["Startup.Common"]
    assert common["networkMagic"] == f"NetworkMagic {byron.protocol_magic}"
    (b,) = by_ns["Startup.Byron"]
    assert b["epochLength"] == str(byron.epoch_slots)
    assert b["slotLength"] == _show_diff_time(Fraction(byron.slot_duration_ms, 1000))
    assert b["systemStartTime"] == _show_utc(byron.system_start)
    shelley_based = by_ns["Startup.ShelleyBased"]
    assert [e["era"] for e in shelley_based] == [
        "Shelley", "Allegra", "Mary", "Alonzo", "Babbage", "Conway", "Dijkstra"
    ]  # fmt: skip
    for e in shelley_based:
        assert e["epochLength"] == str(sg.sg_epoch_length)
        assert e["slotLength"] == _show_diff_time(sg.sg_slot_length.seconds)
        assert e["slotsPerKESPeriod"] == str(sg.sg_slots_per_kes_period)
        # The HFC's system start is the first era's (getSameConfigValue).
        assert e["systemStartTime"] == _show_utc(byron.system_start)


@pytest.mark.parametrize(
    ("name", "hashes"),
    [
        (
            "preprod",
            (
                "d4b8de7a11d929a323373cbab6c1a9bdc931beffff11db111cf9d57356ee1937",
                "162d29c4e1cf6b8a84f2d692e67a3ac6bc7851bc3e6e4afe64d15778bed8bd86",
                "7e94a15f55d1e82d10f09203fa1d40f8eede58fd8066542cf6566008068ed874",
                "0eb6adaec3fcb1fe286c1b4ae0da2a117eafc3add51e17577d36dd39eddfc3db",
            ),
        ),
    ],
)
def test_preprod_hashes(name: str, hashes: tuple[str, str, str, str]) -> None:
    """The official preprod configuration (vendored verbatim) names these hashes."""
    from vibe.cardano.node.cardano_config import build_node_configuration
    from vibe.cardano.node.protocol.cardano import read_genesis_files

    src, config_name = OFFICIAL[name]
    nc = build_node_configuration(["run", "--config", str(src / config_name)])
    files = read_genesis_files(nc.protocol_config, None)
    got = (files.byron_hash, files.shelley_hash, files.alonzo_hash, files.conway_hash)
    assert tuple(h.hex() for h in got) == hashes


# ---------------------------------------------------------------------------
# Queries on freshly started nodes
# ---------------------------------------------------------------------------


def test_initial_nonce_is_the_shelley_genesis_hash() -> None:
    """Haskell: every Praos nonce of a fresh chain is the Shelley genesis file hash;
    vibe's ``shelleyBasedInitialNonce`` is that hash of the file it read.
    """
    from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
        read_cardano_protocol_params,
    )
    from vibe.cardano.node.cardano_config import build_node_configuration

    recorded = _load("queries")["configs"]["devnet"]
    state = recorded["protocol-state"]
    assert state["epochNonce"] == state["candidateNonce"] == state["evolvingNonce"]
    assert state["epochNonce"] == recorded["shelley_genesis_hash"]

    src, config_name = OFFICIAL["devnet"]
    nc = build_node_configuration(["run", "--config", str(src / config_name)])
    params = read_cardano_protocol_params(nc.protocol_config)
    file_hash = hashlib.blake2b((src / "shelley-genesis.json").read_bytes(), digest_size=32)
    assert params.shelley_based_protocol_params.shelley_based_initial_nonce.hash == (
        file_hash.digest()
    )


def _ratio(v: Any) -> Fraction:
    return Fraction(str(v))


@pytest.mark.parametrize("name", ["devnet", "compare-legacy"])
def test_protocol_parameters_from_genesis(name: str) -> None:
    """The parameters the node reports at epoch 0 are the ones vibe decodes from the
    genesis files (the Alonzo PlutusV1 map put in ``ParamName`` order, the
    ``extraConfig`` cost models, Conway's upgrade parameters).
    """
    from vibe.cardano.ledger.core.plutus.language import Language
    from vibe.cardano.node.cardano_config import build_node_configuration
    from vibe.cardano.node.protocol.cardano import read_genesis_files

    pp = _load("queries")["configs"][name]["protocol-parameters"]
    src, config_name = OFFICIAL[name]
    nc = build_node_configuration(["run", "--config", str(src / config_name)])
    files = read_genesis_files(nc.protocol_config, None)
    sg, ag, cg = files.shelley.sg_protocol_params, files.alonzo, files.conway

    assert pp["txFeePerByte"] == sg.tx_fee_per_byte.un_coin_per_byte.un_compact_coin
    assert pp["txFeeFixed"] == sg.tx_fee_fixed.un_compact_coin
    assert pp["maxBlockBodySize"] == sg.max_bb_size
    assert pp["maxTxSize"] == sg.max_tx_size
    assert pp["maxBlockHeaderSize"] == sg.max_bh_size
    assert pp["stakeAddressDeposit"] == sg.key_deposit.un_compact_coin
    assert pp["stakePoolDeposit"] == sg.pool_deposit.un_compact_coin
    assert pp["poolRetireMaxEpoch"] == sg.e_max.un_epoch_interval
    assert pp["stakePoolTargetNum"] == sg.n_opt
    assert _ratio(pp["poolPledgeInfluence"]) == sg.a0.unbound_rational()
    assert _ratio(pp["monetaryExpansion"]) == sg.rho.unbound_rational()
    assert _ratio(pp["treasuryCut"]) == sg.tau.unbound_rational()
    assert pp["minPoolCost"] == sg.min_pool_cost.un_compact_coin

    prices = pp["executionUnitPrices"]
    assert _ratio(prices["priceMemory"]) == ag.ag_prices.pr_mem.unbound_rational()
    assert _ratio(prices["priceSteps"]) == ag.ag_prices.pr_steps.unbound_rational()
    assert pp["maxTxExecutionUnits"] == {
        "memory": ag.ag_max_tx_ex_units.mem, "steps": ag.ag_max_tx_ex_units.steps
    }  # fmt: skip
    assert pp["maxBlockExecutionUnits"] == {
        "memory": ag.ag_max_block_ex_units.mem, "steps": ag.ag_max_block_ex_units.steps
    }  # fmt: skip
    assert pp["maxValueSize"] == ag.ag_max_val_size
    assert pp["collateralPercentage"] == ag.ag_collateral_percentage
    assert pp["maxCollateralInputs"] == ag.ag_max_collateral_inputs

    # Cost models: the genesis PlutusV1, then the extraConfig injection
    # (alonzoInjectCostModels, Alonzo/Transition.hs:63-69) and Conway's V3.
    expected = {"PlutusV1": list(ag.ag_plutus_v1_cost_model.params)}
    if name == "devnet":
        expected["PlutusV3"] = list(cg.cg_upgrade_pparams.plutus_v3_cost_model.params)
    if ag.ag_extra_config is not None and ag.ag_extra_config.aec_cost_models is not None:
        for lang, cm in ag.ag_extra_config.aec_cost_models.valid.items():
            expected[Language(lang).name] = list(cm.params)
    for lang, params in expected.items():
        assert pp["costModels"][lang] == params, lang

    if name == "devnet":
        u = cg.cg_upgrade_pparams
        assert pp["committeeMinSize"] == u.committee_min_size
        assert pp["committeeMaxTermLength"] == u.committee_max_term_length.un_epoch_interval
        assert pp["govActionLifetime"] == u.gov_action_lifetime.un_epoch_interval
        assert pp["govActionDeposit"] == u.gov_action_deposit.un_coin
        assert pp["dRepDeposit"] == u.drep_deposit.un_coin
        assert pp["dRepActivity"] == u.drep_activity.un_epoch_interval
        assert _ratio(pp["minFeeRefScriptCostPerByte"]) == (
            u.min_fee_ref_script_cost_per_byte.unbound_rational()
        )
        pvt = pp["poolVotingThresholds"]
        assert _ratio(pvt["motionNoConfidence"]) == (
            u.pool_voting_thresholds.pvt_motion_no_confidence.unbound_rational()
        )
        dvt = pp["dRepVotingThresholds"]
        assert _ratio(dvt["treasuryWithdrawal"]) == (
            u.drep_voting_thresholds.dvt_treasury_withdrawal.unbound_rational()
        )


@pytest.mark.devnet
@pytest.mark.skip(reason="needs a devnet slot (coordinator schedules)")
@pytest.mark.parametrize(
    ("profile", "expected"), [("conway", (11, 6)), ("conway-experimental", (12, 0))]
)
def test_declared_version_is_the_haskell_header_pv(
    profile: str, expected: tuple[int, int]
) -> None:
    """On the M7.0.6 devnet profile, the Haskell nodes' block headers carry the protocol
    version vibe declares for the same configuration (Protocol/Cardano.hs:192-194).

    Run: start the ``profile`` devnet, read one Haskell-forged header's
    ``protocolVersion`` over chain-sync, and compare it with
    ``read_cardano_protocol_params(...).cardano_protocol_version`` for that
    profile's configuration. The vibe-forged header check follows M7.8.8.
    """
    raise AssertionError("needs the devnet")
