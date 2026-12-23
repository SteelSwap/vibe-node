"""The KES hot key against what Haskell's own ``HotKey`` does, call by call.

``tests/conformance/vectors/consensus/hotkey/hotkey.json`` was written by
``infra/ledger-oracle/hotkey-vectors`` (infra/ledger-oracle/README.md, "HotKey
vectors"): ouroboros-consensus 5.5.0.0 (cardano-node 11.2.4) built its hot keys
from the cardano-cli KES fixtures, through ``instantiatePraosCredentials`` (the
node's path for key files), ``mkHotKeyAtEvolution`` and ``mkEmptyHotKey``, and
recorded what every ``evolve``, ``sign``, ``getOCert``, ``kesStatus``,
``praosCheckCanForge``, ``forgePraosFields`` and ``finalize`` returned (or the
``error`` it raised) and the key's ``getInfo`` / ``isPoisoned`` /
``getOCertMaybe`` after it.

Here vibe replays the same calls on the same fixtures and must give the same
answers: the same ``KESInfo``, ``KESStatus``, ``UpdateInfo`` and
``KESEvolutionError`` constructors and fields, the same signature bytes at every
evolution (KES periods 0..63, the 31/32 tree boundary, ``maxKESEvolutions`` 0, 2,
62, 64 and 65), poisoning at the end period, the same error messages for a
poisoned key, and ``updateKES`` failing past the 64 periods of Sum6KES.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.protocol.abstract import SecurityParam
from vibe.cardano.consensus.protocol.hotkey import (
    AfterKESEnd,
    BeforeKESStart,
    HotKey,
    InKESRange,
    KESCouldNotEvolve,
    KESInfo,
    KESKeyAlreadyPoisoned,
    get_ocert,
    kes_absolute_period,
    kes_status,
    mk_empty_hot_key,
    mk_hot_key_at_evolution,
    sign,
)
from vibe.cardano.consensus.protocol.praos import (
    PraosCannotForgeKeyNotUsableYet,
    PraosConfig,
    PraosIsLeader,
    PraosParams,
    PraosToSign,
    forge_praos_fields,
    praos_check_can_forge,
)
from vibe.cardano.consensus.protocol.praos_common import (
    MaxMajorProtVer,
    PraosCanBeLeader,
    PraosCredentialsUnsound,
    instantiate_praos_credentials,
)
from vibe.cardano.crypto.kes import KesSecretKey, kes_update
from vibe.cardano.crypto.text_envelope import (
    decode_kes_signing_key,
    decode_operational_certificate,
    decode_stake_pool_verification_key,
    parse_text_envelope,
)
from vibe.cardano.crypto.vrf import CertifiedVRF, vrf_keypair_from_seed
from vibe.cardano.forge.api import Updated, UpdateFailed
from vibe.cardano.protocol.praos.header import OCert

pytestmark = pytest.mark.golden

REPO = Path(__file__).resolve().parents[4]
VECTORS = REPO / "tests/conformance/vectors/consensus/hotkey/hotkey.json"
CLI = Path(__file__).resolve().parents[1] / "crypto/fixtures/cardano-cli"

DOC: dict[str, Any] = json.loads(VECTORS.read_text())
SCENARIOS = DOC["scenarios"]


# ---------------------------------------------------------------------------
# Fixtures, read with vibe's own decoders
# ---------------------------------------------------------------------------


def _envelope(name: str):
    return parse_text_envelope((CLI / name).read_text())


def _sign_key() -> KesSecretKey:
    return decode_kes_signing_key(_envelope("throwaway.kes.skey"))


def _ocert(name: str) -> OCert:
    legacy = decode_operational_certificate(_envelope(name)).ocert
    return OCert(
        vk_hot=legacy.kes_vk,
        n=legacy.cert_count,
        kes_period=legacy.kes_period_start,
        sigma=legacy.cold_sig,
    )


def _w64(n: int) -> bytes:
    return n.to_bytes(8, "big")


def _ocert_bytes(o: OCert) -> bytes:
    return o.vk_hot + _w64(o.n) + _w64(o.kes_period) + o.sigma


def _mk_to_sign(t: PraosToSign) -> bytes:
    """The exporter's ``mkToSign``: every ``PraosToSign`` field, raw, in order."""
    res = t.praos_to_sign_vrf_res
    return (
        t.praos_to_sign_issuer_vk
        + t.praos_to_sign_vrf_vk
        + res.output
        + res.proof
        + _ocert_bytes(t.praos_to_sign_ocert)
    )


