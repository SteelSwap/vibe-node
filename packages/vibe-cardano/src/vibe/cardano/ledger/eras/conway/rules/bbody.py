"""Conway's BBODY rule: ``ConwayBbodyPredFailure`` and ``instance STS (BBODY ConwayEra)``.

Ports, at the cardano-node 11.2.4 pins (cardano-ledger 8af7a3a9),
``Cardano.Ledger.Conway.Rules.Bbody``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Bbody.hs, ``C``
below):

* ``ConwayBbodyPredFailure`` (C:106-114), one class per constructor in constructor
  order, with its ``EncCBOR`` (C:132-145): ``Sum C tag`` is ``[tag, fields…]``,
  ``ToGroup mm`` inlines ``supplied`` then ``expected``, ``To mm`` writes the
  ``Mismatch`` record (a 2-element list);
* ``shelleyToConwayBbodyPredFailure`` / ``alonzoToConwayBbodyPredFailure``
  (C:231-248), the ``injectFailure`` of the Shelley and Alonzo checks;
* the STS instance (C:250-286): one transition rule, Conway's prelude
  (:func:`conway_bbody_transition`, C:288-330) then Alonzo's ``bbodyTransition``
  (:func:`vibe.cardano.ledger.eras.alonzo.rules.bbody.bbody_transition`);
* ``Embed LEDGERS BBODY`` (C:332-341): ``wrapFailed = LedgersFailure``,
  ``wrapEvent = ShelleyInAlonzoEvent . LedgersEvent``;
* ``validateBodyRefScriptsSizeTooBig`` and ``totalRefScriptSizeInBlock`` (C:343-384).

The order of the checks is Haskell's and decides the failure list (the interpreter
prepends, so the newest failure comes first):

1. ``HeaderProtVerTooHigh``, on ``Mainnet`` only: the header's major protocol version
   is more than one above the current one;
2. ``BodyRefScriptsSizeTooBig``: the block's reference scripts (against the UTxO
   before the block; from PV 11 also against the outputs of the block's earlier
   transactions) exceed ``ppMaxRefScriptSizePerBlockG`` (1 MiB);
3. ``WrongBlockBodySizeBBODY``, ``InvalidBodyHashBBODY`` (Shelley's checks);
4. LEDGERS (every transaction, each against the state the previous left);
5. ``TooManyExUnits`` (Alonzo's check).

LEDGERS is Conway's ``EraRule "LEDGERS"``: Shelley's LEDGERS over M7.4.21's Conway
LEDGER and ``mkStAnnTx`` (:func:`~vibe.cardano.ledger.eras.conway.rules.ledger.conway_ledgers`),
the default of :class:`BBODY` since m7.4.25. :func:`make_conway_bbody` builds a BBODY over
another LEDGERS (tests stub it to isolate BBODY's own checks).

The block's transactions (``txSeqBlockBodyL``) are decoded from the body's segments
with Conway's transaction decoder (:func:`tx_seq_block_body`), once, and only when
the body has any.

Nothing on the live path calls this rule before checkpoint C2.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, ClassVar

from vibe.cardano.binary.encoder import Encoder, enc_cbor, serialize_encoding
from vibe.cardano.ledger.core.base_types import MAX_VERSION, Mismatch, Network
from vibe.cardano.ledger.core.plutus.ex_units import OrdExUnits
from vibe.cardano.ledger.eras.conway.rules.ledger import conway_ledgers
from vibe.cardano.ledger.small_steps import STS, Rule

__all__ = [
    "BBODY",
    "BodyRefScriptsSizeTooBig",
    "ConwayBbodyPredFailure",
    "HeaderProtVerTooHigh",
    "InvalidBodyHashBBODY",
    "LedgersFailure",
    "RefScriptSize",
    "TooManyExUnits",
    "WrongBlockBodySizeBBODY",
    "alonzo_to_conway_bbody_pred_failure",
    "conway_bbody_pred_failure_to_cbor",
    "conway_bbody_transition",
    "make_conway_bbody",
    "ref_script_original_size",
    "shelley_to_conway_bbody_pred_failure",
    "total_ref_script_size_in_block",
    "tx_seq_block_body",
    "validate_body_ref_scripts_size_too_big",
]

#: ``txOut ^. referenceScriptTxOutL`` as the ``originalBytesSize`` of the script, or
#: ``None`` for ``SNothing`` (as :mod:`vibe.cardano.ledger.eras.conway.utxo` takes it).
RefScriptSize = Callable[[Any], int | None]

#: ``natVersion @10``: up to PV 10 the reference scripts are counted against the UTxO
#: before the block only (C:374-375).
_PV_REF_SCRIPTS_PER_BLOCK_ACCUMULATE = 10
_WORD16_MAX = 2**16 - 1


# ---------------------------------------------------------------------------
# ConwayBbodyPredFailure (C:106-114), CBOR (C:132-145)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WrongBlockBodySizeBBODY:
    """``WrongBlockBodySizeBBODY (Mismatch RelEQ Int)``: tag 0, ``[0, supplied, expected]``.

    ``supplied`` is the body's actual size, ``expected`` the header's claim.
    """

    TAG: ClassVar[int] = 0
    mismatch: Mismatch[int]

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(3)
        e.encode_word(self.TAG)
        e.encode_int(self.mismatch.supplied)
        e.encode_int(self.mismatch.expected)


@dataclass(frozen=True, slots=True)
class InvalidBodyHashBBODY:
    """``InvalidBodyHashBBODY (Mismatch RelEQ (Hash HASH EraIndependentBlockBody))``: tag 1.

    ``[1, supplied, expected]``: the actual hash, then the header's, as 32-byte strings.
    """

    TAG: ClassVar[int] = 1
    mismatch: Mismatch[bytes]

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(3)
        e.encode_word(self.TAG)
        e.encode_bytes(self.mismatch.supplied)
        e.encode_bytes(self.mismatch.expected)


@dataclass(frozen=True, slots=True)
class LedgersFailure:
    """``LedgersFailure (PredicateFailure (EraRule "LEDGERS" era))``: tag 2, ``[2, failure]``.

    ``failure`` is a ``ShelleyLedgersPredFailure``
    (:class:`~vibe.cardano.ledger.eras.shelley.rules.ledgers.LedgerFailure`), whose CBOR
    is the Conway LEDGER failure's.
    """

    TAG: ClassVar[int] = 2
    failure: Any

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(2)
        e.encode_word(self.TAG)
        enc_cbor(e, self.failure)


@dataclass(frozen=True, slots=True)
class TooManyExUnits:
    """``TooManyExUnits (Mismatch RelLTEQ OrdExUnits)``: tag 3, ``[3, supplied, expected]``.

    ``supplied`` is the block's total, ``expected`` ``ppMaxBlockExUnits``; each an
    ``ExUnits`` ``[mem, steps]`` (``ToGroup``).
    """

    TAG: ClassVar[int] = 3
    mismatch: Mismatch[OrdExUnits]

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(3)
        e.encode_word(self.TAG)
        self.mismatch.supplied.enc_cbor(e)
        self.mismatch.expected.enc_cbor(e)


@dataclass(frozen=True, slots=True)
class BodyRefScriptsSizeTooBig:
    """``BodyRefScriptsSizeTooBig (Mismatch RelLTEQ Int)``: tag 4, ``[4, supplied, expected]``.

    ``supplied`` is the block's total reference-script size, ``expected``
    ``ppMaxRefScriptSizePerBlockG``.
    """

    TAG: ClassVar[int] = 4
    mismatch: Mismatch[int]

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(3)
        e.encode_word(self.TAG)
        e.encode_int(self.mismatch.supplied)
        e.encode_int(self.mismatch.expected)


@dataclass(frozen=True, slots=True)
class HeaderProtVerTooHigh:
    """``HeaderProtVerTooHigh (Mismatch RelLTEQ Version)``: tag 5, ``[5, [supplied, expected]]``.

    ``supplied`` is the header's major protocol version, ``expected`` the successor of
    the current one. ``To mm``: the ``Mismatch`` record, each ``Version`` a ``Word32``
    (``encodeVersion``).
    """

    TAG: ClassVar[int] = 5
    mismatch: Mismatch[int]

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(2)
        e.encode_word(self.TAG)
        e.encode_list_len(2)
        e.encode_word32(self.mismatch.supplied)
        e.encode_word32(self.mismatch.expected)


#: ``data ConwayBbodyPredFailure era`` (C:106-114), constructors in Haskell order.
ConwayBbodyPredFailure = (
    WrongBlockBodySizeBBODY
    | InvalidBodyHashBBODY
    | LedgersFailure
    | TooManyExUnits
    | BodyRefScriptsSizeTooBig
    | HeaderProtVerTooHigh
)


def conway_bbody_pred_failure_to_cbor(f: Any, version: int = MAX_VERSION) -> bytes:
    """``serialize' version`` of a ``ConwayBbodyPredFailure`` (no field depends on the version)."""
    from vibe.cardano.binary.decoding import Version

    return serialize_encoding(Version(version), lambda e: f.enc_cbor(e))


