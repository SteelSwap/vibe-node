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
from the decoded snapshot (its forecast at the tip, its state ticked within
the epoch after it)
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

The preview run (the Conway tail: epochs 1036-1038 whole and the head of
1039) is frozen as evidence in
tests/conformance/vectors/consensus/praos-header-replay-preview/ and checked
offline below; the full replay re-runs when ``VIBE_PREVIEW_HEADER_REPLAY``
names its replay directory (the recipe is in the docstring of
:mod:`vibe.tools.oracle.praos_header_replay`). The two PV 11 windows of the
post-May-2026 preview tail (epochs 1500-1503, through a header on a
candidate-nonce cut-off slot, and epochs 1520-1523 to the tip, with the 11.7
and 12.786448 headers) are frozen in ``praos-header-replay-preview-pv11-cut/``
and ``-pv11-tip/`` and re-run with ``VIBE_PREVIEW_PV11_CUT_HEADER_REPLAY`` /
``VIBE_PREVIEW_PV11_TIP_HEADER_REPLAY``. Preprod (``VIBE_PREPROD_HEADER_REPLAY``)
and the crafted mutations against a live 11.2.4 node are held off (VNODE-683).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any, cast

import cbor2
import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.combinator.protocol import (
    HardForkConsensusConfig,
    HardForkLedgerView,
    HardForkValidationErrFromEra,
)
from vibe.cardano.consensus.hardfork.combinator.state import Current, HardForkState
from vibe.cardano.consensus.ledger.snapshot import decode_header_state, encode_header_state
from vibe.cardano.consensus.protocol import praos as P
from vibe.cardano.ledger.core.base_types import compute_stability_window
from vibe.cardano.ledger.core.keys import hash_key
from vibe.cardano.protocol.praos.header import OCert
from vibe.tools.oracle import praos_header_replay as R
from vibe.tools.oracle import praos_header_replay_vectors as V
from vibe.tools.oracle.praos_preview_fixtures import praos_state_slice

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

REPO = Path(__file__).resolve().parents[3]
CHAIN = REPO / "tests/conformance/vectors/consensus/praos-header-replay"
#: The public-chain replay directories (the layout of ``ReplayInputs``, with
#: ``start`` naming the first snapshot) are too large for the repository: an env
#: var names each. Their frozen evidence is in the repository.
#: ``preview-pv11-cut`` and ``preview-pv11-tip`` are the two PV 11 windows of the
#: preview tail (post-May-2026 headers, protocol major 11 and 12): epochs
#: 1500-1502, through a header exactly on a candidate-nonce cut-off slot, and
#: epochs 1520-1522 with the head of 1523, to the ImmutableDB tip.
LIVE_ENV = {
    "preview": "VIBE_PREVIEW_HEADER_REPLAY",
    "preprod": "VIBE_PREPROD_HEADER_REPLAY",
    "preview-pv11-cut": "VIBE_PREVIEW_PV11_CUT_HEADER_REPLAY",
    "preview-pv11-tip": "VIBE_PREVIEW_PV11_TIP_HEADER_REPLAY",
}
EVIDENCE = {
    net: REPO / f"tests/conformance/vectors/consensus/praos-header-replay-{net}"
    for net in LIVE_ENV
}
#: The frozen PV 11 windows (``EVIDENCE`` keys).
PV11 = ("preview-pv11-cut", "preview-pv11-tip")
#: The runs with frozen evidence (a ``summary.json``); preprod's is not frozen.
FROZEN = ("preview", *PV11)
#: Per PV 11 window: headers, and the sub-totals by header major (``hbProtVer``).
PV11_COUNTS = {
    "preview-pv11-cut": (9_728, {11: 9_723, 12: 5}),
    "preview-pv11-tip": (12_711, {11: 8_908, 12: 3_803}),
}
HELD = (
    "VNODE-683: set {env} to a {net} replay directory (db-analyser snapshots of the "
    "last 3 or more epochs and their ImmutableDB chunks; recipe in "
    "vibe.tools.oracle.praos_header_replay)"
)
#: M7.3.3's preview ``PraosState`` fixtures, cut from db-analyser runs over the same DB.
PRAOS_FIXTURES = REPO / "packages/vibe-cardano/tests/fixtures/praos/preview"


@pytest.fixture(scope="module")
def inputs() -> R.ReplayInputs:
    return R.load_replay_dir(CHAIN)


