"""Shelley-family transactions: ``Cardano.Ledger.Shelley.Tx`` and the pre-Conway part decoders.

A Shelley, Allegra or Mary transaction is ``ShelleyTx``: a record of exactly three
items, ``[body, witness set, auxiliary data / null]`` (``RecD ShelleyTx <*! From <*!
From <*! D (decodeNullStrictMaybe decCBOR)``, ``T``:185-197); Allegra and Mary use the
same type (``Tx l AllegraEra = MkAllegraTx (ShelleyTx l AllegraEra)``). Alonzo and
Babbage use ``AlonzoTx`` (``vibe.cardano.ledger.eras.alonzo.tx``). Each part is
memoized, so the TxId, the size and the auxiliary-data hash are functions of the
parts' original bytes; nothing is re-encoded.

Every era decodes at its own ``eraProtVerLow`` (Shelley 2, Allegra 3, Mary 4, Alonzo 5,
Babbage 7: ``Era.hs``:95-124) with its own decoders. Design D-I1 (m7.1.11): each part is
the pycardano fork's (``TxBody``, ``TxWits``, ``TxAuxData`` ``.from_cbor`` at that
version), which is what the fork's ``Transaction`` decoder runs per element. The fork
has one body and one witness set for every era, gated on the protocol version, so it is
looser than an era's own decoder in the places this module checks first, on the
part's bytes (:class:`EraTxRules`):

* the body's key set and required keys: every era has its own ``SparseKeyed`` table
  (``boxBody`` / ``bodyFields``, unknown keys ``invalidField``), and Shelley requires
  the ttl (key 3); Allegra's key 9 is ``()`` (``DecCBOR () = decodeNull``), Mary's the
  ``MultiAsset`` mint;
* the witness set's key set (Shelley to Mary ``ShelleyTxWitsRaw`` keys 0-2; Alonzo
  ``AlonzoTxWitsRaw`` 0-5, Babbage 0-6);
* coin-only values before Mary (``Value ShelleyEra = Coin``, ``Value AllegraEra = Coin``):
  an output amount ``[coin, multiasset]`` is ``decodeWord64``'s failure;
* the auxiliary-data forms: Shelley a metadata map only (``ShelleyTxAuxData``),
  Allegra and Mary a map or ``[metadata, scripts]`` (``AllegraTxAuxData``, anything
  else ``"Failed to decode AuxiliaryDataRaw"``), Alonzo onwards also tag 259.

Where the pinned fork (91a27fc) cannot give Haskell's answer the decoder raises
``NotImplementedError`` (no verdict) naming the owner: a body with a protocol-parameter
update (key 6; the fork keeps ``ProposedPPUpdates`` undecoded) and a genesis-delegation
or MIR certificate (tags 5, 6; the fork refuses them before version 9). Both wait on the
fork repin with pycardano PR #18 (M7.1.4e, VNODE-687).

Haskell counterparts (11.2.4 pins, under vendor/cardano-ledger/):

* ``T`` = eras/shelley/impl/src/Cardano/Ledger/Shelley/Tx.hs: ``DecCBOR (Annotator
  (ShelleyTx l era))`` (:185-197), ``EncCBOR (ShelleyTx l era)`` (:294-303),
  ``sizeShelleyTxF`` (:165-176);
* ``SB`` = eras/shelley/impl/src/Cardano/Ledger/Shelley/TxBody.hs: ``DecCBOR
  (ShelleyTxBodyRaw l ShelleyEra)`` (:136-146), ``boxBody`` (:194-203);
* eras/allegra/impl/src/Cardano/Ledger/Allegra/TxBody.hs: ``DecCBOR (AllegraTxBodyRaw
  ma l era)`` (:140-157), ``bodyFields`` (:197-225); Mary's ``MaryTxBodyRaw = AllegraTxBodyRaw
  MultiAsset`` (eras/mary/impl/src/Cardano/Ledger/Mary/TxBody.hs:93);
* eras/shelley/impl/src/Cardano/Ledger/Shelley/TxWits.hs: ``DecCBOR (Annotator
  (ShelleyTxWitsRaw era))`` (:242-274);
* eras/shelley/impl/src/Cardano/Ledger/Shelley/TxAuxData.hs (:60-70) and
  eras/allegra/impl/src/Cardano/Ledger/Allegra/TxAuxData.hs (:186-212);
* libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Coders.hs: ``decodeSparse``,
  ``applyField``, ``duplicateKey``, ``unusedRequiredKeys`` (:545-660);
* libs/cardano-ledger-core/src/Cardano/Ledger/Core.hs: ``txIdTx`` (:671-672),
  ``txIdTxBody`` (:674-675), ``hashTxAuxData`` (:506-507).
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from vibe.cardano.binary.decoding import (
    Decoder,
    DecoderError,
    DecoderErrorDeserialiseFailure,
    TokenType,
    Version,
)
from vibe.cardano.binary.memo_bytes import SafeHash
from vibe.cardano.core_types import (
    TxAuxData,
    TxAuxDataHash,
    TxBody,
    TxId,
    TxWits,
    original_cbor,
)

# Haskell: Cardano.Ledger.Shelley.Tx

__all__ = [
    "SHELLEY",
    "EraTxRules",
    "PreConwayTxBody",
    "ShelleyTx",
    "decode_era_aux_data",
    "decode_era_tx_body",
    "decode_era_tx_wits",
    "decode_shelley_era_tx",
    "decode_shelley_tx",
    "era_tx_part_decoders",
    "fork_owner_message",
]

_LIST_LEN_3 = b"\x83"  # encodeListLen 3 (Rec ShelleyTx, 3 fields)
_NULL = b"\xf6"  # encodeNull

#: Who gives the answers the pinned fork cannot (the decoder raises NotImplementedError).
FORK_REPIN_OWNER = "M7.1.4e pycardano repin with fork PR #18, VNODE-687"


def fork_owner_message(what: str) -> str:
    """The no-verdict text for a pre-Conway form the pinned fork cannot judge."""
    return (
        f"{what}: the pinned pycardano fork cannot decode it as Haskell does ({FORK_REPIN_OWNER})"
    )


_LISTS = frozenset({TokenType.LIST_LEN, TokenType.LIST_LEN64, TokenType.LIST_LEN_INDEF})
_MAPS = frozenset({TokenType.MAP_LEN, TokenType.MAP_LEN64, TokenType.MAP_LEN_INDEF})
_TAGS = frozenset({TokenType.TAG, TokenType.TAG64})


@dataclass(frozen=True, slots=True)
class EraTxRules:
    """What one pre-Conway era's own decoders allow that the fork's shared ones do not check.

    Attributes:
        era: The era's name (``"Shelley"`` ... ``"Babbage"``).
        version: The era's ``eraProtVerLow``, the version every part decodes at.
        body_name: The ``SparseKeyed`` name of the era's body decoder.
        body_keys: The keys of the era's ``boxBody`` / ``bodyFields`` (any other key is
            ``invalidField``).
        required: The ``SparseKeyed`` required fields ``(key, name)``.
        wits_name: The ``SparseKeyed`` name of the era's witness-set decoder.
        wits_keys: The keys of its ``witField`` table.
        unit_mint: Key 9 is ``()`` (Allegra), decoded by ``decodeNull``.
        coin_only: ``Value era = Coin`` (Shelley, Allegra): an output amount is a coin.
        aux_forms: The token types the era's ``TxAuxData`` decoder dispatches on.
        aux_fail: Its failure text for any other token.
        flag: The transaction is ``AlonzoTx`` (an optional is-valid flag).
        ref_scripts: Outputs (keys 1 and 16) may carry a reference script (Babbage).
        unsupported_plutus_wits: Witness keys whose Plutus language the era's
            ``mkPlutusScript`` refuses, with the language's name: each script of such a
            list fails (``"PlutusV2 isn't supported in the Alonzo era"``), an empty
            list decodes (``scriptDecoder`` = ``decodeList``, Alonzo TxWits.hs:748-781).
    """

    era: str
    version: Version
    body_name: str
    body_keys: frozenset[int]
    required: tuple[tuple[int, str], ...]
    wits_name: str
    wits_keys: frozenset[int]
    unit_mint: bool = False
    coin_only: bool = False
    aux_forms: frozenset[TokenType] = field(default=_MAPS)
    aux_fail: str = "expected map len or indef"
    flag: bool = False
    unsupported_plutus_wits: tuple[tuple[int, str], ...] = ()
    ref_scripts: bool = False


#: ``guardPlutus`` of ``AlonzoTxAuxData`` (Alonzo TxAuxData.hs:261-300): the tag-259 map's
#: Plutus keys and the protocol version each language needs, checked before the value.
AUX_PLUTUS_KEYS: dict[int, tuple[str, int]] = {
    2: ("PlutusV1", 5),
    3: ("PlutusV2", 7),
    4: ("PlutusV3", 9),
    5: ("PlutusV4", 12),
}


# ---------------------------------------------------------------------------
# Era rules on a part's bytes (run before the fork's decoder)
# ---------------------------------------------------------------------------


def _skip(d: Decoder) -> None:
    d.skip_well_formed()  # type: ignore[attr-defined]


def _decode_unit(d: Decoder) -> None:
    """``DecCBOR ()``: ``decodeNull`` (cardano-ledger-binary DecCBOR.hs:142-144)."""
    d.decode_null()


def _list_items(d: Decoder) -> list[tuple[int, bytes]]:
    """The items of the list at ``d``, each as ``(offset, original bytes)``."""
    n = d.decode_list_len_or_indef()  # type: ignore[attr-defined]
    items: list[tuple[int, bytes]] = []
    while (len(items) < n) if n is not None else not d.decode_break_or():  # type: ignore[attr-defined]
        at = d.offset()
        items.append((at, d.with_slice(_skip)[1]))  # type: ignore[attr-defined]
    return items


def _head_items(raw: bytes, version: Version, count: int) -> list[tuple[TokenType, int]] | None:
    """The token types and offsets of the first ``count`` items of the list ``raw``, or
    ``None`` when ``raw`` is no such list (left to the fork, which refuses it).
    """
    from vibe.cardano.binary.decoder import VersionedDecoder

    d = VersionedDecoder(raw, version)
    try:
        if d.peek_token_type() not in _LISTS:
            return None
        n = d.decode_list_len_or_indef()  # type: ignore[attr-defined]
        out: list[tuple[TokenType, int]] = []
        while len(out) < count and ((len(out) < n) if n is not None else not d.decode_break_or()):  # type: ignore[attr-defined]
            out.append((d.peek_token_type(), d.offset()))
            _skip(d)
        return out
    except DecoderError:
        return None


def _check_coin_amounts(d: Decoder) -> None:
    """Key 1 of a Shelley or Allegra body: no output amount may be a ``MaryValue``.

    ``ShelleyTxOut``'s value is ``Coin`` there (``decodeWord64``); the fork's shared
    output decoder takes ``[coin, multiasset]`` at every version. Only that one case is
    refused here: any other shape is left to the fork (which refuses it, as Haskell does).
    """
    for at, item in _list_items(d):
        head = _head_items(item, d.version, 2)  # type: ignore[attr-defined]
        if head is not None and len(head) == 2 and head[1][0] in _LISTS:
            raise DecoderErrorDeserialiseFailure("TxOut", at + head[1][1], "expected word")


def _check_certs(d: Decoder) -> str | None:
    """Key 4: a genesis-delegation (5) or MIR (6) certificate has no verdict yet (VNODE-687).

    Returns what to name in the ``NotImplementedError``, raised after the whole body's
    table has been walked, so a refusal later in the map still wins.
    """
    from vibe.cardano.binary.decoder import VersionedDecoder

    for _at, item in _list_items(d):
        head = _head_items(item, d.version, 1)  # type: ignore[attr-defined]
        if head and head[0][0] is TokenType.UINT:
            c = VersionedDecoder(item, d.version)  # type: ignore[attr-defined]
            c.decode_list_len_or_indef()  # type: ignore[attr-defined]
            tag = c.decode_word()  # type: ignore[attr-defined]
            if tag in (5, 6):
                return "a genesis delegation certificate" if tag == 5 else "a MIR certificate"
    return None


def _native_scripts(d: Decoder) -> None:
    """A list of native scripts through vibe's ``dec_timelock`` (M7.1.6).

    The pinned fork's ``NativeScript`` takes a ``RequireMOf`` count outside ``Int`` and
    a slot outside ``Word64``; Haskell's decoders refuse them (``expected int``,
    ``expected word``): Allegra's ``Timelock`` (eras/allegra/impl/src/Cardano/Ledger/
    Allegra/Scripts.hs:246-287) and Shelley's ``MultiSig``, whose tags 0-3 have the
    same fields (``decodeRecordSum "MultiSig"``, eras/shelley/impl/src/Cardano/Ledger/
    Shelley/Scripts.hs:271-285; ``m <- decCBOR`` is an ``Int``). The script tags each era
    allows stay the fork's verdict. Found by the wave K review of M7.1.15a; M7.1.10b
    does the same for Conway.
    """
    from vibe.cardano.binary.decoder import decode_list
    from vibe.cardano.ledger.eras.allegra.scripts import dec_timelock

    decode_list(d, dec_timelock)


def _decode_ref_script_bytes(d: Decoder) -> bytes:
    """``decodeBytes`` after ``decodeNestedCborTag``: definite below version 12."""
    return d.decode_bytes()  # type: ignore[attr-defined]


def _check_ref_script(d: Decoder) -> None:
    """One Babbage output: its native reference script through ``dec_timelock``.

    Key 3 of a map-form output is ``decodeCIC "Script"`` (eras/babbage/impl/src/Cardano/
    Ledger/Babbage/TxOut.hs:778-785): ``decodeNestedCborBytes`` (cborg's ``decodeTag``,
    any head width, then ``decodeBytes``, definite below version 12) and the whole
    ``AlonzoScript``, whose summand 0 is the native script. Any other shape is the fork's.
    """
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.ledger.eras.allegra.scripts import dec_timelock

    if d.peek_token_type() not in _MAPS:
        _skip(d)
        return
    n = d.decode_map_len_or_indef()  # type: ignore[attr-defined]
    i = 0
    while (i < n) if n is not None else not d.decode_break_or():  # type: ignore[attr-defined]
        i += 1
        k = d.decode_word()  # type: ignore[attr-defined]
        if k != 3 or d.peek_token_type() not in _TAGS:
            _skip(d)
            continue
        if d.decode_tag64() != 24:  # type: ignore[attr-defined]
            _skip(d)
            continue
        inner = _decode_ref_script_bytes(d)
        s = VersionedDecoder(inner, d.version)  # type: ignore[attr-defined]
        try:
            s.decode_list_len_or_indef()
            if s.decode_word() == 0:
                dec_timelock(s)
        except DecoderError as e:
            raise DecoderErrorDeserialiseFailure("TxOut", d.offset(), f"Script: {e}") from e


#: cborg's failure on ``null`` where a body field's decoder reads its type.
_NULL_FIELD_FAILURE: dict[int, str] = {
    0: "expected list len or indef",
    1: "expected list len or indef",
    2: "expected word64",
    3: "expected word64",
    4: "expected list len or indef",
    5: "expected map len or indef",
    6: "expected list len or indef",
    7: "expected bytes",
    8: "expected word64",
    9: "expected map len or indef",
    11: "expected bytes",
    13: "expected list len or indef",
    14: "expected list len or indef",
    15: "expected word8",
    16: "expected list len or indef",
    17: "expected word64",
    18: "expected list len or indef",
}


@dataclass(slots=True)
class _BodyShape:
    keys: set[int]
    update: bool = False
    cert: str | None = None  # an unjudgeable certificate (5 or 6), named
    unit_mint_at: tuple[int, int] | None = None  # (key start, value end) of Allegra's key 9


def _sparse_keys(
    d: Decoder,
    name: str,
    keys: frozenset[int],
    required: tuple[tuple[int, str], ...],
    field: Callable[[Decoder, int, int], None],
) -> set[int]:
    """``decodeSparse`` over raw fields: ``applyField`` reads each key with ``decodeWord``,
    refuses a repeated one (``duplicateKey``) and one outside ``keys`` (``invalidField``,
    whose ``Invalid`` names ``(Int,Void)``), then runs ``field(d, key, key_start)``;
    after the map every required key must have been seen (``unusedRequiredKeys``).
    Haskell: Coders.hs:545-581, 634-654.
    """
    from vibe.cardano.binary.coders import duplicate_key, invalid_key, unused_required_keys

    seen: set[int] = set()

    def apply_field() -> None:
        key_start = d.offset()
        k = d.decode_word()  # type: ignore[attr-defined]
        if k in seen:
            duplicate_key(name, k)
        if k not in keys:
            invalid_key(k, "(Int,Void)")
        field(d, k, key_start)
        seen.add(k)

    n = d.decode_map_len_or_indef()  # type: ignore[attr-defined]
    if n is not None:
        for _ in range(n):
            apply_field()
    else:
        while not d.decode_break_or():  # type: ignore[attr-defined]
            apply_field()
    if not all(k in seen for k, _ in required):
        unused_required_keys(seen, required, name)
    return seen


def _body_shape(rules: EraTxRules, raw: bytes, version: Version) -> _BodyShape:
    """Run the era's ``SparseKeyed`` table over the body's map: its keys, required keys
    and duplicates as ``decodeSparse`` checks them, the fields kept as raw items.

    Raises:
        DecoderError: Haskell's refusal (an unknown or repeated key, a missing required
            key, Allegra's key 9 not null, a multi-asset value before Mary); offsets
            are into ``raw``.
        NotImplementedError: a certificate 5 or 6, which the pinned fork cannot judge
            (after the walk; key 6 is the caller's, after the fork's decode).
    """
    from vibe.cardano.binary.decoder import VersionedDecoder

    shape = _BodyShape(set())

    def field(d: Decoder, k: int, key_start: int) -> None:
        if d.peek_token_type() is TokenType.NULL and not (k == 9 and rules.unit_mint):
            # No body field is nullable (Allegra's ``()`` mint aside): each field's
            # decoder reads its own type (``field`` / ``ofield`` ``From``). The fork
            # takes ``null`` as an absent optional field (keys 7, 11, 15, 16).
            d.fail(_NULL_FIELD_FAILURE.get(k, "expected a value, not null"))
        if k == 6:
            shape.update = True
        if k == 9 and rules.unit_mint:
            _decode_unit(d)
            shape.unit_mint_at = (key_start, d.offset())
        elif k == 1 and rules.coin_only:
            _check_coin_amounts(d)
        elif k == 1 and rules.ref_scripts:
            from vibe.cardano.binary.decoder import decode_list

            decode_list(d, _check_ref_script)
        elif k == 16 and rules.ref_scripts:
            _check_ref_script(d)
        elif k == 4:
            shape.cert = shape.cert or _check_certs(d)
        else:
            _skip(d)

    d = VersionedDecoder(raw, version)
    shape.keys = _sparse_keys(d, rules.body_name, rules.body_keys, rules.required, field)
    if shape.cert is not None:
        raise NotImplementedError(fork_owner_message(shape.cert))
    return shape


def _wits_shape(rules: EraTxRules, raw: bytes, version: Version) -> None:
    """The era's ``witField`` table over the witness set's map (keys and duplicates)."""
    from vibe.cardano.binary.decoder import VersionedDecoder

    unsupported = dict(rules.unsupported_plutus_wits)

    def field(d: Decoder, k: int, _key_start: int) -> None:
        if d.peek_token_type() is TokenType.NULL:
            # No witness field is nullable; the fork takes ``null`` redeemers (key 5)
            # as absent.
            d.fail("expected list len or indef" if k != 5 else "expected list len or indef or map")
        if k == 1:
            _native_scripts(d)
            return
        language = unsupported.get(k)
        if language is not None:
            for at, _item in _list_items(d):
                raise DecoderErrorDeserialiseFailure(
                    "TxWits", at, f"{language} isn't supported in the {rules.era} era"
                )
            return
        _skip(d)

    d = VersionedDecoder(raw, version)
    _sparse_keys(d, rules.wits_name, rules.wits_keys, (), field)


def _aux_shape(rules: EraTxRules, raw: bytes, version: Version) -> None:
    """The token the era's ``TxAuxData`` decoder dispatches on (``peekTokenType``)."""
    from vibe.cardano.binary.decoder import VersionedDecoder

    d = VersionedDecoder(raw, version)
    token = d.peek_token_type()
    if token not in rules.aux_forms:
        d.fail(rules.aux_fail)
    if token in _LISTS:
        # ``[metadata, scripts]``: ``RecD`` of the metadata and ``decodeStrictSeq`` of
        # the native scripts (Allegra TxAuxData.hs:186-212; Alonzo TxAuxData.hs
        # ``decodeAllegra``); the record's shape is the fork's.
        n = d.decode_list_len_or_indef()  # type: ignore[attr-defined]
        if n is None or n >= 2:
            _skip(d)
            _native_scripts(d)
    if token in _TAGS:
        _aux_plutus_guards(d)