def shelley_to_conway_bbody_pred_failure(f: Any) -> Any:
    """``shelleyToConwayBbodyPredFailure`` (C:231-241): the same constructor, Conway's tag."""
    from vibe.cardano.ledger.eras.shelley.rules import bbody as shelley

    match f:
        case shelley.WrongBlockBodySizeBBODY(m):
            return WrongBlockBodySizeBBODY(m)
        case shelley.InvalidBodyHashBBODY(m):
            return InvalidBodyHashBBODY(m)
        case shelley.LedgersFailure(x):
            return LedgersFailure(x)
    raise TypeError(f"not a ShelleyBbodyPredFailure: {type(f).__name__}")


def alonzo_to_conway_bbody_pred_failure(f: Any) -> Any:
    """``alonzoToConwayBbodyPredFailure`` (C:243-248)."""
    from vibe.cardano.ledger.eras.alonzo.rules import bbody as alonzo

    match f:
        case alonzo.ShelleyInAlonzoBbodyPredFailure(x):
            return shelley_to_conway_bbody_pred_failure(x)
        case alonzo.TooManyExUnits(m):
            return TooManyExUnits(m)
    raise TypeError(f"not an AlonzoBbodyPredFailure: {type(f).__name__}")


# ---------------------------------------------------------------------------
# The block's transactions (txSeqBlockBodyL)
# ---------------------------------------------------------------------------


