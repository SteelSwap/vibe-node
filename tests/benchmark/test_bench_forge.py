"""M6.7.4 — Forge loop end-to-end benchmark.

Measures the full block forge cycle from slot tick to block ready,
targeting < 200ms. Since VRF requires the native extension (which may
not be built), we mock the leader proof and measure the forge_block
function directly: ``forgeShelleyBlock`` (m7.8.8a), which covers the
``AlonzoBlockBody`` construction, the header, KES signing, the
``verifyBlockIntegrity`` assertion (one KES verification), CBOR encoding
and hashing.

Run: uv run pytest tests/benchmark/test_bench_forge.py -v --benchmark-only
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.protocol.hotkey import HotKey, mk_hot_key
from vibe.cardano.consensus.protocol.praos import PraosIsLeader
from vibe.cardano.consensus.protocol.praos_common import (
    PraosCanBeLeader,
    PraosCredentialsUnsound,
)
from vibe.cardano.crypto.kes import (
    CARDANO_KES_DEPTH,
    KesSecretKey,
    kes_derive_vk,
    kes_keygen_from_seed,
    kes_sign,
)
from vibe.cardano.crypto.vrf import CertifiedVRF
from vibe.cardano.forge.api import BlockContext
from vibe.cardano.forge.block import forge_block
from vibe.cardano.ledger.core import _aeson as aeson
from vibe.cardano.ledger.core.base_types import ProtVer
from vibe.cardano.ledger.core.keys import VKey
from vibe.cardano.ledger.eras.shelley.genesis import shelley_genesis_from_json
from vibe.cardano.network.block import Point
from vibe.cardano.protocol.praos.header import OCert
from vibe.cardano.serialization import legacy_cbor

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _random_bytes(n: int, seed: int = 0) -> bytes:
    """Deterministic pseudo-random bytes."""
    import random

    rng = random.Random(seed)
    return bytes(rng.getrandbits(8) for _ in range(n))


@pytest.fixture(scope="session")
def kes_key() -> KesSecretKey:
    """KES key at mainnet depth 6 for forge benchmarks."""
    return kes_keygen_from_seed(b"forge-bench-kes-seed-32-bytes!!!", depth=CARDANO_KES_DEPTH)


@pytest.fixture(scope="session")
def pool_vk() -> bytes:
    """Pool cold verification key (32 bytes)."""
    return _random_bytes(32, seed=1)


@pytest.fixture(scope="session")
def vrf_vk() -> bytes:
    """VRF verification key (32 bytes)."""
    return _random_bytes(32, seed=2)


@pytest.fixture(scope="session")
def vrf_sk(vrf_vk: bytes) -> bytes:
    """VRF signing key (``seed || pk``, 64 bytes); the header's VRF key is its last 32."""
    return _random_bytes(32, seed=5) + vrf_vk


@pytest.fixture(scope="session")
def genesis() -> Any:
    """The published preview Shelley genesis (slotsPerKESPeriod, maxKESEvolutions)."""
    path = (
        Path(__file__).resolve().parents[2]
        / "infra/preview-deploy/haskell-preview/config/shelley-genesis.json"
    )
    return shelley_genesis_from_json(aeson.loads(path.read_bytes()))


def _forge(genesis: Any, *args: Any) -> Any:
    """``forge_block`` for Conway with the node's ``cardanoProtocolVersion`` 11.6."""
    return forge_block(
        *args, protocol_version=ProtVer(11, 6), era=CardanoEra.CONWAY, shelley_genesis=genesis
    )


@pytest.fixture(scope="session")
def ocert(kes_key: KesSecretKey) -> OCert:
    """Operational certificate for forge benchmarks."""
    kes_vk = kes_derive_vk(kes_key)
    cold_sig = _random_bytes(64, seed=3)  # Mock cold signature
    return OCert(
        vk_hot=kes_vk,
        n=1,
        kes_period=0,
        sigma=cold_sig,
    )