def _aux_plutus_guards(d: Decoder) -> None:
    """``guardPlutus`` on the tag-259 map's keys: a language newer than the decoder's
    version fails at its key, even with an empty list (``D (guardPlutus lang >> decCBOR)``).
    Any other shape is left to the fork.
    """
    try:
        if d.decode_tag() != 259:  # type: ignore[attr-defined]
            return
        n = d.decode_map_len_or_indef()  # type: ignore[attr-defined]
        i = 0
        while (i < n) if n is not None else not d.decode_break_or():  # type: ignore[attr-defined]
            i += 1
            if d.peek_token_type() is not TokenType.UINT:
                return
            at = d.offset()
            k = d.decode_word()  # type: ignore[attr-defined]
            guard = AUX_PLUTUS_KEYS.get(k)
            if guard is not None and d.version < guard[1]:  # type: ignore[attr-defined]
                raise DecoderErrorDeserialiseFailure(
                    "TxAuxData",
                    at,
                    f"{guard[0]} is not supported until Version {guard[1]} major protocol version",
                )
            if d.peek_token_type() is TokenType.NULL:
                # No field of ``AlonzoTxAuxDataRaw`` is nullable; the fork takes a ``null``
                # script list (key 2) as absent.
                raise DecoderErrorDeserialiseFailure(
                    "TxAuxData",
                    d.offset(),
                    "expected map len or indef" if k == 0 else "expected list len or indef",
                )
            if k == 1:  # ``decodeStrictSeq`` of ``Timelock``
                try:
                    _native_scripts(d)
                except DecoderError as e:
                    raise DecoderErrorDeserialiseFailure("TxAuxData", d.offset(), str(e)) from e
            else:
                _skip(d)
    except DecoderErrorDeserialiseFailure as e:
        if e.label == "TxAuxData":
            raise


