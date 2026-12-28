# Ledger Database
The Ledger DB is responsible for the following tasks:

1.  **Maintaining the ledger state at the tip**: Maintaining the ledger state corresponding to the current tip in memory. When we try to extend our chain with a new block fitting onto our tip, the block must first be validated using the right ledger state, i.e., the ledger state corresponding to the tip. The current ledger state is needed for various other purposes.

2.  **Maintaining the past $k$ ledger states**: As discussed in \[consensus:overview:k\]{reference-type="ref+label" reference="consensus:overview:k"}, we might roll back up to $k$ blocks when switching to a more preferable fork. Consider the example below:

<!-- center -->
    :::

    Our current chain's tip is $C_2$, but the fork containing blocks $F_1$, $F_2$, and $F_3$ is more preferable. We roll back our chain to the intersection point of the two chains, $I$, which must be not more than $k$ blocks back from our current tip. Next, we must validate block $F_1$ using the ledger state at block $I$, after which we can validate $F_2$ using the resulting ledger state, and so on.

    This means that we need access to all ledger states of the past $k$ blocks, i.e., the ledger states corresponding to the volatile part of the current chain.[^1]

    Access to the last $k$ ledger states is not only needed for validating candidate chains, but also by the:

    - **Local state query server**: To query any of the past $k$ ledger states (\[servers:lsq\]{reference-type="ref+label" reference="servers:lsq"}).

    - **Chain sync client**: To validate headers of a chain that intersects with any of the past $k$ blocks (\[chainsyncclient:validation\]{reference-type="ref+label" reference="chainsyncclient:validation"}).

3.  **Storing on disk**: To obtain a ledger state for the current tip of the chain, one has to apply *all blocks in the chain* one-by-one to the initial ledger state. When starting up the system with an on-disk chain containing millions of blocks, all of them would have to be read from disk and applied. This process can take tens of minutes, depending on the storage and CPU speed, and is thus too costly to perform on each startup.

    For this reason, a recent snapshot of the ledger state should be periodically written to disk. Upon the next startup, that snapshot can be read and used to restore the current ledger state, as well as the past $k$ ledger states.

Note that whenever we say "ledger state", we mean the `ExtLedgerState blk` type described in \[storage:extledgerstate\]{reference-type="ref+label" reference="storage:extledgerstate"}.

The above duties are divided across the following modules:

- `LedgerDB.InMemory`: this module defines a pure data structure, named `LedgerDB`, to represent the last $k$ ledger states in memory. Operations to validate and append blocks, to switch to forks, to look up ledger states, ... are provided.

- `LedgerDB.OnDisk`: this module contains the functionality to write a snapshot of the `LedgerDB` to disk and how to restore a `LedgerDB` from a snapshot.

- `LedgerDB.DiskPolicy`: this module contains the policy that determines when a snapshot of the `LedgerDB` is written to disk.

- `ChainDB.Impl.LgrDB`: this module is part of the Chain DB, and is responsible for maintaining the pure `LedgerDB` in a `StrictTVar`.

We will now discuss the modules listed above.

## In-memory representation
The `LedgerDB`, capable of represent the last $k$ ledger states, is an instantiation of the `AnchoredSeq` data type. This data type is implemented using the *finger tree* data structure [@fingertrees] and has the following time complexities:

- Appending a new ledger state to the end in constant time.

- Rolling back to a previous ledger state in logarithmic time.

- Looking up a past ledger state by its point in logarithmic time.

One can think of a `AnchoredSeq` as a `Seq` from `Data.Sequence` with a custom *finger tree measure*, allowing for efficient lookups by point, combined with an *anchor*. When fully *saturated*, the sequence will contain $k$ ledger states. In case of a complete rollback of all $k$ blocks and thus ledger states, the sequence will become empty. A ledger state is still needed, i.e., one corresponding to the most recent immutable block that cannot be rolled back. The ledger state at the anchor plays this role.

When a new ledger state is appended to a fully saturated `LedgerDB`, the ledger state at the anchor is dropped and the oldest element in the sequence becomes the new anchor, as it has become immutable. This maintains the invariant that only the last $k$ ledger states are stored, *excluding* the ledger state at the anchor. This means that in practice, $k + 1$ ledger states will be kept in memory. When fewer the `LedgerDB` contains fewer than $k$ elements, new ones are appended without shifting the anchor until it is saturated.

