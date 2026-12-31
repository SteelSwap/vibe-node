"""Conway transaction bodies: the contract for ``Cardano.Ledger.Conway.TxBody``.

The body is memoized: its TxId is Blake2b-256 of the bytes it was decoded
from, never of a re-encoding (SER-10).

Design D-I1 (wave I): the decoder is the pycardano fork's, re-exported by the facade
as ``TxBody`` (``pycardano.transaction.TransactionBody``), run at the decoder's
protocol version (decision 2). It applies the rules of Haskell's ``DecCBOR
(ConwayTxBodyRaw l ConwayEra)`` instance, ``SparseKeyed "TxBodyRaw"`` (B:182-269): the required keys 0, 1 and 2, no unknown key (Conway has no key 6, 10 or
12: ``invalidField``), no duplicate key, the ``fieldGuarded`` non-empty checks on keys
4, 5, 9, 13, 14, 18, 19 and 20, ``decodePositiveCoin`` on key 22, and every field's own
decoder; it keeps the body's original bytes (``original_cbor``). A
:class:`ConwayTxBody` is the Haskell-named view over that value: the fork's body plus
the typed record the ledger reads (:class:`ConwayTxBodyRaw`). In that record:

* the certificates (key 4), the votes (key 19) and the proposals (key 20) come from
  vibe's own decoders (m7.1.9: ``decode_conway_tx_cert``, ``decode_voting_procedures``,
  ``decode_proposal_procedure``), run on the memoized body's slices with the body's
  ``fieldGuarded`` checks and ``OSet`` decoding (:func:`decode_body_field`);
* the outputs and the collateral return are the fork's ``TxOut`` values with their
  original sizes (m7.1.8 :class:`SizedTxOut`);
* the other fields are the fork's decoded values, typed as the facade's types.

Haskell counterpart (11.2.4 pins, ``B`` =
vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/TxBody.hs).

Placeholders until the owning modules land a contract (each switches in the
PR that lands the type): ``Coin`` and ``SlotNo`` are ``int`` and ``Network`` is
the ``int`` network id (m7.4.1).
``StrictMaybe X`` is ``X | None``; ``OSet`` is a ``tuple`` in wire order.

Contracts import only contracts at import time; the implementation modules this one
calls (``binary.decoder``, ``governance._wire``) are imported inside the functions.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from vibe.cardano.binary.decoding import Decoder, DecoderErrorDeserialiseFailure, Version
from vibe.cardano.binary.memo_bytes import MemoBytes, SafeHash
from vibe.cardano.core_types import (
    KeyHash,
    MultiAsset,
    ScriptIntegrityHash,
    TxAuxDataHash,
    TxBody,
    TxId,
    TxIn,
    original_cbor,
)
from vibe.cardano.ledger.core.address import AccountAddress, decode_account_address
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    ProposalProcedure,
    VotingProcedures,
    decode_proposal_procedure,
    decode_voting_procedures,
)
from vibe.cardano.ledger.eras.conway.tx_cert import ConwayTxCert, decode_conway_tx_cert
from vibe.cardano.ledger.eras.conway.tx_out import SizedTxOut

__haskell_api__ = "Cardano.Ledger.Conway.TxBody"

__all__ = [
    "BODY_GUARDS",
    "ConwayTxBody",
    "ConwayTxBodyRaw",
    "all_inputs_tx_body",
    "conway_proposals_deposits",
    "conway_total_deposits_tx_body",
    "conway_total_refunds_tx_body",
    "conway_tx_body_view",
    "decode_body_field",
    "decode_conway_tx_body",
]

# The pycardano fork decodes protocol versions 2 to 11 (``pycardano._strict``);
# version 12 is Dijkstra (upgrade track).
_FORK_MAX_VERSION = 11

#: The body's ``fieldGuarded`` failure texts (``bodyFields``, B:199-255) for the fields
#: vibe decodes itself, ``emptyFailure fieldName "non-empty"`` (B:268-269).
BODY_GUARDS: Mapping[int, str] = {
    4: "TxBody: 'Certificates' must be non-empty when supplied",
    19: "TxBody: 'VotingProcedures' must be non-empty when supplied",
    20: "TxBody: 'ProposalProcedures' must be non-empty when supplied",
}


@dataclass(frozen=True, slots=True)
class ConwayTxBodyRaw:
    """The body's fields, in Haskell's field order, with CBOR map keys noted.

    Haskell: ``data ConwayTxBodyRaw l era`` (B:123-145); decoder ``DecCBOR
    (ConwayTxBodyRaw l ConwayEra)``, ``SparseKeyed "TxBodyRaw"`` with required keys 0, 1, 2
    (B:182-269; ``bodyFields`` B:191-260). ``ValidityInterval``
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
        mint: Key 9, ``ctbrMint`` (``MultiAsset``, the facade's; empty when absent).
        script_integrity_hash: Key 11, ``ctbrScriptIntegrityHash``.
        aux_data_hash: Key 7, ``ctbrAuxDataHash``.
        network_id: Key 15, ``ctbrNetworkId``.
        voting_procedures: Key 19, ``ctbrVotingProcedures`` (empty when absent).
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
    mint: MultiAsset
    script_integrity_hash: ScriptIntegrityHash | None
    aux_data_hash: TxAuxDataHash | None
    network_id: int | None
    voting_procedures: VotingProcedures
    proposal_procedures: tuple[ProposalProcedure, ...]
    current_treasury_value: int | None
    treasury_donation: int


def _body_bytes_of(tx_body: TxBody) -> bytes:
    raw = original_cbor(tx_body)
    if raw is None:
        raise ValueError("a ConwayTxBody is built only by decoding (no original bytes)")
    return raw


@dataclass(frozen=True, slots=True)
class ConwayTxBody:
    """A memoized Conway transaction body.

    Haskell: ``newtype TxBody l ConwayEra = MkConwayTxBody (MemoBytes
    (ConwayTxBodyRaw l ConwayEra))`` (B:322); ``pattern ConwayTxBody`` (B:475-583).

    Attributes:
        tx_body: The facade's ``TxBody`` (the pycardano fork's), which keeps the
            original bytes.
        raw: The typed fields (``mbRawType``).
    """

    tx_body: TxBody
    raw: ConwayTxBodyRaw

    @property
    def memo(self) -> MemoBytes[ConwayTxBodyRaw]:
        """``getMemoBytes``: the typed fields with the original bytes (shared, not copied)."""
        return MemoBytes(self.raw, self.original_bytes())

    def original_bytes(self) -> bytes:
        """``originalBytes`` (MemoBytes/Internal.hs:199-202): the bytes the body was decoded from."""
        return _body_bytes_of(self.tx_body)

    def safe_hash(self) -> SafeHash:
        """``hashAnnotated`` = ``getMemoSafeHash`` (B:289-290)."""
        return self.memo.safe_hash()

    def tx_id(self) -> TxId:
        """Blake2b-256 of the body's original bytes.

        Haskell: ``txIdTxBody = TxId . hashAnnotated``
        (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core.hs:674-675).
        """
        return TxId(bytes(self.safe_hash()))


def all_inputs_tx_body(body: ConwayTxBody) -> frozenset[TxIn]:
    """``allInputsTxBodyF``: the spending, collateral and reference inputs, as one set.

    Conway's is Babbage's (``allInputsTxBodyF = babbageAllInputsTxBodyF``,
    vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Tx.hs:96):
    ``babbageAllInputsTxBodyF`` is ``inputsTxBodyL `Set.union` collateralInputsTxBodyL
    `Set.union` referenceInputsTxBodyL``
    (vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/TxBody.hs:228-236).
    The keys the LedgerDB reads for a transaction (``getTransactionKeySets``) and a
    block (``neededTxInsForBlock``).
    """
    raw = body.raw
    return raw.spend_inputs | raw.collateral_inputs | raw.reference_inputs


# ---------------------------------------------------------------------------
# Deposits and refunds of a body (B:355-393)
# ---------------------------------------------------------------------------


def conway_proposals_deposits(pp: Any, body: ConwayTxBody) -> Any:
    """``numProposals <×> ppGovActionDeposit`` (``conwayProposalsDeposits``, B:381-389).

    The deposit *parameter* per proposal, not the proposal's own deposit field (GOV
    checks that the two agree).
    """
    from vibe.cardano.ledger.core.coin import Coin

    n = len(body.raw.proposal_procedures)
    return Coin(n * pp.cpp_gov_action_deposit.un_compact_coin)


def conway_total_deposits_tx_body(
    pp: Any, is_pool_registered: Callable[[KeyHash], bool], body: ConwayTxBody
) -> Any:
    """``getTotalDepositsTxBody`` of ``EraTxBody ConwayEra``: certificates and proposals.

    Haskell: ``conwayTotalDepositsTxBody`` (B:372-379):
    ``getTotalDepositsTxCerts pp isPoolRegisted (txBody ^. certsTxBodyL) <+>
    conwayProposalsDeposits pp txBody``.
    """
    from vibe.cardano.ledger.eras.conway.tx_cert import conway_total_deposits_tx_certs

    return conway_total_deposits_tx_certs(
        pp, is_pool_registered, body.raw.certs
    ) + conway_proposals_deposits(pp, body)


def conway_total_refunds_tx_body(
    pp: Any, lookup_staking_deposit: Callable[[Any], Any], body: ConwayTxBody
) -> Any:
    """``getTotalRefundsTxBody`` of ``EraTxBody ConwayEra`` (B:357-358): the certificates' refunds."""
    from vibe.cardano.ledger.eras.conway.tx_cert import conway_total_refunds_tx_certs

    return conway_total_refunds_tx_certs(pp, lookup_staking_deposit, body.raw.certs)


# ---------------------------------------------------------------------------
# Fields 4, 19 and 20: vibe's decoders under the body's guards
# ---------------------------------------------------------------------------


def _decode_oset(d: Decoder, element: Callable[[Decoder], Any], key: Callable[[Any], Any]) -> list:
    """``decodeOSet``: ``decodeSetLikeEnforceNoDuplicates (flip snoc) (\\oset -> (size oset,
    oset))``.

    ``snoc`` keeps the first of two equal elements (cardano-data
    Data/OSet/Strict.hs:170-174), so a duplicate leaves the size short of the count and
    the decode fails (``decodeOSet``, Data/OSet/Strict.hs:109-110; cardano-ledger-binary
    Decoder.hs:1057-1077). ``key`` is the element's ``Eq``.
    """
    from vibe.cardano.binary.decoder import decode_set_like_enforce_no_duplicates

    def finalize(items: list) -> tuple[int, list]:
        seen: dict[Any, Any] = {}
        for x in items:
            seen.setdefault(key(x), x)
        return len(seen), list(seen.values())

    return decode_set_like_enforce_no_duplicates(d, element, finalize)


def _proposal_key(p: ProposalProcedure) -> bytes:
    # ``Eq (ProposalProcedure era)`` is structural; the canonical encoding of the
    # value is equal exactly when the values are (``EncCBOR``, Procedures.hs:582-589).
    from vibe.cardano.ledger.eras.conway.governance._wire import enc_proposal_procedure

    return enc_proposal_procedure(p)


def decode_body_field(d: Decoder, field: int) -> Any:
    """Field 4, 19 or 20 of a Conway body: vibe's decoder and the body's ``fieldGuarded``.

    * 4: ``bodyFields 4 = fieldGuarded (emptyFailure "Certificates" "non-empty") OSet.null`` over
      ``OSet (ConwayTxCert era)`` (B:199-203);
    * 19: ``bodyFields 19 = fieldGuarded (emptyFailure "VotingProcedures" "non-empty") (null .
      unVotingProcedures)`` (B:242-246);
    * 20: ``bodyFields 20 = fieldGuarded (emptyFailure "ProposalProcedures" "non-empty")
      OSet.null`` over
      ``OSet (ProposalProcedure era)`` (B:247-251).

    ``fieldGuarded`` decodes the value, then fails if the guard holds
    (``fieldGuarded``, cardano-ledger-binary Decoding/Coders.hs:137-151): the failure is at the offset
    just after the value.

    Returns:
        A ``tuple`` of certificates (4), a :class:`VotingProcedures` (19) or a
        ``tuple`` of proposals (20).
    """
    if field == 4:
        certs = _decode_oset(d, decode_conway_tx_cert, lambda c: c)
        if not certs:
            d.fail(BODY_GUARDS[4])
        return tuple(certs)
    if field == 19:
        votes = decode_voting_procedures(d)
        if not votes.procedures:
            d.fail(BODY_GUARDS[19])
        return votes
    if field == 20:
        proposals = _decode_oset(d, decode_proposal_procedure, _proposal_key)
        if not proposals:
            d.fail(BODY_GUARDS[20])
        return tuple(proposals)
    raise ValueError(f"vibe decodes body fields 4, 19 and 20 itself, not {field}")


_OUTPUTS = 1
_COLLATERAL_RETURN = 16


def _vibe_fields(data: bytes, start: int, version: Version) -> dict[int, Any]:
    """Run :func:`decode_body_field` on each field 4/19/20 of the body map at ``data[start:]``.

    The outputs (key 1) and the collateral return (key 16) are the fork's, except for
    their native reference scripts, which :func:`~vibe.cardano.ledger.eras.conway.tx_out.check_native_script_ref`
    decodes with ``dec_timelock`` (M7.1.10b; the fork's ``NativeScript`` takes
    out-of-range integers).

    Offsets in a failure are offsets into ``data``. A typed ``DecoderError`` of a
    leaf decoder becomes a ``DeserialiseFailure`` where the decoder stopped, as
    ``decode_full`` reports it.
    """
    from vibe.cardano.binary.decoder import VersionedDecoder, decode_list
    from vibe.cardano.binary.decoding import DecoderError
    from vibe.cardano.ledger.eras.conway.tx_out import check_native_script_ref

    d = VersionedDecoder(data, version, offset=start)
    out: dict[int, Any] = {}
    try:
        n = d.decode_map_len_or_indef()
        i = 0
        while (n is None and not d.decode_break_or()) or (n is not None and i < n):
            k = d.decode_word()
            if k in BODY_GUARDS:
                out[k] = decode_body_field(d, k)
            elif k == _OUTPUTS:
                decode_list(d, check_native_script_ref)
            elif k == _COLLATERAL_RETURN:
                check_native_script_ref(d)
            else:
                d.skip_well_formed()  # type: ignore[attr-defined]
            i += 1
    except DecoderErrorDeserialiseFailure:
        raise
    except DecoderError as e:
        raise DecoderErrorDeserialiseFailure("TxBody", d.offset(), str(e)) from e
    return out


def _sized(out: Any) -> SizedTxOut:
    raw = original_cbor(out)
    assert raw is not None, "a decoded TxOut keeps its bytes"
    return SizedTxOut(out, len(raw))


def conway_tx_body_view(
    tx_body: TxBody, data: bytes, start: int, version: Version
) -> ConwayTxBody:
    """The view over a body the fork decoded from ``data[start:]`` at ``version``.

    Builds :class:`ConwayTxBodyRaw`: the fork's fields, and vibe's own decode of
    fields 4, 19 and 20 from the original bytes (:func:`decode_body_field`), as the
    ``DecCBOR (ConwayTxBodyRaw l ConwayEra)`` instance reads them (B:182-269). Where
    vibe's decoders refuse, the body is refused at vibe's offset into ``data``.

    Raises:
        DecoderErrorDeserialiseFailure: vibe's decoder of field 4, 19 or 20 refuses.
    """
    b = tx_body
    fields = _vibe_fields(data, start, version)
    withdrawals = {
        decode_account_address(bytes(k)): int(v) for k, v in (b.withdraws or {}).items()
    }
    raw = ConwayTxBodyRaw(
        spend_inputs=frozenset(b.inputs),
        collateral_inputs=frozenset(b.collateral or ()),
        reference_inputs=frozenset(b.reference_inputs or ()),
        outputs=tuple(_sized(o) for o in b.outputs),
        collateral_return=None if b.collateral_return is None else _sized(b.collateral_return),
        total_collateral=b.total_collateral,
        certs=fields.get(4, ()),
        withdrawals=withdrawals,
        fee=b.fee,
        invalid_before=b.validity_start,
        invalid_hereafter=b.ttl,
        req_signer_hashes=frozenset(b.required_signers or ()),
        mint=MultiAsset() if b.mint is None else b.mint,
        script_integrity_hash=b.script_data_hash,
        aux_data_hash=b.auxiliary_data_hash,
        network_id=None if b.network_id is None else int(b.network_id.value),
        voting_procedures=fields.get(19, VotingProcedures({})),
        proposal_procedures=fields.get(20, ()),
        current_treasury_value=b.current_treasury_value,
        treasury_donation=0 if b.donation is None else b.donation,
    )
    return ConwayTxBody(b, raw)


def _check_version(version: int) -> None:
    if version > _FORK_MAX_VERSION:
        raise NotImplementedError(
            f"TxBody at protocol version {version}: the pycardano fork decodes up to "
            f"{_FORK_MAX_VERSION} (Dijkstra is upgrade-track)"
        )


def decode_conway_tx_body(d: Decoder) -> ConwayTxBody:
    """Decode a body, memoizing its bytes. Unknown keys, duplicate keys and missing
    required keys fail; several optional fields reject empty values.

    The next CBOR item is handed to the fork at ``d``'s version (decision 2), then
    viewed (:func:`conway_tx_body_view`).

    Haskell: ``DecCBOR (ConwayTxBodyRaw l ConwayEra)`` (B:182-269) under the
    ``Mem`` deriving of ``TxBody l ConwayEra`` (B:274-277).

    Raises:
        DecoderErrorDeserialiseFailure: on bytes Haskell rejects. A failure the fork
            finds is reported at the body's offset with the fork's message (Haskell
            reports the byte where cborg stopped; text only, held off).
        NotImplementedError: at version 12 (Dijkstra, upgrade track).
    """
    version = d.version
    _check_version(int(version))
    start = d.offset()
    # The item's extent only (RFC 8949 well-formedness): the fork's decoder judges it.
    _, raw = d.with_slice(lambda d: d.skip_well_formed())  # type: ignore[attr-defined]
    try:
        body = TxBody.from_cbor(raw, protocol_version=int(version))
    except Exception as e:  # the fork's DeserializeException / DecodingException
        raise DecoderErrorDeserialiseFailure("TxBody", start, str(e)) from e
    try:
        return conway_tx_body_view(body, raw, 0, version)
    except DecoderErrorDeserialiseFailure as e:
        raise DecoderErrorDeserialiseFailure("TxBody", start + e.offset, e.message) from e
