"""The ``FromJSON`` ports for the genesis injection payloads (m7.4.18).

Each case names the Haskell instance (cardano-ledger 8af7a3a9) whose message
or field order it checks; the messages are the ``fail`` texts in those
instances. aeson's own wrapping (``withObject``, ``.:``) is
:mod:`vibe.cardano.ledger.core._aeson`'s, measured in m7.3.7.
"""

from __future__ import annotations

from decimal import Decimal
from fractions import Fraction
from ipaddress import IPv4Address

import pytest

from vibe.cardano.ledger.core import _aeson as a
from vibe.cardano.ledger.core import _ledger_json as j
from vibe.cardano.ledger.core.base_types import Network
from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.core.credential import (
    is_key_hash_obj,
    is_script_hash_obj,
    key_hash_obj,
    script_hash_obj,
)
from vibe.cardano.ledger.core.state.stake_pool import MultiHostName, SingleHostAddr
from vibe.cardano.ledger.eras.conway._genesis_json import delegatee_from_json
from vibe.cardano.ledger.eras.conway.tx_cert import (
    DelegStake,
    DelegStakeVote,
    DRepAlwaysAbstain,
    DRepAlwaysNoConfidence,
    DRepKeyHash,
    DRepScriptHash,
)

pytestmark = pytest.mark.unit

H28 = "11" * 28
H32 = "22" * 32


def _err(parse, v) -> str:  # type: ignore[no-untyped-def]
    with pytest.raises(a.JsonParseError) as e:
        parse(v)
    return a.format_error(e.value)


def _pool(**over: object) -> dict[str, object]:
    p: dict[str, object] = {
        "poolId": H28,
        "vrf": H32,
        "pledge": 1,
        "cost": 2,
        "margin": Decimal("0.5"),  # aeson numbers: _aeson.loads gives Decimal
        "accountAddress": {"network": "Testnet", "credential": {"keyHash": H28}},
        "owners": [H28],
        "relays": [],
        "metadata": None,
    }
    p.update(over)
    return p


def test_credential_key_forms() -> None:
    """``parseCredential`` (Credential.hs:173-190)."""
    assert j.parse_credential_key("keyHash-" + H28) == key_hash_obj(bytes.fromhex(H28))  # type: ignore[arg-type]
    assert j.parse_credential_key("scriptHash-" + H28) == script_hash_obj(bytes.fromhex(H28))  # type: ignore[arg-type]
    with pytest.raises(a.JsonParseError, match=r'^Invalid hash: "zz"$'):
        j.parse_credential_key("keyHash-zz")
    with pytest.raises(a.JsonParseError, match=r'^Invalid credential: "keyHash"$'):
        j.parse_credential_key("keyHash")


def test_credential_object_forms() -> None:
    """``parseJSON :: Credential`` (Credential.hs:159-165): both spellings of each key."""
    for key in ("keyHash", "key hash"):
        assert is_key_hash_obj(j.parse_credential({key: H28}))
    for key in ("scriptHash", "script hash"):
        assert is_script_hash_obj(j.parse_credential({key: H28}))
    assert _err(j.parse_credential, {"other": H28}) == "Error in $: empty"


def test_drep_text_forms() -> None:
    """``parseDRep`` (DRep.hs:148-155)."""
    assert j.parse_drep("drep-alwaysAbstain") == DRepAlwaysAbstain()
    assert j.parse_drep("drep-alwaysNoConfidence") == DRepAlwaysNoConfidence()
    assert j.parse_drep("drep-keyHash-" + H28) == DRepKeyHash(bytes.fromhex(H28))  # type: ignore[arg-type]
    assert j.parse_drep("drep-scriptHash-" + H28) == DRepScriptHash(bytes.fromhex(H28))  # type: ignore[arg-type]
    with pytest.raises(a.JsonParseError, match=r'^Invalid DRep: "drop-alwaysAbstain"$'):
        j.parse_drep("drop-alwaysAbstain")
    with pytest.raises(a.JsonParseError, match=r"^Invalid DRep: "):
        j.parse_drep("drep--keyHash-" + H28)


def test_delegatee() -> None:
    """``parseJSON :: Delegatee`` (Conway TxCert.hs:401-409); ``kind`` is ignored."""
    pool = bytes.fromhex(H28)
    assert delegatee_from_json({"poolId": H28, "kind": "x"}) == DelegStake(pool)  # type: ignore[arg-type]
    assert delegatee_from_json({"poolId": H28, "dRep": "drep-alwaysAbstain"}) == DelegStakeVote(
        pool,  # type: ignore[arg-type]
        DRepAlwaysAbstain(),
    )
    assert (
        _err(delegatee_from_json, {"kind": "DelegVote"})
        == "Error in $: Object does not contain a dRep or a poolId field"
    )


