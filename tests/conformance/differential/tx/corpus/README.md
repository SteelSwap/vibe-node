# M7.4.21 gate corpus (11.2.4 `applyTx` at PV 10 and PV 11)

Frozen by `python -m vibe.tools.conformance.tx_corpus --freeze` from a pinned
ledger-oracle image; `--check` recomputes every file and compares bytes. The
module docstrings of `vibe.tools.conformance.tx_corpus` (states, families,
file formats) and `vibe.tools.conformance.tx_corpus_gen` (the seeded kinds and
the Haskell rules they aim at) are the documentation; `corpus.meta.json` is the
provenance (image ID, states, seed, generator version and source hashes,
counts per protocol version, class and kind, the `ApplyTxError` constructors
seen, the PV 10 / PV 11 differences).

| File | Contents |
|---|---|
| `cases.jsonl.gz` | one row per transaction: `n`, `family` (`corpus`, `corpus_mutation`, `generated`), `cls`, `kind`, `index`, `base_n`, `cbor` |
| `pv10/verdicts.jsonl.gz`, `pv11/verdicts.jsonl.gz` | per `n`: `stage`, `mempool_stage`, `txid`, `err` (the era-local `ApplyTxError` CBOR), `classes`, `text` (Haskell's `show`), `gentx_decodes`, `post_nes_sha256` (for `tx_corpus.post_state_rows`: the first three accepted cases of each kind and the end of the threaded devnet corpus, the SHA-256 of Haskell's `NewEpochState` after `applyTx`; else null) |
| `pv10/pre.nes.cbor.gz`, `pv11/pre.nes.cbor.gz` | the ticked `NewEpochState` (slot 1350) each state's cases are judged against |

