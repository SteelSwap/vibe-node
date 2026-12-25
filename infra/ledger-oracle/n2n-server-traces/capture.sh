#!/usr/bin/env bash
# Build the fixture ImmutableDB and record Haskell's chain-sync and block-fetch
# server replies over it (m7.7.7b, m7.7.7c). Run from the repository root:
#
#   infra/ledger-oracle/n2n-server-traces/capture.sh synthesize <dir>
#       db-synthesizer + db-immutaliser over the tools-test configuration
#       (bulk-creds-k2.json, every era from epoch 0, so Conway blocks) into
#       <dir>/immutable; capture.sh check compares it with the committed copy.
#   infra/ledger-oracle/n2n-server-traces/capture.sh capture
#       immdb-server over the committed fixture and over an empty database,
#       then capture_n2n_servers.py inside the same container (immdb-server
#       listens on 127.0.0.1 only); writes traces.json next to the fixture.
#       LOGS=<dir> keeps the servers' stdout traces.
#
# IMAGE overrides the image (default: the pinned tag in infra/ledger-oracle/README.md).
set -euo pipefail

IMAGE="${IMAGE:-vibe-node/n2n-server-traces:11.2.4-m777b}"
ROOT="$(pwd)"
CONFIG="$ROOT/vendor/ouroboros-consensus/ouroboros-consensus-cardano/test/tools-test/disk/config"
VECTORS="$ROOT/tests/conformance/vectors/network/n2n-servers"
ORACLE="$ROOT/tests/conformance/network_oracle"
# The last slot db-synthesizer forges to: 1125 blocks, the last eight in chunk 1
# (the Cardano chunk size is 10 k = 21600 slots).
SLOTS=21800

[ -f "$CONFIG/config.json" ] || { echo "run from the repository root" >&2; exit 2; }

synthesize() {
  local out="$1"
  mkdir -p "$out"
  docker run --rm --entrypoint bash \
    -v "$CONFIG:/config:ro" -v "$out:/out" "$IMAGE" -c "
      set -euo pipefail
      db-synthesizer --config /config/config.json --db /tmp/chaindb \
        --bulk-credentials-file /config/bulk-creds-k2.json -s $SLOTS -f
      db-immutaliser --immutable-db /tmp/chaindb/immutable \
        --volatile-db /tmp/chaindb/volatile --config /config/config.json
      rm -rf /out/immutable && cp -r /tmp/chaindb/immutable /out/immutable"
}

capture() {
  # LOGS=<dir> keeps immdb-server's own trace output (not committed).
  local logs="${LOGS:-$(mktemp -d)}"
  docker run --rm --entrypoint bash \
    -v "$CONFIG:/config:ro" -v "$VECTORS/immutable:/fixture:ro" \
    -v "$ORACLE:/oracle:ro" -v "$VECTORS:/out" -v "$logs:/logs" "$IMAGE" -c '
      set -euo pipefail
      mkdir -p /tmp/db /tmp/empty
      cp -r /fixture /tmp/db/immutable
      immdb-server --db /tmp/db/immutable --config /config/config.json --port 3001 \
        > /tmp/server.log 2>&1 &
      full=$!
      immdb-server --db /tmp/empty --config /config/config.json --port 3002 \
        > /tmp/empty.log 2>&1 &
      empty=$!
      for _ in $(seq 1 100); do
        if python3 -c "import socket; [socket.create_connection((\"127.0.0.1\", p), 1).close() for p in (3001, 3002)]" 2>/dev/null; then
          break
        fi
        sleep 0.2
      done
      python3 /oracle/capture_n2n_servers.py --port 3001 --empty-port 3002 --out /out/traces.json
      # SIGINT ends the servers cleanly, so their stdout is flushed before it is read.
      kill -INT "$full" "$empty"
      wait "$full" "$empty" || true
      cp /tmp/server.log /tmp/empty.log /logs/
      python3 /oracle/capture_n2n_servers.py --out /out/traces.json \
        --annotate /tmp/server.log /tmp/empty.log'
}

check() {
  local tmp
  tmp="$(mktemp -d)"
  synthesize "$tmp"
  diff -r "$tmp/immutable" "$VECTORS/immutable" && echo "fixture reproduces"
  rm -rf "$tmp"
}

case "${1:-}" in
  synthesize) synthesize "${2:?usage: capture.sh synthesize <dir>}" ;;
  capture) capture ;;
  check) check ;;
  *) echo "usage: capture.sh synthesize <dir> | capture | check" >&2; exit 2 ;;
esac
