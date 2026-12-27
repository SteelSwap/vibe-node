"""The script integrity hash: ``Cardano.Ledger.Alonzo.Tx.{ScriptIntegrity,hashScriptIntegrity}``.

Ports cardano-ledger-alonzo at the cardano-node 11.2.4 pins (cardano-ledger
8af7a3a9), ``vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Tx.hs``
(written ``Tx.hs`` below) and the parts of
``vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/TxWits.hs``
(``TxWits.hs``) it reads. Alonzo, Babbage and Conway share it: their UTXOW rules
call ``mkScriptIntegrity`` and compare ``hashScriptIntegrity`` of it with the
body's ``script_data_hash`` (key 11; ``ppViewHashesMatch``,
eras/babbage/impl/src/Cardano/Ledger/Babbage/Rules/Utxow.hs:402).

The preimage is three byte strings, concatenated (``SafeToHash (ScriptIntegrity
era)``, Tx.hs:444-448)::

    originalBytes redeemers <> (if null datums then mempty else originalBytes datums)
                            <> serialize' (eraProtVerLow @era) (encodeLangViews langViews)

* The redeemers and the datums are ``MemoBytes`` (``Redeemers``, TxWits.hs:183-189;
  ``TxDats``, TxWits.hs:369-379): their ``originalBytes`` are the exact bytes the
  witness set held at keys 5 and 4, never a re-encoding. A transaction that
  writes them with widened heads, indefinite lengths, unsorted or repeated
  entries, or the list form of the redeemers is hashed over those bytes.
* A witness set without key 5 has ``emptyRedeemers = Redeemers mempty``
  (TxWits.hs:234-235), built by ``mkMemoizedEra``: its bytes are the era's
  encoding of the empty ``RedeemersRaw`` (TxWits.hs:162-174), the empty list
  ``0x80`` below version 9 (Alonzo, Babbage) and the empty map ``0xa0`` from 9
  (Conway). :func:`empty_redeemers_bytes`.
* ``null datums`` is the decoded map being empty, not the bytes being absent: an
  empty datum list (accepted below version 9) is omitted too.
* The language views are module 5.8's ``get_language_view`` and
  ``encode_lang_views`` (``Alonzo/PParams.hs:554-585``,
  :mod:`vibe.cardano.ledger.core.plutus.cost_models`).

The redeemer and datum decoders themselves (their version 9 non-empty gates,
the list and map forms, the version 12 duplicate gates) are the pycardano
fork's (``witness.py`` ``_decode_redeemers``, ``_memoized_datums``). This module
takes the two byte spans out of a witness set's bytes with the vibe decoder
(:func:`witness_script_data`, framing each value as a well-formed item, so a
chunked-bignum ``Data`` is sliced as Haskell's typed decoders slice it) and
hashes them.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from vibe.cardano.binary.decoder import allow_tag, decode_full
from vibe.cardano.binary.decoding import Decoder, TokenType, Version
from vibe.cardano.binary.encoder import Encoder, serialize_encoding
from vibe.cardano.binary.memo_bytes import hash_annotated
from vibe.cardano.core_types import ScriptIntegrityHash
from vibe.cardano.ledger.core.plutus.cost_models import (
    CostModels,
    LangDepView,
    encode_lang_views,
    get_language_view,
)
from vibe.cardano.ledger.core.plutus.language import Language

__all__ = [
    "ScriptIntegrity",
    "WitnessScriptData",
    "empty_redeemers_bytes",
    "hash_script_integrity",
    "mk_script_integrity",
    "tx_witness_set_bytes",
    "witness_script_data",
]

_V9 = Version(9)
_V12 = Version(12)
_SET_TAG = 258
_DATS_KEY = 4
_RDMRS_KEY = 5


def empty_redeemers_bytes(era_version: Version) -> bytes:
    """The original bytes of ``emptyRedeemers`` in an era whose ``eraProtVerLow`` is ``era_version``.

    Haskell: ``emptyRedeemers = Redeemers mempty`` (TxWits.hs:234-235), whose
    ``pattern Redeemers`` builds ``mkMemoizedEra @era (RedeemersRaw mempty)``
    (TxWits.hs:208-216), and ``EncCBOR (RedeemersRaw era)`` (TxWits.hs:162-174):
    from version 9 ``encCBOR`` of the empty ``Map`` (``encodeMap``, the variable
    rule: ``0xa0``), before it ``encodeFoldableEncoder`` of the empty list
    (``0x80``).
    """

    def encoding(e: Encoder) -> None:
        if e.version >= _V9:
            e.encode_map_len(0)
        else:
            e.encode_list_len(0)

    return serialize_encoding(era_version, encoding)


def _skip_entries(d: Decoder, n: int | None, per_entry: int) -> int:
    """Skip a collection's entries (``per_entry`` items each) after its head; count them.

    The entries are skipped as well-formed items (:meth:`CborReader.skip_well_formed`),
    not with ``decodeTerm``'s rules: Haskell's ``null`` (Tx.hs:466-476) is of the
    maps the typed ``TxDats`` and ``Redeemers`` decoders built, and those read their
    ``Data`` with plutus-core's ``decodeData``, which takes a bignum (tag 2 or 3)
    over an indefinite chunked byte string (what ``encodeInteger`` writes above 64
    bytes) where ``decodeTerm`` refuses it.
    """
    count = 0
    if n is None:
        while not d.decode_break_or():
            for _ in range(per_entry):
                d.skip_well_formed()  # type: ignore[attr-defined]
            count += 1
        return count
    for _ in range(n * per_entry):
        d.skip_well_formed()  # type: ignore[attr-defined]
    return n


def _collection_size(version: Version, label: str, raw: bytes) -> int:
    """How many entries a well-formed redeemer or datum collection holds (repeats counted).

    Only zero matters (``null``): the decoders refuse an empty collection from
    version 9, so an empty one can only come from an Alonzo or Babbage witness
    set, whose decoders read a plain list (``decodeList``, TxWits.hs:357,
    579-582). The set tag is skipped when present; a map counts its pairs.
    """

    def count(d: Decoder) -> int:
        allow_tag(d, _SET_TAG)
        tt = d.peek_token_type()
        if tt in (TokenType.MAP_LEN, TokenType.MAP_LEN64, TokenType.MAP_LEN_INDEF):
            return _skip_entries(d, d.decode_map_len_or_indef(), 2)
        return _skip_entries(d, d.decode_list_len_or_indef(), 1)

    return decode_full(version, label, count, raw)


@dataclass(frozen=True, slots=True)
class ScriptIntegrity:
    """Haskell: ``data ScriptIntegrity era = ScriptIntegrity !(Redeemers era) !(TxDats era)
    !(Set LangDepView)`` (Tx.hs:430-436).

    ``Redeemers`` and ``TxDats`` are held as their original bytes, which is all
    ``hashScriptIntegrity`` reads of them.

    Attributes:
        redeemers: ``originalBytes`` of the ``Redeemers`` (key 5, or
            :func:`empty_redeemers_bytes` of the era when the key is absent).
        datums: ``originalBytes`` of the ``TxDats`` when their map is non-empty;
            ``None`` when it is empty or key 4 is absent (``dBytes = mempty``).
        lang_views: ``Set.map (getLanguageView pp) langs``.
    """

    redeemers: bytes
    datums: bytes | None
    lang_views: frozenset[LangDepView]

    @property
    def original_bytes(self) -> bytes:
        """``SafeToHash (ScriptIntegrity era)`` (Tx.hs:444-448).

        ``ScriptIntegrity`` is never sent; every node rebuilds the bytes. The
        language views are ``serialize' (eraProtVerLow @era) (encodeLangViews l)``:
        a definite map of pre-encoded entries, the same at every version.
        """
        return self.redeemers + (self.datums or b"") + encode_lang_views(self.lang_views)


def _script_integrity(
    redeemers_bytes: bytes | None,
    datums_bytes: bytes | None,
    lang_views: Iterable[LangDepView],
    era_version: Version,
) -> ScriptIntegrity:
    redeemers = empty_redeemers_bytes(era_version) if redeemers_bytes is None else redeemers_bytes
    datums = datums_bytes
    if datums is not None and _collection_size(era_version, "TxDats", datums) == 0:
        datums = None  # ``null (d ^. unTxDatsL)``: an empty datum map hashes as nothing
    return ScriptIntegrity(redeemers, datums, frozenset(lang_views))


def hash_script_integrity(
    redeemers_bytes: bytes | None,
    datums_bytes: bytes | None,
    lang_views: Iterable[LangDepView],
    *,
    era_version: Version,
) -> ScriptIntegrityHash:
    """Blake2b-256 of the redeemer bytes, the datum bytes and the encoded language views.

    Haskell: ``hashScriptIntegrity = hashAnnotated`` (Tx.hs:454-455) of
    ``ScriptIntegrity txRedeemers txDats langViews`` (Tx.hs:471).

    Args:
        redeemers_bytes: the original bytes at witness key 5; ``None`` when the
            key is absent (``emptyRedeemers``).
        datums_bytes: the original bytes at witness key 4; ``None`` when absent.
        lang_views: the transaction's language views (``get_language_view``).
        era_version: the era's ``eraProtVerLow`` (Alonzo 5, Babbage 7,
            Conway 9; ``ERA_PROT_VER_LOW``), the version the witness set was
            decoded and its empty redeemers built at.
    """
    si = _script_integrity(redeemers_bytes, datums_bytes, lang_views, era_version)
    return ScriptIntegrityHash(bytes(hash_annotated(si)))


def mk_script_integrity(
    pv_major: int,
    cost_models: CostModels,
    langs: Iterable[Language],
    redeemers_bytes: bytes | None,
    datums_bytes: bytes | None,
    *,
    era_version: Version,
) -> ScriptIntegrity | None:
    """The transaction's ``ScriptIntegrity``, or ``None`` when it has nothing to bind.

    Haskell: ``mkScriptIntegrity pp tx langs`` (Tx.hs:457-476): ``SNothing``
    when the redeemer map, the language views and the datum map are all
    empty; otherwise ``SJust (ScriptIntegrity txRedeemers txDats langViews)``
    with ``langViews = Set.map (getLanguageView pp) langs``. ``pv_major`` and
    ``cost_models`` are the two ``PParams`` fields ``getLanguageView`` reads.
    ``langs`` is ``plutusLanguagesUsedStAnnTx`` (UTXOW's, module 4.8).
    """
    views = frozenset(get_language_view(pv_major, cost_models, lang) for lang in langs)
    si = _script_integrity(redeemers_bytes, datums_bytes, views, era_version)
    redeemers_null = (
        redeemers_bytes is None or _collection_size(era_version, "Redeemers", si.redeemers) == 0
    )
    if redeemers_null and not views and si.datums is None:
        return None
    return si


# --- the two byte spans of a witness set ----------------------------------------------


@dataclass(frozen=True, slots=True)
class WitnessScriptData:
    """The original bytes at keys 5 (redeemers) and 4 (datums) of a witness set.

    Attributes:
        redeemers: key 5's bytes, ``None`` when the key is absent.
        datums: key 4's bytes, ``None`` when the key is absent.
    """

    redeemers: bytes | None
    datums: bytes | None


def witness_script_data(wits_bytes: bytes, era_version: Version) -> WitnessScriptData:
    """Take the redeemer and datum byte spans out of a witness set's bytes.

    Walks the witness-set map with the vibe decoder and slices the values of
    keys 4 and 5 (``withSlice``, as the ``Annotator`` decoders of ``TxDats`` and
    ``Redeemers`` keep them, TxWits.hs:376-379, 186-189). Every other value is
    skipped, not decoded: the field decoders, and the verdict on the witness
    set, are the pycardano fork's.

    Values are stepped over as well-formed items
    (:meth:`~vibe.cardano.binary.reader.CborReader.skip_well_formed`), not with
    ``decodeTerm``'s rules (``skip_term``): Haskell reads them with typed
    decoders whose ``Data`` is plutus-core's ``decodeData``, which accepts a
    bignum over an indefinite chunked byte string (``encodeInteger`` above 64
    bytes; preview block ``89340fd7…``) where ``decodeTerm`` refuses it.

    The map's keys follow ``DecCBOR (Annotator (AlonzoTxWitsRaw era))``
    (TxWits.hs:620-721): a repeated key fails (``duplicateKey``, both the
    ``SparseKeyed`` coder and ``decodeSparseKeyed``), and so does a key outside
    0-7 (``invalidField``), or outside 0-8 from version 12.

    Raises:
        DecoderError: the bytes are not a well-formed witness-set map, or a key
            repeats or is unknown.
    """

    def walk(d: Decoder) -> WitnessScriptData:
        top = Version(8) if d.version >= _V12 else Version(7)
        n = d.decode_map_len_or_indef()
        seen: set[int] = set()
        spans: dict[int, bytes] = {}
        i = 0
        while (i < n) if n is not None else not d.decode_break_or():
            key = d.decode_word()
            if key in seen:
                d.fail(f"Duplicate key encountered {key} in TxWits")
            if key > top:
                d.fail(f"Unknown field in TxWits {key}")
            seen.add(key)
            if key in (_DATS_KEY, _RDMRS_KEY):
                spans[key] = d.with_slice(lambda d: d.skip_well_formed())[1]  # type: ignore[attr-defined]
            else:
                d.skip_well_formed()  # type: ignore[attr-defined]
            i += 1
        return WitnessScriptData(redeemers=spans.get(_RDMRS_KEY), datums=spans.get(_DATS_KEY))

    return decode_full(era_version, "TxWits", walk, wits_bytes)


def tx_witness_set_bytes(tx_bytes: bytes, era_version: Version) -> bytes:
    """The original bytes of a transaction's witness set (its second element).

    Haskell: ``AlonzoTx`` is ``[body, wits, isValid, auxData]`` (Alonzo/Tx.hs:587,
    ``DecCBOR (Annotator (AlonzoTx l era))``); only the span is taken here, the
    items stepped over as well-formed items (see :func:`witness_script_data`).
    """

    def walk(d: Decoder) -> bytes:
        n = d.decode_list_len_or_indef()
        if n is not None and n < 2:
            d.fail(f"a transaction has {n} elements")
        d.skip_well_formed()  # type: ignore[attr-defined]
        wits = d.with_slice(lambda d: d.skip_well_formed())[1]  # type: ignore[attr-defined]
        if n is None:
            while not d.decode_break_or():
                d.skip_well_formed()  # type: ignore[attr-defined]
        else:
            for _ in range(n - 2):
                d.skip_well_formed()  # type: ignore[attr-defined]
        return wits

    return decode_full(era_version, "Tx", walk, tx_bytes)
