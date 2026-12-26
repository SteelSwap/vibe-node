"""Every header of a multi-epoch Haskell-forged chain validates in vibe, and the state matches.

Plan part 3.9b (M7.3.9, VNODE-683; findings CPH-1, EPOCH-19, CRYPTO-2, CRYPTO-4,
CRYPTO-10). The chain (tests/conformance/vectors/consensus/praos-header-replay/)
is six epochs of the 11.2.4 Conway devnet forged by Haskell's ``db-synthesizer``
with the three pools' credentials (infra/devnet/scripts/praos_header_chain.py in
the pinned devnet-init image), with a ``db-analyser --store-ledger`` snapshot
after the first block of each epoch and one at the last block.

vibe replays every header from ``Origin`` (``pInfoInitLedger``'s ``HeaderState``,
plan module 3.16) with the hard fork protocol's ``tick`` and ``update``
(Praos ``tickChainDepState`` and ``updateChainDepState``: the KES, OCert and
VRF checks of 3.9a), each header against its epoch's Praos ledger view derived
by the 3.11b kernel from the decoded snapshot
(:mod:`vibe.tools.oracle.praos_header_replay`). Evidence:

* zero rejections over all 161 headers;
* the ``HeaderState`` after the header at each snapshot's tip, the final one
  included, is byte for byte the one db-analyser wrote (its ``ChainDepState``
  telescope, the ``PraosState`` in it and the ``AnnTip``), and equal to 3.14a's
  decode of it;
* the ledger view used for every header equals the pinned oracle's
  ``protocolLedgerView`` of the same snapshot ticked to the header's slot
  (frozen with the e4 image, ``views.oracle.json``);
* mutation checks: each key branch of ``updateChainDepState`` rejects a
  mutated input with its own ``PraosValidationErr`` constructor, so the clean
  result is not vacuous.

The run on a preview and a preprod chain (the last 3 or more epochs against
db-analyser at the final slot) and the crafted mutations against a live 11.2.4
node are held off until that data exists (VNODE-683); the skipped tests at the
end take that data unchanged.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any

import cbor2
import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.combinator.protocol import (
    HardForkConsensusConfig,
    HardForkLedgerView,
    HardForkValidationErrFromEra,
)
from vibe.cardano.consensus.hardfork.combinator.state import Current, HardForkState
from vibe.cardano.consensus.protocol import praos as P
from vibe.cardano.ledger.core.base_types import compute_stability_window
from vibe.cardano.ledger.core.keys import hash_key
from vibe.cardano.protocol.praos.header import OCert
from vibe.tools.oracle import praos_header_replay as R
from vibe.tools.oracle.praos_preview_fixtures import praos_state_slice

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

REPO = Path(__file__).resolve().parents[3]
CHAIN = REPO / "tests/conformance/vectors/consensus/praos-header-replay"
#: Where the VNODE-683 data goes when it exists: the same layout (chain.json with
#: ``start`` naming the first snapshot, env/, immutable/*.chunk, snapshot/).
LIVE_CHAINS = {
    "preview": REPO / "tests/conformance/vectors/consensus/praos-header-replay-preview",
    "preprod": REPO / "tests/conformance/vectors/consensus/praos-header-replay-preprod",
}
HELD = (
    "VNODE-683: needs a {net} ImmutableDB covering the last 3 or more epochs and "
    "db-analyser --store-ledger snapshots of it from the devnet host (ops data, held off)"
)


@pytest.fixture(scope="module")
def inputs() -> R.ReplayInputs:
    return R.load_replay_dir(CHAIN)


@pytest.fixture(scope="module")
def replay(inputs: R.ReplayInputs) -> tuple[R.ReplayResult, R.EpochLedgerViews]:
    return R.run_replay(inputs)


def _epoch(inputs: R.ReplayInputs, slot: int) -> int:
    return slot // int(inputs.meta["epoch_length"])


# ---------------------------------------------------------------------------
# The clean replay
# ---------------------------------------------------------------------------


def test_chain_covers_at_least_four_epochs(inputs: R.ReplayInputs) -> None:
    """The frozen chain is the one chain.json lists: blocks of six epochs from block 0."""
    blocks = [(b["slot"], b["block_no"]) for b in inputs.meta["blocks"]]
    assert [(h.slot, h.block_no) for h in inputs.headers] == blocks
    assert inputs.headers[0].prev_hash is None and inputs.headers[0].block_no == 0
    assert {h.era for h in inputs.headers} == {CardanoEra.CONWAY}
    epochs = {_epoch(inputs, h.slot) for h in inputs.headers}
    assert epochs == set(range(6))
    assert inputs.meta["chain_image"]["image_id"].startswith("sha256:")


def test_every_header_validates_from_origin(
    inputs: R.ReplayInputs, replay: tuple[R.ReplayResult, R.EpochLedgerViews]
) -> None:
    """Zero rejections: ``updateChainDepState`` accepts all 161 Haskell-forged headers."""
    res, views = replay
    assert res.rejected is None
    assert res.validated == len(inputs.headers) == 161
    assert sum(len(v) for v in views.used.values()) == 161


def test_final_header_state_is_db_analysers_byte_for_byte(
    inputs: R.ReplayInputs, replay: tuple[R.ReplayResult, R.EpochLedgerViews]
) -> None:
    """The replayed ``HeaderState`` at the last block is the one db-analyser stored.

    Three views of the same claim: the whole ``HeaderState`` bytes
    (``[AnnTip, ChainDepState telescope]``), the current era's ``PraosState``
    bytes (sliced from the file by the 3.3 tool, nothing decoded), and equality
    with 3.14a's decode of the file.
    """
    res, _views = replay
    final = inputs.final
    assert res.state is not None
    assert final.tip_slot == inputs.headers[-1].slot
    assert R.encode_replayed_header_state(res.state) == R.header_state_bytes(final.data)
    praos = res.state.header_state_chain_dep.current.current_state
    assert P.encode_praos_state(praos) == praos_state_slice(final.data)[0]
    assert res.state == final.ext.header_state


def test_every_epoch_checkpoint_is_db_analysers(
    inputs: R.ReplayInputs, replay: tuple[R.ReplayResult, R.EpochLedgerViews]
) -> None:
    """After the first header of each epoch the state is the snapshot's, byte for byte.

    Each of these is one tick across an epoch boundary (the nonce rotation of
    ``tickChainDepState``) followed by the epoch's first update; every epoch
    nonce differs, so each boundary is checked.
    """
    res, _views = replay
    nonces = []
    for snap in inputs.snapshots:
        state = res.checkpoints[snap.tip_slot]
        assert R.encode_replayed_header_state(state) == R.header_state_bytes(snap.data), snap.name
        nonces.append(state.header_state_chain_dep.current.current_state.praos_state_epoch_nonce)
    assert len(inputs.snapshots) == 7
    assert len(set(nonces)) == 6  # one per epoch; the final snapshot shares epoch 5's


def test_every_ledger_view_is_haskells(
    inputs: R.ReplayInputs, replay: tuple[R.ReplayResult, R.EpochLedgerViews]
) -> None:
    """The Praos view each header was validated against is the oracle's ``protocolLedgerView``.

    vibe's view (3.11b's kernel over 3.14a's decode of the epoch snapshot) is
    compared field by field with Haskell's for the same snapshot ticked to the
    header's slot: the pool distribution pool by pool (exact sigma, stake, VRF
    key hash, total), the header and body size limits and the protocol version.
    """
    frozen = json.loads((CHAIN / "views.oracle.json").read_text())
    rows = frozen["views"]
    assert [r["slot"] for r in rows] == [h.slot for h in inputs.headers]
    views = R.EpochLedgerViews(inputs.cfg.ledger, inputs.snapshots)
    for row in rows:
        snap, _kernel = views.snapshot_for(row["slot"])
        assert snap.name == row["snapshot"]
        view = views.praos_view(row["slot"])
        assert _ours(view) == _haskell_pools(frozen["pool_distrs"][row["pool_distr"]])
        pv = view.plv_protocol_version
        assert (row["era"], row["protocol"]) == ("conway", "praos")
        assert (view.plv_max_header_size, view.plv_max_body_size) == (
            row["max_header_size"],
            row["max_body_size"],
        )
        assert [int(pv.major), pv.minor] == row["protocol_version"]
    # The stake moved between epochs (rewards), so the views are not all one.
    assert len(frozen["pool_distrs"]) >= 3


def _haskell_pools(pool_distr_cbor: str) -> tuple[dict[bytes, tuple[Fraction, int, bytes]], int]:
    """Haskell's ``PoolDistr`` read with cbor2: ``[{pool: [ratio, stake, vrf]}, total]``."""
    pools, total = cbor2.loads(bytes.fromhex(pool_distr_cbor))
    out = {}
    for pool, entry in pools.items():
        ratio = entry[0]
        if isinstance(ratio, cbor2.CBORTag):
            ratio = Fraction(*ratio.value)
        out[bytes(pool)] = (Fraction(ratio), int(entry[1]), bytes(entry[2]))
    return out, int(total)


