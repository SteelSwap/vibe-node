"""The mock UTxO ledger of ouroboros-consensus, as a mempool test fixture (m7.8.7a).

A port of the ``unstable-mock-block`` sublibrary's ledger, as far as the
mempool uses it, and of consensus-test's mempool test block. It exists so
the mempool (:mod:`vibe.cardano.mempool.init` and the modules behind it) can
be replayed against what Haskell's own mempool answers over the same ledger
(``tests/conformance/test_mempool_traces.py``, vectors from
``infra/ledger-oracle/mempool-traces``). Only test code imports it.

Haskell sources (ouroboros-consensus 5.5.0.0, commit 88ae3dbc), under
``vendor/ouroboros-consensus/ouroboros-consensus/``:

* ``src/unstable-mock-block/Ouroboros/Consensus/Mock/Ledger/UTxO.hs``
  (``UTxO.hs`` below): ``Tx``, ``Expiry``, ``TxIn``, ``TxOut``, ``UtxoError``,
  ``updateUtxo``, ``txOuts``, ``confirmed``, ``genesisTx``;
* ``.../Mock/Ledger/State.hs`` (``State.hs``): ``MockConfig``, ``MockState``,
  ``MockError``, ``updateMockUTxO``, ``checkTxSize``, ``txSize``,
  ``genesisMockState``;
* ``.../Mock/Ledger/Address.hs``: ``Addr``, ``mkAddrDist``;
* ``.../Mock/Ledger/Block.hs`` (``Block.hs``): ``SimpleLedgerState``, the
  ``LedgerSupportsMempool``, ``TxLimits`` and ``HasTxId`` instances of
  ``SimpleBlock``, ``simpleBlockCapacity``, ``mkSimpleGenTx``;
* ``src/ouroboros-consensus/Ouroboros/Consensus/Ledger/Tables/Diff.hs`` and
  ``.../Tables/Utils.hs``: the table operations the instance uses
  (``Diff``, ``Delta``, ``applyDiff``, ``applyDiffForKeys``, ``diff``,
  ``restrictValuesMK``, ``unionValues``, ``rawPrependDiffs``);
* ``.../Ledger/SupportsMempool.hs:184-201``: the default ``reapplyTxs``;
* ``test/consensus-test/Test/Consensus/Mempool/Util.hs`` (``Util.hs``):
  ``TestBlock`` (``SimpleBftBlock SimpleMockCrypto BftMockCrypto``),
  ``testInitLedger``, ``mkTestLedgerConfig``, ``applyTxToLedger``,
  ``bumpTip``.

**Representation.** The mock block has one ledger table, ``TxIn -> TxOut``.
``LedgerTables blk mk`` is therefore the map kind itself: ``KeysMK`` is a
``frozenset`` of ``TxIn``, ``ValuesMK`` a ``dict`` (never mutated once
built), ``DiffMK`` a ``dict`` from ``TxIn`` to :class:`Insert` or
:data:`DELETE`, and ``EmptyMK`` is ``None``. A ``TxIn`` is ``(txid bytes,
ix)``, a ``TxOut`` is ``(addr, amount)`` with the address a ``str``
(``newtype Addr = Addr String``).

**Bytes.** The tx id is ``SHA-256`` of the tx's ``Serialise`` encoding
(``hashWithSerialiser toCBOR``, ``toCBOR = encode``) and the size is the
length of that encoding (``txSize``, State.hs:161-162). :func:`encode_mock_tx`
writes the encoding the generic ``Serialise`` instance gives; the replay test
checks it against the bytes Haskell's ``serialise`` wrote for every tx in the
vectors. The header hash of ``SimpleMockCrypto`` is ``ShortHash``
(``Blake2bPrefix 8``: Blake2b with an 8-byte digest, cardano-crypto-class
``Cardano/Crypto/Hash/Short.hs:21-28``).
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import Any

from vibe.cardano.consensus.ledger.supports_mempool import (
    ApplyTxErrException,
    ByteSize32,
    Invalidated,
    ReapplyTxsResult,
    TrivialTxMeasurePhase2,
    TxMeasure,
    WhetherToIntervene,
)
from vibe.cardano.network.block import ORIGIN, Origin, Point, PointOrOrigin

__all__ = [
    "DELETE",
    "DO_NOT_EXPIRE",
    "SIMPLE_BLOCK_CAPACITY",
    "SimClock",
    "Delete",
    "ExpireAtOnsetOf",
    "InputOutputMismatch",
    "Insert",
    "MissingInput",
    "MockConfig",
    "MockExpired",
    "MockInvalidHash",
    "MockForker",
    "MockMempoolError",
    "MockState",
    "MockTx",
    "MockTxSizeTooBig",
    "MockUtxoError",
    "SimpleBlockMempool",
    "SimpleGenTx",
    "SimpleLedgerState",
    "TickedSimpleLedgerState",
    "ValidatedSimpleGenTx",
    "apply_diff",
    "apply_diff_for_keys",
    "apply_tx_to_ledger",
    "bump_tip",
    "diff",
    "encode_mock_tx",
    "gen_tx_size",
    "genesis_simple_ledger_state",
    "mk_addr_dist",
    "mk_simple_gen_tx",
    "mock_ledger_interface",
    "mock_tx_id",
    "test_init_ledger",
    "update_mock_utxo",
]

_WORD64 = 1 << 64


# ---------------------------------------------------------------------------
# CBOR, as cborg writes it (canonical lengths)
# ---------------------------------------------------------------------------


def _head(major: int, n: int) -> bytes:
    if n < 24:
        return bytes([(major << 5) | n])
    for info, size in ((24, 1), (25, 2), (26, 4), (27, 8)):
        if n < 1 << (8 * size):
            return bytes([(major << 5) | info]) + n.to_bytes(size, "big")
    raise ValueError(f"CBOR argument too large: {n}")


def _cbor_uint(n: int) -> bytes:
    """``encodeWord``/``encodeWord64``: major type 0, shortest form."""
    return _head(0, n)


def _cbor_bytes(b: bytes) -> bytes:
    """``encodeBytes``: major type 2, definite length."""
    return _head(2, len(b)) + b


def _cbor_text(s: str) -> bytes:
    """``encodeString``: major type 3, definite length, UTF-8."""
    raw = s.encode("utf-8")
    return _head(3, len(raw)) + raw


def _cbor_list_len(n: int) -> bytes:
    """``encodeListLen``: major type 4, definite length."""
    return _head(4, n)


# ---------------------------------------------------------------------------
# UTxO.hs: transactions
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _DoNotExpire:
    """``DoNotExpire`` (UTxO.hs:57-59)."""


#: ``DoNotExpire``.
DO_NOT_EXPIRE = _DoNotExpire()


@dataclass(frozen=True, slots=True)
class ExpireAtOnsetOf:
    """``ExpireAtOnsetOf !SlotNo``: invalid in this slot and every later one (UTxO.hs:57-59)."""

    slot: int


type Expiry = _DoNotExpire | ExpireAtOnsetOf
type TxIn = tuple[bytes, int]
type TxOut = tuple[str, int]


@dataclass(frozen=True, slots=True)
class MockTx:
    """``data Tx = UnsafeTx Expiry (Set TxIn) [TxOut]`` (UTxO.hs:68-78)."""

    expiry: Expiry
    ins: frozenset[TxIn]
    outs: tuple[TxOut, ...]


def _encode_expiry(e: Expiry) -> bytes:
    # Generic Serialise of a sum: [constructor index, fields...]
    # (serialise Codec.Serialise.Class, GSerialiseSum).
    if isinstance(e, ExpireAtOnsetOf):
        return _cbor_list_len(2) + _cbor_uint(1) + _cbor_uint(e.slot)
    return _cbor_list_len(1) + _cbor_uint(0)


def encode_mock_tx(tx: MockTx) -> bytes:
    """``serialise tx``: the generic ``Serialise`` encoding of ``Tx`` (UTxO.hs:68-70).

    ``[0, expiry, ins, outs]``: a single constructor is a list of its index
    and fields; ``Set`` is a definite list in ascending order; a non-empty
    list is an indefinite list (``defaultEncodeList``), the empty list a
    definite empty one; tuples are definite lists; a hash is a byte string,
    ``Word`` an unsigned integer and an ``Addr`` (``String``) a text string.
    The replay test checks these bytes against Haskell's for every vector tx.
    """
    out = [_cbor_list_len(4), _cbor_uint(0), _encode_expiry(tx.expiry)]
    ins = sorted(tx.ins)
    out.append(_cbor_list_len(len(ins)))
    for h, ix in ins:
        out.append(_cbor_list_len(2) + _cbor_bytes(h) + _cbor_uint(ix))
    if tx.outs:
        out.append(b"\x9f")
        for addr, amount in tx.outs:
            out.append(_cbor_list_len(2) + _cbor_text(addr) + _cbor_uint(amount))
        out.append(b"\xff")
    else:
        out.append(_cbor_list_len(0))
    return b"".join(out)


def mock_tx_id(tx: MockTx) -> bytes:
    """``hashWithSerialiser toCBOR tx :: Hash SHA256 Tx`` (UTxO.hs:88, 135, 140)."""
    return hashlib.sha256(encode_mock_tx(tx)).digest()


def tx_outs(tx: MockTx) -> dict[TxIn, TxOut]:
    """``txOuts``: the outputs keyed by ``(txid, ix)`` (UTxO.hs:128-135)."""
    h = mock_tx_id(tx)
    return {(h, ix): out for ix, out in enumerate(tx.outs)}


@dataclass(frozen=True, slots=True)
class MissingInput:
    """``MissingInput TxIn`` (UTxO.hs:97-104)."""

    tx_in: TxIn


@dataclass(frozen=True, slots=True)
class InputOutputMismatch:
    """``InputOutputMismatch Amount Amount``: input sum, output sum (UTxO.hs:97-104)."""

    input_amount: int
    output_amount: int


type UtxoError = MissingInput | InputOutputMismatch


class _UtxoFailure(Exception):
    def __init__(self, err: UtxoError) -> None:
        super().__init__(err)
        self.err = err


def update_utxo(tx: MockTx, utxo: Mapping[TxIn, TxOut]) -> dict[TxIn, TxOut]:
    """``updateUtxo`` for one tx: spend the inputs in ``Set`` order, check sums, add outputs.

    The first missing input (ascending order) is the error; ``Word`` sums
    wrap at 2^64; the outputs are a left-biased ``Map.union`` onto the rest.

    Haskell: UTxO.hs:142-163.
    """
    u = dict(utxo)
    input_amount = 0
    for tx_in in sorted(tx.ins):
        found = u.pop(tx_in, None)
        if found is None:
            raise _UtxoFailure(MissingInput(tx_in))
        input_amount = (input_amount + found[1]) % _WORD64
    outs = tx_outs(tx)
    output_amount = 0
    for _addr, amount in outs.values():
        output_amount = (output_amount + amount) % _WORD64
    if input_amount != output_amount:
        raise _UtxoFailure(InputOutputMismatch(input_amount, output_amount))
    for k, v in outs.items():
        u.setdefault(k, v)
    return u


# ---------------------------------------------------------------------------
# State.hs: config, state and errors
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MockConfig:
    """``MockConfig { mockCfgMaxTxSize :: Maybe ByteSize32 }`` (State.hs:52-63).

    ``SimpleLedgerConfig`` also carries the era parameters and the protocol
    config, which the mempool never reads; this fixture's ledger config is
    the ``MockConfig`` alone.
    """

    mock_cfg_max_tx_size: int | None = None


@dataclass(frozen=True, slots=True)
class MockState:
    """``MockState { mockUtxo, mockConfirmed, mockTip }`` (State.hs:69-74)."""

    mock_utxo: Mapping[TxIn, TxOut]
    mock_confirmed: frozenset[bytes]
    mock_tip: PointOrOrigin


@dataclass(frozen=True, slots=True)
class MockExpired:
    """``MockExpired !SlotNo !SlotNo``: expiry slot, validation slot (State.hs:78-86)."""

    expired_at: int
    now: int


@dataclass(frozen=True, slots=True)
class MockUtxoError:
    """``MockUtxoError UtxoError`` (State.hs:82)."""

    err: UtxoError


@dataclass(frozen=True, slots=True)
class MockInvalidHash:
    """``MockInvalidHash (ChainHash blk) (ChainHash blk)`` (State.hs:83); blocks only."""

    expected: Any
    actual: Any


@dataclass(frozen=True, slots=True)
class MockTxSizeTooBig:
    """``MockTxSizeTooBig ByteSize32 ByteSize32``: actual size, limit (State.hs:84)."""

    actual: int
    limit: int


@dataclass(frozen=True, slots=True)
class MockMempoolError:
    """``MockMempoolError !Text``: the mempool's own rejection (State.hs:85)."""

    text: str


