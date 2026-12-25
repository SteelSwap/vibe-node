"""``TestBlock`` with a one-token UTxO payload: the LedgerDB storage tests' mock ledger.

A port of the block type, ledger and generators the Haskell LedgerDB state
machine test uses:

* ``Test.Util.TestBlock`` (vendor/ouroboros-consensus/ouroboros-consensus/src/unstable-consensus-testlib/Test/Util/TestBlock.hs):
  ``TestHash`` (:214-236), ``TestBlockWith`` (:251-262),
  ``firstBlockWithPayload`` (:275-281), ``successorBlockWithPayload``
  (:288-295), ``getHeaderFields`` (:344-348), ``headerPrevHash`` (:362-366),
  ``applyBlockLedgerResultWithValidation`` (:581-597), ``getBlockKeySets``
  (:606), ``getTip`` (:678-679);
* ``Test.Ouroboros.Storage.LedgerDB.StateMachine.TestBlock``
  (vendor/ouroboros-consensus/ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage/LedgerDB/StateMachine/TestBlock.hs):
  ``Tx``, ``Token``, ``TxErr``, ``applyPayload``, ``genesis``, ``genBlocks``,
  ``genBlock``.

Each block consumes the token of the point it extends and produces the token
of its own point, so a chain of generated blocks is always valid and the
tables hold exactly one entry, the tip's token. The ledger state (without
tables) is the last applied point and the set of every token ever created
(``utxhist``), which makes a replayed token an error.

Only the ledger rules are ported: the Haskell test runs ``ExtLedgerState``,
whose BFT header check never fails on these generated chains either.
Hashes are the 8-byte big-endian words of ``TestHash``'s path, newest first.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any

from vibe.cardano.network.block import (
    ORIGIN,
    HeaderFields,
    Origin,
    Point,
    PointOrOrigin,
)
from vibe.cardano.storage.ledger_db.api import Delete, Delta, Insert

__all__ = [
    "GENESIS_TOKEN",
    "InvalidBlock",
    "InvalidHash",
    "InvalidPayload",
    "TestBlock",
    "TestBlockError",
    "TestBlockLedger",
    "TestLedger",
    "Token",
    "TokenDoesNotExist",
    "TokenWasAlreadyCreated",
    "Tx",
    "first_block_with_payload",
    "gen_block",
    "gen_blocks",
    "genesis",
    "successor_block_with_payload",
    "test_hash_bytes",
]

TValue = ()  # ``TValue ()``: the only token value


def test_hash_bytes(path: tuple[int, ...]) -> bytes:
    """``TestHash`` (a non-empty path, newest first) as header-hash bytes."""
    return b"".join(w.to_bytes(8, "big") for w in path)


test_hash_bytes.__test__ = False  # type: ignore[attr-defined]


@dataclass(frozen=True, slots=True)
class Token:
    """A UTxO key: a point of the test chain. Haskell: ``newtype Token = Token (Point TestBlock)``."""

    point: PointOrOrigin

    def __lt__(self, other: Token) -> bool:  # Origin sorts first, as derived Ord does
        return _point_key(self.point) < _point_key(other.point)

    def __le__(self, other: Token) -> bool:
        return _point_key(self.point) <= _point_key(other.point)

    def __gt__(self, other: Token) -> bool:
        return _point_key(self.point) > _point_key(other.point)

    def __ge__(self, other: Token) -> bool:
        return _point_key(self.point) >= _point_key(other.point)


def _point_key(p: PointOrOrigin) -> tuple[int, bytes]:
    return (-1, b"") if isinstance(p, Origin) else (p.slot, p.hash)


GENESIS_TOKEN = Token(ORIGIN)


@dataclass(frozen=True, slots=True)
class Tx:
    """The payload: consume one token, produce one. Haskell: ``data Tx = Tx {consumed, produced}``."""

    consumed: Token
    produced: Token


@dataclass(frozen=True, slots=True)
class TestBlock:
    """``TestBlockWith Tx``: a hash path, a slot, a validity flag and the payload."""

    __test__ = False

    path: tuple[int, ...]  # newest first, non-empty
    slot: int
    valid: bool
    payload: Tx

    @property
    def hash(self) -> bytes:
        return test_hash_bytes(self.path)

    def get_header_fields(self) -> HeaderFields:
        """``blockNo`` is the length of the path."""
        return HeaderFields(slot=self.slot, block_no=len(self.path), hash=self.hash)

    def prev_hash(self) -> bytes | None:
        """The parent's hash, ``None`` for genesis (``headerPrevHash``)."""
        return test_hash_bytes(self.path[1:]) if len(self.path) > 1 else None

    def point(self) -> Point:
        return Point(self.slot, self.hash)


def first_block_with_payload(fork_no: int, payload: Tx) -> TestBlock:
    """Haskell: ``firstBlockWithPayload``: hash ``[forkNo]``, slot 1."""
    return TestBlock((fork_no,), 1, True, payload)