def _ours(view: P.PraosLedgerView) -> tuple[dict[bytes, tuple[Fraction, int, bytes]], int]:
    pd = view.plv_pool_distr
    pools = {
        bytes(pool): (
            ips.individual_pool_stake,
            ips.individual_total_pool_stake.un_compact_coin,
            bytes(ips.individual_pool_stake_vrf),
        )
        for pool, ips in pd.un_pool_distr.items()
    }
    return pools, pd.pd_total_active_stake.un_non_zero.un_coin


# ---------------------------------------------------------------------------
# Mutation checks: each key branch rejects with its own constructor
# ---------------------------------------------------------------------------


class _EditedViews:
    """The clean per-epoch views with the Praos view edited for some slots."""

    def __init__(
        self,
        inputs: R.ReplayInputs,
        edit: Callable[[int, P.PraosLedgerView], P.PraosLedgerView],
    ) -> None:
        self._views = R.EpochLedgerViews(inputs.cfg.ledger, inputs.snapshots)
        self._edit = edit

    def at(self, slot: int) -> HardForkLedgerView:
        lv = self._views.at(slot)
        cur = lv.per_era.current
        view = self._edit(slot, cur.current_state)
        return HardForkLedgerView(
            lv.transition, HardForkState(lv.per_era.past, Current(cur.current_start, view))
        )