figure?

The `LedgerDB` is parameterised over the ledger state $l$. Conveniently, the `LedgerDB` can implement the same abstract interface (described in \[ledger:api\]{reference-type="ref+label" reference="ledger:api"}) that the ledger state itself implements. I.e., the `GetTip`, `IsLedger`, and `ApplyBlock` classes. This means that in most places, wherever a ledger state can be used, it is also possible to wrap it in a `LedgerDB`, causing it to automatically maintain a history of the last $k$ ledger states.

discuss `Ap` and `applyBlock`? These are actually orthogonal to `LedgerDB` and should be separated.

##### Memory usage

The ledger state is a big data structure that contains, amongst other things, the entire UTxO. Recent measurements[^2] show that the heap size of an Allegra ledger state is around 361 MB. Fortunately, storing $k = \num{2160}$ ledger states in memory does *not* require $\num{2160} * \num{361}~\textrm{MB} = \num{779760}~\textrm{MB} =
\num{761}~\textrm{GB}$. The ledger state is defined using standard Haskell data structures, e.g., `Data.Map.Strict`, which are *persistent* data structures. This means that when we update a ledger state by applying a block to it, we only need extra memory for the new and the modified data. The majority of the data will stay the same and will be *shared* with the previous ledger state.

The memory required for storing the last $k$ ledger state is thus proportional to: the size of the oldest in-memory ledger state *and* the changes caused by the last $k$ blocks, e.g., the number of transactions in those blocks. Compared to the 361 MB required for a single ledger state, keeping the last $k$ ledger states in memory requires only 375 MB in total. This is only 14 MB or 3.8% more memory. Which is a very small cost.

##### Past design

In the past, before measuring this cost, we did not keep all $k$ past ledger states because of an ungrounded fear for the extra memory usage. The `LedgerDB` data structure had a `snapEvery` parameter, ranging from 1 to $k$, indicating that a snapshot, i.e., a ledger state, should be kept every `snapEvery` ledger states or blocks. In practice, a value of 100 was used for this parameter, resulting in 21--22 ledger states in memory.

The representation was much more complex, to account for these missing ledger states. More importantly, accessing a past ledger state or rewinding the `LedgerDB` to a past ledger state had a very different cost model. As the requested ledger state might not be in memory, it would have to be *reconstructed* by reapplying blocks to an older ledger state.

Consider the example below using `snapEvery` = 3. $L_i$ indicate ledger states and $\emptyset_i$ indicate skipped ledger states. $L_0$ corresponds to the most recent ledger state, at the tip of the chain.

<!-- center -->

When we need access to the ledger state at position $3$, we are in luck and can use the available $L_3$. However, when we need access to the skipped ledger state at position $1$, we have to do the following: we look for the most recent ledger state before $\emptyset_1$, i.e., $L_3$. Next, we need to reapply blocks $B_2$ and $B_1$ to it, which means we have to read those from disk, deserialise them, and apply them again.

This means that accessing a past ledger state is not a pure operation and might require disk access and extra computation. Consequently, switching to a fork might require reading and revalidating blocks that remain part of the chain, in addition to the new blocks.

As mentioned at the start of this chapter, the chain sync client also needs access to past ledger view (\[consensus:class:ledgerview\]{reference-type="ref+label" reference="consensus:class:ledgerview"}), which it can obtain from past ledger states. A malicious peer might try to exploit it and create a chain that intersects with our chain right *before* an in-memory ledger state snapshot. In the worst case, we have to read and reapply `snapEvery` - 1 = 99 blocks. This is not acceptable as the costs are asymmetric and in the advantage of the attacker, i.e., creating and serving such a header is much cheaper than reconstructing the required snapshot. At the time, we solved this by requiring ledger states to store snapshots of past ledger views. The right past ledger view could then be obtained from the current ledger state, which was always available in memory. However, storing snapshots of ledger views within a single ledger state is more complex, as we are in fact storing snapshots *within* snapshots. The switch to keep all $k$ past ledger states significantly simplified the code and sped up the look-ups.

##### Future design

It is important to note that in the future, this design will have to change again. The UTxO and, consequently, the ledger state are expected to grow in size organically. This growth will be accelerated by new features added to the ledger, e.g., smart contracts. At some point, the ledger state will be so large that keeping it in its entirety in memory will no longer be feasible. Moreover, the cost of generating enough transactions to grow the current UTxO beyond the expected memory limit might be within reach for some attackers. Such an attack might cause a part of the network to be shut down because the nodes in question are no longer able to load the ledger state in memory without running against the memory limit.

