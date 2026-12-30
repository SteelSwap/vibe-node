# cardano-cli test fixtures

Throwaway credentials written by cardano-cli. All but the KES key pair were
generated with the cardano-cli of the cardano-node 11.2.4 release
(`cardano-cli 11.7.0.0`). `throwaway.kes.{skey,vkey}` are older (an earlier
cardano-cli `node key-gen-KES`, kept from the previous KES fixture); the 11.2.4
cardano-cli reads that sign key, and `key verification-key --signing-key-file
throwaway.kes.skey` derives the key in `throwaway.kes.vkey` (the same `cborHex`;
it writes the envelope's description as `""`, key-gen-KES as `"KES Verification
Key"`), which it also used when issuing both opcerts. `credentials.meta.json`
records the pinned toolbox build that wrote the other six files. `meta.json`
ties `throwaway.kes.vkey` to the pinned build that re-derives it, on the type
and `cborHex` (the fields Haskell's `deserialiseFromTextEnvelope` reads; the
description is not read). `throwaway.kes.skey` is a declared input, random key
material that no build can re-derive (M7.1.2b). None of them was ever registered on any network, and
none controls any value. They are committed so the crypto code is
checked against files the Haskell tools wrote, not against our own output.

| File | Command | Used for |
|------|---------|----------|
| `throwaway.kes.{skey,vkey}` | `node key-gen-KES` (earlier cardano-cli; re-read by 11.2.4) | Sum6KES sign-key layout, derived vk, sign/verify at every period |
| `other.kes.vkey` | `node key-gen-KES` | a KES key that does not match the opcert |
| `cold.vkey` | `node key-gen` | the cold key that signed both opcerts |
| `throwaway.opcert` | `node issue-op-cert --kes-verification-key-file throwaway.kes.vkey --operational-certificate-issue-counter-file cold.counter --kes-period 7` | opcert decoding and the cold signature (counter 0) |
| `throwaway2.opcert` | same, `--kes-period 9` | the counter increments to 1 |
| `throwaway.vrf.vkey` | `node key-gen-VRF` | VRF verification-key file decoding |
| `throwaway.vrf.hash` | `node key-hash-VRF --verification-key-file throwaway.vrf.vkey` | `hash_vrf_vkey` |
| `opcert-indefinite-bytes.verdicts.json` | `latest query kes-period-info --op-cert-file` on `throwaway.opcert` with chunked byte strings, recorded from the pinned oracle toolbox image (see the file's `command` and `how_to_read`) | cardano-cli's verdict, error and offset for indefinite-length byte strings in an opcert |

No cold or VRF signing key is committed: the opcerts, `cold.vkey` and the VRF
verification key are public data. The VRF sign-key layout (seed ‖ vk) is
covered by cardano-base's `vrf_ver03` vectors. The one signing key here,
`throwaway.kes.skey`, is committed on purpose. The Sum6KES byte layout can only
be checked against a sign-key file that Haskell wrote.
