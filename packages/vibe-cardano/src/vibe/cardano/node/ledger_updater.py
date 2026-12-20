"""Unified per-received-block ledger update path (VNODE-416, Phase 2A).

Pulled out of ``peer_manager._shared_block_processor`` so that BOTH the
producer (inline) path and the non-producer (shared queue) path apply
identical ledger / stake / delegation bookkeeping. Phase 2A is
**code motion plus three explicitly-documented behavioural deltas**
(see "Intentional Deltas" below); it is NOT byte-for-byte equivalence
with the pre-refactor shared processor and we have stopped claiming
that. Phase 2B will:

* replace the mid-epoch UTxO-sum recompute with Haskell-matching SNAP
  rotation (ssMark -> ssSet -> ssGo) at the actual epoch boundary;
* track UTxO deltas on rollback so ``_cred_stakes`` is rewound when
  ChainDB rolls back across a fork;
* atomic ``apply_block`` (rollback on mid-batch failure);
* full body decode + UTxO mutation on the producer's inline path; and
* self-forged blocks: marshal a helper call onto the asyncio loop from
  the forge thread (currently OUT of scope -- see Threading Model).

All gaps are documented under "Known Limitations" below and tracked in
``docs/specs/gap-analysis.md``.

Call-site Contract
------------------
The helper is invoked **once per RECEIVED block**, NOT once per
*adopted* block. The caller invokes it AFTER
``chain_db.add_block_async`` (Delta-D in "Intentional Deltas" below)
so the helper receives the ``rollback_depth`` signal from
``ChainSelectionResult`` and can clamp the epoch cursor accordingly.
This is a deliberate ordering REVERSAL versus the pre-refactor shared
processor, which ran UTxO/cert/recompute BEFORE ``add_block_async``.
The reversal is justified because:

  * post-``add_block_async`` ordering exposes ``rollback_depth`` to
    the helper -- the cursor clamp at ``apply_adopted_block`` lines
    300-314 is impossible without it;
  * the old "ledger advances before chain-selection commits"
    ordering was itself a latent rollback hazard, not an invariant
    worth preserving.

The "applies state to blocks that are never adopted" hazard is a
pre-existing latent bug acknowledged in Known Limitation 4; gating
the helper on ``result.adopted`` plus rollback-aware ``_cred_stakes``
journalling lives in Phase 2B.

Threading Model
---------------
The helper is synchronous and **must be called from the asyncio main
loop thread** -- the same thread that owns ``LedgerDB``,
``node_kernel._cred_stakes``, ``node_kernel._delegation_state``, and
``node_kernel._stake_distribution``.

The helper runtime-checks this invariant by capturing the calling
thread on first invocation and asserting it on every subsequent call
(see ``_WRITER_THREAD`` below). The check is unconditional -- not
behind a debug flag. Violations crash loudly; silent corruption is
worse than a stack trace.

Threads in play:

1. **asyncio main loop** (writer). The sole legitimate caller.
2. **vibe-chainsel runner** (daemon). Mutates ``LedgerDB._index``,
   ``_diffs`` via chain-selection ``_process_block``. Does NOT call
   this helper and does NOT touch ``_cred_stakes`` /
   ``_delegation_state``.
3. **vibe-forge** (forge loop). Reads ``stake_tvar.value`` (snapshot)
   and forges. **MUST NOT call this helper directly.** Self-forged
   blocks are intentionally OUT of scope for Phase 2A; the
   forge_loop currently bypasses all post-adoption bookkeeping for
   its own blocks. Phase 2B will marshal the helper call onto the
   main loop via ``loop.call_soon_threadsafe`` (see
   ``rollback_strategy`` and ``wiring_inline`` for the deferred
   design).

The original Phase 2A draft proposed a third call site at
``forge_loop.py:398``. That proposal is **dropped** -- it violates
the helper's own single-writer invariant. See the lengthy discussion
in ``threading_model`` for the rationale.

Why no lock today: ``NodeKernel._lock`` exists (kernel.py:65) but is
never acquired by any current writer. Phase 2A preserves that --
single-writer (main loop) is sufficient. Phase 2B must acquire the
lock the moment a second writer is introduced (forge thread, chain-sel
thread, or anywhere off-loop). A ``TODO(VNODE-XXX-phase-2b-lock)``
marker is placed at every site that becomes lock-sensitive.

TVar publish: ``update_stake_distribution`` calls
``stake_tvar._write(dict(self._stake_distribution))`` after rebinding
``self._stake_distribution`` to a brand-new dict. The forge thread
reads ``stake_tvar.value``, which on CPython is a single-attribute
read of ``TVar._value`` -- atomic under the GIL because no transaction
is involved. We do NOT claim STM semantics here; the safety comes from
(a) wholesale dict-replacement (no in-place mutation that could tear
a concurrent iteration), and (b) the GIL guaranteeing single-attribute
read atomicity. If either assumption is ever broken, the forge thread
may observe a partially-published distribution.

Intentional Deltas (deliberate divergences from pre-refactor code)
------------------------------------------------------------------
These are documented because Phase 2A is no longer claiming "pure
code motion":

* **Delta-A: epoch recompute now fires on the inline (producer) path
  too.** Previously, ``_process_block_inline`` at peer_manager.py
  :977-981 set ``_last_inline_epoch`` without invoking
  ``update_stake_distribution``. This was the root cause of VNODE-416
  -- the producer's ``stake_distribution`` froze at bootstrap. Phase
  2A fixes it; the fix is the whole point of the refactor.

* **Delta-B: epoch recompute is gated on near-tip on BOTH paths.**
  The pre-refactor shared processor fired the recompute on every
  epoch boundary regardless of sync state. During bulk sync that's
  ~tens of epoch boundaries per minute, each running three full
  dict passes over hundreds of thousands of delegations on the
  asyncio loop. We add a near-tip gate (``block_number >= peer_tip
  - 1000``) -- the same gate that already exists for inline cert
  tracking. The recompute output during bulk sync is useless anyway
  (the next bulk block overwrites it). This is a perf fix bundled
  into Phase 2A; the test suite asserts the gate.

* **Delta-C: cert tracking remains gated on near-tip on the inline
  path** (no change from today), but is unconditional on the shared
  processor path (no change from today). The helper accepts a
  ``track_certs: bool`` parameter; the inline caller computes
  ``near_tip`` and passes it through. This preserves the existing
  bulk-sync performance characteristics.

Non-deltas (preserved bugs / quirks -- see Known Limitations):

* Pre-adoption mutation. The helper runs BEFORE ``add_block_async``;
  blocks rejected by chain selection still mutated state. Preserved.
* ``_cred_stakes`` not rewound on rollback. Preserved.
* Mid-epoch UTxO-sum recompute (wrong vs. Haskell's SNAP). Preserved
  but gated to near-tip only (Delta-B).
* Bootstrap-snapshot UTxO drift on consumed inputs whose row is
  absent from LedgerDB. Preserved.
* ``apply_block`` non-atomicity on mid-batch failure. Preserved.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

logger = logging.getLogger(__name__)


# Runtime single-writer assertion. Captured on first call; checked
# on every subsequent call. Unconditional (not behind a debug flag) --
# silent corruption is worse than a crash. See "Threading Model"
# above. Phase 2B is permitted to relax this to a per-thread lock
# acquisition; until then, any off-loop call is a bug.
_WRITER_THREAD: threading.Thread | None = None


# Rollback warning is emitted at most once per (epoch, rollback_depth)
# pair to avoid log flooding when a deep rollback fires N times.
_ROLLBACK_WARN_SEEN: set[tuple[int, int]] = set()


# One-time INFO log on first invocation per path so operators can
# verify both paths fire. Keyed on a human-readable label passed by
# the caller (e.g. "inline", "shared").
_PATH_STARTUP_LOGGED: set[str] = set()


# One-time INFO log of the known Phase 2A gaps so operators see the
# list without reading source. Emitted on the very first call.
_GAPS_STARTUP_LOGGED: bool = False


_PHASE_2A_GAPS_BANNER = (
    "ledger_updater: Phase 2B active. Phase 2B closed: rollback rewinds "
    "_cred_stakes / _delegation_state / _snapshots via the bounded "
    "journal; self-forged blocks marshal to the asyncio main loop with "
    "a threading.Event barrier; SnapShots(mark/set/go) rotation is wired "
    "to the epoch boundary. Remaining gaps: LedgerDB.apply_block is "
    "still non-atomic (Arrow concat-per-block semantics); RUPD reward "
    "aggregation, MIR, pointer-stake credentials, POOLREAP deposit "
    "refunds remain deferred. See docs/specs/gaps/vnode-416-phase-2b.md."
)


class EpochCursor:
    """Mutable holder for the last-seen-epoch counter.

    Path-aware by construction. Use ``InlineEpochCursor`` and
    ``SharedEpochCursor`` (subclasses below) at the call sites; the
    distinct types prevent the two cursors from being accidentally
    collapsed in a future refactor (see rationale).

    .. warning::
       NOT thread-safe. The cursor must be owned by exactly one
       thread (the asyncio main loop in Phase 2A). Sharing a cursor
       across threads invites a torn RMW on the ``epoch >
       cursor.value`` check and a concurrent
       ``update_stake_distribution`` fire. Phase 2B work that adds
       off-loop callers MUST allocate a separate cursor per writer
       AND coordinate the recompute fire via a lock.

    .. note::
       On rollback across an epoch boundary, the cursor is **clamped
       backward** to ``new_block_slot // epoch_length``. This is the
       only way to ensure the epoch recompute re-fires when the new
       chain re-crosses the boundary forward. See
       ``apply_adopted_block`` for the clamp logic.
    """

    __slots__ = ("value",)

    def __init__(self, value: int | None = None) -> None:
        self.value = value


class InlineEpochCursor(EpochCursor):
    """Cursor for the producer's ``_process_block_inline`` path."""

    __slots__ = ()