def tx_seq_block_body(body: Any) -> tuple[Any, ...]:
    """``blockBody ^. txSeqBlockBodyL``: the body's transactions as ``ConwayTx`` values.

    Each transaction is put back together from its four parts' original bytes
    (``[body, wits, isValid, auxData / null]``, the ``AlonzoTx`` record) and decoded
    with Conway's decoder at ``eraProtVerLow`` (9), the version the HFC decodes a
    Conway block at; the parts keep their original bytes, so TxIds, sizes and the
    script integrity hash are the ones Haskell computes. The validity flags come from
    the body's ``IsValid`` indices (``alignedValidFlags``): indices that are not
    strictly ascending raise ``AlignedValidFlagsError`` where Haskell's ``error``
    is thrown (docs/specs/gaps/serialization.md).

    Haskell: ``abbTxs`` of ``AlonzoBlockBody``
    (vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/BlockBody/Internal.hs:79-94).
    """
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW
    from vibe.cardano.ledger.eras.conway.tx import decode_conway_tx

    out = []
    for part in body.txs():
        raw = (
            b"\x84"
            + part.body
            + part.wits
            + (b"\xf5" if part.is_valid else b"\xf4")
            + (b"\xf6" if part.aux_data is None else part.aux_data)
        )
        out.append(decode_full(ERA_PROT_VER_LOW["Conway"], "Tx", decode_conway_tx, raw))
    return tuple(out)


