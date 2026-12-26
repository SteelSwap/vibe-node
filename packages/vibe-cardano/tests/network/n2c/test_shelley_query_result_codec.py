"""The Shelley ``BlockQuery`` result codec against the Haskell node (m7.8.13a).

Haskell, at the cardano-node 11.2.4 pins:

* ``encodeShelleyResult``/``decodeShelleyResult`` and ``genesisConfigEnDecoding``
  (ouroboros-consensus 88ae3dbc, ``S`` =
  ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Query.hs:891-999),
  ``NonMyopicMemberRewards`` (S:110-117);
* ``encodeShelleyGenesisNoExtraConfig``/``decodeShelleyGenesisNoExtraConfig``
  (``…/Shelley/Ledger/Query/LegacyShelleyGenesis.hs:23-95``) and
  ``compactGenesis`` (``…/Shelley/Ledger/Config.hs:140-147``).

Positive evidence: every vendored Shelley-era ``Result_*`` golden, the 60
``cardano/QueryVersion3/CardanoNodeToClientVersion19`` ones (inside the hard
fork ``[result]`` envelope) and the 10 bare
``shelley/QueryVersion3/ShelleyNodeToClientVersion15`` ones, decodes to the
example value of ``Test.Consensus.Shelley.Examples`` (S-Examples, ``ouroboros-consensus-cardano/
src/unstable-shelley-testlib/Test/Consensus/Shelley/Examples.hs:137-191``)
rebuilt here from the Haskell sources, never read back from a golden, and
re-encodes to it byte for byte. The ledger examples are cardano-ledger
8af7a3a9 ``eras/shelley/impl/testlib/Test/Cardano/Ledger/Shelley/Examples.hs``
(L-Examples). The negative cases are the decoders' Haskell branches and texts.
"""

from __future__ import annotations

import dataclasses
import hashlib
from fractions import Fraction
from ipaddress import IPv4Address
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder, decode_full
from vibe.cardano.binary.decoding import (
    ERA_PROT_VER_LOW,
    MAX_VERSION,
    MIN_VERSION,
    DecoderErrorCanonicityViolation,
    DecoderErrorCustom,
    DecoderErrorDeserialiseFailure,
    DecoderErrorSizeMismatch,
)
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, era_name
from vibe.cardano.consensus.hardfork.cardano.node_to_client_versions import (
    CARDANO_NODE_TO_CLIENT_VERSION_19,
)
from vibe.cardano.consensus.hardfork.combinator import serialise_query_result as hfr
from vibe.cardano.consensus.ledger import query as q
from vibe.cardano.consensus.ledger.query_result import UTCTime
from vibe.cardano.consensus.protocol.praos_common import MaxMajorProtVer
from vibe.cardano.consensus.shelley import legacy_shelley_genesis as lsg
from vibe.cardano.consensus.shelley import query as sq
from vibe.cardano.consensus.shelley import query_result as sqr
from vibe.cardano.consensus.shelley.network_protocol_version import ShelleyNodeToClientVersion
from vibe.cardano.core_types import KeyHash, VRFVerKeyHash
from vibe.cardano.ledger.core.base_types import (
    Network,
    NonZero,
    PositiveUnitInterval,
)
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.credential import key_hash_obj, script_hash_obj
from vibe.cardano.ledger.core.keys import GenDelegPair
from vibe.cardano.ledger.core.state.pool_distr import IndividualPoolStake, PoolDistr
from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
from vibe.cardano.ledger.eras.shelley.genesis import (
    NoInjection,
    NominalDiffTimeMicro,
    ShelleyExtraConfig,
    ShelleyGenesis,
    ShelleyGenesisStaking,
)
from vibe.cardano.ledger.eras.shelley.governance import ERA_GOV
from vibe.cardano.ledger.eras.shelley.pparams import ShelleyPParams
from vibe.cardano.network.block import ORIGIN, Point
from vibe.cardano.network.peer_selection import relay_access_point as rap
from vibe.cardano.network.peer_selection.ledger_peers import type as lpt
from vibe.cardano.protocol.praos.header import decode_header, header_hash
from vibe.cardano.protocol.tpraos.header import bh_hash, decode_bheader

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[5]
GOLDEN = ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden"
CARDANO_N2C = GOLDEN / "cardano/QueryVersion3/CardanoNodeToClientVersion19"
SHELLEY_N2C = GOLDEN / "shelley/QueryVersion3/ShelleyNodeToClientVersion15"
CARDANO_DISK = GOLDEN / "cardano/disk"

