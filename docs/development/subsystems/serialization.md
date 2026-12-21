# CBOR / Serialization

## Overview
Binary encoding and decoding for blocks, transactions, headers, and protocol messages using CBOR. Each era has its own CDDL schema defining the wire format. The Haskell node, not the CDDL, is the oracle: where they differ (version-gated decoders, duplicate-key rules, set tags) we follow the Haskell decoder for the protocol version in force.

Two rules shape every type in this subsystem:

- **Hashes are over original bytes.** A transaction id, a header hash, a script integrity hash and an auxiliary-data hash are Blake2b-256 of the bytes the value was decoded from, never of a re-encoding. The Haskell node keeps these bytes in `MemoBytes`; vibe does the same.
- **Decoding is version-indexed.** The same bytes can decode differently (or fail) depending on the protocol version the decoder runs at. Blocks and transactions on disk and on the wire are decoded at their era's lowest protocol version (`eraProtVerLow`: Conway is 9), not at the chain's current one.

## Governing Specs
| Spec Source | Key Sections |
|-------------|-------------|
| CDDL schemas per era (byron.cddl, shelley.cddl, etc.) | See [specs index](../../specs/index.md) |

## Haskell Package Structure
`libs/cardano-ledger-binary` (version-indexed decoder, `Annotator`, `MemoBytes`), `libs/cardano-ledger-core` (credentials, addresses, `TxIn`, keys), the era packages (`eras/<era>/impl`, one per era holding types and codecs), `libs/cardano-protocol` (Praos headers and operational certificates), `cardano-crypto-class` / `cardano-crypto-praos` (DSIGN, KES, VRF), and in ouroboros-consensus the hard-fork-combinator serialisation (`NS` envelopes, CBOR-in-CBOR, `SerialiseHFC` for `CardanoEras`).

## Module Decomposition

The M7 rework (rework plan, `docs/development/rework-plan.md`, §2.2) splits the subsystem along the Haskell package lines. Each path below is a *contract module*: it carries `__haskell_api__`, imports only the standard library and other contracts, and its stubs are filled in place by the module named in the stub.

```mermaid
flowchart TD
    subgraph binary["binary (cardano-ledger-binary)"]
        dec["decoding.py<br/>Cardano.Ledger.Binary.Decoding"]
        memo["memo_bytes.py<br/>Cardano.Ledger.MemoBytes"]
    end
    subgraph crypto["crypto (cardano-crypto-class / -praos)"]
        dsign["dsign.py<br/>Cardano.Crypto.DSIGN.Class"]
        kes["kes.py<br/>Cardano.Crypto.KES.Class"]
        vrf["vrf.py<br/>Cardano.Crypto.VRF.Class"]
    end
    subgraph core["ledger/core (cardano-ledger-core)"]
        keys["keys.py<br/>Cardano.Ledger.Keys"]
        cred["credential.py<br/>Cardano.Ledger.Credential"]
        addr["address.py<br/>Cardano.Ledger.Address"]
        txin["tx_in.py<br/>Cardano.Ledger.TxIn"]
    end
    subgraph conway["ledger/eras/conway (cardano-ledger-conway)"]
        gov["governance/procedures.py"]
        cert["tx_cert.py"]
        out["tx_out.py (BabbageTxOut)"]
        body["tx_body.py"]
        wits["tx_wits.py (AlonzoTxWits)"]
        tx["tx.py (AlonzoTx)"]
    end
    subgraph protocol["protocol/praos (cardano-protocol)"]
        hdr["header.py<br/>Cardano.Protocol.Praos.BlockHeader"]
    end
    subgraph ser["serialization (ouroboros-consensus HFC)"]
        ns["ns.py<br/>NS envelope"]
        blk["cardano_block.py<br/>SerialiseHFC CardanoEras"]
        gentx["gentx.py<br/>GenTx / GenTxId"]
    end
    dec --> memo
    memo --> keys
    keys --> cred --> addr
    memo --> txin
    addr --> gov --> cert
    addr --> out
    cert --> body
    out --> body
    gov --> body
    keys --> wits
    body --> tx
    wits --> tx
    vrf --> hdr
    memo --> hdr
    txin --> gentx
    dec --> ns
    dec --> blk
```

