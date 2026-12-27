# 2026-12-26 — A failure survives the cancel that arrives while it is cleaned up (M7.8.16c, VNODE-660)

**Previous entry:** [2026-12-26 — A Haskell database opens in place](2026-12-26-m7-6-4c-cardano-snapshot-codec.md)

## The problem

A block-fetch client that receives an invalid block fails with its own exception, `e`. Its
bracket's release (`bracketFetchClient`'s `unregister`) then kills the peer's chain-sync
client and waits for it. If keep-alive's teardown throws `AsyncCancelled` to the fetch client
during that wait, vibe raised the cancel in place of `e`: the fetch thread ended "cancelled",
and the layer above lost the reason. The n2n harness's invalid-block test (PR #289) asserts
that the fetching thread ends with `PeerSentAnInvalidBlockException`; under load it saw the
cancel instead. The review of #289 found two sites:

1. `general_bracket` raised a throw deferred during the release as its mask ended, while `e`
   was propagating (`_pop_mask_raising`);
2. `_Uninterruptible.reraise`, the `uninterruptibleMask` wait of the keep-alive and fetch
   registries, raised the throw it held inside the release.

## What Haskell does

GHC base `Control.Exception`: every `catch` runs its handler with asynchronous exceptions
masked. `generalBracket`'s handler is a `catch`: it runs the release masked and then
`throwIO e`. The exception unwinds to the next `catch`, whose handler is masked too. A
`throwTo` that arrived meanwhile waits until the handler that catches `e` returns. If that
handler throws, the throw waits for the last handler of the chain. It is never delivered if
the thread finishes masked, as an `async` thread does (`mask $ \restore -> fork $ try
(restore action) >>= putTMVar var`). `uninterruptibleMask` holds a throw across blocking
waits too, and when it ends inside `mask` the throw stays pending.

network-mux depends on this. A mini-protocol that kills a sibling while it cleans up after
its own failure must rethrow its own exception without blocking interruptibly in between, as
`bracketFetchClient` does, and the mux keeps the first synchronous `MiniProtocolException`
for the layer above (`network-mux/src/Network/Mux.hs:1036-1047`, `:536-546`). The one place
where the cancel does replace `e` is the interruptible `unmask $ timeout` wait:
`onException` rethrows what interrupted it (`ClientRegistry.hs:186-191`).

## What changed

```mermaid
sequenceDiagram
    participant B as fetch thread
    participant K as keep-alive teardown
    B->>B: use raises e
    B->>B: release (masked): kill chain-sync, wait uninterruptibly
    K-->>B: throwTo AsyncCancelled (held)
    B->>B: hand_back: the throw is deferred to the release's mask
    B->>B: general_bracket re-raises e, the throw held for e
    B->>B: the runner records e, masked; the thread ends masked
    Note over B: the throw is dropped, as GHC's throwTo returns
```

- `vibe.core.resource_registry`:
    - `_pop_mask_holding(exc)`. When an exception leaves a `general_bracket` (from `use`,
      the release or the acquire) with a throw deferred, the throw is *held* for that
      exception and not raised. It is taken at the first unmasked point after the thread has
      stopped handling the exception (`sys.exception()` no longer leads back to it through
      `__context__`), or at an interruptible wait before that. A thread whose handler holds
      a throw counts as masked to `_throw_to`, so later throws wait too.
    - A held-throw watcher thread covers a thread that leaves the handler and reaches none of
      the module's unmasked points. It looks every 0.5 to 20 ms and throws the held exception
      again once the handler is over. A held thread that has ended drops its throw. It
      lists the holds *before* it reads the threads' handled exceptions: the other order let
      a hold made in between be judged by a stale snapshot, and the throw landed in the
      catcher's handler (adversarial review F1).
    - A plain `threading.Thread` that ends while it still handles `e` would leave its hold
      behind, and CPython reuses thread idents at once (3 idents across 20 threads on macOS).
      A throw to a new thread with that ident was then deferred and dropped by the watcher,
      9 times in 30 in the review's repro (F2). The first hold of a thread now puts a
      `_HoldEnds` object in a `threading.local`; CPython clears it in the ending thread, before
      `join` returns, and it drops the hold and its throw. With it: 30 of 30 runs leave no
      hold, and the new thread gets its throw at once.
    - `general_bracket`'s handler masks itself with a plain store of the depth as its first
      statement, and so does the linked-thread runner's outcome recording (`_OSThread._run`).
      `_throw_to` reads the target's state right before `PyThreadState_SetAsyncExc`, with no
      eval-breaker point in between. So neither handler can be reached by a throw once it
      starts. A carrier already pending at that point is cleared by a C call first.
    - The runner ends masked. From `_DONE` on, a throw to the thread is dropped and whatever
      is pending is cleared, so a forked thread's outcome is `e`, as with `async`.
