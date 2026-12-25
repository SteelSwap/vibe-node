"""Tests for the entry point's genesis staking parser (``initial_pool_stakes``).

The float ``StakeDistribution`` the kernel used to publish is gone (M7.3.11b): the
leader check reads the exact ``PoolDistr`` of the kernel's ledger view
(``tests/node/test_kernel_ledger_view.py``).
"""

from __future__ import annotations


class TestParseGenesisStake:
    """Test the entry point's initial_pool_stakes helper."""

    def _parse(self, sg: dict) -> dict[bytes, int]:
        """Import and call the parser."""
        from vibe.cardano.node.__main__ import initial_pool_stakes

        return initial_pool_stakes(sg)

    def test_devnet_genesis_structure(self) -> None:
        """Full devnet-style genesis with initialFunds + stake delegations."""
        pool1_hex = "6907cca237d89686082bc932aae51de3fbc90fe6bde58a806f63dede"
        pool2_hex = "4f89f84d57006ffb712154d17850125f1fe5d99e405aaae5f005bb9d"
        staker1_hex = "f08f7e25d2498c61eaaf8c881088803a5e94ed687b9342dd2cab975b"
        staker2_hex = "92f0159d4457de9053a4cb733d7a3ea18bd39a768c8c361b9e42d3b7"

        # Shelley base address: 00 + 28-byte payment + 28-byte staking
        addr1 = "00" + "11" * 28 + staker1_hex
        addr2 = "00" + "22" * 28 + staker2_hex

        sg = {
            "staking": {
                "pools": {
                    pool1_hex: {"pledge": 1_000_000_000_000},
                    pool2_hex: {"pledge": 1_000_000_000_000},
                },
                "stake": {
                    staker1_hex: pool1_hex,
                    staker2_hex: pool2_hex,
                },
            },
            "initialFunds": {
                addr1: 500_000_000_000,
                addr2: 750_000_000_000,
            },
        }

        result = self._parse(sg)
        assert len(result) == 2
        assert result[bytes.fromhex(pool1_hex)] == 500_000_000_000
        assert result[bytes.fromhex(pool2_hex)] == 750_000_000_000

    def test_multiple_delegators_to_same_pool(self) -> None:
        """Two stakers delegating to the same pool should sum."""
        pool_hex = "aa" * 28
        staker1 = "bb" * 28
        staker2 = "cc" * 28

        addr1 = "00" + "11" * 28 + staker1
        addr2 = "00" + "22" * 28 + staker2

        sg = {
            "staking": {
                "pools": {pool_hex: {"pledge": 100}},
                "stake": {staker1: pool_hex, staker2: pool_hex},
            },
            "initialFunds": {
                addr1: 300,
                addr2: 700,
            },
        }

        result = self._parse(sg)
        assert result[bytes.fromhex(pool_hex)] == 1000

    def test_fallback_to_pledge(self) -> None:
        """When no initialFunds, fall back to pledge values."""
        pool_hex = "dd" * 28
        sg = {
            "staking": {
                "pools": {pool_hex: {"pledge": 999_000_000}},
                "stake": {},
            },
        }
        result = self._parse(sg)
        assert result[bytes.fromhex(pool_hex)] == 999_000_000

    def test_empty_genesis(self) -> None:
        """No staking section at all."""
        result = self._parse({})
        assert result == {}

    def test_no_initial_funds_no_stake(self) -> None:
        """Pools exist but no delegations and no initialFunds."""
        pool_hex = "ee" * 28
        sg = {
            "staking": {
                "pools": {pool_hex: {"pledge": 42}},
            },
        }
        result = self._parse(sg)
        # Should fall back to pledge
        assert result[bytes.fromhex(pool_hex)] == 42

    def test_undelegated_funds_ignored(self) -> None:
        """Funds at an address whose staking cred isn't in the delegation map."""
        pool_hex = "ff" * 28
        staker = "aa" * 28
        undelegated_staker = "bb" * 28

        addr_delegated = "00" + "11" * 28 + staker
        addr_undelegated = "00" + "22" * 28 + undelegated_staker

        sg = {
            "staking": {
                "pools": {pool_hex: {"pledge": 100}},
                "stake": {staker: pool_hex},
            },
            "initialFunds": {
                addr_delegated: 500,
                addr_undelegated: 999,  # This should be ignored
            },
        }

        result = self._parse(sg)
        assert result[bytes.fromhex(pool_hex)] == 500
