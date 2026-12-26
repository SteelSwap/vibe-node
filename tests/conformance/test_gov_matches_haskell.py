"""GOV against the 11.2.4 ledger's ``applyTx``, at PV 9, 10 and 11 (m7.4.12).

The vectors (tests/conformance/vectors/ledger/gov/) were frozen by
``python -m vibe.tools.oracle.gov_vectors --run``: the ledger oracle loaded an edited
devnet snapshot per protocol version (committee, constitution with a guardrails script,
eight active proposals, a DRep, a pool and two accounts), ticked it to the mempool's
slot (``pre.nes.cbor`` is that ticked state) and applied each case's transaction of
proposal and voting procedures to it. vibe takes the certificate state from ``pre``, the
proposals, committee and constitution from the set-up spec (checked here to be exactly
the bytes in ``pre``), runs the case's procedures through its GOV (inside the test-only
MEMPOOL > LEDGER stand-ins of ``vibe.tools.oracle.gov_standin``; those rules are
M7.4.21's) and must give Haskell's verdict, the same failures as bytes in the same
order, and for an accepted transaction the same ``Proposals`` bytes.

The transactions are balanced and signed, so every rejection is GOV failures plus, before
PV 11, MEMPOOL's own unelected-committee check (Conway Rules/Mempool.hs:126-140): the
comparison covers the whole ``ApplyTxError``. The procedures vibe judges are built from
each case's spec, not decoded from the transaction (the decoders are M7.1.9's, still
stubs); the test checks that the spec rebuilds the frozen transaction byte for byte, and
a strict xfail owned by M7.1.9 decodes them from the transaction instead.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import DecoderError
from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.eras.conway.governance import _wire
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    decode_proposal_procedure,
    decode_voting_procedures,
)
from vibe.cardano.ledger.eras.conway.governance.proposals import encode_proposals
from vibe.cardano.ledger.eras.conway.rules.gov import GovEnv, GovSignal
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state
from vibe.tools.oracle import gov_vectors as vectors
from vibe.tools.oracle.gov_standin import apply_gov, enc_ledger_gov_failure

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

VECTORS = Path(__file__).resolve().parent / "vectors/ledger/gov"
META = json.loads((VECTORS / "meta.json").read_text()) if (VECTORS / "meta.json").exists() else {}
CONWAY = nes_codec.CONWAY

#: ``ConwayGovPredFailure``'s constructors (Conway Rules/Gov.hs:177-226).
CTORS = (
    "GovActionsDoNotExist",
    "MalformedProposal",
    "ProposalProcedureNetworkIdMismatch",
    "TreasuryWithdrawalsNetworkIdMismatch",
    "ProposalDepositIncorrect",
    "DisallowedVoters",
    "ConflictingCommitteeUpdate",
    "ExpirationEpochTooSmall",
    "InvalidPrevGovActionId",
    "VotingOnExpiredGovAction",
    "ProposalCantFollow",
    "InvalidGuardrailsScriptHash",
    "DisallowedProposalDuringBootstrap",
    "DisallowedVotesDuringBootstrap",
    "VotersDoNotExist",
    "ZeroTreasuryWithdrawals",
    "ProposalReturnAccountDoesNotExist",
    "TreasuryWithdrawalReturnAccountsDoNotExist",
    "UnelectedCommitteeVoters",
)


def _file(rel: str) -> bytes:
    data = (VECTORS / rel).read_bytes()
    assert hashlib.sha256(data).hexdigest() == META["sha256"][rel], rel
    return data


def _rows(pv: int) -> list[dict[str, Any]]:
    return [json.loads(line) for line in _file(f"pv{pv}/cases.jsonl").decode().splitlines()]


CASES = [(pv, r["name"]) for pv in META.get("pvs", []) for r in _rows(pv)]

#: Haskell rejects these while decoding the transaction: ``decodeProtVer`` bounds a
#: ``HardForkInitiation``'s major version by ``succVersion (ProtVerHigh era)``, 12 in
#: Conway (BaseTypes.hs:254-264). vibe's decoders are M7.1.9's stubs.
_DECODE_XFAIL = pytest.mark.xfail(
    raises=NotImplementedError,
    strict=True,
    reason="m7.1.9: decode_proposal_procedure (decodeProtVer's bound) is a stub",
)
PARAMS = [
    pytest.param(pv, name, marks=_DECODE_XFAIL)
    if next(r for r in _rows(pv) if r["name"] == name)["stage"] == "decode"
    else pytest.param(pv, name)
    for pv, name in CASES
]


def _row(pv: int, name: str) -> dict[str, Any]:
    return next(r for r in _rows(pv) if r["name"] == name)


def haskell_failures(err_cbor: bytes) -> list[bytes]:
    """The ``ApplyTxError``'s failures, each as its bytes: ``[[6, [f, ...]]]``
    (the hard-fork envelope at NodeToClientV_23; era index 6 is Conway).
    """
    d = VersionedDecoder(err_cbor, CONWAY.version)
    assert d.decode_list_len() == 1
    assert d.decode_list_len() == 2
    assert d.decode_word() == 6
    n = d.decode_list_len()
    return [d.with_slice(lambda d: d.skip_term())[1] for _ in range(n)]


def _bytes(fn: Any, v: Any) -> bytes:
    e = Enc(CONWAY.version)
    fn(e, v)
    return e.result()


_PRE: dict[int, Any] = {}


def _pre(pv: int) -> Any:
    """The ticked ``NewEpochState``, after checking that the spec's governance state is
    exactly what the ledger holds (``ConwayGovState`` fields 0-2).
    """
    if pv not in _PRE:
        raw = _file(f"pv{pv}/pre.nes.cbor")
        fields = vectors.split_gov_state(vectors.gov_state_slice(raw))
        for i, b in vectors.gov_fields(pv).items():
            assert fields[i] == b, f"ConwayGovState field {i}"
        _PRE[pv] = nes_codec.decode_new_epoch_state(raw, CONWAY)
    return _PRE[pv]


def _env(pv: int, row: dict[str, Any]) -> GovEnv:
    pre = _pre(pv)
    pp = cur_pparams_epoch_state(pre.nes_es)
    assert pp.cpp_protocol_version.major == pv
    return GovEnv(
        ge_tx_id=vectors.tx_id(row["case"], pv),
        ge_epoch=pre.nes_el,
        ge_pparams=pp,
        ge_guardrails_script_hash=vectors.constitution().guardrails_script_hash,
        ge_cert_state=pre.nes_es.es_l_state.ls_cert_state,
        ge_committee=vectors.committee(),
    )


@pytest.mark.parametrize(("pv", "name"), PARAMS)
def test_gov_equals_the_ledger(pv: int, name: str) -> None:
    # The account-address bytes are M7.1.4b's; until it lands the vectors module lends
    # them (Address.hs:306-316) for the encoders that need them.
    with vectors.account_address_codec():
        _check(pv, name)


def _check(pv: int, name: str) -> None:
    row = _row(pv, name)
    # The frozen transaction is exactly this spec's (the keys and signatures are
    # deterministic), so the procedures vibe judges are the ones Haskell judged.
    assert vectors.build_tx(row["case"], pv).hex() == row["tx"]
    if row["stage"] == "decode":
        raw = _tx_body_field(bytes.fromhex(row["tx"]), 20)
        assert raw is not None
        d = VersionedDecoder(raw, CONWAY.version)
        assert d.decode_tag() == 258
        with pytest.raises(DecoderError):
            for _ in range(d.decode_list_len()):
                decode_proposal_procedure(d)
        return
    props, votes = vectors.signal(row["case"], pv)
    env = _env(pv, row)
    got, failures, _ = apply_gov(
        env, vectors.seeded_proposals(pv), GovSignal(votes, tuple(props), ())
    )
    assert (not failures) == row["accepted"], (row["era_err_text"], failures)
    if row["accepted"]:
        assert encode_proposals(got).hex() == row["post_proposals"]
    else:
        assert row["stage"] == "applyTx"
        want = haskell_failures(bytes.fromhex(row["err_cbor"]))
        assert all(f[:2] in (b"\x82\x03", b"\x82\x07") for f in want), "GOV and MEMPOOL only"
        assert [_bytes(enc_ledger_gov_failure, f) for f in failures] == want


def _tx_body_field(tx: bytes, key: int) -> bytes | None:
    d = VersionedDecoder(tx, CONWAY.version)
    d.decode_list_len()
    for _ in range(d.decode_map_len()):
        k = d.decode_word()
        v = d.with_slice(lambda d: d.skip_term())[1]
        if k == key:
            return v
    return None


@pytest.mark.xfail(
    raises=NotImplementedError,
    strict=True,
    reason="m7.1.9: the ProposalProcedure and VotingProcedures decoders are stubs",
)
@pytest.mark.parametrize("pv", [9, 10, 11])
def test_gov_procedures_decode_from_the_transaction(pv: int) -> None:
    """The decoders give back the typed procedures of every frozen transaction."""
    for row in _rows(pv):
        props, votes = vectors.signal(row["case"], pv)
        raw_votes = _tx_body_field(bytes.fromhex(row["tx"]), 19)
        if raw_votes is not None:
            got = decode_voting_procedures(VersionedDecoder(raw_votes, CONWAY.version))
            assert _wire.enc_voting_procedures(got) == raw_votes
            assert got == votes
        raw_props = _tx_body_field(bytes.fromhex(row["tx"]), 20)
        if raw_props is not None:
            d = VersionedDecoder(raw_props, CONWAY.version)
            assert d.decode_tag() == 258
            got_props = [decode_proposal_procedure(d) for _ in range(d.decode_list_len())]
            assert got_props == props


def test_the_vectors_are_not_vacuous() -> None:
    """All three PVs; every ``ConwayGovPredFailure`` constructor; the PV gates."""
    if not CASES:
        pytest.skip("gov vectors not recorded")
    assert META["oracle"]["target"] == "cardano-node 11.2.4"
    assert sorted(META["pvs"]) == [9, 10, 11]
    texts = {pv: " ".join(r["era_err_text"] or "" for r in _rows(pv)) for pv in META["pvs"]}
    every = " ".join(texts.values())
    for ctor in CTORS:
        assert f"({ctor} " in every, ctor
    for ctor in ("DisallowedProposalDuringBootstrap", "DisallowedVotesDuringBootstrap"):
        assert ctor in texts[9] and ctor not in texts[10] and ctor not in texts[11], ctor
    # The return-account checks are skipped in the bootstrap phase (Gov.hs:510-526).
    for ctor in (
        "ProposalReturnAccountDoesNotExist",
        "TreasuryWithdrawalReturnAccountsDoNotExist",
    ):
        assert ctor not in texts[9] and ctor in texts[10] and ctor in texts[11], ctor
    # hardforkConwayDisallowUnelectedCommitteeFromVoting: GOV from PV 11, MEMPOOL before.
    assert "UnelectedCommitteeVoters" in texts[11]
    assert "UnelectedCommitteeVoters" not in texts[9] + texts[10]
    assert "ConwayMempoolFailure" in texts[9] and "ConwayMempoolFailure" in texts[10]
    assert "ConwayMempoolFailure" not in texts[11]
    for pv in META["pvs"]:
        rows = _rows(pv)
        assert (
            sum(r["accepted"] for r in rows) >= 15 and sum(not r["accepted"] for r in rows) >= 35
        )
    # The one decode-stage rejection: a hard fork to major 13 from PV 11.
    decoded = [(pv, r["name"]) for pv in META["pvs"] for r in _rows(pv) if r["stage"] == "decode"]
    assert decoded == [(11, "a20-hf-after-g6-two-majors")]
