"""Alonzo-family scripts: ``Cardano.Ledger.Alonzo.Scripts`` and ``hashScript``.

Ports cardano-ledger-alonzo at the cardano-node 11.2.4 pins,
``vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Scripts.hs``
(written ``Scripts.hs`` below), for the eras whose ``Script`` is
``AlonzoScript``: Alonzo, Babbage and Conway. Decoding and hashing only;
deserialising a Plutus program (flat) and running it are the Plutus system's
(``decode_plutus_runnable`` in :mod:`vibe.cardano.ledger.core.plutus.language`).

* :data:`AlonzoScript` = :class:`TimelockScript` | :class:`PlutusScript`
  (``data AlonzoScript era = NativeScript !(NativeScript era) | PlutusScript
  !(PlutusScript era)``, Scripts.hs:508-511).
* :class:`PlutusScript`: the era's ``PlutusScript`` (``AlonzoPlutusV1``,
  ``BabbagePlutusV1``/``V2``, ``ConwayPlutusV1``..``V3``), a ``Plutus``
  (language plus :class:`~vibe.cardano.ledger.core.plutus.language.PlutusBinary`)
  that the era supports: ``mkPlutusScript`` (Scripts.hs:610-613;
  Babbage/Scripts.hs:65-69; Conway/Scripts.hs:100-105).
* :func:`dec_alonzo_script`: ``[0, timelock]`` or ``[1..4, script bytes]``
  (Scripts.hs:728-756), the language tags the era allows.
* :func:`hash_script`: Blake2b-224 of the prefix tag and the original bytes
  (``hashScript``, Core.hs:615-620): ``0x00`` for a native script
  (``nativeMultiSigTag``), the language tag for Plutus (``plutusLanguageTag``),
  never a re-encoding.

The era is named as in :data:`vibe.cardano.binary.decoding.ERA_PROT_VER_LOW`
(``"Alonzo"``, ``"Babbage"``, ``"Conway"``); Haskell carries it as a type.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from vibe.cardano.binary.coders import invalid_key
from vibe.cardano.binary.decoder import decode_record_sum
from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.ledger.core.keys import ScriptHash
from vibe.cardano.ledger.core.plutus.language import (
    Language,
    Plutus,
    PlutusBinary,
    hash_plutus_script,
    plutus_language_tag,
)
from vibe.cardano.ledger.eras.allegra.scripts import Timelock, dec_timelock

__all__ = [
    "ERA_LANGUAGES",
    "NATIVE_MULTI_SIG_TAG",
    "AlonzoScript",
    "PlutusLanguageNotInEra",
    "PlutusScript",
    "TimelockScript",
    "alonzo_script_prefix_tag",
    "dec_alonzo_script",
    "dec_plutus_binary",
    "dec_plutus_script",
    "enc_alonzo_script",
    "era_max_language",
    "hash_script",
    "mk_plutus_script",
    "original_bytes",
]


NATIVE_MULTI_SIG_TAG: Final = b"\x00"
"""``nativeMultiSigTag = "\\00"``: the native-script prefix of ``hashScript``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Scripts.hs:143-144)."""

ERA_LANGUAGES: Mapping[str, tuple[Language, ...]] = MappingProxyType(
    {
        "Alonzo": (Language.PlutusV1,),
        "Babbage": (Language.PlutusV1, Language.PlutusV2),
        "Conway": (Language.PlutusV1, Language.PlutusV2, Language.PlutusV3),
    }
)
"""The languages each era's ``mkPlutusScript`` accepts (every other one is
``eraUnsupportedLanguage``): Scripts.hs:610-613 (``AlonzoPlutusV1``),
vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/Scripts.hs:65-69
and vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Scripts.hs:100-105.
``PlutusV4`` is Dijkstra's (upgrade track)."""


def era_max_language(era: str) -> Language:
    """``eraMaxLanguage`` (Scripts.hs:177; the era instances)."""
    return ERA_LANGUAGES[era][-1]


class PlutusLanguageNotInEra(ValueError):
    """``eraUnsupportedLanguage``: the era has no ``PlutusScript`` for this language."""


# ---------------------------------------------------------------------------
# AlonzoScript (Scripts.hs:508-558)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TimelockScript:
    """Haskell's ``NativeScript !(NativeScript era)`` constructor: a ``Timelock``.

    Named for what it holds; ``NativeScript`` is also the name of the
    ``EraScript`` type family (and of pycardano's type), so the Python
    constructor is not.
    """

    timelock: Timelock

    @property
    def original_bytes(self) -> bytes:
        """``originalBytes (NativeScript t) = originalBytes t`` (Scripts.hs:554)."""
        return self.timelock.original_bytes


@dataclass(frozen=True, slots=True)
class PlutusScript:
    """The era's ``PlutusScript``: a Plutus script of a language the era supports.

    Build with :func:`mk_plutus_script`, which refuses a language the era does
    not have (Haskell's ``mkPlutusScript``). ``original_bytes`` is the script
    byte string's content (``deriving newtype SafeToHash`` down to
    ``PlutusBinary``, Language.hs:261-262), not its CBOR encoding.
    """

    era: str
    plutus: Plutus

    @property
    def language(self) -> Language:
        """``plutusScriptLanguage`` (Scripts.hs:269-270)."""
        return self.plutus.language

    @property
    def binary(self) -> PlutusBinary:
        """``plutusScriptBinary`` (Scripts.hs:273-274)."""
        return self.plutus.binary

    @property
    def original_bytes(self) -> bytes:
        """``originalBytes (PlutusScript plutus) = originalBytes plutus`` (Scripts.hs:555)."""
        return self.plutus.binary.original_bytes


