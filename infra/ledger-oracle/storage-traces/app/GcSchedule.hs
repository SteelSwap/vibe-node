{-# LANGUAGE CPP #-}
{-# LANGUAGE NamedFieldPuns #-}
{-# LANGUAGE OverloadedStrings #-}
{-# LANGUAGE RecordWildCards #-}

-- | Pass 4 (m7.6.7a): Haskell's own GcSchedule test as JSONL vectors.
--
-- See ../README.md ("Storage-model traces, pass 4: the GC schedule"). Every
-- function that decides a case is Haskell's:
--
-- * 'TestSetup', its 'Arbitrary' instance ('mkTestSetup'), the model
--   ('computeTrace', 'step', 'runGc', 'processQueueToEnd') and
--   'runGcSchedule' come from
--   @ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage/ChainDB/GcSchedule.hs@,
--   compiled unchanged except that the export list @(example, tests)@ is
--   dropped (the Dockerfile checks the SHA-256 and the diff);
-- * 'runGcSchedule' runs the library's real 'Impl.newGcSchedule',
--   'Impl.scheduleGC', 'Impl.gcScheduleRunner' and 'Impl.dumpGcSchedule'
--   (@src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Background.hs:564-662@)
--   in io-sim's 'runSimOrThrow', as the test's @prop_model_vs_impl@ does;
-- * the four properties are run by QuickCheck on the case's own setup.
--
-- This module only picks the seeds and writes JSON. Case @i@ is
-- @unGen arbitrary (mkQCGen (SEED0 + i)) (i mod SIZES)@, so a (seed, size)
-- pair gives the same case on every run.
module GcSchedule (gcScheduleMain, gcScheduleTests, gcScheduleVersions) where

import Control.Monad (forM_)
import qualified Data.Aeson as A
import Data.Aeson ((.=))
import qualified Data.ByteString.Lazy.Char8 as BSL8
import Data.Time.Clock (DiffTime, diffTimeToPicoseconds)
import Ouroboros.Consensus.Block (SlotNo (..))
import Ouroboros.Consensus.Storage.ChainDB.Impl.Background
  ( GcParams (..)
  , ScheduledGc (..)
  )
import Ouroboros.Consensus.Util.IOLike (Time (..))
import System.Exit (ExitCode (..), exitWith)
import System.IO (hPutStrLn, stderr)
import Test.Ouroboros.Storage.ChainDB.GcSchedule
  ( Block
  , GcGarbageCollections (..)
  , GcQueue (..)
  , GcStateSummary (..)
  , TestSetup (..)
  , blockArrivalTime
  , blockSlotNo
  , genBlocks
  , prop_model_vs_impl
  , prop_overlap
  , prop_queueLength
  , prop_unnecessaryOverlap
  , runGcSchedule
  , tests
  )
import Test.QuickCheck
import Test.QuickCheck.Gen (unGen)
import Test.QuickCheck.Random (mkQCGen)
import qualified Test.Tasty as Tasty

-- | The packages pass 4 adds to the versions the meta records.
gcScheduleVersions :: [(String, String)]
gcScheduleVersions =
  [ ("io-sim", VERSION_io_sim)
  , ("io-classes", VERSION_io_classes)
  , ("time", VERSION_time)
  ]

-- | Haskell's own GcSchedule test tree (GcSchedule.hs:49-57).
gcScheduleTests :: Tasty.TestTree
gcScheduleTests = tests

{-------------------------------------------------------------------------------
  JSON form
-------------------------------------------------------------------------------}

-- | A 'DiffTime' as its exact number of picoseconds.
diffJ :: DiffTime -> A.Value
diffJ = A.toJSON . diffTimeToPicoseconds

-- | A 'Time' (since the simulation's start) as picoseconds.
timeJ :: Time -> A.Value
timeJ (Time d) = diffJ d

slotJ :: SlotNo -> A.Value
slotJ = A.toJSON . unSlotNo

-- | A 'ScheduledGc' as @[time, slot]@.
scheduledJ :: ScheduledGc -> A.Value
scheduledJ (ScheduledGc t s) = A.toJSON [timeJ t, slotJ s]

-- | One garbage collection, @(SlotNo, Time)@, as @[slot, time]@.
gcJ :: (SlotNo, Time) -> A.Value
gcJ (s, t) = A.toJSON [slotJ s, timeJ t]

blockJ :: Block -> A.Value
blockJ b = A.toJSON [slotJ (blockSlotNo b), timeJ (blockArrivalTime b)]

-- | The model's 'GcStateSummary' after a block, as
-- @[now, queue length, overlap, unnecessary overlap]@.
summaryJ :: GcStateSummary -> A.Value
summaryJ GcStateSummary{..} =
  A.toJSON
    [ timeJ gcSummaryNow
    , A.toJSON gcSummaryQueueLength
    , A.toJSON gcSummaryOverlap
    , A.toJSON gcSummaryUnnecessary
    ]

-- | Run one property on the case's setup and name QuickCheck's verdict.
-- The setup is fixed, so the property is deterministic; @prop_queueLength@
-- discards (@==>@) when the delay is shorter than the interval.
verdict :: Property -> IO A.Value
verdict p = do
  r <- quickCheckWithResult stdArgs{maxSuccess = 1, chatty = False} p
  pure . A.String $ case r of
    Success{} -> "holds"
    GaveUp{} -> "discarded"
    Failure{} -> "fails"
    NoExpectedFailure{} -> "no-expected-failure"

caseJ :: Int -> Int -> Int -> IO A.Value
caseJ i seed size = do
  let setup@TestSetup{..} = unGen arbitrary (mkQCGen seed) size
      GcParams{gcDelay, gcInterval} = testGcParams
      blocks = genBlocks testNumBlocks
      -- The real GcSchedule under io-sim (GcSchedule.hs:353-397).
      (implQueues, GcGarbageCollections implGcs) = runGcSchedule testGcParams blocks
      GcGarbageCollections modelGcs = testGcGarbageCollections
      -- prop_model_vs_impl's first conjunct (GcSchedule.hs:131-132).
      modelQueues = [GcQueue (reverse q) | GcStateSummary{gcSummaryQueue = GcQueue q} <- testTrace]
  ql <- verdict (prop_queueLength setup)
  ov <- verdict (prop_overlap setup)
  un <- verdict (prop_unnecessaryOverlap setup)
  mi <- verdict (prop_model_vs_impl setup)
  pure $
    A.object
      [ "case" .= i
      , "seed" .= seed
      , "size" .= size
      , "num_blocks" .= testNumBlocks
      , "delay" .= testDelay
      , "interval" .= testInterval
      , "gc_params" .= A.object ["gc_delay" .= diffJ gcDelay, "gc_interval" .= diffJ gcInterval]
      , "blocks" .= map blockJ blocks
      , "impl_queues" .= map (map scheduledJ . unGcQueue) implQueues
      , "impl_gcs" .= map gcJ implGcs
      , "model" .= map summaryJ testTrace
      , "model_queues_equal_impl" .= (modelQueues == implQueues)
      , "model_gcs" .= map gcJ modelGcs
      , "properties"
          .= A.object
            [ "queue_length" .= ql
            , "overlap" .= ov
            , "unnecessary_overlap" .= un
            , "model_vs_impl" .= mi
            ]
      ]

-- | @gc-schedule SEED0 COUNT SIZES@: case @i@ for @i <- [0 .. COUNT - 1]@.
gcScheduleMain :: [String] -> IO ()
gcScheduleMain [s, c, z] = do
  let seed0 = read s
      count = read c
      sizes = read z
  forM_ [0 .. count - 1] $ \i ->
    BSL8.putStrLn . A.encode =<< caseJ i (seed0 + i) (i `mod` sizes)
gcScheduleMain _ = do
  hPutStrLn stderr "usage: storage-traces gc-schedule SEED COUNT SIZES"
  exitWith (ExitFailure 64)