# ---------------------------------------------------------------------------
# The parts
# ---------------------------------------------------------------------------


def _fork_decode(cls: Any, raw: bytes, version: Version, start: int, what: str) -> Any:
    try:
        return cls.from_cbor(raw, protocol_version=int(version))
    except Exception as e:  # the fork's DeserializeException / DecodingException
        raise DecoderErrorDeserialiseFailure(what, start, str(e)) from e


def _shifted(e: DecoderError, start: int, what: str) -> DecoderError:
    if isinstance(e, DecoderErrorDeserialiseFailure):
        return DecoderErrorDeserialiseFailure(what, start + e.offset, e.message)
    return e


@dataclass(frozen=True, slots=True)
class PreConwayTxBody:
    """A memoized pre-Conway transaction body: the fork's body over the original bytes.

    Haskell: ``newtype TxBody l ShelleyEra = MkShelleyTxBody (MemoBytes (ShelleyTxBodyRaw
    l ShelleyEra))`` and the same ``MemoBytes`` newtype in every later era (Allegra,
    Mary, ``AlonzoTxBodyRaw``, ``BabbageTxBodyRaw``).

    Attributes:
        era: The era's name.
        tx_body: The fork's decoded body.
        raw: The body's original bytes (``originalBytes``).
    """

    era: str
    tx_body: TxBody
    raw: bytes

    def original_bytes(self) -> bytes:
        """``originalBytes`` (MemoBytes/Internal.hs:199-202)."""
        return self.raw

    def safe_hash(self) -> SafeHash:
        """``hashAnnotated``: Blake2b-256 of the original bytes."""
        return SafeHash(hashlib.blake2b(self.raw, digest_size=32).digest())

    def tx_id(self) -> TxId:
        """``txIdTxBody = TxId . hashAnnotated`` (Core.hs:674-675)."""
        return TxId(hashlib.blake2b(self.raw, digest_size=32).digest())


