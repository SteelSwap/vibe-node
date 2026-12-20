"""Regression test for VNODE-416 silent VRF VK bug.

``bootstrap_delegation_state`` must extract real ``PoolParams`` (with a
populated ``vrf_keyhash``) from the Mithril ``NewEpochState``. The prior
implementation discarded the ``pools_map`` values and ``run.py`` populated
``DelegationState.pools[pid] = {}`` — ``build_pool_info_map`` then read
``getattr(params, "vrf_keyhash", b"")`` and silently returned
``PoolInfo.vrf_vk == b""`` for every Mithril-seeded pool, corrupting
inbound header validation.
"""

from __future__ import annotations

import cbor2
import pytest
from pycardano.certificate import PoolParams

from vibe.cardano.sync.mithril import bootstrap_delegation_state


def _build_pool_params_primitive(operator: bytes, vrf_keyhash: bytes) -> list:
    """Return the 9-element Shelley PoolParams primitive form."""
    return [
        operator,                    # 0 — pool_key_hash (28 bytes)
        vrf_keyhash,                 # 1 — vrf_keyhash (32 bytes)
        500_000_000_000,             # 2 — pledge (coin)
        340_000_000,                 # 3 — cost (coin)
        cbor2.CBORTag(30, [1, 50]),  # 4 — margin (unit_interval, 2% pool fee)
        b"\xe1" + b"\x04" * 28,      # 5 — reward_account (1-byte header + 28-byte hash)
        [],                          # 6 — pool_owners
        [],                          # 7 — relays
        None,                        # 8 — pool_metadata
    ]


def _build_nes(snap: list) -> list:
    """Wrap a mark snapshot in the nested NewEpochState envelope decoded by
    ``bootstrap_delegation_state`` (``decoded[1][0][6][1][1][1]`` → nes;
    ``nes[3][2][0]`` → mark snapshot; ``nes[3][2][0][0]`` → ``_stake`` map,
    which is the source for ``cred_stakes``)."""
    es_1_1 = [None] * 5  # CertState; unused by the cred_stakes extractor now.
    es_1 = [None, es_1_1]
    ls = [snap, [], []]
    es = [None, es_1, ls]
    return [None, None, None, es]


def _build_decoded(nes: list) -> list:
    """Wrap nes in the outermost decoded envelope."""
    layer_6 = [None, [None, [None, nes]]]
    layer_outer = [None] * 7
    layer_outer[6] = layer_6
    return [None, [layer_outer]]


@pytest.fixture
def synthetic_snapshot_dir(tmp_path):
    snapshot_dir = tmp_path / "snap"
    ledger_dir = snapshot_dir / "ledger" / "0000001000"
    ledger_dir.mkdir(parents=True)
    return snapshot_dir, ledger_dir / "state"


def test_returns_five_tuple_with_real_pool_params(synthetic_snapshot_dir):
    snapshot_dir, state_file = synthetic_snapshot_dir
    pool_hash = b"\x01" * 28
    vrf_hash = b"\x02" * 32
    cred_hash = b"\x03" * 28

    snap = [
        {cred_hash: 1_000},
        {cred_hash: pool_hash},
        {pool_hash: _build_pool_params_primitive(pool_hash, vrf_hash)},
    ]
    state_file.write_bytes(cbor2.dumps(_build_decoded(_build_nes(snap))))

    result = bootstrap_delegation_state(snapshot_dir)

    assert len(result) == 5, "must return 5-tuple including pool_params"
    delegations, rewards, pool_ids, cred_stakes, pool_params = result

    assert delegations == {cred_hash: pool_hash}
    # Both ``rewards`` and ``cred_stakes`` are sourced from the MARK
    # snapshot's ``_stake`` map (snap[0]); they are identical by design.
    # ``rewards`` is consumed elsewhere as a registration-membership filter
    # (``cred ∈ rewards``); ``cred_stakes`` carries the stake amount used
    # for sigma. Pre-fix ``cred_stakes`` was sourced from a different
    # ledger field and was both over-counted (21× entries) and led to
    # double-counting in ``take_mark_snapshot``.
    assert rewards == {cred_hash: 1_000}
    assert pool_ids == {pool_hash}
    assert cred_stakes == {cred_hash: 1_000}

    assert pool_hash in pool_params
    params = pool_params[pool_hash]
    assert isinstance(params, PoolParams)
    assert bytes(params.vrf_keyhash) == vrf_hash
    assert bytes(params.operator) == pool_hash


def test_undecodable_pool_is_skipped_not_seeded_empty(synthetic_snapshot_dir):
    """A pool whose PoolParams CBOR cannot be decoded must be SKIPPED
    (absent from both pool_ids and pool_params), not populated with an
    empty dict. The latter would produce PoolInfo.vrf_vk == b"" silently."""
    snapshot_dir, state_file = synthetic_snapshot_dir
    good_hash = b"\x01" * 28
    bad_hash = b"\x09" * 28
    vrf_hash = b"\x02" * 32

    snap = [
        {},
        {},
        {
            good_hash: _build_pool_params_primitive(good_hash, vrf_hash),
            bad_hash: [b"only-one-element-instead-of-nine"],
        },
    ]
    state_file.write_bytes(cbor2.dumps(_build_decoded(_build_nes(snap))))

    _, _, pool_ids, _, pool_params = bootstrap_delegation_state(snapshot_dir)

    assert good_hash in pool_params
    assert bad_hash not in pool_params, "undecodable pool must not be seeded as {}"
    assert bad_hash not in pool_ids, "pool_ids must mirror pool_params membership"
    assert bytes(pool_params[good_hash].vrf_keyhash) == vrf_hash


def test_missing_ledger_dir_returns_five_empty_elements(tmp_path):
    """Empty case must still match the new 5-tuple contract."""
    result = bootstrap_delegation_state(tmp_path / "no-such-dir")
    assert result == ({}, {}, set(), {}, {})
