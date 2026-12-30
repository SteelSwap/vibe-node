"""CBOR for the foreign leaf types inside the Conway governance state.

Owner of the ported wire-type codecs below: m7.1.9 (procedure wire types). Its
contract decoders (``decode_conway_tx_cert`` in ``tx_cert.py``,
``decode_voting_procedures``/``decode_proposal_procedure``/``decode_gov_action`` in
``procedures.py``) are built from the leaf codecs here (``dec_anchor``,
``dec_gov_action_id``, ``dec_vote``, ``dec_constitution``, ``dec_drep``, ...), so the
state codecs and the transaction decoders share one port of each. m7.1.4 has landed: credentials decode with
``vibe.cardano.ledger.core.credential.decode_credential`` (the pycardano fork's
``Credential``, through ``vibe.cardano.core_types``) and sort with ``cred_ord``;
the in-state key and script hashes this module decodes stay exact ``bytes``
(decision E6), and ``enc_credential`` writes the tag and the hash bytes.

The governance state records (``GovActionState``, ``Proposals``, ``EnactState``,
``RatifyState``, ``ConwayGovState``, ``PulsingSnapshot``) hold values whose types
other lanes own: credentials and key hashes (m7.1.4, landed), the procedure wire types
(m7.1.9), ``DRep``/``DRepState`` (m7.1.0b; ``DRepState``'s codec delegates to the
voting state's port in ``eras/conway/state/vstate.py`` until then), protocol parameters (m7.4.2) and the
base types (m7.4.1). This module is the one place the governance codecs reach those
leaves through, so a leaf codec can be swapped in one line when its owner lands it.

Rule for each leaf:

* if the owner's contract **declares** the codec (``decode_credential``,
  ``decode_proposal_procedure``, ``serialise_account_address``,
  ``ConwayPParams.decode``/``to_cbor``, ``PParamsUpdate.to_cbor``,
  ``UnitInterval``/``ProtVer``/``Coin`` codecs), it is called, even while it
  is still a stub;
* otherwise (no contract names it: the *encoders* of the wire types, and the
  decoders of ``KeyHash``, ``ScriptHash``, ``SafeHash``, ``GovActionId``, ``Vote``,
  ``Anchor`` (with its ``Url`` bound read on the node ``Decoder``, whose text
  decoding is version-gated), ``Constitution`` and ``DRep``) it is ported here from the Haskell
  instance cited on each function, and is replaced by the owner's codec when one is
  published (m7.1.0b ``DRep``).

Encoders return the bytes the serialization layer's ``Encoder``
(``vibe.cardano.binary.encoder``, cborg's writer) produces for what
``cardano-ledger-binary``'s ``EncCBOR`` instances write for
the Conway protocol versions 9-11 (from version 9 sets carry tag 258; maps and
lists of more than 23 entries are indefinite-length,
``variableListLenEncoding``/``variableMapLenEncoding``,
vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Encoding/Encoder.hs:397-508).
Map and set entries are written in the key's Haskell ``Ord``; the ``*_key``
functions give that order for keys that have no Python ordering.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from typing import TYPE_CHECKING, Any, TypeVar

from vibe.cardano.binary.decoder import (
    decode_list_like,
    decode_null_strict_maybe,
    decode_record_named,
    decode_record_sum,
    match_size,
)
from vibe.cardano.binary.decoding import Decoder, Version
from vibe.cardano.binary.encoder import (
    SET_TAG,
    Encoder,
    variable_list_len_encoding,
    variable_map_len_encoding,
)
from vibe.cardano.core_types import Credential, KeyHash, ScriptHash
from vibe.cardano.ledger.core.base_types import decode_text_size_n
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.credential import (
    KEY_HASH_TAG,
    SCRIPT_HASH_TAG,
    cred_ord,
    credential_hash,
    is_key_hash_obj,
)
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    Anchor,
    Constitution,
    GovAction,
    GovActionId,
    HardForkInitiation,
    InfoAction,
    NewConstitution,
    NoConfidence,
    ParameterChange,
    ProposalProcedure,
    TreasuryWithdrawals,
    UpdateCommittee,
    Vote,
)
from vibe.cardano.ledger.eras.conway.tx_cert import (
    ConwayAuthCommitteeHotKey,
    ConwayDelegCert,
    ConwayRegCert,
    ConwayRegDelegCert,
    ConwayRegDRep,
    ConwayResignCommitteeColdKey,
    ConwayTxCert,
    ConwayUnRegCert,
    ConwayUnRegDRep,
    ConwayUpdateDRep,
    DelegStake,
    DelegStakeVote,
    DelegVote,
    DRep,
    DRepAlwaysAbstain,
    DRepAlwaysNoConfidence,
    DRepKeyHash,
    DRepScriptHash,
    RegPool,
    RetirePool,
)

if TYPE_CHECKING:
    from vibe.cardano.ledger.eras.conway.state.vstate import DRepState

T = TypeVar("T")
K = TypeVar("K")
V = TypeVar("V")

#: The Conway protocol versions' encoder version (``eraProtVerLow @ConwayEra``); no
#: encoder here reads it, the length and tag rules below are those of 9-11.
_CONWAY_VERSION = Version(9)
_ADDR_HASH_SIZE = 28  # Blake2b_224 (KeyHash, ScriptHash)
_HASH_SIZE = 32  # Blake2b_256 (SafeHash, TxId)
_URL_LIMIT = 128  # textDecCBOR 128 from version 9 (BaseTypes.hs:679-686)
_CBOR_NULL = b"\xf6"


def _encode(write: Callable[[Encoder], None]) -> bytes:
    """``serialize'``: the bytes ``write`` puts on a fresh ``Encoder``."""
    e = Encoder(_CONWAY_VERSION)
    write(e)
    return e.result()


