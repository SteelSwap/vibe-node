"""The Haskell test examples the cardano-ledger-api query goldens are built from, transcribed.

Every value cites the cardano-ledger 8af7a3a9 line it transcribes:

* ``S`` = vendor/cardano-ledger/eras/shelley/impl/testlib/Test/Cardano/Ledger/Shelley/Examples.hs
* ``C`` = vendor/cardano-ledger/eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/Examples.hs
* ``U`` = vendor/cardano-ledger/libs/cardano-ledger-core/testlib/Test/Cardano/Ledger/Core/Utils.hs
* ``R`` = vendor/cardano-ledger/libs/cardano-ledger-binary/testlib/Test/Cardano/Ledger/Binary/Random.hs

Two leaves are read from the golden bytes instead, through the M7.4.2 parameter codecs
(whose byte-exactness ``tests/ledger/eras/test_conway_pparams.py`` checks):
``examplePParams`` (C:348-383) and ``exampleConwayOnwardsEraPParamsUpdate`` (C:385-424).
Both carry ``testingCostModels [PlutusV1, PlutusV2]`` and ``zeroTestingCostModelV3``, which
are plutus-ledger-api's ``costModelParamsForTesting`` tables
(vendor/cardano-ledger/libs/cardano-ledger-core/testlib/Test/Cardano/Ledger/Plutus.hs:93-118);
the scalar fields Examples.hs sets are checked against the transcription in the tests.
"""

from __future__ import annotations

import hashlib
from fractions import Fraction
from ipaddress import IPv4Address, IPv6Address
from pathlib import Path

from vibe.cardano.binary.decoder import VersionedDecoder, decode_full, decode_list
from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.core_types import Credential, KeyHash, ScriptHash, TxId, VRFVerKeyHash
from vibe.cardano.crypto.dsign import ed25519_derive_vk, gen_key_dsign
from vibe.cardano.ledger.core.address import AccountAddress, AccountId
from vibe.cardano.ledger.core.base_types import DnsName, NonZero, Port, UnitInterval, Url
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.credential import key_hash_obj, script_hash_obj
from vibe.cardano.ledger.core.state.pool_distr import IndividualPoolStake, PoolDistr
from vibe.cardano.ledger.core.state.stake_pool import (
    MultiHostName,
    PoolMetadata,
    SingleHostAddr,
    SingleHostName,
    StakePoolParams,
)
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    Anchor,
    Constitution,
    GovActionId,
    HardForkInitiation,
    InfoAction,
    NewConstitution,
    NoConfidence,
    ParameterChange,
    ProposalProcedure,
    TreasuryWithdrawals,
    UpdateCommittee,
)
from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams, PParamsUpdate

REPO = Path(__file__).resolve().parents[5]
QUERIES = REPO / "vendor/cardano-ledger/libs/cardano-ledger-api/golden/conway/cbor"

TESTNET = 0


def _enc_int(n: int) -> bytes:
    e = Encoder(Version(2))
    e.encode_integer(n)
    return e.result()


def mk_dummy_hash(n: int, size: int) -> bytes:
    """``mkDummyHash = coerce . hashWithEncoder @h shelleyProtVer encCBOR`` (R:49-50): the
    Blake2b hash of the CBOR of the ``Int``.
    """
    return hashlib.blake2b(_enc_int(n), digest_size=size).digest()


def mk_key_hash(n: int) -> KeyHash:
    """``mkKeyHash = KeyHash . mkDummyHash @ADDRHASH`` (S:570-571): Blake2b-224."""
    return KeyHash(mk_dummy_hash(n, 28))


def mk_script_hash(n: int) -> ScriptHash:
    """``mkScriptHash = ScriptHash . mkDummyHash @ADDRHASH`` (S:573-574)."""
    return ScriptHash(mk_dummy_hash(n, 28))


def mk_dummy_safe_hash(n: int) -> bytes:
    """``mkDummySafeHash = unsafeMakeSafeHash . mkDummyHash @HASH`` (U:54-55): Blake2b-256."""
    return mk_dummy_hash(n, 32)


