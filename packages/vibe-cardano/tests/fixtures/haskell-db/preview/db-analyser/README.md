# db-analyser 11.2.4 traces (preview fixture chunks)

stderr traces of `db-analyser --show-slot-block-no` from the Haskell oracle image
`vibe-node/haskell-oracle:11.2.4` (`infra/haskell-oracle`, pinned image), recorded
on 2026-12-22 for M7.2.7 (VNODE-480). Each line is one `BlockSlotEvent`:
`BlockNo <n> <TAB> SlotNo <s> <TAB> <header hash>` (Cardano/Tools/DBAnalyser/Analysis.hs:255-260),
behind db-analyser's `[<seconds>s] ` prefix.

| File | Database | Command |
|---|---|---|
| `show-slot-block-no.txt` | a ChainDB directory whose `immutable/` is a copy of the Haskell-written fixture chunks `00000`-`00001` | `db-analyser --db <dir> --config infra/preview-deploy/haskell-preview/config/config.json --show-slot-block-no --db-validation minimum-block-validation` |
| `show-slot-block-no-after-append.txt` | the same copy opened in place by vibe-node (`node/run.py` `_open_immutable_db`), after its ChainDB (k = 3) appended 7 of 10 synthetic Conway blocks chained on the tip (`synth_block(8641 + 20·i, 432 + i, prev, salt=i)`, i = 0..9; slots 8641-8761 start chunk `00002`) | the same, with `--db-validation validate-all-blocks` |

432 rows in the first (block 0 at slot 0 to block 431 at slot 8620), 439 in the second
(to block 438 at slot 8761). On both directories db-analyser reported the same tip as
vibe-node, and on the second it changed no file under either validation policy: it
opened what vibe-node wrote without truncating anything.

Tests: `packages/vibe-cardano/tests/storage/immutable_db/test_db_analyser.py`
(`test_db_analyser_agrees`) and `packages/vibe-cardano/tests/storage/immutable_db/test_node_inplace_boot.py`.
