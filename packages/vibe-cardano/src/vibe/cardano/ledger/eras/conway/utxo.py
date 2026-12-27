"""Conway's ``EraUTxO`` functions: the reference-script size and fee, and scripts needed.

Ports, at the cardano-node 11.2.4 pins, ``txNonDistinctRefScriptsSize`` and
``getConwayMinFeeTxUtxo`` from
``vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/UTxO.hs``
(``UTxO.hs`` below) and ``getReferenceScriptsNonDistinct`` from
``vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/UTxO.hs``
(``Babbage/UTxO.hs``).

It also holds ``getConwayScriptsNeeded`` (UTxO.hs:62-105): the certifying and
proposing parts over typed certificates and proposals (m7.4.7), and the spending,
withdrawing, minting and voting parts with the whole (m7.4.8, for UTXOW), each index
over the ``Ord`` of ``TxIn``, ``AccountAddress``, ``PolicyID`` and ``Voter``
(``credScriptHash``, cardano-ledger-core Credential.hs:214-217). Checked against
Haskell in m7.4.7 (tests/conformance/differential/tx/test_scripts_needed_oracle.py,
test_scripts_needed_preview.py), and
``getConwayWitsVKeyNeeded`` (UTxO.hs:172-194) over ``getShelleyWitsVKeyNeededNoGov``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/UTxO.hs:205-245).

:func:`tx_non_distinct_ref_scripts_size` takes the two input sets and a function from an
output to the original-bytes size of its reference script (the in-state
:class:`vibe.cardano.ledger.core.tx_out.CompactTxOut` exposes it, m7.4.4);
:func:`get_conway_min_fee_tx_utxo` reads them from the typed transaction (M7.4.5).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from vibe.cardano.ledger.core.credential import cred_script_hash
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    CommitteeVoter,
    DRepVoter,
    ParameterChange,
    ProposalProcedure,
    TreasuryWithdrawals,
    Voter,
    VotingProcedures,
    voter_ord,
)
from vibe.cardano.ledger.eras.conway.scripts import (
    AsIxItem,
    ConwayPurposeAsIxItem,
    ConwayPurposeTag,
)
from vibe.cardano.ledger.eras.conway.tx import get_conway_min_fee_tx
from vibe.cardano.ledger.eras.conway.tx_cert import (
    ConwayAuthCommitteeHotKey,
    ConwayDelegCert,
    ConwayRegCert,
    ConwayRegDelegCert,
    ConwayRegDRep,
    ConwayResignCommitteeColdKey,
    ConwayTxCert,
    ConwayUnRegCert,
    ConwayUnRegDRep,
    ConwayUpdateDRep,
    RegPool,
    RetirePool,
)

if TYPE_CHECKING:
    from vibe.cardano.core_types import Credential, KeyHash, ScriptHash, TxIn
    from vibe.cardano.ledger.core.address import AccountAddress
    from vibe.cardano.ledger.core.coin import Coin
    from vibe.cardano.ledger.core.state.utxo import UTxO
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
    from vibe.cardano.ledger.eras.conway.tx import ConwayTx
    from vibe.cardano.ledger.eras.conway.tx_body import ConwayTxBodyRaw

__all__ = [
    "ScriptsNeeded",
    "certifying_scripts_needed",
    "get_conway_min_fee_tx_utxo",
    "get_conway_scripts_needed",
    "get_conway_wits_vkey_needed",
    "get_script_witness_conway_tx_cert",
    "get_scripts_hashes_needed",
    "get_shelley_wits_vkey_needed_no_gov",
    "get_vkey_witness_conway_tx_cert",
    "minting_scripts_needed",
    "proposing_scripts_needed",
    "spending_scripts_needed",
    "tx_non_distinct_ref_scripts_size",
    "voter_witnesses",
    "voting_scripts_needed",
    "withdrawing_scripts_needed",
]

#: ``AlonzoScriptsNeeded``: ``[(PlutusPurpose AsIxItem era, ScriptHash)]``, in the order
#: the parts produce them (Alonzo/UTxO.hs:102-104).
ScriptsNeeded = list[tuple[ConwayPurposeAsIxItem, "ScriptHash"]]

#: ``txOut ^. referenceScriptTxOutL`` as the ``originalBytesSize`` of the script, or
#: ``None`` for ``SNothing``.
RefScriptSize = Callable[[Any], int | None]


def tx_non_distinct_ref_scripts_size(
    utxo: UTxO,
    inputs: Iterable[TxIn],
    reference_inputs: Iterable[TxIn],
    ref_script_size: RefScriptSize,
) -> int:
    """Total size of the reference scripts the transaction's inputs point at.

    The inputs are ``referenceInputs ∪ inputs``: a ``TxIn`` in both counts once. A
    script reached through several distinct inputs counts once per input (the
    ``NonDistinct``): there is never a reason to include such an input, so it pays.
    Inputs missing from ``utxo`` contribute nothing (``Map.restrictKeys``). The size
    is ``originalBytesSize``: the script's original bytes, for a Plutus script its
    ``PlutusBinary`` (Alonzo/Scripts.hs:552-555), never a re-encoding.

    Haskell: ``txNonDistinctRefScriptsSize`` (UTxO.hs:160-170) over
    ``getReferenceScriptsNonDistinct`` (Babbage/UTxO.hs:157-166).
    """
    outs = utxo.un_utxo
    total = 0
    for txin in set(reference_inputs).union(inputs):
        out = outs.get(txin)
        if out is None:
            continue
        size = ref_script_size(out)
        if size is not None:
            total += size
    return total


def get_conway_min_fee_tx_utxo(
    pp: ConwayPParams,
    tx: ConwayTx,
    utxo: UTxO,
    ref_script_size: RefScriptSize | None = None,
) -> Coin:
    """``getMinFeeTx pparams tx (txNonDistinctRefScriptsSize utxo tx)``.

    The inputs are the body's spending inputs (``inputsTxBodyL``) and reference inputs
    (``referenceInputsTxBodyL``). ``ref_script_size`` reads an output's reference-script
    size; the default is
    :func:`vibe.cardano.ledger.eras.conway.rules.bbody.ref_script_original_size`
    (``originalBytesSize``, for an in-state ``CompactTxOut`` or a wire output).

    Haskell: ``getConwayMinFeeTxUtxo`` (UTxO.hs:149-158), Conway's ``getMinFeeTxUtxo``
    (UTxO.hs:134).
    """
    if ref_script_size is None:
        from vibe.cardano.ledger.eras.conway.rules.bbody import ref_script_original_size

        ref_script_size = ref_script_original_size
    raw = tx.body.raw
    ref_size = tx_non_distinct_ref_scripts_size(
        utxo, raw.spend_inputs, raw.reference_inputs, ref_script_size
    )
    return get_conway_min_fee_tx(pp, tx, ref_size)


# ---------------------------------------------------------------------------
# getConwayScriptsNeeded: the certifying and proposing parts (UTxO.hs:62-105)
# ---------------------------------------------------------------------------


def get_script_witness_conway_tx_cert(cert: ConwayTxCert) -> ScriptHash | None:
    """The script that must witness a certificate, if its credential is a script.

    A registration without a deposit (``ConwayRegCert _ SNothing``, the Shelley-style
    ``RegTxCert``) needs no witness; a pool certificate never has a script.

    Haskell: ``getScriptWitnessConwayTxCert`` (Conway/TxCert.hs:809-830), Conway's
    ``getScriptWitnessTxCert`` (TxCert.hs:126).
    """
    match cert:
        case ConwayRegCert(credential=cred, deposit=deposit):
            return None if deposit is None else cred_script_hash(cred)
        case (
            ConwayUnRegCert(credential=cred)
            | ConwayDelegCert(credential=cred)
            | ConwayRegDelegCert(credential=cred)
        ):
            return cred_script_hash(cred)
        case RegPool() | RetirePool():
            return None
        case (
            ConwayAuthCommitteeHotKey(cold_credential=cred)
            | ConwayResignCommitteeColdKey(cold_credential=cred)
        ):
            return cred_script_hash(cred)
        case ConwayRegDRep(credential=cred) | ConwayUnRegDRep(credential=cred):
            return cred_script_hash(cred)
        case ConwayUpdateDRep(credential=cred):
            return cred_script_hash(cred)
    raise TypeError(f"not a ConwayTxCert: {type(cert).__name__}")


def _zip_as_ix_item(
    tag: ConwayPurposeTag, items: Iterable[Any], script_hash: Callable[[Any], ScriptHash | None]
) -> ScriptsNeeded:
    """``catMaybes (zipAsIxItem xs f)``: index every item by its position, keep those with a
    script (``zipAsIxItem``, Alonzo/UTxO.hs:364-368).

    The index counts every item, also those that need no script.
    """
    out: ScriptsNeeded = []
    for ix, item in enumerate(items):
        h = script_hash(item)
        if h is not None:
            out.append((ConwayPurposeAsIxItem(tag, AsIxItem(ix, item)), h))
    return out


def certifying_scripts_needed(certs: Sequence[ConwayTxCert]) -> ScriptsNeeded:
    """``certifyingScriptsNeeded``: ``CertifyingPurpose`` of each script-witnessed certificate.

    ``certs`` in the order of the body's ``OSet`` (``certsTxBodyL``), as decoded.

    Haskell: ``getConwayScriptsNeeded`` (UTxO.hs:75-80).
    """
    return _zip_as_ix_item(ConwayPurposeTag.CERTIFYING, certs, get_script_witness_conway_tx_cert)


def _proposal_script_hash(proposal: ProposalProcedure) -> ScriptHash | None:
    """``getProposalScriptHash`` (UTxO.hs:100-105): the guardrails script of a parameter
    change or a treasury withdrawal, when the proposal names one.
    """
    match proposal.gov_action:
        case (
            ParameterChange(guardrails_script_hash=h)
            | TreasuryWithdrawals(guardrails_script_hash=h)
        ):
            return h
    return None


def proposing_scripts_needed(proposals: Sequence[ProposalProcedure]) -> ScriptsNeeded:
    """``proposingScriptsNeeded``: ``ProposingPurpose`` of each proposal with a guardrails script.

    ``proposals`` in the body's order (``proposalProceduresTxBodyL``, an ``OSet``).

    Haskell: ``getConwayScriptsNeeded`` (UTxO.hs:94-105).
    """
    return _zip_as_ix_item(ConwayPurposeTag.PROPOSING, proposals, _proposal_script_hash)


# ---------------------------------------------------------------------------
# getConwayScriptsNeeded: the spending, withdrawing, minting and voting parts, and the
# whole (UTxO.hs:62-105), for UTXOW (m7.4.8)
# ---------------------------------------------------------------------------


def spending_scripts_needed(utxo: UTxO, spend_inputs: Iterable[TxIn]) -> ScriptsNeeded:
    """``getSpendingScriptsNeeded`` (Alonzo/UTxO.hs:370-383): ``SpendingPurpose`` of each
    spent input whose output in ``utxo`` is locked by a script.

    The index is the input's position in ``Set TxIn`` order (by transaction id, then
    index), counting every input, also those missing from ``utxo``.
    """
    from vibe.cardano.ledger.eras.alonzo.utxo import get_script_hash

    outs = utxo.un_utxo

    def script_of(txin: TxIn) -> ScriptHash | None:
        out = outs.get(txin)
        return None if out is None else get_script_hash(out.compact_addr())

    return _zip_as_ix_item(ConwayPurposeTag.SPENDING, sorted(spend_inputs), script_of)


def withdrawing_scripts_needed(withdrawals: Mapping[AccountAddress, int]) -> ScriptsNeeded:
    """``getWithdrawingScriptsNeeded`` (Alonzo/UTxO.hs:385-394): ``WithdrawingPurpose`` of each
    script-credential account, over ``Map.keys`` in ``Ord AccountAddress`` order.
    """
    from vibe.cardano.ledger.eras.conway.governance._wire import account_address_key

    accounts = sorted(withdrawals, key=account_address_key)
    return _zip_as_ix_item(
        ConwayPurposeTag.WITHDRAWING,
        accounts,
        lambda a: cred_script_hash(a.account_id.credential),
    )


def minting_scripts_needed(mint: Any) -> ScriptsNeeded:
    """``getMintingScriptsNeeded`` (Alonzo/UTxO.hs:403-411): ``MintingPurpose`` of every policy
    (``mintedTxBodyF``, the policy ids in ``Set`` order), each its own script hash.
    """
    policies = sorted(bytes(p) for p in mint)
    return _zip_as_ix_item(ConwayPurposeTag.MINTING, policies, lambda p: p)


def voting_scripts_needed(voting_procedures: VotingProcedures) -> ScriptsNeeded:
    """``votingScriptsNeeded`` (UTxO.hs:82-92): ``VotingPurpose`` of each committee or DRep
    voter with a script credential, over ``Map.keys`` in ``Ord Voter`` order.
    """

    def script_of(voter: Voter) -> ScriptHash | None:
        if isinstance(voter, CommitteeVoter | DRepVoter):
            return cred_script_hash(voter.credential)
        return None  # StakePoolVoter

    voters = sorted(voting_procedures.procedures, key=voter_ord)
    return _zip_as_ix_item(ConwayPurposeTag.VOTING, voters, script_of)


def get_conway_scripts_needed(utxo: UTxO, body: ConwayTxBodyRaw) -> ScriptsNeeded:
    """``getConwayScriptsNeeded`` (UTxO.hs:62-105): spending, withdrawing, certifying, minting,
    voting, then proposing.
    """
    return (
        spending_scripts_needed(utxo, body.spend_inputs)
        + withdrawing_scripts_needed(body.withdrawals)
        + certifying_scripts_needed(body.certs)
        + minting_scripts_needed(body.mint)
        + voting_scripts_needed(body.voting_procedures)
        + proposing_scripts_needed(body.proposal_procedures)
    )


def get_scripts_hashes_needed(needed: ScriptsNeeded) -> frozenset[ScriptHash]:
    """``getAlonzoScriptsHashesNeeded`` (Alonzo/UTxO.hs:241-242): the set of the needed hashes."""
    return frozenset(h for _, h in needed)


# ---------------------------------------------------------------------------
# getConwayWitsVKeyNeeded (UTxO.hs:172-194)
# ---------------------------------------------------------------------------


def _cred_key_hash(cred: Credential) -> KeyHash | None:
    """``credKeyHashWitness`` (cardano-ledger-core Credential.hs): a key credential's hash."""
    from vibe.cardano.ledger.core.credential import cred_key_hash

    return cred_key_hash(cred)


