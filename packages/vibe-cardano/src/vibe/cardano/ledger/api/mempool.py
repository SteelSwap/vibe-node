"""Cardano.Ledger.Shelley.API.Mempool -- the ledger's transaction API for the mempool.

Contract module (M7 rework plan §2.2, S4a row). This is what consensus's
``Ouroboros.Consensus.Shelley.Ledger.Mempool`` (``applyShelleyTx``,
``reapplyShelleyTx``) calls, and what the mempool (m7.8.7/8.9) and
LocalTxSubmission (m7.8.10) consume: ``apply_tx_with_full_validation``,
``reapply_validated_tx``, ``ApplyTxError`` and its CBOR, ``mk_mempool_env``,
``mk_mempool_state``.

Haskell: ``Cardano.Ledger.Shelley.API.Mempool``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/API/Mempool.hs),
with the Conway instance in ``Cardano.Ledger.Conway``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway.hs:48-57).
cardano-ledger-api 1.x at the 11.2.4 pin has no ``Cardano.Ledger.Api.Mempool``
module; the plan places this contract at ``ledger/api/mempool.py`` and it
mirrors the Shelley API module the node actually uses.

Only the Conway era is in scope (earlier eras are DEFER-LOW). The rule behind it is
Conway's MEMPOOL (:mod:`vibe.cardano.ledger.eras.conway.rules.mempool`) over LEDGER
(:mod:`vibe.cardano.ledger.eras.conway.rules.ledger`), m7.4.21. Nothing on the live path
calls this module before checkpoint C2. The consensus mempool instance
(:class:`vibe.cardano.consensus.shelley.mempool.ConwayLedgerSupportsMempool`, M7.8.9b)
calls it as ``applyShelleyTx`` and ``reapplyShelleyTx`` do; the node wiring is M7.8.9d.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Self

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import Globals, ProtVer, TxIx
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
    from vibe.cardano.ledger.small_steps import ValidationPolicy

__haskell_api__ = "Cardano.Ledger.Shelley.API.Mempool"

__all__ = [
    "ApplyTxError",
    "LedgerEnv",
    "MempoolEnv",
    "MempoolState",
    "Validated",
    "ValidatedTx",
    "apply_tx",
    "apply_tx_with_full_validation",
    "extract_validated_tx",
    "internal_apply_tx_with_validation",
    "internal_reapply_validated_tx",
    "mk_mempool_env",
    "mk_mempool_state",
    "reapply_tx",
    "reapply_validated_tx",
    "typed_gov_state",
]


@dataclass(frozen=True, slots=True)
class LedgerEnv:
    """``LedgerEnv era``: the environment of the LEDGER and MEMPOOL rules.

    Haskell: Cardano.Ledger.Shelley.Rules.Ledger.LedgerEnv
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Ledger.hs:102-108).
    Conway's LEDGER uses the same record. ``ledger_epoch_no`` is
    ``Maybe EpochNo`` (``None`` from :func:`mk_mempool_env`); ``ledger_account``
    is the ``ChainAccountState`` (m7.4.0b contract).
    """

    ledger_slot_no: int
    ledger_epoch_no: int | None
    ledger_ix: TxIx
    ledger_pp: ConwayPParams
    ledger_account: Any  # ChainAccountState (vibe.cardano.ledger.core.state, m7.4.0b)


#: ``type MempoolEnv era = LedgerEnv era`` (Mempool.hs:346).
MempoolEnv = LedgerEnv

#: ``type MempoolState era = LedgerState era`` (Mempool.hs:348). The type is
#: S4b's ``LedgerState`` (``vibe.cardano.ledger.eras.shelley.ledger_state``,
#: m7.4.0b); this alias is documentation only.
MempoolState = Any


@dataclass(frozen=True, slots=True)
class ApplyTxError:
    """``ApplyTxError ConwayEra = ConwayApplyTxError (NonEmpty (ConwayLedgerPredFailure ConwayEra))``.

    ``failures`` is non-empty and in the order the STS interpreter returns it.
    ``Semigroup`` (``<>``) concatenates (``+``). CBOR is the derived newtype
    encoding of the ``NonEmpty`` list: the era-local inner bytes that
    consensus wraps in the HFC era envelope (``ApplyTxErr``).

    Haskell: Cardano.Ledger.Conway.ApplyTxError (Conway.hs:48-51);
    class ApplyTx (Mempool.hs:169-259).
    """

    failures: tuple[Any, ...]

    def __post_init__(self) -> None:
        if not self.failures:
            raise ValueError("ApplyTxError holds a NonEmpty list")

    def __add__(self, other: ApplyTxError) -> ApplyTxError:
        return ApplyTxError(self.failures + other.failures)

    def to_cbor(self, version: int = 9) -> bytes:
        """``encCBOR``: the ``NonEmpty ConwayLedgerPredFailure`` as a list (``encodeList``,
        cardano-ledger-binary EncCBOR.hs:302-310), at ``version`` (the era's, 9 for Conway
        until protocol version 10's encoders differ; consensus serialises at the
        negotiated node-to-client ledger version).
        """
        from vibe.cardano.binary.decoding import Version
        from vibe.cardano.binary.encoder import Encoder, encode_list

        e = Encoder(Version(version))
        encode_list(e, lambda e, f: f.enc_cbor(e), self.failures)
        return e.result()

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        """``decCBOR``: held off (see :data:`FROM_CBOR_OWNER`).

        Raises:
            NotImplementedError: always; the typed decoders of the ~95 nested failure
                constructors are not ported.
        """
        raise NotImplementedError(f"ApplyTxError.from_cbor: {FROM_CBOR_OWNER}")


FROM_CBOR_OWNER = "m7.8.10 (LocalTxSubmission client side, the only reader of the bytes)"
"""Who ports ``DecCBOR (ApplyTxError ConwayEra)``: vibe only ever writes these bytes (the
LocalTxSubmission server's reject); a reader is needed only by a client that decodes a
reject, which is LocalTxSubmission's (M7.8.10)."""


@dataclass(frozen=True, slots=True)
class ValidatedTx:
    """``ValidatedTx era``: a tx validated against some chain state (Mempool.hs:80-90).

    ``st_ann_tx`` is the era's ``StAnnTx TopTx`` (for Conway the tx plus the
    state-derived annotation built by ``mkAlonzoStAnnTx``); ``protocol_version``
    and ``slot_no`` record where validation happened, so
    :func:`reapply_validated_tx` can force a full re-validation after a major
    protocol-version change.
    """

    st_ann_tx: Any
    protocol_version: ProtVer
    slot_no: int


def extract_validated_tx(vtx: ValidatedTx) -> Any:
    """``extractValidatedTx validatedTx = getValidatedTxStAnnTx validatedTx ^. txStAnnTxG``
    (Mempool.hs:106-107): the transaction inside the ``StAnnTx`` (for Conway the
    ``ConwayTx`` as validated, its is-valid flag as the mempool set it).
    """
    return vtx.st_ann_tx.tx


@dataclass(frozen=True, slots=True)
class Validated:
    """``newtype Validated tx`` (deprecated in Haskell; Mempool.hs:111-115)."""

    tx: Any


def typed_gov_state(gov: Any) -> Any:
    """The gov state as a ``ConwayGovState``: the ``NewEpochState`` codec keeps it as one
    undecoded term (``UndecodedGovState``), or, for a state decoded into the
    ``StateStore``, as a ``StoredPulserGovState`` (the record's bytes around the pulser's
    ``psDRepState``, which streams from the store); LEDGER reads its proposals,
    committee and constitution, so it is decoded here (``DecCBOR (ConwayGovState era)``,
    vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance.hs:341-356,
    at Conway's ``eraProtVerLow``).

    A ``StoredPulserGovState`` is decoded from :meth:`~vibe.cardano.ledger.state_store.
    snapshots.StoredPulserGovState.encoded`: the same ``EncCBOR`` bytes Haskell's record
    has, so the same value. Each call decodes again; the consensus mempool instance
    (:mod:`vibe.cardano.consensus.shelley.mempool`, m7.8.9b) decodes once per ticked
    ledger state, not once per transaction.

    Raises:
        TypeError: anything that is not a Conway gov state.
    """
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.ledger.eras.conway.governance.state import (
        ConwayGovState,
        decode_conway_gov_state,
    )
    from vibe.cardano.ledger.eras.shelley.ledger_state_codec import CONWAY, UndecodedGovState
    from vibe.cardano.ledger.state_store.snapshots import StoredPulserGovState

    if isinstance(gov, ConwayGovState):
        return gov
    if isinstance(gov, UndecodedGovState):
        raw = gov.raw
    elif isinstance(gov, StoredPulserGovState):
        raw = gov.encoded()
    else:
        raise TypeError(f"not a Conway gov state: {type(gov).__name__}")
    return decode_full(CONWAY.version, "ConwayGovState", decode_conway_gov_state, raw)


#: The name 4.21 gave it; kept for its callers.
_typed_gov_state = typed_gov_state


def mk_mempool_env(nes: Any, slot: int) -> LedgerEnv:
    """``mkMempoolEnv``: ``LedgerEnv slot Nothing minBound curPParams chainAccountState``.

    Haskell: Mempool.hs:363-376.
    """
    from vibe.cardano.ledger.core.base_types import TxIx
    from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state

    es = nes.nes_es
    return LedgerEnv(
        ledger_slot_no=int(slot),
        ledger_epoch_no=None,
        ledger_ix=TxIx(0),
        ledger_pp=cur_pparams_epoch_state(es),
        ledger_account=es.es_chain_account_state,
    )


def mk_mempool_state(nes: Any) -> Any:
    """``mkMempoolState``: ``esLState (nesEs nes)`` (Mempool.hs:384-385), with its gov
    state typed (:func:`typed_gov_state`): the same value, decoded.
    """
    import dataclasses

    ls = nes.nes_es.es_l_state
    us = ls.ls_utxo_state
    gov = typed_gov_state(us.utxos_gov_state)
    if gov is us.utxos_gov_state:
        return ls
    return dataclasses.replace(ls, ls_utxo_state=dataclasses.replace(us, utxos_gov_state=gov))


def _rule_apply_tx_validation(
    policy: ValidationPolicy, globals_: Globals, env: LedgerEnv, state: Any, st_ann_tx: Any
) -> tuple[Any, ValidatedTx] | ApplyTxError:
    """``ruleApplyTxValidation @"MEMPOOL"`` (Mempool.hs:230-262): ``applySTSOptsEither``
    with ``globalAssertionPolicy``, the policy and ``EPDiscard``; the failures wrapped in
    ``ConwayApplyTxError``.
    """
    from vibe.cardano.ledger.eras.conway.rules.mempool import MEMPOOL
    from vibe.cardano.ledger.small_steps import (
        GLOBAL_ASSERTION_POLICY,
        TRC,
        ApplySTSOpts,
        EventPolicy,
        STSFailures,
        apply_sts_opts_either,
    )

    opts = ApplySTSOpts(GLOBAL_ASSERTION_POLICY, policy, EventPolicy.EVENT_POLICY_DISCARD)
    result = apply_sts_opts_either(MEMPOOL, opts, TRC(env, state, st_ann_tx), globals_)
    if isinstance(result, STSFailures):
        return ApplyTxError(tuple(result.failures))
    vtx = ValidatedTx(st_ann_tx, env.ledger_pp.cpp_protocol_version, env.ledger_slot_no)
    return result, vtx


def internal_apply_tx_with_validation(
    policy: ValidationPolicy, globals_: Globals, env: LedgerEnv, state: Any, tx: Any
) -> tuple[Any, ValidatedTx] | ApplyTxError:
    """``internalApplyTxWithValidation`` for Conway: ``defaultApplyTxWithValidation @"MEMPOOL"``.

    ``mkStAnnTx (epochInfo globals) (systemStart globals) pp (state ^. utxoG) mempty tx``,
    then :func:`_rule_apply_tx_validation`.

    Haskell: Mempool.hs:267-293 (``defaultApplyTxWithValidation``), Conway.hs:55.

    Raises:
        NotImplementedError: the transaction provides a Plutus script (``m7.4.9b``).
    """
    from vibe.cardano.ledger.eras.conway.rules.ledger import conway_mk_st_ann_tx

    st_ann_tx = conway_mk_st_ann_tx(
        globals_.epoch_info,
        globals_.system_start,
        env.ledger_pp,
        state.ls_utxo_state.utxos_utxo,
        {},
        tx,
    )
    return _rule_apply_tx_validation(policy, globals_, env, state, st_ann_tx)


def _not_static(labels: Any) -> bool:
    from vibe.cardano.ledger.core.rules.validation_mode import LBL_STATIC

    return LBL_STATIC not in labels


def internal_reapply_validated_tx(
    globals_: Globals, env: LedgerEnv, state: Any, vtx: ValidatedTx
) -> Any | ApplyTxError:
    """``internalReapplyValidatedTx``: MEMPOOL under ``ValidateSuchThat (notElem lblStatic)``
    on the ``StAnnTx`` kept in ``vtx``.

    Haskell: Mempool.hs:298-322 (``defaultReapplyValidatedTx``), Conway.hs:57.
    """
    from vibe.cardano.ledger.small_steps import ValidateSuchThat

    out = _rule_apply_tx_validation(
        ValidateSuchThat(_not_static), globals_, env, state, vtx.st_ann_tx
    )
    return out if isinstance(out, ApplyTxError) else out[0]


def apply_tx_with_full_validation(
    globals_: Globals, env: LedgerEnv, state: Any, tx: Any
) -> tuple[Any, ValidatedTx] | ApplyTxError:
    """``applyTxWithFullValidation`` = ``internalApplyTxWithValidation ValidateAll`` (Mempool.hs:406-413).

    This is the entry point consensus's ``applyShelleyBasedTx`` calls.
    """
    from vibe.cardano.ledger.small_steps import VALIDATE_ALL

    return internal_apply_tx_with_validation(VALIDATE_ALL, globals_, env, state, tx)


def reapply_validated_tx(
    globals_: Globals, env: LedgerEnv, state: Any, vtx: ValidatedTx
) -> Any | ApplyTxError:
    """``reapplyValidatedTx`` (Mempool.hs:420-439): reapply when the major protocol version
    in ``vtx`` is the state's (``lsUTxOStateL . utxosGovStateL . curPParamsGovStateL``),
    otherwise validate fully again (a new ``StAnnTx``).
    """
    from vibe.cardano.ledger.small_steps import VALIDATE_ALL

    current = state.ls_utxo_state.utxos_gov_state.cgs_cur_pparams.cpp_protocol_version
    if vtx.protocol_version.major == current.major:
        return internal_reapply_validated_tx(globals_, env, state, vtx)
    out = internal_apply_tx_with_validation(VALIDATE_ALL, globals_, env, state, vtx.st_ann_tx.tx)
    return out if isinstance(out, ApplyTxError) else out[0]


def apply_tx(
    globals_: Globals, env: LedgerEnv, state: Any, tx: Any
) -> tuple[Any, Validated] | ApplyTxError:
    """``applyTx`` (deprecated in Haskell; Mempool.hs:447-457): full validation, the
    transaction wrapped in ``Validated``.
    """
    out = apply_tx_with_full_validation(globals_, env, state, tx)
    if isinstance(out, ApplyTxError):
        return out
    st, vtx = out
    return st, Validated(vtx.st_ann_tx.tx)


def reapply_tx(
    globals_: Globals, env: LedgerEnv, state: Any, vtx: Validated
) -> Any | ApplyTxError:
    """``reapplyTx`` (deprecated in Haskell; Mempool.hs:465-474):
    ``internalApplyTxWithValidation (ValidateSuchThat (notElem lblStatic))`` on the
    transaction, a new ``StAnnTx``.
    """
    from vibe.cardano.ledger.small_steps import ValidateSuchThat

    out = internal_apply_tx_with_validation(
        ValidateSuchThat(_not_static), globals_, env, state, vtx.tx
    )
    return out if isinstance(out, ApplyTxError) else out[0]
