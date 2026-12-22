"""CBOR codecs for the era-independent ledger-state records (``Cardano.Ledger.State.*``).

The records are the contracts in ``ledger.core.state``; contracts may not import
implementations, so their codecs live here. Each ``dec_*`` mirrors the Haskell
``DecCBOR``/``DecShareCBOR`` instance (same length checks, same collection decoders,
so the same inputs are rejected) and each ``enc_*`` mirrors ``EncCBOR`` byte for byte
(map and set entries in Haskell ``Ord``, definite/indefinite lengths by version).

``Interns`` is ``Cardano.Ledger.Binary.Decoding.Sharing``'s ``Interns``: credentials
and pool ids decoded once are shared by every later occurrence, which is what keeps a
decoded ledger state small.

Interim pieces, each marked where it is used and replaced when its owner lands:

* ``dec_credential`` / ``dec_ptr``: m7.1.4 owns ``decode_credential`` (still a stub);
* hash fields are decoded with ``decode_fixed_sized`` (``decodeHash``'s length check).

Haskell: vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/
(``CertState.hs``, ``StakePool.hs``, ``SnapShots.hs``, ``PoolDistr.hs``, ``Stake.hs``,
``ChainAccount.hs``, ``LeiosCommittee.hs``), ``Credential.hs``, ``DRep.hs``,
``BaseTypes.hs``.
"""

from __future__ import annotations

import struct
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv6Address
from typing import Any, TypeVar

from vibe.cardano.binary.decoder import (
    VersionedDecoder,
    decode_map,
    decode_map_by_key,
    decode_null_strict_maybe,
    decode_rational,
    decode_rec_d,
    decode_record_named,
    decode_record_sum,
    decode_seq,
    decode_set,
    decode_strict_maybe,
    decode_vmap,
)
from vibe.cardano.binary.decoding import TokenType
from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.address import AccountAddress, AccountId
from vibe.cardano.ledger.core.base_types import (
    BlocksMade,
    DnsName,
    NonZero,
    Port,
    UnitInterval,
    Url,
    unsafe_non_zero,
)
from vibe.cardano.ledger.core.coin import Coin, CompactCoin, DeltaCoin
from vibe.cardano.ledger.core.credential import Credential, KeyHashObj, Ptr, ScriptHashObj
from vibe.cardano.ledger.core.keys import (
    GenDelegPair,
    GenDelegs,
    KeyHash,
    ScriptHash,
    VRFVerKeyHash,
)
from vibe.cardano.ledger.core.state.cert_state import (
    CommitteeHotCredential,
    CommitteeMemberResigned,
    CommitteeState,
    DState,
    FutureGenDeleg,
    InstantaneousRewards,
    PState,
)
from vibe.cardano.ledger.core.state.chain_account import ChainAccountState
from vibe.cardano.ledger.core.state.leios_committee import LeiosCommittee, LeiosSeat
from vibe.cardano.ledger.core.state.pool_distr import IndividualPoolStake, PoolDistr
from vibe.cardano.ledger.core.state.snapshots import (
    GoSnapShot,
    MarkSnapShot,
    SetSnapShot,
    SnapShot,
    SnapShots,
    StakePoolSnapShot,
)
from vibe.cardano.ledger.core.state.stake import ActiveStake, StakeWithDelegation
from vibe.cardano.ledger.core.state.stake_pool import (
    BlsKey,
    BlsKeyState,
    MultiHostName,
    PoolMetadata,
    SingleHostAddr,
    SingleHostName,
    StakePoolParams,
    StakePoolRelay,
    StakePoolState,
)
from vibe.cardano.ledger.eras.conway.governance.procedures import Anchor
from vibe.cardano.ledger.eras.conway.tx_cert import (
    DRep,
    DRepAlwaysAbstain,
    DRepAlwaysNoConfidence,
    DRepKeyHash,
    DRepScriptHash,
)

__all__ = [
    "Interns",
    "cred_ord",
]

A = TypeVar("A")
D = VersionedDecoder

_HASH28 = 28
_HASH32 = 32
_V9 = 9
_V12 = 12
_NON_ZERO_FAIL = "Encountered zero while trying to construct a NonZero value"
_BLS_VK_SIZE = 96  # CompressedPointSize Curve2 (MinSig verification key)
_BLS_POP_SIZE = 48  # CompressedPointSize Curve1 (MinSig proof of possession)


# ---------------------------------------------------------------------------
# Sharing (Cardano.Ledger.Binary.Decoding.Sharing)
# ---------------------------------------------------------------------------


class Interns:
    """One shared object per distinct credential / pool id seen while decoding.

    ``store`` (a ``vibe.cardano.ledger.state_store.StateStore``) is where the large
    credential maps and delegator sets go: with one, the decoders stream those entries
    into it instead of building them in memory (decision A3, VNODE-18). Their keys are
    then not interned (the objects are not kept).
    """

    __slots__ = ("_creds", "_hashes", "store")

    def __init__(self, store: Any = None) -> None:
        self._creds: dict[Credential, Credential] = {}
        self._hashes: dict[bytes, bytes] = {}
        self.store = store

    def cred(self, c: Credential) -> Credential:
        return self._creds.setdefault(c, c)

    def hash(self, h: bytes) -> bytes:
        return self._hashes.setdefault(h, h)


def cred_ord(c: Credential) -> tuple[int, bytes]:
    """Haskell ``Ord (Credential kr)``: ``ScriptHashObj`` before ``KeyHashObj`` (Credential.hs:79-86)."""
    if isinstance(c, ScriptHashObj):
        return (0, c.script_hash)
    return (1, c.key_hash)


# ---------------------------------------------------------------------------
# Primitives
# ---------------------------------------------------------------------------


def dec_hash(d: D, size: int) -> bytes:
    """``decCBOR @(Hash h a)``: bytes of exactly the digest size."""
    return d.decode_fixed_sized(size)


