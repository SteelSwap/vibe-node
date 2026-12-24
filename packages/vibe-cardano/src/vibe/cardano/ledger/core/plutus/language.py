"""Plutus language versions, scripts and script arguments, as the ledger sees them.

Contract module (rework plan §2.2, S5 row; §2.3 conflict #3). Mirrors
``Cardano.Ledger.Plutus.Language`` from cardano-ledger-core 1.23 (the
cardano-node 11.2.4 package set):
``vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Plutus/Language.hs``
(written ``Language.hs`` below).

Real here: the :class:`Language` enum and its pure tables (``mkLanguageEnum``,
``languageToText``/``languageFromText``, ``nonNativeLanguages``,
``plutusLanguageTag``, ``guardPlutus``), each checked against the vendored
Haskell source by ``packages/vibe-cardano/tests/plutus/test_contracts.py``.
Filled by module 5.8 (``m7.5.8-language-costmodels``): script hashing
(``hashPlutusScript``), ``toMajorProtocolVersion``, ``decodePlutusRunnable``
and ``isValidPlutus`` (through the uplc fork's ``deserialiseScript``, reached
via :mod:`vibe.cardano.core_types`). ``legacyPlutusArgsToData`` is 5.10's.

Haskell indexes ``Plutus``, ``PlutusRunnable`` and ``PlutusArgs`` by the
language at the type level. Python carries the language as a value instead.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from vibe.cardano.core_types import PlutusData

__haskell_api__ = "Cardano.Ledger.Plutus.Language"

__all__ = [
    "Language",
    "LegacyPlutusArgs2",
    "LegacyPlutusArgs3",
    "LegacyPlutusArgs",
    "Plutus",
    "PlutusArgs",
    "PlutusLanguageNotSupported",
    "PlutusBinary",
    "PlutusRunnable",
    "PlutusV1Args",
    "PlutusV2Args",
    "PlutusV3Args",
    "PlutusV4Args",
    "decode_plutus_runnable",
    "guard_plutus",
    "hash_plutus_script",
    "is_valid_plutus",
    "is_valid_plutus_runnable",
    "language_from_text",
    "language_to_text",
    "legacy_plutus_args_to_data",
    "mk_language_enum",
    "non_native_languages",
    "plutus_language_tag",
    "to_major_protocol_version",
]


class Language(IntEnum):
    """``data Language = PlutusV1 | PlutusV2 | PlutusV3 | PlutusV4`` (Language.hs:273-278).

    The integer value is Haskell's ``fromEnum``, which is also the CBOR
    encoding (``encodeEnum``) and the cost-model map key. ``PlutusV4`` exists
    in 11.2.4's ledger but is guarded until protocol version 12
    (:func:`guard_plutus`); its semantics belong to the upgrade track.
    """

    PlutusV1 = 0
    PlutusV2 = 1
    PlutusV3 = 2
    PlutusV4 = 3


def mk_language_enum(i: int) -> Language | None:
    """``mkLanguageEnum``: a language from its ``Enum`` index, or ``None`` (Language.hs:296-302)."""
    try:
        return Language(i)
    except ValueError:
        return None


def language_to_text(lang: Language) -> str:
    """``languageToText`` (Language.hs:316-320): ``"PlutusV1"`` … ``"PlutusV4"``."""
    return Language(lang).name


def language_from_text(text: str) -> Language:
    """``languageFromText`` (Language.hs:322-327); raises ``ValueError`` like its ``fail``."""
    try:
        return Language[text]
    except KeyError:
        # Haskell's ``show`` of the Text: double-quoted (escapes are not ported;
        # the message is diagnostic only and never encoded on the wire).
        raise ValueError(f'Error decoding Language: "{text}"') from None


def non_native_languages() -> tuple[Language, ...]:
    """``nonNativeLanguages = [minBound .. maxBound]`` (Language.hs:336-337)."""
    return tuple(Language)


_LANGUAGE_TAG = {
    Language.PlutusV1: 0x01,
    Language.PlutusV2: 0x02,
    Language.PlutusV3: 0x03,
    Language.PlutusV4: 0x04,
}

# guardPlutus: the first major protocol version that may decode each language.
_INTRODUCED_IN_PV = {
    Language.PlutusV1: 5,
    Language.PlutusV2: 7,
    Language.PlutusV3: 9,
    Language.PlutusV4: 12,
}


def plutus_language_tag(lang: Language) -> int:
    """``plutusLanguageTag``: the script-hash prefix byte (Language.hs:525, :545, :565, :586)."""
    return _LANGUAGE_TAG[Language(lang)]


class PlutusLanguageNotSupported(ValueError):
    """``guardPlutus`` failed: the language is not decodable at this protocol version."""


def guard_plutus(lang: Language, pv_major: int) -> None:
    """Refuse a language before the protocol version that introduced it.

    Haskell: ``guardPlutus`` (Language.hs:643-652), a decoder-time check:
    PlutusV1 from PV 5, V2 from 7, V3 from 9, V4 from 12. Raises
    :class:`PlutusLanguageNotSupported` with Haskell's message, which uses the
    derived ``Show Version`` (``Version 9``, cardano-ledger-binary
    ``Cardano/Ledger/Binary/Version.hs:55-56``).
    """
    need = _INTRODUCED_IN_PV[Language(lang)]
    if pv_major < need:
        raise PlutusLanguageNotSupported(
            f"{Language(lang).name} is not supported until Version {need} major protocol version"
        )


@dataclass(frozen=True, slots=True)
class PlutusBinary:
    """``newtype PlutusBinary = PlutusBinary ShortByteString`` (Language.hs:251-262).

    The on-chain script bytes: a CBOR bytestring wrapping the flat-encoded
    program. ``originalBytes`` (``SafeToHash``) is the raw byte string.
    """

    binary: bytes

    @property
    def original_bytes(self) -> bytes:
        """``originalBytes`` (Language.hs:261-262)."""
        return self.binary


@dataclass(frozen=True, slots=True)
class Plutus:
    """``newtype Plutus l = Plutus { plutusBinary :: PlutusBinary }`` (Language.hs:181-185).

    ``language`` stands in for the type-level ``l``.
    """

    language: Language
    binary: PlutusBinary


@dataclass(frozen=True, slots=True)
class PlutusRunnable:
    """A script together with its decoded form (Language.hs:136-143).

    ``decoded`` is ``plutusRunnableResult``: either the plutus-ledger-api
    ``ScriptForEvaluation`` or the ``ScriptDecodeError`` that
    ``deserialiseScript`` raised (both defined by module 5.7,
    in the uplc fork's ``uplc.ledger_api``, decision of 2026-12-22). It is typed
    ``object`` here because contracts import no implementation module.
    """

    plutus: Plutus
    script_hash: bytes
    decoded: object


def hash_plutus_script(p: Plutus) -> bytes:
    """Blake2b-224 of the language tag byte followed by the script bytes.

    Haskell: ``hashPlutusScript`` (Language.hs:199-205):
    ``Hash.hashWith id (BS.singleton (plutusLanguageTag p) <> originalBytes p)``
    with ``ScriptHash``'s ``Blake2b_224``. Equal to ``hashScript`` of the
    era's ``PlutusScript``.
    """
    import hashlib

    tag = bytes([plutus_language_tag(p.language)])
    return hashlib.blake2b(tag + p.binary.original_bytes, digest_size=28).digest()


def to_major_protocol_version(pv_major: int) -> int:
    """``toMajorProtocolVersion = P.MajorProtocolVersion . getVersion`` (Language.hs:167-168).

    The ledger's decoder ``Version`` as plutus-ledger-api's
    ``MajorProtocolVersion`` (the uplc fork's, through the core-types facade).
    """
    from vibe.cardano.core_types import MajorProtocolVersion

    return MajorProtocolVersion(int(pv_major))


def _deserialise_ledger_language(lang: Language) -> int:
    """The plutus-ledger-api language whose ``deserialiseScript`` the instance calls.

    ``PlutusV1``-``PlutusV3`` use their own module; ``PlutusV4`` uses
    ``PV3.deserialiseScript`` (Language.hs:526-527, :546-547, :566-567, :587-588).
    """
    return min(int(lang), int(Language.PlutusV3))


def decode_plutus_runnable(pv_major: int, p: Plutus) -> PlutusRunnable:
    """Deserialise ``p`` for evaluation at major protocol version ``pv_major``.

    Haskell: ``decodePlutusRunnable`` (class method, Language.hs:474-478; the
    instances at :526-527, :546-547, :566-567, :587-588):
    ``PlutusRunnable p (hashPlutusScript p) (PV<n>.deserialiseScript
    (toMajorProtocolVersion pv) bs)``. Never raises on bad script bytes: the
    ``ScriptDecodeError`` (``CBORDeserialiseError``, ``RemainderError``,
    ``LedgerLanguageNotAvailableError``, ``PlutusCoreLanguageNotAvailableError``,
    the core-types facade's) is kept in :attr:`PlutusRunnable.decoded`, and the
    decoded program otherwise. ``deserialiseScript`` is the uplc fork's
    (``unflatten`` with ``ledger_language``/``protocol_version``, plutus 1.71
    ``PlutusLedgerApi.Common.SerialisedScript.deserialiseScript``).
    """
    from vibe.cardano.core_types import ScriptDecodeError, unflatten

    decoded: object
    try:
        decoded = unflatten(
            p.binary.original_bytes,
            ledger_language=_deserialise_ledger_language(p.language),
            protocol_version=to_major_protocol_version(pv_major),
        )
    except ScriptDecodeError as e:
        decoded = e
    return PlutusRunnable(plutus=p, script_hash=hash_plutus_script(p), decoded=decoded)


def is_valid_plutus_runnable(pr: PlutusRunnable) -> bool:
    """``isValidPlutusRunnable = isRight . plutusRunnableResult`` (Language.hs:240-242)."""
    from vibe.cardano.core_types import ScriptDecodeError

    return not isinstance(pr.decoded, ScriptDecodeError)


def is_valid_plutus(pv_major: int, p: Plutus) -> bool:
    """Whether ``p`` deserialises at ``pv_major`` (feeds UTXOW ``MalformedScriptWitnesses``).

    Haskell: ``isValidPlutus v = isValidPlutusRunnable . decodePlutusRunnable v``
    (Language.hs:237-238).
    """
    return is_valid_plutus_runnable(decode_plutus_runnable(pv_major, p))


# --- Script arguments -------------------------------------------------------
#
# Haskell's ``PlutusArgs l`` (a data family, Language.hs:467, instances at
# :522, :542, :562, :583) holds the typed ``ScriptContext`` of version ``l``.
# The ledger only ever consumes it through ``toData`` (``legacyPlutusArgsToData``
# and the ``EncCBOR`` instances), so here the context is held as its ``Data``
# image, built by the TxInfo modules (5.9a/5.9b).


@dataclass(frozen=True, slots=True)
class LegacyPlutusArgs2:
    """``LegacyPlutusArgs2 redeemer scriptContext`` (Language.hs:370-375): non-spending V1/V2."""

    redeemer: PlutusData
    script_context: PlutusData


@dataclass(frozen=True, slots=True)
class LegacyPlutusArgs3:
    """``LegacyPlutusArgs3 datum redeemer scriptContext`` (Language.hs:376-381): V1/V2 spending."""

    datum: PlutusData
    redeemer: PlutusData
    script_context: PlutusData


LegacyPlutusArgs = LegacyPlutusArgs2 | LegacyPlutusArgs3


@dataclass(frozen=True, slots=True)
class PlutusV1Args:
    """``PlutusV1Args { unPlutusV1Args :: LegacyPlutusArgs 'PlutusV1 }`` (Language.hs:522)."""

    args: LegacyPlutusArgs


@dataclass(frozen=True, slots=True)
class PlutusV2Args:
    """``PlutusV2Args { unPlutusV2Args :: LegacyPlutusArgs 'PlutusV2 }`` (Language.hs:542)."""

    args: LegacyPlutusArgs


@dataclass(frozen=True, slots=True)
class PlutusV3Args:
    """``PlutusV3Args { unPlutusV3Args :: PV3.ScriptContext }`` (Language.hs:562): one argument."""

    script_context: PlutusData


@dataclass(frozen=True, slots=True)
class PlutusV4Args:
    """``PlutusV4Args`` (Language.hs:583). Upgrade track only: nothing builds it before PV 12."""

    script_context: PlutusData


PlutusArgs = PlutusV1Args | PlutusV2Args | PlutusV3Args | PlutusV4Args


def legacy_plutus_args_to_data(args: PlutusArgs) -> tuple[PlutusData, ...]:
    """The script's argument list, in application order.

    Haskell: ``legacyPlutusArgsToData`` (Language.hs:449-452) for V1/V2 and
    ``(:[]) . toData`` for V3/V4 (the ``evaluatePlutusRunnable`` instances).
    Implemented by m7.5.10-ledger-evaluate.
    """
    raise NotImplementedError("m7.5.10-ledger-evaluate implements legacy_plutus_args_to_data")