def _config(slots_per_kes_period: int) -> PraosConfig:
    # praosCheckCanForge reads only praosSlotsPerKESPeriod (Praos.hs:697-717); the
    # other fields are mainnet's, as in the exporter. ActiveSlotCoeff and EpochInfo
    # have no vibe type yet (m7.4.0a, m7.3.0b) and are never read here.
    params = PraosParams(
        praos_slots_per_kes_period=slots_per_kes_period,
        praos_leader_f=None,  # type: ignore[arg-type]
        praos_security_param=SecurityParam(2160),
        praos_max_kes_evo=62,
        praos_max_major_pv=MaxMajorProtVer(10),
        praos_randomness_stabilisation_window=172800,
    )
    return PraosConfig(praos_params=params, praos_epoch_info=None)  # type: ignore[arg-type]


def _can_be_leader() -> PraosCanBeLeader:
    _vk, vrf_sk = vrf_keypair_from_seed(bytes.fromhex(DOC["vrf"]["seed"]))
    return PraosCanBeLeader(
        praos_can_be_leader_cold_ver_key=decode_stake_pool_verification_key(
            _envelope("cold.vkey")
        ),
        praos_can_be_leader_sign_key_vrf=vrf_sk,
        praos_can_be_leader_credentials_source=PraosCredentialsUnsound(
            _ocert("throwaway.opcert"), _sign_key()
        ),
    )


def _is_leader() -> PraosIsLeader:
    vrf = DOC["vrf"]
    return PraosIsLeader(CertifiedVRF(bytes.fromhex(vrf["output"]), bytes.fromhex(vrf["proof"])))


# ---------------------------------------------------------------------------
# JSON forms (the exporter's)
# ---------------------------------------------------------------------------


def _info(i: KESInfo) -> dict[str, int]:
    return {
        "start_period": i.kes_start_period,
        "end_period": i.kes_end_period,
        "evolution": i.kes_evolution,
    }


def _ocert_j(o: OCert) -> dict[str, Any]:
    return {"vk_hot": o.vk_hot.hex(), "n": o.n, "kes_period": o.kes_period, "sigma": o.sigma.hex()}


def _upd(u: Any) -> dict[str, Any]:
    if isinstance(u, Updated):
        return {"tag": "Updated", "info": _info(u.updated)}
    assert isinstance(u, UpdateFailed)
    e = u.failed
    assert isinstance(e, KESCouldNotEvolve | KESKeyAlreadyPoisoned)
    return {
        "tag": "UpdateFailed",
        "error": {
            "tag": type(e).__name__,
            "info": _info(e.info),
            "target_period": e.target_period,
        },
    }


def _status(s: Any) -> dict[str, Any]:
    if isinstance(s, BeforeKESStart):
        return {
            "tag": "BeforeKESStart",
            "given_period": s.given_period,
            "start_period": s.start_period,
        }
    if isinstance(s, AfterKESEnd):
        return {"tag": "AfterKESEnd", "given_period": s.given_period, "end_period": s.end_period}
    assert isinstance(s, InKESRange)
    return {"tag": "InKESRange", "evolution": s.evolution}


def _snapshot(hk: HotKey) -> dict[str, Any]:
    ocert = hk.get_ocert_maybe()
    info = hk.get_info()
    return {
        "info": _info(info),
        "absolute_period": kes_absolute_period(info),
        "is_poisoned": hk.is_poisoned(),
        "ocert": None if ocert is None else _ocert_j(ocert),
    }


# ---------------------------------------------------------------------------
# Replaying a scenario
# ---------------------------------------------------------------------------