def key(n: int) -> Credential:
    """``KeyHashObj (mkKeyHash n)``."""
    return key_hash_obj(mk_key_hash(n))


def script(n: int) -> Credential:
    """``ScriptHashObj (mkScriptHash n)``."""
    return script_hash_obj(mk_script_hash(n))


def _dsign_key_hash(byte: int) -> KeyHash:
    """``hashKey $ vKey $ mkDSIGNKeyPair byte`` (S:560-568): the Ed25519 key from a seed of
    ``seedSizeDSIGN`` (32) copies of ``byte``, hashed with Blake2b-224.
    """
    vk = ed25519_derive_vk(gen_key_dsign(bytes([byte]) * 32))
    return KeyHash(hashlib.blake2b(bytes(vk), digest_size=28).digest())


def unit(n: int, d: int) -> UnitInterval:
    r = UnitInterval.bound_rational(Fraction(n, d))
    assert r is not None
    return r


#: ``exampleAnchor`` (C:232-237).
EXAMPLE_ANCHOR = Anchor("https://example.com", mk_dummy_safe_hash(0))

#: ``exampleVrfVerKeyHash`` (S:517-518).
EXAMPLE_VRF = VRFVerKeyHash(
    bytes.fromhex("c5e21ab1c9f6022d81c3b25e3436cb7f1df77f9652ae3e1310c28e621dd87b4c")
)

#: ``exampleStakeKey = mkDSIGNKeyPair 1`` (S:523-524), hashed.
EXAMPLE_STAKE_KEY_HASH = _dsign_key_hash(1)

#: ``exampleAccountAddress = AccountAddress Testnet (AccountId (keyToCredential exampleStakeKey))``
#: (S:520-521).
EXAMPLE_ACCOUNT_ADDRESS = AccountAddress(TESTNET, AccountId(key_hash_obj(EXAMPLE_STAKE_KEY_HASH)))


def _ipv6(groups: list[int]) -> IPv6Address:
    """``toIPv6 [g0, .., g7]``: eight 16-bit groups."""
    return IPv6Address(b"".join(g.to_bytes(2, "big") for g in groups))


#: ``exampleStakePoolParams`` (S:483-515): ``sppId = hashKey $ vKey $ mkDSIGNKeyPair 1``.
EXAMPLE_STAKE_POOL_PARAMS = StakePoolParams(
    spp_id=_dsign_key_hash(1),
    spp_vrf=EXAMPLE_VRF,
    spp_bls_key=None,
    spp_pledge=Coin(1),
    spp_cost=Coin(5),
    spp_margin=unit(1, 10),  # unsafeBoundRational 0.1
    spp_account_address=EXAMPLE_ACCOUNT_ADDRESS,
    spp_owners=frozenset({EXAMPLE_STAKE_KEY_HASH}),
    spp_relays=(
        SingleHostAddr(
            Port(3000),
            IPv4Address(bytes([127, 0, 0, 1])),
            _ipv6([0x2001, 0xDB8, 0, 0, 0, 0, 0, 1]),
        ),
        SingleHostName(Port(3001), DnsName("relay.example.com")),
        MultiHostName(DnsName("relay.example.com")),
    ),
    spp_metadata=PoolMetadata(Url("consensus.pool"), b"{}"),
)

#: ``examplePoolDistr`` (S:276-288).
EXAMPLE_POOL_DISTR = PoolDistr(
    {mk_key_hash(1): IndividualPoolStake(Fraction(1), CompactCoin(1), EXAMPLE_VRF, None)},
    NonZero(Coin(1)),
)

#: ``exampleGovActionId`` (C:257-262).
EXAMPLE_GOV_ACTION_ID = GovActionId(TxId(mk_dummy_safe_hash(1)), 0)

#: ``AccountAddress Testnet (AccountId (KeyHashObj (mkKeyHash 0)))``, the return address
#: of every example proposal but one (C:264-346).
_RETURN_0 = AccountAddress(TESTNET, AccountId(key(0)))


def _proposal(gov_action: object, deposit: int = 1_000_000_000) -> ProposalProcedure:
    return ProposalProcedure(deposit, _RETURN_0, gov_action, EXAMPLE_ANCHOR)  # type: ignore[arg-type]


