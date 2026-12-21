# cardano-cli test fixtures

Throwaway credentials generated with the cardano-cli of the cardano-node 11.2.4
release (`cardano-cli 11.7.0.0`). None of them was ever registered on any
network, and none controls any value. They are committed so the crypto code is
checked against files the Haskell tools wrote, not against our own output.

| File | Command | Used for |
|------|---------|----------|
| `throwaway.kes.{skey,vkey}` | `node key-gen-KES` | Sum6KES sign-key layout, derived vk, sign/verify at every period |
| `other.kes.vkey` | `node key-gen-KES` | a KES key that does not match the opcert |
| `cold.vkey` | `node key-gen` | the cold key that signed both opcerts |
| `throwaway.opcert` | `node issue-op-cert --kes-verification-key-file throwaway.kes.vkey --operational-certificate-issue-counter-file cold.counter --kes-period 7` | opcert decoding and the cold signature (counter 0) |
| `throwaway2.opcert` | same, `--kes-period 9` | the counter increments to 1 |
| `throwaway.vrf.vkey` | `node key-gen-VRF` | VRF verification-key file decoding |
| `throwaway.vrf.hash` | `node key-hash-VRF --verification-key-file throwaway.vrf.vkey` | `hash_vrf_vkey` |

No cold or VRF signing key is committed: the opcerts, `cold.vkey` and the VRF
verification key are public data. The VRF sign-key layout (seed ‖ vk) is
covered by cardano-base's `vrf_ver03` vectors. The one signing key here,
`throwaway.kes.skey`, is committed on purpose. The Sum6KES byte layout can only
be checked against a sign-key file that Haskell wrote.