def _pre_encoded(parts: Sequence[bytes]) -> Callable[[Encoder], None]:
    """``foldMap encodePreEncoded parts``: already-encoded items, in order."""

    def contents(e: Encoder) -> None:
        for part in parts:
            e.encode_pre_encoded(part)

    return contents


# The constructor heads take only the constant arguments written at their call
# sites, so each is encoded once (a fresh ``Encoder`` per head made these codecs
# several times slower than the byte helpers they replace).
@functools.cache
def _list_len(n: int) -> bytes:
    """``encodeListLen n``."""
    return _encode(lambda e: e.encode_list_len(n))


@functools.cache
def _sum_head(n: int, tag: int) -> bytes:
    """``encodeListLen n <> encodeWord tag``: the header of a ``Sum`` constructor (Coders.hs)."""

    def write(e: Encoder) -> None:
        e.encode_list_len(n)
        e.encode_word(tag)

    return _encode(write)


# ---------------------------------------------------------------------------
# Container encoders (Cardano.Ledger.Binary.Encoding.Encoder)
# ---------------------------------------------------------------------------


def enc_list(items: Iterable[bytes]) -> bytes:
    """``variableListLenEncoding`` of already-encoded items (Encoder.hs:458-468)."""
    parts = list(items)
    return _encode(lambda e: variable_list_len_encoding(e, len(parts), _pre_encoded(parts)))


def enc_seq(xs: Sequence[T], enc: Callable[[T], bytes]) -> bytes:
    """``encodeSeq``/``encodeStrictSeq`` (Encoder.hs:512-518): variable-length list."""
    return enc_list(enc(x) for x in xs)


def enc_map(
    m: Mapping[K, V],
    enc_k: Callable[[K], bytes],
    enc_v: Callable[[V], bytes],
    key: Callable[[K], Any] | None = None,
) -> bytes:
    """``encodeMap`` from version 2 (Encoder.hs:397-408): keys ascending, variable length."""
    ks = sorted(m, key=key) if key is not None else sorted(m)  # type: ignore[type-var]
    parts = [enc_k(k) + enc_v(m[k]) for k in ks]
    return _encode(lambda e: variable_map_len_encoding(e, len(ks), _pre_encoded(parts)))


def enc_set(s: Set[T], enc: Callable[[T], bytes], key: Callable[[T], Any] | None = None) -> bytes:
    """``encodeSet`` from version 9 (Encoder.hs:479-491): tag 258, ascending, variable length."""
    xs = sorted(s, key=key) if key is not None else sorted(s)  # type: ignore[type-var]
    return _encode(lambda e: e.encode_tag(SET_TAG)) + enc_list(enc(x) for x in xs)


