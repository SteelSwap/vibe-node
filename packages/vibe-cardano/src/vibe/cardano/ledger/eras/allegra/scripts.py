"""Allegra native scripts and validity intervals: ``Cardano.Ledger.Allegra.Scripts``.

Ports cardano-ledger-allegra at the cardano-node 11.2.4 pins,
``vendor/cardano-ledger/eras/allegra/impl/src/Cardano/Ledger/Allegra/Scripts.hs``
(written ``Scripts.hs`` below): decoding, the wire forms and evaluation.

* :class:`Timelock`: ``newtype Timelock era = MkTimelock (MemoBytes (TimelockRaw era))``
  (Scripts.hs:267-269), the native script of every era from Allegra on. Its
  hash (``hashScript``, Core.hs:615) is taken over the bytes it was received
  in: see :func:`vibe.cardano.ledger.eras.alonzo.scripts.hash_script`.
* the six ``TimelockRaw`` constructors (Scripts.hs:190-198) with their wire tags
  and field counts (Scripts.hs:234-259): ``[0, keyhash]``, ``[1, [scripts]]``,
  ``[2, [scripts]]``, ``[3, m, [scripts]]``, ``[4, slot]``, ``[5, slot]``.
* :class:`ValidityInterval` (Scripts.hs:132-176), with the record decoder that
  changed at protocol version 12.
* :func:`eval_timelock` (``evalTimelock``, Scripts.hs:501-521) with
  :func:`lte_neg_infty` and :func:`lte_pos_infty` (Scripts.hs:491-499), and
  :func:`in_interval` (Scripts.hs:528-533). A native script is judged against the
  transaction's validity interval, never against the current slot: the time locks
  compare their slot with the interval's bounds, and a missing bound fails them.

Why not pycardano's ``NativeScript``: one owner per type, so this type would
come from the pycardano fork if that decoder gave Haskell's verdicts. It does
not on 10 of the 46 native-script rows of the frozen 11.2.4 oracle table
(``tests/ledger/golden/plutus_data_scripts.oracle.jsonl``): it accepts an
``m`` outside ``Int`` (2^63, -2^63-1, a bignum), slots outside ``Word64``
(-1, a 2^64 bignum) and a key hash in indefinite chunks, and rejects an
indefinite-length script list and 2000 nested scripts; Haskell does the
opposite on each.

The decoder is iterative: a script nested thousands of levels deep (a 16 KiB
transaction holds about 5,000) decodes without Python recursion, as it does in
Haskell.
"""

from __future__ import annotations

from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from typing import Final

from vibe.cardano.binary.coders import From, RecD, decode, invalid_key
from vibe.cardano.binary.decoder import (
    decode_record_named,
    decode_strict_maybe,
    match_size,
)
from vibe.cardano.binary.decoding import Decoder, DecoderErrorCustom, Version
from vibe.cardano.binary.encoder import Encoder, encode_maybe, encode_strict_seq
from vibe.cardano.binary.memo_bytes import MemoBytes, SafeHash, mk_memoized
from vibe.cardano.core_types import KeyHash

__all__ = [
    "Timelock",
    "TimelockAllOf",
    "TimelockAnyOf",
    "TimelockMOf",
    "TimelockRaw",
    "TimelockSignature",
    "TimelockTimeExpire",
    "TimelockTimeStart",
    "ValidityInterval",
    "dec_timelock",
    "dec_validity_interval",
    "enc_validity_interval",
    "eq_timelock_raw",
    "eval_timelock",
    "in_interval",
    "lte_neg_infty",
    "lte_pos_infty",
    "mk_require_all_of",
    "mk_require_any_of",
    "mk_require_m_of",
    "mk_require_signature",
    "mk_time_expire",
    "mk_time_start",
    "validity_interval_from_json",
    "validity_interval_to_json",
]

_HASH28: Final = 28
_V12: Final = Version(12)
_NAME: Final = "TimelockRaw"
_NO_BYTES_HASH: Final = SafeHash(bytes(32))  # ``def :: SafeHash i`` (Hashes.hs:324-325)


