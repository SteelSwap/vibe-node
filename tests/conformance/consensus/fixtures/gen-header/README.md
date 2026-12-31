# gen-header fixtures (recorded dev-build output)

Small recorded outputs of Haskell's `gen-header` (ouroboros-consensus 5.5.0.0,
`infra/ledger-oracle/README.md`, "Header generator (gen-header)"), for the
Docker-free parser tests in `../../test_genheader_client.py`. They are parser
fixtures, not frozen vectors: they were recorded with the m7.0.10c dev build of the
ledger-oracle image (`sha256:59d9f3e58ef8d1f96caeeede332b91ef8be042ece4642764f1f981ed361ee037`,
not a pinned build), and nothing replays vibe's header validation against
them. `meta.json` ties them to the pinned m7.0.10c build
(`sha256:df7a7c36640bea8bfbce62bd99dfcbe5a438bc6d17900999382a878e7672db20`):
the two dev builds and the pinned build share the `gen-header`,
`gen-header-seeded`, `versions.json` and library layers by diff ID, and the
pinned build gives `versions.json`, `generate-seeded.json`, `validate.txt` and
`tampered-validate.txt` back byte for byte (M7.0.10f, 2026-12-29).

| File | Command |
|---|---|
| `generate.json` | `gen-header generate --count 8` (one draw that has `NoMutation`, `MutateKESKey`, a counter mutation and not every constructor) |
| `validate.txt` | `gen-header validate < generate.json` |
| `tampered.json` | three samples from `generate.json`: a `NoMutation` header with its last byte (in the KES signature) flipped, a `MutateKESKey` sample relabelled `NoMutation`, a `NoMutation` sample relabelled `MutateColdKey` |
| `tampered-validate.txt` | `gen-header validate < tampered.json`: both `Invalid` forms, Haskell's `show` of a `PraosValidationErr` and of "Expected error ... but validation succeeded" |
| `versions.json` | `cat /usr/local/share/gen-header/versions.json` from the image |
| `generate-small-coeff.json` | `gen-header generate --count 2`, a draw whose `activeSlotCoeff` is 3/100: aeson prints it `3.0e-2` |
| `active-slot-coeff.txt` | Haskell's text for every `activeSlotCoeff` `genActiveSlotCoeff` draws (n/100, n = 1..100), from 1,500 `generate --count 1` draws |
| `generate-seeded.json` | `gen-header-seeded --seed 1 --count 8` (ours, Haskell's generator from a seed) from the `11.2.4-m7010c-dev2` build (`sha256:6dace1ff9ed67b2d28eefcd0e0eddc47233fcdf0a0cca4f6ed01e2d3d3e0d77d`, not pinned; the pinned build prints the same bytes). The live test requires every build of the same plan to print these bytes |

With a count of 8, QuickCheck's size is 8, so slots, block numbers and key
bytes are small; the vector generator uses batches of 100.