The gate test is `tests/conformance/differential/tx/test_tx_corpus.py::test_vibe_matches_haskell`:
vibe's library `MEMPOOL` gives Haskell's stage, TxId and `ApplyTxError` bytes on
every case that reaches `applyTx`, at both versions; the 15
`tx_corpus.PHASE2_KINDS` (PlutusV3 spends, m7.4.9b's phase 2) are judged one kind at a
time in `test_phase2_kinds_wait_on_m7_4_9b`. `test_vibe_post_state_matches_haskell`
requires Haskell's post-`applyTx` state, byte for byte, wherever `post_nes_sha256` is
frozen. `test_vibe_reapply_matches_haskell`
and `test_vibe_reapply_rethreads_the_devnet_corpus` check `reapplyValidatedTx` and
`reapplyTx` against the same verdicts.

Through the consensus mempool instance (m7.8.9b),
`tests/conformance/differential/tx/test_tx_corpus_consensus.py` runs every decodable
case in `pureTryAddTx`'s step order (`txMeasurePhase1`, `applyMempoolDiffs` of the
transaction's keys, `txMeasurePhase2`, `applyTx`) with
`vibe.tools.conformance.tx_corpus_consensus.ConsensusSink`, so the 120 `txMeasure`
cases per PV are judged too; the Plutus kinds must fail closed (`MempoolFailClosed`).

| File | Contents |
|---|---|
| `do_not_intervene.jsonl.gz` | per PV and `n`: the oracle's `apply_tx` with `intervene: false` (a peer's transaction, `applyAlonzoBasedTx`) on the 90 decodable cases whose is-valid flag is `False`, against the state their `Intervene` verdict was judged on; same fields as the verdicts |
| `do_not_intervene.meta.json` | its provenance (image ID, the corpus meta it belongs to, the file's hash); frozen by `python -m vibe.tools.conformance.tx_corpus_consensus --freeze-do-not-intervene` |

## Generator version 3: pending its freeze (`pending/`)

`tx_corpus_gen` is at generator version 3 (m7.4.21d, the conformance audit's G2 and G7
rows and C-04); the frozen corpus is still version 2. Version 3 appends 810 cases in 24
kinds and one setup transaction after the 11,105 frozen rows, which keep their bytes and
their numbers; the planted outputs and the ticked states (`pv<N>/pre.nes.cbor.gz`) do not
change, so the sets built on them (scripts-needed, scripts-provided, utxo-order) keep
theirs.

| File | Contents |
|---|---|
| `pending/cases.jsonl.gz` | the new rows, numbered after the frozen ones, the same fields as `cases.jsonl.gz` and, on the cases judged on the setup state, `"state": "setup"`. **No verdict**: Haskell's come from the freeze |
| `pending/manifest.json` | the new kinds (class, count, state, what the bytes do), the setup transaction (TxId, inputs, outputs, script accounts), the frozen pre-states' hashes, the freeze image and commands |

The kinds: an unsigned tag-7 registration, unsigned DRep, committee and SPO voters (alone
and one or two of three), a pool owner who does not sign; PlutusV1/V2/V3-locked outputs
spent with and without their datum, V1/V2 and V3 outputs without a datum; well-formed,
malformed, PV 11-only and edge Plutus scripts in an output, in a collateral return and in
the auxiliary data; zero withdrawals from a native-script and a PlutusV3-script stake
account (the redeemer at Haskell's `Ord AccountAddress` index, or at the map's wire
position); a guardrails policy without its script. The kinds spending a Plutus-locked
output or withdrawing from a script account are judged on the state the setup
transaction leaves (it creates those outputs and registers the two script accounts with
tag-0 certificates); the setup row itself is judged on the tick like any case.

The freeze (on the devnet host, the pinned image): `python -m vibe.tools.conformance.tx_corpus --freeze`
judges exactly the committed pending bytes (it refuses otherwise), writes every file and
removes `pending/`; then `python -m vibe.tools.conformance.tx_corpus_consensus
--freeze-do-not-intervene` (its meta names this meta's hash). Until then
`test_tx_corpus_pending.py` checks that `pending/` is the generator's, byte for byte, and
what each kind's bytes are; `--check-pending` does the same without pytest.

Held off (each also named in the module docstring that owns it):

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| the bytes of `plutus_extra_redeemer`, one of the 15 `tx_corpus.PHASE2_KINDS` (20 of the 430 PlutusV3 cases per PV). m7.4.9b's phase 2 gives Haskell's verdict on all 430 at both versions and its bytes on the other 410; these 20 hold one `BadTranslation` payload whose `EncCBOR (ConwayContextError)` (TxInfo.hs:244-268) is not ported (finding PLU-1) | M7.8.10 (N2C `ApplyTxErr`) | VNODE-531 | `test_tx_corpus.py::test_phase2_kinds_wait_on_m7_4_9b`; 2 strict xfails in `tests/conformance/divergences/ledger-tx.toml`; meanwhile `test_plutus_extra_redeemer_is_haskells_but_the_payload` checks the verdict, the TxId and every other byte | `eras/conway/tx_info.encode_conway_context_error` is ported |
| the N2C sink over the corpus (the mempool's own steps, `txMeasurePhase1`/`2`, are judged since m7.8.9b: below) | M7.8.10 (lane S8) | VNODE-573 | `tx_corpus` module docstring | the LocalTxSubmission server lands |
| a PV 11 state from an enacted `HardForkInitiation` on the devnet (the corpus's PV 11 state is the PV 10 state edited as `HARDFORK` edits it) | m7.4.21 follow-up, devnet lane | none filed | `tx_corpus` module docstring | a devnet run that ratifies and enacts a hard fork to 11.0 is captured |
| Plutus beyond one always-succeeding PlutusV3 script (failing scripts, V1/V2, datums) | M7.5.10 phase-2 battery (lane S5) | VNODE-571 | `tx_corpus_gen` module docstring | M7.5.10's cases merge into this corpus's base |
| ~~registering the meta with the M7.0.15 evidence gate~~ *Done 2026-12-28:* the corpus is a `provenance.RECORDED_ROOTS` entry, so the gate checks that `corpus.meta.json` names the pinned image and every file | M7.0.15 (lane S0) | M7.0.15 card | this table | done |
