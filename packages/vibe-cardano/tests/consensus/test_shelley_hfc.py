"""Shelley-based and Byron eras in the HFC: era params, ``ShelleyLedgerState``, transitions.

Evidence: the ``ShelleyLedgerState`` codec round-trips Haskell's goldens in
test_hfc_telescope.py (``cardano/disk/LedgerState_*``) and in the conformance
corpus (``shelley/disk/LedgerState``). The era params for each public network
are compared with the values the hfc-history exporter (vibe-node/hfc-history:11.2.4)
encoded for mainnet-shaped networks, and with the past-era bounds a Haskell
preview node wrote (test_hfc_telescope.py). The transition rules
(``shelleyTransition``, ``singleEraTransition``) are unit-tested on states
built from the Conway golden; the full-summary oracle comparison is the
ledger oracle's ``summary`` op (follow-up, see docs/status/m7.3.12.toml).
"""

from __future__ import annotations

import dataclasses
import json
from fractions import Fraction
from pathlib import Path

import pytest

from vibe.cardano.binary.decoding import DecoderError, Version
from vibe.cardano.binary.encoder import Encoder, serialize_encoding
from vibe.cardano.consensus.blockchain_time import SlotLength
from vibe.cardano.consensus.byron.ledger import (
    ByronLedgerNotDecoded,
    ByronPartialLedgerConfig,
    byron_era_params,
)
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config
from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    TriggerHardForkAtEpoch,
    TriggerHardForkAtVersion,
    TriggerHardForkNotDuringThisExecution,
    read_cardano_protocol_params,
)
from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
from vibe.cardano.consensus.hardfork.history import era_params as ep
from vibe.cardano.consensus.hardfork.history.era_params import StandardSafeZone
from vibe.cardano.consensus.hardfork.history.summary import INIT_BOUND
from vibe.cardano.consensus.shelley.ledger import (
    GovStateNotDecoded,
    ShelleyLedgerState,
    ShelleyPartialLedgerConfig,
    ShelleyTip,
    ShelleyTransitionInfo,
    decode_shelley_ledger_state,
    encode_shelley_ledger_state,
    pparams_update,
    shelley_transition,
)
from vibe.cardano.ledger.core.base_types import ProtVer
from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.cardano.node.cardano_config import build_node_configuration

ROOT = Path(__file__).resolve().parents[4]
DISK = ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"
CONFIGS = {
    "mainnet": ROOT / "vendor/cardano-node/configuration/cardano/mainnet-config.json",
    "preprod": ROOT / "tests/conformance/vectors/node/configs/preprod/config.json",
    "preview": ROOT / "infra/preview-deploy/haskell-preview/config/config.json",
    "devnet": ROOT / "tests/conformance/vectors/ledger/devnet-conway/env/configuration.yaml",
}
NETWORK = ROOT / "tests/conformance/vectors/consensus/hfc-history/network.jsonl"


def _params(name: str):  # noqa: ANN202
    path = CONFIGS[name]
    if not path.exists():
        pytest.skip(f"not checked out: {path.relative_to(ROOT)}")
    npc = build_node_configuration(["run", "--config", str(path)]).protocol_config
    return read_cardano_protocol_params(npc)


def _conway_golden() -> ShelleyLedgerState:
    path = DISK / "LedgerState_Conway"
    if not path.exists():
        pytest.skip("vendor/ouroboros-consensus not checked out")
    return sd.decode_disk_ledger_state(path.read_bytes()).current.current_state


# ---------------------------------------------------------------------------
# Era params and the Cardano ledger config
# ---------------------------------------------------------------------------

# (Byron epoch, Byron slot s, Byron safe zone, Shelley epoch, Shelley slot s, Shelley safe zone)
EXPECTED = {
    "mainnet": (21600, 20, 4320, 432000, 1, 129600),
    "preprod": (21600, 20, 4320, 432000, 1, 129600),
    "preview": (4320, 20, 864, 86400, 1, 25920),
    "devnet": (50, 1, 10, 500, Fraction(1, 10), 300),
}


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_era_params_of_the_networks(name: str) -> None:
    """``byronEraParams`` (10k, 2k) and ``shelleyEraParams`` (⌈3k/f⌉) from each genesis."""
    cfg = cardano_ledger_config(_params(name))
    be, bs, bz, se, ss, sz = EXPECTED[name]
    byron, *shelley_based = cfg.shape.eras
    assert byron == ep.EraParams(be, SlotLength(Fraction(bs)), StandardSafeZone(bz), bz, None)
    assert len(shelley_based) == 7
    for i, p in enumerate(shelley_based, start=1):
        peras = 90 if i == 7 else None
        assert p == ep.EraParams(se, SlotLength(Fraction(ss)), StandardSafeZone(sz), sz, peras)


