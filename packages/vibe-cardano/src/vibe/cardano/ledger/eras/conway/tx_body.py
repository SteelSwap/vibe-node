"""Conway transaction bodies: the contract for ``Cardano.Ledger.Conway.TxBody``.

The body is memoized: its TxId is Blake2b-256 of the bytes it was decoded
from, never of a re-encoding. Module m7.1.11 (conway-tx) fills the stubs.

Haskell counterpart (11.2.4 pins, ``B`` =
vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/TxBody.hs).

Placeholders until the owning modules land a contract (each switches in the
PR that lands the type): ``Coin`` and ``SlotNo`` are ``int`` and ``Network`` is
the ``int`` network id (m7.4.1); ``MultiAsset`` (m7.1.8) is ``object``.
``StrictMaybe X`` is ``X | None``; ``OSet`` is a ``tuple`` in wire order.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.binary.memo_bytes import MemoBytes
from vibe.cardano.ledger.core.address import AccountAddress
from vibe.cardano.ledger.core.keys import KeyHash, ScriptIntegrityHash, TxAuxDataHash
from vibe.cardano.ledger.core.tx_in import TxId, TxIn
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    ProposalProcedure,
    VotingProcedures,
)
from vibe.cardano.ledger.eras.conway.tx_cert import ConwayTxCert
from vibe.cardano.ledger.eras.conway.tx_out import SizedTxOut

__haskell_api__ = "Cardano.Ledger.Conway.TxBody"


@dataclass(frozen=True, slots=True)
class ConwayTxBodyRaw:
    """The body's fields, in Haskell's field order, with CBOR map keys noted.

    Haskell: ``data ConwayTxBodyRaw l era`` (B:123-145); decoder ``SparseKeyed
    "TxBodyRaw"`` with required keys 0, 1, 2 (B:182-269; fields B:191-260). ``ValidityInterval``
    (keys 3 and 8) is flattened into ``invalid_before`` / ``invalid_hereafter``.

    Attributes:
        spend_inputs: Key 0, ``ctbrSpendInputs``.
        collateral_inputs: Key 13, ``ctbrCollateralInputs``.
        reference_inputs: Key 18, ``ctbrReferenceInputs``.
        outputs: Key 1, ``ctbrOutputs``.
        collateral_return: Key 16, ``ctbrCollateralReturn``.
        total_collateral: Key 17, ``ctbrTotalCollateral``.
        certs: Key 4, ``ctbrCerts`` (``OSet``).
        withdrawals: Key 5, ``ctbrWithdrawals``
            (``Withdrawals``, vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Address.hs:980).
        fee: Key 2, ``ctbrFee``.
        invalid_before: Key 8, ``invalidBefore`` of ``ctbrVldt``.
        invalid_hereafter: Key 3, ``invalidHereafter`` of ``ctbrVldt``.
        req_signer_hashes: Key 14, ``ctbrReqSignerHashes``.
        mint: Key 9, ``ctbrMint`` (``MultiAsset``, placeholder).
        script_integrity_hash: Key 11, ``ctbrScriptIntegrityHash``.
        aux_data_hash: Key 7, ``ctbrAuxDataHash``.
        network_id: Key 15, ``ctbrNetworkId``.
        voting_procedures: Key 19, ``ctbrVotingProcedures``.
        proposal_procedures: Key 20, ``ctbrProposalProcedures`` (``OSet``).
        current_treasury_value: Key 21, ``ctbrCurrentTreasuryValue``.
        treasury_donation: Key 22, ``ctbrTreasuryDonation`` (0 when absent).
    """

    spend_inputs: frozenset[TxIn]
    collateral_inputs: frozenset[TxIn]
    reference_inputs: frozenset[TxIn]
    outputs: tuple[SizedTxOut, ...]
    collateral_return: SizedTxOut | None
    total_collateral: int | None
    certs: tuple[ConwayTxCert, ...]
    withdrawals: Mapping[AccountAddress, int]
    fee: int
    invalid_before: int | None
    invalid_hereafter: int | None
    req_signer_hashes: frozenset[KeyHash]
    mint: object
    script_integrity_hash: ScriptIntegrityHash | None
    aux_data_hash: TxAuxDataHash | None
    network_id: int | None
    voting_procedures: VotingProcedures
    proposal_procedures: tuple[ProposalProcedure, ...]
    current_treasury_value: int | None
    treasury_donation: int


@dataclass(frozen=True, slots=True)
class ConwayTxBody:
    """A memoized Conway transaction body.

    Haskell: ``newtype TxBody l ConwayEra = MkConwayTxBody (MemoBytes
    (ConwayTxBodyRaw l ConwayEra))`` (B:322); ``pattern ConwayTxBody`` (B:475-583).
    """

    memo: MemoBytes[ConwayTxBodyRaw]

    def tx_id(self) -> TxId:
        """Blake2b-256 of the body's original bytes.

        Haskell: ``txIdTxBody = TxId . hashAnnotated``
        (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core.hs:674-675).
        """
        raise NotImplementedError("m7.1.11 conway-tx")


def decode_conway_tx_body(d: Decoder) -> ConwayTxBody:
    """Decode a body, memoizing its bytes. Unknown keys, duplicate keys and missing
    required keys fail; several optional fields reject empty values.

    Haskell: ``DecCBOR (ConwayTxBodyRaw l ConwayEra)`` (B:182-269) under the
    ``Mem`` deriving of ``TxBody l ConwayEra`` (B:274-277).
    """
    raise NotImplementedError("m7.1.11 conway-tx")