def enc_strict_maybe(x: T | None, enc: Callable[[T], bytes]) -> bytes:
    """``encodeStrictMaybe`` (Encoder.hs:331-334): ``[]`` or ``[x]``."""
    return _list_len(0) if x is None else _list_len(1) + enc(x)


def enc_maybe(x: T | None, enc: Callable[[T], bytes]) -> bytes:
    """``encodeMaybe`` (Encoder.hs:318-321): ``[]`` or ``[x]``, as for ``StrictMaybe``."""
    return enc_strict_maybe(x, enc)


def enc_null_strict_maybe(x: T | None, enc: Callable[[T], bytes]) -> bytes:
    """``encodeNullStrictMaybe`` (Encoder.hs:340-343): ``null`` or the value."""
    return _CBOR_NULL if x is None else enc(x)


def enc_word(n: int) -> bytes:
    """``encodeWord64`` (``EpochNo``, ``Word16``, ...): shortest unsigned head."""
    return _encode(lambda e: e.encode_word64(n))


def enc_bool(b: bool) -> bytes:
    """``encodeBool``."""
    return b"\xf5" if b else b"\xf4"


# ---------------------------------------------------------------------------
# Container decoders shared by the governance codecs
# ---------------------------------------------------------------------------


def rec_d(d: Decoder, n: int, body: Callable[[Decoder], T]) -> T:
    """``decode (RecD cn <! f1 <! ... <! fn)``: an ``n``-field record, definite length only.

    ``decodeCount (RecD cn) n = decodeRecordNamed "RecD" (const n) (pure (n, cn))``
    (vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Coders.hs:482):
    the list-length check wraps a decoder that reads no field, so a definite length
    must equal ``n`` ("Record RecD" size mismatch) and an indefinite-length list fails
    with "Excess terms in array" (its first field is not a break). The fields follow.
    """
    decode_list_like(
        d, "RecD", lambda _: None, lambda _, length: match_size("Record RecD", length, n)
    )
    return body(d)


def rec_d_below_12(d: Decoder, name: str, n: int, body: Callable[[Decoder], T]) -> T:
    """``ifDecoderVersionAtLeast 12 (decodeRecordNamed name (const n) ...) (decode (RecD ...))``.

    The pattern of ``GovActionId``, ``Anchor``, ``Constitution`` and ``Committee``:
    from version 12 the record wraps its fields (indefinite length accepted).
    """
    if d.version >= 12:
        return decode_record_named(d, name, lambda _: n, body)
    return rec_d(d, n, body)


def dec_bool(d: Decoder) -> bool:
    """``decodeBool``."""
    return d.decode_bool()


def dec_epoch_no(d: Decoder) -> int:
    """``EpochNo``: ``decodeWord64`` (newtype-derived)."""
    return d.decode_word64()


# ---------------------------------------------------------------------------
# Hashes, credentials, DRep (cardano-ledger-core; owners m7.1.4 / m7.1.0b)
# ---------------------------------------------------------------------------


def enc_hash(h: bytes) -> bytes:
    """``encCBOR (Hash h a)``: the hash bytes (``encodeBytes``)."""
    return _encode(lambda e: e.encode_bytes(h))


def dec_key_hash(d: Decoder) -> KeyHash:
    """``decCBOR @(KeyHash r)``: ``hashFromPackedBytes <$> decCBOR`` of 28 bytes.

    vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/DecCBOR.hs:555-561.
    Held as exact ``bytes``, the state form of a hash (equal to the ``KeyHash``).
    """
    return d.decode_fixed_sized(_ADDR_HASH_SIZE)  # type: ignore[return-value]


def dec_script_hash(d: Decoder) -> ScriptHash:
    """``decCBOR @ScriptHash``: 28 hash bytes (DecCBOR.hs:555-561), as exact ``bytes``."""
    return d.decode_fixed_sized(_ADDR_HASH_SIZE)  # type: ignore[return-value]


def dec_safe_hash(d: Decoder) -> bytes:
    """``decCBOR @(SafeHash i)``: 32 hash bytes (newtype over ``Hash Blake2b_256``)."""
    return d.decode_fixed_sized(_HASH_SIZE)


def enc_credential(c: Credential) -> bytes:
    """``EncCBOR (Credential kr)``: ``[0, keyhash]`` or ``[1, scripthash]``.

    vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Credential.hs:322-325.
    """
    tag = KEY_HASH_TAG if is_key_hash_obj(c) else SCRIPT_HASH_TAG
    return _sum_head(2, tag) + enc_hash(credential_hash(c))