def dec_key_hash(d: D, ix: Interns | None = None) -> KeyHash:
    h = d.decode_fixed_sized(_HASH28)
    return KeyHash(ix.hash(h) if ix is not None else h)


def enc_bytes(e: Enc, b: bytes) -> None:
    e.bytes_(b)


def dec_coin(d: D) -> Coin:
    """``Coin . toInteger <$> decodeWord64`` (Coin.hs:107-112)."""
    return Coin(d.decode_word64())


def enc_coin(e: Enc, c: Coin) -> None:
    e.integer(c.un_coin)


def dec_compact_coin(d: D) -> CompactCoin:
    """``CompactCoin <$> decCBOR @Word64`` (Coin.hs:170-175)."""
    return CompactCoin(d.decode_word64())


def enc_compact_coin(e: Enc, c: CompactCoin) -> None:
    e.word(c.un_compact_coin)


def dec_non_zero_compact_coin(d: D) -> NonZero[CompactCoin]:
    """``decCBOR >>= nonZeroM`` at ``CompactForm Coin`` (NonZero.hs:102-103)."""
    w = d.decode_word64()
    if w == 0:
        d.fail(_NON_ZERO_FAIL)
    return unsafe_non_zero(CompactCoin(w))


def dec_non_zero_coin(d: D) -> NonZero[Coin]:
    w = d.decode_word64()
    if w == 0:
        d.fail(_NON_ZERO_FAIL)
    return unsafe_non_zero(Coin(w))


def dec_delta_coin(d: D) -> DeltaCoin:
    return DeltaCoin(d.decode_integer())


def _slice(d: D) -> bytes:
    """The bytes of the next complete term (to hand to a base-type ``from_cbor``)."""
    return d.with_slice(lambda d: d.decode_term())[1]


def dec_unit_interval(d: D) -> UnitInterval:
    return UnitInterval.from_cbor(_slice(d), d.version)


def enc_unit_interval(e: Enc, u: UnitInterval) -> None:
    e.raw(u.to_cbor())


def dec_url(d: D) -> Url:
    return Url.from_cbor(_slice(d), d.version)


def enc_url(e: Enc, u: Url) -> None:
    e.text(u.text)


def dec_blocks_made(d: D) -> BlocksMade:
    return BlocksMade.from_cbor(_slice(d), d.version)


def enc_blocks_made(e: Enc, b: BlocksMade) -> None:
    e.raw(b.to_cbor(e.version))


# ---------------------------------------------------------------------------
# Credentials, pointers, DReps, anchors
# ---------------------------------------------------------------------------


def dec_credential(d: D, ix: Interns | None = None) -> Credential:
    """``DecCBOR (Credential kr)``: ``[0, keyhash]`` / ``[1, scripthash]`` (Credential.hs:327-344).

    Interim: m7.1.4 owns ``ledger.core.credential.decode_credential``.
    """

    def body(d: D, tag: int) -> tuple[int, Credential]:
        if tag == 0:
            return 2, KeyHashObj(KeyHash(d.decode_fixed_sized(_HASH28)))
        if tag == 1:
            return 2, ScriptHashObj(ScriptHash(d.decode_fixed_sized(_HASH28)))
        d.fail(f"Unexpected tag {tag} for Credential")

    c = decode_record_sum(d, "Credential", body)
    return ix.cred(c) if ix is not None else c


def dec_credential_key(d: D) -> bytes:
    """``dec_credential`` straight to the store key (``state_store.rows.cred_key``).

    Same checks as ``dec_credential`` (Credential.hs:327-344); the result is the
    ``MemPack`` bytes, tag 0 for a script hash and 1 for a key hash (Haskell ``Ord``).
    """

    def body(d: D, tag: int) -> tuple[int, bytes]:
        if tag == 0:
            return 2, b"\x01" + d.decode_fixed_sized(_HASH28)
        if tag == 1:
            return 2, b"\x00" + d.decode_fixed_sized(_HASH28)
        d.fail(f"Unexpected tag {tag} for Credential")

    return decode_record_sum(d, "Credential", body)


def enc_credential(e: Enc, c: Credential) -> None:
    """``EncCBOR (Credential kr)`` (Credential.hs:322-325)."""
    e.list_len(2)
    if isinstance(c, KeyHashObj):
        e.word(0)
        e.bytes_(c.key_hash)
    else:
        e.word(1)
        e.bytes_(c.script_hash)


def dec_ptr(d: D) -> Ptr:
    """``DecCBOR Ptr`` via ``CBORGroup``: ``[slot, txIx, certIx]`` (Credential.hs:360-364).

    From v9 the fields are ``Word32``/``Word16``/``Word16``; below, ``Word64``s
    normalised by ``mkPtrNormalized`` (all zero when any field overflows).
    """

    def body(d: D) -> Ptr:
        if d.version >= _V9:
            return Ptr(d.decode_word32(), d.decode_word16(), d.decode_word16())
        s, t, c = d.decode_word64(), d.decode_word64(), d.decode_word64()
        if s >= 2**32 or t >= 2**16 or c >= 2**16:
            return Ptr(0, 0, 0)
        return Ptr(s, t, c)

    return decode_record_named(d, "Ptr", lambda _p: 3, body)


def enc_ptr(e: Enc, p: Ptr) -> None:
    e.list_len(3)
    e.word(p.slot_no)
    e.word(p.tx_ix)
    e.word(p.cert_ix)


def ptr_ord(p: Ptr) -> tuple[int, int, int]:
    return (p.slot_no, p.tx_ix, p.cert_ix)