@pytest.mark.golden  # the Haskell exporter's frozen hfc-history vectors (m7.0.15)
def test_mainnet_era_params_encode_as_the_haskell_exporter_did() -> None:
    """The exporter's ``byronK2160``/``shelleyK2160`` are mainnet's ``byronEraParams``
    and ``shelleyEraParams`` (k = 2160, f = 1/20); they encode identically.
    """
    if not NETWORK.exists():
        pytest.skip("hfc-history vectors missing")
    case = next(
        c
        for c in map(json.loads, NETWORK.read_text().splitlines())
        if c["name"] == "mainnet-shaped"
    )
    cfg = cardano_ledger_config(_params("mainnet"))
    got = [ep.encode_era_params(p).hex() for p in cfg.shape.eras[:7]]
    assert got == case["shape"]


@pytest.mark.parametrize(
    ("name", "kinds"),
    [
        ("mainnet", ["V2", "V3", "V4", "V5", "V7", "V9", "V12", "N"]),
        ("preview", ["E0", "E0", "E0", "E0", "V7", "V9", "V12", "N"]),
        ("devnet", ["E0", "E0", "E0", "E0", "E0", "E0", "V12", "N"]),
    ],
)
def test_per_era_triggers_are_out_of_each_era(name: str, kinds: list[str]) -> None:
    """Each era's partial config holds the trigger into the *next* era (Node.hs:654-790)."""
    cfg = cardano_ledger_config(_params(name))
    got = []
    for i, pcfg in enumerate(cfg.per_era):
        if i == 0:
            assert isinstance(pcfg, ByronPartialLedgerConfig)
            t = pcfg.byron_trigger_hard_fork
        else:
            assert isinstance(pcfg, ShelleyPartialLedgerConfig) and pcfg.era == i
            t = pcfg.shelley_trigger_hard_fork
        if isinstance(t, TriggerHardForkAtVersion):
            got.append(f"V{t.major}")
        elif isinstance(t, TriggerHardForkAtEpoch):
            got.append(f"E{t.epoch}")
        else:
            assert isinstance(t, TriggerHardForkNotDuringThisExecution)
            got.append("N")
    assert got == kinds


def test_byron_era_params_refuses_k_zero() -> None:
    byron = _params("preview").byron_protocol_params.byron_genesis
    with pytest.raises(ValueError, match="NonZero"):
        byron_era_params(dataclasses.replace(byron, k=0))


def test_byron_version_trigger_needs_the_byron_ledger() -> None:
    pcfg = ByronPartialLedgerConfig(None, TriggerHardForkAtVersion(2))
    with pytest.raises(ByronLedgerNotDecoded):
        pcfg.single_era_transition(None, INIT_BOUND, object())  # type: ignore[arg-type]
    assert (
        ByronPartialLedgerConfig(None, TriggerHardForkAtEpoch(4)).single_era_transition(
            None,  # type: ignore[arg-type]
            INIT_BOUND,
            object(),
        )
        == 4
    )


# ---------------------------------------------------------------------------
# The ShelleyLedgerState codec envelope
# ---------------------------------------------------------------------------


def test_origin_tip_round_trips() -> None:
    st = dataclasses.replace(_conway_golden(), shelley_ledger_tip=None)
    data = encode_shelley_ledger_state(CardanoEra.CONWAY, st)
    assert data[:4] == bytes.fromhex("82028380")  # [2, [[], …
    assert decode_shelley_ledger_state(CardanoEra.CONWAY, data) == st


def _golden_bytes() -> bytes:
    return encode_shelley_ledger_state(CardanoEra.CONWAY, _conway_golden())


def test_unknown_version_is_rejected() -> None:
    data = bytearray(_golden_bytes())
    data[1] = 0x03
    with pytest.raises(DecoderError, match="UnknownVersion 3"):
        decode_shelley_ledger_state(CardanoEra.CONWAY, bytes(data))


def test_with_origin_of_two_is_an_unknown_tag() -> None:
    """cardano-binary ``decodeMaybe``: a list of 2 is ``DecoderErrorUnknownTag "Maybe" 2``."""
    data = bytearray(_golden_bytes())
    assert data[3] == 0x81
    data[3] = 0x82
    with pytest.raises(DecoderError):
        decode_shelley_ledger_state(CardanoEra.CONWAY, bytes(data))


def test_short_tip_hash_is_rejected() -> None:
    tip = ShelleyTip(1, 2, b"\x00" * 28)
    st = dataclasses.replace(_conway_golden(), shelley_ledger_tip=tip)
    with pytest.raises(DecoderError):
        decode_shelley_ledger_state(
            CardanoEra.CONWAY, encode_shelley_ledger_state(CardanoEra.CONWAY, st)
        )


def test_after_voting_must_be_a_word32() -> None:
    st = dataclasses.replace(
        _conway_golden(), shelley_ledger_transition=ShelleyTransitionInfo(2**32)
    )
    with pytest.raises(ValueError, match="Word32"):
        encode_shelley_ledger_state(CardanoEra.CONWAY, st)


def test_byron_has_no_shelley_ledger_state() -> None:
    with pytest.raises(ValueError, match="Shelley-based"):
        encode_shelley_ledger_state(CardanoEra.BYRON, _conway_golden())