V15 = ShelleyNodeToClientVersion.ShelleyNodeToClientVersion15
V19 = CARDANO_NODE_TO_CLIENT_VERSION_19
SHELLEY_ERAS = tuple(CardanoEra(i) for i in range(CardanoEra.SHELLEY, CardanoEra.CONWAY + 1))


def _read(path: Path) -> bytes:
    if not path.is_file():
        pytest.skip(f"{path.relative_to(ROOT)} missing: git submodule update --init vendor/...")
    return path.read_bytes()


def _decode(data: bytes, era: CardanoEra, query: object) -> object:
    return decode_full(
        MIN_VERSION,
        "Result",
        lambda d: sqr.decode_shelley_result(d, V15, era, query),  # type: ignore[arg-type]
        data,
    )


def _encode(era: CardanoEra, query: object, result: object) -> bytes:
    return sqr.encode_shelley_result(V15, era, query, result)  # type: ignore[arg-type]


def _fail_message(excinfo: pytest.ExceptionInfo[BaseException]) -> str:
    err = excinfo.value
    assert isinstance(err, DecoderErrorDeserialiseFailure), err
    return err.message


# ---------------------------------------------------------------------------
# The example values, rebuilt from the Haskell sources
# ---------------------------------------------------------------------------


def _mk_dummy_hash28(n: int) -> bytes:
    """``mkDummyHash n``: Blake2b-224 of ``encCBOR n`` at ``shelleyProtVer``.

    cardano-ledger libs/cardano-ledger-binary/testlib/Test/Cardano/Ledger/Binary/Random.hs:49-50;
    ``mkKeyHash``/``mkScriptHash`` wrap it (L-Examples:570-574).
    """
    e = Encoder(2)  # type: ignore[arg-type]
    e.encode_int(n)
    return hashlib.blake2b(e.result(), digest_size=28).digest()


H1, H2, H3 = (_mk_dummy_hash28(i) for i in (1, 2, 3))

# exampleNonMyopicRewards (L-Examples:292-299).
NON_MYOPIC = sqr.NonMyopicMemberRewards(
    {
        Coin(100): {KeyHash(H2): Coin(3)},
        script_hash_obj(H1): {},
        key_hash_obj(H2): {KeyHash(H3): Coin(9)},
    }
)

# examplePoolDistr (L-Examples:276-290): pool mkKeyHash 1, stake 1, CompactCoin 1,
# exampleVrfVerKeyHash (L-Examples:517-518), no BLS key; total knownNonZeroCoin @1.
EXAMPLE_VRF = VRFVerKeyHash(
    bytes.fromhex("c5e21ab1c9f6022d81c3b25e3436cb7f1df77f9652ae3e1310c28e621dd87b4c")
)
POOL_DISTR = PoolDistr(
    {KeyHash(H1): IndividualPoolStake(Fraction(1), CompactCoin(1), EXAMPLE_VRF, None)},
    NonZero(Coin(1)),
)

# compactGenesis testShelleyGenesis (L-Examples:301-321; testGlobals,
# libs/cardano-ledger-core/testlib/Test/Cardano/Ledger/Core/Utils.hs:39-52): start
# 2020-05-14 (day 135 of a leap year) at midnight, magic 0, Testnet, f = 0.9, k = 10,
# epochInfoSize = 100, 20 slots per KES period, 10 KES evolutions, 2 s slots, quorum 5,
# 45 * 10^15 lovelace, emptyPParams @ShelleyEra, no delegates, funds or staking.
EMPTY_STAKING = lsg.ShelleyGenesisStaking((), ())
GENESIS = lsg.CompactGenesis(
    sg_system_start=UTCTime(2020, 135, 0),
    sg_network_magic=0,
    sg_network_id=Network.TESTNET,
    sg_active_slots_coeff=PositiveUnitInterval.bound_rational(Fraction(9, 10)),  # type: ignore[arg-type]
    sg_security_param=10,
    sg_epoch_length=100,
    sg_slots_per_kes_period=20,
    sg_max_kes_evolutions=10,
    sg_slot_length=NominalDiffTimeMicro(2_000_000),
    sg_update_quorum=5,
    sg_max_lovelace_supply=45 * 10**15,
    sg_protocol_params=ShelleyPParams.empty(2),
    sg_gen_delegs={},
    sg_initial_funds=(),
    sg_staking=EMPTY_STAKING,
)