type MockError = (
    MockExpired | MockUtxoError | MockInvalidHash | MockTxSizeTooBig | MockMempoolError
)


def tx_size(tx: MockTx) -> int:
    """``txSize = ByteSize32 . fromIntegral . BL.length . serialise`` (State.hs:161-162)."""
    return len(encode_mock_tx(tx))


def check_tx_size(cfg: MockConfig, tx: MockTx) -> int:
    """``checkTxSize``: the size, or ``MockTxSizeTooBig`` when over the limit (State.hs:148-155).

    Raises:
        ApplyTxErrException: carrying ``MockTxSizeTooBig actual limit``.
    """
    actual = tx_size(tx)
    limit = cfg.mock_cfg_max_tx_size
    if limit is not None and actual > limit:
        raise ApplyTxErrException(MockTxSizeTooBig(actual, limit))
    return actual


def update_mock_utxo1(cfg: MockConfig, now: int, tx: MockTx, st: MockState) -> MockState:
    """``updateMockUTxO1``: expiry, size, UTxO; adds the tx id to ``mockConfirmed``.

    ``ExpireAtOnsetOf s`` fails when ``s <= now``.

    Raises:
        ApplyTxErrException: carrying the ``MockError``.

    Haskell: State.hs:125-146.
    """
    if isinstance(tx.expiry, ExpireAtOnsetOf) and tx.expiry.slot <= now:
        raise ApplyTxErrException(MockExpired(tx.expiry.slot, now))
    check_tx_size(cfg, tx)
    try:
        u2 = update_utxo(tx, st.mock_utxo)
    except _UtxoFailure as e:
        raise ApplyTxErrException(MockUtxoError(e.err)) from None
    return MockState(u2, st.mock_confirmed | {mock_tx_id(tx)}, st.mock_tip)


