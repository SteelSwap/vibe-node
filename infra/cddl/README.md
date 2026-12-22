# CDDL sidecar

The CDDL tools the Haskell test suites call, at the versions they pin, behind a small HTTP API (stdlib `http.server`, no Python dependencies), so the CDDL lane (`tests/conformance/cddl`) can validate vibe's bytes against the Haskell CDDL specs and generate instances from them.

```bash
docker compose -f infra/cddl/compose.yml up -d --build
export VIBE_CDDL_ORACLE_URL=http://127.0.0.1:8091
uv run pytest tests/conformance/cddl -q -n 8 --require-oracles
docker compose -f infra/cddl/compose.yml down
```

| Tool | Version | Pinned by | Used for |
|---|---|---|---|
| `cddl` (Ruby gem) on Ruby 3.3.10 | 0.12.9 | nixpkgs of the ouroboros-network flake (`flake.nix:21`, `flake.nix:47-54`, `nix/ouroboros-network.nix:105`) | `network/*` validate and generate, as cardano-diffusion `protocols-cddl` (`Main.hs:405-419`, `790-806`) |
| `cbor-diag` (`diag2cbor.rb`) | 0.10.2 | same nixpkgs | generated diagnostic notation to CBOR (`Main.hs:801-806`) |
| `cddlc` | 0.4.2 | `vendor/ouroboros-network/nix/cddlc/Gemfile.lock` | resolving `;# include` / `;# import` (`Main.hs:265-271`, consensus `GenCDDLs.hs:130-149`) |
| `cuddle` | 1.8.0.0 (GHC 9.14.1, index-state 2026-06-18T04:19:00Z, `allow-newer: cborg:base`) | `vendor/ouroboros-consensus/nix/tools.nix:5-10, 33-37` | `consensus/*` and `ledger/*` validate, as `Test.Util.Serialisation.CDDL` (`CDDL.hs:46-64`) |

All paths are under `vendor/` at the cardano-node 11.2.4 pins (`vendor/pins.toml`). These are the nix (Hydra) pins of the Haskell CDDL tests; the GitHub Actions jobs use other versions (ouroboros-network's nightly: `cddl` 0.8.27 on Ruby 2.7; ouroboros-consensus CI: unpinned `cddlc` on Ruby 3.4).

- **Pinned bytes.** Base images by digest; apt packages by one `snapshot.debian.org` timestamp; every gem by the SHA-256 of the nix gemset (`gems/*.sha256`, checked by `gems/install.rb` before `gem install --local`); cuddle by Hackage index-state.
- **Specs are read in place** from the repository's `vendor/` (mounted read-only at `/vendor`), so a submodule bump changes what is validated without a rebuild. `GET /health` reports the tool versions and the client (`vibe.tools.oracle.cddl.CddlOracle.check_tools`) refuses a sidecar with other versions.
- **Haskell-encoded peer-sharing vectors.** The image build compiles a small program (`haskell/`) against the unmodified `Ouroboros.Network.PeerSelection.PeerSharing.Codec` from `vendor/ouroboros-network` (passed as the named build context `ouroboros-network-api`) and records the `MsgSharePeers` bytes it writes; `GET /vectors/peer-sharing` serves them (LIVE-5).
- **Seeded generation.** `POST /generate` seeds Ruby's PRNG (`srand(seed)`, and the one unseeded `Random.new` in cddl 0.12.9), so a seed reproduces the same instances.
- **Disk CDDL fix-ups.** No Haskell test checks the disk CDDLs, and four of their rules no longer match what the Haskell encoders write. `app.py` (`_DISK_FIXUPS`, `_split_generics`) patches them to the encoders, citing each; see `docs/specs/gap-analysis.md`.
- Built locally only; never pushed to a registry; never run in CI. The compose file builds the image (`vibe-cddl-oracle:m7.0.5`), so no prebuilt image is needed. Built and run on linux/arm64; nothing in it is arm64-specific, but amd64 is untested.
- The first build compiles GHC-built cuddle and takes about 10 minutes; later builds reuse the BuildKit cache (`cddl-cabal-store`).

## API

| Method | Path | Body | Answer |
|---|---|---|---|
| GET | `/health` | | status, tool versions, whether `vendor/` is mounted |
| GET | `/specs` | | the spec catalogue (tool, default rule, path, fix-ups) |
| GET | `/spec/<id>` | | the resolved spec text the tool reads |
| POST | `/validate` | `{"spec", "rule"?, "cbor_hex", "overrides"?}` | `{"valid", "verdict", "tool", "spec", "rule", "stdout", "stderr"}`; `verdict` is `valid`, `invalid` (schema failure) or `malformed` (not one CBOR item); HTTP 422 when the tool could not run the check (unknown rule, unparsable spec) |
| POST | `/generate` | `{"spec", "rule"?, "n", "seed", "overrides"?}` | `{"instances": [{"diag", "cbor_hex"}, ...]}` |
| GET | `/vectors/peer-sharing` | | the Haskell-encoded `MsgSharePeers` vectors |

`overrides` replaces whole one-line rule definitions (the lane uses it to give `point` and `tip`, `any` in `network.base.cddl`, their Cardano encodings). Spec ids: `network/<name>` (13 specs), `consensus/ntn-{block,header,tx,txid}`, `consensus/disk-{chunk,blocks-dat,state-file,ledger-state,header-state}`, `ledger/<era>`.

Client: `vibe.tools.oracle.cddl` (`packages/vibe-tools/src/vibe/tools/oracle/cddl.py`). The lane, its controls and its divergences: `docs/reference/testing.md`, "CDDL lane".
