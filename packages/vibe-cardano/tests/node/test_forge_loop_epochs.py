"""The forge loop's FORGE-6 gates 3 and 4 read per-era epochs (M7.3.17b: BHFC-3, FORGE-7, RUN-6).

``tip_and_slot_epochs`` is ``epochInfoLedger (configLedger cfg) (ledgerState
<$> getCurrentLedger)`` (ouroboros-consensus Ouroboros/Consensus/HardFork/
Combinator/State.hs:161-168 at 88ae3dbc): the hard fork ``EpochInfo`` of the
ChainDB's current ledger, so an epoch is the era's (Byron's 21600 slots on
preprod and mainnet), never one era's ``slot // epochLength``. A slot past the
summary's horizon is ``PastHorizonException`` (HardFork/History/Qry.hs:456),
which the loop skips as ``Forge.Loop.EpochPastHorizon``.

The other forge-loop tests stand in single-era epochs (``run_loop``'s
``epoch_length``); these run the real function:

* over the preprod ``pInfoInitLedger`` (``protocolInfoCardano`` of the
  published preprod configuration, ``tests/conformance/vectors/node/configs/
  preprod``): Byron at Origin, ``k`` = 2160, so the summary's horizon is
  ``applySafeZone`` of slot 0 + 2k = 4320, the end of Byron epoch 0: slot
  21600, epoch 1 (``mkUpperBound``, HardFork/History/Summary.hs). Slot 21600
  itself is still answered (``ERelToAbsSlot``/``ERelToAbsEpoch`` treat the
  bound as inclusive at an epoch's first slot, Qry.hs:330-342); 21601 is past
  the horizon;
* through the forge loop over that ledger: the boundary wait (gate 4) falls at
  Byron's 21600, not Shelley's 432000, and past the horizon the loop skips the
  slot and keeps running;
* over the node's ChainDB on the frozen 11.2.4 devnet database (Conway at
  slot 1812, 500-slot epochs).
"""

from __future__ import annotations

import functools
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.cardano.node import ProtocolInfo, protocol_info_cardano
from vibe.cardano.consensus.hardfork.cardano.protocol_params import protocol_params_from_files
from vibe.cardano.consensus.hardfork.combinator.state import reconstruct_summary_ledger
from vibe.cardano.node import forge_loop as forge_loop_mod
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.cardano.node.protocol.cardano import read_genesis_files
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs

from .forge_harness import DEVNET_TIP_SLOT, run_loop, with_devnet_chain_db
from .test_node import _make_pool_keys

REPO = Path(__file__).resolve().parents[4]
PREPROD = REPO / "tests/conformance/vectors/node/configs/preprod/config.json"

#: The real function: ``run_loop`` monkeypatches the module attribute.
_REAL_TIP_AND_SLOT_EPOCHS = forge_loop_mod.tip_and_slot_epochs

BYRON_EPOCH = 21_600


@functools.cache
def _preprod_pinfo() -> ProtocolInfo:
    nc = build_node_configuration(["run", "--config", str(PREPROD)])
    files = read_genesis_files(nc.protocol_config, nc.protocol_files)
    params = protocol_params_from_files(nc.protocol_config, files)
    fs = io_has_fs(MountPoint(str(Path(nc.protocol_config.shelley.genesis_file).parent)))
    return protocol_info_cardano(fs, params)


def _preprod_chain_db() -> Any:
    """A ChainDB whose current ledger is preprod's ``pInfoInitLedger``."""
    pinfo = _preprod_pinfo()
    return SimpleNamespace(get_current_ledger=lambda: pinfo.pinfo_init_ledger)


def _preprod_epochs(tip_slot: int, slot: int) -> tuple[int, int] | None:
    return _REAL_TIP_AND_SLOT_EPOCHS(
        _preprod_pinfo().pinfo_config, _preprod_chain_db(), tip_slot, slot
    )