def dec_drep(d: D, ix: Interns | None = None) -> DRep:
    """``DecCBOR DRep`` (DRep.hs:85-104): tags 0 key hash, 1 script hash, 2 abstain, 3 no confidence."""

    def body(d: D, tag: int) -> tuple[int, DRep]:
        if tag == 0:
            return 2, DRepKeyHash(KeyHash(d.decode_fixed_sized(_HASH28)))
        if tag == 1:
            return 2, DRepScriptHash(ScriptHash(d.decode_fixed_sized(_HASH28)))
        if tag == 2:
            return 1, DRepAlwaysAbstain()
        if tag == 3:
            return 1, DRepAlwaysNoConfidence()
        d.fail(f"Unexpected tag {tag} for DRep")

    return decode_record_sum(d, "DRep", body)


def enc_drep(e: Enc, x: DRep) -> None:
    if isinstance(x, DRepKeyHash):
        e.list_len(2)
        e.word(0)
        e.bytes_(x.key_hash)
    elif isinstance(x, DRepScriptHash):
        e.list_len(2)
        e.word(1)
        e.bytes_(x.script_hash)
    elif isinstance(x, DRepAlwaysAbstain):
        e.list_len(1)
        e.word(2)
    else:
        e.list_len(1)
        e.word(3)


def dec_anchor(d: D) -> Anchor:
    """``DecCBOR Anchor`` (BaseTypes.hs:1003-1011): from version 12 ``decodeRecordNamed
    "Anchor" (const 2)``; below it ``RecD Anchor <! From <! From``, which rejects an
    indefinite-length array (``decode_rec_d``).
    """

    def body(d: D) -> Anchor:
        url = dec_url(d)
        return Anchor(url.text, d.decode_fixed_sized(_HASH32))  # type: ignore[arg-type]

    if d.version >= 12:
        return decode_record_named(d, "Anchor", lambda _a: 2, body)
    return decode_rec_d(d, 2, body)


def enc_anchor(e: Enc, a: Anchor) -> None:
    e.list_len(2)
    e.text(a.url)
    e.bytes_(bytes(a.data_hash))


# ---------------------------------------------------------------------------
# Account addresses (Address.hs:306-316, 906-955)
# ---------------------------------------------------------------------------


def dec_account_address(d: D) -> AccountAddress:
    """``fromCborAccountAddress``: header ``111x 000n`` then a 28-byte hash, nothing more."""
    raw = d.decode_bytes()
    if not raw:
        d.fail("Not enough bytes for decoding Header")
    header = raw[0]
    if header & 0b11101110 != 0b11100000:
        d.fail(f"Invalid header for the account address: {header}")
    if len(raw) != 1 + _HASH28:
        d.fail(f"AccountAddress: expected {1 + _HASH28} bytes, got {len(raw)}")
    h = raw[1:]
    cred: Credential = ScriptHashObj(ScriptHash(h)) if header & 0x10 else KeyHashObj(KeyHash(h))
    return AccountAddress(header & 1, AccountId(cred))


def enc_account_address(e: Enc, a: AccountAddress) -> None:
    cred = a.account_id.credential
    header = 0xE0 | (a.network_id & 1)
    if isinstance(cred, ScriptHashObj):
        header |= 0x10
        h = cred.script_hash
    else:
        h = cred.key_hash
    e.bytes_(bytes([header]) + h)


def dec_account_id(d: D, ix: Interns | None = None) -> AccountId:
    """``AccountId`` is a newtype over the staking credential (Address.hs:189-191)."""
    return AccountId(dec_credential(d, ix))


def enc_account_id(e: Enc, a: AccountId) -> None:
    enc_credential(e, a.credential)


# ---------------------------------------------------------------------------
# Stake pools (State/StakePool.hs)
# ---------------------------------------------------------------------------


def _dec_bls_point(d: D, size: int, group: str) -> bytes:
    """``rawDecodeFixedSized`` of a BLS point: uncompress (group-checked), reject infinity.

    vendor/cardano-base-leios/cardano-crypto-class/src/Cardano/Crypto/DSIGN/BLS12381/Internal.hs:403-412, 564-577.
    """
    import pyblst

    raw = d.decode_bytes()
    if len(raw) != size:
        d.fail(f"decodeFixedSized: expected {size} bytes, got {len(raw)}")
    element = pyblst.BlstP2Element() if group == "G2" else pyblst.BlstP1Element()
    try:
        element.uncompress(raw)
    except Exception as err:  # pyblst raises on a bad encoding or subgroup
        d.fail(f"BLS point: {err}")
    if raw[0] & 0x40:  # compressed infinity flag
        d.fail("infinity point")
    return raw


def dec_bls_key(d: D) -> BlsKey:
    """``DecCBOR BlsKey``: ``[vkey, proof_of_possession]`` (StakePool.hs:523-527)."""

    def body(d: D) -> BlsKey:
        vk = _dec_bls_point(d, _BLS_VK_SIZE, "G2")
        pop = _dec_bls_point(d, _BLS_POP_SIZE, "G1")
        return BlsKey(vk, pop)

    return decode_record_named(d, "BlsKey", lambda _b: 2, body)


def enc_bls_key(e: Enc, k: BlsKey) -> None:
    e.list_len(2)
    e.bytes_(k.bls_pub_key)
    e.bytes_(k.bls_possession_proof)


def dec_bls_key_state(d: D) -> BlsKeyState:
    """``RecD BlsKeyState <! From <! From`` (StakePool.hs:551-556): definite length only."""

    def body(d: D) -> BlsKeyState:
        return BlsKeyState(dec_bls_key(d), d.decode_word64())

    return decode_rec_d(d, 2, body)


def enc_bls_key_state(e: Enc, k: BlsKeyState) -> None:
    e.list_len(2)
    enc_bls_key(e, k.bks_key)
    e.word(k.bks_registered_in)


def dec_pool_metadata(d: D) -> PoolMetadata:
    """``DecCBOR PoolMetadata`` (StakePool.hs:668-670): ``[url, hash bytes]``."""

    def body(d: D) -> PoolMetadata:
        return PoolMetadata(dec_url(d), d.decode_byte_array())

    return decode_record_named(d, "PoolMetadata", lambda _m: 2, body)


