"""Conway governance state CBOR against the Haskell goldens, byte for byte.

Golden files (11.2.4 pins, vendor/):

* ``cardano-ledger-api`` Conway state-query goldens
  (vendor/cardano-ledger/libs/cardano-ledger-api/golden/conway/cbor/), written by
  ``eraLedgerStateQueryGoldenSpec`` with ``cborGoldenSpec ... (eraProtVerHigh @era)``
  (vendor/cardano-ledger/libs/cardano-ledger-api/test/Test/Cardano/Ledger/Api/State/QuerySpec.hs:94-100,
  115-145): each file is the CBOR list of the examples in
  vendor/cardano-ledger/libs/cardano-ledger-api/testlib/Test/Cardano/Ledger/Api/State/Query/Examples.hs
  (``queryConstitutionExamples`` :121-131, ``queryConstitutionHashExamples`` :143-148,
  ``queryRatifyStateExamples`` :396-441, ``queryGovStateExamples`` :518-546,
  ``queryProposalsExamples`` :548-626). Haskell's own test decodes each example back
  (``roundTripCborRangeExpectation``, Golden.hs:197-200 in cardano-ledger-binary's testlib).
* ``ouroboros-consensus-cardano`` disk golden ``LedgerState_Conway``: the
  ``ConwayGovState`` inside its ``NewEpochState`` (``UTxOState`` field 3,
  vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/LedgerState/Types.hs).

Each example is decoded with vibe's decoders from its exact golden slice and
re-encoded; the bytes must be identical.

Two levels:

* ``test_golden_roundtrip``: the full typed decode/encode. ``Constitution`` and
  ``SafeHash`` need nothing from other lanes and pass now. The governance-state
  goldens also contain credentials (m7.1.4), proposal procedures (m7.1.9) and
  protocol parameters (m7.4.2), whose decoders are still stubs; those cases are
  strict-xfail divergences (tests/conformance/divergences/ledger-state.toml) and turn
  green when the owners land.
* ``test_golden_structure_roundtrip``: the same goldens with those three foreign
  leaves read by test stand-ins: credentials by a transcription of Haskell's
  ``DecCBOR (Credential kr)`` (Credential.hs:327-344), procedures and protocol
  parameters as opaque byte slices re-emitted verbatim. Everything m7.4.3 owns
  (record layouts, vote maps and their key order, ``GovRelation``, ``Proposals``,
  ``FuturePParams``, ``DRComplete``/``PulsingSnapshot``, ``EnactState``,
  ``RatifyState``, ``Committee``, ``Constitution``) is decoded and re-encoded for real.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder, decode_record_sum
from vibe.cardano.binary.decoding import Decoder, DecoderErrorUnknownTag, Version
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.credential import KeyHashObj, ScriptHashObj
from vibe.cardano.ledger.core.state.governance import DefinitePParamsUpdate, NoPParamsUpdate
from vibe.cardano.ledger.eras.conway.governance import _wire
from vibe.cardano.ledger.eras.conway.governance.drep_pulser import DRComplete
from vibe.cardano.ledger.eras.conway.governance.enact import (
    RatifyState,
    decode_ratify_state,
    encode_ratify_state,
)
from vibe.cardano.ledger.eras.conway.governance.procedures import Constitution, Vote
from vibe.cardano.ledger.eras.conway.governance.proposals import (
    GovActionState,
    decode_gov_action_state,
    encode_gov_action_state,
    proposals_size,
)
from vibe.cardano.ledger.eras.conway.governance.state import (
    ConwayGovState,
    decode_conway_gov_state,
    encode_conway_gov_state,
)

pytestmark = pytest.mark.golden

REPO = Path(__file__).resolve().parents[7]
LEDGER_API_GOLDEN = REPO / "vendor/cardano-ledger/libs/cardano-ledger-api/golden/conway/cbor"
CONSENSUS_DISK = (
    REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"
)

# Conway decodes at eraProtVerLow = 9; the api goldens are written at
# eraProtVerHigh = 11 (Era.hs:131-133). Nothing these types decode switches between.
CONWAY_VERSIONS = (9, 11)


def _require(path: Path) -> bytes:
    if not path.exists():
        pytest.fail(f"golden missing: {path} (run `git submodule update --init` on vendor/)")
    return path.read_bytes()


def _examples(data: bytes) -> list[bytes]:
    """The exact bytes of each element of the top-level golden list."""
    d = VersionedDecoder(data, Version(11))
    n = d.decode_list_len_or_indef()
    out: list[bytes] = []
    while (n is None and not d.decode_break_or()) or (n is not None and len(out) < n):
        out.append(d.with_slice(lambda d: d.skip_term())[1])
    return out


def _gov_state_slice(data: bytes) -> bytes:
    """The ``ConwayGovState`` bytes inside the ``LedgerState_Conway`` disk golden.

    Path: HFC telescope (7 eras) → current era ``[bound, state]`` → versioned
    ``[2, [tip, NES, transition]]`` → ``NewEpochState`` field 3 (``EpochState``) →
    field 1 (``LedgerState``) → field 1 (``UTxOState``) → field 3 (``utxosGovState``).
    """
    d = VersionedDecoder(data, Version(9))
    for index in (6, 1, 1, 1, 3, 1, 1, 3):
        d.decode_list_len_or_indef()
        for _ in range(index):
            d.skip_term()
    return d.with_slice(lambda d: d.skip_term())[1]


def _roundtrip(
    raw: bytes,
    version: int,
    dec: Callable[[Decoder], Any],
    enc: Callable[[Any], bytes],
) -> Any:
    d = VersionedDecoder(raw, Version(version))
    value = dec(d)
    assert d.at_end(), "decoder left bytes unread"
    assert enc(value) == raw
    return value


def _dec_safe_hash(d: Decoder) -> bytes:
    return _wire.dec_safe_hash(d)


CASES: dict[str, tuple[Callable[[], list[bytes]], Callable[[Decoder], Any], Callable]] = {
    "queryConstitution": (
        lambda: _examples(_require(LEDGER_API_GOLDEN / "queryConstitution.cbor")),
        _wire.dec_constitution,
        _wire.enc_constitution,
    ),
    "queryConstitutionHash": (
        lambda: _examples(_require(LEDGER_API_GOLDEN / "queryConstitutionHash.cbor")),
        _dec_safe_hash,
        _wire.enc_hash,
    ),
    "queryProposals": (
        lambda: _examples(_require(LEDGER_API_GOLDEN / "queryProposals.cbor")),
        lambda d: tuple(_bd_decode_seq(d, decode_gov_action_state)),
        lambda xs: _wire.enc_seq(xs, encode_gov_action_state),
    ),
    "queryRatifyState": (
        lambda: _examples(_require(LEDGER_API_GOLDEN / "queryRatifyState.cbor")),
        decode_ratify_state,
        encode_ratify_state,
    ),
    "queryGovState": (
        lambda: _examples(_require(LEDGER_API_GOLDEN / "queryGovState.cbor")),
        decode_conway_gov_state,
        encode_conway_gov_state,
    ),
    "LedgerState_Conway": (
        lambda: [_gov_state_slice(_require(CONSENSUS_DISK / "LedgerState_Conway"))],
        decode_conway_gov_state,
        encode_conway_gov_state,
    ),
}


def _bd_decode_seq(d: Decoder, dec: Callable[[Decoder], Any]) -> list[Any]:
    from vibe.cardano.binary.decoder import decode_seq

    return decode_seq(d, dec)


@pytest.mark.parametrize("golden", list(CASES))
def test_golden_roundtrip(golden: str) -> None:
    """Typed decode → encode reproduces every Haskell example byte for byte.

    Read at version 11, the version the api goldens are written at (the structural
    test below covers 9 and 11).
    """
    examples, dec, enc = CASES[golden]
    for raw in examples():
        _roundtrip(raw, 11, dec, enc)


# ---------------------------------------------------------------------------
# Structural round trip: foreign leaves read by test stand-ins
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class OpaqueLeaf:
    """A foreign leaf kept as its exact golden bytes."""

    raw: bytes


def _opaque(d: Decoder) -> OpaqueLeaf:
    return OpaqueLeaf(d.with_slice(lambda d: d.skip_term())[1])  # type: ignore[attr-defined]


def _emit(leaf: OpaqueLeaf) -> bytes:
    return leaf.raw


def _credential(d: Decoder) -> Any:
    """``DecCBOR (Credential kr)`` below version 12: ``Summands "Credential"`` of
    ``[0, keyhash]`` / ``[1, scripthash]`` (Credential.hs:327-344).
    """

    def by_tag(d: Decoder, tag: int) -> tuple[int, Any]:
        if tag == 0:
            return 2, KeyHashObj(_wire.dec_key_hash(d))
        if tag == 1:
            return 2, ScriptHashObj(_wire.dec_script_hash(d))
        raise DecoderErrorUnknownTag("Credential", tag)

    return decode_record_sum(d, "Credential", by_tag)


@pytest.fixture
def stand_ins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_wire, "dec_credential", _credential)
    monkeypatch.setattr(_wire, "dec_proposal_procedure", _opaque)
    monkeypatch.setattr(_wire, "enc_proposal_procedure", _emit)
    monkeypatch.setattr(_wire, "dec_pparams", _opaque)
    monkeypatch.setattr(_wire, "enc_pparams", _emit)


STRUCTURAL = ("queryProposals", "queryRatifyState", "queryGovState", "LedgerState_Conway")


@pytest.mark.parametrize("version", CONWAY_VERSIONS)
@pytest.mark.parametrize("golden", STRUCTURAL)
def test_golden_structure_roundtrip(golden: str, version: int, stand_ins: None) -> None:
    """Every governance-state record round-trips the Haskell bytes, leaves opaque."""
    examples, dec, enc = CASES[golden]
    for raw in examples():
        _roundtrip(raw, version, dec, enc)


def test_query_proposals_values(stand_ins: None) -> None:
    """The decoded ``queryProposalsExamples`` (Examples.hs:548-626) carry Haskell's values."""
    raw = _examples(_require(LEDGER_API_GOLDEN / "queryProposals.cbor"))
    empty, seven = (_roundtrip(r, 9, *CASES["queryProposals"][1:]) for r in raw)
    assert empty == ()
    gass: tuple[GovActionState, ...] = seven
    assert [(g.gas_proposed_in, g.gas_expires_after) for g in gass] == [
        (100, 130),
        (50, 80),
        (60, 90),
        (70, 100),
        (80, 110),
        (90, 120),
        (100, 130),
    ]
    assert all(g.gas_id.gov_action_ix == 0 for g in gass)
    # mkGid 2: one committee VoteYes, one DRep VoteNo, one pool Abstain (:561-569).
    assert list(gass[1].gas_committee_votes.values()) == [Vote.VOTE_YES]
    assert list(gass[1].gas_drep_votes.values()) == [Vote.VOTE_NO]
    assert list(gass[1].gas_stake_pool_votes.values()) == [Vote.ABSTAIN]
    # mkGid 4: DRep votes {KeyHashObj 4: Abstain, ScriptHashObj 5: VoteYes}; the Map
    # orders the script credential first (:582-586).
    drep4 = list(gass[3].gas_drep_votes.items())
    assert [type(c) for c, _ in drep4] == [ScriptHashObj, KeyHashObj]
    assert [v for _, v in drep4] == [Vote.VOTE_YES, Vote.ABSTAIN]


