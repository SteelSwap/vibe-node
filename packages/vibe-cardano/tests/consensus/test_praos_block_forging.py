"""The Praos ``BlockForging`` record against Haskell's own ``HotKey`` answers.

``praosSharedBlockForging`` (vendor/ouroboros-consensus/
ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Node/
Praos.hs:64-92 at 88ae3dbc) is a thin record over the hot key:

* ``updateForgeState = \\_ curSlot _ -> forgeStateUpdateInfoFromUpdateInfo <$>
  HotKey.evolve hotKey (slotToPeriod curSlot)`` (Praos.hs:82-84), with
  ``slotToPeriod (SlotNo slot) = KESPeriod (slot `div` praosSlotsPerKESPeriod)``
  (Praos.hs:51-57; ouroboros-consensus-cardano Cardano/Node.hs:1012-1017);
* ``checkCanForge = \\cfg curSlot _ _ -> praosCheckCanForge (configConsensus
  cfg) curSlot``, whose last argument is the ``ForgeStateInfo`` (the
  ``KESInfo``) (Praos.hs:85-88);
* ``finalize = HotKey.finalize hotKey`` (Praos.hs:90).

``tests/conformance/vectors/consensus/hotkey/hotkey.json`` is what the 11.2.4
``HotKey`` (built by ``instantiatePraosCredentials`` on the cardano-cli KES
fixtures) answered to every ``evolve``, ``praosCheckCanForge`` and ``sign``
call (infra/ledger-oracle/README.md, "HotKey vectors"). Here the record built
by :func:`vibe.cardano.consensus.shelley.node_praos.praos_block_forging` must
give the same answers when driven by slot, and ``check_should_forge`` composed
over it must give the outcomes ``Forging.hs:181-209`` derives from them.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.protocol.abstract import SecurityParam
from vibe.cardano.consensus.protocol.hotkey import (
    KESCouldNotEvolve,
    KESInfo,
    KESKeyAlreadyPoisoned,
    get_ocert,
    sign,
)
from vibe.cardano.consensus.protocol.praos import (
    PraosCannotForgeKeyNotUsableYet,
    PraosConfig,
    PraosIsLeader,
    PraosParams,
)
from vibe.cardano.consensus.protocol.praos_common import (
    MaxMajorProtVer,
    PraosCanBeLeader,
    PraosCredentialsUnsound,
    instantiate_praos_credentials,
)
from vibe.cardano.consensus.shelley.node_praos import praos_block_forging
from vibe.cardano.crypto.kes import CARDANO_KES_DEPTH, kes_verify
from vibe.cardano.crypto.text_envelope import (
    decode_kes_signing_key,
    decode_operational_certificate,
    decode_stake_pool_verification_key,
    parse_text_envelope,
)
from vibe.cardano.crypto.vrf import CertifiedVRF, vrf_keypair_from_seed
from vibe.cardano.forge.api import (
    BlockContext,
    CannotForge,
    ForgeStateUpdated,
    ForgeStateUpdateError,
    ForgeStateUpdateFailed,
    ShouldForge,
)
from vibe.cardano.forge.block import forge_block
from vibe.cardano.forge.forging import check_should_forge
from vibe.cardano.ledger.core import _aeson as aeson
from vibe.cardano.ledger.core.base_types import ProtVer
from vibe.cardano.ledger.eras.shelley.genesis import shelley_genesis_from_json
from vibe.cardano.network.block import ORIGIN
from vibe.cardano.node.protocol.shelley import ShelleyLeaderCredentials
from vibe.cardano.serialization import legacy_cbor

pytestmark = pytest.mark.golden

REPO = Path(__file__).resolve().parents[4]
VECTORS = REPO / "tests/conformance/vectors/consensus/hotkey/hotkey.json"
CLI = Path(__file__).resolve().parents[1] / "crypto/fixtures/cardano-cli"
DEVNET_SHELLEY_GENESIS = (
    REPO / "tests/conformance/vectors/ledger/devnet-conway/env/shelley-genesis.json"
)
DOC: dict[str, Any] = json.loads(VECTORS.read_text())
SCENARIOS = {s["name"]: s for s in DOC["scenarios"]}


def _envelope(name: str) -> Any:
    return parse_text_envelope((CLI / name).read_text())


def _params(slots_per_kes_period: int) -> PraosParams:
    # The record reads only praosSlotsPerKESPeriod (Praos.hs:51-57, 697-717);
    # the other fields are mainnet's, as in the exporter.
    return PraosParams(
        praos_slots_per_kes_period=slots_per_kes_period,
        praos_leader_f=None,  # type: ignore[arg-type]
        praos_security_param=SecurityParam(2160),
        praos_max_kes_evo=62,
        praos_max_major_pv=MaxMajorProtVer(10),
        praos_randomness_stabilisation_window=172800,
    )


def _cfg(slots_per_kes_period: int) -> Any:
    """A ``TopLevelConfig`` slice: ``configConsensus cfg`` is ``cfg.protocol``."""
    protocol = PraosConfig(praos_params=_params(slots_per_kes_period), praos_epoch_info=None)  # type: ignore[arg-type]
    return SimpleNamespace(protocol=protocol)


def _credentials(opcert: str) -> ShelleyLeaderCredentials:
    _vk, vrf_sk = vrf_keypair_from_seed(bytes.fromhex(DOC["vrf"]["seed"]))
    source = PraosCredentialsUnsound(
        decode_operational_certificate(_envelope(opcert)).ocert,
        decode_kes_signing_key(_envelope("throwaway.kes.skey")),
    )
    return ShelleyLeaderCredentials(
        can_be_leader=PraosCanBeLeader(
            praos_can_be_leader_cold_ver_key=decode_stake_pool_verification_key(
                _envelope("cold.vkey")
            ),
            praos_can_be_leader_sign_key_vrf=vrf_sk,
            praos_can_be_leader_credentials_source=source,
        ),
        label="Shelley",
    )


def _forging(name: str, slots_per_kes_period: int) -> tuple[Any, Any]:
    """The record of ``blockForgingShelleyBased`` (Cardano/Node.hs:1009-1040)."""
    make = SCENARIOS[name]["make"]
    assert make["kind"] == "instantiatePraosCredentials"
    creds = _credentials(make["opcert"])
    hot_key = instantiate_praos_credentials(
        make["max_kes_evolutions"],
        creds.can_be_leader.praos_can_be_leader_credentials_source,
    )
    bf = praos_block_forging(_params(slots_per_kes_period), hot_key, creds, _no_forge)
    return bf, hot_key


def _no_forge(*_args: Any) -> Any:
    raise AssertionError("not forging here")


def _info(j: dict[str, int]) -> KESInfo:
    return KESInfo(j["start_period"], j["end_period"], j["evolution"])


def _expected_update(r: dict[str, Any]) -> Any:
    if r["tag"] == "Updated":
        return ForgeStateUpdated(_info(r["info"]))
    e = r["error"]
    ctor = {"KESCouldNotEvolve": KESCouldNotEvolve, "KESKeyAlreadyPoisoned": KESKeyAlreadyPoisoned}
    return ForgeStateUpdateFailed(ctor[e["tag"]](_info(e["info"]), e["target_period"]))


def _is_leader() -> PraosIsLeader:
    vrf = DOC["vrf"]
    return PraosIsLeader(CertifiedVRF(bytes.fromhex(vrf["output"]), bytes.fromhex(vrf["proof"])))


SPKP = {"opcert2_start9_spkp100": 100, "lifecycle_max62": 129600}


def test_record_fields_are_haskells() -> None:
    """``forgeLabel = label <> "_" <> eraName`` and ``canBeLeader`` (Praos.hs:80-81)."""
    bf, _ = _forging("lifecycle_max62", 129600)
    assert bf.forge_label == "Shelley_Conway"
    assert bf.can_be_leader == _credentials("throwaway.opcert").can_be_leader


@pytest.mark.parametrize("name", list(SPKP))
def test_block_forging_replays_the_haskell_hot_key(name: str) -> None:
    """Every evolve, check_can_forge and sign step, driven through the record."""
    spkp = SPKP[name]
    bf, hot_key = _forging(name, spkp)
    seen = set()
    for i, step in enumerate(SCENARIOS[name]["steps"]):
        call, where = step["call"], f"{name} step {i}: {step['call']}"
        op = call["op"]
        seen.add(op)
        if op == "evolve":
            # A slot in the period: its first slot, as slotToPeriod reads it.
            got = bf.update_forge_state(_cfg(spkp), call["period"] * spkp, None)
            assert got == _expected_update(step["result"]), where
            assert hot_key.get_info() == _info(step["after"]["info"]), where
        elif op == "check_can_forge":
            got = bf.check_can_forge(
                _cfg(call["slots_per_kes_period"]),
                call["slot"],
                None,
                _is_leader(),
                hot_key.get_info(),
            )
            r = step["result"]
            if r["tag"] == "CanForge":
                assert got is None, where
            else:
                assert got == PraosCannotForgeKeyNotUsableYet(
                    r["current_kes_period"], r["start_kes_period"]
                ), where
        elif op == "sign":
            msg = bytes.fromhex(call["message"])
            if "error" in step:
                # HK:336-343: signing with a poisoned key is an error.
                with pytest.raises(RuntimeError, match=step["error"]):
                    sign(hot_key, msg)
            else:
                assert sign(hot_key, msg).hex() == step["result"]["signature"], where
        elif op == "get_ocert" and "error" in step:
            with pytest.raises(RuntimeError, match=step["error"]):
                get_ocert(hot_key)
        elif op == "finalize":
            bf.finalize()
    assert {"evolve", "check_can_forge", "sign"} <= seen


def test_forge_block_signs_through_the_hot_key() -> None:
    """``forgePraosFields`` (Praos.hs:172-205): the header's opcert is
    ``HotKey.getOCert`` and its KES signature is ``HotKey.sign`` of the header
    body, at the key's current evolution (61 after ``evolve 70``, the vector's
    step, so the signature verifies at relative period 61 only).

    The block is m7.8.8a's ``forgeShelleyBlock`` (Shelley/Ledger/Forge.hs:41-86)
    for Conway at ``ProtVer 11 6``, whose ``verifyBlockIntegrity`` assert
    (Forge.hs:65-67) checks the signature at ``7000 div 100 - 9`` with the
    scenario's 100 slots per KES period (the genesis value the record and the
    block config share, Cardano/Node.hs:627-641, 1012-1017).
    """
    bf, hot_key = _forging("opcert2_start9_spkp100", 100)
    assert bf.update_forge_state(_cfg(100), 7000, None) == ForgeStateUpdated(KESInfo(9, 71, 61))
    genesis = dataclasses.replace(
        shelley_genesis_from_json(aeson.loads(DEVNET_SHELLEY_GENESIS.read_bytes())),
        sg_slots_per_kes_period=100,
    )
    forged = forge_block(
        slot=7000,
        is_leader=_is_leader(),
        block_context=BlockContext(0, ORIGIN),
        mempool_txs=[],
        hot_key=hot_key,
        can_be_leader=bf.can_be_leader,
        protocol_version=ProtVer(11, 6),
        era=CardanoEra.CONWAY,
        shelley_genesis=genesis,
    )
    header_body, signature = legacy_cbor.loads(forged.block.header_cbor)
    ocert = get_ocert(hot_key)
    assert header_body[8] == [ocert.vk_hot, ocert.n, ocert.kes_period, ocert.sigma]
    body_cbor = legacy_cbor.dumps(header_body)
    assert signature == sign(hot_key, body_cbor)
    assert kes_verify(ocert.vk_hot, CARDANO_KES_DEPTH, 61, signature, body_cbor)
    assert not kes_verify(ocert.vk_hot, CARDANO_KES_DEPTH, 60, signature, body_cbor)


class _AlwaysLeads:
    def __init__(self) -> None:
        self.calls = 0

    def check_is_leader(self, cfg: Any, can_be_leader: Any, slot: int, ticked: Any) -> Any:
        self.calls += 1
        return _is_leader()


def test_check_should_forge_over_the_haskell_hot_key() -> None:
    """``checkShouldForge`` (Forging.hs:181-209) on the record of scenario
    ``opcert2_start9_spkp100`` (start 9, end 71, 100 slots per period), slot by
    slot, with a protocol that always leads. The evolve and check_can_forge
    answers are the vector's; slot 7200 is the poisoned key's next evolve,
    ``KESKeyAlreadyPoisoned`` (HK:385-392, as in scenario ``lifecycle_max62``).
    """
    bf, _ = _forging("opcert2_start9_spkp100", 100)
    cfg, protocol, traced = _cfg(100), _AlwaysLeads(), []

    def run(slot: int) -> Any:
        before = protocol.calls, len(traced)
        out = check_should_forge(bf, traced.append, cfg, slot, None, protocol=protocol)
        return out, protocol.calls - before[0], traced[before[1] :]

    assert run(899) == (
        CannotForge(PraosCannotForgeKeyNotUsableYet(8, 9)),
        1,
        [KESInfo(9, 71, 0)],
    )
    assert run(900) == (ShouldForge(_is_leader()), 1, [KESInfo(9, 71, 0)])
    assert run(7000) == (ShouldForge(_is_leader()), 1, [KESInfo(9, 71, 61)])
    poisoned = KESInfo(9, 71, 61)
    assert run(7100) == (ForgeStateUpdateError(KESCouldNotEvolve(poisoned, 71)), 0, [])
    assert run(7200) == (ForgeStateUpdateError(KESKeyAlreadyPoisoned(poisoned, 72)), 0, [])
