"""Conway's ``EraUTxO`` functions: the reference-script size and fee, and scripts needed.

Ports, at the cardano-node 11.2.4 pins, ``txNonDistinctRefScriptsSize`` and
``getConwayMinFeeTxUtxo`` from
``vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/UTxO.hs``
(``UTxO.hs`` below) and ``getReferenceScriptsNonDistinct`` from
``vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/UTxO.hs``
(``Babbage/UTxO.hs``).

It also holds the certifying and proposing parts of ``getConwayScriptsNeeded``
(UTxO.hs:62-105), over typed certificates and proposals. The spending, withdrawing,
minting and voting parts wait on the address and credential types of #265 (the
``TxIn``/``AccountAddress``/``Voter`` order of ``Map.keys``) and on ``MultiAsset``
(m7.1.8).

The in-state output (:class:`vibe.cardano.ledger.core.tx_out.CompactTxOut`, m7.4.4)
does not yet expose its reference script, and the transaction body's input sets
come from m7.1.11's typed transaction. So the caller passes the two input sets and a
function from an output to the original-bytes size of its reference script.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import TYPE_CHECKING, Any

from vibe.cardano.ledger.core.credential import ScriptHashObj
from vibe.cardano.ledger.eras.conway.governance.procedures import (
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
    ConwayTxCert,
    ConwayUnRegCert,
    ConwayUnRegDRep,
    ConwayUpdateDRep,
    RegPool,
    RetirePool,
)
from vibe.cardano.ledger.eras.conway.tx_fee import get_conway_min_fee_tx

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.coin import Coin
    from vibe.cardano.ledger.core.credential import Credential
    from vibe.cardano.ledger.core.keys import ScriptHash
    from vibe.cardano.ledger.core.plutus.ex_units import ExUnits
    from vibe.cardano.ledger.core.state.utxo import UTxO
    from vibe.cardano.ledger.core.tx_in import TxIn
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams

__all__ = [
    "ScriptsNeeded",
    "certifying_scripts_needed",
    "get_conway_min_fee_tx_utxo",
    "get_script_witness_conway_tx_cert",
    "proposing_scripts_needed",
    "tx_non_distinct_ref_scripts_size",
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
    size: int,
    total_ex_units: ExUnits,
    utxo: UTxO,
    inputs: Iterable[TxIn],
    reference_inputs: Iterable[TxIn],
    ref_script_size: RefScriptSize,
) -> Coin:
    """``getMinFeeTx pparams tx (txNonDistinctRefScriptsSize utxo tx)``.

    Haskell: ``getConwayMinFeeTxUtxo`` (UTxO.hs:149-158), Conway's
    ``getMinFeeTxUtxo`` (UTxO.hs:134). The transaction is passed as its parts until
    m7.1.11 lands the typed one.
    """
    ref_size = tx_non_distinct_ref_scripts_size(utxo, inputs, reference_inputs, ref_script_size)
    return get_conway_min_fee_tx(pp, size, total_ex_units, ref_size)


# ---------------------------------------------------------------------------
# getConwayScriptsNeeded: the certifying and proposing parts (UTxO.hs:62-105)
# ---------------------------------------------------------------------------


def _cred_script_hash(cred: Credential) -> ScriptHash | None:
    """``credScriptHash`` (cardano-ledger-core Credential.hs): the hash of a script credential.

    Written over main's credential classes; #265 brings ``cred_script_hash`` to
    :mod:`vibe.cardano.ledger.core.credential`, which replaces this.
    """
    return cred.script_hash if isinstance(cred, ScriptHashObj) else None


def get_script_witness_conway_tx_cert(cert: ConwayTxCert) -> ScriptHash | None:
    """The script that must witness a certificate, if its credential is a script.

    A registration without a deposit (``ConwayRegCert _ SNothing``, the Shelley-style
    ``RegTxCert``) needs no witness; a pool certificate never has a script.

    Haskell: ``getScriptWitnessConwayTxCert`` (Conway/TxCert.hs:809-830), Conway's
    ``getScriptWitnessTxCert`` (TxCert.hs:126).
    """
    match cert:
        case ConwayRegCert(credential=cred, deposit=deposit):
            return None if deposit is None else _cred_script_hash(cred)
        case (
            ConwayUnRegCert(credential=cred)
            | ConwayDelegCert(credential=cred)
            | ConwayRegDelegCert(credential=cred)
        ):
            return _cred_script_hash(cred)
        case RegPool() | RetirePool():
            return None
        case (
            ConwayAuthCommitteeHotKey(cold_credential=cred)
            | ConwayResignCommitteeColdKey(cold_credential=cred)
        ):
            return _cred_script_hash(cred)
        case ConwayRegDRep(credential=cred) | ConwayUnRegDRep(credential=cred):
            return _cred_script_hash(cred)
        case ConwayUpdateDRep(credential=cred):
            return _cred_script_hash(cred)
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