def ref_script_original_size(out: Any) -> int | None:
    """``originalBytesSize`` of an output's reference script, ``None`` without one.

    For the facade's ``TxOut`` (the pycardano fork's ``TransactionOutput``, a
    transaction body's outputs): a native script's original bytes (the fork keeps
    them, ``_attach_cbor_memo``), a Plutus script's ``PlutusBinary`` (the script
    bytes inside the ``[language, bytes]`` reference). Haskell: ``SafeToHash
    (AlonzoScript era)`` (vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Scripts.hs:552-555).

    For an in-state ``CompactTxOut``: the script bytes it keeps (a native script's
    original CBOR, a Plutus script's ``PlutusBinary``; ``CompactTxOut.reference_script``).

    Raises:
        NotImplementedError: a native script without its original bytes.
    """
    from vibe.cardano.core_types import original_cbor
    from vibe.cardano.ledger.core.tx_out import CompactTxOut

    if isinstance(out, CompactTxOut):
        ref = out.reference_script()
        return None if ref is None else len(ref.script_bytes)
    value = getattr(out, "value", out)  # a ``SizedTxOut`` carries the output in ``value``
    if not hasattr(value, "script"):
        raise NotImplementedError(
            f"reference-script size of a {type(value).__name__}: the in-state TxOut does "
            "not expose its script yet (m7.4.4)"
        )
    script = value.script
    if script is None:
        return None
    if isinstance(script, bytes):
        return len(script)
    raw = original_cbor(script)
    if raw is None:
        raise NotImplementedError("a native reference script without its original bytes")
    return len(raw)


# ---------------------------------------------------------------------------
# BodyRefScriptsSizeTooBig (C:343-384)
# ---------------------------------------------------------------------------


def _txouts(body: Any) -> dict[Any, Any]:
    """``txouts txBody``: each output under ``TxIn (txIdTxBody txBody) ix``.

    ``zip outputs [minBound ..]`` over ``TxIx`` (a ``Word16``) stops at index 65535.
    Haskell: vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/UTxO.hs:146-158.
    """
    from vibe.cardano.core_types import TxIn

    tx_id = body.tx_id()
    return {
        TxIn(tx_id, ix): sized.value
        for ix, sized in zip(range(_WORD16_MAX + 1), body.raw.outputs, strict=False)
    }


def _coll_outs(body: Any) -> dict[Any, Any]:
    """``collOuts txBody``: the collateral return under index ``length outputs``.

    ``mkCollateralTxIn``: when the outputs do not fit a ``Word16`` the index is
    ``maxBound``. Haskell: vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/Collateral.hs:43-60.
    """
    from vibe.cardano.core_types import TxIn

    ret = body.raw.collateral_return
    if ret is None:
        return {}
    n = len(body.raw.outputs)
    ix = n if n <= _WORD16_MAX else _WORD16_MAX
    return {TxIn(body.tx_id(), ix): ret.value}