def _edit_pool(view: P.PraosLedgerView, pool: bytes, f: Callable[[Any], Any]) -> P.PraosLedgerView:
    pd = view.plv_pool_distr
    entries = dict(pd.un_pool_distr)
    new = f(entries[pool])
    if new is None:
        del entries[pool]
    else:
        entries[pool] = new
    return dataclasses.replace(view, plv_pool_distr=dataclasses.replace(pd, un_pool_distr=entries))


def _rejected(res: R.ReplayResult) -> tuple[R.ChainHeader, Any]:
    assert res.rejected is not None, "the mutation was accepted"
    h, e = res.rejected
    assert isinstance(e, HardForkValidationErrFromEra)
    assert e.era == CardanoEra.CONWAY
    return h, e.error


def _issuer(h: R.ChainHeader) -> bytes:
    return bytes(hash_key(h.view().hv_vk))


def _replay(
    inputs: R.ReplayInputs,
    *,
    views: Any = None,
    cfg: HardForkConsensusConfig | None = None,
    view_of: Callable[[R.ChainHeader], P.HeaderView] = R.ChainHeader.view,
) -> R.ReplayResult:
    return R.replay_headers(
        cfg or inputs.cfg.protocol,
        views or R.EpochLedgerViews(inputs.cfg.ledger, inputs.snapshots),
        inputs.start,
        inputs.headers,
        view_of=view_of,
    )


def _with_conway_params(inputs: R.ReplayInputs, **kw: Any) -> HardForkConsensusConfig:
    cfg = inputs.cfg.protocol
    per_era = list(cfg.per_era)
    per_era[CardanoEra.CONWAY] = dataclasses.replace(per_era[CardanoEra.CONWAY], **kw)
    return dataclasses.replace(cfg, per_era=tuple(per_era))


def _first_of_epoch(inputs: R.ReplayInputs, epoch: int) -> R.ChainHeader:
    return next(h for h in inputs.headers if _epoch(inputs, h.slot) == epoch)