class SharedEpochCursor(EpochCursor):
    """Cursor for the non-producer's ``_shared_block_processor`` path."""

    __slots__ = ()


def _check_single_writer() -> None:
    """Assert that the calling thread is the single legitimate writer.

    Captures the first caller's thread; every subsequent call must
    come from the same thread. Violations raise ``AssertionError``.
    """
    global _WRITER_THREAD
    current = threading.current_thread()
    if _WRITER_THREAD is None:
        _WRITER_THREAD = current
        return
    assert current is _WRITER_THREAD, (
        f"ledger_updater.apply_adopted_block called from thread "
        f"{current.name!r} but the single-writer thread is "
        f"{_WRITER_THREAD.name!r}. See Threading Model in "
        f"ledger_updater module docstring."
    )


def _reset_writer_thread_for_tests() -> None:
    """Test hook -- forgets the captured writer thread.

    Module-global ``_WRITER_THREAD`` is set on first call and never
    cleared; pytest workers / threadpool executors / asyncio loops
    pinned to non-default threads would otherwise trip the single-
    writer assert across consecutive tests. Production code must
    NEVER call this -- it disables the only line of defense against
    silent multi-writer corruption.
    """
    global _WRITER_THREAD, _ROLLBACK_WARN_SEEN, _PATH_STARTUP_LOGGED
    global _GAPS_STARTUP_LOGGED
    _WRITER_THREAD = None
    _ROLLBACK_WARN_SEEN = set()
    _PATH_STARTUP_LOGGED = set()
    _GAPS_STARTUP_LOGGED = False


