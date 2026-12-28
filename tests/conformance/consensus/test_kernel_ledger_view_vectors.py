"""The node kernel's ledger view equals Haskell's ``ledgerViewForecastAt`` pool by pool.

Plan module 3.11b (M7.3.11, VNODE-583): the forge loop's leader check reads
``NodeKernel.ledger_view(slot)``, the port of ``getLedgerView``
(ouroboros-consensus-diffusion Ouroboros/Consensus/NodeKernel/Forge.hs:325-352),
answered from one held ``ExtLedgerState``. Here the held state is vibe's own decode
(``decode_ext_ledger_state``, plan module 3.14a) of the db-analyser 11.2.4 V2
snapshots of the Conway devnet, and the expected answers are the pinned ledger
oracle's ``ledger_view_forecast`` and ``protocol_ledger_view`` for the same
snapshots (``tests/conformance/vectors/consensus/ledger-view-forecast/``, frozen by
3.11a with the pinned e3 image).

Haskell's ``pool_distr_cbor`` is read with ``cbor2``, not with vibe's codec, and
compared pool by pool: the exact ``individualPoolStake`` rational (the sigma the
forge loop's ``meetsLeaderThreshold`` reads, Praos.hs:541-561), the absolute
stake, the VRF key hash, and the total active stake.

Rows:

* the tip slot and a later slot of the tip's epoch: the whole view, as Haskell's
  ``currentForecast`` and ``futureForecast`` give it;
* a slot of the next epoch inside the forecast range: the pool distribution
  (``ssStakeMarkPoolDistr`` of the held snapshots, what TICKF installs,
  Conway Rules/Tickf.hs:47), and the same for Haskell's ``protocolLedgerView`` of
  the state ticked across the boundary;
* every slot of the next epoch inside the forecast range (M7.4.24's acceptance): the
  library's ``futureForecast`` (TICKF), on the snapshot-loaded and on a
  ``StateStore``-loaded state, gives the ``nesPd`` Haskell's ledger holds after the
  boundary (the ``epoch-boundary`` vectors' ``post.pd.cbor``), with two TICKF mutants;
* past ``maxFor``: the library forecast raises ``OutsideForecastRange`` with
  Haskell's ``outsideForecastMaxFor``; the kernel's interim (decision D-I2) has no
  range exit and answers from the epoch's held pool distribution, or raises
  ``NoHeldLedgerView`` for an epoch it has none for.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import shutil
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any

import cbor2
import pytest

from vibe.cardano.consensus import forecast as fc
from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config
from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    read_cardano_protocol_params,
)
from vibe.cardano.consensus.hardfork.combinator.basics import complete_ledger_config
from vibe.cardano.consensus.hardfork.combinator.ledger import hard_fork_summary
from vibe.cardano.consensus.hardfork.history.epoch_info import summary_to_epoch_info
from vibe.cardano.consensus.ledger.snapshot import decode_ext_ledger_state
from vibe.cardano.consensus.protocol.praos import PraosLedgerView
from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.state_codec import enc_pool_distr
from vibe.cardano.ledger.eras.conway.rules import tickf as tickf_mod
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.cardano.ledger.eras.shelley.ledger_state_codec import UndecodedGovState
from vibe.cardano.ledger.state_store import StateStore
from vibe.cardano.ledger.state_store.snapshots import StoredPulserGovState
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.cardano.node.forge_loop import leader_sigma
from vibe.cardano.node.kernel import NodeKernel, NoHeldLedgerView
from vibe.cardano.storage.immutable_db.api import Tip
from vibe.tools.oracle.ledger_view_forecast_vectors import OUT, VECTORS

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

PENDING = (
    "ledger-view-forecast vectors not frozen: run "
    "python -m vibe.tools.oracle.ledger_view_forecast_vectors with the pinned e3 image"
)
ROWS: list[dict[str, Any]] = (
    [json.loads(line) for line in OUT.read_text().splitlines()] if OUT.exists() else []
)
EPOCH_LENGTH = 500  # the devnet's shelley-genesis epochLength
CONWAY = 6  # the Cardano HFC era index
CONWAY_VERSION = nes_codec.CONWAY.version
EPOCH_BOUNDARY = VECTORS / "ledger/epoch-boundary"


def _rows() -> list[Any]:
    return ROWS or [pytest.param(None, marks=pytest.mark.skip(reason=PENDING))]


def _ledger_cfg_and_state(row: dict[str, Any]) -> tuple[Any, Any]:
    """The Cardano ledger config of the row's devnet and its snapshot's ExtLedgerState."""
    ext = decode_ext_ledger_state((VECTORS / row["snapshot"] / "state").read_bytes())
    path = VECTORS / row["env"] / "env/configuration.yaml"
    npc = build_node_configuration(["run", "--config", str(path)]).protocol_config
    return cardano_ledger_config(read_cardano_protocol_params(npc)), ext


def _kernel(row: dict[str, Any]) -> NodeKernel:
    ledger_cfg, ext = _ledger_cfg_and_state(row)
    kernel = NodeKernel(chain_db=None)
    kernel.set_ext_ledger_state(ledger_cfg, ext)
    return kernel


def _haskell_pools(pool_distr_cbor: str) -> tuple[dict[bytes, tuple[Fraction, int, bytes]], int]:
    """Haskell's ``PoolDistr`` read with cbor2: ``[{pool: [ratio, stake, vrf]}, total]``."""
    pools, total = cbor2.loads(bytes.fromhex(pool_distr_cbor))
    out = {}
    for pool, entry in pools.items():
        ratio = entry[0]
        if isinstance(ratio, cbor2.CBORTag):  # tag 30 [n, d], if cbor2 leaves it tagged
            ratio = Fraction(*ratio.value)
        out[bytes(pool)] = (Fraction(ratio), int(entry[1]), bytes(entry[2]))
    return out, int(total)