def test_query_gov_state_values(stand_ins: None) -> None:
    """``queryGovStateExamples`` (Examples.hs:518-546): ``def`` and a populated state."""
    raw = _examples(_require(LEDGER_API_GOLDEN / "queryGovState.cbor"))
    dflt, full = (_roundtrip(r, 9, *CASES["queryGovState"][1:]) for r in raw)
    assert isinstance(dflt, ConwayGovState) and isinstance(full, ConwayGovState)
    assert dflt.cgs_committee is None
    assert isinstance(dflt.cgs_future_pparams, NoPParamsUpdate)
    assert proposals_size(dflt.cgs_proposals) == 0
    committee = full.cgs_committee
    assert committee is not None
    assert sorted(committee.committee_members.values()) == [200, 250, 300]
    assert committee.committee_threshold.unbound_rational() == Fraction(2, 3)
    assert isinstance(full.cgs_constitution, Constitution)
    assert full.cgs_constitution.anchor.url == "https://example.com"
    assert full.cgs_constitution.guardrails_script_hash is not None
    assert isinstance(full.cgs_future_pparams, DefinitePParamsUpdate)
    assert isinstance(full.cgs_drep_pulsing_state, DRComplete)


def test_query_ratify_state_values(stand_ins: None) -> None:
    """``queryRatifyStateExamples`` (Examples.hs:396-441)."""
    raw = _examples(_require(LEDGER_API_GOLDEN / "queryRatifyState.cbor"))
    dflt, full = (_roundtrip(r, 9, *CASES["queryRatifyState"][1:]) for r in raw)
    assert isinstance(dflt, RatifyState) and isinstance(full, RatifyState)
    assert (dflt.rs_enacted, dflt.rs_expired, dflt.rs_delayed) == ((), frozenset(), False)
    es = full.rs_enact_state
    assert es.ens_treasury == Coin(1_000_000_000)
    assert sorted(c.un_coin for c in es.ens_withdrawals.values()) == [250_000_000, 500_000_000]
    assert [type(c) for c in es.ens_withdrawals] == [ScriptHashObj, KeyHashObj]
    assert [g.gas_proposed_in for g in full.rs_enacted] == [100]
    assert len(full.rs_expired) == 1
    assert full.rs_delayed is True


