#!/bin/sh
# sample_haskell_queries.sh: record one sample of a Haskell node's own query
# answers into the dump volume. run_devnet_tests.sh feeds it on stdin to
# `docker compose exec -T -e N=<sample number> haskell-node-1 sh -s`, so it runs
# inside the node container with the node's own cardano-cli 11.2.4.
#
# For each query it writes /dump/<query>/<N>/ with
#   tip-before.json   `query tip`
#   answer.cbor       `query protocol-state --output-cbor-bin` (the PraosState CBOR)
#   answer.json       `query era-history` (a text envelope; cborHex is the Interpreter)
#   tip-after.json    `query tip` again
# and keeps the sample only when both tips name the same block, so the answer
# belongs to that tip. Up to five attempts per query; a query that never sees a
# still tip leaves no directory. Errors are never fatal (the caller ignores the
# exit status): the tests decide what is enough.
set -u
MAGIC="${MAGIC:-42}"
N="${N:?sample number}"

q() { cardano-cli query "$@" --testnet-magic "$MAGIC" --socket-path /data/node.socket; }
tip_hash() { grep '"hash"' "$1" 2>/dev/null; }

for what in protocol-state era-history; do
    d="/dump/$what/$N"
    t="$d.tmp"
    for _ in 1 2 3 4 5; do
        rm -rf "$t" && mkdir -p "$t" || break
        q tip --out-file "$t/tip-before.json" || continue
        if [ "$what" = protocol-state ]; then
            q protocol-state --output-cbor-bin --out-file "$t/answer.cbor" || continue
        else
            q era-history --out-file "$t/answer.json" || continue
        fi
        q tip --out-file "$t/tip-after.json" || continue
        if [ -n "$(tip_hash "$t/tip-before.json")" ] &&
            [ "$(tip_hash "$t/tip-before.json")" = "$(tip_hash "$t/tip-after.json")" ]; then
            # cardano-cli writes 0600 files; the test container reads them.
            chmod -R a+rX "$t" && mv "$t" "$d"
            break
        fi
    done
    rm -rf "$t"
done
exit 0
