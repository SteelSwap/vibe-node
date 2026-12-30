# Crafted-header injector: first run (M7.3.8, M7.3.9b(b))

The smoke run of `infra/devnet/scripts/battery_steps/injector.sh` (see
`infra/devnet/README.md`, "Crafted-header injector"), every case of
`tests/conformance/vectors/injector/cases.json`, on the second devnet host
through `devnet-run` (long slot) at commit `5cb13c6a`, 2026-12-29
06:15-06:17 UTC. Images: the Haskell victim is cardano-node 11.2.4 of the
pinned `vibe-node/haskell-oracle:11.2.4`
(`sha256:9ae7695cdc02f06492f741f7768451dbe5f8ea52e09b87287a12d65cac63ef38`)
inside the toolbox image `vibe-devnet-init:11.2.4` (that image plus
python3; its ID was not recorded by this run, which is why the step now
writes `images.json`).

Result: **21 pass, 0 fail, 0 void** (`summary.json`, step exit 0). Each
case ran against its own fresh victim; the whole battery took 2 min 9 s.

| Case | Haskell's answer (victim log) | Victim's tip |
|---|---|---|
| `control` | adopted | block 5 (the served tip) |
| `rs_pv_minor`, `rs_ocert_n1` | adopted (re-signed, new hashes) | block 5' |
| `rs_block_no` | `HeaderEnvelopeError (UnexpectedBlockNo (BlockNo 5) (BlockNo 1005))` | block 4 |
| `rs_slot_parent` | `UnexpectedSlotNo` | block 4 |
| `rs_prev_hash` | `UnexpectedPrevHash` | block 4 |
| `rs_header_size` | `HeaderSizeTooLarge` | block 4 |
| `rs_block_size` | `BlockSizeTooLarge` | block 4 |
| `body_swap`, `rs_body_hash` | `BlockFetchProtocolFailureInvalidBody` (the block was fetched) | block 4 |
| `rs_body_size` | `WrongBlockBodySizeBBODY` (fetched, then the ledger) | block 4 |
| `kes_sig_truncated` | chain-sync codec `DeserialiseFailure 856 "SigKES (SumKES ...` | block 4 |
| `rs_vrf_output_foreign`, `rs_slot_stale_vrf` | `VRFKeyBadProof` | block 4 |
| `rs_ocert_n2` | `CounterOverIncrementedOCERT` | block 4 |
| `ocert_counter_minus1` | `CounterTooSmallOCERT` (block 4 with counter + 1 adopted first) | block 4' |
| `rs_vrf_key_unregistered`, `rs_vrf_vk_other` | `VRFKeyWrongVRFKey` | block 4 |
| `rs_ocert_unsigned` | `InvalidSignatureOCERT` | block 4 |
| `rs_ocert_period` | `KESBeforeStartOCERT` | block 4 |
| `rs_issuer_unregistered` | `NoCounterForKeyHashOCERT` | block 4 |

No header-level mutant was fetched (`invalid_block_fetched` false in each
`result.json`); the three body cases were. This is the injector's smoke, not
the judged N5 run (window 9), and it has a Haskell victim only: vibe's
verdicts on the same cases come with the vibe victim (PC-C, after C2).
`victim.log` and `events.jsonl` stayed on the host.