@pytest.mark.parametrize("version", CONWAY_VERSIONS)
def test_drep_map_golden_roundtrip(version: int) -> None:
    """``PulsingSnapshot.psDRepDistr``'s ``Map DRep`` codec against ``queryDRepStakeDistr``.

    ``queryDRepStakeDistrExamples :: [Map DRep Coin]`` (Examples.hs:360-369) holds all
    four ``DRep`` constructors; ``CompactForm Coin`` encodes as the equal ``Coin``
    (Coin.hs:190-194). The keys must come back in ``Ord DRep`` order (DRep.hs:67-72).
    """
    from vibe.cardano.binary.decoder import decode_map
    from vibe.cardano.ledger.eras.conway.tx_cert import (
        DRepAlwaysAbstain,
        DRepAlwaysNoConfidence,
        DRepKeyHash,
        DRepScriptHash,
    )

    def dec(d: Decoder) -> Any:
        return decode_map(d, _wire.dec_drep, _wire.dec_compact_coin, _wire.drep_key)

    def enc(m: Any) -> bytes:
        return _wire.enc_map(m, _wire.enc_drep, _wire.enc_compact_coin, _wire.drep_key)

    raw = _examples(_require(LEDGER_API_GOLDEN / "queryDRepStakeDistr.cbor"))
    empty, full = (_roundtrip(r, version, dec, enc) for r in raw)
    assert empty == {}
    assert [type(k) for k in full] == [
        DRepKeyHash,
        DRepScriptHash,
        DRepAlwaysAbstain,
        DRepAlwaysNoConfidence,
    ]
    assert [c.un_compact_coin for c in full.values()] == [1_000_000_000, 0, 50, 100]