def enc_drep(drep: DRep) -> bytes:
    """``EncCBOR DRep`` (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/DRep.hs:74-88)."""
    if isinstance(drep, DRepKeyHash):
        return _sum_head(2, 0) + enc_hash(drep.key_hash)
    if isinstance(drep, DRepScriptHash):
        return _sum_head(2, 1) + enc_hash(drep.script_hash)
    if isinstance(drep, DRepAlwaysAbstain):
        return _sum_head(1, 2)
    return _sum_head(1, 3)


def drep_key(drep: DRep) -> tuple[int, bytes]:
    """Haskell's derived ``Ord DRep``: constructor order, then the hash (DRep.hs:67-72)."""
    if isinstance(drep, DRepKeyHash):
        return (0, drep.key_hash)
    if isinstance(drep, DRepScriptHash):
        return (1, drep.script_hash)
    if isinstance(drep, DRepAlwaysAbstain):
        return (2, b"")
    return (3, b"")


def dec_drep(d: Decoder) -> DRep:
    """``DecCBOR DRep`` below version 12: ``Summands "DRep"`` (DRep.hs:90-110).

    Both branches (``Summands`` and, from 12, ``decodeRecordSum``) check the list
    length against the constructor's arity; another tag is ``invalidKey`` at
    ``(Int, DRep)`` (Coders.hs:486; cardano-ledger-binary Plain.hs:95-98).
    """
    from vibe.cardano.binary.coders import invalid_key

    def by_tag(d: Decoder, tag: int) -> tuple[int, DRep]:
        if tag == 0:
            return 2, DRepKeyHash(dec_key_hash(d))
        if tag == 1:
            return 2, DRepScriptHash(dec_script_hash(d))
        if tag == 2:
            return 1, DRepAlwaysAbstain()
        if tag == 3:
            return 1, DRepAlwaysNoConfidence()
        invalid_key(tag, "(Int,DRep)")

    return decode_record_sum(d, "DRep", by_tag)


def enc_drep_state(state: DRepState) -> bytes:
    """``EncCBOR DRepState`` (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/
    Ledger/DRep.hs:192-199): ``Rec DRepState`` of the expiry, the ``StrictMaybe`` anchor
    (a list of 0 or 1), the compact deposit and the delegators' ``Set``.

    The one port is the voting state's (``eras/conway/state/vstate.enc_drep_state``),
    written here at the Conway encoder version; the type moves to ``ledger/core/drep.py``
    with m7.1.0b without changing shape. Byte-exact on the 18 frozen epoch-boundary gov
    states (``test_gov_state_drep_state_leaf.py``).
    """
    from vibe.cardano.ledger.eras.conway.state import vstate

    e = Encoder(Version(_CONWAY_VERSION))
    vstate.enc_drep_state(e, state)
    return e.result()


def dec_drep_state(d: Decoder) -> DRepState:
    """``DecCBOR DRepState = decNoShareCBOR`` (DRep.hs:178-190): ``RecD DRepState`` of 4
    fields (the pulser snapshot's DRep-state map is decoded without interns).

    Delegates to the voting state's port (``eras/conway/state/vstate.dec_drep_state``).
    """
    from vibe.cardano.ledger.eras.conway.state import vstate

    return vstate.dec_drep_state(d)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Coin and base types (m7.4.1)
# ---------------------------------------------------------------------------


def enc_coin(c: Coin | int) -> bytes:
    """``EncCBOR Coin``: ``encodeInteger`` (Coin.hs:105)."""
    return c.to_cbor() if isinstance(c, Coin) else _encode(lambda e: e.encode_integer(c))


def dec_coin(d: Decoder) -> Coin:
    """``DecCBOR Coin``: ``Coin . toInteger <$> decodeWord64`` (Coin.hs:107-112)."""
    return Coin(d.decode_word64())


def enc_compact_coin(c: CompactCoin) -> bytes:
    """``EncCBOR (CompactForm Coin)``: the ``Word64`` (Coin.hs:190-191)."""
    return c.to_cbor()


def dec_compact_coin(d: Decoder) -> CompactCoin:
    """``DecCBOR (CompactForm Coin)``: ``decodeWord64`` (Coin.hs:193-194)."""
    return CompactCoin(d.decode_word64())


