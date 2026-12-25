"""Deployment workaround (2026-12-21): raise Python's recursion limit for vibe-node.

vibe-node walks decoded CBOR recursively (pycardano and the legacy modules; before m7.1.1c the
cbor2pure decoder too, about 3 frames per nesting level). Valid
preview blocks carry Plutus Data and tx metadata nested 500, 4,000 and 16,053 levels deep, which Haskell
decodes without limit. At Python's default limit (1000) such a block is dropped and the tip stalls behind
it. Remove this shim once block decoding is iterative (the S1/S5 decoders and the 7.4 receive-path fix).

cbor2 6's encoder (the fork, 6.1.5.post5) is iterative and needs neither the limit nor a large
stack for definite containers. legacy_cbor's encoders for indefinite containers (Plutus Data's
constructor fields) recurse through Python, one frame per level, so they need this limit and a C
stack: the node gives its threads a 64 MiB stack itself (legacy_cbor.configure_thread_stack_size,
called by run_node), and legacy_cbor.dumps retries an overflow on a larger one.
"""

import sys

sys.setrecursionlimit(100_000)
print(
    f"vibe deployment shim: recursion limit {sys.getrecursionlimit()}", file=sys.stderr, flush=True
)