def total_ref_script_size_in_block(
    prot_ver: Any, txs: Sequence[Any], utxo: Any, ref_script_size: RefScriptSize
) -> int:
    """The block's reference-script size: ``totalRefScriptSizeInBlock`` (C:371-384).

    Up to PV 10 each transaction's ``txNonDistinctRefScriptsSize`` is taken against the
    UTxO before the block. From PV 11 the UTxO grows as the fold goes: after each
    transaction, its outputs (``Phase2Valid``) or its collateral return (otherwise) are
    added, with ``Map.union`` keeping an entry already there, so a later transaction
    that references an earlier one's output pays for its script.
    """
    from vibe.cardano.ledger.core.state.utxo import UTxO
    from vibe.cardano.ledger.eras.conway.utxo import tx_non_distinct_ref_scripts_size

    def size(acc: Any, tx: Any) -> int:
        raw = tx.body.raw
        return tx_non_distinct_ref_scripts_size(
            acc, raw.spend_inputs, raw.reference_inputs, ref_script_size
        )

    if prot_ver.major <= _PV_REF_SCRIPTS_PER_BLOCK_ACCUMULATE:
        return sum(size(utxo, tx) for tx in txs)
    acc_map = dict(utxo.un_utxo)
    total = 0
    for tx in txs:
        total += size(UTxO(acc_map), tx)
        to_add = _txouts(tx.body) if tx.is_valid else _coll_outs(tx.body)
        for k, v in to_add.items():
            acc_map.setdefault(k, v)
    return total


def validate_body_ref_scripts_size_too_big(
    r: Rule, pp: Any, txs: Sequence[Any], utxo: Any, ref_script_size: RefScriptSize
) -> None:
    """``totalSize <= maxSize ?! injectFailure (BodyRefScriptsSizeTooBig …)`` (C:343-369).

    ``maxSize`` is ``ppMaxRefScriptSizePerBlockG``, a constant 1 MiB in Conway. The
    size is computed only when the predicate is checked (never under
    ``ValidateNone``), as Haskell's lazy ``totalSize`` is.
    """
    from vibe.cardano.ledger.eras.conway.pparams import MAX_REF_SCRIPT_SIZE_PER_BLOCK

    def failures() -> Iterator[BodyRefScriptsSizeTooBig]:
        total = total_ref_script_size_in_block(pp.cpp_protocol_version, txs, utxo, ref_script_size)
        if total > MAX_REF_SCRIPT_SIZE_PER_BLOCK:
            yield BodyRefScriptsSizeTooBig(Mismatch(total, MAX_REF_SCRIPT_SIZE_PER_BLOCK))

    r.validate(failures())  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# The transition (C:280-330)
# ---------------------------------------------------------------------------


def _header_prot_ver_too_high(pp: Any, block: Any) -> Mismatch[int] | None:
    """``checkHeaderProtVerTooHigh`` (C:312-324): ``Just`` the mismatch, or ``Nothing``.

    ``succVersion`` fails (``Nothing``) at ``maxBound :: Version``; the header is too
    high when its major version is greater than the successor of the current major.
    """
    from vibe.cardano.ledger.eras.block import prot_ver_block_header

    cur = pp.cpp_protocol_version.major
    if cur + 1 > MAX_VERSION:
        return None
    nxt = cur + 1
    bh = prot_ver_block_header(block).major
    if not bh > nxt:
        return None
    return Mismatch(bh, nxt)


def conway_bbody_transition(r: Rule, txs: Sequence[Any], ref_script_size: RefScriptSize) -> None:
    """Conway's prelude, ``bbodyTransition`` (C:288-330).

    On ``Mainnet`` only, ``failOnJust checkHeaderProtVerTooHigh HeaderProtVerTooHigh``;
    then :func:`validate_body_ref_scripts_size_too_big` against ``ls ^. utxoL``.
    """
    ctx = r.judgment_context()
    pp = ctx.env.bbody_pp
    block = ctx.signal.block
    net_id = r.lift_sts(lambda g: g.network_id)
    if net_id == Network.MAINNET:
        r.fail_on_just(_header_prot_ver_too_high(pp, block), HeaderProtVerTooHigh)
    utxo = ctx.state.ls.ls_utxo_state.utxos_utxo
    validate_body_ref_scripts_size_too_big(r, pp, txs, utxo, ref_script_size)