def update_mock_utxo(cfg: MockConfig, now: int, txs: Iterable[MockTx], st: MockState) -> MockState:
    """``updateMockUTxO cfg now = repeatedlyM (updateMockUTxO1 cfg now) . getMockTxs`` (State.hs:116-123)."""
    for tx in txs:
        st = update_mock_utxo1(cfg, now, tx, st)
    return st


# ---------------------------------------------------------------------------
# Address.hs and genesis
# ---------------------------------------------------------------------------


def mk_addr_dist(num_core_nodes: int) -> list[str]:
    """The addresses of ``mkAddrDist``: ``"a"``, ``"b"``, ... one per core node (Address.hs:54-62)."""
    return [chr(ord("a") + i) for i in range(num_core_nodes)]


def genesis_tx(addrs: Sequence[str]) -> MockTx:
    """``genesisTx``: 1000 to every address, in ``Map.keys`` order (UTxO.hs:169-172)."""
    return MockTx(DO_NOT_EXPIRE, frozenset(), tuple((a, 1000) for a in sorted(addrs)))


# ---------------------------------------------------------------------------
# Ledger tables (Tables/Diff.hs, Tables/Utils.hs) for the single TxIn -> TxOut table
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Insert:
    """``Insert !v`` (Diff.hs:82-87)."""

    value: TxOut