def test_drep_state() -> None:
    """``parseJSON :: DRepState`` (DRep.hs:213-221): ``anchor`` optional, delegators empty."""
    s = j.parse_drep_state({"expiry": 5, "deposit": 7})
    assert (s.drep_expiry, s.drep_anchor, s.drep_deposit, s.drep_delegs) == (
        5,
        None,
        CompactCoin(7),
        frozenset(),
    )
    s2 = j.parse_drep_state({"expiry": 5, "deposit": 7, "anchor": {"url": "u", "dataHash": H32}})
    assert s2.drep_anchor is not None and s2.drep_anchor.url == "u"
    assert _err(j.parse_drep_state, {"deposit": 7}) == 'Error in $: key "expiry" not found'


def test_stake_pool_params_fields_and_legacy_names() -> None:
    """``parseJSON :: StakePoolParams`` (StakePool.hs:589-604)."""
    p = j.parse_stake_pool_params(_pool())
    assert p.spp_margin.unbound_rational() == Fraction(1, 2)
    assert p.spp_account_address.network_id == int(Network.TESTNET)
    assert p.spp_bls_key is None and p.spp_metadata is None
    legacy = _pool(publicKey=H28, rewardAccount=_pool()["accountAddress"])
    del legacy["poolId"], legacy["accountAddress"]
    assert j.parse_stake_pool_params(legacy) == p
    # metadata is ``.:``: a missing key fails, ``null`` is SNothing.
    no_meta = _pool()
    del no_meta["metadata"]
    assert _err(j.parse_stake_pool_params, no_meta) == 'Error in $: key "metadata" not found'


def test_relays() -> None:
    """``parseJSON :: StakePoolRelay`` (StakePool.hs:374-394)."""
    p = j.parse_stake_pool_params(
        _pool(
            relays=[
                {"single host address": {"IPv4": "1.2.3.4", "port": 3001}},
                {"multi host name": {"dnsName": "relays.example"}},
            ]
        )
    )
    a0, a1 = p.spp_relays
    assert isinstance(a0, SingleHostAddr) and a0.ipv4 == IPv4Address("1.2.3.4") and a0.ipv6 is None
    assert isinstance(a1, MultiHostName) and a1.dns_name.text == "relays.example"
    assert _err(j.parse_stake_pool_params, _pool(relays=[{"bogus": {}}])).endswith(": empty")


def test_pool_metadata_hash() -> None:
    """``parseJsonBase16`` (StakePool.hs:352-358)."""
    p = j.parse_stake_pool_params(_pool(metadata={"url": "x", "hash": "00ff"}))
    assert p.spp_metadata is not None and p.spp_metadata.pm_hash == b"\x00\xff"
    msg = _err(j.parse_stake_pool_params, _pool(metadata={"url": "x", "hash": "é"}))
    assert msg.endswith('Supplied text contains non-ASCII characters: "\\233"')


def test_bls_key_sizes() -> None:
    """``parseJSON :: BlsKey`` (StakePool.hs:502-515): a G2 key, a G1 proof, both checked
    as points (``rawDecodeFixedSized``); all-zero bytes are not a compressed point.
    """
    import pyblst

    g2 = pyblst.BlstP2Element().hash_to_group(b"y", b"").compress().hex()
    g1 = pyblst.BlstP1Element().hash_to_group(b"x", b"").compress().hex()
    ok = {"blsPubKey": g2, "blsPossessionProof": g1}
    p = j.parse_stake_pool_params(_pool(blsKey=ok))
    assert p.spp_bls_key is not None and len(p.spp_bls_key.bls_pub_key) == 96
    bad = {"blsPubKey": g2[:-2], "blsPossessionProof": g1}
    assert _err(j.parse_stake_pool_params, _pool(blsKey=bad)).endswith("Invalid hex for BlsPubKey")
    zeros = {"blsPubKey": "00" * 96, "blsPossessionProof": g1}
    assert _err(j.parse_stake_pool_params, _pool(blsKey=zeros)).endswith(
        "Invalid hex for BlsPubKey"
    )
    bad2 = {"blsPubKey": g2, "blsPossessionProof": "zz"}
    assert _err(j.parse_stake_pool_params, _pool(blsKey=bad2)).endswith(
        "Invalid hex for PossessionProof"
    )
