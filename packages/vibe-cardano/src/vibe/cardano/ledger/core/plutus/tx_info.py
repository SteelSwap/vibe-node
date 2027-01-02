"""Ledger values in plutus-ledger-api terms: ``Cardano.Ledger.Plutus.TxInfo``.

Ports the era-independent translation helpers of cardano-ledger-core at the
cardano-node 11.2.4 pins (cardano-ledger 8af7a3a9),
``vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Plutus/TxInfo.hs``
(written ``TxInfo.hs`` below), lines 85-216. The results are plutus-ledger-api
1.71.0.0 values (``PlutusLedgerApi.V1``), reached through the facade's
``ledger_api_v1`` namespace; the inputs are the facade's ledger types (decision 1)
and the ledger-core records (:mod:`vibe.cardano.ledger.core.address`,
:mod:`vibe.cardano.ledger.core.credential`).

| Python | Haskell (TxInfo.hs) |
|---|---|
| :class:`TxOutFromInput`, :class:`TxOutFromOutput`, :func:`tx_out_source_to_text` | ``data TxOutSource`` (:90-93), ``txOutSourceToText`` (:114-117) |
| :func:`trans_data_hash`, :func:`trans_key_hash`, :func:`trans_safe_hash`, :func:`trans_script_hash` | ``transDataHash``, ``transKeyHash``, ``transSafeHash``, ``transScriptHash`` (:122-135) |
| :func:`trans_stake_reference`, :func:`trans_cred`, :func:`trans_addr`, :func:`trans_account_address` | ``transStakeReference``, ``transCred``, ``transAddr``, ``transAccountAddress`` (:137-165) |
| :func:`slot_to_posix_time` | ``slotToPOSIXTime`` (:171-178) |
| :func:`trans_tx_ix`, :func:`trans_tx_id`, :func:`trans_tx_in` | ``transTxIx``, ``transTxId``, ``transTxIn`` (:183-190) |
| :func:`trans_coin_to_value`, :func:`trans_data_pair`, :func:`trans_ex_units` | ``transCoinToValue``, ``transDataPair``, ``transExUnits`` (:192-200) |
| :func:`trans_epoch_no`, :func:`trans_datum` | ``transEpochNo`` (:221-222), ``transDatum`` (:227-228) |

| :func:`trans_bounded_rational`, :func:`trans_coin_to_lovelace`, :func:`trans_epoch_interval` | ``transBoundedRational`` (:119-120), ``transCoinToLovelace`` (:207-208), ``transEpochInterval`` (:213-214): the PlutusV3 ones (module 5.9b) |

Not ported here: ``exBudgetToExUnits`` belongs to the evaluator (5.10).
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING, Any

from vibe.cardano.core_types import (
    Budget,
    DataHash,
    KeyHash,
    PlutusData,
    ScriptHash,
    TxId,
    TxIn,
    ledger_api_v1,
    ledger_api_v3,
)
from vibe.cardano.ledger.core.address import (
    AccountAddress,
    Addr,
    AddrBootstrap,
)
from vibe.cardano.ledger.core.credential import (
    StakeRefBase,
    StakeReference,
    StakeRefPtr,
    credential_hash,
    is_key_hash_obj,
)

if TYPE_CHECKING:
    from vibe.cardano.core_types import Credential
    from vibe.cardano.ledger.core.plutus.data import Data

__all__ = [
    "PastHorizon",
    "TxOutFromInput",
    "TxOutFromOutput",
    "encode_tx_out_source",
    "TxOutSource",
    "ada_symbol",
    "ada_token",
    "slot_to_posix_time",
    "system_start_posix_seconds",
    "trans_account_address",
    "trans_addr",
    "trans_bounded_rational",
    "trans_coin_to_lovelace",
    "trans_coin_to_value",
    "trans_cred",
    "trans_data_hash",
    "trans_data_pair",
    "trans_datum",
    "trans_epoch_interval",
    "trans_epoch_no",
    "trans_ex_units",
    "trans_key_hash",
    "trans_safe_hash",
    "trans_script_hash",
    "trans_stake_reference",
    "trans_tx_id",
    "trans_tx_in",
    "trans_tx_ix",
    "tx_in_to_text",
    "tx_out_source_to_text",
]

PV1 = ledger_api_v1


# --- TxOutSource (TxInfo.hs:88-117) ------------------------------------------------


@dataclass(frozen=True, slots=True)
class TxOutFromInput:
    """``TxOutFromInput !TxIn``: the output a spent (or referenced) input resolves to."""

    tx_in: TxIn


@dataclass(frozen=True, slots=True)
class TxOutFromOutput:
    """``TxOutFromOutput !TxIx``: the transaction's own output at this index."""

    tx_ix: int


