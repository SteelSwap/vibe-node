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
and `Test.Crypto.EllipticCurve`: VRF against `vibe.cardano.crypto`,
BLS12-381 through the uplc fork's Plutus BLS builtins (pyblst), its one owner
in 11.2.4.

<!-- m7:golden-status -->

`upgrade-track (VNODE-598)` is not a branch: it is the cardano-node 11.3
watch list (Plane VNODE-598). It owns what 11.2.4 does not use (Dijkstra/PV12,
Leios, the draft-13 batch VRF), which moves when an 11.3.x becomes the stable
release.

The **Check** column says what each case's test asserts, after the Haskell
test that reads the file (module M7.0.4b): `round-trip` (decode, re-encode the
same bytes), `round-trip+hash`, `decode` (Haskell only decodes the file),
`hash`, `vector` (a cardano-base crypto vector), and `unread`: the file ships
in the repository but no Haskell test reads it at the pin, so there is nothing
to compare. Unread files pass by construction and are counted apart in the
total; `tests/conformance/golden/test_check_modes.py` re-checks from the
Haskell sources that they stay unread.

Every registered divergence also names the exception it fails with today
(`raises`, see the [Testing Guide](../reference/testing.md#divergence-registry)).
A golden case without a codec raises `MissingCodecError`; once a codec lands,
any byte difference is a real failure, not a silent XFAIL.

### Roots

| Case-id prefix | Vendored root | Haskell writer |
|----------------|---------------|----------------|
| `cardano/`, `shelley/`, `byron/` | `vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/{cardano,shelley,byron}` | `goldenTest_all` (Golden.hs:251-276) with the cardano/shelley/byron `Golden.hs` drivers |
| `ledger/` | `vendor/cardano-ledger/eras/*/impl/golden` | `cborAnnGoldenSpec` (`tx.cbor`), `goldenJsonPParams*Spec`, `GoldenTranslation`, Dijkstra `GoldenSpec` (`hashtx.hex`) |
| `ledger-binary/` | `vendor/cardano-ledger/libs/cardano-ledger-binary/golden` | ledger-binary `GoldenSpec` (Leios PV12/PV13) |
| `vrf/` | `vendor/cardano-base/cardano-crypto-praos/test_vectors` | `Test.Crypto.VRF` (`checkVer03TestVector`, `checkVer13TestVector`) |
| `bls/` | `vendor/cardano-base/cardano-crypto-class/bls12-381-test-vectors/test_vectors` | `Test.Crypto.EllipticCurve` |
| `byron-ledger/` | `vendor/cardano-ledger/eras/byron/ledger/impl/golden` | `goldenTestCBOR` (hex dump round-trip), `deprecatedGoldenDecode`, `goldenTestCanonicalJSONDec`, from `testlib/Test/Cardano/Chain/*/CBOR.hs` and `Genesis/Json.hs` |
| `byron-crypto/` | `vendor/cardano-ledger/eras/byron/crypto/golden` | `goldenTestCBOR`, `deprecatedGoldenDecode`, `goldenTestJSONDec`, from `testlib/Test/Cardano/Crypto/{CBOR,Json}.hs` |
| `alonzo-suite/` | `vendor/cardano-ledger/eras/alonzo/test-suite/golden` | `Test.Cardano.Ledger.Alonzo.Golden` (`Alonzo/Golden.hs:181-262`): `cborAnnGoldenSpec` of the example block, `aesonGoldenSpec`/`itGoldenToJSON`, the mainnet Alonzo genesis decode, the node-issue-4228 block's min fee |
| `ledger-api/` | `vendor/cardano-ledger/libs/cardano-ledger-api/golden` | `Test.Cardano.Ledger.Api.State.QuerySpec` (`QuerySpec.hs:92-151`): `cborGoldenSpec` at `eraProtVerHigh` and `itGoldenToJSON` per era and query |
| `shelley-suite/` | `vendor/cardano-ledger/eras/shelley/test-suite/test/Golden` | `goldenTestJSON` of `ShelleyGenesis` (`Shelley/Serialisation/Golden/Genesis.hs:51-64`) |
| `cardano-binary/` | `vendor/cardano-base/cardano-binary/test/golden` | none: no cardano-base test reads these files at the pin |

The last six roots were added by M7.0.4b (228 files). The Byron ones are
DEFER-LOW with the Byron ledger (`m7.4.27-byron-ledger-pbft`), the Dijkstra
query goldens are on the 11.3 watch list. Fifteen Byron files and the five
cardano-binary files are `unread`. Not in the corpus: Plutus' own goldens
(`vendor/plutus/**/golden`: compiler, pretty-printer and type-checker
outputs, the flat `encoding-stability` and the crypto hash-parity goldens;
the Plutus conformance suite runs separately), cardano-testnet's CLI goldens,
the consensus tracing golden (`vendor/ouroboros-consensus/golden/tracing`) and
the second checkouts (`vendor/cardano-ledger-protocol`, `vendor/cardano-base-leios`),
which duplicate the files above.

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

## Adding or fixing a codec

1. Wire your codec in your system's module under
   `tests/conformance/golden/golden_adapters/` (a `CodecAdapter`; the contract
   is in `vibe.tools.oracle.types`).
2. Run `uv run pytest tests/conformance/golden`. Each case you fixed is now an
   XPASS failure: delete its entry from your system's registry file. A case
   that now fails with a different exception than its entry's `raises` (for
   example a byte mismatch `GoldenCheckError` where it said
   `MissingCodecError`) is a FAILED: fix it, or update the entry's `raises`
   and note.
3. `uv run python -m vibe.tools.conformance.golden` prints this table in the
   terminal.

See the [Testing Guide](../reference/testing.md#golden-corpus-lane) for the
lane itself.
