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

Not here yet (each named in docs/development/subsystems/ledger.md, "Conway UTXO"):

* the CBOR of the constructors that carry a ``TxOut``, a ``Value``, an ``Addr`` or an
  ``AccountAddress`` (``ValueNotConservedUTxO``, ``WrongNetwork``,
  ``WrongNetworkWithdrawal``, ``OutputTooSmallUTxO``, ``OutputBootAddrAttrsTooBig``,
  ``OutputTooBigUTxO``, ``ScriptsNotPaidUTxO``, ``CollateralContainsNonADA``,
  ``BabbageOutputTooSmallUTxO``): m7.1.8 (``MaryValue``, the ``BabbageTxOut`` encoder)
  and #265 (address serialisation);
* the validators over outputs, values, addresses and the epoch info, and with them
  ``babbageUtxoValidation`` as one step (:func:`babbage_utxo_validation` raises
  ``NotImplementedError``): m7.1.8, m7.1.10, m7.1.11, #265, m7.4.11 and m7.3.0b.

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
    "babbage_utxo_validation",
    "coll_ada_balance",
    "conway_utxo_transition",
    "conway_utxo_transition_after_validation",
    "disjoint_ref_inputs",
    "enc_conway_utxo_pred_failure",
    "update_treasury_donation",
    "validate_bad_inputs_utxo",
    "validate_collateral_eq_balance",
    "validate_ex_units_too_big_utxo",
    "validate_fee_too_small_utxo",
    "validate_input_set_empty_utxo",
    "validate_insufficient_collateral",
    "validate_max_tx_size_utxo",
    "validate_no_collateral_inputs",
    "validate_outside_validity_interval_utxo",
    "validate_too_many_collateral_inputs",
    "validate_wrong_network_in_tx_body",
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


def _blocked(owner: str) -> NotImplementedError:
    return NotImplementedError(f"ConwayUtxoPredFailure CBOR waits on {owner}")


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
        raise _blocked("MaryValue (m7.1.8)")


@dataclass(frozen=True, slots=True)
class WrongNetwork:
    """``WrongNetwork Network (NonEmptySet Addr)``: tag 7."""

    TAG: ClassVar[int] = 7
    expected: Network
    addrs: frozenset[Any]

    def enc_cbor(self, e: Encoder) -> None:
        raise _blocked("serialise_addr (#265)")


@dataclass(frozen=True, slots=True)
class WrongNetworkWithdrawal:
    """``WrongNetworkWithdrawal Network (NonEmptySet AccountAddress)``: tag 8."""

    TAG: ClassVar[int] = 8
    expected: Network
    accounts: frozenset[Any]

    def enc_cbor(self, e: Encoder) -> None:
        raise _blocked("serialise_account_address (#265)")


@dataclass(frozen=True, slots=True)
class OutputTooSmallUTxO:
    """``OutputTooSmallUTxO (NonEmpty (TxOut era))``: tag 9 (no Babbage-era rule raises it)."""

    TAG: ClassVar[int] = 9
    outs: tuple[Any, ...]

    def enc_cbor(self, e: Encoder) -> None:
        raise _blocked("the BabbageTxOut encoder (m7.1.8)")


@dataclass(frozen=True, slots=True)
class OutputBootAddrAttrsTooBig:
    """``OutputBootAddrAttrsTooBig (NonEmpty (TxOut era))``: tag 10."""

    TAG: ClassVar[int] = 10
    outs: tuple[Any, ...]

    def enc_cbor(self, e: Encoder) -> None:
        raise _blocked("the BabbageTxOut encoder (m7.1.8)")


@dataclass(frozen=True, slots=True)
class OutputTooBigUTxO:
    """``OutputTooBigUTxO (NonEmpty (Int, Int, TxOut era))``: tag 11."""

    TAG: ClassVar[int] = 11
    outs: tuple[tuple[int, int, Any], ...]

    def enc_cbor(self, e: Encoder) -> None:
        raise _blocked("the BabbageTxOut encoder (m7.1.8)")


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
        raise _blocked("the BabbageTxOut encoder (m7.1.8)")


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
        raise _blocked("MaryValue (m7.1.8)")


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
        raise _blocked("the BabbageTxOut encoder (m7.1.8)")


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


def babbage_utxo_validation(r: Any) -> None:
    """``Babbage.babbageUtxoValidation`` (Babbage/Rules/Utxo.hs:340-427) as one rule step.

    Its validators are this module's ``validate_*`` (and those still held off, see the
    module doc); composing them in Haskell's order into the rule is module 4.6's
    (``m7.4.6``), which owns ``ConwayUtxoPredFailure`` and the validators.

    Raises:
        NotImplementedError: always, until module 4.6 composes the validators.
    """
    raise NotImplementedError("m7.4.6: babbageUtxoValidation")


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
