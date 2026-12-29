# M7.8.9 live check (Plane VNODE-573; VNODE-753, VNODE-552)

The live check owed before m7.int.c2: the mempool cutover (branch
`m7.8.9-mempool-cutover`, head `ac7b6f92`) on a running devnet with two
Haskell cardano-node 11.2.4 nodes. Every run went through
`infra/devnet/devnet-run --exclusive` on the second devnet host, holding both
of the host's runner slots, on the `conway` profile (f = 0.05, 0.1 s slots,
500-slot epochs, k = 5, genesis protocol version 10.0, testnet magic 42). The
Haskell image is the pinned toolbox, `vibe-node/haskell-oracle:11.2.4`,
`sha256:9ae7695cdc02f06492f741f7768451dbe5f8ea52e09b87287a12d65cac63ef38`.
The files below are the battery runner's records and the steps' own output
lines, copied by a filter that drops project names and cgroup paths; the
drivers' `output.log`, `setup.log` and the nodes' logs stay on the host,
except the five `setup.log` lines that name the built `vibe-devnet-init`
image (`setup.init-image.log` in each sync run).
Nothing here names the host, a path or an address.

## The first run found a main regression: vibe never synced

The first `m789-submit` run (commit `a297495e`, the cutover plus the steps)
ended void: `vibe-relay did not reach haskell-node-1's tip in 600 s`. Vibe's
log showed every `MsgBlock` from both Haskell nodes failing, 424 times in
ten minutes:

```
block-fetch pipelined receiver error: DecoderFailure (BFStreaming) MsgBlock:
Deserialisation failure while decoding CardanoBlock.
CBOR failed with error: DeserialiseFailure 0 "expected list len"
```