# Shelley/Examples.hs:150-185 (the three snapshots).
SNAPSHOT_POINT = Point(slot=42, hash=b"<BLOCK HASH, padded to 32 bytes>")
SNAPSHOT_RELAYS = (rap.LedgerRelayAccessAddress(IPv4Address("1.1.1.1"), 1234),)
NINE_TENTHS = Fraction(9, 10)
BIG_SNAPSHOT = lpt.LedgerBigPeerSnapshotV23(
    SNAPSHOT_POINT,
    42,
    ((lpt.AccPoolStake(NINE_TENTHS), (lpt.PoolStake(NINE_TENTHS), SNAPSHOT_RELAYS)),),
)
ALL_SNAPSHOT = lpt.LedgerAllPeerSnapshotV23(
    SNAPSHOT_POINT, 42, ((lpt.PoolStake(NINE_TENTHS), SNAPSHOT_RELAYS),)
)
ORIGIN_SNAPSHOT = lpt.LedgerBigPeerSnapshotV23(ORIGIN, 42, ())


def _example_block_point(era: CardanoEra) -> Point:
    """``blockPoint blk`` of the era's example block (S-Examples:119, 140).

    The hash is vibe's header hash (Blake2b-256 of the header's original
    bytes, ``bhHash``/``headerHash``) of the header inside the
    ``cardano/disk/Block_<Era>`` golden, which is ``encodeDisk`` of the same
    ``blk``; the slot is the header's.
    """
    data = _read(CARDANO_DISK / f"Block_{era_name(era)}")
    praos = era >= CardanoEra.BABBAGE
    d = VersionedDecoder(data, MIN_VERSION)
    d.decode_list_len_of(2)
    assert d.decode_word() == era + 1  # the disk envelope's era tag (Byron EBB is 0)
    d.decode_list_len()
    header = d.enforce_decoder_version(
        ERA_PROT_VER_LOW[era_name(era)], decode_header if praos else decode_bheader
    )
    digest = header_hash(header) if praos else bh_hash(header)  # type: ignore[arg-type]
    return Point(slot=header.body.slot_no, hash=bytes(digest))


def _empty_pparams(era: CardanoEra) -> object:
    """``lePParams = def`` = ``emptyPParams @era`` (L-Examples:178)."""
    if era == CardanoEra.CONWAY:
        return ConwayPParams.empty()
    return ERA_GOV[era_name(era)].empty_pparams()


def _examples(era: CardanoEra) -> dict[str, tuple[object, object]]:
    """S-Examples:137-191: label -> (query, result)."""
    big = sq.LedgerPeersKind.BigLedgerPeers
    return {
        "LedgerTip": (sq.GetLedgerTip(), _example_block_point(era)),
        "EpochNo": (sq.GetEpochNo(), 10),
        "EmptyPParams": (sq.GetCurrentPParams(), _empty_pparams(era)),
        "NonMyopicMemberRewards": (sq.GetNonMyopicMemberRewards(frozenset()), NON_MYOPIC),
        "GenesisConfig": (sq.GetGenesisConfig(), GENESIS),
        "GetBigLedgerPeerSnapshot": (sq.GetLedgerPeerSnapshot(big), BIG_SNAPSHOT),
        "GetAllLedgerPeerSnapshot": (
            sq.GetLedgerPeerSnapshot(sq.LedgerPeersKind.AllLedgerPeers),
            ALL_SNAPSHOT,
        ),
        "GetBigLedgerPeerSnapshotAtOrigin": (sq.GetLedgerPeerSnapshot(big), ORIGIN_SNAPSHOT),
        "StakeDistribution2": (sq.GetStakeDistribution2(), POOL_DISTR),
        # MaxMajorProtVer (maxBound @SL.Version) (S-Examples:187-190; Version.hs:63, 69-71).
        "MaxMajorProtocolVersion": (sq.GetMaxMajorProtocolVersion(), MaxMajorProtVer(MAX_VERSION)),
    }


LABELS = (
    "LedgerTip",
    "EpochNo",
    "EmptyPParams",
    "NonMyopicMemberRewards",
    "GenesisConfig",
    "GetBigLedgerPeerSnapshot",
    "GetAllLedgerPeerSnapshot",
    "GetBigLedgerPeerSnapshotAtOrigin",
    "StakeDistribution2",
    "MaxMajorProtocolVersion",
)


