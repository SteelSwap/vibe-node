#!/usr/bin/env bash
# Generate (or check) the state-query vectors (README.md, "State-query vectors").
#
# 1. The repository's Python builds the Conway NewEpochStates and the requests
#    (packages/vibe-cardano/tests/ledger/api/query_vector_cases.py) and encodes
#    them with vibe's codecs.
# 2. query-vectors/ (cardano-ledger-api 1.15.0.0's Cardano.Ledger.Api.State.Query
#    and cardano-ledger-shelley 1.20.0.1's PoolRank.percentile' and
#    Shelley.API.Wallet.poolsByTotalStakeFraction) is compiled
#    inside the oracle's `deps` image, against this repository's cabal.project
#    and freeze file, with no network, so it links exactly the build the ledger
#    oracle links. It decodes each state with the ledger's own DecCBOR and
#    answers every request.
# 3. States, requests and Haskell's answers are written to
#    tests/conformance/vectors/ledger/state_query/query.json and its .meta.json.
#
# Usage (repository root, after `uv sync`):
#   docker buildx build --target deps -t vibe-node/ledger-oracle-deps:11.2.4 infra/ledger-oracle
#   infra/ledger-oracle/scripts/gen-query-vectors.sh            # write the vectors
#   infra/ledger-oracle/scripts/gen-query-vectors.sh --check    # regenerate, compare byte for byte
#
# REQUESTS_DIR=DIR skips step 1: DIR already holds the requests.txt and
# layout.json the cases module wrote (on the devnet host it runs in the shipped
# commit's devnet-tests image: scripts/query_vectors_devnet.sh). Step 3 needs
# only the Python standard library, so PYTHON=python3 does there.
set -euo pipefail

here="$(cd "$(dirname "$0")/.." && pwd)"
# Two levels up, not git rev-parse: a tree devnet-run ships has no .git.
repo="$(cd "$here/../.." && pwd)"
out="$repo/tests/conformance/vectors/ledger/state_query"
image="${DEPS_IMAGE:-vibe-node/ledger-oracle-deps:11.2.4}"
python="${PYTHON:-$repo/.venv/bin/python}"
mode="${1:-write}"

image_id="$(docker image inspect --format '{{.Id}}' "$image")"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

if [ -n "${REQUESTS_DIR:-}" ]; then
  cp "$REQUESTS_DIR/requests.txt" "$REQUESTS_DIR/layout.json" "$work/"
else
  (cd "$repo/packages/vibe-cardano" && "$python" -m tests.ledger.api.query_vector_cases "$work")
fi

docker run --rm -i --network none \
  -v "$here/cabal.project:/oracle/cabal.project:ro" \
  -v "$here/cabal.project.freeze:/oracle/cabal.project.freeze:ro" \
  -v "$here/ledger-oracle.cabal:/oracle/ledger-oracle.cabal:ro" \
  -v "$here/query-vectors.project:/oracle/query-vectors.project:ro" \
  -v "$here/query-vectors:/oracle/query-vectors:ro" \
  -v "$work:/work" \
  "$image_id" sh -euc '
    cd /oracle
    cabal build exe:query-vectors --project-file=query-vectors.project \
      --builddir=/work/dist -j2 >/work/build.log 2>&1 || { cat /work/build.log >&2; exit 1; }
    bin="$(cabal list-bin exe:query-vectors --project-file=query-vectors.project --builddir=/work/dist)"
    "$bin" </work/requests.txt >/work/answers.txt
    ghc --numeric-version >/work/ghc.txt
    chmod -R a+rwX /work'

"$python" - "$work" "$out" "$here" "$repo" "$image" "$image_id" "$mode" <<'PY'
import hashlib
import json
import sys
from pathlib import Path

work, out, here, repo, image, image_id, mode = sys.argv[1:]
work, out, here, repo = map(Path, (work, out, here, repo))


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


layout = json.loads((work / "layout.json").read_text())
raw = (work / "answers.txt").read_bytes()
answers = raw.decode().splitlines()
n_cases, n_pct = len(layout["cases"]), len(layout["percentile"])
if len(answers) != n_cases + n_pct:
    sys.exit(f"{len(answers)} answers for {n_cases + n_pct} requests")
errors = [a for a in answers if a.startswith("ERR ")]
if errors:
    sys.exit(f"Haskell failed {len(errors)} requests, e.g. {errors[0]}")
doc = {
    "haskell": "cardano-ledger-api 1.15.0.0, cardano-ledger-shelley 1.20.0.1 (cardano-node 11.2.4): "
    "Cardano.Ledger.Api.State.Query, Cardano.Ledger.Shelley.PoolRank.percentile', "
    "Cardano.Ledger.Shelley.API.Wallet.poolsByTotalStakeFraction",
    "version": 11,
    "states": layout["states"],
    "cases": [dict(c, answer=a) for c, a in zip(layout["cases"], answers[:n_cases], strict=True)],
    "percentile": [
        {"weights": w, "answer": a}
        for w, a in zip(layout["percentile"], answers[n_cases:], strict=True)
    ],
}
text = json.dumps(doc, indent=1, sort_keys=True) + "\n"
vectors = out / "query.json"

if mode == "--check":
    if vectors.read_text() != text:
        sys.exit(f"{vectors} differs from what Haskell computes now")
    print(f"{vectors}: identical")
    sys.exit(0)

out.mkdir(parents=True, exist_ok=True)
vectors.write_text(text)
cases_py = repo / "packages/vibe-cardano/tests/ledger/api/query_vector_cases.py"
meta = {
    "generator": "infra/ledger-oracle/scripts/gen-query-vectors.sh",
    "exporter": "infra/ledger-oracle/query-vectors/app/Main.hs",
    "exporter_sha256": sha(here / "query-vectors/app/Main.hs"),
    "cases_module": "packages/vibe-cardano/tests/ledger/api/query_vector_cases.py",
    "cases_module_sha256": sha(cases_py),
    "haskell": doc["haskell"],
    "deps_image": image,
    "deps_image_id": image_id,
    "ghc": (work / "ghc.txt").read_text().strip(),
    "freeze_sha256": sha(here / "cabal.project.freeze"),
    "states": len(doc["states"]),
    "cases": n_cases,
    "percentile_cases": n_pct,
    "raw_output_sha256": hashlib.sha256(raw).hexdigest(),
    "file_sha256": hashlib.sha256(text.encode()).hexdigest(),
}
(out / "query.meta.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
print(f"wrote {vectors} ({meta['states']} states, {n_cases} queries, {n_pct} percentile cases)")
PY