@dataclass(frozen=True, slots=True)
class Delete:
    """``Delete`` (Diff.hs:82-87)."""


#: ``Delete``.
DELETE = Delete()

type Delta = Insert | Delete


def diff(before: Mapping[TxIn, TxOut], after: Mapping[TxIn, TxOut]) -> dict[TxIn, Delta]:
    """``diff``: ``Delete`` for keys only in ``before``, ``Insert`` for new or changed (Diff.hs:104-116)."""
    out: dict[TxIn, Delta] = {}
    for k in before:
        if k not in after:
            out[k] = DELETE
    for k, v in after.items():
        if k not in before or before[k] != v:
            out[k] = Insert(v)
    return out


def apply_diff(m: Mapping[TxIn, TxOut], diffs: Mapping[TxIn, Delta]) -> dict[TxIn, TxOut]:
    """``applyDiff``: inserts set, deletes remove, other keys kept (Diff.hs:165-184)."""
    out = dict(m)
    for k, d in diffs.items():
        if isinstance(d, Insert):
            out[k] = d.value
        else:
            out.pop(k, None)
    return out


def apply_diff_for_keys(
    m: Mapping[TxIn, TxOut], keys: frozenset[TxIn], diffs: Mapping[TxIn, Delta]
) -> dict[TxIn, TxOut]:
    """``applyDiffForKeys``: ``applyDiff`` with the diffs restricted to ``keys m <> ks`` (Diff.hs:186-195)."""
    wanted = set(m) | keys
    return apply_diff(m, {k: d for k, d in diffs.items() if k in wanted})


# ---------------------------------------------------------------------------
# Block.hs: the ledger state and the GenTx
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SimpleLedgerState:
    """``SimpleLedgerState { simpleLedgerState, simpleLedgerTables }`` (Block.hs:445-449).

    ``simple_ledger_tables`` is the table at the state's map kind (module
    docstring): ``None`` (``EmptyMK``), a ``dict`` of values or of diffs.
    """

    simple_ledger_state: MockState
    simple_ledger_tables: Any


@dataclass(frozen=True, slots=True)
class TickedSimpleLedgerState:
    """``newtype Ticked LedgerState (SimpleBlock c ext) mk = TickedSimpleLedgerState`` (Block.hs:470-474).

    Ticking has no effect on the simple ledger state.
    """

    get_ticked_simple_ledger_state: SimpleLedgerState


def _stow(st: SimpleLedgerState) -> SimpleLedgerState:
    """``stowLedgerTables``: the values move into ``mockUtxo`` (Block.hs:560-570)."""
    return SimpleLedgerState(
        replace(st.simple_ledger_state, mock_utxo=st.simple_ledger_tables), None
    )