@pytest.fixture
def hot_key(ocert: OCert, kes_key: KesSecretKey) -> HotKey:
    """The ``HotKey`` the forge signs through (``mkHotKey``, HotKey.hs:215-225)."""
    return mk_hot_key(ocert, kes_key, ocert.kes_period, 62)


@pytest.fixture(scope="session")
def can_be_leader(
    pool_vk: bytes, vrf_sk: bytes, ocert: OCert, kes_key: KesSecretKey
) -> PraosCanBeLeader:
    """The leader credentials ``forgeShelleyBlock hotKey canBeLeader`` reads."""
    return PraosCanBeLeader(
        praos_can_be_leader_cold_ver_key=VKey(pool_vk),
        praos_can_be_leader_sign_key_vrf=vrf_sk,
        praos_can_be_leader_credentials_source=PraosCredentialsUnsound(ocert, kes_key),
    )


@pytest.fixture(scope="session")
def is_leader() -> PraosIsLeader:
    """Mock leader proof (avoids VRF native extension requirement)."""
    return PraosIsLeader(
        CertifiedVRF(output=_random_bytes(64, seed=11), proof=_random_bytes(80, seed=10))
    )


@pytest.fixture(scope="session")
def prev_header_hash() -> bytes:
    """Previous block header hash."""
    return hashlib.blake2b(b"previous-block", digest_size=32).digest()


@pytest.fixture(scope="session")
def sample_txs() -> list[bytes]:
    """10 synthetic CBOR-encoded transactions (~256 bytes each)."""
    txs = []
    for i in range(10):
        # Build a minimal CBOR transaction-like structure
        tx_body = {
            0: [{0: _random_bytes(32, seed=100 + i), 1: 0}],  # inputs
            1: [{0: _random_bytes(32, seed=200 + i), 1: 2_000_000}],  # outputs
            2: 200_000,  # fee
        }
        tx = [tx_body, {}, True, None]  # [body, witnesses, is_valid, aux]
        txs.append(legacy_cbor.dumps(tx))
    return txs


# ---------------------------------------------------------------------------
# Forge sub-component benchmarks
# ---------------------------------------------------------------------------


class TestForgeComponents:
    """Benchmark individual components of the forge loop."""

    def test_body_hash(self, benchmark) -> None:
        """Blake2b-256 of block body CBOR (~4KB)."""
        body = legacy_cbor.dumps([[], [], None, []])
        benchmark.pedantic(
            hashlib.blake2b,
            args=(body,),
            kwargs={"digest_size": 32},
            rounds=100,
        )

    def test_header_body_cbor_encode(self, benchmark, vrf_vk, pool_vk, ocert) -> None:
        """CBOR encode the header body (Babbage format)."""
        header_body = [
            101,  # block_number
            1000,  # slot
            _random_bytes(32, seed=1),  # prev_hash
            pool_vk,  # issuer_vk
            vrf_vk,  # vrf_vk
            [_random_bytes(64, 10), _random_bytes(80, 11)],  # vrf_result
            128,  # body_size
            _random_bytes(32, seed=4),  # body_hash
            [ocert.vk_hot, ocert.n, ocert.kes_period, ocert.sigma],
            [10, 0],  # protocol_version
        ]
        benchmark.pedantic(legacy_cbor.dumps, args=(header_body,), rounds=100)

    def test_kes_sign_header(self, benchmark, kes_key) -> None:
        """KES sign the header body (the hot path in forge)."""
        header_body_cbor = _random_bytes(256, seed=99)
        benchmark.pedantic(kes_sign, args=(kes_key, 0, header_body_cbor), rounds=100)

    def test_full_block_cbor_encode(self, benchmark, sample_txs) -> None:
        """CBOR encode a complete block array (header + body)."""
        # Simulate the full block structure
        header = [
            list(range(10)),  # header_body (placeholder)
            _random_bytes(448, seed=99),  # KES signature
        ]
        body_parts = [sample_txs, [], None, []]
        full_block = [header] + body_parts

        benchmark.pedantic(legacy_cbor.dumps, args=(full_block,), rounds=100)