`run_block_fetch_pipelined` queues the block item as it came off the wire,
`tag24(bytes)`, but M7.6.9d's `decode_fetched_block` (main since #332) read
the queued bytes as the bytes inside tag 24, so no block from a Haskell peer
decoded and every connection was dropped and redialled. The unit tests fed the
two halves separately. This is on main (`bf60e845`), not in the cutover.
The fix, `fc9def37` on branch `m7.8.9-live-fetchfix` (from main), decodes the
wire item with `decode_n2n_block_strict`, Haskell's `decodeNodeToNode =
unwrapCBORinCBOR (decodeDiskHfcBlock ccfg)` (ouroboros-consensus
`HardFork/Combinator/Serialisation/SerialiseNodeToNode.hs:118-123`); a new
test sends `[4, tag24(Block_Conway)]` through a real connection into the
block queue and fails without the fix with the devnet's exact error. Every
run below includes it, the baseline too.

## 1. The node-to-client differential (`submit-807aeeda/`)

`batteries/m789-submit.toml` at commit `807aeeda` (`m7.8.9-live-check`: the
cutover, the steps, the fetch fix), 2026-12-29 17:42:05Z to 17:44:40Z;
vibe image `vibe-devnet-vibe-node`
`sha256:e94b63b7ecd20b09ad3cef82d17c1af0112370dd6d8d1cda3ea78aa94448bae4`
(revision `807aeeda`). Steps: `chain-at-20` pass, `start-vibe-relay` pass (a
keyless vibe-node relay on an empty volume), `submit-to-vibe` **pass**; the
battery's exit is 0.

The relay synced from genesis and reached haskell-node-1's tip (block 26, slot
775) before the first transaction. Each transaction went as raw `MsgSubmitTx`
bytes over `NodeToClientV_23` to haskell-node-1, then to vibe, one connection
each; both mempools were then asked over LocalTxMonitor. All 15 verdicts are
Haskell's, every reject's `ApplyTxErr` is byte for byte Haskell's, and after
every transaction both mempools gave the same `MsgAcquired` slot (776),
`MsgReplyGetSizes` (capacity 129024 bytes, the size and the count) and
`MsgReplyHasTx`. No pair needed a resend. (At this commit the step listed the
mempool answers without judging them; since the review fix it fails on any
mempool difference and voids a case where haskell-node-1 gives no answer, see
`infra/devnet/README.md`. Neither changes this run's outcome: every answer
came and every mempool answer was equal.)

| Case | haskell-node-1 | vibe | `ApplyTxErr` (both) | Mempool after (both) |
|---|---|---|---|---|
| `fanout` | `MsgAcceptTx` | `MsgAcceptTx` | | 1 tx, 796 B |
| `valid` | `MsgAcceptTx` | `MsgAcceptTx` | | 2 txs, 1033 B |
| `valid-chained` (spends `valid`'s change in the mempool) | `MsgAcceptTx` | `MsgAcceptTx` | | 3 txs, 1270 B |
| `sig-63` (signature one byte short) | closed (EOF) | closed (EOF) | | unchanged |
| `sig-65` (one byte long) | closed | closed | | unchanged |
| `sig-flip` (last signature byte flipped) | `MsgRejectTx` | `MsgRejectTx` | `ConwayUtxowFailure (InvalidWitnessesUTXOW [vkey])`, 43 B | unchanged |
| `vkey-31` (vkey one byte short) | closed | closed | | unchanged |
| `dup-witness` (the vkey witness twice in the tag-258 set) | `MsgAcceptTx` | `MsgAcceptTx` | | 4 txs, 1608 B |
| `trailing-bytes` (one byte after the tx inside tag 24) | closed | closed | | unchanged |
| `expired-ttl` (`invalid-hereafter` 675, the mempool at slot 776) | `MsgRejectTx` | `MsgRejectTx` | `UtxoFailure (OutsideValidityIntervalUTxO (ValidityInterval SNothing (SJust 675)) 776)`, 19 B | unchanged |
| `wrong-network` (pays to a mainnet address) | `MsgRejectTx` | `MsgRejectTx` | `UtxoFailure (WrongNetwork Testnet {addr})`, 46 B | unchanged |
| `double-spend` (spends `valid`'s input) | `MsgRejectTx` | `MsgRejectTx` | `ConwayMempoolFailure "All inputs are spent. Transaction has probably already been included"`, 76 B | unchanged |
| `resubmit` (`valid` again) | `MsgRejectTx` | `MsgRejectTx` | the same, 76 B | unchanged |
| `unregistered-drep` (stake registration and a vote delegation to an unregistered DRep) | `MsgRejectTx` | `MsgRejectTx` | `ConwayCertsFailure (CertFailure (DelegFailure (DelegateeDRepNotRegisteredDELEG (KeyHashObj …))))`, 44 B | unchanged |
| `valid-after` | `MsgAcceptTx` | `MsgAcceptTx` | | 5 txs, 1845 B |

The constructor tags are cardano-ledger's: `ConwayUtxowFailure` 1,
`ConwayCertsFailure` 2 and `ConwayMempoolFailure` 7
(`eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Ledger.hs:246-253`),
`CertFailure` 1 (`Certs.hs:165`), `DelegFailure` 1 (`Cert.hs:279`),
`DelegateeDRepNotRegisteredDELEG` 5 (`Deleg.hs:140`), the text from
`Mempool.hs:123`. The four decoder cases end the connection on both nodes, with
no reply, and neither mempool changes; both nodes kept running. The full rows
(transaction hex, both answers, both mempools before and after) are in
`03-submit-to-vibe/submit.jsonl`; the summary table in `submit.json`.

Not covered by this run: a block between the two submissions (none came: both
mempools stayed at slot 776 for the whole step, so the resend rule for a
reject that races a tip change was not exercised), and the expiry of a held
transaction.

## 2. Sync throughput and memory with the live mempool watcher

`batteries/m789-sync.toml`, run twice under the same settings: once on the
cutover and once on the baseline, main `bf60e845` (the node's mempool fails
closed). Both trees carry M7.0.6c's `tx_load.sh` (branch
`m7.0.6c-c2-battery-tooling`, `776fd511`), these steps and the fetch fix, so
the mempool is the only difference. The steps run one after another
(`steps.json`): `tx-load` fills the chain for 30 minutes and ends before
`sync-measure` starts vibe, so while vibe synced and through the steady
window the only transactions were `sync-measure`'s own mirrored load at
2 tx/s.

| | cutover (`sync-cutover-f0c64c3e/`) | baseline (`sync-baseline-520b9e72/`) |
|---|---|---|
| Commit | `f0c64c3e` (`m7.8.9-live-measure`: `m7.8.9-live-check` + M7.0.6c) | `520b9e72` (`m7.8.9-live-sync`: main `bf60e845` + M7.0.6c) |
| vibe image | `sha256:c5703175ed11846467235c17d2147a5a970fda3427f7356975989db41c92adc3` | `sha256:01e7301d92f3afd987adeb86065b0e04b79981f7217481dbe0db4d1c2a6d6d01` |
| `vibe-devnet-init` image (tx-submit, load, tips; from the run's `setup.log`, `setup.init-image.log`: `images.json` lists only the node services) | `sha256:76c1b1422f20c1cdf07751deebf68c1d90b1a6fd276327253ef5b0373464d09b` | `sha256:64bcaa5df6c001c70ca66fc7c73ac6a28d91bd422982637449288c8632c3f759` |
| Battery (UTC) | 17:48:10 to 18:31:27, exit 0 | 18:33:12 to 19:16:27, exit 1 (`submit-to-vibe`, as expected) |
| `tx-load` (30 min at 4 tx/s to both Haskell nodes, before vibe started) | 7200 accepted, 7198 confirmed | 7200 accepted, 7198 confirmed |
| Haskell tip when vibe started | block 660, slot 18655 (epoch 37) | block 630, slot 18588 (epoch 37) |
| Catch-up from genesis | block 9 to 672 in 30 s (first block 8.4 s after `up`) | block 2 to 644 in 29 s (first block 8.4 s after `up`) |
| Blocks/s while syncing (first block to the Haskell tip) | **22.1** | **22.1** |
| Blocks/s from `compose up` | 17.5 | 17.2 |
| Epoch boundaries crossed while syncing | 38 (epochs 0 to 38) | 38 |
| Steady window | 600 s, epochs 38 to 50, same tip in 99.8 % of 601 polls, lag at most 1 block, in sync at the end | 600 s, epochs 38 to 50, same tip in 98.2 %, lag at most 1 block, in sync at the end |
| vibe `memory.current`, mean / p95 / max, syncing (19 samples) | 182.2 / 218.5 / 218.5 MiB | 180.7 / 219.5 / 219.5 MiB |
| vibe `memory.current`, steady with load (300 samples) | **221.7** / 223.0 / 223.7 MiB | **221.0** / 222.3 / 222.9 MiB |
| vibe anonymous memory, steady mean | 175.6 MiB | 175.8 MiB |
| haskell-node-1 `memory.current`, steady mean / max | 88.3 / 91.2 MiB | 91.0 / 95.3 MiB |
| vibe's mempool, steady (LocalTxMonitor every 5 s) | up to 43 txs, 10363 B | always empty, `MsgAcquired` slot 0 |
| Both mempools' slot, size, count and capacity equal | **120 of 120 polls** | 0 of 120 (vibe at slot 0, empty) |
| The mirrored load's txs at vibe, after catch-up | 1218 `MsgAcceptTx`, 3 `ConwayMempoolFailure "All inputs are spent"` | 1221 connections closed with no reply |
| `submit-to-vibe` after the steady window | pass: 15 of 15, same bytes, same mempools (15 to 19 txs) | fail: every decodable tx closes the connection; vibe's mempool empty |

How it was measured (`sync_measure.sh`, `vibe.tools.devnet.sync_measure`):
after `tx-load` has ended, with the Haskell nodes at about block 630 to 660
(the row above), the step starts a tip
poller (N2N tips of haskell-node-1 and vibe-relay every second, both
mempools over LocalTxMonitor every fifth poll), `compose up -d vibe-relay`
on an empty volume, M7.0.13's sampler (`vibe.tools.oracle.memsampler`,
cgroup v2 `memory.current` and `VmRSS` of both nodes every 2 s) and a
second load (2 tx/s, key 3) that sends each tx to haskell-node-1 and then the
same bytes to vibe. Catch-up is the first poll where vibe's tip hash is
Haskell's; the steady window is the 600 s after it. `measure.json` is the
step's own output; `measure.report.json` is the same analysis rerun with
`sync_measure report` (commit `e6f40793`), which adds `mempool_agreement` and
`load_counts` (the load container is stopped at the end, so its summary line
never came). `mem.jsonl` and `tips.jsonl` are the raw samples.

What the numbers say:

- The live mempool watcher costs nothing measurable here (with the 2 tx/s
  mirrored load as the only traffic): sync speed is the
  same (22.1 blocks/s both), and vibe's memory is within 1 MiB in every
  window, while the cutover's mempool held up to 43 transactions and
  revalidated on every block. On this devnet vibe uses about 2.5 times
  Haskell's `memory.current` in both runs; the memory gap is not the
  mempool's.
- The devnet's blocks are small (a few txs each), so 22 blocks/s is a
  small-block rate. It says nothing about a mainnet-sized sync.
- Through the steady window, with transactions flowing, the cutover node's
  mempool tracked Haskell's exactly at every poll: the same `MsgAcquired`
  slot, size and count. Of the 1221 load txs sent after catch-up, 1218 were
  accepted by both; the 3 others were rejected by vibe with "All inputs are
  spent", which is the answer for a chained tx whose parent vibe had not
  accepted yet (each came right after the catch-up, from the backlog of
  vibe's pre-catch-up rejects; the load does not resend to vibe).

### A soft-timeout reject while vibe was syncing

Before catch-up, vibe answered the load's txs at its own, older tip: 61
"All inputs are spent" (their inputs were in blocks vibe had not reached:
Haskell answers the same at that state), 13 connection errors (the socket was
not up yet), and one `MsgRejectTx` with `ConwayMempoolFailure "MempoolTxTooSlow
(1.135566504001s) …"`. That tx took 1.14 s in `applyTx`, past the 1 s soft
timeout (`mempool_timeout_soft`, Haskell's `mempoolTimeoutSoft`,
ouroboros-consensus `Ouroboros/Consensus/Mempool/API.hs:273`), while vibe was
applying 22 blocks a second in the same process, after the start-up
pre-imports. At that tip the ledger's own answer would have been one of the
61 "All inputs are spent" rejects around it. This is
the timing gate's open question (milestones, "the whole timing gate"), not
fixed here: under block-sync load a Python `applyTx` can pass the soft timeout,
and a tx Haskell judges gets `MempoolTxTooSlow` instead. The baseline cannot
show it (it fails closed before `applyTx`).

## Files

| Directory | Run |
|---|---|
| `submit-807aeeda/` | section 1: `01-chain-at-20`, `02-start-vibe-relay`, `03-submit-to-vibe` |
| `sync-cutover-f0c64c3e/` | section 2, cutover: `01-chain-at-20`, `02-tx-load`, `03-sync-measure`, `04-submit-to-vibe` (the same 15 cases, after the sync) |
| `sync-baseline-520b9e72/` | section 2, baseline: the same steps |

Each holds the runner's `battery.json`, `steps.json`, `env.json` and
`images.json`, and per step its `summary.json` and `record.json`. The two
sync runs also hold `setup.init-image.log`, the lines of the run's
`setup.log` where compose built `vibe-devnet-init:11.2.4`, verbatim.

## Reproducing

From a checkout of the commit, with a devnet host configured for
`devnet-run`:

```bash
infra/devnet/devnet-run --exclusive -- infra/devnet/scripts/battery.sh infra/devnet/batteries/m789-submit.toml
infra/devnet/devnet-run --exclusive -- infra/devnet/scripts/battery.sh infra/devnet/batteries/m789-sync.toml
```

`m789-sync.toml` needs M7.0.6c's `tx_load.sh`; on the baseline its
`submit-to-vibe` step fails by design.