TxOutSource = TxOutFromInput | TxOutFromOutput
"""Haskell: ``data TxOutSource`` (TxInfo.hs:90-93); CBOR sum tags 0 and 1 (:98-102)."""


def encode_tx_out_source(e: Any, src: TxOutSource) -> None:
    """``EncCBOR TxOutSource`` (TxInfo.hs:99-102): ``[0, txIn]`` or ``[1, txIx]``.

    The ``TxIx`` is a ``Word16`` (``encodeWord16``).
    """
    from vibe.cardano.ledger.core.tx_in import encode_tx_in

    e.encode_list_len(2)
    if isinstance(src, TxOutFromInput):
        e.encode_word(0)
        encode_tx_in(e, src.tx_in)
    else:
        e.encode_word(1)
        e.encode_word16(src.tx_ix)


def tx_in_to_text(tx_in: TxIn) -> str:
    """``txInToText`` (LC/TxIn.hs): ``<txid hex>#<index>``."""
    return f"{bytes(tx_in.transaction_id).hex()}#{int(tx_in.index)}"


def tx_out_source_to_text(src: TxOutSource) -> str:
    """``txOutSourceToText`` (TxInfo.hs:114-117), the JSON text of a ``TxOutSource``."""
    if isinstance(src, TxOutFromInput):
        return "Input: " + tx_in_to_text(src.tx_in)
    return f"Output: {src.tx_ix}"


# --- hashes, credentials, addresses (TxInfo.hs:122-165) -----------------------------


def trans_safe_hash(h: bytes) -> bytes:
    """``transSafeHash = toBuiltin . hashToBytes . extractHash`` (TxInfo.hs:128-129)."""
    return bytes(h)


def trans_data_hash(h: DataHash) -> ledger_api_v1.DatumHash:
    """``transDataHash safe = PV1.DatumHash (transSafeHash safe)`` (TxInfo.hs:122-123)."""
    return PV1.DatumHash(trans_safe_hash(h))


def trans_key_hash(h: KeyHash | bytes) -> ledger_api_v1.PubKeyHash:
    """``transKeyHash (KeyHash h) = PV1.PubKeyHash (toBuiltin (hashToBytes h))`` (:125-126)."""
    return PV1.PubKeyHash(bytes(h))


def trans_script_hash(h: ScriptHash | bytes) -> ledger_api_v1.ScriptHash:
    """``transScriptHash (ScriptHash h) = PV1.ScriptHash (toBuiltin (hashToBytes h))`` (:131-132)."""
    return PV1.ScriptHash(bytes(h))


def trans_cred(cred: Credential) -> ledger_api_v1.Credential:
    """``transCred`` (TxInfo.hs:140-144): a key hash or a script hash credential."""
    h = credential_hash(cred)
    if is_key_hash_obj(cred):
        return PV1.PubKeyCredential(PV1.PubKeyHash(h))
    return PV1.ScriptCredential(PV1.ScriptHash(h))


def trans_stake_reference(ref: StakeReference) -> ledger_api_v1.StakingCredential | None:
    """``transStakeReference`` (TxInfo.hs:134-138); ``None`` for ``StakeRefNull``.

    A pointer translates its three fields as integers (``SlotNo32``, ``TxIx``,
    ``CertIx``), whatever their size.
    """
    if isinstance(ref, StakeRefBase):
        return PV1.StakingHash(trans_cred(ref.credential))
    if isinstance(ref, StakeRefPtr):
        p = ref.ptr
        return PV1.StakingPtr(int(p.slot_no), int(p.tx_ix), int(p.cert_ix))
    return None