@pytest.fixture(scope="module")
def replay(inputs: R.ReplayInputs) -> tuple[R.ReplayResult, R.EpochLedgerViews]:
    return R.run_replay(inputs)


def _epoch(inputs: R.ReplayInputs, slot: int) -> int:
    return R.slot_epoch(inputs, slot)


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

    vibe's view (the forecast and ``protocolLedgerView`` over 3.14a's decode of
    the epoch snapshot) is
    compared field by field with Haskell's for the same snapshot ticked to the
    header's slot: the pool distribution pool by pool (exact sigma, stake, VRF
    key hash, total), the header and body size limits and the protocol version.
    """
    frozen = json.loads((CHAIN / "views.oracle.json").read_text())
    rows = frozen["views"]
    assert [r["slot"] for r in rows] == [h.slot for h in inputs.headers]
    views = R.EpochLedgerViews(inputs.cfg.ledger, inputs.snapshots)
    for row in rows:
        snap, _src = views.snapshot_for(row["slot"])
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
    of epoch 1 fails the VRF proof (``VRFKeyBadProof``, Praos.hs:597-598).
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
    """A registered VRF key hash that is not the header's: ``VRFKeyWrongVRFKey`` (Praos.hs:587-592)."""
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
    (``VRFLeaderValueTooBig``, Praos.hs:599-600).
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
    Praos.hs:637).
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
    Praos.hs:636); the period check runs before the cold signature's.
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
# The real-chain runs: preview frozen, the full replay env-gated (VNODE-683)
# ---------------------------------------------------------------------------


def _summary(net: str) -> dict[str, Any]:
    return json.loads((EVIDENCE[net] / "summary.json").read_text())


def _frozen_header_state(net: str, slot: int) -> bytes:
    return (EVIDENCE[net] / f"header_state_{slot}.cbor").read_bytes()


def _praos_state_bytes(header_state: bytes) -> bytes:
    """The current era's ``PraosState`` of ``HeaderState`` bytes, by byte slicing only.

    ``HeaderState`` = ``[WithOrigin AnnTip, chain-dep telescope]``; the
    telescope's last element is ``[bound, WrapChainDepState]``
    (HeaderValidation.hs:728-750; the same walk as
    :func:`~vibe.tools.oracle.praos_preview_fixtures.praos_state_span`).
    """
    from vibe.cardano.binary.reader import CborReader

    r = CborReader(header_state)
    assert r.decode_list_len() == 2
    r.skip_term()
    eras = r.decode_list_len()
    for _ in range(eras - 1):
        r.skip_term()
    assert r.decode_list_len() == 2
    r.skip_term()
    s0 = r.offset()
    r.skip_term()
    return header_state[s0 : r.offset()]


def test_slot_epoch_is_the_eras_slot_to_epoch_not_slot_over_epoch_length() -> None:
    """``slot_epoch`` counts from the current era's start ``Bound``: on a preprod-shaped
    chain (four 21,600-slot Byron epochs, then 432,000-slot epochs from slot 86,400)
    ``slot // epochLength`` would be one epoch off for most of every epoch, and the
    live test's ">= 3 epochs" count with it.
    """
    from types import SimpleNamespace as NS

    bound = NS(bound_slot=86_400, bound_epoch=4)
    hfs = NS(era=CardanoEra.CONWAY, current=NS(current_start=bound))
    shape = NS(eras={CardanoEra.CONWAY: NS(era_epoch_size=432_000)})
    inputs = cast(Any, NS(final=NS(ext=NS(ledger_state=hfs)), cfg=NS(ledger=NS(shape=shape))))
    assert R.slot_epoch(inputs, 86_400) == 4
    assert R.slot_epoch(inputs, 86_400 + 432_000 - 1) == 4
    assert R.slot_epoch(inputs, 86_400 + 432_000) == 5
    assert R.slot_epoch(inputs, 86_400 + 2 * 432_000 + 5) == 6
    assert (86_400 + 432_000 - 1) // 432_000 == 1  # the formula it replaces