# ---------------------------------------------------------------------------
# ValidityInterval (Scripts.hs:132-176)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ValidityInterval:
    """A half-open slot interval ``[invalid_before, invalid_hereafter)``.

    Haskell: ``data ValidityInterval = ValidityInterval {invalidBefore,
    invalidHereafter :: !(StrictMaybe SlotNo)}`` (Scripts.hs:132-136). ``None``
    is ``SNothing``: no lower bound (``-∞``) or no upper bound (``+∞``).
    """

    invalid_before: int | None = None
    invalid_hereafter: int | None = None


def _dec_strict_maybe_slot(d: Decoder) -> int | None:
    # DecCBOR (StrictMaybe SlotNo): decodeStrictMaybe of a Word64.
    return decode_strict_maybe(d, lambda d: d.decode_word64())


def dec_validity_interval(d: Decoder) -> ValidityInterval:
    """``[invalidBefore, invalidHereafter]``, each ``[]`` or ``[slot]``.

    Haskell: ``instance DecCBOR ValidityInterval`` (Scripts.hs:164-170). Below
    version 12 it is ``decode decodeVI`` = ``RecD ValidityInterval <! From <!
    From`` (Scripts.hs:161-162): ``RecD`` reads the list header and checks the
    length before the fields, so an indefinite list fails. From 12 it is
    ``decodeRecordNamed "ValidityInterval" (const 2)``, which also takes an
    indefinite list of two fields.
    """
    if d.version >= _V12:

        def fields(d: Decoder) -> ValidityInterval:
            return ValidityInterval(_dec_strict_maybe_slot(d), _dec_strict_maybe_slot(d))

        return decode_record_named(d, "ValidityInterval", lambda _: 2, fields)
    return decode(
        d,
        RecD(ValidityInterval) << From(_dec_strict_maybe_slot) << From(_dec_strict_maybe_slot),
    )


def enc_validity_interval(e: Encoder, vi: ValidityInterval) -> None:
    """``Rec ValidityInterval !> To f !> To t`` (``encodeVI``, Scripts.hs:155-159)."""
    e.encode_list_len(2)
    for bound in (vi.invalid_before, vi.invalid_hereafter):
        encode_maybe(e, lambda e, s: e.encode_word64(s), bound)


_WORD64_MAX: Final = 2**64 - 1


def validity_interval_to_json(vi: ValidityInterval) -> dict[str, int]:
    """``ToJSON ValidityInterval``: an object of the bounds that are ``SJust``, under
    ``invalidBefore`` and ``invalidHereafter`` (Scripts.hs:172-180).
    """
    return {
        k: v
        for k, v in (
            ("invalidBefore", vi.invalid_before),
            ("invalidHereafter", vi.invalid_hereafter),
        )
        if v is not None
    }


def validity_interval_from_json(obj: object) -> ValidityInterval:
    """``FromJSON ValidityInterval``: ``withObject``, each bound ``.:?`` (absent or
    ``null`` is ``SNothing``) and a ``SlotNo`` (a ``Word64``) (Scripts.hs:182-186).
    """
    if not isinstance(obj, dict):
        raise ValueError("ValidityInterval: expected Object")

    def slot(key: str) -> int | None:
        v = obj.get(key)
        if v is None:
            return None
        if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= _WORD64_MAX:
            raise ValueError(f"ValidityInterval: {key} is not a SlotNo")
        return v

    return ValidityInterval(slot("invalidBefore"), slot("invalidHereafter"))


# ---------------------------------------------------------------------------
# TimelockRaw (Scripts.hs:190-259)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TimelockSignature:
    """``TimelockSignature !(KeyHash Witness)``: wire tag 0."""

    key_hash: KeyHash

    def enc_cbor(self, e: Encoder) -> None:
        """``Sum TimelockSignature 0 !> To hash`` (Scripts.hs:237)."""
        e.encode_list_len(2)
        e.encode_word(0)
        e.encode_bytes(self.key_hash)


