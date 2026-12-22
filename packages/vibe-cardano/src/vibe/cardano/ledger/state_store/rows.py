"""The store's tables: keys packed in Haskell ``Ord``, values as SQL columns.

Every key is a ``BLOB`` whose byte order (SQLite's ``BINARY`` collation is ``memcmp``)
is Haskell's ``Ord`` on the key, so ``ORDER BY key`` is ``Map.toAscList`` and the
encoders can stream a table straight into ``encodeMap``/``encodeSet``:

* ``Credential``: the ``MemPack`` layout, tag ``0`` for ``ScriptHashObj`` and ``1``
  for ``KeyHashObj``, then the 28 hash bytes
  (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Credential.hs:104-118).
  The derived ``Ord`` (:98-101) puts ``ScriptHashObj`` first, and a hash is a
  ``PackedBytes28`` of big-endian words compared word by word
  (vendor/cardano-base/cardano-crypto-class/src/Cardano/Crypto/PackedBytes/Internal.hs:91-98,
  122-127; ``Hash`` derives ``Ord`` at Hash/Class.hs:137-138), which is the byte order.
  The CBOR tags are the other way round (``[0, keyhash]``, ``[1, scripthash]``,
  Credential.hs:322-344), so CBOR bytes would NOT sort in ``Ord``; and the
  ``Storable`` layout (hash then tag, :120-130) would not either.
* ``Ptr``: slot (``Word32``), tx index and cert index (``Word16``) big-endian; the
  derived ``Ord`` (Credential.hs:258-260) compares them in that order.
* pool ids (``KeyHash``): the 28 hash bytes.

Coins are ``Word64`` but SQLite integers are signed 64-bit, so a coin is stored as
its two's-complement ``int64`` (``to_i64``/``to_u64``); no SQL arithmetic is done on
them. Values come back as the node's own record classes, field for field.
"""

from __future__ import annotations

import struct
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.core.credential import Credential, KeyHashObj, Ptr, ScriptHashObj
from vibe.cardano.ledger.core.keys import KeyHash, ScriptHash
from vibe.cardano.ledger.core.state_codec import cred_ord, ptr_ord
from vibe.cardano.ledger.eras.conway.governance.procedures import Anchor
from vibe.cardano.ledger.eras.conway.tx_cert import (
    DRep,
    DRepAlwaysAbstain,
    DRepAlwaysNoConfidence,
    DRepKeyHash,
    DRepScriptHash,
)

if TYPE_CHECKING:
    from vibe.cardano.ledger.state_store.store import StateStore

__all__ = [
    "ACCOUNTS",
    "DREPS",
    "DREP_DELEGATORS",
    "INSTANT_STAKE",
    "MAP_TABLES",
    "POOL_DELEGATORS",
    "PTRS",
    "PTR_STAKE",
    "SET_TABLES",
    "SHELLEY_ACCOUNTS",
    "MapTable",
    "SetTable",
    "cred_key",
    "key_cred",
    "pool_key_ord",
]

_U63 = 1 << 63
_U64 = 1 << 64
_PTR = struct.Struct(">IHH")


def to_i64(x: int) -> int:
    """A ``Word64`` as the signed 64-bit integer SQLite stores."""
    return x - _U64 if x >= _U63 else x


def to_u64(x: int) -> int:
    return x + _U64 if x < 0 else x


def cred_key(c: Credential) -> bytes:
    """``packByteString`` of a ``Credential``: memcmp order is Haskell ``Ord``."""
    if type(c) is KeyHashObj:
        return b"\x01" + c.key_hash
    return b"\x00" + c.script_hash  # type: ignore[union-attr]


def key_cred(b: bytes) -> Credential:
    if b[0] == 1:
        return KeyHashObj(KeyHash(b[1:]))
    return ScriptHashObj(ScriptHash(b[1:]))


def ptr_key(p: Ptr) -> bytes:
    return _PTR.pack(p.slot_no, p.tx_ix, p.cert_ix)