def test_preview_evidence_covers_three_epochs_with_zero_rejections() -> None:
    """The frozen preview run: >= 3 whole epochs of Conway headers, every one validated."""
    s = _summary("preview")
    assert s["rejections"] == 0
    assert s["validated"] == s["headers"] == 8_814
    assert s["eras"] == [int(CardanoEra.CONWAY)]
    epochs = s["epochs"]
    assert epochs == list(range(epochs[0], epochs[-1] + 1)) and len(epochs) >= 4
    assert s["first"]["slot"] // s["epoch_length"] == epochs[0]
    assert s["last"]["slot"] == next(c for c in s["checkpoints"] if c["role"] == "final")["slot"]
    assert s["last"]["block_no"] - s["first"]["block_no"] + 1 == s["headers"]
    # A snapshot in each replayed epoch at or before its first header (EpochLedgerViews).
    assert {c["epoch"] for c in s["checkpoints"]} == set(epochs)
    assert s["chain_image"]["image_id"].startswith("sha256:")
    assert s["oracle"]["image_id"].startswith("sha256:")
    assert sum(s["views_per_snapshot"].values()) == s["headers"]


def test_preview_haskell_header_states_decode_and_reencode() -> None:
    """Each frozen Haskell ``HeaderState`` is 3.14a's decode re-encoded, byte for byte,
    and its digest is the one the summary recorded for Haskell and for vibe's replay.
    """
    s = _summary("preview")
    assert len(s["checkpoints"]) >= 5
    for c in s["checkpoints"]:
        raw = _frozen_header_state("preview", c["slot"])
        assert len(raw) == c["bytes"]
        assert hashlib.sha256(raw).hexdigest() == c["haskell_sha256"]
        st = decode_header_state(raw)
        assert encode_header_state(st) == raw, c["snapshot"]
        assert int(st.header_state_tip.ann_tip_slot_no) == c["slot"]
        # vibe's replayed HeaderState at this slot had exactly Haskell's bytes.
        assert c["vibe_sha256"] == c["haskell_sha256"], c["snapshot"]
        assert c["vibe_source"] == ("decode" if c["role"] == "start" else "replay")


def test_preview_header_states_match_m733_praos_state_fixtures() -> None:
    """Provenance: at the three slots M7.3.3's preview fixtures share with this run
    (cut from db-analyser runs over the same DB), the frozen ``PraosState`` is the
    fixture byte for byte, by slicing and through 3.14a's decode.
    """
    checkpoints = {c["slot"] for c in _summary("preview")["checkpoints"]}
    fixtures = {
        int(p.stem.removeprefix("praos_state_")): p
        for p in PRAOS_FIXTURES.glob("praos_state_*.cbor")
    }
    shared = 0
    for slot in sorted(checkpoints & fixtures.keys()):
        fixture = fixtures[slot]
        raw = _frozen_header_state("preview", slot)
        want = fixture.read_bytes()
        assert _praos_state_bytes(raw) == want, slot
        praos = decode_header_state(raw).header_state_chain_dep.current.current_state
        assert P.encode_praos_state(praos) == want
        shared += 1
    assert shared == 3


def test_preview_evidence_mutation_is_caught() -> None:
    """The offline checks are not vacuous: one flipped byte of a frozen ``PraosState``
    no longer equals the M7.3.3 fixture, and its digest no longer equals vibe's.
    """
    c = next(c for c in _summary("preview")["checkpoints"] if c["slot"] == 89735034)
    raw = bytearray(_frozen_header_state("preview", c["slot"]))
    praos = _praos_state_bytes(bytes(raw))
    at = bytes(raw).index(praos) + len(praos) - 1
    raw[at] ^= 0x01
    assert (
        _praos_state_bytes(bytes(raw))
        != (PRAOS_FIXTURES / "praos_state_89735034.cbor").read_bytes()
    )
    assert hashlib.sha256(bytes(raw)).hexdigest() != c["vibe_sha256"]


#: A pin row of an infra README's image table: arch, then the (containerd) image ID.
_PIN_ROW = re.compile(r"^\| (?:amd64|arm64) \| `(sha256:[0-9a-f]{64})`", re.MULTILINE)


