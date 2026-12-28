# 2026-12-28 — The whole UTxO, a chunk at a time, off the event loop (M7.8.13c, VNODE-556)

**Previous entry:** [2026-12-27 — The mux tests wait in turns, not seconds](2026-12-27-m7-7-2b-mux-test-turns.md)

## The problem

`cardano-cli query utxo --whole-utxo` and `--address` send the two LocalStateQuery queries that read the
whole UTxO table: `GetUTxOWhole` and `GetUTxOByAddress`. Their footprint is `QFTraverseTables`. Until now
vibe's era hook for them raised `UnsupportedQuery`, so the server closed the connection with no reply
(N2C-06). There was also a held-off row in the milestones: `answer_query` runs on the N2C listener's event
loop. That loop serves every inbound N2N and N2C connection, and a whole-table read on it, or the
encoding of the whole table, would stall all of them.

## What Haskell does

`handleQuery` runs `answerQuery cfg forker query` in the connection's own mini-protocol thread
(`MiniProtocol/LocalStateQuery/Server.hs:73-81`). For a traversing query of a Shelley-based era the
Cardano instance calls `answerShelleyTraversingQueries` (`Cardano/QueryHF.hs:93-100`,
`Shelley/Ledger/Query.hs:1078-1139`). That function loops over `roforkerRangeReadTables`:

```mermaid
flowchart LR
  A["prev = NoPreviousQuery<br/>acc = empty"] --> B["roforkerRangeReadTables prev<br/>(at most QueryBatchSize entries)"]
  B -->|"k = Nothing<br/>(empty chunk)"| D["return acc"]
  B -->|"k = Just k'"| C["keep the outputs the predicate accepts,<br/>eject each to the query's era,<br/>acc = union acc kept"]
  C -->|"prev = PreviousQueryWasUpTo k'"| B
```

`QueryBatchSize` defaults to 100 000 (`LedgerDB/Args.hs:109-115`). The predicate is
`shelleyQFTraverseTablesPredicate`: every output for `GetUTxOWhole`, or the outputs whose address is one of
the queried ones for `GetUTxOByAddress`. `ejectHardForkTxOut` translates an output to the query's era and
is `error "anachrony"` for an output from a later era. Every output in the table is in the ledger's era,
because the V2 handle upgrades the whole table at an era boundary. So a query of an earlier era fails on
the first output it keeps. `GetCBOR q` returns the bytes of `encodeShelleyResult maxBound q`.

## What changed

- `consensus/shelley/query_tables.py` (new): `answer_shelley_traversing_queries` and
  `shelley_qf_traverse_tables_predicate`, the range-read loop and the address predicate. An output's
  address is compared as its serialised bytes against `serialiseAddr` of each queried address, which is
  `compactAddr`. The `AddrHash28` forms rebuild their bytes first.
- `consensus/hardfork/cardano/query_hf.py` (new): the Cardano `answerBlockQueryHFTraverse`,
  `queryLedgerGetTraversingFilter`, `ejectHardForkTxOut` and `Anachrony`. Byron has no traversing query and
  raises `TypeError`, Haskell's empty case.
- `consensus/hardfork/combinator/query_answer.py`: the traverse era hook calls the Cardano instance. The pure
  and lookup hooks still fail closed.
- `consensus/miniprotocol/local_state_query/server.py`: a query whose footprint is `QFTraverseTables` is
  answered in a thread of the run's registry (`LocalStateQueryServer.answerQuery`), awaited through
  `call_in_registry_thread`. Its `SendMsgResult` carries `encode_in`, which runs the `MsgResult` encoding in
  a second thread of the registry (`LocalStateQueryServer.encodeResult`). Every other query, and its
  encoding, stays on the loop.
- `network/node_to_client/local_state_query/server.py`: `SendMsgResult.encode_in` (default `None`). When it
  is set, the peer runs the codec's `encode f msg` through it and sends the bytes it returns.

The worker thread is vibe-only. Its exception is re-raised in the awaiting server, so it ends this run and
closes this connection, as an exception in Haskell's mini-protocol thread does. Linking it to the registry
would throw the exception into the loop's thread and end every connection on the loop. When the
connection goes down mid-query, the cancelled server cancels the worker and waits for it. Only then does
the registry close the forker. The gap entry is "LocalStateQuery answers the traversing queries on a
worker thread" in `docs/specs/gaps/miniprotocols_n2c.md`.

The live LSQ wiring still waits for M7.6.9, so `run.py` is unchanged.

## Verification

- The Haskell-written devnet snapshot `1349_db-analyser`, its `tables` file in a real V2 LedgerDB read two
  entries per chunk: the encoded `GetUTxOWhole` result has the ledger oracle's `utxo_sha256` and
  `utxo_size` (9). The forker sees `NoPreviousQuery`, five `PreviousQueryWasUpTo`, and the final empty
  read.
- `GetUTxOByAddress` keeps exactly the outputs at each queried address, `GetCBOR` wraps the encoded whole
  result, and a Babbage query of the Conway table raises `anachrony`.
- The cardano-cli 11.7.0.0 sessions `query-utxo-whole/1` and `query-utxo-address/1` get the 11.2.4 node's
  replies byte for byte. Each is replayed into the server and then over the listener's Unix socket, with
  the capture's snapshot table in the LedgerDB, and the forkers balance. Their strict xfails are deleted.
- The worker: the event loop keeps running while a gated read waits; the read runs in the worker thread;
  an O(1) query stays on the loop; the worker's exception ends the run with that exception; and a
  cancelled query ends the worker before the forker closes.
- The encoding, over the peer and a channel: the loop keeps running while a gated `GetUTxOWhole` encode
  waits in the encoding thread; the bytes sent are the bytes the codec writes on the loop; an O(1) result
  is encoded on the loop; and a connection cancelled mid-encode ends that thread before the forker closes.
- Mutants: answering every query on the loop fails the two worker tests (the read runs in the loop's thread
  and blocks it). Encoding every result on the loop fails the two encoding tests within seconds (the gated
  encoder refuses to wait on the loop's thread). Stopping the loop after the first chunk fails the digest
  and both cardano-cli sessions.

Still open in M7.8.13: the lookup query `GetUTxOByTxIn` (`answerShelleyLookupQueries`; `query-utxo-txin/1`
stays a strict xfail, now with the table loaded) and the pure Shelley answers. N2C-06 stays open.

## Issues Encountered & Fixed

| Issue | Fix |
|---|---|
| The cardano-cli replay's LedgerDB held no UTxO table, so a traversing answer had nothing to read. | It loads the snapshot's `tables` file (`valuesMKDecoder`), with a batch size of two so that every read after the first continues from `PreviousQueryWasUpTo`. |
| `traverses_tables` first read `query.block_query`; the top-level `BlockQuery` field is `query`. | It reads `BlockQuery.footprint`, the inner query's footprint. |
| The first LedgerDB in the new test had no ledger config, and opening it needs the `HardForkLedgerConfig` for the slot length. | It reads the devnet's own `configuration.yaml`. |
| Review: only the read had moved to the worker. The peer still encoded the whole UTxO's `MsgResult` on the shared serve loop, about 2.9 µs per entry (200 000 Conway outputs in 0.58 s, measured locally), so a mainnet-sized table would have held every inbound N2N and N2C connection for tens of seconds. The first docs, and the first commit message, said the loop no longer stalled. | `SendMsgResult.encode_in`: the peer encodes a traversing result in a second registry thread and sends the bytes from the loop. Two tests over the peer pin the thread and the identical bytes; the docs and gap entry now name both threads. |
