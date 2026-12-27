"""Dijkstra mempool transactions, decode-only: a ``GenTx`` under era index 7 (m7.1.13b).

``CardanoNodeToNodeVersion2`` and ``CardanoNodeToClientVersion19`` enable Dijkstra,
so a peer or a local client may send a transaction under the Dijkstra ``NS`` index
while the ledger is Conway. Haskell decodes it with Dijkstra's decoder at
``eraProtVerLow @DijkstraEra`` = 12, and ``matchTx`` (InjectTxs.hs:216-246) then
writes it back with Dijkstra's ``toCBOR`` and decodes that with Conway's
``fromCBOR``: it reaches the Conway ledger exactly when both decodes succeed, and is
``HardForkApplyTxErrWrongEra`` when the second fails.

So the Dijkstra decode here is:

1. the envelope, read as Haskell reads it at version 12 (``decodeDijkstraTopTx``):
   ``[body, wits, aux / null]``, or the legacy four items whose flag must be
   ``true``;
2. Conway's decode (m7.1.11's ``decode_conway_tx`` at version 9) of the
   re-encoding ``[body, wits, aux / null]``, which is ``matchTx``'s ``de``. A refusal
   there is a decode failure here, also where Dijkstra itself would accept
   (Dijkstra-only content: body keys 23-27, guards, PlutusV4, indefinite strings,
   pool BLS keys, ...). The only difference is the error class (a decode failure
   rather than Haskell's ``WrongEra`` from the mempool), never a verdict: Haskell
   rejects such a transaction from a Conway ledger too. Held off; the full Dijkstra
   decoder is the upgrade track's (VNODE-598);
3. the refusals Dijkstra adds to Conway's decoder, checked over the original bytes
   of parts Conway accepted (the table in ``docs/specs/gaps/serialization.md``,
   "A Dijkstra GenTx is refused where Conway's decoder accepts"):

   ===  ==========================================================  =====================
   D1   four items with flag ``false``                                 Dijkstra Tx.hs:152-175
   D2   redeemers (witness key 5) as an array                          Alonzo TxWits.hs:566-576
   D3   duplicate vkey witnesses (key 0)                               Alonzo TxWits.hs:630-640
   D4   duplicate bootstrap witnesses (key 2, by ``bootstrapWitKeyHash``)  Bootstrap.hs:115-116
   D5   duplicate native scripts (key 1), annotator                    Alonzo TxWits.hs:700-702
   D6   duplicate datums (key 4), annotator                            Alonzo TxWits.hs:343-362
   D7   a bootstrap chain code that is not 32 bytes                    Bootstrap.hs:79-85
   D8   certificate tags 0 and 1                                       Dijkstra TxCert.hs:239-241
   D9   a ``[coin, {}]`` value (empty multi-asset) in an output        Mary Value.hs:331-348
   D10  a rational component that is not a ``Word64``                 BaseTypes.hs:417-428
   ===  ==========================================================  =====================

   Checked in Haskell's order: the body's and the witness set's sequential failures
   in byte order, then D1, then the annotator's (D5, D6, after the whole decode).

What Haskell writes back is ``toCBORForMempoolSubmission`` (Dijkstra Tx.hs:500-514):
``Rec DijkstraTx !> To body !> To wits !> OmitC flag !> E encodeNullStrictMaybe aux``,
always three items over the parts' original bytes (:meth:`DijkstraTx.to_cbor`).

Haskell counterparts (11.2.4 pins): vendor/cardano-ledger/eras/dijkstra/impl/src/
Cardano/Ledger/Dijkstra/Tx.hs, .../Dijkstra/TxCert.hs; vendor/cardano-ledger/eras/
alonzo/impl/src/Cardano/Ledger/Alonzo/TxWits.hs; vendor/cardano-ledger/eras/mary/impl/
src/Cardano/Ledger/Mary/Value.hs; vendor/cardano-ledger/libs/cardano-ledger-core/src/
Cardano/Ledger/{BaseTypes,Keys/Bootstrap,Keys/WitVKey,State/StakePool}.hs;
vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/
{Decoder,DecCBOR,Annotated}.hs.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Hashable
from dataclasses import dataclass
from typing import NoReturn

from vibe.cardano.binary.decoder import VersionedDecoder, allow_tag, decode_full, match_size
from vibe.cardano.binary.decoding import (
    ERA_PROT_VER_LOW,
    Decoder,
    DecoderErrorCustom,
    DecoderErrorDeserialiseFailure,
    TokenType,
)
from vibe.cardano.core_types import TxId
from vibe.cardano.ledger.eras.conway.tx import ConwayTx, decode_conway_tx

__all__ = ["DijkstraTx", "decode_dijkstra_tx"]

DIJKSTRA_PROT_VER_LOW = ERA_PROT_VER_LOW["Dijkstra"]
CONWAY_PROT_VER_LOW = ERA_PROT_VER_LOW["Conway"]

_LIST_LEN_3 = b"\x83"
_NULL = b"\xf6"
_SET_TAG = 258

FLAG_FALSE = "Value `false` not allowed for `isPhase2Valid`"
LIST_REDEEMERS = "List encoding of redeemers not supported starting with PV 12"
NO_DEPOSIT_CERT = "Certificates without deposits are no longer supported"
EMPTY_ASSETS = "Empty Assets are not allowed"
CHAIN_CODE = "ChainCode is expected to be 32 bytes in size"
EXPECTED_WORD = "expected word"
ANNOTATOR_DUPLICATES = "Duplicates found, expected no duplicates"

_MAPS = (TokenType.MAP_LEN, TokenType.MAP_LEN64, TokenType.MAP_LEN_INDEF)
_LISTS = (TokenType.LIST_LEN, TokenType.LIST_LEN64, TokenType.LIST_LEN_INDEF)
_WORDS = (TokenType.UINT, TokenType.UINT64)
# ``PParamsUpdate`` keys holding one ``BoundedRatio`` (a0, rho, tau,
# minFeeRefScriptCostPerByte), and those holding a record of them (prices: 2,
# pool voting thresholds: 5, DRep voting thresholds: 10).
_PPU_RATIO = frozenset({9, 10, 11, 33})
_PPU_RATIO_RECORD = frozenset({19, 25, 26})


@dataclass(frozen=True, slots=True)
class DijkstraTx:
    """A top-level Dijkstra transaction as the mempool receives it.

    Haskell: ``DijkstraTx {dtBody, dtWits, dtIsPhase2Valid, dtAuxData}`` (Dijkstra
    Tx.hs), always ``Phase2Valid`` from the mempool decoder. Decode-only: the parts
    are kept as their original bytes (each is memoized in Haskell) together with
    ``conway``, the Conway transaction ``matchTx`` decodes from :meth:`to_cbor`.

    Attributes:
        body: The body's original bytes.
        wits: The witness set's original bytes.
        aux: The auxiliary data's original bytes, or ``None``.
        conway: Conway's decode of :meth:`to_cbor` (version 9).
    """

    body: bytes
    wits: bytes
    aux: bytes | None
    conway: ConwayTx

    def tx_id(self) -> TxId:
        """``txIdTx``: Blake2b-256 of the body's original bytes (Core.hs:671-672)."""
        return TxId(hashlib.blake2b(self.body, digest_size=32).digest())

    def to_cbor(self) -> bytes:
        """``toCBORForMempoolSubmission`` (Dijkstra Tx.hs:500-514): three items, the
        flag omitted (``OmitC``), each part as its original bytes.
        """
        return _LIST_LEN_3 + self.body + self.wits + (_NULL if self.aux is None else self.aux)


