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
    T -->|no Haskell test reads the file| S["skipped (unread)<br/>no_haskell_check"]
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
in 11.2.4. No 11.2.4 builtin decodes an uncompressed point, so the four
uncompressed serde cases call the pyblst fork's `BlstP{1,2}Element.deserialize`
(`blsDeserialize`, BLS12_381/Internal.hs:965-979) directly (M7.5.5b).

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
to compare. Unread files are **skipped, never passing** (Elder's decision,
2026-12-23). Their test carries `no_haskell_check(reason=...)`, which the
divergence plugin turns into a skip naming why the file is unread, and the
**Skipped** column counts them outside both Pass and Divergent. A registry
entry for an unread file fails `golden_status --check`, the docs build and
the accounting test (`tests/conformance/golden/test_unread_goldens.py`).
`tests/conformance/golden/test_check_modes.py` re-checks from the Haskell
sources that they stay unread.

At the 11.2.4 pins: **<!-- m7:golden-totals -->**. These totals, like the
table, are generated from the manifest and the registry when the docs are
built (the `<!-- m7:golden-totals -->` marker); no page keeps them by hand.

Every registered divergence also names the exception it fails with today
(`raises`, see the [Testing Guide](../reference/testing.md#divergence-registry)).
A golden case without a codec raises `MissingCodecError`; once a codec lands,
any byte difference is a real failure, not a silent XFAIL.

### Roots

| Case-id prefix | Vendored root | Haskell writer |
|----------------|---------------|----------------|
| `cardano/`, `shelley/`, `byron/` | `vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/{cardano,shelley,byron}` | `goldenTest_all` (Golden.hs:251-276) with the cardano/shelley/byron `Golden.hs` drivers |
| `ledger/` | `vendor/cardano-ledger/eras/*/impl/golden` | `cborAnnGoldenSpec` (`tx.cbor`), `goldenJsonPParams*Spec`, `GoldenTranslation` (Alonzo, Babbage, Conway; the Dijkstra `translations.cbor` is unread), Dijkstra `GoldenSpec` (`hashtx.hex`) |
| `ledger-binary/` | `vendor/cardano-ledger/libs/cardano-ledger-binary/golden` | ledger-binary `GoldenSpec` (Leios PV12/PV13) |
| `vrf/` | `vendor/cardano-base/cardano-crypto-praos/test_vectors` | `Test.Crypto.VRF` (`checkVer03TestVector`, `checkVer13TestVector`) |
| `bls/` | `vendor/cardano-base/cardano-crypto-class/bls12-381-test-vectors/test_vectors` | `Test.Crypto.EllipticCurve` |
| `byron-ledger/` | `vendor/cardano-ledger/eras/byron/ledger/impl/golden` | `goldenTestCBOR` (hex dump round-trip), `deprecatedGoldenDecode`, `goldenTestCanonicalJSONDec`, from `testlib/Test/Cardano/Chain/*/CBOR.hs` and `Genesis/Json.hs` |
| `byron-crypto/` | `vendor/cardano-ledger/eras/byron/crypto/golden` | `goldenTestCBOR`, `deprecatedGoldenDecode`, `goldenTestJSONDec`, from `testlib/Test/Cardano/Crypto/{CBOR,Json}.hs` |
| `alonzo-suite/` | `vendor/cardano-ledger/eras/alonzo/test-suite/golden` | `Test.Cardano.Ledger.Alonzo.Golden` (`Alonzo/Golden.hs:181-268`): `cborAnnGoldenSpec` of the example block, `aesonGoldenSpec`/`itGoldenToJSON`, the mainnet Alonzo genesis decode, the node-issue-4228 block's min fee |
| `ledger-api/` | `vendor/cardano-ledger/libs/cardano-ledger-api/golden` | `Test.Cardano.Ledger.Api.State.QuerySpec` (`QuerySpec.hs:92-151`): `cborGoldenSpec` at `eraProtVerHigh` and `itGoldenToJSON` per era and query |
| `shelley-suite/` | `vendor/cardano-ledger/eras/shelley/test-suite/test/Golden` | `goldenTestJSON` of `ShelleyGenesis` (`Shelley/Serialisation/Golden/Genesis.hs:51-64`) |
| `cardano-binary/` | `vendor/cardano-base/cardano-binary/test/golden` | none: no cardano-base test reads these files at the pin |

The last six roots were added by M7.0.4b (228 files). The Byron ones are
DEFER-LOW with the Byron ledger (`m7.4.27-byron-ledger-pbft`), the Dijkstra
query goldens are on the 11.3 watch list. Fifteen Byron files, the five
cardano-binary files and the Dijkstra `translations.cbor` (of m7.0.4's
`ledger/` root) are `unread`, and skipped: twelve Byron ledger files are
in `cardano-ledger-byron.cabal`'s `data-files` but no test names them; the
three `ProtocolMagic{0,1,2}_Legacy_HasNetworkMagic` lost their reader in
cardano-ledger d1674af7de (2019); no cardano-base source or `.cabal` file
names the five `TestSimpleIndexed*`; Dijkstra has no `GoldenTranslation`
(only Alonzo, Babbage and Conway do), so its `translations.cbor` is covered
by the `golden/*.cbor` `data-files` glob only. Each skip gives its own reason
(`UNREAD` in `golden.py`). Not in the corpus: Plutus' own goldens
(`vendor/plutus/**/golden`: compiler, pretty-printer and type-checker
outputs, the flat `encoding-stability` and the crypto hash-parity goldens;
the Plutus conformance corpus runs separately, see below), cardano-testnet's CLI goldens,
the consensus tracing golden (`vendor/ouroboros-consensus/golden/tracing`) and
the second checkouts (`vendor/cardano-ledger-protocol`, `vendor/cardano-base-leios`),
which duplicate the files above.

### Plutus conformance corpus

The plutus 1.71.0.0 conformance corpus
(`vendor/plutus/plutus-conformance/test-cases/uplc/evaluation`, the plutus
cardano-node 11.2.4 links) is not a codec golden, so it has its own runner:
`packages/vibe-cardano/tests/plutus/conformance/test_conformance_1_71.py`
(markers `golden`, `conformance`). It runs every case through the uplc fork's
CEK machine the way plutus-conformance's `haskell/Spec.hs` runs Haskell's:
at builtin semantics variant G with cost model E
(`defaultCostModelParamsForTesting`), in counting mode, once from the `.uplc`
text and once from the `.flat` bytes, comparing the result with
`.uplc.expected` or `.flat.expected` (alpha-equivalence, failure markers
exactly) and the budget with `.budget.expected` (the printed text exactly).
A fifth tier checks that the flat encoder reproduces Haskell's `.flat` and
`.flat.expected` bytes. Haskell's runner lists no expected failures
(`failingEvaluationTests = []`, `failingBudgetTests = []`), and neither does
vibe-node: there are no skips and no divergence-registry entries for it.

### Decode-only goldens that check less than Haskell

A `decode` case passes when vibe decodes the file. For five kinds (six files)
the Haskell test does more: it compares the decoded value with an example,
or computes the minimum fee from it. Each is recorded as a gap, to deepen
later (Elder's decision, 2026-12-23). The two genesis kinds have been
deepened (M7.4.18): their adapter compares the decoded value with the ported
Haskell example (`tests/conformance/genesis_examples.py`), as Haskell does, and
both pass. The other four files are strict xfails (`MissingCodecError`), so
nothing passes on the weaker check.

| Kind | Files | Haskell also checks | Gap |
|------|------:|---------------------|-----|
| `byron-ledger/json-genesis` | 1 | `== exampleGenesisData0`, the `RequiresMagic` default (`Chain/Genesis/Json.hs:63-71`) | [Byron legacy genesis](../specs/gap-analysis.md#conformance-the-byron-legacy-genesis-golden-is-decoded-but-not-compared-with-the-haskell-example) |
| `byron-crypto/json` | 2 | `== exampleProtocolMagic3/4`, the legacy `NMMustBe*` mapping (`Crypto/Json.hs:20-33`) | [Byron legacy ProtocolMagic](../specs/gap-analysis.md#conformance-the-byron-legacy-protocolmagic-goldens-are-decoded-but-not-compared-with-the-haskell-examples) |
| `alonzo-suite/genesis-json` | 1 | `== Right expectedGenesis` (`Alonzo/Golden.hs:222-228`) | none: compared with the ported `expectedGenesis` (M7.4.18) |
| `alonzo-suite/min-fee-block` | 1 | `alonzoMinFeeTx` of the first transaction `== 1006053` (`Alonzo/Golden.hs:230-268`) | [node-issue-4228 min fee](../specs/gap-analysis.md#conformance-the-alonzo-node-issue-4228-block-is-decoded-but-its-minimum-fee-is-not-checked) |
| `shelley-suite/genesis-json` | 1 | decoded file `@?=` the decoded JSON of `exampleShelleyGenesis` (`Serialisation/Golden/Genesis.hs:51-64`) | none: compared with the ported `exampleShelleyGenesis` (M7.4.18) |

The other decode-only checks match Haskell's: `ledger/pparams-json`
(`goldenJsonPParamsSpec` decodes and forces the value, JSON.hs:70-76) and the
27 Byron `deprecatedGoldenDecode` files (a `drop*` decoder compared with
`Right ()`, Vintage/Helpers/GoldenRoundTrip.hs:177-182). `DECODE_GAPS` in
`golden.py` holds the split, and `test_check_modes.py` re-derives it from the
Haskell sources.

One `round-trip` kind checks less than Haskell in the same way (found in the
M7.0.4b review): the Haskell translation test never re-encodes
`translations.cbor`; it decodes each instance, recomputes the TxInfo and
compares it with the stored one. `CHECK_GAPS` adds it to `DECODE_GAPS`. Since
M7.5.9b the Conway file runs the same recompute (adapter
`golden_adapters/plutus.py`: all 100 instances' TxInfo `toData` bytes equal
Haskell's); Alonzo and Babbage are still strict xfails, so the gap stays.

| Kind | Files | Haskell also checks | Gap |
|------|------:|---------------------|-----|
| `ledger/translations` | 3 | `mkPlutusTxInfo` of each instance `==` its stored `VersionedTxInfo` (`Alonzo/Translation/Golden.hs:46-81`) | [translations TxInfo](../specs/gap-analysis.md#conformance-the-ledger-translations-goldens-are-round-tripped-but-the-txinfo-is-not-recomputed) |

Many other `round-trip` kinds check less than Haskell in one more way
(Elder's decision, 2026-12-23): their Haskell helper also asserts that the
decoded value equals the Haskell example, and vibe has no example to compare
with, so it compares bytes only. One gap covers all of them,
[round-trip decoded value](../specs/gap-analysis.md#conformance-round-trip-goldens-are-re-encoded-but-the-decoded-value-is-not-compared-with-the-haskell-example)
(`VALUE_GAP_KINDS` and `check_gap` in `golden.py`). Four of these files pass
today (the Leios committee and seat goldens), on the weaker check.

| Kind | Affected files | Haskell helper and value check |
|------|---------------:|--------------------------------|
| `byron-ledger/{common,delegation,slotting,update,utxo}` | 56 | cardano-base `goldenTestCBOR`: `fmap decode target === Just (Right x)` (`cardano-binary/testlib/.../GoldenRoundTrip.hs:139-153`) |
| `byron-ledger/{block,mempoolpayload}`, `byron-crypto/cbor` | 18 of 27 | ledger-binary Vintage `goldenTestCBOR`, `goldenTestCBORExplicit` (the block `Header`) and the local `filledInGoldenTestCBOR` (a second read of each mempool payload, `Chain/MempoolPayload/CBOR.hs:66-84`): the same check (`Vintage/Helpers/GoldenRoundTrip.hs:111-155`); the other 9 are `decode` (`deprecatedGoldenDecode`) |
| `alonzo-suite/block`, `ledger/tx` | 8 | `cborAnnGoldenSpec`: `` tDecoded `shouldBe` t `` (`Binary/Golden.hs:204-225`, `RoundTrip.hs:254-264`) |
| `alonzo-suite/json` | 2 of 4 | `aesonGoldenSpec` (`ValidityInterval.json`, `IsValid.json`): `` produced `shouldBeExpr` expected `` (cardano-ledger-core `Ledger/Common.hs:224-257`); the other two are `itGoldenToJSON`, bytes only |
| `ledger-api/cbor`, `ledger-binary/Leios{Cert,Committee,Seat}` | 54 | `cborGoldenSpec`: `` tDecoded `shouldBe` t `` (`Binary/Golden.hs:179-200`, `RoundTrip.hs:214-246`) |

Not affected, because their Haskell helper compares bytes or text only: every
consensus kind (`cardano/`, `shelley/`, `byron/`: `goldenTestCBOR`, consensus
`Golden.hs:93-192`, no decoder; its `cddlTestCase` on the `cardano` N2N `Block`,
`Header`, `GenTx` and `GenTxId` goldens is mirrored by the CDDL lane), `ledger-api/json` and the other two
`alonzo-suite/json` files (`itGoldenToJSON`, `Ledger/Common.hs:212-221`), and
`ledger/pparams-update-json` (`goldenJsonPParamsUpdateSpec`, `Core/JSON.hs:78-87`).
`test_check_modes.py` re-derives the affected set from the vendored Haskell
helpers.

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
   XPASS failure: delete its entry from your system's registry file. A case
   that now fails with a different exception than its entry's `raises` (for
   example a byte mismatch `GoldenCheckError` where it said
   `MissingCodecError`) is a FAILED: fix it, or update the entry's `raises`
   and note.
3. `uv run python -m vibe.tools.conformance.golden` prints this table in the
   terminal.

See the [Testing Guide](../reference/testing.md#golden-corpus-lane) for the
lane itself.