def enc_pool_metadata(e: Enc, m: PoolMetadata) -> None:
    e.list_len(2)
    enc_url(e, m.pm_url)
    e.bytes_(m.pm_hash)


def _dec_ipv4(d: D) -> IPv4Address:
    """``decodeIPv4``: 4 bytes, big-endian ``Word32``, no leftover (DecCBOR.hs:244-247)."""
    b = d.decode_bytes()
    if len(b) != 4:
        d.fail("decodeIPv4: not enough bytes" if len(b) < 4 else "decodeIPv4: leftover bytes")
    return IPv4Address(b)


def _dec_ipv6(d: D) -> IPv6Address:
    """``decodeIPv6``: four little-endian ``Word32``, most significant first (DecCBOR.hs:249-261)."""
    b = d.decode_bytes()
    if len(b) != 16:
        d.fail("decodeIPv6: not enough bytes" if len(b) < 16 else "decodeIPv6: leftover bytes")
    w1, w2, w3, w4 = struct.unpack("<4I", b)
    return IPv6Address((w1 << 96) | (w2 << 64) | (w3 << 32) | w4)


def _enc_ipv6(e: Enc, ip: IPv6Address) -> None:
    n = int(ip)
    e.bytes_(
        struct.pack(
            "<4I",
            (n >> 96) & 0xFFFFFFFF,
            (n >> 64) & 0xFFFFFFFF,
            (n >> 32) & 0xFFFFFFFF,
            n & 0xFFFFFFFF,
        )
    )


def _dec_port(d: D) -> Port:
    return Port(d.decode_word16())


def _dec_dns(d: D) -> DnsName:
    return DnsName.from_cbor(_slice(d), d.version)


def dec_relay(d: D) -> StakePoolRelay:
    """``DecCBOR StakePoolRelay`` (StakePool.hs:441-458)."""

    def body(d: D, tag: int) -> tuple[int, StakePoolRelay]:
        if tag == 0:
            port = decode_null_strict_maybe(d, _dec_port)
            ipv4 = decode_null_strict_maybe(d, _dec_ipv4)
            ipv6 = decode_null_strict_maybe(d, _dec_ipv6)
            return 4, SingleHostAddr(port, ipv4, ipv6)
        if tag == 1:
            port = decode_null_strict_maybe(d, _dec_port)
            return 3, SingleHostName(port, _dec_dns(d))
        if tag == 2:
            return 2, MultiHostName(_dec_dns(d))
        d.fail(f"Invalid key: {tag}")

    return decode_record_sum(d, "StakePoolRelay", body)


def enc_relay(e: Enc, r: StakePoolRelay) -> None:
    """``EncCBOR StakePoolRelay`` (StakePool.hs:426-439)."""
    if isinstance(r, SingleHostAddr):
        e.list_len(4)
        e.word(0)
        e.null_maybe(r.port, lambda e, p: e.word(p.port))
        e.null_maybe(r.ipv4, lambda e, ip: e.bytes_(ip.packed))
        e.null_maybe(r.ipv6, _enc_ipv6)
    elif isinstance(r, SingleHostName):
        e.list_len(3)
        e.word(1)
        e.null_maybe(r.port, lambda e, p: e.word(p.port))
        e.text(r.dns_name.text)
    else:
        e.list_len(2)
        e.word(2)
        e.text(r.dns_name.text)


def dec_stake_pool_state(d: D, ix: Interns, pool_id: bytes | None = None) -> StakePoolState:
    """``DecShareCBOR StakePoolState``: an 11-field record (StakePool.hs:250-266).

    Every field but the delegators is a plain ``decCBOR``, so ``spsMetadata`` is the
    default ``StrictMaybe`` form ``[]`` / ``[metadata]`` (``decodeStrictMaybe``,
    vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/DecCBOR.hs:464-465),
    not the ``null`` form ``StakePoolParams`` uses (StakePool.hs:746).

    With a store in ``ix`` and the pool's id (the ``PState`` map key), the delegators
    stream into the store's ``pool_delegators`` rows of that pool.
    """

    def body(d: D) -> StakePoolState:
        return StakePoolState(
            sps_vrf=VRFVerKeyHash(d.decode_fixed_sized(_HASH32)),
            sps_bls_key=decode_strict_maybe(d, dec_bls_key_state),
            sps_pledge=dec_coin(d),
            sps_cost=dec_coin(d),
            sps_margin=dec_unit_interval(d),
            sps_account_id=dec_account_id(d, ix),
            sps_owners=decode_set(d, lambda d: dec_key_hash(d)),
            sps_relays=tuple(decode_seq(d, dec_relay)),
            sps_metadata=decode_strict_maybe(d, dec_pool_metadata),
            sps_deposit=dec_compact_coin(d),
            sps_delegators=_dec_delegators(d, ix, pool_id),
        )

    return decode_record_named(d, "StakePoolState", lambda _s: 11, body)


def _dec_delegators(d: D, ix: Interns, pool_id: bytes | None) -> Any:
    if ix.store is None or pool_id is None:
        return decode_set(d, lambda d: dec_credential(d, ix), key=cred_ord)
    from vibe.cardano.ledger.state_store.load import dec_set_into_store
    from vibe.cardano.ledger.state_store.rows import POOL_DELEGATORS

    return dec_set_into_store(d, ix.store, POOL_DELEGATORS, bytes(pool_id))


