# Plutus oracle sidecar

The plutus **1.71.0.0** `uplc` executable (the version cardano-node 11.2.4 links) behind a small Flask API, so Python tests can ask the Haskell evaluator for the result and budget of any UPLC program.

```bash
docker compose -f infra/plutus-oracle/compose.yml up -d --build
export VIBE_PLUTUS_ORACLE_URL=http://127.0.0.1:8090
uv run pytest packages/vibe-cardano/tests/plutus/test_oracle_sidecar.py -q
```

- Pinned: base image by digest, release binary by SHA-256 (`ADD --checksum`), Flask by version.
- `linux/amd64` only (the release binary is x86-64); on arm64 hosts Docker runs it under emulation.
- Built locally only; never pushed to a registry. Not used in CI.
- Endpoints and the corpus verification: see `docs/development/subsystems/plutus.md` ("Oracle").
- Client: `vibe.cardano.testing.plutus_oracle`.