def get_vkey_witness_conway_tx_cert(cert: ConwayTxCert) -> KeyHash | None:
    """The key that must sign for a certificate, if its credential is a key.

    A registration without a deposit needs none; a pool certificate needs the pool's
    key (``poolCertKeyHashWitness``, cardano-ledger-core Core/TxCert.hs:162-165).

    Haskell: ``getVKeyWitnessConwayTxCert`` and ``conwayGovCertVKeyWitness``
    (Conway/TxCert.hs:832-850).
    """
    match cert:
        case ConwayRegCert(credential=cred, deposit=deposit):
            return None if deposit is None else _cred_key_hash(cred)
        case (
            ConwayUnRegCert(credential=cred)
            | ConwayDelegCert(credential=cred)
            | ConwayRegDelegCert(credential=cred)
        ):
            return _cred_key_hash(cred)
        case RegPool(params=spp):
            return spp.spp_id
        case RetirePool(pool_id=pool_id):
            return pool_id
        case (
            ConwayAuthCommitteeHotKey(cold_credential=cred)
            | ConwayResignCommitteeColdKey(cold_credential=cred)
        ):
            return _cred_key_hash(cred)
        case ConwayRegDRep(credential=cred) | ConwayUnRegDRep(credential=cred):
            return _cred_key_hash(cred)
        case ConwayUpdateDRep(credential=cred):
            return _cred_key_hash(cred)
    raise TypeError(f"not a ConwayTxCert: {type(cert).__name__}")