@pytest.mark.parametrize("run", ("preview", *PV11))
def test_preview_replay_meta_names_the_summarys_pinned_images(run: str) -> None:
    """EVID-4 (m7.3.9b, VNODE-683): ``replay.meta.json``, the hand-written provenance
    record of each preview evidence directory (the preview window and the two PV 11
    windows; ``--freeze-live`` rewrites ``summary.json`` and leaves it alone), names
    the images ``summary.json`` recorded. The chain image is pinned in
    ``infra/devnet/README.md``, its base in ``infra/haskell-oracle/README.md`` and the
    oracle in the ledger oracle's ``PINNED_IMAGES``. A re-freeze with another image
    fails here until the record follows it. The record covers every other file.
    """
    from vibe.tools.oracle.ledger import PINNED_IMAGES

    meta = json.loads((EVIDENCE[run] / "replay.meta.json").read_text())
    s = _summary(run)
    chain, oracle = meta["chain_image"], meta["oracle"]
    assert (chain["image"], chain["image_id"]) == (
        s["chain_image"]["image"],
        s["chain_image"]["image_id"],
    )
    assert (oracle["image_id"], oracle["ops"]) == (s["oracle"]["image_id"], s["oracle"]["ops"])
    assert chain["image_id"] in _PIN_ROW.findall((REPO / "infra/devnet/README.md").read_text())
    base_pins = _PIN_ROW.findall((REPO / "infra/haskell-oracle/README.md").read_text())
    assert chain["base_image_id"] in base_pins
    assert oracle["image_id"] in {p.manifest_digest for p in PINNED_IMAGES}
    covered = {*meta["covers"], "replay.meta.json"}
    for f in EVIDENCE[run].iterdir():
        assert re.sub(r"_\d+\.cbor$", "_<slot>.cbor", f.name) in covered, f.name


#: The header on the epoch-1500 candidate-nonce cut-off slot
#: (1500 * 86400 + 86400 - 34560): its slot + window equals ``firstSlotNextEpoch``.
CUTOFF_HEADER = (129_651_840, "d23af03103c1b862a1f60f04c2333f22b23af3af626fb431fbef8f40ddda72c1")


@pytest.mark.parametrize("run", PV11)
def test_preview_pv11_evidence_has_zero_rejections_and_equal_header_states(run: str) -> None:
    """The frozen PV 11 windows: every header validated, 3 or more epochs, every
    Haskell ``HeaderState`` 3.14a's decode re-encoded and equal to vibe's replay.
    """
    s = _summary(run)
    assert s["network"] == "preview"
    assert s["rejections"] == 0
    assert s["validated"] == s["headers"] > 0
    assert s["eras"] == [int(CardanoEra.CONWAY)]
    epochs = s["epochs"]
    assert epochs == list(range(epochs[0], epochs[-1] + 1)) and len(epochs) >= 4
    assert s["last"]["block_no"] - s["first"]["block_no"] + 1 == s["headers"]
    assert s["last"]["slot"] == next(c for c in s["checkpoints"] if c["role"] == "final")["slot"]
    assert {c["epoch"] for c in s["checkpoints"]} == set(epochs)
    assert sum(s["views_per_snapshot"].values()) == s["headers"]
    for c in s["checkpoints"]:
        raw = _frozen_header_state(run, c["slot"])
        assert hashlib.sha256(raw).hexdigest() == c["haskell_sha256"] == c["vibe_sha256"]
        st = decode_header_state(raw)
        assert encode_header_state(st) == raw, c["snapshot"]
        assert int(st.header_state_tip.ann_tip_slot_no) == c["slot"]
        assert c["vibe_source"] == ("decode" if c["role"] == "start" else "replay")


@pytest.mark.parametrize("run", PV11)
def test_preview_pv11_headers_are_major_11_and_12_only(run: str) -> None:
    """Sub-totals by header ``hbProtVer``: no major-10 header is left in either window
    (the last one is a 10.0 header at slot 114,562,573), and every header is counted once.
    """
    s = _summary(run)
    headers, majors = PV11_COUNTS[run]
    assert s["headers"] == headers
    pv = s["header_protocol_versions"]
    assert sum(pv.values()) == s["headers"]
    got: dict[int, int] = {}
    for k, n in pv.items():
        got[int(k.split(".")[0])] = got.get(int(k.split(".")[0]), 0) + n
    assert got == majors


def test_preview_pv11_tip_window_has_the_11_7_and_12_786448_headers() -> None:
    """The tip window carries the minor versions the header decode must take whole
    (``pvMinor`` is a ``Word32``): 11.7 and 12.786448.
    """
    pv = _summary("preview-pv11-tip")["header_protocol_versions"]
    assert pv.get("11.7", 0) > 0 and pv.get("12.786448", 0) > 0