def key_ptr(b: bytes) -> Ptr:
    return Ptr(*_PTR.unpack(b))


def pool_key_ord(k: bytes) -> bytes:
    """Haskell ``Ord (KeyHash r)``: the hash bytes (see the module docstring)."""
    return k


def _identity_bytes(b: bytes) -> bytes:
    return bytes(b)


def _drep_blob(d: DRep | None) -> bytes | None:
    """``DRep`` as ``tag || hash``, tags as its CBOR (DRep.hs:85-104); order is irrelevant."""
    if d is None:
        return None
    if type(d) is DRepKeyHash:
        return b"\x00" + d.key_hash
    if type(d) is DRepScriptHash:
        return b"\x01" + d.script_hash
    if type(d) is DRepAlwaysAbstain:
        return b"\x02"
    return b"\x03"


_ABSTAIN = DRepAlwaysAbstain()
_NO_CONFIDENCE = DRepAlwaysNoConfidence()


def _blob_drep(b: bytes | None) -> DRep | None:
    if b is None:
        return None
    t = b[0]
    if t == 0:
        return DRepKeyHash(KeyHash(b[1:]))
    if t == 1:
        return DRepScriptHash(ScriptHash(b[1:]))
    return _ABSTAIN if t == 2 else _NO_CONFIDENCE


@dataclass(frozen=True, slots=True)
class SetTable:
    """A delegator relation: one ``StateSet`` per owner, rows ``(owner, member)``."""

    name: str
    key_order: Callable[[Any], Any]
    member_blob: Callable[[Any], bytes]
    blob_member: Callable[[bytes], Any]

    def ddl(self) -> str:
        return (
            f"CREATE TABLE IF NOT EXISTS {self.name} (owner BLOB NOT NULL, member BLOB NOT NULL,"
            " PRIMARY KEY (owner, member)) WITHOUT ROWID"
        )


@dataclass(frozen=True, slots=True)
class MapTable:
    """One ``StateMap`` table: ``key BLOB PRIMARY KEY`` plus the value's columns.

    ``nested`` names the relation holding a set field of the value (a DRep's
    delegators); ``nested_set`` reads that field off a value, ``from_row`` puts a
    store view back into it.
    """

    name: str
    columns: tuple[str, ...]
    key_order: Callable[[Any], Any]
    key_blob: Callable[[Any], bytes]
    blob_key: Callable[[bytes], Any]
    to_row: Callable[[Any], tuple[Any, ...]]
    from_row: Callable[[StateStore, bytes, tuple[Any, ...]], Any]
    nested: SetTable | None = None
    nested_set: Callable[[Any], Any] | None = None

    def ddl(self) -> str:
        cols = "".join(f", {c}" for c in self.columns)
        return f"CREATE TABLE IF NOT EXISTS {self.name} (key BLOB PRIMARY KEY{cols}) WITHOUT ROWID"


# -- Conway accounts (Account.hs:92-172) -------------------------------------------------


def _account_row(s: Any) -> tuple[Any, ...]:
    return (
        to_i64(s.balance.un_compact_coin),
        to_i64(s.deposit.un_compact_coin),
        s.stake_pool_delegation,
        _drep_blob(s.drep_delegation),
    )


def _account_value(_store: StateStore, _k: bytes, r: tuple[Any, ...]) -> Any:
    from vibe.cardano.ledger.eras.conway.state.account import ConwayAccountState

    return ConwayAccountState(
        CompactCoin(to_u64(r[0])),
        CompactCoin(to_u64(r[1])),
        None if r[2] is None else KeyHash(r[2]),
        _blob_drep(r[3]),
    )


ACCOUNTS = MapTable(
    "conway_accounts",
    ("balance INTEGER NOT NULL", "deposit INTEGER NOT NULL", "pool BLOB", "drep BLOB"),
    cred_ord,
    cred_key,
    key_cred,
    _account_row,
    _account_value,
)

# -- Shelley accounts and the pointer index (Shelley/State/Account.hs:42-124) -----------


