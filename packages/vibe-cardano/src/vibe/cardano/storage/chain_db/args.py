"""ChainDB arguments: the per-database arguments and the ChainDB's own, with Haskell's defaults.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Args``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Args.hs,
cited below as ``Args.hs``). Plan module 6.7, part a (m7.6.7a).

Haskell's arguments are higher-kinded (``Incomplete`` / ``Complete``): the
fields without a default are ``noDefault`` until ``completeChainDbArgs`` fills
them. Python has no such type, so the incomplete form is
:class:`IncompleteChainDbArgs`, which holds only what ``defaultArgs`` decides
(the ChainDB's own :class:`ChainDbSpecificArgs` and the overrides of the
three databases' defaulted fields), and :func:`complete_chain_db_args` builds
the complete :class:`ChainDbArgs` from it and the values Haskell passes in.

Deviations (docs/specs/gaps/storage.md, "the ChainDB arguments take their
codecs and LedgerDB configuration explicitly"): Haskell derives the
ImmutableDB and VolatileDB codecs from ``configCodec`` and the LedgerDB
configuration from ``configLedgerDb``; vibe's databases take codec objects
(``ImmutableDbCodec``, ``VolatileDbCodec``) and ``configLedgerDb`` waits for
the ``TopLevelConfig`` contract, so the caller passes all three. The Peras
databases' arguments are absent (11.2.4 runs no Peras).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from vibe.cardano.storage.chain_db.api import LOE_DISABLED, GetLoEFragment
from vibe.cardano.storage.chain_db.background import seconds_to_diff_time
from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs
from vibe.cardano.storage.immutable_db.types import ValidationPolicy
from vibe.cardano.storage.ledger_db.api import LedgerDbCfg
from vibe.cardano.storage.ledger_db.args import LedgerDbArgs
from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs
from vibe.cardano.storage.volatile_db.types import BlockValidationPolicy

__all__ = [
    "BLOCKS_TO_ADD_SIZE",
    "GC_DELAY",
    "GC_INTERVAL",
    "ChainDbArgs",
    "ChainDbSpecificArgs",
    "IncompleteChainDbArgs",
    "LOE_DISABLED",
    "RelativeMountPoint",
    "complete_chain_db_args",
    "default_args",
    "default_specific_args",
    "ensure_validate_all",
    "update_query_batch_size",
    "update_snapshot_policy_args",
    "update_tracer",
]

#: ``cdbsBlocksToAddSize = 10`` (Args.hs:129).
BLOCKS_TO_ADD_SIZE = 10
#: ``cdbsGcDelay = secondsToDiffTime 60`` (Args.hs:130), picoseconds.
GC_DELAY = seconds_to_diff_time(60)
#: ``cdbsGcInterval = secondsToDiffTime 10`` (Args.hs:131), picoseconds.
GC_INTERVAL = seconds_to_diff_time(10)


@dataclass(frozen=True, slots=True)
class RelativeMountPoint:
    """A directory relative to the database root.

    Haskell: ``System.FS.API.Types.RelativeMountPoint`` (fs-api); the ChainDB
    uses ``"immutable"``, ``"volatile"``, ``"ledger"`` and ``"gsm"``
    (Args.hs:206-238).
    """

    path: str


@dataclass(frozen=True, slots=True)
class ChainDbSpecificArgs:
    """The ChainDB's own arguments.

    ``gc_delay`` and ``gc_interval`` are picoseconds (``DiffTime``). The
    defaults bound the ImmutableDB/VolatileDB overlap: with ``gcDelay`` 60 s and
    ``gcInterval`` 10 s the queue holds at most 7 entries and the overlap is
    below the blocks that arrive in 70 s (Args.hs:105-125). ``registry``,
    ``has_fs_gsm_db``, ``top_level_config`` and ``snapshot_delay_rng`` have
    no default (``noDefault``): :func:`complete_chain_db_args` sets them.
    ``loe`` is ``cdbsLoE``, the ``GetLoEFragment`` action (Args.hs:91-93),
    ``pure LoEDisabled`` by default (Args.hs:136); Genesis mode's
    ``setLoEinChainDbArgs`` (module 19d) replaces it.

    Haskell: ``ChainDbSpecificArgs`` (Args.hs:76-97) and
    ``defaultSpecificArgs`` (:126-139).
    """

    blocks_to_add_size: int = BLOCKS_TO_ADD_SIZE
    gc_delay: int = GC_DELAY
    gc_interval: int = GC_INTERVAL
    registry: Any = None
    tracer: Callable[[object], None] = lambda _ev: None
    has_fs_gsm_db: Any = None
    top_level_config: Any = None
    loe: GetLoEFragment[Any] = lambda: LOE_DISABLED
    snapshot_delay_rng: Any = None
    delay_snapshots: Callable[[], bool] = lambda: True


def default_specific_args() -> ChainDbSpecificArgs:
    """Haskell: ``defaultSpecificArgs`` (Args.hs:126-139)."""
    return ChainDbSpecificArgs()


@dataclass(frozen=True, slots=True)
class IncompleteChainDbArgs:
    """``Incomplete ChainDbArgs``: the ChainDB's own arguments and overrides of the databases' defaults.

    ``imm_overrides``, ``vol_overrides`` and ``lgr_overrides`` replace
    defaulted fields of :class:`ImmutableDbArgs`, :class:`VolatileDbArgs` and
    :class:`LedgerDbArgs` (their Python field names), as record updates of
    ``cdbImmDbArgs`` and the others do in Haskell.

    Haskell: ``ChainDbArgs Incomplete m blk`` (Args.hs:62-74).
    """

    imm_overrides: Mapping[str, Any] = field(default_factory=dict)
    vol_overrides: Mapping[str, Any] = field(default_factory=dict)
    lgr_overrides: Mapping[str, Any] = field(default_factory=dict)
    specific: ChainDbSpecificArgs = field(default_factory=default_specific_args)


@dataclass(frozen=True, slots=True)
class ChainDbArgs:
    """``Complete ChainDbArgs``: the ImmutableDB's, VolatileDB's and LedgerDB's arguments and the ChainDB's own.

    Haskell: ``ChainDbArgs`` (Args.hs:62-74).
    """

    imm_db_args: ImmutableDbArgs[Any, Any]
    vol_db_args: VolatileDbArgs[Any, Any]
    lgr_db_args: LedgerDbArgs
    specific: ChainDbSpecificArgs


def default_args() -> IncompleteChainDbArgs:
    """The databases' own defaults and :func:`default_specific_args`.

    The LedgerDB's default backend is the in-memory V2 one
    (``SomeBackendArgs InMemory.InMemArgs``), which is the only one vibe has.

    Haskell: ``defaultArgs`` (Args.hs:146-160).
    """
    return IncompleteChainDbArgs()


def ensure_validate_all[A: (IncompleteChainDbArgs, ChainDbArgs)](args: A) -> A:
    """Validate every ImmutableDB chunk and every VolatileDB block on open (after an unclean shutdown).

    Haskell's is polymorphic in the ``Incomplete`` / ``Complete`` functor;
    so is this: ``updateChainDbDefaults`` applies it to the defaults
    (``srnChainDbValidateOverride``) and ``maybeValidateAll`` to the
    complete arguments (Node.hs:516-522).

    Haskell: ``ensureValidateAll`` (Args.hs:162-175).
    """
    if isinstance(args, ChainDbArgs):
        return dataclasses.replace(
            args,
            imm_db_args=dataclasses.replace(
                args.imm_db_args, validation_policy=ValidationPolicy.VALIDATE_ALL_CHUNKS
            ),
            vol_db_args=dataclasses.replace(
                args.vol_db_args, validation_policy=BlockValidationPolicy.VALIDATE_ALL
            ),
        )
    return dataclasses.replace(
        args,
        imm_overrides={
            **args.imm_overrides,
            "validation_policy": ValidationPolicy.VALIDATE_ALL_CHUNKS,
        },
        vol_overrides={
            **args.vol_overrides,
            "validation_policy": BlockValidationPolicy.VALIDATE_ALL,
        },
    )


def update_tracer[A: (IncompleteChainDbArgs, ChainDbArgs)](
    trcr: Callable[[object], None], args: A
) -> A:
    """Send every database's events to the ChainDB tracer, wrapped in their ``TraceEvent`` constructor.

    ``immTracer = TraceImmutableDBEvent >$< trcr``, the VolatileDB's and
    LedgerDB's alike, and ``cdbsTracer = trcr``. No Peras databases (11.2.4
    runs no Peras).

    Haskell: ``updateTracer`` (Args.hs:249-264).
    """
    from vibe.cardano.storage.chain_db.types import (
        TraceImmutableDBEvent,
        TraceLedgerDBEvent,
        TraceVolatileDBEvent,
    )

    def imm(ev: object) -> None:
        trcr(TraceImmutableDBEvent(ev))

    def vol(ev: object) -> None:
        trcr(TraceVolatileDBEvent(ev))

    def lgr(ev: object) -> None:
        trcr(TraceLedgerDBEvent(ev))

    specific = dataclasses.replace(args.specific, tracer=trcr)
    if isinstance(args, ChainDbArgs):
        return dataclasses.replace(
            args,
            imm_db_args=dataclasses.replace(args.imm_db_args, tracer=imm),
            vol_db_args=dataclasses.replace(args.vol_db_args, tracer=vol),
            lgr_db_args=dataclasses.replace(args.lgr_db_args, lgr_tracer=lgr),
            specific=specific,
        )
    return dataclasses.replace(
        args,
        imm_overrides={**args.imm_overrides, "tracer": imm},
        vol_overrides={**args.vol_overrides, "tracer": vol},
        lgr_overrides={**args.lgr_overrides, "lgr_tracer": lgr},
        specific=specific,
    )


def update_snapshot_policy_args[A: (IncompleteChainDbArgs, ChainDbArgs)](spa: Any, args: A) -> A:
    """``lgrSnapshotPolicyArgs = spa``. Haskell: ``updateSnapshotPolicyArgs`` (Args.hs:266-271)."""
    return _update_lgr(args, lgr_snapshot_policy_args=spa)


def update_query_batch_size[A: (IncompleteChainDbArgs, ChainDbArgs)](qbs: Any, args: A) -> A:
    """``lgrQueryBatchSize = qbs``. Haskell: ``updateQueryBatchSize`` (Args.hs:273-278)."""
    return _update_lgr(args, lgr_query_batch_size=qbs)


def _update_lgr[A: (IncompleteChainDbArgs, ChainDbArgs)](args: A, **fields: Any) -> A:
    if isinstance(args, ChainDbArgs):
        return dataclasses.replace(
            args, lgr_db_args=dataclasses.replace(args.lgr_db_args, **fields)
        )
    return dataclasses.replace(args, lgr_overrides={**args.lgr_overrides, **fields})


def complete_chain_db_args(
    *,
    registry: Any,
    top_level_config: Any,
    init_ledger: Callable[[], tuple[Any, Mapping[Any, Any]]],
    chunk_info: Any,
    check_integrity: Callable[[Any], bool],
    mk_imm_fs: Callable[[RelativeMountPoint], Any],
    mk_vol_fs: Callable[[RelativeMountPoint], Any],
    snapshot_delay_rng: Any,
    flavor_args: Any,
    def_args: IncompleteChainDbArgs,
    imm_codec: Any,
    vol_codec: Any,
    lgr_config: LedgerDbCfg,
) -> ChainDbArgs:
    """Fill the arguments ``defaultArgs`` leaves without a default.

    The ImmutableDB lives under ``"immutable"``, the VolatileDB under
    ``"volatile"``, the LedgerDB's snapshots under ``"ledger"`` and the GSM
    marker under ``"gsm"``, the last three on the volatile file system
    (Haskell's ``NodeDatabasePaths``). ``imm_codec``, ``vol_codec`` and
    ``lgr_config`` are vibe's explicit stand-ins for ``configCodec`` and
    ``configLedgerDb`` (module docstring).

    Haskell: ``completeChainDbArgs`` (Args.hs:177-247).
    """
    # ``defArgs { cdbImmDbArgs = (cdbImmDbArgs defArgs) { ... } }``: the
    # completed fields win over the overrides, which keep everything else.
    imm = ImmutableDbArgs(
        **{
            **def_args.imm_overrides,
            "has_fs": mk_imm_fs(RelativeMountPoint("immutable")),
            "chunk_info": chunk_info,
            "codec_config": imm_codec,
            "check_integrity": check_integrity,
        }
    )
    vol = VolatileDbArgs(
        **{
            **def_args.vol_overrides,
            "check_integrity": check_integrity,
            "codec": vol_codec,
            "has_fs": mk_vol_fs(RelativeMountPoint("volatile")),
        }
    )
    lgr = LedgerDbArgs(
        **{
            **def_args.lgr_overrides,
            "lgr_config": lgr_config,
            "lgr_genesis": init_ledger,
            "lgr_backend_args": flavor_args,
            "lgr_has_fs": mk_vol_fs(RelativeMountPoint("ledger")),
        }
    )
    specific = dataclasses.replace(
        def_args.specific,
        registry=registry,
        top_level_config=top_level_config,
        has_fs_gsm_db=mk_vol_fs(RelativeMountPoint("gsm")),
        snapshot_delay_rng=snapshot_delay_rng,
    )
    return ChainDbArgs(imm_db_args=imm, vol_db_args=vol, lgr_db_args=lgr, specific=specific)
