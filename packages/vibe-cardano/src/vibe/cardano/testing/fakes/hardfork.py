"""Hard fork history fakes: ``fixed_epoch_info``, a real ``EpochInfo``.

``fixed_epoch_info`` is the production implementation of
``Cardano.Slotting.EpochInfo.Impl.fixedEpochInfo`` (one epoch size and slot
length for all time), re-exported here so a consumer that needs *an*
``EpochInfo`` in a unit test can use it before the HFC history lands (plan
module 3.4). Haskell's own consensus tests do the same
(``fixedEpochInfo`` in ``Test.Util.*``).

A test that uses it is not verified against Haskell (see the package
docstring).
"""

from vibe.cardano.consensus.hardfork.history.epoch_info import (
    EpochInfo,
    FixedEpochInfo,
    fixed_epoch_info,
)

__all__ = ["EpochInfo", "FixedEpochInfo", "fixed_epoch_info"]