# ---------------------------------------------------------------------------
# pparamsUpdate, shelleyTransition, singleEraTransition
# ---------------------------------------------------------------------------


def _with_definite_update(st: ShelleyLedgerState, major: int) -> ShelleyLedgerState:
    """The golden state with ``cgsFuturePParams = DefinitePParamsUpdate pp``, ``pp`` at ``major``."""
    from vibe.cardano.binary.decoder import VersionedDecoder

    gov = st.shelley_ledger_state.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    assert isinstance(gov, nes_codec.UndecodedGovState)
    d = VersionedDecoder(gov.raw, 9)
    assert d.decode_list_len() == 7
    terms = []
    for _ in range(7):
        _, raw = d.with_slice(lambda d: d.skip_term())
        terms.append(bytes(raw))
    cur = ConwayPParams.from_cbor(terms[3], 9)
    pp = dataclasses.replace(cur, cpp_protocol_version=ProtVer(major, 0))

    def definite_update(e: Encoder) -> None:  # Sum tag 1: DefinitePParamsUpdate
        e.encode_list_len(2)
        e.encode_word(1)
        pp.enc_cbor(e)

    terms[5] = serialize_encoding(Version(9), definite_update)
    raw = serialize_encoding(Version(9), lambda e: e.encode_list_len(7)) + b"".join(terms)
    utxo = dataclasses.replace(
        st.shelley_ledger_state.nes_es.es_l_state.ls_utxo_state,
        utxos_gov_state=nes_codec.UndecodedGovState(gov.owner, raw),
    )
    ls = dataclasses.replace(st.shelley_ledger_state.nes_es.es_l_state, ls_utxo_state=utxo)
    es = dataclasses.replace(st.shelley_ledger_state.nes_es, es_l_state=ls)
    return dataclasses.replace(
        st, shelley_ledger_state=dataclasses.replace(st.shelley_ledger_state, nes_es=es)
    )


def _conway_pcfg(trigger: object) -> ShelleyPartialLedgerConfig:
    params = _params("preview")
    cfg = cardano_ledger_config(params)
    base = cfg.per_era[CardanoEra.CONWAY]
    return dataclasses.replace(base, shelley_trigger_hard_fork=trigger)


def test_pparams_update_of_the_golden_is_no_update() -> None:
    st = _conway_golden()
    u = pparams_update(CardanoEra.CONWAY, st)
    assert u.pparams is None
    assert u.epoch == st.shelley_ledger_state.nes_el + 1


def test_shelley_transition_needs_the_version_and_k_blocks_after_voting() -> None:
    pcfg = _conway_pcfg(TriggerHardForkAtVersion(12))
    k = pcfg.shelley_ledger_config.shelley_ledger_genesis.sg_security_param
    st = _with_definite_update(_conway_golden(), 12)
    nes_el = st.shelley_ledger_state.nes_el
    deep = dataclasses.replace(st, shelley_ledger_transition=ShelleyTransitionInfo(k))
    shallow = dataclasses.replace(st, shelley_ledger_transition=ShelleyTransitionInfo(k - 1))
    assert shelley_transition(pcfg, 12, CardanoEra.CONWAY, deep) == nes_el + 1
    assert pcfg.single_era_transition(None, INIT_BOUND, deep) == nes_el + 1  # type: ignore[arg-type]
    assert shelley_transition(pcfg, 12, CardanoEra.CONWAY, shallow) is None
    # Another major version, or one mkVersion refuses, is no transition.
    assert shelley_transition(pcfg, 11, CardanoEra.CONWAY, deep) is None
    assert shelley_transition(pcfg, 14, CardanoEra.CONWAY, deep) is None
    other = dataclasses.replace(
        _with_definite_update(_conway_golden(), 11),
        shelley_ledger_transition=ShelleyTransitionInfo(k),
    )
    assert shelley_transition(pcfg, 12, CardanoEra.CONWAY, other) is None


def test_single_era_transition_by_trigger() -> None:
    st = _conway_golden()
    assert (
        _conway_pcfg(TriggerHardForkNotDuringThisExecution()).single_era_transition(
            None,  # type: ignore[arg-type]
            INIT_BOUND,
            st,
        )
        is None
    )
    assert (
        _conway_pcfg(TriggerHardForkAtEpoch(7)).single_era_transition(
            None,  # type: ignore[arg-type]
            INIT_BOUND,
            st,
        )
        == 7
    )


def test_pre_conway_version_trigger_needs_the_shelley_gov_state() -> None:
    """``ShelleyGovState`` has no typed decoder yet (docs/specs/gaps/consensus.md)."""
    params = _params("mainnet")
    pcfg = cardano_ledger_config(params).per_era[CardanoEra.BABBAGE]
    k = pcfg.shelley_ledger_config.shelley_ledger_genesis.sg_security_param
    st = dataclasses.replace(_conway_golden(), shelley_ledger_transition=ShelleyTransitionInfo(k))
    with pytest.raises(GovStateNotDecoded):
        shelley_transition(pcfg, 9, CardanoEra.BABBAGE, st)