def _update_opcert_counters(
    node_kernel: Any,
    block_body: list[Any],
    slot: int,
) -> None:
    """Update ``node_kernel._opcert_counters`` from the block header opcert.

    The block header carries the issuing pool's operational certificate.
    The certificate sequence number (``c0``) is monotonically
    non-decreasing across rotations -- we record the maximum seen value
    so SnapShots ring publication via :func:`build_pool_info_map` exposes
    the correct counter to the forge loop.

    Layout:

    ``block_body`` is ``[header_array, tx_array, ...]`` from the era-tag
    wrapper.  ``header_array`` is ``[header_body, body_signature]``.
    ``header_body`` is a fixed-width array; the opcert sits at index 8 in
    Babbage+ (nested as ``[hot_vkey, seq_num, kes_period, sigma]``).
    Shelley-Mary uses 14 fields with the opcert inlined at indices 8-11;
    we read the same sequence number from index 9 in that case.

    Pool ID derivation: the pool ID is ``Blake2b-224(issuer_vkey)``
    (Haskell ``KeyHash 'StakePool``).  ``issuer_vkey`` is at index 3 of
    ``header_body``.

    Failure modes (all swallowed by the caller):
        * ``block_body`` is not the expected list-of-lists shape;
        * ``issuer_vkey`` is not 32 bytes;
        * the opcert slot is missing or has unexpected shape.
    """
    if not isinstance(block_body, list) or len(block_body) < 1:
        return
    header_array = block_body[0]
    if hasattr(header_array, "value"):
        header_array = header_array.value
    if not isinstance(header_array, (list, tuple)) or not header_array:
        return
    header_body = header_array[0]
    if hasattr(header_body, "value"):
        header_body = header_body.value
    if not isinstance(header_body, (list, tuple)) or len(header_body) < 9:
        return

    issuer_vkey = header_body[3]
    if hasattr(issuer_vkey, "value"):
        issuer_vkey = issuer_vkey.value
    if not isinstance(issuer_vkey, (bytes, bytearray)) or len(issuer_vkey) != 32:
        return

    # Babbage/Conway: nested opcert at index 8. Shelley-Mary: inline,
    # sequence_number is the second of four inline opcert fields starting
    # at index 8 -- so it's still header_body[9] in that layout.
    opcert_slot = header_body[8]
    if isinstance(opcert_slot, (list, tuple)) and len(opcert_slot) >= 2:
        # Nested form: [hot_vkey, seq_num, kes_period, sigma]
        seq_num = opcert_slot[1]
    elif len(header_body) >= 10:
        # Inline form: [..., hot_vkey, seq_num, kes_period, sigma, ...]
        seq_num = header_body[9]
    else:
        return

    if not isinstance(seq_num, int):
        return

    import hashlib

    pool_id = hashlib.blake2b(bytes(issuer_vkey), digest_size=28).digest()
    counters = node_kernel._opcert_counters
    prev = counters.get(pool_id, -1)
    if seq_num > prev:
        counters[pool_id] = seq_num
        logger.debug(
            "opcert_counter pool=%s slot=%d c0=%d (prev=%d)",
            pool_id.hex()[:16],
            slot,
            seq_num,
            prev,
        )