def _unstow(st: SimpleLedgerState) -> SimpleLedgerState:
    """``unstowLedgerTables``: ``mockUtxo`` becomes the values table (Block.hs:572-581)."""
    ms = st.simple_ledger_state
    return SimpleLedgerState(replace(ms, mock_utxo={}), dict(ms.mock_utxo))


def genesis_simple_ledger_state(addrs: Sequence[str]) -> SimpleLedgerState:
    """``genesisSimpleLedgerState``, unstowed (``ValuesMK``) (Block.hs:511-515, State.hs:168-174)."""
    gtx = genesis_tx(addrs)
    ms = MockState(tx_outs(gtx), frozenset({mock_tx_id(gtx)}), ORIGIN)
    return _unstow(SimpleLedgerState(ms, None))


@dataclass(frozen=True, slots=True)
class SimpleGenTx:
    """``SimpleGenTx { simpleGenTx :: !Mock.Tx, simpleGenTxId :: !Mock.TxId }`` (Block.hs:589-594)."""

    simple_gen_tx: MockTx
    simple_gen_tx_id: bytes


@dataclass(frozen=True, slots=True)
class ValidatedSimpleGenTx:
    """``newtype Validated (GenTx (SimpleBlock c ext)) = ValidatedSimpleGenTx`` (Block.hs:596-599)."""

    forget_validated_simple_gen_tx: SimpleGenTx


def mk_simple_gen_tx(tx: MockTx) -> SimpleGenTx:
    """``mkSimpleGenTx``: the tx with its id (Block.hs:702-707)."""
    return SimpleGenTx(tx, mock_tx_id(tx))


def gen_tx_size(gtx: SimpleGenTx) -> int:
    """``genTxSize = txSize . simpleGenTx`` (Block.hs:709-710)."""
    return tx_size(gtx.simple_gen_tx)


#: ``simpleBlockCapacity = ByteSize32 512`` (Block.hs:658-659).
SIMPLE_BLOCK_CAPACITY = 512


# ---------------------------------------------------------------------------
# The instances, for the generic mempool (vibe.cardano.mempool.internal_state.MempoolInstances)
# ---------------------------------------------------------------------------


