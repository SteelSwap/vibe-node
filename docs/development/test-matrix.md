# Test Matrix

This page used to list per-subsystem test *specs* counted from the spec
ingestion pipeline. Those numbers were self-reported: they said how many
tests we had planned, not whether vibe-node agrees with the Haskell node.
They are gone. What is here now is generated from facts: every golden file
the Haskell repositories ship at the cardano-node 11.2.4 pins, and whether
vibe-node's codec reproduces it.

## Golden corpus status

The golden lane (module M7.0.4, Plane VNODE-447) runs every vendored golden
file through vibe-node. The table below is generated at docs build time by
`docs/hooks/golden_status.py` from two committed files:

- `tests/conformance/golden/corpus.sha256`, the manifest: the sha256 and case
  id of every golden file under the roots listed below;
- `tests/conformance/divergences/*.toml`, the divergence registry: a case is
  **divergent** when its test is registered there (a strict xfail naming a
  review finding and the owner branch that will fix it), and **passing**
  otherwise.

The test suite keeps the table honest. A case that fails without a registry
entry fails CI; a registered case that starts passing is an XPASS and also
fails CI, so the PR that fixes a codec must delete its entries. The manifest
is checked byte-for-byte against the submodule checkout, so a vendor bump
that adds, removes or changes a golden fails until both files are updated.

```mermaid
flowchart LR
    V["vendor/ goldens<br/>(11.2.4 pins)"] --> M["corpus.sha256<br/>manifest"]
    M --> T["one test per file<br/>decode · re-encode · hash"]
    A["golden_adapters/<br/>one module per system"] --> T
    T -->|passes| P["passing"]
    T -->|fails| R["divergences/*.toml<br/>strict xfail + owner"]
    M --> H["docs hook"]
    R --> H
    H --> Tab["table below"]
```

Per case, the check is Haskell's own golden check turned around. Haskell
writes `encode example` and compares it with the file
(`Test.Util.Serialisation.Golden.goldenTestCBOR`, ouroboros-consensus
`Test/Util/Serialisation/Golden.hs:93-192`; cardano-ledger
`cborGoldenSpec`/`cborAnnGoldenSpec`, `Test/Cardano/Ledger/Binary/Golden.hs:179-225`).
vibe-node decodes the file, re-encodes the value, and must produce the same
bytes. For a hash golden (the Shelley-based `GenTxId_*`, the Byron
`HeaderHash`, the Dijkstra `hashtx.hex`) the hash vibe-node takes from the
**original bytes** of the paired value (`GenTx_*`, Byron `Block_regular`,
`tx.cbor`) must equal it. Which goldens are hashes of which files is itself
tested from the bytes alone (`tests/conformance/golden/test_hash_pairs.py`). `pparams.json` is decode-only, as in Haskell
(`goldenJsonPParamsSpec`, `Test/Cardano/Ledger/Core/JSON.hs:70-76`). The
cardano-base VRF and BLS12-381 vectors run the checks of `Test.Crypto.VRF`
and `Test.Crypto.EllipticCurve` against `vibe.cardano.crypto`.

<!-- m7:golden-status -->

`m7.upgrade-track` is not a branch yet: it stands for the upgrade-track epic
(Dijkstra/PV12, Leios), which the M7 repair does not target.

### Roots

| Case-id prefix | Vendored root | Haskell writer |
|----------------|---------------|----------------|
| `cardano/`, `shelley/`, `byron/` | `vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/{cardano,shelley,byron}` | `goldenTest_all` (Golden.hs:251-276) with the cardano/shelley/byron `Golden.hs` drivers |
| `ledger/` | `vendor/cardano-ledger/eras/*/impl/golden` | `cborAnnGoldenSpec` (`tx.cbor`), `goldenJsonPParams*Spec`, `GoldenTranslation`, Dijkstra `GoldenSpec` (`hashtx.hex`) |
| `ledger-binary/` | `vendor/cardano-ledger/libs/cardano-ledger-binary/golden` | ledger-binary `GoldenSpec` (Leios PV12/PV13) |
| `vrf/` | `vendor/cardano-base/cardano-crypto-praos/test_vectors` | `Test.Crypto.VRF` (`checkVer03TestVector`, `checkVer13TestVector`) |
| `bls/` | `vendor/cardano-base/cardano-crypto-class/bls12-381-test-vectors/test_vectors` | `Test.Crypto.EllipticCurve` |

Not in the corpus: the Byron ledger and crypto goldens
(`eras/byron/{ledger/impl,crypto}/golden`, DEFER-LOW with the Byron ledger),
the Alonzo test-suite blocks (`eras/alonzo/test-suite/golden`, read by the
block-body tests), the cardano-ledger-api query goldens
(`libs/cardano-ledger-api/golden`, round-tripped by the ledger-state tests)
and cardano-binary's own `test/golden`.

