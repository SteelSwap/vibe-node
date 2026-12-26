"""Alonzo-family transactions: the size and minimum-fee functions of ``Cardano.Ledger.Alonzo.Tx``.

Ports, at the cardano-node 11.2.4 pins, the parts of
``vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Tx.hs`` (``Tx.hs``
below) that need only primitives:

* :func:`size_alonzo_tx`: ``sizeAlonzoTxF`` over ``toCBORForSizeComputation``
  (Tx.hs:377-385, 485-496). Conway's ``sizeTxF`` is this function
  (``sizeTxF = conwayTxL . sizeAlonzoTxF``, Conway/Tx.hs:88).
* :func:`alonzo_min_fee_tx`: ``alonzoMinFeeTx`` (Tx.hs:498-508), the size and the
  script fee of the total execution units.
* :class:`AlonzoStAnnTx`: the statically annotated transaction (Tx.hs:607-617), the
  signal of the Conway UTXOW, UTXO and UTXOS rules, and :func:`mk_alonzo_st_ann_tx`
  (``mkAlonzoStAnnTx``, vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo.hs:127-170;
  Conway's ``mkStAnnTx``, Conway.hs:53).
* :func:`get_total_ex_units`: ``getTotalExUnits`` (Tx.hs:330-331), the sum of the
  redeemers' budgets of a decoded transaction (the facade's witness set).

Haskell takes the whole transaction: the size is ``tx ^. sizeTxF`` and the execution
units are ``getTotalExUnits tx``, the sum of the redeemers' budgets
(Tx.hs:330-331). Until the typed transaction (m7.1.11) and the redeemers decoder
(m7.1.10) land, the caller passes the two values; :meth:`ConwayTx.size` will call
:func:`size_alonzo_tx` on the memoized parts' original bytes.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.plutus.ex_units import ExUnits, Prices, txscriptfee

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.coin import CoinPerByte, CompactCoin
    from vibe.cardano.ledger.eras.alonzo.pparams import AlonzoPParams
    from vibe.cardano.ledger.eras.babbage.pparams import BabbagePParams
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams

__all__ = [
    "AlonzoStAnnTx",
    "alonzo_min_fee_tx",
    "get_total_ex_units",
    "mk_alonzo_st_ann_tx",
    "size_alonzo_tx",
]

#: ``maxBound :: Word32``: ``sizeAlonzoTxF`` fails (``errorFail . integralToBounded``)
#: on a longer serialisation.
_WORD32_MAX = 2**32 - 1


def size_alonzo_tx(body: bytes, wits: bytes, aux_data: bytes | None) -> int:
    """The fee-relevant size of a transaction, from its parts' original bytes.

    ``toCBORForSizeComputation`` writes ``encodeListLen 3``, the body, the witnesses
    and the auxiliary data or ``null`` (Tx.hs:485-496). The is-valid flag is not
    counted. Body, witnesses and auxiliary data are memoized, so ``encCBOR`` of each
    is its original bytes: re-encoding them is never right. The list header of
    length 3 is the single byte ``0x83`` and ``encodeNull`` is ``0xf6``.

    Haskell: ``sizeAlonzoTxF`` (Tx.hs:377-385); ``errorFail`` when the length does not
    fit a ``Word32``.

    Raises:
        ValueError: the size is not a ``Word32`` (Haskell's ``errorFail``).
    """
    size = 1 + len(body) + len(wits) + (1 if aux_data is None else len(aux_data))
    if size > _WORD32_MAX:
        raise ValueError(f"sizeAlonzoTxF: {size} does not fit a Word32")
    return size


def _fee_pparams(
    pp: AlonzoPParams | BabbagePParams | ConwayPParams,
) -> tuple[CoinPerByte, CompactCoin, Prices]:
    """``(ppTxFeePerByteL, ppTxFeeFixedL, ppPricesL)`` of the era's parameters.

    Haskell reaches them through the ``EraPParams`` and ``AlonzoEraPParams`` lenses;
    vibe's records name the fields with the era's prefix.
    """
    from vibe.cardano.ledger.eras.alonzo.pparams import AlonzoPParams
    from vibe.cardano.ledger.eras.babbage.pparams import BabbagePParams
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams

    match pp:
        case ConwayPParams():
            return pp.cpp_tx_fee_per_byte, pp.cpp_tx_fee_fixed, pp.cpp_prices
        case BabbagePParams():
            return pp.bpp_tx_fee_per_byte, pp.bpp_tx_fee_fixed, pp.bpp_prices
        case AlonzoPParams():
            return pp.app_tx_fee_per_byte, pp.app_tx_fee_fixed, pp.app_prices
    raise TypeError(f"not an Alonzo-family PParams: {type(pp).__name__}")


def alonzo_min_fee_tx(
    pp: AlonzoPParams | BabbagePParams | ConwayPParams, size: int, total_ex_units: ExUnits
) -> Coin:
    """The minimum fee without the reference-script part.

    ``size × txFeePerByte + txFeeFixed + txscriptfee prices (getTotalExUnits tx)``:
    exact ``Integer`` arithmetic, with the script fee rounded up once
    (``txscriptfee``, ExUnits.hs:198-203).

    Haskell: ``alonzoMinFeeTx`` (Tx.hs:498-508).

    Args:
        pp: the era's protocol parameters.
        size: ``tx ^. sizeTxF`` (:func:`size_alonzo_tx`).
        total_ex_units: ``getTotalExUnits tx``, the sum of the redeemers' budgets.
    """
    per_byte, fixed, prices = _fee_pparams(pp)
    return Coin(
        size * per_byte.un_coin_per_byte.un_compact_coin
        + fixed.un_compact_coin
        + txscriptfee(prices, total_ex_units).un_coin
    )


# ---------------------------------------------------------------------------
# AlonzoStAnnTx (Tx.hs:607-617) and mkAlonzoStAnnTx (Alonzo.hs:127-170)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AlonzoStAnnTx:
    """A transaction with what the rules derive from it and the ledger state once.

    Haskell: ``data AlonzoStAnnTx l era = AlonzoStAnnTx {asatTx, asatScriptsNeeded,
    asatScriptsProvided, asatPlutusLanguagesUsed, asatPlutusRunnableCache,
    asatPlutusScriptsWithContext}`` (Tx.hs:607-617); ``type StAnnTx l ConwayEra``
    is it (the ``mkStAnnTx`` of ``ApplyTx ConwayEra``, Conway.hs:53). The getters are
    ``txStAnnTxG`` (Tx.hs:228) and the ``AlonzoEraUTxO`` ones (Alonzo/UTxO.hs:158-214).

    Attributes:
        tx: ``asatTx``, the transaction (a :class:`~vibe.cardano.ledger.eras.conway.tx.ConwayTx`).
        scripts_needed: ``asatScriptsNeeded`` (``getScriptsNeeded utxo body``), read by UTXOW;
            ``None`` until module 4.7's spending, minting, withdrawing and voting parts land.
        scripts_provided: ``asatScriptsProvided`` (``getScriptsProvided utxo tx``), read by
            UTXOW; ``None`` until module 4.7 lands it.
        plutus_languages_used: ``asatPlutusLanguagesUsed``, read by UTXOW's script
            integrity check; ``None`` until ``resolveNeededPlutusScriptsWithPurpose`` lands
            (4.7/4.8).
        plutus_runnable_cache: ``asatPlutusRunnableCache`` (``StAnnTxCache``), passed on.
        plutus_scripts_with_context: ``asatPlutusScriptsWithContext``: the
            ``Either (NonEmpty CollectError) [PlutusWithContext]`` of
            ``scriptsWithContextFromLedgerTxInfo``: a
            :class:`~vibe.cardano.ledger.core.plutus.evaluate.CollectErrors` (``Left``) or a
            tuple of ``PlutusWithContext`` (``Right``). UTXOS reads it
            (``plutusScriptsWithContextStAnnTx``, Alonzo/UTxO.hs:206-214).
    """

    tx: Any
    scripts_needed: Any
    scripts_provided: Any
    plutus_languages_used: Any
    plutus_runnable_cache: Mapping[Any, Any] = field(default_factory=dict)
    plutus_scripts_with_context: Any = ()


def mk_alonzo_st_ann_tx(
    epoch_info: object,
    system_start: object,
    pp: object,
    utxo: object,
    cache: Mapping[Any, Any],
    tx: Any,
    *,
    scripts_needed: Any = None,
    scripts_provided: Any = None,
    plutus_languages_used: Any = None,
) -> AlonzoStAnnTx:
    """``mkAlonzoStAnnTx ei sysStart pp utxo stAnnTxCache tx`` (Alonzo.hs:127-170).

    ``asatPlutusScriptsWithContext`` comes from the phase-2 seam,
    :func:`vibe.cardano.ledger.eras.alonzo.plutus.evaluate.collect_plutus_scripts_with_context`
    (module 4.9a; module 4.9b fills it with module 5.10's evaluator). Haskell builds it
    lazily from the same inputs (``scriptsWithContextFromLedgerTxInfo``); the seam raises
    ``NotImplementedError("m7.4.9b")`` for a transaction that provides a Plutus script.

    ``scripts_needed``, ``scripts_provided`` and ``plutus_languages_used`` are the caller's
    until modules 4.7 and 4.8 compute them here; UTXOS does not read them. The cache is
    passed on unchanged: a transaction without Plutus scripts resolves none
    (``resolveNeededPlutusScriptsWithPurpose`` adds only what it resolves).
    """
    from vibe.cardano.ledger.eras.alonzo.plutus.evaluate import (
        collect_plutus_scripts_with_context,
    )

    return AlonzoStAnnTx(
        tx=tx,
        scripts_needed=scripts_needed,
        scripts_provided=scripts_provided,
        plutus_languages_used=plutus_languages_used,
        plutus_runnable_cache=cache,
        plutus_scripts_with_context=collect_plutus_scripts_with_context(
            epoch_info, system_start, pp, tx, utxo
        ),
    )


def _tag(tag: object) -> int:
    """The redeemer tag's wire number (the fork's ``RedeemerTag`` is a plain ``Enum``)."""
    return int(getattr(tag, "value", tag))  # type: ignore[call-overload]


def get_total_ex_units(wits: object) -> ExUnits:
    """``getTotalExUnits tx = foldMap snd $ tx ^. witsTxL . rdmrsTxWitsL . unRedeemersL``.

    ``wits`` is the decoded witness set (the facade's ``TxWits``, the pycardano fork's
    ``TransactionWitnessSet``). The redeemers are a ``Map (PlutusPurpose AsIx era)
    (Data era, ExUnits)``: both wire forms become the map with ``Map.fromList``, so a
    purpose written twice counts once, with its last budget (``RedeemersRaw``'s
    decoder, Alonzo/TxWits.hs:566-615). The sum is over ``Natural`` (no overflow).
    No redeemers is ``mempty``, ``ExUnits 0 0``.

    Haskell: ``getTotalExUnits`` (Tx.hs:330-331).
    """
    redeemers = getattr(wits, "redeemer", None)
    if not redeemers:
        return ExUnits(0, 0)
    budgets: dict[tuple[int, int], object] = {}
    if hasattr(redeemers, "items"):  # the map form (``RedeemerMap``)
        for key, value in redeemers.items():
            budgets[(_tag(key.tag), int(key.index))] = value.ex_units
    else:  # the array form
        for rdmr in redeemers:
            budgets[(_tag(rdmr.tag), int(rdmr.index))] = rdmr.ex_units
    total = ExUnits(0, 0)
    for ex in budgets.values():
        total = total + ExUnits(int(ex.mem), int(ex.steps))  # type: ignore[attr-defined]
    return total
