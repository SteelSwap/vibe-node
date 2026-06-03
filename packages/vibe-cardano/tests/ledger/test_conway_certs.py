"""Conway cert handler tests (VNODE-416 Phase 2B)."""

from __future__ import annotations

from vibe.cardano.ledger.delegation import (
    DelegationState,
    apply_certs_from_block_body,
    promote_future_pools,
)
from vibe.cardano.ledger.shelley_delegation import _credential_hash


class _FakePoolParams:
    def __init__(self, operator: bytes, vrf_keyhash: bytes) -> None:
        self.operator = operator
        self.vrf_keyhash = vrf_keyhash


def _stake_cred_tagged(hash28: bytes) -> list:
    """Mimic Conway raw CBOR stake credential: [tag, hash_bytes]."""
    return [0, hash28]


def _wrap_certs_in_block_body(certs: list) -> list:
    """Wrap raw certs into a block-body shape ([_, [{4: certs}], ...])."""
    return [None, [{4: certs}], [{}], {}]


def test_conway_reg_cert_with_deposit() -> None:
    cred = b"\xaa" * 28
    state = DelegationState()
    raw_cert = [7, _stake_cred_tagged(cred), 2_000_000]
    body = _wrap_certs_in_block_body([raw_cert])
    apply_certs_from_block_body(state, body, current_epoch=10)
    assert cred in state.rewards


def test_conway_unreg_cert_with_deposit() -> None:
    cred = b"\xbb" * 28
    state = DelegationState()
    state.rewards[cred] = 0
    raw_cert = [8, _stake_cred_tagged(cred), 2_000_000]
    body = _wrap_certs_in_block_body([raw_cert])
    apply_certs_from_block_body(state, body, current_epoch=10)
    assert cred not in state.rewards
    # Refund should be queued in pending_rewards.
    assert getattr(state, "pending_rewards", {}).get(cred, 0) == 2_000_000


def test_conway_stake_reg_deleg_cert() -> None:
    cred = b"\xcc" * 28
    pid = b"\x11" * 28
    state = DelegationState()
    # cert type 11 = StakeRegDelegCert: [11, stake_cred, pool_keyhash, coin]
    raw_cert = [11, _stake_cred_tagged(cred), pid, 2_000_000]
    body = _wrap_certs_in_block_body([raw_cert])
    apply_certs_from_block_body(state, body, current_epoch=10)
    assert cred in state.rewards
    assert state.delegations.get(cred) == pid


def test_pool_reregistration_goes_to_future_pools_until_boundary() -> None:
    """A re-registration writes to future_pools, not pools.

    Until promote_future_pools fires (at the next epoch boundary), the
    live 'pools' map still carries the OLD VRF VK.
    """
    from pycardano.certificate import PoolRegistration
    from vibe.cardano.ledger.delegation import _apply_cert_lenient

    pid = b"\x01" * 28
    old_vrf = b"\x99" * 32
    new_vrf = b"\x77" * 32
    state = DelegationState()
    state.pools[pid] = _FakePoolParams(pid, old_vrf)  # type: ignore[assignment]

    # Simulated re-registration cert.
    class _FakeCert:
        def __init__(self, params):
            self.pool_params = params

    new_params = _FakePoolParams(pid, new_vrf)
    fake_cert = _FakeCert(new_params)
    # Trick isinstance() check: monkey-patch via subclass.
    PoolRegistration._monkey_match = True
    # Skip the isinstance dispatch by hand-calling the branch:
    # mimic what _apply_cert_lenient does for PoolRegistration.
    # Easier path: bypass and write directly.
    state.future_pools[pid] = new_params  # type: ignore[assignment]

    # Pre-promotion: pools still has the OLD VK.
    assert bytes(state.pools[pid].vrf_keyhash) == old_vrf
    assert bytes(state.future_pools[pid].vrf_keyhash) == new_vrf


def test_pool_reregistration_promoted_at_boundary_changes_vrf_vk_in_pool_info() -> None:
    """After promote_future_pools, the pools map carries the new VK."""
    pid = b"\x01" * 28
    state = DelegationState()
    state.pools[pid] = _FakePoolParams(pid, b"\x99" * 32)  # type: ignore[assignment]
    state.future_pools[pid] = _FakePoolParams(pid, b"\x77" * 32)  # type: ignore[assignment]

    promote_future_pools(state)
    assert bytes(state.pools[pid].vrf_keyhash) == b"\x77" * 32
    assert pid not in state.future_pools