def _without(raw: bytes, cut: tuple[int, int], n_keys: int) -> bytes:
    """``raw`` with one map entry cut out and the map head reduced by one (for the fork)."""
    from vibe.cardano.binary.decoder import VersionedDecoder

    d = VersionedDecoder(raw, Version(2))
    n = d.decode_map_len_or_indef()  # type: ignore[attr-defined]
    head_end = d.offset()
    rest = raw[head_end : cut[0]] + raw[cut[1] :]
    if n is None:
        return raw[:head_end] + rest
    m = n - 1
    if m < 24:
        head = bytes([0xA0 | m])
    elif m < 256:
        head = bytes([0xB8, m])
    elif m < 65536:
        head = b"\xb9" + m.to_bytes(2, "big")
    else:
        head = b"\xba" + m.to_bytes(4, "big")
    return head + rest


def decode_era_tx_body(rules: EraTxRules, d: Decoder) -> PreConwayTxBody:
    """The era's ``DecCBOR (Annotator (TxBody TopTx era))`` at ``d``'s position.

    The era's key table first (:func:`_body_shape`), then the fork's body decoder at the
    era's version over the same bytes (for Allegra, without a null key 9, which the
    fork's body does not have).
    """
    start = d.offset()
    version = d.version  # type: ignore[attr-defined]
    _, raw = d.with_slice(_skip)  # type: ignore[attr-defined]
    try:
        shape = _body_shape(rules, raw, version)
    except DecoderError as e:
        raise _shifted(e, start, "TxBody") from e
    fork_raw = raw
    if shape.unit_mint_at is not None:
        fork_raw = _without(raw, shape.unit_mint_at, len(shape.keys))
    body = _fork_decode(TxBody, fork_raw, version, start, "TxBody")
    if shape.update:
        # The fork keeps key 6 undecoded: only its refusals elsewhere are a verdict.
        raise NotImplementedError(fork_owner_message("a protocol-parameter update (body key 6)"))
    return PreConwayTxBody(rules.era, body, raw)