def enc_stake_pool_state(e: Enc, s: StakePoolState) -> None:
    """``EncCBOR StakePoolState`` (StakePool.hs:220-233): ``Rec`` of ``To`` fields.

    ``To (spsMetadata sps)`` is ``encodeStrictMaybe`` (EncCBOR.hs:315-316): ``[]`` / ``[x]``.
    """
    e.list_len(11)
    e.bytes_(s.sps_vrf)
    e.strict_maybe(s.sps_bls_key, enc_bls_key_state)
    enc_coin(e, s.sps_pledge)
    enc_coin(e, s.sps_cost)
    enc_unit_interval(e, s.sps_margin)
    enc_account_id(e, s.sps_account_id)
    e.set_(s.sps_owners, enc_bytes)
    e.seq(s.sps_relays, enc_relay)
    e.strict_maybe(s.sps_metadata, enc_pool_metadata)
    enc_compact_coin(e, s.sps_deposit)
    e.set_(s.sps_delegators, enc_credential, key=cred_ord)


def dec_stake_pool_params(d: D) -> StakePoolParams:
    """``DecCBOR StakePoolParams``: the flat record (StakePool.hs:727-760).

    From v12 a BLS key (or ``null``) may follow the VRF hash, making it 10 fields.
    """

    def body(d: D) -> tuple[int, StakePoolParams]:
        pool_id = dec_key_hash(d)
        vrf = VRFVerKeyHash(d.decode_fixed_sized(_HASH32))
        extra, bls = 0, None
        if d.version >= _V12:
            t = d.peek_token_type()
            if t in (TokenType.LIST_LEN, TokenType.LIST_LEN64, TokenType.LIST_LEN_INDEF):
                extra, bls = 1, dec_bls_key(d)
            elif t is TokenType.NULL:
                d.decode_null()
                extra = 1
        params = StakePoolParams(
            spp_id=pool_id,
            spp_vrf=vrf,
            spp_bls_key=bls,
            spp_pledge=dec_coin(d),
            spp_cost=dec_coin(d),
            spp_margin=dec_unit_interval(d),
            spp_account_address=dec_account_address(d),
            spp_owners=decode_set(d, lambda d: dec_key_hash(d)),
            spp_relays=tuple(decode_seq(d, dec_relay)),
            spp_metadata=decode_null_strict_maybe(d, dec_pool_metadata),
        )
        return 9 + extra, params

    return decode_record_named(d, "StakePoolParams", lambda r: r[0], body)[1]


def enc_stake_pool_params(e: Enc, p: StakePoolParams) -> None:
    """``EncCBOR StakePoolParams`` (StakePool.hs:686-725)."""
    bls = p.spp_bls_key if e.version >= _V12 else None
    e.list_len(10 if bls is not None else 9)
    e.bytes_(p.spp_id)
    e.bytes_(p.spp_vrf)
    if bls is not None:
        enc_bls_key(e, bls)
    enc_coin(e, p.spp_pledge)
    enc_coin(e, p.spp_cost)
    enc_unit_interval(e, p.spp_margin)
    enc_account_address(e, p.spp_account_address)
    e.set_(p.spp_owners, enc_bytes)
    e.seq(p.spp_relays, enc_relay)
    e.null_maybe(p.spp_metadata, enc_pool_metadata)


# ---------------------------------------------------------------------------
# PoolDistr (State/PoolDistr.hs:86-160)
# ---------------------------------------------------------------------------


def dec_individual_pool_stake(d: D) -> IndividualPoolStake:
    """``DecCBOR IndividualPoolStake``: length 3, or 4 with a BLS key; indefinite allowed."""
    n = d.decode_list_len_or_indef()
    stake = decode_rational(d)
    coin = dec_compact_coin(d)
    vrf = VRFVerKeyHash(d.decode_fixed_sized(_HASH32))
    bls: BlsKey | None = None
    if n == 3:
        pass
    elif n == 4:
        bls = decode_strict_maybe(d, dec_bls_key)
    elif n is not None:
        d.fail("Invalid length")
    elif not d.decode_break_or():
        bls = decode_strict_maybe(d, dec_bls_key)
        if not d.decode_break_or():
            d.fail("Expected break")
    return IndividualPoolStake(stake, coin, vrf, bls)


def enc_individual_pool_stake(e: Enc, s: IndividualPoolStake) -> None:
    e.list_len(3 if s.individual_pool_stake_bls is None else 4)
    e.rational(s.individual_pool_stake)
    enc_compact_coin(e, s.individual_total_pool_stake)
    e.bytes_(s.individual_pool_stake_vrf)
    if s.individual_pool_stake_bls is not None:
        e.strict_maybe(s.individual_pool_stake_bls, enc_bls_key)


def dec_pool_distr(d: D, ix: Interns | None = None) -> PoolDistr:
    """``RecD PoolDistr <! From <! From`` (PoolDistr.hs:151-156): definite length only."""

    def body(d: D) -> PoolDistr:
        m = decode_map(d, lambda d: dec_key_hash(d, ix), dec_individual_pool_stake)
        return PoolDistr(m, dec_non_zero_coin(d))

    return decode_rec_d(d, 2, body)


def enc_pool_distr(e: Enc, p: PoolDistr) -> None:
    e.list_len(2)
    e.map_(p.un_pool_distr, enc_bytes, enc_individual_pool_stake)
    enc_coin(e, p.pd_total_active_stake.un_non_zero)


# ---------------------------------------------------------------------------
# Stake and snapshots (State/Stake.hs, State/SnapShots.hs, State/LeiosCommittee)
# ---------------------------------------------------------------------------


def dec_stake_with_delegation(d: D, ix: Interns | None = None) -> StakeWithDelegation:
    """``DecCBOR StakeWithDelegation``: ``[nonzero compact coin, pool]`` (Stake.hs:119-122)."""

    def body(d: D) -> StakeWithDelegation:
        return StakeWithDelegation(dec_non_zero_compact_coin(d), dec_key_hash(d, ix))

    return decode_record_named(d, "SnapShot", lambda _s: 2, body)