| Contract | Haskell module (11.2.4 pins) | Filled by |
|---|---|---|
| `binary/decoding.py` | `Cardano.Ledger.Binary.Decoding` | 1.1 binary-decoder |
| `binary/memo_bytes.py` | `Cardano.Ledger.MemoBytes` | 1.3 memobytes-coders |
| `crypto/dsign.py` | `Cardano.Crypto.DSIGN.Class` (Ed25519) | 1.2 dsign-libsodium |
| `crypto/kes.py` | `Cardano.Crypto.KES.Class` (Sum6KES) | implemented; 1.2 moves its Ed25519 leaf onto `dsign` |
| `crypto/vrf.py` | `Cardano.Crypto.VRF.Class` (PraosVRF) | implemented (native extension, loaded on first use); 1.2 fills the new stubs |
| `ledger/core/{keys,credential,address,tx_in}.py` | `Cardano.Ledger.{Keys,Credential,Address,TxIn}` | 1.4 ledger-core-types |
| `protocol/praos/header.py` | `Cardano.Protocol.Praos.BlockHeader`, `Cardano.Protocol.TPraos.OCert` | 1.5 shelley-headers |
| `serialization/{ns,cardano_block}.py` | `O.C.HardFork.Combinator.AcrossEras`, `O.C.Cardano.Node` (`SerialiseHFC`) | 1.7 cardano-envelope-codecs |
| `ledger/eras/conway/tx_out.py` | `Cardano.Ledger.Babbage.TxOut` | 1.8 value-txout |
| `ledger/eras/conway/{tx_cert,governance/procedures}.py` | `Cardano.Ledger.Conway.{TxCert,Governance.Procedures}` | 1.9 certs-governance |
| `ledger/eras/conway/tx_wits.py` | `Cardano.Ledger.Alonzo.TxWits` | 1.10 txwits-script-integrity |
| `ledger/eras/conway/{tx_body,tx}.py` | `Cardano.Ledger.Conway.TxBody`, `Cardano.Ledger.Alonzo.Tx` | 1.11 conway-tx |
| `serialization/gentx.py` | `O.C.Shelley.Ledger.Mempool` (`GenTx`) | 1.13 gentx-codecs |

Types owned by other systems appear in these contracts as plain placeholders (`int` for `Coin`, `SlotNo`, `EpochNo` and the network id; `(major, minor)` for `ProtVer`; `object` for `PParamsUpdate`, `StakePoolParams`, `MaryValue`, `Datum`, `Script` and the era blocks) until their owners' contracts merge; each placeholder's docstring names the eventual type and owner.

### Three block encodings

| Where | Encoding | Haskell |
|---|---|---|
| ImmutableDB / VolatileDB | `[tag, era_block]`, tag 0 = Byron EBB, 1 = Byron, 2 = Shelley ... 7 = Conway, 8 = Dijkstra | `encodeDiskHfcBlock` / `decodeDiskHfcBlock` |
| Block-fetch (N2N), local chain-sync (N2C) | the disk encoding wrapped in CBOR-in-CBOR (tag 24) | `wrapCBORinCBOR (encodeDiskHfcBlock ccfg)` |
| Chain-sync headers, tx-submission (N2N and N2C) | `NS`: `[era_index, payload]`, 0 = Byron ... 6 = Conway, 7 = Dijkstra; Shelley-based headers and transactions are CBOR-in-CBOR inside | `encodeNS` via `dispatchEncoder` |

The legacy `serialization/block.py` and `serialization/transaction.py` decoders stay until module 1.14 (legacy-serialization-removal) deletes them; new code imports the contracts above.

## Test Strategy
Every codec is checked against bytes the Haskell node produced or accepted (the golden corpus and the oracle toolbox of the conformance system), never against a vibe round-trip alone. The contract layer itself is checked by `tests/contracts/test_api_layering.py`: each planned contract path must exist, carry `__haskell_api__` and import only the standard library and other contracts.

## Phase Assignment
**Implementation Phase:** M7.1 (serialization + crypto system of the rework plan)
