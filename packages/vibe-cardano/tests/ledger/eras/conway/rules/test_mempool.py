"""Conway MEMPOOL and the Shelley mempool API (M7.4.21): the Imp ``MempoolSpec``
transcribed, ``reapplyTx`` and the consensus ``ApplyTxErr`` goldens.

Transcribed from cardano-ledger 8af7a3a9,
eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/Imp/MempoolSpec.hs (``MS`` below), on
the real devnet mempool state with signed transactions (:mod:`._imp`). The rule is
vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Mempool.hs
(``mempoolTransition``, :96-143); the API is
vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/API/Mempool.hs.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import cbor2
import pytest

from vibe.cardano.ledger.api import mempool
from vibe.cardano.ledger.eras.conway.rules.gov import UnelectedCommitteeVoters
from vibe.cardano.ledger.eras.conway.rules.ledger import (
    ConwayGovFailure,
    ConwayMempoolFailure,
    ConwayUtxowFailure,
)
from vibe.cardano.ledger.eras.conway.rules.mempool import ALL_INPUTS_SPENT
from vibe.cardano.ledger.eras.conway.rules.utxo import BadInputsUTxO
from vibe.cardano.ledger.eras.conway.rules.utxow import UtxoFailure

from ._imp import FUND, Key, TxImp

DEPOSIT = 400_000
GOV_DEPOSIT = 1_000_000
ANCHOR = ["", b"\x00" * 32]  # anchor = [url, hash]


@pytest.mark.parametrize("pv", (9, 10, 11))
def test_duplicate_transactions(pv: int) -> None:
    """MS:36-57 (``whenMajorVersionAtMost @11``): resubmitting a transaction is the
    mempool's "All inputs are spent" failure; one that shares some spent inputs fails in
    UTXO with those inputs.
    """
    imp = TxImp(pv)
    common = [imp.fresh_funded_tx_in() for _ in range(5)]
    inputs1 = [imp.fresh_funded_tx_in() for _ in range(2)]
    inputs2 = [imp.fresh_funded_tx_in() for _ in range(3)]
    tx_final = imp.tx(inputs=common + inputs1)
    imp.submit(tx_final)
    # "Identical transaction"
    imp.submit_failing(tx_final, [ConwayMempoolFailure(ALL_INPUTS_SPENT)])
    # "Overlapping transaction"
    imp.submit_failing(
        imp.tx(inputs=common + inputs2, spent=FUND * len(inputs2)),
        [ConwayUtxowFailure(UtxoFailure(BadInputsUTxO(frozenset(common))))],
    )


def _show_hot(k: Key) -> str:
    """``show (pure @[] ccHot)`` of a key-hash hot credential (derived ``Show``,
    Credential.hs and Keys/Internal.hs:135-137).
    """
    return f'[KeyHashObj (KeyHash {{unKeyHash = "{k.key_hash.hex()}"}})]'


def _register_hot_key(imp: TxImp, cold: Key, hot: Key) -> None:
    """``registerCommitteeHotKey``: an ``AuthCommitteeHotKeyTxCert`` (conway.cddl
    ``auth_committee_hot_cert = (14, committee_cold_credential, committee_hot_credential)``)
    signed by the cold key.
    """
    imp.submit(imp.tx(k4=[[14, cold.cred(), hot.cred()]], signers=[cold]))


def _register_account(imp: TxImp) -> Key:
    k = imp.fresh_key()
    imp.submit(imp.tx(k4=[[7, k.cred(), DEPOSIT]], signers=[k], deposits=DEPOSIT))
    return k


def _propose(imp: TxImp, action: list[Any], return_account: Key) -> list[Any]:
    """A ``proposal_procedure = [deposit, reward_account, gov_action, anchor]``; its
    ``gov_action_id = [transaction_id, index]``.
    """
    cbor = imp.tx(
        k20=[[GOV_DEPOSIT, return_account.reward_address(), action, ANCHOR]],
        deposits=GOV_DEPOSIT,
    )
    imp.submit(cbor)
    return [imp.tx_id(cbor), 0]


@pytest.mark.parametrize("pv", (10, 11))
def test_unelected_committee_voting(pv: int) -> None:
    """MS:59-94 (``whenPostBootstrap``): a hot key whose cold key is only proposed, not
    elected, votes. From PV 11 GOV rejects it (``UnelectedCommitteeVoters``); before, the
    mempool does (``ConwayMempoolFailure``) and LEDGER alone (a block) accepts it.

    ``registerInitialCommittee`` registers hot keys for the Imp genesis committee; the
    devnet has none, so one elected member is written into the gov state and its hot
    key registered by a transaction.
    """
    imp = TxImp(pv)
    elected = imp.fresh_key()
    gov = imp.gov_state
    committee = dataclasses.replace(
        gov.cgs_committee, committee_members={elected.credential(): imp.epoch + 10}
    )
    imp.set_gov_state(dataclasses.replace(gov, cgs_committee=committee))
    _register_hot_key(imp, elected, imp.fresh_key())

    cc_cold = imp.fresh_key()
    returns = _register_account(imp)
    # update_committee = (4, gov_action_id / nil, set<cold>, {cold => epoch}, unit_interval)
    _propose(
        imp,
        [
            4,
            None,
            cbor2.CBORTag(258, []),
            {tuple(cc_cold.cred()): imp.epoch + 7},
            cbor2.CBORTag(30, [1, 1]),
        ],
        returns,
    )
    cc_hot = imp.fresh_key()
    _register_hot_key(imp, cc_cold, cc_hot)
    account = _register_account(imp)
    # treasury_withdrawals_action = (2, {reward_account => coin}, policy_hash / nil)
    gov_action_id = _propose(imp, [2, {account.reward_address(): 1}, None], returns)
    # voting_procedures = {voter => {gov_action_id => [vote, anchor / nil]}}; the voter
    # [0, addr_keyhash] is a committee hot key, vote 1 is Yes.
    tx = imp.tx(
        k19={(0, cc_hot.key_hash): {tuple(gov_action_id): [1, None]}},
        signers=[cc_hot],
    )
    if pv >= 11:  # hardforkConwayDisallowUnelectedCommitteeFromVoting
        imp.submit_failing(
            tx, [ConwayGovFailure(UnelectedCommitteeVoters((cc_hot.credential(),)))]
        )
    else:
        from vibe.cardano.ledger.eras.conway.rules.mempool import UNELECTED_VOTERS_PREFIX

        imp.submit_failing(tx, [ConwayMempoolFailure(UNELECTED_VOTERS_PREFIX + _show_hot(cc_hot))])
        out = imp.apply_ledger(tx)
        assert not isinstance(out, mempool.ApplyTxError), out.failures


# -- applyTx / reapplyTx (Mempool.hs) --------------------------------------------------


def test_reapply_skips_the_static_checks() -> None:
    """``reapplyTx`` / ``reapplyValidatedTx`` give the state ``applyTx`` gave; reapplied on
    that state, the duplicate check (not a static one) still fails.
    """
    imp = TxImp()
    tx = imp.decode(imp.tx())
    state0 = imp.state
    out = mempool.apply_tx(imp.globals, imp.env, state0, tx)
    assert not isinstance(out, mempool.ApplyTxError)
    _, validated = out
    again = mempool.reapply_tx(imp.globals, imp.env, state0, validated)
    assert not isinstance(again, mempool.ApplyTxError)
    assert again == out[0]

    out2 = mempool.apply_tx_with_full_validation(imp.globals, imp.env, state0, tx)
    assert not isinstance(out2, mempool.ApplyTxError)
    st, vtx = out2
    assert vtx.protocol_version == imp.pparams.cpp_protocol_version
    assert vtx.slot_no == imp.env.ledger_slot_no
    assert mempool.reapply_validated_tx(imp.globals, imp.env, state0, vtx) == st
    # Reapplied on the state it produced: the inputs are spent (not a static check).
    dup = mempool.reapply_validated_tx(imp.globals, imp.env, st, vtx)
    assert isinstance(dup, mempool.ApplyTxError)
    assert dup.failures == (ConwayMempoolFailure(ALL_INPUTS_SPENT),)


def test_reapply_drops_a_bad_signature_check() -> None:
    """A witness over the wrong body fails ``validateVerifiedWits`` under full validation;
    reapplication skips that static check (``lblStatic``) and accepts.
    """
    imp = TxImp()
    good = imp.decode(imp.tx())
    other = imp.decode(imp.tx())
    bad = dataclasses.replace(good, wits=other.wits)
    full = mempool.apply_tx(imp.globals, imp.env, imp.state, bad)
    assert isinstance(full, mempool.ApplyTxError)
    re = mempool.reapply_tx(imp.globals, imp.env, imp.state, mempool.Validated(bad))
    assert not isinstance(re, mempool.ApplyTxError), re.failures


def test_reapply_validated_tx_revalidates_after_a_major_version_change() -> None:
    """``reapplyValidatedTx``: when the major protocol version in the ``ValidatedTx`` is not
    the state's, the transaction is validated fully again (Mempool.hs:420-439).
    """
    imp = TxImp()
    good = imp.decode(imp.tx())
    other = imp.decode(imp.tx())
    bad = dataclasses.replace(good, wits=other.wits)
    vtx_bad = mempool.ValidatedTx(
        st_ann_tx=_st_ann(imp, bad),
        protocol_version=type(imp.pparams.cpp_protocol_version)(9, 0),
        slot_no=imp.env.ledger_slot_no,
    )
    out = mempool.reapply_validated_tx(imp.globals, imp.env, imp.state, vtx_bad)
    assert isinstance(out, mempool.ApplyTxError)  # full validation: the signature fails
    same = dataclasses.replace(vtx_bad, protocol_version=imp.pparams.cpp_protocol_version)
    assert not isinstance(
        mempool.reapply_validated_tx(imp.globals, imp.env, imp.state, same), mempool.ApplyTxError
    )


def _st_ann(imp: TxImp, tx: object) -> object:
    from vibe.cardano.ledger.eras.conway.rules.ledger import conway_mk_st_ann_tx

    g = imp.globals
    return conway_mk_st_ann_tx(
        g.epoch_info, g.system_start, imp.pparams, imp.state.ls_utxo_state.utxos_utxo, {}, tx
    )


# -- the consensus goldens (ouroboros-consensus 88ae3dbc) ------------------------------

GOLDEN = (
    Path(__file__).resolve().parents[7]
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden"
)


def test_apply_tx_err_conway_golden() -> None:
    """``cardano/QueryVersion3/CardanoNodeToClientVersion19/ApplyTxErr_Conway`` is
    ``[[6, inner]]`` (the HFC era envelope, M7.8.10's) around ``ApplyTxError``. The example
    is Conway Examples.hs:104-113: ``ConwayCertsFailure (CertFailure (DelegFailure
    (DelegateeStakePoolNotRegisteredDELEG (mkKeyHash 1))))``; ``mkKeyHash 1`` is the
    blake2b-224 of the byte 1 (Test/Cardano/Ledger/Core/KeyPair.hs, ``mkKeyHash``).

    Held off: ``shelley/QueryVersion3/ShelleyNodeToClientVersion15/ApplyTxErr`` and
    ``ApplyTxErr_Shelley`` are ``ShelleyApplyTxError [DelegsFailure (DelplFailure
    (DelegFailure (DelegateeNotRegisteredDELEG (mkKeyHash 1))))]`` (Shelley
    Examples.hs:136-141), the Shelley era's LEDGER/DELEGS/DELPL/DELEG failures, which no
    module ports (pre-Conway eras, DEFER-LOW; the golden's N2C entries are
    m7.8.10's in tests/conformance/divergences/n2c.toml). Unblocks when a pre-Conway
    LEDGER is ported.
    """
    import hashlib

    from vibe.cardano.core_types import KeyHash
    from vibe.cardano.ledger.eras.conway.rules.cert import DelegFailure
    from vibe.cardano.ledger.eras.conway.rules.certs import CertFailure
    from vibe.cardano.ledger.eras.conway.rules.deleg import DelegateeStakePoolNotRegisteredDELEG
    from vibe.cardano.ledger.eras.conway.rules.ledger import ConwayCertsFailure

    golden = (
        GOLDEN / "cardano/QueryVersion3/CardanoNodeToClientVersion19/ApplyTxErr_Conway"
    ).read_bytes()
    kh = KeyHash(hashlib.blake2b(b"\x01", digest_size=28).digest())
    err = mempool.ApplyTxError(
        (ConwayCertsFailure(CertFailure(DelegFailure(DelegateeStakePoolNotRegisteredDELEG(kh)))),)
    )
    inner = err.to_cbor()
    assert golden == bytes.fromhex("8182 06".replace(" ", "")) + inner