For these reasons, we plan to revise our design in the future, and start storing parts of the ledger state on disk again.

## On-disk
The `LedgerDB.OnDisk` module provides functions to write a ledger state to disk and read a ledger state from disk. The `EncodeDisk` and `DecodeDisk` classes from \[serialisation:storage\]{reference-type="ref+label" reference="serialisation:storage"} are used to (de)serialise the ledger state to or from CBOR. Because of its large size, we read and deserialise the snapshot incrementally.

which ledger state to take a snapshot from is determined by the Chain DB. I.e., the background thread that copies blocks from the Volatile DB to the Immutable DB will call the `onDiskShouldTakeSnapshot` function, and if it returns `True`, a snapshot will be taken. double-check whether we're actually taking a snapshot of the right ledger state.

### Disk policy
The disk policy determines how many snapshots should be stored on disk and when a new snapshot of the ledger state should be written to disk.

worth discussing? We would just be duplicating the existing documentation.

### Initialisation
During initialisation, the goal is to construct an initial `LedgerDB` that is empty except for the ledger state at the anchor, which has to correspond to the immutable tip, i.e., the block at the tip of the Immutable DB (\[immutable\]{reference-type="ref+label" reference="immutable"}).

Ideally, we can construct the initial `LedgerDB` from a snapshot of the ledger state that we wrote to disk. Remember that updating a ledger state with a block is not invertible: we can apply a block to a ledger state, but we cannot "unapply" a block to a ledger state. This means the snapshot has to be at least as old as the anchor. A snapshot matching the anchor can be used as is. A snapshot older than the anchor can be used after reapplying the necessary blocks. A snapshot newer than the anchor can *not* be used, as we cannot unapply blocks to get the ledger state corresponding to the anchor. This is the reason why we only take snapshots of an immutable ledger state, i.e., of the anchor of the `LedgerDB` (or older).

Constructing the initial `LedgerDB` proceeds as follows:

1.  If any on-disk snapshots are available, we try them from new to old. The newer the snapshot, the fewer blocks will need to be reapplied.

2.  We deserialise the snapshot. If this fails, we try the next one.

3.  If the snapshot is of the ledger state corresponding to the immutable tip, we can use the snapshot for the anchor of the `LedgerDB` and are done.

4.  If the snapshot is newer than the immutable tip, we cannot use it and try the next one. This situation can arise not because we took a snapshot of a ledger state newer than the immutable tip, but because the Immutable DB was truncated.

5.  If the snapshot is older than the immutable tip, we will have to reapply the blocks after the snapshot to obtain the ledger state at the immutable tip. If there is no (more) snapshot to try, we will have to reapply *all blocks* starting from the beginning of the chain to obtain the ledger state at the immutable tip, i.e., the entire immutable chain. The blocks to reapply are streamed from the Immutable DB, using an iterator (\[immutable:api:iterators\]{reference-type="ref+label" reference="immutable:api:iterators"}).

    Note that we can *reapply* these blocks, which is quicker than applying them (see 1.3{reference-type="ref+label" reference="ledgerdb:lgrdb"}), as the existence of a snapshot newer than these blocks proves[^3] that they have been successfully applied in the past.

Reading and applying blocks is costly. Typically, very few blocks need to be reapplied in practice. However, there is one exception: when the serialisation format of the ledger state changes, all snapshots (written using the old serialisation format) will fail to deserialise, and all blocks starting from genesis will have to be reapplied. To mitigate this, the ledger state decoder is typically written in a backwards-compatible way, i.e., it accepts both the old and new serialisation format.

## Maintained by the Chain DB
move to Chain DB chapter?

The `LedgerDB` is a pure data structure. The Chain DB (see \[chaindb\]{reference-type="ref+label" reference="chaindb"}) maintains the current `LedgerDB` in a `StrictTVar`. The most recent element in the `LedgerDB` is the current ledger state. Because it is stored in a `StrictTVar`, the current ledger state can be read and updated in the same `STM` transaction as the current chain, which is also stored in a `StrictTVar`.

