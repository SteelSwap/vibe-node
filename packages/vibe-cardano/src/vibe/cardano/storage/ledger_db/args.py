"""LedgerDB arguments: query batch size, the volatile suffix, ``LedgerDbArgs``.

Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Args``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Args.hs,
pin ``release-ouroboros-consensus-5.5.0.0``; line numbers below refer to that file).

Only the V2 backend exists in this pin (``LedgerDbBackendArgsV2``,
``Args.hs:81-82``), so ``lgr_backend_args`` is the V2 backend's argument
object directly (:class:`vibe.cardano.storage.ledger_db.v2.backend.BackendArgs`).
``lgr_snapshot_policy_args`` is a
:class:`~vibe.cardano.storage.ledger_db.snapshot_policy.SnapshotPolicyArgs`
(module 6.4d), ``defaultSnapshotPolicyArgs`` unless given, as in
``defaultArgs`` (Args.hs:64-80).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from vibe.cardano.storage.ledger_db.api import LedgerDbCfg
from vibe.cardano.storage.ledger_db.snapshot_policy import (
    DEFAULT_SNAPSHOT_POLICY_ARGS,
    SnapshotPolicyArgs,
)

__all__ = [
    "DefaultQueryBatchSize",
    "GetVolatileSuffix",
    "LedgerDbArgs",
    "QueryBatchSize",
    "RequestedQueryBatchSize",
    "default_query_batch_size",
    "praos_get_volatile_suffix",
    "query_batch_size_from_config",
]


@dataclass(frozen=True, slots=True)
class DefaultQueryBatchSize:
    """The default batch size of a forker range read (100 000 entries).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Args.DefaultQueryBatchSize`` (Args.hs:100-107).
    """


@dataclass(frozen=True, slots=True)
class RequestedQueryBatchSize:
    """A configured batch size, a ``Word64``.

    Haskell documents ``INVARIANT: Should be at least 1`` but does not
    enforce it: cardano-node passes the ``QueryBatchSize`` setting straight
    through (vendor/cardano-node/cardano-node/src/Cardano/Node/Configuration/POM.hs:542,
    CardanoConfigAdapter.hs:215), so ``0`` is accepted and every range read
    then answers empty. Only a negative value, which a ``Word64`` cannot
    hold, is refused.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Args.RequestedQueryBatchSize`` (Args.hs:100-107).
    """

    value: int

    def __post_init__(self) -> None:
        if not 0 <= self.value < 2**64:
            raise ValueError("QueryBatchSize must be a Word64")


type QueryBatchSize = DefaultQueryBatchSize | RequestedQueryBatchSize
"""The maximum number of entries per forker range read. Haskell: ``QueryBatchSize`` (Args.hs:100-107)."""


def query_batch_size_from_config(raw: Any) -> QueryBatchSize:
    """The ``QueryBatchSize`` of the node configuration's ``LedgerDB`` section.

    The configuration parsers (:mod:`vibe.cardano.node.pom`,
    :mod:`vibe.cardano.node.cardano_config`) give ``"DefaultQueryBatchSize"``
    when the key is absent and the key's integer otherwise. Anything else raises.

    Haskell: ``parseLedgerDbConfig``,
    ``(fmap RequestedQueryBatchSize <$> o .:? "QueryBatchSize") .!= DefaultQueryBatchSize``
    (vendor/cardano-node/cardano-node/src/Cardano/Node/Configuration/POM.hs:491-542,
    the parse at line 542).
    """
    if raw == "DefaultQueryBatchSize":
        return DefaultQueryBatchSize()
    if isinstance(raw, int) and not isinstance(raw, bool):
        return RequestedQueryBatchSize(raw)
    raise ValueError(f"query batch size {raw!r}")


def default_query_batch_size(qbs: QueryBatchSize) -> int:
    """The batch size a ``QueryBatchSize`` stands for.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Args.defaultQueryBatchSize`` (Args.hs:109-115).
    """
    if isinstance(qbs, RequestedQueryBatchSize):
        return qbs.value
    return 100_000


class _AnchoredSeqLike(Protocol):
    def anchor_newest(self, n: int) -> Any: ...


@dataclass(frozen=True, slots=True)
class GetVolatileSuffix:
    """How to cut the volatile suffix (and its anchor) out of the LedgerDB's states.

    ``get_volatile_suffix()`` is Haskell's ``STM`` action: it returns the
    cutting function, which is applied to a
    :class:`~vibe.cardano.storage.ledger_db.v2.ledger_seq.LedgerSeq`.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Args.GetVolatileSuffix`` (Args.hs:123-133).
    """

    get_volatile_suffix: Callable[[], Callable[[Any], Any]]


def praos_get_volatile_suffix(k: int) -> GetVolatileSuffix:
    """The Praos rule: the newest ``k`` states, anchored at the state just before them.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Args.praosGetVolatileSuffix`` (Args.hs:135-140).
    """
    if k < 1:
        raise ValueError("the security parameter is non-zero")

    def cut(seq: _AnchoredSeqLike) -> Any:
        return seq.anchor_newest(k)

    return GetVolatileSuffix(lambda: cut)


@dataclass(frozen=True, slots=True)
class LedgerDbArgs:
    """Arguments of a V2 LedgerDB.

    ``lgr_genesis`` returns the genesis ledger state (without tables) and its
    tables (Haskell's ``l blk ValuesMK`` as a pair). ``lgr_tracer`` receives
    the forker and table-handle trace events. ``lgr_has_fs`` is the LedgerDB's
    file system (its root is the snapshot directory, ``<db>/ledger/``).
    ``lgr_snapshot_codec`` is the
    :class:`~vibe.cardano.storage.ledger_db.snapshots.SnapshotCodec` of the
    ledger, the stand-in for ``configCodec . getExtLedgerCfg . ledgerDbCfg .
    lgrConfig`` (Haskell reads it from the config; ``None`` opens no
    snapshot). ``lgr_snapshot_policy_args`` is the snapshot policy's arguments;
    ``mkLedgerDb`` turns them into the ``SnapshotPolicy`` with
    ``defaultSnapshotPolicy k`` (V2.hs:115-116). Its default is
    ``defaultSnapshotPolicyArgs``, Haskell's ``defaultArgs`` value (Args.hs:68-70).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Args.LedgerDbArgs`` (Args.hs:47-61).
    """

    lgr_config: LedgerDbCfg
    lgr_genesis: Callable[[], tuple[Any, Mapping[Any, Any]]]
    lgr_backend_args: Any
    lgr_tracer: Callable[[Any], None] = lambda _ev: None
    lgr_query_batch_size: QueryBatchSize = DefaultQueryBatchSize()
    lgr_snapshot_policy_args: SnapshotPolicyArgs = DEFAULT_SNAPSHOT_POLICY_ARGS
    lgr_has_fs: Any = None
    lgr_snapshot_codec: Any = None
