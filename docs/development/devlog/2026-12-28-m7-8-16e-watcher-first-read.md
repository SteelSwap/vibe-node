# 2026-12-28 — A watcher's first read waits like Haskell's (M7.8.16e, VNODE-660)

**Previous entry:** [2026-12-28 — The store's lock tests stop timing the disk](2026-12-28-m7-8-16d-store-tests-on-ram.md)

## The problem

`runWatcher` (ouroboros-consensus `Util/STM.hs:127-152`) has two reads. With
`wInitial = Nothing` it first runs `atomically getA` and notifies that value; then it loops
on `blockUntilChanged`. GHC's `atomically` has no retry limit: a `retry` blocks until a
`TVar` it read changes, however long that takes.

`vibe.core.stm.atomically` stops after `max_retries` attempts (1000 by default), and every
commit anywhere wakes every retrying transaction. `vibe.core.resource_registry._run_watcher`
passed the unbounded limit to the change loop only. A first read that has to wait, as
`ledgerDbTaskWatcher`'s `blockUntilJust` does while the trigger is still `Origin`
(Background.hs:331-335), would end the watcher thread with `RuntimeError` after about 1000
unrelated commits, and the linked failure would take the node down. It would die even with
no commits at all, after about 1000 s of waiting: a blocked `retry` in `atomically` wakes
every second to re-check (`_retry_cond.wait(timeout=1.0)`), and each re-check counts as an
attempt. M7.6.7b had worked
around it in `ledger_db_task_watcher` with an initial fingerprint no slot equals, in place of
Haskell's `Nothing` (milestones, "Held off", S2/S6/S7/S8; KERN-1, the watcher's first read).

## What changed

* `_run_watcher` passes `max_retries=BLOCKING` to the first read as well as to the change
  loop (`vibe.core.stm.BLOCKING`, the bound the mempool's blocking transactions use).
* `ledger_db_task_watcher` has `w_initial=None`, as Haskell's `wInitial = Nothing`
  (Background.hs:334); the sentinel class is gone.

## Checks

| Check | Result |
|---|---|
| `test_a_watcher_with_no_initial_fingerprint_waits_without_bound_for_its_first_value`: a first read woken by 1,100 commits, then given its value | passes; on the old first read the watcher dies with `RuntimeError: STM transaction failed after 1000 retries` |
| `test_the_ledger_db_watcher_waits_at_origin_however_many_commits_wake_it`: the ChainDB watcher at `Origin`, 1,100 writes of `Origin`, then slot 7 | passes (`tryTakeSnapshot`, then `garbageCollect 7`); with the sentinel dropped but the old first read, `ExceptionInLinkedThread 'ChainDB.ledgerDbTaskWatcher'`; with the old sentinel, its `wInitial = Nothing` check fails |
| The registry, the ChainDB `launchBgTasks` and the deferred-cycle tests | pass |

## Also checked: the registry's deferred locals

The milestones table still asked the registry to clear its `deferred` locals as it raises,
so that a dropped exception no longer keeps the caller's frames, and their SQLite cursors,
alive. That was done in the M7.8.16b roll-in (#268, `node/test_resource_registry_deferred_cycle.py`);
the storage gap entry and the milestones row now say so.

## Held off

Running the three seeds of the store-lock stress apart from the other heavy tests needs a
suite-wide change to how xdist spreads tests (`--dist worksteal` ignores `xdist_group`). That
is Elder's call; the milestones row stays open.
