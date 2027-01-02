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
cases per PV are judged too; since M7.4.9b the Plutus kinds give Haskell's verdicts there
as well.

| File | Contents |
|---|---|
| `do_not_intervene.jsonl.gz` | per PV and `n`: the oracle's `apply_tx` with `intervene: false` (a peer's transaction, `applyAlonzoBasedTx`) on the 90 decodable cases whose is-valid flag is `False`, against the state their `Intervene` verdict was judged on; same fields as the verdicts |
| `do_not_intervene.meta.json` | its provenance (image ID, the corpus meta it belongs to, the file's hash); frozen by `python -m vibe.tools.conformance.tx_corpus_consensus --freeze-do-not-intervene` |

## Generator version 3 (M7.4.21d), frozen 2026-12-30

`tx_corpus_gen` version 3 (the conformance audit's G2 and G7 rows and C-04) appends 810
cases in 24 kinds and one setup transaction (family `setup`, kind `setup_v3`) after the
11,105 version-2 rows, which keep their bytes and their numbers; the planted outputs and
the ticked states (`pv<N>/pre.nes.cbor.gz`) do not change, so the sets built on them
(scripts-needed, scripts-provided, utxo-order) keep theirs. Rows with `"state": "setup"`
are judged on the state the setup transaction leaves (it creates twelve script-locked
outputs and registers the two script accounts with tag-0 certificates); the setup row
itself is judged on the tick like any case.

The kinds: an unsigned tag-7 registration, unsigned DRep, committee and SPO voters (alone
and one or two of three), a pool owner who does not sign; PlutusV1/V2/V3-locked outputs
spent with and without their datum, V1/V2 and V3 outputs without a datum; well-formed,
malformed, PV 11-only and edge Plutus scripts in an output, in a collateral return and in
the auxiliary data; zero withdrawals from a native-script and a PlutusV3-script stake
account (the redeemer at Haskell's `Ord AccountAddress` index, or at the map's wire
position); a guardrails policy without its script.

One freeze of the pinned e7 image (`sha256:b6c7702c35b4…`) on the devnet host judged all
11,916 rows at PV 10 and PV 11 (`corpus.meta.json`): the version-2 verdicts, error bytes,
post-state digests and pre-states came back byte-identical, and `--check` against the same
image found every file equal. Haskell accepts the setup transaction at both versions. It
refuses every case of the unsigned-witness kinds (`MissingVKeyWitnessesUTXOW`; three
committee and eleven SPO cases also `DisallowedVoters`), the missing datum
(`MissingRequiredDatums`), V1/V2 outputs without a datum (`UnspendableUTxONoDatumHash`),
malformed scripts in outputs and the collateral return (`MalformedReferenceScripts`) and in
the auxiliary data (`InvalidMetadata`), the missing native withdrawal and guardrails scripts
(`MissingScriptWitnessesUTXOW`) and the wire-index redeemer (`MissingRedeemers` and
`ExtraRedeemers`, inside `CollectErrors`) at both versions; it refuses the PV 11-only
builtins at PV 10 and accepts them at PV 11; the edge kinds go both ways.
`test_tx_corpus.py::test_the_version_3_kinds_reach_their_rules_in_haskells_answers` reads
those facts from the frozen answers, so a kind that stops reaching its rule fails CI.

vibe is compared with every one of these answers, strictly, on the paths the node uses:

* the library `MEMPOOL` (`test_vibe_matches_haskell`, `test_vibe_post_state_matches_haskell`,
  `test_vibe_reapply_matches_haskell`): stage, TxId, `ApplyTxError` bytes, the
  post-`applyTx` state where frozen;
* the Conway `LedgerSupportsMempool` instance (`test_tx_corpus_consensus.py`): stage,
  mempool step, TxId and bytes;
* the node's `MempoolImpl` add path (`test_cardano_mempool.py::test_mempool_matches_haskell`);
* the node's LocalTxSubmission server over that mempool
  (`test_cardano_mempool.py::test_n2c_server_matches_haskell_on_version_3`): the reply
  message, `MsgAcceptTx` or `MsgRejectTx` with Haskell's hard fork `ApplyTxErr` bytes, on
  all 811 version-3 rows at both versions.

All agree: no finding. `test_tx_corpus.py::test_the_g2_kinds_kill_a_needed_witness_mutant`
shows the gate has teeth on the missing-signature class: dropping one needed-witness source
(a tag-7 registration, a committee, DRep or SPO voter, a pool owner) from vibe's
`getConwayWitsVKeyNeeded` makes vibe differ from Haskell on every case of its kind.
`test_tx_corpus_v3.py` pins what each kind's bytes are and that they regenerate from the
seed.

A later generator version uses the same path: `--write-pending` writes `pending/` (the new
rows with no verdict and a manifest), `--check-pending` checks it without an oracle, and
`--freeze` judges exactly the committed pending bytes (it refuses otherwise), writes every
file and removes `pending/`; then `python -m vibe.tools.conformance.tx_corpus_consensus
--freeze-do-not-intervene` (its meta names this meta's hash).

Held off (each also named in the module docstring that owns it):

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| ~~the bytes of `plutus_extra_redeemer`, one of the 15 `tx_corpus.PHASE2_KINDS` (20 of the 430 PlutusV3 cases per PV). m7.4.9b's phase 2 gives Haskell's verdict on all 430 at both versions and its bytes on the other 410; these 20 hold one `BadTranslation` payload whose `EncCBOR (ConwayContextError)` (TxInfo.hs:244-268) is not ported (finding PLU-1)~~ *Done 2027-01-02 (M7.8.10c):* the encoder is ported and the 20 cases per PV give Haskell's bytes; the two strict xfails and the interim test are deleted | M7.8.10 (N2C `ApplyTxErr`) | VNODE-531 | `test_tx_corpus.py::test_phase2_kinds_wait_on_m7_4_9b`; 2 strict xfails in `tests/conformance/divergences/ledger-tx.toml`; meanwhile `test_plutus_extra_redeemer_is_haskells_but_the_payload` checks the verdict, the TxId and every other byte | `eras/conway/tx_info.encode_conway_context_error` is ported |
| the N2C sink over the whole corpus (the mempool's own steps, `txMeasurePhase1`/`2`, are judged since m7.8.9b: above). *Version-3 part done (M7.4.21d):* the node's LocalTxSubmission server gives Haskell's reply bytes on all 811 version-3 rows at both versions (`test_n2c_server_matches_haskell_on_version_3`); the 11,105 version-2 rows go through the same `MempoolImpl` add path without the server's framing, which one fresh connection per case would make several minutes of CI | M7.8.10 (lane S8) | VNODE-573 | `tx_corpus` module docstring | a cheaper in-process N2C run (one connection for many cases), or the post-C2 live N2C run of the corpus |
| a PV 11 state from an enacted `HardForkInitiation` on the devnet (the corpus's PV 11 state is the PV 10 state edited as `HARDFORK` edits it) | m7.4.21 follow-up, devnet lane | none filed | `tx_corpus` module docstring | a devnet run that ratifies and enacts a hard fork to 11.0 is captured |
| Plutus beyond always-succeeding scripts (failing scripts). *Part done (M7.4.21d):* always-succeeding PlutusV1, V2 and V3 spends with and without datums, a PlutusV3 withdrawal, and V1/V2/V3 scripts in outputs, collateral returns and auxiliary data, all judged by Haskell | M7.5.10 phase-2 battery (lane S5) | VNODE-571 | `tx_corpus_gen` module docstring | M7.5.10's cases merge into this corpus's base. *M7.5.9d (2026-12-29):* the V1/V2 `ContextError` cases are built on this corpus's states as their own set (`v1v2_context_cases`, `tests/conformance/vectors/ledger/v1v2-context/`), so this corpus's bytes and verdicts are unchanged. Their Haskell answers were frozen on 2026-12-30 (pinned e7 `applyTx`, `answers.jsonl`) and are compared in CI through the library, the mempool instance and the node's `MempoolImpl` (`test_v1v2_context_haskell.py`) |
| ~~registering the meta with the M7.0.15 evidence gate~~ *Done 2026-12-28:* the corpus is a `provenance.RECORDED_ROOTS` entry, so the gate checks that `corpus.meta.json` names the pinned image and every file | M7.0.15 (lane S0) | M7.0.15 card | this table | done |
