"""Conway's LEDGER rule: one transaction's CERTS, GOV and UTXOW, with the treasury, the
reference-script size and the withdrawal checks around them.

Ports, at the cardano-node 11.2.4 pins (cardano-ledger 8af7a3a9), from
vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Ledger.hs
(``L`` below):

* ``ConwayLedgerPredFailure`` (L:121-131) with its ``EncCBOR`` (L:236-255). Its
  ``DecCBOR`` (L:257-275) is held off to M7.8.10, the LocalTxSubmission client, the only
  reader of an ``ApplyTxError`` (``ApplyTxError.from_cbor``);
* ``shelleyToConwayLedgerPredFailure`` (L:196-202), the ``InjectRuleFailure "LEDGER"``
  of ``ShelleyLedgerPredFailure``;
* ``ConwayLedgerEvent`` (L:277-281);
* ``instance STS (LEDGER ConwayEra)`` (L:297-333), ``conwayLedgerTransitionTRC``
  (L:335-451), ``validateTreasuryValue`` (L:453-465), ``validateRefScriptSize``
  (L:467-481), ``validateWithdrawalsDelegated`` (L:483-498);
* ``Embed UTXOW LEDGER`` (L:531-551), ``Embed CERTS LEDGER`` (L:553-570),
  ``Embed GOV LEDGER`` (L:599-611); ``Embed LEDGER LEDGERS`` (L:572-597) is
  :func:`conway_ledgers`, Shelley's LEDGERS over this rule;
* Shelley's ``testIncompleteAndMissingWithdrawals``
  (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Ledger.hs:356-374);
* ``mkStAnnTx = mkAlonzoStAnnTx`` for Conway
  (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway.hs:53,
  vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo.hs:127-170):
  :func:`conway_mk_st_ann_tx`.

The rule's ``assertions`` (``shelleyLedgerAssertions``, the deposit-pot check) are not
ported: the node runs with ``globalAssertionPolicy`` off.

Nothing on the live path calls this module before checkpoint C2 (M7.8.9).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar

from vibe.cardano.binary.encoder import Encoder, encode_list, encode_map
from vibe.cardano.ledger.core.base_types import Mismatch
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.small_steps import STS, TRC, Rule

__all__ = [
    "LEDGER",
    "CertsEvent",
    "ConwayCertsFailure",
    "ConwayGovFailure",
    "ConwayIncompleteWithdrawals",
    "ConwayLedgerPredFailure",
    "ConwayMempoolFailure",
    "ConwayTreasuryValueMismatch",
    "ConwayTxRefScriptsSizeTooBig",
    "ConwayUtxowFailure",
    "ConwayWdrlNotDelegatedToDRep",
    "ConwayWithdrawalsMissingAccounts",
    "GovEvent",
    "UtxowEvent",
    "conway_ledger_transition_trc",
    "conway_ledgers",
    "conway_mk_st_ann_tx",
    "enc_conway_ledger_pred_failure",
    "epoch_from_slot",
    "show_credential",
    "test_incomplete_and_missing_withdrawals",
    "validate_ref_script_size",
    "validate_treasury_value",
    "validate_withdrawals_delegated",
]


def _account_key(a: Any) -> Any:
    from vibe.cardano.ledger.eras.conway.governance._wire import account_address_key

    return account_address_key(a)


def _enc_account(e: Encoder, a: Any) -> None:
    """``EncCBOR AccountAddress``: its serialised bytes (Address.hs, ``putAccountAddress``)."""
    from vibe.cardano.ledger.core.address import serialise_account_address

    e.encode_bytes(serialise_account_address(a))


def _enc_coin(e: Encoder, c: Any) -> None:
    e.encode_integer(int(getattr(c, "un_coin", c)))


def _enc_enc(e: Encoder, write: Callable[[Any], None]) -> None:
    """Splice what an ``Enc`` writer (the rules' other encoder API) writes."""
    from vibe.cardano.ledger.core._encoder import Enc

    inner = Enc(int(e.version))
    write(inner)
    e.encode_pre_encoded(inner.result())


# ---------------------------------------------------------------------------
# ConwayLedgerPredFailure (L:121-131), EncCBOR (L:236-255)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ConwayUtxowFailure:
    """``ConwayUtxowFailure (PredicateFailure (EraRule "UTXOW" era))``: tag 1."""

    TAG: ClassVar[int] = 1
    failure: Any

    def enc_cbor(self, e: Encoder) -> None:
        from vibe.cardano.ledger.eras.conway.rules.utxow import enc_conway_utxow_pred_failure

        e.encode_list_len(2)
        e.encode_word(self.TAG)
        enc_conway_utxow_pred_failure(e, self.failure)


@dataclass(frozen=True, slots=True)
class ConwayCertsFailure:
    """``ConwayCertsFailure (PredicateFailure (EraRule "CERTS" era))``: tag 2."""

    TAG: ClassVar[int] = 2
    failure: Any

    def enc_cbor(self, e: Encoder) -> None:
        from vibe.cardano.ledger.eras.conway.rules.certs import enc_conway_certs_pred_failure

        e.encode_list_len(2)
        e.encode_word(self.TAG)
        _enc_enc(e, lambda x: enc_conway_certs_pred_failure(x, self.failure))


@dataclass(frozen=True, slots=True)
class ConwayGovFailure:
    """``ConwayGovFailure (PredicateFailure (EraRule "GOV" era))``: tag 3."""

    TAG: ClassVar[int] = 3
    failure: Any

    def enc_cbor(self, e: Encoder) -> None:
        from vibe.cardano.ledger.eras.conway.rules.gov import enc_conway_gov_pred_failure

        e.encode_list_len(2)
        e.encode_word(self.TAG)
        _enc_enc(e, lambda x: enc_conway_gov_pred_failure(x, self.failure))


@dataclass(frozen=True, slots=True)
class ConwayWdrlNotDelegatedToDRep:
    """``ConwayWdrlNotDelegatedToDRep (NonEmpty (KeyHash Staking))``: tag 4, the key hashes in
    withdrawal (``Map``) order, as a list (``EncCBOR NonEmpty = encCBOR . toList``).
    """

    TAG: ClassVar[int] = 4
    key_hashes: tuple[Any, ...]

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(2)
        e.encode_word(self.TAG)
        encode_list(e, lambda e, k: e.encode_bytes(bytes(k)), self.key_hashes)


@dataclass(frozen=True, slots=True)
class ConwayTreasuryValueMismatch:
    """``ConwayTreasuryValueMismatch (Mismatch RelEQ Coin)``: tag 5, serialised in reverse
    (``ToGroup (swapMismatch mm)``): ``[5, expected, supplied]``.
    """

    TAG: ClassVar[int] = 5
    supplied: Coin
    expected: Coin

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(3)
        e.encode_word(self.TAG)
        _enc_coin(e, self.expected)
        _enc_coin(e, self.supplied)


@dataclass(frozen=True, slots=True)
class ConwayTxRefScriptsSizeTooBig:
    """``ConwayTxRefScriptsSizeTooBig (Mismatch RelLTEQ Int)``: tag 6, ``[6, supplied, expected]``."""

    TAG: ClassVar[int] = 6
    supplied: int
    expected: int

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(3)
        e.encode_word(self.TAG)
        e.encode_int(self.supplied)
        e.encode_int(self.expected)


@dataclass(frozen=True, slots=True)
class ConwayMempoolFailure:
    """``ConwayMempoolFailure Text``: tag 7."""

    TAG: ClassVar[int] = 7
    text: str

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(2)
        e.encode_word(self.TAG)
        e.encode_string(self.text)


@dataclass(frozen=True, slots=True)
class ConwayWithdrawalsMissingAccounts:
    """``ConwayWithdrawalsMissingAccounts Withdrawals``: tag 8, ``Map AccountAddress Coin``."""

    TAG: ClassVar[int] = 8
    withdrawals: Mapping[Any, int]

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(2)
        e.encode_word(self.TAG)
        encode_map(e, _enc_account, _enc_coin, self.withdrawals, key=_account_key)


@dataclass(frozen=True, slots=True)
class ConwayIncompleteWithdrawals:
    """``ConwayIncompleteWithdrawals (NonEmptyMap AccountAddress (Mismatch RelEQ Coin))``:
    tag 9; each ``Mismatch`` is the record ``[supplied, expected]``.
    """

    TAG: ClassVar[int] = 9
    withdrawals: Mapping[Any, Mismatch[Coin]]

    def enc_cbor(self, e: Encoder) -> None:
        def mismatch(e: Encoder, m: Mismatch[Coin]) -> None:
            e.encode_list_len(2)
            _enc_coin(e, m.supplied)
            _enc_coin(e, m.expected)

        e.encode_list_len(2)
        e.encode_word(self.TAG)
        encode_map(e, _enc_account, mismatch, self.withdrawals, key=_account_key)


ConwayLedgerPredFailure = (
    ConwayUtxowFailure
    | ConwayCertsFailure
    | ConwayGovFailure
    | ConwayWdrlNotDelegatedToDRep
    | ConwayTreasuryValueMismatch
    | ConwayTxRefScriptsSizeTooBig
    | ConwayMempoolFailure
    | ConwayWithdrawalsMissingAccounts
    | ConwayIncompleteWithdrawals
)
"""``data ConwayLedgerPredFailure era`` (L:121-131)."""


def enc_conway_ledger_pred_failure(e: Encoder, f: ConwayLedgerPredFailure) -> None:
    """``EncCBOR (ConwayLedgerPredFailure era)`` (L:236-255)."""
    f.enc_cbor(e)


# ---------------------------------------------------------------------------
# ConwayLedgerEvent (L:277-281)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class UtxowEvent:
    """``UtxowEvent (Event (EraRule "UTXOW" era))``."""

    event: Any


@dataclass(frozen=True, slots=True)
class CertsEvent:
    """``CertsEvent (Event (EraRule "CERTS" era))``."""

    event: Any


@dataclass(frozen=True, slots=True)
class GovEvent:
    """``GovEvent (Event (EraRule "GOV" era))``."""

    event: Any


# ---------------------------------------------------------------------------
# Haskell's show of a credential list (the MEMPOOL text)
# ---------------------------------------------------------------------------


def show_credential(c: Any) -> str:
    """Haskell's derived ``Show (Credential kr)`` (Credential.hs:98-101):
    ``KeyHashObj (KeyHash {unKeyHash = "<hex>"})`` or ``ScriptHashObj (ScriptHash "<hex>")``.
    """
    from vibe.cardano.ledger.core.credential import cred_ord

    rank, h = cred_ord(c)
    if rank == 0:
        return f'ScriptHashObj (ScriptHash "{bytes(h).hex()}")'
    return f'KeyHashObj (KeyHash {{unKeyHash = "{bytes(h).hex()}"}})'


# ---------------------------------------------------------------------------
# The checks (L:453-498; Shelley Ledger.hs:356-374)
# ---------------------------------------------------------------------------


def validate_treasury_value(body: Any, actual_treasury: Coin) -> list[ConwayLedgerPredFailure]:
    """A submitted ``currentTreasuryValue`` must equal the chain's treasury.

    Haskell: ``validateTreasuryValue`` (L:453-465).
    """
    submitted = body.raw.current_treasury_value
    if submitted is None or Coin(submitted) == actual_treasury:
        return []
    return [ConwayTreasuryValueMismatch(supplied=Coin(submitted), expected=actual_treasury)]


def validate_ref_script_size(pp: Any, utxo: Any, tx: Any) -> list[ConwayLedgerPredFailure]:
    """``txNonDistinctRefScriptsSize utxo tx <= ppMaxRefScriptSizePerTxG`` (200 KiB in Conway).

    Haskell: ``validateRefScriptSize`` (L:467-481).
    """
    from vibe.cardano.ledger.eras.conway.pparams import MAX_REF_SCRIPT_SIZE_PER_TX
    from vibe.cardano.ledger.eras.conway.rules.bbody import ref_script_original_size
    from vibe.cardano.ledger.eras.conway.utxo import tx_non_distinct_ref_scripts_size

    raw = tx.body.raw
    total = tx_non_distinct_ref_scripts_size(
        utxo, raw.spend_inputs, raw.reference_inputs, ref_script_original_size
    )
    if total <= MAX_REF_SCRIPT_SIZE_PER_TX:
        return []
    return [ConwayTxRefScriptsSizeTooBig(supplied=total, expected=MAX_REF_SCRIPT_SIZE_PER_TX)]


def validate_withdrawals_delegated(accounts: Any, tx: Any) -> list[ConwayLedgerPredFailure]:
    """Key-hash withdrawals whose account has no DRep delegation (missing accounts count).

    ``Map.toList`` order of the withdrawals, script credentials skipped (``credKeyHash``).

    Haskell: ``validateWithdrawalsDelegated`` (L:483-498).
    """
    from vibe.cardano.core_types import KeyHash
    from vibe.cardano.ledger.core.credential import cred_ord

    amap = accounts.accounts_map
    out = []
    for addr in sorted(tx.body.raw.withdrawals, key=_account_key):
        cred = addr.account_id.credential
        rank, h = cred_ord(cred)
        if rank == 0:
            continue
        st = amap.get(cred)
        if st is None or st.drep_delegation is None:
            out.append(KeyHash(h))
    return [ConwayWdrlNotDelegatedToDRep(tuple(out))] if out else []


def test_incomplete_and_missing_withdrawals(r: Rule, accounts: Any, withdrawals: Any) -> None:
    """Missing accounts (tag 8), then withdrawals that do not drain the account (tag 9).

    Haskell: ``testIncompleteAndMissingWithdrawals`` (Shelley/Rules/Ledger.hs:356-374), its
    failures injected by ``shelleyToConwayLedgerPredFailure`` (L:196-202).
    """
    from vibe.cardano.ledger.core.state.account import withdrawals_that_do_not_drain_accounts

    network = r.lift_sts(lambda g: g.network_id)
    bad = withdrawals_that_do_not_drain_accounts(withdrawals, network, accounts)
    missing, incomplete = ({}, {}) if bad is None else bad
    r.fail_on_non_empty_map(missing, ConwayWithdrawalsMissingAccounts)
    r.fail_on_non_empty_map(incomplete, ConwayIncompleteWithdrawals)


test_incomplete_and_missing_withdrawals.__test__ = False  # type: ignore[attr-defined]


def epoch_from_slot(r: Rule, slot: int) -> int:
    """``epochFromSlot``: ``epochInfoEpoch`` of the ``Globals`` epoch info (Slot.hs)."""
    return int(r.lift_sts(lambda g: g.epoch_info).epoch_info_epoch(slot))


# ---------------------------------------------------------------------------
# conwayLedgerTransitionTRC (L:335-451)
# ---------------------------------------------------------------------------


def _gov_state(utxo_state: Any) -> Any:
    from vibe.cardano.ledger.eras.conway.governance.state import ConwayGovState

    gs = utxo_state.utxos_gov_state
    if not isinstance(gs, ConwayGovState):
        raise TypeError("LEDGER needs a typed ConwayGovState (mk_mempool_state decodes it)")
    return gs


def conway_ledger_transition_trc(r: Rule, sts: type[STS]) -> Any:
    """``conwayLedgerTransitionTRC`` (L:335-451) for the rule ``sts`` (``someLEDGER``).

    For a ``Phase2Valid`` transaction: the treasury and reference-script checks, from PV 10
    the DRep-delegation check of the withdrawals (on the accounts before CERTS), the
    withdrawal checks, the DRep-expiry updates and draining of the withdrawn accounts, then
    CERTS and GOV; the proposals GOV returns go into the gov state. Then UTXOW, with the
    certificate state from *before* CERTS in its environment (it computes the refunds).
    A ``Phase2Invalid`` transaction runs UTXOW only.
    """
    from vibe.cardano.ledger.core.rules.validation_mode import run_test
    from vibe.cardano.ledger.core.state.account import drain_accounts
    from vibe.cardano.ledger.eras.conway.era import hardfork_conway_bootstrap_phase
    from vibe.cardano.ledger.eras.conway.governance.proposals import proposals_with_purpose
    from vibe.cardano.ledger.eras.conway.rules.certs import (
        CERTS,
        CertsEnv,
        update_dormant_drep_expiries,
        update_voting_drep_expiries,
    )
    from vibe.cardano.ledger.eras.conway.rules.gov import GOV, GovEnv, GovSignal
    from vibe.cardano.ledger.eras.conway.rules.utxow import UTXOW
    from vibe.cardano.ledger.eras.shelley.ledger_state import LedgerState
    from vibe.cardano.ledger.eras.shelley.rules.utxo import UtxoEnv

    ctx = r.judgment_context()
    env, state, st_ann_tx = ctx.env, ctx.state, ctx.signal
    slot, pp = env.ledger_slot_no, env.ledger_pp
    utxo_state, cert_state = state.ls_utxo_state, state.ls_cert_state
    tx = st_ann_tx.tx
    cur_epoch = env.ledger_epoch_no
    if cur_epoch is None:
        cur_epoch = epoch_from_slot(r, slot)

    utxo_state1, cert_state_after = utxo_state, cert_state
    if tx.is_valid:
        body = tx.body
        raw = body.raw
        ident = _identity
        run_test(r, ident, validate_treasury_value(body, _treasury(env.ledger_account)))
        run_test(r, ident, validate_ref_script_size(pp, utxo_state.utxos_utxo, tx))
        gov_state = _gov_state(utxo_state)
        committee = gov_state.cgs_committee
        proposals = gov_state.cgs_proposals
        committee_proposals = proposals_with_purpose("gr_committee", proposals)
        accounts = cert_state.conway_cert_d_state.ds_accounts
        if not hardfork_conway_bootstrap_phase(pp.cpp_protocol_version):
            run_test(r, ident, validate_withdrawals_delegated(accounts, tx))
        withdrawals = raw.withdrawals
        test_incomplete_and_missing_withdrawals(r, accounts, withdrawals)
        cs1 = update_dormant_drep_expiries(tx, cur_epoch, cert_state)
        cs1 = update_voting_drep_expiries(tx, cur_epoch, pp.cpp_d_rep_activity, cs1)
        dstate = cs1.conway_cert_d_state
        drained = drain_accounts(withdrawals, dstate.ds_accounts)
        if drained is not dstate.ds_accounts:
            cs1 = dataclasses.replace(
                cs1, conway_cert_d_state=dataclasses.replace(dstate, ds_accounts=drained)
            )
        certs_env = CertsEnv(pp, cur_epoch, committee, committee_proposals)
        cert_state_after = r.trans(CERTS, TRC(certs_env, cs1, tuple(raw.certs)))
        gov_signal = GovSignal(
            raw.voting_procedures, tuple(raw.proposal_procedures), tuple(raw.certs)
        )
        gov_env = GovEnv(
            body.tx_id(),
            cur_epoch,
            pp,
            gov_state.cgs_constitution.guardrails_script_hash,
            cert_state_after,
            committee,
        )
        proposals_state = r.trans(GOV, TRC(gov_env, proposals, gov_signal))
        utxo_state1 = dataclasses.replace(
            utxo_state,
            utxos_gov_state=dataclasses.replace(gov_state, cgs_proposals=proposals_state),
        )
    utxo_state2 = r.trans(UTXOW, TRC(UtxoEnv(slot, pp, cert_state), utxo_state1, st_ann_tx))
    return LedgerState(utxo_state2, cert_state_after)


def _treasury(account: Any) -> Coin:
    """``chainAccountState ^. casTreasuryL``."""
    t = account.cas_treasury
    return t if isinstance(t, Coin) else Coin(int(t))


def _identity(x: Any) -> Any:
    return x


class LEDGER(STS):
    """``instance STS (LEDGER ConwayEra)`` (L:297-333).

    Environment ``LedgerEnv`` (:class:`vibe.cardano.ledger.api.mempool.LedgerEnv`), state
    ``LedgerState``, signal ``StAnnTx TopTx`` (an
    :class:`~vibe.cardano.ledger.eras.alonzo.tx.AlonzoStAnnTx`), failure
    :data:`ConwayLedgerPredFailure`, event ``ConwayLedgerEvent``; one transition rule,
    ``conwayLedgerTransition`` (L:500-529). ``Embed UTXOW/CERTS/GOV LEDGER`` (L:531-570,
    599-611):
    ``ConwayUtxowFailure``/``UtxowEvent``, ``ConwayCertsFailure``/``CertsEvent``,
    ``ConwayGovFailure``/``GovEvent``.
    """

    name = "LEDGER"

    @classmethod
    def transition_rules(cls) -> Sequence[Callable[[Rule], Any]]:
        return (lambda r: conway_ledger_transition_trc(r, cls),)

    @classmethod
    def wrap_failed(cls, sub: type[STS], failure: Any) -> Any:
        from vibe.cardano.ledger.eras.conway.rules.certs import CERTS
        from vibe.cardano.ledger.eras.conway.rules.gov import GOV
        from vibe.cardano.ledger.eras.conway.rules.utxow import UTXOW

        if sub is UTXOW:
            return ConwayUtxowFailure(failure)
        if sub is CERTS:
            return ConwayCertsFailure(failure)
        if sub is GOV:
            return ConwayGovFailure(failure)
        return super().wrap_failed(sub, failure)

    @classmethod
    def wrap_event(cls, sub: type[STS], event: Any) -> Any:
        from vibe.cardano.ledger.eras.conway.rules.certs import CERTS
        from vibe.cardano.ledger.eras.conway.rules.gov import GOV
        from vibe.cardano.ledger.eras.conway.rules.utxow import UTXOW

        if sub is UTXOW:
            return UtxowEvent(event)
        if sub is CERTS:
            return CertsEvent(event)
        if sub is GOV:
            return GovEvent(event)
        return super().wrap_event(sub, event)


# ---------------------------------------------------------------------------
# mkStAnnTx (Conway.hs:53 = mkAlonzoStAnnTx, Alonzo.hs:127-170) and LEDGERS
# ---------------------------------------------------------------------------


def conway_mk_st_ann_tx(
    epoch_info: Any, system_start: Any, pp: Any, utxo: Any, cache: Mapping[Any, Any], tx: Any
) -> Any:
    """``mkStAnnTx`` of ``ApplyTx ConwayEra``: ``mkAlonzoStAnnTx`` with Conway's
    ``getScriptsNeeded`` (``getConwayScriptsNeeded``), ``getScriptsProvided``
    (``getBabbageScriptsProvided``) and the Plutus languages used.

    A transaction that provides a Plutus script raises ``NotImplementedError("m7.4.9b")``
    (the phase-2 seam: script evaluation is module 4.9b's).
    """
    from vibe.cardano.ledger.eras.alonzo.tx import mk_alonzo_st_ann_tx
    from vibe.cardano.ledger.eras.conway.rules.utxow import st_ann_tx_fields

    needed, provided, langs = st_ann_tx_fields(utxo, tx)
    return mk_alonzo_st_ann_tx(
        epoch_info,
        system_start,
        pp,
        utxo,
        cache,
        tx,
        scripts_needed=needed,
        scripts_provided=provided,
        plutus_languages_used=langs,
    )


def conway_ledgers() -> type[STS]:
    """``EraRule "LEDGERS" ConwayEra``: Shelley's LEDGERS over this LEDGER and
    :func:`conway_mk_st_ann_tx` (``Embed LEDGER LEDGERS``: ``LedgerFailure``/``LedgerEvent``,
    L:572-597).
    """
    from vibe.cardano.ledger.eras.shelley.rules.ledgers import make_ledgers

    return make_ledgers(LEDGER, conway_mk_st_ann_tx)