# ---------------------------------------------------------------------------
# End-to-end forge benchmark
# ---------------------------------------------------------------------------


class TestForgeEndToEnd:
    """Benchmark the complete forge_block function.

    Target: < 200ms for the full cycle (slot tick to block ready).
    """

    def test_forge_block_empty(
        self,
        benchmark,
        is_leader: PraosIsLeader,
        prev_header_hash: bytes,
        hot_key: HotKey,
        can_be_leader: PraosCanBeLeader,
        genesis: Any,
    ) -> None:
        """Forge a block with no transactions (empty body)."""
        result = benchmark.pedantic(
            _forge,
            args=(
                genesis,
                1000,  # slot
                is_leader,
                BlockContext(101, Point(999, prev_header_hash)),  # block_context
                [],  # mempool_txs (empty)
                hot_key,
                can_be_leader,
            ),
            rounds=100,
        )
        assert result.block.block_number == 101
        assert result.block.slot == 1000
        assert len(result.cbor) > 0

    def test_forge_block_10_txs(
        self,
        benchmark,
        is_leader: PraosIsLeader,
        prev_header_hash: bytes,
        hot_key: HotKey,
        can_be_leader: PraosCanBeLeader,
        sample_txs: list[bytes],
        genesis: Any,
    ) -> None:
        """Forge a block with 10 transactions."""
        result = benchmark.pedantic(
            _forge,
            args=(
                genesis,
                1000,  # slot
                is_leader,
                BlockContext(101, Point(999, prev_header_hash)),  # block_context
                sample_txs,
                hot_key,
                can_be_leader,
            ),
            rounds=100,
        )
        assert result.block.block_number == 101
        assert len(result.cbor) > 0

    def test_forge_block_100_txs(
        self,
        benchmark,
        is_leader: PraosIsLeader,
        prev_header_hash: bytes,
        hot_key: HotKey,
        can_be_leader: PraosCanBeLeader,
        genesis: Any,
    ) -> None:
        """Forge a block with 100 transactions (stress test)."""
        txs = []
        for i in range(100):
            tx_body = {
                0: [{0: _random_bytes(32, seed=1000 + i), 1: 0}],
                1: [{0: _random_bytes(32, seed=2000 + i), 1: 2_000_000}],
                2: 200_000,
            }
            txs.append(legacy_cbor.dumps([tx_body, {}, True, None]))

        result = benchmark.pedantic(
            _forge,
            args=(
                genesis,
                1000,  # slot
                is_leader,
                BlockContext(101, Point(999, prev_header_hash)),  # block_context
                txs,
                hot_key,
                can_be_leader,
            ),
            rounds=100,
        )
        assert result.block.block_number == 101
        assert len(result.cbor) > 0

    def test_forge_under_200ms(
        self,
        is_leader: PraosIsLeader,
        prev_header_hash: bytes,
        hot_key: HotKey,
        can_be_leader: PraosCanBeLeader,
        sample_txs: list[bytes],
        genesis: Any,
    ) -> None:
        """Assert the forge loop completes in < 200ms.

        This is a hard requirement — the node must forge blocks within
        a single slot's budget. On Cardano mainnet, slots are 1 second,
        so 200ms gives ample margin for network propagation.
        """
        import time

        times = []
        for _ in range(10):
            start = time.perf_counter()
            _forge(
                genesis,
                1000,  # slot
                is_leader,
                BlockContext(101, Point(999, prev_header_hash)),  # block_context
                sample_txs,
                hot_key,
                can_be_leader,
            )
            elapsed_ms = (time.perf_counter() - start) * 1000
            times.append(elapsed_ms)

        avg_ms = sum(times) / len(times)
        max_ms = max(times)
        assert avg_ms < 200, f"Average forge time {avg_ms:.1f}ms exceeds 200ms target"
        assert max_ms < 500, f"Max forge time {max_ms:.1f}ms exceeds 500ms ceiling"
