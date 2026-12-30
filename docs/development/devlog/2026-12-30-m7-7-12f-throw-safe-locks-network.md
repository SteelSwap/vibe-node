# 2026-12-30 — A throw can no longer wedge a connection's codecs, watchers, outcome or mux (M7.7.12f lane S7)

**Previous entry:** [2026-12-30 — A throw can no longer leave the registry's locks held or hit the wrong thread](2026-12-30-m7-7-12f-throw-safe-locks-core.md)

## The problem

The locks survey of 2026-12-30 found five sites on a connection's own threads where an asynchronous throw could leave something held or skipped. CPython raises a throw at the check that ends a call, so in `with lock:` it can land after the C acquire and before the `with` block, and the release never runs. The throws that reach these sites are ordinary: a connection that ends cancels its apps, an invalid block punishes the peer's fetch thread, and a teardown cancels everything. Haskell has no such window, because its locks are `MVar`s taken under `mask` and its shared state is in `TVar`s.

## What changed

```mermaid
flowchart TB
    subgraph app["an app's thread"]
        C["_cardano_codecs<br/>(row 3)"] -->|registered: no lock| R["the app's bracket"]
        R --> O["outcome written in<br/>general_bracket's release (row 9)"]
    end
    subgraph conn["the connection's thread"]
        W["ControlMessageVar.write<br/>(row 7)"] --> M["_close_mux: STM wait<br/>on a TVar (row 16)"]
    end
    subgraph logic["blockFetchLogic"]
        N["TFetchRequestVar.notify<br/>(row 17)"]
    end
```

- **Codec registration (row 3).** Every chain-sync and block-fetch app took a bare global lock to register the strict decoders, before its bracket. A cancel there left the lock held in 150 of 200 survey trials, and from then on no app on any connection could start. The node registers the decoders at start anyway, so `_cardano_codecs` now checks, with no lock, whether everything is registered, and returns at once if so. Haskell's codecs are plain values, so this is the faithful shape. When something is missing, the registration runs under a `MaskedLock`, masked.
- **Watcher locks (rows 7 and 17).** `ControlMessageVar` and `TFetchRequestVar` keep lists of asyncio events to set after a write. Their locks were bare and taken unmasked by the writer, so a cancel could leave them held, and the peer's apps then hung. They are `MaskedLock`s now. The waits did not need a masked condition: the client already runs the Haskell transaction and awaits a wake-up only where it would `retry` (decision D3 (b)).
- **App outcomes (row 9).** An app's thread recorded how it ended from an unmasked `except` clause. A throw landing between the clause and the transaction ended the thread with nothing recorded, and the monitor then waited out its whole timeout. The write is now the release of a `general_bracket`, which runs masked, as network-mux's job pool writes a job's result from a masked handler.
- **The mux close (row 16).** `_close_mux` waited on a `concurrent.futures.Future`, whose lock is taken in Python code. A throw could leave that lock owned by the connection's thread, and the event loop's `set_result` would then block on it, taking every mux on that loop down. The close coroutine now sets a `TVar` as it ends, and the connection's thread waits for it in STM, which a throw interrupts cleanly.

## Dead ends

- **The first mux-close test passed on the old code half the time.** The close finished within the test's own 50 ms sleep, so the connection's thread had returned before the throw arrived. The mux's close now takes 300 ms in that test.
- **The first failing run of that test hung for a minute.** pytest's assertion message printed the future, and the future's `repr` takes the very lock the old code had leaked. The test now asserts on a plain boolean.
- **A core-A test regression.** `my_thread_id()` now refuses a thread the registry did not fork, and five tests in `test_blockfetch_client_interface.py` still ran their fetcher on a plain thread. Their fetcher now runs on a registry thread, as the node's does. No assertion was loosened.

## Verification

Each fix has a test in `packages/vibe-cardano/tests/node/test_throw_safe_network.py` that fails on the code before it and passes after: 7 tests fail before, and all 9 pass after, five runs in a row, in about 2 s. The tests use the real module code: they hold the site's real lock, block the real code path in it, throw through a core-A `ThreadId`, release, and check that the lock is free. The network, node, storage, consensus, serialization and sync suites pass (12,321 tests). One 34 s ImmutableDB replay test hit the 60 s per-test cap under six workers; it passes on its own. The gap entry is [Networking — throw-safe codec registration, watcher locks, app outcomes and the mux close](../../specs/gaps/networking.md#networking-throw-safe-codec-registration-watcher-locks-app-outcomes-and-the-mux-close-m7712f-lane-s7).

## What is left

`_close_mux` still waits up to 5 s for the close, where Haskell's `Mux.stop` only queues it. A cancel that reaches an app's thread before its body starts still records no outcome, but nothing reaches such a thread while the monitor reads the outcomes. The other lanes (S2, S6, S8) are separate pieces.
