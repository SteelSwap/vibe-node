#!/usr/bin/env bash
# vendor_upstream.sh SRC DEST: copy Haskell's own Genesis test modules into
# the genesis-traces exporter (M7.0.16, ../README.md "Genesis traces").
#
# SRC holds the unpacked release tarballs the libraries are built from
# (ouroboros-consensus-5.5.0.0/, ouroboros-network-2.1.1.0/,
# cardano-diffusion-1.4.1.0/; the Dockerfile's gt-build stage gets the CHaP
# tarballs itself and checks each against the SHA-256 in CHaP's signed index
# before unpacking it). DEST is genesis-traces/upstream.
#
#  1. Every file of upstream-copy.sha256 (the 50 modules of the
#     consensus-diffusion-test suite and the leaky bucket's tests) and of
#     upstream-check.sha256 (the library modules whose behaviour the vectors
#     record) must have its SHA-256. The same hashes are
#     vibe.tools.oracle.genesis_traces.HASKELL_SOURCES, which the offline test
#     checks against vendor/ at the 11.2.4 pins.
#  2. The upstream-copy.sha256 modules are copied to DEST/consensus-test and
#     DEST/infra-test.
#  3. Five modules get one edit each, to their export list only, so that the
#     exporter can reach what the test trees keep private:
#       - Test/Consensus/GSM.hs and LeakyBucket/Tests.hs: "(tests)" removed;
#       - Genesis/Tests/DensityDisconnect.hs: the export list removed;
#       - Genesis/Setup.hs: runGenesisTest added after runConformanceTest;
#       - Genesis/TestSuite.hs: TestSuiteData (..) added after toTestTree.
#  4. Every copied file, edited or not, must then have its SHA-256 in
#     upstream-edited.sha256 (relative to DEST): an edit that changed any
#     other line fails here.
#
# GENERATE_EDITED=1 writes upstream-edited.sha256 instead of checking it (run
# it against vendor/ when the pins move; ../README.md says how). Needs perl
# and sha256sum or shasum.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
src="${1:?usage: vendor_upstream.sh SRC DEST}"
dest="${2:?usage: vendor_upstream.sh SRC DEST}"

sha() {
    if command -v sha256sum >/dev/null 2>&1; then sha256sum "$@"; else shasum -a 256 "$@"; fi
}

(cd "$src" && sha -c --quiet "$here/upstream-copy.sha256" && sha -c --quiet "$here/upstream-check.sha256")

ct=ouroboros-consensus-5.5.0.0/ouroboros-consensus-diffusion/test/consensus-test/
it=ouroboros-consensus-5.5.0.0/ouroboros-consensus/test/infra-test/
mkdir -p "$dest/consensus-test" "$dest/infra-test"
while read -r _ path; do
    case "$path" in
        "$ct"*) out="$dest/consensus-test/${path#"$ct"}" ;;
        "$it"*) out="$dest/infra-test/${path#"$it"}" ;;
        *) echo "vendor_upstream: unexpected path $path" >&2; exit 2 ;;
    esac
    mkdir -p "$(dirname "$out")"
    cp "$src/$path" "$out"
done < "$here/upstream-copy.sha256"

edit() {  # edit FILE PERL-EXPRESSION: in place, and the file must change
    local f="$dest/$1" before
    before="$(sha "$f" | cut -d' ' -f1)"
    perl -0pi -e "$2" "$f"
    if [ "$(sha "$f" | cut -d' ' -f1)" = "$before" ]; then
        echo "vendor_upstream: the edit of $1 matched nothing" >&2
        exit 3
    fi
}
edit consensus-test/Test/Consensus/GSM.hs \
    's/^module Test\.Consensus\.GSM \(tests\) where$/module Test.Consensus.GSM where/m'
edit infra-test/Test/Ouroboros/Consensus/Util/LeakyBucket/Tests.hs \
    's/^module (Test\.Ouroboros\.Consensus\.Util\.LeakyBucket\.Tests) \(tests\) where$/module $1 where/m'
edit consensus-test/Test/Consensus/Genesis/Tests/DensityDisconnect.hs \
    's/^module (Test\.Consensus\.Genesis\.Tests\.DensityDisconnect)\n  \( TestKey\n  , testSuite\n  , tests\n  \) where$/module $1 where/m'
edit consensus-test/Test/Consensus/Genesis/Setup.hs \
    's/^  , runConformanceTest\n  , selectedHonestChain\n/  , runConformanceTest\n  , runGenesisTest\n  , selectedHonestChain\n/m'
edit consensus-test/Test/Consensus/Genesis/TestSuite.hs \
    's/^  , toTestTree\n  \) where$/  , toTestTree\n  , TestSuiteData (..)\n  ) where/m'

edited="$here/upstream-edited.sha256"
if [ "${GENERATE_EDITED:-0}" = 1 ]; then
    (cd "$dest" && find consensus-test infra-test -name '*.hs' | LC_ALL=C sort | while read -r f; do sha "$f"; done) > "$edited"
    echo "vendor_upstream: wrote $(wc -l < "$edited" | tr -d ' ') hashes to upstream-edited.sha256"
else
    test "$(find "$dest/consensus-test" "$dest/infra-test" -name '*.hs' | wc -l | tr -d ' ')" = "$(wc -l < "$edited" | tr -d ' ')"
    (cd "$dest" && sha -c --quiet "$edited")
    echo "vendor_upstream: $(wc -l < "$edited" | tr -d ' ') modules copied and checked"
fi