def enc_unit_interval(u: Any) -> bytes:
    """``EncCBOR UnitInterval`` (owner m7.4.1); a bare ``Fraction`` is bounded first."""
    from fractions import Fraction

    from vibe.cardano.ledger.core.base_types import UnitInterval

    if isinstance(u, Fraction):
        bounded = UnitInterval.bound_rational(u)
        if bounded is None:
            raise ValueError(f"{u} is not a UnitInterval")
        u = bounded
    return u.to_cbor()


def dec_unit_interval(d: Decoder) -> Any:
    """``DecCBOR UnitInterval`` (owner m7.4.1, ``UnitInterval.decode``)."""
    from vibe.cardano.ledger.core.base_types import UnitInterval

    return UnitInterval.decode(d)


# ---------------------------------------------------------------------------
# Certificates (m7.1.9): EncCBOR (ConwayTxCert era)
# ---------------------------------------------------------------------------


def encode_conway_tx_cert(e: Encoder, cert: ConwayTxCert) -> None:
    """Write one certificate: ``[tag, fields...]``, the shortest form for each value.

    Haskell: ``EncCBOR (ConwayTxCert era)``
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/TxCert.hs:783-787, ``T``),
    which dispatches to ``EncCBOR ConwayDelegCert`` (T:491-537), ``encodePoolCert``
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/TxCert.hs:486-497)
    and ``EncCBOR ConwayGovCert`` (T:647-673).

    A registration or unregistration without a deposit, and a stake-only delegation,
    are written in their Shelley form (tags 0, 1 and 2, ``encodeShelleyDelegCert``,
    Shelley/TxCert.hs:477-484); with a deposit they are tags 7 and 8. The pool
    registration's array holds the tag and the flat pool parameters
    (``withStakePoolParamsFlatEncoding``,
    vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/StakePool.hs:701-725:
    9 fields, 10 from version 12 when the pool has a BLS key).

    The fields are written as Haskell writes them: ``encCBOR @(Credential _)``
    (``[0, keyhash]`` or ``[1, scripthash]``), ``encCBOR @Coin`` (``encodeInteger``),
    ``encCBOR @EpochNo`` (``encodeWord64``), ``encCBOR @(KeyHash _)`` (the hash bytes),
    ``encCBOR @DRep`` and ``encodeNullStrictMaybe encCBOR`` for the anchors. Each tag
    is an ``encodeWord8``.
    """
    # The ledger-state leaf writers, imported when this runs (as ``cred_ord`` is below).
    from vibe.cardano.ledger.core.state_codec import (
        enc_anchor,
        enc_credential,
        enc_drep,
        stake_pool_params_flat_encoding,
    )

    def head(n: int, tag: int) -> None:
        e.encode_list_len(n)
        e.encode_word8(tag)

    def coin(c: int | Coin) -> None:
        # newtype-derived over Integer (Coin.hs:105): encodeInteger
        e.encode_integer(c if isinstance(c, int) else c.un_coin)

    def anchor(a: Anchor | None) -> None:
        if a is None:
            e.encode_null()  # encodeNullStrictMaybe (Encoder.hs:340-343)
        else:
            enc_anchor(e, a)

    match cert:
        # EncCBOR ConwayDelegCert (T:491-537)
        case ConwayRegCert(cred, None):
            head(2, 0)
            enc_credential(e, cred)
        case ConwayUnRegCert(cred, None):
            head(2, 1)
            enc_credential(e, cred)
        case ConwayDelegCert(cred, DelegStake(pool_id)):
            head(3, 2)
            enc_credential(e, cred)
            e.encode_bytes(bytes(pool_id))
        case ConwayRegCert(cred, deposit):
            head(3, 7)
            enc_credential(e, cred)
            coin(deposit)
        case ConwayUnRegCert(cred, deposit):
            head(3, 8)
            enc_credential(e, cred)
            coin(deposit)
        case ConwayDelegCert(cred, DelegVote(drep)):
            head(3, 9)
            enc_credential(e, cred)
            enc_drep(e, drep)
        case ConwayDelegCert(cred, DelegStakeVote(pool_id, drep)):
            head(4, 10)
            enc_credential(e, cred)
            e.encode_bytes(bytes(pool_id))
            enc_drep(e, drep)
        case ConwayRegDelegCert(cred, DelegStake(pool_id), deposit):
            head(4, 11)
            enc_credential(e, cred)
            e.encode_bytes(bytes(pool_id))
            coin(deposit)
        case ConwayRegDelegCert(cred, DelegVote(drep), deposit):
            head(4, 12)
            enc_credential(e, cred)
            enc_drep(e, drep)
            coin(deposit)
        case ConwayRegDelegCert(cred, DelegStakeVote(pool_id, drep), deposit):
            head(5, 13)
            enc_credential(e, cred)
            e.encode_bytes(bytes(pool_id))
            enc_drep(e, drep)
            coin(deposit)
        # encodePoolCert (Shelley/TxCert.hs:486-497)
        case RegPool(params):
            n, fields = stake_pool_params_flat_encoding(e, params)
            head(1 + n, 3)
            fields(e)
        case RetirePool(pool_id, epoch):
            head(3, 4)
            e.encode_bytes(bytes(pool_id))
            e.encode_word64(epoch)  # EpochNo is newtype-derived over Word64 (EncCBOR.hs:442)
        # EncCBOR ConwayGovCert (T:647-673)
        case ConwayAuthCommitteeHotKey(cold, hot):
            head(3, 14)
            enc_credential(e, cold)
            enc_credential(e, hot)
        case ConwayResignCommitteeColdKey(cold, a):
            head(3, 15)
            enc_credential(e, cold)
            anchor(a)
        case ConwayRegDRep(cred, deposit, a):
            head(4, 16)
            enc_credential(e, cred)
            coin(deposit)
            anchor(a)
        case ConwayUnRegDRep(cred, deposit):
            head(3, 17)
            enc_credential(e, cred)
            coin(deposit)
        case ConwayUpdateDRep(cred, a):
            head(3, 18)
            enc_credential(e, cred)
            anchor(a)
        case _:
            raise TypeError(f"not a ConwayTxCert: {type(cert).__name__}")