def _indefinite(raw: bytes) -> bytes:
    """The same data item with its outer list (fewer than 24 entries) made indefinite."""
    assert 0x80 <= raw[0] <= 0x97, "expected a short definite list"
    return b"\x9f" + raw[1:] + b"\xff"


@pytest.mark.parametrize(
    ("golden", "version", "accepted"),
    [
        # ``RecD`` at every version (Internal.hs:686-687): EnactState/RatifyState.
        ("queryRatifyState", 11, False),
        ("queryRatifyState", 12, False),
        # ``RecD`` below 12, ``decodeRecordNamed`` from 12 (Procedures.hs:1044-1056).
        ("queryConstitution", 11, False),
        ("queryConstitution", 12, True),
    ],
)
def test_golden_indefinite_record(
    golden: str, version: int, accepted: bool, stand_ins: None
) -> None:
    """A Haskell example re-framed as an indefinite-length list.

    ``decodeCount (RecD cn) n = decodeRecordNamed "RecD" (const n) (pure (n, cn))``
    checks the list length around no fields
    (vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Coders.hs:482),
    so an indefinite list fails with "Excess terms in array"
    (``decodeListLikeT``, Decoding/Decoder.hs:669-698); ``decodeRecordNamed`` around
    the fields accepts it. The same rule is oracle-verified for Praos headers
    (docs/specs/gap-analysis.md, "Praos header lists must be definite-length").
    """
    from vibe.cardano.binary.decoding import DecoderError

    _, dec, _ = CASES[golden]
    raw = _examples(_require(LEDGER_API_GOLDEN / f"{golden}.cbor"))[-1]
    d = VersionedDecoder(_indefinite(raw), Version(version))
    if accepted:
        dec(d)
        assert d.at_end()
    else:
        with pytest.raises(DecoderError, match="Excess terms"):
            dec(d)
