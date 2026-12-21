"""Conway transaction witnesses: the wire contract for ``TxWits ConwayEra``.

Conway reuses Alonzo's witness set: ``type TxWits ConwayEra = AlonzoTxWits
ConwayEra`` (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/TxWits.hs:24-25).
The witness set, the redeemers and the datums are each memoized: their hashes
(the script integrity hash) are over the bytes they were decoded from. Module
m7.1.10 (txwits-script-integrity) fills the decoder stubs.

Haskell counterpart (11.2.4 pins, ``W`` =
vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/TxWits.hs).

Placeholders until the owning modules land a contract (each switches in the
PR that lands the type):

* Plutus ``Data`` and ``ExUnits``: m7.1.6 (``Cardano.Ledger.Plutus.Data``,
  ``Cardano.Ledger.Plutus.ExUnits``). ``ExUnits`` is ``(mem, steps)`` here.
* ``Script ConwayEra`` (``AlonzoScript``): m7.1.6. Typed ``object``.
* ``PlutusPurpose AsIx ConwayEra`` (``ConwayPlutusPurpose AsIx``,
  vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Scripts.hs:202-209):
  ``(tag, index)`` here, tag 0-5 in constructor order.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.binary.memo_bytes import MemoBytes
from vibe.cardano.ledger.core.keys import BootstrapWitness, DataHash, ScriptHash, WitVKey

__haskell_api__ = "Cardano.Ledger.Alonzo.TxWits"


@dataclass(frozen=True, slots=True)
class RedeemersRaw:
    """Haskell: ``newtype RedeemersRaw era = RedeemersRaw (Map (PlutusPurpose AsIx era)
    (Data era, ExUnits))`` (W:149-152); decoder (list and map forms) W:566-615.

    Attributes:
        redeemers: ``(tag, index)`` to ``(data, (mem, steps))``.
    """

    redeemers: Mapping[tuple[int, int], tuple[object, tuple[int, int]]]


@dataclass(frozen=True, slots=True)
class Redeemers:
    """Haskell: ``newtype Redeemers era = MkRedeemers (MemoBytes (RedeemersRaw era))``
    (W:183-189).
    """

    memo: MemoBytes[RedeemersRaw]


@dataclass(frozen=True, slots=True)
class TxDatsRaw:
    """Haskell: ``newtype TxDatsRaw era = TxDatsRaw (Map DataHash (Data era))`` (W:307);
    decoder W:344-364; each datum keeps its own original bytes (``hashData``).
    """

    datums: Mapping[DataHash, object]


@dataclass(frozen=True, slots=True)
class TxDats:
    """Haskell: ``newtype TxDats era = MkTxDats (MemoBytes (TxDatsRaw era))`` (W:369-382)."""

    memo: MemoBytes[TxDatsRaw]


@dataclass(frozen=True, slots=True)
class AlonzoTxWitsRaw:
    """The witness set's fields.

    Haskell: ``data AlonzoTxWitsRaw era = AlonzoTxWitsRaw {atwrAddrTxWits,
    atwrBootAddrTxWits, atwrScriptTxWits, atwrDatsTxWits, atwrRdmrsTxWits}``
    (W:254-261). Keys 0 (vkey), 1 (native scripts), 2 (bootstrap), 3/6/7
    (PlutusV1/V2/V3 scripts), 4 (datums), 5 (redeemers); the script map merges
    keys 1, 3, 6 and 7.

    Attributes:
        addr_wits: ``atwrAddrTxWits``.
        boot_wits: ``atwrBootAddrTxWits``.
        scripts: ``atwrScriptTxWits`` (values are ``Script ConwayEra``, placeholder).
        dats: ``atwrDatsTxWits``.
        rdmrs: ``atwrRdmrsTxWits``.
    """

    addr_wits: frozenset[WitVKey]
    boot_wits: frozenset[BootstrapWitness]
    scripts: Mapping[ScriptHash, object]
    dats: TxDats
    rdmrs: Redeemers


@dataclass(frozen=True, slots=True)
class AlonzoTxWits:
    """Haskell: ``newtype AlonzoTxWits era = MkAlonzoTxWits (MemoBytes (AlonzoTxWitsRaw
    era))`` (W:271-273); ``pattern AlonzoTxWits`` (W:410-425).
    """

    memo: MemoBytes[AlonzoTxWitsRaw]


ConwayTxWits = AlonzoTxWits
"""Haskell: ``type TxWits ConwayEra = AlonzoTxWits ConwayEra``."""


def decode_alonzo_tx_wits(d: Decoder) -> AlonzoTxWits:
    """Decode a witness set, memoizing its bytes.

    Version-gated: from 12 ``decodeSparseKeyed``, below 12 the ``SparseKeyed``
    coder; both reject a repeated map key (``duplicateKey``,
    vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Coders.hs:562-570)
    and unknown keys. From 9 the vkey and bootstrap sets are non-empty lists with
    an optional tag 258 whose duplicate elements are silently collapsed
    (``Set.fromList``); from 12 duplicate elements are rejected; below 9 plain
    lists (W:630-649).

    Haskell: ``DecCBOR (Annotator (AlonzoTxWitsRaw era))`` (W:619-721) and the
    ``Mem`` deriving for ``AlonzoTxWits`` (W:723-729).
    """
    raise NotImplementedError("m7.1.10 txwits-script-integrity")