@dataclass(frozen=True, slots=True)
class TimelockAllOf:
    """``TimelockAllOf !(StrictSeq (Timelock era))``: wire tag 1."""

    scripts: tuple[Timelock, ...]

    def enc_cbor(self, e: Encoder) -> None:
        """``Sum TimelockAllOf 1 !> To xs`` (Scripts.hs:238)."""
        e.encode_list_len(2)
        e.encode_word(1)
        encode_strict_seq(e, lambda e, t: t.enc_cbor(e), self.scripts)


@dataclass(frozen=True, slots=True)
class TimelockAnyOf:
    """``TimelockAnyOf !(StrictSeq (Timelock era))``: wire tag 2."""

    scripts: tuple[Timelock, ...]

    def enc_cbor(self, e: Encoder) -> None:
        """``Sum TimelockAnyOf 2 !> To xs`` (Scripts.hs:239)."""
        e.encode_list_len(2)
        e.encode_word(2)
        encode_strict_seq(e, lambda e, t: t.enc_cbor(e), self.scripts)


@dataclass(frozen=True, slots=True)
class TimelockMOf:
    """``TimelockMOf !Int !(StrictSeq (Timelock era))``: wire tag 3.

    ``m`` is a 64-bit ``Int`` and may be negative (then the script always
    holds, Scripts.hs:195).
    """

    m: int
    scripts: tuple[Timelock, ...]

    def enc_cbor(self, e: Encoder) -> None:
        """``Sum TimelockMOf 3 !> To m !> To xs`` (Scripts.hs:240)."""
        e.encode_list_len(3)
        e.encode_word(3)
        e.encode_int(self.m)
        encode_strict_seq(e, lambda e, t: t.enc_cbor(e), self.scripts)


@dataclass(frozen=True, slots=True)
class TimelockTimeStart:
    """``TimelockTimeStart !SlotNo``: wire tag 4, valid from this slot on."""

    slot: int

    def enc_cbor(self, e: Encoder) -> None:
        """``Sum TimelockTimeStart 4 !> To m`` (Scripts.hs:241)."""
        e.encode_list_len(2)
        e.encode_word(4)
        e.encode_word64(self.slot)


@dataclass(frozen=True, slots=True)
class TimelockTimeExpire:
    """``TimelockTimeExpire !SlotNo``: wire tag 5, valid before this slot."""

    slot: int

    def enc_cbor(self, e: Encoder) -> None:
        """``Sum TimelockTimeExpire 5 !> To m`` (Scripts.hs:242)."""
        e.encode_list_len(2)
        e.encode_word(5)
        e.encode_word64(self.slot)


TimelockRaw = (
    TimelockSignature
    | TimelockAllOf
    | TimelockAnyOf
    | TimelockMOf
    | TimelockTimeStart
    | TimelockTimeExpire
)
"""``data TimelockRaw era`` (Scripts.hs:190-198)."""


# ---------------------------------------------------------------------------
# Timelock (Scripts.hs:267-300)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, eq=False)
class Timelock:
    """A native script and the bytes it was decoded from.

    Haskell: ``newtype Timelock era = MkTimelock (MemoBytes (TimelockRaw era))``
    (Scripts.hs:267-269). ``Eq`` and ``Ord`` compare the memoized hashes
    (Scripts.hs:271-275), so two encodings of the same script differ.

    A script nested inside another is decoded with empty bytes
    (``decodeNoBytesTimelock``, Scripts.hs:289-291): only the outermost script
    is hashed or re-encoded, so Haskell keeps no copy of the inner bytes. Their
    memoized hash is ``def`` (32 zero bytes), so, as in Haskell, all such inner
    scripts compare equal and below any script that has its bytes; compare
    structures with :func:`eq_timelock_raw`.
    """

    memo: MemoBytes[TimelockRaw]
    _hash: SafeHash = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        # ``decodeNoBytesTimelock`` builds ``MemoBytes t mempty def``: the hash of
        # an inner script is ``def``, 32 zero bytes (``Default (Hash h b)``,
        # vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Orphans.hs:62-66),
        # not the hash of the empty string. Every other Timelock has its bytes.
        memo = self.memo
        h = memo.safe_hash() if memo.original_bytes else _NO_BYTES_HASH
        object.__setattr__(self, "_hash", h)

    @property
    def raw(self) -> TimelockRaw:
        """``getMemoRawType``."""
        return self.memo.raw_type

    @property
    def original_bytes(self) -> bytes:
        """``originalBytes`` (``SafeToHash``, newtype-derived from ``MemoBytes``)."""
        return self.memo.original_bytes

    def enc_cbor(self, e: Encoder) -> None:
        """The memoized bytes, unchanged (``EncCBOR (Timelock era)``, Scripts.hs:284)."""
        e.encode_pre_encoded(self.memo.original_bytes)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Timelock):
            return NotImplemented
        return self._hash == other._hash

    def __hash__(self) -> int:
        return hash(self._hash)

    def __lt__(self, other: Timelock) -> bool:
        return self._hash < other._hash

    def __le__(self, other: Timelock) -> bool:
        return self._hash <= other._hash

    def __gt__(self, other: Timelock) -> bool:
        return self._hash > other._hash

    def __ge__(self, other: Timelock) -> bool:
        return self._hash >= other._hash