# ---------------------------------------------------------------------------
# A. The goldens decode to the examples and re-encode byte for byte
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("label", LABELS)
@pytest.mark.parametrize("era", SHELLEY_ERAS, ids=lambda e: era_name(e))
def test_cardano_golden_is_the_example(era: CardanoEra, label: str) -> None:
    """``Result_<Era>_<Label>``: ``[result]`` at ``CardanoNodeToClientVersion19`` (Golden.hs:385-392)."""
    data = _read(CARDANO_N2C / f"Result_{era_name(era)}_{label}")
    era_query, result = _examples(era)[label]
    query = q.QueryIfCurrent(int(era), era_query)  # type: ignore[arg-type]
    assert hfr.encode_block_query_result(query, result, V19) == data
    got = decode_full(
        MIN_VERSION, "Result", lambda d: hfr.decode_block_query_result(d, query, V19), data
    )
    assert got == result
    # Without the HFC's one-element list it is the era's own encodeShelleyResult.
    assert data[0] == 0x81
    assert _encode(era, era_query, result) == data[1:]


@pytest.mark.parametrize("label", LABELS)
def test_shelley_golden_is_the_example(label: str) -> None:
    """``Result_<Label>`` of ``ShelleyBlock (TPraos c) ShelleyEra`` at ``ShelleyNodeToClientVersion15``."""
    data = _read(SHELLEY_N2C / f"Result_{label}")
    era_query, result = _examples(CardanoEra.SHELLEY)[label]
    assert _decode(data, CardanoEra.SHELLEY, era_query) == result
    assert _encode(CardanoEra.SHELLEY, era_query, result) == data


def test_example_block_points() -> None:
    """``blockPoint blk`` is slot 9 with the block's own header hash, not ``pleHashHeader``."""
    shelley = _example_block_point(CardanoEra.SHELLEY)
    conway = _example_block_point(CardanoEra.CONWAY)
    assert shelley.slot == conway.slot == 9
    assert shelley.hash.hex() == "eba08022521b0835787e95366f7a12fecf1c1a66ef482a4a4edacb1b4de53af8"
    assert conway.hash.hex() == "348cb9e679e6498ef0a330bd15a1a20f5a9a03547a0f56908b9342c672027aa2"


def test_empty_pparams_protocol_version_is_era_prot_ver_low() -> None:
    """``emptyPParams`` carries ``ProtVer (eraProtVerLow @era) 0``: 2, 3, 4, 5, 7, 9."""
    for era, major in zip(SHELLEY_ERAS, (2, 3, 4, 5, 7, 9), strict=True):
        pp = _empty_pparams(era)
        (field,) = (f for f in type(pp).__dataclass_fields__ if f.endswith("protocol_version"))
        assert getattr(pp, field).major == major, era_name(era)  # type: ignore[attr-defined]
        data = _read(CARDANO_N2C / f"Result_{era_name(era)}_EmptyPParams")
        assert _decode(data[1:], era, sq.GetCurrentPParams()) == pp


def test_pool_distr_rational_follows_the_era_version() -> None:
    """``LC.toEraCBOR @era``: untagged below version 9, tag 30 from Conway (S:934)."""
    shelley = _encode(CardanoEra.SHELLEY, sq.GetStakeDistribution2(), POOL_DISTR)
    babbage = _encode(CardanoEra.BABBAGE, sq.GetStakeDistribution2(), POOL_DISTR)
    conway = _encode(CardanoEra.CONWAY, sq.GetStakeDistribution2(), POOL_DISTR)
    assert "83820101015820" in shelley.hex()
    assert babbage == shelley
    assert "83d81e820101015820" in conway.hex()
    # And the decoders read each era's form only where the era's version allows it.
    assert _decode(conway, CardanoEra.CONWAY, sq.GetStakeDistribution2()) == POOL_DISTR
    with pytest.raises(DecoderErrorDeserialiseFailure):
        _decode(conway, CardanoEra.SHELLEY, sq.GetStakeDistribution2())


def test_plain_results_ignore_the_era() -> None:
    """``toCBOR`` results are the same bytes in every era (S:899-901, 909, 932, 935)."""
    for label in ("EpochNo", "NonMyopicMemberRewards", "GenesisConfig", "MaxMajorProtocolVersion"):
        payloads = {_read(CARDANO_N2C / f"Result_{era_name(e)}_{label}") for e in SHELLEY_ERAS}
        assert len(payloads) == 1, label


# ---------------------------------------------------------------------------
# B. Leaves and negative cases
# ---------------------------------------------------------------------------


