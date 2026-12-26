"""Alonzo transactions: ``Cardano.Ledger.Alonzo.Tx`` (``AlonzoTx``) for Alonzo and Babbage.

``data AlonzoTx l era = AlonzoTx {atBody, atWits, atIsPhase2Valid, atAuxData}``
(``T``:207-213); Alonzo's ``Tx`` is ``MkAlonzoTx (AlonzoTx ...)`` and Babbage's
``MkBabbageTx (AlonzoTx ...)``. The record has three or four items: after the body and
the witness set, ``peekTokenType`` decides, and only a bool is the is-valid flag (``IsValid
True`` when absent); ``decodeRecordNamed "AlonzoTx"`` then checks the length, 4 with the
flag and 3 without (``T``:577-604). It is written back with the flag, always four items
(``toCBORForMempoolSubmission``, ``T``:540-564), and its size is that of the three items
without the flag (``toCBORForSizeComputation``, ``T``:485-496).

The parts are decoded as in :mod:`vibe.cardano.ledger.eras.shelley.tx` (the era's key
tables, then the pycardano fork's decoders at the era's ``eraProtVerLow``).

Haskell counterpart (11.2.4 pins, ``T`` =
vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Tx.hs; the Alonzo body
vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/TxBody.hs:462-498, the
witness set .../Alonzo/TxWits.hs:620-694, the auxiliary data .../Alonzo/TxAuxData.hs:215-313).

**Size and minimum fee (M7.4.5).** :func:`size_alonzo_tx` is ``sizeAlonzoTxF`` over
``toCBORForSizeComputation`` (``T``:377-385, 485-496) from the parts' original bytes, and
:func:`alonzo_min_fee_tx` is ``alonzoMinFeeTx`` (``T``:498-508): the size and the script
fee of the total execution units. Conway's ``sizeTxF`` is the same function
(``sizeTxF = conwayTxL . sizeAlonzoTxF``, Conway/Tx.hs:88).

**The statically annotated transaction (M7.4.9a).**

* :class:`AlonzoStAnnTx`: the statically annotated transaction (``T``:607-617), the
  signal of the Conway UTXOW, UTXO and UTXOS rules, and :func:`mk_alonzo_st_ann_tx`
  (``mkAlonzoStAnnTx``, vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo.hs:127-170;
  Conway's ``mkStAnnTx``, Conway.hs:53).
* :func:`get_total_ex_units`: ``getTotalExUnits`` (``T``:330-331), the sum of the
  redeemers' budgets of a decoded transaction (the facade's witness set).
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from vibe.cardano.binary.decoding import Decoder, TokenType, Version
from vibe.cardano.core_types import TxAuxData, TxAuxDataHash, TxId, TxWits, original_cbor
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.plutus.ex_units import ExUnits, Prices, txscriptfee
from vibe.cardano.ledger.eras.shelley.tx import (
    EraTxRules,
    PreConwayTxBody,
    decode_era_aux_data,
    decode_era_tx_body,
    decode_era_tx_wits,
)

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.coin import CoinPerByte, CompactCoin
    from vibe.cardano.ledger.eras.alonzo.pparams import AlonzoPParams
    from vibe.cardano.ledger.eras.babbage.pparams import BabbagePParams
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams

# Haskell: Cardano.Ledger.Alonzo.Tx

__all__ = [
    "ALONZO",
    "AlonzoStAnnTx",
    "AlonzoTx",
    "alonzo_min_fee_tx",
    "decode_alonzo_era_tx",
    "decode_alonzo_tx",
    "get_total_ex_units",
    "mk_alonzo_st_ann_tx",
    "size_alonzo_tx",
]

_LIST_LEN_3 = b"\x83"
_LIST_LEN_4 = b"\x84"
_NULL = b"\xf6"
_TRUE = b"\xf5"
_FALSE = b"\xf4"

_MAPS = frozenset({TokenType.MAP_LEN, TokenType.MAP_LEN64, TokenType.MAP_LEN_INDEF})
_LISTS = frozenset({TokenType.LIST_LEN, TokenType.LIST_LEN64, TokenType.LIST_LEN_INDEF})
_TAGS = frozenset({TokenType.TAG, TokenType.TAG64})

ALONZO_AUX_FORMS = _MAPS | _LISTS | _TAGS
"""``DecCBOR (Annotator (AlonzoTxAuxDataRaw era))``: a map (Shelley form), a list
(Allegra form) or a tag (259, the Alonzo form), ``TxAuxData.hs``:303-313."""


def _original(value: object, what: str) -> bytes:
    raw = original_cbor(value)
    if raw is None:
        raise ValueError(f"a decoded {what} keeps its original bytes; this one has none")
    return raw


@dataclass(frozen=True, slots=True)
class AlonzoTx:
    """An Alonzo or Babbage transaction.

    Attributes:
        era: The era's name.
        body: ``atBody``.
        wits: ``atWits`` (the fork's, memoized).
        is_valid: ``atIsPhase2Valid`` (``IsValid True`` when the flag is absent).
        aux_data: ``atAuxData`` (the fork's, memoized), or ``None``.
    """

    era: str
    body: PreConwayTxBody
    wits: TxWits
    is_valid: bool
    aux_data: TxAuxData | None

    def tx_id(self) -> TxId:
        """``txIdTx tx = txIdTxBody (tx ^. bodyTxL)`` (Core.hs:671-672)."""
        return self.body.tx_id()

    def _aux_bytes(self) -> bytes:
        return _NULL if self.aux_data is None else _original(self.aux_data, "TxAuxData")

    def to_cbor(self) -> bytes:
        """``toCBORForMempoolSubmission`` (``T``:540-564): four items, the flag included."""
        return (
            _LIST_LEN_4
            + self.body.original_bytes()
            + _original(self.wits, "TxWits")
            + (_TRUE if self.is_valid else _FALSE)
            + self._aux_bytes()
        )

    def size(self) -> int:
        """``sizeAlonzoTxF``: ``toCBORForSizeComputation``, three items without the flag
        (``T``:377-385, 485-496).
        """
        return (
            len(_LIST_LEN_3)
            + len(self.body.original_bytes())
            + len(_original(self.wits, "TxWits"))
            + len(self._aux_bytes())
        )

    def aux_data_hash(self) -> TxAuxDataHash | None:
        """``hashTxAuxData`` over the auxiliary data's original bytes (Core.hs:506-507)."""
        if self.aux_data is None:
            return None
        raw = _original(self.aux_data, "TxAuxData")
        return TxAuxDataHash(hashlib.blake2b(raw, digest_size=32).digest())

    def enc_cbor(self, e: object) -> None:
        """``EncCBOR``: :meth:`to_cbor` as pre-encoded bytes."""
        e.encode_pre_encoded(self.to_cbor())  # type: ignore[attr-defined]


def decode_alonzo_tx(rules: EraTxRules, d: Decoder) -> AlonzoTx:
    """``DecCBOR (Annotator (AlonzoTx l era))`` (``T``:577-604) at ``rules.version``.

    Raises:
        DecoderError: Haskell's refusals (the record's length, a part's).
        NotImplementedError: a form the pinned fork cannot judge
            (:mod:`vibe.cardano.ledger.eras.shelley.tx`).
    """
    from vibe.cardano.binary.decoder import decode_record_named

    def fields(d: Decoder) -> tuple[int, AlonzoTx]:
        body = decode_era_tx_body(rules, d)
        wits = decode_era_tx_wits(rules, d)
        flagged = d.peek_token_type() is TokenType.BOOL
        is_valid = d.decode_bool() if flagged else True  # type: ignore[attr-defined]
        if d.peek_token_type() is TokenType.NULL:
            d.decode_null()
            aux = None
        else:
            aux = decode_era_aux_data(rules, d)
        return (4 if flagged else 3), AlonzoTx(rules.era, body, wits, is_valid, aux)

    return decode_record_named(d, "AlonzoTx", lambda r: r[0], fields)[1]


ALONZO = EraTxRules(
    era="Alonzo",
    version=Version(5),
    body_name="AlonzoTxBodyRaw",
    body_keys=frozenset({0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 13, 14, 15}),
    required=((0, "inputs"), (1, "outputs"), (2, "fee")),
    wits_name="AlonzoTxWits",
    wits_keys=frozenset(range(8)),
    aux_forms=ALONZO_AUX_FORMS,
    aux_fail="Failed to decode AlonzoTxAuxData",
    flag=True,
    unsupported_plutus_wits=((6, "PlutusV2"), (7, "PlutusV3")),
)
"""``AlonzoTxBodyRaw``'s ``bodyFields`` (TxBody.hs:472-498); ``AlonzoTxWitsRaw``'s
``txWitnessField`` 0-7 (TxWits.hs:668-693: keys 6 and 7 are PlutusV2 and V3 script lists,
which ``mkPlutusScript`` refuses element by element in Alonzo)."""


def decode_alonzo_era_tx(d: Decoder) -> AlonzoTx:
    """``DecCBOR (Annotator (Tx TopTx AlonzoEra))``."""
    return decode_alonzo_tx(ALONZO, d)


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
        plutus_scripts_with_context_thunk: computes ``asatPlutusScriptsWithContext``
            (see :attr:`plutus_scripts_with_context`) the first time it is read.
    """

    tx: Any
    scripts_needed: Any
    scripts_provided: Any
    plutus_languages_used: Any
    plutus_runnable_cache: Mapping[Any, Any] = field(default_factory=dict)
    plutus_scripts_with_context_thunk: Callable[[], Any] = field(
        default=tuple, compare=False, repr=False
    )
    _memo: list[Any] = field(default_factory=list, init=False, compare=False, repr=False)

    @property
    def plutus_scripts_with_context(self) -> Any:
        """``asatPlutusScriptsWithContext``: the ``Either (NonEmpty CollectError)
        [PlutusWithContext]`` of ``scriptsWithContextFromLedgerTxInfo``: a
        :class:`~vibe.cardano.ledger.core.plutus.evaluate.CollectErrors` (``Left``) or a
        tuple of ``PlutusWithContext`` (``Right``). UTXOS reads it
        (``plutusScriptsWithContextStAnnTx``, Alonzo/UTxO.hs:206-214).

        The Haskell field is lazy (Tx.hs:607-617, no bang): nothing builds a ``TxInfo``
        until a rule forces it, and a rule run with ``ValidateNone`` (reapplication)
        never does (``?!:`` is a ``Predicate`` clause, skipped unforced, small-steps
        Extended.hs:715-717). It is computed once, on first read.
        """
        if not self._memo:
            self._memo.append(self.plutus_scripts_with_context_thunk())
        return self._memo[0]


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
    (Conway's ``collectPlutusScriptsWithContext``, M7.4.9b), lazily, as Haskell's
    ``scriptsWithContextFromLedgerTxInfo`` binding: it runs when UTXOS first reads it.
    ``utxo`` is the restricted in-state UTxO; ``ei`` and ``sysStart`` are only read by the
    translation of a validity interval (``transVITime``).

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
        plutus_scripts_with_context_thunk=lambda: collect_plutus_scripts_with_context(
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