class _Envelope:
    """The parts ``decodeDijkstraTopTx`` reads, as original-byte slices."""

    __slots__ = ("aux", "body", "body_at", "wits")

    def __init__(self) -> None:
        self.body = self.wits = b""
        self.aux: bytes | None = None
        self.body_at = 0

    def fields(self, d: VersionedDecoder) -> int:
        """The record's fields; its length is 4 when the flag is supplied, else 3."""
        self.body_at = d.offset()
        self.body = _slice(d)
        self.wits = _slice(d)
        supplied = False
        if d.peek_token_type() is TokenType.BOOL:
            if not d.decode_bool():
                raise _FlagFalse(d.offset())
            supplied = True
        if d.peek_token_type() is TokenType.NULL:
            d.decode_null()
        else:
            self.aux = _slice(d)
        return 4 if supplied else 3


def _slice(d: VersionedDecoder) -> bytes:
    return d.with_slice(lambda d: d.skip_well_formed())[1]


class _FlagFalse(Exception):
    """D1, raised inside the envelope and reported after the parts' checks."""

    def __init__(self, offset: int) -> None:
        self.offset = offset


def decode_dijkstra_tx(d: Decoder) -> DijkstraTx:
    """Decode a Dijkstra mempool transaction at ``d`` (version 12).

    Haskell: ``DecCBOR (Annotator (DijkstraTx l era))`` at ``STopTx`` =
    ``decodeDijkstraTopTx`` (Dijkstra Tx.hs:152-175) followed by ``runAnnotator``.

    Raises:
        DecoderErrorDeserialiseFailure: Haskell's Dijkstra decoder refuses (offset and
            text as Haskell's for D1-D4 and D7-D10), or Conway's decoder refuses the
            re-encoding (the residual: Conway's text, at the transaction's start or
            the mapped offset).
        DecoderErrorSizeMismatch, DecoderErrorCustom: the envelope's record length,
            and the annotator's duplicates (D5, D6).
    """
    vd: VersionedDecoder = d  # type: ignore[assignment]
    start = vd.offset()
    env = _Envelope()
    flag_false: int | None = None
    try:
        _record_named(vd, "DijkstraTx", env.fields)
    except _FlagFalse as e:
        flag_false = e.offset
    body, wits, aux, body_at = env.body, env.wits, env.aux, env.body_at

    conway = _conway(body, wits, aux, start, body_at)
    _check_body(_Walk(body, body_at))
    duplicates = _check_wits(_Walk(wits, body_at + len(body)))
    if flag_false is not None:
        raise DecoderErrorDeserialiseFailure("", flag_false, FLAG_FALSE)
    if duplicates:
        raise DecoderErrorCustom("Annotator", ANNOTATOR_DUPLICATES)
    return DijkstraTx(body, wits, aux, conway)