def test_max_major_prot_ver_bounds() -> None:
    """``fromCBOR @Version = fromCBOR >>= mkVersion32`` (Version.hs:82-84, 111-127)."""
    query = sq.GetMaxMajorProtocolVersion()
    assert _decode(b"\x00", CardanoEra.CONWAY, query) == MaxMajorProtVer(MIN_VERSION)
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode(b"\x0e", CardanoEra.CONWAY, query)
    assert _fail_message(ei) == "Unsupported version value: 14. Expected value in bounds: [0, 13]"
    # A Word32 and no more.
    with pytest.raises(DecoderErrorDeserialiseFailure):
        _decode(bytes.fromhex("1b0000000100000000"), CardanoEra.CONWAY, query)


def test_ledger_tip_hash_is_a_32_byte_shelley_hash() -> None:
    """``decodePoint decode``: ``[]``, ``[slot, hash]``, else ``decodePoint: invalid tag`` (Block.hs:417-427)."""
    query = sq.GetLedgerTip()
    assert _decode(b"\x80", CardanoEra.MARY, query) == ORIGIN
    assert _encode(CardanoEra.MARY, query, ORIGIN) == b"\x80"
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode(bytes.fromhex("8109"), CardanoEra.MARY, query)
    assert _fail_message(ei) == "decodePoint: invalid tag"
    # ShelleyHash = Hash HASH EraIndependentBlockHeader: exactly 32 bytes (Protocol/Abstract.hs:74-86).
    with pytest.raises(DecoderErrorDeserialiseFailure):
        _decode(bytes.fromhex("82095f41004100ff"), CardanoEra.MARY, query)
    with pytest.raises(DecoderErrorDeserialiseFailure):
        _decode(bytes.fromhex("82095819" + "00" * 25), CardanoEra.MARY, query)


def test_non_myopic_rewards_map_is_canonical() -> None:
    """cardano-binary ``decodeMapSkel``: definite, strictly ascending keys (FromCBOR.hs:503-537)."""
    query = sq.GetNonMyopicMemberRewards(frozenset())
    left = "8200" + "1864"  # Left (Coin 100)
    script = "8201" + "8201581c" + H1.hex()  # Right (ScriptHashObj (mkScriptHash 1))
    key = "8201" + "8200581c" + H2.hex()  # Right (KeyHashObj (mkKeyHash 2))
    for body in (
        "a2" + left + "a0" + left + "a0",  # a duplicate key
        "a2" + key + "a0" + script + "a0",  # KeyHashObj before ScriptHashObj
        "a2" + script + "a0" + left + "a0",  # Right before Left
        "a2" + "82001865a0" + left + "a0",  # Left 101 before Left 100
    ):
        with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
            _decode(bytes.fromhex(body), CardanoEra.SHELLEY, query)
        assert isinstance(ei.value.__cause__, DecoderErrorCanonicityViolation), body
        assert ei.value.__cause__.label == "Map"
    # The inner Map (KeyHash StakePool) Coin is canonical too.
    inner = "a2" + "581c" + H3.hex() + "01" + "581c" + H2.hex() + "01"
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode(bytes.fromhex("a1" + left + inner), CardanoEra.SHELLEY, query)
    assert isinstance(ei.value.__cause__, DecoderErrorCanonicityViolation)
    # cborg's decodeMapLen: an indefinite map is refused.
    with pytest.raises(DecoderErrorDeserialiseFailure):
        _decode(bytes.fromhex("bf" + left + "a0ff"), CardanoEra.SHELLEY, query)
    # The empty map; an Either tag past 1 is DecoderErrorUnknownTag "Either" (FromCBOR.hs:418-429).
    assert _decode(b"\xa0", CardanoEra.SHELLEY, query) == sqr.NonMyopicMemberRewards({})
    with pytest.raises(DecoderErrorDeserialiseFailure):
        _decode(bytes.fromhex("a1" + "820200" + "a0"), CardanoEra.SHELLEY, query)


def _genesis_bytes() -> bytes:
    return _read(SHELLEY_N2C / "Result_GenesisConfig")


def test_genesis_record_is_15_fields() -> None:
    """``decodeRecordNamed "ShelleyGenesis" (const 15)`` (LegacyShelleyGenesis.hs:48-50)."""
    data = _genesis_bytes()
    assert data[0] == 0x8F
    query = sq.GetGenesisConfig()
    # A 16th field: the 15 are read, then matchSize "Record ShelleyGenesis" 16 15.
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode(b"\x90" + data[1:] + b"\x00", CardanoEra.SHELLEY, query)
    cause = ei.value.__cause__
    assert isinstance(cause, DecoderErrorSizeMismatch)
    assert (cause.label, cause.expected, cause.actual) == ("Record ShelleyGenesis", 16, 15)
    # decodeRecordNamed takes an indefinite record as well (decodeListLike).
    assert _decode(b"\x9f" + data[1:] + b"\xff", CardanoEra.SHELLEY, query) == GENESIS