def _conway_era_view(ledgers: type[STS]) -> Any:
    from vibe.cardano.ledger.eras.alonzo.rules.bbody import BbodyEraView
    from vibe.cardano.ledger.eras.alonzo.tx import get_total_ex_units

    return BbodyEraView(
        ledgers=ledgers,
        inject_shelley=shelley_to_conway_bbody_pred_failure,
        inject_alonzo=alonzo_to_conway_bbody_pred_failure,
        prot_ver=lambda pp: pp.cpp_protocol_version,
        max_block_ex_units=lambda pp: pp.cpp_max_block_ex_units.un_ord_ex_units,
        d=lambda _pp: Fraction(0),  # ppDG = to (const minBound) (Conway/PParams.hs:857)
        total_ex_units=lambda tx: get_total_ex_units(tx.wits),
    )


def _bbody_rule(sts: type[BBODY]) -> Callable[[Rule], Any]:
    def rule(r: Rule) -> Any:
        from vibe.cardano.ledger.eras.alonzo.rules.bbody import bbody_transition

        ctx = r.judgment_context()
        body = ctx.signal.block.block_body
        txs = tx_seq_block_body(body) if body.abb_tx_bodies else ()
        conway_bbody_transition(r, txs, sts.ref_script_size)
        return bbody_transition(
            r, _conway_era_view(sts.ledgers), ctx.env, ctx.state, ctx.signal.block, txs
        )

    return rule


class BBODY(STS):
    """``instance STS (BBODY ConwayEra)`` (C:250-286).

    Environment ``BbodyEnv``; state ``ShelleyBbodyState``; signal
    ``PraosBbodySignal``; ``BaseM`` ``ShelleyBase`` (``Globals``: ``networkId``,
    ``epochInfo``, ``systemStart``); ``PredicateFailure`` :data:`ConwayBbodyPredFailure`;
    ``Event`` ``AlonzoBbodyEvent``. One transition rule: Conway's prelude, then
    Alonzo's ``bbodyTransition``.

    ``ledgers`` is the embedded ``EraRule "LEDGERS" ConwayEra`` (``conway_ledgers()``:
    Shelley's LEDGERS over Conway's LEDGER, ``type instance EraRule "LEDGERS" ConwayEra =
    Babbage.LEDGERS ConwayEra``, vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Era.hs:243,
    the re-exported Shelley rule);
    ``ref_script_size`` reads an output's reference script size. :func:`make_conway_bbody`
    replaces either.
    """

    name = "BBODY"
    ledgers: ClassVar[type[STS]] = conway_ledgers()
    ref_script_size: ClassVar[RefScriptSize] = staticmethod(ref_script_original_size)  # type: ignore[assignment]

    @classmethod
    def transition_rules(cls) -> Sequence[Callable[[Rule], Any]]:
        return (_bbody_rule(cls),)

    @classmethod
    def wrap_failed(cls, sub: type[STS], failure: Any) -> Any:
        """``wrapFailed = LedgersFailure`` (C:332-341)."""
        if sub is cls.ledgers:
            return LedgersFailure(failure)
        return super().wrap_failed(sub, failure)

    @classmethod
    def wrap_event(cls, sub: type[STS], event: Any) -> Any:
        """``wrapEvent = Alonzo.ShelleyInAlonzoEvent . Shelley.LedgersEvent`` (C:341)."""
        from vibe.cardano.ledger.eras.alonzo.rules.bbody import ShelleyInAlonzoEvent
        from vibe.cardano.ledger.eras.shelley.rules.bbody import LedgersEvent

        if sub is cls.ledgers:
            return ShelleyInAlonzoEvent(LedgersEvent(event))
        return super().wrap_event(sub, event)


def make_conway_bbody(
    ledgers: type[STS], ref_script_size: RefScriptSize | None = None
) -> type[BBODY]:
    """Conway's BBODY over the given LEDGERS rule (the real one: ``conway_ledgers()``).

    ``ref_script_size`` defaults to :func:`ref_script_original_size`.
    """
    attrs: dict[str, Any] = {"ledgers": ledgers}
    if ref_script_size is not None:
        attrs["ref_script_size"] = staticmethod(ref_script_size)
    return type("BBODY", (BBODY,), attrs)