def _record_named(
    d: VersionedDecoder, name: str, fields: Callable[[VersionedDecoder], int]
) -> None:
    """``decodeRecordNamed name fst`` (Decoder.hs:644-658) around ``fields``."""
    n = d.decode_list_len_or_indef()
    size = fields(d)
    if n is not None:
        match_size(f"Record {name}", n, size)
    elif not d.decode_break_or():
        raise DecoderErrorCustom(name, "Excess terms in array")


def _conway(body: bytes, wits: bytes, aux: bytes | None, start: int, body_at: int) -> ConwayTx:
    """``matchTx``'s ``de``: Conway's ``fromCBOR`` of Dijkstra's ``toCBOR``, all bytes."""
    ser = _LIST_LEN_3 + body + wits + (_NULL if aux is None else aux)
    try:
        return decode_full(CONWAY_PROT_VER_LOW, "Tx", decode_conway_tx, ser)
    except DecoderErrorDeserialiseFailure as e:
        # Offsets inside the body and the witness set map back to the original
        # bytes; anything else is reported at the transaction (the fork's own
        # convention, decode_conway_tx).
        off = e.offset
        at = body_at + off - 1 if 1 <= off <= len(body) + len(wits) else start
        raise DecoderErrorDeserialiseFailure("", at, e.message) from e


# ---------------------------------------------------------------------------
# The walk over parts Conway accepted
# ---------------------------------------------------------------------------


class _Walk(VersionedDecoder):
    """A version-12 reader over one part, failing at the part's offset in the input."""

    __slots__ = ("_base",)

    def __init__(self, data: bytes, base: int) -> None:
        super().__init__(data, DIJKSTRA_PROT_VER_LOW)
        self._base = base

    def refuse(self, message: str) -> NoReturn:
        """``fail message`` here: cborg reports the bytes consumed so far."""
        raise DecoderErrorDeserialiseFailure("", self._base + self.offset(), message)


def _more(w: _Walk, n: int | None, i: int) -> bool:
    """Whether element ``i`` follows in a list or map of length ``n`` (``None``: indefinite)."""
    return i < n if n is not None else not w.decode_break_or()


def _skip_rest(w: _Walk, n: int | None, i: int) -> None:
    while _more(w, n, i):
        w.skip_well_formed()
        i += 1