- `vibe.cardano.network.keepalive_registry._Uninterruptible.hand_back` (it was `reraise`)
  gives the held throw back to the enclosing mask (`_hand_back_to_mask`). It raises the
  throw only when no mask encloses it. `bracket_fetch_client`'s `onException` branch now
  hands back a throw held during its wait too, instead of dropping it, and then rethrows the
  exception that interrupted the wait.

## Verification

- `packages/vibe-core/tests/test_inflight_exception.py` runs eight scenarios in a vibe runner
  thread: a throw during the release after `e`, a thread that ends masked, a release that
  raises `R`, a release after success, an uninterruptible wait, an interruptible wait, nested
  brackets, and a handler that raises `F`. It checks what the catcher saw, the event order,
  the outcome and where the throw landed against GHC's semantics (an inline table), and
  repeats them 20 times. On `main` six of the eight fail; the release after success and
  the interruptible wait were already right. Three more scenarios (s9 to s11, added for
  review finding F4) do work inside the catcher's handler: a mask that ends there, a free
  `MaskedLock`, and 100 ms of plain work, five times the watcher's longest poll. The handler
  must finish and the throw land after it. Two mutants that switched off the "still handling
  `e`" check had survived the first eight; both now fail. Two more tests pin F1 (a snapshot
  paused by a monkeypatch) and F2 (20 plain threads that end holding a throw).
- `packages/vibe-core/tests/fixtures/ghc/masked_handler_order.hs` runs the same scenarios in
  GHC, with MVars and `threadStatus` instead of delays. `capture_masked_handler_order.sh
  <image>` compiles and runs it in a GHC container and writes `masked_handler_order.json` and
  its `.meta.json`. The vector is captured from GHC 9.6.7 (the official `haskell:9.6-slim`
  image, pinned by digest in the `.meta.json`; non-threaded RTS, `-O0`), the GHC series
  cardano-node is built with, and vibe matches it in all 11 scenarios:
  `test_vibe_matches_the_ghc_vector` runs instead of skipping.
- `packages/vibe-cardano/tests/network/test_fetch_client_keeps_its_failure.py` is the n2n
  shape over the real registries. A fetch client fails, kills chain-sync, and is killed by
  keep-alive's teardown during its uninterruptible wait: it ends with its own failure 11 times
  out of 11. On `main`'s semantics it ends with `AsyncCancelled`. The contrast case, a kill
  during the interruptible `onExceptionTimeout` wait, still ends cancelled, as in Haskell.
- The existing tests pass unchanged: vibe-core's (the every-bytecode `withTMVarAnd` sweep
  included), the mempool's masked-lock sweeps, the keep-alive and block-fetch registry steps,
  the registry and deferred-cycle tests, and the ledger store's masked-lock sweeps.

## What is left (vibe-only)