The `ChainDB.Impl.LgrDB`[^4] is responsible for maintaining the current ledger state. Besides this responsibility, it also integrates the Ledger DB with other parts of the Chain DB.

Moreover, it remembers which blocks have been successfully applied in the past. When such a block needs to be validated again, e.g., because we switch again to the same fork containing the block, we can *reapply* the block instead of *applying* it (see \[ledger:api:ApplyBlock\]{reference-type="ref+label" reference="ledger:api:ApplyBlock"}). Because the block has been successfully applied in the past, we know the block is valid, which means we can skip some of the more expensive checks, e.g., checking the hashes, speeding up the process of validating the block. Note that a block can only be applied to a single ledger state, i.e., the ledger state corresponding to the predecessor of the block. Consequently, it suffices to remember whether a block was valid or not, there is no need to remember with respect to which ledger state it was valid.

To remember which blocks have been successfully applied in the past, we store the points of the respective blocks in a set. Before validating a block, we look up its point in the set, when present, we can reapply the block instead of applying it. To stop this set from growing without bound, we garbage collect it the same way the Volatile DB is garbage collected, see \[chaindb:gc\]{reference-type="ref+label" reference="chaindb:gc"}. When a block has a slot older than the slot number of the most recent immutable block, either the block is already immutable or it is part of a fork that we will never consider again, as it forks off before the immutable block. The block in question will never have to be validated again, and so it is not necessary to remember whether we have already applied it or not.

[^1]: Applying a block to a ledger state is not an invertible operation, so it is not possible to simply "unapply" $C_1$ and $C_2$ to obtain $I$.

[^2]: Using the ledger state at the block with slot number 16976076 and hash `af0e6cb8ead39a86`.

[^3]: Unless the on-disk database has been tampered with, but this is not an attack we intend to protect against, as this would mean the machine has already been compromised.

[^4]: In the past, we had similar modules for the `VolatileDB` and `ImmutableDB`, i.e., `VolDB` and `ImmDB`. The former were agnostic of the `blk` type and the latter instantiated the former with the `blk` type. However, in hindsight, unifying the two proved to be simpler and was thus done. The reason why a separate `LgrDB` still exists is mainly because it needs to wrap the pure `LedgerDB` in a `StrictTVar`.

## vibe-node: the snapshot container (M7.6.4a)

