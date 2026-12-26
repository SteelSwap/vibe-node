"""PV-gate audit (M7.4.21): every protocol-version gate of the Conway rules, at the pins.

A gate is a Haskell ``hardfork*`` or ``SoftForks.*`` predicate call, or a ``pvMajor ...
natVersion @10/@11`` comparison, in the rules and the computations they run (cardano-ledger 8af7a3a9, under
vendor/cardano-ledger). :data:`SITES` lists each with the vibe module that ports it and
the gate it calls there, or, for a rule not ported yet, the registry module that owns it.

* :func:`test_every_haskell_gate_is_audited` scans the Haskell sources: a new gate after
  a pin bump fails it until a row is added.
* :func:`test_the_rows_are_at_the_pins` checks each row's line still holds its gate.
* :func:`test_every_vibe_gate_call_is_audited` scans vibe's ledger for the gates of
  :mod:`vibe.cardano.ledger.eras.conway.era` (and the literals standing in for one); a
  call no row lists fails it.
* The truth table of each predicate at PV 9-12 is
  ``tests/ledger/eras/test_conway_pv_gates.py``.

Not gates here: the ``ifDecoderVersionAtLeast (natVersion @9)`` decoders (every Conway
decode is at 9 or more) and the ``@12`` ones (Dijkstra, the upgrade track); ``pvCanFollow``
(Gov.hs:689), a check of a proposed version against the current one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[4]
LEDGER = REPO / "vendor" / "cardano-ledger"
VIBE = REPO / "packages" / "vibe-cardano" / "src" / "vibe" / "cardano" / "ledger"

SH = "eras/shelley/impl/src/Cardano/Ledger/Shelley/"
AL = "eras/alonzo/impl/src/Cardano/Ledger/Alonzo/"
BA = "eras/babbage/impl/src/Cardano/Ledger/Babbage/"
CO = "eras/conway/impl/src/Cardano/Ledger/Conway/"


@dataclass(frozen=True)
class Site:
    haskell: str  # file under vendor/cardano-ledger
    lines: tuple[int, ...]
    gate: str  # the Haskell gate text on those lines
    owner: str  # the registry module that ports it
    vibe: str | None  # the vibe module (under ledger/) that calls the gate, None if unported
    token: str | None  # what that module calls


SITES: tuple[Site, ...] = (
    # Rewards (M7.4.14) and the reward pulser (M7.4.15)
    Site(
        SH + "Rewards.hs",
        (177,),
        "hardforkAllegraAggregatedRewards",
        "m7.4.14",
        "eras/shelley/rewards.py",
        "hardfork_allegra_aggregated_rewards",
    ),
    Site(
        SH + "Rewards.hs",
        (315,),
        "hardforkBabbageForgoRewardPrefilter",
        "m7.4.14",
        "eras/shelley/rewards.py",
        "hardfork_babbage_forgo_reward_prefilter",
    ),
    Site(
        SH + "LedgerState/PulsingReward.hs",
        (180,),
        "hardforkBabbageForgoRewardPrefilter",
        "m7.4.15",
        "eras/shelley/pulsing_reward.py",
        "hardfork_babbage_forgo_reward_prefilter",
    ),
    # Shelley DELEG's MIR (no MIR certificate in Conway; pre-Conway eras are not ported)
    Site(
        SH + "Rules/Deleg.hs",
        (392, 402),
        "hardforkAlonzoAllowMIRTransfer",
        "pre-Conway",
        None,
        None,
    ),
    # POOL (M7.4.10)
    Site(
        SH + "Rules/Pool.hs",
        (231,),
        "hardforkAlonzoValidatePoolAccountAddressNetID",
        "m7.4.10",
        "eras/shelley/rules/pool.py",
        "hardfork_alonzo_validate_pool_account_address_net_id",
    ),
    Site(
        SH + "Rules/Pool.hs",
        (245,),
        "SoftForks.restrictPoolMetadataHash",
        "m7.4.10",
        "eras/shelley/rules/pool.py",
        "restrict_pool_metadata_hash",
    ),
    Site(
        SH + "Rules/Pool.hs",
        (265, 269, 279, 284),
        "hardforkConwayDisallowDuplicatedVRFKeys",
        "m7.4.10",
        "eras/shelley/rules/pool.py",
        "hardfork_conway_disallow_duplicated_vrf_keys",
    ),
    # UTXOW (M7.4.8): checkScriptIntegrityHash
    Site(
        AL + "Rules/Utxow.hs",
        (296,),
        "natVersion @11",
        "m7.4.8",
        "eras/alonzo/rules/utxow.py",
        "_PV_INFORMATIVE",
    ),
    # UTXO (M7.4.6): disjoint reference inputs, PV 9-10
    Site(
        BA + "Rules/Utxo.hs",
        (224, 225),
        "pvMajor (pp ^. ppProtocolVersionL)",
        "m7.4.6",
        "eras/conway/rules/utxo.py",
        "babbage_check_disjoint_ref_inputs",
    ),
    # Plutus TxInfo (UTXOS phase 2, M7.4.9b)
    Site(CO + "TxInfo.hs", (512,), "natVersion @11", "m7.4.9b", None, None),
    Site(CO + "TxInfo.hs", (588, 593), "hardforkConwayBootstrapPhase", "m7.4.9b", None, None),
    # PParams update well-formedness (read by GOV, M7.4.12)
    Site(
        CO + "PParams.hs",
        (950,),
        "hardforkConwayBootstrapPhase",
        "m7.4.12",
        "eras/conway/pparams.py",
        "hardfork_conway_bootstrap_phase",
    ),
    Site(
        CO + "PParams.hs",
        (953,),
        "natVersion @11",
        "m7.4.12",
        "eras/conway/pparams.py",
        "ppu_well_formed_checks_n_opt",
    ),
    # LEDGER and MEMPOOL (M7.4.21)
    Site(
        CO + "Rules/Ledger.hs",
        (394,),
        "hardforkConwayBootstrapPhase",
        "m7.4.21",
        "eras/conway/rules/ledger.py",
        "hardfork_conway_bootstrap_phase",
    ),
    Site(
        CO + "Rules/Mempool.hs",
        (128,),
        "hardforkConwayDisallowUnelectedCommitteeFromVoting",
        "m7.4.21",
        "eras/conway/rules/mempool.py",
        "hardfork_conway_disallow_unelected_committee_from_voting",
    ),
    # GOV (M7.4.12)
    Site(
        CO + "Rules/Gov.hs",
        (385, 441, 504),
        "hardforkConwayBootstrapPhase",
        "m7.4.12",
        "eras/conway/rules/gov.py",
        "hardfork_conway_bootstrap_phase",
    ),
    Site(
        CO + "Rules/Gov.hs",
        (478,),
        "hardforkConwayDisallowUnelectedCommitteeFromVoting",
        "m7.4.12",
        "eras/conway/rules/gov.py",
        "hardfork_conway_disallow_unelected_committee_from_voting",
    ),
    # GOVCERT (M7.4.11)
    Site(
        CO + "Rules/GovCert.hs",
        (289,),
        "hardforkConwayBootstrapPhase",
        "m7.4.11",
        "eras/conway/rules/govcert.py",
        "hardfork_conway_bootstrap_phase",
    ),
    # DELEG (M7.4.10)
    Site(
        CO + "Rules/Deleg.hs",
        (208, 253),
        "hardforkConwayDELEGIncorrectDepositsAndRefunds",
        "m7.4.10",
        "eras/conway/rules/deleg.py",
        "hardfork_conway_deleg_incorrect_deposits_and_refunds",
    ),
    Site(
        CO + "Rules/Deleg.hs",
        (228,),
        "hardforkConwayBootstrapPhase",
        "m7.4.10",
        "eras/conway/rules/deleg.py",
        "hardfork_conway_bootstrap_phase",
    ),
    Site(
        CO + "Rules/Deleg.hs",
        (291, 301),
        "natVersion @10",
        "m7.4.10",
        "eras/conway/rules/deleg.py",
        "conway_deleg_preserve_incorrect_delegation",
    ),
    # RATIFY and the voting thresholds (M7.4.17)
    Site(
        CO + "Rules/Ratify.hs",
        (219,),
        "hardforkConwayBootstrapPhase",
        "m7.4.17",
        "eras/conway/rules/ratify.py",
        "hardfork_conway_bootstrap_phase",
    ),
    Site(
        CO + "Governance/Internal.hs",
        (473, 525),
        "hardforkConwayBootstrapPhase",
        "m7.4.17",
        "eras/conway/governance/thresholds.py",
        "hardfork_conway_bootstrap_phase",
    ),
    # HARDFORK (M7.4.23): era.hard_fork_state_update is its table
    Site(
        CO + "Rules/HardFork.hs",
        (73, 75),
        "natVersion @1",
        "m7.4.23",
        "eras/conway/rules/hard_fork.py",
        "hard_fork_state_update",
    ),
    # BBODY (M7.4.22)
    Site(
        CO + "Rules/Bbody.hs",
        (374,),
        "natVersion @10",
        "m7.4.22",
        "eras/conway/rules/bbody.py",
        "_PV_REF_SCRIPTS_PER_BLOCK_ACCUMULATE",
    ),
)

SCANNED = (
    SH + "Rewards.hs",
    SH + "LedgerState/PulsingReward.hs",
    AL + "TxInfo.hs",
    BA + "TxInfo.hs",
    CO + "TxInfo.hs",
    CO + "PParams.hs",
    CO + "Governance/Internal.hs",
)
"""The non-rule Haskell files scanned besides every ``Rules/*.hs`` of the four eras."""

_GATE = re.compile(
    r"hardfork[A-Z]\w+[ )$]|hardfork[A-Z]\w+$|natVersion @1[01]\b|eraProtVerHigh @\w+Era"
    r"|SoftForks\.\w+"
)
_NOT_A_USE = re.compile(r"^\s*(--|import\b|[,(]\s*hardfork\w+\s*$|hardfork\w+\s*::)")
_NOT_A_GATE = ("hardforkTransition",)


def _haskell_files() -> list[str]:
    out = []
    for era in (SH, AL, BA, CO):
        out += sorted(str(p.relative_to(LEDGER)) for p in (LEDGER / era / "Rules").glob("*.hs"))
    return out + [f for f in SCANNED if (LEDGER / f).exists()]


def test_every_haskell_gate_is_audited() -> None:
    found = set()
    for f in _haskell_files():
        for n, line in enumerate((LEDGER / f).read_text().splitlines(), 1):
            if _GATE.search(line) and not _NOT_A_USE.match(line):
                if any(x in line for x in _NOT_A_GATE):
                    continue
                found.add((f, n))
    listed = {(s.haskell, n) for s in SITES for n in s.lines}
    assert found == listed


@pytest.mark.parametrize("site", SITES, ids=lambda s: f"{Path(s.haskell).name}:{s.lines[0]}")
def test_the_rows_are_at_the_pins(site: Site) -> None:
    lines = (LEDGER / site.haskell).read_text().splitlines()
    for n in site.lines:
        assert site.gate in lines[n - 1], (site.haskell, n, lines[n - 1])


@pytest.mark.parametrize("site", [s for s in SITES if s.vibe], ids=lambda s: f"{s.vibe}:{s.token}")
def test_the_vibe_port_calls_the_gate(site: Site) -> None:
    assert site.vibe is not None and site.token is not None
    src = (VIBE / site.vibe).read_text()
    assert site.token in src


def test_unported_rows_name_a_registry_module() -> None:
    registry = (REPO / "docs" / "status" / "registry.toml").read_text()
    for s in SITES:
        if s.vibe is None and s.owner != "pre-Conway":
            assert f'id = "{s.owner}"' in registry, s


def test_every_vibe_gate_call_is_audited() -> None:
    from vibe.cardano.ledger.eras.conway import era

    gates = {n for n in era.__all__ if callable(getattr(era, n)) and n[0].islower()}
    gates |= {"_PV_INFORMATIVE", "_PV_REF_SCRIPTS_PER_BLOCK_ACCUMULATE"}
    calls = set()
    for p in VIBE.rglob("*.py"):
        rel = str(p.relative_to(VIBE))
        if rel == "eras/conway/era.py":
            continue
        src = p.read_text()
        for g in gates:
            if re.search(rf"\b{g}\b\s*[(<>=:]|\b{g}\b\s*$|[<>=]=?\s*{g}\b", src, re.M):
                calls.add((rel, g))
    listed = {(s.vibe, s.token) for s in SITES if s.vibe}
    assert calls <= listed, sorted(calls - listed)
