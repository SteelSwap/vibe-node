"""Babbage's UTXOW: its failures, its script checks and ``babbageUtxowTransition``.

Ports, at the cardano-node 11.2.4 pins (cardano-ledger 8af7a3a9), from
vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/Rules/Utxow.hs
(``Utxow.hs`` below):

* ``BabbageUtxowPredFailure`` (Utxow.hs:85-99), one class per constructor in
  constructor order (no CBOR: Conway injects them,
  ``babbageToConwayUtxowPredFailure``,
  vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Utxow.hs:289-298);
* ``babbageMissingScripts`` (Utxow.hs:208-223), ``validateFailedBabbageScripts``
  (Utxow.hs:226-244), ``validateScriptsWellFormed`` and
  ``validateScriptsWellFormedTxOuts`` (Utxow.hs:249-291);
* ``babbageUtxowTransition`` (Utxow.hs:323-406), Conway's UTXOW transition
  (``transitionRules = [Babbage.babbageUtxowTransition @era]``, Conway Utxow.hs:209).
  vibe runs it at ``ConwayEra`` only, so the era's class methods are Conway's:
  ``getWitsVKeyNeeded = getConwayWitsVKeyNeeded``, ``getSupplementalDataHashes =
  getBabbageSupplementalDataHashes``, ``validateTxAuxData = validateAlonzoTxAuxData``,
  and the injections into ``ConwayUtxowPredFailure``.

The judgment context is Haskell's: environment ``Shelley.UtxoEnv`` (``ue_slot``,
``ue_pparams``, ``ue_cert_state``; m7.4.9a's
``vibe.cardano.ledger.eras.shelley.rules.utxo.UtxoEnv``), state ``UTxOState``
(:class:`vibe.cardano.ledger.eras.shelley.ledger_state.UTxOState`), signal the
transaction's ``StAnnTx`` (``AlonzoStAnnTx``: ``tx`` a
:class:`vibe.cardano.ledger.eras.conway.tx.ConwayTx`, ``scripts_needed``,
``scripts_provided``, ``plutus_languages_used``, ``plutus_runnable_cache``; m7.4.9a's
``vibe.cardano.ledger.eras.alonzo.tx.AlonzoStAnnTx``, built by
:func:`vibe.cardano.ledger.eras.conway.rules.utxow.st_ann_tx_fields`).

Nothing on the live path calls this module before checkpoint C2.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from vibe.cardano.ledger.core.rules.validation_mode import run_test, run_test_on_signal
from vibe.cardano.ledger.eras.allegra.scripts import ValidityInterval
from vibe.cardano.ledger.eras.alonzo.scripts import TimelockScript, hash_script
from vibe.cardano.ledger.eras.alonzo.tx_aux_data import is_valid_script
from vibe.cardano.ledger.eras.shelley.rules.utxow import (
    ExtraneousScriptWitnessesUTXOW,
    MissingScriptWitnessesUTXOW,
    ScriptWitnessNotValidatingUTXOW,
    ShelleyUtxowPredFailure,
    validate_native_script,
)

if TYPE_CHECKING:
    from vibe.cardano.core_types import ScriptHash, TxOut, WitVKey
    from vibe.cardano.ledger.core.base_types import Mismatch
    from vibe.cardano.ledger.eras.alonzo.utxo import ScriptsProvided
    from vibe.cardano.ledger.small_steps import Rule

__all__ = [
    "AlonzoInBabbageUtxowPredFailure",
    "BabbageUtxowPredFailure",
    "MalformedReferenceScripts",
    "MalformedScriptWitnesses",
    "ScriptIntegrityHashMismatch",
    "UtxoFailure",
    "babbage_missing_scripts",
    "babbage_utxow_transition",
    "validate_failed_babbage_scripts",
    "validate_scripts_well_formed_tx_outs",
]

# ---------------------------------------------------------------------------
# BabbageUtxowPredFailure (Utxow.hs:85-99)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AlonzoInBabbageUtxowPredFailure:
    """``AlonzoInBabbageUtxowPredFailure (AlonzoUtxowPredFailure era)``."""

    failure: Any


@dataclass(frozen=True, slots=True)
class UtxoFailure:
    """``UtxoFailure (PredicateFailure (EraRule "UTXO" era))``."""

    failure: Any


@dataclass(frozen=True, slots=True)
class MalformedScriptWitnesses:
    """``MalformedScriptWitnesses (NonEmptySet ScriptHash)``: witness scripts that do not decode."""

    script_hashes: frozenset[ScriptHash]


@dataclass(frozen=True, slots=True)
class MalformedReferenceScripts:
    """``MalformedReferenceScripts (NonEmptySet ScriptHash)``: output reference scripts that
    do not decode.
    """

    script_hashes: frozenset[ScriptHash]


@dataclass(frozen=True, slots=True)
class ScriptIntegrityHashMismatch:
    """``ScriptIntegrityHashMismatch (Mismatch RelEQ (StrictMaybe ScriptIntegrityHash))
    (StrictMaybe ByteString)``.
    """

    mismatch: Mismatch[Any]
    expected_bytes: bytes | None


BabbageUtxowPredFailure = (
    AlonzoInBabbageUtxowPredFailure
    | UtxoFailure
    | MalformedScriptWitnesses
    | MalformedReferenceScripts
    | ScriptIntegrityHashMismatch
)
"""``data BabbageUtxowPredFailure era`` (Utxow.hs:85-99), in constructor order."""

# ---------------------------------------------------------------------------
# Validators
# ---------------------------------------------------------------------------


def babbage_missing_scripts(
    needed: frozenset[ScriptHash], refs: frozenset[ScriptHash], received: frozenset[ScriptHash]
) -> list[ShelleyUtxowPredFailure]:
    """``babbageMissingScripts`` (Utxow.hs:208-223): extraneous first, then missing.

    The needed scripts not provided by reference (``neededNonRefs``) must be exactly the
    witness scripts.
    """
    needed_non_refs = needed - refs
    missing = needed_non_refs - received
    extra = received - needed_non_refs
    out: list[ShelleyUtxowPredFailure] = []
    if extra:
        out.append(ExtraneousScriptWitnessesUTXOW(extra))
    if missing:
        out.append(MissingScriptWitnessesUTXOW(missing))
    return out


def validate_failed_babbage_scripts(
    provided: ScriptsProvided,
    needed: frozenset[ScriptHash],
    addr_tx_wits: Iterable[WitVKey],
    vi: ValidityInterval,
) -> list[ShelleyUtxowPredFailure]:
    """``validateFailedBabbageScripts`` (Utxow.hs:226-244): every provided native script that is
    needed and does not validate (``validateNativeScript``).
    """
    wits = tuple(addr_tx_wits)
    failed = frozenset(
        h
        for h, s in provided.items()
        if isinstance(s, TimelockScript)
        and h in needed
        and not validate_native_script(wits, vi, s)
    )
    return [ScriptWitnessNotValidatingUTXOW(failed)] if failed else []


def validate_scripts_well_formed_tx_outs(
    cache: Mapping[ScriptHash, Any],
    pv_major: int,
    wit_scripts: Mapping[ScriptHash, Any],
    tx_outs: Iterable[TxOut],
) -> list[BabbageUtxowPredFailure]:
    """``validateScriptsWellFormedTxOuts`` (Utxow.hs:269-291).

    ``MalformedScriptWitnesses`` for the witness scripts that are not valid
    (``isValidScript``), then ``MalformedReferenceScripts`` for the outputs' reference
    scripts, each keyed by ``hashScript``. Called by ``validateScriptsWellFormed``
    (Utxow.hs:249-267) with the outputs and the collateral return.
    """
    from vibe.cardano.ledger.core.tx_out import tx_out_from_wire
    from vibe.cardano.ledger.eras.babbage.utxo import compact_script

    refs: dict[ScriptHash, Any] = {}
    for out in tx_outs:
        ref = tx_out_from_wire(out).reference_script()
        if ref is not None:
            script = compact_script(ref)
            refs[hash_script(script)] = script

    def invalid(scripts: Mapping[ScriptHash, Any]) -> frozenset[ScriptHash]:
        return frozenset(
            h for h, s in scripts.items() if not is_valid_script(cache, pv_major, h, s)
        )

    out: list[BabbageUtxowPredFailure] = []
    bad_wits = invalid(wit_scripts)
    if bad_wits:
        out.append(MalformedScriptWitnesses(bad_wits))
    bad_refs = invalid(refs)
    if bad_refs:
        out.append(MalformedReferenceScripts(bad_refs))
    return out


# ---------------------------------------------------------------------------
# babbageUtxowTransition (Utxow.hs:323-406)
# ---------------------------------------------------------------------------


def babbage_utxow_transition(r: Rule) -> Any:
    """``babbageUtxowTransition`` (Utxow.hs:343-406), at ``ConwayEra``.

    The checks in Haskell's order, then the UTXO sub-rule on the same context; every
    check runs whatever the earlier ones found, and the four on the signal alone
    (``runTestOnSignal``) are skipped when static checks are (``lblStatic``).
    """
    from vibe.cardano.ledger.eras.alonzo.rules.utxow import (
        check_script_integrity_hash,
        has_exact_set_of_redeemers,
        missing_required_datums,
    )
    from vibe.cardano.ledger.eras.babbage.utxo import (
        get_babbage_supplemental_data_hashes,
        get_reference_scripts,
    )
    from vibe.cardano.ledger.eras.conway.rules import utxow as conway
    from vibe.cardano.ledger.eras.conway.utxo import (
        get_conway_wits_vkey_needed,
        get_scripts_hashes_needed,
    )
    from vibe.cardano.ledger.eras.shelley.rules.utxow import (
        validate_metadata,
        validate_needed_witnesses,
        validate_verified_wits,
    )
    from vibe.cardano.ledger.small_steps import TRC

    ctx = r.judgment_context()
    env, u, st = ctx.env, ctx.state, ctx.signal
    pp = env.ue_pparams
    pv_major = pp.cpp_protocol_version.major
    tx = st.tx
    body = tx.body.raw
    utxo = u.utxos_utxo
    wits = conway.tx_wits_fields(tx)
    wits_key_hashes = conway.key_hash_witnesses_tx_wits(wits)
    inputs = body.reference_inputs | body.spend_inputs
    vi = ValidityInterval(body.invalid_before, body.invalid_hereafter)
    inject = conway.inject_failure

    scripts_needed = st.scripts_needed
    scripts_provided = st.scripts_provided
    script_hashes_needed = get_scripts_hashes_needed(scripts_needed)
    run_test(
        r,
        inject,
        validate_failed_babbage_scripts(
            scripts_provided, script_hashes_needed, wits.addr_tx_wits, vi
        ),
    )

    s_received = frozenset(wits.script_tx_wits)
    s_refs = frozenset(get_reference_scripts(utxo, inputs))
    run_test(r, inject, babbage_missing_scripts(script_hashes_needed, s_refs, s_received))

    run_test(
        r,
        inject,
        missing_required_datums(
            scripts_provided,
            utxo,
            body.spend_inputs,
            frozenset(wits.dats_tx_wits),
            get_babbage_supplemental_data_hashes(
                utxo, conway.all_sized_outputs(body), body.reference_inputs
            ),
        ),
    )

    run_test(
        r, inject, has_exact_set_of_redeemers(wits.rdmrs_keys, scripts_provided, scripts_needed)
    )

    run_test_on_signal(r, inject, lambda: validate_verified_wits(bytes(tx.tx_id()), wits))

    run_test(
        r,
        inject,
        validate_needed_witnesses(wits_key_hashes, get_conway_wits_vkey_needed(utxo, body)),
    )

    def metadata() -> list[ShelleyUtxowPredFailure]:
        aux_hash = tx.aux_data_hash()
        valid = aux_hash is None or conway.validate_tx_aux_data(st, pv_major, tx)
        return validate_metadata(body.aux_data_hash, aux_hash, valid)

    run_test_on_signal(r, inject, metadata)

    run_test_on_signal(
        r,
        inject,
        lambda: validate_scripts_well_formed_tx_outs(
            conway.plutus_runnable_cache(st),
            pv_major,
            wits.script_tx_wits,
            conway.all_sized_outputs(body),
        ),
    )

    script_integrity = conway.mk_script_integrity_tx(pp, tx, st.plutus_languages_used)
    run_test(
        r,
        inject,
        check_script_integrity_hash(body.script_integrity_hash, script_integrity, pv_major),
    )

    return r.trans(conway.utxo_rule(), TRC(env, u, st))