def decode_era_tx_wits(rules: EraTxRules, d: Decoder) -> TxWits:
    """The era's ``DecCBOR (Annotator (TxWits era))``: its key table, then the fork's."""
    start = d.offset()
    version = d.version  # type: ignore[attr-defined]
    _, raw = d.with_slice(_skip)  # type: ignore[attr-defined]
    try:
        _wits_shape(rules, raw, version)
    except DecoderError as e:
        raise _shifted(e, start, "TxWits") from e
    return _fork_decode(TxWits, raw, version, start, "TxWits")


def decode_era_aux_data(rules: EraTxRules, d: Decoder) -> TxAuxData:
    """The era's ``DecCBOR (Annotator (TxAuxData era))``: its forms, then the fork's."""
    start = d.offset()
    version = d.version  # type: ignore[attr-defined]
    _, raw = d.with_slice(_skip)  # type: ignore[attr-defined]
    try:
        _aux_shape(rules, raw, version)
    except DecoderError as e:
        raise _shifted(e, start, "TxAuxData") from e
    return _fork_decode(TxAuxData, raw, version, start, "TxAuxData")


def era_tx_part_decoders(rules: EraTxRules) -> Any:
    """The era's :class:`~vibe.cardano.ledger.eras.shelley.block_body.TxPartDecoders`.

    Haskell decodes each element of a block body's segments with the era's own part
    decoders (Shelley/BlockBody/Internal.hs:254-262, Alonzo/BlockBody/Internal.hs:212-224).
    """
    from vibe.cardano.ledger.eras.shelley.block_body import TxPartDecoders

    return TxPartDecoders(
        lambda d: decode_era_tx_body(rules, d),
        lambda d: decode_era_tx_wits(rules, d),
        lambda d: decode_era_aux_data(rules, d),
    )


