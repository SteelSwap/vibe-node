"""``EncCBOR`` of the context errors, for the shapes no frozen Haskell answer holds.

The oracle vectors check the rest byte for byte: the V1/V2 context rows
(tests/conformance/differential/tx/test_v1v2_context_haskell.py: Conway tags 9, 11, 12,
13, 14 and Babbage 0 and 1 under tag 8), the v3-reject battery (Babbage 4 under 8,
Conway 12 and 15; test_v3_reject_battery.py), the gate corpus's
``plutus_extra_redeemer`` (Babbage 2 under 8) and the utxo-order past-horizon case
(Babbage 7 under 8, up to its text). The shapes here are read from cardano-ledger
8af7a3a9 instead, because Conway's ``applyTx`` cannot give them:

* Babbage 5 (``ReferenceScriptsNotSupported``) and 6 (``ReferenceInputsNotSupported``):
  Conway's V1 ``transTxOutV1`` (Conway/TxInfo.hs:327-343) checks neither, and its V1
  ``TxInfo`` leaves the reference inputs out (:420-454);
* Conway 10 (``PlutusPurposeNotSupported``): a V1/V2 voting or proposing purpose, whose
  ``TxInfo`` already fails with tag 12 or 13;
* an Alonzo error under Babbage's tag 8 (``ImpossibleContextError``), and the
  version-12 rule of Babbage's sum (Babbage/TxInfo.hs:288-317), where tags 1 and 7 move
  under tag 8. Conway's ``ApplyTxErr`` is written at version 9.
"""

from __future__ import annotations

import cbor2

from vibe.cardano.core_types import TxIn
from vibe.cardano.ledger.core.plutus.tx_info import TxOutFromInput, TxOutFromOutput
from vibe.cardano.ledger.eras.alonzo.plutus import tx_info as alonzo
from vibe.cardano.ledger.eras.alonzo.plutus.context import PlutusPurpose, PurposeTag
from vibe.cardano.ledger.eras.babbage import tx_info as babbage
from vibe.cardano.ledger.eras.conway import tx_info as conway

TXID = bytes(range(32))


def _txin(ix: int) -> TxIn:
    return TxIn(TXID, ix)  # type: ignore[arg-type]


def test_reference_scripts_not_supported_is_babbage_5_under_8() -> None:
    """``Sum ReferenceScriptsNotSupported 5 !> To txOutSource`` (Babbage/TxInfo.hs:308-309)."""
    err = conway.BabbageContextError(babbage.ReferenceScriptsNotSupported(TxOutFromOutput(3)))
    assert cbor2.loads(conway.encode_conway_context_error(err)) == [8, [5, [1, 3]]]


def test_reference_inputs_not_supported_is_babbage_6_a_tagged_set() -> None:
    """``Sum ReferenceInputsNotSupported 6 !> To txIns``: ``encodeSet``, tag 258, ascending."""
    err = conway.BabbageContextError(babbage.ReferenceInputsNotSupported((_txin(0), _txin(2))))
    got = conway.encode_conway_context_error(err)
    txin = f"825820{TXID.hex()}"
    assert got.hex() == "8208" + "8206" + "d90102" + "82" + txin + "00" + txin + "02"


def test_plutus_purpose_not_supported_is_conway_10_as_item() -> None:
    """``Sum PlutusPurposeNotSupported 10 !> To purpose`` (Conway/TxInfo.hs:258-259): the
    ``AsItem`` purpose, ``[tag, item]`` (a spending purpose: the ``TxIn``).
    """
    err = conway.PlutusPurposeNotSupported(PlutusPurpose(PurposeTag.SPENDING, item=_txin(1)))
    assert cbor2.loads(conway.encode_conway_context_error(err)) == [10, [0, [TXID, 1]]]


def test_another_alonzo_error_is_babbage_8_around_alonzos_sum() -> None:
    """``AlonzoContextError`` other than tags 1 and 7: ``Sum AlonzoContextError 8 !> To e``,
    then Alonzo's ``Sum ImpossibleContextError 11 !> To text`` (Plutus/TxInfo.hs:266-281).
    """
    err = conway.BabbageContextError(
        babbage.AlonzoContextError(alonzo.ImpossibleContextError("no"))
    )
    assert cbor2.loads(conway.encode_conway_context_error(err)) == [8, [8, [11, "no"]]]


def test_tags_1_and_7_are_flat_before_version_12_and_nested_from_it() -> None:
    """``isPreDijkstraEra = version < 12`` (Babbage/TxInfo.hs:296-317)."""
    missing = conway.BabbageContextError(
        babbage.AlonzoContextError(alonzo.TranslationLogicMissingInput(_txin(4)))
    )
    horizon = conway.BabbageContextError(
        babbage.AlonzoContextError(alonzo.TimeTranslationPastHorizon("late"))
    )
    enc = conway.encode_conway_context_error
    assert cbor2.loads(enc(missing)) == [8, [1, [TXID, 4]]]
    assert cbor2.loads(enc(horizon)) == [8, [7, "late"]]
    assert cbor2.loads(enc(missing, 12)) == [8, [8, [1, [TXID, 4]]]]
    assert cbor2.loads(enc(horizon, 12)) == [8, [8, [7, "late"]]]


def test_a_tx_out_source_from_an_input_is_0_and_a_txin() -> None:
    """``EncCBOR TxOutSource`` (cardano-ledger-core Plutus/TxInfo.hs:99-102)."""
    err = conway.BabbageContextError(babbage.ByronTxOutInContext(TxOutFromInput(_txin(7))))
    assert cbor2.loads(conway.encode_conway_context_error(err)) == [8, [0, [0, [TXID, 7]]]]