Recorded in [the kernel's masking entry](../../specs/gaps/block_production.md#kernel-cancellation-exceptions-derive-from-systemexit-and-only-the-registrys-locks-are-masked):

- **Propagation is not masked unless a throw is held.** A held throw waits for the handler.
  But when `e` leaves a bracket with nothing deferred, no hold is kept, and a *new* throw
  can land from the check after `_pop_mask_holding`'s `_held.pop` returns, through every
  `finally` and `with` exit on the way up, to the catcher's own `except`, and replace `e`.
  (The first write-up put this window between `hand_back` and the re-raise; the thread is
  still masked there. Review finding F3 corrected it.) Keeping a hold for every exception out
  of a bracket would close it, at the price of keeping each such traceback referenced until
  the watcher's next look; that was left for later.
- **Delivery after the handler is late.** GHC delivers the held throw as the handler returns.
  vibe delivers it at the next unmasked point of `resource_registry`, or up to about 20 ms
  later through the watcher.
- **`masked()` and `MaskedLock.masked()` still replace.** A throw deferred inside one of these
  blocks while `e` propagates out of it is raised in place of `e`, as before. The ledger
  store's redo pattern depends on this. A throw *held* for a handled exception is not raised
  there.

The n2n harness test itself (`test_invalid_block_punishes_the_fetching_thread_only`) lives
on the PR #289 branch, not on `main`. The test above is its shape.

## The stall-warning flake (VNODE-660)

CI saw `test_the_stall_warning_never_changes_a_liveness_decision[off]` fail with
`decisions[0] = (True, False, 0, True, False)`: the first reward flush woke no driver. The
store was right and the test was wrong. The test hung the driver's PASSIVE pass through a
hook that checks `box["hang"]` in Python and then makes the real C call. It set the flag and
ended the reader's scan straight away. A pass that had already read the flag unset began
its real PASSIVE just after the scan ended, with no reader left, and copied every frame
(passes `[(0,626,0), (0,626,626)]`). The next pass hung. The first flush found the WAL
fully checkpointed and rewound it (SQLite wal.html, "Concurrency"), so the file did not
grow (WAL size 2,579,152 = `_maint_wal_base`). `_tip_fold` measures growth by file size,
so it rightly woke no one.

The fix is in the test only. It holds the step at its hung pass while the scan still pins
the WAL, and only then ends the scan. A precondition assertion names the failure if that
premise is ever lost. The sibling `test_a_section_that_progresses_then_stalls_again_warns_again`
had the same order and is fixed the same way.

The 50 loaded runs of the file turned up a second, unrelated flake in the same file:
`test_a_long_but_progressing_checkpoint_section_never_warns` failed 2 times in 50. Its
passes were the hook's 0.2 s sleep plus the real copy, and the first copy of a section moves
the whole backlog. Under load that copy took 0.93 s, so one pass went 1.13 s without
progress against a 0.6 s ceiling, and the store rightly warned. The test now runs 24
passes of 0.1 s against a 2.0 s ceiling. A section still outlasts the ceiling, and the
copy has about 1.9 s of headroom.

| Check | Result |
|---|---|
| 50 loaded runs of the file (8 busy loops, `-n 6`), with the fix | 50 / 50 green |
| The same 50 runs of the file before the fix (no forced window) | 50 / 50 green: the race is about 1 in 150, too rare to show in a bounded run |
| Forced window (20 ms between flag check and call, 50 ms before the flag), before the fix | the main test fails in 5 of 5 runs; the sibling fails in 3 of 3 ("pass 2 never ran") |
| Forced window, with the fix | 5 / 5 and 3 / 3 green |
| Forced window, main-test order reverted / sibling order reverted | 5 / 5 fail / 3 / 3 fail |
| Progressing test at 0.6 s, whole file under load (6 copies per run) | 4 of 60 failed; at 2.0 s, 0 of 60 |

## A `SIGTERM` that the kernel hands to another thread

The node suite also failed once, in `test_linked_task_failing_while_stopping_keeps_sigterm_clean`:
the stub node never exited after `SIGTERM`. A stack dump of a reproduction (1 hang in 150
loaded runs) showed the main thread still parked in the run shell's `_FOREVER.wait()`, with
the event loop still running. The cause is CPython, not this wave. A Python signal handler
runs only in the main thread, at its next bytecode. A process-directed signal can be
delivered by the kernel to any thread, and a main thread parked in an untimed
`Event.wait()` (a `pthread_cond_wait` in CPython 3.14 on macOS) is then never woken. A
probe that blocks `SIGTERM` in the main thread hangs every time. This wave's code is not
involved: the dump shows no held-throw watcher thread, and the wait is in `run.py`. The run
shell now waits in 0.5 s slices
(`run._MAIN_WAIT_SLICE_S`), and a stub mode with `SIGTERM` blocked in the main thread
pins it. GHC's RTS throws to the main thread whichever OS thread got the signal
(TopLevel.hs:101-105). With the old untimed wait the new test hangs every time; with the
fix it passes.
