# Throwaway keys of the re-signing test chain

**These keys are throwaway test keys. They control nothing.** They are the
three stake pools of a private 104-block Conway test chain
(`../chain.json`), which `infra/devnet/scripts/block_chain.py --keep-keys`
made with `cardano-testnet create-env` and db-synthesizer in the pinned
devnet-init image. No network runs that chain: its genesis, its pools and
its funds exist only in this folder and `../env/`. The keys are not used by
the devnet, preview, preprod or mainnet, or by any deployment.

Each `poolN/` folder is what cardano-cli wrote for one pool:

| File | What it is |
|---|---|
| `cold.skey`, `cold.vkey` | the pool's cold (operator) key pair |
| `kes.skey`, `kes.vkey` | its KES key pair (KES period 0) |
| `vrf.skey`, `vrf.vkey` | its VRF key pair |
| `opcert.cert`, `opcert.counter` | its operational certificate and counter |

## Why they are committed

The re-signed header mutations (M7.0.11c; "Re-signed header mutations" in
`docs/reference/testing.md` and `infra/ledger-oracle/README.md`) change one
header field and then sign the header again, so the mutant carries a valid
signature and only the changed field can be wrong. `vibe.tools.conformance.resign`
does that with these keys, through vibe's port of the forge:

* the KES signature over the header body, with `kes.skey` moved to the slot's
  KES period;
* the VRF proof of the slot (`mkInputVRF slot eta0`), with `vrf.skey`;
* a new operational certificate signed by `cold.skey` when a mutation changes
  the opcert's counter or start period.

The strict control re-signs every block with no change and requires its
original bytes back (104 of 104). That control, and the regeneration of the
frozen mutants that Haskell's verdicts are recorded against, can be rerun from
a clone only with the keys. `create-env` makes random keys, so they cannot be
regenerated to match this chain.

Elder Millenial ruled on 2026-12-28 that these keys are committed. A test
(`tests/conformance/test_signing_keys.py`) refuses any tracked signing key
outside an explicit allowlist: this folder's nine `.skey` files and one
throwaway KES key fixture of the crypto tests. A key anywhere else fails the
suite.