@dataclass(slots=True)
class _Open:
    """A ``TimelockAllOf``/``AnyOf``/``MOf`` whose script list is being read."""

    list_len: int | None  # the TimelockRaw record's own length (None: indefinite)
    tag: int
    m: int
    seq_len: int | None  # the StrictSeq's length (None: indefinite)
    items: list[Timelock]


def _close_record(d: Decoder, list_len: int | None, size: int) -> None:
    """The end of ``decodeRecordSum``: ``matchSize ("Sum " <> name)`` or the break.

    Haskell: ``decodeListLike`` (Decoder.hs:669-698) inside ``decodeRecordSum``
    (Decoder.hs:660-665).
    """
    if list_len is not None:
        match_size(f"Sum {_NAME}", size, list_len)
    elif not d.decode_break_or():
        raise DecoderErrorCustom(_NAME, "Excess terms in array")


def _seq_done(d: Decoder, fr: _Open) -> bool:
    """Whether the ``StrictSeq`` is complete (consuming its break if indefinite)."""
    if fr.seq_len is None:
        return d.decode_break_or()
    return len(fr.items) == fr.seq_len


def _built(fr: _Open) -> TimelockRaw:
    scripts = tuple(fr.items)
    if fr.tag == 1:
        return TimelockAllOf(scripts)
    if fr.tag == 2:
        return TimelockAnyOf(scripts)
    return TimelockMOf(fr.m, scripts)


def _dec_timelock_raw(d: Decoder) -> TimelockRaw:
    """``DecCBOR (Annotator (TimelockRaw era))`` (Scripts.hs:246-259), without recursion.

    ``decode (Summands "TimelockRaw" decRaw)``: ``decodeRecordSum`` reads the
    list header, the tag (``decodeWord``) and the tag's fields, then checks the
    length (``2``, or ``3`` for ``TimelockMOf``) or the break. The fields are
    ``KeyHash`` (28 bytes), ``Int``, ``SlotNo`` (``Word64``) and
    ``decodeStrictSeq`` (definite or indefinite, no set tag) of inner scripts,
    each decoded the same way but with no bytes kept (``decodeNoBytesTimelock``).
    Any other tag is ``Invalid n`` (``invalidKey``).
    """
    stack: list[_Open] = []
    while True:
        # Read one TimelockRaw header and, for a leaf, its fields.
        list_len = d.decode_list_len_or_indef()
        tag = d.decode_word()
        value: TimelockRaw | None
        if tag == 0:
            value = TimelockSignature(d.decode_fixed_sized(_HASH28))
        elif tag == 4:
            value = TimelockTimeStart(d.decode_word64())
        elif tag == 5:
            value = TimelockTimeExpire(d.decode_word64())
        elif tag in (1, 2, 3):
            m = d.decode_int() if tag == 3 else 0
            stack.append(_Open(list_len, tag, m, d.decode_list_len_or_indef(), []))
            value = None
        else:
            invalid_key(tag, f"(Int,{_NAME})")
        if value is not None:
            _close_record(d, list_len, 2)
        # Deliver finished values upwards and close every complete list.
        while True:
            if value is not None:
                if not stack:
                    return value
                stack[-1].items.append(Timelock(MemoBytes(value, b"")))
                value = None
            fr = stack[-1]
            if not _seq_done(d, fr):
                break  # the next token starts another inner script
            stack.pop()
            _close_record(d, fr.list_len, 3 if fr.tag == 3 else 2)
            value = _built(fr)


