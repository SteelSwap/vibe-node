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
via :mod:`vibe.cardano.core_types`). Filled by module 5.10
(``m7.5.10-ledger-evaluate``): ``legacyPlutusArgsToData`` and the ``EncCBOR``/``DecCBOR``
instances of ``PlutusArgs`` that the ``PlutusWithContext`` debug blob uses.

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
    "dec_plutus_args",
    "decode_plutus_runnable",
    "enc_plutus_args",
    "guard_plutus",
    "hash_plutus_script",
    "is_valid_plutus",
    "is_valid_plutus_runnable",
    "language_from_text",
    "language_to_text",
    "legacy_plutus_args_to_data",
    "mk_language_enum",
    "non_native_languages",
    "plutus_args_language",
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
    ``deserialiseScript`` raised (both the uplc fork's, module 5.7, through the
    core-types facade). It is typed ``object`` here because the facade is
    imported lazily, when a script is decoded.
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
    ``ScriptForEvaluation`` otherwise. ``deserialiseScript`` is the uplc fork's
    port of plutus 1.71 ``PlutusLedgerApi.Common.SerialisedScript.deserialiseScript``
    (SerialisedScript.hs:244-278).
    """
    from vibe.cardano.core_types import ScriptDecodeError, deserialise_script

    decoded: object
    try:
        decoded = deserialise_script(
            _deserialise_ledger_language(p.language),
            to_major_protocol_version(pv_major),
            p.binary.original_bytes,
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


def _context_to_data(ctx: object) -> PlutusData:
    """``PV3.toData`` of a typed ``ScriptContext`` (the uplc fork's ledger-API value).

    A context already held as its ``Data`` image is returned as it is.
    """
    to_data = getattr(ctx, "to_data", None)
    return to_data() if to_data is not None else ctx  # type: ignore[return-value]


def legacy_plutus_args_to_data(args: PlutusArgs) -> tuple[PlutusData, ...]:
    """The script's argument list, in application order.

    Haskell: ``legacyPlutusArgsToData`` (Language.hs:449-452) for V1/V2:
    ``[redeemer, toData ctx]`` or ``[datum, redeemer, toData ctx]``; and, for V3/V4,
    the ``PV3.toData . unPlutusV3Args`` the ``evaluatePlutusRunnable`` instances apply
    (Language.hs:568-571, :589-592): the single ``ScriptContext``.
    """
    if isinstance(args, (PlutusV1Args, PlutusV2Args)):
        a = args.args
        if isinstance(a, LegacyPlutusArgs2):
            return (a.redeemer, _context_to_data(a.script_context))
        return (a.datum, a.redeemer, _context_to_data(a.script_context))
    if isinstance(args, (PlutusV3Args, PlutusV4Args)):
        return (_context_to_data(args.script_context),)
    raise TypeError(f"not a PlutusArgs value: {type(args).__name__}")


def plutus_args_language(args: PlutusArgs) -> Language:
    """The type-level language of a ``PlutusArgs l``, as a value."""
    for cls, lang in _ARGS_LANGUAGE.items():
        if isinstance(args, cls):
            return lang
    raise TypeError(f"not a PlutusArgs value: {type(args).__name__}")


_ARGS_LANGUAGE: dict[type, Language] = {
    PlutusV1Args: Language.PlutusV1,
    PlutusV2Args: Language.PlutusV2,
    PlutusV3Args: Language.PlutusV3,
    PlutusV4Args: Language.PlutusV4,
}


def enc_plutus_args(e: object, args: PlutusArgs) -> None:
    """``EncCBOR (PlutusArgs l)``.

    V1/V2: ``encCBOR . legacyPlutusArgsToData`` (Language.hs:408-409), the ledger's
    ``encodeList`` of ``Data`` (cardano-ledger-binary Encoder.hs:499-508: definite up
    to 23 elements from version 2); V3/V4: ``encCBOR . PV3.toData`` of the context
    (``EncCBOR PV3.ScriptContext``, cardano-ledger-binary Encoding/EncCBOR.hs:468-472).
    ``Data`` is plutus-core's ``encodeData`` (``EncCBOR PV1.Data``, :457-460).
    """
    from vibe.cardano.binary.encoder import encode_list
    from vibe.cardano.core_types import encode_data

    def enc_data(e: object, d: PlutusData) -> None:
        e.encode_pre_encoded(encode_data(d))  # type: ignore[attr-defined]

    items = legacy_plutus_args_to_data(args)
    if isinstance(args, (PlutusV1Args, PlutusV2Args)):
        encode_list(e, enc_data, list(items))  # type: ignore[arg-type]
    else:
        enc_data(e, items[0])


def _context_from_data(lang: Language, d: PlutusData) -> object:
    """``decodeScriptContextFromData`` (cardano-ledger-binary Decoding/DecCBOR.hs:701-705)."""
    from vibe.cardano.core_types import ledger_api_v1, ledger_api_v2, ledger_api_v3

    api = {
        Language.PlutusV1: ledger_api_v1,
        Language.PlutusV2: ledger_api_v2,
        Language.PlutusV3: ledger_api_v3,
    }[Language(lang)]
    ctx = api.ScriptContext.from_data(d)
    if ctx is None:
        raise ValueError("ScriptContext cannot be decoded from Data")
    return ctx


def dec_plutus_args(d: object, lang: Language) -> PlutusArgs:
    """``DecCBOR (PlutusArgs l)`` for the language ``lang``.

    V1/V2: a list of 2 or 3 ``Data`` (Language.hs:411-421), the last parsed with
    ``fromData`` as the language's ``ScriptContext``; V3: one ``Data``, the
    ``ScriptContext`` (``DecCBOR PV3.ScriptContext``, Decoding/DecCBOR.hs:695-696).
    PlutusV4 (upgrade track) is refused, as the V4 context type is not ported.

    Raises:
        ValueError: on a wrong argument count or a context ``fromData`` rejects
            (Haskell's ``fail``).
    """
    from vibe.cardano.binary.decoder import decode_list
    from vibe.cardano.core_types import decode_data_at

    def dec_data(d: object) -> PlutusData:
        return d.from_plain_decoder(decode_data_at)  # type: ignore[attr-defined]

    lang = Language(lang)
    if lang in (Language.PlutusV1, Language.PlutusV2):
        items = decode_list(d, dec_data)  # type: ignore[arg-type]
        if len(items) == 2:
            legacy: LegacyPlutusArgs = LegacyPlutusArgs2(
                items[0], _context_from_data(lang, items[1])
            )
        elif len(items) == 3:
            legacy = LegacyPlutusArgs3(items[0], items[1], _context_from_data(lang, items[2]))
        else:
            raise ValueError(f"Invalid number of aruments {len(items)} is encoded for {lang.name}")
        return PlutusV1Args(legacy) if lang == Language.PlutusV1 else PlutusV2Args(legacy)
    if lang == Language.PlutusV3:
        return PlutusV3Args(_context_from_data(lang, dec_data(d)))
    raise ValueError("PlutusV4 arguments: Dijkstra, upgrade track (VNODE-598)")