class SimpleBlockMempool:
    """The class instances of ``SimpleBlock`` the mempool uses, as one object.

    ``LedgerSupportsMempool`` (Block.hs:607-630), ``TxLimits``
    (Block.hs:632-656), ``HasTxId`` (Block.hs:671-672), ``GetTip``
    (Block.hs:401-405), ``IsLedger``'s ``applyChainTick`` (Block.hs:415-419),
    ``HasLedgerTables`` (Block.hs:549-558), ``BasicEnvelopeValidation``'s
    default ``minimumPossibleSlotNo`` and the table operations of
    ``Ledger.Tables.Utils`` at this block's single table. The ledger config
    is a :class:`MockConfig`.
    """

    # -- LedgerSupportsMempool ---------------------------------------------

    def tx_invariant(self, tx: SimpleGenTx) -> bool:
        """The default ``txInvariant = const True`` (SupportsMempool.hs:121-123)."""
        return True

    def apply_tx(
        self,
        cfg: MockConfig,
        wti: WhetherToIntervene,
        slot: int,
        tx: SimpleGenTx,
        st: TickedSimpleLedgerState,
    ) -> tuple[TickedSimpleLedgerState, ValidatedSimpleGenTx]:
        """``applyTx``: stow, ``updateMockUTxO``, unstow, diff against the input (Block.hs:611-619)."""
        before = st.get_ticked_simple_ledger_state
        stowed = _stow(before)
        updated = update_mock_utxo(cfg, slot, [tx.simple_gen_tx], stowed.simple_ledger_state)
        after = _unstow(SimpleLedgerState(updated, None))
        diffs = diff(before.simple_ledger_tables, after.simple_ledger_tables)
        return (
            TickedSimpleLedgerState(SimpleLedgerState(after.simple_ledger_state, diffs)),
            ValidatedSimpleGenTx(tx),
        )

    def reapply_tx(
        self, cfg: MockConfig, slot: int, vtx: ValidatedSimpleGenTx, st: TickedSimpleLedgerState
    ) -> TickedSimpleLedgerState:
        """``reapplyTx cfg slot vtx st = applyDiffs st . fst <$> applyTx ...`` (Block.hs:621-623)."""
        st2, _ = self.apply_tx(
            cfg, WhetherToIntervene.DO_NOT_INTERVENE, slot, vtx.forget_validated_simple_gen_tx, st
        )
        inner = st2.get_ticked_simple_ledger_state
        values = apply_diff(
            st.get_ticked_simple_ledger_state.simple_ledger_tables, inner.simple_ledger_tables
        )
        return TickedSimpleLedgerState(SimpleLedgerState(inner.simple_ledger_state, values))

    def reapply_txs(
        self,
        cfg: MockConfig,
        slot: int,
        txs: Sequence[tuple[ValidatedSimpleGenTx, Any, Any]],
        st: TickedSimpleLedgerState,
    ) -> ReapplyTxsResult:
        """The default ``reapplyTxs``: a left fold of ``reapplyTx`` (SupportsMempool.hs:184-201).

        An invalid tx is dropped and the fold continues from the previous
        state. The valid ones keep their order (``reverse val``); the
        invalidated ones are consed, so they come out newest first, as in
        Haskell. The resulting state forgets its tables.
        """
        errs: list[Invalidated] = []
        valid: list[tuple[ValidatedSimpleGenTx, Any, Any]] = []
        for item in txs:
            try:
                st = self.reapply_tx(cfg, slot, item[0], st)
            except ApplyTxErrException as e:
                errs.insert(0, Invalidated(self.tx_forget_validated(item[0]), e.err))
            else:
                valid.append(item)
        return ReapplyTxsResult(tuple(errs), tuple(valid), self.forget_ledger_tables(st))

    def tx_forget_validated(self, vtx: ValidatedSimpleGenTx) -> SimpleGenTx:
        """``txForgetValidated = forgetValidatedSimpleGenTx`` (Block.hs:625)."""
        return vtx.forget_validated_simple_gen_tx

    def get_transaction_key_sets(self, tx: SimpleGenTx) -> frozenset[TxIn]:
        """``getTransactionKeySets = LedgerTables . KeysMK . Mock.txIns . simpleGenTx`` (Block.hs:627-628)."""
        return frozenset(tx.simple_gen_tx.ins)

    def prepend_mempool_diffs(
        self, st1: TickedSimpleLedgerState, st2: TickedSimpleLedgerState
    ) -> TickedSimpleLedgerState:
        """The default ``prependMempoolDiffs = prependDiffs``: ``st2`` with ``d1 <> d2`` (Utils.hs:129-151)."""
        return self.with_ledger_tables(
            st2,
            self.raw_prepend_diffs(
                self.project_ledger_tables(st1), self.project_ledger_tables(st2)
            ),
        )

    def apply_mempool_diffs(
        self, values: Mapping[TxIn, TxOut], keys: frozenset[TxIn], st: TickedSimpleLedgerState
    ) -> TickedSimpleLedgerState:
        """The default ``applyMempoolDiffs = applyDiffForKeysOnTables`` (Utils.hs:181-205)."""
        return self.with_ledger_tables(
            st, apply_diff_for_keys(values, keys, self.project_ledger_tables(st))
        )

    def mk_mempool_apply_tx_error(
        self, st: TickedSimpleLedgerState, reason: str
    ) -> MockMempoolError:
        """``mkMempoolApplyTxError _tls txt = Just $ MockMempoolError txt`` (Block.hs:630)."""
        return MockMempoolError(reason)

    # -- TxLimits ----------------------------------------------------------

    def tx_wire_size(self, tx: SimpleGenTx) -> int:
        """``txWireSize = fromIntegral . unByteSize32 . genTxSize`` (Block.hs:636)."""
        return gen_tx_size(tx)

    def tx_measure_phase1(self, cfg: MockConfig, st: Any, tx: SimpleGenTx) -> ByteSize32:
        """``txMeasurePhase1 cfg _st = fmap IgnoringOverflow . checkTxSize ...`` (Block.hs:644-647).

        ``IgnoringOverflow ByteSize32``'s ``Measure`` is :class:`ByteSize32`'s own.
        """
        return ByteSize32(check_tx_size(cfg, tx.simple_gen_tx))

    def tx_measure_phase2(
        self, cfg: MockConfig, st: Any, tx: SimpleGenTx
    ) -> TrivialTxMeasurePhase2:
        """``txMeasurePhase2 _cfg _st _tx = pure TrivialTxMeasurePhase2`` (Block.hs:649)."""
        return TrivialTxMeasurePhase2()

    def block_capacity_tx_measure(self, cfg: MockConfig, st: Any) -> TxMeasure:
        """``blockCapacityTxMeasure _cfg _st = TxMeasure (IgnoringOverflow simpleBlockCapacity) TrivialTxMeasurePhase2`` (Block.hs:642)."""
        return TxMeasure(ByteSize32(SIMPLE_BLOCK_CAPACITY), TrivialTxMeasurePhase2())

    def tx_measure_zero(self) -> TxMeasure:
        """``Measure.zero :: TxMeasure blk`` (componentwise)."""
        return TxMeasure(ByteSize32.zero(), TrivialTxMeasurePhase2.zero())

    # -- HasTxId and Show (GenTxId blk) --------------------------------------

    def tx_id(self, tx: SimpleGenTx) -> bytes:
        """``txId = SimpleGenTxId . simpleGenTxId`` (Block.hs:671-672); the id is its hash bytes."""
        return tx.simple_gen_tx_id

    def show_tx_id(self, txid: bytes) -> str:
        """``show`` of a ``GenTxId``: the newtype's derived ``Show`` of ``Hash``, a quoted hex string.

        cardano-crypto-class ``Cardano/Crypto/Hash/Class.hs:309-310``
        (``show = show . hashToStringAsHex``).
        """
        return f'"{txid.hex()}"'

    # -- GetTip, IsLedger, BasicEnvelopeValidation --------------------------

    def get_tip(self, st: SimpleLedgerState | TickedSimpleLedgerState) -> PointOrOrigin:
        """``getTip``: ``castPoint $ mockTip st`` (Block.hs:401-405)."""
        if isinstance(st, TickedSimpleLedgerState):
            st = st.get_ticked_simple_ledger_state
        return st.simple_ledger_state.mock_tip

    def apply_chain_tick(
        self, cfg: MockConfig, slot: int, st: SimpleLedgerState
    ) -> TickedSimpleLedgerState:
        """``applyChainTick``: the same state with empty tables (``DiffMK``) (Block.hs:415-419)."""
        return TickedSimpleLedgerState(SimpleLedgerState(st.simple_ledger_state, {}))

    def minimum_possible_slot_no(self) -> int:
        """``minimumPossibleSlotNo``: the default ``SlotNo 0`` (HeaderValidation ``BasicEnvelopeValidation``)."""
        return 0

    # -- HasLedgerTables and Ledger.Tables.Utils -----------------------------

    def empty_keys(self) -> frozenset[TxIn]:
        """``emptyLedgerTables :: LedgerTables blk KeysMK``."""
        return frozenset()

    def union_keys(self, a: frozenset[TxIn], b: frozenset[TxIn]) -> frozenset[TxIn]:
        """``(<>)`` on ``LedgerTables blk KeysMK`` (``Set.union``)."""
        return a | b

    def empty_values(self) -> dict[TxIn, TxOut]:
        """``emptyLedgerTables :: LedgerTables blk ValuesMK``."""
        return {}

    def union_values(self, a: Mapping[TxIn, TxOut], b: Mapping[TxIn, TxOut]) -> dict[TxIn, TxOut]:
        """``ltliftA2 unionValues``: left-biased ``Map.union`` (Utils.hs:332-337)."""
        out = dict(b)
        out.update(a)
        return out

    def restrict_values(
        self, values: Mapping[TxIn, TxOut], keys: frozenset[TxIn]
    ) -> dict[TxIn, TxOut]:
        """``ltliftA2 restrictValuesMK``: ``Map.restrictKeys`` (Utils.hs:320-325)."""
        return {k: v for k, v in values.items() if k in keys}

    def empty_diffs(self) -> dict[TxIn, Delta]:
        """``emptyLedgerTables :: LedgerTables blk DiffMK`` (``DiffMK mempty``)."""
        return {}

    def raw_prepend_diffs(
        self, d1: Mapping[TxIn, Delta], d2: Mapping[TxIn, Delta]
    ) -> dict[TxIn, Delta]:
        """``rawPrependDiffs``: ``d1 <> d2``, ``Map.unionWith`` of right-biased deltas (Utils.hs:129-136, Diff.hs:76-91)."""
        out = dict(d1)
        out.update(d2)
        return out

    def project_ledger_tables(self, st: SimpleLedgerState | TickedSimpleLedgerState) -> Any:
        """``projectLedgerTables`` (Block.hs:549-556)."""
        if isinstance(st, TickedSimpleLedgerState):
            st = st.get_ticked_simple_ledger_state
        return st.simple_ledger_tables

    def with_ledger_tables(self, st: Any, tables: Any) -> Any:
        """``withLedgerTables`` (Block.hs:549-558)."""
        if isinstance(st, TickedSimpleLedgerState):
            return TickedSimpleLedgerState(
                self.with_ledger_tables(st.get_ticked_simple_ledger_state, tables)
            )
        return SimpleLedgerState(st.simple_ledger_state, tables)

    def forget_ledger_tables(self, st: Any) -> Any:
        """``forgetLedgerTables``: the state with ``EmptyMK``."""
        return self.with_ledger_tables(st, None)