def dec_timelock(d: Decoder) -> Timelock:
    """Decode a native script and memoize the exact bytes it came from.

    Haskell: ``instance DecCBOR (Annotator (Timelock era))`` =
    ``fmap MkTimelock <$> decCBOR`` (Scripts.hs:286-287), the ``MemoBytes``
    instance (``withSlice``, MemoBytes/Internal.hs:174-181) over
    :func:`_dec_timelock_raw`. No version gate: every era from Allegra on
    decodes native scripts the same way.
    """
    value, raw = d.with_slice(_dec_timelock_raw)
    return Timelock(MemoBytes(value, raw))


# ---------------------------------------------------------------------------
# Smart constructors (Scripts.hs:446-486): mkMemoizedEra of each constructor
# ---------------------------------------------------------------------------


def _mk(version: Version, raw: TimelockRaw) -> Timelock:
    return Timelock(mk_memoized(version, raw))


def mk_require_signature(version: Version, key_hash: KeyHash) -> Timelock:
    """``mkRequireSignatureTimelock`` (Scripts.hs:446-447) at the era's ``eraProtVerLow``."""
    return _mk(version, TimelockSignature(key_hash))


def mk_require_all_of(version: Version, scripts: tuple[Timelock, ...]) -> Timelock:
    """``mkRequireAllOfTimelock`` (Scripts.hs:453-454)."""
    return _mk(version, TimelockAllOf(tuple(scripts)))


def mk_require_any_of(version: Version, scripts: tuple[Timelock, ...]) -> Timelock:
    """``mkRequireAnyOfTimelock`` (Scripts.hs:460-461)."""
    return _mk(version, TimelockAnyOf(tuple(scripts)))


def mk_require_m_of(version: Version, m: int, scripts: tuple[Timelock, ...]) -> Timelock:
    """``mkRequireMOfTimelock`` (Scripts.hs:467-468)."""
    return _mk(version, TimelockMOf(m, tuple(scripts)))


def mk_time_start(version: Version, slot: int) -> Timelock:
    """``mkTimeStartTimelock`` (Scripts.hs:474-475)."""
    return _mk(version, TimelockTimeStart(slot))


def mk_time_expire(version: Version, slot: int) -> Timelock:
    """``mkTimeExpireTimelock`` (Scripts.hs:481-482)."""
    return _mk(version, TimelockTimeExpire(slot))


def eq_timelock_raw(t1: Timelock, t2: Timelock) -> bool:
    """Structural equality, ignoring the bytes. Haskell: ``eqTimelockRaw`` (Scripts.hs:552-564).

    Iterative, like the decoder.
    """
    work = [(t1.raw, t2.raw)]
    while work:
        a, b = work.pop()
        if type(a) is not type(b):
            return False
        if isinstance(a, TimelockSignature | TimelockTimeStart | TimelockTimeExpire):
            if a != b:
                return False
            continue
        assert isinstance(b, TimelockAllOf | TimelockAnyOf | TimelockMOf)
        if isinstance(a, TimelockMOf) and a.m != b.m:  # type: ignore[union-attr]
            return False
        if len(a.scripts) != len(b.scripts):  # type: ignore[union-attr]
            return False
        work.extend((x.raw, y.raw) for x, y in zip(a.scripts, b.scripts, strict=True))  # type: ignore[union-attr]
    return True


# ---------------------------------------------------------------------------
# Evaluation (Scripts.hs:491-533)
# ---------------------------------------------------------------------------