def enc_tx_cert(cert: ConwayTxCert) -> bytes:
    """``serialize'`` of ``EncCBOR (ConwayTxCert era)`` at Conway's ``eraProtVerLow``.

    The bytes :func:`encode_conway_tx_cert`
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/TxCert.hs:783-787)
    writes on a version-9 ``Encoder``; a caller that holds an ``Encoder`` calls that writer, so
    the version-12 pool BLS key follows the caller's version.
    """
    return _encode(lambda e: encode_conway_tx_cert(e, cert))


# ---------------------------------------------------------------------------
# Governance procedure wire types (m7.1.9 owns them; encoders ported here)
# ---------------------------------------------------------------------------


def enc_gov_action_id(g: GovActionId) -> bytes:
    """``EncCBOR GovActionId``: ``[txid, ix]`` (Procedures.hs:189-194)."""
    return _list_len(2) + enc_hash(g.tx_id) + enc_word(g.gov_action_ix)


def dec_gov_action_id(d: Decoder) -> GovActionId:
    """``DecCBOR GovActionId``: ``[TxId, Word16]``, ``RecD`` below version 12 (Procedures.hs:181-188)."""

    def body(d: Decoder) -> GovActionId:
        return GovActionId(dec_safe_hash(d), d.decode_word16())  # type: ignore[arg-type]

    return rec_d_below_12(d, "GovActionId", 2, body)


def enc_vote(v: Vote) -> bytes:
    """``EncCBOR Vote`` = ``encodeEnum`` (``encodeInt . fromEnum``, Procedures.hs:428-429)."""
    return _encode(lambda e: e.encode_int(int(v)))


def dec_vote(d: Decoder) -> Vote:
    """``DecCBOR Vote`` = ``decodeEnumBounded`` (Procedures.hs:425-426; Decoder.hs:701-708)."""
    n = d.decode_int()
    if not 0 <= n <= 2:
        d.fail(f"Failed to decode an Enum: {n} for TypeRep: Vote")
    return Vote(n)