def _list(w: _Walk) -> int | None:
    return w.decode_list_len_or_indef()


def _map(w: _Walk) -> int | None:
    return w.decode_map_len_or_indef()


def _check_body(w: _Walk) -> None:
    """D8, D9 and D10 in a body Conway accepted, in byte order.

    Haskell: the Dijkstra body's ``decodeSparseKeyed`` (Dijkstra TxBody.hs) decoding
    each field with the version-12 decoders.
    """
    n, i = _map(w), 0
    while _more(w, n, i):
        key = w.decode_word()
        if key == 1:  # outputs
            m, j = _list(w), 0
            while _more(w, m, j):
                _check_tx_out(w)
                j += 1
        elif key == 16:  # collateral return
            _check_tx_out(w)
        elif key == 4:  # certificates
            _set_items(w, _check_cert)
        elif key == 20:  # proposal procedures
            _set_items(w, _check_proposal)
        else:
            w.skip_well_formed()
        i += 1


def _set_items(w: _Walk, check: Callable[[_Walk], None]) -> None:
    allow_tag(w, _SET_TAG)
    n, i = _list(w), 0
    while _more(w, n, i):
        check(w)
        i += 1


def _check_tx_out(w: _Walk) -> None:
    """The value of a legacy (array) or post-Alonzo (map) ``BabbageTxOut``."""
    if w.peek_token_type() in _MAPS:
        n, i = _map(w), 0
        while _more(w, n, i):
            if w.decode_word() == 1:
                _check_value(w)
            else:
                w.skip_well_formed()
            i += 1
        return
    n, i = _list(w), 0
    while _more(w, n, i):
        if i == 1:
            _check_value(w)
        else:
            w.skip_well_formed()
        i += 1


def _check_value(w: _Walk) -> None:
    """D9: ``decodeDijkstra`` refuses an empty outer multi-asset map (Mary Value.hs:344-348)."""
    if w.peek_token_type() not in _LISTS:
        w.skip_well_formed()  # a coin
        return
    n = _list(w)
    w.skip_well_formed()  # the coin
    m, j = _map(w), 0
    while _more(w, m, j):
        w.skip_well_formed()
        w.skip_well_formed()
        j += 1
    if j == 0:
        w.refuse(EMPTY_ASSETS)
    _skip_rest(w, n, 2)


def _check_cert(w: _Walk) -> None:
    """D8 (Dijkstra TxCert.hs:239-241) and D10 on a pool registration's margin.

    The pool's parameters (``decodeStakePoolParamsFlat``, StakePool.hs:731-757): the
    operator, the VRF key hash, (from 12 an optional BLS key, which Conway refuses,
    so absent here), the pledge, the cost, then the margin.
    """
    n = _list(w)
    tag = w.decode_word()
    if tag in (0, 1):
        w.refuse(NO_DEPOSIT_CERT)
    i = 1
    if tag == 3:
        for _ in range(4):
            w.skip_well_formed()
        _check_ratio(w)
        i = 6
    _skip_rest(w, n, i)


def _check_proposal(w: _Walk) -> None:
    """``ProposalProcedure``: ``[deposit, return account, gov action, anchor]``."""
    n = _list(w)
    w.skip_well_formed()
    w.skip_well_formed()
    _check_gov_action(w)
    _skip_rest(w, n, 3)


def _check_gov_action(w: _Walk) -> None:
    """D10 in ``ParameterChange`` (0) and ``UpdateCommittee``'s threshold (4)."""
    n = _list(w)
    tag = w.decode_word()
    i = 1
    if tag == 0:  # [0, purpose / null, PParamsUpdate, policy / null]
        w.skip_well_formed()
        _check_ppu(w)
        i = 3
    elif tag == 4:  # [4, purpose / null, removed, added, threshold]
        for _ in range(3):
            w.skip_well_formed()
        _check_ratio(w)
        i = 5
    _skip_rest(w, n, i)


def _check_ppu(w: _Walk) -> None:
    n, i = _map(w), 0
    while _more(w, n, i):
        key = w.decode_word()
        if key in _PPU_RATIO:
            _check_ratio(w)
        elif key in _PPU_RATIO_RECORD:
            m, j = _list(w), 0
            while _more(w, m, j):
                _check_ratio(w)
                j += 1
        else:
            w.skip_well_formed()
        i += 1