def test_preview_pv11_cut_window_passes_a_header_on_the_nonce_cutoff() -> None:
    """Real data through the strict ``<`` of ``reupdateChainDepState`` (Praos.hs:519): a
    replayed header sits exactly on epoch 1500's cut-off slot, and the replay still
    ends every later ``HeaderState`` (epoch 1501's nonces included) equal to Haskell's.
    """
    s = _summary("preview-pv11-cut")
    cut = s["nonce_cutoffs"]
    assert cut["window"] == 34_560
    e1500 = next(e for e in cut["epochs"] if e["epoch"] == 1500)
    assert e1500["cutoff_slot"] == CUTOFF_HEADER[0]
    assert [(n["slot"], n["hash"], n["distance"]) for n in e1500["nearest"]] == [
        (*CUTOFF_HEADER, 0)
    ]
    later = [c for c in s["checkpoints"] if c["slot"] > CUTOFF_HEADER[0]]
    assert later and all(c["vibe_sha256"] == c["haskell_sha256"] for c in later)


class _RecordingViews(R.EpochLedgerViews):
    """The replay's views, recording each slot's Praos view in the comparable form."""

    def __init__(self, ledger_cfg: Any, snapshots: Any) -> None:
        super().__init__(ledger_cfg, snapshots)
        self.seen: dict[int, tuple[str, Any]] = {}

    def praos_view(self, slot: int) -> P.PraosLedgerView:
        view = super().praos_view(slot)
        snap, _src = self.snapshot_for(slot)
        pv = view.plv_protocol_version
        self.seen[slot] = (
            snap.name,
            (
                _ours(view),
                view.plv_max_header_size,
                view.plv_max_body_size,
                [int(pv.major), pv.minor],
            ),
        )
        return view


@pytest.mark.oracle  # the replay directory is outside the repository (m7.0.15)
@pytest.mark.timeout(3600)
@pytest.mark.parametrize("net", sorted(LIVE_ENV))
def test_live_chain_last_epochs_replay_equals_db_analyser(net: str) -> None:
    """The same replay over the last 3 or more epochs of a public chain.

    The directory has the layout of :class:`~vibe.tools.oracle.praos_header_replay.ReplayInputs`,
    with ``start`` naming the snapshot the run starts from. Zero rejections, and
    every snapshot's ``HeaderState`` (the final one at the last block included)
    equal byte for byte. Where the run's evidence is frozen, the run is that
    one: the same headers, the same digests, and every header's ledger view
    equal to the oracle's frozen ``protocolLedgerView``.
    """
    env = LIVE_ENV[net]
    root = os.environ.get(env)
    if not root:
        pytest.skip(HELD.format(env=env, net=net))
    inputs = R.load_replay_dir(Path(root))
    views = _RecordingViews(inputs.cfg.ledger, inputs.snapshots)
    res = R.replay_headers(
        inputs.cfg.protocol,
        views,
        inputs.start,
        inputs.headers,
        checkpoint_slots=[s.tip_slot for s in inputs.snapshots],
    )
    assert res.rejected is None
    assert res.validated == len(inputs.headers) > 0
    epochs = {_epoch(inputs, h.slot) for h in inputs.headers}
    assert len(epochs) >= 3
    checked = 0
    for snap in inputs.snapshots:
        if snap.tip_slot in res.checkpoints:
            got = R.encode_replayed_header_state(res.checkpoints[snap.tip_slot])
            assert got == R.header_state_bytes(snap.data), snap.name
            checked += 1
    assert checked == len(inputs.snapshots) - 1  # every one but the start
    assert res.state is not None
    final = R.encode_replayed_header_state(res.state)
    assert final == R.header_state_bytes(inputs.final.data)
    if net not in FROZEN:
        return
    s = _summary(net)
    assert s["headers"] == len(inputs.headers)
    if "header_protocol_versions" in s:
        # The PV sub-totals and the cut-off placement are re-derived from the
        # chunks, not only read back from the frozen summary.
        assert s["header_protocol_versions"] == V.header_protocol_versions(inputs.headers)
        assert s["nonce_cutoffs"] == V.nonce_cutoffs(Path(root), inputs)
    assert (s["first"]["hash"], s["last"]["hash"]) == (
        inputs.headers[0].hash.hex(),
        inputs.headers[-1].hash.hex(),
    )
    for c in s["checkpoints"]:
        assert (
            c["haskell_sha256"] == hashlib.sha256(_frozen_header_state(net, c["slot"])).hexdigest()
        )
    by_slot = {c["slot"]: c for c in s["checkpoints"]}
    for slot, state in res.checkpoints.items():
        want = by_slot[slot]["vibe_sha256"]
        assert hashlib.sha256(R.encode_replayed_header_state(state)).hexdigest() == want
    frozen = json.loads((EVIDENCE[net] / "views.oracle.json").read_text())
    pools = [_haskell_pools(pd) for pd in frozen["pool_distrs"]]
    slots = []
    for row in frozen["views"]:
        assert (row["era"], row["protocol"]) == ("conway", "praos")
        want = (
            pools[row["pool_distr"]],
            row["max_header_size"],
            row["max_body_size"],
            row["protocol_version"],
        )
        for slot in row["slots"]:
            assert views.seen[slot] == (row["snapshot"], want), slot
        slots += row["slots"]
    assert slots == [h.slot for h in inputs.headers]


