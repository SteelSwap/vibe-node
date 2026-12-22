"""CBOR of the ledger-state query results built from the m7.4.4 state records.

These are the results whose pieces (pool parameters, DRep states, account deposits,
snapshot totals) are ledger-state types; m7.4.20 owns the queries themselves and adds
the remaining result codecs next to these.

Haskell: vendor/cardano-ledger/libs/cardano-ledger-api/src/Cardano/Ledger/Api/State/Query.hs
(``QueryPoolStateResult`` :465-485, ``StakeSnapshot`` :543-570, ``StakeSnapshots``
:588-619); the other results are plain ``Map``s and pairs of the state types.
"""

from __future__ import annotations

from collections.abc import Mapping

from vibe.cardano.binary.decoder import (
    VersionedDecoder,
    decode_map,
    decode_record_named,
    enforce_size,
)
from vibe.cardano.ledger.api.state_query import QueryPoolStateResult, StakeSnapshot, StakeSnapshots
from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.credential import Credential
from vibe.cardano.ledger.core.keys import KeyHash
from vibe.cardano.ledger.core.state.stake_pool import StakePoolParams
from vibe.cardano.ledger.core.state_codec import (
    cred_ord,
    dec_coin,
    dec_credential,
    dec_key_hash,
    dec_non_zero_coin,
    dec_stake_pool_params,
    enc_bytes,
    enc_coin,
    enc_credential,
    enc_stake_pool_params,
)
from vibe.cardano.ledger.eras.conway.state.vstate import DRepState, dec_drep_state, enc_drep_state

D = VersionedDecoder

__all__ = [
    "dec_accounts_deposits",
    "dec_drep_state_map",
    "dec_pool_parameters",
    "dec_query_pool_state_result",
    "dec_stake_pool_delegs_and_rewards",
    "dec_stake_snapshots",
    "enc_accounts_deposits",
    "enc_drep_state_map",
    "enc_pool_parameters",
    "enc_query_pool_state_result",
    "enc_stake_pool_delegs_and_rewards",
    "enc_stake_snapshots",
]


def dec_pool_parameters(d: D) -> dict[KeyHash, StakePoolParams]:
    """``queryPoolParameters``: ``Map (KeyHash StakePool) StakePoolParams``."""
    return decode_map(d, dec_key_hash, dec_stake_pool_params)


def enc_pool_parameters(e: Enc, m: Mapping[KeyHash, StakePoolParams]) -> None:
    e.map_(m, enc_bytes, enc_stake_pool_params)


def dec_query_pool_state_result(d: D) -> QueryPoolStateResult:
    """``DecCBOR QueryPoolStateResult`` (Query.hs:478-485)."""

    def body(d: D) -> QueryPoolStateResult:
        return QueryPoolStateResult(
            dec_pool_parameters(d),
            dec_pool_parameters(d),
            decode_map(d, dec_key_hash, lambda d: d.decode_word64()),
            decode_map(d, dec_key_hash, dec_coin),
        )

    return decode_record_named(d, "QueryPoolStateResult", lambda _r: 4, body)


def enc_query_pool_state_result(e: Enc, r: QueryPoolStateResult) -> None:
    """``EncCBOR QueryPoolStateResult`` (Query.hs:474-476)."""
    e.list_len(4)
    enc_pool_parameters(e, r.qpsr_stake_pool_params)
    enc_pool_parameters(e, r.qpsr_future_stake_pool_params)
    e.map_(r.qpsr_retiring, enc_bytes, lambda e, n: e.word(n))
    e.map_(r.qpsr_deposits, enc_bytes, enc_coin)


def _dec_stake_snapshot(d: D) -> StakeSnapshot:
    """``DecCBOR StakeSnapshot``: ``enforceSize 3`` (Query.hs:564-570)."""
    enforce_size(d, "StakeSnapshot", 3)
    return StakeSnapshot(dec_coin(d), dec_coin(d), dec_coin(d))


def _enc_stake_snapshot(e: Enc, s: StakeSnapshot) -> None:
    e.list_len(3)
    enc_coin(e, s.ss_mark_pool)
    enc_coin(e, s.ss_set_pool)
    enc_coin(e, s.ss_go_pool)


def dec_stake_snapshots(d: D) -> StakeSnapshots:
    """``DecCBOR StakeSnapshots``: ``enforceSize 4`` (Query.hs:612-619)."""
    enforce_size(d, "StakeSnapshots", 4)
    m = decode_map(d, dec_key_hash, _dec_stake_snapshot)
    return StakeSnapshots(m, dec_non_zero_coin(d), dec_non_zero_coin(d), dec_non_zero_coin(d))


def enc_stake_snapshots(e: Enc, s: StakeSnapshots) -> None:
    """``EncCBOR StakeSnapshots`` (Query.hs:598-610)."""
    e.list_len(4)
    e.map_(s.ss_stake_snapshots, enc_bytes, _enc_stake_snapshot)
    enc_coin(e, s.ss_mark_total.un_non_zero)
    enc_coin(e, s.ss_set_total.un_non_zero)
    enc_coin(e, s.ss_go_total.un_non_zero)


def dec_accounts_deposits(d: D) -> dict[Credential, Coin]:
    """``queryAccountsDeposits``: ``Map (Credential Staking) Coin``."""
    return decode_map(d, dec_credential, dec_coin, key=cred_ord)


def enc_accounts_deposits(e: Enc, m: Mapping[Credential, Coin]) -> None:
    e.map_(m, enc_credential, enc_coin, key=cred_ord)


def dec_drep_state_map(d: D) -> dict[Credential, DRepState]:
    """``queryDRepState``: ``Map (Credential DRepRole) DRepState``."""
    return decode_map(d, dec_credential, dec_drep_state, key=cred_ord)


def enc_drep_state_map(e: Enc, m: Mapping[Credential, DRepState]) -> None:
    e.map_(m, enc_credential, enc_drep_state, key=cred_ord)


def dec_stake_pool_delegs_and_rewards(
    d: D,
) -> tuple[dict[Credential, KeyHash], dict[Credential, Coin]]:
    """``queryStakePoolDelegsAndRewards``: the pair ``(delegations, rewards)``.

    ``DecCBOR (a, b)``: ``decodeRecordNamed "(,)" (const 2)`` (DecCBOR.hs:566-571).
    """

    def body(d: D) -> tuple[dict[Credential, KeyHash], dict[Credential, Coin]]:
        delegs = decode_map(d, dec_credential, dec_key_hash, key=cred_ord)
        return delegs, decode_map(d, dec_credential, dec_coin, key=cred_ord)

    return decode_record_named(d, "(,)", lambda _p: 2, body)


def enc_stake_pool_delegs_and_rewards(
    e: Enc, p: tuple[Mapping[Credential, KeyHash], Mapping[Credential, Coin]]
) -> None:
    e.list_len(2)
    e.map_(p[0], enc_credential, enc_bytes, key=cred_ord)
    e.map_(p[1], enc_credential, enc_coin, key=cred_ord)
