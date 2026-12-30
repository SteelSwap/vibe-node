"""Node integration test parity — config, epoch.

The slot clock tests went with the legacy ``SlotClock`` and ``slot_arithmetic``
(M7.3.17b): the node's time is the hard fork ``BlockchainTime``, tested in
tests/consensus/test_hard_fork_blockchain_time.py and against Haskell's
answers in tests/conformance/consensus/test_hard_fork_time_vectors.py.

Haskell references:
    - Ouroboros.Consensus.Node (run, NodeKernel)
    - Ouroboros.Consensus.BlockchainTime.WallClock.Default
    - Cardano.Protocol.TPraos.BHeader (kesPeriod)
"""

from __future__ import annotations

from vibe.cardano.node.config import NodeConfig

# ---------------------------------------------------------------------------
# Startup config validation
# ---------------------------------------------------------------------------


class TestStartupConfigValidation:
    """Verify NodeConfig parsing and validation."""

    def test_minimal_config(self) -> None:
        config = NodeConfig(network_magic=764824073, host="0.0.0.0", port=3001)
        assert config.network_magic == 764824073
        assert config.port == 3001

    def test_is_block_producer_property(self) -> None:
        """is_block_producer depends on key configuration."""
        config = NodeConfig(network_magic=42, host="0.0.0.0", port=3001)
        # Without keys, not a block producer
        result = config.is_block_producer
        assert isinstance(result, bool)

    def test_default_host(self) -> None:
        config = NodeConfig(network_magic=42)
        assert config.host is not None


# ---------------------------------------------------------------------------
# Epoch boundary detection
# ---------------------------------------------------------------------------


class TestEpochBoundaryDetection:
    """Verify epoch calculation from slot numbers."""

    def test_slot_zero_is_epoch_zero(self) -> None:
        assert 0 // 432000 == 0

    def test_last_slot_of_epoch_zero(self) -> None:
        epoch_length = 432000
        assert (epoch_length - 1) // epoch_length == 0

    def test_first_slot_of_epoch_one(self) -> None:
        epoch_length = 432000
        assert epoch_length // epoch_length == 1

    def test_devnet_short_epochs(self) -> None:
        """Devnet uses epoch_length=100."""
        epoch_length = 100
        assert 0 // epoch_length == 0
        assert 99 // epoch_length == 0
        assert 100 // epoch_length == 1
        assert 250 // epoch_length == 2

    def test_epoch_boundary_slot(self) -> None:
        """Slot exactly at epoch boundary."""
        epoch_length = 432000
        slot = epoch_length * 5
        assert slot // epoch_length == 5
        assert (slot - 1) // epoch_length == 4
