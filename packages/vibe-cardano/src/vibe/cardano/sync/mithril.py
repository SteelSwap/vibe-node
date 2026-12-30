"""Bootstrapping node state from a Mithril-restored Haskell database.

vibe-node opens a ``mithril-client cardano-db download`` directory **in
place**: the node's ``--database-path`` is that directory, laid out as a
Haskell node's database (``immutable/``, ``volatile/``, ``ledger/``,
``protocolMagicId``, ``clean``; ``ChainDB/Impl/Args.hs:214-244``), and the
ImmutableDB port (:mod:`vibe.cardano.storage.immutable_db`) reads its chunk,
primary and secondary files as they are. Nothing is copied or re-encoded.

What remains here is the state the legacy tools derive from such a database.
The node itself reads none of it since the M7.6.9d ChainDB cutover: it opens
the database through ``open_chain_db``, whose LedgerDB ``initialize`` restores
the ledger and header state (the Praos nonces included) from the newest
snapshot that loads.

* :func:`bootstrap_ext_ledger_state`: the snapshot's typed ``ExtLedgerState``
  (``readExtLedgerState``, 3.14a's decoder), read by the legacy tools and the
  ledger-view vectors (M7.3.14 / M7.8.18).

Deleted readers:

* The full-chain nonce fold (``bootstrap_praos_nonce``) that recomputed the
  Praos nonces over every ImmutableDB header (M7.3.14b): Haskell restores
  them with the ledger state (``LedgerDB.initialize``, ouroboros-consensus
  Storage/LedgerDB/API.hs:532-662).
* The positional ledger-snapshot reads (``bootstrap_protocol_params``,
  ``bootstrap_delegation_state``) and the ``mithril_anchor.json`` replay
  marker (M7.4.26, ledger-legacy-removal): nothing read them after the
  cutover.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

__all__ = [
    "bootstrap_ext_ledger_state",
]

logger = logging.getLogger(__name__)


def bootstrap_ext_ledger_state(snapshot_dir: Path) -> Any:
    """Read the ``ExtLedgerState`` of the Mithril snapshot's ledger snapshot.

    The snapshot to read is the one ``defaultListSnapshots`` lists first: the
    highest ``<slot>[_<suffix>]`` number among the names that parse (a numeric
    order, not the directory names' lexicographic one). Its ``state`` file is
    decoded by ``decode_ext_ledger_state`` (``readExtLedgerState``, plan module
    3.14a), so the node holds the snapshot's own ``NewEpochState``: ``nesPd``,
    the stake snapshots and the protocol parameters the ledger view reads
    (M7.3.11b). The ``tables`` file (the UTxO) is not read here. A snapshot
    that does not decode ends the search (``None``): Haskell's ``initialize``
    goes on to the next one (``tryNewestFirst``, LedgerDB/API.hs:559-637). The
    node does not use this reader: since M7.6.9d its LedgerDB ``initialize``
    tries the snapshots newest first, as Haskell does.

    Haskell: ``defaultListSnapshots`` (ouroboros-consensus
    Storage/LedgerDB/Snapshots.hs:317-323) and ``readExtLedgerState``
    (Snapshots.hs:400-414).

    Args:
        snapshot_dir: Root of the Mithril snapshot (contains ``ledger/``).

    Returns:
        The ``CardanoExtLedgerState``, or ``None`` when there is no ledger
        snapshot or it does not decode (logged): the node then holds no
        ledger view and forges nothing.
    """
    from vibe.cardano.consensus.ledger.snapshot import decode_ext_ledger_state
    from vibe.cardano.storage.ledger_db.snapshots import snapshot_from_path

    ledger_dir = snapshot_dir / "ledger"
    if not ledger_dir.is_dir():
        logger.warning("No ledger directory in the Mithril snapshot: no ledger view")
        return None
    names = sorted(p.name for p in ledger_dir.iterdir())
    parsed = [(ds, name) for name in names if (ds := snapshot_from_path(name)) is not None]
    parsed.sort(key=lambda pair: -pair[0].ds_number)
    for _ds, name in parsed:
        state_file = ledger_dir / name / "state"
        if not state_file.is_file():
            continue
        try:
            ext = decode_ext_ledger_state(state_file.read_bytes())
        except Exception as exc:
            logger.warning("Could not decode the ledger snapshot %s: %s", name, exc)
            return None
        logger.info("Ledger state read from the Mithril ledger snapshot %s", name)
        return ext
    logger.warning("No ledger snapshot with a state file in the Mithril snapshot")
    return None
