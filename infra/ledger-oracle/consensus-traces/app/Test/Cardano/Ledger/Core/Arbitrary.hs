{-# OPTIONS_GHC -Wno-orphans #-}

-- | The one part of cardano-ledger-core's @testlib@ that protocol-test's
-- @Test.Consensus.Protocol.Praos.SelectView@ uses, so the exporter does not
-- have to build the whole testlib (it links plutus-ledger-api's testlib and
-- the Byron testlib).
--
-- @SelectView.hs@ imports @Test.Cardano.Ledger.Core.Arbitrary ()@ only for
-- its instances, and uses two of them: @Arbitrary (VerKeyDSIGN DSIGN)@ (the
-- issuer keys, @SL.VKey <$> arbitrary@) and @Arbitrary SlotNo@ (shrinking a
-- @RestrictedVRFTiebreaker@). cardano-ledger-core's testlib does not define
-- either; it imports them
-- (cardano-ledger/libs/cardano-ledger-core/testlib/Test/Cardano/Ledger/Core/Arbitrary.hs:133,135-138)
-- from cardano-crypto-class's testlib, @Test.Crypto.Instances@
-- (@instance DSIGNAlgorithm v => Arbitrary (VerKeyDSIGN v)@,
-- cardano-base/cardano-crypto-class/testlib/Test/Crypto/Instances.hs:111-112),
-- and cardano-slotting's testlib, @Test.Cardano.Slotting.Arbitrary@
-- (cardano-base/cardano-slotting/testlib/Test/Cardano/Slotting/Arbitrary.hs:29).
-- This module imports the same two, so the issuer keys are the ones
-- Haskell's own test draws. It defines no instance of its own.
module Test.Cardano.Ledger.Core.Arbitrary () where

import Test.Cardano.Slotting.Arbitrary ()
import Test.Crypto.Instances ()
