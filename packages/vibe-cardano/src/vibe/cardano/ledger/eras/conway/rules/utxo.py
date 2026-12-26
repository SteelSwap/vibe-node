"""Conway's UTXO rule: ``ConwayUtxoPredFailure`` and the validators of ``babbageUtxoValidation``.

Ports, at the cardano-node 11.2.4 pins (cardano-ledger 8af7a3a9):

* ``ConwayUtxoPredFailure`` (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/
  Conway/Rules/Utxo.hs:77-140, ``Utxo.hs`` below), one class per constructor in
  constructor order, with its ``EncCBOR`` (Utxo.hs:322-348): ``Sum C tag`` is
  ``[tag, fields…]``, ``ToGroup mismatch`` inlines two fields, and the four constructors
  marked "serialised in reverse order" write ``expected`` before ``supplied``
  (``swapMismatch``);
* the validators of ``babbageUtxoValidation``
  (vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/Rules/Utxo.hs:340-427,
  ``Babbage/Rules/Utxo.hs``) that need only the types on main, from the Shelley, Allegra,
  Alonzo and Babbage ``Rules/Utxo.hs`` modules. Each returns Haskell's ``Test``: an empty
  list is ``Success ()``, otherwise the failures in order, already injected into
  ``ConwayUtxoPredFailure`` (``babbageToConwayUtxoPredFailure``,
  ``alonzoToConwayUtxoPredFailure``, Utxo.hs:388-430, keep the fields).

The constructors that carry a ``TxOut`` write it as ``BabbageTxOut``'s ``EncCBOR``
(:func:`enc_tx_out`), a ``Value`` as ``MaryValue``
(:mod:`vibe.cardano.ledger.eras.mary.value`), an ``Addr`` set and an ``AccountAddress``
set in Haskell's ``Ord`` (:func:`addr_ord`); M7.4.21 filled them, with the validators
over outputs, values, addresses and the epoch info, and :func:`babbage_utxo_validation`
as one step.

The rule (m7.4.9a): :class:`UTXO` (``instance STS (UTXO era)``, Utxo.hs:262-299) with
``conwayUtxoTransition`` (Utxo.hs:226-256): ``babbageUtxoValidation``, then the UTXOS
sub-rule (:class:`~vibe.cardano.ledger.eras.conway.rules.utxos.UTXOS`, embedded by
``wrapFailed = UtxosFailure``, ``wrapEvent = Alonzo.UtxosEvent``, Utxo.hs:301-310), then
``Babbage.updateUTxOState`` on ``updateTreasuryDonation tx utxos`` (Utxo.hs:216-224).
:func:`conway_utxo_transition_after_validation` is those last two steps.

Nothing on the live path calls this module before checkpoint C2.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar

from vibe.cardano.binary.encoder import Encoder, enc_cbor, encode_list, encode_set
from vibe.cardano.core_types import TxIn
from vibe.cardano.ledger.core.base_types import Network
from vibe.cardano.ledger.core.coin import Coin, DeltaCoin, rational_to_coin_via_ceiling
from vibe.cardano.ledger.core.plutus.ex_units import ExUnits, OrdExUnits, point_wise_ex_units
from vibe.cardano.ledger.eras.allegra.scripts import (
    ValidityInterval,
    enc_validity_interval,
    in_interval,
)
from vibe.cardano.ledger.eras.conway.era import babbage_check_disjoint_ref_inputs
from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
from vibe.cardano.ledger.small_steps import STS, TRC

__all__ = [
    "BabbageNonDisjointRefInputs",
    "BabbageOutputTooSmallUTxO",
    "BadInputsUTxO",
    "CollateralContainsNonADA",
    "ConwayUtxoPredFailure",
    "ExUnitsTooBigUTxO",
    "FeeTooSmallUTxO",
    "IncorrectTotalCollateralField",
    "InputSetEmptyUTxO",
    "InsufficientCollateral",
    "MaxTxSizeUTxO",
    "NoCollateralInputs",
    "OutputBootAddrAttrsTooBig",
    "OutputTooBigUTxO",
    "OutputTooSmallUTxO",
    "OutsideForecast",
    "OutsideValidityIntervalUTxO",
    "ScriptsNotPaidUTxO",
    "UTXO",
    "TooManyCollateralInputs",
    "UtxosFailure",
    "ValueNotConservedUTxO",
    "WrongNetwork",
    "WrongNetworkInTxBody",
    "WrongNetworkWithdrawal",
    "addr_ord",
    "babbage_utxo_validation",
    "coll_ada_balance",
    "consumed_value",
    "conway_utxo_transition",
    "conway_utxo_transition_after_validation",
    "disjoint_ref_inputs",
    "enc_conway_utxo_pred_failure",
    "enc_tx_out",
    "fees_ok",
    "produced_value",
    "update_treasury_donation",
    "validate_babbage_output_too_small_utxo",
    "validate_bad_inputs_utxo",
    "validate_collateral_contains_non_ada",
    "validate_collateral_eq_balance",
    "validate_ex_units_too_big_utxo",
    "validate_fee_too_small_utxo",
    "validate_input_set_empty_utxo",
    "validate_insufficient_collateral",
    "validate_max_tx_size_utxo",
    "validate_no_collateral_inputs",
    "validate_output_boot_addr_attrs_too_big",
    "validate_output_too_big_utxo",
    "validate_outside_forecast",
    "validate_outside_validity_interval_utxo",
    "validate_scripts_not_paid_utxo",
    "validate_too_many_collateral_inputs",
    "validate_total_collateral",
    "validate_value_not_conserved_utxo",
    "validate_wrong_network",
    "validate_wrong_network_in_tx_body",
    "validate_wrong_network_withdrawal",
]


def _enc_tx_in(e: Encoder, txin: TxIn) -> None:
    """``encCBOR (TxIn txId index) = encodeListLen 2 <> encCBOR txId <> encCBOR index``
    (cardano-ledger-core TxIn.hs:124-128): the 32 id bytes and the ``Word16`` index.

    ``TxIn`` is the pycardano fork's (#265): the id is read as its exact bytes.
    """
    from vibe.cardano.ledger.core.tx_in import tx_in_id_bytes

    e.encode_list_len(2)
    e.encode_bytes(tx_in_id_bytes(txin))
    e.encode_word16(txin.index)


def enc_tx_out(e: Encoder, out: Any) -> None:
    """``encCBOR`` of a ``TxOut ConwayEra`` inside a failure: the decoded ``BabbageTxOut``
    re-encoded (Babbage/TxOut.hs:514-519), never the bytes it was decoded from.

    ``out`` is an in-state ``CompactTxOut`` or a decoded wire output (made compact with
    ``mkTxOut``, :func:`vibe.cardano.ledger.core.tx_out.tx_out_from_wire`).
    """
    from vibe.cardano.ledger.core.tx_out import CompactTxOut, enc_babbage_tx_out, tx_out_from_wire

    enc_babbage_tx_out(e, out if isinstance(out, CompactTxOut) else tx_out_from_wire(out))


def addr_ord(a: Any) -> tuple[Any, ...]:
    """Haskell's derived ``Ord Addr`` (Address.hs:167-170) as a sort key.

    ``Addr`` before ``AddrBootstrap``; then the network (``Testnet`` < ``Mainnet``), the
    payment credential (``ScriptHashObj`` < ``KeyHashObj``, Credential.hs:98-101) and the
    stake reference (``StakeRefBase`` < ``StakeRefPtr`` < ``StakeRefNull``, Credential.hs:
    219-223; a ``Ptr`` by slot, transaction and certificate index). Two bootstrap
    addresses compare by Byron's derived ``Ord Address``
    (:func:`~vibe.cardano.ledger.core.address.bootstrap_address_ord`).
    """
    from vibe.cardano.ledger.core.address import AddrBootstrap, bootstrap_address_ord
    from vibe.cardano.ledger.core.credential import StakeRefBase, StakeRefPtr, cred_ord

    if isinstance(a, AddrBootstrap):
        return (1, bootstrap_address_ord(a.bootstrap))
    st = a.stake
    if isinstance(st, StakeRefBase):
        sk: tuple[Any, ...] = (0, cred_ord(st.credential))
    elif isinstance(st, StakeRefPtr):
        p = st.ptr
        sk = (1, (int(p.slot_no), int(p.tx_ix), int(p.cert_ix)))
    else:
        sk = (2,)
    return (0, int(a.network), cred_ord(a.payment), sk)


# ---------------------------------------------------------------------------
# ConwayUtxoPredFailure (Utxo.hs:77-140), CBOR (Utxo.hs:322-348)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class UtxosFailure:
    """``UtxosFailure (PredicateFailure (EraRule "UTXOS" era))``: tag 0, the UTXOS failure.

    ``failure`` is a ``ConwayUtxosPredFailure`` (m7.4.9a); its own ``enc_cbor`` writes it.
    """

    TAG: ClassVar[int] = 0
    failure: Any

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(2)
        e.encode_word(self.TAG)
        enc_cbor(e, self.failure)


@dataclass(frozen=True, slots=True)
class BadInputsUTxO:
    """``BadInputsUTxO (NonEmptySet TxIn)``: tag 1, the inputs missing from the UTxO.

    CBOR: a ``Set`` (``NonEmptySet`` is newtype-derived, cardano-data Data/Set/NonEmpty.hs:
    23-25): ascending, tag 258 from version 9.
    """

    TAG: ClassVar[int] = 1
    ins: frozenset[TxIn]

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(2)
        e.encode_word(self.TAG)
        encode_set(e, _enc_tx_in, self.ins)


@dataclass(frozen=True, slots=True)
class OutsideValidityIntervalUTxO:
    """``OutsideValidityIntervalUTxO ValidityInterval SlotNo``: tag 2, the interval and the slot."""

    TAG: ClassVar[int] = 2
    validity_interval: ValidityInterval
    slot: int

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(3)
        e.encode_word(self.TAG)
        enc_validity_interval(e, self.validity_interval)
        e.encode_word64(self.slot)


@dataclass(frozen=True, slots=True)
class MaxTxSizeUTxO:
    """``MaxTxSizeUTxO (Mismatch RelLTEQ Word32)``: tag 3, ``[3, supplied, expected]``."""

    TAG: ClassVar[int] = 3
    supplied: int
    expected: int

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(3)
        e.encode_word(self.TAG)
        e.encode_word32(self.supplied)
        e.encode_word32(self.expected)


@dataclass(frozen=True, slots=True)
class InputSetEmptyUTxO:
    """``InputSetEmptyUTxO``: tag 4, ``[4]``."""

    TAG: ClassVar[int] = 4

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(1)
        e.encode_word(self.TAG)


@dataclass(frozen=True, slots=True)
class FeeTooSmallUTxO:
    """``FeeTooSmallUTxO (Mismatch RelGTEQ Coin)``: tag 5, ``[5, expected, supplied]`` (swapped)."""

    TAG: ClassVar[int] = 5
    supplied: Coin
    expected: Coin

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(3)
        e.encode_word(self.TAG)
        self.expected.enc_cbor(e)
        self.supplied.enc_cbor(e)


@dataclass(frozen=True, slots=True)
class ValueNotConservedUTxO:
    """``ValueNotConservedUTxO (Mismatch RelEQ (Value era))``: tag 6, consumed then produced."""

    TAG: ClassVar[int] = 6
    supplied: Any  # consumed (MaryValue, m7.1.8)
    expected: Any  # produced

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(3)
        e.encode_word(self.TAG)
        self.supplied.enc_cbor(e)
        self.expected.enc_cbor(e)


@dataclass(frozen=True, slots=True)
class WrongNetwork:
    """``WrongNetwork Network (NonEmptySet Addr)``: tag 7."""

    TAG: ClassVar[int] = 7
    expected: Network
    addrs: frozenset[Any]

    def enc_cbor(self, e: Encoder) -> None:
        from vibe.cardano.ledger.core.address import serialise_addr

        e.encode_list_len(3)
        e.encode_word(self.TAG)
        self.expected.enc_cbor(e)
        encode_set(e, lambda e, a: e.encode_bytes(serialise_addr(a)), self.addrs, key=addr_ord)


@dataclass(frozen=True, slots=True)
class WrongNetworkWithdrawal:
    """``WrongNetworkWithdrawal Network (NonEmptySet AccountAddress)``: tag 8."""

    TAG: ClassVar[int] = 8
    expected: Network
    accounts: frozenset[Any]

    def enc_cbor(self, e: Encoder) -> None:
        from vibe.cardano.ledger.core.address import serialise_account_address
        from vibe.cardano.ledger.eras.conway.governance._wire import account_address_key

        e.encode_list_len(3)
        e.encode_word(self.TAG)
        self.expected.enc_cbor(e)
        encode_set(
            e,
            lambda e, a: e.encode_bytes(serialise_account_address(a)),
            self.accounts,
            key=account_address_key,
        )


@dataclass(frozen=True, slots=True)
class OutputTooSmallUTxO:
    """``OutputTooSmallUTxO (NonEmpty (TxOut era))``: tag 9 (no Babbage-era rule raises it)."""

    TAG: ClassVar[int] = 9
    outs: tuple[Any, ...]

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(2)
        e.encode_word(self.TAG)
        encode_list(e, enc_tx_out, self.outs)


@dataclass(frozen=True, slots=True)
class OutputBootAddrAttrsTooBig:
    """``OutputBootAddrAttrsTooBig (NonEmpty (TxOut era))``: tag 10."""

    TAG: ClassVar[int] = 10
    outs: tuple[Any, ...]

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(2)
        e.encode_word(self.TAG)
        encode_list(e, enc_tx_out, self.outs)


@dataclass(frozen=True, slots=True)
class OutputTooBigUTxO:
    """``OutputTooBigUTxO (NonEmpty (Int, Int, TxOut era))``: tag 11."""

    TAG: ClassVar[int] = 11
    outs: tuple[tuple[int, int, Any], ...]

    def enc_cbor(self, e: Encoder) -> None:
        def triple(e: Encoder, t: tuple[int, int, Any]) -> None:
            e.encode_list_len(3)
            e.encode_int(t[0])
            e.encode_int(t[1])
            enc_tx_out(e, t[2])

        e.encode_list_len(2)
        e.encode_word(self.TAG)
        encode_list(e, triple, self.outs)


@dataclass(frozen=True, slots=True)
class InsufficientCollateral:
    """``InsufficientCollateral DeltaCoin Coin``: tag 12, the balance and the required amount."""

    TAG: ClassVar[int] = 12
    balance: DeltaCoin
    required: Coin

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(3)
        e.encode_word(self.TAG)
        self.balance.enc_cbor(e)
        self.required.enc_cbor(e)


@dataclass(frozen=True, slots=True)
class ScriptsNotPaidUTxO:
    """``ScriptsNotPaidUTxO (NonEmptyMap TxIn (TxOut era))``: tag 13."""

    TAG: ClassVar[int] = 13
    utxo: Mapping[TxIn, Any]

    def enc_cbor(self, e: Encoder) -> None:
        from vibe.cardano.binary.encoder import encode_map
        from vibe.cardano.ledger.core.tx_in import tx_in_id_bytes

        e.encode_list_len(2)
        e.encode_word(self.TAG)
        encode_map(
            e, _enc_tx_in, enc_tx_out, self.utxo, key=lambda t: (tx_in_id_bytes(t), t.index)
        )


@dataclass(frozen=True, slots=True)
class ExUnitsTooBigUTxO:
    """``ExUnitsTooBigUTxO (Mismatch RelLTEQ OrdExUnits)``: tag 14, ``[14, expected, supplied]``."""

    TAG: ClassVar[int] = 14
    supplied: OrdExUnits
    expected: OrdExUnits

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(3)
        e.encode_word(self.TAG)
        self.expected.enc_cbor(e)
        self.supplied.enc_cbor(e)


@dataclass(frozen=True, slots=True)
class CollateralContainsNonADA:
    """``CollateralContainsNonADA (Value era)``: tag 15."""

    TAG: ClassVar[int] = 15
    value: Any

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(2)
        e.encode_word(self.TAG)
        self.value.enc_cbor(e)


@dataclass(frozen=True, slots=True)
class WrongNetworkInTxBody:
    """``WrongNetworkInTxBody (Mismatch RelEQ Network)``: tag 16, ``[16, expected, supplied]``."""

    TAG: ClassVar[int] = 16
    supplied: Network
    expected: Network

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(3)
        e.encode_word(self.TAG)
        self.expected.enc_cbor(e)
        self.supplied.enc_cbor(e)


@dataclass(frozen=True, slots=True)
class OutsideForecast:
    """``OutsideForecast SlotNo``: tag 17."""

    TAG: ClassVar[int] = 17
    slot: int

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(2)
        e.encode_word(self.TAG)
        e.encode_word64(self.slot)


@dataclass(frozen=True, slots=True)
class TooManyCollateralInputs:
    """``TooManyCollateralInputs (Mismatch RelLTEQ Word16)``: tag 18, ``[18, expected, supplied]``."""

    TAG: ClassVar[int] = 18
    supplied: int
    expected: int

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(3)
        e.encode_word(self.TAG)
        e.encode_word16(self.expected)
        e.encode_word16(self.supplied)


@dataclass(frozen=True, slots=True)
class NoCollateralInputs:
    """``NoCollateralInputs``: tag 19, ``[19]``."""

    TAG: ClassVar[int] = 19

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(1)
        e.encode_word(self.TAG)


@dataclass(frozen=True, slots=True)
class IncorrectTotalCollateralField:
    """``IncorrectTotalCollateralField DeltaCoin Coin``: tag 20, the balance and the declared total."""

    TAG: ClassVar[int] = 20
    balance: DeltaCoin
    declared: Coin

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(3)
        e.encode_word(self.TAG)
        self.balance.enc_cbor(e)
        self.declared.enc_cbor(e)


@dataclass(frozen=True, slots=True)
class BabbageOutputTooSmallUTxO:
    """``BabbageOutputTooSmallUTxO (NonEmpty (TxOut era, Coin))``: tag 21, each output and its minimum."""

    TAG: ClassVar[int] = 21
    outs: tuple[tuple[Any, Coin], ...]

    def enc_cbor(self, e: Encoder) -> None:
        def pair(e: Encoder, p: tuple[Any, Coin]) -> None:
            e.encode_list_len(2)
            enc_tx_out(e, p[0])
            p[1].enc_cbor(e)

        e.encode_list_len(2)
        e.encode_word(self.TAG)
        encode_list(e, pair, self.outs)


@dataclass(frozen=True, slots=True)
class BabbageNonDisjointRefInputs:
    """``BabbageNonDisjointRefInputs (NonEmpty TxIn)``: tag 22, a list (``NonEmpty`` = ``toList``)."""

    TAG: ClassVar[int] = 22
    ins: tuple[TxIn, ...]

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(2)
        e.encode_word(self.TAG)
        encode_list(e, _enc_tx_in, self.ins)


ConwayUtxoPredFailure = (
    UtxosFailure
    | BadInputsUTxO
    | OutsideValidityIntervalUTxO
    | MaxTxSizeUTxO
    | InputSetEmptyUTxO
    | FeeTooSmallUTxO
    | ValueNotConservedUTxO
    | WrongNetwork
    | WrongNetworkWithdrawal
    | OutputTooSmallUTxO
    | OutputBootAddrAttrsTooBig
    | OutputTooBigUTxO
    | InsufficientCollateral
    | ScriptsNotPaidUTxO
    | ExUnitsTooBigUTxO
    | CollateralContainsNonADA
    | WrongNetworkInTxBody
    | OutsideForecast
    | TooManyCollateralInputs
    | NoCollateralInputs
    | IncorrectTotalCollateralField
    | BabbageOutputTooSmallUTxO
    | BabbageNonDisjointRefInputs
)
"""``data ConwayUtxoPredFailure era`` (Utxo.hs:77-140): the constructors in order, ``TAG`` 0-22."""


def enc_conway_utxo_pred_failure(e: Encoder, f: ConwayUtxoPredFailure) -> None:
    """``EncCBOR (ConwayUtxoPredFailure era)`` (Utxo.hs:322-348)."""
    f.enc_cbor(e)


# ---------------------------------------------------------------------------
# Validators of babbageUtxoValidation (Babbage/Rules/Utxo.hs:340-427), in its order
# ---------------------------------------------------------------------------

Test = list[ConwayUtxoPredFailure]


def disjoint_ref_inputs(
    pp: ConwayPParams, inputs: Iterable[TxIn], ref_inputs: Iterable[TxIn]
) -> Test:
    """Spending and reference inputs must not overlap, at protocol versions 9 and 10 only.

    ``failureOnNonEmpty (inputs ∩ refInputs) BabbageNonDisjointRefInputs`` when
    ``eraProtVerHigh @BabbageEra < pvMajor < 11``: the overlap in ``Set`` order.

    Haskell: ``disjointRefInputs`` (Babbage/Rules/Utxo.hs:214-229).
    """
    if not babbage_check_disjoint_ref_inputs(pp.cpp_protocol_version):
        return []
    common = sorted(set(inputs).intersection(ref_inputs))
    return [BabbageNonDisjointRefInputs(tuple(common))] if common else []


def validate_outside_validity_interval_utxo(slot: int, vi: ValidityInterval) -> Test:
    """``failureUnless (inInterval slot vldt) (OutsideValidityIntervalUTxO vldt slot)``.

    Haskell: ``validateOutsideValidityIntervalUTxO`` (Allegra/Rules/Utxo.hs:237-244).
    """
    return [] if in_interval(slot, vi) else [OutsideValidityIntervalUTxO(vi, slot)]


def validate_input_set_empty_utxo(inputs: Iterable[TxIn]) -> Test:
    """``failureUnless (inputs /= Set.empty) InputSetEmptyUTxO``.

    Haskell: ``validateInputSetEmptyUTxO`` (Shelley/Rules/Utxo.hs:435-442).
    """
    return [] if any(True for _ in inputs) else [InputSetEmptyUTxO()]


def validate_fee_too_small_utxo(min_fee: Coin, fee: Coin) -> Test:
    """Part 1 of ``feesOK``: ``failureUnless (minFee <= theFee) (FeeTooSmallUTxO …)``.

    ``min_fee`` is ``getMinFeeTxUtxo pp tx utxo``
    (:func:`vibe.cardano.ledger.eras.conway.utxo.get_conway_min_fee_tx_utxo`). Part 2,
    ``validateTotalCollateral`` when the transaction has redeemers, is built from the
    collateral validators below once the collateral outputs are typed.

    Haskell: ``feesOK`` (Babbage/Rules/Utxo.hs:183-209).
    """
    return [] if min_fee <= fee else [FeeTooSmallUTxO(supplied=fee, expected=min_fee)]


def validate_bad_inputs_utxo(utxo: Mapping[TxIn, Any], all_inputs: Iterable[TxIn]) -> Test:
    """``failureOnNonEmptySet (inputs ➖ dom utxo) BadInputsUTxO``.

    ``all_inputs`` is ``allInputsTxBodyF``: spending, collateral and reference inputs.

    Haskell: ``validateBadInputsUTxO`` (Shelley/Rules/Utxo.hs:468-476).
    """
    bad = frozenset(i for i in all_inputs if i not in utxo)
    return [BadInputsUTxO(bad)] if bad else []


def validate_max_tx_size_utxo(pp: ConwayPParams, size: int) -> Test:
    """``failureUnless (txSize <= maxTxSize) (MaxTxSizeUTxO (Mismatch txSize maxTxSize))``.

    ``size`` is ``tx ^. sizeTxF``
    (:func:`vibe.cardano.ledger.eras.alonzo.tx.size_alonzo_tx`).

    Haskell: ``validateMaxTxSizeUTxO`` (Shelley/Rules/Utxo.hs:570-584).
    """
    limit = pp.cpp_max_tx_size
    return [] if size <= limit else [MaxTxSizeUTxO(supplied=size, expected=limit)]


def validate_ex_units_too_big_utxo(pp: ConwayPParams, total_ex_units: ExUnits) -> Test:
    """``pointWiseExUnits (<=) totalExUnits maxTxExUnits``, else ``ExUnitsTooBigUTxO``.

    Haskell: ``validateExUnitsTooBigUTxO`` (Alonzo/Rules/Utxo.hs:464-476).
    """
    limit = pp.cpp_max_tx_ex_units.un_ord_ex_units
    if point_wise_ex_units(lambda a, b: a <= b, total_ex_units, limit):
        return []
    return [ExUnitsTooBigUTxO(supplied=OrdExUnits(total_ex_units), expected=OrdExUnits(limit))]


def validate_too_many_collateral_inputs(
    pp: ConwayPParams, collateral_inputs: Iterable[TxIn]
) -> Test:
    """``failureUnless (numColl <= maxColl) TooManyCollateralInputs``; both ``Word16``.

    ``numColl = fromIntegral (Set.size collateralInputs)``: a ``Word16`` conversion, so
    the count wraps modulo 2^16 like Haskell's ``fromIntegral``.

    Haskell: ``validateTooManyCollateralInputs`` (Alonzo/Rules/Utxo.hs:481-492).
    """
    num = len(set(collateral_inputs)) % 2**16
    limit = pp.cpp_max_collateral_inputs
    return [] if num <= limit else [TooManyCollateralInputs(supplied=num, expected=limit)]


def validate_wrong_network_in_tx_body(net_id: Network, body_network_id: Network | None) -> Test:
    """A body network id, when present, must be the node's.

    Haskell: ``validateWrongNetworkInTxBody`` (Alonzo/Rules/Utxo.hs:449-458).
    """
    if body_network_id is None or body_network_id == net_id:
        return []
    return [WrongNetworkInTxBody(supplied=body_network_id, expected=net_id)]


# ---------------------------------------------------------------------------
# Collateral over coins (Babbage/Collateral.hs, Babbage/Rules/Utxo.hs:231-315)
# ---------------------------------------------------------------------------


def coll_ada_balance(collateral_coins: Iterable[Coin], return_coin: Coin | None) -> DeltaCoin:
    """The ada the collateral provides: inputs' coin minus the collateral return's.

    ``collateral_coins`` are the coins of ``collateralInputs ◁ utxo``. ``Coin``'s
    ``Integer`` subtraction: the balance may be negative.

    Haskell: ``collAdaBalance`` (Babbage/Collateral.hs:30-41).
    """
    total = sum(c.un_coin for c in collateral_coins)
    return DeltaCoin(total - (0 if return_coin is None else return_coin.un_coin))


def validate_insufficient_collateral(pp: ConwayPParams, fee: Coin, balance: DeltaCoin) -> Test:
    """Part 5: ``100 × bal >= collateralPercentage × fee``, else the required amount rounded up.

    Haskell: ``validateInsufficientCollateral`` (Alonzo/Rules/Utxo.hs:348-363).
    """
    from fractions import Fraction

    perc = pp.cpp_collateral_percentage
    if 100 * balance.delta >= perc * fee.un_coin:
        return []
    required = rational_to_coin_via_ceiling(Fraction(perc * fee.un_coin, 100))
    return [InsufficientCollateral(balance, required)]


def validate_collateral_eq_balance(balance: DeltaCoin, total_collateral: Coin | None) -> Test:
    """Part 6: a declared total collateral must equal the balance.

    Haskell: ``validateCollateralEqBalance`` (Babbage/Rules/Utxo.hs:310-315).
    """
    if total_collateral is None or balance == DeltaCoin(total_collateral.un_coin):
        return []
    return [IncorrectTotalCollateralField(balance, total_collateral)]


def validate_no_collateral_inputs(utxo_collateral: Mapping[TxIn, Any] | Sequence[Any]) -> Test:
    """Part 7: ``failureIf (null utxoCollateral) NoCollateralInputs``.

    ``utxo_collateral`` is ``collateralInputs ◁ utxo``: inputs missing from the UTxO do
    not count.

    Haskell: ``validateTotalCollateral`` (Babbage/Rules/Utxo.hs:231-257, part 7).
    """
    return [NoCollateralInputs()] if len(utxo_collateral) == 0 else []


# ---------------------------------------------------------------------------
# The rule: conwayUtxoTransition and its STS (Utxo.hs:216-310), m7.4.9a
# ---------------------------------------------------------------------------


def update_treasury_donation(tx: Any, utxos: Any) -> Any:
    """``updateTreasuryDonation tx utxos`` (Utxo.hs:216-224).

    ``Phase2Valid``: ``utxosDonationL <>~ tx ^. bodyTxL . treasuryDonationTxBodyL``;
    ``Phase2Invalid``: unchanged.
    """
    import dataclasses

    if not tx.is_valid:
        return utxos
    return dataclasses.replace(
        utxos, utxos_donation=utxos.utxos_donation + Coin(tx.body.raw.treasury_donation)
    )


# ---------------------------------------------------------------------------
# The validators over outputs, values, addresses and the epoch info (m7.4.21: they
# change a verdict, so the module that first needs a whole UTXO verdict composes them)
# ---------------------------------------------------------------------------


def _addr_of_compact(raw: bytes) -> Any:
    """``decompactAddr``: the in-state address bytes as an ``Addr`` (Address.hs:431-440)."""
    from vibe.cardano.ledger.core.address import decode_addr

    return decode_addr(raw)


def validate_outside_forecast(
    ei: Any, slot: int, vi: ValidityInterval, has_redeemers: bool
) -> Test:
    """With redeemers and an upper bound ``ifj``, ``epochInfoSlotToUTCTime ei' sysSt ifj`` must
    succeed, ``ei' = unsafeLinearExtendEpochInfo slot ei``.

    The linear extension (cardano-slotting EpochInfo/Extend.hs:23-77, ``goTime``) asks the
    underlying epoch info for ``ifj`` when ``ifj <= slot``, otherwise for the time and the
    length of ``slot`` and extends linearly; ``fromRelativeTime`` never fails. A
    ``PastHorizonException`` is the ``Left``.

    Haskell: ``validateOutsideForecast`` (Alonzo/Rules/Utxo.hs:379-398).
    """
    from vibe.cardano.consensus.hardfork.history.qry import PastHorizonException

    ifj = vi.invalid_hereafter
    if ifj is None or not has_redeemers:
        return []
    try:
        if ifj <= slot:
            ei.epoch_info_slot_to_relative_time(ifj)
        else:
            ei.epoch_info_slot_to_relative_time(slot)
            ei.epoch_info_slot_length(slot)
    except PastHorizonException:
        return [OutsideForecast(ifj)]
    return []


def _v_key_locked(out: Any) -> bool:
    """``vKeyLocked``: a bootstrap address or a key-hash payment credential (Alonzo/Rules/
    Utxo.hs:265-279).
    """
    from vibe.cardano.ledger.core.address import payment_credential_of_bytes
    from vibe.cardano.ledger.core.credential import is_script_hash_obj

    cred = payment_credential_of_bytes(out.compact_addr())
    return cred is None or not is_script_hash_obj(cred)


def validate_scripts_not_paid_utxo(utxo_collateral: Mapping[TxIn, Any]) -> Test:
    """``failureOnNonEmptyMap (Map.filter (not . vKeyLocked) utxoCollateral) ScriptsNotPaidUTxO``.

    Haskell: ``validateScriptsNotPaidUTxO`` (Alonzo/Rules/Utxo.hs:340-345).
    """
    bad = {i: o for i, o in utxo_collateral.items() if not _v_key_locked(o)}
    return [ScriptsNotPaidUTxO(bad)] if bad else []


def validate_collateral_contains_non_ada(
    utxo_collateral: Mapping[TxIn, Any], collateral_return: Any | None
) -> Test:
    """Babbage's collateral non-ada check (Babbage/Rules/Utxo.hs:270-303).

    Passes when the collateral inputs and the return are ada-only, or when the inputs'
    balance minus the return's value is ada-only; else reports the return's value (inputs
    ada-only) or the inputs' balance. ``collateral_return`` is the in-state form of the
    return output, or ``None``.
    """
    from vibe.cardano.ledger.eras.mary.value import sum_values, value_of_compact_tx_out

    values = [value_of_compact_tx_out(o) for o in utxo_collateral.values()]
    inputs_ada_only = all(v.is_ada_only() for v in values)
    ret_value = None if collateral_return is None else value_of_compact_tx_out(collateral_return)
    if inputs_ada_only and (ret_value is None or ret_value.is_ada_only()):
        return []
    balance = sum_values(values)
    total = balance if ret_value is None else balance - ret_value
    if total.is_ada_only():
        return []
    reported = ret_value if (ret_value is not None and inputs_ada_only) else balance
    return [CollateralContainsNonADA(reported)]


def validate_total_collateral(
    pp: ConwayPParams, body: Any, utxo_collateral: Mapping[TxIn, Any]
) -> Test:
    """Parts 3 to 7 of ``feesOK`` (``validateTotalCollateral``, Babbage/Rules/Utxo.hs:231-257).

    ``sequenceA_`` keeps every part's failures, in order.
    """
    from vibe.cardano.ledger.core.tx_out import tx_out_from_wire

    raw = body.raw
    ret = None if raw.collateral_return is None else tx_out_from_wire(raw.collateral_return.value)
    bal = coll_ada_balance(
        (Coin(o.coin()) for o in utxo_collateral.values()),
        None if ret is None else Coin(ret.coin()),
    )
    return [
        *validate_scripts_not_paid_utxo(utxo_collateral),
        *validate_collateral_contains_non_ada(utxo_collateral, ret),
        *validate_insufficient_collateral(pp, Coin(raw.fee), bal),
        *validate_collateral_eq_balance(
            bal, None if raw.total_collateral is None else Coin(raw.total_collateral)
        ),
        *validate_no_collateral_inputs(utxo_collateral),
    ]


def fees_ok(
    pp: ConwayPParams, tx: Any, utxo: Any, has_redeemers: bool, total_ex_units: ExUnits
) -> Test:
    """``feesOK pp tx utxo`` (Babbage/Rules/Utxo.hs:183-212): the minimum fee, then (with
    redeemers) ``validateTotalCollateral``; ``sequenceA_`` keeps both parts' failures.
    """
    from vibe.cardano.ledger.eras.conway.rules.bbody import ref_script_original_size
    from vibe.cardano.ledger.eras.conway.utxo import get_conway_min_fee_tx_utxo

    raw = tx.body.raw
    min_fee = get_conway_min_fee_tx_utxo(
        pp,
        tx.size(),
        total_ex_units,
        utxo,
        raw.spend_inputs,
        raw.reference_inputs,
        ref_script_original_size,
    )
    out = validate_fee_too_small_utxo(min_fee, Coin(raw.fee))
    if has_redeemers:
        u = utxo.un_utxo
        coll = {i: u[i] for i in sorted(raw.collateral_inputs) if i in u}
        out = [*out, *validate_total_collateral(pp, tx.body, coll)]
    return out


def consumed_value(pp: ConwayPParams, cert_state: Any, utxo: Any, body: Any) -> Any:
    """``shelleyConsumed pp accounts utxo txBody`` at Conway: ``getConsumedMaryValue``.

    ``sumUTxO (txins ◁ utxo) <> inject (refunds <> withdrawals) <> MaryValue 0 minted``
    (Shelley/UTxO.hs:110-118, Mary/UTxO.hs:65-79), the refunds
    ``getTotalRefundsTxBody pp (`lookupAccountDeposit` accounts)`` (Conway/TxBody.hs:355-358).
    """
    from vibe.cardano.ledger.core.state.account import lookup_account_deposit
    from vibe.cardano.ledger.eras.conway.tx_body import conway_total_refunds_tx_body
    from vibe.cardano.ledger.eras.mary.value import (
        MaryValue,
        minted_multi_assets,
        sum_values,
        value_of_compact_tx_out,
    )

    raw = body.raw
    u = utxo.un_utxo
    accounts = cert_state.conway_cert_d_state.ds_accounts
    spent = sum_values(value_of_compact_tx_out(u[i]) for i in raw.spend_inputs if i in u)
    refunds = conway_total_refunds_tx_body(
        pp, lambda cred: lookup_account_deposit(cred, accounts), body
    )
    withdrawals = sum(int(c) for c in raw.withdrawals.values())
    return (
        spent
        + MaryValue.inject(int(refunds.un_coin) + withdrawals)
        + MaryValue(0, minted_multi_assets(raw.mint))
    )


def produced_value(pp: ConwayPParams, cert_state: Any, body: Any) -> Any:
    """``produced pp pState txBody`` at Conway: ``conwayProducedValue``.

    ``sumAllValue outputs <+> inject (fee <+> deposits) <> burnedMultiAssets <+> inject
    treasuryDonation`` (Shelley/UTxO.hs:120-140, Mary/UTxO.hs:81-96, Conway/UTxO.hs:107-117);
    the deposits ``getTotalDepositsTxBody pp (`Map.member` psStakePools)`` (certificates and
    proposals).
    """
    from vibe.cardano.ledger.eras.conway.tx_body import conway_total_deposits_tx_body
    from vibe.cardano.ledger.eras.mary.value import (
        MaryValue,
        burned_multi_assets,
        sum_values,
        value_of_wire,
    )

    raw = body.raw
    pools = cert_state.conway_cert_p_state.ps_stake_pools
    outs = sum_values(value_of_wire(o.value.amount) for o in raw.outputs)
    deposits = conway_total_deposits_tx_body(pp, lambda kh: kh in pools, body)
    return (
        outs
        + MaryValue.inject(int(raw.fee) + int(deposits.un_coin))
        + MaryValue(0, burned_multi_assets(raw.mint))
        + MaryValue.inject(int(raw.treasury_donation))
    )


def validate_value_not_conserved_utxo(
    pp: ConwayPParams, utxo: Any, cert_state: Any, body: Any
) -> Test:
    """``failureUnless (consumed == produced) (ValueNotConservedUTxO (Mismatch consumed produced))``.

    Haskell: ``validateValueNotConservedUTxO`` (Shelley/Rules/Utxo.hs:513-526).
    """
    consumed = consumed_value(pp, cert_state, utxo, body)
    produced = produced_value(pp, cert_state, body)
    if consumed == produced:
        return []
    return [ValueNotConservedUTxO(supplied=consumed, expected=produced)]


def validate_babbage_output_too_small_utxo(
    pp: ConwayPParams, sized_outs: Sequence[tuple[Any, int]]
) -> Test:
    """Every output's value pointwise ``>=`` ``inject (getMinCoinSizedTxOut pp out)``.

    ``sized_outs`` are ``allSizedOutputsTxBodyF``: ``(in-state output, sizedSize)``. The
    failure lists ``(out, minCoin)`` in output order.

    Haskell: ``validateOutputTooSmallUTxO`` (Babbage/Rules/Utxo.hs:317-338) with
    ``babbageMinUTxOValue`` (Babbage/TxOut.hs:678-701).
    """
    from vibe.cardano.ledger.eras.babbage.tx_out import babbage_min_utxo_value
    from vibe.cardano.ledger.eras.mary.value import MaryValue, value_of_compact_tx_out

    small = []
    for out, size in sized_outs:
        min_coin = babbage_min_utxo_value(pp, size)
        v = value_of_compact_tx_out(out)
        if not v.pointwise(lambda a, b: a >= b, MaryValue.inject(min_coin.un_coin)):
            small.append((out, min_coin))
    return [BabbageOutputTooSmallUTxO(tuple(small))] if small else []


def validate_output_too_big_utxo(pp: ConwayPParams, outs: Sequence[Any]) -> Test:
    """Outputs whose value serialises (at the protocol version's major) to more than
    ``maxValSize`` bytes; ``foldl'`` with ``(:)``, so the list is in reverse output order.

    Haskell: ``validateOutputTooBigUTxO`` (Alonzo/Rules/Utxo.hs:425-444).
    """
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import serialize
    from vibe.cardano.ledger.eras.mary.value import value_of_compact_tx_out

    limit = pp.cpp_max_val_size
    version = Version(pp.cpp_protocol_version.major)
    ans: list[tuple[int, int, Any]] = []
    for out in outs:
        size = len(serialize(version, value_of_compact_tx_out(out)))
        if size > limit:
            ans.insert(0, (size, limit, out))
    return [OutputTooBigUTxO(tuple(ans))] if ans else []


def validate_output_boot_addr_attrs_too_big(outs: Sequence[Any]) -> Test:
    """Outputs to a bootstrap address whose attributes are bigger than 64 bytes.

    Haskell: ``validateOutputBootAddrAttrsTooBig`` (Shelley/Rules/Utxo.hs:551-565).
    """
    from vibe.cardano.ledger.core.address import (
        BootstrapAddress,
        bootstrap_address_attrs_size,
        is_bootstrap_addr_bytes,
    )

    big = [
        o
        for o in outs
        if is_bootstrap_addr_bytes(raw := o.compact_addr())
        and bootstrap_address_attrs_size(BootstrapAddress(raw)) > 64
    ]
    return [OutputBootAddrAttrsTooBig(tuple(big))] if big else []


def validate_wrong_network(net_id: Network, outs: Sequence[Any]) -> Test:
    """``failureOnNonEmptySet`` of the output addresses not on ``net_id``: ``WrongNetwork``.

    Haskell: ``validateWrongNetwork`` (Shelley/Rules/Utxo.hs:481-492).
    """
    from vibe.cardano.ledger.core.address import get_network

    addrs = [_addr_of_compact(o.compact_addr()) for o in outs]
    wrong = frozenset(a for a in addrs if get_network(a) != net_id)
    return [WrongNetwork(net_id, wrong)] if wrong else []


def validate_wrong_network_withdrawal(net_id: Network, body: Any) -> Test:
    """``failureOnNonEmptySet`` of the withdrawal accounts not on ``net_id``.

    Haskell: ``validateWrongNetworkWithdrawal`` (Shelley/Rules/Utxo.hs:497-508).
    """
    wrong = frozenset(a for a in body.raw.withdrawals if int(a.network_id) != int(net_id))
    return [WrongNetworkWithdrawal(net_id, wrong)] if wrong else []


def _has_redeemers(tx: Any) -> bool:
    """``not . null $ tx ^. witsTxL . rdmrsTxWitsL . unRedeemersL``."""
    from vibe.cardano.ledger.eras.conway.rules.utxow import tx_wits_fields

    return bool(tx_wits_fields(tx).rdmrs_keys)


def babbage_utxo_validation(r: Any) -> None:
    """``Babbage.babbageUtxoValidation`` (Babbage/Rules/Utxo.hs:340-427) as one rule step.

    In Haskell's order: ``runTest`` for the checks a re-application repeats,
    ``runTestOnSignal`` (the ``"static"`` label) for those depending on the transaction
    alone, ``validate`` for ``feesOK``.
    """
    from vibe.cardano.ledger.core.rules.validation_mode import run_test, run_test_on_signal
    from vibe.cardano.ledger.core.tx_out import tx_out_from_wire
    from vibe.cardano.ledger.eras.alonzo.tx import get_total_ex_units

    ctx = r.judgment_context()
    env, utxos, st_ann_tx = ctx.env, ctx.state, ctx.signal
    slot, pp, cert_state = env.ue_slot, env.ue_pparams, env.ue_cert_state
    tx = st_ann_tx.tx
    utxo = utxos.utxos_utxo
    body = tx.body
    raw = body.raw
    ident = _identity
    vi = ValidityInterval(raw.invalid_before, raw.invalid_hereafter)
    redeemers = _has_redeemers(tx)
    total_ex_units = get_total_ex_units(tx.wits)

    run_test(r, ident, disjoint_ref_inputs(pp, raw.spend_inputs, raw.reference_inputs))
    run_test(r, ident, validate_outside_validity_interval_utxo(slot, vi))
    ei = r.lift_sts(lambda g: g.epoch_info)
    run_test(r, ident, validate_outside_forecast(ei, slot, vi, redeemers))
    run_test_on_signal(r, ident, lambda: validate_input_set_empty_utxo(raw.spend_inputs))
    r.validate(fees_ok(pp, tx, utxo, redeemers, total_ex_units))
    all_inputs = (*raw.spend_inputs, *raw.collateral_inputs, *raw.reference_inputs)
    run_test(r, ident, validate_bad_inputs_utxo(utxo.un_utxo, all_inputs))
    run_test(r, ident, validate_value_not_conserved_utxo(pp, utxo, cert_state, body))
    sized = [(tx_out_from_wire(o.value), o.size) for o in raw.outputs]
    if raw.collateral_return is not None:
        cr = raw.collateral_return
        sized.append((tx_out_from_wire(cr.value), cr.size))
    run_test(r, ident, validate_babbage_output_too_small_utxo(pp, sized))
    outs = [o for o, _ in sized]
    run_test(r, ident, validate_output_too_big_utxo(pp, outs))
    run_test_on_signal(r, ident, lambda: validate_output_boot_addr_attrs_too_big(outs))
    net_id = Network(r.lift_sts(lambda g: g.network_id))
    run_test_on_signal(r, ident, lambda: validate_wrong_network(net_id, outs))
    run_test_on_signal(r, ident, lambda: validate_wrong_network_withdrawal(net_id, body))
    body_net = None if raw.network_id is None else Network(raw.network_id)
    run_test_on_signal(r, ident, lambda: validate_wrong_network_in_tx_body(net_id, body_net))
    run_test_on_signal(r, ident, lambda: validate_max_tx_size_utxo(pp, tx.size()))
    run_test(r, ident, validate_ex_units_too_big_utxo(pp, total_ex_units))
    run_test(r, ident, validate_too_many_collateral_inputs(pp, raw.collateral_inputs))


def _identity(x: Any) -> Any:
    return x


def conway_utxo_transition_after_validation(r: Any) -> Any:
    """The steps of ``conwayUtxoTransition`` after ``babbageUtxoValidation`` (Utxo.hs:250-256).

    ``() <- trans @(EraRule "UTXOS" era) $ TRC ((), (), stAnnTx)``, then
    ``Babbage.updateUTxOState pp certState tx (updateTreasuryDonation tx utxos)``. The
    state update runs even when UTXOS failed (``trans`` records the failure and goes on);
    the rule's result is discarded then.
    """
    from vibe.cardano.ledger.eras.babbage.rules.utxo import update_utxo_state
    from vibe.cardano.ledger.eras.conway.rules.utxos import UTXOS

    ctx = r.judgment_context()
    env, utxos, st_ann_tx = ctx.env, ctx.state, ctx.signal
    tx = st_ann_tx.tx
    r.trans(UTXOS, TRC(None, None, st_ann_tx))
    return update_utxo_state(
        r, env.ue_pparams, env.ue_cert_state, tx, update_treasury_donation(tx, utxos)
    )


def conway_utxo_transition(r: Any) -> Any:
    """``conwayUtxoTransition`` (Utxo.hs:226-256): validation, UTXOS, then the state update.

    ``TRC (Shelley.UtxoEnv _ pp certState, utxos, stAnnTx)``: the environment is a
    :class:`~vibe.cardano.ledger.eras.shelley.rules.utxo.UtxoEnv`, the state a
    ``UTxOState``, the signal an :class:`~vibe.cardano.ledger.eras.alonzo.tx.AlonzoStAnnTx`.
    """
    babbage_utxo_validation(r)
    return conway_utxo_transition_after_validation(r)


class UTXO(STS):
    """``instance STS (UTXO ConwayEra)`` (Utxo.hs:262-299).

    ``Environment = Shelley.UtxoEnv``, ``State = UTxOState``, ``Signal = StAnnTx TopTx
    era``, ``PredicateFailure = ConwayUtxoPredFailure``, ``Event = Alonzo.AlonzoUtxoEvent``;
    one transition rule, ``conwayUtxoTransition``. Its one assertion,
    ``Shelley.validSizeComputationCheck`` (a ``PreCondition`` that ``sizeTxF`` equals the
    serialised size), is not ported: vibe's ``size`` is computed from the bytes, so it
    holds by construction, and the node runs with assertions off.

    ``Embed (UTXOS era) (UTXO era)`` (Utxo.hs:301-310): ``wrapFailed = UtxosFailure``,
    ``wrapEvent = Alonzo.UtxosEvent``.
    """

    name = "UTXO"

    @classmethod
    def transition_rules(cls) -> Sequence[Any]:
        return (conway_utxo_transition,)

    @classmethod
    def wrap_failed(cls, sub: type, failure: Any) -> Any:
        from vibe.cardano.ledger.eras.conway.rules.utxos import UTXOS

        if sub is UTXOS:
            return UtxosFailure(failure)
        return super().wrap_failed(sub, failure)

    @classmethod
    def wrap_event(cls, sub: type, event: Any) -> Any:
        from vibe.cardano.ledger.eras.alonzo.rules.utxo import UtxosEvent
        from vibe.cardano.ledger.eras.conway.rules.utxos import UTXOS

        if sub is UTXOS:
            return UtxosEvent(event)
        return super().wrap_event(sub, event)