# ---------------------------------------------------------------------------
# Util.hs: the mempool test block's genesis and ledger moves
# ---------------------------------------------------------------------------


def test_init_ledger() -> SimpleLedgerState:
    """``testInitLedger = genesisSimpleLedgerState $ mkAddrDist (NumCoreNodes 5)`` (Util.hs:65-67)."""
    return genesis_simple_ledger_state(mk_addr_dist(5))


test_init_ledger.__test__ = False  # type: ignore[attr-defined]  # not a pytest test


def _fake_header_hash(slot: int) -> bytes:
    """``hashWithSerialiser fakeEncodeHeader``: ShortHash (8-byte Blake2b) of ``toCBOR slot`` (Util.hs:267-275)."""
    return hashlib.blake2b(_cbor_uint(slot), digest_size=8).digest()


def _next_slot(tip: PointOrOrigin) -> int:
    return 0 if isinstance(tip, Origin) else tip.slot + 1


def apply_tx_to_ledger(
    cfg: MockConfig, st: SimpleLedgerState, tx: SimpleGenTx
) -> SimpleLedgerState:
    """``applyTxToLedger``: apply ``tx`` as if it were a block in the next slot.

    The UTxO update runs at slot 0 (``dummy``), so ``ExpireAtOnsetOf 0`` is
    the only expiry that fails here; the new tip is the successor slot of the
    old one, hashed with the fake header serialiser.

    Raises:
        ApplyTxErrException: carrying the ``MockError``.

    Haskell: Util.hs:244-275.
    """
    stowed = _stow(st).simple_ledger_state
    updated = update_mock_utxo(cfg, 0, [tx.simple_gen_tx], stowed)
    slot = _next_slot(st.simple_ledger_state.mock_tip)
    return _unstow(
        SimpleLedgerState(replace(updated, mock_tip=Point(slot, _fake_header_hash(slot))), None)
    )