@pytest.mark.parametrize(
    ("coeff", "shown"),
    [("820001", "0 % 1"), ("820302", "3 % 2"), ("822002", "(-1) % 2")],
)
def test_genesis_active_slots_coeff_bounds(coeff: str, shown: str) -> None:
    """``activeSlotsCoeffDecCBOR``: ``boundRational`` or ``DecoderErrorCustom`` (LegacyShelleyGenesis.hs:89-95)."""
    data = _genesis_bytes()
    assert data[1:].hex().find("82090a") > 0
    bad = data.replace(bytes.fromhex("82090a"), bytes.fromhex(coeff), 1)
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode(bad, CardanoEra.SHELLEY, sq.GetGenesisConfig())
    cause = ei.value.__cause__
    assert isinstance(cause, DecoderErrorCustom)
    assert (cause.label, cause.message) == ("ActiveSlotsCoeff (PositiveUnitInterval)", shown)


def test_genesis_active_slots_coeff_is_untagged_at_shelley_prot_ver() -> None:
    """``enforceDecoderVersion shelleyProtVer decodeRational``: no tag 30, no zero denominator."""
    data = _genesis_bytes()
    for coeff in ("d81e82090a", "820900"):
        bad = data.replace(bytes.fromhex("82090a"), bytes.fromhex(coeff), 1)
        with pytest.raises(DecoderErrorDeserialiseFailure):
            _decode(bad, CardanoEra.SHELLEY, sq.GetGenesisConfig())


def test_genesis_security_param_is_non_zero() -> None:
    """``sgSecurityParam :: NonZero Word64``: ``decCBOR >>= nonZeroM`` (NonZero.hs:102-103, 126-129)."""
    data = _genesis_bytes()
    marker = bytes.fromhex("82090a0a1864")  # f, then k = 10, then the epoch length
    bad = data.replace(marker, bytes.fromhex("82090a001864"), 1)
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        _decode(bad, CardanoEra.SHELLEY, sq.GetGenesisConfig())
    assert _fail_message(ei) == "Encountered zero while trying to construct a NonZero value"


def test_genesis_delegates_round_trip() -> None:
    """``sgGenDelegs``: ``encCBOR`` of the ``Map`` at ``shelleyProtVer`` (no golden has entries)."""
    delegs = {
        KeyHash(_mk_dummy_hash28(i)): GenDelegPair(
            KeyHash(_mk_dummy_hash28(i + 10)), VRFVerKeyHash(bytes([i]) * 32)
        )
        for i in (5, 4)
    }
    value = dataclasses.replace(GENESIS, sg_gen_delegs=delegs)
    data = _encode(CardanoEra.SHELLEY, sq.GetGenesisConfig(), value)
    # The map is definite and ascending by key hash; each value is [delegate, vrf].
    first, second = sorted(delegs)
    expect = "a2" + "".join(
        "581c" + k.hex() + "82581c" + delegs[k].key_hash.hex() + "5820" + delegs[k].vrf_hash.hex()
        for k in (first, second)
    )
    assert expect in data.hex()
    assert _decode(data, CardanoEra.SHELLEY, sq.GetGenesisConfig()) == value


def test_genesis_funds_and_staking_wait_for_m7_1_4b() -> None:
    """Non-empty ``sgInitialFunds`` or ``sgStaking`` needs the ``Addr``/``StakePoolParams`` decoders."""
    data = _genesis_bytes()
    assert data.endswith(bytes.fromhex("a0a082a0a0"))
    head = data[:-4]  # through sgGenDelegs
    funds = head + bytes.fromhex("a1" + "41" + "00" + "01") + bytes.fromhex("82a0a0")
    pools = head + bytes.fromhex("a0" + "82" + "a1581c" + H1.hex() + "00" + "a0")
    stake = head + bytes.fromhex("a0" + "82" + "a0" + "a1581c" + H1.hex() + "581c" + H2.hex())
    for bad in (funds, pools, stake):
        with pytest.raises(NotImplementedError, match="m7.1.4b"):
            _decode(bad, CardanoEra.SHELLEY, sq.GetGenesisConfig())
    funded = dataclasses.replace(GENESIS, sg_initial_funds=((b"\x60" + H1, Coin(1)),))
    with pytest.raises(NotImplementedError, match="m7.1.4b"):
        _encode(CardanoEra.SHELLEY, sq.GetGenesisConfig(), funded)