def _check_ratio(w: _Walk) -> None:
    """D10: ``decodeIntegralRational @Word64`` (DecCBOR.hs:271-280): each component
    through ``decCBOR @Word64``, which refuses a negative or a bignum where Conway's
    ``decodeRationalWithTag`` reads an ``Integer`` (BaseTypes.hs:417-428).
    """
    w.decode_tag()  # 30
    n, i = _list(w), 0
    while _more(w, n, i):
        if w.peek_token_type() not in _WORDS:
            w.refuse(EXPECTED_WORD)
        w.skip_well_formed()
        i += 1


def _check_wits(w: _Walk) -> bool:
    """D2, D3, D4 and D7 in byte order; returns whether D5 or D6 (the annotator's) hold.

    Haskell: ``DecCBOR (Annotator (AlonzoTxWitsRaw era))`` at version 12
    (Alonzo TxWits.hs:620-666).
    """
    duplicates = False
    n, i = _map(w), 0
    while _more(w, n, i):
        key = w.decode_word()
        if key == 0:
            _check_no_duplicates(w, _vkey_witness)
        elif key == 2:
            _check_no_duplicates(w, _bootstrap_witness)
        elif key == 5:
            _check_redeemers(w)
        elif key in (1, 4):
            duplicates |= _has_duplicate_items(w)
        else:
            w.skip_well_formed()
        i += 1
    return duplicates


def _check_redeemers(w: _Walk) -> None:
    """D2: from version 12 only the map form (``DecCBOR (Annotator (RedeemersRaw era))``,
    Alonzo TxWits.hs:566-576: ``TypeMapLen`` or ``TypeMapLenIndef``, else ``fail``).
    """
    if w.peek_token_type() not in (TokenType.MAP_LEN, TokenType.MAP_LEN_INDEF):
        w.refuse(LIST_REDEEMERS)
    w.skip_well_formed()


def _check_no_duplicates(w: _Walk, element: Callable[[_Walk], Hashable]) -> None:
    """``decodeNonEmptySetLikeEnforceNoDuplicates Set.insert`` (Decoder.hs:1033-1097):
    the count against the set's size, after the last element.
    """
    allow_tag(w, _SET_TAG)
    n, count = _list(w), 0
    seen: set[Hashable] = set()
    while _more(w, n, count):
        seen.add(element(w))
        count += 1
    if len(seen) != count:
        w.refuse(
            f"Final number of elements: {len(seen)} does not match the total count "
            f"that was decoded: {count}"
        )


def _vkey_witness(w: _Walk) -> tuple[bytes, bytes]:
    """``WitVKey`` ordered by its key hash, then its signature's hash (WitVKey.hs:71-81)."""
    n = _list(w)
    vkey, sig = w.decode_bytes(), w.decode_bytes()
    _skip_rest(w, n, 2)
    return vkey, sig


def _bootstrap_witness(w: _Walk) -> tuple[bytes, bytes, bytes]:
    """D7 (``DecCBOR ChainCode``, Bootstrap.hs:79-85); ordered by ``bootstrapWitKeyHash``
    (Bootstrap.hs:115-116, 158-191), a hash of the key, the chain code and the attributes.
    """
    n = _list(w)
    vkey = w.decode_bytes()
    w.skip_well_formed()  # the signature
    chain_code = w.decode_bytes()
    if len(chain_code) != 32:
        w.refuse(CHAIN_CODE)
    attributes = w.decode_bytes()
    _skip_rest(w, n, 4)
    return vkey, chain_code, attributes


def _has_duplicate_items(w: _Walk) -> bool:
    """``noDuplicateNonEmptySetAsMapDecoderAnn`` (Alonzo TxWits.hs:334-342): native
    scripts keyed by their hash, datums by ``hashData``, both over the original bytes.
    """
    allow_tag(w, _SET_TAG)
    n, count = _list(w), 0
    seen: set[bytes] = set()
    while _more(w, n, count):
        seen.add(w.with_slice(lambda d: d.skip_well_formed())[1])
        count += 1
    return len(seen) != count