def _log_path_startup(path_label: str) -> None:
    """Emit a one-time INFO log per path label."""
    global _GAPS_STARTUP_LOGGED
    if not _GAPS_STARTUP_LOGGED:
        logger.info(_PHASE_2A_GAPS_BANNER)
        _GAPS_STARTUP_LOGGED = True
    if path_label not in _PATH_STARTUP_LOGGED:
        logger.info(
            "ledger_updater: applying via %s path",
            path_label,
        )
        _PATH_STARTUP_LOGGED.add(path_label)


async def apply_adopted_block(
    node_kernel: Any,
    ledger_db: Any,
    block_body: list[Any] | None,
    slot: int,
    epoch_cursor: EpochCursor,
    epoch_length: int,
    *,
    body: Any | None = None,
    track_certs: bool = True,
    near_tip: bool = True,
    rollback_depth: int = 0,
    path_label: str = "shared",
    require_block_on_chain_hash: bytes | None = None,
) -> None:
    """Apply per-received-block ledger / stake / delegation bookkeeping.

    Phase 2B: this helper is now **async** because it ``await``s the
    SnapShots rotation (which off-loads the heavy
    ``take_mark_snapshot`` to an executor) on epoch-boundary blocks.

    .. important::
       MUST be called from the asyncio main loop thread (the same
       thread that owns ``LedgerDB``). The first call captures the
       calling thread; every subsequent call asserts on it. Violations
       raise ``AssertionError``. Self-forged blocks reach this helper
       via ``loop.call_soon_threadsafe(...)`` from the forge thread
       (see forge_loop.py).

    .. important::
       ``require_block_on_chain_hash`` is set by the self-forged-apply
       callback. If supplied AND the block is no longer in
       ``chain_db.fragment_tvar`` (because a rollback intervened
       between forging and the deferred apply), the helper logs WARN
       and returns without mutating state -- the rollback path
       already issued its own unwind.

    Idempotency: NOT idempotent. Caller must ensure exactly-once
    invocation per received block. Calling twice double-counts UTxO
    deltas in ``_cred_stakes``.

    See module docstring for the full failure model and known
    limitations.
    """
    # --- Pre-conditions / runtime guards ---------------------------------
    assert epoch_length > 0, f"epoch_length must be positive, got {epoch_length}"
    _check_single_writer()
    _log_path_startup(path_label)

    epoch = slot // epoch_length

    # Pre-initialise the per-block deltas so the journal-append guard
    # downstream can reference them unconditionally. Without this,
    # bulk-sync paths (body=None) hit UnboundLocalError when the guard
    # at the journal-append site evaluates these names (see VNODE-416
    # review). These stay empty for the body=None path.
    consumed_deltas: list = []
    created_deltas: list = []
    cert_delta = None

    # --- Self-forged-block sanity check ---------------------------------
    # The deferred-apply callback (forge_loop -> call_soon_threadsafe)
    # may fire after a rollback removed the forged block from the
    # selected chain. If so, drop the apply and let the rollback path
    # handle bookkeeping.
    if require_block_on_chain_hash is not None and node_kernel is not None:
        chain_db = getattr(node_kernel, "_chain_db", None)
        on_chain = False
        if chain_db is not None:
            fragment_tvar = getattr(chain_db, "fragment_tvar", None)
            if fragment_tvar is not None:
                fragment, _idx = fragment_tvar.value
                on_chain = any(
                    entry.block_hash == require_block_on_chain_hash for entry in (fragment or [])
                )
        if not on_chain:
            logger.warning(
                "Self-forged block %s at slot %d no longer on chain "
                "(rolled back before deferred apply) -- skipping.",
                require_block_on_chain_hash.hex()[:16],
                slot,
            )
            return

    # --- Rollback handling (Phase 2B: unwind journal first) -------------
    if rollback_depth > 0:
        warn_key = (epoch, rollback_depth)
        if warn_key not in _ROLLBACK_WARN_SEEN:
            _ROLLBACK_WARN_SEEN.add(warn_key)
            logger.warning(
                "Rollback detected at slot %d epoch %d (depth=%d). "
                "Phase 2B: unwinding _cred_stakes / _delegation_state "
                "/ _snapshots via journal BEFORE forward apply.",
                slot,
                epoch,
                rollback_depth,
            )
        if node_kernel is not None and hasattr(node_kernel, "unwind_journal"):
            try:
                await node_kernel.unwind_journal(rollback_depth)
            except Exception as exc:
                logger.error(
                    "unwind_journal(%d) failed at slot %d: %s",
                    rollback_depth,
                    slot,
                    exc,
                )
        # Clamp cursor backward so the recompute re-fires on a
        # subsequent forward re-cross of the boundary.
        if epoch_cursor.value is not None and epoch_cursor.value > epoch:
            epoch_cursor.value = epoch

    # --- Phase 2B: opcert_counters writer --------------------------------
    # Update node_kernel._opcert_counters from the block header's
    # operational certificate.  Runs on the live near-tip path only; bulk
    # sync does not need to track counters (forge gated by interlock).
    # Errors are logged at debug and never raised -- a malformed header
    # shape must not poison the rest of the apply path.
    if (
        block_body is not None
        and node_kernel is not None
        and near_tip
        and getattr(node_kernel, "_replay_complete", False)
    ):
        try:
            _update_opcert_counters(node_kernel, block_body, slot)
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug(
                "opcert_counters update failed at slot %d: %s",
                slot,
                exc,
            )

    # --- UTxO apply + _cred_stakes mirror --------------------------------
    # Pre-refactor guard required only (body, ledger_db). The cred_stakes
    # mirror requires node_kernel and is checked separately at lines
    # ~426-430 below -- callers without a kernel still get the UTxO
    # apply but skip the mirror.
    apply_block_failed = False
    if body is not None and ledger_db is not None:
        from vibe.cardano.ledger.stake_credential import (
            apply_utxo_deltas,
            extract_stake_credential,
        )

        consumed: list[bytes] = []
        created: list[tuple[bytes, dict]] = []
        # Per-block (stake_credential, value) deltas used to
        # incrementally maintain node_kernel._cred_stakes for the
        # epoch-boundary stake recompute (VNODE-416 Stage 2).
        consumed_deltas: list[tuple[bytes | None, int]] = []
        created_deltas: list[tuple[bytes | None, int]] = []
        for tx in body.transactions:
            if not tx.valid:
                continue
            tb = tx.body
            inputs = getattr(tb, "inputs", None)
            if inputs:
                for inp in inputs:
                    tx_id = getattr(inp, "transaction_id", None)
                    tx_idx = getattr(inp, "index", None)
                    if tx_id is not None and tx_idx is not None:
                        payload = getattr(tx_id, "payload", tx_id)
                        if isinstance(payload, bytes) and len(payload) == 32:
                            key = payload + tx_idx.to_bytes(2, "big")
                            consumed.append(key)
                            # Capture (cred, value) from the
                            # existing UTxO row BEFORE apply_block
                            # deletes it. Missing rows correspond
                            # to pre-bootstrap snapshot UTxOs the
                            # LedgerDB never received (Mithril
                            # UTxO Phase-2 import currently does
                            # not persist) -- those consumes are
                            # silently dropped from cred_stakes
                            # bookkeeping.
                            prev = ledger_db.get_utxo(key)
                            if prev is not None:
                                consumed_deltas.append(
                                    (
                                        extract_stake_credential(
                                            prev.get("address"),
                                        ),
                                        int(prev.get("value", 0)),
                                    )
                                )
            outputs = getattr(tb, "outputs", None)
            if outputs:
                for idx, out in enumerate(outputs):
                    key = tx.tx_hash + idx.to_bytes(2, "big")
                    # Keep the pycardano Address object for
                    # structured cred extraction; the str() form
                    # is what LedgerDB stores.
                    out_addr_obj = getattr(out, "address", None)
                    addr = str(out_addr_obj) if out_addr_obj is not None else ""
                    amount = getattr(out, "amount", 0)
                    if isinstance(amount, int):
                        value = amount
                    else:
                        value = getattr(amount, "coin", 0) or 0
                    datum_hash = getattr(out, "datum_hash", b"") or b""
                    if hasattr(datum_hash, "payload"):
                        datum_hash = datum_hash.payload
                    created.append(
                        (
                            key,
                            {
                                "tx_hash": tx.tx_hash,
                                "tx_index": idx,
                                "address": addr,
                                "value": int(value),
                                "datum_hash": (
                                    datum_hash if isinstance(datum_hash, bytes) else b""
                                ),
                            },
                        )
                    )
                    created_deltas.append(
                        (
                            extract_stake_credential(out_addr_obj),
                            int(value),
                        )
                    )
        if consumed or created:
            try:
                ledger_db.apply_block(
                    consumed,
                    created,
                    block_slot=slot,
                )
            except Exception as exc:
                apply_block_failed = True
                logger.warning(
                    "Ledger apply error at slot %d: %s",
                    slot,
                    exc,
                )
            else:
                # Mirror the UTxO movement into the per-credential
                # stake balance map.
                cred_stakes = getattr(node_kernel, "_cred_stakes", None)
                if cred_stakes is not None:
                    apply_utxo_deltas(
                        cred_stakes,
                        consumed_deltas,
                        created_deltas,
                    )

    # --- Cert tracking (with delta capture for journal) -----------------
    # Phase 2B: capture before/after delegation state so we can journal
    # the cert delta for rollback. Lightweight scan of raw tx body maps
    # for key 4 (certs); no full body decode needed.
    cert_delta = None
    if track_certs and node_kernel is not None and block_body is not None:
        try:
            from copy import deepcopy

            from vibe.cardano.ledger.delegation import (
                apply_certs_from_block_body,
                diff_states,
            )

            state_before = deepcopy(node_kernel._delegation_state)
            node_kernel._delegation_state = apply_certs_from_block_body(
                node_kernel._delegation_state,
                block_body,
                epoch,
            )
            cert_delta = diff_states(
                state_before,
                node_kernel._delegation_state,
            )
        except Exception as exc:
            logger.debug(
                "Delegation cert error at slot %d: %s",
                slot,
                exc,
            )
            cert_delta = None

    # --- Phase 2B: append journal entry after UTxO + cert apply ---------
    # The journal protects ONLY _cred_stakes / _delegation_state /
    # _snapshots, NOT the Arrow table (see Known Limitations). It is
    # populated ONLY on the live path (post-replay) and ONLY when
    # apply_block did not fail (which would leave LedgerDB in an
    # undefined state).
    if (
        not apply_block_failed
        and node_kernel is not None
        and getattr(node_kernel, "_replay_complete", False)
        and (consumed_deltas or created_deltas or cert_delta is not None)
    ):
        try:
            from vibe.cardano.node.kernel import StakeJournalEntry

            # Block hash for the journal entry: we don't always have it
            # in this scope, but slot+epoch uniquely identify the entry
            # in the live near-tip path. Caller may pass it via
            # require_block_on_chain_hash; fall back to b"".
            block_hash_for_journal = require_block_on_chain_hash or b""
            entry = StakeJournalEntry(
                slot=slot,
                block_hash=block_hash_for_journal,
                epoch=epoch,
                consumed_deltas=list(consumed_deltas),
                created_deltas=list(created_deltas),
                cert_delta=cert_delta,
            )
            with node_kernel._journal_lock:
                node_kernel._stake_journal.append(entry)
        except Exception as exc:
            logger.debug(
                "Journal append error at slot %d: %s",
                slot,
                exc,
            )

    # --- Epoch-boundary stake recompute ----------------------------------
    # Fail-stop if apply_block raised: LedgerDB is in undefined state,
    # so the recompute would read inconsistent UTxO data. This tightens
    # the pre-refactor behaviour which unconditionally proceeded.
    if apply_block_failed:
        return

    if epoch_cursor.value is None:
        epoch_cursor.value = epoch
    if epoch > epoch_cursor.value:
        # Always advance the cursor first so the rotation is not
        # repeated if multiple blocks cross the boundary in
        # quick succession.
        epoch_cursor.value = epoch
        if not near_tip:
            return
        if node_kernel is None:
            return
        # Phase 2B: rotate the SnapShots ring AT the boundary. This
        # awaits ``take_mark_snapshot`` in an executor so the asyncio
        # main loop is not stalled for ~10-50ms. The 70%-floor guard
        # now lives inside ``rotate_snapshots`` and is no longer
        # duplicated here.
        if hasattr(node_kernel, "rotate_snapshots"):
            try:
                await node_kernel.rotate_snapshots(epoch)
            except Exception as exc:
                logger.error(
                    "rotate_snapshots(%d) failed at slot %d: %s",
                    epoch,
                    slot,
                    exc,
                )
        else:
            # Legacy path: minimal back-compat for callers without a
            # Phase 2B kernel (tests that mock node_kernel). The
            # interlock keeps forge gated off anyway.
            utxo_stakes = getattr(node_kernel, "_cred_stakes", None) or {}
            if utxo_stakes:
                node_kernel.update_stake_distribution(utxo_stakes)

    # --- Phase 2B: throttled LedgerDB compaction ------------------------
    # Live near-tip path only. Replay does NOT run this -- it batch-loads
    # at the end via bulk_load_from_replay.
    if (
        not apply_block_failed
        and node_kernel is not None
        and ledger_db is not None
        and near_tip
        and getattr(node_kernel, "_replay_complete", False)
    ):
        node_kernel._compact_counter += 1
        if node_kernel._compact_counter >= 21_600:
            node_kernel._compact_counter = 0
            try:
                ledger_db.compact()
                logger.info(
                    "LedgerDB compacted (every 21,600 inline applies)",
                )
            except Exception as exc:
                logger.warning("LedgerDB compact failed: %s", exc)


__all__ = [
    "EpochCursor",
    "InlineEpochCursor",
    "SharedEpochCursor",
    "apply_adopted_block",
]