def test_compact_genesis_erases_funds_staking_and_extra_config() -> None:
    """``compactGenesis`` (Config.hs:140-147), with the exact ``UTCTime`` of the start."""
    from datetime import UTC, datetime

    from vibe.cardano.ledger.eras.shelley.genesis import ShelleyGenesisPParams

    pp = ShelleyPParams.empty(2)
    gpp = ShelleyGenesisPParams(
        tx_fee_per_byte=pp.spp_tx_fee_per_byte,
        tx_fee_fixed=pp.spp_tx_fee_fixed,
        max_bb_size=pp.spp_max_b_b_size,
        max_tx_size=pp.spp_max_tx_size,
        max_bh_size=pp.spp_max_b_h_size,
        key_deposit=pp.spp_key_deposit,
        pool_deposit=pp.spp_pool_deposit,
        e_max=pp.spp_e_max,
        n_opt=pp.spp_n_opt,
        a0=pp.spp_a0,
        rho=pp.spp_rho,
        tau=pp.spp_tau,
        d=pp.spp_d,
        extra_entropy=pp.spp_extra_entropy,
        protocol_version=pp.spp_protocol_version,
        min_utxo_value=pp.spp_min_u_tx_o_value,
        min_pool_cost=pp.spp_min_pool_cost,
    )
    genesis = ShelleyGenesis(
        sg_system_start=datetime(2020, 5, 14, tzinfo=UTC),
        sg_network_magic=0,
        sg_network_id=Network.TESTNET,
        sg_active_slots_coeff=GENESIS.sg_active_slots_coeff,
        sg_security_param=10,
        sg_epoch_length=100,
        sg_slots_per_kes_period=20,
        sg_max_kes_evolutions=10,
        sg_slot_length=NominalDiffTimeMicro(2_000_000),
        sg_update_quorum=5,
        sg_max_lovelace_supply=45 * 10**15,
        sg_protocol_params=gpp,
        sg_gen_delegs={},
        sg_initial_funds=((b"\x60" + H1, Coin(7)),),
        sg_staking=ShelleyGenesisStaking((), ((KeyHash(H1), KeyHash(H2)),)),
        sg_extra_config=ShelleyExtraConfig(NoInjection(), NoInjection(), NoInjection()),
    )
    compact = lsg.compact_genesis(genesis)
    assert compact == GENESIS
    assert _encode(CardanoEra.SHELLEY, sq.GetGenesisConfig(), compact) == _genesis_bytes()
    # A start with microseconds keeps them exactly, as picoseconds.
    later = lsg.compact_genesis(
        dataclasses.replace(
            genesis, sg_system_start=datetime(2020, 5, 14, 1, 2, 3, 456789, tzinfo=UTC)
        )
    )
    assert later.sg_system_start == UTCTime(2020, 135, (3723 * 10**6 + 456789) * 10**6)


# ---------------------------------------------------------------------------
# C. The constructors a later m7.8.13 part ports
# ---------------------------------------------------------------------------

_PORTED = (
    sq.GetLedgerTip,
    sq.GetEpochNo,
    sq.GetNonMyopicMemberRewards,
    sq.GetCurrentPParams,
    sq.GetGenesisConfig,
    sq.GetLedgerPeerSnapshot,
    sq.GetStakeDistribution2,
    sq.GetMaxMajorProtocolVersion,
)

_LATER = (
    sq.GetUTxOByAddress(frozenset()),
    sq.GetUTxOWhole(),
    sq.DebugEpochState(),
    sq.GetCBOR(sq.GetEpochNo()),
    sq.GetFilteredDelegationsAndRewardAccounts(frozenset()),
    sq.DebugNewEpochState(),
    sq.DebugChainDepState(),
    sq.GetRewardProvenance(),
    sq.GetUTxOByTxIn(frozenset()),
    sq.GetStakePools(),
    sq.GetStakePoolParams(frozenset()),
    sq.GetRewardInfoPools(),
    sq.GetPoolState(None),
    sq.GetStakeSnapshots(None),
    sq.GetStakeDelegDeposits(frozenset()),
    sq.GetConstitution(),
    sq.GetGovState(),
    sq.GetFilteredVoteDelegatees(frozenset()),
    sq.GetAccountState(),
    sq.GetSPOStakeDistr(frozenset()),
    sq.GetRatifyState(),
    sq.GetFuturePParams(),
    sq.QueryStakePoolDefaultVote(H1),
    sq.GetPoolDistr2(None),
)


