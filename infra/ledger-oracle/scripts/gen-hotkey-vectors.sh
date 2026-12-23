#!/usr/bin/env bash
# Generate (or check) the HotKey vectors (README.md, "HotKey vectors").
#
# Compiles hotkey-vectors/ (Haskell's own HotKey, praosCheckCanForge and
# forgePraosFields from ouroboros-consensus 5.5.0.0) inside the oracle's
# `deps` image, against this repository's cabal.project and freeze file, with
# no network: every package must already be in the image's store, so the
# exporter links exactly the build the ledger oracle links. It then runs the
# exporter on the cardano-cli KES fixtures and writes
# tests/conformance/vectors/consensus/hotkey/hotkey.json and its .meta.json.
#
# Usage (repository root):
#   docker buildx build --target deps -t vibe-node/ledger-oracle-deps:11.2.4 infra/ledger-oracle
#   infra/ledger-oracle/scripts/gen-hotkey-vectors.sh            # write the vectors
#   infra/ledger-oracle/scripts/gen-hotkey-vectors.sh --check    # regenerate, compare byte for byte
set -euo pipefail

here="$(cd "$(dirname "$0")/.." && pwd)"
repo="$(git -C "$here" rev-parse --show-toplevel)"
fixtures="$repo/packages/vibe-cardano/tests/crypto/fixtures/cardano-cli"
out="$repo/tests/conformance/vectors/consensus/hotkey"
image="${DEPS_IMAGE:-vibe-node/ledger-oracle-deps:11.2.4}"
mode="${1:-write}"

image_id="$(docker image inspect --format '{{.Id}}' "$image")"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

docker run --rm --network none \
  -v "$here/cabal.project:/oracle/cabal.project:ro" \
  -v "$here/cabal.project.freeze:/oracle/cabal.project.freeze:ro" \
  -v "$here/ledger-oracle.cabal:/oracle/ledger-oracle.cabal:ro" \
  -v "$here/hotkey-vectors.project:/oracle/hotkey-vectors.project:ro" \
  -v "$here/hotkey-vectors:/oracle/hotkey-vectors:ro" \
  -v "$fixtures:/fixtures:ro" \
  -v "$work:/work" \
  "$image_id" sh -euc '
    cd /oracle
    cabal build exe:hotkey-vectors --project-file=hotkey-vectors.project \
      --builddir=/work/dist -j2 >/work/build.log 2>&1 || { cat /work/build.log >&2; exit 1; }
    bin="$(cabal list-bin exe:hotkey-vectors --project-file=hotkey-vectors.project --builddir=/work/dist)"
    "$bin" /fixtures/throwaway.kes.skey /fixtures/throwaway.opcert \
      /fixtures/throwaway2.opcert /fixtures/cold.vkey >/work/raw.json
    ghc --numeric-version >/work/ghc.txt
    chmod -R a+rwX /work'

python3 - "$work" "$out" "$here" "$fixtures" "$image" "$image_id" "$mode" <<'PY'
import hashlib
import json
import sys
from pathlib import Path

work, out, here, fixtures, image, image_id, mode = sys.argv[1:]
work, out, here, fixtures = map(Path, (work, out, here, fixtures))


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


raw = (work / "raw.json").read_bytes()
doc = json.loads(raw)
text = json.dumps(doc, indent=1, sort_keys=True) + "\n"
vectors = out / "hotkey.json"

if mode == "--check":
    if vectors.read_text() != text:
        sys.exit(f"{vectors} differs from what Haskell computes now")
    print(f"{vectors}: identical")
    sys.exit(0)

out.mkdir(parents=True, exist_ok=True)
vectors.write_text(text)
fixture_names = ["throwaway.kes.skey", "throwaway.opcert", "throwaway2.opcert", "cold.vkey"]
meta = {
    "generator": "infra/ledger-oracle/scripts/gen-hotkey-vectors.sh",
    "exporter": "infra/ledger-oracle/hotkey-vectors/app/Main.hs",
    "exporter_sha256": sha(here / "hotkey-vectors/app/Main.hs"),
    "haskell": doc["haskell"],
    "deps_image": image,
    "deps_image_id": image_id,
    "ghc": (work / "ghc.txt").read_text().strip(),
    "freeze_sha256": sha(here / "cabal.project.freeze"),
    "fixtures": {n: sha(fixtures / n) for n in fixture_names},
    "scenarios": len(doc["scenarios"]),
    "steps": sum(len(s["steps"]) for s in doc["scenarios"]),
    "raw_output_sha256": hashlib.sha256(raw).hexdigest(),
    "file_sha256": hashlib.sha256(text.encode()).hexdigest(),
}
(out / "hotkey.meta.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
print(f"wrote {vectors} ({meta['scenarios']} scenarios, {meta['steps']} steps)")
PY
