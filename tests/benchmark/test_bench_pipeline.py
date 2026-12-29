"""Pipeline benchmarks: the decode half of the block intake.

Measures the CPU-bound decode of a fetched block (header and body), which
the block intake runs before it hands the block to the ChainDB.

The ChainDB add / follower / block-fetch serving / receive-store-serve
benchmarks of the pre-M7 ChainDB were deleted with it at the M7.6.9d cutover:
they timed synthetic blocks the ported ChainDB's ``addBlockAsync`` rejects
(it validates headers and bodies, as Haskell's ``chainSelSync`` does).

Run: uv run pytest tests/benchmark/test_bench_pipeline.py -v -o 'addopts='
"""

from __future__ import annotations

import hashlib
import struct


def _hash(n: int) -> bytes:
    """Deterministic 32-byte hash."""
    return hashlib.blake2b(struct.pack(">Q", n), digest_size=32).digest()


def _vrf(n: int) -> bytes:
    """Deterministic 64-byte VRF output."""
    return hashlib.sha512(struct.pack(">Q", n)).digest()


class TestBlockDecodePipeline:
    """Benchmark the decode portion of _on_block — the CPU-bound work."""

    @staticmethod
    def _make_babbage_block(n: int, num_txs: int = 0) -> bytes:
        """Build a realistic Babbage-era block in [era_int, body] wire format.

        Mimics the structure received from block-fetch:
        [era_tag, [header, [tx_bodies...], [tx_witnesses...], {aux}, [invalid]]]
        """
        from vibe.cardano.serialization import legacy_cbor

        # Header body: [block_number, slot, prev_hash, issuer_vk, vrf_result,
        #               body_size, block_body_hash, operational_cert, protocol_version]
        prev = _hash(n - 1)
        issuer_vk = b"\x01" * 32
        vrf_vkey = b"\x06" * 32
        vrf_output = _vrf(n)
        vrf_result = [vrf_output, b"\x00" * 80]  # [output, proof]
        body_hash = _hash(n + 1000)
        opcert = [b"\x02" * 32, 0, 0, b"\x03" * 64]  # [kes_vk, count, period, sig]
        proto_ver = [10, 0]

        # Babbage header: 10 fields
        # [block_number, slot, prev_hash, issuer_vkey, vrf_vkey,
        #  vrf_result, body_size, body_hash, opcert, protver]
        header_body = [
            n,
            n * 20,
            prev,
            issuer_vk,
            vrf_vkey,
            vrf_result,
            850,
            body_hash,
            opcert,
            proto_ver,
        ]
        kes_sig = b"\x04" * 448
        header = [header_body, kes_sig]

        # Transactions
        tx_bodies_list = []
        tx_witnesses_list = []
        for t in range(num_txs):
            tx_body = {
                0: [[_hash(n * 100 + t), t]],  # inputs
                # a mainnet key/key base address: Haskell's decoder refuses
                # the network id 5 the old b"\x05" * 57 carried (VNODE-763)
                1: [[b"\x01" + b"\x05" * 56, 1000000]],  # outputs
                2: 200000,  # fee
            }
            tx_bodies_list.append(tx_body)
            tx_witnesses_list.append({})  # empty witnesses

        block_array = [header, tx_bodies_list, tx_witnesses_list, {}, []]

        # Wire format: [era_tag, block_body]
        return legacy_cbor.dumps([6, block_array])  # disk tag 6 = Babbage

    def test_decode_empty_block(self, benchmark):
        """Decode path for a 0-tx Babbage block (most common during sync)."""
        from vibe.cardano.consensus.hardfork.cardano.eras import era_of_block_tag
        from vibe.cardano.serialization import legacy_cbor
        from vibe.cardano.serialization.block import decode_block_header_from_array
        from vibe.cardano.serialization.transaction import decode_block_body_from_array

        block_cbor = self._make_babbage_block(100, num_txs=0)

        def decode_block():
            decoded = legacy_cbor.loads(block_cbor)
            era_tag = decoded[0]
            block_body = decoded[1]
            era, _is_ebb = era_of_block_tag(era_tag)
            hdr = decode_block_header_from_array(block_body, era)
            body = decode_block_body_from_array(block_body, era)
            return hdr, body

        benchmark(decode_block)

    def test_decode_block_14_txs(self, benchmark):
        """Decode path for a 14-tx Babbage block (typical Preview block with txs)."""
        from vibe.cardano.consensus.hardfork.cardano.eras import era_of_block_tag
        from vibe.cardano.serialization import legacy_cbor
        from vibe.cardano.serialization.block import decode_block_header_from_array
        from vibe.cardano.serialization.transaction import decode_block_body_from_array

        block_cbor = self._make_babbage_block(200, num_txs=14)

        def decode_block():
            decoded = legacy_cbor.loads(block_cbor)
            era_tag = decoded[0]
            block_body = decoded[1]
            era, _is_ebb = era_of_block_tag(era_tag)
            hdr = decode_block_header_from_array(block_body, era)
            body = decode_block_body_from_array(block_body, era)
            return hdr, body

        benchmark(decode_block)