@pytest.mark.oracle  # the replay directory is outside the repository (m7.0.15)
@pytest.mark.timeout(3600)
def test_live_preview_mutations_are_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """The preview replay is not vacuous: on real preview headers, a nonce that never
    rotates fails the first header of the next epoch (``VRFKeyBadProof``,
    Praos.hs:597-598), one flipped KES signature byte fails that header
    (``InvalidKesSignatureOCERT``, Praos.hs:645-646) and a tiny stake fails the
    first header (``VRFLeaderValueTooBig``, Praos.hs:599-600).
    """
    root = os.environ.get(LIVE_ENV["preview"])
    if not root:
        pytest.skip(HELD.format(env=LIVE_ENV["preview"], net="preview"))
    inputs = R.load_replay_dir(Path(root))

    target = inputs.headers[100]

    def flipped(v: P.HeaderView) -> P.HeaderView:
        sig = bytearray(v.hv_signature)
        sig[0] ^= 0x01
        return dataclasses.replace(v, hv_signature=bytes(sig))

    h, err = _rejected(_replay(inputs, view_of=_mutate_header(target, flipped)))
    assert h is target and isinstance(err, P.InvalidKesSignatureOCERT)

    pool = _issuer(inputs.headers[0])
    tiny = _EditedViews(
        inputs,
        lambda _s, v: _edit_pool(
            v, pool, lambda e: dataclasses.replace(e, individual_pool_stake=Fraction(1, 10**12))
        ),
    )
    h, err = _rejected(_replay(inputs, views=tiny))
    assert h == inputs.headers[0] and isinstance(err, P.VRFLeaderValueTooBig)

    monkeypatch.setattr(P, "is_new_epoch", lambda *_a: False)
    h, err = _rejected(_replay(inputs))
    assert h == _first_of_epoch(inputs, _epoch(inputs, inputs.headers[0].slot) + 1)
    assert isinstance(err, P.VRFKeyBadProof)


@pytest.mark.oracle  # the replay directory is outside the repository (m7.0.15)
@pytest.mark.timeout(3600)
def test_live_pv11_cut_nonce_cutoff_le_mutant_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """The ``pv11-cut`` header on the cut-off slot is load-bearing: a ``<=`` of
    ``reupdateChainDepState``'s ``slot + window < firstSlotNextEpoch`` (Praos.hs:519)
    lets that header's VRF output into the candidate nonce, so epoch 1501's nonce
    differs and the first header of 1501 fails its VRF proof (``VRFKeyBadProof``).
    """
    env = LIVE_ENV["preview-pv11-cut"]
    root = os.environ.get(env)
    if not root:
        pytest.skip(HELD.format(env=env, net="preview-pv11-cut"))
    inputs = R.load_replay_dir(Path(root))
    strict = P.reupdate_chain_dep_state
    hits: list[int] = []

    def le(cfg: P.PraosConfig, view: P.HeaderView, slot: int, ticked: Any) -> Any:
        st = strict(cfg, view, slot, ticked)
        ei = cfg.praos_epoch_info
        window = cfg.praos_params.praos_randomness_stabilisation_window
        if slot + window == ei.epoch_info_first(ei.epoch_info_epoch(slot) + 1):
            hits.append(slot)
            st = dataclasses.replace(st, praos_state_candidate_nonce=st.praos_state_evolving_nonce)
        return st

    monkeypatch.setattr(P, "reupdate_chain_dep_state", le)
    h, err = _rejected(_replay(inputs))
    assert hits == [CUTOFF_HEADER[0]]
    assert h == _first_of_epoch(inputs, 1501)
    assert isinstance(err, P.VRFKeyBadProof)