def voter_key(v: Any) -> tuple[int, tuple[int, bytes] | bytes]:
    """Haskell's derived ``Ord Voter``: constructor order, then the credential or pool id.

    ``data Voter = CommitteeVoter !(Credential HotCommitteeRole) | DRepVoter !(Credential
    DRepRole) | StakePoolVoter !(KeyHash StakePool)`` (Procedures.hs:351-355); credentials
    compare script hashes first (``cred_ord``).
    """
    from vibe.cardano.ledger.core.state_codec import cred_ord
    from vibe.cardano.ledger.eras.conway.governance.procedures import (
        CommitteeVoter,
        DRepVoter,
    )

    if isinstance(v, CommitteeVoter):
        return (0, cred_ord(v.credential))
    if isinstance(v, DRepVoter):
        return (1, cred_ord(v.credential))
    return (2, bytes(v.pool_id))


def enc_voter(v: Any) -> bytes:
    """``EncCBOR Voter``: ``[0|1, hot]``, ``[2|3, drep]`` or ``[4, pool]`` (key hash, then
    script hash; Procedures.hs:394-406). The tag is an ``encodeWord8``.
    """
    from vibe.cardano.ledger.core.state_codec import cred_ord
    from vibe.cardano.ledger.eras.conway.governance.procedures import (
        CommitteeVoter,
        DRepVoter,
    )

    if isinstance(v, CommitteeVoter | DRepVoter):
        is_script, h = cred_ord(v.credential)
        base = 0 if isinstance(v, CommitteeVoter) else 2
        return _sum_head(2, base + (1 if is_script == 0 else 0)) + enc_hash(h)
    return _sum_head(2, 4) + enc_hash(bytes(v.pool_id))


def enc_voting_procedure(vp: Any) -> bytes:
    """``EncCBOR (VotingProcedure era)``: ``[vote, anchor / null]`` (``Rec``, Procedures.hs:514-519)."""
    return _list_len(2) + enc_vote(vp.vote) + enc_null_strict_maybe(vp.anchor, enc_anchor)


def enc_voting_procedures(vps: Any) -> bytes:
    """``EncCBOR (VotingProcedures era)``: ``encodeMap`` of voters to ``encodeMap`` of
    action ids to procedures (newtype-derived, Procedures.hs:431-435): keys ascending,
    variable length.
    """
    return enc_map(
        vps.procedures,
        enc_voter,
        lambda votes: enc_map(votes, enc_gov_action_id, enc_voting_procedure),
        voter_key,
    )


def enc_anchor(a: Anchor) -> bytes:
    """``EncCBOR Anchor``: ``[url, dataHash]``.

    vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:1012-1017.
    """

    def write(e: Encoder) -> None:
        e.encode_list_len(2)
        e.encode_string(a.url)
        e.encode_bytes(a.data_hash)

    return _encode(write)


def dec_anchor(d: Decoder) -> Anchor:
    """``DecCBOR Anchor``: ``[url, hash]``, ``RecD`` below version 12 (BaseTypes.hs:1003-1010).

    ``Url`` is ``textDecCBOR 128`` (BaseTypes.hs:679-686): text of at most 128 UTF-8
    bytes at the Conway versions.
    """

    def body(d: Decoder) -> Anchor:
        url = decode_text_size_n(d, _URL_LIMIT)
        return Anchor(url, dec_safe_hash(d))  # type: ignore[arg-type]

    return rec_d_below_12(d, "Anchor", 2, body)


def enc_constitution(c: Constitution) -> bytes:
    """``EncCBOR Constitution``: ``[anchor, scripthash / null]`` (Procedures.hs:1058-1063)."""
    return (
        _list_len(2)
        + enc_anchor(c.anchor)
        + enc_null_strict_maybe(c.guardrails_script_hash, enc_hash)
    )


def dec_constitution(d: Decoder) -> Constitution:
    """``DecCBOR Constitution``: ``[anchor, scripthash / null]``, ``RecD`` below 12 (Procedures.hs:1044-1056)."""

    def body(d: Decoder) -> Constitution:
        anchor = dec_anchor(d)
        return Constitution(anchor, decode_null_strict_maybe(d, dec_script_hash))

    return rec_d_below_12(d, "Constitution", 2, body)


def account_address_key(a: Any) -> tuple[int, tuple[int, bytes]]:
    """Haskell's derived ``Ord AccountAddress``: network, then the credential.

    ``data AccountAddress = AccountAddress !Network !AccountId`` with ``Network`` =
    ``Testnet | Mainnet`` (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Address.hs:183-191).
    """
    return (a.network_id, cred_ord(a.account_id.credential))


