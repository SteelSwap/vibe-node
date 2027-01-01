"""The node kernel's Genesis State Machine: its arguments, its initial state and its thread.

Haskell: ``Ouroboros.Consensus.NodeKernel`` (NK below) and
``Ouroboros.Consensus.Node`` (NODE below), ouroboros-consensus 88ae3dbc,
``ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/``.
The state machine itself is the library :mod:`vibe.cardano.node.gsm`
(M7.3.19b); this module wires it into the running node (M7.3.19c):

====================================================  =====================================
Haskell                                               here
====================================================  =====================================
``GsmNodeKernelArgs`` of ``runWith`` (NODE:565-574,   :func:`node_gsm_kernel_args`
:982-989), ``llrnMaxCaughtUpAge`` (NODE:1142)
``varGsmState`` of ``initInternalState`` (NK:488-496) :func:`init_gsm_state`
====================================================  =====================================

Implementation module (no contract marker).
"""

from __future__ import annotations

import random
from collections.abc import Callable
from typing import Any

from vibe.cardano.network.block import WithOrigin
from vibe.core import stm

from .gsm import (
    DEFAULT_MAX_CAUGHT_UP_AGE,
    GsmNodeKernelArgs,
    HasBeenCaughtUp,
    clock_system_time_current,
    initialization_gsm_state,
    real_duration_until_too_old,
    real_marker_file_view,
    record_gsm_state,
)

__all__ = [
    "cardano_ledger_tip_slot",
    "init_gsm_state",
    "node_gsm_kernel_args",
]


def cardano_ledger_tip_slot(lst: Any) -> WithOrigin[int]:
    """``getTipSlot`` of the hard fork ledger state: ``pointSlot . getTip``.

    Haskell: ``getTipSlot = pointSlot . getTip`` (``Ouroboros/Consensus/Ledger/Basics.hs:69-70``)
    over ``GetTip (LedgerState (HardForkBlock xs))``
    (HardFork/Combinator/Ledger.hs:136-140), here
    :func:`~vibe.cardano.storage.ledger_db.ext_ledger.hard_fork_get_tip`.
    """
    from vibe.cardano.network.block import point_slot
    from vibe.cardano.storage.ledger_db.ext_ledger import hard_fork_get_tip

    return point_slot(hard_fork_get_tip(lst))


def node_gsm_kernel_args(
    chain_db: Any,
    gsm_has_fs: Any,
    ledger_config: Any,
    system_start: Any,
    *,
    anti_thundering_herd: random.Random,
    has_been_caught_up: HasBeenCaughtUp,
    clock: Any = None,
) -> GsmNodeKernelArgs:
    """The node's ``GsmNodeKernelArgs``, as ``runWith`` builds them once the ChainDB is open.

    * ``gsmDurationUntilTooOld``: ``realDurationUntilTooOld (configLedger cfg)
      (ledgerState <$> ChainDB.getCurrentLedger chainDB) llrnMaxCaughtUpAge
      systemTime`` (NODE:566-571), with ``llrnMaxCaughtUpAge`` 20 min
      (NODE:1142) and the hard fork ``hardForkSummary``
      (:func:`~vibe.cardano.consensus.hardfork.combinator.ledger.hard_fork_summary`).
      ``systemTime`` is the node's ``defaultSystemTime systemStart``
      (NODE:506-510), read synchronously over ``clock``
      (:func:`~vibe.cardano.node.gsm.clock_system_time_current`);
    * ``gsmMarkerFileView``: ``realMarkerFileView chainDB`` of
      ``cdbsHasFSGsmDB`` of the arguments the ChainDB was opened with
      (NODE:572-574): ``gsm_has_fs``, the volatile DB's ``gsm`` mount;
    * ``gsmMinCaughtUpDuration = maxCaughtUpAge``, the same 20 min (NODE:987);
    * ``gsmAntiThunderingHerd``: the first generator ``runWith`` splits off
      (NODE:661), and ``gsmHasBeenCaughtUp``: the ``HasBeenCaughtUp`` the
      ChainDB's snapshot runner waits on (NODE:514, :542).

    Haskell: ``runWith`` (NODE:565-574) and ``mkNodeKernelArgs`` (NODE:982-989).
    """
    from vibe.cardano.consensus.hardfork.combinator.ledger import hard_fork_summary

    duration = real_duration_until_too_old(
        hard_fork_summary,
        ledger_config,
        lambda: chain_db.get_current_ledger().ledger_state,
        DEFAULT_MAX_CAUGHT_UP_AGE,
        clock_system_time_current(system_start, clock),
    )
    return GsmNodeKernelArgs(
        gsm_anti_thundering_herd=anti_thundering_herd,
        gsm_duration_until_too_old=duration,
        gsm_marker_file_view=real_marker_file_view(chain_db, gsm_has_fs),
        gsm_min_caught_up_duration=DEFAULT_MAX_CAUGHT_UP_AGE,
        gsm_has_been_caught_up=has_been_caught_up,
    )


def init_gsm_state(
    gsm_args: GsmNodeKernelArgs,
    get_current_ledger_state: Callable[[], Any],
    get_tip_slot: Callable[[Any], WithOrigin[int]],
) -> stm.TVar:
    """The kernel's ``varGsmState``: the initial state, recorded, in a new ``TVar``.

    ``initializationGsmState`` over the ChainDB's current ledger (the
    selection after initial chain selection), its age limit and the marker
    file: no marker gives ``PreSyncing``, a young one ``CaughtUp``, and one
    too old is removed first, then ``PreSyncing`` (GSM:181-207). The state is
    then recorded in ``gsmHasBeenCaughtUp``, which releases the ChainDB's
    snapshot runner (``awaitHasBeenCaughtUp``, GSM:603-605), and becomes the
    ``TVar``'s value.

    Haskell: ``initInternalState`` (NK:488-496).
    """
    state = initialization_gsm_state(
        get_current_ledger_state,
        get_tip_slot,
        gsm_args.gsm_duration_until_too_old,
        gsm_args.gsm_marker_file_view,
    )
    hbc = gsm_args.gsm_has_been_caught_up
    stm.atomically(lambda tx: record_gsm_state(tx, hbc, state))
    return stm.TVar(state)