def _input_author(out: Any) -> KeyHash | None:
    """``Addr _ (KeyHashObj pay) _ -> pay``; ``AddrBootstrap b -> bootstrapKeyHash b``."""
    from vibe.cardano.ledger.core.address import (
        BootstrapAddress,
        bootstrap_key_hash,
        is_bootstrap_addr_bytes,
        payment_credential_of_bytes,
    )

    raw = out.compact_addr()
    if is_bootstrap_addr_bytes(raw):
        return bootstrap_key_hash(BootstrapAddress(raw))  # type: ignore[return-value]
    cred = payment_credential_of_bytes(raw)
    return None if cred is None else _cred_key_hash(cred)


def get_shelley_wits_vkey_needed_no_gov(utxo: UTxO, body: ConwayTxBodyRaw) -> frozenset[KeyHash]:
    """``getShelleyWitsVKeyNeededNoGov`` (Shelley/UTxO.hs:205-245), over a Conway body.

    The union of the certificates' keys (``getVKeyWitnessTxCert``), the payment keys of
    the spent and collateral outputs found in ``utxo`` (``spendableInputsTxBodyF``,
    Alonzo/TxBody.hs:307-313; a Byron address's root), the owners of every pool
    registration, and the key-credential accounts withdrawn from.
    """
    needed: set[KeyHash] = set()
    for cert in body.certs:
        k = get_vkey_witness_conway_tx_cert(cert)
        if k is not None:
            needed.add(k)
        if isinstance(cert, RegPool):
            needed.update(cert.params.spp_owners)
    outs = utxo.un_utxo
    for txin in body.spend_inputs | body.collateral_inputs:
        out = outs.get(txin)
        if out is not None:
            k = _input_author(out)
            if k is not None:
                needed.add(k)
    for account in body.withdrawals:
        k = _cred_key_hash(account.account_id.credential)
        if k is not None:
            needed.add(k)
    return frozenset(bytes(k) for k in needed)  # type: ignore[misc]


def voter_witnesses(voting_procedures: VotingProcedures) -> frozenset[KeyHash]:
    """``voterWitnesses`` (UTxO.hs:182-194): committee and DRep key credentials, pool ids."""
    out: set[KeyHash] = set()
    for voter in voting_procedures.procedures:
        if isinstance(voter, CommitteeVoter | DRepVoter):
            k = _cred_key_hash(voter.credential)
            if k is not None:
                out.add(k)
        else:
            out.add(voter.pool_id)
    return frozenset(bytes(k) for k in out)  # type: ignore[misc]


def get_conway_wits_vkey_needed(utxo: UTxO, body: ConwayTxBodyRaw) -> frozenset[KeyHash]:
    """``getConwayWitsVKeyNeeded`` (UTxO.hs:172-180), Conway's ``getWitsVKeyNeeded`` (which
    ignores the ``CertState``, UTxO.hs:132): the Shelley set, the required signers and the
    voters' keys.
    """
    return (
        get_shelley_wits_vkey_needed_no_gov(utxo, body)
        | frozenset(bytes(k) for k in body.req_signer_hashes)  # type: ignore[misc]
        | voter_witnesses(body.voting_procedures)
    )