def _original(value: object, what: str) -> bytes:
    raw = original_cbor(value)
    if raw is None:
        raise ValueError(f"a decoded {what} keeps its original bytes; this one has none")
    return raw


# ---------------------------------------------------------------------------
# ShelleyTx (Shelley, Allegra, Mary)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ShelleyTx:
    """A Shelley, Allegra or Mary transaction.

    Haskell: ``data ShelleyTx l era = ShelleyTx {stBody, stWits, stAuxData}`` under
    ``MkShelleyTx`` / ``MkAllegraTx`` / ``MkMaryTx``.

    Attributes:
        era: The era's name.
        body: ``stBody``.
        wits: ``stWits`` (the fork's, memoized).
        aux_data: ``stAuxData`` (the fork's, memoized), or ``None``.
    """

    era: str
    body: PreConwayTxBody
    wits: TxWits
    aux_data: TxAuxData | None

    def tx_id(self) -> TxId:
        """``txIdTx tx = txIdTxBody (tx ^. bodyTxL)`` (Core.hs:671-672)."""
        return self.body.tx_id()

    def _aux_bytes(self) -> bytes:
        return _NULL if self.aux_data is None else _original(self.aux_data, "TxAuxData")

    def to_cbor(self) -> bytes:
        """``Rec ShelleyTx !> To stBody !> To stWits !> E (encodeNullStrictMaybe encCBOR)
        stAuxData`` (``T``:294-303): the parts' original bytes under a 3-item head.
        """
        return (
            _LIST_LEN_3
            + self.body.original_bytes()
            + _original(self.wits, "TxWits")
            + self._aux_bytes()
        )

    def size(self) -> int:
        """``sizeShelleyTxF``: the length of :meth:`to_cbor` (``T``:165-176)."""
        return len(self.to_cbor())

    def aux_data_hash(self) -> TxAuxDataHash | None:
        """``hashTxAuxData`` over the auxiliary data's original bytes (Core.hs:506-507)."""
        if self.aux_data is None:
            return None
        raw = _original(self.aux_data, "TxAuxData")
        return TxAuxDataHash(hashlib.blake2b(raw, digest_size=32).digest())

    def enc_cbor(self, e: object) -> None:
        """``EncCBOR``: :meth:`to_cbor` as pre-encoded bytes."""
        e.encode_pre_encoded(self.to_cbor())  # type: ignore[attr-defined]