@pytest.mark.parametrize("query", _LATER, ids=lambda x: type(x).__name__)
def test_unported_results_name_m7_8_13(query: object) -> None:
    """The 24 part-a/b constructors whose result codec is a later m7.8.13 part."""
    name = type(query).__name__
    with pytest.raises(NotImplementedError, match=f"m7.8.13 .*{name}"):
        _encode(CardanoEra.CONWAY, query, None)
    # The decoder raises before it reads a byte.
    d = VersionedDecoder(b"\x00", MIN_VERSION)
    with pytest.raises(NotImplementedError, match=f"m7.8.13 .*{name}"):
        sqr.decode_shelley_result(d, V15, CardanoEra.CONWAY, query)  # type: ignore[arg-type]
    assert d.offset() == 0


# The five Conway governance constructors m7.8.6c adds to the union
# (S:921-923, 927, 935 encode; S:967-969, 973, 981 decode): a later m7.8.13
# part ports their results, so the codec gives them the later-part error.
_PART_C_NAMES = frozenset(
    {
        "GetDRepState",
        "GetDRepStakeDistr",
        "GetCommitteeMembersState",
        "GetProposals",
        "GetDRepDelegations",
    }
)


def _bare(cls: type) -> object:
    """An instance of a frozen query dataclass without its fields: enough for class dispatch."""
    return object.__new__(cls)


def test_every_constructor_is_dispatched() -> None:
    """Every ``ShelleyBlockQuery`` constructor is ported (8) or a later part's; none is unknown.

    Haskell's ``encodeShelleyResult``/``decodeShelleyResult`` are total over
    the GADT (S:891-981). This holds with or without m7.8.6c's five Conway
    constructors in the union: any union member that is neither ported nor
    in ``_LATER`` must be one of those five, and must reach the later-part
    ``NotImplementedError`` on both sides, never the non-query ``TypeError``.
    """
    union = set(sq.ShelleyBlockQuery.__value__.__args__)
    covered = set(_PORTED) | {type(x) for x in _LATER}
    assert covered <= union
    rest = union - covered
    assert {cls.__name__ for cls in rest} <= _PART_C_NAMES
    for cls in rest:
        query = _bare(cls)
        with pytest.raises(NotImplementedError, match=f"m7.8.13 .*{cls.__name__}"):
            _encode(CardanoEra.CONWAY, query, None)
        d = VersionedDecoder(b"\x00", MIN_VERSION)
        with pytest.raises(NotImplementedError, match=f"m7.8.13 .*{cls.__name__}"):
            sqr.decode_shelley_result(d, V15, CardanoEra.CONWAY, query)  # type: ignore[arg-type]
        assert d.offset() == 0
    with pytest.raises(TypeError, match="not a Shelley BlockQuery"):
        _encode(CardanoEra.CONWAY, object(), None)
    with pytest.raises(TypeError, match="not a Shelley BlockQuery"):
        sqr.decode_shelley_result(
            VersionedDecoder(b"\x00", MIN_VERSION),
            V15,
            CardanoEra.CONWAY,
            object(),  # type: ignore[arg-type]
        )


@pytest.mark.parametrize("name", sorted(_PART_C_NAMES))
def test_union_member_without_a_case_is_a_later_part(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """A union member with no explicit case gets the later-part error, not "not a query".

    Stands in for m7.8.6c's constructors, which this branch's union lacks:
    a frozen dataclass of that name is added to the codec's union view, as
    the merged union would carry it.
    """
    stand_in = dataclasses.make_dataclass(name, [], frozen=True, slots=True)
    monkeypatch.setattr(
        sqr,
        "_SHELLEY_BLOCK_QUERIES",
        (*sq.ShelleyBlockQuery.__value__.__args__, stand_in),
        raising=False,
    )
    query = stand_in()
    with pytest.raises(NotImplementedError, match=f"m7.8.13 .*{name}"):
        _encode(CardanoEra.CONWAY, query, None)
    d = VersionedDecoder(b"\x00", MIN_VERSION)
    with pytest.raises(NotImplementedError, match=f"m7.8.13 .*{name}"):
        sqr.decode_shelley_result(d, V15, CardanoEra.CONWAY, query)  # type: ignore[arg-type]
    assert d.offset() == 0


def test_wrong_result_types_are_refused() -> None:
    """A result of another type is a programming error, never silently encoded."""
    with pytest.raises(TypeError):
        _encode(CardanoEra.CONWAY, sq.GetCurrentPParams(), ShelleyPParams.empty(2))
    with pytest.raises(TypeError):
        _encode(CardanoEra.SHELLEY, sq.GetGenesisConfig(), POOL_DISTR)