def _make(make: dict[str, Any]) -> HotKey:
    kind = make["kind"]
    max_evo = make["max_kes_evolutions"]
    if kind == "mkEmptyHotKey":
        return mk_empty_hot_key(max_evo)
    ocert = _ocert(make["opcert"])
    if kind == "instantiatePraosCredentials":
        return instantiate_praos_credentials(max_evo, PraosCredentialsUnsound(ocert, _sign_key()))
    assert kind == "mkHotKeyAtEvolution"
    sk = _sign_key()
    for t in range(make["evolution"]):
        evolved = kes_update(sk, t)
        assert evolved is not None
        sk = evolved
    return mk_hot_key_at_evolution(make["evolution"], ocert, sk, ocert.kes_period, max_evo)


def _run(hk: HotKey, call: dict[str, Any]) -> Any:
    op = call["op"]
    if op == "evolve":
        return _upd(hk.evolve(call["period"]))
    if op == "sign":
        return {"signature": sign(hk, bytes.fromhex(call["message"])).hex()}
    if op == "get_ocert":
        return {"ocert": _ocert_j(get_ocert(hk))}
    if op == "kes_status":
        return _status(kes_status(hk.get_info(), call["period"]))
    if op == "check_can_forge":
        r = praos_check_can_forge(
            _config(call["slots_per_kes_period"]), call["slot"], hk.get_info()
        )
        if r is None:
            return {"tag": "CanForge"}
        assert isinstance(r, PraosCannotForgeKeyNotUsableYet)
        return {
            "tag": "PraosCannotForgeKeyNotUsableYet",
            "current_kes_period": r.current_kes_period,
            "start_kes_period": r.start_kes_period,
        }
    if op == "forge_praos_fields":
        f = forge_praos_fields(hk, _can_be_leader(), _is_leader(), _mk_to_sign)
        return {"to_sign": f.praos_to_sign.hex(), "signature": f.praos_signature.hex()}
    assert op == "finalize"
    hk.finalize()
    return None


@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s["name"] for s in SCENARIOS])
def test_hot_key_agrees_with_haskell(scenario: dict[str, Any]) -> None:
    """Every call returns (or raises) what Haskell's did, and leaves the same state."""
    hk = _make(scenario["make"])
    for i, step in enumerate(scenario["steps"]):
        where = f"{scenario['name']} step {i}: {step['call']}"
        if "error" in step:
            with pytest.raises(RuntimeError) as exc:
                _run(hk, step["call"])
            assert str(exc.value) == step["error"], where
            if step["after"] is None:  # Haskell leaves an erased key behind: stop here
                assert i == len(scenario["steps"]) - 1, where
                return
        else:
            assert _run(hk, step["call"]) == step["result"], where
        assert _snapshot(hk) == step["after"], where


def test_vectors_cover_every_outcome() -> None:
    """The vectors exercise every constructor and error this module mirrors."""
    seen: set[str] = set()
    for s in SCENARIOS:
        for step in s["steps"]:
            r = step.get("result")
            if "error" in step:
                seen.add(step["error"])
            elif isinstance(r, dict):
                if "tag" in r:
                    seen.add(r["tag"])
                else:
                    seen.update(r)
                if r.get("tag") == "UpdateFailed":
                    seen.add(r["error"]["tag"])
    assert {
        "Updated",
        "UpdateFailed",
        "KESCouldNotEvolve",
        "KESKeyAlreadyPoisoned",
        "BeforeKESStart",
        "InKESRange",
        "AfterKESEnd",
        "CanForge",
        "PraosCannotForgeKeyNotUsableYet",
        "signature",
        "ocert",
        "to_sign",
        "trying to sign with a poisoned key",
        "trying to read OpCert for poisoned key",
        "Could not update KES key",
    } <= seen


def test_fixture_decoding_matches_haskell() -> None:
    """The opcerts, the cold key and the VRF key decode exactly as the exporter read them."""
    for name, expected in DOC["opcerts"].items():
        assert _ocert_j(_ocert(name)) == expected
    assert decode_stake_pool_verification_key(_envelope("cold.vkey")).hex() == DOC["cold_vk"]
    vk, sk = vrf_keypair_from_seed(bytes.fromhex(DOC["vrf"]["seed"]))
    assert (vk.hex(), sk.hex()) == (DOC["vrf"]["ver_key"], DOC["vrf"]["sign_key"])
