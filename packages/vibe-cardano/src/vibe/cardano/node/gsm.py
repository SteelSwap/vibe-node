"""``HasBeenCaughtUp``: whether the Genesis State Machine has been in ``CaughtUp`` since start-up.

Haskell: ``Ouroboros.Consensus.Node.GSM`` (``GSM`` =
vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Node/GSM.hs,
ouroboros-consensus 88ae3dbc), the section "Whether the node has been caught up"
(GSM:575-605). Only this record is ported: the GSM itself
(``initializationGsmState``, ``enterCaughtUp``/``enterPreSyncing``, GSM:181-560)
is not, so the boot records the kernel's fixed initial state once, where the
NodeKernel's ``initInternalState`` runs ``initializationGsmState`` and
``recordGsmState`` (NodeKernel.hs:473-495): ``PreSyncing``, the state
``initializationGsmState`` gives without the caught-up marker file (GSM:190-198), which
is also the ``TooOld`` judgement ``node/kernel_fetch.py`` assumes. Nothing records a later
one (docs/specs/gaps/consensus.md, "The ChainDB never delays its snapshots: no
GSM records CaughtUp").

``runWith`` (Consensus/Node.hs:481) creates it before the ChainDB opens (line 514)
and hands it to ``delaySnapshotsOnceCaughtUp`` (Node.hs:896-907), whose
``cdbsDelaySnapshots`` blocks in :func:`await_has_been_caught_up` until the
first state is recorded.

Implementation module (no contract marker).
"""

from __future__ import annotations

import enum
from dataclasses import dataclass

from vibe.core import stm

__all__ = [
    "GsmState",
    "HasBeenCaughtUp",
    "await_has_been_caught_up",
    "has_been_caught_up",
    "new_has_been_caught_up",
    "record_gsm_state",
]


class GsmState(enum.Enum):
    """The GSM's states. Haskell: ``data GsmState`` (ouroboros-consensus
    ``Ouroboros/Consensus/Node/GsmState.hs:13-21``): ``PreSyncing``, ``Syncing``,
    ``CaughtUp``.
    """

    PRE_SYNCING = "PreSyncing"
    SYNCING = "Syncing"
    CAUGHT_UP = "CaughtUp"


@dataclass(frozen=True, slots=True)
class HasBeenCaughtUp:
    """``newtype HasBeenCaughtUp m = HasBeenCaughtUp (StrictTVar m (Maybe Bool))`` (GSM:588).

    ``var`` holds ``None`` (``Nothing``: no state recorded yet), then whether
    the GSM has been in ``CaughtUp`` at any point; once ``True`` it stays
    ``True`` (a node that loses its peers has still been caught up).
    """

    var: stm.TVar


def new_has_been_caught_up() -> HasBeenCaughtUp:
    """Haskell: ``newHasBeenCaughtUp = HasBeenCaughtUp <$> newTVarIO Nothing`` (GSM:590-591)."""
    return HasBeenCaughtUp(stm.TVar(None))


def record_gsm_state(tx: stm.Transaction, hbc: HasBeenCaughtUp, gsm_state: GsmState) -> None:
    """Record that the GSM is in ``gsm_state``, in ``tx``.

    Haskell: ``recordGsmState`` (GSM:593-597): ``modifyTVar var $ \\wasCaughtUp ->
    Just $! wasCaughtUp == Just True || gsmState == CaughtUp``.
    """
    was_caught_up = tx.read(hbc.var)
    tx.write(hbc.var, was_caught_up is True or gsm_state is GsmState.CAUGHT_UP)


def has_been_caught_up(tx: stm.Transaction, hbc: HasBeenCaughtUp) -> bool | None:
    """Whether the node has been caught up, ``None`` if not known yet. Haskell: ``hasBeenCaughtUp`` (GSM:599-601)."""
    value: bool | None = tx.read(hbc.var)
    return value


def await_has_been_caught_up(tx: stm.Transaction, hbc: HasBeenCaughtUp) -> bool:
    """Whether the node has been caught up, retrying until that is known.

    Haskell: ``awaitHasBeenCaughtUp var = hasBeenCaughtUp var >>= maybe retry pure`` (GSM:603-605).
    """
    value = has_been_caught_up(tx, hbc)
    if value is None:
        raise stm.RetryTransaction
    return value