def enc_stake_with_delegation(e: Enc, s: StakeWithDelegation) -> None:
    e.list_len(2)
    e.word(s.swd_stake.un_non_zero.un_compact_coin)
    e.bytes_(s.swd_delegation)


def dec_stake_pool_snap_shot(d: D, ix: Interns) -> StakePoolSnapShot:
    """``DecShareCBOR StakePoolSnapShot``: an 11-element record (SnapShots.hs:294-312)."""

    def body(d: D) -> StakePoolSnapShot:
        return StakePoolSnapShot(
            spss_stake=dec_compact_coin(d),
            spss_stake_ratio=decode_rational(d),
            spss_self_delegated_owners=decode_set(d, lambda d: dec_key_hash(d, ix)),
            spss_self_delegated_owners_stake=dec_coin(d),
            spss_vrf=VRFVerKeyHash(d.decode_fixed_sized(_HASH32)),
            spss_bls_key=decode_strict_maybe(d, dec_bls_key_state),
            spss_pledge=dec_coin(d),
            spss_cost=dec_coin(d),
            spss_margin=dec_unit_interval(d),
            spss_num_delegators=d.decode_int(),
            spss_account_id=dec_account_id(d, ix),
        )

    return decode_record_named(d, "StakePoolSnapShot", lambda _s: 11, body)


def enc_stake_pool_snap_shot(e: Enc, s: StakePoolSnapShot) -> None:
    """``EncCBOR StakePoolSnapShot`` (SnapShots.hs:280-292)."""
    e.list_len(11)
    enc_compact_coin(e, s.spss_stake)
    e.rational(s.spss_stake_ratio)
    e.set_(s.spss_self_delegated_owners, enc_bytes)
    enc_coin(e, s.spss_self_delegated_owners_stake)
    e.bytes_(s.spss_vrf)
    e.strict_maybe(s.spss_bls_key, enc_bls_key_state)
    enc_coin(e, s.spss_pledge)
    enc_coin(e, s.spss_cost)
    enc_unit_interval(e, s.spss_margin)
    e.integer(s.spss_num_delegators)
    enc_account_id(e, s.spss_account_id)


def sum_all_active_stake(active_stake: ActiveStake) -> NonZero[Coin]:
    """``sumAllActiveStake``: total of the stakes, 1 when it is 0 (Stake.hs:157-160)."""
    total = sum(
        s.swd_stake.un_non_zero.un_compact_coin for s in active_stake.un_active_stake.values()
    )
    return unsafe_non_zero(Coin(total if total != 0 else 1))


def mk_snap_shot(
    active_stake: ActiveStake, stake_pools: Mapping[KeyHash, StakePoolSnapShot]
) -> SnapShot:
    """``mkSnapShot`` (SnapShots.hs:589-596)."""
    return SnapShot(active_stake, sum_all_active_stake(active_stake), stake_pools)


def calculate_pool_distr_with(
    include_hash: Callable[[KeyHash], bool], snap_shot: SnapShot
) -> PoolDistr:
    """``calculatePoolDistr'`` (SnapShots.hs:650-667): pools with at least one delegator."""
    out: dict[KeyHash, IndividualPoolStake] = {}
    for pool_id, spss in snap_shot.ss_stake_pools_snap_shot.items():
        if not include_hash(pool_id) or spss.spss_num_delegators <= 0:
            continue
        out[pool_id] = IndividualPoolStake(
            spss.spss_stake_ratio,
            spss.spss_stake,
            spss.spss_vrf,
            None if spss.spss_bls_key is None else spss.spss_bls_key.bks_key,
        )
    return PoolDistr(out, snap_shot.ss_total_active_stake)


def calculate_pool_distr(snap_shot: SnapShot) -> PoolDistr:
    """``calculatePoolDistr = calculatePoolDistr' (const True)`` (SnapShots.hs:647-648)."""
    return calculate_pool_distr_with(lambda _k: True, snap_shot)


def _dec_active_stake(d: D, ix: Interns) -> ActiveStake:
    return ActiveStake(
        decode_vmap(
            d,
            lambda d: dec_credential(d, ix),
            lambda d: dec_stake_with_delegation(d, ix),
            key=cred_ord,
        )
    )


def _dec_pools_snap_shot(d: D, ix: Interns) -> dict[KeyHash, StakePoolSnapShot]:
    return decode_vmap(d, lambda d: dec_key_hash(d, ix), lambda d: dec_stake_pool_snap_shot(d, ix))


def dec_snap_shot(d: D, ix: Interns) -> SnapShot:
    """``DecShareCBOR SnapShot``: the 2-field form, or the pre-1.23 3-field form (SnapShots.hs:333-369)."""
    n = d.decode_list_len()
    if n == 2:
        active = _dec_active_stake(d, ix)
        return mk_snap_shot(active, _dec_pools_snap_shot(d, ix))
    if n == 3:
        active, pools = dec_snap_shot_old_fields(d, ix)
        return mk_snap_shot(ActiveStake(active), pools)
    d.fail(f"Expected 2 or 3 fields for SnapShot, got {n}")


def dec_snap_shot_old_fields(
    d: D, ix: Interns
) -> tuple[dict[Credential, StakeWithDelegation], dict[KeyHash, StakePoolSnapShot]]:
    """The pre-1.23 ``[Stake, Delegations, StakePoolsSnapShot]`` fields (SnapShots.hs:353-368)."""
    old_stake = decode_vmap(d, lambda d: dec_credential(d, ix), dec_compact_coin, key=cred_ord)
    old_delegs = decode_vmap(
        d, lambda d: dec_credential(d, ix), lambda d: dec_key_hash(d, ix), key=cred_ord
    )
    pools = _dec_pools_snap_shot(d, ix)
    active = {
        cred: StakeWithDelegation(unsafe_non_zero(cc), old_delegs[cred])
        for cred, cc in old_stake.items()
        if cred in old_delegs
    }
    return active, pools