def bump_tip(st: SimpleLedgerState) -> SimpleLedgerState:
    """``bumpTip``: the tip moves one slot on, the UTxO is unchanged (Util.hs:215-236)."""
    slot = _next_slot(st.simple_ledger_state.mock_tip)
    return SimpleLedgerState(
        replace(st.simple_ledger_state, mock_tip=Point(slot, _fake_header_hash(slot))),
        st.simple_ledger_tables,
    )


# ---------------------------------------------------------------------------
# The mocked LedgerDB and clock of consensus-test's mempool tests
# ---------------------------------------------------------------------------


class SimClock:
    """A simulated monotonic clock: ``thread_delay`` moves it, nothing else does.

    The replay's stand-in for ``IOSim``'s clock (consensus-test runs
    ``prop_Mempool_timeout`` with ``runSimOrThrow``, Mempool.hs:1340-1387):
    the time is an exact ``Fraction`` of seconds, so validation takes no time
    and an injected duration is exact, as in Haskell. Pass
    ``MempoolClock(clock.get_monotonic_time, clock.thread_delay)`` to the mempool.
    """

    __slots__ = ("now",)

    def __init__(self) -> None:
        self.now = Fraction(0)

    def get_monotonic_time(self) -> Fraction:
        """``getMonotonicTime``."""
        return self.now

    def thread_delay(self, seconds: Any) -> None:
        """``threadDelay``: advance by ``seconds`` (non-positive delays return at once)."""
        d = Fraction(seconds)
        if d > 0:
            self.now += d


class MockForker:
    """The forker of ``withTestMempoolWithTimeoutConfig``: reads the values of one captured state.

    ``roforkerClose = pure ()``; ``roforkerReadTables = pure . ltliftA2
    restrictValuesMK (projectLedgerTables st)`` for the ``st`` read in the
    same ``getCurrentLedgerState`` (Mempool.hs:784-802).
    """

    __slots__ = ("closed", "st")

    def __init__(self, st: SimpleLedgerState) -> None:
        self.st = st
        self.closed = 0

    def roforker_close(self) -> None:
        """``roforkerClose = pure ()`` (counted, for tests)."""
        self.closed += 1

    def roforker_read_tables(self, keys: frozenset[TxIn]) -> dict[TxIn, TxOut]:
        """``restrictValuesMK`` of the captured state's values to ``keys``."""
        values = self.st.simple_ledger_tables
        return {k: values[k] for k in keys if k in values}


def mock_ledger_interface(ledger_var: Any) -> Any:
    """The ``LedgerInterface`` of ``withTestMempoolWithTimeoutConfig`` over a ``TVar`` (Mempool.hs:784-802).

    ``ledger_var`` is a ``vibe.core.stm.TVar`` holding a
    :class:`SimpleLedgerState` with values. ``getCurrentLedgerState`` reads it
    and returns the state without tables and a forker over that state.
    """
    from vibe.cardano.mempool.internal_state import LedgerInterface, MempoolLedgerDBView

    def get_current_ledger_state(tx: Any) -> MempoolLedgerDBView:
        st = tx.read(ledger_var)
        return MempoolLedgerDBView(
            SimpleLedgerState(st.simple_ledger_state, None), lambda: MockForker(st)
        )

    return LedgerInterface(get_current_ledger_state)
