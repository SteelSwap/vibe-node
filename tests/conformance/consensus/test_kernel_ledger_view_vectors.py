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
* past ``maxFor``: the library forecast raises ``OutsideForecastRange`` with
  Haskell's ``outsideForecastMaxFor``; the kernel's interim (decision D-I2) has no
  range exit and answers from the epoch's held pool distribution, or raises
  ``NoHeldLedgerView`` for an epoch it has none for.
"""

from __future__ import annotations

import json
import shutil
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
    # completed forecast then runs TICKF, which needs the typed ConwayGovState of the
    # held snapshot: M7.4.3 (VNODE-491, held off). When it lands, delete the raises and
    # the forecast must equal Haskell's frozen view at that slot.
    with pytest.raises(RuntimeError, match="dummyEpochInfo used"):
        f.forecast_for(max_for - 1)
    ledger_cfg, ext = _ledger_cfg_and_state(row)
    era = held.era
    ei = summary_to_epoch_info(hard_fork_summary(ledger_cfg, ext.ledger_state))
    completed = complete_ledger_config(ledger_cfg.per_era[era], ei)
    (haskell,) = [v for v in row["views"] if v["ok"] and v["slot"] == max_for - 1]
    with pytest.raises(NotImplementedError, match="m7.4.3-conway-gov-types"):
        view = fc.ledger_view_forecast_at(completed, held.state).forecast_for(max_for - 1)
        _same_view(view, haskell)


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