def lte_neg_infty(i: int, j: int | None) -> bool:
    """``i <= j`` where ``None`` is negative infinity, so ``None`` is ``False``.

    Haskell: ``lteNegInfty`` (Scripts.hs:491-494).
    """
    return j is not None and i <= j


def lte_pos_infty(i: int | None, j: int) -> bool:
    """``i <= j`` where ``None`` is positive infinity, so ``None`` is ``False``.

    Haskell: ``ltePosInfty`` (Scripts.hs:496-499).
    """
    return i is not None and i <= j


#: The three kinds of open frame of :func:`eval_timelock`.
_ALL, _ANY, _MOF = 0, 1, 2


def eval_timelock(vhks: AbstractSet[KeyHash], vi: ValidityInterval, timelock: Timelock) -> bool:
    """Does the native script hold for these witnesses and this validity interval?

    * ``RequireTimeStart s``: ``s <= invalidBefore`` (no lower bound: ``False``);
    * ``RequireTimeExpire s``: ``invalidHereafter <= s`` (no upper bound: ``False``);
    * ``RequireSignature h``: ``h`` is one of the witnesses' key hashes;
    * ``RequireAllOf xs`` / ``RequireAnyOf xs``: ``all`` / ``any`` over ``xs`` in order,
      stopping at the first script that decides;
    * ``RequireMOf m xs``: ``isValidMOf``, which holds as soon as ``m`` scripts have
      held (``m <= 0`` holds at once, even with no scripts) and stops there.

    The order and the early stops are Haskell's. The walk is iterative (an explicit
    stack), so a script nested thousands of levels deep, as the decoder accepts, does
    not use Python recursion.

    Haskell: ``evalTimelock`` (Scripts.hs:501-521).

    Args:
        vhks: the key hashes of the transaction's vkey witnesses (``Set.map witVKeyHash
            addrTxWits``; bootstrap witnesses do not count).
        vi: the transaction's validity interval (``vldtTxBodyL``).
        timelock: the native script.
    """
    tx_start, tx_exp = vi.invalid_before, vi.invalid_hereafter
    # Each frame: [kind, scripts, index of the script being judged, m still needed].
    stack: list[list] = []
    node: TimelockRaw = timelock.raw
    while True:
        # Judge ``node``; a compound node opens a frame and descends into its first script.
        match node:
            case TimelockSignature(key_hash=h):
                result = h in vhks
            case TimelockTimeStart(slot=lock_start):
                result = lte_neg_infty(lock_start, tx_start)
            case TimelockTimeExpire(slot=lock_exp):
                result = lte_pos_infty(tx_exp, lock_exp)
            case TimelockAllOf(scripts=xs) if xs:
                stack.append([_ALL, xs, 0, 0])
                node = xs[0].raw
                continue
            case TimelockAllOf():
                result = True
            case TimelockAnyOf(scripts=xs) if xs:
                stack.append([_ANY, xs, 0, 0])
                node = xs[0].raw
                continue
            case TimelockAnyOf():
                result = False
            case TimelockMOf(m=m, scripts=xs) if m > 0 and xs:
                stack.append([_MOF, xs, 0, m])
                node = xs[0].raw
                continue
            case TimelockMOf(m=m):
                result = m <= 0
        # Hand ``result`` to the open frames until one needs its next script.
        while stack:
            frame = stack[-1]
            kind, xs, i, need = frame
            if kind == _ALL:
                done = not result or i + 1 == len(xs)
            elif kind == _ANY:
                done = result or i + 1 == len(xs)
            else:
                if result:
                    need -= 1
                    frame[3] = need
                done = need <= 0 or i + 1 == len(xs)
                if done:
                    result = need <= 0
            if done:
                stack.pop()
                continue
            frame[2] = i + 1
            node = xs[i + 1].raw
            break
        else:
            return result


def in_interval(slot: int, vi: ValidityInterval) -> bool:
    """``invalidBefore <= slot < invalidHereafter``, a missing bound being unbounded.

    Haskell: ``inInterval`` (Scripts.hs:528-533).
    """
    bottom, top = vi.invalid_before, vi.invalid_hereafter
    return (bottom is None or bottom <= slot) and (top is None or slot < top)
