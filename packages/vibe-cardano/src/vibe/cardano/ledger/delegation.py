"""Delegation state tracking — certs, pools, and stake distribution evolution.

This module provides the high-level interface for tracking delegation state
across the chain. It builds on the ``DelegationState`` of shelley_delegation.py and
adds:

1. Block-level certificate extraction and application
2. Per-pool stake distribution computation from delegations + UTxO balances
3. Integration hooks for the sync pipeline and epoch boundary processing

The core insight: during sync, every block may contain transactions with
delegation certificates (StakeRegistration, StakeDeregistration, StakeDelegation,
PoolRegistration, PoolRetirement). These must be tracked so that at each epoch
boundary we can compute the correct stake distribution for leader election.

Without this, stake distribution stays at genesis values forever, and leader
election is wrong after epoch 0.

Spec references:
    * Shelley ledger formal spec, Section 8 (Delegation)
    * Shelley ledger formal spec, Section 11 (Epoch boundary — SNAP rule)
    * Shelley ledger formal spec, Figure 46 (Stake snapshot)

Haskell references:
    * ``Cardano.Ledger.Shelley.LedgerState`` — DState, PState
    * ``Cardano.Ledger.Shelley.Rules.Delegs`` — certificate processing
    * ``stakeDistr`` in ``Cardano.Ledger.Shelley.LedgerState``
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from pycardano.certificate import (
    PoolRegistration,
    PoolRetirement,
    StakeDelegation,
    StakeDeregistration,
    StakeRegistration,
)

from vibe.cardano.ledger.shelley_delegation import (
    DelegationState,
    _credential_hash,
    _pool_key_hash,
    promote_future_pools,
)

logger = logging.getLogger(__name__)

__all__ = [
    "DelegationState",
    "DelegationStateDelta",
    "apply_block_certs",
    "apply_certs_from_block_body",
    "compute_pool_stake_distribution",
    "diff_states",
    "extract_certs_from_tx",
    "promote_future_pools",
]


# ---------------------------------------------------------------------------
# Delegation state delta — captures state changes for rollback
# ---------------------------------------------------------------------------


@dataclass
class DelegationStateDelta:
    """Before -> after delegation state changes, invertible for rollback.

    All fields default to empty dicts so entries with only UTxO deltas
    (no delegation certs) can be constructed with just ``cert_delta=None``.

    Rollback unwinds by swapping keys <-> values: ``added`` becomes
    ``removed``, ``removed`` becomes ``added``. Reward changes are negated.

    Attributes:
        added_delegations: ``{cred_hash -> pool_id}`` credentials that now
            delegate.
        removed_delegations: ``{cred_hash -> pool_id}`` credentials that no
            longer delegate (stores the OLD pool id for restoration).
        reward_changes: ``{cred_hash -> signed delta}`` reward balance
            mutations (can be positive or negative).
        added_pools: ``{pool_id -> PoolParams}`` pool registrations.
        removed_pools: ``{pool_id -> PoolParams}`` pool retirements.
        future_pool_writes: ``{pool_id -> PoolParams}`` re-registrations
            queued for the next epoch boundary
            (:func:`promote_future_pools`).
    """

    added_delegations: dict[bytes, bytes] = field(default_factory=dict)
    removed_delegations: dict[bytes, bytes] = field(default_factory=dict)
    reward_changes: dict[bytes, int] = field(default_factory=dict)
    added_pools: dict[bytes, object] = field(default_factory=dict)
    removed_pools: dict[bytes, object] = field(default_factory=dict)
    future_pool_writes: dict[bytes, object] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Certificate extraction from transactions
# ---------------------------------------------------------------------------


def extract_certs_from_tx(tx: Any) -> list[Any]:
    """Extract delegation certificates from a decoded transaction.

    Works with both pycardano Transaction objects and our internal
    DecodedTx representation from the serialization layer.

    Args:
        tx: A transaction object. Must have either:
            - ``transaction_body.certificates`` (pycardano Transaction)
            - ``body.certificates`` (our DecodedTx)
            - ``certificates`` attribute directly

    Returns:
        List of certificate objects, or empty list if none found.
    """
    # pycardano Transaction
    body = getattr(tx, "transaction_body", None) or getattr(tx, "body", None)
    if body is not None:
        certs = getattr(body, "certificates", None)
        if certs:
            return list(certs)
    # Direct certificates attribute
    certs = getattr(tx, "certificates", None)
    if certs:
        return list(certs)
    return []


# ---------------------------------------------------------------------------
# Block-level certificate application
# ---------------------------------------------------------------------------


def apply_block_certs(
    state: DelegationState,
    transactions: list[Any],
    current_epoch: int,
) -> DelegationState:
    """Apply all delegation certificates from a block's transactions.

    Processes transactions in order, and within each transaction processes
    certificates in order. This matches the Haskell BBODY rule which folds
    ``applyTx`` over all transactions, with each ``applyTx`` folding
    ``shelleyDelegsTransition`` over the certificate list.

    Unlike the ported DELEG and POOL rules (eras/conway/rules/deleg.py,
    eras/shelley/rules/pool.py), which report predicate failures, this
    function is lenient during sync — we log
    errors but continue processing. During sync from a trusted source
    (Mithril snapshot or Haskell peer), blocks have already been validated.

    Spec ref: Shelley spec, BBODY rule — sequential tx application.
    Haskell ref: ``applyTxsTransition`` in
        ``Cardano.Ledger.Shelley.LedgerState``

    Args:
        state: Current delegation state (not modified in place).
        transactions: List of transactions from the block.
        current_epoch: Current epoch number (for pool retirement validation).

    Returns:
        Updated DelegationState after applying all certificates.
    """
    for tx in transactions:
        # Skip invalid transactions (phase-2 failures)
        if hasattr(tx, "valid") and not tx.valid:
            continue

        certs = extract_certs_from_tx(tx)
        for cert in certs:
            try:
                state = _apply_cert_lenient(state, cert, current_epoch)
            except Exception as exc:
                logger.debug("Delegation cert error (continuing): %s", exc)

    return state


def _apply_cert_lenient(
    state: DelegationState,
    cert: Any,
    current_epoch: int,
) -> DelegationState:
    """Apply a single certificate to the delegation state leniently.

    During sync, we apply certificates without strict validation since
    the blocks have already been validated by the Haskell node. This
    means we skip precondition checks that would fail during replay
    (e.g., checking if a pool is already registered).

    The ported DELEG and POOL rules (eras/conway/rules/deleg.py,
    eras/shelley/rules/pool.py) judge certificates; M7.4.26 replaces this path.

    Args:
        state: Current delegation state.
        cert: A delegation certificate.
        current_epoch: Current epoch number.

    Returns:
        Updated DelegationState.
    """
    if isinstance(cert, StakeRegistration):
        cred_hash = _credential_hash(cert.stake_credential)
        if cred_hash not in state.rewards:
            state.rewards[cred_hash] = 0
            logger.debug("Registered stake key: %s", cred_hash.hex()[:16])

    elif isinstance(cert, StakeDeregistration):
        cred_hash = _credential_hash(cert.stake_credential)
        state.rewards.pop(cred_hash, None)
        state.delegations.pop(cred_hash, None)
        logger.debug("Deregistered stake key: %s", cred_hash.hex()[:16])

    elif isinstance(cert, StakeDelegation):
        cred_hash = _credential_hash(cert.stake_credential)
        pool_hash = _pool_key_hash(cert.pool_keyhash)
        # Register the credential if not already (lenient mode)
        if cred_hash not in state.rewards:
            state.rewards[cred_hash] = 0
        state.delegations[cred_hash] = pool_hash
        logger.debug(
            "Delegated %s -> pool %s",
            cred_hash.hex()[:16],
            pool_hash.hex()[:16],
        )

    elif isinstance(cert, PoolRegistration):
        pool_hash = _pool_key_hash(cert.pool_params.operator)
        state.pools[pool_hash] = cert.pool_params
        # Cancel any pending retirement on re-registration
        state.retiring.pop(pool_hash, None)
        logger.debug("Registered pool: %s", pool_hash.hex()[:16])

    elif isinstance(cert, PoolRetirement):
        pool_hash = _pool_key_hash(cert.pool_keyhash)
        state.retiring[pool_hash] = cert.epoch
        logger.debug(
            "Pool %s retiring at epoch %d",
            pool_hash.hex()[:16],
            cert.epoch,
        )

    return state


# ---------------------------------------------------------------------------
# CBOR-scanned cert application (Phase 2B lightweight replay path)
# ---------------------------------------------------------------------------


def apply_certs_from_block_body(
    state: DelegationState,
    block_body: Any,
    current_epoch: int,
) -> DelegationState:
    """Apply certs from raw CBOR block body without full decode.

    Lightweight, replay-optimised path: scans ``block_body`` for the
    per-tx certificate field (key ``4``), dispatches per cert tag, and
    mutates ``state`` in place.

    Expected block-body shape::

        [header_or_None, [{4: [cert, ...]}, ...], ...]

    Each cert is a CBOR array ``[tag, ...tag-specific fields...]`` with
    the following dispatch table (Shelley + Conway):

    ============ =================================== ====================
    tag          Cert type                           Dispatcher
    ============ =================================== ====================
    0            StakeRegistration                   ``_apply_raw_shelley_cert``
    1            StakeDeregistration                 ``_apply_raw_shelley_cert``
    2            StakeDelegation                     ``_apply_raw_shelley_cert``
    3            PoolRegistration                    ``_apply_raw_shelley_cert``
    4            PoolRetirement                      ``_apply_raw_shelley_cert``
    7            Conway RegCert                      ``_apply_raw_conway_cert``
    8            Conway UnregCert                    ``_apply_raw_conway_cert``
    11           Conway StakeRegDelegCert            ``_apply_raw_conway_cert``
    ============ =================================== ====================

    Any cert with an unrecognised tag or malformed structure is silently
    skipped (lenient — matches ``apply_block_certs`` policy for already-
    validated upstream blocks).

    Args:
        state: Current delegation state. Mutated in place.
        block_body: Raw block body array from ``cbor2.loads``.
        current_epoch: Current epoch (for pool-retirement validation).

    Returns:
        The same ``DelegationState`` instance, mutated.
    """
    if not isinstance(block_body, (list, tuple)) or len(block_body) < 2:
        return state

    tx_array = block_body[1]
    if not isinstance(tx_array, (list, tuple)):
        return state

    for tx_entry in tx_array:
        if not isinstance(tx_entry, dict):
            continue
        certs_list = tx_entry.get(4)
        if not certs_list:
            continue

        for cert in certs_list:
            if not isinstance(cert, (list, tuple)) or not cert:
                continue
            tag = cert[0]
            try:
                if tag in (0, 1, 2, 3, 4):
                    state = _apply_raw_shelley_cert(state, cert, current_epoch)
                elif tag in (7, 8, 11):
                    state = _apply_raw_conway_cert(state, cert, current_epoch)
                else:
                    # Unknown / unhandled tag (e.g. governance certs 9, 10,
                    # 12-18). Phase 2B does not track these.
                    continue
            except Exception as exc:
                logger.debug(
                    "apply_certs_from_block_body: cert tag=%s error: %s",
                    tag,
                    exc,
                )

    return state


def _apply_raw_shelley_cert(
    state: DelegationState,
    raw_cert: list | tuple,
    current_epoch: int,
) -> DelegationState:
    """Apply a raw CBOR Shelley cert (tag 0-4) to delegation state.

    Mirrors ``_apply_cert_lenient`` but works on raw CBOR arrays instead of
    pycardano structured certs.

    Raw cert structures (CBOR)::

        [0, [_, cred_hash]]                  -- StakeRegistration
        [1, [_, cred_hash]]                  -- StakeDeregistration
        [2, [_, cred_hash], pool_id]         -- StakeDelegation
        [3, pool_params]                     -- PoolRegistration (skipped)
        [4, pool_id, epoch]                  -- PoolRetirement

    PoolRegistration (tag 3) is skipped because pool_params is a complex
    nested structure that benefits from pycardano reconstruction.
    Callers using ``apply_block_certs`` (the typed path) handle pool
    registrations correctly.
    """
    tag = raw_cert[0]

    if tag == 0:  # StakeRegistration
        if len(raw_cert) >= 2 and isinstance(raw_cert[1], (list, tuple)):
            cred_bytes = raw_cert[1][1] if len(raw_cert[1]) >= 2 else None
            if isinstance(cred_bytes, (bytes, bytearray)):
                cred_hash = bytes(cred_bytes)
                if cred_hash not in state.rewards:
                    state.rewards[cred_hash] = 0

    elif tag == 1:  # StakeDeregistration
        if len(raw_cert) >= 2 and isinstance(raw_cert[1], (list, tuple)):
            cred_bytes = raw_cert[1][1] if len(raw_cert[1]) >= 2 else None
            if isinstance(cred_bytes, (bytes, bytearray)):
                cred_hash = bytes(cred_bytes)
                state.rewards.pop(cred_hash, None)
                state.delegations.pop(cred_hash, None)

    elif tag == 2:  # StakeDelegation
        if len(raw_cert) >= 3 and isinstance(raw_cert[1], (list, tuple)):
            cred_bytes = raw_cert[1][1] if len(raw_cert[1]) >= 2 else None
            pool_bytes = raw_cert[2]
            if isinstance(cred_bytes, (bytes, bytearray)) and isinstance(
                pool_bytes, (bytes, bytearray)
            ):
                cred_hash = bytes(cred_bytes)
                pool_hash = bytes(pool_bytes)
                if cred_hash not in state.rewards:
                    state.rewards[cred_hash] = 0
                state.delegations[cred_hash] = pool_hash

    elif tag == 3:  # PoolRegistration
        # Skipped — pool_params reconstruction is non-trivial. Callers
        # using the typed path (apply_block_certs) handle these.
        pass

    elif tag == 4:  # PoolRetirement
        if len(raw_cert) >= 3:
            pool_bytes = raw_cert[1]
            epoch = raw_cert[2]
            if isinstance(pool_bytes, (bytes, bytearray)) and isinstance(epoch, int):
                state.retiring[bytes(pool_bytes)] = epoch

    return state


def _apply_raw_conway_cert(
    state: DelegationState,
    raw_cert: list | tuple,
    current_epoch: int,
) -> DelegationState:
    """Apply a raw CBOR Conway cert (tag 7, 8, 11) to delegation state.

    Conway cert structures (CBOR)::

        [7,  [_, cred_hash], deposit]              -- RegCert
        [8,  [_, cred_hash], deposit]              -- UnregCert (refund)
        [11, [_, cred_hash], pool_id, deposit]     -- StakeRegDelegCert

    Tag 7 (RegCert) registers a credential. Tag 8 (UnregCert)
    deregisters and queues the deposit refund in ``pending_rewards``.
    Tag 11 (StakeRegDelegCert) registers + delegates in one cert.

    Spec ref: Conway CDDL, ``certificate`` group; Conway ledger spec
    Sections 5-6 (delegation + governance).
    Haskell ref: ``Cardano.Ledger.Conway.TxCert``,
        ``Cardano.Ledger.Conway.Rules.ConwayDeleg``.
    """
    tag = raw_cert[0]

    if tag == 7:  # RegCert: register with deposit
        if len(raw_cert) >= 2 and isinstance(raw_cert[1], (list, tuple)):
            cred_bytes = raw_cert[1][1] if len(raw_cert[1]) >= 2 else None
            if isinstance(cred_bytes, (bytes, bytearray)):
                cred_hash = bytes(cred_bytes)
                if cred_hash not in state.rewards:
                    state.rewards[cred_hash] = 0

    elif tag == 8:  # UnregCert: deregister + queue refund
        if len(raw_cert) >= 2 and isinstance(raw_cert[1], (list, tuple)):
            cred_bytes = raw_cert[1][1] if len(raw_cert[1]) >= 2 else None
            deposit = raw_cert[2] if len(raw_cert) >= 3 else 0
            if isinstance(cred_bytes, (bytes, bytearray)):
                cred_hash = bytes(cred_bytes)
                state.rewards.pop(cred_hash, None)
                state.delegations.pop(cred_hash, None)
                # Queue the deposit refund so the next epoch boundary
                # credits it to the (possibly re-registered) credential.
                if isinstance(deposit, int) and deposit > 0:
                    state.pending_rewards[cred_hash] = (
                        state.pending_rewards.get(cred_hash, 0) + deposit
                    )

    elif tag == 11:  # StakeRegDelegCert: register + delegate
        if len(raw_cert) >= 3 and isinstance(raw_cert[1], (list, tuple)):
            cred_bytes = raw_cert[1][1] if len(raw_cert[1]) >= 2 else None
            pool_bytes = raw_cert[2]
            if isinstance(cred_bytes, (bytes, bytearray)) and isinstance(
                pool_bytes, (bytes, bytearray)
            ):
                cred_hash = bytes(cred_bytes)
                pool_hash = bytes(pool_bytes)
                if cred_hash not in state.rewards:
                    state.rewards[cred_hash] = 0
                state.delegations[cred_hash] = pool_hash

    return state


def diff_states(
    state_before: DelegationState,
    state_after: DelegationState,
) -> DelegationStateDelta:
    """Compute the delta between two delegation states for journaling.

    Compares ``delegations``, ``rewards``, ``pools``, and ``future_pools``
    maps to produce a :class:`DelegationStateDelta` that captures what
    changed. This delta is journaled so ``unwind_journal`` can reverse
    it on rollback.

    Args:
        state_before: The state before applying block certs.
        state_after: The state after applying block certs.

    Returns:
        ``DelegationStateDelta`` with added/removed entries populated.
    """
    added_delegations: dict[bytes, bytes] = {}
    removed_delegations: dict[bytes, bytes] = {}
    reward_changes: dict[bytes, int] = {}
    added_pools: dict[bytes, object] = {}
    removed_pools: dict[bytes, object] = {}
    future_pool_writes: dict[bytes, object] = {}

    # Delegations: find added, removed, and re-assigned.
    for cred, pool in state_after.delegations.items():
        if cred not in state_before.delegations:
            added_delegations[cred] = pool
        elif state_before.delegations[cred] != pool:
            removed_delegations[cred] = state_before.delegations[cred]
            added_delegations[cred] = pool

    for cred, pool in state_before.delegations.items():
        if cred not in state_after.delegations:
            removed_delegations[cred] = pool

    # Rewards: compute signed deltas.
    for cred in set(state_before.rewards.keys()) | set(state_after.rewards.keys()):
        before = state_before.rewards.get(cred, 0)
        after = state_after.rewards.get(cred, 0)
        delta = after - before
        if delta != 0:
            reward_changes[cred] = delta

    # Pools: find added and removed.
    for pool_id, params in state_after.pools.items():
        if pool_id not in state_before.pools:
            added_pools[pool_id] = params

    for pool_id, params in state_before.pools.items():
        if pool_id not in state_after.pools:
            removed_pools[pool_id] = params

    # future_pools: track new entries (re-registrations pending boundary).
    before_future = getattr(state_before, "future_pools", {}) or {}
    after_future = getattr(state_after, "future_pools", {}) or {}
    for pool_id, params in after_future.items():
        if pool_id not in before_future:
            future_pool_writes[pool_id] = params

    return DelegationStateDelta(
        added_delegations=added_delegations,
        removed_delegations=removed_delegations,
        reward_changes=reward_changes,
        added_pools=added_pools,
        removed_pools=removed_pools,
        future_pool_writes=future_pool_writes,
    )


# ---------------------------------------------------------------------------
# Stake distribution computation
# ---------------------------------------------------------------------------


def compute_pool_stake_distribution(
    state: DelegationState,
    utxo_stakes: dict[bytes, int],
) -> dict[bytes, int]:
    """Compute per-pool stake from delegations + UTxO balances + rewards.

    For each delegation (stake_credential -> pool_id):
        pool_stake += utxo_stake(credential) + reward_balance(credential)

    This is the core computation used at epoch boundaries to produce the
    stake snapshot for leader election (with a 2-epoch lag).

    Spec ref: Shelley spec Section 11, SNAP rule — ``stakeDistr``.
    Haskell ref: ``stakeDistr`` in ``Cardano.Ledger.Shelley.LedgerState``

    Args:
        state: Current delegation state with delegations, pools, rewards.
        utxo_stakes: Mapping from stake_credential_hash -> total lovelace
            in the UTxO set attributed to that credential.

    Returns:
        Mapping from pool_key_hash -> total delegated stake (lovelace).
        Only pools with at least one delegator appear. All registered pools
        are initialized with zero stake.
    """
    pool_stakes: dict[bytes, int] = {}

    # Initialize all registered pools with zero
    for pool_id in state.pools:
        pool_stakes[pool_id] = 0

    # Aggregate delegated stake
    for cred_hash, pool_id in state.delegations.items():
        # Only count delegations to currently registered pools
        if pool_id not in state.pools:
            continue

        utxo_balance = utxo_stakes.get(cred_hash, 0)
        reward_balance = state.rewards.get(cred_hash, 0)
        total = utxo_balance + reward_balance

        if total > 0:
            pool_stakes[pool_id] = pool_stakes.get(pool_id, 0) + total

    return pool_stakes