AlonzoScript = TimelockScript | PlutusScript
"""``data AlonzoScript era`` (Scripts.hs:508-511)."""


def mk_plutus_script(era: str, plutus: Plutus) -> PlutusScript:
    """The era's ``PlutusScript`` for ``plutus``, or :class:`PlutusLanguageNotInEra`.

    Haskell: ``mkPlutusScript`` of each ``AlonzoEraScript`` instance (see
    :data:`ERA_LANGUAGES`); the failure is ``eraUnsupportedLanguage``
    (Scripts.hs:775-778), whose message this keeps.
    """
    if Language(plutus.language) not in ERA_LANGUAGES[era]:
        raise PlutusLanguageNotInEra(
            f"{Language(plutus.language).name} isn't supported in the {era} era"
        )
    return PlutusScript(era, plutus)


def original_bytes(script: AlonzoScript | Timelock) -> bytes:
    """``originalBytes`` of a script (``SafeToHash (AlonzoScript era)``, Scripts.hs:553-555)."""
    return script.original_bytes


def alonzo_script_prefix_tag(script: AlonzoScript | Timelock) -> bytes:
    """``scriptPrefixTag``: ``0x00`` for a native script, the language tag for Plutus.

    Haskell: ``alonzoScriptPrefixTag`` (Scripts.hs:574-580); Allegra and Mary
    (whose ``Script`` is a bare ``Timelock``) use ``nativeMultiSigTag`` too
    (vendor/cardano-ledger/eras/allegra/impl/src/Cardano/Ledger/Allegra/Scripts.hs:354-362).
    """
    if isinstance(script, PlutusScript):
        return bytes([plutus_language_tag(script.language)])
    return NATIVE_MULTI_SIG_TAG


def hash_script(script: AlonzoScript | Timelock) -> ScriptHash:
    """Blake2b-224 of ``scriptPrefixTag script <> originalBytes script``.

    Haskell: ``hashScript`` (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core.hs:615-620).
    A Plutus script's hash is
    :func:`~vibe.cardano.ledger.core.plutus.language.hash_plutus_script` (equal by
    construction, Language.hs:199-205); a native script's is taken over the
    bytes it was decoded from, so two encodings of one script have two hashes.
    """
    if isinstance(script, PlutusScript):
        return ScriptHash(hash_plutus_script(script.plutus))
    return ScriptHash(
        hashlib.blake2b(NATIVE_MULTI_SIG_TAG + script.original_bytes, digest_size=28).digest()
    )


# ---------------------------------------------------------------------------
# Serialisation (Scripts.hs:695-756)
# ---------------------------------------------------------------------------


def dec_plutus_binary(d: Decoder) -> PlutusBinary:
    """``DecCBOR PlutusBinary``: newtype-derived from ``ShortByteString``.

    Haskell: Language.hs:251-253 and ``instance DecCBOR ShortByteString`` =
    ``decodeByteArray`` (cardano-ledger-binary DecCBOR.hs:428-431): a definite
    byte string below version 12, definite or indefinite from 12.
    """
    return PlutusBinary(d.decode_byte_array())


def dec_plutus_script(d: Decoder, era: str, language: Language) -> PlutusScript:
    """A script byte string of a known language, as the era's ``PlutusScript``.

    Haskell: ``decodePlutusScript slang = decCBOR >>= mkPlutusScript . Plutus``
    (Scripts.hs:695-702): an unsupported language ``fail``s the decode after the
    bytes are read.
    """
    pb = dec_plutus_binary(d)
    try:
        return mk_plutus_script(era, Plutus(language, pb))
    except PlutusLanguageNotInEra as e:
        d.fail(str(e))


def dec_alonzo_script(d: Decoder, era: str) -> AlonzoScript:
    """``[0, timelock]`` or ``[tag, script bytes]`` with tag 1..4 for PlutusV1..V4.

    Haskell: ``instance DecCBOR (Annotator (AlonzoScript era))``
    (Scripts.hs:728-756). Below version 12 it is ``decode (Summands
    "AlonzoScript" decodeScript)`` and from 12 ``decodeRecordSum
    "AlonzoScript"``; both are ``decodeRecordSum`` with two fields per case, so
    a definite list must have length 2 and an indefinite one a break after the
    script. A tag above 4 is ``Invalid n``; a Plutus tag the era does not have
    fails in ``mkPlutusScript``.
    """
    name = "AlonzoScript"

    def case(d: Decoder, tag: int) -> tuple[int, AlonzoScript]:
        if tag == 0:
            return 2, TimelockScript(dec_timelock(d))
        if 1 <= tag <= 4:
            return 2, dec_plutus_script(d, era, Language(tag - 1))
        # Both paths fail with ``invalidKey @(Int, Annotator (AlonzoScript era))``
        # (Scripts.hs:743, 757): the case returns ``(Int, a)`` either way.
        invalid_key(tag, f"(Int,{name})")

    return decode_record_sum(d, name, case)


def enc_alonzo_script(e: Encoder, script: AlonzoScript) -> None:
    """Haskell: ``encodeScript`` / ``encodePlutusScript`` (Scripts.hs:709-726).

    ``[0, timelock]`` (the timelock's original bytes) or ``[1 + language,
    bytes]``.
    """
    e.encode_list_len(2)
    if isinstance(script, TimelockScript):
        e.encode_word(0)
        script.timelock.enc_cbor(e)
    else:
        e.encode_word(int(script.language) + 1)
        e.encode_bytes(script.original_bytes)