def _shelley_account_row(s: Any) -> tuple[Any, ...]:
    return (
        ptr_key(s.ptr),
        to_i64(s.balance.un_compact_coin),
        to_i64(s.deposit.un_compact_coin),
        s.stake_pool_delegation,
    )


def _shelley_account_value(_store: StateStore, _k: bytes, r: tuple[Any, ...]) -> Any:
    from vibe.cardano.ledger.eras.shelley.state import ShelleyAccountState

    return ShelleyAccountState(
        key_ptr(r[0]),
        CompactCoin(to_u64(r[1])),
        CompactCoin(to_u64(r[2])),
        None if r[3] is None else KeyHash(r[3]),
    )


SHELLEY_ACCOUNTS = MapTable(
    "shelley_accounts",
    ("ptr BLOB NOT NULL", "balance INTEGER NOT NULL", "deposit INTEGER NOT NULL", "pool BLOB"),
    cred_ord,
    cred_key,
    key_cred,
    _shelley_account_row,
    _shelley_account_value,
)

PTRS = MapTable(
    "ptrs",
    ("cred BLOB NOT NULL",),
    ptr_ord,
    ptr_key,
    key_ptr,
    lambda c: (cred_key(c),),
    lambda _s, _k, r: key_cred(r[0]),
)

# -- Instant stake (Conway/State/Stake.hs:45-63, Shelley/State/Stake.hs:57-78) ---------


def _coin_row(c: CompactCoin) -> tuple[int]:
    return (to_i64(c.un_compact_coin),)


def _coin_value(_s: StateStore, _k: bytes, r: tuple[Any, ...]) -> CompactCoin:
    return CompactCoin(to_u64(r[0]))


INSTANT_STAKE = MapTable(
    "instant_stake",
    ("coin INTEGER NOT NULL",),
    cred_ord,
    cred_key,
    key_cred,
    _coin_row,
    _coin_value,
)

PTR_STAKE = MapTable(
    "ptr_stake",
    ("coin INTEGER NOT NULL",),
    ptr_ord,
    ptr_key,
    key_ptr,
    _coin_row,
    _coin_value,
)

# -- Delegator sets (StakePool.hs:162-185 spsDelegators; DRep.hs:166-172 drepDelegs) ---

POOL_DELEGATORS = SetTable("pool_delegators", cred_ord, cred_key, key_cred)
DREP_DELEGATORS = SetTable("drep_delegators", cred_ord, cred_key, key_cred)

# -- DReps (VState.hs:56-60, DRep.hs:166-200) -------------------------------------------


def _drep_row(s: Any) -> tuple[Any, ...]:
    a = s.drep_anchor
    return (
        s.drep_expiry,
        None if a is None else a.url,
        None if a is None else bytes(a.data_hash),
        to_i64(s.drep_deposit.un_compact_coin),
    )


def _drep_value(store: StateStore, k: bytes, r: tuple[Any, ...]) -> Any:
    from vibe.cardano.ledger.eras.conway.state.vstate import DRepState

    return DRepState(
        r[0],
        None if r[1] is None else Anchor(r[1], r[2]),
        CompactCoin(to_u64(r[3])),
        store.anchor_set(DREP_DELEGATORS, k),
    )


DREPS = MapTable(
    "dreps",
    (
        "expiry INTEGER NOT NULL",
        "anchor_url TEXT",
        "anchor_hash BLOB",
        "deposit INTEGER NOT NULL",
    ),
    cred_ord,
    cred_key,
    key_cred,
    _drep_row,
    _drep_value,
    nested=DREP_DELEGATORS,
    nested_set=lambda s: s.drep_delegs,
)

MAP_TABLES: tuple[MapTable, ...] = (
    ACCOUNTS,
    SHELLEY_ACCOUNTS,
    PTRS,
    INSTANT_STAKE,
    PTR_STAKE,
    DREPS,
)
SET_TABLES: tuple[SetTable, ...] = (POOL_DELEGATORS, DREP_DELEGATORS)
