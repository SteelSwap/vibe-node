"""Tag 258 stays ``CBORTag(258, [...])`` in wire order, whatever ``PYTHONHASHSEED`` is.

The running node never decoded tag 258 to a Python set: importing pycardano 0.19.2
popped 258 from cbor2pure's semantic decoders, so the legacy modules got
``CBORTag(258, list)``. Two users depend on it:

* ``serialization/transaction.py``: ``decode_block_body_from_array`` hashes a tx body
  by re-encoding the decoded map (``_tx_hash``). A set re-encodes in hash order, so a
  Conway body whose input set has two or more entries hashed to a wrong TxId that
  changed with ``PYTHONHASHSEED``. Live block intake (``node/peer_manager.py``) and the
  replay both use this path.
* ``sync/replay.py``: ``_unwrap_cbor_set`` only recognises ``CBORTag``; a set made
  the replay drop every Conway input (body key 0) and certificate (key 4).

Each check runs in a fresh interpreter per seed, because the hash seed is fixed at
interpreter start.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

pytestmark = pytest.mark.unit

SEEDS = ("0", "1", "2", "3", "42", "31337")

_PROBE = r"""
import hashlib, json
from vibe.cardano.serialization import legacy_cbor
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.serialization.legacy_cbor import CBORTag
from vibe.cardano.serialization.transaction import decode_block_body_from_array
from vibe.cardano.sync.replay import _extract_outputs_inputs_from_block_body

ins = CBORTag(258, [[bytes([i]) * 32, i] for i in range(5)])
cert = [0, [0, b"\x11" * 28]]  # stake registration, Conway tag-258 cert set
body = {0: ins, 1: [[b"\x61" + b"\x22" * 28, 1_000_000]], 2: 200_000, 4: CBORTag(258, [cert])}
body_cbor = legacy_cbor.dumps(body)
block = legacy_cbor.dumps([[], [body], [{}], {}, []])
block_array = legacy_cbor.loads(block)

decoded = decode_block_body_from_array(block_array, CardanoEra.CONWAY, skip_pycardano=True)
consumed, created, certs = _extract_outputs_inputs_from_block_body(block_array, CardanoEra.CONWAY)
print(json.dumps({
    "inputs_type": type(block_array[1][0][0]).__name__,
    "tx_hash": decoded.transactions[0].tx_hash.hex(),
    "want": hashlib.blake2b(body_cbor, digest_size=32).hexdigest(),
    "consumed": [c.hex() for c in consumed],
    "certs": len(certs),
}))
"""


def _probe(seed: str) -> dict:
    env = {**os.environ, "PYTHONHASHSEED": seed}
    out = subprocess.run(
        [sys.executable, "-c", _PROBE], env=env, capture_output=True, text=True, check=True
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("seed", SEEDS)
def test_multi_input_tx_hash_and_replay_unwrap_are_seed_independent(seed: str) -> None:
    got = _probe(seed)
    assert got["inputs_type"] == "CBORTag"
    # The tx hash is the hash of the body's own bytes, under every seed.
    assert got["tx_hash"] == got["want"]
    # Replay sees all five inputs in wire order and the certificate set.
    assert got["consumed"] == [(bytes([i]) * 32 + i.to_bytes(2, "big")).hex() for i in range(5)]
    assert got["certs"] == 1


def test_set_tag_decodes_as_a_tag_in_wire_order() -> None:
    from vibe.cardano.serialization import legacy_cbor
    from vibe.cardano.serialization.legacy_cbor import CBORTag

    data = bytes.fromhex("d9010283430303034301010143020202")
    v = legacy_cbor.loads(data)
    assert type(v) is CBORTag and v.tag == 258
    assert v.value == [b"\x03\x03\x03", b"\x01\x01\x01", b"\x02\x02\x02"]
    assert legacy_cbor.dumps(v) == data
    # As a map key (immutable position) the content is a tuple, as in cbor2pure.
    (key,) = legacy_cbor.loads(bytes.fromhex("a1d9010282010202")).keys()
    assert key == CBORTag(258, (1, 2))
