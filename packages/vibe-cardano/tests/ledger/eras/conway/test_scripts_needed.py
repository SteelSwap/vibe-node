"""M7.4.7: the certifying and proposing parts of ``getConwayScriptsNeeded``.

Transcribed from cardano-ledger 8af7a3a9 (no 11.2.4 oracle op computes scripts needed):
``getScriptWitnessConwayTxCert`` (eras/conway/impl/src/Cardano/Ledger/Conway/TxCert.hs:
809-830), ``certifyingScriptsNeeded`` and ``proposingScriptsNeeded``
(Conway/UTxO.hs:75-105) over ``zipAsIxItem`` (Alonzo/UTxO.hs:364-368). The index of a
purpose is the item's position among all items, those that need no script included,
because it is the redeemer pointer (``ConwayCertifying (AsIx ix)``, tag 2;
``ConwayProposing``, tag 5).
"""

from __future__ import annotations

import pytest

from vibe.cardano.binary.memo_bytes import SafeHash
from vibe.cardano.core_types import KeyHash, ScriptHash
from vibe.cardano.ledger.core.address import AccountAddress, AccountId
from vibe.cardano.ledger.core.credential import key_hash_obj, script_hash_obj
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    Anchor,
    InfoAction,
    ParameterChange,
    ProposalProcedure,
    TreasuryWithdrawals,
)
from vibe.cardano.ledger.eras.conway.scripts import (
    AsIxItem,
    ConwayPurposeAsIxItem,
    ConwayPurposeTag,
)
from vibe.cardano.ledger.eras.conway.tx_cert import (
    ConwayAuthCommitteeHotKey,
    ConwayDelegCert,
    ConwayRegCert,
    ConwayRegDelegCert,
    ConwayRegDRep,
    ConwayResignCommitteeColdKey,
    ConwayUnRegCert,
    ConwayUnRegDRep,
    ConwayUpdateDRep,
    DelegStake,
    RetirePool,
)
from vibe.cardano.ledger.eras.conway.utxo import (
    certifying_scripts_needed,
    get_script_witness_conway_tx_cert,
    proposing_scripts_needed,
)

SH = ScriptHash(b"\x5c" * 28)
KH = KeyHash(b"\x4b" * 28)
SCRIPT = script_hash_obj(bytes(SH))
KEY = key_hash_obj(bytes(KH))
POOL = KeyHash(b"\x70" * 28)
ANCHOR = Anchor("https://example.com", SafeHash(bytes(32)))


@pytest.mark.parametrize(
    ("cert", "want"),
    [
        # ConwayRegCert _ SNothing -> Nothing (no deposit: no witness at all)
        (ConwayRegCert(SCRIPT, None), None),
        (ConwayRegCert(SCRIPT, 2_000_000), SH),
        (ConwayRegCert(KEY, 2_000_000), None),
        (ConwayUnRegCert(SCRIPT, None), SH),
        (ConwayUnRegCert(SCRIPT, 2_000_000), SH),
        (ConwayDelegCert(SCRIPT, DelegStake(POOL)), SH),
        (ConwayDelegCert(KEY, DelegStake(POOL)), None),
        (ConwayRegDelegCert(SCRIPT, DelegStake(POOL), 2_000_000), SH),
        # PoolIds can't be Scripts
        (RetirePool(POOL, 7), None),
        (ConwayAuthCommitteeHotKey(SCRIPT, KEY), SH),
        (ConwayAuthCommitteeHotKey(KEY, SCRIPT), None),  # the cold credential witnesses
        (ConwayResignCommitteeColdKey(SCRIPT, None), SH),
        (ConwayRegDRep(SCRIPT, 500, None), SH),
        (ConwayUnRegDRep(SCRIPT, 500), SH),
        (ConwayUpdateDRep(SCRIPT, ANCHOR), SH),
        (ConwayUpdateDRep(KEY, None), None),
    ],
)
def test_get_script_witness_conway_tx_cert(cert: object, want: ScriptHash | None) -> None:
    assert get_script_witness_conway_tx_cert(cert) == want  # type: ignore[arg-type]


def test_certifying_indices_count_every_certificate() -> None:
    certs = [
        ConwayRegCert(SCRIPT, None),  # 0: no witness
        ConwayDelegCert(SCRIPT, DelegStake(POOL)),  # 1
        RetirePool(POOL, 3),  # 2: pool
        ConwayUnRegDRep(SCRIPT, 500),  # 3
    ]
    got = certifying_scripts_needed(certs)  # type: ignore[arg-type]
    assert got == [
        (ConwayPurposeAsIxItem(ConwayPurposeTag.CERTIFYING, AsIxItem(1, certs[1])), SH),
        (ConwayPurposeAsIxItem(ConwayPurposeTag.CERTIFYING, AsIxItem(3, certs[3])), SH),
    ]
    assert [p.as_ix() for p, _ in got] == [(2, 1), (2, 3)]


def _proposal(action: object) -> ProposalProcedure:
    return ProposalProcedure(1, AccountAddress(0, AccountId(KEY)), action, ANCHOR)  # type: ignore[arg-type]


def test_proposing_needs_the_guardrails_script_of_parameter_changes_and_withdrawals() -> None:
    props = [
        _proposal(InfoAction()),  # 0
        _proposal(ParameterChange(None, object(), SH)),  # 1
        _proposal(ParameterChange(None, object(), None)),  # 2: no guardrails script
        _proposal(TreasuryWithdrawals({}, SH)),  # 3
    ]
    got = proposing_scripts_needed(props)
    assert [(p.as_ix(), h) for p, h in got] == [((5, 1), SH), ((5, 3), SH)]
    assert got[0][0].as_ix_item.as_item is props[1]


def test_nothing_needed_from_nothing() -> None:
    assert certifying_scripts_needed([]) == []
    assert proposing_scripts_needed([]) == []