### Reading the corpus

- The Shelley-based `HeaderHash_*` are not the hash of `Block_*`. Every
  Shelley-based example uses `exampleHashHeader = mkDummyHash 0`
  (cardano-ledger `libs/cardano-protocol-tpraos/testlib/Test/Cardano/Protocol/TPraos/Examples.hs:117-118`,
  used at ouroboros-consensus-cardano
  `src/unstable-shelley-testlib/Test/Consensus/Shelley/Examples.hs:119,277`),
  so they are plain codec cases; Shelley-based block hashes are checked
  against real chain data instead.
- The Byron `HeaderHash` (`byron/disk/HeaderHash`, `cardano/disk/HeaderHash_Byron`)
  *is* a real hash: `exampleHeaderHash = blockHash exampleBlock`
  (`src/unstable-byron-testlib/Test/Consensus/Byron/Examples.hs:259-260`), the
  Blake2b-256 of `0x82 0x01` followed by the header bytes of `Block_regular`
  (`wrapHeaderBytes`, cardano-ledger
  `eras/byron/ledger/impl/src/Cardano/Chain/Block/Header.hs:489-500`). It is
  hash-checked against that block.
- The Byron `GenTxId` is not the hash of the Byron `GenTx`: it is
  `ByronTxId CC.exampleTxId` (Byron/Examples.hs:265-266), the dummy
  `serializeCborHash "golden"` (cardano-ledger
  `eras/byron/ledger/impl/testlib/Test/Cardano/Chain/UTxO/Example.hs:78-79,147-148`),
  so it is a plain codec case.
- `hashtx.hex` is Dijkstra's `hashTx`, the Blake2b-256 of the body, witness
  and auxiliary-data hashes and the is-valid flag
  (`eras/dijkstra/impl/src/Cardano/Ledger/Dijkstra/Tx.hs:444-470`), not
  `txId`.
- Haskell writes no `Block_Dijkstra` (Golden.hs:217-219,
  `TODO(dijkstra_serialisation)`), so the Cardano disk and N2N `Block` kinds
  have eight files, not nine.
- `Serialised*` examples are opaque placeholders (`Serialised "<BLOCK>"`):
  only the envelope is real.

## Devnet acceptance checks

Some module checks need a running Haskell node rather than a recorded file.
They live in `tests/integration/devnet` and run on the private devnet (two
cardano-node 11.2.4 block producers, `infra/devnet`) through
`infra/devnet/scripts/run_devnet_tests.sh`; elsewhere they skip. Each one
compares a value vibe computes from the devnet's own genesis files and chain
with the Haskell node's own answer from the same devnet. The answers are
haskell-node-1's `cardano-cli` queries, sampled into the dump volume while the
chain grows (see the [devnet README](https://github.com/SteelSwap/vibe-node/blob/main/infra/devnet/README.md#the-live-tests-and-the-dump-volume)).

| Module | Test | vibe side | Haskell side | Profile |
|---|---|---|---|---|
| M7.0.6 | `test_handshake_live.py`, `test_chainsync_live.py` (1000-header gate), `test_blockfetch_live.py`, `test_cbor_roundtrip.py` | the N2N clients | haskell-node-1 over N2N | conway |
| M7.3.3 | `test_praos_state_live.py` | `PraosState` replayed from the genesis state over every header of the chain (`tick_chain_dep_state`, `reupdate_chain_dep_state`, Conway window 4k/f) | `query protocol-state --output-cbor-bin` at each sampled tip, byte for byte; at least three epoch boundaries, and the samples must reject Babbage's 3k/f window | conway |
| M7.3.4 | `test_hfc_history_live.py` | `summarize` over the `Shape` and transitions built from the genesis and configuration; `slotToEpoch`, `epochToSlot` | `query era-history` (the `Interpreter` CBOR), byte for byte; `query tip` `epoch`, `slotInEpoch`, `slotsToEpochEnd` | conway |
| M7.3.7 | `test_protocol_version_live.py` | `read_cardano_protocol_params(...).cardano_protocol_version` | `protocolVersion` of every Haskell-forged header over N2N chain-sync (11.6, 12.0) | conway, conway-experimental |

A module whose devnet item has not passed stays `merged` in `docs/status`;
the run that passes it moves the module to `verified`.

## Adding or fixing a codec

1. Wire your codec in your system's module under
   `tests/conformance/golden/golden_adapters/` (a `CodecAdapter`; the contract
   is in `vibe.tools.oracle.types`).
2. Run `uv run pytest tests/conformance/golden`. Each case you fixed is now an
   XPASS failure: delete its entry from your system's registry file.
3. `uv run python -m vibe.tools.conformance.golden` prints this table in the
   terminal.

See the [Testing Guide](../reference/testing.md#golden-corpus-lane) for the
lane itself.