def enc_snap_shot(e: Enc, s: SnapShot) -> None:
    e.list_len(2)
    e.map_(
        s.ss_active_stake.un_active_stake, enc_credential, enc_stake_with_delegation, key=cred_ord
    )
    e.map_(s.ss_stake_pools_snap_shot, enc_bytes, enc_stake_pool_snap_shot)


def dec_leios_committee(d: D) -> LeiosCommittee:
    """``DecCBOR LeiosCommittee``: a list of ``[weight, vkey / null]`` seats (DecCBOR.hs:739-745)."""

    def seat(d: D) -> LeiosSeat:
        def body(d: D) -> LeiosSeat:
            weight = decode_rational(d)
            vk = decode_strict_maybe(d, lambda d: _dec_bls_point(d, _BLS_VK_SIZE, "G2"))
            return LeiosSeat(weight, vk)

        return decode_record_named(d, "LeiosSeat", lambda _s: 2, body)

    from vibe.cardano.binary.decoder import decode_list

    return LeiosCommittee(tuple(decode_list(d, seat)))


def enc_leios_committee(e: Enc, c: LeiosCommittee) -> None:
    """``encCBOR . toList . leiosCommitteeSeats`` (EncCBOR.hs:487-496): a list (``encodeList``)."""

    def seat(e: Enc, s: LeiosSeat) -> None:
        e.list_len(2)
        e.rational(s.seat_weight)
        e.strict_maybe(s.seat_vkey, enc_bytes)

    e.list_(c.leios_committee_seats, seat)


def dec_snap_shots(d: D, ix: Interns) -> SnapShots:
    """``DecShareCBOR SnapShots`` (SnapShots.hs:552-563), recomputing the derived fields.

    With a store in ``ix`` (decision 1, M7.4.4c) each snapshot's active stake streams
    into a table of the store (``state_store.snapshots.dec_snap_shot_into_store``);
    the bytes accepted and rejected are the same.
    """
    if ix.store is not None:
        from vibe.cardano.ledger.state_store.snapshots import dec_snap_shot_into_store

        dec_one: Callable[[D, Interns], SnapShot] = dec_snap_shot_into_store
    else:
        dec_one = dec_snap_shot

    def mark(d: D) -> MarkSnapShot:
        return MarkSnapShot(dec_one(d, ix), d.decode_word64(), d.decode_word16())

    def set_(d: D) -> SetSnapShot:
        ss = dec_one(d, ix)
        return SetSnapShot(ss, calculate_pool_distr(ss), dec_leios_committee(d))

    def go(d: D) -> GoSnapShot:
        return GoSnapShot(dec_one(d, ix))

    def body(d: D) -> SnapShots:
        m = decode_record_named(d, "MarkSnapShot", lambda _m: 3, mark)
        s = decode_record_named(d, "SetSnapShot", lambda _s: 2, set_)
        g = decode_record_named(d, "GoSnapShot", lambda _g: 1, go)
        fee = dec_coin(d)
        return SnapShots(m, calculate_pool_distr(m.ms_snap_shot), s, g, fee)

    return decode_record_named(d, "SnapShots", lambda _s: 4, body)


def enc_snap_shots(e: Enc, s: SnapShots) -> None:
    """``EncCBOR SnapShots`` (SnapShots.hs:543-550): mark, set, go, fee."""
    e.list_len(4)
    e.list_len(3)
    enc_snap_shot(e, s.ss_stake_mark.ms_snap_shot)
    e.word(s.ss_stake_mark.ms_epoch_no)
    e.word(s.ss_stake_mark.ms_leios_committee_size)
    e.list_len(2)
    enc_snap_shot(e, s.ss_stake_set.ss_snap_shot)
    enc_leios_committee(e, s.ss_stake_set.ss_leios_committee)
    e.list_len(1)
    enc_snap_shot(e, s.ss_stake_go.gs_snap_shot)
    enc_coin(e, s.ss_fee)


# ---------------------------------------------------------------------------
# Chain account state (State/ChainAccount.hs:46-52)
# ---------------------------------------------------------------------------


def dec_chain_account_state(d: D) -> ChainAccountState:
    return decode_record_named(
        d, "ChainAccountState", lambda _c: 2, lambda d: ChainAccountState(dec_coin(d), dec_coin(d))
    )


def enc_chain_account_state(e: Enc, c: ChainAccountState) -> None:
    e.list_len(2)
    enc_coin(e, c.cas_treasury)
    enc_coin(e, c.cas_reserves)


# ---------------------------------------------------------------------------
# Certificate state pieces (State/CertState.hs)
# ---------------------------------------------------------------------------


def _dec_gen_deleg_pair(d: D) -> GenDelegPair:
    """``DecCBOR GenDelegPair``: ``[key hash, vrf hash]`` (Keys.hs:114-125)."""
    return decode_record_named(
        d,
        "GenDelegPair",
        lambda _g: 2,
        lambda d: GenDelegPair(dec_key_hash(d), VRFVerKeyHash(d.decode_fixed_sized(_HASH32))),
    )


def _enc_gen_deleg_pair(e: Enc, g: GenDelegPair) -> None:
    e.list_len(2)
    e.bytes_(g.key_hash)
    e.bytes_(g.vrf_hash)


def _dec_future_gen_deleg(d: D) -> FutureGenDeleg:
    return decode_record_named(
        d,
        "FutureGenDeleg",
        lambda _f: 2,
        lambda d: FutureGenDeleg(d.decode_word64(), dec_key_hash(d)),
    )


def _enc_future_gen_deleg(e: Enc, f: FutureGenDeleg) -> None:
    e.list_len(2)
    e.word(f.f_gen_deleg_slot)
    e.bytes_(f.f_gen_deleg_gen_key_hash)