`vibe.cardano.storage.ledger_db.snapshots` ports the file side of
`Ouroboros.Consensus.Storage.LedgerDB.Snapshots` and of the V2 in-memory backend
(`LedgerDB.V2.InMemory`) at the 11.2.4 pins: everything that reads or writes a
snapshot directory without looking inside the ledger state. The ledger state
itself comes from a `SnapshotCodec` (Haskell's `CodecConfig` codecs); the opaque
codec keeps the `ExtLedgerState` items and the UTxO entries as Haskell's bytes,
and the typed codecs (M7.4.19's `snapshot_codec`, then M7.3.14) plug into the
same seam. Part 2 (VNODE-535: `loadSnapshot`/`implTakeSnapshot` on a `StateRef`,
`initialize`, replay) needs module 6.3.

A snapshot directory, as cardano-node 11.2.4 writes it:

| File | Contents | Haskell |
|---|---|---|
| `ledger/<slot>[_<suffix>]/` | the name; a suffix makes it permanent | `snapshotFromPath`, `snapshotToDirName` (Snapshots.hs:305-315, :438-444) |
| `state` | `[1, [ledgerState, headerState, perasState]]` | `encodeL`, `writeExtLedgerState` (:400-414, :465-469) |
| `tables` | `[{bytes(BigEndianTxIn) => bytes(MemPack TxOut)}]` | `valuesMKEncoder`, Cardano `encodeTablesWithHint` (Tables.hs:276-282, Cardano/Ledger.hs:191-211) |
| `meta` | `{"backend":"utxohd-mem","checksum":C,"tablesCodecVersion":1}` | `ToJSON SnapshotMetadata` (:236-242) |

`C` is `crcOfConcat (crc32 state) (crc32 tables)`: the CRC-32 of the *decimal
text* of the two CRCs, not of the files' bytes (Util/CRC.hs:20-26). For the
committed 1349 devnet snapshot that is 3018017333.

```mermaid
flowchart TD
    A[ledger/name] -->|is a file| L[ReadSnapshotIsLegacy]
    A -->|directory| M{meta}
    M -->|no file| MF[ReadMetadataError path MetadataFileDoesNotExist]
    M -->|bad JSON / key / version| MI[ReadMetadataError path MetadataInvalid]
    M -->|backend is not utxohd-mem| MB[ReadMetadataError path MetadataBackendMismatch]
    M -->|ok| S{state: readIncremental of decodeLBackwardsCompatible}
    S -->|ReadFailed / TrailingBytes| SF[ReadSnapshotFailed]
    S -->|tip is Origin| G[InitFailureGenesis]
    S -->|ok| T{tables: readIncremental of valuesMKDecoder}
    T -->|ReadFailed / TrailingBytes| SF
    T -->|ok| C{crcOfConcat = meta checksum?}
    C -->|no| DC[ReadSnapshotDataCorruption]
    C -->|yes| OK[loaded: state, tables, tip]
```

Writes go the other way round: the directory, `state` (`MustBeNew`), `tables`
(`MustBeNew`), and `meta` last (`MustBeNew`), between a `TookSnapshot`
`RisingEdge` and `FallingEdgeWith` trace; a name that is already listed is
skipped (V2/InMemory.hs:189-227). Nothing is fsynced, as in Haskell. A write cut
short by a SIGKILL at any file operation leaves a snapshot that fails with
`ReadMetadataError` until `meta` is complete
(`packages/vibe-cardano/tests/storage/ledger_db_snapshots/test_snapshot_sigkill.py`).

### What was measured against Haskell

`tests/conformance/storage/test_ledger_snapshot_container.py` opens 72 snapshot
directories with both the pinned ledger oracle (`openStateRefFromSnapshot`, the
node's own `loadSnapshot`) and vibe, and requires the same outcome. Three
behaviours are not visible in the consensus source and were found this way:

- **Names are read with GHC's `Read Word64`.** `snapshotFromPath` uses
  `readMaybe`, which allows surrounding spaces and parentheses, `0x`/`0o`
  prefixes and a minus sign, and wraps modulo 2^64: `-1_x` is snapshot
  18446744073709551615, `0x10_x` is snapshot 16, and because the path is rebuilt
  with `show`, `0x10_x` is then looked up as `16_x/`.
- **Aeson keeps the first of two equal keys in `meta`**, and reads numbers as
  `Scientific`, so `"checksum":3018017333.0` and `3.018017333e9` are valid.
- **`readIncremental` stops at the end of the chunk the decoder finished in.**
  It reads 32752-byte chunks (`defaultChunkSize`); leftover bytes in the last
  chunk are `TrailingBytes` (only that chunk's rest), but when the value ends
  exactly at a chunk boundary the rest of the file is never read and its CRC
  never computed. A `tables` file of exactly 32752 bytes followed by junk loads
  if `meta`'s checksum covers only the first 32752 bytes.

### Gaps

#### Storage — LedgerDB snapshot container checks the container, not the ledger codecs

**Status:** closed for the node path by M7.6.4c: `cardano_snapshot_codec` checks the
ledger codecs through the container. The opaque codec stays for the container's own
tests.

**Spec reference:** none (the consensus report's "On-disk" section describes the
V1 format); Haskell: Snapshots.hs, V2/InMemory.hs:154-275 at 88ae3dbc.
**Era:** all (snapshot format of cardano-node 11.2.4).
**Spec says:** —
**Haskell does:** `loadSnapshot` decodes the `state` with
`decodeDiskExtLedgerState` and the `tables` with the era's
`decodeTablesWithHint` (MemPack `TxIn`/`TxOut`, duplicate keys refused from
Conway).
**Delta:** `storage.ledger_db.snapshots` takes those decoders from a
`SnapshotCodec`. Its opaque codec checks only the shapes: a 2- or 3-item
`ExtLedgerState` and a map of byte strings with no repeated key. With the opaque
codec, a well-formed snapshot whose ledger fields or MemPack bytes Haskell
rejects reads as a success (or as `ReadSnapshotDataCorruption` when the CRC is
also wrong), where Haskell reports `ReadSnapshotFailed`. The texts inside
`ReadSnapshotFailed` and `MetadataInvalid` are vibe's, not Haskell's `show`;
the constructors are Haskell's.
**Implications:** the opaque codec is for the container's own tests and for
copying snapshots byte for byte; the node must load through the typed codecs
(6.4c wires the Cardano one into `initialize`). The test-only `TestBlock` codec
of 6.4b (`testing/ledger_db_test_block_codec.py`) runs the bare `TestBlock`
ledger, so it *derives* the `ExtLedgerState` header state from the ledger tip
(tip = the last applied point, block number = the hash path's length) instead
of carrying it; its decoder refuses a header state that differs from that
derivation. Nothing on the node path uses it. The oracle differential keeps every ledger field and MemPack
value well-formed for that reason. `InitFailureGenesis` is not covered by the
differential: no committed snapshot is at Origin.
**Discovered during:** M7.6.4a (VNODE-651).

## vibe-node: initialize and replay (M7.6.4b)

`initialize` (`ledger_db/api.py`) ports `Ouroboros.Consensus.Storage.LedgerDB.API.initialize`
and `replayStartingWith` (API.hs:532-707 at 88ae3dbc), and `ledger_db/open_db.py` ports
`openDB` / `openDBInternal` (LedgerDB.hs:50-168). The snapshots on disk are tried newest
first. A snapshot named after a slot above the replay goal (or equal to it when the goal is
an EBB, or any snapshot when the goal is `Origin`) is too recent. A missing `meta`, a `meta`
of another backend and a legacy (file) snapshot are traced and **kept**. Every other failure
deletes a temporary snapshot first and then traces it. The first snapshot that loads is
replayed forward through the ImmutableDB stream; with none, the replay starts at genesis.
If the start point has left the stream, the replay stops with Haskell's "Critical invariant
violation" text.

### What was measured against Haskell

- **Haskell's own LedgerDB state machine.** The 470 committed traces
  (`tests/conformance/vectors/storage/ledgerdb-v2*/`, 1,978 `ForceTakeSnapshot`,
  1,030 `TruncateSnapshots`, 1,002 `WipeLedgerDB`, 700 `DropAndRestore`) replay with every
  response, both handle counts after every line, and the file listing after every
  command that touches the disk: 5,180 listings (1,459 non-empty), each file's name and
  byte size, 2,126 `meta` files among them. The snapshot files are written through a
  `TestBlock` snapshot codec ported from the `serialise` instances the test block uses;
  `meta` is 66 to 69 bytes depending on the digits of its CRC, so the listing also samples
  the bytes of `state` and `tables`. (Writing the token set in reverse order changes no
  size but makes 97 of the 470 traces fail on a `meta` length.)
- **`initialize`'s decisions** transcribed from API.hs line by line
  (`packages/vibe-cardano/tests/storage/ledger_db_v2/test_initialize.py`): genesis,
  the newest snapshot at the goal, the EBB and `Origin` goals, each skip-not-delete
  failure, each delete-then-trace failure (truncated `state`, CRC mismatch, invalid `meta`,
  a state at `Origin`), the `InitLog` nesting, the trace order, the stream's critical
  error, and the V2 internals (a permanent snapshot survives `wipeLedgerDB`;
  `truncateSnapshots` empties only `state`; a snapshot taken at the volatile tip
  reopens with nothing to replay).
- After a power cut that left a snapshot without `meta`, Haskell skips it and keeps it,
  and does not write that slot again (the name is listed): the same holds here.

## vibe-node: the Cardano snapshot codec and opening a Haskell database in place (M7.6.4c)

`consensus/ledger/snapshot.py` `cardano_snapshot_codec()` is the `SnapshotCodec` of
`CodecConfig (CardanoBlock c)`, the codecs Haskell's `loadSnapshot` and `implTakeSnapshot`
take (V2/InMemory.hs:189-275 at 88ae3dbc):

| Field | Haskell | vibe |
|---|---|---|
| `state` item | `decodeDiskExtLedgerState` / `encodeDiskExtLedgerState` (Extended.hs:440-453, 507-520) | `read_disk_ext_ledger_state` / `encode_disk_ext_ledger_state` (M7.3.14a) |
| old-format tip hash | `decode @(HeaderHash (CardanoBlock c))`, `OneEraHash` (AcrossEras.hs:436-437) | `decode_bytes` |
| tip | `pointToWithOriginRealPoint . castPoint . getTip` | `cardano_snapshot_get_tip` (`ext_get_tip`; `Origin`, matched by type, as `None`; any other shape raises) |
| `tables` | `SerializeTablesWithHint LedgerState (HardForkBlock (CardanoEras c))` (Cardano/Ledger.hs:187-255) | `consensus/shelley/snapshot_codec.py` `read_tables_with_hint` / `encode_tables_with_hint` |

The table hint functions are the map only; the `valuesMK*` 1-list around it is the
LedgerDB's (Tables.hs:276-292). The tables value is the plain `dict[TxIn, CompactTxOut]`
the decoder builds, which the in-memory handle takes as its table. The whole-file
`decode_snapshot_tables` / `encode_snapshot_tables` stay as thin wrappers for the oracle
vector tools. Haskell has an eighth (Dijkstra) arm; vibe's telescope decoder already raises
`UnsupportedEra` for a Dijkstra state, and no 11.2.4 network reaches it.

```mermaid
flowchart LR
    db["Haskell db/<br/>immutable/ + ledger/&lt;slot&gt;[_suffix]/"] --> open["open_db<br/>(LedgerDB.hs:50-108)"]
    imm["ImmutableDB streamAPI<br/>replay goal = tipToPoint tip"] --> open
    open --> init["initialize<br/>(API.hs:532-662)<br/>newest first, too recent?"]
    init --> load["loadSnapshot<br/>(V2/InMemory.hs:227-275)<br/>cardano_snapshot_codec"]
    load -- "ReadSnapshotFailed:<br/>delete if temporary, then trace" --> init
    load -- ok --> replay["replayStartingWith<br/>(API.hs:664-707)<br/>reapply each block"]
    replay --> ldb["LedgerDB at the<br/>ImmutableDB tip"]
```

### What was measured against Haskell

| Evidence | Haskell side | Test |
|---|---|---|
| The ten db-analyser 11.2.4 snapshots in the repo (devnet-conway 1349, devnet-conway-n2c 1358, epoch-boundary 873/1348/1898, devnet-conway-chain 0/671/1293/1812) load; the tip is `chain.json`'s or the state's `AnnTip`; `take_snapshot` writes `state`, `tables` and `meta` back byte for byte, the `meta` checksum included | `takeSnapshotNOW … (Just "db-analyser")` (Analysis.hs:496) wrote them | `packages/vibe-cardano/tests/storage/ledger_db_snapshots/test_cardano_codec.py` |
| The 72 container cases with the Cardano codec, as well as with the opaque one | the pinned ledger oracle's `loadSnapshot` | `tests/conformance/storage/test_ledger_snapshot_container.py` (oracle) |
| Ledger-level damage L1-L10 with recomputed checksums (`testing/ledger_snapshot_cases.py`): a 33-byte key, an unknown `TxOut` tag, a repeated key, a short `PraosState`, a short `AnnTip`, a 3-field `PerasState`, a 4-field `ExtLedgerState` and a 6-field `NewEpochState` are `ReadSnapshotFailed (ReadFailed _)`; an indefinite map and keys out of order load | the pinned ledger oracle, every case (the expectations were transcribed from the Haskell decoders first and the oracle agreed with all ten) | both files above |
| L11, a CBOR `TxOut` in the tables, loads in Haskell and in vibe (since M7.1.8) | the oracle | both files above |
| The db-synthesizer devnet database opened in place: `InitFromSnapshot 1812` with nothing replayed and no file changed; with newer snapshots removed, the replay from 1293, 671 or 0 crosses the epoch boundaries at 500, 1000 and 1500 and ends in the header state and ledger tip of Haskell's `1812_db-analyser/state`, with Haskell's 1812 table; a permanent snapshot beyond a truncated ImmutableDB is kept, a temporary one is deleted before its trace; a damaged temporary `1812` is deleted and `1293_db-analyser` used; `takeSnapshotNOW` after the open writes `1812_db-analyser`'s three files | the db-synthesizer chain and db-analyser's snapshots | `packages/vibe-cardano/tests/storage/ledger_db_v2/test_open_in_place.py` |

With the opaque codec, L1, L2, L4, L5, L6 and L8 load: a node restoring such a snapshot
instead of replaying would validate every later block against a ledger state Haskell
refuses to read. The replay runs the test-only reapply-only era ledger (until M7.4.25), so
the `NewEpochState` after a replay is not compared; the header state (nonces, OCert
counters, last slot) and the tip are.

Not yet measured, on the devnet after 6.9: the `db/` of a stopped 11.2.4 node opened in
place (its temporary snapshots), and a Haskell node restarted on a `ledger/` vibe wrote. A
fresh preview Mithril snapshot through `open_db` is an opt-in local run. The snapshot
policy and request queue are M7.6.4d (next section); the sqlite store restore is M7.6.4e.

## vibe-node: the snapshot policy and the request queue (M7.6.4d)

`ledger_db/snapshot_policy.py` ports the policy half of `LedgerDB.Snapshots`
(Snapshots.hs:515-1076 at 88ae3dbc) and `v2/impl.py` `try_take_snapshot` ports
`implTryTakeSnapshot` (V2.hs:357-441). Snapshots are only ever taken of **immutable**
states. For every slot `offset + n * interval` the policy picks the newest immutable state
before it, so two nodes with the same settings snapshot the same slots. The default is
Mithril's: an interval of `40 k` slots (a day on mainnet), offset 0, at least 10 minutes
between snapshots, a random delay of 5 minutes to 6 hours before the write, and 2 kept.

```mermaid
sequenceDiagram
    participant W as ChainDB watcher<br/>(ledgerDbTaskWatcher)
    participant L as LedgerDB<br/>try_take_snapshot
    participant Q as SnapshotRequestQueue<br/>(one slot)
    participant R as snapshotRunner<br/>(M7.6.7c)
    W->>L: immutable tip moved
    L->>L: in flight? stop
    L->>L: selector(immutable slots, time since last)
    L->>L: duplicate the chosen states' handles
    L->>Q: tryEnqueue (dropped: close the handles)
    W->>L: garbageCollect(slot)
    R->>Q: withSnapshotRequest (waits)
    R->>R: random delay in the range
    R->>L: write_snapshots: take, close, record time, trim, SnapshotRequestCompleted
```

The selector gets the distinct tip slots of the anchor and the immutable states
(`Origin` left out) and selects a slot when the next one reaches the next multiple of the
interval. With a rate limit only the last such slot is kept, and nothing is selected
while the last completed request is younger than the limit. The queue holds one request,
and stays occupied while it is served, so a slow write cannot pile up pinned ledger
states. `mkLedgerDb` traces `ConfiguredSnapshotPolicy` with the resolved interval and the
slot length of the tip's era. On a test ledger with no hard-fork history that slot
length is `None`, a vibe-only case: Haskell's field is a strict `SlotLength`, and the
Cardano ledger always computes it from the hard-fork summary. `snapshotPolicyMismatches` flags a write delay or rate limit
at least as long as the interval: the Mithril default on a 0.1 s-slot devnet with k = 5
has both, since 200 slots are 20 s.

### What was measured against Haskell

- **Haskell's own policy tests, as fixed cases**
  (`packages/vibe-cardano/tests/storage/ledger_db_v2/test_snapshot_policy.py`): the eight
  `SnapshotPolicySanityCheck` properties, each at and around its boundary (a zero count,
  an inverted or negative delay range, a disabled or day-long rate limit, an interval
  not dividing 432000, `DefaultSnapshotInterval` resolving to `40 k`, nothing to check
  under `DisableSnapshots`), and the `displayException` texts.
- **`ChainDB.LedgerSnapshots`'s model.** Blocks are added one by one and, as the
  ChainDB's watcher does, each move of the immutable tip runs `tryTakeSnapshot` and then
  `garbageCollect`, with every request served at once (`cdbsDelaySnapshots = False`).
  Without a rate limit the snapshots taken equal the test's `expectedSnapshots` (the last
  immutable slot of each interval group but the last), on five interval and offset
  pairs. With a rate limit they are a subset, at least the limit apart. In both cases
  they are strictly increasing and `min (taken, num)` remain on disk.
- The queue: one request at a time, dropped while one is queued or being served, freed
  when the server raises; a dropped request's duplicated handles are closed.

Since M7.6.7c the ChainDB's `snapshotRunner` serves the queue, and the whole path (watcher,
queue, runner) writes `expectedSnapshots` over the devnet chain, delays included (the
[6.7c section](../../development/subsystems/chaindb-ledgerdb.md#chaindb-snapshot-runner-and-inttrytakesnapshot-67c-vnode-558)).
Not yet measured: the cadence and trim against a running Haskell node's `ledger/`. That
needs the 6.9 cutover; the node still runs the legacy snapshot loop.