def trans_addr(addr: Addr) -> ledger_api_v1.Address | None:
    """``transAddr`` (TxInfo.hs:148-152): the network is dropped; a Byron address is ``None``."""
    if isinstance(addr, AddrBootstrap):
        return None
    return PV1.Address(trans_cred(addr.payment), trans_stake_reference(addr.stake))


def trans_account_address(acct: AccountAddress) -> ledger_api_v1.Credential:
    """``transAccountAddress`` (TxInfo.hs:158-159): the staking credential, network dropped.

    Before PlutusV3 the callers wrap it in ``StakingHash`` themselves.
    """
    return trans_cred(acct.account_id.credential)


# --- time (TxInfo.hs:166-178) -------------------------------------------------------


class PastHorizon(Exception):
    """``epochInfoSlotToUTCTime`` failed: its ``Left Text``.

    Haskell's ``EpochInfo (Either Text)`` of the ledger (``Globals.epochInfo``) is the
    HFC one with ``show`` of the ``PastHorizonException`` as the text; here ``text``
    is ``str`` of the exception the :class:`EpochInfo` raised.
    """

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.text = text


def system_start_posix_seconds(system_start: object) -> Fraction:
    """The POSIX time of a ``SystemStart``, in exact seconds.

    ``system_start`` is a :class:`~vibe.cardano.consensus.blockchain_time.SystemStart`
    (an aware UTC ``datetime``, microsecond resolution), that aware ``datetime``
    itself (the ledger's ``Globals.system_start``, which keeps Haskell's
    ``systemStart :: SystemStart`` unwrapped: base_types.Globals, and so what
    LEDGERS and the mempool hand ``mkStAnnTx``), or the POSIX seconds themselves
    as an ``int`` or ``Fraction``: Haskell's ``UTCTime`` has no year limit,
    Python's ``datetime`` stops at 9999, and the translation goldens use a system
    start in the year 55348 (``posixSecondsToUTCTime 1684445839000``,
    TranslatableGen.hs). See ``docs/specs/gaps/plutus.md``.
    """
    if isinstance(system_start, (int, Fraction)):
        return Fraction(system_start)
    from datetime import UTC, datetime

    utc = system_start if isinstance(system_start, datetime) else system_start.utc  # type: ignore[attr-defined]
    delta = utc - datetime(1970, 1, 1, tzinfo=UTC)
    micros = (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds
    return Fraction(micros, 1_000_000)


def slot_to_posix_time(
    epoch_info: object, system_start: object, slot: int
) -> ledger_api_v1.POSIXTime:
    """``slotToPOSIXTime`` (TxInfo.hs:171-178): the slot's onset in POSIX milliseconds.

    ``truncate . (* 1000) . nominalDiffTimeToSeconds . utcTimeToPOSIXSeconds`` of
    ``epochInfoSlotToUTCTime ei sysS s`` = ``fromRelativeTime sysS <$>
    epochInfoSlotToRelativeTime ei s`` (cardano-slotting ``EpochInfo/API.hs``). The
    arithmetic is exact (``Fraction``); ``truncate`` rounds toward zero.

    Raises:
        PastHorizon: when the epoch info cannot answer for ``slot`` (its
            ``Left Text``; the callers wrap it in ``TimeTranslationPastHorizon``).
    """
    from vibe.cardano.consensus.hardfork.history.qry import PastHorizonException

    try:
        rel = epoch_info.epoch_info_slot_to_relative_time(slot)  # type: ignore[attr-defined]
    except PastHorizonException as e:
        raise PastHorizon(str(e)) from e
    seconds = system_start_posix_seconds(system_start) + Fraction(rel.seconds)
    return PV1.POSIXTime(int(seconds * 1000))


# --- inputs, values, data (TxInfo.hs:183-228) ----------------------------------------


def trans_tx_ix(ix: int) -> int:
    """``transTxIx (TxIx txIx) = toInteger txIx`` (TxInfo.hs:183-184)."""
    return int(ix)


def trans_tx_id(tx_id: TxId | bytes) -> ledger_api_v1.TxId:
    """``transTxId (TxId safe) = PV1.TxId (transSafeHash safe)`` (TxInfo.hs:186-187)."""
    return PV1.TxId(trans_safe_hash(tx_id))


def trans_tx_in(tx_in: TxIn) -> ledger_api_v1.TxOutRef:
    """``transTxIn (TxIn txid txIx) = PV1.TxOutRef (transTxId txid) (transTxIx txIx)``."""
    return PV1.TxOutRef(trans_tx_id(tx_in.transaction_id), trans_tx_ix(tx_in.index))


#: ``PV1.adaSymbol`` and ``PV1.adaToken``: the empty currency symbol and token name.
ada_symbol = PV1.CurrencySymbol(b"")
ada_token = PV1.TokenName(b"")


def trans_coin_to_value(coin: int) -> ledger_api_v1.Value:
    """``transCoinToValue (Coin c) = PV1.singleton PV1.adaSymbol PV1.adaToken c`` (:192-193).

    ``singleton`` keeps a zero quantity: ``Value (Map.singleton c (Map.singleton tn i))``
    (PlutusLedgerApi/V1/Value.hs:386-387).
    """
    return PV1.Value(PV1.Map(((ada_symbol, PV1.Map(((ada_token, int(coin)),))),)))


def trans_data_pair(
    pair: tuple[DataHash, Data],
) -> tuple[ledger_api_v1.DatumHash, ledger_api_v1.Datum]:
    """``transDataPair (x, y) = (transDataHash x, PV1.Datum (dataToBuiltinData (getPlutusData y)))``."""
    h, d = pair
    return trans_data_hash(h), trans_datum(d)


def trans_ex_units(mem: int, steps: int) -> Budget:
    """``transExUnits (ExUnits mem steps) = PV1.ExBudget (ExCPU steps) (ExMemory mem)`` (:198-200).

    plutus-core's ``ExBudget`` is uplc's ``Budget(cpu, memory)``; ``fromIntegral``
    into the saturating ``SatInt`` is the evaluator's concern (5.10).
    """
    return Budget(int(steps), int(mem))


def trans_epoch_no(epoch: int) -> int:
    """``transEpochNo = toInteger . unEpochNo`` (TxInfo.hs:221-222)."""
    return int(epoch)


def trans_datum(d: Data | PlutusData) -> ledger_api_v1.Datum:
    """``transDatum = PV1.Datum . PV1.dataToBuiltinData . getPlutusData`` (TxInfo.hs:227-228)."""
    from vibe.cardano.ledger.core.plutus.data import Data, un_data

    return PV1.Datum(un_data(d) if isinstance(d, Data) else d)


# --- the PlutusV3 helpers (TxInfo.hs:119-120, 207-214) ------------------------------


def trans_bounded_rational(r: object) -> ledger_api_v3.Rational:
    """``transBoundedRational = PV3.fromHaskellRatio . unboundRational`` (TxInfo.hs:119-120).

    ``unboundRational`` is already reduced with a positive denominator, so
    ``fromHaskellRatio`` keeps numerator and denominator as they are.
    """
    q = r.unbound_rational()  # type: ignore[attr-defined]
    return ledger_api_v3.Rational(q.numerator, q.denominator)


def trans_coin_to_lovelace(coin: int) -> ledger_api_v1.Lovelace:
    """``transCoinToLovelace (Coin c) = PV1.Lovelace c`` (TxInfo.hs:207-208)."""
    return PV1.Lovelace(int(coin))


def trans_epoch_interval(interval: object) -> int:
    """``transEpochInterval = toInteger . unEpochInterval`` (TxInfo.hs:213-214)."""
    return int(interval.un_epoch_interval)  # type: ignore[attr-defined]