def _dec_i_rewards(d: D, ix: Interns) -> InstantaneousRewards:
    """``DecShareCBOR InstantaneousRewards`` (CertState.hs:409-421)."""

    def body(d: D) -> InstantaneousRewards:
        r = decode_map(d, lambda d: dec_credential(d, ix), dec_coin, key=cred_ord)
        t = decode_map(d, lambda d: dec_credential(d, ix), dec_coin, key=cred_ord)
        return InstantaneousRewards(r, t, dec_delta_coin(d), dec_delta_coin(d))

    return decode_record_named(d, "InstantaneousRewards", lambda _i: 4, body)


def _enc_i_rewards(e: Enc, i: InstantaneousRewards) -> None:
    e.list_len(4)
    e.map_(i.ir_reserves, enc_credential, enc_coin, key=cred_ord)
    e.map_(i.ir_treasury, enc_credential, enc_coin, key=cred_ord)
    e.integer(i.delta_reserves.delta)
    e.integer(i.delta_treasury.delta)


def dec_dstate(d: D, ix: Interns, dec_accounts: Callable[[D, Interns], Any]) -> DState:
    """``DecShareCBOR DState`` (CertState.hs:204-215); the era supplies the accounts codec."""

    def body(d: D) -> DState:
        accounts = dec_accounts(d, ix)
        future = decode_map(d, _dec_future_gen_deleg, _dec_gen_deleg_pair)
        gen = GenDelegs(decode_map(d, lambda d: dec_key_hash(d), _dec_gen_deleg_pair))
        return DState(accounts, future, gen, _dec_i_rewards(d, ix))

    return decode_record_named(d, "DState", lambda _s: 4, body)


def enc_dstate(e: Enc, s: DState, enc_accounts: Callable[[Enc, Any], None]) -> None:
    e.list_len(4)
    enc_accounts(e, s.ds_accounts)
    e.map_(s.ds_future_gen_delegs, _enc_future_gen_deleg, _enc_gen_deleg_pair)
    e.map_(s.ds_gen_delegs.gen_delegs, enc_bytes, _enc_gen_deleg_pair)
    _enc_i_rewards(e, s.ds_i_rewards)


def dec_pstate(d: D, ix: Interns) -> PState:
    """``DecShareCBOR PState`` (CertState.hs:263-272)."""

    def body(d: D) -> PState:
        vrfs = decode_map(
            d,
            lambda d: VRFVerKeyHash(d.decode_fixed_sized(_HASH32)),
            _dec_non_zero_word64,
        )
        pools = decode_map_by_key(
            d, lambda d: dec_key_hash(d, ix), lambda d, k: dec_stake_pool_state(d, ix, k)
        )
        future = decode_map(d, lambda d: dec_key_hash(d, ix), dec_stake_pool_params)
        retiring = decode_map(d, lambda d: dec_key_hash(d, ix), lambda d: d.decode_word64())
        return PState(vrfs, pools, future, retiring)

    return decode_record_named(d, "PState", lambda _p: 4, body)


def _dec_non_zero_word64(d: D) -> NonZero[int]:
    w = d.decode_word64()
    if w == 0:
        d.fail(_NON_ZERO_FAIL)
    return unsafe_non_zero(w)


def enc_pstate(e: Enc, p: PState) -> None:
    e.list_len(4)
    e.map_(p.ps_vrf_key_hashes, enc_bytes, lambda e, n: e.word(n.un_non_zero))
    e.map_(p.ps_stake_pools, enc_bytes, enc_stake_pool_state)
    e.map_(p.ps_future_stake_pool_params, enc_bytes, enc_stake_pool_params)
    e.map_(p.ps_retiring, enc_bytes, lambda e, n: e.word(n))


def _dec_committee_authorization(
    d: D, ix: Interns
) -> CommitteeHotCredential | CommitteeMemberResigned:
    """``DecCBOR CommitteeAuthorization`` (CertState.hs:327-332)."""

    def body(d: D, tag: int) -> tuple[int, CommitteeHotCredential | CommitteeMemberResigned]:
        if tag == 0:
            return 2, CommitteeHotCredential(dec_credential(d, ix))
        if tag == 1:
            return 2, CommitteeMemberResigned(decode_strict_maybe(d, dec_anchor))
        d.fail(f"Unknown tag {tag} for CommitteeAuthorization")

    return decode_record_sum(d, "CommitteeAuthorization", body)


def _enc_committee_authorization(
    e: Enc, a: CommitteeHotCredential | CommitteeMemberResigned
) -> None:
    e.list_len(2)
    if isinstance(a, CommitteeHotCredential):
        e.word(0)
        enc_credential(e, a.hot_credential)
    else:
        e.word(1)
        e.strict_maybe(a.anchor, enc_anchor)


def dec_committee_state(d: D, ix: Interns) -> CommitteeState:
    """``CommitteeState <$> decCBOR``: a ``Map`` cold credential to authorization (CertState.hs:351-357)."""
    return CommitteeState(
        decode_map(
            d,
            lambda d: dec_credential(d, ix),
            lambda d: _dec_committee_authorization(d, ix),
            key=cred_ord,
        )
    )


def enc_committee_state(e: Enc, c: CommitteeState) -> None:
    e.map_(c.cs_committee_creds, enc_credential, _enc_committee_authorization, key=cred_ord)


# ---------------------------------------------------------------------------
# A term carried undecoded (a field owned by another module that has not landed)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class UndecodedTerm:
    """One well-formed CBOR term kept as bytes until its typed decoder lands.

    ``owner`` names the module that owns the type. Re-encoding writes the bytes back,
    so a state round-trips; nothing may read inside the term.
    """

    owner: str
    raw: bytes


def dec_undecoded(d: D, owner: str) -> UndecodedTerm:
    return UndecodedTerm(owner, _slice(d))


def enc_undecoded(e: Enc, t: UndecodedTerm) -> None:
    e.raw(t.raw)