def _decode_null_or(d: Decoder, dec: Callable[[Decoder], Any]) -> Any:
    """``decodeNullStrictMaybe``: ``null`` is ``SNothing``, anything else the value."""
    if d.peek_token_type() is TokenType.NULL:
        d.decode_null()
        return None
    return dec(d)


def decode_shelley_tx(rules: EraTxRules, d: Decoder) -> ShelleyTx:
    """``RecD ShelleyTx``: exactly three items, the parts decoded by the era's decoders.

    Runs at ``d``'s version: the era's ``eraProtVerLow`` on the wire and on disk (the
    hard-fork codecs' ``eraDecoder``); Alonzo's 4228 golden decodes at ``eraProtVerHigh``.

    Raises:
        DecoderError: Haskell's refusals (``decodeRecordNamed``'s size check, a part's).
        NotImplementedError: a form the pinned fork cannot judge (see the module).
    """
    from vibe.cardano.binary.decoder import decode_rec_d

    def fields(d: Decoder) -> ShelleyTx:
        body = decode_era_tx_body(rules, d)
        wits = decode_era_tx_wits(rules, d)
        aux = _decode_null_or(d, lambda d: decode_era_aux_data(rules, d))
        return ShelleyTx(rules.era, body, wits, aux)

    return decode_rec_d(d, 3, fields)


SHELLEY = EraTxRules(
    era="Shelley",
    version=Version(2),
    body_name="TxBody",
    body_keys=frozenset(range(8)),
    required=((0, "inputs"), (1, "outputs"), (2, "fee"), (3, "ttl")),
    wits_name="ShelleyTxWitsRaw",
    wits_keys=frozenset({0, 1, 2}),
    coin_only=True,
)
"""``ShelleyTxBodyRaw``'s ``boxBody`` 0-7 with the ttl required (``SB``:136-146, 194-203);
``ShelleyTxWitsRaw`` 0-2; ``ShelleyTxAuxData`` is ``Metadata``, a map only."""


def decode_shelley_era_tx(d: Decoder) -> ShelleyTx:
    """``DecCBOR (Annotator (Tx TopTx ShelleyEra))`` (``T``:199-200)."""
    return decode_shelley_tx(SHELLEY, d)