def successor_block_with_payload(path: tuple[int, ...], slot: int, payload: Tx) -> TestBlock:
    """Haskell: ``successorBlockWithPayload``: hash ``0 : hash``, the next slot."""
    return TestBlock((0, *path), slot + 1, True, payload)


# --- The ledger ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TestLedger:
    """``LedgerState TestBlock EmptyMK`` plus the token history.

    Haskell: ``TestLedger {lastAppliedPoint, payloadDependentState = UTxTok {utxhist}}``.
    """

    __test__ = False

    last_applied_point: PointOrOrigin
    utxhist: frozenset[Token]


class TestBlockError(Exception):
    """Haskell: ``TestBlockError`` (``LedgerErr LedgerState TestBlock``)."""

    __test__ = False


class InvalidHash(TestBlockError):
    """The block does not extend the last applied point."""


class InvalidBlock(TestBlockError):
    """The block is marked ``Invalid``."""


class InvalidPayload(TestBlockError):
    """Haskell: ``InvalidPayload TxErr``."""


class TokenWasAlreadyCreated(InvalidPayload):
    """Haskell: ``TxErr.TokenWasAlreadyCreated``."""


class TokenDoesNotExist(InvalidPayload):
    """Haskell: ``TxErr.TokenDoesNotExist``."""


def genesis() -> tuple[TestLedger, dict[Token, Any]]:
    """The genesis state and tables: ``GenesisPoint``'s token maps to ``()``."""
    return TestLedger(ORIGIN, frozenset({GENESIS_TOKEN})), {GENESIS_TOKEN: TValue}


class TestBlockLedger:
    """The ``ApplyBlock`` dictionary of ``TestBlock`` for the generic LedgerDB code."""

    __test__ = False

    ledger_error = TestBlockError

    def get_tip(self, state: TestLedger) -> PointOrOrigin:
        return state.last_applied_point

    def get_block_key_sets(self, blk: TestBlock) -> Collection[Token]:
        return (blk.payload.consumed,)

    def _apply(
        self, blk: TestBlock, st: TestLedger, values: Mapping[Token, Any]
    ) -> tuple[TestLedger, dict[Token, Delta]]:
        last = st.last_applied_point
        want = None if isinstance(last, Origin) else last.hash
        if blk.prev_hash() != want:
            raise InvalidHash(f"expected prev hash {want!r}, block has {blk.prev_hash()!r}")
        if not blk.valid:
            raise InvalidBlock(repr(blk))
        tx = blk.payload
        if tx.consumed not in values:
            raise TokenDoesNotExist(repr(tx.consumed))
        if tx.produced in st.utxhist:
            raise TokenWasAlreadyCreated(repr(tx.produced))
        diffs: dict[Token, Delta] = {tx.consumed: Delete(), tx.produced: Insert(TValue)}
        return TestLedger(blk.point(), st.utxhist | {tx.produced}), diffs

    def tick_then_apply(
        self, evs: Any, blk: TestBlock, state: TestLedger, values: Mapping[Token, Any]
    ) -> tuple[TestLedger, dict[Token, Delta]]:
        return self._apply(blk, state, values)

    def tick_then_reapply(
        self, evs: Any, blk: TestBlock, state: TestLedger, values: Mapping[Token, Any]
    ) -> tuple[TestLedger, dict[Token, Delta]]:
        try:
            return self._apply(blk, state, values)
        except TestBlockError as e:
            raise AssertionError(f"Found an error when reapplying a block: {e!r}") from e


# --- Generators ----------------------------------------------------------------------


def gen_block(pt: PointOrOrigin, fork_no: int = 0) -> TestBlock:
    """The block after ``pt`` consuming its token. Haskell: ``genBlock`` (fork ``0``).

    ``fork_no`` is vibe-only: it replaces the newest path word of the block
    so tests can build a sibling of the block ``genBlock`` would make.
    """
    if isinstance(pt, Origin):
        mk = TestBlock((fork_no,), 1, True, Tx(Token(pt), Token(pt)))
    else:
        parent_path = _path_of(pt.hash)
        mk = TestBlock((fork_no, *parent_path), pt.slot + 1, True, Tx(Token(pt), Token(pt)))
    return TestBlock(mk.path, mk.slot, True, Tx(Token(pt), Token(mk.point())))


def gen_blocks(n: int, pt0: PointOrOrigin, fork_no: int = 0) -> list[TestBlock]:
    """``n`` blocks extending ``pt0``; the first one on fork ``fork_no``. Haskell: ``genBlocks``."""
    out: list[TestBlock] = []
    pt = pt0
    for i in range(n):
        b = gen_block(pt, fork_no if i == 0 else 0)
        out.append(b)
        pt = b.point()
    return out


def _path_of(h: bytes) -> tuple[int, ...]:
    return tuple(int.from_bytes(h[i : i + 8], "big") for i in range(0, len(h), 8))