def enc_account_address(a: Any) -> bytes:
    """``EncCBOR AccountAddress``: the bytes of the owner's ``serialise_account_address`` (m7.1.4)."""
    from vibe.cardano.ledger.core.address import serialise_account_address

    raw = serialise_account_address(a)
    return _encode(lambda e: e.encode_bytes(raw))


def enc_prot_ver(pv: Any) -> bytes:
    """``EncCBOR ProtVer`` (owner m7.4.1); the procedures placeholder is ``(major, minor)``."""
    from vibe.cardano.ledger.core.base_types import ProtVer

    if isinstance(pv, tuple):
        pv = ProtVer(*pv)
    return pv.to_cbor()


def enc_gov_action(ga: GovAction) -> bytes:
    """``EncCBOR (GovAction era)``: ``Sum`` with tags 0-6 (Procedures.hs:987-1006)."""
    gid = enc_null_strict_maybe
    if isinstance(ga, ParameterChange):
        return (
            _sum_head(4, 0)
            + gid(ga.prev_gov_action_id, enc_gov_action_id)
            + enc_pparams_update(ga.pparams_update)
            + gid(ga.guardrails_script_hash, enc_hash)
        )
    if isinstance(ga, HardForkInitiation):
        return (
            _sum_head(3, 1)
            + gid(ga.prev_gov_action_id, enc_gov_action_id)
            + enc_prot_ver(ga.protocol_version)
        )
    if isinstance(ga, TreasuryWithdrawals):
        return (
            _sum_head(3, 2)
            + enc_map(ga.withdrawals, enc_account_address, enc_coin, account_address_key)
            + gid(ga.guardrails_script_hash, enc_hash)
        )
    if isinstance(ga, NoConfidence):
        return _sum_head(2, 3) + gid(ga.prev_gov_action_id, enc_gov_action_id)
    if isinstance(ga, UpdateCommittee):
        return (
            _sum_head(5, 4)
            + gid(ga.prev_gov_action_id, enc_gov_action_id)
            + enc_set(ga.members_to_remove, enc_credential, cred_ord)
            + enc_map(ga.members_to_add, enc_credential, enc_word, cred_ord)
            + enc_unit_interval(ga.threshold)
        )
    if isinstance(ga, NewConstitution):
        return (
            _sum_head(3, 5)
            + gid(ga.prev_gov_action_id, enc_gov_action_id)
            + enc_constitution(ga.constitution)
        )
    if isinstance(ga, InfoAction):
        return _sum_head(1, 6)
    raise TypeError(f"not a GovAction: {ga!r}")


def enc_proposal_procedure(pp: ProposalProcedure) -> bytes:
    """``EncCBOR (ProposalProcedure era)``: ``[deposit, returnAddr, govAction, anchor]``.

    Procedures.hs:582-589.
    """
    return (
        _list_len(4)
        + enc_coin(pp.deposit)
        + enc_account_address(pp.return_addr)
        + enc_gov_action(pp.gov_action)
        + enc_anchor(pp.anchor)
    )


def dec_proposal_procedure(d: Decoder) -> ProposalProcedure:
    """``DecCBOR (ProposalProcedure era)``: the contract's ``decode_proposal_procedure``.

    m7.1.9's decoder (procedures.py; Procedures.hs:567-580), read on ``d`` at its version.
    """
    from vibe.cardano.ledger.eras.conway.governance.procedures import decode_proposal_procedure

    return decode_proposal_procedure(d)


# ---------------------------------------------------------------------------
# Protocol parameters (m7.4.2)
# ---------------------------------------------------------------------------


def enc_pparams(pp: Any) -> bytes:
    """``EncCBOR (PParams ConwayEra)``: the owner's ``ConwayPParams.to_cbor`` (m7.4.2)."""
    return pp.to_cbor()


def dec_pparams(d: Decoder) -> Any:
    """``DecCBOR (PParams ConwayEra)``: the owner's ``ConwayPParams.decode`` (m7.4.2)."""
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams

    return ConwayPParams.decode(d)


def enc_pparams_update(ppu: Any) -> bytes:
    """``EncCBOR (PParamsUpdate ConwayEra)``: the owner's ``PParamsUpdate.to_cbor`` (m7.4.2)."""
    return ppu.to_cbor()