#: ``exampleProposalProcedure`` (C:264-271).
EXAMPLE_PROPOSAL_PROCEDURE = _proposal(InfoAction())


def example_proposal_procedure_parameter_change(ppu: PParamsUpdate) -> ProposalProcedure:
    """``exampleProposalProcedureParameterChange`` (C:273-284): ``ppu`` is
    ``exampleConwayOnwardsEraPParamsUpdate & ppuMaxBBSizeL .~ SJust 65536``.
    """
    return _proposal(ParameterChange(EXAMPLE_GOV_ACTION_ID, ppu, mk_script_hash(1)))


#: ``exampleProposalProcedureHardForkInitiation`` (C:286-296).
EXAMPLE_PROPOSAL_PROCEDURE_HARD_FORK = _proposal(
    HardForkInitiation(EXAMPLE_GOV_ACTION_ID, (10, 0))
)

#: ``exampleProposalProcedureTreasuryWithdrawals`` (C:298-308).
EXAMPLE_PROPOSAL_PROCEDURE_TREASURY = _proposal(
    TreasuryWithdrawals({_RETURN_0: 1_000_000_000}, mk_script_hash(2))
)

#: ``exampleProposalProcedureNoConfidence`` (C:310-317).
EXAMPLE_PROPOSAL_PROCEDURE_NO_CONFIDENCE = _proposal(NoConfidence(EXAMPLE_GOV_ACTION_ID))

#: ``exampleProposalProcedureUpdateCommittee`` (C:319-331): deposit 500 ADA, return address
#: ``mkKeyHash 1``, threshold ``3 %! 5``.
EXAMPLE_PROPOSAL_PROCEDURE_UPDATE_COMMITTEE = ProposalProcedure(
    500_000_000,
    AccountAddress(TESTNET, AccountId(key(1))),
    UpdateCommittee(EXAMPLE_GOV_ACTION_ID, frozenset(), {key(12): 10}, Fraction(3, 5)),
    EXAMPLE_ANCHOR,
)

#: ``exampleProposalProcedureNewConstitution`` (C:333-346).
EXAMPLE_PROPOSAL_PROCEDURE_NEW_CONSTITUTION = _proposal(
    NewConstitution(EXAMPLE_GOV_ACTION_ID, Constitution(EXAMPLE_ANCHOR, mk_script_hash(3)))
)


# ---------------------------------------------------------------------------
# The two leaves read from the goldens
# ---------------------------------------------------------------------------


def example_pparams() -> ConwayPParams:
    """``examplePParams = exampleConwayOnwardsEraPParams`` (C:348-383; Conway/Era.hs:77):
    the second ``queryCurrentPParamsExamples`` entry of the golden.
    """
    data = (QUERIES / "queryCurrentPParams.cbor").read_bytes()
    pps = decode_full(11, "[PParams]", lambda d: decode_list(d, ConwayPParams.decode), data)
    return pps[1]


def example_pparams_update_max_bb_size() -> PParamsUpdate:
    """``exampleConwayOnwardsEraPParamsUpdate & ppuMaxBBSizeL .~ SJust 65536`` (C:280): the
    ``ParameterChange`` update of the seventh proposal in the second ``queryProposals``
    example (Examples.hs:610-618), read from its golden.

    Path: ``[[], [gas_1 .. gas_7]]``; a ``GovActionState`` is 7 fields, the procedure is
    the fifth; a procedure is ``[deposit, address, action, anchor]``; ``ParameterChange``
    is ``[0, prev, ppu, guardrail]``.
    """
    data = (QUERIES / "queryProposals.cbor").read_bytes()
    d = VersionedDecoder(data, 11)
    assert d.decode_list_len() == 2
    d.skip_term()
    assert d.decode_list_len() == 7
    for _ in range(6):
        d.skip_term()
    assert d.decode_list_len() == 7
    for _ in range(4):
        d.skip_term()
    assert d.decode_list_len() == 4
    d.skip_term()
    d.skip_term()
    assert d.decode_list_len() == 4
    assert d.decode_word() == 0
    d.skip_term()
    return PParamsUpdate.decode(d)
