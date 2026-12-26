"""Alonzo-family auxiliary data: the scripts it carries and ``validateAlonzoTxAuxData``.

Ports, at the cardano-node 11.2.4 pins (cardano-ledger 8af7a3a9), from
vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/TxAuxData.hs
(``TxAuxData.hs`` below):

* :func:`alonzo_tx_aux_data_plutus_scripts`: the Plutus part of
  ``getAlonzoTxAuxDataScripts`` (TxAuxData.hs:192-208), read from the bytes the decoder
  accepted. ``decodeTxAuxDataByTokenType`` (TxAuxData.hs:302-312) picks the form: a map
  is Shelley metadata and a list ``[metadata, native scripts]`` Allegra's, neither with
  a Plutus script; tag 259 is Alonzo's sparse map, whose keys 2, 3 and 4 hold PlutusV1,
  V2 and V3 scripts (``auxDataField``, TxAuxData.hs:290-300);
* :func:`is_valid_script`: ``isValidScript`` (TxAuxData.hs:494-515), also read by
  Babbage's ``validateScriptsWellFormed``;
* :func:`validate_alonzo_tx_aux_data`: ``validateAlonzoTxAuxData`` (TxAuxData.hs:362-373),
  Conway's ``validateTxAuxData`` (vendor/cardano-ledger/eras/conway/impl/src/Cardano/
  Ledger/Conway/TxAuxData.hs:30): every script in the auxiliary data is valid. A native
  script always is (``deepseq``); a Plutus script must deserialise at the protocol
  version.

Nothing on the live path calls this module before checkpoint C2.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from vibe.cardano.binary.decoder import allow_tag
from vibe.cardano.binary.decoding import Decoder, TokenType, Version, decode_full_decoder
from vibe.cardano.ledger.core.plutus.language import (
    Language,
    Plutus,
    PlutusBinary,
    is_valid_plutus,
    is_valid_plutus_runnable,
)
from vibe.cardano.ledger.eras.alonzo.scripts import PlutusScript, dec_plutus_binary, hash_script

if TYPE_CHECKING:
    from vibe.cardano.core_types import ScriptHash
    from vibe.cardano.ledger.eras.alonzo.scripts import AlonzoScript

__all__ = [
    "alonzo_tx_aux_data_plutus_scripts",
    "is_valid_script",
    "validate_alonzo_tx_aux_data",
]

_ALONZO_AUX_TAG = 259
_SET_TAG = 258
#: ``auxDataField`` keys of the Plutus script lists up to Conway (TxAuxData.hs:296-298).
_PLUTUS_KEYS = {2: Language.PlutusV1, 3: Language.PlutusV2, 4: Language.PlutusV3}


def alonzo_tx_aux_data_plutus_scripts(
    aux_bytes: bytes, version: Version, era: str = "Conway"
) -> list[PlutusScript]:
    """The Plutus scripts of auxiliary data the decoder accepted at ``version``, by language."""

    def walk(d: Decoder) -> list[PlutusScript]:
        if d.peek_token_type() not in (TokenType.TAG, TokenType.TAG64):
            d.skip_well_formed()  # type: ignore[attr-defined]
            return []
        d.decode_tag()
        n = d.decode_map_len_or_indef()
        by_lang: dict[Language, list[PlutusBinary]] = {}
        i = 0
        while (i < n) if n is not None else not d.decode_break_or():
            key = d.decode_word()
            lang = _PLUTUS_KEYS.get(key)
            if lang is None:
                d.skip_well_formed()  # type: ignore[attr-defined]
            else:
                allow_tag(d, _SET_TAG)
                m = d.decode_list_len_or_indef()
                j = 0
                while (j < m) if m is not None else not d.decode_break_or():
                    by_lang.setdefault(lang, []).append(dec_plutus_binary(d))
                    j += 1
            i += 1
        return [
            PlutusScript(era, Plutus(lang, binary))
            for lang in sorted(by_lang)
            for binary in by_lang[lang]
        ]

    return decode_full_decoder(version, "TxAuxData", walk, aux_bytes)


def is_valid_script(
    cache: Mapping[ScriptHash, Any], pv_major: int, script_hash: ScriptHash, script: AlonzoScript
) -> bool:
    """``isValidScript`` (TxAuxData.hs:494-515).

    A Plutus script is valid if its cached ``PlutusRunnable`` decoded
    (``isValidPlutusRunnable``), else if it deserialises at ``pv_major``
    (``isValidPlutusScript``). A native script is always valid. ``cache`` is the
    ``StAnnTx`` cache of ``SupportedPlutusRunnable`` by script hash
    (:class:`vibe.cardano.ledger.core.plutus.language.PlutusRunnable` values).
    """
    if not isinstance(script, PlutusScript):
        return True
    cached = cache.get(script_hash)
    if cached is not None:
        return is_valid_plutus_runnable(cached)
    return is_valid_plutus(pv_major, script.plutus)


def validate_alonzo_tx_aux_data(
    cache: Mapping[ScriptHash, Any], pv_major: int, aux_bytes: bytes, version: Version
) -> bool:
    """``validateAlonzoTxAuxData`` (TxAuxData.hs:362-373): all its scripts are valid."""
    return all(
        is_valid_script(cache, pv_major, hash_script(s), s)
        for s in alonzo_tx_aux_data_plutus_scripts(aux_bytes, version)
    )