@pytest.mark.unit
def test_preprod_genesis_summary_ends_at_byron_epoch_1() -> None:
    """The horizon the next tests rely on: Byron's safe zone from Origin ends at slot 21600."""
    pinfo = _preprod_pinfo()
    summary = reconstruct_summary_ledger(
        pinfo.pinfo_config.ledger, pinfo.pinfo_init_ledger.ledger_state
    )
    end = summary.eras[-1].era_end
    assert (end.bound_slot, end.bound_epoch) == (BYRON_EPOCH, 1)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("tip_slot", "slot", "expected"),
    [
        (0, 0, (0, 0)),
        (0, BYRON_EPOCH - 1, (0, 0)),
        (BYRON_EPOCH - 1, BYRON_EPOCH, (0, 1)),
        (0, BYRON_EPOCH, (0, 1)),
    ],
)
def test_preprod_epochs_are_byron_sized(
    tip_slot: int, slot: int, expected: tuple[int, int]
) -> None:
    """Slot 21600 starts Byron epoch 1; ``slot // 432000`` would say epoch 0."""
    assert _preprod_epochs(tip_slot, slot) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    ("tip_slot", "slot"),
    [(0, BYRON_EPOCH + 1), (0, 2 * BYRON_EPOCH), (0, 86_400), (BYRON_EPOCH + 1, BYRON_EPOCH)],
)
def test_preprod_slot_past_the_horizon_is_none(tip_slot: int, slot: int) -> None:
    """Either slot past the summary's horizon: ``PastHorizonException`` gives ``None``."""
    assert _preprod_epochs(tip_slot, slot) is None


def _gate_slots(caplog: pytest.LogCaptureFixture, event: str) -> list[int]:
    return [
        int(r.args[0])  # type: ignore[index, arg-type]
        for r in caplog.records
        if r.name == "vibe.cardano.node.forge_loop" and r.msg.startswith(f"Forge.Loop.{event}:")
    ]


@pytest.mark.unit
def test_forge_loop_gates_use_byron_epochs_and_skip_past_the_horizon(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The loop over the preprod genesis ledger, from slot 21595, tip 3 slots behind.

    Slot 21600 (tip 21597, Byron epoch 0) is one epoch past the tip:
    ``EpochBoundaryWait``. Slots 21601 on are past the horizon:
    ``EpochPastHorizon``, and the loop keeps running (``run.raised`` is
    ``None``). No slot after 21599 forges.
    """
    with caplog.at_level("DEBUG", logger="vibe.cardano.node.forge_loop"):
        run = run_loop(
            _make_pool_keys(),
            lag=3,
            start_slot=BYRON_EPOCH - 5,
            slots=10,
            epochs=_preprod_epochs,
        )
    assert run.raised is None
    assert _gate_slots(caplog, "EpochBoundaryWait") == [BYRON_EPOCH]
    assert _gate_slots(caplog, "EpochBoundarySkip") == []
    assert _gate_slots(caplog, "EpochPastHorizon") == list(range(BYRON_EPOCH + 1, BYRON_EPOCH + 6))
    assert all(b.get_header_fields().slot < BYRON_EPOCH for b in run.blocks)


@pytest.mark.golden
def test_devnet_chain_db_epochs(tmp_path: Path) -> None:
    """The node's ChainDB on Haskell's devnet database (tip slot 1812, Conway, 500-slot
    epochs): its current ledger gives the tip epoch 3, slot 2000 epoch 4, and the last
    slot of the summary's horizon epoch is answered while the slot after it is not.
    """

    def body(config: Any, chain_db: Any) -> Any:
        cfg = config.protocol_info.pinfo_config
        summary = reconstruct_summary_ledger(
            cfg.ledger, chain_db.get_current_ledger().ledger_state
        )
        end = summary.eras[-1].era_end
        return (
            end.bound_slot,
            _REAL_TIP_AND_SLOT_EPOCHS(cfg, chain_db, DEVNET_TIP_SLOT, 1999),
            _REAL_TIP_AND_SLOT_EPOCHS(cfg, chain_db, DEVNET_TIP_SLOT, 2000),
            _REAL_TIP_AND_SLOT_EPOCHS(cfg, chain_db, DEVNET_TIP_SLOT, end.bound_slot - 1),
            _REAL_TIP_AND_SLOT_EPOCHS(cfg, chain_db, DEVNET_TIP_SLOT, end.bound_slot + 1),
        )

    end_slot, at_1999, at_2000, last, past = with_devnet_chain_db(tmp_path, body)
    assert (at_1999, at_2000) == ((3, 3), (3, 4))
    assert last == (3, end_slot // 500 - 1)
    assert past is None