def _ours(view: PraosLedgerView) -> tuple[dict[bytes, tuple[Fraction, int, bytes]], int]:
    pd = view.plv_pool_distr
    pools = {}
    for pool, ips in pd.un_pool_distr.items():
        assert isinstance(ips.individual_pool_stake, Fraction)
        pools[bytes(pool)] = (
            ips.individual_pool_stake,
            ips.individual_total_pool_stake.un_compact_coin,
            bytes(ips.individual_pool_stake_vrf),
        )
    return pools, pd.pd_total_active_stake.un_non_zero.un_coin


def _same_view(view: PraosLedgerView, expected: dict[str, Any]) -> None:
    assert _ours(view) == _haskell_pools(expected["pool_distr_cbor"])
    pv = view.plv_protocol_version
    assert (view.plv_max_header_size, view.plv_max_body_size) == (
        expected["max_header_size"],
        expected["max_body_size"],
    )
    assert [int(pv.major), pv.minor] == expected["protocol_version"]


@pytest.mark.parametrize("row", _rows(), ids=lambda r: r["name"] if r else "pending")
def test_kernel_view_in_the_tips_epoch_equals_haskell(row: dict[str, Any]) -> None:
    """The tip slot and the later in-range slots of its epoch: the whole view."""
    kernel = _kernel(row)
    tip_epoch = row["tip"] // EPOCH_LENGTH
    rows = [v for v in row["views"] if v["ok"] and v["slot"] // EPOCH_LENGTH == tip_epoch]
    assert any(v["slot"] == row["forecast_at"] for v in rows)
    assert any(v["slot"] > row["forecast_at"] for v in rows)
    for v in rows:
        _same_view(kernel.ledger_view(v["slot"]), v)


@pytest.mark.parametrize("row", _rows(), ids=lambda r: r["name"] if r else "pending")
def test_kernel_view_of_the_next_epoch_has_haskells_pool_distr(row: dict[str, Any]) -> None:
    """A slot of the next epoch: the pool distribution TICKF and NEWEPOCH install.

    Mutation check: the held ``nesPd`` (the tip epoch's) differs from it here, so
    a view that kept ``nesPd`` across the boundary fails.
    """
    kernel = _kernel(row)
    next_epoch = row["tip"] // EPOCH_LENGTH + 1
    rows = [v for v in row["views"] if v["ok"] and v["slot"] // EPOCH_LENGTH == next_epoch]
    rows += [p for p in row["protocol_ledger_views"] if p["slot"] // EPOCH_LENGTH == next_epoch]
    assert rows, "no next-epoch row"
    tip_pools = _ours(kernel.ledger_view(row["forecast_at"]))
    for v in rows:
        ours = _ours(kernel.ledger_view(v["slot"]))
        assert ours == _haskell_pools(v["pool_distr_cbor"])
        assert ours != tip_pools


@pytest.mark.parametrize("row", _rows(), ids=lambda r: r["name"] if r else "pending")
def test_forge_sigma_of_each_devnet_pool_is_haskells(row: dict[str, Any]) -> None:
    """The sigma the forge loop's leader check reads, per devnet pool, is Haskell's.

    ``leader_sigma`` is ``maybe 0 individualPoolStake`` of the view, the value
    ``meetsLeaderThreshold`` compares (Praos.hs:558-561); a pool absent from the
    distribution has sigma 0.
    """
    kernel = _kernel(row)
    checked = 0
    for v in row["views"]:
        if not v["ok"]:
            continue
        view = kernel.ledger_view(v["slot"])
        haskell, _total = _haskell_pools(v["pool_distr_cbor"])
        for pool, (ratio, _stake, _vrf) in haskell.items():
            assert leader_sigma(view, pool) == ratio
            checked += 1
        assert leader_sigma(view, b"\xee" * 28) == 0
    assert checked >= 9


@pytest.mark.parametrize("row", _rows(), ids=lambda r: r["name"] if r else "pending")
def test_one_slot_past_max_for_is_outside_the_forecast_range(row: dict[str, Any]) -> None:
    """The library forecast at ``maxFor`` raises Haskell's ``OutsideForecastRange``."""
    kernel = _kernel(row)
    held = kernel._held
    assert held is not None
    f = fc.ledger_view_forecast_at(held.cfg, held.state)
    outside = [v for v in row["views"] if not v["ok"]]
    max_for = outside[0]["outside"]["max_for"]
    with pytest.raises(fc.OutsideForecastRange) as e:
        f.forecast_for(max_for)
    assert e.value == fc.OutsideForecastRange(row["forecast_at"], max_for, max_for)
    # Mutation check: the bound is exclusive, so maxFor - 1 is still in range and takes
    # the future branch (TICKF, M7.4.24). The kernel holds the era's partial config,
    # whose EpochInfo is ``dummyEpochInfo``; the HFC forecast completes it with the
    # summary's EpochInfo first (``completeLedgerConfig'``, Basics.hs:217-225). The
    # completed forecast then runs TICKF on the typed view of the held snapshot's
    # undecoded gov state (M7.4.3, ``typed_conway_gov_state``) and equals Haskell's
    # frozen view at that slot.
    with pytest.raises(RuntimeError, match="dummyEpochInfo used"):
        f.forecast_for(max_for - 1)
    ledger_cfg, ext = _ledger_cfg_and_state(row)
    era = held.era
    ei = summary_to_epoch_info(hard_fork_summary(ledger_cfg, ext.ledger_state))
    completed = complete_ledger_config(ledger_cfg.per_era[era], ei)
    (haskell,) = [v for v in row["views"] if v["ok"] and v["slot"] == max_for - 1]
    view = fc.ledger_view_forecast_at(completed, held.state).forecast_for(max_for - 1)
    _same_view(view, haskell)


def _boundary_file(row: dict[str, Any], name: str) -> bytes:
    """A file of the row's ``epoch-boundary`` case (the tick from the row's own
    snapshot to the next epoch's first slot), checked against its recorded sha256.
    """
    fixture = row["env"].split("/", 1)[1]
    snapshot = row["snapshot"].rsplit("/", 1)[1]
    meta = json.loads((EPOCH_BOUNDARY / "meta.json").read_text())
    (case,) = [
        c
        for c in meta["cases"]
        if c["fixture"] == fixture and c["snapshot"] == snapshot and not c.get("mutation")
    ]
    assert case["tick_slot"] == (row["tip"] // EPOCH_LENGTH + 1) * EPOCH_LENGTH
    data = (EPOCH_BOUNDARY / case["name"] / name).read_bytes()
    assert hashlib.sha256(data).hexdigest() == case["sha256"][name]
    return data


def _post_boundary_pool_distr(row: dict[str, Any]) -> bytes:
    """Haskell's ``nesPd`` after the tick from the row's snapshot to the next epoch's
    first slot: ``post.pd.cbor`` of the row's ``epoch-boundary`` case (11.2.4 ledger
    oracle, m7.4.13).
    """
    return _boundary_file(row, "post.pd.cbor")


def _completed_forecast(row: dict[str, Any], state: Any) -> Any:
    """``ledgerViewForecastAt`` of ``state`` under the HFC-completed Conway config."""
    ledger_cfg, ext = _ledger_cfg_and_state(row)
    ei = summary_to_epoch_info(hard_fork_summary(ledger_cfg, ext.ledger_state))
    return fc.ledger_view_forecast_at(
        complete_ledger_config(ledger_cfg.per_era[CONWAY], ei), state
    )


def _store_loaded(row: dict[str, Any], held_state: Any, store: StateStore) -> Any:
    """The held state with the row's ``NewEpochState`` decoded into a ``StateStore``
    (gov state a ``StoredPulserGovState``): the epoch-boundary case's ``pre.nes.cbor``,
    Haskell's ``NewEpochState`` of the same snapshot.
    """
    raw = _boundary_file(row, "pre.nes.cbor")
    nes = nes_codec.decode_new_epoch_state(raw, nes_codec.CONWAY, store)
    assert isinstance(nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state, StoredPulserGovState)
    return dataclasses.replace(held_state, shelley_ledger_state=nes)


def _next_epoch_forecasts_are(row: dict[str, Any], state: Any, want: bytes) -> int:
    """Every slot of the next epoch inside the forecast range, from its first slot to
    ``maxFor - 1``, gets the pool distribution ``want`` (pool by pool and as bytes).
    """
    f = _completed_forecast(row, state)
    first = (row["tip"] // EPOCH_LENGTH + 1) * EPOCH_LENGTH
    max_for = next(v for v in row["views"] if not v["ok"])["outside"]["max_for"]
    assert first < max_for <= first + EPOCH_LENGTH
    pools = _haskell_pools(want.hex())
    for slot in range(first, max_for):
        view = f.forecast_for(slot)
        assert _ours(view) == pools, slot
        e = Enc(CONWAY_VERSION)
        enc_pool_distr(e, view.plv_pool_distr)
        assert e.result() == want, slot
    return max_for - first


@pytest.mark.parametrize("row", _rows(), ids=lambda r: r["name"] if r else "pending")
def test_future_forecast_in_the_next_epoch_is_haskells_post_boundary_pool_distr(
    row: dict[str, Any], tmp_path: Path
) -> None:
    """The card's acceptance (M7.4.24, VNODE-581): ``futureForecast`` at every slot of
    epoch e+1 inside the forecast range, from the held state at the tip (no block of
    e+1 yet), gives the pool distribution Haskell's ledger holds after the boundary.

    Haskell's answer is the ``nesPd`` of the 11.2.4 oracle's tick to e+1's first slot
    (``epoch-boundary`` ``post.pd.cbor``). It is what ``GetPoolDistr2`` answers
    (``querySetSnapshotStakePoolDistr nes ∅ = nesPd``, cardano-ledger-api
    State/Query.hs:830-838) and what ``protocolLedgerView`` of the ticked state reads,
    whose frozen answer at that slot agrees. No block of e+1 changes it (BBODY does
    not write ``nesPd``, and only SNAP writes the snapshots NEWEPOCH took it from).
    The card's wording names ``GetStakeDistribution2``, which is
    ``poolsByTotalStakeFraction`` (Shelley API/Wallet.hs:185-202): the *instant* stake
    over the circulation, not a ledger-view distribution, so Haskell's own
    ``futureForecast`` does not equal it (its sigmas sum to 1; over the circulation the
    same pools' stake is about half of it on these devnets).

    Two forms of the held state, each through consensus's ``ledgerViewForecastAt``
    under the HFC-completed config: the snapshot decode the kernel holds (gov state
    undecoded) and the ``StateStore`` decode (``StoredPulserGovState``); both reach
    TICKF's boundary branch through M7.4.3's ``typed_conway_gov_state``.
    """
    want = _post_boundary_pool_distr(row)
    first = (row["tip"] // EPOCH_LENGTH + 1) * EPOCH_LENGTH
    (plv,) = [p for p in row["protocol_ledger_views"] if p["slot"] == first]
    assert plv["pool_distr_cbor"] == want.hex()
    kernel = _kernel(row)
    held = kernel._held
    assert held is not None and held.era == CONWAY
    nes = held.state.shelley_ledger_state
    assert isinstance(nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state, UndecodedGovState)
    e = Enc(CONWAY_VERSION)
    enc_pool_distr(e, nes.nes_pd)
    assert e.result() != want  # the pre-boundary nesPd is not the answer
    assert _next_epoch_forecasts_are(row, held.state, want) >= 100
    with StateStore.open(tmp_path / "store") as store:
        assert _next_epoch_forecasts_are(row, _store_loaded(row, held.state, store), want) >= 100


def _keeps_pre_boundary_pool_distr(real: Callable[..., Any]) -> Callable[..., Any]:
    """TICKF that never installs the mark's ``PoolDistr`` (forecasts from the tip's)."""

    def tickf(g: Any, nes0: Any, slot: int) -> Any:
        return dataclasses.replace(real(g, nes0, slot), nes_pd=nes0.nes_pd)

    return tickf


def _reads_the_set_snapshot(real: Callable[..., Any]) -> Callable[..., Any]:
    """TICKF that installs the ``set`` snapshot's distribution, one epoch older than
    the mark's (an off-by-one in which snapshot the boundary reads).
    """

    def tickf(g: Any, nes0: Any, slot: int) -> Any:
        nes = real(g, nes0, slot)
        return dataclasses.replace(nes, nes_pd=nes.nes_es.es_snapshots.ss_stake_set.ss_pool_distr)

    return tickf


@pytest.mark.parametrize("mutant", [_keeps_pre_boundary_pool_distr, _reads_the_set_snapshot])
@pytest.mark.parametrize("row", _rows(), ids=lambda r: r["name"] if r else "pending")
def test_post_boundary_forecast_mutants_are_killed(
    row: dict[str, Any], mutant: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each wrong TICKF fails the post-boundary comparison above."""
    want = _post_boundary_pool_distr(row)
    kernel = _kernel(row)
    assert kernel._held is not None
    monkeypatch.setattr(tickf_mod, "tickf_transition", mutant(tickf_mod.tickf_transition))
    with pytest.raises(AssertionError):
        _next_epoch_forecasts_are(row, kernel._held.state, want)


@pytest.mark.parametrize("row", _rows(), ids=lambda r: r["name"] if r else "pending")
def test_kernel_interim_past_max_for(row: dict[str, Any]) -> None:
    """Decision D-I2: the kernel has no range exit of its own.

    A slot past ``maxFor`` in an epoch with a held pool distribution gets it (the
    forge loop applies the range bound of the chain's tip instead); a slot of an
    epoch with none raises ``NoHeldLedgerView``.
    """
    kernel = _kernel(row)
    held_epochs = {row["tip"] // EPOCH_LENGTH, row["tip"] // EPOCH_LENGTH + 1}
    for v in row["views"]:
        if v["ok"]:
            continue
        slot = v["slot"]
        if slot // EPOCH_LENGTH in held_epochs:
            nxt = [
                w
                for w in row["views"]
                if w["ok"] and w["slot"] // EPOCH_LENGTH == slot // EPOCH_LENGTH
            ]
            assert _ours(kernel.ledger_view(slot)) == _haskell_pools(nxt[0]["pool_distr_cbor"])
        else:
            with pytest.raises(NoHeldLedgerView):
                kernel.ledger_view(slot)


class _TipOnlyImmutableDB:
    """An ImmutableDB whose tip is ``tip`` and that holds nothing after it.

    ``stream_after_point`` from the tip itself is an exhausted iterator
    (ImmutableDB/API.hs:538-576), so the boot's replay re-applies no header.
    """

    def __init__(self, tip: Tip) -> None:
        self._tip = tip

    def get_tip(self) -> Tip:
        return self._tip


@pytest.mark.parametrize("row", _rows(), ids=lambda r: r["name"] if r else "pending")
def test_mithril_boot_reads_the_highest_numbered_ledger_snapshot(
    row: dict[str, Any], tmp_path: Path
) -> None:
    """The Mithril boot path (``bootstrap_ext_ledger_state``) picks the snapshot
    ``defaultListSnapshots`` lists first, by number, and the kernel it feeds answers
    Haskell's view at the tip.

    Mutation check: ``999_decoy`` sorts after ``1349_db-analyser`` as a string, and
    its ``state`` does not decode, so a lexicographic choice fails. Since M7.3.14b
    the boot is ``tryNewestFirst`` (it skips an unusable snapshot and tries the
    next), so the decoy also gets a ``meta`` and the test checks that the
    numerically newest snapshot loaded with nothing skipped before it.
    """
    from vibe.cardano.sync.mithril import bootstrap_ext_ledger_state

    src = VECTORS / row["snapshot"]
    ledger = tmp_path / "ledger"
    shutil.copytree(src, ledger / src.name)
    (ledger / "999_decoy").mkdir()
    (ledger / "999_decoy" / "state").write_bytes(b"\x00")
    shutil.copy(src / "meta", ledger / "999_decoy" / "meta")
    path = VECTORS / row["env"] / "env/configuration.yaml"
    npc = build_node_configuration(["run", "--config", str(path)]).protocol_config
    params = read_cardano_protocol_params(npc)
    ann = decode_ext_ledger_state((src / "state").read_bytes()).header_state.header_state_tip
    tip = Tip(ann.ann_tip_slot_no, False, ann.ann_tip_block_no, ann.ann_tip_info.tip_info)
    boot = bootstrap_ext_ledger_state(tmp_path, _TipOnlyImmutableDB(tip), params)
    assert boot.snapshot.ds_number == int(src.name.split("_")[0])
    assert boot.skipped == () and boot.replayed == 0
    kernel = NodeKernel(chain_db=None)
    kernel.set_ext_ledger_state(cardano_ledger_config(params), boot.ext_ledger_state)
    tip_view = next(v for v in row["views"] if v["slot"] == row["forecast_at"])
    _same_view(kernel.ledger_view(tip_view["slot"]), tip_view)
