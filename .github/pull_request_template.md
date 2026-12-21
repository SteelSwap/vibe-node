<!-- Title: M7.<sys>.<k> (VNODE-<id>): <outcome in plain words> -->

## Summary

<!-- What changed and why, in plain words. Link the Plane work item. -->

- Module: `m7.<sys>.<k>-<slug>` · Plane: VNODE-
- Closes findings: <!-- review IDs, e.g. CDB-01, LIVE-3 — or "none (library module)" -->

## Haskell evidence (required)

- [ ] **Haskell counterpart for each ported piece**: module and function, with the line range at the 11.2.4 pins (`vendor/...` path):
  - `Module.function`: `vendor/<repo>/<path>.hs:<from>-<to>`
- [ ] **Verification artifact** (at least one; self round-trips and Python ports of Haskell test models do not count):
  - [ ] golden files: <!-- names -->
  - [ ] Haskell test vectors: <!-- names -->
  - [ ] oracle run IDs: <!-- 11.2.4 toolbox / ledger oracle -->
  - [ ] devnet logs or trace files: <!-- lock HOLDER id, run id -->
- [ ] **Divergences**: every remaining vibe-vs-Haskell disagreement is a strict-xfail entry in `tests/conformance/divergences/<system>.toml`. Entries this PR fixes are deleted.
- [ ] **No half-enabled validation** (plan §4.4): nothing here makes vibe reject a block, header or tx before checkpoint C2, unless the rejection is at decode time and is proven identical to Haskell 11.2.4 above.
- [ ] **Library vs live** (plan §2.5): if this PR only provides a library, it claims no finding. The PR that wires it live and deletes the old code owns the finding.

## Cleanup (plan §6)

- [ ] Dead code, duplicates, crutches and obsolete tests named for this module are deleted: <!-- list -->

## Docs and status

- [ ] Docs pages owned by this system are updated in place (no revision logs): <!-- list -->
- [ ] `docs/status/m7.<sys>.<k>.toml` added, or updated if an earlier PR of the same module created it (`state`, `closes`, `pr` (a list once the module has several PRs), `vnode`, `[[evidence]]`)
- [ ] Spec-vs-Haskell gaps found on the way are recorded in `docs/specs/gap-analysis.md` (CLAUDE.md format)

## Process

- [ ] Branch cut from `origin/main` at or after `7d1840d`; own worktree; no files copied between worktrees
- [ ] Every commit has what/why, a `Prompt:` line, the model name and the `Co-Authored-By` trailer (CLAUDE.md)
- [ ] CI green; `/code-review` pass done
- [ ] Devnet runs (if any) ran on the devnet host under the devnet lock