def test_mutation_no_nonce_rotation_is_vrf_key_bad_proof(
    inputs: R.ReplayInputs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tick that never starts a new epoch keeps epoch 0's nonce: the first header
    of epoch 1 fails the VRF proof (``VRFKeyBadProof``, Praos.hs:597-600).
    """
    monkeypatch.setattr(P, "is_new_epoch", lambda *_a: False)
    h, err = _rejected(_replay(inputs))
    assert h == _first_of_epoch(inputs, 1)
    assert isinstance(err, P.VRFKeyBadProof)


def test_mutation_unregistered_pool(inputs: R.ReplayInputs) -> None:
    """The issuer missing from the pool distribution.

    Before its first block it has no OCert counter either, so the KES check
    (which runs first) rejects with ``NoCounterForKeyHashOCERT`` (Praos.hs:647-650);
    once its counter is in the state, the VRF check rejects with
    ``VRFKeyUnknown`` (Praos.hs:584-586).
    """
    pool = _issuer(inputs.headers[0])
    gone = _EditedViews(inputs, lambda _s, v: _edit_pool(v, pool, lambda _e: None))
    h, err = _rejected(_replay(inputs, views=gone))
    assert h == inputs.headers[0]
    assert isinstance(err, P.NoCounterForKeyHashOCERT)
    assert bytes(err.issuer) == pool

    first_e1 = next(
        x for x in inputs.headers if _epoch(inputs, x.slot) == 1 and _issuer(x) == pool
    )
    later = _EditedViews(
        inputs,
        lambda s, v: _edit_pool(v, pool, lambda _e: None) if s >= first_e1.slot else v,
    )
    h, err = _rejected(_replay(inputs, views=later))
    assert h == first_e1
    assert isinstance(err, P.VRFKeyUnknown)


def test_mutation_foreign_vrf_key_hash(inputs: R.ReplayInputs) -> None:
    """A registered VRF key hash that is not the header's: ``VRFKeyWrongVRFKey`` (Praos.hs:587-591)."""
    pool = _issuer(inputs.headers[0])

    def foreign(e: Any) -> Any:
        return dataclasses.replace(
            e, individual_pool_stake_vrf=type(e.individual_pool_stake_vrf)(b"\xee" * 32)
        )

    views = _EditedViews(inputs, lambda _s, v: _edit_pool(v, pool, foreign))
    h, err = _rejected(_replay(inputs, views=views))
    assert h == inputs.headers[0]
    assert isinstance(err, P.VRFKeyWrongVRFKey)


def test_mutation_tiny_stake_is_leader_value_too_big(inputs: R.ReplayInputs) -> None:
    """A relative stake of 10^-12: the real VRF output is above the threshold
    (``VRFLeaderValueTooBig``, Praos.hs:601-606).
    """
    pool = _issuer(inputs.headers[0])

    def tiny(e: Any) -> Any:
        return dataclasses.replace(e, individual_pool_stake=Fraction(1, 10**12))

    views = _EditedViews(inputs, lambda _s, v: _edit_pool(v, pool, tiny))
    h, err = _rejected(_replay(inputs, views=views))
    assert h == inputs.headers[0]
    assert isinstance(err, P.VRFLeaderValueTooBig)


def test_mutation_kes_period_past_max_kes_evo(inputs: R.ReplayInputs) -> None:
    """``praosMaxKESEvo = 0``: KES period 0 is not below ``c0 + 0`` (``KESAfterEndOCERT``,
    Praos.hs:636-637).
    """
    h, err = _rejected(_replay(inputs, cfg=_with_conway_params(inputs, praos_max_kes_evo=0)))
    assert h == inputs.headers[0]
    assert isinstance(err, P.KESAfterEndOCERT)


def _mutate_header(
    target: R.ChainHeader, f: Callable[[P.HeaderView], P.HeaderView]
) -> Callable[[R.ChainHeader], P.HeaderView]:
    return lambda h: f(h.view()) if h is target else h.view()


def test_mutation_ocert_start_after_slot_is_kes_before_start(inputs: R.ReplayInputs) -> None:
    """An OCert starting at KES period 1 for a header in period 0 (``KESBeforeStartOCERT``,
    Praos.hs:634-635); the period check runs before the cold signature's.
    """
    target = inputs.headers[10]

    def later(v: P.HeaderView) -> P.HeaderView:
        oc = v.hv_ocert
        return dataclasses.replace(v, hv_ocert=OCert(oc.vk_hot, oc.n, 1, oc.sigma))

    h, err = _rejected(_replay(inputs, view_of=_mutate_header(target, later)))
    assert h is target
    assert isinstance(err, P.KESBeforeStartOCERT)


def test_mutation_ocert_counter_plus_two_breaks_the_cold_signature(
    inputs: R.ReplayInputs,
) -> None:
    """The header's OCert issue number +2: the cold key's signature no longer covers
    it (``InvalidSignatureOCERT``, Praos.hs:642-644), checked before the counter.
    """
    target = inputs.headers[10]

    def bumped(v: P.HeaderView) -> P.HeaderView:
        oc = v.hv_ocert
        return dataclasses.replace(v, hv_ocert=OCert(oc.vk_hot, oc.n + 2, oc.kes_period, oc.sigma))

    h, err = _rejected(_replay(inputs, view_of=_mutate_header(target, bumped)))
    assert h is target
    assert isinstance(err, P.InvalidSignatureOCERT)


def test_mutation_kes_signature_byte_is_invalid_kes_signature(inputs: R.ReplayInputs) -> None:
    """One flipped byte of the KES signature (``InvalidKesSignatureOCERT``, Praos.hs:645-646)."""
    target = inputs.headers[20]

    def flipped(v: P.HeaderView) -> P.HeaderView:
        sig = bytearray(v.hv_signature)
        sig[0] ^= 0x01
        return dataclasses.replace(v, hv_signature=bytes(sig))

    h, err = _rejected(_replay(inputs, view_of=_mutate_header(target, flipped)))
    assert h is target
    assert isinstance(err, P.InvalidKesSignatureOCERT)


def test_mutation_counter_ahead_is_counter_too_small(inputs: R.ReplayInputs) -> None:
    """A state whose OCert counter for the issuer is 1 when the header's is 0
    (``CounterTooSmallOCERT``, Praos.hs:652); the counter rule runs last.
    """
    hk = hash_key(inputs.headers[0].view().hv_vk)
    cds = inputs.start.header_state_chain_dep
    st = cds.current.current_state
    ahead = dataclasses.replace(st, praos_state_ocert_counters={hk: 1})
    start = dataclasses.replace(
        inputs.start,
        header_state_chain_dep=HardForkState(cds.past, Current(cds.current.current_start, ahead)),
    )
    res = R.replay_headers(
        inputs.cfg.protocol,
        R.EpochLedgerViews(inputs.cfg.ledger, inputs.snapshots),
        start,
        inputs.headers,
    )
    h, err = _rejected(res)
    assert h == inputs.headers[0]
    assert isinstance(err, P.CounterTooSmallOCERT)
    assert (err.last_counter, err.current_counter) == (1, 0)


def test_mutation_babbage_window_changes_the_next_epoch_nonce(inputs: R.ReplayInputs) -> None:
    """Conway's 4k/f candidate-nonce window is load-bearing: with Babbage's 3k/f
    window the candidate nonce freezes earlier, the next epoch nonce differs and
    the first header of the next epoch fails its VRF proof.
    """
    params = inputs.cfg.protocol.per_era[CardanoEra.CONWAY]
    k = params.praos_security_param.max_rollbacks
    window = compute_stability_window(k, params.praos_leader_f)
    assert window != params.praos_randomness_stabilisation_window
    res = _replay(
        inputs, cfg=_with_conway_params(inputs, praos_randomness_stabilisation_window=window)
    )
    h, err = _rejected(res)
    assert _epoch(inputs, h.slot) >= 1
    assert isinstance(err, P.VRFKeyBadProof)


# ---------------------------------------------------------------------------
# The real-chain runs (held off: VNODE-683)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("net", sorted(LIVE_CHAINS))
def test_live_chain_last_epochs_replay_equals_db_analyser(net: str) -> None:
    """The same replay over the last 3 or more epochs of a public chain.

    The directory has the layout of :class:`~vibe.tools.oracle.praos_header_replay.ReplayInputs`,
    with ``start`` naming the snapshot the run starts from. Zero rejections, and
    every snapshot's ``HeaderState`` (the final one at the last block included)
    equal byte for byte.
    """
    root = LIVE_CHAINS[net]
    if not (root / "chain.json").exists():
        pytest.skip(HELD.format(net=net))
    inputs = R.load_replay_dir(root)
    res, _views = R.run_replay(inputs)
    assert res.rejected is None
    assert res.validated == len(inputs.headers) > 0
    epochs = {_epoch(inputs, h.slot) for h in inputs.headers}
    assert len(epochs) >= 3
    for snap in inputs.snapshots:
        if snap.tip_slot in res.checkpoints:
            got = R.encode_replayed_header_state(res.checkpoints[snap.tip_slot])
            assert got == R.header_state_bytes(snap.data), snap.name
    assert res.state is not None
    assert R.encode_replayed_header_state(res.state) == R.header_state_bytes(inputs.final.data)
